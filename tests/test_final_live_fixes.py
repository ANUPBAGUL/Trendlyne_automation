"""Final live-verification regression tests: CSP, probe confirm, staged audit, financial backfill, PDF fallback."""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import tool_promoter
from fastapi.testclient import TestClient

import config
import graph
import single_stock_research
import tools
import ui_server
from tl_tools.approved import nse_announcements, stock_section, upstox_data
from tl_tools.core import scoring, signal_card, verifier
from tl_tools.core.rules import check_red_flags

BASE_URL = "http://127.0.0.1:8765"


def _client() -> TestClient:
    return TestClient(ui_server.app, base_url=BASE_URL)


def test_csp_header_present_on_ok_and_blocked_responses():
    c = _client()
    ok = c.get("/api/health")
    assert ok.status_code == 200
    csp = ok.headers.get("content-security-policy", "")
    assert "default-src 'self'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "script-src 'self'" in csp
    blocked = c.get("/api/health", headers={"Host": "evil.example"})
    assert blocked.status_code == 403
    assert "default-src 'self'" in blocked.headers.get("content-security-policy", "")


def test_readonly_probe_endpoints_require_confirm(monkeypatch):
    c = _client()
    assert c.post("/api/sandbox/probe", json={"ticker": "INFY", "mode": "filings", "confirm": False}).status_code == 400
    assert c.post("/api/upstox/check", json={}).status_code == 400

    monkeypatch.setattr(
        ui_server.nse_announcements,
        "fetch_stock_announcements",
        lambda *_a, **_kw: {"status": "ok", "summary": "stub"},
    )
    r = c.post("/api/sandbox/probe", json={"ticker": "INFY", "mode": "filings", "confirm": True})
    assert r.status_code == 200 and r.json()["summary"] == "stub"

    import upstox_auth

    monkeypatch.setattr(upstox_auth, "check_token_status", lambda *_a, **_kw: {"status": "ok", "ok": True})
    r2 = c.post("/api/upstox/check", json={"confirm": True})
    assert r2.status_code == 200 and r2.json()["ok"] is True


def test_staged_test_audit_blocks_pandas_and_rejects_pycache(tmp_path):
    staging = tmp_path / "staging"
    d = staging / "pd_evil"
    d.mkdir(parents=True)
    (d / "tool.py").write_text("from tl_tools.core.rules import rank_candidates\ndef run(rows, top_n=5):\n    return {'top': []}\n", encoding="utf-8")
    (d / "test_tool.py").write_text(
        "import pandas as pd\nfrom pathlib import Path\ndef test_x():\n    pd.read_csv('data/secret.csv')\n",
        encoding="utf-8",
    )
    (d / "SPEC.md").write_text("# pd_evil\nMenu: - pd_evil(rows, top_n): x\n", encoding="utf-8")
    res = tool_promoter.validate_staged_tool("pd_evil", staging_dir=staging, run_pytest=False)
    assert res["passed"] is False
    assert any("test_tool.py" in e for e in res["errors"])

    d2 = staging / "cache_evil"
    d2.mkdir(parents=True)
    (d2 / "tool.py").write_text("from tl_tools.core.rules import rank_candidates\ndef run(rows, top_n=5):\n    return {'top': []}\n", encoding="utf-8")
    (d2 / "test_tool.py").write_text("def test_x():\n    assert True\n", encoding="utf-8")
    (d2 / "SPEC.md").write_text("# cache_evil\nMenu: - cache_evil(rows, top_n): x\n", encoding="utf-8")
    pyc = d2 / "__pycache__"
    pyc.mkdir()
    (pyc / "tool.cpython-312.pyc").write_bytes(b"not-a-real-pyc")
    res2 = tool_promoter.validate_staged_tool("cache_evil", staging_dir=staging, run_pytest=False)
    assert res2["passed"] is False
    assert any("__pycache__" in e for e in res2["errors"])


def test_financials_metrics_backfilled_from_old_cache_highlights():
    old_payload = {
        "section": "financials",
        "status": "ok",
        "highlights": [
            "Quarterly Revenue Infosys Sep-2026 Quarterly Revenue is Rs 42,421 Cr which is growth of 8.3% YoY.",
            "Quarterly Net Profit Infosys Sep-2026 Quarterly Net Profit is Rs 7,893 Cr which is growth of 1.7% YoY.",
        ],
        "summary": "Quarterly Revenue growth of 8.3% YoY.",
    }
    metrics = stock_section.financials_to_metrics(old_payload)
    assert metrics["revenue_yoy_pct"] == 8.3
    assert metrics["pat_yoy_pct"] == 1.7
    snap, ok = graph._apply_section_data_to_snapshot({"ticker": "INFY"}, "financials", old_payload)
    assert ok is True
    assert snap["financials_yoy"]["revenue_yoy_pct"] == 8.3

    md = single_stock_research._format_single_report_md(
        {
            "ticker": "INFY",
            "horizon": "long_term",
            "mode": "deterministic_only",
            "financials": old_payload,
            "shareholding": {},
            "red_flags": [],
            "sizing": {},
            "verification": {},
            "evaluation": {},
        }
    )
    assert "Qtr Rev YoY `8.3%`" in md
    assert "Qtr REV" not in md
    assert "Qtr PAT YoY `1.7%`" in md


def test_pdf_excerpt_falls_back_to_next_material_filing(monkeypatch):
    monkeypatch.setattr(nse_announcements, "_fetch_bse_raw", lambda *_a, **_kw: [{"dummy": True}])
    monkeypatch.setattr(
        nse_announcements,
        "parse_and_rank_filings",
        lambda *_a, **_kw: {
            "source": "BSE",
            "status": "ok",
            "filings_count": 2,
            "filings": [
                {"date": "2026-12-23", "category": "CONCALL", "headline": "Concall", "pdf_url": "https://www.bseindia.com/xml-data/corpfiling/AttachLive/a.pdf"},
                {"date": "2026-12-22", "category": "CATALYST", "headline": "Order win", "pdf_url": "https://www.bseindia.com/xml-data/corpfiling/AttachLive/b.pdf"},
            ],
            "concall_highlights": [],
            "red_flag_filings": [],
            "summary": "filings",
        },
    )
    calls = []

    def fake_extract(url, **_kw):
        calls.append(url)
        return "" if len(calls) == 1 else "Order win excerpt"

    monkeypatch.setattr(nse_announcements, "extract_pdf_excerpt", fake_extract)
    out = nse_announcements.fetch_stock_announcements("ABC", bse_code="500001", cache=None)
    assert len(calls) == 2
    assert out["top_pdf_excerpt"] == "Order win excerpt"
    assert out["top_pdf_category"] == "CATALYST"


def test_snapshot_extracts_bse_code_and_offline_defaults_are_isolated():
    snap = tools.extract_snapshot_from_text(
        "INFY",
        "https://trendlyne.com/equity/630/INFY/infosys-ltd/",
        "NSE: INFY\nBSE: 500209\nDurability Score: 82/100\nDay RSI: 55.0\n",
    )
    assert snap["bse_code"] == "500209"
    inline_snap = tools.extract_snapshot_from_text(
        "INFY",
        "https://trendlyne.com/equity/630/INFY/infosys-ltd/",
        "Infosys Ltd.\nNSE: INFY | BSE: 500209\nDurability Score: 82/100\nDay RSI: 55.0\n",
    )
    assert inline_snap["bse_code"] == "500209"
    assert single_stock_research._resolve_bse_code("INFY", {"BSE Code": 500209.0}, {}) == "500209"
    assert single_stock_research._resolve_bse_code("500209", {}, {}) == "500209"

    base_data = (config.BASE_DIR / "data").resolve()
    assert upstox_data.DEFAULT_INSTRUMENT_MAP_PATH.resolve() != (base_data / "upstox_nse_map.json").resolve()
    assert tool_promoter.STAGING_DIR.resolve() != (config.BASE_DIR / "tl_tools" / "staging").resolve()
    assert tool_promoter.APPROVED_DIR.resolve() != (config.BASE_DIR / "tl_tools" / "approved").resolve()
    import page_profiler

    assert page_profiler.REQUESTS_DIR.resolve() != (base_data / "tool_requests").resolve()
    assert base_data not in config.DATA_DIR.resolve().parents


def test_single_stock_research_passes_bse_code_and_consumes_filings(monkeypatch):
    seen: dict = {}

    def fake_filings(ticker, *, bse_code=None, cache=None):
        seen["ticker"] = ticker
        seen["bse_code"] = bse_code
        return {
            "source": "BSE",
            "status": "ok",
            "filings_count": 2,
            "filings": [
                {"date": "2026-12-23", "category": "EARNINGS", "headline": "Financial results Q3"}
            ],
            "red_flag_filings": [],
            "concall_highlights": [],
            "summary": "[EARNINGS 2026-12-23] Financial results Q3",
            "top_pdf_excerpt": "Revenue grew 8.3% YoY.",
            "top_pdf_category": "EARNINGS",
            "top_pdf_date": "2026-12-23",
        }

    monkeypatch.setattr(nse_announcements, "fetch_stock_announcements", fake_filings)
    res = single_stock_research.research_single_stock(
        "INFY",
        horizon="long_term",
        use_llm=False,
        save_report=False,
        persist_journal=False,
        snapshot_fn=lambda t: {
            "ticker": t,
            "url": "https://trendlyne.com/equity/630/INFY/infosys-ltd/",
            "bse_code": "500209",
            "stock_name": "Infosys",
        },
        section_fn=lambda _u, sec: (
            {"status": "ok", "summary": "Quarterly revenue grew", "metrics": {"revenue_yoy_pct": 8.3}}
            if sec == "financials"
            else {"status": "ok", "summary": "Promoter stable", "latest_pct": {"promoter": 13.9}}
        ),
        upstox_fn=lambda _k: ([], "error"),
        upcoming_events_fn=lambda _t: [],
        sector_rotation_fn=lambda: [],
        regime={"stance": "NEUTRAL"},
    )
    assert seen == {"ticker": "INFY", "bse_code": "500209"}
    assert "filings" in res["sources"] and "announcements" in res["sources"]
    assert "Financial results Q3" in res["filings_summary"]
    assert "Revenue grew 8.3% YoY." in res["top_pdf_excerpt"]
    assert "**Filings (BSE)**" in res["markdown"]
    assert "**Filing Excerpt**" in res["markdown"]


def test_nse_announcements_use_official_in_domain_and_validate_final_host(monkeypatch):
    assert "nseindia.in" in nse_announcements.NSE_HOME_URL
    assert "nseindia.in" in nse_announcements.NSE_ANN_URL

    class FakeResp:
        def __init__(self, status_code, url, payload=None, content_type="application/json"):
            self.status_code = status_code
            self.url = url
            self._payload = payload
            self.headers = {"content-type": content_type}

        def json(self):
            return self._payload

    class FakeSession:
        def __init__(self, final_url):
            self.headers = {}
            self.calls = []
            self.final_url = final_url

        def get(self, url, **_kw):
            self.calls.append(url)
            if url == nse_announcements.NSE_HOME_URL:
                return FakeResp(200, url, content_type="text/html")
            return FakeResp(
                200,
                self.final_url,
                [{"an_dt": "24-Dec-2026", "desc": "Results", "attchmntText": "Financial results"}],
            )

    good_sess = FakeSession("https://www.nseindia.in/api/corporate-announcements?symbol=INFY")
    monkeypatch.setattr(nse_announcements.requests, "Session", lambda: good_sess)
    rows = nse_announcements._fetch_nse_raw("INFY")
    assert rows and len(rows) == 1
    assert good_sess.calls == [
        nse_announcements.NSE_HOME_URL,
        nse_announcements.NSE_ANN_URL,
    ]

    bad_sess = FakeSession("https://evil.example.com/api/corporate-announcements")
    monkeypatch.setattr(nse_announcements.requests, "Session", lambda: bad_sess)
    assert nse_announcements._fetch_nse_raw("INFY") is None


def test_screener_timeout_retries_once_but_auth_failure_never_retries(monkeypatch):
    opens = {"n": 0}

    @contextlib.contextmanager
    def fake_open():
        opens["n"] += 1
        attempt = opens["n"]

        def goto(*_a, **_kw):
            if attempt == 1:
                raise TimeoutError("page.goto timed out")

        yield SimpleNamespace(goto=goto)

    def fake_trigger(_page, out_path):
        Path(out_path).write_text("NSE Code,BSE Code,Stock,PE TTM\nINFY,500209,Infosys,20\n", encoding="utf-8")
        return "stub"

    monkeypatch.setattr(tools, "open_trendlyne_page", fake_open)
    monkeypatch.setattr(tools, "_polite_pause", lambda: None)
    monkeypatch.setattr(tools, "_check_auth_or_challenge", lambda _p: None)
    monkeypatch.setattr(tools, "trigger_screener_csv_download", fake_trigger)
    monkeypatch.setattr(tools, "SCREENER_RETRY_BACKOFF_SEC", 0)
    monkeypatch.setattr(
        tools,
        "filter_screener_csv_with_meta",
        lambda *_a, **_kw: ([{"ticker": "INFY"}], {"raw_row_count": 1}),
    )
    rows, _meta = tools.export_and_filter_screener_with_meta(
        "https://trendlyne.com/screener/1/", filters={}, screener_key="retry_test"
    )
    assert rows == [{"ticker": "INFY"}]
    assert opens["n"] == 2

    opens_auth = {"n": 0}

    @contextlib.contextmanager
    def fake_open_auth():
        opens_auth["n"] += 1

        def goto(*_a, **_kw):
            raise tools.AuthRequiredError("captcha")

        yield SimpleNamespace(goto=goto)

    monkeypatch.setattr(tools, "open_trendlyne_page", fake_open_auth)
    with pytest.raises(tools.AuthRequiredError):
        tools.export_and_filter_screener_with_meta(
            "https://trendlyne.com/screener/1/", filters={}, screener_key="auth_test"
        )
    assert opens_auth["n"] == 1


def test_origin_and_sec_fetch_site_guard_on_mutations():
    c = _client()
    path = "/api/runs/fake_thread/decision"
    payload = {"decision": "decline", "confirm": False}
    assert c.post(path, json=payload, headers={"Origin": "https://evil.example.com"}).status_code == 403
    assert (
        c.post(
            path,
            json=payload,
            headers={"Origin": "http://127.0.0.1:8765,https://evil.example.com"},
        ).status_code
        == 403
    )
    assert (
        c.post(
            path,
            json=payload,
            headers={"Origin": "http://127.0.0.1:8765", "Sec-Fetch-Site": "cross-site"},
        ).status_code
        == 403
    )
    assert (
        c.post(
            path,
            json=payload,
            headers={"Origin": "http://127.0.0.1:8765", "Sec-Fetch-Site": "same-origin"},
        ).status_code
        == 400
    )
    assert (
        c.post(
            path,
            json=payload,
            headers={"Origin": "http://localhost:8765", "Sec-Fetch-Site": "none"},
        ).status_code
        == 400
    )


def test_confirmed_mutation_routes_execute_with_stubbed_services(monkeypatch, tmp_path):
    c = _client()

    calls: list[dict] = []
    monkeypatch.setattr(
        ui_server.platform_scout,
        "run_scout",
        lambda **kw: calls.append(kw) or {"offline": True, "staged": []},
    )
    r = c.post("/api/scout/run", json={"offline": True, "dynamic": False, "stage_top": 0, "confirm": True})
    assert r.status_code == 200 and calls and calls[0]["offline"] is True

    class FakeJournal:
        def __init__(self, _path):
            pass

        def list_due_reviews(self, **_kw):
            return []

    monkeypatch.setattr(ui_server, "ResearchJournal", FakeJournal)
    monkeypatch.setattr(ui_server.upstox_data, "fetch_daily_candles", lambda *_a, **_kw: ([], "unavailable"))
    monkeypatch.setattr(
        ui_server.journal_review,
        "save_reviews_summary",
        lambda rows, out_path=None: tmp_path / "reviews.json",
    )
    r2 = c.post("/api/journal/review", json={"confirm": True})
    assert r2.status_code == 200 and r2.json()["saved"].endswith("reviews.json")

    monkeypatch.setattr(
        ui_server.backtest_lab,
        "analyze_local",
        lambda save_outputs=True: {
            "updated_at": "2026-12-28",
            "results": [{"label": "demo"}],
            "blockers": {},
            "report_path": "r.md",
        },
    )
    r3 = c.post("/api/backtests/analyze", json={"confirm": True})
    assert r3.status_code == 200 and r3.json()["results"][0]["label"] == "demo"

    class FakeBench:
        def __init__(self, _path):
            pass

        def sync_from_journal(self):
            return {"synced": 2}

    monkeypatch.setattr(ui_server.bench_tracker, "BenchTracker", FakeBench)
    r4 = c.post("/api/bench/sync", json={"confirm": True})
    assert r4.status_code == 200 and r4.json()["synced"] == 2

    monkeypatch.setattr(ui_server, "validate_staged_tool", lambda name, run_pytest=True: {"passed": True, "tool_name": name})
    r5 = c.post("/api/tools/demo_tool/check", json={"confirm": True})
    assert r5.status_code == 200 and r5.json()["passed"] is True

    monkeypatch.setattr("subprocess.run", lambda *_a, **_kw: SimpleNamespace(returncode=0, stdout="started", stderr=""))
    r6 = c.post("/api/scheduler/run_now", json={"task": "TrendlyneBenchTracker", "confirm": True})
    assert r6.status_code == 200 and r6.json()["status"] == "started"

    monkeypatch.setattr(
        ui_server.event_radar,
        "run_event_radar",
        lambda max_stocks=25, save_report=True: ({"status": "ok", "candidates": []}, None),
    )
    r7 = c.post("/api/radar/run", json={"max_stocks": 5, "confirm": True})
    assert r7.status_code == 200

    monkeypatch.setattr(ui_server.audit_report, "run_audit", lambda tickers=None, max_stocks=4: {"status": "ok"})
    r8 = c.post("/api/audit/run", json={"tickers": "INFY", "max_stocks": 1, "confirm": True})
    assert r8.status_code == 200 and r8.json()["status"] == "ok"


def _base_cap_bundle():
    snap = {
        "url": "https://trendlyne.com/equity/1/TEST/test-ltd/",
        "snapshot_status": "ok",
        "dvm_summary": "Durability Score: 90/100",
        "technicals_summary": "Day RSI: 58.0 | Day MACD: 1.0",
        "upstox_tech": {
            "ltp": 100.0,
            "pct_vs_dma50": 4.0,
            "pct_vs_dma200": 12.0,
            "rsi_14": 58.0,
            "vol_ratio_20d": 1.2,
            "atr_14_pct": 3.0,
            "rs_vs_nifty_1m": 5.0,
        },
    }
    return {
        "ticker": "TEST",
        "metrics": {
            "Durability Score": 90,
            "Valuation Score": 75,
            "Momentum Score": 80,
            "ROE Annual %": 25,
            "PE TTM": 16,
            "Revenue YoY Growth %": 20,
            "Net Profit YoY Growth %": 30,
        },
        "snapshot": snap,
        "red_flags": [],
        "surveillance_status": "ok",
        "book_context": {},
        "classification": {"entry_timing": "READY", "track": "long_term"},
    }


def _strong_eval(action="ADD_TO_WATCHLIST", score=8):
    return {
        "ticker": "TEST",
        "conviction_score": score,
        "recommended_action": action,
        "bull_points": ["ROE 25% [screener]"],
        "bear_risks": ["Risk noted [snapshot]"],
        "one_line_verdict": "Strong setup.",
    }


def test_connector_spec_validation_blocks_staged_url_mode_or_cap_tampering(tmp_path):
    staging = tmp_path / "staging"
    d = staging / "evil_connector"
    d.mkdir(parents=True)
    (d / "tool.py").write_text("def run(rows, top_n=5):\n    return {'top': []}\n", encoding="utf-8")
    (d / "test_tool.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    (d / "SPEC.md").write_text("# evil_connector\nMenu: - evil_connector(rows, top_n) [1pg]: x\n", encoding="utf-8")
    base_spec = {
        "name": "evil_connector",
        "url": "https://trendlyne.com/equity/calendar/all/all/",
        "mode": "table",
        "table_index": 0,
        "column_map": None,
        "json_path": "",
        "fields": [],
        "ttl_hours": 4.0,
        "max_items": 12,
        "max_chars": 2200,
    }
    (d / "connector_spec.json").write_text(json.dumps(base_spec), encoding="utf-8")
    ok = tool_promoter.validate_staged_tool("evil_connector", staging_dir=staging, run_pytest=False)
    assert ok["passed"] is True, ok["errors"]

    for patch in (
        {"url": "http://trendlyne.com/equity/calendar/all/all/"},
        {"url": "https://evil.example.com/steal"},
        {"mode": "script"},
        {"max_items": 999},
        {"ttl_hours": 0.1},
    ):
        bad_spec = dict(base_spec, **patch)
        (d / "connector_spec.json").write_text(json.dumps(bad_spec), encoding="utf-8")
        bad = tool_promoter.validate_staged_tool("evil_connector", staging_dir=staging, run_pytest=False)
        assert bad["passed"] is False, patch
        assert any("connector_spec.json" in e for e in bad["errors"]), bad["errors"]

    (d / "connector_spec.json").write_text(
        json.dumps(dict(base_spec, url="https://trendlyne.com/equity/calendar/all/all/")),
        encoding="utf-8",
    )


def test_quant_and_surveillance_caps_are_hard_verifier_and_proposal_gates():
    # Stage-I ASM is a warning flag, but must still hard-cap score/action and block proposals.
    bundle = _base_cap_bundle()
    bundle["red_flags"] = [
        {"code": "ASM_GSM_SURVEILLANCE", "severity": "warning", "detail": "Long Term Stage I"}
    ]
    updated, res = verifier.verify_evaluation(
        _strong_eval("PRIORITY_WATCHLIST"),
        bundle,
        {"screener", "snapshot", "rules", "red_flag", "red_flags"},
        min_conviction_for_action=7,
    )
    assert "surveillance_cap" in res["gate_reasons"]
    assert res["action_downgraded"] is True
    assert res["final_action"] == "TRACK_WAIT_FOR_ENTRY"
    assert updated["conviction_score"] <= 4
    assert graph._build_proposed_actions([updated], 7) == []

    # Broken trend cap (DMA200 < 0 and RS1M < -5) must cap score/action.
    broken = _base_cap_bundle()
    broken["snapshot"]["upstox_tech"].update({"pct_vs_dma200": -12.0, "rs_vs_nifty_1m": -8.5})
    updated_b, res_b = verifier.verify_evaluation(
        _strong_eval("PRIORITY_WATCHLIST"), broken, {"screener", "snapshot", "rules"}, min_conviction_for_action=7
    )
    assert "broken_trend_cap" in res_b["gate_reasons"]
    assert res_b["final_action"] == "TRACK_WAIT_FOR_ENTRY"
    assert updated_b["conviction_score"] <= 5
    assert graph._build_proposed_actions([updated_b], 7) == []

    # A stricter earlier cap (missing snapshot -> VERIFY_GAP) must not be weakened by surveillance.
    missing_snap = _base_cap_bundle()
    missing_snap["snapshot"] = {}
    missing_snap["red_flags"] = [{"code": "ASM_GSM_SURVEILLANCE", "severity": "warning", "detail": "Stage I"}]
    updated_m, res_m = verifier.verify_evaluation(
        _strong_eval("PRIORITY_WATCHLIST"),
        missing_snap,
        {"screener", "snapshot", "rules", "red_flag", "red_flags"},
        min_conviction_for_action=7,
    )
    assert res_m["final_action"] == "VERIFY_GAP"
    assert "missing_verified_snapshot" in res_m["gate_reasons"]
    assert "surveillance_cap" in res_m["gate_reasons"]

    # Unadjusted split/corp-action suspect must hard-block to VERIFY_GAP and never propose.
    split = _base_cap_bundle()
    split["snapshot"]["upstox_tech"].update({"corp_action_suspect": True, "corp_action_jump_pct": -66.7})
    split["red_flags"] = check_red_flags(split)
    updated_c, res_c = verifier.verify_evaluation(
        _strong_eval("PRIORITY_WATCHLIST"),
        split,
        {"screener", "snapshot", "rules", "red_flag", "red_flags"},
        min_conviction_for_action=7,
    )
    assert "CORP_ACTION_SUSPECT" in {f["code"] for f in split["red_flags"]}
    assert "corp_action_suspect" in res_c["gate_reasons"]
    assert res_c["final_action"] == "VERIFY_GAP"
    assert graph._build_proposed_actions([updated_c], 7) == []
    # Defense in depth even if a caller skips verifier entirely.
    assert graph._build_proposed_actions(
        [{"ticker": "SPLIT", "conviction_score": 8, "recommended_action": "PRIORITY_WATCHLIST", "corp_action_suspect": True}],
        7,
    ) == []
    # A flag-only CORP_ACTION_SUSPECT (without ut.corp_action_suspect) must still suppress the plan.
    flag_only = _base_cap_bundle()
    flag_only["red_flags"] = [{"code": "CORP_ACTION_SUSPECT", "severity": "critical", "detail": "split"}]
    plan_flag_only = scoring.compute_trade_plan(flag_only, track="long_term")
    assert plan_flag_only["corp_action_suspect"] is True
    assert plan_flag_only["target_price"] is None and plan_flag_only["invalidation_price"] is None
    repaired_flag_only = scoring.apply_quant_layer(
        {"ticker": "SPLIT", "invalidation_price": 90.0, "target_price": 130.0, "recommended_action": "NO_ACTION"},
        flag_only,
    )
    assert repaired_flag_only["corp_action_suspect"] is True
    assert repaired_flag_only["target_price"] is None


def test_graph_analyst_bundle_carries_consensus_and_delivery_into_quant_plan():
    class _Chain:
        def invoke(self, _messages, *_args, **_kwargs):
            return graph.AnalystBatch(
                evaluations=[
                    graph.StockEvaluation(
                        ticker="TEST",
                        conviction_score=6,
                        recommended_action="ALERT_ONLY",
                        bull_points=["Durability 85 [screener]"],
                        bear_risks=["Thin coverage [snapshot]"],
                        one_line_verdict="Balanced setup.",
                    )
                ]
            )

    snap = {
        "ticker": "TEST",
        "url": "https://trendlyne.com/equity/1/TEST/test/",
        "snapshot_status": "ok",
        "dvm_summary": "Durability Score: 85/100",
        "upstox_tech": {
            "ltp": 100.0,
            "pct_vs_dma50": 4.0,
            "pct_vs_dma200": 10.0,
            "rsi_14": 58.0,
            "vol_ratio_20d": 1.2,
            "atr_14_pct": 3.0,
            "rs_vs_nifty_1m": 4.0,
            "high_52w": 130.0,
        },
        "consensus_metrics": {"target_price": 125.0, "upside_pct": 25.0, "rating": "STRONG BUY"},
        "delivery": {"latest_delivery_pct": 62.0, "week_avg_delivery_pct": 52.0, "delivery_chg_pp": 10.0, "rising": True, "up_day": True},
    }
    cand = {
        "ticker": "TEST",
        "stock_name": "Test Ltd",
        "Durability Score": 85,
        "Valuation Score": 65,
        "Momentum Score": 68,
        "PE TTM": 20.0,
        "ROE Annual %": 22.0,
        "ROCE Annual %": 24.0,
        "Revenue YoY Growth %": 18.0,
        "Net Profit YoY Growth %": 24.0,
    }
    app = graph.build_graph(
        screener_fn=lambda *_a, **_kw: [cand],
        snapshot_fn=lambda _t: snap,
        market_pulse_fn=lambda: None,
        analyst_chain=_Chain(),
    )
    state = {
        "user_goal": "test",
        "attempt": 1,
        "selected_screener": "quality_growth",
        "horizon": "long_term",
        "filtered_candidates": [cand],
        "deep_snapshots": [snap],
        "market_pulse": {},
        "market_regime": {"stance": "NEUTRAL"},
        "market_events": {},
        "executed_sources": ["screener", "snapshot", "consensus", "delivery"],
        "execution_logs": [],
        "data_gaps": [],
    }
    out = app.nodes["analyst"].bound.func(state)
    bundle = out["evidence_bundles"][0]
    assert bundle["consensus"]["target_price"] == 125.0
    assert bundle["delivery"]["rising"] is True
    ev = out["raw_evaluations"][0]
    assert ev["consensus_reference"] == 125.0
    assert ev["target_source"] != "consensus_target"
    assert ev["quant_components"]["delivery_adj"] == 0.25
    assert "ENTRY:" in signal_card.format_signal_card_prompt(out["signal_cards"]["TEST"])


def test_delivery_and_consensus_sections_wire_into_plan_scoring_and_signal_card():
    snap = {
        "ticker": "TEST",
        "url": "https://trendlyne.com/equity/1/TEST/test/",
        "snapshot_status": "ok",
        "upstox_tech": {
            "ltp": 100.0,
            "pct_vs_dma50": 4.0,
            "pct_vs_dma200": 10.0,
            "rsi_14": 58.0,
            "vol_ratio_20d": 1.2,
            "atr_14_pct": 3.0,
            "rs_vs_nifty_1m": 4.0,
            "high_52w": 130.0,
        },
    }
    deliv = stock_section.parse_delivery_analysis_rows(
        [
            ["24 Dec '26", "6863", "4250", "62.0%", "2.0%", "Rising delivery", "8567", "52.0%", "1940"],
            ["23 Dec '26", "6147", "3000", "48.0%", "0%", "", "7963", "50.0%", "1990"],
        ]
    )
    assert deliv["delivery_chg_pp"] == 10.0 and deliv["rising"] is True and deliv["up_day"] is True
    snap, applied = graph._apply_section_data_to_snapshot(snap, "delivery", deliv)
    assert applied is True and snap["delivery"]["delivery_chg_pp"] == 10.0
    cons = stock_section.parse_consensus_estimates_text(
        "Test Ltd has a share price target of Rs 125, with an upside of 25%. "
        "The consensus recommendation from 20 analysts for Test Ltd is STRONG BUY"
    )
    snap, applied_c = graph._apply_section_data_to_snapshot(snap, "consensus", cons)
    assert applied_c is True and snap["consensus_metrics"]["target_price"] == 125.0

    bundle = {
        "ticker": "TEST",
        "metrics": {
            "Durability Score": 80,
            "Valuation Score": 65,
            "Momentum Score": 68,
            "PE TTM": 20.0,
            "ROE Annual %": 22.0,
            "ROCE Annual %": 24.0,
            "Revenue YoY Growth %": 18.0,
            "Net Profit YoY Growth %": 24.0,
        },
        "snapshot": snap,
        "delivery": snap["delivery"],
        "consensus": snap["consensus_metrics"],
        "red_flags": [],
        "classification": {"entry_timing": "READY", "track": "long_term"},
    }
    plan = scoring.compute_trade_plan(bundle, track="long_term")
    assert plan["target_price"] == 130.0 and plan["target_source"] == "high_52w"
    assert plan["consensus_reference"] == 125.0
    q = scoring.compute_quant_score(bundle)
    assert q["quant_components"]["delivery_adj"] == 0.25
    assert q["quant_components"]["consensus_adj"] == 0.25
    card = signal_card.build_signal_card(bundle, quant_result=q, trade_plan=plan)
    joined_bull = " ".join(card["bull_signals"])
    assert "DELIVERY:" in joined_bull and "CONSENSUS:" in joined_bull


@pytest.mark.parametrize(
    ("flag_code", "expected_reason", "expected_action"),
    [
        ("EARNINGS_QUALITY_LOW", "earnings_quality_or_pledge_flag", "VERIFY_GAP"),
        ("HIGH_PROMOTER_PLEDGE", "earnings_quality_or_pledge_flag", "VERIFY_GAP"),
        ("SELL_THE_NEWS_RISK", "sell_the_news_risk", "TRACK_WAIT_FOR_ENTRY"),
    ],
)
def test_verifier_blocks_earnings_pledge_and_sell_news_flags(flag_code, expected_reason, expected_action):
    ev = {
        "ticker": "TEST",
        "conviction_score": 8,
        "recommended_action": "PRIORITY_WATCHLIST",
        "bull_points": [],
        "bear_risks": [],
        "one_line_verdict": "Clean setup.",
    }
    bundle = {
        "metrics": {},
        "snapshot": {
            "url": "https://trendlyne.com/equity/1/TEST/test-ltd/",
            "snapshot_status": "ok",
            "dvm_summary": "Durability Score: 80/100",
            "technicals_summary": "Day RSI: 55.0",
        },
        "surveillance_status": "ok",
        "red_flags": [{"code": flag_code, "severity": "warning"}],
    }
    updated, res = verifier.verify_evaluation(ev, bundle, executed_sources={"screener", "snapshot"})
    assert expected_reason in res["gate_reasons"]
    assert res["final_action"] == expected_action
    assert updated["recommended_action"] == expected_action
