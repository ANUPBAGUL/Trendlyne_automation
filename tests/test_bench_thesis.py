"""Offline tests for Phase 4 tracker: migration, fills/P&L, trim/override, run_check & API/UI."""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import bench_tracker
import ui_server
from bench_tracker import BenchTracker
from tl_tools.core import thesis as thesis_mod
from tl_tools.core.journal import ResearchJournal
from tl_tools.core.thesis import ThesisStore


def _seed_bench_position(db: Path, ticker: str = "AAA") -> BenchTracker:
    j = ResearchJournal(db)
    j.log_entries(
        "thr_bench",
        [{
            "ticker": ticker,
            "stock_name": f"{ticker} Ltd",
            "sector": "IT",
            "quality_grade": "A",
            "action": "ALERT_ONLY",
            "ltp_at_call": 100.0,
            "run_date": "2026-12-20",
        }],
    )
    bt = BenchTracker(db)
    bt.sync_from_journal()
    return bt


def _make_candles(closes: list[float], *, start: str = "2026-01-01", volume: float = 500_000.0) -> list[dict]:
    d = date.fromisoformat(start)
    out = []
    cur = d
    for px in closes:
        while cur.weekday() >= 5:
            cur += timedelta(days=1)
        out.append({"date": cur.isoformat(), "open": px, "high": px * 1.01, "low": px * 0.99, "close": px, "volume": volume})
        cur += timedelta(days=1)
    return out


def _thesis_payload(ticker: str = "AAA", **over) -> dict:
    p = {
        "ticker": ticker,
        "stock_name": f"{ticker} Ltd",
        "sector": "IT",
        "horizon": "long_term",
        "key_thesis": "Clean compounder with verified earnings growth.",
        "variant_perception": "Market underrates durability.",
        "entry_ltp": 100.0,
        "verification_status": "VERIFIED",
        "scenarios": [
            {"name": "bear", "probability": 25, "target": 85.0},
            {"name": "base", "probability": 50, "target": 120.0},
            {"name": "bull", "probability": 25, "target": 135.0},
        ],
        "kpis": [
            {"key": "pat_growth", "description": "PAT growth >=12%", "target": ">=12%", "cadence": "quarterly", "status": "PENDING"}
        ],
        "catalysts": [{"description": "Q3 results", "window": "next month", "status": "PENDING", "expected_impact": "medium"}],
        "invalidation": [{"condition": "Close below 90", "kind": "price_below", "level": 90.0, "severity": "HARD", "note": "Stop"}],
        "exit_rules": [
            {"rule_key": "hard_stop", "kind": "price_below", "level": 90.0, "tranche_pct": 100.0, "note": "Stop"},
            {"rule_key": "plan_tp1", "kind": "take_profit", "level": 115.0, "tranche_pct": 33.33, "note": "TP1"},
        ],
    }
    p.update(over)
    return p


def test_schema_migration_on_old_db_preserves_rows_and_defaults(tmp_path: Path):
    db = tmp_path / "old_bench.db"
    with sqlite3.connect(db) as conn:
        conn.execute(
            """
            CREATE TABLE tracked_positions (
                ticker TEXT PRIMARY KEY,
                stock_name TEXT DEFAULT '',
                sector TEXT DEFAULT '',
                horizon TEXT DEFAULT 'long_term',
                is_cyclical INTEGER DEFAULT 0,
                quality_grade TEXT DEFAULT '',
                source_action TEXT DEFAULT '',
                bench_state TEXT DEFAULT 'WAIT_FOR_ENTRY',
                pending_state TEXT DEFAULT '',
                pending_streak INTEGER DEFAULT 0,
                cooldown_until TEXT DEFAULT '',
                first_called_date TEXT DEFAULT '',
                first_called_price REAL,
                last_fundamental_audit_date TEXT DEFAULT '',
                user_entry_date TEXT DEFAULT '',
                user_entry_price REAL,
                peak_since_entry REAL,
                last_eod_date TEXT DEFAULT '',
                last_ltp REAL,
                dma_50 REAL,
                dma_200 REAL,
                rsi_14 REAL,
                vol_ratio_20d REAL,
                rs_1m_pct REAL,
                avg_tv_cr REAL,
                data_status TEXT DEFAULT 'OK',
                flags_json TEXT DEFAULT '[]',
                thesis TEXT DEFAULT '',
                biggest_risk TEXT DEFAULT '',
                revisit_trigger TEXT DEFAULT '',
                trigger_rule_json TEXT DEFAULT '',
                user_note TEXT DEFAULT '',
                updated_at TEXT DEFAULT ''
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE position_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticker TEXT NOT NULL,
                event_date TEXT NOT NULL,
                event_type TEXT NOT NULL,
                from_state TEXT DEFAULT '',
                to_state TEXT DEFAULT '',
                price REAL,
                detail TEXT DEFAULT '',
                alert_sent INTEGER DEFAULT 0
            )
            """
        )
        conn.execute("INSERT INTO tracked_positions (ticker, stock_name, bench_state, last_ltp) VALUES ('OLD', 'Old Ltd', 'HOLDING', 123.0)")
        conn.commit()

    bt = BenchTracker(db)
    bt2 = BenchTracker(db)  # idempotent re-init
    assert bt2 is not None
    with sqlite3.connect(db) as conn:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(tracked_positions)").fetchall()}
        ev_cols = {r[1] for r in conn.execute("PRAGMA table_info(position_events)").fetchall()}
        row = conn.execute("SELECT * FROM tracked_positions WHERE ticker='OLD'").fetchone()
        row_d = dict(zip([c[0] for c in conn.execute("SELECT * FROM tracked_positions LIMIT 0").description], row))
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    expected = {
        "thesis_id", "thesis_status", "thesis_status_pending", "thesis_status_streak",
        "thesis_last_eval_date", "thesis_flags_json", "qty", "avg_cost",
        "realized_pnl_inr", "unrealized_pnl_inr", "pnl_pct", "alpha_since_entry_pct",
        "benchmark_entry_px", "track_mode",
    }
    assert expected.issubset(cols)
    assert {"thesis_id", "rule_key", "detail_key"}.issubset(ev_cols)
    assert "position_fills" in tables
    assert row_d["stock_name"] == "Old Ltd" and row_d["bench_state"] == "HOLDING"
    assert row_d["track_mode"] == "paper"
    assert row_d["qty"] is None
    assert row_d["thesis_status"] == ""
    assert row_d["thesis_flags_json"] == "[]"
    positions = bt.list_positions(include_archived=True)
    assert positions[0]["ticker"] == "OLD" and positions[0]["thesis_flags"] == []
    assert positions[0]["track_mode"] == "paper"


def test_record_fill_accounting_fees_dedupe_and_oversell_guard(tmp_path: Path):
    db = tmp_path / "journal.db"
    bt = _seed_bench_position(db)
    r1 = bt.record_fill("AAA", "BUY", 10.0, 100.0, trade_date="2026-12-20", fees_inr=0.0)
    assert r1["created"] is True and r1["qty"] == 10.0 and r1["avg_cost"] == 100.0
    r_dup = bt.record_fill("AAA", "BUY", 10.0, 100.0, trade_date="2026-12-20", fees_inr=0.0)
    assert r_dup["created"] is False and r_dup["qty"] == 10.0
    r2 = bt.record_fill("AAA", "BUY", 5.0, 120.0, trade_date="2026-12-21", fees_inr=0.0)
    assert r2["qty"] == 15.0
    assert r2["avg_cost"] == pytest.approx((10 * 100 + 5 * 120) / 15, abs=1e-4)
    r3 = bt.record_fill("AAA", "SELL", 5.0, 130.0, trade_date="2026-12-22", fees_inr=0.0)
    assert r3["qty"] == 10.0
    assert r3["realized_pnl_inr"] == pytest.approx(5 * (130 - (10 * 100 + 5 * 120) / 15), abs=0.02)
    assert r3["avg_cost"] == pytest.approx(r2["avg_cost"], abs=1e-4)
    assert len(bt.get_events("AAA")) >= 0
    with pytest.raises(ValueError):
        bt.record_fill("AAA", "SELL", 99.0, 130.0, trade_date="2026-12-22", fees_inr=0.0)
    with pytest.raises(ValueError):
        bt.record_fill("AAA", "BUY", 0.0, 100.0)
    fees = bt.record_fill("AAA", "BUY", 1.0, 100.0, trade_date="2026-12-23")
    assert fees["created"] is True
    assert fees["avg_cost"] > 100.0
    with sqlite3.connect(db) as conn:
        fills = conn.execute("SELECT COUNT(*) FROM position_fills WHERE ticker='AAA'").fetchone()[0]
    assert fills == 4


def test_apply_user_action_legacy_buy_sell_and_new_fill_trim_ack_override(tmp_path: Path):
    db = tmp_path / "journal.db"
    bt = _seed_bench_position(db)
    # Legacy buy without qty: no fabricated P&L
    res_legacy = bt.apply_user_action("AAA", "buy", price=101.0, note="no qty")
    pos = {p["ticker"]: p for p in bt.list_positions()}["AAA"]
    assert res_legacy["action"] == "buy" and pos["bench_state"] == "HOLDING"
    assert pos["qty"] is None and pos["avg_cost"] is None and pos["pnl_pct"] is None

    # New qty buy creates fill and stop rules from linked active thesis
    db2 = tmp_path / "j2.db"
    bt2 = _seed_bench_position(db2)
    tstore = ThesisStore(db2)
    t_payload = _thesis_payload(exit_rules=[], invalidation=[{"condition": "Close below 90", "kind": "price_below", "level": 90.0, "severity": "HARD"}])
    tinfo = tstore.create_thesis(t_payload)
    tid = tinfo["thesis_id"]
    bt2.apply_user_action("AAA", "buy", price=100.0, qty=10.0, fees_inr=0.0, note="fill entry")
    p2 = {p["ticker"]: p for p in bt2.list_positions()}["AAA"]
    assert p2["qty"] == 10.0 and p2["avg_cost"] == 100.0 and p2["bench_state"] == "HOLDING"
    linked = tstore.get_thesis(tid)
    rules = {r["rule_key"]: r for r in linked["exit_rules"]}
    assert "hard_stop" in rules and rules["hard_stop"]["level"] == 90.0
    assert "plan_tp1" in rules
    # Re-buy does not duplicate or overwrite precommitted rules
    bt2.apply_user_action("AAA", "buy", price=110.0, qty=5.0, fees_inr=0.0, note="add")
    linked2 = tstore.get_thesis(tid)
    keys = [r["rule_key"] for r in linked2["exit_rules"]]
    assert keys.count("hard_stop") == 1 and len(keys) == len(set(keys))
    assert tstore.get_thesis(tid)["version"] == 2
    p3 = {p["ticker"]: p for p in bt2.list_positions()}["AAA"]
    assert p3["qty"] == 15.0 and p3["avg_cost"] == pytest.approx((10 * 100 + 5 * 110) / 15, abs=1e-3)

    # Trim 50% at 120: remaining 7.5, realized profit, keeps HOLDING and logs USER_TRIM + rule_key
    tstore.set_status(tid, "TRIM", reason_code="tp", price=120.0)
    trim = bt2.apply_user_action("AAA", "trim", price=120.0, trim_pct=50.0, rule_key="plan_tp1", detail_key="tp1", note="trim")
    p4 = {p["ticker"]: p for p in bt2.list_positions()}["AAA"]
    assert trim["action"] == "trim" and trim["trim_qty"] == pytest.approx(7.5)
    assert p4["qty"] == pytest.approx(7.5) and p4["bench_state"] == "HOLDING"
    assert p4["realized_pnl_inr"] > 0
    assert tstore.get_thesis(tid)["status"] == "ON_TRACK"
    trim_ev = [e for e in bt2.get_events("AAA") if e["event_type"] == "USER_TRIM"]
    assert trim_ev and trim_ev[0]["rule_key"] == "plan_tp1" and trim_ev[0]["thesis_id"] == tid

    # Trim bounds
    with pytest.raises(ValueError):
        bt2.apply_user_action("AAA", "trim", price=120.0, trim_pct=0.0)
    with pytest.raises(ValueError):
        bt2.apply_user_action("AAA", "trim", price=120.0, qty=999.0)
    with pytest.raises(ValueError):
        bt2.apply_user_action("AAA", "trim", price=120.0, trim_pct=10.0, qty=1.0)

    # Ack and override
    ack = bt2.apply_user_action("AAA", "ack", note="noted", rule_key="plan_tp1", detail_key="tp1")
    assert ack["action"] == "ack" and ack["thesis_id"] == tid
    ack_ev = [e for e in bt2.get_events("AAA") if e["event_type"] == "THESIS_ACK"]
    assert ack_ev and ack_ev[0]["thesis_id"] == tid
    with pytest.raises(ValueError):
        bt2.apply_user_action("AAA", "override", thesis_status="WATCH", note="")
    ov = bt2.apply_user_action("AAA", "override", thesis_status="WATCH", note="manual risk reduction")
    assert ov["status"] == "WATCH"
    assert tstore.get_thesis(tid)["status"] == "WATCH"
    hist = tstore.list_status_history(tid)
    assert hist[-1]["reason_code"] == "user_override" and "[OVERRIDE from" in hist[-1]["reason_detail"]
    p5 = {p["ticker"]: p for p in bt2.list_positions()}["AAA"]
    assert p5["thesis_status"] == "WATCH" and p5["thesis_status_pending"] == "" and p5["thesis_status_streak"] == 0
    with pytest.raises(ValueError):
        bt2.apply_user_action("AAA", "override", thesis_status="ARCHIVED", note="archive attempt")

    # Full trim archives; legacy sell without qty remains supported elsewhere
    bt2.apply_user_action("AAA", "trim", price=125.0, trim_pct=100.0, note="exit all")
    p6 = {p["ticker"]: p for p in bt2.list_positions(include_archived=True)}["AAA"]
    assert p6["bench_state"] == "ARCHIVED" and p6["qty"] == pytest.approx(0.0, abs=1e-6)


def test_trim_pct_blocked_during_unadjusted_corp_action_unless_explicit_qty(tmp_path: Path):
    db = tmp_path / "journal.db"
    bt = _seed_bench_position(db)
    bt.apply_user_action("AAA", "buy", price=100.0, qty=10.0, fees_inr=0.0)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE tracked_positions SET thesis_flags_json = ? WHERE ticker='AAA'", (json.dumps(["CORP_ACTION_ADJUST_NEEDED"]),))
        conn.commit()
    with pytest.raises(ValueError, match="Explicit qty required"):
        bt.apply_user_action("AAA", "trim", price=50.0, trim_pct=50.0)
    ok = bt.apply_user_action("AAA", "trim", price=50.0, qty=5.0, note="explicit adjusted qty")
    assert ok["trim_qty"] == 5.0
    # Explicit clear path removes sticky guard flag and adds adjusted marker
    with pytest.raises(ValueError):
        bt.apply_user_action("AAA", "clear_corp_action", note="")
    clr = bt.apply_user_action("AAA", "clear_corp_action", note="verified split-adjusted prices")
    assert clr["cleared"] is True
    p = {x["ticker"]: x for x in bt.list_positions()}["AAA"]
    assert "CORP_ACTION_ADJUST_NEEDED" not in (p["thesis_flags"] or [])
    assert "CORP_ACTION_ADJUSTED" in (p["thesis_flags"] or [])
    ok2 = bt.apply_user_action("AAA", "trim", price=50.0, trim_pct=10.0, note="pct trim after clear")
    assert ok2["trim_qty"] > 0


def test_sell_with_qty_requires_price_and_soft_invalidation_not_hard_stop(tmp_path: Path):
    db = tmp_path / "journal.db"
    bt = _seed_bench_position(db)
    bt.apply_user_action("AAA", "buy", price=100.0, qty=10.0, fees_inr=0.0)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE tracked_positions SET last_ltp = NULL WHERE ticker='AAA'")
        conn.commit()
    with pytest.raises(ValueError, match="price required"):
        bt.apply_user_action("AAA", "sell")
    p = {x["ticker"]: x for x in bt.list_positions()}["AAA"]
    assert p["bench_state"] == "HOLDING" and p["qty"] == 10.0

    db2 = tmp_path / "j2.db"
    bt2 = _seed_bench_position(db2)
    tstore = ThesisStore(db2)
    payload = _thesis_payload(
        exit_rules=[],
        invalidation=[{"condition": "Soft warning below 80", "kind": "price_below", "level": 80.0, "severity": "SOFT"}],
    )
    tid = tstore.create_thesis(payload)["thesis_id"]
    bt2.apply_user_action("AAA", "buy", price=100.0, qty=10.0, fees_inr=0.0)
    rules = {r["rule_key"]: r for r in tstore.get_thesis(tid)["exit_rules"]}
    assert rules["hard_stop"]["level"] != 80.0  # SOFT invalidation must not become a HARD stop


def test_create_from_eval_success_and_run_check_exception_preserves_pnl(tmp_path: Path):
    j = ResearchJournal(ui_server.JOURNAL_DB)
    j.log_entries("thr_seed", [{
        "ticker": "BBB", "stock_name": "Beta Ltd", "sector": "IT", "quality_grade": "A",
        "action": "ALERT_ONLY", "ltp_at_call": 200.0, "run_date": "2026-12-20",
        "thesis": "Local thesis", "invalidation_price": 180.0, "target_price": 240.0,
        "biggest_risk": "Execution risk",
    }])
    client = TestClient(ui_server.app, base_url="http://127.0.0.1:8765")
    res = client.post("/api/theses/new/action", json={"action": "create_from_eval", "confirm": True, "ticker": "BBB"})
    assert res.status_code == 200
    rid = res.json()["thesis_id"]
    det = client.get(f"/api/theses/{rid}").json()
    assert det["thesis"]["entry_ltp"] == pytest.approx(200.0)
    assert all(sc["target"] is not None for sc in det["scenarios"])
    assert det["exit_rules"]

    # run_check exception path must not wipe stored P&L fields
    db2 = tmp_path / "runerr.db"
    bt = _seed_bench_position(db2)
    tstore = ThesisStore(db2)
    tstore.create_thesis(_thesis_payload())
    bt.apply_user_action("AAA", "buy", price=100.0, qty=10.0, fees_inr=0.0)
    with sqlite3.connect(db2) as conn:
        conn.execute(
            "UPDATE tracked_positions SET last_ltp=120.0, unrealized_pnl_inr=200.0, pnl_pct=20.0, alpha_since_entry_pct=5.0 WHERE ticker='AAA'"
        )
        conn.commit()
    candles = _make_candles([100.0 + i * 0.02 for i in range(210)], start="2026-01-01")

    def boom(*_a, **_kw):
        raise RuntimeError("evaluator failed")

    res_run = bt.run_check(
        candle_fetcher=lambda key: (candles, "ok"),
        resolver=lambda tk: "NSE_EQ|INE000000001",
        nifty_candles=candles,
        now_ist=datetime(2026, 12, 29, 16, 0, 0),
        as_of=date(2026, 12, 29),
        flow_provider=boom,
    )
    assert any("thesis_eval" in e.get("error", "") for e in res_run["errors"])
    p = {x["ticker"]: x for x in bt.list_positions()}["AAA"]
    assert p["unrealized_pnl_inr"] == 200.0
    assert p["pnl_pct"] == 20.0
    assert p["alpha_since_entry_pct"] == 5.0


def test_run_check_default_guard_blocks_split_exit(tmp_path: Path):
    db = tmp_path / "split.db"
    bt = _seed_bench_position(db)
    tstore = ThesisStore(db)
    tid = tstore.create_thesis(_thesis_payload(
        exit_rules=[{"rule_key": "hard_stop", "kind": "price_below", "level": 95.0, "tranche_pct": 100.0}],
        invalidation=[{"condition": "Close below 95", "kind": "price_below", "level": 95.0, "severity": "HARD"}],
    ))["thesis_id"]
    bt.apply_user_action("AAA", "buy", price=100.0, qty=10.0, fees_inr=0.0)
    # Split-like 1:2 jump on bar -3, then price below stop; must not emit EXIT
    closes = [100.0] * 205 + [50.0, 50.0, 50.0, 49.0]
    candles = _make_candles(closes, start="2026-01-01")
    res = bt.run_check(
        candle_fetcher=lambda key: (candles, "ok"),
        resolver=lambda tk: "NSE_EQ|INE000000001",
        nifty_candles=candles,
        now_ist=datetime(2026, 12, 29, 16, 0, 0),
        as_of=date(2026, 12, 29),
    )
    assert res["status"] == "ok"
    sugg = next((s for s in res.get("suggestions", []) if s["thesis_id"] == tid), None)
    assert sugg is not None
    assert sugg["status"] == "WATCH"
    assert not any(a.get("action") == "EXIT" for a in (sugg.get("suggested_actions") or []))
    assert "CORP_ACTION_ADJUST_NEEDED" in (sugg.get("flags") or [])
    # clear path unlocks percentage trims again
    bt.apply_user_action("AAA", "clear_corp_action", note="adjusted split prices")
    p = {x["ticker"]: x for x in bt.list_positions()}["AAA"]
    assert "CORP_ACTION_ADJUSTED" in (p["thesis_flags"] or [])


def test_run_check_integrates_thesis_providers_cooldown_and_pnl(tmp_path: Path, monkeypatch):
    db = tmp_path / "journal.db"
    bt = _seed_bench_position(db)
    tstore = ThesisStore(db)
    tid = tstore.create_thesis(_thesis_payload())["thesis_id"]
    bt.apply_user_action("AAA", "buy", price=100.0, qty=10.0, fees_inr=0.0)
    calls = {"nse": 0, "events": 0, "flow": 0, "corp": 0, "bench": 0}

    def _no_network(*_a, **_kw):
        calls["nse"] += 1
        raise AssertionError("network corporate-action call not allowed in default run_check")

    monkeypatch.setattr("tl_tools.approved.nse_corporate_actions.fetch_corporate_actions", _no_network)
    monkeypatch.setattr("tl_tools.approved.nse_corporate_actions.verify_technical_corp_action", _no_network)

    candles = _make_candles([100.0 + i * 0.02 for i in range(210)], start="2026-01-01")
    suggestions_seen = []

    def fake_evaluator(thesis, pos, evidence, events, market_ctx, now_ist, **kwargs):
        suggestions_seen.append(evidence.get("flow_state"))
        return {
            "version": "thesis_state_v1",
            "status": "TRIM",
            "transitioned": True,
            "hard": True,
            "pending_status": "",
            "streak": 0,
            "flags": ["TP1_REACHED"],
            "primary_action": {
                "action": "TRIM", "tranche_pct": 33.33, "rule_key": "plan_tp1",
                "priority": 5, "severity": "HARD", "confirmed": True,
                "detail": "TP1 reached", "detail_key": "plan_tp1|TP1", "level": 115.0,
                "event_ids": [], "evidence_refs": [],
            },
            "suggested_actions": [{
                "action": "TRIM", "tranche_pct": 33.33, "rule_key": "plan_tp1",
                "priority": 5, "severity": "HARD", "confirmed": True,
                "detail": "TP1 reached", "detail_key": "plan_tp1|TP1", "level": 115.0,
                "event_ids": [], "evidence_refs": [],
            }],
            "rule_hits": [], "kpi_updates": [], "catalyst_updates": [],
            "invalidation_hits": [], "exit_rule_hits": [],
            "corp_action": {"guard_active": False},
            "flow_state": evidence.get("flow_state"),
            "data_status": "OK", "data_gaps": [], "warnings": [],
        }

    def fake_events_provider(ticker, thesis=None):
        calls["events"] += 1
        return []

    def fake_flow_provider(ticker, as_of=None):
        calls["flow"] += 1
        return {"state": "ACCUMULATION", "score": 0.6, "signals": [], "missing": [], "data_status": "OK"}

    def fake_corp_provider(ticker, pos, candles, eval_date):
        calls["corp"] += 1
        return {"status": "NONE", "type": "", "adjusted": True, "source": "injected"}

    def fake_bench_provider(as_of=None):
        calls["bench"] += 1
        return 21000.0

    res = bt.run_check(
        candle_fetcher=lambda key: (candles, "ok"),
        resolver=lambda tk: "NSE_EQ|INE000000001",
        nifty_candles=candles,
        now_ist=datetime(2026, 12, 29, 16, 0, 0),
        as_of=date(2026, 12, 29),
        thesis_evaluator=fake_evaluator,
        events_provider=fake_events_provider,
        flow_provider=fake_flow_provider,
        corp_action_provider=fake_corp_provider,
        market_ctx={"regime": {"stance": "NEUTRAL", "sub_regime": "SIDEWAYS_CHOP"}},
        benchmark_price_provider=fake_bench_provider,
    )
    assert res["status"] == "ok"
    assert res["checked"] == 1
    assert res["suggestions"] and res["suggestions"][0]["ticker"] == "AAA"
    assert res["suggestions"][0]["status"] == "TRIM"
    assert res["suggestions"][0]["primary_action"]["rule_key"] == "plan_tp1"
    assert calls == {"nse": 0, "events": 1, "flow": 1, "corp": 1, "bench": 1}
    assert suggestions_seen == ["ACCUMULATION"]

    pos = {p["ticker"]: p for p in bt.list_positions()}["AAA"]
    assert pos["thesis_id"] == tid
    assert pos["thesis_status"] == "TRIM"
    assert pos["thesis_last_eval_date"] == "2026-12-29"
    assert "TP1_REACHED" in (pos["thesis_flags"] or [])
    assert pos["pnl_pct"] is not None and pos["unrealized_pnl_inr"] is not None
    assert tstore.get_thesis(tid)["status"] == "TRIM"
    hist = tstore.list_status_history(tid)
    assert hist[-1]["to_status"] == "TRIM" and hist[-1]["reason_code"] == "plan_tp1"
    evs = [e for e in bt.get_events("AAA") if e["event_type"] == "THESIS_TRIM"]
    assert len(evs) == 1 and evs[0]["rule_key"] == "plan_tp1" and evs[0]["thesis_id"] == tid

    # Repeat run: HARD event logged once (bypass cooldown once per signature), no duplicate
    bt.run_check(
        candle_fetcher=lambda key: (candles, "ok"),
        resolver=lambda tk: "NSE_EQ|INE000000001",
        nifty_candles=candles,
        now_ist=datetime(2026, 12, 29, 16, 5, 0),
        as_of=date(2026, 12, 29),
        thesis_evaluator=fake_evaluator,
        events_provider=fake_events_provider,
        flow_provider=fake_flow_provider,
        corp_action_provider=fake_corp_provider,
        market_ctx={"regime": {"stance": "NEUTRAL", "sub_regime": "SIDEWAYS_CHOP"}},
        benchmark_price_provider=fake_bench_provider,
    )
    assert len([e for e in bt.get_events("AAA") if e["event_type"] == "THESIS_TRIM"]) == 1

    # Empty subset still returns exact legacy dict
    empty = bt.run_check(tickers=[])
    assert empty == {"status": "ok", "checked": 0, "total_active": 0, "transitions": [], "alerts": [], "errors": []}


def test_theses_api_and_bench_button_endpoints_with_confirm_guards(tmp_path: Path):
    client = TestClient(ui_server.app, base_url="http://127.0.0.1:8765")
    # Fresh empty DB: GET does not create journal.db
    r_empty = client.get("/api/theses")
    assert r_empty.status_code == 200
    assert r_empty.json()["errors"] == [] and r_empty.json()["theses"] == []
    assert not ui_server.JOURNAL_DB.exists()

    db = ui_server.JOURNAL_DB
    bt = _seed_bench_position(db)
    tstore = ThesisStore(db)
    tid = tstore.create_thesis(_thesis_payload())["thesis_id"]
    bt.apply_user_action("AAA", "buy", price=100.0, qty=10.0, fees_inr=0.0)
    # Re-sync linking thesis to position (buy should already link, assert via API later)

    r = client.get("/api/theses")
    assert r.status_code == 200
    j = r.json()
    assert j["errors"] == []
    assert any(t["thesis_id"] == tid and t["ticker"] == "AAA" for t in j["theses"])
    row = next(t for t in j["theses"] if t["thesis_id"] == tid)
    assert row["status"] in ("ACTIVE", "ON_TRACK", "TRIM", "WATCH")
    assert "ev" in row and row["position"]["tracked"] is True
    assert client.get("/api/theses?status=BOGUS").status_code == 400
    assert client.get("/api/theses?limit=0").status_code == 422

    det = client.get(f"/api/theses/{tid}")
    assert det.status_code == 200
    dj = det.json()
    assert dj["errors"] == [] and dj["thesis"]["thesis_id"] == tid
    assert dj["scenarios"] and dj["kpis"] and dj["exit_rules"] and dj["status_history"]
    assert dj["position"]["qty"] == 10.0
    assert client.get("/api/theses/TH-DOESNOTEXIST").status_code == 404

    # Confirm guards on new thesis action route
    ack_bad = client.post(f"/api/theses/{tid}/action", json={"action": "ack", "confirm": False})
    assert ack_bad.status_code == 400
    ack = client.post(f"/api/theses/{tid}/action", json={"action": "ack", "confirm": True, "note": "ack"})
    assert ack.status_code == 200 and ack.json()["acknowledged"] is True
    note_bad = client.post(f"/api/theses/{tid}/action", json={"action": "note", "confirm": True, "note": ""})
    assert note_bad.status_code == 400
    note = client.post(f"/api/theses/{tid}/action", json={"action": "note", "confirm": True, "note": "watching"})
    assert note.status_code == 200 and note.json()["event_id"]
    ov_bad = client.post(f"/api/theses/{tid}/action", json={"action": "override_status", "confirm": True, "status": "WATCH", "note": ""})
    assert ov_bad.status_code == 400
    ov = client.post(f"/api/theses/{tid}/action", json={"action": "override_status", "confirm": True, "status": "WATCH", "note": "manual"})
    assert ov.status_code == 200 and ov.json()["to_status"] == "WATCH"
    # create_from_eval with no local evidence -> 409, no fabricated thesis
    cfe = client.post("/api/theses/new/action", json={"action": "create_from_eval", "confirm": True, "ticker": "NOPE"})
    assert cfe.status_code == 409
    assert tstore.get_active_thesis("NOPE") is None

    # Bench GET additive fields and extended actions
    bj = client.get("/api/bench").json()
    assert bj["errors"] == []
    assert "thesis_counts" in bj
    bp = next(p for p in bj["positions"] if p["ticker"] == "AAA")
    assert bp["qty"] == 10.0 and "thesis_status" in bp and "thesis_flags" in bp

    trim_bad = client.post("/api/bench/AAA/action", json={"action": "trim", "confirm": False, "trim_pct": 10, "price": 120.0})
    assert trim_bad.status_code == 400
    trim = client.post("/api/bench/AAA/action", json={"action": "trim", "confirm": True, "trim_pct": 25, "price": 120.0, "rule_key": "partial"})
    assert trim.status_code == 200 and trim.json()["action"] == "trim"
    assert trim.json()["qty_remaining"] == pytest.approx(7.5)
    with_ack = client.post("/api/bench/AAA/action", json={"action": "ack", "confirm": True, "note": "ok"})
    assert with_ack.status_code == 200
    over_bad = client.post("/api/bench/AAA/action", json={"action": "override", "confirm": True, "thesis_status": "WATCH"})
    assert over_bad.status_code == 400
    over = client.post("/api/bench/AAA/action", json={"action": "override", "confirm": True, "thesis_status": "WATCH", "note": "manual"})
    assert over.status_code == 200
    # Invalid trim bounds -> 422/400
    bad_bounds = client.post("/api/bench/AAA/action", json={"action": "trim", "confirm": True, "trim_pct": 0, "price": 120.0})
    assert bad_bounds.status_code in (400, 422)


def test_readonly_theses_and_bench_gets_do_not_migrate_existing_db(tmp_path: Path):
    db = ui_server.JOURNAL_DB
    ui_server.JOURNAL_DB.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db) as conn:
        conn.execute(
            """
            CREATE TABLE tracked_positions (
                ticker TEXT PRIMARY KEY, stock_name TEXT DEFAULT '', sector TEXT DEFAULT '',
                horizon TEXT DEFAULT 'long_term', is_cyclical INTEGER DEFAULT 0,
                quality_grade TEXT DEFAULT '', source_action TEXT DEFAULT '',
                bench_state TEXT DEFAULT 'WAIT_FOR_ENTRY', pending_state TEXT DEFAULT '',
                pending_streak INTEGER DEFAULT 0, cooldown_until TEXT DEFAULT '',
                first_called_date TEXT DEFAULT '', first_called_price REAL,
                last_fundamental_audit_date TEXT DEFAULT '', user_entry_date TEXT DEFAULT '',
                user_entry_price REAL, peak_since_entry REAL, last_eod_date TEXT DEFAULT '',
                last_ltp REAL, dma_50 REAL, dma_200 REAL, rsi_14 REAL, vol_ratio_20d REAL,
                rs_1m_pct REAL, avg_tv_cr REAL, data_status TEXT DEFAULT 'OK',
                flags_json TEXT DEFAULT '[]', thesis TEXT DEFAULT '', biggest_risk TEXT DEFAULT '',
                revisit_trigger TEXT DEFAULT '', trigger_rule_json TEXT DEFAULT '',
                user_note TEXT DEFAULT '', updated_at TEXT DEFAULT ''
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE position_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT, ticker TEXT NOT NULL,
                event_date TEXT NOT NULL, event_type TEXT NOT NULL,
                from_state TEXT DEFAULT '', to_state TEXT DEFAULT '', price REAL,
                detail TEXT DEFAULT '', alert_sent INTEGER DEFAULT 0
            )
            """
        )
        conn.execute("INSERT INTO tracked_positions (ticker, stock_name, bench_state, last_ltp) VALUES ('OLD', 'Old Ltd', 'HOLDING', 100.0)")
        conn.commit()
        schema_before = conn.execute("PRAGMA schema_version").fetchone()[0]
        tp_cols_before = [r[1] for r in conn.execute("PRAGMA table_info(tracked_positions)").fetchall()]
        ev_cols_before = [r[1] for r in conn.execute("PRAGMA table_info(position_events)").fetchall()]

    client = TestClient(ui_server.app, base_url="http://127.0.0.1:8765")
    assert client.get("/api/bench").status_code == 200
    assert client.get("/api/bench/OLD/events").status_code == 200
    empty_theses = client.get("/api/theses")
    assert empty_theses.status_code == 200 and empty_theses.json()["theses"] == []
    assert client.get("/api/theses/TH-MISSING").status_code == 404

    with sqlite3.connect(db) as conn:
        schema_after = conn.execute("PRAGMA schema_version").fetchone()[0]
        tp_cols_after = [r[1] for r in conn.execute("PRAGMA table_info(tracked_positions)").fetchall()]
        ev_cols_after = [r[1] for r in conn.execute("PRAGMA table_info(position_events)").fetchall()]
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    assert schema_after == schema_before
    assert tp_cols_after == tp_cols_before
    assert ev_cols_after == ev_cols_before
    assert "theses" not in tables
    assert "position_fills" not in tables


def test_create_from_eval_payload_sanitization_and_spoof_rejection():
    db = ui_server.JOURNAL_DB
    ResearchJournal(db)  # ensure file exists, no evidence rows
    client = TestClient(ui_server.app, base_url="http://127.0.0.1:8765")
    payload = {
        "ticker": "SPOOF",
        "key_thesis": "Manual thesis payload should not spoof verification.",
        "scenarios": [{"name": "bear", "probability": 25, "target": 90}, {"name": "base", "probability": 50, "target": 110}, {"name": "bull", "probability": 25, "target": 130}],
        "exit_rules": [{"rule_key": "hard_stop", "kind": "price_below", "level": 85}],
        "thesis_id": "HACK-ID",
        "verification_status": "VERIFIED",
        "origin": "llm_spoof",
        "conviction_score": 10,
        "quant_score": 99,
        "source_thread": "injected",
        "run_date": "1999-01-01",
    }
    r = client.post("/api/theses/new/action", json={"action": "create_from_eval", "confirm": True, "ticker": "SPOOF", "thesis_payload": payload})
    assert r.status_code == 200
    tid = r.json()["thesis_id"]
    assert tid != "HACK-ID" and tid.startswith("TH-")
    det = client.get(f"/api/theses/{tid}").json()
    assert det["thesis"]["origin"] == "manual_ui"
    assert det["thesis"]["verification_status"] == "UNVERIFIED"
    assert set(det["thesis"]["verification"].keys()) <= {"probability_meta"}
    assert det["thesis"].get("conviction_score") is None
    assert det["thesis"].get("quant_score") is None
    mismatch = client.post("/api/theses/new/action", json={"action": "create_from_eval", "confirm": True, "ticker": "OTHER", "thesis_payload": {**payload, "ticker": "SPOOF"}})
    assert mismatch.status_code == 400
    huge = client.post("/api/theses/new/action", json={"action": "create_from_eval", "confirm": True, "ticker": "BIG", "thesis_payload": {"ticker": "BIG", "key_thesis": "x" * 20000}})
    assert huge.status_code == 400


def test_theses_ui_static_guards():
    html = Path("ui/index.html").read_text(encoding="utf-8")
    js = Path("ui/app.js").read_text(encoding="utf-8")
    assert 'data-view="theses"' in html
    assert 'id="view-theses"' in html
    assert "v=20261231c" in html or "v=20261231b" in html or "v=20261230" in html
    assert "renderThesesView" in js
    assert "Theses &amp; Sell State" in js or "Theses" in js
    assert "trim_pct" in js and "confirm: true" in js
    assert ".innerHTML" not in js
    assert "renderBenchView" in js and "renderDossierView" in js


def test_run_check_skips_draft_thesis_and_resyncs_stale_status(tmp_path: Path):
    db = tmp_path / "journal.db"
    bt = _seed_bench_position(db, "CCL")
    tstore = ThesisStore(db)
    draft = tstore.create_thesis({**_thesis_payload("CCL"), "status": "DRAFT"})
    assert draft["status"] == "DRAFT"

    # Simulate stale denormalized ACTIVE status + streak=1 from earlier drift
    with bt._connect() as conn:
        conn.execute(
            """
            UPDATE tracked_positions
            SET thesis_id = ?, thesis_status = 'ACTIVE', thesis_status_pending = 'WATCH', thesis_status_streak = 1
            WHERE ticker = 'CCL'
            """,
            (draft["thesis_id"],),
        )
        conn.commit()

    called = {"count": 0}

    def _boom_evaluator(*args, **kwargs):
        called["count"] += 1
        return {"status": "WATCH", "pending_status": "", "streak": 0, "flags": []}

    candles = _make_candles([100.0 + i * 0.1 for i in range(60)])
    out = bt.run_check(
        candle_fetcher=lambda key: (candles, "ok"),
        resolver=lambda tk: f"NSE_EQ|{tk}",
        regime_stance="NEUTRAL",
        as_of=date.fromisoformat(candles[-1]["date"]),
        thesis_evaluator=_boom_evaluator,
    )
    assert out["errors"] == []
    assert called["count"] == 0
    assert tstore.get_thesis(draft["thesis_id"])["status"] == "DRAFT"
    pos = next(p for p in bt.list_positions() if p["ticker"] == "CCL")
    assert pos["thesis_status"] == "DRAFT"
    assert pos["thesis_status_pending"] == ""
    assert pos["thesis_status_streak"] == 0


def test_run_check_guards_illegal_thesis_transition_without_error(tmp_path: Path):
    db = tmp_path / "journal.db"
    bt = _seed_bench_position(db, "AAA")
    tstore = ThesisStore(db)
    active = tstore.create_thesis({**_thesis_payload("AAA"), "status": "ACTIVE"})
    tstore.set_status(active["thesis_id"], "ON_TRACK", reason_code="init", at="2026-12-20T16:00:00")
    with bt._connect() as conn:
        conn.execute(
            "UPDATE tracked_positions SET thesis_id = ?, thesis_status = 'ON_TRACK' WHERE ticker = 'AAA'",
            (active["thesis_id"],),
        )
        conn.commit()

    # ON_TRACK -> ACTIVE is not in LEGAL_TRANSITIONS
    def _illegal_evaluator(*args, **kwargs):
        return {"status": "ACTIVE", "pending_status": "", "streak": 0, "flags": [], "warnings": []}

    candles = _make_candles([100.0 + i * 0.1 for i in range(60)])
    out = bt.run_check(
        candle_fetcher=lambda key: (candles, "ok"),
        resolver=lambda tk: f"NSE_EQ|{tk}",
        regime_stance="NEUTRAL",
        as_of=date.fromisoformat(candles[-1]["date"]),
        thesis_evaluator=_illegal_evaluator,
    )
    assert out["errors"] == []
    assert tstore.get_thesis(active["thesis_id"])["status"] == "ON_TRACK"
    pos = next(p for p in bt.list_positions() if p["ticker"] == "AAA")
    assert pos["thesis_status"] == "ON_TRACK"

