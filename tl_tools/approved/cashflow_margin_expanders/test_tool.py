"""Offline unit test for approved plugin: cashflow_margin_expanders."""

from __future__ import annotations

import importlib.util
from pathlib import Path


def _load_tool():
    path = Path(__file__).with_name("tool.py")
    spec = importlib.util.spec_from_file_location("staged_tool_cashflow_margin_expanders", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_cashflow_margin_expanders_applies_spec_filters_and_ranks():
    mod = _load_tool()
    sample = [
        {
            "ticker": "ALPHA",
            "Durability Score": 92,
            "Valuation Score": 70,
            "Momentum Score": 72,
            "Market Cap": 1500,
            "Cash from Operating Activity Annual": 900,
            "Operating Cash Flow 3Yr Growth %": 18.0,
            "Operating Profit Qtr Margin% YoY Change": 1.2,
            "Revenue Growth Qtr YoY %": 12.0,
            "Total Debt to Total Equity Annual": 0.2,
            "snapshot": {"url": "https://trendlyne.com/equity/1/ALPHA/alpha-ltd/"},
        },
        {
            "ticker": "BETA",
            "Durability Score": 50,
            "Valuation Score": 40,
            "Momentum Score": 30,
            "Market Cap": 100,
            "Cash from Operating Activity Annual": -20,
            "Operating Cash Flow 3Yr Growth %": 2.0,
            "Operating Profit Qtr Margin% YoY Change": -1.0,
            "Revenue Growth Qtr YoY %": -5.0,
            "Total Debt to Total Equity Annual": 1.5,
            "snapshot": {"url": "https://trendlyne.com/equity/2/BETA/beta-ltd/"},
        },
    ]
    out = mod.run(sample, top_n=2)
    assert out["tool"] == "cashflow_margin_expanders"
    assert out["filtered_count"] == 1
    assert len(out["top"]) == 1
    assert out["top"][0]["ticker"] == "ALPHA"
    assert mod.SIGNATURE_COLUMNS
