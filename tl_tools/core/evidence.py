"""Scan-wide Evidence Lake stored in data/journal.db (tables evidence_runs, candidate_evidence).

Normalizes already-fetched scan state into one canonical record per candidate ticker:
flat snake_case features + flags + bounded catalysts/events + provenance + missing list.
Zero extra Trendlyne pages, zero LLM tokens; PITStore remains separate for time-series.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import datetime
from pathlib import Path
from typing import Any

import config
from tl_tools.core.db import open_db, open_db_ro

DEFAULT_EVIDENCE_DB = config.DATA_DIR / "journal.db"
SCHEMA_VERSION = 1
MAX_EVIDENCE_CHARS = 8192


def _norm_key(k: Any) -> str:
    return re.sub(r"\s+", " ", str(k).strip()).lower()


def _num(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        f = float(val)
        return f if math.isfinite(f) else None
    s = str(val).replace(",", "").replace("%", "").replace("₹", "").strip()
    if not s or s in ("-", "--", "NA", "N/A", "None", "null"):
        return None
    try:
        f = float(s)
    except ValueError:
        return None
    return f if math.isfinite(f) else None


def _pick(row: dict[str, Any], *aliases: str) -> float | None:
    norm = {_norm_key(k): v for k, v in (row or {}).items() if isinstance(k, str)}
    for a in aliases:
        v = _num(norm.get(_norm_key(a)))
        if v is not None:
            return v
    return None


def _text(row: dict[str, Any], *aliases: str) -> str:
    norm = {_norm_key(k): v for k, v in (row or {}).items() if isinstance(k, str)}
    for a in aliases:
        v = norm.get(_norm_key(a))
        if v not in (None, ""):
            return str(v).strip()
    return ""


def _ticker(row: dict[str, Any]) -> str:
    return str(row.get("ticker") or row.get("NSE Code") or row.get("nse_code") or "").strip().upper()


def _compact_context(state_like: dict[str, Any]) -> dict[str, Any]:
    pulse = state_like.get("market_pulse") or {}
    if not isinstance(pulse, dict):
        pulse = {}
    macro = pulse.get("global_macro") if isinstance(pulse.get("global_macro"), dict) else state_like.get("global_macro")
    out: dict[str, Any] = {}
    reg = state_like.get("market_regime") or {}
    if isinstance(reg, dict) and reg:
        out["regime"] = {k: reg.get(k) for k in ("stance", "sub_regime", "score", "tape_1d", "structural_trend", "india_vix", "mmi_value") if reg.get(k) is not None}
    if isinstance(macro, dict) and macro:
        bd = macro.get("backdrop") if isinstance(macro.get("backdrop"), dict) else macro
        out["global_macro"] = {k: bd.get(k) for k in ("stance", "score") if bd.get(k) is not None}
    rot = pulse.get("sector_rotation") or []
    if isinstance(rot, list) and rot:
        out["sector_rotation"] = [
            {k: s.get(k) for k in ("sector", "ret_1m_pct", "pct_vs_dma50") if s.get(k) is not None}
            for s in rot[:5] if isinstance(s, dict)
        ]
    me = state_like.get("market_events") or {}
    if isinstance(me, dict):
        oi = me.get("participants_oi")
        if isinstance(oi, dict):
            out["participants_oi"] = {k: oi.get(k) for k in ("fii_net_index", "pro_net_index", "retail_net_index", "signal") if oi.get(k) is not None}
    return out


def _extract_features(row: dict[str, Any], snapshot: dict[str, Any] | None, context: dict[str, Any] | None) -> dict[str, Any]:
    r = dict(row or {})
    snap = snapshot if isinstance(snapshot, dict) else {}
    ctx = context if isinstance(context, dict) else {}
    f: dict[str, Any] = {}

    aliases = {
        "durability": ("Durability Score", "Trendlyne Durability Score"),
        "valuation_score": ("Valuation Score", "Trendlyne Valuation Score"),
        "momentum_score": ("Momentum Score", "Trendlyne Momentum Score"),
        "pe_ttm": ("PE TTM", "PE TTM Price to Earnings"),
        "pe_3y": ("PE 3Yr Average",),
        "pe_5y": ("PE 5Yr Average",),
        "pe_10y": ("PE 10Yr Average",),
        "industry_pe": ("Industry PE TTM", "Industry PE"),
        "pb": ("PB TTM", "P/B TTM", "Price to Book"),
        "roe": ("ROE Annual %", "ROE Ann %", "ROE Ann  %"),
        "roce": ("ROCE Annual %", "ROCE Ann %", "ROCE Ann  %"),
        "debt_equity": ("Debt/Equity", "Debt to Equity", "Total Debt to Total Equity Annual"),
        "piotroski": ("Piotroski Score",),
        "pat_qtr_yoy": ("PAT YoY Gr  Qtr%", "PAT YoY Gr Qtr%", "Net Profit Qtr Growth YoY %", "Net Profit YoY Growth %"),
        "pat_fy_yoy": ("Net Profit Annual YoY Growth %", "Net Profit YoY Growth %", "PAT YoY Gr FY%"),
        "rev_yoy": ("Revenue YoY Growth %", "Revenue Growth Annual YoY %", "Rev Growth Ann YoY %", "Rev YoY Gr Qtr%", "Revenue Growth Qtr YoY %"),
        "rev_qtr_yoy": ("Rev YoY Gr Qtr%", "Revenue Growth Qtr YoY %"),
        "opm": ("Operating Profit Margin Annual %", "OPM %"),
        "opm_change": ("Operating Profit Qtr Margin% YoY Change", "Operating Profit Qtr Margin % YoY Change"),
        "ocf_yoy": ("Operating Cash Flow YoY Growth %", "OCF YoY Growth %"),
        "promoter_pledge": ("Prom Pledge Qtr%", "Promoter Pledge %", "Pledge %"),
        "market_cap": ("Market Cap", "Market Capitalization"),
        "ltp": ("LTP", "Current Price", "CMP"),
        "div_yield": ("Dividend yield 1yr %", "Dividend Yield %"),
        "mf_holding_change_3m": ("MF holding change 3Month%", "MF Holding Change 3M%"),
        "fii_holding_change_3m": ("FII holding change 3Month%", "FII Holding Change 3M%"),
        "volume_shock": ("Day volume multiple of week",),
        "industry_pat_yoy": ("Industry Net Profit Growth Qtr YoY %", "Industry PAT Growth Qtr%"),
        "industry_roe": ("Industry ROE", "Industry Return on Equity ROE"),
    }
    for key, al in aliases.items():
        val = _pick(r, *al)
        if val is not None:
            f[key] = val

    # Snapshot technicals
    ut = snap.get("upstox_tech") if isinstance(snap.get("upstox_tech"), dict) else snap.get("upstox") if isinstance(snap.get("upstox"), dict) else {}
    tech_map = {
        "ltp": "ltp",
        "rs_1m": "rs_vs_nifty_1m",
        "rs_3m": "rs_vs_nifty_3m",
        "pct_dma20": "pct_vs_dma20",
        "pct_dma50": "pct_vs_dma50",
        "pct_dma200": "pct_vs_dma200",
        "ret_1w": "ret_1w_pct",
        "ret_1m": "ret_1m_pct",
        "ret_3m": "ret_3m_pct",
        "rsi_14": "rsi_14",
        "macd": "macd",
        "macd_signal": "macd_signal",
        "vol_ratio_20d": "vol_ratio_20d",
        "avg_tv_cr_20d": "avg_tv_cr_20d",
        "atr_14_pct": "atr_14_pct",
        "swing_low_20d": "swing_low_20d",
        "swing_high_20d": "swing_high_20d",
        "max_gap_down_20d_pct": "max_gap_down_20d_pct",
        "high_52w": "high_52w",
        "low_52w": "low_52w",
        "fall_from_52w_pct": "fall_from_52w_pct",
    }
    for out_k, src_k in tech_map.items():
        val = _num(ut.get(src_k)) if isinstance(ut, dict) else None
        if val is not None:
            f[out_k] = val
    if isinstance(ut, dict):
        for k in ("corp_action_suspect", "corp_action_status", "corp_action_verified", "swing_signal", "volume_partial", "as_of"):
            if ut.get(k) not in (None, ""):
                f[k] = ut.get(k)
    for src_k, out_k in (("rs_vs_nifty_1m", "rs_1m"), ("rs_vs_nifty_3m", "rs_3m")):
        if out_k not in f and snap.get(src_k) is not None:
            v = _num(snap.get(src_k))
            if v is not None:
                f[out_k] = v
    if "fall_from_52w_pct" not in f and f.get("high_52w") and f.get("ltp"):
        try:
            f["fall_from_52w_pct"] = round(max(0.0, (float(f["high_52w"]) - float(f["ltp"])) / float(f["high_52w"]) * 100.0), 2)
        except Exception:
            pass
    if f.get("high_52w") is None and f.get("fall_from_52w_pct") is None:
        ff = _pick(r, "Fall from 52W High %")
        if ff is not None:
            f["fall_from_52w_pct"] = ff

    # Delivery
    deliv = snap.get("delivery") if isinstance(snap.get("delivery"), dict) else {}
    if deliv:
        chg = _num(deliv.get("delivery_chg_pp"))
        if chg is None:
            latest = _num(deliv.get("latest_delivery_pct") or deliv.get("delivery_pct"))
            avg = _num(deliv.get("week_avg_delivery_pct") or deliv.get("avg_5d_delivery_pct"))
            if latest is not None and avg is not None:
                chg = round(latest - avg, 2)
        if chg is not None:
            f["delivery_chg_pp"] = chg
        dp = _num(deliv.get("latest_delivery_pct") or deliv.get("delivery_pct"))
        if dp is not None:
            f["delivery_pct"] = dp
        if deliv.get("rising") is not None:
            f["delivery_rising"] = bool(deliv.get("rising"))
        if deliv.get("up_day") is not None:
            f["delivery_up_day"] = bool(deliv.get("up_day"))

    # Valuation zone (from buy/sell-zone section enrichment; additive, honest)
    vz = str(snap.get("valuation_zone") or "").strip()
    if vz:
        f["valuation_zone"] = vz[:180]
        if re.search(r"\b(sell|avoid|overvalued|expiry)\b", vz, re.I) and not re.search(r"\b(buy|undervalued|accumulate)\b", vz, re.I):
            f["in_buy_zone"] = 0.0
        elif re.search(r"\b(buy|undervalued|accumulate)\b", vz, re.I):
            f["in_buy_zone"] = 1.0

    # Shareholding / insider / consensus / sections
    sh = snap.get("shareholding") if isinstance(snap.get("shareholding"), dict) else {}
    if sh:
        qoq = sh.get("qoq_change_pct") if isinstance(sh.get("qoq_change_pct"), dict) else {}
        for out_k, keys in (("promoter_qoq", ("promoter_qoq_change",)), ("fii_qoq", ("fii_qoq_change",)), ("mf_qoq", ("mf_qoq_change",)), ("dii_qoq", ("dii_qoq_change",))):
            val = _num(sh.get(keys[0]))
            if val is None and out_k[:-2] in qoq:
                val = _num(qoq.get(out_k[:-2]))
            if val is not None:
                f[out_k] = val
        for out_k, src in (("promoter_pct", "promoter_pct"), ("promoter_pledge", "promoter_pledge_pct"), ("fii_pct", "fii_pct"), ("mf_pct", "mf_pct")):
            val = _num(sh.get(src))
            if val is not None and f.get(out_k) is None:
                f[out_k] = val
        if sh.get("as_of") and "shareholding_as_of" not in f:
            f["shareholding_as_of"] = str(sh.get("as_of"))[:10]

    con = snap.get("consensus") if isinstance(snap.get("consensus"), dict) else {}
    if not con and isinstance(snap.get("consensus_metrics"), dict):
        con = snap.get("consensus_metrics") or {}
    if con:
        for out_k, keys in (("consensus_upside_pct", ("upside_pct",)), ("consensus_target", ("target_price",)), ("consensus_analysts", ("analyst_count",)), ("consensus_rating", ("rating",))):
            v = con.get(keys[0])
            if out_k.endswith("_pct") or out_k.endswith("_target") or out_k.endswith("_analysts"):
                num = _num(v)
                if num is not None:
                    f[out_k] = num
            elif v not in (None, ""):
                f[out_k] = str(v)

    ins = snap.get("insider_sast") if isinstance(snap.get("insider_sast"), dict) else {}
    if ins:
        buys = _num(ins.get("promoter_open_mkt_buys") or ins.get("promoter_buys"))
        sells = _num(ins.get("promoter_disposals"))
        if buys is not None:
            f["insider_buy_count"] = buys
        if sells is not None:
            f["insider_sell_count"] = sells
        if ins.get("signal") and "insider_signal" not in f:
            f["insider_signal"] = str(ins.get("signal"))

    deals = snap.get("deals") if isinstance(snap.get("deals"), dict) else {}
    if deals:
        item_list = deals.get("items") if isinstance(deals.get("items"), list) else []
        b = s = 0
        for it in item_list:
            if not isinstance(it, dict):
                continue
            side = str(it.get("side") or it.get("action") or "").lower()
            if "buy" in side:
                b += 1
            elif "sell" in side:
                s += 1
        if item_list:
            f["deals_buy_count"] = float(b)
            f["deals_sell_count"] = float(s)

    fin = snap.get("financials") if isinstance(snap.get("financials"), dict) else {}
    fin_yoy = snap.get("financials_yoy") if isinstance(snap.get("financials_yoy"), dict) else {}
    for src in (fin, fin_yoy):
        for out_k, keys in (("rev_yoy", ("revenue_yoy_pct",)), ("pat_fy_yoy", ("pat_yoy_pct",)), ("rev_qtr_yoy", ("revenue_qtr_yoy_pct",))):
            if out_k not in f:
                v = _num(src.get(keys[0]))
                if v is not None:
                    f[out_k] = v

    # Narrative/catalyst counts (explicit fetched-vs-zero distinction)
    cat_count = 0
    risk_count = 0
    cat_events: list[dict[str, Any]] = []
    feeds_fetched = False
    text_blobs: list[tuple[str, str]] = []
    for key in ("discover_alert", "broker_action_alert", "filings_summary", "top_pdf_excerpt", "concall_highlights"):
        val = snap.get(key) or r.get(key)
        if val:
            feeds_fetched = True
            txt = val if isinstance(val, str) else json.dumps(val, ensure_ascii=False)
            text_blobs.append((key, txt[:240]))
    matched = snap.get("matched_events") or r.get("matched_events") or ctx.get("matched_events")
    if isinstance(matched, list):
        feeds_fetched = bool(matched) or feeds_fetched
        for ev in matched[:8]:
            if isinstance(ev, dict):
                pol = str(ev.get("polarity") or ev.get("kind") or "").lower()
                head = str(ev.get("headline") or ev.get("title") or ev.get("text") or "").strip()
                if not head:
                    continue
                if "risk" in pol or "negative" in pol:
                    risk_count += 1
                elif pol:
                    cat_count += 1
                cat_events.append({"kind": "risk" if ("risk" in pol or "negative" in pol) else "catalyst", "headline": head[:140], "source": str(ev.get("source") or "market_events")[:40], "date": str(ev.get("date") or ev.get("event_date") or "")[:10]})
            elif isinstance(ev, str) and ev.strip():
                cat_events.append({"kind": "event", "headline": ev.strip()[:140], "source": "market_events", "date": ""})
    alerts_raw = ctx.get("discover_alerts")
    if isinstance(alerts_raw, dict):
        alerts_list = alerts_raw.get("catalysts") if isinstance(alerts_raw.get("catalysts"), list) else alerts_raw.get("items") if isinstance(alerts_raw.get("items"), list) else []
    elif isinstance(alerts_raw, list):
        alerts_list = alerts_raw
    else:
        alerts_list = []
    if alerts_list:
        feeds_fetched = True
        for it in alerts_list[:8]:
            if isinstance(it, str) and it.strip():
                cat_count += 1
                cat_events.append({"kind": "catalyst", "headline": it.strip()[:140], "source": "discover_alerts", "date": ""})
            elif isinstance(it, dict) and str(it.get("stock") or "").strip().upper() in ("", str(snap.get("ticker") or r.get("ticker") or "").upper()):
                head = str(it.get("headline") or it.get("detail") or it.get("text") or "").strip()
                if head:
                    cat_count += 1
                    cat_events.append({"kind": "catalyst", "headline": head[:140], "source": "discover_alerts", "date": str(it.get("date") or "")[:10]})
    if isinstance(snap.get("broker_actions"), list):
        feeds_fetched = bool(snap["broker_actions"]) or feeds_fetched
        up = down = 0
        for it in snap["broker_actions"]:
            act = str(it.get("action") or it.get("rating") or it.get("headline") or it.get("call") or "").lower() if isinstance(it, dict) else str(it).lower()
            if "upgrade" in act or "buy" in act or "outperform" in act:
                up += 1
            elif "downgrade" in act or "sell" in act or "underperform" in act:
                down += 1
        if up:
            f["broker_upgrades"] = float(up)
        if down:
            f["broker_downgrades"] = float(down)
        if up or down:
            cat_count += up
            risk_count += down
    if feeds_fetched:
        f["catalyst_count"] = float(cat_count)
        f["catalyst_risk_count"] = float(risk_count)
        f["catalyst_feeds_fetched"] = True
    # textual alerts heuristic polarity
    for key, txt in text_blobs:
        low = txt.lower()
        if any(w in low for w in ("order win", "bagged", "awarded", "contract", "capex", "approval", "usfda", "upgrade", "acquisition")):
            cat_count += 1
            cat_events.append({"kind": "catalyst", "headline": txt[:140], "source": key, "date": ""})
        if any(w in low for w in ("resignation", "warning letter", "sebi", "fraud", "downgrade", "default", "penalty", "show cause")):
            risk_count += 1
            cat_events.append({"kind": "risk", "headline": txt[:140], "source": key, "date": ""})
    if cat_events:
        f["catalyst_count"] = float(max(cat_count, len([e for e in cat_events if e.get("kind") != "risk"])))
        f["catalyst_risk_count"] = float(max(risk_count, len([e for e in cat_events if e.get("kind") == "risk"])))
        f["catalyst_feeds_fetched"] = True
    # disclosure quality: filings/concall present
    if snap.get("filings_summary") or snap.get("top_pdf_excerpt") or snap.get("concall_highlights"):
        f["disclosure_quality"] = 1.0

    # Upcoming events
    ue = ctx.get("upcoming_events") if isinstance(ctx.get("upcoming_events"), list) else []
    if ue:
        days = [_num(x.get("days_away")) for x in ue if isinstance(x, dict)]
        days = [d for d in days if d is not None]
        if days:
            f["days_to_next_event"] = min(days)
            f["binary_event_near"] = any(bool(x.get("is_binary")) and (_num(x.get("days_away")) or 99) <= 7 for x in ue if isinstance(x, dict))

    # BFSI + surveillance from context/gates
    sec_txt = " ".join(str(x) for x in (r.get("Sector"), r.get("Sector Name"), r.get("Industry"), snap.get("sector"), snap.get("industry")) if x).lower()
    if re.search(r"\b(bank|banking|nbfc|financial services|insurance|broking|housing finance|amc|asset management|microfinance)\b", sec_txt):
        f["is_bfsi"] = 1
    surf = ctx.get("surveillance") if isinstance(ctx.get("surveillance"), dict) else {}
    if surf.get("is_surveillance") is not None:
        f["surveillance"] = bool(surf.get("is_surveillance"))
    if isinstance(ctx.get("gate_info"), dict) and "ASM_GSM_SURVEILLANCE" in (ctx["gate_info"].get("gate_reasons") or []):
        f["surveillance"] = True

    # Normalize booleans in features for JSON cleanliness
    clean_f: dict[str, Any] = {}
    for k, v in f.items():
        if v is None:
            continue
        if isinstance(v, float) and not math.isfinite(v):
            continue
        if isinstance(v, (int, float, str, bool)):
            clean_f[k] = v
    return clean_f


def normalize_candidate_evidence(
    row: dict[str, Any],
    snapshot: dict[str, Any] | None = None,
    *,
    context: dict[str, Any] | None = None,
    gate_info: dict[str, Any] | None = None,
    lens_info: dict[str, Any] | None = None,
    score_axes: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build canonical evidence record for one ticker (bounded, source-honest)."""
    r = dict(row or {})
    snap = snapshot if isinstance(snapshot, dict) else {}
    ctx = dict(context or {})
    if gate_info is not None:
        ctx["gate_info"] = gate_info
    tk = _ticker(r) or str(snap.get("ticker") or "").strip().upper()
    stock_name = str(r.get("Stock") or r.get("stock_name") or snap.get("stock_name") or "").strip()[:120]
    sector = str(r.get("Sector") or r.get("Sector Name") or snap.get("sector") or "").strip().upper()[:80]
    industry = str(r.get("Industry") or r.get("Industry Name") or snap.get("industry") or "").strip().upper()[:80]
    exchange_flag = "BSE_ONLY" if _text(r, "exchange_flag") == "BSE_ONLY" or (not str(r.get("NSE Code") or "").strip() and str(r.get("BSE Code") or "").strip()) else str(r.get("exchange_flag") or "")
    feats = _extract_features(r, snap, ctx)
    flags = snap.get("red_flags") if isinstance(snap.get("red_flags"), list) else (ctx.get("red_flags") if isinstance(ctx.get("red_flags"), list) else [])
    flags_norm = [{"code": str(f.get("code")), "severity": str(f.get("severity") or "warning")} for f in flags if isinstance(f, dict) and f.get("code")][:12]
    sources = list(dict.fromkeys([str(s) for s in (ctx.get("sources") or []) if str(s).strip()]))
    for src in ("screener", "snapshot", "upstox", "delivery", "shareholding", "consensus", "insider_sast", "filings", "market_events", "pit_velocity"):
        present = False
        if src == "screener" and r:
            present = True
        elif src == "snapshot" and snap:
            present = True
        elif src == "upstox" and isinstance(snap.get("upstox_tech"), dict):
            present = True
        elif src == "delivery" and isinstance(snap.get("delivery"), dict) and snap.get("delivery"):
            present = True
        elif src == "shareholding" and isinstance(snap.get("shareholding"), dict) and snap.get("shareholding"):
            present = True
        elif src == "consensus" and (isinstance(snap.get("consensus"), dict) and snap.get("consensus") or snap.get("consensus_metrics")):
            present = True
        elif src == "insider_sast" and isinstance(snap.get("insider_sast"), dict) and snap.get("insider_sast"):
            present = True
        elif src == "filings" and (snap.get("filings_summary") or snap.get("top_pdf_excerpt")):
            present = True
        elif src == "market_events" and (snap.get("matched_events") or r.get("matched_events")):
            present = True
        elif src == "pit_velocity" and isinstance(snap.get("pit_velocities"), dict):
            present = True
        if present and src not in sources:
            sources.append(src)
    # missing checklist (bounded, honest)
    missing: list[str] = []
    if not snap:
        missing.append("snapshot")
    else:
        for label, key in (("financials", "financials"), ("delivery", "delivery"), ("consensus", "consensus"), ("shareholding", "shareholding"), ("insider_sast", "insider_sast")):
            if not snap.get(key):
                missing.append(label)
        if not snap.get("upstox_tech"):
            missing.append("upstox_tech")
    # catalysts bounded
    catalysts: list[dict[str, Any]] = []
    for key in ("discover_alert", "broker_action_alert", "top_pdf_excerpt", "concall_highlights"):
        val = snap.get(key)
        if val:
            catalysts.append({"kind": "catalyst" if key in ("broker_action_alert", "top_pdf_excerpt", "concall_highlights") else "alert", "source": key, "headline": str(val)[:140]})
    for it in (ctx.get("catalysts") or [])[:6]:
        if isinstance(it, dict) and it.get("headline"):
            catalysts.append({"kind": str(it.get("kind") or "catalyst"), "source": str(it.get("source") or "context"), "headline": str(it.get("headline"))[:140], "date": str(it.get("date") or "")[:10]})
        elif isinstance(it, str) and it.strip():
            catalysts.append({"kind": "catalyst", "source": "context", "headline": it.strip()[:140]})
    catalysts = catalysts[:6]
    ev_events: list[dict[str, Any]] = []
    if isinstance(ctx.get("upcoming_events"), list):
        for ev in ctx["upcoming_events"][:5]:
            if isinstance(ev, dict):
                ev_events.append({k: ev.get(k) for k in ("date", "purpose", "days_away", "is_binary") if ev.get(k) is not None})
    # removable payload key; compute hash after bounding
    record: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "ticker": tk,
        "stock_name": stock_name,
        "sector": sector,
        "industry": industry,
        "features": feats,
        "flags": flags_norm,
        "catalysts": catalysts,
        "events": ev_events,
        "sources": sources[:20],
        "missing": missing[:10],
        "gates": {
            "eligible": bool((gate_info or {}).get("eligible", True)) if isinstance(gate_info, dict) else True,
            "reasons": list((gate_info or {}).get("gate_reasons") or []) if isinstance(gate_info, dict) else [],
        },
        "lenses": lens_info or {},
        "axes": score_axes or {},
    }
    # provenance kept separately in row fields by store; record bounded <= MAX_EVIDENCE_CHARS
    return record


def _bounded_json(obj: dict[str, Any]) -> tuple[str, str]:
    data = obj
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if len(raw) > MAX_EVIDENCE_CHARS:
        # trim biggest optional lists progressively
        data = dict(data)
        data["catalysts"] = list(data.get("catalysts") or [])[:2]
        data["events"] = list(data.get("events") or [])[:2]
        data["missing"] = list(data.get("missing") or [])[:6]
        data["sources"] = list(data.get("sources") or [])[:10]
        raw = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if len(raw) > MAX_EVIDENCE_CHARS:
        data = dict(data)
        data["catalysts"] = []
        data["events"] = []
        data["flags"] = []
        raw = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if len(raw) > MAX_EVIDENCE_CHARS:
        raw = raw[: MAX_EVIDENCE_CHARS - 20] + "…\"}"
        # ensure still valid-ish JSON: fall back to minimal valid structure
        raw = json.dumps({"schema_version": SCHEMA_VERSION, "ticker": obj.get("ticker", ""), "truncated": True}, ensure_ascii=False, separators=(",", ":"))
    chash = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
    return raw, chash


class EvidenceStore:
    """SQLite Evidence Lake in data/journal.db (additive tables)."""

    def __init__(self, db_path: Path | str | None = None, *, ensure_schema: bool = True) -> None:
        self.db_path = Path(db_path) if db_path is not None else DEFAULT_EVIDENCE_DB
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
                CREATE TABLE IF NOT EXISTS evidence_runs (
                    scan_id TEXT PRIMARY KEY,
                    scan_date TEXT NOT NULL,
                    knowledge_time TEXT NOT NULL,
                    screener TEXT DEFAULT '',
                    attempt INTEGER DEFAULT 0,
                    regime TEXT DEFAULT '',
                    sub_regime TEXT DEFAULT '',
                    universe_size INTEGER DEFAULT 0,
                    eligible_count INTEGER DEFAULT 0,
                    excluded_count INTEGER DEFAULT 0,
                    union_size INTEGER DEFAULT 0,
                    lens_counts_json TEXT DEFAULT '{}',
                    gate_counts_json TEXT DEFAULT '{}',
                    context_json TEXT DEFAULT '{}',
                    schema_version INTEGER DEFAULT 1,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS candidate_evidence (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scan_id TEXT NOT NULL,
                    scan_date TEXT NOT NULL,
                    ticker TEXT NOT NULL,
                    stock_name TEXT DEFAULT '',
                    sector TEXT DEFAULT '',
                    industry TEXT DEFAULT '',
                    exchange_flag TEXT DEFAULT '',
                    eligible INTEGER DEFAULT 1,
                    gate_reasons_json TEXT DEFAULT '[]',
                    lenses_json TEXT DEFAULT '[]',
                    lens_membership TEXT DEFAULT '',
                    axes_json TEXT DEFAULT '{}',
                    confidence TEXT DEFAULT 'LOW',
                    coverage_pct REAL DEFAULT 0.0,
                    rank_score REAL,
                    red_flags_json TEXT DEFAULT '[]',
                    missing_json TEXT DEFAULT '[]',
                    evidence_json TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    valid_time TEXT NOT NULL,
                    knowledge_time TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(scan_id, ticker, valid_time, content_hash)
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_ev_scan ON candidate_evidence(scan_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_ev_ticker ON candidate_evidence(ticker, valid_time, knowledge_time)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_ev_lens ON candidate_evidence(lens_membership)")
            conn.commit()

    def replace_scan(self, scan_id: str, run: dict[str, Any], candidates: list[dict[str, Any]]) -> dict[str, int]:
        sid = str(scan_id or "").strip()
        if not sid:
            raise ValueError("scan_id required")
        now = str(run.get("updated_at") or run.get("knowledge_time") or datetime.now().isoformat(timespec="seconds"))
        kt = str(run.get("knowledge_time") or now)
        scan_date = str(run.get("scan_date") or kt[:10])
        inserted = 0
        with self._connect() as conn:
            conn.execute("DELETE FROM candidate_evidence WHERE scan_id = ?", (sid,))
            conn.execute(
                """
                INSERT OR REPLACE INTO evidence_runs (
                    scan_id, scan_date, knowledge_time, screener, attempt, regime, sub_regime,
                    universe_size, eligible_count, excluded_count, union_size,
                    lens_counts_json, gate_counts_json, context_json, schema_version, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sid, scan_date, kt, str(run.get("screener") or ""), int(run.get("attempt") or 0),
                    str(run.get("regime") or ""), str(run.get("sub_regime") or ""),
                    int(run.get("universe_size") or len(candidates)),
                    int(run.get("eligible_count") or len(candidates)),
                    int(run.get("excluded_count") or 0),
                    int(run.get("union_size") or len(candidates)),
                    json.dumps(run.get("lens_counts") or {}, ensure_ascii=False),
                    json.dumps(run.get("gate_counts") or {}, ensure_ascii=False),
                    json.dumps(run.get("context") or {}, ensure_ascii=False)[:2000],
                    1, now,
                ),
            )
            for c in candidates or []:
                if not isinstance(c, dict):
                    continue
                evidence = c.get("evidence") if isinstance(c.get("evidence"), dict) else {}
                raw, chash = _bounded_json(evidence)
                tk = str(c.get("ticker") or evidence.get("ticker") or "").strip().upper()
                if not tk:
                    continue
                vt = str(c.get("valid_time") or scan_date)
                conn.execute(
                    """
                    INSERT OR IGNORE INTO candidate_evidence (
                        scan_id, scan_date, ticker, stock_name, sector, industry, exchange_flag,
                        eligible, gate_reasons_json, lenses_json, lens_membership, axes_json,
                        confidence, coverage_pct, rank_score, red_flags_json, missing_json,
                        evidence_json, content_hash, valid_time, knowledge_time, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        sid, scan_date, tk,
                        str(c.get("stock_name") or evidence.get("stock_name") or ""),
                        str(c.get("sector") or evidence.get("sector") or ""),
                        str(c.get("industry") or evidence.get("industry") or ""),
                        str(c.get("exchange_flag") or ""),
                        1 if c.get("eligible", True) else 0,
                        json.dumps(c.get("gate_reasons") or [], ensure_ascii=False),
                        json.dumps(c.get("lenses") or [], ensure_ascii=False),
                        ",".join(sorted(str(x) for x in (c.get("lens_membership") or []))),
                        json.dumps(c.get("axes") or {}, ensure_ascii=False),
                        str(c.get("confidence") or "LOW"),
                        float(c.get("coverage_pct") or 0.0),
                        c.get("rank_score"),
                        json.dumps(c.get("red_flags") or [], ensure_ascii=False),
                        json.dumps(c.get("missing") or [], ensure_ascii=False),
                        raw, chash, vt, kt, now,
                    ),
                )
                inserted += 1
            conn.commit()
        return {"runs_upserted": 1, "candidates_inserted": inserted}

    def get_scan(self, scan_id: str) -> dict[str, Any] | None:
        if not self.db_path.is_file():
            return None
        try:
            with self._connect_ro() as conn:
                row = conn.execute("SELECT * FROM evidence_runs WHERE scan_id = ?", (str(scan_id),)).fetchone()
        except Exception:
            return None
        return self._run_row(row) if row else None

    def latest_scan(self) -> dict[str, Any] | None:
        if not self.db_path.is_file():
            return None
        try:
            with self._connect_ro() as conn:
                row = conn.execute("SELECT * FROM evidence_runs ORDER BY knowledge_time DESC, scan_id DESC LIMIT 1").fetchone()
        except Exception:
            return None
        return self._run_row(row) if row else None

    def list_scans(self, limit: int = 20) -> list[dict[str, Any]]:
        if not self.db_path.is_file():
            return []
        try:
            with self._connect_ro() as conn:
                rows = conn.execute("SELECT * FROM evidence_runs ORDER BY knowledge_time DESC, scan_id DESC LIMIT ?", (int(limit),)).fetchall()
        except Exception:
            return []
        return [self._run_row(r) for r in rows]

    def list_candidates(
        self,
        *,
        scan_id: str | None = None,
        lens: str | None = None,
        eligible_only: bool = False,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        sid = scan_id
        if not sid:
            latest = self.latest_scan()
            sid = latest.get("scan_id") if latest else None
        if not sid:
            return []
        sql = "SELECT * FROM candidate_evidence WHERE scan_id = ?"
        params: list[Any] = [sid]
        if eligible_only:
            sql += " AND eligible = 1"
        if lens:
            sql += " AND ',' || lens_membership || ',' LIKE ?"
            params.append(f"%,{str(lens)},%")
        sql += " ORDER BY rank_score IS NULL, rank_score DESC, ticker ASC LIMIT ?"
        params.append(int(limit))
        if not self.db_path.is_file():
            return []
        try:
            with self._connect_ro() as conn:
                rows = conn.execute(sql, params).fetchall()
        except Exception:
            return []
        out = []
        for r in rows:
            out.append(self._candidate_row(r))
        return out

    def iter_pool_observations(
        self,
        *,
        since: str | None = None,
        until: str | None = None,
        limit: int = 5000,
    ) -> list[dict[str, Any]]:
        """Read-only union-pool observations for calibration (frozen lens/axis evidence)."""
        if not self.db_path.is_file():
            return []
        try:
            with self._connect_ro() as conn:
                tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                if "candidate_evidence" not in tables or "evidence_runs" not in tables:
                    return []
                clauses: list[str] = []
                params: list[Any] = []
                if since:
                    clauses.append("c.scan_date >= ?")
                    params.append(str(since)[:10])
                if until:
                    clauses.append("c.scan_date <= ?")
                    params.append(str(until)[:10])
                where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
                sql = (
                    "SELECT c.*, r.regime AS run_regime, r.sub_regime AS run_sub_regime, "
                    "r.screener AS run_screener, r.attempt AS run_attempt, r.scan_date AS run_scan_date "
                    f"FROM candidate_evidence c LEFT JOIN evidence_runs r ON r.scan_id = c.scan_id {where} "
                    "ORDER BY c.scan_date ASC, c.ticker ASC, c.id ASC LIMIT ?"
                )
                params.append(max(1, min(20000, int(limit or 5000))))
                rows = conn.execute(sql, params).fetchall()
        except Exception:
            return []
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            try:
                lenses = json.loads(d.get("lenses_json") or "[]")
                if not isinstance(lenses, list):
                    lenses = []
            except Exception:
                lenses = [x.strip() for x in str(d.get("lens_membership") or "").split(",") if x.strip()]
            try:
                axes_raw = json.loads(d.get("axes_json") or "{}")
                axes = axes_raw if isinstance(axes_raw, dict) else {}
            except Exception:
                axes = {}
            try:
                ev = json.loads(d.get("evidence_json") or "{}")
                evidence = ev if isinstance(ev, dict) else {}
            except Exception:
                evidence = {}
            features = evidence.get("features") if isinstance(evidence.get("features"), dict) else {}
            out.append({
                "scan_id": d.get("scan_id"),
                "scan_date": d.get("scan_date") or d.get("run_scan_date") or str(d.get("knowledge_time") or "")[:10],
                "knowledge_time": d.get("knowledge_time") or "",
                "valid_time": d.get("valid_time") or "",
                "ticker": str(d.get("ticker") or "").strip().upper(),
                "stock_name": d.get("stock_name") or "",
                "sector": d.get("sector") or "",
                "industry": d.get("industry") or "",
                "eligible": bool(d.get("eligible", 1)),
                "lenses": [str(x) for x in lenses],
                "lens_membership": [x.strip() for x in str(d.get("lens_membership") or "").split(",") if x.strip()] or [str(x) for x in lenses],
                "axes": axes,
                "confidence": d.get("confidence") or "",
                "coverage_pct": d.get("coverage_pct"),
                "rank_score": d.get("rank_score"),
                "evidence_hash": d.get("content_hash") or "",
                "features": features,
                "evidence": evidence,
                "regime": d.get("run_regime") or "",
                "sub_regime": d.get("run_sub_regime") or "",
                "screener": d.get("run_screener") or "",
                "attempt": d.get("run_attempt") or 0,
            })
        return out

    def get_ticker_history(self, ticker: str, *, as_of: str | None = None, limit: int = 60) -> list[dict[str, Any]]:
        tk = str(ticker or "").strip().upper()
        if not tk:
            return []
        sql = "SELECT * FROM candidate_evidence WHERE ticker = ?"
        params: list[Any] = [tk]
        if as_of:
            sql += " AND knowledge_time <= ?"
            params.append(str(as_of))
        sql += " ORDER BY valid_time DESC, knowledge_time DESC, id DESC LIMIT ?"
        params.append(int(limit))
        if not self.db_path.is_file():
            return []
        try:
            with self._connect_ro() as conn:
                rows = conn.execute(sql, params).fetchall()
        except Exception:
            return []
        return [self._candidate_row(r) for r in rows]

    def get_summary(self) -> dict[str, Any]:
        try:
            if not self.db_path.is_file():
                return {"scans": 0, "candidates": 0, "unique_tickers": 0, "latest_scan": None, "errors": []}
            with self._connect_ro() as conn:
                scans = conn.execute("SELECT COUNT(*) FROM evidence_runs").fetchone()[0]
                cands = conn.execute("SELECT COUNT(*) FROM candidate_evidence").fetchone()[0]
                tickers = conn.execute("SELECT COUNT(DISTINCT ticker) FROM candidate_evidence").fetchone()[0]
                latest = conn.execute("SELECT scan_id, scan_date, knowledge_time FROM evidence_runs ORDER BY knowledge_time DESC, scan_id DESC LIMIT 1").fetchone()
        except Exception as exc:
            return {"scans": 0, "candidates": 0, "unique_tickers": 0, "latest_scan": None, "errors": [f"{type(exc).__name__}: {exc}"]}
        return {
            "scans": int(scans), "candidates": int(cands), "unique_tickers": int(tickers),
            "latest_scan": dict(latest) if latest else None, "errors": [],
        }

    @staticmethod
    def _run_row(row: Any) -> dict[str, Any]:
        d = dict(row)
        for k in ("lens_counts_json", "gate_counts_json", "context_json"):
            try:
                d[k.replace("_json", "")] = json.loads(d.get(k) or "{}")
            except Exception:
                d[k.replace("_json", "")] = {}
        return d

    @staticmethod
    def _candidate_row(row: Any) -> dict[str, Any]:
        d = dict(row)
        for src, dst in (("gate_reasons_json", "gate_reasons"), ("lenses_json", "lenses"), ("axes_json", "axes"), ("red_flags_json", "red_flags"), ("missing_json", "missing"), ("evidence_json", "evidence")):
            try:
                d[dst] = json.loads(d.get(src) or ("[]" if src != "axes_json" and src != "evidence_json" else "{}"))
            except Exception:
                d[dst] = {} if src in ("axes_json", "evidence_json") else []
        d["eligible"] = bool(d.get("eligible"))
        return d


def persist_evidence_from_state(
    state_vals: dict[str, Any],
    *,
    scan_id: str,
    db_path: Path | str | None = None,
    knowledge_time: str | None = None,
) -> dict[str, int]:
    state = state_vals if isinstance(state_vals, dict) else {}
    kt = str(knowledge_time or datetime.now().isoformat(timespec="seconds"))
    scan_date = kt[:10]
    rows_by_t: dict[str, dict[str, Any]] = {}
    for key in ("raw_candidates", "all_candidates", "filtered_candidates"):
        for r in state.get(key) or []:
            if not isinstance(r, dict):
                continue
            tk = _ticker(r)
            if tk:
                rows_by_t.setdefault(tk, {}).update(r)
                rows_by_t[tk]["ticker"] = tk
    snaps_by_t: dict[str, dict[str, Any]] = {}
    for key in ("all_snapshots", "deep_snapshots"):
        for s in state.get(key) or []:
            if not isinstance(s, dict):
                continue
            tk = str(s.get("ticker") or "").strip().upper()
            if tk:
                snaps_by_t.setdefault(tk, {}).update(s)
    pool = state.get("discovery_pool") if isinstance(state.get("discovery_pool"), dict) else {}
    members = pool.get("members") if isinstance(pool.get("members"), dict) else {}
    sc = state.get("evidence_scorecard") if isinstance(state.get("evidence_scorecard"), dict) else {}
    sc_stocks = sc.get("stocks") if isinstance(sc.get("stocks"), dict) else {}
    market_events = state.get("market_events") if isinstance(state.get("market_events"), dict) else {}
    up = {}
    # keep bounded upcoming events per ticker if already attached on snapshot
    candidates: list[dict[str, Any]] = []
    all_tickers = sorted(set(rows_by_t) | set(snaps_by_t))
    for tk in all_tickers:
        row = rows_by_t.get(tk, {})
        snap = snaps_by_t.get(tk, {"ticker": tk}) if tk in snaps_by_t else {}
        mem = members.get(tk) if isinstance(members.get(tk), dict) else {}
        gate_info = {"eligible": bool(mem.get("eligible", True)), "gate_reasons": list(mem.get("gates") or mem.get("gate_reasons") or [])}
        lens_info = mem.get("lenses") or mem.get("lens_membership") or []
        axes = sc_stocks.get(tk, {}).get("axes") if isinstance(sc_stocks.get(tk), dict) else {}
        ctx: dict[str, Any] = {}
        if isinstance(snap.get("upcoming_events"), list):
            ctx["upcoming_events"] = snap["upcoming_events"]
        if isinstance(snap.get("pit_velocities"), dict):
            ctx["pit_velocities"] = snap["pit_velocities"]
        if isinstance(mem.get("lens_scores"), dict):
            pass
        record = normalize_candidate_evidence(
            row, snap, context=ctx, gate_info=gate_info, lens_info=lens_info, score_axes=axes
        )
        vt = str((snap.get("upstox_tech") or {}).get("as_of") or scan_date)[:10] if isinstance(snap.get("upstox_tech"), dict) else scan_date
        rank_val = row.get("rank_score")
        if rank_val is None:
            _scores = list((mem.get("scores") or {}).values()) if isinstance(mem.get("scores"), dict) else []
            _lens_n = len(mem.get("lenses") or []) if isinstance(mem.get("lenses"), list) else 0
            if _lens_n or _scores:
                rank_val = round(_lens_n * 100.0 + max((float(x) for x in _scores if isinstance(x, (int, float))), default=0.0), 2)
        candidates.append(
            {
                "ticker": tk,
                "stock_name": record.get("stock_name", ""),
                "sector": record.get("sector", ""),
                "industry": record.get("industry", ""),
                "exchange_flag": _text(row, "exchange_flag"),
                "eligible": gate_info["eligible"],
                "gate_reasons": gate_info["gate_reasons"],
                "lenses": lens_info if isinstance(lens_info, list) else [],
                "lens_membership": lens_info if isinstance(lens_info, list) else [],
                "axes": axes or {},
                "confidence": str(sc_stocks.get(tk, {}).get("confidence") or "LOW") if isinstance(sc_stocks.get(tk), dict) else "LOW",
                "coverage_pct": float(sc_stocks.get(tk, {}).get("overall_coverage_pct") or 0.0) if isinstance(sc_stocks.get(tk), dict) else 0.0,
                "rank_score": rank_val,
                "red_flags": record.get("flags") or [],
                "missing": record.get("missing") or [],
                "evidence": record,
                "valid_time": vt,
                "knowledge_time": kt,
            }
        )
    reg = state.get("market_regime") if isinstance(state.get("market_regime"), dict) else {}
    run = {
        "scan_id": str(scan_id),
        "scan_date": scan_date,
        "knowledge_time": kt,
        "screener": str(state.get("selected_screener") or ""),
        "attempt": int(state.get("attempt") or 0),
        "regime": str(reg.get("stance") or ""),
        "sub_regime": str(reg.get("sub_regime") or ""),
        "universe_size": int(pool.get("universe_size") or len(candidates)),
        "eligible_count": int(pool.get("eligible_count") or sum(1 for c in candidates if c.get("eligible"))),
        "excluded_count": int(pool.get("excluded_count") or sum(1 for c in candidates if not c.get("eligible"))),
        "union_size": int(pool.get("union_size") or sum(1 for c in candidates if c.get("lenses"))),
        "lens_counts": pool.get("lens_counts") or {},
        "gate_counts": pool.get("gate_counts") or {},
        "context": _compact_context(state),
        "updated_at": kt,
    }
    store = EvidenceStore(db_path)
    return store.replace_scan(str(scan_id), run, candidates)


def get_evidence_summary(db_path: Path | str | None = None, *, ensure_schema: bool = False) -> dict[str, Any]:
    try:
        return EvidenceStore(db_path, ensure_schema=ensure_schema).get_summary()
    except Exception as exc:
        return {"scans": 0, "candidates": 0, "unique_tickers": 0, "latest_scan": None, "errors": [f"{type(exc).__name__}: {exc}"]}
