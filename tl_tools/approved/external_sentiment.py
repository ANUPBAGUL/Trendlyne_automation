"""Strictly READ-ONLY external macro sentiment feeds (0 Trendlyne pages, 1h TTL cache).

Live-verified public JSON endpoints (2026-12-23, zero auth, zero paywall/CAPTCHA):
- Tickertape MMI (India NSE/BSE 0-100 Mood): https://api.tickertape.in/mmi/now
- CNN Fear & Greed (US macro tie-breaker):   https://production.dataviz.cnn.io/index/fearandgreed/graphdata

Gracefully degrades on HTTP/network errors or anti-bot responses (zero bypass).
"""

from __future__ import annotations

from typing import Any, Callable

import requests

from tl_tools.core.cache import TTLCache
from tl_tools.core.net import http_get_with_retry

TICKERTAPE_MMI_URL = "https://api.tickertape.in/mmi/now"
CNN_FEAR_GREED_URL = "https://production.dataviz.cnn.io/index/fearandgreed/graphdata"
TTL_SENTIMENT_SEC = 60 * 60  # 1 hour

_DEFAULT_HEADERS = {
    "Accept": "application/json",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
}


def classify_mmi_zone(value: float) -> str:
    if value < 30.0:
        return "EXTREME_FEAR"
    if value < 50.0:
        return "FEAR"
    if value < 70.0:
        return "GREED"
    return "EXTREME_GREED"


def _round_opt(val: Any, digits: int = 2) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        return round(float(val), digits)
    except (TypeError, ValueError):
        return None


def parse_tickertape_mmi(payload: dict[str, Any] | None) -> dict[str, Any]:
    """Parse Tickertape MMI JSON response into a compact dict (offline-testable)."""
    data = (payload or {}).get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        return {"source": "tickertape_mmi", "status": "empty"}
    val = _round_opt(data.get("indicator"), 2)
    if val is None:
        return {"source": "tickertape_mmi", "status": "empty"}

    last_day = data.get("lastDay") if isinstance(data.get("lastDay"), dict) else {}
    last_week = data.get("lastWeek") if isinstance(data.get("lastWeek"), dict) else {}
    out: dict[str, Any] = {
        "source": "tickertape_mmi",
        "status": "ok",
        "value": val,
        "zone": classify_mmi_zone(val),
        "date": str(data.get("date") or "")[:19],
    }
    prev_day = _round_opt(last_day.get("indicator"), 2)
    prev_week = _round_opt(last_week.get("indicator"), 2)
    if prev_day is not None:
        out["prev_day"] = prev_day
    if prev_week is not None:
        out["prev_week"] = prev_week
    trin = _round_opt(data.get("trin"), 2)
    if trin is not None:
        out["trin"] = trin
    return out


def parse_cnn_fear_greed(payload: dict[str, Any] | None) -> dict[str, Any]:
    """Parse CNN Fear & Greed JSON response into a compact dict (offline-testable)."""
    fg = (payload or {}).get("fear_and_greed") if isinstance(payload, dict) else None
    if not isinstance(fg, dict):
        return {"source": "cnn_fear_greed", "status": "empty"}
    score = _round_opt(fg.get("score"), 2)
    if score is None:
        return {"source": "cnn_fear_greed", "status": "empty"}

    out: dict[str, Any] = {
        "source": "cnn_fear_greed",
        "status": "ok",
        "score": score,
        "rating": str(fg.get("rating") or "").strip().lower(),
        "timestamp": str(fg.get("timestamp") or "")[:19],
    }
    for src_key, dst_key in (
        ("previous_close", "prev_close"),
        ("previous_1_week", "prev_1w"),
        ("previous_1_month", "prev_1m"),
    ):
        num = _round_opt(fg.get(src_key), 2)
        if num is not None:
            out[dst_key] = num
    return out


def _fetch_json_cached(
    url: str,
    cache_key: str,
    parser: Callable[[dict[str, Any] | None], dict[str, Any]],
    *,
    headers: dict[str, str] | None = None,
    cache: TTLCache | None = None,
    force_refresh: bool = False,
    http_get: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    if cache is not None and not force_refresh:
        cached = cache.get(cache_key)
        if isinstance(cached, dict):
            out = dict(cached)
            out["cache_hit"] = True
            return out

    getter = http_get or requests.get
    try:
        resp = http_get_with_retry(
            url,
            getter=getter,
            retries=1,
            backoff_sec=0.4,
            headers={**_DEFAULT_HEADERS, **(headers or {})},
            timeout=12,
        )
        code = int(getattr(resp, "status_code", 0))
        if code != 200:
            return {"status": f"http_{code}", "cache_hit": False}
        data = parser(resp.json())
        data["cache_hit"] = False
        if cache is not None and data.get("status") == "ok":
            cache.set(cache_key, data, ttl_sec=TTL_SENTIMENT_SEC)
        return data
    except Exception as exc:
        return {"status": f"error_{type(exc).__name__}", "cache_hit": False}


def fetch_tickertape_mmi(
    *,
    cache: TTLCache | None = None,
    force_refresh: bool = False,
    http_get: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    return _fetch_json_cached(
        TICKERTAPE_MMI_URL,
        "ext_sentiment:tickertape_mmi",
        parse_tickertape_mmi,
        cache=cache,
        force_refresh=force_refresh,
        http_get=http_get,
    )


def fetch_cnn_fear_greed(
    *,
    cache: TTLCache | None = None,
    force_refresh: bool = False,
    http_get: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    return _fetch_json_cached(
        CNN_FEAR_GREED_URL,
        "ext_sentiment:cnn_fear_greed",
        parse_cnn_fear_greed,
        headers={"Referer": "https://www.cnn.com/markets/fear-and-greed"},
        cache=cache,
        force_refresh=force_refresh,
        http_get=http_get,
    )


def fetch_external_sentiment(
    *,
    cache: TTLCache | None = None,
    force_refresh: bool = False,
    http_get: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Fetch both Tickertape MMI (India) and CNN Fear & Greed (US macro) read-only."""
    mmi = fetch_tickertape_mmi(cache=cache, force_refresh=force_refresh, http_get=http_get)
    cnn = fetch_cnn_fear_greed(cache=cache, force_refresh=force_refresh, http_get=http_get)
    ok_any = mmi.get("status") == "ok" or cnn.get("status") == "ok"
    return {
        "status": "ok" if ok_any else "unavailable",
        "tickertape_mmi": mmi if mmi.get("status") == "ok" else {},
        "cnn_fear_greed": cnn if cnn.get("status") == "ok" else {},
        "cache_hit": bool(mmi.get("cache_hit") and cnn.get("cache_hit")),
    }
