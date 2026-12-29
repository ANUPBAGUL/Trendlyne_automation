"""Offline tests for the Discovery Desk API + seeded filters and UI static guards."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

import ui_server
from tl_tools.core.evidence import EvidenceStore
from tl_tools.core.journal import ResearchJournal


def _client() -> TestClient:
    return TestClient(ui_server.app, base_url="http://127.0.0.1:8765")


def _seed_discovery() -> None:
    ResearchJournal(db_path=ui_server.JOURNAL_DB)  # ensure journal_entries schema exists in the shared DB
    store = EvidenceStore(ui_server.JOURNAL_DB)
    run = {
        "scan_id": "scan_ui_1",
        "scan_date": "2026-12-29",
        "knowledge_time": "2026-12-29T10:00:00",
        "screener": "quality_growth",
        "attempt": 1,
        "regime": "NEUTRAL",
        "universe_size": 2,
        "eligible_count": 1,
        "excluded_count": 1,
        "union_size": 1,
        "lens_counts": {"quality_compounder": 1, "pead_earnings_inflection": 0},
        "gate_counts": {"ADV_BELOW_FLOOR": 1},
        "context": {"note": "offline fixture"},
        "updated_at": "2026-12-29T10:00:00",
    }
    candidates = [
        {
            "ticker": "AAA",
            "stock_name": "Alpha Ltd",
            "sector": "IT",
            "industry": "Software",
            "exchange_flag": "NSE",
            "eligible": True,
            "gate_reasons": [],
            "lenses": ["quality_compounder"],
            "lens_membership": ["quality_compounder"],
            "axes": {
                "quality": {"score": 82.0, "coverage_pct": 80.0, "basis": "pool"},
                "valuation": {"score": 55.0, "coverage_pct": 40.0, "basis": "pool"},
            },
            "confidence": "MEDIUM",
            "coverage_pct": 60.0,
            "rank_score": 132.0,
            "red_flags": [],
            "missing": [],
            "evidence": {
                "ticker": "AAA",
                "features": {"durability": 88.0, "roe": 22.0},
                "sources": ["screener"],
                "catalysts": [],
            },
            "valid_time": "2026-12-29",
            "knowledge_time": "2026-12-29T10:00:00",
        },
        {
            "ticker": "BBB",
            "stock_name": "Beta Ltd",
            "sector": "IT",
            "industry": "Software",
            "exchange_flag": "NSE",
            "eligible": False,
            "gate_reasons": ["ADV_BELOW_FLOOR"],
            "lenses": [],
            "lens_membership": [],
            "axes": {},
            "confidence": "LOW",
            "coverage_pct": 0.0,
            "rank_score": None,
            "red_flags": [],
            "missing": ["avg_traded_value_20d"],
            "evidence": {"ticker": "BBB", "features": {}, "sources": ["screener"]},
            "valid_time": "2026-12-29",
            "knowledge_time": "2026-12-29T10:00:00",
        },
    ]
    store.replace_scan("scan_ui_1", run, candidates)


def test_discovery_empty_state_is_honest_and_read_only():
    client = _client()
    r = client.get("/api/discovery")
    assert r.status_code == 200
    j = r.json()
    assert j["errors"] == []
    assert j["latest_scan"] is None
    assert j["candidates"] == []
    assert j["scans"] == []
    assert j["lens_counts"] == {}
    assert "quality_compounder" in j["lenses"]
    assert j["summary"]["candidates"] == 0
    # Read-only endpoint must not create an empty database when none exists
    assert not ui_server.JOURNAL_DB.exists()


def test_discovery_seeded_filters_errors_and_limit():
    _seed_discovery()
    client = _client()
    r = client.get("/api/discovery")
    assert r.status_code == 200
    j = r.json()
    assert j["errors"] == []
    assert j["latest_scan"]["scan_id"] == "scan_ui_1"
    assert j["lens_counts"]["quality_compounder"] == 1
    assert j["gate_counts"]["ADV_BELOW_FLOOR"] == 1
    assert [c["ticker"] for c in j["candidates"]] == ["AAA", "BBB"]
    assert j["summary"]["scans"] == 1
    assert j["summary"]["candidates"] == 2

    r_lens = client.get("/api/discovery?lens=quality_compounder")
    assert r_lens.status_code == 200
    assert [c["ticker"] for c in r_lens.json()["candidates"]] == ["AAA"]

    r_empty_lens = client.get("/api/discovery?lens=pead_earnings_inflection")
    assert r_empty_lens.status_code == 200
    assert r_empty_lens.json()["candidates"] == []

    r_elig = client.get("/api/discovery?eligible_only=true")
    assert r_elig.status_code == 200
    assert [c["ticker"] for c in r_elig.json()["candidates"]] == ["AAA"]

    r_lim = client.get("/api/discovery?limit=1")
    assert r_lim.status_code == 200
    assert [c["ticker"] for c in r_lim.json()["candidates"]] == ["AAA"]

    r_missing = client.get("/api/discovery?scan_id=does_not_exist")
    assert r_missing.status_code == 200
    assert r_missing.json()["latest_scan"] is None
    assert r_missing.json()["candidates"] == []

    bad = client.get("/api/discovery?lens=not_a_lens")
    assert bad.status_code == 400
    assert "Unknown lens" in bad.json()["detail"]


def test_additive_evidence_keys_in_journal_stock_and_atlas():
    _seed_discovery()
    client = _client()
    j = client.get("/api/journal").json()
    assert j["errors"] == []
    assert j["discovery"]["latest_scan"]["scan_id"] == "scan_ui_1"
    assert j["discovery"]["lens_counts"]["quality_compounder"] == 1

    stock = client.get("/api/stocks/AAA")
    assert stock.status_code == 200
    sj = stock.json()
    assert sj["errors"] == []
    assert isinstance(sj.get("evidence_history"), list)
    assert sj["evidence_history"] and sj["evidence_history"][0]["ticker"] == "AAA"

    atlas = client.get("/api/atlas")
    assert atlas.status_code == 200
    aj = atlas.json()
    assert aj["errors"] == []
    assert aj["evidence_summary"]["candidates"] == 2
    assert aj["evidence_summary"]["scans"] == 1


def test_discovery_ui_static_guards():
    html = Path("ui/index.html").read_text(encoding="utf-8")
    js = Path("ui/app.js").read_text(encoding="utf-8")
    assert 'data-view="discovery"' in html
    assert 'id="view-discovery"' in html
    assert "v=20261230a" in html
    assert "renderDiscoveryView" in js
    assert "discoveryLens" in js
    assert "eligible_only=true" in js
    assert "Workflow Funnel" in js
    assert ".innerHTML" not in js
