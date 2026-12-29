"""Shared test fixtures.

The runtime `data/` and `exports/` directories are intentionally gitignored.
Offline tests must stay reproducible on a clean clone and must never read or
write the developer's live runtime databases, so default read-only fixture
paths are redirected to tracked snapshots and writable runtime paths to tmp.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import backtest_lab
import config
import journal_review
import page_profiler
import platform_scout
import screener_builder
import shadow_runner
import thesis_review
import tool_promoter
import tool_smith
import ui_server
from tl_tools.approved import upstox_data
from tl_tools.core import atlas, attribution, benchmark, cache, event_extraction, events, evidence, journal, maturation, memory, pit, pool_calibration, portfolio, sync_diff, thesis, thesis_calibration, validation

FIXTURE_DATA_DIR = Path(__file__).resolve().parent / "fixtures" / "catalogs"
FIXTURE_FILES = (
    "trendlyne_atlas.json",
    "trendlyne_param_ontology.json",
    "trendlyne_params_india.json",
    "trendlyne_params_india_full.json",
    "examples.json",
    "playbook.json",
    "research_library.json",
    "upstox_nse_map.json",
)


@pytest.fixture
def data_fixture_dir() -> Path:
    """Return the tracked fixture directory for tests that pass paths explicitly."""
    return FIXTURE_DATA_DIR


@pytest.fixture(autouse=True)
def _isolate_default_runtime_and_fixture_paths(monkeypatch, tmp_path):
    """Use tracked catalog fixtures and isolated temp runtime paths for every test."""
    for name in FIXTURE_FILES:
        p = FIXTURE_DATA_DIR / name
        assert p.is_file(), f"Missing tracked test fixture {p}"
        if p.suffix == ".json":
            import json

            json.loads(p.read_text(encoding="utf-8"))

    # Offline tests must never inherit live credentials loaded from the developer's
    # .env (otherwise graph tests can attempt real LLM/Upstox calls). Tests that
    # exercise credential builders explicitly monkeypatch these variables.
    for secret_key in (
        "GOOGLE_API_KEY",
        "GROQ_API_KEY",
        "UPSTOX_ACCESS_TOKEN",
        "UPSTOX_API_KEY",
        "UPSTOX_API_SECRET",
        "UPSTOX_REDIRECT_URI",
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_CHAT_ID",
    ):
        monkeypatch.delenv(secret_key, raising=False)

    tmp_root = tmp_path / "_isolated_runtime"
    tmp_data = tmp_root / "data"
    tmp_exports = tmp_root / "exports"
    tmp_shots = tmp_data / "screenshots"
    tmp_specs = tmp_data / "screener_specs"
    tmp_staging = tmp_root / "staging"
    tmp_approved = tmp_root / "approved"
    tmp_requests = tmp_data / "tool_requests"
    for d in (tmp_data, tmp_exports, tmp_shots, tmp_specs, tmp_staging, tmp_approved, tmp_requests):
        d.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "DATA_DIR", tmp_data)
    monkeypatch.setattr(config, "EXPORTS_DIR", tmp_exports)
    monkeypatch.setattr(config, "SCREENSHOTS_DIR", tmp_shots)
    monkeypatch.setattr(config, "CHECKPOINTS_DB", tmp_data / "checkpoints.db")

    monkeypatch.setattr(atlas, "ATLAS_PATH", FIXTURE_DATA_DIR / "trendlyne_atlas.json")
    monkeypatch.setattr(atlas, "ONTOLOGY_PATH", FIXTURE_DATA_DIR / "trendlyne_param_ontology.json")
    monkeypatch.setattr(atlas, "FULL_CATALOG_PATH", FIXTURE_DATA_DIR / "trendlyne_params_india_full.json")

    monkeypatch.setattr(memory, "DEFAULT_EXAMPLES_PATH", FIXTURE_DATA_DIR / "examples.json")
    monkeypatch.setattr(memory, "DEFAULT_PLAYBOOK_PATH", FIXTURE_DATA_DIR / "playbook.json")

    monkeypatch.setattr(journal, "DEFAULT_JOURNAL_DB", tmp_data / "journal.db")
    monkeypatch.setattr(cache, "DEFAULT_CACHE_DB", tmp_data / "cache.db")
    monkeypatch.setattr(pit, "DEFAULT_PIT_DB", tmp_data / "pit_snapshots.db")
    monkeypatch.setattr(attribution, "DEFAULT_JOURNAL_DB", tmp_data / "journal.db")
    monkeypatch.setattr(attribution, "DEFAULT_REVIEWS_PATH", tmp_data / "journal_reviews.json")
    monkeypatch.setattr(attribution, "DEFAULT_SHADOW_LOG", tmp_data / "shadow_runs.jsonl")
    monkeypatch.setattr(sync_diff, "JOURNAL_DB", tmp_data / "journal.db")
    monkeypatch.setattr(sync_diff, "SPECS_DIR", tmp_specs)
    monkeypatch.setattr(sync_diff, "EXPORTS_DIR", tmp_exports)
    monkeypatch.setattr(shadow_runner, "DEFAULT_JOURNAL_DB", tmp_data / "journal.db")
    monkeypatch.setattr(shadow_runner, "SHADOW_LOG_PATH", tmp_data / "shadow_runs.jsonl")
    monkeypatch.setattr(backtest_lab, "DEFAULT_RESULTS_JSON", tmp_data / "backtest_results.json")
    monkeypatch.setattr(portfolio, "DEFAULT_PORTFOLIO_PATH", tmp_data / "portfolio.json")
    monkeypatch.setattr(benchmark, "DEFAULT_BENCHMARK_CACHE", tmp_data / "nifty500_benchmark.json")
    monkeypatch.setattr(validation, "DEFAULT_REVIEWS_PATH", tmp_data / "journal_reviews.json")
    monkeypatch.setattr(journal_review, "DEFAULT_REVIEWS_JSON", tmp_data / "journal_reviews.json")
    monkeypatch.setattr(evidence, "DEFAULT_EVIDENCE_DB", tmp_data / "journal.db")
    monkeypatch.setattr(events, "DEFAULT_EVENTS_DB", tmp_data / "journal.db")
    monkeypatch.setattr(thesis, "DEFAULT_THESIS_DB", tmp_data / "journal.db")
    monkeypatch.setattr(thesis, "DEFAULT_THESIS_LLM_LEDGER", tmp_data / "thesis_llm_ledger.json")
    monkeypatch.setattr(event_extraction, "DEFAULT_EVENT_LLM_LEDGER", tmp_data / "event_llm_ledger.json")
    monkeypatch.setattr(config, "EVENT_EXTRACTION_ENABLED", False)
    monkeypatch.setattr(pool_calibration, "DEFAULT_JOURNAL_DB", tmp_data / "journal.db")
    monkeypatch.setattr(thesis_calibration, "DEFAULT_JOURNAL_DB", tmp_data / "journal.db")
    monkeypatch.setattr(thesis_calibration, "DEFAULT_CALIBRATION_PATH", tmp_data / "calibration.json")
    monkeypatch.setattr(thesis_calibration, "DEFAULT_REVIEWS_PATH", tmp_data / "journal_reviews.json")
    monkeypatch.setattr(thesis_review, "DEFAULT_CALIBRATION_PATH", tmp_data / "calibration.json")
    monkeypatch.setattr(maturation, "DEFAULT_STATUS_PATH", tmp_data / "maturation_status.json")
    monkeypatch.setattr(platform_scout, "PROPOSALS_PATH", tmp_data / "calibration_proposals.json")
    monkeypatch.setattr(config, "ENABLE_CALIBRATED_PROBABILITIES", False)
    monkeypatch.setattr(upstox_data, "DEFAULT_INSTRUMENT_MAP_PATH", FIXTURE_DATA_DIR / "upstox_nse_map.json")

    monkeypatch.setattr(tool_promoter, "STAGING_DIR", tmp_staging)
    monkeypatch.setattr(tool_promoter, "APPROVED_DIR", tmp_approved)
    for mod in (tool_smith, platform_scout, page_profiler, screener_builder):
        monkeypatch.setattr(mod, "STAGING_DIR", tmp_staging)
    for mod in (tool_smith, platform_scout):
        monkeypatch.setattr(mod, "APPROVED_DIR", tmp_approved)
    monkeypatch.setattr(page_profiler, "REQUESTS_DIR", tmp_requests)

    monkeypatch.setattr(screener_builder, "PARAM_CATALOG_PATH", FIXTURE_DATA_DIR / "trendlyne_params_india.json")
    monkeypatch.setattr(screener_builder, "FULL_PARAM_CATALOG_PATH", FIXTURE_DATA_DIR / "trendlyne_params_india_full.json")
    monkeypatch.setattr(screener_builder, "SPECS_DIR", tmp_specs)

    monkeypatch.setattr(platform_scout, "PARAM_CATALOG_PATH", FIXTURE_DATA_DIR / "trendlyne_params_india.json")
    monkeypatch.setattr(platform_scout, "FULL_PARAM_CATALOG_PATH", FIXTURE_DATA_DIR / "trendlyne_params_india_full.json")
    monkeypatch.setattr(platform_scout, "RESEARCH_LIBRARY_PATH", FIXTURE_DATA_DIR / "research_library.json")
    monkeypatch.setattr(platform_scout, "SPECS_DIR", tmp_specs)
    monkeypatch.setattr(platform_scout, "BACKLOG_PATH", tmp_data / "curiosity_backlog.json")
    monkeypatch.setattr(platform_scout, "SCOUT_MEMOS_DIR", tmp_data / "scout_memos")
    monkeypatch.setattr(platform_scout, "DEFAULT_CACHE_DB", tmp_data / "cache.db")
    monkeypatch.setattr(platform_scout, "DEFAULT_JOURNAL_DB", tmp_data / "journal.db")
    monkeypatch.setattr(platform_scout, "DEFAULT_REVIEWS_PATH", tmp_data / "journal_reviews.json")

    monkeypatch.setattr(ui_server, "CACHE_DB", tmp_data / "cache.db")
    monkeypatch.setattr(ui_server, "JOURNAL_DB", tmp_data / "journal.db")
    monkeypatch.setattr(ui_server, "STAGING_DIR", tmp_staging)
    monkeypatch.setattr(ui_server, "SPECS_DIR", tmp_specs)
    monkeypatch.setattr(ui_server, "SCOUT_MEMOS_DIR", tmp_data / "scout_memos")
    monkeypatch.setattr(ui_server, "BACKLOG_PATH", tmp_data / "curiosity_backlog.json")
    monkeypatch.setattr(ui_server, "RESEARCH_LIBRARY_PATH", FIXTURE_DATA_DIR / "research_library.json")
    monkeypatch.setattr(ui_server, "REVIEWS_JSON_PATH", tmp_data / "journal_reviews.json")
    monkeypatch.setattr(ui_server, "CALIBRATION_PATH", tmp_data / "calibration.json")
    monkeypatch.setattr(ui_server, "PROPOSALS_PATH", tmp_data / "calibration_proposals.json")
