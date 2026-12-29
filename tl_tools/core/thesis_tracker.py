"""Pure deterministic thesis sell-state machine, corporate-action guard & P&L math.

Zero SQLite/network/LLM imports. Callers persist results via BenchTracker/ThesisStore.
"""

from __future__ import annotations

import math
import re
from datetime import date, datetime, timedelta
from typing import Any

import config
from tl_tools.core.corp_actions import PRICE_AFFECTING_TYPES

TERMINAL_STATUSES = {"EXIT", "THESIS_BROKEN", "TIME_STOP", "ROTATE", "ARCHIVED"}
STATUS_PRIORITY = {
    "THESIS_BROKEN": 1,
    "EXIT": 2,
    "TIME_STOP": 3,
    "ROTATE": 4,
    "TRIM": 5,
    "WATCH": 6,
    "ON_TRACK": 7,
    "REVIEW": 8,
}
STATUS_ORDER_KEYS = ("THESIS_BROKEN", "EXIT", "TIME_STOP", "ROTATE", "TRIM", "WATCH", "ON_TRACK", "REVIEW")

HORIZON_RULES: dict[str, dict[str, Any]] = {
    "swing_1w": {
        "stop_pct": 7.0, "trail_dd_pct": 8.0, "trend_dma": 20, "trend_break_pct": 1.5,
        "profit_rsi": 76.0, "profit_ext_pct": 18.0, "profit_dma": 20, "stale_wait_days": 30,
        "hold_time_stop_days": 10, "fundamental_stale_days": 45,
    },
    "positional_1m": {
        "stop_pct": 11.0, "trail_dd_pct": 12.0, "trend_dma": 50, "trend_break_pct": 1.5,
        "profit_rsi": 78.0, "profit_ext_pct": 25.0, "profit_dma": 50, "stale_wait_days": 60,
        "hold_time_stop_days": 0, "fundamental_stale_days": 35,
    },
    "long_term": {
        "stop_pct": 18.0, "trail_dd_pct": 20.0, "trend_dma": 200, "trend_break_pct": 3.0,
        "profit_rsi": 80.0, "profit_ext_pct": 35.0, "profit_dma": 50, "stale_wait_days": 90,
        "hold_time_stop_days": 0, "fundamental_stale_days": 35,
    },
}

_HORIZON_DAYS = {"swing_1w": 10, "positional_1m": 30, "long_term": 180, "auto": 90}
_HARD_CONTRADICTION_RE = re.compile(
    r"(guidance\s*(?:cut|lower|reduc|withdraw)|cfo|auditor|resign|regulatory|sebi|probe|ban|penalt|"
    r"pledge|default|fraud|insider.{0,12}sell|promoter.{0,12}sell|credit\s*downgrade|downgrade|"
    r"earnings\s*quality|going\s*concern|order\s*cancel)",
    re.I,
)
_NEG_POLARITIES = {"negative", "bearish", "risk"}
_TARGET_RE = re.compile(r"^\s*(>=|<=|>|<|=)?\s*(-?\d+(?:\.\d+)?)\s*%?\s*$")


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


def _parse_date(val: Any) -> date | None:
    s = str(val or "").strip()[:10]
    if not s:
        return None
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def rules_for(horizon: str, is_cyclical: bool = False) -> dict[str, Any]:
    hz = horizon if horizon in HORIZON_RULES else "long_term"
    r = dict(HORIZON_RULES[hz])
    if is_cyclical:
        r["stop_pct"] = max(5.0, float(r["stop_pct"]) - 3.0)
        r["trail_dd_pct"] = min(float(r["trail_dd_pct"]), 15.0)
        r["profit_rsi"] = min(float(r["profit_rsi"]), 75.0)
        r["fundamental_stale_days"] = min(int(r["fundamental_stale_days"]), 30)
    return r


def _corp_action_info(
    corp_action_ctx: dict[str, Any] | None,
    position: dict[str, Any],
    evidence: dict[str, Any],
    eval_date: str,
) -> dict[str, Any]:
    ctx = corp_action_ctx if isinstance(corp_action_ctx, dict) else {}
    status = str(ctx.get("status") or "NONE").upper()
    typ = str(ctx.get("type") or "").upper()
    price_affecting = bool(ctx.get("price_affecting")) or typ in PRICE_AFFECTING_TYPES or bool(typ)
    # Fail closed: only an explicit adjusted=True/status=ADJUSTED clears the guard.
    pos_flags_early = position.get("thesis_flags") or []
    ev_flags_early = evidence.get("flags") or []
    adjusted = bool(ctx.get("adjusted")) or status == "ADJUSTED" or (
        isinstance(pos_flags_early, list) and "CORP_ACTION_ADJUSTED" in pos_flags_early
    ) or (
        isinstance(ev_flags_early, list) and "CORP_ACTION_ADJUSTED" in ev_flags_early
    )
    ex_date = str(ctx.get("ex_date") or "")[:10]
    jump_date = str(ctx.get("jump_date") or "")[:10]
    jump_pct = _num(ctx.get("observed_jump_pct"))
    reasons: list[str] = []
    if not adjusted:
        if price_affecting and ex_date and ex_date <= eval_date:
            reasons.append("ex_date_unadjusted")
        if jump_date and jump_pct is not None and abs(jump_pct) >= 22.0:
            d_jump = _parse_date(jump_date)
            d_eval = _parse_date(eval_date)
            if d_jump is None or d_eval is None or (0 <= (d_eval - d_jump).days <= 5):
                reasons.append("price_jump_unadjusted")
    if bool(evidence.get("corp_action_suspect")):
        reasons.append("corp_action_suspect")
    if str(position.get("data_status") or "").upper() == "CHECK_CORP_ACTION":
        reasons.append("bench_corp_action_alert")
    pos_flags = position.get("thesis_flags") or []
    ev_flags = evidence.get("flags") or []
    if isinstance(pos_flags, list) and "CORP_ACTION_ADJUST_NEEDED" in pos_flags:
        reasons.append("flag_persisted")
    if isinstance(ev_flags, list) and "CORP_ACTION_ADJUST_NEEDED" in ev_flags:
        reasons.append("flag_persisted")
    # Any persisted/evidence alert is fail-closed unless explicitly marked adjusted.
    active = bool(reasons) and not adjusted
    return {
        "guard_active": active,
        "status": status if status != "NONE" or not active else "SUSPECT",
        "type": typ,
        "ratio": str(ctx.get("ratio") or ""),
        "ex_date": ex_date,
        "jump_date": jump_date,
        "observed_jump_pct": jump_pct,
        "adjusted": adjusted,
        "source": str(ctx.get("source") or "none"),
        "reasons": list(dict.fromkeys(reasons)),
        "flags": ["CORP_ACTION_ADJUST_NEEDED"] if active else [],
    }


def _corp_unadjusted_for_pnl(corp_action_ctx: dict[str, Any] | None) -> bool:
    ctx = corp_action_ctx if isinstance(corp_action_ctx, dict) else {}
    status = str(ctx.get("status") or "NONE").upper()
    typ = str(ctx.get("type") or "").upper()
    if bool(ctx.get("adjusted")) or status in ("ADJUSTED",):
        return False
    price_affecting = bool(ctx.get("price_affecting")) or typ in PRICE_AFFECTING_TYPES
    if not price_affecting:
        return False
    return status in ("VERIFIED", "SUSPECT", "RATIO_MISMATCH", "UNAVAILABLE") or bool(
        ctx.get("ex_date") or ctx.get("jump_date")
    )


def _kpi_met_from_observation(obs: dict[str, Any], kpi_def: dict[str, Any] | None) -> bool | None:
    met = obs.get("met")
    if isinstance(met, bool):
        return met
    val = _num(obs.get("value"))
    if val is None or not isinstance(kpi_def, dict):
        return None
    target_raw = kpi_def.get("target")
    if isinstance(target_raw, (int, float)) and not isinstance(target_raw, bool):
        return val >= float(target_raw)
    m = _TARGET_RE.match(str(target_raw or ""))
    if not m:
        return None
    op = m.group(1) or ">="
    target = float(m.group(2))
    if op == ">=":
        return val >= target
    if op == ">":
        return val > target
    if op == "<=":
        return val <= target
    if op == "<":
        return val < target
    return abs(val - target) <= 0.01


def evaluate_thesis_state(
    thesis: dict[str, Any],
    position: dict[str, Any],
    evidence: dict[str, Any],
    events: list[dict[str, Any]] | None = None,
    market_ctx: dict[str, Any] | None = None,
    now_ist: datetime | None = None,
    *,
    flow_state: str | None = None,
    corp_action_ctx: dict[str, Any] | None = None,
    horizon_rules: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Pure deterministic sell-state evaluation (HOLD/WATCH/TRIM/EXIT/THESIS_BROKEN/TIME_STOP/ROTATE)."""
    t = thesis if isinstance(thesis, dict) else {}
    p = position if isinstance(position, dict) else {}
    ev = evidence if isinstance(evidence, dict) else {}
    evs = [e for e in (events or []) if isinstance(e, dict)]
    now = now_ist or datetime.now()
    eval_date = now.date().isoformat()
    now_iso = now.isoformat(timespec="seconds")
    ticker = str(t.get("ticker") or p.get("ticker") or "").strip().upper()
    thesis_id = str(t.get("thesis_id") or p.get("thesis_id") or "")
    current_status = str(p.get("thesis_status") or t.get("status") or "ACTIVE").strip().upper()
    flow_used = str(flow_state or ev.get("flow_state") or "UNKNOWN").upper()
    corp = _corp_action_info(corp_action_ctx, p, ev, eval_date)
    corp_guard = bool(corp.get("guard_active"))

    # Flags are recomputed fresh each run; CORP_ACTION_ADJUST_NEEDED only survives while guard active.
    base_flags = [str(x) for x in (p.get("thesis_flags") or []) if x and str(x) != "CORP_ACTION_ADJUST_NEEDED"]
    flags: list[str] = list(dict.fromkeys(base_flags))
    if corp_guard and "CORP_ACTION_ADJUST_NEEDED" not in flags:
        flags.append("CORP_ACTION_ADJUST_NEEDED")
    rule_hits: list[dict[str, Any]] = []
    invalidation_hits: list[dict[str, Any]] = []
    exit_rule_hits: list[dict[str, Any]] = []
    kpi_updates: list[dict[str, Any]] = []
    catalyst_updates: list[dict[str, Any]] = []
    data_gaps: list[str] = []
    warnings: list[str] = []
    suggested_actions: list[dict[str, Any]] = []
    support_recovery = False
    profit_review = False

    def _add_flag(f: str) -> None:
        if f and f not in flags:
            flags.append(f)

    def _hit(
        rule_key: str,
        family: str,
        status_effect: str,
        action: str | None,
        detail: str,
        *,
        severity: str = "SOFT",
        tranche_pct: float | None = None,
        level: float | None = None,
        price_based: bool = False,
        event_ids: list[str] | None = None,
        evidence_refs: list[str] | None = None,
        blocked: bool = False,
        blocked_reason: str = "",
        detail_key: str = "",
    ) -> dict[str, Any]:
        prio = STATUS_PRIORITY.get(status_effect, 9)
        h = {
            "rule_key": rule_key,
            "family": family,
            "triggered": True,
            "confirmed": not blocked,
            "hard": severity.upper() == "HARD" and not blocked,
            "price_based": bool(price_based),
            "priority": prio,
            "status_effect": status_effect,
            "action": action,
            "tranche_pct": tranche_pct,
            "severity": severity.upper(),
            "detail": detail,
            "detail_key": detail_key or f"{rule_key}|{thesis_id}|{level if level is not None else ''}",
            "level": level,
            "event_ids": list(event_ids or []),
            "evidence_refs": list(evidence_refs or []),
            "blocked_by_corp_action": bool(blocked),
            "blocked_reason": blocked_reason,
        }
        rule_hits.append(h)
        return h

    if current_status in TERMINAL_STATUSES:
        return {
            "version": "thesis_state_v1",
            "ticker": ticker,
            "thesis_id": thesis_id,
            "as_of": eval_date,
            "current_status": current_status,
            "candidate_status": current_status,
            "status": current_status,
            "transitioned": False,
            "hard": False,
            "pending_status": "",
            "streak": 0,
            "primary_action": None,
            "suggested_actions": [],
            "rule_hits": [],
            "flags": flags,
            "kpi_updates": [],
            "catalyst_updates": [],
            "invalidation_hits": [],
            "exit_rule_hits": [],
            "corp_action": corp,
            "flow_state": flow_used,
            "data_status": "CORP_ACTION_ADJUST_NEEDED" if corp_guard else "OK",
            "data_gaps": [],
            "warnings": [],
        }

    close = _num(ev.get("close") if ev.get("close") is not None else ev.get("ltp"))
    ltp = _num(ev.get("ltp") if ev.get("ltp") is not None else close)
    dma_50 = _num(ev.get("dma_50"))
    dma_200 = _num(ev.get("dma_200"))
    rsi = _num(ev.get("rsi_14"))
    peak = _num(ev.get("peak_since_entry"))
    rules = horizon_rules if isinstance(horizon_rules, dict) else rules_for(str(t.get("horizon") or p.get("horizon") or "long_term"), bool(p.get("is_cyclical")))
    entry_px = _num(p.get("avg_cost")) or _num(p.get("user_entry_price")) or _num(t.get("entry_ltp"))
    executed = {str(x).strip().lower() for x in (p.get("executed_rule_keys") or ev.get("executed_rule_keys") or []) if str(x).strip()}
    executed_details = {str(x).strip().lower() for x in (p.get("executed_detail_keys") or ev.get("executed_detail_keys") or []) if str(x).strip()}
    executed_all = executed | executed_details
    if close is None:
        data_gaps.append("missing_close_ltp")

    def _price_hit(rule_key: str, family: str, status_effect: str, action: str, detail: str, *, level=None, tranche_pct=None, severity="HARD", detail_key="") -> dict[str, Any]:
        if corp_guard:
            _add_flag("PRICE_EXIT_BLOCKED_BY_CORP_ACTION")
            return _hit(
                rule_key, family, status_effect, action, detail, severity=severity,
                tranche_pct=tranche_pct, level=level, price_based=True,
                blocked=True, blocked_reason="CORP_ACTION_ADJUST_NEEDED", detail_key=detail_key,
            )
        _add_flag(f"{rule_key.upper()}_HIT" if status_effect == "EXIT" else f"{status_effect}_RULE_HIT")
        return _hit(rule_key, family, status_effect, action, detail, severity=severity, tranche_pct=tranche_pct, level=level, price_based=True, detail_key=detail_key)

    # ------------------------------------------------------------------
    # Precommitted exit rules
    # ------------------------------------------------------------------
    exit_rules = [r for r in (t.get("exit_rules") or []) if isinstance(r, dict)]
    hard_stop_level = None
    tp1_level = None
    for r in exit_rules:
        key = str(r.get("rule_key") or "").lower()
        kind = str(r.get("kind") or "").lower()
        lvl = _num(r.get("level"))
        tranche = _num(r.get("tranche_pct"))
        if kind in ("price_below",) or key == "hard_stop":
            if lvl is not None and (hard_stop_level is None or lvl > hard_stop_level):
                hard_stop_level = lvl
        if "tp1" in key and lvl is not None:
            tp1_level = lvl
        er_hit = {"rule_key": key, "kind": kind, "level": lvl, "tranche_pct": tranche, "hit": False, "blocked_by_corp_action": False, "consumed": key in executed}
        exit_rule_hits.append(er_hit)
        if not key and not kind:
            continue
        if kind in ("take_profit", "price_above"):
            if key in executed:
                continue
            if close is None or lvl is None:
                continue
            if close >= lvl:
                er_hit["hit"] = True
                tr = tranche if (tranche is not None and 0 < tranche <= 100) else 33.33
                flag = "TP1_REACHED" if "tp1" in key else ("TP2_REACHED" if "tp2" in key else f"{key.upper()}_REACHED")
                if corp_guard:
                    _add_flag("PRICE_EXIT_BLOCKED_BY_CORP_ACTION")
                    h = _hit(key, "plan", "TRIM", "TRIM", f"{key.upper()} reached at close {close:.2f} (corp action guard)", severity="SOFT", tranche_pct=tr, level=lvl, price_based=True, blocked=True, blocked_reason="CORP_ACTION_ADJUST_NEEDED")
                    er_hit["blocked_by_corp_action"] = True
                else:
                    _add_flag(flag)
                    h = _hit(key, "plan", "TRIM", "TRIM", f"{key.upper()} {lvl:.2f} reached at close {close:.2f}; trim {tr:.2f}%", severity="HARD", tranche_pct=tr, level=lvl, price_based=True)
                    er_hit["hit"] = True
                er_hit["detail"] = h["detail"]
        elif kind == "price_below":
            if close is None or lvl is None:
                continue
            if close <= lvl:
                er_hit["hit"] = True
                tr = tranche if (tranche is not None and 0 < tranche <= 100) else 100.0
                h = _price_hit(key, "plan", "EXIT", "EXIT", f"{key} breached: close {close:.2f} <= {lvl:.2f}; exit {tr:.0f}%", level=lvl, tranche_pct=tr)
                if h["blocked_by_corp_action"]:
                    er_hit["blocked_by_corp_action"] = True
                er_hit["detail"] = h["detail"]
        elif kind == "trail":
            if close is None:
                continue
            pct = _num(r.get("trail_pct")) or _num(rules.get("trail_dd_pct"))
            trail_level = lvl
            if trail_level is None and peak is not None and pct is not None and pct > 0:
                trail_level = peak * (1.0 - pct / 100.0)
            if trail_level is not None and close <= trail_level:
                er_hit["hit"] = True
                h = _price_hit(key or "plan_trail", "plan", "EXIT", "EXIT", f"{key or 'trail'} breached: close {close:.2f} <= trail {trail_level:.2f}", level=round(trail_level, 2), tranche_pct=100.0)
                if h["blocked_by_corp_action"]:
                    er_hit["blocked_by_corp_action"] = True
                er_hit["detail"] = h["detail"]
        elif kind == "time_stop":
            pass  # handled by horizon_time_stop

    # Consumed TP1 -> break-even stop; consumed TP2 -> runner trail
    tp1_consumed = any("tp1" in k for k in executed_all)
    tp2_consumed = any("tp2" in k for k in executed_all)
    if tp1_consumed and entry_px is not None and close is not None and close <= entry_px:
        _price_hit("plan_stop_to_be", "plan", "EXIT", "EXIT", f"Break-even stop after TP1: close {close:.2f} <= entry {entry_px:.2f}", level=entry_px, tranche_pct=100.0)
    if tp2_consumed and entry_px is not None and close is not None:
        peak_v = peak if peak is not None else close
        risk = (entry_px - hard_stop_level) if (hard_stop_level is not None and hard_stop_level < entry_px) else None
        recovered = (peak_v - risk) if (risk is not None and risk > 0) else None
        trail = max(tp1_level or 0.0, recovered or 0.0)
        if trail > 0 and close <= trail:
            _price_hit("plan_runner_trail", "plan", "EXIT", "EXIT", f"Runner trail after TP2: close {close:.2f} <= {trail:.2f}", level=round(trail, 2), tranche_pct=100.0)

    # ------------------------------------------------------------------
    # Invalidation rules
    # ------------------------------------------------------------------
    invalidation_list = [iv for iv in (t.get("invalidation") or []) if isinstance(iv, dict)]
    for idx, iv in enumerate(invalidation_list):
        kind = str(iv.get("kind") or "event").lower()
        lvl = _num(iv.get("level"))
        sev = str(iv.get("severity") or "HARD").upper()
        cond = str(iv.get("condition") or "").strip()
        ih = {"index": idx, "condition": cond, "kind": kind, "severity": sev, "level": lvl, "hit": False, "verified": True}
        invalidation_hits.append(ih)
        if kind in ("price_below", "price_above") and close is not None and lvl is not None:
            triggered = close <= lvl if kind == "price_below" else close >= lvl
            if triggered:
                ih["hit"] = True
                if sev == "HARD":
                    _price_hit(f"invalidation_{kind}", "invalidation", "EXIT", "EXIT", f"Invalidation crossed: close {close:.2f} {kind.replace('_', ' ')} {lvl:.2f}", level=lvl, tranche_pct=100.0)
                else:
                    _hit("invalidation_soft", "invalidation", "WATCH", "REVIEW", f"Soft invalidation: {cond or kind}", severity="SOFT", level=lvl)
        elif kind in ("event", "metric", "time"):
            # Non-price invalidations are evaluated with verified hard contradiction events below.
            pass

    # ------------------------------------------------------------------
    # Verified / unverified events
    # ------------------------------------------------------------------
    since = str(t.get("knowledge_time") or t.get("valid_time") or "")[:10]
    for e in evs:
        ed = str(e.get("event_date") or e.get("date") or "")[:10]
        if since and ed and ed < since:
            continue
        pol = str(e.get("polarity") or "").lower()
        sev_e = str(e.get("severity") or "").lower()
        title = " ".join(str(e.get(k) or "") for k in ("title", "summary", "event_type"))
        rel = _num(e.get("source_reliability"))
        verified = bool(e.get("verified")) and rel is not None and rel >= 0.6
        is_neg = pol in _NEG_POLARITIES
        if not is_neg:
            continue
        eid = str(e.get("event_id") or "")
        if verified:
            if _HARD_CONTRADICTION_RE.search(title) or sev_e in ("high", "critical"):
                h = _hit(
                    "event_hard_contradiction", "event", "THESIS_BROKEN", "EXIT",
                    f"Verified hard contradiction: {title.strip()[:160]}", severity="HARD",
                    tranche_pct=100.0, event_ids=[eid] if eid else [], evidence_refs=["events"],
                )
                _add_flag("EVENT_HARD_CONTRADICTION")
                # mark non-price invalidation records if they exist
                for ih in invalidation_hits:
                    if ih["kind"] in ("event", "metric") and ih["severity"] == "HARD":
                        ih["hit"] = True
                        ih["verified"] = True
            else:
                _hit("event_negative_verified", "event", "WATCH", "REVIEW", f"Verified negative event: {title.strip()[:140]}", severity="SOFT", event_ids=[eid] if eid else [], evidence_refs=["events"])
        else:
            _hit("event_negative_unverified", "event", "WATCH", "REVIEW", f"Unverified negative event: {title.strip()[:140]}", severity="SOFT", event_ids=[eid] if eid else [], evidence_refs=["events"])
            _add_flag("EVENT_UNVERIFIED")
        # positive verified support
    _seen_pos_events: set[str] = set()
    for e in evs:
        ed = str(e.get("event_date") or e.get("date") or "")[:10]
        if since and ed and ed < since:
            continue
        pol = str(e.get("polarity") or "").lower()
        rel = _num(e.get("source_reliability"))
        eid_pos = str(e.get("event_id") or "")
        if pol in ("positive", "bullish", "catalyst") and bool(e.get("verified")) and rel is not None and rel >= 0.6:
            if eid_pos and eid_pos in _seen_pos_events:
                continue
            if eid_pos:
                _seen_pos_events.add(eid_pos)
            support_recovery = True
            catalyst_updates.append({"event_id": eid_pos, "title": str(e.get("title") or "")[:120], "status": "FIRED"})

    # ------------------------------------------------------------------
    # KPI observations
    # ------------------------------------------------------------------
    kpi_defs = {str(k.get("key")): k for k in (t.get("kpis") or []) if isinstance(k, dict) and k.get("key")}
    for obs in ev.get("kpi_observations") or []:
        if not isinstance(obs, dict):
            continue
        key = str(obs.get("key") or "")
        if not key:
            continue
        defn = kpi_defs.get(key)
        rel = _num(obs.get("source_reliability"))
        verified = bool(obs.get("verified")) if obs.get("verified") is not None else False
        if verified and rel is not None and rel < 0.6:
            verified = False
        if not verified:
            _add_flag("KPI_UNVERIFIED")
            continue
        met = _kpi_met_from_observation(obs, defn)
        if met is None:
            continue
        prev_status = str((defn or {}).get("status") or "PENDING").upper()
        new_status = "MET" if met else "MISSED"
        if prev_status != new_status:
            kpi_updates.append({
                "key": key, "from": prev_status, "to": new_status,
                "evidence_ref": str(obs.get("event_id") or defn.get("evidence_ref") if defn else obs.get("event_id") or ""),
                "event_id": str(obs.get("event_id") or ""),
            })
        if met:
            support_recovery = True
        else:
            hard = bool(obs.get("hard")) or str(obs.get("severity") or "").lower() in ("high", "critical")
            if hard:
                _hit("kpi_miss_hard", "kpi", "THESIS_BROKEN", "EXIT", f"Verified hard KPI miss: {key} {obs.get('value')} vs target {(defn or {}).get('target')}", severity="HARD", tranche_pct=100.0, event_ids=[str(obs.get("event_id") or "")], evidence_refs=["kpis"])
                _add_flag("KPI_MISS_HARD")
            else:
                _hit("kpi_miss_soft", "kpi", "WATCH", "REVIEW", f"Verified KPI miss: {key} {obs.get('value')} vs target {(defn or {}).get('target')}", severity="SOFT", event_ids=[str(obs.get("event_id") or "")], evidence_refs=["kpis"])

    # ------------------------------------------------------------------
    # Flow, profit review, regime
    # ------------------------------------------------------------------
    if rsi is not None and rsi >= float(rules.get("profit_rsi", 80.0)):
        profit_review = True
    dma_20 = _num(ev.get("dma_20"))
    profit_dma_key = int(rules.get("profit_dma", 50) or 50)
    profit_dma_val = dma_200 if profit_dma_key == 200 else (dma_20 if profit_dma_key == 20 else dma_50)
    if close is not None and profit_dma_val is not None and profit_dma_val > 0:
        ext_pct = ((close - profit_dma_val) / profit_dma_val) * 100.0
        if ext_pct >= float(rules.get("profit_ext_pct", 35.0)):
            profit_review = True
    profit_review = profit_review or bool(ev.get("profit_review"))
    scenario_targets_reached: list[tuple[str, float]] = []
    for sc in t.get("scenarios") or []:
        if not isinstance(sc, dict):
            continue
        nm = str(sc.get("name") or "").lower()
        tgt = _num(sc.get("target"))
        if nm in ("base", "bull") and tgt is not None and close is not None and close >= tgt:
            scenario_targets_reached.append((nm, tgt))

    if flow_used == "DISTRIBUTION":
        if close is not None and dma_50 is not None and close < dma_50:
            _hit("flow_distribution_below_dma50", "flow", "WATCH", "REVIEW", f"Distribution flow with close {close:.2f} below 50DMA {dma_50:.2f}", severity="SOFT", evidence_refs=["flow"])
        if profit_review or scenario_targets_reached:
            _hit("flow_distribution_profit_trim", "flow", "TRIM", "TRIM", "Distribution flow into profit/extension; trim suggested", severity="SOFT", tranche_pct=float(getattr(config, "THESIS_FLOW_PROFIT_TRIM_PCT", 25.0) or 25.0), evidence_refs=["flow"])
    elif flow_used == "ACCUMULATION":
        support_recovery = True
    elif flow_used == "UNKNOWN":
        warnings.append("FLOW_DATA_UNKNOWN")

    news = ev.get("news_reaction") if isinstance(ev.get("news_reaction"), dict) else {}
    news_code = str(news.get("flag") or news.get("code") or "").upper()
    if news_code in ("SELL_THE_NEWS_RISK", "ALREADY_PRICED_IN") and (profit_review or scenario_targets_reached):
        _hit("sell_the_news_trim", "narrative", "TRIM", "TRIM", f"{news_code} into profit/target; trim suggested", severity="SOFT", tranche_pct=float(getattr(config, "THESIS_TARGET_TRIM_PCT", 25.0) or 25.0), evidence_refs=["news_reaction"])

    mctx = market_ctx if isinstance(market_ctx, dict) else {}
    reg = mctx.get("regime") if isinstance(mctx.get("regime"), dict) else mctx
    stance = str(reg.get("stance") or mctx.get("regime_stance") or "").upper()
    sub_regime = str(reg.get("sub_regime") or "").upper()
    vix = _num(reg.get("india_vix") if reg.get("india_vix") is not None else mctx.get("india_vix"))
    mmi = _num(reg.get("mmi_value") if reg.get("mmi_value") is not None else mctx.get("mmi_value"))
    if mmi is not None and mmi >= 75.0:
        profit_review = True
    if stance == "RISK_OFF" or (sub_regime == "BEAR_DEFENSIVE" and vix is not None and vix >= 22.0):
        _hit("regime_defensive_watch", "regime", "WATCH", "REVIEW", f"Defensive regime ({stance or sub_regime}, VIX {vix})", severity="SOFT")

    # ------------------------------------------------------------------
    # Horizon rules
    # ------------------------------------------------------------------
    trend_dma_key = int(rules.get("trend_dma", 200) or 200)
    trend_dma_val = dma_200 if trend_dma_key == 200 else (dma_20 if trend_dma_key == 20 else dma_50)
    if close is not None and trend_dma_val is not None and trend_dma_val > 0:
        break_pct = float(rules.get("trend_break_pct", 1.5))
        if close < trend_dma_val * (1.0 - break_pct / 100.0):
            _hit("horizon_dma_break", "horizon", "WATCH", "REVIEW", f"Close {close:.2f} below DMA{trend_dma_key} {trend_dma_val:.2f} by >{break_pct}%", severity="SOFT")
    elif close is not None:
        data_gaps.append(f"missing_dma_{trend_dma_key}")
    if peak is not None and close is not None:
        trail_dd = float(rules.get("trail_dd_pct", 20.0))
        if trail_dd > 0 and close <= peak * (1.0 - trail_dd / 100.0):
            _price_hit("horizon_trail_dd", "horizon", "EXIT", "EXIT", f"Trail drawdown: close {close:.2f} <= peak {peak:.2f} minus {trail_dd}%", level=round(peak * (1.0 - trail_dd / 100.0), 2), tranche_pct=100.0, severity="SOFT")
    if entry_px is not None and close is not None:
        stop_pct = float(rules.get("stop_pct", 18.0))
        if stop_pct > 0 and close <= entry_px * (1.0 - stop_pct / 100.0):
            _price_hit("horizon_stop_loss", "horizon", "EXIT", "EXIT", f"Horizon stop: close {close:.2f} <= {stop_pct}% below entry {entry_px:.2f}", level=round(entry_px * (1.0 - stop_pct / 100.0), 2), tranche_pct=100.0)
    fund_date = _parse_date(ev.get("fundamentals_as_of"))
    if fund_date is not None:
        stale_days = int(rules.get("fundamental_stale_days", 35) or 35)
        if (now.date() - fund_date).days > stale_days:
            _hit("horizon_stale_fundamentals", "horizon", "WATCH", "REVIEW", f"Fundamentals stale since {fund_date.isoformat()} (>{stale_days}d)", severity="SOFT")
    # Time stop
    entry_date = _parse_date(p.get("user_entry_date") or p.get("entry_date"))
    hold_days = int(rules.get("hold_time_stop_days") or 0)
    if hold_days <= 0:
        hold_days = int(_HORIZON_DAYS.get(str(t.get("horizon") or p.get("horizon") or "long_term"), 180))
    if entry_date is not None and hold_days > 0:
        elapsed = (now.date() - entry_date).days
        if elapsed >= hold_days:
            progress = _num(ev.get("return_since_entry_pct"))
            ev_excess = _num(ev.get("ev_excess_pct"))
            min_prog = float(getattr(config, "THESIS_TIME_STOP_MIN_PROGRESS_PCT", 5.0) or 5.0)
            if progress is None and ev_excess is None:
                data_gaps.append("time_stop_progress_missing")
            elif (progress is not None and progress < min_prog) or (ev_excess is not None and ev_excess <= 0.0):
                _hit("horizon_time_stop", "horizon", "TIME_STOP", "EXIT", f"Time stop after {elapsed}d; progress {progress}% / EV excess {ev_excess}", severity="HARD", tranche_pct=100.0)

    # Scenario targets (soft trim unless precommitted TP)
    for nm, tgt in scenario_targets_reached:
        dk = f"scenario_target:{nm}:{tgt:.2f}"
        if dk.lower() in executed_all or "scenario_target_reached" in executed:
            continue
        tr = float(getattr(config, "THESIS_TARGET_TRIM_PCT", 25.0) or 25.0)
        if corp_guard:
            _hit("scenario_target_reached", "thesis", "TRIM", "TRIM", f"{nm} scenario target {tgt:.2f} reached (corp action guard)", severity="SOFT", tranche_pct=tr, level=tgt, price_based=True, blocked=True, blocked_reason="CORP_ACTION_ADJUST_NEEDED", detail_key=dk)
        else:
            _add_flag("SCENARIO_TARGET_REACHED")
            _hit("scenario_target_reached", "thesis", "TRIM", "TRIM", f"{nm} scenario target {tgt:.2f} reached at close {close:.2f}", severity="SOFT", tranche_pct=tr, level=tgt, detail_key=dk)

    # ------------------------------------------------------------------
    # Rotate
    # ------------------------------------------------------------------
    rot_trigger = ev.get("rotation_trigger") if isinstance(ev.get("rotation_trigger"), dict) else None
    for r in exit_rules:
        key = str(r.get("rule_key") or "").lower()
        if key.startswith("rotate_") and rot_trigger and bool(rot_trigger.get("verified")):
            _hit(key, "rotation", "ROTATE", "ROTATE", f"Precommitted rotation trigger: {rot_trigger.get('detail', 'verified')}", severity="HARD", tranche_pct=100.0)
    cur_score = _num(t.get("quant_score")) or _num(ev.get("current_score"))
    cands = [c for c in (ev.get("rotation_candidates") or []) if isinstance(c, dict) and _num(c.get("score")) is not None]
    if cur_score is not None and cands and (bool(ev.get("sector_headwind")) or bool(ev.get("sector_crowding"))):
        best = max(cands, key=lambda c: float(_num(c.get("score")) or 0.0))
        delta = float(_num(best.get("score")) or 0.0) - cur_score
        min_delta = float(getattr(config, "THESIS_ROTATE_MIN_SCORE_DELTA", 15.0) or 15.0)
        if delta >= min_delta:
            _hit("rotate_stronger_candidate", "rotation", "ROTATE", "ROTATE", f"Stronger candidate {best.get('ticker', '')} score {best.get('score')} vs {cur_score:.1f} (+{delta:.1f}) with sector headwind/crowding", severity="SOFT", tranche_pct=100.0)

    # ------------------------------------------------------------------
    # Profit review advisory
    # ------------------------------------------------------------------
    if profit_review:
        _add_flag("PROFIT_EXTENSION_REVIEW")
        _hit("profit_extension_review", "advisory", "REVIEW", "REVIEW", f"Profit extension/RSI review (RSI {rsi}, close {close})", severity="ADVISORY")
    if close is not None and dma_50 is not None and close > dma_50:
        support_recovery = True

    # Determine if any risk rule is active (non-blocked, non-REVIEW)
    active_risk = [
        h for h in rule_hits
        if not h.get("blocked_by_corp_action") and h.get("status_effect") in ("THESIS_BROKEN", "EXIT", "TIME_STOP", "ROTATE", "TRIM", "WATCH")
    ]
    if not active_risk and current_status in ("WATCH", "TRIM", "ACTIVE") and support_recovery:
        _hit("recovery_on_track", "recovery", "ON_TRACK", None, "Risk rules cleared with verified support", severity="SOFT")

    # Corp-action guard active always produces an immediate WATCH/REVIEW advisory
    corp_hit: dict[str, Any] | None = None
    if corp_guard:
        corp_hit = _hit(
            "corp_action_guard", "corp_action", "WATCH", "REVIEW",
            "Unadjusted corporate action: price-based exits/trims suspended until adjusted",
            severity="SOFT", evidence_refs=["corp_action"],
        )

    active = [h for h in rule_hits if not h.get("blocked_by_corp_action")]
    non_advisory = [h for h in active if h.get("status_effect") != "REVIEW" and h["rule_key"] != "corp_action_guard"]
    non_advisory.sort(key=lambda h: (h["priority"], 0 if h["severity"] == "HARD" else 1, h["rule_key"]))
    if non_advisory:
        top = non_advisory[0]
        candidate = str(top["status_effect"])
    else:
        top = active[0] if active else None
        candidate = current_status

    # For corp guard, force immediate WATCH unless a higher-priority HARD non-price rule exists.
    if corp_guard and corp_hit is not None:
        top_non_price = [h for h in non_advisory if h.get("severity") == "HARD" and h["priority"] < STATUS_PRIORITY["WATCH"]]
        if not top_non_price:
            candidate = "WATCH"
            top = corp_hit

    # ------------------------------------------------------------------
    # Hysteresis
    # ------------------------------------------------------------------
    prev_pending = str(p.get("thesis_status_pending") or "")
    prev_streak = int(_num(p.get("thesis_status_streak")) or 0)
    last_eval = str(p.get("thesis_last_eval_date") or "")
    transitioned = False
    hard = False
    pending = ""
    streak = 0
    status = current_status
    if candidate == current_status:
        pending, streak = "", 0
    else:
        top_hard = bool(top and top.get("severity") == "HARD" and top.get("rule_key") != "corp_action_guard")
        corp_immediate = bool(corp_guard and top and top.get("rule_key") == "corp_action_guard")
        if top_hard or corp_immediate:
            status = candidate
            pending, streak = "", 0
            transitioned = True
            hard = True
        else:
            if last_eval == eval_date and prev_pending == candidate:
                pending = candidate
                streak = prev_streak
            else:
                streak = (prev_streak + 1) if prev_pending == candidate else 1
                if streak >= int(getattr(config, "THESIS_HYSTERESIS_BARS", 2) or 2):
                    status = candidate
                    pending, streak = "", 0
                    transitioned = True
                else:
                    pending = candidate

    # ------------------------------------------------------------------
    # Confirmed suggestions / primary action
    # ------------------------------------------------------------------
    def _action_from_hit(h: dict[str, Any]) -> dict[str, Any]:
        return {
            "action": h.get("action"),
            "tranche_pct": h.get("tranche_pct"),
            "rule_key": h.get("rule_key"),
            "priority": h.get("priority"),
            "severity": h.get("severity"),
            "confirmed": True,
            "detail": h.get("detail"),
            "detail_key": h.get("detail_key"),
            "level": h.get("level"),
            "event_ids": list(h.get("event_ids") or []),
            "evidence_refs": list(h.get("evidence_refs") or []),
        }

    advisory_rules = [h for h in active if h.get("status_effect") == "REVIEW" and h.get("action") == "REVIEW"]
    confirmed_actions: list[dict[str, Any]] = []
    if transitioned and top and top.get("action") in ("TRIM", "EXIT", "ROTATE", "REVIEW"):
        if not any(h["rule_key"] == top["rule_key"] and h.get("detail_key") == top.get("detail_key") for h in confirmed_actions):
            confirmed_actions.append(_action_from_hit(top))
    for h in active:
        if h.get("action") not in ("TRIM", "EXIT", "ROTATE", "REVIEW"):
            continue
        if h.get("severity") == "HARD" and h.get("status_effect") != "REVIEW":
            if not any(x["rule_key"] == h["rule_key"] and x.get("detail_key") == h.get("detail_key") for x in confirmed_actions):
                confirmed_actions.append(_action_from_hit(h))
    for h in advisory_rules:
        if h["rule_key"] == "corp_action_guard":
            continue
        if not any(x["rule_key"] == h["rule_key"] for x in confirmed_actions):
            confirmed_actions.append(_action_from_hit(h))
    # Corp guard review action always confirmed when guard active
    if corp_guard:
        cg = next((h for h in active if h["rule_key"] == "corp_action_guard"), None)
        if cg and not any(x["rule_key"] == "corp_action_guard" for x in confirmed_actions):
            confirmed_actions.append(_action_from_hit(cg))
    confirmed_actions.sort(key=lambda a: (a.get("priority", 9), str(a.get("rule_key") or "")))
    suggested_actions = confirmed_actions
    primary_action = suggested_actions[0] if suggested_actions else None

    data_status = "OK"
    if corp_guard:
        data_status = "CORP_ACTION_ADJUST_NEEDED"
    elif close is None:
        data_status = "NO_DATA"
    elif data_gaps:
        data_status = "PARTIAL_DATA"

    return {
        "version": "thesis_state_v1",
        "ticker": ticker,
        "thesis_id": thesis_id,
        "as_of": eval_date,
        "evaluated_at": now_iso,
        "current_status": current_status,
        "candidate_status": candidate,
        "status": status,
        "transitioned": transitioned,
        "hard": hard,
        "pending_status": pending,
        "streak": streak,
        "primary_action": primary_action,
        "suggested_actions": suggested_actions,
        "rule_hits": rule_hits,
        "flags": flags,
        "kpi_updates": kpi_updates,
        "catalyst_updates": catalyst_updates,
        "invalidation_hits": invalidation_hits,
        "exit_rule_hits": exit_rule_hits,
        "corp_action": corp,
        "flow_state": flow_used,
        "data_status": data_status,
        "data_gaps": data_gaps,
        "warnings": list(dict.fromkeys(warnings)),
    }


def chain_linked_return_pct(
    candles: list[dict[str, Any]] | None,
    *,
    start_date: str | None = None,
    end_date: str | None = None,
    exclude_dates: list[str] | set[str] | None = None,
    jump_threshold_pct: float = 22.0,
) -> dict[str, Any]:
    """Chain daily close returns while excluding corporate-action jump days."""
    out: dict[str, Any] = {
        "status": "INSUFFICIENT",
        "return_pct": None,
        "days_used": 0,
        "excluded_dates": [],
        "basis": "close_chain_ex_corp_action",
    }
    bars: list[tuple[str, float]] = []
    for c in candles or []:
        if not isinstance(c, dict):
            continue
        d = _parse_date(c.get("date"))
        px = _num(c.get("close"))
        if d is None or px is None or px <= 0:
            continue
        ds = d.isoformat()
        if end_date and ds > str(end_date)[:10]:
            continue
        bars.append((ds, px))
    bars.sort(key=lambda x: x[0])
    if len(bars) < 2:
        return out
    start_idx = 0
    if start_date:
        sd = str(start_date)[:10]
        for i, (ds, _px) in enumerate(bars):
            if ds >= sd:
                start_idx = i
                break
        else:
            return out
    if start_idx >= len(bars) - 1:
        return out
    excl = {str(x)[:10] for x in (exclude_dates or []) if x}
    factor = 1.0
    prev = bars[start_idx][1]
    excluded: list[str] = []
    used = 0
    for ds, px in bars[start_idx + 1 :]:
        day_ret = (px / prev) - 1.0
        if ds in excl or abs(day_ret * 100.0) >= float(jump_threshold_pct):
            excluded.append(ds)
        else:
            factor *= px / prev
            used += 1
        prev = px
    out.update(
        {
            "status": "OK" if used > 0 else "INSUFFICIENT",
            "return_pct": round((factor - 1.0) * 100.0, 4) if used > 0 else None,
            "days_used": used,
            "excluded_dates": excluded,
        }
    )
    return out


def compute_position_pnl(
    position: dict[str, Any],
    *,
    candles: list[dict[str, Any]] | None = None,
    ltp: float | None = None,
    benchmark_ltp: float | None = None,
    corp_action_ctx: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute realized/unrealized P&L and benchmark alpha with corp-action adjustment guard."""
    p = position if isinstance(position, dict) else {}
    qty = _num(p.get("qty"))
    avg_cost = _num(p.get("avg_cost"))
    realized = _num(p.get("realized_pnl_inr")) or 0.0
    bench_entry = _num(p.get("benchmark_entry_px"))
    cur_px = _num(ltp if ltp is not None else p.get("last_ltp"))
    flags: list[str] = []
    basis = "unavailable"
    pnl_pct: float | None = None
    unrealized: float | None = None
    unadjusted = _corp_unadjusted_for_pnl(corp_action_ctx)
    if qty is None or avg_cost is None or avg_cost <= 0 or qty <= 0:
        basis = "insufficient_fill_data"
        if unadjusted:
            flags.append("CORP_ACTION_ADJUST_NEEDED")
    elif unadjusted:
        ctx = corp_action_ctx if isinstance(corp_action_ctx, dict) else {}
        excl = [str(ctx.get("jump_date") or "")[:10]] if ctx.get("jump_date") else []
        chain = chain_linked_return_pct(candles or [], start_date=str(p.get("user_entry_date") or p.get("entry_date") or "")[:10] or None, exclude_dates=excl)
        flags.append("CORP_ACTION_ADJUST_NEEDED")
        if chain.get("status") == "OK" and chain.get("return_pct") is not None:
            pnl_pct = round(float(chain["return_pct"]), 2)
            unrealized = round(qty * avg_cost * float(chain["return_pct"]) / 100.0, 2)
            basis = "chain_linked_ex_corp_action"
        else:
            basis = "unavailable_corp_action"
            flags.append("CORP_ACTION_CHAIN_INSUFFICIENT")
    elif cur_px is None or cur_px <= 0:
        basis = "missing_ltp"
    else:
        pnl_pct = round(((cur_px - avg_cost) / avg_cost) * 100.0, 2)
        unrealized = round(qty * (cur_px - avg_cost), 2)
        basis = "mark_to_market"
    alpha: float | None = None
    if pnl_pct is not None and bench_entry is not None and bench_entry > 0 and benchmark_ltp is not None and benchmark_ltp > 0:
        bench_ret = ((benchmark_ltp - bench_entry) / bench_entry) * 100.0
        alpha = round(pnl_pct - bench_ret, 2)
    elif pnl_pct is not None:
        flags.append("BENCHMARK_UNAVAILABLE")
    return {
        "qty": qty,
        "avg_cost": avg_cost,
        "realized_pnl_inr": round(realized, 2),
        "unrealized_pnl_inr": unrealized,
        "pnl_pct": pnl_pct,
        "alpha_since_entry_pct": alpha,
        "pnl_basis": basis,
        "flags": list(dict.fromkeys(flags)),
    }
