"""Approved read-only screener filter tool: cashflow_margin_expanders.

Applies the SPEC query filters (when required columns are present) and ranks by the
deterministic ``long_term`` preset.
"""

from __future__ import annotations

import math
from typing import Any

from tl_tools.core.rules import check_red_flags, classify_quality_and_timing, rank_candidates

DEFAULT_FILTERS: dict[str, float | int] = {
    "min_dvm_durability": 60,
    "min_market_cap": 500,
}
RANK_PRESET = "long_term"
TRACK = "long_term"
SIGNATURE_COLUMNS: tuple[str, ...] = (
    "Operating Cash Flow 3Yr Growth %",
    "Operating Profit Qtr Margin% YoY Change",
    "Revenue Growth Qtr YoY %",
    "Total Debt to Total Equity Annual",
    "Cash from Operating Activity Annual",
)
REQUIRED_COLUMNS: tuple[str, ...] = SIGNATURE_COLUMNS


def _to_num(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        f = float(val)
        return f if math.isfinite(f) else None
    try:
        f = float(str(val).replace(",", "").replace("%", "").replace("₹", "").strip())
        return f if math.isfinite(f) else None
    except ValueError:
        return None


def _get(row: dict[str, Any], *aliases: str) -> float | None:
    normalized = {" ".join(str(k).split()).lower(): v for k, v in row.items()}
    for alias in aliases:
        key = " ".join(alias.split()).lower()
        if key in normalized and normalized[key] not in (None, "", "-", "--"):
            val = _to_num(normalized[key])
            if val is not None:
                return val
    return None


def _passes(row: dict[str, Any]) -> bool:
    dur = _get(row, "Durability Score", "Trendlyne Durability Score")
    mcap = _get(row, "Market Cap", "Market Capitalization")
    ocf_3y = _get(row, "Operating Cash Flow 3Yr Growth %")
    opm_chg = _get(row, "Operating Profit Qtr Margin% YoY Change", "Operating Profit Qtr Margin % YoY Change")
    rev_q = _get(row, "Revenue Growth Qtr YoY %", "Revenue Qtr Growth YoY %", "Rev YoY Gr Qtr%")
    de = _get(row, "Total Debt to Total Equity Annual", "Debt/Equity", "Debt to Equity")
    ocf = _get(row, "Cash from Operating Activity Annual", "CFO Annual")
    # Require every SPEC filter metric to be present (no partial-data false positives).
    if any(v is None for v in (dur, mcap, ocf_3y, opm_chg, rev_q, de, ocf)):
        return False
    if dur < DEFAULT_FILTERS["min_dvm_durability"]:
        return False
    if mcap < DEFAULT_FILTERS["min_market_cap"]:
        return False
    if ocf_3y <= 10.0 or opm_chg <= 0.5 or rev_q <= 5.0:
        return False
    if de >= 0.8 or ocf <= 0.0:
        return False
    return True


def run(rows: list[dict[str, Any]], top_n: int = 5) -> dict[str, Any]:
    """Filter, rank, and classify candidate rows deterministically (0 LLM tokens)."""
    filtered = [r for r in rows if _passes(r)]
    ranked = rank_candidates(filtered, preset=RANK_PRESET, top_n=top_n)
    results = []
    for row in ranked:
        bundle = {"metrics": row, "snapshot": row.get("snapshot") or {}}
        flags = check_red_flags(bundle)
        cls = classify_quality_and_timing(bundle, flags)
        results.append({
            "ticker": row.get("ticker", ""),
            "rank_score": row.get("rank_score", 0.0),
            "quality_grade": cls["quality_grade"],
            "entry_timing": cls["entry_timing"],
            "track": cls["track"],
            "red_flags": [f["code"] for f in flags],
        })
    return {
        "tool": "cashflow_margin_expanders",
        "track": TRACK,
        "preset": RANK_PRESET,
        "filtered_count": len(filtered),
        "top": results,
    }
