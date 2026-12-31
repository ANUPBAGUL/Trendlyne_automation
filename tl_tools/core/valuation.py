"""Deterministic fundamental valuation & forensic-accounting core (Phase 9).

Zero LLM tokens, no network. Every output is derived from observed bundle fields;
missing data is reported explicitly (never fabricated). v1 uses an earnings-power /
two-stage multiple scenario model because reliable multi-year FCF/Capex data is not
yet present for all candidates; a pure FCFF DCF helper is included for when it is.
"""

from __future__ import annotations

import math
import re
from typing import Any

import config
from tl_tools.core.rules import is_bfsi_company, is_cyclical_company

_DEFAULT_REQUIRED_RETURN = 12.0
_DEFAULT_HORIZON = 2
_DEFAULT_PROBS = {"bear": 25.0, "base": 50.0, "bull": 25.0}

_CR_AMT = r"(\(?[+-]?\s*[\d,]+(?:\.\d+)?\)?)"
_ABS_LEVEL_PATTERNS = (
    ("quarterly_revenue_cr", rf"quarterly\s+revenue.*?is\s+(?:rs\.?\s*)?{_CR_AMT}\s*cr"),
    ("quarterly_pat_cr", rf"quarterly\s+net\s+profit.*?is\s+(?:rs\.?\s*)?{_CR_AMT}\s*cr"),
    ("annual_revenue_cr", rf"annual\s+revenue.*?is\s+(?:rs\.?\s*)?{_CR_AMT}\s*cr"),
    ("annual_pat_cr", rf"annual\s+net\s+profit.*?is\s+(?:rs\.?\s*)?{_CR_AMT}\s*cr"),
)


def _parse_cr_amount(raw: str) -> float | None:
    s = str(raw or "").replace(",", "").replace(" ", "")
    if not s:
        return None
    neg = s.startswith("(") and s.endswith(")")
    try:
        val = float(s.strip("()+-") or "0")
    except ValueError:
        return None
    if neg or s.startswith("-"):
        val = -abs(val)
    return val if math.isfinite(val) else None


def _num(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def _norm_key(key: Any) -> str:
    return re.sub(r"\s+", " ", str(key or "").strip()).lower()


def _pick(metrics: dict[str, Any], *aliases: str) -> float | None:
    nm = {_norm_key(k): v for k, v in (metrics or {}).items() if isinstance(k, str)}
    for alias in aliases:
        val = _num(nm.get(_norm_key(alias)))
        if val is not None:
            return val
    return None


def _parse_levels_from_text(text: str) -> dict[str, float]:
    out: dict[str, float] = {}
    raw = str(text or "")
    segments: list[str] = []
    for line in raw.splitlines():
        segments.extend(part.strip() for part in re.split(r"[|;]", line) if part.strip())
    for seg in segments:
        low = seg.lower()
        for key, pat in _ABS_LEVEL_PATTERNS:
            if key in out:
                continue
            m = re.search(pat, low)
            if m:
                amt = _parse_cr_amount(m.group(1))
                if amt is not None:
                    out[key] = amt
    return out


def _merge_financials(bundle: dict[str, Any]) -> dict[str, Any]:
    snap = bundle.get("snapshot") if isinstance(bundle.get("snapshot"), dict) else {}
    fin: dict[str, Any] = {}
    for src in (snap.get("financials_yoy"), bundle.get("financials")):
        if isinstance(src, dict):
            fin.update({k: v for k, v in src.items() if v is not None})
    # Backfill absolute levels from summary text if parser/cache omitted them.
    text_blob = str(snap.get("financials_summary") or "")
    for k, v in _parse_levels_from_text(text_blob).items():
        fin.setdefault(k, v)
    return fin


def extract_fundamental_inputs(bundle: dict[str, Any]) -> dict[str, Any]:
    """Normalize available valuation/forensics inputs from metrics + snapshot sections."""
    b = bundle if isinstance(bundle, dict) else {}
    m = b.get("metrics") if isinstance(b.get("metrics"), dict) else {}
    snap = b.get("snapshot") if isinstance(b.get("snapshot"), dict) else {}
    ut = snap.get("upstox_tech") if isinstance(snap.get("upstox_tech"), dict) else {}
    fin = _merge_financials(b)

    ltp = _num(ut.get("ltp"))
    if ltp is None or ltp <= 0:
        ltp = _num(snap.get("ltp")) or _num(m.get("LTP")) or _num(m.get("Current Price"))

    # Conference/consensus maps can be nested.
    cons: dict[str, Any] = {}
    for src in (b.get("consensus"), snap.get("consensus_metrics"), snap.get("consensus")):
        if isinstance(src, dict):
            cons.update({k: v for k, v in src.items() if v is not None})
            inner = src.get("metrics")
            if isinstance(inner, dict):
                cons.update({k: v for k, v in inner.items() if v is not None})

    sh: dict[str, Any] = {}
    for src in (b.get("shareholding"), snap.get("shareholding")):
        if isinstance(src, dict):
            sh.update({k: v for k, v in src.items() if v is not None})
    latest_pct = sh.get("latest_pct") if isinstance(sh.get("latest_pct"), dict) else {}
    qoq = sh.get("qoq_change_pct") if isinstance(sh.get("qoq_change_pct"), dict) else {}
    promoter_qoq = _num(sh.get("promoter_qoq_change"))
    if promoter_qoq is None:
        promoter_qoq = _num(qoq.get("promoter"))
    fii_qoq = _num(sh.get("fii_qoq_change"))
    if fii_qoq is None:
        fii_qoq = _num(qoq.get("fii"))
    mf_qoq = _num(sh.get("mf_qoq_change"))
    if mf_qoq is None:
        mf_qoq = _num(qoq.get("mf"))

    sector = str(m.get("Sector") or m.get("Sector Name") or snap.get("sector") or "")
    industry = str(m.get("Industry") or m.get("Industry Name") or snap.get("industry") or "")
    is_bfsi = bool(
        b.get("is_bfsi")
        or (b.get("classification") or {}).get("is_bfsi")
        or is_bfsi_company(m, snap)
    )

    ann_pat_g = _num(fin.get("annual_pat_yoy_pct"))
    q_pat_g = _num(fin.get("pat_yoy_pct"))
    q_pat_metric = _pick(m, "PAT YoY Gr Qtr%", "PAT YoY Gr  Qtr%")
    fy_pat_metric = _pick(m, "PAT YoY Gr FY%", "PAT YoY Gr  FY%", "Net Profit Annual YoY Growth %")
    generic_pat_metric = _pick(m, "Net Profit YoY Growth %")
    if ann_pat_g is None:
        ann_pat_g = fy_pat_metric if fy_pat_metric is not None else generic_pat_metric
    if q_pat_g is None:
        q_pat_g = q_pat_metric

    ann_rev_g = _num(fin.get("annual_revenue_yoy_pct"))
    q_rev_g = _num(fin.get("revenue_yoy_pct"))
    ann_rev_metric = _pick(m, "Rev Growth Ann YoY %", "Rev  Growth Ann  YoY %", "Revenue Growth Annual YoY %")
    q_rev_metric = _pick(m, "Revenue Growth Qtr YoY %", "Rev YoY Gr Qtr%")
    generic_rev_metric = _pick(m, "Revenue YoY Growth %")
    if ann_rev_g is None:
        ann_rev_g = ann_rev_metric if ann_rev_metric is not None else generic_rev_metric
    if q_rev_g is None:
        q_rev_g = q_rev_metric

    # Pledge may be in shareholding flat fields or metrics.
    pledge = _num(sh.get("promoter_pledge_pct"))
    if pledge is None:
        pledge = _pick(m, "Prom Pledge Qtr%", "Promoter Pledge %", "Promoter Pledge Qtr%")
    # Sloan/Altman appear in quality_growth screener rows under exact aliases.
    sloan = _pick(m, "Sloan Ratio")
    altman = _pick(m, "Altman Zscore", "Altman Z-score", "Altman Z")
    piotroski = _pick(m, "Piotroski Score")
    debt_eq = _pick(m, "Debt/Equity", "Debt to Equity", "Total Debt to Total Equity Annual")
    roe = _pick(m, "ROE Annual %", "ROE Ann %", "ROE Ann  %")
    ind_roe = _pick(m, "Industry ROE", "Industry Return on Equity ROE")
    roce = _pick(m, "ROCE Annual %", "ROCE Ann %", "ROCE Ann  %")
    ind_roce = _pick(m, "Industry ROCE", "Industry Return on Capital Employed ROCE")
    ind_pe = _pick(m, "Industry PE TTM", "Industry PE")
    pe = _pick(m, "PE TTM", "PE")
    mcap = _pick(m, "Market Cap", "Market Capitalization")
    val_score = _pick(m, "Valuation Score", "Trendlyne Valuation Score")
    dur_score = _pick(m, "Durability Score", "Trendlyne Durability Score")
    ind_pat_g = _pick(m, "Industry Net Profit Growth Qtr YoY %", "Industry PAT YoY Growth %")
    ocf = _pick(
        m,
        "Cash from Operating Activity Annual",
        "Cash from Operating Act Ann",
        "Cash from Operating Act. Ann.",
        "CFO Annual",
        "Operating Cash Flow Annual",
    )
    capex = _pick(m, "Capex Annual", "Capital Expenditure Annual")

    return {
        "ltp": ltp,
        "market_cap_cr": mcap,
        "pe_ttm": pe,
        "industry_pe": ind_pe,
        "roe_pct": roe,
        "industry_roe_pct": ind_roe,
        "roce_pct": roce,
        "industry_roce_pct": ind_roce,
        "durability_score": dur_score,
        "valuation_score": val_score,
        "piotroski": piotroski,
        "debt_equity": debt_eq,
        "promoter_pledge_pct": pledge,
        "sloan_ratio": sloan,
        "altman_z": altman,
        "pat_growth_annual_pct": ann_pat_g,
        "pat_growth_quarter_pct": q_pat_g,
        "revenue_growth_annual_pct": ann_rev_g,
        "revenue_growth_quarter_pct": q_rev_g,
        "industry_pat_growth_pct": ind_pat_g,
        "annual_revenue_cr": _num(fin.get("annual_revenue_cr")),
        "annual_pat_cr": _num(fin.get("annual_pat_cr")),
        "quarterly_revenue_cr": _num(fin.get("quarterly_revenue_cr")),
        "quarterly_pat_cr": _num(fin.get("quarterly_pat_cr")),
        "ocf_cr": ocf,
        "capex_cr": capex,
        "promoter_qoq": promoter_qoq,
        "fii_qoq": fii_qoq,
        "mf_qoq": mf_qoq,
        "consensus_target": _num(cons.get("target_price")),
        "consensus_upside_pct": _num(cons.get("upside_pct")),
        "consensus_rating": str(cons.get("rating") or ""),
        "consensus_analyst_count": _num(cons.get("analyst_count")),
        "consensus_pat_growth_pct": _num(cons.get("pat_growth_est_pct")),
        "forward_fy2_eps": _num(cons.get("fy2_eps")),
        "forward_fy2_label": str(cons.get("fy2_label") or ""),
        "forward_eps_cagr_pct": _num(cons.get("eps_fwd_cagr_pct")),
        "forward_eps_dispersion_pct": _num(cons.get("eps_dispersion_pct")),
        "forward_fcf_cr": _num(cons.get("fy2_fcf_cr")),
        "forward_capex_cr": _num(cons.get("fy2_capex_cr")),
        "consensus_rev_growth_pct": _num(cons.get("rev_growth_est_pct")),
        "sector": sector,
        "industry": industry,
        "is_bfsi": bool(is_bfsi),
        "red_flags": list(b.get("red_flags") or []),
    }


def compute_forensics(bundle: dict[str, Any]) -> dict[str, Any]:
    """Deterministic quality/accounting/leverage/distress forensic checks."""
    x = extract_fundamental_inputs(bundle)
    is_bfsi = bool(x.get("is_bfsi"))
    flags: list[dict[str, str]] = []
    positives: list[str] = []
    missing: list[str] = []

    def _add_flag(code: str, severity: str, detail: str) -> None:
        flags.append({"code": code, "severity": severity, "detail": detail})

    piot = x["piotroski"]
    debt = x["debt_equity"]
    pledge = x["promoter_pledge_pct"]
    sloan = x["sloan_ratio"]
    altman = x["altman_z"]
    roe = x["roe_pct"]
    roce = x["roce_pct"]
    ind_roe = x["industry_roe_pct"]
    ind_roce = x["industry_roce_pct"]
    ann_pat_g = x["pat_growth_annual_pct"]
    q_pat_g = x["pat_growth_quarter_pct"]
    ann_rev_g = x["revenue_growth_annual_pct"]
    q_rev_g = x["revenue_growth_quarter_pct"]
    ind_pat_g = x["industry_pat_growth_pct"]
    ann_pat = x["annual_pat_cr"]
    q_pat = x["quarterly_pat_cr"]
    ocf_cr = x.get("ocf_cr")
    cfo_to_pat: float | None = None

    core_available = [v for v in (piot, debt, pledge, sloan, altman, roe, roce, ann_pat_g if ann_pat_g is not None else q_pat_g, ann_rev_g if ann_rev_g is not None else q_rev_g) if v is not None]
    coverage = round(100.0 * len(core_available) / 9.0, 1)

    for key, val in (
        ("piotroski", piot), ("debt_equity", debt), ("promoter_pledge_pct", pledge),
        ("sloan_ratio", sloan), ("altman_z", altman), ("roe_pct", roe), ("roce_pct", roce),
        ("pat_growth", ann_pat_g if ann_pat_g is not None else q_pat_g),
        ("revenue_growth", ann_rev_g if ann_rev_g is not None else q_rev_g),
        ("annual_pat_cr", ann_pat), ("quarterly_pat_cr", q_pat),
    ):
        if val is None:
            missing.append(key)

    if piot is not None:
        if piot <= 4.0:
            _add_flag("FORENSIC_PIOTROSKI_WEAK", "warning", f"Piotroski {piot:.1f}/9 (weak fundamental score)")
        elif piot >= 7.0:
            positives.append(f"Piotroski {piot:.1f}/9 (strong)")
    if debt is not None and not is_bfsi:
        if debt > 3.0:
            _add_flag("FORENSIC_HIGH_LEVERAGE", "critical", f"Debt/Equity {debt:.2f} (>3.0)")
        elif debt > 1.5:
            _add_flag("FORENSIC_HIGH_LEVERAGE", "warning", f"Debt/Equity {debt:.2f} (>1.5)")
        elif debt <= 0.5:
            positives.append(f"Debt/Equity {debt:.2f} (low leverage)")
    if pledge is not None:
        if pledge >= 25.0:
            _add_flag("FORENSIC_HIGH_PROMOTER_PLEDGE", "critical", f"Promoter pledge {pledge:.1f}% (>=25%)")
        elif pledge >= 10.0:
            _add_flag("FORENSIC_HIGH_PROMOTER_PLEDGE", "warning", f"Promoter pledge {pledge:.1f}% (>=10%)")
        elif pledge <= 0.0:
            positives.append("Promoter pledge 0.0%")
    if sloan is not None and not is_bfsi:
        ocf_caveat = " (verify OCF/capex before ruling out growth capex)" if x.get("ocf_cr") is None else ""
        if sloan > 0.25:
            _add_flag("FORENSIC_ACCRUAL_RISK", "critical", f"Sloan ratio {sloan:.2f} (>0.25 high positive accruals){ocf_caveat}")
        elif sloan > 0.10:
            _add_flag("FORENSIC_ACCRUAL_RISK", "warning", f"Sloan ratio {sloan:.2f} (>0.10 accruals){ocf_caveat}")
        elif sloan < -0.25:
            _add_flag("FORENSIC_NEGATIVE_ACCRUAL_INFO", "info", f"Sloan ratio {sloan:.2f} (<-0.25 high cash vs PAT; verify no one-off WC liquidation)")
        else:
            positives.append(f"Sloan ratio {sloan:.2f} (low accruals)")
    if ocf_cr is not None and not is_bfsi:
        if ann_pat is not None and ann_pat > 0:
            cfo_to_pat = round(ocf_cr / ann_pat, 2)
            if ocf_cr < 0:
                sev = "critical" if ocf_cr < -0.5 * ann_pat else "warning"
                _add_flag("FORENSIC_CFO_NEGATIVE_VS_PAT", sev, f"CFO ₹{ocf_cr:.1f} Cr vs PAT ₹{ann_pat:.1f} Cr (negative cash vs profit)")
            elif cfo_to_pat < 0.5:
                _add_flag("FORENSIC_LOW_CFO_CONVERSION", "warning", f"CFO/PAT {cfo_to_pat:.2f}x (<0.50x weak cash conversion)")
            elif cfo_to_pat >= 0.8:
                positives.append(f"CFO/PAT {cfo_to_pat:.2f}x (strong cash conversion)")
        elif ocf_cr <= 0:
            _add_flag("FORENSIC_NEGATIVE_CFO", "warning", f"Operating cash flow ₹{ocf_cr:.1f} Cr (<=0; verify working capital/capex)")
    if altman is not None and not is_bfsi:
        if altman < 1.1:
            _add_flag("FORENSIC_ALTMAN_DISTRESS", "critical", f"Altman Z {altman:.2f} (<1.1 distress zone)")
        elif altman < 1.8:
            _add_flag("FORENSIC_ALTMAN_DISTRESS", "warning", f"Altman Z {altman:.2f} (<1.8 grey zone)")
        elif altman >= 3.0:
            positives.append(f"Altman Z {altman:.2f} (safe zone)")
    if roe is not None and ind_roe is not None:
        if roe < ind_roe * 0.7:
            _add_flag("FORENSIC_ROE_BELOW_INDUSTRY", "warning", f"ROE {roe:.1f}% vs industry {ind_roe:.1f}%")
        elif roe > 0 and roe > ind_roe:
            positives.append(f"ROE {roe:.1f}% vs industry {ind_roe:.1f}%")
    if roce is not None and ind_roce is not None and roce > 0 and roce > ind_roce:
        positives.append(f"ROCE {roce:.1f}% vs industry {ind_roce:.1f}%")
    if (roe is not None and roe > 45.0) or (roce is not None and roce > 50.0):
        _add_flag("FORENSIC_HIGH_ROE_REVERSION", "warning", f"High ROE/ROCE ({roe if roe is not None else '-'}% / {roce if roce is not None else '-'}%) may mean-cycle/leverage driven")
    if (ann_pat is not None and ann_pat < 0) or (q_pat is not None and q_pat < 0):
        _add_flag("FORENSIC_NEGATIVE_PROFIT", "critical", f"Negative profit (annual={ann_pat}, qtr={q_pat} Cr)")
    pat_g = ann_pat_g if ann_pat_g is not None else q_pat_g
    rev_g = ann_rev_g if ann_rev_g is not None else q_rev_g
    if pat_g is not None and rev_g is not None:
        if rev_g > 5.0 and (pat_g < 0.0 or (rev_g - pat_g) > 25.0):
            _add_flag("FORENSIC_REVENUE_PROFIT_DIVERGENCE", "warning", f"Revenue {rev_g:+.1f}% vs PAT {pat_g:+.1f}%")
    if ann_pat_g is not None and q_pat_g is not None and q_pat_g < ann_pat_g - 15.0:
        _add_flag("FORENSIC_EARNINGS_DECELERATION", "warning", f"Qtr PAT growth {q_pat_g:+.1f}% < annual {ann_pat_g:+.1f}%")
    if ind_pat_g is not None and pat_g is not None and pat_g < ind_pat_g - 15.0:
        _add_flag("FORENSIC_GROWTH_BELOW_INDUSTRY", "warning", f"PAT growth {pat_g:+.1f}% vs industry {ind_pat_g:+.1f}%")
    if q_pat_g is not None and q_pat_g > 0 and q_pat_g >= 20.0:
        positives.append(f"PAT YoY {q_pat_g:+.1f}%")

    if not is_bfsi and debt is None:
        missing.append("debt_equity")

    if len(core_available) >= 6:
        status = "OK"
    elif len(core_available) >= 3:
        status = "PARTIAL"
    else:
        status = "INSUFFICIENT"

    sev_order = {"critical": 0, "warning": 1, "info": 2}
    flags.sort(key=lambda z: (sev_order.get(z["severity"], 9), z["code"]))
    checks = {
        "profitability": "WARN" if any(f["code"].startswith(("FORENSIC_NEGATIVE_PROFIT", "FORENSIC_ROE_")) for f in flags) else ("PASS" if roe is not None else "UNKNOWN"),
        "leverage": "WARN" if any(f["code"] == "FORENSIC_HIGH_LEVERAGE" for f in flags) else ("PASS" if debt is not None and not is_bfsi else "UNKNOWN"),
        "accruals": "WARN" if any(f["code"] in ("FORENSIC_ACCRUAL_RISK", "FORENSIC_CFO_NEGATIVE_VS_PAT", "FORENSIC_LOW_CFO_CONVERSION", "FORENSIC_NEGATIVE_CFO") for f in flags) else ("PASS" if (sloan is not None or ocf_cr is not None) and not is_bfsi else "UNKNOWN"),
        "distress": "WARN" if any(f["code"] == "FORENSIC_ALTMAN_DISTRESS" for f in flags) else ("PASS" if altman is not None and not is_bfsi else "UNKNOWN"),
        "earnings_quality": "WARN" if any(f["code"] in ("FORENSIC_PIOTROSKI_WEAK", "FORENSIC_REVENUE_PROFIT_DIVERGENCE", "FORENSIC_EARNINGS_DECELERATION") for f in flags) else ("PASS" if (piot is not None and (ann_pat_g is not None or q_pat_g is not None)) else "UNKNOWN"),
        "governance": "WARN" if any(f["code"] == "FORENSIC_HIGH_PROMOTER_PLEDGE" for f in flags) else ("PASS" if pledge is not None else "UNKNOWN"),
    }
    has_critical = any(f["severity"] == "critical" for f in flags)
    summary = "; ".join(f"{f['code']}({f['severity']})" for f in flags) if flags else "no forensic red flags detected"
    return {
        "status": status,
        "coverage_pct": coverage,
        "checks": checks,
        "flags": flags,
        "positive_checks": positives,
        "missing": list(dict.fromkeys(missing)),
        "has_critical": has_critical,
        "cfo_to_pat": cfo_to_pat,
        "summary": summary,
        "existing_red_flags_count": len(x.get("red_flags") or []),
    }


def _base_growth(
    x: dict[str, Any],
    *,
    is_cyclical: bool = False,
    has_cyclical_flag: bool = False,
) -> tuple[float | None, dict[str, Any]]:
    parts: list[tuple[float, float]] = []
    if x.get("pat_growth_annual_pct") is not None:
        parts.append((0.4, float(x["pat_growth_annual_pct"])))
    if x.get("pat_growth_quarter_pct") is not None:
        parts.append((0.3, float(x["pat_growth_quarter_pct"])))
    if x.get("consensus_pat_growth_pct") is not None:
        parts.append((0.3, float(x["consensus_pat_growth_pct"])))
    if x.get("forward_eps_cagr_pct") is not None:
        parts.append((0.35, float(x["forward_eps_cagr_pct"])))
    if not parts:
        return None, {}
    total_w = sum(w for w, _ in parts)
    raw = sum(w * g for w, g in parts) / total_w
    cfg_cap = float(getattr(config, "VALUATION_MAX_BASE_GROWTH_PCT", 22.0) or 22.0)
    # Never extrapolate peak trailing growth flatly: shrink positive growth toward
    # long-run nominal GDP / corporate earnings base rates (Mauboussin mean reversion).
    # Negative growth is preserved honestly without upward shrinkage.
    fade_applied = False
    cyclical_haircut = False
    if raw > 0.0:
        if (is_cyclical or has_cyclical_flag) and raw > 12.0:
            val = 0.35 * raw + 0.65 * 8.0
            val = _clamp(val, -15.0, min(cfg_cap, 16.0))
            cyclical_haircut = True
            fade_applied = True
        elif raw > 11.0:
            # Smooth Mauboussin tanh fade toward nominal GDP (11%): strictly monotonic
            # (no flat clamp ties between 40% and 106% growers), capped smoothly near 25%.
            val = 11.0 + 14.0 * math.tanh((raw - 11.0) / 22.0)
            fade_applied = True
        else:
            val = raw
    else:
        val = _clamp(raw, -15.0, min(cfg_cap, 22.0))
    return round(val, 2), {
        "raw_blended": round(raw, 2),
        "fade_applied": fade_applied,
        "cyclical_haircut": cyclical_haircut,
        "annual_pat": x.get("pat_growth_annual_pct"),
        "quarter_pat": x.get("pat_growth_quarter_pct"),
        "consensus_pat": x.get("consensus_pat_growth_pct"),
    }


def compute_valuation(
    bundle: dict[str, Any],
    *,
    required_return_pct: float | None = None,
    horizon_years: int | None = None,
    scenario_probs: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Two-stage earnings-multiple scenario valuation with reverse-growth & peer context."""
    x = extract_fundamental_inputs(bundle)
    input_warnings: list[str] = []
    req_ret = _num(required_return_pct)
    if req_ret is None:
        req_ret = _num(getattr(config, "VALUATION_REQUIRED_RETURN_PCT", _DEFAULT_REQUIRED_RETURN)) or _DEFAULT_REQUIRED_RETURN
    if not (4.0 <= req_ret <= 40.0):
        input_warnings.append(f"REQUIRED_RETURN_OUT_OF_BOUNDS({req_ret}); clamped to 12%")
        req_ret = 12.0
    try:
        raw_hz = int(horizon_years if horizon_years is not None else (getattr(config, "VALUATION_HORIZON_YEARS", _DEFAULT_HORIZON) or _DEFAULT_HORIZON))
    except (TypeError, ValueError):
        raw_hz = _DEFAULT_HORIZON
    if raw_hz < 1 or raw_hz > 10:
        input_warnings.append(f"HORIZON_OUT_OF_BOUNDS({raw_hz}); clamped to 1..10")
    hz = max(1, min(10, raw_hz))
    raw_probs = scenario_probs if isinstance(scenario_probs, dict) else getattr(config, "VALUATION_SCENARIO_PROBS", _DEFAULT_PROBS)
    probs = {k: _num((raw_probs or {}).get(k)) for k in ("bear", "base", "bull")}
    if any(v is None or v < 0 for v in probs.values()) or sum(probs.values() or []) <= 0:
        probs = dict(_DEFAULT_PROBS)
    psum = sum(float(v) for v in probs.values())
    probs = {k: round(float(v) / psum * 100.0, 2) for k, v in probs.items()}

    ltp = x["ltp"]
    pe = x["pe_ttm"]
    ind_pe = x["industry_pe"]
    pe_pos = pe if (pe is not None and pe > 0) else None
    ind_pe_pos = ind_pe if (ind_pe is not None and ind_pe > 0) else None
    mcap = x["market_cap_cr"]
    annual_pat = x["annual_pat_cr"]
    missing: list[str] = []
    if ltp is None or ltp <= 0:
        missing.append("ltp")

    # Earnings / EPS anchor: prefer current positive PE-implied EPS; else PAT / market cap.
    eps: float | None = None
    if ltp and ltp > 0 and pe_pos:
        eps = ltp / pe_pos
    elif ltp and ltp > 0 and annual_pat and annual_pat > 0 and mcap and mcap > 0:
        eps = ltp * annual_pat / mcap
    if eps is not None and not math.isfinite(eps):
        eps = None
    if eps is None or eps <= 0:
        missing.append("earnings_anchor")
    if annual_pat is None and mcap is not None and pe_pos:
        try:
            annual_pat = mcap / pe_pos
        except (OverflowError, ZeroDivisionError):
            annual_pat = None
        if annual_pat is not None and not math.isfinite(annual_pat):
            annual_pat = None
    if annual_pat is None and (eps is None or eps <= 0):
        missing.append("annual_pat_cr")

    b_raw = bundle if isinstance(bundle, dict) else {}
    cyc_company = is_cyclical_company(b_raw.get("metrics"), b_raw.get("snapshot"))
    cyc_flag = any(
        isinstance(f, dict) and str(f.get("code") or "").upper() == "CYCLICAL_PEAK_RISK"
        for f in (b_raw.get("red_flags") or [])
    )
    base_growth, growth_inputs = _base_growth(
        x, is_cyclical=cyc_company, has_cyclical_flag=cyc_flag
    )
    if base_growth is None:
        missing.append("pat_growth")

    if pe_pos and ind_pe_pos:
        exit_base = min(pe_pos, ind_pe_pos)
    else:
        exit_base = pe_pos or ind_pe_pos
    if exit_base is None or exit_base <= 0:
        missing.append("exit_pe")
        exit_base = None
    pe_min = float(getattr(config, "VALUATION_EXIT_PE_MIN", 8.0) or 8.0)
    pe_max = float(getattr(config, "VALUATION_EXIT_PE_MAX", 45.0) or 45.0)
    # Never artificially expand a low-PE cyclical (e.g. 4.5x refiner) up to 8.0x in the base case
    eff_pe_min = min(pe_pos, pe_min) if (pe_pos is not None and (cyc_company or cyc_flag or pe_pos < pe_min)) else pe_min
    low_pe_no_expand = bool(exit_base is not None and pe_pos is not None and pe_pos < pe_min)
    if exit_base is not None:
        exit_base = _clamp(float(exit_base), eff_pe_min, pe_max)

    peer: dict[str, Any] = {
        "pe_discount_pct": None,
        "pe_vs_industry": "UNKNOWN",
        "roe_spread_pp": None,
        "roce_spread_pp": None,
        "pat_growth_spread_pp": None,
        "revenue_growth_spread_pp": None,
        "quality_vs_industry": "UNKNOWN",
    }
    if pe_pos and ind_pe_pos:
        disc = round((1.0 - pe_pos / ind_pe_pos) * 100.0, 2)
        peer["pe_discount_pct"] = disc
        peer["pe_vs_industry"] = "DISCOUNT" if disc >= 10.0 else ("PREMIUM" if disc <= -10.0 else "IN_LINE")
    if x["roe_pct"] is not None and x["industry_roe_pct"] is not None:
        peer["roe_spread_pp"] = round(x["roe_pct"] - x["industry_roe_pct"], 2)
    if x["roce_pct"] is not None and x["industry_roce_pct"] is not None:
        peer["roce_spread_pp"] = round(x["roce_pct"] - x["industry_roce_pct"], 2)
    pat_g = x["pat_growth_quarter_pct"] if x["pat_growth_quarter_pct"] is not None else x["pat_growth_annual_pct"]
    rev_g = x["revenue_growth_quarter_pct"] if x["revenue_growth_quarter_pct"] is not None else x["revenue_growth_annual_pct"]
    if pat_g is not None and x["industry_pat_growth_pct"] is not None:
        peer["pat_growth_spread_pp"] = round(pat_g - x["industry_pat_growth_pct"], 2)
    spreads = [peer["roe_spread_pp"], peer["roce_spread_pp"], peer["pat_growth_spread_pp"]]
    avail_spreads = [s for s in spreads if s is not None]
    if avail_spreads:
        avg_spread = sum(avail_spreads) / len(avail_spreads)
        peer["quality_vs_industry"] = "ABOVE" if avg_spread > 0 else ("BELOW" if avg_spread < 0 else "IN_LINE")

    warnings: list[str] = list(input_warnings) + [
        "METHOD_LIMITATION: two-stage earnings-power proxy using PAT/PE; not a full FCFF DCF; FCF/cash conversion not verified.",
        "EXIT_MULTIPLE_ANCHORED_TO_CURRENT_OR_INDUSTRY_PE; scenario probabilities are policy priors, not statistically calibrated yet.",
    ]
    if growth_inputs.get("cyclical_haircut"):
        warnings.append(
            f"CYCLICAL_GROWTH_HAIRCUT_APPLIED: raw {growth_inputs.get('raw_blended')}% faded to {base_growth}%."
        )
    if low_pe_no_expand:
        warnings.append(
            f"LOW_PE_NO_EXPANSION_FLOOR: kept exit PE floor at {eff_pe_min:.2f}x instead of expanding to {pe_min:.1f}x."
        )
    if x.get("ocf_cr") is None:
        warnings.append("OCF_CAPEX_UNAVAILABLE: cash-flow DCF cannot be computed from current fields.")

    implied_growth = round(req_ret - (100.0 / pe_pos), 2) if pe_pos else None
    if implied_growth is not None and not math.isfinite(implied_growth):
        implied_growth = None
    if implied_growth is not None and (implied_growth < -25.0 or implied_growth > 30.0):
        warnings.append(f"IMPLIED_GROWTH_EXTREME({implied_growth}%); clamped for sanity")
        implied_growth = _clamp(implied_growth, -50.0, 50.0)
    growth_gap = round(base_growth - implied_growth, 2) if (base_growth is not None and implied_growth is not None) else None
    if growth_gap is not None and not math.isfinite(growth_gap):
        growth_gap = None

    scenarios: list[dict[str, Any]] = []
    expected_value: float | None = None
    expected_upside: float | None = None
    expected_annualized: float | None = None
    verdict = "INSUFFICIENT"
    confidence = "LOW"

    coverage_fields = (
        "ltp", "market_cap_cr", "pe_ttm", "industry_pe", "roe_pct", "industry_roe_pct",
        "roce_pct", "industry_roce_pct", "piotroski", "debt_equity", "promoter_pledge_pct",
        "sloan_ratio", "altman_z", "pat_growth_annual_pct", "pat_growth_quarter_pct",
        "revenue_growth_annual_pct", "revenue_growth_quarter_pct", "annual_pat_cr",
        "quarterly_pat_cr",
    )
    present_n = sum(1 for k in coverage_fields if x.get(k) is not None)
    coverage_pct = round(100.0 * present_n / len(coverage_fields), 1)

    if (annual_pat is not None and annual_pat < 0) or (x.get("quarterly_pat_cr") is not None and float(x["quarterly_pat_cr"]) < 0):
        warnings.append("NEGATIVE_EARNINGS: earnings-power valuation is not meaningful with negative PAT.")
        missing.append("positive_earnings")
    if not missing and eps is not None and exit_base is not None and base_growth is not None and ltp is not None:
        if base_growth >= 0:
            bear_g = _clamp(base_growth * 0.25, -20.0, 10.0)
        else:
            bear_g = _clamp(base_growth * 1.25, -30.0, 0.0)
        bull_g = _clamp(base_growth + max(5.0, abs(base_growth) * 0.25), -10.0, 40.0)
        if bull_g < base_growth:
            bull_g = base_growth
        if bear_g > base_growth:
            bear_g = base_growth
        bear_pe = _clamp(exit_base * 0.75, min(eff_pe_min, exit_base * 0.75), pe_max)
        base_pe = _clamp(exit_base, eff_pe_min, pe_max)
        bull_pe = _clamp(exit_base * 1.15, eff_pe_min, pe_max)
        growths = {"bear": round(bear_g, 2), "base": round(base_growth, 2), "bull": round(bull_g, 2)}
        exit_pes = {"bear": round(bear_pe, 2), "base": round(base_pe, 2), "bull": round(bull_pe, 2)}
        non_finite = False
        for name in ("bear", "base", "bull"):
            g = growths[name]
            try:
                eps_future = eps * (1.0 + g / 100.0) ** hz
                terminal_price = eps_future * exit_pes[name]
                fair = terminal_price / ((1.0 + req_ret / 100.0) ** hz)
                upside = (fair / ltp - 1.0) * 100.0
            except (OverflowError, ValueError):
                non_finite = True
                break
            if not all(math.isfinite(v) for v in (eps_future, terminal_price, fair, upside)):
                non_finite = True
                break
            scenarios.append({
                "name": name,
                "probability_pct": probs[name],
                "growth_pct": g,
                "exit_pe": exit_pes[name],
                "future_eps": round(eps_future, 4),
                "fair_value": round(fair, 2),
                "upside_pct": round(upside, 2),
            })
        if non_finite:
            scenarios = []
            warnings.append("NON_FINITE_VALUATION_OUTPUT: scenario math overflowed; marked insufficient.")
            missing.append("non_finite_valuation")
    if scenarios:
        expected_value = round(sum(s["probability_pct"] / 100.0 * s["fair_value"] for s in scenarios), 2)
        if not math.isfinite(expected_value):
            expected_value = None
            scenarios = []
            missing.append("non_finite_valuation")
        else:
            expected_upside = round((expected_value / ltp - 1.0) * 100.0, 2)
            if not math.isfinite(expected_upside):
                expected_upside = None
                expected_value = None
                scenarios = []
                missing.append("non_finite_valuation")
    if scenarios and expected_value is not None and expected_upside is not None:
        if expected_value > 0:
            try:
                expected_annualized = round(((expected_value / ltp) ** (1.0 / hz) - 1.0) * 100.0, 2)
            except (OverflowError, ValueError, ZeroDivisionError):
                expected_annualized = None
            if expected_annualized is not None and not math.isfinite(expected_annualized):
                expected_annualized = None
        pe_disc = peer["pe_discount_pct"]
        if expected_upside >= 20.0 and (pe_disc is None or pe_disc >= -15.0):
            verdict = "UNDERVALUED"
        elif expected_upside <= -10.0 or (pe_disc is not None and pe_disc <= -25.0 and expected_upside < 0):
            verdict = "OVERVALUED"
        else:
            verdict = "FAIRLY_VALUED"
        core_high = all(x.get(k) is not None for k in ("ltp", "pe_ttm", "industry_pe", "annual_pat_cr", "quarterly_pat_cr", "pat_growth_annual_pct", "pat_growth_quarter_pct", "revenue_growth_annual_pct", "revenue_growth_quarter_pct", "market_cap_cr"))
        if core_high:
            confidence = "HIGH"
        elif present_n >= 8:
            confidence = "MEDIUM"
        else:
            confidence = "LOW"

    status = "OK" if scenarios else "INSUFFICIENT"
    return {
        "status": status,
        "method": "two_stage_earnings_multiple_scenarios",
        "verdict": verdict,
        "confidence": confidence,
        "coverage_pct": coverage_pct,
        "missing": list(dict.fromkeys(missing)),
        "inputs": {
            "ltp": ltp, "market_cap_cr": mcap, "pe_ttm": pe, "industry_pe": ind_pe,
            "annual_pat_cr": annual_pat, "quarterly_pat_cr": x["quarterly_pat_cr"],
            "annual_revenue_cr": x["annual_revenue_cr"], "quarterly_revenue_cr": x["quarterly_revenue_cr"],
            "eps_anchor": round(eps, 4) if eps is not None else None,
            "pat_growth_inputs": growth_inputs,
            "consensus_target": x["consensus_target"], "consensus_upside_pct": x["consensus_upside_pct"],
        },
        "assumptions": {
            "required_return_pct": req_ret,
            "horizon_years": hz,
            "scenario_probabilities_pct": probs,
            "exit_pe_min": pe_min,
            "exit_pe_max": pe_max,
            "exit_pe_base": round(exit_base, 2) if exit_base is not None else None,
        },
        "peer_relative": peer,
        "reverse_implied_growth_pct": implied_growth,
        "base_growth_pct": base_growth,
        "growth_gap_pp": growth_gap,
        "forward_pe": round(ltp / x["forward_fy2_eps"], 2) if (ltp and ltp > 0 and x.get("forward_fy2_eps") and x["forward_fy2_eps"] > 0) else None,
        "forward_fy2_label": x.get("forward_fy2_label") or "",
        "forward_fcf_cr": x.get("forward_fcf_cr"),
        "forward_capex_cr": x.get("forward_capex_cr"),
        "forward_fcf_yield_pct": round((x["forward_fcf_cr"] / mcap) * 100.0, 2) if (x.get("forward_fcf_cr") is not None and mcap and mcap > 0) else None,
        "forward_eps_dispersion_pct": x.get("forward_eps_dispersion_pct"),
        "scenarios": scenarios,
        "expected_value": expected_value,
        "expected_upside_pct": expected_upside,
        "expected_annualized_pct": expected_annualized,
        "warnings": warnings,
        "provenance": {
            "model_version": "valuation_v1_earnings_power",
            "cash_flow_basis": "PAT proxy (OCF/capex not verified)" if x.get("ocf_cr") is None else "OCF available; FCFF DCF helper not automatically substituted",
            "is_tri_benchmark": False,
        },
    }


def compute_fcff_dcf(
    *,
    fcf_base_cr: float | None,
    shares_cr: float | None,
    wacc_pct: float = 12.0,
    growth_stage1_pct: float = 10.0,
    years: int = 5,
    growth_terminal_pct: float = 4.0,
    net_debt_cr: float = 0.0,
) -> dict[str, Any]:
    """Pure FCFF two-stage DCF helper (zero LLM; explicit insufficient inputs)."""
    errors: list[str] = []
    warnings: list[str] = []
    fcf = _num(fcf_base_cr)
    shares = _num(shares_cr)
    wacc = _num(wacc_pct)
    g1 = _num(growth_stage1_pct)
    gt = _num(growth_terminal_pct)
    nd_raw = _num(net_debt_cr)
    if nd_raw is None:
        warnings.append("NET_DEBT_MISSING_ASSUMED_ZERO")
        nd = 0.0
    else:
        nd = nd_raw
    if fcf is None or fcf <= 0 or fcf > 1e12:
        errors.append("fcf_base_cr must be finite and in (0, 1e12]")
    if shares is None or shares <= 0 or shares > 1e9:
        errors.append("shares_cr must be finite and in (0, 1e9]")
    if wacc is None or g1 is None or gt is None:
        errors.append("wacc/growth must be numeric")
    elif wacc <= gt or wacc <= -50.0 or wacc > 80.0:
        errors.append("wacc must be > terminal growth and within sensible bounds")
    if g1 is not None and (g1 < -50.0 or g1 > 100.0):
        errors.append("growth_stage1_pct must be in [-50, 100]")
    if gt is not None and (gt < -10.0 or gt > 20.0):
        errors.append("growth_terminal_pct must be in [-10, 20]")
    try:
        yrs = int(years)
    except (TypeError, ValueError):
        yrs = 0
    if yrs < 1 or yrs > 20:
        errors.append("years must be 1..20")
    if errors:
        return {"status": "INSUFFICIENT", "errors": errors, "warnings": warnings, "assumptions": {}}
    w, g1d, gtd = wacc / 100.0, g1 / 100.0, gt / 100.0
    try:
        pv_stage1 = sum(fcf * (1.0 + g1d) ** t / (1.0 + w) ** t for t in range(1, yrs + 1))
        fcf_terminal = fcf * (1.0 + g1d) ** yrs * (1.0 + gtd)
        terminal_value = fcf_terminal / (w - gtd)
        pv_terminal = terminal_value / (1.0 + w) ** yrs
        ev = pv_stage1 + pv_terminal
        equity = ev - nd
        per_share = equity / shares
        if not all(math.isfinite(v) for v in (pv_stage1, pv_terminal, ev, equity, per_share)):
            raise OverflowError("non-finite dcf")
    except (OverflowError, ValueError):
        return {"status": "INSUFFICIENT", "errors": ["non_finite_dcf_output"], "warnings": warnings, "assumptions": {}}
    warnings.append("Terminal value dominates in high-growth/low-WACC cases; sensitivity required.")
    return {
        "status": "OK",
        "errors": [],
        "warnings": warnings,
        "enterprise_value_cr": round(ev, 2),
        "equity_value_cr": round(equity, 2),
        "per_share": round(per_share, 2),
        "assumptions": {
            "fcf_base_cr": fcf, "shares_cr": shares, "wacc_pct": wacc,
            "growth_stage1_pct": g1, "years": yrs,
            "growth_terminal_pct": gt, "net_debt_cr": nd,
            "pv_stage1_cr": round(pv_stage1, 2), "pv_terminal_cr": round(pv_terminal, 2),
        },
    }
