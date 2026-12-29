"""Offline & contract tests for Trendlyne Forecaster FY26-FY28E table parsing & valuation wiring."""

from __future__ import annotations

import json
from pathlib import Path

from tl_tools.approved import stock_section
from tl_tools.core import valuation

_PGHL_SAMPLE_TABLES = [
    {
        "heading": "Revenue is expected to reduce by 4.0% in FY26",
        "rows": [
            ["", "FY26 Crore Rs", "FY27 Crore Rs", "FY28 Crore Rs"],
            ["Avg Estimate", "1,351.7", "1,581", "1,825.5"],
            ["High Estimate", "1,351.7", "1,648", "1,989.6"],
            ["Low Estimate", "1,351.7", "1,534.7", "1,718.8"],
            ["No. of Analysts", "1", "3", "3"],
        ],
    },
    {
        "heading": "EPS is expected to reduce by 24.3% in FY26",
        "rows": [
            ["", "FY26 Rs", "FY27 Rs", "FY28 Rs"],
            ["Avg Estimate", "149.1", "229.8", "268.5"],
            ["High Estimate", "149.1", "235.5", "310.7"],
            ["Low Estimate", "149.1", "224.8", "238.5"],
            ["No. of Analysts", "1", "3", "3"],
        ],
    },
    {
        "heading": "FREE CASH FLOW FORECAST",
        "rows": [
            ["", "FY27 Crore Rs", "FY28 Crore Rs"],
            ["Avg Estimate", "405.2", "379.3"],
            ["High Estimate", "405.2", "379.3"],
            ["Low Estimate", "405.2", "379.3"],
            ["No. of Analysts", "1", "1"],
        ],
    },
    {
        "heading": "CAPITAL EXPENDITURE FORECAST",
        "rows": [
            ["", "FY26 Crore Rs", "FY27 Crore Rs", "FY28 Crore Rs"],
            ["Avg Estimate", "25", "25.4", "22.5"],
            ["High Estimate", "25", "30.8", "25"],
            ["Low Estimate", "25", "20", "20"],
            ["No. of Analysts", "1", "2", "2"],
        ],
    },
]


def test_parse_forecaster_tables_and_consensus_integration():
    parsed = stock_section.parse_consensus_estimates_text(
        "PGHL has a share price target of Rs 7230, with an upside of 26.0%. "
        "The consensus recommendation from 6 analysts for PGHL is BUY",
        tables=_PGHL_SAMPLE_TABLES,
    )
    assert parsed["status"] == "ok"
    m = parsed["metrics"]
    assert m["fy1_eps"] == 149.1
    assert m["fy2_label"] == "FY27"
    assert m["fy2_eps"] == 229.8
    assert m["fy3_eps"] == 268.5
    assert m["fy2_revenue_cr"] == 1581.0
    assert m["fy2_fcf_cr"] == 405.2
    assert m["fy2_capex_cr"] == 25.4
    assert m["eps_fwd_cagr_pct"] > 30.0
    assert m["eps_dispersion_pct"] == round(((235.5 - 224.8) / 229.8) * 100.0, 1)
    assert "FY27 EPS ₹229.8" in parsed["summary"]
    assert "FCF ₹405Cr" in parsed["summary"]
    assert "fcf_cr" in parsed["forward_estimates"]

    # Wired into valuation.py forward metrics
    bundle = {
        "ticker": "PGHL",
        "metrics": {"PE TTM": 24.8, "Industry PE TTM": 41.4, "Market Cap": 9504.0, "PAT YoY Gr FY%": 25.0},
        "snapshot": {"upstox_tech": {"ltp": 5740.0}},
        "consensus": m,
    }
    v = valuation.compute_valuation(bundle)
    assert v["status"] == "OK"
    assert v["forward_pe"] == round(5740.0 / 229.8, 2)
    assert v["forward_fy2_label"] == "FY27"
    assert v["forward_fcf_cr"] == 405.2
    assert v["forward_capex_cr"] == 25.4
    assert v["forward_fcf_yield_pct"] == round((405.2 / 9504.0) * 100.0, 2)


def test_atlas_updated_with_live_paid_plan_findings():
    at = json.loads(Path("data/trendlyne_atlas.json").read_text(encoding="utf-8"))
    bt = at["features"]["native_backtester"]
    aa = at["features"]["alpha_alerts"]
    assert bt["url_template"].endswith("/my_backtests/")
    assert bt["url_verified"] is True
    assert bt["lifecycle_state"] == "DISCOVERED"
    assert aa["lifecycle_state"] == "DISCOVERED"
