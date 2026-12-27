"""Local real-portfolio loader & exposure calculator for deterministic sizing.

Honesty contract:
- Reads ONLY the user's local, gitignored `data/portfolio.json`.
- Never fabricates holdings, cash balances, or drawdowns when unconfigured.
- When `data/portfolio.json` is absent or empty, `configured=False` and all
  unprovided balance/drawdown fields remain `None`.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

DEFAULT_PORTFOLIO_PATH = Path(__file__).resolve().parents[2] / "data" / "portfolio.json"

DEFAULT_RISK_PER_TRADE_PCT = 0.75
DEFAULT_MAX_SINGLE_WEIGHT_PCT = 10.0
DEFAULT_MAX_SECTOR_WEIGHT_PCT = 25.0
DEFAULT_MAX_POSITIONS = 15
DEFAULT_MIN_CASH_PCT = 10.0


def _opt_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        out = float(val)
    except (TypeError, ValueError):
        return None
    return out if out == out else None  # reject NaN


def _opt_int(val: Any) -> int | None:
    f = _opt_float(val)
    return int(f) if f is not None else None


def _empty_portfolio(path: Path, errors: list[str] | None = None) -> dict[str, Any]:
    return {
        "configured": False,
        "path": str(path),
        "total_capital_inr": None,
        "cash_pct": None,
        "deployable_cash_pct": None,
        "current_drawdown_pct": None,
        "invested_pct": None,
        "risk_per_trade_pct": DEFAULT_RISK_PER_TRADE_PCT,
        "max_single_weight_pct": DEFAULT_MAX_SINGLE_WEIGHT_PCT,
        "max_sector_weight_pct": DEFAULT_MAX_SECTOR_WEIGHT_PCT,
        "max_positions": DEFAULT_MAX_POSITIONS,
        "min_cash_pct": DEFAULT_MIN_CASH_PCT,
        "holdings": [],
        "held_count": 0,
        "held_tickers": [],
        "holding_weights_pct": {},
        "sector_weights_pct": {},
        "errors": list(errors or []),
    }


def load_portfolio(path: Path | str | None = None) -> dict[str, Any]:
    """Load and validate local `data/portfolio.json` without inventing missing fields."""
    fp = Path(path) if path is not None else DEFAULT_PORTFOLIO_PATH
    if not fp.exists():
        return _empty_portfolio(fp)

    try:
        raw = json.loads(fp.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log.warning("Failed to read portfolio file %s: %s", fp, exc)
        return _empty_portfolio(fp, errors=[f"Failed to parse {fp.name}: {exc}"])

    if not isinstance(raw, dict):
        return _empty_portfolio(fp, errors=[f"{fp.name} must contain a JSON object"])

    errors: list[str] = []
    total_cap = _opt_float(raw.get("total_capital_inr"))
    if total_cap is not None and total_cap <= 0:
        errors.append("total_capital_inr must be > 0; ignoring")
        total_cap = None

    risk_pt = _opt_float(raw.get("risk_per_trade_pct"))
    if risk_pt is None or not (0.05 <= risk_pt <= 5.0):
        risk_pt = DEFAULT_RISK_PER_TRADE_PCT

    max_single = _opt_float(raw.get("max_single_weight_pct"))
    if max_single is None or not (1.0 <= max_single <= 50.0):
        max_single = DEFAULT_MAX_SINGLE_WEIGHT_PCT

    max_sector = _opt_float(raw.get("max_sector_weight_pct"))
    if max_sector is None or not (5.0 <= max_sector <= 100.0):
        max_sector = DEFAULT_MAX_SECTOR_WEIGHT_PCT

    max_pos = _opt_int(raw.get("max_positions"))
    if max_pos is None or max_pos < 1:
        max_pos = DEFAULT_MAX_POSITIONS

    min_cash = _opt_float(raw.get("min_cash_pct"))
    if min_cash is None or not (0.0 <= min_cash <= 95.0):
        min_cash = DEFAULT_MIN_CASH_PCT

    drawdown = _opt_float(raw.get("current_drawdown_pct"))
    if drawdown is not None:
        drawdown = max(0.0, min(100.0, abs(drawdown)))

    raw_holdings = raw.get("holdings")
    if not isinstance(raw_holdings, list):
        raw_holdings = []

    holdings: list[dict[str, Any]] = []
    holding_weights: dict[str, float] = {}
    sector_weights: dict[str, float] = {}
    held_tickers: list[str] = []
    all_weights_known = True
    invested_sum = 0.0

    for item in raw_holdings:
        if not isinstance(item, dict):
            continue
        tk = str(item.get("ticker") or "").strip().upper()
        if not tk:
            continue
        sec = str(item.get("sector") or "").strip().upper()
        wt = _opt_float(item.get("weight_pct"))
        val_inr = _opt_float(item.get("value_inr"))
        if wt is None and val_inr is not None and total_cap is not None and total_cap > 0:
            wt = round((val_inr / total_cap) * 100.0, 2)
        if wt is not None and wt >= 0:
            holding_weights[tk] = round(holding_weights.get(tk, 0.0) + wt, 2)
            invested_sum += wt
            if sec:
                sector_weights[sec] = round(sector_weights.get(sec, 0.0) + wt, 2)
        else:
            all_weights_known = False
        if tk not in held_tickers:
            held_tickers.append(tk)
        holdings.append(
            {
                "ticker": tk,
                "sector": sec,
                "weight_pct": round(wt, 2) if wt is not None else None,
                "avg_price": _opt_float(item.get("avg_price")),
                "qty": _opt_float(item.get("qty")),
                "value_inr": val_inr,
            }
        )

    invested_pct: float | None = None
    if holdings and all_weights_known:
        invested_pct = round(invested_sum, 2)
    elif not holdings and _opt_float(raw.get("cash_pct")) is not None:
        invested_pct = round(max(0.0, 100.0 - float(raw["cash_pct"])), 2)

    cash_pct = _opt_float(raw.get("cash_pct"))
    if cash_pct is not None:
        cash_pct = round(max(0.0, min(100.0, cash_pct)), 2)
    elif holdings and all_weights_known:
        cash_pct = round(max(0.0, 100.0 - invested_sum), 2)

    deployable_cash: float | None = None
    if cash_pct is not None:
        deployable_cash = round(max(0.0, cash_pct - min_cash), 2)

    configured = bool(holdings or cash_pct is not None or drawdown is not None or total_cap is not None)

    return {
        "configured": configured,
        "path": str(fp),
        "total_capital_inr": total_cap,
        "cash_pct": cash_pct,
        "deployable_cash_pct": deployable_cash,
        "current_drawdown_pct": drawdown,
        "invested_pct": invested_pct,
        "risk_per_trade_pct": risk_pt,
        "max_single_weight_pct": max_single,
        "max_sector_weight_pct": max_sector,
        "max_positions": max_pos,
        "min_cash_pct": min_cash,
        "holdings": holdings,
        "held_count": len(held_tickers),
        "held_tickers": held_tickers,
        "holding_weights_pct": holding_weights,
        "sector_weights_pct": sector_weights,
        "errors": errors,
    }


def get_ticker_portfolio_context(
    ticker: str,
    sector: str = "",
    portfolio: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build per-ticker real exposure context merged into `bundle['book_context']`."""
    p = portfolio if portfolio is not None else load_portfolio()
    tk = str(ticker or "").strip().upper()
    sec = str(sector or "").strip().upper()
    configured = bool(p.get("configured"))

    already_held = tk in set(p.get("held_tickers") or [])
    cur_wt = (p.get("holding_weights_pct") or {}).get(tk) if already_held else (0.0 if configured else None)

    sec_wt: float | None = None
    sec_room: float | None = None
    max_sec = float(p.get("max_sector_weight_pct") or DEFAULT_MAX_SECTOR_WEIGHT_PCT)
    if configured and sec:
        sec_wt = round(float((p.get("sector_weights_pct") or {}).get(sec, 0.0)), 2)
        sec_room = round(max(0.0, max_sec - sec_wt), 2)

    return {
        "portfolio_configured": configured,
        "already_held": already_held,
        "held_count": int(p.get("held_count") or 0),
        "max_positions": int(p.get("max_positions") or DEFAULT_MAX_POSITIONS),
        "current_weight_pct": cur_wt,
        "sector_weight_pct": sec_wt,
        "max_sector_weight_pct": max_sec,
        "sector_room_pct": sec_room,
        "cash_pct": p.get("cash_pct"),
        "min_cash_pct": float(p.get("min_cash_pct") or DEFAULT_MIN_CASH_PCT),
        "deployable_cash_pct": p.get("deployable_cash_pct"),
        "drawdown_pct": p.get("current_drawdown_pct"),
        "risk_per_trade_pct": float(p.get("risk_per_trade_pct") or DEFAULT_RISK_PER_TRADE_PCT),
        "max_single_weight_pct": float(p.get("max_single_weight_pct") or DEFAULT_MAX_SINGLE_WEIGHT_PCT),
    }


def format_portfolio_summary(portfolio: dict[str, Any] | None = None) -> str:
    """One-line human-readable status string for reports and CLI logs."""
    p = portfolio if portfolio is not None else load_portfolio()
    if not p.get("configured"):
        return "Not configured (copy portfolio.example.json -> data/portfolio.json for real caps)"
    bits = [f"{int(p.get('held_count') or 0)}/{int(p.get('max_positions') or DEFAULT_MAX_POSITIONS)} holding(s)"]
    if p.get("cash_pct") is not None:
        bits.append(f"Cash {p['cash_pct']:.1f}% (deployable {p.get('deployable_cash_pct', 0.0):.1f}%)")
    if p.get("current_drawdown_pct") is not None:
        bits.append(f"Drawdown {p['current_drawdown_pct']:.1f}%")
    secs = p.get("sector_weights_pct") or {}
    if secs:
        top_sec, top_wt = max(secs.items(), key=lambda kv: kv[1])
        bits.append(f"Top sector {top_sec} {top_wt:.1f}%/{p['max_sector_weight_pct']:.0f}%")
    return " | ".join(bits)
