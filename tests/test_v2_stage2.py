"""Offline unit & integration tests for Stage 2 (market_pulse, registry, memory, Orchestrator + verifier)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver

import config
import graph
from tl_tools.approved.market_pulse import parse_market_pulse_from_text
from tl_tools.core.cache import TTLCache
from tl_tools.core.memory import load_examples_snippet, load_matching_playbook_rules
from tl_tools.registry import get_allowed_tool_names, render_tool_menu


def test_parse_market_pulse_extracts_indices_breadth_vix_and_flows():
    sample = "\n".join(
        [
            "NIFTY 50 24,520.15 +0.85%",
            "SENSEX 81,102.30 +0.72%",
            "BANK NIFTY 52,310.00 -0.35%",
            "Advances 1420 Declines 980",
            "India VIX 13.4",
            "FII net +1,240.5 Cr | DII net +620.0 Cr",
            "RBI signals steady liquidity outlook ahead of quarterly earnings",
            "Nifty rallies as IT and pharma stocks lead afternoon session",
        ]
    )
    pulse = parse_market_pulse_from_text(sample)
    assert pulse["status"] == "ok"
    assert pulse["indices"]["NIFTY50"] == "+0.85%"
    assert pulse["indices"]["SENSEX"] == "+0.72%"
    assert pulse["indices"]["BANKNIFTY"] == "-0.35%"
    assert pulse["breadth"] == {"advances": 1420, "declines": 980, "ratio": 1.45}
    assert pulse["india_vix"] == 13.4
    assert pulse["fii_dii_net_cr"] == {"fii": 1240.5, "dii": 620.0}
    assert len(pulse["top_headlines"]) == 2
    assert len(json.dumps(pulse, ensure_ascii=False)) <= int(config.LIMITS["max_snapshot_chars"])


def test_parse_market_pulse_matches_live_trendlyne_multiline_layout():
    live_sample = "\n".join(
        [
            "FII & DII",
            "NIFTY 50",
            "23 Dec, 2026 2:58 PM (IST)",
            "25442.10 -23.10 (-0.09%)",
            "BSE SENSEX",
            "23 Dec, 2026 2:52 PM (IST)",
            "82851.39 19.83 (0.02%)",
            "Gift Nifty is trading 0.16% higher than NIFTY 50",
            "FII / DII ACTIVITY",
            "Dec. 22, 2026",
            "FII",
            "₹-2534.31 Cr",
            "DII",
            "₹3331.44 Cr",
        ]
    )
    pulse = parse_market_pulse_from_text(live_sample)
    assert pulse["indices"]["NIFTY50"] == "-0.09%"
    assert pulse["indices"]["SENSEX"] == "+0.02%"
    assert pulse["fii_dii_net_cr"] == {"fii": -2534.31, "dii": 3331.44}
    assert "Gift Nifty" in pulse["gift_nifty_note"]
    assert all("Gift Nifty is trading" not in h for h in pulse["top_headlines"])


def test_registry_and_memory_helpers_are_compact():
    menu = render_tool_menu()
    assert "market_pulse()" in menu
    assert "export_screener" in get_allowed_tool_names()
    # Full menu stays compact even with promoted plugins (~350 tokens max)
    assert len(menu) < 1600

    examples = load_examples_snippet(limit=4)
    assert "SKIP" in examples and "VERIFY_GAP" in examples
    assert len(examples) < 1800

    rules_off = load_matching_playbook_rules("RISK_OFF")
    assert any("RISK_OFF" in r or "NO_ACTION" in r for r in rules_off)
    assert len(rules_off) <= 3


class _FakeChain:
    def __init__(self, responses):
        self._responses = list(responses)

    def invoke(self, _messages):
        return self._responses.pop(0)


def test_stage2_risk_off_suppresses_retry_and_verifier_blocks_hallucination(tmp_path: Path, monkeypatch):
    monkeypatch.setitem(config.SCREENERS, "quality_growth", "https://trendlyne.com/screener/primary/")
    monkeypatch.setitem(config.SCREENERS, "backup_value", "https://trendlyne.com/screener/backup/")
    calls = {"screeners": 0}
    cache = TTLCache(db_path=tmp_path / "cache.db")

    def fake_pulse():
        return {
            "status": "ok",
            "cache_hit": False,
            "indices": {"NIFTY50": "-1.5%"},
            "breadth": {"advances": 500, "declines": 1900, "ratio": 0.26},
            "india_vix": 23.0,
            "fii_dii_net_cr": {"fii": -2500.0, "dii": 900.0},
            "top_headlines": [],
        }

    def fake_screener(_url, _filters, screener_key="scan"):
        calls["screeners"] += 1
        return [
            {
                "ticker": "VISAKAIND",
                "stock_name": "Visaka Industries",
                "Durability Score": 100,
                "Valuation Score": 74.33,
                "PE TTM": 4.04,
                "Revenue QoQ Growth %": -32.34,
                "Net Profit QoQ Growth %": 35.35,
            }
        ]

    def fake_snapshot(ticker):
        return {
            "ticker": ticker,
            "url": f"https://trendlyne.com/equity/1490/{ticker}/visaka-industries-ltd/",
            "technicals_summary": "Day RSI: 38.9 | Day MACD: -1.2",
            "recent_triggers": [],
        }

    conn = sqlite3.connect(str(tmp_path / "s2.db"), check_same_thread=False)
    try:
        app = graph.build_graph(
            checkpointer=SqliteSaver(conn),
            market_pulse_fn=fake_pulse,
            screener_fn=fake_screener,
            snapshot_fn=fake_snapshot,
            cache_store=cache,
            commander_chain=_FakeChain(
                [
                    graph.CommanderDecision(
                        selected_screener="quality_growth",
                        rank_preset="value",
                        plan_summary="Defensive value check during RISK_OFF session.",
                        reasoning="High VIX and weak breadth",
                    )
                ]
            ),
            analyst_chain=_FakeChain(
                [
                    graph.AnalystBatch(
                        evaluations=[
                            graph.StockEvaluation(
                                ticker="VISAKAIND",
                                conviction_score=8,
                                bull_points=["PE 4.04 and ROE 28.5% [shareholding]"],  # ungrounded ROE + bad source
                                bear_risks=["Revenue fell 32.34% [screener]"],
                                recommended_action="ADD_TO_WATCHLIST",
                                one_line_verdict="Growing revenue despite weak tape.",  # contradiction
                            )
                        ]
                    )
                ]
            ),
        )
        run_cfg = {"configurable": {"thread_id": "stage2_riskoff"}}
        app.invoke({"user_goal": "Check quality value stocks", "dry_run": True}, config=run_cfg)
        paused = app.get_state(run_cfg)
        vals = paused.values

        assert calls["screeners"] == 1  # RISK_OFF suppresses Pass 2 retry!
        assert vals["market_regime"]["stance"] == "RISK_OFF"
        assert vals["rank_preset"] == "value"
        assert vals["page_loads_used"] == 3  # 1 pulse + 1 screener + 1 snapshot
        assert vals["proposed_actions"] == []  # verifier downgraded ADD_TO_WATCHLIST!
        assert vals["evaluations"][0]["recommended_action"] == "ALERT_ONLY"
        ver = vals["verification_results"][0]
        assert 28.5 in ver["unverified_numbers"]
        assert "shareholding" in ver["invalid_sources"]
        assert len(ver["contradictions"]) == 1

        report = graph.format_markdown_report(vals)
        assert "**Market Regime**: `RISK_OFF`" in report
        assert "**Decision**: `NO_ACTION`" in report
        assert "## Verification Guard Summary" in report
        assert "unverified numbers" in report
    finally:
        conn.close()
