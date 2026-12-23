"""Offline unit tests for event_radar, report downgrade text, and Upstox NSE map loader."""

from __future__ import annotations

import gzip
import json

import event_radar
import graph
from tl_tools.approved import upstox_data


def test_format_markdown_report_prints_exact_final_action_and_reasons():
    state = {
        "user_goal": "Test",
        "selected_screener": "momentum_breakout",
        "attempt": 2,
        "evaluations": [
            {
                "ticker": "PETRONET",
                "stock_name": "Petronet LNG",
                "conviction_score": 8,
                "recommended_action": "TRACK_WAIT_FOR_ENTRY",
                "one_line_verdict": "Wait for entry",
            }
        ],
        "verification_results": [
            {
                "ticker": "PETRONET",
                "passed": True,
                "action_downgraded": True,
                "final_action": "TRACK_WAIT_FOR_ENTRY",
                "gate_reasons": ["critic_downgrade_to_wait", "already_priced_in"],
            }
        ],
    }
    md = graph.format_markdown_report(state)
    assert "action downgraded to `TRACK_WAIT_FOR_ENTRY` (critic_downgrade_to_wait, already_priced_in)" in md
    assert "action downgraded to ALERT_ONLY" not in md


def test_collect_and_evaluate_event_candidates():
    events_bundle = {
        "market_insights": {
            "items": [
                {"ticker": "BEL", "company": "Bharat Electronics", "tag": "Order Win", "polarity": "positive", "insight": "Rs 440 cr"},
                {"ticker": "HAPPYFORGE", "company": "Happy Forgings", "tag": "Order Win", "polarity": "positive", "insight": "Rs 500 cr"},
                {"ticker": "BADCO", "company": "Bad Corp", "tag": "Tax Inspection", "polarity": "negative", "insight": "Raid"},
            ]
        },
        "rapid_results": {
            "items": [
                {"ticker": "DBOL", "company": "Dhampur Bio", "verdict": "STRONG_BEAT", "rev_yoy_pct": 24.8, "pat_yoy_pct": 282.2},
            ]
        },
    }
    cands = event_radar.collect_event_candidates(events_bundle, max_stocks=10)
    assert len(cands) == 4
    inst_map = {
        "BEL": "NSE_EQ|INE263A01024",
        "HAPPYFORGE": "NSE_EQ|INE330T01021",
        "DBOL": "NSE_EQ|INE0I3401014",
        "BADCO": "NSE_EQ|INE999A01011",
    }
    tech_map = {
        "NSE_EQ|INE263A01024": {"ret_1w_pct": 2.0, "pct_vs_dma50": 3.0, "pct_vs_dma200": 8.0, "rsi_14": 55.0, "vol_ratio_20d": 1.1},
        "NSE_EQ|INE330T01021": {"ret_1w_pct": 14.5, "pct_vs_dma50": 18.0, "pct_vs_dma200": 25.0, "rsi_14": 76.0, "vol_ratio_20d": 2.1},
        "NSE_EQ|INE0I3401014": {"ret_1w_pct": -5.0, "pct_vs_dma50": 1.0, "pct_vs_dma200": 4.0, "rsi_14": 46.0, "vol_ratio_20d": 2.0},
        "NSE_EQ|INE999A01011": {"ret_1w_pct": 1.0, "pct_vs_dma50": 5.0, "pct_vs_dma200": 10.0, "rsi_14": 54.0, "vol_ratio_20d": 1.0},
    }
    report = event_radar.evaluate_event_candidates(
        cands,
        instrument_map=inst_map,
        tech_fetcher=lambda k: tech_map.get(k),
    )
    assert report["counts"]["FRESH_CATALYST_SETUP"] == 1
    assert report["counts"]["ALREADY_PRICED_IN"] == 1
    assert report["counts"]["SELL_THE_NEWS_RISK"] == 1
    assert report["counts"]["UNPRICED_BAD_NEWS"] == 1

    md = event_radar.format_event_radar_markdown(report)
    assert "**BEL**" in md
    assert "Already Priced In" in md
    assert "Sell-the-News Risk" in md
    assert "Unpriced Bad News" in md


def test_load_nse_instrument_map_parses_gzipped_json():
    payload = [
        {"segment": "NSE_EQ", "instrument_type": "EQ", "trading_symbol": "infy", "instrument_key": "NSE_EQ|INE009A01021"},
        {"segment": "NSE_FO", "instrument_type": "FUT", "trading_symbol": "INFY26DECFUT", "instrument_key": "NSE_FO|12345"},
    ]
    gz = gzip.compress(json.dumps(payload).encode("utf-8"))

    class FakeResp:
        status_code = 200
        content = gz

    out = upstox_data.load_nse_instrument_map(http_get=lambda *_a, **_kw: FakeResp())
    assert out == {"INFY": "NSE_EQ|INE009A01021"}
