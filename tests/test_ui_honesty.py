"""Offline honesty & telemetry regression tests for the Research Desk dashboard."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import ui_server
from tl_tools.core.journal import ResearchJournal


def test_lookup_csv_row_prefers_newest_mtime_over_alphabetical(tmp_path: Path, monkeypatch):
    old_csv = tmp_path / "under_valued_20261224_144858.csv"
    new_csv = tmp_path / "quality_growth_20261227_215313.csv"
    old_csv.write_text("NSE Code,ISIN,PE TTM\nJAYBARMARU,INE111A01011,9.9\n", encoding="utf-8")
    new_csv.write_text("NSE Code,ISIN,PE TTM\nJAYBARMARU,INE111A01011,7.76\n", encoding="utf-8")
    now = time.time()
    os.utime(old_csv, (now - 86400, now - 86400))
    os.utime(new_csv, (now, now))

    monkeypatch.setattr(ui_server.config, "EXPORTS_DIR", tmp_path)
    row, src, isin = ui_server._lookup_csv_row("JAYBARMARU")
    assert src == "quality_growth_20261227_215313.csv"
    assert row is not None and float(row["PE TTM"]) == 7.76
    assert isin == "INE111A01011"


def test_bench_counts_missing_data_status_as_issue(tmp_path: Path, monkeypatch):
    jdb = tmp_path / "journal.db"
    j = ResearchJournal(jdb)
    j.log_entries(
        "t1",
        [
            {
                "ticker": "ABC",
                "stock_name": "ABC Ltd",
                "track": "long_term",
                "quality_grade": "A",
                "entry_timing": "WAIT",
                "conviction_score": 7,
                "action": "TRACK_WAIT_FOR_ENTRY",
                "revisit_trigger": "Close above 50 DMA",
                "trigger_rule": {"kind": "dma_reclaim", "dma": 50, "min_vol_ratio": 1.2},
            }
        ],
    )
    import bench_tracker

    bt = bench_tracker.BenchTracker(jdb)
    bt.sync_from_journal()
    # Explicitly blank data_status to simulate missing/failed Upstox update
    import sqlite3

    with sqlite3.connect(str(jdb)) as conn:
        conn.execute("UPDATE tracked_positions SET data_status = '' WHERE ticker = 'ABC'")
        conn.commit()

    monkeypatch.setattr(ui_server, "JOURNAL_DB", jdb)
    out = ui_server.api_get_bench(state="", include_archived=False)
    assert out["issue_count"] == 1
    assert out["positions"][0]["data_status"] == "UNKNOWN"
    assert out["positions"][0]["trigger_rule"]["kind"] == "dma_reclaim"


def test_curiosity_flags_unwired_module():
    assert ui_server._is_approved_module_wired("market_pulse") is True
    assert ui_server._is_approved_module_wired("superstars_feed") is True
    assert ui_server._is_approved_module_wired("nonexistent_unused_module_xyz") is False


def test_backtests_annotates_survivorship_bias(tmp_path: Path, monkeypatch):
    bt_json = tmp_path / "backtest_results.json"
    bt_json.write_text(
        json.dumps(
            {
                "updated_at": "2026-12-24T22:19:30",
                "results": [
                    {"label": "under_valued_SMALLCAP_600327", "freq": "12M", "periods": 14, "net_cagr_1pct_rt": 43.55},
                    {"label": "under_valued_ALL_600194", "freq": "12M", "periods": 14, "net_cagr_1pct_rt": 28.14},
                ],
                "blockers": {},
            }
        ),
        encoding="utf-8",
    )
    import backtest_lab

    monkeypatch.setattr(backtest_lab, "DEFAULT_RESULTS_JSON", bt_json)
    out = ui_server.api_get_backtests()
    by_lbl = {r["label"]: r for r in out["results"]}
    assert "bias_warning" in by_lbl["under_valued_SMALLCAP_600327"]
    assert "bias_warning" not in by_lbl["under_valued_ALL_600194"]


def test_app_js_has_no_innerhtml_or_stale_hardcoded_values():
    js_text = (Path(__file__).resolve().parents[1] / "ui" / "app.js").read_text(encoding="utf-8")
    assert ".innerHTML" not in js_text
    assert "?? 1373" not in js_text
    assert '"pending_report_only", "pending", "approved", "declined"' not in js_text


def test_portfolio_save_and_report_traversal_guard(tmp_path: Path, monkeypatch):
    from fastapi import HTTPException
    from tl_tools.core import portfolio as portfolio_mod

    pf_path = tmp_path / "portfolio.json"
    monkeypatch.setattr(portfolio_mod, "DEFAULT_PORTFOLIO_PATH", pf_path)
    req = ui_server.PortfolioSaveRequest(
        total_capital_inr=500000,
        cash_pct=None,
        current_drawdown_pct=4.0,
        holdings=[{"ticker": "tcs", "sector": "IT", "value_inr": 100000}],
        confirm=True,
    )
    saved = ui_server.api_save_portfolio(req)
    assert saved["configured"] is True
    assert saved["holding_weights_pct"] == {"TCS": 20.0}
    assert saved["cash_pct"] == 80.0

    # Path traversal blocked cleanly
    try:
        ui_server.api_read_report("../.env")
        raise AssertionError("Expected HTTPException for traversal")
    except HTTPException as exc:
        assert exc.status_code == 400


def test_tools_search_and_catalog_search_work(monkeypatch, data_fixture_dir):
    monkeypatch.setattr(ui_server.config, "DATA_DIR", data_fixture_dir)
    res = ui_server.api_search_tools(q="dividend yield")
    assert isinstance(res["matches"], list)
    cat = ui_server.api_search_catalog(q="ROE")
    assert cat["errors"] == []
    assert cat["total_catalog"] > 0


def test_personal_endpoints_require_confirm_and_cache_clear_works(tmp_path: Path, monkeypatch):
    import sqlite3
    import time
    from fastapi import HTTPException

    for fn, req in (
        (ui_server.api_scheduler_register, ui_server.SchedulerActionRequest(task="TrendlyneBenchTracker", confirm=False)),
        (ui_server.api_scheduler_unregister, ui_server.SchedulerActionRequest(task="TrendlyneBenchTracker", confirm=False)),
        (ui_server.api_build_tool, ui_server.BuildToolRequest(requirement="Low debt ROE >= 15", confirm=False)),
        (ui_server.api_build_screener, ui_server.BuildScreenerRequest(name="t_scr", goal="Quality stocks", confirm=False)),
        (ui_server.api_build_connector, ui_server.BuildConnectorRequest(name="t_con", url="https://example.com", confirm=False)),
        (ui_server.api_cache_clear, ui_server.CacheClearRequest(mode="expired", confirm=False)),
    ):
        try:
            fn(req)
            raise AssertionError(f"Expected 400 confirm guard on {fn.__name__}")
        except HTTPException as exc:
            assert exc.status_code == 400

    # Non-HTTPS connector blocked even with confirm=True
    try:
        ui_server.api_build_connector(ui_server.BuildConnectorRequest(name="t_con", url="http://example.com", confirm=True))
        raise AssertionError("Expected 400 for http://")
    except HTTPException as exc:
        assert exc.status_code == 400

    # Cache summary + clear expired/prefix against isolated tmp cache.db
    cdb = tmp_path / "cache.db"
    now = time.time()
    with sqlite3.connect(str(cdb)) as conn:
        conn.execute("CREATE TABLE cache_entries (key TEXT PRIMARY KEY, payload_json TEXT, created_at REAL, expires_at REAL)")
        conn.execute("INSERT INTO cache_entries VALUES ('old:1', '{}', ?, ?)", (now - 7200, now - 60))
        conn.execute("INSERT INTO cache_entries VALUES ('upstox:1', '{}', ?, ?)", (now, now + 3600))
        conn.execute("INSERT INTO cache_entries VALUES ('keep:1', '{}', ?, ?)", (now, now + 3600))
        conn.commit()
    monkeypatch.setattr(ui_server, "CACHE_DB", cdb)
    summary = ui_server.api_cache_summary()
    assert summary["total_entries"] == 3
    assert summary["expired_count"] == 1
    assert ui_server.api_cache_clear(ui_server.CacheClearRequest(mode="expired", confirm=True))["deleted"] == 1
    assert ui_server.api_cache_clear(ui_server.CacheClearRequest(mode="prefix", prefix="upstox", confirm=True))["deleted"] == 1
    assert ui_server.api_cache_summary()["total_entries"] == 1


def test_market_computes_days_away_and_backtests_strips_ui_noise(tmp_path: Path, monkeypatch):
    import backtest_lab
    from datetime import date, timedelta

    tomorrow = (date.today() + timedelta(days=2)).isoformat()
    monkeypatch.setattr(
        ui_server,
        "_read_cache_entry_with_meta",
        lambda k: (
            {"by_ticker": {"IRCTC": [{"date": tomorrow, "purpose": "Dividend"}]}} if k == "nse:upcoming_event_calendar" else None,
            {"key": k, "present": k == "nse:upcoming_event_calendar", "age_hours": 0.1, "cached_at": ""},
        ),
    )
    m = ui_server.api_get_market(ticker="")
    assert m["upcoming_sample"][0]["days_away"] == 2

    bt_json = tmp_path / "backtest_results.json"
    bt_json.write_text(
        json.dumps({"updated_at": "x", "results": [{"label": "r1", "freq": "12M", "periods": 1}], "blockers": {"m": "Contains X. Click here to see fields which don'"}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(backtest_lab, "DEFAULT_RESULTS_JSON", bt_json)
    out = ui_server.api_get_backtests()
    assert "Click here" not in out["blockers"]["m"]


def test_lookup_csv_row_checks_bse_code_when_nse_code_blank(tmp_path: Path, monkeypatch):
    csv_fp = tmp_path / "quality_growth_20261227_215313.csv"
    csv_fp.write_text(
        "NSE Code,BSE Code,ISIN,PE TTM\n,534535.0,INE958L01034,6.47\nJAYBARMARU,520066,INE571B01028,7.76\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(ui_server.config, "EXPORTS_DIR", tmp_path)
    row, src, isin = ui_server._lookup_csv_row("534535")
    assert src == "quality_growth_20261227_215313.csv"
    assert row is not None and float(row["PE TTM"]) == 6.47
    assert isin == "INE958L01034"


def test_shortlist_excludes_tickers_whose_latest_verdict_is_skip_or_no_action(tmp_path: Path, monkeypatch):
    jdb = tmp_path / "journal.db"
    j = ResearchJournal(jdb)
    j.log_entries("t1", [{"ticker": "DOWNGRADED", "action": "ALERT_ONLY", "conviction_score": 7, "track": "swing"}])
    j.log_entries("t2", [{"ticker": "DOWNGRADED", "action": "SKIP", "conviction_score": 2, "track": "swing"}])
    j.log_entries("t1", [{"ticker": "ACTIVE", "action": "TRACK_WAIT_FOR_ENTRY", "conviction_score": 6, "track": "long_term"}])
    monkeypatch.setattr(ui_server, "JOURNAL_DB", jdb)
    sl = ui_server.api_shortlist()
    all_tickers = [x["ticker"] for arr in sl["buckets"].values() for x in arr]
    assert all_tickers == ["ACTIVE"]


def test_story_executive_brief_splits_buy_radar_skip_and_enriches_ltp(tmp_path: Path, monkeypatch):
    import sqlite3
    from langgraph.checkpoint.sqlite import SqliteSaver
    import graph

    cp_db = tmp_path / "cp.db"
    j_db = tmp_path / "journal.db"
    j = ResearchJournal(j_db)
    j.log_scan_quality(
        {
            "thread_id": "t_brief",
            "screener": "quality_growth",
            "regime": "NEUTRAL",
            "sub_regime": "SIDEWAYS_CHOP",
            "playbook_preferred_screener": "self_pe_reset_compounders",
            "commander_selected_screener": "quality_growth",
            "eval_count": 2,
            "ltp_populated_pct": 100.0,
            "sector_populated_pct": 100.0,
            "trigger_rule_pct": 100.0,
        }
    )

    conn = sqlite3.connect(str(cp_db), check_same_thread=False)
    try:
        app_g = graph.build_graph(
            checkpointer=SqliteSaver(conn),
            screener_fn=lambda *_a, **_kw: [{"ticker": "AAA", "LTP": 120.5}, {"ticker": "BBB", "LTP": 55.0}],
            snapshot_fn=lambda t: {"ticker": t, "url": f"https://trendlyne.com/equity/1/{t}/"},
            market_pulse_fn=lambda: {"status": "ok", "indices": {"NIFTY50": "+0.1%"}, "breadth": {"advances": 25, "declines": 25, "ratio": 1.0}, "nifty_trend": {"pct_vs_dma50": -0.5, "pct_vs_dma200": 2.0}},
            commander_chain=type("C", (), {"invoke": lambda _s, _m: graph.CommanderDecision(selected_screener="quality_growth", rank_preset="quality", reasoning="r")})(),
            analyst_chain=type("A", (), {"invoke": lambda _s, _m: graph.AnalystBatch(evaluations=[
                graph.StockEvaluation(ticker="AAA", conviction_score=6, bull_points=["LTP 120.5 [screener]"], bear_risks=["Weak"], recommended_action="TRACK_WAIT_FOR_ENTRY", one_line_verdict="Wait for DMA", revisit_trigger="Above 130"),
                graph.StockEvaluation(ticker="BBB", conviction_score=4, bull_points=["LTP 55 [screener]"], bear_risks=["Vol"], recommended_action="VERIFY_GAP", one_line_verdict="Skip"),
            ])})(),
        )
        cfg = {"configurable": {"thread_id": "t_brief"}}
        app_g.invoke({"user_goal": "Test brief", "attempt": 1, "active_filters": {}}, config=cfg)
    finally:
        conn.close()

    monkeypatch.setattr(ui_server.config, "CHECKPOINTS_DB", cp_db)
    monkeypatch.setattr(ui_server, "JOURNAL_DB", j_db)
    story = ui_server.api_run_story("t_brief")
    assert story["action_counts"] == {"buy": 0, "radar": 1, "alert": 0, "skip": 1}
    assert "0 buy signals" in story["executive_takeaway"]
    assert story["playbook_preferred_screener"] == "self_pe_reset_compounders"
    assert story["commander_selected_screener"] == "quality_growth"
    assert "skipping Pass 2" in story["router_note"]
    ltp_by_t = {e["ticker"]: e.get("ltp") for e in story["evaluations"]}
    assert ltp_by_t["AAA"] == 120.5
    assert ltp_by_t["BBB"] == 55.0


def test_api_refresh_market_uses_real_signatures(tmp_path: Path, monkeypatch):
    from tl_tools.approved import external_sentiment, global_macro, upcoming_events

    monkeypatch.setattr(ui_server, "CACHE_DB", tmp_path / "cache.db")
    monkeypatch.setattr(global_macro, "fetch_global_macro", lambda *, cache=None, force_refresh=False: {"status": "ok"})
    monkeypatch.setattr(
        external_sentiment,
        "fetch_external_sentiment",
        lambda *, cache=None, force_refresh=False: {"status": "ok", "tickertape_mmi": {"status": "ok"}, "cnn_fear_greed": {}},
    )
    monkeypatch.setattr(
        upcoming_events,
        "fetch_upcoming_event_calendar",
        lambda *, cache=None, force_refresh=False: {"status": "ok"},
    )
    out = ui_server.api_refresh_market(ui_server.MarketRefreshRequest(include_pulse=False, confirm=True))
    assert out["errors"] == []
    assert out["results"] == {
        "global_macro": "ok",
        "tickertape_mmi": "ok",
        "cnn_fear_greed": "unavailable",
        "upcoming_events": "ok",
    }


def test_pipeline_run_full_handles_offline_cdp_and_releases_lock(monkeypatch):
    import queue

    monkeypatch.setattr(ui_server, "_check_cdp_status", lambda: {"online": False, "browser": ""})
    resp = ui_server.api_run_full_analysis(ui_server.FullAnalysisRequest(confirm=True))
    tid = resp["thread_id"]
    q = ui_server._ACTIVE_STREAMS[tid]["queue"]
    events = []
    while True:
        try:
            item = q.get(timeout=5)
        except queue.Empty:
            break
        if item is None:
            break
        events.append(item)
    assert any(e.get("event") == "error" and "offline" in str(e.get("error", "")).lower() for e in events)
    assert not ui_server._RUN_LOCK.locked()


def test_prefer_ipv4_respects_opt_out(monkeypatch):
    import socket
    import urllib3.util.connection as uconn
    from tl_tools.core.net import prefer_ipv4_if_enabled

    orig = uconn.allowed_gai_family
    try:
        monkeypatch.setenv("TL_ALLOW_IPV6", "1")
        assert prefer_ipv4_if_enabled() is False
        monkeypatch.delenv("TL_ALLOW_IPV6", raising=False)
        assert prefer_ipv4_if_enabled() is True
        assert uconn.allowed_gai_family() == socket.AF_INET
    finally:
        uconn.allowed_gai_family = orig




