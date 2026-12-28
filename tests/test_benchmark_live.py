"""Offline tests for live NIFTY 500 benchmark resolver and backtest integration."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import backtest_lab
from tl_tools.core import benchmark


def _candles(start_close: float = 100.0, end_close: float = 121.0, start: str = "2020-01-01", end: str = "2022-01-01"):
    return [
        {"date": start, "open": start_close, "high": start_close, "low": start_close, "close": start_close, "volume": 0},
        {"date": end, "open": end_close, "high": end_close, "low": end_close, "close": end_close, "volume": 0},
    ]


def test_compute_benchmark_cagr_and_tri_proxy_label():
    c = _candles()
    assert benchmark.compute_benchmark_cagr(c, "2020-01-01", "2022-01-01") == pytest.approx(10.0, abs=0.05)
    res = benchmark.resolve_nifty500_benchmark(c, "2020-01-01", "2022-01-01", dividend_yield_pct=1.1)
    assert res["cagr_pct"] == pytest.approx(11.1, abs=0.05)
    assert res["is_tri"] is False
    assert res["source"] == "upstox_nifty500_price+dividend_proxy"
    assert "not official TRI" in res["warning"]
    assert res["window_start"] == "2020-01-01"


def test_static_fallback_is_explicit_and_never_labeled_live_tri():
    res = benchmark.resolve_nifty500_benchmark([], "2020-01-01", "2022-01-01")
    assert res["cagr_pct"] == 13.5
    assert res["is_tri"] is False
    assert res["source"] == "static_fallback"
    assert "static" in res["warning"].lower()


def test_cache_refresh_and_offline_cache_read(tmp_path: Path):
    cache_path = tmp_path / "nifty500_benchmark.json"
    called = {"n": 0}

    def fetcher():
        called["n"] += 1
        return _candles(), "ok"

    stored = benchmark.refresh_nifty500_benchmark(candle_fetcher=fetcher, cache_path=cache_path)
    assert stored["status"] == "ok"
    assert called["n"] == 1
    assert cache_path.is_file()
    raw = json.loads(cache_path.read_text(encoding="utf-8"))
    assert len(raw["candles"]) == 2

    # Offline cache read must not call network again and yields live-proxy benchmark.
    res = benchmark.get_nifty500_benchmark(
        "2020-01-01", "2022-01-01", cache_path=cache_path, allow_network=False
    )
    assert called["n"] == 1
    assert res["source"] == "upstox_nifty500_price+dividend_proxy"
    assert res["cagr_pct"] == pytest.approx(11.1, abs=0.05)


def test_no_cache_offline_returns_static_fallback(tmp_path: Path):
    cache_path = tmp_path / "missing.json"

    def fetcher():
        raise AssertionError("network must not be called when allow_network=False")

    res = benchmark.get_nifty500_benchmark(
        "2020-01-01",
        "2022-01-01",
        candle_fetcher=fetcher,
        cache_path=cache_path,
        allow_network=False,
    )
    assert res["source"] == "static_fallback"
    assert res["cagr_pct"] == 13.5


def test_backtest_lab_accepts_live_benchmark_lookup(tmp_path: Path):
    csv_path = tmp_path / "backtest_bm_live.csv"
    csv_path.write_text(
        "As on Date,Stock,Start Price,End Price,Change,Avg Change %,Weightage of Each stock %,NAV (Initial 100)\n"
        "\"\"\n"
        "2020-01-01 to 2021-01-01,,,,,,,,\n"
        ",AAA (INE1),100.0,120.0,20.0,,50\n"
        ",BBB (INE2),100.0,120.0,20.0,,50\n"
        "Total Change,,,,,20.0,,120.0\n",
        encoding="utf-8",
    )

    def lookup(start: str, end: str):
        return benchmark.resolve_nifty500_benchmark(_candles(start_close=100, end_close=110, start="2020-01-01", end="2021-01-01"), start, end)

    r = backtest_lab.analyze_backtest_csv(csv_path, label="live_bm", benchmark_lookup=lookup)
    assert r["benchmark_cagr_pct"] == pytest.approx(11.1, abs=0.05)
    assert r["benchmark_source"] == "upstox_nifty500_price+dividend_proxy"
    assert r["benchmark_is_tri"] is False
    md = backtest_lab.render_lab_markdown([r])
    assert "upstox_nifty500_price+dividend_proxy" in md or "not official TRI" in md
