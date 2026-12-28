"""Track B Shadow Challenger Runner (strictly side-effect suppressed!).

Runs Track B Trendlyne mirrors (SWOT/Checklist, Concalls, PIT velocities,
Cross-Feature Divergence archetypes) alongside the latest Track A scan and appends
compact comparison records to data/shadow_runs.jsonl.

NEVER writes to Trendlyne watchlists, Notes, Alerts, tracked_positions, or Track A verdicts.

Usage:
    python shadow_runner.py --offline
    python shadow_runner.py --live --max-tickers 2
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

import config
from tl_tools.core.divergence import compute_pit_velocities, evaluate_divergence_archetypes
from tl_tools.core.pit import PITStore

SHADOW_LOG_PATH = config.DATA_DIR / "shadow_runs.jsonl"
DEFAULT_JOURNAL_DB = config.DATA_DIR / "journal.db"


def load_latest_track_a_entries(journal_db: Path | str | None = None, limit: int = 8) -> tuple[str | None, list[dict[str, Any]]]:
    """Read the newest Track A thread's entries from journal.db (strictly read-only)."""
    db = Path(journal_db) if journal_db is not None else DEFAULT_JOURNAL_DB
    if not db.is_file():
        return None, []
    with sqlite3.connect(str(db)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT thread_id FROM journal_entries ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if not row:
            return None, []
        tid = str(row["thread_id"])
        entries = [
            dict(r)
            for r in conn.execute(
                "SELECT ticker, sector, track, regime, ltp_at_call, conviction_score, action, thesis, biggest_risk "
                "FROM journal_entries WHERE thread_id = ? ORDER BY conviction_score DESC LIMIT ?",
                (tid, max(1, int(limit))),
            ).fetchall()
        ]
    return tid, entries


def run_shadow_comparison(
    *,
    mode: str = "offline",
    max_tickers: int = 3,
    journal_db: Path | str | None = None,
    pit_db: Path | str | None = None,
    shadow_log: Path | str | None = None,
    equity_urls_by_ticker: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Execute one side-effect-suppressed Track B shadow pass against Track A's latest run."""
    tid, entries = load_latest_track_a_entries(journal_db, limit=max_tickers)
    pit_store = PITStore(pit_db)
    results: list[dict[str, Any]] = []
    errors: list[str] = []
    urls_map = {str(k).upper(): str(v) for k, v in (equity_urls_by_ticker or {}).items()}

    for entry in entries:
        tk = str(entry.get("ticker") or "").strip().upper()
        if not tk:
            continue
        swot_chk: dict[str, Any] = {}
        concalls: dict[str, Any] = {}
        if mode == "live" and tk in urls_map:
            from tl_tools.approved.swot_checklist import fetch_concall_list, fetch_swot_checklist

            swot_chk = fetch_swot_checklist(urls_map[tk])
            if swot_chk.get("status") == "ok":
                pit_store.record_snapshot(tk, "swot_checklist", {
                    k: swot_chk[k]
                    for k in ("strengths", "weaknesses", "opportunities", "threats",
                              "checklist_positive", "checklist_negative", "checklist_pass_pct")
                    if k in swot_chk
                })
            elif swot_chk.get("status") not in ("empty",):
                errors.append(f"{tk}: swot_checklist={swot_chk.get('status')}")
            concalls = fetch_concall_list(urls_map[tk])
            if concalls.get("status") not in ("ok", "empty"):
                errors.append(f"{tk}: concalls={concalls.get('status')}")

        vel = compute_pit_velocities(tk, pit_store=pit_store, lookback_days=30)
        # Reconstruct minimal evidence bundle from PIT (zero look-ahead / side effects)
        dvm_hist = pit_store.get_history(tk, "screener_dvm", limit=1)
        ut_hist = pit_store.get_history(tk, "upstox_tech", limit=1)
        deliv_hist = pit_store.get_history(tk, "delivery", limit=1)
        cons_hist = pit_store.get_history(tk, "consensus", limit=1)
        ins_hist = pit_store.get_history(tk, "insider_sast", limit=1)
        bsz_hist = pit_store.get_history(tk, "buy_sell_zone", limit=1)
        bundle = {
            "ticker": tk,
            "metrics": dvm_hist[0]["payload"] if dvm_hist else {},
            "snapshot": {
                "ticker": tk,
                "upstox_tech": ut_hist[0]["payload"] if ut_hist else {},
                "delivery": deliv_hist[0]["payload"] if deliv_hist else {},
                "consensus": cons_hist[0]["payload"] if cons_hist else {},
                "insider_sast": ins_hist[0]["payload"] if ins_hist else {},
                "buy_sell_zone": bsz_hist[0]["payload"] if bsz_hist else {},
            },
            "red_flags": [],
        }
        div = evaluate_divergence_archetypes(
            bundle,
            velocities=vel,
            swot_checklist=swot_chk if swot_chk.get("status") == "ok" else None,
            qualitative_text=" ".join(str(x.get("title") or "") for x in (concalls.get("items") or [])),
        )
        results.append({
            "ticker": tk,
            "track_a_action": entry.get("action"),
            "track_a_score": entry.get("conviction_score"),
            "swot_checklist": {k: swot_chk[k] for k in ("status", "strengths", "weaknesses", "opportunities", "threats", "checklist_positive", "checklist_negative", "checklist_pass_pct") if k in swot_chk} if swot_chk else None,
            "concall_count": len(concalls.get("items") or []) if concalls else None,
            "pit_velocity_status": vel["status"],
            "pit_deltas": list(vel["deltas"].keys()),
            "primary_archetype": div["primary_archetype"],
            "trap_flags": div["trap_flags"],
            "archetypes": div["archetypes"],
            "data_gaps": div["data_gaps"],
        })

    record = {
        "run_at": datetime.now().isoformat(timespec="seconds"),
        "mode": mode,
        "side_effects_suppressed": True,
        "track_a_thread_id": tid,
        "evaluated_count": len(results),
        "traps_flagged": sum(1 for r in results if r["trap_flags"]),
        "archetypes_found": sum(1 for r in results if r["primary_archetype"]),
        "errors": errors,
        "results": results,
    }
    log_path = Path(shadow_log) if shadow_log is not None else SHADOW_LOG_PATH
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Track B Side-Effect-Suppressed Shadow Runner")
    parser.add_argument("--live", action="store_true", help="Run read-only CDP fetches for SWOT/Checklist & Concalls")
    parser.add_argument("--offline", action="store_true", help="Run purely over local DB/PIT history (default)")
    parser.add_argument("--max-tickers", type=int, default=3)
    args = parser.parse_args(argv)
    mode = "live" if args.live else "offline"
    res = run_shadow_comparison(mode=mode, max_tickers=max(1, min(5, args.max_tickers)))
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
