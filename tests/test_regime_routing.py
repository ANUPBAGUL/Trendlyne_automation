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
    assert len(menu) < 1200


def test_default_screener_adapts_to_regime_mmi_and_goal():
    avail = list(config.SCREENERS.keys())

    # RISK_OFF -> defensive cashflow / value
    s_off = graph.choose_default_screener_for_regime({"stance": "RISK_OFF"}, avail)
    assert s_off == "ocf_compounders_5y"

    # Euphoria (MMI >= 75) even on RISK_ON -> defensive
    assert graph.is_defensive_market({"stance": "RISK_ON"}, {"tickertape_mmi": {"value": 82.0}}) is True
    s_euph = graph.choose_default_screener_for_regime(
        {"stance": "RISK_ON"}, avail, user_goal="swing breakout", pulse={"tickertape_mmi": {"value": 82.0}}
    )
    assert not (config.SCREENER_PROFILES[s_euph].get("breakout_risk"))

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


def test_commander_defensive_guardrail_overrides_breakout_in_euphoria():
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

    app = graph.build_graph(
        screener_fn=lambda *_a, **_kw: [],
        snapshot_fn=lambda t: {"ticker": t, "url": f"https://trendlyne.com/equity/1/{t}/x/"},
        market_pulse_fn=lambda: {
            "status": "ok",
            "indices": {"NIFTY50": "+0.9%"},
            "tickertape_mmi": {"value": 81.5, "zone": "EXTREME_GREED"},
        },
        commander_chain=BreakoutCommander(),
        analyst_chain=EmptyAnalyst(),
    )
    final = app.invoke({"user_goal": "swing breakout stocks", "attempt": 1})
    assert final["selected_screener"] == "ocf_compounders_5y"
    assert any("defensive guardrail overrode 'momentum_breakout'" in ln for ln in final["execution_logs"])


def test_pass2_screener_avoids_breakouts_in_risk_off():
    avail = list(config.SCREENERS.keys())
    p2 = graph.choose_pass2_screener("quality_growth", user_goal="swing momentum", regime_stance="RISK_OFF", available=avail)
    assert not config.SCREENER_PROFILES[p2].get("breakout_risk")
