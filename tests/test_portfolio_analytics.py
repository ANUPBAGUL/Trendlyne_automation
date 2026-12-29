"""Offline tests for Phase 6 portfolio schema, proxy benchmark & deterministic analytics."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tl_tools.core import benchmark, portfolio, portfolio_analytics as pa
from tl_tools.core.portfolio import (
    get_ticker_portfolio_context,
    load_portfolio,
    save_portfolio,
    update_holding_optional_fields,
)


def _portfolio_payload(**over):
    base = {
        "total_capital_inr": 1_000_000,
        "risk_per_trade_pct": 0.75,
        "max_single_weight_pct": 10.0,
        "max_sector_weight_pct": 25.0,
        "max_positions": 15,
        "min_cash_pct": 10.0,
        "max_correlation_cluster_pct": 35.0,
        "max_portfolio_heat_pct": 4.0,
        "holdings": [
            {
                "ticker": "TCS", "sector": "IT", "weight_pct": 4.0, "qty": 10,
                "avg_price": 100.0, "stop_price": 90.0, "entry_date": "2026-11-10",
                "thesis_id": "TH-1", "correlation_group": "IT_SERVICES",
            },
            {
                "ticker": "INFY", "sector": "IT", "weight_pct": 4.0, "qty": 20,
                "avg_price": 50.0, "stop_price": 45.0, "entry_date": "2026-11-12",
                "thesis_id": "TH-1",
            },
        ],
    }
    base.update(over)
    return base


def _position(**over):
    base = {
        "ticker": "TCS", "track_mode": "paper", "bench_state": "HOLDING",
        "qty": 10.0, "avg_cost": 100.0, "last_ltp": 110.0, "last_eod_date": "2026-12-29",
        "realized_pnl_inr": 0.0, "unrealized_pnl_inr": 100.0, "pnl_pct": 10.0,
        "benchmark_entry_px": 100.0, "thesis_id": "TH-1", "thesis_status": "WATCH",
        "thesis_flags": [], "flags": [], "user_entry_date": "2026-11-10",
        "first_called_price": 80.0, "user_entry_price": 100.0,
    }
    base.update(over)
    return base


def _benchmark_ctx(price=110.0, **over):
    base = {
        "symbol": "NIFTY500_PROXY", "is_tri": False,
        "basis": "upstox_nifty500_price_index_cached",
        "price": price, "date": "2026-12-29", "source": "cache",
        "cache_age_hours": 1.0, "warning": pa.NIFTY500_PROXY_WARNING, "errors": [],
    }
    base.update(over)
    return base


def _thesis(thesis_id="TH-1", ticker="TCS", **over):
    base = {
        "thesis_id": thesis_id, "ticker": ticker, "status": "ACTIVE", "horizon": "long_term",
        "entry_ltp": 100.0, "verification_status": "VERIFIED",
        "verification": {"coverage_pct": 80.0},
        "scenarios": [
            {"name": "bear", "probability": 25.0, "target": 100.0},
            {"name": "base", "probability": 50.0, "target": 124.0},
            {"name": "bull", "probability": 25.0, "target": 136.0},
        ],
    }
    base.update(over)
    return base


def test_portfolio_optional_fields_backcompat_save_and_patch(tmp_path: Path):
    # Legacy file without optional fields keeps existing loader numbers unchanged.
    legacy = tmp_path / "legacy.json"
    legacy.write_text(json.dumps({
        "total_capital_inr": 1000000, "risk_per_trade_pct": 0.75,
        "max_single_weight_pct": 10.0, "max_sector_weight_pct": 25.0,
        "max_positions": 10, "min_cash_pct": 10.0,
        "holdings": [
            {"ticker": "tcs", "sector": "IT", "value_inr": 120000},
            {"ticker": "INFY", "sector": "it", "value_inr": 110000},
        ],
    }), encoding="utf-8")
    p = load_portfolio(legacy)
    assert p["held_count"] == 2
    assert p["holding_weights_pct"] == {"TCS": 12.0, "INFY": 11.0}
    assert p["sector_weights_pct"] == {"IT": 23.0}
    assert p["invested_pct"] == 23.0 and p["cash_pct"] == 77.0 and p["deployable_cash_pct"] == 67.0
    assert p["holdings"][0]["entry_date"] is None
    assert p["holdings"][0]["stop_price"] is None
    assert p["holdings"][0]["thesis_id"] == ""
    assert p["holdings"][0]["correlation_group"] == "IT"
    assert p["holdings"][0]["correlation_group_is_manual"] is False
    assert p["holdings_by_ticker"]["TCS"]["weight_pct"] == 12.0

    # Optional fields load, validate and persist; explicit correlation group overrides sector cluster.
    fp = tmp_path / "pf.json"
    save_portfolio(_portfolio_payload(), path=fp)
    loaded = load_portfolio(fp)
    tcs = loaded["holdings_by_ticker"]["TCS"]
    assert tcs["entry_date"] == "2026-11-10"
    assert tcs["stop_price"] == 90.0
    assert tcs["thesis_id"] == "TH-1"
    assert tcs["correlation_group"] == "IT_SERVICES"
    assert tcs["correlation_group_is_manual"] is True
    infy = loaded["holdings_by_ticker"]["INFY"]
    assert infy["correlation_group"] == "IT"
    assert infy["correlation_group_is_manual"] is False
    assert "IT_SERVICES" in loaded["cluster_weights_pct"]
    assert loaded["thesis_ids"] == ["TH-1"]
    assert loaded["schema_version"] == 2
    # stop_price = 90 on avg 100 gives 10% risk; INFY 45 on 50 gives 10% -> weighted heat 0.8%
    assert loaded["open_heat_pct"] == pytest.approx(0.8, abs=1e-6)

    # Invalid optional values are dropped with explicit loader errors, never fabricated.
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({
        "holdings": [
            {"ticker": "ABC", "sector": "IT", "weight_pct": 5.0, "entry_date": "2099-01-01",
             "stop_price": -2, "thesis_id": "bad id!", "correlation_group": "bad@@group"},
            {"ticker": "ABC", "sector": "IT", "weight_pct": 5.0, "thesis_id": "TH-OK"},
        ],
    }), encoding="utf-8")
    bp = load_portfolio(bad)
    assert bp["holdings"][0]["entry_date"] is None and bp["holdings"][0]["stop_price"] is None
    assert bp["holdings"][0]["thesis_id"] == ""
    assert bp["holdings"][0]["correlation_group_is_manual"] is True
    assert bp["holdings"][0]["correlation_group"] == "BADGROUP"
    assert any("entry_date" in e for e in bp["errors"])
    assert any("stop_price" in e for e in bp["errors"])
    assert any("thesis_id" in e for e in bp["errors"])
    assert bp["holding_weights_pct"]["ABC"] == 10.0  # duplicate weights aggregate
    assert "ABC" in bp["holdings_by_ticker"]

    # Trailing stop above cost is allowed but does not fabricate risk/heat.
    trail = tmp_path / "trail.json"
    trail.write_text(json.dumps({"holdings": [
        {"ticker": "TCS", "sector": "IT", "weight_pct": 10.0, "avg_price": 100.0, "stop_price": 120.0}
    ]}), encoding="utf-8")
    tp = load_portfolio(trail)
    assert tp["holdings"][0]["stop_price"] == 120.0
    assert tp["holdings"][0]["risk_pct"] is None
    assert tp["heat_incomplete"] is True

    # Narrow patch preserves unknown keys and other holdings; rejects corrupt JSON.
    patch_fp = tmp_path / "patch.json"
    patch_fp.write_text(json.dumps({
        "schema_version": 2, "custom_top": "keep-me",
        "holdings": [{"ticker": "TCS", "sector": "IT", "weight_pct": 4.0, "custom_holding": 7}],
    }), encoding="utf-8")
    updated = update_holding_optional_fields("tcs", {"entry_date": "2026-11-10", "stop_price": 95.0, "thesis_id": "TH-9", "correlation_group": "IT_SERVICES"}, path=patch_fp)
    assert updated["holdings_by_ticker"]["TCS"]["stop_price"] == 95.0
    raw = json.loads(patch_fp.read_text(encoding="utf-8"))
    assert raw["custom_top"] == "keep-me"
    assert raw["holdings"][0]["custom_holding"] == 7
    assert raw["holdings"][0]["thesis_id"] == "TH-9"
    cleared = update_holding_optional_fields("TCS", {"entry_date": None, "stop_price": None, "thesis_id": "", "correlation_group": None}, path=patch_fp)
    assert cleared["holdings_by_ticker"]["TCS"]["entry_date"] is None
    assert cleared["holdings_by_ticker"]["TCS"]["stop_price"] is None
    assert cleared["holdings_by_ticker"]["TCS"]["thesis_id"] == ""
    assert cleared["holdings_by_ticker"]["TCS"]["correlation_group"] == "IT"
    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError):
        update_holding_optional_fields("TCS", {"thesis_id": "TH-1"}, path=corrupt)
    assert corrupt.read_text(encoding="utf-8") == "{not json"
    with pytest.raises(FileNotFoundError):
        update_holding_optional_fields("TCS", {"thesis_id": "TH-1"}, path=tmp_path / "missing.json")
    with pytest.raises(KeyError):
        update_holding_optional_fields("NOPE", {"thesis_id": "TH-1"}, path=patch_fp)


def test_benchmark_proxy_close_is_cache_only_and_honest(tmp_path: Path, monkeypatch):
    cache = tmp_path / "nifty500.json"
    cache.write_text(json.dumps({
        "fetched_at": "2026-12-29T08:00:00", "status": "ok",
        "candles": [
            {"date": "2026-12-26", "close": 24000.0},
            {"date": "2026-12-28", "close": 24100.0},
            {"date": "2026-12-29", "close": 24250.0},
        ],
    }), encoding="utf-8")
    # No network refresh function may be called from this reader.
    monkeypatch.setattr(benchmark, "refresh_nifty500_benchmark", lambda *a, **k: (_ for _ in ()).throw(AssertionError("network")))
    res = benchmark.read_nifty500_proxy_close("2026-12-29", cache_path=cache)
    assert res["price"] == 24250.0 and res["date"] == "2026-12-29"
    assert res["is_tri"] is False and res["source"] == "cache"
    assert res["basis"] == "upstox_nifty500_price_index_cached"
    assert "not official TRI" in res["warning"] or "price-index proxy" in res["warning"]
    assert res["cache_age_hours"] is not None
    weekend = benchmark.read_nifty500_proxy_close("2026-12-27", cache_path=cache)
    assert weekend["price"] == 24000.0 and weekend["date"] == "2026-12-26"
    missing = benchmark.read_nifty500_proxy_close("2026-12-29", cache_path=tmp_path / "missing.json")
    assert missing["price"] is None and missing["source"] == "unavailable"
    assert missing["is_tri"] is False and missing["warning"]
    stale_cache = tmp_path / "stale.json"
    stale_cache.write_text(json.dumps({
        "fetched_at": "2026-12-20T08:00:00",
        "candles": [{"date": "2026-12-19", "close": 23000.0}],
    }), encoding="utf-8")
    stale = benchmark.read_nifty500_proxy_close("2026-12-29", cache_path=stale_cache)
    assert stale["price"] == 23000.0 and (stale.get("cache_age_hours") or 0) > 24
    tz_cache = tmp_path / "tz.json"
    tz_cache.write_text(json.dumps({
        "fetched_at": "2026-12-29T08:00:00+05:30",
        "candles": [{"date": "2026-12-29", "close": 24300.0}],
    }), encoding="utf-8")
    tz = benchmark.read_nifty500_proxy_close("2026-12-29", cache_path=tz_cache)
    assert tz["price"] == 24300.0 and tz["cache_age_hours"] is not None
    bad_cache = tmp_path / "bad_ts.json"
    bad_cache.write_text(json.dumps({"fetched_at": "not-a-date", "candles": [{"date": "2026-12-29", "close": 24400.0}]}), encoding="utf-8")
    bad_ts = benchmark.read_nifty500_proxy_close("2026-12-29", cache_path=bad_cache)
    assert bad_ts["price"] == 24400.0 and bad_ts["cache_age_hours"] is None
    assert "unparseable" in bad_ts["warning"]


def test_replay_fills_fee_avg_realized_dedupe_and_oversell():
    fills = [
        {"fill_id": "F1", "ticker": "TCS", "side": "BUY", "qty": 10, "price": 100, "fees_inr": 10, "book": "paper", "trade_date": "2026-11-01", "created_at": "2026-11-01T10:00:00"},
        {"fill_id": "F2", "ticker": "TCS", "side": "BUY", "qty": 4, "price": 120, "fees_inr": 4, "book": "paper", "trade_date": "2026-11-02", "created_at": "2026-11-02T10:00:00"},
        {"fill_id": "F2", "ticker": "TCS", "side": "BUY", "qty": 4, "price": 120, "fees_inr": 4, "book": "paper", "trade_date": "2026-11-02", "created_at": "2026-11-02T10:00:00"},
        {"fill_id": "F3", "ticker": "TCS", "side": "SELL", "qty": 4, "price": 130, "fees_inr": 2, "book": "paper", "trade_date": "2026-11-05", "created_at": "2026-11-05T10:00:00"},
        {"fill_id": "F4", "ticker": "TCS", "side": "SELL", "qty": 999, "price": 130, "fees_inr": 0, "book": "paper", "trade_date": "2026-11-06", "created_at": "2026-11-06T10:00:00"},
        {"fill_id": "F5", "ticker": "TCS", "side": "BUY", "qty": 1, "price": 100, "fees_inr": 0, "book": "real", "trade_date": "2026-11-07", "created_at": "2026-11-07T10:00:00"},
    ]
    res = pa.replay_fills(fills, book="paper")
    tcs = res["tickers"]["TCS"]
    assert res["fills_skipped"] >= 1
    assert tcs["qty"] == pytest.approx(10.0)  # 10 + 4 - 4
    expected_avg = (10 * 100 + 10 + 4 * 120 + 4) / 14.0
    assert tcs["avg_cost"] == pytest.approx(expected_avg, abs=1e-4)
    # Partial sell realized uses avg before sale and subtracts fee.
    assert tcs["realized_pnl_inr"] == pytest.approx(4 * (130 - expected_avg) - 2, abs=0.01)
    assert tcs["fees_paid_inr"] == pytest.approx(16.0)
    assert any("LEDGER_INCONSISTENT" in str(i) for i in res["issues"])
    assert tcs["qty"] is None or tcs.get("invalid") is True


def test_paper_book_realized_unrealized_missing_price_real_and_mismatch(tmp_path: Path):
    fp = tmp_path / "pf.json"
    save_portfolio(_portfolio_payload(), path=fp)
    pf = load_portfolio(fp)
    pos = [
        _position(),
        _position(ticker="INFY", qty=20.0, avg_cost=50.0, last_ltp=55.0, realized_pnl_inr=100.0,
                  unrealized_pnl_inr=100.0, pnl_pct=10.0, thesis_id="TH-1"),
        _position(ticker="REALX", track_mode="real", qty=5.0, avg_cost=10.0, last_ltp=12.0),
    ]
    fills = [
        {"fill_id": "F1", "ticker": "TCS", "side": "BUY", "qty": 10, "price": 100, "fees_inr": 0, "book": "paper", "trade_date": "2026-11-01"},
        {"fill_id": "F2", "ticker": "INFY", "side": "BUY", "qty": 20, "price": 50, "fees_inr": 0, "book": "paper", "trade_date": "2026-11-01"},
        {"fill_id": "F3", "ticker": "INFY", "side": "SELL", "qty": 10, "price": 60, "fees_inr": 0, "book": "paper", "trade_date": "2026-11-02"},
    ]
    out = pa.paper_book_summary(pos, fills=fills, portfolio=pf, benchmark_ctx=_benchmark_ctx(), as_of="2026-12-29")
    book = out["paper_book"]
    assert book["positions_count"] == 2 and book["open_positions"] == 2
    assert book["excluded_real_positions"] == 1
    assert book["open_cost_basis_inr"] == 2000.0
    assert book["open_market_value_inr"] == 2200.0
    assert book["unrealized_pnl_inr"] == 200.0
    assert book["realized_pnl_inr"] == 100.0
    assert book["total_pnl_inr"] == 300.0
    assert book["return_pct"] == pytest.approx(10.0)
    assert book["bench_ret_pct"] == pytest.approx(10.0)
    assert book["alpha_pct"] == pytest.approx(0.0)
    assert book["fees_paid_inr"] == 0.0 and book["total_buy_notional_inr"] == 2000.0
    assert book["realized_basis"] == "fills_ledger"
    rows = {r["ticker"]: r for r in out["positions"]}
    assert rows["TCS"]["market_value_i"] == 1100.0
    assert rows["TCS"]["benchmark_ret_pct"] == pytest.approx(10.0)
    assert rows["REALX"]["excluded_from_paper_book"] is True

    # Missing LTP: no price => None totals + explicit flag (never first_called_price).
    missing = pa.paper_book_summary([_position(ticker="MIS", last_ltp=None, first_called_price=50.0)], portfolio=pf, benchmark_ctx=_benchmark_ctx())
    mb = missing["paper_book"]
    assert mb["open_market_value_inr"] is None and mb["unrealized_pnl_inr"] is None
    assert mb["pricing_complete"] is False and "MIS" in mb["unpriced_tickers"]
    assert any("MISSING_PRICE" in f for f in mb["flags"])
    assert missing["positions"][0]["ltp"] is None and missing["positions"][0]["unrealized_pnl_inr"] is None

    # Stored realized differs from fills replay: keep stored, flag mismatch, never sum both.
    mismatch = pa.paper_book_summary(
        [_position(ticker="INFY", qty=20.0, avg_cost=50.0, last_ltp=55.0, realized_pnl_inr=500.0, pnl_pct=10.0)],
        fills=[{"fill_id": "F2", "ticker": "INFY", "side": "BUY", "qty": 20, "price": 50, "fees_inr": 0, "book": "paper", "trade_date": "2026-11-01"},
               {"fill_id": "F3", "ticker": "INFY", "side": "SELL", "qty": 10, "price": 60, "fees_inr": 0, "book": "paper", "trade_date": "2026-11-02"}],
        portfolio=pf, benchmark_ctx=_benchmark_ctx(),
    )
    assert mismatch["paper_book"]["realized_pnl_inr"] == 500.0
    assert mismatch["paper_book"]["realized_basis"] == "position_field"
    assert any("REALIZED_LEDGER_MISMATCH" in f for f in mismatch["paper_book"]["flags"])

    # Corporate-action guard uses stored chain-linked P&L, never raw qty*(ltp-avg).
    ca = pa.paper_book_summary(
        [_position(ticker="TCS", qty=10.0, avg_cost=100.0, last_ltp=50.0, unrealized_pnl_inr=42.0, pnl_pct=5.0,
                   thesis_flags=["CORP_ACTION_ADJUST_NEEDED"])],
        portfolio=pf, benchmark_ctx=_benchmark_ctx(),
    )
    ca_row = ca["positions"][0]
    assert ca_row["unrealized_pnl_inr"] == 42.0 and ca_row["pnl_basis"] == "stored_chain_linked_corp_action"
    assert "CORP_ACTION_ADJUST_NEEDED" in ca_row["flags"]
    ca_none = pa.paper_book_summary(
        [_position(ticker="TCS", qty=10.0, avg_cost=100.0, last_ltp=50.0, unrealized_pnl_inr=None, pnl_pct=None,
                   thesis_flags=["CORP_ACTION_ADJUST_NEEDED"])],
        portfolio=pf, benchmark_ctx=_benchmark_ctx(),
    )
    assert ca_none["positions"][0]["unrealized_pnl_inr"] is None


def test_thesis_attribution_ev_aggregation_and_scenario_heat(tmp_path: Path):
    fp = tmp_path / "pf.json"
    save_portfolio(_portfolio_payload(), path=fp)
    pf = load_portfolio(fp)
    pos = [
        _position(),
        _position(ticker="INFY", qty=20.0, avg_cost=50.0, last_ltp=55.0, realized_pnl_inr=100.0,
                  unrealized_pnl_inr=100.0, pnl_pct=10.0, thesis_id="TH-1"),
        _position(ticker="UNL", qty=5.0, avg_cost=20.0, last_ltp=22.0, realized_pnl_inr=0.0,
                  unrealized_pnl_inr=10.0, pnl_pct=10.0, thesis_id="", thesis_status="", benchmark_entry_px=None),
    ]
    theses = [
        _thesis("TH-1", "TCS"),
        _thesis("TH-2", "XYZ", status="WATCH"),
    ]
    pf["holdings"][0]["thesis_id"] = "TH-1"
    # Add a portfolio-only holding linked to TH-2 (no bench position).
    pf["holdings"].append({"ticker": "XYZ", "sector": "IT", "weight_pct": 5.0, "thesis_id": "TH-2",
                           "entry_date": None, "stop_price": None, "correlation_group": "IT",
                           "correlation_group_is_manual": False, "avg_price": None, "qty": None,
                           "value_inr": None, "risk_pct": None})
    pf["holdings_by_ticker"]["XYZ"] = pf["holdings"][-1]
    out = pa.thesis_attribution(pos, theses, portfolio=pf, benchmark_ctx=_benchmark_ctx())
    rows = {r["thesis_id"]: r for r in out["theses"]}
    th1 = rows["TH-1"]
    assert th1["tickers"] == ["INFY", "TCS"] or set(th1["tickers"]) == {"TCS", "INFY"}
    assert th1["thesis_status"] == "WATCH" and th1["status_source"] == "tracked_positions.thesis_status"
    assert th1["weight_pct"] == pytest.approx(8.0) and th1["weight_source"] == "portfolio_json"
    assert th1["cost_basis_inr"] == 2000.0 and th1["market_value_inr"] == 2200.0
    assert th1["unrealized_pnl_inr"] == 200.0 and th1["realized_pnl_inr"] == 100.0
    assert th1["return_pct"] == pytest.approx(10.0)
    assert th1["bench_ret_pct"] == pytest.approx(10.0)
    assert th1["alpha_vs_nifty500_proxy_pct"] == pytest.approx(0.0)
    assert th1["ev_status"] == "OK" and th1["expected_return_pct"] == pytest.approx(10.0, abs=0.5)
    assert th1["horizon_days"] == 180
    assert th1["scenario_downside_pct"] == pytest.approx(-9.09, abs=0.05)
    th2 = rows["TH-2"]
    assert th2["link_basis"] == "portfolio_holding_only"
    assert th2["weight_pct"] == pytest.approx(5.0)
    assert any("PRICE_UNAVAILABLE" in f for f in th2["flags"])
    assert "UNL" in out["thesis_rollup"]["unlinked_positions"]
    assert out["thesis_rollup"]["by_status"].get("WATCH", 0) >= 1

    # Expected-return aggregation: single horizon weighted; mixed horizons must not blend.
    ev_rows = [
        {"thesis_id": "A", "tickers": ["A"], "weight_pct": 4.0, "ev_status": "OK", "expected_return_pct": 10.0, "horizon_days": 90},
        {"thesis_id": "B", "tickers": ["B"], "weight_pct": 6.0, "ev_status": "OK", "expected_return_pct": 20.0, "horizon_days": 90},
    ]
    agg = pa.aggregate_expected_return(ev_rows)
    assert agg["status"] == "OK" and agg["expected_return_pct"] == pytest.approx(16.0)
    assert agg["by_horizon"]["90"]["expected_return_pct"] == pytest.approx(16.0)
    mixed = pa.aggregate_expected_return(ev_rows + [
        {"thesis_id": "C", "tickers": ["C"], "weight_pct": 5.0, "ev_status": "OK", "expected_return_pct": 12.0, "horizon_days": 365},
    ])
    assert mixed["status"] == "MIXED_HORIZONS" and mixed["expected_return_pct"] is None
    assert "365" in mixed["by_horizon"]
    incomplete = pa.aggregate_expected_return(ev_rows + [
        {"thesis_id": "C", "tickers": ["C"], "weight_pct": 5.0, "ev_status": "INCOMPLETE", "expected_return_pct": None, "horizon_days": 90},
    ])
    assert incomplete["status"] == "INCOMPLETE" and incomplete["expected_return_pct"] is None
    assert "C" in incomplete["by_horizon"]["90"]["missing_ev_tickers"]
    assert pa.aggregate_expected_return([])["status"] == "NO_THESES"

    heat_rows = [dict(r, scenario_downside_pct=-10.0) for r in ev_rows] + [
        {"thesis_id": "D", "tickers": ["D"], "weight_pct": 5.0, "ev_status": "OK", "scenario_downside_pct": -10.0, "horizon_days": 90}
    ]
    heat = pa.scenario_heat(heat_rows)
    assert heat["status"] == "OK" and heat["scenario_heat_pct"] == pytest.approx(1.5)
    heat_inc = pa.scenario_heat([
        {"thesis_id": "A", "tickers": ["A"], "weight_pct": 4.0, "ev_status": "OK", "scenario_downside_pct": -10.0},
        {"thesis_id": "B", "tickers": ["B"], "weight_pct": 6.0, "ev_status": "INCOMPLETE", "scenario_downside_pct": None},
    ])
    assert heat_inc["status"] == "INCOMPLETE" and heat_inc["scenario_heat_pct"] is None


def test_exposure_groups_caps_kill_switch_and_validation_reuse(tmp_path: Path):
    fp = tmp_path / "pf.json"
    payload = _portfolio_payload()
    payload["holdings"][0]["weight_pct"] = 26.0
    payload["holdings"][1]["weight_pct"] = 4.0
    save_portfolio(payload, path=fp)
    pf = load_portfolio(fp)
    br = pa.cap_breaches(pf)
    assert any(b["kind"] == "sector" and b["key"] == "IT" for b in br["breaches"])
    assert any(b["kind"] == "single" and b["key"] == "TCS" for b in br["breaches"])
    assert br["kill_switch"]["level"] in ("GREEN", "AMBER", "RED")
    groups = pa.exposure_groups(pf, [])
    assert any(g["kind"] == "sector" and g["group"] == "IT" and g["status"] == "BREACH" for g in groups["groups"])
    assert any(g["kind"] == "correlation_group" and g["group"] == "IT_SERVICES" for g in groups["groups"])

    # Existing loader/kill-switch/context outputs remain unchanged for a legacy fixture.
    legacy = tmp_path / "legacy.json"
    legacy.write_text(json.dumps({
        "total_capital_inr": 1000000, "current_drawdown_pct": 6.5, "risk_per_trade_pct": 0.75,
        "max_single_weight_pct": 10.0, "max_sector_weight_pct": 25.0, "max_positions": 10,
        "min_cash_pct": 10.0,
        "holdings": [
            {"ticker": "tcs", "sector": "IT", "value_inr": 120000},
            {"ticker": "INFY", "sector": "it", "value_inr": 110000},
        ],
    }), encoding="utf-8")
    lp = load_portfolio(legacy)
    ctx = get_ticker_portfolio_context("WIPRO", sector="IT", portfolio=lp)
    assert ctx["sector_room_pct"] == 2.0
    assert ctx["max_gross_exposure_pct"] == 90.0
    assert ctx["open_heat_pct"] is None and ctx["heat_incomplete"] is True
    ks = portfolio.evaluate_portfolio_kill_switch(lp)
    assert ks["level"] == "AMBER" and any(r.startswith("drawdown>=6.5%") for r in ks["reasons"])
    max_gross = portfolio.max_gross_exposure_pct(lp, regime={"stance": "NEUTRAL", "sub_regime": "SIDEWAYS_CHOP"})
    assert max_gross == 70.0

    # paper trade stats reuse validation with honest None excess when no benchmark data.
    out = pa.paper_book_summary(
        [_position(ticker="TCS", qty=10.0, avg_cost=100.0, last_ltp=110.0, realized_pnl_inr=0.0, unrealized_pnl_inr=100.0, pnl_pct=10.0)],
        fills=[
            {"fill_id": "B1", "ticker": "TCS", "side": "BUY", "qty": 10, "price": 100, "fees_inr": 0, "book": "paper", "trade_date": "2026-11-01", "created_at": "2026-11-01T10:00:00"},
            {"fill_id": "S1", "ticker": "TCS", "side": "SELL", "qty": 5, "price": 120, "fees_inr": 0, "book": "paper", "trade_date": "2026-11-10", "created_at": "2026-11-10T10:00:00"},
        ],
        portfolio=load_portfolio(tmp_path / "none.json"), benchmark_ctx=_benchmark_ctx(),
    )
    stats = out["validation_reuse"]["paper_trade_stats"]
    assert stats["count"] == 1
    assert stats["excess_avg_pct"] is None if "excess_avg_pct" in stats else stats.get("excess_hit_rate_pct") is None
    gate = out["validation_reuse"]["maturing_gate"]
    assert gate["min_required"] == 30


def test_build_portfolio_overview_composes_honest_status_and_warnings(tmp_path: Path):
    fp = tmp_path / "pf.json"
    save_portfolio(_portfolio_payload(), path=fp)
    pf = load_portfolio(fp)
    theses = [_thesis("TH-1", "TCS")]
    bench_book = {
        "ok": True, "db_exists": True,
        "positions": [_position(), _position(ticker="INFY", qty=20.0, avg_cost=50.0, last_ltp=55.0, realized_pnl_inr=100.0, unrealized_pnl_inr=100.0, pnl_pct=10.0)],
        "fills": [
            {"fill_id": "F1", "ticker": "TCS", "side": "BUY", "qty": 10, "price": 100, "fees_inr": 0, "book": "paper", "trade_date": "2026-11-01"},
            {"fill_id": "F2", "ticker": "INFY", "side": "BUY", "qty": 20, "price": 50, "fees_inr": 0, "book": "paper", "trade_date": "2026-11-01"},
            {"fill_id": "F3", "ticker": "INFY", "side": "SELL", "qty": 10, "price": 60, "fees_inr": 0, "book": "paper", "trade_date": "2026-11-02"},
        ],
        "fills_truncated": False, "tables": {"tracked_positions": True, "position_fills": True}, "errors": [],
    }
    out = pa.build_portfolio_overview(
        pf, bench_book, theses, benchmark_ctx=_benchmark_ctx(), as_of="2026-12-29",
        validation_gate={"min_required": 30, "matured_reviews": 0, "paper_mode": True, "status": "PAPER_ONLY"},
    )
    assert out["status"] == "OK"
    assert out["benchmark"]["is_tri"] is False
    assert out["paper_book"]["total_pnl_inr"] == 300.0
    assert len(out["positions"]) == 2
    assert len(out["theses"]) >= 1
    assert out["portfolio"]["expected_return_status"] in ("OK", "INCOMPLETE", "NO_WEIGHTS", "MIXED_HORIZONS")
    assert out["portfolio"]["kill_switch"]["level"] == "GREEN"
    assert out["validation_reuse"]["maturing_gate"]["min_required"] == 30
    assert out["errors"] == []
    # Missing benchmark cache -> explicit unavailable caveat, never fabricated value.
    out2 = pa.build_portfolio_overview(
        pf, bench_book, theses,
        benchmark_ctx={"price": None, "date": "", "source": "unavailable", "is_tri": False,
                       "basis": "upstox_nifty500_price_index_cached", "warning": pa.NIFTY500_PROXY_WARNING, "errors": []},
        as_of="2026-12-29",
    )
    assert out2["benchmark"]["source"] == "unavailable"
    assert out2["paper_book"]["alpha_pct"] is None
    assert any("BENCHMARK_UNAVAILABLE" in f or "NO_BENCHMARK_ENTRY_PX" in f for f in out2["paper_book"]["flags"])


def test_review_regressions_weight_honesty_overlap_legacy_gate_and_corp(tmp_path: Path):
    # Unweighted thesis rows must not be silently dropped from expected return / scenario heat.
    rows = [
        {"thesis_id": "A", "tickers": ["A"], "weight_pct": 5.0, "ev_status": "OK", "expected_return_pct": 10.0, "horizon_days": 90, "scenario_downside_pct": -10.0},
        {"thesis_id": "B", "tickers": ["B"], "weight_pct": None, "ev_status": "OK", "expected_return_pct": 50.0, "horizon_days": 90, "scenario_downside_pct": -90.0},
    ]
    agg = pa.aggregate_expected_return(rows)
    assert agg["status"] == "INCOMPLETE" and agg["expected_return_pct"] is None
    assert "B" in agg["unweighted_tickers"]
    heat = pa.scenario_heat(rows)
    assert heat["status"] == "INCOMPLETE" and heat["scenario_heat_pct"] is None
    assert "B" in heat["missing_tickers"]
    # Unknown horizon cases must be INCOMPLETE, not MIXED_HORIZONS.
    unk = pa.aggregate_expected_return([
        {"thesis_id": "A", "tickers": ["A"], "weight_pct": 5.0, "ev_status": "OK", "expected_return_pct": 10.0, "horizon_days": 90},
        {"thesis_id": "B", "tickers": ["B"], "weight_pct": 5.0, "ev_status": "OK", "expected_return_pct": 15.0, "horizon_days": None},
    ])
    assert unk["status"] == "INCOMPLETE" and unk["expected_return_pct"] is None
    mixed = pa.aggregate_expected_return([
        {"thesis_id": "A", "tickers": ["A"], "weight_pct": 5.0, "ev_status": "OK", "expected_return_pct": 10.0, "horizon_days": 90},
        {"thesis_id": "B", "tickers": ["B"], "weight_pct": 5.0, "ev_status": "OK", "expected_return_pct": 15.0, "horizon_days": 180},
    ])
    assert mixed["status"] == "MIXED_HORIZONS" and mixed["expected_return_pct"] is None

    # Overlap ticker portfolio+paper is counted once in combined exposure.
    pf = {
        "total_capital_inr": 1_000_000,
        "max_sector_weight_pct": 25.0, "max_correlation_cluster_pct": 35.0,
        "holdings_by_ticker": {"AAA": {"ticker": "AAA", "sector": "IT", "correlation_group": "IT", "weight_pct": 10.0}},
        "holdings": [{"ticker": "AAA", "sector": "IT", "correlation_group": "IT", "weight_pct": 10.0}],
        "sector_weights_pct": {"IT": 10.0}, "cluster_weights_pct": {"IT": 10.0},
    }
    pos_row = {"ticker": "AAA", "excluded_from_paper_book": False, "qty": 100.0, "market_value_i": 50000.0, "sector": "IT"}
    eg = pa.exposure_groups(pf, [pos_row], total_capital_inr=1_000_000)
    it_group = [g for g in eg["groups"] if g["kind"] == "sector" and g["group"] == "IT"][0]
    assert it_group["weight_pct"] == 10.0
    assert it_group["paper_bench_weight_pct"] == 0.0
    assert it_group["combined_pct"] == 10.0  # not 15.0
    assert it_group["deduped_tickers"] == ["AAA"]
    assert all(g["deduped_tickers"] == [] for g in eg["groups"] if g["group"] != "IT")

    # Legacy row without qty is unknown, not closed, and cannot report OK totals.
    legacy_pos = {"ticker": "OLD", "bench_state": "HOLDING", "track_mode": "paper", "last_ltp": 123.0}
    pb = pa.paper_book_summary([legacy_pos], fills=None, portfolio=pf, benchmark_ctx=_benchmark_ctx())
    assert pb["paper_book"]["open_positions"] == 0 and pb["paper_book"]["closed_positions"] == 0
    assert pb["paper_book"]["unknown_qty_positions"] == 1
    assert pb["paper_book"]["cost_complete"] is False and pb["paper_book"]["pricing_complete"] is False
    assert any("QTY_UNKNOWN:OLD" in f for f in pb["paper_book"]["flags"])
    ov = pa.build_portfolio_overview(
        pf, {"positions": [legacy_pos], "fills": [], "tables": {"tracked_positions": True, "position_fills": True}, "errors": []},
        [], benchmark_ctx=_benchmark_ctx(),
    )
    assert ov["status"] == "INCOMPLETE"

    # Archived qty>0 is excluded from open totals with explicit flag.
    arch = pa.paper_book_summary(
        [_position(ticker="ARC", bench_state="ARCHIVED", qty=5.0)],
        fills=None, portfolio=pf, benchmark_ctx=_benchmark_ctx(),
    )
    assert arch["paper_book"]["open_positions"] == 0 and arch["paper_book"]["closed_positions"] == 1
    assert any("ARCHIVED_WITH_QTY" in f for f in arch["paper_book"]["flags"])

    # LIVE_ALLOWED gate reports paper_mode False and propagates gate errors.
    ov_gate = pa.build_portfolio_overview(
        pf, {"positions": [_position()], "fills": [], "tables": {"tracked_positions": True, "position_fills": True}, "errors": []},
        [], benchmark_ctx=_benchmark_ctx(),
        validation_gate={"paper_only": False, "paper_mode": False, "status": "LIVE_ALLOWED",
                         "min_matured_30d": 30, "matured_30d_actionable": 30, "errors": ["reviews_corrupt"]},
    )
    assert ov_gate["validation_reuse"]["maturing_gate"]["paper_mode"] is False
    assert any("reviews_corrupt" in e for e in ov_gate["errors"])

    # Negative fee fills are skipped rather than producing negative fee/avg distortions.
    bad_replay = pa.replay_fills([
        {"fill_id": "B1", "ticker": "TCS", "side": "BUY", "qty": 10, "price": 100, "fees_inr": -1000, "book": "paper", "trade_date": "2026-11-01"}
    ])
    assert "TCS" not in bad_replay["tickers"] and bad_replay["fills_skipped"] == 1

    # Manual correlation_group is reflected in ticker portfolio context.
    fp = tmp_path / "manual_group.json"
    save_portfolio(_portfolio_payload(), path=fp)
    lp = load_portfolio(fp)
    ctx = get_ticker_portfolio_context("TCS", sector="IT", portfolio=lp)
    assert ctx["cluster"] == "IT_SERVICES" and ctx["cluster_weight_pct"] == 4.0

    # Portfolio-only thesis without current LTP does not fabricate EV from entry_ltp.
    pos_pf = load_portfolio(fp)
    pos_pf["holdings_by_ticker"]["XYZ"] = {"ticker": "XYZ", "sector": "IT", "weight_pct": 5.0, "thesis_id": "TH-2",
                                          "correlation_group": "IT", "correlation_group_is_manual": False}
    att = pa.thesis_attribution([], [_thesis("TH-2", "XYZ")], portfolio=pos_pf, benchmark_ctx=_benchmark_ctx())
    th2 = next(r for r in att["theses"] if r["thesis_id"] == "TH-2")
    assert th2["ev_status"] == "INCOMPLETE" and th2["expected_return_pct"] is None
    assert "EV_LTP_MISSING" in th2["flags"]
