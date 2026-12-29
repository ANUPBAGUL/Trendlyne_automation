"""Regression tests for the 3 live-scan fixes discovered in report_20261228_223952.md:
1. Investability pre-filter (ASM/GSM + avg_tv_cr_20d < 2.0 Cr/d) before snapshotting.
2. Pullback stop anchoring (never Invalidation > Entry) + R:R@Entry currency/Unicode dash parsing.
3. Hard ASM_GSM_SURVEILLANCE cap (<= 4, ALERT_ONLY/SKIP) in compute_quant_score().
"""

from __future__ import annotations

import graph
from tl_tools.core.scoring import apply_quant_layer, compute_quant_score, compute_trade_plan


def _strong_bundle(**ut_overrides):
    ut = {
        "ltp": 100.0,
        "pct_vs_dma50": 5.0,
        "pct_vs_dma200": 15.0,
        "rsi_14": 58.0,
        "vol_ratio_20d": 1.3,
        "atr_14_pct": 3.0,
        "rs_1m_pct": 8.0,
    }
    ut.update(ut_overrides)
    return {
        "metrics": {
            "Durability Score": 85,
            "Valuation Score": 75,
            "Momentum Score": 80,
            "PE TTM": 16.0,
            "ROE Annual %": 25.0,
            "ROCE Annual %": 28.0,
            "Revenue YoY Growth %": 24.0,
            "Net Profit YoY Growth %": 140.0,
        },
        "snapshot": {
            "url": "https://trendlyne.com/equity/1/TEST/test/",
            "upstox_tech": ut,
        },
        "red_flags": [],
        "classification": {"entry_timing": "READY", "track": "long_term"},
    }


class TestInvestabilityPrefilter:
    def test_excludes_asm_and_illiquid_keeps_clean(self):
        pool = [
            {"ticker": "515147", "BSE Code": "515147"},
            {"ticker": "MANAKSTEEL"},
            {"ticker": "BSEONLY", "BSE Code": "532123"},
            {"ticker": "ARFIN"},
            {"ticker": "CLEAN2"},
        ]
        asm_data = {
            "status": "ok",
            "by_ticker": {
                "MANAKSTEEL": {"term": "Long Term", "stage": "Stage I"},
                "532123": {"term": "Short Term", "stage": "Stage I"},
            },
        }
        tech = {
            "515147": {"avg_tv_cr_20d": 0.46},
            "ARFIN": {"avg_tv_cr_20d": 5.2},
            "CLEAN2": {"avg_tv_cr_20d": 2.0},
        }
        inv, excl, n_asm, n_liq = graph._filter_investable_candidates(
            pool, asm_data=asm_data, prefetched_tech=tech
        )
        assert [r["ticker"] for r in inv] == ["ARFIN", "CLEAN2"]
        assert [r["ticker"] for r in excl] == ["515147", "MANAKSTEEL", "BSEONLY"]
        assert n_asm == 2
        assert n_liq == 1

    def test_ignores_asm_when_list_unavailable(self):
        pool = [{"ticker": "MANAKSTEEL"}, {"ticker": "ARFIN"}]
        asm_data = {"status": "unavailable", "by_ticker": {"MANAKSTEEL": {"term": "ASM"}}}
        inv, excl, n_asm, n_liq = graph._filter_investable_candidates(
            pool, asm_data=asm_data, prefetched_tech={}
        )
        assert len(inv) == 2
        assert excl == []
        assert n_asm == 0
        assert n_liq == 0


class TestPullbackStopAndRREntry:
    def test_rsi_overbought_pullback_stop_strictly_below_entry(self):
        # SHAILY-like setup: LTP ~3868, 50-DMA ~3266 (+18.43% above 50-DMA), RSI 72.3
        pct50 = ((3868.0 - 3266.0) / 3266.0) * 100.0
        b = _strong_bundle(
            ltp=3868.0,
            pct_vs_dma50=round(pct50, 2),
            rsi_14=72.3,
            atr_14_pct=4.72,
            swing_low_20d=3500.0,
            high_52w=4100.0,
        )
        plan = compute_trade_plan(b, track="long_term")
        assert plan["entry_zone"].startswith("Pullback near 3266.")
        assert plan["pullback_entry"] is not None
        assert plan["invalidation_price"] is not None
        assert plan["invalidation_price"] < plan["pullback_entry"] < 3868.0
        # Long-term structural stop: 2.5 * 4.72% = 11.8% below pullback entry (3266), NOT LTP
        assert 11.0 <= plan["risk_pct"] <= 12.5
        assert plan["reward_pct"] is not None and plan["reward_pct"] > 20.0
        # Swing track keeps tighter tactical 1.5 * 4.72% = 7.08% stop
        swing_plan = compute_trade_plan(b, track="swing")
        assert 6.5 <= swing_plan["risk_pct"] <= 7.5

    def test_wait_pullback_stop_strictly_below_dma50(self):
        # EMUDHRA-like setup: LTP ~580, 50-DMA ~436, timing=WAIT
        pct50 = ((580.0 - 436.0) / 436.0) * 100.0
        b = _strong_bundle(
            ltp=580.0,
            pct_vs_dma50=round(pct50, 2),
            rsi_14=64.0,
            atr_14_pct=5.0,
            swing_low_20d=490.0,
            swing_high_20d=677.0,
        )
        b["classification"] = {"entry_timing": "WAIT", "track": "long_term"}
        plan = compute_trade_plan(b, track="long_term")
        assert plan["entry_zone"].startswith("Pullback near 436.")
        assert plan["invalidation_price"] < plan["pullback_entry"] < 580.0

    def test_apply_quant_layer_repairs_llm_stop_above_pullback_entry(self):
        pct50 = ((3868.0 - 3266.0) / 3266.0) * 100.0
        b = _strong_bundle(
            ltp=3868.0,
            pct_vs_dma50=round(pct50, 2),
            rsi_14=72.3,
            atr_14_pct=4.72,
            swing_low_20d=3500.0,
        )
        ev = {
            "ticker": "SHAILY",
            "entry_zone": "Pullback near 3266.0 (RSI cooldown)",
            "invalidation_price": 3594.42,  # invalid: above entry 3266!
        }
        out = apply_quant_layer(ev, b, horizon="long_term")
        assert out["invalidation_price"] < 3266.0

    def test_parse_entry_midpoint_currency_and_unicode_dash(self):
        assert graph._parse_entry_midpoint("₹108\u2011₹110") == 109.0
        assert graph._parse_entry_midpoint("Rs. 1,080 – Rs. 1,100") == 1090.0
        assert graph._parse_entry_midpoint("108-110") == 109.0
        assert graph._parse_entry_midpoint("Pullback near 3266.0 (RSI cooldown)") == 3266.0
        assert graph._parse_entry_midpoint("Wait for RSI > 35 reclaim") is None

    def test_report_renders_rr_at_entry_for_arfin_unicode_format(self):
        state = {
            "user_goal": "test",
            "selected_screener": "quality_growth",
            "evaluations": [
                {
                    "ticker": "ARFIN",
                    "conviction_score": 6,
                    "recommended_action": "TRACK_WAIT_FOR_ENTRY",
                    "one_line_verdict": "Strong earnings, wait for entry.",
                    "entry_zone": "₹108\u2011₹110",
                    "invalidation_price": 106.27,
                    "target_price": 124.85,
                    "target_source": "swing_high_20d",
                    "risk_pct": 8.9,
                    "reward_pct": 7.03,
                    "rr_ratio": 0.79,
                }
            ],
            "filtered_candidates": [],
            "deep_snapshots": [],
            "proposed_actions": [],
            "execution_logs": [],
            "data_gaps": [],
            "verification_summary": [],
        }
        md = graph.format_markdown_report(state)
        assert "R:R@Entry: 5.81" in md

    def test_report_suppresses_degenerate_rr_at_entry_under_2pct_stop(self):
        # CCL-like (mid=900, inv=898.63 -> 0.15% risk) and APCOTEXIND-like (mid=452.5, inv=443.73 -> 1.94% risk)
        state = {
            "user_goal": "test",
            "selected_screener": "self_pe_reset_compounders",
            "evaluations": [
                {
                    "ticker": "CCL",
                    "conviction_score": 6,
                    "recommended_action": "TRACK_WAIT_FOR_ENTRY",
                    "one_line_verdict": "Wait.",
                    "entry_zone": "890-910",
                    "invalidation_price": 898.63,
                    "target_price": 1018.0,
                },
                {
                    "ticker": "APCOTEXIND",
                    "conviction_score": 6,
                    "recommended_action": "TRACK_WAIT_FOR_ENTRY",
                    "one_line_verdict": "Wait.",
                    "entry_zone": "₹445 - ₹460",
                    "invalidation_price": 443.73,
                    "target_price": 585.0,
                },
            ],
            "filtered_candidates": [],
            "deep_snapshots": [],
            "proposed_actions": [],
            "execution_logs": [],
            "data_gaps": [],
            "verification_summary": [],
        }
        md = graph.format_markdown_report(state)
        assert "R:R@Entry:" not in md

    def test_verifier_grounds_industry_results_numbers(self):
        from tl_tools.core.verifier import verify_evaluation

        bundle = {
            "ticker": "APCOTEXIND",
            "metrics": {"Durability Score": 90.0},
            "snapshot": {"url": "https://trendlyne.com/equity/1/APCOTEXIND/apcotex/", "upstox_tech": {"ltp": 484.0}},
            "red_flags": [],
            "industry_results": {
                "top": [{"industry": "Auto Parts & Equipment", "pos": 127, "neg": 7, "pat_yoy_pct": 40.7}],
                "weak": [],
            },
        }
        ev = {
            "ticker": "APCOTEXIND",
            "conviction_score": 7,
            "recommended_action": "ALERT_ONLY",
            "one_line_verdict": "Strong sector tailwind.",
            "bull_points": ["Auto Parts PAT growth 40.7% [industry_results]", "Durability 90 [screener]"],
            "bear_risks": [],
        }
        _, report = verify_evaluation(ev, bundle, executed_sources={"screener", "industry_results"})
        assert report["unverified_numbers"] == []


class TestAsmSurveillanceQuantCap:
    def test_warning_asm_hard_capped_at_4_and_alert_only(self):
        b = _strong_bundle()
        base_q = compute_quant_score(b)
        assert base_q["quant_score"] >= 7
        assert base_q["surveillance_cap"] is False

        b["red_flags"] = [
            {
                "code": "ASM_GSM_SURVEILLANCE",
                "severity": "warning",
                "detail": "Active surveillance list: Long Term Stage I",
            }
        ]
        q = compute_quant_score(b)
        assert q["surveillance_cap"] is True
        assert q["quant_score"] <= 4
        assert q["quant_action"] in ("ALERT_ONLY", "SKIP")
        assert all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in q["quant_components"].values())

    def test_critical_asm_hard_capped_and_skip(self):
        b = _strong_bundle()
        b["red_flags"] = [
            {
                "code": "ASM_GSM_SURVEILLANCE",
                "severity": "critical",
                "detail": "Active surveillance list: Long Term Stage III",
            }
        ]
        q = compute_quant_score(b)
        assert q["surveillance_cap"] is True
        assert q["quant_score"] <= 4
        assert q["quant_action"] == "SKIP"
