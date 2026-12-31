"""Offline tests for the Tool Lifecycle Manager and circular-consensus prevention."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

import platform_scout
import tool_smith
import ui_server
from tl_tools import loader
from tl_tools.core import tool_lifecycle
from tl_tools.core.cache import TTLCache
from tl_tools.core.journal import ResearchJournal


def _write_plugin(base: Path, name: str, body: str, spec: str | None = None) -> Path:
    d = base / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "tool.py").write_text(body, encoding="utf-8")
    if spec is not None:
        (d / "SPEC.md").write_text(spec, encoding="utf-8")
    return d


_PLUGIN_SIMPLE = """
from tl_tools.core.rules import rank_candidates
TRACK = "long_term"
RANK_PRESET = "long_term"
DEFAULT_FILTERS = {}
def run(rows, top_n=5):
    ranked = rank_candidates(rows, preset=RANK_PRESET, top_n=top_n)
    return {"tool": "plugin", "track": TRACK, "preset": RANK_PRESET, "top": [{"ticker": r["ticker"]} for r in ranked]}
"""

_PLUGIN_SIG_MISSING = """
from tl_tools.core.rules import rank_candidates
TRACK = "long_term"
RANK_PRESET = "long_term"
SIGNATURE_COLUMNS = ("NonExistentCol_XYZ",)
REQUIRED_COLUMNS = SIGNATURE_COLUMNS
def run(rows, top_n=5):
    return {"tool": "miss_col", "track": TRACK, "preset": RANK_PRESET, "top": []}
"""

_PLUGIN_ERROR = """
TRACK = "long_term"
RANK_PRESET = "long_term"
def run(rows, top_n=5):
    raise RuntimeError("boom")
"""


def test_loader_skips_circular_source_screener_and_tracks_extended_telemetry(tmp_path: Path) -> None:
    approved = tmp_path / "approved"
    _write_plugin(approved, "self_pe_reset_compounders", _PLUGIN_SIMPLE)
    _write_plugin(approved, "other_filter", _PLUGIN_SIMPLE)
    _write_plugin(approved, "miss_col", _PLUGIN_SIG_MISSING)
    _write_plugin(approved, "err_tool", _PLUGIN_ERROR)
    cache = TTLCache(db_path=tmp_path / "cache.db")

    rows = [{"ticker": "INFY", "Durability Score": 85, "ROE Annual %": 30, "PE TTM": 22}]
    out = loader.run_matching_approved_plugins(
        rows,
        track="long_term",
        max_plugins=5,
        approved_dir=approved,
        cache=cache,
        source_screener="self_pe_reset_compounders",
    )
    by_tool = {u["tool"]: u for u in out["used"]}
    assert by_tool["self_pe_reset_compounders"]["status"] == "circular_skipped"
    assert by_tool["other_filter"]["status"] == "ok"
    assert by_tool["miss_col"]["status"] == "missing_columns"
    assert by_tool["err_tool"]["status"] == "error"
    # Circular plugin must NOT vote into consensus.
    assert out["consensus_by_ticker"].get("INFY") == ["other_filter"]

    stats = loader.load_tool_usage_stats(cache=cache, approved_dir=approved)
    assert stats["self_pe_reset_compounders"]["circular_skipped_count"] == 1
    assert stats["self_pe_reset_compounders"]["runs"] == 0
    assert stats["other_filter"]["runs"] == 1
    assert stats["other_filter"]["hits"] == 1
    assert stats["miss_col"]["missing_columns_count"] == 1
    assert stats["err_tool"]["error_count"] == 1


def test_loader_backward_compatible_with_legacy_usage_cache(tmp_path: Path) -> None:
    approved = tmp_path / "approved"
    _write_plugin(approved, "legacy_tool", _PLUGIN_SIMPLE)
    cache = TTLCache(db_path=tmp_path / "cache.db")
    cache.set("meta:tool_usage:legacy_tool", {"runs": 7, "hits": 25}, ttl_sec=3600)

    stats = loader.load_tool_usage_stats(cache=cache, approved_dir=approved)
    assert stats["legacy_tool"]["runs"] == 7
    assert stats["legacy_tool"]["hits"] == 25
    assert stats["legacy_tool"]["missing_columns_count"] == 0
    assert stats["legacy_tool"]["error_count"] == 0
    assert stats["legacy_tool"]["circular_skipped_count"] == 0


def test_tool_lifecycle_classifies_statuses_duplicates_and_kill_rules(tmp_path: Path) -> None:
    approved = tmp_path / "approved"
    staging = tmp_path / "staging"
    backlog = tmp_path / "backlog.json"
    cache = TTLCache(db_path=tmp_path / "cache.db")

    spec_with_kill = (
        "# tool_a\n"
        "Hypothesis: Works on earnings momentum.\n"
        "Target Blind Spot: Missing PEAD signal.\n"
        "Kill Criterion: Retire if IC <= 0 after n=30.\n"
    )
    for name in ("broken_tool", "err_tool", "proven_tool", "retire_tool", "prob_tool", "idle_tool"):
        _write_plugin(approved, name, _PLUGIN_SIMPLE, spec=spec_with_kill if name == "proven_tool" else "# no kill\n")
    _write_plugin(staging, "broken_tool", _PLUGIN_SIMPLE)
    _write_plugin(staging, "new_draft", _PLUGIN_SIMPLE)

    cache.set("meta:tool_usage:broken_tool", {"runs": 1, "hits": 2, "missing_columns_count": 3, "error_count": 0}, ttl_sec=3600)
    cache.set("meta:tool_usage:err_tool", {"runs": 2, "hits": 4, "missing_columns_count": 0, "error_count": 2}, ttl_sec=3600)
    cache.set("meta:tool_usage:proven_tool", {"runs": 10, "hits": 40}, ttl_sec=3600)
    cache.set("meta:tool_usage:retire_tool", {"runs": 10, "hits": 40}, ttl_sec=3600)
    cache.set("meta:tool_usage:prob_tool", {"runs": 2, "hits": 5}, ttl_sec=3600)

    backlog.write_text(json.dumps({
        "broken_tool": {"status": "staged"},
        "fresh_idea": {"status": "proposed"},
    }), encoding="utf-8")

    audit = tool_lifecycle.evaluate_tool_lifecycle(
        approved_dir=approved,
        staging_dir=staging,
        backlog_path=backlog,
        cache=cache,
        journal_db=tmp_path / "missing_journal.db",
        tool_forward_stats={
            "proven_tool": {"scored_n": 35, "mean_excess_pct": 2.4, "ic": 0.08},
            "retire_tool": {"scored_n": 35, "mean_excess_pct": -1.2, "ic": -0.02},
            "prob_tool": {"scored_n": 5, "mean_excess_pct": 4.0, "ic": 0.1},
        },
    )
    by_name = {t["name"]: t for t in audit["tools"]}
    assert by_name["broken_tool"]["lifecycle_status"] == "BROKEN_SCHEMA"
    assert by_name["err_tool"]["lifecycle_status"] == "ERROR_PRONE"
    assert by_name["proven_tool"]["lifecycle_status"] == "ACTIVE_PROVEN"
    assert by_name["proven_tool"]["has_kill_criterion"] is True
    assert by_name["retire_tool"]["lifecycle_status"] == "RETIRE_CANDIDATE"
    assert by_name["prob_tool"]["lifecycle_status"] == "PROBATION"
    assert by_name["idle_tool"]["lifecycle_status"] == "IDLE"

    assert audit["duplicate_staging"] == ["broken_tool"]
    assert audit["unpromoted_staging"] == ["new_draft"]
    assert audit["stale_backlog"] == ["broken_tool"]
    assert audit["summary"]["add_new_filter_gate"] == "FIX_OR_PRUNE_FIRST"

    md = tool_lifecycle.render_lifecycle_markdown(audit)
    assert "## Tool Lifecycle & Gap Audit" in md
    assert "BROKEN_SCHEMA" in md
    assert "RETIRE_CANDIDATE" in md


def test_evaluate_data_gaps_surfaces_blind_axes_and_missing_forensics(tmp_path: Path) -> None:
    db = tmp_path / "journal.db"
    j = ResearchJournal(db)
    with j._connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS evidence_runs (
                scan_id TEXT PRIMARY KEY,
                updated_at TEXT
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS candidate_evidence (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                scan_id TEXT,
                axes_json TEXT,
                coverage_pct REAL
            )
            """
        )
        conn.execute("INSERT INTO evidence_runs VALUES ('s1', '2026-12-30T00:00:00')")
        axes = {
            "quality": {"coverage_pct": 80.0},
            "valuation": {"coverage_pct": 75.0},
            "growth": {"coverage_pct": 25.0},
            "momentum": {"coverage_pct": 0.0},
            "money_flow": {"coverage_pct": 0.0},
            "narrative": {"coverage_pct": 0.0},
            "risk": {"coverage_pct": 35.0},
        }
        conn.execute(
            "INSERT INTO candidate_evidence (scan_id, axes_json, coverage_pct) VALUES ('s1', ?, 35.0)",
            (json.dumps(axes),),
        )
        conn.execute(
            "INSERT INTO journal_entries (thread_id, run_date, ticker, action, forensics_json) VALUES ('t1', '2026-12-30', 'AAA', 'VERIFY_GAP', ?)",
            (json.dumps({"missing": ["sloan_ratio", "altman_z"]}),),
        )
        conn.execute(
            "INSERT INTO journal_entries (thread_id, run_date, ticker, action, forensics_json) VALUES ('t1', '2026-12-30', 'BBB', 'ALERT_ONLY', ?)",
            (json.dumps({"missing": ["sloan_ratio", "altman_z"]}),),
        )
        conn.commit()

    gaps = tool_lifecycle.evaluate_data_gaps(journal_db=db)
    assert gaps["universe_size"] == 1
    assert gaps["verify_gap_count"] == 1
    gap_keys = {p["gap"] for p in gaps["gap_proposals"]}
    assert "axis:money_flow" in gap_keys
    assert "axis:narrative" in gap_keys
    assert "forensics:missing_columns" in gap_keys


def test_tool_smith_spec_template_includes_kill_criterion() -> None:
    spec = tool_smith.OnDemandToolSpec(
        name="demo_tool",
        track="long_term",
        rank_preset="quality",
        description="Checks quality.",
        menu_summary="demo",
        rules=[],
    )
    md = tool_smith._render_spec_md(spec)
    assert "Hypothesis:" in md
    assert "Target Blind Spot:" in md
    assert "Kill Criterion:" in md


def test_platform_scout_and_api_expose_tool_lifecycle(tmp_path: Path, monkeypatch) -> None:
    approved = tmp_path / "approved"
    staging = tmp_path / "staging"
    exports = tmp_path / "exports"
    memos = tmp_path / "memos"
    backlog = tmp_path / "backlog.json"
    _write_plugin(approved, "alpha_plug", _PLUGIN_SIMPLE)
    _write_plugin(staging, "alpha_plug", _PLUGIN_SIMPLE)

    res = platform_scout.run_scout(
        offline=True,
        stage_top=0,
        exports_dir=exports,
        memos_dir=memos,
        journal_db=tmp_path / "journal.db",
        cache_db=tmp_path / "cache.db",
        specs_dir=tmp_path / "specs",
        staging_dir=staging,
        approved_dir=approved,
        backlog_path=backlog,
    )
    assert "tool_lifecycle" in res["audit"]
    assert res["audit"]["tool_lifecycle"]["duplicate_staging"] == ["alpha_plug"]
    memo_text = Path(res["memo_path"]).read_text(encoding="utf-8")
    assert "## Tool Lifecycle & Gap Audit" in memo_text

    monkeypatch.setattr(ui_server, "APPROVED_DIR", approved)
    monkeypatch.setattr(ui_server, "STAGING_DIR", staging)
    monkeypatch.setattr(ui_server, "BACKLOG_PATH", backlog)
    client = TestClient(ui_server.app, base_url="http://127.0.0.1:8765")
    resp = client.get("/api/tools/lifecycle")
    assert resp.status_code == 200
    body = resp.json()
    assert body["summary"]["approved_total"] == 1
    assert body["duplicate_staging"] == ["alpha_plug"]


def test_union_source_screeners_and_consecutive_missing_cols_breaker(tmp_path: Path) -> None:
    approved = tmp_path / "approved"
    _write_plugin(approved, "self_pe_reset_compounders", _PLUGIN_SIMPLE)
    _write_plugin(approved, "rel_sector_compounders", _PLUGIN_SIMPLE)
    _write_plugin(approved, "stale_schema_plug", _PLUGIN_SIG_MISSING)
    cache = TTLCache(db_path=tmp_path / "cache.db")
    # Simulate 4 legacy historical ok runs so total ratio stays below 50% (3/7 = 42.9%).
    cache.set("meta:tool_usage:stale_schema_plug", {"runs": 4, "hits": 20}, ttl_sec=3600)

    rows = [{"ticker": "INFY", "Durability Score": 85, "ROE Annual %": 30, "PE TTM": 22}]
    for _ in range(3):
        out = loader.run_matching_approved_plugins(
            rows,
            track="long_term",
            max_plugins=5,
            approved_dir=approved,
            cache=cache,
            source_screeners=["self_pe_reset_compounders", "rel_sector_compounders"],
        )
    by_tool = {u["tool"]: u for u in out["used"]}
    assert by_tool["self_pe_reset_compounders"]["status"] == "circular_skipped"
    assert by_tool["rel_sector_compounders"]["status"] == "circular_skipped"
    assert out["consensus_by_ticker"] == {}

    audit = tool_lifecycle.evaluate_tool_lifecycle(
        approved_dir=approved,
        staging_dir=tmp_path / "staging",
        backlog_path=tmp_path / "backlog.json",
        cache=cache,
        journal_db=tmp_path / "journal.db",
    )
    by_name = {t["name"]: t for t in audit["tools"]}
    assert by_name["stale_schema_plug"]["consecutive_missing_columns"] == 3
    assert by_name["stale_schema_plug"]["lifecycle_status"] == "BROKEN_SCHEMA"
    assert audit["summary"]["add_new_filter_gate"] == "FIX_OR_PRUNE_FIRST"


def test_screener_coupled_plugin_marks_not_applicable_not_broken_schema(tmp_path: Path) -> None:
    approved = tmp_path / "approved"
    _write_plugin(
        approved,
        "coupled_plug",
        """
TRACK = "long_term"
RANK_PRESET = "quality"
SCOPE = "screener_coupled"
TARGET_SCREENERS = ("coupled_screener",)
SIGNATURE_COLUMNS = ("Unique Col",)

def run(rows, top_n=5):
    return {"track": TRACK, "preset": RANK_PRESET, "top": [{"ticker": r["ticker"], "score": 1.0} for r in rows[:top_n]]}
""",
    )
    cache = TTLCache(db_path=tmp_path / "cache.db")
    rows = [{"ticker": "INFY", "Durability Score": 85, "PE TTM": 22}]
    for _ in range(4):
        out = loader.run_matching_approved_plugins(
            rows,
            track="long_term",
            approved_dir=approved,
            cache=cache,
            source_screeners=["quality_growth"],
        )
        assert out["used"][0]["status"] == "not_applicable"

    stats = loader.load_tool_usage_stats(cache=cache, approved_dir=approved)
    assert stats["coupled_plug"]["not_applicable_count"] == 4
    assert stats["coupled_plug"]["missing_columns_count"] == 0
    assert stats["coupled_plug"]["consecutive_missing_columns"] == 0

    audit = tool_lifecycle.evaluate_tool_lifecycle(
        approved_dir=approved,
        staging_dir=tmp_path / "staging",
        backlog_path=tmp_path / "backlog.json",
        cache=cache,
        journal_db=tmp_path / "journal.db",
    )
    by_name = {t["name"]: t for t in audit["tools"]}
    assert by_name["coupled_plug"]["lifecycle_status"] == "PROBATION"
    assert audit["summary"]["add_new_filter_gate"] == "OPEN"


def test_tool_promoter_retire_archives_safely_and_rejects_bad_names(tmp_path: Path) -> None:
    import tool_promoter

    approved = tmp_path / "approved"
    retired = tmp_path / "retired"
    _write_plugin(approved, "old_filter", _PLUGIN_SIMPLE)

    assert tool_promoter.retire_approved_tool("../evil", approved_dir=approved, retired_dir=retired)["retired"] is False
    assert tool_promoter.retire_approved_tool("missing_one", approved_dir=approved, retired_dir=retired)["retired"] is False

    res = tool_promoter.retire_approved_tool(
        "old_filter",
        reason="Unbacked hypothesis",
        approved_dir=approved,
        retired_dir=retired,
    )
    assert res["retired"] is True
    assert not (approved / "old_filter").exists()
    assert (retired / "old_filter" / "tool.py").is_file()
    reason_md = (retired / "old_filter" / "RETIRED_REASON.md").read_text(encoding="utf-8")
    assert "Unbacked hypothesis" in reason_md
    assert "old_filter" in tool_promoter.list_retired_tools(retired_dir=retired)
    # Re-retiring duplicate fails cleanly
    assert tool_promoter.retire_approved_tool("old_filter", approved_dir=approved, retired_dir=retired)["retired"] is False

