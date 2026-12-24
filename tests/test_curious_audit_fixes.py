"""Offline tests verifying all Phase 1 & Phase 3 fixes from curious_system_audit.md."""

from __future__ import annotations

import json
from types import SimpleNamespace

import config
import graph
from tl_tools.core.rules import check_red_flags
from tl_tools.loader import run_approved_plugin, run_matching_approved_plugins


def test_approved_plugins_apply_filters_and_rank_distinctly():
    rows = [
        # High OCF/dividend, moderate ROE, expensive PE vs industry -> favors ocf_compounders_5y
        {
            "ticker": "OCFKING",
            "Durability Score": 85,
            "Valuation Score": 50,
            "Momentum Score": 70,
            "Market Cap": 5000,
            "PE TTM": 28,
            "Industry PE TTM": 22,
            "PE 5Yr Average": 24,
            "ROE Annual %": 16,
            "ROCE Annual %": 18,
            "Industry Return on Equity ROE": 18,
            "Cash from Operating Activity Annual": 900,
            "Operating Cash Flow 3Yr Growth %": 45,
            "Dividend yield 1yr %": 4.2,
            "Debt/Equity": 0.1,
        },
        # Beats industry ROE/ROCE/PE strongly -> favors rel_sector_compounders
        {
            "ticker": "SECTORBOSS",
            "Durability Score": 75,
            "Valuation Score": 60,
            "Momentum Score": 65,
            "Market Cap": 5000,
            "PE TTM": 14,
            "Industry PE TTM": 28,
            "PE 5Yr Average": 13,
            "ROE Annual %": 38,
            "ROCE Annual %": 42,
            "Industry Return on Equity ROE": 14,
            "Industry Return on Capital Employed ROCE": 15,
            "Piotroski Score": 9,
            "Cash from Operating Activity Annual": 400,
            "Operating Cash Flow 3Yr Growth %": 8,  # below ocf_compounders_5y min 10%
            "Dividend yield 1yr %": 0.3,
        },
        # Trading far below 5Y avg PE with low momentum -> favors self_pe_reset_compounders
        {
            "ticker": "PERESET",
            "Durability Score": 72,
            "Valuation Score": 88,
            "Momentum Score": 42,
            "Market Cap": 5000,
            "PE TTM": 9,
            "Industry PE TTM": 15,
            "PE 3Yr Average": 22,
            "PE 5Yr Average": 25,
            "PE 10Yr Average": 20,
            "ROE Annual %": 22,
            "ROCE Annual %": 20,
            "Industry Return on Equity ROE": 14,
            "Cash from Operating Activity Annual": -50,  # fails ocf_compounders_5y
        },
        # Fails DEFAULT_FILTERS (MCap < 500) -> excluded by all 3
        {
            "ticker": "MICRO",
            "Durability Score": 99,
            "Valuation Score": 99,
            "Market Cap": 120,
            "ROE Annual %": 40,
            "PE TTM": 5,
        },
    ]

    r_ocf = run_approved_plugin("ocf_compounders_5y", rows, top_n=5)
    r_rel = run_approved_plugin("rel_sector_compounders", rows, top_n=5)
    r_pe = run_approved_plugin("self_pe_reset_compounders", rows, top_n=5)

    assert [x["ticker"] for x in r_ocf["top"]] == ["OCFKING"]
    assert r_rel["top"][0]["ticker"] == "SECTORBOSS"
    assert "MICRO" not in [x["ticker"] for x in r_rel["top"]]
    assert r_pe["top"][0]["ticker"] == "PERESET"
    assert "MICRO" not in [x["ticker"] for x in r_pe["top"]]
    assert len({r_ocf["top"][0]["ticker"], r_rel["top"][0]["ticker"], r_pe["top"][0]["ticker"]}) == 3


def test_loader_suppresses_fake_consensus_when_plugins_return_identical_lists(tmp_path):
    for name in ("dup_a", "dup_b"):
        d = tmp_path / name
        d.mkdir()
        (d / "tool.py").write_text(
            "TRACK = 'long_term'\n"
            "def run(rows, top_n=5):\n"
            "    return {'tool': '" + name + "', 'track': 'long_term', 'top': [{'ticker': r['ticker']} for r in rows[:top_n]]}\n",
            encoding="utf-8",
        )
    res = run_matching_approved_plugins(
        [{"ticker": "AAA"}, {"ticker": "BBB"}],
        max_plugins=2,
        top_n=2,
        approved_dir=tmp_path,
    )
    assert res["degenerate_identical"] is True
    assert res["consensus_by_ticker"] == {}


def test_qtr_decel_warning_catches_stale_annual_vs_negative_quarter():
    bundle = {
        "metrics": {
            "Durability Score": 80,
            "Revenue Growth Annual YoY %": 53.7,
            "Net Profit Annual YoY Growth %": 42.0,
        },
        "financials": {"revenue_yoy_pct": -10.8, "pat_yoy_pct": -33.3},
        "snapshot": {"url": "https://trendlyne.com/equity/99/SKMEGGPROD/skm/"},
    }
    flags = {f["code"]: f["detail"] for f in check_red_flags(bundle)}
    assert "QTR_DECEL_WARNING" in flags
    assert "-10.8%" in flags["QTR_DECEL_WARNING"]
    assert "-33.3%" in flags["QTR_DECEL_WARNING"]


def test_critic_receives_grounded_fundamental_evidence():
    captured_messages = []

    class FakeCriticChain:
        def invoke(self, messages):
            captured_messages.extend(messages)
            return graph.CriticBatch(
                assessments=[
                    graph.CriticAssessment(
                        ticker="CLEANCO",
                        biggest_risk="Normal competition risk",
                        is_value_trap=False,
                        entry_verdict="CONFIRM",
                    )
                ]
            )

    state = {
        "attempt": 1,
        "auth_paused": False,
        "llm_fallback_used": False,
        "executed_sources": ["screener", "snapshot", "upstox", "filings"],
        "deep_snapshots": [{"ticker": "CLEANCO", "url": "https://trendlyne.com/equity/1/CLEANCO/cleanco/"}],
        "raw_evaluations": [
            {
                "ticker": "CLEANCO",
                "conviction_score": 8,
                "recommended_action": "PRIORITY_WATCHLIST",
                "track": "long_term",
                "bull_points": ["ROE 24% [screener]"],
                "bear_risks": [],
                "one_line_verdict": "Clean compounder",
            }
        ],
        "evidence_bundles": [
            {
                "ticker": "CLEANCO",
                "metrics": {"Durability Score": 82, "ROE Annual %": 24.0, "PE TTM": 18.0},
                "financials": {"cfo_annual": 500.0, "pat_annual": 450.0, "debt_to_equity": 0.1},
                "shareholding": {"promoter_pct": 62.0, "promoter_pledge_pct": 0.0, "fii_qoq_change": 0.5},
                "snapshot": {
                    "url": "https://trendlyne.com/equity/1/CLEANCO/cleanco/",
                    "upstox_tech": {"ltp": 350.0, "rsi_14": 58.0, "vol_ratio_20d": 1.3},
                    "news_reaction": {"code": "FRESH_CATALYST_SETUP"},
                },
                "red_flags": [],
                "classification": {"quality_grade": "A", "entry_timing": "READY", "track": "long_term"},
            }
        ],
        "execution_logs": [],
    }

    app = graph.build_graph(
        screener_fn=lambda *a, **k: [],
        snapshot_fn=lambda t: {},
        commander_chain=SimpleNamespace(invoke=lambda m: None),
        critic_chain=FakeCriticChain(),
        market_pulse_fn=lambda: None,
    )
    # Invoke critic node directly via graph state? Build minimal check via graph.invoke or inspect prompt directly
    assert hasattr(app, "nodes")
    critic_fn = app.nodes["critic"].bound.func
    out = critic_fn(state)
    assert len(captured_messages) == 2
    human_txt = captured_messages[1].content
    assert '"ROE Annual %": 24.0' in human_txt
    assert '"cfo_annual": 500.0' in human_txt
    assert '"promoter_pledge_pct": 0.0' in human_txt
    assert '"rsi_14": 58.0' in human_txt
    assert "FRESH_CATALYST_SETUP" in human_txt
    assert out["evaluations"][0]["critic_verdict"] == "CONFIRM"


def test_commander_preserves_explicit_horizon_filters():
    class FakeCommanderChain:
        def invoke(self, messages):
            return graph.CommanderDecision(
                selected_screener="under_valued",
                rank_preset="long_term",
                filter_overrides={"min_dvm_durability": 75, "max_pe": 30.0, "min_market_cap": 2000.0},
                plan_summary="Test override attempt",
                reasoning="Try tightening",
            )

    app = graph.build_graph(
        screener_fn=lambda *a, **k: [],
        snapshot_fn=lambda t: {},
        commander_chain=FakeCommanderChain(),
        market_pulse_fn=lambda: {"indices": {"NIFTY50": "+0.5%"}},
    )
    cmd_fn = app.nodes["commander"].bound.func
    out = cmd_fn(
        {
            "user_goal": "Find long-term compounders",
            "horizon": "long_term",
            "market_regime": {"stance": "NEUTRAL", "score": 0.0, "reasons": [], "data_quality": "partial"},
            "market_pulse": {},
            "execution_logs": [],
        }
    )
    expected = config.HORIZON_PROFILES["long_term"]["filters"]
    assert out["active_filters"]["min_dvm_durability"] == expected["min_dvm_durability"]
    assert out["active_filters"]["max_pe"] == expected["max_pe"]
    assert out["active_filters"]["min_market_cap"] == expected["min_market_cap"]
    assert "kept base filters" in out["execution_logs"][-1]
