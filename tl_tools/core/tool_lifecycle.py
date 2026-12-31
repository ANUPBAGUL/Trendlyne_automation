"""Deterministic Tool Lifecycle Manager (0 LLM tokens, strictly read-only).

Turns the add-only tool factory into a disciplined add-and-retire lifecycle:
- Tracks schema health (`BROKEN_SCHEMA`), runtime errors (`ERROR_PRONE`), circular self-voting
  (`circular_skipped_count`), and forward-outcome proof (`PROBATION` / `ACTIVE_PROVEN` /
  `RETIRE_CANDIDATE`).
- Audits `tl_tools/staging/` (names only; NEVER imports/executes staged code) for duplicates
  of already-promoted tools and flags stale `curiosity_backlog.json` entries.
- Mines `data/journal.db` (latest `candidate_evidence` + `journal_entries` forensics/valuation)
  for real recurring data blind spots so new tool proposals are gap-driven rather than quota-driven.
- Never deletes, promotes, or retires anything automatically; all recommendations are review-only.
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from pathlib import Path
from typing import Any

import config
from tl_tools import loader
from tl_tools.core.cache import TTLCache
from tl_tools.core.db import open_db_ro

logger = logging.getLogger(__name__)

DEFAULT_STAGING_DIR = config.BASE_DIR / "tl_tools" / "staging"
DEFAULT_APPROVED_DIR = config.BASE_DIR / "tl_tools" / "approved"
DEFAULT_BACKLOG_PATH = config.DATA_DIR / "curiosity_backlog.json"
DEFAULT_JOURNAL_DB = config.DATA_DIR / "journal.db"

_SPEC_MARKERS = {
    "hypothesis": ("hypothesis:", "## hypothesis"),
    "blind_spot": ("target blind spot:", "blind spot:", "gap:"),
    "kill_criterion": ("kill criterion:", "retire if:", "retirement rule:"),
}

_AXIS_FIX_HINTS: dict[str, tuple[str, str]] = {
    "money_flow": ("TIER_B_DATA_CONNECTOR", "Broaden zero-page delivery/insider/MF flow coverage across the discovery pool."),
    "narrative": ("TIER_B_DATA_CONNECTOR", "Wire cached broker_actions/discover_alerts/announcements into discovery-stage evidence."),
    "growth": ("SCREENER_COLUMN_FIX", "Export quarterly/annual revenue & PAT growth columns in Trendlyne saved screeners."),
    "momentum": ("CONFIG_ADJUSTMENT", "Raise Stage-1 Upstox pre-screen cap to cover the full candidate pool (0 Trendlyne pages)."),
    "risk": ("SCREENER_COLUMN_FIX", "Export D/E, Pledge, Sloan Ratio, Altman Z, and Piotroski columns in Trendlyne saved screeners."),
}


def inspect_spec_metadata(spec_path: Path) -> dict[str, Any]:
    """Read SPEC.md for pre-registered hypothesis, target blind spot, and kill criterion."""
    out = {
        "has_spec": spec_path.is_file(),
        "has_hypothesis": False,
        "has_blind_spot": False,
        "has_kill_criterion": False,
        "kill_criterion": "",
    }
    if not spec_path.is_file():
        return out
    try:
        lines = spec_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError as exc:
        logger.debug("Failed to read %s: %s", spec_path, exc)
        return out
    for raw in lines:
        stripped = raw.strip()
        low = stripped.lower()
        for field, markers in _SPEC_MARKERS.items():
            if any(low.startswith(m) for m in markers):
                out[f"has_{field}"] = True
                if field == "kill_criterion" and ":" in stripped:
                    out["kill_criterion"] = stripped.split(":", 1)[1].strip()[:180]
    return out


def _list_staging_names(staging_dir: Path) -> list[str]:
    """Return directory names in `tl_tools/staging/` (NEVER reads/imports staged code)."""
    if not staging_dir.is_dir():
        return []
    return sorted(
        child.name
        for child in staging_dir.iterdir()
        if child.is_dir() and not child.name.startswith("__") and (child / "tool.py").is_file()
    )


def _classify_tool_status(
    *,
    discovery_status: str,
    scope: str = "overlay",
    runs: int,
    missing_cols: int,
    consecutive_missing_cols: int = 0,
    errors: int,
    circular_skipped: int,
    not_applicable: int = 0,
    scored_n: int,
    mean_excess_pct: float | None,
    ic: float | None,
    min_runs_for_health: int,
    min_matured_for_retirement: int,
) -> tuple[str, str, list[str]]:
    """Return `(lifecycle_status, recommendation, reasons)` deterministically."""
    reasons: list[str] = []
    if discovery_status != "ok":
        return "BLOCKED", "FIX_OR_REMOVE", [f"discovery_status={discovery_status}"]

    is_coupled = str(scope or "overlay").lower() == "screener_coupled"
    if not is_coupled and consecutive_missing_cols >= min_runs_for_health:
        reasons.append(f"consecutive_missing_columns={consecutive_missing_cols}")
        return "BROKEN_SCHEMA", "FIX_SCHEMA", reasons

    total_attempts = runs + missing_cols + errors
    if total_attempts >= min_runs_for_health:
        missing_rate = missing_cols / total_attempts
        error_rate = errors / total_attempts
        if not is_coupled and missing_rate >= 0.50:
            reasons.append(f"missing_columns {missing_cols}/{total_attempts} ({missing_rate:.0%})")
            return "BROKEN_SCHEMA", "FIX_SCHEMA", reasons
        if error_rate >= 0.30:
            reasons.append(f"errors {errors}/{total_attempts} ({error_rate:.0%})")
            return "ERROR_PRONE", "FIX_OR_REMOVE", reasons

    if scored_n >= min_matured_for_retirement:
        neg_excess = mean_excess_pct is not None and mean_excess_pct <= 0.0
        neg_ic = ic is not None and ic <= 0.0
        if neg_excess or neg_ic:
            if neg_excess:
                reasons.append(f"mean_excess_pct={mean_excess_pct:+.2f}% (n={scored_n})")
            if neg_ic:
                reasons.append(f"ic={ic:+.3f} (n={scored_n})")
            return "RETIRE_CANDIDATE", "RETIRE", reasons
        if mean_excess_pct is not None and mean_excess_pct > 0.0:
            reasons.append(f"mean_excess_pct={mean_excess_pct:+.2f}% (n={scored_n})")
            if ic is not None:
                reasons.append(f"ic={ic:+.3f}")
            return "ACTIVE_PROVEN", "KEEP", reasons

    if total_attempts == 0 and circular_skipped == 0 and not_applicable == 0:
        return "IDLE", "CHECK_OR_RETIRE", ["0 recorded executions"]

    reasons.append(f"scored_n={scored_n}/{min_matured_for_retirement} matured")
    if circular_skipped > 0:
        reasons.append(f"circular_skipped={circular_skipped}")
    if not_applicable > 0:
        reasons.append(f"not_applicable={not_applicable}")
    return "PROBATION", "KEEP_PROBATION", reasons


def evaluate_data_gaps(
    journal_db: Path | None = None,
    *,
    limit: int = 8,
) -> dict[str, Any]:
    """Audit latest evidence lake & finalist forensics for recurring data blind spots."""
    db_path = Path(journal_db) if journal_db is not None else DEFAULT_JOURNAL_DB
    out: dict[str, Any] = {
        "scan_id": "",
        "universe_size": 0,
        "avg_coverage_pct": None,
        "verify_gap_count": 0,
        "finalists_checked": 0,
        "blind_axes": [],
        "missing_forensic_fields": [],
        "gap_proposals": [],
        "errors": [],
    }
    if not db_path.is_file():
        return out

    try:
        with open_db_ro(db_path, timeout=5.0) as conn:
            tables = {
                str(r[0])
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            if "evidence_runs" in tables and "candidate_evidence" in tables:
                run = conn.execute(
                    "SELECT scan_id FROM evidence_runs ORDER BY updated_at DESC LIMIT 1"
                ).fetchone()
                if run:
                    scan_id = str(run[0])
                    out["scan_id"] = scan_id
                    ev_rows = conn.execute(
                        "SELECT axes_json, coverage_pct FROM candidate_evidence WHERE scan_id = ?",
                        (scan_id,),
                    ).fetchall()
                    n_ev = len(ev_rows)
                    out["universe_size"] = n_ev
                    cov_vals = [float(r[1]) for r in ev_rows if r[1] is not None]
                    if cov_vals:
                        out["avg_coverage_pct"] = round(sum(cov_vals) / len(cov_vals), 1)
                    ax_present: Counter[str] = Counter()
                    ax_cov_sum: Counter[str] = Counter()
                    for r in ev_rows:
                        try:
                            axes = json.loads(r[0] or "{}")
                        except (TypeError, ValueError):
                            axes = {}
                        for ax_name in _AXIS_FIX_HINTS:
                            obj = axes.get(ax_name)
                            cv = float(obj.get("coverage_pct") or 0.0) if isinstance(obj, dict) else 0.0
                            if cv > 0.0:
                                ax_present[ax_name] += 1
                                ax_cov_sum[ax_name] += cv
                    if n_ev > 0:
                        for ax_name in _AXIS_FIX_HINTS:
                            pop_pct = (ax_present[ax_name] / n_ev) * 100.0
                            avg_ax_cov = (ax_cov_sum[ax_name] / ax_present[ax_name]) if ax_present[ax_name] else 0.0
                            if pop_pct < 60.0 or avg_ax_cov < 45.0:
                                tier, hint = _AXIS_FIX_HINTS[ax_name]
                                out["blind_axes"].append(
                                    {
                                        "axis": ax_name,
                                        "populated_pct": round(pop_pct, 1),
                                        "avg_axis_cov_pct": round(avg_ax_cov, 1),
                                        "preferred_tier": tier,
                                        "action": hint,
                                    }
                                )

            if "journal_entries" in tables:
                j_cols = {
                    str(r[1]) for r in conn.execute("PRAGMA table_info(journal_entries)").fetchall()
                }
                if "action" in j_cols:
                    vg = conn.execute(
                        "SELECT COUNT(*) FROM journal_entries WHERE UPPER(action) = 'VERIFY_GAP'"
                    ).fetchone()
                    out["verify_gap_count"] = int(vg[0]) if vg else 0
                if "forensics_json" in j_cols:
                    f_rows = conn.execute(
                        "SELECT forensics_json FROM journal_entries WHERE forensics_json != '' ORDER BY id DESC LIMIT 25"
                    ).fetchall()
                    out["finalists_checked"] = len(f_rows)
                    miss_counter: Counter[str] = Counter()
                    for r in f_rows:
                        try:
                            fo = json.loads(r[0] or "{}")
                        except (TypeError, ValueError):
                            continue
                        for mk in (fo.get("missing") or []):
                            miss_counter[str(mk)] += 1
                    for field, cnt in miss_counter.most_common(10):
                        if cnt >= 2:
                            out["missing_forensic_fields"].append(
                                {"field": field, "missing_count": cnt, "of": len(f_rows)}
                            )
    except Exception as exc:
        logger.warning("tool_lifecycle data gap audit failed: %s", exc)
        out["errors"].append(f"{type(exc).__name__}: {exc}")

    proposals: list[dict[str, str]] = []
    for ax in sorted(out["blind_axes"], key=lambda x: (x["populated_pct"], x["avg_axis_cov_pct"])):
        proposals.append(
            {
                "gap": f"axis:{ax['axis']}",
                "severity": "HIGH" if ax["populated_pct"] < 25.0 or ax["avg_axis_cov_pct"] < 30.0 else "MEDIUM",
                "evidence": f"{ax['populated_pct']:.0f}% populated, {ax['avg_axis_cov_pct']:.0f}% avg cov",
                "preferred_tier": ax["preferred_tier"],
                "proposal": ax["action"],
            }
        )
    if out["missing_forensic_fields"] and out["finalists_checked"] > 0:
        top_miss = ", ".join(
            f"{m['field']} ({m['missing_count']}/{m['of']})"
            for m in out["missing_forensic_fields"][:4]
        )
        proposals.append(
            {
                "gap": "forensics:missing_columns",
                "severity": "HIGH",
                "evidence": top_miss,
                "preferred_tier": "SCREENER_COLUMN_FIX",
                "proposal": "Add missing forensic columns to Trendlyne saved screener tables before creating new filters.",
            }
        )
    out["gap_proposals"] = proposals[: max(1, int(limit))]
    return out


def evaluate_tool_lifecycle(
    *,
    approved_dir: Path | None = None,
    staging_dir: Path | None = None,
    backlog_path: Path | None = None,
    cache: TTLCache | None = None,
    journal_db: Path | None = None,
    tool_forward_stats: dict[str, dict[str, Any]] | None = None,
    min_runs_for_health: int = 3,
    min_matured_for_retirement: int = 30,
) -> dict[str, Any]:
    """Produce a complete, review-only lifecycle report over approved, staging, and gaps."""
    app_dir = Path(approved_dir) if approved_dir is not None else DEFAULT_APPROVED_DIR
    stg_dir = Path(staging_dir) if staging_dir is not None else DEFAULT_STAGING_DIR
    bl_path = Path(backlog_path) if backlog_path is not None else DEFAULT_BACKLOG_PATH
    fwd_map = tool_forward_stats or {}

    discovered = loader.discover_approved_plugins(approved_dir=app_dir)
    usage_stats = loader.load_tool_usage_stats(cache=cache, approved_dir=app_dir) if cache is not None else {}
    approved_names = {p["name"] for p in discovered}

    tools_report: list[dict[str, Any]] = []
    status_counts: Counter[str] = Counter()
    missing_kill_criterion: list[str] = []

    for meta in discovered:
        name = meta["name"]
        u = usage_stats.get(name) or {}
        runs = int(u.get("runs", 0))
        hits = int(u.get("hits", 0))
        miss_c = int(u.get("missing_columns_count", 0))
        consec_miss = int(u.get("consecutive_missing_columns", 0))
        err_c = int(u.get("error_count", 0))
        circ_c = int(u.get("circular_skipped_count", 0))
        na_c = int(u.get("not_applicable_count", 0))
        scope = str(meta.get("scope") or "overlay")
        fwd = fwd_map.get(name) if isinstance(fwd_map.get(name), dict) else {}
        scored_n = int(fwd.get("scored_n", 0) or 0)
        mean_ex = float(fwd["mean_excess_pct"]) if fwd.get("mean_excess_pct") is not None else None
        ic_val = float(fwd["ic"]) if fwd.get("ic") is not None else None

        lc_status, rec, reasons = _classify_tool_status(
            discovery_status=str(meta.get("status") or "error"),
            scope=scope,
            runs=runs,
            missing_cols=miss_c,
            consecutive_missing_cols=consec_miss,
            errors=err_c,
            circular_skipped=circ_c,
            not_applicable=na_c,
            scored_n=scored_n,
            mean_excess_pct=mean_ex,
            ic=ic_val,
            min_runs_for_health=min_runs_for_health,
            min_matured_for_retirement=min_matured_for_retirement,
        )
        status_counts[lc_status] += 1
        spec_meta = inspect_spec_metadata(app_dir / name / "SPEC.md")
        if not spec_meta["has_kill_criterion"]:
            missing_kill_criterion.append(name)

        tools_report.append(
            {
                "name": name,
                "risk_tier": meta.get("risk_tier", "UNKNOWN"),
                "scope": scope,
                "track": meta.get("track", "all"),
                "lifecycle_status": lc_status,
                "recommendation": rec,
                "reasons": reasons,
                "runs": runs,
                "hits": hits,
                "missing_columns_count": miss_c,
                "consecutive_missing_columns": consec_miss,
                "error_count": err_c,
                "circular_skipped_count": circ_c,
                "not_applicable_count": na_c,
                "last_status": str(u.get("last_status") or ""),
                "last_run_at": str(u.get("last_run_at") or ""),
                "scored_n": scored_n,
                "mean_excess_pct": mean_ex,
                "ic": ic_val,
                "has_hypothesis": spec_meta["has_hypothesis"],
                "has_kill_criterion": spec_meta["has_kill_criterion"],
                "kill_criterion": spec_meta["kill_criterion"],
            }
        )

    staging_names = _list_staging_names(stg_dir)
    duplicate_staging = sorted(nm for nm in staging_names if nm in approved_names)
    unpromoted_staging = sorted(nm for nm in staging_names if nm not in approved_names)

    stale_backlog: list[str] = []
    backlog_proposed = 0
    if bl_path.is_file():
        try:
            bl = json.loads(bl_path.read_text(encoding="utf-8"))
            if isinstance(bl, dict):
                for nm, info in bl.items():
                    if not isinstance(info, dict):
                        continue
                    st = str(info.get("status") or "").lower()
                    if st == "proposed":
                        backlog_proposed += 1
                    elif st == "staged" and nm in approved_names:
                        stale_backlog.append(nm)
        except (OSError, ValueError) as exc:
            logger.debug("Failed reading backlog %s: %s", bl_path, exc)

    gaps = evaluate_data_gaps(journal_db=journal_db)
    broken_count = status_counts["BROKEN_SCHEMA"] + status_counts["ERROR_PRONE"] + status_counts["BLOCKED"]
    retire_count = status_counts["RETIRE_CANDIDATE"]
    allow_new_filter_tools = broken_count == 0 and retire_count == 0 and not duplicate_staging

    return {
        "summary": {
            "approved_total": len(tools_report),
            "status_counts": dict(status_counts),
            "missing_kill_criterion_count": len(missing_kill_criterion),
            "staging_total": len(staging_names),
            "duplicate_staging_count": len(duplicate_staging),
            "unpromoted_staging_count": len(unpromoted_staging),
            "stale_backlog_count": len(stale_backlog),
            "backlog_proposed_count": backlog_proposed,
            "add_new_filter_gate": "OPEN" if allow_new_filter_tools else "FIX_OR_PRUNE_FIRST",
        },
        "tools": tools_report,
        "missing_kill_criterion": sorted(missing_kill_criterion),
        "duplicate_staging": duplicate_staging,
        "unpromoted_staging": unpromoted_staging,
        "stale_backlog": sorted(stale_backlog),
        "data_gaps": gaps,
    }


def render_lifecycle_markdown(audit: dict[str, Any]) -> str:
    """Render a compact Markdown audit section for `platform_scout` memos."""
    s = audit.get("summary") or {}
    lines = [
        "## Tool Lifecycle & Gap Audit",
        "",
        (
            f"- **Approved**: {s.get('approved_total', 0)} | "
            f"**Statuses**: `{json.dumps(s.get('status_counts') or {})}` | "
            f"**New Filter Gate**: `{s.get('add_new_filter_gate', 'UNKNOWN')}`"
        ),
        (
            f"- **Staging**: {s.get('staging_total', 0)} total "
            f"({s.get('duplicate_staging_count', 0)} duplicate of approved, "
            f"{s.get('unpromoted_staging_count', 0)} unpromoted) | "
            f"**Stale Backlog**: {s.get('stale_backlog_count', 0)}"
        ),
        "",
    ]
    tools = audit.get("tools") or []
    if tools:
        lines.append("| Tool | Status | Rec | Runs | MissCols | Errors | CircSkip | Scored n | Kill Rule |")
        lines.append("| --- | :---: | :---: | ---: | ---: | ---: | ---: | ---: | :---: |")
        for t in tools:
            lines.append(
                f"| `{t['name']}` | `{t['lifecycle_status']}` | `{t['recommendation']}` | "
                f"{t['runs']} | {t['missing_columns_count']} | {t['error_count']} | "
                f"{t['circular_skipped_count']} | {t['scored_n']} | "
                f"{'YES' if t.get('has_kill_criterion') else 'NO'} |"
            )
        lines.append("")
    if audit.get("duplicate_staging"):
        lines.append(f"- **Prune Duplicate Staging**: `{', '.join(audit['duplicate_staging'])}`")
    if audit.get("stale_backlog"):
        lines.append(f"- **Sync Stale Backlog (`staged` -> `approved`)**: `{', '.join(audit['stale_backlog'])}`")
    proposals = ((audit.get("data_gaps") or {}).get("gap_proposals") or [])
    if proposals:
        lines.append("")
        lines.append("### Evidence-Backed Gap Proposals (Prioritize Over New Filters)")
        for p in proposals:
            lines.append(
                f"- **[{p['severity']}] `{p['gap']}`** (`{p['preferred_tier']}`): "
                f"{p['evidence']} — {p['proposal']}"
            )
    return "\n".join(lines)
