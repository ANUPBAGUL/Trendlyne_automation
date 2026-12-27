"""Market & sentiment pulse extractor with TTL caching (Trendlyne Markets Today).

NOTE: Selectors/regex heuristics are verified offline against realistic page text.
Capture one live screenshot of https://trendlyne.com/markets-today-loggedin/ to tighten
DOM extraction if any field reports unavailable.
"""

from __future__ import annotations

import json
import logging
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
    cap = int(4500 if max_chars is None else max_chars)
    text = body_text or ""
    flat = re.sub(r"[ \t]+", " ", text)
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in text.splitlines() if ln.strip()]

    indices: dict[str, str] = {}
    # Line-aware matching for Trendlyne Markets Today layout (label on line i, price/pct on i+1..i+3)
    label_to_key = {
        "nifty 50": "NIFTY50",
        "bse sensex": "SENSEX",
        "sensex": "SENSEX",
        "gift nifty": "GIFT_NIFTY",
        "bank nifty": "BANKNIFTY",
        "nifty bank": "BANKNIFTY",
        "nifty midcap 100": "MIDCAP100",
        "midcap 100": "MIDCAP100",
        "nifty smallcap 100": "SMALLCAP100",
        "smallcap 100": "SMALLCAP100",
    }
    breadth: dict[str, Any] = {}
    sensex_breadth: dict[str, Any] = {}
    gift_note = ""
    for i, ln in enumerate(lines):
        low = ln.lower()
        if low in label_to_key and label_to_key[low] not in indices:
            key = label_to_key[low]
            window = " ".join(lines[i + 1 : i + 4])
            m = re.search(r"\(?\s*([+-]?\d+(?:\.\d+)?)\s*%\s*\)?", window)
            if m:
                indices[key] = f"{float(m.group(1)):+.2f}%"
            # Trendlyne prints Advances / Declines as two bare integers right under NIFTY 50 (sum~50) & SENSEX (sum~30)
            if key in ("NIFTY50", "SENSEX") and i + 4 < len(lines):
                a_ln, d_ln = lines[i + 3].strip(), lines[i + 4].strip()
                if a_ln.isdigit() and d_ln.isdigit():
                    adv, dec = int(a_ln), int(d_ln)
                    total = adv + dec
                    if (key == "NIFTY50" and 40 <= total <= 55) or (key == "SENSEX" and 25 <= total <= 35):
                        parsed_b = {"advances": adv, "declines": dec, "ratio": round(adv / dec, 2) if dec > 0 else None}
                        if key == "NIFTY50" and not breadth:
                            breadth = parsed_b
                        elif key == "SENSEX" and not sensex_breadth:
                            sensex_breadth = parsed_b
        elif "gift nifty is trading" in low and not gift_note:
            gift_note = ln

    # Fallback single-line regexes for compact layouts
    for key, pat in _INDEX_PATTERNS:
        if key not in indices:
            m = pat.search(flat)
            if m:
                val = float(m.group(1))
                indices[key] = f"{val:+.2f}%"

    if not breadth:
        adv_m = re.search(r"\badvances?\b[^0-9]{0,20}(\d{1,5})", flat, re.I)
        dec_m = re.search(r"\bdeclines?\b[^0-9]{0,20}(\d{1,5})", flat, re.I)
        if adv_m and dec_m:
            adv = int(adv_m.group(1))
            dec = int(dec_m.group(1))
            breadth = {"advances": adv, "declines": dec, "ratio": round(adv / dec, 2) if dec > 0 else None}

    # Parse SECTOR HEATMAP block: alternating <sector label> / <+-x.xx%> lines
    sector_heatmap: list[dict[str, Any]] = []
    for i, ln in enumerate(lines):
        if ln.upper() == "SECTOR HEATMAP":
            j = i + 1
            if j < len(lines) and lines[j].upper() == "VIEW ALL":
                j += 1
            while j + 1 < len(lines) and len(sector_heatmap) < 12:
                sec_name = lines[j].strip()
                if sec_name.isupper() and len(sec_name) > 5:
                    break
                m_pct = re.fullmatch(r"([+-]?\d+(?:\.\d+)?)\s*%", lines[j + 1].strip())
                if not m_pct:
                    break
                sector_heatmap.append({"sector": sec_name, "day_pct": float(m_pct.group(1))})
                j += 2
            break
    top_sectors = [f"{s['sector']} ({s['day_pct']:+.2f}%)" for s in sorted(sector_heatmap, key=lambda x: x["day_pct"], reverse=True) if s["day_pct"] > 0][:5]
    weak_sectors = [f"{s['sector']} ({s['day_pct']:+.2f}%)" for s in sorted(sector_heatmap, key=lambda x: x["day_pct"]) if s["day_pct"] < 0][:5]

    def _extract_ticker_block(heading: str, max_items: int = 5) -> list[str]:
        out: list[str] = []
        for i, ln in enumerate(lines):
            if ln.upper() == heading:
                for cand in lines[i + 1 : i + 25]:
                    up = cand.upper()
                    if up != heading and (up.startswith("NEW 52 WEEK") or up.startswith("TOP ") or up.startswith("RELATIVE ") or up.startswith("SECTOR ")):
                        break
                    if re.fullmatch(r"[A-Z][A-Z0-9&-]{1,14}", cand) and up not in ("VIEW", "ALL"):
                        out.append(cand)
                        if len(out) >= max_items:
                            return out
                break
        return out

    new_52w_high = _extract_ticker_block("NEW 52 WEEK HIGH")
    new_52w_low = _extract_ticker_block("NEW 52 WEEK LOW")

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
        if (gift_note and ln == gift_note) or "gift nifty is trading" in low:
            continue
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
        "sensex_breadth": sensex_breadth,
        "gift_nifty_note": gift_note,
        "india_vix": india_vix,
        "fii_dii_net_cr": fii_dii,
        "top_sectors": top_sectors,
        "weak_sectors": weak_sectors,
        "new_52w_high": new_52w_high,
        "new_52w_low": new_52w_low,
        "top_headlines": headlines,
    }
    return _cap_dict(pulse, max_chars=cap)


def _backfill_upstox_vix(pulse: dict[str, Any], store: TTLCache) -> bool:
    """Backfill India VIX from read-only Upstox V3 when omitted by Trendlyne Markets Today."""
    if pulse.get("india_vix") is not None:
        return False
    try:
        from tl_tools.approved import upstox_data

        v_candles, v_st = upstox_data.fetch_daily_candles(
            upstox_data.INDIA_VIX_KEY, days=30, cache=store
        )
        if v_st in ("ok", "cache_hit") and v_candles:
            latest_vix = round(float(v_candles[-1]["close"]), 2)
            pulse["india_vix"] = latest_vix
            pulse["india_vix_source"] = "upstox"
            if len(v_candles) >= 6 and float(v_candles[-6]["close"]) > 0:
                prev_vix = float(v_candles[-6]["close"])
                pulse["india_vix_chg_5d_pct"] = round(((latest_vix - prev_vix) / prev_vix) * 100.0, 2)
            return True
    except Exception as exc:
        logging.getLogger(__name__).warning("Upstox India VIX fallback failed: %s", exc)
    return False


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
            if _backfill_upstox_vix(out, store) and out.get("status") == "ok":
                rem = store.remaining_ttl(CACHE_KEY)
                if rem > 0:
                    to_store = {k: v for k, v in out.items() if k != "cache_hit"}
                    store.set(CACHE_KEY, to_store, ttl_sec=rem)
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

    _backfill_upstox_vix(pulse, store)

    if pulse.get("status") == "ok":
        store.set(CACHE_KEY, pulse, ttl_sec=ttl_sec)
    return pulse
