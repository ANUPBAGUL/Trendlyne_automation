"""Zero-token atomic Signal Card builder & U-shaped prompt formatter.

Synthesizes Trendlyne screener/snapshot metrics, quant prior, trade plan anchor,
and optional platform alpha feeds into a compact, polarity-accurate evidence card
with explicit Python-detected conflicts (no LLM calls, zero hallucinated values).
"""

from __future__ import annotations

import re
from typing import Any

from tl_tools.core.rules import _to_float, match_industry_entry, match_insider_stock
from tl_tools.core.scoring import compute_quant_score, compute_trade_plan

_CRITICAL_GOV_RE = re.compile(r"\b(?:auditor|fda|usfda|warning\s+letter|qualified\s+opinion|sebi\s+notice)\b", re.I)


def _pick(metrics: dict[str, Any], *aliases: str) -> float | None:
    nm = {re.sub(r"\s+", " ", k.strip()).lower(): v for k, v in metrics.items() if isinstance(k, str)}
    for alias in aliases:
        val = _to_float(nm.get(re.sub(r"\s+", " ", alias.strip()).lower()))
        if val is not None:
            return val
    return None


def _short(text: Any, max_len: int = 80) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    return s if len(s) <= max_len else s[: max_len - 1].rstrip() + "…"


def _extract_consensus(bundle: dict[str, Any], snap: dict[str, Any]) -> dict[str, Any]:
    raw = bundle.get("consensus") if isinstance(bundle.get("consensus"), dict) else (snap.get("consensus") if isinstance(snap.get("consensus"), dict) else {})
    merged: dict[str, Any] = {}
    for src in (snap.get("consensus_metrics"), raw.get("metrics"), raw):
        if isinstance(src, dict):
            merged.update({k: v for k, v in src.items() if v is not None})
    return merged


def _extract_shareholding(bundle: dict[str, Any], snap: dict[str, Any]) -> tuple[float | None, float | None]:
    sh = bundle.get("shareholding") if isinstance(bundle.get("shareholding"), dict) else (snap.get("shareholding") if isinstance(snap.get("shareholding"), dict) else {})
    qoq = sh.get("qoq_change_pct") if isinstance(sh.get("qoq_change_pct"), dict) else {}
    return _to_float(sh.get("promoter_qoq_change") if sh.get("promoter_qoq_change") is not None else qoq.get("promoter")), _to_float(sh.get("fii_qoq_change") if sh.get("fii_qoq_change") is not None else qoq.get("fii"))


def _insider_flags(bundle: dict[str, Any], snap: dict[str, Any]) -> tuple[bool, bool]:
    raw = bundle.get("insider_sast") if isinstance(bundle.get("insider_sast"), dict) else (snap.get("insider_sast") if isinstance(snap.get("insider_sast"), dict) else {})
    sig = str(raw.get("signal") or snap.get("insider_signal") or "").strip().upper()
    buys = int(raw.get("promoter_open_mkt_buys") or 0) > 0 or sig == "PROMOTER_OPEN_MKT_BUY"
    sells = int(raw.get("promoter_disposals") or 0) > 0 or sig == "PROMOTER_DISPOSAL"
    for it in raw.get("items") or []:
        if not isinstance(it, dict):
            continue
        cat, act = str(it.get("category") or "").lower(), str(it.get("action") or "").lower()
        if "promoter" in cat or not cat:
            if any(w in act for w in ("dispos", "sell", "sale")):
                sells = True
            elif any(w in act for w in ("acquis", "buy", "purchase")) and "market" in str(it.get("mode") or "market").lower():
                buys = True
    return buys, sells


def _collect_risk_alerts(bundle: dict[str, Any], discover_alerts: Any, ticker: str, stock_name: str) -> list[str]:
    direct = bundle.get("discover_risk_alerts")
    external = discover_alerts.get("risks") if isinstance(discover_alerts, dict) else discover_alerts
    tk_l = ticker.lower()
    nm_l = re.sub(r"\s+", " ", re.sub(r"\b(ltd|limited|india|industries|corp|corporation|co|inc)\b", "", stock_name, flags=re.I)).strip().lower()
    out: list[str] = []
    for is_direct, src in ((True, direct), (False, external)):
        if not isinstance(src, (list, tuple)):
            continue
        for item in src:
            if isinstance(item, str) and item.strip():
                out.append(item.strip())
            elif isinstance(item, dict):
                st = str(item.get("stock") or item.get("ticker") or "").strip().lower()
                txt = str(item.get("headline") or item.get("detail") or item.get("text") or item.get("summary") or "").strip()
                if txt and (is_direct or not st or (tk_l and tk_l in st) or (nm_l and len(nm_l) >= 4 and (nm_l in st or st in nm_l))):
                    out.append(txt)
    seen: set[str] = set()
    return [a for a in out if not (a.lower() in seen or seen.add(a.lower()))]


def _push(target: list[tuple[int, str]], used: set[str], prio: int, tag: str, line: str) -> None:
    if not any(existing == line for _, existing in target):
        used.add(tag)
        target.append((prio, line))


def build_signal_card(
    bundle: dict[str, Any],
    *,
    quant_result: dict[str, Any] | None = None,
    trade_plan: dict[str, Any] | None = None,
    industry_results: dict[str, Any] | None = None,
    group_insider: dict[str, Any] | None = None,
    discover_alerts: dict[str, Any] | list[Any] | None = None,
    global_macro: dict[str, Any] | None = None,
    pit_velocities: dict[str, Any] | None = None,
    lenses: list[str] | None = None,
    scorecard: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a compact zero-LLM atomic Signal Card with explicit conflict detection."""
    b = bundle if isinstance(bundle, dict) else {}
    m = b.get("metrics") if isinstance(b.get("metrics"), dict) else {}
    snap = b.get("snapshot") if isinstance(b.get("snapshot"), dict) else {}
    fin = b.get("financials") if isinstance(b.get("financials"), dict) else {}
    ut = snap.get("upstox_tech") if isinstance(snap.get("upstox_tech"), dict) else {}
    flags = [f for f in (b.get("red_flags") or []) if isinstance(f, dict)]
    flag_codes = {str(f.get("code") or "") for f in flags}
    cls = b.get("classification") if isinstance(b.get("classification"), dict) else {}

    ticker = str(b.get("ticker") or m.get("ticker") or snap.get("ticker") or "UNKNOWN").strip().upper()
    stock_name = str(m.get("stock_name") or m.get("Stock") or m.get("Stock Name") or snap.get("stock_name") or "")
    track = str((quant_result or {}).get("track") or cls.get("track") or "long_term")
    q = quant_result if isinstance(quant_result, dict) else compute_quant_score(b)
    p = trade_plan if isinstance(trade_plan, dict) else compute_trade_plan(b, track=track)

    corp_suspect = bool(p.get("corp_action_suspect") or ut.get("corp_action_suspect") or "CORP_ACTION_SUSPECT" in flag_codes)
    quant_prior = {
        "score": int(q.get("quant_score") or 0),
        "action": str(q.get("quant_action") or "VERIFY_GAP"),
        "coverage_pct": float(q.get("quant_coverage_pct") or 0.0),
        "components": dict(q.get("quant_components") or {}),
        "broken_trend_cap": bool(q.get("broken_trend_cap")),
    }
    plan_anchor = {
        "entry_zone": str(p.get("entry_zone") or ""),
        "invalidation_price": p.get("invalidation_price"),
        "target_price": p.get("target_price"),
        "target_source": str(p.get("target_source") or ""),
        "risk_pct": p.get("risk_pct"),
        "reward_pct": p.get("reward_pct"),
        "rr_ratio": p.get("rr_ratio"),
        "corp_action_suspect": corp_suspect,
    }

    bulls: list[tuple[int, str]] = []
    bears: list[tuple[int, str]] = []
    used: set[str] = set()
    gaps: list[str] = []

    dur = _pick(m, "Durability Score", "Trendlyne Durability Score")
    val = _pick(m, "Valuation Score", "Trendlyne Valuation Score")
    mom = _pick(m, "Momentum Score", "Trendlyne Momentum Score")
    rev_yoy = _pick(m, "Revenue YoY Growth %", "Revenue Growth Annual YoY %", "Rev Growth Ann YoY %", "Rev YoY Gr Qtr%")
    rev_yoy = rev_yoy if rev_yoy is not None else _to_float(fin.get("revenue_yoy_pct"))
    pat_yoy = _pick(m, "Net Profit YoY Growth %", "Net Profit Annual YoY Growth %", "PAT YoY Gr FY%", "PAT YoY Gr Qtr%")
    pat_yoy = pat_yoy if pat_yoy is not None else _to_float(fin.get("pat_yoy_pct"))
    rs_raw = snap.get("rs_vs_nifty_1m")
    if rs_raw is None:
        rs_raw = ut.get("rs_vs_nifty_1m") if ut.get("rs_vs_nifty_1m") is not None else ut.get("rs_1m_pct")
    rs1m = _to_float(rs_raw)
    rsi, avg_tv = _to_float(ut.get("rsi_14")), _to_float(ut.get("avg_tv_cr_20d"))

    # Industry results tailwind/headwind
    sec_txt = " ".join(str(x) for x in (m.get("Sector"), m.get("Sector Name"), m.get("Industry"), m.get("Industry Name"), snap.get("sector"), snap.get("industry")) if x).lower().strip()
    ind_kind: str | None = None
    if isinstance(industry_results, dict) and sec_txt:
        top_hit = match_industry_entry(sec_txt, industry_results.get("top") or [])
        weak_hit = None if top_hit else match_industry_entry(sec_txt, industry_results.get("weak") or [])
        if top_hit or weak_hit:
            hit, ind_kind = (top_hit, "top") if top_hit else (weak_hit, "weak")
            pat_v = _to_float(hit.get("pat_yoy_pct"))
            pat_s = f" PAT {pat_v:+.1f}%" if pat_v is not None else ""
            line = f"[industry_results] INDUSTRY: {hit.get('industry')}{pat_s} ({hit.get('pos', 0)}+/{hit.get('neg', 0)}-) [{'BULLISH' if ind_kind == 'top' else 'BEARISH'}]"
            _push(bulls if ind_kind == "top" else bears, used, 10 if ind_kind == "top" else 20, "industry_results", line)
    elif not industry_results:
        gaps.append("industry_results")

    # Discover risk alerts (critical governance first)
    risk_alerts = _collect_risk_alerts(b, discover_alerts, ticker, stock_name)
    for ra in risk_alerts[:2]:
        sev_tag = "CRITICAL_BEAR" if _CRITICAL_GOV_RE.search(ra) else "BEARISH"
        _push(bears, used, 1, "discover_alerts", f"[discover_alerts] GOVERNANCE: {_short(ra, 72)} [{sev_tag}]")

    # Shareholding & insider flows
    prom_chg, fii_chg = _extract_shareholding(b, snap)
    ins_buy, ins_sell = _insider_flags(b, snap)
    gi_buy, gi_sell = match_insider_stock(ticker, stock_name, group_insider)
    promoter_selling = bool((prom_chg is not None and prom_chg <= -0.5) or ins_sell or gi_sell)
    if prom_chg is not None:
        if prom_chg >= 0.5:
            _push(bulls, used, 15, "shareholding", f"[shareholding] PROMOTER_FLOW: {prom_chg:+.2f}pp QoQ [BULLISH]")
        elif prom_chg <= -0.5:
            _push(bears, used, 8, "shareholding", f"[shareholding] PROMOTER_FLOW: {prom_chg:+.2f}pp QoQ [BEARISH]")
    else:
        gaps.append("shareholding")
    if fii_chg is not None and fii_chg >= 0.5:
        _push(bulls, used, 35, "shareholding", f"[shareholding] FII_FLOW: {fii_chg:+.2f}pp QoQ [BULLISH]")
    if ins_buy:
        _push(bulls, used, 18, "insider_sast", "[insider_sast] PROMOTER_BUY: recent open-market acquisition [BULLISH]")
    if ins_sell:
        _push(bears, used, 7, "insider_sast", "[insider_sast] PROMOTER_DISPOSAL: recent promoter sell/disposal [BEARISH]")
    if gi_buy:
        _push(bulls, used, 22, "group_insider", "[group_insider] GROUP_INSIDER: promoter market buy [BULLISH]")
    if gi_sell:
        _push(bears, used, 9, "group_insider", "[group_insider] GROUP_INSIDER: promoter disposal [BEARISH]")

    # Consensus estimates & delivery accumulation
    cons = _extract_consensus(b, snap)
    cons_rating, cons_upside = str(cons.get("rating") or "").strip().upper(), _to_float(cons.get("upside_pct"))
    if cons:
        if cons_upside is not None and cons_upside >= 15.0:
            n_lbl = f" ({cons['analyst_count']} analysts)" if cons.get("analyst_count") else ""
            _push(bulls, used, 20, "consensus", f"[consensus] CONSENSUS: {cons_rating or 'TARGET'} upside {cons_upside:+.1f}%{n_lbl} [BULLISH]")
        elif cons_upside is not None and cons_upside <= 0.0:
            _push(bears, used, 15, "consensus", f"[consensus] CONSENSUS: {cons_rating or 'TARGET'} upside {cons_upside:+.1f}% [BEARISH]")
    else:
        gaps.append("consensus")

    deliv = b.get("delivery") if isinstance(b.get("delivery"), dict) else (snap.get("delivery") if isinstance(snap.get("delivery"), dict) else {})
    if deliv:
        deliv_pct, chg_pp = _to_float(deliv.get("latest_delivery_pct")), _to_float(deliv.get("delivery_chg_pp"))
        ref = _to_float(deliv.get("week_avg_delivery_pct") if deliv.get("week_avg_delivery_pct") is not None else deliv.get("avg_5d_delivery_pct"))
        if chg_pp is None and deliv_pct is not None and ref is not None:
            chg_pp = round(deliv_pct - ref, 1)
        if (chg_pp is not None and chg_pp >= 5.0) or bool(deliv.get("rising")):
            _push(bulls, used, 25, "delivery", f"[delivery] DELIVERY: {f'{deliv_pct:.1f}% ' if deliv_pct is not None else ''}{f'({chg_pp:+.1f}pp vs avg)' if chg_pp is not None else '(rising)'} [BULLISH]")
    else:
        gaps.append("delivery")

    # Screener DVM polarity (Trendlyne Valuation Score: <40 expensive, >=60 cheap)
    if dur is not None and (dur >= 70.0 or dur < 45.0):
        _push(bulls if dur >= 70.0 else bears, used, 30 if dur >= 70.0 else 25, "screener", f"[screener] DURABILITY: {dur:.1f} ({'strong' if dur >= 70.0 else 'weak'}) [{'BULLISH' if dur >= 70.0 else 'BEARISH'}]")
    if val is not None and (val >= 60.0 or val < 40.0):
        _push(bulls if val >= 60.0 else bears, used, 32 if val >= 60.0 else 22, "screener", f"[screener] VALUATION: {val:.1f} ({'cheap' if val >= 60.0 else 'expensive'}) [{'BULLISH' if val >= 60.0 else 'BEARISH'}]")
    if pat_yoy is not None and pat_yoy >= 20.0:
        _push(bulls, used, 28, "screener", f"[screener] PAT_YOY: {pat_yoy:+.1f}% [BULLISH]")

    # Upstox technicals, PIT velocities, global macro & red flags
    if ut:
        if rs1m is not None and rs1m >= 3.0 and (rsi is None or rsi < 72.0):
            _push(bulls, used, 34, "upstox", f"[upstox] MOMENTUM: RS1M {rs1m:+.1f}% [BULLISH]")
        if rsi is not None and rsi >= 72.0:
            _push(bears, used, 18, "upstox", f"[upstox] OVERBOUGHT: RSI {rsi:.1f} [BEARISH]")
        if avg_tv is not None and avg_tv < 2.0:
            _push(bears, used, 12, "upstox", f"[upstox] LIQUIDITY: 20d avg ₹{avg_tv:.2f} Cr/day [{'CRITICAL_BEAR' if avg_tv < 0.5 else 'BEARISH'}]")
    else:
        gaps.append("upstox_tech")

    deltas = (pit_velocities or {}).get("deltas") if isinstance(pit_velocities, dict) else {}
    if isinstance(deltas, dict) and deltas:
        for k, label in (("durability_delta", "Durability"), ("consensus_upside_delta", "ConsUpside"), ("momentum_delta", "Momentum")):
            dv = _to_float(deltas[k].get("delta") if isinstance(deltas.get(k), dict) else deltas.get(k))
            if dv is not None and abs(dv) >= 2.0:
                _push(bulls if dv > 0 else bears, used, 38 if dv > 0 else 28, "pit_velocity", f"[pit_velocity] {label}: {dv:+.1f} [{'BULLISH' if dv > 0 else 'BEARISH'}]")
    elif pit_velocities is None:
        gaps.append("pit_velocities")

    gm_stance = str(((global_macro or {}).get("backdrop") or {}).get("stance") or "").strip().upper()
    if gm_stance in ("TAILWIND", "HEADWIND"):
        _push(bulls if gm_stance == "TAILWIND" else bears, used, 40 if gm_stance == "TAILWIND" else 30, "global_macro", f"[global_macro] MACRO: {gm_stance} [{'BULLISH' if gm_stance == 'TAILWIND' else 'BEARISH'}]")

    for f in flags:
        code = str(f.get("code") or "").strip()
        if code:
            is_crit = str(f.get("severity") or "").lower() == "critical"
            _push(bears, used, 2 if is_crit else 16, "red_flag", f"[red_flag] {code}: {_short(f.get('detail') or code, 68)} [{'CRITICAL_BEAR' if is_crit else 'BEARISH'}]")

    if plan_anchor["target_price"] is None:
        gaps.append("target_price")

    # Explicit Python-detected conflicts (6 mandatory rules)
    conflicts: list[str] = []
    if cons_rating in ("STRONG BUY", "BUY") and cons_upside is not None and cons_upside <= 0.0:
        conflicts.append(f"CONFLICT: {cons_rating} consensus vs non-positive target upside ({cons_upside:+.1f}%).")
    if ind_kind == "top" and promoter_selling:
        conflicts.append("CONFLICT: Accelerating industry tailwind vs promoter selling/disposal.")
    if ((pat_yoy is not None and pat_yoy >= 20.0) or (dur is not None and dur >= 70.0)) and ("FALLING_KNIFE" in flag_codes or (rsi is not None and rsi >= 72.0) or quant_prior["broken_trend_cap"]):
        why = [w for w, cond in (("FALLING_KNIFE", "FALLING_KNIFE" in flag_codes), (f"RSI {rsi:.1f}" if rsi is not None else "", rsi is not None and rsi >= 72.0), ("broken_trend_cap", quant_prior["broken_trend_cap"])) if cond]
        conflicts.append(f"CONFLICT: Strong fundamentals vs weak/extended technicals ({', '.join(why)}).")
    if ((mom is not None and mom >= 60.0) or (rs1m is not None and rs1m >= 5.0)) and ((avg_tv is not None and avg_tv < 2.0) or "LOW_LIQUIDITY" in flag_codes):
        conflicts.append(f"CONFLICT: Strong momentum/RS vs low liquidity ({f'avg_tv ₹{avg_tv:.2f} Cr' if avg_tv is not None else 'LOW_LIQUIDITY flag'}).")
    if ((rev_yoy is not None and rev_yoy > 0.0) or (pat_yoy is not None and pat_yoy > 0.0)) and ("GOVERNANCE_RISK" in flag_codes or bool(risk_alerts)):
        conflicts.append("CONFLICT: Positive fundamental growth vs GOVERNANCE_RISK alert.")
    if corp_suspect:
        conflicts.append("CONFLICT: CORP_ACTION_SUSPECT price discontinuity present; levels suspended.")

    axes = {}
    sc = scorecard if isinstance(scorecard, dict) else {}
    sc_axes = sc.get("axes") if isinstance(sc.get("axes"), dict) else {}
    for k in ("quality", "valuation", "growth", "momentum", "money_flow", "narrative", "risk"):
        v = sc_axes.get(k)
        if isinstance(v, dict):
            v = v.get("score")
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            axes[k] = round(float(v), 1)
    lens_list = [str(x) for x in (lenses or []) if str(x).strip()][:4]
    out = {
        "ticker": ticker,
        "track": track,
        "quant_prior": quant_prior,
        "plan_anchor": plan_anchor,
        "bull_signals": [line for _, line in sorted(bulls, key=lambda x: x[0])][:6],
        "bear_signals": [line for _, line in sorted(bears, key=lambda x: x[0])][:6],
        "conflicts": conflicts,
        "data_gaps": list(dict.fromkeys(gaps)),
        "signals_used": sorted(used),
        "axes": axes,
        "lenses": lens_list,
        "evidence_confidence": str(sc.get("confidence") or ""),
        "evidence_coverage_pct": sc.get("overall_coverage_pct"),
    }
    val = b.get("valuation") if isinstance(b.get("valuation"), dict) else None
    if val and str(val.get("status") or "").upper() == "OK":
        out["valuation"] = {
            "status": val.get("status"),
            "verdict": val.get("verdict"),
            "confidence": val.get("confidence"),
            "method": val.get("method"),
            "expected_upside_pct": val.get("expected_upside_pct"),
            "expected_annualized_pct": val.get("expected_annualized_pct"),
            "reverse_implied_growth_pct": val.get("reverse_implied_growth_pct"),
            "base_growth_pct": val.get("base_growth_pct"),
            "growth_gap_pp": val.get("growth_gap_pp"),
            "peer_relative": val.get("peer_relative") or {},
            "coverage_pct": val.get("coverage_pct"),
            "missing": list(val.get("missing") or [])[:6],
            "warnings": [str(x) for x in (val.get("warnings") or [])][:2],
        }
        used.add("valuation")
        out["signals_used"] = sorted(used)
    forensic = b.get("forensics") if isinstance(b.get("forensics"), dict) else None
    if forensic and str(forensic.get("status") or "").upper() in ("OK", "PARTIAL"):
        out["forensics"] = {
            "status": forensic.get("status"),
            "coverage_pct": forensic.get("coverage_pct"),
            "has_critical": bool(forensic.get("has_critical")),
            "flags": [f for f in (forensic.get("flags") or []) if isinstance(f, dict)][:4],
            "positive_checks": [str(x) for x in (forensic.get("positive_checks") or [])][:4],
            "missing": list(forensic.get("missing") or [])[:6],
        }
        used.add("forensics")
        out["signals_used"] = sorted(used)
    return out


def format_signal_card_prompt(card: dict[str, Any]) -> str:
    """Render a Signal Card using a U-shaped primacy/recency layout."""
    qp, pa = card.get("quant_prior") or {}, card.get("plan_anchor") or {}
    stop = f"₹{pa['invalidation_price']}" if pa.get("invalidation_price") is not None else "n/a"
    tgt = f"₹{pa['target_price']}" if pa.get("target_price") is not None else "n/a"
    rr = f"{pa['rr_ratio']:.2f}x" if isinstance(pa.get("rr_ratio"), (int, float)) else "n/a"
    entry = str(pa.get("entry_zone") or "n/a")
    lines = [
        f"STOCK_ID: {card.get('ticker', 'UNKNOWN')} | TRACK: {card.get('track', 'long_term')} | "
        f"QUANT_PRIOR: {qp.get('score', 0)}/10 ({qp.get('action', 'VERIFY_GAP')}, cov {qp.get('coverage_pct', 0):.0f}%) | "
        f"ENTRY: {entry} | STOP/TARGET/R:R: {stop}/{tgt}/{rr}",
    ]
    card_axes = card.get("axes") if isinstance(card.get("axes"), dict) else {}
    card_lenses = card.get("lenses") if isinstance(card.get("lenses"), list) else []
    if card_axes or card_lenses:
        ax_txt = " ".join(
            f"{label}{card_axes[key]:.0f}"
            for label, key in (("Q", "quality"), ("V", "valuation"), ("G", "growth"), ("M", "momentum"), ("F", "money_flow"), ("N", "narrative"), ("R", "risk"))
            if isinstance(card_axes.get(key), (int, float))
        )
        conf = str(card.get("evidence_confidence") or "")
        cov = card.get("evidence_coverage_pct")
        cov_txt = f", cov {cov:.0f}%" if isinstance(cov, (int, float)) else ""
        lines.append(
            f"AXES: {ax_txt or 'n/a'} ({conf or 'LOW'}{cov_txt}) | LENSES: {', '.join(card_lenses) or 'none'}"
        )
    val = card.get("valuation") if isinstance(card.get("valuation"), dict) else None
    if val:
        peer = val.get("peer_relative") if isinstance(val.get("peer_relative"), dict) else {}
        up = val.get("expected_upside_pct")
        up_txt = f"{up:+.1f}%" if isinstance(up, (int, float)) else "n/a"
        gap = val.get("growth_gap_pp")
        gap_txt = f"{gap:+.1f}pp" if isinstance(gap, (int, float)) else "n/a"
        disc = peer.get("pe_discount_pct")
        disc_txt = f"{disc:+.1f}%" if isinstance(disc, (int, float)) else "n/a"
        miss_txt = ",".join(val.get("missing") or []) or "none"
        warn_txt = (val.get("warnings") or [""])[0][:120] if val.get("warnings") else ""
        lines.append(
            f"VALUATION: status={val.get('status', '?')} verdict={val.get('verdict', '?')} "
            f"expected_upside={up_txt} growth_vs_implied={gap_txt} peer_PE_discount={disc_txt} "
            f"confidence={val.get('confidence', '?')} cov={val.get('coverage_pct', 0)}% "
            f"method={val.get('method', '?')} missing={miss_txt}"
            + (f" caveat={warn_txt}" if warn_txt else "")
            + " source=[valuation]"
        )
    forensic = card.get("forensics") if isinstance(card.get("forensics"), dict) else None
    if forensic:
        fl = ", ".join(f"{f.get('code')}({f.get('severity')})" for f in (forensic.get("flags") or []) if isinstance(f, dict)) or "none"
        pos = "; ".join(forensic.get("positive_checks") or [])[:180] or "none"
        fmiss = ",".join(forensic.get("missing") or []) or "none"
        lines.append(
            f"FORENSICS: status={forensic.get('status', '?')} cov={forensic.get('coverage_pct', 0)}% "
            f"critical={bool(forensic.get('has_critical'))} flags={fl} positives={pos} "
            f"missing={fmiss} source=[forensics]"
        )
    lines += [
        "BULL:",
        *(f"  - {s}" for s in (card.get("bull_signals") or ["none"])),
        "BEAR:",
        *(f"  - {s}" for s in (card.get("bear_signals") or ["none"])),
        "CONFLICTS:",
        *(f"  - {c}" for c in (card.get("conflicts") or ["none"])),
        f"GAPS: {', '.join(card.get('data_gaps') or []) or 'none'}",
    ]
    return "\n".join(lines)
