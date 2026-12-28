"""Strictly read-only NSE Corporate Actions feed (24h TTL, verified live JSON endpoint).

Public GET: https://www.nseindia.in/api/corporates-corporateActions?index=equities&from_date=DD-MM-YYYY&to_date=DD-MM-YYYY
Zero Trendlyne pages, zero auth bypass. Used to verify (or fail-closed flag) large
Upstox daily-candle price discontinuities against official split/bonus/rights ex-dates.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any, Callable

import requests

from tl_tools.core import corp_actions
from tl_tools.core.cache import TTLCache
from tl_tools.core.net import http_get_with_retry

NSE_CORP_ACTIONS_PAGE = "https://www.nseindia.in/companies-listing/corporate-filings-actions"
NSE_CORP_ACTIONS_API = "https://www.nseindia.in/api/corporates-corporateActions"
TTL_CORP_ACTIONS_SEC = 24 * 60 * 60  # 24 hours


def _fmt_nse_date(d: date) -> str:
    return d.strftime("%d-%m-%Y")


def fetch_corporate_actions(
    from_date: str,
    to_date: str,
    *,
    cache: TTLCache | None = None,
    force_refresh: bool = False,
    ttl_sec: float = TTL_CORP_ACTIONS_SEC,
    http_get: Callable[..., Any] | None = None,
    http_session: Any | None = None,
    timeout: float = 12.0,
) -> dict[str, Any]:
    """Fetch NSE corporate actions for YYYY-MM-DD range (or DD-MM-YYYY already formatted)."""
    def _norm(ds: str) -> str:
        if "-" in ds and len(ds) == 10 and ds[2] == "-":
            return ds
        try:
            return _fmt_nse_date(datetime.strptime(str(ds)[:10], "%Y-%m-%d").date())
        except ValueError:
            return str(ds)

    f_nse, t_nse = _norm(from_date), _norm(to_date)
    store = cache if cache is not None else TTLCache()
    cache_key = f"nse:corp_actions:{f_nse}:{t_nse}"
    if not force_refresh:
        cached = store.get(cache_key)
        if cached is not None:
            out = dict(cached)
            out["cache_hit"] = True
            return out

    url = f"{NSE_CORP_ACTIONS_API}?index=equities&from_date={f_nse}&to_date={t_nse}"
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json, text/plain, */*",
        "Referer": NSE_CORP_ACTIONS_PAGE,
    }
    try:
        sess = http_session if http_session is not None else requests.Session()
        getter = http_get if http_get is not None else sess.get
        if http_get is None:
            try:
                http_get_with_retry(
                    NSE_CORP_ACTIONS_PAGE, getter=sess.get, retries=1, backoff_sec=0.5, headers=headers, timeout=timeout
                )
            except Exception:
                pass
        resp = http_get_with_retry(url, getter=getter, retries=1, backoff_sec=0.5, headers=headers, timeout=timeout)
        status_code = int(getattr(resp, "status_code", 0) or 0)
        if status_code != 200:
            return {
                "source": "nse_corporate_actions",
                "source_url": NSE_CORP_ACTIONS_API,
                "status": "unavailable",
                "reason": f"http_{status_code}",
                "events": [],
                "count": 0,
                "cache_hit": False,
            }
        raw = resp.json()
        if not isinstance(raw, list):
            return {
                "source": "nse_corporate_actions",
                "source_url": NSE_CORP_ACTIONS_API,
                "status": "unavailable",
                "reason": "unexpected_payload",
                "events": [],
                "count": 0,
                "cache_hit": False,
            }
    except Exception as exc:
        return {
            "source": "nse_corporate_actions",
            "source_url": NSE_CORP_ACTIONS_API,
            "status": "unavailable",
            "reason": type(exc).__name__,
            "events": [],
            "count": 0,
            "cache_hit": False,
        }

    events = corp_actions.parse_nse_corporate_actions(raw)
    payload = {
        "source": "nse_corporate_actions",
        "source_url": NSE_CORP_ACTIONS_API,
        "status": "ok" if events else "empty",
        "captured_at": datetime.now().isoformat(timespec="seconds"),
        "from_date": f_nse,
        "to_date": t_nse,
        "count": len(events),
        "events": events,
        "cache_hit": False,
    }
    store.set(cache_key, payload, ttl_sec=ttl_sec)
    return payload


def verify_technical_corp_action(
    tech: dict[str, Any],
    ticker: str,
    *,
    cache: TTLCache | None = None,
    http_get: Callable[..., Any] | None = None,
    window_days: int = 45,
    event_window_days: int = 5,
) -> dict[str, Any]:
    """Verify a suspect price discontinuity in `upstox_tech` against NSE actions.

    Fail-closed: if feed unavailable, the original suspect flag remains. If feed is
    available but no matching action is found, suspect remains True with honest
    `corp_action_status='UNVERIFIED_MARKET_MOVE'`. Verified corporate actions keep
    levels suspended (raw OHLCV is unadjusted) but are clearly labeled VERIFIED.
    """
    if not isinstance(tech, dict) or not tech.get("corp_action_suspect"):
        return tech
    out = dict(tech)
    jump_date = str(tech.get("corp_action_date") or "")[:10]
    jump_pct = float(tech.get("corp_action_jump_pct") or 0.0)
    try:
        jd = datetime.strptime(jump_date, "%Y-%m-%d").date()
    except ValueError:
        out["corp_action_status"] = "INVALID_DATE"
        out["corp_action_verified"] = False
        return out
    frm = (jd - timedelta(days=window_days)).isoformat()
    to = (jd + timedelta(days=window_days)).isoformat()
    feed = fetch_corporate_actions(frm, to, cache=cache, http_get=http_get)
    if feed.get("status") not in ("ok", "empty"):
        out["corp_action_status"] = "UNAVAILABLE"
        out["corp_action_verified"] = False
        out["corp_action_source"] = "NSE_CORPORATE_ACTIONS_UNAVAILABLE"
        return out
    match = corp_actions.match_corp_action_to_jump(
        ticker, jump_date, jump_pct, feed.get("events") or [], window_days=event_window_days
    )
    ev = match.get("matched_event") or {}
    out["corp_action_status"] = match["status"]
    out["corp_action_verified"] = bool(match["verified"])
    out["corp_action_source"] = str(ev.get("source") or "NSE_CORPORATE_ACTIONS")
    out["corp_action_reasons"] = list(match.get("reasons") or [])
    if match["verified"]:
        out["corp_action_type"] = str(ev.get("type") or "")
        out["corp_action_ratio"] = str(ev.get("ratio") or "")
        out["corp_action_ex_date"] = str(ev.get("ex_date") or "")
        old_summary = str(out.get("technicals_summary") or "")
        verified_line = (
            f"CORP_ACTION_VERIFIED ({ev.get('type')} {ev.get('ratio') or ''} ex {ev.get('ex_date')}; "
            f"raw OHLCV unadjusted; levels suspended)"
        )
        if old_summary:
            parts = [p for p in old_summary.split(" | ") if not p.startswith("CORP_ACTION_SUSPECT")]
            parts.insert(0, verified_line)
            out["technicals_summary"] = " | ".join(parts)
        else:
            out["technicals_summary"] = verified_line
    elif match["status"] == "UNVERIFIED_MARKET_MOVE" or match["status"] == "UNVERIFIED":
        # Genuine large move or unmatched discontinuity: keep fail-closed suspect.
        out["corp_action_status"] = "UNVERIFIED_MARKET_MOVE"
        out["price_jump_pct"] = jump_pct
        out["price_jump_date"] = jump_date
    return out
