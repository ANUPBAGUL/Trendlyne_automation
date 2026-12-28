"""Offline tests for deterministic scoring.py and SIGNATURE_COLUMNS plugin consensus."""

from __future__ import annotations

from pathlib import Path

from tl_tools import loader
from tl_tools.core.cache import TTLCache
from tl_tools.core.scoring import apply_quant_layer, compute_quant_score, compute_trade_plan


def test_quant_score_re_normalizes_present_signals_and_never_invents_missing():
    # Minimal bundle with only durability & PE (must report partial coverage, not fabricate growth/RS)
    minimal = {
        "metrics": {"Durability Score": 85, "PE TTM": 15.0},
        "snapshot": {"url": "https://trendlyne.com/equity/1/MIN/min/"},
        "red_flags": [],
        "classification": {"entry_timing": "READY", "track": "long_term"},
    }
    q = compute_quant_score(minimal, regime={"stance": "NEUTRAL", "tape_1d": "NEUTRAL"}, horizon="long_term")
    assert 1 <= q["quant_score"] <= 10
    assert 0.0 < q["quant_coverage_pct"] < 100.0
    assert set(q["quant_components"].keys()) == {"quality", "valuation", "flag_penalty", "regime_adj"}

    # Empty bundle returns honest 0% coverage + VERIFY_GAP
    empty = {"metrics": {}, "snapshot": {}, "red_flags": []}
    q_empty = compute_quant_score(empty)
    assert q_empty["quant_score"] == 0
    assert q_empty["quant_coverage_pct"] == 0.0
    assert q_empty["quant_action"] == "VERIFY_GAP"


def test_quant_score_gates_falling_knife_and_risk_off():
    b_fk = {
        "metrics": {"Durability Score": 90, "Valuation Score": 75, "PE TTM": 8.0, "ROE Annual %": 25.0},
        "snapshot": {
            "url": "https://trendlyne.com/equity/1/FK/fk/",
            "upstox_tech": {"ltp": 108.85, "pct_vs_dma50": -11.1, "rsi_14": 24.4, "atr_14_pct": 3.5},
        },
        "red_flags": [{"code": "FALLING_KNIFE", "severity": "warning", "detail": "falling"}],
        "classification": {"entry_timing": "FALLING_KNIFE", "track": "swing"},
    }
    q = compute_quant_score(b_fk, regime={"stance": "RISK_OFF", "tape_1d": "RISK_OFF"})
    assert q["quant_action"] in ("TRACK_WAIT_FOR_ENTRY", "SKIP")

    plan = compute_trade_plan(b_fk, track="swing")
    assert plan["invalidation_price"] is not None and plan["invalidation_price"] < 108.85
    assert plan["trigger_rule"]["kind"] == "rsi_above"
    assert plan["trigger_rule"]["min_vol_ratio"] == 1.0


def test_apply_quant_layer_repairs_broken_llm_trade_plan_fields():
    # Mirrors SEAMECLTD invalid stop (>LTP), CHENNPETRO unrealistic entry_zone, SKMEGGPROD volume mismatch
    bundle = {
        "metrics": {"Durability Score": 90, "Valuation Score": 60, "PE TTM": 10.5},
        "snapshot": {
            "url": "https://trendlyne.com/equity/1/SEA/sea/",
            "upstox_tech": {
                "ltp": 1383.2,
                "pct_vs_dma50": -7.8,
                "atr_14_pct": 3.0,
                "swing_low_20d": 1310.0,
                "rsi_14": 42.8,
            },
        },
        "red_flags": [],
        "classification": {"entry_timing": "WAIT", "track": "long_term"},
    }
    bad_llm = {
        "ticker": "SEAMECLTD",
        "conviction_score": 7,
        "recommended_action": "ALERT_ONLY",
        "entry_zone": "1550-1580",  # >12% above LTP without reclaim qualifier
        "invalidation_price": 1400.0,  # > LTP!
        "revisit_trigger": "Break above 50DMA on higher volumes",
        "trigger_rule": {"kind": "price_above", "value": 1500.0, "min_vol_ratio": None},
    }
    fixed = apply_quant_layer(bad_llm, bundle, regime={"stance": "NEUTRAL"}, horizon="long_term")
    assert fixed["invalidation_price"] < 1383.2
    assert "Reclaim above" in fixed["entry_zone"]
    assert fixed["trigger_rule"]["min_vol_ratio"] == 1.2
    assert fixed["quant_score"] >= 1
    assert fixed["quant_coverage_pct"] > 0


def test_loader_skips_approved_plugins_missing_signature_columns(tmp_path: Path):
    # Real approved plugins declare SIGNATURE_COLUMNS; quality_growth CSV lacks them!
    rows_generic = [
        {
            "ticker": "CHENNPETRO",
            "Durability Score": 85,
            "Valuation Score": 72,
            "PE TTM": 3.03,
            "Market Cap": 17000,
            "ROE Annual %": 27.9,
        },
        {
            "ticker": "HINDZINC",
            "Durability Score": 95,
            "Valuation Score": 51,
            "PE TTM": 10.8,
            "Market Cap": 225000,
            "ROE Annual %": 61.0,
        },
    ]
    out = loader.run_matching_approved_plugins(
        rows_generic,
        track="long_term",
        top_n=5,
        cache=TTLCache(db_path=tmp_path / "c1.db"),
    )
    assert out["consensus_by_ticker"] == {}
    assert all(u["status"] == "missing_columns" for u in out["used"])

    # When real plugin signature columns DO exist, the matching plugin runs cleanly
    rows_with_ind = [
        dict(r, **{"Industry PE TTM": 20.0, "Industry Return on Equity ROE": 12.0})
        for r in rows_generic
    ]
    out2 = loader.run_matching_approved_plugins(
        rows_with_ind,
        track="long_term",
        top_n=5,
        cache=TTLCache(db_path=tmp_path / "c2.db"),
    )
    by_tool = {u["tool"]: u["status"] for u in out2["used"]}
    assert by_tool["rel_sector_compounders"] == "ok"
    assert by_tool["ocf_compounders_5y"] == "missing_columns"
    assert by_tool["self_pe_reset_compounders"] == "missing_columns"

    # Partial signature coverage must NOT run new approved plugins and create fake consensus.
    rows_partial = [dict(rows_generic[0], **{"Operating Profit Qtr Margin% YoY Change": 1.2})]
    out3 = loader.run_matching_approved_plugins(
        rows_partial,
        track="long_term",
        top_n=5,
        cache=TTLCache(db_path=tmp_path / "c3.db"),
    )
    by_tool3 = {u["tool"]: u for u in out3["used"]}
    assert by_tool3["cashflow_margin_expanders"]["status"] == "missing_columns"
    assert out3["consensus_by_ticker"] == {}


def test_quant_score_matches_double_spaced_trendlyne_columns_and_zero_values():
    bundle = {
        "metrics": {
            "Durability Score": 85,
            "Valuation Score": 72,
            "Momentum Score": 55,
            "PE TTM": 12.0,
            "ROE Ann  %": 20.0,
            "ROCE Ann  %": 24.0,
            "Rev  Growth Ann  YoY %": 0.0,
            "PAT YoY Gr  FY%": 18.0,
        },
        "snapshot": {
            "url": "https://trendlyne.com/equity/1/TEST/test/",
            "rs_vs_nifty_1m": 3.5,
            "upstox_tech": {"ltp": 100.0, "pct_vs_dma50": 4.0, "pct_vs_dma200": 8.0, "rsi_14": 58.0, "vol_ratio_20d": 1.3},
        },
        "red_flags": [],
        "classification": {"entry_timing": "READY", "track": "long_term"},
    }
    q = compute_quant_score(bundle, regime={"stance": "NEUTRAL", "tape_1d": "NEUTRAL"}, horizon="long_term")
    assert q["quant_coverage_pct"] == 100.0
    assert "growth" in q["quant_components"]
    assert q["quant_components"]["growth"] > 0

