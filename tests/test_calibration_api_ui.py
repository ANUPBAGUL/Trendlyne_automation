"""Offline API/UI/scout tests for Phase 7 calibration surfaces."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

import config
import platform_scout
import thesis_review
import ui_server
from tl_tools.core import thesis_calibration as tc
from tl_tools.core.thesis import ThesisStore


def _client() -> TestClient:
    return TestClient(ui_server.app, base_url="http://127.0.0.1:8765")


def _setup_paths(tmp_path: Path, monkeypatch):
    db = tmp_path / "journal.db"
    cal = tmp_path / "calibration.json"
    proposals = tmp_path / "calibration_proposals.json"
    monkeypatch.setattr(ui_server, "JOURNAL_DB", db)
    monkeypatch.setattr(ui_server, "CALIBRATION_PATH", cal)
    monkeypatch.setattr(ui_server, "PROPOSALS_PATH", proposals)
    monkeypatch.setattr(thesis_review, "DEFAULT_CALIBRATION_PATH", cal)
    monkeypatch.setattr(tc, "DEFAULT_JOURNAL_DB", db)
    monkeypatch.setattr(tc, "DEFAULT_CALIBRATION_PATH", cal)
    monkeypatch.setattr(platform_scout, "PROPOSALS_PATH", proposals)
    return db, cal, proposals


def _thesis_payload(ticker="AAA"):
    return {
        "ticker": ticker, "stock_name": f"{ticker} Ltd", "sector": "IT", "horizon": "long_term",
        "run_date": "2026-11-01", "valid_time": "2026-11-01", "knowledge_time": "2026-11-01T10:00:00",
        "key_thesis": "Calibration test thesis.", "entry_ltp": 100.0,
        "verification_status": "VERIFIED",
        "scenarios": [
            {"name": "bear", "probability": 25.0, "target": 90.0},
            {"name": "base", "probability": 50.0, "target": 110.0},
            {"name": "bull", "probability": 25.0, "target": 130.0},
        ],
    }


def test_calibration_endpoints_defaults_confirm_guards_and_readonly(tmp_path: Path, monkeypatch):
    db, cal, proposals = _setup_paths(tmp_path, monkeypatch)
    client = _client()

    # Missing DB/calibration/proposals: honest PRIOR_ONLY/PAPER_ONLY/NO_DATA, no files created.
    rv = client.get("/api/validation")
    assert rv.status_code == 200
    v = rv.json()
    assert "pool_calibration" in v and v["pool_calibration"]["status"] in ("NO_DATA", "INSUFFICIENT_DATA", "OK")
    rc = client.get("/api/calibration")
    assert rc.status_code == 200
    c = rc.json()
    assert c["calibration"]["status"] == "PRIOR_ONLY"
    assert c["paper_gate"]["status"] == "PAPER_ONLY"
    assert c["calibration_present"] is False and c["errors"] == []
    rp = client.get("/api/calibration/proposals")
    assert rp.status_code == 200 and rp.json()["present"] is False and rp.json()["errors"] == []
    assert not cal.exists() and not proposals.exists()

    # Confirm guards + loopback host.
    assert client.post("/api/calibration/refresh", json={"confirm": False}).status_code == 400
    assert client.post("/api/calibration/refresh", json={"confirm": True}, headers={"host": "evil.example:8765"}).status_code == 403

    # Read-only old DB: no mutation/sidecar/tables created.
    old = tmp_path / "old.db"
    with sqlite3.connect(old) as conn:
        conn.execute("CREATE TABLE unrelated (id INTEGER)")
        conn.commit()
    monkeypatch.setattr(ui_server, "JOURNAL_DB", old)
    before_files = {p.name for p in tmp_path.iterdir()}
    before_bytes = old.read_bytes()
    assert client.get("/api/calibration").status_code == 200
    assert client.get("/api/calibration/proposals").status_code == 200
    assert client.get("/api/validation").status_code == 200
    assert client.get("/api/theses").status_code == 200
    assert {p.name for p in tmp_path.iterdir()} == before_files
    assert old.read_bytes() == before_bytes
    with sqlite3.connect(old) as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert tables == {"unrelated"}

    # Corrupt calibration/proposals surface errors with PRIOR_ONLY / present false.
    monkeypatch.setattr(ui_server, "JOURNAL_DB", db)
    cal.write_text("{bad json", encoding="utf-8")
    proposals.write_text("{bad", encoding="utf-8")
    corrupt = client.get("/api/calibration").json()
    assert corrupt["calibration"]["status"] == "PRIOR_ONLY" and corrupt["errors"]
    corr_p = client.get("/api/calibration/proposals").json()
    assert corr_p["present"] is False and corr_p["errors"]


def test_calibration_refresh_confirm_and_thesis_outcomes(tmp_path: Path, monkeypatch):
    db, cal, proposals = _setup_paths(tmp_path, monkeypatch)
    store = ThesisStore(db)
    tid = store.create_thesis(_thesis_payload("AAA"))["thesis_id"]
    store.upsert_outcome({
        "thesis_id": tid, "horizon_days": 30, "matured_at": "2026-12-01",
        "entry_px": 100.0, "exit_px": 110.0, "stock_ret_pct": 10.0,
        "benchmark_ret_pct": 2.0, "excess_ret_pct": 8.0,
        "realized_scenario": "base", "scenario_hit": 1, "kpi_hit_pct": 50.0,
        "invalidation_hit": 0, "max_adverse_excursion_pct": -2.0, "max_favorable_excursion_pct": 9.0,
        "data": {"first_touch": {"scenario": "base"}},
    })
    client = _client()
    det = client.get(f"/api/theses/{tid}")
    assert det.status_code == 200
    d = det.json()
    assert "outcomes" in d and d["outcomes"][0]["horizon_days"] == 30
    assert d["outcomes"][0]["data"]["first_touch"]["scenario"] == "base"

    calls = []

    def fake_run(**kwargs):
        calls.append(kwargs)
        return {
            "status": "ok", "token_status": "fake", "horizons": [30],
            "pool": {"observations": 0, "matured": 0, "written": 0},
            "theses": {"matured": 1, "written": 1},
            "calibration_status": "PRIOR_ONLY", "paper_gate": {"status": "PAPER_ONLY"},
            "calibration_path": str(cal), "report_path": "", "errors": [],
        }

    monkeypatch.setattr(thesis_review, "run_thesis_review", fake_run)
    res = client.post("/api/calibration/refresh", json={"confirm": True})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["status"] == "ok" and body["theses"]["written"] == 1
    assert calls and calls[0].get("save") is True
    assert not cal.exists()  # fake refresh didn't write, endpoint doesn't auto-create calibration
    # Config flags were not mutated by refresh.
    assert config.ENABLE_EV_SIZING is False and config.DECISION_POLICY == "legacy"
    assert config.ENABLE_CALIBRATED_PROBABILITIES is False
    # Refresh body extra fields rejected (strict model).
    assert client.post("/api/calibration/refresh", json={"confirm": True, "extra": 1}).status_code == 422


def test_calibration_payload_valid_and_scout_proposals_lifecycle(tmp_path: Path, monkeypatch):
    db, cal, proposals = _setup_paths(tmp_path, monkeypatch)
    payload = {
        "schema_version": 1, "status": "CALIBRATED", "generated_at": "2026-12-29T10:00:00",
        "horizon_days": 30, "n_matured_theses": 100, "n_pairs": 300,
        "scenario_calibration": {"status": "OK", "brier": 0.12, "brier_baseline": 0.2, "ece": 0.04},
        "ev_ic": {"status": "OK", "ev_rank_ic": 0.2},
        "net_expectancy_after_costs_pct": 1.5, "gross_expectancy_pct": 2.2,
        "errors": [], "warnings": [],
    }
    tc.save_calibration(payload, path=cal)
    client = _client()
    r = client.get("/api/calibration")
    assert r.status_code == 200
    j = r.json()
    assert j["calibration"]["status"] == "CALIBRATED" and j["calibration_present"] is True
    assert j["paper_gate"]["status"] in ("PAPER_ONLY", "PROMOTABLE")

    # Scout proposals merge preserves human decisions, idempotent, corrupt file not overwritten.
    first = platform_scout.write_calibration_proposals([
        {"kind": "axis_ic_note", "scope_key": "quality", "rationale": "IC weak", "metrics": {"ic": -0.1}},
        {"kind": "lens_retire_candidate", "scope_key": "momentum_leadership", "rationale": "low lift", "metrics": {"n": 40}},
    ], path=proposals)
    assert first["written"] >= 2 and proposals.is_file()
    stored = json.loads(proposals.read_text(encoding="utf-8"))
    assert len(stored["proposals"]) == 2
    assert all(p["requires_human"] is True and p["applied"] is False for p in stored["proposals"])
    # Mark one rejected (human decision) and one accepted, rerun with updates.
    for p in stored["proposals"]:
        p["status"] = "rejected" if p["scope_key"] == "quality" else "accepted"
        p["human_note"] = "reviewed"
    proposals.write_text(json.dumps(stored), encoding="utf-8")
    second = platform_scout.write_calibration_proposals([
        {"kind": "axis_ic_note", "scope_key": "quality", "rationale": "changed", "metrics": {"ic": -0.2}},
        {"kind": "lens_retire_candidate", "scope_key": "momentum_leadership", "rationale": "changed", "metrics": {"n": 50}},
        {"kind": "axis_ic_note", "scope_key": "valuation", "rationale": "new", "metrics": {"ic": 0.05}},
    ], path=proposals)
    assert second["preserved"] >= 2
    after = json.loads(proposals.read_text(encoding="utf-8"))
    by_key = {p["scope_key"]: p for p in after["proposals"]}
    assert by_key["quality"]["status"] == "rejected" and by_key["quality"]["human_note"] == "reviewed"
    assert by_key["momentum_leadership"]["status"] == "accepted"
    assert "valuation" in by_key
    # Any non-proposed human status is preserved, and caller-supplied IDs cannot collide.
    for p in after["proposals"]:
        if p["scope_key"] == "valuation":
            p["status"] = "deferred"
            p["rationale"] = "human kept"
    proposals.write_text(json.dumps(after), encoding="utf-8")
    third = platform_scout.write_calibration_proposals([{
        "proposal_id": "evil-id", "kind": "axis_ic_note", "scope_key": "valuation",
        "rationale": "auto overwrite attempt", "metrics": {"ic": 9.9},
    }], path=proposals)
    assert third["preserved"] >= 1
    final = {p["scope_key"]: p for p in json.loads(proposals.read_text(encoding="utf-8"))["proposals"]}
    assert final["valuation"]["status"] == "deferred" and final["valuation"]["rationale"] == "human kept"
    assert final["valuation"]["proposal_id"] != "evil-id"
    # Corrupt existing proposals file must not be overwritten.
    proposals.write_text("{bad", encoding="utf-8")
    err = platform_scout.write_calibration_proposals([{"kind": "axis_ic_note", "scope_key": "x"}], path=proposals)
    assert err["errors"] and proposals.read_text(encoding="utf-8") == "{bad"


def test_calibration_refresh_real_offline_preserves_outcomes_and_validates(tmp_path: Path, monkeypatch):
    from datetime import date, timedelta

    db, cal, proposals = _setup_paths(tmp_path, monkeypatch)
    store = ThesisStore(db)
    tid = store.create_thesis(_thesis_payload("AAA"))["thesis_id"]
    ok = {
        "thesis_id": tid, "horizon_days": 30, "matured_at": "2026-12-01",
        "entry_px": 100.0, "exit_px": 110.0, "stock_ret_pct": 10.0,
        "benchmark_ret_pct": 2.0, "excess_ret_pct": 8.0,
        "realized_scenario": "base", "scenario_hit": 1, "kpi_hit_pct": 50.0,
        "invalidation_hit": 0, "max_adverse_excursion_pct": -2.0,
        "max_favorable_excursion_pct": 9.0,
        "data": {"scenario_probs_pct": {"bear": 25.0, "base": 50.0, "bull": 25.0},
                 "first_touch": {"scenario": "base"}, "errors": []},
        "status": "OK",
    }
    assert store.upsert_outcome(ok)["inserted"] == 1
    client = _client()
    res = client.post("/api/calibration/refresh", json={"confirm": True, "as_of": "2026-12-05"})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["network_used"] is False and body["token_status"] == "offline"
    assert body["paper_gate"]["status"] == "PAPER_ONLY"
    assert body.get("warnings")
    assert cal.is_file()
    preserved = store.get_outcomes_for_thesis(tid)
    assert len(preserved) == 1 and preserved[0]["excess_ret_pct"] == 8.0
    assert config.ENABLE_EV_SIZING is False and config.DECISION_POLICY == "legacy"
    assert config.ENABLE_CALIBRATED_PROBABILITIES is False
    # Read-only GETs on a DB with real outcome/thesis tables create no files or byte changes.
    before_files = {p.name: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()}
    for path in ("/api/calibration", "/api/calibration/proposals", "/api/validation", f"/api/theses/{tid}"):
        assert client.get(path).status_code == 200
    after_files = {p.name: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()}
    assert after_files == before_files
    future = (date.today() + timedelta(days=1)).isoformat()
    assert client.post("/api/calibration/refresh", json={"confirm": True, "as_of": future}).status_code == 400
    assert client.post("/api/calibration/refresh", json={"confirm": True, "allow_network": "yes"}).status_code == 422


def test_calibration_ui_static_cache_and_labels():
    root = Path(__file__).resolve().parents[1]
    html = (root / "ui" / "index.html").read_text(encoding="utf-8")
    js = (root / "ui" / "app.js").read_text(encoding="utf-8")
    assert "v=20261231c" in html
    assert "Discovery Calibration" in js
    assert "Thesis Calibration" in js
    assert "pool_calibration" in js
    assert "/api/calibration" in js
    assert "/api/calibration/refresh" in js
    assert "confirm: true" in js
    assert ".innerHTML" not in js
