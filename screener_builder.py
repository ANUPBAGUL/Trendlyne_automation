"""Smart Screener & Feature Builder (writes safely to tl_tools/staging/ + data/screener_specs/).

Designs structured custom Trendlyne screener queries + reusable deterministic Python filter
tools strictly inside the staging sandbox. Never edits core code or promotes automatically.

Usage:
    python screener_builder.py --name quality_compounders --goal "High ROE midcaps with strong YoY growth and low debt"
    python screener_builder.py --preset all
    python screener_builder.py --preset lt_compounders --max-tier "Basic Plan"
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

import config
from tool_promoter import STAGING_DIR, validate_staged_tool

SPECS_DIR = config.DATA_DIR / "screener_specs"
PARAM_CATALOG_PATH = config.DATA_DIR / "trendlyne_params_india.json"
FULL_PARAM_CATALOG_PATH = config.DATA_DIR / "trendlyne_params_india_full.json"
CREATE_SCREENER_URL = "https://trendlyne.com/fundamentals/screener/create-screener/1/"
BUILTIN_DISPLAY_COLUMNS = frozenset({"Stock", "Stock Name"})

_CLAUSE_SPLIT_RE = re.compile(r"\s+(?:and|or)\s+", re.IGNORECASE)
_CLAUSE_LHS_RE = re.compile(r"^\s*(.+?)\s*(?:>=|<=|!=|==|>|<|=)\s*.+$")


class SmartScreenerSpec(BaseModel):
    name: str = Field(description="snake_case identifier (a-z, 0-9, _)")
    track: Literal["long_term", "swing"] = "long_term"
    description: str = Field(description="Short plain-English purpose (<=20 words)")
    one_line_menu: str = Field(description="Compact <=10-word tool menu summary")
    trendlyne_query: str = Field(description="Trendlyne screener query formula ready to paste")
    required_columns: list[str] = Field(default_factory=list)
    recommended_filters: dict[str, float | int] = Field(default_factory=dict)
    rank_preset: Literal["quality", "long_term", "swing", "value", "momentum"] = "long_term"
    page_size: int = 50


def _sanitize_name(raw: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_]+", "_", (raw or "").strip().lower()).strip("_")
    return cleaned[:40] or "custom_screener"


def _clamp_filters(filters: dict[str, Any]) -> dict[str, float | int]:
    out: dict[str, float | int] = {}
    for k, v in (filters or {}).items():
        if k not in config.FILTER_BOUNDS or not isinstance(v, (int, float)) or isinstance(v, bool):
            continue
        lo, hi = config.FILTER_BOUNDS[k]
        val = float(v)
        if lo is not None and val < lo:
            val = lo
        if hi is not None and val > hi:
            val = hi
        out[k] = int(val) if val.is_integer() else round(val, 2)
    return out


def _read_raw_catalog(catalog_path: Path | None = None) -> dict[str, Any]:
    path = catalog_path or PARAM_CATALOG_PATH
    if not path.is_file():
        raise FileNotFoundError(f"Trendlyne parameter catalog not found: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def load_param_catalog(
    max_tier: str = "Basic Plan",
    catalog_path: Path | None = None,
) -> dict[str, dict[str, Any]]:
    """Load verbatim Trendlyne India parameters available up to `max_tier`."""
    raw = _read_raw_catalog(catalog_path)
    tiers_rank: dict[str, int] = raw.get("tiers_rank", {})
    if max_tier not in tiers_rank:
        raise ValueError(f"Unknown max_tier {max_tier!r}. Valid tiers: {list(tiers_rank.keys())}")
    cutoff = tiers_rank[max_tier]
    out: dict[str, dict[str, Any]] = {}
    for entry in raw.get("parameters", []):
        tier = entry.get("tier", "")
        if tier in tiers_rank and tiers_rank[tier] <= cutoff:
            out[entry["name"]] = entry
    return out


def extract_query_param_names(query: str) -> list[str]:
    """Extract ordered, deduplicated left-hand parameter names from a Trendlyne query."""
    cleaned = (query or "").replace("(", " ").replace(")", " ")
    names: list[str] = []
    for part in _CLAUSE_SPLIT_RE.split(cleaned):
        match = _CLAUSE_LHS_RE.match(part)
        if match:
            lhs = " ".join(match.group(1).split())
            if lhs:
                names.append(lhs)
    return list(dict.fromkeys(names))


def validate_spec_params(
    spec: SmartScreenerSpec,
    max_tier: str = "Basic Plan",
    catalog_path: Path | None = None,
) -> dict[str, Any]:
    """Validate that query parameters and required_columns exist in the catalog within `max_tier`."""
    raw = _read_raw_catalog(catalog_path)
    tiers_rank: dict[str, int] = raw.get("tiers_rank", {})
    if max_tier not in tiers_rank:
        raise ValueError(f"Unknown max_tier {max_tier!r}. Valid tiers: {list(tiers_rank.keys())}")
    cutoff = tiers_rank[max_tier]
    all_params: dict[str, dict[str, Any]] = {e["name"]: e for e in raw.get("parameters", [])}

    query_params = extract_query_param_names(spec.trendlyne_query)
    col_params = [c for c in spec.required_columns if c not in BUILTIN_DISPLAY_COLUMNS]

    unknown_params: list[str] = []
    tier_blocked_params: list[dict[str, str]] = []
    errors: list[str] = []

    def _check_name(name: str, source: str) -> None:
        entry = all_params.get(name)
        if entry is None:
            unknown_params.append(name)
            errors.append(f"Unknown {source} parameter: {name!r}")
            return
        tier = entry.get("tier", "")
        if tier not in tiers_rank or tiers_rank[tier] > cutoff:
            tier_blocked_params.append({"name": name, "tier": tier, "source": source})
            errors.append(f"{source.capitalize()} parameter {name!r} requires tier {tier!r} (max_tier={max_tier!r})")

    for nm in query_params:
        _check_name(nm, "query")
    for nm in col_params:
        _check_name(nm, "column")

    return {
        "valid": len(errors) == 0,
        "max_tier": max_tier,
        "checked_query_params": query_params,
        "checked_columns": col_params,
        "unknown_params": list(dict.fromkeys(unknown_params)),
        "tier_blocked_params": tier_blocked_params,
        "errors": errors,
    }


PRESET_SPECS: dict[str, SmartScreenerSpec] = {
    "lt_compounders": SmartScreenerSpec(
        name="lt_compounders",
        track="long_term",
        description="High-ROE, low-debt quality compounders with earnings quality checks",
        one_line_menu="Filter & rank long-term quality compounders",
        trendlyne_query=(
            "( Trendlyne Durability Score > 65 ) AND ( Trendlyne Valuation Score > 45 ) AND "
            "( ROE Annual % > 15 ) AND ( ROCE Annual % > 15 ) AND "
            "( Total Debt to Total Equity Annual < 0.8 ) AND ( Revenue Growth Annual YoY % > 5 ) AND "
            "( Net Profit Annual YoY Growth % > 5 ) AND ( Piotroski Score >= 6 ) AND "
            "( Sloan Ratio >= -10 ) AND ( Sloan Ratio <= 10 ) AND ( Altman Zscore > 2.5 ) AND "
            "( Promoter holding pledge percentage % Qtr < 5 ) AND ( Market Capitalization > 500 )"
        ),
        required_columns=[
            "Stock", "NSE code", "BSE code", "ISIN", "Sector", "Industry",
            "Current Price", "Market Capitalization",
            "Trendlyne Durability Score", "Trendlyne Valuation Score", "Trendlyne Momentum Score",
            "PE TTM Price to Earnings", "Price to Book Value",
            "ROE Annual %", "ROCE Annual %", "Total Debt to Total Equity Annual",
            "Revenue Growth Annual YoY %", "Net Profit Annual YoY Growth %",
            "Piotroski Score", "Sloan Ratio", "Altman Zscore",
            "Promoter holding pledge percentage % Qtr", "GSM stage", "ASM Long term stage",
            "Sector PE TTM", "Industry PE TTM", "SWOT Strengths", "TL Checklist Positive Score",
            "Insider & SAST Buys as %Total Shares Last Month", "MF holding change 1Month %",
            "Is Stock In PE Buy Zone", "Is Stock In PBV Buy Zone",
        ],
        recommended_filters={
            "min_dvm_durability": 65,
            "min_valuation_score": 45,
            "max_pe": 40.0,
            "min_market_cap": 500,
            "min_roe": 15.0,
        },
        rank_preset="long_term",
        page_size=50,
    ),
    "lt_bfsi_quality": SmartScreenerSpec(
        name="lt_bfsi_quality",
        track="long_term",
        description="High-quality banks & NBFCs using BFSI-specific NPA, NIM, CAR metrics",
        one_line_menu="Filter & rank quality BFSI compounders",
        trendlyne_query=(
            "( Trendlyne Durability Score > 55 ) AND ( ROE Annual % > 12 ) AND "
            "( RoA Annual % > 1.0 ) AND ( NIM Annual % > 2.5 ) AND "
            "( Gross NPA ratio Qtr % > 0 ) AND ( Gross NPA ratio Qtr % < 4 ) AND "
            "( Net NPA ratio % Qtr > 0 ) AND ( Net NPA ratio % Qtr < 1.5 ) AND "
            "( Market Capitalization > 1000 )"
        ),
        required_columns=[
            "Stock", "NSE code", "BSE code", "ISIN", "Sector", "Industry",
            "Current Price", "Market Capitalization",
            "Trendlyne Durability Score", "Trendlyne Valuation Score", "Trendlyne Momentum Score",
            "ROE Annual %", "RoA Annual %", "NIM Annual %", "CASA Ratio Annual %",
            "Gross NPA ratio Qtr %", "Net NPA ratio % Qtr", "Capital Adequacy Ratio Qtr %",
            "Price to Book Value",
            "Sector PE TTM", "Industry PE TTM", "SWOT Strengths", "TL Checklist Positive Score",
            "Insider & SAST Buys as %Total Shares Last Month", "MF holding change 1Month %",
            "Is Stock In PBV Buy Zone",
        ],
        recommended_filters={
            "min_dvm_durability": 55,
            "min_market_cap": 1000,
            "min_roe": 12.0,
        },
        rank_preset="long_term",
        page_size=50,
    ),
    "swing_breakouts": SmartScreenerSpec(
        name="swing_breakouts",
        track="swing",
        description="Momentum swing breakouts above 50/200 DMA with delivery & RS surge",
        one_line_menu="Filter & rank high-RS swing breakouts",
        trendlyne_query=(
            "( Trendlyne Momentum Score > 60 ) AND ( Trendlyne Durability Score > 55 ) AND "
            "( % LTP Above 50D SMA > 0 ) AND ( % LTP Above 200D SMA > 0 ) AND "
            "( Day volume multiple of week > 1.5 ) AND ( Relative returns vs Nifty500 month% > 0 ) AND "
            "( Delivery% volume end of day > 35 ) AND ( Market Capitalization > 300 )"
        ),
        required_columns=[
            "Stock", "NSE code", "BSE code", "ISIN", "Sector",
            "Current Price", "Market Capitalization",
            "Trendlyne Durability Score", "Trendlyne Valuation Score", "Trendlyne Momentum Score",
            "% LTP Above 50D SMA", "% LTP Above 200D SMA", "Day RSI", "Day MACD",
            "Day volume multiple of week", "Delivery% volume end of day",
            "Relative returns vs Nifty500 month%", "Discount to 52Week High %", "GSM stage",
            "Sector PE TTM", "Industry PE TTM", "SWOT Strengths", "TL Checklist Positive Score",
            "Insider & SAST Buys as %Total Shares Last Month", "MF holding change 1Month %",
        ],
        recommended_filters={
            "min_dvm_durability": 55,
            "min_market_cap": 300,
            "max_pe": 60.0,
        },
        rank_preset="swing",
        page_size=50,
    ),
    "smart_money_accumulation": SmartScreenerSpec(
        name="smart_money_accumulation",
        track="long_term",
        description="Durable stocks with rising MF/FII holdings and YoY earnings growth",
        one_line_menu="Filter & rank MF/FII accumulation ideas",
        trendlyne_query=(
            "( Trendlyne Durability Score > 55 ) AND ( MF holding change 3Month% > 0.2 ) AND "
            "( FII holding change QoQ % > 0 ) AND ( Promoter holding pledge percentage % Qtr < 5 ) AND "
            "( Revenue Growth Qtr YoY % > 0 ) AND ( Net Profit Qtr Growth YoY % > 0 ) AND "
            "( Market Capitalization > 500 )"
        ),
        required_columns=[
            "Stock", "NSE code", "BSE code", "ISIN", "Sector",
            "Current Price", "Market Capitalization",
            "Trendlyne Durability Score", "Trendlyne Valuation Score", "Trendlyne Momentum Score",
            "MF holding current Qtr %", "MF holding change 1Month %", "MF holding change 3Month%",
            "FII holding change QoQ %", "Promoter holding change QoQ %",
            "Promoter holding pledge percentage % Qtr",
            "Insider & SAST Buys as %Total Shares Last Month",
            "Revenue Growth Qtr YoY %", "Net Profit Qtr Growth YoY %",
            "Sector PE TTM", "Industry PE TTM", "SWOT Strengths", "TL Checklist Positive Score",
            "Is Stock In PE Buy Zone",
        ],
        recommended_filters={
            "min_dvm_durability": 55,
            "min_market_cap": 500,
        },
        rank_preset="quality",
        page_size=50,
    ),
    "rel_sector_compounders": SmartScreenerSpec(
        name="rel_sector_compounders",
        track="long_term",
        description="Beats industry on profit growth, ROE, ROCE while cheaper than industry PE",
        one_line_menu="Industry-beating compounders below industry PE",
        trendlyne_query=(
            "( Trendlyne Durability Score > 60 ) AND "
            "( Net Profit Qtr Growth YoY % > Industry Net Profit Growth Qtr YoY % ) AND "
            "( ROE Annual % > Industry Return on Equity ROE ) AND "
            "( ROCE Annual % > Industry Return on Capital Employed ROCE ) AND "
            "( PE TTM Price to Earnings < Industry PE TTM ) AND "
            "( PE TTM Price to Earnings > 0 ) AND ( Piotroski Score >= 6 ) AND "
            "( Total Debt to Total Equity Annual < 1 ) AND "
            "( Promoter holding pledge percentage % Qtr < 5 ) AND "
            "( Market Capitalization > 500 )"
        ),
        required_columns=[
            "Stock", "NSE code", "BSE code", "ISIN", "Sector", "Industry",
            "Current Price", "Market Capitalization",
            "Trendlyne Durability Score", "Trendlyne Valuation Score", "Trendlyne Momentum Score",
            "PE TTM Price to Earnings", "Industry PE TTM",
            "ROE Annual %", "Industry Return on Equity ROE",
            "ROCE Annual %", "Industry Return on Capital Employed ROCE",
            "Net Profit Qtr Growth YoY %", "Industry Net Profit Growth Qtr YoY %",
            "Piotroski Score", "Total Debt to Total Equity Annual",
            "Promoter holding pledge percentage % Qtr",
        ],
        recommended_filters={"min_dvm_durability": 60, "min_market_cap": 500, "min_roe": 12},
        rank_preset="long_term",
        page_size=50,
    ),
    "rel_zulu_garp": SmartScreenerSpec(
        name="rel_zulu_garp",
        track="long_term",
        description="Zulu Principle GARP: beats sector rev/PAT growth with PEG below industry",
        one_line_menu="Relative GARP stocks with PEG below industry",
        trendlyne_query=(
            "( Trendlyne Durability Score > 60 ) AND "
            "( Revenue Growth Qtr YoY % > Sector Revenue Growth Qtr YoY % ) AND "
            "( Net Profit Qtr Growth YoY % > Sector Net Profit Growth Qtr YoY % ) AND "
            "( PEG TTM PE to Growth > 0 ) AND ( PEG TTM PE to Growth < 1.5 ) AND "
            "( PEG TTM PE to Growth < Industry PEG TTM ) AND "
            "( ROE Annual % > 14 ) AND "
            "( Promoter holding pledge percentage % Qtr < 5 ) AND "
            "( Market Capitalization > 500 )"
        ),
        required_columns=[
            "Stock", "NSE code", "BSE code", "ISIN", "Sector", "Industry",
            "Current Price", "Market Capitalization",
            "Trendlyne Durability Score", "Trendlyne Valuation Score", "Trendlyne Momentum Score",
            "PEG TTM PE to Growth", "Industry PEG TTM",
            "Revenue Growth Qtr YoY %", "Sector Revenue Growth Qtr YoY %",
            "Net Profit Qtr Growth YoY %", "Sector Net Profit Growth Qtr YoY %",
            "ROE Annual %", "Promoter holding pledge percentage % Qtr",
        ],
        recommended_filters={"min_dvm_durability": 60, "min_market_cap": 500, "min_roe": 14},
        rank_preset="quality",
        page_size=50,
    ),
    "rel_magic_quality": SmartScreenerSpec(
        name="rel_magic_quality",
        track="long_term",
        description="Magic Formula inspired: high ROCE above sector, PE below sector, clean Sloan/Altman",
        one_line_menu="Magic-style high ROCE below sector PE",
        trendlyne_query=(
            "( ROCE Annual % > 20 ) AND "
            "( ROCE Annual % > Sector Return on Capital Employed ROCE ) AND "
            "( PE TTM Price to Earnings > 0 ) AND ( PE TTM Price to Earnings < Sector PE TTM ) AND "
            "( Trendlyne Durability Score > 60 ) AND ( Piotroski Score >= 6 ) AND "
            "( Sloan Ratio >= -10 ) AND ( Sloan Ratio <= 10 ) AND "
            "( Altman Zscore > 2.5 ) AND ( Market Capitalization > 500 )"
        ),
        required_columns=[
            "Stock", "NSE code", "BSE code", "ISIN", "Sector", "Industry",
            "Current Price", "Market Capitalization",
            "Trendlyne Durability Score", "Trendlyne Valuation Score", "Trendlyne Momentum Score",
            "ROCE Annual %", "Sector Return on Capital Employed ROCE",
            "PE TTM Price to Earnings", "Sector PE TTM",
            "Piotroski Score", "Sloan Ratio", "Altman Zscore",
        ],
        recommended_filters={"min_dvm_durability": 60, "min_market_cap": 500},
        rank_preset="value",
        page_size=50,
    ),
    "rel_momentum_leaders": SmartScreenerSpec(
        name="rel_momentum_leaders",
        track="swing",
        description="Outperforms industry & sector 1M with rising momentum score and profit growth",
        one_line_menu="Industry/sector RS momentum swing leaders",
        trendlyne_query=(
            "( Relative returns vs Industry month% > 3 ) AND "
            "( Relative returns vs Sector month% > 3 ) AND "
            "( Trendlyne Momentum Score > 60 ) AND "
            "( Trendlyne Momentum Score > Prev Month Trendlyne Momentum Score ) AND "
            "( Net Profit Qtr Growth YoY % > Industry Net Profit Growth Qtr YoY % ) AND "
            "( Trendlyne Durability Score > 55 ) AND ( Market Capitalization > 500 )"
        ),
        required_columns=[
            "Stock", "NSE code", "BSE code", "ISIN", "Sector", "Industry",
            "Current Price", "Market Capitalization",
            "Trendlyne Durability Score", "Trendlyne Valuation Score", "Trendlyne Momentum Score",
            "Prev Month Trendlyne Momentum Score",
            "Relative returns vs Industry month%", "Relative returns vs Sector month%",
            "Net Profit Qtr Growth YoY %", "Industry Net Profit Growth Qtr YoY %",
        ],
        recommended_filters={"min_dvm_durability": 55, "min_market_cap": 500},
        rank_preset="swing",
        page_size=50,
    ),
    "smart_delivery_insider": SmartScreenerSpec(
        name="smart_delivery_insider",
        track="long_term",
        description="Rising delivery % vs day & month with insider/SAST or promoter buying & low pledge",
        one_line_menu="Rising delivery % with insider/promoter accumulation",
        trendlyne_query=(
            "( Delivery% volume end of day > Delivery% volume Avg Month ) AND "
            "( Delivery% volume end of day > Delivery% volume Prev end of day ) AND "
            "( ( Insider & SAST Buys as %Total Shares Last Quarter > 0.25 ) OR "
            "( Promoter holding change QoQ % > 0.1 ) ) AND "
            "( Promoter holding pledge percentage % Qtr < 5 ) AND "
            "( Trendlyne Durability Score > 55 ) AND ( Market Capitalization > 500 )"
        ),
        required_columns=[
            "Stock", "NSE code", "BSE code", "ISIN", "Sector", "Industry",
            "Current Price", "Market Capitalization",
            "Trendlyne Durability Score", "Trendlyne Valuation Score", "Trendlyne Momentum Score",
            "Delivery% volume end of day", "Delivery% volume Avg Month", "Delivery% volume Prev end of day",
            "Insider & SAST Buys as %Total Shares Last Quarter",
            "Promoter holding change QoQ %", "Promoter holding pledge percentage % Qtr",
            "Is Stock in PE Sell Zone",
        ],
        recommended_filters={"min_dvm_durability": 55, "min_market_cap": 500},
        rank_preset="quality",
        page_size=50,
    ),
    "self_pe_reset_compounders": SmartScreenerSpec(
        name="self_pe_reset_compounders",
        track="long_term",
        description="Quality compounders trading below own 3Y, 5Y & 10Y avg PE with OCF growth",
        one_line_menu="ROE/OCF compounders below 3Y/5Y/10Y avg PE",
        trendlyne_query=(
            "( PE TTM Price to Earnings > 0 ) AND "
            "( PE TTM Price to Earnings < PE 3Yr Average ) AND "
            "( PE TTM Price to Earnings < PE 5Yr Average ) AND "
            "( PE TTM Price to Earnings < PE 10Yr Average ) AND "
            "( ROE Annual % > 15 ) AND ( Operating Cash Flow YoY Growth % > 0 ) AND "
            "( Trendlyne Durability Score > 60 ) AND "
            "( Promoter holding pledge percentage % Qtr < 5 ) AND ( Market Capitalization > 500 )"
        ),
        required_columns=[
            "Stock", "NSE code", "BSE code", "ISIN", "Sector", "Industry",
            "Current Price", "Market Capitalization",
            "Trendlyne Durability Score", "Trendlyne Valuation Score", "Trendlyne Momentum Score",
            "PE TTM Price to Earnings", "PE 3Yr Average", "PE 5Yr Average", "PE 10Yr Average",
            "ROE Annual %", "Operating Cash Flow YoY Growth %",
            "Promoter holding pledge percentage % Qtr", "Is Stock in PE Sell Zone",
        ],
        recommended_filters={"min_dvm_durability": 60, "min_market_cap": 500, "min_roe": 15},
        rank_preset="long_term",
        page_size=50,
    ),
    "ocf_compounders_5y": SmartScreenerSpec(
        name="ocf_compounders_5y",
        track="long_term",
        description="5 consecutive years positive operating cash flow with 3Y OCF growth & dividend",
        one_line_menu="5Y positive OCF compounders with dividend yield",
        trendlyne_query=(
            "( Cash from Operating Activity Annual > 0 ) AND "
            "( Cash from Operating Activity Annual 1Yr Ago > 0 ) AND "
            "( Cash from Operating Activity Annual 2Yr Ago > 0 ) AND "
            "( Cash from Operating Activity Annual 3Yr Ago > 0 ) AND "
            "( Cash from Operating Activity Annual 4Yr Ago > 0 ) AND "
            "( Operating Cash Flow 3Yr Growth % > 10 ) AND "
            "( Dividend yield 1yr % > 0.5 ) AND "
            "( Trendlyne Durability Score > 60 ) AND "
            "( Promoter holding pledge percentage % Qtr < 5 ) AND "
            "( Market Capitalization > 500 )"
        ),
        required_columns=[
            "Stock", "NSE code", "BSE code", "ISIN", "Sector", "Industry",
            "Current Price", "Market Capitalization",
            "Trendlyne Durability Score", "Trendlyne Valuation Score", "Trendlyne Momentum Score",
            "Cash from Operating Activity Annual", "Operating Cash Flow 3Yr Growth %",
            "Dividend yield 1yr %", "ROE Annual %",
            "Promoter holding pledge percentage % Qtr", "Is Stock in PE Sell Zone",
        ],
        recommended_filters={"min_dvm_durability": 60, "min_market_cap": 500},
        rank_preset="long_term",
        page_size=50,
    ),
    "debt_reduction_rerating": SmartScreenerSpec(
        name="debt_reduction_rerating",
        track="long_term",
        description="Falling long-term D/E YoY with healthy ICR (>3x) and earnings growth",
        one_line_menu="Deleveraging turnarounds with ICR > 3x",
        trendlyne_query=(
            "( Long Term Debt To Equity Annual < Long Term Debt To Equity Annual 1Yr Ago ) AND "
            "( Interest Coverage Ratio Annual > 3 ) AND "
            "( Net Profit Annual YoY Growth % > 10 ) AND "
            "( Trendlyne Durability Score > 55 ) AND "
            "( Market Capitalization > 500 )"
        ),
        required_columns=[
            "Stock", "NSE code", "BSE code", "ISIN", "Sector", "Industry",
            "Current Price", "Market Capitalization",
            "Trendlyne Durability Score", "Trendlyne Valuation Score", "Trendlyne Momentum Score",
            "Long Term Debt To Equity Annual", "Long Term Debt To Equity Annual 1Yr Ago",
            "Interest Coverage Ratio Annual", "Net Profit Annual YoY Growth %",
            "ROE Annual %", "Is Stock in PE Sell Zone",
        ],
        recommended_filters={"min_dvm_durability": 55, "min_market_cap": 500},
        rank_preset="quality",
        page_size=50,
    ),
}


def _default_spec(name: str, goal: str, track: str = "long_term") -> SmartScreenerSpec:
    safe = _sanitize_name(name)
    is_swing = track == "swing" or any(k in goal.lower() for k in ("swing", "breakout", "momentum", "volume"))
    if is_swing:
        return SmartScreenerSpec(
            name=safe,
            track="swing",
            description=f"Swing setup screen for: {goal[:60]}",
            one_line_menu=f"Filter & rank {safe} swing candidates",
            trendlyne_query=(
                "( Trendlyne Momentum Score > 60 ) and ( Trendlyne Durability Score > 55 ) and "
                "( Day volume multiple of week > 1.5 ) and ( Market Capitalization > 300 )"
            ),
            required_columns=[
                "Stock", "NSE code", "BSE code", "ISIN", "Sector",
                "Trendlyne Durability Score", "Trendlyne Valuation Score", "Trendlyne Momentum Score",
                "PE TTM Price to Earnings", "Market Capitalization",
                "Revenue Growth Qtr YoY %", "Net Profit Qtr Growth YoY %",
                "Day volume multiple of week",
            ],
            recommended_filters={"min_dvm_durability": 55, "min_market_cap": 300, "max_pe": 60.0},
            rank_preset="swing",
            page_size=50,
        )
    return SmartScreenerSpec(
        name=safe,
        track="long_term",
        description=f"Long-term quality screen for: {goal[:60]}",
        one_line_menu=f"Filter & rank {safe} long-term candidates",
        trendlyne_query=(
            "( Trendlyne Durability Score > 65 ) and ( Trendlyne Valuation Score > 45 ) and "
            "( ROE Annual % > 15 ) and ( Revenue Growth Annual YoY % > 0 ) and "
            "( Net Profit Annual YoY Growth % > 0 ) and ( Market Capitalization > 500 )"
        ),
        required_columns=[
            "Stock", "NSE code", "BSE code", "ISIN", "Sector",
            "Trendlyne Durability Score", "Trendlyne Valuation Score", "Trendlyne Momentum Score",
            "PE TTM Price to Earnings", "Price to Book Value", "ROE Annual %",
            "Total Debt to Total Equity Annual", "Market Capitalization",
            "Revenue Growth Annual YoY %", "Net Profit Annual YoY Growth %",
        ],
        recommended_filters={
            "min_dvm_durability": 65,
            "min_valuation_score": 45,
            "max_pe": 40.0,
            "min_market_cap": 500,
            "min_roe": 15.0,
        },
        rank_preset="long_term",
        page_size=50,
    )


def _design_spec_with_llm(
    name: str,
    goal: str,
    track: str = "long_term",
    max_tier: str = "Basic Plan",
) -> SmartScreenerSpec:
    api_key = os.getenv("GOOGLE_API_KEY", "").strip()
    if not api_key:
        return _default_spec(name, goal, track)
    try:
        from langchain_core.messages import HumanMessage, SystemMessage
        from langchain_google_genai import ChatGoogleGenerativeAI

        allowed_names = sorted(load_param_catalog(max_tier=max_tier).keys())
        llm = ChatGoogleGenerativeAI(
            model=config.MODELS["commander"],
            google_api_key=api_key,
            request_timeout=float(config.LIMITS.get("llm_timeout_sec", 30)),
            retries=0,
        )
        chain = llm.with_structured_output(SmartScreenerSpec)
        sys_msg = SystemMessage(
            content=(
                "Design a practical Indian equity Trendlyne custom screener spec. "
                "Prefer YoY growth metrics over QoQ (to handle seasonality). "
                "Use ONLY exact parameter names verbatim from this allowed list "
                f"(max tier={max_tier}): {allowed_names}. "
                "Always include Stock, NSE code, BSE code, ISIN, Sector, "
                "Trendlyne Durability Score, Trendlyne Valuation Score, Trendlyne Momentum Score, "
                "PE TTM Price to Earnings, Market Capitalization in required_columns. "
                f"Only use filter keys from {list(config.FILTER_BOUNDS.keys())}."
            )
        )
        hum_msg = HumanMessage(content=f"Name: {name}\nTrack: {track}\nGoal: {goal}")
        spec: SmartScreenerSpec = chain.invoke([sys_msg, hum_msg])
        spec.name = _sanitize_name(name)
        spec.recommended_filters = _clamp_filters(spec.recommended_filters)
        if not validate_spec_params(spec, max_tier=max_tier)["valid"]:
            return _default_spec(name, goal, track)
        return spec
    except Exception:
        return _default_spec(name, goal, track)


def build_staged_screener_bundle(
    spec: SmartScreenerSpec,
    *,
    staging_dir: Path | None = None,
    specs_dir: Path | None = None,
) -> dict[str, Any]:
    """Write SmartScreenerSpec JSON + read-only staged tool bundle (tool.py, test_tool.py, SPEC.md)."""
    safe_name = _sanitize_name(spec.name)
    s_dir = (staging_dir or STAGING_DIR) / safe_name
    sp_dir = specs_dir or SPECS_DIR
    s_dir.mkdir(parents=True, exist_ok=True)
    sp_dir.mkdir(parents=True, exist_ok=True)

    clamped_filters = _clamp_filters(spec.recommended_filters)
    spec_payload = spec.model_dump()
    spec_payload["name"] = safe_name
    spec_payload["recommended_filters"] = clamped_filters
    spec_payload["create_screener_url"] = CREATE_SCREENER_URL

    spec_json_path = sp_dir / f"{safe_name}.json"
    spec_json_path.write_text(json.dumps(spec_payload, indent=2, ensure_ascii=False), encoding="utf-8")

    tool_py = f'''"""Auto-generated read-only staged screener filter tool: {safe_name}."""

from __future__ import annotations

import math
from typing import Any

from tl_tools.core.rules import check_red_flags, classify_quality_and_timing, rank_candidates

DEFAULT_FILTERS: dict[str, float | int] = {json.dumps(clamped_filters, indent=4)}
RANK_PRESET = {json.dumps(spec.rank_preset)}
TRACK = {json.dumps(spec.track)}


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
    col_map = {{
        "min_dvm_durability": ("Durability Score", "Trendlyne Durability Score"),
        "min_valuation_score": ("Valuation Score", "Trendlyne Valuation Score"),
        "max_pe": ("PE TTM", "PE TTM Price to Earnings"),
        "min_market_cap": ("Market Cap", "Market Capitalization"),
        "min_roe": ("ROE Annual %",),
        "min_volume_shock": ("Day volume multiple of week",),
    }}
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
        bundle = {{"metrics": row, "snapshot": row.get("snapshot") or {{}}}}
        flags = check_red_flags(bundle)
        cls = classify_quality_and_timing(bundle, flags)
        results.append({{
            "ticker": row.get("ticker", ""),
            "rank_score": row.get("rank_score", 0.0),
            "quality_grade": cls["quality_grade"],
            "entry_timing": cls["entry_timing"],
            "track": cls["track"],
            "red_flags": [f["code"] for f in flags],
        }})
    return {{"tool": {json.dumps(safe_name)}, "track": TRACK, "preset": RANK_PRESET, "top": results}}
'''

    test_py = f'''"""Offline unit test for staged tool: {safe_name}."""

from __future__ import annotations

import importlib.util
from pathlib import Path


def _load_tool():
    path = Path(__file__).with_name("tool.py")
    spec = importlib.util.spec_from_file_location("staged_tool_{safe_name}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_{safe_name}_ranks_and_classifies():
    mod = _load_tool()
    sample = [
        {{
            "ticker": "ALPHA",
            "Durability Score": 92,
            "Valuation Score": 70,
            "Momentum Score": 72,
            "ROE Annual %": 22.0,
            "Revenue YoY Growth %": 14.0,
            "Net Profit YoY Growth %": 18.0,
            "PE TTM": 24.0,
            "Market Capitalization": 2000.0,
            "Day volume multiple of week": 2.1,
            "snapshot": {{"url": "https://trendlyne.com/equity/1/ALPHA/alpha-ltd/"}},
        }},
        {{
            "ticker": "BETA",
            "Durability Score": 50,
            "Valuation Score": 40,
            "Momentum Score": 30,
            "ROE Annual %": 8.0,
            "Revenue YoY Growth %": -10.0,
            "Net Profit YoY Growth %": -15.0,
            "PE TTM": 35.0,
            "Market Capitalization": 800.0,
            "Day volume multiple of week": 0.6,
            "snapshot": {{"url": "https://trendlyne.com/equity/2/BETA/beta-ltd/"}},
        }},
    ]
    out = mod.run(sample, top_n=2)
    assert out["tool"] == {json.dumps(safe_name)}
    assert len(out["top"]) >= 1
    assert out["top"][0]["ticker"] == "ALPHA"
'''

    cols_md = ", ".join(f"`{c}`" for c in spec.required_columns)
    spec_md = (
        f"# {safe_name}\n\n"
        f"Menu: - {safe_name}(rows, top_n) [0pg]: {spec.one_line_menu}\n\n"
        f"- **Track**: `{spec.track}`\n"
        f"- **Rank Preset**: `{spec.rank_preset}`\n"
        f"- **Recommended Page Size**: `{spec.page_size}`\n"
        f"- **Description**: {spec.description}\n\n"
        f"## Trendlyne Custom Screener Query (paste into Create New Screener)\n\n"
        f"Create URL: {CREATE_SCREENER_URL}\n\n"
        f"```text\n{spec.trendlyne_query}\n```\n\n"
        f"> Note: Set **Page Size: {spec.page_size}** before clicking **Export -> This Table** so exports are not truncated to 10 rows.\n\n"
        f"## Required CSV Columns\n\n{cols_md}\n\n"
        f"## Recommended Numeric Filters\n\n```json\n{json.dumps(clamped_filters, indent=2)}\n```\n\n"
        f"## Promotion Command (After Review)\n\n```powershell\npython tool_promoter.py --promote {safe_name}\n```\n"
    )

    (s_dir / "tool.py").write_text(tool_py, encoding="utf-8")
    (s_dir / "test_tool.py").write_text(test_py, encoding="utf-8")
    (s_dir / "SPEC.md").write_text(spec_md, encoding="utf-8")
    return {
        "name": safe_name,
        "staging_dir": str(s_dir),
        "spec_json": str(spec_json_path),
    }


def main() -> int:
    preset_choices = (*PRESET_SPECS.keys(), "all")
    parser = argparse.ArgumentParser(description="Build a smart screener spec + staged read-only tool")
    parser.add_argument("--name", default=None, help="snake_case tool/screener name")
    parser.add_argument("--goal", default=None, help="What opportunity the screener should find")
    parser.add_argument("--track", choices=("long_term", "swing"), default="long_term")
    parser.add_argument("--preset", choices=preset_choices, default=None, help="Build verified preset(s) or 'all'")
    parser.add_argument("--max-tier", default="Basic Plan", help="Max Trendlyne plan tier for param validation")
    parser.add_argument("--offline", action="store_true", help="Skip LLM and use deterministic template")
    args = parser.parse_args()

    if args.preset:
        targets = list(PRESET_SPECS.values()) if args.preset == "all" else [PRESET_SPECS[args.preset]]
    else:
        if not args.name or not args.goal:
            parser.error("Provide --preset <name|all> or both --name and --goal.")
        spec = (
            _default_spec(args.name, args.goal, args.track)
            if args.offline
            else _design_spec_with_llm(args.name, args.goal, args.track, max_tier=args.max_tier)
        )
        targets = [spec]

    all_ok = True
    cat_path = FULL_PARAM_CATALOG_PATH if FULL_PARAM_CATALOG_PATH.is_file() else PARAM_CATALOG_PATH
    for spec in targets:
        pcheck = validate_spec_params(spec, max_tier=args.max_tier, catalog_path=cat_path)
        if not pcheck["valid"]:
            all_ok = False
            print(f"[screener_builder] Param validation FAILED for {spec.name} (max_tier={args.max_tier}):")
            for err in pcheck["errors"]:
                print(f"  - {err}")
            continue
        bundle = build_staged_screener_bundle(spec)
        check = validate_staged_tool(bundle["name"])
        if not check["passed"]:
            all_ok = False
        print(f"[screener_builder] Created staged bundle: {bundle['staging_dir']}")
        print(f"[screener_builder] Saved spec JSON:       {bundle['spec_json']}")
        print(f"[screener_builder] Param Check ({args.max_tier}): PASSED ({len(pcheck['checked_query_params'])} query + {len(pcheck['checked_columns'])} cols)")
        print(f"[screener_builder] Validation:            {'PASSED' if check['passed'] else 'FAILED'}")
        for err in check["errors"]:
            print(f"  - {err}")
        print(f"  Promote after review: python tool_promoter.py --promote {bundle['name']}\n")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
