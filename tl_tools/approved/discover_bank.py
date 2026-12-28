"""Dynamic parameterized Trendlyne Discover Query Bank (Track B, read-only, 4h TTL).

Generalizes the 2 hardcoded queries in trendlyne_alpha.py into a clean reusable bank
supporting ticker-scoped and theme-scoped qualitative event discovery.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from typing import Any
from urllib.parse import quote

import tools
from tl_tools.approved.trendlyne_alpha import parse_discover_cards
from tl_tools.core.cache import TTLCache

DISCOVER_BASE_URL = "https://trendlyne.com/discover/"
TTL_DISCOVER_SEC = 4 * 3600

QUERY_TEMPLATES: dict[str, dict[str, str]] = {
    "governance_risk": {
        "polarity": "bearish",
        "query": (
            '"Resignation of Chief Financial Officer" OR "Resignation of Chief Executive Officer" '
            'OR "Resignation of Managing Director" OR "resignation of auditor" OR FDA "warning letter" '
            'OR "SEBI notice" OR "show cause notice"'
        ),
    },
    "order_capex_catalyst": {
        "polarity": "bullish",
        "query": '"order win" OR "bags order" OR "letter of award" OR "capacity expansion" OR "USFDA approval" OR "PLI"',
    },
    "guidance_margin_shift": {
        "polarity": "mixed",
        "query": '"guidance cut" OR "revised guidance" OR "margin pressure" OR "working capital" OR "price hike"',
    },
    "capital_allocation": {
        "polarity": "mixed",
        "query": '"qualified institutional placement" OR "QIP" OR "buyback" OR "demerger" OR "rights issue" OR "pledge"',
    },
}


def build_discover_url(
    template_key: str,
    *,
    ticker: str | None = None,
    custom_query: str | None = None,
    lookback_days: int = 7,
) -> str:
    """Build a verified read-only Trendlyne /discover/ URL (`search_phrase` param)."""
    if custom_query and custom_query.strip():
        base_q = custom_query.strip()[:220]
    else:
        tpl = QUERY_TEMPLATES.get(template_key)
        if not tpl:
            raise ValueError(f"Unknown discover template: {template_key!r}. Valid: {sorted(QUERY_TEMPLATES)}")
        base_q = tpl["query"]
    if ticker and str(ticker).strip():
        tk = re.sub(r"[^A-Za-z0-9&-]", "", str(ticker).strip().upper())
        q = f'"{tk}" AND ({base_q})'
    else:
        q = base_q
    end_d = date.today().isoformat()
    start_d = (date.today() - timedelta(days=max(1, int(lookback_days)))).isoformat()
    return f"{DISCOVER_BASE_URL}?start_date={start_d}&end_date={end_d}&search_phrase={quote(q)}&post_category=all"


def parse_discover_snippets(body_text: str, max_items: int = 8) -> list[str]:
    """Extract compact non-nav result lines from a rendered /discover/ page."""
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in (body_text or "").splitlines()]
    out: list[str] = []
    seen: set[str] = set()
    for ln in lines:
        if len(ln) < 35 or len(ln) > 260:
            continue
        if re.search(r"^(?:markets|screeners|superstars|portfolio|watchlist|subscribe|login|search)\b", ln, re.I):
            continue
        if re.search(
            r"cookie|privacy policy|terms of service|copyright|"
            r"trendlyne's powerful discover|discover:\s*search inside|"
            r"search inside corporate announcements|no results found|^showing\s+\d+-\d+\s+for\b",
            ln,
            re.I,
        ):
            continue
        key = ln.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(ln)
        if len(out) >= max_items:
            break
    return out


def fetch_discover_query(
    template_key: str,
    *,
    ticker: str | None = None,
    custom_query: str | None = None,
    lookback_days: int = 7,
    force_refresh: bool = False,
    cache: TTLCache | None = None,
    timeout_ms: int = 25000,
) -> dict[str, Any]:
    """Run one read-only Trendlyne /discover/ query with 4h TTL caching."""
    url = build_discover_url(template_key, ticker=ticker, custom_query=custom_query, lookback_days=lookback_days)
    tk_tag = (ticker or "ALL").strip().upper()
    ckey = f"discover_bank:{template_key}:{tk_tag}"
    c = cache if cache is not None else TTLCache()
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
            resp = page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            tools._polite_pause(1.8, 2.6)
            tools._check_auth_or_challenge(page)
            status_code = resp.status if resp is not None else 200
            if status_code >= 400:
                return {"status": "error", "template": template_key, "ticker": tk_tag, "url": page.url, "snippets": [], "note": f"HTTP {status_code}"}
            cards = page.evaluate("""() => {
                return Array.from(document.querySelectorAll('article, .post, .card, [class*="feed"], [class*="result"]'))
                    .map(el => (el.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 220))
                    .filter(s => s.length > 40)
                    .slice(0, 30);
            }""") or []
            polarity = (QUERY_TEMPLATES.get(template_key) or {}).get("polarity", "mixed")
            kind = "risk" if polarity == "bearish" else "catalyst"
            parsed_cards = parse_discover_cards(cards, kind=kind, max_items=10)
            snippets = [
                f"{pc.get('stock', '')}: {pc.get('headline') or pc.get('text', '')}".strip(": ")
                for pc in parsed_cards
                if (pc.get("headline") or pc.get("text"))
            ]
            if not snippets:
                snippets = parse_discover_snippets(page.inner_text("body"))
            payload: dict[str, Any] = {
                "status": "ok" if snippets else "empty",
                "template": template_key,
                "polarity": polarity,
                "ticker": tk_tag,
                "url": page.url,
                "captured_at": datetime.now().isoformat(timespec="seconds"),
                "items": parsed_cards,
                "snippets": snippets,
                "cache_hit": False,
            }
            if snippets:
                c.set(ckey, payload, TTL_DISCOVER_SEC)
            return payload
    except Exception as exc:
        msg = str(exc)
        st = "auth_required" if "auth" in msg.lower() or "login" in msg.lower() else "error"
        return {"status": st, "template": template_key, "ticker": tk_tag, "url": url, "snippets": [], "note": msg[:220]}
