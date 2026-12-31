"""Unified dated event store (deterministic adapters; optional residual LLM later).

Stored in data/journal.db tables `events` + `event_thesis_links`. Zero network here:
all adapters consume already-fetched payloads from filings/alpha feeds/sections/calendar.
Exact + near-duplicate collapse retains the highest-reliability source; every event carries
event_date (valid_time), knowledge_time, source reliability, deterministic event_type,
polarity/severity/materiality, and bounded facts.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

import config
from tl_tools.core.db import open_db, open_db_ro

DEFAULT_EVENTS_DB = config.DATA_DIR / "journal.db"

SOURCE_RELIABILITY: dict[str, float] = {
    "nse_filing": 0.95,
    "bse_filing": 0.95,
    "corp_action": 0.95,
    "upcoming_event": 0.90,
    "shareholding": 0.85,
    "delivery": 0.85,
    "insider": 0.85,
    "concall": 0.80,
    "broker_action": 0.70,
    "rapid_result": 0.70,
    "discover_alert": 0.60,
    "market_insight": 0.55,
    "recommended": 0.50,
    "news_headline": 0.50,
    "market_flow": 0.70,
    "analyst_note": 0.40,
}

EVENT_TYPES: tuple[str, ...] = (
    "results", "guidance", "order_win", "capex", "mgmt_change", "regulatory",
    "governance", "credit", "insider", "dividend_split", "flow", "macro", "other",
)

_TYPE_PATTERNS: tuple[tuple[str, str], ...] = (
    ("mgmt_change", r"\b(resignation|resigns?|appointed|appointment|chief financial|cfo|ceo|managing director|auditor|company secretary|md\b)"),
    ("governance", r"\b(fraud|probe|pledge|default|insolvency|nclt|money laundering|scam|penalty|show cause)"),
    ("regulatory", r"\b(sebi|usfda|fda|warning letter|drug approval|anda|inspection|regulatory|approval|license|licence|ban\b)"),
    ("credit", r"\b(credit rating|crisil|icra|care ratings|downgrade|upgrade|rating action)"),
    ("guidance", r"\b(guidance|outlook|forecast|estimates? (?:cut|raised|revised)|lowered|withdrawn)"),
    ("results", r"\b(results?|quarterly|earnings|q[1-4]\b|financial performance|profit|revenue|ebitda|margin)"),
    ("order_win", r"\b(order|contract|tender|bagged|awarded|loa|letter of award|work order|purchase order)"),
    ("capex", r"\b(capex|capacity expansion|plant|commissioning|new facility|greenfield|brownfield|acqui(?:re|sition)|merger|amalgamation)"),
    ("dividend_split", r"\b(dividend|bonus|stock split|sub-division|buy ?back|rights issue|demerger|record date|ex-date)"),
    ("insider", r"\b(promoter|insider|sast|open market (?:buy|sell)|disposal|acquisition of shares)"),
    ("flow", r"\b(delivery|fii|dii|mutual fund|mf\b|block deal|bulk deal|holding change)"),
    ("macro", r"\b(rbi|inflation|gdp|crude|usd|treasury|yield|fed\b|policy)"),
)

_POL_POS = re.compile(r"\b(order win|bagged|awarded|approved|approval|upgrade|beats?|record|growth|expansion|buy|increase|raised|strong|profit|revenue growth|dividend|acqui)\b", re.I)
_POL_NEG = re.compile(r"\b(resign[a-z]*|penalty|warning letter|fraud|probe|downgrade|cut|lowered|miss[a-z]*|decline|loss|default|pledge|disposal|sell|withdraw|delay|pressure|weak|fall|qualified opinion)\b", re.I)

_SEVERITY_WEIGHTS = {"critical": 1.0, "high": 0.85, "medium": 0.6, "low": 0.35}
_TYPE_WEIGHTS = {"governance": 0.95, "regulatory": 0.85, "mgmt_change": 0.8, "credit": 0.8, "guidance": 0.75, "results": 0.7, "order_win": 0.7, "capex": 0.65, "insider": 0.6, "flow": 0.55, "dividend_split": 0.55, "macro": 0.5, "other": 0.4}


def _clean(text: Any, max_len: int = 160) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()[:max_len]


def _parse_date(raw: Any) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    for fmt in ("%Y-%m-%d", "%d-%b-%Y", "%d-%B-%Y", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(s[:10] if fmt == "%Y-%m-%d" else s, fmt).date().isoformat()
        except ValueError:
            continue
    m = re.search(r"(\d{4}-\d{2}-\d{2})", s)
    return m.group(1) if m else ""


def classify_event_type(title: str, summary: str = "", category: str = "") -> str:
    blob = f"{category} {title} {summary}".lower()
    for typ, pat in _TYPE_PATTERNS:
        if re.search(pat, blob, re.I):
            return typ
    return "other"


def classify_polarity(title: str, summary: str = "") -> str:
    blob = f"{title} {summary}"
    pos = bool(_POL_POS.search(blob))
    neg = bool(_POL_NEG.search(blob))
    if pos and neg:
        return "mixed"
    if pos:
        return "positive"
    if neg:
        return "negative"
    return "neutral"


def default_severity(event_type: str, polarity: str) -> str:
    if event_type in ("governance", "regulatory", "mgmt_change", "credit") and polarity in ("negative", "mixed"):
        return "high" if event_type != "governance" else "critical"
    if event_type in ("results", "guidance", "order_win", "capex"):
        return "medium"
    return "low"


def compute_materiality(event_type: str, severity: str, reliability: float) -> float:
    tw = _TYPE_WEIGHTS.get(event_type, 0.4)
    sw = _SEVERITY_WEIGHTS.get(severity, 0.5)
    rel = max(0.0, min(1.0, float(reliability or 0.5)))
    return round(min(1.0, rel * (0.45 * tw + 0.55 * sw)), 3)


def _tokens(text: str) -> set[str]:
    stop = {"ltd", "limited", "india", "industries", "industry", "the", "and", "for", "with", "from", "company", "co", "corp", "corporation", "update", "announcement", "board", "meeting"}
    return {t for t in re.findall(r"[a-z0-9]{3,}", str(text or "").lower()) if t not in stop}


def _jaccard(a: str, b: str) -> float:
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def normalize_event(
    *,
    ticker: str,
    source: str,
    title: str,
    event_type: str = "",
    summary: str = "",
    event_date: str = "",
    knowledge_time: str | None = None,
    published_at: str = "",
    source_url: str = "",
    source_id: str = "",
    polarity: str = "",
    severity: str = "",
    facts: list[dict[str, Any]] | None = None,
    extraction_method: str = "parser",
    verified: bool = True,
    raw_ref: str = "",
    stock_name: str = "",
) -> dict[str, Any]:
    kt = str(knowledge_time or datetime.now().isoformat(timespec="seconds"))
    ed = _parse_date(event_date) or kt[:10]
    src = str(source or "other").strip().lower()
    rel = float(SOURCE_RELIABILITY.get(src, 0.5))
    title_c = _clean(title, 160)
    summary_c = _clean(summary, 600)
    typ = event_type if event_type in EVENT_TYPES else classify_event_type(title_c, summary_c)
    pol = polarity if polarity in ("positive", "negative", "neutral", "mixed") else classify_polarity(title_c, summary_c)
    sev = severity if severity in ("critical", "high", "medium", "low") else default_severity(typ, pol)
    mat = compute_materiality(typ, sev, rel)
    content_hash = hashlib.sha256(f"{str(ticker).upper()}|{src}|{typ}|{title_c.lower()}|{ed}".encode("utf-8")).hexdigest()[:24]
    event_id = f"EV_{str(ticker).upper()}_{content_hash[:16]}"
    return {
        "event_id": event_id,
        "ticker": str(ticker or "").strip().upper(),
        "stock_name": _clean(stock_name, 120),
        "event_date": ed,
        "published_at": str(published_at or "")[:19],
        "knowledge_time": kt,
        "source": src,
        "source_url": str(source_url or "")[:300],
        "source_id": str(source_id or "")[:120],
        "source_reliability": round(rel, 2),
        "event_type": typ,
        "polarity": pol,
        "severity": sev,
        "materiality_score": mat,
        "title": title_c,
        "summary": summary_c,
        "content_hash": content_hash,
        "dedupe_key": f"{str(ticker).upper()}|{typ}",
        "extraction_method": str(extraction_method or "parser"),
        "verified": bool(verified),
        "raw_ref": str(raw_ref or "")[:200],
        "facts": list(facts or [])[:5],
        "kpi_hints": [],
        "llm_meta": {},
    }


# ---------------------------------------------------------------------------
# Deterministic adapters (zero network; consume already-fetched payloads)
# ---------------------------------------------------------------------------

def _iter_items(payload: Any) -> list[Any]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for k in ("items", "filings", "top_items", "results", "events", "rows", "data"):
            if isinstance(payload.get(k), list):
                return payload[k]
        if any(k in payload for k in ("headline", "title", "summary", "text", "headline_text", "desc")):
            return [payload]
    return []


def events_from_stock_announcements(payload: Any, ticker: str, stock_name: str = "", *, knowledge_time: str | None = None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    tk = str(ticker or "").strip().upper()
    items = _iter_items(payload)
    payload_source = str(payload.get("source") or "nse_filing") if isinstance(payload, dict) else "nse_filing"
    source = "bse_filing" if "bse" in payload_source.lower() else "nse_filing"
    for it in items:
        if not isinstance(it, dict):
            if isinstance(it, str) and it.strip():
                it = {"title": it}
            else:
                continue
        title = str(it.get("headline") or it.get("title") or it.get("NEWSSUB") or it.get("subject") or it.get("category") or "").strip()
        if not title:
            continue
        summary = str(it.get("summary") or it.get("desc") or it.get("attchmntText") or it.get("MORE") or "").strip()
        ev_date = _parse_date(it.get("date") or it.get("event_date") or it.get("NEWS_DT") or it.get("DT_TM") or it.get("announcement_date"))
        cat = str(it.get("category") or it.get("CATEGORY") or it.get("subcategory") or "")
        typ = classify_event_type(title, summary, cat)
        out.append(normalize_event(
            ticker=tk, source=source, event_type=typ, title=title, summary=summary,
            event_date=ev_date, knowledge_time=knowledge_time,
            source_url=str(it.get("url") or it.get("attchmntFile") or it.get("pdf_url") or ""),
            source_id=str(it.get("id") or it.get("source_id") or ""),
            polarity=classify_polarity(title, summary), facts=it.get("facts") if isinstance(it.get("facts"), list) else [],
            verified=True, raw_ref="filings", stock_name=stock_name,
        ))
    return out[:8]


def events_from_market_bundle(bundle: dict[str, Any], ticker: str, stock_name: str = "", *, as_of: str = "", knowledge_time: str | None = None) -> list[dict[str, Any]]:
    if not isinstance(bundle, dict):
        return []
    tk = str(ticker or "").strip().upper()
    out: list[dict[str, Any]] = []
    snap = bundle.get("snapshot") if isinstance(bundle.get("snapshot"), dict) else bundle
    kt = knowledge_time or datetime.now().isoformat(timespec="seconds")
    matched = bundle.get("matched_events") or snap.get("matched_events") or []
    if isinstance(matched, list):
        for ev in matched:
            if isinstance(ev, dict):
                title = str(ev.get("headline") or ev.get("title") or ev.get("text") or "").strip()
                if not title:
                    continue
                summary = str(ev.get("summary") or ev.get("detail") or "").strip()
                typ = str(ev.get("event_type") or classify_event_type(title, summary, str(ev.get("category") or "")))
                pol = str(ev.get("polarity") or classify_polarity(title, summary))
                out.append(normalize_event(
                    ticker=tk, source=str(ev.get("source") or "market_insight"), event_type=typ, title=title,
                    summary=summary, event_date=str(ev.get("date") or ev.get("event_date") or as_of),
                    knowledge_time=kt, source_url=str(ev.get("url") or ""), polarity=pol,
                    verified=bool(ev.get("verified", False)) if ev.get("source") in ("rapid_result",) else False,
                    extraction_method="parser", stock_name=stock_name,
                ))
            elif isinstance(ev, str) and ev.strip():
                out.append(normalize_event(ticker=tk, source="market_insight", event_type=classify_event_type(ev), title=ev, event_date=as_of, knowledge_time=kt, verified=False, stock_name=stock_name))
    for key, src in (("discover_alert", "discover_alert"), ("broker_action_alert", "broker_action"), ("filings_summary", "nse_filing"), ("top_pdf_excerpt", "nse_filing"), ("concall_highlights", "concall")):
        val = snap.get(key) or bundle.get(key)
        if not val:
            continue
        if isinstance(val, dict):
            title = str(val.get("headline") or val.get("title") or val.get("summary") or val.get("text") or "").strip()
            summary = str(val.get("summary") or val.get("detail") or val.get("text") or "").strip()
            ev_date = str(val.get("date") or as_of)
        else:
            title = str(val).strip()
            summary = title
            ev_date = as_of
        if not title:
            continue
        if key == "top_pdf_excerpt":
            title = f"Filing excerpt: {_clean(title, 90)}"
        out.append(normalize_event(
            ticker=tk, source=src, event_type=classify_event_type(title, summary), title=title, summary=summary,
            event_date=ev_date, knowledge_time=kt,
            verified=src in ("nse_filing", "concall") or False, extraction_method="parser", stock_name=stock_name,
        ))
    return out[:10]


_CORP_SUFFIX_RE = re.compile(
    r"\b(ltd|limited|india|industries|industry|corp|corporation|co|company|inc|plc)\b",
    re.I,
)


def _norm_company(raw: Any) -> str:
    s = re.sub(r"[^a-z0-9]+", " ", str(raw or "").lower())
    s = _CORP_SUFFIX_RE.sub(" ", s)
    return re.sub(r"\s+", " ", s).strip()


def _match_stock_text(item: Any, ticker: str, stock_name: str) -> bool:
    tk_u = str(ticker or "").strip().upper()
    tk_l = tk_u.lower()
    nm_clean = _norm_company(stock_name)
    tk_pat = re.compile(rf"\b{re.escape(tk_l)}\b") if len(tk_l) >= 2 else None
    paren_tk_pat = re.compile(rf"\({re.escape(tk_u)}\)", re.I) if tk_u else None

    if isinstance(item, str):
        low = item.lower()
        if tk_pat and tk_pat.search(low):
            return True
        if nm_clean and len(nm_clean) >= 6:
            return bool(re.search(rf"\b{re.escape(nm_clean)}\b", _norm_company(item)))
        return False
    if not isinstance(item, dict):
        return False

    # Structured ticker/symbol fields match strictly
    sym_vals = [str(item.get(k) or "").strip() for k in ("ticker", "symbol")]
    sym_vals = [v for v in sym_vals if v]
    if sym_vals:
        if any(v.upper() == tk_u for v in sym_vals if tk_u):
            return True
        # If explicit ticker/symbol exists and disagrees, do not fuzzy-match other fields.
        return False

    # Structured company/stock/name fields match exact normalized ticker, (TICKER), or normalized name
    name_vals = [str(item.get(k) or "").strip() for k in ("stock", "company", "name")]
    name_vals = [v for v in name_vals if v]
    if name_vals:
        for v in name_vals:
            v_clean = _norm_company(v)
            if tk_u and (v.upper() == tk_u or v_clean == tk_l or (paren_tk_pat and paren_tk_pat.search(v))):
                return True
            if nm_clean and len(nm_clean) >= 4 and v_clean == nm_clean:
                return True
        return False

    # Only fall back to free-text headline/title/text when no structured identity exists
    blob = " ".join(str(item.get(k) or "").strip() for k in ("headline", "title", "text")).strip()
    if not blob:
        return False
    if tk_pat and tk_pat.search(blob.lower()):
        return True
    if nm_clean and len(nm_clean) >= 6:
        return bool(re.search(rf"\b{re.escape(nm_clean)}\b", _norm_company(blob)))
    return False


def events_from_trendlyne_alpha(context: dict[str, Any], ticker: str, stock_name: str = "", *, as_of: str = "", knowledge_time: str | None = None) -> list[dict[str, Any]]:
    if not isinstance(context, dict):
        return []
    tk = str(ticker or "").strip().upper()
    kt = knowledge_time or datetime.now().isoformat(timespec="seconds")
    out: list[dict[str, Any]] = []
    # discover alerts
    raw_alerts = context.get("discover_alerts")
    if isinstance(raw_alerts, dict):
        for bucket in ("catalysts", "risks", "items"):
            items = raw_alerts.get(bucket)
            if isinstance(items, list):
                for it in items:
                    if not _match_stock_text(it, tk, stock_name):
                        continue
                    title = it if isinstance(it, str) else str(it.get("headline") or it.get("title") or it.get("detail") or it.get("text") or "")
                    if not title.strip():
                        continue
                    pol = "negative" if bucket == "risks" or "risk" in bucket else classify_polarity(title)
                    out.append(normalize_event(ticker=tk, source="discover_alert", event_type=classify_event_type(title), title=title, summary=title, event_date=as_of, knowledge_time=kt, polarity=pol, verified=False, stock_name=stock_name))
    elif isinstance(raw_alerts, list):
        for it in raw_alerts:
            if _match_stock_text(it, tk, stock_name):
                title = it if isinstance(it, str) else str(it.get("headline") or it.get("title") or it.get("detail") or it.get("text") or "")
                if title.strip():
                    out.append(normalize_event(ticker=tk, source="discover_alert", event_type=classify_event_type(title), title=title, summary=title, event_date=as_of, knowledge_time=kt, verified=False, stock_name=stock_name))
    # broker actions
    raw_broker = context.get("broker_actions")
    broker_items: list[Any] = []
    if isinstance(raw_broker, dict):
        for k in ("items", "upgrades", "downgrades", "actions", "rows"):
            if isinstance(raw_broker.get(k), list):
                broker_items.extend(raw_broker[k])
    elif isinstance(raw_broker, list):
        broker_items = raw_broker
    for it in broker_items:
        if not _match_stock_text(it, tk, stock_name):
            continue
        if isinstance(it, dict):
            act = str(it.get("action") or it.get("rating") or it.get("call") or it.get("headline") or "").strip()
            broker = str(it.get("broker") or it.get("house") or it.get("source") or "").strip()
            title = f"{broker + ': ' if broker else ''}{act or 'broker action'}"
            ev_date = str(it.get("date") or as_of)
        else:
            title = str(it).strip()
            ev_date = as_of
            act = title
        if not title:
            continue
        pol = "positive" if any(w in act.lower() for w in ("upgrade", "buy", "outperform", "accumulate", "initiate")) else ("negative" if any(w in act.lower() for w in ("downgrade", "sell", "underperform", "reduce")) else classify_polarity(act))
        out.append(normalize_event(ticker=tk, source="broker_action", event_type="other", title=title, summary=act, event_date=ev_date, knowledge_time=kt, polarity=pol, verified=False, stock_name=stock_name))
    # group insider
    gi = context.get("group_insider")
    if isinstance(gi, dict):
        for key, pol in (("promoter_market_buys", "positive"), ("promoter_disposals", "negative")):
            for it in gi.get(key) or []:
                if _match_stock_text(it, tk, stock_name):
                    title = f"Group insider {key.replace('_', ' ')}: {it if isinstance(it, str) else str(it.get('stock') or it.get('company') or '')}"[:140]
                    out.append(normalize_event(ticker=tk, source="insider", event_type="insider", title=title, summary=title, event_date=as_of, knowledge_time=kt, polarity=pol, verified=False, stock_name=stock_name))
    return out[:10]


def events_from_stock_sections(snapshot: dict[str, Any], ticker: str, stock_name: str = "", *, as_of: str = "", knowledge_time: str | None = None) -> list[dict[str, Any]]:
    if not isinstance(snapshot, dict):
        return []
    tk = str(ticker or "").strip().upper()
    kt = knowledge_time or datetime.now().isoformat(timespec="seconds")
    out: list[dict[str, Any]] = []
    deliv = snapshot.get("delivery") if isinstance(snapshot.get("delivery"), dict) else {}
    if deliv:
        chg = deliv.get("delivery_chg_pp")
        latest = deliv.get("latest_delivery_pct") or deliv.get("delivery_pct")
        avg = deliv.get("week_avg_delivery_pct") or deliv.get("avg_5d_delivery_pct")
        try:
            if chg is None and latest is not None and avg is not None:
                chg = float(latest) - float(avg)
        except (TypeError, ValueError):
            chg = None
        try:
            chg_val = float(chg) if chg is not None else None
        except (TypeError, ValueError):
            chg_val = None
        if (chg_val is not None and abs(chg_val) >= 5.0) or deliv.get("rising"):
            pos = (chg_val is not None and chg_val >= 0) or bool(deliv.get("rising"))
            if chg_val is None:
                chg_val = 1.0 if pos else -1.0
            title = f"Delivery trend {'up' if pos else 'down'} {chg_val:+.1f}pp"
            out.append(normalize_event(ticker=tk, source="delivery", event_type="flow", title=title, summary=title, event_date=str(deliv.get("as_of") or as_of), knowledge_time=kt, polarity="positive" if pos else "negative", facts=[{"fact": "delivery_chg_pp", "value": chg_val, "unit": "pp"}], verified=True, stock_name=stock_name))
    sh = snapshot.get("shareholding") if isinstance(snapshot.get("shareholding"), dict) else {}
    if sh:
        qoq = sh.get("qoq_change_pct") if isinstance(sh.get("qoq_change_pct"), dict) else {}
        for key, label in (("promoter_qoq_change", "Promoter holding"), ("fii_qoq_change", "FII holding"), ("mf_qoq_change", "MF holding"), ("dii_qoq_change", "DII holding")):
            val = sh.get(key)
            if val is None:
                val = qoq.get(key.replace("_qoq_change", ""))
            try:
                fv = float(val) if val is not None else None
            except (TypeError, ValueError):
                fv = None
            if fv is not None and abs(fv) >= 0.5:
                title = f"{label} {'increased' if fv > 0 else 'decreased'} {fv:+.2f}pp QoQ"
                out.append(normalize_event(ticker=tk, source="shareholding", event_type="flow", title=title, summary=title, event_date=str(sh.get("as_of") or as_of), knowledge_time=kt, polarity="positive" if fv > 0 else "negative", facts=[{"fact": label, "value": fv, "unit": "pp"}], verified=True, stock_name=stock_name))
        pledge = sh.get("promoter_pledge_pct")
        try:
            pf = float(pledge) if pledge is not None else None
        except (TypeError, ValueError):
            pf = None
        if pf is not None and pf >= 5.0:
            title = f"Promoter pledge {pf:.1f}%"
            out.append(normalize_event(ticker=tk, source="shareholding", event_type="governance", title=title, summary=title, event_date=str(sh.get("as_of") or as_of), knowledge_time=kt, polarity="negative", severity="high", verified=True, stock_name=stock_name))
    ins = snapshot.get("insider_sast") if isinstance(snapshot.get("insider_sast"), dict) else {}
    if ins:
        buys = ins.get("promoter_open_mkt_buys") or ins.get("promoter_buys") or 0
        sells = ins.get("promoter_disposals") or 0
        try:
            b_n, s_n = int(buys), int(sells)
        except (TypeError, ValueError):
            b_n = s_n = 0
        if b_n > 0:
            out.append(normalize_event(ticker=tk, source="insider", event_type="insider", title=f"Promoter open-market buy(s): {b_n}", event_date=as_of, knowledge_time=kt, polarity="positive", verified=True, stock_name=stock_name))
        if s_n > 0:
            out.append(normalize_event(ticker=tk, source="insider", event_type="insider", title=f"Promoter disposal(s): {s_n}", event_date=as_of, knowledge_time=kt, polarity="negative", verified=True, stock_name=stock_name))
    con = snapshot.get("consensus") if isinstance(snapshot.get("consensus"), dict) else (snapshot.get("consensus_metrics") if isinstance(snapshot.get("consensus_metrics"), dict) else {})
    if con and (con.get("target_price") is not None or con.get("upside_pct") is not None):
        try:
            up = float(con.get("upside_pct")) if con.get("upside_pct") is not None else None
        except (TypeError, ValueError):
            up = None
        if up is not None and abs(up) >= 10.0:
            title = f"Consensus upside {up:+.1f}% (target {con.get('target_price')})"
            out.append(normalize_event(ticker=tk, source="recommended", event_type="other", title=title, summary=title, event_date=str(con.get("as_of") or as_of), knowledge_time=kt, polarity="positive" if up > 0 else "negative", verified=False, stock_name=stock_name))
    deals = snapshot.get("deals") if isinstance(snapshot.get("deals"), dict) else {}
    for it in (deals.get("items") or [])[:6] if isinstance(deals.get("items"), list) else []:
        if not isinstance(it, dict):
            continue
        side = str(it.get("side") or it.get("action") or "").strip()
        if "intraday" in side.lower() or not side:
            continue
        title = f"Bulk/block deal: {side}"
        out.append(normalize_event(ticker=tk, source="flow", event_type="flow", title=title, summary=str(it.get("detail") or ""), event_date=str(it.get("date") or as_of), knowledge_time=kt, polarity="positive" if "buy" in side.lower() else "negative", verified=False, stock_name=stock_name))
    ca = snapshot.get("corporate_actions")
    if isinstance(ca, dict):
        events = ca.get("events") if isinstance(ca.get("events"), list) else []
        for it in events[:5]:
            if isinstance(it, dict) and (it.get("subject") or it.get("headline") or it.get("type")):
                title = str(it.get("subject") or it.get("headline") or it.get("type"))
                out.append(normalize_event(ticker=tk, source="corp_action", event_type="dividend_split", title=title, summary=title, event_date=str(it.get("ex_date") or it.get("event_date") or as_of), knowledge_time=kt, polarity="neutral", severity="medium", verified=True, stock_name=stock_name))
    return out[:12]


def events_from_snapshot_triggers(snapshot: dict[str, Any], ticker: str, stock_name: str = "", *, as_of: str = "", knowledge_time: str | None = None) -> list[dict[str, Any]]:
    if not isinstance(snapshot, dict):
        return []
    tk = str(ticker or "").strip().upper()
    kt = knowledge_time or datetime.now().isoformat(timespec="seconds")
    triggers = snapshot.get("recent_triggers")
    if isinstance(triggers, str):
        triggers = [triggers]
    out: list[dict[str, Any]] = []
    if isinstance(triggers, list):
        for t in triggers[:4]:
            txt = str(t or "").strip()
            if not txt:
                continue
            date_part = _parse_date(txt[:20])
            title = re.sub(r"^\d{4}-\d{2}-\d{2}[:\s-]*", "", txt).strip()
            out.append(normalize_event(ticker=tk, source="news_headline", event_type=classify_event_type(title), title=title, summary=title, event_date=date_part or as_of, knowledge_time=kt, verified=False, stock_name=stock_name))
    return out


def events_from_upcoming_calendar(ticker: str, payload: Any, stock_name: str = "", *, as_of: str = "", knowledge_time: str | None = None) -> list[dict[str, Any]]:
    tk = str(ticker or "").strip().upper()
    kt = knowledge_time or datetime.now().isoformat(timespec="seconds")
    items: list[Any] = []
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict):
        if isinstance(payload.get("by_ticker"), dict) and isinstance(payload["by_ticker"].get(tk), list):
            items = payload["by_ticker"][tk]
        elif isinstance(payload.get("events"), list):
            items = payload["events"]
        else:
            for ev in payload.get("events") or []:
                if isinstance(ev, dict) and str(ev.get("symbol") or ev.get("ticker") or "").upper() == tk:
                    items.append(ev)
    out: list[dict[str, Any]] = []
    for it in items[:5]:
        if not isinstance(it, dict):
            continue
        purpose = str(it.get("purpose") or it.get("event") or "Board meeting").strip()
        dt = _parse_date(it.get("date") or it.get("event_date"))
        out.append(normalize_event(ticker=tk, source="upcoming_event", event_type=classify_event_type(purpose), title=f"Upcoming event: {purpose}", summary=str(it.get("bm_desc") or ""), event_date=dt or as_of, knowledge_time=kt, polarity="neutral", severity="medium" if it.get("is_binary") else "low", verified=True, stock_name=stock_name))
    return out


def events_from_bundle(bundle: dict[str, Any], ticker: str, stock_name: str = "", *, as_of: str = "", knowledge_time: str | None = None, context: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    if isinstance(context, dict):
        events.extend(events_from_stock_announcements(context.get("filings_payload") or context.get("announcements"), ticker, stock_name, knowledge_time=knowledge_time))
        events.extend(events_from_trendlyne_alpha(context, ticker, stock_name, as_of=as_of, knowledge_time=knowledge_time))
        events.extend(events_from_upcoming_calendar(ticker, context.get("upcoming_events_data"), stock_name, as_of=as_of, knowledge_time=knowledge_time))
    if isinstance(bundle, dict):
        snap = bundle.get("snapshot") if isinstance(bundle.get("snapshot"), dict) else bundle
        events.extend(events_from_market_bundle(bundle, ticker, stock_name, as_of=as_of, knowledge_time=knowledge_time))
        events.extend(events_from_stock_sections(snap, ticker, stock_name, as_of=as_of, knowledge_time=knowledge_time))
        events.extend(events_from_snapshot_triggers(snap, ticker, stock_name, as_of=as_of, knowledge_time=knowledge_time))
    return events


class EventStore:
    """SQLite event store in data/journal.db."""

    def __init__(self, db_path: Path | str | None = None, *, ensure_schema: bool = True) -> None:
        self.db_path = Path(db_path) if db_path is not None else DEFAULT_EVENTS_DB
        self.ensure_schema = bool(ensure_schema)
        if self.ensure_schema:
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
                CREATE TABLE IF NOT EXISTS events (
                    event_id TEXT PRIMARY KEY,
                    ticker TEXT NOT NULL,
                    stock_name TEXT DEFAULT '',
                    event_date TEXT NOT NULL,
                    published_at TEXT DEFAULT '',
                    knowledge_time TEXT NOT NULL,
                    source TEXT NOT NULL,
                    source_url TEXT DEFAULT '',
                    source_id TEXT DEFAULT '',
                    source_reliability REAL DEFAULT 0.5,
                    event_type TEXT DEFAULT 'other',
                    polarity TEXT DEFAULT 'neutral',
                    severity TEXT DEFAULT 'low',
                    materiality_score REAL DEFAULT 0.0,
                    title TEXT DEFAULT '',
                    summary TEXT DEFAULT '',
                    content_hash TEXT NOT NULL UNIQUE,
                    dedupe_key TEXT DEFAULT '',
                    extraction_method TEXT DEFAULT 'parser',
                    verified INTEGER DEFAULT 0,
                    raw_ref TEXT DEFAULT '',
                    facts_json TEXT DEFAULT '[]',
                    kpi_hints_json TEXT DEFAULT '[]',
                    llm_meta_json TEXT DEFAULT '{}',
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS event_thesis_links (
                    event_id TEXT NOT NULL,
                    thesis_id TEXT NOT NULL,
                    kpi_key TEXT DEFAULT '',
                    impact TEXT DEFAULT '',
                    materiality REAL DEFAULT 0.0,
                    linked_at TEXT NOT NULL,
                    linked_by TEXT DEFAULT 'rule',
                    UNIQUE(event_id, thesis_id)
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_events_ticker_date ON events(ticker, event_date)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_events_knowledge ON events(knowledge_time)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_events_source ON events(source, event_date)")
            conn.commit()

    def upsert_event(self, ev: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(ev, dict) or not ev.get("ticker") or not ev.get("title"):
            return {"event_id": "", "created": False, "merged": False, "error": "missing ticker/title"}
        src = str(ev.get("source") or "other").lower()
        rel = float(ev.get("source_reliability") or SOURCE_RELIABILITY.get(src, 0.5))
        typ = str(ev.get("event_type") or "other")
        chash = str(ev.get("content_hash") or hashlib.sha256(f"{ev.get('ticker')}|{src}|{typ}|{str(ev.get('title','')).lower()}|{ev.get('event_date','')}".encode()).hexdigest()[:24])
        event_id = str(ev.get("event_id") or f"EV_{str(ev['ticker']).upper()}_{chash[:16]}")
        kt = str(ev.get("knowledge_time") or datetime.now().isoformat(timespec="seconds"))
        ed = str(ev.get("event_date") or kt[:10])
        with self._connect() as conn:
            existing = conn.execute("SELECT * FROM events WHERE content_hash = ?", (chash,)).fetchone()
            if existing:
                return {"event_id": existing["event_id"], "created": False, "merged": True, "reason": "exact_duplicate"}
            # near-duplicate: same ticker, date within 5d, similar title tokens
            try:
                d0 = datetime.strptime(ed[:10], "%Y-%m-%d").date()
            except ValueError:
                d0 = None
            near_rows = conn.execute("SELECT * FROM events WHERE ticker = ? ORDER BY event_date DESC LIMIT 40", (str(ev["ticker"]).upper(),)).fetchall()
            for r in near_rows:
                if d0 is not None:
                    try:
                        d1 = datetime.strptime(str(r["event_date"])[:10], "%Y-%m-%d").date()
                    except ValueError:
                        d1 = None
                    if d1 is not None and abs((d0 - d1).days) > 5:
                        continue
                if _jaccard(str(ev.get("title")), str(r["title"])) >= 0.72:
                    incoming_llm = str(ev.get("extraction_method") or "parser") == "llm_residual"
                    existing_parser = str(r["extraction_method"] or "parser") != "llm_residual"
                    if incoming_llm and existing_parser:
                        # Never let a lower-trust LLM extraction clobber parser evidence.
                        return {"event_id": r["event_id"], "created": False, "merged": True, "reason": "near_duplicate_llm_skip"}
                    # keep higher-reliability version: update payload fields, preserve event_id
                    if rel > float(r["source_reliability"] or 0):
                        conn.execute(
                            "UPDATE events SET stock_name=?, source=?, source_url=?, source_id=?, source_reliability=?, event_type=?, polarity=?, severity=?, materiality_score=?, title=?, summary=?, facts_json=?, verified=?, raw_ref=?, published_at=?, dedupe_key=?, extraction_method=?, kpi_hints_json=?, llm_meta_json=? WHERE event_id=?",
                            (
                                str(ev.get("stock_name") or ""),
                                src,
                                str(ev.get("source_url") or ""),
                                str(ev.get("source_id") or ""),
                                round(rel, 2),
                                typ,
                                str(ev.get("polarity") or "neutral"),
                                str(ev.get("severity") or "low"),
                                float(ev.get("materiality_score") or compute_materiality(typ, str(ev.get("severity") or "low"), rel)),
                                str(ev.get("title") or "")[:160],
                                str(ev.get("summary") or "")[:600],
                                json.dumps(ev.get("facts") or [], ensure_ascii=False),
                                1 if ev.get("verified") else 0,
                                str(ev.get("raw_ref") or ""),
                                str(ev.get("published_at") or "")[:19],
                                str(ev.get("dedupe_key") or ""),
                                str(ev.get("extraction_method") or "parser"),
                                json.dumps(ev.get("kpi_hints") or [], ensure_ascii=False),
                                json.dumps(ev.get("llm_meta") or {}, ensure_ascii=False),
                                r["event_id"],
                            ),
                        )
                        conn.commit()
                    return {"event_id": r["event_id"], "created": False, "merged": True, "reason": "near_duplicate"}
            conn.execute(
                """
                INSERT INTO events (
                    event_id, ticker, stock_name, event_date, published_at, knowledge_time,
                    source, source_url, source_id, source_reliability, event_type, polarity,
                    severity, materiality_score, title, summary, content_hash, dedupe_key,
                    extraction_method, verified, raw_ref, facts_json, kpi_hints_json,
                    llm_meta_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id, str(ev["ticker"]).upper(), str(ev.get("stock_name") or ""), ed,
                    str(ev.get("published_at") or "")[:19], kt, src, str(ev.get("source_url") or "")[:300],
                    str(ev.get("source_id") or "")[:120], round(rel, 2), typ, str(ev.get("polarity") or "neutral"),
                    str(ev.get("severity") or "low"), float(ev.get("materiality_score") or 0.0),
                    str(ev.get("title") or "")[:160], str(ev.get("summary") or "")[:600], chash,
                    str(ev.get("dedupe_key") or ""), str(ev.get("extraction_method") or "parser"),
                    1 if ev.get("verified") else 0, str(ev.get("raw_ref") or "")[:200],
                    json.dumps(ev.get("facts") or [], ensure_ascii=False),
                    json.dumps(ev.get("kpi_hints") or [], ensure_ascii=False),
                    json.dumps(ev.get("llm_meta") or {}, ensure_ascii=False), kt,
                ),
            )
            conn.commit()
        return {"event_id": event_id, "created": True, "merged": False}

    def has_content_hash(self, content_hash: str) -> bool:
        """Read-only exact-duplicate probe used to pre-skip already extracted snippets."""
        return self.get_event_by_content_hash(content_hash) is not None

    def get_event_by_content_hash(self, content_hash: str) -> dict[str, Any] | None:
        ch = str(content_hash or "")
        if not ch:
            return None
        try:
            with self._connect_ro() as conn:
                row = conn.execute("SELECT * FROM events WHERE content_hash = ? LIMIT 1", (ch,)).fetchone()
            return self._row(row) if row is not None else None
        except Exception:
            return None

    def upsert_many(self, events: list[dict[str, Any]]) -> dict[str, Any]:
        created = merged = errors = 0
        ids: list[str] = []
        errs: list[str] = []
        for ev in events or []:
            try:
                res = self.upsert_event(ev)
                if res.get("created"):
                    created += 1
                    ids.append(str(res.get("event_id") or ""))
                elif res.get("merged"):
                    merged += 1
                    ids.append(str(res.get("event_id") or ""))
                else:
                    errors += 1
                    ids.append("")
                    if res.get("error"):
                        errs.append(str(res["error"]))
            except Exception as exc:
                errors += 1
                ids.append("")
                errs.append(f"{type(exc).__name__}: {exc}")
        return {"created": created, "merged": merged, "errors": errors, "error_details": errs[:10], "event_ids": ids}

    def link_thesis(self, event_id: str, thesis_id: str, *, impact: str = "", kpi_key: str = "", materiality: float = 0.0, linked_by: str = "rule") -> bool:
        if not event_id or not thesis_id:
            return False
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO event_thesis_links (event_id, thesis_id, kpi_key, impact, materiality, linked_at, linked_by) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (event_id, thesis_id, kpi_key, impact, float(materiality), datetime.now().isoformat(timespec="seconds"), linked_by),
            )
            conn.commit()
            return cur.rowcount > 0

    def list_events(
        self,
        *,
        ticker: str | None = None,
        since: str | None = None,
        source: str | None = None,
        min_reliability: float = 0.0,
        verified_only: bool = False,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM events WHERE 1=1"
        params: list[Any] = []
        if ticker:
            sql += " AND ticker = ?"
            params.append(str(ticker).strip().upper())
        if since:
            sql += " AND event_date >= ?"
            params.append(str(since)[:10])
        if source:
            sql += " AND source = ?"
            params.append(str(source))
        if min_reliability:
            sql += " AND source_reliability >= ?"
            params.append(float(min_reliability))
        if verified_only:
            sql += " AND verified = 1"
        sql += " ORDER BY event_date DESC, materiality_score DESC, event_id ASC LIMIT ?"
        params.append(int(limit))
        with self._connect_ro() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row(r) for r in rows]

    def events_for_ticker_since(self, ticker: str, since: str | None = None, *, limit: int = 50) -> list[dict[str, Any]]:
        return self.list_events(ticker=ticker, since=since, limit=limit)

    def list_events_for_thesis(
        self,
        thesis_id: str,
        *,
        ticker: str,
        since: str | None = None,
        limit: int = 100,
        errors_out: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Return ticker events with thesis link metadata (linked events bypass ``since``)."""
        tid = str(thesis_id or "").strip()
        tk = str(ticker or "").strip().upper()
        if not tk:
            return []
        has_links = False
        try:
            with self._connect_ro() as conn:
                has_links = bool(
                    conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='event_thesis_links'"
                    ).fetchone()
                )
        except Exception:
            has_links = False
        if not has_links:
            rows = self.list_events(ticker=tk, since=since, limit=limit)
            for row in rows:
                row["linked"] = False
                row["link"] = None
            return rows
        sql = (
            "SELECT e.*, l.thesis_id AS _link_thesis_id, l.kpi_key AS _link_kpi_key, "
            "l.impact AS _link_impact, l.materiality AS _link_materiality, "
            "l.linked_at AS _link_linked_at, l.linked_by AS _link_linked_by "
            "FROM events e LEFT JOIN event_thesis_links l "
            "ON l.event_id = e.event_id AND l.thesis_id = ? "
            "WHERE (l.thesis_id IS NOT NULL OR e.ticker = ?)"
        )
        params: list[Any] = [tid, tk]
        if since:
            sql += " AND (l.thesis_id IS NOT NULL OR e.event_date >= ?)"
            params.append(str(since)[:10])
        sql += " ORDER BY e.event_date DESC, e.materiality_score DESC, e.event_id ASC LIMIT ?"
        params.append(max(1, int(limit or 100)))
        try:
            with self._connect_ro() as conn:
                rows = conn.execute(sql, params).fetchall()
        except Exception:
            if errors_out is not None:
                errors_out.append("EVENT_JOIN_FALLBACK")
            rows = self.list_events(ticker=tk, since=since, limit=limit)
            for row in rows:
                row["linked"] = False
                row["link"] = None
            return rows
        out: list[dict[str, Any]] = []
        for r in rows:
            d = self._row(r)
            link_tid = d.pop("_link_thesis_id", None)
            kpi_key = d.pop("_link_kpi_key", None)
            impact = d.pop("_link_impact", None)
            link_mat = d.pop("_link_materiality", None)
            linked_at = d.pop("_link_linked_at", None)
            linked_by = d.pop("_link_linked_by", None)
            linked = bool(link_tid)
            d["linked"] = linked
            d["link"] = (
                {
                    "thesis_id": str(link_tid),
                    "kpi_key": str(kpi_key or ""),
                    "impact": str(impact or ""),
                    "materiality": float(link_mat or 0.0),
                    "linked_at": str(linked_at or ""),
                    "linked_by": str(linked_by or ""),
                }
                if linked
                else None
            )
            out.append(d)
        return out

    def to_pit(self, pit_store: Any, ev: dict[str, Any]) -> bool:
        if pit_store is None or not isinstance(ev, dict):
            return False
        try:
            payload = {k: ev.get(k) for k in ("event_type", "polarity", "severity", "materiality_score", "source", "source_reliability", "title", "verified")}
            return bool(pit_store.record_snapshot(str(ev.get("ticker") or "__MARKET__"), f"event:{ev.get('event_type') or 'other'}", payload, valid_time=str(ev.get("event_date") or "")[:10], knowledge_time=str(ev.get("knowledge_time") or "")))
        except Exception:
            return False

    def get_counts(self) -> dict[str, Any]:
        try:
            with self._connect_ro() as conn:
                total = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
                verified = conn.execute("SELECT COUNT(*) FROM events WHERE verified=1").fetchone()[0]
                tickers = conn.execute("SELECT COUNT(DISTINCT ticker) FROM events").fetchone()[0]
        except Exception as exc:
            return {"total": 0, "verified": 0, "tickers": 0, "errors": [f"{type(exc).__name__}: {exc}"]}
        return {"total": int(total), "verified": int(verified), "tickers": int(tickers), "errors": []}

    @staticmethod
    def _row(row: Any) -> dict[str, Any]:
        d = dict(row)
        for src, dst in (("facts_json", "facts"), ("kpi_hints_json", "kpi_hints"), ("llm_meta_json", "llm_meta")):
            try:
                d[dst] = json.loads(d.get(src) or "{}" if dst == "llm_meta" else d.get(src) or "[]")
            except Exception:
                d[dst] = {} if dst == "llm_meta" else []
        d["verified"] = bool(d.get("verified"))
        return d


def persist_events_from_state(state_vals: dict[str, Any], *, db_path: Path | str | None = None, knowledge_time: str | None = None) -> dict[str, Any]:
    """Persist deterministic events from already-fetched scan state (no network)."""
    state = state_vals if isinstance(state_vals, dict) else {}
    kt = str(knowledge_time or datetime.now().isoformat(timespec="seconds"))
    as_of = kt[:10]
    store = EventStore(db_path)
    me = state.get("market_events") if isinstance(state.get("market_events"), dict) else {}
    mp = state.get("market_pulse") if isinstance(state.get("market_pulse"), dict) else {}
    ctx = {
        "discover_alerts": me.get("discover_alerts") or mp.get("discover_alerts"),
        "broker_actions": me.get("broker_actions") or mp.get("broker_actions"),
        "group_insider": me.get("group_insider") or mp.get("group_insider"),
        "upcoming_events_data": state.get("upcoming_events_data") or {},
        "filings_payload": state.get("filings_payload") or {},
    }
    events: list[dict[str, Any]] = []
    snaps_by_t: dict[str, dict[str, Any]] = {}
    for key in ("all_snapshots", "deep_snapshots"):
        for s in state.get(key) or []:
            if isinstance(s, dict) and s.get("ticker"):
                tk = str(s["ticker"]).upper()
                snaps_by_t.setdefault(tk, {}).update(s)
    for tk, snap in snaps_by_t.items():
        events.extend(events_from_bundle(snap, tk, str(snap.get("stock_name") or ""), as_of=as_of, knowledge_time=kt, context=ctx))
    # global alpha events even without snapshots
    for key, src in (("participants_oi", "market_flow"), ("equi_sector_breadth", "market_flow")):
        val = me.get(key) or mp.get(key)
        if isinstance(val, dict) and val:
            try:
                title = f"{key}: " + json.dumps(val, ensure_ascii=False)[:120]
            except Exception:
                title = f"{key} update"
            events.append(normalize_event(ticker="__MARKET__", source=src, event_type="macro", title=title, summary="", event_date=as_of, knowledge_time=kt, verified=False))
    res = store.upsert_many(events)
    res["counts"] = store.get_counts()
    return res
