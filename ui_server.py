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
import os
import queue
import re
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import pandas as pd
import requests
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from langgraph.checkpoint.sqlite import SqliteSaver
from pydantic import BaseModel, Field

import audit_report
import backtest_lab
import bench_tracker
import config
import event_radar
import graph
import journal_review
import platform_scout
import single_stock_research
import tools
from tl_tools.approved import nse_announcements, stock_section, upstox_data
from tl_tools.loader import discover_approved_plugins, load_tool_usage_stats
from tl_tools.core import portfolio as portfolio_mod
from tl_tools.core.cache import TTLCache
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

logger = logging.getLogger(__name__)
_RUN_LOCK = threading.Lock()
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
    max_page_loads: int = Field(default=18, ge=4, le=25)


class DecisionRequest(BaseModel):
    decision: Literal["approve", "decline"]
    confirm: bool = False


class SandboxProbeRequest(BaseModel):
    ticker: str = Field(min_length=1, max_length=24)
    bse_code: str | None = None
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
    ] = "filings"


class ScoutRunRequest(BaseModel):
    offline: bool = False
    dynamic: bool = True
    stage_top: int = Field(default=0, ge=0, le=2)


class PromoteRequest(BaseModel):
    confirm: bool = False


class BacktestRunRequest(BaseModel):
    screener_key: str = Field(min_length=1, max_length=64)
    freq: Literal["12M", "6M", "3M", "1M", "1W"] = "12M"
    group: Literal["NSE", "ALL", "NIFTY500", "NIFTY50", "LARGECAP", "MIDCAP", "SMALLCAP", "MICROCAP"] = "MIDCAP"


class EventRadarRunRequest(BaseModel):
    max_stocks: int = Field(default=25, ge=5, le=60)


class AuditRunRequest(BaseModel):
    tickers: str = Field(default="", max_length=240)
    max_stocks: int = Field(default=4, ge=1, le=8)


class BenchActionRequest(BaseModel):
    action: Literal["buy", "sell", "archive", "reactivate", "mark_audited", "note"]
    price: float | None = None
    entry_date: str | None = None
    horizon: Literal["swing_1w", "positional_1m", "long_term"] | None = None
    note: str = Field(default="", max_length=240)


class BenchCheckRequest(BaseModel):
    send_telegram: bool = False


class SingleResearchRequest(BaseModel):
    horizon: Literal["long_term", "positional_1m", "swing_1w"] = "long_term"
    use_llm: bool = True


app = FastAPI(title="Trendlyne Research Desk", docs_url=None, redoc_url=None)
if UI_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=str(UI_DIR)), name="static")


_ALLOWED_ORIGIN_HOSTS = {"127.0.0.1", "localhost"}


@app.middleware("http")
async def _loopback_origin_guard(request: Request, call_next):
    """Block cross-site browser POST requests to the loopback API."""
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        origin = request.headers.get("origin", "").strip()
        if origin:
            from urllib.parse import urlparse

            parsed = urlparse(origin)
            host = (parsed.hostname or "").lower()
            if parsed.scheme not in ("http", "https") or host not in _ALLOWED_ORIGIN_HOSTS:
                return JSONResponse(status_code=403, content={"detail": "Cross-origin mutation blocked."})
    return await call_next(request)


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
        with sqlite3.connect(str(db_path), timeout=5.0) as conn:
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
        with sqlite3.connect(str(CACHE_DB), timeout=5.0) as conn:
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
        with sqlite3.connect(str(config.CHECKPOINTS_DB)) as conn:
            rows = conn.execute("SELECT DISTINCT thread_id FROM checkpoints").fetchall()
        return sorted((str(r[0]) for r in rows), reverse=True)
    except Exception as exc:
        logger.warning("Failed to list checkpoints thread_ids: %s", exc)
        return []


def _safe_json(obj: Any) -> Any:
    """Convert any LangGraph/datetime/non-JSON values safely."""
    try:
        return json.loads(json.dumps(obj, default=str, ensure_ascii=False))
    except Exception:
        return str(obj)


def _read_cache_key(key: str) -> dict[str, Any] | None:
    if not CACHE_DB.is_file():
        return None
    try:
        with sqlite3.connect(str(CACHE_DB)) as conn:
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

    return {
        "thread_id": thread_id,
        "user_goal": cv_final.get("user_goal", ""),
        "selected_screener": cv_final.get("selected_screener", ""),
        "attempt": int(cv_final.get("attempt") or 1),
        "market_regime": _safe_json(cv_final.get("market_regime") or {}),
        "market_pulse_date": mp_date,
        "upstox_eod_date": eod_date,
        "page_loads_used": int(cv_final.get("page_loads_used") or 0),
        "max_page_loads": int(cv_final.get("max_page_loads") or config.LIMITS.get("max_page_loads", 18)),
        "applied_filters": _safe_json(cv_final.get("applied_filters") or {}),
        "skipped_filters": _safe_json(cv_final.get("skipped_filters") or []),
        "data_gaps": _safe_json(cv_final.get("data_gaps") or []),
        "evaluations": _safe_json(cv_final.get("evaluations") or []),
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
            with sqlite3.connect(str(JOURNAL_DB)) as conn:
                for (t,) in conn.execute("SELECT DISTINCT ticker FROM journal_entries").fetchall():
                    if t:
                        tickers.add(str(t).upper())
        except Exception as exc:
            errors.append(f"journal.db: {exc}")
    if CACHE_DB.is_file():
        try:
            with sqlite3.connect(str(CACHE_DB)) as conn:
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
    """Search exported CSVs by mtime (newest first) for `sym` to retrieve latest row + ISIN."""
    for csv_fp in _list_export_csvs_newest():
        try:
            df = pd.read_csv(csv_fp)
            df.columns = [" ".join(str(c).split()) for c in df.columns]
            code_col = "NSE Code" if "NSE Code" in df.columns else ("BSE Code" if "BSE Code" in df.columns else None)
            if not code_col:
                continue
            hit = df[df[code_col].astype(str).str.replace(".0", "", regex=False).str.strip().str.upper() == sym]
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
            with sqlite3.connect(str(JOURNAL_DB)) as conn:
                conn.row_factory = sqlite3.Row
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
    if CACHE_DB.is_file():
        try:
            with sqlite3.connect(str(CACHE_DB)) as conn:
                prefix = f"upstox:daily:{inst_key}:" if inst_key else ""
                if prefix:
                    row = conn.execute(
                        "SELECT payload_json FROM cache_entries WHERE key LIKE ? ORDER BY created_at DESC LIMIT 1",
                        (prefix + "%",),
                    ).fetchone()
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
        "portfolio_context": _safe_json(pf_ctx),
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
    approved_plugins = [
        {
            "name": p["name"],
            "status": p.get("status", "ok"),
            "track": p.get("track", ""),
            "rank_preset": p.get("rank_preset", ""),
            "signature_columns": list(p.get("signature_columns") or ()),
            "runs": (usage_stats.get(p["name"]) or {}).get("runs", 0),
            "hits": (usage_stats.get(p["name"]) or {}).get("hits", 0),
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
            with sqlite3.connect(str(JOURNAL_DB)) as conn:
                conn.row_factory = sqlite3.Row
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
            scan_quality = ResearchJournal(JOURNAL_DB).list_scan_quality(limit=20)
        except Exception as exc:
            errors.append(f"scan_quality: {exc}")

    open_radar: list[dict[str, Any]] = []
    if JOURNAL_DB.is_file():
        try:
            open_radar = ResearchJournal(JOURNAL_DB).get_open_radar_triggers(limit=15)
        except Exception as exc:
            errors.append(f"open_radar: {exc}")
    reviews = None
    if REVIEWS_JSON_PATH.is_file():
        try:
            reviews = json.loads(REVIEWS_JSON_PATH.read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append(f"journal_reviews.json: {exc}")

    return {
        "entries": rows,
        "open_radar": open_radar,
        "scan_quality": _safe_json(scan_quality),
        "reviews": reviews,
        "available_decisions": available_decisions,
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
        with sqlite3.connect(str(JOURNAL_DB)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT * FROM journal_entries
                WHERE action IN ('PRIORITY_WATCHLIST', 'ADD_TO_WATCHLIST', 'TRACK_WAIT_FOR_ENTRY', 'ALERT_ONLY', 'VERIFY_GAP')
                ORDER BY id DESC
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
    if not _RUN_LOCK.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="Another scan or browser operation is already running.")

    _prune_active_streams()
    thread_id = f"scan_{datetime.now():%Y%m%d_%H%M%S}"
    ev_queue: queue.Queue[dict[str, Any] | None] = queue.Queue()
    _ACTIVE_STREAMS[thread_id] = {"queue": ev_queue, "status": "running", "started_at": time.time()}

    def _worker():
        conn = None
        try:
            ev_queue.put({"event": "started", "thread_id": thread_id, "goal": req.goal, "dry_run": req.dry_run})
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
                "evaluations": [],
                "proposed_actions": [],
                "execution_logs": [],
                "auth_paused": False,
                "dry_run": req.dry_run,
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
            if not final_vals.get("auth_paused") and final_vals.get("evaluations"):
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


@app.get("/api/runs/stream/{thread_id}")
async def api_stream_run(thread_id: str):
    slot = _ACTIVE_STREAMS.get(thread_id)
    if not slot:
        raise HTTPException(status_code=404, detail="Active stream not found")
    ev_q: queue.Queue = slot["queue"]

    async def _gen():
        while True:
            try:
                item = ev_q.get_nowait()
            except queue.Empty:
                await asyncio.sleep(0.35)
                continue
            if item is None:
                yield "data: {\"event\":\"stream_end\"}\n\n"
                break
            yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"

    return StreamingResponse(_gen(), media_type="text/event-stream")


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
    sym = req.ticker.strip().upper()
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
def api_run_journal_review():
    j = ResearchJournal(JOURNAL_DB)
    all_entries = j.list_due_reviews(horizon_days=30)
    nifty, status = upstox_data.fetch_daily_candles(upstox_data.NIFTY50_KEY, days=450)
    rows: list[dict[str, Any]] = []
    for h in journal_review.DEFAULT_HORIZONS:
        rows.extend(
            journal_review.compute_review_rows(
                all_entries,
                h,
                candle_fetcher=lambda k: upstox_data.fetch_daily_candles(k, days=450)[0],
                nifty_candles=nifty,
            )
        )
    out_path = journal_review.save_reviews_summary(rows, out_path=REVIEWS_JSON_PATH)
    return {"status": status, "saved": str(out_path), "summary": journal_review.summarize_reviews_by_track(rows)}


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

    errors: list[str] = []
    results_json = backtest_lab.DEFAULT_RESULTS_JSON
    if results_json.is_file():
        try:
            data = json.loads(results_json.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("results"):
                return _safe_json(
                    {
                        **data,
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
    return _safe_json(
        {
            "updated_at": local["updated_at"],
            "results": _annotate_bias(local["results"]),
            "blockers": local.get("blockers") or {},
            "screeners": sorted(config.SCREENERS.keys()),
            "freqs": list(backtest_lab.FREQ_VALUES.keys()),
            "groups": list(backtest_lab.GROUP_VALUES.keys()),
            "errors": errors,
        }
    )


@app.post("/api/backtests/analyze")
def api_analyze_backtests_local():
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
def api_fetch_backtests_live():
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


@app.post("/api/backtests/run")
def api_run_single_backtest(req: BacktestRunRequest):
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
# Persistent Tracking Bench endpoints (0 LLM tokens, Upstox V3 EOD only)
# ---------------------------------------------------------------------------


@app.get("/api/bench")
def api_get_bench(state: str = Query(default=""), include_archived: bool = Query(default=False)):
    bt = bench_tracker.BenchTracker(JOURNAL_DB)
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
    for r in rows:
        if not str(r.get("data_status") or "").strip():
            r["data_status"] = "UNKNOWN"
        raw_tr = r.get("trigger_rule_json")
        if isinstance(raw_tr, str) and raw_tr.strip():
            try:
                r["trigger_rule"] = json.loads(raw_tr)
            except Exception:
                r["trigger_rule"] = None
    return _safe_json(
        {
            "positions": rows,
            "counts": counts,
            "total_active": len(all_active),
            "cap": bench_tracker.DEFAULT_BENCH_CAP,
            "issue_count": issue_count,
            "custom_triggers_fired": custom_fired_count,
            "last_check_at": last_check_at,
        }
    )


@app.post("/api/bench/sync")
def api_bench_sync():
    bt = bench_tracker.BenchTracker(JOURNAL_DB)
    return _safe_json(bt.sync_from_journal())


@app.post("/api/bench/check")
def api_bench_check(req: BenchCheckRequest):
    bt = bench_tracker.BenchTracker(JOURNAL_DB)
    regime = bench_tracker._detect_current_regime()
    res = bt.run_check(regime_stance=regime, send_telegram=req.send_telegram)
    return _safe_json({**res, "regime": regime})


@app.get("/api/bench/{ticker}/events")
def api_bench_events(ticker: str):
    bt = bench_tracker.BenchTracker(JOURNAL_DB)
    sym = re.sub(r"[^A-Z0-9._-]+", "", ticker.strip().upper())
    return _safe_json({"ticker": sym, "events": bt.get_events(sym)})


@app.post("/api/bench/{ticker}/action")
def api_bench_action(ticker: str, req: BenchActionRequest):
    bt = bench_tracker.BenchTracker(JOURNAL_DB)
    sym = re.sub(r"[^A-Z0-9._-]+", "", ticker.strip().upper())
    try:
        res = bt.apply_user_action(
            sym,
            req.action,
            price=req.price,
            entry_date=req.entry_date,
            horizon=req.horizon,
            note=req.note,
        )
        return _safe_json(res)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/stocks/{ticker}/research")
def api_single_stock_research(ticker: str, req: SingleResearchRequest):
    """Manual button-triggered single-stock deep research (never mutates watchlists)."""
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


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser(description="Run local Trendlyne Research Desk UI server")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    print(f"[ui_server] Starting Research Desk Story UI at http://127.0.0.1:{args.port}")
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
