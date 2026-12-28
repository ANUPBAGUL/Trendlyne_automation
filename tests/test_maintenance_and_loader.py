"""Offline unit tests for strict Tier-A loader audit, IST clock, and runtime maintenance."""

from __future__ import annotations

import os
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tl_tools import loader, registry
from tl_tools.core import clock, maintenance
from tl_tools.core.db import open_db


def _write_plugin(base: Path, name: str, body: str, *, spec: str | None = None, connector_spec: bool = False) -> Path:
    d = base / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "tool.py").write_text(body, encoding="utf-8")
    if spec is not None:
        (d / "SPEC.md").write_text(spec, encoding="utf-8")
    if connector_spec:
        (d / "connector_spec.json").write_text("{}", encoding="utf-8")
    return d


def test_loader_enforces_strict_tier_a_audit_and_preserves_tier_b(tmp_path: Path):
    approved = tmp_path / "approved"

    # Disallowed import (json) & blocked call (open) in a Tier A pure filter plugin
    _write_plugin(
        approved,
        "tier_a_bad_import",
        "import json\nTRACK = 'long_term'\ndef run(rows, top_n=5):\n    return {'top': []}\n",
    )
    _write_plugin(
        approved,
        "tier_a_bad_call",
        "TRACK = 'long_term'\ndef run(rows, top_n=5):\n    open('x.txt')\n    return {'top': []}\n",
    )
    # Valid Tier A pure filter using allowlisted imports
    _write_plugin(
        approved,
        "tier_a_good",
        "from tl_tools.core.rules import rank_candidates\n"
        "TRACK = 'long_term'\nRANK_PRESET = 'quality'\n"
        "def run(rows, top_n=5):\n    return {'top': rank_candidates(rows, preset='quality', top_n=top_n)}\n",
    )
    # Tier B live connector (uses requests + connector_spec.json) should NOT be hit by strict_tier_a
    _write_plugin(
        approved,
        "tier_b_conn",
        "import json\nimport requests\nTRACK = 'all'\n"
        "def run(rows, top_n=5):\n    return {'top': []}\n",
        connector_spec=True,
    )

    discovered = {p["name"]: p for p in loader.discover_approved_plugins(approved_dir=approved)}
    assert discovered["tier_a_bad_import"]["status"] == "blocked_ast"
    assert any("TIER_A" in e for e in discovered["tier_a_bad_import"]["errors"])
    assert discovered["tier_a_bad_call"]["status"] == "blocked_ast"
    assert any("TIER_A" in e for e in discovered["tier_a_bad_call"]["errors"])
    assert discovered["tier_a_good"]["status"] == "ok"
    assert discovered["tier_a_good"]["risk_tier"] == "TIER_A_PURE_FILTER"
    assert discovered["tier_b_conn"]["status"] == "ok"
    assert discovered["tier_b_conn"]["risk_tier"] == "TIER_B_LIVE_CONNECTOR"

    # run_approved_plugin also enforces strict_tier_a
    blocked = loader.run_approved_plugin("tier_a_bad_import", [], approved_dir=approved)
    assert blocked["status"] == "blocked_ast"


def test_registry_includes_new_tools_and_stock_sections():
    menu = registry.render_tool_menu()
    assert "delivery|consensus|insider_sast" in menu
    for name in ("trendlyne_alpha", "asm_gsm_guard", "upcoming_events", "global_macro"):
        assert name in registry.get_allowed_tool_names()
        assert f"{name}(" in menu
    assert len(menu) < 1600


def test_clock_ist_helpers():
    now = clock.now_ist()
    assert isinstance(now, datetime)
    assert now.tzinfo is not None
    assert now.utcoffset() == timedelta(hours=5, minutes=30)
    assert clock.today_ist() == now.date()
    utc_now = datetime.now(tz=timezone.utc)
    expected_ist = utc_now.astimezone(timezone(timedelta(hours=5, minutes=30)))
    assert abs((now - expected_ist).total_seconds()) < 5.0


def test_prune_runtime_artifacts_missing_paths_and_protected_dbs(tmp_path: Path):
    res = maintenance.prune_runtime_artifacts(
        checkpoints_db=tmp_path / "missing_ckpt.db",
        cache_db=tmp_path / "missing_cache.db",
        screenshots_dir=tmp_path / "missing_shots",
        dry_run=False,
    )
    assert res["checkpoints"]["exists"] is False
    assert res["cache"]["exists"] is False
    assert res["screenshots"]["exists"] is False
    assert not (tmp_path / "missing_ckpt.db").exists()
    assert not (tmp_path / "missing_cache.db").exists()

    with pytest.raises(ValueError):
        maintenance.prune_runtime_artifacts(checkpoints_db=tmp_path / "journal.db")
    with pytest.raises(ValueError):
        maintenance.prune_runtime_artifacts(cache_db=tmp_path / "pit_snapshots.db")


def test_prune_runtime_artifacts_dry_run_and_real_delete(tmp_path: Path):
    ckpt_db = tmp_path / "checkpoints.db"
    cache_db = tmp_path / "cache.db"
    shots_dir = tmp_path / "screenshots"
    shots_dir.mkdir()

    # Seed 4 threads with sortable checkpoint_ids
    with open_db(ckpt_db, row_factory=False) as conn:
        conn.execute(
            "CREATE TABLE checkpoints (thread_id TEXT, checkpoint_ns TEXT, checkpoint_id TEXT, PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id))"
        )
        conn.execute(
            "CREATE TABLE writes (thread_id TEXT, checkpoint_ns TEXT, checkpoint_id TEXT, task_id TEXT, idx INTEGER, PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id, task_id, idx))"
        )
        for i in range(1, 5):
            tid = f"t{i}"
            cid = f"000{i}"
            conn.execute("INSERT INTO checkpoints VALUES (?, '', ?)", (tid, cid))
            conn.execute("INSERT INTO checkpoints VALUES (?, '', ?)", (tid, f"{cid}b"))
            conn.execute("INSERT INTO writes VALUES (?, '', ?, 'task1', 0)", (tid, cid))

    now_ts = time.time()
    with open_db(cache_db, row_factory=False) as conn:
        conn.execute(
            "CREATE TABLE cache_entries (key TEXT PRIMARY KEY, payload_json TEXT, created_at REAL, expires_at REAL)"
        )
        conn.execute("INSERT INTO cache_entries VALUES ('old', '{}', ?, ?)", (now_ts - 1000, now_ts - 10))
        conn.execute("INSERT INTO cache_entries VALUES ('fresh', '{}', ?, ?)", (now_ts, now_ts + 3600))

    old_shot = shots_dir / "old.png"
    new_shot = shots_dir / "new.png"
    old_shot.write_bytes(b"12345")
    new_shot.write_bytes(b"67890")
    old_mtime = now_ts - (20 * 86400)
    os.utime(old_shot, (old_mtime, old_mtime))

    # Dry run reports counts without deleting
    dry = maintenance.prune_runtime_artifacts(
        checkpoints_db=ckpt_db,
        cache_db=cache_db,
        screenshots_dir=shots_dir,
        keep_threads=2,
        max_screenshot_days=14,
        dry_run=True,
    )
    assert dry["dry_run"] is True
    assert dry["checkpoints"]["threads_total"] == 4
    assert dry["checkpoints"]["threads_pruned"] == 2
    assert dry["checkpoints"]["rows_deleted"] == 4
    assert dry["checkpoints"]["writes_deleted"] == 2
    assert dry["cache"]["expired_deleted"] == 1
    assert dry["screenshots"]["deleted"] == 1
    assert old_shot.is_file()

    # Real run deletes only stale rows/files and preserves newest 2 threads + fresh cache + new shot
    real = maintenance.prune_runtime_artifacts(
        checkpoints_db=ckpt_db,
        cache_db=cache_db,
        screenshots_dir=shots_dir,
        keep_threads=2,
        max_screenshot_days=14,
        dry_run=False,
    )
    assert real["checkpoints"]["rows_deleted"] == 4
    assert real["checkpoints"]["writes_deleted"] == 2
    assert real["cache"]["expired_deleted"] == 1
    assert real["screenshots"]["deleted"] == 1
    assert not old_shot.exists()
    assert new_shot.is_file()

    with open_db(ckpt_db, row_factory=False) as conn:
        kept_threads = sorted(r[0] for r in conn.execute("SELECT DISTINCT thread_id FROM checkpoints").fetchall())
        kept_writes = sorted(r[0] for r in conn.execute("SELECT DISTINCT thread_id FROM writes").fetchall())
    assert kept_threads == ["t3", "t4"]
    assert kept_writes == ["t3", "t4"]

    with open_db(cache_db, row_factory=False) as conn:
        keys = [r[0] for r in conn.execute("SELECT key FROM cache_entries").fetchall()]
    assert keys == ["fresh"]


def test_backup_core_dbs_creates_consistent_dated_backups(tmp_path: Path):
    j_db = tmp_path / "journal.db"
    p_db = tmp_path / "pit_snapshots.db"
    b_dir = tmp_path / "backups"

    with open_db(j_db, row_factory=False) as conn:
        conn.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT)")
        conn.execute("INSERT INTO notes (body) VALUES ('thesis-ok')")

    # Leave pit_snapshots.db absent to verify graceful missing handling
    res = maintenance.backup_core_dbs(journal_db=j_db, pit_db=p_db, backup_dir=b_dir)
    assert res["errors"] == []
    assert res["backups"]["journal.db"]["status"] == "ok"
    assert res["backups"]["pit_snapshots.db"]["status"] == "missing"

    dst = Path(res["backups"]["journal.db"]["destination"])
    assert dst.is_file()
    assert res["date"] in dst.name
    assert dst.stat().st_size > 0

    with sqlite3.connect(str(dst)) as check_conn:
        assert check_conn.execute("SELECT body FROM notes").fetchall() == [("thesis-ok",)]
    check_conn.close()
