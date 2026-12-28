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
        screener_fn=lambda _url, _filters, **_kwargs: [],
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
    assert "[screener] ERROR" not in logs


def test_mmi_euphoria_sizes_down_instead_of_blocking_breakout():
    from tl_tools.core.rules import compute_deterministic_position_plan

    bundle = {"snapshot": {"upstox_tech": {"ltp": 100.0, "atr_14_pct": 5.0}}, "red_flags": []}
    base = compute_deterministic_position_plan(bundle, {"stance": "RISK_ON", "mmi_value": 55.0}, [])
    euph = compute_deterministic_position_plan(bundle, {"stance": "RISK_ON", "mmi_value": 82.0}, [])
    assert euph["suggested_weight_pct"] < base["suggested_weight_pct"]
    assert "0.75x" in euph["sizing_basis"]
    assert any("MMI>=82" in r for r in euph["reasons"])


def test_regime_hysteresis_two_sessions_and_crash_override(tmp_path):
    from tl_tools.core.cache import TTLCache
    from tl_tools.core.rules import apply_regime_hysteresis

    cache = TTLCache(db_path=tmp_path / "hyst.db")
    r0 = apply_regime_hysteresis({"sub_regime": "BULL_EXPANSION", "india_vix": 13.0}, cache=cache, session_date="2026-12-22")
    assert r0["sub_regime"] == "BULL_EXPANSION"
    assert r0["hysteresis_pending"] == ""

    # Day 1 shift -> held at BULL_EXPANSION with (1/2) pending
    r1 = apply_regime_hysteresis({"sub_regime": "SIDEWAYS_CHOP", "india_vix": 15.0}, cache=cache, session_date="2026-12-23")
    assert r1["sub_regime"] == "BULL_EXPANSION"
    assert r1["raw_sub_regime"] == "SIDEWAYS_CHOP"
    assert r1["hysteresis_pending"] == "SIDEWAYS_CHOP (1/2)"

    # Same session repeat must NOT double-count
    r1_dup = apply_regime_hysteresis({"sub_regime": "SIDEWAYS_CHOP", "india_vix": 15.0}, cache=cache, session_date="2026-12-23")
    assert r1_dup["sub_regime"] == "BULL_EXPANSION"
    assert r1_dup["hysteresis_pending"] == "SIDEWAYS_CHOP (1/2)"

    # Day 2 shift -> confirmed
    r2 = apply_regime_hysteresis({"sub_regime": "SIDEWAYS_CHOP", "india_vix": 15.5}, cache=cache, session_date="2026-12-24")
    assert r2["sub_regime"] == "SIDEWAYS_CHOP"
    assert r2["hysteresis_pending"] == ""

    # Crash override (BEAR_DEFENSIVE + VIX >= 22) switches immediately
    rc = apply_regime_hysteresis({"sub_regime": "BEAR_DEFENSIVE", "india_vix": 23.4}, cache=cache, session_date="2026-12-25")
    assert rc["sub_regime"] == "BEAR_DEFENSIVE"
    assert rc["hysteresis_pending"] == ""


def test_default_skips_pass2_retry_and_logs_ablation_columns(tmp_path, monkeypatch):
    import sqlite3
    from langgraph.checkpoint.sqlite import SqliteSaver
    from tl_tools.core.journal import ResearchJournal

    monkeypatch.setitem(config.SCREENERS, "quality_growth", "https://trendlyne.com/screener/primary/")
    monkeypatch.setitem(config.SCREENERS, "backup_value", "https://trendlyne.com/screener/backup/")
    calls = {"screeners": []}

    class _Cmd:
        def invoke(self, _msgs):
            return graph.CommanderDecision(selected_screener="quality_growth", rank_preset="quality", reasoning="ablation")

    class _Ana:
        def invoke(self, _msgs):
            return graph.AnalystBatch(
                evaluations=[
                    graph.StockEvaluation(
                        ticker="AAA",
                        conviction_score=8,
                        bull_points=["ROE 18% [screener]"],
                        bear_risks=["Rich PE"],
                        recommended_action="ADD_TO_WATCHLIST",
                        one_line_verdict="Only 1 pick",
                    )
                ]
            )

    j_db = tmp_path / "j.db"
    journal = ResearchJournal(db_path=j_db)
    cp_conn = sqlite3.connect(str(tmp_path / "cp.db"), check_same_thread=False)
    try:
        app = graph.build_graph(
            checkpointer=SqliteSaver(cp_conn),
            screener_fn=lambda _u, _f, screener_key="q": calls["screeners"].append(screener_key) or [{"ticker": "AAA", "ROE Annual %": 18.0}],
            snapshot_fn=lambda t: {"ticker": t, "url": f"https://trendlyne.com/equity/1/{t}/", "dvm_summary": "D:70", "recent_triggers": []},
            market_pulse_fn=lambda: {"status": "ok", "indices": {"NIFTY50": "+0.9%"}, "breadth": {"advances": 38, "declines": 12, "ratio": 3.0}, "nifty_trend": {"pct_vs_dma50": 3.0, "pct_vs_dma200": 6.0}},
            commander_chain=_Cmd(),
            analyst_chain=_Ana(),
            journal_store=journal,
        )
        cfg = {"configurable": {"thread_id": "t_no_auto_retry"}}
        app.invoke({"user_goal": "Test opt-in retry", "attempt": 1}, config=cfg)
        vals = app.get_state(cfg).values
        assert calls["screeners"] == ["quality_growth"]  # NO auto Pass 2!
        assert any("skipping Pass 2 (opt-in --allow-retry)" in ln for ln in vals.get("execution_logs", []))

        graph.persist_journal_from_state("t_no_auto_retry", vals, "pending_report_only", journal_store=journal)
        with sqlite3.connect(str(j_db)) as conn:
            row = conn.execute(
                "SELECT sub_regime, playbook_preferred_screener, commander_selected_screener FROM scan_quality WHERE thread_id=?",
                ("t_no_auto_retry",),
            ).fetchone()
        assert row is not None
        assert row[0] == "BULL_EXPANSION"
        assert row[1] != ""
        assert row[2] == "quality_growth"
    finally:
        cp_conn.close()
