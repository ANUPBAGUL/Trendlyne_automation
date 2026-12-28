"""Offline tests for signal_card.py, rules.py alpha guards/bonuses, and scoring.py adjustments."""

from __future__ import annotations

import pytest

from tl_tools.core.rules import (
    _match_sector_code,
    check_red_flags,
    compute_deterministic_position_plan,
    compute_market_regime,
    match_industry_entry,
    match_insider_stock,
    rank_candidates,
)
from tl_tools.core.scoring import compute_quant_score
from tl_tools.core.signal_card import build_signal_card, format_signal_card_prompt


def _base_bundle(**overrides):
    ut = {
        "ltp": 100.0,
        "pct_vs_dma50": 4.0,
        "pct_vs_dma200": 10.0,
        "rsi_14": 58.0,
        "vol_ratio_20d": 1.2,
        "atr_14_pct": 3.0,
        "rs_vs_nifty_1m": 4.5,
        "avg_tv_cr_20d": 12.0,
        "high_52w": 125.0,
    }
    if "upstox_tech" in overrides:
        ut.update(overrides.pop("upstox_tech"))
    b = {
        "ticker": "TESTCO",
        "metrics": {
            "stock_name": "Testco Textiles Ltd",
            "Sector": "Textiles",
            "Industry": "Textiles & Apparel",
            "Durability Score": 82.0,
            "Valuation Score": 68.0,
            "Momentum Score": 66.0,
            "PE TTM": 15.0,
            "ROE Annual %": 22.0,
            "ROCE Annual %": 24.0,
            "Revenue YoY Growth %": 18.0,
            "Net Profit YoY Growth %": 28.0,
        },
        "snapshot": {
            "url": "https://trendlyne.com/equity/123/TESTCO/testco-textiles-ltd/",
            "sector": "Textiles",
            "industry": "Textiles & Apparel",
            "upstox_tech": ut,
        },
        "shareholding": {"promoter_qoq_change": 0.6, "fii_qoq_change": 0.8},
        "red_flags": [],
        "classification": {"entry_timing": "READY", "track": "long_term"},
    }
    b.update(overrides)
    return b


class TestSignalCard:
    def test_polarity_valuation_and_cap_at_six(self):
        b_cheap = _base_bundle(
            consensus={"rating": "STRONG BUY", "upside_pct": 24.0, "analyst_count": 12, "target_price": 124.0},
            delivery={"latest_delivery_pct": 62.0, "week_avg_delivery_pct": 52.0, "rising": True},
        )
        # Focused bundle verifies Trendlyne Valuation Score polarity directly (>=60 cheap = bull)
        card_val = build_signal_card(_base_bundle())
        assert any("VALUATION: 68.0 (cheap)" in s for s in card_val["bull_signals"])

        # Crowded bundle with 8+ bull signals verifies strict <=6 capping and priority ordering
        card = build_signal_card(
            b_cheap,
            industry_results={"top": [{"industry": "Textiles", "pat_yoy_pct": 110.2, "pos": 168, "neg": 86}]},
            group_insider={"promoter_market_buys": [{"stock": "TESTCO"}]},
            global_macro={"backdrop": {"stance": "TAILWIND"}},
            pit_velocities={"deltas": {"durability_delta": {"delta": 5.0}, "momentum_delta": {"delta": 4.0}}},
        )
        assert card["ticker"] == "TESTCO"
        assert len(card["bull_signals"]) == 6
        assert any("INDUSTRY: Textiles PAT +110.2% (168+/86-)" in s for s in card["bull_signals"])
        assert "industry_results" in card["signals_used"]
        assert "global_macro" in card["signals_used"]

        # Expensive valuation (<40) must appear in bear_signals, never bull_signals
        b_exp_only = _base_bundle()
        b_exp_only["metrics"]["Valuation Score"] = 25.0
        card_exp_only = build_signal_card(b_exp_only)
        assert any("VALUATION: 25.0 (expensive)" in s for s in card_exp_only["bear_signals"])
        assert not any("VALUATION: 25.0" in s for s in card_exp_only["bull_signals"])

        b_exp = _base_bundle()
        b_exp["metrics"]["Valuation Score"] = 25.0
        b_exp["metrics"]["Durability Score"] = 40.0
        b_exp["shareholding"] = {"promoter_qoq_change": -1.2}
        b_exp["discover_risk_alerts"] = ["Resignation of Chief Financial Officer", "USFDA warning letter received"]
        b_exp["red_flags"] = [
            {"code": "FALLING_KNIFE", "severity": "warning", "detail": "fk"},
            {"code": "LOW_LIQUIDITY", "severity": "warning", "detail": "thin"},
            {"code": "HIGH_DEBT", "severity": "warning", "detail": "d/e 2.0"},
            {"code": "OVERBOUGHT_RSI", "severity": "warning", "detail": "rsi 79"},
        ]
        card_exp = build_signal_card(
            b_exp,
            industry_results={"weak": [{"industry": "Textiles", "pat_yoy_pct": -22.0, "pos": 10, "neg": 40}]},
            global_macro={"backdrop": {"stance": "HEADWIND"}},
        )
        assert len(card_exp["bear_signals"]) <= 6
        assert any("CRITICAL_BEAR" in s for s in card_exp["bear_signals"])
        assert not any("VALUATION: 25.0" in s for s in card_exp["bull_signals"])

    def test_all_six_conflict_rules(self):
        b = _base_bundle(
            upstox_tech={"rsi_14": 74.0, "avg_tv_cr_20d": 1.1, "rs_1m_pct": 8.0, "corp_action_suspect": True},
            consensus={"rating": "STRONG BUY", "upside_pct": -3.5},
            shareholding={"promoter_qoq_change": -1.5},
            discover_risk_alerts=["Resignation of Chief Financial Officer"],
            red_flags=[
                {"code": "FALLING_KNIFE", "severity": "warning", "detail": "fk"},
                {"code": "GOVERNANCE_RISK", "severity": "warning", "detail": "cfo"},
            ],
        )
        card = build_signal_card(
            b,
            industry_results={"top": [{"industry": "Textiles", "pat_yoy_pct": 45.0, "pos": 50, "neg": 10}]},
            quant_result={"quant_score": 4, "quant_action": "VERIFY_GAP", "quant_coverage_pct": 80.0, "quant_components": {}, "broken_trend_cap": True},
        )
        joined = "\n".join(card["conflicts"])
        assert len(card["conflicts"]) == 6
        assert "non-positive target upside" in joined
        assert "industry tailwind vs promoter selling" in joined
        assert "FALLING_KNIFE" in joined and "RSI 74.0" in joined and "broken_trend_cap" in joined
        assert "low liquidity" in joined
        assert "GOVERNANCE_RISK" in joined
        assert "CORP_ACTION_SUSPECT" in joined

    def test_handles_missing_partial_dicts_gracefully(self):
        card = build_signal_card({"ticker": "EMPTY"})
        assert card["ticker"] == "EMPTY"
        assert card["quant_prior"]["score"] == 0
        assert isinstance(card["data_gaps"], list) and len(card["data_gaps"]) >= 3
        prompt = format_signal_card_prompt(card)
        assert "STOCK_ID: EMPTY" in prompt

    def test_prompt_u_shaped_layout_order(self):
        b = _base_bundle(
            consensus={"rating": "BUY", "upside_pct": -2.0, "target_price": 98.0},
            discover_risk_alerts=["Resignation of CEO"],
        )
        card = build_signal_card(b)
        prompt = format_signal_card_prompt(card)
        idx_top = prompt.index("STOCK_ID: TESTCO")
        idx_track = prompt.index("TRACK:")
        idx_qp = prompt.index("QUANT_PRIOR:")
        idx_rr = prompt.index("STOP/TARGET/R:R:")
        idx_bull = prompt.index("BULL:")
        idx_bear = prompt.index("BEAR:")
        idx_conf = prompt.index("CONFLICTS:")
        idx_gaps = prompt.index("GAPS:")
        assert idx_top < idx_track < idx_qp < idx_rr < idx_bull < idx_bear < idx_conf < idx_gaps


class TestRulesAlphaGuards:
    def test_governance_risk_warning_and_critical(self):
        b_cfo = _base_bundle(discover_risk_alerts=["Resignation of Chief Financial Officer effective today"])
        flags_cfo = {f["code"]: f["severity"] for f in check_red_flags(b_cfo)}
        assert flags_cfo["GOVERNANCE_RISK"] == "warning"

        b_aud = _base_bundle(discover_risk_alerts=[{"headline": "Statutory resignation of auditor citing delays"}])
        flags_aud = {f["code"]: f["severity"] for f in check_red_flags(b_aud)}
        assert flags_aud["GOVERNANCE_RISK"] == "critical"

        b_fda = _base_bundle(discover_risk_alerts=["USFDA issues warning letter for Unit II"])
        flags_fda = {f["code"]: f["severity"] for f in check_red_flags(b_fda)}
        assert flags_fda["GOVERNANCE_RISK"] == "critical"

    def test_promoter_selling_from_shareholding_and_insider(self):
        b_sh = _base_bundle(shareholding={"promoter_qoq_change": -0.5})
        assert {f["code"]: f["severity"] for f in check_red_flags(b_sh)}["PROMOTER_SELLING"] == "warning"

        b_ok = _base_bundle(shareholding={"promoter_qoq_change": -0.49})
        assert "PROMOTER_SELLING" not in {f["code"] for f in check_red_flags(b_ok)}

        b_ins = _base_bundle(
            shareholding={"promoter_qoq_change": 0.0},
            insider_sast={"items": [{"category": "Promoter Group", "action": "Disposal", "mode": "Market Sale"}]},
        )
        assert {f["code"]: f["severity"] for f in check_red_flags(b_ins)}["PROMOTER_SELLING"] == "warning"

    def test_global_macro_headwind_sizing_haircut(self):
        b = _base_bundle(upstox_tech={"ltp": 100.0, "atr_14_pct": 4.0, "swing_low_20d": 90.0})
        regime_base = compute_market_regime(None)
        regime_hw = compute_market_regime({"global_macro": {"backdrop": {"stance": "HEADWIND"}}})
        assert regime_hw["global_macro_stance"] == "HEADWIND"
        plan_base = compute_deterministic_position_plan(b, regime=regime_base, red_flags=[])
        plan_hw = compute_deterministic_position_plan(b, regime=regime_hw, red_flags=[])
        assert "HEADWIND" not in plan_base["sizing_basis"]
        assert "macro HEADWIND 0.85x" in plan_hw["sizing_basis"]
        # raw_wt = min(10, 0.75 / 0.10) = 7.5; hw = 7.5 * 0.85 = 6.375 -> 6.4 (HALF)
        assert plan_hw["suggested_weight_pct"] == pytest.approx(round(plan_base["suggested_weight_pct"] * 0.85, 1), abs=0.1)

    def test_matching_guards_reject_substring_and_generic_token_collisions(self):
        # Promoter collateral: exact ticker/name only, never bidirectional substring.
        gi = {
            "promoter_market_buys": [{"stock": "Pearl Global Industries Ltd."}],
            "promoter_disposals": [{"stock": "Testco Textiles Ltd."}],
        }
        assert match_insider_stock("GLOBAL", "Global Education Ltd", gi) == (False, False)
        assert match_insider_stock("TESTCO", "Testco Textiles Ltd", gi) == (False, True)
        # Industry matching: public vs private sector banks must not collide on "sector"/"banks".
        assert match_industry_entry(
            "Public Sector Banks",
            [{"industry": "Private Sector Banks", "pat_yoy_pct": 30.0}],
        ) is None
        assert match_industry_entry("Public Sector Banks", [{"industry": "Banks", "pat_yoy_pct": 30.0}]) is None
        assert match_industry_entry("Banks", [{"industry": "Banks", "pat_yoy_pct": 30.0}])["pat_yoy_pct"] == 30.0
        assert match_industry_entry(
            "Pharmaceuticals",
            [{"industry": "Pharmaceuticals", "pat_yoy_pct": 20.0}],
        )["pat_yoy_pct"] == 20.0
        # Sector aliases: "biotech" is not IT; PSU bank is not private bank; generic labels still map.
        assert _match_sector_code("biotech", "IT") is False
        assert _match_sector_code("tech", "IT") is True
        assert _match_sector_code("public sector bank", "PVT_BANK") is False
        assert _match_sector_code("private sector bank", "PVT_BANK") is True
        assert _match_sector_code("banking", "PVT_BANK") is True
        # Truncated 45-char group-insider names must still match by strict prefix (even mid-word).
        long_name = "Alpha Beta Gamma Delta Epsilon Zeta Theta Kappa Lambda Holdings Ltd"
        assert len(long_name) > 45
        gi_trunc = {"promoter_market_buys": [{"stock": long_name[:45]}]}
        assert match_insider_stock("LONGCO", long_name, gi_trunc) == (True, False)

    def test_rank_candidates_industry_and_insider_bonuses_and_default_unchanged(self):
        rows = [
            {"ticker": "TOPB", "stock_name": "Topb Textiles Ltd", "Durability Score": 70, "Valuation Score": 70, "Sector": "Textiles"},
            {"ticker": "WEAKS", "stock_name": "Weaks Metals Ltd", "Durability Score": 70, "Valuation Score": 70, "Sector": "Metals"},
            {"ticker": "MID", "stock_name": "Mid Chem Ltd", "Durability Score": 70, "Valuation Score": 70, "Sector": "Chemicals"},
        ]
        # Unchanged default when optional args omitted
        default_ranked = rank_candidates(rows, preset="quality")
        assert all(r["rank_score"] == 50.0 and "rank_bonus_tags" not in r for r in default_ranked)

        ind = {
            "top": [{"industry": "Textiles", "pat_yoy_pct": 50.0}],
            "weak": [{"industry": "Metals", "pat_yoy_pct": -15.0}],
        }
        gi = {
            "promoter_market_buys": [{"stock": "Topb Textiles Ltd"}],
            "promoter_disposals": [{"stock": "WEAKS"}],
        }
        ranked = rank_candidates(rows, preset="quality", industry_results=ind, group_insider=gi)
        by_t = {r["ticker"]: r for r in ranked}
        assert by_t["TOPB"]["rank_score"] == 55.0  # +3.0 +2.0
        assert "group_insider_buy" in by_t["TOPB"]["rank_bonus_tags"]
        assert any(t.startswith("ind_top:") for t in by_t["TOPB"]["rank_bonus_tags"])
        assert by_t["WEAKS"]["rank_score"] == 44.0  # -3.0 -3.0
        assert "group_insider_sell" in by_t["WEAKS"]["rank_bonus_tags"]
        assert any(t.startswith("ind_weak:") for t in by_t["WEAKS"]["rank_bonus_tags"])
        assert by_t["MID"]["rank_score"] == 50.0
        assert "rank_bonus_tags" not in by_t["MID"]


class TestScoringOptionalSignals:
    def test_optional_consensus_delivery_insider_adjustments(self):
        # Use a mid-range bundle so adjustments clearly move components and score without clamping at 10
        base = {
            "metrics": {
                "Durability Score": 65,
                "Valuation Score": 55,
                "Momentum Score": 55,
                "PE TTM": 25.0,
                "ROE Annual %": 18.0,
                "ROCE Annual %": 19.0,
                "Revenue YoY Growth %": 10.0,
                "Net Profit YoY Growth %": 12.0,
            },
            "snapshot": {
                "url": "https://trendlyne.com/equity/1/MID/mid/",
                "rs_vs_nifty_1m": 1.0,
                "upstox_tech": {"ltp": 100.0, "pct_vs_dma50": 2.0, "pct_vs_dma200": 5.0, "rsi_14": 56.0, "vol_ratio_20d": 1.0},
            },
            "red_flags": [],
            "classification": {"entry_timing": "READY", "track": "long_term"},
        }
        q_base = compute_quant_score(base)
        assert "consensus_adj" not in q_base["quant_components"]
        assert "delivery_adj" not in q_base["quant_components"]
        assert "insider_adj" not in q_base["quant_components"]

        b_bull = dict(
            base,
            consensus={"upside_pct": 25.0},
            delivery={"delivery_chg_pp": 6.5, "up_day": True},
        )
        q_bull = compute_quant_score(b_bull)
        assert q_bull["quant_components"]["consensus_adj"] == 0.25
        assert q_bull["quant_components"]["delivery_adj"] == 0.25
        assert q_bull["quant_score"] >= q_base["quant_score"]

        b_bear = dict(
            base,
            consensus={"upside_pct": -8.0},
            insider_sast={"signal": "PROMOTER_DISPOSAL", "promoter_disposals": 1},
        )
        q_bear = compute_quant_score(b_bear)
        assert q_bear["quant_components"]["consensus_adj"] == -0.5
        assert q_bear["quant_components"]["insider_adj"] == -0.5
        assert q_bear["quant_score"] < q_base["quant_score"]
        assert all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in q_bear["quant_components"].values())
