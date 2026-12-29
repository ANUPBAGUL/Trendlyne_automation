"""Offline unit tests for live-verified Trendlyne Alpha parsers (0 network/CDP)."""

from __future__ import annotations

from tl_tools.approved.stock_section import parse_insider_sast_rows
from tl_tools.approved.trendlyne_alpha import (
    match_broker_actions,
    parse_broker_actions_rows,
    parse_industry_results_rows,
    parse_participants_oi_rows,
)
from tl_tools.core.rules import format_market_context_brief


def test_parse_participants_oi_detects_smart_money_short_caution():
    rows = [
        ["CLIENT TYPE", "RETAIL", "CHG", "CHG%", "DII", "CHG", "CHG%", "FII", "CHG", "CHG%", "PRO", "CHG", "CHG%"],
        ["Net Future Index", "121,881", "27,715", "29.4%", "13,542", "-6,226", "-31.5%", "-111,257", "-20,308", "-22.3%", "-24,166", "-1,181", "-5.1%"],
    ]
    out = parse_participants_oi_rows(rows)
    assert out["status"] == "ok"
    assert out["tag"] == "SMART_MONEY_SHORT_CAUTION"
    assert out["net_future_index"]["fii"] == -111257.0
    assert out["net_future_index"]["retail"] == 121881.0


def test_parse_industry_results_ranks_auto_parts_above_negative_pat_pharma():
    rows = [
        ["INDUSTRY", "POS•NEG•PND", "Rev", "PAT", "OP", "EBIT", "OPM"],
        ["Pharmaceuticals", "141 • 44 • 35", "15.50", "-1.69", "7.48", "6.79", "-2580.73"],
        ["Auto Parts & Equipment", "127 • 7 • 20", "33.14", "40.74", "30.90", "31.69", "-4.60"],
        ["Tiny Sector", "2 • 0 • 0", "90.0", "120.0", "80.0", "80.0", "5.0"],  # filtered (<10)
    ]
    out = parse_industry_results_rows(rows, min_companies=10)
    assert out["status"] == "ok"
    assert out["count"] == 2
    assert out["top"][0]["industry"] == "Auto Parts & Equipment"
    assert out["top"][0]["beat_pct"] == round(100.0 * 127 / 134, 1)


def test_parse_and_match_broker_actions():
    up_rows = [
        ["Summary", "DATE", "STOCK", "AUTHOR", "LTP", "TARGET", "PRICE AT RECO", "UPSIDE(%)", "TYPE", "REPORT"],
        ["", "24 DEC 2026", "Data Patterns", "ICICI Direct Target", "5181.20", "6200.00", "5225.60 (-0.85%)", "19.66", "Buy", "PDF"],
    ]
    parsed = parse_broker_actions_rows(up_rows, kind="upgrade")
    assert len(parsed) == 1
    assert parsed[0]["upside_pct"] == 19.66
    hits = match_broker_actions("DATAPATTNS", "Data Patterns (India) Ltd", {"upgrades": parsed, "downgrades": []})
    assert len(hits) == 1 and hits[0]["kind"] == "upgrade"


def test_parse_insider_sast_flags_promoter_open_market_buy():
    rows = [
        [
            "Acme Promoters LLP", "Promoter", "Acquisition", "20 Dec 2026", "50,000", "50%", "0.50%", "120", "6,000,000",
            "19 Dec 2026", "Insider Trading", "Equity", "Market Purchase",
        ]
    ]
    out = parse_insider_sast_rows(rows)
    assert out["status"] == "ok"
    assert out["signal"] == "PROMOTER_OPEN_MKT_BUY"
    assert out["promoter_open_mkt_buys"] == 1


def test_market_context_brief_includes_participants_oi_and_industry_earnings():
    brief = format_market_context_brief(
        {
            "status": "ok",
            "indices": {"NIFTY50": "+0.1%"},
            "participants_oi": {"status": "ok", "summary": "FII NetIdx -111,257 -> SMART_MONEY_SHORT_CAUTION"},
            "industry_results": {"status": "ok", "summary": "Accelerating [Auto Parts & Equipment (127/7, PAT +40.7%)]"},
        },
        {"stance": "NEUTRAL", "sub_regime": "SIDEWAYS_CHOP", "score": 0.5, "data_quality": "complete"},
    )
    assert "F&O OI (Smart Money):" in brief
    assert "SMART_MONEY_SHORT_CAUTION" in brief
    assert "Industry Earnings Breadth:" in brief
    assert "Auto Parts" in brief


def test_parse_discover_cards_filters_help_boilerplate_and_matches():
    from tl_tools.approved.trendlyne_alpha import match_discover_alerts, parse_discover_cards

    cards = [
        '"credit rating": Find exact phrase. Matches "banks having superior credit rating in the market" searches ...',
        "4:32 PM | 26 Dec '26 Olectra Greentech Ltd. Olectra Greentech Ltd - 532439 - Announcement under Regulation 30 (LODR) - Awarding of order(s)",
        "1:52 PM | 28 Dec '26 Sudeep Pharma Ltd. Sudeep Pharma Ltd - 544619 - Press Release / Media Release",
    ]
    parsed = parse_discover_cards(cards, kind="catalyst")
    assert len(parsed) == 2
    assert parsed[0]["stock"] == "Olectra Greentech"
    assert parsed[0]["date"] == "26 Dec '26"
    hits = match_discover_alerts("OLECTRA", "Olectra Greentech Ltd", {"risks": [], "catalysts": parsed})
    assert len(hits) == 1 and hits[0]["stock"] == "Olectra Greentech"


def test_parse_group_insider_rows_14_col_layout():
    from tl_tools.approved.trendlyne_alpha import parse_group_insider_rows

    rows = [
        ["STOCK", "CLIENT", "CATEGORY", "ACTION", "REPORTED", "QTY", "POST", "TR%", "PX", "VAL", "PERIOD", "REG", "SEC", "MODE"],
        ["Alpha Tech", "Founder LLP", "Promoter", "Acquisition", "28 Dec 2026", "10,000", "55%", "0.2%", "200", "20,000,000", "27 Dec", "Insider", "Equity", "Market Purchase"],
        ["Beta Corp 52 WEEK LOW", "Exec Trust", "Promoter Group", "Disposal", "27 Dec 2026", "150,000", "40%", "0.1%", "100", "15,000,000", "26 Dec", "Insider", "Equity", "Market Sale"],
        ["Tiny Noise Ltd", "Promoter X", "Promoter", "Acquisition", "28 Dec 2026", "100", "50%", "0.0%", "100", "100,000", "27 Dec", "Insider", "Equity", "Market Purchase"],
    ]
    out = parse_group_insider_rows(rows)
    assert out["status"] == "ok"
    assert out["total_rows"] == 3
    assert out["immaterial_filtered"] == 1
    assert len(out["promoter_market_buys"]) == 1
    assert out["promoter_market_buys"][0]["stock"] == "Alpha Tech"
    assert out["promoter_market_buys"][0]["value_cr"] == 2.0
    assert len(out["promoter_disposals"]) == 1
    assert out["promoter_disposals"][0]["stock"] == "Beta Corp"
    assert out["promoter_disposals"][0]["value_cr"] == 1.5


def test_parse_equi_sector_breadth_rows():
    from tl_tools.approved.trendlyne_alpha import parse_equi_sector_breadth_rows

    rows = [
        ["NAME", "NO", "MCAP", "MOM", "RSI50", "MFI50", "GT20", "GT50", "GT200", "S50G200", "DAY", "WK"],
        ["1 Automobiles & Auto Components", "210", "37,68,743", "51.2", "32.4%", "47.1%", "29.5%", "33.3%", "38.6%", "41.4%", "40.5%", "36.2%"],
        ["3 Cement and Construction", "242", "19,02,308", "46.5", "21.1%", "39.3%", "20.2%", "19.4%", "16.5%", "22.7%", "28.9%", "19.4%"],
    ]
    out = parse_equi_sector_breadth_rows(rows)
    assert out["status"] == "ok"
    assert out["top"][0]["sector"] == "Automobiles & Auto Components"
    assert out["market_avg_gt_sma50_pct"] == 26.3
    assert out["market_avg_gt_sma200_pct"] == 27.6
