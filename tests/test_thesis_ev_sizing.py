"""Offline tests for Phase 3 probabilistic EV, Kelly gap-stop guard, liquidity cap & sizing flags."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

import config
import graph
from tl_tools.core import expectancy, rules, thesis
from tl_tools.core.expectancy import (
    build_thesis_ev,
    compute_liquidity_cap_pct,
    compute_scenario_ev,
    fractional_kelly_fraction,
    select_action_policy,
)
from tl_tools.core.journal import ResearchJournal
from tl_tools.core.rules import compute_deterministic_position_plan
from tl_tools.core.verifier import verify_evaluation

_SCN = [
    {"name": "bear", "probability": 25.0, "target": 90.0},
    {"name": "base", "probability": 50.0, "target": 115.0},
    {"name": "bull", "probability": 25.0, "target": 130.0},
]


def _bundle() -> dict:
    return {
        "ticker": "AAA",
        "metrics": {"stock_name": "Alpha Ltd", "Sector": "IT", "Durability Score": 80.0, "ROE Annual %": 22.0},
        "snapshot": {
            "url": "https://trendlyne.com/equity/123/AAA/alpha-ltd/",
            "sector": "IT",
            "dvm_summary": "D:80",
            "technicals_summary": "Day RSI: 55.0",
            "upstox_tech": {
                "ltp": 100.0,
                "atr_14_pct": 3.0,
                "swing_low_20d": 90.0,
                "avg_tv_cr_20d": 25.0,
                "high_52w": 125.0,
            },
        },
        "consensus": {"target_price": 120.0},
        "red_flags": [],
        "classification": {"entry_timing": "READY", "track": "long_term"},
        "book_context": {},
    }


def _tev(**over: object) -> dict:
    out: dict = {
        "status": "OK",
        "ev_return_pct": 15.0,
        "ev_excess_pct": 10.0,
        "ev_confidence": "HIGH",
        "ev_confidence_score": 0.6,
        "coverage_pct": 80.0,
        "ev_per_unit_risk": 1.0,
        "reward_risk_ratio": 3.0,
        "kelly_cap_weight_pct": 100.0,
        "liquidity_cap_pct": None,
        "verification_status": "VERIFIED",
        "calibration_status": "PRIOR_ONLY",
        "horizon_days": 180,
        "scenarios": _SCN,
    }
    out.update(over)
    return out


def test_scenario_ev_normalization_hurdles_and_incomplete(monkeypatch):
    ev = compute_scenario_ev(
        _SCN,
        ltp=100.0,
        horizon_days=90,
        benchmark_expected_return_pct=8.0,
        verification_status="VERIFIED",
        coverage_pct=80.0,
        freshness_days=10.0,
    )
    assert ev["status"] == "OK"
    assert ev["ev_return_pct"] == pytest.approx(12.5)
    assert ev["hurdle_pct"] == pytest.approx(8.0 * 90 / 365.0, abs=1e-3)
    assert ev["ev_excess_pct"] == pytest.approx(12.5 - 8.0 * 90 / 365.0, abs=1e-3)
    assert ev["hurdle_basis"] == "benchmark_expected_return_prorated"
    assert ev["upside_pct"] == pytest.approx(30.0)
    assert ev["downside_pct"] == pytest.approx(-10.0)
    assert ev["weighted_downside_pct"] == pytest.approx(-2.5)
    assert ev["ev_per_unit_risk"] == pytest.approx((12.5 - 8.0 * 90 / 365.0) / 10.0, abs=1e-3)
    assert ev["reward_risk_ratio"] == pytest.approx(3.0)
    assert ev["prob_loss"] == pytest.approx(0.25)
    assert ev["confidence"] in ("LOW", "MEDIUM", "HIGH")
    assert set(ev["confidence_components"]).issuperset({"coverage", "verification", "freshness", "calibration", "dispersion"})
    assert 0.0 < ev["confidence_score"] <= 1.0

    port = compute_scenario_ev(_SCN, ltp=100.0, horizon_days=365, portfolio_expected_return_pct=12.0, benchmark_expected_return_pct=8.0)
    assert port["hurdle_pct"] == pytest.approx(12.0)
    assert port["hurdle_basis"] == "portfolio_expected_return_prorated"
    assert port["ev_excess_pct"] == pytest.approx(0.5)

    monkeypatch.setattr(config, "BENCHMARK_EXPECTED_RETURN_PCT", 10.0)
    bench = compute_scenario_ev(_SCN, ltp=100.0, horizon_days=365)
    assert bench["hurdle_pct"] == pytest.approx(10.0)
    monkeypatch.setattr(config, "BENCHMARK_EXPECTED_RETURN_PCT", None)
    rf = compute_scenario_ev(_SCN, ltp=100.0, horizon_days=365, risk_free_rate_pct=6.5)
    assert rf["hurdle_pct"] == pytest.approx(6.5)
    assert rf["hurdle_basis"] == "risk_free_prorated"

    incomplete = compute_scenario_ev(
        [{"name": "bear", "probability": 10, "target": None}, {"name": "bull", "probability": 90, "target": 130.0}],
        ltp=100.0,
    )
    assert incomplete["status"] == "INCOMPLETE"
    assert incomplete["ev_return_pct"] is None
    assert "fewer_than_2_targets" in incomplete["issues"]

    unsane = compute_scenario_ev(
        [{"name": "bear", "probability": 25, "target": 90.0}, {"name": "base", "probability": 50, "target": 120.0}, {"name": "bull", "probability": 25, "target": 900.0}],
        ltp=100.0,
    )
    assert unsane["status"] == "INCOMPLETE"
    assert any("target_unsane" in x for x in unsane["issues"])

    bad_ltp = compute_scenario_ev(_SCN, ltp=0.0)
    assert bad_ltp["status"] == "INCOMPLETE" and "invalid_ltp" in bad_ltp["issues"]


def test_scenario_ev_confidence_components_move_in_expected_directions():
    base = compute_scenario_ev(_SCN, ltp=100.0, horizon_days=365, verification_status="VERIFIED", coverage_pct=80.0, freshness_days=10.0)
    flagged = compute_scenario_ev(_SCN, ltp=100.0, horizon_days=365, verification_status="FALLBACK", coverage_pct=80.0, freshness_days=10.0)
    calib = compute_scenario_ev(_SCN, ltp=100.0, horizon_days=365, verification_status="VERIFIED", coverage_pct=80.0, freshness_days=10.0, calibration_status="CALIBRATED")
    low_cov = compute_scenario_ev(_SCN, ltp=100.0, horizon_days=365, verification_status="VERIFIED", coverage_pct=20.0, freshness_days=10.0)
    stale = compute_scenario_ev(_SCN, ltp=100.0, horizon_days=365, verification_status="VERIFIED", coverage_pct=80.0, freshness_days=400.0)
    assert base["confidence_score"] > flagged["confidence_score"]
    assert calib["confidence_score"] > base["confidence_score"]
    assert base["confidence_score"] > low_cov["confidence_score"]
    assert base["confidence_score"] > stale["confidence_score"]
    wide = [
        {"name": "bear", "probability": 25, "target": 40.0},
        {"name": "base", "probability": 50, "target": 100.0},
        {"name": "bull", "probability": 25, "target": 220.0},
    ]
    wide_ev = compute_scenario_ev(wide, ltp=100.0, horizon_days=365, verification_status="VERIFIED", coverage_pct=80.0, freshness_days=10.0)
    assert wide_ev["confidence_components"]["dispersion"] < base["confidence_components"]["dispersion"]


def test_fractional_kelly_gap_stop_multiplier_and_edge_cases():
    edge_scn = [
        {"name": "bear", "probability": 45, "target": 90.0},
        {"name": "base", "probability": 30, "target": 112.0},
        {"name": "bull", "probability": 25, "target": 120.0},
    ]
    res = fractional_kelly_fraction(edge_scn, ltp=100.0, fraction=0.25, max_lookup=0.5)
    assert res["status"] == "OK"
    assert res["full_kelly"] > 0
    assert res["fractional_kelly"] == pytest.approx(res["full_kelly"] * 0.25, abs=1e-4)
    assert res["cap_weight"] <= res["fractional_kelly"] + 1e-9
    assert res["bear_drawdown_used_pct"] == pytest.approx(-12.5)
    assert res["gap_stop_multiplier"] == 1.25
    used = {s["name"]: s for s in res["scenarios_used"]}
    assert used["bear"]["effective_return_pct"] == pytest.approx(-12.5)
    assert used["bear"]["gap_stop_applied"] is True
    assert used["base"]["effective_return_pct"] == pytest.approx(12.0)

    # Tight stop cliff: with 1.25x bear gap-through, the same setup flips to no positive edge
    cliff = [
        {"name": "bear", "probability": 35, "target": 70.0},
        {"name": "base", "probability": 35, "target": 115.0},
        {"name": "bull", "probability": 30, "target": 125.0},
    ]
    no_gap = fractional_kelly_fraction(cliff, ltp=100.0, gap_stop_multiplier=1.0)
    with_gap = fractional_kelly_fraction(cliff, ltp=100.0, gap_stop_multiplier=1.25)
    assert no_gap["status"] == "OK" and no_gap["full_kelly"] > 0
    assert with_gap["status"] == "NO_POSITIVE_EDGE"
    assert with_gap["full_kelly"] == 0.0 and with_gap["fractional_kelly"] == 0.0
    assert with_gap["bear_drawdown_used_pct"] == pytest.approx(-37.5)

    no_edge = fractional_kelly_fraction(
        [{"name": "bear", "probability": 50, "target": 90.0}, {"name": "bull", "probability": 50, "target": 98.0}], ltp=100.0
    )
    assert no_edge["status"] == "NO_POSITIVE_EDGE"
    assert no_edge["fractional_kelly"] == 0.0 and no_edge["cap_weight"] == 0.0

    inc = fractional_kelly_fraction([{"name": "bear", "probability": 100, "target": 90.0}], ltp=100.0)
    assert inc["status"] == "INCOMPLETE"
    assert fractional_kelly_fraction(_SCN, ltp=0.0)["status"] == "INCOMPLETE"
    capped = fractional_kelly_fraction(_SCN, ltp=100.0, max_lookup=5.0, fraction=3.0)
    assert capped["max_lookup"] <= 1.0 and capped["fraction"] <= 1.0


def test_liquidity_cap_and_build_thesis_ev(tmp_path: Path):
    liq = compute_liquidity_cap_pct(adv_cr=10.0, capital_inr=10_000_000.0)
    assert liq["status"] == "OK"
    assert liq["adv_inr"] == pytest.approx(100_000_000.0)
    assert liq["max_position_value_inr"] == pytest.approx(5_000_000.0)
    assert liq["liquidity_cap_pct"] == pytest.approx(50.0)
    liq_big = compute_liquidity_cap_pct(adv_cr=10.0, capital_inr=10_000_000.0, max_adv_participation_pct=0.10)
    assert liq_big["liquidity_cap_pct"] == pytest.approx(100.0)
    assert compute_liquidity_cap_pct(adv_cr=None, capital_inr=10_000_000.0)["status"] == "UNKNOWN"
    assert compute_liquidity_cap_pct(adv_cr=10.0, capital_inr=None)["status"] == "UNKNOWN"

    bundle = _bundle()
    ev_item = {
        "ticker": "AAA",
        "conviction_score": 8,
        "recommended_action": "ALERT_ONLY",
        "one_line_verdict": "Clean compounder.",
        "invalidation_price": 90.0,
        "target_price": 130.0,
        "track": "long_term",
    }
    payload = thesis.build_deterministic_thesis(bundle, ev_item)
    verified = thesis.verify_thesis_draft(
        payload,
        bundle=bundle,
        executed_sources={"screener", "snapshot"},
        allowed_tickers={"AAA"},
        anchors=payload["verification"]["anchors"],
    )
    tev = build_thesis_ev(
        verified["payload"],
        ltp=verified["ltp"],
        coverage_pct=80.0,
        verification_status="VERIFIED",
        freshness_days=5.0,
        capital_inr=10_000_000.0,
        adv_cr=25.0,
    )
    assert tev["status"] == "OK"
    assert tev["horizon_days"] == 180
    assert tev["ev_return_pct"] is not None and tev["ev_excess_pct"] is not None
    assert tev["ev_confidence"] in ("LOW", "MEDIUM", "HIGH")
    assert tev["kelly_cap_weight_pct"] > 0
    assert tev["liquidity_cap_pct"] == pytest.approx(125.0)
    assert tev["verification_status"] == "VERIFIED"
    assert tev["coverage_pct"] == pytest.approx(80.0)
    assert "ev" in tev and "kelly" in tev and "liquidity" in tev

    missing = build_thesis_ev({"horizon": "long_term", "scenarios": _SCN, "entry_ltp": 100.0}, capital_inr=None)
    assert missing["liquidity_cap_status"] == "UNKNOWN"
    assert missing["status"] in ("OK", "NO_POSITIVE_EDGE")


def test_select_action_policy_legacy_shadow_and_thesis_v1():
    strong = _tev(ev_confidence="HIGH", ev_per_unit_risk=0.9, reward_risk_ratio=2.5)
    legacy = select_action_policy("legacy", legacy_action="ALERT_ONLY", thesis_ev=strong, verification_status="VERIFIED", conviction_score=8)
    assert legacy["decision_policy"] == "legacy"
    assert legacy["action"] == "ALERT_ONLY"
    assert legacy["shadow"] is True
    assert legacy["thesis_v1_action"] == "ADD_TO_WATCHLIST"
    assert legacy["eligible"] is True

    thesis_on = select_action_policy("thesis_v1", legacy_action="ALERT_ONLY", thesis_ev=strong, verification_status="VERIFIED", conviction_score=8)
    assert thesis_on["action"] == "ADD_TO_WATCHLIST" and thesis_on["shadow"] is False

    flagged = select_action_policy("thesis_v1", legacy_action="ALERT_ONLY", thesis_ev=strong, verification_status="FLAGGED", conviction_score=8)
    assert flagged["thesis_v1_action"] == "TRACK_WAIT_FOR_ENTRY"  # cannot auto-exceed WATCH
    assert flagged["action"] == "ALERT_ONLY"  # fallback to legacy because not VERIFIED
    assert flagged["eligible"] is False

    weak = select_action_policy("legacy", legacy_action="ALERT_ONLY", thesis_ev=_tev(ev_per_unit_risk=0.05, reward_risk_ratio=1.2), verification_status="VERIFIED", conviction_score=8)
    assert weak["eligible"] is False
    assert weak["thesis_v1_action"] == "TRACK_WAIT_FOR_ENTRY"

    negative = select_action_policy("legacy", legacy_action="ALERT_ONLY", thesis_ev=_tev(ev_return_pct=-1.0, ev_excess_pct=-2.0), verification_status="VERIFIED", conviction_score=8)
    assert negative["thesis_v1_action"] in ("NO_ACTION", "ALERT_ONLY")
    assert negative["eligible"] is False

    incomplete = select_action_policy("thesis_v1", legacy_action="ALERT_ONLY", thesis_ev={"status": "INCOMPLETE"}, verification_status="FALLBACK", conviction_score=8)
    assert incomplete["thesis_v1_action"] == "NO_ACTION"
    assert incomplete["eligible"] is False

    low_conf = select_action_policy("legacy", legacy_action="ALERT_ONLY", thesis_ev=_tev(ev_confidence="LOW"), verification_status="VERIFIED", conviction_score=8)
    assert low_conf["eligible"] is False

    low_cov = select_action_policy("legacy", legacy_action="ALERT_ONLY", thesis_ev=_tev(coverage_pct=20.0), verification_status="VERIFIED", conviction_score=8)
    assert low_cov["eligible"] is False
    assert any("coverage_below" in r for r in low_cov["reasons"])


def test_position_plan_legacy_identity_and_ev_only_lowers_or_blocks():
    bundle = _bundle()
    regime = {"stance": "RISK_ON", "mmi_value": 55.0}
    legacy = compute_deterministic_position_plan(bundle, regime, [], {"invalidation_price": 90.0})
    legacy_none = compute_deterministic_position_plan(bundle, regime, [], {"invalidation_price": 90.0}, thesis_ev=None)
    assert legacy == legacy_none
    assert legacy["suggested_weight_pct"] == 7.5
    assert "sizing_model" not in legacy

    shadow = compute_deterministic_position_plan(
        bundle, regime, [], {"invalidation_price": 90.0}, thesis_ev=_tev(), sizing_policy={"enable_ev_sizing": False}
    )
    assert shadow["suggested_weight_pct"] == legacy["suggested_weight_pct"]
    assert shadow["size_tier"] == legacy["size_tier"]
    assert shadow["size_tier_cap"] == legacy["size_tier_cap"]
    assert shadow["stop_distance_pct"] == legacy["stop_distance_pct"]
    assert shadow["sizing_basis"] == legacy["sizing_basis"]
    assert shadow["sizing_model"] == "legacy"
    assert shadow["ev_sizing_enabled"] is False
    assert shadow["ev_return_pct"] == 15.0
    assert shadow["binding_constraint"] == "legacy_no_ev"
    assert "ev_sizing_disabled_shadow_only" in shadow["ev_reasons"]

    no_cap = compute_deterministic_position_plan(
        bundle, regime, [], {"invalidation_price": 90.0}, thesis_ev=_tev(), sizing_policy={"enable_ev_sizing": True}
    )
    assert no_cap["suggested_weight_pct"] == legacy["suggested_weight_pct"]
    assert no_cap["sizing_model"] == "thesis_ev_v1"
    assert no_cap["ev_sizing_enabled"] is True
    assert no_cap["binding_constraint"] == "none"

    medium = compute_deterministic_position_plan(
        bundle, regime, [], {"invalidation_price": 90.0}, thesis_ev=_tev(ev_confidence="MEDIUM"), sizing_policy={"enable_ev_sizing": True}
    )
    assert medium["suggested_weight_pct"] < legacy["suggested_weight_pct"]
    assert "EV confidence MEDIUM 0.85x" in medium["sizing_basis"]

    kelly = compute_deterministic_position_plan(
        bundle, regime, [], {"invalidation_price": 90.0}, thesis_ev=_tev(kelly_cap_weight_pct=4.0), sizing_policy={"enable_ev_sizing": True}
    )
    assert kelly["suggested_weight_pct"] <= 4.0
    assert kelly["suggested_weight_pct"] < legacy["suggested_weight_pct"]
    assert kelly["binding_constraint"] == "kelly_cap"
    assert kelly["kelly_cap_weight_pct"] == 4.0
    assert any("kelly_cap_binding" in r for r in kelly["ev_reasons"])

    liq = compute_deterministic_position_plan(
        bundle, regime, [], {"invalidation_price": 90.0},
        thesis_ev=_tev(kelly_cap_weight_pct=100.0, liquidity_cap_pct=1.5),
        sizing_policy={"enable_ev_sizing": True},
    )
    assert liq["suggested_weight_pct"] <= 1.5
    assert liq["binding_constraint"] == "liquidity_cap"
    assert any("liquidity_cap_binding" in r for r in liq["ev_reasons"])

    thin_edge = compute_deterministic_position_plan(
        bundle, regime, [], {"invalidation_price": 90.0},
        thesis_ev=_tev(ev_per_unit_risk=0.05, ev_confidence="LOW"),
        sizing_policy={"enable_ev_sizing": True},
    )
    assert thin_edge["size_tier"] == "STARTER"
    assert thin_edge["suggested_weight_pct"] <= 2.9
    assert thin_edge["size_tier_cap"] == "STARTER"
    assert any("ev_per_unit_risk_below" in r for r in thin_edge["ev_reasons"])
    assert any("ev_confidence_low_starter_cap" in r for r in thin_edge["ev_reasons"])

    fallback = compute_deterministic_position_plan(
        bundle, regime, [], {"invalidation_price": 90.0},
        thesis_ev=_tev(verification_status="FALLBACK"),
        sizing_policy={"enable_ev_sizing": True},
    )
    assert fallback["size_tier"] == "STARTER"
    assert fallback["suggested_weight_pct"] <= 2.9
    assert fallback["binding_constraint"] == "ev_verification_cap"
    assert any("ev_verification_fallback" in r for r in fallback["ev_reasons"])

    nonpos = compute_deterministic_position_plan(
        bundle, regime, [], {"invalidation_price": 90.0},
        thesis_ev=_tev(ev_return_pct=-2.0, ev_excess_pct=-3.0),
        sizing_policy={"enable_ev_sizing": True},
    )
    assert nonpos["size_tier"] == "NONE"
    assert nonpos["suggested_weight_pct"] == 0.0
    assert nonpos["binding_constraint"] == "ev_non_positive_edge"
    assert "ev_non_positive_edge" in nonpos["reasons"]

    incomplete = compute_deterministic_position_plan(
        bundle, regime, [], {"invalidation_price": 90.0},
        thesis_ev=_tev(status="INCOMPLETE", ev_return_pct=None, ev_excess_pct=None),
        sizing_policy={"enable_ev_sizing": True},
    )
    assert incomplete["size_tier"] == "NONE"
    assert incomplete["binding_constraint"] == "ev_incomplete"

    zero_kelly = compute_deterministic_position_plan(
        bundle, regime, [], {"invalidation_price": 90.0},
        thesis_ev=_tev(kelly_cap_weight_pct=0.0),
        sizing_policy={"enable_ev_sizing": True},
    )
    assert zero_kelly["size_tier"] == "NONE"
    assert zero_kelly["binding_constraint"] == "kelly_cap_zero"


def test_verifier_passes_thesis_ev_and_journal_persists_thesis_columns(tmp_path: Path):
    bundle = _bundle()
    evaluation = {
        "ticker": "AAA",
        "conviction_score": 7,
        "recommended_action": "ADD_TO_WATCHLIST",
        "bull_points": ["ROE 22.0% [screener]"],
        "bear_risks": ["None [snapshot]"],
        "one_line_verdict": "Clean compounder.",
        "invalidation_price": 90.0,
        "target_price": 130.0,
        "track": "long_term",
        "thesis_ev": _tev(),
        "thesis_verification_status": "VERIFIED",
    }
    updated, res = verify_evaluation(
        evaluation,
        bundle,
        {"screener", "snapshot"},
        min_conviction_for_action=7,
    )
    assert res["passed"] is True
    assert updated["sizing_model"] == "legacy"
    assert updated["ev_sizing_enabled"] is False
    assert updated["ev_return_pct"] == 15.0
    assert updated["decision_policy"] == "legacy"
    assert updated["thesis_v1_action"] == "ADD_TO_WATCHLIST"
    assert updated["suggested_weight_pct"] == 7.5

    legacy_eval = {k: v for k, v in evaluation.items() if k not in ("thesis_ev", "thesis_verification_status")}
    legacy_updated, _ = verify_evaluation(legacy_eval, bundle, {"screener", "snapshot"}, min_conviction_for_action=7)
    assert updated["suggested_weight_pct"] == legacy_updated["suggested_weight_pct"]
    assert updated["size_tier"] == legacy_updated["size_tier"]

    journal = ResearchJournal(tmp_path / "journal.db")
    thesis_store = thesis.ThesisStore(tmp_path / "journal.db")
    payload = thesis.build_deterministic_thesis(bundle, updated)
    ver = thesis.verify_thesis_draft(
        payload,
        bundle=bundle,
        executed_sources={"screener", "snapshot"},
        allowed_tickers={"AAA"},
        anchors=payload["verification"]["anchors"],
    )
    tp = ver["payload"]
    tp["thesis_id"] = "TH-TEST00000001"
    tid = thesis_store.create_thesis(tp, created_at="2026-12-29T10:00:00")["thesis_id"]
    entry = {
        "ticker": "AAA",
        "action": "ALERT_ONLY",
        "conviction_score": 7,
        "thesis_id": tid,
        "ev_return_pct": 15.0,
        "ev_excess_pct": 10.0,
        "ev_confidence": "HIGH",
        "ev_per_unit_risk": 1.0,
        "sizing_model": "legacy",
    }
    assert journal.log_entries("thr_phase3", [entry]) == 1
    with sqlite3.connect(tmp_path / "journal.db") as conn:
        row = conn.execute(
            "SELECT thesis_id, ev_return_pct, ev_excess_pct, ev_confidence, ev_per_unit_risk, sizing_model FROM journal_entries WHERE ticker='AAA'"
        ).fetchone()
    assert row == (tid, 15.0, 10.0, "HIGH", 1.0, "legacy")

    # persist_journal_from_state persists thesis payload idempotently
    state_vals = {
        "selected_screener": "quality_growth",
        "market_regime": {"stance": "NEUTRAL", "sub_regime": "SIDEWAYS_CHOP"},
        "all_candidates": [{"ticker": "AAA", "Stock": "Alpha Ltd", "Sector": "IT"}],
        "all_snapshots": [bundle["snapshot"] | {"ticker": "AAA"}],
        "evaluations": [
            {**updated, "thesis_payload": tp, "thesis_id": tid, "stock_name": "Alpha Ltd", "sector": "IT"}
        ],
    }
    graph.persist_journal_from_state("thr_p3_state", state_vals, "pending_report_only", journal_store=journal)
    graph.persist_journal_from_state("thr_p3_state", state_vals, "pending_report_only", journal_store=journal)
    got = thesis_store.get_thesis(tid)
    assert got is not None and got["ticker"] == "AAA"
    assert len(thesis_store.list_versions(tid)) == 1
