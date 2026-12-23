"""Auto-generated declarative READ-ONLY live connector: events_calendar (mode=table).

Risk Tier: TIER_B_LIVE_CONNECTOR (explicit human y/n approval required).
Delegates strictly to tl_tools.core.read_only_fetch (allowlisted HTTPS, zero bypass, TTL-cached).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from tl_tools.core.cache import TTLCache
from tl_tools.core.read_only_fetch import run_connector_spec

TRACK = "all"
SPEC_PATH = Path(__file__).resolve().parent / "connector_spec.json"


def load_spec() -> dict[str, Any]:
    return json.loads(SPEC_PATH.read_text(encoding="utf-8"))


def fetch(*, cache: TTLCache | None = None) -> dict[str, Any]:
    """Fetch read-only, TTL-cached, char-capped items from the allowlisted source."""
    return run_connector_spec(load_spec(), cache=cache)


def run(rows: list[dict[str, Any]] | None = None, top_n: int = 5) -> dict[str, Any]:
    """Uniform loader contract: returns cached/live items matching optional ticker rows."""
    data = fetch(cache=TTLCache())
    items = list(data.get("items") or [])
    if rows:
        want = {str(r.get("ticker", "")).strip().upper() for r in rows if r.get("ticker")}
        matched = [it for it in items if str(it.get("ticker", "")).strip().upper() in want]
        if matched:
            items = matched
    return {
        "tool": 'events_calendar',
        "track": TRACK,
        "status": data.get("status", "ok"),
        "matched_count": len(items),
        "top": items[:top_n],
    }
