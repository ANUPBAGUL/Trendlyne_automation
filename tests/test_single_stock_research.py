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
        section_fn=lambda u, sec: {"revenue_yoy_pct": 18.0, "pat_yoy_pct": 22.0} if sec == "financials" else {},
        filings_fn=lambda t: {"announcements": [], "risk_alerts": []},
        upstox_fn=lambda k: (_fake_candles(), "ok"),
        journal_db=j_db,
        exports_dir=exports,
    )
    assert res["status"] == "ok"
    assert res["mode"] == "deterministic_only"
    assert res["upstox_tech"]["ltp"] is not None
    assert Path(res["report_path"]).is_file()
    # Bench row updated with fresh audit date (clears stale fundamentals!)
    pos = {p["ticker"]: p for p in bt.list_positions()}["TESTCO"]
    assert pos["last_fundamental_audit_date"] == date.today().isoformat()


def test_single_stock_research_invalid_ticker_raises():
    try:
        single_stock_research.research_single_stock("!!!", use_llm=False, save_report=False, persist_journal=False)
    except ValueError:
        return
    raise AssertionError("Expected ValueError for empty sanitized ticker")
