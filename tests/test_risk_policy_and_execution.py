"""Offline tests for portfolio kill-switch, clusters/heat, partial exits & entry discipline."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tl_tools.core import scoring
from tl_tools.core.portfolio import (
    cluster_by_return_correlation,
    evaluate_portfolio_kill_switch,
    get_ticker_portfolio_context,
    load_portfolio,
    sector_cluster,
)
from tl_tools.core.rules import check_red_flags, compute_deterministic_position_plan


def test_sector_cluster_and_correlation_cluster_helper():
    assert sector_cluster("PVT_BANK") == "BFSI"
    assert sector_cluster("BANKING") == "BFSI"
    assert sector_cluster("IT") == "IT"
    assert sector_cluster("software") == "IT"
    assert sector_cluster("Pharmaceuticals") == "PHARMA"
    assert sector_cluster("Automobiles & Auto Components") == "AUTO"
    assert sector_cluster("") == "UNKNOWN"

    # Two strongly correlated series merge; anti-correlated/short series don't
    up = [float(i % 5) for i in range(50)]
    up2 = [x * 2.0 for x in up]
    alt = [float((-i) % 5) * -1.0 for i in range(50)]
    res = cluster_by_return_correlation({"A": up, "B": up2, "C": alt}, {"A": up, "B": up2, "C": alt})
    assert res["status"] == "OK"
    assert res["clusters"]["A"] == res["clusters"]["B"]
    assert res["clusters"]["A"] != res["clusters"]["C"]
    short = cluster_by_return_correlation(["A", "B"], {"A": [1, 2], "B": [1, 2]}, min_overlap=40)
    assert short["status"] == "INSUFFICIENT_HISTORY"


def test_kill_switch_thresholds_and_red_flag():
    assert evaluate_portfolio_kill_switch({"current_drawdown_pct": 14.9})["level"] == "AMBER"
    red = evaluate_portfolio_kill_switch({"current_drawdown_pct": 15.0})
    assert red["level"] == "RED" and red["allow_new_entries"] is False

    red2 = evaluate_portfolio_kill_switch({"current_drawdown_pct": 10.0}, {"stance": "RISK_OFF"})
    assert red2["level"] == "RED"

    red3 = evaluate_portfolio_kill_switch({}, {"sub_regime": "BEAR_DEFENSIVE", "india_vix": 22.0})
    assert red3["level"] == "RED"

    amber = evaluate_portfolio_kill_switch({}, {"sub_regime": "BEAR_DEFENSIVE", "india_vix": 18.0})
    assert amber["level"] == "AMBER"
    assert evaluate_portfolio_kill_switch({}, {"stance": "RISK_ON", "india_vix": 12.0})["level"] == "GREEN"

    # RED emits critical red flag and blocks sizing
    book = get_ticker_portfolio_context(
        "INFY", "IT", load_portfolio(Path("does_not_exist.json")), regime={"stance": "RISK_ON"}
    )
    bundle = {
        "metrics": {},
        "snapshot": {"url": "https://trendlyne.com/equity/1/I/i/", "upstox_tech": {"ltp": 100.0, "atr_14_pct": 2.0}},
        "red_flags": [],
        "book_context": {
            **book,
            "portfolio_configured": True,
            "held_count": 0,
            "max_positions": 15,
            "cash_pct": 100.0,
            "deployable_cash_pct": 80.0,
            "sector_room_pct": 25.0,
            "cluster_room_pct": 35.0,
            "gross_room_pct": 80.0,
            "heat_room_pct": 4.0,
            "kill_switch": red,
        },
    }
    flags = check_red_flags(bundle)
    assert any(f["code"] == "PORTFOLIO_KILL_SWITCH" and f["severity"] == "critical" for f in flags)
    plan = compute_deterministic_position_plan(bundle, {"stance": "RISK_ON"}, [], {})
    assert plan["size_tier"] == "NONE"
    assert plan["suggested_weight_pct"] == 0.0
    assert any("kill_switch_red" in r for r in plan["reasons"])


def test_cluster_gross_heat_caps_and_loader(tmp_path: Path):
    fp = tmp_path / "portfolio.json"
    fp.write_text(
        json.dumps(
            {
                "total_capital_inr": 1000000,
                "cash_pct": 50.0,
                "min_cash_pct": 10.0,
                "max_single_weight_pct": 10.0,
                "max_sector_weight_pct": 25.0,
                "max_correlation_cluster_pct": 35.0,
                "max_portfolio_heat_pct": 4.0,
                "holdings": [
                    {"ticker": "HDFCBANK", "sector": "BANKING", "weight_pct": 17.0, "risk_pct": 8.0},
                    {"ticker": "BAJFINANCE", "sector": "NBFC", "weight_pct": 17.0, "risk_pct": 8.0},
                ],
            }
        ),
        encoding="utf-8",
    )
    p = load_portfolio(fp)
    assert p["cluster_weights_pct"]["BFSI"] == 34.0
    # heat = 17*8/100 + 17*8/100 = 2.72 -> complete
    assert p["open_heat_pct"] == pytest.approx(2.72)
    assert p["heat_incomplete"] is False

    ctx = get_ticker_portfolio_context("HDFCLIFE", "INSURANCE", p, regime={"stance": "RISK_ON", "sub_regime": "SIDEWAYS_CHOP"})
    assert ctx["cluster"] == "BFSI"
    assert ctx["cluster_weight_pct"] == 34.0
    assert ctx["cluster_room_pct"] == 1.0
    assert ctx["heat_room_pct"] == pytest.approx(1.28)
    assert ctx["gross_room_pct"] == pytest.approx(70.0 - 34.0)  # SIDEWAYS gross cap 70%, invested 34%

    bundle = {
        "metrics": {},
        "snapshot": {"url": "https://trendlyne.com/equity/1/S/s/", "upstox_tech": {"ltp": 100.0, "atr_14_pct": 2.0}},
        "red_flags": [],
        "book_context": ctx,
    }
    plan = compute_deterministic_position_plan(
        bundle, {"stance": "RISK_ON", "sub_regime": "SIDEWAYS_CHOP"}, [], {"invalidation_price": 90.0}
    )
    assert plan["suggested_weight_pct"] <= 1.0
    assert any("cluster_room" in r for r in plan["reasons"])
    assert plan["new_trade_heat_pct"] <= 1.28 + 1e-6

    # incomplete heat must be None, not fabricated
    fp2 = tmp_path / "incomplete.json"
    fp2.write_text(
        json.dumps({"holdings": [{"ticker": "X", "sector": "IT", "weight_pct": 10.0}]}),
        encoding="utf-8",
    )
    p2 = load_portfolio(fp2)
    assert p2["open_heat_pct"] is None
    assert p2["heat_incomplete"] is True


def test_partial_exit_plan_cases():
    none = scoring.compute_partial_exit_plan(100, 105, 120)
    assert none["reason"] == "invalid_levels" and none["tiers"] == []
    low = scoring.compute_partial_exit_plan(100, 90, 108)
    assert low["reason"] == "target_below_1R" and low["tiers"] == []
    one = scoring.compute_partial_exit_plan(100, 90, 112)  # 1.2R
    assert len(one["tiers"]) == 1 and one["tiers"][0]["trim_pct"] == 50.0
    assert one["runner"]["remaining_pct"] == 50.0
    two = scoring.compute_partial_exit_plan(100, 90, 125)  # 2.5R
    assert len(two["tiers"]) == 2
    assert two["tiers"][0]["price"] == 110.0 and two["tiers"][0]["trim_pct"] == 33.33
    assert two["tiers"][1]["price"] == 120.0 and two["tiers"][1]["trim_pct"] == 33.33
    assert two["runner"]["remaining_pct"] == 33.34
    assert two["tiers"][0]["stop_after"] <= two["tiers"][1]["stop_after"]


def _disc_bundle(tech: dict, upcoming=None):
    return {
        "metrics": {},
        "snapshot": {"url": "https://trendlyne.com/equity/1/T/t/", "upstox_tech": tech},
        "red_flags": [],
        "upcoming_events": upcoming or [],
    }


def test_entry_discipline_session_chase_event_and_partial_wired():
    ist = timezone(timedelta(hours=5, minutes=30))
    # Monday 10:30 IST -> in session, clean
    clean = _disc_bundle({"ltp": 100.0, "rsi_14": 55.0, "pct_vs_dma50": 3.0, "atr_14_pct": 2.0, "avg_tv_cr_20d": 12.0})
    plan = {"entry_zone": "99-101", "trigger_rule": {"kind": "vol_ratio_above"}}
    res = scoring.evaluate_entry_discipline(clean, plan, now_ist=datetime(2026, 12, 28, 10, 30, tzinfo=ist))
    assert res["status"] == "ALLOW"
    assert res["order_type"] == "LIMIT"
    assert res["limit_price"] == 100.0

    # after hours -> next session
    res_late = scoring.evaluate_entry_discipline(clean, plan, now_ist=datetime(2026, 12, 28, 16, 0, tzinfo=ist))
    assert res_late["status"] == "PLAN_FOR_NEXT_SESSION"
    assert res_late["next_window_ist"] is not None

    # chase / extended
    ext = _disc_bundle({"ltp": 100.0, "rsi_14": 76.0, "pct_vs_dma50": 3.0, "atr_14_pct": 2.0})
    assert scoring.evaluate_entry_discipline(ext, plan, now_ist=datetime(2026, 12, 28, 10, 30, tzinfo=ist))["status"] == "NO_CHASE"

    # above entry zone by >1.5%
    breach = _disc_bundle({"ltp": 105.0, "rsi_14": 55.0, "pct_vs_dma50": 3.0, "atr_14_pct": 2.0})
    assert scoring.evaluate_entry_discipline(breach, plan, now_ist=datetime(2026, 12, 28, 10, 30, tzinfo=ist))["status"] == "WAIT_ENTRY_ZONE_BREACHED"

    # binary event within 1 day
    ev = _disc_bundle(
        {"ltp": 100.0, "rsi_14": 55.0, "pct_vs_dma50": 3.0, "atr_14_pct": 2.0},
        upcoming=[{"date": "2026-12-29", "purpose": "Results", "is_binary": True, "days_away": 1}],
    )
    assert scoring.evaluate_entry_discipline(ev, plan, now_ist=datetime(2026, 12, 28, 10, 30, tzinfo=ist))["status"] == "WAIT_EVENT_CLEAR"

    # apply_quant_layer attaches partial exits & entry discipline
    bundle = _disc_bundle(
        {
            "ltp": 100.0,
            "atr_14_pct": 2.0,
            "swing_low_20d": 90.0,
            "pct_vs_dma50": 4.0,
            "rsi_14": 55.0,
            "high_52w": 130.0,
        }
    )
    out = scoring.apply_quant_layer(
        {"ticker": "T", "invalidation_price": 90.0, "target_price": 130.0, "recommended_action": "TRACK_WAIT_FOR_ENTRY"},
        bundle,
        regime={"stance": "NEUTRAL"},
    )
    assert out["partial_exits"]["tiers"]
    assert out["entry_discipline"]["order_type"] == "LIMIT"
