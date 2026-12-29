"""Regression tests for deep-audit fixes in graph.py and bench_tracker.py."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver

import config
import graph
from bench_tracker import BenchTracker
from tl_tools.core import evidence_scorecard
from tl_tools.core.journal import ResearchJournal
from tl_tools.core.thesis import ThesisStore


def _seed_bench_position(db: Path, ticker: str = "AAA") -> BenchTracker:
    j = ResearchJournal(db)
    j.log_entries(
        "thr_audit",
        [
            {
                "ticker": ticker,
                "stock_name": f"{ticker} Ltd",
                "sector": "IT",
                "quality_grade": "A",
                "action": "ALERT_ONLY",
                "ltp_at_call": 100.0,
                "run_date": "2026-12-20",
            }
        ],
    )
    bt = BenchTracker(db)
    bt.sync_from_journal()
    return bt


def _seed_active_thesis(db: Path, ticker: str = "AAA") -> str:
    store = ThesisStore(db)
    res = store.create_thesis(
        {
            "ticker": ticker,
            "stock_name": f"{ticker} Ltd",
            "sector": "IT",
            "horizon": "long_term",
            "key_thesis": "Durable ROE compounder.",
            "variant_perception": "Market underprices margin stability.",
            "entry_ltp": 100.0,
            "verification_status": "VERIFIED",
            "scenarios": [
                {"name": "bear", "probability": 25, "target": 85.0},
                {"name": "base", "probability": 50, "target": 120.0},
                {"name": "bull", "probability": 25, "target": 135.0},
            ],
            "kpis": [],
            "catalysts": [],
            "invalidation": [{"condition": "Close below 90", "kind": "price_below", "level": 90.0, "severity": "HARD", "note": "Stop"}],
            "exit_rules": [{"rule_key": "hard_stop", "kind": "price_below", "level": 90.0, "tranche_pct": 100.0, "note": "Stop"}],
        }
    )
    tid = str(res["thesis_id"])
    store.set_status(tid, "ACTIVE", reason_code="seed", reason_detail="test")
    return tid


class _StatusError(Exception):
    def __init__(self, msg: str, status_code: int) -> None:
        super().__init__(msg)
        self.status_code = status_code


class _AuthenticationError(Exception):
    pass


class _RateLimitError(Exception):
    pass


@pytest.mark.parametrize(
    "exc",
    [
        ValueError("invalid prompt schema"),
        _AuthenticationError("bad api key"),
        _StatusError("unauthorized", 401),
        _StatusError("forbidden", 403),
        _StatusError("invalid timeout parameter", 400),
        _StatusError("model not found", 404),
        RuntimeError("HTTP 401 unauthorized"),
        RuntimeError("HTTP 400 bad request"),
    ],
)
def test_invoke_with_backoff_fails_fast_on_permanent_errors(exc: Exception) -> None:
    calls = {"n": 0}

    class _PermanentFail:
        def invoke(self, _msgs):
            calls["n"] += 1
            raise exc

    stats: dict = {}
    with pytest.raises(type(exc)):
        graph.invoke_with_backoff(
            _PermanentFail(),
            [],
            max_retries=2,
            base_delay_sec=0.001,
            stats_out=stats,
        )
    assert calls["n"] == 1
    assert stats["attempts"] == 1
    assert stats["retries"] == 0
    assert stats["success"] is False


@pytest.mark.parametrize(
    "exc",
    [
        TimeoutError("request timed out"),
        ConnectionError("connection reset"),
        _RateLimitError("slow down"),
        _StatusError("gateway error", 502),
        RuntimeError("HTTP 429"),
        RuntimeError("503 service unavailable"),
    ],
)
def test_invoke_with_backoff_retries_transient_errors(exc: Exception) -> None:
    calls = {"n": 0}

    class _Flaky:
        def invoke(self, _msgs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise exc
            return "recovered"

    stats: dict = {}
    out = graph.invoke_with_backoff(
        _Flaky(),
        [],
        max_retries=2,
        base_delay_sec=0.001,
        stats_out=stats,
    )
    assert out == "recovered"
    assert calls["n"] == 2
    assert stats["attempts"] == 2
    assert stats["retries"] == 1
    assert stats["success"] is True


def test_invoke_with_backoff_retries_wrapped_transient_cause() -> None:
    calls = {"n": 0}

    class _WrappedFlaky:
        def invoke(self, _msgs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("wrapper failure") from TimeoutError("timed out")
            return "ok"

    stats: dict = {}
    out = graph.invoke_with_backoff(
        _WrappedFlaky(),
        [],
        max_retries=2,
        base_delay_sec=0.001,
        stats_out=stats,
    )
    assert out == "ok"
    assert calls["n"] == 2
    assert stats["timeouts"] == 1


def test_analyst_node_records_finalist_scorecard_error_in_data_gaps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(config.SCREENERS, "quality_growth", "https://trendlyne.com/screener/primary/")
    monkeypatch.setitem(config.SCREENERS, "backup_value", "https://trendlyne.com/screener/primary/")

    def _boom(*_args, **_kwargs):
        raise RuntimeError("scorecard exploded")

    monkeypatch.setattr(evidence_scorecard, "assess_candidates", _boom)

    class _FakeAnalyst:
        def invoke(self, _messages):
            return graph.AnalystBatch(
                evaluations=[
                    graph.StockEvaluation(
                        ticker="AAA",
                        conviction_score=6,
                        bull_points=["ROE 20% and PE 18"],
                        bear_risks=["Monitor margins"],
                        recommended_action="ALERT_ONLY",
                        one_line_verdict="Hold on watch.",
                    )
                ]
            )

    class _FakeCommander:
        def invoke(self, _messages):
            return graph.CommanderDecision(
                selected_screener="quality_growth",
                filter_overrides={},
                reasoning="test",
            )

    conn = sqlite3.connect(str(tmp_path / "analyst_gaps.db"), check_same_thread=False)
    try:
        app = graph.build_graph(
            checkpointer=SqliteSaver(conn),
            screener_fn=lambda _u, _f, screener_key="scan": [
                {
                    "Stock Name": "AAA Ltd",
                    "NSE Code": "AAA",
                    "LTP": 100.0,
                    "PE TTM": 18.0,
                    "ROE Ann %": 20.0,
                    "Durability Score": 70,
                    "Valuation Score": 60,
                    "Market Cap": 5000.0,
                }
            ],
            snapshot_fn=lambda ticker: {
                "ticker": ticker,
                "url": f"https://trendlyne.com/equity/1/{ticker}/company/",
                "dvm": "D:70 V:60 M:55",
                "ltp": 100.0,
                "upstox_tech": {"ltp": 100.0},
            },
            commander_chain=_FakeCommander(),
            analyst_chain=_FakeAnalyst(),
            market_pulse_fn=lambda: {},
        )
        cfg = {"configurable": {"thread_id": "t_gaps"}}
        res = app.invoke({"user_goal": "test gaps", "attempt": 1, "allow_retry": False}, config=cfg)
        gaps = res.get("data_gaps") or []
        assert any("Finalist scorecard recompute skipped: RuntimeError" in g for g in gaps)
    finally:
        conn.close()


@pytest.mark.parametrize("col,bad_value", [
    ("thesis_flags_json", "{not-valid-json"),
    ("flags_json", "{not-valid-json"),
    ("thesis_flags_json", json.dumps({"flag": "CORP_ACTION_ADJUST_NEEDED"})),
])
def test_trim_pct_fails_closed_on_corrupt_flags_json(
    tmp_path: Path, col: str, bad_value: str
) -> None:
    db = tmp_path / "journal.db"
    bt = _seed_bench_position(db)
    bt.apply_user_action("AAA", "buy", price=100.0, qty=10.0, fees_inr=0.0)
    with sqlite3.connect(db) as conn:
        conn.execute(f"UPDATE tracked_positions SET {col} = ? WHERE ticker = 'AAA'", (bad_value,))
        conn.commit()
    with pytest.raises(ValueError, match="Explicit qty required"):
        bt.apply_user_action("AAA", "trim", price=50.0, trim_pct=50.0)
    # Explicit qty trim remains permitted when user verifies adjusted quantity.
    res = bt.apply_user_action("AAA", "trim", price=50.0, qty=5.0, note="verified qty")
    assert res["trim_qty"] == 5.0


@pytest.mark.parametrize("action", ["sell", "archive"])
def test_bench_sell_and_archive_warn_when_thesis_archive_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    db = tmp_path / "journal.db"
    bt = _seed_bench_position(db)
    tid = _seed_active_thesis(db, "AAA")
    bt.apply_user_action("AAA", "buy", price=100.0, qty=10.0, fees_inr=0.0)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE tracked_positions SET thesis_id = ? WHERE ticker = 'AAA'", (tid,))
        conn.commit()

    def _boom(self, *_args, **_kwargs):
        raise RuntimeError("archive write failed")

    monkeypatch.setattr(ThesisStore, "set_status", _boom)

    kwargs = {"price": 110.0, "qty": 10.0, "fees_inr": 0.0} if action == "sell" else {"note": "done"}
    out = bt.apply_user_action("AAA", action, **kwargs)
    assert out["status"] == "ok"
    assert "thesis_archive_failed:RuntimeError" in (out.get("warnings") or [])


def test_backtest_lab_stcg_post_tax_preserves_losing_periods() -> None:
    import backtest_lab

    periods = [
        {"avg_chg_pct": -50.0},
        {"avg_chg_pct": 100.0},
        {"avg_chg_pct": -20.0},
        {"avg_chg_pct": 40.0},
    ]
    turnovers = [0.0, 1.0, 1.0, 1.0]
    pre_tax, _ = backtest_lab._cagr_from_periods(periods, 4.0, rt_cost=0.01, turnovers=turnovers)
    post_tax = backtest_lab._post_tax_cagr_pct(
        periods, 4.0, turnovers=turnovers, rt_cost=0.01, tax_bucket="STCG"
    )
    assert post_tax < pre_tax
    # Pure loss path must stay strongly negative (never wiped to 0%).
    loss_only = [{"avg_chg_pct": -30.0}, {"avg_chg_pct": -20.0}]
    loss_post = backtest_lab._post_tax_cagr_pct(
        loss_only, 4.0, turnovers=[0.0, 1.0], rt_cost=0.01, tax_bucket="STCG"
    )
    assert loss_post < -50.0


def test_degenerate_bull_base_spread_marks_ev_incomplete_and_thesis_basis() -> None:
    from tl_tools.core.expectancy import compute_scenario_ev
    from tl_tools.core.thesis import derive_scenario_anchors

    anchors = derive_scenario_anchors(
        ltp=379.0,
        invalidation=365.19,
        consensus=463.0,
        target=None,
        high_52w=None,
        atr_pct=2.5,
        use_consensus_as_base=True,
    )
    assert anchors["basis"]["bull"] == "collapsed_to_base"
    assert anchors["bull"] == pytest.approx(463.01, abs=0.01)

    ev = compute_scenario_ev(
        [
            {"name": "bear", "probability": 25, "target": 365.19},
            {"name": "base", "probability": 50, "target": 463.0},
            {"name": "bull", "probability": 25, "target": 463.01},
        ],
        ltp=379.0,
    )
    assert ev["status"] == "INCOMPLETE"
    assert "degenerate_bull_base_spread" in (ev.get("issues") or [])
    assert ev["ev_return_pct"] is None


def test_persist_journal_skips_skip_theses_and_drafts_fallback_theses(tmp_path: Path) -> None:
    db = tmp_path / "journal.db"
    j = ResearchJournal(db)
    base_tp = {
        "stock_name": "Test Ltd",
        "sector": "IT",
        "horizon": "long_term",
        "key_thesis": "Test thesis",
        "variant_perception": "Test variant",
        "entry_ltp": 100.0,
        "verification_status": "FALLBACK",
        "scenarios": [
            {"name": "bear", "probability": 25, "target": 90.0},
            {"name": "base", "probability": 50, "target": 115.0},
            {"name": "bull", "probability": 25, "target": 130.0},
        ],
        "kpis": [],
        "catalysts": [],
        "invalidation": [{"condition": "Close below 90", "kind": "price_below", "level": 90.0, "severity": "HARD", "note": "Stop"}],
        "exit_rules": [{"rule_key": "hard_stop", "kind": "price_below", "level": 90.0, "tranche_pct": 100.0, "note": "Stop"}],
    }
    state = {
        "evaluations": [
            {
                "ticker": "SKP",
                "recommended_action": "SKIP",
                "thesis_verification_status": "FALLBACK",
                "thesis_payload": {**base_tp, "ticker": "SKP"},
            },
            {
                "ticker": "ALT",
                "recommended_action": "ALERT_ONLY",
                "thesis_verification_status": "FALLBACK",
                "thesis_payload": {**base_tp, "ticker": "ALT"},
            },
            {
                "ticker": "VER",
                "recommended_action": "TRACK_WAIT_FOR_ENTRY",
                "thesis_verification_status": "VERIFIED",
                "thesis_payload": {**base_tp, "ticker": "VER", "verification_status": "VERIFIED"},
            },
        ],
        "execution_logs": [],
        "market_regime": {},
        "dry_run": True,
    }
    graph.persist_journal_from_state("thr_skip_test", state, "pending_report_only", journal_store=j)
    theses = {t["ticker"]: t for t in ThesisStore(db).list_theses(limit=20)}
    assert "SKP" not in theses
    assert theses["ALT"]["status"] == "DRAFT"
    assert theses["VER"]["status"] == "ACTIVE"


def test_markdown_report_suppresses_partial_exit_plan_on_skip() -> None:
    state = {
        "user_goal": "test report",
        "selected_screener": "quality_growth",
        "attempt": 1,
        "evaluations": [
            {
                "ticker": "SKP",
                "stock_name": "Skip Ltd",
                "conviction_score": 2,
                "recommended_action": "SKIP",
                "track": "long_term",
                "one_line_verdict": "Avoid.",
                "partial_exits": {
                    "tiers": [{"level": "TP1", "price": 110.0, "trim_pct": 33.33, "stop_after": 100.0}],
                    "runner": {"remaining_pct": 66.67, "trailing": "peak - 1R"},
                },
            },
            {
                "ticker": "ALT",
                "stock_name": "Alert Ltd",
                "conviction_score": 5,
                "recommended_action": "ALERT_ONLY",
                "track": "long_term",
                "one_line_verdict": "Watch.",
                "partial_exits": {
                    "tiers": [{"level": "TP1", "price": 110.0, "trim_pct": 33.33, "stop_after": 100.0}],
                    "runner": {"remaining_pct": 66.67, "trailing": "peak - 1R"},
                },
            },
        ],
        "proposed_actions": [],
        "execution_logs": [],
        "data_gaps": [],
    }
    md = graph.format_markdown_report(state)
    skp_section = md.split("### SKP")[1].split("### ALT")[0]
    alt_section = md.split("### ALT")[1]
    assert "Partial Exit Plan" not in skp_section
    assert "Partial Exit Plan" in alt_section


def test_bench_trigger_guards_enrollment_and_inverted_support() -> None:
    from datetime import date, timedelta

    import bench_tracker

    def _candles(end_date: str, px: float, n: int = 30):
        d = date.fromisoformat(end_date)
        out = []
        while len(out) < n:
            if d.weekday() < 5:
                out.append({"date": d.isoformat(), "open": px, "high": px, "low": px, "close": px, "volume": 100000})
            d -= timedelta(days=1)
        out.reverse()
        return out

    # Same-day / pre-enrollment bar satisfying rule -> TRIGGER_ALREADY_MET_AT_ENROLLMENT (not CUSTOM_TRIGGER_FIRED)
    res_same = bench_tracker.evaluate_position_state(
        {
            "ticker": "ACE",
            "bench_state": "WAIT_FOR_ENTRY",
            "horizon": "long_term",
            "first_called_date": "2026-12-28",
            "first_called_price": 1324.5,
            "revisit_trigger": "Price crosses above 50-DMA",
            "trigger_rule": {"kind": "price_above", "value": 1207.77},
        },
        _candles("2026-12-28", 1324.5),
        nifty_candles=_candles("2026-12-28", 24000.0),
        as_of=date(2026, 12, 29),
    )
    assert "TRIGGER_ALREADY_MET_AT_ENROLLMENT" in res_same["flags"]
    assert "CUSTOM_TRIGGER_FIRED" not in res_same["flags"]

    # Post-enrollment bar satisfying valid rule -> CUSTOM_TRIGGER_FIRED
    res_post = bench_tracker.evaluate_position_state(
        {
            "ticker": "ACE",
            "bench_state": "WAIT_FOR_ENTRY",
            "horizon": "long_term",
            "first_called_date": "2026-12-27",
            "first_called_price": 1190.0,
            "revisit_trigger": "Price crosses above 1207",
            "trigger_rule": {"kind": "price_above", "value": 1207.0},
        },
        _candles("2026-12-28", 1220.0),
        nifty_candles=_candles("2026-12-28", 24000.0),
        as_of=date(2026, 12, 29),
    )
    assert "CUSTOM_TRIGGER_FIRED" in res_post["flags"]

    # Inverted support test ("Support test at 820" stored as price_above 820) -> TRIGGER_REVIEW_DIRECTION
    res_inv = bench_tracker.evaluate_position_state(
        {
            "ticker": "HDFCBANK",
            "bench_state": "WAIT_FOR_ENTRY",
            "horizon": "long_term",
            "first_called_date": "2026-12-27",
            "first_called_price": 857.55,
            "revisit_trigger": "Support test at 820",
            "trigger_rule": {"kind": "price_above", "value": 820.0},
        },
        _candles("2026-12-28", 857.55),
        nifty_candles=_candles("2026-12-28", 24000.0),
        as_of=date(2026, 12, 29),
    )
    assert "TRIGGER_REVIEW_DIRECTION" in res_inv["flags"]
    assert "CUSTOM_TRIGGER_FIRED" not in res_inv["flags"]


def test_prefilter_upstox_cap_covers_full_pool() -> None:
    assert int(config.LIMITS["max_prefilter_upstox"]) >= 50
