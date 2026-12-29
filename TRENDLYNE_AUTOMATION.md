# Trendlyne Chrome CDP Automation Playbook

> **Current baseline (2026-12-30)**: **`725 passed, 2 warnings`** offline `pytest` (commit `6c74898`); read-only Trendlyne automation includes 11 configured screeners (`CORE_LONG_TERM_SCREENERS` vs `OPT_IN_TACTICAL_SCREENERS`), 10 finalist `stock_section` readers, 6 alpha feeds (`group_insider` deduplicates + filters `< ₹1 Cr` noise), `1,200`-char BSE/NSE PDF excerpts, 14d hard-block cooldowns, and the valuation/forensics + maturation pipeline documented in [ARCHITECTURE.md](ARCHITECTURE.md) and [SYSTEMATIC_RESEARCH_DESK_PLAN.md](SYSTEMATIC_RESEARCH_DESK_PLAN.md).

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
   - **Live finding**: Trendlyne's `This Table` option exports only the current **Page Size**; older `Page Size: 10` exports were truncated. Saved screeners should use **`Page Size: 50`**, and `export_and_filter_screener_with_meta` / two-screener union request up to `max_rows=50` (10-row exports raise a `Data Gaps` warning and legacy-truncation telemetry). Check `truncated_reports_pct` in the Scan Quality scorecard.
4. Save file into `exports/<screener_key>_<YYYYMMDD_HHMMSS>.csv` and validate it is not an HTML login page (`_validate_csv_file`).
5. Close the temp tab.
6. Read CSV via `pandas.read_csv(...)`:
   - Strip leading/trailing whitespace from column headers (`df.columns = df.columns.str.strip()`).
   - Coerce numeric columns cleanly (`_clean_numeric_series`: handles `%`, `,`, `₹`, `Cr.`, parentheses negatives, `-`/`--`; does NOT silently treat `Lakh` as `Cr`).
   - Apply per-screener `SCREENER_FILTERS` (fallback `config.FILTERS`) and track `applied_filters` vs `skipped_filters` (missing columns); raw rows are preserved for the Evidence Lake.
   - Sort by rank preset (`rank_candidates`, whitespace/alias-normalized) and keep filtered candidates + raw pool for the Stage-1 Upstox pre-screen / 2-screener union. `BSE_ONLY` rows are tagged (non-blocking) rather than silently dropped.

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

## 5. Live Read-Only Tools & TTL Cache Windows

| Tool | Source / Page | Default Cache TTL | Status |
| --- | --- | :---: | --- |
| `market_pulse()` | `/markets-today-loggedin/` | `30m` | Live-verified |
| `upstox_technicals(isin)` | Upstox V3 historical candles (`GET`) | `6h` (map `7d`) | Live-verified |
| `nse_announcements(ticker, bse_code)` | BSE public JSON (45d) → NSE fallback + top-1 material PDF excerpt | `6h` | Live-verified (finalists only) |
| `global_macro()` | Public Yahoo Finance chart JSON (`USDINR`, `BRENT`, `US10Y`, `DXY`, `GOLD`, `SP500`) | `1h` | Live-verified (0 Trendlyne pages) |
| `external_sentiment()` | Tickertape MMI + CNN Fear & Greed public JSON | `1h` | Live-verified (0 Trendlyne pages) |
| `asm_gsm_guard()` | Trendlyne ASM/GSM active surveillance list (~800 tickers) | `24h` | Live-verified |
| `upcoming_events()` | Official NSE `/api/event-calendar` JSON | `6h` | Live-verified |
| `nse_corporate_actions()` | Official NSE corporate-actions JSON | `24h` | Live-verified (large-gap verification) |
| `stock_section(url, "shareholding")` | `/equity/share-holding/<id>/<T>/latest/<slug>/` | `24h` | Live-verified |
| `stock_section(url, "monthly_mf")` | `/equity/monthly-mutual-fund-share-holding/<id>/<T>/latest/<slug>/` | `24h` | Live-verified (filters arbitrage funds) |
| `stock_section(url, "financials")` | `/fundamentals/financials/<id>/<T>/<slug>/` | `7d` | Live-verified (YoY + absolute Rs Cr levels) |
| `stock_section(url, "deals")` | `/equity/bulk-block-deals/<T>/<id>/<slug>/` | `12h` | Live-verified (skips intraday flips) |
| `stock_section(url, "buy_sell_zone")` | `/tools/buy-sell-zone/<id>/<T>/<slug>/` | `24h` | Live-verified |
| `stock_section(url, "research_reports")` | `/research-reports/stock/<id>/<T>/<slug>/` | `24h` | Live-verified (broker targets/recos) |
| `stock_section(url, "corporate_actions")` | `/equity/corporate-actions/<T>/<id>/<slug>/` | `7d` | Live-verified (bonus/split/dividend) |
| `stock_section(url, "delivery")` | `/equity/delivery-analysis/<id>/<T>/<slug>/` | `24h` | Live-verified (2026-12-28) |
| `stock_section(url, "consensus")` | `/equity/consensus-estimates/<id>/<T>/<slug>/` | `24h` | Live-verified (2026-12-28) |
| `stock_section(url, "insider_sast")` | `/equity/insider-trading-sast/all/<T>/<id>/<slug>/` | `24h` | Live-verified (`180d` recency guard) |
| `trendlyne_alpha()` (`participants_oi`) | `/futures-options/reports/participants-wise-oi/` | `6h` | Live-verified |
| `trendlyne_alpha()` (`industry_results`) | `/dashboard/results/industry/` | `24h` | Live-verified |
| `trendlyne_alpha()` (`broker_actions`) | `/research-reports/recent-upgrades/` + downgrades | `6h` | Live-verified |
| `trendlyne_alpha()` (`discover_alerts`) | `/discover/` alert feed parser (risk alerts + fresh catalysts) | `4h` | Live-verified |
| `trendlyne_alpha()` (`group_insider`) | `/equity/group-insider-trading-sast/` | `6h` | Live-verified |
| `trendlyne_alpha()` (`equi_sector_breadth`) | `/equity/sector-bullish-bearish-breadth/equi-weighted/` | `6h` | Live-verified |
| `superstars_feed()` | `/portfolio/superstar-shareholders/index/` | `7d` | Live-verified (12 active moves) |
| `swot_checklist()` (SWOT/checklist + concalls) | Trendlyne SWOT/checklist & concall pages | `24h` / `7d` | Live-verified (Track B) |
| `discover_bank()` | Parameterized `/discover/?search_phrase=` queries | `4h` | Live-verified (Track B) |
| `stock_notes()` | HITL thesis mirror `/member/diary/modal/...` | dry-run default | HITL-gated (`confirm=False` default) |
| `market_events()` (`market_insights`) | `/market-insights/` | `2h` | Live-verified (25 items, filters `Forecaster` hype) |
| `market_events()` (`rapid_results`) | `/rapid-results/all/` | `4h` | Live-verified (15 quarterly YoY/QoQ cards) |
| `market_events()` (`conference_calls`) | `/conference-calls/` | `6h` | Live-verified (12 unlocked transcript/PDF cards) |
| `market_events()` (`corp_announcements`) | `/my-trendlyne/corporate-announcements/` | `4h` | Live-verified (12 watchlist filing cards) |
| `market_events()` (`recommended`) | `/my-trendlyne/recommended/` | `4h` | Live-verified (2 editorial blog cards) |
| `sector_analysis` *(staged, Tier B)* | `/equity/sector-industry-analysis/sector/day/` | `2h` | Auto-built by `page_profiler.py` (11 live sectors) |
| `insider_trades` *(staged, Tier B)* | `/equity/group-insider-trading-sast/` | `6h` | Auto-built by `page_profiler.py` (9 live SAST/insider rows) |
| `events_calendar` *(staged, Tier B)* | `/equity/calendar/all/all/` | `4h` | Auto-built by `page_profiler.py` (8 live corporate events) |

### Live Custom Screener Creator Notes (`create-screener/1/`, Verified 2026-12-23)
- **DOM**: `#manual-mode`, `textarea.editor`, `#parameter-search-field`, `button.run-query-btn` (`PREVIEW RESULTS`), `button.tl-btn-green` (`SAVE SCREENER`).
- **Syntax**: Use uppercase `AND` / `OR` and single `=` for equality.
- **Null gotcha**: Avoid `GSM stage = 0` or `ASM Long term stage = 0` inside Trendlyne query strings — clean stocks are stored as `NULL`, so `= 0` wipes out results (`6` and `0` matches). Export them as CSV columns instead.
- **Exact upstream spellings**: Preserve verbatim spellings from `data/trendlyne_params_india.json` (e.g., `Operting Profit Margin Annual %`, `MF holding change 3Month%`).
- **Live-verified queries**: All 4 core presets (`lt_compounders`, `lt_bfsi_quality`, `swing_breakouts`, `smart_money_accumulation`), all 8 custom relative-value/popular-inspired presets (`rel_sector_compounders`, `rel_zulu_garp`, `rel_magic_quality`, `rel_momentum_leaders`, `smart_delivery_insider`, `self_pe_reset_compounders`, `ocf_compounders_5y`, `debt_reduction_rerating` — all `25+` live preview rows), and all 5 Scout curiosity queries (`pe_pbv_buy_zone_quality`, `cashflow_margin_expanders`, `insider_mf_early_conviction`, `broker_upgrade_rs_leaders`, `golden_cross_delivery_swing`) returned `11–25+` preview results cleanly.

---

## 6. Idempotent Watchlist Addition (`add_to_trendlyne_watchlist`)

Prevents accidentally **un-watchlisting** a stock you already track:

1. Open a temp tab and navigate via `navigate_to_stock_by_ticker(page, ticker)`.
2. Click `button[title='Add to watchlist']` (verified: exactly 1 visible button on `INFY` and `VISAKAIND`).
3. Inspect the **visible** `.dropdown-menu.wldd` popover (using `_any_visible_locator()` to skip hidden mobile duplicate nodes in DOM order) or `[role='dialog']`/`.modal.show`.
4. If the target watchlist is found inside the popover/modal, check whether it's already checked; otherwise click it and verify toast/button state.
5. If the popover opens but `watchlist_name` does not exist yet → press `Escape`, save screenshot, and return `FAILED_MODAL_TARGET_NOT_FOUND` (verified live on `INFY` 2026-12-23 when only `Default Watchlist` existed).
6. Save optional screenshot to `data/screenshots/wl_*.png`, close tab, and return status.

---

## 7. Polite Pacing & Auth/CAPTCHA Pause Protocol

| Guardrail | Setting |
| --- | --- |
| Delay between page loads | `2.0–3.0s` randomized |
| Deep-dive stock visits per run | Max `3–5` stocks (Pass 1 & Pass 2 combined cap configurable) |
| Tabs | Strictly 1 temporary tab at a time, closed after each tool call |
| Login redirect / 2FA / CAPTCHA | **Pause immediately**, never bypass, save screenshot to `data/`, alert user |
| Rate-limit (`429`) | Stop current pass cleanly and notify user |

---

## 8. Centralized Selectors (`config.py`)

All CSS/role/text locators live exclusively inside `SELECTORS` in `config.py`:
- `EXPORT_DROPDOWN` / `EXPORT_THIS_TABLE_OPT` / `EXPORT_BTN`
- `SEARCH_INPUT`
- `WATCHLIST_BTN` / `WATCHLIST_MODAL_ITEM` / `WATCHLIST_SAVE_BTN`

Verified live workflow: CSV export via `This Table` (use `Page Size: 50`), autocomplete navigation with strict `/equity/<id>/` URL verification, snapshot DVM/technical/ownership extraction, visible-only `.dropdown-menu.wldd` watchlist detection with `/relationships/remove/` guard, and DOM fail-closed watchlist adds (zero fallback clicks). For a new or changed page, probe with `python page_profiler.py` into `tl_tools/staging/<name>/` only (never auto-promoted).
