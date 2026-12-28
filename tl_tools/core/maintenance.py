"""Safe runtime artifact pruning and online backups for core SQLite databases."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import config
from tl_tools.core.cache import DEFAULT_CACHE_DB
from tl_tools.core.clock import today_ist
from tl_tools.core.db import open_db

_PROTECTED_DB_NAMES = frozenset({"journal.db", "pit_snapshots.db"})


def _table_exists(conn: Any, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def _assert_not_protected(path: Path, label: str) -> None:
    if path.name.lower() in _PROTECTED_DB_NAMES:
        raise ValueError(f"Refusing to prune protected database '{path.name}' passed as {label}")


def _prune_checkpoints(ckpt_path: Path, *, keep_threads: int, dry_run: bool) -> dict[str, Any]:
    out: dict[str, Any] = {
        "exists": ckpt_path.is_file(),
        "path": str(ckpt_path),
        "threads_total": 0,
        "threads_kept": 0,
        "threads_pruned": 0,
        "rows_deleted": 0,
        "writes_deleted": 0,
    }
    if not out["exists"]:
        return out

    keep = max(0, int(keep_threads))
    with open_db(ckpt_path, row_factory=False) as conn:
        has_checkpoints = _table_exists(conn, "checkpoints")
        has_writes = _table_exists(conn, "writes")
        if not has_checkpoints and not has_writes:
            return out

        ordered_threads: list[str] = []
        if has_checkpoints:
            rows = conn.execute(
                """
                SELECT thread_id
                FROM checkpoints
                GROUP BY thread_id
                ORDER BY MAX(checkpoint_id) DESC
                """
            ).fetchall()
            ordered_threads = [str(r[0]) for r in rows]

        out["threads_total"] = len(ordered_threads)
        keep_ids = ordered_threads[:keep]
        prune_ids = ordered_threads[keep:]
        out["threads_kept"] = len(keep_ids)
        out["threads_pruned"] = len(prune_ids)

        if has_checkpoints and prune_ids:
            placeholders = ",".join("?" for _ in prune_ids)
            if dry_run:
                row = conn.execute(
                    f"SELECT COUNT(*) FROM checkpoints WHERE thread_id IN ({placeholders})",
                    prune_ids,
                ).fetchone()
                out["rows_deleted"] = int(row[0]) if row else 0
            else:
                cur = conn.execute(
                    f"DELETE FROM checkpoints WHERE thread_id IN ({placeholders})",
                    prune_ids,
                )
                out["rows_deleted"] = int(cur.rowcount)

        if has_writes:
            if has_checkpoints and ordered_threads:
                if keep_ids:
                    placeholders = ",".join("?" for _ in keep_ids)
                    if dry_run:
                        row = conn.execute(
                            f"SELECT COUNT(*) FROM writes WHERE thread_id NOT IN ({placeholders})",
                            keep_ids,
                        ).fetchone()
                        out["writes_deleted"] = int(row[0]) if row else 0
                    else:
                        cur = conn.execute(
                            f"DELETE FROM writes WHERE thread_id NOT IN ({placeholders})",
                            keep_ids,
                        )
                        out["writes_deleted"] = int(cur.rowcount)
                else:
                    if dry_run:
                        row = conn.execute("SELECT COUNT(*) FROM writes").fetchone()
                        out["writes_deleted"] = int(row[0]) if row else 0
                    else:
                        cur = conn.execute("DELETE FROM writes")
                        out["writes_deleted"] = int(cur.rowcount)
            elif not has_checkpoints and keep == 0:
                if dry_run:
                    row = conn.execute("SELECT COUNT(*) FROM writes").fetchone()
                    out["writes_deleted"] = int(row[0]) if row else 0
                else:
                    cur = conn.execute("DELETE FROM writes")
                    out["writes_deleted"] = int(cur.rowcount)

    return out


def _prune_cache(cache_path: Path, *, now_ts: float, dry_run: bool) -> dict[str, Any]:
    out: dict[str, Any] = {
        "exists": cache_path.is_file(),
        "path": str(cache_path),
        "expired_deleted": 0,
    }
    if not out["exists"]:
        return out

    with open_db(cache_path, row_factory=False) as conn:
        if not _table_exists(conn, "cache_entries"):
            return out
        if dry_run:
            row = conn.execute(
                "SELECT COUNT(*) FROM cache_entries WHERE expires_at <= ?",
                (now_ts,),
            ).fetchone()
            out["expired_deleted"] = int(row[0]) if row else 0
        else:
            cur = conn.execute(
                "DELETE FROM cache_entries WHERE expires_at <= ?",
                (now_ts,),
            )
            out["expired_deleted"] = int(cur.rowcount)
    return out


def _prune_screenshots(
    shots_dir: Path,
    *,
    max_screenshot_days: int,
    now_ts: float,
    dry_run: bool,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "exists": shots_dir.is_dir(),
        "path": str(shots_dir),
        "deleted": 0,
        "bytes_reclaimed": 0,
        "files": [],
    }
    if not out["exists"]:
        return out

    cutoff_ts = now_ts - (max(0, int(max_screenshot_days)) * 86400.0)
    for item in sorted(shots_dir.iterdir()):
        if not item.is_file():
            continue
        stat = item.stat()
        if stat.st_mtime < cutoff_ts:
            out["deleted"] += 1
            out["bytes_reclaimed"] += int(stat.st_size)
            out["files"].append(item.name)
            if not dry_run:
                item.unlink()
    return out


def prune_runtime_artifacts(
    checkpoints_db: Path | str | None = None,
    cache_db: Path | str | None = None,
    screenshots_dir: Path | str | None = None,
    *,
    keep_threads: int = 20,
    max_screenshot_days: int = 14,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Prune old checkpoint threads, expired cache entries, and stale screenshots.

    NEVER touches or deletes `journal.db` or `pit_snapshots.db`.
    Safe when files, directories, or tables do not exist.
    """
    ckpt_path = Path(checkpoints_db) if checkpoints_db is not None else config.CHECKPOINTS_DB
    cache_path = Path(cache_db) if cache_db is not None else DEFAULT_CACHE_DB
    shots_path = Path(screenshots_dir) if screenshots_dir is not None else config.SCREENSHOTS_DIR

    _assert_not_protected(ckpt_path, "checkpoints_db")
    _assert_not_protected(cache_path, "cache_db")

    now_ts = time.time()
    errors: list[str] = []

    checkpoints_res = _prune_checkpoints(ckpt_path, keep_threads=keep_threads, dry_run=dry_run)
    cache_res = _prune_cache(cache_path, now_ts=now_ts, dry_run=dry_run)
    shots_res = _prune_screenshots(
        shots_path,
        max_screenshot_days=max_screenshot_days,
        now_ts=now_ts,
        dry_run=dry_run,
    )

    return {
        "dry_run": bool(dry_run),
        "keep_threads": max(0, int(keep_threads)),
        "max_screenshot_days": max(0, int(max_screenshot_days)),
        "checkpoints": checkpoints_res,
        "cache": cache_res,
        "screenshots": shots_res,
        "errors": errors,
    }


def backup_core_dbs(
    journal_db: Path | str | None = None,
    pit_db: Path | str | None = None,
    backup_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Create consistent dated backups of `journal.db` and `pit_snapshots.db` via SQLite `.backup()`."""
    j_path = Path(journal_db) if journal_db is not None else config.DATA_DIR / "journal.db"
    p_path = Path(pit_db) if pit_db is not None else config.DATA_DIR / "pit_snapshots.db"
    dest_dir = Path(backup_dir) if backup_dir is not None else config.DATA_DIR / "backups"

    stamp = today_ist().isoformat()
    targets = (
        ("journal.db", j_path, dest_dir / f"{j_path.stem}_{stamp}.db"),
        ("pit_snapshots.db", p_path, dest_dir / f"{p_path.stem}_{stamp}.db"),
    )

    backups: dict[str, dict[str, Any]] = {}
    errors: list[str] = []

    for label, src_path, dst_path in targets:
        if not src_path.is_file():
            backups[label] = {
                "status": "missing",
                "source": str(src_path),
                "destination": None,
                "bytes": 0,
            }
            continue
        try:
            dest_dir.mkdir(parents=True, exist_ok=True)
            with open_db(src_path, row_factory=False) as src_conn:
                with open_db(dst_path, wal=False, row_factory=False) as dst_conn:
                    src_conn.backup(dst_conn)
            backups[label] = {
                "status": "ok",
                "source": str(src_path),
                "destination": str(dst_path),
                "bytes": int(dst_path.stat().st_size),
            }
        except Exception as exc:
            err = f"{label}: {type(exc).__name__}: {exc}"
            errors.append(err)
            backups[label] = {
                "status": "error",
                "source": str(src_path),
                "destination": str(dst_path),
                "bytes": 0,
                "error": err,
            }

    return {
        "date": stamp,
        "backup_dir": str(dest_dir),
        "backups": backups,
        "errors": errors,
    }
