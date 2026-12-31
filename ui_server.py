"""Local-first Research Desk Story UI Server (FastAPI, strictly loopback 127.0.0.1).

Exposes read-only views over checkpoints.db, journal.db, cache.db, Scout memos,
research_library.json, and staging/approved tools — plus human-gated SSE live scan
runs, HITL approve/decline, Scout execution, and AST+pytest-gated tool promotion.

Security:
  - Binds strictly to 127.0.0.1 (never 0.0.0.0).
  - Never returns .env secret values (only boolean configured flags).
  - Serializes all live Playwright CDP / scan operations behind a single mutex.

Usage:
    python ui_server.py
    python ui_server.py --port 8765
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import math
import os
import queue
import re
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

import pandas as pd
import requests
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from langgraph.checkpoint.sqlite import SqliteSaver
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

import audit_report
import backtest_lab
import bench_tracker
import config
import event_radar
import graph
import journal_review
import platform_scout
import single_stock_research
import thesis_review
import tools
from tl_tools.approved import nse_announcements, stock_section, upstox_data
from tl_tools.loader import discover_approved_plugins, load_tool_usage_stats
from tl_tools.core import benchmark as benchmark_mod
from tl_tools.core import pool_calibration as pool_calibration_mod
from tl_tools.core import portfolio as portfolio_mod
from tl_tools.core import portfolio_analytics
from tl_tools.core import thesis_calibration as thesis_calibration_mod
from tl_tools.core import validation as validation_mod
from tl_tools.core.cache import TTLCache
from tl_tools.core.db import open_db, open_db_ro
from tl_tools.core.journal import ResearchJournal
from tool_promoter import APPROVED_DIR, STAGING_DIR, list_staged_tools, promote_staged_tool, validate_staged_tool

UI_DIR = config.BASE_DIR / "ui"
CACHE_DB = config.DATA_DIR / "cache.db"
JOURNAL_DB = config.DATA_DIR / "journal.db"
SPECS_DIR = config.DATA_DIR / "screener_specs"
SCOUT_MEMOS_DIR = config.DATA_DIR / "scout_memos"
BACKLOG_PATH = config.DATA_DIR / "curiosity_backlog.json"
RESEARCH_LIBRARY_PATH = config.DATA_DIR / "research_library.json"
REVIEWS_JSON_PATH = config.DATA_DIR / "journal_reviews.json"
CALIBRATION_PATH = config.DATA_DIR / "calibration.json"
PROPOSALS_PATH = config.DATA_DIR / "calibration_proposals.json"

logger = logging.getLogger(__name__)
_RUN_LOCK = threading.Lock()
_THESIS_WRITE_LOCK = threading.Lock()
_PORTFOLIO_WRITE_LOCK = threading.Lock()
_CALIBRATION_WRITE_LOCK = threading.Lock()
_ACTIVE_STREAMS: dict[str, dict[str, Any]] = {}
_STREAM_RETENTION_SEC = 30 * 60


def _prune_active_streams(now: float | None = None) -> None:
    """Evict finished SSE stream queues older than 30 minutes to prevent unbounded growth."""
    ref = time.time() if now is None else now
    expired = [
        tid
        for tid, slot in _ACTIVE_STREAMS.items()
        if slot.get("status") == "finished" and (ref - float(slot.get("finished_at") or slot.get("started_at") or 0)) > _STREAM_RETENTION_SEC
    ]
    for tid in expired:
        _ACTIVE_STREAMS.pop(tid, None)


class StartRunRequest(BaseModel):
    goal: str = Field(default="Find strong long-term compounders and swing breakouts", min_length=3, max_length=240)
    dry_run: bool = True
    report_only: bool = True
    horizon: Literal["auto", "swing_1w", "positional_1m", "long_term"] = "auto"
    screener_override: str | None = None
    allow_retry: bool = False
    max_page_loads: int = Field(default=18, ge=4, le=25)
    confirm: bool = False

    @field_validator("screener_override")
    @classmethod
    def _valid_screener_override(cls, value: str | None) -> str | None:
        if value is None or not str(value).strip():
            return None
        if value not in config.SCREENERS:
            raise ValueError(f"Unknown screener_override: {value}")
        return value


class FullAnalysisRequest(BaseModel):
    goal: str = Field(
        default="Find durable, reasonably valued Indian equities suited to the current market regime and selected horizon",
        min_length=3,
        max_length=240,
    )
    horizon: Literal["auto", "swing_1w", "positional_1m", "long_term"] = "auto"
    allow_retry: bool = False
    max_page_loads: int = Field(default=18, ge=4, le=25)
    confirm: bool = False


class DecisionRequest(BaseModel):
    decision: Literal["approve", "decline"]
    confirm: bool = False


class ConfirmRequest(BaseModel):
    confirm: bool = False


class SandboxProbeRequest(BaseModel):
    ticker: str = Field(min_length=1, max_length=24)
    bse_code: str | None = None
    confirm: bool = False
    mode: Literal[
        "filings",
        "upstox",
        "snapshot",
        "buy_sell_zone",
        "shareholding",
        "monthly_mf",
        "financials",
        "deals",
        "research_reports",
        "corporate_actions",
        "delivery",
        "consensus",
        "insider_sast",
    ] = "filings"

    @field_validator("ticker")
    @classmethod
    def _clean_ticker(cls, value: str) -> str:
        raw = str(value or "").strip().upper()
        if not raw or len(raw) > 24 or re.fullmatch(r"[A-Z0-9._-]+", raw) is None:
            raise ValueError("Ticker must contain only A-Z, 0-9, '.', '_' or '-' (1-24 chars).")
        return raw


class ScoutRunRequest(BaseModel):
    offline: bool = False
    dynamic: bool = True
    stage_top: int = Field(default=0, ge=0, le=2)
    confirm: bool = False


class PromoteRequest(BaseModel):
    confirm: bool = False


class BacktestRunRequest(BaseModel):
    screener_key: str = Field(min_length=1, max_length=64)
    freq: Literal["12M", "6M", "3M", "1M", "1W"] = "12M"
    group: Literal["NSE", "ALL", "NIFTY500", "NIFTY50", "LARGECAP", "MIDCAP", "SMALLCAP", "MICROCAP"] = "MIDCAP"
    confirm: bool = False


class EventRadarRunRequest(BaseModel):
    max_stocks: int = Field(default=25, ge=5, le=60)
    confirm: bool = False


class AuditRunRequest(BaseModel):
    tickers: str = Field(default="", max_length=240)
    max_stocks: int = Field(default=4, ge=1, le=8)
    confirm: bool = False


class BenchActionRequest(BaseModel):
    action: Literal["buy", "sell", "archive", "reactivate", "mark_audited", "note", "trim", "ack", "override", "clear_corp_action"]
    price: float | None = Field(default=None, gt=0, le=1_000_000_000, allow_inf_nan=False)
    entry_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    horizon: Literal["swing_1w", "positional_1m", "long_term"] | None = None
    note: str = Field(default="", max_length=240)
    qty: float | None = Field(default=None, ge=1e-6, le=1e12, allow_inf_nan=False)
    trim_pct: float | None = Field(default=None, gt=0, le=100, allow_inf_nan=False)
    rule_key: str = Field(default="", max_length=64)
    detail_key: str = Field(default="", max_length=120)
    thesis_status: Literal[
        "DRAFT", "ACTIVE", "ON_TRACK", "WATCH", "TRIM", "EXIT",
        "THESIS_BROKEN", "TIME_STOP", "ROTATE", "ARCHIVED",
    ] | None = None
    track_mode: Literal["real", "paper"] | None = None
    fees_inr: float | None = Field(default=None, ge=0, le=1e9, allow_inf_nan=False)
    benchmark_entry_px: float | None = Field(default=None, gt=0, le=1e9, allow_inf_nan=False)
    dedupe_key: str = Field(default="", max_length=120)
    confirm: bool = False

    @field_validator("entry_date")
    @classmethod
    def _valid_entry_date(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            date.fromisoformat(value)
        except ValueError as exc:
            raise ValueError("entry_date must be a valid YYYY-MM-DD date") from exc
        return value


class BenchCheckRequest(BaseModel):
    send_telegram: bool = False
    confirm: bool = False


class ThesisActionRequest(BaseModel):
    action: Literal["ack", "override_status", "note", "create_from_eval"]
    confirm: bool = False
    note: str = Field(default="", max_length=240)
    status: Literal[
        "DRAFT", "ACTIVE", "ON_TRACK", "WATCH", "TRIM", "EXIT",
        "THESIS_BROKEN", "TIME_STOP", "ROTATE", "ARCHIVED",
    ] | None = None
    rule_key: str = Field(default="", max_length=64)
    detail_key: str = Field(default="", max_length=120)
    ticker: str | None = Field(default=None, pattern=r"^[A-Za-z0-9._-]{1,24}$")
    thesis_payload: dict[str, Any] | None = None


class SingleResearchRequest(BaseModel):
    horizon: Literal["long_term", "positional_1m", "swing_1w"] = "long_term"
    use_llm: bool = True
    confirm: bool = False


app = FastAPI(title="Trendlyne Research Desk", docs_url=None, redoc_url=None)
if UI_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=str(UI_DIR)), name="static")


_LOOPBACK_NETLOC_RE = re.compile(r"^(?:localhost|127\.0\.0\.1|\[::1\])(?::(\d{1,5}))?$", re.I)


def _is_loopback_netloc(netloc: str) -> bool:
    m = _LOOPBACK_NETLOC_RE.fullmatch((netloc or "").strip())
    if not m:
        return False
    if m.group(1) is not None and not (1 <= int(m.group(1)) <= 65535):
        return False
    return True


_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; "
        "base-uri 'self'; form-action 'self'"
    ),
}


def _json_response_with_security_headers(status_code: int, content: dict[str, Any]) -> JSONResponse:
    response = JSONResponse(status_code=status_code, content=content)
    for key, val in _SECURITY_HEADERS.items():
        response.headers[key] = val
    return response


@app.middleware("http")
async def _loopback_origin_guard(request: Request, call_next):
    """Block non-loopback Host headers (DNS rebinding) and cross-site browser mutations."""
    host_header = request.headers.get("host", "").strip()
    if not _is_loopback_netloc(host_header):
        return _json_response_with_security_headers(403, {"detail": "Non-loopback Host header blocked."})

    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        origin = request.headers.get("origin", "").strip()
        if origin:
            if any(ch in origin for ch in (",", " ", "\t", "\r", "\n", "@", "#")):
                return _json_response_with_security_headers(403, {"detail": "Malformed Origin header blocked."})
            try:
                parsed = urlparse(origin)
                origin_ok = (
                    parsed.scheme in ("http", "https")
                    and bool(parsed.netloc)
                    and _is_loopback_netloc(parsed.netloc)
                )
            except ValueError:
                origin_ok = False
            if not origin_ok:
                return _json_response_with_security_headers(403, {"detail": "Cross-origin mutation blocked."})
        fetch_site = request.headers.get("sec-fetch-site", "").strip().lower()
        if fetch_site and fetch_site not in ("same-origin", "none"):
            return _json_response_with_security_headers(403, {"detail": "Cross-site mutation blocked."})

    response = await call_next(request)
    path = request.url.path
    if path == "/" or path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store"
    elif path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-store")
    for key, val in _SECURITY_HEADERS.items():
        response.headers.setdefault(key, val)
    return response


def _check_cdp_status() -> dict[str, Any]:
    try:
        r = requests.get(f"{config.CDP_URL}/json/version", timeout=1.2)
        if r.status_code == 200:
            data = r.json()
            return {"online": True, "browser": str(data.get("Browser", "Chrome"))}
    except Exception:
        pass
    return {"online": False, "browser": ""}


def _open_checkpoints():
    conn = sqlite3.connect(str(config.CHECKPOINTS_DB), check_same_thread=False)
    return conn, SqliteSaver(conn)


def _list_export_csvs_newest() -> list[Path]:
    """Return exported screener CSVs sorted by actual modification time (newest first)."""
    if not config.EXPORTS_DIR.is_dir():
        return []
    files = list(config.EXPORTS_DIR.glob("*.csv"))
    return sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)


def _check_sqlite_health(db_path: Path, table: str) -> dict[str, Any]:
    if not db_path.is_file():
        return {"ok": False, "exists": False, "count": 0, "error": f"{db_path.name} missing"}
    try:
        with open_db(db_path, timeout=5.0, row_factory=False) as conn:
            tbl = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).fetchone()
            if not tbl:
                return {"ok": False, "exists": True, "count": 0, "error": f"Table '{table}' missing in {db_path.name}"}
            cnt = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        return {"ok": True, "exists": True, "count": cnt, "error": ""}
    except Exception as exc:
        logger.warning("DB health check failed for %s: %s", db_path, exc)
        return {"ok": False, "exists": True, "count": 0, "error": f"{type(exc).__name__}: {exc}"}


def _probe_upstox_health() -> dict[str, Any]:
    """Honest non-network Upstox status: env presence + latest cached bar date (never burns API quota)."""
    configured = bool(os.getenv("UPSTOX_ACCESS_TOKEN", "").strip())
    if not configured:
        return {"configured": False, "status": "missing", "latest_bar_date": "", "cache_age_hours": None}
    if not CACHE_DB.is_file():
        return {"configured": True, "status": "set_unverified", "latest_bar_date": "", "cache_age_hours": None}
    try:
        with open_db(CACHE_DB, timeout=5.0, row_factory=False) as conn:
            row = conn.execute(
                "SELECT created_at, payload_json FROM cache_entries "
                "WHERE key LIKE 'upstox:daily:%' ORDER BY created_at DESC LIMIT 1"
            ).fetchone()
        if not row:
            return {"configured": True, "status": "set_unverified", "latest_bar_date": "", "cache_age_hours": None}
        created_at, payload_json = row
        age_h = round(max(0.0, (time.time() - float(created_at)) / 3600.0), 1) if created_at else None
        latest_bar = ""
        try:
            loaded = json.loads(payload_json)
            candles = loaded if isinstance(loaded, list) else (loaded.get("candles") or [])
            if candles and isinstance(candles[-1], dict):
                latest_bar = str(candles[-1].get("date") or candles[-1].get("timestamp") or "")[:10]
        except Exception:
            pass
        status = "cached_stale" if (age_h is not None and age_h > 48.0) else "cached_ok"
        return {"configured": True, "status": status, "latest_bar_date": latest_bar, "cache_age_hours": age_h}
    except Exception as exc:
        logger.warning("Upstox cache health probe failed: %s", exc)
        return {"configured": True, "status": "error", "latest_bar_date": "", "cache_age_hours": None, "error": str(exc)}


def _is_approved_module_wired(mod_name: str) -> bool:
    """Check whether top-level runtime entry points actually import `tl_tools.approved.<mod_name>`."""
    pat = re.compile(
        rf"\b(?:"
        rf"from\s+tl_tools\.approved\s+import\s+[^#\n]*\b{re.escape(mod_name)}\b"
        rf"|from\s+tl_tools\.approved\.{re.escape(mod_name)}\s+import\b"
        rf"|import\s+tl_tools\.approved\.{re.escape(mod_name)}\b"
        rf")"
    )
    for script in ("graph.py", "bench_tracker.py", "single_stock_research.py", "platform_scout.py", "event_radar.py", "audit_report.py", "tools.py", "ui_server.py"):
        fp = config.BASE_DIR / script
        if not fp.is_file():
            continue
        try:
            txt = fp.read_text(encoding="utf-8", errors="ignore")
            if pat.search(txt):
                return True
        except Exception:
            continue
    return False


def _list_thread_ids() -> list[str]:
    if not config.CHECKPOINTS_DB.is_file():
        return []
    try:
        with open_db(config.CHECKPOINTS_DB, row_factory=False) as conn:
            rows = conn.execute("SELECT DISTINCT thread_id FROM checkpoints").fetchall()
        return sorted((str(r[0]) for r in rows), reverse=True)
    except Exception as exc:
        logger.warning("Failed to list checkpoints thread_ids: %s", exc)
        return []


def _safe_json(obj: Any) -> Any:
    """Convert any LangGraph/datetime/non-JSON/non-finite values safely."""
    def _finite(x: Any) -> Any:
        if isinstance(x, bool) or x is None:
            return x
        if isinstance(x, float):
            return x if math.isfinite(x) else None
        if isinstance(x, dict):
            return {str(k): _finite(v) for k, v in x.items()}
        if isinstance(x, (list, tuple)):
            return [_finite(v) for v in x]
        return x

    try:
        return json.loads(json.dumps(_finite(obj), default=str, ensure_ascii=False, allow_nan=False))
    except Exception:
        return str(obj)


def _read_cache_key(key: str) -> dict[str, Any] | None:
    if not CACHE_DB.is_file():
        return None
    try:
        with open_db_ro(CACHE_DB, row_factory=False) as conn:
            row = conn.execute("SELECT payload_json FROM cache_entries WHERE key = ?", (key,)).fetchone()
        if not row:
            return None
        return json.loads(row[0])
    except Exception as exc:
        logger.warning("Failed to read cache key %s: %s", key, exc)
        return None


def _build_story_from_history(thread_id: str, tuples: list[Any], final_state: Any) -> dict[str, Any]:
    """Reconstruct an honest, step-by-step Story timeline from real LangGraph checkpoints."""
    ordered = list(reversed(tuples))
    events: list[dict[str, Any]] = []
    seen_log_count = 0
    seen_eval_sig: set[str] = set()
    last_attempt = 0

    for idx, tup in enumerate(ordered):
        cv = tup.checkpoint.get("channel_values", {}) or {}
        ts = str(tup.checkpoint.get("ts") or "")
        attempt = int(cv.get("attempt") or 1)
        logs = list(cv.get("execution_logs") or [])
        new_logs = logs[seen_log_count:] if len(logs) > seen_log_count else []
        seen_log_count = max(seen_log_count, len(logs))

        if attempt > last_attempt and last_attempt > 0:
            events.append({
                "id": f"pass_{attempt}_{idx}",
                "kind": "divider",
                "speaker": "Router",
                "role": "router",
                "pass_num": attempt,
                "title": f"Pass {attempt} Opened — {cv.get('selected_screener', 'backup_value')}",
                "message": "Pass 1 yielded fewer than 2 high-conviction picks with page budget remaining, so the pipeline opened a backup pass.",
                "badges": [f"Attempt {attempt}", f"Budget {cv.get('page_loads_used', 0)}/{cv.get('max_page_loads', 18)}"],
                "timestamp": ts,
            })
        last_attempt = max(last_attempt, attempt)

        for lg in new_logs:
            if lg.startswith("[market_pulse]"):
                pulse = cv.get("market_pulse") or {}
                regime = cv.get("market_regime") or {}
                events.append({
                    "id": f"mp_{len(events)}",
                    "kind": "bubble",
                    "speaker": "Market Desk",
                    "role": "market",
                    "pass_num": attempt,
                    "title": "Market Pulse & Tape Check",
                    "message": lg.replace("[market_pulse] ", ""),
                    "badges": [str(regime.get("stance") or "UNKNOWN"), f"Score {regime.get('score', '?')}"],
                    "evidence_packet": _safe_json({"market_pulse": pulse, "market_regime": regime}),
                    "timestamp": ts,
                })
            elif lg.startswith("[regime]"):
                regime = cv.get("market_regime") or {}
                reasons = regime.get("reasons") or []
                stance = str(regime.get("stance") or "UNKNOWN")
                tape_1d = str(regime.get("tape_1d") or "unknown")
                struct = str(regime.get("structural_trend") or "unknown")
                events.append({
                    "id": f"reg_{len(events)}",
                    "kind": "bubble",
                    "speaker": "Regime Engine",
                    "role": "rules",
                    "pass_num": attempt,
                    "title": f"Regime Classified: {stance}",
                    "message": " | ".join(reasons) if reasons else lg.replace("[regime] ", ""),
                    "badges": ["0 tokens", stance, f"tape_1d: {tape_1d}", f"structural: {struct}"],
                    "evidence_packet": _safe_json(regime),
                    "timestamp": ts,
                })
            elif lg.startswith(("[sentiment]", "[global_macro]", "[asm_gsm]", "[events_cal]", "[market_events]", "[plugins]")):
                tag_map = {
                    "[sentiment]": ("Sentiment", "market", "0 Trendlyne pages"),
                    "[global_macro]": ("Global Macro", "market", "Yahoo Finance JSON"),
                    "[asm_gsm]": ("ASM/GSM Guard", "verifier", "24h TTL"),
                    "[events_cal]": ("NSE Events Cal", "filings", "0 Trendlyne pages"),
                    "[market_events]": ("Market Events", "filings", "TTL cached"),
                    "[plugins]": ("Approved Plugins", "screener", "SIGNATURE_COLUMNS"),
                }
                prefix = next(p for p in tag_map if lg.startswith(p))
                spk, role, b_label = tag_map[prefix]
                events.append({
                    "id": f"ctx_{len(events)}",
                    "kind": "note",
                    "speaker": spk,
                    "role": role,
                    "pass_num": attempt,
                    "title": spk,
                    "message": re.sub(r"^\[[^\]]+\]\s*", "", lg),
                    "badges": [b_label],
                    "timestamp": ts,
                })
            elif lg.startswith("[commander]"):
                events.append({
                    "id": f"cmd_{len(events)}",
                    "kind": "bubble",
                    "speaker": "Commander",
                    "role": "commander",
                    "pass_num": attempt,
                    "title": f"Research Plan → {cv.get('selected_screener', '?')}",
                    "message": str(cv.get("plan_summary") or lg.replace("[commander] ", "")),
                    "badges": [
                        config.MODELS["commander"],
                        f"preset: {cv.get('rank_preset', 'quality')}",
                    ],
                    "evidence_packet": _safe_json({
                        "selected_screener": cv.get("selected_screener"),
                        "rank_preset": cv.get("rank_preset"),
                        "active_filters": cv.get("active_filters"),
                        "plan_summary": cv.get("plan_summary"),
                    }),
                    "timestamp": ts,
                })
            elif lg.startswith("[screener]"):
                applied = cv.get("applied_filters") or {}
                skipped = cv.get("skipped_filters") or []
                diff = cv.get("scan_diff_summary") or {}
                cands = cv.get("filtered_candidates") or []
                badges = [f"{len(cands)} candidates", f"{len(applied)} filters applied"]
                if skipped:
                    badges.append(f"skipped: {', '.join(skipped)}")
                if diff:
                    new_cnt = (diff.get("counts") or {}).get("NEW", diff.get("new", 0))
                    badges.append(f"NEW={new_cnt}")
                events.append({
                    "id": f"scr_{len(events)}",
                    "kind": "bubble",
                    "speaker": "Screener Desk",
                    "role": "screener",
                    "pass_num": attempt,
                    "title": f"CSV Export & pandas Filter ({cv.get('selected_screener', '?')})",
                    "message": lg.replace("[screener] ", ""),
                    "badges": badges,
                    "evidence_packet": _safe_json({
                        "applied_filters": applied,
                        "skipped_filters": skipped,
                        "scan_diff": {k: v for k, v in diff.items() if k != "rows"},
                        "top_candidates": cands[:10],
                    }),
                    "timestamp": ts,
                })
            elif lg.startswith("[researcher]"):
                snaps = cv.get("deep_snapshots") or []
                events.append({
                    "id": f"res_{len(events)}",
                    "kind": "bubble",
                    "speaker": "Field Researcher",
                    "role": "researcher",
                    "pass_num": attempt,
                    "title": f"Collected {len(snaps)} Stock Evidence Bundles",
                    "message": lg.replace("[researcher] ", ""),
                    "badges": [
                        f"Budget {cv.get('page_loads_used', 0)}/{cv.get('max_page_loads', 18)}",
                        "Chrome CDP + Upstox + Filings",
                    ],
                    "evidence_packet": _safe_json(snaps),
                    "timestamp": ts,
                })
            elif lg.startswith("[upstox]") or lg.startswith("[filings]") or lg.startswith("[stock_section]"):
                role = "upstox" if lg.startswith("[upstox]") else ("filings" if lg.startswith("[filings]") else "researcher")
                spk = "Upstox V3" if role == "upstox" else ("BSE/NSE Filings" if role == "filings" else "Trendlyne Tabs")
                events.append({
                    "id": f"enr_{len(events)}",
                    "kind": "note",
                    "speaker": spk,
                    "role": role,
                    "pass_num": attempt,
                    "title": spk,
                    "message": re.sub(r"^\[[^\]]+\]\s*", "", lg),
                    "badges": ["0 Trendlyne pages" if role != "researcher" else "TTL cached"],
                    "timestamp": ts,
                })
            elif lg.startswith("[critic]"):
                reviews = cv.get("critic_reviews") or []
                events.append({
                    "id": f"crt_{len(events)}",
                    "kind": "bubble",
                    "speaker": "Red-Team Critic",
                    "role": "critic",
                    "pass_num": attempt,
                    "title": "Independent Red-Team Review",
                    "message": lg.replace("[critic] ", ""),
                    "badges": [config.MODELS["critic"], f"{len(reviews)} reviewed"],
                    "evidence_packet": _safe_json(reviews),
                    "timestamp": ts,
                })
            elif lg.startswith("[verifier]") or lg.startswith("[AUTH_PAUSED]") or lg.startswith("[REPORT_ONLY]") or lg.startswith("[executor]"):
                events.append({
                    "id": f"sys_{len(events)}",
                    "kind": "guard" if lg.startswith("[verifier]") else "note",
                    "speaker": "Fact-Checker" if lg.startswith("[verifier]") else "Pipeline Gate",
                    "role": "verifier" if lg.startswith("[verifier]") else "system",
                    "pass_num": attempt,
                    "title": "Zero-Token Guard" if lg.startswith("[verifier]") else "Status",
                    "message": re.sub(r"^\[[^\]]+\]\s*", "", lg),
                    "badges": ["0 tokens"] if lg.startswith("[verifier]") else [],
                    "timestamp": ts,
                })

        # Emit Analyst stock debate cards once per (attempt, ticker)
        evals = cv.get("evaluations") or []
        ver_by_t = {str(v.get("ticker", "")).upper(): v for v in (cv.get("verification_results") or [])}
        crit_by_t = {str(c.get("ticker", "")).upper(): c for c in (cv.get("critic_reviews") or [])}
        bundle_by_t = {str(b.get("ticker", "")).upper(): b for b in (cv.get("evidence_bundles") or [])}
        for ev in evals:
            t = str(ev.get("ticker", "")).upper()
            # Deduplicate unchanged evaluations re-emitted in merged Pass 2 checkpoints
            sig = f"{t}:{ev.get('recommended_action')}:{ev.get('conviction_score')}"
            if not t or sig in seen_eval_sig:
                continue
            seen_eval_sig.add(sig)
            events.append({
                "id": f"ev_{attempt}_{t}",
                "kind": "stock_card",
                "speaker": "Analyst",
                "role": "analyst",
                "pass_num": attempt,
                "ticker": t,
                "title": f"{t} — {ev.get('conviction_score', '?')}/10",
                "message": str(ev.get("one_line_verdict") or ""),
                "evaluation": _safe_json(ev),
                "critic": _safe_json(crit_by_t.get(t)),
                "verification": _safe_json(ver_by_t.get(t)),
                "evidence_packet": _safe_json(bundle_by_t.get(t)),
                "timestamp": ts,
            })

    cv_final = final_state.values if final_state else {}
    next_nodes = tuple(final_state.next) if final_state else ()
    paused_at_exec = "executor" in next_nodes
    mp_final = cv_final.get("market_pulse") or {}
    mp_date = str(mp_final.get("captured_at") or "")[:10]
    eod_date = str(mp_final.get("broad_indices_as_of") or "")[:10]

    # Enrich each evaluation with real LTP from candidates/snapshots (exact same priority as journal)
    cands_src = cv_final.get("all_candidates") or cv_final.get("filtered_candidates") or []
    snaps_src = cv_final.get("all_snapshots") or cv_final.get("deep_snapshots") or []
    cands_by_t = {
        str(r.get("ticker", "")).strip().upper(): r
        for r in cands_src
        if isinstance(r, dict) and str(r.get("ticker", "")).strip()
    }
    snaps_by_t = {
        str(s.get("ticker", "")).strip().upper(): s
        for s in snaps_src
        if isinstance(s, dict) and str(s.get("ticker", "")).strip()
    }
    evals_enriched: list[dict[str, Any]] = []
    for raw_ev in (cv_final.get("evaluations") or []):
        ev_d = dict(raw_ev)
        tk = str(ev_d.get("ticker", "")).strip().upper()
        row_c = cands_by_t.get(tk, {})
        snap_c = snaps_by_t.get(tk, {})
        if ev_d.get("ltp") is None:
            ltp_val = (
                row_c.get("LTP")
                or row_c.get("Current Price")
                or row_c.get("Last Price")
                or row_c.get("Close")
                or row_c.get("CMP")
                or snap_c.get("ltp")
                or (snap_c.get("upstox_tech") or {}).get("ltp")
                or (snap_c.get("upstox") or {}).get("latest_close")
            )
            if ltp_val is not None:
                ev_d["ltp"] = ltp_val
        evals_enriched.append(ev_d)

    # Action bucket breakdown (distinguishes real Buy calls from Wait-for-Entry Radar & Skips)
    action_counts = {"buy": 0, "radar": 0, "alert": 0, "skip": 0}
    falling_n = 0
    size_none_n = 0
    for ev_d in evals_enriched:
        act = str(ev_d.get("recommended_action") or "").upper()
        if act in ("PRIORITY_WATCHLIST", "ADD_TO_WATCHLIST"):
            action_counts["buy"] += 1
        elif act == "TRACK_WAIT_FOR_ENTRY":
            action_counts["radar"] += 1
        elif act == "ALERT_ONLY":
            action_counts["alert"] += 1
        else:
            action_counts["skip"] += 1
        if str(ev_d.get("entry_timing") or "").upper() == "FALLING_KNIFE":
            falling_n += 1
        if str(ev_d.get("size_tier") or "").upper() == "NONE":
            size_none_n += 1

    router_note = ""
    for lg in (cv_final.get("execution_logs") or []):
        if str(lg).startswith("[router]"):
            router_note = re.sub(r"^\[router\]\s*", "", str(lg))

    pb_pref = str(cv_final.get("playbook_preferred_screener") or "")
    cmd_sel = str(cv_final.get("commander_selected_screener") or "")
    sq_row: dict[str, Any] | None = None
    bench_snapshot: list[dict[str, Any]] = []
    if JOURNAL_DB.is_file():
        try:
            with open_db(JOURNAL_DB) as jconn:
                r_sq = jconn.execute(
                    "SELECT * FROM scan_quality WHERE thread_id=? ORDER BY id DESC LIMIT 1",
                    (thread_id,),
                ).fetchone()
                if r_sq:
                    sq_row = dict(r_sq)
                    pb_pref = pb_pref or str(sq_row.get("playbook_preferred_screener") or "")
                    cmd_sel = cmd_sel or str(sq_row.get("commander_selected_screener") or "")
                b_rows = jconn.execute(
                    "SELECT ticker, bench_state, source_action, last_eod_date, last_ltp, dma_50, rsi_14, vol_ratio_20d, revisit_trigger, flags_json "
                    "FROM tracked_positions ORDER BY updated_at DESC LIMIT 8"
                ).fetchall()
                bench_snapshot = [dict(x) for x in b_rows]
        except Exception as exc:
            logger.warning("Failed reading scan_quality/bench for story %s: %s", thread_id, exc)

    pf_configured = False
    try:
        pf_configured = bool(portfolio_mod.load_portfolio().get("configured"))
    except Exception:
        pf_configured = False

    reg_final = cv_final.get("market_regime") or {}
    sub_reg = str(reg_final.get("sub_regime") or reg_final.get("stance") or "UNKNOWN")
    total_ev = len(evals_enriched)
    if total_ev == 0:
        takeaway = "No candidates cleared the screener filters in this run — stay in cash."
    elif action_counts["buy"] == 0:
        bits = [f"0 buy signals under {sub_reg}"]
        if action_counts["radar"]:
            bits.append(f"{action_counts['radar']} Wait-for-Entry Radar")
        if falling_n:
            bits.append(f"{falling_n}/{total_ev} FALLING_KNIFE")
        if size_none_n:
            bits.append(f"{size_none_n}/{total_ev} Size: NONE")
        takeaway = " · ".join(bits) + ". Best action: stay in cash and wait for reclaim triggers."
    else:
        takeaway = (
            f"{action_counts['buy']} buy candidate(s) cleared hard gates under {sub_reg}"
            f" ({action_counts['radar']} Radar, {action_counts['skip']} Skip/Verify)."
            + (f" Caution: {falling_n} FALLING_KNIFE flagged." if falling_n else "")
        )

    return {
        "thread_id": thread_id,
        "user_goal": cv_final.get("user_goal", ""),
        "selected_screener": cv_final.get("selected_screener", ""),
        "playbook_preferred_screener": pb_pref,
        "commander_selected_screener": cmd_sel,
        "attempt": int(cv_final.get("attempt") or 1),
        "market_regime": _safe_json(reg_final),
        "market_pulse_date": mp_date,
        "upstox_eod_date": eod_date,
        "page_loads_used": int(cv_final.get("page_loads_used") or 0),
        "max_page_loads": int(cv_final.get("max_page_loads") or config.LIMITS.get("max_page_loads", 18)),
        "applied_filters": _safe_json(cv_final.get("applied_filters") or {}),
        "skipped_filters": _safe_json(cv_final.get("skipped_filters") or []),
        "data_gaps": _safe_json(cv_final.get("data_gaps") or []),
        "evaluations": _safe_json(evals_enriched),
        "action_counts": action_counts,
        "executive_takeaway": takeaway,
        "router_note": router_note,
        "portfolio_configured": pf_configured,
        "scan_quality": _safe_json(sq_row),
        "bench_snapshot": _safe_json(bench_snapshot),
        "proposed_actions": _safe_json(cv_final.get("proposed_actions") or []),
        "verification_results": _safe_json(cv_final.get("verification_results") or []),
        "approved_plugins_used": _safe_json(cv_final.get("approved_plugins_used") or []),
        "plugin_consensus": _safe_json(cv_final.get("plugin_consensus") or {}),
        "llm_fallback_used": bool(cv_final.get("llm_fallback_used")),
        "history_truncated": len(tuples) >= 60,
        "paused_at_executor": paused_at_exec,
        "auth_paused": bool(cv_final.get("auth_paused")),
        "dry_run": bool(cv_final.get("dry_run")),
        "executed_sources": _safe_json(cv_final.get("executed_sources") or []),
        "fired_radar_triggers": _safe_json(cv_final.get("fired_radar_triggers") or []),
        "events": events,
    }


@app.get("/")
def serve_index():
    index_path = UI_DIR / "index.html"
    if not index_path.is_file():
        raise HTTPException(status_code=404, detail="ui/index.html not found")
    return FileResponse(str(index_path))


@app.get("/api/health")
def api_health():
    cdp = _check_cdp_status()
    db_cp = _check_sqlite_health(config.CHECKPOINTS_DB, "checkpoints")
    db_j = _check_sqlite_health(JOURNAL_DB, "journal_entries")
    db_c = _check_sqlite_health(CACHE_DB, "cache_entries")
    upstox_info = _probe_upstox_health()
    pf = portfolio_mod.load_portfolio()
    latest_sq = None
    errors: list[str] = []
    for lbl, info in (("checkpoints.db", db_cp), ("journal.db", db_j), ("cache.db", db_c)):
        if info.get("error"):
            errors.append(f"{lbl}: {info['error']}")
    if pf.get("errors"):
        errors.extend([f"portfolio.json: {e}" for e in pf["errors"]])
    if db_j["ok"]:
        try:
            rows = ResearchJournal(JOURNAL_DB).list_scan_quality(limit=1)
            latest_sq = rows[0] if rows else None
        except Exception as exc:
            errors.append(f"scan_quality: {exc}")

    return {
        "cdp": cdp,
        "keys": {
            "google_configured": bool(os.getenv("GOOGLE_API_KEY", "").strip()),
            "groq_configured": bool(os.getenv("GROQ_API_KEY", "").strip()),
            "upstox_configured": upstox_info["configured"],
            "telegram_configured": bool(os.getenv("TELEGRAM_BOT_TOKEN", "").strip() and os.getenv("TELEGRAM_CHAT_ID", "").strip()),
        },
        "upstox": upstox_info,
        "db_health": {"checkpoints": db_cp, "journal": db_j, "cache": db_c},
        "portfolio": {
            "configured": bool(pf.get("configured")),
            "summary": portfolio_mod.format_portfolio_summary(pf),
            "held_count": int(pf.get("held_count") or 0),
            "cash_pct": pf.get("cash_pct"),
            "current_drawdown_pct": pf.get("current_drawdown_pct"),
            "errors": pf.get("errors") or [],
        },
        "latest_scan_quality": _safe_json(latest_sq),
        "errors": errors,
        "models": config.MODELS,
        "run_active": _RUN_LOCK.locked(),
        "counts": {
            "runs": len(_list_thread_ids()),
            "journal_entries": db_j["count"],
            "cache_keys": db_c["count"],
            "staged_tools": len(list_staged_tools()),
        },
    }


@app.get("/api/config/screeners")
def api_config_screeners():
    return {
        "screeners": config.SCREENERS,
        "profiles": getattr(config, "SCREENER_PROFILES", {}),
        "horizons": getattr(config, "HORIZON_PROFILES", {}),
        "watchlists": config.WATCHLISTS,
        "default_max_page_loads": int(config.LIMITS.get("max_page_loads", 18)),
        "filters": config.FILTERS,
    }


@app.get("/api/runs")
def api_runs(limit: int = Query(default=20, ge=1, le=100)):
    thread_ids = _list_thread_ids()[:limit]
    if not thread_ids:
        return {"runs": [], "errors": []}
    conn, saver = _open_checkpoints()
    runs: list[dict[str, Any]] = []
    errors: list[str] = []
    try:
        app_ro = graph.build_graph(checkpointer=saver)
        for tid in thread_ids:
            try:
                st = app_ro.get_state({"configurable": {"thread_id": tid}})
                cv = st.values or {}
                nxt = tuple(st.next or ())
                if cv.get("auth_paused"):
                    status = "auth_paused"
                elif "executor" in nxt:
                    status = "dry_run_paused" if cv.get("dry_run") else "paused_hitl"
                elif not cv.get("evaluations"):
                    status = "empty_or_incomplete"
                else:
                    status = "completed"
                v_flags = sum(
                    1
                    for vr in (cv.get("verification_results") or [])
                    if isinstance(vr, dict) and (not vr.get("passed", True) or vr.get("action_downgraded"))
                )
                runs.append({
                    "thread_id": tid,
                    "user_goal": str(cv.get("user_goal") or ""),
                    "selected_screener": str(cv.get("selected_screener") or ""),
                    "attempt": int(cv.get("attempt") or 1),
                    "regime": str((cv.get("market_regime") or {}).get("stance") or "UNKNOWN"),
                    "eval_count": len(cv.get("evaluations") or []),
                    "proposed_count": len(cv.get("proposed_actions") or []),
                    "page_loads_used": int(cv.get("page_loads_used") or 0),
                    "max_page_loads": int(cv.get("max_page_loads") or 18),
                    "llm_fallback_used": bool(cv.get("llm_fallback_used")),
                    "verifier_flags_count": v_flags,
                    "status": status,
                    "dry_run": bool(cv.get("dry_run")),
                })
            except Exception as exc:
                errors.append(f"{tid}: {type(exc).__name__}: {exc}")
                logger.warning("Failed to load run state for %s: %s", tid, exc)
    finally:
        conn.close()
    return {"runs": runs, "errors": errors}


@app.get("/api/runs/{thread_id}/story")
def api_run_story(thread_id: str):
    if not config.CHECKPOINTS_DB.is_file():
        raise HTTPException(status_code=404, detail="No checkpoints database found")
    conn, saver = _open_checkpoints()
    try:
        cfg = {"configurable": {"thread_id": thread_id}}
        tuples = list(saver.list(cfg, limit=60))
        if not tuples:
            raise HTTPException(status_code=404, detail=f"Run '{thread_id}' not found")
        app_ro = graph.build_graph(checkpointer=saver)
        final_state = app_ro.get_state(cfg)
        return _build_story_from_history(thread_id, tuples, final_state)
    finally:
        conn.close()


@app.get("/api/stocks")
def api_stocks():
    tickers: set[str] = set()
    errors: list[str] = []
    if JOURNAL_DB.is_file():
        try:
            with open_db(JOURNAL_DB, row_factory=False) as conn:
                for (t,) in conn.execute("SELECT DISTINCT ticker FROM journal_entries").fetchall():
                    if t:
                        tickers.add(str(t).upper())
        except Exception as exc:
            errors.append(f"journal.db: {exc}")
    if CACHE_DB.is_file():
        try:
            with open_db(CACHE_DB, row_factory=False) as conn:
                for (k,) in conn.execute("SELECT key FROM cache_entries").fetchall():
                    if k.startswith("stock_section:") or k.startswith("announcements:"):
                        parts = k.split(":")
                        if len(parts) >= 2 and parts[1]:
                            tickers.add(parts[1].upper())
        except Exception as exc:
            errors.append(f"cache.db: {exc}")
    for csv_fp in _list_export_csvs_newest()[:6]:
        try:
            df = pd.read_csv(csv_fp)
            df.columns = [" ".join(str(c).split()) for c in df.columns]
            if "NSE Code" in df.columns:
                for val in df["NSE Code"].dropna().astype(str).head(25):
                    s = val.strip().upper()
                    if s and s not in ("NAN", "NONE", "-"):
                        tickers.add(s)
        except Exception as exc:
            errors.append(f"{csv_fp.name}: {exc}")
            continue
    return {"tickers": sorted(tickers), "errors": errors}


def _lookup_csv_row(sym: str) -> tuple[dict[str, Any] | None, str, str]:
    """Search exported CSVs by mtime (newest first) across NSE Code AND BSE Code for `sym`."""
    for csv_fp in _list_export_csvs_newest():
        try:
            df = pd.read_csv(csv_fp)
            df.columns = [" ".join(str(c).split()) for c in df.columns]
            for code_col in ("NSE Code", "BSE Code"):
                if code_col not in df.columns:
                    continue
                norm = df[code_col].astype(str).str.replace(r"\.0$", "", regex=True).str.strip().str.upper()
                hit = df[norm == sym]
                if not hit.empty:
                    raw_d = hit.iloc[0].to_dict()
                    clean = {k: (None if pd.isna(v) else v) for k, v in raw_d.items()}
                    return clean, csv_fp.name, str(clean.get("ISIN") or "").strip()
        except Exception as exc:
            logger.warning("Failed reading CSV %s while looking up %s: %s", csv_fp.name, sym, exc)
            continue
    return None, "", ""


def _summarize_node_update(node_name: str, out: dict[str, Any]) -> str:
    """Build a concise human-readable SSE line for each LangGraph node update."""
    if node_name == "market_pulse":
        r = out.get("market_regime") or {}
        return f"Regime: {r.get('stance', '?')} (score {r.get('score', '?')})"
    if node_name == "commander":
        return f"Plan -> {out.get('selected_screener', '?')} (preset={out.get('rank_preset', '?')})"
    if node_name == "screener":
        cands = out.get("filtered_candidates") or []
        skipped = out.get("skipped_filters") or []
        return f"{len(cands)} candidates" + (f" (skipped: {', '.join(skipped)})" if skipped else "")
    if node_name == "researcher":
        snaps = out.get("deep_snapshots") or []
        return f"{len(snaps)} snapshots (budget {out.get('page_loads_used', '?')})"
    if node_name == "analyst":
        return f"Evaluated {len(out.get('raw_evaluations') or [])} stocks"
    if node_name == "critic":
        return f"Reviewed {len(out.get('critic_reviews') or [])} finalists; {len(out.get('proposed_actions') or [])} proposed"
    if node_name == "prepare_retry":
        return f"Opening Pass {out.get('attempt', 2)} -> {out.get('selected_screener', '?')}"
    return "completed"


@app.get("/api/stocks/{ticker}")
def api_stock_dossier(ticker: str):
    sym = ticker.strip().upper()
    journal_rows: list[dict[str, Any]] = []
    errors: list[str] = []
    if JOURNAL_DB.is_file():
        try:
            with open_db_ro(JOURNAL_DB) as conn:
                journal_rows = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT * FROM journal_entries WHERE UPPER(ticker) = ? ORDER BY id DESC", (sym,)
                    ).fetchall()
                ]
        except Exception as exc:
            errors.append(f"journal.db: {exc}")
            logger.warning("Failed to load journal history for %s: %s", sym, exc)

    sections: dict[str, Any] = {}
    for sec in ("shareholding", "monthly_mf", "financials", "deals", "buy_sell_zone", "research_reports", "corporate_actions"):
        val = _read_cache_key(f"stock_section:{sym}:{sec}")
        if val:
            sections[sec] = val

    filings = _read_cache_key(f"announcements:{sym}:45d")

    csv_row, csv_source, isin = _lookup_csv_row(sym)
    csv_mtime = ""
    if csv_source:
        fp = config.EXPORTS_DIR / csv_source
        if fp.is_file():
            csv_mtime = datetime.fromtimestamp(fp.stat().st_mtime).isoformat(timespec="minutes")

    # Load cached Upstox daily candles for sparkline & technical summary
    candles: list[dict[str, Any]] = []
    technicals: dict[str, Any] | None = None
    inst_key = upstox_data.resolve_instrument_key(sym, isin=isin or None)
    candidate_keys = [k for k in (inst_key, f"BSE_EQ|{isin}" if isin else "", f"NSE_EQ|{isin}" if isin else "") if k]
    if CACHE_DB.is_file() and candidate_keys:
        try:
            with open_db_ro(CACHE_DB, row_factory=False) as conn:
                uniq_keys = list(dict.fromkeys(candidate_keys))
                best_row = None
                for ck in uniq_keys:
                    cand = conn.execute(
                        "SELECT created_at, payload_json FROM cache_entries WHERE key LIKE ? ORDER BY created_at DESC LIMIT 1",
                        (f"upstox:daily:{ck}:%",),
                    ).fetchone()
                    if cand and (best_row is None or float(cand[0] or 0) > float(best_row[0] or 0)):
                        best_row = cand
                row = (best_row[1],) if best_row else None
                if row:
                    loaded = json.loads(row[0])
                    raw_candles = loaded if isinstance(loaded, list) else (loaded.get("candles") or [])
                    if raw_candles:
                        candles = raw_candles[-90:]
                        technicals = upstox_data.compute_technicals_from_candles(raw_candles)
        except Exception as exc:
            errors.append(f"upstox_cache: {exc}")
            logger.warning("Failed to load cached Upstox candles for %s: %s", sym, exc)

    sec_guess = str((csv_row or {}).get("Sector") or (csv_row or {}).get("Sector Name") or (journal_rows[0].get("sector") if journal_rows else "") or "")
    pf_ctx = portfolio_mod.get_ticker_portfolio_context(sym, sec_guess)
    evidence_history: list[dict[str, Any]] = []
    if JOURNAL_DB.is_file() and _journal_has_table("candidate_evidence"):
        try:
            from tl_tools.core.evidence import EvidenceStore

            evidence_history = EvidenceStore(JOURNAL_DB, ensure_schema=False).get_ticker_history(sym, limit=30)
        except Exception as exc:
            errors.append(f"evidence_history: {exc}")
    # Read-only Phase 6 position/thesis analytics; never errors 500 on missing data.
    pa_dossier: dict[str, Any] = {"status": "UNCONFIGURED", "position": None, "thesis": None, "errors": []}
    try:
        ov = _portfolio_overview(tickers=[sym])
        position_row = next((r for r in (ov.get("positions") or []) if str(r.get("ticker") or "").upper() == sym), None)
        thesis_row = next((t for t in (ov.get("theses") or []) if sym in (t.get("tickers") or [])), None)
        pf_loaded = portfolio_mod.load_portfolio()
        holding = (pf_loaded.get("holdings_by_ticker") or {}).get(sym)
        pa_dossier = {
            "status": ov.get("status"),
            "as_of": ov.get("as_of"),
            "benchmark": ov.get("benchmark"),
            "position": position_row,
            "thesis": thesis_row,
            "portfolio": {
                "in_portfolio": bool(holding),
                "weight_pct": (holding or {}).get("weight_pct"),
                "entry_date": (holding or {}).get("entry_date"),
                "stop_price": (holding or {}).get("stop_price"),
                "thesis_id": (holding or {}).get("thesis_id"),
                "correlation_group": (holding or {}).get("correlation_group"),
                "heat_contrib_pct": (position_row or {}).get("heat_contrib_pct"),
                "sector_weight_pct": pf_ctx.get("sector_weight_pct"),
                "sector_room_pct": pf_ctx.get("sector_room_pct"),
                "cluster_weight_pct": pf_ctx.get("cluster_weight_pct"),
                "cluster_room_pct": pf_ctx.get("cluster_room_pct"),
                "kill_switch_level": ((pf_ctx.get("kill_switch") or {}).get("level")),
            },
            "errors": list(ov.get("errors") or []),
        }
    except Exception as exc:
        logger.warning("Dossier portfolio analytics failed for %s: %s", sym, exc)
        pa_dossier["errors"] = [f"portfolio_analytics: {type(exc).__name__}"]

    return {
        "ticker": sym,
        "csv_source": csv_source,
        "csv_mtime": csv_mtime,
        "csv_row": _safe_json(csv_row),
        "technicals": _safe_json(technicals),
        "candles": _safe_json(candles),
        "sections": _safe_json(sections),
        "filings": _safe_json(filings),
        "journal_history": _safe_json(journal_rows),
        "evidence_history": _safe_json(evidence_history),
        "portfolio_context": _safe_json(pf_ctx),
        "portfolio_analytics": _safe_json(pa_dossier),
        "errors": errors,
    }


@app.get("/api/curiosity")
def api_curiosity():
    memos: list[dict[str, Any]] = []
    errors: list[str] = []
    if SCOUT_MEMOS_DIR.is_dir():
        for fp in sorted(SCOUT_MEMOS_DIR.glob("scout_memo_*.json"), reverse=True)[:10]:
            try:
                memos.append(json.loads(fp.read_text(encoding="utf-8")))
            except Exception as exc:
                errors.append(f"{fp.name}: {exc}")
                continue

    backlog = {}
    if BACKLOG_PATH.is_file():
        try:
            backlog = json.loads(BACKLOG_PATH.read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append(f"curiosity_backlog.json: {exc}")

    library = {}
    if RESEARCH_LIBRARY_PATH.is_file():
        try:
            library = json.loads(RESEARCH_LIBRARY_PATH.read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append(f"research_library.json: {exc}")

    superstars = _read_cache_key("superstars:latest")

    staged: list[dict[str, Any]] = []
    for name in list_staged_tools():
        s_dir = STAGING_DIR / name
        spec_json = None
        spec_md = ""
        if (SPECS_DIR / f"{name}.json").is_file():
            try:
                spec_json = json.loads((SPECS_DIR / f"{name}.json").read_text(encoding="utf-8"))
            except Exception as exc:
                errors.append(f"spec {name}: {exc}")
        if (s_dir / "SPEC.md").is_file():
            spec_md = (s_dir / "SPEC.md").read_text(encoding="utf-8", errors="ignore")
        # Fast static check (skip subprocess pytest on read-only listing for instant UI load)
        check = validate_staged_tool(name, run_pytest=False)
        staged.append({
            "name": name,
            "ast_ok": check["passed"],
            "risk_tier": check.get("risk_tier", "UNKNOWN"),
            "errors": check["errors"],
            "menu_line": check.get("menu_line", ""),
            "spec_json": spec_json,
            "spec_md": spec_md[:2000],
            "already_approved": (APPROVED_DIR / name).exists(),
        })

    approved_files = sorted(
        p.stem for p in APPROVED_DIR.glob("*.py") if not p.name.startswith("_")
    ) if APPROVED_DIR.is_dir() else []
    approved_module_status = [
        {"name": mod_name, "wired": _is_approved_module_wired(mod_name)}
        for mod_name in approved_files
    ]
    plugin_meta = discover_approved_plugins(approved_dir=APPROVED_DIR)
    usage_stats = load_tool_usage_stats(approved_dir=APPROVED_DIR)
    for p in plugin_meta:
        if p.get("status") != "ok":
            perrs = p.get("errors") or []
            errors.append(
                f"approved plugin {p['name']} ({p.get('status', 'error')}): "
                f"{perrs[0] if perrs else 'validation failed'}"
            )
    approved_plugins = [
        {
            "name": p["name"],
            "status": p.get("status", "ok"),
            "errors": list(p.get("errors") or []),
            "track": p.get("track", ""),
            "rank_preset": p.get("rank_preset", ""),
            "signature_columns": list(p.get("signature_columns") or ()),
            "runs": (usage_stats.get(p["name"]) or {}).get("runs", 0),
            "hits": (usage_stats.get(p["name"]) or {}).get("hits", 0),
            "missing_columns_count": (usage_stats.get(p["name"]) or {}).get("missing_columns_count", 0),
            "error_count": (usage_stats.get(p["name"]) or {}).get("error_count", 0),
            "circular_skipped_count": (usage_stats.get(p["name"]) or {}).get("circular_skipped_count", 0),
            "last_status": (usage_stats.get(p["name"]) or {}).get("last_status", ""),
        }
        for p in plugin_meta
    ]

    return {
        "latest_memo": memos[0] if memos else None,
        "memo_count": len(memos),
        "backlog": backlog,
        "research_library": library,
        "superstars": superstars,
        "staged_tools": staged,
        "unpromoted_staged_count": sum(1 for s in staged if not s.get("already_approved")),
        "approved_tools": approved_files,
        "approved_module_status": approved_module_status,
        "approved_plugins": approved_plugins,
        "approved_plugin_count": len(approved_plugins),
        "plugin_telemetry_note": "Cumulative runs/hits include historical pre-SIGNATURE_COLUMNS scans; live scans skip plugins with missing columns.",
        "errors": errors,
    }


@app.get("/api/journal")
def api_journal(
    track: str | None = None,
    timing: str | None = None,
    decision: str | None = None,
    q: str | None = None,
):
    rows: list[dict[str, Any]] = []
    available_decisions: list[str] = []
    errors: list[str] = []
    scan_quality: list[dict[str, Any]] = []
    if JOURNAL_DB.is_file():
        try:
            with open_db_ro(JOURNAL_DB) as conn:
                available_decisions = [
                    str(r[0])
                    for r in conn.execute(
                        "SELECT DISTINCT user_decision FROM journal_entries WHERE user_decision IS NOT NULL AND user_decision != '' ORDER BY user_decision"
                    ).fetchall()
                ]
                clauses: list[str] = []
                params: list[Any] = []
                if track and track != "all":
                    clauses.append("track = ?")
                    params.append(track)
                if timing and timing != "all":
                    clauses.append("entry_timing = ?")
                    params.append(timing)
                if decision and decision != "all":
                    clauses.append("user_decision = ?")
                    params.append(decision)
                if q and q.strip():
                    clauses.append("(UPPER(ticker) LIKE ? OR UPPER(stock_name) LIKE ?)")
                    like = f"%{q.strip().upper()}%"
                    params.extend([like, like])
                where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
                sql = f"SELECT * FROM journal_entries {where} ORDER BY id DESC LIMIT 200"
                rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
        except Exception as exc:
            errors.append(f"journal.db: {exc}")
            logger.warning("Failed to query journal_entries: %s", exc)
        try:
            if _journal_has_table("scan_quality"):
                scan_quality = ResearchJournal(JOURNAL_DB, ensure_schema=False).list_scan_quality(limit=20)
        except Exception as exc:
            errors.append(f"scan_quality: {exc}")

    open_radar: list[dict[str, Any]] = []
    if JOURNAL_DB.is_file():
        try:
            if _journal_has_table("journal_entries"):
                open_radar = ResearchJournal(JOURNAL_DB, ensure_schema=False).get_open_radar_triggers(limit=15)
        except Exception as exc:
            errors.append(f"open_radar: {exc}")
    reviews = None
    if REVIEWS_JSON_PATH.is_file():
        try:
            reviews = json.loads(REVIEWS_JSON_PATH.read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append(f"journal_reviews.json: {exc}")

    discovery_summary: dict[str, Any] = {"latest_scan": None, "lens_counts": {}, "gate_counts": {}}
    if JOURNAL_DB.is_file() and _journal_has_table("evidence_runs"):
        try:
            from tl_tools.core.evidence import EvidenceStore

            _ev_latest = EvidenceStore(JOURNAL_DB, ensure_schema=False).latest_scan()
            if _ev_latest:
                discovery_summary = {
                    "latest_scan": {
                        k: _ev_latest.get(k)
                        for k in ("scan_id", "scan_date", "knowledge_time", "universe_size", "eligible_count", "excluded_count", "union_size")
                    },
                    "lens_counts": _ev_latest.get("lens_counts") or {},
                    "gate_counts": _ev_latest.get("gate_counts") or {},
                }
        except Exception as exc:
            errors.append(f"discovery: {exc}")

    return {
        "entries": rows,
        "open_radar": open_radar,
        "scan_quality": _safe_json(scan_quality),
        "reviews": reviews,
        "available_decisions": available_decisions,
        "discovery": discovery_summary,
        "errors": errors,
    }


@app.get("/api/shortlist")
def api_shortlist():
    """Return latest deduplicated recommended/flagged stocks grouped by action bucket."""
    buckets: dict[str, list[dict[str, Any]]] = {
        "priority": [],
        "radar": [],
        "alert": [],
    }
    errors: list[str] = []
    if not JOURNAL_DB.is_file():
        return {"buckets": buckets, "total_unique": 0, "counts": {k: 0 for k in buckets}, "errors": ["journal.db not found"]}
    try:
        with open_db(JOURNAL_DB) as conn:
            rows = conn.execute(
                """
                SELECT j.*
                FROM journal_entries j
                INNER JOIN (
                    SELECT UPPER(ticker) AS ut, MAX(id) AS max_id
                    FROM journal_entries
                    GROUP BY UPPER(ticker)
                ) latest ON j.id = latest.max_id
                WHERE j.action IN ('PRIORITY_WATCHLIST', 'ADD_TO_WATCHLIST', 'TRACK_WAIT_FOR_ENTRY', 'ALERT_ONLY', 'VERIFY_GAP')
                ORDER BY j.id DESC
                """
            ).fetchall()
    except Exception as exc:
        logger.warning("Failed to load shortlist from journal.db: %s", exc)
        return {"buckets": buckets, "total_unique": 0, "counts": {k: 0 for k in buckets}, "errors": [f"journal.db: {exc}"]}

    seen: set[str] = set()
    for r in rows:
        d = dict(r)
        t = str(d.get("ticker") or "").upper()
        if not t or t in seen:
            continue
        seen.add(t)
        act = str(d.get("action") or "")
        if act in ("PRIORITY_WATCHLIST", "ADD_TO_WATCHLIST"):
            buckets["priority"].append(d)
        elif act in ("TRACK_WAIT_FOR_ENTRY", "VERIFY_GAP"):
            buckets["radar"].append(d)
        else:
            buckets["alert"].append(d)

    for k in buckets:
        buckets[k].sort(key=lambda x: int(x.get("conviction_score") or 0), reverse=True)
    return {
        "buckets": buckets,
        "total_unique": len(seen),
        "counts": {k: len(v) for k, v in buckets.items()},
        "errors": errors,
    }


@app.post("/api/runs/start")
def api_start_run(req: StartRunRequest):
    if not req.confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation required (confirm=true).")
    if not _RUN_LOCK.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="Another scan or browser operation is already running.")

    _prune_active_streams()
    thread_id = f"scan_{datetime.now():%Y%m%d_%H%M%S_%f}"
    ev_queue: queue.Queue[dict[str, Any] | None] = queue.Queue()
    _ACTIVE_STREAMS[thread_id] = {"queue": ev_queue, "status": "running", "started_at": time.time()}

    from tl_tools.core.validation import compute_forward_validation_gate

    _fwd_gate = compute_forward_validation_gate(REVIEWS_JSON_PATH)
    _effective_dry_run = bool(req.dry_run) or bool(_fwd_gate.get("paper_only", True))

    def _worker():
        conn = None
        try:
            ev_queue.put({"event": "started", "thread_id": thread_id, "goal": req.goal, "dry_run": _effective_dry_run})
            conn, saver = _open_checkpoints()
            app_g = graph.build_graph(checkpointer=saver)
            init_state: dict[str, Any] = {
                "user_goal": req.goal,
                "horizon": req.horizon,
                "attempt": 1,
                "selected_screener": req.screener_override or "quality_growth",
                "screener_override": req.screener_override,
                "active_filters": dict(config.FILTERS),
                "filtered_candidates": [],
                "deep_snapshots": [],
                "needs_retry": False,
                "allow_retry": bool(req.allow_retry),
                "evaluations": [],
                "proposed_actions": [],
                "execution_logs": (
                    [
                        "[paper_gate] PAPER_ONLY_FORWARD_VALIDATION "
                        f"matured_30d={_fwd_gate.get('matured_30d_actionable', 0)}/{_fwd_gate.get('min_matured_30d', 30)}; "
                        "dry_run forced True."
                    ]
                    if (_fwd_gate.get("paper_only") and not req.dry_run)
                    else []
                ),
                "auth_paused": False,
                "dry_run": _effective_dry_run,
                "max_page_loads": req.max_page_loads,
            }
            cfg = {"configurable": {"thread_id": thread_id}}
            for chunk in app_g.stream(init_state, config=cfg, stream_mode="updates"):
                if isinstance(chunk, dict):
                    for node_name, node_out in chunk.items():
                        if str(node_name).startswith("__"):
                            continue
                        out_dict = node_out if isinstance(node_out, dict) else {"value": node_out}
                        ev_queue.put({
                            "event": "node_update",
                            "thread_id": thread_id,
                            "node": node_name,
                            "summary": _summarize_node_update(node_name, out_dict),
                            "data": _safe_json(out_dict),
                        })
            final_state = app_g.get_state(cfg)
            final_vals = final_state.values or {}
            paused_before_exec = "executor" in tuple(final_state.next or ())
            if req.report_only and paused_before_exec:
                txt = graph.format_markdown_report(final_vals)
                rep_msg = tools.send_summary_alert(txt, title="Trendlyne Research Digest (Pending Approval)", send_telegram=False)
                ev_queue.put({"event": "report_saved", "thread_id": thread_id, "message": rep_msg})
            if not final_vals.get("auth_paused"):
                try:
                    j_decision = "pending_report_only" if req.report_only else "pending"
                    graph.persist_journal_from_state(thread_id, final_vals, j_decision)
                except Exception as exc:
                    logger.warning("Failed to persist journal entries for UI run %s: %s", thread_id, exc)
            ev_queue.put({
                "event": "paused" if paused_before_exec else "done",
                "thread_id": thread_id,
                "proposed_count": len(final_vals.get("proposed_actions") or []),
            })
        except Exception as exc:
            ev_queue.put({"event": "error", "thread_id": thread_id, "error": f"{type(exc).__name__}: {exc}"})
        finally:
            if conn is not None:
                conn.close()
            _ACTIVE_STREAMS[thread_id]["status"] = "finished"
            _ACTIVE_STREAMS[thread_id]["finished_at"] = time.time()
            ev_queue.put(None)
            _RUN_LOCK.release()

    threading.Thread(target=_worker, daemon=True).start()
    return {"thread_id": thread_id, "stream_url": f"/api/runs/stream/{thread_id}"}


@app.post("/api/pipeline/run-full")
def api_run_full_analysis(req: FullAnalysisRequest):
    """One-click safe full pipeline (preflight -> feeds+pulse -> export+scan -> report+journal -> bench sync).

    Strictly dry-run & report-only: never mutates real Trendlyne watchlists without explicit HITL y/n approval.
    """
    if not req.confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation required (confirm=true).")
    if not _RUN_LOCK.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="Another scan or browser operation is already running.")

    _prune_active_streams()
    thread_id = f"scan_{datetime.now():%Y%m%d_%H%M%S_%f}"
    ev_queue: queue.Queue[dict[str, Any] | None] = queue.Queue()
    _ACTIVE_STREAMS[thread_id] = {"queue": ev_queue, "status": "running", "started_at": time.time()}

    def _emit(payload: dict[str, Any]) -> None:
        ev_queue.put(_safe_json({"thread_id": thread_id, **payload}))

    def _worker():
        from tl_tools.approved import external_sentiment, global_macro, market_pulse, upcoming_events

        conn = None
        step_errors: list[str] = []
        feed_statuses: dict[str, str] = {}
        bench_summary = ""
        paused_before_exec = False
        scan_ran = False
        action_counts = {"buy": 0, "radar": 0, "alert": 0, "skip": 0}
        try:
            _emit({"event": "started", "mode": "full_analysis", "goal": req.goal, "dry_run": True})

            # 1/5 Pre-flight checks
            _emit({"event": "step", "step": "preflight", "status": "running", "label": "1/5 Pre-flight checks..."})
            cdp = _check_cdp_status()
            if not cdp.get("online"):
                msg = "Chrome CDP (port 9222) is offline. Open debug Chrome and sign into Trendlyne first."
                step_errors.append(f"preflight: {msg}")
                _emit({"event": "step", "step": "preflight", "status": "error", "label": "1/5 CDP offline", "detail": msg})
                _emit({"event": "error", "error": msg, "errors": step_errors})
                return
            pf_notes = [f"CDP ok ({cdp.get('browser') or 'online'})"]
            if not os.getenv("GOOGLE_API_KEY", "").strip():
                pf_notes.append("GOOGLE_API_KEY missing (regime fallback)")
            if not os.getenv("GROQ_API_KEY", "").strip():
                pf_notes.append("GROQ_API_KEY missing (fallback model)")
            try:
                tok = upstox_data.check_market_session_changed(scope="scan")
                pf_notes.append(f"Upstox bar={tok.get('latest_bar_date') or tok.get('reason') or '?'}")
            except Exception as exc:
                pf_notes.append(f"Upstox warn ({type(exc).__name__})")
                step_errors.append(f"upstox_check: {exc}")
            _emit({"event": "step", "step": "preflight", "status": "ok", "label": "1/5 Checks passed", "detail": " · ".join(pf_notes)})

            # 2/5 Refresh public feeds + Trendlyne pulse
            _emit({"event": "step", "step": "feeds", "status": "running", "label": "2/5 Refreshing macro, sentiment, NSE & pulse..."})
            cache = TTLCache(CACHE_DB)
            try:
                gm = global_macro.fetch_global_macro(cache=cache, force_refresh=True)
                feed_statuses["global_macro"] = str(gm.get("status") or "unavailable")
            except Exception as exc:
                feed_statuses["global_macro"] = "error"
                step_errors.append(f"global_macro: {exc}")
            try:
                sent = external_sentiment.fetch_external_sentiment(cache=cache, force_refresh=True)
                feed_statuses["tickertape_mmi"] = str((sent.get("tickertape_mmi") or {}).get("status") or "unavailable")
                feed_statuses["cnn_fear_greed"] = str((sent.get("cnn_fear_greed") or {}).get("status") or "unavailable")
            except Exception as exc:
                feed_statuses["external_sentiment"] = "error"
                step_errors.append(f"external_sentiment: {exc}")
            try:
                ue = upcoming_events.fetch_upcoming_event_calendar(cache=cache, force_refresh=True)
                feed_statuses["upcoming_events"] = str(ue.get("status") or "unavailable")
            except Exception as exc:
                feed_statuses["upcoming_events"] = "error"
                step_errors.append(f"upcoming_events: {exc}")
            try:
                mp = market_pulse.get_market_pulse(cache=cache, force_refresh=True)
                feed_statuses["market_pulse"] = str(mp.get("status") or "unavailable")
            except Exception as exc:
                feed_statuses["market_pulse"] = "error"
                step_errors.append(f"market_pulse: {exc}")
            bad_feeds = [k for k, v in feed_statuses.items() if v != "ok"]
            _emit({
                "event": "step",
                "step": "feeds",
                "status": "warn" if bad_feeds else "ok",
                "label": f"2/5 Feeds updated ({len(feed_statuses) - len(bad_feeds)}/{len(feed_statuses)} ok)",
                "detail": ", ".join(f"{k}={v}" for k, v in feed_statuses.items()),
            })

            # 3/5 Export screener CSV + full LangGraph dry-run scan
            _emit({"event": "step", "step": "scan", "status": "running", "label": "3/5 Exporting screener & running agents..."})
            conn, saver = _open_checkpoints()
            app_g = graph.build_graph(checkpointer=saver)
            init_state: dict[str, Any] = {
                "user_goal": req.goal,
                "horizon": req.horizon,
                "attempt": 1,
                "selected_screener": "quality_growth",
                "active_filters": dict(config.FILTERS),
                "filtered_candidates": [],
                "deep_snapshots": [],
                "needs_retry": False,
                "allow_retry": bool(req.allow_retry),
                "evaluations": [],
                "proposed_actions": [],
                "execution_logs": [],
                "auth_paused": False,
                "dry_run": True,
                "max_page_loads": req.max_page_loads,
            }
            cfg = {"configurable": {"thread_id": thread_id}}
            for chunk in app_g.stream(init_state, config=cfg, stream_mode="updates"):
                if isinstance(chunk, dict):
                    for node_name, node_out in chunk.items():
                        if str(node_name).startswith("__"):
                            continue
                        out_dict = node_out if isinstance(node_out, dict) else {"value": node_out}
                        _emit({
                            "event": "node_update",
                            "node": node_name,
                            "summary": _summarize_node_update(node_name, out_dict),
                            "data": out_dict,
                        })
            scan_ran = True
            final_state = app_g.get_state(cfg)
            final_vals = final_state.values or {}
            paused_before_exec = "executor" in tuple(final_state.next or ())
            if final_vals.get("auth_paused"):
                step_errors.append("Trendlyne auth/CAPTCHA pause — sign in inside debug Chrome")
                _emit({"event": "step", "step": "scan", "status": "error", "label": "3/5 Auth paused", "detail": "Sign in inside Chrome debug window."})
            else:
                if paused_before_exec:
                    txt = graph.format_markdown_report(final_vals)
                    rep_msg = tools.send_summary_alert(txt, title="Trendlyne Research Digest (Pending Approval)", send_telegram=False)
                    _emit({"event": "report_saved", "message": rep_msg})
                for ev_d in (final_vals.get("evaluations") or []):
                    act = str(ev_d.get("recommended_action") or "").upper()
                    if act in ("PRIORITY_WATCHLIST", "ADD_TO_WATCHLIST"):
                        action_counts["buy"] += 1
                    elif act == "TRACK_WAIT_FOR_ENTRY":
                        action_counts["radar"] += 1
                    elif act == "ALERT_ONLY":
                        action_counts["alert"] += 1
                    else:
                        action_counts["skip"] += 1
                try:
                    graph.persist_journal_from_state(thread_id, final_vals, "pending_report_only")
                except Exception as exc:
                    step_errors.append(f"journal_persist: {exc}")
                nt = (final_vals.get("market_pulse") or {}).get("nifty_trend") or {}
                if nt.get("as_of"):
                    try:
                        upstox_data.mark_market_session_seen("scan", str(nt["as_of"]), close=nt.get("ltp"))
                    except Exception:
                        pass
                _emit({
                    "event": "step",
                    "step": "scan",
                    "status": "ok",
                    "label": f"3/5 Scan done ({action_counts['buy']}B / {action_counts['radar']}R / {action_counts['alert']}A / {action_counts['skip']}S)",
                    "detail": f"screener={final_vals.get('selected_screener', '?')}",
                })

            # 4/5 Sync & check Tracking Bench (0 LLM tokens, read-only Upstox EOD)
            _emit({"event": "step", "step": "bench", "status": "running", "label": "4/5 Syncing Tracking Bench..."})
            try:
                bt = bench_tracker.BenchTracker(JOURNAL_DB)
                bt.sync_from_journal()
                regime_s = bench_tracker._detect_current_regime()
                b_res = bt.run_check(regime_stance=regime_s, send_telegram=False)
                checked = b_res.get("checked", b_res.get("count", "?"))
                bench_summary = f"checked={checked}, regime={regime_s}"
                _emit({"event": "step", "step": "bench", "status": "ok", "label": f"4/5 Bench synced ({checked})", "detail": bench_summary})
            except Exception as exc:
                step_errors.append(f"bench_sync: {exc}")
                _emit({"event": "step", "step": "bench", "status": "warn", "label": "4/5 Bench sync warning", "detail": str(exc)})

            # 5/5 Complete
            _emit({
                "event": "paused" if paused_before_exec else "done",
                "mode": "full_analysis",
                "scan_ran": scan_ran,
                "action_counts": action_counts,
                "feed_statuses": feed_statuses,
                "bench_summary": bench_summary,
                "errors": step_errors,
                "proposed_count": len(final_vals.get("proposed_actions") or []),
            })
        except Exception as exc:
            step_errors.append(f"{type(exc).__name__}: {exc}")
            _emit({"event": "error", "error": f"{type(exc).__name__}: {exc}", "errors": step_errors})
        finally:
            if conn is not None:
                conn.close()
            _ACTIVE_STREAMS[thread_id]["status"] = "finished"
            _ACTIVE_STREAMS[thread_id]["finished_at"] = time.time()
            ev_queue.put(None)
            _RUN_LOCK.release()

    threading.Thread(target=_worker, daemon=True).start()
    return {"thread_id": thread_id, "stream_url": f"/api/runs/stream/{thread_id}"}


@app.get("/api/runs/stream/{thread_id}")
async def api_stream_run(thread_id: str):
    slot = _ACTIVE_STREAMS.get(thread_id)
    if not slot:
        raise HTTPException(status_code=404, detail="Active stream not found")
    ev_q: queue.Queue = slot.get("queue") or queue.Queue()

    async def _gen():
        last_emit = time.monotonic()
        while True:
            try:
                item = ev_q.get_nowait()
            except queue.Empty:
                if slot.get("status") == "finished":
                    yield "data: {\"event\":\"stream_end\"}\n\n"
                    break
                if time.monotonic() - last_emit >= 15.0:
                    yield ": ping\n\n"
                    last_emit = time.monotonic()
                await asyncio.sleep(0.35)
                continue
            if item is None:
                yield "data: {\"event\":\"stream_end\"}\n\n"
                break
            yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"
            last_emit = time.monotonic()

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/runs/{thread_id}/decision")
def api_run_decision(thread_id: str, req: DecisionRequest):
    if not req.confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation required (confirm=true).")
    if not _RUN_LOCK.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="Another scan or browser operation is running.")
    conn = None
    try:
        conn, saver = _open_checkpoints()
        cfg = {"configurable": {"thread_id": thread_id}}
        app_g = graph.build_graph(checkpointer=saver)
        st = app_g.get_state(cfg)
        if "executor" not in tuple(st.next or ()):
            raise HTTPException(status_code=409, detail="Run is not currently paused before executor.")

        if req.decision == "decline":
            logs = list((st.values or {}).get("execution_logs") or [])
            logs.append("[executor] REVIEWED_DECLINED via UI — 0 watchlist mutations")
            txt = graph.format_markdown_report(st.values or {}, execution_logs=logs)
            rep_msg = tools.send_summary_alert(txt, title="Trendlyne Research Digest (REVIEWED_DECLINED)", send_telegram=False)
            logs.append(f"[executor] {rep_msg}")
            app_g.update_state(cfg, {"execution_logs": logs}, as_node="executor")
            if JOURNAL_DB.is_file():
                j_store = ResearchJournal(JOURNAL_DB)
                if j_store.record_user_decision(thread_id, "declined") == 0:
                    graph.persist_journal_from_state(thread_id, st.values or {}, "declined", journal_store=j_store)
            return {"status": "declined", "thread_id": thread_id, "message": rep_msg}

        from tl_tools.core.validation import compute_forward_validation_gate

        _dec_gate = compute_forward_validation_gate(REVIEWS_JSON_PATH)
        if _dec_gate.get("paper_only", True) and not bool((st.values or {}).get("dry_run", True)):
            _logs = list((st.values or {}).get("execution_logs") or [])
            _logs.append(
                "[paper_gate] PAPER_ONLY_FORWARD_VALIDATION "
                f"matured_30d={_dec_gate.get('matured_30d_actionable', 0)}/{_dec_gate.get('min_matured_30d', 30)}; "
                "forced dry_run=True before executor."
            )
            app_g.update_state(cfg, {"dry_run": True, "execution_logs": _logs})
        app_g.invoke(None, config=cfg)
        final_st = app_g.get_state(cfg)
        if JOURNAL_DB.is_file():
            j_store = ResearchJournal(JOURNAL_DB)
            if j_store.record_user_decision(thread_id, "approved") == 0:
                graph.persist_journal_from_state(thread_id, final_st.values or {}, "approved", journal_store=j_store)
        return {
            "status": "approved",
            "thread_id": thread_id,
            "execution_logs": _safe_json((final_st.values or {}).get("execution_logs") or []),
        }
    finally:
        if conn is not None:
            conn.close()
        _RUN_LOCK.release()


@app.post("/api/sandbox/probe")
def api_sandbox_probe(req: SandboxProbeRequest):
    if not req.confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation required (confirm=true).")
    sym = req.ticker
    cache = TTLCache()
    if req.mode == "filings":
        return _safe_json(nse_announcements.fetch_stock_announcements(sym, bse_code=req.bse_code, cache=cache))
    if req.mode == "upstox":
        _, _, isin = _lookup_csv_row(sym)
        nse_map = upstox_data.load_nse_instrument_map()
        key = upstox_data.resolve_instrument_key(sym, isin=isin or None, instrument_map=nse_map)
        if not key:
            return {"status": "unavailable", "message": f"No ISIN/instrument key cached for {sym} (scan a screener containing it first)"}
        candles, st = upstox_data.fetch_daily_candles(key, days=365, cache=cache)
        nifty, _ = upstox_data.fetch_daily_candles(upstox_data.NIFTY50_KEY, days=365, cache=cache)
        return _safe_json({"status": st, "technicals": upstox_data.compute_technicals_from_candles(candles, nifty) if candles else None})

    if not _RUN_LOCK.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="Browser mutex busy; try again shortly.")
    try:
        snap = tools.inspect_stock_snapshot(sym)
        if req.mode == "snapshot":
            return _safe_json(snap)
        eq_url = str(snap.get("url") or "")
        return _safe_json(stock_section.fetch_stock_section(eq_url, req.mode, cache=cache))
    finally:
        _RUN_LOCK.release()


@app.post("/api/scout/run")
def api_scout_run(req: ScoutRunRequest):
    if not req.confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation required (confirm=true).")
    res = platform_scout.run_scout(offline=req.offline, dynamic=req.dynamic, stage_top=req.stage_top)
    return _safe_json(res)


@app.post("/api/tools/{name}/promote")
def api_promote_tool(name: str, req: PromoteRequest):
    if not req.confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation required (confirm=true).")
    safe_name = re.sub(r"[^a-z0-9_]+", "", name.lower())
    if safe_name != name:
        raise HTTPException(status_code=400, detail="Invalid tool name.")
    out = promote_staged_tool(safe_name, run_pytest=True)
    if not out.get("promoted"):
        raise HTTPException(status_code=400, detail=_safe_json(out))
    return _safe_json(out)


@app.post("/api/journal/review")
def api_run_journal_review(req: ConfirmRequest | None = None):
    if not (req or ConfirmRequest()).confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation required (confirm=true).")
    j = ResearchJournal(JOURNAL_DB)
    out = journal_review.run_reviews(journal=j, save=True)
    if out.get("summary_path") and out.get("summary_path") != str(REVIEWS_JSON_PATH):
        # Keep tests/custom REVIEWS_JSON_PATH consistent with runtime destination
        try:
            journal_review.save_reviews_summary(out.get("rows") or [], out_path=REVIEWS_JSON_PATH)
        except Exception:
            pass
    return {
        "status": out.get("token_status", "unknown"),
        "saved": out.get("summary_path", ""),
        "summary": journal_review.summarize_reviews_by_track(out.get("rows") or []),
        "report_path": out.get("report_path", ""),
        "errors": list(out.get("errors") or []),
    }


# ---------------------------------------------------------------------------
# Backtest Lab & Event Radar / Cross-Source Audit endpoints
# ---------------------------------------------------------------------------


@app.get("/api/backtests")
def api_get_backtests():
    def _annotate_bias(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for r in items:
            d = dict(r)
            lbl = str(d.get("label") or "").upper()
            if "600327" in lbl or ("SMALLCAP" in lbl and str(d.get("freq") or "").upper() == "12M"):
                d["bias_warning"] = "SURVIVORSHIP/LOOKAHEAD BIAS: Trendlyne filtered historical picks using surviving smallcaps. Prefer All NSE 12M #600194."
            out.append(d)
        return out

    def _clean_blocker(msg: Any) -> str:
        s = str(msg or "").strip()
        s = re.sub(r"\.?\s*Click here to\b.*$", "", s, flags=re.I).strip()
        return s.rstrip(" ,.")

    errors: list[str] = []
    results_json = backtest_lab.DEFAULT_RESULTS_JSON
    if results_json.is_file():
        try:
            data = json.loads(results_json.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("results"):
                clean_blockers = {k: _clean_blocker(v) for k, v in (data.get("blockers") or {}).items()}
                return _safe_json(
                    {
                        **data,
                        "blockers": clean_blockers,
                        "benchmark": data.get("benchmark") or {},
                        "results": _annotate_bias(data.get("results") or []),
                        "screeners": sorted(config.SCREENERS.keys()),
                        "freqs": list(backtest_lab.FREQ_VALUES.keys()),
                        "groups": list(backtest_lab.GROUP_VALUES.keys()),
                        "errors": errors,
                    }
                )
        except Exception as exc:
            errors.append(f"{results_json.name}: {exc}")
            logger.warning("Failed to read backtest results JSON %s: %s", results_json, exc)
    local = backtest_lab.analyze_local(save_outputs=False)
    clean_blockers = {k: _clean_blocker(v) for k, v in (local.get("blockers") or {}).items()}
    return _safe_json(
        {
            "updated_at": local["updated_at"],
            "results": _annotate_bias(local["results"]),
            "blockers": clean_blockers,
            "benchmark": local.get("benchmark") or {},
            "screeners": sorted(config.SCREENERS.keys()),
            "freqs": list(backtest_lab.FREQ_VALUES.keys()),
            "groups": list(backtest_lab.GROUP_VALUES.keys()),
            "errors": errors,
        }
    )


@app.post("/api/backtests/analyze")
def api_analyze_backtests_local(req: ConfirmRequest | None = None):
    if not (req or ConfirmRequest()).confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation required (confirm=true).")
    local = backtest_lab.analyze_local(save_outputs=True)
    return _safe_json(
        {
            "updated_at": local["updated_at"],
            "results": local["results"],
            "blockers": local.get("blockers") or {},
            "report_path": local.get("report_path", ""),
        }
    )


@app.post("/api/backtests/fetch")
def api_fetch_backtests_live(req: ConfirmRequest | None = None):
    if not (req or ConfirmRequest()).confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation required (confirm=true).")
    if not _RUN_LOCK.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="Browser mutex busy; try again shortly.")
    try:
        out = backtest_lab.fetch_all_live()
        return _safe_json(
            {
                "updated_at": out["updated_at"],
                "results": out["results"],
                "blockers": out.get("blockers") or {},
                "downloaded": out.get("downloaded") or [],
                "report_path": out.get("report_path", ""),
            }
        )
    finally:
        _RUN_LOCK.release()


@app.post("/api/backtests/refresh-benchmark")
def api_refresh_backtest_benchmark(req: ConfirmRequest | None = None):
    """Refresh cached live NIFTY 500 index candles (read-only Upstox GET) and re-analyze local CSVs."""
    if not (req or ConfirmRequest()).confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation required (confirm=true).")
    from tl_tools.core import benchmark

    cache_info = benchmark.refresh_nifty500_benchmark()
    local = backtest_lab.analyze_local(save_outputs=True)
    return _safe_json(
        {
            "benchmark_status": cache_info.get("status"),
            "benchmark_candles": len(cache_info.get("candles") or []),
            "updated_at": local.get("updated_at"),
            "benchmark": local.get("benchmark") or {},
            "results": local.get("results") or [],
            "report_path": local.get("report_path", ""),
        }
    )


@app.post("/api/backtests/run")
def api_run_single_backtest(req: BacktestRunRequest):
    if not req.confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation required (confirm=true).")
    if req.screener_key not in config.SCREENERS:
        raise HTTPException(status_code=400, detail=f"Unknown screener key: {req.screener_key}")
    if not _RUN_LOCK.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="Browser mutex busy; try again shortly.")
    try:
        res = backtest_lab.submit_single_backtest(req.screener_key, freq=req.freq, group=req.group)
        return _safe_json(res)
    finally:
        _RUN_LOCK.release()


@app.get("/api/radar")
def api_get_radar_and_audit():
    def _file_meta(fp: Path) -> dict[str, Any]:
        mtime_ts = fp.stat().st_mtime
        age_days = round(max(0.0, (time.time() - mtime_ts) / 86400.0), 1)
        return {
            "file": fp.name,
            "mtime": datetime.fromtimestamp(mtime_ts).isoformat(timespec="minutes"),
            "age_days": age_days,
            "is_stale": age_days > 2.0,
            "markdown": fp.read_text(encoding="utf-8", errors="ignore"),
        }

    radar_files = sorted(config.EXPORTS_DIR.glob("event_radar_*.md"), key=lambda p: p.stat().st_mtime, reverse=True) if config.EXPORTS_DIR.is_dir() else []
    audit_files = sorted(config.EXPORTS_DIR.glob("audit_*.md"), key=lambda p: p.stat().st_mtime, reverse=True) if config.EXPORTS_DIR.is_dir() else []
    return {
        "radar_count": len(radar_files),
        "audit_count": len(audit_files),
        "latest_radar": _file_meta(radar_files[0]) if radar_files else None,
        "latest_audit": _file_meta(audit_files[0]) if audit_files else None,
    }


@app.post("/api/radar/run")
def api_run_event_radar(req: EventRadarRunRequest):
    if not req.confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation required (confirm=true).")
    if not _RUN_LOCK.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="Browser mutex busy; try again shortly.")
    try:
        report, out_path = event_radar.run_event_radar(max_stocks=req.max_stocks, save_report=True)
        md = out_path.read_text(encoding="utf-8", errors="ignore") if out_path and out_path.is_file() else ""
        return _safe_json({"file": out_path.name if out_path else "", "report": report, "markdown": md})
    finally:
        _RUN_LOCK.release()


@app.post("/api/audit/run")
def api_run_cross_source_audit(req: AuditRunRequest):
    if not req.confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation required (confirm=true).")
    if not _RUN_LOCK.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="Browser mutex busy; try again shortly.")
    try:
        raw_tickers = [
            re.sub(r"[^A-Z0-9._-]+", "", t.strip().upper())
            for t in (req.tickers or "").split(",")
            if t.strip()
        ]
        res = audit_report.run_audit(tickers=raw_tickers or None, max_stocks=req.max_stocks)
        return _safe_json(res)
    finally:
        _RUN_LOCK.release()


# ---------------------------------------------------------------------------
# Thesis Registry / Sell State endpoints (read-only GETs + confirm-gated actions)
# ---------------------------------------------------------------------------


def _journal_has_table(name: str) -> bool:
    if not JOURNAL_DB.is_file():
        return False
    try:
        with open_db_ro(JOURNAL_DB) as conn:
            row = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (str(name),)).fetchone()
            return row is not None
    except Exception:
        return False


def _theses_position_map() -> dict[str, dict[str, Any]]:
    if not JOURNAL_DB.is_file() or not _journal_has_table("tracked_positions"):
        return {}
    try:
        with open_db_ro(JOURNAL_DB) as conn:
            rows = conn.execute("SELECT * FROM tracked_positions ORDER BY ticker ASC").fetchall()
        out: dict[str, dict[str, Any]] = {}
        for r in rows:
            d = dict(r)
            for src, dst in (("flags_json", "flags"), ("thesis_flags_json", "thesis_flags")):
                try:
                    d[dst] = json.loads(d.get(src) or "[]")
                    if not isinstance(d[dst], list):
                        d[dst] = []
                except Exception:
                    d[dst] = []
            if not d.get("track_mode"):
                d["track_mode"] = "paper"
            tk = str(d.get("ticker") or "").strip().upper()
            if tk:
                out[tk] = d
        return out
    except Exception as exc:
        logger.warning("Failed to load bench positions for theses: %s", exc)
        return {}


def _thesis_ev_payload(thesis: dict[str, Any], position: dict[str, Any] | None) -> dict[str, Any]:
    try:
        from tl_tools.core.expectancy import build_thesis_ev

        ltp = (position or {}).get("last_ltp")
        if ltp is None:
            ltp = thesis.get("entry_ltp")
        ver = thesis.get("verification") if isinstance(thesis.get("verification"), dict) else {}
        ev = build_thesis_ev(
            thesis,
            ltp=ltp,
            coverage_pct=ver.get("coverage_pct"),
            verification_status=thesis.get("verification_status"),
            calibration_status="PRIOR_ONLY",
        )
        ev["ltp_used"] = ltp
        ev["ltp_source"] = "tracked_position.last_ltp" if (position or {}).get("last_ltp") is not None else "thesis.entry_ltp"
        return ev
    except Exception:
        logger.warning("Thesis EV computation failed for %s", thesis.get("thesis_id"))
        return {"status": "INCOMPLETE", "issues": ["EV_COMPUTE_ERROR"], "ev_return_pct": None, "ev_excess_pct": None}


def _thesis_readonly_suggestions(thesis: dict[str, Any], position: dict[str, Any] | None) -> tuple[list[dict[str, Any]], str]:
    if not position:
        return [], "NO_TRACKED_POSITION"
    try:
        from tl_tools.core.thesis_tracker import evaluate_thesis_state

        executed: list[str] = []
        executed_details: list[str] = []
        try:
            pos_tid = str(position.get("thesis_id") or thesis.get("thesis_id") or "")
            with open_db_ro(JOURNAL_DB) as conn:
                rows = conn.execute(
                    "SELECT rule_key, detail_key FROM position_events WHERE ticker = ? AND event_type = 'USER_TRIM' AND thesis_id = ?",
                    (str(thesis.get("ticker") or "").upper(), pos_tid),
                ).fetchall()
                executed = sorted({str(r[0]) for r in rows if r[0]})
                executed_details = sorted({str(r[1]) for r in rows if r[1]})
        except Exception:
            executed = []
            executed_details = []
        evidence = {
            "as_of": position.get("last_eod_date") or "",
            "close": position.get("last_ltp"),
            "ltp": position.get("last_ltp"),
            "dma_20": position.get("dma_20"),
            "dma_50": position.get("dma_50"),
            "dma_200": position.get("dma_200"),
            "rsi_14": position.get("rsi_14"),
            "peak_since_entry": position.get("peak_since_entry"),
            "return_since_entry_pct": position.get("pnl_pct"),
            "fundamentals_as_of": position.get("last_fundamental_audit_date") or "",
            "flow_state": "UNKNOWN",
            "kpi_observations": [],
            "rotation_candidates": [],
            "executed_rule_keys": executed,
            "executed_detail_keys": executed_details,
            "corp_action_suspect": "CORP_ACTION_ADJUST_NEEDED" in (position.get("thesis_flags") or []) or str(position.get("data_status") or "").upper() == "CHECK_CORP_ACTION",
        }
        pos_eval = dict(position)
        pos_eval["thesis_status"] = position.get("thesis_status") or thesis.get("status") or ""
        pos_eval["executed_rule_keys"] = executed
        pos_eval["executed_detail_keys"] = executed_details
        res = evaluate_thesis_state(thesis, pos_eval, evidence, [], {}, None)
        return list(res.get("suggested_actions") or []), "read_only_recompute_stored_eod"
    except Exception:
        logger.warning("Thesis read-only suggestion evaluation failed for %s", thesis.get("thesis_id"))
        return [], "EVAL_ERROR"


def _thesis_event_count(ticker: str) -> int:
    if not JOURNAL_DB.is_file() or not _journal_has_table("events"):
        return 0
    try:
        with open_db_ro(JOURNAL_DB) as conn:
            row = conn.execute("SELECT COUNT(*) FROM events WHERE UPPER(ticker) = ?", (str(ticker or "").upper(),)).fetchone()
            return int(row[0] or 0) if row else 0
    except Exception:
        return 0


def _thesis_position_summary(position: dict[str, Any] | None) -> dict[str, Any]:
    if not position:
        return {"tracked": False}
    return {
        "tracked": True,
        "bench_state": position.get("bench_state"),
        "qty": position.get("qty"),
        "avg_cost": position.get("avg_cost"),
        "last_ltp": position.get("last_ltp"),
        "last_eod_date": position.get("last_eod_date"),
        "realized_pnl_inr": position.get("realized_pnl_inr"),
        "unrealized_pnl_inr": position.get("unrealized_pnl_inr"),
        "pnl_pct": position.get("pnl_pct"),
        "alpha_since_entry_pct": position.get("alpha_since_entry_pct"),
        "benchmark_entry_px": position.get("benchmark_entry_px"),
        "track_mode": position.get("track_mode") or "paper",
        "thesis_status": position.get("thesis_status") or "",
        "thesis_status_pending": position.get("thesis_status_pending") or "",
        "thesis_status_streak": position.get("thesis_status_streak") or 0,
        "thesis_last_eval_date": position.get("thesis_last_eval_date") or "",
        "thesis_flags": list(position.get("thesis_flags") or []),
    }


def _thesis_summary(thesis: dict[str, Any], position: dict[str, Any] | None) -> dict[str, Any]:
    ev = _thesis_ev_payload(thesis, position)
    suggestions, src = _thesis_readonly_suggestions(thesis, position)
    catalysts = [c for c in (thesis.get("catalysts") or []) if isinstance(c, dict)]
    next_cat = next((c for c in catalysts if str(c.get("status") or "PENDING").upper() == "PENDING"), None)
    return {
        "thesis_id": thesis.get("thesis_id"),
        "ticker": thesis.get("ticker"),
        "stock_name": thesis.get("stock_name", ""),
        "sector": thesis.get("sector", ""),
        "horizon": thesis.get("horizon", "long_term"),
        "lens": thesis.get("lens", ""),
        "status": thesis.get("status", ""),
        "version": thesis.get("version", 1),
        "origin": thesis.get("origin", ""),
        "verification_status": thesis.get("verification_status", ""),
        "entry_ltp": thesis.get("entry_ltp"),
        "updated_at": thesis.get("updated_at", ""),
        "key_thesis": thesis.get("key_thesis", ""),
        "variant_perception": thesis.get("variant_perception", ""),
        "confidence": ev.get("ev_confidence") or "",
        "ev": ev,
        "next_catalyst": next_cat,
        "suggestions": suggestions,
        "suggestions_source": src,
        "pending_status": (position or {}).get("thesis_status_pending") or "",
        "streak": int((position or {}).get("thesis_status_streak") or 0),
        "flags": list((position or {}).get("thesis_flags") or []),
        "data_status": (position or {}).get("data_status") or "OK",
        "position": _thesis_position_summary(position),
        "events_count": _thesis_event_count(str(thesis.get("ticker") or "")),
    }


@app.get("/api/theses")
def api_get_theses(
    status: str = Query(default=""),
    ticker: str = Query(default=""),
    limit: int = Query(default=50, ge=1, le=200),
    include_archived: bool = Query(default=False),
):
    from tl_tools.core.thesis import STATUSES as THESIS_STATUSES, ThesisStore

    errors: list[str] = []
    st_u = str(status or "").strip().upper()
    if st_u and st_u not in THESIS_STATUSES:
        raise HTTPException(status_code=400, detail=f"Unknown thesis status: {status}")
    tk = str(ticker or "").strip().upper()
    if tk and not re.match(r"^[A-Z0-9._-]{1,24}$", tk):
        raise HTTPException(status_code=400, detail="Invalid ticker filter.")
    theses: list[dict[str, Any]] = []
    if JOURNAL_DB.is_file() and _journal_has_table("theses"):
        try:
            store = ThesisStore(JOURNAL_DB, ensure_schema=False)
            raw = store.list_theses(ticker=tk or None, status=st_u or None, limit=max(limit, 200))
            if not include_archived and not st_u:
                raw = [t for t in raw if str(t.get("status") or "").upper() != "ARCHIVED"]
            raw = raw[:limit]
            positions = _theses_position_map()
            for t in raw:
                theses.append(_thesis_summary(t, positions.get(str(t.get("ticker") or "").upper())))
        except Exception:
            logger.warning("Theses store read failed", exc_info=True)
            errors.append("theses: THESIS_STORE_ERROR")
    counts_by_status: dict[str, int] = {}
    for t in theses:
        s = str(t.get("status") or "")
        counts_by_status[s] = counts_by_status.get(s, 0) + 1
    return _safe_json({
        "theses": theses,
        "counts": {"by_status": counts_by_status},
        "filters": {"status": st_u, "ticker": tk, "limit": limit, "include_archived": include_archived},
        "errors": errors,
    })


@app.get("/api/events")
def api_get_events(
    ticker: str = Query(default=""),
    since: str = Query(default=""),
    source: str = Query(default=""),
    verified_only: bool = Query(default=False),
    limit: int = Query(default=100, ge=1, le=500),
):
    from tl_tools.core.events import SOURCE_RELIABILITY, EventStore

    errors: list[str] = []
    tk = str(ticker or "").strip().upper()
    if tk and not re.match(r"^[A-Z0-9._-]{1,24}$", tk):
        raise HTTPException(status_code=400, detail="Invalid ticker filter.")
    since_s = str(since or "").strip()
    if since_s:
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", since_s):
            raise HTTPException(status_code=400, detail="Invalid since date (expected YYYY-MM-DD).")
        try:
            datetime.strptime(since_s, "%Y-%m-%d")
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid since date (expected YYYY-MM-DD).")
    src = str(source or "").strip().lower()
    if src:
        if not re.match(r"^[a-z_]{1,30}$", src):
            raise HTTPException(status_code=400, detail="Invalid source filter.")
        if src not in SOURCE_RELIABILITY:
            raise HTTPException(status_code=400, detail=f"Unknown source filter: {src}")

    rows: list[dict[str, Any]] = []
    has_events_table = False
    if JOURNAL_DB.is_file():
        try:
            with open_db_ro(JOURNAL_DB) as conn:
                has_events_table = (
                    conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='events'").fetchone() is not None
                )
        except Exception:
            logger.warning("Events registry open failed", exc_info=True)
            errors.append("events: EVENT_STORE_ERROR")
    if has_events_table:
        try:
            store = EventStore(JOURNAL_DB, ensure_schema=False)
            rows = store.list_events(
                ticker=tk or None,
                since=since_s or None,
                source=src or None,
                verified_only=bool(verified_only),
                limit=int(limit),
            )
            for row in rows:
                row["context_only"] = bool(
                    str(row.get("extraction_method") or "") == "llm_residual" and not row.get("verified")
                )
        except Exception:
            logger.warning("Event store read failed", exc_info=True)
            rows = []
            errors.append("events: EVENT_STORE_ERROR")
    return _safe_json(
        {
            "events": rows,
            "count": len(rows),
            "filters": {
                "ticker": tk,
                "since": since_s,
                "source": src,
                "verified_only": bool(verified_only),
                "limit": int(limit),
            },
            "errors": errors,
        }
    )


@app.get("/api/theses/{thesis_id}")
def api_get_thesis(thesis_id: str):
    from tl_tools.core.thesis import ThesisStore

    tid = str(thesis_id or "").strip()
    errors: list[str] = []
    if tid and not re.match(r"^[A-Za-z0-9._-]{1,64}$", tid):
        raise HTTPException(status_code=400, detail="Invalid thesis_id.")
    if not tid or not JOURNAL_DB.is_file() or not _journal_has_table("theses"):
        raise HTTPException(status_code=404, detail="Thesis not found.")
    try:
        store = ThesisStore(JOURNAL_DB, ensure_schema=False)
        thesis = store.get_thesis(tid)
    except Exception:
        logger.warning("Thesis store read failed for %s", tid, exc_info=True)
        raise HTTPException(status_code=500, detail="Thesis store error")
    if thesis is None:
        raise HTTPException(status_code=404, detail="Thesis not found.")
    if thesis.get("json_errors"):
        errors.append(f"corrupt_json_columns={thesis['json_errors']}")
    positions = _theses_position_map()
    ticker = str(thesis.get("ticker") or "").upper()
    position = positions.get(ticker)
    summary = _thesis_summary(thesis, position)
    events: list[dict[str, Any]] = []
    linked_events: list[dict[str, Any]] = []
    try:
        from tl_tools.core.events import EventStore

        if _journal_has_table("events"):
            ev_store = EventStore(JOURNAL_DB, ensure_schema=False)
            since = str(thesis.get("knowledge_time") or thesis.get("valid_time") or "")[:10] or None
            if _journal_has_table("event_thesis_links"):
                join_errors: list[str] = []
                events = ev_store.list_events_for_thesis(tid, ticker=ticker, since=since, limit=100, errors_out=join_errors)
                for code in join_errors:
                    errors.append(f"events: {code}")
            else:
                events = ev_store.list_events(ticker=ticker, since=since, limit=100)
                for ev in events:
                    ev["linked"] = False
                    ev["link"] = None
                errors.append("events: LINKS_TABLE_MISSING")
            for ev in events:
                ev["context_only"] = bool(
                    str(ev.get("extraction_method") or "") == "llm_residual" and not ev.get("verified")
                )
            linked_events = [ev for ev in events if ev.get("linked")]
    except Exception:
        logger.warning("Event store read failed for %s", ticker, exc_info=True)
        errors.append("events: EVENT_STORE_ERROR")
    try:
        history = store.list_status_history(tid)
    except Exception:
        history = []
        logger.warning("Thesis status history read failed for %s", tid, exc_info=True)
        errors.append("status_history: THESIS_STORE_ERROR")
    outcomes: list[dict[str, Any]] = []
    try:
        outcomes = store.get_outcomes_for_thesis(tid)
        if getattr(store, "last_error", None):
            logger.warning("Thesis outcomes read failed for %s: %s", tid, store.last_error)
            errors.append(f"outcomes: {store.last_error}")
    except Exception:
        logger.warning("Thesis outcomes read failed for %s", tid, exc_info=True)
        errors.append("outcomes: THESIS_STORE_ERROR")
    return _safe_json({
        "thesis": {
            "thesis_id": thesis.get("thesis_id"),
            "ticker": thesis.get("ticker"),
            "stock_name": thesis.get("stock_name", ""),
            "sector": thesis.get("sector", ""),
            "horizon": thesis.get("horizon", "long_term"),
            "lens": thesis.get("lens", ""),
            "status": thesis.get("status", ""),
            "version": thesis.get("version", 1),
            "key_thesis": thesis.get("key_thesis", ""),
            "variant_perception": thesis.get("variant_perception", ""),
            "verification": thesis.get("verification") or {},
            "verification_status": thesis.get("verification_status", ""),
            "created_at": thesis.get("created_at", ""),
            "updated_at": thesis.get("updated_at", ""),
            "knowledge_time": thesis.get("knowledge_time", ""),
            "valid_time": thesis.get("valid_time", ""),
            "thesis_hash": thesis.get("thesis_hash", ""),
            "origin": thesis.get("origin", ""),
            "source_thread": thesis.get("source_thread", ""),
            "run_date": thesis.get("run_date", ""),
            "entry_ltp": thesis.get("entry_ltp"),
        },
        "scenarios": thesis.get("scenarios") or [],
        "kpis": thesis.get("kpis") or [],
        "catalysts": thesis.get("catalysts") or [],
        "invalidation": thesis.get("invalidation") or [],
        "exit_rules": thesis.get("exit_rules") or [],
        "ev": summary["ev"],
        "events": events,
        "linked_events": linked_events,
        "events_linked_count": len(linked_events),
        "status_history": history,
        "outcomes": outcomes,
        "outcome_horizons": _safe_int_list(o.get("horizon_days") for o in outcomes if o.get("horizon_days") is not None),
        "position": summary["position"],
        "suggestions": summary["suggestions"],
        "suggestions_source": summary["suggestions_source"],
        "errors": errors,
    })


@app.post("/api/theses/{thesis_id}/action")
def api_thesis_action(thesis_id: str, req: ThesisActionRequest):
    from tl_tools.core.thesis import STATUSES as THESIS_STATUSES, ThesisStore

    if not req.confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation required (confirm=true).")
    tid = str(thesis_id or "").strip()
    if tid.lower() not in ("new", "create") and not re.match(r"^[A-Za-z0-9._-]{1,64}$", tid):
        raise HTTPException(status_code=400, detail="Invalid thesis_id.")
    if req.action == "create_from_eval":
        ticker = str(req.ticker or (tid if tid.lower() not in ("new", "create") else "")).strip().upper()
        if not ticker or not re.match(r"^[A-Z0-9._-]{1,24}$", ticker):
            raise HTTPException(status_code=400, detail="Valid ticker required for create_from_eval.")
        if not JOURNAL_DB.is_file():
            raise HTTPException(status_code=409, detail="No local evidence/evaluation for ticker; thesis not created.")
        payload = None
        row = None
        if isinstance(req.thesis_payload, dict) and req.thesis_payload:
            raw_payload = dict(req.thesis_payload)
            try:
                payload_size = len(json.dumps(raw_payload, ensure_ascii=False, default=str))
            except Exception:
                raise HTTPException(status_code=400, detail="Invalid thesis payload.")
            if payload_size > 16000:
                raise HTTPException(status_code=400, detail="Thesis payload too large.")
            p_ticker = str(raw_payload.get("ticker") or "").strip().upper()
            if p_ticker and p_ticker != ticker:
                raise HTTPException(status_code=400, detail="Payload ticker mismatch.")
            raw_payload["ticker"] = ticker
            for unsafe_key in ("thesis_id", "previous_thesis_id", "superseded_by", "conviction_score", "quant_score", "source_thread", "run_date"):
                raw_payload.pop(unsafe_key, None)
            raw_payload["origin"] = "manual_ui"
            raw_payload["verification_status"] = "UNVERIFIED"
            raw_payload["verification"] = {}
            raw_payload["llm_meta"] = {}
            payload = raw_payload
        else:
            try:
                if _journal_has_table("journal_entries"):
                    with open_db(JOURNAL_DB) as conn:
                        row = conn.execute(
                            "SELECT * FROM journal_entries WHERE UPPER(ticker) = ? ORDER BY id DESC LIMIT 1", (ticker,)
                        ).fetchone()
            except Exception:
                row = None
            if not row:
                raise HTTPException(status_code=409, detail="No local evidence/evaluation for ticker; thesis not created.")
        store = ThesisStore(JOURNAL_DB)
        existing = store.get_active_thesis(ticker)
        if existing:
            return _safe_json({"ok": True, "result": "exists", "thesis_id": existing["thesis_id"], "ticker": ticker, "errors": []})
        if payload is None:
            from tl_tools.core.thesis import build_deterministic_thesis

            rowd = dict(row)
            bundle = {"ticker": ticker, "metrics": rowd, "snapshot": {}}
            eval_item = {
                "ticker": ticker,
                "recommended_action": rowd.get("action"),
                "one_line_verdict": rowd.get("thesis") or rowd.get("biggest_risk") or f"Local journal thesis for {ticker}.",
                "conviction_score": rowd.get("conviction_score"),
                "invalidation_price": rowd.get("invalidation_price"),
                "target_price": rowd.get("target_price"),
                "entry_ltp": rowd.get("ltp_at_call"),
                "ltp_at_call": rowd.get("ltp_at_call"),
                "ltp": rowd.get("ltp_at_call"),
                "biggest_risk": rowd.get("biggest_risk") or "",
                "stock_name": rowd.get("stock_name") or "",
                "sector": rowd.get("sector") or "",
                "track": rowd.get("track"),
            }
            payload = build_deterministic_thesis(bundle, eval_item)
        try:
            with _THESIS_WRITE_LOCK:
                info = store.create_thesis(payload, reason="create_from_eval")
        except Exception:
            logger.warning("create_from_eval validation failed for %s", ticker, exc_info=True)
            raise HTTPException(status_code=400, detail="Invalid thesis payload.")
        try:
            with _THESIS_WRITE_LOCK:
                bench_tracker.BenchTracker(JOURNAL_DB)
                with open_db(JOURNAL_DB) as conn:
                    conn.execute(
                        "UPDATE tracked_positions SET thesis_id = ?, thesis_status = ? WHERE UPPER(ticker) = ? AND (thesis_id IS NULL OR thesis_id = '')",
                        (info.get("thesis_id"), info.get("status", "ACTIVE"), ticker),
                    )
                    conn.commit()
        except Exception:
            logger.warning("Thesis->bench link update failed for %s", ticker, exc_info=True)
        return _safe_json({
            "ok": True, "result": info.get("result"), "thesis_id": info.get("thesis_id"),
            "version": info.get("version"), "status": info.get("status"), "ticker": ticker, "errors": [],
        })
    if not JOURNAL_DB.is_file() or not _journal_has_table("theses"):
        raise HTTPException(status_code=404, detail="Thesis not found.")
    store = ThesisStore(JOURNAL_DB, ensure_schema=False)
    thesis = store.get_thesis(tid)
    if thesis is None:
        raise HTTPException(status_code=404, detail="Thesis not found.")
    bt = bench_tracker.BenchTracker(JOURNAL_DB)
    try:
        if req.action == "ack":
            with _THESIS_WRITE_LOCK:
                res = bt.ack_thesis(tid, note=req.note, rule_key=req.rule_key, detail_key=req.detail_key)
            res["errors"] = []
            return _safe_json(res)
        if req.action == "override_status":
            if not req.status or req.status not in THESIS_STATUSES or not str(req.note or "").strip():
                raise HTTPException(status_code=400, detail="status and non-empty note required for override_status.")
            with _THESIS_WRITE_LOCK:
                res = bt.override_thesis(tid, req.status, note=req.note)
            res["ok"] = True
            res["override_logged"] = True
            res["to_status"] = res.get("status", req.status)
            res["errors"] = []
            return _safe_json(res)
        if req.action == "note":
            if not str(req.note or "").strip():
                raise HTTPException(status_code=400, detail="Non-empty note required.")
            now_iso = datetime.now().isoformat(timespec="seconds")
            with _THESIS_WRITE_LOCK:
                with open_db(JOURNAL_DB) as conn:
                    cur = conn.execute(
                        "INSERT INTO position_events (ticker, event_date, event_type, from_state, to_state, price, detail, alert_sent, thesis_id, rule_key, detail_key) VALUES (?, ?, 'THESIS_NOTE', ?, ?, ?, ?, 0, ?, ?, ?)",
                        (
                            str(thesis.get("ticker") or "").upper(), now_iso, str(thesis.get("status") or ""),
                            str(thesis.get("status") or ""), thesis.get("entry_ltp"), str(req.note)[:240],
                            tid, req.rule_key, req.detail_key,
                        ),
                    )
                    conn.commit()
                    eid = cur.lastrowid
            return _safe_json({"ok": True, "action": "note", "thesis_id": tid, "event_id": eid, "errors": []})
        raise HTTPException(status_code=400, detail="Unsupported thesis action.")
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


# ---------------------------------------------------------------------------
# Persistent Tracking Bench endpoints (0 LLM tokens, Upstox V3 EOD only)
# ---------------------------------------------------------------------------


def _portfolio_overview(tickers: list[str] | None = None, as_of: str | None = None) -> dict[str, Any]:
    """Read-only Phase 6 portfolio overview (no DB writes, no schema creation, no network)."""
    errors: list[str] = []
    pf = portfolio_mod.load_portfolio()
    book = bench_tracker.read_bench_book(JOURNAL_DB, tickers=tickers)
    theses: list[dict[str, Any]] = []
    if JOURNAL_DB.is_file() and _journal_has_table("theses"):
        try:
            from tl_tools.core.thesis import ThesisStore

            theses = ThesisStore(JOURNAL_DB, ensure_schema=False).list_theses(limit=500)
        except Exception as exc:
            logger.warning("Portfolio overview thesis read failed: %s", exc)
            errors.append(f"theses: {type(exc).__name__}")
    try:
        bench_ctx = benchmark_mod.read_nifty500_proxy_close(as_of)
    except Exception as exc:
        bench_ctx = {
            "symbol": "NIFTY500_PROXY", "is_tri": False,
            "basis": "upstox_nifty500_price_index_cached", "price": None, "date": "",
            "source": "unavailable", "cache_age_hours": None, "stale": False,
            "warning": benchmark_mod.NIFTY500_PROXY_WARNING,
            "errors": [f"benchmark:{type(exc).__name__}"],
        }
        errors.append(f"benchmark: {type(exc).__name__}")
    try:
        gate = validation_mod.compute_forward_validation_gate(REVIEWS_JSON_PATH)
    except Exception as exc:
        gate = {"status": "PAPER_ONLY", "paper_mode": True, "matured_reviews": 0,
                "min_required": validation_mod.MIN_MATURED_FOR_EDGE, "errors": [str(exc)]}
    overview = portfolio_analytics.build_portfolio_overview(
        pf,
        book,
        theses,
        benchmark_ctx=bench_ctx,
        as_of=as_of,
        tickers=tickers,
        validation_gate=gate,
    )
    if errors:
        overview["errors"] = list(overview.get("errors") or []) + errors
    return overview


@app.get("/api/bench")
def api_get_bench(state: str = Query(default=""), include_archived: bool = Query(default=False)):
    if not JOURNAL_DB.is_file() or not _journal_has_table("tracked_positions"):
        overview = _portfolio_overview()
        return _safe_json({
            "positions": [], "counts": {}, "thesis_counts": {}, "total_active": 0,
            "cap": bench_tracker.DEFAULT_BENCH_CAP, "issue_count": 0,
            "custom_triggers_fired": 0, "last_check_at": "",
            "proven_signals": {
                "counts": {"pb_52wh_10_20": 0, "pb_rsi_oversold": 0, "mom_lv_top15": 0, "ram_high": 0, "dip_10_pct": 0},
                "covered": 0, "ranked_count": 0, "total": 0, "top_mom_lv": [], "evidence_note": "",
            },
            "errors": list(overview.get("errors") or []),
            "portfolio_analytics": {k: v for k, v in overview.items() if k != "positions"},
        })
    bt = bench_tracker.BenchTracker(JOURNAL_DB, ensure_schema=False)
    all_active = bt.list_positions(include_archived=False)
    counts: dict[str, int] = {}
    issue_count = 0
    custom_fired_count = 0
    last_check_at = ""
    for p in all_active:
        st = str(p.get("bench_state") or "UNKNOWN")
        counts[st] = counts.get(st, 0) + 1
        raw_ds = str(p.get("data_status") or "").strip()
        if raw_ds != "OK":
            issue_count += 1
        if "CUSTOM_TRIGGER_FIRED" in (p.get("flags") or []):
            custom_fired_count += 1
        u = str(p.get("updated_at") or "")
        if u > last_check_at:
            last_check_at = u
    rows = bt.list_positions(state=state or None, include_archived=include_archived)
    errors: list[str] = []
    thesis_counts: dict[str, int] = {}
    for r in rows:
        if not str(r.get("data_status") or "").strip():
            r["data_status"] = "UNKNOWN"
        raw_tr = r.get("trigger_rule_json")
        if isinstance(raw_tr, str) and raw_tr.strip():
            try:
                r["trigger_rule"] = json.loads(raw_tr)
            except Exception:
                r["trigger_rule"] = None
                errors.append(f"{r.get('ticker', '?')}: corrupt trigger_rule_json")
        th_st = str(r.get("thesis_status") or "").strip().upper()
        if th_st:
            thesis_counts[th_st] = thesis_counts.get(th_st, 0) + 1
    overview = _portfolio_overview()
    pa_rows = {str(x.get("ticker") or "").upper(): x for x in (overview.get("positions") or []) if isinstance(x, dict)}
    for r in rows:
        pr = pa_rows.get(str(r.get("ticker") or "").upper())
        if not pr:
            continue
        r["paper_cost_basis_inr"] = pr.get("paper_cost_basis_inr")
        r["paper_market_value_inr"] = pr.get("paper_market_value_inr")
        r["benchmark_ret_pct"] = pr.get("benchmark_ret_pct")
        r["alpha_vs_nifty500_proxy_pct"] = pr.get("alpha_vs_nifty500_proxy_pct")
        r["thesis_expected_return_pct"] = pr.get("thesis_expected_return_pct")
        r["thesis_ev_status"] = pr.get("thesis_ev_status")
        r["thesis_weight_pct"] = pr.get("thesis_weight_pct")
        r["weight_source"] = pr.get("weight_source")
        r["excluded_from_paper_book"] = bool(pr.get("excluded_from_paper_book"))
        r["analytics_flags"] = list(dict.fromkeys((pr.get("analytics_flags") or []) + (pr.get("flags") or [])))
    for e in overview.get("errors") or []:
        if e not in errors:
            errors.append(str(e))
    proven_summary: dict[str, Any] = {
        "counts": {"pb_52wh_10_20": 0, "pb_rsi_oversold": 0, "mom_lv_top15": 0, "ram_high": 0, "dip_10_pct": 0},
        "covered": 0,
        "ranked_count": 0,
        "total": len(all_active),
        "top_mom_lv": [],
        "evidence_note": "",
    }
    try:
        from tl_tools.approved import upstox_data
        from tl_tools.core import proven_signals

        nse_map = upstox_data.load_nse_instrument_map()
        nse_isin_map, bse_isin_map = bench_tracker._load_csv_isin_maps()
        bars_by_tk: dict[str, list[dict[str, Any]]] = {}
        active_tks = [str(p.get("ticker") or "").strip().upper() for p in all_active if p.get("ticker")]
        for tk in active_tks:
            is_bse_num = tk.isdigit()
            if is_bse_num:
                bse_isin = bse_isin_map.get(tk)
                inst_key = f"BSE_EQ|{bse_isin}" if bse_isin else None
            else:
                inst_key = upstox_data.resolve_instrument_key(tk, isin=nse_isin_map.get(tk), instrument_map=nse_map)
            if not inst_key:
                continue
            bars, _ = proven_signals.load_latest_cached_candles(CACHE_DB, inst_key, min_bars=1)
            if bars:
                bars_by_tk[tk] = bars
        ps_res = proven_signals.compute_bench_proven_signals(bars_by_tk, top_k=15)
        by_tk = ps_res.get("by_ticker") or {}
        for r in rows:
            tk_u = str(r.get("ticker") or "").strip().upper()
            if tk_u in by_tk:
                r["proven_signals"] = by_tk[tk_u]
        proven_summary = {
            "counts": ps_res.get("counts") or {},
            "covered": ps_res.get("covered", 0),
            "ranked_count": ps_res.get("ranked_count", 0),
            "total": len(all_active),
            "top_mom_lv": (ps_res.get("ranked_mom_lv") or [])[:8],
            "evidence_note": ps_res.get("evidence_note") or "",
        }
    except Exception as exc:
        logger.warning("Failed computing bench proven signals: %s", exc)
        errors.append(f"proven_signals: {exc}")
    analytics = {k: v for k, v in overview.items() if k != "positions"}
    return _safe_json(
        {
            "positions": rows,
            "counts": counts,
            "thesis_counts": thesis_counts,
            "total_active": len(all_active),
            "cap": bench_tracker.DEFAULT_BENCH_CAP,
            "issue_count": issue_count,
            "custom_triggers_fired": custom_fired_count,
            "last_check_at": last_check_at,
            "proven_signals": proven_summary,
            "errors": errors,
            "portfolio_analytics": analytics,
        }
    )


@app.post("/api/bench/sync")
def api_bench_sync(req: ConfirmRequest | None = None):
    if not (req or ConfirmRequest()).confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation required (confirm=true).")
    bt = bench_tracker.BenchTracker(JOURNAL_DB)
    return _safe_json(bt.sync_from_journal())


@app.post("/api/bench/check")
def api_bench_check(req: BenchCheckRequest):
    if not req.confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation required (confirm=true).")
    bt = bench_tracker.BenchTracker(JOURNAL_DB)
    regime = bench_tracker._detect_current_regime()
    res = bt.run_check(regime_stance=regime, send_telegram=req.send_telegram)
    return _safe_json({**res, "regime": regime})


@app.get("/api/bench/{ticker}/events")
def api_bench_events(ticker: str):
    if not JOURNAL_DB.is_file() or not _journal_has_table("position_events"):
        sym = re.sub(r"[^A-Z0-9._-]+", "", ticker.strip().upper())
        return _safe_json({"ticker": sym, "events": []})
    bt = bench_tracker.BenchTracker(JOURNAL_DB, ensure_schema=False)
    sym = re.sub(r"[^A-Z0-9._-]+", "", ticker.strip().upper())
    return _safe_json({"ticker": sym, "events": bt.get_events(sym)})


@app.post("/api/bench/{ticker}/action")
def api_bench_action(ticker: str, req: BenchActionRequest):
    if not req.confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation required (confirm=true).")
    bt = bench_tracker.BenchTracker(JOURNAL_DB)
    sym = re.sub(r"[^A-Z0-9._-]+", "", ticker.strip().upper())
    try:
        with _THESIS_WRITE_LOCK:
            res = bt.apply_user_action(
                sym,
                req.action,
                price=req.price,
                entry_date=req.entry_date,
                horizon=req.horizon,
                note=req.note,
                qty=req.qty,
                trim_pct=req.trim_pct,
                rule_key=req.rule_key,
                detail_key=req.detail_key,
                thesis_status=req.thesis_status,
                track_mode=req.track_mode,
                fees_inr=req.fees_inr,
                benchmark_entry_px=req.benchmark_entry_px,
                dedupe_key=req.dedupe_key,
            )
        return _safe_json(res)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/stocks/{ticker}/research")
def api_single_stock_research(ticker: str, req: SingleResearchRequest):
    """Manual button-triggered single-stock deep research (never mutates watchlists)."""
    if not req.confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation required (confirm=true).")
    sym = re.sub(r"[^A-Z0-9._-]+", "", ticker.strip().upper())
    if not sym:
        raise HTTPException(status_code=400, detail="Valid ticker required.")
    if not _RUN_LOCK.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="Browser mutex busy; another scan or probe is running.")
    try:
        res = single_stock_research.research_single_stock(
            sym,
            horizon=req.horizon,
            use_llm=req.use_llm,
            save_report=True,
            persist_journal=True,
        )
        if res.get("status") == "auth_required":
            raise HTTPException(status_code=401, detail=res.get("message") or "Trendlyne login required in Chrome window.")
        return _safe_json(res)
    finally:
        _RUN_LOCK.release()


def _read_cache_entry_with_meta(key: str) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    meta = {"key": key, "present": False, "age_hours": None, "cached_at": "", "expired": False, "expired_mins": None}
    if not CACHE_DB.is_file():
        return None, meta
    try:
        with open_db_ro(CACHE_DB, timeout=5.0, row_factory=False) as conn:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(cache_entries)").fetchall()}
            sel = "payload_json, created_at, expires_at" if "expires_at" in cols else "payload_json, created_at, NULL"
            row = conn.execute(f"SELECT {sel} FROM cache_entries WHERE key = ?", (key,)).fetchone()
        if not row:
            return None, meta
        payload = json.loads(row[0])
        ca = float(row[1]) if row[1] else None
        exp = float(row[2]) if row[2] is not None else None
        now = time.time()
        expired = bool(exp is not None and exp <= now)
        exp_mins = round((now - exp) / 60.0) if expired and exp is not None else None
        meta = {
            "key": key,
            "present": True,
            "age_hours": round(max(0.0, (now - ca) / 3600.0), 1) if ca else None,
            "cached_at": datetime.fromtimestamp(ca).isoformat(timespec="minutes") if ca else "",
            "expired": expired,
            "expired_mins": exp_mins,
        }
        return payload, meta
    except Exception as exc:
        logger.warning("Failed reading cache entry %s: %s", key, exc)
        meta["error"] = str(exc)
        return None, meta


class PortfolioHoldingIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ticker: str = Field(min_length=1, max_length=24, pattern=r"^[A-Za-z0-9._-]+$")
    sector: str = Field(default="", max_length=48)
    # Legacy numeric fields remain permissive at the model layer and are sanitized to
    # None in api_save_portfolio (preserves pre-Phase-6 tolerance of NaN/negative inputs).
    weight_pct: float | None = None
    value_inr: float | None = None
    qty: float | None = None
    avg_price: float | None = None
    risk_pct: float | None = None
    entry_date: str | None = None
    stop_price: float | None = Field(default=None, gt=0, le=1_000_000_000, allow_inf_nan=False)
    thesis_id: str | None = Field(default=None, max_length=64, pattern=r"^[A-Za-z0-9._:-]*$")
    correlation_group: str | None = Field(default=None, max_length=32, pattern=r"^[A-Za-z0-9 _.-]*$")

    @field_validator("entry_date")
    @classmethod
    def _valid_entry_date(cls, value: str | None) -> str | None:
        if value is None or str(value).strip() == "":
            return None
        s = str(value).strip()
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
            raise ValueError("entry_date must be a valid YYYY-MM-DD date")
        try:
            d = date.fromisoformat(s)
        except ValueError as exc:
            raise ValueError("entry_date must be a valid YYYY-MM-DD date") from exc
        if d < date(1990, 1, 1) or d > date.today() + timedelta(days=1):
            raise ValueError("entry_date must be between 1990-01-01 and today")
        return d.isoformat()


class PortfolioSaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    total_capital_inr: float | None = Field(default=None, ge=0, le=1_000_000_000_000, allow_inf_nan=False)
    cash_pct: float | None = Field(default=None, ge=0, le=100, allow_inf_nan=False)
    current_drawdown_pct: float | None = Field(default=None, ge=0, le=100, allow_inf_nan=False)
    risk_per_trade_pct: float = Field(default=0.75, ge=0.05, le=5.0, allow_inf_nan=False)
    max_single_weight_pct: float = Field(default=10.0, ge=1.0, le=50.0, allow_inf_nan=False)
    max_sector_weight_pct: float = Field(default=25.0, ge=5.0, le=100.0, allow_inf_nan=False)
    max_positions: int = Field(default=15, ge=1, le=100)
    min_cash_pct: float = Field(default=10.0, ge=0.0, le=95.0, allow_inf_nan=False)
    max_correlation_cluster_pct: float | None = Field(default=None, ge=5.0, le=100.0, allow_inf_nan=False)
    max_portfolio_heat_pct: float | None = Field(default=None, ge=0.5, le=20.0, allow_inf_nan=False)
    holdings: list[PortfolioHoldingIn] = Field(default_factory=list, max_length=200)
    confirm: bool = False
    replace_corrupt: bool = False


class PortfolioHoldingPatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entry_date: str | None = None
    stop_price: float | None = Field(default=None, gt=0, le=1_000_000_000, allow_inf_nan=False)
    thesis_id: str | None = Field(default=None, max_length=64)
    correlation_group: str | None = Field(default=None, max_length=32)
    confirm: bool = False


class UpstoxTokenUpdateRequest(BaseModel):
    token: str = Field(min_length=10, max_length=2000)
    verify: bool = True
    confirm: bool = False


class MarketRefreshRequest(BaseModel):
    include_pulse: bool = False
    confirm: bool = False


@app.get("/api/market")
def api_get_market(ticker: str = Query(default="")):
    """Read-only snapshot of all cached market-context modules (0 network/CDP calls on load)."""
    from tl_tools.approved import asm_gsm_guard, upcoming_events
    from tl_tools.core.rules import compute_market_regime, get_regime_playbook

    pulse, mp_meta = _read_cache_entry_with_meta("market_pulse:latest")
    macro, mc_meta = _read_cache_entry_with_meta("global_macro:latest")
    mmi, mmi_meta = _read_cache_entry_with_meta("ext_sentiment:tickertape_mmi")
    cnn, cnn_meta = _read_cache_entry_with_meta("ext_sentiment:cnn_fear_greed")
    asm, asm_meta = _read_cache_entry_with_meta("asm_gsm:active_list")
    ue, ue_meta = _read_cache_entry_with_meta("nse:upcoming_event_calendar")
    insights, ins_meta = _read_cache_entry_with_meta("events:market_insights:hype=0")
    rapid, rap_meta = _read_cache_entry_with_meta("events:rapid_results")

    errors: list[str] = []
    for lbl, m in (
        ("market_pulse", mp_meta), ("global_macro", mc_meta),
        ("tickertape_mmi", mmi_meta), ("cnn_fear_greed", cnn_meta),
        ("asm_gsm", asm_meta), ("upcoming_events", ue_meta),
    ):
        if m.get("error"):
            errors.append(f"{lbl}: {m['error']}")

    # Backfill Upstox-derived internals (nifty_trend, broad_indices, sector_rotation) from latest real checkpoint
    enriched_pulse = dict(pulse) if isinstance(pulse, dict) else {}
    internals_source = "market_pulse_cache" if enriched_pulse.get("nifty_trend") else ""
    if not enriched_pulse.get("nifty_trend") or not enriched_pulse.get("sector_rotation"):
        tids = _list_thread_ids()
        if tids and config.CHECKPOINTS_DB.is_file():
            cp_conn = None
            try:
                cp_conn, saver = _open_checkpoints()
                app_ro = graph.build_graph(checkpointer=saver)
                for tid in tids[:5]:
                    st_mp = (app_ro.get_state({"configurable": {"thread_id": tid}}).values or {}).get("market_pulse") or {}
                    if isinstance(st_mp, dict) and (st_mp.get("nifty_trend") or st_mp.get("sector_rotation")):
                        for fld in ("nifty_trend", "broad_indices", "broad_indices_as_of", "sector_rotation", "india_vix", "india_vix_chg_5d_pct"):
                            if not enriched_pulse.get(fld) and st_mp.get(fld) is not None:
                                enriched_pulse[fld] = st_mp[fld]
                        internals_source = f"checkpoint:{tid}"
                        break
            except Exception as exc:
                logger.warning("Failed reading market internals from latest checkpoint: %s", exc)
            finally:
                if cp_conn is not None:
                    cp_conn.close()

    regime = None
    regime_playbook = None
    if enriched_pulse:
        p_copy = dict(enriched_pulse)
        if macro and not p_copy.get("global_macro"):
            p_copy["global_macro"] = macro
        if mmi and not p_copy.get("tickertape_mmi"):
            p_copy["tickertape_mmi"] = mmi
        if cnn and not p_copy.get("cnn_fear_greed"):
            p_copy["cnn_fear_greed"] = cnn
        try:
            regime = compute_market_regime(p_copy)
            hyst, _ = _read_cache_entry_with_meta("meta:regime_hysteresis")
            if isinstance(hyst, dict) and hyst.get("confirmed"):
                regime["raw_sub_regime"] = regime.get("sub_regime")
                regime["sub_regime"] = str(hyst.get("confirmed") or regime.get("sub_regime"))
                if hyst.get("pending") and int(hyst.get("streak") or 0) > 0:
                    regime["hysteresis_pending"] = f"{hyst['pending']} ({int(hyst['streak'])}/2)"
                else:
                    regime["hysteresis_pending"] = ""
            regime_playbook = get_regime_playbook(regime, available_screeners=list(config.SCREENERS.keys()))
        except Exception as exc:
            errors.append(f"regime: {exc}")

    ticker_check = None
    sym = re.sub(r"[^A-Z0-9._-]+", "", (ticker or "").strip().upper())
    if sym:
        ticker_check = {
            "ticker": sym,
            "surveillance": asm_gsm_guard.check_ticker_surveillance(sym, asm) if asm else None,
            "upcoming_events": upcoming_events.get_ticker_upcoming_events(sym, ue, max_days=30) if ue else [],
        }

    asm_count = len((asm or {}).get("by_ticker") or (asm or {}).get("tickers") or {}) if isinstance(asm, dict) else 0
    ue_tickers = (ue or {}).get("by_ticker") or {} if isinstance(ue, dict) else {}
    upcoming_sample = []
    today_d = datetime.now().date()
    if isinstance(ue_tickers, dict):
        for tk, evs in ue_tickers.items():
            if evs and isinstance(evs, list):
                ev0 = evs[0]
                dt_str = str(ev0.get("date") or "")[:10]
                days_away = ev0.get("days_away")
                if days_away is None and dt_str:
                    try:
                        days_away = (datetime.fromisoformat(dt_str).date() - today_d).days
                    except ValueError:
                        days_away = None
                upcoming_sample.append({"ticker": tk, "date": dt_str or ev0.get("date"), "purpose": ev0.get("purpose"), "days_away": days_away})
        upcoming_sample.sort(key=lambda x: int(x.get("days_away") if x.get("days_away") is not None else 999))

    poi, poi_meta = _read_cache_entry_with_meta("trendlyne_alpha:participants_oi")
    ir, ir_meta = _read_cache_entry_with_meta("trendlyne_alpha:industry_results")
    ba, ba_meta = _read_cache_entry_with_meta("trendlyne_alpha:broker_actions")
    da, da_meta = _read_cache_entry_with_meta("trendlyne_alpha:discover_alerts")
    gi, gi_meta = _read_cache_entry_with_meta("trendlyne_alpha:group_insider")
    esb, esb_meta = _read_cache_entry_with_meta("trendlyne_alpha:equi_sector_breadth")

    market_proven_signals: dict[str, Any] = {}
    try:
        from tl_tools.approved import upstox_data
        from tl_tools.core import proven_signals

        n50_bars, n50_ck = proven_signals.load_latest_cached_candles(CACHE_DB, upstox_data.NIFTY50_KEY, min_bars=1)
        n500_bars, n500_ck = proven_signals.load_latest_cached_candles(CACHE_DB, upstox_data.NIFTY500_KEY, min_bars=1)
        market_proven_signals = {
            "nifty50_dip": proven_signals.compute_market_dip_signal(n50_bars, label="NIFTY 50"),
            "nifty500_dip": proven_signals.compute_market_dip_signal(n500_bars, label="NIFTY 500"),
            "cache_keys": {"nifty50": n50_ck, "nifty500": n500_ck},
            "evidence_note": proven_signals.MARKET_DIP_EVIDENCE_NOTE,
        }
    except Exception as exc:
        logger.warning("Failed computing market proven signals: %s", exc)
        errors.append(f"proven_signals: {exc}")

    return _safe_json({
        "regime": regime,
        "regime_playbook": regime_playbook,
        "proven_signals": market_proven_signals,
        "market_pulse": enriched_pulse or pulse,
        "internals_source": internals_source,
        "global_macro": macro,
        "tickertape_mmi": mmi,
        "cnn_fear_greed": cnn,
        "participants_oi": poi,
        "industry_results": ir,
        "broker_actions": ba,
        "discover_alerts": da,
        "group_insider": gi,
        "equi_sector_breadth": esb,
        "asm_gsm_count": asm_count,
        "upcoming_events_count": len(ue_tickers) if isinstance(ue_tickers, dict) else 0,
        "upcoming_sample": upcoming_sample[:12],
        "insights_count": len((insights or {}).get("items") or []) if isinstance(insights, dict) else 0,
        "rapid_results_count": len((rapid or {}).get("items") or []) if isinstance(rapid, dict) else 0,
        "ticker_check": ticker_check,
        "cache_meta": {
            "market_pulse": mp_meta,
            "global_macro": mc_meta,
            "tickertape_mmi": mmi_meta,
            "cnn_fear_greed": cnn_meta,
            "asm_gsm": asm_meta,
            "upcoming_events": ue_meta,
            "insights": ins_meta,
            "rapid_results": rap_meta,
            "participants_oi": poi_meta,
            "industry_results": ir_meta,
            "broker_actions": ba_meta,
            "discover_alerts": da_meta,
            "group_insider": gi_meta,
            "equi_sector_breadth": esb_meta,
        },
        "errors": errors,
    })


@app.post("/api/market/refresh")
def api_refresh_market(req: MarketRefreshRequest):
    """Refresh public read-only market caches (0 LLM tokens); Trendlyne pulse optional via CDP mutex."""
    if not req.confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation required (confirm=true).")
    from tl_tools.approved import external_sentiment, global_macro, market_pulse, upcoming_events

    cache = TTLCache(CACHE_DB)
    results: dict[str, str] = {}
    errors: list[str] = []
    try:
        gm = global_macro.fetch_global_macro(cache=cache, force_refresh=True)
        results["global_macro"] = str(gm.get("status") or "ok")
    except Exception as exc:
        errors.append(f"global_macro: {exc}")
    try:
        sent = external_sentiment.fetch_external_sentiment(cache=cache, force_refresh=True)
        mmi_d = sent.get("tickertape_mmi") or {}
        cnn_d = sent.get("cnn_fear_greed") or {}
        results["tickertape_mmi"] = str(mmi_d.get("status") or "unavailable")
        results["cnn_fear_greed"] = str(cnn_d.get("status") or "unavailable")
    except Exception as exc:
        errors.append(f"external_sentiment: {exc}")
    try:
        ue = upcoming_events.fetch_upcoming_event_calendar(cache=cache, force_refresh=True)
        results["upcoming_events"] = str(ue.get("status") or "ok")
    except Exception as exc:
        errors.append(f"upcoming_events: {exc}")

    if req.include_pulse:
        if not _RUN_LOCK.acquire(blocking=False):
            errors.append("market_pulse: browser mutex busy")
        else:
            try:
                from tl_tools.approved import trendlyne_alpha

                mp = market_pulse.get_market_pulse(cache=cache, force_refresh=True)
                results["market_pulse"] = str(mp.get("status") or "ok")
                for a_name, a_fn in (
                    ("participants_oi", trendlyne_alpha.fetch_participants_oi),
                    ("industry_results", trendlyne_alpha.fetch_industry_results),
                    ("equi_sector_breadth", trendlyne_alpha.fetch_equi_sector_breadth),
                    ("group_insider", trendlyne_alpha.fetch_group_insider),
                    ("broker_actions", trendlyne_alpha.fetch_broker_actions),
                    ("discover_alerts", trendlyne_alpha.fetch_discover_alerts),
                ):
                    try:
                        ad = a_fn(cache=cache, force_refresh=True)
                        results[a_name] = str(ad.get("status") or "unavailable")
                    except Exception as exc:
                        errors.append(f"{a_name}: {exc}")
            except Exception as exc:
                errors.append(f"market_pulse: {exc}")
            finally:
                _RUN_LOCK.release()

    return _safe_json({"results": results, "errors": errors})


@app.get("/api/portfolio")
def api_get_portfolio():
    pf = portfolio_mod.load_portfolio()
    return _safe_json({**pf, "summary": portfolio_mod.format_portfolio_summary(pf)})


@app.get("/api/portfolio/analytics")
def api_get_portfolio_analytics(as_of: str = Query(default="")):
    """Read-only paper-book / thesis-attribution / expected-return / heat overview."""
    a = str(as_of or "").strip()
    if a:
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", a):
            raise HTTPException(status_code=400, detail="Invalid as_of date (expected YYYY-MM-DD).")
        try:
            d = datetime.strptime(a, "%Y-%m-%d").date()
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid as_of date (expected YYYY-MM-DD).")
        if d < date(1990, 1, 1) or d > date.today() + timedelta(days=1):
            raise HTTPException(status_code=400, detail="as_of date out of allowed range.")
    return _safe_json(_portfolio_overview(as_of=a or None))


@app.post("/api/portfolio")
def api_save_portfolio(req: PortfolioSaveRequest):
    if not req.confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation required (confirm=true).")
    with _PORTFOLIO_WRITE_LOCK:
        return _api_save_portfolio_locked(req)


def _api_save_portfolio_locked(req: PortfolioSaveRequest):
    """Save user's real local data/portfolio.json atomically (caller holds write lock)."""
    fp = portfolio_mod.DEFAULT_PORTFOLIO_PATH
    existing_raw: dict[str, Any] = {}
    corrupt_existing = False
    if fp.is_file():
        try:
            parsed = json.loads(fp.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                existing_raw = parsed
            else:
                corrupt_existing = True
        except Exception:
            corrupt_existing = True
    warnings: list[str] = []
    if corrupt_existing:
        if not req.replace_corrupt:
            raise HTTPException(status_code=409, detail="portfolio.json is corrupt; set replace_corrupt=true to overwrite")
        try:
            backup = fp.with_name(f"{fp.name}.corrupt-{datetime.now().strftime('%Y%m%d%H%M%S')}")
            backup.write_bytes(fp.read_bytes())
            warnings.append(f"previous corrupt portfolio.json backed up to {backup.name}")
        except OSError:
            warnings.append("previous corrupt portfolio.json could not be backed up")

    def _opt_f(v: Any, *, positive: bool = False) -> float | None:
        if v is None or v == "" or isinstance(v, bool):
            return None
        try:
            f = float(v)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(f):
            return None
        if positive and f <= 0:
            return None
        if not positive and f < 0:
            return None
        return f

    using_existing_holdings = not ("holdings" in req.model_fields_set or not isinstance(existing_raw.get("holdings"), list))
    raw_holdings = existing_raw.get("holdings") or [] if using_existing_holdings else req.holdings
    existing_by_tk: dict[str, dict[str, Any]] = {}
    if isinstance(existing_raw.get("holdings"), list):
        for item in existing_raw["holdings"]:
            if isinstance(item, dict):
                etk = str(item.get("ticker") or "").strip().upper()
                if etk and etk not in existing_by_tk:
                    existing_by_tk[etk] = item
    clean_holdings: list[dict[str, Any]] = []
    seen_tickers: set[str] = set()
    known_holding_keys = {
        "ticker", "sector", "weight_pct", "value_inr", "qty", "avg_price", "risk_pct",
        "entry_date", "stop_price", "thesis_id", "correlation_group",
    }
    for h in raw_holdings:
        if isinstance(h, dict):
            ticker_raw = h.get("ticker")
            sector_raw = h.get("sector")
            item = h
        else:
            ticker_raw = getattr(h, "ticker", "")
            sector_raw = getattr(h, "sector", "")
            item = h
        tk = re.sub(r"[^A-Z0-9._-]+", "", str(ticker_raw or "").strip().upper())
        if not tk:
            continue
        if tk in seen_tickers:
            if not using_existing_holdings:
                raise HTTPException(status_code=400, detail=f"Duplicate holding ticker: {tk}")
        seen_tickers.add(tk)
        sec = str(sector_raw or "").strip().upper()

        def _hv(name: str, default: Any = None) -> Any:
            return item.get(name, default) if isinstance(item, dict) else getattr(item, name, default)

        holding_out: dict[str, Any] = {
            "ticker": tk,
            "sector": sec,
            "weight_pct": _opt_f(_hv("weight_pct")),
            "value_inr": _opt_f(_hv("value_inr")),
            "qty": _opt_f(_hv("qty")),
            "avg_price": _opt_f(_hv("avg_price")),
        }
        risk_pct = _opt_f(_hv("risk_pct"), positive=True)
        if risk_pct is not None and risk_pct <= 100.0:
            holding_out["risk_pct"] = risk_pct
        ed = _hv("entry_date")
        if ed not in (None, ""):
            holding_out["entry_date"] = str(ed)
        sp = _hv("stop_price")
        if sp is not None and sp != "":
            holding_out["stop_price"] = sp
        tid = str(_hv("thesis_id") or "").strip()
        if tid:
            holding_out["thesis_id"] = tid
        grp_raw = str(_hv("correlation_group") or "").strip()
        if grp_raw:
            grp = re.sub(r"\s+", " ", re.sub(r"[^A-Za-z0-9 _-]+", "", grp_raw).strip().upper())[:32]
            if grp:
                holding_out["correlation_group"] = grp
        existing_h = existing_by_tk.get(tk, {})
        unknown_holding = {k: v for k, v in existing_h.items() if k not in known_holding_keys}
        clean_holdings.append({**unknown_holding, **holding_out})

    def _eff(name: str, default: Any = None) -> Any:
        if name in req.model_fields_set:
            return getattr(req, name)
        if name in existing_raw:
            return existing_raw.get(name)
        return getattr(req, name) if hasattr(req, name) else default

    # Preserve unknown top-level keys already in the user's file.
    payload: dict[str, Any] = dict(existing_raw)
    payload.update({
        "total_capital_inr": _eff("total_capital_inr"),
        "cash_pct": _eff("cash_pct"),
        "current_drawdown_pct": _eff("current_drawdown_pct"),
        "risk_per_trade_pct": _eff("risk_per_trade_pct"),
        "max_single_weight_pct": _eff("max_single_weight_pct"),
        "max_sector_weight_pct": _eff("max_sector_weight_pct"),
        "max_positions": _eff("max_positions"),
        "min_cash_pct": _eff("min_cash_pct"),
        "holdings": clean_holdings,
    })
    for cap_name in ("max_correlation_cluster_pct", "max_portfolio_heat_pct"):
        cap_val = _eff(cap_name)
        if cap_val is not None:
            payload[cap_name] = cap_val
    loaded = portfolio_mod.save_portfolio(payload, path=fp)
    return _safe_json({**loaded, "summary": portfolio_mod.format_portfolio_summary(loaded), "warnings": warnings})


@app.post("/api/portfolio/holdings/{ticker}")
def api_patch_portfolio_holding(ticker: str, req: PortfolioHoldingPatchRequest):
    """Confirm-gated narrow patch of optional holding metadata (preserves unknown JSON keys)."""
    if not req.confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation required (confirm=true).")
    tk = re.sub(r"[^A-Z0-9._-]+", "", str(ticker or "").strip().upper())
    if not tk:
        raise HTTPException(status_code=400, detail="Valid ticker required.")
    fields: dict[str, Any] = {}
    for name in ("entry_date", "stop_price", "thesis_id", "correlation_group"):
        if name in req.model_fields_set:
            fields[name] = getattr(req, name)
    if not fields:
        raise HTTPException(status_code=400, detail="No optional fields provided")
    warnings: list[str] = []
    tid = fields.get("thesis_id")
    if tid not in (None, ""):
        has_theses_table = False
        if JOURNAL_DB.is_file():
            try:
                with open_db_ro(JOURNAL_DB) as conn:
                    has_theses_table = bool(
                        conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='theses'").fetchone()
                    )
            except Exception as exc:
                logger.warning("Portfolio patch thesis verification failed: %s", exc)
                raise HTTPException(status_code=503, detail="journal.db is unreadable; cannot verify thesis_id")
        if has_theses_table:
            try:
                from tl_tools.core.thesis import ThesisStore

                thesis = ThesisStore(JOURNAL_DB, ensure_schema=False).get_thesis(str(tid))
            except Exception as exc:
                logger.warning("Thesis lookup failed for portfolio patch: %s", exc)
                raise HTTPException(status_code=503, detail="Thesis lookup failed; cannot verify thesis_id")
            if thesis is None:
                raise HTTPException(status_code=400, detail="Unknown thesis_id")
            other_tk = str(thesis.get("ticker") or "").strip().upper()
            if other_tk and other_tk != tk:
                raise HTTPException(status_code=400, detail=f"thesis_id belongs to {other_tk}")
        else:
            warnings.append("thesis_not_verified")
    try:
        with _PORTFOLIO_WRITE_LOCK:
            loaded = portfolio_mod.update_holding_optional_fields(tk, fields, path=portfolio_mod.DEFAULT_PORTFOLIO_PATH)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="portfolio.json is not configured")
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc).strip("'"))
    except ValueError as exc:
        msg = str(exc)
        if "corrupt" in msg.lower():
            raise HTTPException(status_code=409, detail="portfolio.json is corrupt; refusing to modify")
        raise HTTPException(status_code=400, detail=msg)
    holding = (loaded.get("holdings_by_ticker") or {}).get(tk)
    return _safe_json({
        "updated": True,
        "ticker": tk,
        "holding": holding,
        "portfolio": loaded,
        "warnings": warnings,
        "errors": list(loaded.get("errors") or []),
    })


@app.post("/api/upstox/check")
def api_upstox_check(req: ConfirmRequest | None = None):
    """Live read-only Upstox V3 token check (never exposes token value)."""
    if not (req or ConfirmRequest()).confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation required (confirm=true).")
    import upstox_auth

    return _safe_json(upstox_auth.check_token_status())


@app.post("/api/upstox/token")
def api_upstox_update_token(req: UpstoxTokenUpdateRequest):
    """Save a pasted Upstox token into local .env (never echoes token value back)."""
    import upstox_auth

    if not req.confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation required (confirm=true).")
    tok = req.token.strip()
    if not tok:
        raise HTTPException(status_code=400, detail="Empty token.")
    check = upstox_auth.check_token_status(token=tok) if req.verify else {"ok": True, "status": "unverified", "message": "Saved without live check."}
    if req.verify and not check.get("ok"):
        raise HTTPException(status_code=400, detail=check.get("message") or "Upstox rejected token.")
    upstox_auth.upsert_env_var(config.BASE_DIR / ".env", upstox_data.UPSTOX_TOKEN_ENV, tok)
    os.environ[upstox_data.UPSTOX_TOKEN_ENV] = tok
    return _safe_json({"saved": True, "ok": check.get("ok"), "status": check.get("status"), "latest_candle_date": check.get("latest_candle_date", ""), "message": check.get("message", "Saved.")})


@app.get("/api/reports")
def api_list_reports(limit: int = Query(default=40, ge=1, le=200)):
    """List saved Markdown reports across exports/ and data/tool_requests/."""
    items: list[dict[str, Any]] = []
    if config.EXPORTS_DIR.is_dir():
        files = sorted(config.EXPORTS_DIR.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
        for fp in files:
            items.append({
                "name": fp.name,
                "kind": "radar" if fp.name.startswith("event_radar_") else ("audit" if fp.name.startswith("audit_") else ("scout" if fp.name.startswith("scout_") else ("single" if fp.name.startswith("single_") else "scan"))),
                "size_kb": round(fp.stat().st_size / 1024.0, 1),
                "mtime": datetime.fromtimestamp(fp.stat().st_mtime).isoformat(timespec="minutes"),
            })
    return {"reports": items}


@app.get("/api/reports/{name}")
def api_read_report(name: str):
    if "/" in name or "\\" in name or ".." in name or not name.endswith(".md"):
        raise HTTPException(status_code=400, detail="Invalid report filename.")
    fp = (config.EXPORTS_DIR / name).resolve()
    if fp.parent != config.EXPORTS_DIR.resolve() or not fp.is_file():
        raise HTTPException(status_code=404, detail="Report not found.")
    return {"name": fp.name, "markdown": fp.read_text(encoding="utf-8", errors="ignore")}


@app.post("/api/tools/{name}/check")
def api_check_staged_tool(name: str, req: ConfirmRequest | None = None):
    """Run full AST + py_compile + pytest validation on a staged tool without promoting."""
    if not (req or ConfirmRequest()).confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation required (confirm=true).")
    safe_name = re.sub(r"[^a-z0-9_]+", "", name.lower())
    if safe_name != name:
        raise HTTPException(status_code=400, detail="Invalid tool name.")
    return _safe_json(validate_staged_tool(safe_name, run_pytest=True))


@app.get("/api/tools/lifecycle")
def api_tools_lifecycle():
    """Read-only Tool Lifecycle & Gap Audit (0 LLM tokens, never mutates staging/approved)."""
    from tl_tools.core.tool_lifecycle import evaluate_tool_lifecycle

    c_store: TTLCache | None = None
    cache_errors: list[str] = []
    if CACHE_DB.is_file():
        try:
            c_store = TTLCache(db_path=CACHE_DB)
        except Exception as exc:
            cache_errors.append(f"cache.db: {type(exc).__name__}: {exc}")
    out = evaluate_tool_lifecycle(
        approved_dir=APPROVED_DIR,
        staging_dir=STAGING_DIR,
        backlog_path=BACKLOG_PATH,
        cache=c_store,
        journal_db=JOURNAL_DB,
    )
    if cache_errors:
        out.setdefault("errors", []).extend(cache_errors)
    return _safe_json(out)


@app.get("/api/tools/search")
def api_search_tools(q: str = Query(default="", max_length=200)):
    """Reuse-first search across builtin, approved, and staged tools via tool_smith."""
    import tool_smith

    if not q.strip():
        return {"query": "", "matches": []}
    return _safe_json({"query": q.strip(), "matches": tool_smith.find_existing_tools(q.strip())})


@app.get("/api/catalog/search")
def api_search_catalog(q: str = Query(default="", max_length=120)):
    """Search verbatim Trendlyne India screener parameter catalog (no hardcoded list)."""
    cat_path = config.DATA_DIR / "trendlyne_params_india.json"
    if not cat_path.is_file():
        return {"query": q, "items": [], "errors": ["trendlyne_params_india.json not found"]}
    try:
        raw = json.loads(cat_path.read_text(encoding="utf-8"))
        items = raw if isinstance(raw, list) else (raw.get("params") or raw.get("parameters") or [])
    except Exception as exc:
        return {"query": q, "items": [], "errors": [str(exc)]}
    needle = q.strip().lower()
    hits = []
    for it in items:
        blob = json.dumps(it, ensure_ascii=False).lower()
        if not needle or needle in blob:
            hits.append(it)
        if len(hits) >= 40:
            break
    return _safe_json({"query": q, "total_catalog": len(items), "items": hits, "errors": []})


@app.get("/api/atlas")
def api_get_atlas():
    """Read-only Trendlyne Semantic Atlas, PIT ledger summary, and screener schema drift."""
    from tl_tools.core.atlas import get_atlas_summary, load_atlas
    from tl_tools.core.pit import get_pit_summary
    from tl_tools.core.sync_diff import check_screener_schema_drift, load_active_bench_tickers

    errors: list[str] = []
    atlas_doc = load_atlas()
    summary = get_atlas_summary()
    pit_sum = get_pit_summary()
    drift = check_screener_schema_drift()
    bench_tickers = load_active_bench_tickers(JOURNAL_DB)
    evidence_summary: dict[str, Any] = {"scans": 0, "candidates": 0, "unique_tickers": 0, "latest_scan": None, "errors": []}
    if JOURNAL_DB.is_file():
        try:
            from tl_tools.core.evidence import get_evidence_summary

            evidence_summary = get_evidence_summary(JOURNAL_DB, ensure_schema=False)
            if evidence_summary.get("errors"):
                errors.extend(str(e) for e in evidence_summary["errors"])
        except Exception as exc:
            errors.append(f"evidence_summary: {exc}")
    return _safe_json({
        "summary": summary,
        "semantic_rules": atlas_doc.get("semantic_rules") or [],
        "features": atlas_doc.get("features") or {},
        "pit_summary": pit_sum,
        "screener_drift": drift,
        "bench_tickers": bench_tickers,
        "evidence_summary": evidence_summary,
        "errors": errors,
    })


class SyncDiffRequest(BaseModel):
    include_live_watchlist: bool = False
    watchlist_name: str | None = None
    confirm: bool = False


@app.post("/api/sync/diff")
def api_sync_diff(req: SyncDiffRequest | None = None):
    """Run read-only screener schema drift + optional live Trendlyne watchlist diff (zero writes)."""
    from tl_tools.core.sync_diff import run_sync_diff

    body = req or SyncDiffRequest()
    if body.include_live_watchlist and not body.confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation required for live watchlist probe (confirm=true).")
    wl_name = (body.watchlist_name or "").strip()[:60] or None
    lock_acquired = False
    if body.include_live_watchlist:
        if not _RUN_LOCK.acquire(blocking=False):
            raise HTTPException(status_code=409, detail="Browser mutex busy; try again shortly.")
        lock_acquired = True
    try:
        res = run_sync_diff(
            include_live_watchlist=bool(body.include_live_watchlist),
            watchlist_name=wl_name,
            journal_db=JOURNAL_DB,
        )
    finally:
        if lock_acquired:
            _RUN_LOCK.release()
    res["errors"] = []
    if res.get("watchlist_probe") and res["watchlist_probe"].get("status") not in ("ok",):
        res["errors"].append(f"watchlist_probe: {res['watchlist_probe'].get('status')} — {res['watchlist_probe'].get('note', '')}")
    return _safe_json(res)


@app.get("/api/attribution")
def api_get_attribution():
    """Read-only honest Feature, Screener, Regime & Shadow Attribution Scorecard."""
    from tl_tools.core.attribution import compute_attribution_scorecard

    res = compute_attribution_scorecard(journal_db=JOURNAL_DB, reviews_path=REVIEWS_JSON_PATH)
    res["errors"] = list(res.get("errors") or [])
    return _safe_json(res)


@app.get("/api/discovery")
def api_get_discovery(
    scan_id: str | None = None,
    lens: str | None = None,
    eligible_only: bool = False,
    limit: int = Query(100, ge=1, le=500),
):
    """Read-only Evidence Lake / layered discovery view (hard gates, lenses, scorecard axes)."""
    from tl_tools.core.evidence import EvidenceStore, get_evidence_summary
    from tl_tools.core.lenses import LENS_LABELS, LENS_ORDER

    errors: list[str] = []
    if lens and lens not in LENS_ORDER:
        raise HTTPException(status_code=400, detail=f"Unknown lens: {lens}. Allowed: {', '.join(LENS_ORDER)}")
    latest: dict[str, Any] | None = None
    scans: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []
    if JOURNAL_DB.is_file() and _journal_has_table("evidence_runs"):
        try:
            store = EvidenceStore(JOURNAL_DB, ensure_schema=False)
            latest = store.get_scan(scan_id) if scan_id else store.latest_scan()
            scans = store.list_scans(limit=20)
            sid = scan_id or (latest.get("scan_id") if latest else None)
            if sid:
                candidates = store.list_candidates(
                    scan_id=sid, lens=lens, eligible_only=eligible_only, limit=limit
                )
        except Exception as exc:
            errors.append(f"evidence lake: {type(exc).__name__}: {exc}")
    summary: dict[str, Any] = {
        "scans": 0, "candidates": 0, "unique_tickers": 0, "latest_scan": None, "errors": [],
    }
    if JOURNAL_DB.is_file():
        try:
            summary = get_evidence_summary(JOURNAL_DB, ensure_schema=False)
            if summary.get("errors"):
                errors.extend(str(e) for e in summary["errors"])
        except Exception as exc:
            errors.append(f"evidence summary: {type(exc).__name__}: {exc}")
    return _safe_json(
        {
            "latest_scan": latest,
            "scans": scans,
            "lenses": list(LENS_ORDER),
            "lens_labels": dict(LENS_LABELS),
            "lens_counts": (latest or {}).get("lens_counts") or {},
            "gate_counts": (latest or {}).get("gate_counts") or {},
            "candidates": candidates,
            "summary": summary,
            "errors": errors,
        }
    )


def _safe_int_list(values: Any) -> list[int]:
    out: list[int] = []
    for raw in values or []:
        if isinstance(raw, bool):
            continue
        try:
            v = int(str(raw).strip()) if not isinstance(raw, (int, float)) else int(raw)
        except (TypeError, ValueError):
            continue
        if v not in out:
            out.append(v)
    return sorted(out)


class CalibrationRefreshRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm: StrictBool = False
    as_of: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    allow_network: StrictBool = False


def _calibration_readonly_summary() -> dict[str, Any]:
    errors: list[str] = []
    fallback_cal = thesis_calibration_mod._default_calibration([])
    try:
        cal = thesis_calibration_mod.load_calibration(CALIBRATION_PATH)
    except Exception as exc:
        cal = thesis_calibration_mod._default_calibration([f"calibration.json: {type(exc).__name__}"])
    present = CALIBRATION_PATH.is_file()
    errors.extend(str(e) for e in (cal.get("errors") or []))
    try:
        pool = pool_calibration_mod.compute_pool_calibration_scorecard(
            db_path=JOURNAL_DB, ensure_schema=False
        )
    except Exception as exc:
        logger.warning("Calibration pool summary failed: %s", exc)
        pool = {"status": "NO_DATA", "errors": [f"pool_calibration: {type(exc).__name__}"]}
        errors.extend(str(e) for e in pool.get("errors") or [])
    outcomes_by_h: dict[str, int] = {}
    if JOURNAL_DB.is_file() and _journal_has_table("thesis_outcomes"):
        try:
            from tl_tools.core.thesis import ThesisStore

            outcome_store = ThesisStore(JOURNAL_DB, ensure_schema=False)
            rows = outcome_store.list_outcomes(limit=2000)
            if getattr(outcome_store, "last_error", None):
                errors.append(str(outcome_store.last_error))
            for r in rows:
                try:
                    h = str(int(r.get("horizon_days") or 0))
                except (TypeError, ValueError):
                    errors.append("thesis_outcomes: invalid horizon_days")
                    continue
                outcomes_by_h[h] = outcomes_by_h.get(h, 0) + 1
        except Exception as exc:
            logger.warning("Calibration thesis outcomes summary failed: %s", exc)
            errors.append(f"thesis_outcomes: {type(exc).__name__}")
    try:
        gate = thesis_calibration_mod.compute_thesis_paper_gate(
            cal,
            {
                "ev_ic": cal.get("ev_ic") if isinstance(cal.get("ev_ic"), dict) else {},
                "net_expectancy_after_costs_pct": cal.get("net_expectancy_after_costs_pct"),
                "net_expectancy": {
                    "status": cal.get("net_expectancy_status") or "",
                    "net_expectancy_after_costs_pct": cal.get("net_expectancy_after_costs_pct"),
                },
            },
        )
    except Exception as exc:
        logger.warning("Calibration paper gate failed: %s", exc)
        errors.append(f"paper_gate: {type(exc).__name__}")
        gate = {
            "status": "PAPER_ONLY", "paper_only": True, "matured": 0,
            "min_matured": int(getattr(config, "THESIS_CALIBRATION_MIN_MATURED", 30) or 30),
            "full_target": int(getattr(config, "THESIS_CALIBRATION_FULL_TARGET", 100) or 100),
            "criteria": {}, "blocking_reasons": ["PAPER_GATE_ERROR"],
        }
    try:
        proposals, prop_errs = platform_scout.load_calibration_proposals(PROPOSALS_PATH)
    except Exception as exc:
        proposals, prop_errs = [], [f"calibration_proposals: {type(exc).__name__}"]
    errors.extend(prop_errs)
    pending = sum(1 for p in proposals if str(p.get("status") or "proposed") == "proposed")
    compact_pool = {
        "status": pool.get("status"),
        "horizon_days": pool.get("horizon_days"),
        "n_scored": pool.get("n_scored", 0),
        "n_scans": pool.get("n_scans", 0),
        "n_tickers": pool.get("n_tickers", 0),
        "by_axis": pool.get("by_axis") or [],
        "by_lens": pool.get("by_lens") or [],
        "errors": pool.get("errors") or [],
    }
    return {
        "calibration": cal if isinstance(cal, dict) else fallback_cal,
        "calibration_present": bool(present and not (cal.get("errors") or [])),
        "paper_gate": gate,
        "pool": compact_pool,
        "thesis_summary": {"outcomes_by_horizon": outcomes_by_h, "total_outcomes": sum(outcomes_by_h.values())},
        "proposals_pending": pending,
        "errors": errors,
    }


@app.get("/api/calibration")
def api_get_calibration():
    """Read-only calibration.json + paper gate + pool summary (no writes/network)."""
    return _safe_json(_calibration_readonly_summary())


@app.get("/api/calibration/proposals")
def api_get_calibration_proposals():
    try:
        proposals, errs = platform_scout.load_calibration_proposals(PROPOSALS_PATH)
    except Exception as exc:
        proposals, errs = [], [f"calibration_proposals: {type(exc).__name__}"]
    counts: dict[str, int] = {}
    for p in proposals:
        st = str(p.get("status") or "proposed")
        counts[st] = counts.get(st, 0) + 1
    return _safe_json({
        "present": bool(PROPOSALS_PATH.is_file() and not errs),
        "proposals": proposals,
        "counts_by_status": counts,
        "errors": errs,
    })


@app.post("/api/calibration/refresh")
def api_refresh_calibration(req: CalibrationRefreshRequest):
    """Confirm-gated deterministic calibration refresh (zero LLM; local-only unless allow_network=true)."""
    if not req.confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation required (confirm=true).")
    as_of = req.as_of or date.today().isoformat()
    try:
        thesis_review._validate_as_of(as_of)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    try:
        with _CALIBRATION_WRITE_LOCK:
            res = thesis_review.run_thesis_review(
                as_of=as_of,
                journal_db=JOURNAL_DB,
                calibration_path=CALIBRATION_PATH,
                save=True,
                offline=not bool(req.allow_network),
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.warning("Calibration refresh failed: %s", exc)
        raise HTTPException(status_code=500, detail=f"Calibration refresh failed: {type(exc).__name__}")
    res["errors"] = list(res.get("errors") or [])
    return _safe_json(res)


@app.get("/api/validation")
def api_get_validation():
    """Read-only forward validation scorecard (expectancy, R:R, calibration, cohorts, paper gate)."""
    from tl_tools.core.validation import compute_validation_scorecard

    res = compute_validation_scorecard(journal_db=JOURNAL_DB, reviews_path=REVIEWS_JSON_PATH)
    res["errors"] = list(res.get("errors") or [])
    return _safe_json(res)


@app.post("/api/validation/refresh")
def api_refresh_validation(req: ConfirmRequest | None = None):
    """Recompute matured review outcomes using read-only Upstox daily candles (confirm=true)."""
    if not (req or ConfirmRequest()).confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation required (confirm=true).")
    import journal_review

    out = journal_review.run_reviews(save=True)
    return _safe_json(
        {
            "status": out.get("status", "ok"),
            "token_status": out.get("token_status", ""),
            "rows": len(out.get("rows") or []),
            "summary_path": out.get("summary_path", ""),
            "report_path": out.get("report_path", ""),
            "errors": list(out.get("errors") or []),
        }
    )


@app.get("/api/memory")
def api_get_memory():
    """Read-only view of playbook.json, examples.json, and saved screener_specs."""
    errors: list[str] = []
    playbook = None
    examples = None
    pb_path = config.DATA_DIR / "playbook.json"
    ex_path = config.DATA_DIR / "examples.json"
    if pb_path.is_file():
        try:
            playbook = json.loads(pb_path.read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append(f"playbook.json: {exc}")
    if ex_path.is_file():
        try:
            examples = json.loads(ex_path.read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append(f"examples.json: {exc}")
    specs = []
    if SPECS_DIR.is_dir():
        for fp in sorted(SPECS_DIR.glob("*.json")):
            try:
                d = json.loads(fp.read_text(encoding="utf-8"))
                specs.append({"name": fp.stem, "description": d.get("description") or d.get("rationale") or "", "track": d.get("track") or ""})
            except Exception as exc:
                errors.append(f"spec {fp.name}: {exc}")
    return _safe_json({"playbook": playbook, "examples": examples, "screener_specs": specs, "errors": errors})


_ALLOWED_TASKS = {
    "TrendlyneBenchTracker": {
        "script": "run_bench.ps1",
        "register_args": ["-RegisterWeekdayTask"],
        "schedule": "Mon–Fri 16:00 IST",
    },
    "TrendlynePlatformScout": {
        "script": "run_scout.ps1",
        "register_args": ["-Dynamic", "-StageTop", "1", "-RegisterWeeklyTask"],
        "schedule": "Sundays 10:00 IST",
    },
    "TrendlyneOutcomeMaturation": {
        "script": "run_maturation.ps1",
        "register_args": ["-RegisterWeekdayTask"],
        "schedule": "Mon-Fri 16:15 IST",
    },
}


class SchedulerActionRequest(BaseModel):
    task: Literal["TrendlyneBenchTracker", "TrendlynePlatformScout", "TrendlyneOutcomeMaturation"]
    confirm: bool = False


class BuildToolRequest(BaseModel):
    requirement: str = Field(min_length=5, max_length=240)
    force_new: bool = False
    confirm: bool = False


class BuildScreenerRequest(BaseModel):
    name: str = Field(min_length=2, max_length=60)
    goal: str = Field(min_length=5, max_length=280)
    track: Literal["long_term", "swing"] = "long_term"
    confirm: bool = False


class BuildConnectorRequest(BaseModel):
    name: str = Field(min_length=2, max_length=60)
    url: str = Field(min_length=10, max_length=400)
    ttl_hours: float = Field(default=4.0, ge=0.5, le=168.0)
    max_items: int = Field(default=12, ge=3, le=30)
    overwrite: bool = False
    confirm: bool = False


class CacheClearRequest(BaseModel):
    mode: Literal["expired", "prefix", "all"]
    prefix: str = Field(default="", max_length=64)
    confirm: bool = False


@app.get("/api/scheduler")
def api_get_scheduler():
    """Read-only status of the allowlisted Windows Scheduled Tasks."""
    import subprocess

    ps_cmd = (
        "$out = @(); "
        "foreach ($name in @('TrendlyneBenchTracker','TrendlynePlatformScout','TrendlyneOutcomeMaturation')) { "
        "  $t = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue; "
        "  if ($null -eq $t) { "
        "    $out += [pscustomobject]@{ TaskName=$name; Exists=$false; State='NOT_REGISTERED'; LastRunTime=''; LastTaskResult=''; NextRunTime='' } "
        "  } else { "
        "    $i = Get-ScheduledTaskInfo -TaskName $name -ErrorAction SilentlyContinue; "
        "    $out += [pscustomobject]@{ "
        "      TaskName=$name; Exists=$true; State=[string]$t.State; "
        "      LastRunTime=if($i -and $i.LastRunTime){$i.LastRunTime.ToString('s')}else{''}; "
        "      LastTaskResult=if($i){[string]$i.LastTaskResult}else{''}; "
        "      NextRunTime=if($i -and $i.NextRunTime){$i.NextRunTime.ToString('s')}else{''} "
        "    } "
        "  } "
        "}; $out | ConvertTo-Json -Compress"
    )
    try:
        cp = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            timeout=10,
            cwd=str(config.BASE_DIR),
        )
        if cp.returncode != 0:
            return {"tasks": [], "errors": [cp.stderr.strip() or f"powershell exit {cp.returncode}"]}
        raw = json.loads(cp.stdout.strip() or "[]")
        items = raw if isinstance(raw, list) else [raw]
        for it in items:
            meta = _ALLOWED_TASKS.get(str(it.get("TaskName") or ""), {})
            it["Schedule"] = meta.get("schedule", "")
            it["Script"] = meta.get("script", "")
        return {"tasks": items, "errors": []}
    except Exception as exc:
        return {"tasks": [], "errors": [f"{type(exc).__name__}: {exc}"]}


@app.post("/api/scheduler/register")
def api_scheduler_register(req: SchedulerActionRequest):
    import subprocess

    if not req.confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation required (confirm=true).")
    meta = _ALLOWED_TASKS[req.task]
    script_path = config.BASE_DIR / meta["script"]
    if not script_path.is_file():
        raise HTTPException(status_code=404, detail=f"{meta['script']} not found.")
    cp = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script_path), *meta["register_args"]],
        capture_output=True,
        text=True,
        timeout=20,
        cwd=str(config.BASE_DIR),
    )
    if cp.returncode != 0:
        raise HTTPException(status_code=500, detail=cp.stderr.strip() or cp.stdout.strip() or "Register failed.")
    return {"status": "registered", "task": req.task, "output": (cp.stdout or "").strip()}


@app.post("/api/scheduler/unregister")
def api_scheduler_unregister(req: SchedulerActionRequest):
    import subprocess

    if not req.confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation required (confirm=true).")
    cp = subprocess.run(
        ["powershell.exe", "-NoProfile", "-Command", f"Unregister-ScheduledTask -TaskName '{req.task}' -Confirm:$false -ErrorAction Stop"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if cp.returncode != 0:
        raise HTTPException(status_code=500, detail=cp.stderr.strip() or "Unregister failed.")
    return {"status": "unregistered", "task": req.task}


@app.post("/api/scheduler/run_now")
def api_scheduler_run_now(req: SchedulerActionRequest):
    import subprocess

    if not req.confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation required (confirm=true).")
    cp = subprocess.run(
        ["powershell.exe", "-NoProfile", "-Command", f"Start-ScheduledTask -TaskName '{req.task}' -ErrorAction Stop"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if cp.returncode != 0:
        raise HTTPException(status_code=500, detail=cp.stderr.strip() or "Start task failed.")
    return {"status": "started", "task": req.task}


@app.post("/api/builders/tool")
def api_build_tool(req: BuildToolRequest):
    """Synthesize a Tier-A declarative tool into tl_tools/staging/ only (never auto-promotes)."""
    import tool_smith

    if not req.confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation required (confirm=true).")
    matches = tool_smith.find_existing_tools(req.requirement.strip())
    if matches and not req.force_new:
        return _safe_json({"status": "existing_matches", "matches": matches, "message": "Existing tools match. Enable 'Force new' to build anyway."})
    spec = tool_smith.draft_spec_from_requirement(req.requirement.strip())
    out_dir = tool_smith.write_staged_tool(spec, overwrite=False)
    ver = tool_smith.verify_staged_tool_honestly(spec.name)
    return _safe_json({"status": "staged", "name": spec.name, "path": str(out_dir), "spec": spec.model_dump(), "verification": ver})


@app.post("/api/builders/screener")
def api_build_screener(req: BuildScreenerRequest):
    """Design & stage a Trendlyne custom screener bundle into tl_tools/staging/ (never auto-promotes)."""
    import screener_builder

    if not req.confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation required (confirm=true).")
    spec = screener_builder._design_spec_with_llm(req.name.strip(), req.goal.strip(), track=req.track)
    res = screener_builder.build_staged_screener_bundle(spec)
    gate = validate_staged_tool(spec.name, run_pytest=True)
    return _safe_json({"status": "staged", "name": spec.name, "spec": spec.model_dump(), "bundle": res, "verification": gate})


@app.post("/api/builders/connector")
def api_build_connector(req: BuildConnectorRequest):
    """Profile an allowlisted HTTPS URL and stage a Tier-B read-only connector (never auto-promotes)."""
    import page_profiler

    if not req.confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation required (confirm=true).")
    if not req.url.strip().lower().startswith("https://"):
        raise HTTPException(status_code=400, detail="Only https:// URLs are allowed.")
    if not _RUN_LOCK.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="Browser mutex busy; try again shortly.")
    try:
        res = page_profiler.build_and_smoke_connector(
            req.name.strip(),
            req.url.strip(),
            ttl_hours=req.ttl_hours,
            max_items=req.max_items,
            overwrite=req.overwrite,
        )
        return _safe_json(res)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    finally:
        _RUN_LOCK.release()


@app.get("/api/cache/summary")
def api_cache_summary():
    """Read-only breakdown of data/cache.db entries by prefix."""
    if not CACHE_DB.is_file():
        return {"total_entries": 0, "total_kb": 0.0, "expired_count": 0, "prefixes": [], "errors": ["cache.db missing"]}
    now = time.time()
    by_pref: dict[str, dict[str, Any]] = {}
    total_entries = 0
    total_bytes = 0
    expired_total = 0
    try:
        with open_db(CACHE_DB, timeout=5.0, row_factory=False) as conn:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(cache_entries)").fetchall()}
            has_exp = "expires_at" in cols
            sel = "key, length(payload_json), created_at, expires_at" if has_exp else "key, length(payload_json), created_at, NULL"
            for key, sz, ca, exp in conn.execute(f"SELECT {sel} FROM cache_entries").fetchall():
                k = str(key or "")
                pref = k.split(":", 1)[0] if ":" in k else k
                sz_i = int(sz or 0)
                is_exp = bool(has_exp and exp is not None and float(exp) <= now)
                total_entries += 1
                total_bytes += sz_i
                if is_exp:
                    expired_total += 1
                bucket = by_pref.setdefault(pref, {"prefix": pref, "count": 0, "expired": 0, "kb": 0.0, "newest_age_h": None})
                bucket["count"] += 1
                bucket["expired"] += int(is_exp)
                bucket["kb"] = round(bucket["kb"] + sz_i / 1024.0, 1)
                if ca:
                    age_h = round(max(0.0, (now - float(ca)) / 3600.0), 1)
                    if bucket["newest_age_h"] is None or age_h < bucket["newest_age_h"]:
                        bucket["newest_age_h"] = age_h
        items = sorted(by_pref.values(), key=lambda x: (-x["count"], x["prefix"]))
        return {"total_entries": total_entries, "total_kb": round(total_bytes / 1024.0, 1), "expired_count": expired_total, "prefixes": items, "errors": []}
    except Exception as exc:
        return {"total_entries": 0, "total_kb": 0.0, "expired_count": 0, "prefixes": [], "errors": [str(exc)]}


@app.post("/api/cache/clear")
def api_cache_clear(req: CacheClearRequest):
    """Explicitly confirmed cache cleanup (expired, single prefix, or full clear)."""
    if not req.confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation required (confirm=true).")
    if not CACHE_DB.is_file():
        return {"deleted": 0, "mode": req.mode}
    now = time.time()
    with open_db(CACHE_DB, timeout=5.0, row_factory=False) as conn:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(cache_entries)").fetchall()}
        if req.mode == "expired":
            if "expires_at" not in cols:
                return {"deleted": 0, "mode": req.mode, "note": "No expires_at column"}
            cur = conn.execute("DELETE FROM cache_entries WHERE expires_at <= ?", (now,))
        elif req.mode == "prefix":
            safe_pref = req.prefix.strip()
            if not safe_pref or re.fullmatch(r"[A-Za-z0-9_.-]+", safe_pref) is None:
                raise HTTPException(status_code=400, detail="Valid prefix required (letters, digits, _ . - only).")
            prefixed = f"{safe_pref}:"
            cur = conn.execute(
                "DELETE FROM cache_entries WHERE key = ? OR substr(key, 1, ?) = ?",
                (safe_pref, len(prefixed), prefixed),
            )
        else:
            cur = conn.execute("DELETE FROM cache_entries")
        conn.commit()
        return {"deleted": int(cur.rowcount), "mode": req.mode, "prefix": req.prefix}


def main() -> None:
    import uvicorn
    from tl_tools.core.net import prefer_ipv4_if_enabled

    prefer_ipv4_if_enabled()
    parser = argparse.ArgumentParser(description="Run local Trendlyne Research Desk UI server")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    print(f"[ui_server] Starting Research Desk Story UI at http://127.0.0.1:{args.port}")
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
