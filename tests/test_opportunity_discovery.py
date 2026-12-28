"""Offline tests for Opportunity Discovery fixes: aliases, per-screener filters, BSE_ONLY tag."""

from __future__ import annotations

from pathlib import Path

import config
import tools
from tl_tools.core.rules import rank_candidates


def test_rank_candidates_resolves_trendlyne_double_space_aliases():
    rows = [
        {
            "ticker": "HIGH_GROWTH",
            "Durability Score": 80,
            "Valuation Score": 55,
            "ROE Ann  %": 35.0,
            "PAT YoY Gr  FY%": 120.0,
            "Rev  Growth Ann  YoY %": 48.0,
        },
        {
            "ticker": "FLAT_DURABLE",
            "Durability Score": 80,
            "Valuation Score": 55,
            "ROE Ann  %": 10.0,
            "PAT YoY Gr  FY%": -5.0,
            "Rev  Growth Ann  YoY %": 2.0,
        },
    ]
    ranked = rank_candidates(rows, preset="long_term")
    assert ranked[0]["ticker"] == "HIGH_GROWTH"
    assert ranked[0]["rank_score"] > ranked[1]["rank_score"]

    ranked_q = rank_candidates(rows, preset="quality")
    assert ranked_q[0]["ticker"] == "HIGH_GROWTH"


def test_self_pe_reset_filters_preserve_blue_chip_compounders(tmp_path: Path):
    csv_fp = tmp_path / "self_pe_reset.csv"
    csv_fp.write_text(
        "Stock,Durability Score,Valuation Score,PE TTM,Market Cap,NSE Code,BSE Code\n"
        "Apollo Hosp,80,31.0,44.1,90000,APOLLOHOSP,508869\n"
        "BSE Gem,70,28.5,38.0,750,,526775\n",
        encoding="utf-8",
    )
    # Old global filters wipe out 100%
    old_rows, old_meta = tools.filter_screener_csv_with_meta(
        csv_fp, filters={"min_dvm_durability": 60, "min_valuation_score": 55, "max_pe": 35.0, "min_market_cap": 500.0}
    )
    assert old_rows == []
    assert old_meta["filter_wipeout"] is True

    # New per-screener profile keeps BOTH (and labels BSE-only honestly without censoring)
    new_rows, new_meta = tools.filter_screener_csv_with_meta(
        csv_fp, filters=config.SCREENER_FILTERS["self_pe_reset_compounders"], max_rows=50
    )
    assert len(new_rows) == 2
    assert new_meta["filter_wipeout"] is False
    by_t = {r["ticker"]: r for r in new_rows}
    assert by_t["526775"]["exchange_flag"] == "BSE_ONLY"
    assert "exchange_flag" not in by_t["APOLLOHOSP"]
