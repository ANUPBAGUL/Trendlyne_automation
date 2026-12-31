"""Offline unit & integration tests for v3 (BFSI/YoY rules, hard caps, Critic, journal.db)."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver

import config
import graph
from tl_tools.core.journal import ResearchJournal
from tl_tools.core.rules import (
    check_red_flags,
    classify_quality_and_timing,
    is_bfsi_company,
    rank_candidates,
)
from tl_tools.core.verifier import verify_evaluation


def test_bfsi_detection_and_skips_cfo_and_debt_rules():
    bank_metrics = {
        "Sector": "Banking",
        "Stock": "HDFC Bank",
        "Debt to Equity": 6.2,
        "CFO Annual": -500.0,
        "Net Profit Annual": 5000.0,
        "PBV Adjusted": 2.4,
        "ROE Annual %": 16.5,
    }
    snap = {"url": "https://trendlyne.com/equity/533/HDFCBANK/hdfc-bank-ltd/"}
    assert is_bfsi_company(bank_metrics, snap) is True
    codes = {f["code"] for f in check_red_flags({"metrics": bank_metrics, "snapshot": snap})}
    assert "HIGH_DEBT" not in codes
    assert "EARNINGS_QUALITY_LOW" not in codes

    # Non-BFSI company SHOULD trigger both
    mfg_metrics = {
        "Sector": "Cement",
        "Stock": "Example Cement Ltd",
        "Debt to Equity": 2.1,
        "CFO Annual": 20.0,
        "Net Profit Annual": 100.0,
    }
    mfg_snap = {"url": "https://trendlyne.com/equity/999/EXCEM/example-cement-ltd/"}
    assert is_bfsi_company(mfg_metrics, mfg_snap) is False
    mfg_codes = {f["code"] for f in check_red_flags({"metrics": mfg_metrics, "snapshot": mfg_snap})}
    assert "HIGH_DEBT" in mfg_codes
    assert "EARNINGS_QUALITY_LOW" in mfg_codes


def test_yoy_first_seasonality_and_falling_knife():
    # Seasonal QoQ dip with healthy YoY growth should NOT fire SHARP_REVENUE_DROP
    seasonal = {
        "metrics": {
            "Revenue QoQ Growth %": -20.0,
            "Net Profit QoQ Growth %": 22.0,
            "Revenue YoY Growth %": 12.0,
            "Net Profit YoY Growth %": 18.0,
            "Durability Score": 90,
            "Valuation Score": 65,
            "Momentum Score": 40,
        },
        "snapshot": {
            "url": "https://trendlyne.com/equity/1/ACCO/ac-maker-ltd/",
            "technicals_summary": "26.3% Fall from 52W High | Day RSI: 31.8 | Day MACD: -1.5",
        },
    }
    flags = check_red_flags(seasonal)
    codes = {f["code"] for f in flags}
    assert "SHARP_REVENUE_DROP" not in codes
    assert "REVENUE_PROFIT_DIVERGENCE" not in codes
    assert "FALLING_KNIFE" in codes

    cls = classify_quality_and_timing(seasonal, flags)
    assert cls["quality_grade"] == "A"
    assert cls["entry_timing"] == "FALLING_KNIFE"
    assert cls["track"] == "long_term"

    # True YoY divergence MUST fire REVENUE_PROFIT_DIVERGENCE
    div = {
        "metrics": {"Revenue YoY Growth %": -14.0, "Net Profit YoY Growth %": 25.0},
        "snapshot": {"url": "https://trendlyne.com/equity/1/DIVCO/div-co/"},
    }
    assert "REVENUE_PROFIT_DIVERGENCE" in {f["code"] for f in check_red_flags(div)}


def test_rank_candidates_long_term_and_swing_presets():
    rows = [
        {"ticker": "LT", "Durability Score": 95, "ROE Annual %": 24, "Valuation Score": 75, "Momentum Score": 40, "Day volume multiple of week": 0.9, "Net Profit YoY Growth %": 15, "Revenue YoY Growth %": 12},
        {"ticker": "SW", "Durability Score": 65, "ROE Annual %": 12, "Valuation Score": 45, "Momentum Score": 88, "Day volume multiple of week": 3.2, "Net Profit YoY Growth %": 18, "Revenue YoY Growth %": 16},
    ]
    assert rank_candidates(rows, preset="long_term")[0]["ticker"] == "LT"
    assert rank_candidates(rows, preset="swing")[0]["ticker"] == "SW"


def test_verifier_relative_1pct_tolerance_and_hard_caps():
    bundle = {
        "metrics": {"Market Cap": 2534.31, "PE TTM": 15.0},
        "snapshot": {"url": "https://trendlyne.com/equity/10/ABC/abc-ltd/"},
        "red_flags": [{"code": "FALLING_KNIFE", "severity": "warning", "detail": "weak"}],
    }
    eval_in = {
        "ticker": "ABC",
        "conviction_score": 8,
        "bull_points": ["Market cap ~2520 Cr [screener]"],  # within 1% of 2534.31
        "bear_risks": ["PE 15.0 [screener]"],
        "recommended_action": "PRIORITY_WATCHLIST",
        "one_line_verdict": "Strong business.",
    }
    updated, res = verify_evaluation(eval_in, bundle, executed_sources={"screener"})
    assert res["unverified_numbers"] == []
    assert updated["recommended_action"] == "TRACK_WAIT_FOR_ENTRY"
    assert res["action_downgraded"] is True

    # Critic value-trap overrides directly to PASS
    updated2, res2 = verify_evaluation(
        eval_in,
        bundle,
        executed_sources={"screener"},
        critic_result={"is_value_trap": True, "entry_verdict": "REJECT"},
    )
    assert updated2["recommended_action"] == "PASS"
    assert "critic_rejected_or_value_trap" in res2["gate_reasons"]


def test_verifier_allows_52w_label_and_integer_rounding():
    bundle = {
        "metrics": {"PE TTM": 4.04},
        "snapshot": {
            "url": "https://trendlyne.com/equity/1490/VISAKAIND/visaka-industries-ltd/",
            "technicals_summary": "26.33% Fall from 52W High | Vol20d: 0.92x",
        },
        "red_flags": [],
    }
    eval_ok = {
        "ticker": "VISAKAIND",
        "conviction_score": 5,
        "bull_points": ["PE 4 [screener]"],
        "bear_risks": ["Price 26% below 52W high on 20d vol [snapshot]"],
        "recommended_action": "ALERT_ONLY",
        "one_line_verdict": "Wait for recovery.",
    }
    _, res = verify_evaluation(eval_ok, bundle, executed_sources={"screener", "snapshot"})
    assert res["unverified_numbers"] == []

    # Materially wrong integer (30% vs 26.33%) must still be caught
    eval_bad = dict(eval_ok, bear_risks=["Price 30% below 52W high [snapshot]"])
    _, res_bad = verify_evaluation(eval_bad, bundle, executed_sources={"screener", "snapshot"})
    assert 30.0 in res_bad["unverified_numbers"]


def test_market_regime_uses_upstox_nifty_dma_trend():
    from tl_tools.core.rules import compute_market_regime

    bull = compute_market_regime(
        {
            "indices": {"NIFTY50": "+0.2%"},
            "nifty_trend": {"pct_vs_dma50": 2.4, "pct_vs_dma200": 6.1},
        }
    )
    assert any("above 50/200 DMA" in r for r in bull["reasons"])
    assert bull["score"] > 0

    bear = compute_market_regime(
        {
            "indices": {"NIFTY50": "-0.2%"},
            "nifty_trend": {"pct_vs_dma50": -3.1, "pct_vs_dma200": -1.5},
        }
    )
    assert any("below 50/200 DMA" in r for r in bear["reasons"])
    assert bear["score"] < 0


def test_journal_log_radar_decision_and_due_reviews(tmp_path: Path):
    j = ResearchJournal(db_path=tmp_path / "journal.db")
    old_date = (datetime.now() - timedelta(days=120)).isoformat(timespec="seconds")
    j.log_entries(
        "t1",
        [
            {
                "run_date": old_date,
                "ticker": "RADARCO",
                "stock_name": "Radar Ltd",
                "track": "long_term",
                "action": "TRACK_WAIT_FOR_ENTRY",
                "revisit_trigger": "Close above 50 DMA",
                "conviction_score": 7,
            }
        ],
    )
    assert j.get_open_radar_triggers()[0]["ticker"] == "RADARCO"
    assert j.record_user_decision("t1", "approved") == 1
    assert len(j.list_due_reviews(horizon_days=90)) == 1
    assert j.list_due_reviews(horizon_days=180) == []


def test_invoke_with_backoff_retries_transient_error():
    calls = {"n": 0}

    class _Flaky:
        def invoke(self, _msgs):
            calls["n"] += 1
            if calls["n"] < 2:
                raise RuntimeError("HTTP 429")
            return "ok"

    assert graph.invoke_with_backoff(_Flaky(), [], max_retries=2, base_delay_sec=0.01) == "ok"
    assert calls["n"] == 2


class _FakeChain:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = 0

    def invoke(self, _messages):
        self.calls += 1
        return self._responses.pop(0)


def test_graph_critic_runs_only_for_finalists_and_routes_split_watchlists(tmp_path: Path, monkeypatch):
    monkeypatch.setitem(config.SCREENERS, "quality_growth", "https://trendlyne.com/screener/primary/")
    monkeypatch.setitem(config.SCREENERS, "backup_value", "https://trendlyne.com/screener/primary/")

    critic = _FakeChain(
        [
            graph.CriticBatch(
                assessments=[
                    graph.CriticAssessment(
                        ticker="AAA",
                        biggest_risk="Cyclical margin peak",
                        entry_verdict="CONFIRM",
                        is_value_trap=False,
                    ),
                    graph.CriticAssessment(
                        ticker="BBB",
                        biggest_risk="Falling knife below DMAs",
                        entry_verdict="DOWNGRADE_TO_WAIT",
                        is_value_trap=False,
                        revisit_trigger="Reclaim 50 DMA",
                    ),
                ]
            )
        ]
    )

    conn = sqlite3.connect(str(tmp_path / "critic.db"), check_same_thread=False)
    try:
        app = graph.build_graph(
            checkpointer=SqliteSaver(conn),
            screener_fn=lambda _u, _f, screener_key="scan": [
                {"ticker": "AAA", "stock_name": "Alpha Ltd", "Durability Score": 90, "Valuation Score": 60, "Momentum Score": 70},
                {"ticker": "BBB", "stock_name": "Beta Ltd", "Durability Score": 85, "Valuation Score": 70, "Momentum Score": 40},
                {"ticker": "CCC", "stock_name": "Gamma Ltd", "Durability Score": 60, "Valuation Score": 50, "Momentum Score": 35},
            ],
            snapshot_fn=lambda t: {
                "ticker": t,
                "url": f"https://trendlyne.com/equity/1/{t}/",
                "technicals_summary": "Day RSI: 55.0 | Day MACD: 1.2",
            },
            journal_store=ResearchJournal(db_path=tmp_path / "j.db"),
            commander_chain=_FakeChain([graph.CommanderDecision(selected_screener="quality_growth", rank_preset="swing")]),
            analyst_chain=_FakeChain(
                [
                    graph.AnalystBatch(
                        evaluations=[
                            graph.StockEvaluation(
                                ticker="AAA",
                                conviction_score=8,
                                bull_points=["Durability 90 [screener]"],
                                bear_risks=["RSI 55.0 [snapshot]"],
                                recommended_action="PRIORITY_WATCHLIST",
                                one_line_verdict="Clean swing leader.",
                                track="swing",
                            ),
                            graph.StockEvaluation(
                                ticker="BBB",
                                conviction_score=7,
                                bull_points=["Durability 85 [screener]"],
                                bear_risks=["Weak momentum [screener]"],
                                recommended_action="PRIORITY_WATCHLIST",
                                one_line_verdict="Wait for entry.",
                                track="long_term",
                            ),
                            graph.StockEvaluation(
                                ticker="CCC",
                                conviction_score=4,
                                bull_points=[],
                                bear_risks=["Weak"],
                                recommended_action="PASS",
                                one_line_verdict="Skip.",
                            ),
                        ]
                    )
                ]
            ),
            critic_chain=critic,
        )
        run_cfg = {"configurable": {"thread_id": "v3_critic_1"}}
        app.invoke({"user_goal": "Test v3", "dry_run": True}, config=run_cfg)
        vals = app.get_state(run_cfg).values
        assert critic.calls == 1
        by_t = {a["ticker"]: a for a in vals["proposed_actions"]}
        assert by_t["AAA"]["watchlist"] == "AI_Swing_Setups"
        # Critic-downgraded picks are report-only (not proposed to Radar).
        assert "BBB" not in by_t
        bbb_eval = next(e for e in vals["evaluations"] if e["ticker"] == "BBB")
        assert bbb_eval["recommended_action"] == "TRACK_WAIT_FOR_ENTRY"
        assert bbb_eval["revisit_trigger"] == "Reclaim 50 DMA"
        assert bbb_eval.get("verifier_downgraded") is True
        bbb_ver = next(v for v in vals["verification_results"] if v["ticker"] == "BBB")
        assert "critic_downgrade_to_wait" in bbb_ver["gate_reasons"]
        assert "CCC" not in by_t
    finally:
        conn.close()

    # Low-score day skips Critic completely (0 tokens)
    silent_critic = _FakeChain([])
    conn2 = sqlite3.connect(str(tmp_path / "critic_skip.db"), check_same_thread=False)
    try:
        app2 = graph.build_graph(
            checkpointer=SqliteSaver(conn2),
            screener_fn=lambda _u, _f, screener_key="scan": [{"ticker": "LOW"}],
            snapshot_fn=lambda t: {"ticker": t, "url": f"https://trendlyne.com/equity/1/{t}/"},
            journal_store=ResearchJournal(db_path=tmp_path / "j2.db"),
            commander_chain=_FakeChain([graph.CommanderDecision(selected_screener="quality_growth")]),
            analyst_chain=_FakeChain(
                [
                    graph.AnalystBatch(
                        evaluations=[
                            graph.StockEvaluation(
                                ticker="LOW",
                                conviction_score=4,
                                recommended_action="NO_ACTION",
                                one_line_verdict="Nothing compelling today.",
                            )
                        ]
                    )
                ]
            ),
            critic_chain=silent_critic,
        )
        app2.invoke({"user_goal": "Test skip", "dry_run": True}, config={"configurable": {"thread_id": "v3_skip"}})
        assert silent_critic.calls == 0
    finally:
        conn2.close()


def test_choose_pass2_screener_adapts_to_goal_regime_and_primary(monkeypatch):
    monkeypatch.setitem(config.SCREENERS, "quality_growth", "https://t/1/")
    monkeypatch.setitem(config.SCREENERS, "momentum_breakout", "https://t/2/")
    monkeypatch.setitem(config.SCREENERS, "smart_money", "https://t/3/")
    monkeypatch.setitem(config.SCREENERS, "backup_value", "https://t/4/")
    avail = ["quality_growth", "momentum_breakout", "smart_money", "backup_value"]

    assert graph.choose_pass2_screener("quality_growth", "Find swing breakouts", "NEUTRAL", available=avail) == "momentum_breakout"
    assert graph.choose_pass2_screener("quality_growth", "Find institutional smart money buys", "NEUTRAL", available=avail) == "smart_money"
    assert graph.choose_pass2_screener("quality_growth", "Find quality stocks", "NEUTRAL", available=avail) == "smart_money"
    assert graph.choose_pass2_screener("backup_value", "Find banks", "NEUTRAL", available=avail) == "quality_growth"
    assert graph.choose_pass2_screener("smart_money", "Accumulation", "RISK_OFF", available=avail) == "quality_growth"
    assert graph.choose_pass2_screener("smart_money", "Accumulation", "RISK_ON", available=avail) == "momentum_breakout"


def test_choose_stock_sections_picks_signal_driven_pair():
    assert graph.choose_stock_sections("smart_money", {"swing_signal": "CONSOLIDATION"}) == ("monthly_mf", "delivery")
    assert graph.choose_stock_sections("momentum_breakout", {"vol_ratio_20d": 2.1}) == ("delivery", "consensus")
    assert graph.choose_stock_sections("momentum_breakout", {"vol_ratio_20d": 0.9}) == ("delivery", "buy_sell_zone")
    assert graph.choose_stock_sections("backup_value", {"swing_signal": "WAIT"}) == ("consensus", "delivery")
    assert graph.choose_stock_sections("quality_growth", {"swing_signal": "FALLING_KNIFE"}) == ("delivery", "insider_sast")
    assert graph.choose_stock_sections("quality_growth", {"swing_signal": "CONSOLIDATION"}) == ("consensus", "delivery")


def test_extract_screener_rotation_hint_rotates_daily(tmp_path: Path):
    from tl_tools.core.cache import TTLCache

    cache = TTLCache(db_path=tmp_path / "rot.db")
    avail = ["quality_growth", "smart_money", "momentum_breakout", "backup_value"]
    assert graph._extract_screener_rotation_hint(avail, cache) == ("", "quality_growth")

    cache.set("meta:last_primary_screener", "quality_growth", ttl_sec=3600)
    assert graph._extract_screener_rotation_hint(avail, cache) == ("quality_growth", "smart_money")

    cache.set("meta:last_primary_screener", "backup_value", ttl_sec=3600)
    assert graph._extract_screener_rotation_hint(avail, cache) == ("backup_value", "quality_growth")


def test_researcher_records_screener_key_not_upstox_isin(tmp_path: Path, monkeypatch):
    from contextlib import contextmanager
    from tl_tools.approved import nse_announcements, stock_section, upstox_data
    from tl_tools.core.cache import TTLCache

    @contextmanager
    def _dummy_page():
        yield object()

    cache = TTLCache(db_path=tmp_path / "rot_shadow.db")
    monkeypatch.setitem(config.SCREENERS, "quality_growth", "https://trendlyne.com/screener/primary/")
    monkeypatch.setattr(graph.tools, "open_trendlyne_page", _dummy_page)
    monkeypatch.setattr(
        graph.tools,
        "_capture_snapshot_on_page",
        lambda _page, ticker, stock_name=None: {
            "ticker": ticker,
            "stock_name": stock_name or ticker,
            "url": f"https://trendlyne.com/equity/1/{ticker}/",
            "technicals_summary": "Day RSI: 55.0 | Day MACD: 1.2",
        },
    )
    monkeypatch.setattr(upstox_data, "get_upstox_token", lambda: "fake-token")
    monkeypatch.setattr(upstox_data, "resolve_instrument_key", lambda _t, isin=None: "NSE_EQ|INE050A01025")
    monkeypatch.setattr(
        upstox_data,
        "fetch_daily_candles",
        lambda _key, days=365, cache=None: (
            [{"date": f"2026-11-{d:02d}", "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0 + d * 0.1, "volume": 10000.0} for d in range(1, 26)],
            "ok",
        ),
    )
    monkeypatch.setattr(nse_announcements, "fetch_stock_announcements", lambda *_a, **_kw: {"status": "empty", "filings": []})
    monkeypatch.setattr(stock_section, "fetch_stock_section", lambda _u, _s, cache=None: {"status": "empty", "cache_hit": True})

    conn = sqlite3.connect(str(tmp_path / "rnode.db"), check_same_thread=False)
    try:
        app = graph.build_graph(
            checkpointer=SqliteSaver(conn),
            screener_fn=lambda _u, _f, screener_key="scan": [
                {"ticker": "AAA", "stock_name": "Alpha Ltd", "Durability Score": 90, "Valuation Score": 60, "Momentum Score": 70},
            ],
            snapshot_fn=None,
            cache_store=cache,
            journal_store=ResearchJournal(db_path=tmp_path / "j.db"),
            commander_chain=_FakeChain([graph.CommanderDecision(selected_screener="quality_growth", rank_preset="long_term")]),
            analyst_chain=_FakeChain([graph.AnalystBatch(evaluations=[])]),
            critic_chain=_FakeChain([graph.CriticBatch(assessments=[])]),
        )
        run_cfg = {"configurable": {"thread_id": "v3_rot_shadow"}}
        app.invoke({"user_goal": "Test rotation persistence", "dry_run": True}, config=run_cfg)
        assert cache.get("meta:last_primary_screener") == "quality_growth"
    finally:
        conn.close()

