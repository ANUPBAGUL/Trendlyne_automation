"""Read-only Trendlyne Sync & Screener Schema Drift checker (Phase 2).

Strictly ZERO mutations to Trendlyne:
  - check_screener_schema_drift(): compares newest exported CSV headers (by mtime)
    against versioned specs in data/screener_specs/*.json.
  - compute_watchlist_diff(): compares local Tracking Bench tickers against
    Trendlyne Watchlist tickers.
  - read_trendlyne_watchlist_tickers(): optional live read-only CDP read of
    Trendlyne's watchlist page (only runs when explicitly requested).
"""

from __future__ import annotations

import csv
import json
import re
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

import config
from tl_tools.core.db import open_db

SPECS_DIR = config.DATA_DIR / "screener_specs"
EXPORTS_DIR = config.EXPORTS_DIR
JOURNAL_DB = config.DATA_DIR / "journal.db"
WATCHLIST_URL = "https://trendlyne.com/portfolio/show/Watchlist/default/"

_CSV_TS_SUFFIX_RE = re.compile(r"_\d{8}_\d{6}\.csv$", re.I)
_EQUITY_LINK_TICKER_RE = re.compile(r"/equity/\d+/([A-Za-z0-9&-]{1,20})/", re.I)
_INDEX_TICKERS = frozenset({"NIFTY", "NIFTY50", "BSESENSEX", "SENSEX", "BANKNIFTY", "NIFTYBANK", "INDIAVIX"})


# Verified Trendlyne UI query-param name -> abbreviated CSV export header aliases (normalized lowercase)
_COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "stock": ("stock name",),
    "stock name": ("stock",),
    "market capitalization": ("market cap", "mkt cap", "market cap cr"),
    "trendlyne durability score": ("durability score",),
    "trendlyne valuation score": ("valuation score",),
    "trendlyne momentum score": ("momentum score",),
    "pe ttm price to earnings": ("pe ttm", "ttm pe"),
    "roe annual %": ("roe ann %", "roe %"),
    "roce annual %": ("roce ann %", "roce %"),
    "promoter holding pledge percentage % qtr": ("prom pledge qtr%", "promoter pledge % qtr"),
    "current price": ("ltp", "close", "last price"),
    "is stock in pe sell zone": ("pe sell zone",),
    "is stock in pe buy zone": ("pe buy zone",),
    "is stock in pbv sell zone": ("pbv sell zone",),
    "is stock in pbv buy zone": ("pbv buy zone",),
}

# Saved screener spec names that map to config.SCREENERS export CSV prefixes
_SPEC_EXPORT_PREFIX_ALIASES: dict[str, tuple[str, ...]] = {
    "lt_compounders": ("quality_growth",),
    "lt_bfsi_quality": ("backup_value",),
    "swing_breakouts": ("momentum_breakout",),
    "smart_money_accumulation": ("smart_money",),
}


def _norm_col(name: str) -> str:
    return re.sub(r"\s+", " ", str(name or "").replace("\ufeff", "").strip().lower())


def _is_col_present(req_col: str, norm_headers: set[str]) -> bool:
    norm_req = _norm_col(req_col)
    if norm_req in norm_headers:
        return True
    for alias in _COLUMN_ALIASES.get(norm_req, ()):
        if alias in norm_headers:
            return True
    return False


def _read_csv_headers(csv_path: Path) -> list[str]:
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.reader(fh)
        header = next(reader, [])
    return [str(c).strip() for c in header if str(c).strip()]


def check_screener_schema_drift(
    *,
    exports_dir: Path | None = None,
    specs_dir: Path | None = None,
) -> dict[str, Any]:
    """Compare newest exported CSV headers (mtime-sorted) against data/screener_specs/*.json."""
    exp_dir = Path(exports_dir) if exports_dir is not None else EXPORTS_DIR
    sp_dir = Path(specs_dir) if specs_dir is not None else SPECS_DIR

    csv_files = []
    if exp_dir.is_dir():
        csv_files = sorted(exp_dir.glob("*.csv"), key=lambda p: p.stat().st_mtime, reverse=True)

    # Map normalized screener prefix -> newest CSV
    newest_by_prefix: dict[str, Path] = {}
    for p in csv_files:
        if p.name.lower().startswith("backtest_"):
            continue
        prefix = _CSV_TS_SUFFIX_RE.sub(".csv", p.name)
        prefix = prefix[:-4] if prefix.lower().endswith(".csv") else prefix
        key = prefix.strip().lower()
        if key and key not in newest_by_prefix:
            newest_by_prefix[key] = p

    items: list[dict[str, Any]] = []
    matched_prefixes: set[str] = set()
    if sp_dir.is_dir():
        for sp_path in sorted(sp_dir.glob("*.json")):
            try:
                spec = json.loads(sp_path.read_text(encoding="utf-8"))
            except Exception as exc:
                items.append({
                    "name": sp_path.stem,
                    "status": "SPEC_ERROR",
                    "csv_file": None,
                    "missing_columns": [],
                    "error": str(exc),
                })
                continue
            name = str(spec.get("name") or sp_path.stem).strip()
            key = name.lower()
            req_cols = [str(c).strip() for c in (spec.get("required_columns") or []) if str(c).strip()]
            matched_key = key if key in newest_by_prefix else next(
                (al for al in _SPEC_EXPORT_PREFIX_ALIASES.get(key, ()) if al in newest_by_prefix),
                key,
            )
            csv_path = newest_by_prefix.get(matched_key)
            if csv_path is None:
                items.append({
                    "name": name,
                    "status": "NO_EXPORT",
                    "csv_file": None,
                    "csv_mtime": None,
                    "required_count": len(req_cols),
                    "missing_columns": [],
                })
                continue
            matched_prefixes.add(matched_key)
            try:
                headers = _read_csv_headers(csv_path)
            except Exception as exc:
                items.append({
                    "name": name,
                    "status": "CSV_ERROR",
                    "csv_file": csv_path.name,
                    "missing_columns": [],
                    "error": str(exc),
                })
                continue
            norm_headers = {_norm_col(h) for h in headers}
            missing = [c for c in req_cols if not _is_col_present(c, norm_headers)]
            items.append({
                "name": name,
                "status": "SCHEMA_DRIFT" if missing else "SYNCED",
                "csv_file": csv_path.name,
                "csv_mtime": datetime.fromtimestamp(csv_path.stat().st_mtime).isoformat(timespec="seconds"),
                "required_count": len(req_cols),
                "header_count": len(headers),
                "missing_columns": missing,
            })

    unspecified_exports = [
        {"prefix": k, "csv_file": p.name}
        for k, p in sorted(newest_by_prefix.items())
        if k not in matched_prefixes
    ]
    return {
        "checked_at": datetime.now().isoformat(timespec="seconds"),
        "synced_count": sum(1 for x in items if x["status"] == "SYNCED"),
        "drift_count": sum(1 for x in items if x["status"] == "SCHEMA_DRIFT"),
        "no_export_count": sum(1 for x in items if x["status"] == "NO_EXPORT"),
        "error_count": sum(1 for x in items if x["status"] in ("SPEC_ERROR", "CSV_ERROR")),
        "items": items,
        "unspecified_exports": unspecified_exports,
    }


def load_active_bench_tickers(journal_db: Path | str | None = None) -> list[str]:
    """Read active non-closed tickers from journal.db tracked_positions."""
    db = Path(journal_db) if journal_db is not None else JOURNAL_DB
    if not db.is_file():
        return []
    try:
        from tl_tools.core.db import open_db_ro

        with open_db_ro(db, row_factory=False) as conn:
            tbl = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='tracked_positions'"
            ).fetchone()
            if not tbl:
                return []
            rows = conn.execute(
                "SELECT ticker FROM tracked_positions "
                "WHERE COALESCE(bench_state, '') NOT IN ('CLOSED', 'EXITED', 'ARCHIVED') "
                "ORDER BY ticker"
            ).fetchall()
        return sorted({str(r[0]).strip().upper() for r in rows if str(r[0] or "").strip()})
    except sqlite3.Error:
        return []


def compute_watchlist_diff(
    bench_tickers: list[str] | set[str],
    trendlyne_watchlist_tickers: list[str] | set[str],
) -> dict[str, Any]:
    """Pure set diff between local Tracking Bench and Trendlyne Watchlist tickers."""
    b_set = {str(t).strip().upper() for t in (bench_tickers or []) if str(t or "").strip()}
    t_set = {str(t).strip().upper() for t in (trendlyne_watchlist_tickers or []) if str(t or "").strip()}
    matched = sorted(b_set & t_set)
    only_bench = sorted(b_set - t_set)
    only_tl = sorted(t_set - b_set)
    return {
        "status": "SYNCED" if (not only_bench and not only_tl) else "DRIFT",
        "bench_count": len(b_set),
        "trendlyne_count": len(t_set),
        "matched": matched,
        "only_on_bench": only_bench,
        "only_on_trendlyne": only_tl,
    }


def read_trendlyne_watchlist_tickers(
    watchlist_name: str | None = None,
    *,
    timeout_ms: int = 20000,
) -> dict[str, Any]:
    """Optional live read-only CDP probe of Trendlyne's watchlist page (zero mutations)."""
    import tools

    try:
        with tools.open_trendlyne_page() as page:
            resp = page.goto(WATCHLIST_URL, wait_until="domcontentloaded", timeout=timeout_ms)
            tools._check_auth_or_challenge(page)
            tools._polite_pause(1.0, 1.8)
            final_url = page.url
            http_status = resp.status if resp is not None else 200
            title = page.title() or ""
            if http_status >= 400 or re.search(r"404\s+not\s+found|page\s+not\s+found", title, re.I):
                return {
                    "status": "error",
                    "url": final_url,
                    "watchlist_name": watchlist_name,
                    "tickers": [],
                    "note": f"HTTP {http_status} / title='{title[:60]}' on watchlist URL.",
                }
            # If user asked for a specific watchlist name, click it cleanly without mutating
            if watchlist_name:
                target = page.get_by_text(watchlist_name, exact=False).first
                try:
                    if target.count() > 0 and target.is_visible(timeout=2000):
                        target.click(timeout=5000)
                        tools._polite_pause(0.8, 1.4)
                        final_url = page.url
                except Exception:
                    pass
            hrefs = page.evaluate(
                """() => Array.from(document.querySelectorAll('table a[href*="/equity/"], main a[href*="/equity/"], [class*="watchlist"] a[href*="/equity/"]'))
                    .map(a => a.getAttribute('href') || '')"""
            )
            body_text = page.inner_text("body")[:1500]
            if re.search(r"please\s+login\s+to\s+continue|sign\s+in\s+to\s+view", body_text, re.I):
                return {
                    "status": "auth_required",
                    "url": final_url,
                    "watchlist_name": watchlist_name,
                    "tickers": [],
                    "note": "Sign into Trendlyne in debug Chrome to read watchlists.",
                }
            tickers = sorted({
                m.group(1).upper()
                for h in (hrefs or [])
                for m in [_EQUITY_LINK_TICKER_RE.search(h)]
                if m and m.group(1).upper() not in _INDEX_TICKERS
            })
            return {
                "status": "ok",
                "url": final_url,
                "watchlist_name": watchlist_name,
                "tickers": tickers,
                "captured_at": datetime.now().isoformat(timespec="seconds"),
                "note": f"Read {len(tickers)} equity link(s) (read-only).",
            }
    except Exception as exc:
        msg = str(exc)
        st = "auth_required" if "auth" in msg.lower() or "login" in msg.lower() else "error"
        return {
            "status": st,
            "url": WATCHLIST_URL,
            "watchlist_name": watchlist_name,
            "tickers": [],
            "note": msg[:240],
        }


def run_sync_diff(
    *,
    include_live_watchlist: bool = False,
    watchlist_name: str | None = None,
    exports_dir: Path | None = None,
    specs_dir: Path | None = None,
    journal_db: Path | str | None = None,
) -> dict[str, Any]:
    """Run full read-only sync diff (screener schema drift + optional live watchlist diff)."""
    from tl_tools.core.atlas import get_atlas_summary
    from tl_tools.core.pit import get_pit_summary

    bench_tickers = load_active_bench_tickers(journal_db)
    screener_drift = check_screener_schema_drift(exports_dir=exports_dir, specs_dir=specs_dir)
    result: dict[str, Any] = {
        "checked_at": datetime.now().isoformat(timespec="seconds"),
        "bench_tickers": bench_tickers,
        "screener_drift": screener_drift,
        "watchlist_probe": None,
        "watchlist_diff": None,
        "atlas_summary": get_atlas_summary(),
        "pit_summary": get_pit_summary(),
    }
    if include_live_watchlist:
        probe = read_trendlyne_watchlist_tickers(watchlist_name=watchlist_name)
        result["watchlist_probe"] = probe
        if probe.get("status") == "ok":
            result["watchlist_diff"] = compute_watchlist_diff(bench_tickers, probe.get("tickers") or [])
    return result
