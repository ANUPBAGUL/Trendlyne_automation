"""Safe dynamic loader & runner for human-promoted approved plugins.

Security boundary:
- Strictly discovers and loads plugins inside `tl_tools/approved/<name>/tool.py`.
- NEVER reads, imports, or executes anything from `tl_tools/staging/`.
- Re-runs `tool_promoter.ast_audit_file` before every dynamic import (defense in depth).
- Records lightweight per-tool usage telemetry in SQLite `TTLCache` so `platform_scout.py`
  knows which promoted tools are actually contributing vs sitting idle.
"""

from __future__ import annotations

import importlib.util
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from tl_tools.core.cache import TTLCache

APPROVED_DIR = Path(__file__).resolve().parent / "approved"
_USAGE_TTL_SEC = 90 * 24 * 3600  # 90 days
_USAGE_PREFIX = "meta:tool_usage:"


def _safe_ast_check(tool_py: Path, *, strict_tier_a: bool = False) -> list[str]:
    """Re-verify static AST security rules before loading an approved plugin."""
    try:
        import tool_promoter

        return tool_promoter.ast_audit_file(tool_py, strict_tier_a=strict_tier_a)
    except Exception as exc:
        return [f"AST audit failed: {type(exc).__name__}: {exc}"]


def _safe_risk_tier(plugin_dir: Path) -> str:
    try:
        import tool_promoter

        return tool_promoter.classify_risk_tier(plugin_dir)
    except Exception:
        return "TIER_C_BLOCKED"


def _extract_menu_line(spec_path: Path) -> str:
    if not spec_path.is_file():
        return ""
    try:
        for ln in spec_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            if ln.strip().startswith("Menu:"):
                return ln.split("Menu:", 1)[1].strip()
    except Exception:
        return ""
    return ""


def _load_module(name: str, tool_py: Path):
    spec = importlib.util.spec_from_file_location(f"tl_approved_plugin_{name}", str(tool_py))
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not create module spec for {tool_py}")
    module = importlib.util.module_from_spec(spec)
    old_bytecode = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = old_bytecode
    return module


def discover_approved_plugins(approved_dir: Path | None = None) -> list[dict[str, Any]]:
    """Return metadata for every valid, AST-safe plugin under `tl_tools/approved/*/tool.py`.

    NEVER inspects `tl_tools/staging/`.
    """
    base = approved_dir or APPROVED_DIR
    if not base.is_dir():
        return []
    plugins: list[dict[str, Any]] = []
    for child in sorted(base.iterdir()):
        if not child.is_dir() or child.name.startswith("__"):
            continue
        tool_py = child / "tool.py"
        if not tool_py.is_file():
            continue
        risk_tier = _safe_risk_tier(child)
        violations = _safe_ast_check(tool_py, strict_tier_a=(risk_tier == "TIER_A_PURE_FILTER"))
        if violations:
            plugins.append(
                {
                    "name": child.name,
                    "path": str(tool_py),
                    "status": "blocked_ast",
                    "errors": violations,
                }
            )
            continue
        try:
            mod = _load_module(child.name, tool_py)
        except Exception as exc:
            plugins.append(
                {
                    "name": child.name,
                    "path": str(tool_py),
                    "status": "load_error",
                    "errors": [f"{type(exc).__name__}: {exc}"],
                }
            )
            continue
        run_fn = getattr(mod, "run", None)
        if not callable(run_fn):
            plugins.append(
                {
                    "name": child.name,
                    "path": str(tool_py),
                    "status": "missing_run",
                    "errors": ["Plugin must expose callable run(rows, top_n=5)"],
                }
            )
            continue
        track = str(getattr(mod, "TRACK", "all") or "all")
        preset = str(getattr(mod, "RANK_PRESET", "quality") or "quality")
        default_filters = getattr(mod, "DEFAULT_FILTERS", {})
        sig_cols = getattr(mod, "SIGNATURE_COLUMNS", ())
        signature_columns = tuple(str(c) for c in sig_cols) if isinstance(sig_cols, (list, tuple)) else ()
        req_cols = getattr(mod, "REQUIRED_COLUMNS", ())
        required_columns = tuple(str(c) for c in req_cols) if isinstance(req_cols, (list, tuple)) else ()
        raw_scope = str(getattr(mod, "SCOPE", "overlay") or "overlay").strip().lower()
        scope = raw_scope if raw_scope in ("overlay", "screener_coupled") else "overlay"
        raw_targets = getattr(mod, "TARGET_SCREENERS", ())
        target_screeners = tuple(str(t).strip().lower() for t in raw_targets if str(t).strip()) if isinstance(raw_targets, (list, tuple)) else ()
        menu_line = _extract_menu_line(child / "SPEC.md") or (
            f"- {child.name}(rows, top_n) [0pg]: Approved {track} plugin (preset={preset})"
        )
        plugins.append(
            {
                "name": child.name,
                "path": str(tool_py),
                "status": "ok",
                "risk_tier": risk_tier,
                "track": track,
                "rank_preset": preset,
                "default_filters": dict(default_filters) if isinstance(default_filters, dict) else {},
                "signature_columns": signature_columns,
                "required_columns": required_columns,
                "scope": scope,
                "target_screeners": target_screeners,
                "menu_line": menu_line,
                "kind": "screener_plugin" if hasattr(mod, "RANK_PRESET") else "custom_plugin",
                "errors": [],
            }
        )
    return plugins


def get_approved_plugin_names(approved_dir: Path | None = None) -> list[str]:
    return [p["name"] for p in discover_approved_plugins(approved_dir=approved_dir) if p["status"] == "ok"]


def _record_usage(
    cache: TTLCache | None,
    plugin_name: str,
    hit_count: int,
    *,
    status: str = "ok",
) -> None:
    if cache is None:
        return
    key = f"{_USAGE_PREFIX}{plugin_name}"
    prev = cache.get(key)
    cur = dict(prev) if isinstance(prev, dict) else {}
    runs = int(cur.get("runs", 0))
    hits = int(cur.get("hits", 0))
    missing_cols = int(cur.get("missing_columns_count", 0))
    consec_missing = int(cur.get("consecutive_missing_columns", 0))
    errors = int(cur.get("error_count", 0))
    circ = int(cur.get("circular_skipped_count", 0))
    not_app = int(cur.get("not_applicable_count", 0))
    if status == "ok":
        runs += 1
        hits += int(hit_count)
        consec_missing = 0
    elif status == "missing_columns":
        missing_cols += 1
        consec_missing += 1
    elif status == "circular_skipped":
        circ += 1
    elif status == "not_applicable":
        not_app += 1
    else:
        errors += 1
    cache.set(
        key,
        {
            "runs": runs,
            "hits": hits,
            "missing_columns_count": missing_cols,
            "consecutive_missing_columns": consec_missing,
            "error_count": errors,
            "circular_skipped_count": circ,
            "not_applicable_count": not_app,
            "last_status": str(status),
            "last_run_at": datetime.now().isoformat(timespec="seconds"),
        },
        ttl_sec=_USAGE_TTL_SEC,
    )


def load_tool_usage_stats(
    cache: TTLCache | None = None,
    approved_dir: Path | None = None,
) -> dict[str, dict[str, Any]]:
    """Return extended telemetry per approved plugin (backward-compatible with legacy `{runs, hits}`)."""
    c_store = cache if cache is not None else TTLCache()
    stats: dict[str, dict[str, Any]] = {}
    for name in get_approved_plugin_names(approved_dir=approved_dir):
        val = c_store.get(f"{_USAGE_PREFIX}{name}")
        if isinstance(val, dict):
            stats[name] = {
                "runs": int(val.get("runs", 0)),
                "hits": int(val.get("hits", 0)),
                "missing_columns_count": int(val.get("missing_columns_count", 0)),
                "consecutive_missing_columns": int(val.get("consecutive_missing_columns", 0)),
                "error_count": int(val.get("error_count", 0)),
                "circular_skipped_count": int(val.get("circular_skipped_count", 0)),
                "not_applicable_count": int(val.get("not_applicable_count", 0)),
                "last_status": str(val.get("last_status") or ""),
                "last_run_at": str(val.get("last_run_at") or ""),
            }
        else:
            stats[name] = {
                "runs": 0,
                "hits": 0,
                "missing_columns_count": 0,
                "consecutive_missing_columns": 0,
                "error_count": 0,
                "circular_skipped_count": 0,
                "not_applicable_count": 0,
                "last_status": "",
                "last_run_at": "",
            }
    return stats


def run_approved_plugin(
    name: str,
    rows: list[dict[str, Any]],
    *,
    top_n: int = 5,
    approved_dir: Path | None = None,
    cache: TTLCache | None = None,
) -> dict[str, Any]:
    """Safely execute a single approved plugin on candidate rows (0 LLM tokens)."""
    base = approved_dir or APPROVED_DIR
    plugin_dir = base / name
    tool_py = plugin_dir / "tool.py"
    if not tool_py.is_file():
        return {"tool": name, "status": "not_found", "errors": [f"Plugin not found: {tool_py}"], "top": []}
    risk_tier = _safe_risk_tier(plugin_dir)
    violations = _safe_ast_check(tool_py, strict_tier_a=(risk_tier == "TIER_A_PURE_FILTER"))
    if violations:
        return {"tool": name, "status": "blocked_ast", "errors": violations, "top": []}
    try:
        mod = _load_module(name, tool_py)
        run_fn = getattr(mod, "run", None)
        if not callable(run_fn):
            return {
                "tool": name,
                "status": "missing_run",
                "errors": ["Plugin must expose callable run(rows, top_n=5)"],
                "top": [],
            }
        res = run_fn(rows, top_n=top_n)
        if not isinstance(res, dict):
            return {
                "tool": name,
                "status": "bad_return",
                "errors": [f"Plugin returned {type(res).__name__}, expected dict"],
                "top": [],
            }
        top_items = list(res.get("top") or [])
        _record_usage(cache, name, len(top_items))
        return {
            "tool": name,
            "status": "ok",
            "track": str(res.get("track") or getattr(mod, "TRACK", "all")),
            "preset": str(res.get("preset") or getattr(mod, "RANK_PRESET", "quality")),
            "top": top_items[:top_n],
        }
    except Exception as exc:
        _record_usage(cache, name, 0, status="error")
        return {"tool": name, "status": "error", "errors": [f"{type(exc).__name__}: {exc}"], "top": []}


def run_matching_approved_plugins(
    rows: list[dict[str, Any]],
    *,
    preferred_names: list[str] | None = None,
    track: str | None = None,
    max_plugins: int = 3,
    top_n: int = 5,
    approved_dir: Path | None = None,
    cache: TTLCache | None = None,
    allow_tier_b: bool = False,
    source_screener: str | None = None,
    source_screeners: list[str] | set[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Execute preferred or track-matched approved plugins & compute multi-tool consensus.

    By default only executes `TIER_A_PURE_FILTER` plugins so live browser/network connectors
    never open Chrome tabs silently off-budget inside `screener_node`. When any key in
    `source_screener` / `source_screeners` matches a plugin's name, skips it as
    `circular_skipped` to prevent self-voting consensus (including union secondary screeners).
    """
    all_meta = discover_approved_plugins(approved_dir=approved_dir)
    catalog = [p for p in all_meta if p["status"] == "ok"]
    discovery_errors = [
        {
            "tool": p["name"],
            "status": p.get("status", "error"),
            "errors": list(p.get("errors") or []),
        }
        for p in all_meta
        if p.get("status") != "ok"
    ]
    if not rows:
        return {"used": [], "consensus_by_ticker": {}, "discovery_errors": discovery_errors}
    if not catalog:
        return {"used": [], "consensus_by_ticker": {}, "discovery_errors": discovery_errors}

    by_name = {p["name"]: p for p in catalog}
    selected: list[dict[str, Any]] = []
    if preferred_names:
        for nm in preferred_names:
            if nm in by_name and by_name[nm] not in selected:
                selected.append(by_name[nm])
    if not selected:
        if track:
            selected = [p for p in catalog if p.get("track") in (track, "all")]
        if not selected:
            selected = catalog
    max_exec = max(1, int(max_plugins))

    used: list[dict[str, Any]] = []
    consensus: dict[str, list[str]] = {}
    executed = 0
    src_norms: set[str] = set()
    if source_screener:
        src_norms.add(str(source_screener).strip().lower())
    if source_screeners:
        for s_nm in source_screeners:
            clean_s = str(s_nm or "").strip().lower()
            if clean_s:
                src_norms.add(clean_s)
    for meta in selected:
        if not allow_tier_b and meta.get("risk_tier") != "TIER_A_PURE_FILTER":
            used.append(
                {
                    "tool": meta["name"],
                    "status": "skipped_tier_b",
                    "risk_tier": meta.get("risk_tier", "UNKNOWN"),
                    "top_tickers": [],
                }
            )
            continue
        if str(meta["name"]).strip().lower() in src_norms:
            _record_usage(cache, meta["name"], 0, status="circular_skipped")
            used.append(
                {
                    "tool": meta["name"],
                    "status": "circular_skipped",
                    "reason": f"matches source_screener '{meta['name']}'",
                    "top_tickers": [],
                }
            )
            continue
        target_scrs = set(meta.get("target_screeners") or ())
        if src_norms and meta.get("scope") == "screener_coupled" and target_scrs and src_norms.isdisjoint(target_scrs):
            _record_usage(cache, meta["name"], 0, status="not_applicable")
            used.append(
                {
                    "tool": meta["name"],
                    "status": "not_applicable",
                    "reason": f"coupled to {sorted(target_scrs)}",
                    "top_tickers": [],
                }
            )
            continue
        sig_cols = meta.get("signature_columns") or ()
        req_cols = meta.get("required_columns") or ()

        def _norm_col(col_name: Any) -> str:
            return " ".join(str(col_name).split()).lower()

        norm_rows = [{_norm_col(k): v for k, v in r.items()} for r in rows]

        def _col_present(col_name: str) -> bool:
            nk = _norm_col(col_name)
            return any(nr.get(nk) not in (None, "", "-", "--") for nr in norm_rows)

        missing_required = [col for col in req_cols if not _col_present(col)]
        has_sig = True
        if sig_cols:
            has_sig = any(_col_present(col) for col in sig_cols)
        if not has_sig or missing_required:
            _record_usage(cache, meta["name"], 0, status="missing_columns")
            used.append(
                {
                    "tool": meta["name"],
                    "status": "missing_columns",
                    "missing_columns": missing_required or list(sig_cols),
                    "top_tickers": [],
                }
            )
            continue
        # Missing-column plugins report their skips but do not consume the execution cap.
        if executed >= max_exec:
            continue
        executed += 1
        res = run_approved_plugin(
            meta["name"],
            rows,
            top_n=top_n,
            approved_dir=approved_dir,
            cache=cache,
        )
        if res.get("status") != "ok":
            used.append(
                {
                    "tool": meta["name"],
                    "status": res.get("status", "error"),
                    "errors": list(res.get("errors") or []),
                    "top_tickers": [],
                }
            )
            continue
        top_tickers = [str(it.get("ticker", "")).strip().upper() for it in (res.get("top") or []) if str(it.get("ticker", "")).strip()]
        for tk in top_tickers:
            consensus.setdefault(tk, [])
            if meta["name"] not in consensus[tk]:
                consensus[tk].append(meta["name"])
        used.append(
            {
                "tool": meta["name"],
                "status": "ok",
                "track": res.get("track", ""),
                "preset": res.get("preset", ""),
                "top_tickers": top_tickers,
            }
        )
    ok_lists = [tuple(u["top_tickers"]) for u in used if u.get("status") == "ok" and u.get("top_tickers")]
    degenerate = len(ok_lists) >= 2 and len(ok_lists[0]) >= 2 and len(set(ok_lists)) == 1
    return {
        "used": used,
        "consensus_by_ticker": {} if degenerate else consensus,
        "degenerate_identical": degenerate,
        "discovery_errors": discovery_errors,
    }
