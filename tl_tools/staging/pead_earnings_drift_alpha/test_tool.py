"""Offline unit test for staged tool: pead_earnings_drift_alpha."""

from __future__ import annotations

import importlib.util
from pathlib import Path


def _load_tool():
    path = Path(__file__).with_name("tool.py")
    spec = importlib.util.spec_from_file_location("staged_tool_pead_earnings_drift_alpha", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_pead_earnings_drift_alpha_ranks_and_classifies():
    mod = _load_tool()
    sample = [
        {
            "ticker": "ALPHA",
            "Durability Score": 92,
            "Valuation Score": 70,
            "Momentum Score": 72,
            "Trendlyne Momentum Score": 72.0,
            "ROE Annual %": 22.0,
            "Revenue YoY Growth %": 14.0,
            "Net Profit YoY Growth %": 18.0,
            "Net Profit Qtr Growth YoY %": 25.0,
            "Operating Profit Qtr Margin% YoY Change": 1.2,
            "Market Capitalization": 1500.0,
            "Day volume multiple of week": 2.1,
            "snapshot": {"url": "https://trendlyne.com/equity/1/ALPHA/alpha-ltd/"},
        },
        {
            "ticker": "BETA",
            "Durability Score": 50,
            "Valuation Score": 40,
            "Momentum Score": 30,
            "Trendlyne Momentum Score": 30.0,
            "ROE Annual %": 8.0,
            "Revenue YoY Growth %": -10.0,
            "Net Profit YoY Growth %": -15.0,
            "Net Profit Qtr Growth YoY %": -10.0,
            "Operating Profit Qtr Margin% YoY Change": -1.0,
            "Market Capitalization": 500.0,
            "Day volume multiple of week": 0.6,
            "snapshot": {"url": "https://trendlyne.com/equity/2/BETA/beta-ltd/"},
        },
    ]
    out = mod.run(sample, top_n=2)
    assert out["tool"] == "pead_earnings_drift_alpha"
    assert len(out["top"]) >= 1
    assert out["top"][0]["ticker"] == "ALPHA"
