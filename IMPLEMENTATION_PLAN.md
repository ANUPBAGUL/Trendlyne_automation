# Implementation Plan & v2 Upgrade Roadmap

## Current Status (2026-12-28 — `488 passed, 2 warnings` offline pytest; historical Sprint notes from 2026-12-23 `a5f710d`)

- **Sprint 1 — Screener Export Verification** ✅: `config.py`, `sprint1.py`, live CSV export verified (10 rows at `Page Size: 10`).
- **Sprint 2 — Deterministic Tools** ✅: `tools.py` implements CSV validation + applied/skipped filter tracking, fail-fast autocomplete navigation, strict `<=2,500` char snapshots (`VISAKAIND` live-verified), single-tab reuse, `.dropdown-menu.wldd` visible-only watchlist detection (`INFY` live-verified returning `FAILED_MODAL_TARGET_NOT_FOUND` cleanly), and safe Telegram chunking.
- **Sprint 3 — LangGraph v3 Orchestration** ✅: `graph.py` implements `SqliteSaver`, `market_pulse` + Upstox NIFTY DMA, `commander`, `screener` (`rank_candidates` + `scan_diff`), `researcher` (Upstox OHLCV + finalist BSE/NSE filings + Radar triggers), `analyst` (YoY-first, BFSI track), conditional cross-model `critic`, zero-token `verifier.py` hard caps, backoff retries, split watchlists, `--report-only`, and `REVIEWED_DECLINED` persistence.
- **Sprint 4 — Windows Automation** ✅: `open_chrome.bat`, `run_scan.ps1`, and `run_scout.ps1` (loopback-only CDP bind, `.venv` detection, Task Scheduler helpers).
- **Phase 1–5 (v2/v3 Core, Factory & Curiosity Loop)** ✅:
  - `tl_tools/core/` (`cache.py`, `rules.py`, `verifier.py`, `journal.py`, `memory.py`) + `journal_review.py`
  - `tl_tools/approved/` (`market_pulse.py`, `upstox_data.py`, `nse_announcements.py`) — all 3 live-verified
  - `tl_tools/registry.py`, `tool_promoter.py`, `screener_builder.py` (116 verbatim verified Trendlyne India params in `data/trendlyne_params_india.json`)
  - `platform_scout.py` + `data/curiosity_backlog.json` — first live memo saved (`exports/scout_memo_20261223_171750.md`), `pe_pbv_buy_zone_quality` auto-staged & passed
  - 4 core presets + 5 curiosity queries all live-previewed on Trendlyne (`11–25+` results each)
  - `git init` completed with clean `.gitignore` (commit `a5f710d`)

### Remaining Manual / Optional Steps
1. Create the 4 target watchlists in Trendlyne (`AI_Research_Shortlist`, `AI_LongTerm_Core`, `AI_Swing_Setups`, `AI_Research_Radar`), then re-run `python tools.py --add-watchlist --ticker INFY`.
2. Save your chosen Trendlyne screeners (**set `Page Size: 50`**) and paste their URLs into `config.SCREENERS`.
3. Promote any reviewed staged tool via `python tool_promoter.py --promote <name>`.
4. Optional: schedule weekly Scout (`.\run_scout.ps1 -RegisterWeeklyTask`), configure `TELEGRAM_*` in `.env`, add `stock_section.py` (`shareholding`/`financials`) or `sector_peers.py` after one live screenshot each, and update git `user.name`/`user.email`.

---

## v2 Roadmap: Market-First Orchestrator, Staged Tool Factory & Hallucination Guard

| Phase | Deliverables | Offline Testable? |
| --- | --- | :---: |
| **Phase 1 — Core Foundation** | `tl_tools/core/cache.py` (TTL cache), `tl_tools/core/rules.py` (`compute_market_regime`, `rank_candidates`, `scan_diff`, `check_red_flags`), `tl_tools/core/verifier.py` (zero-token hallucination guard) | Yes (`pytest`) |
| **Phase 2 — Staged Tool Factory** | `tl_tools/registry.py` (compact 1-line menu generator), `tl_tools/approved/`, `tl_tools/staging/`, `tool_promoter.py` (AST safety check + `pytest` + human `y/n` promotion) | Yes (`pytest`) |
| **Phase 3 — Market Pulse + Orchestrator** | Capture one `/markets-today-loggedin/` screenshot, build `approved/market_pulse.py`, upgrade `commander_node` → `ResearchPlan` Orchestrator (max 1–2 re-plans, page-load budget), add `data/examples.json` + `data/playbook.json` | Orchestrator yes; selectors live |
| **Phase 4 — Deep-Dive Sections & Honest Memo** | Add `approved/stock_section.py` (`shareholding`, `financials`, `deals_news`) and `sector_peers.py` after one live screenshot each; upgrade Analyst/Critic with concise capped outputs, explicit `NO_ACTION`, and Honest Memo report | Yes (fixtures) |
| **Phase 5 — Offline Scout, Tool Builder & Optional MCP** | `scout.py` (audits `checkpoints.db`/`exports/` + public web docs → `exports/scout_memo_*.md`), `tool_builder.py` (writes drafts only to `staging/`), optional thin local MCP server wrapping `approved/` + `registry.py` | Yes |

### Later Option (Only After 500+ Verified Runs)
- Track 30d/90d forward outcomes alongside `y/n` decisions and optionally distill verified `(evidence → verdict)` traces into a small local Ollama LoRA (3B–8B) for 0 cloud tokens.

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
  - Exact column headers printed and mapped in `config.py`.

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
  - Add conditional router: if Pass 1 finds `< 2` ideas with `conviction_score >= 7`, retry Pass 2 with `"backup_value"`.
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
  - Register in **Windows Task Scheduler** for daily post-market (**4:00 PM IST**) or pre-market (**8:45 AM IST**) runs.
- **Acceptance Criteria**:
  - Scheduled trigger launches cleanly, produces a Markdown report in `exports/`, and sends Telegram digest (if configured).
