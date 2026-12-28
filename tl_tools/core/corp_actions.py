"""Pure corporate-action subject parsing & price-jump verification helpers.

Zero network, zero LLM tokens. Supports official NSE corporate-action payloads
(`symbol, comp, exDate, recDate, subject, ...`) and fail-closed matching against
the Upstox daily-candle discontinuity heuristic.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

PRICE_AFFECTING_TYPES = {"SPLIT", "BONUS", "RIGHTS", "DEMERGER", "AMALGAMATION"}


def _parse_nse_date(raw: Any) -> str:
    s = str(raw or "").strip()
    if not s or s == "-":
        return ""
    for fmt in ("%d-%b-%Y", "%d-%B-%Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return ""


def _to_iso_date(raw: Any) -> date | None:
    s = _parse_nse_date(raw)
    if not s:
        return None
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except ValueError:
        return None


def parse_action_subject(subject: str | None) -> dict[str, Any]:
    """Classify an NSE corporate-action subject and parse ratio/FV math."""
    text = re.sub(r"\s+", " ", str(subject or "").strip())
    low = text.lower()
    out: dict[str, Any] = {
        "type": "OTHER",
        "price_affecting": False,
        "ratio": "",
        "expected_jump_pct": None,
    }
    if not text:
        return out
    if "split" in low or "sub-division" in low or "subdivision" in low:
        out["type"] = "SPLIT"
        out["price_affecting"] = True
        m = re.search(r"from\s*(?:rs\.?|₹)?\s*([0-9.]+)[^0-9]+to\s*(?:re\.?|rs\.?|₹)?\s*([0-9.]+)", low)
        if m:
            old_v, new_v = float(m.group(1)), float(m.group(2))
            if old_v > 0 and new_v > 0:
                out["ratio"] = f"{old_v:g}:{new_v:g}"
                out["expected_jump_pct"] = round(((new_v / old_v) - 1.0) * 100.0, 2)
        return out
    if "bonus" in low:
        out["type"] = "BONUS"
        out["price_affecting"] = True
        m = re.search(r"(\d+(?:\.\d+)?)\s*[:/]\s*(\d+(?:\.\d+)?)", low)
        if m:
            new_sh, held = float(m.group(1)), float(m.group(2))
            out["ratio"] = f"{new_sh:g}:{held:g}"
            if held > 0 and new_sh >= 0:
                out["expected_jump_pct"] = round((held / (new_sh + held) - 1.0) * 100.0, 2)
        return out
    if "rights" in low:
        out["type"] = "RIGHTS"
        out["price_affecting"] = True
        m = re.search(r"(\d+(?:\.\d+)?)\s*:\s*(\d+(?:\.\d+)?)", low)
        if m:
            out["ratio"] = f"{m.group(1)}:{m.group(2)}"
        return out
    if "demerger" in low or "scheme of arrangement" in low or "amalgamation" in low:
        out["type"] = "DEMERGER" if "demerger" in low else "AMALGAMATION"
        out["price_affecting"] = True
        return out
    if "buy back" in low or "buyback" in low:
        out["type"] = "BUYBACK"
        return out
    if "dividend" in low:
        out["type"] = "DIVIDEND"
        return out
    if "interest" in low:
        out["type"] = "INTEREST"
        return out
    return out


def parse_nse_corporate_actions(payload: Any) -> list[dict[str, Any]]:
    """Normalize raw NSE `/api/corporates-corporateActions` rows."""
    if not isinstance(payload, list):
        return []
    events: list[dict[str, Any]] = []
    for row in payload:
        if not isinstance(row, dict):
            continue
        sym = str(row.get("symbol") or "").strip().upper()
        if not sym:
            continue
        subject = str(row.get("subject") or "").strip()
        meta = parse_action_subject(subject)
        events.append(
            {
                "symbol": sym,
                "company": str(row.get("comp") or "").strip()[:120],
                "isin": str(row.get("isin") or "").strip().upper(),
                "ex_date": _parse_nse_date(row.get("exDate")),
                "record_date": _parse_nse_date(row.get("recDate")),
                "subject": subject[:180],
                "type": meta["type"],
                "price_affecting": bool(meta["price_affecting"]),
                "ratio": meta["ratio"],
                "expected_jump_pct": meta["expected_jump_pct"],
                "source": "NSE_CORPORATE_ACTIONS",
            }
        )
    return events


def match_corp_action_to_jump(
    ticker: str,
    jump_date: str,
    jump_pct: float,
    events: list[dict[str, Any]] | None,
    *,
    window_days: int = 5,
) -> dict[str, Any]:
    """Match an unexplained large price jump to a price-affecting NSE action."""
    if events is None:
        return {
            "verified": False,
            "status": "UNAVAILABLE",
            "matched_event": None,
            "ratio_consistent": None,
            "reasons": ["corporate-action feed unavailable; keep fail-closed suspect flag"],
        }
    tk = str(ticker or "").strip().upper()
    jdt = _to_iso_date(jump_date)
    if jdt is None:
        return {
            "verified": False,
            "status": "INVALID_DATE",
            "matched_event": None,
            "ratio_consistent": None,
            "reasons": ["invalid jump date"],
        }
    candidates = [
        e for e in events
        if isinstance(e, dict)
        and str(e.get("symbol") or "").strip().upper() == tk
        and e.get("price_affecting")
        and e.get("type") in PRICE_AFFECTING_TYPES
    ]
    dated = [e for e in candidates if _to_iso_date(e.get("ex_date") or e.get("action_date")) is not None]
    undated = [e for e in candidates if _to_iso_date(e.get("ex_date") or e.get("action_date")) is None]
    near: list[tuple[int, dict[str, Any]]] = []
    for ev in dated:
        edt = _to_iso_date(ev.get("ex_date") or ev.get("action_date"))
        if edt is None:
            continue
        gap = abs((edt - jdt).days)
        if gap <= max(0, int(window_days)):
            near.append((gap, ev))
    if not near:
        if undated:
            return {
                "verified": False,
                "status": "ANNOUNCED_UNDATED",
                "matched_event": undated[0],
                "ratio_consistent": None,
                "reasons": ["action announced but exact ex-date unavailable"],
            }
        return {
            "verified": False,
            "status": "UNVERIFIED",
            "matched_event": None,
            "ratio_consistent": None,
            "reasons": ["no price-affecting NSE corporate action near jump date"],
        }
    near.sort(key=lambda x: x[0])
    ev = near[0][1]
    expected = ev.get("expected_jump_pct")
    ratio_consistent: bool | None = None
    if isinstance(expected, (int, float)):
        tol = max(8.0, 0.30 * abs(float(expected)))
        ratio_consistent = abs(float(jump_pct) - float(expected)) <= tol
        if not ratio_consistent:
            return {
                "verified": False,
                "status": "RATIO_MISMATCH",
                "matched_event": ev,
                "ratio_consistent": False,
                "reasons": [
                    f"observed jump {float(jump_pct):+.1f}% inconsistent with expected {float(expected):+.1f}% ({ev.get('ratio')})"
                ],
            }
    else:
        # RIGHTS/DEMERGER etc. - date match verifies event existence, ratio not checkable
        ratio_consistent = None
    return {
        "verified": True,
        "status": "VERIFIED",
        "matched_event": ev,
        "ratio_consistent": ratio_consistent,
        "reasons": [f"matched {ev.get('type')} on {ev.get('ex_date')} ({ev.get('subject', '')[:80]})"],
    }
