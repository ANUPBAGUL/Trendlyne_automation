"""Finalist-only read-only Trendlyne section readers with TTL caching.

Verified live on INFY (2026-12-23):
  - shareholding      : /equity/share-holding/<id>/<TICKER>/latest/<slug>/                  (24h TTL)
  - monthly_mf        : /equity/monthly-mutual-fund-share-holding/<id>/<TICKER>/latest/<slug>/ (24h TTL)
  - financials        : /fundamentals/financials/<id>/<TICKER>/<slug>/                       (7d TTL)
  - deals             : /equity/bulk-block-deals/<TICKER>/<id>/<slug>/                       (12h TTL; skips intraday flips)
  - buy_sell_zone     : /tools/buy-sell-zone/<id>/<TICKER>/<slug>/                           (24h TTL)
  - research_reports  : /research-reports/stock/<id>/<TICKER>/<slug>/                        (24h TTL)
  - corporate_actions : /equity/corporate-actions/<TICKER>/<id>/<slug>/                      (7d TTL)

Strictly read-only, single temp tab, polite pause, AuthRequiredError fail-fast.
"""

from __future__ import annotations

import json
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
]

TTL_BY_SECTION: dict[str, int] = {
    "shareholding": 24 * 3600,
    "monthly_mf": 24 * 3600,
    "financials": 7 * 24 * 3600,
    "deals": 12 * 3600,
    "buy_sell_zone": 24 * 3600,
    "research_reports": 24 * 3600,
    "corporate_actions": 7 * 24 * 3600,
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
    raise ValueError(f"Unsupported section: {section!r}")


def _clean_lines(body_text: str) -> list[str]:
    return [re.sub(r"\s+", " ", ln).strip() for ln in (body_text or "").splitlines() if ln.strip()]


def parse_shareholding_text(body_text: str, *, max_chars: int = 1200) -> dict[str, Any]:
    """Extract compact promoter/FII/MF/institutional summary & QoQ change statements."""
    lines = _clean_lines(body_text)
    snapshot_pcts: dict[str, float] = {}
    changes: list[str] = []
    for ln in lines:
        low = ln.lower()
        for key, label in (("promoter", "promoter"), ("fii", "fii"), ("dii", "dii"), ("public", "public"), ("mutual fund", "mf")):
            m = re.match(rf"^{key}\s*:\s*(\d+(?:\.\d+)?)\s*%?$", low)
            if m and label not in snapshot_pcts:
                snapshot_pcts[label] = float(m.group(1))
        if (
            "shareholding pattern -" not in low
            and ("have increased holdings" in low or "have decreased holdings" in low or "investors decreased" in low or "investors increased" in low or "pledge" in low)
            and 25 <= len(ln) <= 160
            and ln not in changes
        ):
            changes.append(ln)
        if len(changes) >= 6:
            break

    out = {
        "section": "shareholding",
        "status": "ok" if (snapshot_pcts or changes) else "empty",
        "latest_pct": snapshot_pcts,
        "changes": changes,
        "summary": " | ".join(changes[:4]) if changes else str(snapshot_pcts),
    }
    if len(json.dumps(out, ensure_ascii=False)) > max_chars:
        out["changes"] = out["changes"][:3]
        out["summary"] = " | ".join(out["changes"])[:350]
    out["char_count"] = len(json.dumps(out, ensure_ascii=False))
    return out


def parse_financials_text(body_text: str, *, max_chars: int = 1200) -> dict[str, Any]:
    """Extract YoY quarterly/annual revenue & profit sentences + numeric YoY metrics."""
    lines = _clean_lines(body_text)
    highlights: list[str] = []
    metrics: dict[str, float] = {}
    for ln in lines:
        low = ln.lower()
        if (
            ("quarterly revenue" in low or "quarterly net profit" in low or "annual revenue" in low or "annual net profit" in low)
            and "growth of" in low
            and len(ln) <= 180
        ):
            if ln not in highlights:
                highlights.append(ln)
            m_pct = re.search(r"growth\s+of\s+([+-]?\d+(?:\.\d+)?)\s*%\s*yoy", low)
            if m_pct:
                val = float(m_pct.group(1))
                if "quarterly revenue" in low and "revenue_yoy_pct" not in metrics:
                    metrics["revenue_yoy_pct"] = val
                elif "quarterly net profit" in low and "pat_yoy_pct" not in metrics:
                    metrics["pat_yoy_pct"] = val
                elif "annual revenue" in low and "annual_revenue_yoy_pct" not in metrics:
                    metrics["annual_revenue_yoy_pct"] = val
                elif "annual net profit" in low and "annual_pat_yoy_pct" not in metrics:
                    metrics["annual_pat_yoy_pct"] = val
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
        page.goto(target_url, wait_until="domcontentloaded", timeout=30000)
        tools._polite_pause(1.8, 2.6)
        tools._check_auth_or_challenge(page)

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
        else:
            data = parse_buy_sell_zone_text(page.inner_text("body") or "")

    data["ticker"] = ticker
    data["url"] = target_url
    data["cache_hit"] = False
    if cache is not None and data.get("status") == "ok":
        cache.set(c_key, data, ttl_sec=TTL_BY_SECTION[section])
    return data
