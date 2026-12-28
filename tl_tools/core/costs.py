"""Deterministic Indian equity delivery cost, slippage & liquidity model.

Pure Python, zero LLM tokens. Models NSE/BSE delivery charges (STT, exchange
transaction, SEBI, stamp duty, DP charge, GST) plus spread + sqrt-participation
market impact. All assumptions are explicit in returned dicts and never hidden.
"""

from __future__ import annotations

import math
from typing import Any

DEFAULT_COST_MODEL: dict[str, Any] = {
    "stt_delivery_rate": 0.001,  # 0.10% each leg (delivery)
    "exchange_rate_nse": 0.0000297,  # 0.00297% NSE equity delivery
    "exchange_rate_bse": 0.0000375,  # 0.00375% BSE equity delivery
    "sebi_rate": 0.000001,  # Rs 10 per crore
    "stamp_rate_buy": 0.00015,  # 0.015% buy only
    "brokerage_flat_inr": 0.0,
    "brokerage_pct": 0.0,
    "dp_charge_inr": 15.0,  # per sell scrip/day (discount broker)
    "gst_rate": 0.18,
    "spread_bps": 10.0,
    "impact_coeff": 0.5,
    "atr_fallback_pct": 2.0,
    "unknown_adv_slippage_bps": 100.0,
    "max_slippage_bps": 500.0,
    "max_adv_participation_pct": 0.05,
}


def _finite_nonnegative(val: Any, name: str) -> float:
    if isinstance(val, bool):
        raise ValueError(f"{name} must be numeric")
    try:
        num = float(val)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be numeric") from exc
    if not math.isfinite(num) or num < 0:
        raise ValueError(f"{name} must be finite and >= 0")
    return num


def _model(overrides: dict[str, Any] | None) -> dict[str, Any]:
    out = dict(DEFAULT_COST_MODEL)
    if overrides:
        out.update(overrides)
    return out


def compute_leg_charges(
    turnover_inr: float,
    *,
    side: str,
    exchange: str = "NSE",
    model: dict[str, Any] | None = None,
    dp_charge_inr: float | None = None,
) -> dict[str, float]:
    """Compute statutory + broker charges for one delivery leg (BUY or SELL)."""
    m = _model(model)
    turnover = _finite_nonnegative(turnover_inr, "turnover_inr")
    side_u = str(side or "").strip().upper()
    if side_u not in ("BUY", "SELL"):
        raise ValueError("side must be BUY or SELL")
    ex_u = str(exchange or "NSE").strip().upper()
    if ex_u not in ("NSE", "BSE"):
        raise ValueError("exchange must be NSE or BSE")
    if turnover == 0:
        return {"brokerage": 0.0, "stt": 0.0, "exchange": 0.0, "sebi": 0.0, "stamp": 0.0, "dp": 0.0, "gst": 0.0, "total": 0.0}

    brokerage = max(
        float(m["brokerage_flat_inr"]),
        turnover * float(m["brokerage_pct"]),
    )
    stt = turnover * float(m["stt_delivery_rate"])
    exchange_rate = float(m["exchange_rate_nse"] if ex_u == "NSE" else m["exchange_rate_bse"])
    exchange_fee = turnover * exchange_rate
    sebi = turnover * float(m["sebi_rate"])
    stamp = turnover * float(m["stamp_rate_buy"]) if side_u == "BUY" else 0.0
    dp = 0.0
    if side_u == "SELL":
        dp_val = m["dp_charge_inr"] if dp_charge_inr is None else dp_charge_inr
        dp = _finite_nonnegative(dp_val, "dp_charge_inr")
    gst_base = brokerage + exchange_fee + sebi + dp
    gst = gst_base * float(m["gst_rate"])
    total = brokerage + stt + exchange_fee + sebi + stamp + dp + gst
    return {
        "brokerage": round(brokerage, 4),
        "stt": round(stt, 4),
        "exchange": round(exchange_fee, 4),
        "sebi": round(sebi, 6),
        "stamp": round(stamp, 4),
        "dp": round(dp, 4),
        "gst": round(gst, 4),
        "total": round(total, 4),
    }


def round_trip_cost_pct(
    entry_px: float,
    exit_px: float,
    qty: float,
    *,
    exchange: str = "NSE",
    model: dict[str, Any] | None = None,
) -> float:
    """Round-trip statutory/brokerage percentage of entry turnover (taxes excluded)."""
    ep = _finite_nonnegative(entry_px, "entry_px")
    xp = _finite_nonnegative(exit_px, "exit_px")
    q = _finite_nonnegative(qty, "qty")
    if ep <= 0 or q <= 0:
        raise ValueError("entry_px and qty must be > 0")
    buy = compute_leg_charges(ep * q, side="BUY", exchange=exchange, model=model)
    sell = compute_leg_charges(xp * q, side="SELL", exchange=exchange, model=model)
    return round(((buy["total"] + sell["total"]) / (ep * q)) * 100.0, 6)


def compute_slippage_bps(
    *,
    adv_inr: float | None,
    order_value_inr: float,
    atr_pct: float | None,
    spread_bps: float | None = None,
    impact_coeff: float | None = None,
    model: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Spread + sqrt-participation impact slippage estimate (bps per side)."""
    m = _model(model)
    order_val = _finite_nonnegative(order_value_inr, "order_value_inr")
    spread = float(m["spread_bps"] if spread_bps is None else spread_bps)
    coeff = float(m["impact_coeff"] if impact_coeff is None else impact_coeff)
    cap = float(m["max_slippage_bps"])
    half_spread = max(0.0, spread / 2.0)

    adv_ok = False
    if adv_inr is not None and not isinstance(adv_inr, bool):
        try:
            adv_num = float(adv_inr)
            adv_ok = math.isfinite(adv_num) and adv_num > 0
        except (TypeError, ValueError):
            adv_ok = False
    if not adv_ok:
        total = min(cap, max(half_spread, float(m["unknown_adv_slippage_bps"])))
        return {
            "total_bps": round(total, 2),
            "spread_bps": round(half_spread, 2),
            "impact_bps": round(max(0.0, total - half_spread), 2),
            "participation_pct": None,
            "atr_pct": None if atr_pct is None else round(float(atr_pct), 2),
            "atr_assumed": atr_pct is None,
            "basis": "unknown_adv_conservative",
        }

    adv = float(adv_inr)
    participation = order_val / adv if adv > 0 else 0.0
    atr_assumed = atr_pct is None or not math.isfinite(float(atr_pct)) or float(atr_pct) <= 0
    atr_use = float(m["atr_fallback_pct"]) if atr_assumed else float(atr_pct)
    impact = 10000.0 * max(coeff, 0.0) * (atr_use / 100.0) * math.sqrt(max(participation, 0.0))
    total = min(cap, half_spread + impact)
    return {
        "total_bps": round(total, 2),
        "spread_bps": round(half_spread, 2),
        "impact_bps": round(max(0.0, total - half_spread), 2),
        "participation_pct": round(participation * 100.0, 4),
        "atr_pct": round(atr_use, 2),
        "atr_assumed": atr_assumed,
        "basis": "adv_model",
    }


def apply_fill_price(price: float, side: str, slippage_bps: float) -> float:
    """Apply adverse slippage to a reference price for BUY/SELL."""
    p = _finite_nonnegative(price, "price")
    side_u = str(side or "").strip().upper()
    if side_u not in ("BUY", "SELL"):
        raise ValueError("side must be BUY or SELL")
    slip = _finite_nonnegative(slippage_bps, "slippage_bps") / 10000.0
    if p == 0:
        return 0.0
    return round(p * (1.0 + slip if side_u == "BUY" else 1.0 - slip), 4)


def max_position_value_inr(adv_inr: float | None, model: dict[str, Any] | None = None) -> float | None:
    """Maximum position value as a fraction of 20d average traded value (INR)."""
    m = _model(model)
    if adv_inr is None or isinstance(adv_inr, bool):
        return None
    try:
        adv = float(adv_inr)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(adv) or adv <= 0:
        return None
    return round(adv * float(m["max_adv_participation_pct"]), 2)
