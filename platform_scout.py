"""Offline Platform Scout: Curiosity, Opportunity-Gap & Efficiency Auditor.

Runs outside the daily scan (0 daily scan tokens). Audits local research artifacts
deterministically first:
  - data/journal.db      (track balance, grades, timing, pending/declined decisions)
  - exports/report_*.md  (recurring data gaps, verifier flags, stale NEW=0 scans, page budget)
  - data/cache.db        (cache hit inventory by source & DB size)
  - data/screener_specs/ vs data/trendlyne_params_india.json (untested free/Basic factors)

Optionally makes 1 bounded call to gemini-3.1-flash-lite to synthesize tool_gap ideas
and playbook rule candidates (never auto-edits core code, playbook.json, or approved tools).
With --stage-top N, writes validated draft screeners strictly to tl_tools/staging/.

Usage:
    python platform_scout.py --offline
    python platform_scout.py --stage-top 1
    python platform_scout.py --offline --stage-top 1
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import tempfile
import re
import sqlite3
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

import config
from screener_builder import (
    FULL_PARAM_CATALOG_PATH,
    PARAM_CATALOG_PATH,
    SPECS_DIR,
    SmartScreenerSpec,
    build_staged_screener_bundle,
    load_param_catalog,
    validate_spec_params,
)
from tool_promoter import APPROVED_DIR, RETIRED_DIR, STAGING_DIR, validate_staged_tool
from tl_tools.core.db import open_db

SCOUT_MEMOS_DIR = config.DATA_DIR / "scout_memos"
BACKLOG_PATH = config.DATA_DIR / "curiosity_backlog.json"
RESEARCH_LIBRARY_PATH = config.DATA_DIR / "research_library.json"
DEFAULT_CACHE_DB = config.DATA_DIR / "cache.db"
DEFAULT_JOURNAL_DB = config.DATA_DIR / "journal.db"
DEFAULT_REVIEWS_PATH = config.DATA_DIR / "journal_reviews.json"
PROPOSALS_PATH = config.DATA_DIR / "calibration_proposals.json"

_NULL_TRAP_RE = re.compile(r"\b(?:GSM\s+stage|ASM\s+Long\s+term\s+stage|ASM\s+Short\s+term\s+stage)\s*(?:==|=)\s*0\b", re.I)


class ToolGapIdea(BaseModel):
    name: str = Field(description="Short snake_case idea name")
    problem: str = Field(description="Concrete bottleneck or data gap observed (<=18 words)")
    savings: str = Field(description="Expected token, page-load, or accuracy gain (<=14 words)")
    source: str = Field(description="Public API, official filing, or existing Trendlyne tab")


class ScoutSynthesis(BaseModel):
    top_observations: list[str] = Field(default_factory=list, max_length=4)
    tool_gaps: list[ToolGapIdea] = Field(default_factory=list, max_length=3)
    playbook_candidates: list[str] = Field(default_factory=list, max_length=2)
    next_hypothesis_note: str = ""


# Curated, strictly read-only, Trendlyne India Basic/Free hypothesis bank.
# Every parameter name is validated against data/trendlyne_params_india.json before staging.
CURIOSITY_HYPOTHESES: tuple[SmartScreenerSpec, ...] = (
    SmartScreenerSpec(
        name="pe_pbv_buy_zone_quality",
        track="long_term",
        description="High-durability compounders trading inside historical PE or PBV buy zones",
        one_line_menu="Screen quality stocks in PE/PBV buy zones",
        trendlyne_query=(
            "( Trendlyne Durability Score > 60 ) AND ( Trendlyne Valuation Score > 55 ) AND "
            "( ROE Annual % > 14 ) AND ( Revenue Growth Annual YoY % > 5 ) AND "
            "( Net Profit Annual YoY Growth % > 5 ) AND ( Market Capitalization > 500 ) AND "
            "( ( Is Stock In PE Buy Zone = 1 ) OR ( Is Stock In PBV Buy Zone = 1 ) )"
        ),
        required_columns=[
            "Stock", "NSE code", "BSE code", "ISIN", "Sector",
            "Current Price", "Market Capitalization",
            "Trendlyne Durability Score", "Trendlyne Valuation Score", "Trendlyne Momentum Score",
            "PE TTM Price to Earnings", "PE 3Yr Average", "PE 5Yr Average",
            "Is Stock In PE Buy Zone", "Is Stock In PBV Buy Zone",
            "ROE Annual %", "Revenue Growth Annual YoY %", "Net Profit Annual YoY Growth %",
        ],
        recommended_filters={"min_dvm_durability": 60, "min_valuation_score": 55, "min_market_cap": 500, "min_roe": 14.0},
        rank_preset="value",
        page_size=50,
    ),
    SmartScreenerSpec(
        name="cashflow_margin_expanders",
        track="long_term",
        description="Operating cash-flow compounders with YoY operating margin expansion",
        one_line_menu="Screen OCF compounders with rising margins",
        trendlyne_query=(
            "( Trendlyne Durability Score > 60 ) AND ( Operating Cash Flow 3Yr Growth % > 10 ) AND "
            "( Operating Profit Qtr Margin% YoY Change > 0.5 ) AND ( Revenue Growth Qtr YoY % > 5 ) AND "
            "( Total Debt to Total Equity Annual < 0.8 ) AND ( Market Capitalization > 500 )"
        ),
        required_columns=[
            "Stock", "NSE code", "BSE code", "ISIN", "Sector",
            "Current Price", "Market Capitalization",
            "Trendlyne Durability Score", "Trendlyne Valuation Score", "Trendlyne Momentum Score",
            "Cash from Operating Activity Annual", "Operating Cash Flow 3Yr Growth %",
            "Operting Profit Margin Annual %", "Operating Profit Qtr Margin% YoY Change",
            "Revenue Growth Qtr YoY %", "Total Debt to Total Equity Annual",
        ],
        recommended_filters={"min_dvm_durability": 60, "min_market_cap": 500},
        rank_preset="long_term",
        page_size=50,
    ),
    SmartScreenerSpec(
        name="insider_mf_early_conviction",
        track="long_term",
        description="Stocks with recent insider/SAST buying and 1-month MF accumulation",
        one_line_menu="Screen insider buying + monthly MF adds",
        trendlyne_query=(
            "( Trendlyne Durability Score > 50 ) AND "
            "( Insider & SAST Buys as %Total Shares Last Month > 0 ) AND "
            "( MF holding change 1Month % > 0 ) AND "
            "( Promoter holding pledge percentage % Qtr < 5 ) AND "
            "( Market Capitalization > 300 )"
        ),
        required_columns=[
            "Stock", "NSE code", "BSE code", "ISIN", "Sector",
            "Current Price", "Market Capitalization",
            "Trendlyne Durability Score", "Trendlyne Valuation Score", "Trendlyne Momentum Score",
            "Insider & SAST Buys as %Total Shares Last Month",
            "MF holding change 1Month %", "MF holding change 3Month%",
            "Promoter holding change QoQ %", "Promoter holding pledge percentage % Qtr",
        ],
        recommended_filters={"min_dvm_durability": 50, "min_market_cap": 300},
        rank_preset="quality",
        page_size=50,
    ),
    SmartScreenerSpec(
        name="broker_upgrade_rs_leaders",
        track="swing",
        description="Analyst-upgraded stocks outperforming Nifty500 over 1 and 3 months",
        one_line_menu="Screen broker upgrades with strong RS",
        trendlyne_query=(
            "( Trendlyne Durability Score > 55 ) AND ( Broker 3M Recommendation upgrades >= 1 ) AND "
            "( Relative returns vs Nifty500 month% > 0 ) AND ( Relative returns vs Nifty500 quarter% > 0 ) AND "
            "( Market Capitalization > 500 )"
        ),
        required_columns=[
            "Stock", "NSE code", "BSE code", "ISIN", "Sector",
            "Current Price", "Market Capitalization",
            "Trendlyne Durability Score", "Trendlyne Valuation Score", "Trendlyne Momentum Score",
            "Broker 1M Recommendation upgrades", "Broker 3M Recommendation upgrades",
            "Broker average target upside potential%",
            "Relative returns vs Nifty500 month%", "Relative returns vs Nifty500 quarter%",
        ],
        recommended_filters={"min_dvm_durability": 55, "min_market_cap": 500},
        rank_preset="swing",
        page_size=50,
    ),
    SmartScreenerSpec(
        name="golden_cross_delivery_swing",
        track="swing",
        description="50D/200D SMA uptrend setups backed by monthly delivery accumulation",
        one_line_menu="Screen golden-cross setups with delivery volume",
        trendlyne_query=(
            "( Trendlyne Durability Score > 55 ) AND ( % Distance 50D SMA over 200D SMA > 0 ) AND "
            "( % LTP Above 50D SMA > 0 ) AND ( Delivery% volume Avg Month > 40 ) AND "
            "( Day RSI >= 45 ) AND ( Day RSI <= 72 ) AND ( Market Capitalization > 300 )"
        ),
        required_columns=[
            "Stock", "NSE code", "BSE code", "ISIN", "Sector",
            "Current Price", "Market Capitalization",
            "Trendlyne Durability Score", "Trendlyne Valuation Score", "Trendlyne Momentum Score",
            "Golden Cross Day", "% Distance 50D SMA over 200D SMA", "% LTP Above 50D SMA",
            "Day RSI", "Delivery% volume Avg Month", "Delivery% volume end of day",
        ],
        recommended_filters={"min_dvm_durability": 55, "min_market_cap": 300},
        rank_preset="swing",
        page_size=50,
    ),
)


def _load_backlog_checked(path: Path | None = None) -> tuple[dict[str, dict[str, Any]], list[str]]:
    fp = path or BACKLOG_PATH
    if not fp.is_file():
        return {}, []
    try:
        raw = json.loads(fp.read_text(encoding="utf-8"))
    except Exception as exc:
        return {}, [f"curiosity_backlog.json: invalid JSON ({type(exc).__name__})"]
    if not isinstance(raw, dict):
        return {}, ["curiosity_backlog.json: expected JSON object"]
    return raw, []


def _load_backlog(path: Path | None = None) -> dict[str, dict[str, Any]]:
    return _load_backlog_checked(path)[0]


def _save_backlog(backlog: dict[str, dict[str, Any]], path: Path | None = None) -> None:
    fp = path or BACKLOG_PATH
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_text(json.dumps(backlog, indent=2, ensure_ascii=False), encoding="utf-8")


def audit_journal(db_path: Path | None = None) -> dict[str, Any]:
    fp = db_path or DEFAULT_JOURNAL_DB
    if not fp.is_file():
        return {"present": False, "total": 0, "errors": []}
    try:
        with open_db(fp) as conn:
            rows = conn.execute(
                "SELECT track, action, quality_grade, entry_timing, user_decision, is_bfsi, biggest_risk, revisit_trigger "
                "FROM journal_entries"
            ).fetchall()
    except Exception as exc:
        return {
            "present": True,
            "error": type(exc).__name__,
            "errors": [f"journal.db: {type(exc).__name__}: {exc}"],
            "total": 0,
        }

    tracks = Counter(r["track"] or "unknown" for r in rows)
    actions = Counter(r["action"] or "unknown" for r in rows)
    timings = Counter(r["entry_timing"] or "unknown" for r in rows)
    decisions = Counter(r["user_decision"] or "pending" for r in rows)
    grades = Counter(r["quality_grade"] or "unknown" for r in rows)
    open_radar = sum(1 for r in rows if r["action"] in ("TRACK_WAIT_FOR_ENTRY", "VERIFY_GAP") and (r["revisit_trigger"] or "").strip())
    return {
        "present": True,
        "total": len(rows),
        "tracks": dict(tracks),
        "actions": dict(actions),
        "timings": dict(timings),
        "grades": dict(grades),
        "decisions": dict(decisions),
        "bfsi_count": sum(1 for r in rows if r["is_bfsi"]),
        "open_radar_count": open_radar,
        "errors": [],
    }


def audit_reports(exports_dir: Path | None = None, limit: int = 10) -> dict[str, Any]:
    d = exports_dir or config.EXPORTS_DIR
    if not d.is_dir():
        return {"count": 0, "data_gaps": {}, "verifier_flags": 0, "stale_new_zero": 0, "avg_pages_used": None, "errors": []}

    files = sorted(d.glob("report_*.md"), reverse=True)[:limit]
    gap_counter: Counter[str] = Counter()
    verifier_flags = 0
    stale_new_zero = 0
    page_usages: list[int] = []
    errors: list[str] = []

    for fp in files:
        try:
            txt = fp.read_text(encoding="utf-8", errors="ignore")
        except Exception as exc:
            errors.append(f"{fp.name}: read failed ({type(exc).__name__})")
            continue
        if re.search(r"NEW\s*=\s*0\b", txt):
            stale_new_zero += 1
        pm = re.search(r"Page Budget:\s*(\d+)\s*/\s*(\d+)", txt)
        if pm:
            page_usages.append(int(pm.group(1)))

        in_gaps = False
        in_ver = False
        for ln in txt.splitlines():
            s = ln.strip()
            if s.startswith("## "):
                in_gaps = s.lower().startswith("## data gaps")
                in_ver = s.lower().startswith("## verification guard")
                continue
            if in_gaps and s.startswith("- "):
                norm = re.sub(r"\b[A-Z0-9]{3,12}\b(?=\s*:)", "<TICKER>", s[2:].strip())
                gap_counter[norm[:100]] += 1
            if in_ver and s.startswith("- ") and "All " not in s and "passed numeric" not in s:
                verifier_flags += 1

    return {
        "count": len(files),
        "data_gaps": dict(gap_counter.most_common(6)),
        "verifier_flags": verifier_flags,
        "stale_new_zero": stale_new_zero,
        "avg_pages_used": round(sum(page_usages) / len(page_usages), 1) if page_usages else None,
        "errors": errors,
    }


def audit_cache(db_path: Path | None = None) -> dict[str, Any]:
    fp = db_path or DEFAULT_CACHE_DB
    if not fp.is_file():
        return {"present": False, "total_keys": 0, "prefixes": {}, "size_kb": 0.0, "errors": []}
    try:
        with open_db(fp, row_factory=False) as conn:
            rows = conn.execute("SELECT key FROM cache_entries").fetchall()
    except Exception as exc:
        return {
            "present": True,
            "total_keys": 0,
            "prefixes": {},
            "size_kb": round(fp.stat().st_size / 1024, 1),
            "errors": [f"cache.db: {type(exc).__name__}: {exc}"],
        }

    prefixes = Counter(str(r[0]).split(":", 1)[0] for r in rows)
    return {
        "present": True,
        "total_keys": len(rows),
        "prefixes": dict(prefixes),
        "size_kb": round(fp.stat().st_size / 1024, 1),
        "errors": [],
    }


def audit_unused_factor_categories(
    *,
    specs_dir: Path | None = None,
    max_tier: str = "Basic Plan",
) -> dict[str, Any]:
    catalog = load_param_catalog(max_tier=max_tier)
    s_dir = specs_dir or SPECS_DIR
    used_params: set[str] = set()
    existing_specs: list[str] = []
    errors: list[str] = []
    if s_dir.is_dir():
        for fp in s_dir.glob("*.json"):
            existing_specs.append(fp.stem)
            try:
                data = json.loads(fp.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    errors.append(f"{fp.name}: expected JSON object")
                    continue
                used_params.update(data.get("required_columns") or [])
                q = str(data.get("trendlyne_query") or "")
                for p_name in catalog:
                    if p_name in q:
                        used_params.add(p_name)
            except Exception as exc:
                errors.append(f"{fp.name}: invalid JSON ({type(exc).__name__})")
                continue

    cat_total: Counter[str] = Counter()
    cat_used: Counter[str] = Counter()
    for name, entry in catalog.items():
        c = str(entry.get("category") or "Other")
        cat_total[c] += 1
        if name in used_params:
            cat_used[c] += 1

    unexplored = sorted(c for c in cat_total if cat_used[c] == 0 and c not in ("View Only", "Market Cap", "Price"))
    return {
        "catalog_size": len(catalog),
        "used_param_count": sum(1 for n in catalog if n in used_params),
        "existing_specs": sorted(existing_specs),
        "unexplored_categories": unexplored,
        "errors": errors,
    }


def select_fresh_hypotheses(
    *,
    limit: int = 3,
    specs_dir: Path | None = None,
    staging_dir: Path | None = None,
    approved_dir: Path | None = None,
    backlog_path: Path | None = None,
    max_tier: str = "Basic Plan",
) -> list[SmartScreenerSpec]:
    s_dir = specs_dir or SPECS_DIR
    st_dir = staging_dir or STAGING_DIR
    ap_dir = approved_dir or APPROVED_DIR
    backlog = _load_backlog(backlog_path)

    taken: set[str] = set()
    for d in (st_dir, ap_dir, RETIRED_DIR):
        if d.is_dir():
            taken.update(p.name for p in d.iterdir() if p.is_dir() and not p.name.startswith("__"))
    if s_dir.is_dir():
        taken.update(p.stem for p in s_dir.glob("*.json"))
    for name, meta in backlog.items():
        if meta.get("status") in ("staged", "promoted", "retired"):
            taken.add(name)

    fresh: list[SmartScreenerSpec] = []
    for spec in CURIOSITY_HYPOTHESES:
        if spec.name in taken:
            continue
        if not validate_spec_params(spec, max_tier=max_tier)["valid"]:
            continue
        fresh.append(spec)
        if len(fresh) >= limit:
            break
    return fresh


def build_deterministic_tool_gaps(
    journal: dict[str, Any],
    reports: dict[str, Any],
    coverage: dict[str, Any],
) -> list[dict[str, str]]:
    gaps: list[dict[str, str]] = []
    if any("10 rows" in k for k in (reports.get("data_gaps") or {})):
        gaps.append({
            "name": "screener_page_size_guard",
            "problem": "Screener exports truncated to 10 rows instead of 50.",
            "savings": "5x wider candidate pool per Trendlyne page load.",
            "source": "Trendlyne screener UI Page Size control",
        })
    if any("Skipped missing CSV filters" in k for k in (reports.get("data_gaps") or {})):
        gaps.append({
            "name": "custom_column_alignment",
            "problem": "Some config.FILTERS keys are missing in exported CSVs.",
            "savings": "Eliminates silent filter skips & wasted retries.",
            "source": "Saved Trendlyne custom screener columns",
        })
    if reports.get("stale_new_zero", 0) >= 1:
        gaps.append({
            "name": "multi_screener_rotation",
            "problem": "Same screener returning NEW=0 candidates across runs.",
            "savings": "Zero wasted LLM analysis on repeat tickers.",
            "source": "config.SCREENERS + staged presets",
        })
    if journal.get("tracks", {}).get("swing", 0) == 0:
        gaps.append({
            "name": "swing_screener_feed",
            "problem": "Zero swing setups logged in journal.db so far.",
            "savings": "Captures weekly breakouts without extra LLM calls.",
            "source": "Trendlyne swing_breakouts / golden_cross_delivery_swing",
        })
    if "Insider" in (coverage.get("unexplored_categories") or []) or "Broker" in (coverage.get("unexplored_categories") or []):
        gaps.append({
            "name": "insider_broker_signal_tool",
            "problem": "Insider/SAST buys and broker upgrades unused in scans.",
            "savings": "Replaces guesswork with free structured conviction signals.",
            "source": "Trendlyne Basic/Free parameter catalog",
        })
    if journal.get("total", 0) > 0:
        gaps.append({
            "name": "outcome_calibration_loop",
            "problem": "Periodic 30/90/180/365d excess-return check vs NIFTY 50.",
            "savings": "Retires weak factors and sharpens playbook rules at 0 tokens.",
            "source": "journal_review.py + read-only Upstox V3 candles",
        })
    return gaps[:4]


def _check_playbook_hygiene_checked(playbook_path: Path | None = None) -> tuple[list[str], list[str]]:
    fp = playbook_path or (config.DATA_DIR / "playbook.json")
    if not fp.is_file():
        return [], []
    notes: list[str] = []
    errors: list[str] = []
    try:
        items = json.loads(fp.read_text(encoding="utf-8"))
    except Exception as exc:
        return [], [f"playbook.json: invalid JSON ({type(exc).__name__})"]
    if not isinstance(items, list):
        errors.append("playbook.json: expected JSON list")
        return [], errors
    for entry in items:
        if not isinstance(entry, dict):
            continue
        rule = str(entry.get("rule", ""))
        if re.search(r"\bQoQ\b", rule, re.I) and "YoY" not in rule:
            notes.append(f"Review playbook rule using QoQ without YoY seasonality guard: \"{rule}\"")
    return notes, errors


def _check_playbook_hygiene(playbook_path: Path | None = None) -> list[str]:
    return _check_playbook_hygiene_checked(playbook_path)[0]


def _active_catalog_path(full: bool = False) -> Path:
    if full and FULL_PARAM_CATALOG_PATH.is_file():
        return FULL_PARAM_CATALOG_PATH
    return PARAM_CATALOG_PATH


def load_research_library_checked(path: Path | None = None) -> tuple[list[dict[str, Any]], list[str]]:
    fp = path or RESEARCH_LIBRARY_PATH
    if not fp.is_file():
        return [], []
    try:
        raw = json.loads(fp.read_text(encoding="utf-8"))
    except Exception as exc:
        return [], [f"research_library.json: invalid JSON ({type(exc).__name__})"]
    if not isinstance(raw, dict):
        return [], ["research_library.json: expected JSON object"]
    fws = raw.get("frameworks", [])
    if not isinstance(fws, list):
        return [], ["research_library.json: 'frameworks' must be a list"]
    return [f for f in fws if isinstance(f, dict) and f.get("id")], []


def load_research_library(path: Path | None = None) -> list[dict[str, Any]]:
    return load_research_library_checked(path)[0]


def _pct(num: int | float, den: int | float) -> float:
    return round((float(num) / float(den)) * 100.0, 1) if den else 0.0


def _detect_latest_regime(exports_dir: Path | None = None) -> str:
    d = exports_dir or config.EXPORTS_DIR
    if not d.is_dir():
        return "NEUTRAL"
    files = sorted(d.glob("report_*.md"), reverse=True)[:3]
    for fp in files:
        txt = fp.read_text(encoding="utf-8", errors="ignore")
        m = re.search(r"Market Regime:\s*\*\*(RISK_ON|RISK_OFF|NEUTRAL)\*\*|Market Regime:\s*(RISK_ON|RISK_OFF|NEUTRAL)", txt)
        if m:
            return m.group(1) or m.group(2)
    return "NEUTRAL"


def rank_research_frameworks(
    frameworks: list[dict[str, Any]],
    *,
    regime: str = "NEUTRAL",
    journal: dict[str, Any] | None = None,
    backlog: dict[str, dict[str, Any]] | None = None,
    reviews_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Prioritize evidence-backed frameworks by regime fit, track balance, outcomes, and freshness."""
    j = journal or {}
    tracks = j.get("tracks") or {}
    lt_cnt = int(tracks.get("long_term", 0))
    sw_cnt = int(tracks.get("swing", 0))
    bl = backlog or {}

    # Optional outcome tilt once journal_review.py populates data/journal_reviews.json
    track_bonus: dict[str, float] = {}
    rp = reviews_path or DEFAULT_REVIEWS_PATH
    if rp.is_file():
        try:
            rev = json.loads(rp.read_text(encoding="utf-8"))
            if isinstance(rev, dict):
                for tr, stats in (rev.get("by_track") or {}).items():
                    avg_ex = float(stats.get("avg_excess_pct", 0.0))
                    track_bonus[tr] = max(-2.0, min(2.0, avg_ex / 5.0))
        except Exception:
            pass

    used_fw_counts: Counter[str] = Counter(
        str(meta.get("framework_id") or "") for meta in bl.values() if isinstance(meta, dict)
    )
    scored: list[tuple[float, dict[str, Any]]] = []
    for fw in frameworks:
        score = 0.0
        if regime in (fw.get("best_regimes") or []):
            score += 3.0
        if fw.get("backtest_priority"):
            score += 1.0
        tr = str(fw.get("track") or "long_term")
        if tr == "swing" and sw_cnt < lt_cnt:
            score += 1.5
        elif tr == "long_term" and lt_cnt < sw_cnt:
            score += 1.5
        score += track_bonus.get(tr, 0.0)
        score -= 2.0 * used_fw_counts.get(str(fw.get("id", "")), 0)
        scored.append((score, fw))

    scored.sort(key=lambda x: x[0], reverse=True)
    return [x[1] for x in scored]


def _propose_dynamic_spec_with_llm(
    framework: dict[str, Any],
    *,
    regime: str,
    taken_names: set[str],
    max_tier: str = "Basic Plan",
) -> SmartScreenerSpec | None:
    """Design 1 novel, catalog-validated Trendlyne screener grounded in a research framework."""
    api_key = os.getenv("GOOGLE_API_KEY", "").strip()
    if not api_key:
        return None
    full_path = _active_catalog_path(full=True)
    catalog = load_param_catalog(max_tier=max_tier, catalog_path=full_path)
    allowed_subset = [p for p in (framework.get("candidate_params") or []) if p in catalog]
    # Add a compact slice of core identity/DVM/market-cap columns
    for base in (
        "NSE code", "BSE code", "ISIN", "Sector", "Current Price", "Market Capitalization",
        "Trendlyne Durability Score", "Trendlyne Valuation Score", "Trendlyne Momentum Score",
        "ROE Annual %", "Revenue Growth Annual YoY %", "Net Profit Annual YoY Growth %",
        "Revenue Growth Qtr YoY %", "Net Profit Qtr Growth YoY %",
    ):
        if base in catalog and base not in allowed_subset:
            allowed_subset.append(base)
    if not allowed_subset:
        return None

    try:
        from langchain_core.messages import HumanMessage, SystemMessage
        from langchain_google_genai import ChatGoogleGenerativeAI

        llm = ChatGoogleGenerativeAI(
            model=config.MODELS["commander"],
            google_api_key=api_key,
            request_timeout=float(config.LIMITS.get("llm_timeout_sec", 30)),
            retries=0,
        )
        chain = llm.with_structured_output(SmartScreenerSpec)
        sys_msg = SystemMessage(
            content=(
                "Design ONE practical, research-backed Trendlyne custom screener for Indian NSE/BSE stocks.\n"
                "CRITICAL DISTINCTION:\n"
                "- trendlyne_query and required_columns: use ONLY exact parameter names verbatim from allowed_params "
                "(example query: '( Trendlyne Momentum Score > 60 ) AND ( Relative returns vs Nifty500 month% > 0 ) AND ( Market Capitalization > 500 )').\n"
                f"- recommended_filters: ONLY use Python filter keys from {list(config.FILTER_BOUNDS.keys())} "
                "(NEVER put those snake_case keys inside trendlyne_query).\n"
                "Use Trendlyne syntax: parenthesized clauses joined by uppercase AND/OR, single '=' for equality. "
                "NEVER filter on 'GSM stage = 0' or 'ASM Long term stage = 0' (clean stocks are stored as NULL). "
                "Always include Stock, NSE code, BSE code, ISIN, Sector, Market Capitalization in required_columns. "
                f"Pick a fresh snake_case name NOT in {sorted(taken_names)}."
            )
        )
        hum_msg = HumanMessage(
            content=json.dumps({
                "market_regime": regime,
                "framework": {
                    "id": framework.get("id"),
                    "name": framework.get("name"),
                    "track": framework.get("track"),
                    "source_basis": framework.get("source_basis"),
                    "why_it_works_in_india": framework.get("why_it_works_in_india"),
                    "failure_modes": framework.get("failure_modes"),
                    "bfsi_note": framework.get("bfsi_note"),
                },
                "allowed_params": allowed_subset,
            }, ensure_ascii=False)
        )
        spec: SmartScreenerSpec = chain.invoke([sys_msg, hum_msg])
        clean_name = re.sub(r"[^a-z0-9_]+", "_", (spec.name or "").strip().lower()).strip("_")[:40]
        if not clean_name or clean_name in taken_names:
            return None
        if _NULL_TRAP_RE.search(spec.trendlyne_query or ""):
            return None
        spec.name = clean_name
        check = validate_spec_params(spec, max_tier=max_tier, catalog_path=full_path)
        if not check["valid"]:
            return None
        return spec
    except Exception:
        return None


def _synthesize_with_llm(audit_bundle: dict[str, Any]) -> ScoutSynthesis | None:
    api_key = os.getenv("GOOGLE_API_KEY", "").strip()
    if not api_key:
        return None
    try:
        from langchain_core.messages import HumanMessage, SystemMessage
        from langchain_google_genai import ChatGoogleGenerativeAI

        llm = ChatGoogleGenerativeAI(
            model=config.MODELS["commander"],
            google_api_key=api_key,
            request_timeout=float(config.LIMITS.get("llm_timeout_sec", 30)),
            retries=0,
        )
        chain = llm.with_structured_output(ScoutSynthesis)
        sys_msg = SystemMessage(
            content=(
                "You are an offline Platform Scout for an Indian equity research bot (long-term & swing). "
                "Be brutally honest, concise, and cost-focused. Cite pre-computed percentages verbatim from "
                "audit.metrics_pct — NEVER calculate or invent percentages yourself. Suggest concrete "
                "observations, high-ROI read-only tool gaps that cut tokens/pages, and 1-line playbook candidates. "
                "Never suggest autonomous trading, order placement, scraping loops, or bypassing logins."
            )
        )
        hum_msg = HumanMessage(content=f"Audit snapshot:\n{json.dumps(audit_bundle, ensure_ascii=False)}")
        return chain.invoke([sys_msg, hum_msg])
    except Exception:
        return None


def _load_cached_superstars_checked(cache_db: Path | None = None) -> tuple[list[dict[str, str]], list[str]]:
    """Read cached Trendlyne Superstar moves (0 browser loads, 0 tokens)."""
    fp = cache_db or DEFAULT_CACHE_DB
    if not fp.is_file():
        return [], []
    try:
        with open_db(fp, row_factory=False) as conn:
            row = conn.execute("SELECT payload_json FROM cache_entries WHERE key = 'superstars:latest'").fetchone()
    except Exception as exc:
        return [], [f"cache.db superstars read failed ({type(exc).__name__})"]
    if not row:
        return [], []
    try:
        data = json.loads(row[0])
    except Exception as exc:
        return [], [f"cache.db superstars payload invalid JSON ({type(exc).__name__})"]
    moves = data.get("moves") if isinstance(data, dict) else []
    if not isinstance(moves, list):
        return [], ["cache.db superstars payload 'moves' must be a list"]
    return [m for m in moves if isinstance(m, dict) and m.get("recently_bought")][:6], []


def _load_cached_superstars(cache_db: Path | None = None) -> list[dict[str, str]]:
    return _load_cached_superstars_checked(cache_db)[0]


def run_scout(
    *,
    offline: bool = False,
    stage_top: int = 0,
    dynamic: bool = False,
    max_tier: str = "Basic Plan",
    exports_dir: Path | None = None,
    memos_dir: Path | None = None,
    journal_db: Path | None = None,
    cache_db: Path | None = None,
    specs_dir: Path | None = None,
    staging_dir: Path | None = None,
    approved_dir: Path | None = None,
    backlog_path: Path | None = None,
    research_library_path: Path | None = None,
    reviews_path: Path | None = None,
    save_memo: bool = True,
) -> dict[str, Any]:
    """Run the offline curiosity & efficiency scout and optionally stage draft screeners."""
    audit_errors: list[str] = []
    journal = audit_journal(journal_db)
    audit_errors.extend(journal.get("errors") or [])
    reports = audit_reports(exports_dir)
    audit_errors.extend(reports.get("errors") or [])
    cache = audit_cache(cache_db)
    audit_errors.extend(cache.get("errors") or [])
    coverage = audit_unused_factor_categories(specs_dir=specs_dir, max_tier=max_tier)
    audit_errors.extend(coverage.get("errors") or [])
    full_path = _active_catalog_path(full=True)
    full_catalog_size = len(load_param_catalog(max_tier=max_tier, catalog_path=full_path))
    playbook_notes, playbook_errors = _check_playbook_hygiene_checked()
    audit_errors.extend(playbook_errors)
    det_gaps = build_deterministic_tool_gaps(journal, reports, coverage)
    latest_regime = _detect_latest_regime(exports_dir)

    backlog, backlog_errors = _load_backlog_checked(backlog_path)
    audit_errors.extend(backlog_errors)
    frameworks, library_errors = load_research_library_checked(research_library_path)
    audit_errors.extend(library_errors)
    superstar_buys, superstar_errors = _load_cached_superstars_checked(cache_db)
    audit_errors.extend(superstar_errors)
    audit_errors = list(dict.fromkeys(audit_errors))
    ranked_frameworks = rank_research_frameworks(
        frameworks,
        regime=latest_regime,
        journal=journal,
        backlog=backlog,
        reviews_path=reviews_path,
    )

    fresh = select_fresh_hypotheses(
        limit=max(3, stage_top),
        specs_dir=specs_dir,
        staging_dir=staging_dir,
        approved_dir=approved_dir,
        backlog_path=backlog_path,
        max_tier=max_tier,
    )

    # Pre-compute ALL exact percentages in pure Python so LLM never guesses math
    rep_cnt = int(reports.get("count", 0))
    j_total = int(journal.get("total", 0))
    trunc_hits = sum(cnt for k, cnt in (reports.get("data_gaps") or {}).items() if "10 rows" in k)
    fk_cnt = int((journal.get("timings") or {}).get("FALLING_KNIFE", 0))
    pend_cnt = sum(cnt for k, cnt in (journal.get("decisions") or {}).items() if "pending" in k)
    metrics_pct = {
        "catalog_coverage_pct": _pct(coverage.get("used_param_count", 0), coverage.get("catalog_size", 0)),
        "full_catalog_coverage_pct": _pct(coverage.get("used_param_count", 0), full_catalog_size),
        "truncated_report_pct": _pct(min(trunc_hits, rep_cnt), rep_cnt),
        "stale_new_zero_pct": _pct(reports.get("stale_new_zero", 0), rep_cnt),
        "falling_knife_pct": _pct(fk_cnt, j_total),
        "pending_decisions_pct": _pct(pend_cnt, j_total),
    }

    # Dynamic research-backed hypothesis generation (when --dynamic OR built-in bank is exhausted)
    dynamic_specs: list[tuple[SmartScreenerSpec, dict[str, Any]]] = []
    if not offline and ranked_frameworks and (dynamic or len(fresh) == 0):
        taken: set[str] = set(backlog.keys())
        for d in (staging_dir or STAGING_DIR, approved_dir or APPROVED_DIR, RETIRED_DIR):
            if d.is_dir():
                taken.update(p.name for p in d.iterdir() if p.is_dir() and not p.name.startswith("__"))
        s_dir = specs_dir or SPECS_DIR
        if s_dir.is_dir():
            taken.update(p.stem for p in s_dir.glob("*.json"))
        taken.update(s.name for s in fresh)

        top_fw = ranked_frameworks[0]
        dyn = _propose_dynamic_spec_with_llm(top_fw, regime=latest_regime, taken_names=taken, max_tier=max_tier)
        if dyn is not None:
            dynamic_specs.append((dyn, top_fw))
            fresh.insert(0, dyn)

    from tl_tools.core.cache import TTLCache
    from tl_tools.core.tool_lifecycle import evaluate_tool_lifecycle

    c_fp = Path(cache_db) if cache_db is not None else DEFAULT_CACHE_DB
    lc_cache: TTLCache | None = None
    if c_fp.is_file():
        try:
            lc_cache = TTLCache(db_path=c_fp)
        except Exception as exc:
            audit_errors.append(f"tool_lifecycle cache unavailable: {type(exc).__name__}: {exc}")
            audit_errors = list(dict.fromkeys(audit_errors))
    lifecycle_audit = evaluate_tool_lifecycle(
        approved_dir=approved_dir or APPROVED_DIR,
        staging_dir=staging_dir or STAGING_DIR,
        backlog_path=backlog_path or BACKLOG_PATH,
        cache=lc_cache,
        journal_db=journal_db or DEFAULT_JOURNAL_DB,
    )

    audit_bundle = {
        "errors": audit_errors,
        "latest_regime": latest_regime,
        "journal": journal,
        "reports": reports,
        "cache": cache,
        "coverage": {**coverage, "full_catalog_size": full_catalog_size},
        "metrics_pct": metrics_pct,
        "superstar_buys": superstar_buys,
        "top_research_frameworks": [
            {"id": fw["id"], "name": fw["name"], "track": fw["track"], "source_basis": fw["source_basis"]}
            for fw in ranked_frameworks[:3]
        ],
        "fresh_hypotheses": [{"name": s.name, "track": s.track, "description": s.description} for s in fresh],
        "deterministic_tool_gaps": det_gaps,
        "playbook_notes": playbook_notes,
        "tool_lifecycle": lifecycle_audit,
    }

    synthesis: ScoutSynthesis | None = None if offline else _synthesize_with_llm(audit_bundle)

    # Optionally stage up to `stage_top` validated draft screeners (NEVER auto-promotes)
    staged_results: list[dict[str, Any]] = []
    today_iso = datetime.now().isoformat(timespec="seconds")
    fw_by_spec = {s.name: fw["id"] for s, fw in dynamic_specs}

    for spec in fresh:
        if spec.name not in backlog:
            backlog[spec.name] = {
                "status": "proposed",
                "track": spec.track,
                "description": spec.description,
                "framework_id": fw_by_spec.get(spec.name, "curated_bank"),
                "first_seen": today_iso,
            }

    if stage_top > 0:
        for spec in fresh[:stage_top]:
            bundle = build_staged_screener_bundle(spec, staging_dir=staging_dir, specs_dir=specs_dir)
            check = validate_staged_tool(bundle["name"], staging_dir=staging_dir)
            staged_results.append({
                "name": bundle["name"],
                "passed": check["passed"],
                "errors": check["errors"],
                "staging_dir": bundle["staging_dir"],
                "dynamic": bundle["name"] in fw_by_spec,
            })
            backlog[spec.name]["status"] = "staged" if check["passed"] else "stage_failed"
            backlog[spec.name]["updated_at"] = today_iso

    memo_path: str | None = None
    json_path: str | None = None
    if save_memo:
        _save_backlog(backlog, backlog_path)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        e_dir = exports_dir or config.EXPORTS_DIR
        m_dir = memos_dir or SCOUT_MEMOS_DIR
        e_dir.mkdir(parents=True, exist_ok=True)
        m_dir.mkdir(parents=True, exist_ok=True)

        md = _render_memo_markdown(audit_bundle, synthesis, staged_results, ts)
        mp = e_dir / f"scout_memo_{ts}.md"
        mp.write_text(md, encoding="utf-8")
        memo_path = str(mp)

        jp = m_dir / f"scout_memo_{ts}.json"
        jp.write_text(
            json.dumps(
                {
                    "timestamp": ts,
                    "offline": offline,
                    "llm_used": synthesis is not None,
                    "audit": audit_bundle,
                    "synthesis": synthesis.model_dump() if synthesis else None,
                    "staged": staged_results,
                },
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        json_path = str(jp)

    prop_summary: dict[str, Any] = {"written": 0, "updated": 0, "preserved": 0, "total": 0, "errors": []}
    try:
        from tl_tools.core import pool_calibration as _pc
        from tl_tools.core import thesis_calibration as _tc

        pool_card = _pc.compute_pool_calibration_scorecard(
            db_path=journal_db or DEFAULT_JOURNAL_DB, ensure_schema=False
        )
        calibration = _tc.load_calibration()
        props = build_calibration_proposals_from_state(pool_card=pool_card, calibration=calibration)
        prop_summary = write_calibration_proposals(props)
    except Exception as exc:
        prop_summary = {"written": 0, "updated": 0, "preserved": 0, "total": 0, "errors": [f"calibration_proposals: {type(exc).__name__}"]}

    return {
        "audit": audit_bundle,
        "errors": audit_errors,
        "llm_used": synthesis is not None,
        "dynamic_generated": [s.name for s, _ in dynamic_specs],
        "fresh_hypotheses": [s.name for s in fresh],
        "staged": staged_results,
        "memo_path": memo_path,
        "json_path": json_path,
        "calibration_proposals": prop_summary,
    }


def _bounded_proposal_dict(raw: Any, limit: int = 4000) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    try:
        encoded = json.dumps(raw, ensure_ascii=False, default=str)
    except Exception:
        return {}
    if len(encoded) <= limit:
        return dict(raw)
    return {"truncated": True, "preview": encoded[: max(0, limit - 40)]}


def load_calibration_proposals(path: Path | str | None = None) -> tuple[list[dict[str, Any]], list[str]]:
    fp = Path(path) if path is not None else PROPOSALS_PATH
    if not fp.is_file():
        return [], []
    try:
        if fp.stat().st_size > 1_000_000:
            return [], ["calibration_proposals.json: file too large (>1MB)"]
        raw = json.loads(fp.read_text(encoding="utf-8"))
    except Exception as exc:
        return [], [f"calibration_proposals.json: invalid JSON ({type(exc).__name__})"]
    items = raw.get("proposals") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        return [], ["calibration_proposals.json: proposals must be a list"]
    out: list[dict[str, Any]] = []
    for x in items[:200]:
        if not isinstance(x, dict):
            continue
        d = dict(x)
        for key, cap in (("proposal_id", 80), ("kind", 80), ("scope_key", 120), ("status", 40), ("rationale", 400), ("human_note", 400)):
            if key in d and d[key] is not None:
                d[key] = str(d[key])[:cap]
        if "metrics" in d:
            d["metrics"] = _bounded_proposal_dict(d.get("metrics"))
        if "change" in d:
            d["change"] = _bounded_proposal_dict(d.get("change"))
        out.append(d)
    return out, []


def write_calibration_proposals(
    new_proposals: list[dict[str, Any]],
    *,
    path: Path | str | None = None,
    now: str | None = None,
) -> dict[str, Any]:
    """Merge review-only calibration proposals; never overwrites human decisions/corrupt file."""
    fp = Path(path) if path is not None else PROPOSALS_PATH
    existed = fp.exists()
    existing, errs = load_calibration_proposals(fp)
    if errs:
        return {"written": 0, "updated": 0, "preserved": 0, "total": 0, "errors": errs}
    ts = str(now or datetime.now().isoformat(timespec="seconds"))
    by_id: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    key_to_pid: dict[tuple[str, str], str] = {}
    for p in existing:
        kind0 = str(p.get("kind") or "").strip()[:80]
        scope0 = str(p.get("scope_key") or "").strip()[:120]
        pid = str(p.get("proposal_id") or "")[:80]
        if not pid:
            pid = hashlib.sha1(f"{kind0}|{scope0}".encode()).hexdigest()[:12]
            p["proposal_id"] = pid
        p["kind"] = kind0
        p["scope_key"] = scope0
        by_id[pid] = p
        order.append(pid)
        key_to_pid[(kind0, scope0)] = pid
    written = updated = preserved = 0
    errors: list[str] = []
    for raw in new_proposals or []:
        if not isinstance(raw, dict):
            continue
        kind = str(raw.get("kind") or "").strip()[:80]
        scope = str(raw.get("scope_key") or "").strip()[:120]
        if not kind and not scope:
            continue
        # Derive IDs from kind|scope for new records and reuse existing IDs for the same
        # key so callers cannot collide with or duplicate audit history.
        derived_pid = hashlib.sha1(f"{kind}|{scope}".encode()).hexdigest()[:12]
        pid = key_to_pid.get((kind, scope), derived_pid)
        cur = by_id.get(pid)
        if cur is not None:
            cur_status = str(cur.get("status") or "proposed").strip().lower()
            if cur_status != "proposed":
                # Any non-proposed status (accepted/rejected/deferred/dismissed/unknown) is human-owned.
                preserved += 1
                continue
            cur["rationale"] = str(raw.get("rationale") or cur.get("rationale") or "")[:400]
            if isinstance(raw.get("metrics"), dict):
                cur["metrics"] = _bounded_proposal_dict(raw["metrics"])
            if isinstance(raw.get("change"), dict):
                cur["change"] = _bounded_proposal_dict(raw["change"])
            cur["requires_human"] = True
            cur["applied"] = False
            cur["updated_at"] = ts
            updated += 1
            continue
        if len(by_id) >= 200:
            errors.append("proposal_limit_reached:200")
            break
        rec = {
            "proposal_id": pid,
            "kind": kind,
            "scope_key": scope,
            "status": "proposed",
            "rationale": str(raw.get("rationale") or "")[:400],
            "metrics": _bounded_proposal_dict(raw.get("metrics") if isinstance(raw.get("metrics"), dict) else {}),
            "change": _bounded_proposal_dict(raw.get("change") if isinstance(raw.get("change"), dict) else {}),
            "requires_human": True,
            "applied": False,
            "applied_at": None,
            "created_at": ts,
            "updated_at": ts,
        }
        by_id[pid] = rec
        order.append(pid)
        key_to_pid[(kind, scope)] = pid
        written += 1
    proposals = [by_id[pid] for pid in list(dict.fromkeys(order)) if pid in by_id]
    if not proposals and not existed:
        return {"written": 0, "updated": 0, "preserved": 0, "total": 0, "errors": errors}
    if written == 0 and updated == 0 and existed:
        return {"written": 0, "updated": 0, "preserved": preserved, "total": len(proposals), "errors": errors}
    fp.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = ""
    try:
        fd, tmp_name = tempfile.mkstemp(prefix=f"{fp.name}.", suffix=".tmp", dir=str(fp.parent))
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"schema_version": 1, "proposals": proposals}, indent=2, ensure_ascii=False))
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp_name, fp)
        tmp_name = ""
    except Exception as exc:
        if tmp_name and os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        return {"written": 0, "updated": 0, "preserved": preserved, "total": len(proposals), "errors": [f"proposal_write: {type(exc).__name__}"]}
    return {"written": written, "updated": updated, "preserved": preserved, "total": len(proposals), "errors": errors}


def build_calibration_proposals_from_state(
    *,
    pool_card: dict[str, Any] | None = None,
    calibration: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    pool = pool_card if isinstance(pool_card, dict) else {}
    if str(pool.get("status") or "") == "OK":
        for axis in (pool.get("by_axis") or [])[:4]:
            if isinstance(axis, dict) and axis.get("spearman_ic") is not None and abs(float(axis.get("spearman_ic") or 0)) < 0.05:
                out.append({
                    "kind": "axis_ic_note", "scope_key": str(axis.get("axis")),
                    "rationale": f"Pooled axis IC near zero ({axis.get('spearman_ic')}); monitor before relying on this axis.",
                    "metrics": {"ic": axis.get("spearman_ic"), "n": axis.get("n")},
                })
        for lens in (pool.get("by_lens") or [])[:4]:
            if isinstance(lens, dict) and lens.get("status") == "OK" and lens.get("excess_lift_pp") is not None and float(lens.get("excess_lift_pp") or 0) < 0:
                out.append({
                    "kind": "lens_retire_candidate", "scope_key": str(lens.get("lens")),
                    "rationale": f"Negative pool excess lift ({lens.get('excess_lift_pp')} pp); human review only.",
                    "metrics": {"n": lens.get("n"), "excess_lift_pp": lens.get("excess_lift_pp")},
                })
    cal = calibration if isinstance(calibration, dict) else {}
    gate = cal.get("paper_gate") if isinstance(cal.get("paper_gate"), dict) else {}
    if gate.get("status"):
        out.append({
            "kind": "gate_status", "scope_key": "thesis_paper_gate",
            "rationale": f"Observed gate status={gate.get('status')}; flags remain human-controlled.",
            "metrics": {"status": gate.get("status"), "blocking_reasons": gate.get("blocking_reasons") or []},
        })
    return out[:10]


def _render_memo_markdown(
    audit: dict[str, Any],
    synthesis: ScoutSynthesis | None,
    staged: list[dict[str, Any]],
    ts: str,
) -> str:
    j = audit["journal"]
    r = audit["reports"]
    c = audit["cache"]
    cov = audit["coverage"]
    mpct = audit.get("metrics_pct") or {}

    lines = [
        f"# Platform Scout Memo ({ts})",
        "",
        f"Mode: {'LLM-assisted (bounded calls)' if synthesis else 'Deterministic (0 tokens)'} | Latest Regime: `{audit.get('latest_regime', 'NEUTRAL')}`",
        "",
        "## 1. System Health & Cost Audit (Pre-Computed Python Math)",
        f"- **Journal Entries**: {j.get('total', 0)} | Tracks: `{j.get('tracks', {})}` | Open Radar: {j.get('open_radar_count', 0)}",
        f"- **Decisions**: `{j.get('decisions', {})}` (`{mpct.get('pending_decisions_pct', 0)}%` pending) | Falling Knives: `{mpct.get('falling_knife_pct', 0)}%` | Grades: `{j.get('grades', {})}`",
        f"- **Reports Audited**: {r.get('count', 0)} | Truncated (10-row): `{mpct.get('truncated_report_pct', 0)}%` | Stale `NEW=0`: {r.get('stale_new_zero', 0)} (`{mpct.get('stale_new_zero_pct', 0)}%`) | Verifier Flags: {r.get('verifier_flags', 0)}",
        f"- **Cache DB**: {c.get('total_keys', 0)} keys (`{c.get('size_kb', 0.0)} KB`) | Prefixes: `{c.get('prefixes', {})}`",
        f"- **Catalog Coverage**: {cov.get('used_param_count', 0)}/{cov.get('catalog_size', 0)} curated (`{mpct.get('catalog_coverage_pct', 0)}%`) | Full Eligible (`No`+`Basic Plan`): {cov.get('full_catalog_size', 0)} (`{mpct.get('full_catalog_coverage_pct', 0)}%`)",
        "",
    ]
    if audit.get("errors"):
        lines.append("### Audit Errors / Warnings (Visibility)")
        for err in audit["errors"]:
            lines.append(f"- {err}")
        lines.append("")
    if audit.get("top_research_frameworks"):
        lines.append("### Top Evidence-Backed Frameworks for Current Regime")
        for fw in audit["top_research_frameworks"]:
            lines.append(f"- **`{fw['id']}`** (`{fw['track']}`): {fw['name']} — *{fw['source_basis']}*")
        lines.append("")
    if audit.get("superstar_buys"):
        lines.append("### Cached Superstar Investor Recent Buys")
        for m in audit["superstar_buys"]:
            lines.append(f"- **{m.get('superstar', '?')}**: {m.get('recently_bought', '')}")
        lines.append("")
    if r.get("data_gaps"):
        lines.append("### Recurring Data Gaps")
        for g, cnt in r["data_gaps"].items():
            lines.append(f"- ({cnt}x) {g}")
        lines.append("")

    if cov.get("unexplored_categories"):
        lines.append(f"**Unexplored Trendlyne Categories**: {', '.join(cov['unexplored_categories'])}")
        lines.append("")

    if synthesis and synthesis.top_observations:
        lines.append("## 2. Scout Observations (LLM)")
        for obs in synthesis.top_observations:
            lines.append(f"- {obs}")
        if synthesis.next_hypothesis_note:
            lines.append(f"- *Focus note*: {synthesis.next_hypothesis_note}")
        lines.append("")

    lines.append("## 3. Fresh Untested Screener Hypotheses")
    if audit["fresh_hypotheses"]:
        for h in audit["fresh_hypotheses"]:
            lines.append(f"- **`{h['name']}`** (`{h['track']}`): {h['description']}")
    else:
        lines.append("- All built-in hypotheses have already been staged or tested.")
    lines.append("")

    lines.append("## 4. High-ROI Tool & Efficiency Gaps")
    for g in audit["deterministic_tool_gaps"]:
        lines.append(f"- **`{g['name']}`**: {g['problem']} — *Savings*: {g['savings']} ({g['source']})")
    if synthesis and synthesis.tool_gaps:
        for tg in synthesis.tool_gaps:
            lines.append(f"- **`{tg.name}`** *(LLM)*: {tg.problem} — *Savings*: {tg.savings} ({tg.source})")
    lines.append("")

    if audit["playbook_notes"] or (synthesis and synthesis.playbook_candidates):
        lines.append("## 5. Playbook Review Candidates (Human-Approved Only)")
        for n in audit["playbook_notes"]:
            lines.append(f"- {n}")
        if synthesis:
            for cand in synthesis.playbook_candidates:
                lines.append(f"- *(LLM)* {cand}")
        lines.append("")

    if staged:
        lines.append("## 6. Auto-Staged Draft Bundles (`tl_tools/staging/`)")
        for st in staged:
            status = "PASSED" if st["passed"] else "FAILED"
            lines.append(f"- **`{st['name']}`** — Validation: **{status}**")
            if st["passed"]:
                lines.append(f"  - Review & promote: `python tool_promoter.py --promote {st['name']}`")
            else:
                for err in st["errors"]:
                    lines.append(f"  - Error: {err}")
        lines.append("")

    if audit.get("tool_lifecycle"):
        from tl_tools.core.tool_lifecycle import render_lifecycle_markdown

        lines.append(render_lifecycle_markdown(audit["tool_lifecycle"]))
        lines.append("")

    return "\n".join(lines).strip() + "\n"


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    parser = argparse.ArgumentParser(description="Offline Platform Scout (curiosity, gaps & tool ideas)")
    parser.add_argument("--offline", action="store_true", help="Deterministic 0-token audit only (skip LLM)")
    parser.add_argument("--stage-top", type=int, default=0, help="Stage up to N fresh validated screener drafts")
    parser.add_argument("--dynamic", action="store_true", help="Synthesize 1 novel research-backed screener via LLM")
    parser.add_argument("--refresh-superstars", action="store_true", help="Refresh 7d cached Superstar feed via Chrome CDP")
    parser.add_argument("--max-tier", default="Basic Plan", help="Max Trendlyne tier for param validation")
    args = parser.parse_args()

    if args.refresh_superstars:
        from tl_tools.approved.superstars_feed import get_superstars_feed
        from tl_tools.core.cache import TTLCache
        sup = get_superstars_feed(cache=TTLCache())
        print(f"[platform_scout] Superstars feed: status={sup.get('status')} active={sup.get('active_count', 0)} cache_hit={sup.get('cache_hit')}")

    res = run_scout(
        offline=args.offline,
        stage_top=max(0, args.stage_top),
        dynamic=args.dynamic,
        max_tier=args.max_tier,
    )
    print(f"[platform_scout] Memo saved: {res['memo_path']}")
    print(f"[platform_scout] LLM used:   {res['llm_used']}")
    if res.get("dynamic_generated"):
        print(f"[platform_scout] Dynamic research-backed: {res['dynamic_generated']}")
    print(f"[platform_scout] Fresh hypotheses: {res['fresh_hypotheses']}")
    for st in res["staged"]:
        print(f"[platform_scout] Staged '{st['name']}': {'PASSED' if st['passed'] else 'FAILED'}")
        if st["passed"]:
            print(f"  Promote after review: python tool_promoter.py --promote {st['name']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
