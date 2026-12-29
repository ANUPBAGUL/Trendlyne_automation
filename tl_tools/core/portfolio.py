"""Local real-portfolio loader & exposure calculator for deterministic sizing.

Honesty contract:
- Reads ONLY the user's local, gitignored `data/portfolio.json`.
- Never fabricates holdings, cash balances, or drawdowns when unconfigured.
- When `data/portfolio.json` is absent or empty, `configured=False` and all
  unprovided balance/drawdown fields remain `None`.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
from datetime import date, timedelta
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

DEFAULT_PORTFOLIO_PATH = Path(__file__).resolve().parents[2] / "data" / "portfolio.json"
SCHEMA_VERSION = 2
_THESIS_ID_RE = re.compile(r"^[A-Za-z0-9._:-]+$")

DEFAULT_RISK_PER_TRADE_PCT = 0.75
DEFAULT_MAX_SINGLE_WEIGHT_PCT = 10.0
DEFAULT_MAX_SECTOR_WEIGHT_PCT = 25.0
DEFAULT_MAX_POSITIONS = 15
DEFAULT_MIN_CASH_PCT = 10.0
DEFAULT_MAX_CLUSTER_WEIGHT_PCT = 35.0
DEFAULT_MAX_PORTFOLIO_HEAT_PCT = 4.0

_CLUSTER_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("BFSI", ("bank", "banking", "banks", "nbfc", "insurance", "housing finance", "amc", "asset management", "broking", "brokerage", "microfinance", "financial services", "finance", "capital markets")),
    ("IT", ("software", "information technology", "it services", "it consulting", "technology", "tech", "saas", "internet")),
    ("PHARMA", ("pharma", "pharmaceutical", "pharmaceuticals", "healthcare", "hospital", "diagnostic", "biotech", "life sciences")),
    ("AUTO", ("auto", "automobile", "automobiles", "auto ancillary", "auto components", "tyre", "tires", "commercial vehicle")),
    ("METALS", ("metal", "metals", "mining", "steel", "iron", "aluminium", "aluminum", "copper", "zinc", "coal", "graphite")),
    ("ENERGY", ("oil", "gas", "refinery", "petrochemical", "energy", "power", "utilities")),
    ("CHEMICALS", ("chemical", "chemicals", "fertilizer", "fertiliser", "agrochemical")),
    ("REALTY", ("realty", "real estate", "property")),
    ("TELECOM", ("telecom", "telecommunication")),
    ("CONSUMER", ("fmcg", "consumer", "retail", "food", "beverage", "textile", "apparel", "hotel", "media", "tobacco")),
    ("CAPITAL_GOODS", ("capital goods", "engineering", "machinery", "defence", "defense", "infrastructure", "construction", "cement")),
)


def sector_cluster(sector: str) -> str:
    """Deterministic static correlation-proxy cluster for a sector/industry label."""
    raw = re.sub(r"[^a-z0-9 ]+", " ", str(sector or "").lower())
    txt = re.sub(r"\s+", " ", raw).strip()
    if not txt:
        return "UNKNOWN"
    if txt in ("it", "it services"):
        return "IT"
    for cluster, keywords in _CLUSTER_KEYWORDS:
        for kw in keywords:
            if re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", txt):
                return cluster
    return "OTHER"


def evaluate_portfolio_kill_switch(
    portfolio: dict[str, Any] | None,
    regime: dict[str, Any] | None = None,
    market_pulse: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Deterministic GREEN/AMBER/RED portfolio drawdown & regime kill-switch."""
    p = portfolio if isinstance(portfolio, dict) else {}
    r = regime if isinstance(regime, dict) else {}
    mp = market_pulse if isinstance(market_pulse, dict) else {}
    dd_raw = p.get("current_drawdown_pct")
    if dd_raw is None:
        dd_raw = p.get("drawdown_pct")
    try:
        dd = float(dd_raw) if dd_raw is not None and not isinstance(dd_raw, bool) else None
    except (TypeError, ValueError):
        dd = None
    if dd is not None:
        dd = max(0.0, min(100.0, abs(dd)))
    stance = str(r.get("stance") or "").strip().upper()
    sub = str(r.get("sub_regime") or "").strip().upper()
    vix_raw = r.get("india_vix") if r.get("india_vix") is not None else mp.get("india_vix")
    try:
        vix = float(vix_raw) if vix_raw is not None and not isinstance(vix_raw, bool) else None
    except (TypeError, ValueError):
        vix = None
    mmi_raw = r.get("mmi_value")
    try:
        mmi = float(mmi_raw) if mmi_raw is not None and not isinstance(mmi_raw, bool) else None
    except (TypeError, ValueError):
        mmi = None

    red: list[str] = []
    amber: list[str] = []
    if dd is not None:
        if dd >= 15.0:
            red.append(f"drawdown>={dd:.1f}%")
        elif dd >= 10.0:
            amber.append(f"drawdown>={dd:.1f}%")
        elif dd >= 5.0:
            amber.append(f"drawdown>={dd:.1f}%")
    if dd is not None and dd >= 10.0 and stance == "RISK_OFF":
        red.append("drawdown>=10%+RISK_OFF")
    if sub == "BEAR_DEFENSIVE" and vix is not None and vix >= 22.0:
        red.append(f"BEAR_DEFENSIVE+VIX>={vix:.1f}")
    if vix is not None and vix >= 30.0:
        red.append(f"VIX>={vix:.1f}")
    if stance == "RISK_OFF":
        amber.append("regime:RISK_OFF")
    if sub == "BEAR_DEFENSIVE":
        amber.append("regime:BEAR_DEFENSIVE")
    if vix is not None and 22.0 <= vix < 30.0:
        amber.append(f"VIX>={vix:.1f}")
    if mmi is not None and mmi >= 85.0:
        amber.append(f"MMI>={mmi:.0f}")
    level = "RED" if red else ("AMBER" if amber else "GREEN")
    reasons = red if red else amber
    return {
        "level": level,
        "allow_new_entries": level != "RED",
        "max_size_tier": "NONE" if level == "RED" else ("HALF" if level == "AMBER" else "FULL"),
        "reasons": reasons,
        "drawdown_pct": dd,
        "regime_stance": stance or "NEUTRAL",
        "sub_regime": sub,
        "vix": vix,
        "mmi_value": mmi,
    }


def cluster_by_return_correlation(
    tickers: list[str],
    returns_by_ticker: dict[str, list[float]],
    *,
    threshold: float = 0.70,
    min_overlap: int = 40,
) -> dict[str, Any]:
    """Optional realized-return correlation clustering (honest when history is short)."""
    clean = sorted({str(t).strip().upper() for t in tickers if str(t).strip()})
    parent = {t: t for t in clean}

    def _find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(a: str, b: str) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    paired = 0
    out_pairs: list[dict[str, Any]] = []
    for i, a in enumerate(clean):
        ra = [float(x) for x in (returns_by_ticker.get(a) or [])]
        for b in clean[i + 1 :]:
            rb = [float(x) for x in (returns_by_ticker.get(b) or [])]
            n = min(len(ra), len(rb))
            if n < min_overlap:
                continue
            a_tail, b_tail = ra[-n:], rb[-n:]
            ma, mb = sum(a_tail) / n, sum(b_tail) / n
            va = sum((x - ma) ** 2 for x in a_tail)
            vb = sum((x - mb) ** 2 for x in b_tail)
            if va <= 0 or vb <= 0:
                continue
            cov = sum((a_tail[k] - ma) * (b_tail[k] - mb) for k in range(n))
            rho = cov / ((va ** 0.5) * (vb ** 0.5))
            paired += 1
            if abs(rho) >= threshold:
                _union(a, b)
                out_pairs.append({"a": a, "b": b, "rho": round(rho, 3)})
    groups: dict[str, list[str]] = {}
    for t in clean:
        groups.setdefault(_find(t), []).append(t)
    clusters = {t: _find(t) for t in clean}
    return {
        "status": "OK" if paired > 0 else "INSUFFICIENT_HISTORY",
        "clusters": clusters,
        "groups": {k: v for k, v in sorted(groups.items())},
        "pairs_evaluated": paired,
        "merged_pairs": out_pairs,
    }


def _opt_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        out = float(val)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _opt_int(val: Any) -> int | None:
    f = _opt_float(val)
    if f is None:
        return None
    try:
        return int(f)
    except (OverflowError, ValueError):
        return None


def validate_optional_holding_fields(
    item: dict[str, Any],
    *,
    ticker: str = "",
    sector: str = "",
    today: date | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Validate optional Phase 6 holding metadata without fabricating absent values."""
    errs: list[str] = []
    tk = str(ticker or item.get("ticker") or "").strip().upper()
    sec = str(sector or item.get("sector") or "").strip().upper()
    day = today or date.today()

    raw_ed = item.get("entry_date")
    entry_date: str | None = None
    if raw_ed not in (None, ""):
        s = str(raw_ed).strip()
        parsed = None
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
            try:
                parsed = date.fromisoformat(s)
            except ValueError:
                parsed = None
        if parsed is None or parsed < date(1990, 1, 1) or parsed > day + timedelta(days=1):
            errs.append(f"holding {tk}: entry_date must be YYYY-MM-DD between 1990-01-01 and today")
        else:
            entry_date = parsed.isoformat()

    raw_stop = item.get("stop_price")
    stop_price: float | None = None
    if raw_stop not in (None, ""):
        if isinstance(raw_stop, bool):
            errs.append(f"holding {tk}: stop_price must be a finite number in (0, 1e9]")
        else:
            try:
                f = float(raw_stop)
            except (TypeError, ValueError):
                f = float("nan")
            if not math.isfinite(f) or not (0.0 < f <= 1_000_000_000.0):
                errs.append(f"holding {tk}: stop_price must be a finite number in (0, 1e9]")
            else:
                stop_price = f

    raw_tid = item.get("thesis_id")
    thesis_id = ""
    if raw_tid not in (None, ""):
        s = str(raw_tid).strip()
        if len(s) > 64 or not _THESIS_ID_RE.match(s):
            errs.append(f"holding {tk}: thesis_id must match ^[A-Za-z0-9._:-]+$ (<=64 chars)")
        else:
            thesis_id = s

    derived = sector_cluster(sec)
    raw_group = item.get("correlation_group")
    manual = False
    if raw_group is None or str(raw_group).strip() == "":
        cluster = derived
    else:
        cleaned = re.sub(r"[^A-Z0-9 _-]+", "", str(raw_group).strip().upper())
        cleaned = re.sub(r"\s+", " ", cleaned).strip()[:32]
        if not cleaned:
            errs.append(f"holding {tk}: correlation_group invalid; using sector cluster")
            cluster = derived
        else:
            if cleaned != str(raw_group).strip().upper() or len(str(raw_group).strip()) > 32:
                errs.append(f"holding {tk}: correlation_group sanitized")
            cluster = cleaned
            manual = True
    return {
        "entry_date": entry_date,
        "stop_price": stop_price,
        "thesis_id": thesis_id,
        "correlation_group": cluster,
        "correlation_group_is_manual": manual,
    }, errs


def _max_gross_raw(
    portfolio: dict[str, Any] | None,
    regime: dict[str, Any] | None = None,
    market_pulse: dict[str, Any] | None = None,
) -> float:
    p = portfolio if isinstance(portfolio, dict) else {}
    sub = str((regime or {}).get("sub_regime") or "").strip().upper()
    stance = str((regime or {}).get("stance") or "NEUTRAL").strip().upper()
    gross_base = {
        "BULL_EXPANSION": 95.0,
        "BULL_PULLBACK": 80.0,
        "EARLY_RECOVERY": 70.0,
        "SIDEWAYS_CHOP": 70.0,
        "BEAR_DEFENSIVE": 40.0,
        "UNKNOWN": 60.0,
    }.get(sub, 90.0)
    min_cash = float(p.get("min_cash_pct") or DEFAULT_MIN_CASH_PCT)
    max_gross = min(100.0 - min_cash, gross_base)
    if stance == "RISK_OFF":
        max_gross = min(max_gross, 55.0)
    if evaluate_portfolio_kill_switch(p, regime, market_pulse)["level"] == "RED":
        max_gross = 0.0
    return max_gross


def max_gross_exposure_pct(
    portfolio: dict[str, Any] | None,
    regime: dict[str, Any] | None = None,
    market_pulse: dict[str, Any] | None = None,
) -> float:
    """Deterministic max gross exposure cap under the current regime/kill switch."""
    return round(_max_gross_raw(portfolio, regime, market_pulse), 1)


def _empty_portfolio(path: Path, errors: list[str] | None = None) -> dict[str, Any]:
    return {
        "configured": False,
        "path": str(path),
        "total_capital_inr": None,
        "cash_pct": None,
        "deployable_cash_pct": None,
        "current_drawdown_pct": None,
        "invested_pct": None,
        "risk_per_trade_pct": DEFAULT_RISK_PER_TRADE_PCT,
        "max_single_weight_pct": DEFAULT_MAX_SINGLE_WEIGHT_PCT,
        "max_sector_weight_pct": DEFAULT_MAX_SECTOR_WEIGHT_PCT,
        "max_positions": DEFAULT_MAX_POSITIONS,
        "min_cash_pct": DEFAULT_MIN_CASH_PCT,
        "max_correlation_cluster_pct": DEFAULT_MAX_CLUSTER_WEIGHT_PCT,
        "max_portfolio_heat_pct": DEFAULT_MAX_PORTFOLIO_HEAT_PCT,
        "schema_version": None,
        "holdings": [],
        "holdings_by_ticker": {},
        "thesis_ids": [],
        "correlation_groups": {},
        "held_count": 0,
        "held_tickers": [],
        "holding_weights_pct": {},
        "sector_weights_pct": {},
        "cluster_weights_pct": {},
        "open_heat_pct": None,
        "heat_incomplete": True,
        "errors": list(errors or []),
    }


def load_portfolio(path: Path | str | None = None) -> dict[str, Any]:
    """Load and validate local `data/portfolio.json` without inventing missing fields."""
    fp = Path(path) if path is not None else DEFAULT_PORTFOLIO_PATH
    if not fp.exists():
        return _empty_portfolio(fp)

    try:
        raw = json.loads(fp.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log.warning("Failed to read portfolio file %s: %s", fp, exc)
        return _empty_portfolio(fp, errors=[f"Failed to parse {fp.name}: {exc}"])

    if not isinstance(raw, dict):
        return _empty_portfolio(fp, errors=[f"{fp.name} must contain a JSON object"])

    errors: list[str] = []
    total_cap = _opt_float(raw.get("total_capital_inr"))
    if total_cap is not None and total_cap <= 0:
        errors.append("total_capital_inr must be > 0; ignoring")
        total_cap = None

    risk_pt = _opt_float(raw.get("risk_per_trade_pct"))
    if risk_pt is None or not (0.05 <= risk_pt <= 5.0):
        risk_pt = DEFAULT_RISK_PER_TRADE_PCT

    max_single = _opt_float(raw.get("max_single_weight_pct"))
    if max_single is None or not (1.0 <= max_single <= 50.0):
        max_single = DEFAULT_MAX_SINGLE_WEIGHT_PCT

    max_sector = _opt_float(raw.get("max_sector_weight_pct"))
    if max_sector is None or not (5.0 <= max_sector <= 100.0):
        max_sector = DEFAULT_MAX_SECTOR_WEIGHT_PCT

    max_pos = _opt_int(raw.get("max_positions"))
    if max_pos is None or max_pos < 1:
        max_pos = DEFAULT_MAX_POSITIONS

    min_cash = _opt_float(raw.get("min_cash_pct"))
    if min_cash is None or not (0.0 <= min_cash <= 95.0):
        min_cash = DEFAULT_MIN_CASH_PCT

    max_cluster = _opt_float(raw.get("max_correlation_cluster_pct"))
    if max_cluster is None or not (5.0 <= max_cluster <= 100.0):
        max_cluster = DEFAULT_MAX_CLUSTER_WEIGHT_PCT

    max_heat = _opt_float(raw.get("max_portfolio_heat_pct"))
    if max_heat is None or not (0.5 <= max_heat <= 20.0):
        max_heat = DEFAULT_MAX_PORTFOLIO_HEAT_PCT

    drawdown = _opt_float(raw.get("current_drawdown_pct"))
    if drawdown is not None:
        drawdown = max(0.0, min(100.0, abs(drawdown)))

    raw_holdings = raw.get("holdings")
    if not isinstance(raw_holdings, list):
        raw_holdings = []

    holdings: list[dict[str, Any]] = []
    holdings_by_ticker: dict[str, dict[str, Any]] = {}
    holding_weights: dict[str, float] = {}
    sector_weights: dict[str, float] = {}
    cluster_weights: dict[str, float] = {}
    held_tickers: list[str] = []
    all_weights_known = True
    invested_sum = 0.0
    heat_sum = 0.0
    positive_weight_holdings = 0
    heat_complete = True

    for item in raw_holdings:
        if not isinstance(item, dict):
            continue
        tk = str(item.get("ticker") or "").strip().upper()
        if not tk:
            continue
        sec = str(item.get("sector") or "").strip().upper()
        opt, opt_errs = validate_optional_holding_fields(item, ticker=tk, sector=sec)
        errors.extend(opt_errs)
        cluster = opt["correlation_group"]
        wt = _opt_float(item.get("weight_pct"))
        val_inr = _opt_float(item.get("value_inr"))
        if wt is None and val_inr is not None and total_cap is not None and total_cap > 0:
            wt = round((val_inr / total_cap) * 100.0, 2)
        avg_price = _opt_float(item.get("avg_price"))
        stop_price = opt["stop_price"]
        risk_h = _opt_float(item.get("risk_pct"))
        if risk_h is None and avg_price and stop_price and 0 < stop_price < avg_price:
            risk_h = ((avg_price - stop_price) / avg_price) * 100.0
        if wt is not None and wt >= 0:
            holding_weights[tk] = round(holding_weights.get(tk, 0.0) + wt, 2)
            invested_sum += wt
            if sec:
                sector_weights[sec] = round(sector_weights.get(sec, 0.0) + wt, 2)
            if cluster:
                cluster_weights[cluster] = round(cluster_weights.get(cluster, 0.0) + wt, 2)
            if wt > 0:
                positive_weight_holdings += 1
                if risk_h is None or not (0.0 < risk_h <= 100.0):
                    heat_complete = False
                else:
                    heat_sum += wt * risk_h / 100.0
        else:
            all_weights_known = False
        if tk not in held_tickers:
            held_tickers.append(tk)
        holding_row = {
            "ticker": tk,
            "sector": sec,
            "correlation_group": cluster,
            "correlation_group_is_manual": opt["correlation_group_is_manual"],
            "weight_pct": round(wt, 2) if wt is not None else None,
            "avg_price": avg_price,
            "qty": _opt_float(item.get("qty")),
            "value_inr": val_inr,
            "risk_pct": round(risk_h, 3) if risk_h is not None else None,
            "entry_date": opt["entry_date"],
            "stop_price": stop_price,
            "thesis_id": opt["thesis_id"],
        }
        holdings.append(holding_row)
        prev_h = holdings_by_ticker.get(tk)
        if prev_h is None:
            holdings_by_ticker[tk] = dict(holding_row)
        else:
            if prev_h.get("weight_pct") is not None and holding_row["weight_pct"] is not None:
                prev_h["weight_pct"] = round(prev_h["weight_pct"] + holding_row["weight_pct"], 2)
            elif prev_h.get("weight_pct") is None:
                prev_h["weight_pct"] = holding_row["weight_pct"]
            for key in ("entry_date", "stop_price", "thesis_id"):
                old_v = prev_h.get(key)
                new_v = holding_row.get(key)
                old_empty = old_v in (None, "")
                new_empty = new_v in (None, "")
                if old_empty and not new_empty:
                    prev_h[key] = new_v
                elif not old_empty and not new_empty and old_v != new_v:
                    errors.append(f"holding {tk}: conflicting duplicate {key}; keeping first")
            if holding_row.get("correlation_group_is_manual") and not prev_h.get("correlation_group_is_manual"):
                prev_h["correlation_group"] = holding_row["correlation_group"]
                prev_h["correlation_group_is_manual"] = True
            for key in ("avg_price", "qty", "value_inr", "risk_pct"):
                if prev_h.get(key) is None and holding_row.get(key) is not None:
                    prev_h[key] = holding_row[key]
    open_heat = round(heat_sum, 2) if (positive_weight_holdings > 0 and heat_complete) else None
    heat_incomplete = positive_weight_holdings > 0 and not heat_complete

    thesis_ids: list[str] = []
    correlation_groups: dict[str, list[str]] = {}
    for h in holdings:
        tid = h.get("thesis_id") or ""
        if tid and tid not in thesis_ids:
            thesis_ids.append(tid)
        grp = h.get("correlation_group") or "UNKNOWN"
        correlation_groups.setdefault(grp, [])
        if h["ticker"] not in correlation_groups[grp]:
            correlation_groups[grp].append(h["ticker"])
    schema_ver = _opt_int(raw.get("schema_version")) or 1

    invested_pct: float | None = None
    if holdings and all_weights_known:
        invested_pct = round(invested_sum, 2)
    elif not holdings and _opt_float(raw.get("cash_pct")) is not None:
        invested_pct = round(max(0.0, 100.0 - float(raw["cash_pct"])), 2)

    cash_pct = _opt_float(raw.get("cash_pct"))
    if cash_pct is not None:
        cash_pct = round(max(0.0, min(100.0, cash_pct)), 2)
    elif holdings and all_weights_known:
        cash_pct = round(max(0.0, 100.0 - invested_sum), 2)

    deployable_cash: float | None = None
    if cash_pct is not None:
        deployable_cash = round(max(0.0, cash_pct - min_cash), 2)

    configured = bool(holdings or cash_pct is not None or drawdown is not None or total_cap is not None)

    return {
        "configured": configured,
        "path": str(fp),
        "total_capital_inr": total_cap,
        "cash_pct": cash_pct,
        "deployable_cash_pct": deployable_cash,
        "current_drawdown_pct": drawdown,
        "invested_pct": invested_pct,
        "risk_per_trade_pct": risk_pt,
        "max_single_weight_pct": max_single,
        "max_sector_weight_pct": max_sector,
        "max_positions": max_pos,
        "min_cash_pct": min_cash,
        "max_correlation_cluster_pct": max_cluster,
        "max_portfolio_heat_pct": max_heat,
        "schema_version": schema_ver,
        "holdings": holdings,
        "holdings_by_ticker": holdings_by_ticker,
        "thesis_ids": thesis_ids,
        "correlation_groups": correlation_groups,
        "held_count": len(held_tickers),
        "held_tickers": held_tickers,
        "holding_weights_pct": holding_weights,
        "sector_weights_pct": sector_weights,
        "cluster_weights_pct": cluster_weights,
        "open_heat_pct": open_heat,
        "heat_incomplete": heat_incomplete,
        "errors": errors,
    }


def get_ticker_portfolio_context(
    ticker: str,
    sector: str = "",
    portfolio: dict[str, Any] | None = None,
    *,
    regime: dict[str, Any] | None = None,
    market_pulse: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build per-ticker real exposure context merged into `bundle['book_context']`."""
    p = portfolio if portfolio is not None else load_portfolio()
    tk = str(ticker or "").strip().upper()
    sec = str(sector or "").strip().upper()
    configured = bool(p.get("configured"))

    already_held = tk in set(p.get("held_tickers") or [])
    cur_wt = (p.get("holding_weights_pct") or {}).get(tk) if already_held else (0.0 if configured else None)

    sec_wt: float | None = None
    sec_room: float | None = None
    max_sec = float(p.get("max_sector_weight_pct") or DEFAULT_MAX_SECTOR_WEIGHT_PCT)
    if configured and sec:
        sec_wt = round(float((p.get("sector_weights_pct") or {}).get(sec, 0.0)), 2)
        sec_room = round(max(0.0, max_sec - sec_wt), 2)

    held_meta = (p.get("holdings_by_ticker") or {}).get(tk) or {}
    manual_cluster = str(held_meta.get("correlation_group") or "").strip().upper()
    cluster = manual_cluster or (sector_cluster(sec) if sec else "UNKNOWN")
    max_cluster = float(p.get("max_correlation_cluster_pct") or DEFAULT_MAX_CLUSTER_WEIGHT_PCT)
    cluster_wt: float | None = None
    cluster_room: float | None = None
    if configured and sec:
        cluster_wt = round(float((p.get("cluster_weights_pct") or {}).get(cluster, 0.0)), 2)
        cluster_room = round(max(0.0, max_cluster - cluster_wt), 2)

    dd = p.get("current_drawdown_pct")
    invested = p.get("invested_pct")
    min_cash = float(p.get("min_cash_pct") or DEFAULT_MIN_CASH_PCT)
    max_gross = _max_gross_raw(p, regime, market_pulse)
    ks = evaluate_portfolio_kill_switch(p, regime, market_pulse)
    gross_room: float | None = None
    if configured and isinstance(invested, (int, float)) and invested is not None:
        gross_room = round(max(0.0, max_gross - float(invested)), 2)

    max_heat = float(p.get("max_portfolio_heat_pct") or DEFAULT_MAX_PORTFOLIO_HEAT_PCT)
    open_heat = p.get("open_heat_pct")
    heat_room: float | None = None
    if configured and isinstance(open_heat, (int, float)):
        heat_room = round(max(0.0, max_heat - float(open_heat)), 2)
    heat_incomplete = bool(p.get("heat_incomplete", False)) or (configured and open_heat is None)

    return {
        "portfolio_configured": configured,
        "already_held": already_held,
        "held_count": int(p.get("held_count") or 0),
        "max_positions": int(p.get("max_positions") or DEFAULT_MAX_POSITIONS),
        "current_weight_pct": cur_wt,
        "sector_weight_pct": sec_wt,
        "max_sector_weight_pct": max_sec,
        "sector_room_pct": sec_room,
        "cluster": cluster,
        "cluster_weight_pct": cluster_wt,
        "max_cluster_weight_pct": max_cluster,
        "cluster_room_pct": cluster_room,
        "cash_pct": p.get("cash_pct"),
        "min_cash_pct": min_cash,
        "deployable_cash_pct": p.get("deployable_cash_pct"),
        "invested_pct": invested,
        "max_gross_exposure_pct": round(max_gross, 1),
        "gross_room_pct": gross_room,
        "drawdown_pct": dd,
        "risk_per_trade_pct": float(p.get("risk_per_trade_pct") or DEFAULT_RISK_PER_TRADE_PCT),
        "max_single_weight_pct": float(p.get("max_single_weight_pct") or DEFAULT_MAX_SINGLE_WEIGHT_PCT),
        "total_capital_inr": p.get("total_capital_inr"),
        "open_heat_pct": open_heat,
        "max_portfolio_heat_pct": max_heat,
        "heat_room_pct": heat_room,
        "heat_incomplete": heat_incomplete,
        "kill_switch": ks,
    }


def save_portfolio(payload: dict[str, Any], path: Path | str | None = None) -> dict[str, Any]:
    """Atomically persist a canonical portfolio.json (schema_version=2)."""
    fp = Path(path) if path is not None else DEFAULT_PORTFOLIO_PATH
    raw = dict(payload or {})
    raw["schema_version"] = SCHEMA_VERSION
    holdings_in = raw.get("holdings")
    if not isinstance(holdings_in, list):
        raise ValueError("holdings must be a list")
    raw["holdings"] = list(holdings_in)
    fp.parent.mkdir(parents=True, exist_ok=True)
    tmp = fp.with_name(f"{fp.name}.tmp")
    try:
        tmp.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, fp)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    return load_portfolio(fp)


def update_holding_optional_fields(
    ticker: str,
    fields: dict[str, Any],
    *,
    path: Path | str | None = None,
) -> dict[str, Any]:
    """Patch only optional Phase 6 fields on one holding, preserving unknown JSON keys."""
    fp = Path(path) if path is not None else DEFAULT_PORTFOLIO_PATH
    if not fp.is_file():
        raise FileNotFoundError(str(fp))
    try:
        raw = json.loads(fp.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ValueError(f"portfolio.json is corrupt: {type(exc).__name__}") from exc
    if not isinstance(raw, dict):
        raise ValueError("portfolio.json must contain a JSON object")
    holdings = raw.get("holdings")
    if not isinstance(holdings, list):
        raise KeyError(f"Holding not found: {ticker}")
    tk = str(ticker or "").strip().upper()
    target = None
    for item in holdings:
        if isinstance(item, dict) and str(item.get("ticker") or "").strip().upper() == tk:
            target = item
            break
    if target is None:
        raise KeyError(f"Holding not found: {tk}")
    allowed = {"entry_date", "stop_price", "thesis_id", "correlation_group"}
    if not isinstance(fields, dict):
        raise ValueError("fields must be a dict")
    if not fields:
        raise ValueError("No optional fields provided")
    unsupported = [k for k in fields if k not in allowed]
    if unsupported:
        raise ValueError(f"Unsupported optional fields: {', '.join(sorted(unsupported))}")
    sec = str(target.get("sector") or "").strip().upper()
    clean, errs = validate_optional_holding_fields(fields, ticker=tk, sector=sec)
    # Only validate keys actually supplied; validate_optional_holding_fields defaults absent fields safely.
    if errs:
        raise ValueError("; ".join(errs))
    for key in fields:
        if key == "correlation_group":
            raw_val = fields.get(key)
            if raw_val is None or str(raw_val).strip() == "":
                target.pop("correlation_group", None)
            else:
                target["correlation_group"] = clean["correlation_group"]
        elif key == "entry_date":
            target["entry_date"] = clean["entry_date"]
        elif key == "stop_price":
            target["stop_price"] = clean["stop_price"]
        elif key == "thesis_id":
            target["thesis_id"] = clean["thesis_id"]
    tmp = fp.with_name(f"{fp.name}.tmp")
    try:
        tmp.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, fp)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    return load_portfolio(fp)


def format_portfolio_summary(portfolio: dict[str, Any] | None = None) -> str:
    """One-line human-readable status string for reports and CLI logs."""
    p = portfolio if portfolio is not None else load_portfolio()
    if not p.get("configured"):
        return "Not configured (copy portfolio.example.json -> data/portfolio.json for real caps)"
    bits = [f"{int(p.get('held_count') or 0)}/{int(p.get('max_positions') or DEFAULT_MAX_POSITIONS)} holding(s)"]
    if p.get("cash_pct") is not None:
        bits.append(f"Cash {p['cash_pct']:.1f}% (deployable {p.get('deployable_cash_pct', 0.0):.1f}%)")
    if p.get("current_drawdown_pct") is not None:
        bits.append(f"Drawdown {p['current_drawdown_pct']:.1f}%")
    secs = p.get("sector_weights_pct") or {}
    if secs:
        top_sec, top_wt = max(secs.items(), key=lambda kv: kv[1])
        bits.append(f"Top sector {top_sec} {top_wt:.1f}%/{p['max_sector_weight_pct']:.0f}%")
    return " | ".join(bits)
