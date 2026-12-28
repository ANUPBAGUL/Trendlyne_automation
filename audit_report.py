"""Zero-token Cross-Source Forensic Auditor for Trendlyne Research Reports.

Independently cross-checks the latest report's actionable/radar finalists across:
  1. Exported Screener CSV rows (`exports/*.csv`)
  2. Trendlyne deep section pages (`financials`, `buy_sell_zone`)
  3. Read-only Upstox V3 daily candles (`ltp`, `rsi_14`, `volume_partial`)

Flags any >5% disagreement (min 2.0 absolute floor) as `SOURCE_MISMATCH` and never fakes
a `MATCH` when a second source is missing (`INCOMPLETE`). Read-only, 0 LLM tokens.

Usage:
    python audit_report.py
    python audit_report.py --report exports/report_20261224_141807.md --max-stocks 4
    python audit_report.py --tickers COFORGE DBOL ENRIN
"""

from __future__ import annotations

import argparse
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

import config
import tools
from tl_tools.approved import stock_section, upstox_data
from tl_tools.core.cache import TTLCache
from tl_tools.core.journal import ResearchJournal
from tl_tools.core.net import prefer_ipv4_if_enabled

_ACTIONABLE_TABLE_RE = re.compile(
    r"^\|\s*\*\*([A-Z0-9._-]+)\*\*[^|]*\|[^|]*\|[^|]*\|[^|]*\|\s*`([A-Z_]+)`\s*\|",
    re.M,
)
_INCLUDED_ACTIONS = {"PRIORITY_WATCHLIST", "ADD_TO_WATCHLIST", "TRACK_WAIT_FOR_ENTRY", "ALERT_ONLY", "VERIFY_GAP"}


def _to_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return None if pd.isna(val) else float(val)
    s = str(val).replace(",", "").replace("₹", "").replace("%", "").strip()
    if not s or s.lower() in ("nan", "none", "-", "--", "na", "n/a"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def extract_finalists_from_report(report_md: str, *, max_stocks: int = 4) -> list[dict[str, str]]:
    """Extract non-skipped finalists from a generated report Markdown table."""
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for m in _ACTIONABLE_TABLE_RE.finditer(report_md or ""):
        ticker, action = m.group(1).strip().upper(), m.group(2).strip().upper()
        if action in _INCLUDED_ACTIONS and ticker not in seen:
            seen.add(ticker)
            out.append({"ticker": ticker, "action": action})
            if len(out) >= max_stocks:
                break
    return out


def find_latest_csv_row(ticker: str, exports_dir: Path | None = None) -> dict[str, Any]:
    """Find the most recent real exported CSV row matching `ticker`."""
    e_dir = exports_dir or config.EXPORTS_DIR
    t_up = (ticker or "").strip().upper()
    if not e_dir.is_dir() or not t_up:
        return {}
    csvs = sorted(e_dir.glob("*.csv"), key=lambda p: p.stat().st_mtime, reverse=True)
    for csv_path in csvs[:25]:
        try:
            df = pd.read_csv(csv_path)
            df.columns = [" ".join(str(c).split()) for c in df.columns]
            for raw in df.to_dict(orient="records"):
                row = {str(k): (None if pd.isna(v) else v) for k, v in raw.items()}
                sym = tools._extract_ticker_from_row(row)
                if sym == t_up:
                    row["_csv_source"] = csv_path.name
                    return row
        except Exception:
            continue
    return {}


def _get_first_num(row: dict[str, Any], aliases: tuple[str, ...]) -> float | None:
    norm = {" ".join(k.split()).lower(): v for k, v in row.items()}
    for a in aliases:
        key = " ".join(a.split()).lower()
        if key in norm:
            num = _to_float(norm[key])
            if num is not None:
                return num
    return None


def compare_metric(
    name: str,
    val_a: float | None,
    src_a: str,
    val_b: float | None,
    src_b: str,
    *,
    rel_tol: float = 0.05,
    abs_floor: float = 2.0,
) -> dict[str, Any]:
    """Compare one metric across two independent sources without bluffing."""
    if val_a is None or val_b is None:
        return {
            "metric": name,
            "src_a": src_a,
            "val_a": val_a,
            "src_b": src_b,
            "val_b": val_b,
            "diff": None,
            "status": "INCOMPLETE",
        }
    diff = round(abs(val_a - val_b), 2)
    allowed = max(abs_floor, max(abs(val_a), abs(val_b)) * rel_tol)
    status = "MATCH" if diff <= allowed else "SOURCE_MISMATCH"
    return {
        "metric": name,
        "src_a": src_a,
        "val_a": round(val_a, 2),
        "src_b": src_b,
        "val_b": round(val_b, 2),
        "diff": diff,
        "allowed": round(allowed, 2),
        "status": status,
    }


def audit_stock_sources(
    ticker: str,
    *,
    csv_row: dict[str, Any],
    fin_data: dict[str, Any],
    zone_data: dict[str, Any],
    upstox_tech: dict[str, Any] | None,
) -> dict[str, Any]:
    """Cross-check CSV vs Trendlyne deep pages vs Upstox V3 for one ticker."""
    csv_name = str(csv_row.get("_csv_source") or "csv")
    csv_rev = _get_first_num(csv_row, ("Revenue Growth Annual YoY %", "Rev YoY Gr Qtr%", "Revenue YoY Growth %"))
    csv_pat = _get_first_num(csv_row, ("PAT YoY Gr Qtr%", "Net Profit Qtr Growth YoY %", "Net Profit YoY Growth %", "Net Profit Annual YoY Growth %"))
    csv_pe = _get_first_num(csv_row, ("PE TTM", "PE TTM Price to Earnings", "P/E TTM"))
    csv_ltp = _get_first_num(csv_row, ("LTP", "Current Price", "Close"))

    fin_metrics = (fin_data or {}).get("metrics") or {}
    fin_rev = _to_float(fin_metrics.get("revenue_yoy_pct"))
    fin_pat = _to_float(fin_metrics.get("pat_yoy_pct"))
    zone_pe = _to_float((zone_data or {}).get("current_pe"))
    up_ltp = _to_float((upstox_tech or {}).get("ltp"))

    checks = [
        compare_metric("Revenue YoY %", csv_rev, csv_name, fin_rev, "financials_page", rel_tol=0.05, abs_floor=2.5),
        compare_metric("PAT YoY %", csv_pat, csv_name, fin_pat, "financials_page", rel_tol=0.05, abs_floor=3.0),
        compare_metric("PE TTM", csv_pe, csv_name, zone_pe, "buy_sell_zone", rel_tol=0.05, abs_floor=1.5),
        compare_metric("LTP", csv_ltp, csv_name, up_ltp, "upstox_v3", rel_tol=0.03, abs_floor=2.0),
    ]
    statuses = {c["status"] for c in checks}
    if "SOURCE_MISMATCH" in statuses:
        overall = "MISMATCH_FOUND"
    elif "MATCH" in statuses:
        overall = "CLEAN" if "INCOMPLETE" not in statuses else "PARTIAL_MATCH"
    else:
        overall = "INCOMPLETE"

    return {
        "ticker": ticker,
        "overall": overall,
        "csv_source": csv_name if csv_row else "",
        "volume_partial": bool((upstox_tech or {}).get("volume_partial")),
        "checks": checks,
    }


def format_audit_markdown(audits: list[dict[str, Any]], report_label: str) -> str:
    lines = [
        "# Cross-Source Verification Audit (Zero-Token)",
        "",
        f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"**Target**: `{report_label}` | **Stocks Audited**: {len(audits)}",
        "",
        "| Ticker | Status | Metric | Source A | Source B | Diff | Verdict |",
        "| --- | :---: | --- | :---: | :---: | :---: | :---: |",
    ]
    for a in audits:
        for idx, c in enumerate(a["checks"]):
            tk = f"**{a['ticker']}**" if idx == 0 else ""
            st = f"`{a['overall']}`" if idx == 0 else ""
            va = "-" if c["val_a"] is None else str(c["val_a"])
            vb = "-" if c["val_b"] is None else str(c["val_b"])
            df = "-" if c["diff"] is None else str(c["diff"])
            lines.append(f"| {tk} | {st} | {c['metric']} | {va} | {vb} | {df} | `{c['status']}` |")
    mismatches = sum(1 for a in audits if a["overall"] == "MISMATCH_FOUND")
    lines.extend(["", f"**Summary**: {mismatches} stock(s) with `SOURCE_MISMATCH` (>5% disagreement across sources)."])
    return "\n".join(lines)


def _find_equity_url(ticker: str, journal: ResearchJournal) -> str:
    t_up = ticker.upper()
    try:
        rows = journal.recent_entries(limit=100)
        for r in rows:
            if str(r.get("ticker", "")).upper() == t_up and "/equity/" in str(r.get("snapshot_url") or ""):
                return str(r["snapshot_url"])
    except Exception:
        pass
    snap = tools.inspect_stock_snapshot(t_up)
    return str(snap.get("url") or "")


def run_audit(
    *,
    report_path: Path | None = None,
    tickers: list[str] | None = None,
    max_stocks: int = 4,
    save_report: bool = True,
) -> tuple[list[dict[str, Any]], Path | None, str]:
    cache = TTLCache()
    journal = ResearchJournal()
    inst_map = upstox_data.load_nse_instrument_map()

    if tickers:
        targets = [t.strip().upper() for t in tickers if t.strip()][:max_stocks]
        label = ", ".join(targets)
    else:
        if report_path is None:
            reports = sorted(config.EXPORTS_DIR.glob("report_*.md"), key=lambda p: p.stat().st_mtime, reverse=True)
            if not reports:
                return [], None, "no_reports"
            report_path = reports[0]
        md = report_path.read_text(encoding="utf-8", errors="ignore")
        targets = [x["ticker"] for x in extract_finalists_from_report(md, max_stocks=max_stocks)]
        label = report_path.name

    audits: list[dict[str, Any]] = []
    for t in targets:
        csv_row = find_latest_csv_row(t)
        eq_url = _find_equity_url(t, journal)
        fin_data = stock_section.fetch_stock_section(eq_url, "financials", cache=cache) if "/equity/" in eq_url else {}
        zone_data = stock_section.fetch_stock_section(eq_url, "buy_sell_zone", cache=cache) if "/equity/" in eq_url else {}

        tech = None
        isin = str(csv_row.get("ISIN") or "").strip() or None
        ikey = upstox_data.resolve_instrument_key(t, isin=isin) or inst_map.get(t)
        if ikey and upstox_data.get_upstox_token():
            sc, st = upstox_data.fetch_daily_candles(ikey, days=365, cache=cache)
            if st in ("ok", "cache_hit") and sc:
                tech = upstox_data.compute_technicals_from_candles(sc)
        audits.append(
            audit_stock_sources(t, csv_row=csv_row, fin_data=fin_data, zone_data=zone_data, upstox_tech=tech)
        )

    out_path: Path | None = None
    if save_report and audits:
        out_path = config.EXPORTS_DIR / f"audit_{datetime.now().strftime('%Y%m%d_%H%M%S')}.md"
        out_path.write_text(format_audit_markdown(audits, label), encoding="utf-8")
    return audits, out_path, label


def main() -> int:
    prefer_ipv4_if_enabled()
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    parser = argparse.ArgumentParser(description="Cross-source forensic auditor (CSV vs Trendlyne pages vs Upstox)")
    parser.add_argument("--report", default=None, help="Path to report_*.md (default: latest)")
    parser.add_argument("--tickers", nargs="+", default=None, help="Explicit ticker list to audit")
    parser.add_argument("--max-stocks", type=int, default=4, help="Max finalists to audit")
    parser.add_argument("--no-save", action="store_true", help="Print Markdown only")
    args = parser.parse_args()

    rp = Path(args.report) if args.report else None
    audits, out_path, label = run_audit(
        report_path=rp,
        tickers=args.tickers,
        max_stocks=args.max_stocks,
        save_report=not args.no_save,
    )
    print(format_audit_markdown(audits, label))
    if out_path:
        print(f"\n[audit_report] Saved: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
