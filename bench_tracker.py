"""Persistent Stock Lifecycle Tracker (`Tracking Bench`).

Decouples business selection (LLM + Trendlyne scans) from entry/exit timing
(daily, 0-LLM-token, 0-Trendlyne-page Upstox V3 EOD state machine).

Covers all 10 NSE/BSE edge cases:
  1. Single-day >±22% jump -> CHECK_CORP_ACTION (blocks false EXIT_REVIEW)
  2. Incomplete intraday bar dropped via upstox_data._is_partial_intraday_bar
  3. BSE-only numeric tickers -> UNSUPPORTED_BSE_ONLY; auth_expired halts batch
  4. ±1.5% hysteresis + 2 consecutive EOD closes + 5-trading-day alert cooldown
  5. peak_since_entry strictly computed for candles date >= user_entry_date
  6. Regime + MMI RISK_OFF_CONTEXT flag during broad selloffs
  7. REVERIFY_FUNDAMENTALS_REQUIRED when last_fundamental_audit_date exceeds limit
  8. Unique ticker PK; auto-sync NEVER overwrites HOLDING or ARCHIVED rows
  9. first_called_price kept immutable separately from user_entry_price/date
 10. Active bench cap (40) + horizon stale_days + < Rs 2 Cr/day liquidity flag

Usage:
    python bench_tracker.py --sync
    python bench_tracker.py --check
    python bench_tracker.py --check --telegram
    python bench_tracker.py --list
    python bench_tracker.py --buy HINDZINC --price 532.95
    python bench_tracker.py --sell HINDZINC --price 610
    python bench_tracker.py --archive HINDZINC
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import re
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import config
import tools
from tl_tools.approved import external_sentiment, upstox_data
from tl_tools.core.cache import TTLCache
from tl_tools.core.db import open_db
from tl_tools.core.journal import DEFAULT_JOURNAL_DB
from tl_tools.core.rules import is_cyclical_company

DEFAULT_BENCH_CAP = 40
_COOLDOWN_CALENDAR_DAYS = 7  # ~5 trading days
_CORP_ACTION_JUMP_PCT = 22.0
_HYSTERESIS_PCT = 1.5
_MIN_LIQUIDITY_CR = 2.0  # 20d avg traded value >= Rs 2 Cr/day

_ENROLL_ACTIONS = {"PRIORITY_WATCHLIST", "ADD_TO_WATCHLIST", "TRACK_WAIT_FOR_ENTRY", "ALERT_ONLY"}
_ACTIVE_STATES = {"WAIT_FOR_ENTRY", "PULLBACK_ZONE", "ENTRY_READY", "HOLDING", "EXIT_REVIEW", "PROFIT_REVIEW", "STALE_REVIEW"}
_BENCH_STATES = _ACTIVE_STATES | {"ARCHIVED"}

HORIZON_RULES: dict[str, dict[str, Any]] = {
    "swing_1w": {
        "stop_pct": 7.0,
        "trail_dd_pct": 8.0,
        "trend_dma": 20,
        "trend_break_pct": 1.5,
        "profit_rsi": 76.0,
        "profit_ext_pct": 18.0,
        "profit_dma": 20,
        "stale_wait_days": 30,
        "hold_time_stop_days": 10,  # ~7 trading days
        "fundamental_stale_days": 45,
    },
    "positional_1m": {
        "stop_pct": 11.0,
        "trail_dd_pct": 12.0,
        "trend_dma": 50,
        "trend_break_pct": 1.5,
        "profit_rsi": 78.0,
        "profit_ext_pct": 25.0,
        "profit_dma": 50,
        "stale_wait_days": 60,
        "hold_time_stop_days": 0,
        "fundamental_stale_days": 35,
    },
    "long_term": {
        "stop_pct": 18.0,
        "trail_dd_pct": 20.0,
        "trend_dma": 200,
        "trend_break_pct": 3.0,
        "profit_rsi": 80.0,
        "profit_ext_pct": 35.0,
        "profit_dma": 50,
        "stale_wait_days": 90,
        "hold_time_stop_days": 0,
        "fundamental_stale_days": 35,
    },
}


def _rules_for(horizon: str, is_cyclical: bool) -> dict[str, Any]:
    hz = horizon if horizon in HORIZON_RULES else "long_term"
    r = dict(HORIZON_RULES[hz])
    if is_cyclical:
        r["stop_pct"] = max(5.0, r["stop_pct"] - 3.0)
        r["trail_dd_pct"] = min(r["trail_dd_pct"], 15.0)
        r["profit_rsi"] = min(r["profit_rsi"], 75.0)
        r["fundamental_stale_days"] = min(r["fundamental_stale_days"], 30)
    return r


def _parse_date(val: str | None) -> date | None:
    if not val:
        return None
    try:
        return date.fromisoformat(str(val)[:10])
    except ValueError:
        return None


def _safe_float(val: Any) -> float | None:
    """Coerce numeric rule/tech values safely; reject bool, blank strings and non-finite values."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, str) and not val.strip():
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _load_bse_isin_map(exports_dir: Path | None = None, max_files: int = 40) -> dict[str, str]:
    """Scan recent exported screener CSVs to map numeric BSE codes -> ISIN (0 network calls)."""
    _nse, bse = _load_csv_isin_maps(exports_dir=exports_dir, max_files=max_files)
    return bse


def _load_csv_isin_maps(
    exports_dir: Path | None = None,
    max_files: int = 40,
) -> tuple[dict[str, str], dict[str, str]]:
    """Scan recent exported screener CSVs to build (nse_code->ISIN, bse_code->ISIN) maps."""
    root = Path(exports_dir) if exports_dir is not None else config.EXPORTS_DIR
    if not root.exists():
        return {}, {}
    import csv as _csv

    nse_map: dict[str, str] = {}
    bse_map: dict[str, str] = {}
    files = sorted(root.glob("*.csv"), key=lambda p: p.stat().st_mtime, reverse=True)[:max_files]
    for fp in files:
        if fp.name.startswith("backtest_"):
            continue
        try:
            with fp.open("r", encoding="utf-8-sig", errors="ignore", newline="") as fh:
                reader = _csv.DictReader(fh)
                if not reader.fieldnames:
                    continue
                cols = {c.strip(): c for c in reader.fieldnames if c}
                n_col = cols.get("NSE Code")
                b_col = cols.get("BSE Code")
                i_col = cols.get("ISIN")
                if not i_col or (not n_col and not b_col):
                    continue
                for row in reader:
                    isin = str(row.get(i_col) or "").strip().upper()
                    if not (isin.startswith("IN") and len(isin) == 12):
                        continue
                    if n_col:
                        nc = str(row.get(n_col) or "").strip().upper()
                        if nc and nc not in nse_map:
                            nse_map[nc] = isin
                    if b_col:
                        bc = str(row.get(b_col) or "").split(".")[0].strip()
                        if bc.isdigit() and bc not in bse_map:
                            bse_map[bc] = isin
        except Exception:
            continue
    return nse_map, bse_map


def _is_bse_numeric(ticker: str) -> bool:
    return bool(ticker) and ticker.isdigit()


def _drop_partial_intraday(candles: list[dict[str, Any]], now_ist: datetime | None = None) -> tuple[list[dict[str, Any]], bool]:
    if not candles:
        return [], False
    if upstox_data._is_partial_intraday_bar(candles[-1]["date"], now_ist=now_ist):
        return candles[:-1], True
    return candles, False


def infer_trigger_rule_from_text(text: str) -> dict[str, Any] | None:
    """Best-effort deterministic parser for legacy free-text revisit_trigger strings.

    Normalizes Unicode hyphens (e.g. '50‑DMA'). Returns None only when blank;
    maps non-price fundamental triggers honestly to kind='manual_fundamental'.
    """
    raw = str(text or "").strip()
    if not raw:
        return None
    low = re.sub(r"[\u2010-\u2015]", "-", raw.lower())
    # Fundamental / qualitative conditions -> honestly mark manual_fundamental
    if any(k in low for k in ("earnings", "guidance", "valuation", "pe ", "pe<", "pe>", "fii", "promoter", "margin", "result")) and not re.search(r"(?:rsi|macd|dma|ma\b)", low):
        return {"kind": "manual_fundamental", "note": raw[:120]}
    # MACD crossover / turns positive
    if "macd" in low:
        return {"kind": "macd_positive"}
    # Explicit DMA reclaim (20/50/200)
    m_dma = re.search(r"(?:20|50|200)\s*(?:-?\s*day\s*ma|-?\s*dma)", low)
    if m_dma:
        num = int(re.search(r"(200|50|20)", m_dma.group(0)).group(1))
        rule: dict[str, Any] = {"kind": "dma_reclaim", "dma": num}
        if "volume" in low or "vol " in low:
            rule["min_vol_ratio"] = 1.0
        return rule
    # RSI threshold (supports 'RSI falls below 70', 'RSI drops below 70', 'RSI rises above 35', 'RSI > 80')
    m_rsi_below = re.search(r"rsi\s*(?:(?:falls?|drops?)\s+)?(?:below|under|<|<=)\s*(\d{1,2}(?:\.\d+)?)", low)
    if m_rsi_below:
        return {"kind": "rsi_below", "value": float(m_rsi_below.group(1))}
    m_rsi_above = re.search(r"rsi\s*(?:(?:rises?|crosses?)\s+)?(?:above|over|>|>=)\s*(\d{1,2}(?:\.\d+)?)", low)
    if m_rsi_above:
        return {"kind": "rsi_above", "value": float(m_rsi_above.group(1))}
    # Volume ratio multiple
    m_vol = re.search(r"vol(?:ume)?[^\d]{0,20}(\d+(?:\.\d+)?)\s*x", low)
    if m_vol:
        return {"kind": "vol_ratio_above", "value": float(m_vol.group(1))}
    # Explicit price breakout above level (avoid '52-week high' / '52W high' / '1x')
    if "52-week" not in low and "52w" not in low:
        m_px_above = re.search(r"(?:above|break(?:out)?\s+above|sustain\s+above|>|>=)\s*₹?\s*(\d[\d,]*(?:\.\d+)?)\b(?!\s*(?:x|%))", low)
        if m_px_above:
            return {"kind": "price_above", "value": float(m_px_above.group(1).replace(",", ""))}
    return {"kind": "manual_fundamental", "note": raw[:120]}


def _detect_corp_action_jump(candles: list[dict[str, Any]], lookback: int = 5) -> float | None:
    if len(candles) < 2:
        return None
    tail = candles[-min(len(candles), lookback + 1):]
    for i in range(1, len(tail)):
        prev_c = float(tail[i - 1]["close"])
        cur_c = float(tail[i]["close"])
        if prev_c > 0:
            pct = ((cur_c - prev_c) / prev_c) * 100.0
            if abs(pct) >= _CORP_ACTION_JUMP_PCT:
                return round(pct, 2)
    return None


def _avg_traded_value_cr(candles: list[dict[str, Any]], window: int = 20) -> float | None:
    sub = candles[-window:] if len(candles) >= min(5, window) else candles
    vals = [float(c["close"]) * float(c["volume"]) for c in sub if c.get("close") and c.get("volume") is not None]
    if not vals:
        return None
    return round((sum(vals) / len(vals)) / 1e7, 2)


def evaluate_trigger_rule(
    rule: dict[str, Any] | None,
    tech: dict[str, Any] | None,
) -> dict[str, Any]:
    """Evaluate a structured agent trigger_rule deterministically against Upstox V3 technicals.

    Supported kinds (0 LLM tokens, 0 extra API calls):
      - price_above: {kind, value, min_vol_ratio?}
      - price_below: {kind, value}
      - dma_reclaim: {kind, dma: 20|50|200, min_vol_ratio?}
      - rsi_above / rsi_below: {kind, value}
      - macd_positive: {kind} (macd > 0 or macd > macd_signal)
      - vol_ratio_above: {kind, value}
      - rs_1m_positive: {kind}
      - manual_fundamental: {kind, note?} -> never fakes auto-check
    """
    if not rule or not isinstance(rule, dict):
        return {"status": "none", "fired": False, "detail": ""}
    kind = str(rule.get("kind") or "").strip().lower()
    if not kind:
        return {"status": "none", "fired": False, "detail": ""}
    if kind == "manual_fundamental":
        return {"status": "manual", "fired": False, "detail": f"Manual/audit check: {rule.get('note') or 'fundamental condition'}"}
    if not tech:
        return {"status": "no_data", "fired": False, "detail": ""}

    ltp = _safe_float(tech.get("ltp"))
    vol_r = _safe_float(tech.get("vol_ratio_20d"))
    raw_min = rule.get("min_vol_ratio")
    min_vr = _safe_float(raw_min)
    if raw_min not in (None, "") and min_vr is None:
        return {"status": "invalid_rule", "fired": False, "detail": "Malformed min_vol_ratio"}
    vol_active = min_vr is not None and min_vr > 0.0
    vol_ok = True if not vol_active else (vol_r is not None and vol_r >= min_vr)
    vol_note = (
        f" (volume >= {min_vr}x required, got {vol_r:.2f}x)"
        if vol_active and vol_r is not None and not vol_ok
        else (f" (volume >= {min_vr}x required, but volume unavailable)" if vol_active and not vol_ok else "")
    )
    suffix_vol = f" (vol {vol_r:.2f}x)" if vol_active and vol_r is not None else ""

    if kind == "price_above":
        val = _safe_float(rule.get("value"))
        if val is not None and ltp is not None and ltp >= val and vol_ok:
            return {"status": "fired", "fired": True, "detail": f"LTP ₹{ltp:.2f} >= ₹{val:.2f}{suffix_vol}"}
        return {"status": "pending", "fired": False, "detail": f"Waiting LTP >= ₹{val if val is not None else rule.get('value')}{vol_note}"}
    if kind == "price_below":
        val = _safe_float(rule.get("value"))
        if val is not None and ltp is not None and ltp <= val and vol_ok:
            return {"status": "fired", "fired": True, "detail": f"Pullback hit: LTP ₹{ltp:.2f} <= ₹{val:.2f}"}
        return {"status": "pending", "fired": False, "detail": f"Waiting LTP <= ₹{val if val is not None else rule.get('value')}{vol_note}"}
    if kind == "dma_reclaim":
        try:
            dma_n = int(rule.get("dma") or 50)
        except (TypeError, ValueError):
            dma_n = 50
        if dma_n not in (20, 50, 200):
            dma_n = 50
        dma_val = _safe_float(tech.get("dma_20" if dma_n == 20 else ("dma_200" if dma_n == 200 else "dma_50")))
        if dma_val is not None and ltp is not None and ltp > dma_val and vol_ok:
            return {"status": "fired", "fired": True, "detail": f"Reclaimed {dma_n}DMA (₹{ltp:.2f} > ₹{dma_val:.2f}){suffix_vol}"}
        return {"status": "pending", "fired": False, "detail": f"Waiting reclaim of {dma_n}DMA{vol_note}"}
    if kind == "rsi_above":
        val = _safe_float(rule.get("value"))
        rsi = _safe_float(tech.get("rsi_14"))
        if val is not None and rsi is not None and rsi >= val and vol_ok:
            return {"status": "fired", "fired": True, "detail": f"RSI {rsi:.1f} >= {val:.1f}{suffix_vol}"}
        return {"status": "pending", "fired": False, "detail": f"Waiting RSI >= {val if val is not None else rule.get('value')}{vol_note}"}
    if kind == "rsi_below":
        val = _safe_float(rule.get("value"))
        rsi = _safe_float(tech.get("rsi_14"))
        if val is not None and rsi is not None and rsi <= val and vol_ok:
            return {"status": "fired", "fired": True, "detail": f"RSI {rsi:.1f} <= {val:.1f}{suffix_vol}"}
        return {"status": "pending", "fired": False, "detail": f"Waiting RSI <= {val if val is not None else rule.get('value')}{vol_note}"}
    if kind == "macd_positive":
        macd = _safe_float(tech.get("macd"))
        sig = _safe_float(tech.get("macd_signal"))
        if macd is not None and (macd > 0.0 or (sig is not None and macd > sig)) and vol_ok:
            return {"status": "fired", "fired": True, "detail": f"MACD turned positive ({macd:.2f}){suffix_vol}"}
        return {"status": "pending", "fired": False, "detail": "Waiting MACD > 0 or above signal" + (f" with vol >= {min_vr}x" if vol_active else "") + vol_note}
    if kind == "vol_ratio_above":
        val = _safe_float(rule.get("value"))
        if val is not None and vol_r is not None and vol_r >= val and vol_ok:
            return {"status": "fired", "fired": True, "detail": f"Volume {vol_r:.2f}x >= {val:.2f}x"}
        return {"status": "pending", "fired": False, "detail": f"Waiting vol >= {val if val is not None else rule.get('value')}x{vol_note}"}
    if kind == "rs_1m_positive":
        rs1 = _safe_float(tech.get("rs_vs_nifty_1m"))
        if rs1 is not None and rs1 >= 0.0 and vol_ok:
            return {"status": "fired", "fired": True, "detail": f"RS1M vs NIFTY turned positive ({rs1:+.1f}%)"}
        return {"status": "pending", "fired": False, "detail": f"Waiting RS1M >= 0%{vol_note}"}
    return {"status": "unsupported", "fired": False, "detail": f"Unsupported trigger kind: {kind}"}


def _peak_since(candles: list[dict[str, Any]], entry_date: str | None) -> float | None:
    if not candles or not entry_date or not str(entry_date).strip():
        return None
    entry_day = str(entry_date).strip()[:10]
    post = [
        float(c["close"])
        for c in candles
        if str(c.get("date") or "").strip()[:10] >= entry_day
    ]
    return round(max(post), 2) if post else None


def evaluate_position_state(
    position: dict[str, Any],
    candles: list[dict[str, Any]],
    *,
    nifty_candles: list[dict[str, Any]] | None = None,
    regime_stance: str = "NEUTRAL",
    now_ist: datetime | None = None,
    as_of: date | None = None,
) -> dict[str, Any]:
    """Pure, deterministic state-transition evaluator (zero network, 100% unit-testable)."""
    today = as_of or date.today()
    cur_state = str(position.get("bench_state") or "WAIT_FOR_ENTRY")
    horizon = str(position.get("horizon") or "long_term")
    is_cyc = bool(position.get("is_cyclical"))
    rules = _rules_for(horizon, is_cyc)
    flags: list[str] = []

    if cur_state == "ARCHIVED":
        return {"bench_state": "ARCHIVED", "transitioned": False, "data_status": position.get("data_status", "OK"), "flags": []}

    eod_candles, dropped_partial = _drop_partial_intraday(candles, now_ist=now_ist)
    if not eod_candles:
        return {
            "bench_state": cur_state,
            "transitioned": False,
            "data_status": "PARTIAL_INTRADAY" if dropped_partial else "NO_DATA",
            "flags": flags,
        }

    # Edge case #1: split/bonus/giant unadjusted gap guard
    jump_pct = _detect_corp_action_jump(eod_candles, lookback=5)
    tech = upstox_data.compute_technicals_from_candles(eod_candles, nifty_candles, now_ist=now_ist)
    ltp = float(tech.get("ltp") or eod_candles[-1]["close"])
    dma20 = tech.get("dma_20")
    dma50 = tech.get("dma_50")
    dma200 = tech.get("dma_200")
    rsi = tech.get("rsi_14")
    vol_ratio = tech.get("vol_ratio_20d")
    rs_1m = tech.get("rs_vs_nifty_1m")
    last_eod_date = eod_candles[-1]["date"]

    avg_tv_cr = _avg_traded_value_cr(eod_candles, 20)
    if avg_tv_cr is not None and avg_tv_cr < _MIN_LIQUIDITY_CR:
        flags.append("LOW_LIQUIDITY_EXIT_RISK")
    if is_cyc:
        flags.append("CYCLICAL_CAUTION")
    if str(regime_stance).upper() == "RISK_OFF":
        flags.append("RISK_OFF_CONTEXT")

    audit_dt = _parse_date(position.get("last_fundamental_audit_date") or position.get("first_called_date"))
    if audit_dt is not None and (today - audit_dt).days > int(rules["fundamental_stale_days"]):
        flags.append("REVERIFY_FUNDAMENTALS_REQUIRED")

    # Evaluate agent's exact structured trigger_rule (if present) using the same Upstox EOD tech
    trigger_rule_raw = position.get("trigger_rule_json")
    trigger_rule: dict[str, Any] | None = None
    if isinstance(position.get("trigger_rule"), dict):
        trigger_rule = position["trigger_rule"]
    elif isinstance(trigger_rule_raw, str) and trigger_rule_raw.strip():
        try:
            parsed = json.loads(trigger_rule_raw)
            if isinstance(parsed, dict):
                trigger_rule = parsed
        except Exception:
            trigger_rule = None
    trigger_eval = evaluate_trigger_rule(trigger_rule, tech)
    if trigger_eval["status"] == "fired":
        flags.append("CUSTOM_TRIGGER_FIRED")
    elif trigger_eval["status"] == "manual":
        flags.append("MANUAL_TRIGGER_NEEDS_AUDIT")

    if jump_pct is not None:
        flags.append(f"JUMP_{jump_pct:+.1f}%_CHECK_CORP_ACTION")
        return {
            "bench_state": cur_state,
            "pending_state": "",
            "pending_streak": 0,
            "transitioned": False,
            "alert_eligible": False,
            "data_status": "CHECK_CORP_ACTION",
            "last_eod_date": last_eod_date,
            "last_ltp": ltp,
            "dma_50": dma50,
            "dma_200": dma200,
            "rsi_14": rsi,
            "vol_ratio_20d": vol_ratio,
            "rs_1m_pct": rs_1m,
            "avg_tv_cr": avg_tv_cr,
            "peak_since_entry": position.get("peak_since_entry"),
            "flags": flags,
            "detail": f"Single-day jump {jump_pct:+.1f}% exceeds ±{_CORP_ACTION_JUMP_PCT:.0f}%; check split/bonus before acting.",
        }

    # Determine candidate state from completed EOD indicators
    candidate = cur_state
    detail = ""
    immediate_risk = False
    peak_since_entry = position.get("peak_since_entry")

    if cur_state in ("HOLDING", "EXIT_REVIEW", "PROFIT_REVIEW"):
        entry_px = position.get("user_entry_price")
        entry_dt_str = position.get("user_entry_date")
        peak_since_entry = _peak_since(eod_candles, entry_dt_str)
        ref_dma = dma20 if rules["trend_dma"] == 20 else (dma50 if rules["trend_dma"] == 50 else dma200)
        profit_dma = dma20 if rules["profit_dma"] == 20 else dma50

        reasons_exit: list[str] = []
        if entry_px and float(entry_px) > 0:
            drawdown_from_entry = ((ltp - float(entry_px)) / float(entry_px)) * 100.0
            if drawdown_from_entry <= -float(rules["stop_pct"]):
                reasons_exit.append(f"{drawdown_from_entry:+.1f}% vs entry (<= -{rules['stop_pct']:.0f}%)")
                immediate_risk = True
        if peak_since_entry and float(peak_since_entry) > 0:
            dd_peak = ((ltp - float(peak_since_entry)) / float(peak_since_entry)) * 100.0
            if dd_peak <= -float(rules["trail_dd_pct"]):
                reasons_exit.append(f"{dd_peak:+.1f}% from post-entry high ₹{peak_since_entry:.1f}")
        if ref_dma and ltp < float(ref_dma) * (1.0 - float(rules["trend_break_pct"]) / 100.0):
            reasons_exit.append(f"below {rules['trend_dma']}DMA (₹{ref_dma:.1f})")
        hold_stop_days = int(rules.get("hold_time_stop_days") or 0)
        entry_dt = _parse_date(entry_dt_str)
        if hold_stop_days > 0 and entry_dt is not None and (today - entry_dt).days >= hold_stop_days:
            reasons_exit.append(f"time stop reached ({(today - entry_dt).days}d >= {hold_stop_days}d)")

        reasons_profit: list[str] = []
        if rsi is not None and float(rsi) >= float(rules["profit_rsi"]):
            reasons_profit.append(f"RSI {rsi:.1f} >= {rules['profit_rsi']:.0f}")
        if profit_dma and float(profit_dma) > 0:
            ext = ((ltp - float(profit_dma)) / float(profit_dma)) * 100.0
            if ext >= float(rules["profit_ext_pct"]):
                reasons_profit.append(f"+{ext:.1f}% above {rules['profit_dma']}DMA")

        if reasons_exit:
            candidate = "EXIT_REVIEW"
            detail = "Exit review: " + "; ".join(reasons_exit)
        elif reasons_profit:
            candidate = "PROFIT_REVIEW"
            detail = "Profit/extension review: " + "; ".join(reasons_profit)
        else:
            candidate = "HOLDING"
            detail = "Holding within normal risk bands"
    else:
        # Waiting / Entry states
        above_200 = dma200 is None or ltp > float(dma200) * (1.0 + _HYSTERESIS_PCT / 100.0)
        above_50 = dma50 is not None and ltp > float(dma50) * (1.0 + _HYSTERESIS_PCT / 100.0)
        below_50_hyst = dma50 is not None and ltp < float(dma50) * (1.0 - _HYSTERESIS_PCT / 100.0)
        near_50 = dma50 is not None and -3.0 <= ((ltp - float(dma50)) / float(dma50)) * 100.0 <= 4.0
        vol_ok = vol_ratio is None or float(vol_ratio) >= 1.0
        rs_ok = rs_1m is None or float(rs_1m) >= 0.0

        first_dt = _parse_date(position.get("first_called_date"))
        is_stale = first_dt is not None and (today - first_dt).days > int(rules["stale_wait_days"])

        if above_200 and above_50 and rsi is not None and 45.0 <= float(rsi) <= 68.0 and vol_ok and rs_ok:
            candidate = "ENTRY_READY"
            detail = f"Above 50/200DMA, RSI {rsi:.1f}, Vol {vol_ratio or 0:.2f}x, RS1M {rs_1m or 0:+.1f}%"
        elif above_200 and near_50 and rsi is not None and 38.0 <= float(rsi) <= 55.0:
            candidate = "PULLBACK_ZONE"
            detail = f"Uptrend pullback near 50DMA (₹{dma50:.1f}), RSI {rsi:.1f}"
        elif cur_state in ("ENTRY_READY", "PULLBACK_ZONE") and (below_50_hyst or (rsi is not None and float(rsi) > 78.0)):
            candidate = "WAIT_FOR_ENTRY"
            detail = f"Lost trigger zone (RSI {rsi if rsi is not None else 'n/a'})"
        elif cur_state == "WAIT_FOR_ENTRY" and is_stale:
            candidate = "STALE_REVIEW"
            detail = f"Waiting {(today - first_dt).days}d (> {rules['stale_wait_days']}d limit)"
        elif cur_state in ("ENTRY_READY", "PULLBACK_ZONE"):
            # Hold inside hysteresis band without flapping
            candidate = cur_state
            detail = "Within hysteresis band"
        else:
            candidate = cur_state
            detail = "Waiting for clean setup"

    # Edge case #4: 2-close confirmation + cooldown (immediate for severe hard-stop risk)
    prev_pending = str(position.get("pending_state") or "")
    prev_streak = int(position.get("pending_streak") or 0)
    cooldown_dt = _parse_date(position.get("cooldown_until"))
    in_cooldown = cooldown_dt is not None and today < cooldown_dt

    new_state = cur_state
    new_pending = ""
    new_streak = 0
    transitioned = False
    alert_eligible = False

    if candidate != cur_state:
        prev_eod_day = str(position.get("last_eod_date") or "").strip()[:10]
        same_bar = bool(prev_eod_day) and prev_eod_day == str(last_eod_date or "").strip()[:10]
        required_streak = 1 if (immediate_risk or candidate == "STALE_REVIEW") else 2
        if same_bar and required_streak > 1:
            # Never double-count the same trading day's candle when checked twice
            new_pending = prev_pending
            new_streak = prev_streak
        else:
            if prev_pending == candidate:
                streak = prev_streak + 1
            else:
                streak = 1
            if streak >= required_streak:
                new_state = candidate
                transitioned = True
                alert_eligible = (not in_cooldown) or immediate_risk
            else:
                new_pending = candidate
                new_streak = streak

    if trigger_eval["status"] == "fired" and trigger_eval["detail"]:
        detail = f"{detail} | Trigger: {trigger_eval['detail']}" if detail else f"Trigger: {trigger_eval['detail']}"

    return {
        "bench_state": new_state,
        "pending_state": new_pending,
        "pending_streak": new_streak,
        "transitioned": transitioned,
        "alert_eligible": alert_eligible,
        "trigger_eval": trigger_eval,
        "data_status": "PARTIAL_INTRADAY" if dropped_partial else "OK",
        "last_eod_date": last_eod_date,
        "last_ltp": ltp,
        "dma_50": dma50,
        "dma_200": dma200,
        "rsi_14": rsi,
        "vol_ratio_20d": vol_ratio,
        "rs_1m_pct": rs_1m,
        "avg_tv_cr": avg_tv_cr,
        "peak_since_entry": peak_since_entry,
        "flags": flags,
        "detail": detail,
    }


class BenchTracker:
    """SQLite-backed Persistent Stock Lifecycle Tracker sharing data/journal.db."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else DEFAULT_JOURNAL_DB
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._ensure_schema()

    def _connect(self):
        return open_db(self.db_path, timeout=15.0)

    def _ensure_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tracked_positions (
                    ticker TEXT PRIMARY KEY,
                    stock_name TEXT DEFAULT '',
                    sector TEXT DEFAULT '',
                    horizon TEXT DEFAULT 'long_term',
                    is_cyclical INTEGER DEFAULT 0,
                    quality_grade TEXT DEFAULT '',
                    source_action TEXT DEFAULT '',
                    bench_state TEXT DEFAULT 'WAIT_FOR_ENTRY',
                    pending_state TEXT DEFAULT '',
                    pending_streak INTEGER DEFAULT 0,
                    cooldown_until TEXT DEFAULT '',
                    first_called_date TEXT DEFAULT '',
                    first_called_price REAL,
                    last_fundamental_audit_date TEXT DEFAULT '',
                    user_entry_date TEXT DEFAULT '',
                    user_entry_price REAL,
                    peak_since_entry REAL,
                    last_eod_date TEXT DEFAULT '',
                    last_ltp REAL,
                    dma_50 REAL,
                    dma_200 REAL,
                    rsi_14 REAL,
                    vol_ratio_20d REAL,
                    rs_1m_pct REAL,
                    avg_tv_cr REAL,
                    data_status TEXT DEFAULT 'OK',
                    flags_json TEXT DEFAULT '[]',
                    thesis TEXT DEFAULT '',
                    biggest_risk TEXT DEFAULT '',
                    revisit_trigger TEXT DEFAULT '',
                    trigger_rule_json TEXT DEFAULT '',
                    user_note TEXT DEFAULT '',
                    updated_at TEXT DEFAULT ''
                )
                """
            )
            cols = {r[1] for r in conn.execute("PRAGMA table_info(tracked_positions)").fetchall()}
            if "trigger_rule_json" not in cols:
                conn.execute("ALTER TABLE tracked_positions ADD COLUMN trigger_rule_json TEXT DEFAULT ''")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS position_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ticker TEXT NOT NULL,
                    event_date TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    from_state TEXT DEFAULT '',
                    to_state TEXT DEFAULT '',
                    price REAL,
                    detail TEXT DEFAULT '',
                    alert_sent INTEGER DEFAULT 0
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_pos_events_ticker ON position_events(ticker)")
            conn.commit()

    def _log_event(
        self,
        conn: sqlite3.Connection,
        ticker: str,
        event_type: str,
        *,
        from_state: str = "",
        to_state: str = "",
        price: float | None = None,
        detail: str = "",
        alert_sent: bool = False,
    ) -> None:
        conn.execute(
            """
            INSERT INTO position_events (ticker, event_date, event_type, from_state, to_state, price, detail, alert_sent)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (ticker, datetime.now().isoformat(timespec="seconds"), event_type, from_state, to_state, price, detail, 1 if alert_sent else 0),
        )

    def sync_from_journal(self, *, cap: int = DEFAULT_BENCH_CAP) -> dict[str, Any]:
        """Auto-enroll latest A/B vetted journal picks without overwriting HOLDING/ARCHIVED rows."""
        enrolled: list[str] = []
        refreshed: list[str] = []
        skipped_cap: list[str] = []
        now_iso = datetime.now().isoformat(timespec="seconds")

        with self._connect() as conn:
            has_journal = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='journal_entries'"
            ).fetchone()
            if not has_journal:
                return {"enrolled": [], "refreshed": [], "skipped_cap": []}

            active_count = conn.execute(
                "SELECT COUNT(*) FROM tracked_positions WHERE bench_state != 'ARCHIVED'"
            ).fetchone()[0]

            rows = conn.execute(
                """
                SELECT * FROM journal_entries
                ORDER BY id DESC
                """
            ).fetchall()

            seen: set[str] = set()
            for r in rows:
                tk = str(r["ticker"] or "").strip().upper()
                if not tk or tk in seen:
                    continue
                thread_id = str(r["thread_id"] or "").strip() if "thread_id" in r.keys() else ""
                regime = str(r["regime"] or "").strip().upper() if "regime" in r.keys() else ""
                if regime == "MANUAL_SINGLE" or thread_id.lower().startswith("single_"):
                    continue
                seen.add(tk)
                action = str(r["action"] or "")
                grade = str(r["quality_grade"] or "").upper()
                if action not in _ENROLL_ACTIONS or grade not in ("A", "B"):
                    continue

                run_dt = str(r["run_date"] or "")[:10]
                track = str(r["track"] or "long_term")
                horizon = "positional_1m" if track == "swing" else "long_term"
                is_cyc = 1 if is_cyclical_company({"Sector": r["sector"], "stock_name": r["stock_name"]}) else 0

                existing = conn.execute("SELECT * FROM tracked_positions WHERE ticker = ?", (tk,)).fetchone()
                if existing:
                    st = str(existing["bench_state"])
                    if st in ("HOLDING", "EXIT_REVIEW", "PROFIT_REVIEW", "ARCHIVED"):
                        continue
                    # Refresh thesis/trigger/audit date only if newer scan
                    if run_dt > str(existing["last_fundamental_audit_date"] or ""):
                        tr_json = str(r["trigger_rule_json"] or "") if "trigger_rule_json" in r.keys() else ""
                        conn.execute(
                            """
                            UPDATE tracked_positions
                            SET stock_name = ?, sector = ?, is_cyclical = ?, quality_grade = ?,
                                source_action = ?, last_fundamental_audit_date = ?, thesis = ?,
                                biggest_risk = ?, revisit_trigger = ?,
                                trigger_rule_json = COALESCE(NULLIF(?, ''), trigger_rule_json),
                                updated_at = ?
                            WHERE ticker = ?
                            """,
                            (
                                r["stock_name"] or existing["stock_name"],
                                r["sector"] or existing["sector"],
                                is_cyc or existing["is_cyclical"],
                                grade,
                                action,
                                run_dt,
                                r["thesis"] or existing["thesis"],
                                r["biggest_risk"] or existing["biggest_risk"],
                                r["revisit_trigger"] or existing["revisit_trigger"],
                                tr_json,
                                now_iso,
                                tk,
                            ),
                        )
                        self._log_event(conn, tk, "SCAN_REFRESH", from_state=st, to_state=st, price=r["ltp_at_call"], detail=f"Refreshed from scan {run_dt}")
                        refreshed.append(tk)
                    elif str(r["sector"] or "").strip() and not str(existing["sector"] or "").strip():
                        conn.execute(
                            "UPDATE tracked_positions SET sector = ?, updated_at = ? WHERE ticker = ?",
                            (str(r["sector"]).strip(), now_iso, tk),
                        )
                    continue

                if active_count >= cap:
                    skipped_cap.append(tk)
                    continue

                tr_json = str(r["trigger_rule_json"] or "") if "trigger_rule_json" in r.keys() else ""
                conn.execute(
                    """
                    INSERT INTO tracked_positions (
                        ticker, stock_name, sector, horizon, is_cyclical, quality_grade,
                        source_action, bench_state, first_called_date, first_called_price,
                        last_fundamental_audit_date, data_status, thesis, biggest_risk,
                        revisit_trigger, trigger_rule_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'WAIT_FOR_ENTRY', ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        tk,
                        r["stock_name"] or "",
                        r["sector"] or "",
                        horizon,
                        is_cyc,
                        grade,
                        action,
                        run_dt,
                        r["ltp_at_call"],
                        run_dt,
                        "UNSUPPORTED_BSE_ONLY" if _is_bse_numeric(tk) else "OK",
                        r["thesis"] or "",
                        r["biggest_risk"] or "",
                        r["revisit_trigger"] or "",
                        tr_json,
                        now_iso,
                    ),
                )
                self._log_event(conn, tk, "ENROLLED", to_state="WAIT_FOR_ENTRY", price=r["ltp_at_call"], detail=f"Auto-enrolled ({grade}, {action})")
                enrolled.append(tk)
                active_count += 1
            conn.commit()
        bf = self.backfill_trigger_rules()
        return {"enrolled": enrolled, "refreshed": refreshed, "skipped_cap": skipped_cap, "backfilled_rules": bf["updated"]}

    def backfill_trigger_rules(self) -> dict[str, Any]:
        """Populate trigger_rule_json on legacy rows where it is blank (deterministic, 0 LLM tokens)."""
        updated = 0
        by_kind: dict[str, int] = {}
        now_iso = datetime.now().isoformat(timespec="seconds")
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT ticker, revisit_trigger FROM tracked_positions WHERE COALESCE(trigger_rule_json, '') = '' AND revisit_trigger != ''"
            ).fetchall()
            for r in rows:
                rule = infer_trigger_rule_from_text(r["revisit_trigger"])
                if not rule:
                    continue
                conn.execute(
                    "UPDATE tracked_positions SET trigger_rule_json = ?, updated_at = ? WHERE ticker = ?",
                    (json.dumps(rule), now_iso, r["ticker"]),
                )
                k = str(rule.get("kind") or "unknown")
                by_kind[k] = by_kind.get(k, 0) + 1
                updated += 1
            conn.commit()
        return {"updated": updated, "by_kind": by_kind}

    def list_positions(self, *, state: str | None = None, include_archived: bool = False) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if state and state.upper() in _BENCH_STATES:
                rows = conn.execute(
                    "SELECT * FROM tracked_positions WHERE bench_state = ? ORDER BY updated_at DESC, ticker ASC",
                    (state.upper(),),
                ).fetchall()
            elif include_archived:
                rows = conn.execute(
                    "SELECT * FROM tracked_positions ORDER BY bench_state ASC, ticker ASC"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM tracked_positions WHERE bench_state != 'ARCHIVED' ORDER BY bench_state ASC, ticker ASC"
                ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            try:
                d["flags"] = json.loads(d.get("flags_json") or "[]")
            except Exception:
                d["flags"] = []
            # Compute return since agent call & user entry
            ltp = d.get("last_ltp")
            fc = d.get("first_called_price")
            ue = d.get("user_entry_price")
            d["ret_since_call_pct"] = round(((float(ltp) - float(fc)) / float(fc)) * 100.0, 2) if (ltp and fc and float(fc) > 0) else None
            d["ret_since_entry_pct"] = round(((float(ltp) - float(ue)) / float(ue)) * 100.0, 2) if (ltp and ue and float(ue) > 0) else None
            out.append(d)
        return out

    def get_events(self, ticker: str, limit: int = 25) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM position_events WHERE ticker = ? ORDER BY id DESC LIMIT ?",
                (ticker.strip().upper(), limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def apply_user_action(
        self,
        ticker: str,
        action: str,
        *,
        price: float | None = None,
        entry_date: str | None = None,
        horizon: str | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        tk = ticker.strip().upper()
        act = action.strip().lower()
        today_str = (entry_date or date.today().isoformat())[:10]
        now_iso = datetime.now().isoformat(timespec="seconds")

        with self._connect() as conn:
            row = conn.execute("SELECT * FROM tracked_positions WHERE ticker = ?", (tk,)).fetchone()
            if not row:
                raise KeyError(f"Ticker not in Tracking Bench: {tk}")
            prev_state = str(row["bench_state"])

            if act == "buy":
                px = float(price) if price is not None else float(row["last_ltp"] or row["first_called_price"] or 0.0)
                if px <= 0:
                    raise ValueError("Valid positive entry price required for buy.")
                hz = horizon if horizon in HORIZON_RULES else str(row["horizon"] or "long_term")
                conn.execute(
                    """
                    UPDATE tracked_positions
                    SET bench_state = 'HOLDING', pending_state = '', pending_streak = 0,
                        user_entry_date = ?, user_entry_price = ?, peak_since_entry = ?,
                        horizon = ?, user_note = COALESCE(NULLIF(?, ''), user_note), updated_at = ?
                    WHERE ticker = ?
                    """,
                    (today_str, px, px, hz, note, now_iso, tk),
                )
                self._log_event(conn, tk, "USER_BUY", from_state=prev_state, to_state="HOLDING", price=px, detail=note or f"Marked bought ({hz})")
            elif act == "sell":
                px = float(price) if price is not None else float(row["last_ltp"] or 0.0)
                conn.execute(
                    """
                    UPDATE tracked_positions
                    SET bench_state = 'ARCHIVED', pending_state = '', pending_streak = 0,
                        user_note = COALESCE(NULLIF(?, ''), user_note), updated_at = ?
                    WHERE ticker = ?
                    """,
                    (note or f"Sold @ {px:.2f} on {today_str}", now_iso, tk),
                )
                self._log_event(conn, tk, "USER_SELL", from_state=prev_state, to_state="ARCHIVED", price=px or None, detail=note or f"Marked sold @ {px:.2f}")
            elif act == "archive":
                conn.execute(
                    "UPDATE tracked_positions SET bench_state = 'ARCHIVED', pending_state = '', pending_streak = 0, user_note = COALESCE(NULLIF(?, ''), user_note), updated_at = ? WHERE ticker = ?",
                    (note, now_iso, tk),
                )
                self._log_event(conn, tk, "USER_ARCHIVE", from_state=prev_state, to_state="ARCHIVED", detail=note or "Archived by user")
            elif act == "reactivate":
                conn.execute(
                    "UPDATE tracked_positions SET bench_state = 'WAIT_FOR_ENTRY', pending_state = '', pending_streak = 0, cooldown_until = '', first_called_date = ?, updated_at = ? WHERE ticker = ?",
                    (today_str, now_iso, tk),
                )
                self._log_event(conn, tk, "STATE_CHANGE", from_state=prev_state, to_state="WAIT_FOR_ENTRY", detail=note or "Re-activated by user")
            elif act == "mark_audited":
                conn.execute(
                    "UPDATE tracked_positions SET last_fundamental_audit_date = ?, updated_at = ? WHERE ticker = ?",
                    (today_str, now_iso, tk),
                )
                self._log_event(conn, tk, "USER_NOTE", from_state=prev_state, to_state=prev_state, detail=note or f"Fundamentals re-verified on {today_str}")
            elif act == "note":
                conn.execute(
                    "UPDATE tracked_positions SET user_note = ?, updated_at = ? WHERE ticker = ?",
                    (note, now_iso, tk),
                )
                self._log_event(conn, tk, "USER_NOTE", from_state=prev_state, to_state=prev_state, detail=note)
            else:
                raise ValueError(f"Unsupported action: {action}")
            conn.commit()
        return {"ticker": tk, "action": act, "status": "ok"}

    def run_check(
        self,
        *,
        candle_fetcher: Callable[[str], tuple[list[dict[str, Any]], str]] | None = None,
        resolver: Callable[[str], str | None] | None = None,
        nifty_candles: list[dict[str, Any]] | None = None,
        regime_stance: str = "NEUTRAL",
        send_telegram: bool = False,
        now_ist: datetime | None = None,
        as_of: date | None = None,
        tickers: list[str] | set[str] | None = None,
    ) -> dict[str, Any]:
        """Evaluate active positions (or an explicit `tickers` subset) against completed EOD candles (0 LLM tokens)."""
        today = as_of or date.today()
        all_active = self.list_positions(include_archived=False)
        if tickers is not None:
            wanted = {str(t).strip().upper() for t in tickers if str(t).strip()}
            active = [p for p in all_active if str(p.get("ticker") or "").strip().upper() in wanted]
            if not active:
                return {"status": "ok", "checked": 0, "total_active": 0, "transitions": [], "alerts": [], "errors": []}
        else:
            active = all_active
        cache = TTLCache()
        fetch = candle_fetcher or (lambda key: upstox_data.fetch_daily_candles(key, days=365, cache=cache))
        if resolver is not None:
            resolve = resolver
            nse_isin_map: dict[str, str] = {}
            bse_isin_map: dict[str, str] = {}
        else:
            nse_map = upstox_data.load_nse_instrument_map()
            nse_isin_map, bse_isin_map = _load_csv_isin_maps()
            resolve = lambda tk: upstox_data.resolve_instrument_key(
                tk, isin=nse_isin_map.get(tk), instrument_map=nse_map
            )

        if nifty_candles is None:
            n_candles, n_status = fetch(upstox_data.NIFTY50_KEY)
            if n_status == "auth_expired":
                if send_telegram:
                    tools.send_summary_alert(
                        "# Tracking Bench Alert\n\nUpstox daily token expired (`auth_expired`). Refresh `UPSTOX_ACCESS_TOKEN` in `.env` so EOD checks resume.",
                        send_telegram=True,
                    )
                return {"status": "auth_expired", "checked": 0, "total_active": len(active), "transitions": [], "alerts": [], "errors": []}
            nifty_candles = n_candles

        transitions: list[dict[str, Any]] = []
        alerts: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        checked = 0
        auth_expired = False

        for pos in active:
            tk = pos["ticker"]
            now_iso = datetime.now().isoformat(timespec="seconds")
            if _is_bse_numeric(tk):
                bse_isin = bse_isin_map.get(tk)
                if not bse_isin:
                    with self._connect() as conn:
                        conn.execute(
                            "UPDATE tracked_positions SET data_status = 'UNSUPPORTED_BSE_ONLY', updated_at = ? WHERE ticker = ?",
                            (now_iso, tk),
                        )
                        conn.commit()
                    continue
            try:
                inst_key = f"BSE_EQ|{bse_isin_map[tk]}" if (_is_bse_numeric(tk) and tk in bse_isin_map) else resolve(tk)
                if not inst_key:
                    with self._connect() as conn:
                        conn.execute(
                            "UPDATE tracked_positions SET data_status = 'UNMAPPED_SYMBOL', updated_at = ? WHERE ticker = ?",
                            (now_iso, tk),
                        )
                        conn.commit()
                    continue
                candles, st = fetch(inst_key)
                if st == "auth_expired":
                    with self._connect() as conn:
                        conn.execute(
                            "UPDATE tracked_positions SET data_status = 'UPSTOX_AUTH_EXPIRED', updated_at = ? WHERE ticker = ?",
                            (now_iso, tk),
                        )
                        conn.commit()
                    auth_expired = True
                    break
                if not candles:
                    with self._connect() as conn:
                        conn.execute(
                            "UPDATE tracked_positions SET data_status = ?, updated_at = ? WHERE ticker = ?",
                            (f"NO_DATA_{st.upper()}", now_iso, tk),
                        )
                        conn.commit()
                    continue

                res = evaluate_position_state(
                    pos,
                    candles,
                    nifty_candles=nifty_candles,
                    regime_stance=regime_stance,
                    now_ist=now_ist,
                    as_of=today,
                )
            except Exception as exc:
                err_tag = f"ERROR_{type(exc).__name__.upper()}"
                errors.append({"ticker": tk, "error": f"{type(exc).__name__}: {exc}"})
                with self._connect() as conn:
                    conn.execute(
                        "UPDATE tracked_positions SET data_status = ?, updated_at = ? WHERE ticker = ?",
                        (err_tag, now_iso, tk),
                    )
                    self._log_event(conn, tk, "ANOMALY", from_state=pos.get("bench_state", ""), to_state=pos.get("bench_state", ""), detail=f"Check error: {type(exc).__name__}")
                    conn.commit()
                continue
            checked += 1
            prev_state = pos["bench_state"]
            new_state = res["bench_state"]
            cooldown = pos.get("cooldown_until") or ""
            if res.get("transitioned") and res.get("alert_eligible"):
                cooldown = (today + timedelta(days=_COOLDOWN_CALENDAR_DAYS)).isoformat()
            with self._connect() as conn:
                conn.execute(
                    """
                    UPDATE tracked_positions
                    SET bench_state = ?, pending_state = ?, pending_streak = ?, cooldown_until = ?,
                        last_eod_date = ?, last_ltp = ?, dma_50 = ?, dma_200 = ?, rsi_14 = ?,
                        vol_ratio_20d = ?, rs_1m_pct = ?, avg_tv_cr = ?, peak_since_entry = ?,
                        data_status = ?, flags_json = ?, updated_at = ?
                    WHERE ticker = ?
                    """,
                    (
                        new_state,
                        res.get("pending_state", ""),
                        int(res.get("pending_streak", 0)),
                        cooldown,
                        res.get("last_eod_date", ""),
                        res.get("last_ltp"),
                        res.get("dma_50"),
                        res.get("dma_200"),
                        res.get("rsi_14"),
                        res.get("vol_ratio_20d"),
                        res.get("rs_1m_pct"),
                        res.get("avg_tv_cr"),
                        res.get("peak_since_entry"),
                        res.get("data_status", "OK"),
                        json.dumps(res.get("flags", [])),
                        now_iso,
                        tk,
                    ),
                )
                if res.get("transitioned"):
                    tr = {
                        "ticker": tk,
                        "from": prev_state,
                        "to": new_state,
                        "ltp": res.get("last_ltp"),
                        "detail": res.get("detail", ""),
                        "flags": res.get("flags", []),
                        "alert_eligible": bool(res.get("alert_eligible")),
                    }
                    transitions.append(tr)
                    if tr["alert_eligible"]:
                        alerts.append(tr)
                    self._log_event(
                        conn,
                        tk,
                        "STATE_CHANGE",
                        from_state=prev_state,
                        to_state=new_state,
                        price=res.get("last_ltp"),
                        detail=res.get("detail", ""),
                        alert_sent=bool(send_telegram and tr["alert_eligible"]),
                    )
                elif res.get("data_status") == "CHECK_CORP_ACTION":
                    self._log_event(conn, tk, "ANOMALY", from_state=prev_state, to_state=prev_state, price=res.get("last_ltp"), detail=res.get("detail", ""))
                conn.commit()

        if send_telegram and auth_expired:
            tools.send_summary_alert(
                "# Tracking Bench Alert\n\nUpstox daily token expired (`auth_expired`) mid-check. Refresh `UPSTOX_ACCESS_TOKEN` in `.env` so EOD checks resume.",
                send_telegram=True,
            )
        elif send_telegram and alerts:
            lines = ["# Tracking Bench Transitions", ""]
            for a in alerts:
                f_txt = f" [{', '.join(a['flags'])}]" if a["flags"] else ""
                lines.append(f"- **{a['ticker']}**: `{a['from']}` -> `{a['to']}` @ ₹{a['ltp']} — {a['detail']}{f_txt}")
            tools.send_summary_alert("\n".join(lines), send_telegram=True)

        return {
            "status": "auth_expired" if auth_expired else "ok",
            "checked": checked,
            "total_active": len(active),
            "transitions": transitions,
            "alerts": alerts,
            "errors": errors,
        }


def _stale_bar_warning(latest_bar_date: str | None, now_ist: datetime | None = None) -> str:
    """Return a [STALE_BAR] warning on weekdays >= 19:00 IST when latest bar is before today."""
    latest = str(latest_bar_date or "").strip()[:10]
    if not latest:
        return ""
    ist = timezone(timedelta(hours=5, minutes=30))
    if now_ist is None:
        now = datetime.now(ist)
    elif now_ist.tzinfo is not None:
        now = now_ist.astimezone(ist)
    else:
        now = now_ist.replace(tzinfo=ist)
    today_str = now.date().isoformat()
    if now.weekday() < 5 and now.hour >= 19 and latest < today_str:
        return (
            f"[STALE_BAR] Local IST is {now:%Y-%m-%d %H:%M} (weekday >= 19:00) "
            f"but latest NIFTY 50 bar is {latest} (< {today_str}). "
            "Upstox EOD bar may be delayed or today may be an NSE holiday."
        )
    return ""


def _detect_current_regime() -> str:
    try:
        ext = external_sentiment.fetch_external_sentiment()
        mmi = (ext.get("tickertape_mmi") or {}).get("value")
        cnn = (ext.get("cnn_fear_greed") or {}).get("score")
        if (cnn is not None and float(cnn) < 25.0) or (mmi is not None and float(mmi) >= 75.0):
            return "RISK_OFF"
    except Exception as exc:
        logging.getLogger(__name__).warning("Failed to detect current regime via external sentiment: %s", exc)
    return "NEUTRAL"


def main(argv: list[str] | None = None) -> int:
    from tl_tools.core.net import prefer_ipv4_if_enabled

    prefer_ipv4_if_enabled()
    parser = argparse.ArgumentParser(description="Persistent Stock Lifecycle Tracker (0 LLM tokens)")
    parser.add_argument("--sync", action="store_true", help="Auto-enroll A/B vetted picks from journal.db")
    parser.add_argument("--backfill-rules", action="store_true", help="Infer structured trigger_rule JSON on legacy blank rows")
    parser.add_argument("--check", action="store_true", help="Evaluate active bench against completed EOD candles")
    parser.add_argument("--skip-if-unchanged", action="store_true", help="Skip check when no new NIFTY 50 daily bar exists (auto-skips NSE holidays)")
    parser.add_argument("--telegram", action="store_true", help="Send Telegram alert on real state transitions")
    parser.add_argument("--list", action="store_true", help="List tracked positions")
    parser.add_argument("--buy", metavar="TICKER", help="Mark ticker as HOLDING")
    parser.add_argument("--sell", metavar="TICKER", help="Mark ticker as sold & ARCHIVED")
    parser.add_argument("--archive", metavar="TICKER", help="Archive ticker")
    parser.add_argument("--price", type=float, default=None)
    parser.add_argument("--note", default="")
    args = parser.parse_args(argv)

    bt = BenchTracker()
    newly_enrolled: list[str] = []
    if args.sync:
        sync_res = bt.sync_from_journal()
        newly_enrolled = [str(t).strip().upper() for t in (sync_res.get("enrolled") or []) if str(t).strip()]
        print("[bench] sync:", json.dumps(sync_res))
    if args.backfill_rules:
        print("[bench] backfill_rules:", json.dumps(bt.backfill_trigger_rules()))
    if args.buy:
        print("[bench] buy:", json.dumps(bt.apply_user_action(args.buy, "buy", price=args.price, note=args.note)))
    if args.sell:
        print("[bench] sell:", json.dumps(bt.apply_user_action(args.sell, "sell", price=args.price, note=args.note)))
    if args.archive:
        print("[bench] archive:", json.dumps(bt.apply_user_action(args.archive, "archive", note=args.note)))
    if args.check:
        gate = None
        target_tickers: list[str] | None = None
        if args.skip_if_unchanged:
            gate = upstox_data.check_market_session_changed(scope="bench")
            print(f"[market_gate] {gate['reason']}")
            stale_warn = _stale_bar_warning(gate.get("latest_bar_date"))
            if stale_warn:
                print(stale_warn)
            if gate.get("changed") is False:
                if newly_enrolled:
                    print(
                        f"[market_gate] Bar unchanged, but evaluating {len(newly_enrolled)} "
                        f"newly enrolled ticker(s): {', '.join(newly_enrolled)}"
                    )
                    target_tickers = newly_enrolled
                else:
                    return 0
        res = bt.run_check(
            regime_stance=_detect_current_regime(),
            send_telegram=args.telegram,
            tickers=target_tickers,
        )
        print("[bench] check:", json.dumps(res, indent=2))
        if res.get("status") == "ok" and gate and gate.get("latest_bar_date") and target_tickers is None:
            upstox_data.mark_market_session_seen("bench", gate["latest_bar_date"], close=gate.get("latest_close"))
        if res.get("status") == "auth_expired":
            return 2
        if res.get("errors") or (int(res.get("checked") or 0) == 0 and int(res.get("total_active") or 0) > 0):
            return 1
    if args.list or not any([args.sync, args.check, args.buy, args.sell, args.archive]):
        rows = bt.list_positions()
        print(f"Tracking Bench ({len(rows)} active):")
        for r in rows:
            print(f"  {r['ticker']:12s} | {r['bench_state']:14s} | {r['quality_grade']} | {r['horizon']:13s} | LTP={r['last_ltp']} | RSI={r['rsi_14']} | {r['data_status']} | flags={r['flags']}")
    return 0


def get_bench_exposure_summary(
    db_path: Path | None = None,
    max_tickers: int = 12,
) -> dict[str, Any]:
    """Read-only compact summary of active Tracking Bench positions for agent portfolio awareness."""
    fp = Path(db_path) if db_path is not None else DEFAULT_JOURNAL_DB
    empty = {
        "total_active": 0,
        "status_counts": {},
        "sector_counts": {},
        "active_tickers": [],
        "brief_text": "",
    }
    if not fp.exists():
        return empty
    try:
        with open_db(fp, timeout=10.0) as conn:
            tbl = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='tracked_positions'"
            ).fetchone()
            if not tbl:
                return empty
            rows = conn.execute(
                "SELECT ticker, sector, bench_state FROM tracked_positions "
                "WHERE bench_state != 'ARCHIVED' ORDER BY updated_at DESC"
            ).fetchall()
    except sqlite3.Error:
        return empty

    if not rows:
        return empty

    status_counts: dict[str, int] = {}
    sector_counts: dict[str, int] = {}
    active_tickers: list[str] = []
    for r in rows:
        tk = str(r["ticker"] or "").strip().upper()
        st = str(r["bench_state"] or "WAIT_FOR_ENTRY").strip().upper()
        sec = str(r["sector"] or "").strip().upper()
        if tk:
            active_tickers.append(tk)
        status_counts[st] = status_counts.get(st, 0) + 1
        if sec:
            sector_counts[sec] = sector_counts.get(sec, 0) + 1

    st_txt = ", ".join(f"{k}={v}" for k, v in sorted(status_counts.items()))
    top_secs = sorted(sector_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:4]
    sec_txt = ", ".join(f"{k}({v})" for k, v in top_secs)
    tk_txt = ", ".join(active_tickers[:max_tickers])
    if len(active_tickers) > max_tickers:
        tk_txt += f" (+{len(active_tickers) - max_tickers} more)"

    brief_parts = [f"Active Bench ({len(active_tickers)}): {st_txt}"]
    if sec_txt:
        brief_parts.append(f"Bench Sectors: {sec_txt}")
    if tk_txt:
        brief_parts.append(f"Tracked Tickers: {tk_txt}")

    return {
        "total_active": len(active_tickers),
        "status_counts": status_counts,
        "sector_counts": sector_counts,
        "active_tickers": active_tickers,
        "brief_text": " | ".join(brief_parts),
    }


if __name__ == "__main__":
    sys.exit(main())
