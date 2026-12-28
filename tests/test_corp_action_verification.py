"""Offline tests for NSE corporate-action parsing, matching & technical annotation."""

from __future__ import annotations

from pathlib import Path

import pytest

from tl_tools.approved import nse_corporate_actions
from tl_tools.core import corp_actions
from tl_tools.core.cache import TTLCache


_PAYLOAD = [
    {
        "symbol": "SPAL",
        "comp": "S. P. Apparels Limited",
        "isin": "INE212I01016",
        "exDate": "10-Dec-2026",
        "recDate": "10-Dec-2026",
        "subject": "Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 2/- Per Share",
    },
    {
        "symbol": "BONUSCO",
        "comp": "Bonus Co Ltd",
        "isin": "INE000A01011",
        "exDate": "15-Dec-2026",
        "recDate": "16-Dec-2026",
        "subject": "Bonus 1:1",
    },
    {
        "symbol": "DIVCO",
        "comp": "Dividend Co Ltd",
        "isin": "INE000A01012",
        "exDate": "20-Dec-2026",
        "recDate": "20-Dec-2026",
        "subject": "Interim Dividend - Rs 5 Per Share",
    },
    {
        "symbol": "RIGHTSCO",
        "comp": "Rights Co Ltd",
        "isin": "INE000A01013",
        "exDate": "22-Dec-2026",
        "recDate": "23-Dec-2026",
        "subject": "Rights 51:290 @ Premium Rs 73/-",
    },
]


def test_parse_nse_corporate_actions_classifies_and_normalizes_dates():
    events = corp_actions.parse_nse_corporate_actions(_PAYLOAD)
    assert len(events) == 4
    by_sym = {e["symbol"]: e for e in events}
    split = by_sym["SPAL"]
    assert split["type"] == "SPLIT"
    assert split["price_affecting"] is True
    assert split["ex_date"] == "2026-12-10"
    assert split["expected_jump_pct"] == pytest.approx(-80.0, abs=0.1)
    bonus = by_sym["BONUSCO"]
    assert bonus["type"] == "BONUS"
    assert bonus["ratio"] == "1:1"
    assert bonus["expected_jump_pct"] == pytest.approx(-50.0, abs=0.1)
    assert by_sym["DIVCO"]["type"] == "DIVIDEND" and by_sym["DIVCO"]["price_affecting"] is False
    assert by_sym["RIGHTSCO"]["type"] == "RIGHTS" and by_sym["RIGHTSCO"]["price_affecting"] is True
    assert corp_actions.parse_nse_corporate_actions([{}, "bad", None]) == []


def test_match_corp_action_to_jump_verified_mismatch_and_unavailable():
    events = corp_actions.parse_nse_corporate_actions(_PAYLOAD)
    ok = corp_actions.match_corp_action_to_jump("SPAL", "2026-12-10", -80.0, events)
    assert ok["verified"] is True
    assert ok["status"] == "VERIFIED"
    assert ok["matched_event"]["type"] == "SPLIT"

    far = corp_actions.match_corp_action_to_jump("SPAL", "2026-12-25", -80.0, events, window_days=5)
    assert far["verified"] is False
    assert far["status"] == "UNVERIFIED"

    div = corp_actions.match_corp_action_to_jump("DIVCO", "2026-12-20", -50.0, events)
    assert div["verified"] is False

    mismatch = corp_actions.match_corp_action_to_jump("BONUSCO", "2026-12-15", -10.0, events)
    assert mismatch["verified"] is False
    assert mismatch["status"] == "RATIO_MISMATCH"

    unavail = corp_actions.match_corp_action_to_jump("SPAL", "2026-12-10", -80.0, None)
    assert unavail["status"] == "UNAVAILABLE" and unavail["verified"] is False


def test_feed_fetch_and_verify_technical_annotation(tmp_path: Path):
    cache = TTLCache(db_path=tmp_path / "ca_cache.db")
    calls = {"n": 0}

    class FakeResp:
        status_code = 200

        def json(self):
            return _PAYLOAD

    def fake_get(url, headers=None, timeout=15):
        calls["n"] += 1
        assert "corporates-corporateActions" in url
        assert "from_date=" in url and "to_date=" in url
        return FakeResp()

    feed = nse_corporate_actions.fetch_corporate_actions(
        "2026-12-01", "2026-12-31", cache=cache, http_get=fake_get
    )
    assert feed["status"] == "ok"
    assert feed["count"] == 4
    # second call hits cache
    feed2 = nse_corporate_actions.fetch_corporate_actions(
        "2026-12-01", "2026-12-31", cache=cache, http_get=fake_get
    )
    assert feed2["cache_hit"] is True and calls["n"] == 1

    tech = {
        "corp_action_suspect": True,
        "corp_action_date": "2026-12-10",
        "corp_action_jump_pct": -80.0,
        "technicals_summary": "CORP_ACTION_SUSPECT (-80.0% on 2026-12-10) | 50 DMA: 100",
        "swing_signal": "CORP_ACTION_SUSPECT",
    }
    out = nse_corporate_actions.verify_technical_corp_action(
        tech,
        "SPAL",
        cache=cache,
        http_get=fake_get,
    )
    assert out["corp_action_suspect"] is True
    assert out["corp_action_verified"] is True
    assert out["corp_action_status"] == "VERIFIED"
    assert out["corp_action_type"] == "SPLIT"
    assert "VERIFIED" in out["technicals_summary"]

    # feed available with no matching action: keep fail-closed suspect but mark unverified market move
    tech2 = {
        "corp_action_suspect": True,
        "corp_action_date": "2026-12-28",
        "corp_action_jump_pct": -40.0,
        "technicals_summary": "CORP_ACTION_SUSPECT",
        "swing_signal": "CORP_ACTION_SUSPECT",
    }
    out2 = nse_corporate_actions.verify_technical_corp_action(
        tech2, "NOMATCH", cache=cache, http_get=fake_get
    )
    assert out2["corp_action_suspect"] is True
    assert out2["corp_action_verified"] is False
    assert out2["corp_action_status"] == "UNVERIFIED_MARKET_MOVE"

    # no suspect -> untouched (no fetch)
    plain = {"corp_action_suspect": False, "technicals_summary": "ok"}
    assert nse_corporate_actions.verify_technical_corp_action(plain, "SPAL", cache=cache, http_get=fake_get) == plain
