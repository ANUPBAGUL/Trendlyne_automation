"""Offline unit tests for rich Market Pulse parsing, Upstox internals, and regime data_quality honesty."""

from __future__ import annotations

from datetime import date, timedelta

from tl_tools.approved import market_pulse, upstox_data
from tl_tools.core.rules import compute_market_regime

_REAL_TRENDLYNE_SAMPLE = """
NIFTY 50
24 Dec, 2026 3:31 PM (IST)
25280.40 -245.60 (-0.96%)
8
42
BSE SENSEX
24 Dec, 2026 3:59 PM (IST)
82179.20 -786.13 (-0.95%)
1
29
GIFT NIFTY
24 Dec, 2026 9:59 PM (IST)
25373.00 68.50 (0.27%)
Gift Nifty is trading 0.37% higher than NIFTY 50
FII / DII ACTIVITY
Dec. 24, 2026
FII
₹-1855.15 Cr
DII
₹2211.20 Cr
SECTOR HEATMAP
VIEW ALL
Software & Serv...
-1.89%
FMCG
-1.64%
Metals & Mining
1.12%
NEW 52 WEEK HIGH
VIEW ALL
4.58
COHANCE
AEGISVOPAK
DATAPATTNS
NEW 52 WEEK LOW
VIEW ALL
0.22
CREDITACC
TIINDIA
IRCTC
"""


def test_parse_market_pulse_extracts_real_breadth_gift_sectors_and_52w():
    pulse = market_pulse.parse_market_pulse_from_text(_REAL_TRENDLYNE_SAMPLE)
    assert pulse["indices"]["NIFTY50"] == "-0.96%"
    assert pulse["indices"]["SENSEX"] == "-0.95%"
    assert pulse["indices"]["GIFT_NIFTY"] == "+0.27%"
    assert pulse["breadth"] == {"advances": 8, "declines": 42, "ratio": 0.19}
    assert pulse["sensex_breadth"] == {"advances": 1, "declines": 29, "ratio": 0.03}
    assert pulse["fii_dii_net_cr"] == {"fii": -1855.15, "dii": 2211.2}
    assert "Metals & Mining (+1.12%)" in pulse["top_sectors"]
    assert "Software & Serv... (-1.89%)" in pulse["weak_sectors"]
    assert pulse["new_52w_high"] == ["COHANCE", "AEGISVOPAK", "DATAPATTNS"]
    assert pulse["new_52w_low"] == ["CREDITACC", "TIINDIA", "IRCTC"]
    assert "0.37% higher" in pulse["gift_nifty_note"]


def _candles(start_px: float, step: float, n: int = 210):
    d = date(2026, 1, 1)
    out = []
    for i in range(n):
        while d.weekday() >= 5:
            d += timedelta(days=1)
        px = start_px + i * step
        out.append({"date": d.isoformat(), "open": px, "high": px * 1.01, "low": px * 0.99, "close": px, "volume": 1000.0})
        d += timedelta(days=1)
    return out


def test_fetch_market_internals_populates_vix_broad_and_sorted_sectors():
    def fake_fetch(key: str):
        if key == upstox_data.INDIA_VIX_KEY:
            return _candles(14.0, 0.02, 20), "ok"
        if key == "NSE_INDEX|Nifty Metal":
            return _candles(100.0, 0.5), "ok"
        if key == "NSE_INDEX|Nifty IT":
            return _candles(100.0, -0.1), "ok"
        return _candles(100.0, 0.1), "ok"

    res = upstox_data.fetch_market_internals(candle_fetcher=fake_fetch)
    assert res["status"] == "ok"
    assert res["india_vix"] is not None
    assert "MIDCAP100" in res["broad_indices"]
    assert "SMALLCAP250" in res["broad_indices"]
    assert "BANKNIFTY" in res["broad_indices"]
    assert res["sector_rotation"][0]["sector"] == "METAL"
    assert res["sector_rotation"][-1]["sector"] == "IT"


def test_compute_market_regime_reports_honest_missing_signals_and_data_quality():
    shallow = {
        "indices": {"NIFTY50": "-0.96%"},
        "fii_dii_net_cr": {"fii": 14.33, "dii": 160.5},
        "nifty_trend": {"pct_vs_dma50": 3.18, "pct_vs_dma200": 6.29},
        "tickertape_mmi": {"value": 56.24, "zone": "GREED"},
    }
    r_shallow = compute_market_regime(shallow)
    assert r_shallow["data_quality"] == "partial"
    assert "breadth" in r_shallow["missing_signals"]
    assert "india_vix" in r_shallow["missing_signals"]

    full = {
        **shallow,
        "breadth": {"advances": 8, "declines": 42, "ratio": 0.19},
        "india_vix": 15.2,
        "fii_dii_net_cr": {"fii": -1855.15, "dii": 2211.2},
    }
    r_full = compute_market_regime(full)
    assert r_full["data_quality"] == "complete"
    assert r_full["missing_signals"] == []
    assert r_full["stance"] == "RISK_OFF"
