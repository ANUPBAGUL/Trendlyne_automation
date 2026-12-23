"""Finalist-only read-only Trendlyne section readers with TTL caching.

Verified live on INFY (2026-12-23):
  - shareholding  : /equity/share-holding/<id>/<TICKER>/latest/<slug>/  (24h TTL)
  - financials    : /fundamentals/financials/<id>/<TICKER>/<slug>/       (7d TTL)
  - deals         : /equity/bulk-block-deals/<TICKER>/<id>/<slug>/       (12h TTL; skips intraday flips)
  - buy_sell_zone : /tools/buy-sell-zone/<id>/<TICKER>/<slug>/           (24h TTL)

Strictly read-only, single temp tab, polite pause, AuthRequiredError fail-fast.
"""

from __future__ import annotations

import json
import re
from typing import Any, Literal

import tools
from tl_tools.core.cache import TTLCache

SectionName = Literal["shareholding", "financials", "deals", "buy_sell_zone"]

TTL_BY_SECTION: dict[str, int] = {
    "shareholding": 24 * 3600,
    "financials": 7 * 24 * 3600,
    "deals": 12 * 3600,
    "buy_sell_zone": 24 * 3600,
}

_EQUITY_URL_RE = re.compile(r"/equity/(\d+)/([^/]+)/([^/?#]+)", re.I)


def derive_section_url(equity_url: str, section: SectionName) -> tuple[str, str]:
    """Derive a verified Trendlyne section URL from `/equity/<id>/<TICKER>/<slug>/`."""
    m = _EQUITY_URL_RE.search(equity_url or "")
    if not m:
        raise ValueError(f"Not a valid Trendlyne equity URL: {equity_url!r}")
    stock_id, ticker, slug = m.group(1), m.group(2).upper(), m.group(3)
    base = "https://trendlyne.com"
    if section == "shareholding":
        return ticker, f"{base}/equity/share-holding/{stock_id}/{ticker}/latest/{slug}/"
    if section == "financials":
        return ticker, f"{base}/fundamentals/financials/{stock_id}/{ticker}/{slug}/"
    if section == "deals":
        return ticker, f"{base}/equity/bulk-block-deals/{ticker}/{stock_id}/{slug}/"
    if section == "buy_sell_zone":
        return ticker, f"{base}/tools/buy-sell-zone/{stock_id}/{ticker}/{slug}/"
    raise ValueError(f"Unsupported section: {section!r}")


def _clean_lines(body_text: str) -> list[str]:
    return [re.sub(r"\s+", " ", ln).strip() for ln in (body_text or "").splitlines() if ln.strip()]


def parse_shareholding_text(body_text: str, *, max_chars: int = 1200) -> dict[str, Any]:
    """Extract compact promoter/FII/MF/institutional summary & QoQ change statements."""
    lines = _clean_lines(body_text)
    snapshot_pcts: dict[str, float] = {}
    changes: list[str] = []
    for ln in lines:
        low = ln.lower()
        for key, label in (("promoter", "promoter"), ("fii", "fii"), ("dii", "dii"), ("public", "public"), ("mutual fund", "mf")):
            m = re.match(rf"^{key}\s*:\s*(\d+(?:\.\d+)?)\s*%?$", low)
            if m and label not in snapshot_pcts:
                snapshot_pcts[label] = float(m.group(1))
        if (
            "shareholding pattern -" not in low
            and ("have increased holdings" in low or "have decreased holdings" in low or "investors decreased" in low or "investors increased" in low or "pledge" in low)
            and 25 <= len(ln) <= 160
            and ln not in changes
        ):
            changes.append(ln)
        if len(changes) >= 6:
            break

    out = {
        "section": "shareholding",
        "status": "ok" if (snapshot_pcts or changes) else "empty",
        "latest_pct": snapshot_pcts,
        "changes": changes,
        "summary": " | ".join(changes[:4]) if changes else str(snapshot_pcts),
    }
    if len(json.dumps(out, ensure_ascii=False)) > max_chars:
        out["changes"] = out["changes"][:3]
        out["summary"] = " | ".join(out["changes"])[:350]
    out["char_count"] = len(json.dumps(out, ensure_ascii=False))
    return out


def parse_financials_text(body_text: str, *, max_chars: int = 1200) -> dict[str, Any]:
    """Extract YoY quarterly & annual revenue/profit headline sentences from Financials."""
    lines = _clean_lines(body_text)
    highlights: list[str] = []
    for ln in lines:
        low = ln.lower()
        if (
            ("quarterly revenue" in low or "quarterly net profit" in low or "annual revenue" in low or "annual net profit" in low)
            and "growth of" in low
            and len(ln) <= 180
        ):
            if ln not in highlights:
                highlights.append(ln)
        if len(highlights) >= 6:
            break

    out = {
        "section": "financials",
        "status": "ok" if highlights else "empty",
        "highlights": highlights,
        "summary": " | ".join(highlights[:4]) if highlights else "No YoY highlight lines detected",
    }
    while len(json.dumps(out, ensure_ascii=False)) > max_chars and out["highlights"]:
        out["highlights"].pop()
        out["summary"] = " | ".join(out["highlights"])[:350]
    out["char_count"] = len(json.dumps(out, ensure_ascii=False))
    return out


def parse_bulk_deals_rows(table_rows: list[list[str]], *, max_items: int = 5, max_chars: int = 1200) -> dict[str, Any]:
    """Filter non-intraday bulk/block deals (`CLIENT | TYPE | ACTION | DATE | PRICE | QTY | INTRADAY | EXCH`)."""
    deals: list[dict[str, str]] = []
    for row in table_rows or []:
        if len(row) < 7:
            continue
        client, deal_type, action, dt, price, qty, intraday = (str(c or "").strip() for c in row[:7])
        exch = str(row[7]).strip() if len(row) > 7 else ""
        if not client or client.upper() == "CLIENT NAME":
            continue
        if intraday.lower() == "yes":
            continue
        deals.append({
            "client": client[:50],
            "type": deal_type,
            "action": action,
            "date": dt,
            "price": price,
            "qty": qty,
            "exchange": exch,
        })
        if len(deals) >= max_items:
            break

    summary = " | ".join(f"{d['date']} {d['action']} {d['qty']}@{d['price']} ({d['client']})" for d in deals[:3])
    out = {
        "section": "deals",
        "status": "ok" if deals else "empty",
        "deals": deals,
        "summary": summary or "No non-intraday bulk/block deals found",
    }
    while len(json.dumps(out, ensure_ascii=False)) > max_chars and out["deals"]:
        out["deals"].pop()
    out["char_count"] = len(json.dumps(out, ensure_ascii=False))
    return out


def parse_buy_sell_zone_text(body_text: str, *, max_chars: int = 1000) -> dict[str, Any]:
    """Extract current PE vs 5Y average PE, forward PE, and valuation verdict."""
    lines = _clean_lines(body_text)
    verdict = ""
    current_pe: float | None = None
    avg_5y_pe: float | None = None
    forward_pe: float | None = None

    for ln in lines:
        low = ln.lower()
        if not verdict and ("undervalued" in low or "overvalued" in low or "fairly valued" in low) and len(ln) <= 140:
            if not low.startswith("analyze "):
                verdict = ln
        if "current pe is" in low and "5 year pe average" in low:
            m_cur = re.search(r"current\s+pe\s+is\s+(\d+(?:\.\d+)?)", low)
            m_avg = re.search(r"5\s*year\s+pe\s+average\s+is\s+(\d+(?:\.\d+)?)", low)
            m_fwd = re.search(r"forward\s+pe[^0-9]{0,35}(\d+(?:\.\d+)?)", low)
            if m_cur:
                current_pe = float(m_cur.group(1))
            if m_avg:
                avg_5y_pe = float(m_avg.group(1))
            if m_fwd:
                forward_pe = float(m_fwd.group(1))

    discount_pct: float | None = None
    if current_pe is not None and avg_5y_pe and avg_5y_pe > 0:
        discount_pct = round(((current_pe - avg_5y_pe) / avg_5y_pe) * 100.0, 1)

    out = {
        "section": "buy_sell_zone",
        "status": "ok" if (verdict or current_pe is not None) else "empty",
        "verdict": verdict,
        "current_pe": current_pe,
        "avg_5y_pe": avg_5y_pe,
        "forward_pe": forward_pe,
        "pe_vs_5y_avg_pct": discount_pct,
        "summary": verdict or f"PE {current_pe} vs 5Y avg {avg_5y_pe} ({discount_pct}%)",
    }
    out["char_count"] = len(json.dumps(out, ensure_ascii=False))
    if out["char_count"] > max_chars:
        out["verdict"] = out["verdict"][:120]
        out["summary"] = out["summary"][:120]
        out["char_count"] = len(json.dumps(out, ensure_ascii=False))
    return out


def fetch_stock_section(
    equity_url: str,
    section: SectionName,
    *,
    cache: TTLCache | None = None,
) -> dict[str, Any]:
    """Read one finalist Trendlyne section via CDP with TTL caching (0 LLM tokens)."""
    ticker, target_url = derive_section_url(equity_url, section)
    c_key = f"stock_section:{ticker}:{section}"
    if cache is not None:
        cached = cache.get(c_key)
        if isinstance(cached, dict):
            out = dict(cached)
            out["cache_hit"] = True
            return out

    with tools.open_trendlyne_page() as page:
        page.goto(target_url, wait_until="domcontentloaded", timeout=30000)
        tools._polite_pause(1.8, 2.6)
        tools._check_auth_or_challenge(page)

        if section == "shareholding":
            data = parse_shareholding_text(page.inner_text("body") or "")
        elif section == "financials":
            data = parse_financials_text(page.inner_text("body") or "")
        elif section == "deals":
            rows = page.evaluate("""() => {
                return [...document.querySelectorAll('table tbody tr')]
                    .slice(0, 30)
                    .map(tr => [...tr.querySelectorAll('td')].map(td => (td.innerText || '').trim().replace(/\\s+/g, ' ')));
            }""")
            data = parse_bulk_deals_rows(rows or [])
        else:
            data = parse_buy_sell_zone_text(page.inner_text("body") or "")

    data["ticker"] = ticker
    data["url"] = target_url
    data["cache_hit"] = False
    if cache is not None and data.get("status") == "ok":
        cache.set(c_key, data, ttl_sec=TTL_BY_SECTION[section])
    return data
