"""Layered discovery: hard eligibility gates + six deterministic lenses + snapshot slate.

Pure, zero network/LLM/UI imports. All gates/criteria are transparent and versioned;
candidates excluded by gates remain visible in discovery output/lake with reasons.
Missing data lowers coverage instead of disqualifying; no single lens cuts the pool.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any

from tl_tools.core.evidence import _pick, _text, _ticker
from tl_tools.core.evidence_scorecard import _lookup, _num

LENS_ORDER: tuple[str, ...] = (
    "quality_compounder",
    "pead_earnings_inflection",
    "valuation_reset",
    "momentum_leadership",
    "money_flow_accumulation",
    "narrative_catalyst",
)

LENS_LABELS: dict[str, str] = {
    "quality_compounder": "Quality compounder",
    "pead_earnings_inflection": "PEAD / earnings inflection",
    "valuation_reset": "Valuation reset",
    "momentum_leadership": "Momentum leadership",
    "money_flow_accumulation": "Money-flow accumulation",
    "narrative_catalyst": "Narrative catalyst",
}

_BFSI_RE = re.compile(r"\b(bank|banking|nbfc|financial services|insurance|broking|housing finance|amc|asset management|microfinance)\b", re.I)
_BLOCK_CODES_CRITICAL = {"CORP_ACTION_SUSPECT", "GOVERNANCE_RISK", "PORTFOLIO_KILL_SWITCH", "EARNINGS_QUALITY_LOW", "FALLING_KNIFE", "SHARP_PROFIT_DROP"}


def _clamp(x: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, x))


def _lin_pct(val: float | None, lo: float, hi: float, default: float = 50.0) -> float:
    if val is None or hi == lo:
        return default
    return _clamp(((val - lo) / (hi - lo)) * 100.0)


def _inv_pct(val: float | None, lo: float, hi: float, default: float = 50.0) -> float:
    return 100.0 - _lin_pct(val, lo, hi, default)


def _is_bfsi(sector: str, industry: str = "") -> bool:
    return bool(_BFSI_RE.search(f"{sector or ''} {industry or ''}"))


def _ticker_of(row: dict[str, Any]) -> str:
    return str(row.get("ticker") or row.get("NSE Code") or row.get("NSE code") or "").strip().upper()


def _row_features(row: dict[str, Any]) -> dict[str, Any]:
    r = dict(row or {})
    f: dict[str, Any] = {}
    aliases = {
        "durability": ("Durability Score", "Trendlyne Durability Score"),
        "valuation_score": ("Valuation Score", "Trendlyne Valuation Score"),
        "momentum_score": ("Momentum Score", "Trendlyne Momentum Score"),
        "pe_ttm": ("PE TTM",), "pe_3y": ("PE 3Yr Average",), "pe_5y": ("PE 5Yr Average",), "pe_10y": ("PE 10Yr Average",),
        "industry_pe": ("Industry PE TTM", "Industry PE"),
        "roe": ("ROE Annual %", "ROE Ann %", "ROE Ann  %"),
        "roce": ("ROCE Annual %", "ROCE Ann %", "ROCE Ann  %"),
        "debt_equity": ("Debt/Equity", "Debt to Equity", "Total Debt to Total Equity Annual"),
        "piotroski": ("Piotroski Score",),
        "promoter_pledge": ("Prom Pledge Qtr%", "Promoter Pledge %"),
        "pat_qtr_yoy": ("PAT YoY Gr  Qtr%", "PAT YoY Gr Qtr%", "Net Profit Qtr Growth YoY %"),
        "pat_fy_yoy": ("Net Profit Annual YoY Growth %", "Net Profit YoY Growth %", "PAT YoY Gr FY%"),
        "rev_yoy": ("Revenue YoY Growth %", "Revenue Growth Annual YoY %", "Rev Growth Ann YoY %", "Revenue Growth Qtr YoY %"),
        "rev_qtr_yoy": ("Rev YoY Gr Qtr%", "Revenue Growth Qtr YoY %"),
        "opm_change": ("Operating Profit Qtr Margin% YoY Change", "Operating Profit Qtr Margin % YoY Change"),
        "ocf_yoy": ("Operating Cash Flow YoY Growth %", "OCF YoY Growth %"),
        "mf_holding_change_3m": ("MF holding change 3Month%", "MF Holding Change 3M%"),
        "fii_holding_change_3m": ("FII holding change 3Month%", "FII Holding Change 3M%"),
        "market_cap": ("Market Cap", "Market Capitalization"),
        "ltp": ("LTP", "Current Price"),
        "volume_shock": ("Day volume multiple of week",),
    }
    for k, al in aliases.items():
        v = _lookup(r, k) if k in ("sector", "industry") else _pick(r, *al)
        if v is not None:
            f[k] = v
    return f


def _features_for(row: dict[str, Any], evidence_by_ticker: dict[str, Any] | None, ctx: dict[str, Any] | None) -> dict[str, Any]:
    tk = _ticker_of(row)
    ev = (evidence_by_ticker or {}).get(tk) if isinstance(evidence_by_ticker, dict) else None
    f: dict[str, Any] = {}
    if isinstance(ev, dict) and isinstance(ev.get("features"), dict):
        f.update(ev["features"])
    f.update({k: v for k, v in _row_features(row).items() if k not in f})
    c = ctx if isinstance(ctx, dict) else {}
    for k in ("rs_1m", "rs_3m", "pct_dma50", "pct_dma200", "ret_1m", "rsi_14", "macd", "macd_signal", "vol_ratio_20d", "atr_14_pct", "avg_tv_cr_20d", "max_gap_down_20d_pct", "swing_signal", "corp_action_suspect"):
        if k not in f and c.get(k) is not None:
            f[k] = c.get(k)
    if "rs_1m" not in f and c.get("rs_vs_nifty_1m") is not None:
        f["rs_1m"] = c.get("rs_vs_nifty_1m")
    if "pct_dma50" not in f and c.get("pct_vs_dma50") is not None:
        f["pct_dma50"] = c.get("pct_vs_dma50")
    if "pct_dma200" not in f and c.get("pct_vs_dma200") is not None:
        f["pct_dma200"] = c.get("pct_vs_dma200")
    return f


def _flags_for(row: dict[str, Any], ctx: dict[str, Any] | None, red_flags_by_ticker: dict[str, Any] | None, evidence_by_ticker: dict[str, Any] | None) -> list[dict[str, Any]]:
    tk = _ticker_of(row)
    src = None
    if red_flags_by_ticker and tk in red_flags_by_ticker:
        src = red_flags_by_ticker.get(tk)
    elif isinstance(evidence_by_ticker, dict) and isinstance(evidence_by_ticker.get(tk), dict):
        src = evidence_by_ticker[tk].get("flags")
    elif isinstance(ctx, dict):
        src = ctx.get("flags") or ctx.get("red_flags")
    out = []
    for f in src or []:
        if isinstance(f, dict):
            out.append({"code": str(f.get("code") or ""), "severity": str(f.get("severity") or "warning")})
        elif isinstance(f, str):
            out.append({"code": f, "severity": "warning"})
    return out


# ---------------------------------------------------------------------------
# Context, priority, gates
# ---------------------------------------------------------------------------

def build_pool_context(rows: list[dict[str, Any]], state_like: dict[str, Any] | None = None) -> dict[str, Any]:
    state = state_like if isinstance(state_like, dict) else {}
    me = state.get("market_events") if isinstance(state.get("market_events"), dict) else {}
    mp = state.get("market_pulse") if isinstance(state.get("market_pulse"), dict) else {}
    asm_data = state.get("asm_gsm_data") if isinstance(state.get("asm_gsm_data"), dict) else {}
    ue_data = state.get("upcoming_events_data") if isinstance(state.get("upcoming_events_data"), dict) else {}
    try:
        from tl_tools.approved import market_events as me_mod, trendlyne_alpha as ta_mod, upcoming_events as ue_mod, asm_gsm_guard as asm_mod
    except Exception:
        me_mod = ta_mod = ue_mod = asm_mod = None  # type: ignore[assignment]
    try:
        from tl_tools.core.rules import match_industry_entry, match_insider_stock
    except Exception:
        match_industry_entry = match_insider_stock = None  # type: ignore[assignment]

    sector_rot = mp.get("sector_rotation") or []
    lead_sectors = {str(s.get("sector") or "").upper() for s in (sector_rot or [])[:3] if isinstance(s, dict) and (_num(s.get("ret_1m_pct")) or 0) > 0}
    lag_sectors = {str(s.get("sector") or "").upper() for s in (sector_rot or [])[-3:] if isinstance(s, dict) and (_num(s.get("ret_1m_pct")) is not None and float(_num(s.get("ret_1m_pct")) or 0) < -2)}

    ind_res = me.get("industry_results") or mp.get("industry_results")
    grp_ins = me.get("group_insider") or mp.get("group_insider")
    broker_actions = me.get("broker_actions") or mp.get("broker_actions")
    discover_alerts = me.get("discover_alerts") or mp.get("discover_alerts")
    rapid_tickers = set()
    rr = me.get("rapid_results")
    if isinstance(rr, dict) and isinstance(rr.get("items"), list):
        for it in rr["items"]:
            if isinstance(it, dict) and it.get("ticker"):
                rapid_tickers.add(str(it["ticker"]).upper())
    feeds_fetched = bool(me or mp)
    by_t: dict[str, dict[str, Any]] = {}
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        tk = _ticker_of(row)
        if not tk:
            continue
        name = str(row.get("stock_name") or row.get("Stock") or row.get("Stock Name") or "")
        sec_txt = " ".join(str(x) for x in (row.get("Sector"), row.get("Sector Name"), row.get("Industry"), row.get("Industry Name")) if x).strip()
        c: dict[str, Any] = {"ticker": tk, "stock_name": name, "feeds_fetched": feeds_fetched}
        # broker actions (supports dict {upgrades, downgrades} or flat list of action rows)
        if ta_mod is not None and isinstance(broker_actions, (dict, list)):
            try:
                if isinstance(broker_actions, dict):
                    up_payload = {"upgrades": broker_actions.get("upgrades") or []}
                    dn_payload = {"downgrades": broker_actions.get("downgrades") or []}
                else:
                    norm_ba: list[dict[str, Any]] = []
                    for x in broker_actions:
                        if not isinstance(x, dict):
                            continue
                        row_x = dict(x)
                        if not row_x.get("ticker") and row_x.get("symbol"):
                            row_x["ticker"] = row_x["symbol"]
                        if not row_x.get("stock"):
                            row_x["stock"] = row_x.get("ticker") or row_x.get("symbol") or ""
                        norm_ba.append(row_x)
                    up_items = [x for x in norm_ba if any(w in str(x.get("action") or "").lower() for w in ("upgrade", "buy", "outperform", "add", "initiat"))]
                    dn_items = [x for x in norm_ba if any(w in str(x.get("action") or "").lower() for w in ("downgrade", "sell", "underperform", "reduce"))]
                    up_payload = {"upgrades": up_items}
                    dn_payload = {"downgrades": dn_items}
                up = ta_mod.match_broker_actions(tk, name, up_payload) or []
                down = ta_mod.match_broker_actions(tk, name, dn_payload) or []
                c["broker_upgrades"] = len(up) if isinstance(up, list) else 0
                c["broker_downgrades"] = len(down) if isinstance(down, list) else 0
                c["broker_action_items"] = list(up) + list(down) if isinstance(up, list) and isinstance(down, list) else []
            except Exception:
                pass
        # discover alerts
        if ta_mod is not None and isinstance(discover_alerts, dict):
            try:
                cat_hits = ta_mod.match_discover_alerts(tk, name, {"catalysts": discover_alerts.get("catalysts") or []}) or []
                risk_hits = ta_mod.match_discover_alerts(tk, name, {"risks": discover_alerts.get("risks") or []}) or []
                c["discover_catalysts"] = len(cat_hits)
                c["discover_risks"] = len(risk_hits)
                c["discover_catalyst_items"] = cat_hits
                c["discover_risk_items"] = risk_hits
            except Exception:
                pass
        # matched market events
        if me_mod is not None and me:
            try:
                matched = me_mod.match_events_for_stock(tk, name, me, max_matches=3)
                c["matched_events"] = matched or []
            except Exception:
                c["matched_events"] = []
        # group insider
        if match_insider_stock is not None and grp_ins:
            try:
                gb, gs = match_insider_stock(tk, name, grp_ins)
                c["group_insider_buy"] = bool(gb)
                c["group_insider_sell"] = bool(gs)
            except Exception:
                pass
        # industry results
        if match_industry_entry is not None and isinstance(ind_res, dict) and sec_txt:
            try:
                top = match_industry_entry(sec_txt, ind_res.get("top") or [])
                weak = None if top else match_industry_entry(sec_txt, ind_res.get("weak") or [])
                if top is not None:
                    c["industry_tailwind"] = 1
                    c["industry_hit"] = top
                elif weak is not None:
                    c["industry_tailwind"] = -1
                    c["industry_hit"] = weak
            except Exception:
                pass
        c["rapid_result"] = tk in rapid_tickers
        # upcoming events
        if ue_mod is not None and isinstance(ue_data, dict):
            try:
                c["upcoming_events"] = ue_mod.get_ticker_upcoming_events(tk, ue_data, max_days=14) or []
            except Exception:
                c["upcoming_events"] = []
        # surveillance
        if asm_mod is not None and isinstance(asm_data, dict) and asm_data:
            try:
                res = asm_mod.check_ticker_surveillance(tk, asm_data)
                c["surveillance"] = bool(res)
            except Exception:
                pass
        c["sector_lead"] = any(s and s in sec_txt.upper() for s in lead_sectors)
        c["sector_lag"] = any(s and s in sec_txt.upper() for s in lag_sectors)
        by_t[tk] = c  # type: ignore[index]
    return {
        "by_ticker": by_t,
        "sector_rotation": sector_rot,
        "lead_sectors": sorted(lead_sectors),
        "lag_sectors": sorted(lag_sectors),
        "industry_results": ind_res,
        "feeds_fetched": feeds_fetched,
    }


def prefilter_priority(rows: list[dict[str, Any]]) -> dict[str, float]:
    out: dict[str, float] = {}
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        tk = _ticker_of(row)
        if not tk:
            continue
        f = _row_features(row)
        score = 0.0
        score += _lin_pct(f.get("durability"), 40, 90) * 0.30
        score += _lin_pct(f.get("valuation_score"), 25, 80) * 0.20
        score += _lin_pct(f.get("momentum_score"), 30, 80) * 0.15
        g = [x for x in (f.get("pat_qtr_yoy"), f.get("pat_fy_yoy"), f.get("rev_yoy")) if x is not None]
        if g:
            score += _lin_pct(sum(g) / len(g), -15, 35) * 0.20
        pe, avg = f.get("pe_ttm"), f.get("pe_5y") or f.get("pe_3y")
        if pe and avg and pe > 0 and avg > 0:
            score += _clamp((avg / pe - 0.7) / 0.6, 0, 1) * 100.0 * 0.10
        if f.get("promoter_pledge") is not None:
            score -= min(10.0, max(0.0, float(f["promoter_pledge"] or 0))) * 0.5
        if f.get("pe_ttm") is not None and f["pe_ttm"] <= 0:
            score -= 8.0
        out[tk] = round(score, 2)
    return out


def evaluate_hard_gates(
    rows: list[dict[str, Any]],
    *,
    asm_data: dict[str, Any] | None = None,
    tech_by_ticker: dict[str, dict[str, Any]] | None = None,
    context: dict[str, Any] | None = None,
    min_adv_cr: float = 2.0,
) -> dict[str, dict[str, Any]]:
    tech_map = tech_by_ticker or {}
    ctx_by = (context or {}).get("by_ticker") if isinstance(context, dict) else {}
    ctx_by = ctx_by if isinstance(ctx_by, dict) else {}
    asm_mod = None
    asm_status = "unavailable"
    if isinstance(asm_data, dict) and asm_data:
        try:
            from tl_tools.approved import asm_gsm_guard as asm_mod
            asm_status = asm_mod.surveillance_status(asm_data)
        except Exception:
            asm_mod = None
            asm_status = "unavailable"
    out: dict[str, dict[str, Any]] = {}
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        tk = _ticker_of(row)
        if not tk:
            continue
        tech = tech_map.get(tk) if isinstance(tech_map.get(tk), dict) else {}
        ctx_t = ctx_by.get(tk) if isinstance(ctx_by.get(tk), dict) else {}
        reasons: list[str] = []
        tags: list[str] = []
        missing: list[str] = []
        # Surveillance: context flag or row/asm data helpers. Unknown is tagged, never gated.
        surv = ctx_t.get("surveillance")
        if surv is None and asm_mod is not None and asm_status == "ok" and isinstance(asm_data, dict):
            try:
                res = asm_mod.check_ticker_surveillance(tk, asm_data)
                surv = True if res else False
            except Exception:
                surv = None
        if surv is None:
            tags.append("surveillance_unknown")
            missing.append("asm_gsm")
        elif surv:
            reasons.append("ASM_GSM_SURVEILLANCE")
        # ADV
        adv = _num(tech.get("avg_tv_cr_20d"))
        if adv is None:
            adv = _num(_pick(row, "Avg Traded Value 20D", "Avg Traded Value", "avg_tv_cr_20d"))
        if adv is None:
            tags.append("adv_unknown")
            missing.append("avg_traded_value_20d")
        elif adv < min_adv_cr:
            reasons.append("ADV_BELOW_FLOOR")
            tags.append("illiquid")
        # Corporate action suspect
        ca = bool(tech.get("corp_action_suspect")) or bool(ctx_t.get("corp_action_suspect"))
        if ca:
            reasons.append("CORP_ACTION_SUSPECT")
        # invalid price
        ltp = _num(tech.get("ltp"))
        if ltp is None:
            ltp = _num(_pick(row, "LTP", "Current Price", "CMP"))
        if ltp is None:
            missing.append("ltp")
        elif ltp <= 0:
            reasons.append("INVALID_PRICE")
        out[tk] = {
            "ticker": tk,
            "eligible": len(reasons) == 0,
            "gate_reasons": reasons,
            "tags": tags,
            "missing": missing,
        }
    return out


# ---------------------------------------------------------------------------
# Lens scoring
# ---------------------------------------------------------------------------

def evaluate_lens_scores(
    rows: list[dict[str, Any]],
    *,
    evidence_by_ticker: dict[str, Any] | None = None,
    context: dict[str, Any] | None = None,
    pead_scores: dict[str, float] | None = None,
    scorecard: dict[str, Any] | None = None,
    gates: dict[str, dict[str, Any]] | None = None,
    regime: dict[str, Any] | None = None,
    sector_rotation: list[dict[str, Any]] | None = None,
    red_flags_by_ticker: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, dict[str, Any]]:
    ctx = context if isinstance(context, dict) else {}
    ctx_by = ctx.get("by_ticker") if isinstance(ctx.get("by_ticker"), dict) else {}
    sc_stocks = (scorecard or {}).get("stocks") if isinstance(scorecard, dict) else {}
    sc_stocks = sc_stocks if isinstance(sc_stocks, dict) else {}
    regime_stance = str((regime or {}).get("stance") or "").upper()
    tape = str((regime or {}).get("tape_1d") or "").upper()
    out: dict[str, dict[str, Any]] = {}
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        tk = _ticker_of(row)
        if not tk:
            continue
        f = _features_for(row, evidence_by_ticker, ctx_by.get(tk))
        c = ctx_by.get(tk) if isinstance(ctx_by.get(tk), dict) else {}
        flags = _flags_for(row, c, red_flags_by_ticker, evidence_by_ticker)
        codes = {x["code"] for x in flags}
        crit_codes = {x["code"] for x in flags if x.get("severity") == "critical"}
        sec = str(row.get("Sector") or row.get("Sector Name") or row.get("Industry") or "").upper()
        bfsi = bool(f.get("is_bfsi")) or _is_bfsi(sec)
        sc = sc_stocks.get(tk) if isinstance(sc_stocks.get(tk), dict) else {}

        def pct(axis: str, comp: str, value: float | None, lo: float, hi: float, *, inv: bool = False) -> float:
            area = ((sc.get("axes") or {}).get(axis) or {}).get("components") or {}
            if comp in area and isinstance(area[comp], dict) and area[comp].get("percentile") is not None:
                return float(area[comp]["percentile"])
            return _inv_pct(value, lo, hi) if inv else _lin_pct(value, lo, hi)

        lens_detail: dict[str, dict[str, Any]] = {}

        # 1. quality_compounder
        dur, roe, roce = f.get("durability"), f.get("roe"), f.get("roce")
        pat_q, pat_f, rev, pledge, de = f.get("pat_qtr_yoy"), f.get("pat_fy_yoy"), f.get("rev_yoy"), f.get("promoter_pledge"), f.get("debt_equity")
        q_reasons: list[str] = []
        q_block: list[str] = []
        q_member = False
        if dur is not None and (roe is not None or roce is not None):
            roe_thr, roce_thr = (14.0, 16.0) if bfsi else (12.0, 15.0)
            roe_ok = roe is not None and roe >= roe_thr
            roce_ok = roce is not None and roce >= roce_thr
            growth_ok = (pat_q is not None and pat_q >= 0) or (pat_f is not None and pat_f >= 0)
            pledge_ok = pledge is None or pledge <= 10.0
            de_ok = bfsi or de is None or de <= 2.0
            q_member = bool(dur >= 60 and (roe_ok or roce_ok) and growth_ok and pledge_ok and de_ok)
            if dur >= 60:
                q_reasons.append(f"durability={dur:.0f}>=60")
            if roe_ok:
                q_reasons.append(f"roe={roe:.1f}>={roe_thr:g}")
            if roce_ok:
                q_reasons.append(f"roce={roce:.1f}>={roce_thr:g}")
            if not de_ok:
                q_block.append(f"debt_equity={de:.2f}>2")
            if not pledge_ok:
                q_block.append(f"pledge={pledge:.1f}>10")
            if not growth_ok:
                q_block.append("pat_growth_negative_or_missing")
            if dur < 60:
                q_block.append(f"durability={dur:.0f}<60")
            if bfsi:
                q_reasons.append("bfsi_exempt_debt")
        else:
            q_block.append("missing_durability_or_roe_roce")
        if "EARNINGS_QUALITY_LOW" in crit_codes:
            q_member = False
            q_block.append("critical:EARNINGS_QUALITY_LOW")
        weights = {"durability": .25, "roe": .15, "roce": .15, "pat_qtr": .15, "pat_fy": .10, "rev": .10, "debt_equity": .05, "pledge": .05}
        if bfsi:
            weights.pop("debt_equity", None)
        vals = {
            "durability": pct("quality", "durability", dur, 40, 90) if dur is not None else None,
            "roe": pct("quality", "roe", roe, 8, 28) if roe is not None else None,
            "roce": pct("quality", "roce", roce, 10, 30) if roce is not None else None,
            "pat_qtr": pct("growth", "pat_qtr_yoy", pat_q, -15, 40) if pat_q is not None else None,
            "pat_fy": pct("growth", "pat_fy_yoy", pat_f, -15, 40) if pat_f is not None else None,
            "rev": pct("growth", "rev_yoy", rev, -10, 30) if rev is not None else None,
            "debt_equity": pct("quality", "debt_equity", de, 0, 2, inv=True) if de is not None else None,
            "pledge": pct("quality", "promoter_pledge", pledge, 0, 20, inv=True) if pledge is not None else None,
        }
        tw = sum(w for k, w in weights.items() if vals.get(k) is not None)
        cov = tw / max(1e-9, sum(weights.values()))
        if tw > 0:
            raw = sum(vals[k] * weights[k] for k in weights if vals.get(k) is not None) / tw
            q_score = round(_clamp(50 + (raw - 50) * cov), 1)
        else:
            q_score = 0.0
        lens_detail["quality_compounder"] = {"member": q_member, "score": q_score, "coverage_pct": round(cov * 100, 1), "reasons": q_reasons, "blockers": q_block}

        # 2. pead_earnings_inflection
        p_reasons: list[str] = []
        p_block: list[str] = []
        accel = (pat_q - pat_f) if (pat_q is not None and pat_f is not None) else None
        rapid = bool(c.get("rapid_result"))
        p_member = False
        if pat_q is not None:
            if pat_q >= 15:
                p_reasons.append(f"pat_qtr_yoy={pat_q:.1f}>=15")
            if accel is not None and pat_q >= 5 and accel >= 10:
                p_reasons.append(f"qtr_accel={accel:.1f}>=10")
            if pat_q > 0 and (rev is None or rev > 0) and rapid:
                p_reasons.append("rapid_results_positive")
            rev_ok = rev is None or rev >= -5
            blocked = bool(codes & {"SHARP_PROFIT_DROP", "FALLING_KNIFE"})
            if blocked:
                p_block.append("falling_knife_or_profit_drop")
            p_member = bool(rev_ok and not blocked and len(p_reasons) >= 1)
        pead_val = _num((pead_scores or {}).get(tk)) if isinstance(pead_scores, dict) else None
        if pead_val is not None:
            pead_part = _clamp(pead_val)
        else:
            pead_part = _lin_pct(pat_q, -10, 35)
        accel_part = _lin_pct(accel, -15, 25) if accel is not None else 50.0
        conf = 100.0 if ((_num(f.get("pct_dma50")) is not None and float(f["pct_dma50"]) >= 0) or (_num(f.get("rs_1m")) is not None and float(f["rs_1m"]) >= 0)) else (30.0 if (f.get("pct_dma50") is not None or f.get("rs_1m") is not None) else 50.0)
        p_score = round(_clamp(0.5 * pead_part + 0.3 * accel_part + 0.2 * conf), 1)
        lens_detail["pead_earnings_inflection"] = {"member": p_member, "score": p_score, "coverage_pct": round((0.5 if pat_q is not None else 0) * 100 + 50, 1), "reasons": p_reasons, "blockers": p_block}

        # 3. valuation_reset
        v_reasons: list[str] = []
        v_block: list[str] = []
        pe = _num(f.get("pe_ttm"))
        avg_pe = None
        for k in ("pe_5y", "pe_3y", "pe_10y"):
            if _num(f.get(k)) is not None:
                avg_pe = _num(f.get(k))
                break
        ind_pe = _num(f.get("industry_pe"))
        v_score_val = _num(f.get("valuation_score"))
        pb = _num(f.get("pb"))
        zone_discount = _num(f.get("zone_discount"))
        in_buy_zone = bool(f.get("in_buy_zone")) or "buy" in str(f.get("valuation_zone") or "").lower()
        bfsi_proxy = bool(
            bfsi and roe is not None and roe >= 12.0
            and ((pb is not None and 0 < pb <= 2.5) or in_buy_zone)
        )
        v_member = False
        if pe is not None and pe <= 0 and not bfsi_proxy:
            v_block.append("non_positive_pe")
        if dur is None:
            v_block.append("durability_unknown")
        elif dur < 45:
            v_block.append(f"durability={dur:.0f}<45")
        if codes & {"FALLING_KNIFE", "SHARP_PROFIT_DROP"}:
            v_block.append("falling_knife_or_profit_drop")
        if pat_f is not None and pat_f < -15:
            v_block.append(f"pat_fy_yoy={pat_f:.1f}<-15")
        if not v_block:
            if pe is not None and pe > 0:
                if avg_pe is not None and avg_pe > 0 and pe <= 0.80 * avg_pe:
                    v_reasons.append(f"pe={pe:.1f}<=0.8*history({avg_pe:.1f})")
                if ind_pe is not None and ind_pe > 0 and pe <= 0.80 * ind_pe:
                    v_reasons.append(f"pe={pe:.1f}<=0.8*industry_pe({ind_pe:.1f})")
            if bfsi_proxy:
                v_reasons.append("bfsi_pb_roe_or_zone_proxy")
            if in_buy_zone:
                v_reasons.append("buy_zone")
            if zone_discount is not None and zone_discount >= 10:
                v_reasons.append(f"zone_discount={zone_discount:.1f}>=10")
            if v_score_val is not None and v_score_val >= 60:
                v_reasons.append(f"valuation_score={v_score_val:.1f}>=60")
            v_member = len(v_reasons) >= 1
        cheap_hist = (avg_pe / pe) if (pe and pe > 0 and avg_pe and avg_pe > 0) else None
        cheap_ind = (ind_pe / pe) if (pe and pe > 0 and ind_pe and ind_pe > 0) else None
        zone_part = 100.0 if in_buy_zone else (pct("valuation", "zone_discount", zone_discount, 0, 30) if zone_discount is not None else None)
        v_parts = [pct("valuation", "pe_vs_history", cheap_hist, 0.6, 1.5) if cheap_hist is not None else None,
                   pct("valuation", "pe_vs_industry", cheap_ind, 0.6, 1.5) if cheap_ind is not None else None,
                   pct("valuation", "valuation_score", v_score_val, 25, 80) if v_score_val is not None else None,
                   zone_part,
                   pct("quality", "durability", dur, 40, 90) if dur is not None else None]
        v_present = [x for x in v_parts if x is not None]
        v_score = round(_clamp(sum(v_present) / len(v_present)), 1) if v_present else 0.0
        lens_detail["valuation_reset"] = {"member": v_member, "score": v_score, "coverage_pct": round(len(v_present) / 5 * 100, 1), "reasons": v_reasons, "blockers": v_block}

        # 4. momentum_leadership
        m_reasons: list[str] = []
        m_block: list[str] = []
        rs1, rs3, pct50, pct200 = _num(f.get("rs_1m")), _num(f.get("rs_3m")), _num(f.get("pct_dma50")), _num(f.get("pct_dma200"))
        mom_s, fall52, vr, rsi = _num(f.get("momentum_score")), _num(f.get("fall_from_52w_pct")), _num(f.get("vol_ratio_20d")), _num(f.get("rsi_14"))
        has_tech = any(x is not None for x in (rs1, rs3, pct50, pct200, mom_s))
        m_member = False
        if has_tech:
            if rs1 is not None and rs1 >= 3 and pct50 is not None and pct50 >= 0 and (pct200 is None or pct200 >= 0):
                m_reasons.append(f"rs_1m={rs1:.1f}>=3,above_50dma")
            if rs3 is not None and rs3 >= 5 and fall52 is not None and fall52 <= 12:
                m_reasons.append(f"rs_3m={rs3:.1f}>=5,near_52w_high")
            if str(f.get("swing_signal") or c.get("swing_signal") or "").upper() == "BREAKOUT_VOLUME" and vr is not None and vr >= 1.5:
                m_reasons.append(f"breakout_volume={vr:.1f}x")
            chase = pct50 is not None and pct50 > 18
            if chase:
                m_block.append("chase_risk:extended>18%_above_50dma")
            m_member = len(m_reasons) >= 1
        m_parts = [pct("momentum", "rs_1m", rs1, -10, 12) if rs1 is not None else None,
                   pct("momentum", "rs_3m", rs3, -15, 20) if rs3 is not None else None,
                   pct("momentum", "pct_dma50", pct50, -10, 15) if pct50 is not None else None,
                   pct("momentum", "pct_dma200", pct200, -20, 25) if pct200 is not None else None,
                   pct("momentum", "momentum_score", mom_s, 30, 80) if mom_s is not None else None,
                   pct("momentum", "fall_from_52w", fall52, 0, 35, inv=True) if fall52 is not None else None]
        mp_present = [x for x in m_parts if x is not None]
        m_score = (sum(mp_present) / len(mp_present)) if mp_present else 0.0
        if m_score > 0:
            if rsi is not None:
                m_score *= 0.9 if 50 <= rsi <= 72 else (0.75 if rsi > 75 else 0.85)
            if regime_stance == "RISK_OFF" or tape == "RISK_OFF":
                m_score *= 0.85
            if c.get("sector_lead"):
                m_score += 3
            if c.get("sector_lag"):
                m_score -= 3
        if pct50 is not None and pct50 > 18:
            m_score = min(m_score, 55.0)
        lens_detail["momentum_leadership"] = {"member": m_member, "score": round(_clamp(m_score), 1), "coverage_pct": round(len(mp_present) / 6 * 100, 1), "reasons": m_reasons, "blockers": m_block}

        # 5. money_flow_accumulation
        fl_reasons: list[str] = []
        fl_block: list[str] = []
        deliv_chg = _num(f.get("delivery_chg_pp"))
        deliv_pct = _num(f.get("delivery_pct"))
        deliv_rising = bool(f.get("delivery_rising"))
        fii_q, mf_q = _num(f.get("fii_qoq")), _num(f.get("mf_qoq"))
        mf3, fii3 = _num(f.get("mf_holding_change_3m")), _num(f.get("fii_holding_change_3m"))
        prom_q = _num(f.get("promoter_qoq"))
        ins_b, ins_s = _num(f.get("insider_buy_count")), _num(f.get("insider_sell_count"))
        if deliv_chg is not None and deliv_chg >= 5:
            fl_reasons.append(f"delivery_delta={deliv_chg:+.1f}pp>=5")
        if deliv_rising:
            fl_reasons.append("delivery_rising")
        if fii_q is not None and mf_q is not None and (fii_q + mf_q) >= 0.5:
            fl_reasons.append(f"fii+mf_qoq={fii_q + mf_q:+.1f}pp>=0.5")
        if mf3 is not None and mf3 >= 0.2:
            fl_reasons.append(f"mf_holding_3m={mf3:+.1f}>=0.2")
        if fii3 is not None and fii3 >= 0.2:
            fl_reasons.append(f"fii_holding_3m={fii3:+.1f}>=0.2")
        if ins_b is not None and ins_b > 0 and (ins_s is None or ins_s == 0):
            fl_reasons.append("promoter_open_market_buy")
        if c.get("group_insider_buy"):
            fl_reasons.append("group_insider_buy")
        if (prom_q is not None and prom_q <= -0.5) or (ins_s is not None and ins_s > 0 and (ins_b or 0) == 0):
            fl_block.append("promoter_selling")
        if codes & {"INSTITUTIONAL_EXIT", "PROMOTER_SELLING"}:
            fl_block.append("institutional_exit_or_promoter_selling_flag")
        # deals net from evidence if present
        db_c, ds_c = _num(f.get("deals_buy_count")), _num(f.get("deals_sell_count"))
        if db_c is not None and db_c > (ds_c or 0):
            fl_reasons.append("net_block_bulk_buy")
        ins_net = ((ins_b or 0.0) - (ins_s or 0.0)) if (ins_b is not None or ins_s is not None) else None
        deals_net = ((db_c or 0.0) - (ds_c or 0.0)) if (db_c is not None or ds_c is not None) else _num(f.get("deals_net_buy"))
        if deals_net is not None and deals_net > 0:
            fl_reasons.append("deals_net_buy")
        fl_member = bool(fl_reasons and not fl_block)
        fl_parts = [pct("money_flow", "delivery_trend", deliv_chg, -5, 10) if deliv_chg is not None else (100.0 if deliv_rising else None),
                    pct("money_flow", "delivery_pct", deliv_pct, 30, 70) if deliv_pct is not None else None,
                    pct("money_flow", "fii_qoq", fii_q, -1.5, 1.5) if fii_q is not None else None,
                    pct("money_flow", "mf_qoq", mf_q, -1.5, 1.5) if mf_q is not None else None,
                    pct("money_flow", "mf_holding_3m", mf3, -1, 2) if mf3 is not None else None,
                    pct("money_flow", "promoter_qoq", prom_q, -1.5, 1.5) if prom_q is not None else None,
                    pct("money_flow", "insider_net_buy", ins_net, -2, 2) if ins_net is not None else None,
                    pct("money_flow", "deals_net_buy", deals_net, -2, 2) if deals_net is not None else None]
        fl_present = [x for x in fl_parts if x is not None]
        fl_cov = len(fl_present) / 8.0
        fl_score = round(_clamp(50 + ((sum(fl_present) / len(fl_present)) - 50) * min(1.0, fl_cov * 2.0)), 1) if fl_present else 0.0
        lens_detail["money_flow_accumulation"] = {"member": fl_member, "score": fl_score, "coverage_pct": round(fl_cov * 100, 1), "reasons": fl_reasons, "blockers": fl_block}

        # 6. narrative_catalyst
        n_reasons: list[str] = []
        n_block: list[str] = []
        ev_obj = (evidence_by_ticker or {}).get(tk) if isinstance(evidence_by_ticker, dict) else None
        ev_obj = ev_obj if isinstance(ev_obj, dict) else {}
        evf = ev_obj.get("features") if isinstance(ev_obj.get("features"), dict) else {}
        ev_cat = _num(evf.get("catalyst_count"))
        ev_risk = _num(evf.get("catalyst_risk_count"))
        ctx_cat = int(_num(c.get("discover_catalysts")) or 0)
        ctx_risk = int(_num(c.get("discover_risks")) or 0)
        broker_up = max(int(_num(c.get("broker_upgrades")) or 0), int(_num(f.get("broker_upgrades")) or 0))
        broker_dn = max(int(_num(c.get("broker_downgrades")) or 0), int(_num(f.get("broker_downgrades")) or 0))
        matched = c.get("matched_events") if isinstance(c.get("matched_events"), list) else []
        pos_events = sum(1 for ev in matched if isinstance(ev, dict) and str(ev.get("polarity") or "").lower() in ("positive", "bullish", "catalyst"))
        neg_events = sum(1 for ev in matched if isinstance(ev, dict) and str(ev.get("polarity") or "").lower() in ("negative", "bearish", "risk"))
        cat_n = max(ctx_cat + pos_events, int(ev_cat or 0))
        risk_n = max(ctx_risk + neg_events, int(ev_risk or 0))
        ind_tail = c.get("industry_tailwind")
        disclosure = _num(f.get("disclosure_quality")) if f.get("disclosure_quality") is not None else _num(evf.get("disclosure_quality"))
        ev_catalysts = ev_obj.get("catalysts") if isinstance(ev_obj.get("catalysts"), list) else []
        feeds = bool(
            c.get("feeds_fetched")
            or f.get("catalyst_feeds_fetched")
            or evf.get("catalyst_feeds_fetched")
            or ev_catalysts
            or disclosure is not None
        )
        if cat_n > 0:
            n_reasons.append(f"catalysts={cat_n}")
        if broker_up > 0:
            n_reasons.append(f"broker_upgrades={broker_up}")
        if disclosure is not None and disclosure > 0:
            n_reasons.append("filings_or_concall_disclosed")
        if ind_tail == 1 and (cat_n > 0 or broker_up > 0):
            n_reasons.append("industry_tailwind_confirmed")
        if risk_n > 0 and cat_n == 0 and broker_up == 0:
            n_block.append("negative_catalyst_only")
        if broker_dn > 0 and broker_up == 0:
            n_block.append("broker_downgrade_only")
        if codes & {"GOVERNANCE_RISK", "CORP_ACTION_SUSPECT"}:
            n_block.append("governance_or_corp_action_flag")
        n_member = bool(feeds and n_reasons and not n_block)
        n_score = 0.0
        if feeds:
            n_score = _clamp(
                min(60, cat_n * 20)
                + min(15, broker_up * 10)
                + (10 if (disclosure is not None and disclosure > 0) else 0)
                + (15 if ind_tail == 1 else 0)
                - min(40, risk_n * 15)
                - min(20, broker_dn * 10)
                + 25
            )
        lens_detail["narrative_catalyst"] = {"member": n_member, "score": round(n_score, 1), "coverage_pct": 100.0 if feeds else 0.0, "reasons": n_reasons, "blockers": n_block}

        members = [l for l in LENS_ORDER if lens_detail[l]["member"]]
        scores = {l: lens_detail[l]["score"] for l in members}
        best = max(members, key=lambda l: lens_detail[l]["score"]) if members else ""
        max_s = max(scores.values()) if scores else 0.0
        present_count = sum(1 for l in LENS_ORDER if lens_detail[l]["coverage_pct"] > 0)
        confidence = "HIGH" if len(members) >= 2 and present_count >= 4 else ("MEDIUM" if len(members) >= 1 or present_count >= 3 else "LOW")
        gate = (gates or {}).get(tk, {}) if isinstance(gates, dict) else {}
        missing = []
        for l in LENS_ORDER:
            if lens_detail[l]["coverage_pct"] == 0:
                missing.append(l)
        out[tk] = {
            "ticker": tk,
            "eligible": bool(gate.get("eligible", True)),
            "gate_reasons": list(gate.get("gate_reasons") or []),
            "lenses": lens_detail,
            "lens_membership": members,
            "lens_scores": scores,
            "best_lens": best,
            "max_lens_score": round(max_s, 1),
            "confidence": confidence,
            "missing": missing[:6],
        }
    return out


def discover_candidates(
    rows: list[dict[str, Any]],
    *,
    context: dict[str, Any] | None = None,
    asm_data: dict[str, Any] | None = None,
    tech_by_ticker: dict[str, dict[str, Any]] | None = None,
    pead_scores: dict[str, float] | None = None,
    scorecard: dict[str, Any] | None = None,
    regime: dict[str, Any] | None = None,
    sector_rotation: list[dict[str, Any]] | None = None,
    red_flags_by_ticker: dict[str, list[dict[str, Any]]] | None = None,
    evidence_by_ticker: dict[str, Any] | None = None,
    min_adv_cr: float = 2.0,
) -> dict[str, Any]:
    errors: list[str] = []
    clean_rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows or []:
        if not isinstance(row, dict):
            errors.append("skipped non-dict candidate row")
            continue
        tk = _ticker_of(row)
        if not tk:
            errors.append("skipped candidate row without ticker")
            continue
        if tk in seen:
            continue
        seen.add(tk)
        clean_rows.append(row)
    gates = evaluate_hard_gates(clean_rows, asm_data=asm_data, tech_by_ticker=tech_by_ticker, context=context, min_adv_cr=min_adv_cr)
    per_t = evaluate_lens_scores(
        clean_rows, evidence_by_ticker=evidence_by_ticker, context=context, pead_scores=pead_scores,
        scorecard=scorecard, gates=gates, regime=regime, sector_rotation=sector_rotation,
        red_flags_by_ticker=red_flags_by_ticker,
    )
    lens_members: dict[str, list[dict[str, Any]]] = {l: [] for l in LENS_ORDER}
    gate_counts: Counter[str] = Counter()
    union: list[tuple[str, dict[str, Any]]] = []
    for tk, rec in per_t.items():
        for gr in rec.get("gate_reasons") or []:
            gate_counts[gr] += 1
        if rec.get("eligible"):
            for l in rec.get("lens_membership") or []:
                lens_members[l].append({"ticker": tk, "score": rec["lenses"][l]["score"], "reasons": rec["lenses"][l]["reasons"][:4], "coverage_pct": rec["lenses"][l]["coverage_pct"]})
            if rec.get("lens_membership"):
                union.append((tk, rec))
    for l in LENS_ORDER:
        lens_members[l].sort(key=lambda x: (-float(x["score"]), x["ticker"]))
    union.sort(key=lambda kv: (-len(kv[1]["lens_membership"]), -float(kv[1]["max_lens_score"]), -float((pead_scores or {}).get(kv[0], 0.0)), kv[0]))
    return {
        "schema_version": 1,
        "universe_size": len(clean_rows),
        "eligible_count": sum(1 for r in per_t.values() if r.get("eligible")),
        "excluded_count": sum(1 for r in per_t.values() if not r.get("eligible")),
        "union_size": len(union),
        "lens_counts": {l: len(lens_members[l]) for l in LENS_ORDER},
        "gate_counts": dict(gate_counts.most_common()),
        "lenses": {l: {"label": LENS_LABELS[l], "members": lens_members[l], "top": lens_members[l][:5]} for l in LENS_ORDER},
        "candidates": per_t,
        "union_members": [tk for tk, _ in union],
        "errors": errors,
    }


def compact_discovery(disc: dict[str, Any]) -> dict[str, Any]:
    """Compact state-safe discovery summary (<= ~20KB)."""
    if not isinstance(disc, dict):
        return {}
    members = {}
    for tk, rec in (disc.get("candidates") or {}).items():
        membership = list(rec.get("lens_membership") or [])
        top = sorted((rec.get("lens_scores") or {}).items(), key=lambda kv: -float(kv[1]))[:3]
        members[tk] = {
            "eligible": bool(rec.get("eligible")),
            "gate_reasons": list(rec.get("gate_reasons") or [])[:4],
            "lenses": membership,
            "scores": {k: round(float(v), 1) for k, v in top},
            "confidence": rec.get("confidence", "LOW"),
            "missing": list(rec.get("missing") or [])[:4],
        }
    lens_tops: dict[str, list[dict[str, Any]]] = {}
    for l in LENS_ORDER:
        top_items = ((disc.get("lenses") or {}).get(l) or {}).get("top") or []
        lens_tops[l] = [
            {"ticker": str(x.get("ticker") or ""), "score": round(float(x.get("score") or 0.0), 1)}
            for x in top_items[:3] if isinstance(x, dict) and x.get("ticker")
        ]
    return {
        "universe_size": disc.get("universe_size", 0),
        "eligible_count": disc.get("eligible_count", 0),
        "excluded_count": disc.get("excluded_count", 0),
        "union_size": disc.get("union_size", 0),
        "lens_counts": disc.get("lens_counts") or {},
        "lens_tops": lens_tops,
        "gate_counts": disc.get("gate_counts") or {},
        "members": members,
        "errors": list(disc.get("errors") or [])[:10],
    }


def pick_snapshot_slate(
    rows: list[dict[str, Any]],
    discovery: dict[str, Any],
    *,
    max_snaps: int,
    recently_seen: set[str] | None = None,
    excluded_rows: list[dict[str, Any]] | None = None,
    pool_tag_by_t: dict[str, str] | None = None,
    pead_scores: dict[str, float] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Select deep-dive candidates by lens diversity, gates, freshness and PEAD without breaking tiers."""
    logs: list[str] = []
    seen_recent = recently_seen or set()
    cands_map = (discovery or {}).get("candidates") or {}
    tags = pool_tag_by_t or {}

    def _key(r: dict[str, Any]) -> tuple[float, float, float, float]:
        tk = _ticker_of(r)
        rec = cands_map.get(tk) if isinstance(cands_map.get(tk), dict) else {}
        return (
            1.0 if rec.get("eligible", True) else 0.0,
            float(len(rec.get("lens_membership") or [])),
            float(rec.get("max_lens_score") or 0.0),
            float((pead_scores or {}).get(tk, 0.0)) if pead_scores else float(r.get("rank_score") or 0.0),
        )

    def _sort(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return sorted(items, key=_key, reverse=True)

    eligible_rows = [r for r in rows if (cands_map.get(_ticker_of(r), {}) or {}).get("eligible", True)]
    if excluded_rows:
        # keep excluded rows as backfill only
        pass
    fresh_active = _sort([r for r in eligible_rows if _ticker_of(r) not in seen_recent and tags.get(_ticker_of(r)) == "ACTIVE_SETUP"])
    fresh_rev = _sort([r for r in eligible_rows if _ticker_of(r) not in seen_recent and tags.get(_ticker_of(r)) != "ACTIVE_SETUP"])
    seen_active = _sort([r for r in eligible_rows if _ticker_of(r) in seen_recent and tags.get(_ticker_of(r)) == "ACTIVE_SETUP"])
    seen_rev = _sort([r for r in eligible_rows if _ticker_of(r) in seen_recent and tags.get(_ticker_of(r)) != "ACTIVE_SETUP"])
    picked: list[dict[str, Any]] = []
    picked_t: set[str] = set()
    covered_lenses: set[str] = set()

    def _take(src: list[dict[str, Any]], cap: int, *, diversity: bool = False) -> None:
        nonlocal picked
        for item in src:
            if len(picked) >= max_snaps or cap <= 0:
                break
            tk = _ticker_of(item)
            if not tk or tk in picked_t:
                continue
            rec = cands_map.get(tk) or {}
            lenses = set(rec.get("lens_membership") or [])
            if diversity and lenses and lenses.issubset(covered_lenses):
                continue
            picked.append(item)
            picked_t.add(tk)
            covered_lenses.update(lenses)
            cap -= 1

    # Reserve diversity budget first (1 slot at 4 snaps, 2 slots at 6+), then fill tiers.
    reserve = (1 if max_snaps >= 4 else 0) + (1 if max_snaps >= 6 else 0)
    base_budget = max(1, max_snaps - reserve)
    _take(fresh_active, min(3, base_budget))
    _take(fresh_rev, min(2, base_budget - len(picked)))
    if len(picked) < base_budget:
        _take(fresh_active + fresh_rev, base_budget - len(picked))

    # One or more unrepresented-lens picks while diversity budget remains.
    diversity_picks = 0
    all_ordered = fresh_active + fresh_rev + seen_active + seen_rev
    while len(picked) < max_snaps and diversity_picks < reserve:
        chosen = None
        for item in all_ordered:
            tk = _ticker_of(item)
            if not tk or tk in picked_t:
                continue
            rec = cands_map.get(tk) or {}
            lenses = set(rec.get("lens_membership") or [])
            if lenses and (lenses - covered_lenses):
                chosen = item
                break
        if chosen is None:
            break
        tk = _ticker_of(chosen)
        rec = cands_map.get(tk) or {}
        picked.append(chosen)
        picked_t.add(tk)
        covered_lenses.update(set(rec.get("lens_membership") or []))
        diversity_picks += 1

    _take(all_ordered, max_snaps - len(picked))
    if len(picked) < max_snaps and excluded_rows:
        before = len(picked)
        _take(_sort(excluded_rows), max_snaps - len(picked))
        if len(picked) > before:
            logs.append(f"[discovery] Backfilled {len(picked) - before} excluded ticker(s) because clean pool was smaller than {max_snaps}")
    return picked, logs
