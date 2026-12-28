"""Hardened, allowlisted READ-ONLY runtime for declarative web & JSON connectors.

Security guarantees:
- Strict HTTPS host allowlist (blocks http://, localhost, private IPs, credentials-in-URL, unknown hosts).
- Browser connectors reuse a single temporary Chrome CDP tab, enforce polite pauses, fail fast on
  login/2FA/CAPTCHA (`AuthRequiredError`), and halt honestly on paywall indicators (`locked=True`).
- Public JSON connectors ONLY execute HTTP GET with zero auth headers or secrets.
- Enforces minimum 30-minute TTL cache, max_items <= 30, and strict char_count cap <= 2,400 chars.
"""

from __future__ import annotations

import ipaddress
import json
import math
import re
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import requests

import tools
from tl_tools.core.cache import TTLCache

ALLOWED_HOSTS: frozenset[str] = frozenset(
    {
        "trendlyne.com",
        "www.trendlyne.com",
        "api.upstox.com",
        "assets.upstox.com",
        "api.bseindia.com",
        "www.nseindia.com",
        "www.nseindia.in",
        "nseindia.in",
    }
)
MIN_TTL_SEC = 30 * 60  # 30 minutes minimum cache TTL
MAX_ITEMS_CAP = 30
MAX_CHARS_CAP = 2400

_EQUITY_TICKER_RE = re.compile(r"/equity/\d+/([^/?#]+)/", re.I)
_PAYWALL_RE = re.compile(r"\b(?:subscribe to unlock|upgrade to pro|sign in to view|buy a plan to view)\b", re.I)


def validate_allowed_url(url: str, allowed_hosts: frozenset[str] = ALLOWED_HOSTS) -> str:
    """Strictly validate that URL is HTTPS, credential-free, non-IP, and on the allowlist."""
    raw = (url or "").strip()
    parsed = urlparse(raw)
    if parsed.scheme.lower() != "https":
        raise ValueError(f"Blocked non-HTTPS URL: {raw!r}")
    if parsed.username or parsed.password:
        raise ValueError("Blocked URL containing embedded credentials")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError(f"Blocked URL with missing hostname: {raw!r}")
    if host in ("localhost", "127.0.0.1", "::1"):
        raise ValueError(f"Blocked loopback host: {host!r}")
    try:
        ipaddress.ip_address(host)
        raise ValueError(f"Blocked raw IP host: {host!r}")
    except ValueError as exc:
        if "Blocked raw IP host" in str(exc):
            raise
    if host not in allowed_hosts:
        raise ValueError(f"Host {host!r} is not in ALLOWED_HOSTS: {sorted(allowed_hosts)}")
    return raw


def validate_connector_spec(
    spec: dict[str, Any],
    *,
    expected_name: str | None = None,
) -> dict[str, Any]:
    """Validate a declarative connector spec before staging/promotion/execution."""
    if not isinstance(spec, dict):
        raise ValueError("connector spec must be a JSON object")
    name = str(spec.get("name") or "").strip()
    if not name:
        raise ValueError("connector spec missing name")
    if expected_name is not None and name != expected_name:
        raise ValueError(f"connector spec name {name!r} != expected {expected_name!r}")
    mode = str(spec.get("mode") or "").strip().lower()
    if mode not in ("table", "cards", "json"):
        raise ValueError(f"Unsupported connector mode: {mode!r}")
    url = validate_allowed_url(str(spec.get("url") or ""))
    try:
        ttl_hours = float(spec.get("ttl_hours", 4))
    except (TypeError, ValueError) as exc:
        raise ValueError("connector ttl_hours must be numeric") from exc
    if not math.isfinite(ttl_hours) or ttl_hours < 0.5 or ttl_hours > 168:
        raise ValueError("connector ttl_hours must be between 0.5 and 168")
    try:
        max_items = int(spec.get("max_items", 15))
        max_chars = int(spec.get("max_chars", 2200))
    except (TypeError, ValueError) as exc:
        raise ValueError("connector max_items/max_chars must be integers") from exc
    if not (1 <= max_items <= MAX_ITEMS_CAP):
        raise ValueError(f"connector max_items must be 1..{MAX_ITEMS_CAP}")
    if not (400 <= max_chars <= MAX_CHARS_CAP):
        raise ValueError(f"connector max_chars must be 400..{MAX_CHARS_CAP}")
    out: dict[str, Any] = {
        "name": name,
        "url": url,
        "mode": mode,
        "ttl_hours": ttl_hours,
        "max_items": max_items,
        "max_chars": max_chars,
    }
    if mode == "json":
        out["json_path"] = str(spec.get("json_path") or "")
        fields = spec.get("fields") or []
        if not isinstance(fields, list) or not all(isinstance(x, str) for x in fields):
            raise ValueError("connector fields must be a list of strings")
        out["fields"] = list(fields)
    else:
        try:
            table_index = int(spec.get("table_index", 0))
        except (TypeError, ValueError) as exc:
            raise ValueError("connector table_index must be an integer") from exc
        if table_index < 0:
            raise ValueError("connector table_index must be >= 0")
        out["table_index"] = table_index
        column_map = spec.get("column_map")
        if column_map is not None and not isinstance(column_map, dict):
            raise ValueError("connector column_map must be object or null")
        out["column_map"] = column_map
    return out


def validate_connector_spec_file(
    path: Path | str,
    *,
    expected_name: str | None = None,
) -> dict[str, Any]:
    """Read and validate a local connector_spec.json file."""
    fp = Path(path)
    if not fp.is_file():
        raise ValueError(f"connector_spec.json not found: {fp}")
    try:
        raw = json.loads(fp.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"connector_spec.json is not valid JSON: {type(exc).__name__}") from exc
    return validate_connector_spec(raw, expected_name=expected_name)


def _clean(val: Any, max_len: int = 120) -> str:
    return re.sub(r"\s+", " ", str(val or "")).strip()[:max_len]


def _extract_ticker(href: str | None) -> str:
    if not href:
        return ""
    m = _EQUITY_TICKER_RE.search(str(href))
    return m.group(1).strip().upper() if m else ""


def _cap_items(out: dict[str, Any], max_chars: int) -> dict[str, Any]:
    cap = min(int(max_chars), MAX_CHARS_CAP)
    while len(json.dumps(out, ensure_ascii=False)) > cap and out.get("items"):
        out["items"].pop()
    out["item_count"] = len(out.get("items") or [])
    out["char_count"] = len(json.dumps(out, ensure_ascii=False))
    return out


def parse_table_extract(
    raw_table: dict[str, Any],
    *,
    source: str,
    url: str,
    column_map: dict[str, int | str] | None = None,
    max_items: int = 15,
    max_chars: int = 2200,
) -> dict[str, Any]:
    """Convert raw extracted table `{headers, rows}` into compact capped dicts (offline-testable)."""
    headers = [_clean(h, 40) for h in (raw_table.get("headers") or [])]
    raw_rows = raw_table.get("rows") or []
    limit = min(max(1, int(max_items)), MAX_ITEMS_CAP)
    items: list[dict[str, str]] = []

    for row in raw_rows:
        cells = row.get("cells") if isinstance(row, dict) else row
        href = row.get("href", "") if isinstance(row, dict) else ""
        if not isinstance(cells, list) or not cells:
            continue
        cleaned_cells = [_clean(c, 100) for c in cells]
        if not any(cleaned_cells):
            continue
        entry: dict[str, str] = {}
        if column_map:
            for out_key, selector in column_map.items():
                if isinstance(selector, int) and 0 <= selector < len(cleaned_cells):
                    entry[out_key] = cleaned_cells[selector]
                elif isinstance(selector, str):
                    sel_low = selector.lower()
                    for idx, hdr in enumerate(headers):
                        if hdr.lower() == sel_low and idx < len(cleaned_cells):
                            entry[out_key] = cleaned_cells[idx]
                            break
        else:
            for idx, val in enumerate(cleaned_cells[:6]):
                key = headers[idx] if idx < len(headers) and headers[idx] else f"col_{idx}"
                entry[key] = val
        ticker = _extract_ticker(href)
        if ticker and "ticker" not in entry:
            entry["ticker"] = ticker
        if entry:
            items.append(entry)
        if len(items) >= limit:
            break

    out: dict[str, Any] = {
        "source": source,
        "url": url,
        "mode": "table",
        "status": "ok" if items else "empty",
        "headers": headers[:8],
        "items": items,
    }
    return _cap_items(out, max_chars)


def parse_cards_extract(
    cards: list[dict[str, Any]],
    *,
    source: str,
    url: str,
    max_items: int = 12,
    max_chars: int = 2200,
) -> dict[str, Any]:
    """Convert raw extracted card dicts into compact capped dicts (offline-testable)."""
    limit = min(max(1, int(max_items)), MAX_ITEMS_CAP)
    items: list[dict[str, str]] = []
    for card in cards or []:
        if not isinstance(card, dict):
            continue
        text = _clean(card.get("text"), 160)
        text = re.sub(r"^[A-Z]\s+(?=[A-Z]{2,}\b)", "", text)
        company = _clean(card.get("company"), 60)
        href = str(card.get("href") or "")
        if not text and not company:
            continue
        entry: dict[str, str] = {"summary": text}
        if company:
            entry["company"] = company
        ticker = _extract_ticker(href)
        if ticker:
            entry["ticker"] = ticker
        items.append(entry)
        if len(items) >= limit:
            break

    out: dict[str, Any] = {
        "source": source,
        "url": url,
        "mode": "cards",
        "status": "ok" if items else "empty",
        "items": items,
    }
    return _cap_items(out, max_chars)


def _validate_browser_final_url(page: Any, safe_url: str | None = None) -> str:
    """Validate the browser's current URL is still HTTPS on the allowlist (fail closed if empty)."""
    final_url = str(getattr(page, "url", "") or "")
    if not final_url.strip():
        raise ValueError("Browser URL is empty/unavailable after navigation")
    validate_allowed_url(final_url)
    return final_url


def profile_page_structure(url: str) -> dict[str, Any]:
    """Deterministically inspect a live allowlisted page (0 LLM tokens, read-only, zero bypass)."""
    safe_url = validate_allowed_url(url)
    with tools.open_trendlyne_page() as page:
        page.goto(safe_url, wait_until="commit", timeout=30000)
        final_url = _validate_browser_final_url(page, safe_url)
        try:
            page.wait_for_selector("table, article.cardOuter, .cardOuter", timeout=8000)
        except Exception:
            pass
        tools._polite_pause(1.8, 2.5)
        tools._check_auth_or_challenge(page)
        final_url = _validate_browser_final_url(page, safe_url)
        raw = page.evaluate("""() => {
            const body = (document.body ? document.body.innerText : '').slice(0, 2500);
            const tables = [...document.querySelectorAll('table')].map((t, idx) => {
                const trs = [...t.querySelectorAll('tr')];
                const ths = trs.length ? [...trs[0].querySelectorAll('th,td')].map(c => (c.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 40)) : [];
                const bodyRows = trs.slice(1, 4).map(tr => ({
                    cells: [...tr.querySelectorAll('td,th')].map(c => (c.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 60)),
                    href: (tr.querySelector("a[href*='/equity/']")?.getAttribute('href') || '').slice(0, 140),
                }));
                return { index: idx, row_count: Math.max(0, trs.length - 1), headers: ths, sample_rows: bodyRows };
            });
            const cards = [...document.querySelectorAll('article.cardOuter, .cardOuter')];
            const sampleCards = cards.slice(0, 3).map(c => {
                const eq = c.querySelector("a[href*='/equity/']");
                return {
                    company: eq ? eq.innerText.trim().slice(0, 60) : '',
                    href: eq ? (eq.getAttribute('href') || '').slice(0, 140) : '',
                    text: (c.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 180),
                };
            });
            return {
                title: (document.title || '').slice(0, 120),
                final_url: location.href,
                body_head: body.slice(0, 1200),
                table_count: tables.length,
                tables: tables.slice(0, 5),
                card_count: cards.length,
                sample_cards: sampleCards,
            };
        }""")

    raw_final = str(raw.get("final_url") or final_url)
    validate_allowed_url(raw_final)
    final_url = raw_final
    locked = bool(_PAYWALL_RE.search(str(raw.get("body_head") or "")))
    tables = raw.get("tables") or []
    best_table = max(tables, key=lambda t: int(t.get("row_count", 0)), default=None)
    card_count = int(raw.get("card_count", 0))

    if locked:
        mode = "locked"
    elif best_table and int(best_table.get("row_count", 0)) >= 2:
        mode = "table"
    elif card_count >= 2:
        mode = "cards"
    else:
        mode = "complex"

    return {
        "url": safe_url,
        "final_url": final_url,
        "title": raw.get("title", ""),
        "locked": locked,
        "mode_recommendation": mode,
        "table_count": int(raw.get("table_count", 0)),
        "best_table_index": int(best_table["index"]) if best_table else 0,
        "best_table_rows": int(best_table["row_count"]) if best_table else 0,
        "headers": (best_table or {}).get("headers") or [],
        "sample_rows": (best_table or {}).get("sample_rows") or [],
        "card_count": card_count,
        "sample_cards": raw.get("sample_cards") or [],
        "body_excerpt": _clean(raw.get("body_head", ""), 300),
    }


def _resolve_json_path(payload: Any, json_path: str) -> Any:
    cur = payload
    for part in (json_path or "").split("."):
        key = part.strip()
        if not key:
            continue
        if isinstance(cur, dict):
            cur = cur.get(key)
        else:
            return None
    return cur


def fetch_public_json(
    url: str,
    *,
    source: str,
    json_path: str = "",
    fields: list[str] | None = None,
    max_items: int = 15,
    max_chars: int = 2200,
    ttl_sec: int = 4 * 3600,
    cache: TTLCache | None = None,
    http_get: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Strictly HTTP GET allowlisted public JSON endpoint (zero secrets, TTL-cached, capped)."""
    safe_url = validate_allowed_url(url)
    eff_ttl = max(int(ttl_sec), MIN_TTL_SEC)
    ck = f"connector:json:{source}:{safe_url}"
    if cache is not None:
        cached = cache.get(ck)
        if isinstance(cached, dict):
            out = dict(cached)
            out["cache_hit"] = True
            return out

    getter = http_get or requests.get
    if http_get is None:
        resp = getter(safe_url, headers={"Accept": "application/json"}, timeout=15, allow_redirects=False)
    else:
        resp = getter(safe_url, headers={"Accept": "application/json"}, timeout=15)
    status_code = int(getattr(resp, "status_code", 0))
    if 300 <= status_code < 400:
        return {
            "source": source,
            "url": safe_url,
            "mode": "json",
            "status": "blocked_redirect",
            "http_status": status_code,
            "items": [],
            "cache_hit": False,
        }
    final_url = getattr(resp, "url", None)
    if isinstance(final_url, str) and final_url and final_url != safe_url:
        try:
            validate_allowed_url(final_url)
        except ValueError:
            return {
                "source": source,
                "url": safe_url,
                "mode": "json",
                "status": "blocked_redirect",
                "items": [],
                "cache_hit": False,
            }
    if status_code != 200:
        return {"source": source, "url": safe_url, "mode": "json", "status": f"http_{status_code}", "items": [], "cache_hit": False}

    target = _resolve_json_path(resp.json(), json_path)
    raw_items = target if isinstance(target, list) else ([target] if isinstance(target, dict) else [])
    limit = min(max(1, int(max_items)), MAX_ITEMS_CAP)
    items: list[dict[str, Any]] = []
    for row in raw_items[:limit]:
        if not isinstance(row, dict):
            continue
        if fields:
            entry = {f: row.get(f) for f in fields if f in row}
        else:
            entry = {str(k): v for k, v in list(row.items())[:8]}
        items.append(entry)

    out: dict[str, Any] = {
        "source": source,
        "url": safe_url,
        "mode": "json",
        "status": "ok" if items else "empty",
        "items": items,
        "cache_hit": False,
    }
    out = _cap_items(out, max_chars)
    if cache is not None and out["status"] == "ok":
        cache.set(ck, out, ttl_sec=eff_ttl)
    return out


def run_connector_spec(
    spec: dict[str, Any],
    *,
    cache: TTLCache | None = None,
) -> dict[str, Any]:
    """Execute a declarative read-only connector spec (table | cards | json)."""
    source = str(spec.get("name") or "custom_connector")
    safe_url = validate_allowed_url(str(spec.get("url") or ""))
    mode = str(spec.get("mode") or "table").lower()
    ttl_sec = max(int(float(spec.get("ttl_hours", 4)) * 3600), MIN_TTL_SEC)
    max_items = min(max(1, int(spec.get("max_items", 15))), MAX_ITEMS_CAP)
    max_chars = min(max(400, int(spec.get("max_chars", 2200))), MAX_CHARS_CAP)

    if mode == "json":
        return fetch_public_json(
            safe_url,
            source=source,
            json_path=str(spec.get("json_path") or ""),
            fields=list(spec.get("fields") or []) or None,
            max_items=max_items,
            max_chars=max_chars,
            ttl_sec=ttl_sec,
            cache=cache,
        )

    ck = f"connector:{mode}:{source}:{safe_url}"
    if cache is not None:
        cached = cache.get(ck)
        if isinstance(cached, dict):
            out = dict(cached)
            out["cache_hit"] = True
            return out

    table_index = int(spec.get("table_index", 0))
    with tools.open_trendlyne_page() as page:
        page.goto(safe_url, wait_until="commit", timeout=30000)
        try:
            _validate_browser_final_url(page, safe_url)
        except ValueError:
            return {
                "source": source,
                "url": safe_url,
                "mode": mode,
                "status": "blocked_redirect",
                "items": [],
                "cache_hit": False,
            }
        try:
            page.wait_for_selector("table, article.cardOuter, .cardOuter", timeout=8000)
        except Exception:
            pass
        tools._polite_pause(1.6, 2.4)
        tools._check_auth_or_challenge(page)
        try:
            _validate_browser_final_url(page, safe_url)
        except ValueError:
            return {
                "source": source,
                "url": safe_url,
                "mode": mode,
                "status": "blocked_redirect",
                "items": [],
                "cache_hit": False,
            }
        body_head = page.evaluate("() => (document.body ? document.body.innerText : '').slice(0, 1500)")
        if _PAYWALL_RE.search(str(body_head or "")):
            return {"source": source, "url": safe_url, "mode": mode, "status": "locked", "items": [], "cache_hit": False}

        if mode == "table":
            raw_table = page.evaluate(
                """(idx) => {
                    const tables = [...document.querySelectorAll('table')];
                    const t = tables[idx] || tables[0];
                    if (!t) return { headers: [], rows: [] };
                    const trs = [...t.querySelectorAll('tr')];
                    const headers = trs.length ? [...trs[0].querySelectorAll('th,td')].map(c => (c.innerText || '').trim().replace(/\\s+/g, ' ')) : [];
                    const rows = trs.slice(1, 50).map(tr => ({
                        cells: [...tr.querySelectorAll('td,th')].map(c => (c.innerText || '').trim().replace(/\\s+/g, ' ')),
                        href: tr.querySelector("a[href*='/equity/']")?.getAttribute('href') || '',
                    }));
                    return { headers, rows };
                }""",
                table_index,
            )
            data = parse_table_extract(
                raw_table or {},
                source=source,
                url=safe_url,
                column_map=spec.get("column_map") or None,
                max_items=max_items,
                max_chars=max_chars,
            )
        elif mode == "cards":
            raw_cards = page.evaluate(
                """() => {
                    return [...document.querySelectorAll('article.cardOuter, .cardOuter')].slice(0, 30).map(c => {
                        const eq = c.querySelector("a[href*='/equity/']");
                        return {
                            company: eq ? eq.innerText.trim() : '',
                            href: eq ? (eq.getAttribute('href') || '') : '',
                            text: (c.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 220),
                        };
                    });
                }"""
            )
            data = parse_cards_extract(
                raw_cards or [],
                source=source,
                url=safe_url,
                max_items=max_items,
                max_chars=max_chars,
            )
        else:
            return {"source": source, "url": safe_url, "mode": mode, "status": "unsupported_mode", "items": [], "cache_hit": False}

    data["cache_hit"] = False
    if cache is not None and data.get("status") == "ok":
        cache.set(ck, data, ttl_sec=ttl_sec)
    return data
