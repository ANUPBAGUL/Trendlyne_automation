"""Live NIFTY 500 benchmark helper with explicit TRI-proxy honesty.

Upstox V3 historical candles provide the NIFTY 500 **price index** (read-only).
Official NIFTY 500 TRI (total return) is not freely available from Upstox EOD
candles, so we add an explicit dividend-yield proxy and label `is_tri=False`.
If no live/cached candles exist, callers must show the static-fallback warning.
"""

from __future__ import annotations

import json
import math
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import config

DEFAULT_BENCHMARK_CACHE = config.DATA_DIR / "nifty500_benchmark.json"
DEFAULT_BENCHMARK_CAGR_PCT = 13.5
DEFAULT_DIVIDEND_YIELD_PCT = 1.1
CACHE_TTL_HOURS = 24.0
NIFTY500_PROXY_WARNING = (
    "NIFTY 500 price-index proxy from cached Upstox daily candles "
    "(price only, no dividend add-back for point-to-point returns; not official TRI)."
)


def _parse_date(raw: Any) -> datetime | None:
    s = str(raw or "").strip()[:10]
    if not s:
        return None
    try:
        return datetime.strptime(s, "%Y-%m-%d")
    except ValueError:
        return None


def _close_for_date(candles: list[dict[str, Any]], target: str, *, on_or_before: bool) -> float | None:
    target_dt = _parse_date(target)
    if target_dt is None:
        return None
    candidates: list[tuple[datetime, float]] = []
    for c in candles:
        if not isinstance(c, dict):
            continue
        dt = _parse_date(c.get("date"))
        try:
            close = float(c.get("close"))
        except (TypeError, ValueError):
            continue
        if dt is None or not math.isfinite(close) or close <= 0:
            continue
        candidates.append((dt, close))
    if not candidates:
        return None
    candidates.sort(key=lambda x: x[0])
    if on_or_before:
        prior = [c for c in candidates if c[0] <= target_dt]
        if prior:
            return prior[-1][1]
        return None
    after = [c for c in candidates if c[0] >= target_dt]
    if after:
        return after[0][1]
    return None


def compute_benchmark_cagr(candles: list[dict[str, Any]], start_date: str, end_date: str) -> float | None:
    """Annualized price return of an index between two dates (None if insufficient)."""
    if not candles:
        return None
    start_dt = _parse_date(start_date)
    end_dt = _parse_date(end_date)
    if start_dt is None or end_dt is None or end_dt <= start_dt:
        return None
    valid_dates = sorted(d for d in (_parse_date(c.get("date")) for c in candles if isinstance(c, dict)) if d is not None)
    if not valid_dates:
        return None
    # Live index history must actually cover the requested window; no silent truncation.
    if start_dt < valid_dates[0] - __import__("datetime").timedelta(days=7):
        return None
    if end_dt > valid_dates[-1] + __import__("datetime").timedelta(days=14):
        return None
    start_px = _close_for_date(candles, start_date, on_or_before=True)
    end_px = _close_for_date(candles, end_date, on_or_before=True)
    if not start_px or not end_px or start_px <= 0:
        return None
    years = (end_dt - start_dt).days / 365.25
    if years <= 0:
        return None
    try:
        cagr = ((end_px / start_px) ** (1.0 / years) - 1.0) * 100.0
    except (OverflowError, ValueError, ZeroDivisionError):
        return None
    if not math.isfinite(cagr):
        return None
    return round(cagr, 2)


def resolve_nifty500_benchmark(
    candles: list[dict[str, Any]] | None,
    start_date: str,
    end_date: str,
    *,
    dividend_yield_pct: float = DEFAULT_DIVIDEND_YIELD_PCT,
    static_fallback_pct: float = DEFAULT_BENCHMARK_CAGR_PCT,
) -> dict[str, Any]:
    """Resolve live-cached NIFTY 500 proxy CAGR with explicit source/tri_basis."""
    price_cagr = compute_benchmark_cagr(candles or [], start_date, end_date)
    if price_cagr is not None:
        total_cagr = round(price_cagr + float(dividend_yield_pct or 0.0), 2)
        return {
            "cagr_pct": total_cagr,
            "price_cagr_pct": price_cagr,
            "dividend_yield_proxy_pct": round(float(dividend_yield_pct or 0.0), 2),
            "is_tri": False,
            "tri_basis": "nifty500_price_index_plus_dividend_yield_proxy",
            "source": "upstox_nifty500_price+dividend_proxy",
            "window_start": start_date,
            "window_end": end_date,
            "warning": (
                "NIFTY 500 price index (Upstox) + 1.1% dividend-yield proxy; not official TRI "
                "and not live-fetched TRI — treat as approximation."
            ),
        }
    coverage_note = "no live NIFTY 500 index candles were available"
    if candles:
        dated = sorted(_parse_date(c.get("date")) for c in candles if isinstance(c, dict) and _parse_date(c.get("date")) is not None)
        if dated:
            coverage_note = (
                f"cached live NIFTY 500 candles cover {dated[0].date()}..{dated[-1].date()}, "
                f"which does not fully cover requested {start_date}..{end_date}"
            )
    return {
        "cagr_pct": round(float(static_fallback_pct), 2),
        "price_cagr_pct": None,
        "dividend_yield_proxy_pct": None,
        "is_tri": False,
        "tri_basis": "static_assumption",
        "source": "static_fallback",
        "window_start": start_date,
        "window_end": end_date,
        "warning": (
            f"Static {float(static_fallback_pct):.1f}% NIFTY 500 TRI assumption used because "
            f"{coverage_note}; replace via benchmark refresh."
        ),
    }


def read_nifty500_proxy_close(
    as_of_date: str | None = None,
    *,
    cache_path: Path | str | None = None,
) -> dict[str, Any]:
    """Read the cached NIFTY 500 price-index close on/before ``as_of_date`` (no network/write)."""
    base = {
        "symbol": "NIFTY500_PROXY",
        "is_tri": False,
        "basis": "upstox_nifty500_price_index_cached",
        "price": None,
        "date": "",
        "source": "unavailable",
        "cache_age_hours": None,
        "stale": False,
        "warning": NIFTY500_PROXY_WARNING,
        "errors": [],
    }
    raw = _read_cache(cache_path)
    if not raw or not isinstance(raw.get("candles"), list):
        base["errors"] = ["BENCHMARK_CACHE_UNAVAILABLE"]
        return base
    candles = [c for c in raw.get("candles") or [] if isinstance(c, dict)]
    parsed: list[tuple[datetime, str, float]] = []
    for c in candles:
        dt = _parse_date(c.get("date"))
        try:
            close = float(c.get("close"))
        except (TypeError, ValueError):
            continue
        if dt is None or not math.isfinite(close) or close <= 0:
            continue
        parsed.append((dt, dt.date().isoformat(), close))
    if not parsed:
        base["errors"] = ["BENCHMARK_CACHE_EMPTY"]
        return base
    parsed.sort(key=lambda x: x[0])
    target_dt = _parse_date(as_of_date) if as_of_date else parsed[-1][0]
    if target_dt is None:
        base["errors"] = ["INVALID_AS_OF_DATE"]
        return base
    prior = [p for p in parsed if p[0] <= target_dt]
    if not prior:
        base["errors"] = ["BENCHMARK_PROXY_CLOSE_UNAVAILABLE"]
        return base
    _, actual_date, close = prior[-1]
    age_h: float | None = None
    fetched_warning = ""
    if raw.get("fetched_at"):
        try:
            fetched = datetime.fromisoformat(str(raw["fetched_at"]).replace("Z", "+00:00"))
            now = datetime.now(fetched.tzinfo) if fetched.tzinfo is not None else datetime.now()
            age_h = (now - fetched).total_seconds() / 3600.0
        except (ValueError, TypeError):
            age_h = None
            fetched_warning = " Cache fetched_at is unparseable; age unknown."
    stale = bool(age_h is not None and age_h > CACHE_TTL_HOURS)
    base.update({
        "price": round(close, 2),
        "date": actual_date,
        "source": "cache",
        "cache_age_hours": round(age_h, 2) if age_h is not None else None,
        "stale": stale,
    })
    if stale:
        base["warning"] = f"{NIFTY500_PROXY_WARNING} Cache is {age_h:.1f}h old (> 24h TTL)."
    if fetched_warning:
        base["warning"] = f"{base['warning']}{fetched_warning}"
    return base


def refresh_nifty500_benchmark(
    *,
    candle_fetcher: Callable[[], tuple[list[dict[str, Any]], str]] | None = None,
    cache_path: Path | str | None = None,
    days: int = 3650,
    cache: Any = None,
) -> dict[str, Any]:
    """Fetch read-only NIFTY 500 daily candles and persist a compact cache."""
    fp = Path(cache_path) if cache_path is not None else DEFAULT_BENCHMARK_CACHE
    if candle_fetcher is None:
        from tl_tools.approved import upstox_data

        def candle_fetcher():
            return upstox_data.fetch_daily_candles(upstox_data.NIFTY500_KEY, days=days, cache=cache)

    try:
        res = candle_fetcher()
        if isinstance(res, tuple) and len(res) == 2:
            candles, status = res
        else:
            candles, status = res, "ok"
    except Exception as exc:
        candles, status = [], f"error:{type(exc).__name__}"
    candles = [c for c in (candles or []) if isinstance(c, dict) and c.get("date") and c.get("close") is not None]
    payload = {
        "fetched_at": datetime.now().isoformat(timespec="seconds"),
        "status": status if candles else (status if status != "ok" else "empty"),
        "source": "upstox_v3_historical_candle",
        "instrument_key": "NSE_INDEX|Nifty 500",
        "candles": candles,
    }
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return payload


def _read_cache(cache_path: Path | str | None) -> dict[str, Any] | None:
    fp = Path(cache_path) if cache_path is not None else DEFAULT_BENCHMARK_CACHE
    if not fp.is_file():
        return None
    try:
        raw = json.loads(fp.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(raw, dict) or not isinstance(raw.get("candles"), list):
        return None
    return raw


def get_nifty500_benchmark(
    start_date: str,
    end_date: str,
    *,
    candle_fetcher: Callable[[], tuple[list[dict[str, Any]], str]] | None = None,
    cache_path: Path | str | None = None,
    allow_network: bool = False,
    dividend_yield_pct: float = DEFAULT_DIVIDEND_YIELD_PCT,
    static_fallback_pct: float = DEFAULT_BENCHMARK_CAGR_PCT,
) -> dict[str, Any]:
    """Resolve benchmark using cache by default; only fetches when allowed/injected."""
    fp = Path(cache_path) if cache_path is not None else DEFAULT_BENCHMARK_CACHE
    raw = _read_cache(fp)
    age_h: float | None = None
    if raw and raw.get("fetched_at"):
        try:
            fetched = datetime.fromisoformat(str(raw["fetched_at"]).replace("Z", "+00:00"))
            now = datetime.now(fetched.tzinfo) if fetched.tzinfo is not None else datetime.now()
            age_h = (now - fetched).total_seconds() / 3600.0
        except (ValueError, TypeError):
            age_h = None

    needs_refresh = (raw is None) or (age_h is not None and age_h > CACHE_TTL_HOURS)
    if candle_fetcher is not None or (allow_network and needs_refresh):
        refreshed = refresh_nifty500_benchmark(candle_fetcher=candle_fetcher, cache_path=fp)
        if refreshed.get("candles"):
            raw = refreshed
            age_h = 0.0

    if raw and raw.get("candles"):
        resolved = resolve_nifty500_benchmark(
            raw.get("candles"),
            start_date,
            end_date,
            dividend_yield_pct=dividend_yield_pct,
            static_fallback_pct=static_fallback_pct,
        )
        resolved["cache_age_hours"] = round(age_h, 2) if age_h is not None else None
        resolved["fetched_at"] = raw.get("fetched_at")
        if age_h is not None and age_h > CACHE_TTL_HOURS:
            resolved["warning"] = f"{resolved['warning']} Cache is {age_h:.1f}h old (> {CACHE_TTL_HOURS:.0f}h TTL)."
        return resolved

    return resolve_nifty500_benchmark(
        [],
        start_date,
        end_date,
        dividend_yield_pct=dividend_yield_pct,
        static_fallback_pct=static_fallback_pct,
    )
