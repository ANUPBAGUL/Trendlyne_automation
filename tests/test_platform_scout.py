"""Offline unit tests for Platform Scout (curiosity, opportunity gaps & safe staging)."""

from __future__ import annotations

import json
from pathlib import Path

from platform_scout import (
    CURIOSITY_HYPOTHESES,
    _NULL_TRAP_RE,
    audit_reports,
    audit_unused_factor_categories,
    load_research_library,
    rank_research_frameworks,
    run_scout,
    select_fresh_hypotheses,
)
from screener_builder import load_param_catalog, validate_spec_params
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


def test_research_library_params_all_exist_in_full_basic_catalog(data_fixture_dir):
    fws = load_research_library(data_fixture_dir / "research_library.json")
    assert len(fws) >= 6
    full_cat = load_param_catalog(
        max_tier="Basic Plan",
        catalog_path=data_fixture_dir / "trendlyne_params_india_full.json",
    )
    assert len(full_cat) >= 1000
    for fw in fws:
        for p in fw.get("candidate_params", []):
            assert p in full_cat, f"Framework '{fw['id']}' has unverified param: {p!r}"


def test_rank_research_frameworks_uses_regime_track_balance_and_outcomes(tmp_path: Path):
    fws = [
        {"id": "mom", "track": "swing", "best_regimes": ["RISK_ON"], "backtest_priority": True},
        {"id": "qual", "track": "long_term", "best_regimes": ["RISK_OFF", "NEUTRAL"], "backtest_priority": True},
    ]
    ranked_off = rank_research_frameworks(fws, regime="RISK_OFF", journal={"tracks": {"long_term": 5, "swing": 5}}, backlog={})
    assert ranked_off[0]["id"] == "qual"

    reviews_file = tmp_path / "journal_reviews.json"
    reviews_file.write_text(json.dumps({"by_track": {"swing": {"avg_excess_pct": 12.0}, "long_term": {"avg_excess_pct": -5.0}}}), encoding="utf-8")
    ranked_on = rank_research_frameworks(
        fws,
        regime="RISK_ON",
        journal={"tracks": {"long_term": 5, "swing": 1}},
        backlog={},
        reviews_path=reviews_file,
    )
    assert ranked_on[0]["id"] == "mom"


def test_null_trap_regex_and_precomputed_metrics_pct(tmp_path: Path):
    assert _NULL_TRAP_RE.search("( GSM stage = 0 ) AND ( Market Capitalization > 500 )")
    assert _NULL_TRAP_RE.search("( ASM Long term stage == 0 )")
    assert not _NULL_TRAP_RE.search("( Market Capitalization > 500 )")

    j_db = tmp_path / "journal.db"
    j = ResearchJournal(db_path=j_db)
    j.log_entries("t1", [
        {"ticker": "A", "track": "long_term", "action": "TRACK_WAIT_FOR_ENTRY", "entry_timing": "FALLING_KNIFE", "user_decision": "pending"},
        {"ticker": "B", "track": "swing", "action": "PRIORITY_WATCHLIST", "entry_timing": "READY", "user_decision": "approved"},
    ])
    res = run_scout(
        offline=True,
        stage_top=0,
        exports_dir=tmp_path / "exports",
        memos_dir=tmp_path / "memos",
        journal_db=j_db,
        cache_db=tmp_path / "missing_cache.db",
        specs_dir=tmp_path / "specs",
        staging_dir=tmp_path / "staging",
        approved_dir=tmp_path / "approved",
        backlog_path=tmp_path / "backlog.json",
        save_memo=False,
    )
    mpct = res["audit"]["metrics_pct"]
    assert mpct["falling_knife_pct"] == 50.0
    assert mpct["pending_decisions_pct"] == 50.0
    assert res["audit"]["coverage"]["full_catalog_size"] >= 1000
