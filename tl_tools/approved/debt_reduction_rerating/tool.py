"""Approved read-only screener filter tool: debt_reduction_rerating.

Applies the SPEC query filters (when required columns are present) and ranks by the
deterministic ``quality`` preset.
"""

from __future__ import annotations

import math
from typing import Any

from tl_tools.core.rules import check_red_flags, classify_quality_and_timing, rank_candidates

DEFAULT_FILTERS: dict[str, float | int] = {
    "min_dvm_durability": 55,
    "min_market_cap": 500,
}
RANK_PRESET = "quality"
TRACK = "long_term"
SIGNATURE_COLUMNS: tuple[str, ...] = (
    "Long Term Debt To Equity Annual",
    "Long Term Debt To Equity Annual 1Yr Ago",
    "Interest Coverage Ratio Annual",
    "Net Profit Annual YoY Growth %",
)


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
    if dur is not None and dur < DEFAULT_FILTERS["min_dvm_durability"]:
        return False
    mcap = _get(row, "Market Cap", "Market Capitalization")
    if mcap is not None and mcap < DEFAULT_FILTERS["min_market_cap"]:
        return False
    de_cur = _get(row, "Long Term Debt To Equity Annual")
    de_prev = _get(row, "Long Term Debt To Equity Annual 1Yr Ago")
    if de_cur is not None and de_prev is not None and de_cur >= de_prev:
        return False
    icr = _get(row, "Interest Coverage Ratio Annual", "Interest Coverage Ratio")
    if icr is not None and icr <= 3.0:
        return False
    pat_g = _get(row, "Net Profit Annual YoY Growth %", "PAT YoY Gr  FY%", "Net Profit YoY Growth %")
    if pat_g is not None and pat_g <= 10.0:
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
        "tool": "debt_reduction_rerating",
        "track": TRACK,
        "preset": RANK_PRESET,
        "filtered_count": len(filtered),
        "top": results,
    }
