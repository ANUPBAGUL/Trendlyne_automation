"""Tests for analyst Signal Card prompts, max-2 batching, caching prefix, and examples.json."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

from langgraph.checkpoint.sqlite import SqliteSaver

import config
import graph
from tl_tools.core.journal import ResearchJournal


def _make_candidate(ticker: str, *, stock_name: str | None = None, dur: float = 82.0, val: float = 65.0) -> dict:
    return {
        "ticker": ticker,
        "stock_name": stock_name or f"{ticker} Ltd",
        "Durability Score": dur,
        "Valuation Score": val,
        "Momentum Score": 66.0,
        "ROE Annual %": 22.0,
        "PE TTM": 20.0,
        "Revenue YoY Growth %": 18.0,
        "Net Profit YoY Growth %": 25.0,
        "Sector": "Capital Goods",
        "csv_path": "exports/should_not_appear.csv",
    }


def _make_snapshot(ticker: str, *, ltp: float = 1000.0, cons_upside: float | None = None, prom_chg: float | None = None) -> dict:
    snap: dict = {
        "ticker": ticker,
        "url": f"https://trendlyne.com/equity/1/{ticker}/",
        "ltp": ltp,
        "char_count": 1234,
        "cache_hit": False,
        "dvm_summary": "D:82 V:65 M:66",
        "upstox_tech": {
            "ltp": ltp,
            "pct_vs_dma50": 3.5,
            "pct_vs_dma200": 9.0,
            "rsi_14": 58.0,
            "atr_14_pct": 2.5,
            "swing_low_20d": round(ltp * 0.94, 2),
            "swing_high_20d": round(ltp * 1.12, 2),
            "vol_ratio_20d": 1.3,
            "avg_tv_cr_20d": 15.0,
        },
        "rs_vs_nifty_1m": 4.2,
    }
    if cons_upside is not None:
        snap["consensus_metrics"] = {"rating": "STRONG BUY", "upside_pct": cons_upside, "analyst_count": 12}
    if prom_chg is not None:
        snap["shareholding"] = {"promoter_qoq_change": prom_chg}
    return snap


def _make_eval(ticker: str, score: int = 6, action: str = "TRACK_WAIT_FOR_ENTRY") -> graph.StockEvaluation:
    return graph.StockEvaluation(
        ticker=ticker,
        conviction_score=score,
        bull_points=["Durability 82 [screener]"],
        bear_risks=["Monitor volume [snapshot]"],
        recommended_action=action,
        one_line_verdict=f"{ticker} grounded evaluation.",
    )


class _RecordingAnalystChain:
    def __init__(self, *, fail_batch_indices: set[int] | None = None, tokens_per_call: int = 100):
        self.sys_prompts: list[str] = []
        self.human_prompts: list[str] = []
        self.fail_batch_indices = fail_batch_indices or set()
        self.tokens_per_call = tokens_per_call
        self._call_idx = 0

    def invoke(self, messages, config=None):
        self._call_idx += 1
        idx = self._call_idx
        self.sys_prompts.append(str(messages[0].content))
        human = str(messages[1].content)
        self.human_prompts.append(human)
        if idx in self.fail_batch_indices:
            raise RuntimeError(f"Simulated rate limit on batch {idx}")

        # Extract tickers present in STOCK_ID lines inside the prompt
        tickers = []
        for line in human.splitlines():
            if line.startswith("STOCK_ID:"):
                tk = line.split("STOCK_ID:", 1)[1].split("|", 1)[0].strip()
                tickers.append(tk)

        callbacks = (config or {}).get("callbacks") or []
        resp = SimpleNamespace(
            llm_output={
                "token_usage": {
                    "prompt_tokens": self.tokens_per_call - 25,
                    "completion_tokens": 25,
                    "total_tokens": self.tokens_per_call,
                }
            },
            generations=[],
        )
        for cb in callbacks:
            if hasattr(cb, "on_llm_end"):
                cb.on_llm_end(resp)

        return graph.AnalystBatch(evaluations=[_make_eval(t, score=6) for t in tickers])


def _run_graph_with_candidates(
    tmp_path: Path,
    candidates: list[dict],
    snapshots: dict[str, dict],
    chain: _RecordingAnalystChain,
    *,
    market_events: dict | None = None,
    critic_chain=None,
) -> dict:
    cp_conn = sqlite3.connect(str(tmp_path / "cp.db"), check_same_thread=False)
    try:
        app = graph.build_graph(
            checkpointer=SqliteSaver(cp_conn),
            screener_fn=lambda _u, _f, **_kw: list(candidates),
            snapshot_fn=lambda t: dict(snapshots[t]),
            market_pulse_fn=lambda: {"status": "ok", "indices": {"NIFTY50": "+0.4%"}},
            asm_gsm_fn=lambda cache=None: {"status": "ok", "by_ticker": {"DUMMY": {"stage": "I"}}, "cache_hit": True},
            journal_store=ResearchJournal(db_path=tmp_path / "j.db"),
            analyst_chain=chain,
            critic_chain=critic_chain,
        )
        cfg = {"configurable": {"thread_id": f"t_{tmp_path.name}"}}
        init_state: dict = {
            "user_goal": "Find quality Indian equities",
            "screener_override": "quality_growth",
            "attempt": 1,
            "horizon": "auto",
            "dry_run": True,
        }
        if market_events is not None:
            init_state["market_events"] = market_events
        app.invoke(init_state, config=cfg)
        return app.get_state(cfg).values
    finally:
        cp_conn.close()


def test_analyst_batches_five_finalists_2_2_1_with_identical_sys_prefix(tmp_path: Path):
    tickers = ["AAA", "BBB", "CCC", "DDD", "EEE"]
    candidates = [_make_candidate(t, dur=90.0 - i * 4.0) for i, t in enumerate(tickers)]
    snapshots = {t: _make_snapshot(t, cons_upside=-8.9 if t == "AAA" else 18.0) for t in tickers}
    chain = _RecordingAnalystChain(tokens_per_call=120)

    vals = _run_graph_with_candidates(tmp_path, candidates, snapshots, chain)

    assert len(chain.human_prompts) == 3
    # Identical static system message prefix across every batch for prompt caching
    assert len(set(chain.sys_prompts)) == 1
    assert "QUANT_PRIOR" in chain.sys_prompts[0]

    # Verify batch sizing is 2, 2, 1
    counts = [p.count("STOCK_ID:") for p in chain.human_prompts]
    assert counts == [2, 2, 1]

    # Verify QUANT_PRIOR and CONFLICTS appear inside human_msg before the LLM call
    for p in chain.human_prompts:
        assert "QUANT_PRIOR:" in p
        assert "CONFLICTS:" in p
        assert "<untrusted_market_data>" in p
        assert "csv_path" not in p
        assert "char_count" not in p
    # AAA has STRONG BUY consensus with -8.9% upside -> explicit conflict surfaced in AAA's batch
    aaa_prompt = next(p for p in chain.human_prompts if "STOCK_ID: AAA " in p)
    assert "CONFLICT: STRONG BUY consensus vs non-positive target upside (-8.9%)." in aaa_prompt

    # Usage sums cleanly across all 3 batches (3 calls * 120 = 360 tokens)
    usage = vals["llm_usage"]
    assert usage["calls"] == 3
    assert usage["attempts"] == 3
    assert usage["retries"] == 0
    assert usage["total_tokens"] == 360
    assert usage["prompt_tokens"] == 285
    assert usage["completion_tokens"] == 75
    assert usage["tokens_reported"] is True
    assert usage["by_role"]["analyst"]["calls"] == 3
    assert usage["by_role"]["analyst"]["total_tokens"] == 360

    # All 5 evaluations returned + signal_cards persisted in state
    assert {e["ticker"] for e in vals["evaluations"]} == set(tickers)
    assert set(vals["signal_cards"].keys()) == set(tickers)
    assert vals["llm_fallback_used"] is False


def test_partial_batch_failure_preserves_successful_batches(tmp_path: Path, monkeypatch):
    monkeypatch.setitem(config.LIMITS, "llm_max_retries", 0)
    tickers = ["AAA", "BBB", "CCC", "DDD", "EEE"]
    candidates = [_make_candidate(t, dur=90.0 - i * 4.0) for i, t in enumerate(tickers)]
    snapshots = {t: _make_snapshot(t) for t in tickers}
    chain = _RecordingAnalystChain(fail_batch_indices={2}, tokens_per_call=100)

    vals = _run_graph_with_candidates(tmp_path, candidates, snapshots, chain)

    assert len(chain.human_prompts) == 3
    assert vals["llm_fallback_used"] is False
    by_t = {e["ticker"]: e for e in vals["evaluations"]}
    assert set(by_t.keys()) == set(tickers)

    failed_tickers = {
        line.split("STOCK_ID:", 1)[1].split("|", 1)[0].strip()
        for line in chain.human_prompts[1].splitlines()
        if line.startswith("STOCK_ID:")
    }
    assert len(failed_tickers) == 2
    for tk in tickers:
        if tk in failed_tickers:
            assert "LLM fallback mode" in by_t[tk]["one_line_verdict"]
            assert by_t[tk].get("llm_fallback") is True
        else:
            assert by_t[tk]["one_line_verdict"] == f"{tk} grounded evaluation."
            assert not by_t[tk].get("llm_fallback")

    # 2 successful calls, 3 attempts, 200 reported tokens
    assert vals["llm_usage"]["calls"] == 2
    assert vals["llm_usage"]["attempts"] == 3
    assert vals["llm_usage"]["total_tokens"] == 200
    assert any("deterministic fallback for batch only" in ln for ln in vals["execution_logs"])


def test_critic_receives_signal_card_conflicts_and_bear(tmp_path: Path):
    captured_critic_prompts: list[str] = []

    class _HighScoreAnalyst:
        def invoke(self, _messages, config=None):
            return graph.AnalystBatch(evaluations=[_make_eval("AAA", score=8, action="PRIORITY_WATCHLIST")])

    class _RecordingCritic:
        def invoke(self, messages, config=None):
            captured_critic_prompts.append(str(messages[1].content))
            return graph.CriticBatch(
                assessments=[
                    graph.CriticAssessment(
                        ticker="AAA",
                        biggest_risk="Negative consensus upside vs BUY rating",
                        entry_verdict="DOWNGRADE_TO_WAIT",
                    )
                ]
            )

    vals = _run_graph_with_candidates(
        tmp_path,
        [_make_candidate("AAA")],
        {"AAA": _make_snapshot("AAA", cons_upside=-8.9, prom_chg=-1.2)},
        _HighScoreAnalyst(),
        critic_chain=_RecordingCritic(),
    )
    assert len(captured_critic_prompts) == 1
    cp = captured_critic_prompts[0]
    assert "signal_card_conflicts" in cp
    assert "signal_card_bear" in cp
    assert "quant_prior" in cp
    assert "CONFLICT: STRONG BUY consensus vs non-positive target upside (-8.9%)." in cp
    assert vals["critic_reviews"][0]["entry_verdict"] == "DOWNGRADE_TO_WAIT"


def test_discover_risk_alerts_strict_matching_blocks_substring_collision():
    payload = {
        "risks": [
            {"stock": "Pearl Global Industries Ltd.", "kind": "risk", "headline": "CFO resignation at Pearl Global"},
            {"stock": "Exact Match Corp.", "kind": "risk", "headline": "Auditor resignation at Exact Match"},
            {"ticker": "BYTK", "stock": "Some Other Name", "kind": "risk", "headline": "FDA warning letter"},
        ]
    }
    assert graph._match_discover_risk_alerts("GLOBAL", "Global Education Ltd", payload) == []
    assert graph._match_discover_risk_alerts("GLOBAL", "Global", payload) == []
    hits_exact = graph._match_discover_risk_alerts("EXM", "Exact Match Corp", payload)
    assert len(hits_exact) == 1
    assert "Auditor resignation" in hits_exact[0]["headline"]
    hits_tk = graph._match_discover_risk_alerts("BYTK", "Unrelated Name", payload)
    assert len(hits_tk) == 1
    assert "FDA warning letter" in hits_tk[0]["headline"]
    # Explicit mismatched ticker must never fall through to name match
    assert graph._match_discover_risk_alerts("OTHER", "Some Other Name", payload) == []


def test_examples_json_and_fixture_are_identical_with_four_edge_cases():
    repo_root = Path(__file__).resolve().parents[1]
    main_fp = repo_root / "data" / "examples.json"
    fix_fp = repo_root / "tests" / "fixtures" / "catalogs" / "examples.json"
    main_raw = main_fp.read_text(encoding="utf-8")
    fix_raw = fix_fp.read_text(encoding="utf-8")
    assert main_raw == fix_raw

    items = json.loads(main_raw)
    assert isinstance(items, list)
    assert len(items) == 4
    by_label = {it["label"]: it["evaluation"] for it in items}
    assert set(by_label.keys()) == {"TRACK_WAIT_FOR_ENTRY", "SKIP", "PRIORITY_WATCHLIST", "VERIFY_GAP"}
    assert by_label["TRACK_WAIT_FOR_ENTRY"]["conviction_score"] == 5
    assert "-1.2pp" in " ".join(by_label["TRACK_WAIT_FOR_ENTRY"]["bear_risks"])
    assert "-8.9%" in " ".join(by_label["TRACK_WAIT_FOR_ENTRY"]["bear_risks"])
    assert by_label["SKIP"]["conviction_score"] == 2
    assert "CFO" in " ".join(by_label["SKIP"]["bear_risks"])
    assert by_label["PRIORITY_WATCHLIST"]["conviction_score"] == 8
    assert "2.6" in " ".join(by_label["PRIORITY_WATCHLIST"]["bull_points"])
    assert by_label["VERIFY_GAP"]["conviction_score"] == 4
    assert "CORP_ACTION_SUSPECT" in " ".join(by_label["VERIFY_GAP"]["bear_risks"])
    assert "zero target" in by_label["VERIFY_GAP"]["one_line_verdict"].lower()


def test_discover_risk_alert_does_not_leak_substring_into_signal_card(tmp_path: Path):
    candidates = [_make_candidate("GLOBAL", stock_name="Global Education Ltd")]
    snapshots = {"GLOBAL": _make_snapshot("GLOBAL")}
    chain = _RecordingAnalystChain()
    vals = _run_graph_with_candidates(
        tmp_path,
        candidates,
        snapshots,
        chain,
        market_events={
            "discover_alerts": {
                "risks": [
                    {
                        "stock": "Pearl Global Industries Ltd.",
                        "kind": "risk",
                        "headline": "Resignation of Chief Financial Officer at Pearl Global",
                    }
                ]
            }
        },
    )
    assert vals["evidence_bundles"][0]["discover_risk_alerts"] == []
    assert "Pearl Global" not in chain.human_prompts[0]
    assert "CFO" not in chain.human_prompts[0]
