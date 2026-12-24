"""Offline tests for NSE upcoming event calendar & BINARY_EVENT_NEAR guard."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

from tl_tools.approved import upcoming_events
from tl_tools.core.rules import check_red_flags, compute_position_sizing_cap


def test_parse_normalize_and_filter_upcoming_events():
    raw = [
        {"symbol": "BFUTILITIE", "purpose": "Financial Results", "bm_desc": "Unaudited Q2 results", "date": "25-Dec-2026"},
        {"symbol": "BFUTILITIE", "purpose": "Financial Results", "bm_desc": "Duplicate date/purpose", "date": "25-Dec-2026"},
        {"symbol": "LATERCO", "purpose": "Financial Results", "bm_desc": "Q3 results", "date": "10-Jan-2027"},
        {"symbol": "OLDCO", "purpose": "Dividend", "bm_desc": "Past meeting", "date": "20-Dec-2026"},
    ]
    by_tk = upcoming_events.normalize_nse_calendar_rows(raw)
    assert len(by_tk["BFUTILITIE"]) == 1
    assert by_tk["BFUTILITIE"][0]["is_binary"] is True

    cal = {"by_ticker": by_tk}
    ev_soon = upcoming_events.get_ticker_upcoming_events("bfutilitie", cal, max_days=14, today=date(2026, 12, 24))
    assert len(ev_soon) == 1 and ev_soon[0]["days_away"] == 1
    assert upcoming_events.get_ticker_upcoming_events("LATERCO", cal, max_days=14, today=date(2026, 12, 24)) == []
    assert upcoming_events.get_ticker_upcoming_events("OLDCO", cal, max_days=14, today=date(2026, 12, 24)) == []


def test_fetch_upcoming_calendar_graceful_degrade_and_ok(tmp_path):
    from tl_tools.core.cache import TTLCache

    cache = TTLCache(tmp_path / "cache.db")

    class FakeSessionOK:
        def get(self, url, **_kw):
            if "api/event-calendar" in url:
                return SimpleNamespace(
                    status_code=200,
                    json=lambda: [{"symbol": "TCS", "purpose": "Financial Results", "bm_desc": "Q3 FY27", "date": "28-Dec-2026"}],
                )
            return SimpleNamespace(status_code=200, json=lambda: {})

    res = upcoming_events.fetch_upcoming_event_calendar(cache=cache, http_session=FakeSessionOK(), force_refresh=True)
    assert res["status"] == "ok" and res["count"] == 1
    hit = upcoming_events.fetch_upcoming_event_calendar(cache=cache, http_session=FakeSessionOK())
    assert hit["cache_hit"] is True

    class FakeSessionBlocked:
        def get(self, _url, **_kw):
            return SimpleNamespace(status_code=403, json=lambda: {})

    blocked = upcoming_events.fetch_upcoming_event_calendar(cache=cache, http_session=FakeSessionBlocked(), force_refresh=True)
    assert blocked["status"] == "unavailable" and blocked["reason"] == "http_403"


def test_binary_event_near_red_flag_and_size_cap():
    bundle = {
        "metrics": {},
        "snapshot": {"url": "https://trendlyne.com/equity/1/TCS/tcs/"},
        "upcoming_events": [{"date": "2026-12-27", "days_away": 3, "purpose": "Financial Results", "is_binary": True}],
    }
    flags = check_red_flags(bundle)
    codes = {f["code"]: f["severity"] for f in flags}
    assert codes["BINARY_EVENT_NEAR"] == "warning"
    cap = compute_position_sizing_cap(bundle, {"stance": "RISK_ON"}, flags)
    assert cap["max_size_tier"] == "HALF"

    # Event > 7 days away should NOT trigger BINARY_EVENT_NEAR
    far = {**bundle, "upcoming_events": [{"date": "2027-01-05", "days_away": 12, "purpose": "Financial Results", "is_binary": True}]}
    assert "BINARY_EVENT_NEAR" not in {f["code"] for f in check_red_flags(far)}
