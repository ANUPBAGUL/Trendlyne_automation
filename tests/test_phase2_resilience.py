"""Phase 2 regression tests: finalist enrichment, honest sources and outage gates."""

from __future__ import annotations

import contextlib
from types import SimpleNamespace

import graph
import tools
from tl_tools.approved import nse_announcements, stock_section, upstox_data
from tl_tools.core import verifier
from tl_tools.core.cache import TTLCache
from tl_tools.core.rules import check_red_flags

SNAP_URL = "https://trendlyne.com/equity/123/TEST/test-ltd/"


class _FakeCritic:
    def __init__(self, verdict: str = "CONFIRM", raise_error: Exception | None = None):
        self.verdict = verdict
        self.raise_error = raise_error

    def invoke(self, _messages):
        if self.raise_error is not None:
            raise self.raise_error
        return graph.CriticBatch(
            assessments=[
                graph.CriticAssessment(
                    ticker="TEST",
                    biggest_risk="Watch execution",
                    entry_verdict=self.verdict,
                    is_value_trap=False,
                )
            ]
        )


def _critic_node(critic_chain):
    app = graph.build_graph(
        screener_fn=lambda *_a, **_kw: [],
        snapshot_fn=lambda t: {},
        commander_chain=type("C", (), {"invoke": lambda _s, _m: None})(),
        analyst_chain=None,
        critic_chain=critic_chain,
        market_pulse_fn=lambda: None,
    )
    return app.nodes["critic"].bound.func


def _critic_state(
    *,
    executed_sources: list[str] | None = None,
    action: str = "PRIORITY_WATCHLIST",
    score: int = 8,
    bull_points: list[str] | None = None,
) -> dict:
    snap = {
        "ticker": "TEST",
        "url": SNAP_URL,
        "snapshot_status": "ok",
        "dvm_summary": "Durability Score: 82/100",
        "technicals_summary": "Day RSI: 55.0 | Day MACD: 1.0",
    }
    bundle = {
        "ticker": "TEST",
        "metrics": {"Durability Score": 82, "Valuation Score": 70, "PE TTM": 20.0},
        "snapshot": snap,
        "financials": {},
        "shareholding": {},
        "surveillance": None,
        "surveillance_status": "ok",
        "upcoming_events": [],
        "sector_rotation": [],
        "book_context": {},
        "red_flags": [],
        "classification": {"quality_grade": "A", "entry_timing": "READY", "track": "long_term"},
    }
    return {
        "attempt": 1,
        "auth_paused": False,
        "llm_fallback_used": False,
        "executed_sources": executed_sources or ["screener", "snapshot"],
        "deep_snapshots": [snap],
        "raw_evaluations": [
            {
                "ticker": "TEST",
                "conviction_score": score,
                "recommended_action": action,
                "track": "long_term",
                "bull_points": bull_points or ["Durability 82 [screener]"],
                "bear_risks": [],
                "one_line_verdict": "Clean setup.",
            }
        ],
        "evidence_bundles": [bundle],
        "execution_logs": [],
        "data_gaps": [],
    }


def test_shareholding_parser_extracts_qoq_changes_and_feeds_red_flags():
    sh_text = (
        "Promoter: 13.9\nFII: 27.4\nPublic: 15.6\n"
        "FII/Fpi have decreased holdings from 28.00% to 27.40% in Dec 2026 qtr.\n"
        "Mutual Funds have decreased holdings from 23.50% to 22.96% in Dec 2026 qtr.\n"
        "Promoters have increased holdings from 13.82% to 13.90% in Dec 2026 qtr.\n"
    )
    parsed = stock_section.parse_shareholding_text(sh_text)
    assert parsed["status"] == "ok"
    assert parsed["qoq_change_pct"]["fii"] == -0.6
    assert parsed["qoq_change_pct"]["mf"] == -0.54
    assert parsed["qoq_change_pct"]["promoter"] == 0.08

    metrics = stock_section.shareholding_to_metrics(parsed)
    assert metrics["fii_pct"] == 27.4
    assert metrics["fii_qoq_change"] == -0.6
    assert metrics["mf_qoq_change"] == -0.54
    assert metrics["promoter_qoq_change"] == 0.08

    flags = check_red_flags(
        {
            "metrics": {"Stock": "TEST"},
            "snapshot": {"url": SNAP_URL, "snapshot_status": "ok"},
            "shareholding": metrics,
        }
    )
    assert "INSTITUTIONAL_EXIT" in {f["code"] for f in flags}


def test_annual_profit_growth_preferred_over_quarterly_alias():
    both = {
        "Stock": "TEST",
        "Net Profit Annual YoY Growth %": 25.0,
        "PAT YoY Gr Qtr%": -30.0,
        "Rev Growth Ann YoY %": 10.0,
    }
    codes = {f["code"] for f in check_red_flags({"metrics": both, "snapshot": {"url": SNAP_URL, "snapshot_status": "ok"}})}
    assert "SHARP_PROFIT_DROP" not in codes

    only_qtr = {"Stock": "TEST", "PAT YoY Gr Qtr%": -30.0}
    assert "SHARP_PROFIT_DROP" in {
        f["code"] for f in check_red_flags({"metrics": only_qtr, "snapshot": {"url": SNAP_URL, "snapshot_status": "ok"}})
    }

    ev = {
        "ticker": "TEST",
        "conviction_score": 8,
        "recommended_action": "PRIORITY_WATCHLIST",
        "bull_points": [],
        "bear_risks": [],
        "one_line_verdict": "Strong profit growth.",
    }
    _, res = verifier.verify_evaluation(
        ev,
        {"metrics": both, "snapshot": {"url": SNAP_URL, "snapshot_status": "ok"}, "surveillance_status": "ok", "red_flags": []},
        executed_sources={"screener", "snapshot"},
    )
    assert not any("profit" in c.lower() for c in res["contradictions"])


def test_shareholding_parser_handles_plural_fiis_and_mfs():
    parsed = stock_section.parse_shareholding_text(
        "FIIs have decreased holdings from 28.00% to 27.20% in Dec 2026 qtr.\n"
        "MFs have decreased holdings from 23.50% to 22.80% in Dec 2026 qtr.\n"
    )
    assert parsed["qoq_change_pct"]["fii"] == -0.8
    assert parsed["qoq_change_pct"]["mf"] == -0.7


def test_single_stock_sources_exclude_unavailable_sections(tmp_path):
    res = __import__("single_stock_research").research_single_stock(
        "TESTCO",
        horizon="long_term",
        use_llm=False,
        save_report=False,
        persist_journal=False,
        snapshot_fn=lambda t: {"ticker": t, "url": "https://trendlyne.com/equity/5/TESTCO/testco/"},
        section_fn=lambda _u, _sec: {"status": "empty", "summary": ""},
        filings_fn=lambda _t: {"announcements": [], "risk_alerts": []},
        upstox_fn=lambda _k: ([], "error"),
        upcoming_events_fn=lambda _t: [],
        sector_rotation_fn=lambda: [],
        journal_db=tmp_path / "single_src.db",
    )
    assert "stock_section" not in res["sources"]
    assert "financials" not in res["sources"]
    assert "shareholding" not in res["sources"]
    assert any("unavailable" in w for w in res["warnings"])


def test_finalist_section_plan_and_apply_mapping():
    snaps = [
        {"ticker": "ONE", "url": "https://trendlyne.com/equity/1/ONE/one/", "swing_signal": "CONSOLIDATION"},
        {"ticker": "TWO", "url": "https://trendlyne.com/equity/2/TWO/two/", "swing_signal": "WAIT"},
        {"ticker": "THREE", "url": "https://trendlyne.com/equity/3/THREE/three/"},
    ]
    plans = graph._plan_finalist_sections("quality_growth", snaps)
    assert [p[0] for p in plans] == [0, 1]
    for idx, snap, secs in plans:
        assert secs[:2] == ["financials", "shareholding"]
        assert "consensus" in secs and "delivery" in secs
    assert 2 not in [p[0] for p in plans]

    snap = {"ticker": "TEST", "url": SNAP_URL, "snapshot_status": "ok"}
    fin_data = {
        "section": "financials",
        "status": "ok",
        "summary": "Quarterly Revenue growth 8.3% YoY",
        "metrics": {
            "revenue_yoy_pct": 8.3,
            "pat_yoy_pct": 14.2,
            "annual_revenue_yoy_pct": 12.0,
            "annual_pat_yoy_pct": 15.0,
        },
    }
    snap, applied = graph._apply_section_data_to_snapshot(snap, "financials", fin_data)
    assert applied is True
    assert snap["financials_yoy"]["revenue_yoy_pct"] == 8.3
    assert snap["financials_yoy"]["annual_pat_yoy_pct"] == 15.0
    assert "Quarterly Revenue" in snap["financials_summary"]

    sh_data = stock_section.parse_shareholding_text(
        "FII: 27.4\nMutual Funds have decreased holdings from 23.50% to 22.96% in Dec 2026 qtr.\n"
    )
    snap, applied = graph._apply_section_data_to_snapshot(snap, "shareholding", sh_data)
    assert applied is True
    assert snap["shareholding"]["fii_pct"] == 27.4
    assert snap["shareholding"]["mf_qoq_change"] == -0.54
    assert "ownership_trend" in snap


def test_empty_snapshot_parse_is_flagged_and_blocks_action():
    snap = tools.extract_snapshot_from_text("TEST", SNAP_URL, "Home\nAbout\nContact\nSign in")
    assert snap["snapshot_status"] == "empty"
    flags = check_red_flags({"metrics": {"Stock": "TEST"}, "snapshot": snap})
    by_code = {f["code"]: f["severity"] for f in flags}
    assert by_code.get("SNAPSHOT_PARSE_EMPTY") == "critical"

    ev = {
        "ticker": "TEST",
        "conviction_score": 8,
        "recommended_action": "PRIORITY_WATCHLIST",
        "bull_points": [],
        "bear_risks": [],
        "one_line_verdict": "Clean setup.",
    }
    updated, res = verifier.verify_evaluation(
        ev,
        {
            "metrics": {"Stock": "TEST"},
            "snapshot": snap,
            "surveillance": None,
            "surveillance_status": "ok",
            "red_flags": flags,
        },
        executed_sources={"screener", "snapshot"},
    )
    assert res["missing_verified_snapshot"] is True
    assert "snapshot_parse_empty" in res["gate_reasons"]
    assert res["action_downgraded"] is True
    assert updated["recommended_action"] == "VERIFY_GAP"
    assert updated.get("verifier_downgraded") is True
    assert updated["size_tier"] == "NONE"

    # Real content remains parseable.
    good = tools.extract_snapshot_from_text(
        "TEST",
        SNAP_URL,
        "Durability Score: 82/100\nDay RSI: 55.0\nPromoter: 52.0\n",
    )
    assert good["snapshot_status"] == "ok"


def test_unfetched_filings_source_tag_is_rejected():
    critic_fn = _critic_node(_FakeCritic())
    state = _critic_state(
        executed_sources=["screener", "snapshot"],
        bull_points=["Order win noted [filings]"],
    )
    out = critic_fn(state)
    res = out["verification_results"][0]
    assert "filings" in res["invalid_sources"]
    assert res["action_downgraded"] is True

    # If filings really executed, the same tag is accepted.
    state_ok = _critic_state(
        executed_sources=["screener", "snapshot", "filings"],
        bull_points=["Order win noted [filings]"],
    )
    out_ok = critic_fn(state_ok)
    assert "filings" not in out_ok["verification_results"][0]["invalid_sources"]


def test_critic_outage_adds_data_gap_and_blocks_action():
    critic_fn = _critic_node(_FakeCritic(raise_error=RuntimeError("critic timeout")))
    out = critic_fn(_critic_state())
    assert any("Critic" in g for g in out["data_gaps"])
    res = out["verification_results"][0]
    assert "critic_unavailable" in res["gate_reasons"]
    assert res["action_downgraded"] is True
    assert res["final_action"] == "VERIFY_GAP"
    assert out["evaluations"][0]["recommended_action"] == "VERIFY_GAP"
    assert out["proposed_actions"] == []

    # Missing production critic chain (no injected analyst chain) is also fail-closed.
    critic_fn_none = _critic_node(None)
    monkeypatch = __import__("pytest").MonkeyPatch()
    try:
        monkeypatch.setattr(graph, "_get_critic_chain", lambda: None)
        out_none = critic_fn_none(_critic_state())
    finally:
        monkeypatch.undo()
    assert any("Critic" in g for g in out_none["data_gaps"])
    assert "critic_unavailable" in out_none["verification_results"][0]["gate_reasons"]
    assert out_none["proposed_actions"] == []

    # Critic chain construction failure is also captured as a data gap, not a crash.
    monkeypatch = __import__("pytest").MonkeyPatch()
    try:
        def _boom():
            raise RuntimeError("bad api key config")

        monkeypatch.setattr(graph, "_get_critic_chain", _boom)
        out_init = critic_fn_none(_critic_state())
    finally:
        monkeypatch.undo()
    assert any("initialization failed" in g for g in out_init["data_gaps"])
    assert "critic_unavailable" in out_init["verification_results"][0]["gate_reasons"]
    assert out_init["proposed_actions"] == []


class _WrongTickerCritic:
    def __init__(self, assessments=None):
        self.assessments = assessments or []

    def invoke(self, _messages):
        return graph.CriticBatch(assessments=self.assessments)


def test_critic_missing_or_empty_assessment_blocks_action():
    wrong = _WrongTickerCritic(
        [graph.CriticAssessment(ticker="OTHER", biggest_risk="n/a", entry_verdict="CONFIRM", is_value_trap=False)]
    )
    out = _critic_node(wrong)(_critic_state())
    assert any("Critic review missing" in g for g in out["data_gaps"])
    res = out["verification_results"][0]
    assert "critic_unavailable" in res["gate_reasons"]
    assert res["action_downgraded"] is True
    assert out["evaluations"][0]["recommended_action"] == "VERIFY_GAP"
    assert out["proposed_actions"] == []

    out_empty = _critic_node(_WrongTickerCritic([]))(_critic_state())
    assert any("Critic review missing" in g for g in out_empty["data_gaps"])
    assert "critic_unavailable" in out_empty["verification_results"][0]["gate_reasons"]
    assert out_empty["proposed_actions"] == []


def test_researcher_section_enrichment_obeys_page_budget(tmp_path, monkeypatch):
    app = graph.build_graph(
        screener_fn=lambda *_a, **_kw: [],
        snapshot_fn=None,
        market_pulse_fn=lambda: None,
        cache_store=TTLCache(db_path=tmp_path / "cache.db"),
    )
    researcher_fn = app.nodes["researcher"].bound.func
    section_calls: list[tuple[str, str]] = []

    @contextlib.contextmanager
    def fake_open():
        yield SimpleNamespace()

    def fake_snapshot(_page, ticker, stock_name=None):
        idx = 1 if ticker == "AAA" else 2
        return {
            "ticker": ticker,
            "url": f"https://trendlyne.com/equity/{idx}/{ticker}/{ticker.lower()}-ltd/",
            "snapshot_status": "ok",
            "dvm_summary": "Durability Score: 80/100",
            "technicals_summary": "Day RSI: 55.0",
        }

    def fake_section(url, sec, cache=None):
        section_calls.append((url, sec))
        return {
            "section": sec,
            "status": "ok",
            "summary": f"{sec} summary",
            "metrics": {"revenue_yoy_pct": 8.3} if sec == "financials" else {},
            "cache_hit": False,
        }

    monkeypatch.setattr(tools, "open_trendlyne_page", fake_open)
    monkeypatch.setattr(tools, "_capture_snapshot_on_page", fake_snapshot)
    monkeypatch.setattr(upstox_data, "get_upstox_token", lambda: "")
    monkeypatch.setattr(
        nse_announcements,
        "fetch_stock_announcements",
        lambda *_a, **_kw: {"status": "unavailable", "filings": [], "summary": ""},
    )
    monkeypatch.setattr(stock_section, "fetch_stock_section", fake_section)

    state = {
        "filtered_candidates": [
            {"ticker": "AAA", "stock_name": "AAA Ltd"},
            {"ticker": "BBB", "stock_name": "BBB Ltd"},
        ],
        "executed_sources": [],
        "execution_logs": [],
        "data_gaps": [],
        "deep_snapshots": [],
        "market_events": {},
        "attempt": 1,
        "allow_retry": False,
        "page_loads_used": 0,
        "max_page_loads": 4,
    }
    out = researcher_fn(state)
    assert [s for _, s in section_calls] == ["financials", "financials"]
    assert out["page_loads_used"] == 4
    assert len(out["deep_snapshots"]) == 2
    assert out["deep_snapshots"][0]["financials_yoy"]["revenue_yoy_pct"] == 8.3
    assert out["executed_sources"].count("financials") == 1


def test_asm_connector_http_failure_and_page_budget_fail_closed(tmp_path):
    def build(asm_fn):
        return graph.build_graph(
            screener_fn=lambda *_a, **_kw: [],
            market_pulse_fn=lambda: {
                "status": "ok",
                "cache_hit": False,
                "indices": {"NIFTY50": "+0.1%"},
                "breadth": {"advances": 25, "declines": 25, "ratio": 1.0},
                "nifty_trend": {"pct_vs_dma50": -0.5, "pct_vs_dma200": 2.0},
            },
            asm_gsm_fn=asm_fn,
            cache_store=TTLCache(db_path=tmp_path / "asm_cache.db"),
        )

    def failing_asm(**_kw):
        raise RuntimeError("http_500")

    app = build(failing_asm)
    node = app.nodes["market_pulse"].bound.func
    out = node({"execution_logs": [], "data_gaps": [], "page_loads_used": 0, "max_page_loads": 18})
    assert out["asm_gsm_data"]["status"] == "unavailable"
    assert out["asm_gsm_data"]["reason"] == "RuntimeError"
    assert any("ASM/GSM surveillance unavailable: RuntimeError" in g for g in out["data_gaps"])
    assert any("UNAVAILABLE" in ln for ln in out["execution_logs"])

    calls: list[dict] = []
    app2 = build(lambda **kw: calls.append(kw) or {"status": "ok", "by_ticker": {"AAA": {}}})
    node2 = app2.nodes["market_pulse"].bound.func
    out2 = node2(
        {"execution_logs": [], "data_gaps": [], "page_loads_used": 0, "max_page_loads": 1}
    )
    assert calls == []
    assert out2["asm_gsm_data"]["reason"] == "page_budget"
    assert any("ASM/GSM surveillance unavailable: page budget" in g for g in out2["data_gaps"])


def test_upstox_fetch_error_reports_type_without_leaking_token(monkeypatch):
    def failing_get(*_args, **_kwargs):
        raise RuntimeError("network down")

    candles, status = upstox_data.fetch_daily_candles(
        "NSE_EQ|INE009A01021", token="TOP_SECRET_TOKEN", http_get=failing_get
    )
    assert candles == []
    assert status.startswith("error")
    assert "RuntimeError" in status
    assert "TOP_SECRET_TOKEN" not in status
