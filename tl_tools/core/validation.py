"""Honest forward-validation scorecard & paper-mode maturity gate.

Zero LLM tokens, read-only/local. Never fabricates edge: when fewer than
`min_matured` real matured reviews exist, status is INSUFFICIENT_MATURED_DATA
and paper_mode stays True. Pure metric helpers are deterministic and unit-tested.
"""

from __future__ import annotations

import itertools
import json
import math
import statistics
from collections import defaultdict
from datetime import date as _date, timedelta
from pathlib import Path
from typing import Any

import config

DEFAULT_REVIEWS_PATH = config.DATA_DIR / "journal_reviews.json"
MIN_MATURED_FOR_EDGE = 30
ACTIONABLE_ACTIONS = frozenset({"PRIORITY_WATCHLIST", "ADD_TO_WATCHLIST", "TRACK_WAIT_FOR_ENTRY"})
DOWNGRADE_ACTIONS = frozenset({"SKIP", "NO_ACTION", "PASS", "ALERT_ONLY", "VERIFY_GAP", "TRACK_WAIT_FOR_ENTRY"})


def _finite(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _safe_mean(vals: list[float]) -> float | None:
    return round(statistics.mean(vals), 4) if vals else None


def _parse_date(raw: Any) -> str:
    return str(raw or "")[:10]


def close_on_or_after(
    candles: list[dict[str, Any]] | None,
    target_date: str,
    *,
    max_gap_days: int | None = 7,
) -> float | None:
    """Return first valid daily close on/after target_date within a bounded calendar gap.

    A bounded gap rejects stale/suspended series and prevents using a far-future bar
    as an entry/exit price. Pass max_gap_days=None only for deliberate unbounded lookups.
    """
    def _day(raw: Any) -> _date | None:
        s = str(raw or "").strip()[:10]
        if not s:
            return None
        try:
            return _date.fromisoformat(s)
        except ValueError:
            return None

    target = _day(target_date)
    if target is None:
        return None
    best: tuple[_date, float] | None = None
    for c in candles or []:
        if not isinstance(c, dict):
            continue
        d = _day(c.get("date"))
        px = _finite(c.get("close"))
        if d is None or px is None or px <= 0:
            continue
        if d < target:
            continue
        if max_gap_days is not None and (d - target).days > max(0, int(max_gap_days)):
            continue
        if best is None or d < best[0]:
            best = (d, px)
    return best[1] if best else None


def _midranks(vals: list[float]) -> list[float]:
    order = sorted(range(len(vals)), key=lambda i: vals[i])
    ranks = [0.0] * len(vals)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and vals[order[j + 1]] == vals[order[i]]:
            j += 1
        avg_rank = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[order[k]] = avg_rank
        i = j + 1
    return ranks


def spearman_rank_ic(
    xs: list[Any],
    ys: list[Any],
    *,
    min_n: int = 20,
) -> dict[str, Any]:
    """Pure-Python Spearman rank IC (midranks, no scipy)."""
    xv: list[float] = []
    yv: list[float] = []
    for x, y in zip(xs or [], ys or []):
        fx, fy = _finite(x), _finite(y)
        if fx is None or fy is None:
            continue
        xv.append(fx)
        yv.append(fy)
    n = len(xv)
    base = {"n": n, "min_n": int(min_n), "spearman_ic": None, "t_stat": None,
            "significant_5pct": False, "t_crit_approx": None}
    if n == 0:
        return {**base, "status": "NO_DATA"}
    if n < max(1, int(min_n)):
        return {**base, "status": "LOW_SAMPLE"}
    rx, ry = _midranks(xv), _midranks(yv)
    mx, my = statistics.mean(rx), statistics.mean(ry)
    vx = sum((r - mx) ** 2 for r in rx)
    vy = sum((r - my) ** 2 for r in ry)
    if vx <= 0 or vy <= 0:
        return {**base, "status": "NO_VARIANCE"}
    cov = sum((rx[i] - mx) * (ry[i] - my) for i in range(n))
    ic = max(-1.0, min(1.0, cov / math.sqrt(vx * vy)))
    t_stat = None
    if n > 2 and abs(ic) < 1.0:
        t_stat = ic * math.sqrt((n - 2) / max(1e-12, 1.0 - ic * ic))
    # Simple df-aware 5% two-sided critical-value approximation (no scipy dependency).
    t_crit = round(1.96 + 2.4 / max(1, n - 2), 3) if n >= 30 else None
    return {
        "status": "OK",
        "n": n,
        "min_n": int(min_n),
        "spearman_ic": round(ic, 4),
        "t_stat": round(t_stat, 4) if t_stat is not None else None,
        "t_crit_approx": t_crit,
        "significant_5pct": bool(t_stat is not None and t_crit is not None and abs(t_stat) >= t_crit),
    }


def compute_probability_scores(
    pairs: list[tuple[float, int]],
    *,
    min_n: int = 30,
) -> dict[str, Any]:
    """Brier/log-loss/ECE/reliability for already-probability pairs (p in [0,1], y in {0,1})."""
    clean: list[tuple[float, int]] = []
    for item in pairs or []:
        if not isinstance(item, (tuple, list)) or len(item) != 2:
            continue
        p = _finite(item[0])
        y_raw = item[1]
        if p is None or isinstance(y_raw, bool) or y_raw not in (0, 1, 0.0, 1.0, "0", "1"):
            continue
        if p < 0.0 or p > 1.0:
            continue
        clean.append((float(p), 1 if int(float(y_raw)) else 0))
    n = len(clean)
    if n < max(1, int(min_n)):
        return {"status": "INSUFFICIENT", "n": n, "min_n": int(min_n), "min_n_met": False,
                "brier": None, "log_loss": None, "ece": None, "mce": None, "reliability": []}
    brier = statistics.mean((p - y) ** 2 for p, y in clean)
    base_rate = statistics.mean(y for _, y in clean)
    brier_baseline = statistics.mean((base_rate - y) ** 2 for _, y in clean)
    p_c = [min(1.0 - 1e-6, max(1e-6, p)) for p, _ in clean]
    ll = -statistics.mean(y * math.log(p_c[i]) + (1 - y) * math.log(1.0 - p_c[i]) for i, (_, y) in enumerate(clean))
    bc = min(1.0 - 1e-6, max(1e-6, base_rate))
    ll_base = -statistics.mean(y * math.log(bc) + (1 - y) * math.log(1.0 - bc) for _, y in clean)
    edges = (0.0, 0.2, 0.4, 0.6, 0.8, 1.0)
    reliability: list[dict[str, Any]] = []
    ece = 0.0
    mce = 0.0
    for i in range(len(edges) - 1):
        lo, hi = edges[i], edges[i + 1]
        bucket = [(p, y) for p, y in clean if (lo < p <= hi) or (i == 0 and p == 0.0)]
        if not bucket:
            continue
        avg_p = statistics.mean(p for p, _ in bucket)
        obs = statistics.mean(y for _, y in bucket)
        gap = abs(obs - avg_p)
        w = len(bucket) / n
        ece += w * gap
        mce = max(mce, gap)
        reliability.append({
            "bin": f"{int(lo * 100)}-{int(hi * 100)}",
            "n": len(bucket),
            "avg_p": round(avg_p, 4),
            "observed_rate": round(obs, 4),
            "gap": round(gap, 4),
        })
    return {
        "status": "OK",
        "n": n,
        "min_n": int(min_n),
        "min_n_met": True,
        "base_rate": round(base_rate, 4),
        "brier": round(brier, 4),
        "brier_baseline": round(brier_baseline, 4),
        "brier_skill_score": round(1.0 - brier / brier_baseline, 4) if brier_baseline > 0 else None,
        "log_loss": round(ll, 4),
        "log_loss_baseline": round(ll_base, 4),
        "log_loss_skill_score": round(1.0 - ll / ll_base, 4) if ll_base > 0 else None,
        "ece": round(ece, 4),
        "mce": round(mce, 4),
        "reliability": reliability,
    }


def compute_quantile_ic(
    xs: list[Any],
    ys: list[Any],
    *,
    quantiles: int = 5,
    min_n: int = 30,
) -> dict[str, Any]:
    """Sort descending by signal x and report per-quantile mean y + top-minus-bottom spread."""
    pairs: list[tuple[float, float]] = []
    for x, y in zip(xs or [], ys or []):
        fx, fy = _finite(x), _finite(y)
        if fx is not None and fy is not None:
            pairs.append((fx, fy))
    n = len(pairs)
    q = max(2, int(quantiles or 5))
    if n < max(1, int(min_n)):
        return {"status": "INSUFFICIENT", "n": n, "quantiles": q, "groups": [], "top_minus_bottom_pct": None, "monotonic": None}
    pairs.sort(key=lambda t: (-t[0], t[1]))
    size = max(1, math.ceil(n / q))
    groups: list[dict[str, Any]] = []
    for i in range(0, n, size):
        chunk = pairs[i : i + size]
        if not chunk:
            continue
        mxs = [a for a, _ in chunk]
        mys = [b for _, b in chunk]
        groups.append({
            "bucket": len(groups) + 1,
            "label": f"Q{len(groups) + 1}",
            "n": len(chunk),
            "min_signal": round(min(mxs), 4),
            "max_signal": round(max(mxs), 4),
            "mean_signal": round(statistics.mean(mxs), 4),
            "mean_excess_pct": round(statistics.mean(mys), 4),
            "hit_rate_pct": round(100.0 * sum(1 for v in mys if v > 0) / len(mys), 2),
        })
    top = groups[0]["mean_excess_pct"]
    bottom = groups[-1]["mean_excess_pct"]
    means = [g["mean_excess_pct"] for g in groups]
    monotonic = all(means[i] >= means[i + 1] for i in range(len(means) - 1))
    return {
        "status": "OK",
        "n": n,
        "quantiles": q,
        "groups": groups,
        "top_minus_bottom_pct": round(top - bottom, 4),
        "monotonic": bool(monotonic),
    }


def compute_mae_mfe(
    candles: list[dict[str, Any]] | None,
    *,
    entry_date: str,
    entry_px: float,
    exit_date: str | None = None,
) -> dict[str, Any]:
    """Compute MFE/MAE from daily OHLC (falls back to close-only honestly)."""
    if not isinstance(candles, list) or not candles or not entry_date or not entry_px or entry_px <= 0:
        return {
            "status": "missing_candles",
            "mae_pct": None,
            "mfe_pct": None,
            "mae_basis": "",
            "days_to_mae": None,
            "days_to_mfe": None,
            "bars": 0,
        }
    d0 = _parse_date(entry_date)
    d1 = _parse_date(exit_date) if exit_date else None
    bars: list[tuple[str, float, float]] = []
    for c in candles:
        if not isinstance(c, dict):
            continue
        dt = _parse_date(c.get("date"))
        if not dt or dt <= d0:
            continue
        if d1 and dt > d1:
            continue
        close = _finite(c.get("close"))
        high = _finite(c.get("high"))
        low = _finite(c.get("low"))
        if close is None and high is None and low is None:
            continue
        bars.append((dt, high if high is not None else (close or entry_px), low if low is not None else (close or entry_px)))
    if not bars:
        return {
            "status": "no_forward_bars",
            "mae_pct": None,
            "mfe_pct": None,
            "mae_basis": "",
            "days_to_mae": None,
            "days_to_mfe": None,
            "bars": 0,
        }
    basis = "ohlc" if all(
        _finite(c.get("high")) is not None and _finite(c.get("low")) is not None
        for c in candles
        if isinstance(c, dict) and d0 < _parse_date(c.get("date")) <= (d1 or "9999-12-31")
    ) else "close_only"
    from datetime import date as _date

    def _days(dt: str) -> int:
        try:
            return (_date.fromisoformat(dt) - _date.fromisoformat(d0)).days
        except ValueError:
            return 0

    mfe = max(0.0, max(((h - entry_px) / entry_px) * 100.0 for _, h, _ in bars))
    mae = min(0.0, min(((l - entry_px) / entry_px) * 100.0 for _, _, l in bars))
    best = max(bars, key=lambda x: (x[1] - entry_px))
    worst = min(bars, key=lambda x: (x[2] - entry_px))
    return {
        "status": "ok",
        "mae_pct": round(mae, 2),
        "mfe_pct": round(mfe, 2),
        "mae_basis": basis,
        "days_to_mae": _days(worst[0]),
        "days_to_mfe": _days(best[0]),
        "bars": len(bars),
    }


def compute_trade_stats(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Forward expectancy, hit rate, win/loss, MAE/MFE, planned vs realized R:R."""
    rets: list[float] = []
    excess: list[float] = []
    maes: list[float] = []
    mfes: list[float] = []
    planned: list[float] = []
    realized: list[float] = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        sr = _finite(r.get("stock_ret_pct"))
        if sr is not None:
            rets.append(sr)
        ex = _finite(r.get("excess_ret_pct"))
        if ex is None:
            ex = _finite(r.get("excess_return_pct"))
        if ex is not None:
            excess.append(ex)
        m = _finite(r.get("mae_pct"))
        if m is not None:
            maes.append(m)
        f = _finite(r.get("mfe_pct"))
        if f is not None:
            mfes.append(f)
        p = _finite(r.get("planned_rr"))
        if p is None:
            p = _finite(r.get("rr_ratio"))
        if p is not None:
            planned.append(p)
        rz = _finite(r.get("realized_rr"))
        if rz is not None:
            realized.append(rz)
    if not rets and not excess:
        return {"status": "INSUFFICIENT_DATA", "count": 0}
    wins = [x for x in rets if x > 0]
    losses = [x for x in rets if x < 0]
    avg_win = _safe_mean(wins)
    avg_loss = _safe_mean(losses)
    payoff = round(avg_win / abs(avg_loss), 3) if (avg_win is not None and avg_loss not in (None, 0)) else None
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    pf = round(gross_win / gross_loss, 3) if gross_loss > 0 else None
    total_n = len(rets) if rets else len(excess)
    hit = round(100.0 * len(wins) / len(rets), 1) if rets else None
    ex_hit = round(100.0 * sum(1 for x in excess if x > 0) / len(excess), 1) if excess else None
    return {
        "status": "OK",
        "count": total_n,
        "wins": len(wins),
        "losses": len(losses),
        "hit_rate_pct": hit,
        "excess_hit_rate_pct": ex_hit,
        "avg_win_pct": round(avg_win, 2) if avg_win is not None else None,
        "avg_loss_pct": round(avg_loss, 2) if avg_loss is not None else None,
        "payoff_ratio": payoff,
        "profit_factor": pf,
        "expectancy_pct": _safe_mean(rets) if rets else None,
        "expectancy_excess_pct": _safe_mean(excess) if excess else None,
        "avg_mae_pct": round(statistics.mean(maes), 2) if maes else None,
        "avg_mfe_pct": round(statistics.mean(mfes), 2) if mfes else None,
        "worst_mae_pct": round(min(maes), 2) if maes else None,
        "best_mfe_pct": round(max(mfes), 2) if mfes else None,
        "planned_rr_avg": round(statistics.mean(planned), 2) if planned else None,
        "realized_rr_avg": round(statistics.mean(realized), 2) if realized else None,
        "mfe_mae_count": len(mfes),
    }


def _series_metrics(points: list[tuple[str, float]], periods_per_year: float, rf_pct: float) -> dict[str, Any]:
    pts = sorted(
        [(str(d)[:10], _finite(v)) for d, v in points if _finite(v) is not None and float(v) > 0],
        key=lambda x: x[0],
    )
    # dedupe same date keeping last
    dedup: dict[str, float] = {}
    for d, v in pts:
        dedup[d] = float(v)  # type: ignore[arg-type]
    dates = sorted(dedup)
    nav = [dedup[d] for d in dates]
    if len(nav) < 2:
        return {"status": "INSUFFICIENT_DATA"}
    rets = [nav[i] / nav[i - 1] - 1.0 for i in range(1, len(nav)) if nav[i - 1] > 0]
    if not rets:
        return {"status": "INSUFFICIENT_DATA"}
    try:
        d0 = __import__("datetime").date.fromisoformat(dates[0])
        d1 = __import__("datetime").date.fromisoformat(dates[-1])
        years = max((d1 - d0).days / 365.25, 1.0 / max(periods_per_year, 1.0))
    except ValueError:
        years = max(len(rets) / max(periods_per_year, 1.0), 1.0 / max(periods_per_year, 1.0))
    growth = nav[-1] / nav[0]
    try:
        cagr = (growth ** (1.0 / years) - 1.0) * 100.0
    except (OverflowError, ValueError, ZeroDivisionError):
        cagr = None
    peak = nav[0]
    max_dd = 0.0
    for v in nav:
        peak = max(peak, v)
        if peak > 0:
            max_dd = max(max_dd, ((peak - v) / peak) * 100.0)
    rf_period = (rf_pct / 100.0) / max(periods_per_year, 1.0)
    excess_rets = [r - rf_period for r in rets]
    mean_ex = statistics.mean(excess_rets)
    vol = statistics.stdev(rets) if len(rets) >= 2 else None
    ann_vol = vol * math.sqrt(periods_per_year) if vol is not None else None
    sharpe = (mean_ex * periods_per_year) / (vol * math.sqrt(periods_per_year)) if vol and vol > 0 else None
    downside = [min(r - rf_period, 0.0) for r in rets]
    dd_dev = math.sqrt(sum(x * x for x in downside) / len(downside))
    sortino = (mean_ex * periods_per_year) / (dd_dev * math.sqrt(periods_per_year)) if dd_dev > 0 else None
    calmar = (cagr / max_dd) if (cagr is not None and max_dd > 0) else None
    # month-end returns
    month_end: dict[str, float] = {}
    for d, v in zip(dates, nav):
        month_end[d[:7]] = v
    months = sorted(month_end)
    monthly_rets: list[float] = []
    for i, m in enumerate(months):
        prev = nav[0] if i == 0 else month_end[months[i - 1]]
        if prev > 0:
            monthly_rets.append((month_end[m] / prev - 1.0) * 100.0)
    return {
        "status": "OK",
        "cagr_pct": round(cagr, 2) if cagr is not None else None,
        "annual_volatility_pct": round(ann_vol * 100.0, 2) if ann_vol is not None else None,
        "sharpe_ratio": round(sharpe, 2) if sharpe is not None else None,
        "sortino_ratio": round(sortino, 2) if sortino is not None else None,
        "calmar_ratio": round(calmar, 2) if calmar is not None else None,
        "max_drawdown_pct": round(max_dd, 2),
        "worst_month_pct": round(min(monthly_rets), 2) if monthly_rets else None,
        "best_month_pct": round(max(monthly_rets), 2) if monthly_rets else None,
        "positive_months_pct": round(100.0 * sum(1 for x in monthly_rets if x > 0) / len(monthly_rets), 1) if monthly_rets else None,
        "periods": len(rets),
        "years": round(years, 3),
    }


def compute_portfolio_metrics(
    nav_points: list[tuple[str, float]],
    *,
    benchmark_points: list[tuple[str, float]] | None = None,
    periods_per_year: float = 252.0,
    risk_free_rate_pct: float = 6.5,
) -> dict[str, Any]:
    """CAGR, Sharpe, Sortino, Calmar, max DD, worst month + benchmark comparison."""
    strat = _series_metrics(nav_points, periods_per_year, risk_free_rate_pct)
    out = dict(strat)
    out["benchmark_is_tri"] = False
    out["benchmark_tri_basis"] = "NIFTY500_price_index_or_input"
    if strat.get("status") != "OK":
        out["status"] = "INSUFFICIENT_DATA"
        return out
    bm = _series_metrics(benchmark_points or [], periods_per_year, risk_free_rate_pct) if benchmark_points else {"status": "INSUFFICIENT_DATA"}
    if bm.get("status") == "OK":
        out["benchmark"] = bm
        out["benchmark_cagr_pct"] = bm["cagr_pct"]
        out["excess_cagr_pct"] = round((strat["cagr_pct"] or 0.0) - (bm["cagr_pct"] or 0.0), 2)
    else:
        out["benchmark"] = None
        out["benchmark_cagr_pct"] = None
        out["excess_cagr_pct"] = None
    return out


def compute_calibration(
    pairs: list[tuple[float, int]] | list[dict[str, Any]],
    *,
    min_n: int = 20,
) -> dict[str, Any]:
    """Conviction-score calibration: Brier, skill, reliability bins, ECE/MCE."""
    clean: list[tuple[float, int]] = []
    for p in pairs or []:
        if isinstance(p, dict):
            sc = _finite(p.get("conviction_score"))
            ex = _finite(p.get("excess_ret_pct"))
            if ex is None:
                ex = _finite(p.get("excess_return_pct"))
            if sc is None or ex is None:
                continue
            clean.append((max(0.0, min(1.0, sc / 10.0)), 1 if ex > 0 else 0))
        elif isinstance(p, (tuple, list)) and len(p) == 2:
            sc = _finite(p[0])
            y = p[1]
            if sc is None or y is None:
                continue
            prob = sc / 10.0 if sc > 1.0 else sc
            clean.append((max(0.0, min(1.0, prob)), 1 if int(y) else 0))
    n = len(clean)
    if n < max(1, int(min_n)):
        return {"status": "INSUFFICIENT_DATA", "n": n, "min_n": int(min_n), "brier": None, "ece": None}
    brier = statistics.mean((p - y) ** 2 for p, y in clean)
    base_p = statistics.mean(y for _, y in clean)
    baseline = base_p * (1.0 - base_p)
    skill = 1.0 - brier / baseline if baseline > 0 else None
    edges = [0.0, 0.2, 0.4, 0.6, 0.8, 1.0]
    reliability: list[dict[str, Any]] = []
    ece = 0.0
    mce = 0.0
    for i in range(len(edges) - 1):
        lo, hi = edges[i], edges[i + 1]
        bucket = [(p, y) for p, y in clean if (lo < p <= hi) or (i == 0 and p == 0.0)]
        if not bucket:
            continue
        conf = statistics.mean(p for p, _ in bucket)
        acc = statistics.mean(y for _, y in bucket)
        gap = abs(acc - conf)
        weight = len(bucket) / n
        ece += weight * gap
        mce = max(mce, gap)
        reliability.append(
            {
                "bin": f"{int(lo * 100)}-{int(hi * 100)}",
                "n": len(bucket),
                "avg_conviction_p": round(conf, 3),
                "observed_hit_rate": round(acc, 3),
                "gap": round(gap, 3),
            }
        )
    return {
        "status": "OK",
        "n": n,
        "brier": round(brier, 4),
        "brier_baseline": round(baseline, 4),
        "brier_skill_score": round(skill, 4) if skill is not None else None,
        "ece": round(ece, 4),
        "mce": round(mce, 4),
        "reliability": reliability,
    }


def compute_downgrade_calibration(rows: list[dict[str, Any]], *, min_n: int = 1) -> dict[str, Any]:
    """Measure whether verifier/red-flag downgrades actually avoided underperformance."""
    valid: list[dict[str, Any]] = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        ex = _finite(r.get("excess_ret_pct"))
        if ex is None:
            ex = _finite(r.get("excess_return_pct"))
        if ex is None:
            continue
        rr = dict(r)
        rr["_ex"] = ex
        valid.append(rr)
    if not valid:
        return {"status": "INSUFFICIENT_DATA", "n": 0}
    base_under = round(100.0 * sum(1 for r in valid if r["_ex"] <= 0) / len(valid), 1)
    downgraded = [
        r for r in valid
        if bool(r.get("verifier_downgraded")) or bool(r.get("action_downgraded"))
    ]
    kept = [r for r in valid if r not in downgraded]
    def _block(rs: list[dict[str, Any]]) -> dict[str, Any]:
        n = len(rs)
        if n == 0:
            return {"n": 0, "avoided_pct": None, "mean_excess_pct": None}
        avoided = 100.0 * sum(1 for r in rs if r["_ex"] <= 0) / n
        return {
            "n": n,
            "avoided_pct": round(avoided, 1),
            "missed_pct": round(100.0 - avoided, 1),
            "mean_excess_pct": round(statistics.mean(r["_ex"] for r in rs), 2),
        }
    dg = _block(downgraded)
    dg["lift_pp"] = round(dg["avoided_pct"] - base_under, 1) if dg["avoided_pct"] is not None else None
    by_reason: dict[str, list[float]] = defaultdict(list)
    for r in downgraded:
        reasons = r.get("gate_reasons")
        if isinstance(reasons, str):
            try:
                reasons = json.loads(reasons)
            except Exception:
                reasons = [reasons]
        if not isinstance(reasons, (list, tuple)):
            reasons = []
        for reason in set(str(x) for x in reasons if str(x).strip()):
            by_reason[reason].append(r["_ex"])
    reason_rows = []
    for reason, vals in sorted(by_reason.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        precision = 100.0 * sum(1 for v in vals if v <= 0) / len(vals)
        reason_rows.append(
            {
                "reason": reason,
                "n": len(vals),
                "precision_pct": round(precision, 1),
                "mean_excess_pct": round(statistics.mean(vals), 2),
                "low_sample": len(vals) < max(5, int(min_n)),
            }
        )
    return {
        "status": "OK" if len(valid) >= max(1, int(min_n)) else "LOW_SAMPLE",
        "n": len(valid),
        "base_underperform_pct": base_under,
        "downgraded": dg,
        "kept": _block(kept),
        "by_gate_reason": reason_rows,
    }


def _cohort_of(r: dict[str, Any]) -> str:
    dec = str(r.get("user_decision") or "").strip().lower()
    if dec == "approved":
        return "approved"
    if dec == "declined":
        return "declined"
    action = str(r.get("action") or "").strip().upper()
    if action in ("SKIP", "NO_ACTION", "PASS"):
        return "skipped"
    if action in ("TRACK_WAIT_FOR_ENTRY", "VERIFY_GAP"):
        return "wait"
    if action == "ALERT_ONLY":
        return "alert"
    return "pending"


def compute_cohort_stats(rows: list[dict[str, Any]], *, min_n: int = 5) -> dict[str, Any]:
    """Compare approved vs declined vs skipped vs wait cohorts (observational)."""
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        ex = _finite(r.get("excess_ret_pct"))
        if ex is None:
            ex = _finite(r.get("excess_return_pct"))
        if ex is None:
            continue
        rr = dict(r)
        rr["_ex"] = ex
        groups[_cohort_of(r)].append(rr)
    cohorts: dict[str, dict[str, Any]] = {}
    for name in ("approved", "declined", "skipped", "wait", "alert", "pending"):
        rs = groups.get(name, [])
        if not rs:
            cohorts[name] = {"n": 0, "status": "NO_DATA"}
            continue
        stats = compute_trade_stats(
            [
                {
                    "stock_ret_pct": _finite(x.get("stock_ret_pct")),
                    "excess_ret_pct": x["_ex"],
                    "mae_pct": x.get("mae_pct"),
                    "mfe_pct": x.get("mfe_pct"),
                }
                for x in rs
            ]
        )
        cohorts[name] = {
            "n": len(rs),
            "status": "OK" if len(rs) >= int(min_n) else "LOW_SAMPLE",
            "mean_stock_ret_pct": stats.get("expectancy_pct"),
            "mean_excess_pct": stats.get("expectancy_excess_pct"),
            "hit_rate_pct": stats.get("hit_rate_pct"),
            "avg_win_pct": stats.get("avg_win_pct"),
            "avg_loss_pct": stats.get("avg_loss_pct"),
            "expectancy_pct": stats.get("expectancy_pct"),
        }
    approved = cohorts["approved"]
    other_n = cohorts["declined"].get("n", 0) + cohorts["skipped"].get("n", 0)
    lift = None
    if approved.get("n", 0) >= int(min_n) and other_n >= int(min_n):
        other_vals = [x["_ex"] for x in groups.get("declined", []) + groups.get("skipped", [])]
        lift = round(float(approved["mean_excess_pct"]) - statistics.mean(other_vals), 2)
    return {
        "cohorts": cohorts,
        "selection_lift_vs_declined_skipped_pct": lift,
        "selection_status": "OK" if lift is not None else "INSUFFICIENT_COHORT_DATA",
        "disclaimer": "Observational cohort returns; selection bias, timing, and small sample can mislead — not causal proof.",
    }


def _load_review_rows(reviews_path: Path) -> tuple[list[dict[str, Any]], list[str]]:
    if not reviews_path.is_file():
        return [], []
    try:
        raw = json.loads(reviews_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return [], [f"{reviews_path.name}: invalid JSON ({type(exc).__name__})"]
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, dict):
        items = raw.get("reviews") if raw.get("reviews") is not None else raw.get("items", [])
    else:
        return [], [f"{reviews_path.name}: expected JSON list or object"]
    if not isinstance(items, list):
        return [], [f"{reviews_path.name}: reviews must be a list"]
    return [dict(r) for r in items if isinstance(r, dict)], []


def _norm_review_row(r: dict[str, Any]) -> dict[str, Any]:
    out = dict(r)
    if out.get("excess_ret_pct") is None and out.get("excess_return_pct") is not None:
        out["excess_ret_pct"] = out["excess_return_pct"]
    if out.get("excess_return_pct") is None and out.get("excess_ret_pct") is not None:
        out["excess_return_pct"] = out["excess_ret_pct"]
    return out


def _valid_matured(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for r in rows:
        rr = _norm_review_row(r)
        if _finite(rr.get("excess_ret_pct")) is not None or _finite(rr.get("stock_ret_pct")) is not None:
            out.append(rr)
    return out


def compute_forward_validation_gate(
    reviews_path: Path | str | None = None,
    *,
    rows: list[dict[str, Any]] | None = None,
    min_matured_30d: int = MIN_MATURED_FOR_EDGE,
) -> dict[str, Any]:
    """Paper-only gate until >=30 distinct matured 30d actionable reviews exist."""
    errors: list[str] = []
    if rows is None:
        fp = Path(reviews_path) if reviews_path is not None else DEFAULT_REVIEWS_PATH
        rows, errors = _load_review_rows(fp)
        present = fp.is_file()
    else:
        present = True
    seen: set[tuple[str, str]] = set()
    matured_all = 0
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        if int(_finite(r.get("horizon_days")) or 0) != 30:
            continue
        ex = _finite(r.get("excess_ret_pct"))
        if ex is None:
            ex = _finite(r.get("excess_return_pct"))
        if ex is None:
            continue
        matured_all += 1
        action = str(r.get("action") or "").strip().upper()
        if action not in ACTIONABLE_ACTIONS:
            continue
        run_d = _parse_date(r.get("run_date"))
        tk = str(r.get("ticker") or "").strip().upper()
        if run_d and tk:
            seen.add((run_d, tk))
    matured_30d = len(seen)
    min_req = max(1, int(min_matured_30d))
    paper_only = matured_30d < min_req
    return {
        "status": "PAPER_ONLY" if paper_only else "LIVE_ALLOWED",
        "paper_only": paper_only,
        "matured_30d_actionable": matured_30d,
        "matured_30d_all": matured_all,
        "min_matured_30d": min_req,
        "progress_pct": round(min(100.0, 100.0 * matured_30d / min_req), 1),
        "reviews_file_present": present,
        "errors": errors,
        "note": "Live watchlist mutation requires explicit human approval AND >= min matured 30d actionable reviews; otherwise executor forces dry-run."
        if paper_only
        else "Forward validation threshold met; explicit human approval still required for any live action.",
    }


def compute_validation_scorecard(
    *,
    rows: list[dict[str, Any]] | None = None,
    reviews_path: Path | str | None = None,
    journal_db: Path | str | None = None,
    min_matured: int = MIN_MATURED_FOR_EDGE,
) -> dict[str, Any]:
    """Assemble validated scorecard with honest maturity gating."""
    errors: list[str] = []
    if rows is None:
        fp = Path(reviews_path) if reviews_path is not None else DEFAULT_REVIEWS_PATH
        loaded, errs = _load_review_rows(fp)
        errors.extend(errs)
        rows = loaded
    all_matured = _valid_matured([r for r in (rows or []) if isinstance(r, dict)])
    n = len(all_matured)
    status = "READY" if n >= max(1, int(min_matured)) else "INSUFFICIENT_MATURED_DATA"
    gate = compute_forward_validation_gate(rows=all_matured, min_matured_30d=min_matured)
    horizons = sorted({int(_finite(r.get("horizon_days")) or 0) for r in all_matured if _finite(r.get("horizon_days")) is not None})
    by_horizon: dict[str, Any] = {}
    for h in horizons:
        sub = [r for r in all_matured if int(_finite(r.get("horizon_days")) or 0) == h]
        by_horizon[str(h)] = {
            "trade_stats": compute_trade_stats(sub),
            "cohorts": compute_cohort_stats(sub, min_n=5),
            "calibration": compute_calibration(sub, min_n=min(20, max(2, len(sub)))),
        }
    # Forward equal-weight cohort proxy series (grouped by horizon+run_date)
    groups: dict[tuple[int, str], list[dict[str, Any]]] = defaultdict(list)
    for r in all_matured:
        h = int(_finite(r.get("horizon_days")) or 0)
        d = _parse_date(r.get("run_date"))
        if d:
            groups[(h, d)].append(r)
    strat_nav = 100.0
    bench_nav = 100.0
    strat_pts: list[tuple[str, float]] = []
    bench_pts: list[tuple[str, float]] = []
    cohort_excess_series: list[float] = []
    for (h, d), rs in sorted(groups.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        sr = [_finite(x.get("stock_ret_pct")) for x in rs]
        sr = [x for x in sr if x is not None]
        br = [_finite(x.get("nifty500_ret_pct")) for x in rs]
        if not any(x is not None for x in br):
            br = [_finite(x.get("nifty_ret_pct")) for x in rs]
        br = [x for x in br if x is not None]
        if not sr:
            continue
        mean_sr = statistics.mean(sr)
        strat_nav *= 1.0 + (mean_sr / 100.0)
        strat_pts.append((d, round(strat_nav, 4)))
        if br:
            mean_br = statistics.mean(br)
            bench_nav *= 1.0 + (mean_br / 100.0)
            bench_pts.append((d, round(bench_nav, 4)))
            cohort_excess_series.append(mean_sr - mean_br)
        else:
            cohort_excess_series.append(mean_sr)
    portfolio = compute_portfolio_metrics(strat_pts, benchmark_points=bench_pts)
    portfolio["method"] = "grouped_horizon_equal_weight_proxy"
    portfolio["note"] = "Provisional cohort-compounded series across review run dates; not daily portfolio NAV. Benchmark is NIFTY 500 price index/proxy, not official TRI."
    dsr_summary = deflated_sharpe_ratio(
        cohort_excess_series,
        num_trials=1,
        benchmark_sr=0.0,
        annualization=12.0,
        min_obs=20,
    )
    pool_calibration: dict[str, Any] = {"status": "NO_DATA", "errors": []}
    try:
        from tl_tools.core.pool_calibration import compute_pool_calibration_scorecard

        pool_calibration = compute_pool_calibration_scorecard(
            db_path=journal_db, ensure_schema=False,
        )
        if pool_calibration.get("errors"):
            errors.extend(str(e) for e in pool_calibration["errors"])
    except Exception as exc:
        pool_calibration = {"status": "NO_DATA", "errors": [f"pool_calibration: {type(exc).__name__}: {exc}"]}
    return {
        "status": status,
        "generated_at": __import__("datetime").datetime.now().isoformat(timespec="seconds"),
        "maturity": {
            "status": status,
            "matured_reviews_count": n,
            "min_required_for_edge": max(1, int(min_matured)),
            "progress_pct": round(min(100.0, 100.0 * n / max(1, int(min_matured))), 1),
            "paper_mode": bool(gate["paper_only"]),
            "horizons_present": horizons,
        },
        "forward_gate": gate,
        "trade_stats": compute_trade_stats(all_matured),
        "portfolio": portfolio,
        "deflated_sharpe": dsr_summary,
        "calibration": compute_calibration(all_matured, min_n=min(20, max(2, n))) if n else {"status": "INSUFFICIENT_DATA", "n": 0},
        "downgrade_calibration": compute_downgrade_calibration(all_matured),
        "cohorts": compute_cohort_stats(all_matured, min_n=5),
        "by_horizon": by_horizon,
        "journal_db": str(journal_db) if journal_db is not None else str(config.DATA_DIR / "journal.db"),
        "pool_calibration": pool_calibration,
        "errors": errors,
    }


# ---------------------------------------------------------------------------
# Institutional validation primitives (Lopez de Prado, zero external deps)
# ---------------------------------------------------------------------------

_EULER_GAMMA = 0.5772156649015329


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_ppf(p: float) -> float:
    """Inverse standard normal CDF (Acklam rational approximation, ~1e-9 accuracy)."""
    p = max(1e-12, min(1.0 - 1e-12, float(p)))
    a = (
        -3.969683028665376e01, 2.209460984245205e02, -2.759285104469687e02,
        1.383577518672690e02, -3.066479806614716e01, 2.506628277459239e00,
    )
    b = (
        -5.447609879822406e01, 1.615858368580409e02, -1.556989798598866e02,
        6.680131188771972e01, -1.328068155288572e01,
    )
    c = (
        -7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e00,
        -2.549732539343734e00, 4.374664141464968e00, 2.938163982698783e00,
    )
    d = (
        7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e00,
        3.754408661907416e00,
    )
    p_low = 0.02425
    p_high = 1.0 - p_low
    if p < p_low:
        q = math.sqrt(-2.0 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
        )
    if p <= p_high:
        q = p - 0.5
        r = q * q
        return (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q / (
            ((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1.0
        )
    q = math.sqrt(-2.0 * math.log(1.0 - p))
    return -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
        (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
    )


def deflated_sharpe_ratio(
    returns: list[float],
    *,
    num_trials: int = 1,
    benchmark_sr: float = 0.0,
    annualization: float = 252.0,
    sr_trials_std: float | None = None,
    min_obs: int = 20,
) -> dict[str, Any]:
    """Compute Probabilistic & Deflated Sharpe Ratio (Bailey & Lopez de Prado, 2014).

    Adjusts observed Sharpe for skewness, excess kurtosis, sample length, and
    multiple-testing selection bias across ``num_trials`` strategy variants.
    """
    clean = [float(x) for x in (returns or []) if _finite(x) is not None]
    n = len(clean)
    trials = max(1, int(num_trials))
    ann = max(1.0, float(annualization))
    if n < max(5, int(min_obs)):
        return {
            "status": "INSUFFICIENT_DATA",
            "n_obs": n,
            "min_obs": int(min_obs),
            "num_trials": trials,
            "dsr": None,
            "psr": None,
            "sharpe_annualized": None,
            "sr_star_annualized": None,
            "is_significant_95": False,
        }
    mu = statistics.mean(clean)
    sd = statistics.stdev(clean)
    if sd <= 1e-12:
        return {
            "status": "DEGENERATE_ZERO_VOL",
            "n_obs": n,
            "min_obs": int(min_obs),
            "num_trials": trials,
            "dsr": None,
            "psr": None,
            "sharpe_annualized": None,
            "sr_star_annualized": None,
            "is_significant_95": False,
        }
    sr_per_period = mu / sd
    sr_ann = sr_per_period * math.sqrt(ann)
    centered = [(x - mu) / sd for x in clean]
    skew = sum(z ** 3 for z in centered) / n
    raw_kurt = sum(z ** 4 for z in centered) / n
    excess_kurt = raw_kurt - 3.0

    denom_var = 1.0 - skew * sr_per_period + ((raw_kurt - 1.0) / 4.0) * (sr_per_period ** 2)
    denom = math.sqrt(max(1e-9, denom_var))
    sqrt_nm1 = math.sqrt(n - 1)

    bench_per_period = float(benchmark_sr) / math.sqrt(ann)
    psr = _norm_cdf(((sr_per_period - bench_per_period) * sqrt_nm1) / denom)

    if trials > 1:
        sig_sr = float(sr_trials_std) / math.sqrt(ann) if (sr_trials_std is not None and sr_trials_std > 0) else (1.0 / sqrt_nm1)
        z1 = _norm_ppf(1.0 - 1.0 / trials)
        z2 = _norm_ppf(1.0 - 1.0 / (trials * math.e))
        expected_max_sr = bench_per_period + sig_sr * ((1.0 - _EULER_GAMMA) * z1 + _EULER_GAMMA * z2)
    else:
        expected_max_sr = bench_per_period

    dsr = _norm_cdf(((sr_per_period - expected_max_sr) * sqrt_nm1) / denom)
    return {
        "status": "OK",
        "n_obs": n,
        "min_obs": int(min_obs),
        "num_trials": trials,
        "sharpe_per_period": round(sr_per_period, 4),
        "sharpe_annualized": round(sr_ann, 4),
        "sr_star_annualized": round(expected_max_sr * math.sqrt(ann), 4),
        "skew": round(skew, 4),
        "excess_kurtosis": round(excess_kurt, 4),
        "psr": round(psr, 4),
        "dsr": round(dsr, 4),
        "is_significant_95": bool(dsr >= 0.95),
    }


def purged_embargoed_splits(
    dates: list[str],
    *,
    horizon_days: int = 30,
    n_splits: int = 5,
    embargo_pct: float = 0.02,
) -> list[dict[str, Any]]:
    """Build chronological purged + embargoed CV splits preventing label overlap leakage.

    Each returned split dict has ``fold``, ``train_indices``, ``test_indices``,
    ``purged_count``, and ``embargoed_count``.
    """
    parsed: list[tuple[int, _date]] = []
    for idx, raw in enumerate(dates or []):
        s = _parse_date(raw)
        if not s:
            continue
        try:
            parsed.append((idx, _date.fromisoformat(s)))
        except ValueError:
            continue
    parsed.sort(key=lambda pair: (pair[1], pair[0]))
    n = len(parsed)
    k = max(2, int(n_splits))
    if n < k:
        return []
    horizon = max(0, int(horizon_days))
    embargo_n = max(0, math.ceil(n * max(0.0, float(embargo_pct))))
    h_delta = timedelta(days=horizon)

    fold_sizes = [n // k + (1 if i < (n % k) else 0) for i in range(k)]
    splits: list[dict[str, Any]] = []
    start = 0
    for fold_i, f_size in enumerate(fold_sizes):
        end = start + f_size
        test_slice = parsed[start:end]
        test_indices = [p[0] for p in test_slice]
        test_min_d = test_slice[0][1]
        test_max_d = test_slice[-1][1]
        test_window_end = test_max_d + h_delta

        train_indices: list[int] = []
        purged_count = 0
        embargoed_count = 0
        for pos, (orig_idx, d_j) in enumerate(parsed):
            if start <= pos < end:
                continue
            label_end_j = d_j + h_delta
            if d_j <= test_window_end and label_end_j >= test_min_d:
                purged_count += 1
                continue
            if end <= pos < end + embargo_n:
                embargoed_count += 1
                continue
            train_indices.append(orig_idx)
        splits.append(
            {
                "fold": fold_i,
                "train_indices": train_indices,
                "test_indices": test_indices,
                "purged_count": purged_count,
                "embargoed_count": embargoed_count,
                "test_start_date": test_min_d.isoformat(),
                "test_end_date": test_max_d.isoformat(),
            }
        )
        start = end
    return splits


def _col_sharpe(rows: list[list[float]], col: int) -> float:
    vals = [r[col] for r in rows]
    n = len(vals)
    if n < 2:
        return vals[0] if vals else 0.0
    mu = sum(vals) / n
    var = sum((x - mu) ** 2 for x in vals) / (n - 1)
    sd = math.sqrt(max(0.0, var))
    return (mu / sd) if sd > 1e-12 else (mu * 1e6)


def probability_of_backtest_overfitting(
    performance_matrix: list[list[float]],
    *,
    n_groups: int = 8,
) -> dict[str, Any]:
    """Estimate Probability of Backtest Overfitting via CSCV (Bailey et al., 2017).

    ``performance_matrix`` has shape ``(T periods, N strategies)``. Partitions ``T``
    into ``S`` even contiguous groups (default 8, capped at 12 for speed) and measures
    how often the best in-sample strategy ranks below median out-of-sample.
    """
    mat = [
        [float(x) for x in row]
        for row in (performance_matrix or [])
        if isinstance(row, (list, tuple)) and row
    ]
    if not mat:
        return {"status": "INSUFFICIENT_DATA", "pbo": None, "n_periods": 0, "n_strategies": 0}
    n_strat = len(mat[0])
    if n_strat < 2 or any(len(r) != n_strat for r in mat):
        return {
            "status": "INVALID_MATRIX",
            "pbo": None,
            "n_periods": len(mat),
            "n_strategies": n_strat,
        }
    if any(_finite(x) is None for r in mat for x in r):
        return {
            "status": "INVALID_MATRIX",
            "pbo": None,
            "n_periods": len(mat),
            "n_strategies": n_strat,
        }
    s = max(4, min(12, int(n_groups)))
    if s % 2 == 1:
        s -= 1
    if len(mat) < 2 * s:
        return {
            "status": "INSUFFICIENT_DATA",
            "pbo": None,
            "n_periods": len(mat),
            "n_strategies": n_strat,
            "min_periods": 2 * s,
        }
    usable = (len(mat) // s) * s
    trimmed = mat[len(mat) - usable :]
    block_sz = usable // s
    blocks = [trimmed[i * block_sz : (i + 1) * block_sz] for i in range(s)]

    all_idx = set(range(s))
    logits: list[float] = []
    underperform_count = 0
    for is_combo in itertools.combinations(range(s), s // 2):
        oos_combo = sorted(all_idx - set(is_combo))
        is_rows = [r for g in is_combo for r in blocks[g]]
        oos_rows = [r for g in oos_combo for r in blocks[g]]
        is_scores = [_col_sharpe(is_rows, j) for j in range(n_strat)]
        oos_scores = [_col_sharpe(oos_rows, j) for j in range(n_strat)]
        best_j = max(range(n_strat), key=lambda j: is_scores[j])
        target_oos = oos_scores[best_j]
        less = sum(1 for v in oos_scores if v < target_oos)
        equal = sum(1 for v in oos_scores if v == target_oos)
        rank = less + 0.5 * (equal + 1.0)
        omega = max(1e-6, min(1.0 - 1e-6, rank / (n_strat + 1.0)))
        lam = math.log(omega / (1.0 - omega))
        logits.append(lam)
        if lam <= 0.0:
            underperform_count += 1
    n_splits = len(logits)
    pbo = underperform_count / n_splits if n_splits else 0.0
    return {
        "status": "OK",
        "pbo": round(pbo, 4),
        "is_overfit_risk": bool(pbo >= 0.5),
        "logits_median": round(statistics.median(logits), 4) if logits else None,
        "n_splits": n_splits,
        "n_groups": s,
        "n_strategies": n_strat,
        "n_periods": usable,
    }
