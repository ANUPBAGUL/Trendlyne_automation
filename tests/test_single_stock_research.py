"""Offline unit tests for manual-trigger single_stock_research.py."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import bench_tracker
import single_stock_research
from tl_tools.core.journal import ResearchJournal


def _fake_candles(n: int = 210):
    d = date(2026, 1, 1)
    out = []
    for i in range(n):
        while d.weekday() >= 5:
            d += timedelta(days=1)
        px = 100.0 + i * 0.15
        out.append({"date": d.isoformat(), "open": px, "high": px * 1.01, "low": px * 0.99, "close": px, "volume": 500_000.0})
        d += timedelta(days=1)
    return out


def test_single_stock_research_deterministic_and_marks_bench_audited(tmp_path: Path):
    j_db = tmp_path / "journal.db"
    exports = tmp_path / "exports"
    j = ResearchJournal(j_db)
    j.log_entries("old", [{"ticker": "TESTCO", "quality_grade": "A", "action": "TRACK_WAIT_FOR_ENTRY", "run_date": "2026-10-01"}])
    bt = bench_tracker.BenchTracker(j_db)
    bt.sync_from_journal()

    res = single_stock_research.research_single_stock(
        "TESTCO",
        horizon="long_term",
        use_llm=False,
        snapshot_fn=lambda t: {"ticker": t, "url": "https://trendlyne.com/equity/1/TESTCO/testco/", "stock_name": "Test Co"},
        section_fn=lambda u, sec: (
            {"status": "ok", "summary": "Quarterly revenue declined", "metrics": {"revenue_yoy_pct": -18.0, "pat_yoy_pct": 22.0}}
            if sec == "financials"
            else ({"status": "ok", "summary": "Promoter holding 52%", "latest_pct": {"promoter": 52.0, "fii": 18.0}} if sec == "shareholding" else {})
        ),
        filings_fn=lambda t: {"announcements": [], "risk_alerts": []},
        upstox_fn=lambda k: (_fake_candles(), "ok"),
        journal_db=j_db,
        exports_dir=exports,
    )
    assert res["status"] == "ok"
    assert res["mode"] == "deterministic_only"
    assert "stock_section" in res["sources"]
    assert "financials" in res["sources"]
    assert "shareholding" in res["sources"]
    assert "buy_sell_zone" not in res["sources"]
    assert res["upstox_tech"]["ltp"] is not None
    # Nested stock_section metrics flattened properly -> triggers REVENUE_PROFIT_DIVERGENCE & clean markdown!
    assert "REVENUE_PROFIT_DIVERGENCE" in {f["code"] for f in res["red_flags"]}
    assert "Qtr Rev YoY `-18.0%`" in res["markdown"]
    assert "Promoter `52.0%`" in res["markdown"]
    assert "None%" not in res["markdown"]
    assert Path(res["report_path"]).is_file()
    # Bench row updated with fresh audit date (clears stale fundamentals!)
    pos = {p["ticker"]: p for p in bt.list_positions()}["TESTCO"]
    assert pos["last_fundamental_audit_date"] == date.today().isoformat()


def test_verifier_catches_trillion_unit_hallucination():
    from tl_tools.core.verifier import verify_evaluation

    ev = {
        "ticker": "PETRONET",
        "conviction_score": 8,
        "recommended_action": "PRIORITY_WATCHLIST",
        "bull_points": ["Operating cash flow avg ₹4.5T [screener]"],
        "bear_risks": [],
        "one_line_verdict": "Strong OCF",
    }
    bundle = {
        "metrics": {"Cash from Operating Act Ann": 4750.0, "ROE Annual %": 4.5},
        "snapshot": {"url": "https://trendlyne.com/equity/1025/PETRONET/petronet-lng-ltd/"},
        "red_flags": [],
    }
    updated, ver = verify_evaluation(ev, bundle, {"screener", "snapshot"})
    assert ver["passed"] is False
    assert any("non-Cr" in c for c in ver["contradictions"])
    assert updated["recommended_action"] != "PRIORITY_WATCHLIST"


def test_single_stock_research_invalid_ticker_raises():
    try:
        single_stock_research.research_single_stock("!!!", use_llm=False, save_report=False, persist_journal=False)
    except ValueError:
        return
    raise AssertionError("Expected ValueError for empty sanitized ticker")


def test_single_stock_research_valuation_forensics_parity(tmp_path: Path):
    res = single_stock_research.research_single_stock(
        "LOSECO",
        horizon="long_term",
        use_llm=False,
        save_report=False,
        persist_journal=False,
        snapshot_fn=lambda t: {"ticker": t, "url": "https://trendlyne.com/equity/7/LOSECO/l/", "sector": "INDUSTRIALS"},
        section_fn=lambda _u, sec: (
            {
                "status": "ok",
                "summary": "Annual Net Profit is Rs -10 Cr which is growth of -120% YoY.",
                "metrics": {"annual_pat_cr": -10.0, "quarterly_pat_cr": -2.0},
            }
            if sec == "financials"
            else {}
        ),
        filings_fn=lambda _t: {"announcements": [], "risk_alerts": []},
        upstox_fn=lambda _k: (_fake_candles(), "ok"),
        journal_db=tmp_path / "j.db",
    )
    forensic_codes = {f["code"] for f in (res.get("forensics") or {}).get("flags") or []}
    assert "FORENSIC_NEGATIVE_PROFIT" in forensic_codes
    assert (res.get("forensics") or {}).get("has_critical") is True
    assert (res.get("valuation") or {}).get("status") == "INSUFFICIENT"
    assert res["evaluation"]["recommended_action"] not in {
        "PRIORITY_WATCHLIST", "ADD_TO_WATCHLIST", "TRACK_WAIT_FOR_ENTRY"
    }
    assert "## Valuation & Forensics" in res["markdown"]
    assert "FORENSIC_NEGATIVE_PROFIT" in res["markdown"]
    # Failed/insufficient computations must not be advertised as citeable sources.
    assert "valuation" not in res["sources"] and "forensics" not in res["sources"]


def test_single_stock_research_guard_parity_and_deterministic_sizing(tmp_path: Path):
    res = single_stock_research.research_single_stock(
        "METALCO",
        horizon="long_term",
        use_llm=False,
        save_report=False,
        persist_journal=False,
        snapshot_fn=lambda t: {"ticker": t, "url": "https://trendlyne.com/equity/5/METALCO/m/", "sector": "METALS & MINING"},
        section_fn=lambda _u, _sec: {},
        filings_fn=lambda _t: {"announcements": [], "risk_alerts": []},
        upstox_fn=lambda _k: (_fake_candles(), "ok"),
        surveillance_fn=lambda _t: {"term": "Short Term ASM", "stage": "Stage I", "entry_date": "20 Dec 2026"},
        upcoming_events_fn=lambda _t: [{"date": "2026-12-27", "days_away": 3, "purpose": "Financial Results", "is_binary": True}],
        sector_rotation_fn=lambda: [
            {"sector": "PHARMA", "ret_1m_pct": 10.0, "pct_vs_dma50": 8.0},
            {"sector": "IT", "ret_1m_pct": 2.0, "pct_vs_dma50": 1.0},
            {"sector": "METAL", "ret_1m_pct": -3.5, "pct_vs_dma50": -4.0},
        ],
        regime={"stance": "RISK_OFF"},
        journal_db=tmp_path / "j.db",
    )
    codes = {f["code"] for f in res["red_flags"]}
    assert {"ASM_GSM_SURVEILLANCE", "BINARY_EVENT_NEAR", "SECTOR_HEADWIND"}.issubset(codes)
    assert res["sizing"]["size_tier_cap"] == "STARTER"
    assert "Deterministic Sizing" in res["markdown"]
    # Setup indicator stays read-only & surfaces Stage-0 vetoes + TradingView link
    si = res.get("setup_indicator") or {}
    assert si.get("indicator") in ("minervini_vcp_breakout", "quality_pullback")
    assert si.get("state") == "BLOCKED"
    assert "ASM_GSM_SURVEILLANCE" in (si.get("vetoes") or [])
    assert si.get("tradingview_url") == "https://in.tradingview.com/chart/?symbol=NSE:METALCO"
    assert "## Setup Indicator & Chart" in res["markdown"]
    assert "https://in.tradingview.com/chart/?symbol=NSE:METALCO" in res["markdown"]

