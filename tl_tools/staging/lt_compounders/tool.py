"""Auto-generated read-only staged screener filter tool: lt_compounders."""

from __future__ import annotations

from typing import Any

from tl_tools.core.rules import check_red_flags, classify_quality_and_timing, rank_candidates

DEFAULT_FILTERS: dict[str, float | int] = {
    "min_dvm_durability": 65,
    "min_valuation_score": 45,
    "max_pe": 40,
    "min_market_cap": 500,
    "min_roe": 15
}
RANK_PRESET = "long_term"
TRACK = "long_term"


def run(rows: list[dict[str, Any]], top_n: int = 5) -> dict[str, Any]:
    """Filter, rank, and classify candidate rows deterministically (0 LLM tokens)."""
    ranked = rank_candidates(rows, preset=RANK_PRESET, top_n=top_n)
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
    return {"tool": "lt_compounders", "track": TRACK, "preset": RANK_PRESET, "top": results}
