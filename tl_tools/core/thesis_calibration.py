"""Slow-loop thesis calibration: outcomes, first-touch scenarios, Brier/ECE,
EV IC, rule/event attribution, paper gate & Bayesian probability shrink.

Pure deterministic functions plus atomic JSON calibration load/save.
No LLM, no Trendlyne pages, no network; calibration proposals are never auto-applied.
"""

from __future__ import annotations

import json
import logging
import math
import os
import statistics
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

import config
from tl_tools.core import costs, validation
from tl_tools.core.thesis import normalize_scenario_probabilities

DEFAULT_JOURNAL_DB = config.DATA_DIR / "journal.db"
DEFAULT_CALIBRATION_PATH = config.DATA_DIR / "calibration.json"
DEFAULT_REVIEWS_PATH = config.DATA_DIR / "journal_reviews.json"
STANDARD_SCENARIOS = ("bear", "base", "bull")
logger = logging.getLogger(__name__)


def _safe_int(val: Any) -> int | None:
    if isinstance(val, bool) or val is None:
        return None
    try:
        return int(str(val).strip()) if not isinstance(val, (int, float)) else int(val)
    except (TypeError, ValueError):
        return None


def _cfg_int(name: str, default: int) -> int:
    raw = getattr(config, name, default)
    parsed = _safe_int(raw)
    return default if parsed is None else parsed


def _cfg_float(name: str, default: float) -> float:
    raw = _num(getattr(config, name, default))
    return float(default) if raw is None else float(raw)


def _json_bounded(obj: Any, limit: int) -> str:
    try:
        raw = json.dumps(obj, ensure_ascii=False)
    except Exception:
        raw = "{}"
    if len(raw) <= limit:
        return raw
    preview = raw[: max(0, limit - 40)]
    return json.dumps({"truncated": True, "preview": preview}, ensure_ascii=False)[:limit]


def _num(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _r2(v: float | None) -> float | None:
    return round(float(v), 2) if v is not None and math.isfinite(float(v)) else None


def _parse_day(raw: Any) -> date | None:
    s = str(raw or "").strip()[:10]
    if not s:
        return None
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def _as_of_day(as_of: Any) -> date:
    if isinstance(as_of, datetime):
        return as_of.date()
    d = _parse_day(as_of)
    return d or date.today()


def _candles_sorted(
    candles: list[dict[str, Any]] | None,
    *,
    until: date | None = None,
) -> list[dict[str, Any]]:
    rows = []
    for c in candles or []:
        if not isinstance(c, dict):
            continue
        d = str(c.get("date") or "")[:10]
        parsed = _parse_day(d)
        if not parsed:
            continue
        if until is not None and parsed > until:
            continue
        rows.append(c)
    rows.sort(key=lambda c: str(c.get("date") or "")[:10])
    return rows


def classify_first_touch_scenario(
    scenarios: list[dict[str, Any]],
    candles: list[dict[str, Any]],
    *,
    entry_date: str,
    horizon_end_date: str,
    entry_px: float | None = None,
) -> dict[str, Any]:
    """Classify first-touched scenario (conservative bear wins same-bar ambiguity).

    Target touch is direction-aware relative to the entry reference price so a base
    target below entry is not immediately marked as touched by the first bar's high.
    """
    defs = [s for s in (scenarios or []) if isinstance(s, dict)]
    targets = []
    for s in defs:
        t = _num(s.get("target"))
        if t is not None and t > 0:
            targets.append((str(s.get("name") or "").strip().lower(), t))
    if len(targets) < 2:
        return {"realized": "UNANCHORED", "hit": None, "first_touch": None, "touched": [], "horizon_end_date": horizon_end_date}
    by_name = {n: t for n, t in targets}
    names = [n for n, _ in targets]
    bull_name = "bull" if "bull" in by_name else max(targets, key=lambda x: x[1])[0]
    bear_name = "bear" if "bear" in by_name else min(targets, key=lambda x: x[1])[0]
    bull_t = by_name[bull_name]
    bear_t = by_name[bear_name]
    if "base" in by_name:
        base_name, base_t = "base", by_name["base"]
    else:
        mids = sorted(t for n, t in targets if n not in (bull_name, bear_name))
        base_name, base_t = ("", mids[0]) if mids else ("", None)
    entry_d = _parse_day(entry_date)
    end_d = _parse_day(horizon_end_date)
    if entry_d is None or end_d is None:
        return {"realized": "UNANCHORED", "hit": None, "first_touch": None, "touched": []}
    rows = _candles_sorted(candles, until=end_d)
    ref_px = _num(entry_px)
    if ref_px is None or ref_px <= 0:
        at_entry = [c for c in rows if _parse_day(c.get("date")) == entry_d]
        if at_entry:
            ref_px = _num(at_entry[-1].get("close")) or _num(at_entry[-1].get("open"))
        if (ref_px is None or ref_px <= 0) and rows:
            first_row = next((c for c in rows if _parse_day(c.get("date")) and _parse_day(c.get("date")) > entry_d), None)
            if first_row is not None:
                ref_px = _num(first_row.get("open")) or _num(first_row.get("close"))
    ref_px = ref_px if (ref_px is not None and ref_px > 0) else None

    def _touched(target: float, high: float, low: float) -> bool:
        if ref_px is None:
            return high >= target
        if target < ref_px:
            return low <= target
        return high >= target

    first_touch = None
    for c in rows:
        bar_d = _parse_day(c.get("date"))
        if bar_d is None or bar_d <= entry_d or bar_d > end_d:
            continue
        high = _num(c.get("high"))
        low = _num(c.get("low"))
        if high is None:
            high = _num(c.get("close"))
        if low is None:
            low = _num(c.get("close"))
        if high is None or low is None:
            continue
        touched_bear = _touched(bear_t, high, low)
        touched_bull = _touched(bull_t, high, low)
        touched_base = bool(base_t is not None and _touched(base_t, high, low))
        picked = None
        px = None
        if touched_bear:
            picked, px = bear_name, bear_t
        elif touched_bull:
            picked, px = bull_name, bull_t
        elif touched_base:
            picked, px = base_name, base_t
        if picked is not None:
            first_touch = {
                "scenario": picked,
                "date": str(c.get("date") or "")[:10],
                "px": px,
                "days_from_entry": (bar_d - entry_d).days,
            }
            break
    if first_touch is None:
        return {"realized": "none", "hit": 0, "first_touch": None, "touched": [], "scenario_names": names,
                "horizon_end_date": horizon_end_date, "entry_ref_px": ref_px}
    realized = first_touch["scenario"]
    return {
        "realized": realized,
        "hit": 1 if realized in names else 0,
        "first_touch": first_touch,
        "touched": list(names),
        "scenario_names": names,
        "horizon_end_date": horizon_end_date,
        "entry_ref_px": ref_px,
    }


def _kpi_hit_pct(thesis: dict[str, Any]) -> tuple[float | None, dict[str, int]]:
    met = missed = unknown = 0
    for k in thesis.get("kpis") or []:
        if not isinstance(k, dict):
            continue
        st = str(k.get("status") or "UNKNOWN").upper()
        if st == "MET":
            met += 1
        elif st == "MISSED":
            missed += 1
        else:
            unknown += 1
    denom = met + missed
    return (round(100.0 * met / denom, 2) if denom > 0 else None), {"met": met, "missed": missed, "unknown": unknown}


def _invalidation_hit(thesis: dict[str, Any], candles: list[dict[str, Any]], entry_date: str, end_date: str) -> tuple[int | None, dict[str, Any]]:
    entry_d = _parse_day(entry_date)
    end_d = _parse_day(end_date)
    if entry_d is None or end_d is None:
        return None, {"status": "UNKNOWN"}
    inv = [x for x in (thesis.get("invalidation") or []) if isinstance(x, dict)]
    price_items = [x for x in inv if str(x.get("kind") or "") in ("price_below", "price_above") and _num(x.get("level")) is not None]
    for item in price_items:
        kind = str(item.get("kind"))
        level = float(_num(item.get("level")))
        for c in _candles_sorted(candles, until=end_d):
            d = _parse_day(c.get("date"))
            if d is None or d <= entry_d or d > end_d:
                continue
            low, high = _num(c.get("low")), _num(c.get("high"))
            if low is None:
                low = _num(c.get("close"))
            if high is None:
                high = _num(c.get("close"))
            hit = (low is not None and low <= level) if kind == "price_below" else (high is not None and high >= level)
            if hit:
                return 1, {"kind": kind, "level": level, "date": d.isoformat()}
    if price_items:
        return 0, {"kind": "price_items_not_hit"}
    # Non-price invalidation: only explicit broken status history inside the horizon counts.
    hist = thesis.get("status_history") or []
    for h in hist if isinstance(hist, list) else []:
        if not isinstance(h, dict):
            continue
        if str(h.get("reason_code") or "") == "user_override":
            continue
        hist_day = _parse_day(h.get("created_at") or h.get("date") or "")
        if hist_day is None or hist_day <= entry_d or hist_day > end_d:
            continue
        if str(h.get("to_status") or "").upper() in ("THESIS_BROKEN", "EXIT", "TIME_STOP"):
            return 1, {"reason_code": h.get("reason_code"), "to_status": h.get("to_status"), "date": hist_day.isoformat()}
    return None, {"status": "UNKNOWN" if inv else "NO_INVALIDATION"}


def compute_thesis_outcomes(
    theses: list[dict[str, Any]],
    *,
    candles_by_ticker: dict[str, list[dict[str, Any]]],
    benchmark_candles: list[dict[str, Any]] | None,
    as_of: str | datetime | None = None,
    horizons: tuple[int, ...] | list[int] = (30, 90, 180, 365),
) -> list[dict[str, Any]]:
    """Compute matured (and NOT_MATURED marker) thesis outcome rows from injected candles.

    Candles are clamped to `date <= as_of` so backdated runs cannot read future bars.
    """
    as_of_day = _as_of_day(as_of)
    bench = _candles_sorted(benchmark_candles, until=as_of_day)
    bounded_candles = {
        str(k).strip().upper(): _candles_sorted(v, until=as_of_day)
        for k, v in (candles_by_ticker or {}).items()
    }
    rows: list[dict[str, Any]] = []

    def _bench_ret(start: str, end: str) -> float | None:
        be = validation.close_on_or_after(bench, start, max_gap_days=7)
        bx = validation.close_on_or_after(bench, end, max_gap_days=7)
        if be is None or bx is None or be <= 0:
            return None
        return round(((bx / be) - 1.0) * 100.0, 4)

    for th in theses or []:
        if not isinstance(th, dict):
            continue
        tid = str(th.get("thesis_id") or "").strip()
        ticker = str(th.get("ticker") or "").strip().upper()
        if not tid or not ticker:
            continue
        anchor = str(th.get("run_date") or th.get("created_at") or th.get("valid_time") or th.get("knowledge_time") or "")[:10]
        anchor_d = _parse_day(anchor)
        if anchor_d is None:
            continue
        candles = bounded_candles.get(ticker) or bounded_candles.get(ticker.upper()) or []
        scenarios, _prob_meta = normalize_scenario_probabilities(th.get("scenarios") or [])
        probs_pct = {str(s.get("name") or "").strip().lower(): round(float(_num(s.get("probability")) or 0.0), 2) for s in scenarios}
        for h in horizons or (30, 90, 180, 365):
            h_int = int(h)
            end_d = anchor_d + timedelta(days=h_int)
            end_date = end_d.isoformat()
            if as_of_day < end_d:
                rows.append({
                    "thesis_id": tid, "horizon_days": h_int, "matured": False, "status": "NOT_MATURED",
                    "ticker": ticker, "entry_px": None, "exit_px": None, "stock_ret_pct": None,
                    "benchmark_ret_pct": None, "excess_ret_pct": None, "realized_scenario": "",
                    "scenario_hit": None, "kpi_hit_pct": None, "invalidation_hit": None,
                    "max_adverse_excursion_pct": None, "max_favorable_excursion_pct": None,
                    "data": {"entry_date": anchor, "exit_date": end_date}, "data_json": "{}",
                })
                continue
            entry = _num(th.get("entry_ltp"))
            entry_source = "thesis.entry_ltp"
            if entry is None or entry <= 0:
                entry = validation.close_on_or_after(candles, anchor, max_gap_days=7)
                entry_source = "close_on_or_after"
            exit_px = validation.close_on_or_after(candles, end_date, max_gap_days=7)
            errors: list[str] = []
            stock_ret = benchmark_ret = excess_ret = None
            if entry is None or entry <= 0 or exit_px is None or exit_px <= 0:
                errors.append("NO_PRICE")
            else:
                stock_ret = round(((exit_px / entry) - 1.0) * 100.0, 4)
                benchmark_ret = _bench_ret(anchor, end_date)
                if benchmark_ret is None:
                    errors.append("NO_BENCHMARK")
                else:
                    excess_ret = round(stock_ret - benchmark_ret, 4)
            mae = validation.compute_mae_mfe(candles, entry_date=anchor, entry_px=entry or 0.0, exit_date=end_date) if entry else {}
            ft = classify_first_touch_scenario(
                scenarios, candles, entry_date=anchor, horizon_end_date=end_date, entry_px=entry
            )
            kpi_pct, kpi_detail = _kpi_hit_pct(th)
            inv_hit, inv_detail = _invalidation_hit(th, candles, anchor, end_date)
            data = {
                "entry_date": anchor,
                "exit_date": end_date,
                "entry_source": entry_source,
                "benchmark_basis": {"is_tri": False, "source": "nifty500_price_proxy"},
                "first_touch": ft.get("first_touch"),
                "realized_scenario_prob_pct": probs_pct.get(str(ft.get("realized") or "").lower()),
                "scenario_names": ft.get("scenario_names") or list(probs_pct.keys()),
                "scenario_probs_pct": probs_pct,
                "kpi_detail": kpi_detail,
                "invalidation_detail": inv_detail,
                "corp_action_suspect": False,
                "errors": errors,
            }
            rows.append({
                "thesis_id": tid,
                "horizon_days": h_int,
                "matured": True,
                "status": "OK" if not errors else errors[0],
                "matured_at": end_date,
                "ticker": ticker,
                "entry_px": round(entry, 4) if entry is not None else None,
                "exit_px": round(exit_px, 4) if exit_px is not None else None,
                "stock_ret_pct": stock_ret,
                "benchmark_ret_pct": benchmark_ret,
                "excess_ret_pct": excess_ret,
                "realized_scenario": str(ft.get("realized") or ""),
                "scenario_hit": ft.get("hit"),
                "kpi_hit_pct": kpi_pct,
                "invalidation_hit": inv_hit,
                "max_adverse_excursion_pct": _num(mae.get("mae_pct")),
                "max_favorable_excursion_pct": _num(mae.get("mfe_pct")),
                "data": data,
                "data_json": _json_bounded(data, 4000),
            })
    return rows


def _outcome_data(row: dict[str, Any]) -> dict[str, Any]:
    if isinstance(row.get("data"), dict):
        return row["data"]
    raw = row.get("data_json")
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}
    return {}


def _is_matured_outcome(row: dict[str, Any]) -> bool:
    if row.get("matured") is False or row.get("status") in ("NOT_MATURED", "NO_PRICE", "NO_CANDLES"):
        return False
    data = _outcome_data(row)
    if "NO_PRICE" in (data.get("errors") or []):
        return False
    return True


def compute_scenario_calibration(
    outcomes: list[dict[str, Any]],
    *,
    min_matured: int | None = None,
    horizon_days: int | None = None,
) -> dict[str, Any]:
    """Brier/log-loss/ECE for declared scenario probabilities vs first-touch realization.

    The sample gate counts distinct theses with declared scenario probabilities and a
    classified realization (including explicit censored `none`), never raw row count.
    """
    min_n = int(min_matured if min_matured is not None else _cfg_int("THESIS_CALIBRATION_MIN_MATURED", 30))
    target_h = int(horizon_days if horizon_days is not None else _cfg_int("THESIS_CALIBRATION_PRIMARY_HORIZON", 30))
    rows = []
    bad_horizon = 0
    for r in outcomes or []:
        if not isinstance(r, dict) or not _is_matured_outcome(r):
            continue
        raw_h = r.get("horizon_days")
        if raw_h is not None:
            h = _safe_int(raw_h)
            if h is None:
                bad_horizon += 1
                continue
            if h != target_h:
                continue
        data = _outcome_data(r)
        if data.get("corp_action_suspect"):
            continue
        rows.append(r)
    n_theses = len(rows)
    usable: list[dict[str, Any]] = []
    n_missing_probs = 0
    n_unanchored = 0
    for r in rows:
        data = _outcome_data(r)
        probs = data.get("scenario_probs_pct") if isinstance(data.get("scenario_probs_pct"), dict) else {}
        realized = str(r.get("realized_scenario") or "").strip().lower()
        if not probs:
            n_missing_probs += 1
            continue
        if realized in ("", "unanchored"):
            n_unanchored += 1
            continue
        usable.append(r)
    n_with_probs = len({str(r.get("thesis_id") or i) for i, r in enumerate(usable)})
    base_return = {
        "n_theses": n_theses, "n_theses_with_probs": n_with_probs, "min_matured": min_n,
        "n_pairs": 0, "brier": None, "brier_baseline": None, "brier_skill_score": None,
        "log_loss": None, "log_loss_baseline": None, "ece": None, "mce": None,
        "reliability": [], "by_scenario": {}, "n_missing_probs": n_missing_probs,
        "n_unanchored": n_unanchored, "n_skipped_bad_horizon": bad_horizon,
    }
    if n_with_probs < min_n:
        return {
            **base_return, "status": "INSUFFICIENT",
            "caveats": ["Probability calibration requires >= min matured theses with declared scenario probabilities."],
            **({"errors": ["no_scenario_probabilities"]} if not usable else {}),
        }
    pairs: list[tuple[float, int]] = []
    by_scenario: dict[str, list[tuple[float, int]]] = {s: [] for s in STANDARD_SCENARIOS}
    non_standard_pairs = 0
    censored_none = 0
    counts = {s: 0 for s in STANDARD_SCENARIOS}
    for r in usable:
        data = _outcome_data(r)
        probs = data.get("scenario_probs_pct") if isinstance(data.get("scenario_probs_pct"), dict) else {}
        realized = str(r.get("realized_scenario") or "").strip().lower()
        if realized == "none":
            censored_none += 1
        for name, p_pct in probs.items():
            nm = str(name).strip().lower()
            p = max(0.0, min(1.0, float(_num(p_pct) or 0.0) / 100.0))
            y = 1 if realized == nm else 0
            if nm in STANDARD_SCENARIOS:
                pairs.append((p, y))
                by_scenario[nm].append((p, y))
                if y:
                    counts[nm] += 1
            else:
                non_standard_pairs += 1
    if not pairs:
        return {**base_return, "status": "INSUFFICIENT", "errors": ["no_standard_scenario_pairs"]}
    scores = validation.compute_probability_scores(pairs, min_n=min_n)
    if scores.get("status") != "OK":
        return {**base_return, "status": "INSUFFICIENT", "errors": ["probability_score_gate_not_met"]}
    by_s: dict[str, Any] = {}
    for nm in STANDARD_SCENARIOS:
        ps = by_scenario.get(nm) or []
        if not ps:
            continue
        sub = validation.compute_probability_scores(ps, min_n=10)
        by_s[nm] = {**sub, "n_pairs": len(ps), "n_theses": n_with_probs, "count_realized": counts[nm]}
    return {
        "status": "OK",
        "n_theses": n_theses,
        "n_theses_with_probs": n_with_probs,
        "min_matured": min_n,
        "n_pairs": len(pairs),
        "non_standard_pairs": non_standard_pairs,
        "n_censored_none": censored_none,
        "n_missing_probs": n_missing_probs,
        "n_unanchored": n_unanchored,
        "n_skipped_bad_horizon": bad_horizon,
        **{k: scores.get(k) for k in ("base_rate", "brier", "brier_baseline", "brier_skill_score",
                                     "log_loss", "log_loss_baseline", "log_loss_skill_score", "ece", "mce", "reliability")},
        "by_scenario": by_s,
        "counts_realized": counts,
        "caveats": ["Pairs are theses x declared scenarios (not independent); sample unit is distinct theses with declared probs.",
                    "Explicit censored none (no scenario target touched) is scored as no scenario realized; unanchored rows are excluded.",
                    "First-touch scenario uses conservative same-bar bear tie-break; NIFTY 500 proxy is not TRI."],
    }


def _dedupe_primary_outcomes(
    outcomes: list[dict[str, Any]],
    *,
    horizon_days: int | None,
) -> tuple[list[dict[str, Any]], int]:
    target_h = int(horizon_days if horizon_days is not None else _cfg_int("THESIS_CALIBRATION_PRIMARY_HORIZON", 30))
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    skipped_bad_horizon = 0
    for idx, r in enumerate(outcomes or []):
        if not isinstance(r, dict) or not _is_matured_outcome(r):
            continue
        raw_h = r.get("horizon_days")
        if raw_h is not None:
            h = _safe_int(raw_h)
            if h is None:
                skipped_bad_horizon += 1
                continue
            if h != target_h:
                continue
        tid = str(r.get("thesis_id") or f"__row_{idx}").strip()
        if tid in seen:
            continue
        seen.add(tid)
        out.append(r)
    return out, skipped_bad_horizon


def compute_ev_ic(
    outcomes: list[dict[str, Any]],
    journal_entries_by_thesis: dict[str, Any] | None,
    *,
    min_n: int | None = None,
    horizon_days: int | None = None,
) -> dict[str, Any]:
    min_req = int(min_n if min_n is not None else _cfg_int("THESIS_CALIBRATION_MIN_MATURED", 30))
    target_h = int(horizon_days if horizon_days is not None else _cfg_int("THESIS_CALIBRATION_PRIMARY_HORIZON", 30))
    ev_map = journal_entries_by_thesis if isinstance(journal_entries_by_thesis, dict) else {}
    primary_rows, skipped_bad_h = _dedupe_primary_outcomes(outcomes, horizon_days=target_h)
    pairs: list[tuple[float, float, float | None, float | None]] = []
    for r in primary_rows:
        y = _num(r.get("excess_ret_pct"))
        if y is None:
            continue
        tid = str(r.get("thesis_id") or "")
        entry = ev_map.get(tid)
        if isinstance(entry, list):
            entry = entry[-1] if entry else None
        if not isinstance(entry, dict):
            continue
        ev = _num(entry.get("ev_excess_pct"))
        if ev is None:
            continue
        pairs.append((ev, y, _num(entry.get("ev_per_unit_risk")), _num(entry.get("conviction_score"))))
    n = len(pairs)
    empty = {
        "status": "INSUFFICIENT", "n": n, "min_n": min_req, "horizon_days": target_h,
        "ev_rank_ic": None, "ev_rank_ic_t": None,
        "ev_per_unit_risk_ic": None, "conviction_rank_ic": None, "quantiles": [],
        "top_minus_bottom_pct": None, "monotonic": None, "source": "journal_entries.ev_*",
        "n_primary_matured_theses": len(primary_rows), "n_skipped_bad_horizon": skipped_bad_h,
    }
    if n < min_req:
        return empty
    evs = [a for a, _, _, _ in pairs]
    ys = [b for _, b, _, _ in pairs]
    ic = validation.spearman_rank_ic(evs, ys, min_n=min_req)
    q = validation.compute_quantile_ic(evs, ys, quantiles=5 if n < 100 else 10, min_n=min_req)
    per_risk = [(c, b) for _, b, c, _ in pairs if c is not None]
    per_conv = [(d, b) for _, b, _, d in pairs if d is not None]
    risk_ic = validation.spearman_rank_ic([a for a, _ in per_risk], [b for _, b in per_risk], min_n=min_req) if len(per_risk) >= min_req else {"status": "INSUFFICIENT", "spearman_ic": None}
    conv_ic = validation.spearman_rank_ic([a for a, _ in per_conv], [b for _, b in per_conv], min_n=min_req) if len(per_conv) >= min_req else {"status": "INSUFFICIENT", "spearman_ic": None}
    return {
        "status": "OK" if ic["status"] == "OK" else "INSUFFICIENT",
        "n": n,
        "min_n": min_req,
        "horizon_days": target_h,
        "ev_rank_ic": ic["spearman_ic"],
        "ev_rank_ic_t": ic["t_stat"],
        "ev_per_unit_risk_ic": risk_ic.get("spearman_ic"),
        "conviction_rank_ic": conv_ic.get("spearman_ic"),
        "quantiles": q.get("groups") or [],
        "top_minus_bottom_pct": q.get("top_minus_bottom_pct"),
        "monotonic": q.get("monotonic"),
        "source": "journal_entries.ev_*",
        "n_primary_matured_theses": len(primary_rows),
        "n_skipped_bad_horizon": skipped_bad_h,
    }


def compute_net_expectancy_after_costs(
    outcomes: list[dict[str, Any]],
    *,
    exchange: str = "NSE",
    horizon_days: int | None = None,
    min_n: int | None = None,
) -> dict[str, Any]:
    target_h = int(horizon_days if horizon_days is not None else _cfg_int("THESIS_CALIBRATION_PRIMARY_HORIZON", 30))
    min_req = int(min_n if min_n is not None else _cfg_int("THESIS_CALIBRATION_MIN_MATURED", 30))
    notional = _cfg_float("CALIBRATION_COST_NOTIONAL_INR", 100000.0)
    if notional <= 0:
        notional = 100000.0
    primary_rows, skipped_bad_h = _dedupe_primary_outcomes(outcomes, horizon_days=target_h)
    gross_vals: list[float] = []
    net_vals: list[float] = []
    conservative_vals: list[float] = []
    errors: list[str] = []
    for r in primary_rows:
        entry = _num(r.get("entry_px"))
        exit_px = _num(r.get("exit_px"))
        sr = _num(r.get("stock_ret_pct"))
        if entry is None or entry <= 0 or exit_px is None or exit_px <= 0 or sr is None:
            continue
        qty = notional / entry
        try:
            cost_pct = float(costs.round_trip_cost_pct(entry, exit_px, qty, exchange=exchange))
        except Exception as exc:
            errors.append(f"cost_{type(exc).__name__}")
            continue
        gross_vals.append(sr)
        net_vals.append(sr - cost_pct)
        slip = 2.0 * float(costs.DEFAULT_COST_MODEL.get("unknown_adv_slippage_bps", 10.0)) / 100.0
        conservative_vals.append(sr - cost_pct - slip)
    status = "OK" if (len(net_vals) >= min_req and not errors) else ("PARTIAL" if (net_vals and errors) else "INSUFFICIENT")
    return {
        "status": status,
        "n": len(net_vals),
        "min_n": min_req,
        "horizon_days": target_h,
        "notional_inr": round(notional, 2),
        "gross_expectancy_pct": round(statistics.mean(gross_vals), 4) if gross_vals else None,
        "net_expectancy_after_costs_pct": round(statistics.mean(net_vals), 4) if net_vals else None,
        "conservative_net_expectancy_pct": round(statistics.mean(conservative_vals), 4) if conservative_vals else None,
        "cost_basis_note": (
            f"costs.round_trip_cost_pct statutory+DP at \u20b9{notional:,.0f} notional "
            "(excludes slippage; conservative column adds unknown-ADV slippage)."
        ),
        "cost_basis": "costs.round_trip_cost_pct statutory+DP at configured notional, excludes slippage",
        "n_skipped_bad_horizon": skipped_bad_h,
        "errors": errors,
    }


def compute_rule_attribution(
    rule_events: list[dict[str, Any]] | None,
    fills: list[dict[str, Any]] | None,
    outcomes: list[dict[str, Any]] | None,
    forward_return_fn: Callable[[str, str, int], dict[str, Any] | None] | None,
    *,
    forward_days: int = 30,
    execution_window_days: int = 7,
    min_n: int = 5,
) -> dict[str, Any]:
    events = [e for e in (rule_events or []) if isinstance(e, dict)]
    fill_rows = [f for f in (fills or []) if isinstance(f, dict)]
    outcome_rows = [o for o in (outcomes or []) if isinstance(o, dict)]
    if not events and not fill_rows:
        return {
            "status": "INSUFFICIENT_DATA", "by_rule": [], "suggestions_vs_executed": {},
            "user_override": {"override_count": 0, "status": "INSUFFICIENT_DATA"},
            "totals": {"triggers": 0, "theses": 0, "executed_actions": 0, "overrides": 0,
                       "fills": len(fill_rows), "outcomes_available": len(outcome_rows)},
            "window": {"forward_days": forward_days, "execution_days": execution_window_days}, "errors": [],
        }
    excluded = {"THESIS_NOTE", "THESIS_ACK", "THESIS_OVERRIDE"}
    triggers_by_rule: dict[str, list[dict[str, Any]]] = {}
    overrides: list[dict[str, Any]] = []
    exec_events = [e for e in events if str(e.get("event_type") or "").upper() in ("USER_TRIM", "USER_SELL", "USER_BUY", "USER_ARCHIVE", "USER_EXIT")]
    for f in fill_rows:
        day = str(f.get("trade_date") or f.get("created_at") or "")[:10]
        if not day:
            continue
        exec_events.append({
            "thesis_id": str(f.get("thesis_id") or ""),
            "ticker": str(f.get("ticker") or ""),
            "event_date": day,
            "event_type": "USER_FILL",
            "rule_key": "",
            "detail_key": str(f.get("fill_id") or ""),
            "_side": str(f.get("side") or ""),
        })
    for e in events:
        et = str(e.get("event_type") or "").upper()
        if et == "THESIS_OVERRIDE" or str(e.get("rule_key") or "") == "user_override":
            overrides.append(e)
            continue
        if et in excluded or not (et.startswith("THESIS_ACTION_") or et.startswith("THESIS_")):
            continue
        if et.startswith("THESIS_") and et in ("THESIS_ACK", "THESIS_NOTE", "THESIS_OVERRIDE"):
            continue
        rule = str(e.get("rule_key") or "unknown")
        triggers_by_rule.setdefault(rule, []).append(e)

    def _parse_dt(raw: Any) -> datetime | None:
        s = str(raw or "").strip()
        if not s:
            return None
        try:
            return datetime.fromisoformat(s[:19])
        except ValueError:
            d = _parse_day(s)
            return datetime.combine(d, datetime.min.time()) if d else None

    fwd_cache: dict[tuple[str, str], float | None] = {}

    def _fwd(e: dict[str, Any]) -> float | None:
        if forward_return_fn is None:
            return None
        ticker = str(e.get("ticker") or "").upper()
        d = str(e.get("event_date") or "")[:10]
        if not ticker or not d:
            return None
        key = (ticker, d)
        if key in fwd_cache:
            return fwd_cache[key]
        try:
            res = forward_return_fn(ticker, d, forward_days)
        except Exception:
            res = None
        val = _num(res.get("excess_ret_pct")) if isinstance(res, dict) else None
        fwd_cache[key] = val
        return val

    by_rule: list[dict[str, Any]] = []
    for rule, items in sorted(triggers_by_rule.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        seen = set()
        distinct = []
        for e in items:
            key = (str(e.get("thesis_id") or ""), str(e.get("event_type") or ""), str(e.get("rule_key") or ""), str(e.get("detail_key") or e.get("event_date") or ""))
            if key in seen:
                continue
            seen.add(key)
            distinct.append(e)
        events_types = {str(e.get("event_type") or "").upper() for e in distinct}
        protective = any((t.replace("THESIS_ACTION_", "") in ("TRIM", "EXIT", "THESIS_BROKEN", "TIME_STOP", "ROTATE") or t in ("THESIS_BROKEN", "THESIS_EXIT", "THESIS_TRIM", "THESIS_TIME_STOP", "THESIS_ROTATE")) for t in events_types)
        fwd_vals = [v for v in (_fwd(e) for e in distinct) if v is not None]
        # Executions: USER_* event or recorded fill on same thesis/rule within a
        # forward-looking window only (a trade before the suggestion is not execution).
        executions = 0
        for e in distinct:
            tid = str(e.get("thesis_id") or "")
            dt = _parse_dt(e.get("event_date"))
            if dt is None or not tid:
                continue
            matched = False
            for x in exec_events:
                if str(x.get("thesis_id") or "") != tid:
                    continue
                x_rule = str(x.get("rule_key") or "")
                if x_rule != rule and x_rule != "":
                    continue
                xdt = _parse_dt(x.get("event_date"))
                if xdt is None:
                    continue
                delta_days = (xdt - dt).total_seconds() / 86400.0
                if 0.0 <= delta_days <= float(execution_window_days):
                    matched = True
                    break
            if matched:
                executions += 1
        n = len(distinct)
        exec_rate = round(100.0 * executions / n, 2) if n else None
        fp_recovery = round(100.0 * sum(1 for v in fwd_vals if v > 0) / len(fwd_vals), 2) if fwd_vals else None
        by_rule.append({
            "rule_key": rule,
            "triggers": n,
            "theses": len({str(e.get("thesis_id") or "") for e in distinct if e.get("thesis_id")}),
            "suggested_actions": sorted(events_types),
            "protective": protective,
            "executions": executions,
            "execution_rate_pct": exec_rate,
            "scored_n": len(fwd_vals),
            "forward_excess_mean_pct": round(statistics.mean(fwd_vals), 4) if fwd_vals else None,
            "forward_excess_median_pct": round(statistics.median(fwd_vals), 4) if fwd_vals else None,
            "forward_hit_rate_pct": round(100.0 * sum(1 for v in fwd_vals if v > 0) / len(fwd_vals), 2) if fwd_vals else None,
            "false_positive_recovery_pct": fp_recovery,
            "avoided_underperform_pct": (round(100.0 - fp_recovery, 2) if (protective and fp_recovery is not None) else None),
            "suggestions_vs_executed": {
                "suggestions": n,
                "executed_n": executions,
                "execution_rate_pct": exec_rate,
                "unexecuted_n": n - executions,
                "status": "OK" if n >= min_n else "INSUFFICIENT",
            },
            "status": "OK" if len(fwd_vals) >= min_n else "INSUFFICIENT",
        })
    override_vals: list[float] = []
    for e in overrides:
        v = _fwd(e)
        if v is not None:
            override_vals.append(v)
    override_help = round(100.0 * sum(1 for v in override_vals if v > 0) / len(override_vals), 2) if override_vals else None
    override_hurt = round(100.0 * sum(1 for v in override_vals if v < 0) / len(override_vals), 2) if override_vals else None
    any_ok = any(r["status"] == "OK" for r in by_rule)
    return {
        "status": "OK" if any_ok else ("INSUFFICIENT" if by_rule else "INSUFFICIENT_DATA"),
        "window": {"forward_days": forward_days, "execution_days": execution_window_days,
                   "execution_direction": "suggestion_time <= execution_time <= suggestion_time + execution_days"},
        "by_rule": by_rule[:25],
        "suggestions_vs_executed": {r["rule_key"]: r["suggestions_vs_executed"] for r in by_rule[:25]},
        "user_override": {
            "override_count": len(overrides),
            "scored_n": len(override_vals),
            "override_forward_excess_mean_pct": round(statistics.mean(override_vals), 4) if override_vals else None,
            "override_helped_pct": override_help,
            "override_hurt_pct": override_hurt,
            "status": "OK" if len(override_vals) >= min_n else "INSUFFICIENT",
        },
        "totals": {
            "triggers": sum(r["triggers"] for r in by_rule),
            "theses": len({str(e.get("thesis_id") or "") for e in events if e.get("thesis_id")}),
            "executed_actions": len(exec_events),
            "overrides": len(overrides),
            "fills": len(fill_rows),
            "outcomes_available": len(outcome_rows),
        },
        "errors": [],
    }


def compute_event_reliability(
    events: list[dict[str, Any]] | None,
    forward_return_fn: Callable[[str, str, int], dict[str, Any] | None] | None,
    *,
    forward_days: int = 30,
    min_forward_n: int = 10,
) -> dict[str, Any]:
    rows = [e for e in (events or []) if isinstance(e, dict)]
    if not rows:
        return {"status": "INSUFFICIENT_DATA", "min_forward_n": min_forward_n, "groups": [], "totals": {"events": 0}, "errors": []}
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for e in rows:
        key = (str(e.get("source") or "other"), str(e.get("event_type") or "other"), str(e.get("polarity") or "neutral"))
        groups.setdefault(key, []).append(e)
    fwd_cache: dict[tuple[str, str], float | None] = {}
    out_groups: list[dict[str, Any]] = []
    for (source, etype, polarity), items in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        n = len(items)
        if n < 3:
            continue
        verified = [1 if e.get("verified") else 0 for e in items]
        rels = [float(_num(e.get("source_reliability")) or 0.0) for e in items]
        mats = [float(_num(e.get("materiality_score")) or 0.0) for e in items]
        llm_share = 100.0 * sum(1 for e in items if str(e.get("extraction_method") or "") == "llm_residual") / n
        fwd_vals: list[float] = []
        if forward_return_fn is not None:
            for e in items:
                tk = str(e.get("ticker") or "").upper()
                d = str(e.get("event_date") or "")[:10]
                if not tk or not d:
                    continue
                key = (tk, d)
                if key in fwd_cache:
                    v = fwd_cache[key]
                else:
                    try:
                        res = forward_return_fn(tk, d, forward_days)
                    except Exception:
                        res = None
                    v = _num(res.get("excess_ret_pct")) if isinstance(res, dict) else None
                    fwd_cache[key] = v
                if v is not None:
                    fwd_vals.append(v)
        consistency = None
        if fwd_vals:
            if polarity == "positive":
                consistency = 100.0 * sum(1 for v in fwd_vals if v > 0) / len(fwd_vals)
            elif polarity == "negative":
                consistency = 100.0 * sum(1 for v in fwd_vals if v < 0) / len(fwd_vals)
            else:
                consistency = 100.0 * sum(1 for v in fwd_vals if abs(v) <= 2.0) / len(fwd_vals)
        if fwd_vals:
            st = "OK" if len(fwd_vals) >= min_forward_n else "LOW_SAMPLE"
        else:
            st = "NO_FORWARD_DATA"
        out_groups.append({
            "source": source,
            "event_type": etype,
            "polarity": polarity,
            "n": n,
            "verified_pct": round(100.0 * sum(verified) / n, 2),
            "mean_source_reliability": round(statistics.mean(rels), 3),
            "mean_materiality": round(statistics.mean(mats), 3),
            "llm_share_pct": round(llm_share, 2),
            "forward_n": len(fwd_vals),
            "mean_forward_excess_pct": round(statistics.mean(fwd_vals), 4) if fwd_vals else None,
            "median_forward_excess_pct": round(statistics.median(fwd_vals), 4) if fwd_vals else None,
            "direction_consistency_pct": round(consistency, 2) if consistency is not None else None,
            "status": st,
        })
    out_groups = out_groups[:30]
    any_ok = any(g["status"] == "OK" for g in out_groups)
    return {
        "status": "OK" if any_ok else ("LOW_SAMPLE" if out_groups else "INSUFFICIENT_DATA"),
        "min_forward_n": min_forward_n,
        "groups": out_groups,
        "totals": {"events": len(rows), "groups": len(out_groups)},
        "direction_definition": "positive: forward excess > 0; negative: < 0; neutral/mixed: |excess| <= 2% no-edge band.",
        "errors": [],
    }


def compute_thesis_paper_gate(calibration: dict[str, Any], scorecard: dict[str, Any]) -> dict[str, Any]:
    cal = calibration if isinstance(calibration, dict) else {}
    sc = scorecard if isinstance(scorecard, dict) else {}
    matured = _safe_int(cal.get("n_matured_theses")) or 0
    min_matured = _cfg_int("THESIS_CALIBRATION_MIN_MATURED", 30)
    full_target = _cfg_int("THESIS_CALIBRATION_FULL_TARGET", 100)
    primary_h = _cfg_int("THESIS_CALIBRATION_PRIMARY_HORIZON", 30)
    scen = cal.get("scenario_calibration") if isinstance(cal.get("scenario_calibration"), dict) else {}
    ev_ic = sc.get("ev_ic") if isinstance(sc.get("ev_ic"), dict) else (cal.get("ev_ic") if isinstance(cal.get("ev_ic"), dict) else {})
    brier = _num(scen.get("brier"))
    brier_base = _num(scen.get("brier_baseline"))
    ece = _num(scen.get("ece"))
    net_obj = sc.get("net_expectancy") if isinstance(sc.get("net_expectancy"), dict) else {}
    net = _num(sc.get("net_expectancy_after_costs_pct"))
    if net is None:
        net = _num(cal.get("net_expectancy_after_costs_pct"))
    net_status = str(net_obj.get("status") or cal.get("net_expectancy_status") or "").upper()
    net_status_ok = (not net_status) or net_status == "OK"
    ev_rank_ic = _num(ev_ic.get("ev_rank_ic"))
    horizon = _safe_int(cal.get("horizon_days"))
    horizon_ok = horizon == primary_h if cal.get("horizon_days") is not None else True
    criteria = {
        "brier_beats_base": bool(brier is not None and brier_base is not None and brier < brier_base),
        "ece_le_0_1": bool(ece is not None and ece <= _cfg_float("CALIBRATION_ECE_MAX", 0.10)),
        "ev_rank_ic_positive": bool(str(ev_ic.get("status") or "").upper() == "OK" and ev_rank_ic is not None and ev_rank_ic > 0),
        "net_expectancy_after_costs_positive": bool(net is not None and net > 0 and net_status_ok),
    }
    min_met = matured >= min_matured
    full_met = matured >= full_target
    blockers: list[str] = []
    if not horizon_ok:
        blockers.append(f"HORIZON_NOT_PRIMARY({horizon}!={primary_h})")
    if not min_met:
        blockers.append(f"MATURED_BELOW_MIN({matured}<{min_matured})")
    if not full_met:
        blockers.append(f"FULL_TARGET_NOT_MET({matured}/{full_target})")
    if not criteria["brier_beats_base"]:
        blockers.append("BRIER_NOT_BELOW_BASELINE")
    if not criteria["ece_le_0_1"]:
        blockers.append("ECE_ABOVE_0.1")
    if not criteria["ev_rank_ic_positive"]:
        blockers.append("EV_RANK_IC_NOT_POSITIVE")
    if not criteria["net_expectancy_after_costs_positive"]:
        blockers.append("NET_EXPECTANCY_NOT_POSITIVE")
    if cal.get("errors"):
        blockers.append("CALIBRATION_ERRORS_PRESENT")
    statistical_ok = all(criteria.values()) and horizon_ok and not cal.get("errors")
    promotable = bool(min_met and full_met and statistical_ok)
    promotion_candidate = bool(min_met and not full_met and statistical_ok)
    status = "PROMOTABLE" if promotable else "PAPER_ONLY"
    warning = ""
    if status == "PAPER_ONLY" and (
        bool(getattr(config, "ENABLE_EV_SIZING", False))
        or str(getattr(config, "DECISION_POLICY", "legacy")) != "legacy"
        or bool(getattr(config, "ENABLE_CALIBRATED_PROBABILITIES", False))
    ):
        warning = "CONFIG_PRECEDES_GATE: flags enabled before PROMOTABLE; recommend reverting (read-only warning, no auto change)."
    return {
        "status": status,
        "paper_only": status != "PROMOTABLE",
        "matured": matured,
        "min_matured": min_matured,
        "full_target": full_target,
        "progress_to_min_pct": round(min(100.0, 100.0 * matured / max(1, min_matured)), 1),
        "progress_to_full_pct": round(min(100.0, 100.0 * matured / max(1, full_target)), 1),
        "min_matured_met": min_met,
        "full_target_met": full_met,
        "criteria": criteria,
        "blocking_reasons": [] if promotable else blockers,
        "promotion_candidate": promotion_candidate,
        "config_precedence_warning": warning,
        "note": "PAPER_ONLY: live sizing/action flags must stay legacy/false. PROMOTABLE only permits an optional human config edit; never auto-applied.",
    }


def build_calibration_payload(
    *,
    scorecard: dict[str, Any],
    matured_rows: list[dict[str, Any]] | None = None,
    generated_at: str | None = None,
    horizon_days: int | None = None,
) -> dict[str, Any]:
    """Build calibration.json payload (PRIOR_ONLY unless probability quality gates pass)."""
    sc = scorecard if isinstance(scorecard, dict) else {}
    h = int(horizon_days if horizon_days is not None else _cfg_int("THESIS_CALIBRATION_PRIMARY_HORIZON", 30))
    scen = sc.get("scenario_calibration") if isinstance(sc.get("scenario_calibration"), dict) else {}
    maturity = sc.get("maturity") if isinstance(sc.get("maturity"), dict) else {}
    raw_n = sc.get("n_matured_theses")
    if raw_n is not None and _safe_int(raw_n) is not None:
        n_matured = int(_safe_int(raw_n))
    elif maturity.get("matured_theses_30d") is not None and _safe_int(maturity.get("matured_theses_30d")) is not None:
        n_matured = int(_safe_int(maturity.get("matured_theses_30d")))
    else:
        n_matured = len({
            str(r.get("thesis_id") or i)
            for i, r in enumerate(matured_rows or [])
            if isinstance(r, dict) and _is_matured_outcome(r)
            and (r.get("horizon_days") is None or _safe_int(r.get("horizon_days")) == h)
        })
    errors = list(sc.get("errors") or [])
    # Empirical first-touch frequencies for standard scenarios. Never fabricate 0%
    # frequencies when counts are absent; leave empirical_pct None instead.
    counts_present = isinstance(scen.get("counts_realized"), dict) and str(scen.get("status") or "").upper() == "OK"
    counts = scen.get("counts_realized") if counts_present else {}
    raw_emp_n = scen.get("n_theses_with_probs") if scen.get("n_theses_with_probs") is not None else scen.get("n_theses")
    n_for_emp = int(_safe_int(raw_emp_n) or 0) if counts_present else 0
    brier = _num(scen.get("brier"))
    brier_base = _num(scen.get("brier_baseline"))
    ece = _num(scen.get("ece"))
    min_n = _cfg_int("THESIS_CALIBRATION_MIN_MATURED", 30)
    calibrated = bool(
        n_matured >= min_n and str(scen.get("status") or "").upper() == "OK"
        and brier is not None and brier_base is not None and brier < brier_base
        and (scen.get("brier_skill_score") is not None and float(scen.get("brier_skill_score")) > 0)
        and ece is not None and ece <= _cfg_float("CALIBRATION_ECE_MAX", 0.10)
        and not errors
    )
    prior = {"bear": 25.0, "base": 50.0, "bull": 25.0}
    prob_map: dict[str, Any] = {}
    for name in STANDARD_SCENARIOS:
        if counts_present and n_for_emp > 0:
            c = int(_num(counts.get(name)) or 0)
            emp = round(100.0 * c / n_for_emp, 2)
        else:
            c = 0
            emp = None
        prob_map[name] = {
            "prior_pct": prior[name],
            "empirical_pct": emp,
            "posterior_pct": emp if (calibrated and emp is not None) else prior[name],
            "count": c,
            "n": n_for_emp if emp is not None else 0,
        }
    ev_ic = sc.get("ev_ic") if isinstance(sc.get("ev_ic"), dict) else {}
    net = sc.get("net_expectancy") if isinstance(sc.get("net_expectancy"), dict) else {}
    warnings = list(sc.get("warnings") or [])
    net_status = str(net.get("status") or "").upper()
    ev_ok = str(ev_ic.get("status") or "").upper() == "OK" and (_num(ev_ic.get("ev_rank_ic")) or 0.0) > 0
    net_ok = net_status == "OK" and (_num(net.get("net_expectancy_after_costs_pct")) or 0.0) > 0
    if calibrated and not (ev_ok and net_ok):
        warnings.append("CALIBRATED_BUT_EV_OR_NET_NOT_CONFIRMED: probability calibration passed, paper gate still PAPER_ONLY until EV IC and net expectancy pass.")
    payload = {
        "schema_version": 1,
        "status": "CALIBRATED" if calibrated else "PRIOR_ONLY",
        "generated_at": str(generated_at or datetime.now().isoformat(timespec="seconds")),
        "horizon_days": h,
        "n_matured_theses": n_matured,
        "n_pairs": int(_safe_int(scen.get("n_pairs")) or 0),
        "probability_map": prob_map,
        "scenario_calibration": {
            "status": scen.get("status") or "INSUFFICIENT",
            "n_theses": scen.get("n_theses") or 0,
            "n_theses_with_probs": scen.get("n_theses_with_probs") or 0,
            "min_matured": scen.get("min_matured") or min_n,
            "brier": brier, "brier_baseline": brier_base,
            "brier_skill_score": scen.get("brier_skill_score"),
            "log_loss": scen.get("log_loss"), "log_loss_baseline": scen.get("log_loss_baseline"),
            "ece": ece, "mce": scen.get("mce"), "reliability": scen.get("reliability") or [],
            "by_scenario": scen.get("by_scenario") or {},
            "n_censored_none": scen.get("n_censored_none") or 0,
            "n_unanchored": scen.get("n_unanchored") or 0,
            "n_missing_probs": scen.get("n_missing_probs") or 0,
        },
        "ev_ic": {
            "status": ev_ic.get("status") or "INSUFFICIENT",
            "horizon_days": ev_ic.get("horizon_days") or h,
            "ev_rank_ic": ev_ic.get("ev_rank_ic"), "n": ev_ic.get("n") or 0,
            "ev_per_unit_risk_ic": ev_ic.get("ev_per_unit_risk_ic"),
            "conviction_rank_ic": ev_ic.get("conviction_rank_ic"),
            "quantiles": ev_ic.get("quantiles") or [],
            "top_minus_bottom_pct": ev_ic.get("top_minus_bottom_pct"),
            "monotonic": ev_ic.get("monotonic"),
        },
        "net_expectancy_after_costs_pct": net.get("net_expectancy_after_costs_pct"),
        "net_expectancy_status": net_status or "INSUFFICIENT",
        "net_expectancy_n": net.get("n") or 0,
        "gross_expectancy_pct": net.get("gross_expectancy_pct"),
        "cost_basis": net.get("cost_basis_note") or "costs.round_trip_cost_pct statutory+DP, excludes slippage",
        "fit_window": sc.get("fit_window") or {},
        "stale": False,
        "warnings": warnings,
        "errors": errors,
    }
    payload["paper_gate"] = compute_thesis_paper_gate(payload, {
        "ev_ic": payload["ev_ic"],
        "net_expectancy_after_costs_pct": payload["net_expectancy_after_costs_pct"],
        "net_expectancy": net,
    })
    return payload


def _default_calibration(errors: list[str] | None = None) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "status": "PRIOR_ONLY",
        "generated_at": "",
        "horizon_days": _cfg_int("THESIS_CALIBRATION_PRIMARY_HORIZON", 30),
        "n_matured_theses": 0,
        "n_pairs": 0,
        "probability_map": {n: {"prior_pct": p, "empirical_pct": None, "posterior_pct": p, "count": 0, "n": 0}
                            for n, p in (("bear", 25.0), ("base", 50.0), ("bull", 25.0))},
        "scenario_calibration": {"status": "INSUFFICIENT", "brier": None, "brier_baseline": None,
                                 "brier_skill_score": None, "log_loss": None, "log_loss_baseline": None,
                                 "ece": None, "mce": None, "reliability": [], "by_scenario": {}},
        "ev_ic": {"status": "INSUFFICIENT", "ev_rank_ic": None, "n": 0, "quantiles": []},
        "net_expectancy_after_costs_pct": None,
        "net_expectancy_status": "INSUFFICIENT",
        "gross_expectancy_pct": None,
        "cost_basis": "costs.round_trip_cost_pct statutory+DP, excludes slippage",
        "fit_window": {},
        "stale": False,
        "warnings": [],
        "errors": list(errors or []),
    }


def load_calibration(path: Path | str | None = None) -> dict[str, Any]:
    fp = Path(path) if path is not None else DEFAULT_CALIBRATION_PATH
    if not fp.is_file():
        return _default_calibration([])
    try:
        if fp.stat().st_size > 1_000_000:
            return _default_calibration(["calibration.json: file too large (>1MB)"])
        raw = json.loads(fp.read_text(encoding="utf-8"))
    except Exception as exc:
        return _default_calibration([f"calibration.json: invalid JSON ({type(exc).__name__})"])
    if not isinstance(raw, dict):
        return _default_calibration(["calibration.json: expected JSON object"])
    doc = dict(raw)
    errors = list(doc.get("errors") or []) if isinstance(doc.get("errors"), list) else []
    fail_prior = False
    if _safe_int(doc.get("schema_version")) != 1:
        fail_prior = True
        errors.append("calibration.json: unsupported or missing schema_version")
    status = str(doc.get("status") or "PRIOR_ONLY").upper()
    if status not in ("PRIOR_ONLY", "CALIBRATED"):
        status = "PRIOR_ONLY"
    stale = False
    gen_raw = doc.get("generated_at")
    if not gen_raw:
        if status == "CALIBRATED":
            fail_prior = True
            errors.append("calibration.json: missing generated_at (fail-safe PRIOR_ONLY)")
    else:
        try:
            gen = datetime.fromisoformat(str(gen_raw).replace("Z", "+00:00"))
            now = datetime.now(gen.tzinfo) if gen.tzinfo is not None else datetime.now()
            stale = (now - gen).days > _cfg_int("CALIBRATION_STALE_DAYS", 45)
        except (ValueError, TypeError):
            if status == "CALIBRATED":
                fail_prior = True
                errors.append("calibration.json: invalid generated_at (fail-safe PRIOR_ONLY)")
            stale = True
    doc["status"] = "PRIOR_ONLY" if fail_prior else status
    doc["errors"] = errors
    doc["stale"] = bool(doc.get("stale")) or stale
    return doc


def save_calibration(payload: dict[str, Any], path: Path | str | None = None) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("calibration payload must be a dict")
    fp = Path(path) if path is not None else DEFAULT_CALIBRATION_PATH
    fp.parent.mkdir(parents=True, exist_ok=True)
    doc = dict(payload)
    tmp_name = ""
    try:
        fd, tmp_name = tempfile.mkstemp(prefix=f"{fp.name}.", suffix=".tmp", dir=str(fp.parent))
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(doc, ensure_ascii=False, indent=2))
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp_name, fp)
        tmp_name = ""
    finally:
        if tmp_name and os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    return doc


def _project_standard_probs(
    targets: dict[int, float],
    lo: dict[int, float],
    hi: dict[int, float],
    total: float,
) -> dict[int, float]:
    """Project desired probabilities onto simplex total within per-item [lo, hi]."""
    x = {i: max(lo[i], min(hi[i], float(targets[i]))) for i in targets}
    keys = list(x.keys())
    for _ in range(80):
        diff = float(total) - sum(x.values())
        if abs(diff) < 1e-9:
            break
        if diff > 0:
            room = {i: max(0.0, hi[i] - x[i]) for i in keys}
        else:
            room = {i: max(0.0, x[i] - lo[i]) for i in keys}
        cap_sum = sum(room.values())
        if cap_sum <= 1e-12:
            break
        step = min(abs(diff), cap_sum)
        sign = 1.0 if diff > 0 else -1.0
        for i in keys:
            x[i] = max(lo[i], min(hi[i], x[i] + sign * step * room[i] / cap_sum))
    # Round to 2 decimals and absorb tiny residual within the bounds.
    xr = {i: round(x[i], 2) for i in keys}
    for _ in range(max(3, len(keys) * 2)):
        resid = round(float(total) - sum(xr.values()), 2)
        if abs(resid) < 0.005:
            break
        if resid > 0:
            i = max(keys, key=lambda k: hi[k] - xr[k])
            xr[i] = round(min(hi[i], xr[i] + resid), 2)
        else:
            i = max(keys, key=lambda k: xr[k] - lo[k])
            xr[i] = round(max(lo[i], xr[i] + resid), 2)
    return xr


def adjust_probabilities(
    scenarios: list[dict[str, Any]],
    calibration: dict[str, Any] | None = None,
    *,
    horizon_days: int | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Bayesian shrink of scenario probabilities ONLY when explicitly enabled + CALIBRATED + fresh."""
    base_scenarios, norm_meta = normalize_scenario_probabilities(scenarios or [])
    meta: dict[str, Any] = {
        "applied": False, "reason": "", "calibration_status": str((calibration or {}).get("status") or "PRIOR_ONLY"),
        "per_scenario": [], "warnings": list(norm_meta.get("warnings") or []),
    }
    cal = calibration if isinstance(calibration, dict) else None
    target_h = _safe_int(horizon_days) or _cfg_int("THESIS_CALIBRATION_PRIMARY_HORIZON", 30)
    if not bool(getattr(config, "ENABLE_CALIBRATED_PROBABILITIES", False)):
        meta["reason"] = "DISABLED"
        return base_scenarios, meta
    if cal is None or str(cal.get("status") or "").upper() != "CALIBRATED":
        meta["reason"] = "PRIOR_ONLY"
        return base_scenarios, meta
    if bool(cal.get("stale")):
        meta["reason"] = "STALE"
        return base_scenarios, meta
    if not cal.get("generated_at"):
        meta["reason"] = "MISSING_GENERATED_AT"
        return base_scenarios, meta
    cal_h = _safe_int(cal.get("horizon_days"))
    if cal_h is not None and cal_h != target_h:
        meta["reason"] = "HORIZON_MISMATCH"
        return base_scenarios, meta
    n_matured = _safe_int(cal.get("n_matured_theses")) or 0
    if n_matured <= 0:
        meta["reason"] = "NO_MATURED_DATA"
        return base_scenarios, meta
    max_n = max(1, _cfg_int("CALIBRATION_MAX_EFFECTIVE_N", 200))
    prior_k = max(0.0, _cfg_float("CALIBRATION_PRIOR_WEIGHT", 20.0))
    max_shift = max(0.0, _cfg_float("CALIBRATION_MAX_SHIFT", 0.25))
    eff_n = min(n_matured, max_n)
    w = eff_n / (eff_n + prior_k) if (eff_n + prior_k) > 0 else 0.0
    prob_map = cal.get("probability_map") if isinstance(cal.get("probability_map"), dict) else {}
    std_idx = [i for i, sc in enumerate(base_scenarios) if str(sc.get("name") or "").strip().lower() in STANDARD_SCENARIOS]
    if not std_idx:
        meta["reason"] = "NO_STANDARD_SCENARIOS"
        return base_scenarios, meta
    declared_pct: dict[int, float] = {}
    declare_frac: dict[int, float] = {}
    empirical_pct: dict[int, float | None] = {}
    targets: dict[int, float] = {}
    lo: dict[int, float] = {}
    hi: dict[int, float] = {}
    shift_pct = max_shift * 100.0
    for i in std_idx:
        name = str(base_scenarios[i].get("name") or "").strip().lower()
        decl = float(_num(base_scenarios[i].get("probability")) or 0.0)
        declared_pct[i] = decl
        declare_frac[i] = decl / 100.0
        pm = prob_map.get(name) if isinstance(prob_map.get(name), dict) else {}
        emp = _num(pm.get("empirical_pct"))
        if emp is None:
            c = _num(pm.get("count"))
            n = _num(pm.get("n"))
            if c is not None and n is not None and n > 0:
                emp = 100.0 * c / n
        empirical_pct[i] = None if emp is None else max(0.0, min(100.0, float(emp)))
        # No empirical data -> shrink target stays at declared (never fabricate).
        emp_frac = declare_frac[i] if empirical_pct[i] is None else empirical_pct[i] / 100.0
        desired = 100.0 * (w * emp_frac + (1.0 - w) * declare_frac[i])
        lo[i] = max(1.0, decl - shift_pct)
        hi[i] = min(99.0, decl + shift_pct)
        if lo[i] > hi[i]:
            lo[i] = hi[i] = decl
        targets[i] = max(lo[i], min(hi[i], desired))
    non_std_sum = sum(float(_num(base_scenarios[i].get("probability")) or 0.0) for i in range(len(base_scenarios)) if i not in std_idx)
    remaining = max(0.0, 100.0 - non_std_sum)
    # Feasibility safety: if bounds cannot sum to remaining, widen symmetrically.
    if sum(lo[i] for i in std_idx) > remaining + 1e-9 or sum(hi[i] for i in std_idx) < remaining - 1e-9:
        for i in std_idx:
            lo[i], hi[i] = 0.01, 99.99
    adjusted_probs = _project_standard_probs(targets, lo, hi, remaining)
    final = [dict(sc) for sc in base_scenarios]
    for i, sc in enumerate(final):
        if i in adjusted_probs:
            sc["probability"] = round(float(adjusted_probs[i]), 2)
    per_scenario: list[dict[str, Any]] = []
    changed = False
    for i, sc in enumerate(final):
        name = sc.get("name")
        decl = declared_pct.get(i, float(_num(sc.get("probability")) or 0.0))
        adj = float(_num(sc.get("probability")) or 0.0)
        if i in std_idx:
            if abs(adj - decl) > 0.005:
                changed = True
            per_scenario.append({
                "name": name, "declared_pct": round(decl, 2),
                "empirical_pct": None if empirical_pct.get(i) is None else round(float(empirical_pct[i]), 2),
                "adjusted_pct": round(adj, 2),
                "delta_pp": round(adj - decl, 2),
                "bounds_pct": [round(lo[i], 2), round(hi[i], 2)],
            })
        else:
            per_scenario.append({
                "name": name, "declared_pct": round(decl, 2),
                "empirical_pct": None, "adjusted_pct": round(adj, 2),
                "delta_pp": round(adj - decl, 2), "bounds_pct": None,
                "untouched": True,
            })
    meta.update({
        "applied": bool(changed),
        "reason": "" if changed else "NO_CHANGE",
        "calibration_status": "CALIBRATED",
        "n_matured": n_matured,
        "weight_w": round(w, 4),
        "prior_weight_k": prior_k,
        "max_shift": max_shift,
        "per_scenario": per_scenario,
        "warnings": list(norm_meta.get("warnings") or []),
    })
    return (final, meta) if changed else (base_scenarios, meta)
