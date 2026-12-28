"""Read-only SEBI/Exchange ASM & GSM Active Surveillance Guard (Trendlyne, 24h TTL cache).

Protects smallcap/contrarian strategies (especially `under_valued`) from unknowingly
recommending stocks under Long-Term/Short-Term ASM or GSM surveillance restrictions.
Zero bypass: re-raises AuthRequiredError if login/CAPTCHA appears.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

import config
import tools
from tl_tools.core.cache import TTLCache

ASM_DASHBOARD_URL = "https://trendlyne.com/equity/asm-dashboard/active-stocks/"
CACHE_KEY = "asm_gsm:active_list"
TTL_ASM_SEC = 24 * 60 * 60  # 24 hours
_EQ_TICKER_RE = re.compile(r"/equity/\d+/([A-Za-z0-9._-]+)/", re.I)


def extract_surveillance_map(rows: list[dict[str, Any]]) -> dict[str, dict[str, str]]:
    """Convert raw extracted `#asm_list_table` row dicts into `{TICKER: {term, stage, exchange, entry_date}}`."""
    out: dict[str, dict[str, str]] = {}
    for r in rows or []:
        href = str(r.get("href") or "")
        m = _EQ_TICKER_RE.search(href)
        tk = m.group(1).strip().upper() if m else str(r.get("ticker") or "").strip().upper()
        if not tk:
            continue
        out[tk] = {
            "stock_name": str(r.get("stock_name") or "").strip(),
            "exchange": str(r.get("exchange") or "").strip(),
            "term": str(r.get("term") or "").strip(),
            "stage": str(r.get("stage") or "").strip(),
            "entry_date": str(r.get("entry_date") or "").strip(),
        }
    return out


def surveillance_status(asm_payload: dict[str, Any] | None) -> str:
    """Return fail-closed availability status for an ASM/GSM payload."""
    if not isinstance(asm_payload, dict) or not asm_payload:
        return "unavailable"
    status = str(asm_payload.get("status") or "").strip().lower()
    if not status:
        return "unavailable"
    if status == "ok" and not isinstance(asm_payload.get("by_ticker"), dict):
        return "unavailable"
    if status == "ok" and not asm_payload.get("by_ticker"):
        return "empty"
    return status


def check_ticker_surveillance(
    ticker: str,
    asm_payload: dict[str, Any] | None,
) -> dict[str, str] | None:
    """Return surveillance entry dict if ticker is active in ASM/GSM, else None."""
    if not asm_payload or not isinstance(asm_payload, dict):
        return None
    mapping = asm_payload.get("by_ticker") or {}
    if not isinstance(mapping, dict):
        return None
    tk = str(ticker or "").strip().upper()
    entry = mapping.get(tk)
    return dict(entry) if isinstance(entry, dict) else None


def get_asm_gsm_list(
    cache: TTLCache | None = None,
    *,
    force_refresh: bool = False,
    ttl_sec: float = TTL_ASM_SEC,
) -> dict[str, Any]:
    """Fetch active ASM/GSM surveillance stocks from Trendlyne (1 page/day cached)."""
    store = cache if cache is not None else TTLCache()
    if not force_refresh:
        cached = store.get(CACHE_KEY)
        if cached is not None:
            out = dict(cached)
            out["cache_hit"] = True
            return out

    with tools.open_trendlyne_page() as page:
        tools.fetch_page_checked(
            page,
            ASM_DASHBOARD_URL,
            wait_selector="#asm_list_table",
            timeout_ms=int(config.LIMITS["page_timeout_ms"]),
        )
        # Extract full DataTable rows if jQuery DataTables API exists, else visible DOM rows
        raw_rows = page.evaluate("""() => {
            const rows = [];
            let trNodes = [];
            try {
                if (window.jQuery && window.jQuery('#asm_list_table').length && window.jQuery.fn.DataTable.isDataTable('#asm_list_table')) {
                    const dt = window.jQuery('#asm_list_table').DataTable();
                    trNodes = dt.rows().nodes().toArray();
                }
            } catch (e) {}
            if (!trNodes.length) {
                trNodes = Array.from(document.querySelectorAll('#asm_list_table tbody tr'));
            }
            for (const tr of trNodes) {
                const tds = tr.querySelectorAll('td');
                if (tds.length < 5) continue;
                const link = tds[0].querySelector('a[href*="/equity/"]');
                rows.push({
                    stock_name: (link ? link.textContent : tds[0].textContent || '').trim().replace(/\\s+/g, ' '),
                    href: link ? (link.getAttribute('href') || '') : '',
                    exchange: (tds[1].textContent || '').trim(),
                    term: (tds[2].textContent || '').trim(),
                    stage: (tds[3].textContent || '').trim(),
                    entry_date: (tds[4].textContent || '').trim(),
                });
            }
            return rows;
        }""")

    by_ticker = extract_surveillance_map(raw_rows or [])
    payload: dict[str, Any] = {
        "source": "trendlyne_asm_gsm",
        "source_url": ASM_DASHBOARD_URL,
        "status": "ok" if by_ticker else "empty",
        "captured_at": datetime.now().isoformat(timespec="seconds"),
        "count": len(by_ticker),
        "by_ticker": by_ticker,
        "cache_hit": False,
    }
    if not by_ticker:
        payload["reason"] = "table returned 0 rows"
    if by_ticker:
        store.set(CACHE_KEY, payload, ttl_sec=ttl_sec)
    return payload
