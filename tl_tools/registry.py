"""Compact 1-line tool registry for the Orchestrator (avoids bind_tools JSON bloat)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

APPROVED_DIR = Path(__file__).resolve().parent / "approved"


@dataclass(frozen=True)
class ToolSpec:
    name: str
    signature: str
    summary: str
    page_cost: int = 0
    read_only: bool = True


# Keep summaries under ~10 words so the full catalog fits in ~200 tokens.
TOOL_CATALOG: tuple[ToolSpec, ...] = (
    ToolSpec("market_pulse", "market_pulse()", "Indices, breadth, VIX, FII/DII (30m cache)", page_cost=1),
    ToolSpec("external_sentiment", "external_sentiment()", "Tickertape MMI & CNN F&G (1h cache)", page_cost=0),
    ToolSpec("export_screener", "export_screener(key, filters)", "CSV export + pandas filter", page_cost=1),
    ToolSpec("rank_candidates", "rank_candidates(preset)", "quality|value|momentum ranker", page_cost=0),
    ToolSpec("scan_diff", "scan_diff()", "NEW/SCORE_UP/DROPPED vs prior run", page_cost=0),
    ToolSpec("stock_overview", "stock_overview(top_n)", "DVM, tech, ownership, triggers (<=2.5k chars)", page_cost=1),
    ToolSpec("upstox_technicals", "upstox_technicals(isin)", "OHLCV, DMAs, RSI, MACD, RS, vol", page_cost=0),
    ToolSpec("nse_announcements", "nse_announcements(t, bse)", "Finalist BSE/NSE filings (6h cache)", page_cost=0),
    ToolSpec("market_events", "market_events()", "Insights, rapid results, concalls (2-6h)", page_cost=2),
    ToolSpec("stock_section", "stock_section(url, sec)", "shareholding|mf|fin|deals|zone|reports|actions|delivery|consensus|insider_sast", page_cost=1),
    ToolSpec("trendlyne_alpha", "trendlyne_alpha(feed)", "OI, industry results, brokers, alerts (4-24h)", page_cost=1),
    ToolSpec("asm_gsm_guard", "asm_gsm_guard()", "Active ASM/GSM surveillance list (24h cache)", page_cost=1),
    ToolSpec("upcoming_events", "upcoming_events()", "NSE event calendar (6h cache)", page_cost=0),
    ToolSpec("global_macro", "global_macro()", "USDINR, Brent, US10Y, DXY, Gold, S&P (1h)", page_cost=0),
    ToolSpec("superstars_feed", "superstars_feed()", "Superstar buys/sells (7d cache)", page_cost=1),
    ToolSpec("check_red_flags", "check_red_flags()", "BFSI/YoY pledge, drops, knife, priced-in", page_cost=0),
)


def discover_approved_menu_lines(approved_dir: Path | None = None) -> list[str]:
    """Read 'Menu:' lines strictly from tl_tools/approved/*/SPEC.md (plus plugin fallback).

    NEVER reads from tl_tools/staging/.
    """
    base = approved_dir or APPROVED_DIR
    if not base.is_dir():
        return []
    out: list[str] = []
    seen_dirs: set[str] = set()
    for spec_path in sorted(base.glob("*/SPEC.md")):
        seen_dirs.add(spec_path.parent.name)
        try:
            for ln in spec_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                if ln.strip().startswith("Menu:"):
                    entry = ln.split("Menu:", 1)[1].strip()
                    if entry:
                        out.append(entry)
                    break
        except Exception:
            continue
    # Include any promoted plugin folder with tool.py even if SPEC.md lacks a Menu: line
    for tool_py in sorted(base.glob("*/tool.py")):
        name = tool_py.parent.name
        if name not in seen_dirs and not name.startswith("__"):
            out.append(f"- {name}(rows, top_n) [0pg]: Approved custom plugin")
    return out


def render_tool_menu(approved_dir: Path | None = None) -> str:
    """Return compact 1-line-per-tool prompt menu (~200-250 tokens total)."""
    lines = []
    for t in TOOL_CATALOG:
        cost = f"{t.page_cost}pg" if t.page_cost else "0pg"
        lines.append(f"- {t.signature} [{cost}]: {t.summary}")
    lines.extend(discover_approved_menu_lines(approved_dir=approved_dir))
    return "\n".join(lines)


def get_allowed_tool_names(approved_dir: Path | None = None) -> set[str]:
    names = {t.name for t in TOOL_CATALOG}
    base = approved_dir or APPROVED_DIR
    if base.is_dir():
        for spec_path in base.glob("*/SPEC.md"):
            names.add(spec_path.parent.name)
    return names
