"""Regression tests for 2026-12-30 live-discovered score & edge calibration bugs.

Covers:
1. Valuation growth fade toward nominal GDP + cyclical peak haircut + no low-PE doubling.
2. Multibagger profile requires rev_yoy & pat_yoy present and penalizes missing criteria.
3. Multibagger profile disqualifies negative valuation upside (e.g. BAYERCROP -7.46%).
4. Business score caps valuation boost when Trendlyne Valuation Score < 40 and flags
   sector-relative disagreement vs Q/V axes.
5. Timing score respects rules.py WAIT/FALLING_KNIFE and apply_quant_layer downgrades
   ACT_NOW -> CORE_WATCH when entry zone is breached.
"""

from __future__ import annotations

from tl_tools.core import scoring, valuation


def test_valuation_fades_peak_growth_and_does_not_double_cyclical_pe():
    # Low-PE cyclical refiner (CHENNPETRO-like: PE 4.5x, peak PAT +80%)
    cyc = {
        "ticker": "CHENNPETRO",
        "metrics": {
            "Sector": "Oil & Gas",
            "Industry": "Refineries",
            "PE TTM": 4.5,
            "Industry PE TTM": 15.0,
            "Market Cap": 17000.0,
            "PAT YoY Gr FY%": 80.0,
            "PAT YoY Gr Qtr%": 90.0,
        },
        "snapshot": {"upstox_tech": {"ltp": 1136.0}},
        "red_flags": [{"code": "CYCLICAL_PEAK_RISK", "severity": "warning"}],
    }
    v = valuation.compute_valuation(cyc)
    assert v["status"] == "OK"
    base_sc = next(s for s in v["scenarios"] if s["name"] == "base")
    # Growth haircut applied (not flat 30%!) and exit PE NOT doubled from 4.5x -> 8.0x
    assert base_sc["growth_pct"] <= 16.0
    assert base_sc["exit_pe"] == 4.5
    assert any("CYCLICAL_GROWTH_HAIRCUT_APPLIED" in w for w in v["warnings"])
    assert any("LOW_PE_NO_EXPANSION_FLOOR" in w for w in v["warnings"])
    assert v["expected_upside_pct"] < 40.0  # Was +263.88% before fix!


def test_valuation_fades_normal_high_growth_avoiding_identical_clamp_ties():
    def _mk(ann_g: float):
        return {
            "ticker": "TEST",
            "metrics": {"Sector": "Logistics", "PE TTM": 25.0, "Industry PE TTM": 35.0, "Market Cap": 5000.0, "PAT YoY Gr FY%": ann_g},
            "snapshot": {"upstox_tech": {"ltp": 300.0}},
        }

    v1 = valuation.compute_valuation(_mk(40.0))
    v2 = valuation.compute_valuation(_mk(106.0))
    assert v1["expected_upside_pct"] != v2["expected_upside_pct"]
    assert v1["expected_upside_pct"] < v2["expected_upside_pct"]


def test_multibagger_requires_growth_present_and_rejects_negative_upside():
    # APCOTEXIND-like: missing rev_yoy & pat_yoy must NOT score 100/100 HIGH_CONVICTION_SEED
    missing_g = {
        "metrics": {
            "Market Cap": 2513.7,
            "ROE Ann %": 22.0,
            "ROCE Ann %": 24.0,
            "Debt/Equity": 0.15,
            "Prom Pledge Qtr%": 0.0,
            "PE TTM": 22.0,
        },
        "snapshot": {"upstox_tech": {"ltp": 485.0, "avg_tv_cr_20d": 10.0}},
        "valuation": {"status": "OK", "verdict": "UNDERVALUED", "expected_upside_pct": 20.0},
        "forensics": {"status": "OK", "has_critical": False, "flags": []},
        "red_flags": [],
    }
    res_mg = scoring.assess_multibagger_profile(missing_g)
    assert res_mg["tier"] != "HIGH_CONVICTION_SEED"
    assert res_mg["score"] == 75  # 6 / 8 honest denominator

    # BAYERCROP-like: negative expected upside disqualifies even if metrics look good
    neg_up = {
        **missing_g,
        "metrics": {**missing_g["metrics"], "Rev Growth Ann YoY %": 18.0, "PAT YoY Gr FY%": 25.0},
        "valuation": {"status": "OK", "verdict": "FAIRLY_VALUED", "expected_upside_pct": -7.46},
    }
    res_neg = scoring.assess_multibagger_profile(neg_up)
    assert res_neg["candidate"] is False
    assert "negative_valuation_upside" in res_neg["failed_criteria"]


def test_business_sector_disagreement_and_timing_entry_consistency():
    # VRLLOG-like: strong absolute score vs weak sector-relative Q/V axes
    b = {
        "metrics": {
            "Durability Score": 85,
            "Valuation Score": 35.3,
            "Momentum Score": 72,
            "PE TTM": 22.0,
            "ROE Annual %": 24.0,
            "ROCE Annual %": 26.0,
            "Rev Growth Ann YoY %": 18.0,
            "PAT YoY Gr FY%": 25.0,
            "Piotroski Score": 8.0,
            "Debt/Equity": 0.1,
            "Prom Pledge Qtr%": 0.0,
        },
        "snapshot": {
            "upstox_tech": {
                "ltp": 5740.0,
                "pct_vs_dma50": 4.0,
                "pct_vs_dma200": 10.0,
                "rsi_14": 60.0,
                "rs_vs_nifty_1m": 5.0,
                "vol_ratio_20d": 1.3,
                "atr_14_pct": 2.5,
                "avg_tv_cr_20d": 15.0,
            }
        },
        "valuation": {"status": "OK", "verdict": "UNDERVALUED", "expected_upside_pct": 15.0},
        "forensics": {"status": "OK", "has_critical": False, "flags": []},
        "scorecard_axes": {"quality": {"score": 32.0}, "valuation": {"score": 36.0}},
        "classification": {"entry_timing": "WAIT", "track": "long_term"},
        "red_flags": [],
    }
    bs = scoring.compute_business_score(b)
    assert bs["sector_note"].startswith("SECTOR_DISAGREEMENT:")

    # Timing label never prints READY when classification.entry_timing is WAIT
    ts = scoring.compute_timing_score(b)
    assert ts["label"] == "WAIT"

    # Even if classification says READY, breached entry zone downgrades ACT_NOW -> CORE_WATCH
    b_ready = {**b, "classification": {"entry_timing": "READY", "track": "long_term"}}
    out = scoring.apply_quant_layer({"ticker": "PGHL", "entry_zone": "5500-5630"}, b_ready, horizon="long_term")
    assert out["entry_discipline"]["status"] == "WAIT_ENTRY_ZONE_BREACHED"
    assert out["two_score_bucket"] == "CORE_WATCH"


def test_verifier_benign_aliases_vs_strict_blocking_and_starter_tranche():
    import inspect

    import graph
    from tl_tools.core import verifier

    ev = {
        "ticker": "TEST",
        "conviction_score": 8,
        "recommended_action": "ADD_TO_WATCHLIST",
        "bull_points": ["Trend healthy above 50 DMA [technical]"],
        "bear_risks": ["Missing granular history [data_gaps]"],
        "one_line_verdict": "Clean setup.",
        "invalidation_price": 90.0,
    }
    bundle = {
        "ticker": "TEST",
        "metrics": {"Durability Score": 85, "ROE Annual %": 22.0},
        "snapshot": {"url": "https://trendlyne.com/equity/1/TEST/x/", "snapshot_status": "ok", "upstox_tech": {"ltp": 100.0, "pct_vs_dma50": 4.0}},
        "red_flags": [],
        "classification": {"entry_timing": "READY", "track": "long_term"},
    }
    _, ver_ok = verifier.verify_evaluation(ev, bundle, {"screener", "snapshot", "upstox"})
    assert ver_ok["invalid_sources"] == []

    # Without snapshot/upstox, [technical] is still rejected; fabricated tags are always rejected
    _, ver_no_src = verifier.verify_evaluation(ev, bundle, {"screener"})
    assert "technical" in ver_no_src["invalid_sources"]
    ev_fake = {**ev, "bull_points": ["Claim [fake_feed]"]}
    _, ver_fake = verifier.verify_evaluation(ev_fake, bundle, {"screener", "snapshot", "upstox"})
    assert "fake_feed" in ver_fake["invalid_sources"]

    # Starter tranche hint set on clean Grade-A CORE_WATCH with positive valuation upside
    cw = {
        "metrics": {"Durability Score": 86, "Valuation Score": 68, "PE TTM": 20.0, "ROE Annual %": 24.0, "ROCE Annual %": 26.0, "Rev Growth Ann YoY %": 20.0, "PAT YoY Gr FY%": 26.0, "Piotroski Score": 8.0, "Debt/Equity": 0.1, "Prom Pledge Qtr%": 0.0},
        "snapshot": {"upstox_tech": {"ltp": 100.0, "pct_vs_dma50": -3.0, "pct_vs_dma200": 4.0, "rsi_14": 46.0, "atr_14_pct": 2.0}},
        "valuation": {"status": "OK", "verdict": "UNDERVALUED", "expected_upside_pct": 22.0},
        "forensics": {"status": "OK", "has_critical": False, "flags": []},
        "classification": {"entry_timing": "WAIT", "track": "long_term"},
        "red_flags": [],
    }
    out_cw = scoring.apply_quant_layer({"ticker": "TEST"}, cw, horizon="long_term")
    assert out_cw["two_score_bucket"] == "CORE_WATCH"
    assert out_cw["accumulation_hint"] == "STARTER_TRANCHE_ELIGIBLE"

    # Suppressed on FALLING_KNIFE
    cw_fk = {**cw, "red_flags": [{"code": "FALLING_KNIFE", "severity": "warning"}]}
    assert scoring.apply_quant_layer({"ticker": "TEST"}, cw_fk, horizon="long_term")["accumulation_hint"] == ""

    assert "CALIBRATION RULE:" in inspect.getsource(graph)
