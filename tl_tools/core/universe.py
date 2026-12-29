"""Curated Core Universe & Hard-Block Cooldown helpers (read-only, zero LLM/network).

Stops daily 'find something new' churn by:
1. Suppressing repeat live snapshots of tickers recently hit with deterministic hard blocks
   (LOW_LIQUIDITY, ASM_GSM_SURVEILLANCE, FORENSIC_ACCRUAL_RISK, CORP_ACTION_SUSPECT).
2. Extracting a vetted 20-30 business core universe for patient EOD monitoring.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import config

HARD_BLOCK_COOLDOWN_CODES: frozenset[str] = frozenset({
    "LOW_LIQUIDITY",
    "ASM_GSM_SURVEILLANCE",
    "FORENSIC_ACCRUAL_RISK",
    "FORENSIC_DISTRESS_RISK",
    "FORENSIC_GOVERNANCE_RISK",
    "CORP_ACTION_SUSPECT",
})


def _parse_iso_day(raw: Any) -> date | None:
    s = str(raw or "").strip()[:10]
    if not s:
        return None
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def _extract_block_codes(red_flags_json: Any, forensics_json: Any) -> set[str]:
    found: set[str] = set()
    for raw in (red_flags_json,):
        if not raw:
            continue
        try:
            items = json.loads(raw) if isinstance(raw, str) else raw
        except (TypeError, ValueError):
            continue
        if isinstance(items, list):
            for it in items:
                code = str(it.get("code") if isinstance(it, dict) else it or "").strip().upper()
                if code in HARD_BLOCK_COOLDOWN_CODES:
                    found.add(code)
    if forensics_json:
        try:
            fd = json.loads(forensics_json) if isinstance(forensics_json, str) else forensics_json
        except (TypeError, ValueError):
            fd = None
        if isinstance(fd, dict):
            for ff in fd.get("flags") or []:
                if isinstance(ff, dict):
                    code = str(ff.get("code") or "").strip().upper()
                    if code in HARD_BLOCK_COOLDOWN_CODES:
                        found.add(code)
    return found


def get_hard_block_cooldowns(
    db_path: str | Path | None = None,
    *,
    days: int = 14,
    as_of: date | None = None,
) -> dict[str, dict[str, Any]]:
    """Return tickers with active deterministic hard-block cooldowns inside ``days``."""
    fp = Path(db_path) if db_path is not None else (config.DATA_DIR / "journal.db")
    if not fp.is_file():
        return {}
    ref = as_of if as_of is not None else datetime.now().date()
    cutoff = ref - timedelta(days=max(1, int(days)))
    out: dict[str, dict[str, Any]] = {}
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(f"file:{fp}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        cols = {r[1] for r in conn.execute("PRAGMA table_info(journal_entries)").fetchall()}
        if "ticker" not in cols or "run_date" not in cols:
            return {}
        rf_col = "red_flags_json" if "red_flags_json" in cols else "NULL AS red_flags_json"
        for_col = "forensics_json" if "forensics_json" in cols else "NULL AS forensics_json"
        rows = conn.execute(
            f"SELECT ticker, run_date, {rf_col}, {for_col} FROM journal_entries ORDER BY id DESC LIMIT 500"
        ).fetchall()
        for r in rows:
            tk = str(r["ticker"] or "").strip().upper()
            if not tk or tk in out:
                continue
            d = _parse_iso_day(r["run_date"])
            if d is None or d < cutoff or d > ref:
                continue
            codes = _extract_block_codes(r["red_flags_json"], r["forensics_json"])
            if codes:
                out[tk] = {
                    "ticker": tk,
                    "blocked_date": d.isoformat(),
                    "codes": sorted(codes),
                    "cooldown_until": (d + timedelta(days=max(1, int(days)))).isoformat(),
                }
    except sqlite3.Error:
        return {}
    finally:
        if conn is not None:
            conn.close()
    return out


def build_core_universe(
    db_path: str | Path | None = None,
    *,
    max_size: int = 30,
    cooldown_days: int = 14,
    as_of: date | None = None,
) -> list[dict[str, Any]]:
    """Extract a curated watchlist of up to ``max_size`` ownable Grade-A businesses."""
    fp = Path(db_path) if db_path is not None else (config.DATA_DIR / "journal.db")
    if not fp.is_file():
        return []
    cooldowns = get_hard_block_cooldowns(fp, days=cooldown_days, as_of=as_of)
    seen: dict[str, dict[str, Any]] = {}
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(f"file:{fp}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        cols = {r[1] for r in conn.execute("PRAGMA table_info(journal_entries)").fetchall()}
        if "ticker" not in cols:
            return []
        sel = [
            k if k in cols else f"NULL AS {k}"
            for k in (
                "ticker", "stock_name", "sector", "run_date", "quality_grade",
                "quant_score", "conviction_score", "action", "ltp_at_call", "entry_timing",
            )
        ]
        rows = conn.execute(f"SELECT {', '.join(sel)} FROM journal_entries ORDER BY id DESC LIMIT 500").fetchall()
        for r in rows:
            tk = str(r["ticker"] or "").strip().upper()
            if not tk or tk in seen or tk in cooldowns:
                continue
            q_grade = str(r["quality_grade"] or "").strip().upper()
            if q_grade != "A":
                continue
            seen[tk] = {
                "ticker": tk,
                "stock_name": str(r["stock_name"] or ""),
                "sector": str(r["sector"] or ""),
                "last_seen": str(r["run_date"] or "")[:10],
                "quality_grade": q_grade,
                "entry_timing": str(r["entry_timing"] or ""),
                "last_action": str(r["action"] or ""),
                "ltp": r["ltp_at_call"],
                "quant_score": r["quant_score"] or 0,
                "conviction_score": r["conviction_score"] or 0,
            }
    except sqlite3.Error:
        return []
    finally:
        if conn is not None:
            conn.close()
    ranked = sorted(
        seen.values(),
        key=lambda x: (int(x["quant_score"] or 0), int(x["conviction_score"] or 0), x["last_seen"]),
        reverse=True,
    )
    return ranked[: max(1, int(max_size))]
