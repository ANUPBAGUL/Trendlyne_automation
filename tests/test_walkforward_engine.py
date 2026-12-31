"""Offline tests for walk-forward OOS engine, costs/slippage & rejection gates."""

from __future__ import annotations

from datetime import date, timedelta

from tl_tools.core import walkforward


def _make_candles(daily_ret_pct: float = 0.0, days: int = 8, start: str = "2026-01-01") -> list[dict]:
    d0 = date.fromisoformat(start)
    out = []
    px = 100.0
    for i in range(days):
        op = px
        close = round(px * (1.0 + daily_ret_pct / 100.0), 3)
        out.append(
            {
                "date": (d0 + timedelta(days=i)).isoformat(),
                "open": op,
                "high": round(max(op, close) * 1.01, 3),
                "low": round(min(op, close) * 0.99, 3),
                "close": close,
                "volume": 1_000_000,
            }
        )
        px = close
    return out


def _sector(i: int) -> str:
    return ["IT", "PHARMA", "AUTO", "METALS", "ENERGY", "FMCG", "REALTY", "TELECOM", "CHEMICALS", "CAPITAL_GOODS", "BANKING", "INSURANCE"][i % 12]


def _signals(n: int, day: str = "2026-01-01") -> list[dict]:
    return [{"date": day, "ticker": f"T{i:02d}", "sector": _sector(i), "score": 8.0} for i in range(n)]


def _flat_bench(n: int = 8) -> list[dict]:
    d0 = date.fromisoformat("2026-01-01")
    return [{"date": (d0 + timedelta(days=i)).isoformat(), "close": 1000.0, "high": 1000.0, "low": 1000.0, "open": 1000.0, "volume": 0} for i in range(n)]


def test_thesis_signals_anchors_recent_truncation_and_ev_tier():
    base_thesis = {
        "thesis_id": "TH-1", "ticker": "AAA", "sector": "IT", "run_date": "2026-01-01",
        "entry_ltp": 100.0, "conviction_score": 8.0,
        "scenarios": [
            {"name": "bear", "target": 85.0},
            {"name": "base", "target": 115.0},
            {"name": "bull", "target": 140.0},
        ],
        "invalidation": [
            {"kind": "price_below", "level": 95.0},
            {"kind": "price_above", "level": 120.0},
        ],
        "exit_rules": [{"kind": "price_below", "level": 92.0}],
    }
    sig = walkforward.build_thesis_signals([base_thesis], {"TH-1": {"ev_confidence": "HIGH"}})
    assert len(sig) == 1
    assert sig[0]["target_px"] == 115.0  # base target, not bull max
    assert sig[0]["stop_px"] == 95.0  # nearest price_below stop only, ignores price_above
    # Base target below entry is an inconsistent long plan -> skipped.
    bad = dict(base_thesis, thesis_id="TH-BAD", scenarios=[
        {"name": "bear", "target": 80.0}, {"name": "base", "target": 95.0}, {"name": "bull", "target": 130.0},
    ])
    assert walkforward.build_thesis_signals([bad]) == []
    # Truncation keeps newest 200, not oldest 200.
    many = [
        dict(base_thesis, thesis_id=f"TH-{i:03d}", ticker=f"T{i:03d}",
             run_date=(date(2026, 1, 1) + timedelta(days=i)).isoformat())
        for i in range(205)
    ]
    kept = walkforward.build_thesis_signals(many)
    assert len(kept) == 200
    assert kept[0]["date"] == (date(2026, 1, 1) + timedelta(days=5)).isoformat()
    # ev_tier excludes LOW confidence signals from trading (not fallback to full size).
    theses20 = [
        dict(base_thesis, thesis_id=f"T{i:02d}", ticker=f"T{i:02d}")
        for i in range(20)
    ]
    ev_map = {f"T{i:02d}": {"ev_confidence": "LOW" if i == 0 else "HIGH"} for i in range(20)}
    res = walkforward.run_thesis_walk_forward(
        theses20, {}, _flat_bench(), journal_ev_by_thesis=ev_map,
        weight_mode="ev_tier", threshold_grid=[{"min_conviction": 0.0}],
    )
    assert res["status"] == "OK" and res["grid"]
    assert res["grid"][0]["excluded_low_confidence"] == 1
    # Zero-weight entries are skipped explicitly, not traded at default size.
    res_zero = walkforward.run_walk_forward(
        _signals(2), {f"T{i:02d}": _make_candles(daily_ret_pct=1.0) for i in range(2)},
        _flat_bench(), horizon_bars=2, in_sample_fraction=0.0,
        weight_pct_by_signal_key={"2026-01-01|T00": 0.0, "2026-01-01|T01": 5.0},
    )
    assert res_zero["skipped_zero_weight"] == 1
    assert all(t["ticker"] != "T00" for t in res_zero["trades"])


def test_walkforward_next_open_fill_costs_and_pass_gate():
    n = 12
    candles = {f"T{i:02d}": _make_candles(daily_ret_pct=3.0, days=8) for i in range(n)}
    res = walkforward.run_walk_forward(
        _signals(n),
        candles,
        _flat_bench(),
        adv_by_ticker={f"T{i:02d}": 200.0 for i in range(n)},
        horizon_bars=2,
        in_sample_fraction=0.0,
        min_trades=5,
        universe_meta={"is_point_in_time": True, "includes_delisted": True},
    )
    assert res["trade_count"] >= 5
    first = res["trades"][0]
    assert first["entry_date"] == "2026-01-02"  # next trading day after signal
    assert first["entry_px"] >= 100.0  # buy slippage applied
    assert first["buy_charges_inr"] > 0 and first["sell_charges_inr"] > 0
    assert first["net_return_pct"] != first["gross_return_pct"]
    assert res["metrics"]["max_drawdown_pct"] >= 0.0
    assert res["gates"]["verdict"] == "PASS", res["gates"]
    assert res["accepted"] is True
    assert res["windows"]


def test_walkforward_ex_top5_winner_driven_rejected():
    n = 10
    candles = {}
    for i in range(n):
        if i == 0:
            # triple by exit day
            candles["T00"] = _make_candles(daily_ret_pct=0.0, days=1) + [
                {"date": "2026-01-02", "open": 100.0, "high": 310.0, "low": 99.0, "close": 300.0, "volume": 1_000_000},
                {"date": "2026-01-03", "open": 300.0, "high": 305.0, "low": 295.0, "close": 300.0, "volume": 1_000_000},
            ]
        else:
            candles[f"T{i:02d}"] = _make_candles(daily_ret_pct=-0.6, days=8)
    res = walkforward.run_walk_forward(
        _signals(n),
        candles,
        _flat_bench(),
        adv_by_ticker={f"T{i:02d}": 200.0 for i in range(n)},
        horizon_bars=2,
        in_sample_fraction=0.0,
        min_trades=5,
        universe_meta={"is_point_in_time": True, "includes_delisted": True},
    )
    assert "EX_TOP5_EDGE_COLLAPSE" in res["gates"]["reasons"], res["gates"]
    assert res["verdict"] == "REJECT"


def test_walkforward_microcap_and_liquidity_gates_and_survivorship():
    n = 10
    candles = {f"T{i:02d}": _make_candles(daily_ret_pct=2.0, days=8) for i in range(n)}
    micro = walkforward.run_walk_forward(
        _signals(n),
        candles,
        _flat_bench(),
        adv_by_ticker={f"T{i:02d}": 0.4 for i in range(n)},
        horizon_bars=2,
        in_sample_fraction=0.0,
        min_trades=5,
        universe_meta={"is_point_in_time": True, "includes_delisted": True},
    )
    assert "MICROCAP_LIQUIDITY" in micro["gates"]["reasons"]
    assert micro["verdict"] == "REJECT"

    # Same good data but missing survivorship metadata -> UNVERIFIED, never PASS
    unver = walkforward.run_walk_forward(
        _signals(n),
        candles,
        _flat_bench(),
        adv_by_ticker={f"T{i:02d}": 200.0 for i in range(n)},
        horizon_bars=2,
        in_sample_fraction=0.0,
        min_trades=5,
        universe_meta=None,
    )
    assert unver["verdict"] == "UNVERIFIED"
    assert "SURVIVORSHIP_UNVERIFIED" in unver["gates"]["reasons"]


def test_walkforward_portfolio_limits_and_in_sample_exclusion():
    n = 20
    candles = {f"T{i:02d}": _make_candles(daily_ret_pct=2.0, days=8) for i in range(n)}
    res = walkforward.run_walk_forward(
        _signals(n),
        candles,
        _flat_bench(),
        adv_by_ticker={f"T{i:02d}": 500.0 for i in range(n)},
        limits={"max_positions": 3, "max_single_weight_pct": 20.0, "max_sector_weight_pct": 100.0, "max_cluster_weight_pct": 100.0, "min_cash_pct": 5.0},
        horizon_bars=2,
        in_sample_fraction=0.0,
        min_trades=1,
        universe_meta={"is_point_in_time": True, "includes_delisted": True},
    )
    assert res["trade_count"] <= 3
    assert res["skipped_limits"] > 0

    # in-sample split excludes earlier signals
    sigs = [{"date": "2026-01-01", "ticker": "T00", "sector": "IT", "score": 8}] + [
        {"date": "2026-01-04", "ticker": f"T{i:02d}", "sector": _sector(i), "score": 8} for i in range(1, 8)
    ]
    res2 = walkforward.run_walk_forward(
        sigs,
        candles,
        _flat_bench(),
        adv_by_ticker={f"T{i:02d}": 500.0 for i in range(n)},
        horizon_bars=2,
        in_sample_fraction=0.25,
        min_trades=1,
    )
    assert res2["in_sample_excluded"] >= 1
    assert res2["oos_start_date"] > "2026-01-01"
    assert all(t["signal_date"] >= res2["oos_start_date"] for t in res2["trades"])


def test_walkforward_oos_metrics_exclude_in_sample_idle_cash():
    """With in_sample_fraction > 0, NAV and benchmark metrics must start at oos_start_date."""
    # 120-day history: first ~60 days are excluded in-sample while benchmark rallies strongly
    d0 = date(2025, 1, 1)
    bench = [
        {"date": (d0 + timedelta(days=i)).isoformat(), "open": 100.0 + i, "high": 101.0 + i, "low": 99.0 + i, "close": 100.0 + i, "volume": 0}
        for i in range(120)
    ]
    candles = {"T00": _make_candles(daily_ret_pct=0.0, days=120, start="2025-01-01")}
    # Force T00 to match benchmark's exact daily gain so excess CAGR should be ~0 (minus small fees), NOT deeply negative!
    candles["T00"] = [
        {"date": b["date"], "open": b["open"], "high": b["high"], "low": b["low"], "close": b["close"], "volume": 1_000_000}
        for b in bench
    ]
    sigs = [
        {"date": (d0 + timedelta(days=i)).isoformat(), "ticker": "T00", "sector": "IT", "score": 8.0}
        for i in (0, 20, 40, 60, 80)
    ]
    res = walkforward.run_walk_forward(
        sigs,
        candles,
        bench,
        adv_by_ticker={"T00": 500.0},
        horizon_bars=15,
        in_sample_fraction=0.5,
        min_trades=1,
        universe_meta={"is_point_in_time": True, "includes_delisted": True},
    )
    assert res["oos_start_date"] == (d0 + timedelta(days=60)).isoformat()
    # Must NOT include the 60 excluded in-sample idle-cash days (periods < 70, NOT ~119!)
    assert res["metrics"]["periods"] < 70
    assert res["metrics"]["years"] < 0.20


def test_annual_volatility_pct_is_percentage_units():
    from tl_tools.core import validation

    # Alternating +1% / -1% daily returns -> annualized vol ~ 15.9% (NOT 0.16)
    pts = []
    px = 100.0
    d0 = date(2026, 1, 1)
    for i in range(40):
        px *= 1.01 if i % 2 == 0 else 0.99
        pts.append(((d0 + timedelta(days=i)).isoformat(), px))
    m = validation.compute_portfolio_metrics(pts)
    assert m["status"] == "OK"
    assert 10.0 <= m["annual_volatility_pct"] <= 25.0
