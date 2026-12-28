"""Offline tests for forward validation scorecard, journal review outcomes & paper gate."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from journal_review import save_reviews_summary, summarize_reviews_by_track
from tl_tools.core import attribution, validation
from tl_tools.core.journal import ResearchJournal


def test_mae_mfe_from_ohlc_and_close_only_basis():
    candles = [
        {"date": "2026-01-01", "open": 100, "high": 101, "low": 99, "close": 100},
        {"date": "2026-01-02", "open": 101, "high": 112, "low": 94, "close": 108},
        {"date": "2026-01-03", "open": 108, "high": 110, "low": 96, "close": 105},
    ]
    res = validation.compute_mae_mfe(candles, entry_date="2026-01-01", entry_px=100.0, exit_date="2026-01-03")
    assert res["mae_pct"] == -6.0
    assert res["mfe_pct"] == 12.0
    assert res["mae_basis"] == "ohlc"
    assert res["days_to_mae"] == 1
    assert res["days_to_mfe"] == 1

    close_only = [{"date": c["date"], "close": c["close"]} for c in candles]
    res2 = validation.compute_mae_mfe(close_only, entry_date="2026-01-01", entry_px=100.0)
    assert res2["mae_basis"] == "close_only"
    assert res2["mfe_pct"] == 8.0
    assert res2["mae_pct"] == 0.0  # no close traded below entry -> zero adverse excursion

    missing = validation.compute_mae_mfe([], entry_date="2026-01-01", entry_px=100.0)
    assert missing["mae_pct"] is None and missing["status"] == "missing_candles"


def test_trade_stats_expectancy_hit_rate_and_mae_mfe():
    rows = [
        {"stock_ret_pct": 20.0, "excess_ret_pct": 15.0, "mae_pct": -4.0, "mfe_pct": 24.0, "planned_rr": 2.0, "realized_rr": 2.2},
        {"stock_ret_pct": -10.0, "excess_ret_pct": -12.0, "mae_pct": -14.0, "mfe_pct": 3.0, "planned_rr": 2.0, "realized_rr": -1.0},
        {"stock_ret_pct": 5.0, "excess_ret_pct": 2.0, "mae_pct": -2.0, "mfe_pct": 8.0, "planned_rr": 1.5, "realized_rr": 0.8},
    ]
    s = validation.compute_trade_stats(rows)
    assert s["count"] == 3
    assert s["hit_rate_pct"] == pytest.approx(66.7, abs=0.1)
    assert s["excess_hit_rate_pct"] == pytest.approx(66.7, abs=0.1)
    assert s["avg_win_pct"] == 12.5
    assert s["avg_loss_pct"] == -10.0
    assert s["payoff_ratio"] == 1.25
    assert s["expectancy_pct"] == pytest.approx(5.0)
    assert s["expectancy_excess_pct"] == pytest.approx(1.67, abs=0.01)
    assert s["avg_mae_pct"] == pytest.approx(-6.67, abs=0.01)
    assert s["avg_mfe_pct"] == pytest.approx(11.67, abs=0.01)
    assert s["planned_rr_avg"] == pytest.approx(1.83, abs=0.01)
    assert s["realized_rr_avg"] == pytest.approx(0.67, abs=0.01)
    assert validation.compute_trade_stats([])["status"] == "INSUFFICIENT_DATA"


def test_portfolio_metrics_cagr_sharpe_sortino_calmar_dd_worst_month():
    pts = [
        ("2026-01-02", 100.0),
        ("2026-01-03", 110.0),
        ("2026-01-31", 99.0),   # worst month -10% -> Jan: 99/100-1 = -1%
        ("2026-02-27", 120.0),  # Feb: 120/99-1 = +21.2%
    ]
    bench = [
        ("2026-01-02", 100.0),
        ("2026-01-03", 102.0),
        ("2026-01-31", 102.0),
        ("2026-02-27", 105.0),
    ]
    m = validation.compute_portfolio_metrics(pts, benchmark_points=bench, periods_per_year=252)
    assert m["cagr_pct"] is not None and m["cagr_pct"] > 0
    assert m["max_drawdown_pct"] == pytest.approx(10.0, abs=0.05)
    assert m["calmar_ratio"] is not None
    assert m["worst_month_pct"] == pytest.approx(-1.0, abs=0.05)
    assert m["best_month_pct"] == pytest.approx(21.21, abs=0.05)
    assert m["sharpe_ratio"] is not None
    assert m["sortino_ratio"] is not None
    assert m["benchmark_cagr_pct"] is not None
    assert m["excess_cagr_pct"] is not None
    assert m["benchmark_is_tri"] is False

    # no downside -> Sortino None, flat -> maxDD 0 and Calmar None
    flat = validation.compute_portfolio_metrics([("2026-01-01", 100.0), ("2026-01-02", 101.0), ("2026-01-03", 102.0)], periods_per_year=252)
    assert flat["max_drawdown_pct"] == 0.0
    assert flat["calmar_ratio"] is None
    assert flat["sortino_ratio"] is None
    assert validation.compute_portfolio_metrics([])["status"] == "INSUFFICIENT_DATA"


def test_calibration_brier_ece_and_downgrades():
    cal = validation.compute_calibration([(8, 1), (8, 0), (2, 0), (2, 0)], min_n=2)
    assert cal["n"] == 4
    assert cal["brier"] == pytest.approx(0.19)
    assert cal["ece"] == pytest.approx(0.25)
    assert len(cal["reliability"]) == 2
    low = validation.compute_calibration([(8, 1)], min_n=5)
    assert low["status"] == "INSUFFICIENT_DATA" and low["brier"] is None

    rows = [
        {"verifier_downgraded": True, "gate_reasons": ["surveillance_cap"], "excess_ret_pct": -5.0},
        {"verifier_downgraded": True, "gate_reasons": ["surveillance_cap"], "excess_ret_pct": -3.0},
        {"verifier_downgraded": False, "gate_reasons": [], "excess_ret_pct": 8.0},
        {"verifier_downgraded": False, "gate_reasons": [], "excess_ret_pct": 4.0},
    ]
    dg = validation.compute_downgrade_calibration(rows)
    assert dg["downgraded"]["n"] == 2
    assert dg["downgraded"]["avoided_pct"] == 100.0
    assert dg["base_underperform_pct"] == 50.0
    assert dg["downgraded"]["lift_pp"] == 50.0
    assert dg["by_gate_reason"][0]["reason"] == "surveillance_cap"
    assert dg["by_gate_reason"][0]["precision_pct"] == 100.0


def test_cohort_comparison_approved_declined_skipped():
    rows = [
        {"user_decision": "approved", "action": "PRIORITY_WATCHLIST", "stock_ret_pct": 20.0, "excess_ret_pct": 15.0},
        {"user_decision": "approved", "action": "PRIORITY_WATCHLIST", "stock_ret_pct": 10.0, "excess_ret_pct": 5.0},
        {"user_decision": "declined", "action": "PRIORITY_WATCHLIST", "stock_ret_pct": -5.0, "excess_ret_pct": -8.0},
        {"user_decision": "declined", "action": "PRIORITY_WATCHLIST", "stock_ret_pct": 2.0, "excess_ret_pct": 0.0},
        {"user_decision": "pending_report_only", "action": "SKIP", "stock_ret_pct": -10.0, "excess_ret_pct": -12.0},
        {"user_decision": "pending_report_only", "action": "SKIP", "stock_ret_pct": -4.0, "excess_ret_pct": -6.0},
        {"user_decision": "pending_report_only", "action": "NO_ACTION", "stock_ret_pct": -2.0, "excess_ret_pct": -3.0},
    ]
    c = validation.compute_cohort_stats(rows, min_n=2)
    assert c["cohorts"]["approved"]["n"] == 2
    assert c["cohorts"]["approved"]["mean_excess_pct"] == 10.0
    assert c["cohorts"]["declined"]["n"] == 2
    assert c["cohorts"]["skipped"]["n"] == 3
    assert c["selection_lift_vs_declined_skipped_pct"] == pytest.approx(10.0 - (-5.8), abs=0.1)
    assert "observational" in c["disclaimer"].lower()


def _review_row(i: int, *, excess: float = 5.0, horizon: int = 30, decision: str = "approved", action: str = "PRIORITY_WATCHLIST") -> dict:
    return {
        "horizon_days": horizon,
        "run_date": f"2026-01-{i:02d}",
        "ticker": f"T{i:02d}",
        "track": "long_term",
        "action": action,
        "user_decision": decision,
        "conviction_score": 8 if excess > 0 else 3,
        "stock_ret_pct": excess + 1.0,
        "nifty_ret_pct": 1.0,
        "nifty500_ret_pct": 1.0,
        "excess_ret_pct": excess,
        "excess_return_pct": excess,
        "mae_pct": -3.0,
        "mfe_pct": 8.0,
        "planned_rr": 2.0,
        "realized_rr": 1.8 if excess > 0 else -0.8,
    }


def test_validation_scorecard_maturity_paper_mode_and_rows_path(tmp_path: Path):
    low = validation.compute_validation_scorecard(rows=[_review_row(1)], min_matured=30)
    assert low["maturity"]["status"] == "INSUFFICIENT_MATURED_DATA"
    assert low["maturity"]["paper_mode"] is True
    assert low["maturity"]["matured_reviews_count"] == 1
    assert low["trade_stats"]["count"] == 1
    assert low["errors"] == []

    rows = [_review_row(i) for i in range(1, 31)]
    ready = validation.compute_validation_scorecard(rows=rows, min_matured=30)
    assert ready["maturity"]["status"] == "READY"
    assert ready["maturity"]["paper_mode"] is False
    assert ready["trade_stats"]["count"] == 30
    assert ready["calibration"]["brier"] is not None
    assert ready["cohorts"]["cohorts"]["approved"]["n"] == 30

    rpath = tmp_path / "journal_reviews.json"
    rpath.write_text(json.dumps({"reviews": rows, "by_track": {"long_term": {"count": 30}}}), encoding="utf-8")
    path_res = validation.compute_validation_scorecard(reviews_path=rpath, min_matured=30)
    assert path_res["maturity"]["status"] == "READY"
    assert path_res["errors"] == []

    bad = tmp_path / "bad.json"
    bad.write_text("{corrupt", encoding="utf-8")
    corrupt = validation.compute_validation_scorecard(reviews_path=bad, min_matured=30)
    assert corrupt["maturity"]["status"] == "INSUFFICIENT_MATURED_DATA"
    assert corrupt["errors"]


def test_forward_validation_gate_and_save_reviews_summary(tmp_path: Path):
    gate = validation.compute_forward_validation_gate(tmp_path / "missing.json", min_matured_30d=30)
    assert gate["paper_only"] is True
    assert gate["status"] == "PAPER_ONLY"
    assert gate["matured_30d_actionable"] == 0

    rows = [_review_row(i) for i in range(1, 30)]
    gate29 = validation.compute_forward_validation_gate(rows=rows, min_matured_30d=30)
    assert gate29["paper_only"] is True
    assert gate29["progress_pct"] == pytest.approx(96.7, abs=0.1)

    rows30 = rows + [_review_row(30)]
    gate30 = validation.compute_forward_validation_gate(rows=rows30, min_matured_30d=30)
    assert gate30["paper_only"] is False
    assert gate30["status"] == "LIVE_ALLOWED"

    # duplicate ticker/date does not count twice; 90d and non-actionable skip
    dup = [rows[0], dict(rows[0])] + [_review_row(i, horizon=90) for i in range(31, 60)]
    gate_dup = validation.compute_forward_validation_gate(rows=dup, min_matured_30d=30)
    assert gate_dup["matured_30d_actionable"] == 1

    # save_reviews_summary embeds rows and aliases for attribution
    out = save_reviews_summary(rows30, out_path=tmp_path / "journal_reviews.json")
    loaded = json.loads(out.read_text(encoding="utf-8"))
    assert "reviews" in loaded and len(loaded["reviews"]) == 30
    assert loaded["reviews"][0]["excess_return_pct"] == 5.0
    summary = summarize_reviews_by_track(rows30)
    assert summary["by_track"]["long_term"]["count"] == 30

    attr = attribution.compute_attribution_scorecard(
        journal_db=tmp_path / "none.db",
        reviews_path=out,
        shadow_log=tmp_path / "none.jsonl",
        min_required_for_edge=30,
    )
    assert attr["maturity"]["status"] == "READY"
    assert attr["maturity"]["matured_reviews_count"] == 30


def test_journal_extra_columns_persist(tmp_path: Path):
    j = ResearchJournal(db_path=tmp_path / "journal.db")
    n = j.log_entries(
        "t1",
        [
            {
                "ticker": "INFY",
                "action": "TRACK_WAIT_FOR_ENTRY",
                "screener": "quality_growth",
                "entry_zone": "1500-1520",
                "invalidation_price": 1450.0,
                "target_price": 1650.0,
                "risk_pct": 3.3,
                "reward_pct": 8.0,
                "rr_ratio": 2.4,
                "quant_score": 7,
                "quant_action": "TRACK_WAIT_FOR_ENTRY",
                "size_tier": "HALF",
                "suggested_weight_pct": 4.5,
                "llm_action": "PRIORITY_WATCHLIST",
                "verifier_downgraded": True,
                "gate_reasons": ["surveillance_cap"],
                "red_flags": [{"code": "ASM_GSM_SURVEILLANCE", "severity": "warning"}],
            }
        ],
    )
    assert n == 1
    con = sqlite3.connect(tmp_path / "journal.db")
    con.row_factory = sqlite3.Row
    row = con.execute("SELECT * FROM journal_entries WHERE ticker='INFY'").fetchone()
    assert row["screener"] == "quality_growth"
    assert row["rr_ratio"] == 2.4
    assert row["quant_score"] == 7
    assert row["verifier_downgraded"] == 1
    assert json.loads(row["gate_reasons_json"]) == ["surveillance_cap"]
    con.close()
