"""Offline unit tests for finalist-only NSE/BSE corporate announcements tool."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from tl_tools.approved import nse_announcements
from tl_tools.core.cache import TTLCache


def test_parse_and_rank_filings_prioritizes_risk_earnings_concall_and_drops_noise():
    raw_bse = [
        {"NEWSSUB": "Closure of Trading Window for Q3", "NEWS_DT": "2026-12-20T10:00:00", "SUBCATNAME": "General"},
        {"NEWSSUB": "Loss of Share Certificate intimation", "NEWS_DT": "2026-12-19T10:00:00", "SUBCATNAME": "General"},
        {"NEWSSUB": "Company bags order worth Rs 450 Cr for EPC project", "NEWS_DT": "2026-12-21T11:00:00", "SUBCATNAME": "Order"},
        {"NEWSSUB": "Transcript of Q2 Earnings Conference Call", "NEWS_DT": "2026-12-18T15:00:00", "SUBCATNAME": "Concall"},
        {"NEWSSUB": "Unaudited Financial Results for Q2 FY27", "NEWS_DT": "2026-12-17T18:00:00", "SUBCATNAME": "Results"},
        {"NEWSSUB": "Resignation of Statutory Auditor citing scope limits", "NEWS_DT": "2026-12-22T09:00:00", "SUBCATNAME": "Auditor"},
    ]
    out = nse_announcements.parse_and_rank_filings(raw_bse, source="BSE", max_items=4, max_chars=1200)
    assert out["status"] == "ok"
    assert out["char_count"] <= 1200
    assert len(out["filings"]) == 4
    # Highest priority first: RISK -> EARNINGS -> CONCALL -> CATALYST
    cats = [f["category"] for f in out["filings"]]
    assert cats == ["RISK", "EARNINGS", "CONCALL", "CATALYST"]
    assert any("Auditor" in h for h in out["red_flag_filings"])
    assert any("Transcript" in h for h in out["concall_highlights"])
    # Routine compliance noise dropped
    assert "Trading Window" not in out["summary"]
    assert "Share Certificate" not in out["summary"]


def test_parse_and_rank_filings_handles_nse_format_and_enforces_char_cap():
    raw_nse = [
        {
            "an_dt": "22-Dec-2026",
            "desc": "Analysts/Institutional Investor Meet",
            "attchmntText": "Investor Presentation for Q2 FY27 " + ("details " * 40),
        },
        {
            "an_dt": "20-Dec-2026",
            "desc": "Acquisition",
            "attchmntText": "Board approves acquisition of subsidiary " + ("summary " * 40),
        },
    ]
    out = nse_announcements.parse_and_rank_filings(raw_nse, source="NSE", max_items=4, max_chars=450)
    assert out["status"] == "ok"
    assert out["char_count"] <= 450
    assert out["concall_highlights"]


def test_fetch_stock_announcements_uses_bse_first_and_caches(tmp_path: Path):
    cache = TTLCache(db_path=tmp_path / "cache.db")
    sample_bse = [
        {"NEWSSUB": "Unaudited Financial Results Q2", "NEWS_DT": "2026-12-22T10:00:00", "SUBCATNAME": "Results"}
    ]
    with patch.object(nse_announcements, "_fetch_bse_raw", return_value=sample_bse) as m_bse, patch.object(
        nse_announcements, "_fetch_nse_raw"
    ) as m_nse:
        first = nse_announcements.fetch_stock_announcements("INFY", bse_code="500209", cache=cache)
        assert first["status"] == "ok"
        assert first["source"] == "BSE"
        assert first["cache_hit"] is False
        assert m_bse.call_count == 1
        assert m_nse.call_count == 0

        second = nse_announcements.fetch_stock_announcements("INFY", bse_code="500209", cache=cache)
        assert second["cache_hit"] is True
        assert m_bse.call_count == 1


def test_fetch_stock_announcements_falls_back_to_nse_or_unavailable():
    sample_nse = [{"an_dt": "21-Dec-2026", "desc": "Dividend", "attchmntText": "Interim dividend declared"}]
    with patch.object(nse_announcements, "_fetch_bse_raw", return_value=None), patch.object(
        nse_announcements, "_fetch_nse_raw", return_value=sample_nse
    ):
        res = nse_announcements.fetch_stock_announcements("TCS", bse_code="532540")
        assert res["status"] == "ok"
        assert res["source"] == "NSE"

    with patch.object(nse_announcements, "_fetch_bse_raw", return_value=None), patch.object(
        nse_announcements, "_fetch_nse_raw", return_value=None
    ):
        res2 = nse_announcements.fetch_stock_announcements("UNKNOWN")
        assert res2["status"] == "unavailable"
