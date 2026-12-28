"""Offline unit test for approved plugin: debt_reduction_rerating."""

from __future__ import annotations

import importlib.util
from pathlib import Path


def _load_tool():
    path = Path(__file__).with_name("tool.py")
    spec = importlib.util.spec_from_file_location("staged_tool_debt_reduction_rerating", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_debt_reduction_rerating_applies_spec_filters_and_ranks():
    mod = _load_tool()
    sample = [
        {
            "ticker": "ALPHA",
            "Durability Score": 78,
            "Valuation Score": 65,
            "Momentum Score": 55,
            "Market Cap": 2200,
            "Long Term Debt To Equity Annual": 0.25,
            "Long Term Debt To Equity Annual 1Yr Ago": 0.55,
            "Interest Coverage Ratio Annual": 5.5,
            "Net Profit Annual YoY Growth %": 24.0,
            "snapshot": {"url": "https://trendlyne.com/equity/1/ALPHA/alpha-ltd/"},
        },
        {
            "ticker": "BETA",
            "Durability Score": 45,
            "Valuation Score": 40,
            "Momentum Score": 30,
            "Market Cap": 100,
            "Long Term Debt To Equity Annual": 1.2,
            "Long Term Debt To Equity Annual 1Yr Ago": 0.9,
            "Interest Coverage Ratio Annual": 1.5,
            "Net Profit Annual YoY Growth %": 4.0,
            "snapshot": {"url": "https://trendlyne.com/equity/2/BETA/beta-ltd/"},
        },
    ]
    out = mod.run(sample, top_n=2)
    assert out["tool"] == "debt_reduction_rerating"
    assert out["filtered_count"] == 1
    assert len(out["top"]) == 1
    assert out["top"][0]["ticker"] == "ALPHA"
    assert mod.SIGNATURE_COLUMNS
