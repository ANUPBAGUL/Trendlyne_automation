"""Fast-loop discovery calibration: candidate outcomes, lens expectancy & axis rank IC.

Pure deterministic functions + read-only-safe SQLite store in data/journal.db.
No LLM, no Trendlyne pages, no network. Frozen lens/axis snapshots are copied
from candidate_evidence at call time; historical rows never recompute axes.
"""

from __future__ import annotations

import hashlib
import json
import math
import statistics
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import config
from tl_tools.core import validation
from tl_tools.core.db import open_db, open_db_ro

DEFAULT_JOURNAL_DB = config.DATA_DIR / "journal.db"


def _num(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _r2(val: float | None) -> float | None:
    return round(float(val), 2) if val is not None and math.isfinite(float(val)) else None


def _json_bounded(obj: Any, limit: int) -> str:
    try:
        raw = json.dumps(obj, ensure_ascii=False)
    except Exception:
        raw = "{}"
    if len(raw) <= limit:
        return raw
    preview = raw[: max(0, limit - 40)]
    return json.dumps({"truncated": True, "preview": preview}, ensure_ascii=False)[:limit]


def _cfg_int(name: str, default: int) -> int:
    raw = getattr(config, name, default)
    if isinstance(raw, bool):
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def _parse_day(raw: Any) -> date | None:
    s = str(raw or "").strip()[:10]
    if not s:
        return None
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def _axis_scores(raw_axes: Any) -> dict[str, float]:
    out: dict[str, float] = {}
    if not isinstance(raw_axes, dict):
        return out
    for k, v in raw_axes.items():
        val = None
        if isinstance(v, dict):
            val = _num(v.get("score"))
        else:
            val = _num(v)
        if val is not None:
            out[str(k)] = val
    return out


def _axis_list() -> tuple[str, ...]:
    try:
        from tl_tools.core.evidence_scorecard import AXES

        return tuple(AXES)
    except Exception:
        return ("quality", "valuation", "growth", "momentum", "money_flow", "narrative", "risk")


class PoolOutcomeStore:
    """SQLite store for frozen 30d candidate outcomes (additive, idempotent)."""

    def __init__(self, db_path: Path | str | None = None, *, ensure_schema: bool = True) -> None:
        self.db_path = Path(db_path) if db_path is not None else DEFAULT_JOURNAL_DB
        self.last_error: str | None = None
        if ensure_schema:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self._ensure_schema()

    def _connect(self):
        return open_db(self.db_path)

    def _connect_ro(self):
        return open_db_ro(self.db_path)

    def _ensure_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS candidate_outcomes (
                    outcome_id TEXT PRIMARY KEY,
                    scan_id TEXT NOT NULL,
                    scan_date TEXT NOT NULL,
                    ticker TEXT NOT NULL,
                    sector TEXT DEFAULT '',
                    horizon_days INTEGER NOT NULL DEFAULT 30,
                    call_date TEXT NOT NULL,
                    target_date TEXT NOT NULL,
                    entry_date TEXT DEFAULT '',
                    exit_date TEXT DEFAULT '',
                    entry_px REAL,
                    exit_px REAL,
                    stock_ret_pct REAL,
                    benchmark_ret_pct REAL,
                    excess_ret_pct REAL,
                    mae_pct REAL,
                    mfe_pct REAL,
                    mae_basis TEXT DEFAULT '',
                    status TEXT NOT NULL,
                    eligible INTEGER DEFAULT 1,
                    lenses_json TEXT DEFAULT '[]',
                    axes_json TEXT DEFAULT '{}',
                    rank_score REAL,
                    coverage_pct REAL DEFAULT 0.0,
                    evidence_hash TEXT DEFAULT '',
                    context_json TEXT DEFAULT '{}',
                    data_json TEXT DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(scan_id, ticker, horizon_days)
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_cand_out_date ON candidate_outcomes(horizon_days, call_date)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_cand_out_status ON candidate_outcomes(status, horizon_days)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_cand_out_ticker ON candidate_outcomes(ticker, call_date)")
            conn.commit()

    def upsert_outcomes(self, rows: list[dict[str, Any]]) -> dict[str, Any]:
        inserted = updated = preserved = 0
        errors: list[str] = []
        now = datetime.now().isoformat(timespec="seconds")
        with self._connect() as conn:
            for r in rows or []:
                if not isinstance(r, dict) or r.get("status") in (None, "", "NOT_MATURED"):
                    continue
                scan_id = str(r.get("scan_id") or "").strip()
                ticker = str(r.get("ticker") or "").strip().upper()
                try:
                    raw_h = r.get("horizon_days")
                    h = int(config.POOL_OUTCOME_HORIZON_DAYS if raw_h is None else raw_h)
                except (TypeError, ValueError):
                    errors.append(f"invalid_horizon:{ticker or '?'}")
                    continue
                if not scan_id or not ticker or h <= 0 or h > 365:
                    errors.append(f"invalid_row:{scan_id or '?'}:{ticker or '?'}")
                    continue
                status = str(r.get("status") or "OK")
                existing = conn.execute(
                    "SELECT status FROM candidate_outcomes WHERE scan_id=? AND ticker=? AND horizon_days=?",
                    (scan_id, ticker, h),
                ).fetchone()
                if existing is not None and str(existing["status"] or "").upper() == "OK" and status.upper() != "OK":
                    # Never downgrade a previously valid OK outcome to an error/null fetch row.
                    preserved += 1
                    continue
                oid = str(r.get("outcome_id") or hashlib.sha1(f"{scan_id}|{ticker}|{h}".encode()).hexdigest()[:16])
                lenses = r.get("lenses") if isinstance(r.get("lenses"), list) else []
                axes = r.get("axes") if isinstance(r.get("axes"), dict) else {}
                ctx = r.get("context") if isinstance(r.get("context"), dict) else {}
                data = r.get("data") if isinstance(r.get("data"), dict) else {}
                params = (
                    str(r.get("scan_date") or r.get("call_date") or "")[:10],
                    str(r.get("sector") or ""),
                    h,
                    str(r.get("call_date") or r.get("scan_date") or "")[:10],
                    str(r.get("target_date") or "")[:10],
                    str(r.get("entry_date") or "")[:10],
                    str(r.get("exit_date") or "")[:10],
                    _num(r.get("entry_px")),
                    _num(r.get("exit_px")),
                    _num(r.get("stock_ret_pct")),
                    _num(r.get("benchmark_ret_pct")),
                    _num(r.get("excess_ret_pct")),
                    _num(r.get("mae_pct")),
                    _num(r.get("mfe_pct")),
                    str(r.get("mae_basis") or "")[:40],
                    status,
                    1 if r.get("eligible", True) else 0,
                    _json_bounded(lenses, 2000),
                    _json_bounded(axes, 2000),
                    _num(r.get("rank_score")),
                    _num(r.get("coverage_pct")) or 0.0,
                    str(r.get("evidence_hash") or "")[:64],
                    _json_bounded(ctx, 1000),
                    _json_bounded(data, 2000),
                    now,
                )
                conn.execute(
                    """INSERT INTO candidate_outcomes (
                    scan_id, scan_date, sector, horizon_days, call_date, target_date, entry_date, exit_date,
                    entry_px, exit_px, stock_ret_pct, benchmark_ret_pct, excess_ret_pct, mae_pct, mfe_pct,
                    mae_basis, status, eligible, lenses_json, axes_json, rank_score, coverage_pct,
                    evidence_hash, context_json, data_json, updated_at, outcome_id, ticker, created_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(scan_id, ticker, horizon_days) DO UPDATE SET
                    scan_date=excluded.scan_date, sector=excluded.sector, call_date=excluded.call_date,
                    target_date=excluded.target_date, entry_date=excluded.entry_date, exit_date=excluded.exit_date,
                    entry_px=excluded.entry_px, exit_px=excluded.exit_px, stock_ret_pct=excluded.stock_ret_pct,
                    benchmark_ret_pct=excluded.benchmark_ret_pct, excess_ret_pct=excluded.excess_ret_pct,
                    mae_pct=excluded.mae_pct, mfe_pct=excluded.mfe_pct, mae_basis=excluded.mae_basis,
                    status=excluded.status, eligible=excluded.eligible, lenses_json=excluded.lenses_json,
                    axes_json=excluded.axes_json, rank_score=excluded.rank_score, coverage_pct=excluded.coverage_pct,
                    evidence_hash=excluded.evidence_hash, context_json=excluded.context_json,
                    data_json=excluded.data_json, updated_at=excluded.updated_at
                    WHERE candidate_outcomes.status != 'OK' OR excluded.status = 'OK'""",
                    (scan_id,) + params + (oid, ticker, now),
                )
                if existing is None:
                    inserted += 1
                else:
                    updated += 1
            conn.commit()
        return {"inserted": inserted, "updated": updated, "preserved": preserved, "errors": errors}

    def list_outcomes(
        self,
        *,
        horizon_days: int | None = 30,
        status: str | None = "OK",
        since: str | None = None,
        limit: int = 10000,
    ) -> list[dict[str, Any]]:
        self.last_error = None
        if not self.db_path.is_file():
            return []
        try:
            with self._connect_ro() as conn:
                exists = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='candidate_outcomes'"
                ).fetchone()
                if not exists:
                    return []
                clauses: list[str] = []
                params: list[Any] = []
                if horizon_days is not None:
                    clauses.append("horizon_days = ?")
                    params.append(int(horizon_days))
                if status is not None:
                    clauses.append("status = ?")
                    params.append(str(status))
                if since:
                    clauses.append("call_date >= ?")
                    params.append(str(since)[:10])
                where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
                rows = conn.execute(
                    f"SELECT * FROM candidate_outcomes {where} ORDER BY call_date DESC, ticker ASC LIMIT ?",
                    params + [max(1, min(50000, int(limit or 10000)))],
                ).fetchall()
        except Exception as exc:
            self.last_error = f"pool_outcomes_read:{type(exc).__name__}"
            return []
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            for src, dst, default in (
                ("lenses_json", "lenses", []), ("axes_json", "axes", {}),
                ("context_json", "context", {}), ("data_json", "data", {}),
            ):
                try:
                    parsed = json.loads(d.get(src) or ("{}" if isinstance(default, dict) else "[]"))
                    d[dst] = parsed if isinstance(parsed, type(default)) else default
                except Exception:
                    d[dst] = default
            out.append(d)
        return out

    def summary(self, *, horizon_days: int = 30) -> dict[str, Any]:
        rows = self.list_outcomes(horizon_days=horizon_days, status=None)
        by_status: dict[str, int] = {}
        for r in rows:
            st = str(r.get("status") or "UNKNOWN")
            by_status[st] = by_status.get(st, 0) + 1
        return {"total": len(rows), "by_status": by_status}


def _candles_until(candles: list[dict[str, Any]] | None, as_of_day: date) -> list[dict[str, Any]]:
    """Drop any candle dated after the as-of day so backdated reviews never see the future."""
    out: list[dict[str, Any]] = []
    for c in candles or []:
        if not isinstance(c, dict):
            continue
        d = _parse_day(c.get("date"))
        if d is not None and d <= as_of_day:
            out.append(c)
    return out


def compute_candidate_outcomes(
    observations: list[dict[str, Any]],
    *,
    candles_by_ticker: dict[str, list[dict[str, Any]]],
    benchmark_candles: list[dict[str, Any]] | None,
    horizon_days: int = 30,
    as_of: str | datetime | None = None,
) -> list[dict[str, Any]]:
    """Compute 30d forward candidate outcomes from frozen observations + injected candles."""
    h = int(horizon_days or config.POOL_OUTCOME_HORIZON_DAYS)
    as_of_day = _parse_day(as_of if not isinstance(as_of, datetime) else as_of.date().isoformat()) or date.today()
    bench = _candles_until(benchmark_candles, as_of_day)
    bounded_candles = {str(k).strip().upper(): _candles_until(v, as_of_day) for k, v in (candles_by_ticker or {}).items()}
    rows: list[dict[str, Any]] = []

    def _bench_ret(call_date: str, target_date: str) -> float | None:
        be = validation.close_on_or_after(bench, call_date, max_gap_days=7)
        bx = validation.close_on_or_after(bench, target_date, max_gap_days=7)
        if be is None or bx is None or be <= 0:
            return None
        return round(((bx / be) - 1.0) * 100.0, 4)

    for obs in observations or []:
        if not isinstance(obs, dict):
            continue
        scan_id = str(obs.get("scan_id") or "").strip()
        ticker = str(obs.get("ticker") or "").strip().upper()
        if not scan_id or not ticker:
            continue
        call_date = str(obs.get("scan_date") or str(obs.get("knowledge_time") or "")[:10])[:10]
        call_d = _parse_day(call_date)
        if call_d is None:
            continue
        target_d = call_d + timedelta(days=h)
        target_date = target_d.isoformat()
        oid = hashlib.sha1(f"{scan_id}|{ticker}|{h}".encode()).hexdigest()[:16]
        lenses = obs.get("lenses") if isinstance(obs.get("lenses"), list) else obs.get("lens_membership")
        lenses = [str(x) for x in (lenses or [])]
        axes = _axis_scores(obs.get("axes"))
        context = {
            "regime": obs.get("regime") or "",
            "sub_regime": obs.get("sub_regime") or "",
            "screener": obs.get("screener") or "",
            "attempt": obs.get("attempt") or 0,
        }
        base = {
            "outcome_id": oid,
            "scan_id": scan_id,
            "scan_date": call_date,
            "ticker": ticker,
            "sector": str(obs.get("sector") or ""),
            "horizon_days": h,
            "call_date": call_date,
            "target_date": target_date,
            "entry_date": call_date,
            "exit_date": target_date,
            "entry_px": None,
            "exit_px": None,
            "stock_ret_pct": None,
            "benchmark_ret_pct": None,
            "excess_ret_pct": None,
            "mae_pct": None,
            "mfe_pct": None,
            "mae_basis": "",
            "status": "NOT_MATURED",
            "eligible": bool(obs.get("eligible", True)),
            "lenses": lenses,
            "axes": axes,
            "rank_score": _num(obs.get("rank_score")),
            "coverage_pct": _num(obs.get("coverage_pct")) or 0.0,
            "evidence_hash": str(obs.get("evidence_hash") or obs.get("content_hash") or ""),
            "context": context,
            "data": {"entry_source": "", "benchmark_basis": {"is_tri": False, "alternate": "NIFTY 500 price-index proxy"}, "warnings": []},
        }
        if as_of_day < target_d:
            rows.append(base)
            continue
        candles = bounded_candles.get(ticker) or bounded_candles.get(str(ticker).upper()) or []
        if not candles:
            base["status"] = "NO_CANDLES"
            rows.append(base)
            continue
        features = obs.get("features") if isinstance(obs.get("features"), dict) else {}
        entry = _num(features.get("ltp"))
        entry_source = "evidence_ltp"
        if entry is None or entry <= 0:
            entry = validation.close_on_or_after(candles, call_date, max_gap_days=7)
            entry_source = "close_on_or_after"
        exit_px = validation.close_on_or_after(candles, target_date, max_gap_days=7)
        if entry is None or entry <= 0 or exit_px is None or exit_px <= 0:
            base["status"] = "NO_PRICE"
            base["data"]["entry_source"] = entry_source
            rows.append(base)
            continue
        stock_ret = round(((exit_px / entry) - 1.0) * 100.0, 4)
        mae = validation.compute_mae_mfe(candles, entry_date=call_date, entry_px=entry, exit_date=target_date)
        bench_ret = _bench_ret(call_date, target_date)
        status = "OK"
        if bench_ret is None:
            status = "NO_BENCHMARK"
        base.update({
            "entry_px": round(entry, 4),
            "exit_px": round(exit_px, 4),
            "stock_ret_pct": stock_ret,
            "benchmark_ret_pct": bench_ret,
            "excess_ret_pct": round(stock_ret - bench_ret, 4) if bench_ret is not None else None,
            "mae_pct": _num(mae.get("mae_pct")),
            "mfe_pct": _num(mae.get("mfe_pct")),
            "mae_basis": str(mae.get("mae_basis") or ""),
            "status": status,
        })
        base["data"].update({
            "entry_source": entry_source,
            "mae_days": mae.get("days_to_mae"),
            "mfe_days": mae.get("days_to_mfe"),
            "warnings": [] if status == "OK" else [status],
        })
        rows.append(base)
    return rows


def compute_lens_calibration(
    outcomes: list[dict[str, Any]],
    *,
    min_n: int | None = None,
) -> dict[str, Any]:
    threshold = int(min_n if min_n is not None else _cfg_int("CALIBRATION_MIN_POOL_OBS", 30))
    rows = [r for r in (outcomes or []) if isinstance(r, dict) and r.get("status") == "OK" and _num(r.get("excess_ret_pct")) is not None]
    base_vals = [float(_num(r.get("excess_ret_pct"))) for r in rows]
    if not base_vals:
        return {"status": "NO_DATA", "min_n": threshold, "base": {"n": 0}, "by_lens": [],
                "omitted_lens_count": 0, "overlap_note": "A candidate may belong to multiple lenses."}
    base_hit = 100.0 * sum(1 for v in base_vals if v > 0) / len(base_vals)
    base_mean = statistics.mean(base_vals)
    base_median = statistics.median(base_vals)
    known: list[str] = []
    try:
        from tl_tools.core.lenses import LENS_ORDER

        known.extend(str(x)[:60] for x in LENS_ORDER if str(x))
    except Exception:
        pass
    lens_counts: dict[str, int] = {}
    for r in rows:
        ls = r.get("lenses") if isinstance(r.get("lenses"), list) else []
        for raw_lens in {str(x)[:60] for x in ls if str(x).strip()}:
            lens_counts[raw_lens] = lens_counts.get(raw_lens, 0) + 1
    extras = sorted((k for k in lens_counts if k not in known), key=lambda k: (-lens_counts[k], k))
    max_lenses = 25
    room = max(0, max_lenses - len(known))
    lenses_seen = list(dict.fromkeys(known + extras[:room]))
    omitted_lens_count = max(0, len(extras) - room)
    by_lens: list[dict[str, Any]] = []
    for lens in lenses_seen:
        sub = []
        for r in rows:
            ls = r.get("lenses") if isinstance(r.get("lenses"), list) else []
            if lens in {str(x)[:60] for x in ls}:
                sub.append(r)
        if not sub:
            continue
        vals = [float(_num(r.get("excess_ret_pct"))) for r in sub]
        n = len(vals)
        hit = 100.0 * sum(1 for v in vals if v > 0) / n
        mean_ex = statistics.mean(vals)
        median_ex = statistics.median(vals)
        wins = [v for v in vals if v > 0]
        losses = [v for v in vals if v < 0]
        sorted_vals = sorted(vals)
        cut = max(0, int(n * 0.05))
        trimmed_pool = sorted_vals[cut : n - cut] if n - 2 * cut > 0 else sorted_vals
        scans = {str(r.get("scan_id") or r.get("scan_date") or "") for r in sub}
        st = "OK" if (n >= threshold and len(scans) >= 3) else "LOW_SAMPLE"
        by_lens.append({
            "lens": lens,
            "n": n,
            "unique_tickers": len({str(r.get("ticker") or "") for r in sub}),
            "n_scans": len(scans),
            "hit_rate_pct": round(hit, 2),
            "mean_excess_pct": round(mean_ex, 4),
            "median_excess_pct": round(median_ex, 4),
            "avg_win_excess_pct": round(statistics.mean(wins), 4) if wins else None,
            "avg_loss_excess_pct": round(statistics.mean(losses), 4) if losses else None,
            "expectancy_excess_pct": round(mean_ex, 4),
            "trimmed_mean_excess_pct": round(statistics.mean(trimmed_pool), 4),
            "hit_lift_pp": round(hit - base_hit, 2),
            "excess_lift_pp": round(mean_ex - base_mean, 4),
            "lift_basis": "vs all-observation base (includes lens's own rows; not vs non-lens)",
            "status": st,
        })
    by_lens.sort(key=lambda x: (-x["n"], x["lens"]))
    by_regime: dict[str, Any] = {}
    for r in rows:
        ctx = r.get("context") if isinstance(r.get("context"), dict) else {}
        reg = str(ctx.get("regime") or "UNKNOWN")[:40]
        by_regime.setdefault(reg, []).append(float(_num(r.get("excess_ret_pct"))))
    regime_rows = [
        {"regime": k, "n": len(v), "mean_excess_pct": round(statistics.mean(v), 4),
         "hit_rate_pct": round(100.0 * sum(1 for x in v if x > 0) / len(v), 2)}
        for k, v in sorted(by_regime.items())
    ][:20]
    return {
        "status": "OK" if len(rows) >= threshold else "LOW_SAMPLE",
        "min_n": threshold,
        "base": {
            "n": len(rows),
            "hit_rate_pct": round(base_hit, 2),
            "mean_excess_pct": round(base_mean, 4),
            "median_excess_pct": round(base_median, 4),
        },
        "by_lens": by_lens[:max_lenses],
        "by_regime": regime_rows,
        "unique_tickers": len({str(r.get("ticker") or "") for r in rows}),
        "omitted_lens_count": omitted_lens_count,
        "overlap_note": "A candidate may belong to multiple lenses; lens rows are not mutually exclusive and not deduped.",
    }


def _axis_score(raw: Any) -> float | None:
    return _num(raw.get("score")) if isinstance(raw, dict) else _num(raw)


def compute_axis_ic(
    outcomes: list[dict[str, Any]],
    *,
    axes: tuple[str, ...] | list[str] | None = None,
    min_n: int | None = None,
) -> dict[str, Any]:
    threshold = int(min_n if min_n is not None else _cfg_int("CALIBRATION_MIN_POOL_OBS", 30))
    rows = [r for r in (outcomes or []) if isinstance(r, dict) and r.get("status") == "OK" and _num(r.get("excess_ret_pct")) is not None]
    max_axes = 20
    known = list(dict.fromkeys(str(a)[:40] for a in (axes or _axis_list()) if str(a)))[:max_axes]
    axis_counts: dict[str, int] = {}
    norm_rows: list[dict[str, Any]] = []
    for r in rows:
        ax = r.get("axes") if isinstance(r.get("axes"), dict) else {}
        scores: dict[str, float] = {}
        for k, raw in ax.items():
            name = str(k)[:40]
            sc = _axis_score(raw)
            if sc is not None:
                scores[name] = sc
                axis_counts[name] = axis_counts.get(name, 0) + 1
        norm_rows.append({
            "scores": scores,
            "y": float(_num(r.get("excess_ret_pct"))),
            "scan_key": str(r.get("scan_id") or r.get("scan_date") or ""),
            "day": str(r.get("scan_date") or r.get("call_date") or "")[:10],
        })
    extras = sorted((k for k in axis_counts if k not in known), key=lambda k: (-axis_counts[k], k))
    room = max(0, max_axes - len(known))
    axis_names = known + extras[:room]
    omitted_axis_count = max(0, len(extras) - room)
    n_scans = len({r["scan_key"] for r in norm_rows if r["scan_key"]})
    by_day: dict[str, list[dict[str, Any]]] = {}
    for r in norm_rows:
        by_day.setdefault(r["day"], []).append(r)
    out_axes: list[dict[str, Any]] = []
    for axis in axis_names:
        vals = [(r["scores"][axis], r["y"]) for r in norm_rows if axis in r["scores"]]
        xs = [a for a, _ in vals]
        ys = [b for _, b in vals]
        ic = validation.spearman_rank_ic(xs, ys, min_n=threshold)
        top_spread = top_hit = bottom_hit = None
        if len(vals) >= 20:
            ordered = sorted(vals, key=lambda t: -t[0])
            qsize = max(1, len(ordered) // 4)
            top = ordered[:qsize]
            bottom = ordered[-qsize:]
            top_mean = statistics.mean(y for _, y in top)
            bottom_mean = statistics.mean(y for _, y in bottom)
            top_spread = round(top_mean - bottom_mean, 4)
            top_hit = round(100.0 * sum(1 for _, y in top if y > 0) / len(top), 2)
            bottom_hit = round(100.0 * sum(1 for _, y in bottom if y > 0) / len(bottom), 2)
        st = "OK" if (ic["status"] == "OK" and n_scans >= 3) else ("LOW_SAMPLE" if ic["status"] == "OK" else ic["status"])
        out_axes.append({
            "axis": axis,
            "n": ic["n"],
            "status": st,
            "spearman_ic": ic["spearman_ic"],
            "t_stat": ic["t_stat"],
            "significant": ic["significant_5pct"],
            "top_minus_bottom_quartile_spread_pct": top_spread,
            "top_quartile_hit_rate_pct": top_hit,
            "bottom_quartile_hit_rate_pct": bottom_hit,
        })
    # Mean cross-section IC per scan date (avoids treating repeated tickers as independent).
    cs_axis: dict[str, list[float]] = {}
    for axis in axis_names:
        for day, day_rows in by_day.items():
            pairs = [(r["scores"][axis], r["y"]) for r in day_rows if axis in r["scores"]]
            if len(pairs) >= 5:
                res = validation.spearman_rank_ic([a for a, _ in pairs], [b for _, b in pairs], min_n=5)
                if res["status"] == "OK" and res["spearman_ic"] is not None:
                    cs_axis.setdefault(axis, []).append(float(res["spearman_ic"]))
    for item in out_axes:
        vals = cs_axis.get(item["axis"]) or []
        item["mean_cross_section_ic"] = round(statistics.mean(vals), 4) if vals else None
    all_cs = [v for vals in cs_axis.values() for v in vals]
    status = "OK" if (len(rows) >= threshold and n_scans >= 3) else "LOW_SAMPLE"
    return {
        "status": status,
        "min_n": threshold,
        "n_observations": len(rows),
        "n_scans": n_scans,
        "axes": out_axes,
        "omitted_axis_count": omitted_axis_count,
        "mean_cross_section_ic": round(statistics.mean(all_cs), 4) if all_cs else None,
        "caveat": "Pooled IC repeats tickers across scans; inspect mean_cross_section_ic and n_scans alongside pooled IC.",
    }


def compute_pool_calibration_from_rows(
    outcomes: list[dict[str, Any]],
    *,
    horizon_days: int = 30,
    min_n: int | None = None,
    errors: list[str] | None = None,
) -> dict[str, Any]:
    threshold = int(min_n if min_n is not None else _cfg_int("CALIBRATION_MIN_POOL_OBS", 30))
    rows_all = [r for r in (outcomes or []) if isinstance(r, dict)]
    ok_rows = [r for r in rows_all if r.get("status") == "OK" and _num(r.get("excess_ret_pct")) is not None]
    axis = compute_axis_ic(ok_rows, min_n=threshold)
    lens = compute_lens_calibration(ok_rows, min_n=threshold)
    by_status: dict[str, int] = {}
    for r in rows_all:
        st = str(r.get("status") or "UNKNOWN")
        by_status[st] = by_status.get(st, 0) + 1
    scans = sorted({
        str(r.get("scan_id") or r.get("scan_date") or r.get("call_date") or "")
        for r in rows_all
        if (r.get("scan_id") or r.get("scan_date") or r.get("call_date"))
    })
    tickers = sorted({str(r.get("ticker") or "") for r in rows_all if r.get("ticker")})
    n_scored = len(ok_rows)
    status = "OK" if (n_scored >= threshold and len(scans) >= 3) else "INSUFFICIENT_DATA"
    return {
        "status": status,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "horizon_days": int(horizon_days),
        "min_n": threshold,
        "n_observations": len(rows_all),
        "n_scored": n_scored,
        "n_scans": len(scans),
        "n_tickers": len(tickers),
        "observations_by_status": by_status,
        "by_axis": axis["axes"],
        "axis_summary": {k: v for k, v in axis.items() if k != "axes"},
        "by_lens": lens.get("by_lens") or [],
        "lens_base": lens.get("base") or {},
        "by_regime": lens.get("by_regime") or [],
        "coverage": {"min_n": threshold, "n_scored": n_scored, "n_scans": len(scans)},
        "caveats": [
            "Observational only; overlapping horizons; candidate may belong to multiple lenses.",
            "NIFTY 500 benchmark is a cached price-index proxy (is_tri=false), not official TRI.",
        ],
        "disclaimer": "Past 30d forward outcomes do not guarantee future edge; sample sizes are gated honestly.",
        "errors": list(errors or []),
    }


def compute_pool_calibration_scorecard(
    db_path: Path | str | None = None,
    *,
    horizon_days: int = 30,
    as_of: Any = None,
    min_n: int | None = None,
    ensure_schema: bool = False,
) -> dict[str, Any]:
    path = Path(db_path) if db_path is not None else DEFAULT_JOURNAL_DB
    empty = {
        "status": "NO_DATA", "generated_at": datetime.now().isoformat(timespec="seconds"),
        "horizon_days": int(horizon_days), "min_n": int(min_n if min_n is not None else _cfg_int("CALIBRATION_MIN_POOL_OBS", 30)),
        "n_observations": 0, "n_scored": 0, "n_scans": 0, "n_tickers": 0,
        "observations_by_status": {}, "by_axis": [], "by_lens": [], "by_regime": [],
        "caveats": [], "disclaimer": "", "errors": [],
    }
    if ensure_schema:
        PoolOutcomeStore(path, ensure_schema=True)
    if not path.is_file():
        return empty
    try:
        with open_db_ro(path) as conn:
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='candidate_outcomes'"
            ).fetchone()
        if not exists:
            return empty
    except Exception as exc:
        empty["errors"] = [f"pool_calibration: {type(exc).__name__}"]
        return empty
    store = PoolOutcomeStore(path, ensure_schema=False)
    rows = store.list_outcomes(horizon_days=horizon_days, status=None)
    if store.last_error:
        empty["errors"] = [store.last_error]
        return empty
    if not rows:
        return empty
    return compute_pool_calibration_from_rows(rows, horizon_days=horizon_days, min_n=min_n)
