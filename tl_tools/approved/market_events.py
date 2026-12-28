"""Strictly READ-ONLY Trendlyne market events, rapid results, filings & concall feeds.

Live-verified DOM structures (2026-12-23, all unlocked without paywall bypass):
- market_insights (https://trendlyne.com/market-insights/): <table> [Timestamp, Company, Tag, Insight]
- rapid_results   (https://trendlyne.com/rapid-results/all/): <table> cards with PARAMETER (QTR) YoY%/QoQ%
- corp_announcements (https://trendlyne.com/my-trendlyne/corporate-announcements/): article.cardOuter
- conference_calls   (https://trendlyne.com/conference-calls/): article.cardOuter
- recommended        (https://trendlyne.com/my-trendlyne/recommended/): article.cardOuter

Security / compliance contract:
- Read-only navigation via existing Chrome CDP session (127.0.0.1:9222).
- Never bypasses logins, 2FA, CAPTCHAs, or paywalled AI summaries (raises AuthRequiredError).
- All outputs are compact, character-capped JSON cached in SQLite TTLCache.
"""

from __future__ import annotations

import json
import re
from typing import Any

import tools
from tl_tools.core.cache import TTLCache

MARKET_INSIGHTS_URL = "https://trendlyne.com/market-insights/"
RAPID_RESULTS_URL = "https://trendlyne.com/rapid-results/all/"
CORP_ANNOUNCEMENTS_URL = "https://trendlyne.com/my-trendlyne/corporate-announcements/"
CONFERENCE_CALLS_URL = "https://trendlyne.com/conference-calls/"
RECOMMENDED_URL = "https://trendlyne.com/my-trendlyne/recommended/"

TTL_MARKET_INSIGHTS_SEC = 2 * 3600
TTL_RAPID_RESULTS_SEC = 4 * 3600
TTL_CORP_ANNOUNCEMENTS_SEC = 4 * 3600
TTL_CONFERENCE_CALLS_SEC = 6 * 3600
TTL_RECOMMENDED_SEC = 4 * 3600

_EQUITY_TICKER_RE = re.compile(r"/equity/\d+/([^/?#]+)/", re.I)
_PCT_RE = re.compile(r"([+-]?\d+(?:\.\d+)?)\s*%")

_POSITIVE_TAGS = {
    "order win",
    "target upgrade",
    "analyst upgrade",
    "analyst buy",
    "capacity expansion",
    "acquisition",
    "tax relief",
    "policy tailwind",
    "buyback",
    "proposed buyback",
    "positive outlook",
    "merger approval",
    "loan agreement",
    "signs agreement",
    "partnership",
    "block deal",
    "dividend",
    "bonus",
}
_NEGATIVE_TAGS = {
    "cancels acquisition",
    "production loss",
    "sector headwind",
    "legal headwind",
    "ed inspection",
    "tax inspection",
    "cyber attack",
    "cyber incident",
    "delays split",
    "downgrade",
    "target downgrade",
    "analyst sell",
    "penalty",
    "fraud",
    "default",
    "resignation",
}
_HYPE_NOISE_TAGS = {
    "forecaster upside",
    "forecaster estimates",
}


def _clean(val: Any, max_len: int = 160) -> str:
    txt = re.sub(r"\s+", " ", str(val or "")).strip()
    return txt[:max_len]


def _parse_pct(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).replace(",", "").strip()
    if not s or s in ("-", "—", "--", "NA", "N/A"):
        return None
    m = _PCT_RE.search(s)
    if m:
        return float(m.group(1))
    try:
        return float(s)
    except ValueError:
        return None


def _extract_ticker_from_href(href: str | None) -> str:
    if not href:
        return ""
    m = _EQUITY_TICKER_RE.search(str(href))
    if not m:
        return ""
    return m.group(1).strip().upper()


def classify_insight_tag(tag: str) -> str:
    """Classify a Trendlyne Market Insights tag into positive|negative|hype_noise|neutral."""
    low = _clean(tag, 60).lower()
    if not low:
        return "neutral"
    if low in _HYPE_NOISE_TAGS or "forecaster" in low:
        return "hype_noise"
    if low in _NEGATIVE_TAGS or any(k in low for k in ("downgrade", "headwind", "loss", "inspection", "cyber", "penalty", "cancel", "delay", "default", "fraud")):
        return "negative"
    if low in _POSITIVE_TAGS or any(k in low for k in ("order win", "upgrade", "expansion", "tax relief", "tailwind", "buyback", "positive", "partnership")):
        return "positive"
    return "neutral"


def _cap_list_payload(out: dict[str, Any], list_key: str, max_chars: int) -> dict[str, Any]:
    while len(json.dumps(out, ensure_ascii=False)) > max_chars and out.get(list_key):
        out[list_key].pop()
    out["char_count"] = len(json.dumps(out, ensure_ascii=False))
    return out


def parse_market_insights_rows(
    rows: list[dict[str, Any]] | list[list[str]],
    *,
    include_hype: bool = False,
    max_items: int = 25,
    max_chars: int = 2400,
) -> dict[str, Any]:
    """Parse Trendlyne Market Insights table rows (accepts dict rows or raw string lists)."""
    items: list[dict[str, str]] = []
    skipped_hype = 0
    for row in rows or []:
        if isinstance(row, dict):
            ts = _clean(row.get("timestamp"), 36)
            company = _clean(row.get("company"), 60)
            href = _clean(row.get("href"), 140)
            tag = _clean(row.get("tag"), 36)
            insight = _clean(row.get("insight"), 160)
        elif isinstance(row, (list, tuple)) and len(row) >= 4:
            ts = _clean(row[0], 36)
            company = _clean(row[1], 60)
            href = ""
            tag = _clean(row[2], 36)
            insight = _clean(row[3], 160)
        else:
            continue

        if not company or company.lower() == "company name":
            continue
        polarity = classify_insight_tag(tag)
        if polarity == "hype_noise" and not include_hype:
            skipped_hype += 1
            continue

        entry: dict[str, str] = {
            "timestamp": ts,
            "company": company,
            "tag": tag,
            "polarity": polarity,
            "insight": insight,
        }
        ticker = _extract_ticker_from_href(href)
        if ticker:
            entry["ticker"] = ticker
        items.append(entry)
        if len(items) >= max_items:
            break

    out: dict[str, Any] = {
        "source": "trendlyne_market_insights",
        "url": MARKET_INSIGHTS_URL,
        "status": "ok" if items else "empty",
        "item_count": len(items),
        "skipped_hype": skipped_hype,
        "items": items,
    }
    return _cap_list_payload(out, "items", max_chars)


def classify_rapid_result_verdict(
    rev_yoy: float | None,
    pat_yoy: float | None,
    rev_qoq: float | None = None,
    pat_qoq: float | None = None,
) -> str:
    """Deterministically score a quarterly Rapid Result card (YoY-first)."""
    if rev_yoy is not None and pat_yoy is not None:
        if rev_yoy >= 15.0 and pat_yoy >= 20.0:
            return "STRONG_BEAT"
        if pat_yoy <= -15.0 or (rev_yoy <= -10.0 and pat_yoy <= -5.0):
            return "WEAK_RESULT"
        if (rev_yoy >= 10.0 and pat_yoy < 0.0) or (rev_yoy < 0.0 and pat_yoy >= 15.0):
            return "MIXED"
        return "STEADY"
    if pat_qoq is not None and rev_qoq is not None:
        if rev_qoq >= 15.0 and pat_qoq >= 20.0:
            return "QOQ_STRONG_WAIT_YOY"
        if pat_qoq <= -25.0 and rev_qoq <= -15.0:
            return "QOQ_WEAK_WAIT_YOY"
    return "INCOMPLETE"


def parse_rapid_results_blocks(
    blocks: list[dict[str, Any]],
    *,
    max_items: int = 15,
    max_chars: int = 2400,
) -> dict[str, Any]:
    """Parse Trendlyne Rapid Results quarterly table blocks into compact numeric dicts."""
    items: list[dict[str, Any]] = []
    for blk in blocks or []:
        if not isinstance(blk, dict):
            continue
        company = _clean(blk.get("company"), 60)
        if not company:
            continue
        href = str(blk.get("href") or "")
        ticker = _extract_ticker_from_href(href)
        head_lines = [_clean(x, 120) for x in (blk.get("headLines") or []) if _clean(x, 120)]
        ts = next((ln for ln in head_lines if re.search(r"\b\d{1,2}\s+[A-Za-z]{3},\s*'\d{2}", ln)), "")
        rows = blk.get("rows") or []

        metrics: dict[str, Any] = {}
        for row in rows:
            if not isinstance(row, (list, tuple)) or len(row) < 6:
                continue
            param = _clean(row[0], 40).lower()
            qoq = _parse_pct(row[4])
            yoy = _parse_pct(row[5])
            if "revenue" in param or "sales" in param:
                if qoq is not None:
                    metrics["rev_qoq_pct"] = qoq
                if yoy is not None:
                    metrics["rev_yoy_pct"] = yoy
            elif "ebitda" in param:
                if yoy is not None:
                    metrics["ebitda_yoy_pct"] = yoy
            elif "margin" in param or "opm" in param:
                val = _parse_pct(row[1])
                if val is not None:
                    metrics["opm_pct"] = val
                if yoy is not None:
                    metrics["opm_yoy_pct"] = yoy
            elif "net profit" in param or "pat" in param:
                if qoq is not None:
                    metrics["pat_qoq_pct"] = qoq
                if yoy is not None:
                    metrics["pat_yoy_pct"] = yoy
            elif param.startswith("eps"):
                if yoy is not None:
                    metrics["eps_yoy_pct"] = yoy

        verdict = classify_rapid_result_verdict(
            metrics.get("rev_yoy_pct"),
            metrics.get("pat_yoy_pct"),
            metrics.get("rev_qoq_pct"),
            metrics.get("pat_qoq_pct"),
        )
        entry: dict[str, Any] = {
            "company": company,
            "ticker": ticker,
            "timestamp": ts,
            "verdict": verdict,
            **metrics,
        }
        items.append(entry)
        if len(items) >= max_items:
            break

    out: dict[str, Any] = {
        "source": "trendlyne_rapid_results",
        "url": RAPID_RESULTS_URL,
        "status": "ok" if items else "empty",
        "item_count": len(items),
        "items": items,
    }
    return _cap_list_payload(out, "items", max_chars)


def parse_feed_cards(
    cards: list[dict[str, Any]],
    source: str,
    url: str,
    *,
    max_items: int = 12,
    max_chars: int = 2200,
) -> dict[str, Any]:
    """Parse Trendlyne article.cardOuter feeds (concalls, announcements, trending)."""
    items: list[dict[str, Any]] = []
    for card in cards or []:
        if not isinstance(card, dict):
            continue
        company = _clean(card.get("company"), 60)
        text = _clean(card.get("text"), 180)
        text = re.sub(r"^[A-Z]\s+(?=[A-Z]{2,}\b)", "", text)
        href = str(card.get("href") or "")
        ticker = _extract_ticker_from_href(href)
        if not text and not company:
            continue
        links = card.get("links") or []
        doc_url = ""
        for ln in links:
            if not isinstance(ln, dict):
                continue
            lh = str(ln.get("h") or "")
            if any(k in lh.lower() for k in (".pdf", "/get-document/", "/posts/", "youtu.be")):
                doc_url = lh
                break
        low = text.lower()
        entry: dict[str, Any] = {
            "company": company,
            "ticker": ticker,
            "summary": text,
        }
        if doc_url:
            entry["doc_url"] = doc_url[:140]
        if "transcript" in low or "earnings call" in low:
            entry["event_type"] = "concall"
        elif any(k in low for k in ("resign", "penalty", "litigation", "fraud", "pledge", "default")):
            entry["event_type"] = "risk_alert"
            entry["polarity"] = "negative"
        items.append(entry)
        if len(items) >= max_items:
            break

    out: dict[str, Any] = {
        "source": source,
        "url": url,
        "status": "ok" if items else "empty",
        "item_count": len(items),
        "items": items,
    }
    return _cap_list_payload(out, "items", max_chars)


def _norm_company_key(name: str) -> str:
    return re.sub(
        r"\b(?:ltd|limited|india|industries|corp|corporation|holdings|enterprises|the)\b\.?",
        " ",
        (name or "").lower(),
    ).strip()


def match_events_for_stock(
    ticker: str,
    stock_name: str | None,
    events_bundle: dict[str, Any] | None,
    *,
    max_matches: int = 4,
) -> dict[str, Any]:
    """Deterministically match cached market events (insights/results/concalls) to one stock."""
    t_up = (ticker or "").strip().upper()
    name_tokens = [tok for tok in re.split(r"[^a-z0-9]+", _norm_company_key(stock_name or "")) if len(tok) >= 4]
    matched: list[dict[str, Any]] = []
    has_positive = False
    has_negative = False

    def _is_match(item: dict[str, Any]) -> bool:
        it_tick = str(item.get("ticker") or "").strip().upper()
        if t_up and it_tick and it_tick == t_up:
            return True
        if name_tokens:
            comp_norm = _norm_company_key(str(item.get("company") or ""))
            if comp_norm and len(name_tokens) >= 1 and all(tok in comp_norm for tok in name_tokens[:2]):
                return True
        return False

    bundle = events_bundle or {}
    for item in (bundle.get("market_insights") or {}).get("items") or []:
        if _is_match(item):
            pol = item.get("polarity", "neutral")
            if pol == "positive":
                has_positive = True
            elif pol == "negative":
                has_negative = True
            matched.append({"source": "market_insights", "tag": item.get("tag", ""), "polarity": pol, "text": item.get("insight", "")[:120]})

    for item in (bundle.get("rapid_results") or {}).get("items") or []:
        if _is_match(item):
            verdict = str(item.get("verdict") or "")
            if verdict == "STRONG_BEAT":
                has_positive = True
                pol = "positive"
            elif verdict == "WEAK_RESULT":
                has_negative = True
                pol = "negative"
            else:
                pol = "neutral"
            matched.append(
                {
                    "source": "rapid_results",
                    "tag": verdict,
                    "polarity": pol,
                    "rev_yoy_pct": item.get("rev_yoy_pct"),
                    "pat_yoy_pct": item.get("pat_yoy_pct"),
                }
            )

    for key in ("conference_calls", "corp_announcements"):
        for item in (bundle.get(key) or {}).get("items") or []:
            if _is_match(item):
                pol = str(item.get("polarity") or "neutral")
                if pol == "negative":
                    has_negative = True
                matched.append({"source": key, "tag": item.get("event_type", "update"), "polarity": pol, "text": item.get("summary", "")[:120]})

    if has_positive and not has_negative:
        overall = "positive"
    elif has_negative and not has_positive:
        overall = "negative"
    elif has_positive and has_negative:
        overall = "mixed"
    else:
        overall = "none"

    return {
        "matched_count": len(matched),
        "catalyst_polarity": overall,
        "matches": matched[:max_matches],
    }


def _get_cached(cache: TTLCache | None, key: str) -> dict[str, Any] | None:
    if cache is None:
        return None
    val = cache.get(key)
    if isinstance(val, dict):
        out = dict(val)
        out["cache_hit"] = True
        return out
    return None


def _save_cache(cache: TTLCache | None, key: str, data: dict[str, Any], ttl_sec: int) -> None:
    if cache is not None and data.get("status") == "ok":
        cache.set(key, data, ttl_sec=ttl_sec)


def fetch_market_insights(
    *,
    cache: TTLCache | None = None,
    include_hype: bool = False,
) -> dict[str, Any]:
    """Fetch and cache Trendlyne Market Insights table (read-only, 2h TTL)."""
    ck = f"events:market_insights:hype={int(include_hype)}"
    hit = _get_cached(cache, ck)
    if hit is not None:
        return hit

    with tools.open_trendlyne_page() as page:
        tools.fetch_page_checked(
            page,
            MARKET_INSIGHTS_URL,
            wait_selector="table",
            timeout_ms=30000,
            pause_range=(1.5, 2.2),
        )
        rows = page.evaluate("""() => {
            return [...document.querySelectorAll('table tr')].slice(1, 80).map(tr => {
                const tds = tr.querySelectorAll('td');
                if (tds.length < 4) return null;
                const a = tds[1].querySelector("a[href*='/equity/']") || tr.querySelector("a[href*='/equity/']");
                return {
                    timestamp: (tds[0].innerText || '').trim().replace(/\\s+/g, ' '),
                    company: (tds[1].innerText || '').trim().replace(/\\s+/g, ' '),
                    href: a ? (a.getAttribute('href') || '') : '',
                    tag: (tds[2].innerText || '').trim().replace(/\\s+/g, ' '),
                    insight: (tds[3].innerText || '').trim().replace(/\\s+/g, ' '),
                };
            }).filter(Boolean);
        }""")

    data = parse_market_insights_rows(rows or [], include_hype=include_hype)
    data["cache_hit"] = False
    _save_cache(cache, ck, data, TTL_MARKET_INSIGHTS_SEC)
    return data


def fetch_rapid_results(*, cache: TTLCache | None = None) -> dict[str, Any]:
    """Fetch and cache Trendlyne Rapid Results quarterly table cards (read-only, 4h TTL)."""
    ck = "events:rapid_results"
    hit = _get_cached(cache, ck)
    if hit is not None:
        return hit

    with tools.open_trendlyne_page() as page:
        tools.fetch_page_checked(
            page,
            RAPID_RESULTS_URL,
            wait_selector="table",
            timeout_ms=30000,
            pause_range=(1.5, 2.2),
        )
        blocks = page.evaluate("""() => {
            return [...document.querySelectorAll('table')].slice(0, 20).map(t => {
                let p = t.parentElement;
                while (p && p.tagName !== 'BODY' && !p.querySelector("a[href*='/equity/']")) p = p.parentElement;
                const a = p ? p.querySelector("a[href*='/equity/']") : null;
                const headLines = p ? p.innerText.split('\\n').slice(0, 6).map(x => x.trim()).filter(Boolean) : [];
                const rows = [...t.querySelectorAll('tr')].slice(0, 7).map(tr =>
                    [...tr.querySelectorAll('th,td')].map(c => (c.innerText || '').trim().replace(/\\s+/g, ' '))
                );
                return {
                    company: a ? a.innerText.trim() : '',
                    href: a ? (a.getAttribute('href') || '') : '',
                    headLines,
                    rows,
                };
            });
        }""")

    data = parse_rapid_results_blocks(blocks or [])
    data["cache_hit"] = False
    _save_cache(cache, ck, data, TTL_RAPID_RESULTS_SEC)
    return data


def _fetch_card_feed(
    url: str,
    source: str,
    cache_key: str,
    ttl_sec: int,
    *,
    cache: TTLCache | None = None,
) -> dict[str, Any]:
    hit = _get_cached(cache, cache_key)
    if hit is not None:
        return hit

    with tools.open_trendlyne_page() as page:
        tools.fetch_page_checked(
            page,
            url,
            wait_selector="article.cardOuter, .cardOuter",
            timeout_ms=30000,
            pause_range=(1.5, 2.2),
        )
        cards = page.evaluate("""() => {
            return [...document.querySelectorAll('article.cardOuter, .cardOuter')].slice(0, 20).map(a => {
                const eq = a.querySelector("a[href*='/equity/']");
                const links = [...a.querySelectorAll('a[href]')]
                    .map(l => ({ t: (l.innerText || '').trim().slice(0, 50), h: (l.getAttribute('href') || '').slice(0, 140) }))
                    .filter(l => l.h && l.h !== '#')
                    .slice(0, 5);
                return {
                    company: eq ? eq.innerText.trim() : '',
                    href: eq ? (eq.getAttribute('href') || '') : '',
                    text: (a.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 260),
                    links,
                };
            });
        }""")

    data = parse_feed_cards(cards or [], source=source, url=url)
    data["cache_hit"] = False
    _save_cache(cache, cache_key, data, ttl_sec)
    return data


def fetch_conference_calls(*, cache: TTLCache | None = None) -> dict[str, Any]:
    """Fetch recent earnings call / transcript metadata (unlocked only, 6h TTL)."""
    return _fetch_card_feed(
        CONFERENCE_CALLS_URL,
        "trendlyne_conference_calls",
        "events:conference_calls",
        TTL_CONFERENCE_CALLS_SEC,
        cache=cache,
    )


def fetch_corp_announcements_feed(*, cache: TTLCache | None = None) -> dict[str, Any]:
    """Fetch My Trendlyne corporate announcements feed (read-only, 4h TTL)."""
    return _fetch_card_feed(
        CORP_ANNOUNCEMENTS_URL,
        "trendlyne_corp_announcements",
        "events:corp_announcements",
        TTL_CORP_ANNOUNCEMENTS_SEC,
        cache=cache,
    )


def fetch_recommended_feed(*, cache: TTLCache | None = None) -> dict[str, Any]:
    """Fetch Trendlyne Trending/Recommended news cards (read-only, 4h TTL)."""
    return _fetch_card_feed(
        RECOMMENDED_URL,
        "trendlyne_recommended",
        "events:recommended",
        TTL_RECOMMENDED_SEC,
        cache=cache,
    )
