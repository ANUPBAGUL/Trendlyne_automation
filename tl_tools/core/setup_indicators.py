"""Deterministic setup indicators & regime-matched indicator router (0 LLM tokens).

Implements two orthogonal, lean setups using daily OHLCV candles from Upstox V3:
  A. `minervini_vcp_breakout` (0-5 stars): Stage-2 Trend Template, VCP / tight base
     with volume dry-up and higher-low floor integrity, volume-confirmed pivot breakout
     (anti-extension capped at +5%), RS + sector leadership, and earnings + tape gate.
     Also emits `t_minus_1_coiling` to surface tight bases BEFORE opening gap-ups.
  B. `quality_pullback` (0-4 stars): Grade-A / high business-score compounders pulling
     back constructively into 50/200 DMA support with selling-volume exhaustion and
     stabilization/reclaim signals (better aligned with 12M LTCG Indian investing).

Architecture follows the institutional 4-layer separation:
  Stage 0: Hard binary eligibility filters (surveillance, liquidity, critical forensics,
           binary event proximity, minimum candle history).
  Stage 1: Deterministic archetype classifier (BFSI, cyclical, catalyst, leader, compounder).
  Stage 2: Regime x archetype router (never chases breakouts in RISK_OFF).
  Stage 3: Continuous factors (risk-adjusted 6M/12M momentum, ATR contraction, dry-up,
           RS vs NIFTY 50) + human-readable stars and 1-click TradingView URL.
"""

from __future__ import annotations

import math
import statistics
from datetime import datetime
from typing import Any

import config
from tl_tools.approved.upstox_data import (
    _is_partial_intraday_bar,
    _period_return,
    _wilder_rsi,
)
from tl_tools.core.rules import is_bfsi_company, is_cyclical_company

DEFAULT_PIVOT_WINDOW = 20
DEFAULT_MIN_BREAKOUT_VOL = 1.4
DEFAULT_MAX_DRYUP_RATIO = 0.80
DEFAULT_MAX_ATR_CONTRACTION = 0.80
DEFAULT_MAX_EXTENSION_PCT = 5.0
DEFAULT_STOP_CAP_PCT = 7.0
MIN_BREAKOUT_BARS = 220  # 200-DMA + 20-bar slope (NSE 365d calendar pull yields ~246-248 bars)
MIN_PULLBACK_BARS = 200
NSE_1Y_BARS = 245

_CRITICAL_FORENSIC_CODES = frozenset({
    "FORENSIC_ACCRUAL_RISK",
    "FORENSIC_ALTMAN_DISTRESS",
    "FORENSIC_CFO_NEGATIVE_VS_PAT",
    "FORENSIC_HIGH_LEVERAGE",
    "FORENSIC_HIGH_PROMOTER_PLEDGE",
    "FORENSIC_NEGATIVE_PROFIT",
})


def _finite_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _round_opt(val: float | None, digits: int = 2) -> float | None:
    return round(val, digits) if val is not None and math.isfinite(val) else None


def _sma(values: list[float], period: int, offset_from_end: int = 0) -> float | None:
    end = len(values) - offset_from_end
    start = end - period
    if start < 0 or end <= 0 or end > len(values):
        return None
    return sum(values[start:end]) / period


def _true_ranges(candles: list[dict[str, float | str]]) -> list[float]:
    if not candles:
        return []
    trs: list[float] = []
    prev_close: float | None = None
    for bar in candles:
        high = float(bar["high"])
        low = float(bar["low"])
        close = float(bar["close"])
        if prev_close is None:
            tr = max(high - low, 0.0)
        else:
            tr = max(high - low, abs(high - prev_close), abs(low - prev_close))
        trs.append(tr)
        prev_close = close
    return trs


def _realized_annual_vol_pct(closes: list[float], window: int) -> float | None:
    if len(closes) < window + 1:
        return None
    rets: list[float] = []
    for i in range(len(closes) - window, len(closes)):
        prev = closes[i - 1]
        cur = closes[i]
        if prev <= 0 or cur <= 0:
            return None
        rets.append(math.log(cur / prev))
    if len(rets) < 2:
        return None
    stdev = statistics.stdev(rets)
    return stdev * math.sqrt(252.0) * 100.0


def _sanitize_candles(
    candles: list[dict[str, Any]] | None,
    *,
    drop_partial_intraday: bool = True,
    now_ist: datetime | None = None,
) -> list[dict[str, Any]]:
    if not candles:
        return []
    clean: list[dict[str, Any]] = []
    for raw in candles:
        if not isinstance(raw, dict):
            continue
        dt = str(raw.get("date") or "").strip()[:10]
        op = _finite_float(raw.get("open"))
        hi = _finite_float(raw.get("high"))
        lo = _finite_float(raw.get("low"))
        cl = _finite_float(raw.get("close"))
        vol = _finite_float(raw.get("volume"))
        if not dt or cl is None or cl <= 0:
            continue
        hi_v = hi if hi is not None and hi > 0 else cl
        lo_v = lo if lo is not None and lo > 0 else cl
        op_v = op if op is not None and op > 0 else cl
        vol_v = vol if vol is not None and vol >= 0 else 0.0
        clean.append({
            "date": dt,
            "open": op_v,
            "high": max(hi_v, lo_v, cl),
            "low": min(hi_v, lo_v, cl),
            "close": cl,
            "volume": vol_v,
        })
    clean.sort(key=lambda b: str(b["date"]))
    if drop_partial_intraday and clean and _is_partial_intraday_bar(str(clean[-1]["date"]), now_ist=now_ist):
        clean = clean[:-1]
    return clean


def build_tradingview_url(ticker: str, *, exchange: str | None = None) -> str:
    """Return a 1-click TradingView chart URL for manual visual confirmation."""
    tk = str(ticker or "").strip().upper()
    if not tk:
        return ""
    ex = str(exchange or "").strip().upper()
    if not ex:
        ex = "BSE" if tk.isdigit() else "NSE"
    return f"https://in.tradingview.com/chart/?symbol={ex}:{tk}"


def compute_continuous_factors(
    candles: list[dict[str, Any]] | None,
    *,
    nifty_candles: list[dict[str, Any]] | None = None,
    pivot_window: int = DEFAULT_PIVOT_WINDOW,
    drop_partial_intraday: bool = True,
    now_ist: datetime | None = None,
) -> dict[str, Any]:
    """Compute continuous institutional trend, VCP, volume, RS, and risk-adjusted momentum factors."""
    bars = _sanitize_candles(candles, drop_partial_intraday=drop_partial_intraday, now_ist=now_ist)
    n = len(bars)
    if n < 2:
        return {"bars_count": n, "close": None, "last_date": "", "avg_tv_cr_20d": None}

    closes = [float(b["close"]) for b in bars]
    highs = [float(b["high"]) for b in bars]
    lows = [float(b["low"]) for b in bars]
    vols = [float(b["volume"]) for b in bars]
    close = closes[-1]
    last_bar = bars[-1]
    last_date = str(last_bar["date"])

    sma_20 = _sma(closes, 20)
    sma_50 = _sma(closes, 50)
    sma_150 = _sma(closes, 150)
    sma_200 = _sma(closes, 200)
    sma_200_prev20 = _sma(closes, 200, offset_from_end=20)
    sma_200_slope_20d_pct = (
        ((sma_200 - sma_200_prev20) / sma_200_prev20) * 100.0
        if sma_200 is not None and sma_200_prev20 is not None and sma_200_prev20 > 0
        else None
    )

    look_52w = min(n, 252)
    high_52w = max(highs[-look_52w:]) if look_52w >= 200 else None
    low_52w = min(lows[-look_52w:]) if look_52w >= 200 else None
    pct_from_52w_high = (
        ((close - high_52w) / high_52w) * 100.0 if high_52w is not None and high_52w > 0 else None
    )
    pct_above_52w_low = (
        ((close - low_52w) / low_52w) * 100.0 if low_52w is not None and low_52w > 0 else None
    )

    trs = _true_ranges(bars)
    atr_10 = sum(trs[-10:]) / 10.0 if len(trs) >= 10 else None
    atr_30 = sum(trs[-30:]) / 30.0 if len(trs) >= 30 else None
    atr_contraction_ratio = (
        atr_10 / atr_30 if atr_10 is not None and atr_30 is not None and atr_30 > 0 else None
    )

    range_10d_pct: float | None = None
    prior_range_30d_pct: float | None = None
    range_contraction_ratio: float | None = None
    base_floor_intact: bool | None = None
    if n >= 40:
        hi_10 = max(highs[-10:])
        lo_10 = min(lows[-10:])
        hi_p30 = max(highs[-40:-10])
        lo_p30 = min(lows[-40:-10])
        if lo_10 > 0:
            range_10d_pct = ((hi_10 - lo_10) / lo_10) * 100.0
        if lo_p30 > 0:
            prior_range_30d_pct = ((hi_p30 - lo_p30) / lo_p30) * 100.0
        if range_10d_pct is not None and prior_range_30d_pct is not None and prior_range_30d_pct > 0:
            range_contraction_ratio = range_10d_pct / prior_range_30d_pct
        prior_floor = min(lows[-30:-10])
        base_floor_intact = lo_10 >= prior_floor * 0.99

    avg_vol_20d = sum(vols[-21:-1]) / 20.0 if n >= 21 else (sum(vols[:-1]) / max(1, n - 1))
    vol_ratio_20d = vols[-1] / avg_vol_20d if avg_vol_20d > 0 else None
    vol_dryup_ratio: float | None = None
    if n >= 50:
        avg_vol_50d = sum(vols[-50:]) / 50.0
        med_vol_10d = statistics.median(vols[-10:])
        if avg_vol_50d > 0:
            vol_dryup_ratio = med_vol_10d / avg_vol_50d

    avg_tv_cr_20d: float | None = None
    if n >= 20:
        tv_vals = [float(b["close"]) * float(b["volume"]) / 1e7 for b in bars[-20:]]
        avg_tv_cr_20d = sum(tv_vals) / len(tv_vals)

    pw = max(5, int(pivot_window))
    pivot_high = max(highs[-pw - 1 : -1]) if n >= pw + 1 else None
    pct_vs_pivot = (
        ((close - pivot_high) / pivot_high) * 100.0
        if pivot_high is not None and pivot_high > 0
        else None
    )

    rsi_14 = _wilder_rsi(closes, 14)
    rsi_prev_3d = _wilder_rsi(closes[:-3], 14) if n >= 18 else None

    ret_1m = _period_return(closes, 21)
    ret_3m = _period_return(closes, 63)
    ret_6m = _period_return(closes, 126)
    ret_12m = _period_return(closes, NSE_1Y_BARS) if n >= NSE_1Y_BARS + 1 else None

    vol_6m = _realized_annual_vol_pct(closes, 126)
    vol_12m = _realized_annual_vol_pct(closes, NSE_1Y_BARS) if n >= NSE_1Y_BARS + 1 else None
    risk_adj_6m = (ret_6m / vol_6m) if ret_6m is not None and vol_6m is not None and vol_6m > 0 else None
    risk_adj_12m = (ret_12m / vol_12m) if ret_12m is not None and vol_12m is not None and vol_12m > 0 else None
    ram_parts = [x for x in (risk_adj_6m, risk_adj_12m) if x is not None]
    risk_adj_score = (sum(ram_parts) / len(ram_parts)) if ram_parts else None

    rs_nifty_1m: float | None = None
    rs_nifty_3m: float | None = None
    ret_12m_1m: float | None = None
    nifty_ret_12m_1m: float | None = None
    rs_12m_1m: float | None = None
    dual_mom_12_1_pass: bool | None = None
    if n >= NSE_1Y_BARS + 1 and closes[-NSE_1Y_BARS - 1] > 0:
        ret_12m_1m = ((closes[-22] - closes[-NSE_1Y_BARS - 1]) / closes[-NSE_1Y_BARS - 1]) * 100.0
    nb = _sanitize_candles(nifty_candles, drop_partial_intraday=drop_partial_intraday, now_ist=now_ist)
    if nb:
        n_closes = [float(b["close"]) for b in nb]
        n_ret_1m = _period_return(n_closes, 21)
        n_ret_3m = _period_return(n_closes, 63)
        if ret_1m is not None and n_ret_1m is not None:
            rs_nifty_1m = ret_1m - n_ret_1m
        if ret_3m is not None and n_ret_3m is not None:
            rs_nifty_3m = ret_3m - n_ret_3m
        if len(n_closes) >= NSE_1Y_BARS + 1 and n_closes[-NSE_1Y_BARS - 1] > 0:
            nifty_ret_12m_1m = ((n_closes[-22] - n_closes[-NSE_1Y_BARS - 1]) / n_closes[-NSE_1Y_BARS - 1]) * 100.0
    if ret_12m_1m is not None and nifty_ret_12m_1m is not None:
        rs_12m_1m = ret_12m_1m - nifty_ret_12m_1m
        dual_mom_12_1_pass = bool(ret_12m_1m > 0 and ret_12m_1m > nifty_ret_12m_1m)

    bar_range = float(last_bar["high"]) - float(last_bar["low"])
    close_pos_in_bar = ((close - float(last_bar["low"])) / bar_range) if bar_range > 0 else 0.5
    reclaimed_dma = bool(
        n >= 2
        and (
            (sma_20 is not None and closes[-2] < sma_20 and close >= sma_20)
            or (sma_50 is not None and closes[-2] < sma_50 and close >= sma_50)
        )
    )

    tight_base = bool(
        (atr_contraction_ratio is not None and atr_contraction_ratio <= DEFAULT_MAX_ATR_CONTRACTION)
        or (range_10d_pct is not None and range_10d_pct <= 8.0)
    )
    t_minus_1_coiling = bool(
        tight_base
        and vol_dryup_ratio is not None
        and vol_dryup_ratio <= DEFAULT_MAX_DRYUP_RATIO
        and base_floor_intact is True
        and pct_vs_pivot is not None
        and -6.0 <= pct_vs_pivot <= 0.0
        and (sma_50 is None or close >= sma_50 * 0.98)
    )

    swing_stop_ref: float | None = None
    if pivot_high is not None and pivot_high > 0 and n >= 10:
        recent_low = min(lows[-10:])
        capped_floor = pivot_high * (1.0 - DEFAULT_STOP_CAP_PCT / 100.0)
        cand = max(recent_low, capped_floor)
        swing_stop_ref = min(cand, close * (1.0 - 0.01)) if cand >= close else cand

    return {
        "bars_count": n,
        "last_date": last_date,
        "close": _round_opt(close),
        "sma_20": _round_opt(sma_20),
        "sma_50": _round_opt(sma_50),
        "sma_150": _round_opt(sma_150),
        "sma_200": _round_opt(sma_200),
        "sma_200_slope_20d_pct": _round_opt(sma_200_slope_20d_pct),
        "high_52w": _round_opt(high_52w),
        "low_52w": _round_opt(low_52w),
        "pct_from_52w_high": _round_opt(pct_from_52w_high),
        "pct_above_52w_low": _round_opt(pct_above_52w_low),
        "atr_10": _round_opt(atr_10),
        "atr_30": _round_opt(atr_30),
        "atr_contraction_ratio": _round_opt(atr_contraction_ratio, 3),
        "range_10d_pct": _round_opt(range_10d_pct),
        "prior_range_30d_pct": _round_opt(prior_range_30d_pct),
        "range_contraction_ratio": _round_opt(range_contraction_ratio, 3),
        "base_floor_intact": base_floor_intact,
        "vol_ratio_20d": _round_opt(vol_ratio_20d, 3),
        "vol_dryup_ratio": _round_opt(vol_dryup_ratio, 3),
        "avg_tv_cr_20d": _round_opt(avg_tv_cr_20d),
        "pivot_window": pw,
        "pivot_high": _round_opt(pivot_high),
        "pct_vs_pivot": _round_opt(pct_vs_pivot),
        "rsi_14": _round_opt(rsi_14),
        "rsi_prev_3d": _round_opt(rsi_prev_3d),
        "ret_1m_pct": _round_opt(ret_1m),
        "ret_3m_pct": _round_opt(ret_3m),
        "ret_6m_pct": _round_opt(ret_6m),
        "ret_12m_pct": _round_opt(ret_12m),
        "realized_vol_6m_pct": _round_opt(vol_6m),
        "realized_vol_12m_pct": _round_opt(vol_12m),
        "risk_adj_mom_6m": _round_opt(risk_adj_6m, 3),
        "risk_adj_mom_12m": _round_opt(risk_adj_12m, 3),
        "risk_adj_mom_score": _round_opt(risk_adj_score, 3),
        "rs_nifty_1m_pct": _round_opt(rs_nifty_1m),
        "rs_nifty_3m_pct": _round_opt(rs_nifty_3m),
        "ret_12m_1m_pct": _round_opt(ret_12m_1m),
        "nifty_ret_12m_1m_pct": _round_opt(nifty_ret_12m_1m),
        "rs_12m_1m_pct": _round_opt(rs_12m_1m),
        "dual_mom_12_1_pass": dual_mom_12_1_pass,
        "close_pos_in_bar": _round_opt(close_pos_in_bar, 3),
        "reclaimed_dma": reclaimed_dma,
        "t_minus_1_coiling": t_minus_1_coiling,
        "swing_stop_ref": _round_opt(swing_stop_ref),
    }


def evaluate_stage0_eligibility(
    factors: dict[str, Any],
    *,
    sleeve: str = "long_term",
    forensics: dict[str, Any] | None = None,
    is_bfsi: bool = False,
    surveillance: bool = False,
    binary_event_near: bool = False,
) -> dict[str, Any]:
    """Stage 0 hard binary investability & safety vetoes (never predicts return)."""
    vetoes: list[str] = []
    if surveillance:
        vetoes.append("ASM_GSM_SURVEILLANCE")

    sleeve_cfg = (getattr(config, "SLEEVE_RULES", {}) or {}).get(sleeve) or {}
    min_adv = float(sleeve_cfg.get("min_adv_cr", 2.0) or 0.0)
    adv = _finite_float(factors.get("avg_tv_cr_20d"))
    if min_adv > 0 and adv is not None and adv < min_adv:
        vetoes.append(f"LOW_LIQUIDITY({adv:.1f}Cr<{min_adv:.0f}Cr)")

    if isinstance(forensics, dict):
        for fl in forensics.get("flags") or []:
            if not isinstance(fl, dict):
                continue
            code = str(fl.get("code") or "")
            sev = str(fl.get("severity") or "").lower()
            if sev == "critical" and code in _CRITICAL_FORENSIC_CODES:
                if is_bfsi and code in (
                    "FORENSIC_ACCRUAL_RISK",
                    "FORENSIC_ALTMAN_DISTRESS",
                    "FORENSIC_CFO_NEGATIVE_VS_PAT",
                    "FORENSIC_HIGH_LEVERAGE",
                ):
                    continue
                vetoes.append(code)

    if binary_event_near:
        vetoes.append("BINARY_EVENT_NEAR")

    bars_count = int(factors.get("bars_count") or 0)
    if bars_count < MIN_PULLBACK_BARS:
        vetoes.append(f"INSUFFICIENT_HISTORY({bars_count}<{MIN_PULLBACK_BARS})")

    return {
        "eligible": len(vetoes) == 0,
        "vetoes": list(dict.fromkeys(vetoes)),
        "bars_ok_for_breakout": bars_count >= MIN_BREAKOUT_BARS,
        "bars_ok_for_pullback": bars_count >= MIN_PULLBACK_BARS,
    }


def classify_stock_archetype(
    factors: dict[str, Any],
    *,
    is_bfsi: bool = False,
    is_cyclical: bool = False,
    business_score: float | None = None,
    has_catalyst: bool = False,
) -> str:
    """Stage 1 deterministic stock archetype classifier."""
    if is_bfsi:
        return "BFSI_FINANCIAL"
    if has_catalyst:
        return "CATALYST_PEAD"
    if is_cyclical:
        return "CYCLICAL_OR_TURNAROUND"

    cl = _finite_float(factors.get("close"))
    s50 = _finite_float(factors.get("sma_50"))
    s200 = _finite_float(factors.get("sma_200"))
    rs1 = _finite_float(factors.get("rs_nifty_1m_pct"))
    rs3 = _finite_float(factors.get("rs_nifty_3m_pct"))
    adv = _finite_float(factors.get("avg_tv_cr_20d"))
    stage2_ish = bool(
        cl is not None
        and s50 is not None
        and s200 is not None
        and cl > s50 > s200
        and (rs1 is None or rs1 > 0)
        and (rs3 is None or rs3 > 0)
        and (adv is None or adv >= 10.0)
    )
    if stage2_ish:
        return "STAGE2_LEADER"
    if business_score is not None and business_score >= 60.0:
        return "QUALITY_COMPOUNDER"
    return "QUALITY_COMPOUNDER" if (cl is not None and s200 is not None and cl >= s200 * 0.92) else "STAGE2_LEADER"


def score_minervini_vcp_breakout(
    factors: dict[str, Any],
    *,
    regime_stance: str = "NEUTRAL",
    sector_headwind: bool | None = None,
    earnings_accelerating: bool | None = None,
    min_breakout_vol: float = DEFAULT_MIN_BREAKOUT_VOL,
    max_extension_pct: float = DEFAULT_MAX_EXTENSION_PCT,
) -> dict[str, Any]:
    """Indicator A: Minervini SEPA / VCP breakout (0-5 stars) + T-1 coiling state."""
    passed: list[str] = []
    failed: list[str] = []
    gaps: list[str] = []
    stars = 0

    cl = _finite_float(factors.get("close"))
    s50 = _finite_float(factors.get("sma_50"))
    s150 = _finite_float(factors.get("sma_150"))
    s200 = _finite_float(factors.get("sma_200"))
    s200_slope = _finite_float(factors.get("sma_200_slope_20d_pct"))
    pct_hi = _finite_float(factors.get("pct_from_52w_high"))
    pct_lo = _finite_float(factors.get("pct_above_52w_low"))
    atr_r = _finite_float(factors.get("atr_contraction_ratio"))
    rng10 = _finite_float(factors.get("range_10d_pct"))
    dryup = _finite_float(factors.get("vol_dryup_ratio"))
    floor_ok = factors.get("base_floor_intact")
    pivot = _finite_float(factors.get("pivot_high"))
    pct_piv = _finite_float(factors.get("pct_vs_pivot"))
    vol_r = _finite_float(factors.get("vol_ratio_20d"))
    rsi = _finite_float(factors.get("rsi_14"))
    rs1 = _finite_float(factors.get("rs_nifty_1m_pct"))
    rs3 = _finite_float(factors.get("rs_nifty_3m_pct"))
    bars_count = int(factors.get("bars_count") or 0)

    # Star 1: Stage-2 Trend Template
    if (
        bars_count < MIN_BREAKOUT_BARS
        or cl is None
        or s50 is None
        or s150 is None
        or s200 is None
        or s200_slope is None
        or pct_hi is None
        or pct_lo is None
    ):
        gaps.append(f"stage2_template_incomplete(bars={bars_count})")
        failed.append(f"★1 Trend Template: insufficient {MIN_BREAKOUT_BARS}-bar history")
    elif cl > s50 > s150 > s200 and s200_slope > 0 and pct_lo >= 30.0 and pct_hi >= -25.0:
        stars += 1
        passed.append(
            f"★1 Stage-2 Trend Template (200DMA {s200_slope:+.1f}%/20d, {pct_lo:+.0f}% off 52W low, {pct_hi:+.1f}% vs high)"
        )
    else:
        failed.append(
            f"★1 Stage-2 Trend Template failed (200DMA slope={s200_slope:.1f}%, vs52wH={pct_hi:.1f}%, vs52wL={pct_lo:+.1f}%)"
        )

    # Star 2: VCP / Tight Base + Volume Dry-Up + No Cascading Lows
    tight = (atr_r is not None and atr_r <= DEFAULT_MAX_ATR_CONTRACTION) or (rng10 is not None and rng10 <= 8.0)
    if dryup is None or floor_ok is None:
        gaps.append("vcp_base_incomplete")
        failed.append("★2 VCP Base: insufficient volume/range history")
    elif tight and dryup <= DEFAULT_MAX_DRYUP_RATIO and floor_ok is True and (s50 is None or (cl is not None and cl >= s50 * 0.98)):
        stars += 1
        atr_txt = f"ATR10/30={atr_r:.2f}" if atr_r is not None else f"10d rng={rng10:.1f}%"
        passed.append(f"★2 VCP Base + higher-low floor ({atr_txt}, dry-up {dryup:.2f}x)")
    else:
        reason = "cascading lows" if floor_ok is False else f"dry-up={dryup:.2f}x, ATR10/30={atr_r if atr_r is not None else 'n/a'}"
        failed.append(f"★2 VCP Base not tight ({reason})")

    # Star 3: Volume-Confirmed Pivot Breakout (Anti-Extension)
    extended = bool(
        (pct_piv is not None and pct_piv > max_extension_pct)
        or (rsi is not None and rsi >= 75.0)
    )
    if pivot is None or pct_piv is None or vol_r is None or cl is None:
        gaps.append("pivot_incomplete")
        failed.append("★3 Volume Pivot: missing pivot/volume data")
    elif cl > pivot and vol_r >= min_breakout_vol and pct_piv <= max_extension_pct:
        stars += 1
        passed.append(f"★3 Confirmed Pivot Breakout (close {cl:.2f} > {pivot:.2f}, {vol_r:.2f}x vol, {pct_piv:+.1f}%)")
    elif cl > pivot and pct_piv > max_extension_pct:
        failed.append(f"★3 EXTENDED past pivot ({pct_piv:+.1f}% > +{max_extension_pct:.1f}% max chase)")
    else:
        failed.append(f"★3 Pivot not triggered (vs pivot {pct_piv:+.1f}%, vol {vol_r:.2f}x)")

    # Star 4: Relative Strength + Sector Leadership
    if rs1 is None or rs3 is None:
        gaps.append("nifty_rs_missing")
        failed.append("★4 RS Leadership: NIFTY 50 benchmark candles missing")
    elif rs1 > 0 and rs3 > 0 and sector_headwind is not True:
        stars += 1
        sec_txt = "sector OK" if sector_headwind is False else "sector n/a"
        passed.append(f"★4 RS Leader (1M {rs1:+.1f}%, 3M {rs3:+.1f}% vs NIFTY, {sec_txt})")
    else:
        sec_fail = "sector headwind" if sector_headwind is True else f"1M {rs1:+.1f}%, 3M {rs3:+.1f}%"
        failed.append(f"★4 RS/Sector weak ({sec_fail})")

    # Star 5: Earnings Acceleration + Non-RISK_OFF Tape
    regime_u = str(regime_stance or "NEUTRAL").strip().upper()
    if earnings_accelerating is None:
        gaps.append("earnings_growth_missing")
        failed.append("★5 Earnings + Tape: earnings acceleration unknown")
    elif earnings_accelerating and regime_u != "RISK_OFF":
        stars += 1
        passed.append(f"★5 Earnings accelerating & tape {regime_u}")
    else:
        failed.append(f"★5 Earnings/Tape blocked (accel={earnings_accelerating}, regime={regime_u})")

    coiling = bool(factors.get("t_minus_1_coiling"))
    if regime_u == "RISK_OFF":
        state = "BLOCKED"
    elif extended:
        state = "EXTENDED"
    elif stars >= 4 and cl is not None and pivot is not None and cl > pivot and vol_r is not None and vol_r >= min_breakout_vol:
        state = "READY"
    elif coiling or (stars >= 3 and bool(floor_ok)):
        state = "FORMING"
    else:
        state = "INVALIDATED"

    return {
        "indicator": "minervini_vcp_breakout",
        "stars": stars,
        "max_stars": 5,
        "state": state,
        "extended": extended,
        "t_minus_1_coiling": coiling,
        "stop_ref": factors.get("swing_stop_ref"),
        "reasons_pass": passed,
        "reasons_fail": failed,
        "data_gaps": gaps,
    }


def score_quality_pullback(
    factors: dict[str, Any],
    *,
    business_score: float | None = None,
    has_critical_forensics: bool = False,
) -> dict[str, Any]:
    """Indicator B: LTCG Quality Support Pullback (0-4 stars)."""
    passed: list[str] = []
    failed: list[str] = []
    gaps: list[str] = []
    stars = 0

    cl = _finite_float(factors.get("close"))
    s200 = _finite_float(factors.get("sma_200"))
    pct_hi = _finite_float(factors.get("pct_from_52w_high"))
    dryup = _finite_float(factors.get("vol_dryup_ratio"))
    rsi = _finite_float(factors.get("rsi_14"))
    rsi_prev = _finite_float(factors.get("rsi_prev_3d"))
    close_pos = _finite_float(factors.get("close_pos_in_bar"))
    reclaimed = bool(factors.get("reclaimed_dma"))
    floor_ok = factors.get("base_floor_intact")

    # Star 1: Strong Business + Clean Forensics
    if business_score is None:
        gaps.append("business_score_missing")
        failed.append("★1 Quality Business: business_score missing")
    elif business_score >= 60.0 and not has_critical_forensics:
        stars += 1
        passed.append(f"★1 Quality Business (score {business_score:.0f}/100, clean forensics)")
    else:
        failed.append(f"★1 Quality weak/flagged (score={business_score:.0f}, crit_forensic={has_critical_forensics})")

    # Star 2: Constructive Pullback Near Structural Support
    if pct_hi is None or cl is None or s200 is None:
        gaps.append("pullback_history_incomplete")
        failed.append("★2 Constructive Pullback: insufficient 200-bar history")
    elif -28.0 <= pct_hi <= -6.0 and cl >= s200 * 0.92:
        stars += 1
        passed.append(f"★2 Constructive Pullback ({pct_hi:+.1f}% vs 52W high, holding near 200DMA {s200:.1f})")
    else:
        failed.append(f"★2 Pullback outside zone (vs52wH={pct_hi:+.1f}%, close={cl:.1f} vs 200DMA={s200:.1f})")

    # Star 3: Selling Exhaustion / Volume Dry-Up
    if dryup is None:
        gaps.append("dryup_missing")
        failed.append("★3 Selling Exhaustion: volume history missing")
    elif dryup <= 0.85:
        stars += 1
        passed.append(f"★3 Selling Exhaustion (10d med vol {dryup:.2f}x of 50d avg)")
    else:
        failed.append(f"★3 Selling pressure elevated (dry-up {dryup:.2f}x > 0.85x)")

    # Star 4: Stabilization / Reclaim
    rsi_turn = rsi is not None and rsi_prev is not None and 33.0 <= rsi <= 55.0 and rsi > rsi_prev
    bull_close = close_pos is not None and close_pos >= 0.60
    if rsi_turn or reclaimed or (bull_close and floor_ok is True):
        stars += 1
        bits: list[str] = []
        if rsi_turn:
            bits.append(f"RSI curling {rsi_prev:.1f}->{rsi:.1f}")
        if reclaimed:
            bits.append("reclaimed 20/50DMA")
        if bull_close and floor_ok is True:
            bits.append("upper-range close on higher-low floor")
        passed.append("★4 Stabilization (" + ", ".join(bits) + ")")
    else:
        failed.append(f"★4 No stabilization yet (RSI={rsi if rsi is not None else 'n/a'}, reclaimed={reclaimed})")

    stop_ref = round(s200 * 0.88, 2) if s200 is not None else factors.get("swing_stop_ref")
    if has_critical_forensics:
        state = "BLOCKED"
    elif stars >= 3 and business_score is not None and business_score >= 60.0:
        state = "READY"
    elif stars == 2 and business_score is not None and business_score >= 60.0:
        state = "FORMING"
    else:
        state = "INVALIDATED"

    return {
        "indicator": "quality_pullback",
        "stars": stars,
        "max_stars": 4,
        "state": state,
        "extended": False,
        "t_minus_1_coiling": False,
        "stop_ref": stop_ref,
        "reasons_pass": passed,
        "reasons_fail": failed,
        "data_gaps": gaps,
    }


def evaluate_setup_indicator(
    ticker: str,
    candles: list[dict[str, Any]] | None,
    *,
    nifty_candles: list[dict[str, Any]] | None = None,
    metrics: dict[str, Any] | None = None,
    snapshot: dict[str, Any] | None = None,
    forensics: dict[str, Any] | None = None,
    business_score: float | None = None,
    regime_stance: str = "NEUTRAL",
    sleeve: str = "long_term",
    sector_headwind: bool | None = None,
    earnings_accelerating: bool | None = None,
    has_catalyst: bool = False,
    surveillance: bool = False,
    binary_event_near: bool = False,
    pivot_window: int = DEFAULT_PIVOT_WINDOW,
    drop_partial_intraday: bool = True,
    now_ist: datetime | None = None,
) -> dict[str, Any]:
    """Run full 4-stage router and return one unified, read-only setup indicator contract."""
    tk = str(ticker or "").strip().upper()
    is_bfsi = is_bfsi_company(metrics, snapshot)
    is_cyclical = is_cyclical_company(metrics, snapshot)
    regime_u = str(regime_stance or "NEUTRAL").strip().upper()

    factors = compute_continuous_factors(
        candles,
        nifty_candles=nifty_candles,
        pivot_window=pivot_window,
        drop_partial_intraday=drop_partial_intraday,
        now_ist=now_ist,
    )
    elig = evaluate_stage0_eligibility(
        factors,
        sleeve=sleeve,
        forensics=forensics,
        is_bfsi=is_bfsi,
        surveillance=surveillance,
        binary_event_near=binary_event_near,
    )
    archetype = classify_stock_archetype(
        factors,
        is_bfsi=is_bfsi,
        is_cyclical=is_cyclical,
        business_score=business_score,
        has_catalyst=has_catalyst,
    )

    has_crit_forensic = any(
        v in _CRITICAL_FORENSIC_CODES for v in elig["vetoes"]
    )
    breakout = score_minervini_vcp_breakout(
        factors,
        regime_stance=regime_u,
        sector_headwind=sector_headwind,
        earnings_accelerating=earnings_accelerating,
    )
    pullback = score_quality_pullback(
        factors,
        business_score=business_score,
        has_critical_forensics=has_crit_forensic,
    )

    # Stage 2: Regime x Archetype selection
    if archetype in ("STAGE2_LEADER", "CYCLICAL_OR_TURNAROUND"):
        primary = breakout if regime_u != "RISK_OFF" else pullback
        route_note = (
            "RISK_ON/NEUTRAL leader -> Minervini VCP Breakout"
            if regime_u != "RISK_OFF"
            else "RISK_OFF blocks new breakouts; showing Pullback diagnostic only"
        )
    else:
        primary = breakout if (regime_u == "RISK_ON" and breakout["state"] in ("READY", "FORMING") and breakout["stars"] >= 4) else pullback
        route_note = f"{archetype} in {regime_u} -> {primary['indicator']}"

    final_state = primary["state"]
    if not elig["eligible"]:
        final_state = "BLOCKED"
    elif primary["indicator"] == "minervini_vcp_breakout" and regime_u == "NEUTRAL" and final_state == "READY":
        # Tighter chop protection: alert as FORMING/Watch rather than full RISK_ON breakout
        final_state = "FORMING"
        route_note += " (downgraded READY->FORMING in NEUTRAL chop)"

    return {
        "ticker": tk,
        "archetype": archetype,
        "regime_stance": regime_u,
        "sleeve": sleeve,
        "indicator": primary["indicator"],
        "stars": primary["stars"],
        "max_stars": primary["max_stars"],
        "state": final_state,
        "t_minus_1_coiling": primary["t_minus_1_coiling"],
        "extended": primary["extended"],
        "stop_ref": primary["stop_ref"],
        "route_note": route_note,
        "eligible": elig["eligible"],
        "vetoes": elig["vetoes"],
        "reasons_pass": primary["reasons_pass"],
        "reasons_fail": primary["reasons_fail"],
        "data_gaps": primary["data_gaps"],
        "continuous_factors": factors,
        "comparison": {
            "minervini_vcp_breakout": {
                "stars": breakout["stars"],
                "max_stars": breakout["max_stars"],
                "state": breakout["state"],
                "t_minus_1_coiling": breakout["t_minus_1_coiling"],
            },
            "quality_pullback": {
                "stars": pullback["stars"],
                "max_stars": pullback["max_stars"],
                "state": pullback["state"],
            },
        },
        "tradingview_url": build_tradingview_url(tk),
    }
