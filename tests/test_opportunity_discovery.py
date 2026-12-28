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


def test_delivery_and_consensus_parsers_with_real_bhartiartl_text():
    from tl_tools.approved.stock_section import (
        derive_section_url,
        parse_consensus_estimates_text,
        parse_delivery_analysis_rows,
    )

    tk_d, url_d = derive_section_url("https://trendlyne.com/equity/187/BHARTIARTL/bharti-airtel-ltd/", "delivery")
    assert tk_d == "BHARTIARTL" and "/equity/delivery-analysis/187/BHARTIARTL/" in url_d
    tk_c, url_c = derive_section_url("https://trendlyne.com/equity/187/BHARTIARTL/bharti-airtel-ltd/", "consensus")
    assert tk_c == "BHARTIARTL" and "/equity/consensus-estimates/187/BHARTIARTL/" in url_c

    d_res = parse_delivery_analysis_rows([
        ["24 Dec '26", "6863.64", "3990.41", "58.1%", "-2.5%", "Falling delivery with fall in price", "8567.96", "67.5%", "1940.00"],
        ["23 Dec '26", "6147.68", "4616.24", "75.1%", "0%", "Rising delivery", "7963.91", "68.1%", "1990.00"],
    ])
    assert d_res["status"] == "ok"
    assert d_res["latest_delivery_pct"] == 58.1
    assert d_res["week_avg_delivery_pct"] == 67.5
    assert d_res["avg_5d_delivery_pct"] == 66.6
    assert d_res["delivery_chg_pp"] == -9.4
    assert d_res["rising"] is False
    assert d_res["up_day"] is False
    assert "Falling delivery" in d_res["summary"]

    c_txt = (
        "Bharti Airtel has a share price target of Rs 2380, revenue growth forecast of 16.0%, "
        "and profit growth estimate of 43.9% for FY27, based on top 33 analyst calls. "
        "LOW ESTIMATE 1785 HIGH ESTIMATE 2765 "
        "Bharti Airtel's share price target is above the current price, with an upside of 22.7% "
        "Bharti Airtel's EPS was lower than average estimate 2 times in past 3 years "
        "The consensus recommendation from 33 analysts for Bharti Airtel is STRONG BUY"
    )
    c_res = parse_consensus_estimates_text(c_txt)
    assert c_res["status"] == "ok"
    assert c_res["metrics"]["target_price"] == 2380.0
    assert c_res["metrics"]["upside_pct"] == 22.7
    assert c_res["metrics"]["rating"] == "STRONG BUY"
    assert c_res["metrics"]["analyst_count"] == 33
    assert c_res["metrics"]["eps_misses"] == "2/3y"

    # Paywall honesty check
    pw = parse_consensus_estimates_text("Subscribe to view analyst estimates")
    assert pw["status"] == "unavailable"


def test_pdf_excerpt_blocks_disallowed_hosts_http_and_non_pdf():
    from tl_tools.approved.nse_announcements import extract_pdf_excerpt

    assert extract_pdf_excerpt("http://www.bseindia.com/x.pdf") == ""
    assert extract_pdf_excerpt("https://evil.example.com/x.pdf") == ""

    class _FakeResp:
        status_code = 200
        def __init__(self, payload: bytes):
            self._payload = payload
        def iter_content(self, chunk_size=65536):
            yield self._payload

    assert extract_pdf_excerpt("https://www.bseindia.com/xml-data/corpfiling/AttachLive/a.pdf", http_get=lambda *a, **kw: _FakeResp(b"<html>not pdf</html>")) == ""
    assert extract_pdf_excerpt("https://www.bseindia.com/xml-data/corpfiling/AttachLive/big.pdf", http_get=lambda *a, **kw: _FakeResp(b"%PDF" + b"0" * (3 * 1024 * 1024 + 10))) == ""


def test_choose_stock_sections_uses_delivery_and_consensus():
    import graph

    assert graph.choose_stock_sections("quality_growth", {"swing_signal": "FALLING_KNIFE"}) == ("delivery", "insider_sast")
    assert graph.choose_stock_sections("self_pe_reset_compounders", {}) == ("consensus", "delivery")
    assert graph.choose_stock_sections("momentum_breakout", {"vol_ratio_20d": 1.8}) == ("delivery", "consensus")
    assert graph.choose_stock_sections("smart_money", {}) == ("monthly_mf", "delivery")
