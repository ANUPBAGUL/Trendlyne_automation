"""Zero-token deterministic hallucination guard with ±1% tolerance & hard action caps."""

from __future__ import annotations

import math
import re
from typing import Any

# Matches standalone numeric literals (skips slash-scores like "7/10" handled separately)
_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9/])([+-]?\d+(?:,\d{3})*(?:\.\d+)?)\s*(%|x|cr\.?)?", re.I)
_ZONE_PRICE_RE = re.compile(r"(?<!\d)(\d{1,6}(?:,\d{3})*(?:\.\d+)?)(?!\s*%|\s*x|\s*(?:dma|sma|ema|rsi)\b)", re.I)
_VOL_PROSE_RE = re.compile(r"\b(?:higher\s+vol(?:umes?)?|vol(?:ume)?\s+spike|strong\s+vol(?:ume)?|with\s+vol(?:ume)?|high\s+vol(?:ume)?|vol(?:ume)?\s*>|vol(?:ume)?\s*above)\b", re.I)
_HIGH_52W_PROSE_RE = re.compile(r"\b52\s*[- ]?\s*(?:w|wk|week)\s*high\b", re.I)
_BREAKOUT_INTENT_RE = re.compile(r"\b(?:reclaim|breakout|break\s+above|above|cross(?:es)?|trigger)\b", re.I)
_YEAR_RANGE = range(2015, 2036)
_SCORE_RATIO_RE = re.compile(r"\b\d{1,3}(?:\.\d+)?\s*/\s*(?:10|100)\b")
_CONTEXT_COUNT_RE = re.compile(
    r"\b\d+\s*(?:quarters?|qtrs?|years?|yrs?|months?|days?|weeks?|w|d|m|stocks?|peers?|lines?|bullets?|points?|pass|attempt|top|dma|sma|ema)\b",
    re.I,
)
_SOURCE_TAG_RE = re.compile(r"\[([a-z][a-z0-9_]{2,24})\]", re.I)
_BAD_UNIT_RE = re.compile(r"(?:₹|Rs\.?\s*)\d+(?:\.\d+)?\s*(?:T|trillion|B|billion)\b", re.I)
_RESERVED_TAGS = {"unverified_number", "contradiction", "unverified", "warning", "invalid_unit_scale"}

from tl_tools.core.atlas import check_semantic_contradictions
from tl_tools.core.rules import compute_deterministic_position_plan, metric_float, snapshot_parse_ok

_ACTIONABLE_LABELS = {"ADD_TO_WATCHLIST", "PRIORITY_WATCHLIST"}


def coerce_conviction_score(value: Any, default: int = 0) -> int:
    """Safely parse malformed/string conviction scores without raising."""
    if value is None or isinstance(value, bool):
        return default
    try:
        score = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(score):
        return default
    return max(0, min(10, int(score)))


def _collect_numbers(obj: Any, out: list[float]) -> None:
    """Recursively harvest all numeric values present in an evidence dict/list/string."""
    if obj is None or isinstance(obj, bool):
        return
    if isinstance(obj, (int, float)):
        out.append(float(obj))
        return
    if isinstance(obj, str):
        for m in _NUMBER_RE.finditer(obj):
            raw = m.group(1).replace(",", "")
            try:
                out.append(float(raw))
            except ValueError:
                continue
        return
    if isinstance(obj, dict):
        for v in obj.values():
            _collect_numbers(v, out)
        return
    if isinstance(obj, (list, tuple, set)):
        for item in obj:
            _collect_numbers(item, out)


def _extract_claimed_numbers(text: str) -> list[float]:
    """Extract material numeric claims, ignoring years, 7/10 scores, DMAs, and '2 quarters'."""
    cleaned = _SCORE_RATIO_RE.sub(" ", text or "")
    cleaned = _CONTEXT_COUNT_RE.sub(" ", cleaned)
    claims: list[float] = []
    for m in _NUMBER_RE.finditer(cleaned):
        raw = m.group(1).replace(",", "")
        unit = (m.group(2) or "").lower()
        try:
            val = float(raw)
        except ValueError:
            continue
        if not unit and val.is_integer() and int(val) in _YEAR_RANGE:
            continue
        if not unit and val.is_integer() and abs(val) in (0, 1, 2, 3):
            continue
        claims.append(val)
    return claims


def _matches_any(claim: float, evidence_nums: list[float], abs_tol: float, rel_tol: float) -> bool:
    is_int_claim = claim.is_integer()
    for ev in evidence_nums:
        allowed = max(abs_tol, abs(ev) * rel_tol)
        if abs(claim - ev) <= allowed or abs(abs(claim) - abs(ev)) <= allowed:
            return True
        # Allow whole-integer rounding in prose (e.g., "26%" matching 26.33%)
        if is_int_claim and (int(claim) == round(ev) or int(abs(claim)) == round(abs(ev))):
            return True
    return False


def collect_evidence_numbers(obj: Any) -> list[float]:
    """Public wrapper: harvest all numeric values from evidence bundle/list/strings."""
    out: list[float] = []
    _collect_numbers(obj, out)
    return out


def extract_claimed_numbers(text: str) -> list[float]:
    """Public wrapper: extract material numeric claims from prose."""
    return _extract_claimed_numbers(text or "")


def number_matches_evidence(
    claim: float,
    evidence_numbers: list[float],
    *,
    abs_tol: float = 0.1,
    rel_tol: float = 0.01,
) -> bool:
    """Public wrapper: ground a claimed number against evidence numbers."""
    return _matches_any(float(claim), evidence_numbers, abs_tol=abs_tol, rel_tol=rel_tol)


def extract_source_tags(text: str) -> list[str]:
    """Public wrapper: extract non-reserved [source] tags from prose."""
    tags: list[str] = []
    for m in _SOURCE_TAG_RE.finditer(text or ""):
        tag = m.group(1).lower()
        if tag not in _RESERVED_TAGS:
            tags.append(tag)
    return list(dict.fromkeys(tags))


def _find_contradictions(text: str, bundle: dict[str, Any]) -> list[str]:
    low = (text or "").lower()
    metrics = bundle.get("metrics") or {}
    snapshot = bundle.get("snapshot") or {}
    issues: list[str] = []

    # Check YoY if present, otherwise fall back to QoQ (alias/header normalized; 0.0 preserved)
    rev_yoy = metric_float(metrics, "Revenue YoY Growth %")
    rev_qoq = metric_float(metrics, "Revenue QoQ Growth %")
    rev_val, rev_lbl = (rev_yoy, "YoY") if rev_yoy is not None else (rev_qoq, "QoQ")
    if rev_val is not None and rev_val < 0:
        if re.search(r"\b(?:growing revenue|revenue growth|strong revenue growth|expanding revenue)\b", low):
            if not re.search(r"\b(?:negative|decline|declining|drop|contract|fell)\b", low):
                issues.append(f"Claims revenue growth while Revenue {rev_lbl} Growth % is {rev_val:.2f}%")

    np_yoy = metric_float(metrics, "Net Profit YoY Growth %")
    np_qoq = metric_float(metrics, "Net Profit QoQ Growth %")
    np_val, np_lbl = (np_yoy, "YoY") if np_yoy is not None else (np_qoq, "QoQ")
    if np_val is not None and np_val < 0:
        if re.search(r"\b(?:growing profit|profit growth|rising profit|strong profit growth)\b", low):
            if not re.search(r"\b(?:negative|decline|declining|drop|contract|fell)\b", low):
                issues.append(f"Claims profit growth while Net Profit {np_lbl} Growth % is {np_val:.2f}%")

    tech_low = str(snapshot.get("technicals_summary", "")).lower()
    rsi_m = re.search(r"rsi[^0-9]{0,10}(\d{1,2}(?:\.\d+)?)", tech_low)
    macd_m = re.search(r"macd[^0-9+-]{0,8}([+-]?\d+(?:\.\d+)?)", tech_low)
    if rsi_m and macd_m:
        rsi = float(rsi_m.group(1))
        macd = float(macd_m.group(1))
        if rsi < 40 and macd < 0 and re.search(r"\b(?:strong bullish|bullish momentum|bullish breakout)\b", low):
            issues.append(f"Claims bullish momentum while RSI={rsi:.1f} and MACD={macd:.1f}")

    return issues


def _check_trade_plan_discipline(
    updated: dict[str, Any],
    evidence_bundle: dict[str, Any],
) -> tuple[list[str], list[str]]:
    """Deterministic checks for entry_zone realism and trigger_rule vs prose alignment.

    Returns (contradictions, discipline_warnings).
    """
    contradictions: list[str] = []
    warnings: list[str] = []
    snap = evidence_bundle.get("snapshot") or {}
    ut = snap.get("upstox_tech") or {}
    ltp_raw = ut.get("ltp") if ut.get("ltp") is not None else snap.get("ltp")
    ltp_f: float | None = None
    if ltp_raw is not None:
        try:
            val = float(ltp_raw)
            if val > 0:
                ltp_f = val
        except (TypeError, ValueError):
            ltp_f = None

    # 1. entry_zone sanity check vs LTP (catches CHENNPETRO '1350-1365' when LTP=1159.40)
    entry_zone = str(updated.get("entry_zone") or "").strip()
    if entry_zone and ltp_f is not None and not _BREAKOUT_INTENT_RE.search(entry_zone):
        prices: list[float] = []
        for m in _ZONE_PRICE_RE.finditer(entry_zone):
            try:
                p = float(m.group(1).replace(",", ""))
                if p > 0:
                    prices.append(p)
            except ValueError:
                continue
        if prices:
            lo_px = min(prices)
            if lo_px > ltp_f * 1.08:
                contradictions.append(
                    f"Unrealistic entry_zone '{entry_zone}' sits >8% above LTP {ltp_f:.2f} without breakout/reclaim qualifier"
                )

    # 2. trigger_rule vs revisit_trigger prose alignment (0 LLM tokens)
    prose = str(updated.get("revisit_trigger") or "").strip()
    rule = updated.get("trigger_rule")
    if prose and isinstance(rule, dict):
        kind = str(rule.get("kind") or "").strip().lower()
        min_vol = rule.get("min_vol_ratio")
        # SKMEGGPROD: prose demanded higher volume while rule dropped min_vol_ratio
        if _VOL_PROSE_RE.search(prose) and kind != "vol_ratio_above" and min_vol is None:
            warnings.append("trigger_missing_volume_filter: prose asks for volume confirmation but trigger_rule omits min_vol_ratio")
        # MONOLITH: prose says 52W high while rule fell back to manual_fundamental
        if _HIGH_52W_PROSE_RE.search(prose) and kind == "manual_fundamental":
            warnings.append("trigger_should_be_price: prose specifies 52W high breakout but trigger_rule is manual_fundamental")
        # LUMAXTECH: prose says 'pullback' to DMA while price is already >8% above that DMA
        if "pullback" in prose.lower() and kind == "dma_reclaim":
            dma_n = rule.get("dma")
            pct_vs_dma = ut.get(f"pct_vs_dma{dma_n}") if dma_n in (20, 50, 200) else None
            if isinstance(pct_vs_dma, (int, float)) and float(pct_vs_dma) > 8.0:
                warnings.append(
                    f"trigger_already_extended: prose asks for {dma_n}DMA pullback but LTP is +{float(pct_vs_dma):.1f}% above {dma_n}DMA"
                )

    return contradictions, warnings


def verify_evaluation(
    evaluation: dict[str, Any],
    evidence_bundle: dict[str, Any],
    executed_sources: set[str],
    *,
    critic_result: dict[str, Any] | None = None,
    critic_unavailable: bool = False,
    skipped_required_filters: list[str] | None = None,
    min_conviction_for_action: int = 7,
    tolerance: float = 0.1,
    rel_tolerance: float = 0.01,
    market_regime: dict[str, Any] | None = None,
    thesis_ev: dict[str, Any] | None = None,
    decision_policy: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Verify one stock evaluation against real evidence & enforce hard caps (0 LLM tokens).

    Supports both v1 labels (ADD_TO_WATCHLIST/ALERT_ONLY/SKIP) and v3 labels
    (PRIORITY_WATCHLIST/TRACK_WAIT_FOR_ENTRY/VERIFY_GAP/PASS/NO_ACTION).
    """
    ticker = str(evaluation.get("ticker", "")).strip().upper()
    updated = dict(evaluation)
    claim_texts = (
        [str(updated.get("one_line_verdict", ""))]
        + [str(x) for x in updated.get("bull_points") or []]
        + [str(x) for x in updated.get("bear_risks") or []]
    )
    combined_text = " ".join(claim_texts)

    # 1. Numeric grounding (±1% relative tolerance with absolute floor)
    # Stock evidence is always allowed; market/macro context numbers only ground
    # claims whose line cites a market source tag (prevents timestamps/free text
    # from silently grounding arbitrary stock metrics).
    _MARKET_SOURCES = frozenset({
        "global_macro", "market_pulse", "external_sentiment", "participants_oi",
        "equi_sector_breadth", "industry_results", "group_insider", "market_events",
    })
    stock_evidence = {
        k: v for k, v in evidence_bundle.items()
        if k not in ("market_context", "global_macro")
    }
    evidence_nums: list[float] = []
    _collect_numbers(stock_evidence, evidence_nums)
    market_nums: list[float] = []
    _collect_numbers(
        evidence_bundle.get("market_context")
        or evidence_bundle.get("global_macro")
        or {},
        market_nums,
    )
    unverified_nums: list[float] = []
    for line in claim_texts:
        tags = {m.group(1).lower() for m in _SOURCE_TAG_RE.finditer(line or "")}
        allowed_nums = evidence_nums + (market_nums if (tags & _MARKET_SOURCES) else [])
        for num in _extract_claimed_numbers(line):
            if not _matches_any(num, allowed_nums, abs_tol=tolerance, rel_tol=rel_tolerance):
                unverified_nums.append(num)
    unverified_nums = list(dict.fromkeys(unverified_nums))

    # 2. Source-tag verification (strict allowlist; allow benign shorthand aliases only when underlying source ran)
    allowed_sources = {s.lower() for s in executed_sources}
    _ALIAS_MAP = {
        "technical": ("upstox", "snapshot"),
        "technicals": ("upstox", "snapshot"),
    }
    _META_NOTE_TAGS = {"data_gaps", "data_gap"}
    invalid_sources: list[str] = []
    for match in _SOURCE_TAG_RE.finditer(combined_text):
        tag = match.group(1).lower()
        if tag in _RESERVED_TAGS or tag in _META_NOTE_TAGS:
            continue
        if tag in allowed_sources:
            continue
        alias_targets = _ALIAS_MAP.get(tag)
        if alias_targets and any(t in allowed_sources for t in alias_targets):
            continue
        invalid_sources.append(tag)
    invalid_sources = list(dict.fromkeys(invalid_sources))

    # 3. Per-line deterministic contradiction, Trendlyne semantic & unit-scale checks
    contradictions: list[str] = []
    for line in claim_texts:
        contradictions.extend(_find_contradictions(line, evidence_bundle))
        contradictions.extend(check_semantic_contradictions(line, evidence_bundle))
        m_unit = _BAD_UNIT_RE.search(line)
        if m_unit:
            contradictions.append(f"Suspicious non-Cr currency unit '{m_unit.group(0)}' (Indian filings use Rs Cr)")
    # Sanity-check stop/invalidation price for actionable long setups (before hard gate!)
    inv_px = updated.get("invalidation_price")
    ut_ltp = ((evidence_bundle.get("snapshot") or {}).get("upstox_tech") or {}).get("ltp")
    if str(updated.get("recommended_action", "")) in _ACTIONABLE_LABELS and inv_px is not None and ut_ltp is not None:
        try:
            inv_f = float(inv_px)
            ltp_f = float(ut_ltp)
            if inv_f <= 0 or inv_f >= ltp_f:
                contradictions.append(
                    f"Invalid stop/invalidation_price {inv_f:.2f} vs LTP {ltp_f:.2f} for long setup"
                )
        except (TypeError, ValueError):
            pass
    plan_contradictions, discipline_warnings = _check_trade_plan_discipline(updated, evidence_bundle)
    contradictions.extend(plan_contradictions)
    contradictions = list(dict.fromkeys(contradictions))

    # 4. Hard deterministic action caps (override LLM recommendation unconditionally)
    from tl_tools.core.scoring import compute_quant_score

    red_flags = evidence_bundle.get("red_flags") or []
    flag_codes = {f.get("code") for f in red_flags}
    has_critical_flag = any(f.get("severity") == "critical" for f in red_flags)
    forensic_obj = evidence_bundle.get("forensics") if isinstance(evidence_bundle.get("forensics"), dict) else {}
    forensic_flags = [f for f in (forensic_obj.get("flags") or []) if isinstance(f, dict)]
    forensic_critical = [f for f in forensic_flags if str(f.get("severity") or "").lower() == "critical"]
    forensic_has_critical = bool(forensic_obj.get("has_critical")) or bool(forensic_critical)
    snap_obj = evidence_bundle.get("snapshot") or {}
    snap_url = str(snap_obj.get("url", ""))
    snap_url_valid = bool(re.search(r"/equity/\d+/", snap_url, re.I))
    has_verified_snapshot = snap_url_valid and snapshot_parse_ok(snap_obj)
    score = coerce_conviction_score(updated.get("conviction_score", 0))
    updated["conviction_score"] = score
    orig_action = str(updated.get("recommended_action", "SKIP"))
    is_v3_label = orig_action in {"PRIORITY_WATCHLIST", "TRACK_WAIT_FOR_ENTRY", "VERIFY_GAP", "PASS", "NO_ACTION"}

    gate_reasons: list[str] = []
    capped_target: str | None = None
    _cap_rank = {
        "TRACK_WAIT_FOR_ENTRY": 1, "ALERT_ONLY": 1,
        "VERIFY_GAP": 2,
        "NO_ACTION": 3, "PASS": 3, "SKIP": 3,
    }

    def _cap(new_target: str) -> None:
        nonlocal capped_target
        if capped_target is None or _cap_rank.get(new_target, 0) > _cap_rank.get(capped_target, 0):
            capped_target = new_target

    if critic_result:
        if critic_result.get("is_value_trap") or critic_result.get("entry_verdict") == "REJECT":
            gate_reasons.append("critic_rejected_or_value_trap")
            _cap("PASS" if is_v3_label else "ALERT_ONLY")
        elif critic_result.get("entry_verdict") == "DOWNGRADE_TO_WAIT":
            gate_reasons.append("critic_downgrade_to_wait")
            _cap("TRACK_WAIT_FOR_ENTRY" if is_v3_label else "ALERT_ONLY")

    if "EARNINGS_QUALITY_LOW" in flag_codes or "HIGH_PROMOTER_PLEDGE" in flag_codes:
        gate_reasons.append("earnings_quality_or_pledge_flag")
        _cap("VERIFY_GAP" if is_v3_label else "ALERT_ONLY")
    if forensic_has_critical:
        _fc_codes = [str(f.get("code") or "unknown") for f in forensic_critical if f.get("code")]
        if not _fc_codes:
            _fc_codes = ["has_critical_true"]
        gate_reasons.append("forensic_critical=" + ",".join(_fc_codes[:4]))
        _cap("VERIFY_GAP" if is_v3_label else "ALERT_ONLY")

    if unverified_nums:
        gate_reasons.append(f"unverified_numbers={unverified_nums}")
        _cap("VERIFY_GAP" if is_v3_label else "ALERT_ONLY")
    if invalid_sources:
        gate_reasons.append(f"invalid_sources={invalid_sources}")
        _cap("VERIFY_GAP" if is_v3_label else "ALERT_ONLY")
    if contradictions:
        gate_reasons.append(f"contradictions={len(contradictions)}")
        _cap("VERIFY_GAP" if is_v3_label else "ALERT_ONLY")
    if not has_verified_snapshot:
        gate_reasons.append(
            "snapshot_parse_empty" if snap_url_valid else "missing_verified_snapshot"
        )
        _cap("VERIFY_GAP" if is_v3_label else "ALERT_ONLY")
    if critic_unavailable:
        gate_reasons.append("critic_unavailable")
        if capped_target != "PASS":
            capped_target = "VERIFY_GAP" if is_v3_label else "ALERT_ONLY"
    if "ASM_GSM_DATA_UNAVAILABLE" in flag_codes:
        gate_reasons.append("asm_gsm_data_unavailable")
        # Keep an explicit critic REJECT (PASS) intact, but block every other state
        # (including direct TRACK_WAIT_FOR_ENTRY / critic wait) when surveillance is unknown.
        if capped_target != "PASS":
            capped_target = "VERIFY_GAP" if is_v3_label else "ALERT_ONLY"

    quant_gate = compute_quant_score(evidence_bundle, regime=market_regime)
    if quant_gate.get("surveillance_cap") or "ASM_GSM_SURVEILLANCE" in flag_codes:
        gate_reasons.append("surveillance_cap")
        score = min(score, 4)
        updated["conviction_score"] = score
        # Never weaken an already stronger cap (PASS / SKIP / VERIFY_GAP / NO_ACTION).
        if capped_target in (None, "TRACK_WAIT_FOR_ENTRY", "ALERT_ONLY"):
            if score < 4:
                capped_target = "NO_ACTION" if is_v3_label else "SKIP"
            else:
                capped_target = "TRACK_WAIT_FOR_ENTRY" if is_v3_label else "ALERT_ONLY"
    if quant_gate.get("broken_trend_cap"):
        gate_reasons.append("broken_trend_cap")
        score = min(score, 5)
        updated["conviction_score"] = score
        if capped_target not in ("PASS", "SKIP", "VERIFY_GAP", "NO_ACTION"):
            capped_target = "TRACK_WAIT_FOR_ENTRY" if is_v3_label else "ALERT_ONLY"
    ut_gate = snap_obj.get("upstox_tech") or {}
    if (
        quant_gate.get("corp_action_suspect")
        or ut_gate.get("corp_action_suspect")
        or "CORP_ACTION_SUSPECT" in flag_codes
    ):
        gate_reasons.append("corp_action_suspect")
        score = min(score, 4)
        updated["conviction_score"] = score
        capped_target = "VERIFY_GAP" if is_v3_label else "ALERT_ONLY"

    if has_critical_flag and capped_target is None:
        gate_reasons.append("critical_red_flag")
        capped_target = "VERIFY_GAP" if is_v3_label else "ALERT_ONLY"

    if "FALLING_KNIFE" in flag_codes:
        gate_reasons.append("falling_knife")
        if capped_target is None:
            capped_target = "TRACK_WAIT_FOR_ENTRY" if is_v3_label else "ALERT_ONLY"

    if "ALREADY_PRICED_IN" in flag_codes:
        gate_reasons.append("already_priced_in")
        if capped_target is None:
            capped_target = "TRACK_WAIT_FOR_ENTRY" if is_v3_label else "ALERT_ONLY"

    if "SELL_THE_NEWS_RISK" in flag_codes:
        gate_reasons.append("sell_the_news_risk")
        if capped_target is None:
            capped_target = "TRACK_WAIT_FOR_ENTRY" if is_v3_label else "ALERT_ONLY"

    if skipped_required_filters:
        gate_reasons.append(f"skipped_required_filters={sorted(set(skipped_required_filters))}")
        if capped_target is None:
            capped_target = "VERIFY_GAP" if is_v3_label else "ALERT_ONLY"

    action_downgraded = False
    if orig_action in _ACTIONABLE_LABELS:
        if capped_target is not None:
            updated["recommended_action"] = capped_target
            action_downgraded = True
        elif score < min_conviction_for_action:
            updated["recommended_action"] = "TRACK_WAIT_FOR_ENTRY" if is_v3_label else "ALERT_ONLY"
            action_downgraded = True
    elif orig_action == "TRACK_WAIT_FOR_ENTRY" and capped_target not in (None, "TRACK_WAIT_FOR_ENTRY"):
        # A direct LLM wait label must not bypass substantive verifier gates.
        updated["recommended_action"] = capped_target
        action_downgraded = True
    updated["verifier_downgraded"] = bool(action_downgraded)

    # Optional thesis/EV action policy (default legacy; thesis_v1 shadow-logged unless enabled)
    ev_payload = thesis_ev if thesis_ev is not None else updated.get("thesis_ev")
    if isinstance(ev_payload, dict) and ev_payload:
        try:
            import config as _cfg
            from tl_tools.core.expectancy import select_action_policy

            ver_status = (
                str(updated.get("thesis_verification_status") or ev_payload.get("verification_status") or "FALLBACK")
            )
            policy_out = select_action_policy(
                decision_policy or getattr(_cfg, "DECISION_POLICY", "legacy"),
                legacy_action=str(updated.get("recommended_action", "SKIP")),
                thesis_ev=ev_payload,
                verification_status=ver_status,
                conviction_score=score,
                min_conviction_for_action=min_conviction_for_action,
                hard_gate_blocked=bool(gate_reasons) or has_critical_flag,
            )
            updated["decision_policy"] = policy_out.get("decision_policy", "legacy")
            updated["thesis_v1_action"] = policy_out.get("thesis_v1_action")
            updated["thesis_v1_eligible"] = bool(policy_out.get("eligible"))
            updated["thesis_v1_reasons"] = list(policy_out.get("reasons") or [])
            if (
                policy_out.get("decision_policy") == "thesis_v1"
                and not gate_reasons
                and not has_critical_flag
                and not action_downgraded
            ):
                updated["recommended_action"] = policy_out.get("action", updated.get("recommended_action"))
        except Exception:
            # Never let optional EV policy break deterministic verification
            if decision_policy:
                updated["decision_policy"] = str(decision_policy)
    elif decision_policy:
        updated["decision_policy"] = str(decision_policy)

    # Purely deterministic volatility/drawdown position sizing (zero LLM guessing)
    final_act = str(updated.get("recommended_action", "SKIP"))
    sizing = compute_deterministic_position_plan(
        evidence_bundle,
        market_regime,
        red_flags,
        eval_item=updated,
        thesis_ev=ev_payload if isinstance(ev_payload, dict) and ev_payload else None,
        sizing_policy={"decision_policy": updated.get("decision_policy")} if updated.get("decision_policy") else None,
    )
    if final_act not in _ACTIONABLE_LABELS:
        updated["size_tier"] = "NONE"
        updated["suggested_weight_pct"] = 0.0
    else:
        updated["size_tier"] = sizing["size_tier"]
        updated["suggested_weight_pct"] = sizing["suggested_weight_pct"]
    updated["size_tier_cap"] = sizing["size_tier_cap"]
    updated["stop_distance_pct"] = sizing["stop_distance_pct"]
    updated["sizing_basis"] = sizing["sizing_basis"]
    updated["size_cap_reasons"] = sizing["reasons"]
    for _k in (
        "sizing_model",
        "ev_return_pct",
        "ev_excess_pct",
        "ev_confidence",
        "ev_per_unit_risk",
        "kelly_cap_weight_pct",
        "liquidity_cap_pct",
        "binding_constraint",
        "ev_reasons",
        "ev_sizing_enabled",
    ):
        if _k in sizing:
            updated[_k] = sizing[_k]

    passed = not (unverified_nums or invalid_sources or contradictions)
    result = {
        "ticker": ticker,
        "passed": passed,
        "unverified_numbers": unverified_nums,
        "invalid_sources": invalid_sources,
        "contradictions": contradictions,
        "discipline_warnings": discipline_warnings,
        "missing_verified_snapshot": not has_verified_snapshot,
        "snapshot_parse_empty": bool(snap_url_valid and not has_verified_snapshot),
        "critical_red_flag": has_critical_flag,
        "forensic_critical_flags": ([str(f.get("code") or "") for f in forensic_critical if f.get("code")] or (["has_critical_true"] if forensic_has_critical else [])),
        "gate_reasons": gate_reasons,
        "action_downgraded": action_downgraded,
        "original_action": orig_action,
        "final_action": updated["recommended_action"],
        "size_tier": updated["size_tier"],
        "size_tier_cap": updated["size_tier_cap"],
        "suggested_weight_pct": updated["suggested_weight_pct"],
    }
    return updated, result


def verify_batch(
    evaluations: list[dict[str, Any]],
    evidence_by_ticker: dict[str, dict[str, Any]],
    executed_sources: set[str],
    *,
    critic_by_ticker: dict[str, dict[str, Any]] | None = None,
    critic_unavailable_tickers: set[str] | list[str] | None = None,
    skipped_required_filters: list[str] | None = None,
    min_conviction_for_action: int = 7,
    tolerance: float = 0.1,
    rel_tolerance: float = 0.01,
    market_regime: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Filter to allowlisted tickers and verify every evaluation deterministically."""
    verified_evals: list[dict[str, Any]] = []
    results: list[dict[str, Any]] = []
    critic_map = critic_by_ticker or {}
    critic_unavailable = {str(t).strip().upper() for t in (critic_unavailable_tickers or set())}

    for item in evaluations:
        ticker = str(item.get("ticker", "")).strip().upper()
        if ticker not in evidence_by_ticker:
            results.append(
                {
                    "ticker": ticker,
                    "passed": False,
                    "dropped_unknown_ticker": True,
                    "unverified_numbers": [],
                    "invalid_sources": [],
                    "contradictions": [],
                    "action_downgraded": False,
                }
            )
            continue
        updated, res = verify_evaluation(
            item,
            evidence_by_ticker[ticker],
            executed_sources,
            critic_result=critic_map.get(ticker),
            critic_unavailable=ticker in critic_unavailable,
            skipped_required_filters=skipped_required_filters,
            min_conviction_for_action=min_conviction_for_action,
            tolerance=tolerance,
            rel_tolerance=rel_tolerance,
            market_regime=market_regime,
        )
        verified_evals.append(updated)
        results.append(res)

    return verified_evals, results
