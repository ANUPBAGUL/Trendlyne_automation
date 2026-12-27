"""Regression tests for research-discipline gates, compaction priority, scan_quality & TIER_A allowlist."""

from __future__ import annotations

from pathlib import Path

import graph
import tool_promoter
import tools
from tl_tools.core.journal import ResearchJournal
from tl_tools.core.verifier import verify_evaluation


def _base_bundle(ltp: float, *, pct_vs_dma50: float = 0.0) -> dict:
    return {
        "ticker": "TEST",
        "metrics": {"Durability Score": 85, "PE TTM": 15.0},
        "snapshot": {
            "url": "https://trendlyne.com/equity/1/TEST/test-ltd/",
            "upstox_tech": {"ltp": ltp, "pct_vs_dma50": pct_vs_dma50, "atr_14_pct": 2.0, "avg_tv_cr_20d": 15.0},
        },
        "red_flags": [],
    }


def test_verifier_catches_unrealistic_entry_zone_above_ltp():
    # Mirrors real CHENNPETRO live catch: entry_zone 1350-1365 vs LTP 1159.40
    ev = {
        "ticker": "CHENNPETRO",
        "conviction_score": 8,
        "bull_points": ["Durability 85 [screener]"],
        "bear_risks": [],
        "recommended_action": "PRIORITY_WATCHLIST",
        "one_line_verdict": "Strong setup",
        "entry_zone": "1350-1365",
    }
    updated, res = verify_evaluation(ev, _base_bundle(1159.4), {"screener", "snapshot"})
    assert res["passed"] is False
    assert any("Unrealistic entry_zone" in c for c in res["contradictions"])
    assert res["action_downgraded"] is True
    assert updated["recommended_action"] == "VERIFY_GAP"

    # Explicit breakout/reclaim qualifier is allowed
    ev_bo = dict(ev, entry_zone="Reclaim above 1350-1365")
    _, res_bo = verify_evaluation(ev_bo, _base_bundle(1159.4), {"screener", "snapshot"})
    assert not any("Unrealistic entry_zone" in c for c in res_bo["contradictions"])


def test_verifier_flags_trigger_rule_vs_prose_mismatches():
    # Mirrors SKMEGGPROD (volume prose without min_vol_ratio)
    ev_vol = {
        "ticker": "SKMEGGPROD",
        "conviction_score": 6,
        "bull_points": [],
        "bear_risks": [],
        "recommended_action": "TRACK_WAIT_FOR_ENTRY",
        "one_line_verdict": "Wait",
        "revisit_trigger": "Sustain above 225 on higher volumes",
        "trigger_rule": {"kind": "price_above", "value": 225.0, "min_vol_ratio": None},
    }
    _, r1 = verify_evaluation(ev_vol, _base_bundle(225.27), {"screener", "snapshot"})
    assert any("trigger_missing_volume_filter" in w for w in r1["discipline_warnings"])

    # Mirrors LUMAXTECH ('pullback' to 50DMA when +15.5% above 50DMA)
    ev_pb = {
        "ticker": "LUMAXTECH",
        "conviction_score": 7,
        "bull_points": [],
        "bear_risks": [],
        "recommended_action": "TRACK_WAIT_FOR_ENTRY",
        "one_line_verdict": "Wait",
        "revisit_trigger": "Price near 50DMA pullback",
        "trigger_rule": {"kind": "dma_reclaim", "dma": 50},
    }
    _, r2 = verify_evaluation(ev_pb, _base_bundle(2594.8, pct_vs_dma50=15.5), {"screener", "snapshot"})
    assert any("trigger_already_extended" in w for w in r2["discipline_warnings"])

    # Mirrors MONOLITH ('52W high' mapped to manual_fundamental)
    ev_52 = {
        "ticker": "MONOLITH",
        "conviction_score": 6,
        "bull_points": [],
        "bear_risks": [],
        "recommended_action": "TRACK_WAIT_FOR_ENTRY",
        "one_line_verdict": "Wait",
        "revisit_trigger": "Price breaks above 52W high",
        "trigger_rule": {"kind": "manual_fundamental", "note": "52W high"},
    }
    _, r3 = verify_evaluation(ev_52, _base_bundle(1687.75), {"screener", "snapshot"})
    assert any("trigger_should_be_price" in w for w in r3["discipline_warnings"])


def test_snapshot_compaction_drops_headlines_and_dvm_before_technicals():
    snap = {
        "ticker": "INFY",
        "url": "https://trendlyne.com/equity/1/INFY/infy/",
        "dvm_summary": "D" * 900,
        "technicals_summary": "RSI 58.2 | MACD +1.4 | 50DMA 1480",
        "ownership_summary": "Promoter 14.8%",
        "recent_triggers": ["Headline " + "x" * 200 for _ in range(5)],
        "red_flag_filings": [{"category": "RISK", "headline": "SEBI notice"}],
    }
    capped = tools._cap_snapshot_dict(snap, max_chars=900)
    assert capped["recent_triggers"] == []
    assert "RSI 58.2" in capped["technicals_summary"]
    assert capped["red_flag_filings"] == [{"category": "RISK", "headline": "SEBI notice"}]
    assert len(capped["dvm_summary"]) < 900


def test_scan_quality_scorecard_persisted_with_journal(tmp_path: Path):
    j = ResearchJournal(tmp_path / "j.db")
    state_vals = {
        "selected_screener": "quality_growth",
        "market_regime": {"stance": "RISK_OFF", "data_quality": "complete", "missing_signals": []},
        "all_candidates": [{"ticker": "AAA", "Sector": "IT", "LTP": 500.0}],
        "all_snapshots": [{"ticker": "AAA"}],
        "evaluations": [
            {
                "ticker": "AAA",
                "conviction_score": 6,
                "recommended_action": "TRACK_WAIT_FOR_ENTRY",
                "trigger_rule": {"kind": "rsi_above", "value": 30.0},
            }
        ],
        "verification_results": [
            {
                "ticker": "AAA",
                "passed": True,
                "action_downgraded": True,
                "gate_reasons": ["critic_downgrade_to_wait"],
                "discipline_warnings": ["trigger_missing_volume_filter"],
            }
        ],
        "page_loads_used": 12,
        "max_page_loads": 18,
        "llm_fallback_used": False,
        "execution_logs": ["[commander] guardrail overrode"],
    }
    assert graph.persist_journal_from_state("q_test", state_vals, "pending_report_only", journal_store=j) == 1
    rows = j.list_scan_quality(limit=5)
    assert len(rows) == 1
    r = rows[0]
    assert r["thread_id"] == "q_test"
    assert r["ltp_populated_pct"] == 100.0
    assert r["sector_populated_pct"] == 100.0
    assert r["trigger_rule_pct"] == 100.0
    assert r["verifier_flags_count"] == 1
    assert r["critic_downgrades_count"] == 1
    assert r["discipline_warnings_count"] == 1
    assert r["commander_overridden"] == 1


def test_tier_a_strict_import_allowlist_blocks_os_open_and_urllib(tmp_path: Path):
    bad = tmp_path / "bad_tier_a"
    bad.mkdir()
    (bad / "tool.py").write_text(
        "import os\nimport urllib.request\n"
        "def run(rows, top_n=5):\n"
        "    f = open('x')\n"
        "    return {'top': []}\n",
        encoding="utf-8",
    )
    violations = tool_promoter.ast_audit_file(bad / "tool.py", strict_tier_a=True)
    assert any("os" in v for v in violations)
    assert any("urllib.request" in v for v in violations)
    assert any("open()" in v for v in violations)

    good = tmp_path / "good_tier_a"
    good.mkdir()
    (good / "tool.py").write_text(
        "from __future__ import annotations\nfrom typing import Any\nfrom tl_tools.core.rules import check_red_flags\n"
        "def run(rows: list[dict[str, Any]], top_n: int = 5) -> dict[str, Any]:\n"
        "    return {'top': []}\n",
        encoding="utf-8",
    )
    assert tool_promoter.ast_audit_file(good / "tool.py", strict_tier_a=True) == []


def test_market_pulse_dedupes_gift_nifty_and_regime_splits_tape_vs_structural():
    from tl_tools.approved import market_pulse as mp_mod
    from tl_tools.core.rules import compute_market_regime, format_market_context_brief

    body = (
        "NIFTY 50\n25,280\n(-0.96%)\n8\n42\n"
        "Gift Nifty is trading 0.36% higher than NIFTY 50\n"
        "Bondada Engg bags a Rs 5,601 crore order from GFGNL for BharatNet\n"
    )
    parsed = mp_mod.parse_market_pulse_from_text(body)
    assert parsed["gift_nifty_note"] == "Gift Nifty is trading 0.36% higher than NIFTY 50"
    assert all("gift nifty is trading" not in h.lower() for h in parsed["top_headlines"])

    pulse = {
        "status": "ok",
        "captured_at": "2026-12-24T22:31:31",
        "indices": {"NIFTY50": "-0.96%"},
        "breadth": {"advances": 8, "declines": 42, "ratio": 0.19},
        "india_vix": 13.07,
        "fii_dii_net_cr": {"fii": -1855.15, "dii": 2211.2},
        "nifty_trend": {"pct_vs_dma50": 3.18, "pct_vs_dma200": 6.29},
        "sector_rotation": [
            {"sector": "PHARMA", "as_of": "2026-12-23", "ret_1m_pct": 11.88},
            {"sector": "METAL", "as_of": "2026-12-23", "ret_1m_pct": -3.27},
        ],
        "global_macro": {"backdrop": {"stance": "HEADWIND"}},
    }
    reg = compute_market_regime(pulse)
    assert reg["stance"] == "RISK_OFF"
    assert reg["tape_1d"] == "RISK_OFF"
    assert reg["structural_trend"] == "BULLISH"
    assert any("Global macro backdrop: HEADWIND" in r for r in reg["reasons"])

    empty_reg = compute_market_regime(None)
    assert empty_reg["tape_1d"] == "unknown"
    assert empty_reg["structural_trend"] == "unknown"

    brief = format_market_context_brief(pulse, reg)
    assert "tape_1d=RISK_OFF, structural=BULLISH" in brief
    assert "Date Alignment Note: Trendlyne pulse is 2026-12-24; Upstox completed EOD bars are 2026-12-23." in brief
