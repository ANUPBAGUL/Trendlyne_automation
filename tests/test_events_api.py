"""Offline tests for read-only /api/events and thesis linked-event detail (Phase 5)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

import ui_server
from tl_tools.core.events import EventStore, normalize_event
from tl_tools.core.thesis import ThesisStore


def _client() -> TestClient:
    return TestClient(ui_server.app, base_url="http://127.0.0.1:8765")


def _thesis_payload(ticker: str = "ABC", **over) -> dict:
    p = {
        "ticker": ticker,
        "stock_name": f"{ticker} Ltd",
        "sector": "IT",
        "horizon": "long_term",
        "key_thesis": "Clean compounder with verified earnings growth.",
        "entry_ltp": 100.0,
        "knowledge_time": "2026-12-25T10:00:00",
        "scenarios": [
            {"name": "bear", "probability": 25, "target": 85.0},
            {"name": "base", "probability": 50, "target": 120.0},
            {"name": "bull", "probability": 25, "target": 135.0},
        ],
    }
    p.update(over)
    return p


def test_get_events_missing_db_or_table_returns_empty_without_creating_db(tmp_path: Path, monkeypatch):
    missing = tmp_path / "nope.db"
    monkeypatch.setattr(ui_server, "JOURNAL_DB", missing)
    res = _client().get("/api/events")
    assert res.status_code == 200
    body = res.json()
    assert body["events"] == [] and body["count"] == 0 and body["errors"] == []
    assert not missing.exists()

    db = tmp_path / "notable.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE other (id INTEGER)")
        conn.commit()
    monkeypatch.setattr(ui_server, "JOURNAL_DB", db)
    res2 = _client().get("/api/events?ticker=ABC")
    assert res2.status_code == 200
    assert res2.json()["events"] == [] and res2.json()["errors"] == []
    with sqlite3.connect(db) as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert tables == {"other"}


def test_get_events_reads_filtered_rows_and_validates_params(tmp_path: Path, monkeypatch):
    db = tmp_path / "journal.db"
    store = EventStore(db)
    parser_ev = normalize_event(
        ticker="ABC", source="nse_filing", title="Order win worth Rs 500 crore",
        event_type="order_win", event_date="2026-12-20", knowledge_time="2026-12-20T10:00:00",
        verified=True,
    )
    store.upsert_event(parser_ev)
    llm_ev = normalize_event(
        ticker="ABC", source="nse_filing", title="Narrative capacity comment",
        event_type="capex", event_date="2026-12-21", knowledge_time="2026-12-21T10:00:00",
        verified=False, extraction_method="llm_residual",
    )
    llm_ev["source_reliability"] = 0.55
    llm_ev["facts"] = [{"text": "Capacity added", "quote": "capacity expansion across regions", "value": None}]
    llm_ev["kpi_hints"] = [{"key": "capex", "value": None, "quote": "capacity expansion across regions"}]
    llm_ev["llm_meta"] = {"schema": "event_extraction_v1", "issues": []}
    store.upsert_event(llm_ev)
    store.upsert_event(normalize_event(
        ticker="XYZ", source="concall", title="Margin discussion", event_type="results",
        event_date="2026-12-22", knowledge_time="2026-12-22T10:00:00", verified=True,
    ))
    monkeypatch.setattr(ui_server, "JOURNAL_DB", db)
    client = _client()

    all_res = client.get("/api/events")
    assert all_res.status_code == 200
    body = all_res.json()
    assert body["count"] == 3 and body["errors"] == []
    by_title = {e["title"]: e for e in body["events"]}
    assert by_title["Narrative capacity comment"]["context_only"] is True
    assert by_title["Narrative capacity comment"]["facts"][0]["text"] == "Capacity added"
    assert by_title["Narrative capacity comment"]["kpi_hints"][0]["key"] == "capex"
    assert by_title["Narrative capacity comment"]["llm_meta"]["schema"] == "event_extraction_v1"
    assert by_title["Order win worth Rs 500 crore"]["context_only"] is False

    tick = client.get("/api/events?ticker=abc&since=2026-12-21").json()
    assert tick["count"] == 1 and tick["events"][0]["title"] == "Narrative capacity comment"
    src = client.get("/api/events?source=concall").json()
    assert src["count"] == 1 and src["events"][0]["ticker"] == "XYZ"
    ver = client.get("/api/events?verified_only=true").json()
    assert ver["count"] == 2 and all(e["verified"] for e in ver["events"])
    lim = client.get("/api/events?limit=1").json()
    assert lim["count"] == 1

    assert client.get("/api/events?ticker=bad ticker").status_code == 400
    assert client.get("/api/events?since=2026-99-99").status_code == 400
    assert client.get("/api/events?since=29-12-2026").status_code == 400
    assert client.get("/api/events?source=made_up_source").status_code == 400
    assert client.get("/api/events?limit=0").status_code == 422


def test_get_events_corrupt_db_reports_error_without_writing(tmp_path: Path, monkeypatch):
    db = tmp_path / "corrupt.db"
    db.write_bytes(b"not a sqlite database at all")
    before = db.read_bytes()
    monkeypatch.setattr(ui_server, "JOURNAL_DB", db)
    res = _client().get("/api/events")
    assert res.status_code == 200
    body = res.json()
    assert body["events"] == []
    assert any("EVENT_STORE_ERROR" in e for e in body["errors"])
    assert db.read_bytes() == before


def test_thesis_detail_includes_linked_old_events_and_context_flags(tmp_path: Path, monkeypatch):
    db = tmp_path / "journal.db"
    store = EventStore(db)
    tstore = ThesisStore(db)
    tid = tstore.create_thesis(_thesis_payload("ABC"))["thesis_id"]

    old = normalize_event(
        ticker="ABC", source="nse_filing", title="Old linked filing about capacity",
        event_type="capex", event_date="2026-12-10", knowledge_time="2026-12-10T10:00:00", verified=True,
    )
    store.upsert_event(old)
    store.link_thesis(old["event_id"], tid, impact="positive", kpi_key="capex", materiality=0.4, linked_by="rule")

    llm = normalize_event(
        ticker="ABC", source="analyst_note", title="Unlinked narrative note",
        event_type="other", event_date="2026-12-28", knowledge_time="2026-12-28T10:00:00",
        verified=False, extraction_method="llm_residual",
    )
    llm["source_reliability"] = 0.24
    store.upsert_event(llm)
    very_old_unlinked = normalize_event(
        ticker="ABC", source="nse_filing", title="Old unlinked filing",
        event_type="results", event_date="2026-12-01", knowledge_time="2026-12-01T10:00:00", verified=True,
    )
    store.upsert_event(very_old_unlinked)
    macro_linked = normalize_event(
        ticker="XYZ", source="nse_filing", title="Peer regulatory approval linked to thesis",
        event_type="regulatory", event_date="2026-12-09", knowledge_time="2026-12-09T10:00:00", verified=True,
    )
    store.upsert_event(macro_linked)
    store.link_thesis(macro_linked["event_id"], tid, impact="positive", kpi_key="", materiality=0.3, linked_by="rule")

    monkeypatch.setattr(ui_server, "JOURNAL_DB", db)
    res = _client().get(f"/api/theses/{tid}")
    assert res.status_code == 200
    det = res.json()
    assert det["events_linked_count"] == 2
    titles = {e["title"]: e for e in det["events"]}
    assert "Old linked filing about capacity" in titles
    assert "Unlinked narrative note" in titles
    assert "Old unlinked filing" not in titles
    assert "Peer regulatory approval linked to thesis" in titles
    linked = titles["Old linked filing about capacity"]
    assert linked["linked"] is True and linked["link"]["thesis_id"] == tid
    assert linked["link"]["kpi_key"] == "capex" and linked["context_only"] is False
    peer = titles["Peer regulatory approval linked to thesis"]
    assert peer["linked"] is True and peer["ticker"] == "XYZ"
    unlinked = titles["Unlinked narrative note"]
    assert unlinked["linked"] is False and unlinked["link"] is None and unlinked["context_only"] is True
    assert {e["title"] for e in det["linked_events"]} == {
        "Old linked filing about capacity", "Peer regulatory approval linked to thesis"
    }


def test_read_only_gets_leave_sqlite_sidecar_files_unchanged(tmp_path: Path, monkeypatch):
    db = tmp_path / "journal.db"
    store = EventStore(db)
    tstore = ThesisStore(db)
    tid = tstore.create_thesis(_thesis_payload("ABC"))["thesis_id"]
    ev = normalize_event(
        ticker="ABC", source="nse_filing", title="Filing for sidecar check",
        event_type="results", event_date="2026-12-28", knowledge_time="2026-12-28T10:00:00", verified=True,
    )
    store.upsert_event(ev)
    for suffix in ("-wal", "-shm"):
        p = tmp_path / f"journal.db{suffix}"
        if p.exists():
            p.unlink()
    before_files = {p.name for p in tmp_path.iterdir()}
    before_bytes = db.read_bytes()
    monkeypatch.setattr(ui_server, "JOURNAL_DB", db)
    client = _client()
    assert client.get("/api/events").status_code == 200
    assert client.get(f"/api/theses/{tid}").status_code == 200
    assert {p.name for p in tmp_path.iterdir()} == before_files
    assert db.read_bytes() == before_bytes


def test_thesis_detail_missing_links_table_flags_error_read_only(tmp_path: Path, monkeypatch):
    db = tmp_path / "journal.db"
    store = EventStore(db)
    tstore = ThesisStore(db)
    tid = tstore.create_thesis(_thesis_payload("ABC"))["thesis_id"]
    ev = normalize_event(
        ticker="ABC", source="nse_filing", title="Filing without link table",
        event_type="results", event_date="2026-12-28", knowledge_time="2026-12-28T10:00:00", verified=True,
    )
    store.upsert_event(ev)
    with sqlite3.connect(db) as conn:
        conn.execute("DROP TABLE event_thesis_links")
        conn.commit()
    before = db.read_bytes()
    monkeypatch.setattr(ui_server, "JOURNAL_DB", db)
    res = _client().get(f"/api/theses/{tid}")
    assert res.status_code == 200
    det = res.json()
    assert any("LINKS_TABLE_MISSING" in e for e in det["errors"])
    assert det["events_linked_count"] == 0 and det["linked_events"] == []
    assert det["events"][0]["linked"] is False and det["events"][0]["link"] is None
    assert db.read_bytes() == before
