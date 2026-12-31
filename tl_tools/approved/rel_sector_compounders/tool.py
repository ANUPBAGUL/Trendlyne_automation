"""Approved read-only screener filter tool: rel_sector_compounders.

Applies DEFAULT_FILTERS plus industry-relative checks (when columns exist) and ranks
by ROE/ROCE capital efficiency & sector-relative valuation discount.
"""

from __future__ import annotations

from typing import Any

from tl_tools.core.rules import check_red_flags, classify_quality_and_timing

DEFAULT_FILTERS: dict[str, float | int] = {
    "min_dvm_durability": 60,
    "min_market_cap": 500,
    "min_roe": 12,
}
RANK_PRESET = "sector_relative"
TRACK = "long_term"
SCOPE = "screener_coupled"
TARGET_SCREENERS: tuple[str, ...] = ("rel_sector_compounders",)
SIGNATURE_COLUMNS: tuple[str, ...] = (
    "Industry PE TTM",
    "Industry Return on Equity ROE",
    "Industry Return on Capital Employed ROCE",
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
    ind_pe = _num(row.get("Industry PE TTM"))
    if pe is not None and ind_pe is not None and ind_pe > 0 and pe >= ind_pe:
        return False
    ind_roe = _num(row.get("Industry Return on Equity ROE"))
    if roe is not None and ind_roe is not None and roe <= ind_roe:
        return False
    roce = _num(row.get("ROCE Annual %"))
    ind_roce = _num(row.get("Industry Return on Capital Employed ROCE"))
    if roce is not None and ind_roce is not None and roce <= ind_roce:
        return False
    return True


def _score(row: dict[str, Any]) -> float:
    dur = _num(row.get("Durability Score") or row.get("Trendlyne Durability Score")) or 0.0
    roe = _num(row.get("ROE Annual %")) or 0.0
    roce = _num(row.get("ROCE Annual %")) or roe
    pe = _num(row.get("PE TTM") or row.get("PE TTM Price to Earnings"))
    ind_pe = _num(row.get("Industry PE TTM"))
    piotroski = _num(row.get("Piotroski Score"))
    score = 0.30 * dur + min(roe, 45.0) * 0.9 + min(roce, 45.0) * 0.6
    if pe is not None and pe > 0:
        if ind_pe is not None and ind_pe > 0:
            score += max(-15.0, min(25.0, (1.0 - pe / ind_pe) * 40.0))
        else:
            score += max(0.0, 35.0 - pe) * 0.5
    if piotroski is not None:
        score += piotroski * 2.0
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
        "tool": "rel_sector_compounders",
        "track": TRACK,
        "preset": RANK_PRESET,
        "filtered_count": len(filtered),
        "top": results,
    }
