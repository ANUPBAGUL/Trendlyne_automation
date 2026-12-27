# Trendlyne Zero-Cost Multi-Agent Stock Researcher

A **₹0**, local-first multi-agent system on **Windows 10/11** that autonomously researches Indian stock opportunities (NSE/BSE) using your **existing standard Trendlyne web subscription** (no Trendlyne MCP add-on, no paid LLM APIs) and executes safe, **human-approved** actions (adding high-conviction stocks to your Trendlyne watchlist, saving Markdown reports, and sending free Telegram alerts).

> [!IMPORTANT]
> **Research Automation Only — Not Financial Advice or Auto-Trading.**
> No broker connections, no automated orders. Every watchlist addition and alert is gated by `interrupt_before=["executor"]` for explicit `y/n` approval.

> [!TIP]
> **New here or sharing this repo?** Start with **[SETUP.md](SETUP.md)** — it has step-by-step fresh-clone Windows setup, Trendlyne screener/watchlist instructions, a full repo map, and a paste-ready onboarding prompt for your friend's coding agent.

---

## Core Design Principles

1. **Zero-LLM Browser Extraction**: LLMs never touch raw HTML, screenshots, or accessibility trees. All navigation, CSV exports, ticker autocomplete lookups, and button clicks run through deterministic Playwright + Chrome CDP (`127.0.0.1:9222`).
2. **Deterministic Math & Caching Before AI Reasoning**: `pandas` filtering, TTL caching, pre-scoring (`rank_candidates`), delta checks (`scan_diff`), and red-flag rules (`check_red_flags`) run in Python before any LLM sees data.
3. **Low-Token Orchestration (v2 Design)**: Market-first **Bounded Planner–Tool Orchestrator** using a compact 1-line tool registry (~250 tokens — no `bind_tools` JSON bloat), concise capped outputs, `playbook.json` / `examples.json` memory, and a **zero-token hallucination guard** (`verifier.py`).
4. **Staged Tool Factory (v2 Design)**: Offline `Platform Scout` and `Tool Builder` agents propose and draft new read-only tools strictly in `tl_tools/staging/`; AST checks + `pytest` + human `y/n` approval are required before promotion to `tl_tools/approved/`.
5. **Human-in-the-Loop Execution Gate**: LangGraph + `SqliteSaver` pauses at `interrupt_before=["executor"]` so you explicitly approve (`y/n`) every watchlist mutation or live alert before it executes.

---

## ₹0 Tech Stack

| Layer | Choice | Cost |
| --- | --- | --- |
| OS & Scheduler | Windows 10/11 + Task Scheduler (`run_scan.ps1`) | ₹0 |
| Runtime | Python 3.12 + `pandas` + `playwright` (CDP port `9222`) | ₹0 |
| Browser | Real signed-in Google Chrome (`chrome_profile`) | ₹0 |
| Orchestration | `langgraph` + `SqliteSaver` (SQLite checkpointing) | ₹0 |
| Commander LLM | `gemini-3.1-flash-lite` (Google AI Studio free tier) | ₹0 |
| Analyst LLM | `openai/gpt-oss-120b` (Groq free tier) + `.with_fallbacks([gemini-3.1-flash-lite])` | ₹0 |
| Optional Offline LLM | Ollama (local weights, if zero cloud calls are desired) | ₹0 |
| Market Data (Read-Only) | Upstox V3 historical candles + BSE/NSE public corporate announcements JSON | ₹0 extra |
| Alerts | Timestamped Markdown reports in `exports/` + optional Telegram Bot API | ₹0 |
| Trendlyne Access | Existing standard web subscription | ₹0 extra |

---

## Documentation Index

| Document | Purpose |
| --- | --- |
| [SETUP.md](SETUP.md) | **Fresh-clone onboarding (human + coding agent)**: step-by-step install, `.env`, Trendlyne setup, repo map, and paste-ready agent prompt |
| [ARCHITECTURE.md](ARCHITECTURE.md) | System diagram, directory structure, component specs (`config.py`, `tools.py`, `graph.py`, `tl_tools/`, `platform_scout.py`) |
| [AGENTS.md](AGENTS.md) | LangGraph `ResearchState`, node specs, Gemini/Groq fallback, Critic, 2-pass retry loop, HITL gate |
| [TRENDLYNE_AUTOMATION.md](TRENDLYNE_AUTOMATION.md) | Chrome CDP (`9222`), CSV export workflow, autocomplete ticker lookup, `.dropdown-menu.wldd` watchlist flow, live query gotchas |
| [DATA_MODEL.md](DATA_MODEL.md) | `ResearchState` fields, CSV/snapshot/filings payloads, `journal.db`, `cache.db`, `SqliteSaver`, Scout memos |
| [SCORING_FRAMEWORK.md](SCORING_FRAMEWORK.md) | Deterministic filters, `rank_candidates`, `check_red_flags`, `verifier.py`, Critic, and 5-state action taxonomy |
| [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md) | Build status (**77/77 tests passing**), live checks, and remaining manual/optional steps |
| [TESTING_STRATEGY.md](TESTING_STRATEGY.md) | **5-tier honest testing strategy** for future coding agents (offline, security, live read-only, UI/SSE audit, forward edge) |
| [SYSTEM_BRIEF.md](SYSTEM_BRIEF.md) | Standalone executive overview, Mermaid diagram, live URLs, and command cheat sheet |
| [USER_GUIDE.md](USER_GUIDE.md) | **Operator handbook**: pre-flight checks, daily routine, UI tabs, all 9 live screeners, tool promotion, and troubleshooting |
| [SECURITY_AND_COMPLIANCE.md](SECURITY_AND_COMPLIANCE.md) | Zero-bypass rules, Chrome profile safety, `.env` hygiene, read-only Upstox/BSE/NSE bounds, staged tool factory |

---

## Current Status (2026-12-27)

**Workspace**: `d:\Projects\trendlyne_automation_researcher` (`origin/master` at `https://github.com/ANUPBAGUL/Trendlyne_automation.git`; all paths resolve from `BASE_DIR`).

- **Implemented & Verified (`206 passed, 2 warnings` offline `pytest` + live read-only smokes)**:
  - **One-Click Setup & Auth**: `setup_system.bat` (Chrome CDP + Upstox token check + UI launcher) and `upstox_auth.py` (`--check`, masked `--update-token`, `--oauth`).
  - **Local Research Desk Story UI (11 tabs)**: `ui_server.py` (FastAPI loopback `127.0.0.1:8765`, `_loopback_origin_guard`, `confirm=true` mutations, zero-secret-leak APIs, SSE streaming, real `errors: []` surfacing) + zero-build `.innerHTML`-free SPA (`ui/index.html`, `ui/styles.css`, `ui/app.js`): Story Replay (incl. `quant_*`, `tape_1d`/`structural_trend`, Trade Plan, `discipline_warnings`, `missing_columns` plugins), **Market Today**, Recommended Stocks, Tracking Bench (incl. `Sold`/`Audited`/`Note`/`Horizon` + `trigger_rule`), Stock Dossier (mtime-sorted CSVs, all fields, `portfolio_context`), Radar & Audit (stale warnings), Backtest Lab (`SURVIVORSHIP BIAS` row warning), Run Lab, **Portfolio & Auth** (`data/portfolio.json` editor, live Upstox token check/masked updater, Reports Archive, allowlisted Windows Task Scheduler, Cache Maintenance), Curiosity & Tools (`Verify`, `tool_smith` search, catalog search, memory viewer, staging-only Builders), and Journal & Edge (`Scan Quality Scorecard`).
  - **Core Pipeline & On-Demand Single-Stock Engine**: `graph.py` (`SqliteSaver`, `all_candidates`/`all_snapshots`, IST session/results-season header, `RISK_OFF` retry block, explicit horizon precedence guard, trimmed Analyst prompt, Critic with full `surveillance`/`upcoming_events`/`sector_rotation`/`book_context`, pure Python vol/drawdown sizing) + `single_stock_research.py` (full guard & deterministic sizing parity, refreshes bench audit date).
  - **Tracking Bench & Backtest Lab**: `bench_tracker.py` (**`21/21` live Upstox EOD coverage** via CSV ISIN fallback for both `NSE_EQ` and `BSE_EQ|<ISIN>`, **`21/21` Trendlyne sectors populated**, structured `trigger_rule_json`, scheduled task `TrendlyneBenchTracker` Mon–Fri 16:00) + `backtest_lab.py` (forensic CSV metrics: `Net 1% RT`, `Ex-Top5%`, `STCG/LTCG`, cash yrs, regime split).
  - **Deterministic Core (`tl_tools/core/`)**: `cache.py` (incl. `remaining_ttl`), `rules.py` (`tape_1d`/`structural_trend` split, `LOW_LIQUIDITY`, `EXTREME_VOLATILITY`, `SECTOR_HEADWIND`, `SECTOR_CROWDING`, `ASM_GSM_SURVEILLANCE`, `BINARY_EVENT_NEAR`, `CYCLICAL_PEAK_RISK`, `QTR_DECEL_WARNING`, `compute_deterministic_position_plan`), `scoring.py` (0-token quant score + template trade-plan repair + whitespace-insensitive Trendlyne aliases), `portfolio.py` (optional local `data/portfolio.json` caps; template `portfolio.example.json`), `verifier.py` (zero-token grounding, `₹T`/`₹B` unit ban, `entry_zone >8%` check, `discipline_warnings`, `invalidation_price >= LTP` gate, hard action caps), `journal.py` (incl. `scan_quality` scorecard & `trigger_rule_json` radar queries), `memory.py`.
  - **Approved Read-Only Data Modules (`tl_tools/approved/`)**:
    - `market_pulse.py` — live NIFTY50/SENSEX A/D breadth, GIFT NIFTY, FII/DII, 52W extremes + standalone Upstox `india_vix` backfill (`30m` TTL).
    - `upstox_data.py` — read-only V3 daily candles, DMA/RSI/MACD/RS, India VIX, 4 broad indices, 9-sector 1M rotation, **`avg_tv_cr_20d`, `atr_14_pct`, 20d swing/gap-down** (`6h` TTL).
    - `global_macro.py` — public Yahoo Finance JSON (`USDINR`, `BRENT`, `US10Y`, `DXY`, `GOLD`, `SP500`, `1h` TTL, `HEADWIND`/`NEUTRAL`/`TAILWIND`).
    - `external_sentiment.py` — Tickertape MMI & CNN Fear & Greed (`1h` TTL, `0` Trendlyne pages).
    - `asm_gsm_guard.py` — Trendlyne active ASM/GSM surveillance list (**`803`** tickers, `24h` TTL).
    - `upcoming_events.py` — official NSE `/api/event-calendar` JSON (**`59`** upcoming tickers, `0` Trendlyne pages, `6h` TTL, `BINARY_EVENT_NEAR`).
    - `nse_announcements.py`, `market_events.py`, `stock_section.py` (7 finalist sections), `superstars_feed.py`.
  - **Approved Screener Plugins (`tl_tools/approved/`)**: `ocf_compounders_5y`, `rel_sector_compounders`, `self_pe_reset_compounders` (auto-run by `tl_tools/loader.py` only when their `SIGNATURE_COLUMNS` exist; included in `pytest.ini` `testpaths`).
  - **Offline Meta / Curiosity**: `platform_scout.py` (`TrendlynePlatformScout` Sundays 10:00 AM), `screener_builder.py`, `tool_smith.py`, `page_profiler.py`, `tool_promoter.py`.
- **Honest Remaining Limits (Not Code Bugs)**:
  1. **30 / 90 / 180-day forward proof**: `data/journal.db` spans only `2` days (`2026-12-23` -> `2026-12-24`) — forward live tracking validates real edge; backtests only filter hypotheses.
  2. **Live watchlist write (`add_to_trendlyne_watchlist`)**: Still dry-run/unverified live (deliberately not mutating real Trendlyne watchlists until target watchlists exist and you confirm).
  3. **Free-data limits**: No stock-level F&O OI/options chain or real-time intraday order-book depth.
  4. **Staging cleanup**: `18` folders remain in `tl_tools/staging/` (`3` already promoted to `approved/`).
  5. **Git identity**: Update placeholder `user.name` / `user.email` if desired.
