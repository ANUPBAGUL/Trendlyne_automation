"""Live-verified read-only SWOT, Checklist & Concall mirror (Track B, 24h/7d TTL).

URLs verified live in logged-in Trendlyne Chrome (2026-12-28):
  - Equity overview  : /equity/{id}/{TICKER}/{slug}/  -> inline SWOT (S/W/O/T) + Checklist (Pos/Neg/Pass%)
  - Checklist detail : /equity/investment/checklist/{id}/{TICKER}/{slug}/trendlyne-checklist/
  - SWOT detail      : /equity/swot-buy-or-sell/{id}/{TICKER}/{slug}/{strengths|weakness|opportunity|threats}/
  - Concalls list    : /conference-calls/{id}/{TICKER}/{slug}/

Strictly read-only, single temp CDP tab, HTTP>=400 / auth fail-fast, TTL cached.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

import tools
from tl_tools.core.cache import TTLCache

TTL_SWOT_CHECKLIST_SEC = 24 * 3600
TTL_CONCALLS_SEC = 7 * 24 * 3600

_EQUITY_URL_RE = re.compile(r"/equity/(\d+)/([^/]+)/([^/?#]+)", re.I)
_CHK_RE = re.compile(
    r"(\d+)\s*Positive\s+(\d+)\s*Negative\s+(\d+(?:\.\d+)?)\s*%\s*Pass",
    re.I,
)
_SWOT_LINK_RE = re.compile(r"/swot-buy-or-sell/\d+/[^/]+/[^/]+/(strengths|weakness|opportunity|threats)/", re.I)
_SWOT_COUNT_RE = re.compile(r"\b(\d+)\s*([SWOT])\b")
_CONCALL_DATE_RE = re.compile(r"\b(\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{4})\b", re.I)


def derive_swot_concall_urls(equity_url: str) -> dict[str, str]:
    """Derive live-verified Checklist, SWOT, and Concall URLs from `/equity/<id>/<TICKER>/<slug>/`."""
    m = _EQUITY_URL_RE.search(equity_url or "")
    if not m:
        raise ValueError(f"Not a valid Trendlyne equity URL: {equity_url!r}")
    stock_id, ticker, slug = m.group(1), m.group(2).upper(), m.group(3)
    base = "https://trendlyne.com"
    return {
        "ticker": ticker,
        "overview": f"{base}/equity/{stock_id}/{ticker}/{slug}/",
        "checklist": f"{base}/equity/investment/checklist/{stock_id}/{ticker}/{slug}/trendlyne-checklist/",
        "swot_strengths": f"{base}/equity/swot-buy-or-sell/{stock_id}/{ticker}/{slug}/strengths/",
        "swot_weakness": f"{base}/equity/swot-buy-or-sell/{stock_id}/{ticker}/{slug}/weakness/",
        "swot_opportunity": f"{base}/equity/swot-buy-or-sell/{stock_id}/{ticker}/{slug}/opportunity/",
        "swot_threats": f"{base}/equity/swot-buy-or-sell/{stock_id}/{ticker}/{slug}/threats/",
        "concalls": f"{base}/conference-calls/{stock_id}/{ticker}/{slug}/",
    }


def parse_checklist_from_text(text: str) -> dict[str, Any]:
    """Parse Trendlyne Checklist Positive/Negative/Pass% from equity overview or checklist text."""
    m = _CHK_RE.search(str(text or ""))
    if not m:
        return {}
    pos = int(m.group(1))
    neg = int(m.group(2))
    pct = float(m.group(3))
    rank = "high" if pct >= 65.0 else "medium" if pct >= 40.0 else "low"
    return {
        "checklist_positive": pos,
        "checklist_negative": neg,
        "checklist_pass_pct": pct,
        "checklist_rank": rank,
    }


def parse_swot_counts_from_links(links: list[dict[str, str]]) -> dict[str, int]:
    """Parse exact S/W/O/T counts from live Trendlyne SWOT tab links (e.g. '14S', '12W', '1O', '0T')."""
    out: dict[str, int] = {}
    key_map = {
        "strengths": "strengths",
        "weakness": "weaknesses",
        "opportunity": "opportunities",
        "threats": "threats",
    }
    for link in links or []:
        href = str(link.get("href") or "")
        txt = str(link.get("txt") or "").strip()
        m_href = _SWOT_LINK_RE.search(href)
        if not m_href:
            continue
        bucket = key_map.get(m_href.group(1).lower())
        m_cnt = _SWOT_COUNT_RE.search(txt) or re.search(r"(\d+)", txt)
        if bucket and m_cnt:
            out[bucket] = int(m_cnt.group(1))
    return out


def parse_concall_items_from_links(links: list[dict[str, str]], max_items: int = 6) -> list[dict[str, str]]:
    """Extract recent earnings-call items (title, date, href) from the concalls tab."""
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for link in links or []:
        href = str(link.get("href") or "").strip()
        txt = re.sub(r"\s+", " ", str(link.get("txt") or "").strip())
        if not href or not txt or len(txt) < 8:
            continue
        if not re.search(r"conference-call|transcript|earnings-call|analyst-call|pdf", href + " " + txt, re.I):
            continue
        if href in seen:
            continue
        seen.add(href)
        m_dt = _CONCALL_DATE_RE.search(txt)
        out.append({
            "title": txt[:140],
            "date": m_dt.group(1) if m_dt else "",
            "href": href,
        })
        if len(out) >= max_items:
            break
    return out


def fetch_swot_checklist(
    equity_url: str,
    *,
    force_refresh: bool = False,
    cache: TTLCache | None = None,
    timeout_ms: int = 22000,
) -> dict[str, Any]:
    """Fetch SWOT counts + Checklist score in 1 single read-only page load (24h TTL)."""
    urls = derive_swot_concall_urls(equity_url)
    tk = urls["ticker"]
    c = cache if cache is not None else TTLCache()
    ckey = f"swot_checklist:{tk}"
    if not force_refresh:
        cached = c.get(ckey)
        if cached:
            try:
                data = json.loads(cached) if isinstance(cached, str) else cached
                if isinstance(data, dict) and data.get("status") == "ok":
                    data["cache_hit"] = True
                    return data
            except Exception:
                pass
    try:
        with tools.open_trendlyne_page() as page:
            resp = page.goto(urls["overview"], wait_until="domcontentloaded", timeout=timeout_ms)
            tools._check_auth_or_challenge(page)
            tools._polite_pause(1.0, 1.8)
            status_code = resp.status if resp is not None else 200
            if status_code >= 400:
                return {"status": "error", "ticker": tk, "url": page.url, "note": f"HTTP {status_code}"}
            body_text = page.inner_text("body")
            links = page.evaluate(
                """() => Array.from(document.querySelectorAll('a[href*="swot-buy-or-sell"]'))
                    .map(a => ({txt: (a.innerText || '').trim(), href: a.getAttribute('href') || ''}))"""
            )
            swot = parse_swot_counts_from_links(links or [])
            chk = parse_checklist_from_text(body_text)
            payload: dict[str, Any] = {
                "status": "ok" if (swot or chk) else "empty",
                "ticker": tk,
                "url": page.url,
                "captured_at": datetime.now().isoformat(timespec="seconds"),
                **swot,
                **chk,
                "cache_hit": False,
            }
            if payload["status"] == "ok":
                c.set(ckey, payload, TTL_SWOT_CHECKLIST_SEC)
            return payload
    except Exception as exc:
        msg = str(exc)
        st = "auth_required" if "auth" in msg.lower() or "login" in msg.lower() else "error"
        return {"status": st, "ticker": tk, "url": urls["overview"], "note": msg[:220]}


def fetch_concall_list(
    equity_url: str,
    *,
    force_refresh: bool = False,
    cache: TTLCache | None = None,
    timeout_ms: int = 22000,
) -> dict[str, Any]:
    """Fetch recent earnings-call transcript/link entries for a stock (7d TTL, read-only)."""
    urls = derive_swot_concall_urls(equity_url)
    tk = urls["ticker"]
    c = cache if cache is not None else TTLCache()
    ckey = f"concalls:{tk}"
    if not force_refresh:
        cached = c.get(ckey)
        if cached:
            try:
                data = json.loads(cached) if isinstance(cached, str) else cached
                if isinstance(data, dict) and data.get("status") == "ok":
                    data["cache_hit"] = True
                    return data
            except Exception:
                pass
    try:
        with tools.open_trendlyne_page() as page:
            resp = page.goto(urls["concalls"], wait_until="domcontentloaded", timeout=timeout_ms)
            tools._check_auth_or_challenge(page)
            tools._polite_pause(1.0, 1.8)
            status_code = resp.status if resp is not None else 200
            if status_code >= 400:
                return {"status": "error", "ticker": tk, "url": page.url, "items": [], "note": f"HTTP {status_code}"}
            links = page.evaluate(
                """() => Array.from(document.querySelectorAll('main a[href], table a[href], .card a[href]'))
                    .map(a => ({txt: (a.innerText || '').trim(), href: a.getAttribute('href') || ''}))
                    .slice(0, 120)"""
            )
            items = parse_concall_items_from_links(links or [])
            payload: dict[str, Any] = {
                "status": "ok" if items else "empty",
                "ticker": tk,
                "url": page.url,
                "captured_at": datetime.now().isoformat(timespec="seconds"),
                "items": items,
                "cache_hit": False,
            }
            if items:
                c.set(ckey, payload, TTL_CONCALLS_SEC)
            return payload
    except Exception as exc:
        msg = str(exc)
        st = "auth_required" if "auth" in msg.lower() or "login" in msg.lower() else "error"
        return {"status": st, "ticker": tk, "url": urls["concalls"], "items": [], "note": msg[:220]}
