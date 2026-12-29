"""Multi-axis, sector-relative evidence scorecard (no single action grade).

Design:
- Axes: quality, valuation, growth, momentum, money_flow, narrative, risk (safety).
- Percentiles: sector-relative when >=5 sector peers; 50/50 sector+pool blend for
  3-4 peers; otherwise pool. Basis/peer_count recorded per component.
- Missing data shrinks axis scores toward neutral 50 and lowers coverage/confidence;
  components absent from the entire pool are excluded from the denominator.
- Composite is diagnostic only and coverage-shrunk; it is never an action threshold.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from typing import Any

AXES: tuple[str, ...] = ("quality", "valuation", "growth", "momentum", "money_flow", "narrative", "risk")

EXPECTED_COMPONENTS: dict[str, tuple[str, ...]] = {
    "quality": ("durability", "roe", "roce", "piotroski", "debt_equity", "promoter_pledge", "opm_stability"),
    "valuation": ("valuation_score", "pe_ttm", "pe_vs_history", "pe_vs_industry", "zone_discount"),
    "growth": ("pat_qtr_yoy", "pat_fy_yoy", "rev_yoy", "rev_qtr_yoy", "opm_change", "ocf_yoy"),
    "momentum": ("momentum_score", "rs_1m", "rs_3m", "pct_dma50", "pct_dma200", "ret_1m", "fall_from_52w", "macd_positive"),
    "money_flow": ("delivery_trend", "delivery_pct", "fii_qoq", "mf_qoq", "mf_holding_3m", "promoter_qoq", "insider_net_buy", "deals_net_buy"),
    "narrative": ("positive_catalysts", "negative_catalysts", "broker_upgrades", "broker_downgrades", "news_reaction", "industry_tailwind", "disclosure_quality"),
    "risk": ("atr", "gap_risk", "liquidity", "flag_risk", "surveillance", "corp_action_suspect", "binary_event_near"),
}

_BFSI_EXEMPT: frozenset[str] = frozenset({"debt_equity", "piotroski", "ocf_yoy", "opm_change", "opm_stability"})

_NORM_ALIASES: dict[str, tuple[str, ...]] = {
    "durability": ("Durability Score", "Trendlyne Durability Score"),
    "roe": ("ROE Annual %", "ROE Ann %", "ROE Ann  %"),
    "roce": ("ROCE Annual %", "ROCE Ann %", "ROCE Ann  %"),
    "piotroski": ("Piotroski Score",),
    "debt_equity": ("Debt/Equity", "Debt to Equity", "Total Debt to Total Equity Annual"),
    "promoter_pledge": ("Prom Pledge Qtr%", "Promoter Pledge %", "Pledge %"),
    "valuation_score": ("Valuation Score", "Trendlyne Valuation Score"),
    "pe_ttm": ("PE TTM", "PE TTM Price to Earnings"),
    "pe_3y": ("PE 3Yr Average", "PE 3Yr Avg"),
    "pe_5y": ("PE 5Yr Average", "PE 5Yr Avg"),
    "pe_10y": ("PE 10Yr Average", "PE 10Yr Avg"),
    "industry_pe": ("Industry PE TTM", "Industry PE"),
    "pat_qtr_yoy": ("PAT YoY Gr  Qtr%", "PAT YoY Gr Qtr%", "Net Profit Qtr Growth YoY %", "Net Profit QoQ Growth %" if False else "PAT YoY Gr Qtr%"),
    "pat_fy_yoy": ("Net Profit Annual YoY Growth %", "Net Profit YoY Growth %", "PAT YoY Gr FY%"),
    "rev_yoy": ("Revenue YoY Growth %", "Revenue Growth Annual YoY %", "Rev Growth Ann YoY %", "Rev YoY Gr Qtr%", "Revenue Growth Qtr YoY %"),
    "rev_qtr_yoy": ("Rev YoY Gr Qtr%", "Revenue Growth Qtr YoY %", "Revenue QoQ Growth %"),
    "opm_change": ("Operating Profit Qtr Margin% YoY Change", "Operating Profit Qtr Margin % YoY Change"),
    "ocf_yoy": ("Operating Cash Flow YoY Growth %", "OCF YoY Growth %"),
    "momentum_score": ("Momentum Score", "Trendlyne Momentum Score"),
    "market_cap": ("Market Cap", "Market Capitalization"),
    "sector": ("Sector", "Sector Name"),
    "industry": ("Industry", "Industry Name"),
    "stock_name": ("Stock", "Stock Name", "stock_name", "Name"),
}

# Remove accidental duplicate alias guard from above (explicit clean list)
_NORM_ALIASES["pat_qtr_yoy"] = ("PAT YoY Gr  Qtr%", "PAT YoY Gr Qtr%", "Net Profit Qtr Growth YoY %")


def _norm_key(k: str) -> str:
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


def _lookup(row: dict[str, Any], name: str) -> float | None:
    aliases = _NORM_ALIASES.get(name, (name,))
    norm = {_norm_key(k): v for k, v in (row or {}).items() if isinstance(k, str)}
    for alias in aliases:
        val = _num(norm.get(_norm_key(alias)))
        if val is not None:
            return val
    return None


def _lookup_text(row: dict[str, Any], name: str) -> str | None:
    aliases = _NORM_ALIASES.get(name, (name,))
    norm = {_norm_key(k): v for k, v in (row or {}).items() if isinstance(k, str)}
    for alias in aliases:
        val = norm.get(_norm_key(alias))
        if val not in (None, ""):
            return str(val)
    return None


def _is_bfsi(sector: str, industry: str, features: dict[str, Any] | None = None) -> bool:
    if features and bool(features.get("is_bfsi")):
        return True
    txt = f"{sector} {industry}".lower()
    return bool(re.search(r"\b(bank|banking|nbfc|financial services|insurance|broking|housing finance|amc|asset management|microfinance)\b", txt))


def _ctx_technical(ctx: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(ctx, dict):
        return {}
    snap = ctx.get("snapshot") if isinstance(ctx.get("snapshot"), dict) else {}
    ut = ctx.get("upstox_tech") if isinstance(ctx.get("upstox_tech"), dict) else snap.get("upstox_tech")
    return ut if isinstance(ut, dict) else {}


def _flag_codes(flags: list[Any]) -> list[str]:
    out = []
    for f in flags or []:
        if isinstance(f, dict) and f.get("code"):
            out.append(str(f["code"]))
        elif isinstance(f, str):
            out.append(f)
    return out


def _features_from_legacy_bundle(row: dict[str, Any], ctx: dict[str, Any]) -> tuple[dict[str, Any], list[Any], list[str]]:
    """Fallback extraction from raw row + old bundle-shaped context."""
    r = dict(row or {})
    if isinstance(r.get("metrics"), dict):
        r.update(r["metrics"])
    c = ctx if isinstance(ctx, dict) else {}
    ut = _ctx_technical(c)
    snap = c.get("snapshot") if isinstance(c.get("snapshot"), dict) else {}
    feats: dict[str, Any] = {}
    for key in ("durability", "roe", "roce", "piotroski", "debt_equity", "promoter_pledge", "valuation_score", "pe_ttm", "pe_3y", "pe_5y", "pe_10y", "industry_pe", "pat_qtr_yoy", "pat_fy_yoy", "rev_yoy", "rev_qtr_yoy", "opm_change", "ocf_yoy", "momentum_score", "market_cap"):
        val = _lookup(r, key)
        if val is not None:
            feats[key] = val
    for fk, ut_keys in (
        ("ltp", ("ltp",)),
        ("rs_1m", ("rs_vs_nifty_1m", "rs_1m_pct")),
        ("rs_3m", ("rs_vs_nifty_3m",)),
        ("pct_dma50", ("pct_vs_dma50",)),
        ("pct_dma200", ("pct_vs_dma200",)),
        ("ret_1m", ("ret_1m_pct",)),
        ("vol_ratio_20d", ("vol_ratio_20d",)),
        ("atr_14_pct", ("atr_14_pct",)),
        ("avg_tv_cr_20d", ("avg_tv_cr_20d",)),
        ("max_gap_down_20d_pct", ("max_gap_down_20d_pct",)),
        ("high_52w", ("high_52w",)),
        ("swing_signal", ("swing_signal",)),
        ("corp_action_suspect", ("corp_action_suspect",)),
    ):
        for uk in ut_keys:
            if uk in ut and ut[uk] is not None:
                feats[fk] = ut[uk]
                break
    if "fall_from_52w" in ut:
        feats["fall_from_52w_pct"] = _num(ut.get("fall_from_52w"))
    deliv = c.get("delivery") if isinstance(c.get("delivery"), dict) else snap.get("delivery")
    if isinstance(deliv, dict):
        feats["delivery_chg_pp"] = deliv.get("delivery_chg_pp")
        feats["delivery_pct"] = deliv.get("latest_delivery_pct") or deliv.get("delivery_pct")
        feats["delivery_rising"] = deliv.get("rising")
    sh = c.get("shareholding") if isinstance(c.get("shareholding"), dict) else snap.get("shareholding")
    if isinstance(sh, dict):
        feats["fii_qoq"] = sh.get("fii_qoq_change")
        feats["mf_qoq"] = sh.get("mf_qoq_change")
        feats["promoter_qoq"] = sh.get("promoter_qoq_change")
        feats["promoter_pledge"] = sh.get("promoter_pledge_pct", feats.get("promoter_pledge"))
    flags = c.get("red_flags") if isinstance(c.get("red_flags"), list) else (r.get("red_flags") if isinstance(r.get("red_flags"), list) else [])
    sources = [str(x) for x in (c.get("sources") or [])] if isinstance(c.get("sources"), list) else []
    if ut:
        sources.append("upstox")
    if isinstance(deliv, dict):
        sources.append("delivery")
    if isinstance(sh, dict):
        sources.append("shareholding")
    return feats, flags, sources


def extract_components(
    row: dict[str, Any],
    ctx: dict[str, Any] | None = None,
    *,
    evidence: dict[str, Any] | None = None,
) -> tuple[dict[str, dict[str, float]], list[Any], list[str], list[str]]:
    """Extract directional component values per axis (higher = better).

    Returns (components, flags, sources, missing_hint).
    """
    ev = evidence if isinstance(evidence, dict) else None
    if ev is not None:
        feats = dict(ev.get("features") or {})
        if isinstance(ev.get("metrics"), dict):
            for k, v in ev["metrics"].items():
                feats.setdefault(k, v)
        flags = list(ev.get("flags") or [])
        sources = [str(x) for x in (ev.get("sources") or [])]
        # If evidence lacks canonical features but has legacy row context, enrich
        if not feats and ctx:
            feats, flags2, sources2 = _features_from_legacy_bundle(row, ctx)
            flags = flags or flags2
            sources = sources or sources2
    else:
        feats, flags, sources = _features_from_legacy_bundle(row, ctx or {})
    out: dict[str, dict[str, float]] = {a: {} for a in AXES}
    missing: list[str] = []

    def add(axis: str, name: str, val: Any, *, higher_is_better: bool = True) -> None:
        num = _num(val)
        if num is None or not math.isfinite(num):
            return
        out[axis][name] = num if higher_is_better else -num

    # ---- Quality ----
    add("quality", "durability", feats.get("durability"))
    add("quality", "roe", feats.get("roe"))
    add("quality", "roce", feats.get("roce"))
    add("quality", "piotroski", feats.get("piotroski"))
    if feats.get("debt_equity") is not None:
        add("quality", "debt_equity", feats.get("debt_equity"), higher_is_better=False)
    add("quality", "promoter_pledge", feats.get("promoter_pledge"), higher_is_better=False)
    if feats.get("opm_stability") is not None:
        add("quality", "opm_stability", feats.get("opm_stability"))

    # ---- Valuation ----
    add("valuation", "valuation_score", feats.get("valuation_score"))
    pe = _num(feats.get("pe_ttm"))
    if pe is not None and pe > 0:
        add("valuation", "pe_ttm", pe, higher_is_better=False)
        avg_pe = None
        for k in ("pe_5y", "pe_3y", "pe_10y"):
            avg_pe = _num(feats.get(k))
            if avg_pe is not None:
                break
        if avg_pe is not None and avg_pe > 0:
            out["valuation"]["pe_vs_history"] = avg_pe / pe
        ind_pe = _num(feats.get("industry_pe"))
        if ind_pe is not None and ind_pe > 0:
            out["valuation"]["pe_vs_industry"] = ind_pe / pe
    if feats.get("zone_discount") is not None:
        add("valuation", "zone_discount", feats.get("zone_discount"))

    # ---- Growth ----
    add("growth", "pat_qtr_yoy", feats.get("pat_qtr_yoy"))
    add("growth", "pat_fy_yoy", feats.get("pat_fy_yoy"))
    add("growth", "rev_yoy", feats.get("rev_yoy"))
    add("growth", "rev_qtr_yoy", feats.get("rev_qtr_yoy"))
    add("growth", "opm_change", feats.get("opm_change"))
    add("growth", "ocf_yoy", feats.get("ocf_yoy"))

    # ---- Momentum ----
    mom = _num(feats.get("momentum_score"))
    add("momentum", "momentum_score", mom)
    rs1 = _num(feats.get("rs_1m"))
    add("momentum", "rs_1m", rs1)
    add("momentum", "rs_3m", feats.get("rs_3m"))
    add("momentum", "pct_dma50", feats.get("pct_dma50"))
    add("momentum", "pct_dma200", feats.get("pct_dma200"))
    add("momentum", "ret_1m", feats.get("ret_1m"))
    fall = _num(feats.get("fall_from_52w_pct") if feats.get("fall_from_52w_pct") is not None else feats.get("fall_from_52w"))
    if fall is None and feats.get("high_52w") and feats.get("ltp") and _num(feats.get("high_52w")) and _num(feats.get("ltp")):
        fall = max(0.0, (float(feats["high_52w"]) - float(feats["ltp"])) / float(feats["high_52w"]) * 100.0)
    if fall is not None:
        add("momentum", "fall_from_52w", fall, higher_is_better=False)
    if feats.get("macd") is not None and feats.get("macd_signal") is not None:
        m, ms = _num(feats.get("macd")), _num(feats.get("macd_signal"))
        if m is not None and ms is not None:
            out["momentum"]["macd_positive"] = 1.0 if m > ms else 0.0

    # ---- Money flow ----
    dt = _num(feats.get("delivery_chg_pp") if feats.get("delivery_chg_pp") is not None else feats.get("delivery_trend"))
    if feats.get("delivery_rising") and dt is None:
        dt = 1.0
    add("money_flow", "delivery_trend", dt)
    add("money_flow", "delivery_pct", feats.get("delivery_pct"))
    add("money_flow", "fii_qoq", feats.get("fii_qoq"))
    add("money_flow", "mf_qoq", feats.get("mf_qoq"))
    add("money_flow", "mf_holding_3m", feats.get("mf_holding_change_3m"))
    add("money_flow", "promoter_qoq", feats.get("promoter_qoq"))
    insider_buys, insider_sells = _num(feats.get("insider_buy_count")), _num(feats.get("insider_sell_count"))
    if insider_buys is not None or insider_sells is not None:
        out["money_flow"]["insider_net_buy"] = (insider_buys or 0.0) - (insider_sells or 0.0)
    deals_buy, deals_sell = _num(feats.get("deals_buy_count")), _num(feats.get("deals_sell_count"))
    if deals_buy is not None or deals_sell is not None:
        out["money_flow"]["deals_net_buy"] = (deals_buy or 0.0) - (deals_sell or 0.0)
    elif feats.get("deals_net_buy") is not None:
        add("money_flow", "deals_net_buy", feats.get("deals_net_buy"))

    # ---- Narrative (only when feeds actually fetched/available) ----
    has_narrative_feeds = bool(
        feats.get("catalyst_feeds_fetched")
        or any(s in sources for s in ("filings", "market_events", "discover_alerts", "broker_actions", "snapshot"))
    )
    if has_narrative_feeds or "catalyst_count" in feats:
        pos_c = _num(feats.get("catalyst_count"))
        neg_c = _num(feats.get("catalyst_risk_count"))
        if pos_c is None and "catalyst_count" in feats:
            pos_c = 0.0
        if pos_c is not None:
            out["narrative"]["positive_catalysts"] = pos_c
        if neg_c is not None:
            out["narrative"]["negative_catalysts"] = neg_c
    add("narrative", "broker_upgrades", feats.get("broker_upgrades"))
    if feats.get("broker_downgrades") is not None:
        add("narrative", "broker_downgrades", feats.get("broker_downgrades"), higher_is_better=False)
    if feats.get("news_reaction_score") is not None:
        add("narrative", "news_reaction", feats.get("news_reaction_score"))
    if feats.get("industry_tailwind") is not None:
        add("narrative", "industry_tailwind", feats.get("industry_tailwind"))
    if feats.get("disclosure_quality") is not None:
        add("narrative", "disclosure_quality", feats.get("disclosure_quality"))

    # ---- Risk (safety: higher = safer) ----
    add("risk", "atr", feats.get("atr_14_pct"), higher_is_better=False)
    gap = _num(feats.get("max_gap_down_20d_pct"))
    if gap is not None:
        add("risk", "gap_risk", abs(gap), higher_is_better=False)
    add("risk", "liquidity", feats.get("avg_tv_cr_20d"))
    codes = _flag_codes(flags)
    if flags or sources:
        warn_pen = sum(2.0 if str(f.get("severity") or "") == "critical" else 1.0 for f in flags if isinstance(f, dict))
        out["risk"]["flag_risk"] = -warn_pen
    if "surveillance" in feats or "is_surveillance" in feats:
        surv = feats.get("surveillance") if feats.get("surveillance") is not None else feats.get("is_surveillance")
        out["risk"]["surveillance"] = -1.0 if surv in (True, 1, "1", "true", "True") else 0.0
    if "corp_action_suspect" in feats or "CORP_ACTION_SUSPECT" in codes:
        ca = bool(feats.get("corp_action_suspect")) or "CORP_ACTION_SUSPECT" in codes
        out["risk"]["corp_action_suspect"] = -1.0 if ca else 0.0
    if feats.get("binary_event_near") is not None or "BINARY_EVENT_NEAR" in codes:
        be = bool(feats.get("binary_event_near")) or "BINARY_EVENT_NEAR" in codes
        out["risk"]["binary_event_near"] = -1.0 if be else 0.0

    # missing hint for legacy row only
    if not feats:
        missing.append("features")
    return out, flags, sources, missing


def _percentile_map(values: list[tuple[str, float]]) -> dict[str, float]:
    if not values:
        return {}
    vals = sorted(v for _, v in values)
    n = len(vals)
    out: dict[str, float] = {}
    for tk, v in values:
        less = sum(1 for x in vals if x < v)
        eq = sum(1 for x in vals if x == v)
        out[tk] = round(100.0 * (less + 0.5 * eq) / n, 2)
    return out


def assess_candidates(
    rows: list[dict[str, Any]],
    *,
    evidence_by_ticker: dict[str, dict[str, Any]] | None = None,
    context_by_ticker: dict[str, dict[str, Any]] | None = None,
    red_flags_by_ticker: dict[str, list[dict[str, str]]] | None = None,
) -> dict[str, Any]:
    errors: list[str] = []
    ev_map = evidence_by_ticker if isinstance(evidence_by_ticker, dict) else {}
    ctx_map = context_by_ticker if isinstance(context_by_ticker, dict) else {}
    rf_map = red_flags_by_ticker if isinstance(red_flags_by_ticker, dict) else {}
    records: dict[str, dict[str, Any]] = {}
    for row in rows or []:
        if not isinstance(row, dict):
            errors.append("skipped non-dict candidate row")
            continue
        tk = str(row.get("ticker") or row.get("NSE Code") or row.get("nse_code") or "").strip().upper()
        if not tk:
            errors.append("skipped candidate row without ticker")
            continue
        if tk in records:
            continue
        ctx = ctx_map.get(tk) or {}
        ev = ev_map.get(tk)
        # merge explicit red_flags_by_ticker into flags
        if tk in rf_map and isinstance(rf_map[tk], list):
            if isinstance(ev, dict):
                ev = {**ev, "flags": list(rf_map[tk])}
            else:
                ctx = {**ctx, "red_flags": list(rf_map[tk])}
        comps, flags, sources, missing_hint = extract_components(row, ctx, evidence=ev)
        features = {}
        if isinstance(ev, dict) and isinstance(ev.get("features"), dict):
            features = ev["features"]
        sec = str(
            (ev or {}).get("sector")
            or _lookup_text(row, "sector")
            or _lookup_text(row, "industry")
            or features.get("sector")
            or ctx.get("sector")
            or ""
        ).strip().upper()
        ind = str((ev or {}).get("industry") or _lookup_text(row, "industry") or ctx.get("industry") or "").strip().upper()
        records[tk] = {
            "row": row,
            "sector": sec or "UNKNOWN",
            "industry": ind,
            "stock_name": str((ev or {}).get("stock_name") or _lookup_text(row, "stock_name") or ""),
            "components": comps,
            "flags": flags,
            "sources": sources,
            "missing": missing_hint,
            "bfsi": _is_bfsi(sec, ind, features),
        }

    # exported components: available for at least one ticker in pool
    exported: dict[str, set[str]] = {}
    not_exported: list[str] = []
    for axis in AXES:
        present: set[str] = set()
        for rec in records.values():
            present.update(rec["components"][axis].keys())
        exported[axis] = present
        not_exported.extend(f"{axis}.{c}" for c in EXPECTED_COMPONENTS[axis] if c not in present)
    include_qoq = any("pat_qoq" in rec["components"]["growth"] for rec in records.values())

    by_sector: dict[str, list[str]] = defaultdict(list)
    for tk, rec in records.items():
        if rec["sector"] != "UNKNOWN":
            by_sector[rec["sector"]].append(tk)

    # percentile lookup per axis/component: tk -> (pct, basis, peer_count)
    comp_pct: dict[str, dict[str, dict[str, tuple[float, str, int]]]] = defaultdict(lambda: defaultdict(dict))
    for axis in AXES:
        for comp in EXPECTED_COMPONENTS[axis]:
            all_vals = [(tk, rec["components"][axis][comp]) for tk, rec in records.items() if comp in rec["components"][axis]]
            if not all_vals:
                continue
            pool_map = _percentile_map(all_vals)
            assigned: set[str] = set()
            for sec, tks in by_sector.items():
                sec_vals = [(tk, records[tk]["components"][axis][comp]) for tk in tks if comp in records[tk]["components"][axis]]
                if len(sec_vals) < 3:
                    continue
                sec_map = _percentile_map(sec_vals)
                for tk, spct in sec_map.items():
                    if len(sec_vals) >= 5:
                        comp_pct[axis][comp][tk] = (spct, "sector", len(sec_vals))
                    else:
                        blended = round(0.5 * spct + 0.5 * pool_map[tk], 2)
                        comp_pct[axis][comp][tk] = (blended, "sector_blend", len(sec_vals))
                    assigned.add(tk)
            for tk, _v in all_vals:
                if tk not in assigned:
                    comp_pct[axis][comp][tk] = (pool_map[tk], "pool", len(all_vals))

    stocks: dict[str, Any] = {}
    for tk, rec in records.items():
        axis_out: dict[str, Any] = {}
        total_present = 0
        total_expected = 0
        for axis in AXES:
            axis_expected = [c for c in EXPECTED_COMPONENTS[axis] if c in exported[axis]]
            if axis == "growth" and include_qoq:
                axis_expected.append("qtr_accel")
            if rec["bfsi"]:
                axis_expected = [c for c in axis_expected if c not in _BFSI_EXEMPT]
            if not axis_expected:
                axis_out[axis] = {
                    "score": None, "raw_percentile": None, "coverage_pct": 0.0,
                    "basis": "unavailable", "peer_count": 0, "components": {},
                    "excluded_components": [],
                }
                continue
            comps: dict[str, Any] = {}
            pct_vals: list[float] = []
            bases: list[str] = []
            peers: list[int] = []
            excluded: list[str] = [c for c in EXPECTED_COMPONENTS[axis] if rec["bfsi"] and c in _BFSI_EXEMPT]
            for comp in axis_expected:
                total_expected += 1
                if comp == "qtr_accel":
                    pq, pf = rec["components"]["growth"].get("pat_qtr_yoy"), rec["components"]["growth"].get("pat_fy_yoy")
                    if pq is None or pf is None:
                        continue
                    # derived acceleration percentile relative to pool
                    accel_vals = []
                    for t2, r2 in records.items():
                        q2, f2 = r2["components"]["growth"].get("pat_qtr_yoy"), r2["components"]["growth"].get("pat_fy_yoy")
                        if q2 is not None and f2 is not None:
                            accel_vals.append((t2, q2 - f2))
                    pmap = _percentile_map(accel_vals)
                    if tk not in pmap:
                        continue
                    pct, basis, peer = pmap[tk], "pool", len(accel_vals)
                    raw_val = pq - pf
                    name = comp
                else:
                    if comp not in rec["components"][axis]:
                        continue
                    info = comp_pct[axis][comp].get(tk)
                    if info is None:
                        continue
                    pct, basis, peer = info
                    raw_val = rec["components"][axis][comp]
                    name = comp
                total_present += 1
                pct_vals.append(pct)
                bases.append(basis)
                peers.append(peer)
                comps[name] = {"value": round(raw_val, 4), "percentile": pct, "basis": basis, "peer_count": peer}
            n_present = len(pct_vals)
            coverage = (n_present / len(axis_expected)) if axis_expected else 0.0
            if n_present == 0:
                axis_out[axis] = {
                    "score": None, "raw_percentile": None, "coverage_pct": 0.0,
                    "basis": "none", "peer_count": 0, "components": comps,
                    "excluded_components": excluded,
                }
                continue
            raw_axis = sum(pct_vals) / n_present
            shrunk = 50.0 + (raw_axis - 50.0) * coverage
            basis_major = Counter(bases).most_common(1)[0][0] if bases else "pool"
            axis_out[axis] = {
                "score": round(shrunk, 2),
                "raw_percentile": round(raw_axis, 2),
                "coverage_pct": round(coverage * 100.0, 1),
                "basis": basis_major,
                "peer_count": sorted(peers)[len(peers) // 2] if peers else 0,
                "components": comps,
                "excluded_components": excluded,
            }
        overall_cov = (total_present / total_expected) if total_expected else 0.0
        avail = [a["score"] for a in axis_out.values() if a["score"] is not None]
        composite = None
        composite_raw = None
        if overall_cov >= 0.35 and len(avail) >= 3:
            composite_raw = round(sum(avail) / len(avail), 2)
            composite = round(50.0 + (composite_raw - 50.0) * overall_cov, 2)
        confidence = "HIGH" if overall_cov >= 0.70 else ("MEDIUM" if overall_cov >= 0.40 else "LOW")
        conflicts: list[dict[str, Any]] = []
        q = axis_out["quality"]["score"]
        v = axis_out["valuation"]["score"]
        g = axis_out["growth"]["score"]
        m = axis_out["momentum"]["score"]
        fl = axis_out["money_flow"]
        rk = axis_out["risk"]["score"]
        if v is not None and q is not None and v >= 70 and q <= 40:
            conflicts.append({"code": "VALUE_HIGH_QUALITY_LOW", "detail": f"valuation {v} high but quality {q} low"})
        if m is not None and fl["score"] is not None and m >= 70 and fl["score"] <= 40 and fl["coverage_pct"] >= 40:
            conflicts.append({"code": "MOMENTUM_HIGH_FLOW_LOW", "detail": f"momentum {m} high but money_flow {fl['score']} weak"})
        if g is not None and rk is not None and g >= 70 and rk <= 35:
            conflicts.append({"code": "GROWTH_HIGH_RISK_HIGH", "detail": f"growth {g} high but risk-safety {rk} low"})
        stocks[tk] = {
            "ticker": tk,
            "stock_name": rec["stock_name"],
            "sector": rec["sector"],
            "bfsi": rec["bfsi"],
            "axes": axis_out,
            "overall_coverage_pct": round(overall_cov * 100.0, 1),
            "confidence": confidence,
            "composite_raw": composite_raw,
            "composite_score": composite,
            "axis_conflicts": conflicts,
            "flags": rec["flags"],
            "sources": rec["sources"],
            "missing_components": rec["missing"],
        }

    return {
        "stocks": stocks,
        "universe_size": len(records),
        "axis_order": list(AXES),
        "not_exported_components": sorted(not_exported),
        "errors": errors,
        "note": "Axis scores are sector-relative percentiles shrunk toward 50 for missing data. Composite is coverage-shrunk diagnostic only; never an action or lens threshold.",
    }
