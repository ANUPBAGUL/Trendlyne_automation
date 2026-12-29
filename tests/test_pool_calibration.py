"""Offline tests for Phase 7 fast-loop candidate outcomes, lens calibration & axis IC."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tl_tools.core import pool_calibration as pc
from tl_tools.core.evidence import EvidenceStore


def _obs(**over):
    base = {
        "scan_id": "S1", "scan_date": "2026-11-01", "knowledge_time": "2026-11-01T10:00:00",
        "ticker": "AAA", "stock_name": "AAA Ltd", "sector": "IT",
        "lenses": ["quality_compounder", "momentum_leadership"],
        "axes": {"quality": {"score": 80.0}, "valuation": {"score": 30.0}, "momentum": 70.0},
        "rank_score": 100.0, "coverage_pct": 80.0, "confidence": "HIGH", "eligible": True,
        "gate_reasons": [], "features": {"ltp": 100.0}, "content_hash": "hash-aaa",
        "regime": "NEUTRAL", "sub_regime": "SIDEWAYS_CHOP", "screener": "quality_growth", "attempt": 1,
    }
    base.update(over)
    return base


_CANDLES = [
    {"date": "2026-11-01", "open": 100, "high": 101, "low": 99, "close": 100},
    {"date": "2026-11-02", "open": 100, "high": 105, "low": 94, "close": 102},
    {"date": "2026-11-15", "open": 104, "high": 112, "low": 103, "close": 110},
    {"date": "2026-12-01", "open": 109, "high": 112, "low": 108, "close": 110},
]
_BENCH = [
    {"date": "2026-11-01", "close": 1000.0},
    {"date": "2026-12-01", "close": 1020.0},
]


def test_compute_candidate_outcomes_maturity_entry_fallback_benchmark_and_mae():
    rows = pc.compute_candidate_outcomes(
        [_obs(), _obs(scan_id="S2", scan_date="2026-11-20", ticker="BBB", features={}, content_hash="hash-bbb")],
        candles_by_ticker={"AAA": _CANDLES, "BBB": _CANDLES},
        benchmark_candles=_BENCH,
        horizon_days=30,
        as_of="2026-12-05",
    )
    by = {(r["scan_id"], r["ticker"]): r for r in rows}
    a = by[("S1", "AAA")]
    assert a["status"] == "OK"
    assert a["call_date"] == "2026-11-01" and a["target_date"] == "2026-12-01"
    assert a["entry_px"] == 100.0 and a["exit_px"] == 110.0
    assert a["stock_ret_pct"] == pytest.approx(10.0)
    assert a["benchmark_ret_pct"] == pytest.approx(2.0)
    assert a["excess_ret_pct"] == pytest.approx(8.0)
    assert a["mae_pct"] is not None and a["mfe_pct"] is not None
    assert a["lenses"] == ["quality_compounder", "momentum_leadership"]
    assert a["axes"]["quality"] == 80.0 and a["axes"]["momentum"] == 70.0
    assert a["evidence_hash"] == "hash-aaa"
    assert a["context"]["regime"] == "NEUTRAL"
    # Immature second observation is reported but not OK/scored.
    b = by[("S2", "BBB")]
    assert b["status"] == "NOT_MATURED" and b["excess_ret_pct"] is None

    # Entry falls back to first candle close >= call_date when evidence has no LTP.
    fb = pc.compute_candidate_outcomes(
        [_obs(features={})], candles_by_ticker={"AAA": _CANDLES}, benchmark_candles=_BENCH,
        horizon_days=30, as_of="2026-12-05",
    )[0]
    assert fb["status"] == "OK" and fb["entry_px"] == 100.0
    assert fb["data"]["entry_source"] == "close_on_or_after"

    # Status precedence and honest nulls.
    no_candles = pc.compute_candidate_outcomes([_obs()], candles_by_ticker={}, benchmark_candles=_BENCH, as_of="2026-12-05")[0]
    assert no_candles["status"] == "NO_CANDLES"
    no_bench = pc.compute_candidate_outcomes([_obs()], candles_by_ticker={"AAA": _CANDLES}, benchmark_candles=[], as_of="2026-12-05")[0]
    assert no_bench["status"] == "NO_BENCHMARK" and no_bench["benchmark_ret_pct"] is None and no_bench["excess_ret_pct"] is None
    no_price = pc.compute_candidate_outcomes(
        [_obs(features={})],
        candles_by_ticker={"AAA": [{"date": "2026-11-01", "close": 100.0}]},
        benchmark_candles=_BENCH, as_of="2026-12-05",
    )[0]
    assert no_price["status"] == "NO_PRICE"


def test_pool_outcome_store_idempotent_readonly_and_old_db_no_data(tmp_path: Path):
    db = tmp_path / "journal.db"
    store = pc.PoolOutcomeStore(db)
    rows = pc.compute_candidate_outcomes([_obs()], candles_by_ticker={"AAA": _CANDLES}, benchmark_candles=_BENCH, as_of="2026-12-05")
    matured = [r for r in rows if r["status"] != "NOT_MATURED"]
    r1 = store.upsert_outcomes(matured)
    assert r1["inserted"] == 1 and r1["updated"] == 0
    r2 = store.upsert_outcomes(matured)
    assert r2["inserted"] == 0 and r2["updated"] == 1
    listed = store.list_outcomes(horizon_days=30)
    assert len(listed) == 1 and listed[0]["ticker"] == "AAA"
    assert listed[0]["lenses"] == ["quality_compounder", "momentum_leadership"]
    assert listed[0]["axes"]["quality"] == 80.0
    # Never downgrade an existing OK outcome to a null error fetch row.
    downgrade = dict(matured[0], status="NO_CANDLES", entry_px=None, exit_px=None,
                     stock_ret_pct=None, benchmark_ret_pct=None, excess_ret_pct=None,
                     data={"errors": ["NO_PRICE"]})
    r3 = store.upsert_outcomes([downgrade])
    assert r3["preserved"] == 1 and r3["updated"] == 0
    still = store.list_outcomes(horizon_days=30, status="OK")
    assert len(still) == 1 and still[0]["excess_ret_pct"] is not None
    # Read-only scorecard does not create/migrate an old DB.
    old = tmp_path / "old.db"
    import sqlite3
    with sqlite3.connect(old) as conn:
        conn.execute("CREATE TABLE unrelated (id INTEGER)")
        conn.commit()
    before = old.read_bytes()
    res = pc.compute_pool_calibration_scorecard(db_path=old, ensure_schema=False)
    assert res["status"] == "NO_DATA" and res["errors"] == []
    assert old.read_bytes() == before
    missing = tmp_path / "missing.db"
    res2 = pc.compute_pool_calibration_scorecard(db_path=missing, ensure_schema=False)
    assert res2["status"] == "NO_DATA" and not missing.exists()


def test_candidate_outcomes_clamped_to_as_of_no_lookahead():
    obs = _obs(features={})
    future_only = [
        {"date": "2026-11-01", "open": 100, "high": 101, "low": 99, "close": 100},
        {"date": "2026-12-03", "open": 120, "high": 130, "low": 119, "close": 999},
    ]
    rows = pc.compute_candidate_outcomes(
        [obs], candles_by_ticker={"AAA": future_only}, benchmark_candles=_BENCH,
        horizon_days=30, as_of="2026-12-01",
    )
    # Target is 2026-12-01; the 2026-12-03 bar is after as_of and must be ignored.
    assert rows[0]["status"] == "NO_PRICE" and rows[0]["exit_px"] is None
    # Just before maturity the row is explicitly NOT_MATURED even with future candles present.
    early = pc.compute_candidate_outcomes(
        [obs], candles_by_ticker={"AAA": future_only}, benchmark_candles=_BENCH,
        horizon_days=30, as_of="2026-11-30",
    )
    assert early[0]["status"] == "NOT_MATURED" and early[0]["excess_ret_pct"] is None


def test_compute_axis_ic_and_lens_calibration_from_pool_rows():
    rows = []
    for i in range(36):
        scan_day = f"2026-11-{1 + (i % 3):02d}"
        tk = f"T{i:02d}"
        excess = round((i - 18) * 0.5, 2)  # -9 .. +8.5
        quality = 50.0 + i  # perfectly increasing with excess
        lenses = ["quality_compounder"] if i >= 24 else (["valuation_reset"] if i < 18 else [])
        rows.append({
            "scan_id": f"S{i % 3}", "scan_date": scan_day, "ticker": tk,
            "status": "OK", "excess_ret_pct": excess, "stock_ret_pct": excess + 1.0,
            "axes": {"quality": quality, "valuation": 100.0 - quality},
            "lenses": lenses,
            "context": {"regime": "NEUTRAL"},
            "coverage_pct": 80.0,
        })
    axis = pc.compute_axis_ic(rows, min_n=30)
    assert axis["status"] == "OK"
    q = next(x for x in axis["axes"] if x["axis"] == "quality")
    assert q["spearman_ic"] == pytest.approx(1.0, abs=1e-6)
    assert q["status"] == "OK"
    assert q["top_minus_bottom_quartile_spread_pct"] > 0
    v = next(x for x in axis["axes"] if x["axis"] == "valuation")
    assert v["spearman_ic"] == pytest.approx(-1.0, abs=1e-6)
    assert axis["mean_cross_section_ic"] is not None
    lens = pc.compute_lens_calibration(rows, min_n=10)
    assert lens["base"]["n"] >= 30
    lq = next(x for x in lens["by_lens"] if x["lens"] == "quality_compounder")
    lv = next(x for x in lens["by_lens"] if x["lens"] == "valuation_reset")
    assert lq["status"] == "OK" and lq["n"] == 12
    assert lq["hit_rate_pct"] == 100.0 and lq["mean_excess_pct"] > 0
    assert lv["hit_rate_pct"] == 0.0 and lv["mean_excess_pct"] < 0
    assert lq["hit_lift_pp"] > lv["hit_lift_pp"]
    low = pc.compute_lens_calibration(rows[:3], min_n=20)
    assert low["by_lens"][0]["status"] == "LOW_SAMPLE"


def test_pool_calibration_scorecard_and_evidence_iter(tmp_path: Path, monkeypatch):
    db = tmp_path / "journal.db"
    from tl_tools.core import evidence as ev_mod
    monkeypatch.setattr(ev_mod, "DEFAULT_EVIDENCE_DB", db)
    store = EvidenceStore(db)
    # Seed candidate evidence across 3 scans via the real store.
    for s_idx, scan_day in enumerate(("2026-10-02", "2026-10-17", "2026-11-01")):
        seed_candidates = [
            {"ticker": f"T{i:02d}", "stock_name": f"T{i:02d}", "sector": "IT", "eligible": True,
             "lenses": ["quality_compounder"], "axes": {"quality": {"score": 50.0 + i}},
             "coverage_pct": 80.0, "confidence": "HIGH",
             "evidence": {"ticker": f"T{i:02d}", "features": {"ltp": 100.0 + i}}}
            for i in range(s_idx * 4, s_idx * 4 + 4)
        ]
        store.replace_scan(
            f"SCAN{s_idx + 1}",
            {"scan_date": scan_day, "knowledge_time": f"{scan_day}T10:00:00", "screener": "quality_growth", "regime": "NEUTRAL"},
            seed_candidates,
        )
    obs = store.iter_pool_observations()
    assert len(obs) == 12
    assert obs[0]["ticker"].startswith("T")
    assert obs[0]["axes"]["quality"]["score"] is not None
    assert obs[0]["features"]["ltp"] is not None
    # Create outcomes from observations using synthetic candles covering each scan/target date.
    scan_days = ["2026-10-02", "2026-10-17", "2026-11-01"]
    target_days = ["2026-11-01", "2026-11-16", "2026-12-01"]
    all_days = sorted(set(scan_days + target_days))
    candles = {
        o["ticker"]: [
            {"date": d, "close": 100.0 + i + (j - 2) * 0.5, "high": 105.0 + i + j, "low": 95.0 + i - j}
            for j, d in enumerate(all_days)
        ]
        for i, o in enumerate(sorted(obs, key=lambda x: x["ticker"]))
    }
    bench_candles = [
        {"date": d, "close": 1000.0 + j * 5.0} for j, d in enumerate(all_days)
    ]
    out_rows = pc.compute_candidate_outcomes(
        obs, candles_by_ticker=candles, benchmark_candles=bench_candles, horizon_days=30, as_of="2026-12-05"
    )
    pc.PoolOutcomeStore(db).upsert_outcomes(out_rows)
    card = pc.compute_pool_calibration_scorecard(db_path=db, ensure_schema=False, min_n=10)
    assert card["status"] == "OK" and card["n_scored"] == 12
    assert card["by_axis"] and card["by_lens"] and card["errors"] == []
    # validation scorecard additive key via compute_validation_scorecard (no reviews file).
    from tl_tools.core.validation import compute_validation_scorecard
    sc = compute_validation_scorecard(journal_db=db, rows=[])
    assert "pool_calibration" in sc
    assert sc["pool_calibration"]["status"] in ("OK", "INSUFFICIENT_DATA", "NO_DATA")
