"""Unit tests for Phase A quant scoring, volatility stop floor, target/R:R,
stale-trigger replacement, rank_candidates bonus tags, and preferred_track.
"""

from __future__ import annotations

import pytest

from tl_tools.core.rules import classify_quality_and_timing, rank_candidates
from tl_tools.core.scoring import (
    _is_trigger_already_satisfied,
    apply_quant_layer,
    compute_quant_score,
    compute_trade_plan,
)


def _base_bundle(**ut_overrides):
    ut = {
        "ltp": 100.0,
        "pct_vs_dma50": 4.0,
        "pct_vs_dma200": 10.0,
        "rsi_14": 58.0,
        "vol_ratio_20d": 1.2,
        "atr_14_pct": 3.0,
        "rs_1m_pct": 4.0,
    }
    ut.update(ut_overrides)
    return {
        "metrics": {
            "Durability Score": 88,
            "Valuation Score": 78,
            "Momentum Score": 72,
            "PE TTM": 14.0,
            "ROE Annual %": 26.0,
            "ROCE Annual %": 28.0,
            "Revenue YoY Growth %": 22.0,
            "Net Profit YoY Growth %": 28.0,
        },
        "snapshot": {
            "url": "https://trendlyne.com/equity/1/TEST/test/",
            "upstox_tech": ut,
        },
        "red_flags": [],
        "classification": {"entry_timing": "READY", "track": "long_term"},
    }


class TestVolatilityStopFloor:
    def test_tight_swing_low_widened_to_atr_floor(self):
        # ATR 4% -> min_stop_pct = max(6.0, 3.0) = 6.0% -> floor = 94.0
        b = _base_bundle(ltp=100.0, atr_14_pct=4.0, swing_low_20d=99.0)
        plan = compute_trade_plan(b, track="swing")
        assert plan["invalidation_price"] == 94.0
        assert plan["risk_pct"] == 6.0

    def test_missing_atr_uses_horizon_matched_floor(self):
        b = _base_bundle(ltp=200.0, atr_14_pct=None, swing_low_20d=198.5)
        swing_plan = compute_trade_plan(b, track="swing")
        assert swing_plan["invalidation_price"] == 194.0
        assert swing_plan["risk_pct"] == 3.0
        lt_plan = compute_trade_plan(b, track="long_term")
        # Long-term compounders use wider 8% floor so routine weekly noise does not stop out
        assert lt_plan["invalidation_price"] == 184.0
        assert lt_plan["risk_pct"] == 8.0

    def test_valid_wider_stop_preserved(self):
        # Swing: ATR 2% -> floor 97.0; ATR*2 stop = 96.0; swing_low = 91.0 -> max(91, 96) = 96.0
        b = _base_bundle(ltp=100.0, atr_14_pct=2.0, swing_low_20d=91.0)
        plan_sw = compute_trade_plan(b, track="swing")
        assert plan_sw["invalidation_price"] == 96.0
        assert plan_sw["risk_pct"] == 4.0
        # Long-term: floor is 8% -> 92.0
        plan_lt = compute_trade_plan(b, track="long_term")
        assert plan_lt["invalidation_price"] == 92.0
        assert plan_lt["risk_pct"] == 8.0

    def test_apply_quant_layer_widens_tight_llm_stop(self):
        b = _base_bundle(ltp=100.0, atr_14_pct=3.0, swing_low_20d=99.2, high_52w=115.0)
        ev = {"ticker": "ABC", "conviction_score": 8, "invalidation_price": 99.0}
        out = apply_quant_layer(ev, b)
        # Default long_term track -> min_stop_pct = max(2.5*3.0, 8.0) = 8.0% -> floor = 92.0
        assert out["invalidation_price"] == 92.0
        assert out["risk_pct"] == 8.0
        assert out["target_price"] == 115.0
        assert out["target_source"] == "high_52w"
        assert out["reward_pct"] == 15.0
        assert out["rr_ratio"] == round(15.0 / 8.0, 2)


class TestTargetsAndRR:
    def test_consensus_is_reference_only_not_primary_target(self):
        b = _base_bundle(ltp=100.0, atr_14_pct=2.0, high_52w=130.0, swing_high_20d=115.0)
        b["consensus"] = {"target_price": 125.0}
        plan = compute_trade_plan(b)
        # Consensus is strictly expectations reference; target comes from valuation_base or structural resistance
        assert plan["target_price"] == 130.0
        assert plan["target_source"] == "high_52w"
        assert plan["consensus_reference"] == 125.0
        assert plan["consensus_gap_pct"] == 25.0

    def test_priority_valuation_base_over_resistance_and_consensus(self):
        b = _base_bundle(ltp=100.0, high_52w=140.0, swing_high_20d=115.0)
        b["consensus"] = {"metrics": {"target_price": 118.5}}
        b["valuation"] = {
            "status": "OK",
            "expected_upside_pct": 22.0,
            "scenarios": [{"name": "base", "fair_value": 124.0}],
        }
        plan = compute_trade_plan(b)
        assert plan["target_price"] == 124.0
        assert plan["target_source"] == "valuation_base"
        assert plan["consensus_reference"] == 118.5

    def test_snapshot_consensus_stored_as_reference_only(self):
        b = _base_bundle(ltp=100.0, high_52w=140.0)
        b["snapshot"]["consensus_target"] = 122.0
        plan = compute_trade_plan(b)
        assert plan["target_price"] == 140.0
        assert plan["target_source"] == "high_52w"
        assert plan["consensus_reference"] == 122.0

    def test_skips_targets_within_3pct_and_falls_back(self):
        b = _base_bundle(ltp=100.0, high_52w=102.5, swing_high_20d=112.0)
        b["consensus"] = {"target_price": 103.0}
        plan = compute_trade_plan(b)
        assert plan["target_price"] == 112.0
        assert plan["target_source"] == "swing_high_20d"
        assert plan["consensus_reference"] == 103.0

    def test_no_fabricated_target_when_absent(self):
        b = _base_bundle(ltp=100.0)
        plan = compute_trade_plan(b)
        assert plan["target_price"] is None
        assert plan["target_source"] == ""
        assert plan["reward_pct"] is None
        assert plan["rr_ratio"] is None

    def test_apply_quant_layer_preserves_explicit_llm_target(self):
        b = _base_bundle(ltp=100.0, atr_14_pct=2.0, high_52w=140.0)
        ev = {"ticker": "ABC", "target_price": 120.0, "target_source": "manual"}
        out = apply_quant_layer(ev, b)
        assert out["target_price"] == 120.0
        assert out["target_source"] == "manual"
        assert out["reward_pct"] == 20.0


class TestBrokenTrendCapAndVCPDryUp:
    def test_broken_trend_caps_score_at_5_and_flags_boolean(self):
        b = _base_bundle(pct_vs_dma200=-12.0, rs_1m_pct=-8.5, pct_vs_dma50=-6.0)
        q = compute_quant_score(b, horizon="long_term")
        assert q["broken_trend_cap"] is True
        assert q["quant_score"] <= 5
        # Long-term Grade-A compounder is NEVER PRIORITY_WATCHLIST on a broken trend,
        # but protected on CORE_WATCH -> TRACK_WAIT_FOR_ENTRY (wait for reclaim, never SKIP).
        assert q["two_score_bucket"] == "CORE_WATCH"
        assert q["quant_action"] == "TRACK_WAIT_FOR_ENTRY"
        # Swing horizon never puts a broken trend into actionable/wait lists.
        q_sw = compute_quant_score(b, horizon="swing_1w")
        assert q_sw["quant_action"] not in ("PRIORITY_WATCHLIST", "TRACK_WAIT_FOR_ENTRY")
        assert all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in q["quant_components"].values())

        out = apply_quant_layer({"ticker": "ABC"}, b, horizon="long_term")
        assert out["broken_trend_cap"] is True

    def test_broken_trend_not_triggered_when_only_one_condition(self):
        b1 = _base_bundle(pct_vs_dma200=-5.0, rs_1m_pct=-2.0)
        assert compute_quant_score(b1, horizon="long_term")["broken_trend_cap"] is False

        b2 = _base_bundle(pct_vs_dma200=5.0, rs_1m_pct=-8.0)
        assert compute_quant_score(b2, horizon="long_term")["broken_trend_cap"] is False

    def test_vcp_dry_up_treated_as_neutral_constructive_above_support(self):
        b_vcp = _base_bundle(vol_ratio_20d=0.5, pct_vs_dma50=-2.0, pct_vs_dma200=8.0, rsi_14=55.0)
        b_weak = _base_bundle(vol_ratio_20d=0.5, pct_vs_dma50=-2.0, pct_vs_dma200=-5.0, rsi_14=55.0)
        b_fk = _base_bundle(vol_ratio_20d=0.5, pct_vs_dma50=-2.0, pct_vs_dma200=8.0, rsi_14=55.0)
        b_fk["red_flags"] = [{"code": "FALLING_KNIFE", "severity": "warning", "detail": "fk"}]

        q_vcp = compute_quant_score(b_vcp, horizon="swing_1w")
        q_weak = compute_quant_score(b_weak, horizon="swing_1w")
        q_fk = compute_quant_score(b_fk, horizon="swing_1w")
        assert q_vcp["quant_components"]["trend"] > q_weak["quant_components"]["trend"]
        assert q_vcp["quant_components"]["trend"] > q_fk["quant_components"]["trend"]

        # Exact neutral 0.55 vs _lin(0.5, 0.4, 1.8) difference across 5 trend sub-parts -> ~0.96 pts on 0-10 scale
        expected_delta = (0.55 - (0.5 - 0.4) / 1.4) / 5.0 * 10.0
        assert q_vcp["quant_components"]["trend"] - q_fk["quant_components"]["trend"] == pytest.approx(
            expected_delta, abs=0.05
        )


class TestStaleTriggerGuard:
    def test_is_trigger_already_satisfied_variants(self):
        ut = {"ltp": 100.0, "pct_vs_dma50": 2.5, "pct_vs_dma20": -1.0, "rsi_14": 62.0, "vol_ratio_20d": 1.4}
        assert _is_trigger_already_satisfied({"kind": "price_above", "value": 98.0}, 100.0, ut) is True
        assert _is_trigger_already_satisfied({"kind": "price_above", "value": 98.0, "min_vol_ratio": 1.2}, 100.0, ut) is True
        assert _is_trigger_already_satisfied({"kind": "price_above", "value": 98.0, "min_vol_ratio": 1.8}, 100.0, ut) is False
        assert _is_trigger_already_satisfied({"kind": "dma_reclaim", "dma": 50}, 100.0, ut) is True
        assert _is_trigger_already_satisfied({"kind": "dma_reclaim", "dma": 20}, 100.0, ut) is False
        assert _is_trigger_already_satisfied({"kind": "rsi_above", "value": 60.0}, 100.0, ut) is True
        assert _is_trigger_already_satisfied({"kind": "rsi_above", "value": 65.0}, 100.0, ut) is False

    def test_apply_quant_layer_replaces_already_satisfied_rule(self):
        b = _base_bundle(ltp=150.0, pct_vs_dma50=5.0, rsi_14=58.0, vol_ratio_20d=1.3)
        ev = {
            "ticker": "XYZ",
            "revisit_trigger": "Close above 140",
            "trigger_rule": {"kind": "price_above", "value": 140.0, "min_vol_ratio": None},
        }
        out = apply_quant_layer(ev, b)
        assert out["trigger_replaced_reason"] == "already_satisfied_at_ltp"
        assert out["trigger_rule"]["kind"] != "price_above"
        assert not _is_trigger_already_satisfied(out["trigger_rule"], 150.0, b["snapshot"]["upstox_tech"])

    def test_apply_quant_layer_replaces_above_50dma_prose_when_already_above(self):
        b = _base_bundle(ltp=150.0, pct_vs_dma50=0.5, rsi_14=58.0, vol_ratio_20d=0.9)
        ev = {
            "ticker": "XYZ",
            "revisit_trigger": "Wait for move above 50-DMA",
            "trigger_rule": {"kind": "vol_ratio_above", "value": 1.5, "min_vol_ratio": 1.5},
        }
        out = apply_quant_layer(ev, b)
        assert out["trigger_replaced_reason"] == "already_satisfied_at_ltp"
        assert "50-dma" not in out["revisit_trigger"].lower()

    def test_compute_trade_plan_never_emits_satisfied_price_above_on_rounding(self):
        # pct_vs_dma50 = -0.001 at ltp 100.0 -> dma50 rounds to 100.0 == ltp!
        b = _base_bundle(ltp=100.0, pct_vs_dma50=-0.001, vol_ratio_20d=1.5, rsi_14=55.0)
        plan = compute_trade_plan(b, track="long_term")
        assert plan["trigger_rule"]["kind"] not in ("price_above", "dma_reclaim")


class TestRankCandidatesBonusesAndPreferredTrack:
    def test_rank_candidates_unchanged_when_optional_args_omitted(self):
        rows = [
            {"ticker": "AAA", "Durability Score": 80, "Valuation Score": 70, "Sector": "IT Services"},
            {"ticker": "BBB", "Durability Score": 60, "Valuation Score": 50, "Sector": "Metals"},
        ]
        ranked = rank_candidates(rows, preset="quality")
        assert ranked[0]["ticker"] == "AAA"
        assert "rank_bonus_tags" not in ranked[0]
        assert "rank_bonus_tags" not in ranked[1]
        assert ranked[0]["rank_score"] == 100.0
        assert ranked[1]["rank_score"] == 0.0

    def test_rank_candidates_applies_bounded_bonus_tags(self):
        rows = [
            {"ticker": "LEAD", "Durability Score": 70, "Valuation Score": 70, "Sector": "IT Services"},
            {"ticker": "LAG", "Durability Score": 70, "Valuation Score": 70, "Sector": "Metals & Mining"},
            {"ticker": "MID", "Durability Score": 70, "Valuation Score": 70, "Sector": "Textiles"},
        ]
        sec_rot = [
            {"sector": "IT", "ret_1m_pct": 6.0},
            {"sector": "PHARMA", "ret_1m_pct": 2.0},
            {"sector": "AUTO", "ret_1m_pct": -0.5},  # non-positive top-3 -> no bonus
            {"sector": "ENERGY", "ret_1m_pct": -1.5},  # > -2.0 -> no penalty
            {"sector": "METAL", "ret_1m_pct": -4.2},
        ]
        ranked = rank_candidates(
            rows,
            preset="quality",
            sector_rotation=sec_rot,
            rapid_results_tickers={"LEAD"},
            consensus_upside_by_ticker={"LEAD": 18.0, "MID": 14.9},
        )
        by_t = {r["ticker"]: r for r in ranked}
        # Base score for all equal rows = 50.0
        assert by_t["LEAD"]["rank_score"] == 59.0  # +4.0 +3.0 +2.0
        assert by_t["LEAD"]["rank_bonus_tags"] == ["sector_lead:IT", "rapid_results", "consensus_upside"]
        assert by_t["LAG"]["rank_score"] == 47.0  # -3.0
        assert by_t["LAG"]["rank_bonus_tags"] == ["sector_lag:METAL"]
        assert by_t["MID"]["rank_score"] == 50.0
        assert "rank_bonus_tags" not in by_t["MID"]

    def test_classify_quality_and_timing_preferred_track(self):
        b = _base_bundle()
        # READY + Momentum 72 defaults to swing
        assert classify_quality_and_timing(b)["track"] == "swing"
        # Explicit preferred_track keeps long_term screeners on long_term
        assert classify_quality_and_timing(b, preferred_track="long_term")["track"] == "long_term"
        assert classify_quality_and_timing(b, preferred_track="swing")["track"] == "swing"
        assert classify_quality_and_timing(b, preferred_track="auto")["track"] == "swing"
