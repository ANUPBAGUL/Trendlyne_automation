"""Pure deterministic paper-portfolio analytics (Phase 6).

No network, no LLM, no DB writes, no schema creation. Inputs are plain dicts
already read by the caller (portfolio.json via ``portfolio.load_portfolio``,
bench book via ``bench_tracker.read_bench_book``, thesis rows, benchmark cache).
Missing prices/costs/benchmark/EV are reported as ``None`` + explicit status/flags;
never fabricated from first-call prices, candles, or static fallbacks.
"""

from __future__ import annotations

import json
import math
from datetime import date, datetime
from pathlib import Path
from typing import Any

from tl_tools.core import portfolio as portfolio_mod
from tl_tools.core import validation
from tl_tools.core.benchmark import NIFTY500_PROXY_WARNING
from tl_tools.core.expectancy import build_thesis_ev

__all__ = [
    "NIFTY500_PROXY_WARNING",
    "replay_fills",
    "paper_book_summary",
    "compute_thesis_evs",
    "thesis_attribution",
    "aggregate_expected_return",
    "scenario_heat",
    "portfolio_heat_breakdown",
    "exposure_groups",
    "cap_breaches",
    "build_portfolio_overview",
]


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


def _list_field(row: dict[str, Any], key: str, json_key: str | None) -> list[str]:
    raw = row.get(key)
    if isinstance(raw, list):
        return [str(x) for x in raw]
    if json_key and isinstance(row.get(json_key), str):
        try:
            parsed = json.loads(row.get(json_key) or "[]")
            return [str(x) for x in parsed] if isinstance(parsed, list) else []
        except Exception:
            return []
    return []


def _is_archived(row: dict[str, Any]) -> bool:
    return str(row.get("bench_state") or "").upper() == "ARCHIVED"


def replay_fills(fills: list[dict[str, Any]] | None, *, book: str = "paper") -> dict[str, Any]:
    """Replay immutable position_fills for audit decomposition (never summed into position totals)."""
    book_norm = str(book or "paper").strip().lower()
    valid = [f for f in (fills or []) if isinstance(f, dict)]
    valid.sort(key=lambda f: (
        str(f.get("trade_date") or ""),
        str(f.get("created_at") or ""),
        str(f.get("fill_id") or f.get("dedupe_hash") or ""),
    ))
    seen: set[str] = set()
    used = skipped = 0
    issues: list[str] = []
    tickers: dict[str, dict[str, Any]] = {}
    round_trips: list[dict[str, Any]] = []
    for f in valid:
        fid = str(f.get("fill_id") or f.get("dedupe_hash") or "")
        if fid and fid in seen:
            skipped += 1
            issues.append(f"duplicate fill skipped: {fid}")
            continue
        if fid:
            seen.add(fid)
        fbook = str(f.get("book") or "paper").strip().lower()
        if fbook != book_norm:
            skipped += 1
            continue
        tk = str(f.get("ticker") or "").strip().upper()
        side = str(f.get("side") or "").strip().upper()
        qty = _num(f.get("qty"))
        px = _num(f.get("price"))
        fee = _num(f.get("fees_inr"))
        if fee is None:
            fee = 0.0
        if not tk or side not in ("BUY", "SELL") or qty is None or qty <= 0 or px is None or px <= 0 or fee < 0:
            skipped += 1
            issues.append("LEDGER_INCONSISTENT: malformed fill skipped")
            continue
        if not math.isfinite(qty * px) or not math.isfinite(fee):
            skipped += 1
            issues.append("LEDGER_INCONSISTENT: non-finite fill skipped")
            continue
        used += 1
        st = tickers.setdefault(
            tk,
            {
                "qty": 0.0,
                "avg_cost": None,
                "realized_pnl_inr": 0.0,
                "fees_paid_inr": 0.0,
                "buy_notional_inr": 0.0,
                "realized_cost_basis_inr": 0.0,
                "closed_qty": 0.0,
                "first_buy_date": "",
                "invalid": False,
            },
        )
        if side == "BUY":
            if not st["first_buy_date"]:
                st["first_buy_date"] = str(f.get("trade_date") or "")[:10]
            old_qty = float(st["qty"] or 0.0)
            old_avg = float(st["avg_cost"] or 0.0)
            new_qty = old_qty + qty
            if not math.isfinite(new_qty) or new_qty <= 0:
                st["invalid"] = True
                issues.append(f"{tk}: LEDGER_INCONSISTENT non-finite qty")
                continue
            new_avg = ((old_avg * old_qty) + (px * qty) + fee) / new_qty
            if not math.isfinite(new_avg):
                st["invalid"] = True
                issues.append(f"{tk}: LEDGER_INCONSISTENT non-finite avg")
                continue
            st["avg_cost"] = new_avg
            st["qty"] = new_qty
            st["fees_paid_inr"] += fee
            st["buy_notional_inr"] += qty * px
        else:
            old_qty = float(st["qty"] or 0.0)
            old_avg = float(st["avg_cost"] or 0.0)
            if old_qty <= 1e-9 or qty > old_qty + 1e-6 or old_avg <= 0:
                st["invalid"] = True
                issues.append(f"{tk}: LEDGER_INCONSISTENT oversell qty={qty}")
                continue
            realized_add = qty * (px - old_avg) - fee
            if not math.isfinite(realized_add):
                st["invalid"] = True
                issues.append(f"{tk}: LEDGER_INCONSISTENT non-finite realized")
                continue
            st["realized_pnl_inr"] += realized_add
            st["realized_cost_basis_inr"] += qty * old_avg
            st["fees_paid_inr"] += fee
            st["closed_qty"] += qty
            new_qty = old_qty - qty
            if new_qty <= 1e-9:
                st["qty"] = 0.0
                st["avg_cost"] = None
            else:
                st["qty"] = new_qty
            if old_avg > 0:
                sell_date = str(f.get("trade_date") or "")[:10]
                horizon = 0
                if st["first_buy_date"] and sell_date:
                    try:
                        horizon = max(1, (date.fromisoformat(sell_date) - date.fromisoformat(st["first_buy_date"])).days)
                    except ValueError:
                        horizon = 0
                round_trips.append(
                    {
                        "ticker": tk,
                        "stock_ret_pct": round(((px - old_avg) / old_avg) * 100.0, 2),
                        "excess_ret_pct": None,
                        "horizon_days": horizon,
                        "sell_date": sell_date,
                    }
                )
    for st in tickers.values():
        st["realized_pnl_inr"] = round(st["realized_pnl_inr"], 2)
        st["fees_paid_inr"] = round(st["fees_paid_inr"], 2)
        st["buy_notional_inr"] = round(st["buy_notional_inr"], 2)
        st["realized_cost_basis_inr"] = round(st["realized_cost_basis_inr"], 2)
        st["qty"] = round(st["qty"], 6)
        if st["avg_cost"] is not None:
            st["avg_cost"] = round(st["avg_cost"], 4)
    return {
        "tickers": tickers,
        "issues": issues,
        "round_trips": round_trips,
        "fills_used": used,
        "fills_skipped": skipped,
    }


def _benchmark_inputs(benchmark_ctx: dict[str, Any] | None) -> dict[str, Any]:
    ctx = benchmark_ctx if isinstance(benchmark_ctx, dict) else {}
    price = _num(ctx.get("price"))
    if price is not None and price <= 0:
        price = None
    return {
        "symbol": ctx.get("symbol") or "NIFTY500_PROXY",
        "price": price,
        "date": str(ctx.get("date") or ""),
        "source": str(ctx.get("source") or ("cache" if price is not None else "unavailable")),
        "is_tri": False,
        "basis": str(ctx.get("basis") or "upstox_nifty500_price_index_cached"),
        "cache_age_hours": _num(ctx.get("cache_age_hours")),
        "stale": bool(ctx.get("stale")) or bool((_num(ctx.get("cache_age_hours")) or 0.0) > 24.0),
        "warning": str(ctx.get("warning") or NIFTY500_PROXY_WARNING),
        "errors": ([str(e) for e in ctx.get("errors")] if isinstance(ctx.get("errors"), list) else ([str(ctx.get("errors"))] if ctx.get("errors") else [])),
    }


def _paper_rows(
    positions: list[dict[str, Any]],
    *,
    portfolio: dict[str, Any] | None,
    benchmark: dict[str, Any],
    ltp_overrides: dict[str, Any] | None,
    as_of: str,
) -> list[dict[str, Any]]:
    pf = portfolio if isinstance(portfolio, dict) else {}
    holdings = pf.get("holdings_by_ticker") if isinstance(pf.get("holdings_by_ticker"), dict) else {}
    overrides = ltp_overrides if isinstance(ltp_overrides, dict) else {}
    rows: list[dict[str, Any]] = []
    for raw in positions or []:
        if not isinstance(raw, dict):
            continue
        tk = str(raw.get("ticker") or "").strip().upper()
        if not tk:
            continue
        mode = str(raw.get("track_mode") or "paper").strip().lower()
        if mode not in ("paper", "real"):
            mode = "paper"
        qty = _num(raw.get("qty"))
        avg = _num(raw.get("avg_cost"))
        if avg is not None and avg <= 0:
            avg = None
        raw_flags = _list_field(raw, "flags", "flags_json")
        tflags = _list_field(raw, "thesis_flags", "thesis_flags_json")
        flags = list(dict.fromkeys(raw_flags + tflags))
        ltp: float | None = None
        ltp_source = "missing"
        if tk in overrides and _num(overrides.get(tk)) is not None and float(_num(overrides.get(tk))) > 0:
            ltp = float(_num(overrides.get(tk)))
            ltp_source = "override"
        elif _num(raw.get("last_ltp")) is not None and float(_num(raw.get("last_ltp"))) > 0:
            ltp = float(_num(raw.get("last_ltp")))
            ltp_source = "tracked_position.last_ltp"
        is_archived = _is_archived(raw)
        qty_unknown = qty is None and not is_archived
        open_row = qty is not None and qty > 0 and not is_archived
        cost_basis = round(qty * avg, 2) if (open_row and avg is not None) else (0.0 if (qty is not None and qty <= 0) else None)
        market_value = round(qty * ltp, 2) if (open_row and ltp is not None) else None
        row_flags: list[str] = []
        if is_archived and qty is not None and qty > 0:
            row_flags.append("ARCHIVED_WITH_QTY")
        if qty_unknown:
            row_flags.append(f"QTY_UNKNOWN:{tk}")
        corp_guard = "CORP_ACTION_ADJUST_NEEDED" in tflags or "CORP_ACTION_ADJUST_NEEDED" in flags or str(raw.get("data_status") or "").upper() == "CHECK_CORP_ACTION"
        if corp_guard:
            unrealized = _num(raw.get("unrealized_pnl_inr"))
            pnl_pct = _num(raw.get("pnl_pct"))
            pnl_basis = "stored_chain_linked_corp_action"
            if "CORP_ACTION_ADJUST_NEEDED" not in row_flags:
                row_flags.append("CORP_ACTION_ADJUST_NEEDED")
        elif qty_unknown:
            unrealized = None
            pnl_pct = None
            pnl_basis = "missing_qty"
        elif not open_row or qty is None or avg is None:
            unrealized = None
            pnl_pct = None
            pnl_basis = "insufficient_fill_data"
        elif ltp is None:
            unrealized = None
            pnl_pct = None
            pnl_basis = "missing_ltp"
            row_flags.append(f"MISSING_PRICE:{tk}")
        else:
            unrealized = round(qty * (ltp - avg), 2)
            pnl_pct = round(((ltp - avg) / avg) * 100.0, 2) if avg > 0 else None
            pnl_basis = "mark_to_market"
        realized = _r2(_num(raw.get("realized_pnl_inr")) or 0.0)
        bench_entry = _num(raw.get("benchmark_entry_px"))
        if bench_entry is not None and bench_entry <= 0:
            bench_entry = None
        bench_now = benchmark.get("price")
        if bench_entry is None:
            row_flags.append("NO_BENCHMARK_ENTRY_PX")
        if bench_now is None:
            row_flags.append("BENCHMARK_UNAVAILABLE")
        bench_ret: float | None = None
        if bench_entry is not None and bench_now is not None and bench_entry > 0:
            bench_ret = round(((bench_now - bench_entry) / bench_entry) * 100.0, 2)
        alpha = round(pnl_pct - bench_ret, 2) if (pnl_pct is not None and bench_ret is not None) else None
        as_of_d = str(as_of or "")[:10]
        last_eod = str(raw.get("last_eod_date") or "")[:10]
        if open_row and last_eod and as_of_d:
            try:
                if (date.fromisoformat(as_of_d) - date.fromisoformat(last_eod)).days > 5:
                    row_flags.append(f"STALE_PRICE:{tk}")
            except ValueError:
                pass
        holding = holdings.get(tk) or {}
        weight = _num(holding.get("weight_pct"))
        risk = _num(holding.get("risk_pct"))
        heat_contrib = round(weight * risk / 100.0, 4) if (weight is not None and risk is not None and risk > 0) else None
        row = {
            "ticker": tk,
            "stock_name": str(raw.get("stock_name") or ""),
            "sector": str(raw.get("sector") or holding.get("sector") or ""),
            "track_mode": mode,
            "excluded_from_paper_book": mode == "real",
            "is_open": open_row,
            "qty_unknown": qty_unknown,
            "bench_state": str(raw.get("bench_state") or ""),
            "thesis_id": str(raw.get("thesis_id") or holding.get("thesis_id") or ""),
            "thesis_status": str(raw.get("thesis_status") or "").strip().upper(),
            "qty": qty,
            "avg_cost": avg,
            "last_ltp": ltp,
            "ltp": ltp,
            "ltp_source": ltp_source,
            "ltp_as_of": last_eod,
            "entry_date": str(raw.get("user_entry_date") or holding.get("entry_date") or "") or None,
            "cost_basis_i": cost_basis,
            "market_value_i": market_value,
            "unrealized_pnl_inr": unrealized,
            "realized_pnl_inr": realized,
            "pnl_pct": pnl_pct,
            "pnl_basis": pnl_basis,
            "benchmark_entry_px": bench_entry,
            "benchmark_now_px": bench_now,
            "benchmark_ret_pct": bench_ret,
            "bench_ret_pct": bench_ret,
            "alpha_vs_nifty500_proxy_pct": alpha,
            "weight_of_portfolio_pct": weight,
            "heat_contrib_pct": heat_contrib,
            "flags": list(dict.fromkeys(row_flags)),
            "paper_cost_basis_inr": cost_basis,
            "paper_market_value_inr": market_value,
            "thesis_expected_return_pct": None,
            "thesis_ev_status": "",
            "thesis_weight_pct": None,
            "weight_source": "",
            "analytics_flags": list(dict.fromkeys(row_flags)),
            "first_called_price": _num(raw.get("first_called_price")),
            "user_entry_price": _num(raw.get("user_entry_price")),
        }
        rows.append(row)
    return rows


def paper_book_summary(
    positions: list[dict[str, Any]],
    *,
    fills: list[dict[str, Any]] | None = None,
    portfolio: dict[str, Any] | None = None,
    benchmark_ctx: dict[str, Any] | None = None,
    ltp_overrides: dict[str, Any] | None = None,
    as_of: str | None = None,
    fills_truncated: bool = False,
    validation_gate: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Aggregate paper-vs-real book P&L/returns without double counting or fabrication."""
    benchmark = _benchmark_inputs(benchmark_ctx)
    as_of_s = str(as_of or date.today().isoformat())[:10]
    rows = _paper_rows(positions, portfolio=portfolio, benchmark=benchmark, ltp_overrides=ltp_overrides, as_of=as_of_s)
    paper_rows = [r for r in rows if not r["excluded_from_paper_book"]]
    real_rows = [r for r in rows if r["excluded_from_paper_book"]]
    open_rows = [r for r in paper_rows if r.get("is_open")]
    unknown_qty_rows = [r for r in paper_rows if r.get("qty_unknown")]
    flags: list[str] = []
    unpriced = [r["ticker"] for r in open_rows if r.get("market_value_i") is None]
    for r in paper_rows:
        flags.extend(r.get("flags") or [])
    if not open_rows:
        open_cost: float | None = 0.0
        open_mv: float | None = 0.0
        unrealized: float | None = 0.0
        pricing_complete = True
        cost_complete = True
    else:
        cost_complete = all(r.get("cost_basis_i") is not None for r in open_rows)
        open_cost = round(sum(float(r["cost_basis_i"]) for r in open_rows), 2) if cost_complete else None
        pricing_complete = not unpriced
        open_mv = round(sum(float(r["market_value_i"]) for r in open_rows), 2) if pricing_complete else None
        if all(r.get("unrealized_pnl_inr") is not None for r in open_rows):
            unrealized = round(sum(float(r["unrealized_pnl_inr"]) for r in open_rows), 2)
        else:
            unrealized = None
    if unknown_qty_rows:
        cost_complete = False
        pricing_complete = False
        open_cost = None
        open_mv = None
        unrealized = None
    realized: float | None = None
    if paper_rows:
        realized = round(sum(float(r.get("realized_pnl_inr") or 0.0) for r in paper_rows), 2)
    total_pnl = round(realized + unrealized, 2) if (realized is not None and unrealized is not None) else None

    fills_present = fills is not None
    replay = replay_fills(fills if fills_present else [], book="paper")
    if not fills_present:
        flags.append("FILLS_TABLE_MISSING")
    if fills_truncated:
        flags.append("FILLS_TRUNCATED")
    paper_tickers = {r["ticker"] for r in paper_rows}
    book_mismatch_tickers: list[str] = []
    for f in fills or []:
        if isinstance(f, dict) and str(f.get("ticker") or "").upper() in paper_tickers and str(f.get("book") or "paper").lower() != "paper":
            flags.append("TRACK_MODE_BOOK_MISMATCH")
            tk_m = str(f.get("ticker") or "").upper()
            if tk_m and tk_m not in book_mismatch_tickers:
                book_mismatch_tickers.append(tk_m)
    replay_realized = round(sum(float(v.get("realized_pnl_inr") or 0.0) for v in replay["tickers"].values()), 2)
    if not fills_present:
        realized_basis = "position_field"
    elif realized is not None and abs(replay_realized - realized) <= max(1.0, 0.005 * abs(realized)):
        realized_basis = "fills_ledger" if replay["fills_used"] > 0 else "position_field"
    else:
        realized_basis = "position_field"
        flags.append("REALIZED_LEDGER_MISMATCH")
    fees_paid = round(sum(float(v.get("fees_paid_inr") or 0.0) for v in replay["tickers"].values()), 2) if fills_present else None
    buy_notional = round(sum(float(v.get("buy_notional_inr") or 0.0) for v in replay["tickers"].values()), 2) if fills_present else None
    pnl_pct_deployed = (
        round((total_pnl / buy_notional) * 100.0, 2)
        if (total_pnl is not None and buy_notional is not None and buy_notional > 0)
        else None
    )
    total_cost_open = sum(float(r.get("cost_basis_i") or 0.0) for r in open_rows if r.get("cost_basis_i") is not None)
    if open_rows and cost_complete and total_cost_open > 0 and all(r.get("pnl_pct") is not None for r in open_rows):
        return_pct = round(sum(float(r["cost_basis_i"]) * float(r["pnl_pct"]) for r in open_rows) / total_cost_open, 2)
    else:
        return_pct = None
    if open_rows and cost_complete and total_cost_open > 0 and all(r.get("bench_ret_pct") is not None for r in open_rows):
        bench_ret_pct = round(sum(float(r["cost_basis_i"]) * float(r["bench_ret_pct"]) for r in open_rows) / total_cost_open, 2)
    else:
        bench_ret_pct = None
    alpha_pct = round(return_pct - bench_ret_pct, 2) if (return_pct is not None and bench_ret_pct is not None) else None
    if not pricing_complete:
        flags.append("COST_INCOMPLETE" if not cost_complete else "PRICING_INCOMPLETE")
    if not open_rows and not paper_rows:
        flags.append("NO_PAPER_POSITIONS")
    gate = validation_gate if isinstance(validation_gate, dict) else {}
    trade_stats = validation.compute_trade_stats(replay.get("round_trips") or [])
    gate_paper = bool(gate.get("paper_mode", gate.get("paper_only", True)))
    gate_errors = [str(e) for e in (gate.get("errors") or []) if e]
    validation_reuse = {
        "paper_trade_stats": trade_stats,
        "maturing_gate": {
            "min_required": int(gate.get("min_matured_30d") or gate.get("min_required") or validation.MIN_MATURED_FOR_EDGE),
            "matured_reviews": int(gate.get("matured_reviews") or gate.get("matured_30d_actionable") or 0),
            "paper_mode": gate_paper,
            "status": str(gate.get("status") or ("PAPER_ONLY" if gate_paper else "LIVE_ALLOWED")),
            "errors": gate_errors,
        },
    }
    flags = list(dict.fromkeys(flags))
    paper_book = {
        "positions_count": len(paper_rows),
        "open_positions": len(open_rows),
        "closed_positions": len([r for r in paper_rows if (r.get("qty") is not None and float(r["qty"]) <= 0) or r.get("bench_state") == "ARCHIVED"]),
        "unknown_qty_positions": len(unknown_qty_rows),
        "unknown_qty_tickers": [r["ticker"] for r in unknown_qty_rows],
        "excluded_real_positions": len(real_rows),
        "book_mismatch_tickers": book_mismatch_tickers,
        "open_cost_basis_inr": open_cost,
        "open_market_value_inr": open_mv,
        "unrealized_pnl_inr": unrealized,
        "realized_pnl_inr": realized,
        "total_pnl_inr": total_pnl,
        "return_pct": return_pct,
        "bench_ret_pct": bench_ret_pct,
        "alpha_pct": alpha_pct,
        "fees_paid_inr": fees_paid,
        "total_buy_notional_inr": buy_notional,
        "total_pnl_pct_of_deployed": pnl_pct_deployed,
        "realized_basis": realized_basis,
        "replay_realized_pnl_inr": replay_realized if fills_present else None,
        "cost_complete": cost_complete,
        "pricing_complete": pricing_complete,
        "unpriced_tickers": unpriced,
        "benchmark_missing_tickers": [r["ticker"] for r in open_rows if r.get("bench_ret_pct") is None],
        "flags": flags,
        "warnings": [benchmark["warning"]] if benchmark.get("warning") else [],
    }
    return {
        "positions": rows,
        "paper_book": paper_book,
        "real_book_excluded": {
            "positions_count": len(real_rows),
            "note": "track_mode=real excluded from paper analytics",
        },
        "benchmark": benchmark,
        "validation_reuse": validation_reuse,
        "flags": flags,
    }


def compute_thesis_evs(theses: list[dict[str, Any]], ltps: dict[str, float | None]) -> dict[str, dict[str, Any]]:
    """Compute deterministic `build_thesis_ev` payload per thesis (no LLM/calibration changes)."""
    out: dict[str, dict[str, Any]] = {}
    for t in theses or []:
        if not isinstance(t, dict):
            continue
        tid = str(t.get("thesis_id") or "")
        if not tid:
            continue
        tk = str(t.get("ticker") or "").strip().upper()
        ltp = _num((ltps or {}).get(tk))
        if ltp is None or ltp <= 0:
            # Never substitute stale entry_ltp as a current price for analytics EV.
            out[tid] = {
                "status": "INCOMPLETE",
                "ev_return_pct": None,
                "ev_confidence": "",
                "horizon_days": None,
                "ev": {"downside_pct": None},
                "issues": ["missing_current_ltp"],
            }
            continue
        v = t.get("verification") if isinstance(t.get("verification"), dict) else {}
        cov = _num(v.get("coverage_pct"))
        try:
            ev = build_thesis_ev(
                t,
                ltp=ltp,
                coverage_pct=cov,
                verification_status=str(t.get("verification_status") or "FALLBACK"),
                calibration_status="PRIOR_ONLY",
            )
        except Exception as exc:
            ev = {"status": "INCOMPLETE", "ev_return_pct": None, "ev_confidence": "", "horizon_days": None,
                  "ev": {"downside_pct": None}, "issues": [f"ev_error:{type(exc).__name__}"]}
        out[tid] = ev
    return out


def thesis_attribution(
    positions: list[dict[str, Any]],
    theses: list[dict[str, Any]],
    *,
    portfolio: dict[str, Any] | None = None,
    benchmark_ctx: dict[str, Any] | None = None,
    ltp_overrides: dict[str, Any] | None = None,
    ev_cache: dict[str, dict[str, Any]] | None = None,
    fills: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Attribute paper positions/P&L and scenario EV to theses with explicit link honesty."""
    pf = portfolio if isinstance(portfolio, dict) else {}
    benchmark = _benchmark_inputs(benchmark_ctx)
    rows = positions or []
    if any(isinstance(r, dict) and "cost_basis_i" not in r for r in rows):
        rows = paper_book_summary(
            rows, fills=fills, portfolio=pf, benchmark_ctx=benchmark,
            ltp_overrides=ltp_overrides,
        )["positions"]
    thesis_list = [t for t in (theses or []) if isinstance(t, dict) and t.get("thesis_id")]
    thesis_by_id = {str(t.get("thesis_id")): t for t in thesis_list}
    active_by_ticker: dict[str, list[dict[str, Any]]] = {}
    for t in thesis_list:
        tk = str(t.get("ticker") or "").strip().upper()
        if tk and str(t.get("status") or "").upper() != "ARCHIVED":
            active_by_ticker.setdefault(tk, []).append(t)
    holdings = pf.get("holdings_by_ticker") if isinstance(pf.get("holdings_by_ticker"), dict) else {}
    holdings_list = [h for h in (pf.get("holdings") or []) if isinstance(h, dict)]
    seen_holding_tickers = {str(h.get("ticker") or "").strip().upper() for h in holdings_list}
    for htk, hv in holdings.items():
        if isinstance(hv, dict) and str(htk).strip().upper() not in seen_holding_tickers:
            holdings_list.append(hv)
    flags_all: list[str] = []
    groups: dict[str, dict[str, Any]] = {}
    unlinked: list[str] = []

    for r in sorted([x for x in rows if isinstance(x, dict) and not x.get("excluded_from_paper_book")], key=lambda x: str(x.get("ticker") or "")):
        tk = str(r.get("ticker") or "").upper()
        tid = str(r.get("thesis_id") or "").strip()
        link_basis = "thesis_id"
        if not tid:
            h = holdings.get(tk) or {}
            tid = str(h.get("thesis_id") or "").strip()
            if tid:
                link_basis = "thesis_id"
            else:
                cands = active_by_ticker.get(tk) or []
                if len(cands) == 1:
                    tid = str(cands[0].get("thesis_id") or "")
                    link_basis = "ticker_fallback"
        if not tid:
            if tk not in unlinked:
                unlinked.append(tk)
            continue
        g = groups.setdefault(tid, {"members": [], "basis": link_basis})
        g["members"].append({"row": r, "pseudo": False})
        if link_basis == "ticker_fallback":
            g["basis"] = "ticker_fallback"

    # Portfolio-only holdings linked to a thesis with no paper bench position.
    linked_tickers = {str((m["row"].get("ticker") or "")).upper() for g in groups.values() for m in g["members"] if not m["pseudo"]}
    for h in holdings_list:
        tk = str(h.get("ticker") or "").strip().upper()
        tid = str(h.get("thesis_id") or "").strip()
        if not tk or not tid or tk in linked_tickers:
            continue
        if tid not in groups:
            groups[tid] = {"members": [], "basis": "portfolio_holding_only"}
        groups[tid]["members"].append({"row": h, "pseudo": True})

    out_rows: list[dict[str, Any]] = []
    unknown_tids: list[str] = []
    for tid, g in sorted(groups.items()):
        thesis = thesis_by_id.get(tid)
        pos_members = [m["row"] for m in g["members"] if not m["pseudo"]]
        pseudo_members = [m["row"] for m in g["members"] if m["pseudo"]]
        tickers: list[str] = []
        for m in g["members"]:
            tk = str(m["row"].get("ticker") or "").upper()
            if tk and tk not in tickers:
                tickers.append(tk)
        tickers.sort()
        flags: list[str] = []
        pos_status = next((str(r.get("thesis_status") or "").strip().upper() for r in pos_members if str(r.get("thesis_status") or "").strip()), "")
        thesis_status = str((thesis or {}).get("status") or "").strip().upper()
        if pos_status:
            status = pos_status
            status_source = "tracked_positions.thesis_status"
            if thesis_status and thesis_status != pos_status:
                flags.append("THESIS_STATUS_DIVERGENT")
        elif thesis_status:
            status = thesis_status
            status_source = "theses.status"
        else:
            status = ""
            status_source = ""
        if thesis is None:
            unknown_tids.append(tid)
            flags.append("THESIS_NOT_FOUND")
        if pseudo_members:
            flags.append("PRICE_UNAVAILABLE")
        # Weight: portfolio.json weights first across tickers.
        holding_weights = []
        for tk in tickers:
            h = holdings.get(tk)
            if h and _num(h.get("weight_pct")) is not None:
                holding_weights.append(float(_num(h.get("weight_pct"))))
        total_cap = _num(pf.get("total_capital_inr"))
        cost_vals = [float(r["cost_basis_i"]) for r in pos_members if r.get("cost_basis_i") is not None]
        cost_basis = round(sum(cost_vals), 2) if cost_vals else None
        mv_known = all(r.get("market_value_i") is not None for r in pos_members) and bool(pos_members)
        market_value = round(sum(float(r["market_value_i"]) for r in pos_members), 2) if mv_known else None
        open_pos_members = [r for r in pos_members if (_num(r.get("qty")) or 0) > 0]
        unreal_known = all(r.get("unrealized_pnl_inr") is not None for r in open_pos_members)
        unrealized = round(sum(float(r["unrealized_pnl_inr"]) for r in open_pos_members), 2) if (open_pos_members and unreal_known) else (0.0 if not open_pos_members and pos_members else None)
        if any(r.get("unrealized_pnl_inr") is None for r in open_pos_members):
            flags.append("PNL_INCOMPLETE")
        if pos_members and any(r.get("realized_pnl_inr") is None for r in pos_members):
            realized = None
            flags.append("REALIZED_INCOMPLETE")
        else:
            realized = round(sum(float(r.get("realized_pnl_inr") or 0.0) for r in pos_members), 2) if pos_members else None
        if holding_weights:
            weight_pct = round(sum(holding_weights), 2)
            weight_source = "portfolio_json"
        elif total_cap is not None and total_cap > 0 and market_value is not None:
            weight_pct = round((market_value / total_cap) * 100.0, 2)
            weight_source = "paper_market_value_of_total_capital"
        else:
            weight_pct = None
            weight_source = ""
            flags.append("WEIGHT_UNKNOWN")
        open_pos = [r for r in pos_members if (_num(r.get("qty")) or 0) > 0]
        if open_pos and all(r.get("pnl_pct") is not None for r in open_pos):
            c_sum = sum(float(r.get("cost_basis_i") or 0.0) for r in open_pos if r.get("cost_basis_i") is not None)
            return_pct = round(sum(float(r.get("cost_basis_i") or 0.0) * float(r["pnl_pct"]) for r in open_pos) / c_sum, 2) if c_sum > 0 else None
        else:
            return_pct = None
        if open_pos and all(r.get("bench_ret_pct") is not None for r in open_pos):
            c_sum = sum(float(r.get("cost_basis_i") or 0.0) for r in open_pos if r.get("cost_basis_i") is not None)
            bench_ret = round(sum(float(r.get("cost_basis_i") or 0.0) * float(r["bench_ret_pct"]) for r in open_pos) / c_sum, 2) if c_sum > 0 else None
        else:
            bench_ret = None
        alpha = round(return_pct - bench_ret, 2) if (return_pct is not None and bench_ret is not None) else None
        ev: dict[str, Any] = {}
        if thesis is not None:
            cache = ev_cache if isinstance(ev_cache, dict) else {}
            ev = cache.get(tid) or {}
            if not ev:
                t_ticker = str(thesis.get("ticker") or "").strip().upper()
                chosen_ltp: float | None = None
                for r in sorted(pos_members, key=lambda x: str(x.get("ticker") or "")):
                    if str(r.get("ticker") or "").upper() == t_ticker and _num(r.get("ltp")) is not None:
                        chosen_ltp = float(_num(r.get("ltp")))
                        break
                if chosen_ltp is None and t_ticker in (ltp_overrides or {}):
                    chosen_ltp = _num((ltp_overrides or {}).get(t_ticker))
                ev = compute_thesis_evs([thesis], {t_ticker: chosen_ltp}).get(tid, {})
                if chosen_ltp is None:
                    flags.append("EV_LTP_MISSING")
        ev_status = str(ev.get("status") or ("INCOMPLETE" if thesis is None else ""))
        expected_ret = _r2(_num(ev.get("ev_return_pct"))) if ev_status == "OK" else None
        downside = None
        if isinstance(ev.get("ev"), dict):
            downside = _num(ev["ev"].get("downside_pct"))
        row = {
            "thesis_id": tid,
            "tickers": tickers,
            "thesis_status": status,
            "status_source": status_source,
            "link_basis": g["basis"],
            "horizon": str((thesis or {}).get("horizon") or ""),
            "in_portfolio": any(tk in holdings for tk in tickers),
            "weight_pct": weight_pct,
            "weight_source": weight_source,
            "cost_basis_inr": cost_basis,
            "market_value_inr": market_value,
            "unrealized_pnl_inr": unrealized,
            "realized_pnl_inr": realized,
            "return_pct": return_pct,
            "bench_ret_pct": bench_ret,
            "alpha_vs_nifty500_proxy_pct": alpha,
            "expected_return_pct": expected_ret,
            "ev_status": ev_status,
            "ev_confidence": str(ev.get("ev_confidence") or ""),
            "horizon_days": ev.get("horizon_days"),
            "scenario_downside_pct": downside,
            "flags": list(dict.fromkeys(flags)),
        }
        out_rows.append(row)
        flags_all.extend(row["flags"])

    by_status: dict[str, int] = {}
    for r in out_rows:
        st = r.get("thesis_status") or "UNKNOWN"
        by_status[st] = by_status.get(st, 0) + 1
    linked_positions = sum(1 for r in rows if isinstance(r, dict) and not r.get("excluded_from_paper_book") and str(r.get("ticker") or "").upper() not in set(unlinked))
    rollup = {
        "by_status": by_status,
        "linked_positions": linked_positions,
        "unlinked_positions": unlinked,
        "unknown_thesis_ids": unknown_tids,
    }
    return {"theses": out_rows, "thesis_rollup": rollup, "issues": list(dict.fromkeys(flags_all)), "benchmark": benchmark}


def _row_tickers(r: dict[str, Any]) -> list[str]:
    return [str(x) for x in (r.get("tickers") or []) if x] or [str(r.get("thesis_id") or "")]


def aggregate_expected_return(theses_rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Weighted scenario EV by horizon bucket; never blends horizons or hides unknown weights."""
    rows = [r for r in (theses_rows or []) if isinstance(r, dict)]
    if not rows:
        return {"status": "NO_THESES", "expected_return_pct": None, "by_horizon": {}, "missing_tickers": []}
    def _has_weight(r: dict[str, Any]) -> bool:
        w = _num(r.get("weight_pct"))
        return w is not None and w > 0
    weighted = [r for r in rows if _has_weight(r)]
    unweighted = [r for r in rows if not _has_weight(r)]
    unweighted_tickers = sorted({t for r in unweighted for t in _row_tickers(r) if t})
    if not weighted:
        return {"status": "NO_WEIGHTS", "expected_return_pct": None, "by_horizon": {},
                "missing_tickers": unweighted_tickers, "unweighted_tickers": unweighted_tickers}
    buckets: dict[str, list[dict[str, Any]]] = {}
    for r in weighted:
        h = r.get("horizon_days")
        key = str(h) if h is not None and str(h) != "" else "unknown"
        buckets.setdefault(key, []).append(r)
    by_horizon: dict[str, Any] = {}
    for hkey, items in sorted(buckets.items()):
        covered_idx = {
            i for i, r in enumerate(items)
            if str(r.get("ev_status") or "").upper() == "OK" and _num(r.get("expected_return_pct")) is not None
        }
        covered = [r for i, r in enumerate(items) if i in covered_idx]
        missing: list[str] = []
        for i, r in enumerate(items):
            if i not in covered_idx:
                missing.extend(_row_tickers(r))
        w_cov = sum(float(_num(r.get("weight_pct")) or 0.0) for r in covered)
        w_all = sum(float(_num(r.get("weight_pct")) or 0.0) for r in items)
        val = round(sum(float(_num(r.get("weight_pct")) or 0.0) * float(_num(r.get("expected_return_pct")) or 0.0) for r in covered) / w_cov, 2) if w_cov > 0 else None
        by_horizon[hkey] = {
            "expected_return_pct": val,
            "weight_pct": round(w_all, 2),
            "covered_weight_pct": round(w_cov, 2),
            "missing_ev_tickers": missing,
            "status": "OK" if covered and len(covered) == len(items) else "INCOMPLETE",
        }
    if unweighted:
        status = "INCOMPLETE"
        expected = None
    elif "unknown" in by_horizon:
        status = "INCOMPLETE"
        expected = None
    elif len(by_horizon) > 1:
        status = "MIXED_HORIZONS"
        expected = None
    elif len(by_horizon) == 1:
        only = next(iter(by_horizon.values()))
        status = only["status"]
        expected = only["expected_return_pct"] if status == "OK" else None
    else:
        status = "NO_WEIGHTS"
        expected = None
    missing_all = sorted({t for b in by_horizon.values() for t in b.get("missing_ev_tickers") or [] if t} | set(unweighted_tickers))
    return {
        "status": status, "expected_return_pct": expected, "by_horizon": by_horizon,
        "missing_tickers": missing_all, "unweighted_tickers": unweighted_tickers,
    }


def scenario_heat(theses_rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Advisory worst-case scenario downside heat (% of portfolio); never feeds caps."""
    rows = [r for r in (theses_rows or []) if isinstance(r, dict)]
    def _has_weight(r: dict[str, Any]) -> bool:
        w = _num(r.get("weight_pct"))
        return w is not None and w > 0
    weighted = [r for r in rows if _has_weight(r)]
    unweighted = [r for r in rows if not _has_weight(r)]
    if not weighted:
        missing = sorted({t for r in unweighted for t in _row_tickers(r) if t})
        return {"status": "NO_EV" if not rows else "NO_WEIGHTS", "scenario_heat_pct": None, "missing_tickers": missing}
    missing: list[str] = []
    total = 0.0
    for r in weighted:
        ds = _num(r.get("scenario_downside_pct"))
        if str(r.get("ev_status") or "").upper() != "OK" or ds is None:
            missing.extend(_row_tickers(r))
            continue
        total += (float(_num(r.get("weight_pct")) or 0.0) / 100.0) * max(0.0, -ds)
    for r in unweighted:
        missing.extend(_row_tickers(r))
    if missing:
        return {"status": "INCOMPLETE", "scenario_heat_pct": None, "missing_tickers": sorted(set(x for x in missing if x))}
    return {"status": "OK", "scenario_heat_pct": round(total, 2), "missing_tickers": []}


def portfolio_heat_breakdown(portfolio: dict[str, Any] | None) -> dict[str, Any]:
    pf = portfolio if isinstance(portfolio, dict) else {}
    rows = []
    missing: list[str] = []
    total = 0.0
    for h in pf.get("holdings") or []:
        if not isinstance(h, dict):
            continue
        tk = str(h.get("ticker") or "").upper()
        w = _num(h.get("weight_pct"))
        risk = _num(h.get("risk_pct"))
        contrib = round(w * risk / 100.0, 4) if (w is not None and risk is not None and w > 0 and 0 < risk <= 100) else None
        if w is not None and w > 0:
            if contrib is None:
                missing.append(tk)
            else:
                total += contrib
        rows.append({"ticker": tk, "weight_pct": w, "risk_pct": risk, "heat_contrib_pct": contrib})
    expected = _num(pf.get("open_heat_pct"))
    matches = (not missing) and expected is not None and abs(round(total, 2) - round(expected, 2)) <= 0.01
    return {"holdings": rows, "heat_missing_tickers": missing, "computed_heat_pct": round(total, 2) if not missing else None,
            "open_heat_pct": expected, "heat_incomplete": bool(pf.get("heat_incomplete")), "sum_matches_loader": bool(matches)}


def exposure_groups(
    portfolio: dict[str, Any] | None,
    positions: list[dict[str, Any]] | None,
    *,
    total_capital_inr: float | None = None,
) -> dict[str, Any]:
    pf = portfolio if isinstance(portfolio, dict) else {}
    total_cap = _num(total_capital_inr if total_capital_inr is not None else pf.get("total_capital_inr"))
    holdings = pf.get("holdings_by_ticker") if isinstance(pf.get("holdings_by_ticker"), dict) else {}
    bench_by_sector: dict[str, float] = {}
    bench_by_cluster: dict[str, float] = {}
    paper_rows = [r for r in (positions or []) if isinstance(r, dict) and not r.get("excluded_from_paper_book") and (_num(r.get("qty")) or 0) > 0]
    bench_priced = bool(paper_rows) and all(_num(r.get("market_value_i")) is not None for r in paper_rows)
    combined_complete = bool(total_cap is not None and total_cap > 0 and bench_priced)
    flags: list[str] = []
    if paper_rows and total_cap is not None and not bench_priced:
        flags.append("COMBINED_WEIGHT_INCOMPLETE")
    overlap: set[str] = set()
    overlap_by_sector: dict[str, list[str]] = {}
    overlap_by_cluster: dict[str, list[str]] = {}
    for r in paper_rows:
        tk = str(r.get("ticker") or "").upper()
        sec = str(r.get("sector") or (holdings.get(tk) or {}).get("sector") or "").strip().upper()
        if not sec and tk in holdings:
            sec = str(holdings[tk].get("sector") or "").upper()
        grp = str((holdings.get(tk) or {}).get("correlation_group") or portfolio_mod.sector_cluster(sec)).upper()
        if tk in holdings:
            overlap.add(tk)
            if sec:
                overlap_by_sector.setdefault(sec, [])
                if tk not in overlap_by_sector[sec]:
                    overlap_by_sector[sec].append(tk)
            overlap_by_cluster.setdefault(grp, [])
            if tk not in overlap_by_cluster[grp]:
                overlap_by_cluster[grp].append(tk)
            # Same ticker in portfolio.json and paper ledger: count exposure once (holding weight).
            continue
        if not combined_complete:
            continue
        w = round((float(r.get("market_value_i") or 0.0) / total_cap) * 100.0, 2)
        if sec:
            bench_by_sector[sec] = bench_by_sector.get(sec, 0.0) + w
        bench_by_cluster[grp] = bench_by_cluster.get(grp, 0.0) + w
    if overlap:
        flags.append("OVERLAP_TICKER")
    groups_out: list[dict[str, Any]] = []
    max_sec = float(pf.get("max_sector_weight_pct") or portfolio_mod.DEFAULT_MAX_SECTOR_WEIGHT_PCT)
    max_cluster = float(pf.get("max_correlation_cluster_pct") or portfolio_mod.DEFAULT_MAX_CLUSTER_WEIGHT_PCT)
    for kind, weights, cap in (
        ("sector", pf.get("sector_weights_pct") or {}, max_sec),
        ("correlation_group", pf.get("cluster_weights_pct") or {}, max_cluster),
    ):
        keys = sorted(set(weights.keys()) | set((bench_by_sector if kind == "sector" else bench_by_cluster).keys()))
        for k in keys:
            w = round(float(weights.get(k) or 0.0), 2)
            bw = round(float((bench_by_sector if kind == "sector" else bench_by_cluster).get(k) or 0.0), 2) if combined_complete else None
            combined = round(w + bw, 2) if bw is not None else None
            status = "BREACH" if w > cap else ("NEAR" if w >= 0.85 * cap else "OK")
            combined_status = None
            combined_room = None
            if combined is not None:
                combined_status = "BREACH" if combined > cap else ("NEAR" if combined >= 0.85 * cap else "OK")
                combined_room = round(max(0.0, cap - combined), 2)
            group_overlap = sorted((overlap_by_sector if kind == "sector" else overlap_by_cluster).get(k, []))
            groups_out.append({
                "kind": kind, "group": k, "weight_pct": w, "cap_pct": cap,
                "room_pct": round(max(0.0, cap - w), 2), "status": status,
                "paper_bench_weight_pct": bw, "combined_pct": combined,
                "combined_status": combined_status, "combined_room_pct": combined_room,
                "deduped_tickers": group_overlap,
            })
    return {"status": "OK" if combined_complete or not paper_rows else "INCOMPLETE", "groups": groups_out, "flags": list(dict.fromkeys(flags))}


def cap_breaches(
    portfolio: dict[str, Any] | None,
    *,
    regime: dict[str, Any] | None = None,
    market_pulse: dict[str, Any] | None = None,
) -> dict[str, Any]:
    pf = portfolio if isinstance(portfolio, dict) else {}
    breaches: list[dict[str, Any]] = []
    max_sec = float(pf.get("max_sector_weight_pct") or portfolio_mod.DEFAULT_MAX_SECTOR_WEIGHT_PCT)
    max_cluster = float(pf.get("max_correlation_cluster_pct") or portfolio_mod.DEFAULT_MAX_CLUSTER_WEIGHT_PCT)
    max_single = float(pf.get("max_single_weight_pct") or portfolio_mod.DEFAULT_MAX_SINGLE_WEIGHT_PCT)
    max_heat = float(pf.get("max_portfolio_heat_pct") or portfolio_mod.DEFAULT_MAX_PORTFOLIO_HEAT_PCT)
    max_pos = int(pf.get("max_positions") or portfolio_mod.DEFAULT_MAX_POSITIONS)
    min_cash = float(pf.get("min_cash_pct") or portfolio_mod.DEFAULT_MIN_CASH_PCT)
    for sec, w in (pf.get("sector_weights_pct") or {}).items():
        if _num(w) is not None and float(_num(w)) > max_sec:
            breaches.append({"kind": "sector", "key": str(sec), "value": round(float(_num(w)), 2), "cap": max_sec, "detail": f"sector {sec} above cap"})
    for grp, w in (pf.get("cluster_weights_pct") or {}).items():
        if _num(w) is not None and float(_num(w)) > max_cluster:
            breaches.append({"kind": "cluster", "key": str(grp), "value": round(float(_num(w)), 2), "cap": max_cluster, "detail": f"cluster {grp} above cap"})
    for tk, w in (pf.get("holding_weights_pct") or {}).items():
        if _num(w) is not None and float(_num(w)) > max_single:
            breaches.append({"kind": "single", "key": str(tk), "value": round(float(_num(w)), 2), "cap": max_single, "detail": f"single holding {tk} above cap"})
    heat = _num(pf.get("open_heat_pct"))
    if heat is not None and not pf.get("heat_incomplete") and heat > max_heat:
        breaches.append({"kind": "heat", "key": "open_heat_pct", "value": round(heat, 2), "cap": max_heat, "detail": "open portfolio heat above cap"})
    held = int(pf.get("held_count") or 0)
    if held > max_pos:
        breaches.append({"kind": "positions", "key": "held_count", "value": held, "cap": max_pos, "detail": "holdings above max positions"})
    cash = _num(pf.get("cash_pct"))
    if cash is not None and cash < min_cash:
        breaches.append({"kind": "cash", "key": "cash_pct", "value": round(cash, 2), "cap": min_cash, "detail": "cash below floor"})
    max_gross = portfolio_mod.max_gross_exposure_pct(pf, regime, market_pulse)
    invested = _num(pf.get("invested_pct"))
    if invested is not None and invested > max_gross:
        breaches.append({"kind": "gross", "key": "invested_pct", "value": round(invested, 2), "cap": max_gross, "detail": "invested above regime gross cap"})
    return {
        "breaches": breaches,
        "kill_switch": portfolio_mod.evaluate_portfolio_kill_switch(pf, regime, market_pulse),
        "max_gross_exposure_pct": max_gross,
    }


def build_portfolio_overview(
    portfolio: dict[str, Any] | None,
    bench_book: dict[str, Any] | None,
    theses: list[dict[str, Any]] | None,
    *,
    benchmark_ctx: dict[str, Any] | None = None,
    regime: dict[str, Any] | None = None,
    market_pulse: dict[str, Any] | None = None,
    as_of: str | None = None,
    tickers: list[str] | None = None,
    ltp_overrides: dict[str, Any] | None = None,
    validation_gate: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Pure composition of paper/real book, thesis attribution, heat, caps and validation reuse."""
    pf = portfolio if isinstance(portfolio, dict) else portfolio_mod.load_portfolio()
    book = bench_book if isinstance(bench_book, dict) else {}
    positions = list(book.get("positions") or [])
    if tickers:
        wanted = {str(t).strip().upper() for t in tickers if str(t).strip()}
        positions = [r for r in positions if isinstance(r, dict) and str(r.get("ticker") or "").upper() in wanted]
    fills = book.get("fills")
    tables = book.get("tables") if isinstance(book.get("tables"), dict) else {}
    if tables.get("position_fills") is False:
        fills = None
    benchmark = _benchmark_inputs(benchmark_ctx)
    as_of_s = str(as_of or date.today().isoformat())[:10]
    book_summary = paper_book_summary(
        positions,
        fills=fills,
        portfolio=pf,
        benchmark_ctx=benchmark,
        ltp_overrides=ltp_overrides,
        as_of=as_of_s,
        fills_truncated=bool(book.get("fills_truncated")),
        validation_gate=validation_gate,
    )
    rows = book_summary["positions"]
    attribution = thesis_attribution(
        rows,
        [t for t in (theses or []) if isinstance(t, dict)],
        portfolio=pf,
        benchmark_ctx=benchmark,
        ltp_overrides=ltp_overrides,
        fills=fills,
    )
    # Additive per-position thesis EV enrichment for the API rows (never overwrites existing P&L fields).
    thesis_rows = attribution["theses"]
    row_by_ticker = {r["ticker"]: r for r in rows}
    for tr in thesis_rows:
        for tk in tr.get("tickers") or []:
            r = row_by_ticker.get(tk)
            if r is not None and r.get("thesis_id") == tr.get("thesis_id"):
                r["thesis_expected_return_pct"] = tr.get("expected_return_pct")
                r["thesis_ev_status"] = tr.get("ev_status")
                r["thesis_weight_pct"] = tr.get("weight_pct")
                r["weight_source"] = tr.get("weight_source")
    agg = aggregate_expected_return(thesis_rows)
    heat = scenario_heat(thesis_rows)
    heat_breakdown = portfolio_heat_breakdown(pf)
    groups = exposure_groups(pf, rows)
    caps = cap_breaches(pf, regime=regime, market_pulse=market_pulse)
    errors: list[str] = []
    for e in pf.get("errors") or []:
        errors.append(f"portfolio.json: {e}")
    for e in book.get("errors") or []:
        errors.append(f"bench: {e}")
    gate_errors = ((book_summary.get("validation_reuse") or {}).get("maturing_gate") or {}).get("errors") or []
    for e in gate_errors:
        errors.append(f"validation_gate: {e}")
    warnings: list[str] = []
    if benchmark.get("warning"):
        warnings.append(str(benchmark["warning"]))
    for e in benchmark.get("errors") or []:
        warnings.append(f"benchmark: {e}")
    for f in book_summary.get("flags") or []:
        warnings.append(str(f))
    status = "OK"
    if not pf.get("configured") and not rows:
        status = "UNCONFIGURED"
    else:
        if not book_summary["paper_book"].get("cost_complete") or not book_summary["paper_book"].get("pricing_complete"):
            status = "INCOMPLETE"
        if book.get("errors"):
            status = "INCOMPLETE"
    return {
        "status": status,
        "as_of": as_of_s,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "benchmark": benchmark,
        "paper_book": book_summary["paper_book"],
        "real_book_excluded": book_summary["real_book_excluded"],
        "positions": rows,
        "theses": thesis_rows,
        "thesis_rollup": attribution["thesis_rollup"],
        "portfolio": {
            "configured": bool(pf.get("configured")),
            "total_capital_inr": pf.get("total_capital_inr"),
            "invested_pct": pf.get("invested_pct"),
            "cash_pct": pf.get("cash_pct"),
            "sector_weights_pct": pf.get("sector_weights_pct") or {},
            "cluster_weights_pct": pf.get("cluster_weights_pct") or {},
            "groups": groups["groups"],
            "group_flags": groups["flags"],
            "open_heat_pct": pf.get("open_heat_pct"),
            "heat_incomplete": bool(pf.get("heat_incomplete")),
            "heat_missing_tickers": heat_breakdown.get("heat_missing_tickers") or [],
            "max_portfolio_heat_pct": pf.get("max_portfolio_heat_pct"),
            "max_sector_weight_pct": pf.get("max_sector_weight_pct"),
            "max_correlation_cluster_pct": pf.get("max_correlation_cluster_pct"),
            "max_single_weight_pct": pf.get("max_single_weight_pct"),
            "expected_return_pct": agg.get("expected_return_pct"),
            "expected_return_status": agg.get("status"),
            "expected_return_by_horizon": agg.get("by_horizon") or {},
            "scenario_heat_pct": heat.get("scenario_heat_pct"),
            "scenario_heat_status": heat.get("status"),
            "scenario_heat_missing_tickers": heat.get("missing_tickers") or [],
            "cap_breaches": caps["breaches"],
            "kill_switch": caps["kill_switch"],
            "max_gross_exposure_pct": caps["max_gross_exposure_pct"],
            "regime_inputs_available": bool(regime or market_pulse),
        },
        "validation_reuse": book_summary["validation_reuse"],
        "inputs": {
            "portfolio_path": Path(str(pf.get("path") or "")).name,
            "bench_positions": len(positions),
            "fills": len(fills or []),
            "theses": len(theses or []),
            "fills_truncated": bool(book.get("fills_truncated")),
        },
        "errors": errors,
        "warnings": list(dict.fromkeys(warnings)),
    }
