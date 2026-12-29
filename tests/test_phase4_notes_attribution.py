"""Unit tests for Phase 4 HITL Stock Notes mirror and Feature Attribution Scorecard."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from tl_tools.approved.stock_notes import derive_diary_url, format_stock_note, push_stock_note
from tl_tools.core.attribution import compute_attribution_scorecard
import ui_server


def test_stock_notes_url_format_and_dry_run_never_mutates():
    tk, url = derive_diary_url("https://trendlyne.com/equity/1390/THOMASCOTT/thomas-scott-india-ltd/")
    assert tk == "THOMASCOTT"
    assert url == "https://trendlyne.com/member/diary/modal/1390/THOMASCOTT/thomas-scott-india-ltd/"

    note = format_stock_note(
        "scan_20261228_152125",
        "TITAN",
        {
            "recommended_action": "ALERT_ONLY",
            "conviction_score": 8,
            "one_line_verdict": "Durable leader; wait for pullback.",
            "entry_zone": "Near 4600-4700",
            "invalidation_price": 4500.0,
            "revisit_trigger": "RSI drops below 45",
            "biggest_risk": "Valuation expensive vs market",
            "size_tier": "NONE",
        },
        valid_time="2026-12-28",
    )
    assert note["marker"] == "[AI-DESK:scan_20261228_152125]"
    assert note["marker"] in note["title"]
    assert "Stop: Rs 4500.0" in note["body"]
    assert "Risk/Tripwire:" in note["body"]

    # Default confirm=False MUST return dry_run_preview without touching Chrome/Playwright
    res = push_stock_note(
        "https://trendlyne.com/equity/1390/THOMASCOTT/thomas-scott-india-ltd/",
        "scan_20261228_152125",
        {"recommended_action": "ALERT_ONLY", "conviction_score": 7, "one_line_verdict": "Test thesis"},
        confirm=False,
    )
    assert res["status"] == "dry_run_preview"
    assert res["marker"] == "[AI-DESK:scan_20261228_152125]"


def test_attribution_honest_immature_vs_matured_edge(tmp_path: Path):
    jdb = tmp_path / "journal.db"
    with sqlite3.connect(str(jdb)) as conn:
        conn.execute("CREATE TABLE journal_entries (action TEXT, regime TEXT)")
        conn.executemany("INSERT INTO journal_entries VALUES (?, ?)", [("ALERT_ONLY", "NEUTRAL"), ("SKIP", "NEUTRAL")])
        conn.execute(
            "CREATE TABLE scan_quality (id INTEGER PRIMARY KEY AUTOINCREMENT, thread_id TEXT, run_date TEXT, "
            "sub_regime TEXT, regime TEXT, playbook_preferred_screener TEXT, commander_selected_screener TEXT)"
        )
        conn.executemany(
            "INSERT INTO scan_quality (thread_id, run_date, sub_regime, regime, playbook_preferred_screener, commander_selected_screener) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [
                ("s1", "2026-12-28", "SIDEWAYS_CHOP", "NEUTRAL", "self_pe_reset_compounders", "self_pe_reset_compounders"),
                ("s2", "2026-12-29", "BULL_PULLBACK", "RISK_ON", "quality_growth", "rel_momentum_leaders"),
            ],
        )
        conn.commit()

    slog = tmp_path / "shadow.jsonl"
    slog.write_text(
        json.dumps({"run_at": "2026-12-28T16:00:00", "evaluated_count": 3, "traps_flagged": 1, "archetypes_found": 2}) + "\n",
        encoding="utf-8",
    )

    rpath = tmp_path / "reviews.json"
    # Immature state: zero faked percentages
    imm = compute_attribution_scorecard(journal_db=jdb, reviews_path=rpath, shadow_log=slog, min_required_for_edge=30)
    assert imm["maturity"]["status"] == "INSUFFICIENT_MATURED_DATA"
    assert imm["edge_by_screener"] == []
    assert imm["ablation"]["agreed_count"] == 1
    assert imm["ablation"]["diverged_count"] == 1
    assert imm["shadow_summary"]["traps_flagged"] == 1

    # Matured state: real win-rate & mean excess calculation
    reviews = [
        {"screener": "self_pe_reset_compounders", "regime": "NEUTRAL", "archetype": "QUALITY_RESET_WITH_FLOOR", "excess_return_pct": 4.0},
        {"screener": "self_pe_reset_compounders", "regime": "NEUTRAL", "archetype": "QUALITY_RESET_WITH_FLOOR", "excess_return_pct": -1.0},
    ]
    rpath.write_text(json.dumps({"reviews": reviews}), encoding="utf-8")
    mat = compute_attribution_scorecard(journal_db=jdb, reviews_path=rpath, shadow_log=slog, min_required_for_edge=2)
    assert mat["maturity"]["status"] == "READY"
    assert mat["edge_by_screener"][0] == {
        "key": "self_pe_reset_compounders",
        "count": 2,
        "win_rate_pct": 50.0,
        "mean_excess_pct": 1.5,
    }


def test_attribution_additive_thesis_and_rule_summaries(tmp_path: Path):
    jdb = tmp_path / "journal.db"
    with sqlite3.connect(str(jdb)) as conn:
        conn.execute("CREATE TABLE thesis_outcomes (thesis_id TEXT, horizon_days INTEGER, matured_at TEXT, excess_ret_pct REAL, data_json TEXT)")
        conn.execute("CREATE TABLE theses (thesis_id TEXT, lens TEXT)")
        conn.executemany("INSERT INTO thesis_outcomes VALUES (?, ?, ?, ?, ?)", [
            ("TH-1", 30, "2026-12-01", 4.0, "{}"),
            ("TH-1", 90, "2027-02-01", 7.0, "{}"),
            ("TH-2", 30, "2026-12-01", None, '{"errors":["NO_PRICE"]}'),
        ])
        conn.executemany("INSERT INTO theses VALUES (?, ?)", [("TH-1", "quality_compounder"), ("TH-2", "quality_compounder")])
        conn.execute("CREATE TABLE position_events (event_type TEXT, rule_key TEXT)")
        conn.executemany("INSERT INTO position_events VALUES (?, ?)", [
            ("THESIS_ACTION_TRIM", "plan_tp1"), ("THESIS_EXIT", "hard_stop"),
        ])
        conn.commit()
    rpath = tmp_path / "reviews.json"
    res = compute_attribution_scorecard(
        journal_db=jdb, reviews_path=rpath, shadow_log=tmp_path / "shadow.jsonl",
        min_required_for_edge=2,
    )
    tm = res["thesis_maturity"]
    # Only valid 30d distinct theses count; NO_PRICE/90d duplicates do not inflate maturity.
    assert tm["matured_primary_theses"] == 1 and tm["primary_horizon_days"] == 30
    assert tm["status"] == "INSUFFICIENT_MATURED_DATA" and res["thesis_edge_by_lens"] == []
    assert res["rule_attribution"]["status"] == "OK"
    assert {r["rule_key"] for r in res["rule_attribution"]["by_rule"]} == {"plan_tp1", "hard_stop"}


def test_api_attribution_endpoint():
    client = TestClient(ui_server.app, base_url="http://127.0.0.1:8765")
    r = client.get("/api/attribution")
    assert r.status_code == 200
    d = r.json()
    assert d["errors"] == []
    assert "maturity" in d and "ablation" in d and "shadow_summary" in d
