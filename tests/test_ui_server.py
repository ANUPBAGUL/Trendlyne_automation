"""Offline tests for the local Research Desk Story UI server (ui_server.py)."""

from __future__ import annotations

from fastapi.testclient import TestClient

import ui_server

client = TestClient(ui_server.app, base_url="http://127.0.0.1:8765")


def test_index_and_static_assets_serve_cleanly():
    r = client.get("/")
    assert r.status_code == 200
    assert "Research Desk" in r.text
    assert ".innerHTML" not in client.get("/static/app.js").text


def test_health_never_leaks_secret_values(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "SUPER_SECRET_GOOGLE_VALUE")
    monkeypatch.setenv("GROQ_API_KEY", "SUPER_SECRET_GROQ_VALUE")
    monkeypatch.setenv("UPSTOX_ACCESS_TOKEN", "SUPER_SECRET_UPSTOX_VALUE")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "SUPER_SECRET_TG_VALUE")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "999999")

    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.text
    for secret in ("SUPER_SECRET_GOOGLE_VALUE", "SUPER_SECRET_GROQ_VALUE", "SUPER_SECRET_UPSTOX_VALUE", "SUPER_SECRET_TG_VALUE"):
        assert secret not in body
    data = r.json()
    assert data["keys"]["google_configured"] is True
    assert data["keys"]["groq_configured"] is True


def test_mutating_endpoints_require_explicit_confirm():
    r1 = client.post("/api/runs/fake_thread/decision", json={"decision": "approve", "confirm": False})
    assert r1.status_code == 400
    r2 = client.post("/api/tools/lt_compounders/promote", json={"confirm": False})
    assert r2.status_code == 400
    r3 = client.post("/api/tools/..evil/promote", json={"confirm": True})
    assert r3.status_code == 400


def test_read_only_views_return_expected_schemas():
    assert client.get("/api/config/screeners").status_code == 200
    cur = client.get("/api/curiosity")
    assert cur.status_code == 200
    assert "staged_tools" in cur.json()
    assert "research_library" in cur.json()

    j = client.get("/api/journal")
    assert j.status_code == 200
    assert "entries" in j.json()
    assert "open_radar" in j.json()

    runs = client.get("/api/runs")
    assert runs.status_code == 200
    assert isinstance(runs.json()["runs"], list)


def test_validation_backtest_gate_endpoints_and_confirm_guards():
    v = client.get("/api/validation")
    assert v.status_code == 200
    j = v.json()
    assert j["maturity"]["status"] in ("READY", "INSUFFICIENT_MATURED_DATA")
    assert "forward_gate" in j and "paper_mode" in j["maturity"]
    assert j["errors"] == []

    bt = client.get("/api/backtests")
    assert bt.status_code == 200
    bj = bt.json()
    assert "benchmark" in bj
    assert isinstance(bj.get("results"), list)

    assert client.post("/api/validation/refresh", json={"confirm": False}).status_code == 400
    assert client.post("/api/backtests/refresh-benchmark", json={"confirm": False}).status_code == 400
    js = client.get("/static/app.js").text
    assert "Forward Validation Scorecard" in js
    assert "Robustness Gate" in js


def test_discovery_api_empty_state_and_unknown_lens():
    r = client.get("/api/discovery")
    assert r.status_code == 200
    j = r.json()
    assert j["errors"] == []
    assert j["candidates"] == []
    assert j["latest_scan"] is None
    assert "quality_compounder" in j["lenses"]
    bad = client.get("/api/discovery?lens=not_a_lens")
    assert bad.status_code == 400
    assert "data-view=\"discovery\"" in client.get("/").text
    js = client.get("/static/app.js").text
    assert "renderDiscoveryView" in js and "Discovery Desk" in js


def test_format_markdown_report_symbol_and_ui_filters():
    assert hasattr(ui_server.graph, "format_markdown_report")
    assert callable(ui_server.graph.format_markdown_report)
    r = client.get("/api/journal?track=swing&timing=FALLING_KNIFE")
    assert r.status_code == 200
    for row in r.json()["entries"]:
        assert row["track"] == "swing"
        assert row["entry_timing"] == "FALLING_KNIFE"

    sl = client.get("/api/shortlist")
    assert sl.status_code == 200
    body = sl.json()
    assert set(body["buckets"].keys()) == {"priority", "radar", "alert"}
    # No duplicate tickers across buckets
    all_t = [x["ticker"] for k in ("priority", "radar", "alert") for x in body["buckets"][k]]
    assert len(all_t) == len(set(all_t))


def test_commander_respects_screener_override_lock(tmp_path):
    import sqlite3
    from langgraph.checkpoint.sqlite import SqliteSaver
    import graph

    seen = []

    def fake_screener(_url, _filters, screener_key="scan"):
        seen.append(screener_key)
        return []

    conn = sqlite3.connect(str(tmp_path / "ov.db"), check_same_thread=False)
    try:
        app = graph.build_graph(
            checkpointer=SqliteSaver(conn),
            screener_fn=fake_screener,
            snapshot_fn=lambda t: {"ticker": t, "url": f"https://trendlyne.com/equity/1/{t}/x/"},
        )
        cfg = {"configurable": {"thread_id": "ov_test"}}
        app.invoke(
            {
                "user_goal": "Test override",
                "attempt": 1,
                "selected_screener": "momentum_breakout",
                "screener_override": "momentum_breakout",
                "active_filters": {},
                "filtered_candidates": [],
                "deep_snapshots": [],
                "needs_retry": False,
                "evaluations": [],
                "proposed_actions": [],
                "execution_logs": [],
                "auth_paused": False,
                "dry_run": True,
                "max_page_loads": 4,
            },
            config=cfg,
        )
        assert seen[0] == "momentum_breakout"
        logs = " ".join(app.get_state(cfg).values.get("execution_logs") or [])
        assert "Locked by user override: 'momentum_breakout'" in logs
    finally:
        conn.close()
