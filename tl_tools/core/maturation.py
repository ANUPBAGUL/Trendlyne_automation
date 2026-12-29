"""Scheduled outcome maturation orchestrator (Phase 8).

Runs deterministic calibration + journal outcome maturation, writes an atomic status
summary, and never mutates watchlists/portfolio/config. Network use is explicit via
`online=True` (or injected fetchers in tests/offline runs).
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable

import config

DEFAULT_STATUS_PATH = config.DATA_DIR / "maturation_status.json"


def _atomic_write_json(path: Path, doc: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = ""
    try:
        fd, tmp_name = tempfile.mkstemp(prefix=f"{path.name}.", suffix=".tmp", dir=str(path.parent))
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(doc, indent=2, ensure_ascii=False, default=str, allow_nan=False))
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp_name, path)
        tmp_name = ""
    finally:
        if tmp_name and os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def load_maturation_status(path: Path | str | None = None) -> dict[str, Any]:
    fp = Path(path) if path is not None else DEFAULT_STATUS_PATH
    if not fp.is_file():
        return {"schema_version": 1, "status": "NOT_RUN", "errors": []}
    try:
        if fp.stat().st_size > 1_000_000:
            return {"schema_version": 1, "status": "ERROR", "errors": ["maturation_status.json: file too large"]}
        raw = json.loads(fp.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {"schema_version": 1, "status": "ERROR", "errors": ["expected JSON object"]}
    except Exception as exc:
        return {"schema_version": 1, "status": "ERROR", "errors": [f"maturation_status.json: invalid JSON ({type(exc).__name__})"]}


def run_maturation(
    *,
    as_of: str | None = None,
    online: bool = False,
    horizons: tuple[int, ...] | list[int] = (30, 90, 180, 365),
    save: bool = True,
    status_path: Path | str | None = None,
    run_thesis: bool = True,
    run_journal: bool = True,
    fetch_candles: Callable[..., Any] | None = None,
    journal_fetch_candles: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Run thesis/pool outcome maturation and journal review; write status JSON when save=True."""
    status_fp = Path(status_path) if status_path is not None else DEFAULT_STATUS_PATH
    as_of_s = str(as_of or date.today().isoformat())[:10]
    try:
        as_of_d = date.fromisoformat(as_of_s)
    except ValueError as exc:
        raise ValueError(f"Invalid as_of date (expected YYYY-MM-DD): {as_of_s!r}") from exc
    if as_of_d > date.today():
        raise ValueError(f"as_of cannot be in the future: {as_of_s}")
    generated_at = datetime.now().isoformat(timespec="seconds")
    hz_list = sorted({int(h) for h in (horizons or (30, 90, 180, 365)) if int(h) in (30, 90, 180, 365)})
    if not hz_list:
        hz_list = [30, 90, 180, 365]
    errors: list[str] = []
    warnings: list[str] = []

    thesis_summary: dict[str, Any] = {"status": "skipped"}
    if run_thesis:
        try:
            import thesis_review

            t_res = thesis_review.run_thesis_review(
                horizons=hz_list,
                as_of=as_of_s,
                offline=not online,
                save=save,
                fetch_candles=fetch_candles,
            )
            t_errors = list(t_res.get("errors") or [])
            t_warnings = list(t_res.get("warnings") or [])
            errors.extend(f"thesis_review: {e}" for e in t_errors)
            warnings.extend(str(w) for w in t_warnings)
            pool = t_res.get("pool") or {}
            theses = t_res.get("theses") or {}
            thesis_summary = {
                "status": t_res.get("status") or "error",
                "calibration_status": t_res.get("calibration_status"),
                "paper_gate_status": (t_res.get("paper_gate") or {}).get("status"),
                "pool_observations": pool.get("observations", 0),
                "pool_matured": pool.get("matured", 0),
                "pool_written": pool.get("written", 0),
                "theses_matured": theses.get("matured", 0),
                "theses_written": theses.get("written", 0),
                "token_status": t_res.get("token_status"),
                "network_used": bool(t_res.get("network_used")),
                "calibration_saved": bool(t_res.get("calibration_saved")),
                "report_path": t_res.get("report_path") or "",
                "warnings": t_warnings,
                "errors": t_errors,
            }
        except Exception as exc:
            msg = f"thesis_review: {type(exc).__name__}: {exc}"
            errors.append(msg)
            thesis_summary = {"status": "error", "errors": [msg]}

    journal_summary: dict[str, Any] = {"status": "skipped"}
    if run_journal:
        if not online and journal_fetch_candles is None:
            journal_summary = {
                "status": "skipped_offline",
                "reason": "offline without injected journal candle fetcher",
            }
        else:
            try:
                import journal_review

                cache_obj = None
                if journal_fetch_candles is None:
                    try:
                        from tl_tools.core.cache import TTLCache
                        cache_obj = TTLCache()
                    except Exception:
                        cache_obj = None
                j_res = journal_review.run_reviews(
                    hz_list,
                    save=save,
                    fetch_candles=journal_fetch_candles,
                    as_of=datetime.combine(as_of_d, datetime.min.time()),
                    cache=cache_obj,
                )
                j_errors = list(j_res.get("errors") or [])
                j_warnings = list(j_res.get("warnings") or [])
                j_token = str(j_res.get("token_status") or "")
                if j_token in ("no_token", "auth_expired") and (j_res.get("status") == "unavailable"):
                    warnings.extend(f"journal_review: {e}" for e in j_errors)
                    j_status = f"skipped_{j_token}"
                    j_errors = []
                else:
                    errors.extend(f"journal_review: {e}" for e in j_errors)
                    j_status = j_res.get("status") or "error"
                warnings.extend(str(w) for w in j_warnings)
                journal_summary = {
                    "status": j_status,
                    "rows": len(j_res.get("rows") or []),
                    "token_status": j_token,
                    "report_path": j_res.get("report_path") or "",
                    "summary_path": j_res.get("summary_path") or "",
                    "truncated_entries": j_res.get("truncated_entries", 0),
                    "fetch_budget_skipped": j_res.get("fetch_budget_skipped", 0),
                    "warnings": j_warnings,
                    "errors": j_errors,
                }
            except Exception as exc:
                msg = f"journal_review: {type(exc).__name__}: {exc}"
                errors.append(msg)
                journal_summary = {"status": "error", "errors": [msg]}

    status = "ok" if not errors else "partial"
    doc: dict[str, Any] = {
        "schema_version": 1,
        "generated_at": generated_at,
        "as_of": as_of_s,
        "online": bool(online),
        "save": bool(save),
        "status": status,
        "thesis": thesis_summary,
        "journal": journal_summary,
        "warnings": warnings,
        "errors": errors,
    }
    status_saved = ""
    if save:
        try:
            _atomic_write_json(status_fp, doc)
            status_saved = str(status_fp)
        except Exception as exc:
            errors.append(f"status_write: {type(exc).__name__}: {exc}")
            doc["status"] = "partial"
            doc["errors"] = errors
    doc["status_path"] = status_saved
    return doc
