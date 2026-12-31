"""Walk-forward out-of-sample portfolio backtest engine (deterministic, zero tokens).

Honest limits:
- Fixed-rule walk-forward: early signals are a warm-up split; no parameter fitting,
  so OOS windows are genuinely out-of-sample by date.
- Next-open fills, stop/target intrabar logic with gap-open handling, full Indian
  delivery charges + spread/sqrt-participation slippage, liquidity caps, sector &
  correlation-cluster caps, max positions, min cash.
- Rejection gates: ex-top-5% edge collapse, microcap/liquidity dependence,
  survivorship-unverified universe, lagged benchmark, insufficient trades.
"""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Any

import config
from tl_tools.core import costs, validation
from tl_tools.core.portfolio import sector_cluster

DEFAULT_LIMITS = {
    "max_positions": 15,
    "max_single_weight_pct": 10.0,
    "max_sector_weight_pct": 25.0,
    "max_cluster_weight_pct": 35.0,
    "min_cash_pct": 10.0,
    "max_adv_participation_pct": 5.0,
}


def _f(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        out = float(val)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _avg_tv_cr(candles: list[dict[str, Any]]) -> float | None:
    vals: list[float] = []
    for c in candles[-20:]:
        try:
            v = float(c.get("close")) * float(c.get("volume") or 0.0)
        except (TypeError, ValueError):
            continue
        if v > 0:
            vals.append(v)
    if not vals:
        return None
    return round((sum(vals) / len(vals)) / 1e7, 3)


def _prepare_trade(
    sig: dict[str, Any],
    candles: list[dict[str, Any]],
    *,
    horizon_bars: int,
) -> dict[str, Any] | None:
    date = str(sig.get("date") or "")[:10]
    if not date or not candles:
        return None
    idx = None
    for i, c in enumerate(candles):
        if str(c.get("date") or "")[:10] > date:
            idx = i
            break
    if idx is None:
        return None
    entry_bar = candles[idx]
    entry_ref = _f(entry_bar.get("open"))
    if entry_ref is None or entry_ref <= 0:
        return None
    stop_px = _f(sig.get("stop_px"))
    target_px = _f(sig.get("target_px"))
    exit_i = min(len(candles) - 1, idx + max(1, int(horizon_bars)) - 1)
    exit_bar = candles[exit_i]
    exit_ref = _f(exit_bar.get("close"))
    exit_reason = "horizon"
    # conservative: if both stop and target hit same bar, stop wins
    for j in range(idx, exit_i + 1):
        bar = candles[j]
        low = _f(bar.get("low"))
        high = _f(bar.get("high"))
        op = _f(bar.get("open"))
        if stop_px is not None and stop_px > 0:
            if (low is not None and low <= stop_px) or (op is not None and op <= stop_px):
                exit_ref = min(op, stop_px) if (op is not None and op < stop_px) else stop_px
                exit_i = j
                exit_bar = bar
                exit_reason = "stop"
                break
        if target_px is not None and target_px > 0:
            if (high is not None and high >= target_px) or (op is not None and op >= target_px):
                exit_ref = max(op, target_px) if (op is not None and op > target_px) else target_px
                exit_i = j
                exit_bar = bar
                exit_reason = "target"
                break
    if exit_ref is None or exit_ref <= 0:
        exit_ref = _f(candles[min(idx + max(1, horizon_bars) - 1, len(candles) - 1)].get("close"))
    if exit_ref is None or exit_ref <= 0:
        return None
    # MAE/MFE strictly between entry bar close and exit bar
    path = candles[idx : exit_i + 1]
    highs = [_f(c.get("high")) for c in path]
    lows = [_f(c.get("low")) for c in path]
    mfe = max(((h / entry_ref - 1.0) * 100.0) for h in highs if h is not None) if any(h is not None for h in highs) else None
    mae = min(((l / entry_ref - 1.0) * 100.0) for l in lows if l is not None) if any(l is not None for l in lows) else None
    return {
        "signal_date": date,
        "entry_idx": idx,
        "entry_date": str(entry_bar.get("date") or "")[:10],
        "entry_ref": entry_ref,
        "exit_date": str(candles[exit_i].get("date") or "")[:10],
        "exit_ref": exit_ref,
        "exit_reason": exit_reason,
        "bars_held": exit_i - idx + 1,
        "mfe_pct": round(max(0.0, mfe), 2) if mfe is not None else None,
        "mae_pct": round(min(0.0, mae), 2) if mae is not None else None,
        "horizon_exit_idx": exit_i,
    }


def evaluate_rejection_gates(
    trades: list[dict[str, Any]],
    metrics: dict[str, Any],
    *,
    benchmark_cagr_pct: float | None,
    benchmark_available: bool,
    universe_meta: dict[str, Any] | None,
    unpriced_signals: int = 0,
    min_trades: int = 10,
    min_adv_cr: float = 2.0,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cfg = {
        "min_trades": min_trades,
        "min_adv_cr": min_adv_cr,
        "max_microcap_share_pct": 20.0,
        "max_adv_missing_pct": 10.0,
        "max_top5_profit_share_pct": 50.0,
    }
    if config:
        cfg.update(config)
    hard_reasons: list[str] = []
    unverified_reasons: list[str] = []
    n = len(trades)
    if n < int(cfg["min_trades"]):
        unverified_reasons.append(f"INSUFFICIENT_TRADES({n}<{int(cfg['min_trades'])})")
    if n == 0:
        return {
            "verdict": "UNVERIFIED",
            "accepted": False,
            "reasons": unverified_reasons or ["NO_TRADES"],
            "hard_reasons": hard_reasons,
            "unverified_reasons": unverified_reasons,
        }
    # Ex-top-5% edge collapse
    k = max(1, int(math.ceil(0.05 * n)))
    ranked = sorted(trades, key=lambda t: float(t.get("net_return_pct") or 0.0), reverse=True)
    top_k = ranked[:k]
    rest = ranked[k:]
    ex_top5_mean = round(sum(float(t.get("net_return_pct") or 0.0) for t in rest) / len(rest), 3) if rest else None
    total_pos = sum(max(float(t.get("net_pnl") or 0.0), 0.0) for t in trades)
    top_pos = sum(max(float(t.get("net_pnl") or 0.0), 0.0) for t in top_k)
    top_share = round(100.0 * top_pos / total_pos, 1) if total_pos > 0 else None
    if ex_top5_mean is not None and ex_top5_mean <= 0.0:
        hard_reasons.append("EX_TOP5_EDGE_COLLAPSE")
    elif top_share is not None and top_share > float(cfg["max_top5_profit_share_pct"]):
        hard_reasons.append("EX_TOP5_EDGE_COLLAPSE")
    # Microcap / liquidity dependence
    advs = [t.get("adv_cr") for t in trades]
    missing = sum(1 for a in advs if a is None)
    micro = sum(1 for a in advs if a is not None and float(a) < float(cfg["min_adv_cr"]))
    micro_share = round(100.0 * micro / n, 1)
    missing_share = round(100.0 * missing / n, 1)
    if micro_share > float(cfg["max_microcap_share_pct"]):
        hard_reasons.append("MICROCAP_LIQUIDITY")
    if missing_share > float(cfg["max_adv_missing_pct"]):
        hard_reasons.append("LIQUIDITY_DATA_MISSING")
    liquid_trades = [
        t for t in trades if t.get("adv_cr") is not None and float(t.get("adv_cr")) >= float(cfg["min_adv_cr"])
    ]
    if liquid_trades:
        liq_mean = sum(float(t.get("net_return_pct") or 0.0) for t in liquid_trades) / len(liquid_trades)
        if liq_mean <= 0.0:
            hard_reasons.append("LIQUIDITY_EDGE_COLLAPSE")
    elif not ("MICROCAP_LIQUIDITY" in hard_reasons or "LIQUIDITY_DATA_MISSING" in hard_reasons):
        hard_reasons.append("LIQUIDITY_EDGE_COLLAPSE")
    # Survivorship verification
    um = universe_meta if isinstance(universe_meta, dict) else {}
    pit_ok = bool(um.get("is_point_in_time")) and bool(um.get("includes_delisted"))
    if not pit_ok:
        unverified_reasons.append("SURVIVORSHIP_UNVERIFIED")
    if int(unpriced_signals or 0) > 0:
        unverified_reasons.append(f"UNPRICED_SIGNALS({int(unpriced_signals)})")
    # Lagged benchmark
    excess = metrics.get("excess_cagr_pct") if isinstance(metrics, dict) else None
    if not benchmark_available or benchmark_cagr_pct is None:
        unverified_reasons.append("BENCHMARK_UNAVAILABLE")
    elif excess is not None and float(excess) <= 0.0:
        hard_reasons.append("LAGGED_BENCHMARK_NET")
    verdict = "REJECT" if hard_reasons else ("UNVERIFIED" if unverified_reasons else "PASS")
    reasons = hard_reasons + unverified_reasons
    return {
        "verdict": verdict,
        "accepted": verdict == "PASS",
        "reasons": reasons,
        "hard_reasons": hard_reasons,
        "unverified_reasons": unverified_reasons,
        "ex_top5_mean_net_pct": ex_top5_mean,
        "top5_profit_share_pct": top_share,
        "microcap_share_pct": micro_share,
        "adv_missing_pct": missing_share,
        "liquid_trade_count": len(liquid_trades),
        "liquid_mean_net_pct": round(sum(float(t.get("net_return_pct") or 0.0) for t in liquid_trades) / len(liquid_trades), 3) if liquid_trades else None,
    }


def run_walk_forward(
    signals: list[dict[str, Any]],
    candles_by_ticker: dict[str, list[dict[str, Any]]],
    benchmark_candles: list[dict[str, Any]],
    *,
    initial_capital: float = 1_000_000.0,
    adv_by_ticker: dict[str, float] | None = None,
    limits: dict[str, Any] | None = None,
    horizon_bars: int = 20,
    in_sample_fraction: float = 0.25,
    cost_model: dict[str, Any] | None = None,
    universe_meta: dict[str, Any] | None = None,
    min_trades: int = 10,
    min_adv_cr: float = 2.0,
    n_windows: int = 3,
    gate_config: dict[str, Any] | None = None,
    weight_pct_by_signal_key: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Simulate fixed-rule OOS portfolio with full costs and rejection gates."""
    lim = dict(DEFAULT_LIMITS)
    if limits:
        lim.update(limits)
    m = costs._model(cost_model)
    clean_signals = sorted(
        [s for s in (signals or []) if isinstance(s, dict) and s.get("date") and s.get("ticker")],
        key=lambda s: (str(s.get("date"))[:10], -float(_f(s.get("score") or s.get("conviction_score")) or 0.0), str(s.get("ticker")).upper()),
    )
    if not clean_signals:
        return {
            "verdict": "UNVERIFIED",
            "accepted": False,
            "reason": "NO_SIGNALS",
            "trades": [],
            "metrics": {},
            "gates": {"verdict": "UNVERIFIED", "reasons": ["NO_SIGNALS"]},
            "assumptions": {"cost_model": m},
            "windows": [],
            "errors": [],
        }
    signal_dates = sorted({str(s.get("date"))[:10] for s in clean_signals})
    if in_sample_fraction > 0 and len(signal_dates) > 1:
        split_idx = max(
            1,
            min(len(signal_dates) - 1, int(math.ceil(len(signal_dates) * max(0.0, min(0.8, in_sample_fraction))))),
        )
    else:
        split_idx = 0
    oos_start = signal_dates[split_idx]
    # Signals ON oos_start are included (strict > prior in-sample dates)
    oos_signals = [s for s in clean_signals if str(s.get("date"))[:10] >= oos_start]
    in_sample_excluded = len(clean_signals) - len(oos_signals)

    # Prepare candidate trade paths
    candidates_by_entry: dict[str, list[dict[str, Any]]] = defaultdict(list)
    unpriced = 0
    for sig in oos_signals:
        tk = str(sig.get("ticker")).strip().upper()
        candles = candles_by_ticker.get(tk) or []
        prep = _prepare_trade(sig, candles, horizon_bars=horizon_bars)
        if prep is None:
            unpriced += 1
            continue
        adv_cr = (adv_by_ticker or {}).get(tk)
        if adv_cr is None:
            adv_cr = _avg_tv_cr(candles)
        prep.update(
            {
                "ticker": tk,
                "sector": str(sig.get("sector") or "").strip().upper(),
                "score": _f(sig.get("score") or sig.get("conviction_score")) or 0.0,
                "adv_cr": adv_cr,
                "signal": sig,
            }
        )
        candidates_by_entry[prep["entry_date"]].append(prep)

    calendar = sorted({str(c.get("date"))[:10] for c in (benchmark_candles or [])})
    if not calendar:
        calendar = sorted({str(c.get("date"))[:10] for cs in candles_by_ticker.values() for c in cs if isinstance(c, dict) and c.get("date")})
    close_lookup: dict[str, dict[str, float]] = {}
    for tk, cs in candles_by_ticker.items():
        close_lookup[str(tk).upper()] = {str(c.get("date"))[:10]: float(c["close"]) for c in cs if isinstance(c, dict) and c.get("date") and _f(c.get("close"))}
    bench_lookup = {str(c.get("date"))[:10]: float(c["close"]) for c in (benchmark_candles or []) if isinstance(c, dict) and c.get("date") and _f(c.get("close"))}

    cash = float(initial_capital)
    equity = float(initial_capital)
    holdings: dict[str, dict[str, Any]] = {}
    executed: list[dict[str, Any]] = []
    skipped_limits = 0
    skipped_cash = 0
    skipped_zero_weight = 0
    target_wt_pct = min(
        float(lim["max_single_weight_pct"]),
        max(1.0, (100.0 - float(lim["min_cash_pct"])) / max(1, int(lim["max_positions"]))),
    )
    max_adv_frac = float(lim.get("max_adv_participation_pct", 5.0)) / 100.0
    # Ensure calendar covers all candidate entry/exit dates; when in-sample signals
    # were excluded, start the NAV/benchmark evaluation window at oos_start so the
    # portfolio does not sit in 0% idle cash during the excluded warm-up period.
    all_dates = sorted(set(calendar) | set(candidates_by_entry.keys()) | {c["exit_date"] for cs in candidates_by_entry.values() for c in cs})
    if in_sample_excluded > 0:
        oos_dates = [d for d in all_dates if d >= oos_start]
        if oos_dates:
            all_dates = oos_dates
    nav_points: list[tuple[str, float]] = []

    for date in all_dates:
        # 1. Exits
        for tk in list(holdings.keys()):
            h = holdings[tk]
            if h["exit_date"] > date:
                continue
            position_value = h["qty"] * h["exit_ref"]
            sell_charges = costs.compute_leg_charges(position_value, side="SELL", model=cost_model)
            proceeds = position_value - sell_charges["total"]
            cash += proceeds
            cost_basis = h["qty"] * h["entry_px"] + h["buy_charges"]["total"]
            net_pnl = proceeds - cost_basis
            net_ret = (net_pnl / cost_basis * 100.0) if cost_basis > 0 else 0.0
            gross_ret = ((h["exit_ref"] / h["entry_px"]) - 1.0) * 100.0
            executed.append(
                {
                    "ticker": tk,
                    "sector": h["sector"],
                    "cluster": h["cluster"],
                    "signal_date": h["signal_date"],
                    "entry_date": h["entry_date"],
                    "exit_date": h["exit_date"],
                    "entry_px": round(h["entry_px"], 4),
                    "exit_px": round(h["exit_ref"], 4),
                    "qty": round(h["qty"], 4),
                    "position_value_inr": round(h["position_value"], 2),
                    "buy_charges_inr": round(h["buy_charges"]["total"], 2),
                    "sell_charges_inr": round(sell_charges["total"], 2),
                    "gross_return_pct": round(gross_ret, 3),
                    "net_return_pct": round(net_ret, 3),
                    "net_pnl_inr": round(net_pnl, 2),
                    "adv_cr": h["adv_cr"],
                    "exit_reason": h["exit_reason"],
                    "bars_held": h["bars_held"],
                    "mfe_pct": h["mfe_pct"],
                    "mae_pct": h["mae_pct"],
                }
            )
            del holdings[tk]

        # 2. Entries at this date (candidate whose next-open entry date == date)
        todays = sorted(
            candidates_by_entry.get(date, []),
            key=lambda c: (-float(c["score"]), c["ticker"]),
        )
        for cand in todays:
            tk = cand["ticker"]
            if tk in holdings:
                skipped_limits += 1
                continue
            if len(holdings) >= int(lim["max_positions"]):
                skipped_limits += 1
                continue
            # mark-to-market equity
            inv_val = sum(h["qty"] * close_lookup.get(k, {}).get(date, h["entry_ref"]) for k, h in holdings.items())
            equity = cash + inv_val
            if equity <= 0:
                continue
            sector_used = sum(
                h["qty"] * close_lookup.get(k, {}).get(date, h["entry_ref"])
                for k, h in holdings.items() if h["sector"] == cand["sector"] and cand["sector"]
            )
            cluster = sector_cluster(cand["sector"]) if cand["sector"] else "UNKNOWN"
            cluster_used = sum(
                h["qty"] * close_lookup.get(k, {}).get(date, h["entry_ref"])
                for k, h in holdings.items() if h["cluster"] == cluster
            )
            min_cash_val = equity * float(lim["min_cash_pct"]) / 100.0
            cash_avail = max(0.0, cash - min_cash_val)
            if cash_avail <= 0:
                skipped_cash += 1
                continue
            desired_wt = target_wt_pct
            if isinstance(weight_pct_by_signal_key, dict):
                w_key = f"{cand.get('signal_date')}|{tk}"
                raw_w = weight_pct_by_signal_key.get(w_key)
                if raw_w is not None:
                    try:
                        desired_wt = max(0.0, min(float(lim["max_single_weight_pct"]), float(raw_w)))
                    except (TypeError, ValueError):
                        desired_wt = target_wt_pct
            if desired_wt <= 0:
                skipped_zero_weight += 1
                continue
            desired = equity * desired_wt / 100.0
            sec_room_val = max(0.0, equity * float(lim["max_sector_weight_pct"]) / 100.0 - sector_used) if cand["sector"] else desired
            clus_room_val = max(0.0, equity * float(lim["max_cluster_weight_pct"]) / 100.0 - cluster_used)
            adv_cr = cand["adv_cr"]
            adv_cap_val = (float(adv_cr) * 1e7 * max_adv_frac) if adv_cr is not None and float(adv_cr) > 0 else desired
            position_value = min(desired, cash_avail * 0.98, sec_room_val, clus_room_val, adv_cap_val)
            if position_value < equity * 0.005:
                skipped_limits += 1
                continue
            atr_pct = None
            try:
                candles_tk = candles_by_ticker.get(tk) or []
                # rough ATR% proxy from last 14 bars
                highs = [_f(c.get("high")) for c in candles_tk[-14:]]
                lows = [_f(c.get("low")) for c in candles_tk[-14:]]
                closes = [_f(c.get("close")) for c in candles_tk[-14:]]
                if highs and lows and closes and all(x is not None for x in highs + lows + closes) and closes[-1]:
                    trs = [(highs[i] - lows[i]) / closes[i] * 100.0 for i in range(len(closes))]
                    atr_pct = sum(trs) / len(trs)
            except Exception:
                atr_pct = None
            slip = costs.compute_slippage_bps(
                adv_inr=(float(adv_cr) * 1e7 if adv_cr is not None and float(adv_cr) > 0 else None),
                order_value_inr=position_value,
                atr_pct=atr_pct,
                model=cost_model,
            )
            entry_px = costs.apply_fill_price(cand["entry_ref"], "BUY", slip["total_bps"])
            qty = position_value / entry_px
            buy_charges = costs.compute_leg_charges(position_value, side="BUY", model=cost_model)
            total_debit = qty * entry_px + buy_charges["total"]
            if total_debit > cash:
                scale = cash / total_debit if total_debit > 0 else 0.0
                qty *= scale
                position_value *= scale
                buy_charges = costs.compute_leg_charges(position_value, side="BUY", model=cost_model)
                total_debit = qty * entry_px + buy_charges["total"]
            if qty <= 0 or total_debit <= 0:
                skipped_cash += 1
                continue
            cash -= total_debit
            holdings[tk] = {
                "qty": qty,
                "entry_px": entry_px,
                "entry_ref": cand["entry_ref"],
                "entry_date": cand["entry_date"],
                "exit_date": cand["exit_date"],
                "exit_ref": cand["exit_ref"],
                "exit_reason": cand["exit_reason"],
                "sector": cand["sector"],
                "cluster": cluster,
                "adv_cr": adv_cr,
                "signal_date": cand["signal_date"],
                "buy_charges": buy_charges,
                "position_value": position_value,
                "bars_held": cand["bars_held"],
                "mfe_pct": cand["mfe_pct"],
                "mae_pct": cand["mae_pct"],
                "slippage_bps": slip["total_bps"],
            }

        # 3. Daily NAV
        mv = sum(h["qty"] * close_lookup.get(k, {}).get(date, h["entry_ref"]) for k, h in holdings.items())
        nav_points.append((date, round(cash + mv, 2)))

    # Force-close any residual positions at last known close (defensive; exit_date <= last date normally)
    if holdings and all_dates:
        last_date = all_dates[-1]
        for tk, h in list(holdings.items()):
            px = close_lookup.get(tk, {}).get(last_date, h["exit_ref"])
            position_value = h["qty"] * px
            sell_charges = costs.compute_leg_charges(position_value, side="SELL", model=cost_model)
            proceeds = position_value - sell_charges["total"]
            cash += proceeds
            cost_basis = h["qty"] * h["entry_px"] + h["buy_charges"]["total"]
            net_pnl = proceeds - cost_basis
            executed.append(
                {
                    "ticker": tk,
                    "sector": h["sector"],
                    "cluster": h["cluster"],
                    "signal_date": h["signal_date"],
                    "entry_date": h["entry_date"],
                    "exit_date": last_date,
                    "entry_px": round(h["entry_px"], 4),
                    "exit_px": round(px, 4),
                    "qty": round(h["qty"], 4),
                    "position_value_inr": round(h["position_value"], 2),
                    "buy_charges_inr": round(h["buy_charges"]["total"], 2),
                    "sell_charges_inr": round(sell_charges["total"], 2),
                    "gross_return_pct": round((px / h["entry_px"] - 1.0) * 100.0, 3),
                    "net_return_pct": round(net_pnl / cost_basis * 100.0 if cost_basis > 0 else 0.0, 3),
                    "net_pnl_inr": round(net_pnl, 2),
                    "adv_cr": h["adv_cr"],
                    "exit_reason": "forced_close",
                    "bars_held": h["bars_held"],
                    "mfe_pct": h["mfe_pct"],
                    "mae_pct": h["mae_pct"],
                }
            )
            del holdings[tk]
        if nav_points:
            nav_points[-1] = (last_date, round(cash, 2))

    # Normalize NAV to 100 for metrics, benchmark points aligned to NAV dates
    nav100 = [(d, round((v / initial_capital) * 100.0, 4)) for d, v in nav_points if v > 0]
    bench_pts: list[tuple[str, float]] = []
    if benchmark_candles:
        base = None
        bmap = bench_lookup
        for d, _ in nav100:
            if base is None:
                # get nearest benchmark close on/before first nav date
                prior = [dd for dd in sorted(bmap) if dd <= d]
                base = bmap[prior[-1]] if prior else (bmap[sorted(bmap)[0]] if bmap else None)
            if base and base > 0:
                val = bmap.get(d)
                if val is None:
                    prior = [dd for dd in sorted(bmap) if dd <= d]
                    val = bmap[prior[-1]] if prior else base
                bench_pts.append((d, round(val / base * 100.0, 4)))
    metrics = validation.compute_portfolio_metrics(nav100, benchmark_points=bench_pts if bench_pts else None) if len(nav100) >= 2 else {"status": "INSUFFICIENT_DATA"}
    bench_cagr = metrics.get("benchmark_cagr_pct") if isinstance(metrics, dict) else None
    gates = evaluate_rejection_gates(
        executed,
        metrics,
        benchmark_cagr_pct=bench_cagr,
        benchmark_available=bool(bench_pts),
        universe_meta=universe_meta,
        unpriced_signals=unpriced,
        min_trades=min_trades,
        min_adv_cr=min_adv_cr,
        config=gate_config,
    )
    # Sequential OOS windows summary
    windows: list[dict[str, Any]] = []
    if executed and n_windows > 0:
        uniq_dates = sorted({t["exit_date"] for t in executed})
        chunks = max(1, min(int(n_windows), len(uniq_dates)))
        size = max(1, math.ceil(len(uniq_dates) / chunks))
        for i in range(0, len(uniq_dates), size):
            lo = uniq_dates[i]
            hi = uniq_dates[min(i + size - 1, len(uniq_dates) - 1)]
            wtrades = [t for t in executed if lo <= t["exit_date"] <= hi]
            if not wtrades:
                continue
            wins = sum(1 for t in wtrades if t["net_return_pct"] > 0)
            windows.append(
                {
                    "start": lo,
                    "end": hi,
                    "trades": len(wtrades),
                    "win_rate_pct": round(100.0 * wins / len(wtrades), 1),
                    "mean_net_return_pct": round(sum(t["net_return_pct"] for t in wtrades) / len(wtrades), 3),
                    "total_net_pnl_inr": round(sum(t["net_pnl_inr"] for t in wtrades), 2),
                }
            )

    return {
        "verdict": gates["verdict"],
        "accepted": gates["accepted"],
        "signals_total": len(clean_signals),
        "in_sample_excluded": in_sample_excluded,
        "oos_start_date": oos_start,
        "unpriced_signals": unpriced,
        "trades": executed,
        "trade_count": len(executed),
        "metrics": metrics,
        "gates": gates,
        "windows": windows,
        "skipped_limits": skipped_limits,
        "skipped_cash": skipped_cash,
        "skipped_zero_weight": skipped_zero_weight,
        "assumptions": {
            "fill_model": "next_trading_day_open + adverse slippage; stop/target intrabar with gap-open handling; stop wins if both hit same bar",
            "walk_forward": "fixed-rule: earlier signals excluded as in-sample warm-up; no parameter fitting; OOS signals dated >= oos_start_date",
            "cost_model": m,
            "limits": lim,
            "fractional_shares": True,
            "dividends": "excluded (price return only)",
            "survivorship": "requires explicit universe_meta {is_point_in_time:true, includes_delisted:true} else UNVERIFIED",
            "benchmark": "NIFTY 500 price index/proxy; not official TRI",
        },
        "errors": [],
    }


def build_thesis_signals(
    theses: list[dict[str, Any]],
    journal_ev_by_thesis: dict[str, Any] | None = None,
    *,
    min_conviction: float | None = None,
    min_ev_excess_pct: float | None = None,
    min_ev_per_unit_risk: float | None = None,
    min_confidence: str = "LOW",
) -> list[dict[str, Any]]:
    """Convert thesis records into walk-forward signals using precommitted stop/target anchors."""
    conf_rank = {"LOW": 0, "MEDIUM": 1, "HIGH": 2}
    min_conf_u = str(min_confidence or "LOW").upper()
    min_conf_v = conf_rank.get(min_conf_u, 0)
    ev_map = journal_ev_by_thesis if isinstance(journal_ev_by_thesis, dict) else {}
    signals: list[dict[str, Any]] = []
    for th in theses or []:
        if not isinstance(th, dict):
            continue
        tid = str(th.get("thesis_id") or "")
        tk = str(th.get("ticker") or "").strip().upper()
        dt = str(th.get("run_date") or th.get("created_at") or th.get("valid_time") or "")[:10]
        if not tid or not tk or not dt:
            continue
        ev_entry = ev_map.get(tid)
        if isinstance(ev_entry, list):
            ev_entry = ev_entry[-1] if ev_entry else None
        ev_entry = ev_entry if isinstance(ev_entry, dict) else {}
        ev_excess = _f(ev_entry.get("ev_excess_pct"))
        ev_per_risk = _f(ev_entry.get("ev_per_unit_risk"))
        ev_conf = str(ev_entry.get("ev_confidence") or "LOW").upper()
        conv = _f(th.get("conviction_score"))
        if min_conviction is not None and (conv is None or conv < float(min_conviction)):
            continue
        if min_ev_excess_pct is not None and (ev_excess is None or ev_excess < float(min_ev_excess_pct)):
            continue
        if min_ev_per_unit_risk is not None and (ev_per_risk is None or ev_per_risk < float(min_ev_per_unit_risk)):
            continue
        if conf_rank.get(ev_conf, 0) < min_conf_v:
            continue
        scenarios = [s for s in (th.get("scenarios") or []) if isinstance(s, dict)]
        entry_ref = _f(th.get("entry_ltp"))
        if entry_ref is None or entry_ref <= 0:
            continue
        named_targets: dict[str, float | None] = {}
        for s in scenarios:
            nm = str(s.get("name") or "").strip().lower()
            t = _f(s.get("target"))
            if nm:
                named_targets[nm] = t if (t is not None and t > 0) else None
        if "base" in named_targets:
            base_t = named_targets.get("base")
            if base_t is None or base_t <= entry_ref:
                continue
            target_px = base_t
        else:
            above = [t for t in named_targets.values() if t is not None and t > entry_ref]
            if not above:
                continue
            target_px = min(above)
        stop_candidates: list[float] = []
        for item in (th.get("invalidations") or th.get("invalidation") or []):
            if isinstance(item, dict) and str(item.get("kind") or "") == "price_below":
                lvl = _f(item.get("level"))
                if lvl is not None and 0 < lvl < entry_ref:
                    stop_candidates.append(lvl)
        for rule in (th.get("exit_rules") or []):
            if isinstance(rule, dict) and str(rule.get("kind") or "") == "price_below":
                lvl = _f(rule.get("level"))
                if lvl is not None and 0 < lvl < entry_ref:
                    stop_candidates.append(lvl)
        stop_px = max(stop_candidates) if stop_candidates else None
        if stop_px is not None and target_px <= stop_px:
            continue
        kelly_cap = _f(ev_entry.get("kelly_cap_weight_pct"))
        signals.append({
            "thesis_id": tid,
            "date": dt,
            "ticker": tk,
            "sector": str(th.get("sector") or "").strip().upper(),
            "score": conv if conv is not None else 0.0,
            "conviction_score": conv,
            "stop_px": stop_px,
            "target_px": target_px,
            "ev_excess_pct": ev_excess,
            "ev_per_unit_risk": ev_per_risk,
            "kelly_cap_weight_pct": kelly_cap,
            "ev_confidence": ev_conf,
        })
    # Keep the most recent 200 signals (never silently bias OOS to the oldest theses).
    ordered = sorted(signals, key=lambda s: (s["date"], float(s["score"] or 0.0), s["ticker"]))
    newest = ordered[-200:]
    return sorted(newest, key=lambda s: (s["date"], -float(s["score"] or 0.0), s["ticker"]))


def run_thesis_walk_forward(
    theses: list[dict[str, Any]],
    candles_by_ticker: dict[str, list[dict[str, Any]]],
    benchmark_candles: list[dict[str, Any]],
    *,
    journal_ev_by_thesis: dict[str, Any] | None = None,
    weight_mode: str = "ev_kelly",
    threshold_grid: list[dict[str, Any]] | None = None,
    universe_meta: dict[str, Any] | None = None,
    initial_capital: float = 1_000_000.0,
    limits: dict[str, Any] | None = None,
    horizon_bars: int = 90,
    cost_model: dict[str, Any] | None = None,
    gate_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Optional OOS thesis walk-forward/EV threshold grid; proposals only, never mutates config."""
    if not isinstance(theses, list) or len(theses) < 20:
        return {
            "status": "INSUFFICIENT",
            "reason": "fewer_than_20_theses",
            "grid": [],
            "proposals": [],
            "errors": [],
        }
    grid = list(threshold_grid or [])
    if not grid:
        for ev_ex in (0.0, 2.0, 5.0):
            for ev_r in (0.15, 0.30):
                for conv in (6.0, 7.0):
                    grid.append({"min_ev_excess_pct": ev_ex, "min_ev_per_unit_risk": ev_r, "min_conviction": conv})
    max_grid = max(1, min(24, int(getattr(config, "CALIBRATION_WALKFORWARD_MAX_GRID", 12) or 12)))
    grid = grid[:max_grid]
    lim = dict(DEFAULT_LIMITS)
    if limits:
        lim.update(limits)
    results: list[dict[str, Any]] = []
    proposals: list[dict[str, Any]] = []
    mode = str(weight_mode or "ev_kelly")
    for gp in grid:
        signals = build_thesis_signals(
            theses,
            journal_ev_by_thesis,
            min_conviction=gp.get("min_conviction"),
            min_ev_excess_pct=gp.get("min_ev_excess_pct"),
            min_ev_per_unit_risk=gp.get("min_ev_per_unit_risk"),
            min_confidence=str(gp.get("min_confidence") or "LOW"),
        )
        weights: dict[str, float] | None = None
        excluded_low = 0
        if mode == "ev_kelly":
            weights = {}
            max_single = float(lim.get("max_single_weight_pct", 10.0))
            for s in signals:
                cap = s.get("kelly_cap_weight_pct")
                wt = max(1.0, min(max_single, float(cap))) if cap is not None else max_single
                weights[f"{s['date']}|{s['ticker']}"] = round(wt, 2)
        elif mode == "ev_tier":
            max_single = float(lim.get("max_single_weight_pct", 10.0))
            kept = [s for s in signals if str(s.get("ev_confidence") or "LOW").upper() != "LOW"]
            excluded_low = len(signals) - len(kept)
            signals = kept
            weights = {
                f"{s['date']}|{s['ticker']}": round(
                    max_single if str(s.get("ev_confidence") or "").upper() == "HIGH" else max_single * 0.5, 2
                )
                for s in signals
            }
        res = run_walk_forward(
            signals,
            candles_by_ticker,
            benchmark_candles,
            initial_capital=initial_capital,
            limits=limits,
            horizon_bars=horizon_bars,
            cost_model=cost_model,
            universe_meta=universe_meta,
            gate_config=gate_config,
            weight_pct_by_signal_key=weights,
        )
        metrics = res.get("metrics") or {}
        row = {
            "grid_point": gp,
            "verdict": res.get("verdict"),
            "accepted": bool(res.get("accepted")),
            "trade_count": res.get("trade_count", 0),
            "excluded_low_confidence": excluded_low,
            "metrics": {
                "cagr_pct": metrics.get("cagr_pct"),
                "excess_cagr_pct": metrics.get("excess_cagr_pct"),
                "max_drawdown_pct": metrics.get("max_drawdown_pct"),
            },
            "gates": res.get("gates") or {},
            "windows": res.get("windows") or [],
        }
        results.append(row)
        if str(res.get("verdict") or "").upper() == "PASS":
            proposals.append({
                "kind": "walkforward_threshold_grid",
                "scope_key": f"ev_excess>={gp.get('min_ev_excess_pct')}|ev_risk>={gp.get('min_ev_per_unit_risk')}|conv>={gp.get('min_conviction')}",
                "rationale": "OOS thesis walk-forward threshold grid passed rejection gates; review-only, never auto-applied.",
                "metrics": row["metrics"],
                "change": {"weight_mode": mode, "grid_point": gp},
                "requires_human": True,
                "applied": False,
            })
    return {
        "status": "OK" if results else "INSUFFICIENT",
        "weight_mode": mode,
        "grid": results,
        "proposals": proposals,
        "disclaimer": "In-sample fitting risk; rejection gates (ex-top5, liquidity, survivorship, lagged benchmark) still apply. Benchmark is NIFTY 500 price proxy, not TRI.",
        "errors": [],
    }
