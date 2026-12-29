"""Finalist-only read-only Trendlyne section readers with TTL caching.

Verified live on INFY (2026-12-23):
  - shareholding      : /equity/share-holding/<id>/<TICKER>/latest/<slug>/                  (24h TTL)
  - monthly_mf        : /equity/monthly-mutual-fund-share-holding/<id>/<TICKER>/latest/<slug>/ (24h TTL)
  - financials        : /fundamentals/financials/<id>/<TICKER>/<slug>/                       (7d TTL)
  - deals             : /equity/bulk-block-deals/<TICKER>/<id>/<slug>/                       (12h TTL; skips intraday flips)
  - buy_sell_zone     : /tools/buy-sell-zone/<id>/<TICKER>/<slug>/                           (24h TTL)
  - research_reports  : /research-reports/stock/<id>/<TICKER>/<slug>/                        (24h TTL)
  - corporate_actions : /equity/corporate-actions/<TICKER>/<id>/<slug>/                      (7d TTL)
  - delivery          : /equity/delivery-analysis/<id>/<TICKER>/<slug>/                      (24h TTL, live-verified 2026-12-28)
  - consensus         : /equity/consensus-estimates/<id>/<TICKER>/<slug>/                    (24h TTL, live-verified 2026-12-28)

Strictly read-only, single temp tab, polite pause, AuthRequiredError fail-fast.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any, Literal

import tools
from tl_tools.core.cache import TTLCache

SectionName = Literal[
    "shareholding",
    "monthly_mf",
    "financials",
    "deals",
    "buy_sell_zone",
    "research_reports",
    "corporate_actions",
    "delivery",
    "consensus",
    "insider_sast",
]

TTL_BY_SECTION: dict[str, int] = {
    "shareholding": 24 * 3600,
    "monthly_mf": 24 * 3600,
    "financials": 7 * 24 * 3600,
    "deals": 12 * 3600,
    "buy_sell_zone": 24 * 3600,
    "research_reports": 24 * 3600,
    "corporate_actions": 7 * 24 * 3600,
    "delivery": 24 * 3600,
    "consensus": 24 * 3600,
    "insider_sast": 24 * 3600,
}

_EQUITY_URL_RE = re.compile(r"/equity/(\d+)/([^/]+)/([^/?#]+)", re.I)


def derive_section_url(equity_url: str, section: SectionName) -> tuple[str, str]:
    """Derive a verified Trendlyne section URL from `/equity/<id>/<TICKER>/<slug>/`."""
    m = _EQUITY_URL_RE.search(equity_url or "")
    if not m:
        raise ValueError(f"Not a valid Trendlyne equity URL: {equity_url!r}")
    stock_id, ticker, slug = m.group(1), m.group(2).upper(), m.group(3)
    base = "https://trendlyne.com"
    if section == "shareholding":
        return ticker, f"{base}/equity/share-holding/{stock_id}/{ticker}/latest/{slug}/"
    if section == "monthly_mf":
        return ticker, f"{base}/equity/monthly-mutual-fund-share-holding/{stock_id}/{ticker}/latest/{slug}/"
    if section == "financials":
        return ticker, f"{base}/fundamentals/financials/{stock_id}/{ticker}/{slug}/"
    if section == "deals":
        return ticker, f"{base}/equity/bulk-block-deals/{ticker}/{stock_id}/{slug}/"
    if section == "buy_sell_zone":
        return ticker, f"{base}/tools/buy-sell-zone/{stock_id}/{ticker}/{slug}/"
    if section == "research_reports":
        return ticker, f"{base}/research-reports/stock/{stock_id}/{ticker}/{slug}/"
    if section == "corporate_actions":
        return ticker, f"{base}/equity/corporate-actions/{ticker}/{stock_id}/{slug}/"
    if section == "delivery":
        return ticker, f"{base}/equity/delivery-analysis/{stock_id}/{ticker}/{slug}/"
    if section == "consensus":
        return ticker, f"{base}/equity/consensus-estimates/{stock_id}/{ticker}/{slug}/"
    if section == "insider_sast":
        return ticker, f"{base}/equity/insider-trading-sast/all/{ticker}/{stock_id}/{slug}/"
    raise ValueError(f"Unsupported section: {section!r}")


def _clean_lines(body_text: str) -> list[str]:
    return [re.sub(r"\s+", " ", ln).strip() for ln in (body_text or "").splitlines() if ln.strip()]


_HOLDING_CHANGE_RE = re.compile(
    r"(?P<who>Promoters?|FII(?:/Fpi)?s?|FPIs?|Mutual\s+Funds?|MFs?|DIIs?)\s+have\s+"
    r"(?P<dir>increased|decreased)\s+holdings\s+from\s+"
    r"(?P<from>\d+(?:\.\d+)?)\s*%\s+to\s+(?P<to>\d+(?:\.\d+)?)\s*%",
    re.I,
)


def _holder_group(who: str) -> str:
    low = who.lower()
    if "promoter" in low:
        return "promoter"
    if "fii" in low or "fpi" in low:
        return "fii"
    if "mutual" in low or low in ("mf", "mfs"):
        return "mf"
    if "dii" in low:
        return "dii"
    return low


def parse_shareholding_text(body_text: str, *, max_chars: int = 1200) -> dict[str, Any]:
    """Extract compact promoter/FII/MF/institutional summary, QoQ change statements and deltas."""
    lines = _clean_lines(body_text)
    snapshot_pcts: dict[str, float] = {}
    qoq_change_pct: dict[str, float] = {}
    changes: list[str] = []
    for ln in lines:
        low = ln.lower()
        for key, label in (("promoter", "promoter"), ("fii", "fii"), ("dii", "dii"), ("public", "public"), ("mutual fund", "mf")):
            m = re.match(rf"^{key}\s*:\s*(\d+(?:\.\d+)?)\s*%?$", low)
            if m and label not in snapshot_pcts:
                snapshot_pcts[label] = float(m.group(1))
        m_chg = _HOLDING_CHANGE_RE.search(ln)
        if m_chg:
            grp = _holder_group(m_chg.group("who"))
            delta = round(float(m_chg.group("to")) - float(m_chg.group("from")), 2)
            # Explicit direction phrase is authoritative even if rounded delta is 0.0.
            if m_chg.group("dir").lower() == "decreased" and delta > 0:
                delta = -delta
            elif m_chg.group("dir").lower() == "increased" and delta < 0:
                delta = -delta
            qoq_change_pct.setdefault(grp, delta)
        if (
            len(changes) < 6
            and "shareholding pattern -" not in low
            and ("have increased holdings" in low or "have decreased holdings" in low or "investors decreased" in low or "investors increased" in low or "pledge" in low)
            and 25 <= len(ln) <= 160
            and ln not in changes
        ):
            changes.append(ln)

    out = {
        "section": "shareholding",
        "status": "ok" if (snapshot_pcts or changes) else "empty",
        "latest_pct": snapshot_pcts,
        "qoq_change_pct": qoq_change_pct,
        "changes": changes,
        "summary": " | ".join(changes[:4]) if changes else str(snapshot_pcts),
    }
    if len(json.dumps(out, ensure_ascii=False)) > max_chars:
        out["changes"] = out["changes"][:3]
        out["summary"] = " | ".join(out["changes"])[:350]
    out["char_count"] = len(json.dumps(out, ensure_ascii=False))
    return out


def shareholding_to_metrics(sec_data: dict[str, Any] | None) -> dict[str, float]:
    """Flatten parsed shareholding percentage levels and QoQ deltas for risk rules/Critic."""
    data = sec_data if isinstance(sec_data, dict) else {}
    out: dict[str, float] = {}
    latest = data.get("latest_pct") if isinstance(data.get("latest_pct"), dict) else {}
    for src, dst in (
        ("promoter", "promoter_pct"),
        ("fii", "fii_pct"),
        ("mf", "mf_pct"),
        ("dii", "dii_pct"),
        ("public", "public_pct"),
    ):
        raw = latest.get(src)
        if raw is None or isinstance(raw, bool):
            continue
        try:
            out[dst] = float(raw)
        except (TypeError, ValueError):
            continue
    qoq = data.get("qoq_change_pct") if isinstance(data.get("qoq_change_pct"), dict) else {}
    for src, dst in (
        ("promoter", "promoter_qoq_change"),
        ("fii", "fii_qoq_change"),
        ("mf", "mf_qoq_change"),
        ("dii", "dii_qoq_change"),
    ):
        raw = qoq.get(src)
        if raw is None or isinstance(raw, bool):
            continue
        try:
            out[dst] = float(raw)
        except (TypeError, ValueError):
            continue
    for key in ("promoter_pledge_pct", "promoter_pledge_qoq_change"):
        raw = data.get(key)
        if raw is None or isinstance(raw, bool):
            continue
        try:
            out[key] = float(raw)
        except (TypeError, ValueError):
            continue
    return out


def _apply_financial_line_metrics(ln: str, metrics: dict[str, float]) -> None:
    """Parse one financial highlight line into YoY growth + absolute Rs Cr levels (incl. losses)."""
    low = (ln or "").lower()
    m_pct = re.search(r"growth\s+of\s+([+-]?\d+(?:\.\d+)?)\s*%\s*yoy", low)
    if m_pct:
        val = float(m_pct.group(1))
        if math.isfinite(val):
            for cond, key in (
                ("quarterly revenue", "revenue_yoy_pct"),
                ("quarterly net profit", "pat_yoy_pct"),
                ("annual revenue", "annual_revenue_yoy_pct"),
                ("annual net profit", "annual_pat_yoy_pct"),
            ):
                if cond in low and key not in metrics:
                    metrics[key] = val
                    break
    m_abs = re.search(r"is\s+(?:rs\.?\s*)?(\(?[+-]?\s*[\d,]+(?:\.\d+)?\)?)\s*cr", low)
    if m_abs:
        raw_amt = m_abs.group(1).replace(",", "").replace(" ", "")
        neg = raw_amt.startswith("(") and raw_amt.endswith(")")
        try:
            amt = float(raw_amt.strip("()+-") or "0")
            if neg or raw_amt.startswith("-"):
                amt = -abs(amt)
            if not math.isfinite(amt):
                return
        except ValueError:
            return
        for cond, key in (
            ("quarterly revenue", "quarterly_revenue_cr"),
            ("quarterly net profit", "quarterly_pat_cr"),
            ("annual revenue", "annual_revenue_cr"),
            ("annual net profit", "annual_pat_cr"),
        ):
            if cond in low and key not in metrics:
                metrics[key] = amt
                break


def parse_financials_text(body_text: str, *, max_chars: int = 1200) -> dict[str, Any]:
    """Extract YoY quarterly/annual revenue & profit sentences + numeric YoY/level metrics."""
    lines = _clean_lines(body_text)
    highlights: list[str] = []
    metrics: dict[str, float] = {}
    for ln in lines:
        low = ln.lower()
        has_metric_line = ("quarterly revenue" in low or "quarterly net profit" in low or "annual revenue" in low or "annual net profit" in low)
        if has_metric_line and (("growth of" in low) or ("is rs" in low and "cr" in low) or ("is rs." in low and "cr" in low)) and len(ln) <= 180:
            if ln not in highlights:
                highlights.append(ln)
            _apply_financial_line_metrics(ln, metrics)
        if len(highlights) >= 6:
            break

    out = {
        "section": "financials",
        "status": "ok" if highlights else "empty",
        "metrics": metrics,
        "highlights": highlights,
        "summary": " | ".join(highlights[:4]) if highlights else "No YoY highlight lines detected",
    }
    while len(json.dumps(out, ensure_ascii=False)) > max_chars and out["highlights"]:
        out["highlights"].pop()
        out["summary"] = " | ".join(out["highlights"])[:350]
    out["char_count"] = len(json.dumps(out, ensure_ascii=False))
    return out


def financials_to_metrics(sec_data: dict[str, Any] | None) -> dict[str, float]:
    """Return numeric YoY/level financial metrics, backfilling old cache payloads from highlights."""
    if not isinstance(sec_data, dict):
        return {}
    raw_metrics = sec_data.get("metrics")
    metrics: dict[str, float] = {}
    if isinstance(raw_metrics, dict) and raw_metrics:
        for k, v in raw_metrics.items():
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                continue
            fv = float(v)
            if math.isfinite(fv):
                metrics[str(k)] = fv
    lines = [str(x) for x in (sec_data.get("highlights") or []) if str(x).strip()]
    if not lines and sec_data.get("summary"):
        lines = [s.strip() for s in str(sec_data["summary"]).split("|") if s.strip()]
    for ln in lines:
        _apply_financial_line_metrics(ln, metrics)
    return metrics


def parse_bulk_deals_rows(table_rows: list[list[str]], *, max_items: int = 5, max_chars: int = 1200) -> dict[str, Any]:
    """Filter non-intraday bulk/block deals (`CLIENT | TYPE | ACTION | DATE | PRICE | QTY | INTRADAY | EXCH`)."""
    deals: list[dict[str, str]] = []
    for row in table_rows or []:
        if len(row) < 7:
            continue
        client, deal_type, action, dt, price, qty, intraday = (str(c or "").strip() for c in row[:7])
        exch = str(row[7]).strip() if len(row) > 7 else ""
        if not client or client.upper() == "CLIENT NAME":
            continue
        if intraday.lower() == "yes":
            continue
        deals.append({
            "client": client[:50],
            "type": deal_type,
            "action": action,
            "date": dt,
            "price": price,
            "qty": qty,
            "exchange": exch,
        })
        if len(deals) >= max_items:
            break

    summary = " | ".join(f"{d['date']} {d['action']} {d['qty']}@{d['price']} ({d['client']})" for d in deals[:3])
    out = {
        "section": "deals",
        "status": "ok" if deals else "empty",
        "deals": deals,
        "summary": summary or "No non-intraday bulk/block deals found",
    }
    while len(json.dumps(out, ensure_ascii=False)) > max_chars and out["deals"]:
        out["deals"].pop()
    out["char_count"] = len(json.dumps(out, ensure_ascii=False))
    return out


def parse_buy_sell_zone_text(body_text: str, *, max_chars: int = 1000) -> dict[str, Any]:
    """Extract current PE vs 5Y average PE, forward PE, and valuation verdict."""
    lines = _clean_lines(body_text)
    verdict = ""
    current_pe: float | None = None
    avg_5y_pe: float | None = None
    forward_pe: float | None = None

    for ln in lines:
        low = ln.lower()
        if not verdict and ("undervalued" in low or "overvalued" in low or "fairly valued" in low) and len(ln) <= 140:
            if not low.startswith("analyze "):
                verdict = ln
        if "current pe is" in low and "5 year pe average" in low:
            m_cur = re.search(r"current\s+pe\s+is\s+(\d+(?:\.\d+)?)", low)
            m_avg = re.search(r"5\s*year\s+pe\s+average\s+is\s+(\d+(?:\.\d+)?)", low)
            m_fwd = re.search(r"forward\s+pe[^0-9]{0,35}(\d+(?:\.\d+)?)", low)
            if m_cur:
                current_pe = float(m_cur.group(1))
            if m_avg:
                avg_5y_pe = float(m_avg.group(1))
            if m_fwd:
                forward_pe = float(m_fwd.group(1))

    discount_pct: float | None = None
    if current_pe is not None and avg_5y_pe and avg_5y_pe > 0:
        discount_pct = round(((current_pe - avg_5y_pe) / avg_5y_pe) * 100.0, 1)

    out = {
        "section": "buy_sell_zone",
        "status": "ok" if (verdict or current_pe is not None) else "empty",
        "verdict": verdict,
        "current_pe": current_pe,
        "avg_5y_pe": avg_5y_pe,
        "forward_pe": forward_pe,
        "pe_vs_5y_avg_pct": discount_pct,
        "summary": verdict or f"PE {current_pe} vs 5Y avg {avg_5y_pe} ({discount_pct}%)",
    }
    out["char_count"] = len(json.dumps(out, ensure_ascii=False))
    if out["char_count"] > max_chars:
        out["verdict"] = out["verdict"][:120]
        out["summary"] = out["summary"][:120]
        out["char_count"] = len(json.dumps(out, ensure_ascii=False))
    return out


def parse_research_reports_data(
    body_text: str,
    table_rows: list[list[str]],
    *,
    max_items: int = 5,
    max_chars: int = 1200,
) -> dict[str, Any]:
    """Extract consensus target price/upside and recent broker calls from Research Reports."""
    lines = _clean_lines(body_text)
    consensus_line = ""
    for ln in lines:
        if "average share price target of" in ln.lower() and len(ln) <= 220:
            consensus_line = ln
            break

    reports: list[dict[str, str]] = []
    reco_counts: dict[str, int] = {}
    for row in table_rows or []:
        if len(row) < 9:
            continue
        dt = str(row[1] or "").strip()
        broker = str(row[3] or "").strip()[:45]
        target = str(row[5] or "").strip()
        upside = str(row[7] or "").strip()
        reco = str(row[8] or "").strip()
        if not dt or not broker:
            continue
        r_low = reco.lower()
        if r_low:
            reco_counts[r_low] = reco_counts.get(r_low, 0) + 1
        reports.append({"date": dt, "broker": broker, "target": target, "upside_pct": upside, "reco": reco})
        if len(reports) >= max_items:
            break

    summary = consensus_line or " | ".join(
        f"{r['broker']} {r['reco']} target {r['target']} ({r['upside_pct']}%)" for r in reports[:3]
    )
    out: dict[str, Any] = {
        "section": "research_reports",
        "status": "ok" if (consensus_line or reports) else "empty",
        "consensus_summary": consensus_line,
        "reco_counts": reco_counts,
        "reports": reports,
        "summary": summary[:320] if summary else "No broker reports found",
    }
    while len(json.dumps(out, ensure_ascii=False)) > max_chars and out["reports"]:
        out["reports"].pop()
    out["char_count"] = len(json.dumps(out, ensure_ascii=False))
    return out


def parse_monthly_mf_data(
    body_text: str,
    table_rows: list[list[str]],
    *,
    max_items: int = 5,
    max_chars: int = 1200,
) -> dict[str, Any]:
    """Extract Monthly MF net flow summary & flag arbitrage-only buyers (avoids false conviction)."""
    lines = _clean_lines(body_text)
    flow_line = ""
    top_buyer_line = ""
    top_seller_line = ""
    for ln in lines:
        low = ln.lower()
        if not flow_line and "mfs bought and" in low and "mfs sold" in low:
            flow_line = ln[:180]
        elif not top_buyer_line and "was the highest buyer of" in low:
            top_buyer_line = ln[:160]
        elif not top_seller_line and "was the highest seller of" in low:
            top_seller_line = ln[:160]

    non_arb_buyers: list[dict[str, str]] = []
    arb_count = 0
    for row in table_rows or []:
        if len(row) < 6:
            continue
        fund = str(row[0] or "").strip()
        if not fund:
            continue
        if "arbitrage" in fund.lower():
            arb_count += 1
            continue
        non_arb_buyers.append({
            "fund": fund[:45],
            "chg_shares": str(row[4] or "").strip(),
            "chg_pct": str(row[5] or "").strip(),
        })
        if len(non_arb_buyers) >= max_items:
            break

    buyers_count: int | None = None
    sellers_count: int | None = None
    flow_direction_note = ""
    if flow_line:
        m_bs = re.search(r"(\d+)\s+mfs?\s+bought\s+and\s+(\d+)\s+mfs?\s+sold", flow_line.lower())
        if m_bs:
            buyers_count = int(m_bs.group(1))
            sellers_count = int(m_bs.group(2))
            if "net change of -" not in flow_line.lower() and "net change of +" not in flow_line.lower():
                flow_direction_note = "Sign omitted in Trendlyne text; verify buy/sell direction before relying on net share change."

    top_buyer_is_arb = "arbitrage" in top_buyer_line.lower()
    note = "Top buyer is an arbitrage fund (non-directional)." if top_buyer_is_arb else ""
    out: dict[str, Any] = {
        "section": "monthly_mf",
        "status": "ok" if (flow_line or non_arb_buyers or arb_count) else "empty",
        "flow_summary": flow_line,
        "buyers_count": buyers_count,
        "sellers_count": sellers_count,
        "flow_direction_note": flow_direction_note,
        "top_buyer_is_arbitrage": top_buyer_is_arb,
        "arbitrage_funds_in_top_rows": arb_count,
        "non_arb_buyers": non_arb_buyers,
        "top_seller": top_seller_line,
        "summary": " | ".join(p for p in (flow_line, flow_direction_note, note, top_seller_line) if p)[:360],
    }
    while len(json.dumps(out, ensure_ascii=False)) > max_chars and out["non_arb_buyers"]:
        out["non_arb_buyers"].pop()
    out["char_count"] = len(json.dumps(out, ensure_ascii=False))
    return out


def parse_corporate_actions_text(body_text: str, *, max_chars: int = 1000) -> dict[str, Any]:
    """Extract dividend, bonus, split, and buyback highlights from Corporate Actions."""
    lines = _clean_lines(body_text)
    highlights: list[str] = []
    for ln in lines:
        low = ln.lower()
        if (
            any(k in low for k in ("has declared", "has given", "last bonus", "last split", "last dividend", "forthcoming", "buyback"))
            and "check all corporate actions" not in low
            and not low.startswith("see all ")
            and 20 <= len(ln) <= 180
            and ln not in highlights
        ):
            highlights.append(ln)
        if len(highlights) >= 5:
            break

    out: dict[str, Any] = {
        "section": "corporate_actions",
        "status": "ok" if highlights else "empty",
        "highlights": highlights,
        "summary": " | ".join(highlights[:3])[:320] if highlights else "No corporate action highlights found",
    }
    while len(json.dumps(out, ensure_ascii=False)) > max_chars and out["highlights"]:
        out["highlights"].pop()
        out["summary"] = " | ".join(out["highlights"][:3])[:320]
    out["char_count"] = len(json.dumps(out, ensure_ascii=False))
    return out


def parse_delivery_analysis_rows(table_rows: list[list[str]], *, max_chars: int = 900) -> dict[str, Any]:
    """Parse Trendlyne NSE+BSE delivery analysis rows (verified live on BHARTIARTL 2026-12-28).

    Expected columns: [Date, TradedVol('000), DelivVol('000), Deliv%, PriceChg%, Insight, RollWkVol, RollWkDeliv%, Close]
    """
    parsed: list[dict[str, Any]] = []
    for row in table_rows or []:
        if len(row) < 5:
            continue
        dt = str(row[0] or "").strip()
        if not dt or dt.lower() == "date":
            continue
        m_del = re.search(r"(\d+(?:\.\d+)?)\s*%?", str(row[3] or ""))
        m_pchg = re.search(r"([+-]?\d+(?:\.\d+)?)\s*%?", str(row[4] or ""))
        if not m_del:
            continue
        insight = str(row[5] or "").strip() if len(row) > 5 else ""
        m_wk = re.search(r"(\d+(?:\.\d+)?)\s*%?", str(row[7] or "")) if len(row) > 7 else None
        parsed.append({
            "date": dt,
            "delivery_pct": float(m_del.group(1)),
            "price_chg_pct": float(m_pchg.group(1)) if m_pchg else None,
            "insight": "" if insight == "-" else insight[:60],
            "week_avg_delivery_pct": float(m_wk.group(1)) if m_wk else None,
        })
        if len(parsed) >= 5:
            break

    if not parsed:
        return {"section": "delivery", "status": "empty", "rows": [], "summary": "No delivery data found"}

    latest = parsed[0]
    avg_5d = round(sum(r["delivery_pct"] for r in parsed) / len(parsed), 1)
    ref_pct = latest.get("week_avg_delivery_pct")
    if ref_pct is None and len(parsed) > 1:
        ref_pct = round(sum(r["delivery_pct"] for r in parsed[1:]) / len(parsed[1:]), 1)
    if ref_pct is None:
        ref_pct = avg_5d
    delivery_chg_pp = round(latest["delivery_pct"] - ref_pct, 2) if ref_pct is not None else None
    rising = bool(delivery_chg_pp is not None and delivery_chg_pp >= 2.0)
    up_day = bool(latest.get("price_chg_pct") is not None and latest["price_chg_pct"] > 0)
    bits = [f"{latest['date']} Deliv {latest['delivery_pct']:.1f}%"]
    if latest.get("week_avg_delivery_pct") is not None:
        bits.append(f"WkAvg {latest['week_avg_delivery_pct']:.1f}%")
    bits.append(f"5dAvg {avg_5d:.1f}%")
    if latest.get("insight"):
        bits.append(latest["insight"])
    out: dict[str, Any] = {
        "section": "delivery",
        "status": "ok",
        "latest_delivery_pct": latest["delivery_pct"],
        "week_avg_delivery_pct": latest.get("week_avg_delivery_pct"),
        "avg_5d_delivery_pct": avg_5d,
        "delivery_chg_pp": delivery_chg_pp,
        "rising": rising,
        "up_day": up_day,
        "latest_insight": latest.get("insight", ""),
        "rows": parsed[:3],
        "summary": " | ".join(bits)[:240],
    }
    out["char_count"] = len(json.dumps(out, ensure_ascii=False))
    return out


_FORECASTER_METRIC_MAP: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("revenue_cr", re.compile(r"\brevenue\b", re.I)),
    ("cash_eps", re.compile(r"\bcash\s+eps\b", re.I)),
    ("eps", re.compile(r"\beps\b", re.I)),
    ("pat_cr", re.compile(r"\b(?:net\s+income|net\s+profit)\b", re.I)),
    ("ebitda_cr", re.compile(r"\bebitda\b", re.I)),
    ("ebit_cr", re.compile(r"\bebit\b", re.I)),
    ("fcf_cr", re.compile(r"\bfree\s+cash\s+flow\b", re.I)),
    ("capex_cr", re.compile(r"\bcapital\s+expenditure\b", re.I)),
    ("dps", re.compile(r"\bdividend\s+per\s+share\b", re.I)),
)


def parse_forecaster_tables(tables: list[dict[str, Any]] | None) -> dict[str, Any]:
    """Parse Trendlyne Forecaster FY26/FY27/FY28E tables (verified live on PGHL 2026-12-30).

    Each input entry is ``{"heading": str, "rows": list[list[str]]}``.
    Returns ``{"series": {metric: {FY26: {avg, high, low, analysts, dispersion_pct}}}, "summary_metrics": {...}}``.
    """
    def _fc_float(raw: Any) -> float | None:
        s = str(raw or "").replace(",", "").replace("₹", "").replace("%", "").strip()
        if not s or s in ("-", "--", "N/A", "NA"):
            return None
        try:
            v = float(s)
        except ValueError:
            return None
        return v if (v == v and abs(v) != float("inf")) else None

    series: dict[str, dict[str, dict[str, Any]]] = {}
    for tbl in tables or []:
        if not isinstance(tbl, dict):
            continue
        heading = str(tbl.get("heading") or "").strip()
        rows = tbl.get("rows") or []
        if not heading or not rows:
            continue
        metric_key = None
        for mk, pat in _FORECASTER_METRIC_MAP:
            if pat.search(heading):
                metric_key = mk
                break
        if not metric_key or metric_key in series:
            continue
        header = [str(c or "").strip() for c in rows[0]]
        fy_cols: list[tuple[int, str]] = []
        for idx, cell in enumerate(header):
            m_fy = re.search(r"\b(FY\s*\d{2,4})\b", cell, re.I)
            if m_fy:
                fy_cols.append((idx, re.sub(r"\s+", "", m_fy.group(1).upper())))
        if not fy_cols:
            continue
        parsed_by_fy: dict[str, dict[str, Any]] = {fy: {} for _, fy in fy_cols}
        for r in rows[1:]:
            if not r:
                continue
            label = str(r[0] or "").strip().lower()
            field = None
            if "avg" in label:
                field = "avg"
            elif "high" in label:
                field = "high"
            elif "low" in label:
                field = "low"
            elif "analyst" in label:
                field = "analysts"
            if not field:
                continue
            for col_idx, fy in fy_cols:
                if col_idx >= len(r):
                    continue
                val = _fc_float(r[col_idx])
                if val is not None:
                    parsed_by_fy[fy][field] = int(val) if field == "analysts" else round(val, 2)
        clean_fy: dict[str, dict[str, Any]] = {}
        for fy, d in parsed_by_fy.items():
            if not d:
                continue
            avg, hi, lo = d.get("avg"), d.get("high"), d.get("low")
            if avg is not None and avg != 0 and hi is not None and lo is not None and hi >= lo:
                d["dispersion_pct"] = round(((hi - lo) / abs(avg)) * 100.0, 1)
            clean_fy[fy] = d
        if clean_fy:
            series[metric_key] = clean_fy

    summary_metrics: dict[str, Any] = {}
    eps_map = series.get("eps") or {}
    eps_fys = sorted(eps_map.keys())
    if eps_fys:
        if len(eps_fys) >= 1 and eps_map[eps_fys[0]].get("avg") is not None:
            summary_metrics["fy1_label"] = eps_fys[0]
            summary_metrics["fy1_eps"] = eps_map[eps_fys[0]]["avg"]
        if len(eps_fys) >= 2 and eps_map[eps_fys[1]].get("avg") is not None:
            summary_metrics["fy2_label"] = eps_fys[1]
            summary_metrics["fy2_eps"] = eps_map[eps_fys[1]]["avg"]
            if eps_map[eps_fys[1]].get("dispersion_pct") is not None:
                summary_metrics["eps_dispersion_pct"] = eps_map[eps_fys[1]]["dispersion_pct"]
        if len(eps_fys) >= 3 and eps_map[eps_fys[2]].get("avg") is not None:
            summary_metrics["fy3_label"] = eps_fys[2]
            summary_metrics["fy3_eps"] = eps_map[eps_fys[2]]["avg"]
        # Compute forward EPS CAGR across widest positive span
        pos_eps = [(fy, eps_map[fy]["avg"]) for fy in eps_fys if (eps_map[fy].get("avg") or 0) > 0]
        if len(pos_eps) >= 2:
            span = len(pos_eps) - 1
            cagr = ((pos_eps[-1][1] / pos_eps[0][1]) ** (1.0 / span) - 1.0) * 100.0
            summary_metrics["eps_fwd_cagr_pct"] = round(cagr, 1)

    target_fy = summary_metrics.get("fy2_label")
    for mk, out_k in (
        ("revenue_cr", "fy2_revenue_cr"),
        ("pat_cr", "fy2_pat_cr"),
        ("ebitda_cr", "fy2_ebitda_cr"),
        ("fcf_cr", "fy2_fcf_cr"),
        ("capex_cr", "fy2_capex_cr"),
    ):
        m_data = series.get(mk) or {}
        if not m_data:
            continue
        pick_fy = target_fy if (target_fy and target_fy in m_data) else sorted(m_data.keys())[0]
        if m_data[pick_fy].get("avg") is not None:
            summary_metrics[out_k] = m_data[pick_fy]["avg"]

    return {"series": series, "summary_metrics": summary_metrics}


def parse_consensus_estimates_text(
    body_text: str,
    *,
    tables: list[dict[str, Any]] | None = None,
    max_chars: int = 900,
) -> dict[str, Any]:
    """Parse Trendlyne Forecaster consensus target, rating & FY26-FY28E tables."""
    txt = re.sub(r"\s+", " ", body_text or "").strip()
    if re.search(r"subscribe to view|upgrade to pro|unlock this feature", txt, re.I):
        return {"section": "consensus", "status": "unavailable", "summary": "Consensus page paywalled"}

    metrics: dict[str, Any] = {}
    m_tgt = re.search(r"share price target of\s+Rs\.?\s*([\d,]+(?:\.\d+)?)", txt, re.I)
    if m_tgt:
        metrics["target_price"] = float(m_tgt.group(1).replace(",", ""))
    m_up = re.search(r"(upside|downside)\s+of\s+([+-]?\d+(?:\.\d+)?)\s*%", txt, re.I)
    if m_up:
        val = float(m_up.group(2))
        metrics["upside_pct"] = val if m_up.group(1).lower() == "upside" else -abs(val)
    m_rng = re.search(r"LOW ESTIMATE\s+([\d,]+(?:\.\d+)?)\s+HIGH ESTIMATE\s+([\d,]+(?:\.\d+)?)", txt, re.I)
    if m_rng:
        metrics["target_low"] = float(m_rng.group(1).replace(",", ""))
        metrics["target_high"] = float(m_rng.group(2).replace(",", ""))
    m_rev = re.search(r"revenue growth forecast of\s+([+-]?\d+(?:\.\d+)?)\s*%", txt, re.I)
    if m_rev:
        metrics["rev_growth_est_pct"] = float(m_rev.group(1))
    m_pat = re.search(r"profit growth estimate of\s+([+-]?\d+(?:\.\d+)?)\s*%", txt, re.I)
    if m_pat:
        metrics["pat_growth_est_pct"] = float(m_pat.group(1))
    m_cons = re.search(r"consensus recommendation from\s+(\d+)\s+analysts.*?is\s+(STRONG BUY|BUY|HOLD|SELL|STRONG SELL)", txt, re.I)
    if m_cons:
        metrics["analyst_count"] = int(m_cons.group(1))
        metrics["rating"] = m_cons.group(2).upper()
    m_miss = re.search(r"EPS was lower than average estimate\s+(\d+)\s+times\s+in\s+past\s+(\d+)\s+years", txt, re.I)
    if m_miss:
        metrics["eps_misses"] = f"{m_miss.group(1)}/{m_miss.group(2)}y"

    fwd = parse_forecaster_tables(tables) if tables else {"series": {}, "summary_metrics": {}}
    if fwd["summary_metrics"]:
        metrics.update(fwd["summary_metrics"])

    if not metrics:
        return {"section": "consensus", "status": "empty", "metrics": {}, "summary": "No consensus estimates found"}

    bits: list[str] = []
    if "rating" in metrics:
        bits.append(f"{metrics['rating']} ({metrics.get('analyst_count', '?')} analysts)")
    if "target_price" in metrics:
        up_s = f" ({metrics['upside_pct']:+.1f}%)" if "upside_pct" in metrics else ""
        bits.append(f"Tgt ₹{metrics['target_price']:.0f}{up_s}")
    if "fy2_eps" in metrics:
        bits.append(f"{metrics.get('fy2_label', 'FY2')} EPS ₹{metrics['fy2_eps']}")
    if "fy2_fcf_cr" in metrics:
        bits.append(f"FCF ₹{metrics['fy2_fcf_cr']:.0f}Cr")
    if "rev_growth_est_pct" in metrics:
        bits.append(f"RevEst {metrics['rev_growth_est_pct']:+.1f}%")
    if "pat_growth_est_pct" in metrics:
        bits.append(f"PATEst {metrics['pat_growth_est_pct']:+.1f}%")
    if "eps_misses" in metrics:
        bits.append(f"EPS miss {metrics['eps_misses']}")

    out: dict[str, Any] = {
        "section": "consensus",
        "status": "ok",
        "metrics": metrics,
        "summary": " | ".join(bits)[:240],
    }
    if fwd["series"]:
        out["forward_estimates"] = fwd["series"]
    out["char_count"] = len(json.dumps(out, ensure_ascii=False))
    return out


def parse_insider_sast_rows(
    table_rows: list[list[str]],
    *,
    max_items: int = 6,
    signal_max_age_days: int = 180,
    today: Any = None,
) -> dict[str, Any]:
    """Parse Trendlyne Insider Trading & SAST disclosures (verified live on BHARTIARTL 2026-12-28).

    Columns: [CLIENT, CATEGORY, ACTION, REPORTED, QTY, POST_HOLD, TRADED%, AVG_PX, VALUE, PERIOD, REG, SEC_TYPE, MODE]
    """
    from datetime import date, datetime

    if isinstance(today, datetime):
        today_d = today.date()
    elif isinstance(today, date):
        today_d = today
    else:
        today_d = date.today()
    items: list[dict[str, Any]] = []
    promoter_buys = 0
    promoter_sells = 0
    for row in table_rows or []:
        if len(row) < 10:
            continue
        client = str(row[0] or "").strip()
        if not client or client.upper() == "CLIENT NAME":
            continue
        category = str(row[1] or "").strip()
        action = str(row[2] or "").strip()
        reported = str(row[3] or "").strip()
        traded_pct = str(row[6] or "").strip() if len(row) > 6 else ""
        avg_px = str(row[7] or "").strip() if len(row) > 7 else ""
        val_raw = str(row[8] or "").strip() if len(row) > 8 else ""
        reg = str(row[10] or "").strip() if len(row) > 10 else ""
        mode = str(row[12] or "").strip() if len(row) > 12 else ""

        is_recent = False
        for fmt in ("%d %b %Y", "%d-%b-%Y", "%Y-%m-%d"):
            try:
                rep_d = datetime.strptime(reported[:11].strip(), fmt).date()
                age_days = (today_d - rep_d).days
                is_recent = 0 <= age_days <= signal_max_age_days
                break
            except (ValueError, TypeError):
                continue

        is_prom = "promoter" in category.lower()
        is_mkt = "market" in mode.lower()
        is_buy = any(w in action.lower() for w in ("acquis", "buy", "purchase"))
        is_sell = any(w in action.lower() for w in ("dispos", "sell", "sale"))
        if is_recent and is_prom and is_mkt and is_buy:
            promoter_buys += 1
        elif is_recent and is_prom and is_sell:
            promoter_sells += 1

        items.append({
            "client": client[:45],
            "category": category[:24],
            "action": action[:20],
            "reported": reported,
            "traded_pct": traded_pct,
            "avg_px": avg_px,
            "value": val_raw,
            "reg": reg[:24],
            "mode": mode[:24],
        })
        if len(items) >= max_items:
            break

    if not items:
        return {"section": "insider_sast", "status": "empty", "items": [], "signal": "NONE", "summary": "No recent insider/SAST disclosures"}

    signal = "PROMOTER_OPEN_MKT_BUY" if promoter_buys > 0 else ("PROMOTER_DISPOSAL" if promoter_sells > 0 else "NEUTRAL")
    summary_bits = [f"{it['reported']} {it['category']} {it['action']} ({it['mode'] or it['reg']})" for it in items[:3]]
    out: dict[str, Any] = {
        "section": "insider_sast",
        "status": "ok",
        "signal": signal,
        "promoter_open_mkt_buys": promoter_buys,
        "promoter_disposals": promoter_sells,
        "items": items,
        "summary": (f"[{signal}] " if signal != "NEUTRAL" else "") + " | ".join(summary_bits)[:220],
    }
    out["char_count"] = len(json.dumps(out, ensure_ascii=False))
    return out


def fetch_stock_section(
    equity_url: str,
    section: SectionName,
    *,
    cache: TTLCache | None = None,
) -> dict[str, Any]:
    """Read one finalist Trendlyne section via CDP with TTL caching (0 LLM tokens)."""
    ticker, target_url = derive_section_url(equity_url, section)
    c_key = f"stock_section:{ticker}:{section}"
    if cache is not None:
        cached = cache.get(c_key)
        if isinstance(cached, dict):
            out = dict(cached)
            out["cache_hit"] = True
            return out

    with tools.open_trendlyne_page() as page:
        tools.fetch_page_checked(
            page,
            target_url,
            timeout_ms=30000,
            pause_range=(1.8, 2.6),
        )

        if section == "shareholding":
            data = parse_shareholding_text(page.inner_text("body") or "")
        elif section == "monthly_mf":
            rows = page.evaluate("""() => {
                return [...document.querySelectorAll('table tbody tr')]
                    .slice(0, 25)
                    .map(tr => [...tr.querySelectorAll('td')].map(td => (td.innerText || '').trim().replace(/\\s+/g, ' ')));
            }""")
            data = parse_monthly_mf_data(page.inner_text("body") or "", rows or [])
        elif section == "financials":
            data = parse_financials_text(page.inner_text("body") or "")
        elif section == "deals":
            rows = page.evaluate("""() => {
                return [...document.querySelectorAll('table tbody tr')]
                    .slice(0, 30)
                    .map(tr => [...tr.querySelectorAll('td')].map(td => (td.innerText || '').trim().replace(/\\s+/g, ' ')));
            }""")
            data = parse_bulk_deals_rows(rows or [])
        elif section == "research_reports":
            rows = page.evaluate("""() => {
                return [...document.querySelectorAll('table tbody tr')]
                    .slice(0, 20)
                    .map(tr => [...tr.querySelectorAll('td')].map(td => (td.innerText || '').trim().replace(/\\s+/g, ' ')));
            }""")
            data = parse_research_reports_data(page.inner_text("body") or "", rows or [])
        elif section == "corporate_actions":
            data = parse_corporate_actions_text(page.inner_text("body") or "")
        elif section == "delivery":
            rows = page.evaluate("""() => {
                return [...document.querySelectorAll('table tbody tr')]
                    .slice(0, 15)
                    .map(tr => [...tr.querySelectorAll('td')].map(td => (td.innerText || '').trim().replace(/\\s+/g, ' ')));
            }""")
            data = parse_delivery_analysis_rows(rows or [])
        elif section == "consensus":
            fc_tables = page.evaluate("""() => {
                return [...document.querySelectorAll('table')].slice(0, 14).map(t => {
                    let p = t.parentElement;
                    let heading = '';
                    for (let k = 0; k < 4 && p; k++) {
                        const h = p.querySelector('h1,h2,h3,h4,h5,.fs-medium,.fw-600,.table-heading');
                        if (h && h.innerText.trim()) {
                            heading = h.innerText.trim().replace(/\\s+/g, ' ').slice(0, 80);
                            break;
                        }
                        p = p.parentElement;
                    }
                    const rows = [...t.querySelectorAll('tr')].slice(0, 8).map(r =>
                        [...r.querySelectorAll('th,td')].slice(0, 8).map(c => (c.innerText || '').trim().replace(/\\s+/g, ' '))
                    );
                    return {heading, rows};
                });
            }""")
            data = parse_consensus_estimates_text(page.inner_text("body") or "", tables=fc_tables or [])
        elif section == "insider_sast":
            rows = page.evaluate("""() => {
                return [...document.querySelectorAll('table tbody tr')]
                    .slice(0, 20)
                    .map(tr => [...tr.querySelectorAll('td')].map(td => (td.innerText || '').trim().replace(/\\s+/g, ' ')));
            }""")
            data = parse_insider_sast_rows(rows or [])
        else:
            data = parse_buy_sell_zone_text(page.inner_text("body") or "")

    data["ticker"] = ticker
    data["url"] = target_url
    data["cache_hit"] = False
    if cache is not None and data.get("status") == "ok":
        cache.set(c_key, data, ttl_sec=TTL_BY_SECTION[section])
    return data
