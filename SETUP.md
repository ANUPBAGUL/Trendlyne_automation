# Fresh-Clone Setup & Onboarding Guide (Human + Coding Agent)

Welcome! This guide gets a **brand-new Windows 10/11 machine** from `git clone` to a working, safe, ₹0 local multi-agent Indian equity research desk — written so **both you and your coding agent** can understand the entire repository in 5 minutes.

> [!IMPORTANT]
> **Research Assistant Only — Not Financial Advice & Zero Auto-Trading.**
> No broker order endpoints are used. Upstox integration is strictly read-only daily candles (`GET`). Every Trendlyne watchlist addition is paused behind an explicit human `y/n` gate (`interrupt_before=["executor"]`). Never bypass login, 2FA, CAPTCHA, or paywalls.

---

## 1. Prerequisites (Free)

| Requirement | Notes |
| --- | --- |
| **Windows 10/11** | Scripts use Windows PowerShell 5.1 & `.bat` launchers (no hardcoded user paths). |
| **Python 3.11 or 3.12** | Check `"Add python.exe to PATH"` during install. |
| **Google Chrome** | Standard install at `C:\Program Files\Google\Chrome\Application\chrome.exe`. |
| **Trendlyne Account** | Standard web login (no MCP add-on required). |
| **Google AI Studio Key** *(free)* | For `commander` / primary `analyst` / `critic` (`gemini-3.1-flash-lite`). |
| **Groq API Key** *(free)* | Fallback `analyst` / `critic` + Tool Smith (`openai/gpt-oss-120b`). |
| **Upstox Access Token** *(optional, free)* | Read-only V3 daily candles (DMA/RSI/MACD/RS, India VIX, `avg_tv_cr_20d`, `atr_14_pct`, 9-sector rotation). Expires daily. |
| **Telegram Bot** *(optional, free)* | Receives report digests & Tracking Bench transition alerts. |

---

## 2. Step-by-Step Fresh Install (PowerShell)

```powershell
# 1. Clone the repository
git clone https://github.com/ANUPBAGUL/Trendlyne_automation.git
cd Trendlyne_automation

# 2. (Recommended) Create & activate a virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 3. Install dependencies & Chromium binary
python -m pip install -r requirements.txt
python -m playwright install chromium

# 4. Create your local .env from the template (NEVER commit .env!)
Copy-Item .env.example .env
notepad .env
```

Fill in `.env` (only `GOOGLE_API_KEY` and `GROQ_API_KEY` are needed to start; `UPSTOX_ACCESS_TOKEN` and `TELEGRAM_*` are optional):

```env
GOOGLE_API_KEY=your_google_ai_studio_key
GROQ_API_KEY=your_groq_api_key
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
UPSTOX_ACCESS_TOKEN=
```

> **Verify offline tests work immediately (0 API keys, 0 browser needed):**
> ```powershell
> python -m pytest -q
> ```
> Expected baseline: **`672 passed, 2 warnings`** (workspace and clean clone).

---

## 3. First-Time Browser, Trendlyne & Upstox Setup

### Option A — One-Click Launcher (Recommended)
Double-click **`setup_system.bat`** (or run `.\setup_system.bat` in PowerShell). It automatically:
1. Checks Python, `.env`, and required packages.
2. Starts a dedicated local debug Chrome window on `127.0.0.1:9222` using `chrome_profile/`.
3. Checks/prompts for your read-only Upstox V3 token (`python upstox_auth.py --check` / `--oauth`).
4. Syncs `Tracking Bench` (`bench_tracker.py --sync`).
5. Starts the local dashboard (`http://127.0.0.1:8765`) and opens it in your browser.

### Manual Trendlyne Setup (Do Once)
1. **Sign into Trendlyne** manually inside the `Trendlyne Debug Chrome` window (cookies persist inside gitignored `chrome_profile/`).
2. **Create these 4 watchlists** in your Trendlyne account (if you plan to approve watchlist adds):
   - `AI_Research_Shortlist` (`PRIORITY_WATCHLIST`)
   - `AI_LongTerm_Core` (`LONG_TERM`)
   - `AI_Swing_Setups` (`SWING`)
   - `AI_Research_Radar` (`TRACK_WAIT_FOR_ENTRY`)
3. **Optional — Real Portfolio Caps (`data/portfolio.json`)**: Copy [portfolio.example.json](portfolio.example.json) to `data/portfolio.json` (gitignored) and enter your real `total_capital_inr`, `cash_pct`, `current_drawdown_pct`, and `holdings` so deterministic sizing enforces drawdown, sector, cash-floor, and max-position caps. When absent, sizing runs cleanly without fabricated balances.
4. **Check `config.SCREENERS`** in [config.py](config.py) (11 configured screeners):
   - 8 URLs point to the original author's Trendlyne saved screener IDs (`904152`, `904153`, `904161`, `904154`, `904263–904266`); 3 are public screeners (`under_valued` `865818`, `rising_delivery` `82566`, `pre_results_growth` `479184`).
   - If any personal screener URL returns empty/access-denied on your account, create your own equivalent screener inside Trendlyne, **set `Page Size: 50`**, include these columns (`NSE Code`, `BSE Code`, `ISIN`, `PE TTM`, `Trendlyne Durability Score`, `Trendlyne Valuation Score`, `ROE Annual %`, `ROCE Annual %`, `Debt/Equity`, `Market Cap`), and paste your URLs into `config.SCREENERS`. Per-screener overrides live in `config.SCREENER_FILTERS`; `tools.py` requests up to `max_rows=50` per export.

### Refreshing Upstox Read-Only Token (Daily When Using Upstox)
```powershell
python upstox_auth.py --check               # validate current token (read-only)
python upstox_auth.py --update-token --open # paste new token cleanly (masked, updates .env)
python upstox_auth.py --oauth               # guided OAuth login flow
```
*(The NSE symbol → Upstox instrument map downloads automatically to `data/upstox_nse_map.json` with a 7-day cache.)*

---

## 4. Your First Safe Test Runs (Exact Order)

Keep the `Trendlyne Debug Chrome` window open and run these in order:

```powershell
# 1. Dry-run full multi-agent scan (NO watchlist edits, NO Telegram push)
python -u graph.py --horizon long_term --report-only --dry-run

# 2. Inspect the generated Markdown report in exports/report_*.md
#    (Resume later for HITL y/n only if you actually want watchlist writes:)
#    python graph.py --thread-id <scan_id> --resume

# 3. Single-stock deep dive (click-only parity engine)
python single_stock_research.py HINDZINC --horizon long_term --no-llm

# 4. EOD Tracking Bench check (0 LLM tokens, uses Upstox V3 daily candles)
python bench_tracker.py --sync --check --list

# 5. Offline Backtest Lab (analyzes any exports/backtest_*.csv locally)
python backtest_lab.py --analyze-local

# 6. Automated outcome maturation (0 LLM tokens; offline by default, no watchlist/portfolio/config writes)
python run_maturation.py --offline
# Optional bounded read-only Upstox review: python run_maturation.py --online

# 7. Optional calibration review (offline by default; --online for bounded read-only candle fetch)
python thesis_review.py --horizons 30 90 180 365 --as-of YYYY-MM-DD

# 8. Start the local web dashboard manually anytime (if not using setup_system.bat)
python ui_server.py --port 8765
# Open http://127.0.0.1:8765
```

### Optional Windows Scheduled Tasks
- **Tracking Bench EOD check (Mon–Fri 16:00)**: `.\run_bench.ps1 -RegisterWeekdayTask` (run once manually with `.\run_bench.ps1` or with `-Telegram`; uses `--skip-if-unchanged`).
- **Outcome Maturation (Mon–Fri 16:15)**: `.\run_maturation.ps1 -RegisterWeekdayTask` (registers `TrendlyneOutcomeMaturation`; runs `-Online` bounded read-only review; logs to `exports/maturation_runs.log`, status in `data/maturation_status.json`). Manual offline run: `.\run_maturation.ps1 -Offline`.
- **Weekly Platform Scout (Sundays 10:00 AM)**: `.\run_scout.ps1 -Dynamic -StageTop 1 -RegisterWeeklyTask`.
- **Optional daily dry-run scan (Mon–Fri 18:45)**: `.\run_scan.ps1 -RegisterDailyTask -TaskTime "18:45"` (task `TrendlyneDailyResearchScan`, `-DryRun -ReportOnly -SkipIfUnchanged`; approve paused adds later via `--thread-id ... --resume`).
- The dashboard **Portfolio & Auth** tab lists/registers only the allowlisted tasks (`TrendlyneBenchTracker`, `TrendlynePlatformScout`, `TrendlyneOutcomeMaturation`) with `confirm=true`.

---

## 5. How the System Works (Architecture at a Glance)

```text
  [market_pulse]  Trendlyne Markets Today (breadth, GIFT NIFTY, FII/DII, 52W extremes)
                  + Upstox V3 (India VIX, 4 broad cap indices, 9-sector 1M rotation)
                  + Yahoo Finance JSON (global_macro: USDINR, BRENT, US10Y, DXY, GOLD, SP500)
                  + Tickertape MMI & CNN Fear & Greed (external_sentiment)
                  + Trendlyne ASM/GSM surveillance list (~800 active tickers, 24h cache)
                  + Official NSE /api/event-calendar JSON (upcoming binary events, 6h cache)
                  + Trendlyne alpha feeds (participants OI, sector/industry breadth, insider,
                    broker actions, discover alerts) + BSE/NSE corporate actions
         │
         ▼
  [commander]     gemini-3.1-flash-lite picks screener + horizon-locked filters
                  (5-regime playbook + 2-session hysteresis; explicit RISK_OFF &
                   long_term/swing guardrails block mismatched breakouts)
         │
         ▼
  [screener]      Deterministic Playwright CDP CSV export (up to 50 rows) + pandas filter
                  + 2-screener opportunity union + Stage-1 Upstox pre-screen + rank_candidates
         │
         ▼
  [researcher]    Deterministic top-5 snapshots (<=2,500 chars each, sector/industry DOM fallback)
                  + Upstox OHLCV (DMA/RSI/MACD/RS, avg_tv_cr_20d, atr_14_pct, 20d swing/gap-down)
                  + Primary BSE/NSE filings + finalist Trendlyne sections (10 possible:
                    financials, shareholding, delivery, consensus, insider_sast, buy_sell_zone, ...)
         │
         ▼
  [analyst]       gemini-3.1-flash-lite (fallback openai/gpt-oss-120b)
                  Sees ONLY snapshotted finalists + Signal Cards + Market Context Brief
                  + Active Bench Brief + compact numeric-only market context for grounding
         │
         ▼
  [critic]        Red-teams high-conviction finalists with surveillance, upcoming_events,
                  sector_rotation, book_context, valuation and forensics
         │
         ▼
  [verifier]      ZERO-TOKEN deterministic guard: source-tag scoped numeric grounding,
                  source tags, ₹Cr unit ban, invalidation_price < LTP, contradiction checks,
                  critical forensic caps, hard action downgrades, and PURE PYTHON vol/drawdown
                  position sizing (LLM never guesses size_tier)
         │
         ▼
  [valuation]     Deterministic earnings-multiple scenario valuation (bear/base/bull,
                  reverse-implied growth, peer-relative spreads) + forensic flags
                  (Piotroski, leverage/BFSI exemption, pledge, Sloan, Altman, profit divergence,
                  deceleration, ROE reversion) -> Signal Cards, critic, report, journal entries
         │
         ▼
  [HITL PAUSE]    interrupt_before=["executor"] -> saved to data/checkpoints.db
                  Approve y/n -> optional watchlist add + exports/report_*.md + Telegram alert

Offline (0 LLM tokens, never mutates watchlists/portfolio/config):
  [maturation]    run_maturation.py/.ps1 -> thesis_review + journal_review (cache/memo/budget)
                  -> candidate_outcomes / thesis_outcomes / calibration.json /
                     journal_reviews.json / exports/*_review_*.md / data/maturation_status.json
  [calibration]   pool_calibration (30d) + thesis_calibration (30/90/180/365d) ->
                  PRIOR_ONLY / PAPER_ONLY until criteria pass; flags remain OFF
```

---

## 6. Repository Map (For Humans & Coding Agents)

### Top-Level Entry Points
| File | Purpose |
| --- | --- |
| `setup_system.bat` | One-click Windows setup + Chrome CDP + Upstox check + UI launcher. |
| `open_chrome.bat` / `open_ui.bat` | Standalone debug Chrome (`9222`) / dashboard (`8765`) launchers. |
| `config.py` | Central paths (`BASE_DIR`), 11 `SCREENERS`, `SCREENER_PROFILES/FILTERS`, `WATCHLISTS`, `HORIZON_PROFILES`, `FILTER_BOUNDS`, `LIMITS`, `VALUATION_*`, `JOURNAL_REVIEW_MAX_*`, paper-mode flags (default OFF/legacy). |
| `graph.py` | Main LangGraph multi-agent pipeline (`commander` → `screener` → `researcher` → `analyst` → `critic` → `verifier` → HITL `executor`) with deterministic valuation/forensics and maturation-compatible state. |
| `tools.py` | Deterministic Chrome CDP automation, CSV exports, autocomplete navigation, `sector`/`industry` extraction, snapshots, watchlist adds, Telegram alerts. |
| `single_stock_research.py` | On-demand single-stock deep dive with quant/valuation/forensics/guard & sizing parity. |
| `bench_tracker.py` | Persistent `tracked_positions` + `position_events` lifecycle tracker (`NSE_EQ` + `BSE_EQ|<ISIN>` CSV fallback). |
| `backtest_lab.py` | Offline forensic Trendlyne backtest CSV analyzer (`Net 1% RT`, `Ex-Top5%`, `STCG/LTCG`, cash yrs, regime split). |
| `thesis_review.py`, `run_maturation.py`, `run_maturation.ps1` | Calibration/maturation CLIs: thesis/pool outcomes + journal review, bounded `--online`, atomic `data/maturation_status.json`, scheduler registration. |
| `shadow_runner.py` | Side-effect-suppressed Track B shadow comparison (`data/shadow_runs.jsonl`). |
| `upstox_auth.py` | Read-only Upstox V3 token validator, masked updater, and OAuth helper. |
| `ui_server.py` + `ui/` | Loopback-only FastAPI backend (`403` cross-origin guard) + `.innerHTML`-free zero-build SPA (14 tabs). |
| `event_radar.py`, `audit_report.py`, `journal_review.py` | Event Radar triggers, grounded report auditing, and 30/90/180/365d forward outcome checks (cached/memoized/budgeted). |
| `platform_scout.py`, `screener_builder.py`, `tool_smith.py`, `page_profiler.py`, `tool_promoter.py` | Offline curiosity & safe staged tool-factory (`staging/` → AST/`pytest`/smoke/`y/n` → `approved/`). |
| `run_scan.ps1`, `run_bench.ps1`, `run_scout.ps1`, `run_maturation.ps1` | Windows Task Scheduler launchers (daily dry-run scan, tracking bench, weekly scout, weekday outcome maturation). |

### Internal Packages (`tl_tools/`)
- **`tl_tools/core/`**: `cache.py` (TTL cache + `remaining_ttl`), `rules.py` (regime/playbook, session header, red flags, deterministic vol/drawdown sizing), `scoring.py` (compute_quant_score, trade plan, quant layer), `valuation.py` (deterministic valuation + forensics + FCFF DCF helper), `maturation.py` (maturation orchestrator + status loader), `verifier.py` (zero-token hallucination guard + source-tag scoped grounding + cap precedence), `journal.py` (`data/journal.db`, `scan_quality`, additive valuation/forensics JSON), `memory.py` (`playbook.json` / `examples.json`), `portfolio.py` + `portfolio_analytics.py`, `evidence.py`, `evidence_scorecard.py`, `lenses.py`, `signal_card.py`, `thesis.py`, `expectancy.py`, `flows.py`, `thesis_tracker.py`, `events.py`, `event_extraction.py`, `atlas.py`, `pit.py`, `sync_diff.py`, `divergence.py`, `attribution.py`, `validation.py`, `costs.py`, `walkforward.py`, `benchmark.py`, `pool_calibration.py`, `thesis_calibration.py`, `corp_actions.py`, `net.py`, `read_only_fetch.py`.
- **`tl_tools/approved/`**: Live-verified read-only modules (`market_pulse.py`, `upstox_data.py`, `global_macro.py`, `external_sentiment.py`, `asm_gsm_guard.py`, `upcoming_events.py`, `nse_announcements.py`, `market_events.py`, `nse_corporate_actions.py`, `trendlyne_alpha.py`, `stock_section.py`, `superstars_feed.py`, `swot_checklist.py`, `discover_bank.py`, `stock_notes.py`) + 5 promoted screener plugins (`cashflow_margin_expanders`, `debt_reduction_rerating`, `ocf_compounders_5y`, `rel_sector_compounders`, `self_pe_reset_compounders`).
- **`tl_tools/staging/`**: Draft plugins awaiting review/promotion (never auto-promoted).
- **`tl_tools/loader.py`**: Auto-discovers, AST-rechecks, runs, and computes multi-tool consensus for approved plugins.

### Local Gitignored Folders (Created Automatically on Your Machine)
| Path | Created When | Safe to Share? |
| --- | --- | --- |
| `.env` | You copy `.env.example` | **NO** (API keys & tokens) |
| `chrome_profile/` | Debug Chrome launches | **NO** (logged-in session cookies) |
| `data/` | First run (`cache.db`, `journal.db`, `checkpoints.db`, `pit_snapshots.db`, `upstox_nse_map.json`, optional `portfolio.json`, `calibration.json`, `calibration_proposals.json`, `journal_reviews.json`, `maturation_status.json`, `shadow_runs.jsonl`, `event_llm_ledger.json`) | **NO** (personal DB/logs) |
| `exports/` | First scan/backtest (`*.csv`, `report_*.md`) | Optional (your scan outputs) |

> **Note about optional `data/*.json` files**: Because all of `data/` is gitignored, optional memory/catalog files (`playbook.json`, `examples.json`, `research_library.json`, `trendlyne_params_india*.json`) are **not** included in a fresh clone. The core pipeline (`graph.py`, `single_stock_research.py`, `bench_tracker.py`, `ui_server.py`) runs cleanly without them using built-in defaults.

---

## 7. Deterministic Valuation, Forensics & Automated Maturation (Phases 8–9)

- **Valuation & forensics (`tl_tools/core/valuation.py`)**: Every finalist bundle carries a deterministic two-stage earnings-multiple scenario valuation (bear/base/bull fair values, expected upside, reverse-implied growth, peer-relative PE/ROE/ROCE/growth spreads) and forensic checks (Piotroski, leverage with BFSI exemption, promoter pledge, Sloan accruals, Altman Z, negative profit, revenue/profit divergence, earnings deceleration, ROE/ROCE reversion). Outputs include explicit `status`, `coverage_pct`, `missing`, `warnings` and `provenance`.
- **Wiring**: Signal Cards show `VALUATION:`/`FORENSICS:` lines; Critic receives compact valuation/forensics; any **critical** forensic flag hard-caps verifier actions (`VERIFY_GAP` or `ALERT_ONLY`, with cap precedence); reports include `- **Valuation**:` / `- **Forensics**:`; `single_stock_research.py` has the same parity; `journal_entries` persists additive `valuation_json`/`forensics_json`.
- **Important limitation**: v1 valuation is an **earnings-power proxy**, not a full FCFF DCF (OCF/capex data is not reliably available). A pure `compute_fcff_dcf()` helper exists in the module for future cash-flow inputs. Always inspect `warnings`, `coverage_pct`, `confidence` and `INSUFFICIENT` reasons.
- **Automated maturation (`run_maturation.py` / `run_maturation.ps1`)**: Offline-first orchestration of `thesis_review.py` (30/90/180/365d thesis/pool outcomes + calibration) and cached/memoized/budgeted `journal_review.py` (bounded entry/ticker caps via `JOURNAL_REVIEW_MAX_ENTRIES=250`, `JOURNAL_REVIEW_MAX_FETCH_TICKERS=100`). Writes `data/calibration.json`, `data/journal_reviews.json`, `exports/*_review_*.md`, and atomic `data/maturation_status.json`. Strict `--as-of YYYY-MM-DD` validation (future/invalid dates fail closed); errors return nonzero exit status; **never mutates watchlists, portfolio, or config**. `run_maturation.ps1 -RegisterWeekdayTask` registers allowlisted task `TrendlyneOutcomeMaturation` (Mon–Fri 16:15).
- **Paper/calibration discipline**: `calibration.json` stays `PRIOR_ONLY` until >=30 matured theses clear Brier/ECE gates; the paper gate stays `PAPER_ONLY` until >=100 matured theses clear Brier/ECE/EV IC/net expectancy criteria. `ENABLE_EV_SIZING=False`, `DECISION_POLICY="legacy"`, `ENABLE_CALIBRATED_PROBABILITIES=False`, `EVENT_EXTRACTION_ENABLED=False` are defaults; only a human flips them after `PROMOTABLE`.

---

## 8. Honest Expectations (Read This Before Trusting Signals!)

- **This is a disciplined research & trap-avoidance copilot, NOT proven alpha yet.**
  - Backtests (e.g., `under_valued` `SMALLCAP 12M #600327` showing `43.55%` net / `3.6%` DD) suffer from **survivorship & lookahead bias** (Trendlyne filters history using today's smallcap bucket). `All NSE 12M #600194` (`28.14%` net / `64.9%` DD) is cleaner, and realistic expectations are lower (`~15–22%` with steep drawdowns).
  - Real proof comes only from **30 / 90 / 180 / 365-day forward paper tracking** inside `Tracking Bench` (`bench_tracker.py`), `thesis_review.py`, and `journal_review.py`/`run_maturation.py`. As of `2026-12-29`, matured outcomes are **0**; NIFTY 500 benchmark is a price-index proxy, not official TRI.
- **Known limits**: `add_to_trendlyne_watchlist` remains dry-run/HITL-gated; free feeds do not provide intraday order-book depth or stock-level F&O OI/options chains; valuation v1 is an earnings-power proxy (not full DCF); no automated orders/trades.

---

## 9. Common Troubleshooting (Fresh Clone)

| Issue | Fix |
| --- | --- |
| `CDP: OFFLINE` | Run `open_chrome.bat` or `setup_system.bat` and leave the debug Chrome window open. |
| `[AUTH_PAUSED]` / login redirect / CAPTCHA | Log into Trendlyne manually inside the debug Chrome window (never bypass). |
| Screener URL returns empty / 403 / missing columns | Replace the personal screener URL in `config.SCREENERS` with your own saved screener (`Page Size: 50`, include `PE TTM`, `Durability`, `Valuation`, `NSE Code`, `BSE Code`, `ISIN`). |
| `upstox_auth.py --check` says `auth_expired` | Run `python upstox_auth.py --update-token --open` (daily token expiry). |
| `ExecutionPolicy` blocks `.ps1` scripts | Run `powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\run_bench.ps1` (or `run_scout.ps1` / `run_maturation.ps1`). |
| `run_maturation.py` exits `2` | `--as-of` is invalid or in the future (`YYYY-MM-DD` expected, cannot exceed today). |
| Outcome maturation task missing | Run `.\run_maturation.ps1 -RegisterWeekdayTask` once, or register from **Portfolio & Auth** in the UI. |
| Chrome path differs from default | Edit `CHROME_EXE` inside `open_chrome.bat` / `setup_system.bat`. |

---

## 10. Paste-Ready Prompt for Your Friend's Coding Agent

Copy and paste this into your coding agent (Antigravity, Claude Code, Codex, Cursor, etc.) right after opening the cloned folder:

```text
You are working in the Trendlyne Zero-Cost Multi-Agent Stock Researcher repo.
Before making any change, read AGENTS.md, SETUP.md, and TESTING_STRATEGY.md completely.

Hard rules:
1. Read-only Upstox V3 GET market data only (never add broker/order endpoints).
2. Zero-bypass browser automation: never bypass login, 2FA, CAPTCHA, or paywalls.
3. Never mutate real Trendlyne watchlists without explicit human y/n approval.
4. Never commit or print .env, chrome_profile/, data/, exports/, or *.db.
5. Keep ui/app.js strictly .innerHTML-free (textContent / DOM APIs only).
6. Run `python -m pytest -q` after edits and separate offline pytest, live read-only smoke,
   UI/SSE audit, and 30/90/180/365d forward edge honestly in every status report.

First task: run `python -m pytest -q`, verify `.env` setup (do NOT print secret values),
check `python upstox_auth.py --check`, and summarize what is configured vs still needed on my machine.
```

## Runtime Flags & Environment Options (2026-12-29)
- `TL_ALLOW_IPV6=1` (optional `.env`): Disable IPv4 preference in `tl_tools/core/net.py` (enabled by default in `ui_server.py`, `graph.py`, and `bench_tracker.py` to avoid `25–40×` Windows dead IPv6 connect hangs).
- `python graph.py --skip-if-unchanged`: Auto-skip scans on NSE holidays/weekends when NIFTY 50 daily bar has not advanced (used by scheduled tasks).
- `python graph.py --allow-retry`: Opt-in Pass 2 backup screener retry when Pass 1 yields `< 2` strong picks (default: stop cleanly with `NO_ACTION` / wait for triggers).
- **PDF Filing Excerpts**: Uses already-installed `pdfplumber` inside `nse_announcements.py` (max 1 material filing PDF/finalist, allowlisted HTTPS exchange hosts only, `3 MB` / `8s` / `3` pages / `1,200` chars).
- **Valuation/maturation config**: `VALUATION_REQUIRED_RETURN_PCT=12.0`, `VALUATION_HORIZON_YEARS=2`, `VALUATION_EXIT_PE_MIN=8.0`, `VALUATION_EXIT_PE_MAX=45.0`, `VALUATION_MAX_BASE_GROWTH_PCT=30.0`, `VALUATION_SCENARIO_PROBS={"bear":25,"base":50,"bull":25}`, `JOURNAL_REVIEW_MAX_ENTRIES=250`, `JOURNAL_REVIEW_MAX_FETCH_TICKERS=100`.
- **Paper-mode/experimental flags (default OFF / legacy; human-only edits after `PROMOTABLE`)**: `ENABLE_EV_SIZING=False`, `DECISION_POLICY="legacy"`, `ENABLE_CALIBRATED_PROBABILITIES=False`, `EVENT_EXTRACTION_ENABLED=False`.
- **Maturation CLI**: `python run_maturation.py --offline|--online [--as-of YYYY-MM-DD] [--horizons 30 90 180 365] [--no-save] [--no-journal] [--json]`; exit `0` on clean/partial warnings, `1` when errors are recorded, `2` on invalid/future `as_of`.
- **Valuation caveat**: `VALUATION` line/report fields expose `method`, `missing`, `caveat`/`warnings`, `confidence`, `coverage_pct`; v1 is an earnings-power proxy (not a full FCFF DCF).
