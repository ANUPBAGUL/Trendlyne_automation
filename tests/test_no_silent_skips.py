"""Regression tests guaranteeing required filters never skip silently."""

from __future__ import annotations

from pathlib import Path

import tools
from tl_tools.core.verifier import verify_evaluation


def test_verifier_blocks_actionable_pick_when_required_filter_skipped():
    ev = {
        "ticker": "GOODCO",
        "conviction_score": 8,
        "recommended_action": "PRIORITY_WATCHLIST",
        "bull_points": ["ROE 22% [screener]"],
        "bear_risks": ["Normal volatility [snapshot]"],
        "one_line_verdict": "Clean business",
    }
    bundle = {
        "ticker": "GOODCO",
        "metrics": {"ROE Annual %": 22},
        "snapshot": {"url": "https://trendlyne.com/equity/1/GOODCO/goodco/"},
        "red_flags": [],
    }

    # With skipped required filter -> hard downgrade to VERIFY_GAP
    upd_blocked, res_blocked = verify_evaluation(
        ev,
        bundle,
        {"screener", "snapshot"},
        skipped_required_filters=["max_pe"],
    )
    assert res_blocked["action_downgraded"] is True
    assert upd_blocked["recommended_action"] == "VERIFY_GAP"
    assert any("skipped_required_filters" in r for r in res_blocked["gate_reasons"])

    # With no skipped required filters -> untouched PRIORITY_WATCHLIST
    upd_ok, res_ok = verify_evaluation(
        ev,
        bundle,
        {"screener", "snapshot"},
        skipped_required_filters=[],
    )
    assert res_ok["action_downgraded"] is False
    assert upd_ok["recommended_action"] == "PRIORITY_WATCHLIST"


def test_filter_csv_flags_all_nan_column_and_wipeout(tmp_path: Path):
    csv_path = tmp_path / "drift.csv"
    csv_path.write_text(
        "NSE Code,Durability Score,Valuation Score,PE TTM,Market Cap\n"
        "AAA,80,60,INVALID_FMT,1000\n"
        "BBB,75,55,N/A,900\n",
        encoding="utf-8",
    )
    rows, meta = tools.filter_screener_csv_with_meta(
        csv_path,
        filters={"min_dvm_durability": 55, "max_pe": 45.0, "min_market_cap": 100.0},
    )
    assert rows == []
    assert meta["filter_wipeout"] is True
    assert "max_pe" in meta["all_nan_columns"]
