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
    ToolSpec("market_pulse", "market_pulse()", "Indices, breadth, VIX, FII/DII, top headlines (cached 30m)", page_cost=1),
    ToolSpec("export_screener", "export_screener(key, filters)", "CSV export + pandas filter + applied/skipped report", page_cost=1),
    ToolSpec("rank_candidates", "rank_candidates(preset)", "Deterministic quality|value|momentum weighted ranker", page_cost=0),
    ToolSpec("scan_diff", "scan_diff()", "Spot NEW/SCORE_UP/DROPPED stocks vs previous run", page_cost=0),
    ToolSpec("stock_overview", "stock_overview(top_n)", "DVM, technicals, ownership, triggers (<=2,500 chars/stock)", page_cost=1),
    ToolSpec("upstox_technicals", "upstox_technicals(isin)", "Read-only OHLCV, 50/200 DMA, RSI, MACD, RS, vol ratio", page_cost=0),
    ToolSpec("nse_announcements", "nse_announcements(ticker, bse_code)", "Finalist-only BSE/NSE filings, concall & risk alerts (6h cache)", page_cost=0),
    ToolSpec("market_events", "market_events()", "Market insights, rapid results, concalls & news feed (2-6h cache)", page_cost=2),
    ToolSpec("stock_section", "stock_section(url, section)", "shareholding|monthly_mf|financials|deals|buy_sell_zone|research_reports|corporate_actions", page_cost=1),
    ToolSpec("superstars_feed", "superstars_feed()", "Tracked superstar recent buys/sells discovery (7d cache)", page_cost=1),
    ToolSpec("check_red_flags", "check_red_flags()", "BFSI/YoY flags: pledge, rev/profit drop, falling knife", page_cost=0),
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
