"""Multi-horizon Research Journal reviewer (30d / 90d / 180d / 365d vs NIFTY 50).

Zero LLM tokens. Uses read-only Upstox V3 daily candles when UPSTOX_ACCESS_TOKEN is set.

Usage:
    python journal_review.py
    python journal_review.py --horizons 30 90 180 365
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

import config
from tl_tools.approved.upstox_data import NIFTY50_KEY, fetch_daily_candles, resolve_instrument_key
from tl_tools.core.journal import ResearchJournal
from tl_tools.core.net import prefer_ipv4_if_enabled

DEFAULT_HORIZONS = (30, 90, 180, 365)
DEFAULT_REVIEWS_JSON = config.DATA_DIR / "journal_reviews.json"


def _close_on_or_after(candles: list[dict[str, Any]], target_date: str) -> float | None:
    for c in candles:
        if c["date"] >= target_date:
            return float(c["close"])
    return None


def compute_review_rows(
    entries: list[dict[str, Any]],
    horizon_days: int,
    *,
    candle_fetcher: Callable[[str], list[dict[str, Any]]],
    nifty_candles: list[dict[str, Any]],
    as_of: datetime | None = None,
    isin_map: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Compute realized stock vs NIFTY returns for journal entries mature at horizon_days."""
    ref = as_of or datetime.now()
    rows: list[dict[str, Any]] = []
    isin_lookup = isin_map or {}

    for e in entries:
        run_dt_str = str(e.get("run_date", ""))[:10]
        if not run_dt_str:
            continue
        try:
            run_dt = datetime.fromisoformat(run_dt_str)
        except ValueError:
            continue
        if (ref - run_dt).days < horizon_days:
            continue

        ticker = str(e.get("ticker", "")).upper()
        target_dt = (run_dt + timedelta(days=horizon_days)).strftime("%Y-%m-%d")
        inst_key = resolve_instrument_key(ticker, isin=isin_lookup.get(ticker))
        stock_candles = candle_fetcher(inst_key) if inst_key else []

        entry_px = e.get("ltp_at_call")
        if entry_px is None and stock_candles:
            entry_px = _close_on_or_after(stock_candles, run_dt_str)
        exit_px = _close_on_or_after(stock_candles, target_dt) if stock_candles else None

        n_entry = _close_on_or_after(nifty_candles, run_dt_str) if nifty_candles else None
        n_exit = _close_on_or_after(nifty_candles, target_dt) if nifty_candles else None

        stock_ret = None
        nifty_ret = None
        excess_ret = None
        if entry_px and exit_px and float(entry_px) > 0:
            stock_ret = round(((float(exit_px) - float(entry_px)) / float(entry_px)) * 100.0, 2)
        if n_entry and n_exit and float(n_entry) > 0:
            nifty_ret = round(((float(n_exit) - float(n_entry)) / float(n_entry)) * 100.0, 2)
        if stock_ret is not None and nifty_ret is not None:
            excess_ret = round(stock_ret - nifty_ret, 2)

        rows.append(
            {
                "horizon_days": horizon_days,
                "run_date": run_dt_str,
                "ticker": ticker,
                "track": e.get("track", ""),
                "action": e.get("action", ""),
                "quality_grade": e.get("quality_grade", ""),
                "entry_timing": e.get("entry_timing", ""),
                "regime": e.get("regime", ""),
                "user_decision": e.get("user_decision", ""),
                "stock_ret_pct": stock_ret,
                "nifty_ret_pct": nifty_ret,
                "excess_ret_pct": excess_ret,
                "revisit_trigger": e.get("revisit_trigger", ""),
                "biggest_risk": e.get("biggest_risk", ""),
            }
        )
    return rows


def render_review_markdown(rows: list[dict[str, Any]], token_status: str) -> str:
    lines = [
        "# Research Journal Multi-Horizon Review",
        "",
        f"Generated: {datetime.now():%Y-%m-%d %H:%M:%S}",
        f"**Upstox Data Status**: `{token_status}`",
        "",
    ]
    if not rows:
        lines.append("_No journal entries are old enough for the selected horizons yet._")
        return "\n".join(lines) + "\n"

    lines.append("| Horizon | Date | Ticker | Track | Action | Stock % | NIFTY % | Excess % | Decision |")
    lines.append("| :---: | --- | --- | :---: | --- | :---: | :---: | :---: | :---: |")
    for r in rows:
        s_ret = f"{r['stock_ret_pct']:+.2f}%" if r["stock_ret_pct"] is not None else "n/a"
        n_ret = f"{r['nifty_ret_pct']:+.2f}%" if r["nifty_ret_pct"] is not None else "n/a"
        e_ret = f"{r['excess_ret_pct']:+.2f}%" if r["excess_ret_pct"] is not None else "n/a"
        lines.append(
            f"| {r['horizon_days']}d | {r['run_date']} | **{r['ticker']}** | {r['track']} "
            f"| `{r['action']}` | {s_ret} | {n_ret} | {e_ret} | {r['user_decision']} |"
        )
    return "\n".join(lines) + "\n"


def summarize_reviews_by_track(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate realized excess returns vs NIFTY 50 per track for Platform Scout feedback."""
    buckets: dict[str, list[float]] = defaultdict(list)
    for r in rows or []:
        ex = r.get("excess_ret_pct")
        if ex is None:
            continue
        track = str(r.get("track") or "unknown").strip().lower()
        buckets[track].append(float(ex))

    by_track: dict[str, dict[str, Any]] = {}
    for tr, vals in sorted(buckets.items()):
        by_track[tr] = {
            "count": len(vals),
            "avg_excess_pct": round(sum(vals) / len(vals), 2),
            "win_rate_pct": round((sum(1 for v in vals if v > 0) / len(vals)) * 100.0, 1),
        }
    return {
        "updated_at": datetime.now().isoformat(timespec="seconds"),
        "total_rows": len(rows or []),
        "scored_rows": sum(len(v) for v in buckets.values()),
        "by_track": by_track,
    }


def save_reviews_summary(rows: list[dict[str, Any]], out_path: Path | None = None) -> Path:
    fp = out_path or DEFAULT_REVIEWS_JSON
    fp.parent.mkdir(parents=True, exist_ok=True)
    summary = summarize_reviews_by_track(rows)
    fp.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    return fp


def main() -> int:
    prefer_ipv4_if_enabled()
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    parser = argparse.ArgumentParser(description="Multi-horizon Research Journal reviewer (0 LLM tokens)")
    parser.add_argument("--horizons", nargs="+", type=int, default=list(DEFAULT_HORIZONS))
    args = parser.parse_args()

    journal = ResearchJournal()
    all_entries = journal.list_due_reviews(horizon_days=min(args.horizons))
    nifty_candles, status = fetch_daily_candles(NIFTY50_KEY, days=450)

    def _fetch(key: str) -> list[dict[str, Any]]:
        candles, _ = fetch_daily_candles(key, days=450)
        return candles

    all_rows: list[dict[str, Any]] = []
    for h in sorted(args.horizons):
        all_rows.extend(compute_review_rows(all_entries, h, candle_fetcher=_fetch, nifty_candles=nifty_candles))

    md = render_review_markdown(all_rows, token_status=status)
    out_path = config.EXPORTS_DIR / f"journal_review_{datetime.now():%Y%m%d_%H%M%S}.md"
    out_path.write_text(md, encoding="utf-8")
    json_path = save_reviews_summary(all_rows)
    print(md)
    print(f"[journal_review] Saved: {out_path}")
    print(f"[journal_review] Summary JSON (for Scout): {json_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
