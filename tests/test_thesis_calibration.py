"""Offline tests for Phase 7 slow-loop thesis outcomes, calibration, gate & shrink."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import config
from tl_tools.core import costs, thesis_calibration as tc
from tl_tools.core.thesis import ThesisStore


def _thesis(**over):
    base = {
        "thesis_id": "TH-1", "ticker": "AAA", "stock_name": "AAA Ltd", "horizon": "long_term",
        "key_thesis": "Calibration test thesis.", "run_date": "2026-11-01", "valid_time": "2026-11-01", "knowledge_time": "2026-11-01T10:00:00",
        "created_at": "2026-11-01T10:00:00", "entry_ltp": 100.0, "status": "ON_TRACK",
        "verification_status": "VERIFIED",
        "scenarios": [
            {"name": "bear", "probability": 25.0, "target": 90.0},
            {"name": "base", "probability": 50.0, "target": 110.0},
            {"name": "bull", "probability": 25.0, "target": 130.0},
        ],
        "kpis": [
            {"key": "rev", "status": "MET", "target": ">=10%"},
            {"key": "pat", "status": "MISSED", "target": ">=12%"},
            {"key": "margin", "status": "PENDING", "target": ">=15%"},
        ],
        "invalidation": [{"condition": "Close below 90", "kind": "price_below", "level": 90.0, "severity": "HARD"}],
        "exit_rules": [],
    }
    base.update(over)
    return base


def _candles():
    return [
        {"date": "2026-11-01", "open": 100, "high": 101, "low": 99, "close": 100},
        {"date": "2026-11-15", "open": 105, "high": 112, "low": 101, "close": 108},
        {"date": "2026-12-01", "open": 109, "high": 115, "low": 102, "close": 110},
        {"date": "2027-01-30", "open": 118, "high": 133, "low": 100, "close": 128},
    ]


_BENCH = [
    {"date": "2026-11-01", "close": 1000.0},
    {"date": "2026-12-01", "close": 1020.0},
    {"date": "2027-01-30", "close": 1050.0},
]


def test_classify_first_touch_scenario_ordering_ties_and_none():
    scn = _thesis()["scenarios"]
    # Base touched first (2026-11-15 high 112 >= 110).
    r = tc.classify_first_touch_scenario(scn, _candles(), entry_date="2026-11-01", horizon_end_date="2026-12-01")
    assert r["realized"] == "base" and r["hit"] == 1
    assert r["first_touch"]["scenario"] == "base" and r["first_touch"]["date"] == "2026-11-15"
    assert r["first_touch"]["days_from_entry"] == 14
    bull_first = [
        {"date": "2026-11-02", "open": 100, "high": 131, "low": 99, "close": 129},
        {"date": "2026-11-03", "open": 130, "high": 132, "low": 80, "close": 90},
    ]
    rb = tc.classify_first_touch_scenario(scn, bull_first, entry_date="2026-11-01", horizon_end_date="2026-11-30")
    assert rb["realized"] == "bull" and rb["first_touch"]["date"] == "2026-11-02"
    bear_first = [
        {"date": "2026-11-02", "open": 100, "high": 105, "low": 89, "close": 92},
        {"date": "2026-11-03", "open": 95, "high": 131, "low": 90, "close": 125},
    ]
    rr = tc.classify_first_touch_scenario(scn, bear_first, entry_date="2026-11-01", horizon_end_date="2026-11-30")
    assert rr["realized"] == "bear" and rr["hit"] == 1
    same_bar = [{"date": "2026-11-02", "open": 100, "high": 131, "low": 89, "close": 100}]
    rs = tc.classify_first_touch_scenario(scn, same_bar, entry_date="2026-11-01", horizon_end_date="2026-11-30")
    assert rs["realized"] == "bear"  # conservative same-bar tie-break
    none = [{"date": "2026-11-02", "open": 100, "high": 105, "low": 95, "close": 100}]
    rn = tc.classify_first_touch_scenario(scn, none, entry_date="2026-11-01", horizon_end_date="2026-11-30")
    assert rn["realized"] == "none" and rn["hit"] == 0 and rn["first_touch"] is None
    unanchored = tc.classify_first_touch_scenario(scn[:1], none, entry_date="2026-11-01", horizon_end_date="2026-11-30")
    assert unanchored["realized"] == "UNANCHORED" and unanchored["hit"] is None
    # Base target below entry is touched directionally (low <= target), not by the first high.
    below = [
        {"name": "bear", "probability": 25.0, "target": 80.0},
        {"name": "base", "probability": 50.0, "target": 95.0},
        {"name": "bull", "probability": 25.0, "target": 130.0},
    ]
    bars = [
        {"date": "2026-11-01", "open": 100, "high": 100, "low": 100, "close": 100},
        {"date": "2026-11-02", "open": 100, "high": 101, "low": 96, "close": 99},
        {"date": "2026-11-03", "open": 99, "high": 99, "low": 94, "close": 96},
    ]
    r_below = tc.classify_first_touch_scenario(below, bars, entry_date="2026-11-01", horizon_end_date="2026-11-30", entry_px=100.0)
    assert r_below["realized"] == "base" and r_below["first_touch"]["date"] == "2026-11-03"


def test_thesis_outcomes_store_idempotency_and_outcome_fields(tmp_path: Path):
    db = tmp_path / "journal.db"
    rows = tc.compute_thesis_outcomes(
        [_thesis()], candles_by_ticker={"AAA": _candles()}, benchmark_candles=_BENCH,
        as_of="2026-12-05", horizons=(30, 90),
    )
    by_h = {r["horizon_days"]: r for r in rows}
    o30 = by_h[30]
    assert o30["thesis_id"] == "TH-1" and o30["entry_px"] == 100.0 and o30["exit_px"] == 110.0
    assert o30["stock_ret_pct"] == pytest.approx(10.0)
    assert o30["benchmark_ret_pct"] == pytest.approx(2.0)
    assert o30["excess_ret_pct"] == pytest.approx(8.0)
    assert o30["realized_scenario"] == "base" and o30["scenario_hit"] == 1
    assert o30["kpi_hit_pct"] == pytest.approx(50.0)
    assert o30["invalidation_hit"] == 0
    assert o30["max_adverse_excursion_pct"] is not None and o30["max_favorable_excursion_pct"] is not None
    assert o30["data"]["benchmark_basis"]["is_tri"] is False
    assert o30["data"]["first_touch"]["scenario"] == "base"
    assert o30["data"]["scenario_probs_pct"] == {"bear": 25.0, "base": 50.0, "bull": 25.0}
    # 90d outcome not matured by 2026-12-05 -> status/maturity marker
    o90 = by_h[90]
    assert o90.get("matured") is False or o90.get("status") == "NOT_MATURED"

    store = ThesisStore(db)
    up1 = store.upsert_outcome({k: v for k, v in o30.items() if k != "matured"})
    assert up1["inserted"] == 1
    up2 = store.upsert_outcome({k: v for k, v in o30.items() if k != "matured"})
    assert up2["inserted"] == 0 and up2["updated"] == 1
    got = store.get_outcomes_for_thesis("TH-1")
    assert len(got) == 1 and got[0]["horizon_days"] == 30
    assert got[0]["data"]["first_touch"]["scenario"] == "base"
    assert store.list_outcomes(horizon_days=30)[0]["thesis_id"] == "TH-1"

    # Price invalidation hit when low breaches level.
    inv_candles = _candles() + [{"date": "2026-11-20", "open": 100, "high": 101, "low": 89, "close": 92}]
    rows_inv = tc.compute_thesis_outcomes([_thesis()], candles_by_ticker={"AAA": inv_candles}, benchmark_candles=_BENCH, as_of="2026-12-05", horizons=(30,))
    assert rows_inv[0]["invalidation_hit"] == 1
    # Non-price invalidation only counts explicit status history inside the horizon.
    nonprice = _thesis(invalidation=[{"condition": "Guidance cut", "kind": "fundamental", "severity": "HARD"}])
    future_hist = dict(nonprice, status_history=[{"to_status": "THESIS_BROKEN", "reason_code": "guidance_cut", "created_at": "2026-12-10T10:00:00"}])
    inner_hist = dict(nonprice, status_history=[{"to_status": "THESIS_BROKEN", "reason_code": "guidance_cut", "created_at": "2026-11-20T10:00:00"}])
    r_future = tc.compute_thesis_outcomes([future_hist], candles_by_ticker={"AAA": _candles()}, benchmark_candles=_BENCH, as_of="2026-12-05", horizons=(30,))[0]
    r_inner = tc.compute_thesis_outcomes([inner_hist], candles_by_ticker={"AAA": _candles()}, benchmark_candles=_BENCH, as_of="2026-12-05", horizons=(30,))[0]
    assert r_future["invalidation_hit"] is None
    assert r_inner["invalidation_hit"] == 1


def test_scenario_calibration_ev_ic_net_expectancy_and_gate(monkeypatch):
    outcomes = []
    for i in range(30):
        real = "bear" if i < 6 else ("base" if i < 24 else "bull")
        outcomes.append({
            "thesis_id": f"T{i:02d}", "horizon_days": 30, "matured_at": "2026-12-01",
            "entry_px": 100.0, "exit_px": 100.0 + (i - 10) * 0.5,
            "stock_ret_pct": (i - 10) * 0.5, "benchmark_ret_pct": 1.0,
            "excess_ret_pct": (i - 10) * 0.5 - 1.0,
            "realized_scenario": real, "scenario_hit": 1,
            "data": {"scenario_probs_pct": {"bear": 20.0, "base": 60.0, "bull": 20.0},
                     "benchmark_basis": {"is_tri": False}, "errors": []},
            "data_json": "{}",
        })
    sc = tc.compute_scenario_calibration(outcomes, min_matured=30)
    assert sc["status"] == "OK" and sc["n_theses"] == 30
    assert sc["brier"] is not None and sc["brier_baseline"] is not None
    assert sc["brier"] < sc["brier_baseline"]
    assert sc["ece"] is not None and sc["ece"] <= 0.1
    assert sc["reliability"]
    assert tc.compute_scenario_calibration(outcomes[:29], min_matured=30)["status"] == "INSUFFICIENT"
    # 30 rows with declared probabilities on only 2 theses must not pass the sample gate.
    thin_probs = [dict(o) for o in outcomes]
    for o in thin_probs[2:]:
        o["data"] = {"scenario_probs_pct": {}, "errors": []}
    sc_thin = tc.compute_scenario_calibration(thin_probs, min_matured=30)
    assert sc_thin["status"] == "INSUFFICIENT" and sc_thin["n_theses_with_probs"] == 2
    # Unanchored rows are excluded, not scored as all-negative.
    unanchored_rows = [dict(o, realized_scenario="UNANCHORED") for o in outcomes[:5]]
    sc_un = tc.compute_scenario_calibration(unanchored_rows, min_matured=5)
    assert sc_un["status"] == "INSUFFICIENT" and sc_un["n_unanchored"] == 5

    evs = {o["thesis_id"]: {"ev_excess_pct": float(i), "ev_per_unit_risk": float(i) / 10.0, "conviction_score": 5 + (i % 5)} for i, o in enumerate(outcomes)}
    # Make EV correlate with excess for rank IC test.
    for i, o in enumerate(outcomes):
        evs[o["thesis_id"]]["ev_excess_pct"] = o["excess_ret_pct"] * 2.0
    ev_ic = tc.compute_ev_ic(outcomes, evs)
    assert ev_ic["status"] == "OK" and ev_ic["n"] == 30
    assert ev_ic["ev_rank_ic"] == pytest.approx(1.0, abs=1e-6)
    assert ev_ic["quantiles"] and ev_ic["top_minus_bottom_pct"] is not None
    assert ev_ic["top_minus_bottom_pct"] > 0
    assert tc.compute_ev_ic(outcomes[:5], evs)["status"] == "INSUFFICIENT"
    # Multi-horizon duplicate rows must not inflate sample counts or EV IC.
    dup_horizon = outcomes + [dict(o, horizon_days=90) for o in outcomes]
    ev_dup = tc.compute_ev_ic(dup_horizon, evs)
    assert ev_dup["n"] == 30
    net_dup = tc.compute_net_expectancy_after_costs(dup_horizon)
    assert net_dup["n"] == 30 and net_dup["status"] == "OK"
    assert net_dup["horizon_days"] == 30
    ev_mixed = tc.compute_ev_ic(outcomes[:5] + [dict(o, horizon_days=90) for o in outcomes[:25]], evs)
    assert ev_mixed["n"] == 5 and ev_mixed["status"] == "INSUFFICIENT"

    # Net expectancy subtracts realistic statutory costs at configured notional (not qty=1).
    o = outcomes[-1]
    net = tc.compute_net_expectancy_after_costs([o])
    qty = config.CALIBRATION_COST_NOTIONAL_INR / o["entry_px"]
    expected_cost = costs.round_trip_cost_pct(o["entry_px"], o["exit_px"], qty, exchange="NSE")
    assert expected_cost < 1.0  # realistic delivery cost %, not fixed-DP dominated
    assert net["gross_expectancy_pct"] == pytest.approx(o["stock_ret_pct"])
    assert net["net_expectancy_after_costs_pct"] == pytest.approx(o["stock_ret_pct"] - expected_cost, abs=1e-4)
    assert net["net_expectancy_after_costs_pct"] > 0
    assert net["status"] == "INSUFFICIENT"  # n=1 below min sample
    assert net["cost_basis_note"]
    # Thin gross edge goes negative after realistic costs.
    thin = dict(o, stock_ret_pct=0.05, exit_px=o["entry_px"] * 1.0005)
    thin_net = tc.compute_net_expectancy_after_costs([thin])
    assert thin_net["net_expectancy_after_costs_pct"] < 0

    cal = {
        "status": "CALIBRATED", "n_matured_theses": 100, "errors": [],
        "scenario_calibration": {"status": "OK", "brier": 0.1, "brier_baseline": 0.2, "ece": 0.05},
        "probability_map": {
            "bear": {"empirical_pct": 20.0}, "base": {"empirical_pct": 60.0}, "bull": {"empirical_pct": 20.0},
        },
    }
    score = {"ev_ic": {"status": "OK", "ev_rank_ic": 0.25}, "net_expectancy_after_costs_pct": 2.0}
    gate = tc.compute_thesis_paper_gate(cal, score)
    assert gate["status"] == "PROMOTABLE" and gate["paper_only"] is False
    assert gate["criteria"]["brier_beats_base"] and gate["criteria"]["ece_le_0_1"]
    assert gate["criteria"]["ev_rank_ic_positive"] and gate["criteria"]["net_expectancy_after_costs_positive"]

    cal30 = dict(cal, n_matured_theses=30)
    g30 = tc.compute_thesis_paper_gate(cal30, score)
    assert g30["status"] == "PAPER_ONLY" and g30["promotion_candidate"] is True
    assert any("FULL_TARGET_NOT_MET" in r for r in g30["blocking_reasons"])
    g0 = tc.compute_thesis_paper_gate({"status": "PRIOR_ONLY", "n_matured_theses": 0, "errors": [], "scenario_calibration": {}}, {"ev_ic": {}})
    assert g0["status"] == "PAPER_ONLY" and g0["matured"] == 0 and g0["blocking_reasons"]
    g_bad = tc.compute_thesis_paper_gate(cal, {"ev_ic": {"status": "OK", "ev_rank_ic": -0.1}, "net_expectancy_after_costs_pct": -1.0})
    assert g_bad["status"] == "PAPER_ONLY" and not g_bad["criteria"]["ev_rank_ic_positive"]
    assert not g_bad["criteria"]["net_expectancy_after_costs_positive"]
    monkeypatch.setattr(config, "ENABLE_EV_SIZING", True)
    warn = tc.compute_thesis_paper_gate(cal30, score)
    assert "CONFIG_PRECEDES_GATE" in warn["config_precedence_warning"]


def test_adjust_probabilities_bayesian_shrink_and_calibration_io(tmp_path: Path, monkeypatch):
    scenarios = _thesis()["scenarios"]
    cal = {
        "schema_version": 1, "status": "CALIBRATED", "n_matured_theses": 100, "stale": False,
        "horizon_days": 30, "generated_at": "2026-12-29T10:00:00",
        "probability_map": {
            "bear": {"empirical_pct": 20.0}, "base": {"empirical_pct": 60.0}, "bull": {"empirical_pct": 20.0},
        },
    }
    monkeypatch.setattr(config, "ENABLE_CALIBRATED_PROBABILITIES", False)
    same, meta = tc.adjust_probabilities(scenarios, cal)
    assert [s["probability"] for s in same] == [25.0, 50.0, 25.0]
    assert meta["applied"] is False and meta["reason"] == "DISABLED"
    monkeypatch.setattr(config, "ENABLE_CALIBRATED_PROBABILITIES", True)
    adj, meta = tc.adjust_probabilities(scenarios, cal)
    assert meta["applied"] is True and meta["calibration_status"] == "CALIBRATED"
    probs = {s["name"]: s["probability"] for s in adj}
    assert sum(probs.values()) == pytest.approx(100.0, abs=0.01)
    w = 100.0 / (100.0 + config.CALIBRATION_PRIOR_WEIGHT)
    assert probs["bear"] == pytest.approx(round(100.0 * (w * 0.20 + (1 - w) * 0.25), 2), abs=0.1)
    assert probs["base"] == pytest.approx(round(100.0 * (w * 0.60 + (1 - w) * 0.50), 2), abs=0.1)
    assert probs["bull"] == pytest.approx(probs["bear"], abs=0.05)
    # Stale/PRIOR_ONLY/horizon mismatch never adjust.
    for bad_cal, reason in (
        (dict(cal, stale=True), "STALE"),
        (dict(cal, status="PRIOR_ONLY"), "PRIOR_ONLY"),
        (dict(cal, horizon_days=90), "HORIZON_MISMATCH"),
    ):
        res, m = tc.adjust_probabilities(scenarios, bad_cal)
        assert [s["probability"] for s in res] == [25.0, 50.0, 25.0] and m["applied"] is False
    # Non-standard scenario names are preserved (normalized only); targets untouched.
    custom = scenarios + [{"name": "fat_tail", "probability": 10.0, "target": 80.0}]
    adj_custom, _ = tc.adjust_probabilities(custom, cal)
    assert any(s["name"] == "fat_tail" for s in adj_custom)
    assert {s["name"]: s["target"] for s in adj_custom}["bull"] == 130.0

    # Post-normalization deltas stay within max_shift and non-standard stays untouched.
    zero_cal = dict(cal, n_matured_theses=200, probability_map={
        "bear": {"empirical_pct": 0.0}, "base": {"empirical_pct": 0.0}, "bull": {"empirical_pct": 0.0},
    })
    zero_adj, zero_meta = tc.adjust_probabilities(scenarios, zero_cal)
    zero_probs = {s["name"]: s["probability"] for s in zero_adj}
    assert sum(zero_probs.values()) == pytest.approx(100.0, abs=0.05)
    assert abs(zero_probs["bear"] - 25.0) <= 25.0 + 0.02
    assert abs(zero_probs["base"] - 50.0) <= 25.0 + 0.02
    assert abs(zero_probs["bull"] - 25.0) <= 25.0 + 0.02

    # Calibration IO honesty + atomic.
    missing = tmp_path / "missing_cal.json"
    d = tc.load_calibration(missing)
    assert d["status"] == "PRIOR_ONLY" and d["errors"] == []
    cal_path = tmp_path / "calibration.json"
    saved = tc.save_calibration(cal, path=cal_path)
    assert saved["status"] == "CALIBRATED" and cal_path.is_file()
    assert not cal_path.with_name("calibration.json.tmp").exists()
    loaded = tc.load_calibration(cal_path)
    assert loaded["status"] == "CALIBRATED" and loaded["errors"] == []
    # Missing schema/generated_at fails safe to PRIOR_ONLY.
    cal_path.write_text(json.dumps({"status": "CALIBRATED"}), encoding="utf-8")
    unsafe = tc.load_calibration(cal_path)
    assert unsafe["status"] == "PRIOR_ONLY" and unsafe["errors"]
    bad = tmp_path / "bad_cal.json"
    bad.write_text("{bad", encoding="utf-8")
    bd = tc.load_calibration(bad)
    assert bd["status"] == "PRIOR_ONLY" and any("calibration.json" in e for e in bd["errors"])


def test_build_calibration_payload_no_false_empirical_or_wrong_horizon():
    # A 90d row alone must not count as a 30d matured thesis or fabricate 0% frequencies.
    payload = tc.build_calibration_payload(
        scorecard={
            "n_matured_theses": 0, "maturity": {"matured_theses_30d": 0},
            "scenario_calibration": {"status": "INSUFFICIENT"}, "errors": [],
        },
        matured_rows=[{"thesis_id": "T1", "horizon_days": 90, "matured_at": "2026-12-01",
                       "stock_ret_pct": 5.0, "excess_ret_pct": 2.0, "data": {"scenario_probs_pct": {"base": 100}}}],
    )
    assert payload["n_matured_theses"] == 0 and payload["status"] == "PRIOR_ONLY"
    assert all(pm["empirical_pct"] is None for pm in payload["probability_map"].values())
    # Calibrated probability quality but unconfirmed EV/net still carries warning and PAPER_ONLY gate.
    payload2 = tc.build_calibration_payload(
        scorecard={
            "n_matured_theses": 100,
            "scenario_calibration": {
                "status": "OK", "n_theses": 100, "n_theses_with_probs": 100, "n_pairs": 300,
                "brier": 0.1, "brier_baseline": 0.2, "brier_skill_score": 0.5, "ece": 0.05,
                "counts_realized": {"bear": 20, "base": 60, "bull": 20}, "reliability": [],
            },
            "ev_ic": {"status": "INSUFFICIENT", "ev_rank_ic": None},
            "net_expectancy": {"status": "INSUFFICIENT", "net_expectancy_after_costs_pct": None},
            "errors": [],
        },
    )
    assert payload2["status"] == "CALIBRATED"
    assert any("CALIBRATED_BUT_EV_OR_NET_NOT_CONFIRMED" in w for w in payload2["warnings"])
    assert payload2["paper_gate"]["status"] == "PAPER_ONLY"


def test_rule_attribution_and_event_reliability_with_injected_forward_returns():
    def fwd(ticker, start_date, days):
        # TCS positive, others negative; deterministic by date/ticker.
        return {"stock_ret_pct": 5.0 if ticker == "TCS" else -5.0,
                "benchmark_ret_pct": 1.0, "excess_ret_pct": 4.0 if ticker == "TCS" else -6.0}

    events = [
        {"ticker": "TCS", "event_date": "2026-11-05", "event_type": "THESIS_ACTION_TRIM", "thesis_id": "T1", "rule_key": "plan_tp1", "detail_key": "d1"},
        {"ticker": "TCS", "event_date": "2026-11-05", "event_type": "THESIS_ACTION_TRIM", "thesis_id": "T2", "rule_key": "plan_tp1", "detail_key": "d2"},
        {"ticker": "TCS", "event_date": "2026-11-05", "event_type": "THESIS_ACTION_EXIT", "thesis_id": "T3", "rule_key": "hard_stop", "detail_key": "d3"},
        {"ticker": "TCS", "event_date": "2026-11-07", "event_type": "USER_TRIM", "thesis_id": "T1", "rule_key": "plan_tp1", "detail_key": "exec1"},
        {"ticker": "TCS", "event_date": "2026-11-08", "event_type": "THESIS_OVERRIDE", "thesis_id": "T2", "rule_key": "user_override", "detail_key": "ov1"},
        {"ticker": "TCS", "event_date": "2026-11-08", "event_type": "THESIS_ACTION_EXIT", "thesis_id": "T2", "rule_key": "hard_stop", "detail_key": "d2b"},
        {"ticker": "TCS", "event_date": "2026-11-08", "event_type": "THESIS_ACTION_EXIT", "thesis_id": "T4", "rule_key": "hard_stop", "detail_key": "d4"},
        {"ticker": "TCS", "event_date": "2026-11-08", "event_type": "THESIS_ACTION_EXIT", "thesis_id": "T5", "rule_key": "hard_stop", "detail_key": "d5"},
        {"ticker": "TCS", "event_date": "2026-11-08", "event_type": "THESIS_ACTION_EXIT", "thesis_id": "T6", "rule_key": "hard_stop", "detail_key": "d6"},
    ]
    ra = tc.compute_rule_attribution(events, [], [], fwd, min_n=2)
    assert ra["status"] in ("OK", "INSUFFICIENT")
    rules = {r["rule_key"]: r for r in ra["by_rule"]}
    assert "plan_tp1" in rules and rules["plan_tp1"]["triggers"] == 2
    assert rules["plan_tp1"]["executions"] == 1 and rules["plan_tp1"]["execution_rate_pct"] == pytest.approx(50.0)
    assert rules["plan_tp1"]["forward_excess_mean_pct"] == pytest.approx(4.0)
    assert rules["hard_stop"]["protective"] is True
    assert ra["user_override"]["override_count"] == 1
    # A trade BEFORE the suggestion is not execution; a fill AFTER is counted.
    pre_events = [
        {"ticker": "TCS", "event_date": "2026-11-05", "event_type": "THESIS_ACTION_TRIM", "thesis_id": "T1", "rule_key": "plan_tp1", "detail_key": "d1"},
        {"ticker": "TCS", "event_date": "2026-11-01", "event_type": "USER_TRIM", "thesis_id": "T1", "rule_key": "plan_tp1", "detail_key": "pre"},
        {"ticker": "TCS", "event_date": "2026-11-02", "event_type": "THESIS_ACTION_TRIM", "thesis_id": "T2", "rule_key": "plan_tp2", "detail_key": "d2"},
    ]
    pre_fills = [{"fill_id": "f1", "thesis_id": "T2", "ticker": "TCS", "trade_date": "2026-11-04", "side": "SELL"}]
    ra2 = tc.compute_rule_attribution(pre_events, pre_fills, [], fwd, min_n=1)
    rules2 = {r["rule_key"]: r for r in ra2["by_rule"]}
    assert rules2["plan_tp1"]["executions"] == 0
    assert rules2["plan_tp2"]["executions"] == 1
    assert ra2["totals"]["fills"] == 1

    evs = [
        {"ticker": "TCS", "source": "nse_filing", "event_type": "results", "polarity": "positive",
         "event_date": "2026-11-06", "verified": True, "extraction_method": "parser",
         "source_reliability": 0.95, "materiality_score": 0.5},
        {"ticker": "TCS", "source": "nse_filing", "event_type": "results", "polarity": "positive",
         "event_date": "2026-11-07", "verified": True, "extraction_method": "parser",
         "source_reliability": 0.95, "materiality_score": 0.5},
        {"ticker": "TCS", "source": "nse_filing", "event_type": "results", "polarity": "positive",
         "event_date": "2026-11-08", "verified": True, "extraction_method": "parser",
         "source_reliability": 0.95, "materiality_score": 0.5},
        {"ticker": "INFY", "source": "concall", "event_type": "guidance", "polarity": "negative",
         "event_date": "2026-11-06", "verified": True, "extraction_method": "parser",
         "source_reliability": 0.8, "materiality_score": 0.4},
        {"ticker": "INFY", "source": "concall", "event_type": "guidance", "polarity": "negative",
         "event_date": "2026-11-07", "verified": True, "extraction_method": "parser",
         "source_reliability": 0.8, "materiality_score": 0.4},
        {"ticker": "INFY", "source": "concall", "event_type": "guidance", "polarity": "negative",
         "event_date": "2026-11-08", "verified": True, "extraction_method": "parser",
         "source_reliability": 0.8, "materiality_score": 0.4},
    ]
    rel = tc.compute_event_reliability(evs, fwd, min_forward_n=2)
    assert rel["status"] == "OK" and rel["groups"]
    pos = next(g for g in rel["groups"] if g["polarity"] == "positive")
    neg = next(g for g in rel["groups"] if g["polarity"] == "negative")
    assert pos["direction_consistency_pct"] == 100.0 and neg["direction_consistency_pct"] == 100.0
    assert pos["forward_n"] == 3 and pos["status"] == "OK"


def test_thesis_review_offline_cli_writes_outcomes_calibration_and_report(tmp_path: Path):
    import thesis_review

    db = tmp_path / "journal.db"
    cal = tmp_path / "calibration.json"
    store = ThesisStore(db)
    tid = store.create_thesis(_thesis())["thesis_id"]
    calls = []

    def fake_fetch(ticker):
        calls.append(ticker)
        if str(ticker).upper() == "NIFTY500":
            return _BENCH, "ok"
        return _candles(), "ok"

    res = thesis_review.run_thesis_review(
        [30], as_of="2026-12-05", journal_db=db, calibration_path=cal,
        fetch_candles=fake_fetch, pool=False, theses=True, save=True,
    )
    assert res["status"] in ("ok", "partial")
    assert res["theses"]["matured"] >= 1 and res["theses"]["written"] >= 1
    assert res["calibration_status"] == "PRIOR_ONLY"
    assert res["paper_gate"]["status"] == "PAPER_ONLY"
    assert cal.is_file() and res["report_path"] and Path(res["report_path"]).is_file()
    saved = json.loads(cal.read_text(encoding="utf-8"))
    assert saved["status"] == "PRIOR_ONLY" and saved["n_matured_theses"] == 1
    outcomes = store.get_outcomes_for_thesis(tid)
    assert len(outcomes) == 1 and outcomes[0]["horizon_days"] == 30
    # Rerun is idempotent for outcomes.
    res2 = thesis_review.run_thesis_review(
        [30], as_of="2026-12-05", journal_db=db, calibration_path=cal,
        fetch_candles=fake_fetch, pool=False, theses=True, save=False,
    )
    assert len(store.get_outcomes_for_thesis(tid)) == 1
    assert res2["calibration_status"] == "PRIOR_ONLY"
    assert res2["calibration_saved"] is False
    assert "NIFTY500" in calls and "AAA" in calls


def test_thesis_review_offline_preserves_ok_outcomes_and_no_save_writes_nothing(tmp_path: Path):
    import sqlite3

    import thesis_review

    db = tmp_path / "journal.db"
    cal = tmp_path / "calibration.json"
    store = ThesisStore(db)
    tid = store.create_thesis(_thesis())["thesis_id"]
    ok_outcome = {
        "thesis_id": tid, "horizon_days": 30, "matured_at": "2026-12-01",
        "entry_px": 100.0, "exit_px": 110.0, "stock_ret_pct": 10.0,
        "benchmark_ret_pct": 2.0, "excess_ret_pct": 8.0,
        "realized_scenario": "base", "scenario_hit": 1, "kpi_hit_pct": 50.0,
        "invalidation_hit": 0, "max_adverse_excursion_pct": -2.0, "max_favorable_excursion_pct": 9.0,
        "data": {"scenario_probs_pct": {"bear": 25.0, "base": 50.0, "bull": 25.0},
                 "first_touch": {"scenario": "base"}, "errors": []},
        "status": "OK",
    }
    assert store.upsert_outcome(ok_outcome)["inserted"] == 1

    # Offline/failed fetch must NOT clobber the stored OK outcome with null rows.
    res = thesis_review.run_thesis_review(
        [30], as_of="2026-12-05", journal_db=db, calibration_path=cal,
        offline=True, pool=False, theses=True, save=True,
    )
    outcomes = store.get_outcomes_for_thesis(tid)
    assert len(outcomes) == 1 and outcomes[0]["excess_ret_pct"] == pytest.approx(8.0)
    assert res["theses"]["failed_by_status"].get("NO_PRICE", 0) >= 1
    assert res["saved"] is True and cal.is_file()
    saved_doc = json.loads(cal.read_text(encoding="utf-8"))
    assert saved_doc["n_matured_theses"] == 1 and saved_doc["status"] == "PRIOR_ONLY"

    # --no-save equivalent must not write outcomes/calibration/report or create outcome tables.
    db2 = tmp_path / "journal2.db"
    store2 = ThesisStore(db2)
    tid2 = store2.create_thesis(_thesis())["thesis_id"]
    cal2 = tmp_path / "cal2.json"
    before_tables = {r[0] for r in sqlite3.connect(db2).execute("SELECT name FROM sqlite_master WHERE type='table'")}
    res_ns = thesis_review.run_thesis_review(
        [30], as_of="2026-12-05", journal_db=db2, calibration_path=cal2,
        fetch_candles=lambda tk: ([], "no_token"), pool=True, theses=True, save=False,
    )
    after_tables = {r[0] for r in sqlite3.connect(db2).execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert before_tables == after_tables
    assert not cal2.exists() and res_ns["report_path"] == ""
    assert store2.get_outcomes_for_thesis(tid2) == []
