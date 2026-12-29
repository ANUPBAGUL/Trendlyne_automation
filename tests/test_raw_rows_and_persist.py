"""Tests for raw screener row preservation and graph evidence/event persistence."""

from __future__ import annotations

from pathlib import Path

import graph
import tools
from tl_tools.core.evidence import EvidenceStore
from tl_tools.core.events import EventStore
from tl_tools.core.journal import ResearchJournal


_CSV = """As on Date,Stock,NSE Code,ROE Ann  %,PE TTM,Durability Score,Valuation Score,Market Cap
,Infosys,INFY,22.5,24.0,80,50,620000
,HighPE, HPE ,18.0,95.0,72,25,50000
,LowPE, LPE ,16.0,12.0,65,70,3000
"""


def test_filter_screener_preserves_raw_rows_and_filtered_count(tmp_path: Path):
    p = tmp_path / "screener.csv"
    p.write_text(_CSV, encoding="utf-8")
    rows, meta = tools.filter_screener_csv_with_meta(
        p, filters={"max_pe": 60.0, "min_valuation_score": 40}, max_rows=10
    )
    assert [str(r["NSE Code"]).strip() for r in rows] == ["INFY", "LPE"]
    assert meta["raw_row_count"] == 3
    assert meta["filtered_count"] == 2
    assert len(meta["raw_rows"]) == 3
    assert {str(r["NSE Code"]).strip() for r in meta["raw_rows"]} == {"INFY", "HPE", "LPE"}
    # raw rows do not include fabricated ticker column required only for filtered rows
    assert float(meta["raw_rows"][0]["ROE Ann %"]) == 22.5


def test_persist_journal_from_state_writes_evidence_and_events_idempotently(tmp_path: Path):
    j = ResearchJournal(db_path=tmp_path / "journal.db")
    state = {
        "selected_screener": "quality_growth",
        "attempt": 1,
        "market_regime": {"stance": "NEUTRAL", "sub_regime": "SIDEWAYS_CHOP"},
        "all_candidates": [{"ticker": "INFY", "Stock": "Infosys", "Sector": "IT", "Durability Score": 80, "ROE Ann  %": 22.0}],
        "raw_candidates": [
            {"ticker": "INFY", "Stock": "Infosys", "Sector": "IT", "Durability Score": 80, "ROE Ann  %": 22.0},
            {"ticker": "HPE", "Stock": "HighPE", "Sector": "IT", "Durability Score": 72, "PE TTM": 95.0},
        ],
        "all_snapshots": [{
            "ticker": "INFY", "upstox_tech": {"as_of": "2026-12-28", "ltp": 1500, "rs_vs_nifty_1m": 3.0},
            "delivery": {"delivery_chg_pp": 6.0, "latest_delivery_pct": 55.0},
            "matched_events": [{"headline": "Order win worth Rs 500 Cr", "date": "2026-12-28", "polarity": "positive"}],
        }],
        "market_events": {"broker_actions": [{"symbol": "INFY", "action": "Upgrade to Buy"}]},
    }
    graph.persist_journal_from_state("thr_evidence_test", state, "pending_report_only", journal_store=j)
    ev_store = EvidenceStore(tmp_path / "journal.db")
    run = ev_store.get_scan("thr_evidence_test")
    assert run is not None
    assert run["universe_size"] == 2
    rows = ev_store.list_candidates(scan_id="thr_evidence_test", limit=10)
    assert {r["ticker"] for r in rows} == {"INFY", "HPE"}
    ev_store2 = EventStore(tmp_path / "journal.db")
    assert ev_store2.list_events(ticker="INFY")
    # idempotent repeat
    graph.persist_journal_from_state("thr_evidence_test", state, "pending_report_only", journal_store=j)
    assert len(ev_store.list_candidates(scan_id="thr_evidence_test", limit=10)) == 2
