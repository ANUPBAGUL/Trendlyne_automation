"""Approved read-only screener filter tool: ocf_compounders_5y.

Applies DEFAULT_FILTERS plus OCF/dividend checks (when columns are present) and ranks
by cash-flow durability & low-leverage quality (distinct from generic long_term ranking).
"""

from __future__ import annotations

from typing import Any

from tl_tools.core.rules import check_red_flags, classify_quality_and_timing

DEFAULT_FILTERS: dict[str, float | int] = {
    "min_dvm_durability": 60,
    "min_market_cap": 500,
}
RANK_PRESET = "ocf_quality"
TRACK = "long_term"
SCOPE = "overlay"
TARGET_SCREENERS: tuple[str, ...] = ()
SIGNATURE_COLUMNS: tuple[str, ...] = (
    "Cash from Operating Activity Annual",
    "Cash from Operating Act Ann",
    "Cash from Operating Act. Ann.",
    "CFO Annual",
    "Operating Cash Flow 3Yr Growth %",
    "Dividend yield 1yr %",
    "Dividend Yield %",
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
    norm_row = {" ".join(str(k).split()).lower(): v for k, v in row.items()}
    ocf = _num(
        norm_row.get("cash from operating activity annual")
        or norm_row.get("cash from operating act ann")
        or norm_row.get("cash from operating act. ann.")
        or norm_row.get("cfo annual")
    )
    if ocf is not None and ocf <= 0:
        return False
    ocf_3y = _num(row.get("Operating Cash Flow 3Yr Growth %"))
    if ocf_3y is not None and ocf_3y < 10.0:
        return False
    div_y = _num(row.get("Dividend yield 1yr %") or row.get("Dividend Yield %"))
    if div_y is not None and div_y < 0.5:
        return False
    return True


def _score(row: dict[str, Any]) -> float:
    dur = _num(row.get("Durability Score") or row.get("Trendlyne Durability Score")) or 0.0
    val = _num(row.get("Valuation Score") or row.get("Trendlyne Valuation Score")) or 0.0
    ocf_3y = _num(row.get("Operating Cash Flow 3Yr Growth %"))
    div_y = _num(row.get("Dividend yield 1yr %") or row.get("Dividend Yield %"))
    de = _num(row.get("Debt/Equity") or row.get("Total Debt to Total Equity Annual"))
    score = 0.45 * dur + 0.25 * val
    if ocf_3y is not None:
        score += min(max(ocf_3y, -20.0), 60.0) * 0.4
    if div_y is not None:
        score += min(max(div_y, 0.0), 6.0) * 3.0
    if de is not None:
        score += max(0.0, 1.5 - de) * 8.0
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
        "tool": "ocf_compounders_5y",
        "track": TRACK,
        "preset": RANK_PRESET,
        "filtered_count": len(filtered),
        "top": results,
    }
