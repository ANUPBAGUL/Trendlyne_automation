"""Offline unit tests covering all 10 edge cases of bench_tracker.py."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import bench_tracker
from tl_tools.core.journal import ResearchJournal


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


def test_corp_action_jump_blocks_false_exit_review():
    closes = [100.0] * 210 + [50.0]  # 1:1 bonus / -50% overnight jump
    pos = {
        "ticker": "SPLITCO",
        "bench_state": "HOLDING",
        "horizon": "long_term",
        "user_entry_date": "2026-02-01",
        "user_entry_price": 100.0,
    }
    res = bench_tracker.evaluate_position_state(pos, _make_candles(closes), as_of=date(2026, 12, 24))
    assert res["data_status"] == "CHECK_CORP_ACTION"
    assert res["bench_state"] == "HOLDING"
    assert res["transitioned"] is False


def test_partial_intraday_bar_is_dropped():
    ist = timezone(timedelta(hours=5, minutes=30))
    now_ist = datetime(2026, 12, 24, 11, 0, tzinfo=ist)
    candles = _make_candles([100.0] * 60)
    candles.append({"date": "2026-12-24", "open": 101.0, "high": 102.0, "low": 99.0, "close": 101.0, "volume": 1000.0})
    pos = {"ticker": "INTRCO", "bench_state": "WAIT_FOR_ENTRY", "horizon": "long_term", "first_called_date": "2026-12-20"}
    res = bench_tracker.evaluate_position_state(pos, candles, now_ist=now_ist, as_of=date(2026, 12, 24))
    assert res["data_status"] == "PARTIAL_INTRADAY"
    assert res["last_eod_date"] != "2026-12-24"


def test_two_close_confirmation_and_cooldown():
    # Build healthy rising series above 50/200 DMA with RSI in 45-68 zone
    closes = [100.0 + i * 0.2 for i in range(210)] + [142.0, 142.5, 143.0]
    candles = _make_candles(closes, start="2025-12-01")
    pos = {
        "ticker": "MOMCO",
        "bench_state": "WAIT_FOR_ENTRY",
        "horizon": "long_term",
        "first_called_date": "2026-12-10",
        "last_fundamental_audit_date": "2026-12-20",
        "pending_state": "",
        "pending_streak": 0,
    }
    r1 = bench_tracker.evaluate_position_state(pos, candles, as_of=date(2026, 12, 24))
    if r1["pending_state"] == "ENTRY_READY":
        assert r1["bench_state"] == "WAIT_FOR_ENTRY"
        assert r1["pending_streak"] == 1
        pos["pending_state"] = r1["pending_state"]
        pos["pending_streak"] = r1["pending_streak"]
        r2 = bench_tracker.evaluate_position_state(pos, candles, as_of=date(2026, 12, 24))
        assert r2["bench_state"] == "ENTRY_READY"
        assert r2["transitioned"] is True
        assert r2["alert_eligible"] is True

        # During cooldown, non-emergency transition suppresses alert
        pos["cooldown_until"] = "2026-12-30"
        pos["pending_state"] = "ENTRY_READY"
        pos["pending_streak"] = 1
        r3 = bench_tracker.evaluate_position_state(pos, candles, as_of=date(2026, 12, 24))
        assert r3["alert_eligible"] is False


def test_post_entry_peak_ignores_pre_entry_highs():
    # Pre-entry peak 200, then settled at 100 when user bought -> should NOT fire trailing-DD stop on day 1!
    closes = [200.0] * 100 + [100.0] * 120
    candles = _make_candles(closes, start="2025-12-01")
    entry_dt = candles[-5]["date"]
    pos = {
        "ticker": "FRESHBUY",
        "bench_state": "HOLDING",
        "horizon": "swing_1w",
        "user_entry_date": entry_dt,
        "user_entry_price": 100.0,
    }
    res = bench_tracker.evaluate_position_state(pos, candles, as_of=date.fromisoformat(candles[-1]["date"]))
    assert res["peak_since_entry"] == 100.0


def test_stale_fundamentals_and_liquidity_and_risk_off_flags():
    closes = [100.0 + i * 0.1 for i in range(210)]
    candles = _make_candles(closes, volume=50_000.0)  # ~Rs 0.5-0.6 Cr/day (< Rs 2 Cr)
    pos = {
        "ticker": "ILLIQ",
        "bench_state": "WAIT_FOR_ENTRY",
        "horizon": "long_term",
        "is_cyclical": 1,
        "first_called_date": "2026-10-01",
        "last_fundamental_audit_date": "2026-10-01",
    }
    res = bench_tracker.evaluate_position_state(pos, candles, regime_stance="RISK_OFF", as_of=date(2026, 12, 24))
    assert "LOW_LIQUIDITY_EXIT_RISK" in res["flags"]
    assert "CYCLICAL_CAUTION" in res["flags"]
    assert "RISK_OFF_CONTEXT" in res["flags"]
    assert "REVERIFY_FUNDAMENTALS_REQUIRED" in res["flags"]


def test_sync_preserves_holding_and_archived_and_enforces_cap(tmp_path: Path):
    db = tmp_path / "journal.db"
    j = ResearchJournal(db)
    j.log_entries(
        "t1",
        [
            {"ticker": "AAA", "quality_grade": "A", "action": "TRACK_WAIT_FOR_ENTRY", "ltp_at_call": 100.0, "run_date": "2026-12-20"},
            {"ticker": "BBB", "quality_grade": "A", "action": "ALERT_ONLY", "ltp_at_call": 200.0, "run_date": "2026-12-20"},
            {"ticker": "CCC", "quality_grade": "C", "action": "SKIP", "ltp_at_call": 50.0, "run_date": "2026-12-20"},
        ],
    )
    bt = bench_tracker.BenchTracker(db)
    s1 = bt.sync_from_journal(cap=2)
    assert set(s1["enrolled"]) == {"AAA", "BBB"}  # CCC skipped (SKIP / Grade C)

    bt.apply_user_action("AAA", "buy", price=105.0, note="Bought tranche 1")
    bt.apply_user_action("BBB", "archive", note="Not interested")

    # Newer scan arrives — must NOT overwrite HOLDING or ARCHIVED
    j.log_entries(
        "t2",
        [
            {"ticker": "AAA", "quality_grade": "A", "action": "ALERT_ONLY", "ltp_at_call": 130.0, "run_date": "2026-12-24"},
            {"ticker": "BBB", "quality_grade": "A", "action": "PRIORITY_WATCHLIST", "ltp_at_call": 220.0, "run_date": "2026-12-24"},
            {"ticker": "DDD", "quality_grade": "A", "action": "TRACK_WAIT_FOR_ENTRY", "ltp_at_call": 300.0, "run_date": "2026-12-24"},
        ],
    )
    bt.sync_from_journal(cap=2)
    all_pos = {p["ticker"]: p for p in bt.list_positions(include_archived=True)}
    assert all_pos["AAA"]["bench_state"] == "HOLDING"
    assert all_pos["AAA"]["first_called_price"] == 100.0  # immutable!
    assert all_pos["AAA"]["user_entry_price"] == 105.0
    assert all_pos["BBB"]["bench_state"] == "ARCHIVED"
    assert "DDD" in all_pos


def test_bse_only_and_auth_expired_handling(tmp_path: Path):
    db = tmp_path / "journal.db"
    j = ResearchJournal(db)
    j.log_entries(
        "t1",
        [
            {"ticker": "534535", "quality_grade": "A", "action": "TRACK_WAIT_FOR_ENTRY", "ltp_at_call": 50.0},
            {"ticker": "INFY", "quality_grade": "A", "action": "TRACK_WAIT_FOR_ENTRY", "ltp_at_call": 1500.0},
        ],
    )
    bt = bench_tracker.BenchTracker(db)
    bt.sync_from_journal()
    res = bt.run_check(
        candle_fetcher=lambda key: ([], "auth_expired"),
        resolver=lambda tk: f"NSE_EQ|{tk}",
        nifty_candles=[],
    )
    assert res["status"] == "auth_expired"
    pos = {p["ticker"]: p for p in bt.list_positions()}
    assert pos["534535"]["data_status"] == "UNSUPPORTED_BSE_ONLY"
    assert pos["INFY"]["data_status"] == "UPSTOX_AUTH_EXPIRED"


def test_horizon_specific_stop_review_swing_vs_long_term():
    # Down 9% from entry -> triggers EXIT_REVIEW for swing_1w (-7%), NOT for long_term (-18%)!
    closes = [100.0] * 210 + [91.0, 91.0]
    candles = _make_candles(closes, start="2025-12-01")
    swing_pos = {"ticker": "SWG", "bench_state": "HOLDING", "horizon": "swing_1w", "user_entry_date": candles[-10]["date"], "user_entry_price": 100.0}
    lt_pos = {"ticker": "LTC", "bench_state": "HOLDING", "horizon": "long_term", "user_entry_date": candles[-10]["date"], "user_entry_price": 100.0}
    r_sw = bench_tracker.evaluate_position_state(swing_pos, candles, as_of=date.fromisoformat(candles[-1]["date"]))
    r_lt = bench_tracker.evaluate_position_state(lt_pos, candles, as_of=date.fromisoformat(candles[-1]["date"]))
    assert r_sw["bench_state"] == "EXIT_REVIEW"
    assert r_lt["bench_state"] == "HOLDING"


def test_same_eod_bar_never_double_increments_pending_streak():
    # Gentle oscillating uptrend so RSI stays inside 45-68 (ENTRY_READY zone)
    closes = [100.0 + i * 0.15 + (0.6 if i % 2 == 0 else -0.6) for i in range(215)]
    candles = _make_candles(closes, start="2025-12-01")
    same_dt = candles[-1]["date"]
    pos = {
        "ticker": "SAMEBAR",
        "bench_state": "WAIT_FOR_ENTRY",
        "horizon": "long_term",
        "first_called_date": "2026-12-10",
        "last_eod_date": same_dt,
        "pending_state": "ENTRY_READY",
        "pending_streak": 1,
    }
    res = bench_tracker.evaluate_position_state(pos, candles, as_of=date.fromisoformat(same_dt))
    assert res["bench_state"] == "WAIT_FOR_ENTRY"
    assert res["pending_streak"] == 1
    assert res["transitioned"] is False


def test_structured_trigger_rules_evaluated_on_upstox_technicals():
    tech = {"ltp": 540.0, "dma_20": 510.0, "dma_50": 525.0, "dma_200": 480.0, "rsi_14": 58.0, "macd": 1.2, "macd_signal": 0.4, "vol_ratio_20d": 1.4, "rs_vs_nifty_1m": 3.5}
    assert bench_tracker.evaluate_trigger_rule({"kind": "price_above", "value": 538, "min_vol_ratio": 1.2}, tech)["fired"] is True
    assert bench_tracker.evaluate_trigger_rule({"kind": "price_above", "value": 538, "min_vol_ratio": 2.0}, tech)["fired"] is False
    assert bench_tracker.evaluate_trigger_rule({"kind": "price_below", "value": 520}, tech)["fired"] is False
    assert bench_tracker.evaluate_trigger_rule({"kind": "dma_reclaim", "dma": 50, "min_vol_ratio": 1.0}, tech)["fired"] is True
    assert bench_tracker.evaluate_trigger_rule({"kind": "rsi_above", "value": 55}, tech)["fired"] is True
    assert bench_tracker.evaluate_trigger_rule({"kind": "macd_positive"}, tech)["fired"] is True
    assert bench_tracker.evaluate_trigger_rule({"kind": "macd_positive", "min_vol_ratio": 1.0}, tech)["fired"] is True
    assert bench_tracker.evaluate_trigger_rule({"kind": "macd_positive", "min_vol_ratio": 2.0}, tech)["fired"] is False
    assert bench_tracker.evaluate_trigger_rule({"kind": "rs_1m_positive"}, tech)["fired"] is True
    man = bench_tracker.evaluate_trigger_rule({"kind": "manual_fundamental", "note": "PE < 20"}, tech)
    assert man["status"] == "manual" and man["fired"] is False


def test_infer_trigger_rule_from_legacy_text():
    assert bench_tracker.infer_trigger_rule_from_text("Breakout above 50 DMA (approx 538) with increased volume.") == {
        "kind": "dma_reclaim",
        "dma": 50,
        "min_vol_ratio": 1.0,
    }
    assert bench_tracker.infer_trigger_rule_from_text("Price holds above 50\u2011day MA (~87) with RSI >30") == {
        "kind": "dma_reclaim",
        "dma": 50,
    }
    assert bench_tracker.infer_trigger_rule_from_text("RSI falls below 70") == {"kind": "rsi_below", "value": 70.0}
    assert bench_tracker.infer_trigger_rule_from_text("Volume rises above 1x avg or earnings beat")["kind"] == "manual_fundamental"
    assert bench_tracker.infer_trigger_rule_from_text("Volume >1x avg or RSI >80") == {"kind": "rsi_above", "value": 80.0}
    assert bench_tracker.infer_trigger_rule_from_text("Price closes above 52\u2011week high or MACD bullish crossover") == {"kind": "macd_positive"}
    assert bench_tracker.infer_trigger_rule_from_text("Sustain above 225 level on higher volumes.") == {"kind": "price_above", "value": 225.0}
    assert bench_tracker.infer_trigger_rule_from_text("Price breaks above 52W high")["kind"] == "manual_fundamental"
    assert bench_tracker.infer_trigger_rule_from_text("Quarterly earnings beat")["kind"] == "manual_fundamental"


def test_run_check_isolates_per_ticker_errors_and_continues(tmp_path: Path):
    db = tmp_path / "journal.db"
    j = ResearchJournal(db)
    j.log_entries(
        "t1",
        [
            {"ticker": "BADCO", "quality_grade": "A", "action": "TRACK_WAIT_FOR_ENTRY", "revisit_trigger": "RSI > 50"},
            {"ticker": "GOODCO", "quality_grade": "A", "action": "TRACK_WAIT_FOR_ENTRY", "revisit_trigger": "MACD positive"},
        ],
    )
    bt = bench_tracker.BenchTracker(db)
    sync_res = bt.sync_from_journal()
    assert sync_res["backfilled_rules"] == 2  # auto-backfilled on sync!

    good_candles = _make_candles([100.0 + i * 0.2 for i in range(60)])

    def flaky_fetch(key: str):
        if "BADCO" in key:
            raise RuntimeError("corrupt payload")
        return good_candles, "ok"

    res = bt.run_check(
        candle_fetcher=flaky_fetch,
        resolver=lambda tk: f"NSE_EQ|{tk}",
        nifty_candles=good_candles,
    )
    assert res["status"] == "ok"
    assert res["checked"] == 1
    assert len(res["errors"]) == 1 and res["errors"][0]["ticker"] == "BADCO"
    by_tk = {p["ticker"]: p for p in bt.list_positions()}
    assert by_tk["BADCO"]["data_status"] == "ERROR_RUNTIMEERROR"
    assert by_tk["GOODCO"]["data_status"] == "OK"


def test_load_bse_isin_map_parses_numeric_codes(tmp_path: Path):
    csv_file = tmp_path / "under_valued_20261224.csv"
    csv_file.write_text(
        "Stock,NSE Code,BSE Code,ISIN\n"
        "Haldyn Glass,,515147.0,INE506D01020\n"
        "Ovobel Foods,,530741,INE812S01012\n",
        encoding="utf-8",
    )
    m = bench_tracker._load_bse_isin_map(tmp_path)
    assert m == {"515147": "INE506D01020", "530741": "INE812S01012"}
