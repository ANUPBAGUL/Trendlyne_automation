"""Strictly read-only NSE Upcoming Event Calendar (6h TTL cache, 0 Trendlyne pages).

Fetches official public upcoming board meetings / financial results dates from NSE so
agents flag imminent binary event risk (`BINARY_EVENT_NEAR` within <= 7 days).
Zero bypass: if NSE blocks/rate-limits or returns non-JSON, degrades cleanly to status='unavailable'.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

import requests

from tl_tools.core.cache import TTLCache
from tl_tools.core.net import http_get_with_retry

# NSE moved its public site to nseindia.in (the .com host 301-redirects there).
NSE_CALENDAR_PAGE = "https://www.nseindia.in/companies-listing/corporate-filings-event-calendar"
NSE_CALENDAR_API = "https://www.nseindia.in/api/event-calendar"
CACHE_KEY = "nse:upcoming_event_calendar"
TTL_CALENDAR_SEC = 6 * 60 * 60  # 6 hours

_BINARY_PURPOSE_RE = re.compile(
    r"(?:financial\s+result|quarterly\s+result|audited|unaudited|dividend|buyback|bonus|split|"
    r"fund\s*rais|preferential|rights\s+issue|qip|merger|demerger|amalgamation)",
    re.I,
)


def parse_nse_event_date(raw: str | None) -> date | None:
    """Parse NSE date strings like '25-Dec-2026' or '2026-12-25'."""
    s = str(raw or "").strip()
    if not s:
        return None
    for fmt in ("%d-%b-%Y", "%d-%B-%Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def is_binary_event_purpose(purpose: str | None, desc: str | None = None) -> bool:
    """Return True when a scheduled event typically carries gap/volatility risk."""
    blob = f"{purpose or ''} {desc or ''}"
    return bool(_BINARY_PURPOSE_RE.search(blob))


def normalize_nse_calendar_rows(rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Group raw NSE event-calendar dicts into `{TICKER: [{date, purpose, bm_desc, is_binary}]}`."""
    by_ticker: dict[str, list[dict[str, Any]]] = {}
    seen: set[tuple[str, str, str]] = set()
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        sym = str(r.get("symbol") or "").strip().upper()
        dt = parse_nse_event_date(r.get("date"))
        if not sym or dt is None:
            continue
        purpose = str(r.get("purpose") or "").strip()
        desc = re.sub(r"\s+", " ", str(r.get("bm_desc") or "")).strip()[:220]
        dt_iso = dt.isoformat()
        sig = (sym, dt_iso, purpose.lower())
        if sig in seen:
            continue
        seen.add(sig)
        by_ticker.setdefault(sym, []).append(
            {
                "date": dt_iso,
                "purpose": purpose or "Board Meeting",
                "bm_desc": desc,
                "is_binary": is_binary_event_purpose(purpose, desc),
            }
        )
    for sym in by_ticker:
        by_ticker[sym].sort(key=lambda e: e["date"])
    return by_ticker


def get_ticker_upcoming_events(
    ticker: str,
    calendar_payload: dict[str, Any] | None,
    *,
    max_days: int = 14,
    today: date | None = None,
) -> list[dict[str, Any]]:
    """Return upcoming events for `ticker` within `[0, max_days]` days with live `days_away`."""
    if not calendar_payload or not isinstance(calendar_payload, dict):
        return []
    mapping = calendar_payload.get("by_ticker") or {}
    if not isinstance(mapping, dict):
        return []
    ref = today or date.today()
    items = mapping.get(str(ticker or "").strip().upper()) or []
    out: list[dict[str, Any]] = []
    for ev in items:
        dt = parse_nse_event_date(ev.get("date"))
        if dt is None:
            continue
        delta = (dt - ref).days
        if 0 <= delta <= max_days:
            row = dict(ev)
            row["days_away"] = delta
            out.append(row)
    out.sort(key=lambda e: (e["days_away"], not e.get("is_binary", False)))
    return out


def fetch_upcoming_event_calendar(
    cache: TTLCache | None = None,
    *,
    force_refresh: bool = False,
    ttl_sec: float = TTL_CALENDAR_SEC,
    http_session: Any | None = None,
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Fetch upcoming NSE corporate event calendar (1 public GET per 6h, 0 Trendlyne pages)."""
    store = cache if cache is not None else TTLCache()
    if not force_refresh:
        cached = store.get(CACHE_KEY)
        if cached is not None:
            out = dict(cached)
            out["cache_hit"] = True
            return out

    sess = http_session if http_session is not None else requests.Session()
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json, text/plain, */*",
        "Referer": NSE_CALENDAR_PAGE,
    }
    try:
        http_get_with_retry(
            NSE_CALENDAR_PAGE,
            getter=sess.get,
            retries=1,
            backoff_sec=0.5,
            headers=headers,
            timeout=timeout,
        )
        resp = http_get_with_retry(
            NSE_CALENDAR_API,
            getter=sess.get,
            retries=1,
            backoff_sec=0.5,
            headers=headers,
            timeout=timeout,
        )
        status_code = int(getattr(resp, "status_code", 0) or 0)
        if status_code != 200:
            return {
                "source": "nse_event_calendar",
                "source_url": NSE_CALENDAR_API,
                "status": "unavailable",
                "reason": f"http_{status_code}",
                "count": 0,
                "by_ticker": {},
                "cache_hit": False,
            }
        raw = resp.json()
        if not isinstance(raw, list):
            return {
                "source": "nse_event_calendar",
                "source_url": NSE_CALENDAR_API,
                "status": "unavailable",
                "reason": "unexpected_payload",
                "count": 0,
                "by_ticker": {},
                "cache_hit": False,
            }
    except Exception as exc:
        return {
            "source": "nse_event_calendar",
            "source_url": NSE_CALENDAR_API,
            "status": "unavailable",
            "reason": type(exc).__name__,
            "count": 0,
            "by_ticker": {},
            "cache_hit": False,
        }

    by_ticker = normalize_nse_calendar_rows(raw)
    payload: dict[str, Any] = {
        "source": "nse_event_calendar",
        "source_url": NSE_CALENDAR_API,
        "status": "ok" if by_ticker else "empty",
        "captured_at": datetime.now().isoformat(timespec="seconds"),
        "count": len(by_ticker),
        "event_rows": sum(len(v) for v in by_ticker.values()),
        "by_ticker": by_ticker,
        "cache_hit": False,
    }
    if by_ticker:
        store.set(CACHE_KEY, payload, ttl_sec=ttl_sec)
    return payload
