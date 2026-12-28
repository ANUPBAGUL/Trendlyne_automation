"""Phase 7 regression tests: LLM token/timeout accounting, scan logs, report honesty."""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

import config
import graph
from tl_tools.core.journal import ResearchJournal


def test_llm_limits_are_configured_with_safe_defaults():
    assert float(config.LIMITS["llm_timeout_sec"]) > 0
    assert int(config.LIMITS["llm_max_retries"]) >= 0
    assert float(config.LIMITS["llm_backoff_base_sec"]) > 0


def test_llm_usage_tracker_parses_usage_metadata_and_llm_output():
    msg = SimpleNamespace(usage_metadata={"input_tokens": 90, "output_tokens": 30, "total_tokens": 120})
    resp1 = SimpleNamespace(llm_output={}, generations=[[SimpleNamespace(message=msg)]])
    t1 = graph.LLMUsageTracker()
    t1.on_llm_end(resp1)
    assert t1.tokens_reported is True
    assert t1.prompt_tokens == 90
    assert t1.completion_tokens == 30
    assert t1.total_tokens == 120

    resp2 = SimpleNamespace(
        llm_output={"token_usage": {"prompt_tokens": 40, "completion_tokens": 10, "total_tokens": 50}},
        generations=[],
    )
    t2 = graph.LLMUsageTracker()
    t2.on_llm_end(resp2)
    assert (t2.prompt_tokens, t2.completion_tokens, t2.total_tokens) == (40, 10, 50)
    assert t2.tokens_reported is True

    t3 = graph.LLMUsageTracker()
    t3.on_llm_end(SimpleNamespace(llm_output={}, generations=[]))
    assert t3.tokens_reported is False and t3.total_tokens == 0


def test_invoke_with_backoff_accounts_attempts_timeouts_and_callback_tokens():
    calls = {"n": 0}

    class FlakyChain:
        def invoke(self, _msgs, config=None):
            calls["n"] += 1
            if calls["n"] == 1:
                raise TimeoutError("request timed out")
            msg = SimpleNamespace(usage_metadata={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15})
            for cb in (config or {}).get("callbacks") or []:
                cb.on_llm_end(SimpleNamespace(llm_output={}, generations=[[SimpleNamespace(message=msg)]]))
            return "ok"

    tracker = graph.LLMUsageTracker()
    stats: dict = {}
    out = graph.invoke_with_backoff(
        FlakyChain(),
        [],
        max_retries=2,
        base_delay_sec=0.001,
        usage_tracker=tracker,
        stats_out=stats,
    )
    assert out == "ok"
    assert stats["calls"] == 1
    assert stats["attempts"] == 2
    assert stats["retries"] == 1
    assert stats["timeouts"] == 1
    assert stats["success"] is True
    assert stats["elapsed_ms"] >= 0
    assert "TimeoutError" in stats["error_types"]
    assert tracker.total_tokens == 15

    # Final failure still records accounting and re-raises.
    class AlwaysFails:
        def invoke(self, _msgs):
            raise TimeoutError("still timing out")

    stats_fail: dict = {}
    with pytest.raises(TimeoutError):
        graph.invoke_with_backoff(
            AlwaysFails(), [], max_retries=1, base_delay_sec=0.001, stats_out=stats_fail
        )
    assert stats_fail["success"] is False
    assert stats_fail["calls"] == 0
    assert stats_fail["attempts"] == 2
    assert stats_fail["retries"] == 1
    assert stats_fail["timeouts"] == 2


def test_llm_model_builders_set_timeout_and_disable_sdk_retries(monkeypatch):
    import langchain_google_genai
    import langchain_groq

    captured: dict[str, dict] = {}

    class FakeGemini:
        def __init__(self, **kwargs):
            captured["gemini"] = kwargs

    class FakeGroq:
        def __init__(self, **kwargs):
            captured["groq"] = kwargs

    monkeypatch.setattr(langchain_google_genai, "ChatGoogleGenerativeAI", FakeGemini)
    monkeypatch.setattr(langchain_groq, "ChatGroq", FakeGroq)
    monkeypatch.setenv("GOOGLE_API_KEY", "fake-google")
    monkeypatch.setenv("GROQ_API_KEY", "fake-groq")

    assert graph._build_gemini_model("commander") is not None
    assert graph._build_groq_model("analyst") is not None
    timeout = float(config.LIMITS["llm_timeout_sec"])
    assert captured["gemini"]["request_timeout"] == timeout
    assert captured["gemini"]["retries"] == 0
    assert captured["groq"]["timeout"] == timeout
    assert captured["groq"]["max_retries"] == 0


def _fake_chain_ok(result):
    class _Chain:
        def invoke(self, _msgs):
            return result

    return _Chain()


def test_graph_records_llm_usage_and_report_shows_honest_tokens(tmp_path, monkeypatch):
    from langgraph.checkpoint.sqlite import SqliteSaver

    monkeypatch.setattr(config, "SCREENERS", {
        "quality_growth": "https://trendlyne.com/fundamentals/stock-screener/1/p1/",
    })
    commander = _fake_chain_ok(
        graph.CommanderDecision(
            selected_screener="quality_growth",
            rank_preset="quality",
            filter_overrides={},
            plan_summary="Offline plan",
            reasoning="test",
        )
    )
    analyst = _fake_chain_ok(
        graph.AnalystBatch(
            evaluations=[
                graph.StockEvaluation(
                    ticker="INFY",
                    conviction_score=5,
                    bull_points=["Clean screen [screener]"],
                    bear_risks=["Verify filing [snapshot]"],
                    recommended_action="ALERT_ONLY",
                    one_line_verdict="Watchlist review candidate",
                )
            ]
        )
    )
    conn = sqlite3.connect(str(tmp_path / "cp.db"), check_same_thread=False)
    try:
        app = graph.build_graph(
            checkpointer=SqliteSaver(conn),
            screener_fn=lambda *_a, **_kw: [
                {"ticker": "INFY", "stock_name": "Infosys", "LTP": 1500.0, "Durability Score": 85}
            ],
            snapshot_fn=lambda t: {
                "ticker": t,
                "url": f"https://trendlyne.com/equity/1/{t}/x/",
                "snapshot_status": "ok",
                "dvm_summary": "Durability: 85",
            },
            market_pulse_fn=lambda: None,
            commander_chain=commander,
            analyst_chain=analyst,
        )
        cfg = {"configurable": {"thread_id": "phase7_usage"}}
        app.invoke({"user_goal": "Test usage", "attempt": 1, "active_filters": {}}, config=cfg)
        vals = app.get_state(cfg).values
    finally:
        conn.close()

    usage = vals.get("llm_usage") or {}
    assert usage["calls"] == 2
    assert usage["attempts"] == 2
    assert usage["timeouts"] == 0
    assert usage["tokens_reported"] is False
    assert usage["by_role"]["commander"]["calls"] == 1
    assert usage["by_role"]["analyst"]["calls"] == 1
    report = graph.format_markdown_report(vals)
    assert "LLM Usage" in report
    assert "calls=2" in report
    assert "tokens=n/a" in report

    # Persist to journal scan_quality with explicit reported token usage.
    state_for_log = dict(vals)
    state_for_log["llm_usage"] = {
        **usage,
        "tokens_reported": True,
        "prompt_tokens": 100,
        "completion_tokens": 25,
        "total_tokens": 125,
    }
    j = ResearchJournal(tmp_path / "j.db")
    assert graph.persist_journal_from_state("phase7_usage", state_for_log, "pending", journal_store=j) == 1
    row = j.list_scan_quality(limit=1)[0]
    assert row["llm_calls"] == 2
    assert row["llm_attempts"] == 2
    assert row["llm_retries"] == 0
    assert row["llm_timeouts"] == 0
    assert row["llm_tokens_total"] == 125


def test_persist_journal_logs_zero_eval_scans_and_llm_n_a(tmp_path):
    j = ResearchJournal(tmp_path / "j.db")
    state_vals = {
        "selected_screener": "quality_growth",
        "market_regime": {"stance": "NEUTRAL", "data_quality": "complete"},
        "all_candidates": [],
        "all_snapshots": [],
        "evaluations": [],
        "llm_usage": {
            "calls": 1,
            "attempts": 2,
            "retries": 1,
            "timeouts": 1,
            "elapsed_ms": 321,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "tokens_reported": False,
            "by_role": {"commander": {"calls": 1}},
        },
        "data_gaps": ["Screener returned 0 candidates"],
        "execution_logs": ["[screener] Attempt 1 ('quality_growth') -> 0 filtered candidates"],
    }
    assert graph.persist_journal_from_state("zero_eval_thread", state_vals, "pending_report_only", journal_store=j) == 0
    rows = j.list_scan_quality(limit=5)
    assert len(rows) == 1
    r = rows[0]
    assert r["thread_id"] == "zero_eval_thread"
    assert r["eval_count"] == 0
    assert r["llm_calls"] == 1
    assert r["llm_attempts"] == 2
    assert r["llm_retries"] == 1
    assert r["llm_timeouts"] == 1
    assert r["llm_elapsed_ms"] == 321
    assert r["llm_tokens_total"] is None


def test_provider_fallback_errors_are_accounted_without_double_counting():
    tracker = graph.LLMUsageTracker()
    tracker.on_llm_error(TimeoutError("primary provider timed out"))
    msg = SimpleNamespace(usage_metadata={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15})
    tracker.on_llm_end(SimpleNamespace(llm_output={}, generations=[[SimpleNamespace(message=msg)]]))
    stats = {
        "calls": 1,
        "attempts": 1,
        "retries": 0,
        "timeouts": 0,
        "elapsed_ms": 5,
        "error_types": [],
        "success": True,
    }
    usage = graph._merge_llm_usage({}, "analyst", stats, tracker)
    assert usage["calls"] == 1
    assert usage["timeouts"] == 1
    assert usage["tokens_reported"] is True
    assert usage["total_tokens"] == 15
    assert "TimeoutError" in usage["by_role"]["analyst"]["error_types"]
    line = graph._llm_usage_log_line("analyst", stats, tracker)
    assert "timeouts=1" in line and "TimeoutError" in line

    # When the outer invoke itself failed, tracker errors are not counted twice.
    failed_stats = {
        "calls": 0,
        "attempts": 2,
        "retries": 1,
        "timeouts": 2,
        "elapsed_ms": 5,
        "error_types": ["TimeoutError", "TimeoutError"],
        "success": False,
    }
    failed_usage = graph._merge_llm_usage({}, "critic", failed_stats, tracker)
    assert failed_usage["timeouts"] == 2
    assert failed_usage["by_role"]["critic"]["error_types"].count("TimeoutError") == 2


def test_tool_builder_and_screener_builder_set_llm_timeouts(monkeypatch):
    import langchain_google_genai
    import langchain_groq
    import screener_builder
    import tool_smith

    captured: dict[str, list[dict]] = {}

    class _Structured:
        def invoke(self, _msgs):
            raise RuntimeError("stub LLM failure")

    class FakeGemini:
        def __init__(self, **kwargs):
            captured.setdefault("gemini", []).append(kwargs)

        def with_structured_output(self, _schema):
            return _Structured()

    class FakeGroq:
        def __init__(self, **kwargs):
            captured.setdefault("groq", []).append(kwargs)

        def with_structured_output(self, _schema):
            return _Structured()

    monkeypatch.setattr(langchain_google_genai, "ChatGoogleGenerativeAI", FakeGemini)
    monkeypatch.setattr(langchain_groq, "ChatGroq", FakeGroq)
    timeout = float(config.LIMITS["llm_timeout_sec"])

    monkeypatch.setenv("GOOGLE_API_KEY", "fake-google")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    assert tool_smith._build_llm_chain() is not None
    assert captured["gemini"][-1]["request_timeout"] == timeout
    assert captured["gemini"][-1]["retries"] == 0

    monkeypatch.setenv("GROQ_API_KEY", "fake-groq")
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    assert tool_smith._build_llm_chain() is not None
    assert captured["groq"][-1]["timeout"] == timeout
    assert captured["groq"][-1]["max_retries"] == 0
    assert captured["groq"][-1]["model"] == config.MODELS["analyst_fallback"]
    assert captured["groq"][-1]["model"] != config.MODELS["analyst"]

    monkeypatch.setenv("GOOGLE_API_KEY", "fake-google")
    out = screener_builder._design_spec_with_llm("t_scr", "quality stocks")
    assert out is not None
    assert captured["gemini"][-1]["request_timeout"] == timeout
    assert captured["gemini"][-1]["retries"] == 0


def test_graph_callback_chain_reports_tokens_to_report_and_scan_quality(tmp_path, monkeypatch):
    from langgraph.checkpoint.sqlite import SqliteSaver

    monkeypatch.setattr(config, "SCREENERS", {
        "quality_growth": "https://trendlyne.com/fundamentals/stock-screener/1/p1/",
    })

    class CallbackChain:
        def __init__(self, result, tokens):
            self.result = result
            self.tokens = tokens

        def invoke(self, _msgs, config=None):
            msg = SimpleNamespace(usage_metadata=self.tokens)
            for cb in (config or {}).get("callbacks") or []:
                cb.on_llm_end(SimpleNamespace(llm_output={}, generations=[[SimpleNamespace(message=msg)]]))
            return self.result

    commander = CallbackChain(
        graph.CommanderDecision(
            selected_screener="quality_growth",
            rank_preset="quality",
            filter_overrides={},
            plan_summary="Offline plan",
            reasoning="test",
        ),
        {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120},
    )
    analyst = CallbackChain(
        graph.AnalystBatch(
            evaluations=[
                graph.StockEvaluation(
                    ticker="INFY",
                    conviction_score=5,
                    bull_points=["Clean screen [screener]"],
                    bear_risks=["Verify filing [snapshot]"],
                    recommended_action="ALERT_ONLY",
                    one_line_verdict="Watchlist review candidate",
                )
            ]
        ),
        {"input_tokens": 50, "output_tokens": 10, "total_tokens": 60},
    )
    conn = sqlite3.connect(str(tmp_path / "cp.db"), check_same_thread=False)
    try:
        app = graph.build_graph(
            checkpointer=SqliteSaver(conn),
            screener_fn=lambda *_a, **_kw: [
                {"ticker": "INFY", "stock_name": "Infosys", "LTP": 1500.0, "Durability Score": 85}
            ],
            snapshot_fn=lambda t: {
                "ticker": t,
                "url": f"https://trendlyne.com/equity/1/{t}/x/",
                "snapshot_status": "ok",
                "dvm_summary": "Durability: 85",
            },
            market_pulse_fn=lambda: None,
            commander_chain=commander,
            analyst_chain=analyst,
        )
        cfg = {"configurable": {"thread_id": "phase7_tokens"}}
        app.invoke({"user_goal": "Test token callbacks", "attempt": 1, "active_filters": {}}, config=cfg)
        vals = app.get_state(cfg).values
    finally:
        conn.close()

    usage = vals["llm_usage"]
    assert usage["calls"] == 2
    assert usage["tokens_reported"] is True
    assert usage["total_tokens"] == 180
    assert usage["by_role"]["commander"]["total_tokens"] == 120
    assert usage["by_role"]["analyst"]["total_tokens"] == 60
    report = graph.format_markdown_report(vals)
    assert "tokens=180" in report
    assert "tokens=n/a" not in report

    j = ResearchJournal(tmp_path / "j.db")
    graph.persist_journal_from_state("phase7_tokens", vals, "pending", journal_store=j)
    row = j.list_scan_quality(limit=1)[0]
    assert row["llm_tokens_total"] == 180


def test_scan_quality_migration_adds_llm_columns_on_legacy_db(tmp_path):
    db = tmp_path / "legacy_journal.db"
    with sqlite3.connect(str(db)) as conn:
        conn.execute(
            "CREATE TABLE scan_quality (id INTEGER PRIMARY KEY AUTOINCREMENT, thread_id TEXT NOT NULL, "
            "run_date TEXT NOT NULL, screener TEXT DEFAULT '', regime TEXT DEFAULT 'NEUTRAL')"
        )
        conn.commit()
    j = ResearchJournal(db)
    with j._connect() as conn:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(scan_quality)").fetchall()}
    assert {"llm_calls", "llm_attempts", "llm_retries", "llm_timeouts", "llm_elapsed_ms", "llm_tokens_total"}.issubset(cols)


def test_single_stock_records_llm_usage_and_report(tmp_path):
    import single_stock_research

    class _Assess:
        ticker = "LLMUSAGE"
        entry_verdict = "CONFIRM"
        biggest_risk = ""
        is_value_trap = False
        revisit_trigger = ""

        def model_dump(self):
            return {"ticker": self.ticker, "entry_verdict": self.entry_verdict}

    class _Eval:
        def __init__(self, data):
            self._data = data

        def model_dump(self):
            return dict(self._data)

    class _Batch:
        def __init__(self, evaluations):
            self.evaluations = evaluations

    class _Chain:
        def __init__(self, result):
            self._result = result

        def invoke(self, _msgs):
            return self._result

    def _candles(n=210):
        d = date(2026, 1, 1)
        out = []
        for i in range(n):
            while d.weekday() >= 5:
                d += timedelta(days=1)
            px = 100.0 + i * 0.15
            out.append({"date": d.isoformat(), "open": px, "high": px * 1.01, "low": px * 0.99, "close": px, "volume": 500_000.0})
            d += timedelta(days=1)
        return out

    def _single_snapshot(ticker):
        return {
            "ticker": ticker,
            "url": f"https://trendlyne.com/equity/5/{ticker}/{ticker.lower()}/",
            "stock_name": f"{ticker} Ltd",
            "snapshot_status": "ok",
        }

    def _sections_ok(_url, sec):
        if sec == "financials":
            return {"status": "ok", "summary": "Revenue up 15%", "metrics": {"revenue_yoy_pct": 15.0, "pat_yoy_pct": 20.0}}
        if sec == "shareholding":
            return {"status": "ok", "summary": "Promoter 52%", "latest_pct": {"promoter": 52.0, "fii": 18.0}}
        return {}

    bad_eval = {
        "ticker": "LLMUSAGE",
        "conviction_score": 8,
        "recommended_action": "ALERT_ONLY",
        "bull_points": ["Clean setup [snapshot]"],
        "bear_risks": [],
        "one_line_verdict": "Clean setup",
        "track": "long_term",
    }
    analyst = _Chain(_Batch([_Eval(bad_eval)]))
    critic = _Chain(SimpleNamespace(assessments=[_Assess()]))

    res = single_stock_research.research_single_stock(
        "LLMUSAGE",
        horizon="long_term",
        use_llm=True,
        save_report=False,
        persist_journal=False,
        snapshot_fn=_single_snapshot,
        section_fn=_sections_ok,
        filings_fn=lambda _t: {"announcements": [], "risk_alerts": []},
        upstox_fn=lambda _k: (_candles(), "ok"),
        analyst_chain=analyst,
        critic_chain=critic,
        journal_db=tmp_path / "j.db",
    )
    usage = res.get("llm_usage") or {}
    assert usage["calls"] == 2
    assert usage["by_role"]["analyst"]["calls"] == 1
    assert usage["by_role"]["critic"]["calls"] == 1
    assert "LLM Usage" in res["markdown"]
    assert "tokens=n/a" in res["markdown"]
