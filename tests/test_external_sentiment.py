"""Offline unit tests for tl_tools.approved.external_sentiment & regime scoring."""

from __future__ import annotations

from pathlib import Path

from tl_tools.approved import external_sentiment
from tl_tools.core.cache import TTLCache
from tl_tools.core.rules import compute_market_regime
from tl_tools.registry import render_tool_menu


def test_parse_tickertape_mmi_and_zones():
    payload = {
        "success": True,
        "data": {
            "indicator": 53.8303,
            "date": "2026-12-23T14:20:00.986Z",
            "trin": 0.9039,
            "lastDay": {"indicator": 49.12},
            "lastWeek": {"indicator": 41.5},
        },
    }
    out = external_sentiment.parse_tickertape_mmi(payload)
    assert out["status"] == "ok"
    assert out["value"] == 53.83
    assert out["zone"] == "GREED"
    assert out["prev_day"] == 49.12
    assert out["prev_week"] == 41.5
    assert out["trin"] == 0.9

    assert external_sentiment.classify_mmi_zone(22) == "EXTREME_FEAR"
    assert external_sentiment.classify_mmi_zone(40) == "FEAR"
    assert external_sentiment.classify_mmi_zone(60) == "GREED"
    assert external_sentiment.classify_mmi_zone(78) == "EXTREME_GREED"


def test_parse_cnn_fear_greed():
    payload = {
        "fear_and_greed": {
            "score": 49.657,
            "rating": "neutral",
            "timestamp": "2026-12-23T16:53:59+00:00",
            "previous_close": 44.11,
            "previous_1_week": 28.2,
            "previous_1_month": 14.88,
        }
    }
    out = external_sentiment.parse_cnn_fear_greed(payload)
    assert out["status"] == "ok"
    assert out["score"] == 49.66
    assert out["rating"] == "neutral"
    assert out["prev_1w"] == 28.2
    assert out["prev_1m"] == 14.88


def test_fetch_caches_and_degrades_gracefully(tmp_path: Path):
    calls = []

    class FakeResp:
        def __init__(self, code, data):
            self.status_code = code
            self._data = data

        def json(self):
            return self._data

    def fake_get(url, headers=None, timeout=12):
        calls.append(url)
        if "tickertape" in url:
            return FakeResp(200, {"data": {"indicator": 22.5, "date": "2026-12-23T10:00:00Z"}})
        return FakeResp(403, {})

    cache = TTLCache(db_path=tmp_path / "cache.db")
    r1 = external_sentiment.fetch_external_sentiment(cache=cache, http_get=fake_get)
    assert r1["status"] == "ok"
    assert r1["tickertape_mmi"]["zone"] == "EXTREME_FEAR"
    assert r1["cnn_fear_greed"] == {}
    assert len(calls) == 2

    # Tickertape hits cache; CNN retries cleanly
    r2 = external_sentiment.fetch_tickertape_mmi(cache=cache, http_get=fake_get)
    assert r2["cache_hit"] is True
    assert len(calls) == 2

    # force_refresh=True bypasses cache
    r3 = external_sentiment.fetch_external_sentiment(cache=cache, force_refresh=True, http_get=fake_get)
    assert r3["tickertape_mmi"]["cache_hit"] is False
    assert len(calls) == 4


def test_market_regime_uses_mmi_and_cnn():
    r_greed = compute_market_regime(
        {
            "indices": {"NIFTY50": "+0.6%"},
            "tickertape_mmi": {"value": 81.2, "zone": "EXTREME_GREED"},
            "cnn_fear_greed": {"score": 20.0, "rating": "extreme fear"},
        }
    )
    joined = " ".join(r_greed["reasons"])
    assert "size-down caution (0.75x)" in joined
    assert "US CNN F&G Extreme Fear" in joined
    assert r_greed["score"] < 1.0  # US fear dampens risk-on reading; MMI >= 75 sizes down instead of blocking
    assert r_greed["mmi_value"] == 81.2

    assert "external_sentiment()" in render_tool_menu()
