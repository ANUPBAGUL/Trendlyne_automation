"""Offline unit tests for upstox_auth.py and setup_system.bat safety checks."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import upstox_auth


def test_upsert_env_var_preserves_other_keys_and_deduplicates(tmp_path: Path):
    env = tmp_path / ".env"
    env.write_text(
        "# comment\nGOOGLE_API_KEY=keep_g\nUPSTOX_ACCESS_TOKEN=old_tok\nGROQ_API_KEY=keep_q\nUPSTOX_ACCESS_TOKEN=dup_old\n",
        encoding="utf-8",
    )
    upstox_auth.upsert_env_var(env, "UPSTOX_ACCESS_TOKEN", "new_tok_123")
    content = env.read_text(encoding="utf-8")
    assert "# comment" in content
    assert "GOOGLE_API_KEY=keep_g" in content
    assert "GROQ_API_KEY=keep_q" in content
    assert content.count("UPSTOX_ACCESS_TOKEN=") == 1
    assert "UPSTOX_ACCESS_TOKEN=new_tok_123" in content


def test_upsert_env_var_creates_file_when_missing(tmp_path: Path):
    env = tmp_path / ".env"
    upstox_auth.upsert_env_var(env, "UPSTOX_ACCESS_TOKEN", "abc")
    assert env.read_text(encoding="utf-8").strip() == "UPSTOX_ACCESS_TOKEN=abc"


def test_check_token_status_handles_missing_expired_and_ok_without_leaking_secret():
    secret = "SUPER_SECRET_UPSTOX_VALUE_XYZ"

    miss = upstox_auth.check_token_status(token="")
    assert miss["status"] == "no_token" and miss["ok"] is False

    exp = upstox_auth.check_token_status(
        token=secret,
        http_get=lambda *a, **k: SimpleNamespace(status_code=401, json=lambda: {}),
    )
    assert exp["status"] == "auth_expired" and exp["ok"] is False
    assert secret not in str(exp)

    ok = upstox_auth.check_token_status(
        token=secret,
        http_get=lambda *a, **k: SimpleNamespace(
            status_code=200,
            json=lambda: {"data": {"candles": [["2026-12-24T00:00:00+05:30", 1, 2, 1, 2, 100, 0]]}},
        ),
    )
    assert ok["status"] == "ok" and ok["ok"] is True
    assert ok["latest_candle_date"] == "2026-12-24"
    assert secret not in str(ok)


def test_extract_auth_code_from_redirect_url_or_raw():
    assert upstox_auth._extract_auth_code("http://127.0.0.1:8080/callback?code=ABC123&state=xyz") == "ABC123"
    assert upstox_auth._extract_auth_code("RAWCODE99") == "RAWCODE99"
    assert upstox_auth._extract_auth_code("") == ""


def test_setup_system_bat_exists_and_contains_no_hardcoded_secrets():
    bat = Path("setup_system.bat")
    assert bat.is_file()
    txt = bat.read_text(encoding="utf-8")
    assert "upstox_auth.py" in txt
    assert "ui_server.py" in txt
    assert "bench_tracker.py --sync" in txt
    assert "127.0.0.1" in txt
    # No accidental hardcoded API keys
    for bad in ("AIza", "gsk_", "eyJ"):
        assert bad not in txt
