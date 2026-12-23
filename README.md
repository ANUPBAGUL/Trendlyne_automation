# Trendlyne Zero-Cost Multi-Agent Stock Researcher

A **₹0**, local-first multi-agent system on **Windows 10/11** that autonomously researches Indian stock opportunities (NSE/BSE) using your **existing standard Trendlyne web subscription** (no Trendlyne MCP add-on, no paid LLM APIs) and executes safe, **human-approved** actions (adding high-conviction stocks to your Trendlyne watchlist, saving Markdown reports, and sending free Telegram alerts).

> [!IMPORTANT]
> **Research Automation Only — Not Financial Advice or Auto-Trading.**
> No broker connections, no automated orders. Every watchlist addition and alert is gated by `interrupt_before=["executor"]` for explicit `y/n` approval.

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

## Current Status (2026-12-23)

**Workspace**: `d:\Projects\trendlyne_automation_researcher` (git initialized; initial commit `a5f710d`; all paths resolve from `BASE_DIR`).

- **Implemented & Verified (`72/72 pytest` passing)**:
  - **Local Research Desk Story UI**: `ui_server.py` (FastAPI loopback `127.0.0.1:8765`, zero-secret-leak APIs, SSE streaming, mutex-guarded Chrome actions, human-gated HITL & tool promotion) + zero-build SPA (`ui/index.html`, `ui/styles.css`, `ui/app.js`, strict `textContent` XSS safety) + 1-click `open_ui.bat`.
  - **Core v1–v3 Pipeline**: `config.py`, `sprint1.py`, `tools.py`, `graph.py`, `journal_review.py`, `run_scan.ps1`, `open_chrome.bat`, `pytest.ini`.
  - **Deterministic Core (`tl_tools/core/`)**: `cache.py` (SQLite TTL cache), `rules.py` (market regime w/ Upstox NIFTY DMA, YoY-first seasonality, BFSI track, `rank_candidates`, `scan_diff`, `check_red_flags`, `classify_quality_and_timing`), `verifier.py` (zero-token hallucination guard + hard caps), `journal.py` (`data/journal.db`), `memory.py` (`examples.json`, `playbook.json`).
  - **Approved Read-Only Tools (`tl_tools/approved/`)**:
    - `market_pulse.py` — live-verified on `/markets-today-loggedin/`.
    - `upstox_data.py` — live-verified read-only Upstox V3 daily candles, DMA/RSI/MACD/RS, Radar triggers.
    - `nse_announcements.py` — live-verified finalist-only BSE/NSE corporate announcements & concall/risk alerts (`6h` TTL cache).
    - `market_events.py` — live-verified `market_insights` (`2h`, filters hype), `rapid_results` (`4h`), `conference_calls` (`6h`), `corp_announcements` (`4h`), and `recommended` (`4h`) feeds paired with zero-token `compute_news_reaction_flag(...)` priced-in/sell-the-news verifier gates.
    - `stock_section.py` — live-verified 7 finalist Trendlyne section readers: `shareholding` (`24h`), `monthly_mf` (`24h`, filters arbitrage noise), `financials` (`7d`), `deals` (`12h`, skips intraday flips), `buy_sell_zone` (`24h`), `research_reports` (`24h`), `corporate_actions` (`7d`).
    - `superstars_feed.py` — live-verified Superstar shareholders recent buys/sells discovery feed (`7d` cache, read by `platform_scout.py`).
  - **Catalog-Validated Screener Factory & Staged Tools**:
    - `data/trendlyne_params_india.json` (**116** curated core) + `data/trendlyne_params_india_full.json` (**1,373** eligible `No`+`Basic Plan` params, **799** backtestable).
    - `data/research_library.json` (**8** cited frameworks: NIFTY200 Quality 30, NIFTY200 Momentum 30, NIFTY Alpha Low-Vol 30, NIFTY500 Value 50, PEAD, Piotroski/Sloan/Altman, Promoter Alignment, Stage-2 Swing).
    - `screener_builder.py` (`--preset all`, `--max-tier "Basic Plan"`) + `tool_promoter.py` (AST audit + `py_compile` + `pytest` + human `y/n`).
    - 4 core presets (`lt_compounders`, `lt_bfsi_quality`, `swing_breakouts`, `smart_money_accumulation`) live-previewed on Trendlyne (**18–25+ results each**).
  - **Offline Curiosity & Audit Loop**:
    - `platform_scout.py` (`--dynamic`, `--stage-top N`, `--offline`) + `run_scout.ps1` (`-Dynamic`, `-RegisterWeeklyTask`) audits `journal.db`, `exports/`, `cache.db`, `playbook.json`, and full catalog coverage with **pre-computed Python percentages**, ranks frameworks by regime/track/outcomes, generates **novel research-backed screeners** dynamically (null-trap guarded), and auto-stages validated drafts to `tl_tools/staging/` (e.g., `pe_pbv_buy_zone_quality`, `cashflow_margin_expanders`, `risk_adjusted_momentum_pro` — all passed & live-previewed `1–25` results).
- **Remaining Manual / Next Steps**:
  1. Create the 4 target watchlists in Trendlyne (`AI_Research_Shortlist`, `AI_LongTerm_Core`, `AI_Swing_Setups`, `AI_Research_Radar`), then re-run `python tools.py --add-watchlist --ticker INFY` to confirm end-to-end add. *(Live check confirmed `.dropdown-menu.wldd` detection cleanly returns `FAILED_MODAL_TARGET_NOT_FOUND` until those watchlists exist.)*
  2. Save your chosen Trendlyne screeners (**set `Page Size: 50`** before exporting CSVs) and paste their URLs into `config.SCREENERS`.
  3. Promote desired staged bundles via `python tool_promoter.py --promote <name>`.
  4. Optional: schedule weekly Scout (`.\run_scout.ps1 -RegisterWeeklyTask`), add `TELEGRAM_*` in `.env`, and update placeholder git identity (`user.name` / `user.email`).
