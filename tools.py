"""Deterministic Playwright CDP + pandas + reporting tools for Trendlyne.

Strict rule: LLMs never see raw HTML, screenshots, or accessibility trees.
Every browser function attaches to config.CDP_URL (http://127.0.0.1:9222), opens a temporary tab,
executes politely with 2-3s delays, and closes only its own tab cleanly.
"""

from __future__ import annotations

import json
import os
import random
import re
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

import pandas as pd
import requests
from playwright.sync_api import Page, sync_playwright

import config

AUTH_KEYWORDS = (
    "verify you are human",
    "captcha",
    "recaptcha",
    "turnstile",
    "sign in to continue",
    "access denied",
)

ALREADY_WATCHLISTED_TOKENS = (
    "added",
    "in watchlist",
    "remove from watchlist",
    "following",
)
SCREENER_EXPORT_RETRIES = 1
SCREENER_RETRY_BACKOFF_SEC = 1.0


def _is_transient_browser_timeout(exc: BaseException) -> bool:
    """Return True for bounded retry-eligible navigation/download timeouts only."""
    if isinstance(exc, AuthRequiredError):
        return False
    name = type(exc).__name__.lower()
    msg = str(exc).lower()
    return isinstance(exc, TimeoutError) or "timeout" in name or "timed out" in msg


def _is_transient_nav_error(exc: BaseException) -> bool:
    """Return True for transient navigation errors eligible for a 1-shot retry."""
    if isinstance(exc, AuthRequiredError):
        return False
    if _is_transient_browser_timeout(exc):
        return True
    msg = str(exc).lower()
    return any(
        tok in msg
        for tok in (
            "net::",
            "err_connection",
            "err_network",
            "err_name_not_resolved",
            "err_timed_out",
            "econnreset",
            "connection reset",
            "connection closed",
            "connection aborted",
        )
    )


_PASSWORD_INPUT_RE = re.compile(
    r"<input\b[^>]*\btype\s*=\s*(['\"]?)password\1[^>]*>",
    re.I | re.S,
)
_VALUE_ATTR_RE = re.compile(
    r"(\bvalue\s*=\s*)(['\"])(.*?)\2|(\bvalue\s*=\s*)([^\s>\"']+)",
    re.I | re.S,
)


def _mask_password_values(html: str) -> str:
    """Redact value attributes inside <input type='password'> tags."""

    def _scrub_tag(match: re.Match[str]) -> str:
        return _VALUE_ATTR_RE.sub(
            lambda m: f"{m.group(1)}{m.group(2)}[REDACTED]{m.group(2)}"
            if m.group(1)
            else f'{m.group(4)}"[REDACTED]"',
            match.group(0),
        )

    return _PASSWORD_INPUT_RE.sub(_scrub_tag, html)


class AuthRequiredError(RuntimeError):
    """Raised immediately on login redirect, 2FA, or CAPTCHA (never bypassed)."""


@contextmanager
def open_trendlyne_page(
    browser_mode: str | None = None,
    profile_name: str | None = None,
) -> Iterator[Page]:
    """Open a Trendlyne page using either CDP (dedicated profile) or default_profile mode."""
    mode = (browser_mode or config.BROWSER_MODE).strip().lower()
    prof = profile_name or config.CHROME_PROFILE_NAME

    with sync_playwright() as p:
        if mode == "default_profile":
            user_data = Path(config.DEFAULT_CHROME_USER_DATA)
            if not user_data.exists():
                raise RuntimeError(f"Default Chrome User Data directory not found: {user_data}")
            try:
                context = p.chromium.launch_persistent_context(
                    user_data_dir=str(user_data),
                    channel="chrome",
                    headless=False,
                    accept_downloads=True,
                    args=[f"--profile-directory={prof}"],
                )
            except Exception as exc:
                raise RuntimeError(
                    "Could not open default Chrome profile. Close ALL open Chrome windows first "
                    "(Chrome forbids two processes on the same profile). Note: Chrome 136+ may also "
                    "block debugging flags on the default User Data directory — if so, use "
                    "BROWSER_MODE='cdp' with chrome_profile.\n"
                    f"Original error: {exc}"
                ) from exc
            page = context.new_page()
            try:
                yield page
            finally:
                try:
                    page.close()
                except Exception:
                    pass
                try:
                    context.close()
                except Exception:
                    pass
        elif mode == "cdp":
            browser = p.chromium.connect_over_cdp(config.CDP_URL)
            context = browser.contexts[0] if browser.contexts else browser.new_context(accept_downloads=True)
            page = context.new_page()
            try:
                yield page
            finally:
                try:
                    page.close()
                except Exception:
                    pass
        else:
            raise ValueError(f"Unknown BROWSER_MODE '{mode}'. Use 'cdp' or 'default_profile'.")


def _polite_pause(min_s: float | None = None, max_s: float | None = None) -> None:
    lo = float(config.LIMITS["delay_min_sec"] if min_s is None else min_s)
    hi = float(config.LIMITS["delay_max_sec"] if max_s is None else max_s)
    time.sleep(random.uniform(lo, hi))


def _check_auth_or_challenge(page: Page) -> None:
    """Raise AuthRequiredError if Trendlyne requires login or manual verification."""
    url_lower = page.url.lower()
    if any(tok in url_lower for tok in ("/login", "/accounts/login", "/signin", "/auth")):
        _save_debug_screenshot(page, "auth_redirect")
        raise AuthRequiredError(f"Redirected to login page: {page.url}")

    for attempt in range(2):
        try:
            if page.locator("input[type='password']:visible").count() > 0:
                _save_debug_screenshot(page, "auth_password_prompt")
                raise AuthRequiredError(f"Visible password prompt detected on: {page.url}")

            body_text = (page.inner_text("body") or "").lower()[:5000]
            for kw in AUTH_KEYWORDS:
                if kw in body_text:
                    _save_debug_screenshot(page, "auth_challenge")
                    raise AuthRequiredError(
                        f"Verification/challenge ('{kw}') detected on {page.url}. "
                        "Complete manually in the Chrome debug window."
                    )
            return
        except AuthRequiredError:
            raise
        except Exception as exc:
            if attempt == 0:
                try:
                    page.wait_for_load_state("domcontentloaded", timeout=5000)
                except Exception:
                    pass
                continue
            _save_debug_screenshot(page, "auth_check_error")
            raise RuntimeError(f"Auth/CAPTCHA check failed on {page.url}: {exc}") from exc


def fetch_page_checked(
    page: Page,
    url: str,
    *,
    wait_selector: str | None = None,
    timeout_ms: int | None = None,
    pause_range: tuple[float, float] | None = None,
) -> Any:
    """Navigate with 1-shot transient retry, HTTP status guard, selector wait, polite pause, and auth check."""
    eff_timeout = int(timeout_ms or config.LIMITS.get("page_timeout_ms", 30000))
    resp = None
    for attempt in range(2):
        try:
            resp = page.goto(url, wait_until="domcontentloaded", timeout=eff_timeout)
            break
        except AuthRequiredError:
            raise
        except Exception as exc:
            if attempt == 0 and _is_transient_nav_error(exc):
                _polite_pause(0.4, 0.8)
                continue
            _save_debug_screenshot(page, "nav_error")
            _save_debug_html_snippet(page, "nav_error")
            raise
    status = resp.status if resp is not None else 200
    if status >= 400:
        _save_debug_screenshot(page, f"http_{status}")
        _save_debug_html_snippet(page, f"http_{status}")
        raise RuntimeError(f"HTTP {status} fetching {url}")
    if wait_selector:
        try:
            page.wait_for_selector(wait_selector, timeout=10000)
        except Exception:
            print(f"[tools] warning: selector '{wait_selector}' not visible on {page.url}")
    if pause_range is not None:
        _polite_pause(pause_range[0], pause_range[1])
    else:
        _polite_pause()
    _check_auth_or_challenge(page)
    return resp


def _save_debug_screenshot(page: Page, prefix: str) -> Path | None:
    try:
        path = config.SCREENSHOTS_DIR / f"{prefix}_{datetime.now():%Y%m%d_%H%M%S}.png"
        page.screenshot(path=str(path))
        return path
    except Exception:
        return None


def _save_debug_html_snippet(page: Page, prefix: str, max_chars: int = 100000) -> Path | None:
    """Save a capped, password-masked HTML snapshot alongside failure PNGs."""
    try:
        raw_html = page.content()
        if not isinstance(raw_html, str):
            return None
        cap = max(0, int(max_chars))
        sanitized = _mask_password_values(raw_html)[:cap]
        config.SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
        path = config.SCREENSHOTS_DIR / f"{prefix}_{datetime.now():%Y%m%d_%H%M%S}.html"
        path.write_text(sanitized, encoding="utf-8", errors="replace")
        return path
    except Exception:
        return None


def _first_visible(page: Page, selectors: list[str], format_vars: dict[str, str] | None = None):
    """Return (selector_used, locator) for the first visible matching selector."""
    for raw_sel in selectors:
        sel = raw_sel.format(**format_vars) if format_vars else raw_sel
        loc = page.locator(sel).first
        try:
            if loc.count() > 0 and loc.is_visible():
                return sel, loc
        except Exception:
            continue
    return None, None


def _clean_numeric_series(series: pd.Series) -> pd.Series:
    """Normalize Indian formatted numbers (₹, commas, %, Cr, parentheses, NA).

    Does NOT strip 'lakh'/'lakhs' silently (avoids 100x unit corruption if mixed with Cr).
    """
    s = series.astype(str).str.strip()
    lakh_hits = int(s.str.contains(r"\blakhs?\b", case=False, regex=True, na=False).sum())
    if lakh_hits > 0:
        print(
            f"[tools] WARNING: {lakh_hits} value(s) in column '{getattr(series, 'name', '?')}' "
            "contain 'Lakh' and will coerce to NaN (refusing silent 100x Cr mixup)."
        )
    s = s.replace(
        {
            "": pd.NA,
            "-": pd.NA,
            "--": pd.NA,
            "NA": pd.NA,
            "N/A": pd.NA,
            "na": pd.NA,
            "nan": pd.NA,
            "None": pd.NA,
        }
    )
    # Convert accounting negatives like "(12.5)" -> "-12.5"
    s = s.str.replace(r"^\((.+)\)$", r"-\1", regex=True)
    # Strip currency symbols, commas, percent, whitespace, and trailing Cr./x
    s = s.str.replace(r"[₹$,%\s]", "", regex=True)
    s = s.str.replace(r"(?:cr\.?|x)$", "", regex=True, case=False)
    return pd.to_numeric(s, errors="coerce")


def _validate_csv_file(csv_path: Path | str) -> None:
    """Raise ValueError if a downloaded file looks like HTML/error page instead of CSV."""
    path = Path(csv_path)
    if not path.exists() or path.stat().st_size == 0:
        raise ValueError(f"Downloaded CSV is empty or missing: {path}")
    head = path.read_text(encoding="utf-8", errors="ignore")[:512].lstrip().lower()
    if head.startswith("<!doctype") or head.startswith("<html") or "<head>" in head:
        raise ValueError(
            f"Downloaded file '{path.name}' appears to be an HTML page (possibly expired login), not CSV."
        )


def _extract_stock_name_from_row(row: dict[str, Any]) -> str:
    """Return company name from verified CSV column if present."""
    name_col = config.FILTER_COLUMNS.get("name", "Stock")
    for col in (name_col, "Stock", "Stock Name", "Company"):
        if not col or col not in row:
            continue
        val = row[col]
        if val is None or (isinstance(val, float) and pd.isna(val)):
            continue
        s = str(val).strip()
        if s and s.lower() not in ("nan", "none", "-", "--"):
            return s
    return ""


def _extract_ticker_from_row(row: dict[str, Any]) -> str:
    """Best-effort ticker lookup using verified Trendlyne columns (handles BSE-only NaN NSE Code)."""
    configured = config.FILTER_COLUMNS.get("ticker", "")
    fallback_col = config.FILTER_COLUMNS.get("ticker_fallback", "")
    bse_col = config.FILTER_COLUMNS.get("bse_code", "")
    candidates = [configured, "NSE Code", "NSEcode", "Symbol", "Ticker", bse_col, "BSE Code", fallback_col, "Stock", "Stock Name"]
    for col in candidates:
        if not col or col not in row:
            continue
        val = row[col]
        if val is None or (isinstance(val, float) and pd.isna(val)):
            continue
        s = str(val).strip()
        if s and s.lower() not in ("nan", "none", "-", "--"):
            if re.fullmatch(r"\d+\.0+", s):
                s = s.split(".", 1)[0]
            return s.upper()
    return ""


def trigger_screener_csv_download(page: Page, out_path: Path) -> str:
    """Download CSV from Trendlyne screener using verified Export -> This Table dropdown."""
    dd_sel, dd_loc = _first_visible(page, config.SELECTORS["EXPORT_DROPDOWN"])
    if dd_loc is not None:
        dd_loc.click()
        _polite_pause(0.6, 1.2)
        opt_sel, opt_loc = _first_visible(page, config.SELECTORS["EXPORT_THIS_TABLE_OPT"])
        if opt_loc is not None:
            with page.expect_download(timeout=int(config.LIMITS["download_timeout_ms"])) as dl_info:
                opt_loc.click()
            dl_info.value.save_as(str(out_path))
            return f"{dd_sel} -> {opt_sel}"

    sel_used, export_loc = _first_visible(page, config.SELECTORS["EXPORT_BTN"])
    if export_loc is None:
        shot = _save_debug_screenshot(page, "no_export_btn")
        raise RuntimeError(
            f"Export/CSV control not found on {page.url}. "
            f"Check config.SELECTORS['EXPORT_DROPDOWN'] / ['EXPORT_BTN']. Screenshot: {shot}"
        )
    with page.expect_download(timeout=int(config.LIMITS["download_timeout_ms"])) as dl_info:
        export_loc.click()
    dl_info.value.save_as(str(out_path))
    return str(sel_used)


FILTER_COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "min_dvm_durability": ("Durability Score", "Trendlyne Durability Score"),
    "min_valuation_score": ("Valuation Score", "Trendlyne Valuation Score", "TL Valuation Score"),
    "max_pe": ("PE TTM", "PE TTM Price to Earnings", "P/E TTM"),
    "min_market_cap": ("Market Cap", "Market Capitalization"),
    "min_roe": ("ROE Annual %", "ROE Ann %", "ROE Ann. %", "ROE %"),
    "min_volume_shock": ("Day volume multiple of week", "Day Vol Mult", "Volume Shock"),
}


def _resolve_filter_column(key: str, columns: list[str]) -> str | None:
    """Resolve filter key against configured column, whitespace-normalized aliases, or raw header."""
    configured = config.FILTER_COLUMNS.get(key)
    candidates: list[str] = []
    if configured:
        candidates.append(" ".join(str(configured).split()))
    candidates.extend(FILTER_COLUMN_ALIASES.get(key, ()))
    candidates.append(" ".join(str(key).split()))
    for cand in candidates:
        if cand in columns:
            return cand
    return None


def filter_screener_csv_with_meta(
    csv_path: Path | str,
    filters: dict[str, float | int | None] | None = None,
    max_rows: int | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Pure pandas screener filtering returning (rows, meta) with applied vs skipped filters."""
    _validate_csv_file(csv_path)
    active_filters = config.FILTERS if filters is None else filters
    limit = int(config.LIMITS["max_filtered_rows"] if max_rows is None else max_rows)

    df = pd.read_csv(csv_path)
    # Collapse repeated internal whitespace (Trendlyne exports e.g. 'ROE Ann  %' with double spaces)
    df.columns = [" ".join(str(c).split()) for c in df.columns]
    meta: dict[str, Any] = {
        "raw_row_count": len(df),
        "applied_filters": {},
        "skipped_filters": [],
        "all_nan_columns": [],
        "filter_wipeout": False,
        "csv_path": str(csv_path),
        "raw_rows": [],
        "filtered_count": 0,
    }
    # Preserve raw exported rows (bounded) for pool-wide discovery/evidence, never sent to LLM.
    raw_rows: list[dict[str, Any]] = []
    for raw in df.head(50).to_dict(orient="records"):
        clean_raw = {
            str(k): (None if pd.isna(v) else (v.item() if hasattr(v, "item") else v))
            for k, v in raw.items()
        }
        raw_rows.append(clean_raw)
    meta["raw_rows"] = raw_rows

    if df.empty:
        return [], meta

    filtered = df.copy()
    applied_numeric_cols: list[str] = []
    col_list = list(filtered.columns)

    for key, threshold in active_filters.items():
        if threshold is None:
            continue
        col_name = _resolve_filter_column(key, col_list)
        if not col_name:
            configured = config.FILTER_COLUMNS.get(key)
            print(f"[tools] Skipping filter '{key}' (column '{configured}' not in CSV)")
            meta["skipped_filters"].append(key)
            continue

        num_col = _clean_numeric_series(filtered[col_name])
        if len(filtered) > 0 and num_col.notna().sum() == 0:
            print(f"[tools] WARNING: Column '{col_name}' for filter '{key}' parsed as 100% NaN (format drift?)")
            meta["all_nan_columns"].append(key)
        op = config.FILTER_OPS.get(key, "ge")
        if op == "le":
            mask = num_col.notna() & (num_col <= float(threshold))
        else:
            mask = num_col.notna() & (num_col >= float(threshold))
        filtered = filtered.loc[mask].copy()
        filtered[col_name] = num_col.loc[mask]
        applied_numeric_cols.append(col_name)
        meta["applied_filters"][key] = threshold

    meta["filtered_count"] = int(len(filtered))
    if filtered.empty:
        if meta["raw_row_count"] > 0:
            meta["filter_wipeout"] = True
            print(
                f"[tools] FILTER_WIPEOUT: {meta['raw_row_count']} raw rows -> 0 passed "
                f"applied={meta['applied_filters']} (all_nan={meta['all_nan_columns']})"
            )
        return [], meta

    # Sort descending by configured rank column if available
    rank_col = config.RANK_BY_COLUMN
    if rank_col in filtered.columns:
        filtered["_rank_sort"] = _clean_numeric_series(filtered[rank_col])
        filtered = filtered.sort_values("_rank_sort", ascending=False, na_position="last")
        filtered = filtered.drop(columns=["_rank_sort"])
    elif applied_numeric_cols:
        first_col = applied_numeric_cols[0]
        filtered = filtered.sort_values(first_col, ascending=False, na_position="last")

    top_df = filtered.head(limit)
    meta["filtered_count"] = int(len(filtered))
    rows: list[dict[str, Any]] = []
    for raw in top_df.to_dict(orient="records"):
        clean_row = {
            str(k): (None if pd.isna(v) else (v.item() if hasattr(v, "item") else v))
            for k, v in raw.items()
        }
        if not clean_row.get("ticker"):
            ticker = _extract_ticker_from_row(clean_row)
            if ticker:
                clean_row["ticker"] = ticker
        if not clean_row.get("stock_name"):
            stock_name = _extract_stock_name_from_row(clean_row)
            if stock_name:
                clean_row["stock_name"] = stock_name
        nse_raw = clean_row.get("NSE Code")
        bse_raw = clean_row.get("BSE Code")
        if (nse_raw is None or str(nse_raw).strip() == "") and bse_raw is not None and str(bse_raw).strip() != "":
            clean_row["exchange_flag"] = "BSE_ONLY"
        rows.append(clean_row)
    return rows, meta


def filter_screener_csv(
    csv_path: Path | str,
    filters: dict[str, float | int | None] | None = None,
    max_rows: int | None = None,
) -> list[dict[str, Any]]:
    """Pure pandas screener filtering (offline-testable, zero browser calls)."""
    rows, _ = filter_screener_csv_with_meta(csv_path, filters=filters, max_rows=max_rows)
    return rows


def export_and_filter_screener_with_meta(
    screener_url: str,
    filters: dict[str, float | int | None] | None = None,
    screener_key: str = "scan",
    max_rows: int | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Download Trendlyne screener CSV via CDP Chrome and return (rows, meta)."""
    if not screener_url or "REPLACE_WITH_" in screener_url:
        raise ValueError(
            f"Screener URL for '{screener_key}' is not configured. "
            "Update config.SCREENERS with your real Trendlyne screener URL."
        )

    out_path: Path | None = None
    last_exc: BaseException | None = None
    for attempt in range(SCREENER_EXPORT_RETRIES + 1):
        try:
            with open_trendlyne_page() as page:
                page.goto(screener_url, wait_until="domcontentloaded", timeout=int(config.LIMITS["page_timeout_ms"]))
                _polite_pause()
                _check_auth_or_challenge(page)

                timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                out_path = config.EXPORTS_DIR / f"{screener_key}_{timestamp}.csv"
                sel_used = trigger_screener_csv_download(page, out_path)
                print(f"[tools] Exported screener '{screener_key}' via '{sel_used}' -> {out_path.name}")
            break
        except AuthRequiredError:
            raise
        except Exception as exc:
            last_exc = exc
            if attempt < SCREENER_EXPORT_RETRIES and _is_transient_browser_timeout(exc):
                print(
                    f"[tools] Screener '{screener_key}' transient timeout "
                    f"({type(exc).__name__}); retrying once..."
                )
                time.sleep(SCREENER_RETRY_BACKOFF_SEC)
                continue
            raise
    if out_path is None or not out_path.is_file():
        if last_exc is not None:
            raise last_exc
        raise RuntimeError(f"Screener '{screener_key}' export produced no CSV file.")

    rows, meta = filter_screener_csv_with_meta(out_path, filters=filters, max_rows=max_rows)
    if meta.get("raw_row_count") == 10:
        print(
            "[tools] Note: Exported CSV has exactly 10 rows — Trendlyne's 'This Table' "
            "export may only capture the current Page Size (10)."
        )
    return rows, meta


def export_and_filter_screener(
    screener_url: str,
    filters: dict[str, float | int | None] | None = None,
    screener_key: str = "scan",
) -> list[dict[str, Any]]:
    """Download Trendlyne screener CSV via CDP Chrome and return filtered top rows."""
    rows, _ = export_and_filter_screener_with_meta(screener_url, filters=filters, screener_key=screener_key)
    return rows


def _verify_equity_url(url: str, ticker: str, stock_name: str | None = None) -> bool:
    """Confirm resolved URL is a real Trendlyne equity page matching ticker or company name.

    For alpha NSE tickers, strictly reject URLs carrying a DIFFERENT equity ticker segment
    (prevents collisions like 'GLOBAL' matching '/equity/1033/PGIL/pearl-global-industries-ltd/').
    """
    m = re.search(r"/equity/\d+/([^/?#]+)/", url or "", re.I)
    if not m:
        return False
    url_ticker = m.group(1).strip().upper()
    clean_ticker = ticker.strip().upper()
    if clean_ticker and not clean_ticker.isdigit():
        return url_ticker == clean_ticker
    # For numeric BSE codes, verify URL slug matches significant word from company name if provided
    if stock_name:
        tokens = [t for t in re.findall(r"[A-Za-z]{3,}", stock_name.lower()) if t not in ("ltd", "limited", "india", "industries")]
        if tokens and any(tok in url.lower() for tok in tokens[:2]):
            return True
    # Accept any /equity/<id>/ URL only when ticker is numeric and we have no name hint
    return clean_ticker.isdigit() and not stock_name


def _try_autocomplete_query(
    page: Page,
    search_loc,
    query: str,
    exact_code: str,
) -> bool:
    """Type query into Trendlyne search and try clicking the matching Indian equity row."""
    search_loc.click()
    search_loc.fill("")
    search_loc.type(query, delay=50)
    _polite_pause(1.5, 2.2)

    # Narrow to Indian results if the checkbox is visible in Trendlyne's dropdown
    try:
        indian_chk = page.locator("label:has-text('Show only Indian results') input[type='checkbox']").first
        if indian_chk.count() > 0 and indian_chk.is_visible() and not indian_chk.is_checked():
            indian_chk.check()
            _polite_pause(0.5, 0.9)
    except Exception:
        pass

    candidate_selectors = [
        f"text=/^NSE\\s*:\\s*{re.escape(exact_code)}$/i",
        f"text=/^BSE\\s*:\\s*{re.escape(exact_code)}$/i",
        f"text=/\\({re.escape(exact_code)}\\)\\s*$/i",
    ]
    if query.upper() != exact_code.upper():
        words = query.strip().split()
        prefix = re.escape(" ".join(words[:2]) if len(words) >= 2 else words[0])
        candidate_selectors.append(f"text=/^{prefix}\\b/i")

    for sel in candidate_selectors:
        loc = page.locator(sel).first
        try:
            if loc.count() > 0 and loc.is_visible():
                loc.click()
                return True
        except Exception:
            continue

    fallback = page.locator("div").filter(
        has_text=re.compile(rf"(?:NSE|BSE)\s*:\s*{re.escape(exact_code)}\b", re.I)
    ).last
    try:
        if fallback.count() > 0 and fallback.is_visible():
            fallback.click()
            return True
    except Exception:
        pass
    return False


def navigate_to_stock_by_ticker(page: Page, ticker: str, stock_name: str | None = None) -> str:
    """Resolve an NSE/BSE ticker to its Trendlyne equity page via autocomplete search.

    Fails fast with RuntimeError if navigation does not reach a verified /equity/<id>/ URL.
    """
    clean_ticker = ticker.strip().upper()
    if not clean_ticker:
        raise ValueError("Ticker cannot be empty.")

    if "trendlyne.com" not in page.url.lower():
        page.goto(config.TRENDLYNE_HOME, wait_until="domcontentloaded", timeout=int(config.LIMITS["page_timeout_ms"]))
        _polite_pause(1.5, 2.5)
    _check_auth_or_challenge(page)

    _, search_loc = _first_visible(page, config.SELECTORS["SEARCH_INPUT"])
    if search_loc is None:
        shot = _save_debug_screenshot(page, f"no_search_{clean_ticker}")
        raise RuntimeError(
            f"Trendlyne search bar not found. Update config.SELECTORS['SEARCH_INPUT']. Screenshot: {shot}"
        )

    queries = [clean_ticker]
    if clean_ticker.isdigit() and stock_name:
        # Numeric BSE-only codes frequently miss in autocomplete; retry with company name
        queries.append(stock_name.strip())

    for q in queries:
        clicked = _try_autocomplete_query(page, search_loc, q, exact_code=clean_ticker)
        if not clicked:
            continue
        try:
            page.wait_for_url(re.compile(r"/equity/\d+/", re.I), timeout=15000)
        except Exception:
            page.wait_for_load_state("domcontentloaded", timeout=int(config.LIMITS["page_timeout_ms"]))
        _polite_pause()
        _check_auth_or_challenge(page)
        if _verify_equity_url(page.url, clean_ticker, stock_name=stock_name):
            return page.url

    shot = _save_debug_screenshot(page, f"nav_failed_{clean_ticker}")
    raise RuntimeError(
        f"Failed to navigate to verified Trendlyne equity page for '{clean_ticker}'"
        f"{f' ({stock_name})' if stock_name else ''}; stayed at '{page.url}'. Screenshot: {shot}"
    )


def _extract_matching_lines(lines: list[str], patterns: tuple[str, ...], max_lines: int = 6) -> list[str]:
    """Pull concise text lines matching target keywords (never raw HTML)."""
    out: list[str] = []
    seen: set[str] = set()
    for line in lines:
        low = line.lower()
        if any(p in low for p in patterns):
            cleaned = re.sub(r"\s+", " ", line).strip()
            if 4 <= len(cleaned) <= 220 and cleaned not in seen:
                out.append(cleaned)
                seen.add(cleaned)
            if len(out) >= max_lines:
                break
    return out


def _cap_snapshot_dict(snapshot: dict[str, Any], max_chars: int) -> dict[str, Any]:
    """Guarantee serialized snapshot stays strictly within max_chars including char_count."""
    snapshot = dict(snapshot)
    # Reserve space for "char_count": <digits>
    snapshot["char_count"] = max_chars
    snapshot.setdefault("snapshot_status", "ok")

    def _cur_len() -> int:
        return len(json.dumps(snapshot, ensure_ascii=False))

    # Priority-tiered compaction: drop generic headlines and duplicate DVM prose first,
    # keeping technicals (RSI/MACD/52W fall), top_pdf_excerpt, and structured risk/financial fields intact.
    if _cur_len() > max_chars:
        for field in ("recent_triggers", "dvm_summary", "ownership_summary", "technicals_summary"):
            val = snapshot.get(field)
            if isinstance(val, list):
                while val and _cur_len() > max_chars:
                    val.pop()
            elif isinstance(val, str):
                while len(val) > 60 and _cur_len() > max_chars:
                    val = val[: int(len(val) * 0.8)].rstrip() + "..."
                    snapshot[field] = val

    if _cur_len() > max_chars:
        for field in ("recent_triggers", "dvm_summary", "ownership_summary", "technicals_summary"):
            if field in snapshot and _cur_len() > max_chars:
                snapshot[field] = [] if isinstance(snapshot[field], list) else str(snapshot[field])[:80]

    snapshot["char_count"] = _cur_len()
    # One final check in case digit length changed serialization length
    final_len = len(json.dumps(snapshot, ensure_ascii=False))
    if final_len > max_chars and isinstance(snapshot.get("dvm_summary"), str):
        overflow = final_len - max_chars
        snapshot["dvm_summary"] = snapshot["dvm_summary"][: max(0, len(snapshot["dvm_summary"]) - overflow)]
        snapshot["char_count"] = len(json.dumps(snapshot, ensure_ascii=False))
    return snapshot


_SECTOR_LINE_RE = re.compile(r"^sector\s*:\s*(.+)$", re.I)
_INDUSTRY_LINE_RE = re.compile(r"^industry\s*:\s*(.+)$", re.I)

_TRIGGER_HEADER_NOISE_RE = re.compile(
    r"(?:%\s*$|qtr\s+yoy|growth\s+qtr|margin\s+qtr|is\s+less\s+than|is\s+greater\s+than|"
    r"history\s+and\s+yield|\d+\s+quarter\s+history|including\s+actual\s+and\s+adjusted|"
    r"track\s+.+\s+over\s+time|record\s+date|instrument\s+type|past\s+and\s+upcoming|"
    r"board\s+meetings\.?$)",
    re.I,
)


def extract_snapshot_from_text(ticker: str, url: str, body_text: str) -> dict[str, Any]:
    """Extract compact structured snapshot blocks from visible page text (offline-testable)."""
    max_chars = int(config.LIMITS["max_snapshot_chars"])
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in (body_text or "").splitlines() if ln.strip()]

    # Capture numeric/value lines only (skip bare navigation labels like "Technicals" or "News")
    dvm_lines = _extract_matching_lines(
        lines,
        ("durability", "valuation", "momentum", "strong performer", "mid-range performer", "dvm", "expensive", "affordable", "undervalued", "overvalued", "price target upside", "analyst"),
        max_lines=6,
    )
    # Keep lines with digits or meaningful descriptors
    dvm_rich = [l for l in dvm_lines if re.search(r"\d|performer|undervalued|overvalued|strength|neutral|upside", l, re.I)]

    # Pull pairwise "Label" + next numeric line (e.g., "Day RSI" -> "39.5")
    tech_pairs: list[str] = []
    for i, ln in enumerate(lines):
        low = ln.lower()
        if any(k in low for k in ("day rsi", "fall from 52w", "rise from 52w", "52w high", "52w low", "dma", "sma", "macd", "nse+bse volume", "beta")):
            nxt = lines[i + 1] if i + 1 < len(lines) else ""
            if re.search(r"\d", ln):
                tech_pairs.append(ln)
            elif re.search(r"\d", nxt) and len(nxt) <= 40:
                tech_pairs.append(f"{ln}: {nxt}")
        if len(tech_pairs) >= 6:
            break
    if not tech_pairs:
        tech_pairs = _extract_matching_lines(lines, ("rsi", "dma", "sma", "macd", "bullish", "bearish", "52w"), max_lines=6)

    ownership_lines = [
        l for l in _extract_matching_lines(
            lines,
            ("promoter:", "fii:", "dii:", "mf:", "public:", "promoters have", "fii/fpi have", "mutual funds have", "pledge"),
            max_lines=6,
        )
        if re.search(r"\d", l)
    ]
    if not ownership_lines:
        ownership_lines = _extract_matching_lines(lines, ("promoter", "pledge", "fii", "dii", "mutual fund"), max_lines=6)

    raw_triggers = _extract_matching_lines(
        lines,
        ("deal win", "attrition", "results", "dividend", "order", "announced", "acquisition", "expansion", "bags ", "wins ", "board"),
        max_lines=10,
    )
    trigger_lines = [
        l for l in raw_triggers
        if len(l) >= 22 and not _TRIGGER_HEADER_NOISE_RE.search(l)
    ][:3]

    sector = ""
    industry = ""
    for ln in lines:
        if not sector:
            m_sec = _SECTOR_LINE_RE.match(ln)
            if m_sec and len(m_sec.group(1).strip()) <= 80:
                sector = m_sec.group(1).strip()
        if not industry:
            m_ind = _INDUSTRY_LINE_RE.match(ln)
            if m_ind and len(m_ind.group(1).strip()) <= 80:
                industry = m_ind.group(1).strip()
        if sector and industry:
            break

    snapshot: dict[str, Any] = {
        "ticker": ticker.strip().upper(),
        "url": url,
        "captured_at": datetime.now().isoformat(timespec="seconds"),
        "dvm_summary": " | ".join(dvm_rich or dvm_lines) or "Not detected on page text",
        "technicals_summary": " | ".join(dict.fromkeys(tech_pairs)) or "Not detected on page text",
        "ownership_summary": " | ".join(ownership_lines) or "Not detected on page text",
        "recent_triggers": trigger_lines,
        # Explicit parse status lets the zero-token guard distinguish "empty DOM"
        # from a legacy/synthetic snapshot that never carried structured fields.
        "snapshot_status": "ok" if (dvm_rich or dvm_lines or tech_pairs or ownership_lines or trigger_lines) else "empty",
    }
    if sector:
        snapshot["sector"] = sector
    if industry:
        snapshot["industry"] = industry
    m_bse = re.search(r"\bBSE\s*[:\-]\s*(\d{6})\b", body_text or "", re.I)
    if m_bse:
        snapshot["bse_code"] = m_bse.group(1)
    return _cap_snapshot_dict(snapshot, max_chars=max_chars)


def _read_sector_industry(page: Page) -> dict[str, str]:
    """Read Sector / Industry link labels directly from a Trendlyne equity page DOM."""
    try:
        js = r"""
        () => {
            const clean = (s, prefix) => (s || "").replace(/\s+/g, " ").trim().replace(prefix, "").trim();
            const out = {};
            const secEl = document.querySelector('a[href*="/equity/sector/"]');
            if (secEl) {
                const v = clean(secEl.textContent, /^sector\s*:\s*/i);
                if (v && v.length <= 80) out.sector = v;
            }
            const indEl = document.querySelector('a[href*="/equity/industry/"]');
            if (indEl) {
                const v = clean(indEl.textContent, /^industry\s*:\s*/i);
                if (v && v.length <= 80) out.industry = v;
            }
            return out;
        }
        """
        res = page.evaluate(js) or {}
        return {k: str(v).strip() for k, v in res.items() if isinstance(v, str) and v.strip()}
    except Exception:
        return {}


def _read_dvm_card_scores(page: Page) -> str:
    """Read numeric DVM scores directly from Trendlyne's top score cards (case-insensitive)."""
    try:
        js = r"""
        () => {
            const labels = [
                { key: "durability score", display: "Durability Score" },
                { key: "valuation score", display: "Valuation Score" },
                { key: "momentum score", display: "Momentum Score" },
            ];
            const out = [];
            const nodes = Array.from(document.querySelectorAll("div, span, p, h2, h3, h4"));
            for (const { key, display } of labels) {
                let matched = "";
                for (const el of nodes) {
                    if (el.offsetParent === null) continue;
                    if (el.children.length > 6) continue;
                    const txt = (el.textContent || "").replace(/\s+/g, " ").trim();
                    const low = txt.toLowerCase();
                    if (!low.startsWith(key)) continue;
                    if (txt.length > 140) continue;
                    // Search element itself first, then up to 3 ancestors
                    const candidates = [el];
                    let cur = el.parentElement;
                    for (let depth = 0; depth < 3 && cur; depth++, cur = cur.parentElement) {
                        candidates.push(cur);
                    }
                    for (const c of candidates) {
                        const cardTxt = (c.textContent || "").replace(/\s+/g, " ").trim();
                        if (cardTxt.length > 500) continue;
                        // No leading \b because Trendlyne glues text like "Valuation74.5 /100"
                        const m = cardTxt.match(/(?<!\d|\.)(\d{1,3}(?:\.\d+)?)\s*\/\s*100/);
                        if (m) {
                            matched = `${display}: ${m[1]}/100`;
                            break;
                        }
                    }
                    if (matched) break;
                }
                if (matched) out.push(matched);
            }
            return out.join(" | ");
        }
        """
        return (page.evaluate(js) or "").strip()
    except Exception:
        return ""


def _capture_snapshot_on_page(page: Page, ticker: str, stock_name: str | None = None) -> dict[str, Any]:
    """Navigate and extract a compact verified stock snapshot using an already-open page."""
    clean_ticker = ticker.strip().upper()
    resolved_url = navigate_to_stock_by_ticker(page, clean_ticker, stock_name=stock_name)
    body_text = page.inner_text("body") or ""
    snap = extract_snapshot_from_text(clean_ticker, resolved_url, body_text)
    updated = False
    dvm_cards = _read_dvm_card_scores(page)
    if dvm_cards:
        snap["dvm_summary"] = f"{dvm_cards} || {snap['dvm_summary']}"
        updated = True
    if not snap.get("sector") or not snap.get("industry"):
        sec_ind = _read_sector_industry(page)
        if sec_ind.get("sector") and not snap.get("sector"):
            snap["sector"] = sec_ind["sector"]
            updated = True
        if sec_ind.get("industry") and not snap.get("industry"):
            snap["industry"] = sec_ind["industry"]
            updated = True
    if updated:
        snap = _cap_snapshot_dict(snap, max_chars=int(config.LIMITS["max_snapshot_chars"]))
    return snap


def inspect_stock_snapshot(ticker: str, stock_name: str | None = None) -> dict[str, Any]:
    """Open a stock's Trendlyne page via autocomplete and return a compact snapshot (<=2,500 chars)."""
    with open_trendlyne_page() as page:
        return _capture_snapshot_on_page(page, ticker, stock_name=stock_name)


def _is_button_already_added(btn) -> bool:
    """Return True if watchlist button indicates the stock is already watchlisted."""
    try:
        txt = (btn.inner_text() or "").strip().lower()
        aria = (btn.get_attribute("aria-label") or "").strip().lower()
        pressed = (btn.get_attribute("aria-pressed") or "").strip().lower()
        title = (btn.get_attribute("title") or "").strip().lower()
        blob = f"{txt} {aria} {title}"
        if pressed == "true":
            return True
        if any(tok in blob for tok in ALREADY_WATCHLISTED_TOKENS):
            return True
    except Exception:
        return False
    return False


def _any_visible_locator(page: Page, selector: str):
    """Return the first actually visible element matching `selector` (skips hidden mobile duplicates)."""
    loc = page.locator(selector)
    try:
        count = loc.count()
    except Exception:
        return None
    for i in range(count):
        item = loc.nth(i)
        try:
            if item.is_visible():
                return item
        except Exception:
            continue
    return None


def _find_watchlist_modal_item(page: Page, watchlist_name: str):
    """Find a watchlist option safely inside the visible watchlist dropdown/modal (no raw quote interpolation)."""
    containers = (".dropdown-menu.wldd", "[role='dialog']", ".modal.show", ".modal-dialog")
    for c_sel in containers:
        root = _any_visible_locator(page, c_sel)
        if root is None:
            continue
        for tag in ("li.dropdown-item", "label", "li", "div[role='menuitem']", "a"):
            loc = root.locator(tag).filter(has_text=watchlist_name)
            try:
                for i in range(loc.count()):
                    cand = loc.nth(i)
                    if cand.is_visible():
                        return f"{c_sel} {tag}[has_text]", cand
            except Exception:
                continue
    for tag in ("label", "li", "div[role='menuitem']", "a"):
        loc = page.locator(tag).filter(has_text=watchlist_name)
        try:
            for i in range(loc.count()):
                cand = loc.nth(i)
                if cand.is_visible():
                    return f"{tag}[has_text]", cand
        except Exception:
            continue
    return None, None


def add_to_trendlyne_watchlist(
    ticker: str,
    watchlist_name: str | None = None,
    dry_run: bool = False,
    stock_name: str | None = None,
) -> str:
    """Idempotently add ticker to a Trendlyne watchlist via Chrome CDP.

    NOTE: This function has not yet been live-verified against Trendlyne's watchlist UI.
    Run once with --add-watchlist --dry-run and once live on a single test ticker before relying on it.
    """
    clean_ticker = ticker.strip().upper()
    target_wl = watchlist_name or config.DEFAULT_WATCHLIST

    if dry_run:
        return f"SIMULATED_DRY_RUN: Would add {clean_ticker} to '{target_wl}'"

    with open_trendlyne_page() as page:
        navigate_to_stock_by_ticker(page, clean_ticker, stock_name=stock_name)
        _save_debug_screenshot(page, f"wl_before_{clean_ticker}")

        sel_used, wl_btn = _first_visible(page, config.SELECTORS["WATCHLIST_BTN"])
        if wl_btn is None:
            shot = _save_debug_screenshot(page, f"wl_missing_btn_{clean_ticker}")
            return (
                f"FAILED: Watchlist button not found for {clean_ticker}. "
                f"Check config.SELECTORS['WATCHLIST_BTN']. Screenshot: {shot}"
            )

        if _is_button_already_added(wl_btn):
            return (
                f"ALREADY_PRESENT_UNVERIFIED_TARGET_WL: {clean_ticker} button shows added state "
                f"(selector: {sel_used}); skipping click to avoid toggling off."
            )

        wl_btn.click()
        _polite_pause(1.0, 2.0)

        # Check if a multi-watchlist modal or dropdown (.dropdown-menu.wldd) opened
        modal_sel, modal_item = _find_watchlist_modal_item(page, target_wl)
        modal_dialog_visible = any(
            _any_visible_locator(page, c_sel) is not None
            for c_sel in (".dropdown-menu.wldd", "[role='dialog']", ".modal.show", ".modal-dialog")
        )

        def _abort_unverified(code: str, detail: str) -> str:
            # Safety: always try Escape first, then best-effort screenshot, with zero clicks.
            try:
                page.keyboard.press("Escape")
            except Exception:
                pass
            shot = None
            try:
                shot = _save_debug_screenshot(page, f"wl_{code.lower()}_{clean_ticker}")
            except Exception:
                shot = None
            return f"{code}: {detail} no click performed. Screenshot: {shot}"

        if modal_item is not None:
            # Trendlyne .dropdown-menu.wldd rows use data-myaction="/relationships/remove/..." when already added
            try:
                item_html = str(modal_item.evaluate("el => el.outerHTML") or "")
            except Exception as exc:
                return _abort_unverified(
                    "FAILED_UNVERIFIED_MODAL_STATE",
                    f"could not inspect watchlist row for {clean_ticker} ({type(exc).__name__});",
                )
            if not item_html.strip():
                return _abort_unverified(
                    "FAILED_UNVERIFIED_MODAL_STATE",
                    f"watchlist row HTML was empty for {clean_ticker};",
                )
            if "/relationships/remove/" in item_html or "unwatch from this" in item_html.lower():
                page.keyboard.press("Escape")
                return f"ALREADY_PRESENT: {clean_ticker} already in '{target_wl}'"

            checkbox = modal_item.locator("input[type='checkbox']").first
            try:
                checkbox_count = checkbox.count()
            except Exception as exc:
                return _abort_unverified(
                    "FAILED_UNVERIFIED_CHECKBOX_STATE",
                    f"could not inspect checkbox for {clean_ticker} ({type(exc).__name__});",
                )
            if checkbox_count > 0:
                try:
                    already_checked = bool(checkbox.is_checked())
                except Exception as exc:
                    return _abort_unverified(
                        "FAILED_UNVERIFIED_CHECKBOX_STATE",
                        f"could not read checkbox state for {clean_ticker} ({type(exc).__name__});",
                    )
                if already_checked:
                    page.keyboard.press("Escape")
                    return f"ALREADY_PRESENT: {clean_ticker} already checked in '{target_wl}'"
            add_target = modal_item.locator("[data-myaction*='/relationships/add/']").first
            try:
                add_count = int(add_target.count())
            except Exception as exc:
                return _abort_unverified(
                    "FAILED_UNVERIFIED_MODAL_STATE",
                    f"could not inspect add target for {clean_ticker} ({type(exc).__name__});",
                )
            if add_count > 0:
                try:
                    add_visible = bool(add_target.is_visible())
                except Exception as exc:
                    return _abort_unverified(
                        "FAILED_UNVERIFIED_MODAL_STATE",
                        f"could not check add target visibility for {clean_ticker} ({type(exc).__name__});",
                    )
                if not add_visible:
                    return _abort_unverified(
                        "FAILED_UNVERIFIED_MODAL_STATE",
                        f"watchlist add target was not visible for {clean_ticker};",
                    )
                try:
                    add_target.click()
                except Exception as exc:
                    return _abort_unverified(
                        "FAILED_UNVERIFIED_MODAL_STATE",
                        f"add target click failed for {clean_ticker} ({type(exc).__name__});",
                    )
            else:
                # Only fall back to row click after positive unadded verification (no remove marker/checked box/add target).
                try:
                    modal_item.click()
                except Exception as exc:
                    return _abort_unverified(
                        "FAILED_UNVERIFIED_MODAL_STATE",
                        f"row click failed for {clean_ticker} ({type(exc).__name__});",
                    )
            _polite_pause(1.0, 1.8)

            _, save_btn = _first_visible(page, config.SELECTORS["WATCHLIST_SAVE_BTN"])
            if save_btn is not None:
                save_btn.click()
                _polite_pause(1.0, 1.8)
            action_detail = f"modal '{modal_sel}'"
        elif modal_dialog_visible:
            shot_modal = _save_debug_screenshot(page, f"wl_modal_missing_{clean_ticker}")
            page.keyboard.press("Escape")
            return (
                f"FAILED_MODAL_TARGET_NOT_FOUND: Watchlist modal opened for {clean_ticker} "
                f"but '{target_wl}' was not found (screenshot: {shot_modal})"
            )
        else:
            action_detail = f"direct button '{sel_used}'"

        # Verify toast element (avoid scanning entire body text) or refreshed button state
        toast_confirmed = False
        try:
            toast_loc = page.locator("[role='alert'], .toast, .snackbar, .notification").filter(
                has_text=re.compile(r"added|watchlist updated", re.I)
            ).first
            if toast_loc.count() > 0 and toast_loc.is_visible():
                toast_confirmed = True
        except Exception:
            pass
        if not toast_confirmed:
            _, fresh_btn = _first_visible(page, config.SELECTORS["WATCHLIST_BTN"])
            if fresh_btn is not None and _is_button_already_added(fresh_btn):
                toast_confirmed = True

        shot_after = _save_debug_screenshot(page, f"wl_after_{clean_ticker}")
        status = "ADDED" if toast_confirmed else "ADDED_UNVERIFIED"
        return f"{status}: {clean_ticker} -> '{target_wl}' via {action_detail} (screenshot: {shot_after})"


def send_summary_alert(
    report_text: str,
    title: str = "Trendlyne Research Digest",
    send_telegram: bool = True,
) -> str:
    """Save timestamped Markdown report to exports/ and optionally push to Telegram."""
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    report_path = config.EXPORTS_DIR / f"report_{timestamp}.md"
    full_report = f"# {title}\n\nGenerated: {datetime.now():%Y-%m-%d %H:%M:%S}\n\n{report_text.strip()}\n"
    report_path.write_text(full_report, encoding="utf-8")

    notes = [f"Report saved: {report_path}"]

    if not send_telegram:
        return " | ".join(notes)

    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        notes.append("Telegram skipped (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set)")
        return " | ".join(notes)

    chunk_size = int(config.LIMITS["telegram_chunk_size"])
    api_url = f"https://api.telegram.org/bot{token}/sendMessage"
    text_to_send = f"{title}\n\n{report_text.strip()}"
    chunks = [text_to_send[i : i + chunk_size] for i in range(0, len(text_to_send), chunk_size)] or [title]

    sent = 0
    for chunk in chunks:
        try:
            resp = requests.post(
                api_url,
                json={"chat_id": chat_id, "text": chunk, "disable_web_page_preview": True},
                timeout=15,
            )
            if resp.status_code == 200:
                sent += 1
            else:
                notes.append(f"Telegram HTTP {resp.status_code}")
                break
        except Exception as exc:
            # Never log token or URL containing token
            notes.append(f"Telegram error: {type(exc).__name__}")
            break

    if sent == len(chunks):
        notes.append(f"Telegram sent ({sent} msg)")
    return " | ".join(notes)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Sprint 2 standalone tools tester")
    parser.add_argument("--ticker", default="INFY", help="NSE/BSE test ticker (e.g., INFY, TCS)")
    parser.add_argument("--snapshot", action="store_true", help="Run inspect_stock_snapshot")
    parser.add_argument("--add-watchlist", action="store_true", help="Test idempotent watchlist add")
    parser.add_argument("--watchlist", default=config.DEFAULT_WATCHLIST, help="Target watchlist name")
    parser.add_argument("--dry-run", action="store_true", help="Do not click watchlist mutations")
    args = parser.parse_args()

    if args.snapshot:
        snap = inspect_stock_snapshot(args.ticker)
        print(json.dumps(snap, indent=2, ensure_ascii=False))
    if args.add_watchlist:
        print(add_to_trendlyne_watchlist(args.ticker, args.watchlist, dry_run=args.dry_run))
    if not args.snapshot and not args.add_watchlist:
        print("Pass --snapshot and/or --add-watchlist [--dry-run] --ticker INFY")
