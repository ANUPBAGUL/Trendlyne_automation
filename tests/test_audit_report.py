"""Offline unit tests for zero-token cross-source audit_report.py."""

from __future__ import annotations

import audit_report


def test_extract_finalists_skips_pass_skip_and_no_action():
    md = (
        "| Ticker | Score | Qual/Timing | Track | Action | Verdict |\n"
        "| --- | :---: | :---: | :---: | --- | --- |\n"
        "| **SCPL** (Sheetal Cool) | 7/10 | A/WAIT | swing | `TRACK_WAIT_FOR_ENTRY` | Good |\n"
        "| **MANAKSTEEL** | 9/10 | A/WAIT | long_term | `PASS` | Rejected |\n"
        "| **JAYBARMARU** | 4/10 | A/FALLING_KNIFE | long_term | `SKIP` | Knife |\n"
        "| **SYRMA** | 2/10 | A/READY | swing | `NO_ACTION` | Missing |\n"
        "| **NELCAST** | 8/10 | A/WAIT | swing | `ALERT_ONLY` | Watch |\n"
    )
    out = audit_report.extract_finalists_from_report(md, max_stocks=5)
    assert out == [
        {"ticker": "SCPL", "action": "TRACK_WAIT_FOR_ENTRY"},
        {"ticker": "NELCAST", "action": "ALERT_ONLY"},
    ]


def test_audit_stock_sources_detects_match_mismatch_and_incomplete():
    clean = audit_report.audit_stock_sources(
        "GOODCO",
        csv_row={"_csv_source": "q.csv", "PAT YoY Gr Qtr%": 40.0, "PE TTM": 20.0, "LTP": 500.0},
        fin_data={"metrics": {"pat_yoy_pct": 40.5}},
        zone_data={"current_pe": 20.2},
        upstox_tech={"ltp": 502.0},
    )
    assert clean["overall"] == "PARTIAL_MATCH"  # Revenue YoY missing -> never falsely CLEAN!
    statuses = {c["metric"]: c["status"] for c in clean["checks"]}
    assert statuses["PAT YoY %"] == "MATCH"
    assert statuses["PE TTM"] == "MATCH"
    assert statuses["LTP"] == "MATCH"
    assert statuses["Revenue YoY %"] == "INCOMPLETE"

    mismatch = audit_report.audit_stock_sources(
        "BADCO",
        csv_row={"_csv_source": "q.csv", "PAT YoY Gr Qtr%": 80.0, "PE TTM": 20.0},
        fin_data={"metrics": {"pat_yoy_pct": -15.0}},
        zone_data={"current_pe": 20.0},
        upstox_tech=None,
    )
    assert mismatch["overall"] == "MISMATCH_FOUND"
    md = audit_report.format_audit_markdown([clean, mismatch], "test.md")
    assert "SOURCE_MISMATCH" in md
    assert "**BADCO**" in md
