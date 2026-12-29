"""Deterministic zero-token rules: regime, ranking, scan diff, BFSI/YoY red flags, and timing."""

from __future__ import annotations

import math
import re
from typing import Any

import config
from tl_tools.core.portfolio import evaluate_portfolio_kill_switch

# Factor weights for rank_candidates (missing columns simply skipped & weights re-normalized)
RANK_PRESETS: dict[str, dict[str, tuple[str, float, bool]]] = {
    # metric_key: (column_name, weight, higher_is_better)
    "quality": {
        "durability": ("Durability Score", 0.45, True),
        "valuation": ("Valuation Score", 0.25, True),
        "profit_growth": ("Net Profit YoY Growth %", 0.15, True),
        "revenue_growth": ("Revenue YoY Growth %", 0.15, True),
    },
    "long_term": {
        "durability": ("Durability Score", 0.35, True),
        "roe": ("ROE Annual %", 0.20, True),
        "valuation": ("Valuation Score", 0.20, True),
        "profit_yoy": ("Net Profit YoY Growth %", 0.15, True),
        "revenue_yoy": ("Revenue YoY Growth %", 0.10, True),
    },
    "swing": {
        "momentum": ("Momentum Score", 0.45, True),
        "volume": ("Day volume multiple of week", 0.20, True),
        "durability": ("Durability Score", 0.15, True),
        "profit_yoy": ("Net Profit YoY Growth %", 0.10, True),
        "revenue_yoy": ("Revenue YoY Growth %", 0.10, True),
    },
    "value": {
        "valuation": ("Valuation Score", 0.45, True),
        "pe": ("PE TTM", 0.25, False),
        "pbv": ("PBV Adjusted", 0.15, False),
        "durability": ("Durability Score", 0.15, True),
    },
    "momentum": {
        "momentum": ("Momentum Score", 0.50, True),
        "durability": ("Durability Score", 0.20, True),
        "profit_growth": ("Net Profit QoQ Growth %", 0.15, True),
        "revenue_growth": ("Revenue QoQ Growth %", 0.15, True),
    },
}

_PCT_RE = re.compile(r"([+-]?\d+(?:\.\d+)?)")

_BFSI_KEYWORDS_RE = re.compile(
    r"\b(?:bank|banking|banks|nbfc|housing\s+finance|home\s+finance|finserv|financial\s+services|"
    r"insurance|life\s+insurance|general\s+insurance|reinsurance|mutual\s+fund|amc|"
    r"capital\s+markets|brokerage|securities|microfinance|credit|leasing|fincorp|finance\s+ltd)\b",
    re.I,
)

_CYCLICAL_KEYWORDS_RE = re.compile(
    r"\b(?:metals?|mining|steel|iron|aluminium|aluminum|copper|zinc|ferro|coal|graphite|"
    r"electrodes?|refractories|carbon\s+black|oil|gas|refiner(?:y|ies|ing)?|petrochem(?:icals?)?|"
    r"commodity\s+chem(?:icals?)?|chemicals?|fertilizers?|fertilisers?|sugar|cement|paper|"
    r"shipping|tyres?|tires?|marine)\b",
    re.I,
)


def is_cyclical_company(metrics: dict[str, Any] | None, snapshot: dict[str, Any] | None = None) -> bool:
    """Detect commodity/cyclical sectors where peak trailing ROE & low PE precede cycle reversals."""
    m = metrics or {}
    s = snapshot or {}
    blob = " ".join(
        str(x)
        for x in (
            m.get("Sector", ""),
            m.get("Sector Name", ""),
            m.get("Industry", ""),
            m.get("Industry Name", ""),
            s.get("sector", ""),
            s.get("industry", ""),
            m.get("stock_name", ""),
            m.get("Stock", ""),
            s.get("url", ""),
        )
        if x
    )
    return bool(_CYCLICAL_KEYWORDS_RE.search(blob))


def _to_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        f = float(value)
        return None if (math.isnan(f) or math.isinf(f)) else f
    s = str(value).strip().replace(",", "").replace("₹", "").replace("%", "")
    if not s or s.lower() in ("nan", "none", "-", "--", "na", "n/a"):
        return None
    match = _PCT_RE.search(s)
    if not match:
        return None
    f = float(match.group(1))
    return None if (math.isnan(f) or math.isinf(f)) else f


def is_bfsi_company(metrics: dict[str, Any] | None, snapshot: dict[str, Any] | None = None) -> bool:
    """Detect Banks / NBFCs / Insurers / AMC / Broking so D/E & CFO/PAT rules are skipped."""
    m = metrics or {}
    s = snapshot or {}
    blob = " ".join(
        str(x)
        for x in (
            m.get("Sector", ""),
            m.get("Sector Name", ""),
            m.get("Industry", ""),
            m.get("Industry Name", ""),
            s.get("sector", ""),
            s.get("industry", ""),
            m.get("stock_name", ""),
            m.get("Stock", ""),
            s.get("url", ""),
        )
        if x
    )
    return bool(_BFSI_KEYWORDS_RE.search(blob))


def compute_market_regime(
    pulse: dict[str, Any] | None,
    *,
    participants_oi: dict[str, Any] | None = None,
    equi_sector_breadth: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Classify market stance deterministically from a compact MarketPulse dict.

    Returns {stance, score, reasons, data_quality}. Missing fields never fabricate scores.
    """
    if not pulse:
        return {
            "stance": "NEUTRAL",
            "score": 0.0,
            "tape_1d": "unknown",
            "structural_trend": "unknown",
            "sub_regime": "UNKNOWN",
            "reasons": ["Market pulse unavailable; defaulting to cautious NEUTRAL stance."],
            "data_quality": "missing",
            "global_macro_stance": "",
        }

    score = 0.0
    signals = 0
    reasons: list[str] = []

    indices = pulse.get("indices") or {}
    nifty_move = _to_float(indices.get("NIFTY50") or indices.get("NIFTY 50") or indices.get("NIFTY"))
    if nifty_move is not None:
        signals += 1
        if nifty_move >= 0.5:
            score += 1.0
            reasons.append(f"NIFTY50 strong ({nifty_move:+.2f}%)")
        elif nifty_move <= -0.5:
            score -= 1.0
            reasons.append(f"NIFTY50 weak ({nifty_move:+.2f}%)")
        else:
            reasons.append(f"NIFTY50 flat ({nifty_move:+.2f}%)")

    breadth = pulse.get("breadth") or {}
    ratio = _to_float(breadth.get("ratio"))
    if ratio is None:
        adv = _to_float(breadth.get("advances"))
        dec = _to_float(breadth.get("declines"))
        if adv is not None and dec is not None and dec > 0:
            ratio = adv / dec
    if ratio is not None:
        signals += 1
        if ratio >= 1.3:
            score += 1.0
            reasons.append(f"Breadth positive (A/D {ratio:.2f})")
        elif ratio <= 0.75:
            score -= 1.0
            reasons.append(f"Breadth weak (A/D {ratio:.2f})")
        else:
            reasons.append(f"Breadth mixed (A/D {ratio:.2f})")

    vix = _to_float(pulse.get("india_vix"))
    if vix is not None:
        signals += 1
        if vix >= 20.0:
            score -= 1.0
            reasons.append(f"Elevated India VIX ({vix:.1f})")
        elif vix <= 14.0:
            score += 0.5
            reasons.append(f"Calm India VIX ({vix:.1f})")
        else:
            reasons.append(f"Moderate India VIX ({vix:.1f})")

    flows = pulse.get("fii_dii_net_cr") or {}
    fii = _to_float(flows.get("fii"))
    dii = _to_float(flows.get("dii"))
    if fii is not None or dii is not None:
        signals += 1
        net = (fii or 0.0) + (dii or 0.0)
        if fii is not None and fii <= -1500:
            score -= 0.75
            reasons.append(f"Heavy FII outflow ({fii:+.0f} Cr)")
        elif fii is not None and fii >= 1000:
            score += 0.75
            reasons.append(f"Strong FII inflow ({fii:+.0f} Cr)")
        else:
            reasons.append(f"Institutional net flow ({net:+.0f} Cr)")

    # Multi-week index trend from Upstox OHLCV (swing & long-term context)
    nifty_trend = pulse.get("nifty_trend") or {}
    vs_50 = _to_float(nifty_trend.get("pct_vs_dma50"))
    vs_200 = _to_float(nifty_trend.get("pct_vs_dma200"))
    if vs_50 is not None and vs_200 is not None:
        signals += 1
        if vs_50 > 0 and vs_200 > 0:
            score += 1.0
            reasons.append(f"NIFTY above 50/200 DMA ({vs_50:+.1f}% / {vs_200:+.1f}%)")
        elif vs_50 < 0 and vs_200 < 0:
            score -= 1.0
            reasons.append(f"NIFTY below 50/200 DMA ({vs_50:+.1f}% / {vs_200:+.1f}%)")
        else:
            reasons.append(f"NIFTY mixed vs DMAs (50D {vs_50:+.1f}%, 200D {vs_200:+.1f}%)")

    # External macro mood gauges (Tickertape MMI = India; CNN F&G = US macro tie-breaker)
    mmi = pulse.get("tickertape_mmi") or {}
    mmi_val = _to_float(mmi.get("value"))
    if mmi_val is not None:
        signals += 1
        zone = str(mmi.get("zone") or "")
        if mmi_val >= 75.0:
            # Sentiment alone must NOT lock out bull-run breakouts; handled via 0.75x sizing multiplier
            reasons.append(f"Tickertape MMI Extreme Greed ({mmi_val:.1f}) — size-down caution (0.75x)")
        elif mmi_val <= 25.0:
            score += 0.5
            reasons.append(f"Tickertape MMI Extreme Fear ({mmi_val:.1f}) — contrarian watch")
        else:
            reasons.append(f"Tickertape MMI {mmi_val:.1f} ({zone})")

    cnn = pulse.get("cnn_fear_greed") or {}
    cnn_val = _to_float(cnn.get("score"))
    if cnn_val is not None:
        rating = str(cnn.get("rating") or "")
        if cnn_val < 25.0:
            score -= 0.5
            reasons.append(f"US CNN F&G Extreme Fear ({cnn_val:.1f})")
        else:
            reasons.append(f"US CNN F&G {cnn_val:.1f} ({rating})")

    gm_bd = ((pulse.get("global_macro") or {}).get("backdrop") or {})
    if gm_bd.get("stance"):
        reasons.append(f"Global macro backdrop: {gm_bd['stance']}")

    if signals == 0:
        return {
            "stance": "NEUTRAL",
            "score": 0.0,
            "tape_1d": "unknown",
            "structural_trend": "unknown",
            "sub_regime": "UNKNOWN",
            "reasons": ["No usable numeric regime signals in market pulse."],
            "data_quality": "empty",
            "missing_signals": ["index", "breadth", "india_vix", "fii_dii", "nifty_trend", "tickertape_mmi"],
            "global_macro_stance": str(gm_bd.get("stance") or "").strip().upper(),
        }

    # Separate 1-day tape vs multi-week structural trend strictly from real observed inputs
    tape_signals = 0
    tape_score = 0.0
    if nifty_move is not None:
        tape_signals += 1
        tape_score += 1.0 if nifty_move >= 0.5 else (-1.0 if nifty_move <= -0.5 else 0.0)
    if ratio is not None:
        tape_signals += 1
        tape_score += 1.0 if ratio >= 1.3 else (-1.0 if ratio <= 0.75 else 0.0)
    if fii is not None:
        tape_signals += 1
        tape_score += 0.75 if fii >= 1000 else (-0.75 if fii <= -1500 else 0.0)
    tape_1d = (
        "unknown"
        if tape_signals == 0
        else ("RISK_ON" if tape_score >= 1.0 else ("RISK_OFF" if tape_score <= -1.0 else "NEUTRAL"))
    )

    struct_signals = 0
    struct_score = 0.0
    if vs_50 is not None and vs_200 is not None:
        struct_signals += 1
        struct_score += 1.0 if (vs_50 > 0 and vs_200 > 0) else (-1.0 if (vs_50 < 0 and vs_200 < 0) else 0.0)
    if vix is not None:
        struct_signals += 1
        struct_score += 0.5 if vix <= 14.0 else (-1.0 if vix >= 20.0 else 0.0)
    structural_trend = (
        "unknown"
        if struct_signals == 0
        else ("BULLISH" if struct_score >= 1.0 else ("BEARISH" if struct_score <= -1.0 else "NEUTRAL"))
    )

    missing_signals: list[str] = []
    if nifty_move is None:
        missing_signals.append("index")
    if ratio is None:
        missing_signals.append("breadth")
    if vix is None:
        missing_signals.append("india_vix")
    if fii is None and dii is None:
        missing_signals.append("fii_dii")
    if vs_50 is None or vs_200 is None:
        missing_signals.append("nifty_trend")
    if mmi_val is None:
        missing_signals.append("tickertape_mmi")

    if score >= 1.25:
        stance = "RISK_ON"
    elif score <= -1.25:
        stance = "RISK_OFF"
    else:
        stance = "NEUTRAL"

    # Optional breadth + F&O positioning caution cap (zero impact when absent):
    # Downgrade RISK_ON -> NEUTRAL if broad equal-weighted breadth < 35% > 50D
    # AND FII net index futures are heavily short (< -50,000 contracts).
    poi = participants_oi if participants_oi is not None else (pulse.get("participants_oi") or {})
    esb = equi_sector_breadth if equi_sector_breadth is not None else (pulse.get("equi_sector_breadth") or {})
    poi_ok = isinstance(poi, dict) and poi.get("status", "ok") == "ok"
    esb_ok = isinstance(esb, dict) and esb.get("status", "ok") == "ok"
    esb_gt50 = _to_float(esb.get("market_avg_gt_sma50_pct")) if esb_ok else None
    poi_fii = _to_float((poi.get("net_future_index") or {}).get("fii")) if poi_ok else None
    if stance == "RISK_ON" and esb_gt50 is not None and poi_fii is not None:
        if esb_gt50 < 35.0 and poi_fii < -50000.0:
            stance = "NEUTRAL"
            reasons.append(
                f"Caution cap: RISK_ON -> NEUTRAL (equi-weighted breadth {esb_gt50:.1f}% > 50D < 35% "
                f"and FII NetIdx {poi_fii:,.0f} < -50,000)"
            )

    # Explicit 5-regime playbook classification (backwards-compatible alongside stance)
    if tape_1d == "unknown" and structural_trend == "unknown":
        sub_regime = "UNKNOWN"
    elif structural_trend == "BEARISH":
        sub_regime = "BEAR_DEFENSIVE"
    elif structural_trend == "BULLISH" and tape_1d == "RISK_ON" and (vix is None or vix < 18.0):
        sub_regime = "BULL_EXPANSION"
    elif structural_trend == "BULLISH" and tape_1d == "RISK_OFF":
        sub_regime = "BULL_PULLBACK"
    elif (
        ((vs_200 is not None and vs_200 < 0) or structural_trend == "NEUTRAL")
        and (
            (vs_50 is not None and vs_50 > 0 and tape_1d == "RISK_ON")
            or (mmi_val is not None and mmi_val <= 30.0 and ratio is not None and ratio >= 1.3)
        )
    ):
        sub_regime = "EARLY_RECOVERY"
    else:
        sub_regime = "SIDEWAYS_CHOP"

    core_missing = [s for s in ("index", "breadth", "india_vix", "fii_dii") if s in missing_signals]
    quality = "complete" if not core_missing else ("partial" if signals >= 3 else "minimal")
    return {
        "stance": stance,
        "score": round(score, 2),
        "tape_1d": tape_1d,
        "structural_trend": structural_trend,
        "sub_regime": sub_regime,
        "raw_sub_regime": sub_regime,
        "hysteresis_pending": "",
        "india_vix": vix,
        "mmi_value": mmi_val,
        "global_macro_stance": str(gm_bd.get("stance") or "").strip().upper(),
        "reasons": reasons,
        "data_quality": quality,
        "missing_signals": missing_signals,
    }


def apply_regime_hysteresis(
    regime: dict[str, Any],
    *,
    cache: Any = None,
    min_confirm_sessions: int = 2,
    crash_vix: float = 22.0,
    session_date: str = "",
) -> dict[str, Any]:
    """Require `min_confirm_sessions` consecutive sessions to switch sub_regime (kills whipsaw).

    Instant override only on `BEAR_DEFENSIVE` with `india_vix >= crash_vix` (crash protection).
    """
    out = dict(regime or {})
    raw_sub = str(out.get("sub_regime") or "UNKNOWN").upper()
    out["raw_sub_regime"] = raw_sub
    if cache is None or raw_sub == "UNKNOWN":
        out["hysteresis_pending"] = ""
        return out

    key = "meta:regime_hysteresis"
    prev = cache.get(key) if hasattr(cache, "get") else None
    if not isinstance(prev, dict) or not prev.get("confirmed"):
        if hasattr(cache, "set"):
            cache.set(
                key,
                {"confirmed": raw_sub, "pending": "", "streak": 0, "last_session": session_date},
                ttl_sec=365 * 24 * 60 * 60,
            )
        out["hysteresis_pending"] = ""
        return out

    confirmed = str(prev.get("confirmed") or raw_sub).upper()
    pending = str(prev.get("pending") or "").upper()
    streak = int(prev.get("streak") or 0)
    last_sess = str(prev.get("last_session") or "")

    # Instant crash override bypasses hysteresis
    vix = _to_float(out.get("india_vix"))
    if raw_sub == "BEAR_DEFENSIVE" and vix is not None and vix >= crash_vix:
        if hasattr(cache, "set"):
            cache.set(
                key,
                {"confirmed": raw_sub, "pending": "", "streak": 0, "last_session": session_date},
                ttl_sec=365 * 24 * 60 * 60,
            )
        out["sub_regime"] = raw_sub
        out["hysteresis_pending"] = ""
        return out

    if raw_sub == confirmed:
        if hasattr(cache, "set"):
            cache.set(
                key,
                {"confirmed": confirmed, "pending": "", "streak": 0, "last_session": session_date or last_sess},
                ttl_sec=365 * 24 * 60 * 60,
            )
        out["sub_regime"] = confirmed
        out["hysteresis_pending"] = ""
        return out

    # Only advance streak on a new session (or when session_date is unspecified in tests)
    same_session = bool(session_date and last_sess and session_date == last_sess)
    if pending == raw_sub:
        new_streak = streak if same_session else (streak + 1)
    else:
        new_streak = 1

    if new_streak >= max(1, min_confirm_sessions):
        confirmed = raw_sub
        pending_out = ""
        new_streak = 0
    else:
        pending_out = raw_sub

    if hasattr(cache, "set"):
        cache.set(
            key,
            {"confirmed": confirmed, "pending": pending_out, "streak": new_streak, "last_session": session_date or last_sess},
            ttl_sec=365 * 24 * 60 * 60,
        )
    out["sub_regime"] = confirmed
    out["hysteresis_pending"] = f"{pending_out} ({new_streak}/{min_confirm_sessions})" if pending_out else ""
    return out


REGIME_PLAYBOOKS: dict[str, dict[str, Any]] = {
    "BULL_EXPANSION": {
        "posture": "Trend & momentum expansion; allow disciplined breakouts.",
        "allowed_screeners": ["rel_momentum_leaders", "momentum_breakout", "smart_money", "quality_growth"],
        "preferred_screener": "rel_momentum_leaders",
        "rank_preset": "swing",
        "block_breakouts": False,
        "notes": "Favor RS leaders with volume expansion; avoid chasing RSI > 75.",
    },
    "BULL_PULLBACK": {
        "posture": "Dip inside structural uptrend; accumulate quality, block chasing breakouts.",
        "allowed_screeners": ["quality_growth", "self_pe_reset_compounders", "rel_sector_compounders", "ocf_compounders_5y", "under_valued"],
        "preferred_screener": "quality_growth",
        "rank_preset": "quality",
        "block_breakouts": True,
        "notes": "Prefer durable compounders pulling back near support; require volume reclaim before entry.",
    },
    "EARLY_RECOVERY": {
        "posture": "Early trend turn; favor institutional accumulation & sector leaders.",
        "allowed_screeners": ["smart_money", "rel_sector_compounders", "quality_growth", "under_valued"],
        "preferred_screener": "smart_money",
        "rank_preset": "long_term",
        "block_breakouts": True,
        "notes": "Verify follow-through volume; allow selective swing breakouts only on explicit swing_1w horizon.",
    },
    "BEAR_DEFENSIVE": {
        "posture": "Capital preservation; cash-flow/BFSI quality only, high NO_ACTION bar.",
        "allowed_screeners": ["ocf_compounders_5y", "backup_value", "quality_growth", "self_pe_reset_compounders"],
        "preferred_screener": "ocf_compounders_5y",
        "rank_preset": "value",
        "block_breakouts": True,
        "notes": "Hard-block breakouts and swing_1w chasing; prefer NO_ACTION over catching falling knives.",
    },
    "SIDEWAYS_CHOP": {
        "posture": "Range-bound/mixed tape; focus on valuation resets & cash-flow durability.",
        "allowed_screeners": ["under_valued", "self_pe_reset_compounders", "rel_sector_compounders", "ocf_compounders_5y", "smart_money", "quality_growth", "backup_value"],
        "preferred_screener": "self_pe_reset_compounders",
        "rank_preset": "value",
        "block_breakouts": True,
        "notes": "Buy strict margin of safety only; avoid breakout whipsaws.",
    },
    "UNKNOWN": {
        "posture": "Regime signals unavailable; default to conservative quality only.",
        "allowed_screeners": ["quality_growth", "ocf_compounders_5y"],
        "preferred_screener": "quality_growth",
        "rank_preset": "quality",
        "block_breakouts": True,
        "notes": "Missing regime signals — block aggressive breakouts until data is restored.",
    },
}


def get_regime_playbook(
    regime: dict[str, Any] | None,
    *,
    horizon: str = "auto",
    available_screeners: list[str] | None = None,
) -> dict[str, Any]:
    """Return the deterministic Strategy Playbook for a classified market regime."""
    r = regime or {}
    sub = str(r.get("sub_regime") or "").strip().upper()
    if sub not in REGIME_PLAYBOOKS:
        stance = str(r.get("stance") or "").strip().upper()
        if stance == "RISK_ON":
            sub = "BULL_EXPANSION"
        elif stance == "RISK_OFF":
            sub = "BULL_PULLBACK" if str(r.get("structural_trend") or "").upper() == "BULLISH" else "BEAR_DEFENSIVE"
        elif stance == "NEUTRAL":
            sub = "SIDEWAYS_CHOP"
        else:
            sub = "UNKNOWN"

    base = REGIME_PLAYBOOKS[sub]
    allowed = list(base["allowed_screeners"])
    block_bo = bool(base["block_breakouts"])

    # Allow selective swing breakouts on EARLY_RECOVERY only when explicitly requested
    if sub == "EARLY_RECOVERY" and horizon == "swing_1w":
        for k in ("rel_momentum_leaders", "momentum_breakout"):
            if k not in allowed:
                allowed.append(k)
        block_bo = False

    if available_screeners:
        avail_set = set(available_screeners)
        filtered = [k for k in allowed if k in avail_set]
        if filtered:
            allowed = filtered
        else:
            allowed = list(available_screeners)

    pref = base["preferred_screener"]
    if pref not in allowed:
        pref = allowed[0] if allowed else "quality_growth"

    return {
        "sub_regime": sub,
        "posture": base["posture"],
        "allowed_screeners": allowed,
        "preferred_screener": pref,
        "rank_preset": base["rank_preset"],
        "block_breakouts": block_bo,
        "notes": base["notes"],
    }


def format_session_header(now: Any = None) -> str:
    """Compact 1-line IST date, market session, and Indian earnings-season header."""
    from datetime import datetime, timedelta, timezone

    ist = timezone(timedelta(hours=5, minutes=30))
    if isinstance(now, datetime):
        dt = now.astimezone(ist) if now.tzinfo is not None else now.replace(tzinfo=ist)
    else:
        dt = datetime.now(ist)

    day_str = dt.strftime("%Y-%m-%d %a")
    mins = dt.hour * 60 + dt.minute
    if dt.weekday() >= 5:
        session = "Weekend"
    elif 9 * 60 + 15 <= mins <= 15 * 60 + 30:
        session = "Intraday Live"
    elif mins < 9 * 60 + 15:
        session = "Pre-Market"
    else:
        session = "After-Hours (EOD)"

    md = (dt.month, dt.day)
    in_results = (
        ((1, 10) <= md <= (2, 15))
        or ((4, 15) <= md <= (5, 31))
        or ((7, 15) <= md <= (8, 15))
        or ((10, 15) <= md <= (11, 15))
    )
    season = "Results Season" if in_results else "Off-Results Season"
    return f"{day_str} | {session} | {season}"


def format_market_context_brief(
    pulse: dict[str, Any] | None,
    regime: dict[str, Any] | None = None,
    *,
    now: Any = None,
) -> str:
    """Render a compact (~120-160 token) brief consuming EVERY collected market signal."""
    p = pulse or {}
    r = regime or {}
    lines: list[str] = [format_session_header(now)]

    stance = r.get("stance", "NEUTRAL")
    score = r.get("score", 0.0)
    dq = r.get("data_quality", "missing")
    miss = r.get("missing_signals") or []
    miss_txt = f" | missing={','.join(miss)}" if miss else ""
    sub_bits: list[str] = []
    if r.get("sub_regime"):
        sub_bits.append(f"sub_regime={r['sub_regime']}")
    if r.get("tape_1d") and r.get("tape_1d") != "unknown":
        sub_bits.append(f"tape_1d={r['tape_1d']}")
    if r.get("structural_trend") and r.get("structural_trend") != "unknown":
        sub_bits.append(f"structural={r['structural_trend']}")
    sub_txt = f", {', '.join(sub_bits)}" if sub_bits else ""
    lines.append(f"Regime: {stance} (score={score}{sub_txt}, quality={dq}{miss_txt})")

    pulse_dt = str(p.get("captured_at") or "")[:10]
    idx = p.get("indices") or {}
    if idx:
        idx_lbl = f"Today Indices ({pulse_dt})" if pulse_dt else "Today Indices"
        lines.append(f"{idx_lbl}: " + ", ".join(f"{k} {v}" for k, v in idx.items()))
    if p.get("gift_nifty_note"):
        lines.append(f"Gift Nifty: {p['gift_nifty_note']}")

    b = p.get("breadth") or {}
    sb = p.get("sensex_breadth") or {}
    b_parts: list[str] = []
    if b.get("advances") is not None:
        b_parts.append(f"NIFTY50 {b['advances']}A/{b['declines']}D (ratio {b.get('ratio')})")
    if sb.get("advances") is not None:
        b_parts.append(f"SENSEX {sb['advances']}A/{sb['declines']}D (ratio {sb.get('ratio')})")
    if p.get("india_vix") is not None:
        v5 = p.get("india_vix_chg_5d_pct")
        v_txt = f"India VIX {p['india_vix']}" + (f" (5D {v5:+.1f}%)" if v5 is not None else "")
        b_parts.append(v_txt)
    fd = p.get("fii_dii_net_cr") or {}
    if fd.get("fii") is not None or fd.get("dii") is not None:
        b_parts.append(f"FII {fd.get('fii', 'n/a')} Cr / DII {fd.get('dii', 'n/a')} Cr")
    if b_parts:
        lines.append("Internals: " + " | ".join(b_parts))

    broad = p.get("broad_indices") or {}
    if broad:
        as_of = p.get("broad_indices_as_of") or next((str(v.get("as_of") or "") for v in broad.values() if v.get("as_of")), "")
        items = [
            f"{k} 1M {v.get('ret_1m_pct'):+.1f}% (50D {v.get('pct_vs_dma50'):+.1f}%)"
            for k, v in broad.items()
            if v.get("ret_1m_pct") is not None and v.get("pct_vs_dma50") is not None
        ]
        if items:
            lines.append(f"Cap Structure ({as_of}): " + "; ".join(items))

    sec_rot = p.get("sector_rotation") or []
    if sec_rot:
        sec_as_of = str(sec_rot[0].get("as_of") or "")
        sec_lbl = f"Sector Rotation (1M, Upstox {sec_as_of})" if sec_as_of else "Sector Rotation (1M)"
        top3 = ", ".join(f"{s['sector']} {s['ret_1m_pct']:+.1f}%" for s in sec_rot[:3] if s.get("ret_1m_pct") is not None)
        bot3 = ", ".join(f"{s['sector']} {s['ret_1m_pct']:+.1f}%" for s in reversed(sec_rot[-3:]) if s.get("ret_1m_pct") is not None)
        lines.append(f"{sec_lbl}: Leading [{top3}] | Lagging [{bot3}]")
        if pulse_dt and sec_as_of and sec_as_of != pulse_dt:
            lines.append(f"Date Alignment Note: Trendlyne pulse is {pulse_dt}; Upstox completed EOD bars are {sec_as_of}.")
    elif p.get("weak_sectors") or p.get("top_sectors"):
        lines.append(f"Sectors (1D Trendlyne): Top={p.get('top_sectors') or []} | Weak={p.get('weak_sectors') or []}")

    gm = p.get("global_macro") or {}
    if gm.get("assets"):
        bd = gm.get("backdrop") or {}
        a = gm["assets"]
        m_bits = [f"{k} {v['price']} ({v['chg_1m_pct']:+.1f}%)" for k, v in a.items() if v.get("price") is not None and v.get("chg_1m_pct") is not None]
        lines.append(f"Global Macro ({bd.get('stance', 'NEUTRAL')}): " + ", ".join(m_bits))

    mmi = p.get("tickertape_mmi") or {}
    cnn = p.get("cnn_fear_greed") or {}
    s_bits: list[str] = []
    if mmi.get("value") is not None:
        s_bits.append(f"MMI {mmi['value']} ({mmi.get('zone', '')})")
    if cnn.get("score") is not None:
        s_bits.append(f"US CNN F&G {cnn['score']} ({cnn.get('rating', '')})")
    if s_bits:
        lines.append("Mood: " + " | ".join(s_bits))

    nh = p.get("new_52w_high") or []
    nl = p.get("new_52w_low") or []
    if nh or nl:
        lines.append(f"52W Extremes: High={','.join(nh[:5])} | Low={','.join(nl[:5])}")

    poi = p.get("participants_oi") or {}
    if poi.get("status") == "ok" and poi.get("summary"):
        lines.append(f"F&O OI (Smart Money): {poi['summary']}")

    ir = p.get("industry_results") or {}
    if ir.get("status") == "ok" and ir.get("summary"):
        lines.append(f"Industry Earnings Breadth: {ir['summary']}")

    esb = p.get("equi_sector_breadth") or {}
    if esb.get("status") == "ok" and esb.get("summary"):
        lines.append(f"Equi-Weighted Breadth: {esb['summary']}")

    gi = p.get("group_insider") or {}
    if gi.get("status") == "ok" and gi.get("summary"):
        lines.append(f"Market Insider/SAST: {gi['summary']}")

    return "\n".join(lines)


_SECTOR_ALIAS_TO_INDEX: dict[str, tuple[str, ...]] = {
    "IT": ("software", "it consulting", "it software", "it services", "information technology", "tech"),
    "PHARMA": ("pharma", "pharmaceutical", "biotech", "healthcare", "hospital"),
    "AUTO": ("auto", "automobile", "tyre", "2/3 wheeler", "commercial vehicle"),
    "METAL": ("metal", "mining", "steel", "iron", "aluminium", "copper", "zinc", "ferro"),
    "FMCG": ("fmcg", "packaged food", "personal product", "household", "beverage", "tobacco"),
    "PSU_BANK": ("psu bank", "public sector bank"),
    "PVT_BANK": ("private bank", "private sector bank", "banking", "banks"),
    "ENERGY": ("oil", "gas", "energy", "power", "refiner", "petro"),
    "REALTY": ("realty", "real estate", "property"),
}

_COMPANY_MATCH_SUFFIX_RE = re.compile(
    r"\b(?:ltd|limited|india|industries|industry|corp|corporation|co|company|inc|plc|pvt|private|the)\b",
    re.I,
)
_INDUSTRY_GENERIC_TOKENS = {
    "and", "or", "other", "misc", "products", "services", "sector", "sectoral",
    "banks", "bank", "financial", "finance", "companies", "company",
    "industries", "industry", "equipment", "parts",
}


def _normalize_company_match(raw: Any) -> str:
    s = re.sub(r"[^a-z0-9]+", " ", str(raw or "").lower())
    s = _COMPANY_MATCH_SUFFIX_RE.sub(" ", s)
    return re.sub(r"\s+", " ", s).strip()


# Whitespace-/case-insensitive Trendlyne CSV column aliases so rank_candidates and
# deterministic guardrails resolve live export headers identically to canonical names.
_RANK_COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "durability score": ("Durability Score", "Trendlyne Durability Score"),
    "valuation score": ("Valuation Score", "Trendlyne Valuation Score"),
    "momentum score": ("Momentum Score", "Trendlyne Momentum Score"),
    "roe annual %": ("ROE Ann %", "ROE Annual %", "ROE %", "Return on Equity %"),
    "roce annual %": ("ROCE Ann %", "ROCE Annual %", "ROCE %"),
    "net profit yoy growth %": (
        # Annual/FY aliases first: quarterly growth must never be resolved as YoY.
        "PAT YoY Gr FY%",
        "Net Profit YoY Growth %",
        "Net Profit Annual YoY Growth %",
        "Net Profit Ann YoY Growth %",
        "Net Profit YoY %",
        "Profit Growth YoY %",
        "Net Profit Ann YoY %",
    ),
    "net profit annual yoy growth %": (
        "PAT YoY Gr FY%",
        "Net Profit Annual YoY Growth %",
        "Net Profit Ann YoY Growth %",
        "Net Profit YoY Growth %",
        "Profit Growth YoY %",
        "Net Profit Ann YoY %",
    ),
    "pat yoy gr qtr%": (
        "PAT YoY Gr Qtr%",
        "Net Profit Qtr Growth YoY %",
        "Net Profit Qtr YoY Growth %",
    ),
    "revenue yoy growth %": (
        "Rev Growth Ann YoY %",
        "Revenue YoY Growth %",
        "Revenue Growth Annual YoY %",
        "Revenue Growth YoY %",
        "Sales Growth YoY %",
        "Total Rev YoY Growth %",
    ),
    "revenue growth annual yoy %": (
        "Rev Growth Ann YoY %",
        "Revenue Growth Annual YoY %",
        "Revenue YoY Growth %",
        "Revenue Growth YoY %",
        "Sales Growth YoY %",
        "Total Rev YoY Growth %",
    ),
    "rev yoy gr qtr%": (
        "Rev YoY Gr Qtr%",
        "Rev Growth Qtr YoY %",
        "Revenue Growth Qtr YoY %",
        "Revenue YoY Growth Qtr %",
    ),
    "net profit qoq growth %": ("Net Profit QoQ Growth %", "PAT QoQ Gr %", "Net Profit Qtr YoY %"),
    "revenue qoq growth %": ("Revenue QoQ Growth %", "Rev Growth QoQ %", "Rev Qtr YoY %", "Rev Growth Qtr QoQ %"),
    "day volume multiple of week": ("Day volume multiple of week", "Volume Shock", "Day Vol Multiple"),
    "pe ttm": ("PE TTM", "PE TTM Price to Earnings", "TTM PE"),
    "pbv adjusted": ("PBV Adjusted", "Price to Book Value", "PBV"),
    "debt to equity": ("Debt to Equity", "Debt/Equity", "Total Debt to Total Equity Annual"),
    "debt/equity": ("Debt/Equity", "Debt to Equity", "Total Debt to Total Equity Annual"),
    "total debt to total equity annual": ("Total Debt to Total Equity Annual", "Debt/Equity", "Debt to Equity"),
    "interest coverage ratio annual": ("Interest Coverage Ratio Annual", "Interest Coverage Ratio"),
    "interest coverage ratio": ("Interest Coverage Ratio", "Interest Coverage Ratio Annual"),
    "prom pledge qtr%": ("Prom Pledge Qtr%", "Promoter holding pledge percentage % Qtr"),
    "promoter holding pledge percentage % qtr": (
        "Promoter holding pledge percentage % Qtr",
        "Prom Pledge Qtr%",
    ),
}


def _lookup_norm_col(row: dict[str, Any], canonical_col: str) -> Any:
    """Resolve column value ignoring repeated spaces/case and matching Trendlyne CSV aliases."""
    norm_row = {" ".join(str(k).split()).lower(): v for k, v in row.items()}
    key_norm = " ".join(canonical_col.split()).lower()

    def _usable(raw: Any) -> bool:
        return _to_float(raw) is not None

    if key_norm in norm_row and _usable(norm_row[key_norm]):
        return norm_row[key_norm]
    for alias in _RANK_COLUMN_ALIASES.get(key_norm, ()):
        an = " ".join(alias.split()).lower()
        if an in norm_row and _usable(norm_row[an]):
            return norm_row[an]
    return None


def metric_float(row: dict[str, Any] | None, *canonical_cols: str) -> float | None:
    """Resolve the first present numeric metric across normalized/aliased column names.

    Missing and explicit 0.0 are distinguished: 0.0 is a real value and is returned.
    """
    if not isinstance(row, dict):
        return None
    for col in canonical_cols:
        val = _to_float(_lookup_norm_col(row, col))
        if val is not None:
            return val
    return None


def _match_sector_code(sec_txt: str, sec_code: str) -> bool:
    code = sec_code.strip().upper()
    if not sec_txt or not code:
        return False
    low = sec_txt.lower()
    if code == "PVT_BANK" and ("public sector" in low or re.search(r"\bpsu\b", low)):
        return False
    aliases = _SECTOR_ALIAS_TO_INDEX.get(code, ())
    for alias in aliases:
        if re.search(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", low):
            return True
    phrase = re.escape(code.replace("_", " ").lower())
    return bool(re.search(rf"(?<![a-z0-9]){phrase}(?![a-z0-9])", low))


def match_industry_entry(sec_txt: str, entries: list[dict[str, Any]] | None) -> dict[str, Any] | None:
    """Match a stock sector/industry string against Trendlyne industry_results entries.

    Requires an exact normalized phrase or meaningful multi-token overlap so adjacent
    industries such as public-sector vs private-sector banks never collide on a generic token.
    """
    txt = re.sub(r"\s+", " ", str(sec_txt or "").lower().strip())
    if not txt or not entries:
        return None
    txt_tokens = {
        t for t in re.findall(r"[a-z0-9]+", txt)
        if len(t) >= 4 and t not in _INDUSTRY_GENERIC_TOKENS
    }
    for item in entries:
        if not isinstance(item, dict):
            continue
        ind = re.sub(r"\s+", " ", str(item.get("industry") or "").lower().strip())
        if not ind:
            continue
        ind_tokens = {
            t for t in re.findall(r"[a-z0-9]+", ind)
            if len(t) >= 4 and t not in _INDUSTRY_GENERIC_TOKENS
        }
        if ind == txt:
            return item
        # Generic single-word industries (Banks, Finance, Power, ...) must not act as
        # substrings; require at least one distinctive token for phrase matching.
        if ind_tokens and (ind in txt or (len(txt) >= 4 and txt in ind)):
            return item
        if not ind_tokens or not txt_tokens:
            continue
        overlap = ind_tokens & txt_tokens
        if overlap and (len(overlap) >= 2 or len(ind_tokens) == 1 or overlap == ind_tokens):
            return item
    return None


def match_insider_stock(
    ticker: str,
    stock_name: str,
    group_insider: dict[str, Any] | None,
) -> tuple[bool, bool]:
    """Return (promoter_buy_match, promoter_disposal_match) using exact ticker/name match."""
    if not isinstance(group_insider, dict) or not group_insider:
        return False, False
    tk_u = str(ticker or "").strip().upper()
    name_clean = _normalize_company_match(stock_name)

    def _hits(entries: Any) -> bool:
        for it in entries or []:
            if not isinstance(it, dict):
                continue
            raw_tk = str(it.get("ticker") or "").strip().upper()
            raw_st = str(it.get("stock") or "").strip()
            if not raw_tk and not raw_st:
                continue
            if tk_u and raw_tk and raw_tk == tk_u:
                return True
            if tk_u and raw_st and (raw_st.upper() == tk_u or re.search(rf"\({re.escape(tk_u)}\)", raw_st, re.I)):
                return True
            st_clean = _normalize_company_match(raw_st)
            if name_clean and len(name_clean) >= 4 and st_clean == name_clean:
                return True
            # Group-insider parser truncates company names to 45 chars (possibly mid-word);
            # compare compact alphanumeric strings so strict truncation prefixes still match.
            raw_compact = re.sub(r"[^a-z0-9]+", "", raw_st.lower())
            full_compact = re.sub(r"[^a-z0-9]+", "", str(stock_name or "").lower())
            if len(raw_st) >= 45 and len(raw_compact) >= 6 and full_compact.startswith(raw_compact):
                return True
        return False

    return _hits(group_insider.get("promoter_market_buys")), _hits(group_insider.get("promoter_disposals"))


def rank_candidates(
    rows: list[dict[str, Any]],
    preset: str = "quality",
    top_n: int | None = None,
    sector_rotation: list[dict[str, Any]] | None = None,
    rapid_results_tickers: set[str] | None = None,
    consensus_upside_by_ticker: dict[str, float] | None = None,
    *,
    industry_results: dict[str, Any] | None = None,
    group_insider: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Deterministically score & sort rows using min-max normalized factor weights."""
    if not rows:
        return []
    weights = RANK_PRESETS.get(preset, RANK_PRESETS["quality"])

    top_sector_items = [
        s for s in (sector_rotation or [])[:3]
        if isinstance(s, dict) and (_to_float(s.get("ret_1m_pct")) or 0.0) > 0.0
    ]
    bot_sector_items = [
        s for s in (sector_rotation or [])[-3:]
        if isinstance(s, dict) and _to_float(s.get("ret_1m_pct")) is not None and float(_to_float(s.get("ret_1m_pct"))) < -2.0
    ] if sector_rotation else []
    rr_set = {str(t).strip().upper() for t in (rapid_results_tickers or set()) if str(t).strip()}
    cu_map = {
        str(k).strip().upper(): _to_float(v)
        for k, v in (consensus_upside_by_ticker or {}).items()
        if str(k).strip()
    }

    col_vals: dict[str, list[float | None]] = {}
    col_bounds: dict[str, tuple[float, float]] = {}
    for key, (col, _w, _hi) in weights.items():
        vals = [_to_float(_lookup_norm_col(r, col)) for r in rows]
        nums = [v for v in vals if v is not None]
        # Fall back to QoQ column only when YoY column is absent across the batch
        if not nums and "YoY" in col:
            qoq_col = col.replace("YoY", "QoQ")
            vals = [_to_float(_lookup_norm_col(r, qoq_col)) for r in rows]
            nums = [v for v in vals if v is not None]
        if nums:
            col_vals[key] = vals
            col_bounds[key] = (min(nums), max(nums))

    scored: list[dict[str, Any]] = []
    for idx, row in enumerate(rows):
        total_w = 0.0
        weighted_sum = 0.0
        for key, (_col, weight, higher_is_better) in weights.items():
            if key not in col_vals:
                continue
            val = col_vals[key][idx]
            if val is None:
                continue
            lo, hi = col_bounds[key]
            norm = 0.5 if hi == lo else (val - lo) / (hi - lo)
            if not higher_is_better:
                norm = 1.0 - norm
            weighted_sum += norm * weight
            total_w += weight

        base_score = (weighted_sum / total_w) * 100.0 if total_w > 0 else 0.0
        bonus = 0.0
        bonus_tags: list[str] = []

        if top_sector_items or bot_sector_items:
            sec_txt = " ".join(
                str(row.get(k) or "")
                for k in ("Sector", "Sector Name", "Industry", "Industry Name", "sector", "industry")
                if row.get(k)
            ).lower().strip()
            matched_top = next((s for s in top_sector_items if _match_sector_code(sec_txt, str(s.get("sector") or ""))), None)
            if matched_top is not None:
                bonus += 4.0
                bonus_tags.append(f"sector_lead:{matched_top.get('sector')}")
            else:
                matched_bot = next((s for s in bot_sector_items if _match_sector_code(sec_txt, str(s.get("sector") or ""))), None)
                if matched_bot is not None:
                    bonus -= 3.0
                    bonus_tags.append(f"sector_lag:{matched_bot.get('sector')}")

        ticker = str(row.get("ticker") or "").strip().upper()
        if ticker and ticker in rr_set:
            bonus += 3.0
            bonus_tags.append("rapid_results")
        if ticker and cu_map.get(ticker) is not None and float(cu_map[ticker]) >= 15.0:
            bonus += 2.0
            bonus_tags.append("consensus_upside")

        if isinstance(industry_results, dict):
            sec_txt_ind = " ".join(
                str(row.get(k) or "")
                for k in ("Sector", "Sector Name", "Industry", "Industry Name", "sector", "industry")
                if row.get(k)
            ).lower().strip()
            if sec_txt_ind:
                top_ind = match_industry_entry(sec_txt_ind, industry_results.get("top") or [])
                if top_ind is not None:
                    bonus += 3.0
                    bonus_tags.append(f"ind_top:{str(top_ind.get('industry') or '')[:18]}")
                else:
                    weak_ind = match_industry_entry(sec_txt_ind, industry_results.get("weak") or [])
                    if weak_ind is not None:
                        bonus -= 3.0
                        bonus_tags.append(f"ind_weak:{str(weak_ind.get('industry') or '')[:18]}")

        if isinstance(group_insider, dict):
            st_name = str(row.get("stock_name") or row.get("Stock") or row.get("Stock Name") or row.get("Name") or "")
            gi_buy, gi_sell = match_insider_stock(ticker, st_name, group_insider)
            if gi_buy:
                bonus += 2.0
                bonus_tags.append("group_insider_buy")
            if gi_sell:
                bonus -= 3.0
                bonus_tags.append("group_insider_sell")

        item = dict(row)
        item["rank_score"] = round(base_score + bonus, 2)
        item["rank_preset"] = preset if preset in RANK_PRESETS else "quality"
        if bonus_tags:
            item["rank_bonus_tags"] = bonus_tags
        scored.append(item)

    scored.sort(key=lambda r: (float(r.get("rank_score", 0.0)), str(r.get("ticker", ""))), reverse=True)
    return scored[:top_n] if top_n is not None else scored


def scan_diff(
    today_rows: list[dict[str, Any]],
    previous_rows: list[dict[str, Any]],
    score_field: str = "Durability Score",
    min_delta: float = 1.0,
) -> dict[str, Any]:
    """Compare today's shortlist against a previous run to spotlight deltas."""
    prev_map: dict[str, dict[str, Any]] = {
        str(r.get("ticker", "")).strip().upper(): r
        for r in previous_rows
        if str(r.get("ticker", "")).strip()
    }
    today_tickers: set[str] = set()
    annotated: list[dict[str, Any]] = []

    for row in today_rows:
        ticker = str(row.get("ticker", "")).strip().upper()
        if not ticker:
            continue
        today_tickers.add(ticker)
        item = dict(row)
        prev = prev_map.get(ticker)
        if prev is None:
            item["scan_diff_status"] = "NEW"
            item["score_delta"] = None
        else:
            cur_s = _to_float(row.get(score_field))
            prev_s = _to_float(prev.get(score_field))
            if cur_s is not None and prev_s is not None:
                delta = round(cur_s - prev_s, 2)
                item["score_delta"] = delta
                if delta >= min_delta:
                    item["scan_diff_status"] = "SCORE_UP"
                elif delta <= -min_delta:
                    item["scan_diff_status"] = "SCORE_DOWN"
                else:
                    item["scan_diff_status"] = "UNCHANGED"
            else:
                item["score_delta"] = None
                item["scan_diff_status"] = "UNCHANGED"
        annotated.append(item)

    dropped = sorted(t for t in prev_map if t not in today_tickers)
    counts = {
        "NEW": sum(1 for r in annotated if r["scan_diff_status"] == "NEW"),
        "SCORE_UP": sum(1 for r in annotated if r["scan_diff_status"] == "SCORE_UP"),
        "SCORE_DOWN": sum(1 for r in annotated if r["scan_diff_status"] == "SCORE_DOWN"),
        "UNCHANGED": sum(1 for r in annotated if r["scan_diff_status"] == "UNCHANGED"),
        "DROPPED": len(dropped),
    }
    return {"rows": annotated, "dropped_tickers": dropped, "counts": counts}


def _extract_rsi_macd(tech_txt: str) -> tuple[float | None, float | None, float | None]:
    rsi = macd = fall_52w = None
    rsi_m = re.search(r"rsi[^0-9]{0,10}(\d{1,2}(?:\.\d+)?)", tech_txt, re.I)
    if rsi_m:
        rsi = float(rsi_m.group(1))
    macd_m = re.search(r"macd[^0-9+-]{0,8}([+-]?\d+(?:\.\d+)?)", tech_txt, re.I)
    if macd_m:
        macd = float(macd_m.group(1))
    fall_m = re.search(r"(\d+(?:\.\d+)?)\s*%\s*fall\s*from\s*52w", tech_txt, re.I)
    if fall_m:
        fall_52w = float(fall_m.group(1))
    return rsi, macd, fall_52w


def snapshot_parse_ok(snapshot: dict[str, Any] | None) -> bool:
    """Return False when a snapshot explicitly failed to extract useful evidence."""
    if not isinstance(snapshot, dict):
        return False
    status = str(snapshot.get("snapshot_status") or "").strip().lower()
    if status in ("empty", "failed", "unusable"):
        return False
    if status == "ok":
        return True
    # Legacy snapshots without explicit status: reject only clear all-placeholder payloads.
    summary_keys = ("dvm_summary", "technicals_summary", "ownership_summary")
    present = [str(snapshot.get(k) or "").strip().lower() for k in summary_keys if k in snapshot]
    if present and all(s in ("", "not detected on page text") for s in present):
        evidence_keys = (
            "recent_triggers", "upstox_tech", "financials_yoy", "shareholding",
            "delivery_summary", "consensus_summary", "insider_sast_summary",
        )
        return any(snapshot.get(k) for k in evidence_keys)
    return True


def check_red_flags(bundle: dict[str, Any]) -> list[dict[str, str]]:
    """Run deterministic BFSI-aware, YoY-first red-flag checks on a stock evidence bundle.

    Each returned item is {"code": ..., "severity": "critical"|"warning"|"info", "detail": ...}.
    """
    flags: list[dict[str, str]] = []
    metrics = bundle.get("metrics") or {}
    snapshot = bundle.get("snapshot") or {}
    shareholding = bundle.get("shareholding") or {}
    financials = bundle.get("financials") or {}
    peers = bundle.get("peers") or {}
    bfsi = is_bfsi_company(metrics, snapshot)

    snap_url = str(snapshot.get("url", ""))
    snap_url_valid = bool(snap_url and re.search(r"/equity/\d+/", snap_url, re.I))
    if not snap_url_valid:
        flags.append(
            {
                "code": "MISSING_VERIFIED_SNAPSHOT",
                "severity": "critical",
                "detail": "No verified Trendlyne /equity/<id>/ snapshot available.",
            }
        )
    elif not snapshot_parse_ok(snapshot):
        flags.append(
            {
                "code": "SNAPSHOT_PARSE_EMPTY",
                "severity": "critical",
                "detail": "Snapshot URL was reached but extraction returned no usable DVM/technical/ownership fields (possible DOM drift or partial page).",
            }
        )

    # YoY-first earnings & revenue checks (avoids false alarms on Indian seasonal QoQ swings)
    rev_yoy = metric_float(
        metrics,
        "Revenue YoY Growth %",
        "Revenue Growth Annual YoY %",
        "Rev YoY Gr Qtr%",
    )
    if rev_yoy is None:
        rev_yoy = _to_float(financials.get("revenue_yoy_pct"))
    np_yoy = metric_float(
        metrics,
        "Net Profit YoY Growth %",
        "Net Profit Annual YoY Growth %",
        "PAT YoY Gr Qtr%",
        "Net Profit Qtr Growth YoY %",
    )
    if np_yoy is None:
        np_yoy = _to_float(financials.get("pat_yoy_pct"))
    rev_qoq = metric_float(metrics, "Revenue QoQ Growth %")
    np_qoq = metric_float(metrics, "Net Profit QoQ Growth %")

    if rev_yoy is not None and np_yoy is not None:
        if rev_yoy <= -10.0 and np_yoy >= 10.0:
            flags.append(
                {
                    "code": "REVENUE_PROFIT_DIVERGENCE",
                    "severity": "warning",
                    "detail": f"YoY divergence: Rev YoY {rev_yoy:+.2f}% vs PAT YoY {np_yoy:+.2f}% (check other income/one-offs).",
                }
            )
    elif rev_qoq is not None and np_qoq is not None and rev_qoq <= -15.0 and np_qoq >= 15.0:
        flags.append(
            {
                "code": "SEASONAL_NOTE",
                "severity": "info",
                "detail": f"QoQ divergence only (Rev {rev_qoq:+.2f}% vs PAT {np_qoq:+.2f}%); verify YoY seasonality.",
            }
        )

    if rev_yoy is not None:
        if rev_yoy <= -15.0:
            flags.append(
                {
                    "code": "SHARP_REVENUE_DROP",
                    "severity": "warning",
                    "detail": f"Revenue YoY fell {rev_yoy:.2f}%.",
                }
            )
    elif rev_qoq is not None and rev_qoq <= -25.0:
        flags.append(
            {
                "code": "SHARP_REVENUE_DROP",
                "severity": "warning",
                "detail": f"Revenue QoQ fell {rev_qoq:.2f}% (YoY missing; check seasonality).",
            }
        )

    if np_yoy is not None:
        if np_yoy <= -20.0:
            flags.append(
                {
                    "code": "SHARP_PROFIT_DROP",
                    "severity": "critical",
                    "detail": f"Net Profit YoY fell {np_yoy:.2f}%.",
                }
            )
    elif np_qoq is not None and np_qoq <= -25.0:
        flags.append(
            {
                "code": "SHARP_PROFIT_DROP",
                "severity": "warning",
                "detail": f"Net Profit QoQ fell {np_qoq:.2f}% (YoY missing; check seasonality).",
            }
        )

    # Annual-vs-Quarterly deceleration guard (catches SKMEGGPROD / COFORGE stale-annual illusions)
    ann_rev_yoy = metric_float(metrics, "Revenue Growth Annual YoY %")
    if ann_rev_yoy is None:
        ann_rev_yoy = _to_float(financials.get("annual_revenue_yoy_pct"))
    qtr_rev_yoy = _to_float(financials.get("revenue_yoy_pct"))
    if qtr_rev_yoy is None:
        qtr_rev_yoy = metric_float(metrics, "Rev YoY Gr Qtr%")
    ann_pat_yoy = metric_float(metrics, "Net Profit Annual YoY Growth %")
    if ann_pat_yoy is None:
        ann_pat_yoy = _to_float(financials.get("annual_pat_yoy_pct"))
    qtr_pat_yoy = _to_float(financials.get("pat_yoy_pct"))
    if qtr_pat_yoy is None:
        qtr_pat_yoy = metric_float(metrics, "PAT YoY Gr Qtr%")
    decel_bits: list[str] = []
    if ann_rev_yoy is not None and qtr_rev_yoy is not None and ann_rev_yoy >= 20.0 and qtr_rev_yoy < 0.0:
        decel_bits.append(f"Rev annual {ann_rev_yoy:+.1f}% vs latest Qtr YoY {qtr_rev_yoy:+.1f}%")
    if ann_pat_yoy is not None and qtr_pat_yoy is not None and ann_pat_yoy >= 20.0 and qtr_pat_yoy < 0.0:
        decel_bits.append(f"PAT annual {ann_pat_yoy:+.1f}% vs latest Qtr YoY {qtr_pat_yoy:+.1f}%")
    if decel_bits:
        flags.append(
            {
                "code": "QTR_DECEL_WARNING",
                "severity": "warning",
                "detail": f"Stale annual growth vs negative latest quarter ({'; '.join(decel_bits)}).",
            }
        )

    # Non-BFSI balance sheet & cash-flow checks (explicitly excluded for Banks/NBFCs/Insurers)
    if bfsi:
        pbv = metric_float(metrics, "PBV Adjusted")
        roe = metric_float(metrics, "ROE Annual %")
        if pbv is not None and roe is not None and roe > 0 and pbv > 3.5 and roe < 14.0:
            flags.append(
                {
                    "code": "BFSI_RICH_PB_VS_ROE",
                    "severity": "warning",
                    "detail": f"BFSI valuation rich: PBV {pbv:.2f} with ROE {roe:.1f}%.",
                }
            )
    else:
        cfo = _to_float(financials.get("cfo_annual"))
        if cfo is None:
            cfo = metric_float(metrics, "CFO Annual")
        pat = _to_float(financials.get("pat_annual"))
        if pat is None:
            pat = metric_float(metrics, "Net Profit Annual")
        if cfo is not None and pat is not None and pat > 0 and cfo < 0.7 * pat:
            flags.append(
                {
                    "code": "EARNINGS_QUALITY_LOW",
                    "severity": "critical",
                    "detail": f"CFO ({cfo:.1f}) is <70% of PAT ({pat:.1f}).",
                }
            )
        de = _to_float(financials.get("debt_to_equity"))
        if de is None:
            de = metric_float(metrics, "Debt to Equity", "Debt/Equity", "Total Debt to Total Equity Annual")
        if de is not None and de >= 1.5:
            flags.append(
                {
                    "code": "HIGH_DEBT",
                    "severity": "warning",
                    "detail": f"Debt/Equity is elevated ({de:.2f}).",
                }
            )
        icr = _to_float(financials.get("interest_coverage"))
        if icr is None:
            icr = metric_float(metrics, "Interest Coverage Ratio Annual", "Interest Coverage Ratio")
        if icr is not None and icr < 2.5:
            flags.append(
                {
                    "code": "LOW_INTEREST_COVERAGE",
                    "severity": "critical" if icr < 1.5 else "warning",
                    "detail": f"Weak Interest Coverage Ratio ({icr:.2f}x); debt-servicing risk.",
                }
            )

    mom = metric_float(metrics, "Momentum Score")
    if mom is not None and mom < 35.0:
        flags.append(
            {
                "code": "BEARISH_MOMENTUM",
                "severity": "warning",
                "detail": f"Momentum Score is weak ({mom:.2f}).",
            }
        )

    # Shareholding & institutional exit checks (also falls back to real Trendlyne CSV pledge column)
    pledge = _to_float(shareholding.get("promoter_pledge_pct"))
    if pledge is None:
        pledge = metric_float(metrics, "Prom Pledge Qtr%", "Promoter holding pledge percentage % Qtr")
    pledge_delta = _to_float(shareholding.get("promoter_pledge_qoq_change"))
    if pledge is not None and pledge >= 25.0:
        flags.append(
            {
                "code": "HIGH_PROMOTER_PLEDGE",
                "severity": "critical",
                "detail": f"Promoter pledge is high ({pledge:.1f}%).",
            }
        )
    elif pledge_delta is not None and pledge_delta >= 3.0:
        flags.append(
            {
                "code": "RISING_PROMOTER_PLEDGE",
                "severity": "warning",
                "detail": f"Promoter pledge rose {pledge_delta:+.1f}% QoQ.",
            }
        )

    fii_chg = _to_float(shareholding.get("fii_qoq_change"))
    mf_chg = _to_float(shareholding.get("mf_qoq_change"))
    if fii_chg is not None and mf_chg is not None and fii_chg < -0.2 and mf_chg < -0.2:
        flags.append(
            {
                "code": "INSTITUTIONAL_EXIT",
                "severity": "warning",
                "detail": f"Both FII ({fii_chg:+.2f}%) and MF ({mf_chg:+.2f}%) trimmed stake QoQ.",
            }
        )

    # Peer valuation sanity check
    pe = metric_float(metrics, "PE TTM")
    peer_pe = _to_float(peers.get("median_pe"))
    if pe is not None and peer_pe is not None and peer_pe > 0 and pe > peer_pe * 1.5:
        flags.append(
            {
                "code": "RICH_VS_PEERS",
                "severity": "warning",
                "detail": f"PE TTM ({pe:.2f}) is >1.5x peer median ({peer_pe:.2f}).",
            }
        )

    # Cyclical/commodity peak trap guard (motivated by 13.8Y backtest losses: GRAPHITE/HEGAM/PCBL/NMDC)
    if not bfsi and is_cyclical_company(metrics, snapshot):
        roe_cyc = metric_float(metrics, "ROE Annual %")
        val_cyc = metric_float(metrics, "Valuation Score")
        if roe_cyc is not None and roe_cyc >= 25.0 and (
            (pe is not None and 0 < pe <= 12.0) or (val_cyc is not None and val_cyc >= 70.0)
        ):
            cheap_hint = f"PE {pe:.1f}" if (pe is not None and 0 < pe <= 12.0) else f"Val {val_cyc:.1f}"
            flags.append(
                {
                    "code": "CYCLICAL_PEAK_RISK",
                    "severity": "warning",
                    "detail": (
                        f"Cyclical sector shows peak-style ROE ({roe_cyc:.1f}%) with cheap trailing {cheap_hint}; "
                        "commodity cycles often top when trailing metrics look best — check spread/cycle outlook."
                    ),
                }
            )
        elif roe_cyc is not None and roe_cyc >= 18.0 and np_yoy is not None and np_yoy < 0.0:
            flags.append(
                {
                    "code": "CYCLICAL_PEAK_RISK",
                    "severity": "warning",
                    "detail": (
                        f"Cyclical rollover risk: annual ROE still {roe_cyc:.1f}% while latest YoY PAT turned "
                        f"negative ({np_yoy:+.1f}%)."
                    ),
                }
            )

    # Historical PE Sell Zone check (Trendlyne CSV column, case-insensitive)
    for k, v in metrics.items():
        if re.sub(r"\s+", " ", str(k)).strip().lower() == "is stock in pe sell zone":
            if str(v or "").strip().lower() in ("1", "1.0", "true", "yes"):
                flags.append(
                    {
                        "code": "PE_SELL_ZONE",
                        "severity": "warning",
                        "detail": "Stock is trading inside Trendlyne's historical PE Sell Zone.",
                    }
                )
            break

    # Thin-volume rally / fake breakout trap (skip on incomplete intraday bars!)
    up_tech = snapshot.get("upstox_tech") or {}
    r1w = _to_float(up_tech.get("ret_1w_pct"))
    r1m = _to_float(up_tech.get("ret_1m_pct"))
    v_ratio = _to_float(up_tech.get("vol_ratio_20d"))
    vol_partial = bool(up_tech.get("volume_partial"))
    if not vol_partial and v_ratio is not None and v_ratio <= 0.6 and (
        (r1w is not None and r1w >= 8.0) or (r1m is not None and r1m >= 15.0)
    ):
        move_desc = f"1W {r1w:+.1f}%" if (r1w is not None and r1w >= 8.0) else f"1M {r1m:+.1f}%"
        flags.append(
            {
                "code": "LOW_VOLUME_RALLY",
                "severity": "warning",
                "detail": f"Sharp rally ({move_desc}) on thin volume ({v_ratio:.2f}x 20d avg); fake-breakout risk.",
            }
        )

    # Technical timing checks (RSI / MACD / 52W fall -> FALLING_KNIFE)
    tech_txt = str(snapshot.get("technicals_summary", ""))
    rsi, macd, fall_52w = _extract_rsi_macd(tech_txt)
    if rsi is not None and rsi >= 78.0:
        flags.append(
            {
                "code": "OVERBOUGHT_RSI",
                "severity": "warning",
                "detail": f"Day RSI is overbought ({rsi:.1f}).",
            }
        )
    elif rsi is not None and rsi <= 25.0:
        flags.append(
            {
                "code": "OVERSOLD_RSI",
                "severity": "warning",
                "detail": f"Day RSI is deeply oversold ({rsi:.1f}).",
            }
        )
    if rsi is not None and macd is not None and rsi < 35.0 and macd < 0:
        if fall_52w is None or fall_52w >= 20.0:
            flags.append(
                {
                    "code": "FALLING_KNIFE",
                    "severity": "warning",
                    "detail": (
                        f"Weak entry timing: RSI {rsi:.1f}, MACD {macd:.1f}"
                        + (f", {fall_52w:.1f}% below 52W high" if fall_52w is not None else "")
                        + "."
                    ),
                }
            )

    # Priced-in / market-reaction guard (uses Upstox V3 technicals + matched events / risk filings)
    upstox_tech = snapshot.get("upstox_tech")
    matched_ev = snapshot.get("matched_events") or {}
    catalyst_pol = str(matched_ev.get("catalyst_polarity") or "none")
    has_risk_filing = bool(snapshot.get("red_flag_filings"))
    if upstox_tech or catalyst_pol != "none" or has_risk_filing:
        reaction = snapshot.get("news_reaction") or compute_news_reaction_flag(
            upstox_tech,
            catalyst_polarity=catalyst_pol,
            filings_risk=has_risk_filing,
        )
        r_code = str(reaction.get("code") or "")
        if r_code in ("ALREADY_PRICED_IN", "SELL_THE_NEWS_RISK", "UNPRICED_BAD_NEWS"):
            flags.append(
                {
                    "code": r_code,
                    "severity": str(reaction.get("severity") or "warning"),
                    "detail": str(reaction.get("detail") or r_code),
                }
            )

    # SEBI/Exchange ASM & GSM surveillance guard (critical protection for under_valued smallcaps!)
    surv = bundle.get("surveillance")
    surv_status = str(bundle.get("surveillance_status") or "").strip().lower()
    if isinstance(surv, dict) and surv:
        term = str(surv.get("term") or "ASM").strip()
        stage = str(surv.get("stage") or "").strip()
        is_crit = "gsm" in term.lower() or ("long term" in term.lower() and any(s in stage.lower() for s in ("ii", "iii", "iv", "2", "3", "4")))
        flags.append(
            {
                "code": "ASM_GSM_SURVEILLANCE",
                "severity": "critical" if is_crit else "warning",
                "detail": f"Active surveillance list: {term} {stage} (since {surv.get('entry_date') or 'n/a'}). High liquidity/margin risk.",
            }
        )
    elif surv_status and surv_status != "ok":
        flags.append(
            {
                "code": "ASM_GSM_DATA_UNAVAILABLE",
                "severity": "critical",
                "detail": f"ASM/GSM surveillance list unavailable ({surv_status}); cannot clear this stock safely.",
            }
        )

    # Sector headwind guard: warns when stock belongs to a lagging sector below its 50 DMA
    sec_rot = bundle.get("sector_rotation") or []
    sec_txt = " ".join(
        str(x)
        for x in (
            metrics.get("Sector", ""),
            metrics.get("Sector Name", ""),
            metrics.get("Industry", ""),
            metrics.get("Industry Name", ""),
            snapshot.get("sector", ""),
            snapshot.get("industry", ""),
        )
        if x
    ).lower().strip()
    if sec_rot and sec_txt and len(sec_rot) >= 3:
        bottom_3 = sec_rot[-3:]
        for s_item in bottom_3:
            s_code = str(s_item.get("sector") or "")
            s_vs50 = _to_float(s_item.get("pct_vs_dma50"))
            s_1m = _to_float(s_item.get("ret_1m_pct"))
            aliases = _SECTOR_ALIAS_TO_INDEX.get(s_code, ())
            if aliases and any(a in sec_txt for a in aliases) and s_vs50 is not None and s_vs50 < 0.0:
                flags.append(
                    {
                        "code": "SECTOR_HEADWIND",
                        "severity": "warning",
                        "detail": (
                            f"Stock sector matches lagging {s_code} index "
                            f"(1M {s_1m:+.1f}%, {s_vs50:+.1f}% vs 50DMA)."
                        ),
                    }
                )
                break

    # Liquidity guard: catches illiquid small/microcaps from real 20d avg traded value (Rs Cr/day)
    ut = snapshot.get("upstox_tech") or {}
    avg_tv = _to_float(ut.get("avg_tv_cr_20d"))
    if avg_tv is not None:
        if avg_tv < 0.5:
            flags.append(
                {
                    "code": "LOW_LIQUIDITY",
                    "severity": "critical",
                    "detail": f"Very thin liquidity (20d avg traded value Rs {avg_tv:.2f} Cr/day < 0.5 Cr); high slippage risk.",
                }
            )
        elif avg_tv < 2.0:
            flags.append(
                {
                    "code": "LOW_LIQUIDITY",
                    "severity": "warning",
                    "detail": f"Thin liquidity (20d avg traded value Rs {avg_tv:.2f} Cr/day < 2.0 Cr); use limit orders & small size.",
                }
            )

    # Unadjusted split/bonus price discontinuity guard (blocks false levels/R:R)
    if ut.get("corp_action_suspect"):
        jump_txt = f" ({ut.get('corp_action_jump_pct')}% on {ut.get('corp_action_date')})" if ut.get("corp_action_jump_pct") else ""
        ca_status = str(ut.get("corp_action_status") or "").upper()
        if ut.get("corp_action_verified") or ca_status == "VERIFIED":
            ca_type = str(ut.get("corp_action_type") or "CORPORATE ACTION")
            ca_ratio = str(ut.get("corp_action_ratio") or "")
            detail = (
                f"Verified corporate action ({ca_type} {ca_ratio} on {ut.get('corp_action_date')}); "
                "raw OHLCV is unadjusted so price levels are suspended until adjusted."
            )
        elif ca_status == "UNVERIFIED_MARKET_MOVE":
            detail = (
                f"Large price discontinuity{jump_txt} not matched to any NSE corporate action; "
                "could be a genuine crash/unadjusted data; verify before acting."
            )
        else:
            detail = f"Suspected unadjusted split/bonus price discontinuity{jump_txt}; verify corporate-action adjustment before acting."
        flags.append(
            {
                "code": "CORP_ACTION_SUSPECT",
                "severity": "critical",
                "detail": detail,
            }
        )

    # Volatility / overnight gap guard from real ATR-14 & worst 20d gap-down
    atr_pct = _to_float(ut.get("atr_14_pct"))
    max_gap_dn = _to_float(ut.get("max_gap_down_20d_pct"))
    vol_reasons: list[str] = []
    if atr_pct is not None and atr_pct >= 5.0:
        vol_reasons.append(f"ATR14 {atr_pct:.1f}%")
    if max_gap_dn is not None and max_gap_dn <= -8.0:
        vol_reasons.append(f"20d max gap-down {max_gap_dn:+.1f}%")
    if vol_reasons:
        flags.append(
            {
                "code": "EXTREME_VOLATILITY",
                "severity": "warning",
                "detail": f"Elevated swing/gap risk ({', '.join(vol_reasons)}); tighten sizing.",
            }
        )

    # Portfolio / Bench sector crowding guard (real rupee exposure beats watchlist count)
    book = bundle.get("book_context") or {}
    ks = book.get("kill_switch") or {}
    ks_level = str(ks.get("level") or "").upper()
    if ks_level == "RED":
        flags.append(
            {
                "code": "PORTFOLIO_KILL_SWITCH",
                "severity": "critical",
                "detail": "Portfolio kill-switch RED (" + ", ".join(str(x) for x in (ks.get("reasons") or [])) + "); block new entries and reduce risk.",
            }
        )
    elif ks_level == "AMBER":
        flags.append(
            {
                "code": "PORTFOLIO_RISK_REDUCED",
                "severity": "warning",
                "detail": "Portfolio kill-switch AMBER (" + ", ".join(str(x) for x in (ks.get("reasons") or [])) + "); size capped to HALF.",
            }
        )
    crowded_n = int(book.get("sector_bench_count") or 0)
    real_sec_wt = _to_float(book.get("sector_weight_pct"))
    max_sec_wt = _to_float(book.get("max_sector_weight_pct"))
    sec_label = str(book.get("sector") or metrics.get("Sector") or snapshot.get("sector") or "same sector")
    if bool(book.get("portfolio_configured")) and real_sec_wt is not None and max_sec_wt and real_sec_wt >= max_sec_wt * 0.85:
        flags.append(
            {
                "code": "SECTOR_CROWDING",
                "severity": "warning",
                "detail": (
                    f"Real portfolio already holds {real_sec_wt:.1f}% in {sec_label} "
                    f"(limit {max_sec_wt:.1f}%); watch sector concentration."
                ),
            }
        )
    elif crowded_n >= 3:
        flags.append(
            {
                "code": "SECTOR_CROWDING",
                "severity": "warning",
                "detail": f"Already tracking/holding {crowded_n} stock(s) in {sec_label} on the bench; watch factor concentration.",
            }
        )

    # Upcoming binary corporate event guard (official NSE event calendar: <= 7 days away)
    upcoming = bundle.get("upcoming_events") or []
    soon_bin = [
        e for e in upcoming
        if isinstance(e, dict) and e.get("is_binary", True) and 0 <= int(e.get("days_away", 99)) <= 7
    ]
    if soon_bin:
        ev = soon_bin[0]
        flags.append(
            {
                "code": "BINARY_EVENT_NEAR",
                "severity": "warning",
                "detail": (
                    f"Upcoming {ev.get('purpose') or 'Board Meeting'} on {ev.get('date')} "
                    f"(in {ev.get('days_away')}d); binary gap risk on fresh entries."
                ),
            }
        )

    # Governance risk alerts from Discover feed (auditor/FDA warning = critical; CFO/CEO/MD resignation = warning)
    disc_risks = bundle.get("discover_risk_alerts") or []
    if disc_risks:
        alert_texts: list[str] = []
        for a in disc_risks:
            if isinstance(a, str) and a.strip():
                alert_texts.append(a.strip())
            elif isinstance(a, dict):
                txt = str(a.get("headline") or a.get("detail") or a.get("text") or a.get("summary") or "").strip()
                if txt:
                    alert_texts.append(txt)
        if alert_texts:
            blob = " | ".join(alert_texts)
            is_crit_gov = bool(
                re.search(r"\b(?:auditor|fda|usfda|warning\s+letter|qualified\s+opinion|sebi\s+notice)\b", blob, re.I)
            )
            flags.append(
                {
                    "code": "GOVERNANCE_RISK",
                    "severity": "critical" if is_crit_gov else "warning",
                    "detail": f"Governance alert: {blob[:140]}",
                }
            )

    # Promoter selling guard (shareholding QoQ <= -0.5pp or recent insider_sast market disposal/sell)
    prom_reasons: list[str] = []
    prom_qoq = _to_float(shareholding.get("promoter_qoq_change"))
    if prom_qoq is None and isinstance(shareholding.get("qoq_change_pct"), dict):
        prom_qoq = _to_float(shareholding["qoq_change_pct"].get("promoter"))
    if prom_qoq is not None and prom_qoq <= -0.5:
        prom_reasons.append(f"promoter holding {prom_qoq:+.2f}pp QoQ")

    ins_sast = bundle.get("insider_sast") if isinstance(bundle.get("insider_sast"), dict) else (snapshot.get("insider_sast") if isinstance(snapshot.get("insider_sast"), dict) else {})
    ins_sig = str(ins_sast.get("signal") or snapshot.get("insider_signal") or "").strip().upper()
    has_ins_sell = ins_sig == "PROMOTER_DISPOSAL" or int(ins_sast.get("promoter_disposals") or 0) > 0
    if not has_ins_sell:
        for it in ins_sast.get("items") or []:
            if not isinstance(it, dict):
                continue
            cat = str(it.get("category") or "").lower()
            act = str(it.get("action") or "").lower()
            if ("promoter" in cat or not cat) and any(w in act for w in ("dispos", "sell", "sale")):
                has_ins_sell = True
                break
    if has_ins_sell:
        prom_reasons.append("recent insider/SAST promoter disposal")
    if prom_reasons:
        flags.append(
            {
                "code": "PROMOTER_SELLING",
                "severity": "warning",
                "detail": f"Promoter selling signal ({'; '.join(prom_reasons)}).",
            }
        )

    return flags


def classify_quality_and_timing(
    bundle: dict[str, Any],
    red_flags: list[dict[str, str]] | None = None,
    *,
    preferred_track: str | None = None,
) -> dict[str, Any]:
    """Decouple business quality, entry timing, and best-fit track (long_term vs swing)."""
    metrics = bundle.get("metrics") or {}
    snapshot = bundle.get("snapshot") or {}
    flags = red_flags if red_flags is not None else check_red_flags(bundle)
    codes = {f["code"] for f in flags}
    critical_codes = {f["code"] for f in flags if f.get("severity") == "critical"}

    dur = metric_float(metrics, "Durability Score") or 0.0
    val = metric_float(metrics, "Valuation Score") or 0.0
    mom = metric_float(metrics, "Momentum Score") or 0.0

    # Quality grade A/B/C
    if dur >= 75 and not (critical_codes & {"EARNINGS_QUALITY_LOW", "HIGH_PROMOTER_PLEDGE", "SHARP_PROFIT_DROP"}):
        quality_grade = "A"
    elif dur >= 55 and "HIGH_PROMOTER_PLEDGE" not in critical_codes:
        quality_grade = "B"
    else:
        quality_grade = "C"

    # Entry timing READY / WAIT / FALLING_KNIFE
    if "FALLING_KNIFE" in codes:
        entry_timing = "FALLING_KNIFE"
    elif (
        "OVERBOUGHT_RSI" in codes
        or "BEARISH_MOMENTUM" in codes
        or "ALREADY_PRICED_IN" in codes
        or "SELL_THE_NEWS_RISK" in codes
        or "LOW_VOLUME_RALLY" in codes
        or "PE_SELL_ZONE" in codes
        or "CORP_ACTION_SUSPECT" in codes
        or mom < 45.0
    ):
        entry_timing = "WAIT"
    else:
        entry_timing = "READY"

    # Suggest natural strategy track (explicit preferred_track overrides heuristic)
    pref = str(preferred_track or "").strip().lower()
    if pref in ("long_term", "swing"):
        track = pref
    elif entry_timing == "READY" and mom >= 60.0:
        track = "swing"
    elif quality_grade == "A" and val >= 50.0:
        track = "long_term"
    elif mom >= 55.0:
        track = "swing"
    else:
        track = "long_term"

    return {
        "is_bfsi": is_bfsi_company(metrics, snapshot),
        "quality_grade": quality_grade,
        "entry_timing": entry_timing,
        "track": track,
    }


def compute_news_reaction_flag(
    technicals: dict[str, Any] | None,
    *,
    catalyst_polarity: str = "none",
    filings_risk: bool = False,
) -> dict[str, Any]:
    """Zero-token priced-in / market-reaction check comparing news polarity vs price action.

    Uses read-only Upstox V3 technicals (ret_1w_pct, pct_vs_dma50, pct_vs_dma200, rsi_14, vol_ratio_20d)
    to avoid chasing spikes or catching 'sell-the-news' distribution after catalysts.
    """
    pol = (catalyst_polarity or "none").strip().lower()
    has_positive = pol == "positive"
    has_negative = pol == "negative" or bool(filings_risk)

    if not has_positive and not has_negative:
        return {"code": "NO_CATALYST", "severity": "none", "detail": "No matched event catalyst or risk filing."}

    tech = technicals or {}
    ret_1w = _to_float(tech.get("ret_1w_pct"))
    pct_50 = _to_float(tech.get("pct_vs_dma50"))
    pct_200 = _to_float(tech.get("pct_vs_dma200"))
    rsi = _to_float(tech.get("rsi_14"))
    vol_ratio = _to_float(tech.get("vol_ratio_20d"))
    vol_partial = bool(tech.get("volume_partial"))

    if ret_1w is None and pct_50 is None and rsi is None:
        return {
            "code": "REACTION_UNVERIFIED",
            "severity": "info",
            "detail": f"Catalyst polarity={pol}, but Upstox price-reaction metrics are missing.",
        }

    if has_positive:
        # Distribution into good news: negative 1W return on heavy completed-bar volume
        if not vol_partial and ret_1w is not None and ret_1w <= -3.0 and vol_ratio is not None and vol_ratio >= 1.5:
            return {
                "code": "SELL_THE_NEWS_RISK",
                "severity": "warning",
                "detail": (
                    f"Positive catalyst met selling ({ret_1w:+.1f}% 1W on {vol_ratio:.2f}x vol); "
                    "possible sell-the-news distribution."
                ),
            }
        # Already extended after rally -> avoid chasing
        extended_reasons: list[str] = []
        if ret_1w is not None and ret_1w >= 10.0:
            extended_reasons.append(f"1W {ret_1w:+.1f}%")
        if pct_50 is not None and pct_50 >= 15.0:
            extended_reasons.append(f"+{pct_50:.1f}% vs 50DMA")
        if rsi is not None and rsi >= 72.0:
            extended_reasons.append(f"RSI {rsi:.1f}")
        if extended_reasons:
            return {
                "code": "ALREADY_PRICED_IN",
                "severity": "warning",
                "detail": f"Positive news likely priced in ({', '.join(extended_reasons)}); do not chase.",
            }
        # Constructive early PEAD / drift zone
        if (
            (ret_1w is None or -3.0 <= ret_1w <= 7.0)
            and (pct_200 is None or pct_200 > -2.0)
            and (rsi is None or 45.0 <= rsi <= 68.0)
        ):
            bits = []
            if ret_1w is not None:
                bits.append(f"1W {ret_1w:+.1f}%")
            if rsi is not None:
                bits.append(f"RSI {rsi:.1f}")
            return {
                "code": "FRESH_CATALYST_SETUP",
                "severity": "info",
                "detail": f"Fresh positive catalyst without spike ({', '.join(bits) or 'contained price action'}).",
            }

    if has_negative and pct_50 is not None and pct_50 > 0.0:
        return {
            "code": "UNPRICED_BAD_NEWS",
            "severity": "warning",
            "detail": (
                f"Negative event/risk filing while price is still +{pct_50:.1f}% above 50DMA; "
                "downside may not be priced in."
            ),
        }

    return {
        "code": "NEUTRAL_REACTION",
        "severity": "none",
        "detail": f"Event polarity={pol} with contained price reaction.",
    }


SIZE_TIER_ORDER: tuple[str, ...] = ("NONE", "STARTER", "HALF", "FULL")


def cap_size_tier(requested: str | None, max_allowed: str) -> str:
    """Clamp requested size tier so it never exceeds the deterministic ceiling."""
    req = str(requested or "NONE").strip().upper()
    cap = str(max_allowed or "NONE").strip().upper()
    if req not in SIZE_TIER_ORDER:
        req = "NONE"
    if cap not in SIZE_TIER_ORDER:
        cap = "NONE"
    return SIZE_TIER_ORDER[min(SIZE_TIER_ORDER.index(req), SIZE_TIER_ORDER.index(cap))]


def compute_position_sizing_cap(
    bundle: dict[str, Any] | None = None,
    regime: dict[str, Any] | None = None,
    red_flags: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Deterministically cap maximum position size tier from regime, liquidity, ATR & red flags."""
    flags = red_flags if red_flags is not None else ((bundle or {}).get("red_flags") or [])
    by_code = {str(f.get("code") or ""): str(f.get("severity") or "info") for f in flags}
    stance = str((regime or {}).get("stance") or "NEUTRAL").strip().upper()

    max_tier = "FULL"
    reasons: list[str] = []

    if any(str(f.get("severity") or "") == "critical" for f in flags):
        max_tier = cap_size_tier(max_tier, "NONE")
        crit_codes = sorted({str(f.get("code") or "") for f in flags if f.get("severity") == "critical"})
        reasons.append(f"critical_flag:{','.join(crit_codes)}")

    book = (bundle or {}).get("book_context") or {}
    ks = book.get("kill_switch") or {}
    ks_level = str(ks.get("level") or "").upper()
    if ks_level == "RED":
        max_tier = "NONE"
        reasons.append("kill_switch_red:" + ",".join(str(x) for x in (ks.get("reasons") or [])))
    elif ks_level == "AMBER":
        max_tier = cap_size_tier(max_tier, "HALF")
        reasons.append("kill_switch_amber")

    if stance == "RISK_OFF":
        max_tier = cap_size_tier(max_tier, "HALF")
        reasons.append("regime:RISK_OFF")

    # Entry discipline: extended/chasing setups are capped to HALF unless already stricter
    ut_sz = ((bundle or {}).get("snapshot") or {}).get("upstox_tech") or {}
    rsi_sz = _to_float(ut_sz.get("rsi_14"))
    pct50_sz = _to_float(ut_sz.get("pct_vs_dma50"))
    if (rsi_sz is not None and rsi_sz >= 75.0) or (pct50_sz is not None and pct50_sz >= 18.0):
        max_tier = cap_size_tier(max_tier, "HALF")
        reasons.append("extended_entry:cap_HALF")

    if "ASM_GSM_SURVEILLANCE" in by_code and by_code["ASM_GSM_SURVEILLANCE"] != "critical":
        max_tier = cap_size_tier(max_tier, "STARTER")
        reasons.append("ASM_GSM_SURVEILLANCE")

    if "LOW_LIQUIDITY" in by_code and by_code["LOW_LIQUIDITY"] != "critical":
        max_tier = cap_size_tier(max_tier, "STARTER")
        reasons.append("LOW_LIQUIDITY")

    for warn_code in ("SECTOR_HEADWIND", "SECTOR_CROWDING", "CYCLICAL_PEAK_RISK", "EXTREME_VOLATILITY", "BINARY_EVENT_NEAR"):
        if warn_code in by_code:
            max_tier = cap_size_tier(max_tier, "HALF")
            reasons.append(warn_code)

    # Extra step-down when volatility stacks on top of an already reduced cap (e.g., RISK_OFF + high ATR)
    if "EXTREME_VOLATILITY" in by_code and max_tier == "HALF" and stance == "RISK_OFF":
        max_tier = "STARTER"
        reasons.append("RISK_OFF+EXTREME_VOLATILITY")

    return {"max_size_tier": max_tier, "reasons": reasons}


def compute_deterministic_position_plan(
    bundle: dict[str, Any] | None = None,
    regime: dict[str, Any] | None = None,
    red_flags: list[dict[str, str]] | None = None,
    eval_item: dict[str, Any] | None = None,
    *,
    risk_per_trade_pct: float = 0.75,
    max_single_weight_pct: float = 10.0,
    thesis_ev: dict[str, Any] | None = None,
    sizing_policy: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute illustrative volatility/drawdown sizing strictly in Python (0 LLM guessing).

    Uses an explicit fixed risk unit (default 0.75% of hypothetical portfolio per trade) divided
    by stop distance (verified invalidation_price, else 20d swing low, else 2x ATR-14), then
    applies regime and red-flag multipliers plus deterministic tier caps.

    Optional `thesis_ev` / `enable_ev_sizing` (default False) may only reduce/block size and
    attaches shadow EV/Kelly/liquidity metadata. Numeric legacy output is unchanged when
    `thesis_ev=None` (and when EV sizing is disabled).
    """
    b = bundle or {}
    flags = red_flags if red_flags is not None else (b.get("red_flags") or [])
    ev = eval_item or {}
    ut = (b.get("snapshot") or {}).get("upstox_tech") or {}
    book = b.get("book_context") or {}
    pf_configured = bool(book.get("portfolio_configured"))
    if pf_configured:
        if _to_float(book.get("risk_per_trade_pct")) is not None:
            risk_per_trade_pct = float(book["risk_per_trade_pct"])
        if _to_float(book.get("max_single_weight_pct")) is not None:
            max_single_weight_pct = float(book["max_single_weight_pct"])

    cap_info = compute_position_sizing_cap(b, regime, flags)
    max_tier = cap_info["max_size_tier"]
    reasons = list(cap_info["reasons"])

    tev = thesis_ev if isinstance(thesis_ev, dict) and thesis_ev else None
    spol = sizing_policy if isinstance(sizing_policy, dict) else {}
    ev_enabled = bool(spol.get("enable_ev_sizing", getattr(config, "ENABLE_EV_SIZING", False)))
    ev_reasons: list[str] = []
    ev_binding = "none"
    ev_conf_label = "LOW"
    ev_conf_scale = 1.0
    ev_kelly_cap: float | None = None
    ev_liq_cap: float | None = None
    ev_meta: dict[str, Any] = {}
    if tev is not None:
        ev_conf_label = str(tev.get("ev_confidence") or "LOW").upper()
        ev_conf_scale = {"HIGH": 1.0, "MEDIUM": 0.85, "LOW": 0.7}.get(ev_conf_label, 0.7)
        ev_kelly_cap = _to_float(tev.get("kelly_cap_weight_pct"))
        ev_liq_cap = _to_float(tev.get("liquidity_cap_pct"))
        ev_meta = {
            "sizing_model": "thesis_ev_v1" if ev_enabled else "legacy",
            "ev_sizing_enabled": ev_enabled,
            "ev_return_pct": tev.get("ev_return_pct"),
            "ev_excess_pct": tev.get("ev_excess_pct"),
            "ev_confidence": ev_conf_label,
            "ev_per_unit_risk": tev.get("ev_per_unit_risk"),
            "kelly_cap_weight_pct": ev_kelly_cap,
            "liquidity_cap_pct": ev_liq_cap,
            "binding_constraint": "none",
            "ev_reasons": [],
        }

    def _finish(result: dict[str, Any], *, binding: str | None = None) -> dict[str, Any]:
        if tev is None:
            return result
        out = dict(result)
        meta = dict(ev_meta)
        meta["ev_reasons"] = list(dict.fromkeys(ev_reasons))
        meta["binding_constraint"] = str(binding or ev_binding or "none")
        out.update(meta)
        out["reasons"] = list(dict.fromkeys([*(out.get("reasons") or []), *ev_reasons]))
        return out

    if tev is not None and not ev_enabled:
        ev_reasons.append("ev_sizing_disabled_shadow_only")
        ev_binding = "legacy_no_ev"

    # Real portfolio drawdown & hard-limit brakes (active only when real fields exist)
    dd_pct = _to_float(book.get("drawdown_pct"))
    if dd_pct is not None:
        if dd_pct >= 10.0:
            max_tier = cap_size_tier(max_tier, "STARTER")
            reasons.append(f"portfolio_drawdown>=10%({dd_pct:.1f}%)")
        elif dd_pct >= 5.0:
            max_tier = cap_size_tier(max_tier, "HALF")
            reasons.append(f"portfolio_drawdown>=5%({dd_pct:.1f}%)")

    hard_blocks: list[str] = []
    ks_eval = book.get("kill_switch") or evaluate_portfolio_kill_switch(
        {"current_drawdown_pct": dd_pct, "configured": pf_configured}, regime
    )
    ks_level = str(ks_eval.get("level") or "").upper()
    if ks_level == "RED":
        hard_blocks.append("kill_switch_red")
        reasons.extend(f"kill_switch_reason:{r}" for r in (ks_eval.get("reasons") or []))
    if pf_configured:
        sec_room = _to_float(book.get("sector_room_pct"))
        if sec_room is not None and sec_room <= 0.0:
            hard_blocks.append("sector_cap_full")
        cluster_room = _to_float(book.get("cluster_room_pct"))
        if cluster_room is not None and cluster_room <= 0.0:
            hard_blocks.append("correlation_cluster_cap_full")
        gross_room = _to_float(book.get("gross_room_pct"))
        if gross_room is not None and gross_room <= 0.0:
            hard_blocks.append("gross_exposure_cap_full")
        heat_room = _to_float(book.get("heat_room_pct"))
        if heat_room is not None and heat_room <= 0.0:
            hard_blocks.append("portfolio_heat_full")
        dep_cash = _to_float(book.get("deployable_cash_pct"))
        if dep_cash is not None and dep_cash <= 0.0:
            hard_blocks.append("cash_floor_reached")
        held_n = int(book.get("held_count") or 0)
        max_pos = _to_float(book.get("max_positions"))
        if not bool(book.get("already_held")) and max_pos is not None and held_n >= int(max_pos):
            hard_blocks.append("max_positions_reached")
        if bool(book.get("already_held")):
            cur_wt = _to_float(book.get("current_weight_pct"))
            if cur_wt is not None and max_single_weight_pct - cur_wt <= 0.0:
                hard_blocks.append("already_at_max_weight")

    # EV sizing (opt-in, shadow by default): may only reduce/block size, never upgrade
    if tev is not None and ev_enabled:
        ev_status = str(tev.get("status") or "INCOMPLETE").upper()
        ev_ret = _to_float(tev.get("ev_return_pct"))
        ev_excess = _to_float(tev.get("ev_excess_pct"))
        ev_per_risk = _to_float(tev.get("ev_per_unit_risk"))
        ver_u = str(tev.get("verification_status") or "").upper()
        min_ev_risk = _to_float(spol.get("min_ev_per_unit_risk"))
        if min_ev_risk is None:
            min_ev_risk = float(getattr(config, "MIN_EV_PER_UNIT_RISK", 0.15) or 0.15)
        if ev_status != "OK" or ev_ret is None:
            hard_blocks.append("ev_incomplete")
            ev_reasons.append("ev_incomplete")
            ev_binding = "ev_incomplete"
        elif ev_ret <= 0.0 or ev_excess is None or ev_excess <= 0.0:
            hard_blocks.append("ev_non_positive_edge")
            ev_reasons.append("ev_non_positive_edge")
            ev_binding = "ev_non_positive_edge"
        elif ver_u in ("FLAGGED", "FALLBACK"):
            max_tier = cap_size_tier(max_tier, "STARTER")
            ev_reasons.append(f"ev_verification_{ver_u.lower()}_starter_cap")
            ev_binding = "ev_verification_cap"
        else:
            if ev_per_risk is None or ev_per_risk < min_ev_risk:
                max_tier = cap_size_tier(max_tier, "STARTER")
                ev_reasons.append(f"ev_per_unit_risk_below_{min_ev_risk:g}_starter_cap")
                ev_binding = "ev_risk_starter_cap"
            elif ev_per_risk < max(min_ev_risk * 2.0, 0.5):
                max_tier = cap_size_tier(max_tier, "HALF")
                ev_reasons.append("ev_risk_mid_half_cap")
                ev_binding = "ev_risk_half_cap"
            if ev_conf_label == "LOW":
                max_tier = cap_size_tier(max_tier, "STARTER")
                ev_reasons.append("ev_confidence_low_starter_cap")
                ev_binding = "ev_confidence_low_cap"
        if ev_kelly_cap is not None and ev_kelly_cap <= 0.0:
            hard_blocks.append("kelly_cap_zero")
            ev_reasons.append("kelly_cap_zero")
            ev_binding = "kelly_cap_zero"

    if hard_blocks:
        reasons.extend(hard_blocks)
        block_binding = next(
            (b for b in hard_blocks if b.startswith(("ev_", "kelly_"))),
            hard_blocks[0],
        )
        return _finish(
            {
                "size_tier": "NONE",
                "size_tier_cap": "NONE",
                "suggested_weight_pct": 0.0,
                "stop_distance_pct": None,
                "sizing_basis": "blocked by portfolio limit: " + ", ".join(hard_blocks),
                "reasons": reasons,
            },
            binding=block_binding,
        )

    if max_tier == "NONE":
        return _finish(
            {
                "size_tier": "NONE",
                "size_tier_cap": "NONE",
                "suggested_weight_pct": 0.0,
                "stop_distance_pct": None,
                "sizing_basis": "blocked by critical red flag",
                "reasons": reasons,
            },
            binding="critical_red_flag_cap",
        )

    ltp = _to_float(ut.get("ltp"))
    atr_pct = _to_float(ut.get("atr_14_pct"))
    swing_lo = _to_float(ut.get("swing_low_20d"))
    inv_px = _to_float(ev.get("invalidation_price"))

    stop_dist_pct: float | None = None
    stop_src = ""
    if ltp and ltp > 0:
        if inv_px and 0 < inv_px < ltp:
            stop_dist_pct = ((ltp - inv_px) / ltp) * 100.0
            stop_src = "invalidation_price"
        elif swing_lo and 0 < swing_lo < ltp:
            stop_dist_pct = ((ltp - swing_lo) / ltp) * 100.0
            stop_src = "swing_low_20d"
    if (stop_dist_pct is None or stop_dist_pct < 2.0) and atr_pct and atr_pct > 0:
        stop_dist_pct = max(stop_dist_pct or 0.0, atr_pct * 2.0)
        stop_src = "2xATR14"

    if stop_dist_pct is None or stop_dist_pct <= 0:
        return _finish(
            {
                "size_tier": cap_size_tier("STARTER", max_tier),
                "size_tier_cap": max_tier,
                "suggested_weight_pct": None,
                "stop_distance_pct": None,
                "sizing_basis": "no ATR/stop data; conservative STARTER default",
                "reasons": reasons,
            },
            binding="no_stop_data",
        )

    eff_stop = max(stop_dist_pct, 3.0)
    raw_wt = min(max_single_weight_pct, risk_per_trade_pct / (eff_stop / 100.0))

    stance = str((regime or {}).get("stance") or "NEUTRAL").strip().upper()
    mult = 1.0
    basis_bits = [f"{risk_per_trade_pct:.2f}% risk / {stop_dist_pct:.1f}% stop ({stop_src})"]
    if stance == "RISK_OFF":
        mult *= 0.5
        basis_bits.append("RISK_OFF 0.5x")
    mmi_val = _to_float((regime or {}).get("mmi_value"))
    if mmi_val is not None and mmi_val >= 75.0:
        mult *= 0.75
        basis_bits.append(f"MMI {mmi_val:.0f}>=75 0.75x")
        reasons.append(f"sentiment:MMI>={mmi_val:.0f}")
    gm_stance = str((regime or {}).get("global_macro_stance") or "").strip().upper()
    if gm_stance == "HEADWIND":
        mult *= 0.85
        basis_bits.append("macro HEADWIND 0.85x")
        reasons.append("macro:HEADWIND")
    if atr_pct is not None and atr_pct > 4.0:
        atr_scale = max(0.6, 4.0 / atr_pct)
        mult *= atr_scale
        basis_bits.append(f"ATR {atr_pct:.1f}% {atr_scale:.2f}x")
    if dd_pct is not None:
        if dd_pct >= 10.0:
            mult *= 0.5
            basis_bits.append(f"DD {dd_pct:.1f}% 0.5x")
        elif dd_pct >= 5.0:
            mult *= 0.75
            basis_bits.append(f"DD {dd_pct:.1f}% 0.75x")
    warn_codes = {str(f.get("code") or "") for f in flags if f.get("severity") == "warning"}
    risk_warns = warn_codes & {
        "LOW_LIQUIDITY",
        "ASM_GSM_SURVEILLANCE",
        "EXTREME_VOLATILITY",
        "BINARY_EVENT_NEAR",
        "SECTOR_HEADWIND",
        "SECTOR_CROWDING",
        "CYCLICAL_PEAK_RISK",
    }
    if risk_warns:
        w_mult = 0.6 if len(risk_warns) >= 2 else 0.75
        mult *= w_mult
        basis_bits.append(f"{len(risk_warns)} warn {w_mult}x")
    if tev is not None and ev_enabled and ev_conf_scale < 1.0:
        mult *= ev_conf_scale
        basis_bits.append(f"EV confidence {ev_conf_label} {ev_conf_scale:.2f}x")
        ev_reasons.append(f"ev_confidence_scale_{ev_conf_label.lower()}_{ev_conf_scale:g}x")

    wt = round(max(0.5, min(max_single_weight_pct, raw_wt * mult)), 1)

    # EV Kelly / liquidity caps run before existing portfolio headroom clamps
    if tev is not None and ev_enabled:
        for _cap_name, _cap_val in (("kelly_cap", ev_kelly_cap), ("liquidity_cap", ev_liq_cap)):
            if _cap_val is None or _cap_val < 0.0:
                continue
            if wt > _cap_val:
                wt = round(max(0.0, _cap_val), 1)
                reasons.append(f"{_cap_name}<={wt:.1f}%")
                basis_bits.append(f"{_cap_name} {wt:.1f}%")
                ev_reasons.append(f"{_cap_name}_binding:{wt:.1f}%")
                ev_binding = _cap_name

    wt_before_portfolio = wt
    # Apply real portfolio headroom clamps (cluster/gross/heat + sector, cash, single weight)
    if pf_configured:
        cluster_room = _to_float(book.get("cluster_room_pct"))
        if cluster_room is not None and wt > cluster_room:
            wt = round(max(0.0, cluster_room), 1)
            reasons.append(f"cluster_room<={wt:.1f}%")
            basis_bits.append(f"cluster room {wt:.1f}%")
        gross_room = _to_float(book.get("gross_room_pct"))
        if gross_room is not None and wt > gross_room:
            wt = round(max(0.0, gross_room), 1)
            reasons.append(f"gross_room<={wt:.1f}%")
            basis_bits.append(f"gross room {wt:.1f}%")
        heat_room = _to_float(book.get("heat_room_pct"))
        if heat_room is not None and heat_room >= 0.0:
            max_wt_heat = heat_room / (eff_stop / 100.0) if eff_stop > 0 else 0.0
            if wt > max_wt_heat:
                wt = round(max(0.0, max_wt_heat), 1)
                reasons.append(f"heat_room<={wt:.1f}%")
                basis_bits.append(f"heat room {heat_room:.2f}%")
        sec_room = _to_float(book.get("sector_room_pct"))
        if sec_room is not None and wt > sec_room:
            wt = round(max(0.0, sec_room), 1)
            reasons.append(f"sector_room<={wt:.1f}%")
            basis_bits.append(f"sector room {wt:.1f}%")
        dep_cash = _to_float(book.get("deployable_cash_pct"))
        if dep_cash is not None and wt > dep_cash:
            wt = round(max(0.0, dep_cash), 1)
            reasons.append(f"deployable_cash<={wt:.1f}%")
            basis_bits.append(f"cash room {wt:.1f}%")
        if bool(book.get("already_held")):
            cur_wt = _to_float(book.get("current_weight_pct"))
            if cur_wt is not None:
                stock_room = round(max(0.0, max_single_weight_pct - cur_wt), 1)
                if wt > stock_room:
                    wt = stock_room
                    reasons.append(f"single_weight_room<={wt:.1f}%")
                    basis_bits.append(f"single room {wt:.1f}%")
    if tev is not None and ev_enabled and wt < wt_before_portfolio - 1e-9:
        ev_binding = "portfolio_limit"
        ev_reasons.append("portfolio_limit_cap")
    if wt < 0.5:
        wt = 0.0

    if wt <= 0.0:
        raw_tier = "NONE"
    elif wt < 3.0:
        raw_tier = "STARTER"
    elif wt < 6.5:
        raw_tier = "HALF"
    else:
        raw_tier = "FULL"
    final_tier = cap_size_tier(raw_tier, max_tier)
    # Keep numeric weight mathematically consistent with the capped tier ceiling
    tier_ceilings = {"NONE": 0.0, "STARTER": 2.9, "HALF": 6.4, "FULL": max_single_weight_pct}
    tier_cap_wt = tier_ceilings.get(final_tier, max_single_weight_pct)
    if wt > tier_cap_wt:
        wt = round(tier_cap_wt, 1)
        basis_bits.append(f"capped {final_tier} <= {wt:.1f}%")

    return _finish(
        {
            "size_tier": final_tier,
            "size_tier_cap": max_tier,
            "suggested_weight_pct": wt,
            "stop_distance_pct": round(stop_dist_pct, 1),
            "sizing_basis": " | ".join(basis_bits),
            "reasons": reasons,
            "kill_switch_level": str((book.get("kill_switch") or {}).get("level") or "GREEN"),
            "cluster": str(book.get("cluster") or ""),
            "cluster_room_pct": _to_float(book.get("cluster_room_pct")),
            "gross_room_pct": _to_float(book.get("gross_room_pct")),
            "heat_room_pct": _to_float(book.get("heat_room_pct")),
            "new_trade_heat_pct": round(wt * eff_stop / 100.0, 3),
        },
        binding=ev_binding,
    )
