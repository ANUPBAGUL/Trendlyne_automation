"""Persistent multi-horizon Research Journal (data/journal.db) for thesis calibration."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import config

from tl_tools.core.db import open_db, open_db_ro

DEFAULT_JOURNAL_DB = config.DATA_DIR / "journal.db"


class ResearchJournal:
    """Tracks every analyzed call, user decision, revisit trigger, and multi-horizon review."""

    def __init__(self, db_path: Path | str | None = None, *, ensure_schema: bool = True) -> None:
        self.db_path = Path(db_path) if db_path is not None else DEFAULT_JOURNAL_DB
        if ensure_schema:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self._ensure_schema()

    def _connect(self):
        return open_db(self.db_path)

    def _connect_ro(self):
        return open_db_ro(self.db_path)

    def _ensure_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS journal_entries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    thread_id TEXT NOT NULL,
                    run_date TEXT NOT NULL,
                    ticker TEXT NOT NULL,
                    stock_name TEXT DEFAULT '',
                    sector TEXT DEFAULT '',
                    is_bfsi INTEGER DEFAULT 0,
                    track TEXT DEFAULT 'long_term',
                    regime TEXT DEFAULT 'NEUTRAL',
                    ltp_at_call REAL,
                    quality_grade TEXT DEFAULT '',
                    entry_timing TEXT DEFAULT '',
                    conviction_score INTEGER,
                    action TEXT NOT NULL,
                    thesis TEXT DEFAULT '',
                    biggest_risk TEXT DEFAULT '',
                    revisit_trigger TEXT DEFAULT '',
                    trigger_rule_json TEXT DEFAULT '',
                    critic_verdict TEXT DEFAULT '',
                    critic_is_value_trap INTEGER DEFAULT 0,
                    user_decision TEXT DEFAULT 'pending'
                )
                """
            )
            cols = {r[1] for r in conn.execute("PRAGMA table_info(journal_entries)").fetchall()}
            extra_cols = {
                "trigger_rule_json": "TEXT DEFAULT ''",
                "screener": "TEXT DEFAULT ''",
                "entry_zone": "TEXT DEFAULT ''",
                "invalidation_price": "REAL",
                "target_price": "REAL",
                "risk_pct": "REAL",
                "reward_pct": "REAL",
                "rr_ratio": "REAL",
                "quant_score": "INTEGER",
                "quant_action": "TEXT DEFAULT ''",
                "size_tier": "TEXT DEFAULT ''",
                "suggested_weight_pct": "REAL",
                "llm_action": "TEXT DEFAULT ''",
                "verifier_downgraded": "INTEGER DEFAULT 0",
                "gate_reasons_json": "TEXT DEFAULT '[]'",
                "red_flags_json": "TEXT DEFAULT '[]'",
                "lens_tags_json": "TEXT DEFAULT '[]'",
                "scorecard_json": "TEXT DEFAULT '{}'",
                "evidence_confidence": "TEXT DEFAULT ''",
                "thesis_id": "TEXT DEFAULT ''",
                "ev_return_pct": "REAL",
                "ev_excess_pct": "REAL",
                "ev_confidence": "TEXT DEFAULT ''",
                "ev_per_unit_risk": "REAL",
                "sizing_model": "TEXT DEFAULT ''",
                "valuation_json": "TEXT DEFAULT '{}'",
                "forensics_json": "TEXT DEFAULT '{}'",
            }
            for col_name, col_def in extra_cols.items():
                if col_name not in cols:
                    conn.execute(f"ALTER TABLE journal_entries ADD COLUMN {col_name} {col_def}")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_journal_thread ON journal_entries(thread_id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_journal_ticker ON journal_entries(ticker)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS scan_quality (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    thread_id TEXT NOT NULL,
                    run_date TEXT NOT NULL,
                    screener TEXT DEFAULT '',
                    regime TEXT DEFAULT 'NEUTRAL',
                    regime_data_quality TEXT DEFAULT 'unknown',
                    missing_signals_count INTEGER DEFAULT 0,
                    eval_count INTEGER DEFAULT 0,
                    ltp_populated_pct REAL DEFAULT 0.0,
                    sector_populated_pct REAL DEFAULT 0.0,
                    trigger_rule_pct REAL DEFAULT 0.0,
                    verifier_flags_count INTEGER DEFAULT 0,
                    critic_downgrades_count INTEGER DEFAULT 0,
                    discipline_warnings_count INTEGER DEFAULT 0,
                    pages_used INTEGER DEFAULT 0,
                    max_pages INTEGER DEFAULT 0,
                    llm_fallback_used INTEGER DEFAULT 0,
                    commander_overridden INTEGER DEFAULT 0,
                    sub_regime TEXT DEFAULT '',
                    playbook_preferred_screener TEXT DEFAULT '',
                    commander_selected_screener TEXT DEFAULT '',
                    llm_calls INTEGER DEFAULT 0,
                    llm_attempts INTEGER DEFAULT 0,
                    llm_retries INTEGER DEFAULT 0,
                    llm_timeouts INTEGER DEFAULT 0,
                    llm_elapsed_ms INTEGER DEFAULT 0,
                    llm_tokens_total INTEGER
                )
                """
            )
            sq_cols = {r[1] for r in conn.execute("PRAGMA table_info(scan_quality)").fetchall()}
            sq_new_cols = {
                "sub_regime": "TEXT DEFAULT ''",
                "playbook_preferred_screener": "TEXT DEFAULT ''",
                "commander_selected_screener": "TEXT DEFAULT ''",
                "llm_calls": "INTEGER DEFAULT 0",
                "llm_attempts": "INTEGER DEFAULT 0",
                "llm_retries": "INTEGER DEFAULT 0",
                "llm_timeouts": "INTEGER DEFAULT 0",
                "llm_elapsed_ms": "INTEGER DEFAULT 0",
                "llm_tokens_total": "INTEGER",
            }
            for col_name, col_def in sq_new_cols.items():
                if col_name not in sq_cols:
                    conn.execute(f"ALTER TABLE scan_quality ADD COLUMN {col_name} {col_def}")
            conn.commit()

    def log_scan_quality(self, record: dict[str, Any]) -> None:
        """Record a compact per-scan research-discipline & data-quality scorecard."""
        now_iso = datetime.now().isoformat(timespec="seconds")
        thread_id = str(record.get("thread_id") or "")
        if not thread_id:
            return
        with self._connect() as conn:
            conn.execute("DELETE FROM scan_quality WHERE thread_id = ?", (thread_id,))
            conn.execute(
                """
                INSERT INTO scan_quality (
                    thread_id, run_date, screener, regime, regime_data_quality,
                    missing_signals_count, eval_count, ltp_populated_pct, sector_populated_pct,
                    trigger_rule_pct, verifier_flags_count, critic_downgrades_count,
                    discipline_warnings_count, pages_used, max_pages, llm_fallback_used,
                    commander_overridden, sub_regime, playbook_preferred_screener,
                    commander_selected_screener, llm_calls, llm_attempts, llm_retries,
                    llm_timeouts, llm_elapsed_ms, llm_tokens_total
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(record.get("thread_id") or ""),
                    str(record.get("run_date") or now_iso),
                    str(record.get("screener") or ""),
                    str(record.get("regime") or "NEUTRAL"),
                    str(record.get("regime_data_quality") or "unknown"),
                    int(record.get("missing_signals_count") or 0),
                    int(record.get("eval_count") or 0),
                    float(record.get("ltp_populated_pct") or 0.0),
                    float(record.get("sector_populated_pct") or 0.0),
                    float(record.get("trigger_rule_pct") or 0.0),
                    int(record.get("verifier_flags_count") or 0),
                    int(record.get("critic_downgrades_count") or 0),
                    int(record.get("discipline_warnings_count") or 0),
                    int(record.get("pages_used") or 0),
                    int(record.get("max_pages") or 0),
                    1 if record.get("llm_fallback_used") else 0,
                    1 if record.get("commander_overridden") else 0,
                    str(record.get("sub_regime") or ""),
                    str(record.get("playbook_preferred_screener") or ""),
                    str(record.get("commander_selected_screener") or ""),
                    int(record.get("llm_calls") or 0),
                    int(record.get("llm_attempts") or 0),
                    int(record.get("llm_retries") or 0),
                    int(record.get("llm_timeouts") or 0),
                    int(record.get("llm_elapsed_ms") or 0),
                    int(record["llm_tokens_total"]) if record.get("llm_tokens_total") is not None else None,
                ),
            )
            conn.commit()

    def list_scan_quality(self, limit: int = 20) -> list[dict[str, Any]]:
        if not self.db_path.is_file():
            return []
        with self._connect_ro() as conn:
            rows = conn.execute(
                "SELECT * FROM scan_quality ORDER BY id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        return [dict(r) for r in rows]

    def log_entries(self, thread_id: str, entries: list[dict[str, Any]]) -> int:
        if not entries:
            return 0
        now_iso = datetime.now().isoformat(timespec="seconds")
        # Deduplicate within one call too: last entry for a normalized ticker wins.
        deduped: dict[str, dict[str, Any]] = {}
        for e in entries:
            deduped[str(e.get("ticker", "")).upper()] = e
        entries = list(deduped.values())
        with self._connect() as conn:
            # Idempotent per (thread_id, ticker): re-persisting a thread (e.g. report-only
            # then resume/approve) replaces that ticker's row instead of duplicating it.
            prev_dates: dict[str, str] = {}
            for ticker in sorted(deduped):
                row = conn.execute(
                    "SELECT run_date FROM journal_entries WHERE thread_id = ? AND ticker = ? ORDER BY id DESC LIMIT 1",
                    (thread_id, ticker),
                ).fetchone()
                if row and row[0]:
                    prev_dates[ticker] = str(row[0])
                conn.execute(
                    "DELETE FROM journal_entries WHERE thread_id = ? AND ticker = ?",
                    (thread_id, ticker),
                )
            def _json_field(val: object, default: str = "[]", max_chars: int = 16000) -> str:
                if val in (None, ""):
                    return default
                if isinstance(val, str):
                    try:
                        val = json.loads(val)
                    except Exception:
                        return default
                if not isinstance(val, (list, dict)):
                    return default

                def _finite(x: object) -> object:
                    if isinstance(x, bool) or x is None:
                        return x
                    if isinstance(x, float):
                        return x if x == x and x not in (float("inf"), float("-inf")) else None
                    if isinstance(x, dict):
                        return {str(k): _finite(v) for k, v in x.items()}
                    if isinstance(x, (list, tuple)):
                        return [_finite(v) for v in x]
                    return x

                try:
                    raw = json.dumps(_finite(val), ensure_ascii=False, allow_nan=False)
                except Exception:
                    return default
                if len(raw) > max_chars:
                    return json.dumps(
                        {"truncated": True, "preview": raw[: max(0, max_chars - 64)]},
                        ensure_ascii=False,
                    )[:max_chars]
                return raw

            for e in entries:
                norm_ticker = str(e.get("ticker", "")).upper()
                conn.execute(
                    """
                    INSERT INTO journal_entries (
                        thread_id, run_date, ticker, stock_name, sector, is_bfsi,
                        track, regime, ltp_at_call, quality_grade, entry_timing,
                        conviction_score, action, thesis, biggest_risk, revisit_trigger,
                        trigger_rule_json, critic_verdict, critic_is_value_trap, user_decision,
                        screener, entry_zone, invalidation_price, target_price, risk_pct,
                        reward_pct, rr_ratio, quant_score, quant_action, size_tier,
                        suggested_weight_pct, llm_action, verifier_downgraded,
                        gate_reasons_json, red_flags_json, lens_tags_json,
                        scorecard_json, evidence_confidence,
                        thesis_id, ev_return_pct, ev_excess_pct, ev_confidence,
                        ev_per_unit_risk, sizing_model, valuation_json, forensics_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        thread_id,
                        str(e.get("run_date") or prev_dates.get(norm_ticker) or now_iso),
                        norm_ticker,
                        str(e.get("stock_name", "")),
                        str(e.get("sector", "")),
                        1 if e.get("is_bfsi") else 0,
                        str(e.get("track", "long_term")),
                        str(e.get("regime", "NEUTRAL")),
                        e.get("ltp_at_call"),
                        str(e.get("quality_grade", "")),
                        str(e.get("entry_timing", "")),
                        e.get("conviction_score"),
                        str(e.get("action", "NO_ACTION")),
                        str(e.get("thesis", "")),
                        str(e.get("biggest_risk", "")),
                        str(e.get("revisit_trigger", "")),
                        str(e.get("trigger_rule_json", "")),
                        str(e.get("critic_verdict", "")),
                        1 if e.get("critic_is_value_trap") else 0,
                        str(e.get("user_decision", "pending")),
                        str(e.get("screener", "")),
                        str(e.get("entry_zone", "")),
                        e.get("invalidation_price"),
                        e.get("target_price"),
                        e.get("risk_pct"),
                        e.get("reward_pct"),
                        e.get("rr_ratio"),
                        e.get("quant_score"),
                        str(e.get("quant_action", "")),
                        str(e.get("size_tier", "")),
                        e.get("suggested_weight_pct"),
                        str(e.get("llm_action", "")),
                        1 if e.get("verifier_downgraded") else 0,
                        _json_field(e.get("gate_reasons"), "[]") if not isinstance(e.get("gate_reasons_json"), str) or not e.get("gate_reasons_json") else str(e.get("gate_reasons_json")),
                        _json_field(e.get("red_flags"), "[]") if not isinstance(e.get("red_flags_json"), str) or not e.get("red_flags_json") else str(e.get("red_flags_json")),
                        _json_field(e.get("lenses") or e.get("lens_tags"), "[]") if not isinstance(e.get("lens_tags_json"), str) or not e.get("lens_tags_json") else str(e.get("lens_tags_json")),
                        _json_field(e.get("scorecard_axes") or e.get("scorecard"), "{}") if not isinstance(e.get("scorecard_json"), str) or not e.get("scorecard_json") else str(e.get("scorecard_json")),
                        str(e.get("evidence_confidence", "")),
                        str(e.get("thesis_id") or ""),
                        e.get("ev_return_pct"),
                        e.get("ev_excess_pct"),
                        str(e.get("ev_confidence") or ""),
                        e.get("ev_per_unit_risk"),
                        str(e.get("sizing_model") or ""),
                        _json_field(e.get("valuation") or {}, "{}") if not isinstance(e.get("valuation_json"), str) or not e.get("valuation_json") else str(e.get("valuation_json")),
                        _json_field(e.get("forensics") or {}, "{}") if not isinstance(e.get("forensics_json"), str) or not e.get("forensics_json") else str(e.get("forensics_json")),
                    ),
                )
            conn.commit()
        return len(entries)

    def record_user_decision(self, thread_id: str, decision: str) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE journal_entries SET user_decision = ? WHERE thread_id = ?",
                (decision, thread_id),
            )
            conn.commit()
            return int(cur.rowcount)

    def get_open_radar_triggers(self, limit: int = 10) -> list[dict[str, Any]]:
        """Return tickers whose LATEST journal verdict is TRACK_WAIT_FOR_ENTRY / VERIFY_GAP with a trigger."""
        if not self.db_path.is_file():
            return []
        with self._connect_ro() as conn:
            rows = conn.execute(
                """
                SELECT j.ticker, j.stock_name, j.track, j.action, j.revisit_trigger, j.trigger_rule_json, j.run_date
                FROM journal_entries j
                INNER JOIN (
                    SELECT UPPER(ticker) AS ut, MAX(id) AS max_id
                    FROM journal_entries
                    GROUP BY UPPER(ticker)
                ) latest ON j.id = latest.max_id
                WHERE j.action IN ('TRACK_WAIT_FOR_ENTRY', 'VERIFY_GAP')
                  AND TRIM(COALESCE(j.revisit_trigger, '')) != ''
                ORDER BY j.id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def list_due_reviews(
        self,
        horizon_days: int = 90,
        as_of: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """Return entries old enough for a 30/90/180/365-day outcome & thesis review."""
        ref = as_of or datetime.now()
        cutoff = (ref - timedelta(days=horizon_days)).isoformat(timespec="seconds")
        if not self.db_path.is_file():
            return []
        with self._connect_ro() as conn:
            rows = conn.execute(
                """
                SELECT * FROM journal_entries
                WHERE run_date <= ?
                ORDER BY run_date ASC
                """,
                (cutoff,),
            ).fetchall()
        return [dict(r) for r in rows]
