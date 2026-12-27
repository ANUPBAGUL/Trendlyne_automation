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
from tl_tools.approved import asm_gsm_guard, nse_announcements, stock_section, upcoming_events, upstox_data
from tl_tools.core.cache import TTLCache
from tl_tools.core.journal import ResearchJournal
from tl_tools.core.rules import (
    check_red_flags,
    classify_quality_and_timing,
    compute_deterministic_position_plan,
    compute_market_regime,
    compute_news_reaction_flag,
)
from tl_tools.core.verifier import verify_batch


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
    fin_m = (fin.get("metrics") or {}) if isinstance(fin.get("metrics"), dict) else fin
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
            f"(fwd `{bsz.get('forward_pe')}`, `{bsz.get('pe_vs_5y_avg_pct')}%`) — {bsz.get('verdict', '')}"
        )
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
    return "\n".join(lines) + "\n"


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
            snapshot["upstox_tech"] = upstox_tech
            sources.append("upstox")
        else:
            warnings.append(f"Upstox candles unavailable ({s_st}).")
    except Exception as exc:
        warnings.append(f"Upstox check failed ({type(exc).__name__})")

    # 5. Primary-source BSE/NSE announcements
    filings: dict[str, Any] = {}
    fil_caller = filings_fn or (lambda t: nse_announcements.fetch_stock_announcements(t, cache=cache))
    try:
        filings = fil_caller(sym) or {}
        if filings.get("announcements") or filings.get("risk_alerts"):
            snapshot["red_flag_filings"] = filings.get("risk_alerts") or []
            sources.append("filings")
            sources.append("announcements")
    except Exception as exc:
        warnings.append(f"Filings check failed ({type(exc).__name__})")

    # 6. Extra cached situational-awareness parity guards (ASM/GSM, NSE events, sector rotation, bench crowding)
    live_mode = snapshot_fn is None
    surveillance: dict[str, Any] | None = None
    if surveillance_fn is not None:
        surveillance = surveillance_fn(sym)
    elif live_mode:
        try:
            asm_cached = asm_gsm_guard.get_asm_gsm_list(cache=cache)
            surveillance = asm_gsm_guard.check_ticker_surveillance(sym, asm_cached)
            if asm_cached.get("status") == "ok":
                sources.append("asm_gsm")
        except Exception as exc:
            warnings.append(f"ASM/GSM check skipped ({type(exc).__name__})")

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

        book_ctx.update(get_ticker_portfolio_context(sym, sec_key, load_portfolio()))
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
    if isinstance(financials.get("metrics"), dict):
        fin_flat.update(financials["metrics"])
    sh_flat = dict(shareholding)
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
    red_flags = check_red_flags(bundle)
    classification = classify_quality_and_timing(bundle, red_flags)
    bundle["red_flags"] = red_flags
    bundle["classification"] = classification

    # 7. Analyst LLM + Critic LLM + Zero-Token Verifier
    evaluation: dict[str, Any] = {}
    verification: dict[str, Any] = {}
    mode = "deterministic_only"

    if use_llm:
        a_chain = analyst_chain if analyst_chain is not None else graph._get_analyst_chain()
        if a_chain is not None:
            compact = {
                sym: {
                    "metrics": {k: v for k, v in metrics.items() if v not in (None, "")},
                    "snapshot": {k: v for k, v in snapshot.items() if k in ("url", "stock_name", "dvm_summary", "technicals_summary", "news_reaction")},
                    "financials": financials,
                    "shareholding": shareholding,
                    "buy_sell_zone": buy_sell_zone,
                    "upstox_tech": upstox_tech,
                    "filings": (filings.get("announcements") or [])[:4],
                    "surveillance": surveillance,
                    "upcoming_events": ue_list,
                    "book_context": book_ctx,
                    "red_flags": red_flags,
                    "classification": classification,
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
            try:
                batch = graph.invoke_with_backoff(a_chain, [sys_msg, human_msg])
                if batch.evaluations:
                    evaluation = batch.evaluations[0].model_dump()
                    evaluation["ticker"] = sym
                    evaluation["quality_grade"] = classification["quality_grade"]
                    evaluation["entry_timing"] = classification["entry_timing"]
                    evaluation["track"] = evaluation.get("track") or classification["track"]
                    mode = "llm"
            except Exception as exc:
                warnings.append(f"Analyst LLM fallback ({type(exc).__name__})")

        # Critic pass (grounded with full evidence!)
        critic_map: dict[str, dict[str, Any]] = {}
        if evaluation and mode == "llm":
            c_chain = critic_chain if critic_chain is not None else graph._get_critic_chain()
            if c_chain is not None:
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
                    content=f"Evaluate:\n{graph.wrap_untrusted_data({sym: {'eval': evaluation, 'metrics': metrics, 'financials': financials, 'shareholding': shareholding, 'upstox_tech': upstox_tech, 'surveillance': surveillance, 'upcoming_events': ue_list, 'book_context': book_ctx, 'red_flags': red_flags}})}"
                )
                try:
                    c_batch = graph.invoke_with_backoff(c_chain, [c_sys, c_hum])
                    for a in c_batch.assessments:
                        if str(a.ticker).upper() == sym:
                            critic_map[sym] = a.model_dump()
                            evaluation["critic_verdict"] = a.entry_verdict
                            evaluation["biggest_risk"] = a.biggest_risk
                            evaluation["critic_is_value_trap"] = a.is_value_trap
                            if a.revisit_trigger and not evaluation.get("revisit_trigger"):
                                evaluation["revisit_trigger"] = a.revisit_trigger
                except Exception as exc:
                    warnings.append(f"Critic LLM skipped ({type(exc).__name__})")

        if evaluation:
            ver_evals, ver_results = verify_batch(
                [evaluation],
                {sym: bundle},
                set(sources),
                critic_by_ticker=critic_map,
                min_conviction_for_action=int(config.LIMITS["min_conviction_for_action"]),
                market_regime=active_regime,
            )
            if ver_evals:
                evaluation = ver_evals[0]
            if ver_results:
                verification = ver_results[0]

    if not evaluation:
        # Honest deterministic summary when LLM disabled/unavailable
        has_crit = any(f.get("severity") == "critical" for f in red_flags)
        act = "VERIFY_GAP" if has_crit else ("TRACK_WAIT_FOR_ENTRY" if classification["entry_timing"] != "READY" else "ALERT_ONLY")
        evaluation = {
            "ticker": sym,
            "conviction_score": 5 if not has_crit else 3,
            "recommended_action": act,
            "quality_grade": classification["quality_grade"],
            "entry_timing": classification["entry_timing"],
            "track": classification["track"],
            "bull_points": [],
            "bear_risks": [f["detail"] for f in red_flags[:3]],
            "one_line_verdict": f"Deterministic check: {classification['quality_grade']}/{classification['entry_timing']} ({len(red_flags)} flag(s)).",
            "revisit_trigger": "",
        }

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
        "evaluation": evaluation,
        "verification": verification,
    }
    md = _format_single_report_md(result)
    result["markdown"] = md

    if save_report:
        out_dir = exports_dir or config.EXPORTS_DIR
        out_dir.mkdir(parents=True, exist_ok=True)
        fp = out_dir / f"single_research_{sym}_{datetime.now():%Y%m%d_%H%M%S}.md"
        fp.write_text(md, encoding="utf-8")
        result["report_path"] = str(fp)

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
            # Clear REVERIFY_FUNDAMENTALS_REQUIRED if stock is already tracked on the Bench
            bt = bench_tracker.BenchTracker(j_db)
            if any(p["ticker"] == sym for p in bt.list_positions(include_archived=True)):
                bt.apply_user_action(sym, "mark_audited", entry_date=date.today().isoformat(), note="Refreshed via manual single-stock research")
        except Exception as exc:
            result["warnings"].append(f"Journal persistence warning: {type(exc).__name__}")

    return result


def main(argv: list[str] | None = None) -> int:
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
