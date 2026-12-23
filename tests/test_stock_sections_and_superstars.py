"""Offline tests for Trendlyne finalist sections & Superstar discovery feed."""

from __future__ import annotations

import pytest

from tl_tools.approved import stock_section, superstars_feed


def test_derive_section_url_builds_all_four_verified_routes():
    eq = "https://trendlyne.com/equity/630/INFY/infosys-ltd/"
    assert stock_section.derive_section_url(eq, "shareholding")[1] == (
        "https://trendlyne.com/equity/share-holding/630/INFY/latest/infosys-ltd/"
    )
    assert stock_section.derive_section_url(eq, "financials")[1] == (
        "https://trendlyne.com/fundamentals/financials/630/INFY/infosys-ltd/"
    )
    assert stock_section.derive_section_url(eq, "deals")[1] == (
        "https://trendlyne.com/equity/bulk-block-deals/INFY/630/infosys-ltd/"
    )
    assert stock_section.derive_section_url(eq, "buy_sell_zone")[1] == (
        "https://trendlyne.com/tools/buy-sell-zone/630/INFY/infosys-ltd/"
    )
    with pytest.raises(ValueError):
        stock_section.derive_section_url("https://trendlyne.com/", "shareholding")


def test_parse_shareholding_and_financials_match_live_layout():
    sh_text = (
        "Promoter: 13.9\nFII: 27.4\nPublic: 15.6\n"
        "Promoters have increased holdings from 13.82% to 13.90% in Sep 2026 qtr.\n"
        "Mutual Funds have decreased holdings from 23.00% to 22.96% in Sep 2026 qtr\n"
    )
    sh = stock_section.parse_shareholding_text(sh_text)
    assert sh["status"] == "ok"
    assert sh["latest_pct"]["promoter"] == 13.9
    assert len(sh["changes"]) == 2
    assert sh["char_count"] <= 1200

    fin_text = (
        "Quarterly Revenue Infosys Sep-2026 Quarterly Revenue is Rs 42,421 Cr which is growth of 8.3% YoY.\n"
        "Annual Net Profit Infosys Mar-2026 Annual Net Profit is Rs 29,211 Cr which is growth of 14.2% YoY.\n"
    )
    fin = stock_section.parse_financials_text(fin_text)
    assert fin["status"] == "ok"
    assert len(fin["highlights"]) == 2
    assert fin["char_count"] <= 1200


def test_parse_bulk_deals_filters_intraday_and_buy_sell_zone_computes_discount():
    rows = [
        ["CLIENT NAME", "DEAL TYPE", "ACTION", "DATE", "AVG. PRICE", "QUANTITY", "INTRADAY", "EXCHANGE"],
        ["BOFA SECURITIES", "Block", "Purchase", "13 Oct 2026", "1051.50", "4,900,000", "Yes", "BSE"],
        ["VIDYANITI LLP", "Block", "Purchase", "29 Jun 2026", "1034", "514,800", "No", "NSE"],
    ]
    deals = stock_section.parse_bulk_deals_rows(rows)
    assert deals["status"] == "ok"
    assert len(deals["deals"]) == 1
    assert deals["deals"][0]["client"] == "VIDYANITI LLP"

    bsz_text = (
        "Infosys is undervalued at both current PE and future earnings estimates.\n"
        "Info: The Infosys's current PE is 14.60 ,while its 5 year PE average is 24.1. Its forward PE based on analyst estimates is 14.5\n"
    )
    bsz = stock_section.parse_buy_sell_zone_text(bsz_text)
    assert bsz["status"] == "ok"
    assert bsz["current_pe"] == 14.6
    assert bsz["avg_5y_pe"] == 24.1
    assert bsz["forward_pe"] == 14.5
    assert bsz["pe_vs_5y_avg_pct"] == -39.4


def test_parse_superstars_rows_skips_inactive_and_caps_size():
    rows = [
        ["Mukesh Ambani And Family", "335,582 Cr 3.1%", "2", "Oil & Gas", "", "Reliance", "-", "-", ""],
        ["Radhakishan Damani", "165,013 Cr -2.8%", "14", "Retailing", "", "DMart", "Advani Hotels 4.18%", "-", ""],
        ["Rakesh Jhunjhunwala And Associates", "60,416 Cr -4.8%", "27", "Textiles", "", "Titan", "-", "Canara Bank -0.04%", ""],
    ]
    out = superstars_feed.parse_superstars_rows(rows, max_chars=2200)
    assert out["status"] == "ok"
    assert out["active_count"] == 2
    assert out["moves"][0]["superstar"] == "Radhakishan Damani"
    assert "recently_bought" in out["moves"][0]
    assert "recently_sold" in out["moves"][1]
    assert out["char_count"] <= 2200
