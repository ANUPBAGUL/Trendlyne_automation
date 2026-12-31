"""Unit and FastAPI integration tests for read-only proven dashboard signals."""

from __future__ import annotations

import json
import sqlite3
from datetime import date, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from tl_tools.core import proven_signals as ps


def _make_bars(closes: list[float], start: str = "2025-12-01") -> list[dict]:
    d0 = date.fromisoformat(start)
    out = []
    for i, c in enumerate(closes):
        out.append({
            "date": (d0 + timedelta(days=i)).isoformat(),
            "open": round(c * 0.999, 2),
            "high": round(c * 1.005, 2),
            "low": round(c * 0.995, 2),
            "close": round(c, 2),
            "volume": 1_000_000.0,
        })
    return out


def test_load_latest_cached_candles_picks_freshest_and_longest(tmp_path: Path):
    db = tmp_path / "cache.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE cache_entries (key TEXT PRIMARY KEY, payload_json TEXT, created_at REAL, expires_at REAL)")
    short_old = _make_bars([100.0 + i for i in range(10)], start="2026-01-01")
    short_new = _make_bars([100.0 + i for i in range(10)], start="2026-01-10")
    long_new = _make_bars([100.0 + i for i in range(30)], start="2025-12-21")  # ends 2026-01-19 (same as short_new!)
    con.execute("INSERT INTO cache_entries VALUES (?, ?, 0, 0)", ("upstox:daily:NSE_EQ|AAA:2026-01-10:365", json.dumps(short_old)))
    con.execute("INSERT INTO cache_entries VALUES (?, ?, 0, 0)", ("upstox:daily:NSE_EQ|AAA:2026-01-19:365", json.dumps(short_new)))
    con.execute("INSERT INTO cache_entries VALUES (?, ?, 0, 0)", ("upstox:daily:NSE_EQ|AAA:2026-01-19:1460", json.dumps(long_new)))
    con.execute("INSERT INTO cache_entries VALUES (?, ?, 0, 0)", ("upstox:daily:NSE_EQ|AAA:2026-01-20:bad", "not-json"))
    con.commit()
    con.close()

    bars, key = ps.load_latest_cached_candles(db, "NSE_EQ|AAA")
    assert len(bars) == 30
    assert key.endswith(":1460")
    assert ps.load_latest_cached_candles(tmp_path / "missing.db", "NSE_EQ|AAA") == ([], "")
    assert ps.load_latest_cached_candles(db, "") == ([], "")


def test_market_dip_signal_tiers_and_insufficient_history():
    # Insufficient history
    low = ps.compute_market_dip_signal(_make_bars([100.0] * 50), label="NIFTY 50")
    assert low["status"] == "insufficient_history"
    assert low["dip_active"] is False

    # Near high
    up = ps.compute_market_dip_signal(_make_bars([100.0 + i * 0.2 for i in range(250)]), label="NIFTY 50")
    assert up["status"] == "ok" and up["signal_tier"] == "NEAR_HIGH" and up["dip_active"] is False

    # 12% dip off 52W high -> DIP_ZONE
    closes_12 = [100.0] * 200 + [120.0] * 30 + [105.0] * 20
    dip12 = ps.compute_market_dip_signal(_make_bars(closes_12), label="NIFTY 50")
    assert dip12["signal_tier"] == "DIP_ZONE" and dip12["dip_active"] is True
    assert -15.0 < dip12["drawdown_52w_pct"] <= -10.0

    # 18% dip off 52W high -> STRONG_DIP
    closes_18 = [100.0] * 200 + [120.0] * 30 + [98.0] * 20
    dip18 = ps.compute_market_dip_signal(_make_bars(closes_18), label="NIFTY 500")
    assert dip18["signal_tier"] == "STRONG_DIP" and dip18["dip_active"] is True


def test_stock_and_bench_proven_signals_pb_and_mom_lv_ranking():
    # Stock A: steady compounder with tiny jitter (high RAM, very low vol) -> rank #1 MOM+LV
    a_closes = [100.0 * (1.003 ** i) * (1.001 if i % 2 == 0 else 0.999) for i in range(260)]
    # Stock B: strong uptrend with normal daily noise (above 200-DMA), pulling back ~14% from 52W high -> PB_52WH_10_20
    b_closes = [(100.0 + i * 0.50) * (1.006 if i % 2 == 0 else 0.994) for i in range(230)] + [
        (214.5 - i * 1.0) * (1.006 if i % 2 == 0 else 0.994) for i in range(30)
    ]
    # Stock C: choppy decliner -> worst MOM+LV
    c_closes = [200.0 - i * 0.35 + (6.0 if i % 2 == 0 else -6.0) for i in range(260)]
    # Stock D: short history
    d_closes = [50.0 + i for i in range(40)]

    res = ps.compute_bench_proven_signals(
        {"STEADY": _make_bars(a_closes), "PULLBACK": _make_bars(b_closes), "CHOPPY": _make_bars(c_closes), "NEWIPO": _make_bars(d_closes)},
        top_k=2,
    )
    assert res["covered"] == 3 and res["total"] == 4 and res["ranked_count"] == 3
    by_tk = res["by_ticker"]
    assert by_tk["STEADY"]["mom_lv_rank"] == 1
    assert by_tk["STEADY"]["in_mom_lv_top15"] is True
    assert by_tk["STEADY"]["ram_high"] is True
    assert by_tk["CHOPPY"]["mom_lv_rank"] == 3
    assert by_tk["CHOPPY"]["in_mom_lv_top15"] is False
    assert by_tk["PULLBACK"]["pb_52wh_10_20"] is True
    assert by_tk["PULLBACK"]["above_sma200"] is True
    assert by_tk["NEWIPO"]["status"] == "insufficient_history"
    assert res["counts"]["pb_52wh_10_20"] >= 1
    assert res["counts"]["mom_lv_top15"] == 2
    assert "SURVIVORSHIP_UNVERIFIED" in res["evidence_note"]


def test_api_market_and_bench_expose_proven_signals_without_errors():
    import ui_server

    client = TestClient(ui_server.app, base_url="http://127.0.0.1")
    r_m = client.get("/api/market")
    assert r_m.status_code == 200
    mj = r_m.json()
    assert "proven_signals" in mj
    mps = mj["proven_signals"]
    assert "nifty50_dip" in mps and "nifty500_dip" in mps
    assert not any("proven_signals:" in str(e) for e in (mj.get("errors") or []))

    r_b = client.get("/api/bench")
    assert r_b.status_code == 200
    bj = r_b.json()
    assert "proven_signals" in bj
    assert "counts" in bj["proven_signals"]
    assert not any("proven_signals:" in str(e) for e in (bj.get("errors") or []))
