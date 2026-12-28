"""Unit tests for Phase 2 bi-temporal PIT ledger and read-only sync_diff."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from tl_tools.core.pit import PITStore, get_pit_summary, record_run_snapshots
from tl_tools.core.sync_diff import (
    check_screener_schema_drift,
    compute_watchlist_diff,
    run_sync_diff,
)
import ui_server


def test_pit_store_dedupe_and_strict_point_in_time_as_of(tmp_path: Path):
    db = tmp_path / "pit.db"
    store = PITStore(db)

    p1 = {"durability": 60, "valuation": 50, "momentum": 45}
    p2 = {"durability": 72, "valuation": 58, "momentum": 62}
    assert store.record_snapshot("INFY", "dvm", p1, valid_time="2026-11-01", knowledge_time="2026-11-01T16:00:00") is True
    # Exact duplicate ignored
    assert store.record_snapshot("INFY", "dvm", p1, valid_time="2026-11-01", knowledge_time="2026-11-02T09:00:00") is False
    # Later observation stored immutably
    assert store.record_snapshot("INFY", "dvm", p2, valid_time="2026-12-05", knowledge_time="2026-12-05T16:00:00") is True

    # Strict PIT query: as_of before Dec 5 MUST NOT leak future snapshot
    hist_old = store.get_history("INFY", "dvm", as_of="2026-11-15T00:00:00")
    assert len(hist_old) == 1
    assert hist_old[0]["payload"]["durability"] == 60

    delta = store.compute_metric_delta("INFY", "dvm", "durability", lookback_days=30)
    assert delta is not None
    assert delta["delta"] == 12.0
    assert delta["lookback_met"] is True
    assert delta["days_apart"] == 34

    summary = get_pit_summary(db)
    assert summary["total_rows"] == 2
    assert summary["unique_tickers"] == 1
    assert summary["by_feature"]["dvm"] == 2


def test_record_run_snapshots_extracts_market_screener_and_sections(tmp_path: Path):
    db = tmp_path / "pit.db"
    res = record_run_snapshots(
        deep_snapshots=[
            {
                "ticker": "TCS",
                "sector": "IT",
                "dvm_scores": "D=80, V=42, M=55",
                "url": "https://trendlyne.com/equity/1/TCS/tcs/",
                "upstox_tech": {"as_of": "2026-12-24", "ltp": 4100.0, "rsi_14": 54.0},
                "delivery": {"as_of": "2026-12-24", "delivery_pct": 58.2},
            }
        ],
        filtered_candidates=[
            {"ticker": "TCS", "Trendlyne Durability Score": 80, "ROE Annual %": 48.5, "Other": "ignore"}
        ],
        market_regime={"stance": "NEUTRAL", "sub_regime": "SIDEWAYS_CHOP", "score": 0.5, "as_of": "2026-12-24"},
        db_path=db,
        knowledge_time="2026-12-28T16:00:00",
    )
    assert res["inserted"] == 5
    res2 = record_run_snapshots(
        deep_snapshots=[
            {
                "ticker": "TCS",
                "sector": "IT",
                "dvm_scores": "D=80, V=42, M=55",
                "url": "https://trendlyne.com/equity/1/TCS/tcs/",
                "upstox_tech": {"as_of": "2026-12-24", "ltp": 4100.0, "rsi_14": 54.0},
                "delivery": {"as_of": "2026-12-24", "delivery_pct": 58.2},
            }
        ],
        filtered_candidates=[
            {"ticker": "TCS", "Trendlyne Durability Score": 80, "ROE Annual %": 48.5, "Other": "ignore"}
        ],
        market_regime={"stance": "NEUTRAL", "sub_regime": "SIDEWAYS_CHOP", "score": 0.5, "as_of": "2026-12-24"},
        db_path=db,
        knowledge_time="2026-12-28T16:05:00",
    )
    assert res2["inserted"] == 0 and res2["deduped"] == 5


def test_sync_diff_screener_schema_drift_and_watchlist_diff(tmp_path: Path):
    sp_dir = tmp_path / "specs"
    ex_dir = tmp_path / "exports"
    sp_dir.mkdir()
    ex_dir.mkdir()

    (sp_dir / "alpha.json").write_text(
        json.dumps({"name": "alpha", "required_columns": ["Stock", "ROE Annual %", "PE TTM Price to Earnings", "Trendlyne Durability Score", "Market Capitalization"]}),
        encoding="utf-8",
    )
    (sp_dir / "beta.json").write_text(
        json.dumps({"name": "beta", "required_columns": ["Stock", "Missing Col"]}),
        encoding="utf-8",
    )
    (sp_dir / "gamma.json").write_text(
        json.dumps({"name": "gamma", "required_columns": ["Stock"]}),
        encoding="utf-8",
    )
    # Verified Trendlyne double-space + abbreviated CSV aliases should still count as synced
    (ex_dir / "alpha_20261228_120000.csv").write_text(
        "Stock Name,ROE  Ann %,PE TTM,Durability Score,Market Cap\nTCS,48,30,85,100000\n",
        encoding="utf-8",
    )
    (ex_dir / "beta_20261228_120000.csv").write_text("Stock,Other\nINFY,1\n", encoding="utf-8")
    (ex_dir / "orphan_20261228_120000.csv").write_text("Stock\nITC\n", encoding="utf-8")

    drift = check_screener_schema_drift(exports_dir=ex_dir, specs_dir=sp_dir)
    assert drift["synced_count"] == 1
    assert drift["drift_count"] == 1
    assert drift["no_export_count"] == 1
    beta_item = next(x for x in drift["items"] if x["name"] == "beta")
    assert beta_item["missing_columns"] == ["Missing Col"]
    assert drift["unspecified_exports"][0]["prefix"] == "orphan"

    wdiff = compute_watchlist_diff(["TCS", "INFY", "TITAN"], ["infy", "RELIANCE"])
    assert wdiff["status"] == "DRIFT"
    assert wdiff["matched"] == ["INFY"]
    assert wdiff["only_on_bench"] == ["TCS", "TITAN"]
    assert wdiff["only_on_trendlyne"] == ["RELIANCE"]

    jdb = tmp_path / "journal.db"
    with sqlite3.connect(str(jdb)) as conn:
        conn.execute("CREATE TABLE tracked_positions (ticker TEXT, bench_state TEXT)")
        conn.executemany("INSERT INTO tracked_positions VALUES (?, ?)", [("TCS", "WAIT_FOR_ENTRY"), ("OLD", "CLOSED")])
        conn.commit()
    full = run_sync_diff(include_live_watchlist=False, exports_dir=ex_dir, specs_dir=sp_dir, journal_db=jdb)
    assert full["bench_tickers"] == ["TCS"]
    assert full["watchlist_probe"] is None


def test_ui_atlas_and_sync_diff_endpoints():
    client = TestClient(ui_server.app, base_url="http://127.0.0.1:8765")
    r1 = client.get("/api/atlas")
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["summary"]["total_features"] >= 35
    assert d1["summary"]["ontology_parameters"] == 1373
    assert "screener_drift" in d1 and "pit_summary" in d1

    r2 = client.post("/api/sync/diff", json={"include_live_watchlist": False})
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["errors"] == []
    assert isinstance(d2["bench_tickers"], list)


def test_record_run_snapshots_captures_flat_graph_keys_and_spec_aliases(tmp_path: Path):
    db = tmp_path / "pit.db"
    res = record_run_snapshots(
        deep_snapshots=[
            {
                "ticker": "HDFCBANK",
                "sector": "Banking",
                "upstox_tech": {"as_of": "2026-12-24", "ltp": 1750.0},
                "delivery_summary": "Latest delivery 64.2% vs 1M avg 58.1%",
                "consensus_summary": "Strong Buy, upside +14.2%",
                "consensus_metrics": {"upside_pct": 14.2, "target_price": 1998.0},
                "insider_sast_summary": "Net promoter buy 2.1 Cr",
                "insider_signal": "BUY",
                "valuation_zone": "PE BUY ZONE",
                "top_pdf_excerpt": "Management reaffirmed stable NIM guidance.",
            }
        ],
        db_path=db,
        knowledge_time="2026-12-28T16:15:00",
    )
    # 1 upstox_tech + 1 snapshot_core + 5 flat sections = 7
    assert res["inserted"] == 7
    store = PITStore(db)
    assert store.get_history("HDFCBANK", "delivery")[0]["payload"]["summary"].startswith("Latest delivery")
    assert store.get_history("HDFCBANK", "consensus")[0]["payload"]["upside_pct"] == 14.2
    assert store.get_history("HDFCBANK", "insider_sast")[0]["payload"]["signal"] == "BUY"
    assert store.get_history("HDFCBANK", "buy_sell_zone")[0]["payload"]["zone"] == "PE BUY ZONE"
    assert "NIM guidance" in store.get_history("HDFCBANK", "qualitative_filings")[0]["payload"]["top_pdf_excerpt"]

    # Alias mapping: lt_compounders spec matches quality_growth CSV
    sp_dir = tmp_path / "specs"
    ex_dir = tmp_path / "exports"
    sp_dir.mkdir()
    ex_dir.mkdir()
    (sp_dir / "lt_compounders.json").write_text(json.dumps({"name": "lt_compounders", "required_columns": ["Stock"]}), encoding="utf-8")
    (ex_dir / "quality_growth_20261228_160000.csv").write_text("Stock\nTCS\n", encoding="utf-8")
    sd = check_screener_schema_drift(exports_dir=ex_dir, specs_dir=sp_dir)
    assert sd["synced_count"] == 1
    assert sd["unspecified_exports"] == []
