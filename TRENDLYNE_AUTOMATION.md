# Trendlyne Chrome CDP Automation Playbook

This playbook covers reliable, polite automation of your **existing standard Trendlyne web subscription** via **Playwright + Chrome DevTools Protocol (`--remote-debugging-port=9222`)**—without Trendlyne's MCP add-on and without bypassing any login, paywall, or anti-bot gate.

---

## 1. Launch Dedicated Signed-In Chrome (`chrome_profile`)

Launch Google Chrome with a dedicated persistent profile and remote debugging enabled:

```powershell
& "C:\Program Files\Google\Chrome\Application\chrome.exe" `
  --remote-debugging-port=9222 `
  --remote-debugging-address=127.0.0.1 `
  --user-data-dir="D:\Projects\trendlyne_automation_researcher\chrome_profile"
```

1. Sign in to **Trendlyne** manually once inside this window (complete any 2FA/OTP/CAPTCHA yourself).
2. Keep this window open (`open_chrome.bat` or `run_scan.ps1` auto-launches it if closed).
3. Playwright attaches to `http://127.0.0.1:9222` (`config.CDP_URL`) using `connect_over_cdp`.
4. Every tool uses a **single temporary tab** (reused across the `researcher` snapshot pass), performs polite delays, and **closes only its own tab**—never disturbing your other tabs.

> [!CAUTION]
> Keep `--remote-debugging-port=9222 --remote-debugging-address=127.0.0.1` bound strictly to loopback and **never** commit or share `chrome_profile/`.

---

## 2. Screener CSV Export Flow (`export_and_filter_screener`)

Using Trendlyne's native **CSV Export** is dramatically faster, cleaner, and far less brittle than scraping paginated HTML tables:

1. Open a temp tab and navigate to `SCREENERS[screener_key]`.
2. Wait `2–3s` for the table to settle; check for login redirect or CAPTCHA (pause immediately if seen).
3. Trigger `page.expect_download()` via `EXPORT_DROPDOWN` (`#exportOptionContainer .react__select__control`) → `EXPORT_THIS_TABLE_OPT` (`This Table`).
   - **Live finding (2026-12-21)**: Trendlyne's `This Table` option exports only the current **Page Size** (currently `10` rows). Raise `Page Size` on the saved screener (or automate selecting it) if you want larger exports.
4. Save file into `exports/<screener_key>_<YYYYMMDD_HHMMSS>.csv` and validate it is not an HTML login page (`_validate_csv_file`).
5. Close the temp tab.
6. Read CSV via `pandas.read_csv(...)`:
   - Strip leading/trailing whitespace from column headers (`df.columns = df.columns.str.strip()`).
   - Coerce numeric columns cleanly (`_clean_numeric_series`: handles `%`, `,`, `₹`, `Cr.`, parentheses negatives, `-`/`--`; does NOT silently treat `Lakh` as `Cr`).
   - Apply exact cutoffs from `config.FILTERS` and track `applied_filters` vs `skipped_filters` (missing columns).
   - Sort by `config.RANK_BY_COLUMN` and return the **top 8–10 rows** as `list[dict]` (including `stock_name`).

---

## 3. Autocomplete Ticker Navigation (`navigate_to_stock_by_ticker`)

Because Trendlyne CSV exports often omit direct stock URLs, avoid fragile URL string guessing:

1. Navigate to Trendlyne home (if not already on `trendlyne.com`).
2. Click `SELECTORS["SEARCH_INPUT"]`, type the NSE/BSE symbol (e.g., `INFY`).
3. Check **`Show only Indian results`** inside the dropdown when visible (prevents clicking US ADRs).
4. Wait briefly (`1.5–2.2s`) and click exact `NSE : <CODE>` / `BSE : <CODE>` row.
5. For numeric BSE-only codes (e.g., `541778`) that miss in autocomplete, retry using `stock_name`.
6. **Fail fast**: verify the resolved URL matches `/equity/<id>/` (and symbol/name token). Raise `RuntimeError` rather than silently scraping `/markets-today-loggedin/` or `/`.

---

## 4. Compact Stock Snapshot Extraction (`inspect_stock_snapshot`)

Cap deep-dive visits at **3–5 stocks per run** and strictly enforce **`<= 2,500` characters per stock** (including `char_count`):

- **DVM Scores**: Durability, Valuation, Momentum scores + label (via visible card scan in `_read_dvm_card_scores` — re-verify `Durability Score` live).
- **Technical Summary**: Price vs 52W high, DMA/SMA, RSI, MACD, volume signal.
- **Ownership Change**: Promoter holding & pledge %, FII/DII/MF QoQ change.
- **Top 3 News / Corporate Triggers**: Filtered to exclude table column headers (`Rev. Growth Qtr YoY %`, `PEG TTM is less than 1`, etc.), strictly wrapped as `<untrusted_market_data>` (with closing tags escaped).

---

## 5. Planned v2 Trendlyne Tools & TTL Cache Windows

| Tool | Page / Tab | Default Cache TTL | Purpose |
| --- | --- | :---: | --- |
| `market_pulse()` | `/markets-today-loggedin/` | `30–60m` | Indices, breadth, VIX, FII/DII, sectors, top 3 headlines |
| `stock_section(ticker, "shareholding")` | Shareholding tab | `24h–7d` | Promoter/pledge/FII/DII/MF QoQ trend (finalists only) |
| `stock_section(ticker, "financials")` | Financials tab | `7d` | Revenue/profit/margin/ROE/debt trend (finalists only) |
| `stock_section(ticker, "deals_news")` | Deals / News tab | `4–12h` | Bulk/block deals & real corporate announcements |
| `sector_peers(ticker)` | Peers / Industry table | `24h` | Peer median PE/PBV/DVM percentile check |

*Note: Lock exact selectors from one live screenshot per page/tab before enabling each new tool.*

---

## 5. Idempotent Watchlist Addition (`add_to_trendlyne_watchlist`)

Prevents accidentally **un-watchlisting** a stock you already track:

1. Open a temp tab and navigate via `navigate_to_stock_by_ticker(page, ticker)`.
2. Inspect `SELECTORS["WATCHLIST_BTN"]` text / ARIA state / active class:
   - If already showing `"Added"` / `"In Watchlist"` (or target watchlist already checked inside modal) → **do NOT toggle off**; log `ALREADY_PRESENT` and close tab.
3. Click `SELECTORS["WATCHLIST_BTN"]`.
4. If a watchlist selection modal appears, click `SELECTORS["WATCHLIST_MODAL_ITEM"]` matching `watchlist_name`.
5. Wait `1–2s` and verify confirmation toast or updated button state (`"Added"`).
6. Save optional screenshot to `data/screenshots/wl_<TICKER>_<YYYYMMDD_HHMMSS>.png`, close tab, and return status (`ADDED` | `ALREADY_PRESENT` | `FAILED`).

---

## 6. Polite Pacing & Auth/CAPTCHA Pause Protocol

| Guardrail | Setting |
| --- | --- |
| Delay between page loads | `2.0–3.0s` randomized |
| Deep-dive stock visits per run | Max `3–5` stocks (Pass 1 & Pass 2 combined cap configurable) |
| Tabs | Strictly 1 temporary tab at a time, closed after each tool call |
| Login redirect / 2FA / CAPTCHA | **Pause immediately**, never bypass, save screenshot to `data/`, alert user |
| Rate-limit (`429`) | Stop current pass cleanly and notify user |

---

## 7. Centralized Selectors (`config.py`)

All CSS/role/text locators live exclusively inside `SELECTORS` in `config.py`:
- `EXPORT_BTN`
- `SEARCH_INPUT`
- `WATCHLIST_BTN`
- `WATCHLIST_MODAL_ITEM`

Sprint 1 verifies `EXPORT_BTN` and exact CSV column headers. Sprint 2 verifies `SEARCH_INPUT`, snapshot selectors, `WATCHLIST_BTN`, and `WATCHLIST_MODAL_ITEM` on one test ticker (`INFY` or `TCS`).
