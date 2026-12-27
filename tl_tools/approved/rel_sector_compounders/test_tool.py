"""Offline unit test for approved tool: rel_sector_compounders."""

from __future__ import annotations

import importlib.util
from pathlib import Path


def _load_tool():
    path = Path(__file__).with_name("tool.py")
    spec = importlib.util.spec_from_file_location("approved_tool_rel_sector_compounders", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_rel_sector_compounders_filters_and_ranks():
    mod = _load_tool()
    sample = [
        {
            "ticker": "ALPHA",
            "Durability Score": 75,
            "Market Cap": 5000,
            "ROE Annual %": 18.0,
            "ROCE Annual %": 20.0,
            "PE TTM": 18.0,
            "Industry PE TTM": 22.0,
            "Industry Return on Equity ROE": 12.0,
            "Industry Return on Capital Employed ROCE": 14.0,
            "Piotroski Score": 7,
            "snapshot": {"url": "https://trendlyne.com/equity/1/ALPHA/alpha-ltd/"},
        },
        {
            "ticker": "GAMMA",
            "Durability Score": 88,
            "Market Cap": 15000,
            "ROE Annual %": 28.0,
            "ROCE Annual %": 32.0,
            "PE TTM": 12.0,
            "Industry PE TTM": 24.0,
            "Industry Return on Equity ROE": 14.0,
            "Industry Return on Capital Employed ROCE": 16.0,
            "Piotroski Score": 9,
            "snapshot": {"url": "https://trendlyne.com/equity/3/GAMMA/gamma-ltd/"},
        },
        {
            "ticker": "BETA",
            "Durability Score": 50,
            "Market Cap": 800,
            "ROE Annual %": 8.0,
            "ROCE Annual %": 9.0,
            "PE TTM": 30.0,
            "Industry PE TTM": 20.0,
            "Industry Return on Equity ROE": 12.0,
            "Industry Return on Capital Employed ROCE": 14.0,
            "snapshot": {"url": "https://trendlyne.com/equity/2/BETA/beta-ltd/"},
        },
    ]
    out = mod.run(sample, top_n=5)
    assert out["tool"] == "rel_sector_compounders"
    assert out["filtered_count"] == 2
    assert [r["ticker"] for r in out["top"]] == ["GAMMA", "ALPHA"]
