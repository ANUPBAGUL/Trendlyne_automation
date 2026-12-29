"""Offline API/UI tests for Phase 6 portfolio analytics, confirm gates & read-only contracts."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import bench_tracker
import config
import ui_server
from tl_tools.core import benchmark, portfolio


def _client() -> TestClient:
    return TestClient(ui_server.app, base_url="http://127.0.0.1:8765")


def _api_setup(tmp_path: Path, monkeypatch):
    db = tmp_path / "journal.db"
    pf = tmp_path / "portfolio.json"
    cache = tmp_path / "nifty500.json"
    cache.write_text(json.dumps({
        "fetched_at": "2026-12-29T08:00:00", "status": "ok",
        "candles": [{"date": "2026-12-29", "close": 24250.0}],
    }), encoding="utf-8")
    monkeypatch.setattr(ui_server, "JOURNAL_DB", db)
    monkeypatch.setattr(portfolio, "DEFAULT_PORTFOLIO_PATH", pf)
    monkeypatch.setattr(benchmark, "DEFAULT_BENCHMARK_CACHE", cache)
    return db, pf, cache


def _seed_modern(db: Path, pf: Path):
    bt = bench_tracker.BenchTracker(db)
    bt.record_fill("TCS", "BUY", 10.0, 100.0, fees_inr=0.0, book="paper", trade_date="2026-11-01")
    bt.record_fill("INFY", "BUY", 20.0, 50.0, fees_inr=0.0, book="paper", trade_date="2026-11-01")
    bt.record_fill("INFY", "SELL", 10.0, 60.0, fees_inr=0.0, book="paper", trade_date="2026-11-02")
    bt.record_fill("REALX", "BUY", 5.0, 10.0, fees_inr=0.0, book="real", trade_date="2026-11-01")
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE tracked_positions SET last_ltp=110.0, last_eod_date='2026-12-29', benchmark_entry_px=24000.0, thesis_id='TH-1', thesis_status='WATCH' WHERE ticker='TCS'"
        )
        conn.execute(
            "UPDATE tracked_positions SET last_ltp=55.0, last_eod_date='2026-12-29', benchmark_entry_px=24000.0, thesis_id='TH-1', thesis_status='WATCH' WHERE ticker='INFY'"
        )
        conn.execute(
            "UPDATE tracked_positions SET last_ltp=12.0, last_eod_date='2026-12-29', benchmark_entry_px=24000.0 WHERE ticker='REALX'"
        )
        conn.commit()
    portfolio.save_portfolio({
        "total_capital_inr": 1_000_000,
        "risk_per_trade_pct": 0.75,
        "max_single_weight_pct": 10.0,
        "max_sector_weight_pct": 25.0,
        "max_positions": 15,
        "min_cash_pct": 10.0,
        "max_correlation_cluster_pct": 40.0,
        "max_portfolio_heat_pct": 6.0,
        "holdings": [
            {"ticker": "TCS", "sector": "IT", "weight_pct": 4.0, "qty": 10, "avg_price": 100.0,
             "stop_price": 90.0, "entry_date": "2026-11-10", "thesis_id": "TH-1", "correlation_group": "IT_SERVICES"},
            {"ticker": "INFY", "sector": "IT", "weight_pct": 4.0, "qty": 20, "avg_price": 50.0,
             "stop_price": 45.0, "entry_date": "2026-11-12", "thesis_id": "TH-1"},
        ],
    }, path=pf)
    return bt


def test_get_bench_additive_portfolio_analytics_and_dossier(tmp_path: Path, monkeypatch):
    db, pf, _cache = _api_setup(tmp_path, monkeypatch)
    _seed_modern(db, pf)
    client = _client()
    res = client.get("/api/bench")
    assert res.status_code == 200
    body = res.json()
    # Existing keys remain.
    for key in ("positions", "counts", "thesis_counts", "total_active", "cap", "issue_count", "custom_triggers_fired", "last_check_at", "errors"):
        assert key in body
    assert body["total_active"] >= 3
    ana = body["portfolio_analytics"]
    assert ana["status"] == "OK"
    # INFY sold 10 of 20 -> open qty 10 @ 50; TCS open 10 @ 100.
    assert ana["paper_book"]["open_cost_basis_inr"] == 1500.0
    assert ana["paper_book"]["open_market_value_inr"] == 1650.0
    assert ana["paper_book"]["realized_pnl_inr"] == 100.0
    assert ana["paper_book"]["unrealized_pnl_inr"] == 150.0
    assert ana["paper_book"]["total_pnl_inr"] == 250.0
    assert ana["real_book_excluded"]["positions_count"] == 1
    assert ana["benchmark"]["price"] == 24250.0 and ana["benchmark"]["is_tri"] is False
    by_t = {p["ticker"]: p for p in body["positions"]}
    assert by_t["TCS"]["paper_cost_basis_inr"] == 1000.0
    assert by_t["TCS"]["paper_market_value_inr"] == 1100.0
    assert by_t["REALX"]["excluded_from_paper_book"] is True
    # Existing per-position fields were not overwritten by analytics fields.
    assert "alpha_since_entry_pct" in by_t["TCS"]
    assert "benchmark_ret_pct" in by_t["TCS"]

    ana_res = client.get("/api/portfolio/analytics")
    assert ana_res.status_code == 200
    assert ana_res.json()["paper_book"]["total_pnl_inr"] == 250.0
    assert client.get("/api/portfolio/analytics?as_of=bad-date").status_code == 400

    dossier = client.get("/api/stocks/TCS")
    assert dossier.status_code == 200
    d = dossier.json()
    assert "portfolio_context" in d
    assert "portfolio_analytics" in d
    assert d["portfolio_analytics"]["position"]["ticker"] == "TCS"
    assert d["portfolio_analytics"]["position"]["market_value_i"] == 1100.0


def test_readonly_gets_old_db_do_not_migrate_or_create_sidecars(tmp_path: Path, monkeypatch):
    db, pf, _cache = _api_setup(tmp_path, monkeypatch)
    with sqlite3.connect(db) as conn:
        conn.execute(
            """
            CREATE TABLE tracked_positions (
                ticker TEXT PRIMARY KEY, stock_name TEXT DEFAULT '', sector TEXT DEFAULT '',
                horizon TEXT DEFAULT 'long_term', is_cyclical INTEGER DEFAULT 0,
                quality_grade TEXT DEFAULT '', source_action TEXT DEFAULT '',
                bench_state TEXT DEFAULT 'WAIT_FOR_ENTRY', pending_state TEXT DEFAULT '',
                pending_streak INTEGER DEFAULT 0, cooldown_until TEXT DEFAULT '',
                first_called_date TEXT DEFAULT '', first_called_price REAL,
                last_fundamental_audit_date TEXT DEFAULT '', user_entry_date TEXT DEFAULT '',
                user_entry_price REAL, peak_since_entry REAL, last_eod_date TEXT DEFAULT '',
                last_ltp REAL, dma_50 REAL, dma_200 REAL, rsi_14 REAL, vol_ratio_20d REAL,
                rs_1m_pct REAL, avg_tv_cr REAL, data_status TEXT DEFAULT 'OK',
                flags_json TEXT DEFAULT '[]', thesis TEXT DEFAULT '', biggest_risk TEXT DEFAULT '',
                revisit_trigger TEXT DEFAULT '', trigger_rule_json TEXT DEFAULT '',
                user_note TEXT DEFAULT '', updated_at TEXT DEFAULT ''
            )
            """
        )
        conn.execute("INSERT INTO tracked_positions (ticker, bench_state, last_ltp, updated_at) VALUES ('OLD', 'HOLDING', 123.0, '2026-12-29')")
        conn.commit()
    pf.write_text(json.dumps({"total_capital_inr": 500000, "holdings": [{"ticker": "OLD", "sector": "IT", "weight_pct": 5.0}]}), encoding="utf-8")
    # Seed a non-WAL cache DB to ensure dossier cache reads use open_db_ro and never mutate it.
    cache_db = tmp_path / "cache.db"
    with sqlite3.connect(cache_db) as conn:
        conn.execute("CREATE TABLE cache_entries (key TEXT PRIMARY KEY, payload_json TEXT, created_at REAL)")
        conn.execute("INSERT INTO cache_entries (key, payload_json, created_at) VALUES ('stock_section:OLD:financials', '{\"summary\":\"ok\"}', 1.0)")
        conn.commit()
    monkeypatch.setattr(ui_server, "CACHE_DB", cache_db)
    for suffix in ("-wal", "-shm"):
        for base in ("journal.db", "cache.db"):
            p = tmp_path / f"{base}{suffix}"
            if p.exists():
                p.unlink()
    before_files = {p.name for p in tmp_path.iterdir()}
    before_bytes = db.read_bytes()
    before_cache_bytes = cache_db.read_bytes()
    client = _client()
    assert client.get("/api/bench").status_code == 200
    assert client.get("/api/portfolio/analytics").status_code == 200
    assert client.get("/api/stocks/OLD").status_code == 200
    assert client.get("/api/portfolio").status_code == 200
    assert client.get("/api/journal").status_code == 200
    assert client.get("/api/discovery").status_code == 200
    assert client.get("/api/atlas").status_code == 200
    assert {p.name for p in tmp_path.iterdir()} == before_files
    assert db.read_bytes() == before_bytes
    assert cache_db.read_bytes() == before_cache_bytes
    with sqlite3.connect(db) as conn:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(tracked_positions)")}
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "qty" not in cols and "position_fills" not in tables and "theses" not in tables


def test_post_portfolio_confirm_validation_and_cap_preservation(tmp_path: Path, monkeypatch):
    db, pf, _cache = _api_setup(tmp_path, monkeypatch)
    client = _client()
    # no confirm -> 400 and no file
    res = client.post("/api/portfolio", json={"total_capital_inr": 100000, "confirm": False})
    assert res.status_code == 400 and not pf.exists()

    payload = {
        "total_capital_inr": 100000,
        "cash_pct": 50.0,
        "risk_per_trade_pct": 0.75,
        "max_single_weight_pct": 10.0,
        "max_sector_weight_pct": 25.0,
        "max_positions": 15,
        "min_cash_pct": 10.0,
        # Deliberately omit max_correlation_cluster_pct / max_portfolio_heat_pct: must preserve existing file caps.
        "holdings": [{
            "ticker": "tcs", "sector": "IT", "weight_pct": 5.0, "qty": 10, "avg_price": 100.0,
            "entry_date": "2026-11-10", "stop_price": 90.0, "thesis_id": "TH-1", "correlation_group": "IT_SERVICES",
        }],
        "confirm": True,
    }
    # Seed an existing file with custom caps to verify omission preservation.
    portfolio.save_portfolio({
        "total_capital_inr": 50000, "max_correlation_cluster_pct": 42.0, "max_portfolio_heat_pct": 7.5,
        "holdings": [{"ticker": "OLD", "sector": "IT", "weight_pct": 1.0}],
    }, path=pf)
    ok = client.post("/api/portfolio", json=payload)
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["holdings_by_ticker"]["TCS"]["entry_date"] == "2026-11-10"
    assert body["holdings_by_ticker"]["TCS"]["stop_price"] == 90.0
    assert body["holdings_by_ticker"]["TCS"]["thesis_id"] == "TH-1"
    assert body["holdings_by_ticker"]["TCS"]["correlation_group"] == "IT_SERVICES"
    assert body["max_correlation_cluster_pct"] == 42.0
    assert body["max_portfolio_heat_pct"] == 7.5
    raw = json.loads(pf.read_text(encoding="utf-8"))
    assert raw["schema_version"] == 2 and raw["max_correlation_cluster_pct"] == 42.0
    assert not pf.with_suffix(".json.tmp").exists()

    before = pf.read_bytes()
    assert client.post("/api/portfolio", json={**payload, "holdings": [
        {"ticker": "TCS", "sector": "IT", "weight_pct": 5.0}, {"ticker": "tcs", "sector": "IT", "weight_pct": 5.0}
    ]}).status_code == 400
    assert pf.read_bytes() == before
    assert client.post("/api/portfolio", json={**payload, "holdings": [{"ticker": "TCS", "sector": "IT", "stop_price": 0}]}).status_code == 422
    assert client.post("/api/portfolio", json={**payload, "holdings": [{"ticker": "TCS", "sector": "IT", "entry_date": "2099-01-01"}]}).status_code == 422
    assert client.post("/api/portfolio", json={**payload, "holdings": [{"ticker": "TCS", "sector": "IT", "extra_key": 1}]}).status_code == 422
    assert pf.read_bytes() == before


def test_post_portfolio_holding_patch_guards_and_preservation(tmp_path: Path, monkeypatch):
    db, pf, _cache = _api_setup(tmp_path, monkeypatch)
    client = _client()
    # missing file -> 404 after confirm
    res = client.post("/api/portfolio/holdings/TCS", json={"thesis_id": "TH-1", "confirm": True})
    assert res.status_code == 404
    # corrupt file -> 409 and untouched
    pf.write_text("{bad json", encoding="utf-8")
    res = client.post("/api/portfolio/holdings/TCS", json={"thesis_id": "TH-1", "confirm": True})
    assert res.status_code == 409 and pf.read_text(encoding="utf-8") == "{bad json"
    # seed valid raw with unknown keys preserved
    raw = {
        "schema_version": 2, "unknown_top": {"a": 1},
        "holdings": [
            {"ticker": "TCS", "sector": "IT", "weight_pct": 5.0, "unknown_holding": "keep"},
            {"ticker": "INFY", "sector": "IT", "weight_pct": 3.0},
        ],
    }
    pf.write_text(json.dumps(raw), encoding="utf-8")
    before = pf.read_bytes()
    assert client.post("/api/portfolio/holdings/TCS", json={"thesis_id": "TH-1", "confirm": False}).status_code == 400
    # non-loopback host blocked
    bad_host = client.post("/api/portfolio/holdings/TCS", json={"thesis_id": "TH-1", "confirm": True}, headers={"host": "evil.example:8765"})
    assert bad_host.status_code == 403
    assert client.post("/api/portfolio/holdings/TCS", json={"confirm": True}).status_code == 400
    assert client.post("/api/portfolio/holdings/NOPE", json={"thesis_id": "TH-1", "confirm": True}).status_code == 404
    assert client.post("/api/portfolio/holdings/TCS", json={"unknown_field": 1, "confirm": True}).status_code == 422
    assert pf.read_bytes() == before

    ok = client.post("/api/portfolio/holdings/TCS", json={
        "entry_date": "2026-11-10", "stop_price": 90.0, "thesis_id": "TH-1",
        "correlation_group": "IT_SERVICES", "confirm": True,
    })
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["updated"] is True and body["holding"]["stop_price"] == 90.0
    assert body["holding"]["correlation_group"] == "IT_SERVICES"
    assert body["portfolio"]["holdings_by_ticker"]["INFY"]["weight_pct"] == 3.0
    stored = json.loads(pf.read_text(encoding="utf-8"))
    assert stored["unknown_top"] == {"a": 1}
    assert stored["holdings"][0]["unknown_holding"] == "keep"
    assert stored["holdings"][1]["ticker"] == "INFY"

    cleared = client.post("/api/portfolio/holdings/TCS", json={
        "entry_date": None, "stop_price": None, "thesis_id": "", "correlation_group": None, "confirm": True,
    })
    assert cleared.status_code == 200
    h = cleared.json()["holding"]
    assert h["entry_date"] is None and h["stop_price"] is None and h["thesis_id"] == "" and h["correlation_group"] == "IT"

    # thesis validation: unknown / mismatch rejected; table absent accepted with warning
    from tl_tools.core.thesis import ThesisStore
    ts = ThesisStore(db)
    tid_abc = ts.create_thesis({
        "ticker": "ABC", "horizon": "long_term", "key_thesis": "Valid thesis for patch check.",
        "scenarios": [{"name": "bear", "probability": 25, "target": 90}, {"name": "base", "probability": 50, "target": 110}, {"name": "bull", "probability": 25, "target": 130}],
    })["thesis_id"]
    assert client.post("/api/portfolio/holdings/TCS", json={"thesis_id": "TH-NOPE", "confirm": True}).status_code == 400
    assert client.post("/api/portfolio/holdings/TCS", json={"thesis_id": tid_abc, "confirm": True}).status_code == 400
    ok2 = client.post("/api/portfolio/holdings/TCS", json={"thesis_id": tid_abc, "confirm": True}, headers={"host": "127.0.0.1:8765"})
    # mismatch still 400 regardless host; validate absent table path separately
    assert ok2.status_code == 400
    # Unknown field in raw patch remains rejected even if extra.
    assert client.post("/api/portfolio/holdings/TCS", json={"entry_date": "not-date", "confirm": True}).status_code == 400


def test_save_corrupt_unknown_keys_risk_recompute_and_extra_forbid(tmp_path: Path, monkeypatch):
    db, pf, _cache = _api_setup(tmp_path, monkeypatch)
    client = _client()
    pf.write_text("{bad json", encoding="utf-8")
    before = pf.read_bytes()
    assert client.post("/api/portfolio", json={"confirm": True, "total_capital_inr": 100000}).status_code == 409
    assert pf.read_bytes() == before
    assert list(tmp_path.glob("portfolio.json.corrupt-*")) == []
    ok = client.post("/api/portfolio", json={"confirm": True, "replace_corrupt": True, "total_capital_inr": 100000})
    assert ok.status_code == 200
    assert list(tmp_path.glob("portfolio.json.corrupt-*"))
    # Unknown top-level key in the POST body is rejected (extra=forbid).
    assert client.post("/api/portfolio", json={"confirm": True, "custom": 1}).status_code == 422

    raw_existing = {
        "schema_version": 2, "custom_top": "keep-me", "max_correlation_cluster_pct": 41.0,
        "holdings": [{"ticker": "TCS", "sector": "IT", "weight_pct": 5.0, "avg_price": 100.0,
                      "stop_price": 90.0, "risk_pct": 10.0, "custom_holding": 7}],
    }
    pf.write_text(json.dumps(raw_existing), encoding="utf-8")
    r = client.post("/api/portfolio", json={
        "confirm": True, "total_capital_inr": 100000,
        "holdings": [{"ticker": "TCS", "sector": "IT", "weight_pct": 5.0, "avg_price": 100.0, "stop_price": 95.0}],
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["holdings_by_ticker"]["TCS"]["risk_pct"] == pytest.approx(5.0)
    assert body["open_heat_pct"] == pytest.approx(0.25)
    assert body["max_correlation_cluster_pct"] == 41.0
    raw = json.loads(pf.read_text(encoding="utf-8"))
    assert raw["custom_top"] == "keep-me"
    assert raw["holdings"][0]["custom_holding"] == 7


def test_analytics_handles_tz_benchmark_and_corrupt_db_thesis_guard(tmp_path: Path, monkeypatch):
    db, pf, cache = _api_setup(tmp_path, monkeypatch)
    cache.write_text(json.dumps({
        "fetched_at": "2026-12-29T08:00:00+05:30", "status": "ok",
        "candles": [{"date": "2026-12-29", "close": 24250.0}],
    }), encoding="utf-8")
    _seed_modern(db, pf)
    client = _client()
    assert client.get("/api/portfolio/analytics").status_code == 200
    assert client.get("/api/bench").status_code == 200
    # Corrupt journal DB must fail closed for thesis_id verification instead of accepting unverified IDs.
    db.write_bytes(b"not a sqlite db")
    r = client.post("/api/portfolio/holdings/TCS", json={"thesis_id": "TH-ANY", "confirm": True})
    assert r.status_code in (409, 503)


def test_portfolio_holding_patch_without_theses_table_warns(tmp_path: Path, monkeypatch):
    db, pf, _cache = _api_setup(tmp_path, monkeypatch)
    pf.write_text(json.dumps({"holdings": [{"ticker": "TCS", "sector": "IT", "weight_pct": 5.0}]}), encoding="utf-8")
    client = _client()
    res = client.post("/api/portfolio/holdings/TCS", json={"thesis_id": "TH-X", "confirm": True})
    assert res.status_code == 200
    body = res.json()
    assert "thesis_not_verified" in body["warnings"]
    assert body["holding"]["thesis_id"] == "TH-X"


def test_portfolio_ui_cache_and_controls_static():
    root = Path(__file__).resolve().parents[1]
    html = (root / "ui" / "index.html").read_text(encoding="utf-8")
    js = (root / "ui" / "app.js").read_text(encoding="utf-8")
    assert "v=20261231b" in html
    assert "fmtInr" in js and "fmtPctSigned" in js
    assert "Paper Portfolio" in js
    assert "portfolio_analytics" in js
    assert ".innerHTML" not in js
    assert "trim_pct" in js and "confirm: true" in js
    assert "/api/portfolio/analytics" in js or "portfolio_analytics" in js
    assert "max_portfolio_heat_pct" in js and "max_correlation_cluster_pct" in js
