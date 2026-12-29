"""Offline tests for Phase 4 pure flow inference & thesis sell-state machine."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from tl_tools.core import flows, thesis_tracker
from tl_tools.core.pit import PITStore
from tl_tools.core.thesis_tracker import (
    chain_linked_return_pct,
    compute_position_pnl,
    evaluate_thesis_state,
)


NOW = datetime(2026, 12, 29, 16, 0, 0)


def _thesis(**over):
    t = {
        "thesis_id": "TH-AAA111",
        "ticker": "AAA",
        "status": "ON_TRACK",
        "horizon": "long_term",
        "entry_ltp": 100.0,
        "quant_score": 70.0,
        "knowledge_time": "2026-11-01T10:00:00",
        "valid_time": "2026-11-01",
        "scenarios": [
            {"name": "bear", "probability": 25, "target": 90.0},
            {"name": "base", "probability": 50, "target": 120.0},
            {"name": "bull", "probability": 25, "target": 135.0},
        ],
        "kpis": [
            {"key": "pat_growth", "description": "PAT growth", "target": ">=12%", "status": "PENDING"}
        ],
        "invalidation": [],
        "exit_rules": [
            {"rule_key": "hard_stop", "kind": "price_below", "level": 90.0, "tranche_pct": 100.0, "note": "Stop"},
            {"rule_key": "plan_tp1", "kind": "take_profit", "level": 115.0, "tranche_pct": 33.33, "note": "TP1"},
            {"rule_key": "plan_tp2", "kind": "take_profit", "level": 130.0, "tranche_pct": 33.33, "note": "TP2"},
        ],
    }
    t.update(over)
    return t


def _position(**over):
    p = {
        "ticker": "AAA",
        "thesis_id": "TH-AAA111",
        "thesis_status": "ON_TRACK",
        "thesis_status_pending": "",
        "thesis_status_streak": 0,
        "thesis_last_eval_date": "2026-12-28",
        "avg_cost": 100.0,
        "qty": 10.0,
        "user_entry_date": "2026-11-01",
        "thesis_flags": [],
    }
    p.update(over)
    return p


def _evidence(**over):
    e = {
        "as_of": "2026-12-29",
        "close": 106.0,
        "ltp": 106.0,
        "dma_50": 102.0,
        "dma_200": 95.0,
        "rsi_14": 58.0,
        "atr_pct": 2.5,
        "peak_since_entry": 110.0,
        "return_since_entry_pct": 6.0,
        "fundamentals_as_of": "2026-12-15",
        "flow_state": "NEUTRAL",
        "kpi_observations": [],
        "catalyst_events": [],
        "sector_headwind": False,
        "sector_crowding": False,
        "rotation_candidates": [],
        "executed_rule_keys": [],
    }
    e.update(over)
    return e


def test_flow_accumulation_distribution_unknown_and_as_of(tmp_path: Path):
    pit = PITStore(tmp_path / "pit.db")
    # Two shareholding snapshots: FII/MF/promoter up, pledge down
    pit.record_snapshot("AAA", "shareholding", {"fii_qoq_change": 0.9, "mf_qoq_change": 0.5, "promoter_qoq_change": 0.4, "promoter_pledge_pct": 0.0}, valid_time="2026-12-20", knowledge_time="2026-12-20T10:00:00")
    pit.record_snapshot("AAA", "delivery", {"delivery_pct": 62.0}, valid_time="2026-12-20", knowledge_time="2026-12-20T10:00:00")
    pit.record_snapshot("AAA", "delivery", {"delivery_pct": 54.0}, valid_time="2026-11-20", knowledge_time="2026-11-20T10:00:00")
    snap = flows.flow_snapshot_from_history(pit, "AAA", as_of="2026-12-29T00:00:00")
    assert snap["state"] == "ACCUMULATION"
    assert snap["score"] > 0.25
    assert snap["data_status"] in ("OK", "PARTIAL")
    assert "insider_net_buy" in snap["missing"]
    assert snap["signals"] and any(s["key"] == "fii_holding_change" for s in snap["signals"])
    # as_of before snapshots => no look-ahead
    early = flows.flow_snapshot_from_history(pit, "AAA", as_of="2026-11-30T00:00:00")
    assert early["state"] == "UNKNOWN"
    assert early["score"] is None

    pit.record_snapshot("BBB", "shareholding", {"fii_qoq_change": -0.9, "mf_qoq_change": -0.5, "promoter_qoq_change": -0.4}, valid_time="2026-12-20", knowledge_time="2026-12-20T10:00:00")
    snap_b = flows.flow_snapshot_from_history(pit, "BBB", as_of="2026-12-29T00:00:00")
    assert snap_b["state"] == "DISTRIBUTION"
    assert snap_b["score"] < -0.25

    assert flows.flow_snapshot_from_history(None, "AAA", as_of="2026-12-29T00:00:00")["state"] == "UNKNOWN"
    assert flows.flow_snapshot_from_history(pit, "ZZZ", as_of="2026-12-29T00:00:00")["state"] == "UNKNOWN"

    stale = flows.flow_snapshot_from_history(
        pit, "AAA", as_of="2027-06-29T00:00:00", lookback_days=30, max_snapshot_age_days=45
    )
    assert stale["state"] == "UNKNOWN"


def test_flow_lookback_and_same_day_as_of(tmp_path: Path):
    pit = PITStore(tmp_path / "pit.db")
    pit.record_snapshot("SAME", "shareholding", {"fii_qoq_change": 0.9, "mf_qoq_change": 0.5}, valid_time="2026-12-29", knowledge_time="2026-12-29T09:00:00")
    same = flows.flow_snapshot_from_history(pit, "SAME", as_of="2026-12-29")
    assert same["state"] == "ACCUMULATION"
    # Snapshot older than lookback window is excluded even if within max age
    pit.record_snapshot("OLD", "shareholding", {"fii_qoq_change": 0.9, "mf_qoq_change": 0.5}, valid_time="2026-11-01", knowledge_time="2026-11-01T09:00:00")
    old = flows.flow_snapshot_from_history(pit, "OLD", as_of="2026-12-29", lookback_days=30)
    assert old["state"] == "UNKNOWN"


def test_market_flow_helper_and_brief():
    ctx = {
        "market_pulse": {
            "fii_dii_net_cr": {"fii": 1500.0, "dii": 300.0},
            "breadth": {"advances": 38, "declines": 12, "ratio": 3.1},
            "nifty_trend": {"pct_vs_dma50": 2.0},
            "equi_sector_breadth": {"market_avg_gt_sma50_pct": 62.0},
        }
    }
    snap = flows.market_flow_snapshot_from_context(ctx)
    assert snap["state"] == "ACCUMULATION"
    assert snap["ticker"] == "__MARKET__"
    weak = flows.market_flow_snapshot_from_context(
        {"fii_dii_net_cr": {"fii": -1200.0, "dii": -200.0}, "breadth": {"ratio": 0.6}, "nifty_trend": {"pct_vs_dma50": -1.5}}
    )
    assert weak["state"] == "DISTRIBUTION"
    unknown = flows.market_flow_snapshot_from_context({"breadth": {"ratio": 1.0}})
    assert unknown["state"] == "UNKNOWN"
    assert "Flow:" in flows.format_flow_brief(snap)
    assert flows.format_flow_brief(None) == "Flow: UNKNOWN (no data)"


def test_precommitted_tp1_trim_and_consumed_rule():
    res = evaluate_thesis_state(_thesis(), _position(), _evidence(close=116.0, ltp=116.0), now_ist=NOW)
    assert res["status"] == "TRIM"
    assert res["transitioned"] is True and res["hard"] is True
    top = res["primary_action"]
    assert top["action"] == "TRIM"
    assert top["rule_key"] == "plan_tp1"
    assert top["tranche_pct"] == pytest.approx(33.33)
    assert "TP1_REACHED" in res["flags"]
    assert any(a["action"] == "TRIM" for a in res["suggested_actions"])
    # Already executed TP1 -> no repeat trim; next bar > be maybe no action
    consumed = evaluate_thesis_state(
        _thesis(), _position(thesis_status="ON_TRACK"), _evidence(close=116.0, executed_rule_keys=["plan_tp1"]), now_ist=NOW
    )
    assert not any(a.get("rule_key") == "plan_tp1" for a in consumed["suggested_actions"])
    # After TP1, close <= entry triggers break-even stop exit
    be = evaluate_thesis_state(
        _thesis(), _position(thesis_status="ON_TRACK"), _evidence(close=100.0, executed_rule_keys=["plan_tp1"], peak_since_entry=118.0), now_ist=NOW
    )
    assert be["status"] in ("EXIT", "TRIM")
    assert any(h["rule_key"] == "plan_stop_to_be" for h in be["rule_hits"])


def test_invalidation_price_hard_exit_and_corp_action_guard_downgrade():
    thesis = _thesis(
        invalidation=[{"condition": "Close below 95", "kind": "price_below", "level": 95.0, "severity": "HARD", "note": ""}],
        exit_rules=[],
    )
    res = evaluate_thesis_state(thesis, _position(), _evidence(close=94.0, ltp=94.0), now_ist=NOW)
    assert res["status"] == "EXIT"
    assert res["hard"] is True
    assert res["primary_action"]["action"] == "EXIT"
    assert res["primary_action"]["tranche_pct"] == 100.0
    assert res["primary_action"]["rule_key"] == "invalidation_price_below"

    guarded = evaluate_thesis_state(
        thesis,
        _position(data_status="OK"),
        _evidence(close=94.0, ltp=94.0, corp_action_suspect=True),
        now_ist=NOW,
        corp_action_ctx={
            "status": "VERIFIED",
            "type": "SPLIT",
            "ratio": "1:2",
            "ex_date": "2026-12-29",
            "adjusted": False,
            "source": "nse_corporate_actions",
        },
    )
    assert guarded["status"] == "WATCH"
    assert guarded["data_status"] == "CORP_ACTION_ADJUST_NEEDED"
    assert "CORP_ACTION_ADJUST_NEEDED" in guarded["flags"]
    assert not any(a["action"] == "EXIT" for a in guarded["suggested_actions"])
    assert any(a["action"] == "REVIEW" for a in guarded["suggested_actions"])
    blocked = [h for h in guarded["rule_hits"] if h.get("blocked_by_corp_action")]
    assert blocked and blocked[0]["price_based"] is True
    assert any(h["rule_key"] == "corp_action_guard" for h in guarded["rule_hits"])


def test_hard_event_vs_unverified_event_and_kpi_misses():
    hard_ev = [{"event_id": "E1", "event_type": "guidance", "polarity": "negative", "severity": "high", "verified": True, "source_reliability": 0.95, "title": "Guidance cut; CFO resignation"}]
    res = evaluate_thesis_state(_thesis(), _position(), _evidence(), events=hard_ev, now_ist=NOW)
    assert res["status"] == "THESIS_BROKEN"
    assert res["hard"] is True
    assert res["primary_action"]["action"] == "EXIT"
    assert res["primary_action"]["rule_key"] == "event_hard_contradiction"

    unverified = [{**hard_ev[0], "verified": False, "source_reliability": 0.4}]
    res_u = evaluate_thesis_state(
        _thesis(),
        _position(thesis_status_pending="WATCH", thesis_status_streak=1, thesis_last_eval_date="2026-12-28"),
        _evidence(),
        events=unverified,
        now_ist=NOW,
    )
    assert res_u["status"] == "WATCH"
    assert any("EVENT_UNVERIFIED" in f for f in res_u["flags"])

    soft_kpi = evaluate_thesis_state(
        _thesis(),
        _position(thesis_status_pending="WATCH", thesis_status_streak=1, thesis_last_eval_date="2026-12-28"),
        _evidence(kpi_observations=[{"key": "pat_growth", "value": 8.0, "met": False, "verified": True, "hard": False, "source_reliability": 0.9, "event_id": "E2"}]),
        now_ist=NOW,
    )
    assert soft_kpi["status"] == "WATCH"
    assert soft_kpi["kpi_updates"] and soft_kpi["kpi_updates"][0]["to"] == "MISSED"
    hard_kpi = evaluate_thesis_state(
        _thesis(), _position(),
        _evidence(kpi_observations=[{"key": "pat_growth", "value": 2.0, "met": False, "verified": True, "hard": True, "source_reliability": 0.9, "event_id": "E3"}]),
        now_ist=NOW,
    )
    assert hard_kpi["status"] == "THESIS_BROKEN"
    # Unparseable target with no explicit met => UNKNOWN, no miss
    unk = evaluate_thesis_state(
        _thesis(kpis=[{"key": "mystery", "description": "qual", "target": "improve", "status": "PENDING"}]),
        _position(), _evidence(kpi_observations=[{"key": "mystery", "value": "x", "verified": True}]), now_ist=NOW,
    )
    assert unk["status"] == "ON_TRACK"
    assert not any(u["to"] == "MISSED" for u in unk["kpi_updates"])


def test_soft_hysteresis_same_day_idempotency_and_recovery():
    # DMA break soft -> pending first bar, transition second distinct day
    ev = _evidence(close=95.0, dma_50=102.0, flow_state="DISTRIBUTION")  # distribution below 50DMA
    first = evaluate_thesis_state(_thesis(), _position(thesis_last_eval_date="2026-12-28"), ev, now_ist=NOW)
    assert first["status"] == "ON_TRACK"
    assert first["pending_status"] == "WATCH" and first["streak"] == 1
    assert first["transitioned"] is False
    # Same-day rerun does not increment streak
    same = evaluate_thesis_state(
        _thesis(), _position(thesis_status="ON_TRACK", thesis_status_pending="WATCH", thesis_status_streak=1, thesis_last_eval_date="2026-12-29"),
        ev, now_ist=NOW,
    )
    assert same["pending_status"] == "WATCH" and same["streak"] == 1
    assert same["status"] == "ON_TRACK"
    # Next day streak 2 triggers WATCH
    second = evaluate_thesis_state(
        _thesis(), _position(thesis_status="ON_TRACK", thesis_status_pending="WATCH", thesis_status_streak=1, thesis_last_eval_date="2026-12-28"),
        ev, now_ist=datetime(2026, 12, 30, 16, 0, 0),
    )
    assert second["status"] == "WATCH" and second["transitioned"] is True
    assert second["hard"] is False

    # Recovery WATCH -> ON_TRACK with support over 2 bars
    rec_ev = _evidence(close=106.0, dma_50=102.0, flow_state="ACCUMULATION")
    r1 = evaluate_thesis_state(_thesis(status="WATCH"), _position(thesis_status="WATCH", thesis_last_eval_date="2026-12-28"), rec_ev, now_ist=NOW)
    assert r1["status"] == "WATCH" and r1["pending_status"] == "ON_TRACK" and r1["streak"] == 1
    r2 = evaluate_thesis_state(
        _thesis(status="WATCH"),
        _position(thesis_status="WATCH", thesis_status_pending="ON_TRACK", thesis_status_streak=1, thesis_last_eval_date="2026-12-28"),
        rec_ev, now_ist=datetime(2026, 12, 30, 16, 0, 0),
    )
    assert r2["status"] == "ON_TRACK" and r2["transitioned"] is True


def test_flow_distribution_regime_time_stop_rotate_and_review():
    flow_watch = evaluate_thesis_state(
        _thesis(), _position(), _evidence(close=98.0, ltp=98.0, dma_50=102.0, flow_state="DISTRIBUTION"), now_ist=NOW
    )
    assert flow_watch["status"] in ("WATCH", "ON_TRACK")
    assert any(h["rule_key"] == "flow_distribution_below_dma50" for h in flow_watch["rule_hits"])

    # Flow distribution + profit review -> TRIM suggestion
    flow_trim = evaluate_thesis_state(
        _thesis(), _position(thesis_status="ON_TRACK"),
        _evidence(close=116.0, ltp=116.0, dma_50=102.0, flow_state="DISTRIBUTION", rsi_14=82.0, peak_since_entry=120.0),
        now_ist=NOW,
    )
    assert any(h["rule_key"] == "flow_distribution_profit_trim" for h in flow_trim["rule_hits"])

    defensive = evaluate_thesis_state(
        _thesis(), _position(), _evidence(), market_ctx={"regime": {"stance": "RISK_OFF", "sub_regime": "BEAR_DEFENSIVE", "india_vix": 24.0}},
        now_ist=NOW,
    )
    assert defensive["status"] in ("WATCH", "ON_TRACK")
    assert any(h["rule_key"] == "regime_defensive_watch" for h in defensive["rule_hits"])
    assert not any(h["status_effect"] == "EXIT" for h in defensive["rule_hits"])

    # Time stop: long_term 180d elapsed + flat progress
    old_entry = _position(user_entry_date="2026-06-01")
    time_stop = evaluate_thesis_state(
        _thesis(), old_entry, _evidence(close=104.0, ltp=104.0, return_since_entry_pct=2.0), now_ist=NOW
    )
    assert time_stop["status"] == "TIME_STOP"
    assert any(h["rule_key"] == "horizon_time_stop" for h in time_stop["rule_hits"])

    rotate = evaluate_thesis_state(
        _thesis(), _position(),
        _evidence(close=104.0, sector_headwind=True, rotation_candidates=[{"ticker": "BBB", "score": 92.0, "rank": 1}]),
        now_ist=NOW,
    )
    assert any(h["rule_key"] == "rotate_stronger_candidate" for h in rotate["rule_hits"])
    assert rotate["pending_status"] == "ROTATE"

    review = evaluate_thesis_state(
        _thesis(), _position(), _evidence(close=106.0, rsi_14=84.0, peak_since_entry=130.0), now_ist=NOW
    )
    assert any(h["rule_key"] == "profit_extension_review" for h in review["rule_hits"])
    assert any(a["action"] == "REVIEW" for a in review["suggested_actions"])


def test_corp_guard_fail_closed_jump_window_and_cleared_flag():
    thesis = _thesis(
        invalidation=[{"condition": "Close below 95", "kind": "price_below", "level": 95.0, "severity": "HARD", "note": ""}],
        exit_rules=[],
    )
    # Persisted flag with no ctx must still fail closed (never EXIT)
    flagged = evaluate_thesis_state(
        thesis, _position(thesis_flags=["CORP_ACTION_ADJUST_NEEDED"]), _evidence(close=94.0, ltp=94.0), now_ist=NOW
    )
    assert flagged["status"] == "WATCH"
    assert "CORP_ACTION_ADJUST_NEEDED" in flagged["flags"]
    assert not any(a["action"] == "EXIT" for a in flagged["suggested_actions"])
    # Evidence suspect alone with NONE ctx also fails closed
    suspect = evaluate_thesis_state(thesis, _position(), _evidence(close=94.0, corp_action_suspect=True), now_ist=NOW)
    assert suspect["status"] == "WATCH"
    # Jump on prior bar (within lookback window) suppresses EXIT
    jump_prior = evaluate_thesis_state(
        thesis, _position(), _evidence(close=94.0, ltp=94.0),
        now_ist=datetime(2026, 12, 30, 16, 0, 0),
        corp_action_ctx={"status": "SUSPECT", "type": "SUSPECT_JUMP", "jump_date": "2026-12-26", "observed_jump_pct": -50.0, "adjusted": False},
    )
    assert jump_prior["status"] == "WATCH"
    # Explicit adjusted/cleared flag lets price-based EXIT work again and drops stale NEEDED flag
    cleared = evaluate_thesis_state(
        thesis, _position(thesis_flags=["CORP_ACTION_ADJUSTED"]), _evidence(close=94.0, ltp=94.0), now_ist=NOW
    )
    assert cleared["status"] == "EXIT"
    assert "CORP_ACTION_ADJUST_NEEDED" not in cleared["flags"]


def test_scenario_detail_key_consumption_old_positive_event_and_swing_dma20():
    consumed = evaluate_thesis_state(
        _thesis(exit_rules=[]),
        _position(thesis_status="ON_TRACK"),
        _evidence(close=121.0, ltp=121.0, executed_detail_keys=["scenario_target:base:120.00"]),
        now_ist=NOW,
    )
    assert not any(h["rule_key"] == "scenario_target_reached" for h in consumed["rule_hits"])

    old_pos_event = [{
        "event_id": "EOLD", "event_date": "2026-10-01", "polarity": "positive",
        "severity": "medium", "verified": True, "source_reliability": 0.95, "title": "Old award",
    }]
    no_recovery = evaluate_thesis_state(
        _thesis(status="WATCH"), _position(thesis_status="WATCH"),
        _evidence(close=106.0, dma_50=110.0, dma_200=110.0, flow_state="UNKNOWN", return_since_entry_pct=1.0),
        events=old_pos_event, now_ist=NOW,
    )
    assert no_recovery["catalyst_updates"] == []
    assert no_recovery["pending_status"] != "ON_TRACK"

    swing = evaluate_thesis_state(
        _thesis(horizon="swing_1w", exit_rules=[], invalidation=[]),
        _position(thesis_status="ON_TRACK", user_entry_date="2026-12-20"),
        _evidence(close=95.0, dma_20=100.0, dma_50=90.0, dma_200=80.0, flow_state="UNKNOWN", return_since_entry_pct=6.0),
        now_ist=NOW,
    )
    assert any(h["rule_key"] == "horizon_dma_break" for h in swing["rule_hits"])


def test_terminal_status_frozen_and_scenario_target_trim():
    term = evaluate_thesis_state(
        _thesis(), _position(thesis_status="EXIT"), _evidence(close=70.0), now_ist=NOW
    )
    assert term["status"] == "EXIT" and term["transitioned"] is False and term["suggested_actions"] == []

    trim = evaluate_thesis_state(
        _thesis(exit_rules=[]),
        _position(thesis_status="ON_TRACK"),
        _evidence(close=121.0, ltp=121.0),
        now_ist=NOW,
    )
    assert any(h["rule_key"] == "scenario_target_reached" for h in trim["rule_hits"])
    assert trim["pending_status"] == "TRIM"


def test_position_pnl_and_chain_linked_corp_action_exclusion():
    candles = [
        {"date": "2026-12-24", "close": 100.0},
        {"date": "2026-12-25", "close": 110.0},
        {"date": "2026-12-26", "close": 55.0},  # 1:2 split jump, excluded
        {"date": "2026-12-29", "close": 60.0},
    ]
    chain = chain_linked_return_pct(candles, start_date="2026-12-24")
    assert chain["status"] == "OK"
    # 100 -> 110 (+10%), skip -50% jump, then 55 -> 60 (+9.09%) => ~+20%
    assert chain["return_pct"] == pytest.approx(20.0, abs=0.1)
    assert "2026-12-26" in chain["excluded_dates"]
    pnl = compute_position_pnl(
        {"qty": 10.0, "avg_cost": 100.0, "realized_pnl_inr": 0.0, "benchmark_entry_px": 20000.0},
        candles=candles, ltp=60.0, benchmark_ltp=21000.0,
        corp_action_ctx={"status": "VERIFIED", "type": "SPLIT", "ex_date": "2026-12-26", "jump_date": "2026-12-26", "adjusted": False},
    )
    assert pnl["pnl_basis"] == "chain_linked_ex_corp_action"
    assert pnl["pnl_pct"] == pytest.approx(20.0, abs=0.2)
    assert pnl["unrealized_pnl_inr"] is not None
    # unadjusted without candles -> no fake -40% loss
    missing = compute_position_pnl(
        {"qty": 10.0, "avg_cost": 100.0, "realized_pnl_inr": 0.0},
        candles=[],
        ltp=60.0,
        corp_action_ctx={"status": "VERIFIED", "type": "SPLIT", "ex_date": "2026-12-26", "adjusted": False},
    )
    assert missing["pnl_pct"] is None and missing["unrealized_pnl_inr"] is None
    assert "CORP_ACTION_ADJUST_NEEDED" in missing["flags"]
    bench_missing = compute_position_pnl({"qty": 10.0, "avg_cost": 100.0}, candles=candles, ltp=120.0)
    assert bench_missing["alpha_since_entry_pct"] is None
