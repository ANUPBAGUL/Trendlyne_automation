"""Read-only Trendlyne Superstar Shareholders discovery feed (7d TTL cache).

Verified live on https://trendlyne.com/portfolio/superstar-shareholders/index/ (2026-12-23):
Table columns: [Superstar, Portfolio Value, #Stocks, Sectors, _, Top Holdings, Recently Bought, Recently Sold]
"""

from __future__ import annotations

import json
import re
from typing import Any

import tools
from tl_tools.core.cache import TTLCache

SUPERSTARS_URL = "https://trendlyne.com/portfolio/superstar-shareholders/index/"
CACHE_KEY = "superstars:latest"
TTL_SUPERSTARS_SEC = 7 * 24 * 3600


def _clean_cell(val: Any, max_len: int = 120) -> str:
    txt = re.sub(r"\s+", " ", str(val or "")).strip()
    return txt[:max_len]


def parse_superstars_rows(
    table_rows: list[list[str]],
    *,
    max_investors: int = 12,
    max_chars: int = 2200,
) -> dict[str, Any]:
    """Extract compact recently-bought / recently-sold signals from Superstar table rows."""
    active_moves: list[dict[str, str]] = []
    for row in table_rows or []:
        if len(row) < 8:
            continue
        name = _clean_cell(row[0], max_len=45)
        portfolio_val = _clean_cell(row[1], max_len=35)
        bought = _clean_cell(row[6], max_len=140)
        sold = _clean_cell(row[7], max_len=140)
        if not name:
            continue
        has_buy = bool(bought and bought != "-")
        has_sell = bool(sold and sold != "-")
        if not has_buy and not has_sell:
            continue
        entry = {"superstar": name, "portfolio": portfolio_val}
        if has_buy:
            entry["recently_bought"] = bought
        if has_sell:
            entry["recently_sold"] = sold
        active_moves.append(entry)
        if len(active_moves) >= max_investors:
            break

    out: dict[str, Any] = {
        "source": "trendlyne_superstars",
        "url": SUPERSTARS_URL,
        "status": "ok" if active_moves else "empty",
        "active_count": len(active_moves),
        "moves": active_moves,
    }
    while len(json.dumps(out, ensure_ascii=False)) > max_chars and out["moves"]:
        out["moves"].pop()
    out["char_count"] = len(json.dumps(out, ensure_ascii=False))
    return out


def get_superstars_feed(*, cache: TTLCache | None = None) -> dict[str, Any]:
    """Fetch and cache recent Superstar buys/sells (strictly read-only, 7d TTL)."""
    if cache is not None:
        cached = cache.get(CACHE_KEY)
        if isinstance(cached, dict):
            out = dict(cached)
            out["cache_hit"] = True
            return out

    with tools.open_trendlyne_page() as page:
        tools.fetch_page_checked(
            page,
            SUPERSTARS_URL,
            wait_selector="table",
            timeout_ms=30000,
            pause_range=(1.8, 2.6),
        )
        rows = page.evaluate("""() => {
            return [...document.querySelectorAll('table tbody tr')]
                .slice(0, 60)
                .map(tr => [...tr.querySelectorAll('td')].map(td => (td.innerText || '').trim().replace(/\\s+/g, ' ')));
        }""")

    data = parse_superstars_rows(rows or [])
    data["cache_hit"] = False
    if cache is not None and data.get("status") == "ok":
        cache.set(CACHE_KEY, data, ttl_sec=TTL_SUPERSTARS_SEC)
    return data
