# Implementation Plan & v2 Upgrade Roadmap

## v1 Status (Completed & Offline-Tested, 16/16 `pytest` Passing)

- **Sprint 1 — Screener Export Verification** ✅: `config.py`, `sprint1.py`, live CSV export verified (10 rows at `Page Size: 10`).
- **Sprint 2 — Deterministic Tools** ✅ (except live watchlist verification): `tools.py` implements CSV validation + applied/skipped filter tracking, fail-fast autocomplete navigation (with Indian-only checkbox & BSE name fallback), strict `<=2,500` char snapshots, trigger header filtering, single-tab reuse, and safe Telegram chunking.
- **Sprint 3 — LangGraph Orchestration** ✅: `graph.py` implements `SqliteSaver`, bounded `FILTER_BOUNDS`/`REQUIRED_FILTERS`, placeholder screener filtering, LLM fallback retry suppression, Pass 1+2 winner merging, hallucination ticker dropping, `--report-only`, and `REVIEWED_DECLINED` persistence.
- **Sprint 4 — Windows Automation** ✅: `open_chrome.bat` and `run_scan.ps1` (loopback-only CDP bind, `.venv` detection, `-DryRun -ReportOnly` Task Scheduler setup).

### Immediate Live Checks (User Action in Chrome)
1. Confirm `Durability Score` extraction: `python tools.py --snapshot --ticker VISAKAIND`
2. Verify watchlist flow once: `python tools.py --add-watchlist --ticker INFY`
3. Configure distinct URLs for `momentum_breakout` and `backup_value` in `config.SCREENERS` and raise `Page Size` on saved screeners if >10 rows are desired.
4. Add `GROQ_API_KEY` (and optional `TELEGRAM_*`) in `.env` for cross-provider 429 fallback.
5. Run `git init` so `.gitignore` protects `.env`, `chrome_profile/`, `exports/`, and `data/`.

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
  - Wire Commander (`gemini-3.1-flash-lite`) + Analyst (`openai/gpt-oss-120b` `.with_fallbacks([gemini_flash])`).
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
