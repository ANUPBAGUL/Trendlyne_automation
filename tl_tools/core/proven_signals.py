"""Read-only, zero-token proven research signals from cached Upstox daily candles.

Surfaces three empirically tested signals (2018-2026 study) strictly as
informational research cues — NEVER as auto-buy gates or overrides of
forensics, surveillance, or human approval:
  1. Market Dip >= 10% / 15% from 52W High (NIFTY 50 & NIFTY 500):
     Zero-survivorship NIFTYBEES test (8/8 wins at 120d, 5/5 at 245d LTCG).
  2. PB_52WH_10_20 (stock 10-20% below 52W high while close > 200-DMA):
     Passed non-survivorship walkforward.py hard gates in both FULL and OOS.
  3. MOM+LowVol 12M (cross-sectional 50/50 z-score blend of 6M/12M risk-adjusted
     momentum and negative 12M realized volatility):
     Beat EW NIFTY 100 with ~10pp lower max drawdown under annual LTCG cadence.

All stock-level signals carry SURVIVORSHIP_UNVERIFIED disclosure and must be
paired with CFO/PAT, Sloan, Altman, Pledge, and ASM/GSM forensics.
"""

from __future__ import annotations

import json
import math
import sqlite3
import statistics
from pathlib import Path
from typing import Any

from tl_tools.approved.upstox_data import _period_return, _wilder_rsi
from tl_tools.core.setup_indicators import (
    NSE_1Y_BARS,
    _finite_float,
    _realized_annual_vol_pct,
    _sanitize_candles,
    _sma,
)

MARKET_DIP_EVIDENCE_NOTE = (
    "Informational only (not an auto-buy gate). Zero-survivorship NIFTYBEES "
    "2018-2026 test: Dip>=10% won 8/8 at 120d (+10.4% raw) & 5/5 at 245d LTCG (+14.3% raw); "
    "Dip>=15% won 3/3 at 245d (+28.3% raw, small n=3)."
)

STOCK_EVIDENCE_NOTE = (
    "SURVIVORSHIP_UNVERIFIED on fixed stock lists. Informational only — "
    "pair with CFO/PAT, Sloan, Altman, Pledge & ASM/GSM forensics."
)


def _zscores(values: dict[str, float]) -> dict[str, float]:
    if len(values) < 2:
        return {k: 0.0 for k in values}
    arr = list(values.values())
    mean = statistics.mean(arr)
    stdev = statistics.stdev(arr)
    if stdev <= 1e-12:
        return {k: 0.0 for k in values}
    return {k: (v - mean) / stdev for k, v in values.items()}


def load_latest_cached_candles(
    cache_db: Path,
    instrument_key: str,
    *,
    min_bars: int = 1,
) -> tuple[list[dict[str, Any]], str]:
    """Read the freshest cached Upstox daily candle list strictly read-only.

    Picks the entry with the latest last-bar date, breaking ties by longest
    history (so a 1460-day pull beats a 365-day pull of the same end date).
    """
    key_clean = str(instrument_key or "").strip()
    if not key_clean or not cache_db.is_file():
        return [], ""
    like_pattern = f"upstox:daily:{key_clean}:%"
    rows: list[tuple[str, str]] = []
    con: sqlite3.Connection | None = None
    try:
        uri = f"file:{cache_db.resolve().as_posix()}?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=3.0)
        rows = con.execute(
            "SELECT key, payload_json FROM cache_entries WHERE key LIKE ? ORDER BY key DESC LIMIT 12",
            (like_pattern,),
        ).fetchall()
    except sqlite3.Error:
        return [], ""
    finally:
        if con is not None:
            con.close()

    best_bars: list[dict[str, Any]] = []
    best_key = ""
    best_rank: tuple[str, int] = ("", 0)
    for cache_key, payload_json in rows:
        try:
            raw = json.loads(payload_json)
        except Exception:
            continue
        bars = raw.get("candles") if isinstance(raw, dict) else raw
        if not isinstance(bars, list) or len(bars) < min_bars:
            continue
        last_dt = ""
        last_item = bars[-1]
        if isinstance(last_item, dict):
            last_dt = str(last_item.get("date") or "")[:10]
        rank = (last_dt, len(bars))
        if rank > best_rank:
            best_rank = rank
            best_bars = bars
            best_key = str(cache_key)
    return best_bars, best_key


def compute_market_dip_signal(
    bars: list[dict[str, Any]] | None,
    *,
    label: str = "NIFTY 50",
) -> dict[str, Any]:
    """Compute 52W-high drawdown & 200-DMA dip-zone signal for an index/ETF."""
    clean = _sanitize_candles(bars, drop_partial_intraday=False)
    if len(clean) < 120:
        return {
            "label": label,
            "status": "insufficient_history",
            "bars": len(clean),
            "as_of": str(clean[-1].get("date") or "")[:10] if clean else "",
            "close": None,
            "high_52w": None,
            "drawdown_52w_pct": None,
            "sma_200": None,
            "vs_sma200_pct": None,
            "signal_tier": "INSUFFICIENT_HISTORY",
            "dip_active": False,
            "evidence_note": MARKET_DIP_EVIDENCE_NOTE,
        }

    closes = [float(b["close"]) for b in clean]
    highs = [float(b["high"]) for b in clean]
    last_close = closes[-1]
    as_of = str(clean[-1].get("date") or "")[:10]
    win = min(NSE_1Y_BARS, len(highs))
    high_52w = max(highs[-win:]) if win > 0 else 0.0
    drawdown_pct = ((last_close / high_52w) - 1.0) * 100.0 if high_52w > 0 else None
    sma_200 = _sma(closes, 200)
    vs_sma200_pct = ((last_close / sma_200) - 1.0) * 100.0 if (sma_200 and sma_200 > 0) else None

    if drawdown_pct is None:
        tier = "INSUFFICIENT_HISTORY"
    elif drawdown_pct <= -15.0:
        tier = "STRONG_DIP"
    elif drawdown_pct <= -10.0:
        tier = "DIP_ZONE"
    elif drawdown_pct <= -5.0:
        tier = "NORMAL_PULLBACK"
    else:
        tier = "NEAR_HIGH"

    return {
        "label": label,
        "status": "ok",
        "bars": len(clean),
        "history_full_1y": len(clean) >= NSE_1Y_BARS,
        "as_of": as_of,
        "close": round(last_close, 2),
        "high_52w": round(high_52w, 2) if high_52w > 0 else None,
        "drawdown_52w_pct": round(drawdown_pct, 2) if drawdown_pct is not None else None,
        "sma_200": round(sma_200, 2) if sma_200 is not None else None,
        "vs_sma200_pct": round(vs_sma200_pct, 2) if vs_sma200_pct is not None else None,
        "signal_tier": tier,
        "dip_active": tier in ("DIP_ZONE", "STRONG_DIP"),
        "evidence_note": MARKET_DIP_EVIDENCE_NOTE,
    }


def compute_stock_proven_signals(bars: list[dict[str, Any]] | None) -> dict[str, Any]:
    """Compute per-stock PB_52WH_10_20 and raw inputs for MOM+LowVol 12M."""
    clean = _sanitize_candles(bars, drop_partial_intraday=False)
    n = len(clean)
    if n < 200:
        return {
            "status": "insufficient_history",
            "bars": n,
            "as_of": str(clean[-1].get("date") or "")[:10] if clean else "",
            "close": round(float(clean[-1]["close"]), 2) if clean else None,
            "high_52w": None,
            "drawdown_52w_pct": None,
            "sma_200": None,
            "above_sma200": None,
            "rsi_14": None,
            "pb_52wh_10_20": False,
            "pb_rsi_oversold": False,
            "dip_10_pct": False,
            "ram_6m": None,
            "ram_12m": None,
            "ram_avg": None,
            "ram_high": False,
            "ann_vol_12m_pct": None,
            "mom_lv_score": None,
            "mom_lv_rank": None,
            "in_mom_lv_top15": False,
            "tags": [],
        }

    closes = [float(b["close"]) for b in clean]
    highs = [float(b["high"]) for b in clean]
    last_close = closes[-1]
    as_of = str(clean[-1].get("date") or "")[:10]
    win = min(NSE_1Y_BARS, n)
    high_52w = max(highs[-win:])
    drawdown_pct = ((last_close / high_52w) - 1.0) * 100.0 if high_52w > 0 else None
    sma_200 = _sma(closes, 200)
    above_sma200 = bool(sma_200 is not None and last_close > sma_200)
    rsi_14 = _finite_float(_wilder_rsi(closes, 14))

    pb_52wh_10_20 = bool(
        above_sma200 and drawdown_pct is not None and -20.0 <= drawdown_pct <= -10.0
    )
    pb_rsi_oversold = bool(pb_52wh_10_20 and rsi_14 is not None and rsi_14 < 42.0)
    dip_10_pct = bool(drawdown_pct is not None and drawdown_pct <= -10.0)

    ret_6m = _finite_float(_period_return(closes, 126))
    ret_12m = _finite_float(_period_return(closes, NSE_1Y_BARS))
    vol_6m = _finite_float(_realized_annual_vol_pct(closes, 126))
    vol_12m = _finite_float(_realized_annual_vol_pct(closes, NSE_1Y_BARS))

    ram_6m = (ret_6m / vol_6m) if (ret_6m is not None and vol_6m is not None and vol_6m > 1.0) else None
    ram_12m = (ret_12m / vol_12m) if (ret_12m is not None and vol_12m is not None and vol_12m > 1.0) else None
    if ram_6m is not None and ram_12m is not None:
        ram_avg: float | None = 0.5 * (ram_6m + ram_12m)
    else:
        ram_avg = ram_6m if ram_6m is not None else ram_12m
    ram_high = bool(ram_avg is not None and ram_avg >= 0.8)

    tags: list[str] = []
    if pb_52wh_10_20:
        tags.append("PB_52WH_10_20")
    if ram_high:
        tags.append("RAM_HIGH")
    if dip_10_pct and not pb_52wh_10_20:
        tags.append("DIP_10+")

    return {
        "status": "ok",
        "bars": n,
        "as_of": as_of,
        "close": round(last_close, 2),
        "high_52w": round(high_52w, 2) if high_52w > 0 else None,
        "drawdown_52w_pct": round(drawdown_pct, 2) if drawdown_pct is not None else None,
        "sma_200": round(sma_200, 2) if sma_200 is not None else None,
        "above_sma200": above_sma200,
        "rsi_14": round(rsi_14, 1) if rsi_14 is not None else None,
        "pb_52wh_10_20": pb_52wh_10_20,
        "pb_rsi_oversold": pb_rsi_oversold,
        "dip_10_pct": dip_10_pct,
        "ram_6m": round(ram_6m, 3) if ram_6m is not None and math.isfinite(ram_6m) else None,
        "ram_12m": round(ram_12m, 3) if ram_12m is not None and math.isfinite(ram_12m) else None,
        "ram_avg": round(ram_avg, 3) if ram_avg is not None and math.isfinite(ram_avg) else None,
        "ram_high": ram_high,
        "ann_vol_12m_pct": round(vol_12m, 1) if vol_12m is not None else None,
        "mom_lv_score": None,
        "mom_lv_rank": None,
        "in_mom_lv_top15": False,
        "tags": tags,
    }


def compute_bench_proven_signals(
    bars_by_ticker: dict[str, list[dict[str, Any]]],
    *,
    top_k: int = 15,
) -> dict[str, Any]:
    """Compute per-ticker proven signals + cross-sectional MOM+LowVol 12M rank across a stock list."""
    by_ticker: dict[str, dict[str, Any]] = {}
    ram_vals: dict[str, float] = {}
    lv_vals: dict[str, float] = {}

    for raw_tk, bars in (bars_by_ticker or {}).items():
        tk = str(raw_tk or "").strip().upper()
        if not tk:
            continue
        sig = compute_stock_proven_signals(bars)
        by_ticker[tk] = sig
        if sig.get("ram_avg") is not None and sig.get("ann_vol_12m_pct") is not None:
            ram_vals[tk] = float(sig["ram_avg"])
            lv_vals[tk] = -float(sig["ann_vol_12m_pct"])

    z_ram = _zscores(ram_vals)
    z_lv = _zscores(lv_vals)
    blended = {tk: 0.5 * (z_ram[tk] + z_lv[tk]) for tk in z_ram if tk in z_lv}
    ranked_tks = sorted(blended.keys(), key=lambda t: (-blended[t], t))

    ranked_summary: list[dict[str, Any]] = []
    for idx, tk in enumerate(ranked_tks, start=1):
        score = round(blended[tk], 3)
        in_top = idx <= max(1, int(top_k))
        sig = by_ticker[tk]
        sig["mom_lv_score"] = score
        sig["mom_lv_rank"] = idx
        sig["in_mom_lv_top15"] = in_top
        if in_top and "MOM_LV_TOP15" not in sig["tags"]:
            sig["tags"].append("MOM_LV_TOP15")
        ranked_summary.append({
            "ticker": tk,
            "rank": idx,
            "mom_lv_score": score,
            "ram_avg": sig.get("ram_avg"),
            "ann_vol_12m_pct": sig.get("ann_vol_12m_pct"),
            "drawdown_52w_pct": sig.get("drawdown_52w_pct"),
            "pb_52wh_10_20": bool(sig.get("pb_52wh_10_20")),
        })

    counts = {
        "pb_52wh_10_20": sum(1 for v in by_ticker.values() if v.get("pb_52wh_10_20")),
        "pb_rsi_oversold": sum(1 for v in by_ticker.values() if v.get("pb_rsi_oversold")),
        "mom_lv_top15": sum(1 for v in by_ticker.values() if v.get("in_mom_lv_top15")),
        "ram_high": sum(1 for v in by_ticker.values() if v.get("ram_high")),
        "dip_10_pct": sum(1 for v in by_ticker.values() if v.get("dip_10_pct")),
    }
    covered = sum(1 for v in by_ticker.values() if v.get("status") == "ok")
    return {
        "by_ticker": by_ticker,
        "ranked_mom_lv": ranked_summary,
        "counts": counts,
        "covered": covered,
        "ranked_count": len(ranked_tks),
        "total": len(by_ticker),
        "top_k": max(1, int(top_k)),
        "evidence_note": STOCK_EVIDENCE_NOTE,
    }
