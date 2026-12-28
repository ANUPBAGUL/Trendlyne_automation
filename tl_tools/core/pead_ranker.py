"""Zero-LLM, continuous cross-sectional PEAD & sector-neutral quantamental ranker.

Replaces cliff-edge binary cutoffs with winsorized z-scores across 4 pillars:
- earnings (0.35): YoY PAT/Rev growth + Trendlyne Rapid Results surprise/beat kicker
- quality  (0.25): ROE, ROCE, Durability Score, low Debt/Equity
- momentum (0.25): RS 3M/1M, skip-month (3M-1M) momentum, vs 200-DMA (CSV fallback)
- value    (0.15): Valuation Score, inverted positive PE TTM

Sector-neutralizes (0.60 * sector_z + 0.40 * universe_z) when a sector has >= 3 peers,
adds a bounded sector-rotation tailwind adjustment from Upstox 1M sector returns, and
gates investability (ASM/GSM surveillance, corp_action_suspect, ADV < min_adv_cr).

Zero extra Trendlyne page loads: consumes existing screener rows, cached Upstox daily
OHLCV technicals, and already-fetched Rapid Results items.
"""

from __future__ import annotations

import argparse
import csv
import math
import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tl_tools.approved import asm_gsm_guard
from tl_tools.core.rules import _match_sector_code, metric_float

DEFAULT_WEIGHTS: dict[str, float] = {
    "earnings": 0.35,
    "quality": 0.25,
    "momentum": 0.25,
    "value": 0.15,
}
DEFAULT_MIN_ADV_CR = 3.0
_Z_CLIP = 3.0
_SECTOR_BLEND_MIN_PEERS = 3


def _to_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        out = float(str(val).replace(",", "").replace("₹", "").replace("%", "").strip())
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _clip(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def _zscore_map(values: dict[str, float]) -> dict[str, float]:
    """Compute population z-scores clipped to [-Z_CLIP, +Z_CLIP]."""
    if len(values) < 2:
        return {k: 0.0 for k in values}
    nums = list(values.values())
    mean = sum(nums) / len(nums)
    var = sum((x - mean) ** 2 for x in nums) / len(nums)
    std = math.sqrt(var)
    if std <= 1e-9:
        return {k: 0.0 for k in values}
    return {k: _clip((v - mean) / std, -_Z_CLIP, _Z_CLIP) for k, v in values.items()}


def _sector_neutral_z(
    values: dict[str, float],
    sector_by_ticker: dict[str, str],
    *,
    min_peers: int = _SECTOR_BLEND_MIN_PEERS,
) -> dict[str, float]:
    """Blend 60% within-sector z-score + 40% universe z-score when sector has >= min_peers."""
    uni_z = _zscore_map(values)
    by_sec: dict[str, dict[str, float]] = {}
    for tk, val in values.items():
        sec = sector_by_ticker.get(tk, "")
        if sec:
            by_sec.setdefault(sec, {})[tk] = val

    sec_z_all: dict[str, float] = {}
    for sec_vals in by_sec.values():
        if len(sec_vals) >= min_peers:
            sec_z_all.update(_zscore_map(sec_vals))

    out: dict[str, float] = {}
    for tk, uz in uni_z.items():
        if tk in sec_z_all:
            out[tk] = round(0.60 * sec_z_all[tk] + 0.40 * uz, 4)
        else:
            out[tk] = round(uz, 4)
    return out


def _index_rapid_results(rapid_results: dict[str, Any] | list[dict[str, Any]] | None) -> dict[str, dict[str, Any]]:
    if isinstance(rapid_results, dict):
        items = rapid_results.get("items") or []
    elif isinstance(rapid_results, list):
        items = rapid_results
    else:
        return {}
    out: dict[str, dict[str, Any]] = {}
    for it in items:
        if not isinstance(it, dict):
            continue
        tk = str(it.get("ticker") or "").strip().upper()
        if tk:
            out[tk] = it
    return out


def _extract_sector(row: dict[str, Any]) -> str:
    for col in ("Sector", "Sector Name", "Industry", "Industry Name", "sector", "industry"):
        val = str(row.get(col) or "").strip()
        if val:
            return val
    return ""


def _sector_tailwind(sec_txt: str, sector_rotation: list[dict[str, Any]] | None) -> float:
    """Bounded [-0.25, +0.25] adjustment from Upstox 1M sector returns."""
    if not sec_txt or not sector_rotation:
        return 0.0
    low = sec_txt.lower()
    for sr in sector_rotation:
        if not isinstance(sr, dict):
            continue
        code = str(sr.get("sector") or sr.get("index") or sr.get("name") or "")
        if not code or not _match_sector_code(low, code):
            continue
        ret_1m = _to_float(sr.get("ret_1m_pct") if sr.get("ret_1m_pct") is not None else sr.get("1m_pct"))
        if ret_1m is None:
            continue
        # +5% 1M sector return -> +0.25 z bonus; -5% -> -0.25
        return round(_clip(ret_1m / 20.0, -0.25, 0.25), 3)
    return 0.0


def _rapid_verdict_bonus(verdict: str) -> float:
    v = str(verdict or "").upper()
    if v == "STRONG_BEAT":
        return 0.75
    if v == "QOQ_STRONG_WAIT_YOY":
        return 0.35
    if v == "WEAK_RESULT":
        return -0.75
    if v == "QOQ_WEAK_WAIT_YOY":
        return -0.35
    return 0.0


def _row_ticker(row: dict[str, Any]) -> str:
    for col in ("ticker", "NSE code", "NSE Code", "BSE code", "BSE Code"):
        val = str(row.get(col) or "").strip().upper()
        if val:
            return val
    return ""


def rank_pead_universe(
    candidates: list[dict[str, Any]],
    *,
    tech_by_ticker: dict[str, dict[str, Any]] | None = None,
    rapid_results: dict[str, Any] | list[dict[str, Any]] | None = None,
    sector_rotation: list[dict[str, Any]] | None = None,
    asm_data: dict[str, Any] | None = None,
    min_adv_cr: float = DEFAULT_MIN_ADV_CR,
    weights: dict[str, float] | None = None,
    include_excluded: bool = False,
    top_n: int | None = None,
) -> list[dict[str, Any]]:
    """Rank candidates via continuous sector-neutral z-scores + PEAD earnings surprise.

    Returns a list sorted by `pead_score` descending (investable rows first when
    `include_excluded=True`). Never mutates input dicts.
    """
    if not candidates:
        return []

    w = dict(DEFAULT_WEIGHTS)
    if weights:
        for k in DEFAULT_WEIGHTS:
            if k in weights and _to_float(weights[k]) is not None and float(weights[k]) >= 0:
                w[k] = float(weights[k])
    w_sum = sum(w.values()) or 1.0
    w = {k: v / w_sum for k, v in w.items()}

    tech_map = {str(k).strip().upper(): v for k, v in (tech_by_ticker or {}).items() if isinstance(v, dict)}
    rr_map = _index_rapid_results(rapid_results)
    asm_ok = isinstance(asm_data, dict) and asm_gsm_guard.surveillance_status(asm_data) == "ok"

    # Deduplicate by ticker preserving first occurrence
    seen: set[str] = set()
    entries: list[dict[str, Any]] = []
    for row in candidates:
        if not isinstance(row, dict):
            continue
        tk = _row_ticker(row)
        if not tk or tk in seen:
            continue
        seen.add(tk)
        bse = str(row.get("BSE Code") or row.get("BSE code") or "").strip().upper()
        ut = tech_map.get(tk) or {}
        rr = rr_map.get(tk) or {}
        adv = _to_float(ut.get("avg_tv_cr_20d"))
        sec = _extract_sector(row)
        name = str(row.get("Stock Name") or row.get("Stock") or row.get("stock_name") or tk).strip()

        exclude_reason = ""
        if asm_ok and (
            asm_gsm_guard.check_ticker_surveillance(tk, asm_data)
            or (bse and asm_gsm_guard.check_ticker_surveillance(bse, asm_data))
        ):
            exclude_reason = "ASM_GSM_SURVEILLANCE"
        elif ut.get("corp_action_suspect"):
            exclude_reason = "CORP_ACTION_SUSPECT"
        elif adv is not None and adv < min_adv_cr:
            exclude_reason = f"LOW_LIQUIDITY_{adv:.2f}Cr"

        entries.append({
            "ticker": tk,
            "stock_name": name,
            "sector": sec,
            "row": row,
            "ut": ut,
            "rr": rr,
            "adv_cr_20d": adv,
            "investable": not exclude_reason,
            "exclude_reason": exclude_reason,
        })

    # Compute cross-sectional z-scores ONLY across investable rows so outliers/ASM don't skew mean/std
    inv_entries = [e for e in entries if e["investable"]]
    score_pool = inv_entries if inv_entries else entries
    sec_by_t = {e["ticker"]: e["sector"].lower() for e in score_pool}

    raw_metrics: dict[str, dict[str, float]] = {
        "pat_yoy": {},
        "pat_vs_ind": {},
        "rev_yoy": {},
        "opm_yoy": {},
        "roe": {},
        "roce": {},
        "durability": {},
        "piotroski": {},
        "inv_de": {},
        "rs_3m": {},
        "rs_1m": {},
        "skip_1m": {},
        "vs_200d": {},
        "rel_sec_1m": {},
        "mom_csv": {},
        "mom_accel": {},
        "val_score": {},
        "inv_pe": {},
        "pe_reset": {},
    }

    for e in score_pool:
        tk = e["ticker"]
        r = e["row"]
        ut = e["ut"]
        rr = e["rr"]

        pat_yoy = _to_float(rr.get("pat_yoy_pct"))
        if pat_yoy is None:
            pat_yoy = metric_float(
                r,
                "PAT YoY Gr  Qtr%",
                "Net Profit Qtr Growth YoY %",
                "Net Profit YoY Growth %",
                "PAT YoY Gr  FY%",
            )
        if pat_yoy is not None:
            raw_metrics["pat_yoy"][tk] = _clip(pat_yoy, -100.0, 300.0)
            ind_pat = metric_float(r, "Industry Net Profit Growth Qtr YoY %")
            if ind_pat is not None:
                raw_metrics["pat_vs_ind"][tk] = _clip(pat_yoy - ind_pat, -150.0, 250.0)

        rev_yoy = _to_float(rr.get("rev_yoy_pct"))
        if rev_yoy is None:
            rev_yoy = metric_float(r, "Revenue Qtr Growth YoY %", "Revenue YoY Growth %", "Rev  Growth Ann  YoY %")
        if rev_yoy is not None:
            raw_metrics["rev_yoy"][tk] = _clip(rev_yoy, -60.0, 200.0)

        opm_yoy = _to_float(rr.get("opm_yoy_pct"))
        if opm_yoy is not None:
            raw_metrics["opm_yoy"][tk] = _clip(opm_yoy, -30.0, 30.0)

        roe = metric_float(r, "ROE Annual %", "ROE Ann  %")
        if roe is not None:
            raw_metrics["roe"][tk] = _clip(roe, -30.0, 60.0)

        roce = metric_float(r, "ROCE Annual %", "ROCE Ann  %")
        if roce is not None:
            raw_metrics["roce"][tk] = _clip(roce, -30.0, 70.0)

        dur = metric_float(r, "Durability Score", "Trendlyne Durability Score")
        if dur is not None:
            raw_metrics["durability"][tk] = _clip(dur, 0.0, 100.0)

        pio = metric_float(r, "Piotroski Score")
        if pio is not None:
            raw_metrics["piotroski"][tk] = _clip(pio, 0.0, 9.0)

        de = metric_float(r, "Debt/Equity", "Debt to Equity", "Debt to Equity Annual")
        if de is not None and de >= 0:
            raw_metrics["inv_de"][tk] = -_clip(de, 0.0, 5.0)

        rs3 = _to_float(ut.get("rs_vs_nifty_3m"))
        if rs3 is not None:
            raw_metrics["rs_3m"][tk] = _clip(rs3, -40.0, 80.0)

        rs1 = _to_float(ut.get("rs_vs_nifty_1m"))
        if rs1 is not None:
            raw_metrics["rs_1m"][tk] = _clip(rs1, -30.0, 50.0)

        ret3 = _to_float(ut.get("ret_3m_pct"))
        ret1 = _to_float(ut.get("ret_1m_pct"))
        if ret3 is not None and ret1 is not None:
            # Skip-month momentum proxy (3M minus recent 1M) avoids short-term mean-reversion chase
            raw_metrics["skip_1m"][tk] = _clip(ret3 - ret1, -40.0, 80.0)

        p200 = _to_float(ut.get("pct_vs_dma200"))
        if p200 is not None:
            raw_metrics["vs_200d"][tk] = _clip(p200, -40.0, 60.0)

        rel_sec = metric_float(r, "Returns vs Sector month%", "Returns vs Industry month%")
        if rel_sec is not None:
            raw_metrics["rel_sec_1m"][tk] = _clip(rel_sec, -30.0, 60.0)

        mom_csv = metric_float(r, "Momentum Score", "Trendlyne Momentum Score")
        if mom_csv is not None and tk not in raw_metrics["rs_3m"] and tk not in raw_metrics["rs_1m"]:
            raw_metrics["mom_csv"][tk] = _clip(mom_csv, 0.0, 100.0)
        mom_prev = metric_float(r, "Prev Month TL Momentum Score")
        if mom_csv is not None and mom_prev is not None:
            raw_metrics["mom_accel"][tk] = _clip(mom_csv - mom_prev, -40.0, 40.0)

        val_sc = metric_float(r, "Valuation Score", "Trendlyne Valuation Score")
        if val_sc is not None:
            raw_metrics["val_score"][tk] = _clip(val_sc, 0.0, 100.0)

        pe = metric_float(r, "PE TTM", "PE TTM Price to Earnings")
        if pe is not None and pe > 0:
            raw_metrics["inv_pe"][tk] = -_clip(pe, 3.0, 120.0)
            pe_hist = metric_float(r, "PE 5Yr Average", "PE 3Yr Average", "PE 10Yr Average")
            if pe_hist is not None and pe_hist > 0:
                raw_metrics["pe_reset"][tk] = _clip((pe_hist - pe) / pe_hist, -1.0, 0.8)

    z_by_metric: dict[str, dict[str, float]] = {
        name: _sector_neutral_z(vals, sec_by_t) for name, vals in raw_metrics.items() if vals
    }

    pillar_defs = {
        "earnings": ("pat_yoy", "pat_vs_ind", "rev_yoy", "opm_yoy"),
        "quality": ("roe", "roce", "durability", "piotroski", "inv_de"),
        "momentum": ("rs_3m", "rs_1m", "skip_1m", "vs_200d", "rel_sec_1m", "mom_csv", "mom_accel"),
        "value": ("val_score", "inv_pe", "pe_reset"),
    }

    results: list[dict[str, Any]] = []
    for e in entries:
        tk = e["ticker"]
        if not e["investable"] and not include_excluded:
            continue

        pillar_z: dict[str, float | None] = {}
        for p_name, cols in pillar_defs.items():
            vals = [z_by_metric[c][tk] for c in cols if c in z_by_metric and tk in z_by_metric[c]]
            pillar_z[p_name] = (sum(vals) / len(vals)) if vals else None

        rr_verdict = str(e["rr"].get("verdict") or "")
        beat_bonus = _rapid_verdict_bonus(rr_verdict)
        if pillar_z["earnings"] is not None:
            pillar_z["earnings"] = _clip(pillar_z["earnings"] + beat_bonus, -_Z_CLIP, _Z_CLIP)
        elif beat_bonus != 0.0:
            pillar_z["earnings"] = beat_bonus

        present_w = sum(w[p] for p, val in pillar_z.items() if val is not None)
        cov_pct = round(present_w * 100.0, 1)
        sec_tw = _sector_tailwind(e["sector"], sector_rotation)

        if present_w > 0 and e["investable"]:
            comp_z = sum(w[p] * val for p, val in pillar_z.items() if val is not None) / present_w
            comp_z = round(comp_z + sec_tw, 4)
            pead_score = round(_clip(50.0 + 18.0 * comp_z, 1.0, 99.0), 1)
        else:
            # No measured pillar or excluded: never let an unmeasured ticker outrank
            # a real negative-score candidate via a neutral 50.
            comp_z = 0.0
            pead_score = 0.0

        results.append({
            "ticker": tk,
            "stock_name": e["stock_name"],
            "sector": e["sector"],
            "pead_score": pead_score,
            "composite_z": comp_z,
            "z_earnings": round(pillar_z["earnings"], 3) if pillar_z["earnings"] is not None else None,
            "z_quality": round(pillar_z["quality"], 3) if pillar_z["quality"] is not None else None,
            "z_momentum": round(pillar_z["momentum"], 3) if pillar_z["momentum"] is not None else None,
            "z_value": round(pillar_z["value"], 3) if pillar_z["value"] is not None else None,
            "sector_tailwind": sec_tw,
            "rapid_verdict": rr_verdict or None,
            "adv_cr_20d": e["adv_cr_20d"],
            "factor_coverage_pct": cov_pct,
            "investable": e["investable"],
            "exclude_reason": e["exclude_reason"] or None,
        })

    results.sort(key=lambda x: (1 if x["investable"] else 0, x["pead_score"], x["composite_z"]), reverse=True)
    for idx, item in enumerate(results, 1):
        item["pead_rank"] = idx
    return results[:top_n] if top_n is not None else results


def _load_latest_csv_rows(exports_dir: Path) -> tuple[str, list[dict[str, Any]]]:
    csvs = sorted(exports_dir.glob("*.csv"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not csvs:
        return "", []
    latest = csvs[0]
    with latest.open("r", encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    return latest.name, rows


def main() -> int:
    parser = argparse.ArgumentParser(description="Offline sector-neutral PEAD & factor ranker over exported CSVs.")
    parser.add_argument("--csv", type=str, default="", help="Path to Trendlyne CSV (defaults to latest in exports/)")
    parser.add_argument("--min-adv", type=float, default=DEFAULT_MIN_ADV_CR, help="Minimum 20d ADV in Rs Cr/day")
    parser.add_argument("--top", type=int, default=15, help="Rows to print")
    args = parser.parse_args()

    if args.csv:
        p = Path(args.csv)
        name = p.name
        with p.open("r", encoding="utf-8-sig", newline="") as fh:
            rows = list(csv.DictReader(fh))
    else:
        exports_dir = Path(__file__).resolve().parents[2] / "exports"
        name, rows = _load_latest_csv_rows(exports_dir)

    if not rows:
        print("No CSV rows found.")
        return 1

    ranked = rank_pead_universe(rows, min_adv_cr=args.min_adv, top_n=args.top)
    print(f"PEAD Leaderboard | source={name} | rows={len(rows)} | shown={len(ranked)}")
    print(f"{'#':>2} {'Ticker':<12} {'Score':>5} {'zEarn':>6} {'zQual':>6} {'zMom':>6} {'zVal':>6} {'Cov%':>5} {'Sector'}")
    for r in ranked:
        fmt = lambda v: f"{v:+.2f}" if isinstance(v, (int, float)) else "  -  "
        print(
            f"{r['pead_rank']:>2} {r['ticker']:<12} {r['pead_score']:>5.1f} "
            f"{fmt(r['z_earnings']):>6} {fmt(r['z_quality']):>6} {fmt(r['z_momentum']):>6} {fmt(r['z_value']):>6} "
            f"{r['factor_coverage_pct']:>5.0f} {r['sector'][:28]}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
