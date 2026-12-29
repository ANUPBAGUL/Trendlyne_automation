"""Offline tests for 2026 gold-standard research methodology upgrades.

Covers:
1. Material group_insider dedupe + noise filtering (unknown amounts preserved).
2. Flat-list broker_actions handling in lenses.build_pool_context.
3. Mauboussin expectations-first scenario anchors (consensus_reference vs base).
4. Horizon-matched stop floors (swing tactical vs long_term structural, 25% cap).
5. Un-anchored Analyst (analysis_memo) + genuinely cross-provider Pre-Mortem Critic.
6. Lopez de Prado validation primitives: DSR, Purged/Embargoed CV, CSCV PBO.
"""

from __future__ import annotations

import inspect
from datetime import date, timedelta
from pathlib import Path

import config
import graph
from tl_tools.approved.trendlyne_alpha import parse_group_insider_rows
from tl_tools.core import lenses, validation
from tl_tools.core.scoring import _volatility_floor_stop, compute_trade_plan
from tl_tools.core.thesis import derive_scenario_anchors


def test_group_insider_dedupes_and_filters_immaterial_noise():
    rows = [
        ["STOCK", "CLIENT", "CATEGORY", "ACTION", "REPORTED", "QTY", "POST", "TR%", "PX", "VAL", "PERIOD", "REG", "SEC", "MODE"],
        # Duplicate material buy -> counted once
        ["Alpha Ltd", "Founder Trust", "Promoter", "Acquisition", "28 Dec 2026", "100000", "55%", "0.5%", "200", "20,000,000", "27 Dec", "Insider", "Equity", "Market Purchase"],
        ["Alpha Ltd", "Founder Trust", "Promoter", "Acquisition", "28 Dec 2026", "100000", "55%", "0.5%", "200", "20,000,000", "27 Dec", "Insider", "Equity", "Market Purchase"],
        # Noise buy (Rs 0.01 Cr) -> filtered out
        ["Noise Co", "Tiny Holder", "Promoter", "Acquisition", "28 Dec 2026", "100", "40%", "0.0%", "1000", "100,000", "27 Dec", "Insider", "Equity", "Market Purchase"],
        # Unknown amount buy -> preserved
        ["Unknown Val", "Promoter Y", "Promoter", "Acquisition", "28 Dec 2026", "100", "40%", "0.0%", "", "", "27 Dec", "Insider", "Equity", "Market Purchase"],
        # Noise sell (Rs 0.05 Cr) -> filtered out
        ["Tiny Sell", "Exec Z", "Promoter Group", "Disposal", "28 Dec 2026", "500", "30%", "0.0%", "1000", "500,000", "27 Dec", "Insider", "Equity", "Market Sale"],
        # Material sell (Rs 3.5 Cr) -> preserved
        ["Big Sell", "HoldCo", "Promoter", "Disposal", "28 Dec 2026", "35000", "30%", "1.0%", "1000", "35,000,000", "27 Dec", "Insider", "Equity", "Market Sale"],
    ]
    out = parse_group_insider_rows(rows)
    assert out["status"] == "ok"
    assert out["deduped_count"] == 1
    assert out["immaterial_filtered"] == 2
    assert [x["stock"] for x in out["promoter_market_buys"]] == ["Alpha Ltd", "Unknown Val"]
    assert [x["stock"] for x in out["promoter_disposals"]] == ["Big Sell"]
    assert "filtered<1Cr:2" in out["summary"]


def test_build_pool_context_accepts_flat_broker_actions_list():
    rows = [{"ticker": "ALPHA", "stock_name": "Alpha Ltd", "Sector": "IT"}]
    state = {
        "market_events": {
            "broker_actions": [
                {"symbol": "ALPHA", "broker": "Motilal", "action": "Upgrade to Buy"},
                {"symbol": "ALPHA", "broker": "Kotak", "action": "Downgrade to Sell"},
            ]
        }
    }
    ctx = lenses.build_pool_context(rows, state)
    info = ctx["by_ticker"]["ALPHA"]
    assert info["broker_upgrades"] == 1
    assert info["broker_downgrades"] == 1


def test_expectations_first_scenario_anchors():
    # When consensus == target, default mode refuses to blindly copy consensus as intrinsic base
    a = derive_scenario_anchors(
        ltp=100.0, invalidation=88.0, target=125.0, consensus=125.0, high_52w=135.0, atr_pct=3.0
    )
    assert a["consensus_reference"] == 125.0
    assert a["basis"]["base"] == "atr_default"
    assert a["base"] == 106.0

    # Explicit expectations_base takes precedence
    b = derive_scenario_anchors(
        ltp=100.0, invalidation=88.0, consensus=140.0, expectations_base=118.0, high_52w=135.0, atr_pct=3.0
    )
    assert b["basis"]["base"] == "expectations_implied"
    assert b["base"] == 118.0
    assert b["consensus_reference"] == 140.0

    # Legacy opt-in still works
    c = derive_scenario_anchors(
        ltp=100.0, invalidation=88.0, target=140.0, consensus=125.0, use_consensus_as_base=True
    )
    assert c["basis"]["base"] == "consensus_target"
    assert c["base"] == 125.0


def test_horizon_matched_volatility_stop_floors():
    assert _volatility_floor_stop(100.0, 2.0, track="swing") == 97.0  # 3% floor
    assert _volatility_floor_stop(100.0, 2.0, track="long_term") == 92.0  # 8% floor
    assert _volatility_floor_stop(100.0, 5.0, track="long_term") == 87.5  # 2.5 * 5 = 12.5%
    assert _volatility_floor_stop(100.0, 20.0, track="long_term") == 75.0  # capped at 25%

    bundle = {
        "metrics": {"Durability Score": 80},
        "snapshot": {"upstox_tech": {"ltp": 100.0, "atr_14_pct": 2.0, "swing_low_20d": 97.5}},
        "red_flags": [],
        "classification": {"entry_timing": "READY", "track": "long_term"},
    }
    # Swing tight candidate (97.5) widened to 3.0% floor (97.0); long_term widened to 8.0% floor (92.0)
    assert compute_trade_plan(bundle, track="swing")["risk_pct"] == 3.0
    assert compute_trade_plan(bundle, track="long_term")["risk_pct"] == 8.0


def test_cross_provider_critic_and_unanchored_analyst_wiring(monkeypatch):
    # Config guarantees Analyst & Critic use distinct primary model families
    assert config.MODELS["analyst"] != config.MODELS["critic"]
    assert config.MODELS["critic"] == config.MODELS["analyst_fallback"]
    assert config.MODELS["critic_fallback"] == config.MODELS["analyst"]
    assert "analysis_memo" in graph.StockEvaluation.model_fields

    # Verify _get_critic_chain wires Groq primary -> Gemini fallback
    calls: list[str] = []

    class _FakeLLM:
        def __init__(self, name: str):
            self.name = name

        def with_structured_output(self, schema):
            calls.append(f"{self.name}:struct")
            return self

        def with_fallbacks(self, others):
            calls.append(f"{self.name}:fallback->{others[0].name}")
            return (self.name, others[0].name)

    monkeypatch.setattr(graph, "_build_groq_model", lambda key="critic": _FakeLLM("groq"))
    monkeypatch.setattr(graph, "_build_gemini_model", lambda key="critic_fallback": _FakeLLM("gemini"))
    chain = graph._get_critic_chain()
    assert chain == ("groq", "gemini")

    # Source checks: un-anchored Analyst prompt, Pre-Mortem Critic prompt, 1200-char PDF cap
    src = inspect.getsource(graph)
    assert "Anchor conviction on QUANT_PRIOR" not in src
    assert "PRE-MORTEM FRAME:" in src
    assert "top_pdf_excerpt'][:1200]" in src


def test_deflated_sharpe_ratio_behavior():
    # Insufficient data honestly flagged
    low = validation.deflated_sharpe_ratio([1.0, 2.0, -0.5], min_obs=20)
    assert low["status"] == "INSUFFICIENT_DATA"
    assert low["dsr"] is None

    # Zero vol honestly flagged
    flat = validation.deflated_sharpe_ratio([1.0] * 30, min_obs=20)
    assert flat["status"] == "DEGENERATE_ZERO_VOL"

    # Realistic noisy series so PSR/DSR are strictly interior to (0, 1)
    rets = [2.2, -1.8, 1.5, -1.1, 2.4, -1.6, 0.9, -0.7, 1.8, -1.3] * 6  # 60 obs
    one_trial = validation.deflated_sharpe_ratio(rets, num_trials=1, annualization=12.0, min_obs=20)
    many_trials = validation.deflated_sharpe_ratio(rets, num_trials=200, annualization=12.0, min_obs=20)
    assert one_trial["status"] == "OK"
    assert 0.5 < one_trial["dsr"] < 1.0
    # Multiple testing raises hurdle SR* and strictly lowers DSR
    assert many_trials["sr_star_annualized"] > one_trial["sr_star_annualized"]
    assert many_trials["dsr"] < one_trial["dsr"]


def test_purged_embargoed_splits_prevent_label_overlap():
    start = date(2026, 1, 1)
    dates = [(start + timedelta(days=i * 5)).isoformat() for i in range(40)]
    horizon_days = 15
    splits = validation.purged_embargoed_splits(dates, horizon_days=horizon_days, n_splits=4, embargo_pct=0.05)
    assert len(splits) == 4
    for sp in splits:
        assert sp["purged_count"] > 0
        test_dates = [date.fromisoformat(dates[i]) for i in sp["test_indices"]]
        t_min, t_max = min(test_dates), max(test_dates)
        t_end = t_max + timedelta(days=horizon_days)
        for j in sp["train_indices"]:
            d_j = date.fromisoformat(dates[j])
            assert not (d_j <= t_end and (d_j + timedelta(days=horizon_days)) >= t_min)


def test_probability_of_backtest_overfitting_cscv():
    assert validation.probability_of_backtest_overfitting([])["status"] == "INSUFFICIENT_DATA"
    assert validation.probability_of_backtest_overfitting([[1.0]] * 20)["status"] == "INVALID_MATRIX"

    # Clearly dominant strategy -> PBO == 0.0
    dom = [[0.03 + (i % 3) * 0.002, -0.01 + (i % 2) * 0.005, 0.001 - (i % 4) * 0.001] for i in range(32)]
    res_dom = validation.probability_of_backtest_overfitting(dom, n_groups=8)
    assert res_dom["status"] == "OK"
    assert res_dom["n_splits"] == 70  # C(8, 4)
    assert res_dom["pbo"] == 0.0
    assert res_dom["is_overfit_risk"] is False

    # Regime-flipping overfit strategy pair -> high PBO
    flip = []
    for i in range(32):
        block = i // 4
        if block % 2 == 0:
            flip.append([0.05 + (i % 2) * 0.001, -0.04 + (i % 3) * 0.001])
        else:
            flip.append([-0.04 + (i % 3) * 0.001, 0.05 + (i % 2) * 0.001])
    res_flip = validation.probability_of_backtest_overfitting(flip, n_groups=8)
    assert res_flip["status"] == "OK"
    assert res_flip["pbo"] >= 0.5
    assert res_flip["is_overfit_risk"] is True


def test_validation_scorecard_exposes_deflated_sharpe(tmp_path: Path):
    base = date(2025, 1, 1)
    rows = []
    for i in range(25):
        rows.append(
            {
                "run_date": (base + timedelta(days=i * 15)).isoformat(),
                "ticker": f"STK{i}",
                "horizon_days": 30,
                "action": "PRIORITY_WATCHLIST",
                "stock_ret_pct": 2.0 + (i % 5) * 0.4,
                "nifty500_ret_pct": 0.5 + (i % 3) * 0.2,
                "excess_ret_pct": 1.5,
            }
        )
    sc = validation.compute_validation_scorecard(rows=rows, journal_db=tmp_path / "j.db", min_matured=20)
    assert sc["deflated_sharpe"]["status"] == "OK"
    assert sc["deflated_sharpe"]["n_obs"] == 25
    assert sc["deflated_sharpe"]["dsr"] is not None
