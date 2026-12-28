"""Offline tests for deterministic Indian delivery cost / slippage model."""

from __future__ import annotations

import math

import pytest

from tl_tools.core import costs


def test_leg_charges_nse_delivery_buy_and_sell_decomposition():
    buy = costs.compute_leg_charges(100_000.0, side="BUY", exchange="NSE")
    assert buy["stt"] == pytest.approx(100.0, abs=1e-6)
    assert buy["exchange"] == pytest.approx(2.97, abs=1e-6)
    assert buy["sebi"] == pytest.approx(0.10, abs=1e-6)
    assert buy["stamp"] == pytest.approx(15.0, abs=1e-6)
    assert buy["dp"] == 0.0
    assert buy["gst"] == pytest.approx(0.18 * (2.97 + 0.10), abs=1e-6)
    assert buy["total"] == pytest.approx(
        buy["stt"] + buy["exchange"] + buy["sebi"] + buy["stamp"] + buy["dp"] + buy["gst"], abs=1e-6
    )

    sell = costs.compute_leg_charges(100_000.0, side="SELL", exchange="NSE")
    assert sell["stt"] == pytest.approx(100.0, abs=1e-6)
    assert sell["stamp"] == 0.0
    assert sell["dp"] == pytest.approx(15.0, abs=1e-9)
    assert sell["gst"] == pytest.approx(0.18 * (2.97 + 0.10 + 15.0), abs=1e-6)
    assert sell["total"] > buy["total"]


def test_bse_exchange_fee_and_tiny_order_dp_dominance():
    bse = costs.compute_leg_charges(100_000.0, side="BUY", exchange="BSE")
    nse = costs.compute_leg_charges(100_000.0, side="BUY", exchange="NSE")
    assert bse["exchange"] > nse["exchange"]
    small = costs.compute_leg_charges(2_000.0, side="SELL", exchange="NSE")
    assert small["dp"] == 15.0
    assert small["total"] / 2_000.0 * 100.0 > 0.5


def test_round_trip_cost_pct_and_invalid_inputs():
    pct = costs.round_trip_cost_pct(100.0, 110.0, 1000.0)
    assert pct > 0.2
    with pytest.raises(ValueError):
        costs.compute_leg_charges(-1.0, side="BUY")
    with pytest.raises(ValueError):
        costs.compute_leg_charges(100.0, side="SIDEWAYS")
    with pytest.raises(ValueError):
        costs.compute_leg_charges(float("nan"), side="BUY")


def test_slippage_scales_with_participation_and_unknown_adv_is_conservative():
    s0 = costs.compute_slippage_bps(adv_inr=1e8, order_value_inr=0.0, atr_pct=2.0)
    assert s0["total_bps"] == pytest.approx(5.0, abs=1e-6)
    assert s0["basis"] == "adv_model"

    s1 = costs.compute_slippage_bps(adv_inr=1e8, order_value_inr=2e6, atr_pct=2.0)  # 2% ADV
    s2 = costs.compute_slippage_bps(adv_inr=1e8, order_value_inr=8e6, atr_pct=2.0)  # 8% ADV
    assert s1["participation_pct"] == pytest.approx(2.0)
    assert s1["impact_bps"] > 0
    assert s2["impact_bps"] > s1["impact_bps"]
    assert math.isclose(s1["impact_bps"] / s2["impact_bps"], math.sqrt(0.02 / 0.08), rel_tol=1e-6)

    unknown = costs.compute_slippage_bps(adv_inr=None, order_value_inr=100_000.0, atr_pct=None)
    assert unknown["basis"] == "unknown_adv_conservative"
    assert unknown["total_bps"] >= 100.0
    assert unknown["atr_assumed"] is True

    capped = costs.compute_slippage_bps(adv_inr=1e5, order_value_inr=1e9, atr_pct=20.0)
    assert capped["total_bps"] <= costs.DEFAULT_COST_MODEL["max_slippage_bps"]


def test_fill_price_and_max_position_cap():
    assert costs.apply_fill_price(100.0, "BUY", 100.0) == pytest.approx(101.0)
    assert costs.apply_fill_price(100.0, "SELL", 100.0) == pytest.approx(99.0)
    assert costs.max_position_value_inr(1e8) == pytest.approx(5e6)
    assert costs.max_position_value_inr(None) is None
    assert costs.max_position_value_inr(0) is None
