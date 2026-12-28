"""Phase 3 regression tests: watchlist fail-closed, HITL, journal/PIT idempotency."""

from __future__ import annotations

import contextlib
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.sqlite import SqliteSaver

import config
import graph
import tools
import ui_server
from tl_tools.core.journal import ResearchJournal
from tl_tools.core.pit import PITStore


# ---------------------------------------------------------------------------
# Watchlist DOM-state fail-closed behavior
# ---------------------------------------------------------------------------
class _FakeKeyboard:
    def __init__(self):
        self.pressed: list[str] = []

    def press(self, key: str):
        self.pressed.append(key)


class _FakePage:
    def __init__(self):
        self.keyboard = _FakeKeyboard()

    def locator(self, _selector):
        return _ZeroLocator()


class _ZeroLocator:
    def __init__(self):
        self.first = self

    def count(self):
        return 0

    def is_visible(self):
        return False


class _ExplodingEvaluateModal:
    def __init__(self):
        self.clicked = 0

    def evaluate(self, _script):
        raise RuntimeError("element detached")

    def locator(self, _selector):
        return _ZeroLocator()

    def click(self):
        self.clicked += 1


class _CheckboxRaises(_ZeroLocator):
    def count(self):
        return 1

    def is_checked(self):
        raise RuntimeError("checkbox detached")


class _ModalCheckboxError(_ExplodingEvaluateModal):
    def evaluate(self, _script):
        return "<div data-myaction='/relationships/add/'>Watchlist</div>"

    def locator(self, selector):
        if "checkbox" in selector:
            return _CheckboxRaises()
        return _ZeroLocator()


class _EmptyHtmlModal(_ExplodingEvaluateModal):
    def evaluate(self, _script):
        return ""


class _HiddenAddTarget(_ZeroLocator):
    def count(self):
        return 1

    def is_visible(self):
        return False


class _HiddenAddModal(_ExplodingEvaluateModal):
    def evaluate(self, _script):
        return "<div>Watchlist row</div>"

    def locator(self, selector):
        if "relationships/add" in selector:
            return _HiddenAddTarget()
        return _ZeroLocator()


def _patch_watchlist_page(monkeypatch, modal):
    page = _FakePage()

    @contextlib.contextmanager
    def fake_open():
        yield page

    class _Button:
        def click(self):
            return None

    monkeypatch.setattr(tools, "open_trendlyne_page", fake_open)
    monkeypatch.setattr(tools, "navigate_to_stock_by_ticker", lambda *_a, **_kw: None)
    monkeypatch.setattr(tools, "_save_debug_screenshot", lambda *_a, **_kw: Path("shot.png"))
    monkeypatch.setattr(tools, "_first_visible", lambda *_a, **_kw: ("btn", _Button()))
    monkeypatch.setattr(tools, "_is_button_already_added", lambda *_a, **_kw: False)
    monkeypatch.setattr(tools, "_polite_pause", lambda *_a, **_kw: None)
    monkeypatch.setattr(tools, "_find_watchlist_modal_item", lambda *_a, **_kw: ("modal", modal))
    return page


def test_watchlist_aborts_when_modal_html_unverifiable(monkeypatch):
    modal = _ExplodingEvaluateModal()
    page = _patch_watchlist_page(monkeypatch, modal)
    result = tools.add_to_trendlyne_watchlist("TEST", "AI_Research_Radar", dry_run=False)
    assert result.startswith("FAILED_UNVERIFIED_MODAL_STATE")
    assert modal.clicked == 0
    assert "Escape" in page.keyboard.pressed


def test_watchlist_aborts_when_checkbox_state_unverifiable(monkeypatch):
    modal = _ModalCheckboxError()
    page = _patch_watchlist_page(monkeypatch, modal)
    result = tools.add_to_trendlyne_watchlist("TEST", "AI_Research_Radar", dry_run=False)
    assert result.startswith("FAILED_UNVERIFIED_CHECKBOX_STATE")
    assert modal.clicked == 0
    assert "Escape" in page.keyboard.pressed


# ---------------------------------------------------------------------------
# Journal / PIT idempotency
# ---------------------------------------------------------------------------
def test_watchlist_aborts_on_empty_html_or_hidden_add_target(monkeypatch):
    for modal in (_EmptyHtmlModal(), _HiddenAddModal()):
        page = _patch_watchlist_page(monkeypatch, modal)
        result = tools.add_to_trendlyne_watchlist("TEST", "AI_Research_Radar", dry_run=False)
        assert result.startswith("FAILED_UNVERIFIED_MODAL_STATE")
        assert modal.clicked == 0
        assert "Escape" in page.keyboard.pressed


def test_log_entries_idempotent_per_thread_ticker_and_keeps_other_tickers(tmp_path):
    j = ResearchJournal(tmp_path / "journal.db")
    j.log_entries("t1", [{"ticker": "AAA", "action": "ALERT_ONLY", "user_decision": "pending_report_only", "run_date": "2026-12-20T10:00:00"}])
    j.log_entries("t1", [{"ticker": "BBB", "action": "TRACK_WAIT_FOR_ENTRY", "user_decision": "pending_report_only"}])
    # Re-persisting same ticker replaces the row instead of duplicating it (preserving original run_date),
    # and duplicate tickers inside one call collapse to the last entry.
    j.log_entries("t1", [
        {"ticker": "AAA", "action": "ALERT_ONLY", "user_decision": "pending"},
        {"ticker": "AAA", "action": "PRIORITY_WATCHLIST", "user_decision": "approved"},
    ])
    with j._connect() as conn:
        rows = [tuple(r) for r in conn.execute(
            "SELECT ticker, action, user_decision, run_date FROM journal_entries WHERE thread_id='t1' ORDER BY ticker"
        )]
    assert rows == [
        ("AAA", "PRIORITY_WATCHLIST", "approved", "2026-12-20T10:00:00"),
        ("BBB", "TRACK_WAIT_FOR_ENTRY", "pending_report_only", rows[1][3]),
    ]


def test_persist_journal_idempotent_and_preserves_both_passes_in_pit(tmp_path):
    j = ResearchJournal(tmp_path / "journal.db")
    state_vals = {
        "market_regime": {"stance": "NEUTRAL"},
        "evaluations": [
            {"ticker": "AAA", "conviction_score": 8, "recommended_action": "PRIORITY_WATCHLIST", "track": "long_term"},
            {"ticker": "BBB", "conviction_score": 6, "recommended_action": "TRACK_WAIT_FOR_ENTRY", "track": "swing"},
        ],
        # Current pass only holds BBB; Pass 1 AAA must survive via all_*.
        "filtered_candidates": [{"ticker": "BBB", "LTP": 200.0, "Sector": "IT"}],
        "deep_snapshots": [
            {
                "ticker": "BBB",
                "url": "https://trendlyne.com/equity/2/BBB/bbb/",
                "snapshot_status": "ok",
                "dvm_summary": "Durability 80",
            }
        ],
        "all_candidates": [
            {"ticker": "AAA", "LTP": 100.0, "Sector": "IT"},
            {"ticker": "BBB", "LTP": 200.0, "Sector": "IT"},
        ],
        "all_snapshots": [
            {
                "ticker": "AAA",
                "url": "https://trendlyne.com/equity/1/AAA/aaa/",
                "snapshot_status": "ok",
                "sector": "IT",
                "dvm_summary": "Durability 90",
            },
            {
                "ticker": "BBB",
                "url": "https://trendlyne.com/equity/2/BBB/bbb/",
                "snapshot_status": "ok",
                "sector": "IT",
                "dvm_summary": "Durability 80",
            },
        ],
    }
    assert graph.persist_journal_from_state("thr", state_vals, "pending_report_only", journal_store=j) == 2
    assert graph.persist_journal_from_state("thr", state_vals, "approved", journal_store=j) == 2

    with j._connect() as conn:
        entry_rows = conn.execute(
            "SELECT ticker, user_decision FROM journal_entries WHERE thread_id='thr' ORDER BY ticker"
        ).fetchall()
        sq_rows = conn.execute(
            "SELECT thread_id FROM scan_quality WHERE thread_id='thr'"
        ).fetchall()
    assert [tuple(r) for r in entry_rows] == [("AAA", "approved"), ("BBB", "approved")]
    assert len(sq_rows) == 1

    pit = PITStore(tmp_path / "pit_snapshots.db")
    assert pit.get_history("AAA", "snapshot_core")
    assert pit.get_history("BBB", "snapshot_core")


# ---------------------------------------------------------------------------
# UI HITL decline / approve
# ---------------------------------------------------------------------------
class _Chain:
    def __init__(self, response):
        self.response = response

    def invoke(self, _messages):
        return self.response


def _seed_paused_run(thread_id: str, journal: ResearchJournal) -> None:
    conn = sqlite3.connect(str(config.CHECKPOINTS_DB), check_same_thread=False)
    try:
        saver = SqliteSaver(conn)
        app = graph.build_graph(
            checkpointer=saver,
            screener_fn=lambda *_a, **_kw: [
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
                "snapshot_status": "ok",
                "dvm_summary": "Durability Score 85/100",
                "technicals_summary": "Day RSI: 55.0 | Day MACD: 1.0",
            },
            market_pulse_fn=lambda: {
                "status": "ok",
                "indices": {"NIFTY50": "+0.2%"},
                "breadth": {"advances": 25, "declines": 20, "ratio": 1.25},
            },
            asm_gsm_fn=lambda cache=None: {
                "status": "ok",
                "by_ticker": {"INFY": {"term": "ASM", "stage": "Stage I"}},
                "cache_hit": True,
            },
            journal_store=journal,
            commander_chain=_Chain(
                graph.CommanderDecision(
                    selected_screener="quality_growth",
                    rank_preset="quality",
                    filter_overrides={},
                    plan_summary="seed",
                    reasoning="seed",
                )
            ),
            analyst_chain=_Chain(
                graph.AnalystBatch(
                    evaluations=[
                        graph.StockEvaluation(
                            ticker="TEST",
                            conviction_score=8,
                            bull_points=["Durability 85 [screener]"],
                            bear_risks=[],
                            recommended_action="PRIORITY_WATCHLIST",
                            one_line_verdict="Clean setup.",
                            track="long_term",
                        )
                    ]
                )
            ),
            critic_chain=_Chain(
                graph.CriticBatch(
                    assessments=[
                        graph.CriticAssessment(
                            ticker="TEST",
                            biggest_risk="Execution",
                            entry_verdict="CONFIRM",
                            is_value_trap=False,
                        )
                    ]
                )
            ),
        )
        app.invoke(
            {
                "user_goal": "HITL test",
                "attempt": 1,
                "selected_screener": "quality_growth",
                "active_filters": {},
                "filtered_candidates": [],
                "deep_snapshots": [],
                "needs_retry": False,
                "evaluations": [],
                "proposed_actions": [],
                "execution_logs": [],
                "auth_paused": False,
                "dry_run": True,
            },
            config={"configurable": {"thread_id": thread_id}},
        )
        state_vals = app.get_state({"configurable": {"thread_id": thread_id}}).values
        assert "executor" in tuple(app.get_state({"configurable": {"thread_id": thread_id}}).next or ())
        assert state_vals["proposed_actions"]
        graph.persist_journal_from_state(
            thread_id, state_vals, "pending_report_only", journal_store=journal
        )
    finally:
        conn.close()


def test_ui_hitl_decline_makes_zero_watchlist_calls(tmp_path, monkeypatch):
    journal = ResearchJournal(ui_server.JOURNAL_DB)
    _seed_paused_run("decline_thread", journal)
    watchlist_calls: list[tuple] = []
    monkeypatch.setattr(
        tools,
        "add_to_trendlyne_watchlist",
        lambda *a, **kw: watchlist_calls.append((a, kw)) or "SHOULD_NOT_RUN",
    )
    monkeypatch.setattr(tools, "send_summary_alert", lambda *_a, **_kw: "Report stub")

    client = TestClient(ui_server.app, base_url="http://127.0.0.1:8765")
    r = client.post(
        "/api/runs/decline_thread/decision",
        json={"decision": "decline", "confirm": True},
    )
    assert r.status_code == 200
    assert r.json()["status"] == "declined"
    assert watchlist_calls == []

    with journal._connect() as conn:
        rows = conn.execute(
            "SELECT ticker, user_decision FROM journal_entries WHERE thread_id='decline_thread'"
        ).fetchall()
    assert [tuple(x) for x in rows] == [("TEST", "declined")]


def test_ui_hitl_approve_runs_dry_run_and_caps_live_mutation(tmp_path, monkeypatch):
    journal = ResearchJournal(ui_server.JOURNAL_DB)
    _seed_paused_run("approve_thread", journal)
    watchlist_calls: list[tuple] = []
    monkeypatch.setattr(
        tools,
        "add_to_trendlyne_watchlist",
        lambda ticker, watchlist_name=None, dry_run=False, stock_name=None: watchlist_calls.append(
            (ticker, watchlist_name, dry_run)
        )
        or f"SIMULATED_DRY_RUN:{ticker}",
    )
    monkeypatch.setattr(tools, "send_summary_alert", lambda *_a, **_kw: "Report stub")

    client = TestClient(ui_server.app, base_url="http://127.0.0.1:8765")
    r = client.post(
        "/api/runs/approve_thread/decision",
        json={"decision": "approve", "confirm": True},
    )
    assert r.status_code == 200
    assert r.json()["status"] == "approved"
    assert watchlist_calls and watchlist_calls[0][2] is True  # seeded state is dry_run=True

    with journal._connect() as conn:
        rows = conn.execute(
            "SELECT ticker, user_decision FROM journal_entries WHERE thread_id='approve_thread'"
        ).fetchall()
    assert [tuple(x) for x in rows] == [("TEST", "approved")]
