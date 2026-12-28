"""Offline tests for Phase A graph.py upgrades."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver

import config
import graph
from tl_tools.core.cache import TTLCache


def test_choose_pass2_screener_does_not_default_to_backup_value(monkeypatch):
    for i, key in enumerate(
        (
            "quality_growth",
            "rel_sector_compounders",
            "self_pe_reset_compounders",
            "ocf_compounders_5y",
            "smart_money",
            "backup_value",
        ),
        start=1,
    ):
        monkeypatch.setitem(config.SCREENERS, key, f"https://t/{i}/")

    avail = [
        "quality_growth",
        "rel_sector_compounders",
        "self_pe_reset_compounders",
        "ocf_compounders_5y",
        "smart_money",
        "backup_value",
    ]
    assert graph.choose_pass2_screener("quality_growth", "Find quality stocks", "NEUTRAL", available=avail) == "rel_sector_compounders"
    assert graph.choose_pass2_screener("quality_growth", "Find quality stocks", "NEUTRAL", available=["quality_growth", "self_pe_reset_compounders", "backup_value"]) == "self_pe_reset_compounders"
    assert graph.choose_pass2_screener("quality_growth", "Find quality stocks", "NEUTRAL", available=["quality_growth", "smart_money", "backup_value"]) == "smart_money"
    assert graph.choose_pass2_screener("quality_growth", "Find quality stocks", "NEUTRAL", available=["quality_growth", "backup_value"]) == "backup_value"


def test_compact_for_analyst_prompt_strips_noise_preserves_evidence():
    raw = {
        "ticker": "TCS",
        "url": "https://trendlyne.com/equity/1/TCS/tcs/",
        "exchange_flag": "NSE",
        "roe_pct": 48.2,
        "debt_to_equity": 0.0,
        "rev_growth_yoy": 0,
        "is_bfsi": False,
        "empty_str": "",
        "null_val": None,
        "empty_list": [],
        "empty_dict": {},
        "char_count": 1234,
        "captured_at": "2026-12-28T10:00:00Z",
        "source_url": "https://trendlyne.com/screener/1/",
        "cache_hit": True,
        "csv_path": "exports/foo.csv",
        "source_screeners": ["quality_growth"],
        "matched_approved_tools": ["my_tool"],
        "nested": {
            "ltp": 4120.5,
            "note": "",
            "drop_me": None,
            "cache_hit": False,
            "list_vals": [1.5, "", None, {}, [], {"keep": 0.0, "csv_path": "x"}],
        },
    }
    cleaned = graph._compact_for_analyst_prompt(raw)
    for noisy in (
        "char_count",
        "captured_at",
        "source_url",
        "cache_hit",
        "csv_path",
        "source_screeners",
        "matched_approved_tools",
        "empty_str",
        "null_val",
        "empty_list",
        "empty_dict",
    ):
        assert noisy not in cleaned
    assert cleaned["ticker"] == "TCS"
    assert cleaned["url"] == "https://trendlyne.com/equity/1/TCS/tcs/"
    assert cleaned["exchange_flag"] == "NSE"
    assert cleaned["roe_pct"] == 48.2
    assert cleaned["debt_to_equity"] == 0.0
    assert cleaned["rev_growth_yoy"] == 0
    assert cleaned["is_bfsi"] is False
    assert cleaned["nested"] == {"ltp": 4120.5, "list_vals": [1.5, {"keep": 0.0}]}

    wrapped = graph.wrap_untrusted_data({"a": 1, "b": "x</untrusted_market_data>y"}, compact=True)
    assert "\n  " not in wrapped
    assert "[escaped_tag]" in wrapped
    inner = wrapped.removeprefix("<untrusted_market_data>\n").removesuffix("\n</untrusted_market_data>")
    assert json.loads(inner) == {"a": 1, "b": "x[escaped_tag]y"}


def test_stock_evaluation_pm_fields_optional_and_report_renders():
    minimal = graph.StockEvaluation(
        ticker="INFY",
        conviction_score=7,
        recommended_action="TRACK_WAIT_FOR_ENTRY",
        one_line_verdict="Quality IT leader awaiting pullback.",
    )
    assert minimal.variant_perception == ""
    assert minimal.catalyst == ""
    assert minimal.model_gap_reason == ""

    rich = graph.StockEvaluation(
        ticker="INFY",
        conviction_score=8,
        recommended_action="PRIORITY_WATCHLIST",
        one_line_verdict="Strong deal pipeline resetting valuation.",
        variant_perception="Street fears margin dip; automation offsets wage hike.",
        catalyst="Q3 FY27 guidance lift in Jan 2027.",
        model_gap_reason="Qualitative deal-win visibility lifts score over trailing quant.",
    )
    state = {
        "user_goal": "Find compounders",
        "attempt": 1,
        "selected_screener": "quality_growth",
        "active_filters": {},
        "filtered_candidates": [{"ticker": "INFY"}],
        "deep_snapshots": [{"ticker": "INFY"}],
        "evaluations": [
            {
                **rich.model_dump(),
                "entry_zone": "1820-1850",
                "invalidation_price": 1760.0,
                "target_price": 2080.0,
                "risk_pct": 4.1,
                "reward_pct": 13.4,
                "risk_reward_ratio": 3.27,
            }
        ],
        "proposed_actions": [],
    }
    md = graph.format_markdown_report(state)
    assert "Target: 2080.0" in md
    assert "Risk%: 4.1" in md
    assert "Reward%: 13.4" in md
    assert "R:R: 3.27" in md
    assert "**Variant**: Street fears margin dip; automation offsets wage hike." in md
    assert "**Catalyst**: Q3 FY27 guidance lift in Jan 2027." in md
    assert "**Model Gap**: Qualitative deal-win visibility lifts score over trailing quant." in md

    md_min = graph.format_markdown_report({**state, "evaluations": [minimal.model_dump()]})
    assert "**Variant**:" not in md_min
    assert "**Catalyst**:" not in md_min
    assert "**Model Gap**:" not in md_min
    assert "Target:" not in md_min


def test_resolve_preferred_track_precedence():
    for sk in ("self_pe_reset_compounders", "ocf_compounders_5y", "rel_sector_compounders", "quality_growth"):
        assert graph._resolve_preferred_track(sk, "auto") == "long_term"
        assert graph._resolve_preferred_track(sk, "long_term") == "long_term"
        assert graph._resolve_preferred_track(sk, "swing_1w") == "swing"
    assert graph._resolve_preferred_track("momentum_breakout", "auto") == "swing"
    assert graph._resolve_preferred_track("momentum_breakout", "long_term") == "long_term"


def test_market_pulse_node_passes_cached_alpha_before_compute_market_regime(tmp_path: Path, monkeypatch):
    cache = TTLCache(db_path=tmp_path / "pulse_cache.db")
    poi_payload = {
        "source": "participants_oi",
        "status": "ok",
        "summary": "FII NetIdx -62,500",
        "net_future_index": {"fii": -62500.0},
    }
    esb_payload = {
        "source": "equi_sector_breadth",
        "status": "ok",
        "summary": "Avg >50D 31.2%",
        "market_avg_gt_sma50_pct": 31.2,
    }
    cache.set("trendlyne_alpha:participants_oi", poi_payload, ttl_sec=3600)
    cache.set("trendlyne_alpha:equi_sector_breadth", esb_payload, ttl_sec=3600)

    captured_calls: list[dict] = []
    real_compute = graph.compute_market_regime

    def _spy_compute(pulse, *, participants_oi=None, equi_sector_breadth=None):
        captured_calls.append(
            {
                "pulse_has_poi": bool(pulse and pulse.get("participants_oi")),
                "pulse_has_esb": bool(pulse and pulse.get("equi_sector_breadth")),
                "participants_oi": participants_oi,
                "equi_sector_breadth": equi_sector_breadth,
            }
        )
        return real_compute(pulse, participants_oi=participants_oi, equi_sector_breadth=equi_sector_breadth)

    def _forbid_live(*_args, **_kwargs):
        raise AssertionError("Live trendlyne_alpha fetch must not run when screener_fn is injected")

    monkeypatch.setattr(graph, "compute_market_regime", _spy_compute)
    monkeypatch.setattr(graph.trendlyne_alpha, "fetch_participants_oi", _forbid_live)
    monkeypatch.setattr(graph.trendlyne_alpha, "fetch_equi_sector_breadth", _forbid_live)

    cp_conn = sqlite3.connect(str(tmp_path / "cp.db"), check_same_thread=False)
    try:
        app = graph.build_graph(
            checkpointer=SqliteSaver(cp_conn),
            cache_store=cache,
            screener_fn=lambda _u, _f, **_kw: [],
            snapshot_fn=lambda t: {"ticker": t, "url": f"https://trendlyne.com/equity/1/{t}/"},
            market_pulse_fn=lambda: {
                "status": "ok",
                "indices": {"NIFTY50": "+1.1%"},
                "breadth": {"advances": 38, "declines": 12, "ratio": 3.1},
                "india_vix": 13.0,
                "fii_dii_net_cr": {"fii": 1500.0, "dii": 400.0},
                "nifty_trend": {"pct_vs_dma50": 3.5, "pct_vs_dma200": 8.2},
            },
            analyst_chain=None,
        )
        cfg = {"configurable": {"thread_id": "t_phase_a_alpha_order"}}
        app.invoke({"user_goal": "Check regime cap", "attempt": 1}, config=cfg)
        vals = app.get_state(cfg).values
        assert len(captured_calls) == 1
        call = captured_calls[0]
        assert call["pulse_has_poi"] is True
        assert call["pulse_has_esb"] is True
        assert call["participants_oi"]["net_future_index"]["fii"] == -62500.0
        assert call["equi_sector_breadth"]["market_avg_gt_sma50_pct"] == 31.2
        assert vals["market_regime"]["stance"] == "NEUTRAL"
        assert any("Caution cap: RISK_ON -> NEUTRAL" in r for r in vals["market_regime"]["reasons"])
        assert vals["market_pulse"]["participants_oi"]["cache_hit"] is True
        assert vals["market_pulse"]["equi_sector_breadth"]["cache_hit"] is True
    finally:
        cp_conn.close()


def test_analyst_node_compacts_prompt_and_preserves_compounder_track(tmp_path: Path, monkeypatch):
    seen_prompts: list[str] = []

    class _Cmd:
        def invoke(self, _msgs):
            return graph.CommanderDecision(
                selected_screener="self_pe_reset_compounders",
                rank_preset="value",
                reasoning="test",
            )

    class _Ana:
        def invoke(self, msgs):
            seen_prompts.append(msgs[1].content)
            return graph.AnalystBatch(
                evaluations=[
                    graph.StockEvaluation(
                        ticker="ABC",
                        conviction_score=6,
                        bull_points=["ROE 22% [screener]"],
                        bear_risks=["Slowing Q2 [snapshot]"],
                        recommended_action="TRACK_WAIT_FOR_ENTRY",
                        one_line_verdict="Compounder below historical PE.",
                        variant_perception="Market ignores margin trough recovery.",
                        catalyst="Q3 volume rebound.",
                    )
                ]
            )

    monkeypatch.setattr(
        graph,
        "classify_quality_and_timing",
        lambda _bundle, _flags: {"quality_grade": "A", "entry_timing": "READY", "track": "swing", "is_bfsi": False},
    )
    cp_conn = sqlite3.connect(str(tmp_path / "cp_ana.db"), check_same_thread=False)
    try:
        app = graph.build_graph(
            checkpointer=SqliteSaver(cp_conn),
            screener_fn=lambda _u, _f, **_kw: [
                {
                    "ticker": "ABC",
                    "stock_name": "ABC Ltd",
                    "ROE Annual %": 22.0,
                    "csv_path": "exports/drop.csv",
                    "source_screeners": ["self_pe_reset_compounders"],
                    "empty_note": "",
                }
            ],
            snapshot_fn=lambda t: {
                "ticker": t,
                "url": f"https://trendlyne.com/equity/1/{t}/",
                "char_count": 999,
                "captured_at": "2026-12-28T00:00:00Z",
                "cache_hit": False,
                "ltp": 500.0,
                "dvm_summary": "D:72",
                "empty_list": [],
            },
            market_pulse_fn=lambda: {"status": "ok", "indices": {"NIFTY50": "+0.2%"}},
            commander_chain=_Cmd(),
            analyst_chain=_Ana(),
        )
        cfg = {"configurable": {"thread_id": "t_phase_a_ana"}}
        app.invoke({"user_goal": "Self PE reset compounders", "horizon": "auto", "attempt": 1}, config=cfg)
        vals = app.get_state(cfg).values
        assert len(seen_prompts) == 1
        prompt = seen_prompts[0]
        for noisy in ("csv_path", "source_screeners", "char_count", "captured_at", "cache_hit", "empty_note", "empty_list"):
            assert noisy not in prompt
        assert "STOCK_ID: ABC" in prompt
        assert "QUANT_PRIOR:" in prompt
        assert "TRACK: long_term" in prompt
        ev = vals["evaluations"][0]
        assert ev["track"] == "long_term"
        assert ev["variant_perception"] == "Market ignores margin trough recovery."
        assert ev["catalyst"] == "Q3 volume rebound."
        assert vals["evidence_bundles"][0]["classification"]["track"] == "long_term"
    finally:
        cp_conn.close()
