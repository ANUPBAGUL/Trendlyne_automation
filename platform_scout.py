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
import json
import os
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
    SPECS_DIR,
    SmartScreenerSpec,
    build_staged_screener_bundle,
    load_param_catalog,
    validate_spec_params,
)
from tool_promoter import APPROVED_DIR, STAGING_DIR, validate_staged_tool

SCOUT_MEMOS_DIR = config.DATA_DIR / "scout_memos"
BACKLOG_PATH = config.DATA_DIR / "curiosity_backlog.json"
DEFAULT_CACHE_DB = config.DATA_DIR / "cache.db"
DEFAULT_JOURNAL_DB = config.DATA_DIR / "journal.db"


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


def _load_backlog(path: Path | None = None) -> dict[str, dict[str, Any]]:
    fp = path or BACKLOG_PATH
    if not fp.is_file():
        return {}
    try:
        raw = json.loads(fp.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _save_backlog(backlog: dict[str, dict[str, Any]], path: Path | None = None) -> None:
    fp = path or BACKLOG_PATH
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_text(json.dumps(backlog, indent=2, ensure_ascii=False), encoding="utf-8")


def audit_journal(db_path: Path | None = None) -> dict[str, Any]:
    fp = db_path or DEFAULT_JOURNAL_DB
    if not fp.is_file():
        return {"present": False, "total": 0}
    try:
        with sqlite3.connect(str(fp)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT track, action, quality_grade, entry_timing, user_decision, is_bfsi, biggest_risk, revisit_trigger "
                "FROM journal_entries"
            ).fetchall()
    except Exception as exc:
        return {"present": True, "error": type(exc).__name__, "total": 0}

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
    }


def audit_reports(exports_dir: Path | None = None, limit: int = 10) -> dict[str, Any]:
    d = exports_dir or config.EXPORTS_DIR
    if not d.is_dir():
        return {"count": 0, "data_gaps": {}, "verifier_flags": 0, "stale_new_zero": 0, "avg_pages_used": None}

    files = sorted(d.glob("report_*.md"), reverse=True)[:limit]
    gap_counter: Counter[str] = Counter()
    verifier_flags = 0
    stale_new_zero = 0
    page_usages: list[int] = []

    for fp in files:
        txt = fp.read_text(encoding="utf-8", errors="ignore")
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
    }


def audit_cache(db_path: Path | None = None) -> dict[str, Any]:
    fp = db_path or DEFAULT_CACHE_DB
    if not fp.is_file():
        return {"present": False, "total_keys": 0, "prefixes": {}, "size_kb": 0.0}
    try:
        with sqlite3.connect(str(fp)) as conn:
            rows = conn.execute("SELECT key FROM cache_entries").fetchall()
    except Exception:
        return {"present": True, "total_keys": 0, "prefixes": {}, "size_kb": round(fp.stat().st_size / 1024, 1)}

    prefixes = Counter(str(r[0]).split(":", 1)[0] for r in rows)
    return {
        "present": True,
        "total_keys": len(rows),
        "prefixes": dict(prefixes),
        "size_kb": round(fp.stat().st_size / 1024, 1),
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
    if s_dir.is_dir():
        for fp in s_dir.glob("*.json"):
            existing_specs.append(fp.stem)
            try:
                data = json.loads(fp.read_text(encoding="utf-8"))
                used_params.update(data.get("required_columns") or [])
                q = str(data.get("trendlyne_query") or "")
                for p_name in catalog:
                    if p_name in q:
                        used_params.add(p_name)
            except Exception:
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
    for d in (st_dir, ap_dir):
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


def _check_playbook_hygiene(playbook_path: Path | None = None) -> list[str]:
    fp = playbook_path or (config.DATA_DIR / "playbook.json")
    if not fp.is_file():
        return []
    notes: list[str] = []
    try:
        items = json.loads(fp.read_text(encoding="utf-8"))
        for entry in items if isinstance(items, list) else []:
            rule = str(entry.get("rule", ""))
            if re.search(r"\bQoQ\b", rule, re.I) and "YoY" not in rule:
                notes.append(f"Review playbook rule using QoQ without YoY seasonality guard: \"{rule}\"")
    except Exception:
        pass
    return notes


def _synthesize_with_llm(audit_bundle: dict[str, Any]) -> ScoutSynthesis | None:
    api_key = os.getenv("GOOGLE_API_KEY", "").strip()
    if not api_key:
        return None
    try:
        from langchain_core.messages import HumanMessage, SystemMessage
        from langchain_google_genai import ChatGoogleGenerativeAI

        llm = ChatGoogleGenerativeAI(model=config.MODELS["commander"], google_api_key=api_key)
        chain = llm.with_structured_output(ScoutSynthesis)
        sys_msg = SystemMessage(
            content=(
                "You are an offline Platform Scout for an Indian equity research bot (long-term & swing). "
                "Be brutally honest, concise, and cost-focused. Based strictly on the audit JSON, suggest "
                "observations, high-ROI read-only tool gaps that cut tokens/pages, and 1-line playbook candidates. "
                "Never suggest autonomous trading, order placement, scraping loops, or bypassing logins."
            )
        )
        hum_msg = HumanMessage(content=f"Audit snapshot:\n{json.dumps(audit_bundle, ensure_ascii=False)}")
        return chain.invoke([sys_msg, hum_msg])
    except Exception:
        return None


def run_scout(
    *,
    offline: bool = False,
    stage_top: int = 0,
    max_tier: str = "Basic Plan",
    exports_dir: Path | None = None,
    memos_dir: Path | None = None,
    journal_db: Path | None = None,
    cache_db: Path | None = None,
    specs_dir: Path | None = None,
    staging_dir: Path | None = None,
    approved_dir: Path | None = None,
    backlog_path: Path | None = None,
    save_memo: bool = True,
) -> dict[str, Any]:
    """Run the offline curiosity & efficiency scout and optionally stage draft screeners."""
    journal = audit_journal(journal_db)
    reports = audit_reports(exports_dir)
    cache = audit_cache(cache_db)
    coverage = audit_unused_factor_categories(specs_dir=specs_dir, max_tier=max_tier)
    playbook_notes = _check_playbook_hygiene()
    det_gaps = build_deterministic_tool_gaps(journal, reports, coverage)
    fresh = select_fresh_hypotheses(
        limit=max(3, stage_top),
        specs_dir=specs_dir,
        staging_dir=staging_dir,
        approved_dir=approved_dir,
        backlog_path=backlog_path,
        max_tier=max_tier,
    )

    audit_bundle = {
        "journal": journal,
        "reports": reports,
        "cache": cache,
        "coverage": coverage,
        "fresh_hypotheses": [{"name": s.name, "track": s.track, "description": s.description} for s in fresh],
        "deterministic_tool_gaps": det_gaps,
        "playbook_notes": playbook_notes,
    }

    synthesis: ScoutSynthesis | None = None if offline else _synthesize_with_llm(audit_bundle)

    # Optionally stage up to `stage_top` validated draft screeners (NEVER auto-promotes)
    staged_results: list[dict[str, Any]] = []
    backlog = _load_backlog(backlog_path)
    today_iso = datetime.now().isoformat(timespec="seconds")

    for spec in fresh:
        if spec.name not in backlog:
            backlog[spec.name] = {
                "status": "proposed",
                "track": spec.track,
                "description": spec.description,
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

    return {
        "audit": audit_bundle,
        "llm_used": synthesis is not None,
        "fresh_hypotheses": [s.name for s in fresh],
        "staged": staged_results,
        "memo_path": memo_path,
        "json_path": json_path,
    }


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

    lines = [
        f"# Platform Scout Memo ({ts})",
        "",
        f"Mode: {'LLM-assisted (1 bounded call)' if synthesis else 'Deterministic (0 tokens)'}",
        "",
        "## 1. System Health & Cost Audit",
        f"- **Journal Entries**: {j.get('total', 0)} | Tracks: `{j.get('tracks', {})}` | Open Radar: {j.get('open_radar_count', 0)}",
        f"- **Decisions**: `{j.get('decisions', {})}` | Grades: `{j.get('grades', {})}` | Timings: `{j.get('timings', {})}`",
        f"- **Reports Audited**: {r.get('count', 0)} | Avg Pages: `{r.get('avg_pages_used')}` | Stale `NEW=0` Runs: {r.get('stale_new_zero', 0)} | Verifier Flags: {r.get('verifier_flags', 0)}",
        f"- **Cache DB**: {c.get('total_keys', 0)} keys (`{c.get('size_kb', 0.0)} KB`) | Prefixes: `{c.get('prefixes', {})}`",
        f"- **Catalog Coverage**: {cov.get('used_param_count', 0)}/{cov.get('catalog_size', 0)} Basic/Free Trendlyne params used across {len(cov.get('existing_specs', []))} specs",
        "",
    ]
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

    return "\n".join(lines).strip() + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Offline Platform Scout (curiosity, gaps & tool ideas)")
    parser.add_argument("--offline", action="store_true", help="Deterministic 0-token audit only (skip LLM)")
    parser.add_argument("--stage-top", type=int, default=0, help="Stage up to N fresh validated screener drafts")
    parser.add_argument("--max-tier", default="Basic Plan", help="Max Trendlyne tier for param validation")
    args = parser.parse_args()

    res = run_scout(offline=args.offline, stage_top=max(0, args.stage_top), max_tier=args.max_tier)
    print(f"[platform_scout] Memo saved: {res['memo_path']}")
    print(f"[platform_scout] LLM used:   {res['llm_used']}")
    print(f"[platform_scout] Fresh hypotheses: {res['fresh_hypotheses']}")
    for st in res["staged"]:
        print(f"[platform_scout] Staged '{st['name']}': {'PASSED' if st['passed'] else 'FAILED'}")
        if st["passed"]:
            print(f"  Promote after review: python tool_promoter.py --promote {st['name']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
