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
| Analyst LLM | `gemini-3.1-flash-lite` (Google AI Studio free tier) + `.with_fallbacks([openai/gpt-oss-120b])` | ?0 |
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
| [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md) | Historical Sprint 1–4 plan, live checks, and remaining manual/optional steps (current offline suite: **539 passed, 2 warnings**) |
| [TESTING_STRATEGY.md](TESTING_STRATEGY.md) | **5-tier honest testing strategy** for future coding agents (offline, security, live read-only, UI/SSE audit, forward edge) |
| [SYSTEM_BRIEF.md](SYSTEM_BRIEF.md) | Standalone executive overview, Mermaid diagram, live URLs, and command cheat sheet |
| [USER_GUIDE.md](USER_GUIDE.md) | **Operator handbook**: pre-flight checks, one-click `Run Full Analysis`, 12 UI tabs, all 11 live screeners, tool promotion, and troubleshooting |
| [SECURITY_AND_COMPLIANCE.md](SECURITY_AND_COMPLIANCE.md) | Zero-bypass rules, Chrome profile safety, `.env` hygiene, read-only Upstox/BSE/NSE bounds, staged tool factory |

---

## Current Status (2026-12-28)

**Workspace**: `d:\Projects\trendlyne_automation_researcher` (`origin/master` at `https://github.com/ANUPBAGUL/Trendlyne_automation.git`; all paths resolve from `BASE_DIR`).

- **Implemented & Verified (`539 passed, 2 warnings` offline `pytest` + historical live read-only smokes + Playwright audits)**:
  - **One-Click Full Pipeline & Setup**: Global **`Run Full Analysis`** sidebar button (`POST /api/pipeline/run-full` — pre-flight checks → feed & pulse refresh → 2-screener union + CSV export + scan → report + journal → Bench sync → auto-open Story Replay, strictly dry-run/report-only) + `setup_system.bat` + `upstox_auth.py` (`--check`, masked `--update-token`, `--oauth`).
  - **Local Research Desk Story UI (12 tabs)**: `ui_server.py` (FastAPI loopback `127.0.0.1:8765`, `Cache-Control: no-store`, `_loopback_origin_guard`, `confirm=true` mutations, SSE streaming, zero-secret-leak APIs, `errors: []`) + zero-build `.innerHTML`-free SPA (`ui/index.html`, `ui/styles.css`, `ui/app.js`): Story Replay (zero-token **Executive Brief** card with `Buy / Radar / Skip` + `LTP`/`Trigger`/`Stop`/`Size` + ablation + Bench pills), **Market Today** (`Alpha Signals` card with all 6 live Trendlyne feeds + `Hysteresis Pending` banner + `Strategy Playbook`), Recommended Stocks (`LTP @ call`), Tracking Bench, Stock Dossier, Radar & Audit, Backtest Lab (verbatim copy-pasteable Twin 1–3 queries), Run Lab (`Allow Pass 2 backup retry` opt-in + `delivery`/`consensus`/`insider_sast` Sandbox probes), **Portfolio & Auth**, Curiosity & Tools, Journal & Edge (`Sub-Regime` + `Ablation (PB vs Cmd)` scorecard), and **Guide & Checklist** (live auto-detected setup checklist).
  - **Core Pipeline & Opportunity Discovery**: `graph.py` (`SqliteSaver`, **5-regime playbook matrix**, 2-session regime hysteresis + `VIX >= 22` crash override, `MMI >= 75` **`0.75x`** sizing multiplier, opt-in `--allow-retry`, `--skip-if-unchanged` holiday gate, **2-screener opportunity union**, **Stage-1 Upstox pre-screen** `ACTIVE_SETUP` vs `REVERSAL_WATCH` + 3-day freshness rotation, per-screener `SCREENER_FILTERS`, `100%` `rank_candidates` alias coverage, non-blocking `BSE_ONLY` tag, `all_candidates`/`all_snapshots` retention, deterministic vol/drawdown sizing, explicit LLM timeout + attempt/token accounting persisted to reports and `scan_quality`) + `single_stock_research.py` (quant-layer parity, guarded bench audit updates).
  - **Network Reliability**: `tl_tools/core/net.py` (`prefer_ipv4_if_enabled()`, opt-out `TL_ALLOW_IPV6=1`) eliminates `25–40×` Windows dead IPv6 connect hangs (`upstox_gate`: `30.66s → 0.74s`, `global_macro`: `100.27s → 4.12s`, `/api/market/refresh`: `~123s → 8.71s`).
  - **Tracking Bench & Backtest Lab**: `bench_tracker.py` (structured `trigger_rule_json` incl. `min_vol_ratio` enforcement across all trigger kinds, `NSE_EQ`/`BSE_EQ|<ISIN>` fallback, `TrendlyneBenchTracker` Mon-Fri 16:00 with `--skip-if-unchanged`) + `backtest_lab.py`.
  - **Deterministic Core (`tl_tools/core/`)**: `cache.py`, `rules.py`, `scoring.py`, `portfolio.py` (optional local `data/portfolio.json`), `verifier.py`, `journal.py` (incl. `scan_quality` ablation + LLM usage/timeout columns), `memory.py`, `net.py`.
  - **Hardening (`Phases 0-7`)**: clean-clone test fixtures, fail-closed ASM/GSM + snapshot parsing, Radar floor 5 with verifier-downgraded picks report-only, top-2 finalist financials/shareholding enrichment, fail-closed watchlist mutation, idempotent journal/PIT writes, strict loopback Host/Origin + `confirm=true` mutations, AST-audited staged test bundles + redirect guards, Scout/loader/attribution error surfacing, and LLM timeout/token/timeout accounting.
  - **Approved Read-Only Data Modules (`tl_tools/approved/`)**:
    - `trendlyne_alpha.py` — 6 live-verified feeds (`participants_oi`, `industry_results`, `broker_actions`, `discover_alerts`, `group_insider`, `equi_sector_breadth`).
    - `stock_section.py` — **10 finalist sections**: `shareholding`, `monthly_mf`, `financials`, `deals`, `buy_sell_zone`, `research_reports`, `corporate_actions`, **`delivery`**, **`consensus`**, and **`insider_sast`** (`180d` recency guard).
    - `nse_announcements.py` — BSE/NSE JSON + **top-1 material official PDF excerpt** via `pdfplumber` (allowlisted HTTPS hosts, `3 MB`, `8s`, `3` pages, `1,200` chars).
    - `market_pulse.py`, `upstox_data.py`, `global_macro.py`, `external_sentiment.py`, `asm_gsm_guard.py`, `upcoming_events.py`, `market_events.py`, `superstars_feed.py`.
  - **Live Screeners (`11` configured)**: Original `9` + **`rising_delivery` (`82566`)** and **`pre_results_growth` (`479184`)**.
  - **Approved Screener Plugins (`tl_tools/approved/`)**: `ocf_compounders_5y`, `rel_sector_compounders`, `self_pe_reset_compounders` (`SIGNATURE_COLUMNS` gated; included in `pytest.ini` `testpaths`).
  - **Offline Meta / Curiosity**: `platform_scout.py` (`TrendlynePlatformScout` Sundays 10:00 AM), `screener_builder.py`, `tool_smith.py`, `page_profiler.py`, `tool_promoter.py`.
- **Honest Remaining Limits (Not Code Bugs)**:
  1. **30 / 90 / 180-day forward proof**: `data/journal.db` was freshly archived on `2026-12-27` — **`0` matured reviews yet**; let daily runs accumulate real outcomes vs `NIFTY 500` before trusting edge.
  2. **Portfolio caps unconfigured**: Copy `portfolio.example.json` → `data/portfolio.json` (or edit in **Portfolio & Auth**) to activate real sector/drawdown/cash-floor caps.
  3. **Live watchlist write (`add_to_trendlyne_watchlist`)**: Still dry-run/HITL-gated by design.
  4. **Staging cleanup**: `16` unpromoted folders remain in `tl_tools/staging/` (`3` already promoted to `approved/`).
