"""Offline unit tests for v2 core modules (cache, rules, verifier)."""

from __future__ import annotations

from pathlib import Path

import pytest

from tl_tools.core.cache import TTLCache
from tl_tools.core.rules import (
    check_red_flags,
    compute_market_regime,
    rank_candidates,
    scan_diff,
)
from tl_tools.core.verifier import verify_batch, verify_evaluation


def test_ttl_cache_get_set_expiry_and_prefix_invalidation(tmp_path: Path):
    now = [1000.0]
    cache = TTLCache(db_path=tmp_path / "cache.db", clock=lambda: now[0])

    assert cache.get("pulse:today") is None
    cache.set("pulse:today", {"nifty": "+0.5%"}, ttl_sec=60)
    cache.set("stock:INFY:shareholding", {"promoter": 14.6}, ttl_sec=3600)
    assert cache.get("pulse:today") == {"nifty": "+0.5%"}

    # Advance clock past pulse TTL but before shareholding TTL
    now[0] = 1061.0
    assert cache.get("pulse:today") is None
    assert cache.get("stock:INFY:shareholding") == {"promoter": 14.6}

    # Prefix invalidation
    deleted = cache.invalidate_prefix("stock:INFY:")
    assert deleted == 1
    assert cache.get("stock:INFY:shareholding") is None


def test_ttl_cache_non_positive_ttl_deletes_key(tmp_path: Path):
    cache = TTLCache(db_path=tmp_path / "cache.db")
    cache.set("k", {"v": 1}, ttl_sec=100)
    cache.set("k", {"v": 2}, ttl_sec=0)
    assert cache.get("k") is None


def test_compute_market_regime_risk_on_risk_off_and_missing():
    missing = compute_market_regime(None)
    assert missing["stance"] == "NEUTRAL"
    assert missing["data_quality"] == "missing"

    risk_on = compute_market_regime(
        {
            "indices": {"NIFTY50": "+1.1%"},
            "breadth": {"advances": 1600, "declines": 800},
            "india_vix": 12.5,
            "fii_dii_net_cr": {"fii": 1500, "dii": 400},
        }
    )
    assert risk_on["stance"] == "RISK_ON"
    assert risk_on["data_quality"] == "complete"

    risk_off = compute_market_regime(
        {
            "indices": {"NIFTY50": "-1.4%"},
            "breadth": {"advances": 600, "declines": 1900},
            "india_vix": 22.3,
            "fii_dii_net_cr": {"fii": -2800, "dii": 900},
        }
    )
    assert risk_off["stance"] == "RISK_OFF"
    assert risk_off["score"] < 0


def test_rank_candidates_quality_and_value_presets():
    rows = [
        {"ticker": "QUAL", "Durability Score": 95, "Valuation Score": 70, "PE TTM": 25.0, "Net Profit QoQ Growth %": 20.0, "Revenue QoQ Growth %": 15.0},
        {"ticker": "CHEAP", "Durability Score": 60, "Valuation Score": 90, "PE TTM": 6.0, "Net Profit QoQ Growth %": -5.0, "Revenue QoQ Growth %": -2.0},
        {"ticker": "MID", "Durability Score": 75, "Valuation Score": 60, "PE TTM": 18.0, "Net Profit QoQ Growth %": 5.0, "Revenue QoQ Growth %": 4.0},
    ]
    q_ranked = rank_candidates(rows, preset="quality", top_n=2)
    assert [r["ticker"] for r in q_ranked] == ["QUAL", "MID"]
    assert q_ranked[0]["rank_score"] > q_ranked[1]["rank_score"]

    v_ranked = rank_candidates(rows, preset="value")
    assert v_ranked[0]["ticker"] == "CHEAP"


def test_scan_diff_classifies_new_up_down_unchanged_and_dropped():
    prev = [
        {"ticker": "AAA", "Durability Score": 70},
        {"ticker": "BBB", "Durability Score": 80},
        {"ticker": "CCC", "Durability Score": 65},
        {"ticker": "OLD", "Durability Score": 60},
    ]
    today = [
        {"ticker": "AAA", "Durability Score": 75},   # +5 -> SCORE_UP
        {"ticker": "BBB", "Durability Score": 77},   # -3 -> SCORE_DOWN
        {"ticker": "CCC", "Durability Score": 65.4}, # +0.4 -> UNCHANGED
        {"ticker": "NEWCO", "Durability Score": 90}, # NEW
    ]
    diff = scan_diff(today, prev)
    by_t = {r["ticker"]: r["scan_diff_status"] for r in diff["rows"]}
    assert by_t == {"AAA": "SCORE_UP", "BBB": "SCORE_DOWN", "CCC": "UNCHANGED", "NEWCO": "NEW"}
    assert diff["dropped_tickers"] == ["OLD"]
    assert diff["counts"]["NEW"] == 1
    assert diff["counts"]["DROPPED"] == 1


def test_check_red_flags_detects_missing_snapshot_profit_drop_pledge_and_rsi():
    bundle = {
        "metrics": {"Revenue YoY Growth %": -18.5, "Net Profit YoY Growth %": -25.0, "Momentum Score": 30.0, "PE TTM": 40.0},
        "snapshot": {"url": "https://trendlyne.com/markets-today-loggedin/", "technicals_summary": "Day RSI: 81.2"},
        "shareholding": {"promoter_pledge_pct": 28.0},
        "peers": {"median_pe": 20.0},
    }
    codes = {f["code"] for f in check_red_flags(bundle)}
    assert {
        "MISSING_VERIFIED_SNAPSHOT",
        "SHARP_REVENUE_DROP",
        "SHARP_PROFIT_DROP",
        "BEARISH_MOMENTUM",
        "HIGH_PROMOTER_PLEDGE",
        "RICH_VS_PEERS",
        "OVERBOUGHT_RSI",
    }.issubset(codes)


def test_verifier_passes_clean_grounded_evaluation():
    bundle = {
        "metrics": {"PE TTM": 15.31, "Durability Score": 95, "Revenue QoQ Growth %": 14.82, "Net Profit QoQ Growth %": 16.77},
        "snapshot": {
            "url": "https://trendlyne.com/equity/1264/SOMANYCERA/somany-ceramics-ltd/",
            "technicals_summary": "Day RSI: 48.2 | Day MACD: 0.5",
        },
        "red_flags": [],
    }
    eval_in = {
        "ticker": "SOMANYCERA",
        "conviction_score": 8,
        "bull_points": [
            "Durability 95 and PE 15.3 [screener]",
            "Revenue QoQ growth 14.82% and profit 16.77% [screener]",
        ],
        "bear_risks": ["RSI 48.2 shows moderate momentum over 2 quarters [snapshot]"],
        "recommended_action": "ADD_TO_WATCHLIST",
        "one_line_verdict": "Solid fundamentals in 2026 at PE 15.31 [screener].",
    }
    updated, res = verify_evaluation(eval_in, bundle, executed_sources={"screener", "snapshot"})
    assert res["passed"] is True
    assert res["action_downgraded"] is False
    assert updated["recommended_action"] == "ADD_TO_WATCHLIST"


def test_verifier_flags_unverified_number_bad_source_contradiction_and_downgrades():
    bundle = {
        "metrics": {"PE TTM": 4.04, "Revenue QoQ Growth %": -32.34, "Net Profit QoQ Growth %": 35.35},
        "snapshot": {
            "url": "https://trendlyne.com/equity/1490/VISAKAIND/visaka-industries-ltd/",
            "technicals_summary": "Day RSI: 38.9 | Day MACD: -1.2",
        },
        "red_flags": [],
    }
    eval_in = {
        "ticker": "VISAKAIND",
        "conviction_score": 8,
        "bull_points": [
            "Strong ROE of 24.5% [shareholding]",  # ungrounded num + unexecuted source
            "Growing revenue and bullish momentum [snapshot]",  # 2 contradictions
        ],
        "bear_risks": ["PE 4.04 cheap"],
        "recommended_action": "ADD_TO_WATCHLIST",
        "one_line_verdict": "Buy now.",
    }
    updated, res = verify_evaluation(eval_in, bundle, executed_sources={"screener", "snapshot"})
    assert res["passed"] is False
    assert 24.5 in res["unverified_numbers"]
    assert "shareholding" in res["invalid_sources"]
    assert len(res["contradictions"]) == 2
    assert res["action_downgraded"] is True
    assert updated["recommended_action"] == "ALERT_ONLY"


def test_verify_batch_drops_unknown_tickers_and_blocks_missing_snapshot():
    evidence = {
        "BADSNAP": {
            "metrics": {"PE TTM": 10.0},
            "snapshot": {"url": "https://trendlyne.com/"},
            "red_flags": [{"code": "MISSING_VERIFIED_SNAPSHOT", "severity": "critical", "detail": "missing"}],
        }
    }
    evals = [
        {
            "ticker": "FAKECO",
            "conviction_score": 9,
            "bull_points": [],
            "bear_risks": [],
            "recommended_action": "ADD_TO_WATCHLIST",
            "one_line_verdict": "Invented",
        },
        {
            "ticker": "BADSNAP",
            "conviction_score": 8,
            "bull_points": ["PE 10.0 [screener]"],
            "bear_risks": [],
            "recommended_action": "ADD_TO_WATCHLIST",
            "one_line_verdict": "Cheap",
        },
    ]
    verified, results = verify_batch(evals, evidence, executed_sources={"screener"})
    assert [e["ticker"] for e in verified] == ["BADSNAP"]
    assert verified[0]["recommended_action"] == "ALERT_ONLY"
    assert results[0]["dropped_unknown_ticker"] is True
    assert results[1]["missing_verified_snapshot"] is True
    assert results[1]["action_downgraded"] is True
