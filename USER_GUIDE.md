# Operator User Guide — Pre-Checks, Daily Routine & Tool Management

> **Quick Reminder**: Research automation only — **not financial advice or auto-trading**. Zero broker orders, zero paywall/CAPTCHA bypass, and every watchlist mutation waits for your explicit `y/n` approval.

---

## Calibration Review (Phase 7, Zero LLM Tokens)

- **CLI**: default is offline/local-only: `python thesis_review.py --horizons 30 90 180 365 --as-of YYYY-MM-DD` (optional `--pool-only`, `--theses-only`, `--no-save` compute-only with zero DB/calibration/report writes, `--propose`, `--json`). To opt in to bounded read-only Upstox candle fetching with a configured token, pass `--online` (capped at `CALIBRATION_MAX_FETCH_TICKERS=100` distinct tickers per run, TTL cache, T+0 instrument map + CSV ISIN fallback; skipped tickers reported). Writes `candidate_outcomes`/`thesis_outcomes` only for OK matured rows (never downgrades existing OK rows with null/error rows), `data/calibration.json`, and `exports/thesis_review_<timestamp>.md`; never applies proposals or edits config. Future `as_of` dates are rejected.
- **UI**: **Journal & Edge** shows **Discovery Calibration** (axis IC / lens expectancy) and **Thesis Calibration & Promotion Gate** (Brier/ECE/EV IC/net expectancy, criteria, blocking reasons, stale/warnings, reliability/quantile summaries, outcomes by horizon, review-only proposals, and thesis-detail matured outcomes). The refresh button asks for confirmation and runs **local-only** by default (no network); `POST /api/calibration/refresh` accepts `allow_network=true` as explicit opt-in. Proposals never auto-apply.
- **Paper mode**: `calibration.json` stays `PRIOR_ONLY` until >=30 matured theses with Brier beating baseline and ECE <=0.10; the paper gate requires >=30 minimum and 100 full target plus all statistical criteria for `PROMOTABLE`. Flags (`ENABLE_EV_SIZING`, `DECISION_POLICY`, `ENABLE_CALIBRATED_PROBABILITIES`) are human-only edits after `PROMOTABLE` and remain OFF/legacy by default. NIFTY 500 benchmark is a price-index proxy (not official TRI).

## Automated Outcome Maturation (Phase 8)

- **CLI**: `python run_maturation.py --offline` (default; skips journal network work) or `python run_maturation.py --online` (bounded read-only Upstox fetch; token from `.env`). Options: `--as-of YYYY-MM-DD` (strict; invalid/future dates exit `2`), `--horizons 30 90 180 365`, `--no-save` (compute-only, no status/report writes), `--no-journal`, `--json`. Exit `0` on clean/partial warnings, `1` when errors are recorded.
- **What it runs**: `thesis_review.run_thesis_review` (pool + thesis outcomes, `data/calibration.json`, thesis review report) and `journal_review.run_reviews` (shared `TTLCache`, memoized per-ticker fetches across horizons, entry cap `JOURNAL_REVIEW_MAX_ENTRIES=250`, fetch cap `JOURNAL_REVIEW_MAX_FETCH_TICKERS=100`, read-only `as_of` cutoff). Offline mode with no injected fetcher records `journal.status="skipped_offline"`; missing/expired Upstox token under `--online` records `skipped_no_token`/`skipped_auth_expired` as warn-only.
- **Script/task**: `.\run_maturation.ps1 -Offline` or `.\run_maturation.ps1 -RegisterWeekdayTask` (registers `TrendlyneOutcomeMaturation`, Mon–Fri 16:15; the task runs `-Online`). Writes atomic `data/maturation_status.json` (`schema_version`, `generated_at`, `as_of`, `online`, `save`, `status` `ok|partial`, `thesis`/`journal` summaries, `warnings`, `errors`; `status_path` is returned by the Python API only), reports in `exports/`, and logs to `exports/maturation_runs.log`.
- **Safety**: zero LLM tokens; never mutates watchlists/portfolio/config; writes only outcome tables + calibration/review/status artifacts; read-only GETs unchanged. Scheduler card in **Portfolio & Auth** lists allowlisted tasks `TrendlyneBenchTracker`, `TrendlynePlatformScout`, and `TrendlyneOutcomeMaturation` (registration requires `confirm=true`).

## Valuation & Forensics (Phase 9)

- Each finalist bundle now carries deterministic `valuation` (two-stage earnings-multiple scenario model, reverse-implied growth, peer-relative PE/ROE/ROCE/growth, expected value/upside/annualized, `method`, `missing`, warnings/caveat, `INSUFFICIENT` when anchors are missing) and `forensics` (Piotroski, leverage with BFSI exemption, pledge, Sloan, Altman, negative profit, revenue/profit divergence, earnings deceleration, ROE/ROCE reversion, `missing`/coverage, `has_critical`).
- Signal Cards show `VALUATION:` and `FORENSICS:` lines with method/missing/caveat; Critic receives compact valuation/forensics; critical forensic flags hard-cap actionable picks (`VERIFY_GAP` for v3 labels, `ALERT_ONLY` for legacy; stronger cap wins over `TRACK_WAIT_FOR_ENTRY`, and `has_critical=true` fails closed even if flags are stripped). Reports include `- **Valuation**:` and `- **Forensics**:` lines; `single_stock_research.py` has full parity including callable `## Valuation & Forensics`; `journal_entries` persists additive `valuation_json`/`forensics_json` (strict bounded JSON) and Dossier/Journal endpoints expose them via existing journal rows.
- v1 valuation is explicitly an **earnings-power proxy**, not a full FCFF DCF (OCF/capex not yet reliably present); `valuation.compute_fcff_dcf` is pure-library and available once cash-flow inputs exist. Always check `status`, `missing`, `warnings`, `coverage_pct`, `confidence` before relying on a valuation. Source tags `[valuation]`/`[forensics]` are considered executed only when status is `OK`/`OK|PARTIAL`; numeric grounding is source-tag scoped (market context numbers only ground lines citing market tags).

## 1. Pre-Flight Check (Run Before Every Session)

> **1-Click Option (Recommended)**: Double-click **`setup_system.bat`** — it checks Python, `.env`, required packages, launches Trendlyne debug Chrome (`127.0.0.1:9222`), validates/refreshes your daily Upstox token via masked prompt (`upstox_auth.py`), syncs `Tracking Bench`, starts the local UI (`http://127.0.0.1:8765`), and prints a live health summary.

Or do these **4 quick checks** manually (takes ~60 seconds):

### Step 1 — Dedicated Debug Chrome (`127.0.0.1:9222`)
1. Double-click `open_chrome.bat` (or run `.\open_chrome.bat`).
2. Confirm you are **signed into Trendlyne** in that dedicated window (complete any 2FA/OTP/CAPTCHA yourself).
3. **Keep that Chrome window open** while scanning. *(Never share or commit `chrome_profile/`.)*

### Step 2 — `.env` Keys Check
Verify your local `.env` has (never paste keys into chat or git):
- `GOOGLE_API_KEY` - Commander + Analyst primary (`gemini-3.1-flash-lite`) + Critic fallback
- `GROQ_API_KEY` - Cross-provider Pre-Mortem Critic primary + Analyst fallback + Tool Smith (`openai/gpt-oss-120b`)
- `UPSTOX_ACCESS_TOKEN` — **read-only** daily token *(Upstox tokens expire daily — refresh when you see `auth_expired` in logs)*
- `TELEGRAM_BOT_TOKEN` & `TELEGRAM_CHAT_ID` — *(optional)* phone alerts

### Step 3 — Start the Local Web UI (`127.0.0.1:8765`)
Double-click `open_ui.bat` (or run `python ui_server.py --port 8765`).  
Opens **`http://127.0.0.1:8765`** strictly on loopback (`127.0.0.1`).

### Step 4 — 1-Command Health Check (PowerShell 5.1)
```powershell
Invoke-RestMethod -Uri "http://127.0.0.1:8765/api/health" -TimeoutSec 5 | ConvertTo-Json -Depth 4
```
Confirm:
- `cdp.online` is `true`
- `keys.google_configured`, `keys.groq_configured`, `keys.upstox_configured` are `true`
- `run_active` is `false`

> **Note (PowerShell 5.1)**: Do **not** use `&&` or `||` when chaining commands. Use `;` instead.

---

## 2. Daily Research Routine (Recommended Workflow)

### Step A — Zero-Token Event Radar (~11s, 0 LLM tokens, 0 watchlist writes)
Check today's `market_insights` + `rapid_results` vs Upstox V3 price action **first**:
```powershell
python event_radar.py --max-stocks 25
```
Saves `exports/event_radar_<timestamp>.md` grouped honestly into:
- **`FRESH_CATALYST_SETUP`**: Positive news/beat with contained price (`1W -3%..+7%`, healthy RSI, near/above 200 DMA) → *worth deeper research*
- **`ALREADY_PRICED_IN`**: Already rallied (`1W >= +10%`, `>= +15%` vs 50 DMA, or `RSI >= 72`) → *do not chase*
- **`SELL_THE_NEWS_RISK`**: Good news met heavy selling (`1W <= -3%` on `>= 1.5x` vol) → *distribution warning*
- **`UNPRICED_BAD_NEWS`**: Negative event/weak result while still above 50 DMA → *downside caution*

### Step B — Run the Multi-Agent Scan (Two Options)

**Option 1 — Web UI *(Recommended)*:**
1. Open **`Run Lab`** in `http://127.0.0.1:8765`.
2. Choose **Investment Timeline / Horizon**: `auto`, `swing_1w` *(3–7 trading days)*, `positional_1m` *(1–3 months)*, or `long_term` *(6–24m+)* — defensive/euphoria guardrails stay active on every horizon.
3. Leave screener on **`Auto (Commander decides from regime & mood)`** (or lock a specific screener).
4. Keep **Dry Run** and **Report Only** checked for safe exploration.
5. Click **Start Live Scan** and watch live SSE node progress.

**Option 2 — CLI:**
```powershell
# Safe dry-run scan (no watchlist clicks, saves report in exports/)
python graph.py --report-only --dry-run

# Select investment timeline / horizon explicitly
python graph.py --horizon long_term --report-only --dry-run
python graph.py --horizon positional_1m --report-only --dry-run
python graph.py --horizon swing_1w --report-only --dry-run

# Custom objective
python graph.py --report-only --dry-run --goal "Find quality long-term compounders with low debt and rising cash flows"

# Interactive mode (pauses at y/n prompt before mutating watchlists)
python graph.py --dry-run
```

> **Horizon fit note**: `long_term` has the strongest foundation (fundamentals, OCF, DVM, self-PE reset, concalls) and now prioritizes `under_valued` first. Treat `swing_1w` strictly as a pre-filter (fresh catalyst + RS + completed-bar volume + stop-loss), not a precision intraday engine.

### Step C — What to Read Honestly in Every Report (`exports/report_*.md`)
Check these **6 lines** before trusting *any* stock pick:
1. **Market Regime**: Combines Trendlyne `market_pulse` (NIFTY, breadth, VIX, FII/DII), Upstox `NIFTY50` `50/200 DMA`, **Tickertape MMI** (India `0–100`), and **CNN Fear & Greed** (US macro).
   - During **`RISK_OFF`** or **`CNN < 25`**, the defensive guardrail blocks `[BREAKOUT]` screeners and Pass 2 chasing retries. **`MMI >= 75`** (euphoria) now applies a **`0.75x` sizing multiplier** instead of hard-blocking breakouts; 2-session regime hysteresis + `VIX >= 22` crash override shape the sub-regime/playbook.
2. **Applied vs Skipped Filters**: Never assume a filter ran if it's listed under *Skipped Filters* (missing CSV column on Trendlyne).
3. **Qual/Timing & Action**:
   - `PRIORITY_WATCHLIST` → actionable high-conviction setup
   - `TRACK_WAIT_FOR_ENTRY` → strong business, wait for entry trigger (*goes to `AI_Research_Radar`*)
   - `VERIFY_GAP` / `ALERT_ONLY` → missing data, red flag, or Critic concern
   - `PASS` / `SKIP` / `NO_ACTION` → explicitly sidelined
4. **Red-Team Risk**: Independent cross-provider Critic's best argument *against* the thesis.
5. **Priced-In & Trap Guards**: Shows `ALREADY_PRICED_IN`, `SELL_THE_NEWS_RISK`, `FRESH_CATALYST_SETUP`, `UNPRICED_BAD_NEWS`, `PE_SELL_ZONE`, `LOW_VOLUME_RALLY` *(suppressed on partial intraday bars)*, `LOW_INTEREST_COVERAGE` *(non-BFSI)*, and **`CYCLICAL_PEAK_RISK`** *(flags commodity/metal/chemical peak-ROE/low-PE traps or rolling-over YoY PAT)*.
6. **Verification Guard Summary**: Lists any unverified number, invalid source tag, contradiction, skipped required filter, or hard-cap downgrade (with exact `final_action` and `gate_reasons`).

### Step C.2 — Zero-Token Cross-Source Forensic Audit (Before Real Money)
Never act on a single screener CSV alone — stale annual vs latest quarterly metrics can diverge (`COFORGE`, `SKMEGGPROD`, `SEAMECLTD`, `MANAKSTEEL`):
```powershell
# Audits latest report's finalists (Screener CSV vs financials page vs Upstox V3)
python audit_report.py --max-stocks 4

# Or audit specific tickers directly
python audit_report.py --tickers HINDZINC MANAKSTEEL SKMEGGPROD
```
Saves `exports/audit_<timestamp>.md` flagging `SOURCE_MISMATCH` (`>5%` gap) and `INCOMPLETE` (never fakes a `MATCH`).

### Step D — Approve or Decline Paused Actions (Human-in-the-Loop)
Every scan pauses at `interrupt_before=["executor"]`.
- **In UI**: Review proposed actions → click **Approve** or **Decline**.
- **In CLI**: Use the exact `--thread-id` printed at the end of the report:
  ```powershell
  python graph.py --thread-id scan_YYYYMMDD_HHMMSS --resume --dry-run
  ```
  *(Remove `--dry-run` **only** when you intentionally want to add approved picks to your live Trendlyne watchlists.)*

---

## 3. Using the Web UI Tabs (`http://127.0.0.1:8765`)

The SPA has **14 tabs** in the left navigation:

| Tab | What It's For |
| --- | --- |
| **Story Replay** | Zero-token **Executive Brief** (`Buy / Radar / Skip`, `LTP | Trigger | Stop | Size`, ablation strip, Bench pills), full step-by-step agent timeline, Verifier Guard, and HITL `y/n` gate. |
| **Discovery Desk** | Multi-lens discovery funnel (`L1` lenses / `L0` eligibility gates), lens filters (`eligible_only`), scorecard axes and coverage; backed by read-only `/api/discovery`. |
| **Market Today** | Cached regime/sub-regime + hysteresis banner + Strategy Playbook, **Alpha Signals** (all 6 Trendlyne feeds), Global Macro, Tickertape MMI / CNN F&G, 9-sector 1M rotation, ASM/GSM & NSE Events lookup. |
| **Recommended Stocks** | Latest deduplicated verdict per ticker grouped into `Priority`, `Radar`, and `Alert Only`, with `Track` and `Hide Falling Knives` filters and `LTP @ call`. |
| **Tracking Bench** | Persistent lifecycle tracker (`WAIT_FOR_ENTRY`, `PULLBACK_ZONE`, `ENTRY_READY`, `HOLDING`, `EXIT_REVIEW`, `PROFIT_REVIEW`, `STALE_REVIEW`, `ARCHIVED`) powered by completed Upstox EOD bars (`0` LLM tokens), 2-close hysteresis, corp-action/liquidity/cyclical/staleness guards, thesis pills, and `Bought / Sold / Trim / Archive / Log / Horizon / Note / Audit` confirm-gated controls. |
| **Theses & Sell State** | Thesis registry/detail (scenarios/KPIs/catalysts/invalidation/exit rules/outcomes), deterministic sell-state recommendations (`HOLD/WATCH/TRIM/EXIT/THESIS_BROKEN/TIME_STOP/ROTATE`), confirm-gated thesis actions, and read-only **Event Timeline** (`/api/events`, linked/context-only flags). |
| **Stock Dossier** | Deep view for any researched ticker: 90-day Upstox SVG sparkline, CSV metrics, cached Trendlyne sections, filings, journal/evidence history, portfolio context + analytics. |
| **Radar & Audit** | Latest saved **Event Radar** and **Cross-Source Audit** reports, plus 1-click zero-token runners (`Run Event Radar`, `Run Cross-Source Audit`). |
| **Backtest Lab** | Forensic 13.8-year leaderboard (`Gross`, `Net 1% RT`, `MaxDD`, `Avg Stks`, `Median`, `Ex-Top5%`, `Ann TO`, `Tax`, `Verdict`), `Refresh Local CSVs`, `Sync From Trendlyne`, and polite `Queue 1 Backtest`. |
| **Run Lab** | Live SSE scan runner (`Timeline / Horizon` selector, `Allow Pass 2 backup retry` opt-in, `Auto` or locked screener), single-ticker **Research This Stock**, and read-only sandbox probes (`filings`, `upstox`, `snapshot`, `delivery`, `consensus`, `insider_sast`, `buy_sell_zone`, `shareholding`). |
| **Portfolio & Auth** | Editable local `data/portfolio.json` caps, live read-only Upstox token check + masked updater, `exports/*.md` **Reports Archive**, allowlisted **Windows Task Scheduler** (`TrendlyneBenchTracker`, `TrendlynePlatformScout`, `TrendlyneOutcomeMaturation`), and **Cache Maintenance**. |
| **Curiosity & Tools** | Trendlyne **Semantic Atlas / PIT Memory / Sync Diff**, Scout memos & research backlog, **5 active promoted plugins** with `runs/hits` telemetry, tool search, prompt memory viewer, and **Staging-Only Builders** (`Tool Smith`, `Screener Builder`, `Page Profiler`, `Verify (AST+pytest)`). |
| **Journal & Edge** | Scan Quality Scorecard (`Sub-Regime`, `Ablation (PB vs Cmd)`, LLM accounting), filterable verdict history, open Radar triggers, 30/90/180/365d reviews, **Feature Attribution / Ablation / Shadow Lab**, **Discovery Calibration** (fast 30d loop), and **Thesis Calibration & Promotion Gate** (slow loop). |
| **Guide & Checklist** | Live auto-detected setup checklist (CDP, keys, Upstox, portfolio, scheduled tasks including Outcome Maturation), daily/weekly routine, and tab cheat-sheet. |

---

## 4. All 11 Live Screener URLs (Configured in `config.py`)

The Commander/playbook reads `config.SCREENER_PROFILES` (and per-screener `SCREENER_FILTERS`) to match each screener to today's market regime and mood:

| Key | Track | Regime Fit | Live Trendlyne URL |
| --- | :---: | :---: | --- |
| `quality_growth` | `long_term` | `NEUTRAL / RISK_ON / RISK_OFF` | `.../904152/ai-lt-compounders/` |
| `rel_sector_compounders` | `long_term` | `RISK_OFF / NEUTRAL` | `.../904263/ai-rel-sector-compounders/` |
| `self_pe_reset_compounders` | `long_term` | `RISK_OFF / NEUTRAL` | `.../904265/ai-self-pe-reset-compounders/` |
| `ocf_compounders_5y` | `long_term` | `RISK_OFF / NEUTRAL` | `.../904266/ai-ocf-compounders-5y/` |
| `smart_money` | `long_term` | `NEUTRAL / RISK_ON` | `.../904154/ai-smart-money-accumulation/` |
| `backup_value` *(pure BFSI)* | `long_term` | `RISK_OFF / NEUTRAL` | `.../904161/ai-lt-bfsi-quality-banks/` |
| `under_valued` | `long_term` | `RISK_OFF / NEUTRAL` | `.../865818/under-valued-stocks/...` |
| `momentum_breakout` `[BREAKOUT]` | `swing` | `RISK_ON` | `.../904153/ai-swing-breakouts/` |
| `rel_momentum_leaders` `[BREAKOUT]` | `swing` | `RISK_ON / NEUTRAL` | `.../904264/ai-rel-momentum-leaders/` |
| `rising_delivery` | `swing` | `RISK_ON / NEUTRAL` | `.../82566/rising-delivery-.../` |
| `pre_results_growth` `[BREAKOUT]` | `swing` | `RISK_ON / NEUTRAL` | `.../479184/potential-outperformers-upcoming-results.../` |

**Target Watchlists in Trendlyne**: `AI_Research_Shortlist` (`PRIORITY_WATCHLIST`), `AI_LongTerm_Core` (`LONG_TERM`), `AI_Swing_Setups` (`SWING`), `AI_Research_Radar` (`TRACK_WAIT_FOR_ENTRY`).

---

## 5. Adding, Testing & Promoting Tools

Always **search before building** so we never duplicate an existing tool:

```powershell
# 1. Check existing builtin / approved / staging tools FIRST
python tool_smith.py --find "operating cashflow margin"

# 2. Build a new Tier-A pure filter plugin for a new requirement (runs AST + pytest + real CSV smoke)
python tool_smith.py --require "Find low-debt dividend compounders with ROE >= 15"

# 3. Re-verify any staged tool against real exported CSVs
python tool_smith.py --verify cashflow_margin_expanders

# 4. Build a new Tier-B read-only live web/JSON connector from an allowlisted HTTPS URL
python page_profiler.py --name insider_trades --url "https://trendlyne.com/equity/group-insider-trading-sast/" --ttl-hours 6

# 5. Build preset Trendlyne screener bundles
python screener_builder.py --preset all --offline
```

### Safe Promotion Gate (`tl_tools/staging/` → `tl_tools/approved/`)
Once a tool is promoted, `tl_tools/loader.py` **automatically discovers, AST-rechecks, runs it on future scans, tracks usage, and computes multi-tool consensus** — zero core code edits needed.

```powershell
python tool_promoter.py --list
python tool_promoter.py --check rel_sector_compounders
python tool_promoter.py --promote rel_sector_compounders   # asks explicit y/n
```

**Risk Tiers**:
- **`TIER_A_PURE_FILTER`**: Pure deterministic Python math (zero browser, zero network).
- **`TIER_B_LIVE_CONNECTOR`**: Allowlisted HTTPS read-only web/JSON connector (`read_only_fetch.py`). Always requires explicit human `y/n`.
- **`TIER_C_BLOCKED`**: Failed static AST security check — never promotable.

**Promoted & active in `tl_tools/approved/` (5 plugins — auto-executed on every scan when signature columns exist)**:
- `cashflow_margin_expanders`, `debt_reduction_rerating`, `ocf_compounders_5y`, `rel_sector_compounders`, `self_pe_reset_compounders` (promoted copies may still appear under `tl_tools/staging/` because promotion copies allowlisted files).

**Still awaiting your `y/n` in `tl_tools/staging/` (`14` folders)**:
- *Tier A (11)*: `lt_bfsi_quality`, `lt_compounders`, `pe_pbv_buy_zone_quality`, `pead_earnings_drift_alpha`, `rel_magic_quality`, `rel_momentum_leaders`, `rel_zulu_garp`, `risk_adjusted_momentum_pro`, `smart_delivery_insider`, `smart_money_accumulation`, `swing_breakouts`
- *Tier B (3)*: `events_calendar`, `insider_trades`, `sector_analysis`

---

## 6. Weekly Maintenance & Real Edge Tracking

### On-Demand Single-Stock Research (`single_stock_research.py`, click-only)
Runs the same deterministic guards, `asm_gsm`, `upcoming_events`, `sector_rotation`, `book_context`, Upstox V3 technicals, filings, deterministic **valuation/forensics** (with critical-forensic caps even in deterministic mode), Analyst/Critic, verifier, and deterministic vol/drawdown sizing for **one** ticker (also triggered via the UI **Research This Stock** button):
```powershell
python single_stock_research.py HINDZINC --horizon long_term
python single_stock_research.py HINDZINC --horizon long_term --no-llm
```

### Persistent Tracking Bench (`bench_tracker.py`, 0 LLM tokens)
Stop guessing entries in one-shot scans — track vetted `A/B` ideas across weeks until completed EOD candles hit entry or exit rules (**`21/21` live Upstox coverage** via CSV ISIN fallback for both `NSE_EQ` and `BSE_EQ|<ISIN>`, plus `21/21` real Trendlyne sectors):
```powershell
python bench_tracker.py --sync                  # auto-enroll vetted A/B picks from journal.db (cap 40)
python bench_tracker.py --check --list          # EOD Upstox check (2-close hysteresis, 0 Trendlyne hits)
python bench_tracker.py --check --telegram      # ping Telegram only on real state transitions
python bench_tracker.py --buy HINDZINC --price 532.95
python bench_tracker.py --sell HINDZINC --price 610
python bench_tracker.py --archive HINDZINC
```
Scheduled as Windows task **`TrendlyneBenchTracker`** (Mon–Fri `16:00`, `run_bench.ps1 -Telegram`).

### Situational-Awareness Guards (All Deterministic, 0 Extra LLM Calls)
- **Market Context Brief**: IST date/session/results-season header, NIFTY50/SENSEX A/D breadth, Upstox `india_vix` (+5D chg), FII/DII, 4 broad cap indices, 9-sector 1M rotation, `global_macro` (`USDINR`, `BRENT`, `US10Y`, `DXY`, `GOLD`, `SP500`), MMI/CNN, and 52W extremes.
- **Red-Flag Guards**: `ASM_GSM_SURVEILLANCE` (`asm_gsm_guard.py`, `803` tickers), `BINARY_EVENT_NEAR` (`upcoming_events.py`, official NSE `/api/event-calendar`, `<=7d`), `SECTOR_HEADWIND` (using snapshot `sector`/`industry` fallback), `SECTOR_CROWDING` (`>=3` active bench tickers in same sector), `LOW_LIQUIDITY` (`<2.0 Cr/day` warn / `<0.5 Cr/day` crit), `EXTREME_VOLATILITY` (`ATR14 >= 5%` or 20d gap-down `<= -8%`), `CYCLICAL_PEAK_RISK`, `QTR_DECEL_WARNING`.
- **Deterministic Position Sizing**: Pure Python volatility/drawdown sizing (`0.75%` illustrative risk unit ÷ stop distance, `RISK_OFF 0.5x`, warning multipliers, `MMI >= 75` `0.75x` euphoria multiplier, optional portfolio drawdown/sector/cash caps, tier-consistent weight clamping; LLMs never guess `size_tier`).
- **Valuation/Forensics & Grounding Guard**: `valuation`/`forensics` computed per finalist, exposed in Signal Cards/reports/Dossier; verifier uses source-tag scoped numeric grounding (market/macro numbers ground only lines citing market tags; market context is numeric-only with timestamps/free text stripped) and fail-closed critical-forensic cap precedence. `[valuation]`/`[forensics]` tags are valid only when computation status is `OK`/`OK|PARTIAL`.

### Offline Backtest Lab (`backtest_lab.py`, 0 LLM tokens)
Audit Trendlyne backtests honestly (slippage, turnover, `LTCG`/`STCG`, `<₹50` liquidity, `2013–2019` vs `2020+`):
```powershell
python backtest_lab.py --analyze-local          # 0 browser hits — analyzes exports/backtest_*.csv
python backtest_lab.py --fetch-all              # read-only sync of completed runs & blocked fields
python backtest_lab.py --run under_valued --freq 12M --group MIDCAP
```

### Check Forward Outcomes (0 LLM tokens)
Once picks reach `30 / 90 / 180 / 365` days in `data/journal.db`, score real returns vs the NIFTY 500 price-index proxy:
```powershell
python journal_review.py --horizons 30 90 180 365
python thesis_review.py --horizons 30 90 180 365 --as-of YYYY-MM-DD   # local-only unless --online
python run_maturation.py --offline                                   # combined + data/maturation_status.json
```
`journal_review.run_reviews` shares a TTL cache, memoizes per-ticker fetches across horizons, and bounds work via `JOURNAL_REVIEW_MAX_ENTRIES=250` / `JOURNAL_REVIEW_MAX_FETCH_TICKERS=100`. The scheduled Windows task **`TrendlyneOutcomeMaturation`** (Mon–Fri 16:15) runs `run_maturation.ps1 -Online` (bounded read-only). Check registration with:
```powershell
Get-ScheduledTask -TaskName "TrendlyneOutcomeMaturation" | Get-ScheduledTaskInfo
```
> Until matured outcomes exist (`calibration.json` `PRIOR_ONLY`, paper gate `PAPER_ONLY`, flags OFF), treat the system as a **disciplined research & trap-avoidance funnel**, not proven alpha.

### Platform Scout (Weekly Curiosity & Audit)
Scheduled in Windows Task Scheduler as **`TrendlynePlatformScout`** (**Sundays at 10:00 AM**, `-Dynamic -StageTop 1`).  
Run manually anytime:
```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\run_scout.ps1 -Dynamic -StageTop 1
```
Inspect scheduled job status:
```powershell
Get-ScheduledTask -TaskName "TrendlynePlatformScout" | Get-ScheduledTaskInfo
```

### 13.8-Year Trendlyne Backtest Reference (`2013-03-01` → `2026-12-18`, Quarterly, vs `NIFTY500` `+426.02%`)

| Screener | Universe | Cumulative | CAGR | Win / Loss | Max Drawdown | Avg Stocks / Qtr | Cash Qtrs |
| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`under_valued` (`#865818`)** | `SMALLCAP` (12M, `#600327`) | — | `44.37%` *(43.55% net)* | `66.7%` | `3.6%` | `6.4` | `2 / 14` |
| **`under_valued` (`#865818`)** | `All NSE` (12M, `#600194`) | — | `29.13%` *(28.14% net)* | `59.3%` | `64.9%` | `18.4` | `0 / 14` |
| **`under_valued` (`#865818`)** | `All NSE` | `+4,621.10%` | `32.20%` | `436 / 286` (`60.4%`) | `69.85%` | `19.91` | `0 / 55` |
| `under_valued` (`#865818`) | `NIFTY500` | `+2,353.10%` | `26.08%` | `51 / 29` (`63.8%`) | `51.46%` | `2.00` | `13 / 55` |
| `quality_growth` (`#904152`) | `NIFTY500` | `+1,010.31%` | `19.05%` | `60 / 31` (`65.9%`) | `82.22%` | `3.68` | `11 / 55` |
| **`quality_growth` (`#904152`)** | `All NSE` | `+701.04%` | `16.26%` | `234 / 240` (`49.4%`) | `69.97%` | `19.48` | `1 / 55` |

> **Honest caveats**:
> - **`SMALLCAP 12M #600327` (`43.55%` net / `3.6%` DD) has proven survivorship/lookahead bias**: year-by-year overlap shows Trendlyne filtered 2013–2025 picks using *today's* 2026 surviving smallcaps (dropping losers that blew up and dodging COVID in cash). Trust **`All NSE 12M #600194`** (`28.14%` net, `64.9%` DD) far more, and still haircut to `~15–22%` realistic expectations with steep drawdowns.
> - Haircut `All NSE` headlines for microcap slippage, circuits, and STCG taxes; never concentrate 100% into 1–2 qualifying names, and watch for `CYCLICAL_PEAK_RISK`.
> - The remaining 9 configured screeners cannot backtest directly on Trendlyne due to non-backtestable fields (e.g. `Relative returns vs Nifty500`, `Industry PE`, `PE 3/5/10Yr Avg`, `MF 3M%`, `Dividend yield 1yr %`, `Gross/Net NPA`).

### Offline Verification Suite (After Any Code Edit)
```powershell
python -m pytest -q
```
Expected baseline: **`725 passed, 2 warnings`** (covers `tests/` and `tl_tools/approved/`). Follow [TESTING_STRATEGY.md](TESTING_STRATEGY.md) for any coding changes.

### Horizon Modes & Core Universe (2026-12-30)
- **`auto` (default)** / **`long_term`**: Core LTCG compounder/value screens (`quality_growth`, `ocf_compounders_5y`, `rel_sector_compounders`, `self_pe_reset_compounders`, BFSI `backup_value`), wide stops (`8–25%`), Grade-A pullbacks protected on `CORE_WATCH`.
- **`multibagger`**: 12–36M+ small/mid-cap seeds (`₹500–20,000 Cr`, `ROCE/ROE >= 18%`, clean forensics, base-rate warning).
- **`swing_1w`** / **`positional_1m`** *(opt-in)*: Stricter liquidity (`ADV >= ₹10 Cr/d` / `₹5 Cr/d`) and STCG-aware R:R hurdles (`>= 2.5` / `>= 2.0`).
- **`event_1d`**: Diagnostic Event & Risk Desk only (**no buy calls**).
- **14-day hard-block cooldowns**: `tl_tools/core/universe.py` deprioritizes recently blocked names (`LOW_LIQUIDITY`, `ASM_GSM_SURVEILLANCE`, `FORENSIC_ACCRUAL_RISK`, `CORP_ACTION_SUSPECT`) from daily snapshot slots.

### One-Click Full Analysis (`http://127.0.0.1:8765`)
Click **`Run Full Analysis`** at the top of the left sidebar (visible on every tab) after **`16:00 IST`** on trading days. It runs strictly in safe **`dry_run=True` + `report_only=True`** mode (zero Trendlyne watchlist writes):
1. Pre-flight checks (`Chrome CDP`, keys, Upstox session bar)
2. Refreshes public feeds + Trendlyne pulse + all 6 Alpha Signals
3. Exports CSVs (**2-screener opportunity union** + Stage-1 Upstox pre-screen `ACTIVE_SETUP`/`REVERSAL_WATCH` + 3-day freshness rotation + top-1 material BSE/NSE PDF excerpt + `delivery`/`consensus`/`insider_sast`)
4. Saves Markdown report + `journal_entries` + `scan_quality` ablation columns + syncs **Tracking Bench**
5. Clears UI caches, updates `System Status`, and opens **Story Replay → Executive Brief**

### Dashboard Tabs Quick Reference (14 Tabs)
- **Story Replay**: Zero-token **Executive Brief** card (`Buy / Radar / Skip`, `LTP | Trigger | Stop | Size`, ablation strip, clickable **Tracking Bench** pills), full agent timeline, Verifier Guard, and HITL `y/n` gate.
- **Discovery Desk**: Lens/eligibility funnel and scorecard axes from `/api/discovery` (multi-lens discovery + L0 gates).
- **Market Today**: Live cached regime (`sub_regime` + `Hysteresis Pending` banner), `Strategy Playbook`, **`Alpha Signals`** card (`F&O Participants OI`, `Equi-Weighted Sector Breadth`, `Industry Earnings Breadth`, `Market Insider/SAST`, `Discover` Risks/Catalysts, `Broker Upgrades/Downgrades`), Global Macro, Tickertape MMI / CNN F&G, 9-sector 1M rotation, ASM/GSM & NSE Events lookup.
- **Recommended Stocks**: Deduplicated latest actionable picks only (shows `LTP @ call` vs trigger; stale `SKIP`/`NO_ACTION` downgrades excluded).
- **Tracking Bench**: Lifecycle tracker with thesis pills and confirm-gated `Bought / Sold / Trim / Archive / Log / Horizon / Note / Audit` actions.
- **Theses & Sell State**: Thesis registry/detail, sell-state recommendations, confirm-gated thesis actions, and read-only **Event Timeline**.
- **Stock Dossier**: Deep ticker view (sparkline, CSV metrics, sections, filings, journal/evidence history, portfolio analytics).
- **Radar & Audit**: Saved Event Radar/Cross-Source Audit reports and zero-token runners.
- **Backtest Lab**: Forensic 13.8Y table + verbatim copy-pasteable Twin 1–3 queries.
- **Run Lab**: Custom SSE scans (with unchecked **`Allow Pass 2 backup retry`** opt-in), Single-Stock Deep Research, and Read-Only Sandbox (`delivery`, `consensus`, `insider_sast` included).
- **Portfolio & Auth**: Editable local `data/portfolio.json` caps, live read-only Upstox token check + masked updater, `exports/*.md` Reports Archive, allowlisted **Windows Task Scheduler** (`TrendlyneBenchTracker`, `TrendlynePlatformScout`, `TrendlyneOutcomeMaturation`), and **Cache Maintenance**.
- **Curiosity & Tools**: Trendlyne **Semantic Atlas / PIT Memory / Sync Diff**, `Verify (AST+pytest)` per staged tool, `tool_smith` reuse-first search, Trendlyne catalog search, Prompt Memory viewer, and **Staging-Only Builders**.
- **Journal & Edge**: **`Scan Quality Scorecard`** (incl. `Sub-Regime`, `Ablation (PB vs Cmd)`, LLM calls/attempts, and reported tokens or honest `n/a`), Open Radar triggers, Journal history, **Feature Attribution / Ablation / Shadow Lab**, **Discovery Calibration** (fast loop), and **Thesis Calibration & Promotion Gate** (slow loop).
- **Guide & Checklist**: Live auto-detected setup checklist (CDP, keys, Upstox, portfolio, scheduled tasks including Outcome Maturation), daily/weekly routine, and tab cheat-sheet.

### Optional Real Portfolio Caps (`data/portfolio.json`)
Copy [portfolio.example.json](portfolio.example.json) to `data/portfolio.json` (gitignored) with your real `total_capital_inr`, `cash_pct`, `current_drawdown_pct`, and `holdings` to activate deterministic drawdown, sector-concentration, cash-floor, max-position, and single-stock add-on caps across both daily scans and **Research This Stock**.

---

## 7. Quick Troubleshooting

| Symptom | Fix |
| --- | --- |
| `cdp.online: false` | Run `open_chrome.bat`, confirm port `9222` Chrome window is open. |
| `[AUTH_PAUSED]` / login redirect / CAPTCHA | Sign into Trendlyne manually inside the debug Chrome window (never bypass). |
| `[upstox] status=auth_expired` | Refresh `UPSTOX_ACCESS_TOKEN` in `.env` (tokens expire daily). |
| `Skipping filter 'max_pe'` / `'min_valuation_score'` | All 11 configured screeners now export `skipped=[]`; if a *new* screener warns, add `PE TTM` and `Trendlyne Valuation Score` display columns inside Trendlyne (`verifier.py` downgrades picks when required filters skip). |
| `run_maturation.py` exits `2` / status `partial` | `--as-of` must be a valid `YYYY-MM-DD` not in the future; `partial` means an error was recorded (inspect `errors` in `data/maturation_status.json` or CLI output). |
| Outcome maturation task not registered | Run `.\run_maturation.ps1 -RegisterWeekdayTask` or register `TrendlyneOutcomeMaturation` from **Portfolio & Auth** (requires `confirm=true`). |
| UI feels stale after code changes | `ui_server.py` sends `Cache-Control: no-store` on `/` and `/static/*` (`?v=20261231b`); restart `ui_server.py` if Python changed and press `Ctrl+Shift+R`. |
| `run_scout.ps1` blocked by ExecutionPolicy | Run with `-ExecutionPolicy Bypass` (exact command shown above; same for `run_maturation.ps1`). |
| Git safety check before pushing/committing | Run `git status --short`; **never** commit `.env`, `chrome_profile/`, `data/`, `exports/`, or `*.db`. |
