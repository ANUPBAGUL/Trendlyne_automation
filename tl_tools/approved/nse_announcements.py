"""Finalist-only read-only NSE/BSE corporate announcements & concall summary fetcher.

- Strictly read-only public JSON endpoints (no login, no CAPTCHA/challenge bypass).
- Runs ONLY on shortlisted finalists (3-5 stocks max), never bulk crawls.
- Caches per ticker in SQLite TTLCache (6h TTL) so repeat scans cost 0 network calls.
- Deterministic keyword classifier ranks RISK / EARNINGS / CONCALL / CATALYST filings
  and drops routine compliance noise (e.g., trading window closure, loss of share cert).
"""

from __future__ import annotations

import io
import json
import re
from datetime import date, datetime, timedelta
from typing import Any
from urllib.parse import urlparse

import requests

from tl_tools.core.cache import TTLCache

TTL_ANNOUNCEMENTS_SEC = 6 * 3600
BSE_ANN_URL = "https://api.bseindia.com/BseIndiaAPI/api/AnnSubCategoryGetData/w"
BSE_PDF_LIVE_BASE = "https://www.bseindia.com/xml-data/corpfiling/AttachLive/"
# NSE moved its public site to nseindia.in (the .com host 301-redirects there).
NSE_HOME_URL = "https://www.nseindia.in"
NSE_ANN_URL = "https://www.nseindia.in/api/corporate-announcements"
_NSE_OFFICIAL_HOSTS = {"www.nseindia.in", "nseindia.in", "www.nseindia.com", "nseindia.com"}
_ALLOWED_PDF_HOSTS = {
    "www.bseindia.com",
    "bseindia.com",
    "nsearchives.nseindia.com",
    "www.nseindia.in",
    "nseindia.in",
    "www.nseindia.com",
    "archives.nseindia.com",
}
_PDF_MAX_BYTES = 3 * 1024 * 1024  # 3 MB hard cap
_PDF_MAX_PAGES = 3
_PDF_MAX_EXCERPT_CHARS = 1200
_MATERIAL_PDF_CATEGORIES = {"RISK", "EARNINGS", "CONCALL", "CATALYST"}

_BSE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Referer": "https://www.bseindia.com/",
    "Origin": "https://www.bseindia.com",
    "Accept": "application/json, text/plain, */*",
}
_NSE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "application/json",
}

_NOISE_RE = re.compile(
    r"trading window|loss of share certificate|duplicate share|newspaper publication|"
    r"corrigendum to notice|postal ballot|intimation under regulation 39|"
    r"certificate under regulation 74|allotment of esop|esos|book closure|"
    r"change of address|record date for interest",
    re.I,
)
_CATEGORY_RULES: tuple[tuple[str, int, re.Pattern[str]], ...] = (
    (
        "RISK",
        100,
        re.compile(
            r"auditor\s+resign|resignation\s+of\s+(?:statutory\s+)?auditor|forensic|"
            r"default|downgrade|credit\s+rating.*negative|sebi\s+order|penalty|show\s+cause|"
            r"insolvency|nclt|fraud|qualified\s+opinion|pledge\s+invok|raid|search\s+and\s+seizure|"
            r"cessation\s+of\s+(?:cfo|ceo|md)|off[\s-]?hire|plant\s+shutdown|force\s+majeure",
            re.I,
        ),
    ),
    (
        "EARNINGS",
        90,
        re.compile(r"financial\s+results|quarterly\s+results|unaudited|audited\s+results|earnings\s+release", re.I),
    ),
    (
        "CONCALL",
        85,
        re.compile(
            r"transcript|earnings\s+call|conference\s+call|concall|investor\s+presentation|"
            r"analyst\s+meet|institutional\s+investor|audio\s+recording",
            re.I,
        ),
    ),
    (
        "CATALYST",
        80,
        re.compile(
            r"order\s+win|bags\s+order|awarded\s+contract|work\s+order|letter\s+of\s+award|"
            r"acquisition|merger|amalgamation|demerger|capex|capacity\s+expansion|"
            r"buyback|dividend|bonus\s+issue|stock\s+split|preferential|qip|fund\s+rais|"
            r"joint\s+venture|strategic\s+partnership|usfda|regulatory\s+approval|product\s+launch|"
            r"reorganization|subsidiary.*merger|on[\s-]?hire",
            re.I,
        ),
    ),
)


def _clean_text(raw: Any, max_len: int = 160) -> str:
    txt = re.sub(r"\s+", " ", str(raw or "")).strip()
    if len(txt) > max_len:
        txt = txt[: max_len - 1].rstrip() + "…"
    return txt


def _classify_filing(text: str) -> tuple[str, int]:
    if _NOISE_RE.search(text):
        return "NOISE", 0
    for label, weight, pat in _CATEGORY_RULES:
        if pat.search(text):
            return label, weight
    return "OTHER", 10


def _cap_bundle(payload: dict[str, Any], max_chars: int) -> dict[str, Any]:
    out = dict(payload)
    out["filings"] = list(out.get("filings") or [])
    out["concall_highlights"] = list(out.get("concall_highlights") or [])
    out["red_flag_filings"] = list(out.get("red_flag_filings") or [])

    def _rebuild_summary() -> None:
        if out["filings"]:
            out["summary"] = " | ".join(
                f"[{it['category']} {it['date']}] {it['headline']}" for it in out["filings"]
            )
        else:
            out["summary"] = "No material filings in window"

    def _size() -> int:
        out["char_count"] = max_chars
        return len(json.dumps(out, ensure_ascii=False))

    # Avoid wasting half the budget duplicating headlines in summary + filings
    out["summary"] = ""
    while _size() > max_chars:
        if len(out["filings"]) > 1:
            out["filings"].pop()
        elif out["filings"] and len(out["filings"][0]["headline"]) > 40:
            hl = out["filings"][0]["headline"]
            out["filings"][0] = {
                **out["filings"][0],
                "headline": hl[: max(30, len(hl) - 25)].rstrip() + "…",
            }
        elif out["concall_highlights"]:
            out["concall_highlights"].pop()
        elif out["red_flag_filings"]:
            out["red_flag_filings"].pop()
        else:
            break

    _rebuild_summary()
    if _size() > max_chars:
        avail = max(0, max_chars - (_size() - len(out["summary"])) - 2)
        out["summary"] = out["summary"][:avail].rstrip() + ("…" if avail > 0 else "")
    out["char_count"] = len(json.dumps(out, ensure_ascii=False))
    return out


def _parse_filing_date(raw: str) -> date:
    """Parse NSE ('14-Nov-2026') or BSE ('2026-11-14') date strings reliably (never lexicographic)."""
    s = (raw or "").strip()
    for fmt in ("%d-%b-%Y", "%Y-%m-%d", "%d %b %Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(s[:11].strip(), fmt).date()
        except ValueError:
            continue
    return date(1970, 1, 1)


def parse_and_rank_filings(
    raw_items: list[dict[str, Any]],
    *,
    source: str,
    max_items: int = 4,
    max_chars: int = 1200,
    max_age_days: int = 180,
    today: date | None = None,
) -> dict[str, Any]:
    """Normalize, score, filter noise/stale rows, sort by real date, and cap (0 LLM tokens)."""
    ranked: list[tuple[int, date, dict[str, str]]] = []
    seen: set[str] = set()
    ref_today = today or date.today()
    cutoff = ref_today - timedelta(days=max_age_days) if max_age_days > 0 else date(1970, 1, 1)
    stale_dropped = 0

    for row in raw_items or []:
        if source == "BSE":
            title = _clean_text(row.get("NEWSSUB") or row.get("HEADLINE") or row.get("MORE"))
            dt_raw = str(row.get("NEWS_DT") or row.get("DT_TM") or "")[:10]
            subcat = _clean_text(row.get("SUBCATNAME") or row.get("CATEGORYNAME") or "", max_len=40)
            att = str(row.get("ATTACHMENTNAME") or "").strip()
            pdf_url = f"{BSE_PDF_LIVE_BASE}{att}" if att.lower().endswith(".pdf") else ""
        else:
            desc = _clean_text(row.get("desc") or "", max_len=50)
            body = _clean_text(row.get("attchmntText") or "")
            title = body or desc
            dt_raw = str(row.get("an_dt") or row.get("dt") or "")[:11]
            subcat = desc
            att = str(row.get("attchmntFile") or "").strip()
            pdf_url = att if att.lower().startswith("https://") and att.lower().endswith(".pdf") else ""

        if not title:
            continue
        dedup_key = title.lower()[:80]
        if dedup_key in seen:
            continue
        seen.add(dedup_key)

        cat, score = _classify_filing(f"{subcat} {title}")
        if cat == "NOISE":
            continue
        parsed_dt = _parse_filing_date(dt_raw)
        if parsed_dt != date(1970, 1, 1) and parsed_dt < cutoff:
            stale_dropped += 1
            continue
        item = {"date": dt_raw, "category": cat, "headline": title}
        if pdf_url:
            item["pdf_url"] = pdf_url
        ranked.append((score, parsed_dt, item))

    # Sort newest real date first within each priority category
    ranked.sort(key=lambda x: (x[0], x[1]), reverse=True)
    top_items = [x[2] for x in ranked[:max_items]]
    concall_items = [_clean_text(x[2]["headline"], max_len=80) for x in ranked if x[2]["category"] == "CONCALL"][:2]
    risk_items = [_clean_text(x[2]["headline"], max_len=80) for x in ranked if x[2]["category"] == "RISK"][:2]

    summary_parts = [f"[{it['category']} {it['date']}] {it['headline']}" for it in top_items]
    payload: dict[str, Any] = {
        "source": source,
        "status": "ok" if raw_items else "empty",
        "filings_count": len(raw_items or []),
        "stale_dropped": stale_dropped,
        "filings": top_items,
        "concall_highlights": concall_items,
        "red_flag_filings": risk_items,
        "summary": " | ".join(summary_parts) if summary_parts else "No recent material filings in window",
    }
    return _cap_bundle(payload, max_chars=max_chars)


def _fetch_bse_raw(bse_code: str, lookback_days: int = 45, timeout: int = 10) -> list[dict[str, Any]] | None:
    clean_code = re.sub(r"\D+", "", str(bse_code or ""))
    if not clean_code:
        return None
    today = date.today()
    prev = today - timedelta(days=lookback_days)
    params = {
        "strCat": "-1",
        "strPrevDate": f"{prev:%Y%m%d}",
        "strScrip": clean_code,
        "strSearch": "P",
        "strToDate": f"{today:%Y%m%d}",
        "strType": "C",
    }
    try:
        resp = requests.get(
            BSE_ANN_URL,
            params=params,
            headers=_BSE_HEADERS,
            timeout=timeout,
            allow_redirects=False,
        )
        if resp.status_code != 200 or "json" not in resp.headers.get("content-type", "").lower():
            return None
        final_url = str(getattr(resp, "url", "") or "")
        if final_url and (urlparse(final_url).hostname or "").lower() not in ("api.bseindia.com", "www.bseindia.com", "bseindia.com"):
            return None
        data = resp.json()
        return data.get("Table") if isinstance(data, dict) else None
    except Exception:
        return None


def _fetch_nse_raw(
    symbol: str,
    *,
    session: requests.Session | None = None,
    timeout: int = 10,
) -> list[dict[str, Any]] | None:
    sym = str(symbol or "").strip().upper()
    if not sym or sym.isdigit():
        return None
    sess = session
    try:
        if sess is None:
            sess = requests.Session()
            sess.headers.update(_NSE_HEADERS)
            sess.get(NSE_HOME_URL, timeout=8, allow_redirects=False)
        resp = sess.get(
            NSE_ANN_URL,
            params={"index": "equities", "symbol": sym},
            headers=_NSE_HEADERS,
            timeout=timeout,
            allow_redirects=False,
        )
        if resp.status_code != 200 or "json" not in resp.headers.get("content-type", "").lower():
            return None
        final_url = str(getattr(resp, "url", "") or "")
        if final_url and (urlparse(final_url).hostname or "").lower() not in _NSE_OFFICIAL_HOSTS:
            return None
        data = resp.json()
        return data if isinstance(data, list) else None
    except Exception:
        return None


def extract_pdf_excerpt(
    pdf_url: str,
    *,
    source: str = "BSE",
    max_pages: int = _PDF_MAX_PAGES,
    max_chars: int = _PDF_MAX_EXCERPT_CHARS,
    timeout: int = 8,
    http_get: Any = None,
) -> str:
    """Safely download and extract first few pages of 1 official BSE/NSE PDF filing.

    Strict guards: HTTPS allowlisted exchange hosts only, 3 MB size cap, 8s timeout,
    %PDF magic check, zero bypass. Returns '' cleanly on any block/error/scanned PDF.
    """
    if not pdf_url or not pdf_url.lower().startswith("https://"):
        return ""
    try:
        parsed_pdf_url = urlparse(pdf_url)
        host = (parsed_pdf_url.hostname or "").lower()
    except ValueError:
        return ""
    if parsed_pdf_url.scheme.lower() != "https" or host not in _ALLOWED_PDF_HOSTS:
        return ""
    headers = _BSE_HEADERS if "bseindia.com" in host else _NSE_HEADERS
    getter = http_get or requests.get
    try:
        resp = getter(pdf_url, headers=headers, timeout=timeout, stream=True, allow_redirects=False)
        if int(getattr(resp, "status_code", 0) or 0) != 200:
            return ""
        final_url = str(getattr(resp, "url", "") or "").strip()
        if not final_url:
            return ""
        try:
            final_parsed = urlparse(final_url)
            final_host = (final_parsed.hostname or "").lower()
        except ValueError:
            return ""
        if final_parsed.scheme.lower() != "https" or final_host not in _ALLOWED_PDF_HOSTS:
            return ""
        chunks: list[bytes] = []
        total = 0
        if hasattr(resp, "iter_content"):
            for ch in resp.iter_content(chunk_size=65536):
                if not ch:
                    continue
                total += len(ch)
                if total > _PDF_MAX_BYTES:
                    return ""
                chunks.append(ch)
            raw = b"".join(chunks)
        else:
            raw = resp.content or b""
            if len(raw) > _PDF_MAX_BYTES:
                return ""
        if not raw.startswith(b"%PDF"):
            return ""

        import pdfplumber

        parts: list[str] = []
        with pdfplumber.open(io.BytesIO(raw)) as pdf:
            for page in pdf.pages[:max_pages]:
                txt = re.sub(r"\s+", " ", page.extract_text() or "").strip()
                if txt:
                    parts.append(txt)
                if sum(len(x) for x in parts) >= max_chars:
                    break
        excerpt = " ".join(parts).strip()
        if len(excerpt) > max_chars:
            excerpt = excerpt[: max_chars - 1].rstrip() + "…"
        return excerpt
    except Exception:
        return ""


def fetch_stock_announcements(
    ticker: str,
    *,
    bse_code: str | None = None,
    lookback_days: int = 45,
    max_items: int = 4,
    max_chars: int = 1200,
    fetch_top_pdf: bool = True,
    cache: TTLCache | None = None,
    nse_session: requests.Session | None = None,
) -> dict[str, Any]:
    """Fetch, rank, and cache recent material NSE/BSE corporate filings for a finalist ticker.

    Downloads AT MOST 1 official PDF (top RISK/EARNINGS/CONCALL/CATALYST filing only) to add
    a real body excerpt while keeping noise/token cost minimal. Never bypasses blocks.
    """
    clean_ticker = str(ticker or "").strip().upper()
    if not clean_ticker:
        return {"source": "none", "status": "unavailable", "filings": [], "concall_highlights": [], "red_flag_filings": []}

    # Cache key includes BSE code because a BSE lookup can succeed with filings
    # while an NSE-only lookup for the same ticker would be unavailable.
    bse_clean = re.sub(r"\D+", "", str(bse_code or ""))
    cache_scope = bse_clean or "nse"
    c_key = f"announcements:{clean_ticker}:bse={cache_scope}:{lookback_days}d"
    if cache is not None:
        cached = cache.get(c_key)
        if isinstance(cached, dict):
            out = dict(cached)
            out["cache_hit"] = True
            return out

    result: dict[str, Any] | None = None
    if bse_clean:
        bse_rows = _fetch_bse_raw(bse_clean, lookback_days=lookback_days)
        if bse_rows is not None:
            result = parse_and_rank_filings(bse_rows, source="BSE", max_items=max_items, max_chars=max_chars)

    if result is None:
        nse_rows = _fetch_nse_raw(clean_ticker, session=nse_session)
        if nse_rows is not None:
            result = parse_and_rank_filings(nse_rows, source="NSE", max_items=max_items, max_chars=max_chars)

    if result is None:
        result = {
            "source": "none",
            "status": "unavailable",
            "filings_count": 0,
            "filings": [],
            "concall_highlights": [],
            "red_flag_filings": [],
            "summary": "Exchange announcements unavailable",
        }
        return result

    if fetch_top_pdf and result.get("filings"):
        pdf_attempts = 0
        for f_item in result["filings"]:
            if f_item.get("category") in _MATERIAL_PDF_CATEGORIES and f_item.get("pdf_url"):
                pdf_attempts += 1
                excerpt = extract_pdf_excerpt(f_item["pdf_url"], source=str(result.get("source") or "BSE"))
                if excerpt:
                    result["top_pdf_excerpt"] = excerpt
                    result["top_pdf_category"] = f_item["category"]
                    result["top_pdf_date"] = f_item["date"]
                    break
                if pdf_attempts >= 3:
                    break

    result["ticker"] = clean_ticker
    result["cache_hit"] = False
    if cache is not None:
        cache.set(c_key, result, ttl_sec=TTL_ANNOUNCEMENTS_SEC)
    return result
