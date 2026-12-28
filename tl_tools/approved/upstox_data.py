"""Strictly READ-ONLY Upstox V3 market-data tool (historical daily candles & technical math).

Security contract:
- ONLY issues HTTP GET requests to https://api.upstox.com/v3/historical-candle/...
- ZERO order, trading, or portfolio-mutation endpoints exist in this module.
- Never logs or prints UPSTOX_ACCESS_TOKEN.
- Gracefully degrades when token is missing or daily-expired (HTTP 401).
"""

from __future__ import annotations

import gzip
import json
import logging
import math
import os
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

import requests

from tl_tools.core.cache import TTLCache
from tl_tools.core.net import http_get_with_retry

UPSTOX_TOKEN_ENV = "UPSTOX_ACCESS_TOKEN"
UPSTOX_BASE_URL = "https://api.upstox.com/v3/historical-candle"
UPSTOX_NSE_INSTRUMENTS_URL = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
TTL_DAILY_CANDLES_SEC = 6 * 60 * 60  # 6 hours
TTL_INSTRUMENT_MAP_SEC = 7 * 24 * 60 * 60  # 7 days
DEFAULT_INSTRUMENT_MAP_PATH = Path(__file__).resolve().parents[2] / "data" / "upstox_nse_map.json"

NIFTY50_KEY = "NSE_INDEX|Nifty 50"
NIFTY500_KEY = "NSE_INDEX|Nifty 500"
INDIA_VIX_KEY = "NSE_INDEX|India VIX"

BROAD_INDEX_KEYS: dict[str, str] = {
    "BANKNIFTY": "NSE_INDEX|Nifty Bank",
    "MIDCAP100": "NSE_INDEX|NIFTY MIDCAP 100",
    "SMALLCAP250": "NSE_INDEX|NIFTY SMLCAP 250",
    "NIFTY500": NIFTY500_KEY,
}

SECTOR_INDEX_KEYS: dict[str, str] = {
    "IT": "NSE_INDEX|Nifty IT",
    "PHARMA": "NSE_INDEX|Nifty Pharma",
    "AUTO": "NSE_INDEX|Nifty Auto",
    "METAL": "NSE_INDEX|Nifty Metal",
    "FMCG": "NSE_INDEX|Nifty FMCG",
    "PSU_BANK": "NSE_INDEX|Nifty PSU Bank",
    "PVT_BANK": "NSE_INDEX|Nifty Pvt Bank",
    "ENERGY": "NSE_INDEX|Nifty Energy",
    "REALTY": "NSE_INDEX|Nifty Realty",
}


def fetch_market_internals(
    *,
    cache: TTLCache | None = None,
    candle_fetcher: Callable[..., tuple[list[dict[str, Any]], str]] | None = None,
) -> dict[str, Any]:
    """Fetch India VIX, broad market cap indices, and 9-sector rotation via read-only Upstox V3 (6h cache)."""
    store = cache if cache is not None else TTLCache()
    fetch = candle_fetcher or (lambda key: fetch_daily_candles(key, days=365, cache=store))

    india_vix: float | None = None
    india_vix_chg_5d_pct: float | None = None
    v_candles, v_st = fetch(INDIA_VIX_KEY)
    if v_st == "auth_expired":
        return {"status": "auth_expired", "india_vix": None, "broad_indices": {}, "sector_rotation": []}
    if v_candles:
        india_vix = round(float(v_candles[-1]["close"]), 2)
        if len(v_candles) >= 6 and float(v_candles[-6]["close"]) > 0:
            india_vix_chg_5d_pct = round(
                ((float(v_candles[-1]["close"]) - float(v_candles[-6]["close"])) / float(v_candles[-6]["close"])) * 100.0,
                2,
            )

    def _summarize(candles: list[dict[str, Any]]) -> dict[str, Any] | None:
        if not candles:
            return None
        t = compute_technicals_from_candles(candles)
        closes = [float(c["close"]) for c in candles]
        ret_1d = round(((closes[-1] - closes[-2]) / closes[-2]) * 100.0, 2) if len(closes) >= 2 and closes[-2] > 0 else None
        return {
            "as_of": candles[-1]["date"],
            "ltp": t.get("ltp"),
            "ret_1d_pct": ret_1d,
            "ret_1w_pct": t.get("ret_1w_pct"),
            "ret_1m_pct": t.get("ret_1m_pct"),
            "pct_vs_dma50": t.get("pct_vs_dma50"),
            "pct_vs_dma200": t.get("pct_vs_dma200"),
            "rsi_14": t.get("rsi_14"),
        }

    broad: dict[str, dict[str, Any]] = {}
    for name, key in BROAD_INDEX_KEYS.items():
        cs, st = fetch(key)
        if st == "auth_expired":
            return {"status": "auth_expired", "india_vix": india_vix, "broad_indices": broad, "sector_rotation": []}
        s = _summarize(cs)
        if s:
            broad[name] = s

    sectors: list[dict[str, Any]] = []
    for name, key in SECTOR_INDEX_KEYS.items():
        cs, st = fetch(key)
        if st == "auth_expired":
            break
        s = _summarize(cs)
        if s:
            sectors.append({"sector": name, **s})
    sectors.sort(key=lambda x: (float(x.get("ret_1m_pct") if x.get("ret_1m_pct") is not None else -999.0)), reverse=True)

    return {
        "status": "ok" if (india_vix is not None or broad or sectors) else "empty",
        "india_vix": india_vix,
        "india_vix_chg_5d_pct": india_vix_chg_5d_pct,
        "broad_indices": broad,
        "sector_rotation": sectors,
    }

_ISIN_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}\d$")


def get_upstox_token() -> str:
    """Return configured read-only Upstox access token or empty string."""
    return os.getenv(UPSTOX_TOKEN_ENV, "").strip()


def resolve_instrument_key(
    ticker: str,
    isin: str | None = None,
    instrument_map: dict[str, str] | None = None,
) -> str | None:
    """Resolve an NSE equity or index symbol to an Upstox instrument_key without external lookup."""
    clean = (ticker or "").strip().upper()
    if clean in ("NIFTY50", "NIFTY 50", "NIFTY"):
        return NIFTY50_KEY
    if clean in ("NIFTY500", "NIFTY 500"):
        return NIFTY500_KEY
    if instrument_map and clean in instrument_map:
        return instrument_map[clean]
    if isin:
        clean_isin = str(isin).strip().upper()
        if _ISIN_RE.match(clean_isin):
            return f"NSE_EQ|{clean_isin}"
    return None


def load_nse_instrument_map(
    *,
    cache_path: Path | None = None,
    ttl_sec: int = TTL_INSTRUMENT_MAP_SEC,
    http_get: Callable[..., Any] | None = None,
) -> dict[str, str]:
    """Load read-only NSE trading_symbol -> 'NSE_EQ|<ISIN>' map from Upstox public asset (7d cache)."""
    import time

    path = cache_path or DEFAULT_INSTRUMENT_MAP_PATH
    if http_get is None and path.exists():
        try:
            age = time.time() - path.stat().st_mtime
            if age < ttl_sec:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data:
                    return {str(k).upper(): str(v) for k, v in data.items()}
        except Exception as exc:
            logging.getLogger(__name__).warning("Failed to read cached Upstox NSE map %s: %s", path, exc)

    getter = http_get or requests.get
    try:
        resp = http_get_with_retry(
            UPSTOX_NSE_INSTRUMENTS_URL,
            getter=getter,
            retries=1,
            backoff_sec=0.5,
            timeout=20,
        )
        if int(getattr(resp, "status_code", 0)) != 200:
            return {}
        raw_items = json.loads(gzip.decompress(resp.content))
        eq_map = {
            str(x["trading_symbol"]).strip().upper(): str(x["instrument_key"]).strip()
            for x in raw_items
            if isinstance(x, dict)
            and x.get("segment") == "NSE_EQ"
            and x.get("instrument_type") == "EQ"
            and x.get("trading_symbol")
            and x.get("instrument_key")
        }
        if eq_map and http_get is None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(eq_map, ensure_ascii=False), encoding="utf-8")
        return eq_map
    except Exception:
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return {str(k).upper(): str(v) for k, v in data.items()}
            except Exception as exc2:
                logging.getLogger(__name__).warning("Failed to read stale Upstox NSE map fallback %s: %s", path, exc2)
        return {}


def _normalize_candles(raw_candles: list[list[Any]]) -> list[dict[str, Any]]:
    """Convert Upstox candle arrays [ts, o, h, l, c, v, oi] into ascending normalized dicts."""
    out: list[dict[str, Any]] = []
    for row in raw_candles or []:
        if not isinstance(row, (list, tuple)) or len(row) < 6:
            continue
        ts = str(row[0])[:10]
        try:
            out.append(
                {
                    "date": ts,
                    "open": float(row[1]),
                    "high": float(row[2]),
                    "low": float(row[3]),
                    "close": float(row[4]),
                    "volume": float(row[5]),
                }
            )
        except (TypeError, ValueError):
            continue
    out.sort(key=lambda c: c["date"])
    return out


def fetch_daily_candles(
    instrument_key: str,
    *,
    days: int = 365,
    to_date: date | None = None,
    cache: TTLCache | None = None,
    http_get: Callable[..., Any] | None = None,
    token: str | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """Fetch read-only daily candles from Upstox V3 API.

    Returns (candles, status) where status is 'ok' | 'cache_hit' | 'no_token' | 'auth_expired' | 'error:<Type>'.
    """
    if not instrument_key:
        return [], "missing_key"

    end_d = to_date or date.today()
    start_d = end_d - timedelta(days=int(days))
    cache_key = f"upstox:daily:{instrument_key}:{end_d.isoformat()}:{days}"

    if cache is not None:
        cached = cache.get(cache_key)
        if cached is not None:
            return cached, "cache_hit"

    access_token = (get_upstox_token() if token is None else token).strip()
    if not access_token:
        return [], "no_token"

    encoded_key = quote(instrument_key, safe="")
    url = f"{UPSTOX_BASE_URL}/{encoded_key}/days/1/{end_d.isoformat()}/{start_d.isoformat()}"
    headers = {"Accept": "application/json", "Authorization": f"Bearer {access_token}"}
    getter = http_get or requests.get

    try:
        resp = http_get_with_retry(
            url,
            getter=getter,
            retries=1,
            backoff_sec=0.5,
            headers=headers,
            timeout=15,
        )
        status_code = int(getattr(resp, "status_code", 0))
        if status_code == 401:
            return [], "auth_expired"
        if status_code == 429:
            return [], "rate_limited"
        if status_code != 200:
            return [], f"http_{status_code}"
        payload = resp.json() or {}
        raw = ((payload.get("data") or {}).get("candles")) or []
        candles = _normalize_candles(raw)
        if candles and cache is not None:
            cache.set(cache_key, candles, ttl_sec=TTL_DAILY_CANDLES_SEC)
        return candles, "ok" if candles else "empty"
    except Exception as exc:
        # Never leak authorization headers or token details; type-only diagnostic.
        return [], f"error:{type(exc).__name__}"


def _ema_series(values: list[float], period: int) -> list[float]:
    if not values:
        return []
    k = 2.0 / (period + 1.0)
    out = [values[0]]
    for val in values[1:]:
        out.append(val * k + out[-1] * (1.0 - k))
    return out


def _wilder_rsi(closes: list[float], period: int = 14) -> float | None:
    if len(closes) < period + 1:
        return None
    gains = [max(closes[i] - closes[i - 1], 0.0) for i in range(1, period + 1)]
    losses = [max(closes[i - 1] - closes[i], 0.0) for i in range(1, period + 1)]
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    for i in range(period + 1, len(closes)):
        delta = closes[i] - closes[i - 1]
        gain = max(delta, 0.0)
        loss = max(-delta, 0.0)
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return round(100.0 - (100.0 / (1.0 + rs)), 2)


def _period_return(closes: list[float], bars_back: int) -> float | None:
    if len(closes) <= bars_back or closes[-bars_back - 1] == 0:
        return None
    return round(((closes[-1] - closes[-bars_back - 1]) / closes[-bars_back - 1]) * 100.0, 2)


def _is_partial_intraday_bar(latest_bar_date: str, now_ist: datetime | None = None) -> bool:
    """Return True if the latest daily candle is today's incomplete NSE bar (09:15-15:30 IST)."""
    ist = timezone(timedelta(hours=5, minutes=30))
    now = now_ist if now_ist is not None else datetime.now(ist)
    if now.weekday() >= 5:  # Sat/Sun
        return False
    if latest_bar_date != now.date().isoformat():
        return False
    hhmm = now.hour * 60 + now.minute
    return (9 * 60 + 15) <= hhmm < (15 * 60 + 30)


def compute_technicals_from_candles(
    candles: list[dict[str, Any]],
    benchmark_candles: list[dict[str, Any]] | None = None,
    *,
    now_ist: datetime | None = None,
) -> dict[str, Any]:
    """Compute exact swing & long-term technical indicators from OHLCV candles (0 LLM tokens)."""
    if not candles:
        return {"status": "empty", "technicals_summary": "No OHLCV data"}

    closes = [float(c["close"]) for c in candles]
    opens = [float(c.get("open", c["close"])) for c in candles]
    highs = [float(c["high"]) for c in candles]
    lows = [float(c["low"]) for c in candles]
    vols = [float(c["volume"]) for c in candles]
    ltp = closes[-1]

    dma_20 = round(sum(closes[-20:]) / 20.0, 2) if len(closes) >= 20 else None
    dma_50 = round(sum(closes[-50:]) / 50.0, 2) if len(closes) >= 50 else None
    dma_200 = round(sum(closes[-200:]) / 200.0, 2) if len(closes) >= 200 else None

    pct_vs_dma50 = round(((ltp - dma_50) / dma_50) * 100.0, 2) if dma_50 else None
    pct_vs_dma200 = round(((ltp - dma_200) / dma_200) * 100.0, 2) if dma_200 else None

    rsi_14 = _wilder_rsi(closes, 14)

    macd = macd_signal = None
    if len(closes) >= 35:
        ema12 = _ema_series(closes, 12)
        ema26 = _ema_series(closes, 26)
        macd_line = [a - b for a, b in zip(ema12, ema26)]
        sig_line = _ema_series(macd_line, 9)
        macd = round(macd_line[-1], 2)
        macd_signal = round(sig_line[-1], 2)

    lookback_52w = min(len(highs), 252)
    high_52w = round(max(highs[-lookback_52w:]), 2)
    low_52w = round(min(lows[-lookback_52w:]), 2)
    fall_from_52w = round(((high_52w - ltp) / high_52w) * 100.0, 2) if high_52w > 0 else None

    vol_ratio_20d = None
    if len(vols) >= 21:
        avg_vol = sum(vols[-21:-1]) / 20.0
        if avg_vol > 0:
            vol_ratio_20d = round(vols[-1] / avg_vol, 2)
    volume_partial = _is_partial_intraday_bar(str(candles[-1]["date"]), now_ist=now_ist)

    # Liquidity (₹ Cr/day over last 20 completed bars), ATR-14 %, 20d swing range & gap-down risk
    done_end = len(candles) - 1 if volume_partial and len(candles) > 1 else len(candles)
    tv_slice = [
        (closes[i] * vols[i]) / 1e7
        for i in range(max(0, done_end - 20), done_end)
        if vols[i] >= 0 and closes[i] > 0
    ]
    avg_tv_cr_20d = round(sum(tv_slice) / len(tv_slice), 2) if tv_slice else None

    atr_14_pct = None
    if len(candles) >= 15 and ltp > 0:
        trs: list[float] = []
        for i in range(len(candles) - 14, len(candles)):
            prev_c = closes[i - 1]
            tr = max(highs[i] - lows[i], abs(highs[i] - prev_c), abs(lows[i] - prev_c))
            trs.append(tr)
        atr_14_pct = round(((sum(trs) / len(trs)) / ltp) * 100.0, 2)

    lookback_20 = min(len(candles), 20)
    swing_low_20d = round(min(lows[-lookback_20:]), 2)
    swing_high_20d = round(max(highs[-lookback_20:]), 2)

    gap_downs: list[float] = []
    for i in range(max(1, len(candles) - 20), len(candles)):
        if closes[i - 1] > 0:
            gap_pct = ((opens[i] - closes[i - 1]) / closes[i - 1]) * 100.0
            if gap_pct < 0:
                gap_downs.append(gap_pct)
    max_gap_down_20d_pct = round(min(gap_downs), 2) if gap_downs else 0.0

    ret_1w = _period_return(closes, 5)
    ret_1m = _period_return(closes, 21)
    ret_3m = _period_return(closes, 63)

    rs_1m = rs_3m = None
    if benchmark_candles:
        b_closes = [float(c["close"]) for c in benchmark_candles]
        b_1m = _period_return(b_closes, 21)
        b_3m = _period_return(b_closes, 63)
        if ret_1m is not None and b_1m is not None:
            rs_1m = round(ret_1m - b_1m, 2)
        if ret_3m is not None and b_3m is not None:
            rs_3m = round(ret_3m - b_3m, 2)

    # Detect unadjusted split/bonus price discontinuity in last 60 sessions (e.g., 3:1 split -> -66.7%)
    corp_action_suspect = False
    corp_action_date = ""
    corp_action_jump_pct = 0.0
    ca_start = max(1, len(candles) - 60)
    for i in range(ca_start, len(candles)):
        prev_c = closes[i - 1]
        if prev_c <= 0:
            continue
        open_jump = ((opens[i] - prev_c) / prev_c) * 100.0
        close_jump = ((closes[i] - prev_c) / prev_c) * 100.0
        worst_jump = open_jump if abs(open_jump) >= abs(close_jump) else close_jump
        if abs(worst_jump) >= 35.0 and abs(worst_jump) > abs(corp_action_jump_pct):
            corp_action_suspect = True
            corp_action_date = str(candles[i].get("date") or "")[:10]
            corp_action_jump_pct = round(worst_jump, 2)

    # Swing setup classification
    if corp_action_suspect:
        swing_signal = "CORP_ACTION_SUSPECT"
    elif rsi_14 is not None and macd is not None and rsi_14 < 35.0 and macd < 0 and (fall_from_52w or 0) >= 20.0:
        swing_signal = "FALLING_KNIFE"
    elif pct_vs_dma50 is not None and pct_vs_dma50 >= 18.0:
        swing_signal = "EXTENDED"
    elif dma_50 is not None and ltp > dma_50 and (vol_ratio_20d or 0) >= 1.8 and (fall_from_52w or 100) <= 10.0:
        swing_signal = "BREAKOUT_VOLUME"
    elif dma_50 is not None and dma_200 is not None and ltp > dma_200 and abs(pct_vs_dma50 or 99) <= 5.0:
        swing_signal = "UPTREND_PULLBACK"
    else:
        swing_signal = "CONSOLIDATION"

    parts = []
    if corp_action_suspect:
        parts.append(f"CORP_ACTION_SUSPECT ({corp_action_jump_pct:+.1f}% on {corp_action_date})")
    if fall_from_52w is not None:
        parts.append(f"{fall_from_52w:.2f}% Fall from 52W High")
    if dma_50 is not None:
        parts.append(f"50 DMA: {dma_50:.2f} ({pct_vs_dma50:+.1f}%)")
    if dma_200 is not None:
        parts.append(f"200 DMA: {dma_200:.2f} ({pct_vs_dma200:+.1f}%)")
    if rsi_14 is not None:
        parts.append(f"Day RSI: {rsi_14:.1f}")
    if macd is not None:
        parts.append(f"Day MACD: {macd:.2f}")
    if vol_ratio_20d is not None:
        tag = " (partial)" if volume_partial else ""
        parts.append(f"Vol20d: {vol_ratio_20d:.2f}x{tag}")
    if rs_1m is not None:
        parts.append(f"RS1M: {rs_1m:+.1f}%")
    if avg_tv_cr_20d is not None:
        parts.append(f"TV20d: {avg_tv_cr_20d:.1f}Cr")
    if atr_14_pct is not None:
        parts.append(f"ATR14: {atr_14_pct:.1f}%")

    return {
        "status": "ok",
        "as_of": candles[-1]["date"],
        "ltp": ltp,
        "dma_20": dma_20,
        "dma_50": dma_50,
        "dma_200": dma_200,
        "pct_vs_dma50": pct_vs_dma50,
        "pct_vs_dma200": pct_vs_dma200,
        "rsi_14": rsi_14,
        "macd": macd,
        "macd_signal": macd_signal,
        "high_52w": high_52w,
        "low_52w": low_52w,
        "fall_from_52w_high_pct": fall_from_52w,
        "vol_ratio_20d": vol_ratio_20d,
        "volume_partial": volume_partial,
        "avg_tv_cr_20d": avg_tv_cr_20d,
        "atr_14_pct": atr_14_pct,
        "swing_low_20d": swing_low_20d,
        "swing_high_20d": swing_high_20d,
        "max_gap_down_20d_pct": max_gap_down_20d_pct,
        "ret_1w_pct": ret_1w,
        "ret_1m_pct": ret_1m,
        "ret_3m_pct": ret_3m,
        "rs_vs_nifty_1m": rs_1m,
        "rs_vs_nifty_3m": rs_3m,
        "swing_signal": swing_signal,
        "corp_action_suspect": corp_action_suspect,
        "corp_action_date": corp_action_date,
        "corp_action_jump_pct": corp_action_jump_pct,
        "technicals_summary": " | ".join(parts),
    }


def _parse_radar_rule(entry: dict[str, Any]) -> dict[str, Any] | None:
    raw = entry.get("trigger_rule")
    if isinstance(raw, dict) and raw.get("kind"):
        return raw
    raw_json = entry.get("trigger_rule_json")
    if isinstance(raw_json, str) and raw_json.strip():
        try:
            parsed = json.loads(raw_json)
            if isinstance(parsed, dict) and parsed.get("kind"):
                return parsed
        except (ValueError, TypeError):
            return None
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


def _legacy_volume_requirement(low: str) -> float | None:
    """Extract an explicit volume multiple like '1.2x volume' without misreading PE/valuation text."""
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s*x\b", low):
        before = low[max(0, m.start() - 32):m.start()]
        after = low[m.end():m.end() + 32]
        window = f"{before} {after}"
        if re.search(
            r"\b(?:pe|p/e|p/b|pb|book|eps|sales|revenue|profit|earnings|valuation|cagr|growth|dividend)\b",
            window,
        ):
            continue
        if re.search(r"\bvol(?:ume)?\b", before) or re.search(r"\bvol(?:ume)?\b", after):
            val = _safe_float(m.group(1))
            if val is not None and val > 0:
                return val
    return None


def _eval_structured_radar_rule(rule: dict[str, Any], tech: dict[str, Any]) -> list[str]:
    kind = str(rule.get("kind") or "").strip().lower()
    if not kind or kind == "manual_fundamental":
        return []
    ltp = _safe_float(tech.get("ltp"))
    vol_r = _safe_float(tech.get("vol_ratio_20d"))
    raw_min = rule.get("min_vol_ratio")
    min_vr = _safe_float(raw_min)
    if raw_min not in (None, "") and min_vr is None:
        return []
    vol_active = min_vr is not None and min_vr > 0.0
    vol_ok = True if not vol_active else (vol_r is not None and vol_r >= min_vr)
    suffix = f" (vol {vol_r:.2f}x)" if vol_active and vol_r is not None else ""

    if kind == "price_above":
        val = _safe_float(rule.get("value"))
        if val is not None and ltp is not None and ltp >= val and vol_ok:
            return [f"LTP {ltp:.2f} >= {val:.2f}{suffix}"]
        return []
    if kind == "price_below":
        val = _safe_float(rule.get("value"))
        if val is not None and ltp is not None and ltp <= val and vol_ok:
            return [f"LTP {ltp:.2f} <= {val:.2f}"]
        return []
    if kind == "dma_reclaim":
        try:
            dma_n = int(rule.get("dma") or 50)
        except (TypeError, ValueError):
            dma_n = 50
        if dma_n not in (20, 50, 200):
            dma_n = 50
        dma_key = "dma_20" if dma_n == 20 else ("dma_200" if dma_n == 200 else "dma_50")
        dma_val = _safe_float(tech.get(dma_key))
        if dma_val is not None and ltp is not None and ltp > dma_val and vol_ok:
            return [f"LTP {ltp:.2f} reclaimed {dma_n} DMA {dma_val:.2f}{suffix}"]
        return []
    if kind == "rsi_above":
        val = _safe_float(rule.get("value"))
        rsi = _safe_float(tech.get("rsi_14"))
        if val is not None and rsi is not None and rsi >= val and vol_ok:
            return [f"RSI {rsi:.1f} >= {val:.1f}{suffix}"]
        return []
    if kind == "rsi_below":
        val = _safe_float(rule.get("value"))
        rsi = _safe_float(tech.get("rsi_14"))
        if val is not None and rsi is not None and rsi <= val and vol_ok:
            return [f"RSI {rsi:.1f} <= {val:.1f}{suffix}"]
        return []
    if kind == "macd_positive":
        macd = _safe_float(tech.get("macd"))
        sig = _safe_float(tech.get("macd_signal"))
        if macd is not None and (macd > 0.0 or (sig is not None and macd > sig)) and vol_ok:
            return [f"MACD positive ({macd:.2f}){suffix}"]
        return []
    if kind == "vol_ratio_above":
        val = _safe_float(rule.get("value"))
        if val is not None and vol_r is not None and vol_r >= val and vol_ok:
            return [f"Volume {vol_r:.2f}x >= {val:.2f}x"]
        return []
    if kind == "rs_1m_positive":
        rs1 = _safe_float(tech.get("rs_vs_nifty_1m") if tech.get("rs_vs_nifty_1m") is not None else tech.get("rs_1m_pct"))
        if rs1 is not None and rs1 >= 0.0 and vol_ok:
            return [f"RS1M vs NIFTY {rs1:+.1f}% >= 0%"]
        return []
    return []


def check_radar_price_triggers(
    radar_entries: list[dict[str, Any]],
    technicals_by_ticker: dict[str, dict[str, Any]],
    *,
    errors_out: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Deterministically detect which AI_Research_Radar revisit triggers fired today.

    Prefers structured `trigger_rule` / `trigger_rule_json` when present so Unicode
    dashes or prose labels like '50-day MA' are never misparsed as price levels.
    """
    fired: list[dict[str, Any]] = []
    for entry in radar_entries:
        ticker = str(entry.get("ticker", "")).strip().upper()
        try:
            trigger = str(entry.get("revisit_trigger", "")).strip()
            tech = technicals_by_ticker.get(ticker)
            if not ticker or not trigger or not tech or tech.get("status") != "ok":
                continue

            rule = _parse_radar_rule(entry)
            if rule is not None:
                reasons = _eval_structured_radar_rule(rule, tech)
                if reasons:
                    fired.append({"ticker": ticker, "trigger": trigger, "reasons": reasons})
                continue

            # Legacy prose fallback: normalize Unicode hyphens/dashes (e.g. '50\u2011day MA')
            low = re.sub(r"[\u2010-\u2015\u2212]", "-", trigger.lower())
            ltp = _safe_float(tech.get("ltp"))
            rsi_14 = _safe_float(tech.get("rsi_14"))
            dma_50 = _safe_float(tech.get("dma_50"))
            dma_200 = _safe_float(tech.get("dma_200"))
            vol_r = _safe_float(tech.get("vol_ratio_20d"))
            reasons: list[str] = []
            min_vol_req = _legacy_volume_requirement(low)
            vol_ok = True if min_vol_req is None else (vol_r is not None and vol_r >= min_vol_req)

            if re.search(r"\b50\s*-?\s*(?:day\s*)?(?:dma|ma|sma|ema)\b", low) and dma_50 is not None and ltp is not None:
                if any(k in low for k in ("above", "reclaim", "cross", "close over")) and ltp > dma_50 and vol_ok:
                    reasons.append(f"LTP {ltp:.2f} reclaimed 50 DMA {dma_50:.2f}")
            if re.search(r"\b200\s*-?\s*(?:day\s*)?(?:dma|ma|sma|ema)\b", low) and dma_200 is not None and ltp is not None:
                if any(k in low for k in ("above", "reclaim", "cross")) and ltp > dma_200 and vol_ok:
                    reasons.append(f"LTP {ltp:.2f} above 200 DMA {dma_200:.2f}")
            if "rsi" in low and rsi_14 is not None:
                m_above = re.search(r"rsi\s*(?:turns?\s*)?(?:above|over|>|>=)\s*(\d{1,2}(?:\.\d+)?)", low)
                if m_above and rsi_14 >= float(m_above.group(1)) and vol_ok:
                    reasons.append(f"RSI {rsi_14:.1f} >= {m_above.group(1)}")
                m_below = re.search(r"rsi\s*(?:(?:falls?|drops?)\s+)?(?:below|under|<|<=)\s*(\d{1,2}(?:\.\d+)?)", low)
                if m_below and rsi_14 <= float(m_below.group(1)) and vol_ok:
                    reasons.append(f"RSI {rsi_14:.1f} <= {m_below.group(1)}")
            if ltp is not None and vol_ok:
                # Skip non-price triggers (DMA/MA labels, volume multiples, percentages, fundamental ratios)
                has_non_price_unit = bool(
                    re.search(r"\b(?:dma|sma|ema|ma|rsi|volume|vol|pe|roe|roce|macd|pat|rev|eps)\b", low)
                    or re.search(r"\b\d+\s*-\s*day\b", low)
                )
                m_above = re.search(r"(?:above|over|>|>=)\s*₹?\s*(\d[\d,]*(?:\.\d+)?)(?!\s*(?:x|%))", low)
                m_below = re.search(r"(?:below|under|<|<=)\s*₹?\s*(\d[\d,]*(?:\.\d+)?)(?!\s*(?:x|%))", low)
                if m_above and not has_non_price_unit:
                    lvl = _safe_float(m_above.group(1).replace(",", ""))
                    if lvl is not None and ltp >= lvl:
                        reasons.append(f"LTP {ltp:.2f} >= {lvl:.2f}")
                if m_below and not has_non_price_unit:
                    lvl = _safe_float(m_below.group(1).replace(",", ""))
                    if lvl is not None and ltp <= lvl:
                        reasons.append(f"LTP {ltp:.2f} <= {lvl:.2f}")

            if reasons:
                fired.append({"ticker": ticker, "trigger": trigger, "reasons": reasons})
        except Exception as exc:
            if errors_out is not None:
                errors_out.append(f"{ticker or '<unknown>'}: {type(exc).__name__}")
            continue
    return fired


TTL_SESSION_MARKER_SEC = 365 * 24 * 60 * 60  # 1 year


def check_market_session_changed(
    scope: str = "scan",
    *,
    cache: TTLCache | None = None,
    candle_fetcher: Callable[[], tuple[list[dict[str, Any]], str]] | None = None,
) -> dict[str, Any]:
    """Holiday-free session gate: compares latest live NIFTY 50 bar date vs last processed date.

    Fail-open on Upstox errors (`changed=None`) so expired tokens never silently skip forever.
    """
    c = cache if cache is not None else TTLCache()
    key = f"meta:last_market_bar:{scope}"
    prev_raw = c.get(key)
    last_seen = str((prev_raw or {}).get("bar_date") or "").strip()[:10] if isinstance(prev_raw, dict) else ""

    if candle_fetcher is not None:
        candles, st = candle_fetcher()
    else:
        candles, st = fetch_daily_candles(NIFTY50_KEY, days=14, cache=None)

    if st != "ok" or not candles:
        return {
            "changed": None,
            "status": "unavailable",
            "latest_bar_date": "",
            "last_seen_bar_date": last_seen,
            "latest_close": None,
            "reason": f"NIFTY50 bar check unavailable (status={st}); proceeding fail-open.",
        }

    latest = candles[-1]
    latest_date = str(latest.get("date") or "")[:10]
    latest_close = latest.get("close")

    if not latest_date:
        return {
            "changed": None,
            "status": "unavailable",
            "latest_bar_date": "",
            "last_seen_bar_date": last_seen,
            "latest_close": None,
            "reason": "Latest NIFTY50 candle missing date; proceeding fail-open.",
        }

    if last_seen and latest_date <= last_seen:
        return {
            "changed": False,
            "status": "holiday_or_unchanged",
            "latest_bar_date": latest_date,
            "last_seen_bar_date": last_seen,
            "latest_close": latest_close,
            "reason": f"Holiday/no new trading session (latest NIFTY50 bar {latest_date} <= last seen {last_seen}).",
        }

    return {
        "changed": True,
        "status": "new_session",
        "latest_bar_date": latest_date,
        "last_seen_bar_date": last_seen,
        "latest_close": latest_close,
        "reason": f"New trading session detected (latest NIFTY50 bar {latest_date} > last seen '{last_seen or 'none'}').",
    }


def mark_market_session_seen(
    scope: str,
    bar_date: str,
    *,
    close: float | None = None,
    cache: TTLCache | None = None,
) -> None:
    """Persist the latest completed market session bar date after a successful run."""
    dt = str(bar_date or "").strip()[:10]
    if not dt:
        return
    c = cache if cache is not None else TTLCache()
    c.set(
        f"meta:last_market_bar:{scope}",
        {"bar_date": dt, "close": close, "marked_at": datetime.now().isoformat(timespec="seconds")},
        ttl_sec=TTL_SESSION_MARKER_SEC,
    )
