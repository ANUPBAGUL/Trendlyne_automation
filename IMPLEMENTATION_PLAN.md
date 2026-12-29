# Implementation Plan & Roadmap (Current Status + Historical Sprint Reference)

## Current Status (2026-12-30 — `721 passed, 2 warnings` offline pytest)

> **Current implemented state** is documented in [README.md](README.md), [ARCHITECTURE.md](ARCHITECTURE.md), [AGENTS.md](AGENTS.md), [DATA_MODEL.md](DATA_MODEL.md), [SCORING_FRAMEWORK.md](SCORING_FRAMEWORK.md), [USER_GUIDE.md](USER_GUIDE.md), and [SYSTEMATIC_RESEARCH_DESK_PLAN.md](SYSTEMATIC_RESEARCH_DESK_PLAN.md). Sprint notes below are historical (2026-12-23 `a5f710d`) unless marked current.

- **Sprint 1 — Screener Export Verification** ✅ *(historical)*: `config.py`, `sprint1.py`, live CSV export verified (initially 10 rows at `Page Size: 10`; current saved screeners use `Page Size: 50`, exports request `max_rows=50`).
- **Sprint 2 — Deterministic Tools** ✅: `tools.py` implements CSV validation + applied/skipped filter tracking, fail-fast autocomplete navigation, strict `<=2,500` char snapshots, single-tab reuse, visible-only `.dropdown-menu.wldd` detection with `/relationships/remove/` guard, DOM fail-closed watchlist adds, and safe Telegram chunking.
- **Sprint 3 — LangGraph v3 Orchestration** ✅: `graph.py` implements `SqliteSaver`, `market_pulse`, 5-regime playbook + hysteresis, `commander`, 2-screener union + Stage-1 pre-screen `screener` (`rank_candidates` + `scan_diff`), `researcher` (Upstox OHLCV + finalist BSE/NSE filings + sections + Radar triggers), `analyst` (Signal Cards + valuation/forensics + compact numeric market context), conditional cross-model `critic`, zero-token `verifier.py` with source-tag scoped grounding and hard caps, backoff/retry/timeout/token accounting, deterministic sizing, split watchlists, `--report-only`, and `REVIEWED_DECLINED` persistence.
- **Sprint 4 — Windows Automation** ✅: `open_chrome.bat`, `run_scan.ps1` (`-RegisterDailyTask`, dry-run/report-only, `--skip-if-unchanged`), `run_bench.ps1` (`-RegisterWeekdayTask`, Mon–Fri 16:00), `run_scout.ps1` (`-RegisterWeeklyTask`, Sundays 10:00), `run_maturation.ps1` (`-RegisterWeekdayTask`, Mon–Fri 16:15), plus `setup_system.bat`/`open_ui.bat`.
- **Phases 1–5 (v2/v3 Core, Factory & Curiosity Loop)** ✅:
  - `tl_tools/core/` deterministic modules (`cache`, `rules`, `scoring`, `valuation`, `maturation`, `verifier`, `journal`, `memory`, `portfolio`, `portfolio_analytics`, `signal_card`, `evidence`, `evidence_scorecard`, `lenses`, `thesis`, `expectancy`, `flows`, `thesis_tracker`, `events`, `event_extraction`, `atlas`, `pit`, `sync_diff`, `divergence`, `attribution`, `validation`, `costs`, `walkforward`, `benchmark`, `pool_calibration`, `thesis_calibration`, `corp_actions`, `net`, `read_only_fetch`).
  - `tl_tools/approved/` read-only modules: `market_pulse`, `upstox_data`, `global_macro`, `external_sentiment`, `asm_gsm_guard`, `upcoming_events`, `nse_announcements`, `market_events`, `nse_corporate_actions`, `trendlyne_alpha`, `stock_section` (10 sections), `superstars_feed`, `swot_checklist`, `discover_bank`, `stock_notes`, plus 5 promoted screener plugins.
  - `tl_tools/registry.py`, `tool_promoter.py`, `screener_builder.py`, `tool_smith.py`, `page_profiler.py`, `platform_scout.py` + `run_scout.ps1`; 11 configured screeners in `config.SCREENERS`; catalog-validated specs; staging-only draft lifecycle (`19` staging folders: `5` promoted copies + `14` awaiting review).
- **Phases 6–9 (Research Desk, Calibration, Maturation, Valuation/Forensics)** ✅:
  - **Phase 6**: portfolio analytics, fills replay, paper-vs-real segregation, per-thesis attribution, exposure/caps, optional portfolio v2 metadata, confirm-gated portfolio API.
  - **Phase 7**: fast 30d pool calibration + slow thesis calibration (`thesis_review.py`), Brier/log-loss/ECE/EV IC/net expectancy, paper gate, Bayesian shrink (library-only, flag OFF), review-only Scout proposals.
  - **Phase 8**: signal-leak hardening (source-tag scoped grounding, numeric-only market context, aggregate provider errors, fallback/report honesty, `NO ACTIVE ORDER`), `run_maturation.py/.ps1` + `maturation.py` offline-first orchestration, cached/memoized/budgeted `journal_review`, `TrendlyneOutcomeMaturation` scheduled task.
  - **Phase 9**: deterministic `valuation.py` forensic flags + two-stage earnings-multiple scenario valuation + pure FCFF DCF helper, financials absolute-level parsing, Signal Card/critic/verifier/report/journal wiring, single-stock parity, critical-forensic cap precedence/strict JSON guards.

### Remaining Manual / Optional Steps
1. Create the 4 target watchlists in Trendlyne (`AI_Research_Shortlist`, `AI_LongTerm_Core`, `AI_Swing_Setups`, `AI_Research_Radar`), sign into the debug Chrome profile, and verify your account can open all configured screeners (replace personal IDs in `config.SCREENERS` if needed; **`Page Size: 50`**).
2. Register optional scheduled tasks once per machine:
   - `.\run_maturation.ps1 -RegisterWeekdayTask` (`TrendlyneOutcomeMaturation`, Mon–Fri 16:15, runs bounded `-Online`)
   - `.\run_bench.ps1 -RegisterWeekdayTask` (`TrendlyneBenchTracker`, Mon–Fri 16:00)
   - `.\run_scout.ps1 -Dynamic -StageTop 1 -RegisterWeeklyTask` (`TrendlynePlatformScout`, Sundays 10:00)
   - optional `.\run_scan.ps1 -RegisterDailyTask -TaskTime "18:45"` (`TrendlyneDailyResearchScan`, dry-run/report-only)
3. Configure optional `.env` values (`GOOGLE_API_KEY`, `GROQ_API_KEY`, `UPSTOX_ACCESS_TOKEN`, `TELEGRAM_*`) and run `python upstox_auth.py --check`; keep `data/portfolio.json` optional (copy from `portfolio.example.json`).
4. Review/promote any of the `14` unreviewed staging folders via `python tool_promoter.py --list`, `--check <name>`, and `--promote <name>` (requires explicit `y/n`; never auto-promote).
5. Let forward evidence accumulate: run daily scans and `python run_maturation.py --offline` (or scheduled `--online`) until `calibration.json` reaches `PRIOR_ONLY` criteria and/or the paper gate reaches `PROMOTABLE`; only then consider human edits to paper-mode flags (`ENABLE_EV_SIZING`, `DECISION_POLICY`, `ENABLE_CALIBRATED_PROBABILITIES`).
6. Optional: configure git `user.name`/`user.email`; historical live watchlist-add verification remains a manual, HITL-gated step.

---

## v2 Roadmap: Market-First Orchestrator, Staged Tool Factory & Hallucination Guard

> Status: all phases below have been implemented in an evolved form (see Current Status). The historical phase table is retained for context.

| Phase | Deliverables | Offline Testable? |
| --- | --- | :---: |
| **Phase 1 — Core Foundation** | `tl_tools/core/cache.py` (TTL cache), `tl_tools/core/rules.py` (`compute_market_regime`, `rank_candidates`, `scan_diff`, `check_red_flags`), `tl_tools/core/verifier.py` (zero-token hallucination guard) — **implemented** (+ `scoring.py`, `valuation.py`, `maturation.py`, `journal.py`, `portfolio.py`, etc.) | Yes (`pytest`) |
| **Phase 2 — Staged Tool Factory** | `tl_tools/registry.py` (compact 1-line menu generator), `tl_tools/approved/`, `tl_tools/staging/`, `tool_promoter.py` (AST safety check + `pytest` + human `y/n` promotion) — **implemented** (+ `tool_smith.py`, `page_profiler.py`) | Yes (`pytest`) |
| **Phase 3 — Market Pulse + Orchestrator** | Capture `/markets-today-loggedin/` screenshot, build `approved/market_pulse.py`, upgrade `commander_node` toward `ResearchPlan` Orchestrator, add `data/examples.json` + `data/playbook.json` — **implemented** as 5-regime playbook + bounded Commander + alpha feeds + hysteresis | Orchestrator yes; selectors live |
| **Phase 4 — Deep-Dive Sections & Honest Memo** | Add `approved/stock_section.py` (10 sections), `sector_peers.py`, upgrade Analyst/Critic with concise capped outputs, explicit `NO_ACTION`, and Honest Memo report — **implemented** (valuation/forensics + deterministic trade plans + report honesty) | Yes (fixtures) |
| **Phase 5 — Offline Scout, Tool Builder & Optional MCP** | `platform_scout.py` (audits `checkpoints.db`/`exports/` + public docs → `exports/scout_memo_*.md`), Tool Builder (`tool_smith.py`/`page_profiler.py`), optional thin local MCP server wrapping `approved/` + `registry.py` — **implemented except optional MCP server** | Yes |

### Later Option (Only After 500+ Verified Runs)
- Track 30d/90d/180d/365d forward outcomes alongside `y/n` decisions (implemented via `thesis_review.py`/`journal_review.py`/`run_maturation.py` -> `calibration.json`), and optionally distill verified `(evidence → verdict)` traces into a small local Ollama LoRA (3B–8B) for 0 cloud tokens once 500+ verified traces exist.

---

## Original v1 Sprint Reference

## Sprint 1 (30 mins) — Screener Export Verification
- **Files**: `config.py`, `sprint1.py`
- **Tasks**:
  - Install missing Python packages (`playwright`, `langgraph`, `langgraph-checkpoint-sqlite`, `langchain-groq`, `langchain-google-genai`, `python-dotenv`, `requests`).
  - Launch real Chrome with `--remote-debugging-port=9222 --user-data-dir=<project>\chrome_profile` and log into Trendlyne manually.
  - Run `sprint1.py` to open your primary screener URL, download the CSV into `exports/`, and print exact CSV column headers + sample rows.
  - Lock exact CSV column headers, `SCREENERS`, `FILTERS`, and verified `EXPORT_BTN` selector into `config.py`.
- **Acceptance Criteria**:
  - CSV downloads cleanly into `exports/`.
  - Exact CSV column headers printed and mapped in `config.py`.

---

## Sprint 2 (45 mins) — Ticker Search, Snapshot & Watchlist Idempotency
- **Files**: `tools.py`
- **Tasks**:
  - Implement all 5 deterministic tools connecting to `http://127.0.0.1:9222`:
    1. `export_and_filter_screener(screener_url, filters)`
    2. `navigate_to_stock_by_ticker(page, ticker)`
    3. `inspect_stock_snapshot(ticker)` (≤ ~2,500 chars)
    4. `add_to_trendlyne_watchlist(ticker, watchlist_name)` (idempotent `"Added"` vs `"Add"` check + toast verification)
    5. `send_summary_alert(report_text)` (Markdown report in `exports/` + optional Telegram Bot API)
  - Test standalone against **one test ticker** (`INFY` or `TCS`).
- **Acceptance Criteria**:
  - Autocomplete search resolves the right equity page URL.
  - Snapshot dict returns DVM, technicals, ownership change, and top 3 news triggers under ~2,500 chars.
  - Calling `add_to_trendlyne_watchlist` twice adds once (`ADDED`) and skips the second time (`ALREADY_PRESENT`) without toggling off.

---

## Sprint 3 (45 mins) — LangGraph Orchestration & Backup Loop
- **Files**: `graph.py`, `.env.example`, `.gitignore`
- **Tasks**:
  - Build `ResearchState` with `SqliteSaver` (`data/checkpoints.db`).
  - Wire Commander (`gemini-3.1-flash-lite`) + Analyst (`gemini-3.1-flash-lite` `.with_fallbacks([openai/gpt-oss-120b])`).
  - Add conditional router: if Pass 1 finds `< 2` ideas with `conviction_score >= 7`, retry Pass 2 with `"backup_value"` *(now opt-in via `allow_retry`/`--allow-retry`)*.
  - Add `interrupt_before=["executor"]` and clean `y/n` terminal approval prompt.
- **Acceptance Criteria**:
  - End-to-end run pauses before `executor`, displays proposed actions cleanly, respects `n` (zero mutations) and executes cleanly on `y`.
  - Simulated Groq failure cleanly falls back to Gemini Flash.

---

## Sprint 4 (30 mins) — Windows Automation & Alerts
- **Files**: `run_scan.ps1`
- **Tasks**:
  - Write `run_scan.ps1` to auto-launch debug Chrome (port `9222`) if not already listening, activate Python environment, and run `graph.py`.
  - Configure optional Telegram Bot notifications via `.env`.
  - Register in **Windows Task Scheduler** for daily post-market (**4:00 PM IST**) or pre-market (**8:45 AM IST**) runs *(script supports `-RegisterDailyTask -TaskTime`)*.
- **Acceptance Criteria**:
  - Scheduled trigger launches cleanly, produces a Markdown report in `exports/`, and sends Telegram digest (if configured).
