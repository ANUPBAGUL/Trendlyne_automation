"""On-demand Single-Stock Deep Research engine (manual trigger only).

Reuses the exact same deterministic tools, red-flag guards, Analyst/Critic LLM
chains, and zero-token verifier as graph.py — scoped strictly to one ticker.
Never mutates Trendlyne watchlists, never bypasses auth/CAPTCHA.

Usage:
    python single_stock_research.py HINDZINC
    python single_stock_research.py PETRONET --horizon long_term --no-llm
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable

from langchain_core.messages import HumanMessage, SystemMessage

import audit_report
import bench_tracker
import config
import graph
import tools
from tl_tools.approved import asm_gsm_guard, nse_announcements, nse_corporate_actions, stock_section, upcoming_events, upstox_data
from tl_tools.core.cache import TTLCache
from tl_tools.core.journal import ResearchJournal
from tl_tools.core.net import prefer_ipv4_if_enabled
from tl_tools.core.rules import (
    check_red_flags,
    classify_quality_and_timing,
    compute_deterministic_position_plan,
    compute_market_regime,
    compute_news_reaction_flag,
)
from tl_tools.core.scoring import apply_quant_layer, compute_quant_score
from tl_tools.core.setup_indicators import build_tradingview_url, evaluate_setup_indicator
from tl_tools.core.verifier import verify_batch
from tl_tools.core import valuation as valuation_mod


def _format_single_report_md(result: dict[str, Any]) -> str:
    ev = result.get("evaluation") or {}
    cls = result.get("classification") or {}
    ut = result.get("upstox_tech") or {}
    fin = result.get("financials") or {}
    sh = result.get("shareholding") or {}
    flags = result.get("red_flags") or []
    ver = result.get("verification") or {}

    lines = [
        f"# Single-Stock Deep Research: {result['ticker']}",
        "",
        f"Generated: {result.get('generated_at', '')}",
        f"**Horizon**: `{result.get('horizon', 'long_term')}` | **Mode**: `{result.get('mode', 'llm')}`",
        f"**Qual / Timing / Track**: `{cls.get('quality_grade', '?')} / {cls.get('entry_timing', '?')} / {cls.get('track', '?')}`",
    ]
    if result.get("snapshot_url"):
        lines.append(f"**Trendlyne URL**: {result['snapshot_url']}")
    llm_usage_md = graph._format_llm_usage_markdown(result.get("llm_usage"))
    if llm_usage_md:
        lines.append(llm_usage_md)
    lines.append("")

    if ev:
        lines.extend([
            "## Verdict",
            f"- **Score**: `{ev.get('conviction_score', '?')}/10` | **Action**: `{ev.get('recommended_action', 'NO_ACTION')}`",
            f"- **One-Line Verdict**: {ev.get('one_line_verdict', '')}",
        ])
        if ev.get("bull_points"):
            lines.append(f"- **Bull Points**: {'; '.join(str(x) for x in ev['bull_points'])}")
        if ev.get("bear_risks"):
            lines.append(f"- **Bear Risks**: {'; '.join(str(x) for x in ev['bear_risks'])}")
        if ev.get("biggest_risk"):
            lines.append(f"- **Red-Team Risk**: {ev['biggest_risk']}")
        if ev.get("revisit_trigger"):
            lines.append(f"- **Revisit Trigger**: {ev['revisit_trigger']}")
        if ev.get("critic_verdict"):
            lines.append(f"- **Critic Verdict**: `{ev['critic_verdict']}`")
        lines.append("")

    lines.append("## Key Evidence Snapshot")
    if ut:
        lines.append(
            f"- **Upstox EOD ({ut.get('as_of', '')})**: LTP `₹{ut.get('ltp')}` | "
            f"50D `{ut.get('pct_vs_dma50')}%` | 200D `{ut.get('pct_vs_dma200')}%` | "
            f"RSI `{ut.get('rsi_14')}` | MACD `{ut.get('macd')}` | Vol20d `{ut.get('vol_ratio_20d')}x` | "
            f"RS1M `{ut.get('rs_vs_nifty_1m')}%`"
        )
    fin_m = stock_section.financials_to_metrics(fin) if fin else {}
    sh_pct = (sh.get("latest_pct") or {}) if isinstance(sh.get("latest_pct"), dict) else sh
    if fin:
        r_yoy = fin_m.get("revenue_yoy_pct")
        p_yoy = fin_m.get("pat_yoy_pct")
        ar_yoy = fin_m.get("annual_revenue_yoy_pct")
        ap_yoy = fin_m.get("annual_pat_yoy_pct")
        bits = [
            f"Qtr Rev YoY `{r_yoy}%`" if r_yoy is not None else "Qtr Rev YoY `n/a`",
            f"Qtr PAT YoY `{p_yoy}%`" if p_yoy is not None else "Qtr PAT YoY `n/a`",
        ]
        if ar_yoy is not None or ap_yoy is not None:
            bits.append(f"Ann Rev `{ar_yoy}%` / Ann PAT `{ap_yoy}%`")
        lines.append(f"- **Financials**: {' | '.join(bits)}")
    if sh:
        prom = sh_pct.get("promoter") if sh_pct.get("promoter") is not None else sh.get("promoter_pct")
        fii = sh_pct.get("fii") if sh_pct.get("fii") is not None else sh.get("fii_pct")
        pub = sh_pct.get("public")
        sh_bits = []
        if prom is not None:
            sh_bits.append(f"Promoter `{prom}%`")
        if fii is not None:
            sh_bits.append(f"FII `{fii}%`")
        if pub is not None:
            sh_bits.append(f"Public `{pub}%`")
        if sh_bits:
            lines.append(f"- **Shareholding**: {' | '.join(sh_bits)}")
        for chg in (sh.get("changes") or [])[:2]:
            lines.append(f"  - {chg}")
    bsz = result.get("buy_sell_zone") or {}
    if bsz and bsz.get("current_pe") is not None:
        lines.append(
            f"- **Buy/Sell Zone**: PE `{bsz.get('current_pe')}` vs 5Y avg `{bsz.get('avg_5y_pe')}` "
            f"(fwd `{bsz.get('forward_pe')}`, `{bsz.get('pe_vs_5y_avg_pct')}%`) - {bsz.get('verdict', '')}"
        )
    if result.get("filings_summary"):
        src = result.get("filings_source") or "exchange"
        lines.append(f"- **Filings ({src})**: {str(result['filings_summary'])[:320]}")
    if result.get("top_pdf_excerpt"):
        lines.append(f"- **Filing Excerpt**: {str(result['top_pdf_excerpt'])[:360]}")
    if flags:
        lines.extend(["", "## Deterministic Red Flags & Guards"])
        for f in flags:
            lines.append(f"- **`{f.get('code')}`** (`{f.get('severity')}`): {f.get('detail')}")
    else:
        lines.extend(["", "## Deterministic Red Flags & Guards", "- None fired."])

    sizing = result.get("sizing") or {}
    if sizing:
        wt_pct = sizing.get("suggested_weight_pct")
        wt_txt = f" ~{wt_pct:.1f}%" if isinstance(wt_pct, (int, float)) and wt_pct > 0 else ""
        lines.append(
            f"- **Deterministic Sizing**: `{sizing.get('size_tier', 'NONE')}`{wt_txt} "
            f"[cap `{sizing.get('size_tier_cap', 'NONE')}`] — {sizing.get('sizing_basis', '')}"
        )

    if ver:
        lines.extend(["", "## Verification Guard"])
        lines.append(
            f"- Passed: `{ver.get('passed')}` | Downgraded: `{ver.get('action_downgraded')}` | "
            f"Reasons: `{', '.join(ver.get('gate_reasons') or []) or 'none'}`"
        )
    val = result.get("valuation") or {}
    forensic = result.get("forensics") or {}
    if val or forensic:
        lines.extend(["", "## Valuation & Forensics"])
    if val:
        peer = val.get("peer_relative") if isinstance(val.get("peer_relative"), dict) else {}
        up_txt = f"{val['expected_upside_pct']:+.2f}%" if isinstance(val.get("expected_upside_pct"), (int, float)) else "n/a"
        disc_txt = f"{peer['pe_discount_pct']:+.1f}%" if isinstance(peer.get("pe_discount_pct"), (int, float)) else "n/a"
        bits = [
            f"`{val.get('verdict', 'INSUFFICIENT')}`",
            f"method {val.get('method', 'n/a')}",
            f"upside {up_txt}",
            f"PE vs industry {disc_txt}",
            f"conf {val.get('confidence', 'LOW')}",
            f"cov {val.get('coverage_pct', 0)}%",
        ]
        if val.get("missing"):
            bits.append(f"missing: {', '.join(str(x) for x in val['missing'][:5])}")
        if val.get("warnings"):
            bits.append(f"caveat: {str(val['warnings'][0])[:140]}")
        lines.append("- **Valuation**: " + " | ".join(bits))
    if forensic:
        fl = ", ".join(
            f"{f.get('code')}({f.get('severity')})"
            for f in (forensic.get("flags") or [])
            if isinstance(f, dict)
        ) or "none"
        fbits = [
            f"status={forensic.get('status', '?')}",
            f"cov={forensic.get('coverage_pct', 0)}%",
            f"critical={bool(forensic.get('has_critical'))}",
            f"flags={fl}",
        ]
        if forensic.get("missing"):
            fbits.append(f"missing: {', '.join(str(x) for x in forensic['missing'][:5])}")
        lines.append("- **Forensics**: " + " | ".join(fbits))
    si = result.get("setup_indicator") or {}
    if si:
        lines.extend(["", "## Setup Indicator & Chart"])
        cf = si.get("continuous_factors") or {}
        ram_txt = f"{cf['risk_adj_mom_score']:.2f}" if isinstance(cf.get("risk_adj_mom_score"), (int, float)) else "n/a"
        dm_val = cf.get("dual_mom_12_1_pass")
        dm_txt = f"{'PASS' if dm_val else 'FAIL'} ({cf['ret_12m_1m_pct']:+.1f}%)" if (dm_val is not None and isinstance(cf.get("ret_12m_1m_pct"), (int, float))) else "n/a"
        stop_txt = f"₹{si['stop_ref']:.2f}" if isinstance(si.get("stop_ref"), (int, float)) else "n/a"
        flags_txt = []
        if si.get("t_minus_1_coiling"):
            flags_txt.append("T-1 COILING")
        if si.get("extended"):
            flags_txt.append("EXTENDED")
        extra = f" | Flags: `{', '.join(flags_txt)}`" if flags_txt else ""
        lines.append(
            f"- **`{si.get('indicator', '?')}`**: **`{si.get('stars', 0)}/{si.get('max_stars', 5)}★`** "
            f"| State: **`{si.get('state', '?')}`** | Archetype: `{si.get('archetype', '?')}` "
            f"| Risk-Adj Mom: `{ram_txt}` | Mom 12-1: `{dm_txt}` | Stop Ref: `{stop_txt}`{extra}"
        )
        if si.get("vetoes"):
            lines.append(f"- **Stage-0 Vetoes**: `{', '.join(str(v) for v in si['vetoes'])}`")
        for rp in (si.get("reasons_pass") or [])[:5]:
            lines.append(f"- PASS: {rp}")
        for rf in (si.get("reasons_fail") or [])[:5]:
            lines.append(f"- FAIL: {rf}")
        tv_url = str(si.get("tradingview_url") or build_tradingview_url(str(result.get("ticker") or "")))
        if tv_url:
            lines.append(f"- **TradingView Chart**: [{tv_url}]({tv_url})")
    warnings = result.get("warnings") or []
    if warnings:
        lines.extend(["", "## Warnings & Data Gaps"])
        for w in warnings:
            lines.append(f"- {w}")
    return "\n".join(lines) + "\n"


def _resolve_bse_code(
    sym: str,
    csv_row: dict[str, Any] | None = None,
    snapshot: dict[str, Any] | None = None,
) -> str | None:
    """Resolve BSE scrip code from screener row or snapshot header for official filings."""
    row = csv_row or {}
    snap = snapshot or {}
    raw = (
        row.get("BSE Code")
        or row.get("BSE code")
        or snap.get("bse_code")
        or (sym if str(sym or "").isdigit() else "")
    )
    digits = re.sub(r"\D+", "", str(raw or "").split(".")[0])
    return digits or None


def research_single_stock(
    ticker: str,
    *,
    horizon: str = "long_term",
    use_llm: bool = True,
    save_report: bool = True,
    persist_journal: bool = True,
    snapshot_fn: Callable[[str], dict[str, Any]] | None = None,
    section_fn: Callable[..., dict[str, Any]] | None = None,
    filings_fn: Callable[..., dict[str, Any]] | None = None,
    upstox_fn: Callable[..., tuple[list[dict[str, Any]], str]] | None = None,
    surveillance_fn: Callable[[str], dict[str, Any] | None] | None = None,
    upcoming_events_fn: Callable[[str], list[dict[str, Any]]] | None = None,
    sector_rotation_fn: Callable[[], list[dict[str, Any]]] | None = None,
    regime: dict[str, Any] | None = None,
    analyst_chain=None,
    critic_chain=None,
    journal_db: Path | None = None,
    exports_dir: Path | None = None,
) -> dict[str, Any]:
    """Run one complete, read-only deep-research pass for a single ticker."""
    sym = re.sub(r"[^A-Z0-9._-]+", "", str(ticker or "").strip().upper())
    if not sym:
        raise ValueError("Valid ticker required.")
    hz = horizon if horizon in getattr(config, "HORIZON_PROFILES", {}) else "long_term"
    hz_profile = (getattr(config, "HORIZON_PROFILES", {}) or {}).get(hz) or {}
    cache = TTLCache()
    sources: list[str] = ["rules", "red_flag", "red_flags"]
    warnings: list[str] = []

    # 1. Optional baseline CSV row from previous screener exports
    csv_row = audit_report.find_latest_csv_row(sym) if snapshot_fn is None else {}
    metrics = dict(csv_row) if csv_row else {}
    if csv_row:
        sources.append("screener")

    # 2. Live Trendlyne snapshot (strictly zero-bypass)
    snap_caller = snapshot_fn or tools.inspect_stock_snapshot
    try:
        snapshot = snap_caller(sym) or {}
    except Exception as exc:
        if "AuthRequired" in type(exc).__name__:
            return {"status": "auth_required", "ticker": sym, "message": str(exc)}
        snapshot = {"ticker": sym, "error": f"{type(exc).__name__}: {exc}"}
        warnings.append(f"Trendlyne snapshot error: {type(exc).__name__}")
    eq_url = str(snapshot.get("url") or "")
    if re.search(r"/equity/\d+/", eq_url, re.I):
        sources.append("snapshot")

    # 3. Trendlyne sections (outside open Playwright page to avoid nested sync_playwright!)
    financials: dict[str, Any] = {}
    shareholding: dict[str, Any] = {}
    buy_sell_zone: dict[str, Any] = {}
    sec_caller = section_fn or (lambda u, sec: stock_section.fetch_stock_section(u, sec, cache=cache))
    if re.search(r"/equity/\d+/", eq_url, re.I):
        for sec_name in ("financials", "shareholding", "buy_sell_zone"):
            try:
                sec_res = sec_caller(eq_url, sec_name) or {}
                if sec_res.get("status") != "ok":
                    if sec_res:
                        warnings.append(f"Section {sec_name} unavailable (status={sec_res.get('status', 'unknown')}).")
                    continue
                if sec_name == "financials":
                    financials = sec_res
                elif sec_name == "shareholding":
                    shareholding = sec_res
                else:
                    buy_sell_zone = sec_res
            except Exception as exc:
                warnings.append(f"Section {sec_name} skipped ({type(exc).__name__})")
        if financials or shareholding or buy_sell_zone:
            sources.append("stock_section")
        if financials:
            sources.append("financials")
        if shareholding:
            sources.append("shareholding")
        if buy_sell_zone:
            sources.append("buy_sell_zone")

    # 4. Read-only Upstox V3 daily candles vs NIFTY 50
    upstox_tech: dict[str, Any] = {}
    s_candles: list[dict[str, Any]] = []
    n_candles: list[dict[str, Any]] = []
    try:
        if upstox_fn is not None:
            s_candles, s_st = upstox_fn(sym)
            n_candles, _ = upstox_fn("NIFTY50")
        else:
            nse_map = upstox_data.load_nse_instrument_map()
            inst_key = upstox_data.resolve_instrument_key(sym, instrument_map=nse_map)
            if inst_key:
                s_candles, s_st = upstox_data.fetch_daily_candles(inst_key, days=365, cache=cache)
                n_candles, _ = upstox_data.fetch_daily_candles(upstox_data.NIFTY50_KEY, days=365, cache=cache)
            else:
                s_candles, s_st, n_candles = [], "unmapped_symbol", []
        if s_st == "auth_expired":
            warnings.append("Upstox token expired (refresh UPSTOX_ACCESS_TOKEN in .env).")
        elif s_candles:
            upstox_tech = upstox_data.compute_technicals_from_candles(s_candles, n_candles)
            if upstox_tech.get("corp_action_suspect"):
                try:
                    upstox_tech = nse_corporate_actions.verify_technical_corp_action(
                        upstox_tech, sym, cache=cache
                    )
                except Exception as exc:
                    warnings.append(f"Corporate-action verification skipped ({type(exc).__name__})")
            snapshot["upstox_tech"] = upstox_tech
            if upstox_tech.get("rs_vs_nifty_1m") is not None:
                snapshot["rs_vs_nifty_1m"] = upstox_tech["rs_vs_nifty_1m"]
            sources.append("upstox")
        else:
            warnings.append(f"Upstox candles unavailable ({s_st}).")
    except Exception as exc:
        warnings.append(f"Upstox check failed ({type(exc).__name__})")

    # 5. Primary-source BSE/NSE announcements
    filings: dict[str, Any] = {}
    bse_code = _resolve_bse_code(sym, csv_row, snapshot)
    if filings_fn is not None:
        fil_caller = filings_fn
    else:
        fil_caller = lambda t: nse_announcements.fetch_stock_announcements(
            t, bse_code=bse_code, cache=cache
        )
    try:
        filings = fil_caller(sym) or {}
        ann_items = filings.get("filings") or filings.get("announcements") or []
        risk_items = filings.get("red_flag_filings") or filings.get("risk_alerts") or []
        if ann_items or risk_items:
            if risk_items:
                snapshot["red_flag_filings"] = risk_items
            if filings.get("summary"):
                snapshot["filings_summary"] = str(filings["summary"])[:500]
            if filings.get("top_pdf_excerpt"):
                snapshot["top_pdf_excerpt"] = (
                    f"[{filings.get('top_pdf_category', 'FILING')} {filings.get('top_pdf_date', '')}] "
                    f"{str(filings['top_pdf_excerpt'])[:600]}"
                )
            if filings.get("concall_highlights"):
                snapshot["concall_highlights"] = filings["concall_highlights"]
            sources.append("filings")
            sources.append("announcements")
    except Exception as exc:
        warnings.append(f"Filings check failed ({type(exc).__name__})")

    # 6. Extra cached situational-awareness parity guards (ASM/GSM, NSE events, sector rotation, bench crowding)
    live_mode = snapshot_fn is None
    surveillance: dict[str, Any] | None = None
    surveillance_status: str | None = None
    if surveillance_fn is not None:
        surveillance = surveillance_fn(sym)
        surveillance_status = "ok"
    elif live_mode:
        try:
            asm_cached = asm_gsm_guard.get_asm_gsm_list(cache=cache)
            surveillance = asm_gsm_guard.check_ticker_surveillance(sym, asm_cached)
            surveillance_status = asm_gsm_guard.surveillance_status(asm_cached)
            if surveillance_status == "ok":
                sources.append("asm_gsm")
            else:
                warnings.append(f"ASM/GSM surveillance unavailable ({surveillance_status}); actionable adds blocked.")
        except Exception as exc:
            surveillance_status = "unavailable"
            warnings.append(f"ASM/GSM surveillance unavailable ({type(exc).__name__}); actionable adds blocked.")

    ue_list: list[dict[str, Any]] = []
    if upcoming_events_fn is not None:
        ue_list = upcoming_events_fn(sym) or []
    elif live_mode:
        try:
            ue_cal = upcoming_events.fetch_upcoming_event_calendar(cache=cache)
            ue_list = upcoming_events.get_ticker_upcoming_events(sym, ue_cal, max_days=14)
            if ue_cal.get("status") == "ok":
                sources.append("upcoming_events")
        except Exception as exc:
            warnings.append(f"Upcoming events check skipped ({type(exc).__name__})")

    sec_rot: list[dict[str, Any]] = []
    if sector_rotation_fn is not None:
        sec_rot = sector_rotation_fn() or []
    elif live_mode:
        try:
            internals = upstox_data.fetch_market_internals(cache=cache)
            sec_rot = internals.get("sector_rotation") or []
        except Exception as exc:
            warnings.append(f"Sector rotation skipped ({type(exc).__name__})")

    active_regime = regime
    if active_regime is None and live_mode:
        try:
            mp_cached = cache.get("market_pulse:latest")
            if mp_cached:
                active_regime = compute_market_regime(mp_cached)
        except Exception:
            active_regime = None

    book_ctx: dict[str, Any] = {}
    sec_key = str(metrics.get("Sector") or snapshot.get("sector") or "").strip().upper()
    try:
        bench_sum = bench_tracker.get_bench_exposure_summary(journal_db)
        book_ctx = {
            "already_tracked": sym in set(bench_sum.get("active_tickers") or []),
            "sector": sec_key,
            "sector_bench_count": int((bench_sum.get("sector_counts") or {}).get(sec_key, 0)) if sec_key else 0,
        }
    except Exception:
        book_ctx = {}
    try:
        from tl_tools.core.portfolio import get_ticker_portfolio_context, load_portfolio

        book_ctx.update(
            get_ticker_portfolio_context(
                sym,
                sec_key,
                load_portfolio(),
                regime=active_regime,
                market_pulse=(cache.get("market_pulse:latest") if live_mode else None),
            )
        )
    except Exception:
        pass

    # 7. Deterministic zero-token rules
    if upstox_tech or snapshot.get("red_flag_filings"):
        snapshot["news_reaction"] = compute_news_reaction_flag(
            upstox_tech,
            catalyst_polarity="none",
            filings_risk=bool(snapshot.get("red_flag_filings")),
        )
    # Flatten nested stock_section['metrics'] & ['latest_pct'] so check_red_flags sees real YoY/pledge values!
    fin_flat = dict(financials)
    for key, val in stock_section.financials_to_metrics(financials).items():
        fin_flat.setdefault(key, val)
    sh_flat = dict(shareholding)
    if isinstance(shareholding, dict):
        for key, val in stock_section.shareholding_to_metrics(shareholding).items():
            sh_flat.setdefault(key, val)
        if isinstance(shareholding.get("latest_pct"), dict):
            lp = shareholding["latest_pct"]
            if lp.get("promoter") is not None:
                sh_flat.setdefault("promoter_pct", lp["promoter"])
            if lp.get("fii") is not None:
                sh_flat.setdefault("fii_pct", lp["fii"])

    bundle = {
        "ticker": sym,
        "metrics": metrics,
        "snapshot": snapshot,
        "financials": fin_flat,
        "shareholding": sh_flat,
        "buy_sell_zone": buy_sell_zone,
        "filings": filings,
        "surveillance": surveillance,
        "upcoming_events": ue_list,
        "sector_rotation": sec_rot,
        "book_context": book_ctx,
    }
    if surveillance_status is not None:
        bundle["surveillance_status"] = surveillance_status
    red_flags = check_red_flags(bundle)
    classification = classify_quality_and_timing(bundle, red_flags)
    bundle["red_flags"] = red_flags
    bundle["classification"] = classification
    try:
        bundle["forensics"] = valuation_mod.compute_forensics(bundle)
        if str(bundle["forensics"].get("status") or "").upper() in ("OK", "PARTIAL"):
            sources.append("forensics")
    except Exception as exc:
        bundle["forensics"] = {
            "status": "INSUFFICIENT", "coverage_pct": 0.0, "checks": {}, "flags": [],
            "positive_checks": [], "missing": ["forensics_error"], "has_critical": False,
            "summary": f"forensics error:{type(exc).__name__}",
        }
        warnings.append(f"Forensics skipped ({type(exc).__name__}).")
    try:
        bundle["valuation"] = valuation_mod.compute_valuation(bundle)
        if str(bundle["valuation"].get("status") or "").upper() == "OK":
            sources.append("valuation")
    except Exception as exc:
        bundle["valuation"] = {
            "status": "INSUFFICIENT", "verdict": "INSUFFICIENT", "confidence": "LOW",
            "coverage_pct": 0.0, "missing": ["valuation_error"], "scenarios": [],
            "expected_upside_pct": None, "warnings": [f"valuation error:{type(exc).__name__}"],
        }
        warnings.append(f"Valuation skipped ({type(exc).__name__}).")

    # 7b. Strictly read-only setup indicator & TradingView link (0 LLM tokens, 0 extra calls)
    setup_indicator: dict[str, Any] = {}
    if s_candles:
        try:
            q_preview = compute_quant_score(bundle)
            b_score = q_preview.get("business_score") if isinstance(q_preview, dict) else None
            rf_codes = {str(f.get("code") or "") for f in red_flags if isinstance(f, dict)}
            pat_g = (bundle.get("valuation") or {}).get("metrics", {}).get("pat_growth_annual_pct") if isinstance(bundle.get("valuation"), dict) else None
            fin_pat_g = fin_flat.get("annual_pat_yoy_pct") or fin_flat.get("pat_yoy_pct")
            eff_pat_g = pat_g if pat_g is not None else fin_pat_g
            earn_accel = (float(eff_pat_g) > 10.0) if isinstance(eff_pat_g, (int, float)) else None
            setup_indicator = evaluate_setup_indicator(
                sym,
                s_candles,
                nifty_candles=n_candles or None,
                metrics=metrics,
                snapshot=snapshot,
                forensics=bundle.get("forensics"),
                business_score=float(b_score) if isinstance(b_score, (int, float)) else None,
                regime_stance=str(active_regime.get("stance") or "NEUTRAL"),
                sleeve=hz if hz in (getattr(config, "SLEEVE_RULES", {}) or {}) else "long_term",
                sector_headwind=True if "SECTOR_HEADWIND" in rf_codes else (False if sec_rot else None),
                earnings_accelerating=earn_accel,
                surveillance=("ASM_GSM_SURVEILLANCE" in rf_codes or bool(surveillance)),
                binary_event_near=("BINARY_EVENT_NEAR" in rf_codes),
            )
        except Exception as exc:
            warnings.append(f"Setup indicator skipped ({type(exc).__name__}).")

    # 7. Analyst LLM + Critic LLM + Zero-Token Verifier
    evaluation: dict[str, Any] = {}
    verification: dict[str, Any] = {}
    mode = "deterministic_only"
    llm_usage: dict[str, Any] = {}

    def _apply_single_quant(eval_item: dict[str, Any]) -> dict[str, Any]:
        if not eval_item:
            return eval_item
        try:
            return apply_quant_layer(eval_item, bundle, regime=active_regime, horizon=hz)
        except Exception as exc:
            warnings.append(f"Quant layer skipped ({type(exc).__name__}).")
            return eval_item

    if use_llm:
        a_chain = analyst_chain if analyst_chain is not None else graph._get_analyst_chain()
        if a_chain is not None:
            compact = {
                sym: {
                    "metrics": {k: v for k, v in metrics.items() if v not in (None, "")},
                    "snapshot": {
                        k: v
                        for k, v in snapshot.items()
                        if k in (
                            "url",
                            "stock_name",
                            "sector",
                            "dvm_summary",
                            "technicals_summary",
                            "news_reaction",
                            "filings_summary",
                            "top_pdf_excerpt",
                            "concall_highlights",
                            "red_flag_filings",
                        )
                    },
                    "financials": financials,
                    "shareholding": shareholding,
                    "buy_sell_zone": buy_sell_zone,
                    "upstox_tech": upstox_tech,
                    "filings": (filings.get("filings") or filings.get("announcements") or [])[:4],
                    "surveillance": surveillance,
                    "surveillance_status": surveillance_status,
                    "upcoming_events": ue_list,
                    "book_context": book_ctx,
                    "red_flags": red_flags,
                    "classification": classification,
                    "valuation": bundle.get("valuation") or {},
                    "forensics": bundle.get("forensics") or {},
                }
            }
            hz_guidance = str(hz_profile.get("analyst_guidance") or "")
            valid_tags_txt = ", ".join(f"[{s}]" for s in sorted(set(sources) - {"red_flags", "announcements"}))
            sys_msg = SystemMessage(
                content=(
                    f"You are an honest Indian equity Analyst doing a single-stock deep research check for '{sym}'. "
                    f"{hz_guidance} "
                    f"Cite exact numbers using ONLY these real tags: {valid_tags_txt} (never write literal '[source]'). "
                    "ALL Indian CSV/financial currency values are in Rs Crore (Cr) — NEVER convert or label values as T/Trillion or B/Billion! "
                    "Keep QoQ vs YoY strictly accurate (never swap YoY and QoQ). "
                    "Do NOT force a buy; use NO_ACTION / ALERT_ONLY / TRACK_WAIT_FOR_ENTRY / VERIFY_GAP honestly. "
                    "Set trigger_rule (kind=price_above|price_below|dma_reclaim|rsi_above|rsi_below|"
                    "macd_positive|vol_ratio_above|rs_1m_positive|manual_fundamental) matching revisit_trigger."
                )
            )
            human_msg = HumanMessage(content=f"Evidence bundle:\n{graph.wrap_untrusted_data(compact)}")
            a_tracker = graph.LLMUsageTracker()
            a_stats: dict[str, Any] = {}
            try:
                batch = graph.invoke_with_backoff(
                    a_chain,
                    [sys_msg, human_msg],
                    usage_tracker=a_tracker,
                    stats_out=a_stats,
                )
                if batch.evaluations:
                    evaluation = batch.evaluations[0].model_dump()
                    evaluation["ticker"] = sym
                    evaluation["quality_grade"] = classification["quality_grade"]
                    evaluation["entry_timing"] = classification["entry_timing"]
                    evaluation["track"] = evaluation.get("track") or classification["track"]
                    evaluation = _apply_single_quant(evaluation)
                    mode = "llm"
            except Exception as exc:
                warnings.append(f"Analyst LLM fallback ({type(exc).__name__})")
            if a_stats:
                llm_usage = graph._merge_llm_usage(llm_usage, "analyst", a_stats, a_tracker)

        # Critic pass (grounded with full evidence!)
        critic_map: dict[str, dict[str, Any]] = {}
        critic_unavailable_for_eval = False
        if evaluation and mode == "llm":
            c_chain = critic_chain if critic_chain is not None else graph._get_critic_chain()
            if c_chain is None:
                critic_unavailable_for_eval = True
                warnings.append("Critic review unavailable (critic chain not configured); actionable adds blocked.")
            else:
                c_sys = SystemMessage(
                    content=(
                        "You are an independent Red-Team Critic reviewing grounded Indian equity evidence. "
                        "Inspect metrics, financials (NOTE: YoY vs QoQ labels strictly), shareholding, upstox_tech, and red_flags. "
                        "All currency values are in Rs Crore (Cr), never Trillion/Billion. "
                        "Return CONFIRM if evidence is genuinely clean, DOWNGRADE_TO_WAIT for specific timing/data caution, "
                        "or REJECT for a specific thesis-breaking flaw."
                    )
                )
                c_hum = HumanMessage(
                    content=f"Evaluate:\n{graph.wrap_untrusted_data({sym: {'eval': evaluation, 'metrics': metrics, 'financials': financials, 'shareholding': shareholding, 'upstox_tech': upstox_tech, 'surveillance': surveillance, 'upcoming_events': ue_list, 'book_context': book_ctx, 'red_flags': red_flags, 'valuation': bundle.get('valuation') or {}, 'forensics': bundle.get('forensics') or {}}})}"
                )
                c_tracker = graph.LLMUsageTracker()
                c_stats: dict[str, Any] = {}
                try:
                    c_batch = graph.invoke_with_backoff(
                        c_chain,
                        [c_sys, c_hum],
                        usage_tracker=c_tracker,
                        stats_out=c_stats,
                    )
                    for a in c_batch.assessments:
                        if str(a.ticker).upper() == sym:
                            critic_map[sym] = a.model_dump()
                            evaluation["critic_verdict"] = a.entry_verdict
                            evaluation["biggest_risk"] = a.biggest_risk
                            evaluation["critic_is_value_trap"] = a.is_value_trap
                            if a.revisit_trigger and not evaluation.get("revisit_trigger"):
                                evaluation["revisit_trigger"] = a.revisit_trigger
                except Exception as exc:
                    critic_unavailable_for_eval = True
                    warnings.append(f"Critic LLM failed ({type(exc).__name__}); actionable adds blocked.")
                if c_stats:
                    llm_usage = graph._merge_llm_usage(llm_usage, "critic", c_stats, c_tracker)
                if c_chain is not None and sym not in critic_map and not critic_unavailable_for_eval:
                    critic_unavailable_for_eval = True
                    warnings.append("Critic review returned no assessment; actionable adds blocked.")

        if evaluation:
            evaluation["valuation"] = bundle.get("valuation") or {}
            evaluation["forensics"] = bundle.get("forensics") or {}
            evaluation["valuation_verdict"] = str((bundle.get("valuation") or {}).get("verdict") or "")
            evaluation["valuation_expected_upside_pct"] = (bundle.get("valuation") or {}).get("expected_upside_pct")
            evaluation["valuation_coverage_pct"] = (bundle.get("valuation") or {}).get("coverage_pct")
            evaluation["forensics_status"] = str((bundle.get("forensics") or {}).get("status") or "")
            evaluation["forensic_flags"] = [
                str(f.get("code")) for f in ((bundle.get("forensics") or {}).get("flags") or [])
                if isinstance(f, dict) and f.get("code")
            ]
            ver_evals, ver_results = verify_batch(
                [evaluation],
                {sym: bundle},
                set(sources),
                critic_by_ticker=critic_map,
                critic_unavailable_tickers={sym} if critic_unavailable_for_eval else set(),
                min_conviction_for_action=int(config.LIMITS["min_conviction_for_action"]),
                market_regime=active_regime,
            )
            if ver_evals:
                evaluation = ver_evals[0]
            if ver_results:
                verification = ver_results[0]

    if not evaluation:
        # Honest deterministic summary when LLM disabled/unavailable.
        # In deterministic-only mode the transparent quant model is the verdict itself,
        # so score/action never contradict the displayed Quant Model line.
        has_crit = any(f.get("severity") == "critical" for f in red_flags)
        forensic_critical = bool((bundle.get("forensics") or {}).get("has_critical")) or any(
            isinstance(f, dict) and str(f.get("severity") or "").lower() == "critical"
            for f in ((bundle.get("forensics") or {}).get("flags") or [])
        )
        q_det = compute_quant_score(bundle, regime=active_regime, horizon=hz)
        act = str(q_det.get("quant_action") or ("VERIFY_GAP" if has_crit else "ALERT_ONLY"))
        if forensic_critical and act in {"PRIORITY_WATCHLIST", "ADD_TO_WATCHLIST", "TRACK_WAIT_FOR_ENTRY"}:
            act = "VERIFY_GAP"
            has_crit = True
        score_det = max(1, min(10, int(q_det.get("quant_score") or 1)))
        evaluation = {
            "ticker": sym,
            "conviction_score": score_det,
            "recommended_action": act,
            "quality_grade": classification["quality_grade"],
            "entry_timing": classification["entry_timing"],
            "track": classification["track"],
            "bull_points": [],
            "bear_risks": [f["detail"] for f in red_flags[:3]],
            "one_line_verdict": f"Deterministic check: {classification['quality_grade']}/{classification['entry_timing']} ({len(red_flags)} flag(s)).",
            "revisit_trigger": "",
        }
        evaluation = _apply_single_quant(evaluation)
        evaluation["valuation"] = bundle.get("valuation") or {}
        evaluation["forensics"] = bundle.get("forensics") or {}
        evaluation["valuation_verdict"] = str((bundle.get("valuation") or {}).get("verdict") or "")
        evaluation["valuation_expected_upside_pct"] = (bundle.get("valuation") or {}).get("expected_upside_pct")
        evaluation["valuation_coverage_pct"] = (bundle.get("valuation") or {}).get("coverage_pct")
        evaluation["forensics_status"] = str((bundle.get("forensics") or {}).get("status") or "")
        evaluation["forensic_flags"] = [
            str(f.get("code")) for f in ((bundle.get("forensics") or {}).get("flags") or [])
            if isinstance(f, dict) and f.get("code")
        ]

    sizing = compute_deterministic_position_plan(bundle, active_regime, red_flags, eval_item=evaluation)
    now_iso = datetime.now().isoformat(timespec="seconds")
    result: dict[str, Any] = {
        "status": "ok",
        "ticker": sym,
        "generated_at": now_iso,
        "horizon": hz,
        "mode": mode,
        "snapshot_url": eq_url,
        "sources": sorted(set(sources)),
        "warnings": warnings,
        "classification": classification,
        "red_flags": red_flags,
        "sizing": sizing,
        "surveillance": surveillance,
        "upcoming_events": ue_list,
        "book_context": book_ctx,
        "upstox_tech": upstox_tech,
        "financials": financials,
        "shareholding": shareholding,
        "buy_sell_zone": buy_sell_zone,
        "filings_summary": snapshot.get("filings_summary", ""),
        "filings_source": filings.get("source", ""),
        "top_pdf_excerpt": snapshot.get("top_pdf_excerpt", ""),
        "concall_highlights": snapshot.get("concall_highlights", []),
        "evaluation": evaluation,
        "valuation": bundle.get("valuation") or {},
        "forensics": bundle.get("forensics") or {},
        "setup_indicator": setup_indicator,
        "verification": verification,
        "llm_usage": llm_usage,
        "bench_audit_updated": False,
    }
    if persist_journal:
        try:
            j_db = journal_db or config.DATA_DIR / "journal.db"
            j = ResearchJournal(j_db)
            tid = f"single_{sym}_{datetime.now():%Y%m%d_%H%M%S}"
            tr_json = json.dumps(evaluation["trigger_rule"]) if isinstance(evaluation.get("trigger_rule"), dict) else ""
            j.log_entries(
                tid,
                [
                    {
                        "ticker": sym,
                        "stock_name": str(snapshot.get("stock_name") or metrics.get("Stock") or ""),
                        "sector": str(metrics.get("Sector") or ""),
                        "track": evaluation.get("track") or classification["track"],
                        "regime": "MANUAL_SINGLE",
                        "ltp_at_call": upstox_tech.get("ltp") or metrics.get("LTP"),
                        "quality_grade": classification["quality_grade"],
                        "entry_timing": classification["entry_timing"],
                        "conviction_score": evaluation.get("conviction_score"),
                        "action": evaluation.get("recommended_action", "ALERT_ONLY"),
                        "thesis": evaluation.get("one_line_verdict", ""),
                        "biggest_risk": evaluation.get("biggest_risk", ""),
                        "revisit_trigger": evaluation.get("revisit_trigger", ""),
                        "trigger_rule_json": tr_json,
                        "critic_verdict": evaluation.get("critic_verdict", ""),
                        "critic_is_value_trap": bool(evaluation.get("critic_is_value_trap")),
                        "user_decision": "manual_stock_research",
                    }
                ],
            )
            # Clear REVERIFY_FUNDAMENTALS_REQUIRED only when financials were actually refreshed.
            bt = bench_tracker.BenchTracker(j_db)
            tracked = any(p["ticker"] == sym for p in bt.list_positions(include_archived=True))
            if tracked and financials:
                bt.apply_user_action(
                    sym,
                    "mark_audited",
                    entry_date=date.today().isoformat(),
                    note="Refreshed via manual single-stock research",
                )
                result["bench_audit_updated"] = True
            elif tracked and not financials:
                result["warnings"].append(
                    "Bench audit not updated: financials section unavailable."
                )
        except Exception as exc:
            result["warnings"].append(f"Journal persistence warning: {type(exc).__name__}")

    md = _format_single_report_md(result)
    result["markdown"] = md

    if save_report:
        out_dir = exports_dir or config.EXPORTS_DIR
        out_dir.mkdir(parents=True, exist_ok=True)
        fp = out_dir / f"single_research_{sym}_{datetime.now():%Y%m%d_%H%M%S}.md"
        fp.write_text(md, encoding="utf-8")
        result["report_path"] = str(fp)

    return result


def main(argv: list[str] | None = None) -> int:
    prefer_ipv4_if_enabled()
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    parser = argparse.ArgumentParser(description="On-demand single-stock deep research (read-only)")
    parser.add_argument("ticker", help="NSE/BSE ticker symbol (e.g. HINDZINC)")
    parser.add_argument("--horizon", choices=["long_term", "positional_1m", "swing_1w"], default="long_term")
    parser.add_argument("--no-llm", action="store_true", help="Deterministic tools & rules only (0 LLM tokens)")
    args = parser.parse_args(argv)

    res = research_single_stock(args.ticker, horizon=args.horizon, use_llm=not args.no_llm)
    print(res.get("markdown") or json.dumps(res, indent=2))
    if res.get("report_path"):
        print(f"[single_research] Saved: {res['report_path']}")
    return 0 if res.get("status") == "ok" else 2


if __name__ == "__main__":
    sys.exit(main())
