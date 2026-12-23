"""Offline unit tests for tl_tools.approved.market_events & priced-in reaction rules."""

from __future__ import annotations

import json

from tl_tools.approved import market_events
from tl_tools.core.rules import (
    check_red_flags,
    classify_quality_and_timing,
    compute_news_reaction_flag,
)
from tl_tools.core.verifier import verify_evaluation
from tl_tools.registry import render_tool_menu


def test_parse_market_insights_filters_hype_and_caps():
    rows = [
        {
            "timestamp": "23 Dec, 2026 3:30 PM",
            "company": "Inox Wind",
            "href": "/equity/1234/INOXWIND/inox-wind-ltd/",
            "tag": "Forecaster Upside",
            "insight": "Forecaster predicts 97.3% upside",
        },
        {
            "timestamp": "23 Dec, 2026 3:26 PM",
            "company": "Happy Forgings",
            "href": "https://trendlyne.com/equity/555/HAPPYFORGE/happy-forgings-ltd/",
            "tag": "Order Win",
            "insight": "Bags Rs 500-550 crore OEM mandate",
        },
        {
            "timestamp": "23 Dec, 2026 2:10 PM",
            "company": "Example Corp",
            "href": "/equity/777/EXCORP/example-corp/",
            "tag": "Tax Inspection",
            "insight": "IT department initiates inspection",
        },
    ]
    out = market_events.parse_market_insights_rows(rows, max_chars=2400)
    assert out["status"] == "ok"
    assert out["skipped_hype"] == 1
    assert out["item_count"] == 2
    assert out["items"][0]["ticker"] == "HAPPYFORGE"
    assert out["items"][0]["polarity"] == "positive"
    assert out["items"][1]["polarity"] == "negative"
    assert len(json.dumps(out)) <= 2400

    out_with_hype = market_events.parse_market_insights_rows(rows, include_hype=True)
    assert out_with_hype["item_count"] == 3
    assert out_with_hype["skipped_hype"] == 0


def test_parse_rapid_results_blocks_verdicts():
    blocks = [
        {
            "company": "DHAMPUR BIO ORGANICS LTD.",
            "href": "https://trendlyne.com/equity/1034034/DBOL/dhampur-bio-organics-ltd/",
            "headLines": ["D", "DHAMPUR BIO ORGANICS LTD.", "27 Nov, '26, 11:11 AM", "Rapid Results"],
            "rows": [
                ["PARAMETER (QTR)", "SEP '26", "JUN '26", "SEP '25", "QOQ%", "YOY%"],
                ["Revenue/Sales", "696.23", "532.89", "557.69", "30.65%", "24.84%"],
                ["EBITDA", "63.43", "60.69", "5.42", "4.51%", "1070.3%"],
                ["Op. profit margin(%)", "8.74", "1.68", "-1.45", "421.05%", "704.83%"],
                ["Net Profit", "29.13", "36.79", "-15.99", "-20.82%", "282.18%"],
                ["EPS", "4.43", "5.59", "-2.41", "-20.75%", "283.82%"],
            ],
        },
        {
            "company": "SOLARWORLD ENERGY SOLUTIONS LTD.",
            "href": "https://trendlyne.com/equity/3267079/SOLARWORLD/solarworld-energy-solutions-ltd/",
            "headLines": ["S", "SOLARWORLD", "27 Nov, '26, 05:14 PM"],
            "rows": [
                ["PARAMETER (QTR)", "SEP '26", "JUN '26", "SEP '25", "QOQ%", "YOY%"],
                ["Revenue/Sales", "243.97", "168.42", "137.88", "44.86%", "76.95%"],
                ["Net Profit", "4.19", "9.5", "9.29", "-55.89%", "-54.91%"],
            ],
        },
        {
            "company": "MIXED CO LTD.",
            "href": "https://trendlyne.com/equity/111/MIXEDCO/mixed-co-ltd/",
            "headLines": ["M", "MIXED CO", "27 Nov, '26, 05:14 PM"],
            "rows": [
                ["PARAMETER (QTR)", "SEP '26", "JUN '26", "SEP '25", "QOQ%", "YOY%"],
                ["Revenue/Sales", "120.0", "110.0", "100.0", "9.1%", "20.0%"],
                ["Net Profit", "9.5", "10.0", "10.0", "-5.0%", "-5.0%"],
            ],
        },
        {
            "company": "CRYSTAL CROP PROTECTION LTD.",
            "href": "https://trendlyne.com/equity/3723925/CRYSTALCP/crystal-crop-protection-ltd/",
            "headLines": ["C", "CRYSTAL", "09 Dec, '26, 12:15 PM"],
            "rows": [
                ["PARAMETER (QTR)", "SEP '26", "JUN '26", "SEP '25", "QOQ%", "YOY%"],
                ["Revenue/Sales", "976.74", "1,197.15", "—", "-18.41%", "—"],
                ["Net Profit", "56.44", "135.89", "—", "-58.47%", "—"],
            ],
        },
    ]
    out = market_events.parse_rapid_results_blocks(blocks)
    assert out["item_count"] == 4
    by_tick = {i["ticker"]: i for i in out["items"]}
    assert by_tick["DBOL"]["verdict"] == "STRONG_BEAT"
    assert by_tick["DBOL"]["rev_yoy_pct"] == 24.84
    assert by_tick["DBOL"]["pat_yoy_pct"] == 282.18
    # Sharp PAT drop overrides top-line growth (conservative margin-collapse protection)
    assert by_tick["SOLARWORLD"]["verdict"] == "WEAK_RESULT"
    assert by_tick["MIXEDCO"]["verdict"] == "MIXED"
    assert by_tick["CRYSTALCP"]["verdict"] == "QOQ_WEAK_WAIT_YOY"


def test_parse_feed_cards_concall_and_risk():
    cards = [
        {
            "company": "HFCL LTD.",
            "href": "https://trendlyne.com/equity/543/HFCL/hfcl-ltd/",
            "text": "HFCL Earnings Call Transcript for Q2FY27",
            "links": [{"t": "PDF", "h": "https://trendlyne.com/get-document/post/pdf/5991461/"}],
        },
        {
            "company": "XYZ CORP",
            "href": "https://trendlyne.com/equity/999/XYZ/xyz-corp/",
            "text": "CFO resignation and penalty order from regulator",
            "links": [],
        },
    ]
    out = market_events.parse_feed_cards(cards, "trendlyne_conference_calls", market_events.CONFERENCE_CALLS_URL)
    assert out["item_count"] == 2
    assert out["items"][0]["event_type"] == "concall"
    assert "get-document" in out["items"][0]["doc_url"]
    assert out["items"][1]["event_type"] == "risk_alert"
    assert out["items"][1]["polarity"] == "negative"


def test_match_events_for_stock():
    events_bundle = {
        "market_insights": {
            "items": [
                {"company": "Bharat Electronics", "ticker": "BEL", "tag": "Order Win", "polarity": "positive", "insight": "Rs 440 cr MoD order"},
            ]
        },
        "rapid_results": {
            "items": [
                {"company": "DHAMPUR BIO ORGANICS LTD.", "ticker": "DBOL", "verdict": "STRONG_BEAT", "rev_yoy_pct": 24.8, "pat_yoy_pct": 282.2},
            ]
        },
    }
    m1 = market_events.match_events_for_stock("BEL", "Bharat Electronics Ltd", events_bundle)
    assert m1["matched_count"] == 1
    assert m1["catalyst_polarity"] == "positive"

    m2 = market_events.match_events_for_stock("DBOL", None, events_bundle)
    assert m2["matched_count"] == 1
    assert m2["catalyst_polarity"] == "positive"

    m3 = market_events.match_events_for_stock("INFY", "Infosys Ltd", events_bundle)
    assert m3["matched_count"] == 0
    assert m3["catalyst_polarity"] == "none"


def test_news_reaction_flags_all_branches():
    assert compute_news_reaction_flag(None, catalyst_polarity="none")["code"] == "NO_CATALYST"
    assert compute_news_reaction_flag(None, catalyst_polarity="positive")["code"] == "REACTION_UNVERIFIED"

    priced_in = compute_news_reaction_flag(
        {"ret_1w_pct": 14.2, "pct_vs_dma50": 18.0, "rsi_14": 76.5, "vol_ratio_20d": 1.9},
        catalyst_polarity="positive",
    )
    assert priced_in["code"] == "ALREADY_PRICED_IN"
    assert priced_in["severity"] == "warning"

    sell_news = compute_news_reaction_flag(
        {"ret_1w_pct": -5.4, "pct_vs_dma50": 4.0, "rsi_14": 48.0, "vol_ratio_20d": 2.3},
        catalyst_polarity="positive",
    )
    assert sell_news["code"] == "SELL_THE_NEWS_RISK"

    fresh = compute_news_reaction_flag(
        {"ret_1w_pct": 2.1, "pct_vs_dma200": 8.5, "rsi_14": 57.0, "vol_ratio_20d": 1.2},
        catalyst_polarity="positive",
    )
    assert fresh["code"] == "FRESH_CATALYST_SETUP"

    unpriced_bad = compute_news_reaction_flag(
        {"ret_1w_pct": 0.5, "pct_vs_dma50": 6.2, "rsi_14": 55.0},
        catalyst_polarity="negative",
    )
    assert unpriced_bad["code"] == "UNPRICED_BAD_NEWS"


def test_verifier_blocks_chasing_priced_in_and_sell_the_news():
    base_metrics = {"Durability Score": 78, "Valuation Score": 55, "Momentum Score": 68, "ROE Annual %": 22}
    snap_priced_in = {
        "url": "https://trendlyne.com/equity/100/BEL/bharat-electronics-ltd/",
        "technicals_summary": "50 DMA: 280 | Day RSI: 75.0",
        "upstox_tech": {"ret_1w_pct": 12.5, "pct_vs_dma50": 17.0, "rsi_14": 75.0, "vol_ratio_20d": 1.8},
        "matched_events": {"matched_count": 1, "catalyst_polarity": "positive", "matches": []},
    }
    bundle = {"ticker": "BEL", "metrics": base_metrics, "snapshot": snap_priced_in}
    flags = check_red_flags(bundle)
    bundle["red_flags"] = flags
    codes = {f["code"] for f in flags}
    assert "ALREADY_PRICED_IN" in codes

    cls = classify_quality_and_timing(bundle, flags)
    assert cls["entry_timing"] == "WAIT"

    ev = {
        "ticker": "BEL",
        "conviction_score": 8,
        "recommended_action": "PRIORITY_WATCHLIST",
        "bull_points": ["ROE 22% with order win [screener]"],
        "bear_risks": ["Already rallied [snapshot]"],
        "one_line_verdict": "Strong business but extended after rally",
    }
    updated, res = verify_evaluation(ev, bundle, {"screener", "snapshot", "market_events"})
    assert res["action_downgraded"] is True
    assert updated["recommended_action"] == "TRACK_WAIT_FOR_ENTRY"
    assert "already_priced_in" in res["gate_reasons"]


def test_registry_includes_market_events():
    menu = render_tool_menu()
    assert "market_events()" in menu
