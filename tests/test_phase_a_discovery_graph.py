"""Offline tests for Phase 2 layered-discovery graph wiring, report & signal-card integration."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver

import graph
from tl_tools.core.evidence import EvidenceStore
from tl_tools.core.journal import ResearchJournal
from tl_tools.core.thesis import ThesisStore
from tl_tools.core.signal_card import build_signal_card, format_signal_card_prompt

_ROW = {
    "ticker": "AAA",
    "stock_name": "Alpha Ltd",
    "Sector": "IT",
    "Industry": "Software",
    "Durability Score": 88.0,
    "ROE Annual %": 22.0,
    "ROCE Annual %": 25.0,
    "Debt/Equity": 0.2,
    "Prom Pledge Qtr%": 0.0,
    "PAT YoY Gr  Qtr%": 20.0,
    "Net Profit Annual YoY Growth %": 15.0,
    "Revenue YoY Growth %": 12.0,
    "PE TTM": 18.0,
    "PE 5Yr Average": 30.0,
    "Valuation Score": 70.0,
    "Momentum Score": 65.0,
}


class _CommanderStub:
    def invoke(self, _msgs):
        return graph.CommanderDecision(
            selected_screener="quality_growth",
            rank_preset="quality",
            reasoning="offline discovery test",
        )


class _AnalystStub:
    def __init__(self, prompts: list[str] | None = None):
        self.prompts = prompts if prompts is not None else []

    def invoke(self, msgs):
        self.prompts.append(msgs[1].content)
        return graph.AnalystBatch(
            evaluations=[
                graph.StockEvaluation(
                    ticker="AAA",
                    conviction_score=8,
                    bull_points=["ROE 22% [screener]"],
                    bear_risks=["PE 18x [screener]"],
                    recommended_action="ALERT_ONLY",
                    one_line_verdict="Clean compounder with reasonable valuation.",
                    track="long_term",
                )
            ]
        )


class _CriticStub:
    def __init__(self, prompts: list[str] | None = None):
        self.prompts = prompts if prompts is not None else []

    def invoke(self, msgs):
        self.prompts.append(msgs[1].content)
        return graph.CriticBatch(
            assessments=[
                graph.CriticAssessment(
                    ticker="AAA",
                    biggest_risk="Valuation still full vs peers",
                    entry_verdict="CONFIRM",
                    is_value_trap=False,
                )
            ]
        )


def _invoke_graph(tmp_path: Path, *, critic_chain=None, monkeypatch=None):
    conn = sqlite3.connect(str(tmp_path / "cp.db"), check_same_thread=False)
    analyst = _AnalystStub()
    journal = ResearchJournal(db_path=tmp_path / "journal.db")
    app = graph.build_graph(
        checkpointer=SqliteSaver(conn),
        screener_fn=lambda _u, _f, **_kw: [dict(_ROW)],
        snapshot_fn=lambda t: {
            "ticker": t,
            "url": f"https://trendlyne.com/equity/1/{t}/",
            "dvm_summary": "D:88",
        },
        journal_store=journal,
        market_pulse_fn=lambda: {"status": "ok", "indices": {"NIFTY50": "+0.2%"}},
        commander_chain=_CommanderStub(),
        analyst_chain=analyst,
        critic_chain=critic_chain,
    )
    cfg = {"configurable": {"thread_id": "thr_discovery_graph"}}
    try:
        app.invoke({"user_goal": "Find quality compounders", "attempt": 1, "dry_run": True}, config=cfg)
        vals = app.get_state(cfg).values
    finally:
        conn.close()
    return vals, analyst, journal


def test_discovery_state_report_signal_card_axes_and_evidence_persistence(tmp_path: Path):
    vals, analyst, journal = _invoke_graph(tmp_path)
    disc = vals.get("discovery_pool") or {}
    assert disc.get("universe_size") == 1
    assert disc.get("eligible_count") == 1
    assert disc.get("union_size") == 1
    member = (disc.get("members") or {}).get("AAA") or {}
    assert "quality_compounder" in (member.get("lenses") or [])
    assert "quality_compounder" in ((disc.get("lens_counts") or {}).keys())
    assert isinstance(disc.get("lens_tops"), dict) and disc["lens_tops"].get("quality_compounder")

    sc = vals.get("evidence_scorecard") or {}
    sc_aaa = (sc.get("stocks") or {}).get("AAA") or {}
    assert sc_aaa.get("axes")
    assert vals.get("prefilter_tech") is not None

    ev = next(e for e in vals["evaluations"] if e["ticker"] == "AAA")
    assert ev.get("lenses")
    assert ev.get("scorecard_axes")
    assert ev.get("evidence_confidence") in ("LOW", "MEDIUM", "HIGH")
    # Phase 3 shadow thesis/EV wiring is active but flags stay OFF (legacy sizing)
    assert ev.get("thesis_id") and ev.get("thesis_payload")
    assert ev.get("sizing_model") == "legacy"
    assert ev.get("decision_policy") == "legacy"
    assert ev.get("ev_status") in ("OK", "NO_POSITIVE_EDGE", "INCOMPLETE")
    assert ev.get("ev_return_pct") is not None or ev.get("ev_status") == "INCOMPLETE"

    assert analyst.prompts, "analyst should receive a signal-card prompt"
    prompt = analyst.prompts[0]
    assert "STOCK_ID: AAA" in prompt
    assert "AXES:" in prompt
    assert "LENSES:" in prompt
    assert prompt.index("STOCK_ID:") < prompt.index("AXES:") < prompt.index("BULL:")

    md = graph.format_markdown_report(vals)
    assert "## Discovery Lenses (Layered Gates)" in md
    assert "## Multi-Axis Scorecard (Sector-Relative, Diagnostic)" in md
    assert "`quality_compounder`" in md
    assert "**Layered Discovery**: Lenses:" in md
    assert "`quality_compounder`" in md

    # Persist graph state into Evidence Lake idempotently with lenses/axes attached
    graph.persist_journal_from_state("thr_discovery_graph", vals, "pending_report_only", journal_store=journal)
    graph.persist_journal_from_state("thr_discovery_graph", vals, "pending_report_only", journal_store=journal)
    store = EvidenceStore(journal.db_path)
    rows = store.list_candidates(scan_id="thr_discovery_graph", limit=10)
    assert len(rows) == 1
    aaa = rows[0]
    assert aaa["ticker"] == "AAA"
    assert "quality_compounder" in (aaa.get("lenses") or [])
    assert isinstance(aaa.get("axes"), dict) and aaa["axes"]
    assert aaa.get("rank_score") is not None
    tstore = ThesisStore(journal.db_path)
    got_thesis = tstore.get_thesis(ev["thesis_id"])
    assert got_thesis is not None and got_thesis["ticker"] == "AAA"
    assert got_thesis["scenarios"] and len(tstore.list_versions(ev["thesis_id"])) == 1


def test_report_discovery_sections_are_conditional():
    empty_state = {
        "user_goal": "",
        "selected_screener": "",
        "attempt": 1,
        "applied_filters": {},
        "filtered_candidates": [],
        "deep_snapshots": [],
        "proposed_actions": [],
        "evaluations": [],
    }
    md = graph.format_markdown_report(empty_state)
    assert "## Discovery Lenses (Layered Gates)" not in md
    assert "## Multi-Axis Scorecard (Sector-Relative, Diagnostic)" not in md


def test_signal_card_axes_line_ordering_and_omission_when_absent():
    card = build_signal_card(
        {"ticker": "ABC"},
        lenses=["quality_compounder", "valuation_reset"],
        scorecard={
            "axes": {"quality": {"score": 80.0}, "valuation": 40.0},
            "confidence": "MEDIUM",
            "overall_coverage_pct": 55.0,
        },
    )
    prompt = format_signal_card_prompt(card)
    assert "AXES:" in prompt
    assert "Q80" in prompt and "V40" in prompt
    assert "LENSES: quality_compounder, valuation_reset" in prompt
    assert prompt.index("STOCK_ID:") < prompt.index("AXES:") < prompt.index("BULL:")

    card_empty = build_signal_card({"ticker": "ABC"})
    assert "AXES:" not in format_signal_card_prompt(card_empty)


def test_discovery_failure_falls_back_without_breaking_scan(tmp_path: Path, monkeypatch):
    def _boom(*_args, **_kwargs):
        raise RuntimeError("discovery exploded")

    monkeypatch.setattr(graph.lenses, "discover_candidates", _boom)
    vals, analyst, journal = _invoke_graph(tmp_path)
    assert vals.get("discovery_pool") == {}
    assert any("Layered discovery skipped: RuntimeError" in g for g in (vals.get("data_gaps") or []))
    assert any(e.get("ticker") == "AAA" for e in (vals.get("evaluations") or []))
    # Auth/execution still completes cleanly and report can render
    assert "## Evaluations" in graph.format_markdown_report(vals)


def test_critic_receives_lenses_scorecard_axes_and_conflicts(tmp_path: Path):
    critic = _CriticStub()
    vals, _analyst, _journal = _invoke_graph(tmp_path, critic_chain=critic)
    assert critic.prompts
    cp = critic.prompts[0]
    assert '"lenses"' in cp
    assert '"scorecard_axes"' in cp
    assert '"axis_conflicts"' in cp
    assert "AAA" in cp
    assert any(c.get("ticker") == "AAA" for c in (vals.get("critic_reviews") or []))
