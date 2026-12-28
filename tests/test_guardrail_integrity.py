"""Regression tests for guardrail integrity (Phase 1).

Covers: real Trendlyne CSV header aliases, 0.0 preservation, ASM/GSM
fail-closed gates, and the Radar score/downgrade floor.
"""

from __future__ import annotations

import sqlite3

from langgraph.checkpoint.sqlite import SqliteSaver

import config
import graph
import single_stock_research
import tools
from tl_tools.approved import asm_gsm_guard
from tl_tools.core import verifier
from tl_tools.core.journal import ResearchJournal
from tl_tools.core.rules import check_red_flags

SNAP = {"ticker": "TEST", "url": "https://trendlyne.com/equity/123/TEST/test-ltd/"}


class _FakeChain:
    def __init__(self, responses):
        self._responses = list(responses)

    def invoke(self, _messages):
        return self._responses.pop(0)


def test_red_flags_match_live_trendlyne_csv_headers():
    metrics = {
        "Stock": "TEST",
        "Durability Score": 70,
        "Valuation Score": 60,
        "ROE Ann  %": 10.0,
        "Debt/Equity": 2.0,
        "Rev  Growth Ann  YoY %": -20.0,
        "PAT YoY Gr  FY%": -30.0,
        "Prom Pledge Qtr%": 32.0,
    }
    codes = {f["code"] for f in check_red_flags({"metrics": metrics, "snapshot": SNAP})}
    assert {"SHARP_REVENUE_DROP", "SHARP_PROFIT_DROP", "HIGH_DEBT", "HIGH_PROMOTER_PLEDGE"} <= codes


def test_red_flags_read_live_bfsi_and_deceleration_aliases():
    bfsi = check_red_flags(
        {
            "metrics": {
                "Stock": "BANKCO",
                "Sector": "Banking & Finance",
                "ROE Ann  %": 10.0,
                "PBV Adjusted": 4.2,
                "PE TTM": 12.0,
            },
            "snapshot": SNAP,
        }
    )
    assert "BFSI_RICH_PB_VS_ROE" in {f["code"] for f in bfsi}

    decel = check_red_flags(
        {
            "metrics": {
                "Stock": "DECEL",
                "Rev  Growth Ann  YoY %": 25.0,
                "PAT YoY Gr  FY%": 30.0,
            },
            "financials": {"revenue_yoy_pct": -5.0, "pat_yoy_pct": -4.0},
            "snapshot": SNAP,
        }
    )
    assert "QTR_DECEL_WARNING" in {f["code"] for f in decel}


def test_zero_growth_metric_is_preserved_not_treated_as_missing():
    bundle = {
        "metrics": {
            "Revenue YoY Growth %": 0.0,
            "Revenue Growth Annual YoY %": -40.0,
            "Net Profit YoY Growth %": 0.0,
            "Net Profit Annual YoY Growth %": -40.0,
        },
        "snapshot": SNAP,
    }
    codes = {f["code"] for f in check_red_flags(bundle)}
    assert "SHARP_REVENUE_DROP" not in codes
    assert "SHARP_PROFIT_DROP" not in codes


def test_verifier_uses_live_headers_for_contradictions():
    bundle = {
        "metrics": {"Stock": "TEST", "PAT YoY Gr  FY%": -30.0, "Rev  Growth Ann  YoY %": 25.0},
        "snapshot": SNAP,
        "red_flags": [],
    }
    ev = {
        "ticker": "TEST",
        "conviction_score": 8,
        "recommended_action": "PRIORITY_WATCHLIST",
        "bull_points": [],
        "bear_risks": [],
        "one_line_verdict": "Strong profit growth expected.",
    }
    updated, res = verifier.verify_evaluation(ev, bundle, executed_sources={"screener", "snapshot"})
    assert res["contradictions"], "negative PAT under live header must flag profit-growth contradiction"
    assert res["action_downgraded"] is True
    assert updated["recommended_action"] == "VERIFY_GAP"
    assert updated.get("verifier_downgraded") is True


def test_asm_gsm_unavailable_status_emits_critical_flag_and_blocks_add():
    # Empty/error surveillance payloads must not look like a clean stock.
    assert asm_gsm_guard.surveillance_status({}) != "ok"
    assert asm_gsm_guard.surveillance_status(None) != "ok"
    assert asm_gsm_guard.surveillance_status({"by_ticker": {}}) != "ok"
    assert asm_gsm_guard.surveillance_status({"status": "ok", "by_ticker": []}) != "ok"
    assert asm_gsm_guard.surveillance_status({"status": "empty", "by_ticker": {}}) != "ok"
    assert asm_gsm_guard.surveillance_status({"status": "ok", "by_ticker": {}}) != "ok"
    assert asm_gsm_guard.surveillance_status(
        {"status": "ok", "by_ticker": {"INFY": {"term": "ASM", "stage": "Stage I"}}}
    ) == "ok"

    bundle = {
        "metrics": {"Stock": "TEST", "Durability Score": 80, "Valuation Score": 70},
        "snapshot": SNAP,
        "surveillance": None,
        "surveillance_status": "unavailable",
    }
    flags = check_red_flags(bundle)
    assert any(f["code"] == "ASM_GSM_DATA_UNAVAILABLE" and f["severity"] == "critical" for f in flags)
    bundle["red_flags"] = flags

    ev = {
        "ticker": "TEST",
        "conviction_score": 8,
        "recommended_action": "PRIORITY_WATCHLIST",
        "bull_points": [],
        "bear_risks": [],
        "one_line_verdict": "Clean setup.",
    }
    updated, res = verifier.verify_evaluation(ev, bundle, executed_sources={"screener", "snapshot"})
    assert "asm_gsm_data_unavailable" in res["gate_reasons"]
    assert updated["recommended_action"] == "VERIFY_GAP"
    assert res["action_downgraded"] is True
    assert updated.get("verifier_downgraded") is True
    assert updated["size_tier"] == "NONE"

    # An explicit ok status with no active entry must not emit the unavailable flag.
    ok_flags = check_red_flags({**bundle, "red_flags": [], "surveillance_status": "ok"})
    assert "ASM_GSM_DATA_UNAVAILABLE" not in {f["code"] for f in ok_flags}


def test_blank_or_nan_direct_metric_falls_back_to_alias_value():
    blank_pe = {
        "metrics": {"PE TTM": "", "PE TTM Price to Earnings": 10.0, "ROE Ann  %": 10.0},
        "peers": {"median_pe": 4.0},
        "snapshot": SNAP,
    }
    assert "RICH_VS_PEERS" in {f["code"] for f in check_red_flags(blank_pe)}

    nan_pe = {
        "metrics": {"PE TTM": float("nan"), "PE TTM Price to Earnings": 10.0, "ROE Ann  %": 10.0},
        "peers": {"median_pe": 4.0},
        "snapshot": SNAP,
    }
    assert "RICH_VS_PEERS" in {f["code"] for f in check_red_flags(nan_pe)}


def test_critic_compact_metrics_use_live_header_aliases():
    compact = graph._compact_metrics_for_critic(
        {
            "Stock": "TEST",
            "Sector": "Industrials",
            "Durability Score": 82,
            "Valuation Score": 64,
            "ROE Ann  %": 21.5,
            "ROCE Ann  %": 24.0,
            "Rev  Growth Ann  YoY %": 18.0,
            "PAT YoY Gr  FY%": 27.0,
            "Prom Pledge Qtr%": 0.0,
            "PE TTM": 22.0,
        }
    )
    assert compact["ROE Annual %"] == 21.5
    assert compact["ROCE Annual %"] == 24.0
    assert compact["Revenue YoY Growth %"] == 18.0
    assert compact["Net Profit YoY Growth %"] == 27.0
    assert compact["Prom Pledge Qtr%"] == 0.0
    assert compact["Sector"] == "Industrials"


def test_direct_track_wait_is_blocked_by_substantive_verifier_gates():
    clean_bundle = {
        "metrics": {"Stock": "WAITCO", "Durability Score": 80},
        "snapshot": SNAP,
        "surveillance": None,
        "surveillance_status": "ok",
        "red_flags": [],
    }
    wait_ev = {
        "ticker": "WAITCO",
        "conviction_score": 8,
        "recommended_action": "TRACK_WAIT_FOR_ENTRY",
        "bull_points": [],
        "bear_risks": [],
        "one_line_verdict": "Wait for entry.",
        "track": "long_term",
    }

    # Critic rejection must downgrade a direct TRACK_WAIT and keep it out of proposed actions.
    updated, res = verifier.verify_evaluation(
        wait_ev,
        clean_bundle,
        executed_sources={"screener", "snapshot"},
        critic_result={"entry_verdict": "REJECT", "is_value_trap": True, "biggest_risk": "Value trap"},
    )
    assert res["action_downgraded"] is True
    assert updated["recommended_action"] == "PASS"
    assert updated.get("verifier_downgraded") is True
    assert graph._build_proposed_actions([updated], 7) == []

    # Critic REJECT wins over ASM-unavailable reason, but both remain non-actionable.
    combo = {**clean_bundle, "surveillance_status": "unavailable", "red_flags": []}
    combo["red_flags"] = check_red_flags(combo)
    updated_c, res_c = verifier.verify_evaluation(
        wait_ev,
        combo,
        executed_sources={"screener", "snapshot"},
        critic_result={"entry_verdict": "REJECT", "is_value_trap": True, "biggest_risk": "Value trap"},
    )
    assert updated_c["recommended_action"] == "PASS"
    assert "critic_rejected_or_value_trap" in res_c["gate_reasons"]
    assert "asm_gsm_data_unavailable" in res_c["gate_reasons"]
    assert res_c["action_downgraded"] is True
    assert graph._build_proposed_actions([updated_c], 7) == []

    # Missing ASM/GSM data must downgrade a direct TRACK_WAIT as well.
    unavailable = {**clean_bundle, "surveillance_status": "unavailable", "red_flags": []}
    unavailable["red_flags"] = check_red_flags(unavailable)
    updated2, res2 = verifier.verify_evaluation(
        wait_ev,
        unavailable,
        executed_sources={"screener", "snapshot"},
    )
    assert res2["action_downgraded"] is True
    assert updated2["recommended_action"] == "VERIFY_GAP"
    assert graph._build_proposed_actions([updated2], 7) == []


def test_graph_blocks_finalist_when_asm_gsm_list_is_empty(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "guard.db"), check_same_thread=False)
    try:
        app = graph.build_graph(
            checkpointer=SqliteSaver(conn),
            screener_fn=lambda _url, _filters, screener_key="scan": [
                {
                    "ticker": "TEST",
                    "stock_name": "Test Ltd",
                    "Durability Score": 85,
                    "Valuation Score": 70,
                    "Momentum Score": 60,
                }
            ],
            snapshot_fn=lambda t: {
                "ticker": t,
                "url": f"https://trendlyne.com/equity/1/{t}/",
                "dvm_summary": "Durability 85",
                "technicals_summary": "Day RSI: 55 | Day MACD: 1.0",
            },
            market_pulse_fn=lambda: {
                "status": "ok",
                "indices": {"NIFTY50": "+0.2%"},
                "breadth": {"advances": 25, "declines": 20, "ratio": 1.25},
            },
            # Empty list is treated as unavailable by the fail-closed gate.
            asm_gsm_fn=lambda cache=None: {"status": "empty", "by_ticker": {}, "cache_hit": True},
            journal_store=ResearchJournal(db_path=tmp_path / "j.db"),
            analyst_chain=_FakeChain(
                [
                    graph.AnalystBatch(
                        evaluations=[
                            graph.StockEvaluation(
                                ticker="TEST",
                                conviction_score=8,
                                bull_points=[],
                                bear_risks=[],
                                recommended_action="PRIORITY_WATCHLIST",
                                one_line_verdict="Clean setup.",
                                track="long_term",
                            )
                        ]
                    )
                ]
            ),
        )
        cfg = {"configurable": {"thread_id": "guard_asm_empty"}}
        app.invoke(
            {
                "user_goal": "Test ASM fail closed",
                "screener_override": "quality_growth",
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
            config=cfg,
        )
        vals = app.get_state(cfg).values
        eval0 = next(e for e in vals["evaluations"] if e["ticker"] == "TEST")
        ver0 = next(v for v in vals["verification_results"] if v["ticker"] == "TEST")
        assert eval0.get("verifier_downgraded") is True
        assert ver0.get("critical_red_flag") is True
        assert "asm_gsm_data_unavailable" in ver0.get("gate_reasons", [])
        assert vals["proposed_actions"] == []
        assert any("ASM/GSM surveillance unavailable" in g for g in vals.get("data_gaps", []))
        assert any("[asm_gsm] UNAVAILABLE" in ln for ln in vals.get("execution_logs", []))
    finally:
        conn.close()


def test_single_stock_live_mode_blocks_when_asm_unavailable(monkeypatch, tmp_path):
    monkeypatch.setattr(
        tools,
        "inspect_stock_snapshot",
        lambda sym: {
            "ticker": sym,
            "url": f"https://trendlyne.com/equity/5/{sym}/m/",
            "sector": "Industrials",
            "technicals_summary": "Day RSI: 55 | Day MACD: 1.0",
        },
    )
    monkeypatch.setattr(
        asm_gsm_guard,
        "get_asm_gsm_list",
        lambda cache=None: {"status": "empty", "by_ticker": {}},
    )
    res = single_stock_research.research_single_stock(
        "TESTCO",
        horizon="long_term",
        use_llm=False,
        save_report=False,
        persist_journal=False,
        section_fn=lambda _url, _sec: {},
        filings_fn=lambda _t: {"announcements": [], "risk_alerts": []},
        upstox_fn=lambda _k: ([], "error"),
        upcoming_events_fn=lambda _t: [],
        sector_rotation_fn=lambda: [],
        journal_db=tmp_path / "single.db",
    )
    codes = {f["code"] for f in res["red_flags"]}
    assert "ASM_GSM_DATA_UNAVAILABLE" in codes
    assert res["evaluation"]["recommended_action"] not in ("PRIORITY_WATCHLIST", "ADD_TO_WATCHLIST")
    assert any("ASM/GSM surveillance unavailable" in w for w in res["warnings"])


def test_radar_floor_and_verifier_downgrade_are_not_proposed():
    assert int(config.LIMITS["min_conviction_for_radar"]) == 5

    # Direct LLM TRACK_WAIT at score 5 is a legitimate Radar candidate.
    radar_ok = [
        {
            "ticker": "RADAROK",
            "conviction_score": 5,
            "recommended_action": "TRACK_WAIT_FOR_ENTRY",
            "track": "long_term",
            "one_line_verdict": "Wait for confirmation.",
        }
    ]
    proposed_ok = graph._build_proposed_actions(radar_ok, 7)
    assert [(a["ticker"], a["watchlist"]) for a in proposed_ok] == [("RADAROK", "AI_Research_Radar")]

    # Too-low direct TRACK_WAIT is dropped.
    proposed_low = graph._build_proposed_actions(
        [{**radar_ok[0], "ticker": "RADARLOW", "conviction_score": 4}], 7
    )
    assert proposed_low == []

    # Low-score actionable LLM proposal gets verifier-downgraded and must stay report-only.
    bundle = {
        "metrics": {"Stock": "LOWSCORE", "Durability Score": 80},
        "snapshot": SNAP,
        "surveillance": None,
        "surveillance_status": "ok",
        "red_flags": [],
    }
    ev = {
        "ticker": "LOWSCORE",
        "conviction_score": 4,
        "recommended_action": "PRIORITY_WATCHLIST",
        "bull_points": [],
        "bear_risks": [],
        "one_line_verdict": "Low conviction.",
        "track": "long_term",
    }
    updated, res = verifier.verify_evaluation(ev, bundle, executed_sources={"screener", "snapshot"})
    assert res["action_downgraded"] is True
    assert updated["recommended_action"] == "TRACK_WAIT_FOR_ENTRY"
    assert updated.get("verifier_downgraded") is True
    assert graph._build_proposed_actions([updated], 7) == []
