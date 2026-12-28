"""Unit tests for Bucket A hardening patch (open_db, fail-closed auth, HTTP guard, lakh warn, exit codes)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

import bench_tracker
import tools
from tl_tools.core.db import open_db


def test_open_db_enables_wal_commits_and_closes(tmp_path: Path):
    db = tmp_path / "wal_test.db"
    with open_db(db) as conn:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        assert str(mode).lower() == "wal"
        conn.execute("CREATE TABLE items (x INTEGER)")
        conn.execute("INSERT INTO items VALUES (42)")
    # Connection must be closed and data committed
    with open_db(db) as conn:
        assert conn.execute("SELECT x FROM items").fetchone()["x"] == 42


def test_check_auth_fails_closed_after_retry():
    page = MagicMock()
    page.url = "https://trendlyne.com/markets-today-loggedin/"
    page.locator.return_value.count.side_effect = RuntimeError("Target closed")
    with pytest.raises(RuntimeError, match="Auth/CAPTCHA check failed"):
        tools._check_auth_or_challenge(page)
    assert page.wait_for_load_state.call_count == 1


def test_fetch_page_checked_raises_on_http_error_and_waits_on_ok():
    page = MagicMock()
    page.url = "https://trendlyne.com/equity/asm-gsm/"
    resp_err = MagicMock(status=502)
    page.goto.return_value = resp_err
    with patch.object(tools, "_save_debug_screenshot"):
        with pytest.raises(RuntimeError, match="HTTP 502"):
            tools.fetch_page_checked(page, "https://trendlyne.com/equity/asm-gsm/")

    resp_ok = MagicMock(status=200)
    page.goto.return_value = resp_ok
    with patch.object(tools, "_polite_pause"), patch.object(tools, "_check_auth_or_challenge") as m_auth:
        tools.fetch_page_checked(page, "https://trendlyne.com/equity/asm-gsm/", wait_selector="#asm_list_table")
    page.wait_for_selector.assert_called_once_with("#asm_list_table", timeout=10000)
    m_auth.assert_called_once_with(page)


def test_clean_numeric_series_warns_on_lakh(capsys):
    s = pd.Series(["12.5 Cr", "45 Lakh", "100"], name="MktCap")
    out = tools._clean_numeric_series(s)
    captured = capsys.readouterr()
    assert "WARNING" in captured.out and "Lakh" in captured.out
    assert out.iloc[0] == 12.5
    assert pd.isna(out.iloc[1])
    assert out.iloc[2] == 100.0


def test_bench_tracker_main_returns_real_exit_codes():
    fake_bt = MagicMock()
    with patch.object(bench_tracker, "BenchTracker", return_value=fake_bt), \
         patch.object(bench_tracker, "_detect_current_regime", return_value="NEUTRAL"):
        fake_bt.run_check.return_value = {"status": "auth_expired", "checked": 0, "total_active": 5, "errors": []}
        assert bench_tracker.main(["--check"]) == 2

        fake_bt.run_check.return_value = {"status": "ok", "checked": 4, "total_active": 5, "errors": ["timeout"]}
        assert bench_tracker.main(["--check"]) == 1

        fake_bt.run_check.return_value = {"status": "ok", "checked": 0, "total_active": 5, "errors": []}
        assert bench_tracker.main(["--check"]) == 1

        fake_bt.run_check.return_value = {"status": "ok", "checked": 5, "total_active": 5, "errors": []}
        assert bench_tracker.main(["--check"]) == 0
