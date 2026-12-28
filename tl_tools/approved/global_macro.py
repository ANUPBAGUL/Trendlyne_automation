"""Strictly READ-ONLY Global Macro Cross-Asset fetcher (USD/INR, Brent, US10Y, DXY, Gold, S&P 500).

Uses public Yahoo Finance chart JSON endpoints (zero API keys, zero Trendlyne pages, 1h TTL cache).
Never raises on transient network failures — returns status='error'/'partial' honestly.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Callable

import requests

from tl_tools.core.cache import TTLCache
from tl_tools.core.net import http_get_with_retry

TTL_GLOBAL_MACRO_SEC = 60 * 60  # 1 hour
CACHE_KEY = "global_macro:latest"
_YAHOO_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=1mo&interval=1d"

MACRO_SYMBOLS: dict[str, str] = {
    "USDINR": "INR=X",
    "BRENT": "BZ=F",
    "US10Y": "^TNX",
    "DXY": "DX-Y.NYB",
    "GOLD": "GC=F",
    "SP500": "^GSPC",
}


def classify_macro_backdrop(assets: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Deterministically classify EM/India macro backdrop from real cross-asset values."""
    headwinds: list[str] = []
    tailwinds: list[str] = []

    us10y = assets.get("US10Y") or {}
    if us10y.get("price") is not None:
        lvl = float(us10y["price"])
        chg = us10y.get("chg_1m_pct")
        if lvl >= 4.75 or (chg is not None and float(chg) >= 3.0):
            headwinds.append(f"US10Y elevated ({lvl:.2f}%, 1M {float(chg or 0):+.1f}%)")
        elif lvl <= 4.0 and (chg is None or float(chg) <= 0.0):
            tailwinds.append(f"US10Y supportive ({lvl:.2f}%)")

    dxy = assets.get("DXY") or {}
    if dxy.get("chg_1m_pct") is not None:
        chg = float(dxy["chg_1m_pct"])
        if chg >= 1.5:
            headwinds.append(f"DXY strengthening ({float(dxy.get('price') or 0):.1f}, 1M {chg:+.1f}%)")
        elif chg <= -1.5:
            tailwinds.append(f"DXY softening ({float(dxy.get('price') or 0):.1f}, 1M {chg:+.1f}%)")

    brent = assets.get("BRENT") or {}
    if brent.get("price") is not None:
        lvl = float(brent["price"])
        chg = brent.get("chg_1m_pct")
        if lvl >= 95.0 or (chg is not None and float(chg) >= 8.0):
            headwinds.append(f"Brent crude spike (${lvl:.1f}, 1M {float(chg or 0):+.1f}%)")
        elif chg is not None and float(chg) <= -3.0:
            tailwinds.append(f"Brent easing (${lvl:.1f}, 1M {chg:+.1f}%)")

    usdinr = assets.get("USDINR") or {}
    if usdinr.get("chg_1m_pct") is not None:
        chg = float(usdinr["chg_1m_pct"])
        if chg >= 1.5:
            headwinds.append(f"INR weakening (USD/INR {float(usdinr.get('price') or 0):.2f}, 1M {chg:+.1f}%)")
        elif chg <= -1.0:
            tailwinds.append(f"INR firming (USD/INR {float(usdinr.get('price') or 0):.2f}, 1M {chg:+.1f}%)")

    score = len(tailwinds) - len(headwinds)
    if len(headwinds) >= 2 or score <= -2:
        stance = "HEADWIND"
    elif len(tailwinds) >= 2 or score >= 2:
        stance = "TAILWIND"
    else:
        stance = "NEUTRAL"

    return {
        "stance": stance,
        "score": score,
        "headwinds": headwinds,
        "tailwinds": tailwinds,
    }


def fetch_global_macro(
    *,
    cache: TTLCache | None = None,
    force_refresh: bool = False,
    http_get: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Fetch 6 global macro cross-assets via public Yahoo Finance JSON (0 Trendlyne pages)."""
    store = cache if cache is not None else TTLCache()
    if not force_refresh and http_get is None:
        cached = store.get(CACHE_KEY)
        if cached is not None:
            out = dict(cached)
            out["cache_hit"] = True
            return out

    getter = http_get or requests.get
    hdr = {"User-Agent": "Mozilla/5.0"}
    assets: dict[str, dict[str, Any]] = {}
    errors: list[str] = []

    for label, sym in MACRO_SYMBOLS.items():
        url = _YAHOO_CHART_URL.format(symbol=sym)
        try:
            resp = http_get_with_retry(
                url,
                getter=getter,
                retries=1,
                backoff_sec=0.4,
                headers=hdr,
                timeout=8,
            )
            if int(getattr(resp, "status_code", 0)) != 200:
                errors.append(f"{label}:http_{getattr(resp, 'status_code', 0)}")
                continue
            data = resp.json() or {}
            res_list = ((data.get("chart") or {}).get("result")) or []
            if not res_list:
                errors.append(f"{label}:empty")
                continue
            meta = res_list[0].get("meta") or {}
            px = meta.get("regularMarketPrice")
            prev = meta.get("chartPreviousClose")
            if px is None:
                errors.append(f"{label}:no_price")
                continue
            px_f = round(float(px), 2)
            chg_1m = round(((px_f - float(prev)) / float(prev)) * 100.0, 2) if (prev and float(prev) > 0) else None
            assets[label] = {"price": px_f, "chg_1m_pct": chg_1m}
        except Exception as exc:
            errors.append(f"{label}:{type(exc).__name__}")

    backdrop = classify_macro_backdrop(assets)
    status = "ok" if len(assets) >= 4 else ("partial" if assets else "error")
    payload: dict[str, Any] = {
        "source": "yahoo_public_macro",
        "status": status,
        "captured_at": datetime.now().isoformat(timespec="seconds"),
        "assets": assets,
        "backdrop": backdrop,
        "errors": errors,
        "cache_hit": False,
    }
    if assets and http_get is None:
        store.set(CACHE_KEY, payload, ttl_sec=TTL_GLOBAL_MACRO_SEC)
    return payload
