"""Auto-generated read-only staged screener filter tool: pead_earnings_drift_alpha."""

from __future__ import annotations

import math
from typing import Any

from tl_tools.core.rules import check_red_flags, classify_quality_and_timing, rank_candidates

DEFAULT_FILTERS: dict[str, float | int] = {
    "min_market_cap": 1000,
    "min_volume_shock": 1.5,
    "min_pat_qtr_growth": 20.0,
    "min_opm_change": 0.0,
    "min_momentum_score": 60.0,
}
RANK_PRESET = "momentum"
TRACK = "swing"
SIGNATURE_COLUMNS: tuple[str, ...] = (
    "Net Profit Qtr Growth YoY %",
    "PAT YoY Gr  Qtr%",
    "Day volume multiple of week",
    "Operating Profit Qtr Margin% YoY Change",
    "Trendlyne Momentum Score",
    "Momentum Score",
)
REQUIRED_COLUMNS: tuple[str, ...] = ("Day volume multiple of week",)


def _to_num(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        f = float(val)
        return f if math.isfinite(f) else None
    try:
        f = float(str(val).replace(",", "").replace("₹", "").replace("%", "").strip())
        return f if math.isfinite(f) else None
    except ValueError:
        return None


def _passes_default_filters(row: dict[str, Any]) -> bool:
    col_map = {
        "min_dvm_durability": ("Durability Score", "Trendlyne Durability Score"),
        "min_valuation_score": ("Valuation Score", "Trendlyne Valuation Score"),
        "max_pe": ("PE TTM", "PE TTM Price to Earnings"),
        "min_market_cap": ("Market Cap", "Market Capitalization"),
        "min_roe": ("ROE Annual %", "ROE Ann  %"),
        "min_volume_shock": ("Day volume multiple of week",),
        "min_pat_qtr_growth": ("Net Profit Qtr Growth YoY %", "PAT YoY Gr  Qtr%", "PAT YoY Gr Qtr%"),
        "min_opm_change": ("Operating Profit Qtr Margin% YoY Change", "Operating Profit Qtr Margin % YoY Change"),
        "min_momentum_score": ("Trendlyne Momentum Score", "Momentum Score"),
    }
    for key, cutoff in DEFAULT_FILTERS.items():
        cols = col_map.get(key, ())
        val = None
        for c in cols:
            if c in row and row.get(c) not in (None, ""):
                val = _to_num(row.get(c))
                if val is not None:
                    break
        if val is None:
            return False
        if key.startswith("max_") and val > float(cutoff):
            return False
        if key.startswith("min_") and val < float(cutoff):
            return False
    return True


def run(rows: list[dict[str, Any]], top_n: int = 5) -> dict[str, Any]:
    """Filter, rank, and classify candidate rows deterministically (0 LLM tokens)."""
    filtered = [r for r in rows if _passes_default_filters(r)]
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
    return {"tool": "pead_earnings_drift_alpha", "track": TRACK, "preset": RANK_PRESET, "top": results}
