"""Offline tests for the deterministic 5-Regime Playbook Matrix & Commander guardrail."""

from __future__ import annotations

import config
import graph
from tl_tools.core.rules import compute_market_regime, get_regime_playbook


def test_five_sub_regimes_and_unknown_honesty():
    assert compute_market_regime(None)["sub_regime"] == "UNKNOWN"
    assert compute_market_regime({})["sub_regime"] == "UNKNOWN"

    # Today's exact 2026-12-27 payload: structural BULLISH + 1D RISK_OFF -> BULL_PULLBACK
    today = {
        "indices": {"NIFTY50": "-0.96%"},
        "breadth": {"advances": 8, "declines": 42, "ratio": 0.19},
        "india_vix": 12.66,
        "fii_dii_net_cr": {"fii": -1855.15, "dii": 2211.2},
        "nifty_trend": {"pct_vs_dma50": 1.97, "pct_vs_dma200": 5.25},
        "tickertape_mmi": {"value": 56.24, "zone": "GREED"},
    }
    r_pb = compute_market_regime(today)
    assert r_pb["stance"] == "RISK_OFF"
    assert r_pb["structural_trend"] == "BULLISH"
    assert r_pb["tape_1d"] == "RISK_OFF"
    assert r_pb["sub_regime"] == "BULL_PULLBACK"

    # BULL_EXPANSION
    r_exp = compute_market_regime(
        {
            "indices": {"NIFTY50": "+1.1%"},
            "breadth": {"advances": 38, "declines": 12, "ratio": 3.1},
            "india_vix": 13.0,
            "fii_dii_net_cr": {"fii": 1500.0, "dii": 400.0},
            "nifty_trend": {"pct_vs_dma50": 3.5, "pct_vs_dma200": 8.2},
        }
    )
    assert r_exp["sub_regime"] == "BULL_EXPANSION"

    # BEAR_DEFENSIVE
    r_bear = compute_market_regime(
        {
            "indices": {"NIFTY50": "-1.5%"},
            "breadth": {"advances": 10, "declines": 40, "ratio": 0.25},
            "india_vix": 23.5,
            "fii_dii_net_cr": {"fii": -2800.0, "dii": 1200.0},
            "nifty_trend": {"pct_vs_dma50": -4.2, "pct_vs_dma200": -6.0},
        }
    )
    assert r_bear["sub_regime"] == "BEAR_DEFENSIVE"

    # EARLY_RECOVERY (below 200DMA, reclaiming 50DMA + strong 1D tape)
    r_rec = compute_market_regime(
        {
            "indices": {"NIFTY50": "+1.0%"},
            "breadth": {"advances": 34, "declines": 16, "ratio": 2.1},
            "india_vix": 16.0,
            "fii_dii_net_cr": {"fii": 1200.0, "dii": 300.0},
            "nifty_trend": {"pct_vs_dma50": 1.8, "pct_vs_dma200": -3.5},
        }
    )
    assert r_rec["sub_regime"] == "EARLY_RECOVERY"

    # SIDEWAYS_CHOP (mixed signals)
    r_chop = compute_market_regime(
        {
            "indices": {"NIFTY50": "+0.1%"},
            "breadth": {"advances": 25, "declines": 25, "ratio": 1.0},
            "india_vix": 15.5,
            "nifty_trend": {"pct_vs_dma50": -0.5, "pct_vs_dma200": 2.1},
        }
    )
    assert r_chop["sub_regime"] == "SIDEWAYS_CHOP"


def test_regime_playbook_breakout_gating():
    avail = list(config.SCREENERS.keys())

    pb_exp = get_regime_playbook({"sub_regime": "BULL_EXPANSION"}, available_screeners=avail)
    assert pb_exp["block_breakouts"] is False
    assert "momentum_breakout" in pb_exp["allowed_screeners"]

    pb_pull = get_regime_playbook({"sub_regime": "BULL_PULLBACK"}, horizon="swing_1w", available_screeners=avail)
    assert pb_pull["block_breakouts"] is True
    assert "momentum_breakout" not in pb_pull["allowed_screeners"]

    pb_bear = get_regime_playbook({"sub_regime": "BEAR_DEFENSIVE"}, horizon="swing_1w", available_screeners=avail)
    assert pb_bear["block_breakouts"] is True
    assert "momentum_breakout" not in pb_bear["allowed_screeners"]

    pb_rec_auto = get_regime_playbook({"sub_regime": "EARLY_RECOVERY"}, horizon="auto", available_screeners=avail)
    assert pb_rec_auto["block_breakouts"] is True
    pb_rec_sw = get_regime_playbook({"sub_regime": "EARLY_RECOVERY"}, horizon="swing_1w", available_screeners=avail)
    assert pb_rec_sw["block_breakouts"] is False
    assert "rel_momentum_leaders" in pb_rec_sw["allowed_screeners"]


def test_commander_guardrail_overrides_out_of_playbook_screener():
    class _FakeDecision:
        selected_screener = "momentum_breakout"
        rank_preset = "swing"
        plan_summary = "Try swing breakouts."
        reasoning = "test"
        filter_overrides = {}
        preferred_plugins = []

    class _FakeChain:
        def invoke(self, messages):
            return _FakeDecision()

    # SIDEWAYS_CHOP has stance='NEUTRAL' (defensive=False) — matrix must STILL block momentum_breakout!
    app = graph.build_graph(
        commander_chain=_FakeChain(),
        screener_fn=lambda key, url, filters: [],
        snapshot_fn=lambda ticker, stock_name=None: {"ticker": ticker, "url": "https://trendlyne.com/equity/1/X/x/"},
        market_pulse_fn=lambda: {
            "indices": {"NIFTY50": "+0.1%"},
            "breadth": {"advances": 25, "declines": 25, "ratio": 1.0},
            "india_vix": 15.5,
            "nifty_trend": {"pct_vs_dma50": -0.5, "pct_vs_dma200": 2.1},
        },
        analyst_chain=None,
    )
    res = app.invoke(
        {
            "user_goal": "Find good setups",
            "horizon": "auto",
            "attempt": 1,
            "selected_screener": "quality_growth",
            "active_filters": dict(config.FILTERS),
            "filtered_candidates": [],
            "deep_snapshots": [],
            "needs_retry": False,
            "evaluations": [],
            "proposed_actions": [],
            "execution_logs": [],
            "auth_paused": False,
            "dry_run": True,
        },
        config={"configurable": {"thread_id": "t_matrix_guard"}},
    )
    logs = "\n".join(res.get("execution_logs") or [])
    assert res["selected_screener"] != "momentum_breakout"
    assert "regime_matrix (SIDEWAYS_CHOP) guardrail overrode" in logs
