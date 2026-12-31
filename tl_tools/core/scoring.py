"""Zero-token deterministic quant scoring & template trade-plan engine.

Honesty contract:
- Never invents missing metrics or prices (missing signals are excluded and
  weights are re-normalized; coverage_pct reports exactly how much real data scored).
- Every entry_zone, invalidation_price, and trigger_rule is mathematically derived
  from real Upstox/Trendlyne inputs so prose and rules can never drift apart.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any

import config
from tl_tools.core.rules import _to_float

_IST = timezone(timedelta(hours=5, minutes=30))


def compute_partial_exit_plan(entry: float | None, stop: float | None, target: float | None) -> dict[str, Any]:
    """Deterministic R-multiple partial-exit / runner plan from entry/stop/target."""
    e, s, t = _to_float(entry), _to_float(stop), _to_float(target)
    if e is None or s is None or t is None or e <= 0 or s <= 0 or t <= 0 or not (s < e < t):
        return {"tiers": [], "runner": None, "reason": "invalid_levels"}
    risk = e - s
    r_mult = (t - e) / risk if risk > 0 else 0.0
    if r_mult < 1.0:
        return {
            "tiers": [],
            "runner": {"remaining_pct": 100.0, "exit": "target", "trailing": "none"},
            "target_r_multiple": round(r_mult, 2),
            "reason": "target_below_1R",
        }
    if r_mult < 1.5:
        return {
            "tiers": [
                {"level": "TP1", "price": round(e + risk, 2), "at_r": 1.0, "trim_pct": 50.0, "stop_after": round(e, 2)}
            ],
            "runner": {"remaining_pct": 50.0, "exit": "target", "trailing": "BE stop after TP1"},
            "target_r_multiple": round(r_mult, 2),
            "reason": "single_scale_out",
        }
    tp2_r = 2.0 if r_mult >= 2.0 else 1.5
    tp2_px = min(e + tp2_r * risk, t)
    return {
        "tiers": [
            {"level": "TP1", "price": round(e + risk, 2), "at_r": 1.0, "trim_pct": 33.33, "stop_after": round(e, 2)},
            {
                "level": "TP2",
                "price": round(tp2_px, 2),
                "at_r": round((tp2_px - e) / risk, 2),
                "trim_pct": 33.33,
                "stop_after": round(e + risk, 2),
            },
        ],
        "runner": {
            "remaining_pct": 33.34,
            "exit": "target",
            "trailing": "max(TP1, peak_since_entry - 1R) after TP2",
        },
        "target_r_multiple": round(r_mult, 2),
        "reason": "two_stage_scale_out",
    }


def evaluate_entry_discipline(
    bundle: dict[str, Any],
    plan: dict[str, Any],
    *,
    now_ist: datetime | None = None,
) -> dict[str, Any]:
    """Deterministic entry-timing/order-construction guard (LIMIT only, no chasing)."""
    b = bundle if isinstance(bundle, dict) else {}
    p = plan if isinstance(plan, dict) else {}
    snap = b.get("snapshot") or {}
    ut = snap.get("upstox_tech") or {}
    ltp = _to_float(ut.get("ltp") if ut.get("ltp") is not None else snap.get("ltp"))
    rsi = _to_float(ut.get("rsi_14"))
    pct50 = _to_float(ut.get("pct_vs_dma50"))
    ret1w = _to_float(ut.get("ret_1w_pct"))
    atr = _to_float(ut.get("atr_14_pct"))
    now = now_ist or datetime.now(_IST)
    if now.tzinfo is None:
        now = now.replace(tzinfo=_IST)
    else:
        now = now.astimezone(_IST)
    minutes = now.hour * 60 + now.minute
    in_session = now.weekday() < 5 and (9 * 60 + 30) <= minutes <= (15 * 60 + 15)
    session_phase = "IN_SESSION" if in_session else "OUTSIDE_SESSION"
    next_window = now
    if not in_session:
        nxt = now.replace(hour=9, minute=30, second=0, microsecond=0)
        if now.weekday() < 5 and minutes < 9 * 60 + 30:
            next_window = nxt
        else:
            next_window = nxt + timedelta(days=1)
            while next_window.weekday() >= 5:
                next_window += timedelta(days=1)

    zone = str(p.get("entry_zone") or "")
    zone_nums: list[float] = []
    for m in _ZONE_NUM_RE.finditer(zone):
        try:
            v = float(m.group(1).replace(",", ""))
            if v > 0:
                zone_nums.append(v)
        except ValueError:
            continue
    zone_hi = max(zone_nums) if zone_nums else None
    reasons: list[str] = []
    status = "ALLOW"
    events = b.get("upcoming_events") or []
    if isinstance(events, list) and any(
        isinstance(ev, dict) and ev.get("is_binary") and ev.get("days_away") is not None and int(ev.get("days_away")) <= 1
        for ev in events
    ):
        status = "WAIT_EVENT_CLEAR"
        reasons.append("binary_event_within_1d")
    if status == "ALLOW" and (
        (rsi is not None and rsi >= 72.0)
        or (pct50 is not None and pct50 >= 12.0)
        or (ret1w is not None and ret1w >= 10.0)
    ):
        status = "NO_CHASE"
        reasons.append(f"extended:rsi={rsi},pct50={pct50},ret1w={ret1w}")
    if status == "ALLOW" and ltp is not None and zone_hi is not None and ltp > zone_hi * 1.015:
        status = "WAIT_ENTRY_ZONE_BREACHED"
        reasons.append(f"ltp {ltp:.2f} > zone_hi {zone_hi:.2f} +1.5%")
    trg = p.get("trigger_rule") if isinstance(p.get("trigger_rule"), dict) else {}
    if status == "ALLOW" and str(trg.get("kind") or "") == "vol_ratio_above" and bool(ut.get("volume_partial")):
        status = "WAIT_EOD_CONFIRMATION"
        reasons.append("partial_intraday_volume_bar")
    if status == "ALLOW" and not in_session:
        status = "PLAN_FOR_NEXT_SESSION"
        reasons.append("market_closed_plan_limit_for_next_session")

    limit_price = round(min(ltp, zone_hi), 2) if (ltp is not None and zone_hi is not None) else (round(ltp, 2) if ltp is not None else None)
    band_pct = round(min((atr or 1.5) * 0.5, 1.5), 2)
    return {
        "status": status,
        "order_type": "LIMIT",
        "limit_price": limit_price,
        "limit_band_pct": band_pct,
        "session_phase": session_phase,
        "next_window_ist": next_window.isoformat(timespec="minutes") if not in_session else None,
        "max_participation_pct_of_adv": 5.0,
        "reasons": reasons,
        "note": "LIMIT orders only; avoid chasing >1.5% above entry-zone upper; size <=5% of 20d ADV.",
    }

_BREAKOUT_QUAL_RE = re.compile(r"\b(?:reclaim|breakout|break\s+above|above|cross(?:es)?|trigger)\b", re.I)
_ZONE_NUM_RE = re.compile(r"(?<!\d)(\d{1,6}(?:,\d{3})*(?:\.\d+)?)(?!\s*%|\s*x|\s*(?:dma|sma|ema|rsi)\b)", re.I)
_VOL_WORDS_RE = re.compile(
    r"\b(?:higher\s+vol(?:umes?)?|vol(?:ume)?\s+spike|strong\s+vol(?:ume)?|with\s+vol(?:ume)?|high\s+vol(?:ume)?|vol(?:ume)?\s*>|vol(?:ume)?\s*above)\b",
    re.I,
)
_HIGH_52W_RE = re.compile(r"\b52\s*[- ]?\s*(?:w|wk|week)\s*high\b", re.I)
_ABOVE_50DMA_RE = re.compile(r"\babove\s+50\s*[- ]?\s*dma\b", re.I)


def _volatility_floor_stop(
    ltp: float,
    atr_pct: float | None,
    *,
    track: str = "swing",
) -> float | None:
    """Horizon-matched minimum distance stop floor strictly inside (0, ltp).

    - ``swing``: tactical noise floor ``max(1.5 * ATR14%, 3.0%)``.
    - ``long_term``: wider structural floor ``min(25.0%, max(2.5 * ATR14%, 8.0%))``
      so 12-24M compounders are not shaken out by routine weekly noise.
    """
    if ltp <= 0:
        return None
    if str(track or "").strip().lower() == "long_term":
        min_stop_pct = min(25.0, max((atr_pct * 2.5) if (atr_pct is not None and atr_pct > 0) else 8.0, 8.0))
    else:
        min_stop_pct = max((atr_pct * 1.5) if (atr_pct is not None and atr_pct > 0) else 3.0, 3.0)
    floor_stop = round(ltp * (1.0 - min_stop_pct / 100.0), 2)
    return floor_stop if 0 < floor_stop < ltp else None


def _is_trigger_already_satisfied(
    rule: Any,
    ltp: float | None,
    ut: dict[str, Any],
) -> bool:
    """Return True when a structured trigger condition is already met at current LTP/indicators."""
    if not isinstance(rule, dict) or not rule.get("kind"):
        return False
    kind = str(rule.get("kind")).strip().lower()
    val = _to_float(rule.get("value"))
    min_vol = _to_float(rule.get("min_vol_ratio"))
    vol_ratio = _to_float(ut.get("vol_ratio_20d"))
    vol_partial = bool(ut.get("volume_partial"))

    vol_ok = True
    if min_vol is not None:
        vol_ok = (not vol_partial) and (vol_ratio is not None) and (vol_ratio >= min_vol)

    if kind == "price_above":
        if ltp is None or val is None:
            return False
        return ltp >= val and vol_ok
    if kind == "dma_reclaim":
        dma_raw = rule.get("dma")
        try:
            dma_n = int(dma_raw) if dma_raw is not None else 50
        except (TypeError, ValueError):
            return False
        if dma_n not in (20, 50, 200):
            return False
        pct_vs_dma = _to_float(ut.get(f"pct_vs_dma{dma_n}"))
        if pct_vs_dma is None:
            return False
        return pct_vs_dma >= 0.0 and vol_ok
    if kind == "rsi_above":
        rsi = _to_float(ut.get("rsi_14"))
        if rsi is None or val is None:
            return False
        return rsi >= val and vol_ok
    return False


def _extract_consensus_reference(
    bundle: dict[str, Any],
    snap: dict[str, Any],
    ltp: float | None,
) -> tuple[float | None, float | None]:
    """Return (consensus_price, consensus_gap_pct) strictly as a diagnostic reference.

    Sell-side consensus targets are lagging public expectations, NEVER intrinsic fair value.
    """
    cons = bundle.get("consensus") if isinstance(bundle.get("consensus"), dict) else {}
    cons_metrics = cons.get("metrics") if isinstance(cons.get("metrics"), dict) else {}
    snap_cons_metrics = snap.get("consensus_metrics") if isinstance(snap.get("consensus_metrics"), dict) else {}
    for raw in (
        cons.get("target_price"),
        cons_metrics.get("target_price"),
        snap.get("consensus_target"),
        snap_cons_metrics.get("target_price"),
    ):
        px = _to_float(raw)
        if px is not None and px > 0:
            gap = round(((px - ltp) / ltp) * 100.0, 2) if (ltp is not None and ltp > 0) else None
            return round(px, 2), gap
    return None, None


def _extract_valuation_base_target(bundle: dict[str, Any], ltp: float) -> float | None:
    """Extract earnings-power base/expected fair value from valuation engine when OK."""
    val = bundle.get("valuation")
    if not isinstance(val, dict) or str(val.get("status") or "").upper() != "OK":
        return None
    # Prefer explicit base scenario fair value over blended expected value
    for sc in val.get("scenarios") or []:
        if isinstance(sc, dict) and str(sc.get("name") or "").strip().lower() == "base":
            fv = _to_float(sc.get("fair_value") if sc.get("fair_value") is not None else sc.get("target_price"))
            if fv is not None and fv > ltp * 1.03 and fv <= ltp * 2.0:
                return round(fv, 2)
    up_pct = _to_float(val.get("expected_upside_pct"))
    if up_pct is not None and 3.0 < up_pct <= 100.0:
        return round(ltp * (1.0 + up_pct / 100.0), 2)
    return None


def _derive_target(
    bundle: dict[str, Any],
    snap: dict[str, Any],
    ut: dict[str, Any],
    ltp: float,
) -> tuple[float | None, str]:
    """Derive objective upside target strictly from earnings power or market resistance.

    Sell-side consensus is intentionally NOT used as #1 target (it is exposed
    separately as ``consensus_reference`` for expectations comparison).
    """
    min_target = ltp * 1.03
    val_base = _extract_valuation_base_target(bundle, ltp)
    if val_base is not None and val_base > min_target:
        return val_base, "valuation_base"
    candidates = (
        ("high_52w", ut.get("high_52w")),
        ("swing_high_20d", ut.get("swing_high_20d")),
    )
    for source, raw in candidates:
        px = _to_float(raw)
        if px is not None and px > min_target:
            return round(px, 2), source
    return None, ""


def _compute_rr(
    ltp: float,
    invalidation_price: float | None,
    target_price: float | None,
) -> tuple[float | None, float | None, float | None]:
    """Compute risk_pct, reward_pct, and rr_ratio rounded to 2 decimals (None when missing)."""
    if ltp <= 0:
        return None, None, None
    risk_pct = (
        round(((ltp - invalidation_price) / ltp) * 100.0, 2)
        if (invalidation_price is not None and 0 < invalidation_price < ltp)
        else None
    )
    reward_pct = (
        round(((target_price - ltp) / ltp) * 100.0, 2)
        if (target_price is not None and target_price > ltp)
        else None
    )
    rr_ratio = (
        round(reward_pct / risk_pct, 2)
        if (risk_pct is not None and risk_pct > 0 and reward_pct is not None and reward_pct > 0)
        else None
    )
    return risk_pct, reward_pct, rr_ratio


def _clamp01(x: float) -> float:
    return max(0.0, min(1.0, x))


def _lin(val: float, lo: float, hi: float) -> float:
    if hi == lo:
        return 0.5
    return _clamp01((val - lo) / (hi - lo))


def _pick_metric(metrics: dict[str, Any], *aliases: str) -> float | None:
    """Lookup a metric float by whitespace- and case-insensitive Trendlyne column alias."""
    norm_map: dict[str, Any] = {}
    for k, v in metrics.items():
        if isinstance(k, str):
            norm_map[re.sub(r"\s+", " ", k.strip()).lower()] = v
    for alias in aliases:
        key = re.sub(r"\s+", " ", alias.strip()).lower()
        if key in norm_map:
            val = _to_float(norm_map[key])
            if val is not None:
                return val
    return None


def compute_business_score(bundle: dict[str, Any]) -> dict[str, Any]:
    """Score Ownable Business Quality & Valuation (0-100) with ZERO technical/timing inputs."""
    m = bundle.get("metrics") or {}
    fin = bundle.get("financials") or {}
    forensics = bundle.get("forensics") if isinstance(bundle.get("forensics"), dict) else {}
    val_mod = bundle.get("valuation") if isinstance(bundle.get("valuation"), dict) else {}
    flags = bundle.get("red_flags") or []
    flag_codes = {str(f.get("code") or "") for f in flags}

    dur = _pick_metric(m, "Durability Score")
    val_s = _pick_metric(m, "Valuation Score")
    pe = _pick_metric(m, "PE TTM")
    roe = _pick_metric(m, "ROE Annual %", "ROE Ann %")
    roce = _pick_metric(m, "ROCE Annual %", "ROCE Ann %")
    rev_yoy = _pick_metric(
        m,
        "Revenue YoY Growth %",
        "Revenue Growth Annual YoY %",
        "Rev Growth Ann YoY %",
        "Rev Growth Qtr YoY %",
        "Rev YoY Gr Qtr%",
    )
    if rev_yoy is None:
        rev_yoy = _to_float(fin.get("revenue_yoy_pct"))
    pat_yoy = _pick_metric(
        m,
        "Net Profit YoY Growth %",
        "Net Profit Annual YoY Growth %",
        "Net Profit Ann YoY Growth %",
        "PAT YoY Gr FY%",
        "PAT YoY Gr Qtr%",
    )
    if pat_yoy is None:
        pat_yoy = _to_float(fin.get("pat_yoy_pct"))
    piotroski = _pick_metric(m, "Piotroski Score")
    de = _pick_metric(m, "Debt/Equity", "Debt to Equity", "Total Debt to Total Equity Annual")
    pledge = _pick_metric(m, "Prom Pledge Qtr%", "Promoter Pledge %")

    weights = {"quality": 0.35, "growth": 0.25, "valuation": 0.20, "forensics": 0.20}
    parts: dict[str, float] = {}

    q_vals: list[float] = []
    if dur is not None:
        q_vals.append(_lin(dur, 40.0, 90.0))
    if roe is not None:
        q_vals.append(_lin(roe, 8.0, 28.0))
    if roce is not None:
        q_vals.append(_lin(roce, 10.0, 30.0))
    if q_vals:
        parts["quality"] = sum(q_vals) / len(q_vals)

    g_vals: list[float] = []
    if rev_yoy is not None:
        g_vals.append(_lin(rev_yoy, -10.0, 30.0))
    if pat_yoy is not None:
        g_vals.append(_lin(pat_yoy, -15.0, 40.0))
    if g_vals:
        parts["growth"] = sum(g_vals) / len(g_vals)

    v_vals: list[float] = []
    if val_s is not None:
        v_vals.append(_lin(val_s, 25.0, 80.0))
    if pe is not None and pe > 0:
        v_vals.append(1.0 - _lin(pe, 10.0, 60.0))
    verdict = str(val_mod.get("verdict") or "").upper()
    if verdict == "UNDERVALUED":
        # Do not let a proxy valuation override an explicitly expensive Trendlyne Valuation Score (<40)
        v_vals.append(0.45 if (val_s is not None and val_s < 40.0) else 0.85)
    elif verdict == "FAIRLY_VALUED":
        v_vals.append(0.55)
    elif verdict == "OVERVALUED":
        v_vals.append(0.15)
    if v_vals:
        parts["valuation"] = sum(v_vals) / len(v_vals)

    f_vals: list[float] = []
    if piotroski is not None:
        f_vals.append(_lin(piotroski, 2.0, 9.0))
    if de is not None:
        f_vals.append(1.0 - _lin(de, 0.0, 2.0))
    if pledge is not None:
        f_vals.append(1.0 - _lin(pledge, 0.0, 20.0))
    for_flags = forensics.get("flags") or []
    if str(forensics.get("status") or "").upper() == "OK" and not for_flags:
        f_vals.append(0.9)
    if f_vals:
        parts["forensics"] = sum(f_vals) / len(f_vals)

    total_w = sum(weights[k] for k in parts)
    if total_w <= 0:
        return {"score": 0, "grade": "D", "coverage_pct": 0.0, "ownable": False, "components": {}}
    raw = (sum(parts[k] * weights[k] for k in parts) / total_w) * 100.0
    # Strictly fundamental / governance penalties only (NO technical/RSI/macro penalties!)
    crit_fund_flags = {
        "EARNINGS_QUALITY_LOW", "HIGH_PROMOTER_PLEDGE", "GOVERNANCE_RISK",
        "FORENSIC_ACCRUAL_RISK", "FORENSIC_DISTRESS_RISK", "FORENSIC_GOVERNANCE_RISK",
        "ASM_GSM_SURVEILLANCE",
    }
    has_for_crit = bool(forensics.get("has_critical")) or any(
        isinstance(ff, dict) and ff.get("severity") == "critical" for ff in for_flags
    )
    has_fund_crit = has_for_crit or bool(flag_codes & crit_fund_flags)
    penalty = 25.0 if has_fund_crit else 0.0
    if "CYCLICAL_PEAK_RISK" in flag_codes:
        penalty += 10.0
    if "QTR_DECEL_WARNING" in flag_codes:
        penalty += 5.0
    score = int(round(max(0.0, min(100.0, raw - penalty))))
    grade = "A" if score >= 75 else ("B" if score >= 60 else ("C" if score >= 45 else "D"))
    ownable = bool(score >= 65 and not has_fund_crit)
    # Surface transparent disagreement when absolute business_score diverges from sector-relative Q/V axes
    sector_note = ""
    axes = bundle.get("scorecard_axes") if isinstance(bundle.get("scorecard_axes"), dict) else {}
    q_ax = _to_float((axes.get("quality") or {}).get("score") if isinstance(axes.get("quality"), dict) else axes.get("quality"))
    v_ax = _to_float((axes.get("valuation") or {}).get("score") if isinstance(axes.get("valuation"), dict) else axes.get("valuation"))
    qv_vals = [x for x in (q_ax, v_ax) if x is not None]
    if qv_vals:
        qv_avg = sum(qv_vals) / len(qv_vals)
        if score - qv_avg >= 25.0:
            q_txt = f"{q_ax:.0f}" if q_ax is not None else "-"
            v_txt = f"{v_ax:.0f}" if v_ax is not None else "-"
            sector_note = f"SECTOR_DISAGREEMENT: biz={score} vs Q={q_txt}/V={v_txt}"
    return {
        "score": score,
        "grade": grade,
        "coverage_pct": round(total_w * 100.0, 1),
        "ownable": ownable,
        "has_fundamental_blocker": has_fund_crit,
        "sector_note": sector_note,
        "components": {k: round(v * 100.0, 1) for k, v in parts.items()},
    }


def compute_timing_score(
    bundle: dict[str, Any],
    *,
    regime: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Score Tactical Entry Timing (0-100) with ZERO fundamental ROE/ROCE/PE inputs."""
    m = bundle.get("metrics") or {}
    snap = bundle.get("snapshot") or {}
    ut = snap.get("upstox_tech") or {}
    flags = bundle.get("red_flags") or []
    flag_codes = {str(f.get("code") or "") for f in flags}

    mom = _pick_metric(m, "Momentum Score")
    pct50 = _to_float(ut.get("pct_vs_dma50"))
    pct200 = _to_float(ut.get("pct_vs_dma200"))
    rsi = _to_float(ut.get("rsi_14"))
    rs_raw = snap.get("rs_vs_nifty_1m")
    if rs_raw is None:
        rs_raw = ut.get("rs_vs_nifty_1m") if ut.get("rs_vs_nifty_1m") is not None else ut.get("rs_1m_pct")
    rs1m = _to_float(rs_raw)
    vol_ratio = _to_float(ut.get("vol_ratio_20d"))
    vol_partial = bool(ut.get("volume_partial"))

    weights = {"trend": 0.45, "rs": 0.25, "oscillator": 0.15, "volume": 0.15}
    parts: dict[str, float] = {}

    t_vals: list[float] = []
    if mom is not None:
        t_vals.append(_lin(mom, 30.0, 80.0))
    if pct50 is not None:
        t_vals.append(0.9 if 0.0 <= pct50 <= 12.0 else (0.5 if pct50 > 12.0 else _lin(pct50, -18.0, 0.0) * 0.45))
    if pct200 is not None:
        t_vals.append(0.9 if pct200 >= 0.0 else _lin(pct200, -25.0, 0.0) * 0.4)
    if t_vals:
        parts["trend"] = sum(t_vals) / len(t_vals)
    if rs1m is not None:
        parts["rs"] = _lin(rs1m, -10.0, 12.0)
    if rsi is not None:
        if 50.0 <= rsi <= 68.0:
            parts["oscillator"] = 0.92
        elif 40.0 <= rsi < 50.0:
            parts["oscillator"] = 0.55
        elif 68.0 < rsi <= 76.0:
            parts["oscillator"] = 0.45
        else:
            parts["oscillator"] = 0.18
    if not vol_partial and vol_ratio is not None:
        parts["volume"] = _lin(vol_ratio, 0.4, 1.8)

    total_w = sum(weights[k] for k in parts)
    if total_w <= 0:
        return {"score": 0, "label": "UNKNOWN", "coverage_pct": 0.0, "components": {}}
    raw = (sum(parts[k] * weights[k] for k in parts) / total_w) * 100.0
    penalty = 0.0
    if "FALLING_KNIFE" in flag_codes:
        penalty += 22.0
    if "BEARISH_MOMENTUM" in flag_codes:
        penalty += 10.0
    if "ALREADY_PRICED_IN" in flag_codes or "SELL_THE_NEWS_RISK" in flag_codes:
        penalty += 12.0
    if "FRESH_CATALYST_SETUP" in flag_codes:
        penalty -= 8.0
    reg_d = regime or {}
    if str(reg_d.get("stance") or "").upper() == "RISK_OFF" or str(reg_d.get("tape_1d") or "").upper() == "RISK_OFF":
        penalty += 10.0
    score = int(round(max(0.0, min(100.0, raw - penalty))))
    cls_timing = str((bundle.get("classification") or {}).get("entry_timing") or "").strip().upper()
    if "FALLING_KNIFE" in flag_codes or (pct200 is not None and pct200 < 0 and rs1m is not None and rs1m < -5.0):
        label = "BROKEN"
    elif rsi is not None and rsi >= 72.0:
        label = "EXTENDED"
    elif cls_timing in ("WAIT", "FALLING_KNIFE"):
        # Never contradict rules.py entry_timing=WAIT/FALLING_KNIFE with READY on the same card
        label = "WAIT"
    elif score >= 62:
        label = "READY"
    else:
        label = "WAIT"
    return {
        "score": score,
        "label": label,
        "coverage_pct": round(total_w * 100.0, 1),
        "components": {k: round(v * 100.0, 1) for k, v in parts.items()},
    }


def classify_two_score_bucket(
    business: dict[str, Any],
    timing: dict[str, Any],
    bundle: dict[str, Any],
) -> str:
    """Separate ownable-business decisions from entry-timing decisions."""
    flags = bundle.get("red_flags") or []
    flag_codes = {str(f.get("code") or "") for f in flags}
    ut = (bundle.get("snapshot") or {}).get("upstox_tech") or {}
    hard_block = (
        bool(business.get("has_fundamental_blocker"))
        or bool(ut.get("corp_action_suspect"))
        or bool(flag_codes & {"LOW_LIQUIDITY", "ASM_GSM_SURVEILLANCE", "CORP_ACTION_SUSPECT"})
    )
    if hard_block:
        return "BLOCKED"
    b_own = bool(business.get("ownable"))
    t_score = int(timing.get("score") or 0)
    t_label = str(timing.get("label") or "WAIT")
    if b_own and t_score >= 60 and t_label == "READY":
        return "ACT_NOW"
    if b_own:
        # Grade-A / ownable business in a pullback stays on CORE_WATCH — NEVER discarded!
        return "CORE_WATCH"
    if t_score >= 65 and t_label == "READY":
        return "TACTICAL_SWING_ONLY"
    return "PASS"


def assess_multibagger_profile(bundle: dict[str, Any]) -> dict[str, Any]:
    """Screen for asymmetric long-term multibagger seeds (strict, zero-hype diagnostics).

    Grounded in reinvestment-runway + capital-efficiency + clean-forensics base rates.
    Hard-disqualifies illiquid, surveillance, or accrual-risk stocks.
    """
    m = bundle.get("metrics") or {}
    snap = bundle.get("snapshot") or {}
    ut = snap.get("upstox_tech") or {}
    fin = bundle.get("financials") or {}
    val_mod = bundle.get("valuation") if isinstance(bundle.get("valuation"), dict) else {}
    forensics = bundle.get("forensics") if isinstance(bundle.get("forensics"), dict) else {}
    flags = bundle.get("red_flags") or []
    flag_codes = {str(f.get("code") or "") for f in flags}

    mcap = _pick_metric(m, "Market Cap", "Market Capitalization", "Mkt Cap Cr")
    roe = _pick_metric(m, "ROE Annual %", "ROE Ann %")
    roce = _pick_metric(m, "ROCE Annual %", "ROCE Ann %")
    rev_yoy = _pick_metric(m, "Revenue YoY Growth %", "Revenue Growth Annual YoY %", "Rev Growth Ann YoY %", "Rev YoY Gr Qtr%")
    if rev_yoy is None:
        rev_yoy = _to_float(fin.get("revenue_yoy_pct"))
    pat_yoy = _pick_metric(m, "Net Profit YoY Growth %", "Net Profit Annual YoY Growth %", "Net Profit Ann YoY Growth %", "PAT YoY Gr FY%")
    if pat_yoy is None:
        pat_yoy = _to_float(fin.get("pat_yoy_pct"))
    pe = _pick_metric(m, "PE TTM")
    de = _pick_metric(m, "Debt/Equity", "Debt to Equity", "Total Debt to Total Equity Annual")
    pledge = _pick_metric(m, "Prom Pledge Qtr%", "Promoter Pledge %")
    adv = _to_float(ut.get("avg_tv_cr_20d"))

    met: list[str] = []
    failed: list[str] = []
    missing: list[str] = []

    # Inspect BOTH red_flags and forensics["flags"] so accrual/forensic warnings are never missed
    for_flags = [f for f in (forensics.get("flags") or []) if isinstance(f, dict)]
    for_crit_codes = {str(f.get("code") or "") for f in for_flags if str(f.get("severity") or "").lower() == "critical"}
    for_warn_codes = {str(f.get("code") or "") for f in for_flags if str(f.get("severity") or "").lower() == "warning"}
    has_accrual_warning = "FORENSIC_ACCRUAL_RISK" in for_warn_codes

    # Hard blockers first (no penny/operator/critical accrual traps)
    has_hard_block = bool(
        forensics.get("has_critical")
        or bool(for_crit_codes)
        or (flag_codes & {"LOW_LIQUIDITY", "ASM_GSM_SURVEILLANCE", "CORP_ACTION_SUSPECT", "FORENSIC_ACCRUAL_RISK", "GOVERNANCE_RISK"})
    )
    if has_hard_block:
        failed.append("HARD_BLOCKER")
    elif has_accrual_warning:
        failed.append("accrual_warning")

    if mcap is None:
        missing.append("market_cap")
    elif 500.0 <= mcap <= 20000.0:
        met.append("runway_mcap_500_20000cr")
    elif mcap > 20000.0:
        failed.append("mega_cap_lower_runway")
    else:
        failed.append("micro_cap_under_500cr")

    eff = max([x for x in (roe, roce) if x is not None], default=None)
    if eff is None:
        missing.append("roe_or_roce")
    elif eff >= 18.0:
        met.append("high_capital_efficiency>=18%")
    else:
        failed.append("capital_efficiency<18%")

    if rev_yoy is None:
        missing.append("rev_yoy")
    elif rev_yoy >= 15.0:
        met.append("rev_growth>=15%")
    else:
        failed.append("rev_growth<15%")

    if pat_yoy is None:
        missing.append("pat_yoy")
    elif pat_yoy >= 20.0:
        met.append("pat_growth>=20%")
    else:
        failed.append("pat_growth<20%")

    if de is None:
        missing.append("debt_equity")
    elif de <= 0.5:
        met.append("low_leverage<=0.5")
    else:
        failed.append("debt_equity>0.5")

    if pledge is None:
        missing.append("promoter_pledge")
    elif pledge <= 1.0:
        met.append("clean_pledge<=1%")
    else:
        failed.append("pledge>1%")

    if pe is None:
        missing.append("pe_ttm")
    elif 0 < pe <= 45.0 or str(val_mod.get("verdict") or "").upper() == "UNDERVALUED":
        met.append("reasonable_entry_multiple")
    else:
        failed.append("expensive_multiple>45x")

    if adv is None:
        missing.append("avg_tv_cr_20d")
    elif adv >= 2.0:
        met.append("liquid>=2Cr_day")
    else:
        failed.append("illiquid<2Cr_day")

    val_verdict = str(val_mod.get("verdict") or "").upper()
    val_upside = _to_float(val_mod.get("expected_upside_pct"))
    neg_upside = bool(val_verdict == "OVERVALUED" or (val_upside is not None and val_upside <= 0.0))
    if neg_upside:
        failed.append("negative_valuation_upside")

    # Score divides by ALL 8 core criteria so missing growth/data LOWERS the score
    # instead of inflating 6/6 into a fake 100/100!
    score = int(round((len(met) / 8.0) * 100.0))
    growth_both_present = (rev_yoy is not None) and (pat_yoy is not None)
    growth_any_present = (rev_yoy is not None) or (pat_yoy is not None)
    if has_hard_block or neg_upside:
        candidate = False
        tier = "NOT_MULTIBAGGER"
    elif growth_both_present and len(met) >= 6 and len(failed) == 0:
        candidate = True
        tier = "HIGH_CONVICTION_SEED"
    elif (
        growth_any_present
        and len(met) >= 5
        and len(failed) <= 1
        and "mega_cap_lower_runway" not in failed
        and "illiquid<2Cr_day" not in failed
    ):
        candidate = True
        tier = "WATCH_COMPOUNDER"
    else:
        candidate = False
        tier = "NOT_MULTIBAGGER"
    return {
        "candidate": candidate,
        "tier": tier,
        "score": score,
        "market_cap_cr": round(mcap, 1) if mcap is not None else None,
        "met_criteria": met,
        "failed_criteria": failed,
        "missing_criteria": missing,
        "caveat": "Base-rate warning: most multibagger seeds deliver modest returns or fail; size conservatively and hold only while thesis KPIs hold.",
    }


def evaluate_sleeve_hurdle(
    horizon: str,
    *,
    avg_tv_cr_20d: float | None = None,
    rr_ratio: float | None = None,
    regime_stance: str = "NEUTRAL",
) -> dict[str, Any]:
    """Enforce honest tax/friction-aware sleeve rules per investment horizon."""
    hz = str(horizon or "auto").strip().lower()
    rules = getattr(config, "SLEEVE_RULES", {}) or {}
    rule = rules.get(hz) or rules.get("long_term") or {
        "diagnostic_only": False,
        "min_adv_cr": 2.0,
        "min_rr_ratio": 1.5,
        "allowed_regimes": ("RISK_ON", "NEUTRAL", "RISK_OFF"),
        "tax_note": "LTCG-advantaged (12M+)",
    }
    failures: list[str] = []
    min_adv = float(rule.get("min_adv_cr", 2.0))
    min_rr = float(rule.get("min_rr_ratio", 1.5))
    allowed = tuple(str(x).upper() for x in (rule.get("allowed_regimes") or ("RISK_ON", "NEUTRAL", "RISK_OFF")))
    stance_u = str(regime_stance or "NEUTRAL").upper()
    if rule.get("diagnostic_only"):
        failures.append("diagnostic_only_no_buy_calls")
    if stance_u not in allowed:
        failures.append(f"regime_{stance_u}_blocked")
    if avg_tv_cr_20d is not None and avg_tv_cr_20d < min_adv:
        failures.append(f"adv_{avg_tv_cr_20d:.2f}Cr<min_{min_adv:g}Cr")
    if rr_ratio is not None and rr_ratio < min_rr:
        failures.append(f"rr_{rr_ratio:.2f}<min_{min_rr:g}")
    return {
        "sleeve": hz,
        "diagnostic_only": bool(rule.get("diagnostic_only")),
        "min_adv_cr": min_adv,
        "min_rr_ratio": min_rr,
        "passed": len(failures) == 0,
        "failures": failures,
        "tax_note": str(rule.get("tax_note") or ""),
    }


def compute_quant_score(
    bundle: dict[str, Any],
    *,
    regime: dict[str, Any] | None = None,
    horizon: str = "auto",
) -> dict[str, Any]:
    """Compute a transparent 1-10 quant score strictly from observed real metrics."""
    m = bundle.get("metrics") or {}
    snap = bundle.get("snapshot") or {}
    fin = bundle.get("financials") or {}
    ut = snap.get("upstox_tech") or {}
    flags = bundle.get("red_flags") or []
    flag_codes = {str(f.get("code") or "") for f in flags}
    cls = bundle.get("classification") or {}

    dur = _pick_metric(m, "Durability Score")
    val = _pick_metric(m, "Valuation Score")
    mom = _pick_metric(m, "Momentum Score")
    pe = _pick_metric(m, "PE TTM")
    roe = _pick_metric(m, "ROE Annual %", "ROE Ann %")
    roce = _pick_metric(m, "ROCE Annual %", "ROCE Ann %")
    rev_yoy = _pick_metric(
        m,
        "Revenue YoY Growth %",
        "Revenue Growth Annual YoY %",
        "Rev Growth Ann YoY %",
        "Rev Growth Qtr YoY %",
        "Rev YoY Gr Qtr%",
    )
    if rev_yoy is None:
        rev_yoy = _to_float(fin.get("revenue_yoy_pct"))
    pat_yoy = _pick_metric(
        m,
        "Net Profit YoY Growth %",
        "Net Profit Annual YoY Growth %",
        "Net Profit Ann YoY Growth %",
        "PAT YoY Gr FY%",
        "PAT YoY Gr Qtr%",
    )
    if pat_yoy is None:
        pat_yoy = _to_float(fin.get("pat_yoy_pct"))
    rs_raw = snap.get("rs_vs_nifty_1m")
    if rs_raw is None:
        rs_raw = ut.get("rs_vs_nifty_1m") if ut.get("rs_vs_nifty_1m") is not None else ut.get("rs_1m_pct")
    rs1m = _to_float(rs_raw)
    pct50 = _to_float(ut.get("pct_vs_dma50"))
    pct200 = _to_float(ut.get("pct_vs_dma200"))
    rsi = _to_float(ut.get("rsi_14"))
    vol_ratio = _to_float(ut.get("vol_ratio_20d"))
    vol_partial = bool(ut.get("volume_partial"))

    # Horizon-aware factor weights (sum = 1.0 before re-normalizing present inputs)
    if horizon == "swing_1w":
        weights = {"quality": 0.15, "valuation": 0.10, "growth": 0.15, "trend": 0.35, "rs": 0.25}
    elif horizon == "positional_1m":
        weights = {"quality": 0.20, "valuation": 0.15, "growth": 0.20, "trend": 0.25, "rs": 0.20}
    else:  # long_term or auto
        weights = {"quality": 0.30, "valuation": 0.25, "growth": 0.20, "trend": 0.15, "rs": 0.10}

    factors: dict[str, float] = {}
    q_parts: list[float] = []
    if dur is not None:
        q_parts.append(_lin(dur, 40.0, 90.0))
    if roe is not None:
        q_parts.append(_lin(roe, 8.0, 28.0))
    if roce is not None:
        q_parts.append(_lin(roce, 10.0, 30.0))
    if q_parts:
        factors["quality"] = sum(q_parts) / len(q_parts)

    v_parts: list[float] = []
    if val is not None:
        v_parts.append(_lin(val, 25.0, 80.0))
    if pe is not None and pe > 0:
        v_parts.append(1.0 - _lin(pe, 10.0, 60.0))
    if v_parts:
        factors["valuation"] = sum(v_parts) / len(v_parts)

    g_parts: list[float] = []
    if rev_yoy is not None:
        g_parts.append(_lin(rev_yoy, -10.0, 30.0))
    if pat_yoy is not None:
        g_parts.append(_lin(pat_yoy, -15.0, 40.0))
    if g_parts:
        factors["growth"] = sum(g_parts) / len(g_parts)

    t_parts: list[float] = []
    if mom is not None:
        t_parts.append(_lin(mom, 30.0, 80.0))
    if pct50 is not None:
        # Sweet spot: slightly above 50DMA without extreme chasing (>+20%)
        t_parts.append(0.85 if 0.0 <= pct50 <= 12.0 else (0.55 if pct50 > 12.0 else _lin(pct50, -18.0, 0.0) * 0.5))
    if pct200 is not None:
        t_parts.append(0.85 if pct200 >= 0.0 else _lin(pct200, -25.0, 0.0) * 0.45)
    if rsi is not None:
        # Healthy 50-68 scores highest; extreme overbought/oversold penalized
        if 50.0 <= rsi <= 68.0:
            t_parts.append(0.9)
        elif 40.0 <= rsi < 50.0:
            t_parts.append(0.55)
        elif 68.0 < rsi <= 76.0:
            t_parts.append(0.5)
        else:
            t_parts.append(0.2)
    if not vol_partial and vol_ratio is not None:
        if (
            vol_ratio < 0.7
            and pct50 is not None and pct50 >= -3.0
            and pct200 is not None and pct200 >= 0.0
            and "FALLING_KNIFE" not in flag_codes
        ):
            # Healthy VCP/contraction dry-up above long-term support is constructive, not weak
            t_parts.append(0.55)
        else:
            t_parts.append(_lin(vol_ratio, 0.4, 1.8))
    if t_parts:
        factors["trend"] = sum(t_parts) / len(t_parts)

    if rs1m is not None:
        factors["rs"] = _lin(rs1m, -10.0, 12.0)

    total_w = sum(weights[k] for k in factors)
    coverage_pct = round(total_w * 100.0, 1)
    if total_w <= 0:
        return {
            "quant_score": 0,
            "quant_coverage_pct": 0.0,
            "quant_action": "VERIFY_GAP",
            "quant_components": {},
            "track": str(cls.get("track") or "long_term"),
            "broken_trend_cap": False,
            "surveillance_cap": "ASM_GSM_SURVEILLANCE" in flag_codes,
            "corp_action_suspect": bool(ut.get("corp_action_suspect") or "CORP_ACTION_SUSPECT" in flag_codes),
            "business_score": 0,
            "business_grade": "D",
            "business_ownable": False,
            "timing_score": 0,
            "timing_label": "UNKNOWN",
            "two_score_bucket": "BLOCKED" if ("ASM_GSM_SURVEILLANCE" in flag_codes or bool(ut.get("corp_action_suspect") or "CORP_ACTION_SUSPECT" in flag_codes)) else "PASS",
        }

    base_0_10 = (sum(factors[k] * weights[k] for k in factors) / total_w) * 10.0

    # Objective red-flag & regime adjustments (transparent, capped)
    crit_n = sum(1 for f in flags if f.get("severity") == "critical")
    warn_n = sum(1 for f in flags if f.get("severity") == "warning")
    flag_penalty = min(4.0, crit_n * 2.0 + warn_n * 0.5)

    reg_d = regime or {}
    tape_1d = str(reg_d.get("tape_1d") or "").upper()
    stance = str(reg_d.get("stance") or "NEUTRAL").upper()
    regime_adj = -0.5 if (stance == "RISK_OFF" or tape_1d == "RISK_OFF") else (0.25 if stance == "RISK_ON" else 0.0)

    # Gentle optional platform-signal adjustments (zero impact when absent)
    opt_components: dict[str, float] = {}
    cons_raw = bundle.get("consensus") if isinstance(bundle.get("consensus"), dict) else {}
    cons_m = cons_raw.get("metrics") if isinstance(cons_raw.get("metrics"), dict) else {}
    snap_cons = snap.get("consensus_metrics") if isinstance(snap.get("consensus_metrics"), dict) else {}
    upside_pct = _to_float(cons_raw.get("upside_pct"))
    if upside_pct is None:
        upside_pct = _to_float(cons_m.get("upside_pct"))
    if upside_pct is None:
        upside_pct = _to_float(snap_cons.get("upside_pct"))
    if upside_pct is not None:
        if upside_pct < -5.0:
            opt_components["consensus_adj"] = -0.5
        elif upside_pct >= 20.0:
            opt_components["consensus_adj"] = 0.25

    deliv = bundle.get("delivery") if isinstance(bundle.get("delivery"), dict) else (snap.get("delivery") if isinstance(snap.get("delivery"), dict) else {})
    if deliv:
        deliv_chg = _to_float(deliv.get("delivery_chg_pp"))
        if deliv_chg is None:
            latest_d = _to_float(deliv.get("latest_delivery_pct"))
            ref_d = _to_float(deliv.get("week_avg_delivery_pct") if deliv.get("week_avg_delivery_pct") is not None else deliv.get("avg_5d_delivery_pct"))
            if latest_d is not None and ref_d is not None:
                deliv_chg = latest_d - ref_d
        pos_day_or_trend = bool(deliv.get("up_day")) or (pct50 is not None and pct50 > 0.0)
        if pos_day_or_trend and ((deliv_chg is not None and deliv_chg >= 5.0) or bool(deliv.get("rising"))):
            opt_components["delivery_adj"] = 0.25

    ins = bundle.get("insider_sast") if isinstance(bundle.get("insider_sast"), dict) else (snap.get("insider_sast") if isinstance(snap.get("insider_sast"), dict) else {})
    ins_sig = str(ins.get("signal") or snap.get("insider_signal") or "").strip().upper()
    has_prom_sell = ins_sig == "PROMOTER_DISPOSAL" or int(ins.get("promoter_disposals") or 0) > 0
    if not has_prom_sell:
        for it in ins.get("items") or []:
            if not isinstance(it, dict):
                continue
            cat = str(it.get("category") or "").lower()
            act = str(it.get("action") or "").lower()
            if ("promoter" in cat or not cat) and any(w in act for w in ("dispos", "sell", "sale")):
                has_prom_sell = True
                break
    if has_prom_sell:
        opt_components["insider_adj"] = -0.5

    opt_adj = sum(opt_components.values())
    final_score = max(1, min(10, round(base_0_10 - flag_penalty + regime_adj + opt_adj)))
    broken_trend_cap = bool(pct200 is not None and pct200 < 0.0 and rs1m is not None and rs1m < -5.0)
    if broken_trend_cap:
        final_score = min(final_score, 5)
    surveillance_cap = "ASM_GSM_SURVEILLANCE" in flag_codes
    if surveillance_cap:
        final_score = min(final_score, 4)
    corp_action_cap = bool(ut.get("corp_action_suspect") or "CORP_ACTION_SUSPECT" in flag_codes)
    if corp_action_cap:
        final_score = min(final_score, 4)
    has_critical = crit_n > 0
    timing = str(cls.get("entry_timing") or "WAIT")
    track = "swing" if horizon == "swing_1w" else ("long_term" if horizon == "long_term" else str(cls.get("track") or "long_term"))

    # Deterministic action gate (matches verifier.py hard caps)
    business = compute_business_score(bundle)
    timing_obj = compute_timing_score(bundle, regime=regime)
    two_bucket = classify_two_score_bucket(business, timing_obj, bundle)
    if corp_action_cap:
        action = "VERIFY_GAP"
    elif has_critical or "MISSING_VERIFIED_SNAPSHOT" in flag_codes:
        action = "VERIFY_GAP" if final_score >= 5 else "SKIP"
    elif surveillance_cap:
        action = "ALERT_ONLY" if final_score >= 4 else "SKIP"
    elif two_bucket == "CORE_WATCH" and track == "long_term":
        # Protect Grade-A / ownable compounders from being SKIPped on temporary pullbacks!
        action = "TRACK_WAIT_FOR_ENTRY"
    elif "FALLING_KNIFE" in flag_codes or "ALREADY_PRICED_IN" in flag_codes or "SELL_THE_NEWS_RISK" in flag_codes:
        action = "TRACK_WAIT_FOR_ENTRY" if final_score >= 5 else "SKIP"
    elif final_score >= 7 and timing == "READY" and tape_1d != "RISK_OFF" and stance != "RISK_OFF":
        action = "PRIORITY_WATCHLIST"
    elif final_score >= 6:
        action = "TRACK_WAIT_FOR_ENTRY"
    elif final_score >= 4:
        action = "ALERT_ONLY"
    else:
        action = "SKIP"

    components = {k: round(v * 10.0, 2) for k, v in factors.items()}
    components["flag_penalty"] = -round(flag_penalty, 2)
    components["regime_adj"] = round(regime_adj, 2)
    for k, v in opt_components.items():
        components[k] = round(v, 2)
    return {
        "quant_score": int(final_score),
        "quant_coverage_pct": coverage_pct,
        "quant_action": action,
        "quant_components": components,
        "track": track,
        "broken_trend_cap": broken_trend_cap,
        "surveillance_cap": surveillance_cap,
        "corp_action_suspect": corp_action_cap,
        "business_score": business["score"],
        "business_grade": business["grade"],
        "business_ownable": business["ownable"],
        "business_sector_note": business.get("sector_note", ""),
        "timing_score": timing_obj["score"],
        "timing_label": timing_obj["label"],
        "two_score_bucket": two_bucket,
    }


def compute_trade_plan(
    bundle: dict[str, Any],
    *,
    track: str = "long_term",
) -> dict[str, Any]:
    """Derive objective entry_zone, invalidation_price & template trigger_rule from real OHLCV."""
    snap = bundle.get("snapshot") or {}
    ut = snap.get("upstox_tech") or {}
    cls = bundle.get("classification") or {}
    flags = bundle.get("red_flags") or []
    flag_codes = {str(f.get("code") or "") for f in flags}

    ltp = _to_float(ut.get("ltp") if ut.get("ltp") is not None else snap.get("ltp"))
    if ut.get("corp_action_suspect") or "CORP_ACTION_SUSPECT" in flag_codes:
        return {
            "entry_zone": "Suspended (possible unadjusted split/bonus)",
            "invalidation_price": None,
            "revisit_trigger": "Verify split/bonus adjusted price history",
            "trigger_rule": {"kind": "manual_fundamental", "value": None, "dma": None, "min_vol_ratio": None, "note": "Verify corporate action adjustment"},
            "target_price": None,
            "target_source": "",
            "risk_pct": None,
            "reward_pct": None,
            "rr_ratio": None,
            "corp_action_suspect": True,
        }
    if ltp is None or ltp <= 0:
        return {
            "entry_zone": "",
            "invalidation_price": None,
            "revisit_trigger": "",
            "trigger_rule": None,
            "target_price": None,
            "target_source": "",
            "risk_pct": None,
            "reward_pct": None,
            "rr_ratio": None,
        }

    atr_pct = _to_float(ut.get("atr_14_pct"))
    swing_lo = _to_float(ut.get("swing_low_20d"))
    pct50 = _to_float(ut.get("pct_vs_dma50"))
    dma50 = round(ltp / (1.0 + pct50 / 100.0), 2) if (pct50 is not None and (1.0 + pct50 / 100.0) > 0.1) else None
    rsi = _to_float(ut.get("rsi_14"))
    timing = str(cls.get("entry_timing") or "WAIT")

    # 1. Objective stop / invalidation strictly below LTP with minimum volatility stop floor
    stop_candidates: list[float] = []
    if swing_lo is not None and 0 < swing_lo < ltp:
        stop_candidates.append(swing_lo)
    if atr_pct is not None and atr_pct > 0:
        atr_stop = ltp * (1.0 - (atr_pct * 2.0) / 100.0)
        if 0 < atr_stop < ltp:
            stop_candidates.append(atr_stop)
    invalidation_price = round(max(stop_candidates), 2) if stop_candidates else None
    floor_stop = _volatility_floor_stop(ltp, atr_pct, track=track)
    if floor_stop is not None and (invalidation_price is None or invalidation_price > floor_stop):
        invalidation_price = floor_stop
    if invalidation_price is not None and not (0 < invalidation_price < ltp):
        invalidation_price = None

    # 2. Entry zone + template trigger_rule (prose ALWAYS matches rule 1:1)
    pullback_ref: float | None = None
    if "FALLING_KNIFE" in flag_codes and rsi is not None and rsi < 30.0:
        entry_zone = f"Wait for RSI > 35 reclaim (LTP {ltp:.1f}, vol >= 1.0x)"
        revisit_trigger = "RSI turns above 35 on >= 1.0x volume"
        trigger_rule: dict[str, Any] = {"kind": "rsi_above", "value": 35.0, "dma": None, "min_vol_ratio": 1.0, "note": ""}
    elif dma50 is not None and ltp < dma50:
        dist_pct = ((dma50 - ltp) / ltp) * 100.0
        entry_zone = f"Reclaim above {dma50:.1f} (+{dist_pct:.1f}%) with vol >= 1.2x"
        revisit_trigger = f"Close above 50-DMA ({dma50:.2f}) on >= 1.2x volume"
        trigger_rule = {"kind": "price_above", "value": dma50, "dma": 50, "min_vol_ratio": 1.2, "note": ""}
    elif rsi is not None and rsi >= 70.0:
        target_pb = dma50 if (dma50 is not None and dma50 < ltp) else ltp * (1.0 - (atr_pct or 3.0) / 100.0)
        pullback_ref = float(target_pb)
        entry_zone = f"Pullback near {target_pb:.1f} (RSI cooldown)"
        revisit_trigger = "RSI cools below 65"
        trigger_rule = {"kind": "rsi_below", "value": 65.0, "dma": None, "min_vol_ratio": None, "note": ""}
    elif timing == "READY":
        half_band = ((atr_pct * 0.5) if (atr_pct is not None and atr_pct > 0) else 1.5) / 100.0
        lo = ltp * (1.0 - half_band)
        hi = ltp * (1.0 + half_band)
        entry_zone = f"{lo:.1f}-{hi:.1f}"
        revisit_trigger = "Volume >= 1.2x 20d avg confirming strength"
        trigger_rule = {"kind": "vol_ratio_above", "value": 1.2, "dma": None, "min_vol_ratio": 1.2, "note": ""}
    else:
        if dma50 is not None and dma50 < ltp:
            pullback_ref = float(dma50)
            entry_zone = f"Pullback near {dma50:.1f}"
        else:
            entry_zone = f"{ltp * 0.985:.1f}-{ltp * 1.005:.1f}"
        revisit_trigger = "RS vs NIFTY 1M turns positive" if track == "swing" else "Volume >= 1.2x 20d avg on up move"
        trigger_rule = (
            {"kind": "rs_1m_positive", "value": 0.0, "dma": None, "min_vol_ratio": None, "note": ""}
            if track == "swing"
            else {"kind": "vol_ratio_above", "value": 1.2, "dma": None, "min_vol_ratio": 1.2, "note": ""}
        )

    # Anchor stop strictly below pullback entry so reports never emit Invalidation > Entry
    if pullback_ref is not None and 0 < pullback_ref < ltp:
        pb_floor_stop = _volatility_floor_stop(pullback_ref, atr_pct, track=track)
        if pb_floor_stop is not None and (invalidation_price is None or invalidation_price >= pb_floor_stop):
            invalidation_price = pb_floor_stop
        if invalidation_price is not None and not (0 < invalidation_price < pullback_ref):
            invalidation_price = None

    # Guard against emitting a price_above / dma_reclaim trigger already satisfied at LTP
    if trigger_rule.get("kind") in ("price_above", "dma_reclaim") and _is_trigger_already_satisfied(
        trigger_rule, ltp, ut
    ):
        revisit_trigger = "RS vs NIFTY 1M turns positive" if track == "swing" else "Volume >= 1.2x 20d avg on up move"
        trigger_rule = (
            {"kind": "rs_1m_positive", "value": 0.0, "dma": None, "min_vol_ratio": None, "note": ""}
            if track == "swing"
            else {"kind": "vol_ratio_above", "value": 1.2, "dma": None, "min_vol_ratio": 1.2, "note": ""}
        )

    # 3. Objective target strictly from real observed data + R:R math
    # Suppress historical swing/52W targets on FALLING_KNIFE or extreme >100% reward discontinuities
    target_price, target_source = _derive_target(bundle, snap, ut, ltp)
    if target_price is not None and ltp > 0:
        raw_reward_pct = ((target_price - ltp) / ltp) * 100.0
        if ("FALLING_KNIFE" in flag_codes and target_source in ("swing_high_20d", "high_52w")) or raw_reward_pct > 100.0:
            target_price, target_source = None, ""
    rr_ref = pullback_ref if (pullback_ref is not None and 0 < pullback_ref < ltp) else ltp
    risk_pct, reward_pct, rr_ratio = _compute_rr(rr_ref, invalidation_price, target_price)
    cons_ref, cons_gap = _extract_consensus_reference(bundle, snap, ltp)

    plan_out = {
        "entry_zone": entry_zone,
        "invalidation_price": invalidation_price,
        "revisit_trigger": revisit_trigger,
        "trigger_rule": trigger_rule,
        "target_price": target_price,
        "target_source": target_source,
        "consensus_reference": cons_ref,
        "consensus_gap_pct": cons_gap,
        "risk_pct": risk_pct,
        "reward_pct": reward_pct,
        "rr_ratio": rr_ratio,
        "pullback_entry": round(pullback_ref, 2) if (pullback_ref is not None and 0 < pullback_ref < ltp) else None,
    }
    plan_out["partial_exits"] = compute_partial_exit_plan(rr_ref, invalidation_price, target_price)
    plan_out["entry_discipline"] = evaluate_entry_discipline(bundle, plan_out)
    return plan_out


def _needs_entry_zone_fix(entry_zone: str, ltp: float | None) -> bool:
    if not entry_zone:
        return True
    if ltp is None or ltp <= 0 or _BREAKOUT_QUAL_RE.search(entry_zone):
        return False
    nums = []
    for m in _ZONE_NUM_RE.finditer(entry_zone):
        try:
            v = float(m.group(1).replace(",", ""))
            if v > 0:
                nums.append(v)
        except ValueError:
            continue
    return bool(nums and min(nums) > ltp * 1.08)


def _needs_trigger_fix(prose: str, rule: Any, ut: dict[str, Any]) -> bool:
    if not isinstance(rule, dict) or not rule.get("kind"):
        return True
    kind = str(rule.get("kind")).lower()
    if prose and _VOL_WORDS_RE.search(prose) and kind != "vol_ratio_above" and rule.get("min_vol_ratio") is None:
        return True
    if prose and _HIGH_52W_RE.search(prose) and kind == "manual_fundamental":
        return True
    if prose and "pullback" in prose.lower() and kind == "dma_reclaim":
        dma_n = rule.get("dma")
        pct_vs_dma = ut.get(f"pct_vs_dma{dma_n}") if dma_n in (20, 50, 200) else None
        if isinstance(pct_vs_dma, (int, float)) and float(pct_vs_dma) > 8.0:
            return True
    return False


def apply_quant_layer(
    eval_item: dict[str, Any],
    bundle: dict[str, Any],
    *,
    regime: dict[str, Any] | None = None,
    horizon: str = "auto",
) -> dict[str, Any]:
    """Attach transparent quant metrics and repair invalid/missing LLM trade-plan fields."""
    item = dict(eval_item)
    q = compute_quant_score(bundle, regime=regime, horizon=horizon)
    plan = compute_trade_plan(bundle, track=q["track"])

    item["quant_score"] = q["quant_score"]
    item["quant_coverage_pct"] = q["quant_coverage_pct"]
    item["quant_action"] = q["quant_action"]
    item["quant_components"] = q["quant_components"]
    item["broken_trend_cap"] = bool(q.get("broken_trend_cap"))
    item["surveillance_cap"] = bool(q.get("surveillance_cap"))
    item["corp_action_suspect"] = bool(q.get("corp_action_suspect") or plan.get("corp_action_suspect"))
    if plan.get("corp_action_suspect"):
        item["corp_action_suspect"] = True
        item["entry_zone"] = plan["entry_zone"]
        item["invalidation_price"] = None
        item["target_price"] = None
        item["target_source"] = ""
        item["risk_pct"] = None
        item["reward_pct"] = None
        item["rr_ratio"] = None
        item["revisit_trigger"] = plan["revisit_trigger"]
        item["trigger_rule"] = plan["trigger_rule"]
        return item

    ut = (bundle.get("snapshot") or {}).get("upstox_tech") or {}
    ltp = _to_float(ut.get("ltp") if ut.get("ltp") is not None else (bundle.get("snapshot") or {}).get("ltp"))
    atr_pct = _to_float(ut.get("atr_14_pct"))
    floor_stop = _volatility_floor_stop(ltp, atr_pct, track=q["track"]) if (ltp is not None and ltp > 0) else None

    # Deterministically repair missing/too-tight/contradictory LLM stops, entry zones & trigger rules
    pb_entry = _to_float(plan.get("pullback_entry"))
    inv_raw = _to_float(item.get("invalidation_price"))
    if plan["invalidation_price"] is not None and (
        inv_raw is None
        or (ltp is not None and (inv_raw <= 0 or inv_raw >= ltp))
        or (pb_entry is not None and inv_raw >= pb_entry)
        or (floor_stop is not None and inv_raw > floor_stop)
    ):
        item["invalidation_price"] = plan["invalidation_price"]

    if plan["entry_zone"] and _needs_entry_zone_fix(str(item.get("entry_zone") or "").strip(), ltp):
        item["entry_zone"] = plan["entry_zone"]

    # Check if the effective entry_zone is a "Pullback near X" so R:R and stop match it
    eff_ez = str(item.get("entry_zone") or "")
    m_pb = re.search(r"pullback\s+(?:near|around|at)\s+(?:₹|rs\.?\s*|inr\s*)?(\d[\d,]*(?:\.\d+)?)", eff_ez, re.IGNORECASE)
    eff_pb_ref = float(m_pb.group(1).replace(",", "")) if m_pb else None
    if eff_pb_ref is not None and plan["invalidation_price"] is not None:
        eff_inv_chk = _to_float(item.get("invalidation_price"))
        if eff_inv_chk is None or eff_inv_chk >= eff_pb_ref:
            item["invalidation_price"] = plan["invalidation_price"]

    existing_prose = str(item.get("revisit_trigger") or "").strip()
    existing_rule = item.get("trigger_rule")
    pct50 = _to_float(ut.get("pct_vs_dma50"))
    already_satisfied = _is_trigger_already_satisfied(existing_rule, ltp, ut) or bool(
        existing_prose and _ABOVE_50DMA_RE.search(existing_prose) and pct50 is not None and pct50 >= 0.0
    )
    plan_rule_ok = (
        plan["trigger_rule"] is not None
        and not _is_trigger_already_satisfied(plan["trigger_rule"], ltp, ut)
    )
    if already_satisfied and plan_rule_ok:
        item["trigger_rule"] = plan["trigger_rule"]
        item["revisit_trigger"] = plan["revisit_trigger"]
        item["trigger_replaced_reason"] = "already_satisfied_at_ltp"
    elif plan["trigger_rule"] is not None and _needs_trigger_fix(existing_prose, existing_rule, ut):
        item["trigger_rule"] = plan["trigger_rule"]
        item["revisit_trigger"] = plan["revisit_trigger"]

    # Attach objective target & R:R fields cleanly when missing
    if item.get("target_price") in (None, ""):
        item["target_price"] = plan.get("target_price")
    if item.get("target_source") in (None, ""):
        item["target_source"] = plan.get("target_source")
    rr_base = eff_pb_ref if (eff_pb_ref is not None and (ltp is None or 0 < eff_pb_ref < ltp)) else ltp
    if rr_base is not None and rr_base > 0:
        eff_inv = _to_float(item.get("invalidation_price"))
        eff_tgt = _to_float(item.get("target_price"))
        risk_pct, reward_pct, rr_ratio = _compute_rr(rr_base, eff_inv, eff_tgt)
        # Deterministic repaired levels supersede any stale LLM risk/reward numbers.
        item["risk_pct"] = risk_pct
        item["reward_pct"] = reward_pct
        item["rr_ratio"] = rr_ratio
    else:
        risk_pct, reward_pct, rr_ratio = plan.get("risk_pct"), plan.get("reward_pct"), plan.get("rr_ratio")
        if item.get("risk_pct") is None:
            item["risk_pct"] = risk_pct
        if item.get("reward_pct") is None:
            item["reward_pct"] = reward_pct
        if item.get("rr_ratio") is None:
            item["rr_ratio"] = rr_ratio

    eff_entry = rr_base if rr_base is not None else ltp
    item["partial_exits"] = compute_partial_exit_plan(eff_entry, _to_float(item.get("invalidation_price")), _to_float(item.get("target_price")))
    item["entry_discipline"] = evaluate_entry_discipline(bundle, {**plan, "entry_zone": str(item.get("entry_zone") or plan.get("entry_zone") or "")})
    item["business_score"] = q["business_score"]
    item["business_grade"] = q["business_grade"]
    item["business_ownable"] = q["business_ownable"]
    item["business_sector_note"] = q.get("business_sector_note", "")
    item["timing_score"] = q["timing_score"]
    item["timing_label"] = q["timing_label"]
    # Keep ACT_NOW consistent with execution discipline: breached entry zones belong on CORE_WATCH
    eff_bucket = q["two_score_bucket"]
    if eff_bucket == "ACT_NOW" and str((item.get("entry_discipline") or {}).get("status") or "").upper() == "WAIT_ENTRY_ZONE_BREACHED":
        eff_bucket = "CORE_WATCH"
    item["two_score_bucket"] = eff_bucket
    val_obj = bundle.get("valuation") if isinstance(bundle.get("valuation"), dict) else {}
    val_up = _to_float(val_obj.get("expected_upside_pct"))
    val_ok = (str(val_obj.get("verdict") or "").upper() == "UNDERVALUED") or (val_up is not None and val_up >= 15.0)
    red_codes = {str(f.get("code") or "") for f in (bundle.get("red_flags") or []) if isinstance(f, dict)}
    item["accumulation_hint"] = (
        "STARTER_TRANCHE_ELIGIBLE"
        if (
            eff_bucket == "CORE_WATCH"
            and int(q["business_score"]) >= 75
            and val_ok
            and "FALLING_KNIFE" not in red_codes
            and not q.get("surveillance_cap")
            and not q.get("corp_action_suspect")
            and not bool((bundle.get("forensics") or {}).get("has_critical"))
        )
        else ""
    )
    item["consensus_reference"] = plan.get("consensus_reference")
    item["consensus_gap_pct"] = plan.get("consensus_gap_pct")
    item["multibagger_profile"] = assess_multibagger_profile(bundle)
    item["sleeve_hurdle"] = evaluate_sleeve_hurdle(
        horizon if horizon != "auto" else q["track"],
        avg_tv_cr_20d=_to_float(ut.get("avg_tv_cr_20d")),
        rr_ratio=_to_float(item.get("rr_ratio")),
        regime_stance=str((regime or {}).get("stance") or "NEUTRAL"),
    )
    return item
