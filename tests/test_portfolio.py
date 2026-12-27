"""Offline tests for local portfolio.json loader & portfolio-aware deterministic sizing."""

from __future__ import annotations

import json
from pathlib import Path

from tl_tools.core.portfolio import (
    format_portfolio_summary,
    get_ticker_portfolio_context,
    load_portfolio,
)
from tl_tools.core.rules import check_red_flags, compute_deterministic_position_plan


def test_missing_portfolio_returns_honest_unconfigured(tmp_path: Path):
    p = load_portfolio(tmp_path / "missing.json")
    assert p["configured"] is False
    assert p["holdings"] == []
    assert p["cash_pct"] is None
    assert p["deployable_cash_pct"] is None
    assert p["current_drawdown_pct"] is None
    assert "Not configured" in format_portfolio_summary(p)


def test_portfolio_derives_weights_from_value_inr_and_sector_room(tmp_path: Path):
    fp = tmp_path / "portfolio.json"
    fp.write_text(
        json.dumps(
            {
                "total_capital_inr": 1000000,
                "current_drawdown_pct": 6.5,
                "risk_per_trade_pct": 0.75,
                "max_single_weight_pct": 10.0,
                "max_sector_weight_pct": 25.0,
                "max_positions": 10,
                "min_cash_pct": 10.0,
                "holdings": [
                    {"ticker": "tcs", "sector": "IT", "value_inr": 120000},
                    {"ticker": "INFY", "sector": "it", "value_inr": 110000},
                ],
            }
        ),
        encoding="utf-8",
    )
    p = load_portfolio(fp)
    assert p["configured"] is True
    assert p["held_count"] == 2
    assert p["holding_weights_pct"] == {"TCS": 12.0, "INFY": 11.0}
    assert p["sector_weights_pct"] == {"IT": 23.0}
    assert p["invested_pct"] == 23.0
    assert p["cash_pct"] == 77.0
    assert p["deployable_cash_pct"] == 67.0
    assert p["current_drawdown_pct"] == 6.5

    ctx = get_ticker_portfolio_context("WIPRO", sector="IT", portfolio=p)
    assert ctx["already_held"] is False
    assert ctx["sector_room_pct"] == 2.0

    # Sizing must respect both drawdown cap AND sector room (2.0% -> STARTER)
    bundle = {
        "metrics": {"Durability Score": 85},
        "snapshot": {"url": "https://trendlyne.com/equity/1/W/w/", "upstox_tech": {"ltp": 500.0, "atr_14_pct": 2.0}},
        "red_flags": [],
        "book_context": ctx,
    }
    plan = compute_deterministic_position_plan(bundle, regime={"stance": "RISK_ON"})
    assert plan["suggested_weight_pct"] <= 2.0
    assert plan["size_tier"] == "STARTER"
    assert any("drawdown>=5%" in r for r in plan["reasons"])
    assert any("sector_room" in r for r in plan["reasons"])

    # Real sector exposure >= 85% of cap triggers SECTOR_CROWDING warning
    flags = check_red_flags(bundle)
    assert any(f["code"] == "SECTOR_CROWDING" for f in flags)


def test_portfolio_blocks_when_cash_floor_or_max_positions_or_drawdown_hit(tmp_path: Path):
    fp = tmp_path / "portfolio.json"
    fp.write_text(
        json.dumps(
            {
                "cash_pct": 8.0,
                "min_cash_pct": 10.0,
                "current_drawdown_pct": 12.0,
                "max_positions": 1,
                "max_single_weight_pct": 10.0,
                "max_sector_weight_pct": 25.0,
                "holdings": [{"ticker": "HDFCBANK", "sector": "BANKING", "weight_pct": 10.0}],
            }
        ),
        encoding="utf-8",
    )
    p = load_portfolio(fp)
    ctx_new = get_ticker_portfolio_context("ICICIBANK", sector="BANKING", portfolio=p)
    bundle = {
        "metrics": {},
        "snapshot": {"url": "https://trendlyne.com/equity/1/I/i/", "upstox_tech": {"ltp": 1000.0, "atr_14_pct": 2.0}},
        "red_flags": [],
        "book_context": ctx_new,
    }
    plan = compute_deterministic_position_plan(bundle, regime={"stance": "NEUTRAL"})
    assert plan["size_tier"] == "NONE"
    assert plan["suggested_weight_pct"] == 0.0
    assert any("cash_floor_reached" in r for r in plan["reasons"])
    assert any("max_positions_reached" in r for r in plan["reasons"])
    assert any("drawdown>=10%" in r for r in plan["reasons"])


def test_portfolio_single_stock_addon_respects_max_single_weight(tmp_path: Path):
    fp = tmp_path / "portfolio.json"
    fp.write_text(
        json.dumps(
            {
                "cash_pct": 50.0,
                "min_cash_pct": 10.0,
                "max_single_weight_pct": 10.0,
                "max_sector_weight_pct": 30.0,
                "holdings": [{"ticker": "INFY", "sector": "IT", "weight_pct": 8.5}],
            }
        ),
        encoding="utf-8",
    )
    p = load_portfolio(fp)
    ctx = get_ticker_portfolio_context("INFY", sector="IT", portfolio=p)
    bundle = {
        "metrics": {},
        "snapshot": {"url": "https://trendlyne.com/equity/1/I/i/", "upstox_tech": {"ltp": 1500.0, "atr_14_pct": 2.0}},
        "red_flags": [],
        "book_context": ctx,
    }
    plan = compute_deterministic_position_plan(bundle, regime={"stance": "NEUTRAL"})
    assert plan["suggested_weight_pct"] == 1.5
    assert plan["size_tier"] == "STARTER"
    assert any("single_weight_room" in r for r in plan["reasons"])
