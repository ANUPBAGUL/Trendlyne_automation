"""Regression tests from forensic sanity audit (genuine source data & CSV aliases)."""

from __future__ import annotations

import config
import tools
import ui_server
from tl_tools.core.rules import check_red_flags


def test_extract_ticker_strips_float_dot_zero_from_bse_code():
    assert tools._extract_ticker_from_row({"NSE Code": float("nan"), "BSE Code": 515147.0}) == "515147"
    assert tools._extract_ticker_from_row({"NSE Code": float("nan"), "BSE Code": "515147.0"}) == "515147"
    assert tools._extract_ticker_from_row({"NSE Code": "INFY", "BSE Code": 500209.0}) == "INFY"


def test_check_red_flags_reads_real_trendlyne_short_csv_headers():
    bundle = {
        "metrics": {
            "Durability Score": 70,
            "PAT YoY Gr Qtr%": -28.5,
            "Debt/Equity": 2.1,
            "Prom Pledge Qtr%": 32.0,
        },
        "snapshot": {
            "url": "https://trendlyne.com/equity/123/TESTCO/testco/",
            "technicals_summary": "50 DMA: 100 | Day RSI: 50",
        },
    }
    codes = {f["code"] for f in check_red_flags(bundle)}
    assert "SHARP_PROFIT_DROP" in codes
    assert "HIGH_DEBT" in codes
    assert "HIGH_PROMOTER_PLEDGE" in codes


def test_ui_config_screeners_exposes_all_profiles():
    payload = ui_server.api_config_screeners()
    assert set(payload["screeners"].keys()) == set(config.SCREENERS.keys())
    assert set(payload["profiles"].keys()) == set(config.SCREENERS.keys())
    assert len(payload["screeners"]) == 13
