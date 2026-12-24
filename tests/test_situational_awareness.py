"""Offline tests for Steps 1-3 situational awareness:
- Upstox liquidity (avg_tv_cr_20d), ATR-14 %, 20d swing range, and max gap-down
- Deterministic red flags: LOW_LIQUIDITY, EXTREME_VOLATILITY, SECTOR_CROWDING
- Deterministic position sizing cap (compute_position_sizing_cap + verifier enforcement)
- Invalid stop/invalidation_price check for actionable long setups
- Read-only Tracking Bench exposure brief injection into Commander & Analyst prompts
"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import bench_tracker
import graph
from tl_tools.approved import upstox_data
from tl_tools.core.journal import ResearchJournal
from tl_tools.core.rules import cap_size_tier, check_red_flags, compute_position_sizing_cap
from tl_tools.core.verifier import verify_evaluation


def _make_candles(n: int = 30, base: float = 100.0, vol: float = 200_000.0, spread: float = 1.0, gap_idx: int | None = None):
    d = date(2026, 10, 1)
    out = []
    px = base
    for i in range(n):
        while d.weekday() >= 5:
            d += timedelta(days=1)
        op = px * (0.90 if gap_idx is not None and i == gap_idx else 1.0)
        hi = max(op, px) + spread
        lo = max(1.0, min(op, px) - spread)
        out.append({"date": d.isoformat(), "open": op, "high": hi, "low": lo, "close": px, "volume": vol})
        d += timedelta(days=1)
    return out


def test_upstox_liquidity_atr_swing_and_gap_risk():
    # 200_000 shares * Rs 100 / 1e7 = Rs 2.0 Cr/day
    tech = upstox_data.compute_technicals_from_candles(_make_candles(n=30, base=100.0, vol=200_000.0, spread=2.0, gap_idx=25))
    assert tech["avg_tv_cr_20d"] == 2.0
    assert tech["atr_14_pct"] is not None and tech["atr_14_pct"] >= 4.0
    assert tech["swing_low_20d"] is not None and tech["swing_high_20d"] is not None
    assert tech["max_gap_down_20d_pct"] == -10.0
    assert "TV20d: 2.0Cr" in tech["technicals_summary"]
    assert "ATR14:" in tech["technicals_summary"]


def test_red_flags_and_deterministic_sizing_cap():
    bundle_thin = {
        "metrics": {"Sector": "Metals"},
        "snapshot": {
            "url": "https://trendlyne.com/equity/1/THIN/thin/",
            "upstox_tech": {"ltp": 100.0, "avg_tv_cr_20d": 0.35, "atr_14_pct": 6.2, "max_gap_down_20d_pct": -9.5},
        },
        "book_context": {"sector": "METALS", "sector_bench_count": 3},
    }
    flags = {f["code"]: f["severity"] for f in check_red_flags(bundle_thin)}
    assert flags["LOW_LIQUIDITY"] == "critical"
    assert flags["EXTREME_VOLATILITY"] == "warning"
    assert flags["SECTOR_CROWDING"] == "warning"

    cap_crit = compute_position_sizing_cap(bundle_thin, {"stance": "RISK_ON"}, check_red_flags(bundle_thin))
    assert cap_crit["max_size_tier"] == "NONE"

    bundle_warn = {
        "metrics": {},
        "snapshot": {
            "url": "https://trendlyne.com/equity/2/MID/mid/",
            "upstox_tech": {"ltp": 100.0, "avg_tv_cr_20d": 1.2, "atr_14_pct": 5.5, "max_gap_down_20d_pct": -1.0},
        },
    }
    cap_warn = compute_position_sizing_cap(bundle_warn, {"stance": "RISK_OFF"}, check_red_flags(bundle_warn))
    assert cap_warn["max_size_tier"] == "STARTER"
    assert cap_size_tier("FULL", "STARTER") == "STARTER"
    assert cap_size_tier("STARTER", "HALF") == "STARTER"


def test_verifier_clamps_size_tier_and_flags_bad_invalidation_price():
    bundle = {
        "metrics": {"Durability Score": 85},
        "snapshot": {
            "url": "https://trendlyne.com/equity/10/GOOD/good/",
            "upstox_tech": {"ltp": 500.0, "avg_tv_cr_20d": 25.0, "atr_14_pct": 2.1, "max_gap_down_20d_pct": -1.0},
        },
        "red_flags": [],
    }
    ev = {
        "ticker": "GOOD",
        "conviction_score": 8,
        "recommended_action": "PRIORITY_WATCHLIST",
        "bull_points": ["Durability 85 [screener]"],
        "bear_risks": [],
        "one_line_verdict": "Clean setup",
        "entry_zone": "490-505",
        "invalidation_price": 520.0,  # INVALID: above LTP 500.0 for a long setup!
        "size_tier": "FULL",
    }
    updated, ver = verify_evaluation(ev, bundle, {"screener", "snapshot"}, market_regime={"stance": "RISK_OFF"})
    assert updated["size_tier_cap"] == "HALF"
    assert ver["passed"] is False
    assert any("invalidation_price" in c for c in ver["contradictions"])
    # Downgraded to non-actionable due to contradiction -> size_tier forced to NONE
    assert updated["recommended_action"] != "PRIORITY_WATCHLIST"
    assert updated["size_tier"] == "NONE"


def test_bench_exposure_brief_reaches_commander_and_analyst(tmp_path: Path):
    j_db = tmp_path / "journal.db"
    j = ResearchJournal(j_db)
    j.log_entries(
        "prior",
        [
            {"ticker": "METAL1", "sector": "METALS & MINING", "quality_grade": "A", "action": "TRACK_WAIT_FOR_ENTRY"},
            {"ticker": "METAL2", "sector": "METALS & MINING", "quality_grade": "A", "action": "TRACK_WAIT_FOR_ENTRY"},
            {"ticker": "METAL3", "sector": "METALS & MINING", "quality_grade": "B", "action": "TRACK_WAIT_FOR_ENTRY"},
        ],
    )
    bt = bench_tracker.BenchTracker(j_db)
    bt.sync_from_journal()

    summary = bench_tracker.get_bench_exposure_summary(j_db)
    assert summary["total_active"] == 3
    assert summary["sector_counts"]["METALS & MINING"] == 3
    assert "METALS & MINING(3)" in summary["brief_text"]

    seen = {"cmd": "", "ana": ""}

    class FakeCmd:
        def invoke(self, msgs):
            seen["cmd"] = msgs[1].content
            return graph.CommanderDecision(selected_screener="quality_growth", rank_preset="quality", filter_overrides={}, reasoning="ok")

    class FakeAna:
        def invoke(self, msgs):
            seen["ana"] = msgs[1].content
            return graph.AnalystBatch(
                evaluations=[
                    graph.StockEvaluation(
                        ticker="METAL4",
                        conviction_score=6,
                        bull_points=[],
                        bear_risks=[],
                        recommended_action="TRACK_WAIT_FOR_ENTRY",
                        one_line_verdict="Crowded sector",
                    )
                ]
            )

    app = graph.build_graph(
        screener_fn=lambda *_a, **_kw: [{"ticker": "METAL4", "Sector": "METALS & MINING", "Durability Score": 80, "Valuation Score": 60}],
        snapshot_fn=lambda t: {"ticker": t, "url": f"https://trendlyne.com/equity/4/{t}/m/", "sector": "METALS & MINING"},
        market_pulse_fn=lambda: {"indices": {"NIFTY50": "0.1%"}, "breadth": {"ratio": 1.2}},
        journal_store=j,
        commander_chain=FakeCmd(),
        analyst_chain=FakeAna(),
    )
    res = app.invoke({"user_goal": "Test book context", "attempt": 1, "active_filters": {}}, config={"configurable": {"thread_id": "book_ctx"}})
    assert "Active Bench (3)" in seen["cmd"]
    assert "METALS & MINING(3)" in seen["ana"]
    assert "SECTOR_CROWDING" in seen["ana"]
    assert res["evaluations"][0]["size_tier"] == "NONE"


def test_session_header_commander_guard_critic_context_and_vol_sizing():
    from datetime import datetime, timedelta, timezone
    from tl_tools.core.rules import compute_deterministic_position_plan, format_session_header

    ist = timezone(timedelta(hours=5, minutes=30))
    assert "Intraday Live" in format_session_header(datetime(2026, 10, 20, 11, 0, tzinfo=ist))
    assert "Results Season" in format_session_header(datetime(2026, 10, 20, 11, 0, tzinfo=ist))
    assert "After-Hours (EOD)" in format_session_header(datetime(2026, 12, 24, 22, 30, tzinfo=ist))
    assert "Off-Results Season" in format_session_header(datetime(2026, 12, 24, 22, 30, tzinfo=ist))
    assert "Weekend" in format_session_header(datetime(2026, 12, 26, 12, 0, tzinfo=ist))

    # Deterministic vol/drawdown sizing (zero LLM guessing)
    bundle = {
        "metrics": {},
        "snapshot": {
            "url": "https://trendlyne.com/equity/1/SAFE/safe/",
            "upstox_tech": {"ltp": 100.0, "atr_14_pct": 2.5, "swing_low_20d": 92.0, "avg_tv_cr_20d": 25.0},
        },
        "red_flags": [],
    }
    plan_on = compute_deterministic_position_plan(bundle, {"stance": "RISK_ON"}, [], {"invalidation_price": 90.0})
    assert plan_on["stop_distance_pct"] == 10.0
    assert plan_on["suggested_weight_pct"] == 7.5
    assert plan_on["size_tier"] == "FULL"

    plan_off = compute_deterministic_position_plan(bundle, {"stance": "RISK_OFF"}, [], {"invalidation_price": 90.0})
    assert plan_off["suggested_weight_pct"] == 3.8
    assert plan_off["size_tier"] == "HALF"
    assert "RISK_OFF 0.5x" in plan_off["sizing_basis"]

    # Commander long_term goal overrides a [BREAKOUT] screener even in RISK_ON
    seen_critic = ""

    class FakeBreakoutCmd:
        def invoke(self, _msgs):
            return graph.CommanderDecision(
                selected_screener="momentum_breakout",
                rank_preset="momentum",
                filter_overrides={},
                reasoning="Find long-term compounders for 24m hold",
            )

    class FakeAna:
        def invoke(self, _msgs):
            return graph.AnalystBatch(
                evaluations=[
                    graph.StockEvaluation(
                        ticker="QUALCO",
                        conviction_score=8,
                        bull_points=["Durability 80 [screener]"],
                        bear_risks=[],
                        recommended_action="PRIORITY_WATCHLIST",
                        one_line_verdict="Quality compounder",
                        invalidation_price=90.0,
                    )
                ]
            )

    class FakeCri:
        def invoke(self, msgs):
            nonlocal seen_critic
            seen_critic = msgs[1].content
            return graph.CriticBatch(assessments=[graph.CriticAssessment(ticker="QUALCO", biggest_risk="None", entry_verdict="CONFIRM")])

    app = graph.build_graph(
        screener_fn=lambda *_a, **_kw: [{"ticker": "QUALCO", "Sector": "IT", "Durability Score": 80, "Valuation Score": 60}],
        snapshot_fn=lambda t: {
            "ticker": t,
            "url": f"https://trendlyne.com/equity/1/{t}/q/",
            "sector": "IT",
            "upstox_tech": {"ltp": 100.0, "atr_14_pct": 2.5, "avg_tv_cr_20d": 20.0},
        },
        market_pulse_fn=lambda: {
            "status": "ok",
            "indices": {"NIFTY50": "+0.8%"},
            "breadth": {"advances": 35, "declines": 15, "ratio": 2.33},
            "india_vix": 12.0,
            "fii_dii_net_cr": {"fii": 1500.0, "dii": 500.0},
            "sector_rotation": [
                {"sector": "IT", "ret_1m_pct": 5.0, "pct_vs_dma50": 4.0},
                {"sector": "PHARMA", "ret_1m_pct": 3.0, "pct_vs_dma50": 2.0},
                {"sector": "AUTO", "ret_1m_pct": 1.0, "pct_vs_dma50": 0.5},
                {"sector": "METAL", "ret_1m_pct": -3.0, "pct_vs_dma50": -4.0},
            ],
        },
        commander_chain=FakeBreakoutCmd(),
        analyst_chain=FakeAna(),
        critic_chain=FakeCri(),
    )
    out = app.invoke({"user_goal": "long-term compounders", "horizon": "long_term", "attempt": 1, "active_filters": {}}, config={"configurable": {"thread_id": "cmd_guard_critic"}})
    assert out["selected_screener"] != "momentum_breakout"
    assert any("long_term guardrail overrode breakout" in ln for ln in out["execution_logs"])
    for key in ("surveillance", "upcoming_events", "sector_rotation", "book_context"):
        assert key in seen_critic, f"Missing {key} in Critic prompt!"
    assert "leading" in seen_critic and "METAL" in seen_critic
    assert out["evaluations"][0]["suggested_weight_pct"] is not None



def test_explicit_swing_horizon_ignores_compounder_prose_and_starter_clamps_weight(tmp_path: Path):
    """Explicit horizon='swing_1w' must NOT flip to long_term if LLM prose mentions 'compounder'."""
    from tl_tools.core.rules import compute_deterministic_position_plan
    from tl_tools.approved import market_pulse as mp_mod
    from tl_tools.approved import upstox_data
    from tl_tools.core.cache import TTLCache

    class FakeSwingProseCmd:
        def invoke(self, _msgs):
            return graph.CommanderDecision(
                selected_screener="under_valued",
                rank_preset="value",
                filter_overrides={},
                plan_summary="Find swing compounders breaking out",
            )

    app = graph.build_graph(
        screener_fn=lambda *_a, **_kw: [],
        market_pulse_fn=lambda: {"status": "ok", "indices": {"NIFTY50": "+0.8%"}, "india_vix": 12.0},
        commander_chain=FakeSwingProseCmd(),
    )
    out = app.invoke(
        {"user_goal": "1-week setup", "horizon": "swing_1w", "attempt": 1, "active_filters": {}},
        config={"configurable": {"thread_id": "swing_hz_wins"}},
    )
    assert out["selected_screener"] not in ("under_valued", "backup_value")
    assert any("swing guardrail overrode" in ln for ln in out["execution_logs"])

    # STARTER cap (LOW_LIQUIDITY) must clamp suggested_weight_pct <= 2.9% (never STARTER ~5.6%)
    bundle_liq = {
        "metrics": {},
        "snapshot": {
            "url": "https://trendlyne.com/equity/1/ILLIQ/illiq/",
            "upstox_tech": {"ltp": 100.0, "atr_14_pct": 2.5, "swing_low_20d": 92.0, "avg_tv_cr_20d": 0.5},
        },
        "red_flags": [],
    }
    warn = [{"code": "LOW_LIQUIDITY", "severity": "warning", "detail": "thin volume"}]
    plan_liq = compute_deterministic_position_plan(bundle_liq, {"stance": "RISK_ON"}, warn, {"invalidation_price": 90.0})
    assert plan_liq["size_tier"] == "STARTER"
    assert plan_liq["size_tier_cap"] == "STARTER"
    assert plan_liq["suggested_weight_pct"] <= 2.9

    # Cached market_pulse missing india_vix backfills cleanly via Upstox VIX
    cache = TTLCache(db_path=tmp_path / "mp.db")
    cache.set(mp_mod.CACHE_KEY, {"status": "ok", "indices": {"NIFTY50": "+0.2%"}, "india_vix": None}, ttl_sec=600)
    orig_fetch = upstox_data.fetch_daily_candles
    try:
        upstox_data.fetch_daily_candles = lambda *_a, **_kw: (
            [{"date": f"2026-12-{10+i:02d}", "close": 14.0 + i * 0.2} for i in range(6)],
            "ok",
        )
        mp_out = mp_mod.get_market_pulse(cache=cache)
        assert mp_out["india_vix"] == 15.0
        assert mp_out["india_vix_source"] == "upstox"
        assert mp_out["cache_hit"] is True
        raw_cached = cache.get(mp_mod.CACHE_KEY)
        assert raw_cached["india_vix"] == 15.0
        assert "cache_hit" not in raw_cached
        assert 0 < cache.remaining_ttl(mp_mod.CACHE_KEY) <= 600
    finally:
        upstox_data.fetch_daily_candles = orig_fetch


def test_analyst_prompt_excludes_unsnapshotted_noise_rows():
    seen_prompt = ""

    class FakeAna:
        def invoke(self, msgs):
            nonlocal seen_prompt
            seen_prompt = msgs[1].content
            return graph.AnalystBatch(
                evaluations=[
                    graph.StockEvaluation(
                        ticker="SNAPOK",
                        conviction_score=7,
                        bull_points=["Durability 80 [screener]"],
                        bear_risks=[],
                        recommended_action="TRACK_WAIT_FOR_ENTRY",
                        one_line_verdict="Wait for setup",
                    )
                ]
            )

    class FakeCmd:
        def invoke(self, _msgs):
            return graph.CommanderDecision(selected_screener="quality_growth", rank_preset="quality", filter_overrides={}, reasoning="ok")

    app = graph.build_graph(
        screener_fn=lambda *_a, **_kw: [
            {"ticker": "SNAPOK", "Durability Score": 80, "Valuation Score": 60},
            {"ticker": "NOISECO", "Durability Score": 70, "Valuation Score": 55},
        ],
        snapshot_fn=lambda t: {"ticker": t, "url": f"https://trendlyne.com/equity/1/{t}/s/"} if t == "SNAPOK" else {},
        market_pulse_fn=lambda: {"status": "ok", "indices": {"NIFTY50": "+0.2%"}, "india_vix": 12.5},
        commander_chain=FakeCmd(),
        analyst_chain=FakeAna(),
    )
    app.invoke({"user_goal": "Test trim", "attempt": 1, "active_filters": {}}, config={"configurable": {"thread_id": "trim_noise"}})
    assert "SNAPOK" in seen_prompt
    assert "NOISECO" not in seen_prompt
