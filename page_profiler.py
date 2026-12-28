"""Declarative Read-Only Live Connector Builder (URL -> Profile -> Staged Plugin -> Smoke).

Safely automates ~80-90% of new Trendlyne table/card pages & public JSON GET APIs:
1. Profiles the live URL via `tl_tools.core.read_only_fetch.profile_page_structure(url)`.
2. If paywalled (`locked`) or non-standard (`complex`), refuses to guess and writes an honest
   handoff ticket in `data/tool_requests/<name>.md` for a coding agent.
3. Otherwise writes a declarative JSON-driven plugin (`connector_spec.json`, `tool.py`,
   `test_tool.py`, `SPEC.md`) strictly inside `tl_tools/staging/<name>/` (Tier B — ALWAYS
   requires explicit human y/n approval before promotion).
4. Runs `tool_promoter.validate_staged_tool()` (AST + py_compile + offline pytest) AND a live
   read-only smoke extraction so you see real parsed rows before approving.

Usage:
    python page_profiler.py --name insider_trades --url "https://trendlyne.com/equity/group-insider-trading-sast/"
    python page_profiler.py --name events_calendar --url "https://trendlyne.com/equity/calendar/all/all/"
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import config
from tl_tools.core import read_only_fetch
from tl_tools.core.cache import TTLCache
from tool_promoter import STAGING_DIR, validate_staged_tool

REQUESTS_DIR = config.DATA_DIR / "tool_requests"


def _sanitize_name(raw: str) -> str:
    return re.sub(r"[^a-z0-9_]+", "_", (raw or "").strip().lower()).strip("_")[:40] or "custom_connector"


def write_handoff_ticket(
    name: str,
    profile: dict[str, Any],
    *,
    requests_dir: Path | None = None,
) -> Path:
    """Write an honest handoff brief when a page is locked or too complex to auto-build."""
    out_dir = requests_dir or REQUESTS_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{_sanitize_name(name)}.md"
    reason = (
        "Paywall / subscription prompt detected (zero bypass enforced)."
        if profile.get("locked")
        else "No repeating HTML table or `article.cardOuter` feed detected."
    )
    lines = [
        f"# Tool Request Ticket: `{_sanitize_name(name)}`",
        "",
        f"- **Created**: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"- **URL**: {profile.get('url', '')}",
        f"- **Title**: {profile.get('title', '')}",
        f"- **Reason Auto-Builder Stopped**: {reason}",
        f"- **Tables Found**: {profile.get('table_count', 0)} | **Cards Found**: {profile.get('card_count', 0)}",
        "",
        "## Observed Body Excerpt",
        "",
        f"> {profile.get('body_excerpt', '')}",
        "",
    ]
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def _render_connector_tool_py(name: str, mode: str) -> str:
    return f'''"""Auto-generated declarative READ-ONLY live connector: {name} (mode={mode}).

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
        want = {{str(r.get("ticker", "")).strip().upper() for r in rows if r.get("ticker")}}
        matched = [it for it in items if str(it.get("ticker", "")).strip().upper() in want]
        if matched:
            items = matched
    return {{
        "tool": {name!r},
        "track": TRACK,
        "status": data.get("status", "ok"),
        "matched_count": len(items),
        "top": items[:top_n],
    }}
'''


def _render_connector_test_py(name: str, spec: dict[str, Any] | None = None) -> str:
    spec = spec or {}
    url = str(spec.get("url") or "")
    mode = str(spec.get("mode") or "")
    ttl = float(spec.get("ttl_hours", 0))
    max_items = int(spec.get("max_items", 0))
    max_chars = int(spec.get("max_chars", 0))
    return f'''"""Offline contract test for declarative connector: {name}."""

from __future__ import annotations

from pathlib import Path

from tl_tools.core import read_only_fetch


def test_connector_spec_is_allowlisted_and_safe():
    assert (Path(__file__).resolve().parent / "connector_spec.json").is_file()
    assert {mode!r} in ("table", "cards", "json")
    read_only_fetch.validate_allowed_url({url!r})
    assert {ttl!r} >= 0.5
    assert {max_items!r} <= read_only_fetch.MAX_ITEMS_CAP
    assert {max_chars!r} <= read_only_fetch.MAX_CHARS_CAP
'''


def _render_connector_spec_md(spec: dict[str, Any]) -> str:
    name = spec["name"]
    mode = spec["mode"]
    return (
        f"# {name}\n\n"
        f"Menu: - {name}(rows, top_n) [1pg]: Read-only {mode} connector (cached {spec['ttl_hours']}h)\n\n"
        f"- **Risk Tier**: `TIER_B_LIVE_CONNECTOR` *(explicit human `y/n` required)*\n"
        f"- **URL**: {spec['url']}\n"
        f"- **Mode**: `{mode}`\n"
        f"- **Cache TTL**: `{spec['ttl_hours']}h`\n"
        f"- **Max Items / Chars**: `{spec['max_items']}` / `{spec['max_chars']}`\n"
    )


def write_connector_bundle(
    name: str,
    spec: dict[str, Any],
    *,
    staging_dir: Path | None = None,
    overwrite: bool = False,
) -> Path:
    """Write declarative Tier-B connector bundle strictly inside `tl_tools/staging/<name>/`."""
    safe_name = _sanitize_name(name)
    safe_url = read_only_fetch.validate_allowed_url(str(spec["url"]))
    clean_spec = {
        "name": safe_name,
        "url": safe_url,
        "mode": str(spec["mode"]),
        "table_index": int(spec.get("table_index", 0)),
        "column_map": spec.get("column_map") or None,
        "json_path": str(spec.get("json_path") or ""),
        "fields": list(spec.get("fields") or []),
        "ttl_hours": max(0.5, float(spec.get("ttl_hours", 4))),
        "max_items": min(max(1, int(spec.get("max_items", 15))), read_only_fetch.MAX_ITEMS_CAP),
        "max_chars": min(max(400, int(spec.get("max_chars", 2200))), read_only_fetch.MAX_CHARS_CAP),
    }

    base = staging_dir or STAGING_DIR
    out_dir = base / safe_name
    if out_dir.exists() and not overwrite:
        raise FileExistsError(f"Staged connector '{safe_name}' already exists at {out_dir}")
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "connector_spec.json").write_text(json.dumps(clean_spec, indent=2), encoding="utf-8")
    (out_dir / "tool.py").write_text(_render_connector_tool_py(safe_name, clean_spec["mode"]), encoding="utf-8")
    (out_dir / "test_tool.py").write_text(_render_connector_test_py(safe_name, clean_spec), encoding="utf-8")
    (out_dir / "SPEC.md").write_text(_render_connector_spec_md(clean_spec), encoding="utf-8")
    return out_dir


def build_and_smoke_connector(
    name: str,
    url: str,
    *,
    ttl_hours: float = 4.0,
    max_items: int = 12,
    overwrite: bool = False,
    staging_dir: Path | None = None,
    requests_dir: Path | None = None,
) -> dict[str, Any]:
    """Profile live URL -> stage declarative connector (or handoff ticket) -> gate + live smoke."""
    safe_name = _sanitize_name(name)
    profile = read_only_fetch.profile_page_structure(url)
    mode = profile["mode_recommendation"]

    if mode in ("locked", "complex"):
        ticket = write_handoff_ticket(safe_name, profile, requests_dir=requests_dir)
        return {
            "status": "handoff_ticket",
            "mode": mode,
            "ticket_path": str(ticket),
            "profile": profile,
        }

    spec = {
        "name": safe_name,
        "url": url,
        "mode": mode,
        "table_index": profile.get("best_table_index", 0),
        "ttl_hours": ttl_hours,
        "max_items": max_items,
        "max_chars": 2200,
    }
    out_dir = write_connector_bundle(safe_name, spec, staging_dir=staging_dir, overwrite=overwrite)
    gate = validate_staged_tool(safe_name, staging_dir=staging_dir, run_pytest=True)
    smoke: dict[str, Any] = {}
    if gate["passed"]:
        smoke = read_only_fetch.run_connector_spec(spec, cache=TTLCache())
    return {
        "status": "staged" if gate["passed"] else "gate_failed",
        "mode": mode,
        "staging_dir": str(out_dir),
        "risk_tier": "TIER_B_LIVE_CONNECTOR",
        "headers": profile.get("headers") or [],
        "gate": gate,
        "live_smoke": {
            "status": smoke.get("status"),
            "item_count": smoke.get("item_count"),
            "char_count": smoke.get("char_count"),
            "sample_items": (smoke.get("items") or [])[:3],
        }
        if smoke
        else {},
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Declarative read-only live connector builder")
    parser.add_argument("--name", required=True, help="snake_case connector name")
    parser.add_argument("--url", required=True, help="Allowlisted HTTPS page URL to profile & stage")
    parser.add_argument("--ttl-hours", type=float, default=4.0, help="Cache TTL in hours (min 0.5)")
    parser.add_argument("--max-items", type=int, default=12, help="Max items capped (<=30)")
    parser.add_argument("--overwrite", action="store_true", help="Overwrite existing staged bundle")
    args = parser.parse_args()

    res = build_and_smoke_connector(
        args.name,
        args.url,
        ttl_hours=args.ttl_hours,
        max_items=args.max_items,
        overwrite=args.overwrite,
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res["status"] in ("staged", "handoff_ticket") else 1


if __name__ == "__main__":
    sys.exit(main())
