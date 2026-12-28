"""Final live-verification regression tests: CSP, probe confirm, staged audit, financial backfill, PDF fallback."""

from __future__ import annotations

import contextlib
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
from tl_tools.core import verifier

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
