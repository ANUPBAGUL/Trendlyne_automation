"""Offline tests for selectable investment timeline / horizon profiles."""

from __future__ import annotations

from pathlib import Path

import config
import graph
import ui_server


def test_horizon_profiles_respect_filter_bounds_and_ui_config():
    expected_horizons = {"auto", "event_1d", "swing_1w", "positional_1m", "long_term", "multibagger"}
    assert set(config.HORIZON_PROFILES.keys()) == expected_horizons
    for name, prof in config.HORIZON_PROFILES.items():
        merged = graph._safe_merge_filters(config.FILTERS, prof["filters"])
        for k, val in merged.items():
            if val is None:
                continue
            lo, hi = config.FILTER_BOUNDS.get(k, (None, None))
            if lo is not None:
                assert val >= lo, f"{name}.{k}={val} < {lo}"
            if hi is not None:
                assert val <= hi, f"{name}.{k}={val} > {hi}"

    payload = ui_server.api_config_screeners()
    assert "horizons" in payload
    assert set(payload["horizons"].keys()) == expected_horizons

    app_js = (Path(__file__).resolve().parents[1] / "ui" / "app.js").read_text(encoding="utf-8")
    assert ".innerHTML" not in app_js
    assert "Investment Timeline / Horizon" in app_js


def test_swing_1w_relaxes_pe_but_keeps_defensive_guardrail():
    seen_filters = []

    class DummyAnalyst:
        def invoke(self, _msgs):
            return graph.AnalystBatch(evaluations=[])

    class BreakoutCmd:
        def invoke(self, _msgs):
            return graph.CommanderDecision(selected_screener="rel_momentum_leaders", rank_preset="swing", reasoning="swing")

    # Neutral market -> swing_1w picks rel_momentum_leaders with relaxed PE 90
    app_ok = graph.build_graph(
        screener_fn=lambda _u, flt, **_kw: seen_filters.append(dict(flt)) or [],
        snapshot_fn=lambda t: {"ticker": t, "url": f"https://trendlyne.com/equity/1/{t}/x/"},
        market_pulse_fn=lambda: {"status": "ok", "indices": {"NIFTY50": "+0.2%"}},
        commander_chain=BreakoutCmd(),
        analyst_chain=DummyAnalyst(),
    )
    out = app_ok.invoke({"user_goal": "1 week setup", "horizon": "swing_1w", "attempt": 1})
    assert out["active_filters"]["max_pe"] == 90.0
    assert out["active_filters"]["min_dvm_durability"] == 50
    md = graph.format_markdown_report(out)
    assert "**Timeline / Horizon**: `swing_1w`" in md

    # Euphoria (MMI >= 75) in BULL_EXPANSION no longer locks out swing breakouts; it sizes down via 0.75x multiplier
    app_euph = graph.build_graph(
        screener_fn=lambda _u, _flt, **_kw: [],
        snapshot_fn=lambda t: {"ticker": t, "url": f"https://trendlyne.com/equity/1/{t}/x/"},
        market_pulse_fn=lambda: {
            "status": "ok",
            "indices": {"NIFTY50": "+0.9%"},
            "breadth": {"advances": 38, "declines": 12, "ratio": 3.1},
            "nifty_trend": {"pct_vs_dma50": 3.0, "pct_vs_dma200": 6.5},
            "tickertape_mmi": {"value": 82.0},
        },
        commander_chain=BreakoutCmd(),
        analyst_chain=DummyAnalyst(),
    )
    out_euph = app_euph.invoke({"user_goal": "1 week setup", "horizon": "swing_1w", "attempt": 1})
    assert out_euph["selected_screener"] == "rel_momentum_leaders"
    assert out_euph["market_regime"]["mmi_value"] == 82.0

    # US CNN Fear & Greed < 25 or RISK_OFF still blocks breakouts
    app_cnn = graph.build_graph(
        screener_fn=lambda _u, _flt, **_kw: [],
        snapshot_fn=lambda t: {"ticker": t, "url": f"https://trendlyne.com/equity/1/{t}/x/"},
        market_pulse_fn=lambda: {"status": "ok", "indices": {"NIFTY50": "+0.8%"}, "cnn_fear_greed": {"score": 18.0}},
        commander_chain=BreakoutCmd(),
        analyst_chain=DummyAnalyst(),
    )
    out_cnn = app_cnn.invoke({"user_goal": "1 week setup", "horizon": "swing_1w", "attempt": 1})
    assert not config.SCREENER_PROFILES[out_cnn["selected_screener"]].get("breakout_risk")
