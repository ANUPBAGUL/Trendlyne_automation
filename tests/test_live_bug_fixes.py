"""Regression tests for live bugs caught in scan_20261228_220937_411411."""

from __future__ import annotations

import graph
import tools
from tl_tools.approved import trendlyne_alpha, upstox_data
from tl_tools.core.scoring import apply_quant_layer, compute_trade_plan


def test_verify_equity_url_rejects_alpha_ticker_collision():
    # Exact live bug: GLOBAL (Global Education) matched PGIL (Pearl Global Industries)
    pgil_url = "https://trendlyne.com/equity/1033/PGIL/pearl-global-industries-ltd/"
    assert tools._verify_equity_url(pgil_url, "GLOBAL", stock_name="Global Education") is False
    assert tools._verify_equity_url(pgil_url, "PGIL", stock_name="Pearl Global Industries") is True
    # Numeric BSE codes still allow company-name slug verification
    assert tools._verify_equity_url(
        "https://trendlyne.com/equity/1234/VISAKAIND/visaka-industries-ltd/",
        "509055",
        stock_name="Visaka Industries Ltd",
    ) is True


def test_match_broker_actions_rejects_substring_company_collision():
    actions = {
        "upgrades": [
            {"stock": "Pearl Global", "broker": "Axis Direct", "target": 1805.0, "rating_type": "Buy", "kind": "upgrade"},
            {"stock": "Global Education", "broker": "ICICI", "target": 210.0, "rating_type": "Buy", "kind": "upgrade"},
        ],
        "downgrades": [],
    }
    hits = trendlyne_alpha.match_broker_actions("GLOBAL", "Global Education Ltd", actions)
    assert len(hits) == 1
    assert hits[0]["stock"] == "Global Education"
    assert hits[0]["target"] == 210.0


def test_sbcl_style_split_sets_corp_action_suspect_and_suppresses_plan():
    candles = []
    for i in range(60):
        dt = f"2026-10-{(i % 28) + 1:02d}"
        if i == 59:
            # 3:1 split discontinuity (1165.4 -> 388.6)
            candles.append({"date": "2026-12-24", "open": 388.6, "high": 392.0, "low": 382.0, "close": 385.4, "volume": 493262.0})
        else:
            candles.append({"date": f"2026-11-{(i % 28) + 1:02d}", "open": 1160.0, "high": 1284.4, "low": 1120.0, "close": 1165.4, "volume": 200000.0})

    tech = upstox_data.compute_technicals_from_candles(candles)
    assert tech["corp_action_suspect"] is True
    assert tech["swing_signal"] == "CORP_ACTION_SUSPECT"
    assert tech["corp_action_jump_pct"] < -60.0

    bundle = {"snapshot": {"upstox_tech": tech}, "red_flags": [], "classification": {"entry_timing": "WAIT"}}
    plan = compute_trade_plan(bundle)
    assert plan["corp_action_suspect"] is True
    assert plan["target_price"] is None
    assert plan["invalidation_price"] is None
    assert plan["rr_ratio"] is None

    repaired = apply_quant_layer(
        {"ticker": "SBCL", "invalidation_price": 199.37, "target_price": 1284.4, "recommended_action": "NO_ACTION"},
        bundle,
    )
    assert repaired["corp_action_suspect"] is True
    assert repaired["target_price"] is None
    assert repaired["invalidation_price"] is None


def test_falling_knife_suppresses_extreme_swing_target():
    bundle = {
        "snapshot": {
            "upstox_tech": {
                "ltp": 385.0,
                "pct_vs_dma50": -63.0,
                "pct_vs_dma200": -60.0,
                "rsi_14": 19.3,
                "atr_14_pct": 5.0,
                "swing_low_20d": 380.0,
                "swing_high_20d": 1284.4,
            }
        },
        "red_flags": [{"code": "FALLING_KNIFE", "severity": "critical"}],
        "classification": {"entry_timing": "FALLING_KNIFE"},
    }
    plan = compute_trade_plan(bundle)
    assert plan["target_price"] is None
    assert plan["rr_ratio"] is None


def test_format_markdown_report_shows_rr_at_entry_and_suppresses_skip_plan():
    state = {
        "user_goal": "Test",
        "selected_screener": "quality_growth",
        "attempt": 1,
        "evaluations": [
            {
                "ticker": "SCPL",
                "conviction_score": 5,
                "quality_grade": "A",
                "entry_timing": "WAIT",
                "track": "swing",
                "recommended_action": "TRACK_WAIT_FOR_ENTRY",
                "one_line_verdict": "Wait for pullback.",
                "entry_zone": "650-680",
                "invalidation_price": 600.0,
                "target_price": 841.0,
                "target_source": "swing_high_20d",
                "risk_pct": 26.19,
                "reward_pct": 3.46,
                "rr_ratio": 0.13,
            },
            {
                "ticker": "SBCL",
                "conviction_score": 2,
                "quality_grade": "B",
                "entry_timing": "FALLING_KNIFE",
                "track": "swing",
                "recommended_action": "NO_ACTION",
                "one_line_verdict": "Split check needed.",
                "corp_action_suspect": True,
                "entry_zone": "Suspended",
                "invalidation_price": 199.37,
                "target_price": 1284.4,
            },
        ],
    }
    md = graph.format_markdown_report(state)
    assert "R:R@Entry: 2.71" in md
    assert "Suspended: possible unadjusted split/bonus discontinuity" in md
    assert "1284.4" not in md
