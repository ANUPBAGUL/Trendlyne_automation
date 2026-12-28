"""Regression tests for P0/P1 bugs found during the honest code review."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from fastapi.testclient import TestClient
from langgraph.checkpoint.sqlite import SqliteSaver

import graph
import ui_server
from tl_tools import loader
from tl_tools.core import read_only_fetch
from tl_tools.core.cache import TTLCache
from tl_tools.core.journal import ResearchJournal


def test_pass2_preserves_pass1_candidates_snapshots_and_journal_ltp(tmp_path: Path, monkeypatch):
    """Pass 2 overwriting filtered_candidates/deep_snapshots must NOT wipe Pass 1 ltp_at_call."""
    monkeypatch.setattr(graph.config, "SCREENERS", {
        "quality_growth": "https://trendlyne.com/fundamentals/stock-screener/1/p1/",
        "backup_value": "https://trendlyne.com/fundamentals/stock-screener/2/p2/",
    })

    def fake_screener(_url, _filters, screener_key="scan"):
        if screener_key == "quality_growth":
            return [{"ticker": "ALPHA", "stock_name": "Alpha Ltd", "Sector": "IT", "LTP": 512.5, "Durability Score": 80, "Valuation Score": 60}]
        return [{"ticker": "BETA", "stock_name": "Beta Bank", "Sector": "Banking", "Durability Score": 75, "Valuation Score": 70}]

    def fake_snapshot(ticker: str):
        if ticker == "BETA":
            return {
                "ticker": "BETA",
                "url": "https://trendlyne.com/equity/2/BETA/beta-bank/",
                "upstox_tech": {"ltp": 987.25},
                "rs_vs_nifty_1m": 4.2,
                "ownership_trend": "FII increased stake",
            }
        return {
            "ticker": "ALPHA",
            "url": "https://trendlyne.com/equity/1/ALPHA/alpha-ltd/",
            "dvm_summary": "Durability: 80/100",
        }

    class FakeAnalyst:
        def __init__(self):
            self.calls = 0

        def invoke(self, _msgs):
            self.calls += 1
            tk = "ALPHA" if self.calls == 1 else "BETA"
            return graph.AnalystBatch(
                evaluations=[
                    graph.StockEvaluation(
                        ticker=tk,
                        conviction_score=6,
                        bull_points=["Clean screen [screener]"],
                        bear_risks=["Verify filing [snapshot]"],
                        recommended_action="ALERT_ONLY",
                        one_line_verdict="Watchlist review candidate",
                    )
                ]
            )

    class FakeCommander:
        def invoke(self, _msgs):
            return graph.CommanderDecision(
                selected_screener="quality_growth",
                rank_preset="quality",
                filter_overrides={},
                plan_summary="Offline test plan",
                reasoning="test",
            )

    conn = sqlite3.connect(str(tmp_path / "cp.db"), check_same_thread=False)
    try:
        app = graph.build_graph(
            checkpointer=SqliteSaver(conn),
            screener_fn=fake_screener,
            snapshot_fn=fake_snapshot,
            market_pulse_fn=lambda: None,
            commander_chain=FakeCommander(),
            analyst_chain=FakeAnalyst(),
        )
        cfg = {"configurable": {"thread_id": "pass_merge_test"}}
        app.invoke({"user_goal": "Test multi-pass merge", "attempt": 1, "active_filters": {}, "allow_retry": True}, config=cfg)
        vals = app.get_state(cfg).values

        assert {r["ticker"] for r in vals["all_candidates"]} == {"ALPHA", "BETA"}
        assert {s["ticker"] for s in vals["all_snapshots"]} == {"ALPHA", "BETA"}

        report = graph.format_markdown_report(vals)
        assert "**Candidates Filtered**: 2" in report
        assert "**Deep Snapshots**: 2" in report

        j_db = tmp_path / "journal.db"
        journal = ResearchJournal(j_db)
        inserted = graph.persist_journal_from_state("pass_merge_test", vals, "pending", journal_store=journal)
        assert inserted == 2

        with sqlite3.connect(str(j_db)) as jc:
            by_tk = {r[0]: (r[1], r[2]) for r in jc.execute("SELECT ticker, ltp_at_call, sector FROM journal_entries")}
        assert by_tk["ALPHA"] == (512.5, "IT")
        assert by_tk["BETA"] == (987.25, "Banking")
    finally:
        conn.close()


def test_critic_receives_top_level_rs_1m_and_ownership_trend(tmp_path: Path):
    captured_payloads = []

    class FakeAnalyst:
        def invoke(self, _msgs):
            return graph.AnalystBatch(
                evaluations=[
                    graph.StockEvaluation(
                        ticker="INFY",
                        conviction_score=8,
                        bull_points=["Durability 85 [screener]"],
                        bear_risks=["PE 22 [screener]"],
                        recommended_action="PRIORITY_WATCHLIST",
                        one_line_verdict="Strong quality setup",
                    )
                ]
            )

    class FakeCritic:
        def invoke(self, msgs):
            captured_payloads.append(msgs[1].content)
            return graph.CriticBatch(
                assessments=[
                    graph.CriticAssessment(
                        ticker="INFY",
                        biggest_risk="Slow IT spend",
                        entry_verdict="CONFIRM",
                    )
                ]
            )

    class FakeCommander2:
        def invoke(self, _msgs):
            return graph.CommanderDecision(
                selected_screener="quality_growth",
                rank_preset="quality",
                filter_overrides={},
                plan_summary="Offline critic test",
                reasoning="test",
            )

    conn = sqlite3.connect(str(tmp_path / "critic.db"), check_same_thread=False)
    try:
        app = graph.build_graph(
            checkpointer=SqliteSaver(conn),
            screener_fn=lambda *_a, **_kw: [
                {"ticker": "INFY", "stock_name": "Infosys", "Durability Score": 85, "Valuation Score": 60, "PE TTM": 22}
            ],
            snapshot_fn=lambda t: {
                "ticker": t,
                "url": f"https://trendlyne.com/equity/1/{t}/infosys/",
                "upstox_tech": {"ltp": 1500.0, "rsi_14": 58.0},
                "rs_vs_nifty_1m": 3.75,
                "ownership_trend": "Mutual funds increased stake QoQ",
            },
            market_pulse_fn=lambda: None,
            commander_chain=FakeCommander2(),
            analyst_chain=FakeAnalyst(),
            critic_chain=FakeCritic(),
        )
        cfg = {"configurable": {"thread_id": "critic_sig_test"}}
        app.invoke({"user_goal": "Check critic signals", "attempt": 1, "active_filters": {}}, config=cfg)

        assert captured_payloads
        raw = captured_payloads[0]
        assert '"rs_1m_pct": 3.75' in raw
        assert "Mutual funds increased stake QoQ" in raw
    finally:
        conn.close()


def test_ui_story_new_badge_stream_prune_and_origin_guard():
    class FakeCheckpoint:
        def __init__(self, cv):
            self.checkpoint = {"channel_values": cv, "ts": "2026-12-24T17:00:00"}

    class FakeState:
        values = {"selected_screener": "quality_growth"}
        next = ()

    story = ui_server._build_story_from_history(
        "t1",
        [
            FakeCheckpoint({
                "attempt": 1,
                "selected_screener": "quality_growth",
                "execution_logs": ["[screener] Attempt 1 ('quality_growth') -> 10 filtered candidates"],
                "filtered_candidates": [{"ticker": "INFY"}],
                "scan_diff_summary": {"counts": {"NEW": 7, "SCORE_UP": 1}},
            })
        ],
        FakeState(),
    )
    scr_events = [e for e in story["events"] if e["role"] == "screener"]
    assert scr_events
    assert "NEW=7" in scr_events[0]["badges"]

    # Prune evicts old finished streams only
    now = time.time()
    ui_server._ACTIVE_STREAMS["old_done"] = {"status": "finished", "finished_at": now - 3600}
    ui_server._ACTIVE_STREAMS["fresh_done"] = {"status": "finished", "finished_at": now - 60}
    ui_server._ACTIVE_STREAMS["still_running"] = {"status": "running", "started_at": now - 3600}
    try:
        ui_server._prune_active_streams(now=now)
        assert "old_done" not in ui_server._ACTIVE_STREAMS
        assert "fresh_done" in ui_server._ACTIVE_STREAMS
        assert "still_running" in ui_server._ACTIVE_STREAMS
    finally:
        ui_server._ACTIVE_STREAMS.pop("fresh_done", None)
        ui_server._ACTIVE_STREAMS.pop("still_running", None)

    # Cross-origin POST rejected; loopback & headerless POSTs allowed
    client = TestClient(ui_server.app, base_url="http://127.0.0.1:8765")
    r_bad = client.post(
        "/api/runs/fake/decision",
        json={"decision": "decline", "confirm": False},
        headers={"Origin": "https://evil.example.com"},
    )
    assert r_bad.status_code == 403
    r_ok = client.post(
        "/api/runs/fake/decision",
        json={"decision": "decline", "confirm": False},
        headers={"Origin": "http://127.0.0.1:8765"},
    )
    assert r_ok.status_code == 400  # passed Origin guard, rejected by confirm=False


def test_loader_skips_tier_b_live_connectors_by_default(tmp_path: Path):
    approved = tmp_path / "approved"
    d = approved / "live_conn"
    d.mkdir(parents=True)
    (d / "connector_spec.json").write_text(json.dumps({"url": "https://trendlyne.com/"}), encoding="utf-8")
    (d / "tool.py").write_text(
        "from tl_tools.core.read_only_fetch import run_connector_spec\n"
        "TRACK = 'all'\n"
        "def run(rows=None, top_n=5):\n"
        "    raise AssertionError('Tier B must NOT auto-run inside screener_node')\n",
        encoding="utf-8",
    )

    out = loader.run_matching_approved_plugins(
        [{"ticker": "INFY"}],
        preferred_names=["live_conn"],
        approved_dir=approved,
        cache=TTLCache(db_path=tmp_path / "c.db"),
    )
    assert out["used"] == [
        {
            "tool": "live_conn",
            "status": "skipped_tier_b",
            "risk_tier": "TIER_B_LIVE_CONNECTOR",
            "top_tickers": [],
        }
    ]


def test_fetch_public_json_blocks_redirects(tmp_path: Path):
    class RedirectResp:
        status_code = 302
        url = "https://evil.example.com/steal"

    res_302 = read_only_fetch.fetch_public_json(
        "https://api.bseindia.com/BseIndiaAPI/test",
        source="bse_redir",
        cache=TTLCache(db_path=tmp_path / "c1.db"),
        http_get=lambda *_a, **_kw: RedirectResp(),
    )
    assert res_302["status"] == "blocked_redirect"

    class CrossHost200:
        status_code = 200
        url = "https://evil.example.com/final"

        def json(self):
            return {"data": []}

    res_host = read_only_fetch.fetch_public_json(
        "https://api.bseindia.com/BseIndiaAPI/test",
        source="bse_redir2",
        cache=TTLCache(db_path=tmp_path / "c2.db"),
        http_get=lambda *_a, **_kw: CrossHost200(),
    )
    assert res_host["status"] == "blocked_redirect"


def test_open_radar_uses_latest_verdict_per_ticker(tmp_path: Path):
    """Older TRACK_WAIT_FOR_ENTRY must NOT reappear once a ticker's newer verdict is ALERT_ONLY."""
    j = ResearchJournal(tmp_path / "radar.db")
    j.log_entries("t1", [
        {"ticker": "AAA", "action": "TRACK_WAIT_FOR_ENTRY", "revisit_trigger": "Above 50DMA"},
        {"ticker": "BBB", "action": "TRACK_WAIT_FOR_ENTRY", "revisit_trigger": "RSI > 50"},
    ])
    j.log_entries("t2", [
        {"ticker": "AAA", "action": "ALERT_ONLY", "revisit_trigger": ""},
    ])
    radar = j.get_open_radar_triggers(limit=15)
    assert [r["ticker"] for r in radar] == ["BBB"]


def test_ui_api_exposes_honest_curiosity_journal_and_app_js_wiring():
    client = TestClient(ui_server.app, base_url="http://127.0.0.1:8765")

    cur = client.get("/api/curiosity").json()
    assert "unpromoted_staged_count" in cur
    assert "approved_plugin_count" in cur
    assert all("risk_tier" in s for s in cur["staged_tools"])
    assert cur["unpromoted_staged_count"] == sum(1 for s in cur["staged_tools"] if not s["already_approved"])

    j = client.get("/api/journal").json()
    assert "available_decisions" in j
    sl_radar = {x["ticker"] for x in client.get("/api/shortlist").json()["buckets"]["radar"]}
    j_radar = {x["ticker"] for x in j["open_radar"]}
    # Every open radar trigger must still be in shortlist's current radar bucket
    assert j_radar.issubset(sl_radar)

    app_js = client.get("/static/app.js").text
    assert ".innerHTML" not in app_js
    assert "available_decisions" in app_js
    assert "issue_count" in app_js
    assert "custom_triggers_fired" in app_js
    assert "last_check_at" in app_js
    assert "d.csv_row" in app_js
    assert 'cVerdict === "CONFIRM" ? "green"' in app_js
    assert 'vText.includes("HIGH_DRAWDOWN")' in app_js
    assert "gate_reasons" in app_js
    assert "AST OK (no pytest)" in app_js
