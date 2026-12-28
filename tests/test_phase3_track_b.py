"""Unit tests for Phase 3 Track B mirrors, PIT velocity, Divergence Engine & Shadow Runner."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from shadow_runner import run_shadow_comparison
from tl_tools.approved.discover_bank import build_discover_url, parse_discover_snippets
from tl_tools.approved.swot_checklist import (
    derive_swot_concall_urls,
    parse_checklist_from_text,
    parse_concall_items_from_links,
    parse_swot_counts_from_links,
)
from tl_tools.core.divergence import compute_pit_velocities, evaluate_divergence_archetypes
from tl_tools.core.pit import PITStore


def test_swot_checklist_url_derivation_and_real_dom_parsers():
    urls = derive_swot_concall_urls("https://trendlyne.com/equity/1390/THOMASCOTT/thomas-scott-india-ltd/")
    assert urls["ticker"] == "THOMASCOTT"
    assert urls["checklist"].endswith("/equity/investment/checklist/1390/THOMASCOTT/thomas-scott-india-ltd/trendlyne-checklist/")
    assert urls["swot_threats"].endswith("/equity/swot-buy-or-sell/1390/THOMASCOTT/thomas-scott-india-ltd/threats/")
    assert urls["concalls"].endswith("/conference-calls/1390/THOMASCOTT/thomas-scott-india-ltd/")

    chk = parse_checklist_from_text("Medium rank 11Positive 12Negative 47.8%Pass in checklist")
    assert chk == {
        "checklist_positive": 11,
        "checklist_negative": 12,
        "checklist_pass_pct": 47.8,
        "checklist_rank": "medium",
    }

    swot = parse_swot_counts_from_links([
        {"txt": "14S", "href": "https://trendlyne.com/equity/swot-buy-or-sell/1390/THOMASCOTT/thomas-scott-india-ltd/strengths/"},
        {"txt": "12W", "href": "https://trendlyne.com/equity/swot-buy-or-sell/1390/THOMASCOTT/thomas-scott-india-ltd/weakness/"},
        {"txt": "1O", "href": "https://trendlyne.com/equity/swot-buy-or-sell/1390/THOMASCOTT/thomas-scott-india-ltd/opportunity/"},
        {"txt": "0T", "href": "https://trendlyne.com/equity/swot-buy-or-sell/1390/THOMASCOTT/thomas-scott-india-ltd/threats/"},
    ])
    assert swot == {"strengths": 14, "weaknesses": 12, "opportunities": 1, "threats": 0}

    concalls = parse_concall_items_from_links([
        {"txt": "Q2 FY27 Earnings Call Transcript 12 Nov 2026", "href": "https://trendlyne.com/conference-calls/1390/x/"},
        {"txt": "Short", "href": "https://trendlyne.com/conference-calls/ignore/"},
    ])
    assert len(concalls) == 1
    assert concalls[0]["date"] == "12 Nov 2026"


def test_discover_bank_url_and_snippet_parser():
    u = build_discover_url("governance_risk", ticker="infy")
    assert "trendlyne.com/discover/?start_date=" in u
    assert "search_phrase=" in u
    assert "post_category=all" in u
    assert "INFY" in u
    assert "Chief" in u

    snips = parse_discover_snippets(
        "Markets Screeners\n"
        "Discover: Search Inside All Filings\n"
        "Trendlyne's powerful DISCOVER product lets you search inside scanned documents.\n"
        "Acme Industries wins Rs 450 crore order from Railways for phase 2 expansion.\n"
        "Privacy Policy applies to cookies and tracking.\n"
        "Beta Pharma receives USFDA approval for injectable facility in Hyderabad.\n"
    )
    assert len(snips) == 2
    assert "Rs 450 crore" in snips[0]


def test_pit_velocities_and_divergence_archetypes(tmp_path: Path):
    pit = PITStore(tmp_path / "pit.db")
    pit.record_snapshot("ACME", "screener_dvm", {"Durability Score": 60, "Valuation Score": 50, "Momentum Score": 40}, valid_time="2026-11-01", knowledge_time="2026-11-01T16:00:00")
    pit.record_snapshot("ACME", "screener_dvm", {"Durability Score": 75, "Valuation Score": 62, "Momentum Score": 68}, valid_time="2026-12-10", knowledge_time="2026-12-10T16:00:00")
    pit.record_snapshot("ACME", "swot_checklist", {"strengths": 10, "weaknesses": 3, "threats": 1}, valid_time="2026-11-01", knowledge_time="2026-11-01T16:00:00")
    pit.record_snapshot("ACME", "swot_checklist", {"strengths": 12, "weaknesses": 2, "threats": 0}, valid_time="2026-12-10", knowledge_time="2026-12-10T16:00:00")

    vel = compute_pit_velocities("ACME", pit_store=pit, lookback_days=30)
    assert vel["status"] == "ok"
    assert vel["deltas"]["durability_delta"]["delta"] == 15.0
    assert vel["deltas"]["swot_threats_delta"]["delta"] == -1.0

    # HIDDEN_ACCUMULATION + QUALITY_RESET_WITH_FLOOR + REGIME_LEADER_ROTATION
    bull_bundle = {
        "ticker": "ACME",
        "metrics": {"Durability Score": 75, "Valuation Score": 62, "Net Profit YoY Growth %": 22.0, "Operating Cash Flow YoY Growth %": 18.0},
        "snapshot": {
            "upstox_tech": {"ret_3m_pct": -14.0, "rs_vs_nifty_1m": 3.5},
            "delivery": {"delivery_pct": 62.0, "avg_1m_delivery_pct": 51.0},
            "insider_sast": {"net_value_cr": 4.2, "signal": "BUY"},
            "buy_sell_zone": {"zone": "PE BUY ZONE"},
            "consensus": {"upside_pct": 18.0},
        },
        "sector_rotation": {"ret_1m_pct": 4.0},
        "red_flags": [],
    }
    div = evaluate_divergence_archetypes(bull_bundle, velocities=vel, swot_checklist={"checklist_pass_pct": 70.0})
    codes = {a["code"] for a in div["archetypes"]}
    assert "HIDDEN_ACCUMULATION" in codes
    assert "PEAD_REVISION_IGNITION" in codes
    assert "QUALITY_RESET_WITH_FLOOR" in codes
    assert "REGIME_LEADER_ROTATION" in codes
    assert div["trap_flags"] == []

    # DISTRIBUTED_TRAP + CONCALL_TONE_BREAK override primary archetype
    trap_bundle = {
        "ticker": "TRAPCO",
        "metrics": {"Net Profit YoY Growth %": 28.0, "Operating Cash Flow YoY Growth %": -25.0},
        "snapshot": {
            "delivery": {"delivery_vs_1m_delta_pct": -8.5},
            "insider_sast": {"net_value_cr": -12.0, "signal": "SELL"},
            "monthly_mf": {"signal": "TRIM"},
            "recent_triggers": ["Management flagged margin pressure and guidance cut for FY27"],
        },
        "red_flags": [],
    }
    tdiv = evaluate_divergence_archetypes(trap_bundle)
    assert "DISTRIBUTED_TRAP" in tdiv["trap_flags"]
    assert "CONCALL_TONE_BREAK" in tdiv["trap_flags"]
    assert tdiv["primary_archetype"] == "DISTRIBUTED_TRAP"


def test_shadow_runner_is_side_effect_suppressed_and_logs_jsonl(tmp_path: Path):
    jdb = tmp_path / "journal.db"
    with sqlite3.connect(str(jdb)) as conn:
        conn.execute(
            "CREATE TABLE journal_entries (id INTEGER PRIMARY KEY AUTOINCREMENT, thread_id TEXT, ticker TEXT, "
            "sector TEXT, track TEXT, regime TEXT, ltp_at_call REAL, conviction_score INTEGER, action TEXT, thesis TEXT, biggest_risk TEXT)"
        )
        conn.execute(
            "INSERT INTO journal_entries (thread_id, ticker, sector, track, regime, ltp_at_call, conviction_score, action, thesis, biggest_risk) "
            "VALUES ('scan_1', 'ACME', 'IT', 'long_term', 'NEUTRAL', 1000.0, 6, 'ALERT_ONLY', 'Good', 'Low vol')"
        )
        conn.commit()
    slog = tmp_path / "shadow.jsonl"
    rec = run_shadow_comparison(
        mode="offline",
        max_tickers=2,
        journal_db=jdb,
        pit_db=tmp_path / "pit.db",
        shadow_log=slog,
    )
    assert rec["side_effects_suppressed"] is True
    assert rec["track_a_thread_id"] == "scan_1"
    assert rec["evaluated_count"] == 1
    assert slog.is_file()
    line = json.loads(slog.read_text(encoding="utf-8").strip())
    assert line["results"][0]["ticker"] == "ACME"
