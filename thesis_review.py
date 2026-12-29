"""Offline-first thesis & pool calibration review CLI (Phase 7).

Runs both deterministic loops with read-only candles (injectable fetcher):
  pool loop  -> candidate_outcomes in data/journal.db
  thesis loop -> thesis_outcomes in data/journal.db + data/calibration.json
Writes an honest Markdown report; never applies calibration/proposals/config changes.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

import config
from tl_tools.core import pool_calibration as pc
from tl_tools.core import thesis_calibration as tc
from tl_tools.core.db import open_db_ro
from tl_tools.core.events import EventStore
from tl_tools.core.evidence import EvidenceStore
from tl_tools.core.thesis import ThesisStore
from tl_tools.core.validation import close_on_or_after

DEFAULT_HORIZONS = (30, 90, 180, 365)
DEFAULT_CALIBRATION_PATH = config.DATA_DIR / "calibration.json"
DEFAULT_REPORT_PREFIX = "thesis_review_"


def _parse_day(raw: Any) -> date | None:
    s = str(raw or "").strip()[:10]
    if not s:
        return None
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def _validate_as_of(as_of: str) -> date:
    d = _parse_day(as_of)
    if d is None:
        raise ValueError("Invalid as_of date (expected YYYY-MM-DD).")
    if d > date.today():
        raise ValueError("as_of cannot be in the future.")
    return d


def _has_table(db: Path, table: str) -> bool:
    if not db.is_file():
        return False
    try:
        with open_db_ro(db) as conn:
            return conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).fetchone() is not None
    except Exception:
        return False


def _default_fetch_candles(
    ticker: str,
    *,
    cache: Any = None,
    instrument_map: dict[str, str] | None = None,
    isin_map: dict[str, str] | None = None,
) -> tuple[list[dict[str, Any]], str]:
    from tl_tools.approved import upstox_data

    tk = str(ticker or "").strip().upper()
    if tk in ("NIFTY500", "NIFTY_500", "NIFTY 500"):
        key = upstox_data.NIFTY500_KEY
    else:
        key = upstox_data.resolve_instrument_key(
            tk,
            isin=(isin_map or {}).get(tk),
            instrument_map=instrument_map,
        )
    if not key:
        return [], "unresolved_instrument"
    try:
        res = upstox_data.fetch_daily_candles(key, days=900, cache=cache)
        if isinstance(res, tuple) and len(res) == 2:
            candles, status = res
            return list(candles or []), str(status or "ok")
        return list(res or []), "ok"
    except Exception as exc:
        return [], f"error:{type(exc).__name__}"


def _journal_ev_map(db: Path) -> tuple[dict[str, dict[str, Any]], list[str]]:
    errors: list[str] = []
    if not _has_table(db, "journal_entries"):
        return {}, errors
    try:
        with open_db_ro(db) as conn:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(journal_entries)").fetchall()}
            if "thesis_id" not in cols:
                return {}, errors
            wanted = [
                c for c in (
                    "thesis_id", "ev_excess_pct", "ev_per_unit_risk",
                    "conviction_score", "ev_confidence", "ev_return_pct",
                )
                if c in cols
            ]
            rows = conn.execute(
                f"SELECT {','.join(wanted)} FROM journal_entries "
                "WHERE thesis_id IS NOT NULL AND thesis_id != '' ORDER BY id ASC"
            ).fetchall()
    except Exception as exc:
        return {}, [f"journal_ev: {type(exc).__name__}"]
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        d = dict(r)
        tid = str(d.get("thesis_id") or "")
        if tid:
            out[tid] = d
    return out, errors


def _rule_events(db: Path, limit: int = 5000) -> tuple[list[dict[str, Any]], list[str]]:
    errors: list[str] = []
    if not _has_table(db, "position_events"):
        return [], errors
    try:
        with open_db_ro(db) as conn:
            cols = {
                r[1] for r in conn.execute("PRAGMA table_info(position_events)").fetchall()
            }
            wanted = [
                c for c in (
                    "ticker", "event_date", "event_type", "thesis_id",
                    "rule_key", "detail_key", "detail", "price",
                )
                if c in cols
            ]
            if not wanted:
                return [], errors
            rows = conn.execute(
                f"SELECT {','.join(wanted)} FROM position_events ORDER BY event_date ASC, id ASC LIMIT ?",
                (int(limit),),
            ).fetchall()
        return [dict(r) for r in rows], errors
    except Exception as exc:
        return [], [f"rule_events: {type(exc).__name__}"]


def _fills(db: Path, limit: int = 5000) -> tuple[list[dict[str, Any]], list[str]]:
    errors: list[str] = []
    if not _has_table(db, "position_fills"):
        return [], errors
    try:
        with open_db_ro(db) as conn:
            rows = conn.execute(
                "SELECT * FROM position_fills ORDER BY trade_date ASC, created_at ASC LIMIT ?",
                (int(limit),),
            ).fetchall()
        return [dict(r) for r in rows], errors
    except Exception as exc:
        return [], [f"fills: {type(exc).__name__}"]


def _forward_return_fn(candles_by_ticker: dict[str, list[dict[str, Any]]], benchmark_candles: list[dict[str, Any]]):
    def _fn(ticker: str, start_date: str, days: int) -> dict[str, Any] | None:
        cs = candles_by_ticker.get(str(ticker or "").upper()) or []
        if not cs:
            return None
        d0 = str(start_date or "")[:10]
        try:
            end = (date.fromisoformat(d0) + timedelta(days=int(days))).isoformat()
        except (ValueError, TypeError):
            return None
        entry = close_on_or_after(cs, d0, max_gap_days=7)
        exit_px = close_on_or_after(cs, end, max_gap_days=7)
        if entry is None or exit_px is None or entry <= 0:
            return None
        stock = ((exit_px / entry) - 1.0) * 100.0
        b0 = close_on_or_after(benchmark_candles, d0, max_gap_days=7)
        b1 = close_on_or_after(benchmark_candles, end, max_gap_days=7)
        if b0 is None or b1 is None or b0 <= 0:
            return {"stock_ret_pct": round(stock, 4), "benchmark_ret_pct": None, "excess_ret_pct": None}
        br = ((b1 / b0) - 1.0) * 100.0
        return {
            "stock_ret_pct": round(stock, 4),
            "benchmark_ret_pct": round(br, 4),
            "excess_ret_pct": round(stock - br, 4),
        }

    return _fn


def store_outcomes_read_only(
    db: Path,
    *,
    as_of: str | None = None,
    errors: list[str] | None = None,
) -> list[dict[str, Any]]:
    if not db.is_file():
        return []
    try:
        if not _has_table(db, "thesis_outcomes"):
            return []
        ro_store = ThesisStore(db, ensure_schema=False)
        rows = ro_store.list_outcomes(limit=2000)
        if getattr(ro_store, "last_error", None) and errors is not None:
            errors.append(str(ro_store.last_error))
        if as_of:
            cutoff = str(as_of)[:10]
            rows = [r for r in rows if str(r.get("matured_at") or "")[:10] <= cutoff]
        return rows
    except Exception as exc:
        if errors is not None:
            errors.append(f"thesis_outcomes: {type(exc).__name__}")
        return []


def run_thesis_review(
    horizons: tuple[int, ...] | list[int] = DEFAULT_HORIZONS,
    *,
    as_of: str | None = None,
    journal_db: Path | str | None = None,
    calibration_path: Path | str | None = None,
    fetch_candles: Callable[[str], tuple[list[dict[str, Any]], str]] | None = None,
    pool: bool = True,
    theses: bool = True,
    save: bool = True,
    offline: bool = False,
    cache: Any = None,
    propose: bool = False,
) -> dict[str, Any]:
    db = Path(journal_db) if journal_db is not None else (config.DATA_DIR / "journal.db")
    cal_path = Path(calibration_path) if calibration_path is not None else DEFAULT_CALIBRATION_PATH
    as_of_s = str(as_of or date.today().isoformat())[:10]
    as_of_d = _validate_as_of(as_of_s)
    horizons_t = tuple(int(h) for h in (horizons or DEFAULT_HORIZONS) if int(h) in (30, 90, 180, 365))
    if not horizons_t:
        horizons_t = DEFAULT_HORIZONS
    errors: list[str] = []
    warnings: list[str] = []

    injected = fetch_candles is not None
    online_allowed = bool((not offline) and (not injected) and os.getenv("UPSTOX_ACCESS_TOKEN", "").strip())
    fetch = fetch_candles
    token_status = "injected" if injected else ("offline" if offline else ("configured" if online_allowed else "token_missing"))
    network_used = False
    if fetch is None:
        if online_allowed:
            network_used = True
            cache_obj = cache
            if cache_obj is None:
                try:
                    from tl_tools.core.cache import TTLCache

                    cache_obj = TTLCache()
                except Exception:
                    cache_obj = None
            instrument_map: dict[str, str] = {}
            try:
                from tl_tools.approved import upstox_data

                instrument_map = upstox_data.load_nse_instrument_map()
            except Exception:
                instrument_map = {}
            isin_map: dict[str, str] = {}
            try:
                from bench_tracker import _load_csv_isin_maps

                isin_map, _ = _load_csv_isin_maps()
            except Exception:
                isin_map = {}

            def fetch(ticker: str, _cache=cache_obj, _imap=instrument_map, _isin=isin_map):
                return _default_fetch_candles(ticker, cache=_cache, instrument_map=_imap, isin_map=_isin)
        else:
            _stub_status = token_status

            def fetch(ticker: str, _st=_stub_status):
                return [], _st

    candles_by_ticker: dict[str, list[dict[str, Any]]] = {}
    fetch_statuses: dict[str, str] = {}
    fetch_tried: set[str] = set()
    fetch_skipped: list[str] = []
    max_fetch = max(1, int(getattr(config, "CALIBRATION_MAX_FETCH_TICKERS", 100) or 100))

    def _ensure_candles(tickers: list[str]) -> None:
        for tk in tickers:
            tk_u = str(tk or "").strip().upper()
            if not tk_u or tk_u in fetch_tried:
                continue
            if network_used and len(fetch_tried) >= max_fetch:
                fetch_statuses[tk_u] = "skipped_fetch_budget"
                fetch_skipped.append(tk_u)
                continue
            fetch_tried.add(tk_u)
            try:
                res = fetch(tk_u)
                if isinstance(res, tuple) and len(res) == 2:
                    cs, st = res
                else:
                    cs, st = res, "ok"
                candles_by_ticker[tk_u] = list(cs or [])
                fetch_statuses[tk_u] = str(st or "ok")
            except Exception as exc:
                candles_by_ticker[tk_u] = []
                fetch_statuses[tk_u] = f"error:{type(exc).__name__}"

    # ---------- Fast loop: candidate outcomes ----------
    pool_counts: dict[str, Any] = {
        "observations": 0, "matured": 0, "written": 0, "inserted": 0, "updated": 0,
        "preserved": 0, "would_write": 0, "failed_by_status": {},
    }
    pool_card: dict[str, Any] = {"status": "NO_DATA", "errors": []}
    if pool:
        try:
            obs = (
                EvidenceStore(db, ensure_schema=False).iter_pool_observations(limit=5000, until=as_of_s)
                if _has_table(db, "candidate_evidence") else []
            )
            pool_counts["observations"] = len(obs)
            if obs:
                pool_h = int(getattr(config, "POOL_OUTCOME_HORIZON_DAYS", 30) or 30)
                needed: set[str] = set()
                for o in obs:
                    call_d = _parse_day(o.get("scan_date") or str(o.get("knowledge_time") or "")[:10])
                    if call_d is not None and call_d + timedelta(days=pool_h) <= as_of_d:
                        tk = str(o.get("ticker") or "").strip().upper()
                        if tk:
                            needed.add(tk)
                _ensure_candles(sorted(needed))
                if needed:
                    _ensure_candles(["NIFTY500"])
                bench = candles_by_ticker.get("NIFTY500") or []
                rows = pc.compute_candidate_outcomes(
                    obs,
                    candles_by_ticker=candles_by_ticker,
                    benchmark_candles=bench,
                    horizon_days=pool_h,
                    as_of=as_of_s,
                )
                ok_rows = [r for r in rows if r.get("status") == "OK"]
                failed_statuses: dict[str, int] = {}
                for r in rows:
                    st = str(r.get("status") or "UNKNOWN")
                    if st not in ("OK", "NOT_MATURED"):
                        failed_statuses[st] = failed_statuses.get(st, 0) + 1
                pool_counts["matured"] = len(ok_rows)
                pool_counts["failed_by_status"] = failed_statuses
                if ok_rows and save:
                    up = pc.PoolOutcomeStore(db).upsert_outcomes(ok_rows)
                    pool_counts["inserted"] = int(up.get("inserted") or 0)
                    pool_counts["updated"] = int(up.get("updated") or 0)
                    pool_counts["preserved"] = int(up.get("preserved") or 0)
                    pool_counts["written"] = pool_counts["inserted"] + pool_counts["updated"]
                    if up.get("errors"):
                        errors.extend(f"pool_upsert: {e}" for e in up["errors"][:5])
                elif ok_rows:
                    pool_counts["would_write"] = len(ok_rows)
        except Exception as exc:
            errors.append(f"pool_loop: {type(exc).__name__}: {exc}")
    try:
        pool_card = pc.compute_pool_calibration_scorecard(db_path=db, ensure_schema=False)
        if pool_card.get("errors"):
            errors.extend(f"pool_scorecard: {e}" for e in pool_card["errors"])
    except Exception as exc:
        errors.append(f"pool_scorecard: {type(exc).__name__}")
        pool_card = {"status": "NO_DATA", "errors": [f"pool_scorecard: {type(exc).__name__}"]}

    # ---------- Slow loop: thesis outcomes ----------
    thesis_counts: dict[str, Any] = {
        "theses": 0, "matured": 0, "written": 0, "inserted": 0, "updated": 0,
        "preserved": 0, "would_write": 0, "failed_by_status": {}, "existing_outcomes": 0,
    }
    existing_outcomes = store_outcomes_read_only(db, as_of=as_of_s, errors=errors)
    thesis_counts["existing_outcomes"] = len(existing_outcomes)
    merged_map: dict[tuple[str, int], dict[str, Any]] = {}
    for r in existing_outcomes:
        tid = str(r.get("thesis_id") or "")
        try:
            h = int(r.get("horizon_days"))
        except (TypeError, ValueError):
            continue
        if tid:
            merged_map[(tid, h)] = r

    computed_ok_rows: list[dict[str, Any]] = []
    if theses:
        try:
            theses_rows: list[dict[str, Any]] = []
            if _has_table(db, "theses"):
                ro_store = ThesisStore(db, ensure_schema=False)
                theses_rows = ro_store.list_theses(limit=500)
                if _has_table(db, "thesis_status_history"):
                    for th in theses_rows:
                        tid = str(th.get("thesis_id") or "")
                        if not tid:
                            continue
                        try:
                            th["status_history"] = ro_store.list_status_history(tid)
                        except Exception:
                            th["status_history"] = []
            thesis_counts["theses"] = len(theses_rows)
            if theses_rows:
                min_h = min(horizons_t)
                needed: set[str] = set()
                for th in theses_rows:
                    anchor_d = _parse_day(
                        th.get("run_date") or th.get("created_at") or th.get("valid_time") or th.get("knowledge_time")
                    )
                    if anchor_d is None or anchor_d <= as_of_d:
                        if anchor_d is not None and anchor_d + timedelta(days=min_h) <= as_of_d:
                            tk = str(th.get("ticker") or "").strip().upper()
                            if tk:
                                needed.add(tk)
                _ensure_candles(sorted(needed))
                if needed:
                    _ensure_candles(["NIFTY500"])
                bench = candles_by_ticker.get("NIFTY500") or []
                out_rows = tc.compute_thesis_outcomes(
                    theses_rows,
                    candles_by_ticker=candles_by_ticker,
                    benchmark_candles=bench,
                    as_of=as_of_s,
                    horizons=horizons_t,
                )
                matured_any = [r for r in out_rows if r.get("matured")]
                computed_ok_rows = [r for r in matured_any if r.get("status") == "OK"]
                failed_statuses: dict[str, int] = {}
                for r in matured_any:
                    st = str(r.get("status") or "UNKNOWN")
                    if st != "OK":
                        failed_statuses[st] = failed_statuses.get(st, 0) + 1
                thesis_counts["matured"] = len(computed_ok_rows)
                thesis_counts["failed_by_status"] = failed_statuses
                if computed_ok_rows and save:
                    up = ThesisStore(db).upsert_outcomes(computed_ok_rows)
                    thesis_counts["inserted"] = int(up.get("inserted") or 0)
                    thesis_counts["updated"] = int(up.get("updated") or 0)
                    thesis_counts["preserved"] = int(up.get("preserved") or 0)
                    thesis_counts["written"] = thesis_counts["inserted"] + thesis_counts["updated"]
                    if up.get("errors"):
                        errors.extend(f"thesis_upsert: {e}" for e in up["errors"][:5])
                elif computed_ok_rows:
                    thesis_counts["would_write"] = len(computed_ok_rows)
        except Exception as exc:
            errors.append(f"thesis_loop: {type(exc).__name__}: {exc}")
    for r in computed_ok_rows:
        tid = str(r.get("thesis_id") or "")
        try:
            h = int(r.get("horizon_days"))
        except (TypeError, ValueError):
            continue
        if tid:
            merged_map[(tid, h)] = r
    outcomes_matured = list(merged_map.values())

    if fetch_skipped:
        warnings.append(f"FETCH_BUDGET_EXCEEDED: skipped {len(fetch_skipped)} tickers (max {max_fetch}).")
    failed_fetch = {k: v for k, v in fetch_statuses.items() if str(v).lower() not in ("ok", "cache_hit")}
    if failed_fetch:
        warnings.append(f"FETCH_ISSUES: {len(failed_fetch)}/{len(fetch_statuses)} ticker fetches did not return ok.")
    if token_status == "configured":
        st_set = {str(v).lower() for v in fetch_statuses.values()}
        if "auth_expired" in st_set:
            token_status = "auth_expired"
        elif st_set and st_set <= {"no_token"}:
            token_status = "token_missing"

    # ---------- Calibration metrics (pure deterministic; corrupt rows never 500) ----------
    primary_h = int(getattr(config, "THESIS_CALIBRATION_PRIMARY_HORIZON", 30) or 30)
    ev_map, ev_errs = _journal_ev_map(db)
    errors.extend(ev_errs)
    rule_events, rule_errs = _rule_events(db)
    errors.extend(rule_errs)
    fill_rows, fill_errs = _fills(db)
    errors.extend(fill_errs)

    def _safe(label: str, fn: Callable[[], Any], default: dict[str, Any]) -> dict[str, Any]:
        try:
            res = fn()
            return res if isinstance(res, dict) else default
        except Exception as exc:
            errors.append(f"{label}: {type(exc).__name__}")
            return default

    scen = _safe(
        "scenario_calibration",
        lambda: tc.compute_scenario_calibration(outcomes_matured, horizon_days=primary_h),
        {"status": "INSUFFICIENT", "errors": ["scenario_calibration_failed"]},
    )
    ev_ic = _safe(
        "ev_ic",
        lambda: tc.compute_ev_ic(outcomes_matured, ev_map, horizon_days=primary_h),
        {"status": "INSUFFICIENT", "ev_rank_ic": None, "n": 0, "quantiles": [], "errors": ["ev_ic_failed"]},
    )
    net = _safe(
        "net_expectancy",
        lambda: tc.compute_net_expectancy_after_costs(outcomes_matured, horizon_days=primary_h),
        {"status": "INSUFFICIENT", "net_expectancy_after_costs_pct": None, "gross_expectancy_pct": None,
         "cost_basis_note": "costs unavailable", "errors": ["net_expectancy_failed"]},
    )
    bench = candles_by_ticker.get("NIFTY500") or []
    fwd_fn = _forward_return_fn(candles_by_ticker, bench) if candles_by_ticker else None
    rule_attr = _safe(
        "rule_attribution",
        lambda: tc.compute_rule_attribution(rule_events, fill_rows, outcomes_matured, fwd_fn),
        {"status": "INSUFFICIENT_DATA", "by_rule": [], "errors": ["rule_attribution_failed"]},
    )
    try:
        events = EventStore(db, ensure_schema=False).list_events(limit=5000) if _has_table(db, "events") else []
        ev_errs: list[str] = []
    except Exception as exc:
        events = []
        ev_errs = [f"events: {type(exc).__name__}"]
    errors.extend(ev_errs)
    ev_rel = _safe(
        "event_reliability",
        lambda: tc.compute_event_reliability(events, fwd_fn),
        {"status": "INSUFFICIENT_DATA", "groups": [], "errors": ["event_reliability_failed"]},
    )
    # Scenario/EV/net calibration statuses stay in their own metric objects; payload is built below.
    by_horizon: dict[str, Any] = {}
    for h in horizons_t:
        sub = [r for r in outcomes_matured if str(r.get("horizon_days")) == str(h)]
        by_horizon[str(h)] = {"n_outcomes": len(sub)}
    primary_rows = [
        r for r in outcomes_matured
        if r.get("horizon_days") is None or str(r.get("horizon_days")) == str(primary_h)
    ]
    n30 = len({
        str(r.get("thesis_id") or i)
        for i, r in enumerate(primary_rows)
        if tc._is_matured_outcome(r)
    })
    min_m = int(getattr(config, "THESIS_CALIBRATION_MIN_MATURED", 30) or 30)
    full_t = int(getattr(config, "THESIS_CALIBRATION_FULL_TARGET", 100) or 100)
    scorecard = {
        "status": "OK" if n30 >= min_m else "INSUFFICIENT_MATURED_DATA",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "as_of": as_of_s,
        "horizons": list(horizons_t),
        "primary_horizon": primary_h,
        "maturity": {
            "matured_theses_30d": n30,
            "min_matured": min_m,
            "full_target": full_t,
            "progress_min_pct": round(min(100.0, 100.0 * n30 / max(1, min_m)), 1),
            "progress_full_pct": round(min(100.0, 100.0 * n30 / max(1, full_t)), 1),
        },
        "by_horizon": by_horizon,
        "scenario_calibration": scen,
        "ev_ic": ev_ic,
        "net_expectancy": net,
        "rule_attribution": rule_attr,
        "event_reliability": ev_rel,
        "pool_calibration": pool_card,
        "errors": errors,
        "warnings": warnings,
    }
    payload = tc.build_calibration_payload(
        scorecard=scorecard,
        matured_rows=outcomes_matured,
        generated_at=scorecard["generated_at"],
        horizon_days=primary_h,
    )
    scorecard["calibration"] = payload
    scorecard["paper_gate"] = payload.get("paper_gate") or tc.compute_thesis_paper_gate(payload, scorecard)

    report_path = ""
    calibration_saved = False
    if save:
        try:
            tc.save_calibration(payload, path=cal_path)
            calibration_saved = True
        except Exception as exc:
            errors.append(f"save_calibration: {type(exc).__name__}: {exc}")
        try:
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            rp = Path(config.EXPORTS_DIR) / f"{DEFAULT_REPORT_PREFIX}{ts}.md"
            rp.parent.mkdir(parents=True, exist_ok=True)
            rp.write_text(_render_report(scorecard, pool_counts, thesis_counts, as_of_s), encoding="utf-8")
            report_path = str(rp)
        except Exception as exc:
            errors.append(f"report: {type(exc).__name__}: {exc}")

    proposals_count = 0
    if propose:
        try:
            import platform_scout

            proposals = platform_scout.build_calibration_proposals_from_state(pool_card=pool_card, calibration=payload)
            if proposals:
                res_p = platform_scout.write_calibration_proposals(proposals)
                proposals_count = len(proposals)
                if res_p.get("errors"):
                    errors.extend(str(e) for e in res_p["errors"])
        except Exception as exc:
            errors.append(f"proposals: {type(exc).__name__}: {exc}")

    # Keep payload/scorecard errors updated if report or proposals failed after payload construction.
    payload["errors"] = list(errors)
    return {
        "status": "ok" if not errors else "partial",
        "token_status": token_status,
        "network_used": network_used,
        "horizons": list(horizons_t),
        "as_of": as_of_s,
        "pool": pool_counts,
        "theses": thesis_counts,
        "pool_calibration_status": pool_card.get("status"),
        "calibration_status": payload.get("status"),
        "paper_gate": payload.get("paper_gate"),
        "calibration_path": str(cal_path),
        "calibration_saved": calibration_saved,
        "saved": bool(save),
        "report_path": report_path,
        "proposals_count": proposals_count,
        "fetch_statuses": dict(fetch_statuses),
        "fetch_skipped_count": len(fetch_skipped),
        "warnings": warnings,
        "errors": errors,
    }


def _render_report(scorecard: dict[str, Any], pool_counts: dict[str, Any], thesis_counts: dict[str, Any], as_of: str) -> str:
    cal = scorecard.get("calibration") or {}
    gate = scorecard.get("paper_gate") or {}
    scen = scorecard.get("scenario_calibration") or {}
    pool = scorecard.get("pool_calibration") or {}
    ev_ic = scorecard.get("ev_ic") or {}
    net = scorecard.get("net_expectancy") or {}
    rule = scorecard.get("rule_attribution") or {}
    evrel = scorecard.get("event_reliability") or {}
    lines = [
        f"# Thesis & Pool Calibration Review ({as_of})",
        "",
        "> Offline deterministic calibration. NIFTY 500 benchmark is a cached price-index proxy (not official TRI). Proposals are review-only and never auto-applied.",
        "",
        "## Pool Loop",
        f"- Observations: {pool_counts.get('observations', 0)} | Matured OK: {pool_counts.get('matured', 0)} | Written: {pool_counts.get('written', 0)} | Preserved: {pool_counts.get('preserved', 0)}",
        f"- Failed statuses: {pool_counts.get('failed_by_status') or '{}'}",
        f"- Pool calibration status: `{pool.get('status')}` | scored={pool.get('n_scored', 0)} | scans={pool.get('n_scans', 0)} | tickers={pool.get('n_tickers', 0)}",
        "",
        "### Pool Axis IC",
        "| Axis | n | Spearman IC | Mean Cross-Section IC | Top-Bottom Spread % | Status |",
        "| --- | ---: | ---: | ---: | ---: | --- |",
    ]
    for ax in (pool.get("by_axis") or []):
        lines.append(
            f"| {ax.get('axis')} | {ax.get('n')} | {ax.get('spearman_ic')} | "
            f"{ax.get('mean_cross_section_ic')} | {ax.get('top_minus_bottom_quartile_spread_pct')} | {ax.get('status')} |"
        )
    lines.extend([
        "",
        "### Pool Lens Expectancy",
        "| Lens | n | Hit % | Mean Excess % | Hit Lift pp | Status |",
        "| --- | ---: | ---: | ---: | ---: | --- |",
    ])
    for ln in (pool.get("by_lens") or [])[:15]:
        lines.append(
            f"| {ln.get('lens')} | {ln.get('n')} | {ln.get('hit_rate_pct')} | "
            f"{ln.get('mean_excess_pct')} | {ln.get('hit_lift_pp')} | {ln.get('status')} |"
        )
    lines.extend([
        "",
        "## Thesis Loop",
        f"- Theses: {thesis_counts.get('theses', 0)} | Matured OK rows: {thesis_counts.get('matured', 0)} | Written: {thesis_counts.get('written', 0)} | Preserved: {thesis_counts.get('preserved', 0)} | Existing outcomes: {thesis_counts.get('existing_outcomes', 0)}",
        f"- Failed statuses: {thesis_counts.get('failed_by_status') or '{}'}",
        f"- Calibration: `{cal.get('status')}` | Paper gate: `{gate.get('status')}` | Matured 30d theses: {gate.get('matured', 0)}/{gate.get('full_target', 100)}",
        "",
        "### Multi-Horizon Maturity",
        "| Horizon (d) | Outcomes |",
        "| ---: | ---: |",
    ])
    for h, row in sorted((scorecard.get("by_horizon") or {}).items(), key=lambda kv: int(kv[0]) if str(kv[0]).isdigit() else 0):
        lines.append(f"| {h} | {(row or {}).get('n_outcomes', 0)} |")
    lines.extend([
        "",
        "### Scenario Calibration (Probability Quality)",
        f"- Status: `{scen.get('status')}` | theses with probs: {scen.get('n_theses_with_probs', 0)} | pairs: {scen.get('n_pairs', 0)} | censored none: {scen.get('n_censored_none', 0)} | unanchored: {scen.get('n_unanchored', 0)}",
        f"- Brier: {scen.get('brier')} vs baseline {scen.get('brier_baseline')} (skill {scen.get('brier_skill_score')}) | Log loss: {scen.get('log_loss')} vs {scen.get('log_loss_baseline')} | ECE: {scen.get('ece')} | MCE: {scen.get('mce')}",
        "",
        "### EV Rank IC & Net Expectancy",
        f"- EV rank IC: {ev_ic.get('ev_rank_ic')} (status `{ev_ic.get('status')}`, n={ev_ic.get('n', 0)}, horizon={ev_ic.get('horizon_days')}) | per-unit-risk IC: {ev_ic.get('ev_per_unit_risk_ic')} | conviction IC: {ev_ic.get('conviction_rank_ic')}",
        f"- EV top-minus-bottom: {ev_ic.get('top_minus_bottom_pct')}% | monotonic: {ev_ic.get('monotonic')}",
        f"- Net expectancy after costs: {net.get('net_expectancy_after_costs_pct')}% (status `{net.get('status')}`, n={net.get('n', 0)}) | gross: {net.get('gross_expectancy_pct')}% | {net.get('cost_basis_note') or net.get('cost_basis')}",
        "",
        "### Rule Attribution",
        f"- Status: `{rule.get('status')}` | totals: {rule.get('totals') or {}}",
        "| Rule | Triggers | Executions | Exec % | Scored n | Forward Excess Mean % | Status |",
        "| --- | ---: | ---: | ---: | ---: | ---: | --- |",
    ])
    for rr in (rule.get("by_rule") or [])[:15]:
        lines.append(
            f"| {rr.get('rule_key')} | {rr.get('triggers')} | {rr.get('executions')} | "
            f"{rr.get('execution_rate_pct')} | {rr.get('scored_n')} | {rr.get('forward_excess_mean_pct')} | {rr.get('status')} |"
        )
    lines.extend([
        "",
        "### Event Reliability",
        f"- Status: `{evrel.get('status')}` | {evrel.get('direction_definition') or ''}",
        "| Source | Type | Polarity | n | Forward n | Direction Consistency % | Status |",
        "| --- | --- | --- | ---: | ---: | ---: | --- |",
    ])
    for g in (evrel.get("groups") or [])[:15]:
        lines.append(
            f"| {g.get('source')} | {g.get('event_type')} | {g.get('polarity')} | {g.get('n')} | "
            f"{g.get('forward_n')} | {g.get('direction_consistency_pct')} | {g.get('status')} |"
        )
    lines.extend([
        "",
        "### Gate",
        f"- Blocking reasons: {', '.join(gate.get('blocking_reasons') or []) or 'none'}",
        f"- Warnings: {', '.join(cal.get('warnings') or []) or 'none'}",
        f"- Errors: {', '.join(scorecard.get('errors') or []) or 'none'}",
        "",
    ])
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Thesis & pool calibration review (0 LLM tokens)")
    parser.add_argument("--horizons", nargs="*", type=int, default=list(DEFAULT_HORIZONS))
    parser.add_argument("--as-of", default=date.today().isoformat())
    parser.add_argument("--offline", action="store_true", help="Force offline/local-only mode (default unless --online).")
    parser.add_argument("--online", action="store_true", help="Opt in to bounded read-only Upstox candle fetch when token is configured.")
    parser.add_argument("--pool-only", action="store_true")
    parser.add_argument("--theses-only", action="store_true")
    parser.add_argument("--no-save", action="store_true", help="Compute only; do not write outcome tables, calibration.json, or report.")
    parser.add_argument("--propose", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    offline = not args.online
    if args.online:
        try:
            from tl_tools.core.net import prefer_ipv4_if_enabled

            prefer_ipv4_if_enabled()
        except Exception:
            pass
    try:
        res = run_thesis_review(
            tuple(args.horizons), as_of=args.as_of, offline=offline,
            pool=not args.theses_only, theses=not args.pool_only,
            save=not args.no_save, propose=args.propose,
        )
    except ValueError as exc:
        print(f"[thesis_review] error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(res, indent=2, default=str))
    else:
        print(
            f"[thesis_review] status={res.get('status')} offline={offline} "
            f"pool={res.get('pool')} theses={res.get('theses')} "
            f"calibration={res.get('calibration_status')} gate={(res.get('paper_gate') or {}).get('status')}"
        )
        for w in res.get("warnings") or []:
            print(f"  warning: {w}")
        for e in res.get("errors") or []:
            print(f"  error: {e}")
    return 0 if res.get("status") in ("ok", "partial") else 1


if __name__ == "__main__":
    sys.exit(main())
