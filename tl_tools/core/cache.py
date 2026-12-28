"""SQLite TTL cache for Trendlyne snapshots, CSV metadata, and market pulse."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Callable

import config
from tl_tools.core.db import open_db

DEFAULT_CACHE_DB = config.DATA_DIR / "cache.db"

# Suggested TTL windows (seconds)
TTL_MARKET_PULSE_SEC = 30 * 60       # 30 minutes
TTL_SCREENER_CSV_SEC = 4 * 60 * 60   # 4 hours
TTL_DEALS_NEWS_SEC = 4 * 60 * 60     # 4 hours
TTL_SECTOR_PEERS_SEC = 24 * 60 * 60  # 24 hours
TTL_SHAREHOLDING_SEC = 24 * 60 * 60  # 24 hours
TTL_FINANCIALS_SEC = 7 * 24 * 60 * 60  # 7 days


class TTLCache:
    """Lightweight JSON-backed SQLite cache with explicit per-entry TTL."""

    def __init__(
        self,
        db_path: Path | str | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.db_path = Path(db_path) if db_path is not None else DEFAULT_CACHE_DB
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._clock = clock or time.time
        self._ensure_schema()

    def _connect(self):
        return open_db(self.db_path, row_factory=False)

    def _ensure_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS cache_entries (
                    key TEXT PRIMARY KEY,
                    payload_json TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL
                )
                """
            )
            conn.commit()

    def get(self, key: str) -> Any | None:
        """Return cached JSON payload if present and unexpired, else None."""
        now = float(self._clock())
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json, expires_at FROM cache_entries WHERE key = ?",
                (key,),
            ).fetchone()
            if row is None:
                return None
            payload_json, expires_at = row
            if float(expires_at) <= now:
                conn.execute("DELETE FROM cache_entries WHERE key = ?", (key,))
                conn.commit()
                return None
        return json.loads(payload_json)

    def remaining_ttl(self, key: str) -> float:
        """Return remaining TTL in seconds for an unexpired key, else 0.0."""
        now = float(self._clock())
        with self._connect() as conn:
            row = conn.execute(
                "SELECT expires_at FROM cache_entries WHERE key = ?",
                (key,),
            ).fetchone()
        if row is None:
            return 0.0
        return max(0.0, float(row[0]) - now)

    def set(self, key: str, payload: Any, ttl_sec: float) -> None:
        """Store JSON-serializable payload with TTL in seconds (must be > 0)."""
        if ttl_sec <= 0:
            self.delete(key)
            return
        now = float(self._clock())
        expires_at = now + float(ttl_sec)
        serialized = json.dumps(payload, ensure_ascii=False)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO cache_entries (key, payload_json, created_at, expires_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    created_at = excluded.created_at,
                    expires_at = excluded.expires_at
                """,
                (key, serialized, now, expires_at),
            )
            conn.commit()

    def delete(self, key: str) -> int:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM cache_entries WHERE key = ?", (key,))
            conn.commit()
            return int(cur.rowcount)

    def invalidate_prefix(self, prefix: str) -> int:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM cache_entries WHERE key LIKE ?", (f"{prefix}%",))
            conn.commit()
            return int(cur.rowcount)

    def prune_expired(self) -> int:
        now = float(self._clock())
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM cache_entries WHERE expires_at <= ?", (now,))
            conn.commit()
            return int(cur.rowcount)
