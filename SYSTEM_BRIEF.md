# System Brief — Trendlyne Zero-Cost Multi-Agent Stock Researcher

> **Snapshot**: `2026-12-30` — **`725 passed, 2 warnings`** offline `pytest`; live CDP scan `scan_20261230_012818_261685` + direct Groq Pre-Mortem Critic verified<br>
> **Disclaimer**: Personal research automation only — not financial advice, no broker/order APIs, every watchlist mutation requires explicit human `y/n` approval, and paper mode keeps executor writes dry-run while forward validation is `PAPER_ONLY`.

---

## 1. What It Does

A **₹0 extra-cost, local-first** multi-agent researcher for **Indian NSE/BSE stocks** (long-term investing + swing trading). It attaches to your existing signed-in Google Chrome (`127.0.0.1:9222`), combines **Trendlyne** (11 configured screeners + read-only alpha/section feeds) + **read-only Upstox V3 candles** + **official BSE/NSE corporate announcements/events** + **public macro/sentiment feeds**, computes deterministic **valuation/forensics and evidence scorecards**, verifies every LLM claim deterministically, and produces an honest shortlist — explicitly choosing **`NO_ACTION`** or **`TRACK_WAIT_FOR_ENTRY`** when markets or setups don't clear the bar.

**Core Principle — Zero-LLM Browser + Bounded Reasoning**  
LLMs **never** touch raw HTML, screenshots, or full CSVs. Deterministic Python collects, caches, filters, ranks, computes valuation/forensics, and verifies data first; free-tier LLMs only reason over tiny compact bundles (`<= 2,500 chars/stock`) and compact numeric market context. Offline calibration/maturation loops run with **0 LLM tokens** and never mutate watchlists, portfolio, or config.

---

## 2. Architecture Overview

```mermaid
flowchart TD
    subgraph DAILY["Daily Research Pipeline (graph.py + SqliteSaver)"]
        MP["1. Market Pulse + Upstox + Macro/Sentiment + Alpha Feeds\n(0 LLM tokens; TTL cached)"] --> REG["market_regime / 5-Regime Playbook\n+ 2-session hysteresis"]
        REG --> CMD["2. Commander\n(gemini-3.1-flash-lite; bounded filters/plugins)"]
        CMD --> SCR["3. Screener Export + pandas\n(11 configured screeners, 2-screener union, pre-screen)"]
        SCR --> RES["4. Researcher (Deterministic)\nSnapshots + Upstox OHLCV + BSE/NSE Filings\n+ up to 10 stock_section types + alpha context"]
        RES --> VAL["4b. Deterministic Valuation & Forensics\n(scenario valuation + forensic flags; 0 tokens)"]
        VAL --> ANA["5. Analyst\n(gemini-3.1-flash-lite -> gpt-oss-120b fallback)\nSignal Cards + valuation/forensics + NO_ACTION allowed"]
        ANA --> CRIT["6. Red-Team Critic (conviction >= 7)\n+ verifier.py (source-tag scoped grounding & hard caps)"]
        CRIT --> RETRY{"Opt-in --allow-retry &\n< 2 strong picks?"}
        RETRY -- "Yes (backup screener)" --> SCR
        RETRY -- "No" --> HITL["7. HITL Pause (y/n approval)\ninterrupt_before=['executor']"]
        HITL -- "y" --> EXEC["Executor (paper-mode forced dry-run until forward gate)\nSplit watchlists + MD report + optional Telegram"]
        HITL -- "n" --> DECL["Log REVIEWED_DECLINED (0 mutations)"]
    end

    subgraph OFFLINE["Offline Research Desk & Maturation (0 daily tokens)"]
        REV["thesis_review.py + journal_review.py\n30/90/180/365d outcomes vs NIFTY 500 proxy"] --> MAT["run_maturation.py/.ps1\natomic data/maturation_status.json"]
        MAT --> CAL["data/calibration.json\nPRIOR_ONLY -> CALIBRATED / PAPER_ONLY -> PROMOTABLE"]
        CAL --> SCOUT["platform_scout.py (Sundays 10 AM)\nAudits journal/reports/cache + research library"]
        SCOUT --> STAGE["tl_tools/staging/\nValidated draft screeners/connectors"]
        STAGE --> PROM["tool_promoter.py\nAST + py_compile + pytest + y/n"]
        PROM --> APP["tl_tools/approved/"]
    end
```

---

## 3. The 4 System Layers

| Layer | Key Modules | Responsibility |
| --- | --- | --- |
| **1. Data & Browser (Deterministic)** | `config.py`, `tools.py`, `tl_tools/approved/` | Real signed-in Chrome CDP (`127.0.0.1:9222`), single temp tab, `2–3s` polite delays, fail-fast auth/CAPTCHA pause. Exports CSVs (11 configured screeners, up to 50 rows), extracts DVM/snapshots, fetches Upstox V3 candles, public macro/sentiment, BSE/NSE filings/events/corporate actions, and read-only Trendlyne alpha/section pages. |
| **2. Zero-Token Brain** | `tl_tools/core/` (`cache`, `rules`, `scoring`, `valuation`, `maturation`, `verifier`, `journal`, `evidence_scorecard`, `thesis`, etc.) | SQLite TTL cache, 5-regime playbook/hysteresis, `rank_candidates`, `scan_diff`, red flags, deterministic vol/drawdown sizing, valuation/forensics, source-tag scoped verifier grounding + hard caps, and persistent `data/journal.db`/`data/pit_snapshots.db`. |
| **3. Bounded LLM Orchestration** | `graph.py`, `tl_tools/registry.py`, `tl_tools/core/signal_card.py` | Compact 1-line tool registry (~250 tokens, zero `bind_tools` bloat). **Commander** (`gemini-3.1-flash-lite`) picks screener/filters/plugins under hard bounds, un-anchored **Analyst** (`gemini-3.1-flash-lite` → `gpt-oss-120b` fallback, writes `analysis_memo` first) scores grounded Signal Cards, cross-provider **Critic** (`openai/gpt-oss-120b` Groq primary → Gemini fallback) runs Pre-Mortem red-teaming on finalists. Persisted in `data/checkpoints.db`. |
| **4. Offline Maturation, Calibration & Tool Factory** | `run_maturation.py`/`.ps1`, `thesis_review.py`, `journal_review.py`, `platform_scout.py`, `screener_builder.py`, `tool_smith.py`, `page_profiler.py`, `tool_promoter.py` | Runs outside daily scans. Matures outcomes, writes `calibration.json`/`journal_reviews.json`/`maturation_status.json`, audits artifacts, and drafts novel read-only tools strictly in `tl_tools/staging/`. Promotion to `approved/` requires AST + `py_compile` + `pytest` + explicit human `y/n`. |

---

## 4. Live Assets & Approved Read-Only Tools

### Configured Trendlyne Screeners (`config.SCREENERS`, 11 total)
| Key | Track | URL ID / Note |
| --- | :---: | --- |
| `quality_growth` | `long_term` | `904152` (AI LT Compounders) |
| `rel_sector_compounders` | `long_term` | `904263` |
| `self_pe_reset_compounders` | `long_term` | `904265` |
| `ocf_compounders_5y` | `long_term` | `904266` |
| `smart_money` | `long_term` | `904154` |
| `backup_value` *(pure BFSI)* | `long_term` | `904161` |
| `under_valued` | `long_term` | `865818` (public) |
| `momentum_breakout` `[BREAKOUT]` | `swing` | `904153` |
| `rel_momentum_leaders` `[BREAKOUT]` | `swing` | `904264` |
| `rising_delivery` | `swing` | `82566` (public) |
| `pre_results_growth` `[BREAKOUT]` | `swing` | `479184` (public) |

### Target Watchlists (`config.WATCHLISTS`)
- `AI_Research_Shortlist` — Priority high-conviction setups (approved `y/n`)
- `AI_LongTerm_Core` — Long-term compounders & BFSI core
- `AI_Swing_Setups` — High-RS swing breakouts
- `AI_Research_Radar` — Strong fundamentals waiting for entry trigger

### Approved Read-Only Modules (`tl_tools/approved/`)
| Module | Cache TTL | Role |
| --- | :---: | --- |
| `market_pulse.py` | `30m` | Indices, FII/DII, breadth, headlines (`/markets-today-loggedin/`) + standalone Upstox India VIX backfill |
| `upstox_data.py` | `6h` (`7d` map) | Read-only Upstox V3 daily candles, DMA/RSI/MACD/Vol/RS, `avg_tv_cr_20d`, `atr_14_pct`, 4 broad indices, 9-sector rotation, Radar triggers |
| `global_macro.py` | `1h` | Yahoo Finance public JSON (`USDINR`, `BRENT`, `US10Y`, `DXY`, `GOLD`, `SP500`) + backdrop |
| `external_sentiment.py` | `1h` | Tickertape MMI (India) + CNN Fear & Greed (US macro) |
| `asm_gsm_guard.py` | `24h` | Trendlyne active ASM/GSM surveillance list (~800 tickers) |
| `upcoming_events.py` | `6h` | Official NSE `/api/event-calendar` upcoming events |
| `nse_announcements.py` | `6h` | Finalist BSE/NSE filings + top-1 material PDF excerpt (`pdfplumber`, allowlisted HTTPS, 3MB/8s/3 pages/1,200 chars) |
| `market_events.py` | `2h–6h` | Read-only Trendlyne feeds (`market_insights`, `rapid_results`, `conference_calls`, `corp_announcements`, `recommended`) |
| `nse_corporate_actions.py` | `24h` | Official NSE corporate-actions JSON + large-gap verification |
| `trendlyne_alpha.py` | `4h–24h` | 6 feeds: `participants_oi`, `industry_results`, `broker_actions`, `discover_alerts`, `group_insider`, `equi_sector_breadth` |
| `stock_section.py` | `12h–7d` | **10 finalist sections**: `shareholding`, `monthly_mf` (arbitrage-filtered), `financials` (+ absolute Rs Cr levels), `deals` (non-intraday), `buy_sell_zone`, `research_reports`, `corporate_actions`, `delivery`, `consensus`, `insider_sast` (`180d` guard) |
| `superstars_feed.py` | `7d` | Tracked Superstar recent buys/sells discovery feed (Scout input) |
| `swot_checklist.py` | `24h` / `7d` | Read-only SWOT/checklist + concalls (Track B) |
| `discover_bank.py` | `4h` | Parameterized read-only `/discover/` query bank (Track B) |
| `stock_notes.py` | HITL | Idempotent `[AI-DESK:<thread_id>]` thesis/stop mirror; `confirm=False` dry-run default |

**Approved plugins (`tl_tools/approved/`):** `cashflow_margin_expanders`, `debt_reduction_rerating`, `ocf_compounders_5y`, `rel_sector_compounders`, `self_pe_reset_compounders` (`SIGNATURE_COLUMNS` gated; auto-executed when columns exist).
**Staging:** `19` folders (`5` promoted copies remain + `14` awaiting review: `11` Tier A + `3` Tier B `events_calendar`, `insider_trades`, `sector_analysis`).

---

## 5. Safety Guardrails & Cost Control

- **Zero-Bypass**: Uses real signed-in Chrome (`chrome_profile/`). Halts immediately on login expiry, 2FA, CAPTCHA, or `429`.
- **Read-Only Data**: Upstox V3 historical `GET` candles, public BSE/NSE JSON/PDF (allowlisted HTTPS hosts, no redirects), public Yahoo/Tickertape/CNN JSON, and signed-in Trendlyne read-only pages/CSV only — zero broker/order endpoints.
- **Prompt-Injection Defense**: Scraped text wrapped inside escaped `<untrusted_market_data>`; residual LLM event extraction defaults OFF (`EVENT_EXTRACTION_ENABLED=False`), is quote/numeric-grounded, context-only when unverified, ledger-capped at 30 calls/day, and parser-first.
- **Verifier Grounding Integrity (Phase 8)**: Numeric grounding is **source-tag scoped**; market context attached to verifier bundles is **numeric-only** (timestamps/free text/errors/headlines/URLs dropped). Unverified numbers, invalid source tags, contradictions, invalid stops, and critical forensic flags cap actions fail-closed. Derived `[lenses]`/`[scorecard]`/`[axes]` only accepted when discovery ran; `[valuation]`/`[forensics]` only when status succeeded.
- **Deterministic Valuation/Forensics (Phase 9)**: No LLM arithmetic; v1 valuation is explicitly an earnings-power proxy (not full FCFF DCF), with `missing`/`warnings`/`coverage_pct`/`confidence` and `INSUFFICIENT` honesty. Critical forensic flags hard-cap actionable picks (`VERIFY_GAP`/`ALERT_ONLY`) with cap precedence and fail-closed `has_critical` handling; single-stock research has full parity.
- **Idempotent Watchlist Guard**: Detects Trendlyne's `/relationships/remove/` attribute before clicking so existing stocks are never unwatched; DOM failure fails closed with zero fallback clicks.
- **Hard Execution & Paper Gate**: `interrupt_before=["executor"]` + `SqliteSaver` blocks mutations without `y`. Forward-validation gate keeps executor `dry_run=True` (`PAPER_ONLY_FORWARD_VALIDATION`) until **30** matured 30d actionable reviews exist; calibration flags remain OFF/legacy (`ENABLE_EV_SIZING=False`, `DECISION_POLICY="legacy"`, `ENABLE_CALIBRATED_PROBABILITIES=False`) until `PROMOTABLE` (`>=100` matured theses + Brier/ECE/EV IC/net expectancy criteria).
- **Bounded Offline Batch**: `run_maturation.py` offline-first (network only via explicit bounded `--online`), strict `as_of`, atomic `maturation_status.json`, nonzero error exit. `journal_review` shares one TTL cache, memoizes per-ticker fetches, caps entries (`250`) and fetched tickers (`100`), and uses read-only `as_of` queries. Never mutates watchlists/portfolio/config.
- **UI/API Security**: strict loopback Host/Origin guard; all mutations require `confirm=true`; scheduler allowlist is `TrendlyneBenchTracker`, `TrendlynePlatformScout`, `TrendlyneOutcomeMaturation`; corrupt portfolio returns 409 unless `replace_corrupt=true`; read-only GETs use `open_db_ro`/`ensure_schema=False`; `_safe_json` strips non-finite values; `ui/app.js` stays `.innerHTML`-free.
- **Budget Discipline**: `max_page_loads=18` (reserves retry headroom), TTL caching across all feeds, `scan_diff`, conditional Critic (`>= 7` only), opt-in Pass 2 retry, concise capped outputs. Observed 2026-12-29 full dry run: 3 LLM calls / 10,447 tokens / ~8.4s LLM latency (full pipeline ~2.4 min including feeds/screen/research).
- **Git Hygiene**: `.gitignore` excludes `.env`, `chrome_profile/`, `data/`, `exports/`, and `*.db*`; tracked fixtures live under `tests/fixtures/catalogs/`.

---

## 6. Command Cheat Sheet

```powershell
# Launch local Research Desk Story UI (http://127.0.0.1:8765) — 14 tabs
open_ui.bat
# or: python ui_server.py --port 8765

# Daily research scan (dry-run report only — safest default)
python graph.py --goal "Find strong long-term compounders and swing breakouts" --dry-run --report-only

# Live interactive scan (pauses for y/n before watchlist adds; paper gate still forces dry-run until eligible)
python graph.py --goal "Find strong long-term compounders and swing breakouts"

# Resume a paused thread later
python graph.py --thread-id <thread_id> --resume

# Single-stock deep dive (deterministic no-LLM mode or full pipeline)
python single_stock_research.py HINDZINC --horizon long_term --no-llm

# Automated outcome maturation (0 LLM tokens; offline default, bounded --online)
python run_maturation.py --offline
# or scheduled script / register Mon-Fri 16:15 task:
.\run_maturation.ps1 -Offline
.\run_maturation.ps1 -RegisterWeekdayTask

# Calibration / journal reviews (0 LLM tokens; local-only unless --online)
python thesis_review.py --horizons 30 90 180 365 --as-of YYYY-MM-DD
python journal_review.py --horizons 30 90 180 365

# Tracking Bench EOD check (0 LLM tokens; scheduled Mon-Fri 16:00)
python bench_tracker.py --sync --check --list
.\run_bench.ps1 -RegisterWeekdayTask

# Run weekly curiosity & audit scout manually (Sundays 10:00 AM)
powershell -NoProfile -ExecutionPolicy Bypass -File .\run_scout.ps1 -Dynamic -StageTop 1

# Review and promote a staged tool (AST + compile + pytest + y/n)
python tool_promoter.py --list
python tool_promoter.py --check <tool_name>
python tool_promoter.py --promote <tool_name>

# Run full offline test suite (baseline: 725 passed, 2 warnings)
python -m pytest -q
```

---

## 7. Honest Current Status

- **Verified Offline (`2026-12-30`)**: `725 passed, 2 warnings` across `tests/` and `tl_tools/approved/` (commit `6c74898`), covering Two-Score separation, multibagger seeds, tax-aware sleeve hurdles, expectations-first anchors, horizon-matched stops, 14d hard-block cooldowns, cross-provider Pre-Mortem Critic, López de Prado validation math (`deflated_sharpe_ratio`, `purged_embargoed_splits`, `probability_of_backtest_overfitting`), Tool Lifecycle Manager, and STCG backtest fix.
- **Verified Live (`2026-12-30`)**: Full live CDP dry-run scan `scan_20261230_012818_261685` (`exports/report_20261230_013018.md`, `18/18` pages, `100%` Forensics coverage across all 5 finalists, `group_insider` `deduped=7` / `immaterial_filtered=8`, horizon-matched `long_term` stops `-8.0%` to `-17.14%`, `verifier.py` downgrades on `[technical]` & `FORENSIC_ACCRUAL_RISK`, `0` retries/timeouts/fallbacks). Also verified live Upstox NIFTY50 (`0.53s`), Global Macro (`3.79s`), Gemini Analyst `analysis_memo` (`3.61s`), and direct Groq Pre-Mortem Critic (`1.46s`).
- **Registered Scheduler (local machine)**: `TrendlyneBenchTracker` (Mon–Fri 16:00), `TrendlynePlatformScout` (Sundays 10:00), `TrendlyneOutcomeMaturation` (Mon–Fri 16:15) — all visible via `/api/scheduler`; fresh clones must register tasks once (API/scripts require `confirm=true` / explicit `-Register*` flag).
- **Still Unverified Live / Pending / Honest Limits**:
  - **Forward edge**: `0` matured 30/90/180/365d outcomes as of `2026-12-29`; `calibration.json` is `PRIOR_ONLY` and paper gate is `PAPER_ONLY`; flags remain OFF/legacy. NIFTY 500 is a price-index proxy (`is_tri=false`), not official TRI.
  - **First non-creation live watchlist add click** (`[data-myaction*='/relationships/add/']`) remains HITL-gated/manual (executor forced dry-run while forward gate is paper-only).
  - **Valuation v1**: earnings-power proxy using PAT/PE scenarios (not full FCFF DCF; OCF/capex often unavailable); `compute_fcff_dcf` is library-only.
  - **Optional integrations**: Telegram alerts, `.env` keys, and Upstox token are machine-specific (never committed).
  - **Data gaps in live runs** (e.g., an occasional snapshot navigation failure) are surfaced honestly in `data_gaps` and never hidden.
