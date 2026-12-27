"""Offline unit tests for read-only Upstox V3 data tool and journal_review.py."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from journal_review import compute_review_rows, render_review_markdown, save_reviews_summary, summarize_reviews_by_track
from tl_tools.approved.upstox_data import (
    NIFTY50_KEY,
    check_radar_price_triggers,
    compute_technicals_from_candles,
    fetch_daily_candles,
    resolve_instrument_key,
)
from tl_tools.core.cache import TTLCache


def _make_candles(closes: list[float], vols: list[float] | None = None, start: date = date(2026, 1, 1)):
    out = []
    for i, c in enumerate(closes):
        v = vols[i] if vols else 100000.0
        out.append(
            {
                "date": (start + timedelta(days=i)).isoformat(),
                "open": c * 0.99,
                "high": c * 1.01,
                "low": c * 0.98,
                "close": c,
                "volume": v,
            }
        )
    return out


def test_resolve_instrument_key_from_isin_and_index():
    assert resolve_instrument_key("INFY", isin="INE009A01021") == "NSE_EQ|INE009A01021"
    assert resolve_instrument_key("NIFTY50") == NIFTY50_KEY
    assert resolve_instrument_key("UNKNOWN", isin="BAD") is None
    assert resolve_instrument_key("CUSTOM", instrument_map={"CUSTOM": "NSE_EQ|INE123A01011"}) == "NSE_EQ|INE123A01011"


def test_fetch_daily_candles_handles_missing_expired_and_caches(tmp_path: Path):
    cache = TTLCache(db_path=tmp_path / "upstox_cache.db")

    # No token -> graceful fallback
    c, status = fetch_daily_candles("NSE_EQ|INE009A01021", token="", cache=cache)
    assert c == [] and status == "no_token"

    # Expired token (HTTP 401) -> graceful auth_expired
    c401, s401 = fetch_daily_candles(
        "NSE_EQ|INE009A01021",
        token="secret_tok",
        http_get=lambda *a, **kw: SimpleNamespace(status_code=401),
    )
    assert c401 == [] and s401 == "auth_expired"

    # Success + cache hit
    raw = [
        ["2026-12-22T00:00:00+05:30", 100, 105, 99, 104, 50000, 0],
        ["2026-12-21T00:00:00+05:30", 98, 101, 97, 100, 40000, 0],
    ]
    calls = {"n": 0}

    def ok_get(url, headers=None, timeout=15):
        calls["n"] += 1
        assert "/v3/historical-candle/" in url
        assert headers["Authorization"] == "Bearer secret_tok"
        return SimpleNamespace(status_code=200, json=lambda: {"data": {"candles": raw}})

    candles, s_ok = fetch_daily_candles("NSE_EQ|INE009A01021", token="secret_tok", cache=cache, http_get=ok_get)
    assert s_ok == "ok"
    assert [x["date"] for x in candles] == ["2026-12-21", "2026-12-22"]  # sorted ascending
    cached, s_hit = fetch_daily_candles("NSE_EQ|INE009A01021", token="secret_tok", cache=cache, http_get=ok_get)
    assert s_hit == "cache_hit" and len(cached) == 2 and calls["n"] == 1


def test_compute_technicals_breakout_and_falling_knife():
    # Steady uptrend + breakout volume spike
    up_closes = [100.0 + i * 0.5 for i in range(219)] + [215.0]
    up_vols = [100000.0] * 219 + [280000.0]
    bench_closes = [1000.0 + i * 1.0 for i in range(220)]
    tech_up = compute_technicals_from_candles(_make_candles(up_closes, up_vols), _make_candles(bench_closes))
    assert tech_up["status"] == "ok"
    assert tech_up["swing_signal"] == "BREAKOUT_VOLUME"
    assert tech_up["vol_ratio_20d"] == 2.8
    assert tech_up["rs_vs_nifty_1m"] is not None
    assert "50 DMA:" in tech_up["technicals_summary"]

    # Steep downtrend -> FALLING_KNIFE
    down_closes = [200.0 - i * 1.2 for i in range(80)]
    tech_down = compute_technicals_from_candles(_make_candles(down_closes))
    assert tech_down["swing_signal"] == "FALLING_KNIFE"
    assert tech_down["rsi_14"] < 35.0
    assert tech_down["macd"] < 0


def test_check_radar_price_triggers_detects_dma_and_rsi():
    entries = [
        {"ticker": "AAA", "revisit_trigger": "Reclaim above 50 DMA"},
        {"ticker": "BBB", "revisit_trigger": "RSI above 50"},
        {"ticker": "CCC", "revisit_trigger": "Close below ₹95"},
    ]
    tech_map = {
        "AAA": {"status": "ok", "ltp": 110.0, "dma_50": 105.0, "rsi_14": 54.0},
        "BBB": {"status": "ok", "ltp": 90.0, "dma_50": 100.0, "rsi_14": 42.0},
        "CCC": {"status": "ok", "ltp": 94.0, "dma_50": 100.0, "rsi_14": 39.0},
    }
    fired = check_radar_price_triggers(entries, tech_map)
    assert [f["ticker"] for f in fired] == ["AAA", "CCC"]


def test_check_radar_price_triggers_structured_rules_and_unicode_dash():
    entries = [
        # Exact JAYBARMARU regression: non-breaking hyphen U+2011 in "50‑day MA"
        {
            "ticker": "JAYBARMARU",
            "revisit_trigger": "Price closes above 50\u2011day MA",
            "trigger_rule_json": '{"kind": "price_above", "value": 122.49, "dma": 50, "min_vol_ratio": null}',
        },
        # Same prose without structured rule must NOT parse "50" as ₹50
        {
            "ticker": "PROSE_ONLY",
            "revisit_trigger": "Price closes above 50\u2011day MA",
        },
        # Structured rule with min_vol_ratio must respect volume filter
        {
            "ticker": "LOWVOL",
            "revisit_trigger": "Break above 100",
            "trigger_rule_json": '{"kind": "price_above", "value": 100.0, "min_vol_ratio": 1.2}',
        },
        # Manual fundamental must never fire via prose fallback
        {
            "ticker": "MANUAL",
            "revisit_trigger": "Price above 50 with strong Q3 margins",
            "trigger_rule_json": '{"kind": "manual_fundamental", "note": "Q3 margins"}',
        },
        # Valid structured reclaim above 50 DMA with sufficient volume
        {
            "ticker": "GOOD",
            "revisit_trigger": "Price closes above 50\u2011day MA",
            "trigger_rule_json": '{"kind": "dma_reclaim", "dma": 50, "min_vol_ratio": 1.2}',
        },
    ]
    tech_map = {
        "JAYBARMARU": {"status": "ok", "ltp": 108.85, "dma_50": 122.49, "vol_ratio_20d": 0.8},
        "PROSE_ONLY": {"status": "ok", "ltp": 108.85, "dma_50": 122.49, "vol_ratio_20d": 0.8},
        "LOWVOL": {"status": "ok", "ltp": 105.0, "dma_50": 95.0, "vol_ratio_20d": 0.6},
        "MANUAL": {"status": "ok", "ltp": 105.0, "dma_50": 95.0, "vol_ratio_20d": 2.0},
        "GOOD": {"status": "ok", "ltp": 125.0, "dma_50": 122.0, "vol_ratio_20d": 1.4},
    }
    fired = check_radar_price_triggers(entries, tech_map)
    assert [f["ticker"] for f in fired] == ["GOOD"]
    assert "reclaimed 50 DMA" in fired[0]["reasons"][0]


def test_journal_review_computes_excess_return_vs_nifty():
    run_date = (datetime.now() - timedelta(days=100)).strftime("%Y-%m-%d")
    entries = [
        {
            "run_date": run_date,
            "ticker": "INFY",
            "track": "long_term",
            "action": "PRIORITY_WATCHLIST",
            "ltp_at_call": 100.0,
            "user_decision": "approved",
        }
    ]
    start = datetime.fromisoformat(run_date).date()
    stock_candles = _make_candles([100.0 + i * 0.25 for i in range(110)], start=start)
    nifty_candles = _make_candles([1000.0 + i * 1.0 for i in range(110)], start=start)

    rows = compute_review_rows(
        entries,
        horizon_days=90,
        candle_fetcher=lambda _k: stock_candles,
        nifty_candles=nifty_candles,
        isin_map={"INFY": "INE009A01021"},
    )
    assert len(rows) == 1
    assert rows[0]["stock_ret_pct"] == 22.5
    assert rows[0]["nifty_ret_pct"] == 9.0
    assert rows[0]["excess_ret_pct"] == 13.5
    md = render_review_markdown(rows, token_status="ok")
    assert "+13.50%" in md


def test_save_reviews_summary_writes_by_track_feedback_json(tmp_path: Path):
    import json

    rows = [
        {"track": "long_term", "excess_ret_pct": 10.0},
        {"track": "long_term", "excess_ret_pct": -2.0},
        {"track": "swing", "excess_ret_pct": 6.0},
        {"track": "swing", "excess_ret_pct": None},
    ]
    summary = summarize_reviews_by_track(rows)
    assert summary["scored_rows"] == 3
    assert summary["by_track"]["long_term"] == {"count": 2, "avg_excess_pct": 4.0, "win_rate_pct": 50.0}
    assert summary["by_track"]["swing"] == {"count": 1, "avg_excess_pct": 6.0, "win_rate_pct": 100.0}

    out = save_reviews_summary(rows, out_path=tmp_path / "journal_reviews.json")
    loaded = json.loads(out.read_text(encoding="utf-8"))
    assert loaded["by_track"]["swing"]["avg_excess_pct"] == 6.0
