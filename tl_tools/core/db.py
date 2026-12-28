"""Shared SQLite connection manager: WAL mode, busy_timeout, and guaranteed close()."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


@contextmanager
def open_db(
    db_path: Path | str,
    *,
    timeout: float = 15.0,
    wal: bool = True,
    row_factory: bool = True,
) -> Iterator[sqlite3.Connection]:
    """Open SQLite with WAL + busy_timeout, commit/rollback transaction, and always close()."""
    p = Path(db_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=timeout)
    if row_factory:
        conn.row_factory = sqlite3.Row
    try:
        conn.execute(f"PRAGMA busy_timeout={int(timeout * 1000)}")
        if wal:
            try:
                conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.OperationalError:
                pass
        yield conn
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except sqlite3.Error:
            pass
        raise
    finally:
        conn.close()
