"""Approved read-only screener filter tool: self_pe_reset_compounders.

Applies DEFAULT_FILTERS plus historical self-PE reset checks (when avg PE columns exist)
and ranks by valuation discount + low momentum contrarian fit (matches under_valued backtest edge).
"""

from __future__ import annotations

from typing import Any

from tl_tools.core.rules import check_red_flags, classify_quality_and_timing

DEFAULT_FILTERS: dict[str, float | int] = {
    "min_dvm_durability": 60,
    "min_market_cap": 500,
    "min_roe": 15,
}
RANK_PRESET = "value_reset"
TRACK = "long_term"
SCOPE = "screener_coupled"
TARGET_SCREENERS: tuple[str, ...] = ("self_pe_reset_compounders",)
SIGNATURE_COLUMNS: tuple[str, ...] = (
    "PE 3Yr Average",
    "PE 5Yr Average",
    "PE 10Yr Average",
)


def _num(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        return float(str(val).replace(",", "").replace("₹", "").replace("%", "").strip())
    except ValueError:
        return None


def _passes(row: dict[str, Any]) -> bool:
    dur = _num(row.get("Durability Score") or row.get("Trendlyne Durability Score"))
    if dur is not None and dur < DEFAULT_FILTERS["min_dvm_durability"]:
        return False
    mcap = _num(row.get("Market Cap") or row.get("Market Capitalization"))
    if mcap is not None and mcap < DEFAULT_FILTERS["min_market_cap"]:
        return False
    roe = _num(row.get("ROE Annual %"))
    if roe is not None and roe < DEFAULT_FILTERS["min_roe"]:
        return False
    pe = _num(row.get("PE TTM") or row.get("PE TTM Price to Earnings"))
    if pe is not None and pe <= 0:
        return False
    for avg_col in ("PE 3Yr Average", "PE 5Yr Average", "PE 10Yr Average"):
        avg_pe = _num(row.get(avg_col))
        if pe is not None and avg_pe is not None and avg_pe > 0 and pe >= avg_pe:
            return False
    return True


def _score(row: dict[str, Any]) -> float:
    val = _num(row.get("Valuation Score") or row.get("Trendlyne Valuation Score")) or 0.0
    dur = _num(row.get("Durability Score") or row.get("Trendlyne Durability Score")) or 0.0
    mom = _num(row.get("Momentum Score") or row.get("Trendlyne Momentum Score"))
    pe = _num(row.get("PE TTM") or row.get("PE TTM Price to Earnings"))
    pe5 = _num(row.get("PE 5Yr Average") or row.get("PE 3Yr Average"))
    # Contrarian quality-value score (distinct from momentum/growth ranking)
    score = 0.50 * val + 0.30 * dur
    if pe is not None and pe > 0:
        if pe5 is not None and pe5 > 0:
            score += max(-15.0, min(30.0, (1.0 - pe / pe5) * 45.0))
        else:
            score += max(0.0, 35.0 - pe) * 0.8
    # Prefer un-hyped setups (Mom < 60) slightly — informed by 13.8Y under_valued backtest
    if mom is not None and mom < 60.0:
        score += 8.0
    return round(score, 2)


def run(rows: list[dict[str, Any]], top_n: int = 5) -> dict[str, Any]:
    """Filter, rank, and classify candidate rows deterministically (0 LLM tokens)."""
    filtered = [r for r in rows if _passes(r)]
    filtered.sort(key=lambda r: (_score(r), str(r.get("ticker", ""))), reverse=True)
    results = []
    for row in filtered[:top_n]:
        bundle = {"metrics": row, "snapshot": row.get("snapshot") or {}}
        flags = check_red_flags(bundle)
        cls = classify_quality_and_timing(bundle, flags)
        results.append({
            "ticker": row.get("ticker", ""),
            "rank_score": _score(row),
            "quality_grade": cls["quality_grade"],
            "entry_timing": cls["entry_timing"],
            "track": cls["track"],
            "red_flags": [f["code"] for f in flags],
        })
    return {
        "tool": "self_pe_reset_compounders",
        "track": TRACK,
        "preset": RANK_PRESET,
        "filtered_count": len(filtered),
        "top": results,
    }
