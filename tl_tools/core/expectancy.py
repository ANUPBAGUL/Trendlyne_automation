"""Deterministic probabilistic EV, fractional-Kelly sizing cap, liquidity cap & action policy.

Zero LLM tokens, no look-ahead, long-only/no leverage. EV sizing is shadow-only by default
(`enable_ev_sizing=False` / `decision_policy="legacy"`); it may only reduce or block size.
"""

from __future__ import annotations

import math
from typing import Any

import config
from tl_tools.core import costs
from tl_tools.core.thesis import normalize_scenario_probabilities

_HORIZON_DAYS = {
    "swing_1w": 10,
    "positional_1m": 30,
    "long_term": 180,
    "auto": 90,
}


def _num(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def _config_float(name: str, default: float) -> float:
    v = _num(getattr(config, name, None))
    return float(v) if v is not None else float(default)


def compute_scenario_ev(
    scenarios: list[Any],
    *,
    ltp: float | None,
    horizon_days: int = 90,
    benchmark_expected_return_pct: float | None = None,
    portfolio_expected_return_pct: float | None = None,
    risk_free_rate_pct: float | None = None,
    verification_status: str = "FALLBACK",
    coverage_pct: float | None = None,
    freshness_days: float | None = None,
    calibration_status: str = "PRIOR_ONLY",
) -> dict[str, Any]:
    """Compute probability-weighted EV % and EV over a labeled deterministic hurdle."""
    norm_scenarios, prob_meta = normalize_scenario_probabilities(scenarios or [])
    ltp_f = _num(ltp)
    issues: list[str] = []
    h_days = int(horizon_days) if _num(horizon_days) is not None else 0
    if ltp_f is None or ltp_f <= 0:
        issues.append("invalid_ltp")
    if h_days <= 0:
        issues.append("invalid_horizon")

    returns: list[float] = []
    valid_scenarios: list[dict[str, Any]] = []
    for sc in norm_scenarios:
        tgt = _num(sc.get("target"))
        if tgt is None or tgt <= 0 or ltp_f is None or ltp_f <= 0:
            sc_out = dict(sc)
            sc_out["return_pct"] = None
            valid_scenarios.append(sc_out)
            continue
        if tgt > ltp_f * 3.5:
            issues.append(f"target_unsane:{sc.get('name', '?')}")
            sc_out = dict(sc)
            sc_out["return_pct"] = None
            sc_out["target_unsane"] = True
            valid_scenarios.append(sc_out)
            continue
        r = ((tgt - ltp_f) / ltp_f) * 100.0
        sc_out = dict(sc)
        sc_out["return_pct"] = round(r, 4)
        sc_out["target"] = round(tgt, 2)
        valid_scenarios.append(sc_out)
        returns.append(r)

    base_incomplete = {
        "status": "INCOMPLETE",
        "issues": issues,
        "ltp": ltp_f,
        "horizon_days": h_days,
        "scenarios": valid_scenarios,
        "probability_meta": prob_meta,
        "ev_return_pct": None,
        "ev_excess_pct": None,
        "hurdle_pct": None,
        "hurdle_basis": "",
        "coverage_pct": _num(coverage_pct),
        "upside_pct": None,
        "downside_pct": None,
        "weighted_downside_pct": None,
        "ev_per_unit_risk": None,
        "reward_risk_ratio": None,
        "prob_loss": None,
        "confidence": "LOW",
        "confidence_score": 0.0,
        "confidence_components": {},
        "verification_status": str(verification_status or "FALLBACK").upper(),
        "calibration_status": str(calibration_status or "PRIOR_ONLY").upper(),
    }
    valid_targets = [s for s in valid_scenarios if _num(s.get("target")) is not None and (_num(s.get("return_pct")) is not None)]
    if len(valid_targets) < 2:
        issues.append("fewer_than_2_targets")
        base_incomplete["issues"] = list(dict.fromkeys(issues))
        return base_incomplete
    by_name = {str(s.get("name") or "").strip().lower(): _num(s.get("target")) for s in valid_targets}
    base_t, bull_t = by_name.get("base"), by_name.get("bull")
    if (
        ltp_f is not None
        and base_t is not None
        and bull_t is not None
        and abs(bull_t - base_t) <= max(0.05, ltp_f * 0.005)
    ):
        issues.append("degenerate_bull_base_spread")
    if issues:
        base_incomplete["issues"] = list(dict.fromkeys(issues))
        return base_incomplete

    # Normalized probabilities as fractions for valid scenarios only (should sum to ~1)
    prob_total = sum((_num(s.get("probability")) or 0.0) for s in valid_targets)
    if prob_total <= 0:
        prob_total = 100.0
    weights = [(_num(s.get("probability")) or 0.0) / prob_total for s in valid_targets]
    rets = [float(_num(s.get("return_pct")) or 0.0) for s in valid_targets]
    ev_return = sum(w * r for w, r in zip(weights, rets))
    probs = [w * 100.0 for w in weights]

    # Deterministic hurdle: portfolio expected > benchmark expected > risk-free prorated
    port_ann = _num(portfolio_expected_return_pct)
    bench_ann = _num(benchmark_expected_return_pct)
    if bench_ann is None:
        bench_ann = _num(getattr(config, "BENCHMARK_EXPECTED_RETURN_PCT", None))
    rf_ann = _num(risk_free_rate_pct)
    if rf_ann is None:
        rf_ann = _num(getattr(config, "RISK_FREE_RATE_PCT", None))
    if rf_ann is None:
        rf_ann = 6.5
    prorate = h_days / 365.0
    if port_ann is not None:
        hurdle = port_ann * prorate
        hurdle_basis = "portfolio_expected_return_prorated"
    elif bench_ann is not None:
        hurdle = bench_ann * prorate
        hurdle_basis = "benchmark_expected_return_prorated"
    else:
        hurdle = rf_ann * prorate
        hurdle_basis = "risk_free_prorated"
    ev_excess = ev_return - hurdle

    upside = max(rets)
    downside = min(rets)
    weighted_down = sum(w * min(r, 0.0) for w, r in zip(weights, rets))
    prob_loss = sum(w for w, r in zip(weights, rets) if r < 0.0)
    ev_per_unit_risk = (ev_excess / abs(downside)) if downside < -1e-9 else None
    reward_risk = (upside / abs(downside)) if downside < -1e-9 else None

    # Confidence = explicit product of coverage x verification x freshness x calibration x dispersion
    cov = _num(coverage_pct)
    cov_score = _clamp(cov / 100.0, 0.0, 1.0) if cov is not None else 0.5
    ver_u = str(verification_status or "FALLBACK").upper()
    ver_score = {"VERIFIED": 1.0, "FLAGGED": 0.5, "FALLBACK": 0.3}.get(ver_u, 0.4)
    fresh_d = _num(freshness_days)
    if fresh_d is None:
        fresh_score = 0.5
    elif fresh_d <= 7:
        fresh_score = 1.0
    elif fresh_d <= 30:
        fresh_score = 0.8
    elif fresh_d <= 90:
        fresh_score = 0.6
    elif fresh_d <= 180:
        fresh_score = 0.4
    else:
        fresh_score = 0.2
    cal_u = str(calibration_status or "PRIOR_ONLY").upper()
    cal_score = 1.0 if cal_u == "CALIBRATED" else (0.5 if cal_u in ("PRIOR_ONLY", "PRIOR") else 0.4)
    variance = sum(w * ((r - ev_return) ** 2) for w, r in zip(weights, rets))
    dispersion = math.sqrt(max(0.0, variance))
    dispersion_score = _clamp(1.0 - dispersion / 60.0, 0.2, 1.0)
    conf_score = round(cov_score * ver_score * fresh_score * cal_score * dispersion_score, 3)
    conf_label = "HIGH" if conf_score >= 0.42 else ("MEDIUM" if conf_score >= 0.20 else "LOW")

    return {
        "status": "OK",
        "issues": [],
        "ltp": round(ltp_f, 2),
        "horizon_days": h_days,
        "scenarios": valid_scenarios,
        "probability_meta": prob_meta,
        "ev_return_pct": round(ev_return, 4),
        "ev_excess_pct": round(ev_excess, 4),
        "hurdle_pct": round(hurdle, 4),
        "hurdle_basis": hurdle_basis,
        "coverage_pct": round(cov, 2) if cov is not None else None,
        "hurdle_inputs": {
            "portfolio_expected_return_pct": port_ann,
            "benchmark_expected_return_pct": bench_ann,
            "risk_free_rate_pct": rf_ann,
        },
        "upside_pct": round(upside, 4),
        "downside_pct": round(downside, 4),
        "weighted_downside_pct": round(weighted_down, 4),
        "ev_per_unit_risk": round(ev_per_unit_risk, 4) if ev_per_unit_risk is not None else None,
        "reward_risk_ratio": round(reward_risk, 4) if reward_risk is not None else None,
        "prob_loss": round(prob_loss, 4),
        "confidence": conf_label,
        "confidence_score": conf_score,
        "confidence_components": {
            "coverage": round(cov_score, 3),
            "verification": ver_score,
            "freshness": fresh_score,
            "calibration": cal_score,
            "dispersion": round(dispersion_score, 3),
            "dispersion_pct": round(dispersion, 3),
        },
        "verification_status": ver_u,
        "calibration_status": cal_u,
        "probabilities_pct": [round(p, 2) for p in probs],
    }


def fractional_kelly_fraction(
    scenarios: list[Any],
    ltp: float | None,
    *,
    fraction: float = 0.25,
    max_lookup: float = 0.5,
    gap_stop_multiplier: float = 1.25,
) -> dict[str, Any]:
    """Long-only Kelly grid maximizing sum p*log(1+f*r) with 1.25x bear gap-through-stop."""
    norm_scenarios, prob_meta = normalize_scenario_probabilities(scenarios or [])
    ltp_f = _num(ltp)
    frac = _clamp(_num(fraction) if _num(fraction) is not None else 0.25, 0.0, 1.0)
    max_f = _clamp(_num(max_lookup) if _num(max_lookup) is not None else 0.5, 0.0, 1.0)
    gap_mult = _clamp(_num(gap_stop_multiplier) if _num(gap_stop_multiplier) is not None else 1.25, 1.0, 2.0)
    base = {
        "status": "INCOMPLETE",
        "reason": "",
        "ltp": ltp_f,
        "full_kelly": None,
        "fractional_kelly": None,
        "cap_weight": None,
        "fractional_kelly_pct": None,
        "fraction": frac,
        "max_lookup": max_f,
        "gap_stop_multiplier": gap_mult,
        "bear_drawdown_used_pct": None,
        "grid_step": 0.01,
        "scenarios_used": [],
        "expected_log_utility": None,
        "probability_meta": prob_meta,
    }
    if ltp_f is None or ltp_f <= 0:
        base["reason"] = "invalid_ltp"
        return base
    valid: list[dict[str, Any]] = []
    for sc in norm_scenarios:
        tgt = _num(sc.get("target"))
        if tgt is None or tgt <= 0:
            continue
        r_pct = ((tgt - ltp_f) / ltp_f) * 100.0
        valid.append({**sc, "return_pct": round(r_pct, 4)})
    if len(valid) < 2:
        base["reason"] = "fewer_than_2_targets"
        return base
    prob_total = sum((_num(s.get("probability")) or 0.0) for s in valid)
    if prob_total <= 0:
        base["reason"] = "missing_probabilities"
        return base
    weights = [(_num(s.get("probability")) or 0.0) / prob_total for s in valid]
    bear_idx = None
    for i, s in enumerate(valid):
        if "bear" in str(s.get("name") or "").strip().lower():
            bear_idx = i
            break
    if bear_idx is None:
        bear_idx = min(range(len(valid)), key=lambda i: float(valid[i]["return_pct"]))

    used: list[dict[str, Any]] = []
    eff_returns: list[float] = []
    for i, (s, w) in enumerate(zip(valid, weights)):
        r_frac = float(s["return_pct"]) / 100.0
        eff = r_frac
        if i == bear_idx and r_frac < 0:
            eff = r_frac * gap_mult
        eff_returns.append(eff)
        used.append(
            {
                "name": str(s.get("name") or ""),
                "probability_pct": round(w * 100.0, 2),
                "return_pct": round(r_frac * 100.0, 4),
                "effective_return_pct": round(eff * 100.0, 4),
                "gap_stop_applied": bool(i == bear_idx and r_frac < 0),
            }
        )
    bear_used = used[bear_idx]["effective_return_pct"] if 0 <= bear_idx < len(used) else None
    base["bear_drawdown_used_pct"] = bear_used
    if max_f <= 0:
        base["status"] = "NO_POSITIVE_EDGE"
        base["reason"] = "max_lookup_zero"
        base["full_kelly"] = 0.0
        base["fractional_kelly"] = 0.0
        base["cap_weight"] = 0.0
        base["fractional_kelly_pct"] = 0.0
        base["scenarios_used"] = used
        return base

    # Discrete deterministic grid from 0.01..max_f inclusive
    grid: list[float] = []
    steps = int(round(max_f / 0.01))
    for k in range(1, steps + 1):
        f = min(max_f, round(k * 0.01, 4))
        if f > 0 and (not grid or f > grid[-1] + 1e-12):
            grid.append(f)
    if not grid or grid[-1] < max_f - 1e-9:
        grid.append(round(max_f, 4))

    best_f = 0.0
    best_u = 0.0
    for f in grid:
        ok = True
        utility = 0.0
        for w, r in zip(weights, eff_returns):
            growth = 1.0 + f * r
            if growth <= 1e-9:
                ok = False
                break
            utility += w * math.log(growth)
        if ok and utility > best_u + 1e-12:
            best_u = utility
            best_f = f
    if best_f <= 0.0 or best_u <= 1e-12:
        base.update(
            {
                "status": "NO_POSITIVE_EDGE",
                "reason": "expected_log_utility_non_positive",
                "full_kelly": 0.0,
                "fractional_kelly": 0.0,
                "cap_weight": 0.0,
                "fractional_kelly_pct": 0.0,
                "expected_log_utility": round(best_u, 6),
                "scenarios_used": used,
            }
        )
        return base
    fractional = round(best_f * frac, 4)
    cap_weight = min(fractional, max_f)
    base.update(
        {
            "status": "OK",
            "reason": "positive_growth_optimum",
            "full_kelly": round(best_f, 4),
            "fractional_kelly": fractional,
            "cap_weight": round(cap_weight, 4),
            "fractional_kelly_pct": round(fractional * 100.0, 2),
            "expected_log_utility": round(best_u, 6),
            "scenarios_used": used,
        }
    )
    return base


def compute_liquidity_cap_pct(
    adv_cr: float | None = None,
    *,
    capital_inr: float | None = None,
    adv_inr: float | None = None,
    max_adv_participation_pct: float = 0.05,
) -> dict[str, Any]:
    """Liquidity cap % of portfolio capital using costs.max_position_value_inr (5% ADV default)."""
    out: dict[str, Any] = {
        "status": "UNKNOWN",
        "reason": "",
        "adv_cr": _num(adv_cr),
        "adv_inr": None,
        "max_position_value_inr": None,
        "capital_inr": _num(capital_inr),
        "liquidity_cap_pct": None,
        "max_adv_participation_pct": None,
    }
    adv_inr_f = _num(adv_inr)
    adv_cr_f = _num(adv_cr)
    if adv_inr_f is None and adv_cr_f is not None and adv_cr_f > 0:
        adv_inr_f = adv_cr_f * 1e7
    if adv_inr_f is None or adv_inr_f <= 0:
        out["reason"] = "missing_or_invalid_adv"
        return out
    cap_f = _num(capital_inr)
    if cap_f is None or cap_f <= 0:
        out["reason"] = "missing_portfolio_capital_inr"
        out["adv_inr"] = round(adv_inr_f, 2)
        return out
    participation = _clamp(
        (_num(max_adv_participation_pct) if _num(max_adv_participation_pct) is not None else 0.05),
        0.001,
        0.25,
    )
    model = {**costs.DEFAULT_COST_MODEL, "max_adv_participation_pct": participation}
    max_val = costs.max_position_value_inr(adv_inr_f, model)
    if max_val is None or max_val <= 0:
        out["reason"] = "liquidity_model_incomplete"
        out["adv_inr"] = round(adv_inr_f, 2)
        return out
    cap_pct = (max_val / cap_f) * 100.0
    out.update(
        {
            "status": "OK",
            "reason": "adv_participation_cap",
            "adv_inr": round(adv_inr_f, 2),
            "max_position_value_inr": round(float(max_val), 2),
            "liquidity_cap_pct": round(cap_pct, 2),
            "max_adv_participation_pct": round(participation, 4),
        }
    )
    return out


def build_thesis_ev(
    thesis: dict[str, Any],
    *,
    ltp: float | None = None,
    horizon_days: int | None = None,
    coverage_pct: float | None = None,
    verification_status: str | None = None,
    freshness_days: float | None = None,
    calibration_status: str = "PRIOR_ONLY",
    capital_inr: float | None = None,
    adv_cr: float | None = None,
    adv_inr: float | None = None,
    benchmark_expected_return_pct: float | None = None,
    portfolio_expected_return_pct: float | None = None,
    risk_free_rate_pct: float | None = None,
    kelly_fraction: float | None = None,
) -> dict[str, Any]:
    """Assemble scenario EV + fractional Kelly + liquidity cap bundle for a thesis."""
    t = thesis if isinstance(thesis, dict) else {}
    ltp_v = _num(ltp)
    if ltp_v is None:
        ltp_v = _num(t.get("entry_ltp"))
    h_days = horizon_days
    if h_days is None:
        h_days = _HORIZON_DAYS.get(str(t.get("horizon") or "long_term"), 90)
    ver_u = str(verification_status or t.get("verification_status") or "FALLBACK").upper()
    if coverage_pct is None:
        v = t.get("verification") if isinstance(t.get("verification"), dict) else {}
        coverage_pct = _num(v.get("coverage_pct"))
    frac = kelly_fraction
    if frac is None:
        frac = _config_float("THESIS_KELLY_FRACTION", 0.25)
    scenarios = t.get("scenarios") if isinstance(t.get("scenarios"), list) else []
    ev = compute_scenario_ev(
        scenarios,
        ltp=ltp_v,
        horizon_days=int(h_days),
        benchmark_expected_return_pct=benchmark_expected_return_pct,
        portfolio_expected_return_pct=portfolio_expected_return_pct,
        risk_free_rate_pct=risk_free_rate_pct,
        verification_status=ver_u,
        coverage_pct=coverage_pct,
        freshness_days=freshness_days,
        calibration_status=calibration_status,
    )
    kelly = fractional_kelly_fraction(scenarios, ltp_v, fraction=frac, max_lookup=0.5)
    liq = compute_liquidity_cap_pct(adv_cr=adv_cr, capital_inr=capital_inr, adv_inr=adv_inr)
    if ev.get("status") != "OK" or kelly.get("status") == "INCOMPLETE":
        status = "INCOMPLETE"
    elif kelly.get("status") != "OK":
        status = "NO_POSITIVE_EDGE"
    else:
        status = "OK"
    kelly_pct = kelly.get("fractional_kelly_pct") if kelly.get("status") == "OK" else 0.0
    if kelly_pct is None:
        kelly_pct = 0.0
    return {
        "status": status,
        "ev_return_pct": ev.get("ev_return_pct"),
        "ev_excess_pct": ev.get("ev_excess_pct"),
        "ev_confidence": ev.get("confidence"),
        "ev_confidence_score": ev.get("confidence_score"),
        "ev_per_unit_risk": ev.get("ev_per_unit_risk"),
        "reward_risk_ratio": ev.get("reward_risk_ratio"),
        "hurdle_pct": ev.get("hurdle_pct"),
        "hurdle_basis": ev.get("hurdle_basis"),
        "coverage_pct": ev.get("coverage_pct"),
        "horizon_days": int(h_days),
        "verification_status": ver_u,
        "calibration_status": str(calibration_status or "PRIOR_ONLY").upper(),
        "kelly_status": kelly.get("status"),
        "full_kelly": kelly.get("full_kelly"),
        "fractional_kelly": kelly.get("fractional_kelly"),
        "kelly_cap_weight_pct": round(float(kelly_pct), 2),
        "bear_drawdown_used_pct": kelly.get("bear_drawdown_used_pct"),
        "liquidity_cap_status": liq.get("status"),
        "liquidity_cap_pct": liq.get("liquidity_cap_pct"),
        "max_position_value_inr": liq.get("max_position_value_inr"),
        "ev": ev,
        "kelly": kelly,
        "liquidity": liq,
    }


def select_action_policy(
    policy: str | None,
    *,
    legacy_action: str,
    thesis_ev: dict[str, Any] | None,
    verification_status: str | None = None,
    conviction_score: Any = 0,
    min_conviction_for_action: int = 7,
    hard_gate_blocked: bool = False,
) -> dict[str, Any]:
    """Legacy default; thesis_v1 shadow/logged unless explicitly enabled in config."""
    pol = str(policy or getattr(config, "DECISION_POLICY", "legacy") or "legacy").strip().lower()
    if pol not in ("legacy", "thesis_v1"):
        pol = "legacy"
    reasons: list[str] = []
    legacy_u = str(legacy_action or "NO_ACTION").upper()
    tev = thesis_ev if isinstance(thesis_ev, dict) else {}
    ver_u = str(verification_status or tev.get("verification_status") or "FALLBACK").upper()
    ev_status = str(tev.get("status") or "INCOMPLETE").upper()
    ev_excess = _num(tev.get("ev_excess_pct"))
    ev_ret = _num(tev.get("ev_return_pct"))
    ev_per_risk = _num(tev.get("ev_per_unit_risk"))
    rr = _num(tev.get("reward_risk_ratio"))
    conf = str(tev.get("ev_confidence") or "LOW").upper()
    min_conf = str(getattr(config, "EV_MIN_CONFIDENCE", "MEDIUM") or "MEDIUM").upper()
    conf_rank = {"LOW": 1, "MEDIUM": 2, "HIGH": 3}
    min_ev_risk = _config_float("MIN_EV_PER_UNIT_RISK", 0.15)
    min_cov = _config_float("EV_MIN_COVERAGE_PCT", 60.0)
    cov_cov = _num(tev.get("coverage_pct"))
    min_conv = int(_num(min_conviction_for_action) or 7)
    conv = int(_num(conviction_score) or 0)
    try:
        score = int(float(conviction_score))
    except (TypeError, ValueError):
        score = 0

    qualifies = False
    if hard_gate_blocked:
        reasons.append("hard_gate_blocked")
    if ev_status == "INCOMPLETE" or ev_ret is None or ev_excess is None:
        reasons.append("ev_incomplete")
    elif ev_ret <= 0.0 or ev_excess <= 0.0:
        reasons.append("ev_not_above_hurdle")
    if ver_u != "VERIFIED":
        reasons.append(f"verification_{ver_u.lower()}")
    if conf_rank.get(conf, 0) < conf_rank.get(min_conf, 2):
        reasons.append(f"confidence_{conf.lower()}_below_{min_conf.lower()}")
    if cov_cov is None or cov_cov < min_cov:
        reasons.append(f"coverage_below_{min_cov:g}")
    if ev_per_risk is None:
        reasons.append("missing_ev_per_unit_risk")
    elif ev_per_risk < min_ev_risk:
        reasons.append(f"ev_per_unit_risk_below_{min_ev_risk:g}")
    if rr is None or rr < 1.5:
        reasons.append("reward_risk_below_1.5")
    if score < min_conv:
        reasons.append(f"conviction_below_{min_conv}")
    if not reasons:
        qualifies = True

    if ev_status == "INCOMPLETE" or ev_ret is None:
        thesis_action = "NO_ACTION" if ev_status == "INCOMPLETE" else "TRACK_WAIT_FOR_ENTRY"
    elif ev_excess is not None and ev_excess <= 0.0 or (ev_ret is not None and ev_ret <= 0.0):
        thesis_action = "ALERT_ONLY" if ver_u == "VERIFIED" else "NO_ACTION"
    elif ver_u != "VERIFIED":
        # FLAGGED / FALLBACK can never auto-exceed WATCH
        thesis_action = "TRACK_WAIT_FOR_ENTRY"
    elif qualifies:
        thesis_action = "ADD_TO_WATCHLIST"
    else:
        thesis_action = "TRACK_WAIT_FOR_ENTRY"
    if ev_status == "INCOMPLETE":
        thesis_action = "NO_ACTION"

    if pol == "thesis_v1" and ver_u == "VERIFIED" and not hard_gate_blocked:
        action = thesis_action
    else:
        action = legacy_u
    return {
        "decision_policy": pol,
        "action": action,
        "legacy_action": legacy_u,
        "thesis_v1_action": thesis_action,
        "shadow": pol != "thesis_v1",
        "eligible": qualifies,
        "reasons": reasons,
        "verification_status": ver_u,
    }
