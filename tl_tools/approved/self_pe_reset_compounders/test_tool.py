"""Offline unit test for approved tool: self_pe_reset_compounders."""

from __future__ import annotations

import importlib.util
from pathlib import Path


def _load_tool():
    path = Path(__file__).with_name("tool.py")
    spec = importlib.util.spec_from_file_location("approved_tool_self_pe_reset_compounders", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_self_pe_reset_compounders_filters_and_ranks():
    mod = _load_tool()
    sample = [
        {
            "ticker": "ALPHA",
            "Durability Score": 72,
            "Valuation Score": 60,
            "Momentum Score": 72,
            "Market Cap": 5000,
            "ROE Annual %": 18.0,
            "PE TTM": 20.0,
            "PE 3Yr Average": 24.0,
            "PE 5Yr Average": 25.0,
            "PE 10Yr Average": 26.0,
            "snapshot": {"url": "https://trendlyne.com/equity/1/ALPHA/alpha-ltd/"},
        },
        {
            "ticker": "GAMMA",
            "Durability Score": 88,
            "Valuation Score": 82,
            "Momentum Score": 42,
            "Market Cap": 12000,
            "ROE Annual %": 24.0,
            "PE TTM": 14.0,
            "PE 3Yr Average": 22.0,
            "PE 5Yr Average": 26.0,
            "PE 10Yr Average": 28.0,
            "snapshot": {"url": "https://trendlyne.com/equity/3/GAMMA/gamma-ltd/"},
        },
        {
            "ticker": "BETA",
            "Durability Score": 50,
            "Valuation Score": 40,
            "Momentum Score": 30,
            "Market Cap": 800,
            "ROE Annual %": 10.0,
            "PE TTM": 30.0,
            "PE 3Yr Average": 20.0,
            "PE 5Yr Average": 20.0,
            "PE 10Yr Average": 20.0,
            "snapshot": {"url": "https://trendlyne.com/equity/2/BETA/beta-ltd/"},
        },
    ]
    out = mod.run(sample, top_n=5)
    assert out["tool"] == "self_pe_reset_compounders"
    assert out["filtered_count"] == 2
    assert [r["ticker"] for r in out["top"]] == ["GAMMA", "ALPHA"]
