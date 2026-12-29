"""Deterministic point-in-time money-flow inference from PIT snapshots (zero network/LLM)."""

from __future__ import annotations

import math
from datetime import date
from typing import Any

import config

FLOW_STATES = ("ACCUMULATION", "NEUTRAL", "DISTRIBUTION", "UNKNOWN")

DEFAULT_LOOKBACK_DAYS = 30
DEFAULT_MAX_SNAPSHOT_AGE_DAYS = 45
DEFAULT_MIN_SIGNAL_FAMILIES = 2
DEFAULT_FLOW_STATE_THRESHOLD = 0.25


def _num(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _norm_key(k: Any) -> str:
    return " ".join(str(k).strip().lower().replace("-", " ").split())


def _payload_map(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    out: dict[str, Any] = {}
    metrics = payload.get("metrics")
    if isinstance(metrics, dict):
        for k, v in metrics.items():
            out[_norm_key(k)] = v
    for k, v in payload.items():
        if k == "metrics":
            continue
        out[_norm_key(k)] = v
    return out


def _pick_num(payload: Any, keys: tuple[str, ...]) -> tuple[float | None, str]:
    pm = _payload_map(payload)
    for key in keys:
        v = _num(pm.get(_norm_key(key)))
        if v is not None:
            return v, key
    return None, ""


def _parse_day(val: Any) -> date | None:
    s = str(val or "").strip()[:10]
    if not s:
        return None
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def _recent_history(
    pit_store: Any,
    ticker: str,
    feature: str,
    as_of: str | None,
    max_age_days: int,
    lookback_days: int,
) -> tuple[list[dict[str, Any]], bool, str | None]:
    """Return fresh history rows (newest first), stale flag, and optional error string."""
    if pit_store is None:
        return [], False, None
    query_as_of = as_of
    if as_of and len(str(as_of).strip()) <= 10:
        # PITStore compares knowledge_time strings; include same-day snapshots explicitly.
        query_as_of = f"{str(as_of).strip()}T23:59:59"
    try:
        rows = pit_store.get_history(ticker, feature, as_of=query_as_of, limit=30)
    except Exception as exc:
        return [], False, f"pit_history_error:{type(exc).__name__}"
    ref = _parse_day(as_of) or date.today()
    window_days = max(1, min(int(max_age_days or 0) or DEFAULT_MAX_SNAPSHOT_AGE_DAYS, int(lookback_days or 0) or DEFAULT_LOOKBACK_DAYS))
    fresh: list[dict[str, Any]] = []
    stale = False
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        vt = _parse_day(r.get("valid_time") or r.get("knowledge_time"))
        if vt is None:
            continue
        age = (ref - vt).days
        if age > window_days or age < 0:
            stale = True
            continue
        fresh.append(r)
    return fresh, stale, None


def _explicit_delta(history: list[dict[str, Any]], keys: tuple[str, ...]) -> tuple[float | None, str, str | None]:
    if not history:
        return None, "", None
    latest = history[0]
    v, field = _pick_num(latest.get("payload"), keys)
    if v is not None:
        return v, field, str(latest.get("valid_time") or latest.get("knowledge_time") or "")[:10]
    return None, "", None


def _level_delta(history: list[dict[str, Any]], keys: tuple[str, ...]) -> tuple[float | None, str, str | None]:
    if len(history) < 2:
        return None, "", None
    v_new, field_new = _pick_num(history[0].get("payload"), keys)
    v_old, field_old = _pick_num(history[1].get("payload"), keys)
    if v_new is None or v_old is None:
        return None, "", None
    day = str(history[0].get("valid_time") or history[0].get("knowledge_time") or "")[:10]
    return v_new - v_old, field_new or field_old, day


def _family_delta(family: str, history: list[dict[str, Any]]) -> tuple[float | None, str, str | None, float]:
    """Return (delta, field, valid_day, polarity_threshold)."""
    if family == "fii_holding_change":
        d, f, day = _explicit_delta(history, ("fii_qoq_change", "fii_qoq", "fii_change_pp", "fii_holding_change"))
        if d is None:
            d, f, day = _level_delta(history, ("fii_pct", "fii_holding_pct", "fii"))
        return d, f, day, 0.2
    if family == "mf_holding_change":
        d, f, day = _explicit_delta(history, ("mf_qoq_change", "mf_qoq", "mf_change_pp", "mf_holding_change"))
        if d is None:
            d, f, day = _level_delta(history, ("mf_pct", "mf_holding_pct", "mf"))
        return d, f, day, 0.2
    if family == "promoter_holding_change":
        d, f, day = _explicit_delta(history, ("promoter_qoq_change", "promoter_qoq", "promoter_change_pp"))
        if d is None:
            d, f, day = _level_delta(history, ("promoter_pct", "promoter_holding_pct", "promoter"))
        return d, f, day, 0.2
    if family == "pledge_change":
        d, f, day = _explicit_delta(history, ("pledge_qoq", "promoter_pledge_change", "pledge_change_pp"))
        if d is None:
            d, f, day = _level_delta(history, ("promoter_pledge_pct", "promoter_pledge", "pledge_pct"))
        return d, f, day, 0.2
    if family == "delivery_trend":
        d, f, day = _explicit_delta(history, ("delivery_chg_pp", "delivery_trend", "delivery_change_pp"))
        if d is None:
            d, f, day = _level_delta(history, ("delivery_pct", "latest_delivery_pct"))
        return d, f, day, 0.5
    if family in ("insider_net_buy", "deals_net_buy"):
        d, f, day = _explicit_delta(history, ("net_value_cr", "net_buy_cr", "net_value", "net_cr"))
        if d is not None:
            return d, f, day, 0.1
        if not history:
            return None, "", None, 1.0
        pm = _payload_map(history[0].get("payload"))
        buys = next((_num(pm.get(k)) for k in ("promoter_open_mkt_buys", "promoter_buys", "buy_count", "buys", "buy_value_cr", "buy_cr") if _num(pm.get(k)) is not None), None)
        sells = next((_num(pm.get(k)) for k in ("promoter_disposals", "promoter_sells", "sell_count", "sells", "sell_value_cr", "sell_cr") if _num(pm.get(k)) is not None), None)
        if buys is None and sells is None:
            return None, "", None, 1.0
        day = str(history[0].get("valid_time") or history[0].get("knowledge_time") or "")[:10]
        return float(buys or 0.0) - float(sells or 0.0), "buy_minus_sell", day, 1.0
    if family == "consensus_target_revision":
        d, f, day = _explicit_delta(history, ("target_revision_pct", "revision_pct", "target_change_pct"))
        if d is not None:
            return d, f, day, 1.0
        if len(history) < 2:
            return None, "", None, 1.0
        new_v, field_new = _pick_num(history[0].get("payload"), ("target_price", "consensus_target", "target"))
        old_v, _ = _pick_num(history[1].get("payload"), ("target_price", "consensus_target", "target"))
        if new_v is None or old_v is None or old_v <= 0:
            return None, "", None, 1.0
        day = str(history[0].get("valid_time") or history[0].get("knowledge_time") or "")[:10]
        return ((new_v - old_v) / old_v) * 100.0, field_new or "target_price", day, 1.0
    return None, "", None, 1.0


_FAMILIES: tuple[dict[str, Any], ...] = (
    {"key": "fii_holding_change", "feature": "shareholding", "weight": 1.0, "direction": 1.0},
    {"key": "mf_holding_change", "feature": "shareholding", "weight": 1.0, "direction": 1.0},
    {"key": "promoter_holding_change", "feature": "shareholding", "weight": 1.3, "direction": 1.0},
    {"key": "pledge_change", "feature": "shareholding", "weight": 1.2, "direction": -1.0},
    {"key": "delivery_trend", "feature": "delivery", "weight": 0.8, "direction": 1.0},
    {"key": "insider_net_buy", "feature": "insider_sast", "weight": 0.9, "direction": 1.0},
    {"key": "consensus_target_revision", "feature": "consensus", "weight": 0.6, "direction": 1.0},
    {"key": "deals_net_buy", "feature": "deals", "weight": 0.5, "direction": 1.0},
)


def flow_snapshot_from_history(
    pit_store: Any,
    ticker: str,
    as_of: str | None = None,
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
    *,
    max_snapshot_age_days: int | None = None,
    min_signal_families: int | None = None,
) -> dict[str, Any]:
    """Infer ACCUMULATION/NEUTRAL/DISTRIBUTION/UNKNOWN from fresh PIT history only."""
    tk = str(ticker or "").strip().upper()
    max_age = int(max_snapshot_age_days if max_snapshot_age_days is not None else getattr(config, "FLOW_MAX_SNAPSHOT_AGE_DAYS", DEFAULT_MAX_SNAPSHOT_AGE_DAYS))
    min_families = int(min_signal_families if min_signal_families is not None else getattr(config, "FLOW_MIN_SIGNAL_FAMILIES", DEFAULT_MIN_SIGNAL_FAMILIES))
    threshold = float(getattr(config, "FLOW_STATE_THRESHOLD", DEFAULT_FLOW_STATE_THRESHOLD) or DEFAULT_FLOW_STATE_THRESHOLD)
    lookback = max(5, int(lookback_days or DEFAULT_LOOKBACK_DAYS))
    warnings: list[str] = []
    signals: list[dict[str, Any]] = []
    missing: list[str] = []
    stale_seen = False
    if pit_store is None or not tk:
        return {
            "ticker": tk,
            "as_of": str(as_of or ""),
            "lookback_days": lookback,
            "state": "UNKNOWN",
            "score": None,
            "signals": [],
            "missing": [f["key"] for f in _FAMILIES],
            "data_status": "NO_DATA",
            "evidence_refs": [],
            "summary": "Flow: UNKNOWN (no PIT store/ticker)",
            "warnings": ["pit_store_unavailable"],
        }
    for spec in _FAMILIES:
        history, stale, hist_err = _recent_history(pit_store, tk, spec["feature"], as_of, max_age, lookback)
        if hist_err:
            warnings.append(hist_err)
        stale_seen = stale_seen or stale
        delta, field, valid_day, thresh = _family_delta(spec["key"], history)
        if delta is None or field == "":
            missing.append(spec["key"])
            continue
        polarity = max(-1.0, min(1.0, (float(delta) / thresh) * float(spec["direction"]))) if thresh > 0 else 0.0
        signals.append(
            {
                "key": spec["key"],
                "feature": spec["feature"],
                "field": field,
                "delta": round(float(delta), 4),
                "polarity": round(polarity, 4),
                "weight": spec["weight"],
                "valid_time": valid_day or "",
                "stale": False,
            }
        )
    if len(signals) < max(1, min_families):
        data_status = "STALE" if (stale_seen and not signals) else ("NO_DATA" if not signals else "PARTIAL")
        if stale_seen and not signals:
            warnings.append("pit_snapshots_stale")
        return {
            "ticker": tk,
            "as_of": str(as_of or ""),
            "lookback_days": lookback,
            "state": "UNKNOWN",
            "score": None,
            "signals": signals,
            "missing": missing,
            "data_status": data_status,
            "evidence_refs": sorted({f"pit:{s['feature']}" for s in signals}),
            "summary": f"Flow: UNKNOWN ({len(signals)}/{len(_FAMILIES)} families present; need >= {max(1, min_families)})",
            "warnings": warnings,
        }
    total_w = sum(float(s["weight"]) for s in signals)
    score = sum(float(s["weight"]) * float(s["polarity"]) for s in signals) / total_w if total_w > 0 else 0.0
    for s in signals:
        s["contribution"] = round((float(s["weight"]) * float(s["polarity"])) / total_w, 4) if total_w > 0 else 0.0
    score = round(score, 4)
    state = "ACCUMULATION" if score >= threshold else ("DISTRIBUTION" if score <= -threshold else "NEUTRAL")
    data_status = "OK" if not missing else "PARTIAL"
    return {
        "ticker": tk,
        "as_of": str(as_of or ""),
        "lookback_days": lookback,
        "state": state,
        "score": score,
        "signals": signals,
        "missing": missing,
        "data_status": data_status,
        "evidence_refs": sorted({f"pit:{s['feature']}" for s in signals}),
        "summary": f"Flow: {state} (score {score:+.2f}; {len(signals)}/{len(_FAMILIES)} families present)",
        "warnings": warnings,
    }


def flow_state_from_history(
    pit_store: Any,
    ticker: str,
    as_of: str | None = None,
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
) -> str:
    return str(flow_snapshot_from_history(pit_store, ticker, as_of=as_of, lookback_days=lookback_days).get("state") or "UNKNOWN")


def market_flow_snapshot_from_context(market_ctx: dict[str, Any] | None) -> dict[str, Any]:
    ctx = market_ctx if isinstance(market_ctx, dict) else {}
    pulse = ctx.get("market_pulse") if isinstance(ctx.get("market_pulse"), dict) else ctx
    signals: list[dict[str, Any]] = []
    missing: list[str] = []
    # FII + DII net (Rs Cr)
    fii_dii = pulse.get("fii_dii_net_cr") if isinstance(pulse.get("fii_dii_net_cr"), dict) else {}
    fii_v, dii_v = _num(fii_dii.get("fii")), _num(fii_dii.get("dii"))
    if fii_v is not None or dii_v is not None:
        net = float(fii_v or 0.0) + float(dii_v or 0.0)
        signal = 1.0 if net >= 500.0 else (-1.0 if net <= -500.0 else 0.0)
        signals.append({"key": "fii_dii_net_cr", "value": net, "polarity": signal, "weight": 1.0})
    else:
        missing.append("fii_dii_net_cr")
    breadth = pulse.get("breadth") if isinstance(pulse.get("breadth"), dict) else {}
    ratio = _num(breadth.get("ratio"))
    if ratio is None:
        adv, dec = _num(breadth.get("advances")), _num(breadth.get("declines"))
        if adv is not None and dec is not None and dec > 0:
            ratio = adv / dec
    if ratio is not None:
        signal = 1.0 if ratio >= 1.2 else (-1.0 if ratio <= 0.8 else 0.0)
        signals.append({"key": "breadth_ratio", "value": round(ratio, 3), "polarity": signal, "weight": 1.0})
    else:
        missing.append("breadth")
    trend = pulse.get("nifty_trend") if isinstance(pulse.get("nifty_trend"), dict) else {}
    dma50 = _num(trend.get("pct_vs_dma50"))
    if dma50 is not None:
        signal = 1.0 if dma50 >= 0.5 else (-1.0 if dma50 <= -0.5 else 0.0)
        signals.append({"key": "nifty_vs_dma50", "value": dma50, "polarity": signal, "weight": 1.0})
    else:
        missing.append("nifty_trend")
    esb = pulse.get("equi_sector_breadth") if isinstance(pulse.get("equi_sector_breadth"), dict) else {}
    avg_gt = _num(esb.get("market_avg_gt_sma50_pct"))
    if avg_gt is not None:
        signal = 1.0 if avg_gt >= 55.0 else (-1.0 if avg_gt <= 40.0 else 0.0)
        signals.append({"key": "equi_sector_breadth", "value": avg_gt, "polarity": signal, "weight": 0.8})
    else:
        missing.append("equi_sector_breadth")
    if len(signals) < 2:
        return {
            "ticker": "__MARKET__", "state": "UNKNOWN", "score": None, "signals": signals,
            "missing": missing, "data_status": "NO_DATA" if not signals else "PARTIAL",
            "evidence_refs": [], "summary": f"Market Flow: UNKNOWN ({len(signals)}/4 indicators present)",
        }
    tw = sum(float(s["weight"]) for s in signals)
    score = round(sum(float(s["weight"]) * float(s["polarity"]) for s in signals) / tw, 4) if tw > 0 else 0.0
    state = "ACCUMULATION" if score >= 0.25 else ("DISTRIBUTION" if score <= -0.25 else "NEUTRAL")
    return {
        "ticker": "__MARKET__", "state": state, "score": score, "signals": signals,
        "missing": missing, "data_status": "OK" if not missing else "PARTIAL",
        "evidence_refs": ["market_pulse"], "summary": f"Market Flow: {state} (score {score:+.2f}; {len(signals)}/4 indicators)",
    }


def market_flow_state_from_context(market_ctx: dict[str, Any] | None) -> str:
    return str(market_flow_snapshot_from_context(market_ctx).get("state") or "UNKNOWN")


def format_flow_brief(snapshot: dict[str, Any] | None) -> str:
    if not isinstance(snapshot, dict) or not snapshot:
        return "Flow: UNKNOWN (no data)"
    state = str(snapshot.get("state") or "UNKNOWN")
    score = snapshot.get("score")
    sigs = snapshot.get("signals") if isinstance(snapshot.get("signals"), list) else []
    score_txt = f"{float(score):+.2f}" if isinstance(score, (int, float)) else "n/a"
    return f"Flow: {state} (score {score_txt}, {len(sigs)} signal(s), status {snapshot.get('data_status', 'UNKNOWN')})"
