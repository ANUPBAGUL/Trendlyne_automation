"""Zero-token Feature, Screener, Regime & Shadow Attribution Scorecard (Phase 4).

Strictly honest: reports `INSUFFICIENT_MATURED_DATA` and `None` win-rates/excess
returns until >= `min_required` real matured 30/90/180d reviews exist. Never fakes edge.
"""

from __future__ import annotations

import json
import math
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import config
from tl_tools.core.db import open_db

DEFAULT_JOURNAL_DB = config.DATA_DIR / "journal.db"
DEFAULT_REVIEWS_PATH = config.DATA_DIR / "journal_reviews.json"
DEFAULT_SHADOW_LOG = config.DATA_DIR / "shadow_runs.jsonl"


def _load_reviews_checked(reviews_path: Path) -> tuple[list[dict[str, Any]], list[str]]:
    if not reviews_path.is_file():
        return [], []
    errors: list[str] = []
    try:
        raw = json.loads(reviews_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return [], [f"{reviews_path.name}: invalid JSON ({type(exc).__name__})"]
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, dict):
        if "reviews" in raw:
            items = raw.get("reviews")
        elif "items" in raw:
            items = raw.get("items")
        else:
            items = []
        if not isinstance(items, list):
            return [], [f"{reviews_path.name}: expected list of reviews"]
    else:
        return [], [f"{reviews_path.name}: expected JSON list or object"]
    out = [r for r in items if isinstance(r, dict)]
    dropped = len(items) - len(out)
    if dropped:
        errors.append(f"{reviews_path.name}: skipped {dropped} non-object review row(s)")
    return out, errors


def _load_reviews(reviews_path: Path) -> list[dict[str, Any]]:
    return _load_reviews_checked(reviews_path)[0]


def _load_shadow_runs_checked(shadow_log: Path) -> tuple[list[dict[str, Any]], list[str]]:
    if not shadow_log.is_file():
        return [], []
    try:
        text = shadow_log.read_text(encoding="utf-8")
    except Exception as exc:
        return [], [f"{shadow_log.name}: read failed ({type(exc).__name__})"]
    out: list[dict[str, Any]] = []
    errors: list[str] = []
    skipped = 0
    for idx, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except Exception:
            skipped += 1
            continue
        if isinstance(obj, dict):
            out.append(obj)
        else:
            skipped += 1
    if skipped:
        errors.append(f"{shadow_log.name}: skipped {skipped} invalid/non-object line(s)")
    return out, errors


def _load_shadow_runs(shadow_log: Path) -> list[dict[str, Any]]:
    return _load_shadow_runs_checked(shadow_log)[0]


def compute_attribution_scorecard(
    *,
    journal_db: Path | str | None = None,
    reviews_path: Path | str | None = None,
    shadow_log: Path | str | None = None,
    min_required_for_edge: int = 30,
) -> dict[str, Any]:
    """Compute honest multi-dimensional attribution over journal, reviews, and shadow logs."""
    jdb = Path(journal_db) if journal_db is not None else DEFAULT_JOURNAL_DB
    rpath = Path(reviews_path) if reviews_path is not None else DEFAULT_REVIEWS_PATH
    slog = Path(shadow_log) if shadow_log is not None else DEFAULT_SHADOW_LOG

    errors: list[str] = []
    reviews, review_errors = _load_reviews_checked(rpath)
    errors.extend(review_errors)
    def _excess_val(row: dict[str, Any]) -> Any:
        out = row.get("excess_return_pct")
        return out if out is not None else row.get("excess_ret_pct")

    matured = [
        r
        for r in reviews
        if isinstance(_excess_val(r), (int, float))
        and not isinstance(_excess_val(r), bool)
        and math.isfinite(float(_excess_val(r)))
    ]
    for _r in matured:
        _r["excess_return_pct"] = float(_excess_val(_r))
    shadow_runs, shadow_errors = _load_shadow_runs_checked(slog)
    errors.extend(shadow_errors)

    by_action_counts: Counter[str] = Counter()
    by_regime_counts: Counter[str] = Counter()
    ablation = {"total_scans": 0, "agreed_count": 0, "diverged_count": 0, "unknown_count": 0, "recent_divergences": []}
    total_journal_entries = 0

    if jdb.is_file():
        try:
            with open_db(jdb) as conn:
                tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                if "journal_entries" in tables:
                    rows = conn.execute("SELECT action, regime FROM journal_entries").fetchall()
                    total_journal_entries = len(rows)
                    for r in rows:
                        by_action_counts[str(r["action"] or "UNKNOWN")] += 1
                        by_regime_counts[str(r["regime"] or "UNKNOWN")] += 1
                if "scan_quality" in tables:
                    sq_cols = {r[1] for r in conn.execute("PRAGMA table_info(scan_quality)").fetchall()}
                    if {"playbook_preferred_screener", "commander_selected_screener"}.issubset(sq_cols):
                        sq_rows = conn.execute(
                            "SELECT thread_id, run_date, sub_regime, regime, playbook_preferred_screener, commander_selected_screener "
                            "FROM scan_quality ORDER BY id DESC LIMIT 100"
                        ).fetchall()
                        ablation["total_scans"] = len(sq_rows)
                        for r in sq_rows:
                            pb = str(r["playbook_preferred_screener"] or "").strip()
                            cmd = str(r["commander_selected_screener"] or "").strip()
                            if not pb or not cmd:
                                ablation["unknown_count"] += 1
                            elif pb == cmd:
                                ablation["agreed_count"] += 1
                            else:
                                ablation["diverged_count"] += 1
                                if len(ablation["recent_divergences"]) < 8:
                                    ablation["recent_divergences"].append({
                                        "thread_id": r["thread_id"],
                                        "run_date": r["run_date"],
                                        "sub_regime": r["sub_regime"] or r["regime"],
                                        "playbook": pb,
                                        "commander": cmd,
                                    })
        except Exception as exc:
            errors.append(f"{jdb.name}: {type(exc).__name__}: {exc}")

    # Honest excess-return aggregation by bucket ONLY when real matured reviews exist
    def _bucket_stats(key_fn) -> list[dict[str, Any]]:
        buckets: dict[str, list[float]] = defaultdict(list)
        for rv in matured:
            k = str(key_fn(rv) or "UNKNOWN")
            buckets[k].append(float(rv["excess_return_pct"]))
        out = []
        for k, vals in sorted(buckets.items(), key=lambda kv: (-len(kv[1]), kv[0])):
            wins = sum(1 for v in vals if v > 0)
            out.append({
                "key": k,
                "count": len(vals),
                "win_rate_pct": round(100.0 * wins / len(vals), 1),
                "mean_excess_pct": round(sum(vals) / len(vals), 2),
            })
        return out

    shadow_evals = sum(int(sr.get("evaluated_count") or 0) for sr in shadow_runs)
    shadow_traps = sum(int(sr.get("traps_flagged") or 0) for sr in shadow_runs)
    shadow_archs = sum(int(sr.get("archetypes_found") or 0) for sr in shadow_runs)
    latest_shadow_at = shadow_runs[-1].get("run_at") if shadow_runs else None

    matured_n = len(matured)
    return {
        "errors": errors,
        "maturity": {
            "status": "READY" if matured_n >= min_required_for_edge else "INSUFFICIENT_MATURED_DATA",
            "matured_reviews_count": matured_n,
            "total_journal_entries": total_journal_entries,
            "min_required_for_edge": min_required_for_edge,
            "progress_pct": round(min(100.0, 100.0 * matured_n / max(1, min_required_for_edge)), 1),
        },
        "ablation": ablation,
        "shadow_summary": {
            "total_shadow_runs": len(shadow_runs),
            "tickers_evaluated": shadow_evals,
            "traps_flagged": shadow_traps,
            "archetypes_found": shadow_archs,
            "latest_run_at": latest_shadow_at,
        },
        "journal_counts": {
            "by_action": dict(by_action_counts.most_common()),
            "by_regime": dict(by_regime_counts.most_common()),
        },
        "edge_by_screener": _bucket_stats(lambda r: r.get("screener")) if matured else [],
        "edge_by_regime": _bucket_stats(lambda r: r.get("regime")) if matured else [],
        "edge_by_archetype": _bucket_stats(lambda r: r.get("archetype")) if matured else [],
    }
