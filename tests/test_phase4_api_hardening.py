"""Phase 4 regression tests: API host hardening, mutex, SSE, confirm gates, validation."""

from __future__ import annotations

import asyncio
import queue
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

import ui_server

BASE_URL = "http://127.0.0.1:8765"


def _client() -> TestClient:
    return TestClient(ui_server.app, base_url=BASE_URL)


def test_loopback_host_validation_and_security_headers():
    c = _client()
    ok = c.get("/api/health")
    assert ok.status_code == 200
    assert ok.headers.get("x-content-type-options") == "nosniff"
    assert ok.headers.get("x-frame-options") == "DENY"
    assert "no-store" in ok.headers.get("cache-control", "")

    assert c.get("/", headers={"Host": "evil.example"}).status_code == 403
    assert c.get("/api/health", headers={"Host": "evil.example:8765"}).status_code == 403
    for bad_host in (
        "localhost:8765,evil.com",
        "localhost#@evil.com",
        "localhost:99999",
        "127.0.0.1:0",
        "127.0.0.1:abc",
        "127.0.0.1/path",
    ):
        bad = c.get("/api/health", headers={"Host": bad_host})
        assert bad.status_code == 403, bad_host
        assert bad.headers.get("x-content-type-options") == "nosniff"
    assert c.get("/api/health", headers={"Host": "localhost:8765"}).status_code == 200
    assert c.get("/api/health", headers={"Host": "127.0.0.1:8765"}).status_code == 200
    assert c.get("/api/health", headers={"Host": "[::1]:8765"}).status_code == 200


def test_live_sync_diff_uses_browser_mutex(monkeypatch):
    from tl_tools.core import sync_diff as sd

    calls: list[dict] = []
    monkeypatch.setattr(
        sd,
        "run_sync_diff",
        lambda **kw: calls.append(kw) or {"watchlist_probe": {"status": "ok"}, "bench_tickers": []},
    )
    c = _client()

    assert ui_server._RUN_LOCK.acquire(blocking=False)
    try:
        r_unconfirmed = c.post("/api/sync/diff", json={"include_live_watchlist": True})
        assert r_unconfirmed.status_code == 400
        r_live = c.post("/api/sync/diff", json={"include_live_watchlist": True, "confirm": True})
        assert r_live.status_code == 409
        assert calls == []
        r_local = c.post("/api/sync/diff", json={"include_live_watchlist": False})
        assert r_local.status_code == 200
        assert len(calls) == 1
        assert calls[0]["include_live_watchlist"] is False
    finally:
        ui_server._RUN_LOCK.release()

    r_after = c.post("/api/sync/diff", json={"include_live_watchlist": True, "confirm": True})
    assert r_after.status_code == 200
    assert len(calls) == 2


def test_sse_reconnect_after_finish_ends_and_sets_headers():
    async def collect(resp):
        return [chunk async for chunk in resp.body_iterator]

    async def run():
        q: queue.Queue = queue.Queue()
        q.put(None)
        slot = {"queue": q, "status": "finished", "finished_at": time.time()}
        ui_server._ACTIVE_STREAMS["sse_probe"] = slot
        try:
            resp1 = await ui_server.api_stream_run("sse_probe")
            chunks1 = await asyncio.wait_for(collect(resp1), timeout=2)
            resp2 = await ui_server.api_stream_run("sse_probe")
            chunks2 = await asyncio.wait_for(collect(resp2), timeout=2)
            return resp2.headers, chunks1, chunks2
        finally:
            ui_server._ACTIVE_STREAMS.pop("sse_probe", None)

    headers, chunks1, chunks2 = asyncio.run(run())
    assert any("stream_end" in c for c in chunks1)
    assert any("stream_end" in c for c in chunks2)
    assert "no-cache" in headers.get("cache-control", "")
    assert headers.get("x-accel-buffering") == "no"


@pytest.mark.parametrize(
    ("path", "payload"),
    [
        ("/api/bench/sync", {}),
        ("/api/bench/check", {"send_telegram": False, "confirm": False}),
        ("/api/bench/TEST/action", {"action": "note", "note": "x", "confirm": False}),
        ("/api/scout/run", {"offline": True, "dynamic": False, "stage_top": 0, "confirm": False}),
        ("/api/portfolio", {"confirm": False}),
        ("/api/upstox/token", {"token": "1234567890", "verify": False, "confirm": False}),
        ("/api/journal/review", {"confirm": False}),
        ("/api/market/refresh", {"include_pulse": False, "confirm": False}),
        ("/api/tools/anything/check", {"confirm": False}),
        ("/api/pipeline/run-full", {"confirm": False}),
        ("/api/stocks/TEST/research", {"horizon": "long_term", "use_llm": False, "confirm": False}),
        ("/api/radar/run", {"max_stocks": 25, "confirm": False}),
        ("/api/audit/run", {"tickers": "", "max_stocks": 4, "confirm": False}),
        ("/api/backtests/analyze", {"confirm": False}),
        ("/api/backtests/fetch", {"confirm": False}),
        ("/api/backtests/run", {"screener_key": "quality_growth", "freq": "12M", "group": "MIDCAP", "confirm": False}),
    ],
)
def test_persistent_mutation_routes_require_confirm(path, payload):
    r = _client().post(path, json=payload)
    assert r.status_code == 400, f"{path} -> {r.status_code}: {r.text}"


def test_request_validation_bounds():
    c = _client()
    assert c.post("/api/portfolio", json={"confirm": True, "total_capital_inr": -1}).status_code == 422
    assert c.post("/api/portfolio", json={"confirm": True, "cash_pct": 101}).status_code == 422
    assert c.post("/api/portfolio", json={"confirm": True, "current_drawdown_pct": -2}).status_code == 422
    assert c.post("/api/portfolio", json={"confirm": True, "holdings": [{}] * 201}).status_code == 422
    assert c.post("/api/bench/TEST/action", json={"action": "buy", "price": -5, "confirm": True}).status_code == 422
    assert c.post(
        "/api/bench/TEST/action",
        json={"action": "buy", "price": 10, "entry_date": "not-a-date", "confirm": True},
    ).status_code == 422
    assert c.post(
        "/api/bench/TEST/action",
        json={"action": "buy", "price": 10, "entry_date": "2026-99-99", "confirm": True},
    ).status_code == 422
    assert c.post("/api/sandbox/probe", json={"ticker": "   ", "mode": "snapshot"}).status_code == 422
    assert c.post("/api/sandbox/probe", json={"ticker": "BAD TICKER!", "mode": "snapshot"}).status_code == 422
    assert c.post("/api/runs/start", json={"screener_override": "not_a_screener"}).status_code == 422


def test_portfolio_holding_nonfinite_and_negative_values_are_dropped(tmp_path, monkeypatch):
    pf_path = tmp_path / "portfolio.json"
    monkeypatch.setattr(ui_server.portfolio_mod, "DEFAULT_PORTFOLIO_PATH", pf_path)
    r = _client().post(
        "/api/portfolio",
        json={
            "confirm": True,
            "holdings": [
                {
                    "ticker": "INFY",
                    "sector": "IT",
                    "value_inr": "Infinity",
                    "weight_pct": -5,
                    "qty": 10,
                }
            ],
        },
    )
    assert r.status_code == 200
    holding = r.json()["holdings"][0]
    assert holding["value_inr"] is None
    assert holding["weight_pct"] is None
    assert holding["qty"] == 10.0
    assert "Infinity" not in pf_path.read_text(encoding="utf-8")


def test_cache_prefix_delete_does_not_treat_underscore_as_wildcard(tmp_path, monkeypatch):
    cdb = tmp_path / "cache.db"
    now = time.time()
    with sqlite3.connect(str(cdb)) as conn:
        conn.execute("CREATE TABLE cache_entries (key TEXT PRIMARY KEY, payload_json TEXT, created_at REAL, expires_at REAL)")
        conn.execute("INSERT INTO cache_entries VALUES ('market_pulse:latest', '{}', ?, ?)", (now, now + 3600))
        conn.execute("INSERT INTO cache_entries VALUES ('marketXpulse:latest', '{}', ?, ?)", (now, now + 3600))
        conn.commit()
    monkeypatch.setattr(ui_server, "CACHE_DB", cdb)
    out = ui_server.api_cache_clear(ui_server.CacheClearRequest(mode="prefix", prefix="market_pulse", confirm=True))
    assert out["deleted"] == 1
    with sqlite3.connect(str(cdb)) as conn:
        keys = [r[0] for r in conn.execute("SELECT key FROM cache_entries")]
    assert keys == ["marketXpulse:latest"]

    bad = _client().post("/api/cache/clear", json={"mode": "prefix", "prefix": "a:b", "confirm": True})
    assert bad.status_code == 400


def test_sse_served_through_middleware_preserves_no_cache_header():
    c = _client()
    q: queue.Queue = queue.Queue()
    q.put(None)
    ui_server._ACTIVE_STREAMS["sse_served"] = {"queue": q, "status": "finished", "finished_at": time.time()}
    try:
        r = c.get("/api/runs/stream/sse_served")
    finally:
        ui_server._ACTIVE_STREAMS.pop("sse_served", None)
    assert r.status_code == 200
    assert r.headers.get("cache-control") == "no-cache"
    assert r.headers.get("x-accel-buffering") == "no"
    assert r.headers.get("x-content-type-options") == "nosniff"
    assert "stream_end" in r.text
