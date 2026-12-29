"""Offline tests for Evidence Lake (journal.db evidence_runs/candidate_evidence)."""

from __future__ import annotations

from pathlib import Path

from tl_tools.core import evidence


def test_replace_scan_idempotent_and_summary(tmp_path: Path):
    db = tmp_path / "journal.db"
    store = evidence.EvidenceStore(db)
    run = {"scan_date": "2026-12-29", "knowledge_time": "2026-12-29T09:30:00", "screener": "quality_growth", "universe_size": 2}
    c1 = {
        "ticker": "INFY", "stock_name": "Infosys", "sector": "IT", "industry": "IT Services",
        "eligible": True, "gate_reasons": [], "lenses": ["quality_compounder"], "lens_membership": ["quality_compounder"],
        "axes": {"quality": 70.0}, "confidence": "MEDIUM", "coverage_pct": 60.0,
        "evidence": {"ticker": "INFY", "features": {"durability": 80}, "sources": ["screener"]},
        "valid_time": "2026-12-28", "knowledge_time": "2026-12-29T09:30:00",
    }
    c2 = {
        "ticker": "TCS", "stock_name": "TCS", "sector": "IT", "industry": "IT Services",
        "eligible": False, "gate_reasons": ["ADV_BELOW_FLOOR"], "lenses": [],
        "evidence": {"ticker": "TCS", "features": {"durability": 70}, "sources": ["screener"]},
        "valid_time": "2026-12-29", "knowledge_time": "2026-12-29T09:30:00",
    }
    res1 = store.replace_scan("scan_1", run, [c1, c2])
    assert res1["candidates_inserted"] == 2
    res2 = store.replace_scan("scan_1", run, [c1, c2])
    assert res2["candidates_inserted"] == 2
    assert store.get_summary()["candidates"] == 2
    assert store.get_summary()["scans"] == 1

    rows = store.list_candidates(scan_id="scan_1")
    assert {r["ticker"] for r in rows} == {"INFY", "TCS"}
    only_elig = store.list_candidates(scan_id="scan_1", eligible_only=True)
    assert [r["ticker"] for r in only_elig] == ["INFY"]
    lens_rows = store.list_candidates(scan_id="scan_1", lens="quality_compounder")
    assert [r["ticker"] for r in lens_rows] == ["INFY"]

    latest = store.latest_scan()
    assert latest["scan_id"] == "scan_1"
    assert store.get_scan("missing") is None


def test_normalize_candidate_evidence_maps_aliases_and_no_fabrication():
    row = {
        "ticker": "INFY", "NSE Code": "INFY", "Stock": "Infosys", "Sector": "IT", "Industry": "IT Services",
        "Durability Score": "80", "ROE Ann  %": "22.5", "PAT YoY Gr  FY%": "14.2",
        "PE TTM": 24.0, "Prom Pledge Qtr%": 0.0,
    }
    snap = {
        "upstox_tech": {"as_of": "2026-12-28", "ltp": 1500, "rs_vs_nifty_1m": 3.2, "pct_vs_dma50": 2.1, "atr_14_pct": 2.0, "avg_tv_cr_20d": 500.0},
        "delivery": {"delivery_chg_pp": 6.0, "latest_delivery_pct": 55.0, "rising": True},
        "shareholding": {"fii_qoq_change": 0.6, "mf_qoq_change": 0.2, "promoter_pledge_pct": 0.0},
        "consensus": {"upside_pct": 18.0, "target_price": 1800, "analyst_count": 30},
        "insider_sast": {"promoter_open_mkt_buys": 1, "promoter_disposals": 0},
        "filings_summary": "Order win worth Rs 500 Cr",
    }
    ev = evidence.normalize_candidate_evidence(row, snap)
    f = ev["features"]
    assert f["durability"] == 80.0
    assert f["roe"] == 22.5
    assert f["pat_fy_yoy"] == 14.2
    assert f["pe_ttm"] == 24.0
    assert f["rs_1m"] == 3.2
    assert f["delivery_chg_pp"] == 6.0
    assert f["fii_qoq"] == 0.6
    assert f["consensus_upside_pct"] == 18.0
    assert f["insider_buy_count"] == 1.0
    assert f["catalyst_count"] >= 1 and f["catalyst_feeds_fetched"] is True
    assert "roce" not in f  # missing stays missing, not invented
    assert "financials" in ev["missing"] and "snapshot" not in ev["missing"]
    assert "upstox" in ev["sources"] and "delivery" in ev["sources"]
    # empty row/snapshot -> no fake values
    ev_empty = evidence.normalize_candidate_evidence({"ticker": "X"})
    assert ev_empty["features"] == {}
    assert "snapshot" in ev_empty["missing"]


def test_valid_and_knowledge_time_pit_reads(tmp_path: Path):
    store = evidence.EvidenceStore(tmp_path / "journal.db")
    run = {"scan_date": "2026-12-28", "knowledge_time": "2026-12-28T16:00:00"}
    cand = {
        "ticker": "ABC", "evidence": {"ticker": "ABC", "features": {"durability": 70}},
        "valid_time": "2026-12-26", "knowledge_time": "2026-12-28T16:00:00",
    }
    store.replace_scan("s1", run, [cand])
    assert len(store.get_ticker_history("ABC", as_of="2026-12-27T00:00:00")) == 0
    assert len(store.get_ticker_history("ABC", as_of="2026-12-29T00:00:00")) == 1


def test_persist_evidence_from_state_pool_wide_and_bounded(tmp_path: Path):
    rows = [{"ticker": f"T{i:02d}", "NSE Code": f"T{i:02d}", "Sector": "IT", "Durability Score": 70, "ROE Ann  %": 18} for i in range(60)]
    snaps = [{"ticker": "T00", "upstox_tech": {"as_of": "2026-12-28", "ltp": 100, "rs_vs_nifty_1m": 2}, "delivery": {"delivery_chg_pp": 5, "latest_delivery_pct": 50}}]
    state = {
        "selected_screener": "quality_growth", "attempt": 1,
        "raw_candidates": rows[:10], "all_candidates": rows, "filtered_candidates": rows[:20],
        "all_snapshots": snaps, "deep_snapshots": snaps,
        "market_regime": {"stance": "NEUTRAL", "sub_regime": "SIDEWAYS_CHOP"},
        "market_pulse": {"sector_rotation": [{"sector": "IT", "ret_1m_pct": 2.0}]},
        "market_events": {},
    }
    res = evidence.persist_evidence_from_state(state, scan_id="scan_big", db_path=tmp_path / "journal.db", knowledge_time="2026-12-29T10:00:00")
    assert res["candidates_inserted"] == 60
    store = evidence.EvidenceStore(tmp_path / "journal.db")
    run = store.get_scan("scan_big")
    assert run["universe_size"] == 60
    assert run["context"]["regime"]["stance"] == "NEUTRAL"
    out = store.list_candidates(scan_id="scan_big", limit=100)
    assert len(out) == 60
    for r in out:
        assert len(r["evidence_json"]) <= evidence.MAX_EVIDENCE_CHARS
        assert len(r["evidence"]["catalysts"]) <= 6
        assert r["evidence"]["schema_version"] == evidence.SCHEMA_VERSION
