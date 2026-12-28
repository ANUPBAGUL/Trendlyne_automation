"""Zero-token Cross-Feature Divergence Engine & PIT Velocity Calculator (Phase 3).

Pure deterministic signal synthesis over independent Trendlyne evidence bundles
and bi-temporal PIT history (data/pit_snapshots.db). Preserves dissent explicitly:
never collapses bull/bear/gap signals into a single opaque prose paragraph.
"""

from __future__ import annotations

import re
from typing import Any

from tl_tools.core.pit import PITStore

_TONE_BREAK_RE = re.compile(
    r"\b(?:guidance\s+(?:cut|lowered|revised\s+down|withdrawn|deferred)|"
    r"margin\s+(?:pressure|compression|headwind)|working\s+capital\s+(?:stretch|pressure|spike)|"
    r"resignation\s+of\s+(?:chief\s+financial|cfo|ceo|auditor|managing\s+director)|"
    r"warning\s+letter|sebi\s+notice|show\s+cause|qualified\s+opinion|audit\s+delay)\b",
    re.I,
)


def _to_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    s = str(val).replace(",", "").replace("%", "").strip()
    if not s or s in ("-", "--", "N/A", "NA", "null"):
        return None
    m = re.search(r"[+-]?\d+(?:\.\d+)?", s)
    if not m:
        return None
    try:
        return float(m.group(0))
    except ValueError:
        return None


def _get_metric(metrics: dict[str, Any], *hints: str) -> float | None:
    for k, v in (metrics or {}).items():
        kl = re.sub(r"\s+", " ", str(k).lower())
        if all(h in kl for h in hints):
            num = _to_float(v)
            if num is not None:
                return num
    return None


def compute_pit_velocities(
    ticker: str,
    pit_store: PITStore | None = None,
    *,
    lookback_days: int = 30,
    as_of: str | None = None,
) -> dict[str, Any]:
    """Compute DVM, Consensus revision, and SWOT deltas from bi-temporal PIT history."""
    store = pit_store if pit_store is not None else PITStore()
    tk = str(ticker or "").strip().upper()
    specs = [
        ("durability_delta", "screener_dvm", "Durability Score"),
        ("durability_delta_alt", "screener_dvm", "Trendlyne Durability Score"),
        ("valuation_delta", "screener_dvm", "Valuation Score"),
        ("valuation_delta_alt", "screener_dvm", "Trendlyne Valuation Score"),
        ("momentum_delta", "screener_dvm", "Momentum Score"),
        ("momentum_delta_alt", "screener_dvm", "Trendlyne Momentum Score"),
        ("consensus_upside_delta", "consensus", "upside_pct"),
        ("consensus_target_delta", "consensus", "target_price"),
        ("swot_strengths_delta", "swot_checklist", "strengths"),
        ("swot_weaknesses_delta", "swot_checklist", "weaknesses"),
        ("swot_threats_delta", "swot_checklist", "threats"),
        ("checklist_pos_delta", "swot_checklist", "checklist_positive"),
        ("checklist_neg_delta", "swot_checklist", "checklist_negative"),
    ]
    deltas: dict[str, dict[str, Any]] = {}
    for out_key, feat, field in specs:
        base_key = out_key.replace("_alt", "")
        if base_key in deltas:
            continue
        d = store.compute_metric_delta(tk, feat, field, lookback_days=lookback_days, as_of=as_of)
        if d is not None:
            deltas[base_key] = d
    return {
        "ticker": tk,
        "lookback_days": lookback_days,
        "status": "ok" if deltas else "insufficient_history",
        "deltas": deltas,
    }


def evaluate_divergence_archetypes(
    bundle: dict[str, Any],
    *,
    velocities: dict[str, Any] | None = None,
    swot_checklist: dict[str, Any] | None = None,
    qualitative_text: str = "",
) -> dict[str, Any]:
    """Evaluate 6 deterministic cross-feature Trendlyne setup & trap archetypes (0 tokens)."""
    metrics = bundle.get("metrics") or {}
    snap = bundle.get("snapshot") or {}
    ut = snap.get("upstox_tech") or {}
    delivery = snap.get("delivery") or {}
    consensus = snap.get("consensus") or {}
    insider = snap.get("insider_sast") or {}
    bsz = snap.get("buy_sell_zone") or {}
    mf = snap.get("monthly_mf") or {}
    sector_rot = bundle.get("sector_rotation") or {}
    deltas = (velocities or {}).get("deltas") or {}
    sc = swot_checklist or {}

    dur = _get_metric(metrics, "durability")
    val_s = _get_metric(metrics, "valuation")
    pat_yoy = _get_metric(metrics, "net profit", "yoy") or _get_metric(metrics, "pat", "yoy")
    rev_yoy = _get_metric(metrics, "revenue", "yoy") or _get_metric(metrics, "rev", "yoy")
    ocf_yoy = _get_metric(metrics, "operating cash flow", "yoy") or _get_metric(metrics, "ocf", "yoy")
    in_pe_buy = _get_metric(metrics, "pe buy zone")
    in_pbv_buy = _get_metric(metrics, "pbv buy zone")

    ret_3m = _to_float(ut.get("ret_3m_pct"))
    ret_1m = _to_float(ut.get("ret_1m_pct"))
    rs_1m = _to_float(ut.get("rs_vs_nifty_1m"))
    deliv_chg = _to_float(delivery.get("delivery_vs_1m_delta_pct") or delivery.get("delivery_change_pct"))
    deliv_pct = _to_float(delivery.get("delivery_pct") or delivery.get("latest_delivery_pct"))
    deliv_avg = _to_float(delivery.get("avg_1m_delivery_pct"))
    if deliv_chg is None and deliv_pct is not None and deliv_avg is not None:
        deliv_chg = round(deliv_pct - deliv_avg, 2)

    insider_net = _to_float(insider.get("net_value_cr") or insider.get("net_buy_count"))
    insider_signal = str(insider.get("signal") or "").upper()
    mf_signal = str(mf.get("signal") or mf.get("net_action") or "").upper()
    cons_upside = _to_float(consensus.get("upside_pct"))
    cons_delta = _to_float((deltas.get("consensus_target_delta") or {}).get("delta")) or _to_float(
        (deltas.get("consensus_upside_delta") or {}).get("delta")
    )
    bsz_label = str(bsz.get("zone") or bsz.get("pe_zone") or "").upper()
    new_threats = _to_float((deltas.get("swot_threats_delta") or {}).get("delta"))
    sec_ret_1m = _to_float(sector_rot.get("ret_1m_pct")) if isinstance(sector_rot, dict) else None
    flag_codes = {str(f.get("code") or "").upper() for f in (bundle.get("red_flags") or [])}

    archetypes: list[dict[str, Any]] = []
    trap_flags: list[str] = []
    data_gaps: list[str] = []

    if not delivery:
        data_gaps.append("delivery_missing")
    if not consensus:
        data_gaps.append("consensus_missing")
    if not sc:
        data_gaps.append("swot_checklist_missing")

    # 1. HIDDEN_ACCUMULATION: pullback + delivery spike + insider buying + Durability >= 60
    pullback = (ret_3m is not None and -28.0 <= ret_3m <= -8.0) or (ret_1m is not None and -20.0 <= ret_1m <= -5.0)
    deliv_up = deliv_chg is not None and deliv_chg >= 5.0
    insider_buy = (insider_net is not None and insider_net > 0) or ("BUY" in insider_signal or "ACCUM" in insider_signal)
    if pullback and deliv_up and insider_buy and (dur is not None and dur >= 60):
        archetypes.append({
            "code": "HIDDEN_ACCUMULATION",
            "polarity": "bullish",
            "evidence": f"pullback ({ret_3m or ret_1m}%), delivery +{deliv_chg:.1f}pp, insider buy, D={dur:.0f}",
            "guard": "WAIT_FOR_RECLAIM" if "FALLING_KNIFE" in flag_codes else "CHECK_ASM_GSM",
        })

    # 2. PEAD_REVISION_IGNITION: strong YoY growth + positive RS + rising consensus/upside
    strong_growth = (pat_yoy is not None and pat_yoy >= 15.0) and (rev_yoy is None or rev_yoy >= 8.0)
    rs_pos = rs_1m is not None and rs_1m > 0.0
    est_up = (cons_delta is not None and cons_delta > 0) or (cons_upside is not None and cons_upside >= 12.0)
    if strong_growth and rs_pos and est_up:
        archetypes.append({
            "code": "PEAD_REVISION_IGNITION",
            "polarity": "bullish",
            "evidence": f"PAT YoY +{pat_yoy:.1f}%, RS1M +{rs_1m:.1f}%, consensus delta/upside positive",
            "guard": "CHECK_PRICED_IN" if "ALREADY_PRICED_IN" in flag_codes else "NORMAL",
        })

    # 3. QUALITY_RESET_WITH_FLOOR: own-history buy zone + Valuation >= 55 + Durability/OCF floor + no new SWOT threats
    buy_zone = ("BUY" in bsz_label) or (in_pe_buy == 1) or (in_pbv_buy == 1)
    val_ok = val_s is not None and val_s >= 55.0
    qual_floor = (dur is not None and dur >= 60.0) and (ocf_yoy is None or ocf_yoy >= 0.0)
    no_new_threats = new_threats is None or new_threats <= 0
    if buy_zone and val_ok and qual_floor and no_new_threats:
        archetypes.append({
            "code": "QUALITY_RESET_WITH_FLOOR",
            "polarity": "bullish",
            "evidence": f"Buy Zone, V={val_s:.0f}, D={dur:.0f}, no new SWOT threats",
            "guard": "CHECK_CYCLICAL_PEAK" if "CYCLICAL_PEAK_RISK" in flag_codes else "NORMAL",
        })

    # 4. DISTRIBUTED_TRAP (RED FLAG): headline beat masked by smart-money exit / weak OCF / falling delivery
    headline_beat = pat_yoy is not None and pat_yoy >= 15.0
    deliv_down = deliv_chg is not None and deliv_chg <= -5.0
    insider_sell = (insider_net is not None and insider_net < 0) or ("SELL" in insider_signal)
    mf_sell = "SELL" in mf_signal or "TRIM" in mf_signal or "EXIT" in mf_signal
    weak_ocf = (ocf_yoy is not None and ocf_yoy < -10.0) or ("EARNINGS_QUALITY_LOW" in flag_codes)
    dist_signals = sum([deliv_down, insider_sell, mf_sell, weak_ocf])
    if headline_beat and dist_signals >= 2:
        trap_flags.append("DISTRIBUTED_TRAP")
        archetypes.append({
            "code": "DISTRIBUTED_TRAP",
            "polarity": "bearish",
            "evidence": f"PAT +{pat_yoy:.1f}% masked by {dist_signals} distribution/cash-quality red signals",
            "guard": "HARD_DOWNGRADE",
        })

    # 5. CONCALL_TONE_BREAK: qualitative warning phrases in concall/PDF/Discover text
    blob = " ".join([
        str(qualitative_text or ""),
        " ".join(str(x) for x in (snap.get("recent_triggers") or [])),
        str((snap.get("filings") or {}).get("pdf_excerpt") or ""),
    ])
    m_tb = _TONE_BREAK_RE.search(blob)
    if m_tb:
        trap_flags.append("CONCALL_TONE_BREAK")
        archetypes.append({
            "code": "CONCALL_TONE_BREAK",
            "polarity": "bearish",
            "evidence": f"Qualitative risk trigger detected: '{m_tb.group(0)}'",
            "guard": "FORCE_CRITIC_REVIEW",
        })

    # 6. REGIME_LEADER_ROTATION: positive sector 1M + stock RS + healthy checklist pass %
    chk_pass = _to_float(sc.get("checklist_pass_pct"))
    if (sec_ret_1m is not None and sec_ret_1m > 1.5) and rs_pos and (chk_pass is None or chk_pass >= 55.0):
        archetypes.append({
            "code": "REGIME_LEADER_ROTATION",
            "polarity": "bullish",
            "evidence": f"sector 1M +{sec_ret_1m:.1f}%, stock RS1M +{rs_1m:.1f}%",
            "guard": "RESPECT_REGIME_SIZE_MULT",
        })

    primary = None
    if trap_flags:
        primary = trap_flags[0]
    elif archetypes:
        primary = archetypes[0]["code"]

    return {
        "ticker": str(bundle.get("ticker") or snap.get("ticker") or "").upper(),
        "primary_archetype": primary,
        "archetypes": archetypes,
        "trap_flags": trap_flags,
        "signal_count": len(archetypes),
        "data_gaps": data_gaps,
    }
