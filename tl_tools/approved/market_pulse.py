"""Market & sentiment pulse extractor with TTL caching (Trendlyne Markets Today).

NOTE: Selectors/regex heuristics are verified offline against realistic page text.
Capture one live screenshot of https://trendlyne.com/markets-today-loggedin/ to tighten
DOM extraction if any field reports unavailable.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

import config
import tools
from tl_tools.core.cache import TTL_MARKET_PULSE_SEC, TTLCache

MARKETS_TODAY_URL = "https://trendlyne.com/markets-today-loggedin/"
CACHE_KEY = "market_pulse:latest"

_INDEX_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("NIFTY50", re.compile(r"\bnifty\s*50\b[^\n]{0,60}?([+-]?\d+(?:\.\d+)?)\s*%", re.I)),
    ("SENSEX", re.compile(r"\bsensex\b[^\n]{0,60}?([+-]?\d+(?:\.\d+)?)\s*%", re.I)),
    ("BANKNIFTY", re.compile(r"\b(?:bank\s*nifty|nifty\s*bank)\b[^\n]{0,60}?([+-]?\d+(?:\.\d+)?)\s*%", re.I)),
    ("MIDCAP100", re.compile(r"\bmidcap\s*100\b[^\n]{0,60}?([+-]?\d+(?:\.\d+)?)\s*%", re.I)),
    ("SMALLCAP100", re.compile(r"\bsmallcap\s*100\b[^\n]{0,60}?([+-]?\d+(?:\.\d+)?)\s*%", re.I)),
)


def _cap_dict(payload: dict[str, Any], max_chars: int) -> dict[str, Any]:
    out = dict(payload)
    out["char_count"] = max_chars
    while len(json.dumps(out, ensure_ascii=False)) > max_chars:
        if out.get("top_headlines"):
            out["top_headlines"].pop()
        elif out.get("weak_sectors"):
            out["weak_sectors"].pop()
        elif out.get("top_sectors"):
            out["top_sectors"].pop()
        else:
            break
    out["char_count"] = len(json.dumps(out, ensure_ascii=False))
    if len(json.dumps(out, ensure_ascii=False)) > max_chars:
        out["top_headlines"] = []
        out["char_count"] = len(json.dumps(out, ensure_ascii=False))
    return out


def parse_market_pulse_from_text(
    body_text: str,
    url: str = MARKETS_TODAY_URL,
    max_chars: int | None = None,
) -> dict[str, Any]:
    """Extract compact MarketPulse JSON from visible Markets Today text (offline-testable)."""
    cap = int(config.LIMITS["max_snapshot_chars"] if max_chars is None else max_chars)
    text = body_text or ""
    flat = re.sub(r"[ \t]+", " ", text)
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in text.splitlines() if ln.strip()]

    indices: dict[str, str] = {}
    # Line-aware matching for Trendlyne Markets Today layout (label on line i, price/pct on i+1..i+3)
    label_to_key = {
        "nifty 50": "NIFTY50",
        "bse sensex": "SENSEX",
        "sensex": "SENSEX",
        "bank nifty": "BANKNIFTY",
        "nifty bank": "BANKNIFTY",
        "nifty midcap 100": "MIDCAP100",
        "midcap 100": "MIDCAP100",
        "nifty smallcap 100": "SMALLCAP100",
        "smallcap 100": "SMALLCAP100",
    }
    for i, ln in enumerate(lines):
        low = ln.lower()
        if low in label_to_key and label_to_key[low] not in indices:
            window = " ".join(lines[i + 1 : i + 4])
            m = re.search(r"\(?\s*([+-]?\d+(?:\.\d+)?)\s*%\s*\)?", window)
            if m:
                indices[label_to_key[low]] = f"{float(m.group(1)):+.2f}%"

    # Fallback single-line regexes for compact layouts
    for key, pat in _INDEX_PATTERNS:
        if key not in indices:
            m = pat.search(flat)
            if m:
                val = float(m.group(1))
                indices[key] = f"{val:+.2f}%"

    breadth: dict[str, Any] = {}
    adv_m = re.search(r"\badvances?\b[^0-9]{0,20}(\d{1,5})", flat, re.I)
    dec_m = re.search(r"\bdeclines?\b[^0-9]{0,20}(\d{1,5})", flat, re.I)
    if adv_m and dec_m:
        adv = int(adv_m.group(1))
        dec = int(dec_m.group(1))
        breadth = {"advances": adv, "declines": dec, "ratio": round(adv / dec, 2) if dec > 0 else None}

    india_vix: float | None = None
    vix_m = re.search(r"\bindia\s*vix\b[^0-9]{0,25}(\d{1,2}(?:\.\d+)?)", flat, re.I)
    if vix_m:
        india_vix = float(vix_m.group(1))

    fii_dii: dict[str, float] = {}
    # Line-aware FII / DII cards: "FII" -> "₹-2534.31 Cr"
    for i, ln in enumerate(lines):
        low = ln.lower()
        if low in ("fii", "fii/fpi") and "fii" not in fii_dii and i + 1 < len(lines):
            m = re.search(r"₹?\s*([+-]?\d[\d,]*(?:\.\d+)?)\s*cr\b", lines[i + 1], re.I)
            if m:
                fii_dii["fii"] = float(m.group(1).replace(",", ""))
        elif low == "dii" and "dii" not in fii_dii and i + 1 < len(lines):
            m = re.search(r"₹?\s*([+-]?\d[\d,]*(?:\.\d+)?)\s*cr\b", lines[i + 1], re.I)
            if m:
                fii_dii["dii"] = float(m.group(1).replace(",", ""))

    if "fii" not in fii_dii:
        fii_m = re.search(r"\bfii(?:/fpi)?\s+net\b[^\n]{0,30}?₹?\s*([+-]?\d[\d,]*(?:\.\d+)?)\s*cr\b", flat, re.I)
        if fii_m:
            fii_dii["fii"] = float(fii_m.group(1).replace(",", ""))
    if "dii" not in fii_dii:
        dii_m = re.search(r"\bdii\s+net\b[^\n]{0,30}?₹?\s*([+-]?\d[\d,]*(?:\.\d+)?)\s*cr\b", flat, re.I)
        if dii_m:
            fii_dii["dii"] = float(dii_m.group(1).replace(",", ""))

    headlines: list[str] = []
    seen: set[str] = set()
    for ln in lines:
        low = ln.lower()
        if any(k in low for k in ("nifty", "sensex", "rbi", "fii", "bags ", "order", "results", "rally", "rallies", "slumps", "markets")):
            if 28 <= len(ln) <= 180 and ln not in seen and "%" not in ln[-4:] and "|" not in ln and not re.search(r"\bfii\s+net\b", low):
                headlines.append(ln)
                seen.add(ln)
            if len(headlines) >= 3:
                break

    has_signal = bool(indices or breadth or india_vix is not None or fii_dii or headlines)
    pulse: dict[str, Any] = {
        "status": "ok" if has_signal else "empty",
        "source_url": url,
        "captured_at": datetime.now().isoformat(timespec="seconds"),
        "indices": indices,
        "breadth": breadth,
        "india_vix": india_vix,
        "fii_dii_net_cr": fii_dii,
        "top_sectors": [],
        "weak_sectors": [],
        "top_headlines": headlines,
    }
    return _cap_dict(pulse, max_chars=cap)


def get_market_pulse(
    cache: TTLCache | None = None,
    *,
    force_refresh: bool = False,
    ttl_sec: float = TTL_MARKET_PULSE_SEC,
) -> dict[str, Any]:
    """Fetch today's cached MarketPulse from Trendlyne Markets Today.

    Re-raises AuthRequiredError so login/CAPTCHA pauses immediately.
    """
    store = cache if cache is not None else TTLCache()
    if not force_refresh:
        cached = store.get(CACHE_KEY)
        if cached is not None:
            out = dict(cached)
            out["cache_hit"] = True
            return out

    with tools.open_trendlyne_page() as page:
        page.goto(
            MARKETS_TODAY_URL,
            wait_until="domcontentloaded",
            timeout=int(config.LIMITS["page_timeout_ms"]),
        )
        tools._polite_pause()
        tools._check_auth_or_challenge(page)
        body_text = page.inner_text("body") or ""
        pulse = parse_market_pulse_from_text(body_text, url=page.url)
        pulse["cache_hit"] = False

    if pulse.get("status") == "ok":
        store.set(CACHE_KEY, pulse, ttl_sec=ttl_sec)
    return pulse
