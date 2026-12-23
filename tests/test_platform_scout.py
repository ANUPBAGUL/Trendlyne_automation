"""Offline unit tests for Platform Scout (curiosity, opportunity gaps & safe staging)."""

from __future__ import annotations

import json
from pathlib import Path

from platform_scout import (
    CURIOSITY_HYPOTHESES,
    audit_reports,
    audit_unused_factor_categories,
    run_scout,
    select_fresh_hypotheses,
)
from screener_builder import validate_spec_params
from tl_tools.core.journal import ResearchJournal


def test_all_curiosity_hypotheses_pass_basic_plan_catalog_validation():
    for spec in CURIOSITY_HYPOTHESES:
        res = validate_spec_params(spec, max_tier="Basic Plan")
        assert res["valid"] is True, f"{spec.name} failed param check: {res['errors']}"


def test_audit_reports_detects_stale_scans_gaps_and_page_budget(tmp_path: Path):
    rep = tmp_path / "report_20261223_120000.md"
    rep.write_text(
        "# Digest\n\n"
        "- Scan Diff: NEW=0 | UNCHANGED=10\n"
        "- Page Budget: 7/12\n\n"
        "## Verification Guard Summary\n\n"
        "- **ABC**: unverified numbers [99.0]\n\n"
        "## Data Gaps\n\n"
        "- Screener 'quality_growth' exported only 10 rows (check Trendlyne Page Size).\n",
        encoding="utf-8",
    )
    out = audit_reports(exports_dir=tmp_path)
    assert out["count"] == 1
    assert out["stale_new_zero"] == 1
    assert out["avg_pages_used"] == 7.0
    assert out["verifier_flags"] == 1
    assert any("10 rows" in k for k in out["data_gaps"])


def test_select_fresh_hypotheses_skips_staged_and_approved(tmp_path: Path):
    staging = tmp_path / "staging"
    approved = tmp_path / "approved"
    specs = tmp_path / "specs"
    (staging / "pe_pbv_buy_zone_quality").mkdir(parents=True)
    (approved / "cashflow_margin_expanders").mkdir(parents=True)
    specs.mkdir(parents=True)

    fresh = select_fresh_hypotheses(
        limit=2,
        specs_dir=specs,
        staging_dir=staging,
        approved_dir=approved,
        backlog_path=tmp_path / "backlog.json",
    )
    names = [s.name for s in fresh]
    assert "pe_pbv_buy_zone_quality" not in names
    assert "cashflow_margin_expanders" not in names
    assert len(names) == 2


def test_run_scout_offline_writes_memo_and_stages_valid_draft_without_promoting(tmp_path: Path):
    j_db = tmp_path / "journal.db"
    j = ResearchJournal(db_path=j_db)
    j.log_entries("t1", [{"ticker": "INFY", "track": "long_term", "action": "TRACK_WAIT_FOR_ENTRY", "revisit_trigger": "RSI > 45"}])

    exports = tmp_path / "exports"
    memos = tmp_path / "memos"
    specs = tmp_path / "specs"
    staging = tmp_path / "staging"
    approved = tmp_path / "approved"
    backlog = tmp_path / "backlog.json"

    res = run_scout(
        offline=True,
        stage_top=1,
        exports_dir=exports,
        memos_dir=memos,
        journal_db=j_db,
        cache_db=tmp_path / "missing_cache.db",
        specs_dir=specs,
        staging_dir=staging,
        approved_dir=approved,
        backlog_path=backlog,
    )
    assert res["llm_used"] is False
    assert len(res["staged"]) == 1
    assert res["staged"][0]["passed"] is True
    assert Path(res["memo_path"]).is_file()
    assert Path(res["json_path"]).is_file()
    # Must NEVER auto-promote to approved/
    assert not approved.exists() or list(approved.iterdir()) == []
    # Backlog records staged status so next run rotates to a new hypothesis
    bl = json.loads(backlog.read_text(encoding="utf-8"))
    staged_name = res["staged"][0]["name"]
    assert bl[staged_name]["status"] == "staged"

    res2 = run_scout(
        offline=True,
        stage_top=0,
        exports_dir=exports,
        memos_dir=memos,
        journal_db=j_db,
        cache_db=tmp_path / "missing_cache.db",
        specs_dir=specs,
        staging_dir=staging,
        approved_dir=approved,
        backlog_path=backlog,
        save_memo=False,
    )
    assert staged_name not in res2["fresh_hypotheses"]
