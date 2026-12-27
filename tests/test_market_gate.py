"""Offline tests for the holiday-free Upstox NIFTY 50 bar-change gate."""

from __future__ import annotations

from pathlib import Path

import bench_tracker
from tl_tools.approved import upstox_data
from tl_tools.core.cache import TTLCache


def test_market_session_gate_detects_new_session_holiday_and_fail_open(tmp_path: Path):
    cache = TTLCache(db_path=tmp_path / "c.db")

    # First run (no marker yet) -> changed=True
    g1 = upstox_data.check_market_session_changed(
        "scan",
        cache=cache,
        candle_fetcher=lambda: ([{"date": "2026-12-24", "close": 25526.0}], "ok"),
    )
    assert g1["changed"] is True
    assert g1["status"] == "new_session"
    upstox_data.mark_market_session_seen("scan", g1["latest_bar_date"], close=g1["latest_close"], cache=cache)

    # Same bar date (NSE holiday / weekend) -> changed=False (skip!)
    g2 = upstox_data.check_market_session_changed(
        "scan",
        cache=cache,
        candle_fetcher=lambda: ([{"date": "2026-12-24", "close": 25526.0}], "ok"),
    )
    assert g2["changed"] is False
    assert g2["status"] == "holiday_or_unchanged"

    # Next trading day -> changed=True
    g3 = upstox_data.check_market_session_changed(
        "scan",
        cache=cache,
        candle_fetcher=lambda: ([{"date": "2026-12-28", "close": 25610.0}], "ok"),
    )
    assert g3["changed"] is True
    assert g3["latest_bar_date"] == "2026-12-28"

    # Expired token / network failure -> fail-open (changed=None, never wrongly skips)
    g4 = upstox_data.check_market_session_changed(
        "scan",
        cache=cache,
        candle_fetcher=lambda: ([], "auth_expired"),
    )
    assert g4["changed"] is None
    assert g4["status"] == "unavailable"


def test_bench_cli_skip_if_unchanged_skips_run_check(monkeypatch, capsys):
    called = {"run_check": False}

    class _FakeBT:
        def run_check(self, **kwargs):
            called["run_check"] = True
            return {"status": "ok"}

    monkeypatch.setattr(bench_tracker, "BenchTracker", lambda: _FakeBT())
    monkeypatch.setattr(
        upstox_data,
        "check_market_session_changed",
        lambda scope="bench": {
            "changed": False,
            "status": "holiday_or_unchanged",
            "latest_bar_date": "2026-12-24",
            "last_seen_bar_date": "2026-12-24",
            "reason": "Holiday/no new trading session",
        },
    )
    rc = bench_tracker.main(["--check", "--skip-if-unchanged"])
    assert rc == 0
    assert called["run_check"] is False
    assert "Holiday/no new trading session" in capsys.readouterr().out
