"""Offline unit test for approved tool: ocf_compounders_5y."""

from __future__ import annotations

import importlib.util
from pathlib import Path


def _load_tool():
    path = Path(__file__).with_name("tool.py")
    spec = importlib.util.spec_from_file_location("approved_tool_ocf_compounders_5y", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_ocf_compounders_5y_filters_and_ranks():
    mod = _load_tool()
    sample = [
        {
            "ticker": "ALPHA",
            "Durability Score": 72,
            "Valuation Score": 60,
            "Market Cap": 5000,
            "CFO Annual": 400,
            "Operating Cash Flow 3Yr Growth %": 15.0,
            "Dividend Yield %": 1.0,
            "Debt/Equity": 0.6,
            "snapshot": {"url": "https://trendlyne.com/equity/1/ALPHA/alpha-ltd/"},
        },
        {
            "ticker": "GAMMA",
            "Durability Score": 90,
            "Valuation Score": 75,
            "Market Cap": 12000,
            "CFO Annual": 1200,
            "Operating Cash Flow 3Yr Growth %": 30.0,
            "Dividend Yield %": 2.5,
            "Debt/Equity": 0.1,
            "snapshot": {"url": "https://trendlyne.com/equity/3/GAMMA/gamma-ltd/"},
        },
        {
            "ticker": "BETA",
            "Durability Score": 50,
            "Valuation Score": 40,
            "Market Cap": 800,
            "CFO Annual": -100,
            "Operating Cash Flow 3Yr Growth %": -5.0,
            "Dividend Yield %": 0.0,
            "snapshot": {"url": "https://trendlyne.com/equity/2/BETA/beta-ltd/"},
        },
    ]
    out = mod.run(sample, top_n=5)
    assert out["tool"] == "ocf_compounders_5y"
    assert out["filtered_count"] == 2
    assert [r["ticker"] for r in out["top"]] == ["GAMMA", "ALPHA"]
