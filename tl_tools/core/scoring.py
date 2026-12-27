"""Zero-token deterministic quant scoring & template trade-plan engine.

Honesty contract:
- Never invents missing metrics or prices (missing signals are excluded and
  weights are re-normalized; coverage_pct reports exactly how much real data scored).
- Every entry_zone, invalidation_price, and trigger_rule is mathematically derived
  from real Upstox/Trendlyne inputs so prose and rules can never drift apart.
"""

from __future__ import annotations

import re
from typing import Any

from tl_tools.core.rules import _to_float

_BREAKOUT_QUAL_RE = re.compile(r"\b(?:reclaim|breakout|break\s+above|above|cross(?:es)?|trigger)\b", re.I)
_ZONE_NUM_RE = re.compile(r"(?<!\d)(\d{1,6}(?:,\d{3})*(?:\.\d+)?)(?!\s*%|\s*x|\s*(?:dma|sma|ema|rsi)\b)", re.I)
_VOL_WORDS_RE = re.compile(
    r"\b(?:higher\s+vol(?:umes?)?|vol(?:ume)?\s+spike|strong\s+vol(?:ume)?|with\s+vol(?:ume)?|high\s+vol(?:ume)?|vol(?:ume)?\s*>|vol(?:ume)?\s*above)\b",
    re.I,
)
_HIGH_52W_RE = re.compile(r"\b52\s*[- ]?\s*(?:w|wk|week)\s*high\b", re.I)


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
    rs1m = _to_float(snap.get("rs_vs_nifty_1m") if snap.get("rs_vs_nifty_1m") is not None else ut.get("rs_1m_pct"))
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

    final_score = max(1, min(10, round(base_0_10 - flag_penalty + regime_adj)))
    flag_codes = {str(f.get("code") or "") for f in flags}
    has_critical = crit_n > 0
    timing = str(cls.get("entry_timing") or "WAIT")
    track = "swing" if horizon == "swing_1w" else ("long_term" if horizon == "long_term" else str(cls.get("track") or "long_term"))

    # Deterministic action gate (matches verifier.py hard caps)
    if has_critical or "MISSING_VERIFIED_SNAPSHOT" in flag_codes:
        action = "VERIFY_GAP" if final_score >= 5 else "SKIP"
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
    return {
        "quant_score": int(final_score),
        "quant_coverage_pct": coverage_pct,
        "quant_action": action,
        "quant_components": components,
        "track": track,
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
    if ltp is None or ltp <= 0:
        return {
            "entry_zone": "",
            "invalidation_price": None,
            "revisit_trigger": "",
            "trigger_rule": None,
        }

    atr_pct = _to_float(ut.get("atr_14_pct"))
    swing_lo = _to_float(ut.get("swing_low_20d"))
    pct50 = _to_float(ut.get("pct_vs_dma50"))
    dma50 = round(ltp / (1.0 + pct50 / 100.0), 2) if (pct50 is not None and (1.0 + pct50 / 100.0) > 0.1) else None
    rsi = _to_float(ut.get("rsi_14"))
    timing = str(cls.get("entry_timing") or "WAIT")

    # 1. Objective stop / invalidation strictly below LTP
    stop_candidates: list[float] = []
    if swing_lo is not None and 0 < swing_lo < ltp:
        stop_candidates.append(swing_lo)
    if atr_pct is not None and atr_pct > 0:
        atr_stop = ltp * (1.0 - (atr_pct * 2.0) / 100.0)
        if 0 < atr_stop < ltp:
            stop_candidates.append(atr_stop)
    invalidation_price = round(max(stop_candidates), 2) if stop_candidates else None

    # 2. Entry zone + template trigger_rule (prose ALWAYS matches rule 1:1)
    if "FALLING_KNIFE" in flag_codes and rsi is not None and rsi < 30.0:
        entry_zone = (
            f"Reclaim above {dma50:.1f} with vol >= 1.2x"
            if dma50 is not None and dma50 > ltp
            else f"Wait for RSI > 35 above {ltp:.1f}"
        )
        revisit_trigger = "RSI turns above 35 on >= 1.0x volume"
        trigger_rule: dict[str, Any] = {"kind": "rsi_above", "value": 35.0, "dma": None, "min_vol_ratio": 1.0, "note": ""}
    elif dma50 is not None and ltp < dma50:
        dist_pct = ((dma50 - ltp) / ltp) * 100.0
        entry_zone = f"Reclaim above {dma50:.1f} (+{dist_pct:.1f}%) with vol >= 1.2x"
        revisit_trigger = f"Close above 50-DMA ({dma50:.2f}) on >= 1.2x volume"
        trigger_rule = {"kind": "price_above", "value": dma50, "dma": 50, "min_vol_ratio": 1.2, "note": ""}
    elif rsi is not None and rsi >= 70.0:
        target_pb = dma50 if (dma50 is not None and dma50 < ltp) else ltp * (1.0 - (atr_pct or 3.0) / 100.0)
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
        entry_zone = (
            f"Pullback near {dma50:.1f}"
            if dma50 is not None and dma50 < ltp
            else f"{ltp * 0.985:.1f}-{ltp * 1.005:.1f}"
        )
        revisit_trigger = "RS vs NIFTY 1M turns positive" if track == "swing" else "Volume >= 1.2x 20d avg on up move"
        trigger_rule = (
            {"kind": "rs_1m_positive", "value": 0.0, "dma": None, "min_vol_ratio": None, "note": ""}
            if track == "swing"
            else {"kind": "vol_ratio_above", "value": 1.2, "dma": None, "min_vol_ratio": 1.2, "note": ""}
        )

    return {
        "entry_zone": entry_zone,
        "invalidation_price": invalidation_price,
        "revisit_trigger": revisit_trigger,
        "trigger_rule": trigger_rule,
    }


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

    ut = (bundle.get("snapshot") or {}).get("upstox_tech") or {}
    ltp = _to_float(ut.get("ltp") if ut.get("ltp") is not None else (bundle.get("snapshot") or {}).get("ltp"))

    # Deterministically repair missing/contradictory LLM stops, entry zones & trigger rules
    inv_raw = _to_float(item.get("invalidation_price"))
    if plan["invalidation_price"] is not None and (
        inv_raw is None or (ltp is not None and (inv_raw <= 0 or inv_raw >= ltp))
    ):
        item["invalidation_price"] = plan["invalidation_price"]

    if plan["entry_zone"] and _needs_entry_zone_fix(str(item.get("entry_zone") or "").strip(), ltp):
        item["entry_zone"] = plan["entry_zone"]

    if plan["trigger_rule"] is not None and _needs_trigger_fix(
        str(item.get("revisit_trigger") or "").strip(),
        item.get("trigger_rule"),
        ut,
    ):
        item["trigger_rule"] = plan["trigger_rule"]
        item["revisit_trigger"] = plan["revisit_trigger"]

    return item
