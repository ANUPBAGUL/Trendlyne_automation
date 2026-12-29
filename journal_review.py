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
from tl_tools.approved.upstox_data import NIFTY500_KEY, fetch_daily_candles, resolve_instrument_key
from tl_tools.core import validation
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
    benchmark_key: str = "NIFTY500",
) -> list[dict[str, Any]]:
    """Compute realized stock vs NIFTY 500 (price) returns + MAE/MFE for matured entries."""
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

        mae_info = validation.compute_mae_mfe(
            stock_candles,
            entry_date=run_dt_str,
            entry_px=float(entry_px) if entry_px else 0.0,
            exit_date=target_dt,
        ) if entry_px else {"mae_pct": None, "mfe_pct": None, "mae_basis": "", "days_to_mae": None, "days_to_mfe": None}
        planned_rr = e.get("rr_ratio")
        risk_pct = e.get("risk_pct")
        invalidation = e.get("invalidation_price")
        if risk_pct is None and entry_px and invalidation and 0 < float(invalidation) < float(entry_px):
            risk_pct = round(((float(entry_px) - float(invalidation)) / float(entry_px)) * 100.0, 3)
        realized_rr = None
        if stock_ret is not None and risk_pct and float(risk_pct) > 0:
            realized_rr = round(stock_ret / float(risk_pct), 2)

        rows.append(
            {
                "thread_id": e.get("thread_id", ""),
                "horizon_days": horizon_days,
                "run_date": run_dt_str,
                "ticker": ticker,
                "screener": e.get("screener", ""),
                "track": e.get("track", ""),
                "action": e.get("action", ""),
                "quality_grade": e.get("quality_grade", ""),
                "entry_timing": e.get("entry_timing", ""),
                "regime": e.get("regime", ""),
                "user_decision": e.get("user_decision", ""),
                "conviction_score": e.get("conviction_score"),
                "quant_score": e.get("quant_score"),
                "critic_is_value_trap": bool(e.get("critic_is_value_trap", False)),
                "verifier_downgraded": bool(e.get("verifier_downgraded", False)),
                "gate_reasons": e.get("gate_reasons") or [],
                "entry_px": entry_px,
                "exit_px": exit_px,
                "stock_ret_pct": stock_ret,
                "benchmark_key": benchmark_key,
                "benchmark_ret_pct": nifty_ret,
                "nifty_ret_pct": nifty_ret,
                "nifty500_ret_pct": nifty_ret if benchmark_key == "NIFTY500" else None,
                "excess_ret_pct": excess_ret,
                "excess_return_pct": excess_ret,
                "mae_pct": mae_info.get("mae_pct"),
                "mfe_pct": mae_info.get("mfe_pct"),
                "mae_basis": mae_info.get("mae_basis", ""),
                "days_to_mae": mae_info.get("days_to_mae"),
                "days_to_mfe": mae_info.get("days_to_mfe"),
                "planned_rr": planned_rr,
                "realized_rr": realized_rr,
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
        "**Benchmark**: NIFTY 500 price index (Upstox; not official TRI; no dividend adjustment)",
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
    # Embed detail rows so attribution & validation scorecards can see real matured reviews.
    # Keep legacy summary keys unchanged for Scout/UI compatibility.
    clean_rows: list[dict[str, Any]] = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        item = dict(r)
        if item.get("excess_return_pct") is None and item.get("excess_ret_pct") is not None:
            item["excess_return_pct"] = item.get("excess_ret_pct")
        if item.get("excess_ret_pct") is None and item.get("excess_return_pct") is not None:
            item["excess_ret_pct"] = item.get("excess_return_pct")
        clean_rows.append(item)
    summary["reviews"] = clean_rows[-5000:]
    fp.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    return fp


def run_reviews(
    horizons: list[int] | None = None,
    *,
    journal: ResearchJournal | None = None,
    fetch_candles: Any = None,
    as_of: datetime | None = None,
    save: bool = True,
    cache: Any = None,
    max_entries: int | None = None,
    max_tickers: int | None = None,
) -> dict[str, Any]:
    """Reusable multi-horizon review pipeline (pure local + bounded read-only Upstox)."""
    valid_hz: set[int] = set()
    for x in horizons or DEFAULT_HORIZONS:
        try:
            xi = int(x)
        except (TypeError, ValueError):
            continue
        if xi in DEFAULT_HORIZONS:
            valid_hz.add(xi)
    hz = sorted(valid_hz)
    if not hz:
        hz = list(DEFAULT_HORIZONS)
    j = journal if journal is not None else ResearchJournal(ensure_schema=bool(save))
    errors: list[str] = []
    warnings: list[str] = []
    entry_cap = int(max_entries if max_entries is not None else getattr(config, "JOURNAL_REVIEW_MAX_ENTRIES", 250) or 250)
    ticker_cap = int(max_tickers if max_tickers is not None else getattr(config, "JOURNAL_REVIEW_MAX_FETCH_TICKERS", 100) or 100)
    all_entries = j.list_due_reviews(horizon_days=min(hz), as_of=as_of)
    truncated_entries = max(0, len(all_entries) - max(1, entry_cap))
    if truncated_entries:
        all_entries = all_entries[: max(1, entry_cap)]
        warnings.append(f"REVIEW_ENTRIES_TRUNCATED: processed {len(all_entries)} of {len(all_entries) + truncated_entries} due entries")
    cache_obj = cache
    if fetch_candles is None and cache_obj is None:
        try:
            from tl_tools.core.cache import TTLCache
            cache_obj = TTLCache()
        except Exception:
            cache_obj = None
    try:
        if fetch_candles is not None:
            nifty_candles, status = fetch_candles(NIFTY500_KEY)
        else:
            nifty_candles, status = fetch_daily_candles(NIFTY500_KEY, days=900, cache=cache_obj)
    except Exception as exc:
        nifty_candles, status = [], f"error:{type(exc).__name__}"
        errors.append(f"benchmark fetch: {type(exc).__name__}")
    if status in ("no_token", "auth_expired"):
        errors.append(f"Upstox benchmark status={status}")

    fetch_memo: dict[str, list[dict[str, Any]]] = {}
    budget_skipped: set[str] = set()

    def _fetch(key: str) -> list[dict[str, Any]]:
        k = str(key or "")
        if k in fetch_memo:
            return fetch_memo[k]
        if len(fetch_memo) >= max(1, ticker_cap):
            budget_skipped.add(k)
            fetch_memo[k] = []
            return []
        try:
            if fetch_candles is not None:
                candles, _ = fetch_candles(k)
            else:
                candles, _ = fetch_daily_candles(k, days=900, cache=cache_obj)
            fetch_memo[k] = list(candles or [])
            return fetch_memo[k]
        except Exception as exc:
            errors.append(f"candle fetch {k}: {type(exc).__name__}")
            fetch_memo[k] = []
            return []

    all_rows: list[dict[str, Any]] = []
    if nifty_candles:
        for h in hz:
            all_rows.extend(
                compute_review_rows(
                    all_entries, h, candle_fetcher=_fetch, nifty_candles=nifty_candles, as_of=as_of
                )
            )
    if budget_skipped:
        warnings.append(f"REVIEW_FETCH_BUDGET: skipped {len(budget_skipped)} ticker fetch(es) over cap {ticker_cap}")
    md = render_review_markdown(all_rows, token_status=status)
    report_path = ""
    summary_path = ""
    if save:
        out_path = config.EXPORTS_DIR / f"journal_review_{datetime.now():%Y%m%d_%H%M%S}.md"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(md, encoding="utf-8")
        report_path = str(out_path)
        summary_path = str(save_reviews_summary(all_rows))
    return {
        "status": "ok" if nifty_candles else "unavailable",
        "token_status": status,
        "rows": all_rows,
        "markdown": md,
        "report_path": report_path,
        "summary_path": summary_path,
        "warnings": warnings,
        "truncated_entries": truncated_entries,
        "fetch_budget_skipped": len(budget_skipped),
        "errors": errors,
    }


def main() -> int:
    prefer_ipv4_if_enabled()
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    parser = argparse.ArgumentParser(description="Multi-horizon Research Journal reviewer (0 LLM tokens)")
    parser.add_argument("--horizons", nargs="+", type=int, default=list(DEFAULT_HORIZONS))
    args = parser.parse_args()

    out = run_reviews(args.horizons, save=True)
    print(out["markdown"])
    if out["report_path"]:
        print(f"[journal_review] Saved: {out['report_path']}")
    if out["summary_path"]:
        print(f"[journal_review] Summary JSON (for Scout): {out['summary_path']}")
    for err in out.get("errors") or []:
        print(f"[journal_review] warning: {err}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
