"""Offline tests for regime-aware screener routing and euphoria/RISK_OFF guardrails."""

from __future__ import annotations

import config
import graph


def test_config_profiles_cover_every_configured_screener():
    for key, url in config.SCREENERS.items():
        assert url.startswith("https://trendlyne.com/fundamentals/stock-screener/")
        assert key in config.SCREENER_PROFILES
    menu = graph.render_screener_profiles_menu(list(config.SCREENERS.keys()))
    assert "PURE BFSI" in menu
    assert "[BREAKOUT]" in menu
    assert len(menu) < 1500


def test_default_screener_adapts_to_regime_mmi_and_goal():
    avail = list(config.SCREENERS.keys())

    # RISK_OFF -> defensive cashflow / value
    s_off = graph.choose_default_screener_for_regime({"stance": "RISK_OFF"}, avail)
    assert s_off == "ocf_compounders_5y"

    # Euphoria (MMI >= 75) on RISK_ON no longer locks out breakouts; CNN < 25 still defensive
    assert graph.is_defensive_market({"stance": "RISK_ON"}, {"tickertape_mmi": {"value": 82.0}}) is False
    assert graph.is_defensive_market({"stance": "RISK_ON"}, {"cnn_fear_greed": {"score": 20.0}}) is True
    s_cnn = graph.choose_default_screener_for_regime(
        {"stance": "RISK_ON"}, avail, user_goal="swing breakout", pulse={"cnn_fear_greed": {"score": 20.0}}
    )
    assert not (config.SCREENER_PROFILES[s_cnn].get("breakout_risk"))

    # Extreme Fear (MMI <= 30) -> self PE reset / contrarian quality
    s_fear = graph.choose_default_screener_for_regime(
        {"stance": "NEUTRAL"}, avail, pulse={"tickertape_mmi": {"value": 24.0}}
    )
    assert s_fear == "self_pe_reset_compounders"

    # RISK_ON + swing goal -> breakout leader
    s_on = graph.choose_default_screener_for_regime(
        {"stance": "RISK_ON"}, avail, user_goal="swing breakout", pulse={"tickertape_mmi": {"value": 55.0}}
    )
    assert s_on == "rel_momentum_leaders"

    # Explicit bank goal -> pure BFSI
    assert graph.choose_default_screener_for_regime({"stance": "NEUTRAL"}, avail, user_goal="quality banks") == "backup_value"


def test_commander_defensive_guardrail_euphoria_allows_breakout_but_cnn_fear_blocks():
    class BreakoutCommander:
        def invoke(self, _msgs):
            return graph.CommanderDecision(
                selected_screener="momentum_breakout",
                rank_preset="swing",
                reasoning="chase rally",
            )

    class EmptyAnalyst:
        def invoke(self, _msgs):
            return graph.AnalystBatch(evaluations=[])

    # MMI >= 75 alone no longer blocks momentum_breakout (sizes down 0.75x instead)
    app_euph = graph.build_graph(
        screener_fn=lambda *_a, **_kw: [],
        snapshot_fn=lambda t: {"ticker": t, "url": f"https://trendlyne.com/equity/1/{t}/x/"},
        market_pulse_fn=lambda: {
            "status": "ok",
            "indices": {"NIFTY50": "+1.1%"},
            "breadth": {"advances": 38, "declines": 12, "ratio": 3.0},
            "nifty_trend": {"pct_vs_dma50": 3.2, "pct_vs_dma200": 7.1},
            "tickertape_mmi": {"value": 81.5, "zone": "EXTREME_GREED"},
        },
        commander_chain=BreakoutCommander(),
        analyst_chain=EmptyAnalyst(),
    )
    final_euph = app_euph.invoke({"user_goal": "swing breakout stocks", "attempt": 1})
    assert final_euph["selected_screener"] == "momentum_breakout"
    assert final_euph["market_regime"]["mmi_value"] == 81.5

    # US CNN Fear & Greed < 25 still blocks breakouts defensively
    app_cnn = graph.build_graph(
        screener_fn=lambda *_a, **_kw: [],
        snapshot_fn=lambda t: {"ticker": t, "url": f"https://trendlyne.com/equity/1/{t}/x/"},
        market_pulse_fn=lambda: {
            "status": "ok",
            "indices": {"NIFTY50": "+0.9%"},
            "cnn_fear_greed": {"score": 19.0, "rating": "extreme fear"},
        },
        commander_chain=BreakoutCommander(),
        analyst_chain=EmptyAnalyst(),
    )
    final_cnn = app_cnn.invoke({"user_goal": "swing breakout stocks", "attempt": 1})
    assert final_cnn["selected_screener"] == "ocf_compounders_5y"
    assert any("defensive guardrail overrode 'momentum_breakout'" in ln for ln in final_cnn["execution_logs"])


def test_pass2_screener_avoids_breakouts_in_risk_off():
    avail = list(config.SCREENERS.keys())
    p2 = graph.choose_pass2_screener("quality_growth", user_goal="swing momentum", regime_stance="RISK_OFF", available=avail)
    assert not config.SCREENER_PROFILES[p2].get("breakout_risk")
