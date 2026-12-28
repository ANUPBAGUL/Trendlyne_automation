"""Trendlyne Backtest Lab — offline forensic CSV analyzer & polite CDP runner.

Zero LLM tokens. Zero paywall/CAPTCHA bypass. Always separates gross headline
returns from real-world friction (turnover, round-trip slippage, LTCG vs STCG,
sub-Rs50 liquidity, single-stock concentration, and pre/post-2020 robustness).

Usage:
    # Analyze already-downloaded exports/backtest_*.csv offline (0 browser hits)
    python backtest_lab.py --analyze-local

    # Read-only sync: inspect all configured screeners' completed runs & unsupported fields
    python backtest_lab.py --fetch-all

    # Polite single-run submission (1 run per call)
    python backtest_lab.py --run under_valued --freq 12M --group MIDCAP
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import statistics
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

import config
import tools
from tl_tools.core import benchmark, costs
from tl_tools.core.net import prefer_ipv4_if_enabled

FREQ_VALUES: dict[str, tuple[str, float]] = {
    "12M": ("2", 1.0),
    "6M": ("4", 2.0),
    "3M": ("6", 4.0),
    "1M": ("8", 12.0),
    "1W": ("16", 52.0),
}

GROUP_VALUES: dict[str, str] = {
    "NSE": "exchange/NSE/",
    "ALL": "all",
    "NIFTY500": "index/NIFTY500/nifty-500/",
    "NIFTY50": "index/NIFTY50/nifty-50/",
    "LARGECAP": "mcap/LARGECAP/",
    "MIDCAP": "mcap/MIDCAP/",
    "SMALLCAP": "mcap/SMALLCAP/",
    "MICROCAP": "mcap/MICROCAP/",
}

DEFAULT_RESULTS_JSON = config.DATA_DIR / "backtest_results.json"
DEFAULT_BENCHMARK_CAGR_PCT = 13.5  # Approximate Nifty 500 TRI reference (not live-fetched)
STCG_TAX_RATE = 0.20
LTCG_TAX_RATE = 0.125


def _safe_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    s = str(val).replace(",", "").replace("₹", "").replace("%", "").strip()
    if not s or s.lower() in ("-", "--", "na", "n/a", "none"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _screener_id_from_url(url: str) -> str | None:
    m = re.search(r"/(\d+)/", str(url or ""))
    return m.group(1) if m else None


def _infer_periods_per_year(periods: list[dict[str, Any]]) -> float:
    if not periods:
        return 4.0
    spans: list[int] = []
    for p in periods[:10]:
        try:
            d0 = datetime.strptime(p["start"], "%Y-%m-%d")
            d1 = datetime.strptime(p["end"], "%Y-%m-%d")
            days = (d1 - d0).days
            if days > 0:
                spans.append(days)
        except Exception:
            continue
    if not spans:
        return 4.0
    med = statistics.median(spans)
    if med >= 280:
        return 1.0
    if med >= 140:
        return 2.0
    if med >= 60:
        return 4.0
    if med >= 20:
        return 12.0
    return 52.0


def parse_backtest_csv(csv_path: Path) -> list[dict[str, Any]]:
    """Parse Trendlyne's `/fundamentals/backtest-calculation/<run_id>/` CSV into periods."""
    periods: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    with csv_path.open("r", encoding="utf-8", errors="ignore") as fh:
        for row in csv.reader(fh):
            if not row:
                continue
            c0 = row[0].strip()
            m = re.match(r"(\d{4}-\d{2}-\d{2})\s+to\s+(\d{4}-\d{2}-\d{2})", c0)
            if m:
                cur = {
                    "start": m.group(1),
                    "end": m.group(2),
                    "end_year": int(m.group(2)[:4]),
                    "trades": [],
                    "avg_chg_pct": 0.0,
                    "nav": None,
                }
            elif cur is not None and c0 == "Total Change":
                cur["avg_chg_pct"] = _safe_float(row[5]) if len(row) > 5 else 0.0
                if cur["avg_chg_pct"] is None:
                    cur["avg_chg_pct"] = 0.0
                cur["nav"] = _safe_float(row[7]) if len(row) > 7 else None
                periods.append(cur)
                cur = None
            elif cur is not None and len(row) >= 5 and row[1].strip():
                ticker = row[1].split(" (")[0].strip().upper()
                cur["trades"].append(
                    {
                        "ticker": ticker,
                        "start_px": _safe_float(row[2]),
                        "end_px": _safe_float(row[3]),
                        "chg_pct": _safe_float(row[4]) or 0.0,
                        "weight_pct": _safe_float(row[6]) if len(row) > 6 else None,
                    }
                )
    return periods


def _max_drawdown_pct(nav_series: list[float]) -> float:
    if not nav_series:
        return 0.0
    peak = nav_series[0]
    worst = 0.0
    for v in nav_series:
        if v > peak:
            peak = v
        if peak > 0:
            dd = ((peak - v) / peak) * 100.0
            if dd > worst:
                worst = dd
    return round(worst, 2)


def _cagr_from_periods(periods: list[dict[str, Any]], ppy: float, rt_cost: float = 0.0, turnovers: list[float] | None = None) -> tuple[float, float]:
    if not periods:
        return 0.0, 100.0
    nav = 100.0
    for idx, p in enumerate(periods):
        to = turnovers[idx] if (turnovers and idx < len(turnovers)) else 0.0
        nav *= max(0.01, 1.0 + (float(p["avg_chg_pct"]) / 100.0) - to * rt_cost)
    years = max(len(periods) / max(ppy, 0.25), 0.25)
    cagr = ((nav / 100.0) ** (1.0 / years) - 1.0) * 100.0
    return round(cagr, 2), round(nav, 2)


def _compute_benchmark_post_tax_10y_cagr_pct(benchmark_cagr_pct: float) -> float:
    """Annualized post-tax CAGR of holding a benchmark 10Y with deferred 12.5% LTCG."""
    bm = benchmark_cagr_pct / 100.0
    if bm <= -1.0:
        return -100.0
    bm_growth_10y = (1.0 + bm) ** 10 - 1.0
    net_multiple = 1.0 + bm_growth_10y * (1.0 - LTCG_TAX_RATE)
    if net_multiple <= 0.0:
        return -100.0
    return round(((net_multiple ** 0.1) - 1.0) * 100.0, 2)


def _post_tax_cagr_pct(
    periods: list[dict[str, Any]],
    ppy: float,
    *,
    turnovers: list[float],
    rt_cost: float,
    tax_bucket: str,
) -> float:
    """Compute post-tax CAGR with timing consistent with the benchmark convention.

    - LTCG: gains accrue gross and deferred 12.5% tax is paid on terminal gain
      (same convention as ``_compute_benchmark_post_tax_10y_cagr_pct``).
    - STCG: positive gains are taxed at 20% each period (shorter holding period,
      realized on rebalance).
    """
    if not periods:
        return 0.0
    factor = 1.0
    for idx, p in enumerate(periods):
        to = turnovers[idx] if idx < len(turnovers) else 0.0
        net_f = max(0.01, 1.0 + (float(p["avg_chg_pct"]) / 100.0) - to * rt_cost)
        if tax_bucket == "STCG":
            gain = max(0.0, net_f - 1.0)
            net_f = 1.0 + gain * (1.0 - STCG_TAX_RATE)
        factor *= net_f
    if tax_bucket == "LTCG":
        gain = max(0.0, factor - 1.0)
        factor = 1.0 + gain * (1.0 - LTCG_TAX_RATE)
    years = max(len(periods) / max(ppy, 0.25), 0.25)
    cagr = ((factor ** (1.0 / years)) - 1.0) * 100.0
    return round(cagr, 2)


def analyze_backtest_csv(
    csv_path: Path,
    *,
    label: str | None = None,
    benchmark_cagr_pct: float | None = None,
    benchmark_lookup: Any = None,
) -> dict[str, Any]:
    """Compute honest friction-adjusted forensic metrics from a downloaded backtest CSV.

    Benchmark precedence:
    1. explicit ``benchmark_cagr_pct`` (explicit override),
    2. ``benchmark_lookup(start_date, end_date) -> benchmark meta dict`` (live/cached
       NIFTY 500 price + dividend proxy; ``is_tri=False`` always),
    3. static 13.5% fallback with explicit ``benchmark_source=static_fallback`` warning.

    Post-tax figures use simplified India equity delivery tax timing: 20% STCG taxed on
    positive gains each period (hold < 12M), or 12.5% LTCG deferred on terminal gain
    (hold >= 12M), matched to a 10Y deferred 12.5% LTCG benchmark reference.
    """
    periods = parse_backtest_csv(csv_path)
    name = label or csv_path.stem
    if not periods:
        return {"label": name, "csv": str(csv_path), "periods": 0, "verdict": "EMPTY"}

    first_start = str(periods[0].get("start") or "")
    last_end = str(periods[-1].get("end") or "")
    bench_meta: dict[str, Any] | None = None
    if benchmark_cagr_pct is not None:
        bench_meta = {
            "cagr_pct": float(benchmark_cagr_pct),
            "is_tri": False,
            "tri_basis": "explicit_override",
            "source": "explicit_override",
            "warning": "Benchmark CAGR passed explicitly by caller.",
            "window_start": first_start,
            "window_end": last_end,
        }
    elif callable(benchmark_lookup):
        try:
            looked = benchmark_lookup(first_start, last_end)
            if isinstance(looked, dict) and looked.get("cagr_pct") is not None:
                bench_meta = looked
        except Exception:
            bench_meta = None
    if bench_meta is None:
        bench_meta = benchmark.resolve_nifty500_benchmark(
            [], first_start, last_end, static_fallback_pct=DEFAULT_BENCHMARK_CAGR_PCT
        )
    benchmark_cagr_pct = float(bench_meta["cagr_pct"])

    ppy = _infer_periods_per_year(periods)
    freq_label = {1.0: "12M", 2.0: "6M", 4.0: "3M", 12.0: "1M", 52.0: "1W"}.get(ppy, f"{ppy:.0f}/yr")

    # Compute per-period turnover (fraction of portfolio replaced)
    turnovers: list[float] = []
    prev_set: set[str] = set()
    for p in periods:
        cur_set = {t["ticker"] for t in p["trades"]}
        if not prev_set:
            turnovers.append(0.0)
        elif not cur_set:
            turnovers.append(1.0)
        else:
            retained = len(prev_set & cur_set)
            turnovers.append(1.0 - retained / len(cur_set))
        prev_set = cur_set

    avg_to = statistics.mean(turnovers[1:]) if len(turnovers) > 1 else 0.0
    ann_to_pct = round(avg_to * ppy * 100.0, 1)
    est_hold_yrs = round(1.0 / max(avg_to * ppy, 0.05), 2) if avg_to > 0 else round(len(periods) / ppy, 2)
    tax_bucket = "LTCG" if est_hold_yrs >= 1.0 else "STCG"

    nav_curve = [100.0]
    for p in periods:
        nav_curve.append(nav_curve[-1] * max(0.01, 1.0 + float(p["avg_chg_pct"]) / 100.0))
    gross_cagr, final_nav = _cagr_from_periods(periods, ppy, rt_cost=0.0)
    net_1pct_cagr, _ = _cagr_from_periods(periods, ppy, rt_cost=0.01, turnovers=turnovers)
    net_2pct_cagr, _ = _cagr_from_periods(periods, ppy, rt_cost=0.02, turnovers=turnovers)
    max_dd = _max_drawdown_pct(nav_curve)

    est_post_tax_cagr = _post_tax_cagr_pct(
        periods,
        ppy,
        turnovers=turnovers,
        rt_cost=0.01,
        tax_bucket=tax_bucket,
    )
    benchmark_post_tax_10y = _compute_benchmark_post_tax_10y_cagr_pct(benchmark_cagr_pct)
    est_excess_post_tax_vs_bm = round(est_post_tax_cagr - benchmark_post_tax_10y, 2)
    calmar_ratio = round(net_1pct_cagr / max_dd, 2) if max_dd > 0 else None

    all_trades = [t for p in periods for t in p["trades"]]
    chgs = [float(t["chg_pct"]) for t in all_trades]
    pxs = [float(t["start_px"]) for t in all_trades if t["start_px"] is not None]
    wins = sum(1 for x in chgs if x > 0)
    win_rate = round((wins / len(chgs)) * 100.0, 1) if chgs else 0.0
    med_chg = round(statistics.median(chgs), 2) if chgs else 0.0
    mean_chg = round(statistics.mean(chgs), 2) if chgs else 0.0
    if chgs:
        s_chgs = sorted(chgs)
        cut = max(1, int(len(s_chgs) * 0.95))
        ex_top5 = round(statistics.mean(s_chgs[:cut]), 2)
    else:
        ex_top5 = 0.0

    pct_lt20 = round((sum(1 for x in pxs if x < 20.0) / len(pxs)) * 100.0, 1) if pxs else 0.0
    pct_lt50 = round((sum(1 for x in pxs if x < 50.0) / len(pxs)) * 100.0, 1) if pxs else 0.0
    med_px = round(statistics.median(pxs), 1) if pxs else 0.0

    cash_q = sum(1 for p in periods if not p["trades"])
    single_q = sum(1 for p in periods if len(p["trades"]) == 1)
    avg_stocks = round(statistics.mean([len(p["trades"]) for p in periods]), 2)

    early = [p for p in periods if p["end_year"] <= 2019]
    recent = [p for p in periods if p["end_year"] >= 2020]
    early_cagr = _cagr_from_periods(early, ppy)[0] if early else None
    recent_cagr = _cagr_from_periods(recent, ppy)[0] if recent else None

    by_yr: dict[int, float] = defaultdict(lambda: 1.0)
    for p in periods:
        by_yr[p["end_year"]] *= max(0.01, 1.0 + float(p["avg_chg_pct"]) / 100.0)
    yearly_returns = {str(y): round((v - 1.0) * 100.0, 1) for y, v in sorted(by_yr.items())}

    repeats = [f"{t} ({c})" for t, c in Counter(t["ticker"] for t in all_trades).most_common(5)]

    # Honest label flags — never hide risk behind headline CAGR
    cautions: list[str] = []
    if avg_stocks < 5.0 or (single_q / len(periods)) >= 0.15:
        cautions.append("CONCENTRATED")
    if ex_top5 < 0.5 and mean_chg > 1.5:
        cautions.append("OUTLIER_DRIVEN")
    if pct_lt50 >= 20.0:
        cautions.append("MICROCAP_LIQUIDITY")
    if max_dd >= 60.0:
        cautions.append("HIGH_DRAWDOWN")
    if est_excess_post_tax_vs_bm < 0:
        cautions.append("LAGGED_BENCHMARK")
    verdict_parts = list(cautions[:2])
    if "LAGGED_BENCHMARK" in cautions and "LAGGED_BENCHMARK" not in verdict_parts:
        verdict_parts.append("LAGGED_BENCHMARK")
    verdict = "ROBUST_WITH_CAUTION" if not cautions else "+".join(verdict_parts)
    if not cautions and net_1pct_cagr >= 15.0:
        verdict = "ROBUST_CANDIDATE"

    # Walk-forward robustness gate: explicit reject/unverified verdict separate from legacy headline verdict
    gate_reasons: list[str] = []
    if ex_top5 <= 0.0 or "OUTLIER_DRIVEN" in cautions:
        gate_reasons.append("EX_TOP5_EDGE_COLLAPSE")
    if "MICROCAP_LIQUIDITY" in cautions:
        gate_reasons.append("MICROCAP_LIQUIDITY")
    if "LAGGED_BENCHMARK" in cautions:
        gate_reasons.append("LAGGED_BENCHMARK_NET")
    if max_dd >= 60.0:
        gate_reasons.append("HIGH_DRAWDOWN")
    gate_reasons.append("SURVIVORSHIP_UNVERIFIED")
    hard = [r for r in gate_reasons if r != "SURVIVORSHIP_UNVERIFIED"]
    robustness_gate = {
        "verdict": "REJECT" if hard else "UNVERIFIED",
        "accepted": False,
        "reasons": gate_reasons,
        "note": "Trendlyne backtest CSV lacks point-in-time delisted universe; full walk-forward gate requires tl_tools.core.walkforward with PIT candles.",
    }
    # Round-trip statutory+DP charge for a realistic ₹1,00,000 order at ₹100/share
    delivery_rt_cost_pct = costs.round_trip_cost_pct(100.0, 100.0, 1000.0)

    return {
        "label": name,
        "csv": str(csv_path),
        "freq": freq_label,
        "periods": len(periods),
        "total_slots": len(all_trades),
        "unique_tickers": len({t["ticker"] for t in all_trades}),
        "avg_stocks_per_period": avg_stocks,
        "cash_periods": cash_q,
        "single_stock_periods": single_q,
        "gross_cagr_pct": gross_cagr,
        "net_cagr_1pct_rt": net_1pct_cagr,
        "net_cagr_2pct_rt": net_2pct_cagr,
        "est_post_tax_cagr_pct": est_post_tax_cagr,
        "benchmark_cagr_pct": benchmark_cagr_pct,
        "benchmark_post_tax_10y_cagr_pct": benchmark_post_tax_10y,
        "benchmark_source": str(bench_meta.get("source") or "static_fallback"),
        "benchmark_is_tri": bool(bench_meta.get("is_tri", False)),
        "benchmark_tri_basis": str(bench_meta.get("tri_basis") or "static_assumption"),
        "benchmark_warning": str(bench_meta.get("warning") or ""),
        "benchmark_window_start": str(bench_meta.get("window_start") or first_start),
        "benchmark_window_end": str(bench_meta.get("window_end") or last_end),
        "est_excess_post_tax_vs_bm_pct": est_excess_post_tax_vs_bm,
        "calmar_ratio": calmar_ratio,
        "final_nav": final_nav,
        "max_drawdown_pct": max_dd,
        "win_rate_pct": win_rate,
        "mean_trade_pct": mean_chg,
        "median_trade_pct": med_chg,
        "ex_top5_mean_pct": ex_top5,
        "annualized_turnover_pct": ann_to_pct,
        "est_hold_years": est_hold_yrs,
        "tax_bucket": tax_bucket,
        "median_entry_px": med_px,
        "pct_lt20": pct_lt20,
        "pct_lt50": pct_lt50,
        "early_cagr_pct": early_cagr,
        "recent_cagr_pct": recent_cagr,
        "yearly_returns": yearly_returns,
        "top_repeats": repeats,
        "cautions": cautions,
        "verdict": verdict,
        "robustness_gate": robustness_gate,
        "delivery_rt_cost_pct": delivery_rt_cost_pct,
        "cost_model_note": (
            "Net 1%/2% RT are flat sensitivity cases. Statutory NSE delivery round-trip charges "
            f"~{delivery_rt_cost_pct:.3f}% of entry turnover (see tl_tools/core/costs.py for exact legs); "
            "spread/impact slippage and liquidity caps are modeled explicitly in tl_tools/core/walkforward.py."
        ),
    }


def render_lab_markdown(results: list[dict[str, Any]], *, blockers: dict[str, str] | None = None) -> str:
    lines = [
        "# Trendlyne Backtest Lab — Forensic Leaderboard",
        "",
        f"Generated: {datetime.now():%Y-%m-%d %H:%M:%S}",
        "",
        "> Gross headline CAGR hides slippage, turnover, STCG taxes, microcap liquidity, and 1-stock concentration. Always read `Net 1% RT`, `Ex-Top-5%`, `MaxDD`, and `Tax` together.",
        "",
    ]
    if not results:
        lines.append("_No backtest CSVs found._")
    else:
        lines.append("| Run | Freq | Gross CAGR | Net 1% RT | Post-Tax | vs BM | MaxDD | Calmar | Avg Stks | Median | Ex-Top5% | Win % | Ann TO | Tax | Verdict |")
        lines.append("| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | --- |")
        for r in sorted(results, key=lambda x: x.get("net_cagr_1pct_rt", -999.0), reverse=True):
            if r.get("periods", 0) == 0:
                continue
            post_tax = f"{r['est_post_tax_cagr_pct']:.2f}%" if r.get("est_post_tax_cagr_pct") is not None else "n/a"
            vs_bm = f"{r['est_excess_post_tax_vs_bm_pct']:+.2f}%" if r.get("est_excess_post_tax_vs_bm_pct") is not None else "n/a"
            calmar = f"{r['calmar_ratio']:.2f}" if r.get("calmar_ratio") is not None else "n/a"
            lines.append(
                f"| **{r['label']}** | {r['freq']} | {r['gross_cagr_pct']:.2f}% | {r['net_cagr_1pct_rt']:.2f}% "
                f"| {post_tax} | {vs_bm} | {r['max_drawdown_pct']:.1f}% | {calmar} "
                f"| {r['avg_stocks_per_period']:.1f} | {r['median_trade_pct']:+.2f}% "
                f"| {r['ex_top5_mean_pct']:+.2f}% | {r['win_rate_pct']:.1f}% | {r['annualized_turnover_pct']:.0f}% "
                f"| `{r['tax_bucket']}` | `{r['verdict']}` |"
            )
        bm_rates = {r.get("benchmark_cagr_pct", DEFAULT_BENCHMARK_CAGR_PCT) for r in results if r.get("periods", 0) > 0}
        bm_ref = f"{next(iter(bm_rates)):.1f}%" if len(bm_rates) == 1 else f"{DEFAULT_BENCHMARK_CAGR_PCT:.1f}%"
        sources = sorted({str(r.get("benchmark_source") or "static_fallback") for r in results if r.get("periods", 0) > 0})
        warnings = sorted({str(r.get("benchmark_warning") or "") for r in results if r.get("periods", 0) > 0 and r.get("benchmark_warning")})
        src_txt = ", ".join(sources) if sources else "static_fallback"
        warn_txt = f" Warning: {' | '.join(warnings)}" if warnings else ""
        lines.append("")
        lines.append(
            f"_Note: `Post-Tax` uses `Net 1% RT` with simplified India equity tax timing "
            f"(20% STCG on positive gains each period if est. hold < 12M; 12.5% LTCG deferred on terminal gain if >= 12M); "
            f"`vs BM` compares against a {bm_ref} Nifty 500 TRI reference (source: `{src_txt}`, "
            f"never silently labeled official TRI) held 10Y with deferred 12.5% LTCG.{warn_txt}_"
        )
        lines.append("")
        lines.append("## Regime & Liquidity Notes")
        for r in sorted(results, key=lambda x: x.get("net_cagr_1pct_rt", -999.0), reverse=True):
            if r.get("periods", 0) == 0:
                continue
            early = f"{r['early_cagr_pct']:.1f}%" if r.get("early_cagr_pct") is not None else "n/a"
            recent = f"{r['recent_cagr_pct']:.1f}%" if r.get("recent_cagr_pct") is not None else "n/a"
            lines.append(
                f"- **{r['label']}**: 2013–2019={early} | 2020+={recent} | "
                f"`<₹20`={r['pct_lt20']:.1f}% | `<₹50`={r['pct_lt50']:.1f}% | "
                f"Cash={r['cash_periods']}/{r['periods']} | 1-stock={r['single_stock_periods']}/{r['periods']} | "
                f"Repeats: {', '.join(r['top_repeats'][:4])}"
            )
    if results:
        lines.extend(["", "## Robustness Gate (Walk-Forward Rules)", ""])
        for r in sorted(results, key=lambda x: x.get("net_cagr_1pct_rt", -999.0), reverse=True):
            g = r.get("robustness_gate") or {}
            if r.get("periods", 0) == 0 or not g:
                continue
            lines.append(
                f"- **{r['label']}**: `{g.get('verdict', 'UNVERIFIED')}` — "
                f"{', '.join(g.get('reasons') or []) or 'no issues'} "
                f"(delivery RT statutory cost ~{r.get('delivery_rt_cost_pct', 'n/a')}%)"
            )
    if blockers:
        lines.extend(["", "## Screeners With Non-Backtestable Trendlyne Fields", ""])
        for key, msg in sorted(blockers.items()):
            lines.append(f"- **`{key}`**: {msg}")
    return "\n".join(lines) + "\n"


def analyze_local(
    exports_dir: Path | None = None,
    *,
    save_outputs: bool = True,
    benchmark_lookup: Any = None,
) -> dict[str, Any]:
    target_dir = exports_dir or config.EXPORTS_DIR
    files = sorted(target_dir.glob("backtest_*.csv"))

    def _default_lookup(start: str, end: str) -> dict[str, Any]:
        # Offline-safe: reads data/nifty500_benchmark.json cache only (never fetches network).
        return benchmark.get_nifty500_benchmark(start, end, allow_network=False)

    lookup = benchmark_lookup if callable(benchmark_lookup) else _default_lookup
    results = [analyze_backtest_csv(p, benchmark_lookup=lookup) for p in files]
    bm_sources = sorted({str(r.get("benchmark_source") or "static_fallback") for r in results if r.get("periods", 0) > 0})
    payload = {
        "updated_at": datetime.now().isoformat(timespec="seconds"),
        "results": results,
        "blockers": {},
        "benchmark": {
            "sources": bm_sources or ["static_fallback"],
            "note": "Live/cached benchmark uses Upstox NIFTY 500 price index + 1.1% dividend-yield proxy; not official TRI.",
        },
    }
    md = render_lab_markdown(results)
    if save_outputs:
        DEFAULT_RESULTS_JSON.parent.mkdir(parents=True, exist_ok=True)
        DEFAULT_RESULTS_JSON.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        out_md = target_dir / f"backtest_lab_{datetime.now():%Y%m%d_%H%M%S}.md"
        out_md.write_text(md, encoding="utf-8")
        payload["report_path"] = str(out_md)
    payload["markdown"] = md
    return payload


def fetch_all_live(*, exports_dir: Path | None = None) -> dict[str, Any]:
    """Read-only sync of completed runs and unsupported-field alerts across config.SCREENERS."""
    target_dir = exports_dir or config.EXPORTS_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    blockers: dict[str, str] = {}
    downloaded: list[str] = []

    with tools.open_trendlyne_page() as page:
        for key, url in config.SCREENERS.items():
            sid = _screener_id_from_url(url)
            if not sid:
                continue
            tools.fetch_page_checked(
                page,
                f"https://trendlyne.com/fundamentals/back-tests/{sid}/",
                timeout_ms=30000,
                pause_range=(1.0, 1.5),
            )
            info = page.evaluate("""() => {
                const alerts = Array.from(document.querySelectorAll('.alert, .error, .text-danger, .warning, [role="alert"]'))
                    .map(e => (e.innerText || '').trim().replace(/\\s+/g, ' '))
                    .filter(x => x && !/no backtest/i.test(x));
                const links = [...new Set(Array.from(document.querySelectorAll('a'))
                    .filter(a => (a.getAttribute('href') || '').includes('/back-test/runhistory/overview/'))
                    .map(a => a.href))];
                return {alerts, links};
            }""")
            if info["alerts"]:
                blockers[key] = info["alerts"][0][:240]
            for ov_url in info["links"]:
                m = re.search(r"/(\d+)/?$", ov_url)
                if not m:
                    continue
                rid = m.group(1)
                existing = list(target_dir.glob(f"backtest_{key}*_{rid}.csv"))
                if existing:
                    continue
                resp = page.request.get(f"https://trendlyne.com/fundamentals/backtest-calculation/{rid}/", timeout=30000)
                if resp.status == 200 and "As on Date" in resp.text()[:200]:
                    out_csv = target_dir / f"backtest_{key}_{rid}.csv"
                    out_csv.write_text(resp.text(), encoding="utf-8")
                    downloaded.append(str(out_csv))

    payload = analyze_local(exports_dir=target_dir, save_outputs=False)
    payload["blockers"] = blockers
    payload["downloaded"] = downloaded
    DEFAULT_RESULTS_JSON.parent.mkdir(parents=True, exist_ok=True)
    DEFAULT_RESULTS_JSON.write_text(
        json.dumps(
            {
                "updated_at": payload["updated_at"],
                "results": payload["results"],
                "blockers": blockers,
                "benchmark": payload.get("benchmark") or {},
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    md = render_lab_markdown(payload["results"], blockers=blockers)
    out_md = target_dir / f"backtest_lab_{datetime.now():%Y%m%d_%H%M%S}.md"
    out_md.write_text(md, encoding="utf-8")
    payload["report_path"] = str(out_md)
    payload["markdown"] = md
    return payload


def submit_single_backtest(screener_key: str, *, freq: str = "12M", group: str = "NSE") -> dict[str, Any]:
    """Politely submit one Trendlyne backtest run (no paywall/field-block bypass)."""
    url = config.SCREENERS.get(screener_key)
    sid = _screener_id_from_url(url or "")
    if not sid:
        raise ValueError(f"Unknown or unconfigured screener key: {screener_key}")
    freq_val = FREQ_VALUES[freq.upper()][0]
    group_val = GROUP_VALUES[group.upper()]

    with tools.open_trendlyne_page() as page:
        tools.fetch_page_checked(
            page,
            f"https://trendlyne.com/fundamentals/back-tests/{sid}/",
            timeout_ms=30000,
            pause_range=(1.5, 2.0),
        )
        alerts = page.evaluate("""() => Array.from(document.querySelectorAll('.alert, .error, .text-danger, [role="alert"]'))
            .map(e => (e.innerText || '').trim().replace(/\\s+/g, ' '))
            .filter(x => x && /remove these fields|don't support/i.test(x))""")
        if alerts:
            return {"status": "blocked_unsupported_fields", "screener": screener_key, "reason": alerts[0][:240]}
        page.select_option("#frequencySelect", value=freq_val)
        page.select_option("#JS_BKTGroupSelector", value=group_val)
        page.wait_for_timeout(400)
        btn = page.locator("#backtest_intro5")
        if btn.count() == 0 or not btn.is_enabled():
            return {"status": "button_disabled", "screener": screener_key, "reason": "Run Backtest button unavailable"}
        btn.click()
        page.wait_for_timeout(3000)
        status_txt = page.evaluate("""() => {
            const b = (document.body.innerText || '').replace(/\\s+/g, ' ');
            const m = b.match(/Dec\\.\\s+\\d+,\\s+\\d+\\s*\\|\\s*[A-Za-z0-9 ()]+/);
            return m ? m[0] : 'submitted';
        }""")
        return {
            "status": "queued",
            "screener": screener_key,
            "screener_id": sid,
            "freq": freq.upper(),
            "group": group.upper(),
            "trendlyne_status": status_txt,
        }


def main(argv: list[str] | None = None) -> int:
    prefer_ipv4_if_enabled()
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    parser = argparse.ArgumentParser(description="Trendlyne Backtest Lab (0 LLM tokens, read-only)")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--analyze-local", action="store_true", help="Analyze exports/backtest_*.csv offline")
    group.add_argument("--fetch-all", action="store_true", help="Sync completed runs & blockers across config.SCREENERS")
    group.add_argument("--run", dest="run_key", help="Submit one polite backtest run for a screener key")
    parser.add_argument("--freq", choices=sorted(FREQ_VALUES), default="12M")
    parser.add_argument("--group", choices=sorted(GROUP_VALUES), default="NSE")
    parser.add_argument(
        "--refresh-benchmark",
        action="store_true",
        help="Refresh cached NIFTY 500 live index candles (read-only Upstox GET) before analyzing",
    )
    args = parser.parse_args(argv)

    if args.analyze_local:
        if args.refresh_benchmark:
            b = benchmark.refresh_nifty500_benchmark()
            print(f"[backtest_lab] Benchmark cache: status={b.get('status')} candles={len(b.get('candles') or [])}")
        out = analyze_local()
        print(out["markdown"])
        print(f"[backtest_lab] Saved: {out['report_path']}")
        return 0
    if args.fetch_all:
        out = fetch_all_live()
        print(out["markdown"])
        print(f"[backtest_lab] Downloaded {len(out['downloaded'])} new CSV(s); saved: {out['report_path']}")
        return 0
    res = submit_single_backtest(args.run_key, freq=args.freq, group=args.group)
    print(json.dumps(res, indent=2))
    return 0 if res.get("status") == "queued" else 2


if __name__ == "__main__":
    sys.exit(main())
