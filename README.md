# Trendlyne Zero-Cost Multi-Agent Stock Researcher

A **₹0**, local-first multi-agent system on **Windows 10/11** that autonomously researches Indian stock opportunities (NSE/BSE) using your **existing standard Trendlyne web subscription** (no Trendlyne MCP add-on, no paid LLM APIs) and executes safe, **human-approved** actions (adding high-conviction stocks to your Trendlyne watchlist, saving Markdown reports, and sending free Telegram alerts).

> [!IMPORTANT]
> **Research Automation Only — Not Financial Advice or Auto-Trading.**
> No broker connections, no automated orders. Every watchlist addition and alert is gated by `interrupt_before=["executor"]` for explicit `y/n` approval, and paper mode keeps executor writes dry-run until calibration gates are promoted.

> [!TIP]
> **AI coding agent?** Read **[START_HERE_AI.md](START_HERE_AI.md)** first (60-second map of mission, architecture, rules, and known gaps — zero historical clutter).
> **Human / fresh clone?** Start with **[SETUP.md](SETUP.md)** for step-by-step Windows setup, Trendlyne screener/watchlist instructions, and a paste-ready onboarding prompt.

---

## Core Design Principles

1. **Zero-LLM Browser Extraction**: LLMs never touch raw HTML, screenshots, or accessibility trees. All navigation, CSV exports, ticker autocomplete lookups, and button clicks run through deterministic Playwright + Chrome CDP (`127.0.0.1:9222`).
2. **Deterministic Math & Caching Before AI Reasoning**: `pandas` filtering, TTL caching, pre-scoring (`rank_candidates`), delta checks (`scan_diff`), red-flag rules (`check_red_flags`), valuation/forensics (`valuation.py`), and calibration/maturation run in Python before or independently of any LLM.
3. **Low-Token Orchestration (v2/v3 Design)**: Market-first **playbook + bounded Commander** using a compact 1-line tool registry (~250 tokens — no `bind_tools` JSON bloat), concise capped outputs, `playbook.json` / `examples.json` memory, and a **zero-token hallucination guard** (`verifier.py` with source-tag scoped numeric grounding).
4. **Staged Tool Factory (v2 Design)**: Offline `Platform Scout` and `Tool Builder` agents propose and draft new read-only tools strictly in `tl_tools/staging/`; AST checks + `pytest` + explicit human `y/n` approval are required before promotion to `tl_tools/approved/`.
5. **Human-in-the-Loop Execution Gate**: LangGraph + `SqliteSaver` pauses at `interrupt_before=["executor"]` so you explicitly approve (`y/n`) every watchlist mutation or live alert before it executes. Paper mode and calibration gates (`PRIOR_ONLY`/`PAPER_ONLY`) keep automated execution disabled until real forward evidence clears criteria.
6. **Honest Evidence & Calibration**: Missing inputs are reported explicitly (`INSUFFICIENT`/`missing`), LLM arithmetic is verified against grounded evidence, and forward edge is measured only from matured 30/90/180/365-day outcomes vs the NIFTY 500 price-index proxy (not official TRI).

---

## ₹0 Tech Stack

| Layer | Choice | Cost |
| --- | --- | --- |
| OS & Scheduler | Windows 10/11 + Task Scheduler (`run_scan.ps1`, `run_bench.ps1`, `run_scout.ps1`, `run_maturation.ps1`) | ₹0 |
| Runtime | Python 3.12 + `pandas` + `playwright` (CDP port `9222`) | ₹0 |
| Browser | Real signed-in Google Chrome (`chrome_profile`) | ₹0 |
| Orchestration | `langgraph` + `SqliteSaver` (SQLite checkpointing) | ₹0 |
| Commander LLM | `gemini-3.1-flash-lite` (Google AI Studio free tier) | ₹0 |
| Analyst LLM | `gemini-3.1-flash-lite` + `.with_fallbacks([openai/gpt-oss-120b])` (independent `analysis_memo` before scoring) | ₹0 |
| Critic LLM (Cross-Provider) | `openai/gpt-oss-120b` (Groq) primary + `.with_fallbacks([gemini-3.1-flash-lite])` (Pre-Mortem framing) | ₹0 |
| Optional Offline LLM | Ollama (local weights, if zero cloud calls are desired) | ₹0 |
| Market Data (Read-Only) | Upstox V3 historical candles + BSE/NSE public corporate announcements JSON + public Yahoo/Tickertape/CNN macrosentiment | ₹0 extra |
| Alerts | Timestamped Markdown reports in `exports/` + optional Telegram Bot API | ₹0 |
| Trendlyne Access | Existing standard web subscription | ₹0 extra |

---

## Documentation Index

| Document | Purpose |
| --- | --- |
| [START_HERE_AI.md](START_HERE_AI.md) | **AI coding agent quick-start (read first!)**: 60-second mission, end-to-end diagram, repo map, hard rules, and honest gaps |
| [SETUP.md](SETUP.md) | **Fresh-clone onboarding (human + coding agent)**: step-by-step install, `.env`, Trendlyne setup, repo map, and paste-ready agent prompt |
| [ARCHITECTURE.md](ARCHITECTURE.md) | System diagram, directory structure, component specs (`config.py`, `tools.py`, `graph.py`, `tl_tools/`, `maturation`, `valuation`, `platform_scout.py`) |
| [AGENTS.md](AGENTS.md) | LangGraph `ResearchState`, node specs, Gemini/Groq fallback, Critic, retry loop, HITL gate, research-desk phases 0–9 |
| [SYSTEMATIC_RESEARCH_DESK_PLAN.md](SYSTEMATIC_RESEARCH_DESK_PLAN.md) | Detailed Phase 0–9 blueprint/status: evidence lake, lenses, theses, sell state, calibration, maturation, valuation/forensics |
| [TRENDLYNE_AUTOMATION.md](TRENDLYNE_AUTOMATION.md) | Chrome CDP (`9222`), CSV export workflow, autocomplete ticker lookup, `.dropdown-menu.wldd` watchlist flow, live query gotchas |
| [DATA_MODEL.md](DATA_MODEL.md) | `ResearchState` fields, CSV/snapshot/filings payloads, `journal.db`, `cache.db`, `SqliteSaver`, calibration/maturation artifacts |
| [SCORING_FRAMEWORK.md](SCORING_FRAMEWORK.md) | Deterministic filters, `rank_candidates`, `check_red_flags`, `verifier.py`, Critic, 5-state action taxonomy, Phase 7–9 formulas |
| [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md) | Historical Sprint 1–4 plan, v2 roadmap, and remaining manual/optional steps (current offline suite: **725 passed, 2 warnings**) |
| [TESTING_STRATEGY.md](TESTING_STRATEGY.md) | **5-tier honest testing strategy** for future coding agents (offline, security, live read-only, UI/SSE audit, forward edge) |
| [SYSTEM_BRIEF.md](SYSTEM_BRIEF.md) | Standalone executive overview, Mermaid diagram, live URLs, and command cheat sheet |
| [USER_GUIDE.md](USER_GUIDE.md) | **Operator handbook**: pre-flight checks, one-click `Run Full Analysis`, 14 UI tabs, all 11 live screeners, valuation/forensics, maturation, tool promotion, and troubleshooting |
| [SECURITY_AND_COMPLIANCE.md](SECURITY_AND_COMPLIANCE.md) | Zero-bypass rules, Chrome profile safety, `.env` hygiene, read-only Upstox/BSE/NSE bounds, staged tool factory, grounding/calibration guardrails |

---

## Current Status (2026-12-30)

**Workspace**: `d:\Projects\trendlyne_automation_researcher` (`origin/master` at `https://github.com/ANUPBAGUL/Trendlyne_automation.git`; all paths resolve from `BASE_DIR`).

- **Implemented & Verified (`725 passed, 2 warnings` offline `pytest` at `6c74898`; live scans `scan_20261230_012818_261685` & `scan_20261230_020151_732653` + direct Groq Pre-Mortem Critic verified)**:
  - **2026-12-30 Strategy & Research Upgrades (`17f755b` → `89dc1cd`)**: Two-Score separation (`business_score` vs `timing_score`, protecting Grade-A compounders on `CORE_WATCH`), **Multibagger Seed** diagnostic + `multibagger` & `event_1d` horizon profiles, tax-aware `SLEEVE_RULES` (STCG vs LTCG hurdles), `consensus_target` demoted to diagnostic `consensus_reference` (`valuation_base` → `high_52w` → `swing_high_20d`), horizon-matched stops (`swing` `3%+` vs `long_term` `8–25%`), `tl_tools/core/universe.py` (14d hard-block cooldowns + curated core universe), un-anchored Analyst (`analysis_memo`, valid citation tags) + cross-provider Groq Pre-Mortem Critic, `1,200`-char PDF preservation, `group_insider` dedupe + `₹1.0 Cr` noise filter, `tl_tools/core/tool_lifecycle.py`, and López de Prado validation math (`deflated_sharpe_ratio`, `purged_embargoed_splits`, `probability_of_backtest_overfitting`).
  - **One-Click Full Pipeline & Setup**: Global **`Run Full Analysis`** sidebar button (`POST /api/pipeline/run-full` — pre-flight checks → feed & pulse refresh → 2-screener union + CSV export + scan → report + journal → Bench sync → auto-open Story Replay, strictly dry-run/report-only) + `setup_system.bat` + `upstox_auth.py` (`--check`, masked `--update-token`, `--oauth`).
  - **Local Research Desk Story UI (14 tabs)**: `ui_server.py` (FastAPI loopback `127.0.0.1:8765`, `Cache-Control: no-store`, strict loopback Host/Origin guard, `confirm=true` mutations, SSE streaming, zero-secret-leak APIs, `errors: []`) + zero-build `.innerHTML`-free SPA (`ui/index.html`, `ui/styles.css`, `ui/app.js`): Story Replay (zero-token **Executive Brief** card, full replay, HITL `y/n`), **Discovery Desk** (lens/eligibility funnel + scorecard), **Market Today** (`Alpha Signals` + regime/hysteresis + playbook + macro/sentiment/rotation), Recommended Stocks, Tracking Bench, **Theses & Sell State** (thesis registry/sell-state + read-only Event Timeline), Stock Dossier, Radar & Audit, Backtest Lab, Run Lab (SSE scans + single-stock + read-only sandbox), **Portfolio & Auth** (portfolio editor, Upstox token check/updater, Reports Archive, allowlisted Windows Task Scheduler, cache maintenance), Curiosity & Tools (Atlas/PIT/Sync Diff, staging-only builders), Journal & Edge (scan quality, ablation, Attribution/Shadow Lab, fast/slow calibration), and **Guide & Checklist** (live auto-detected setup checklist).
  - **Core Pipeline & Opportunity Discovery**: `graph.py` (`SqliteSaver`, **5-regime playbook matrix**, 2-session regime hysteresis + `VIX >= 22` crash override, `MMI >= 75` **`0.75x`** sizing multiplier, opt-in `--allow-retry`, `--skip-if-unchanged` holiday gate, **2-screener opportunity union**, **Stage-1 Upstox pre-screen** `ACTIVE_SETUP` vs `REVERSAL_WATCH` + 3-day freshness rotation, per-screener `SCREENER_FILTERS`, `100%` `rank_candidates` alias coverage, non-blocking `BSE_ONLY` tag, `all_candidates`/`all_snapshots` retention, deterministic vol/drawdown sizing, explicit LLM timeout + attempt/token accounting including aggregate provider error types, `NO ACTIVE ORDER` for watch-only/`NONE`-size picks) + `single_stock_research.py` (quant/valuation/forensics/guard parity, guarded bench audit updates).
  - **Deterministic Valuation & Forensics (Phase 9)**: `tl_tools/core/valuation.py` computes forensic checks (Piotroski, leverage with BFSI exemption, promoter pledge, Sloan accruals, Altman distress, negative profit, revenue/profit divergence, earnings deceleration, ROE/ROCE reversion) and a two-stage earnings-multiple scenario valuation (bear/base/bull, expected upside, reverse-implied growth, peer-relative PE/ROE/ROCE/growth spreads, explicit proxy/missing warnings, non-finite/bounds guards) plus a pure FCFF DCF helper for future cash-flow inputs. Wired into Signal Cards (`VALUATION:`/`FORENSICS:`), Critic bundles, verifier critical-forensic caps, Markdown reports, single-stock reports, and additive `journal_entries.valuation_json`/`forensics_json`.
  - **Automated Outcome Maturation & Calibration (Phases 7–8)**: `thesis_review.py` + `tl_tools/core/pool_calibration.py`/`thesis_calibration.py` (30/90/180/365d outcomes, pooled axis IC/lens expectancy, Brier/ECE/EV IC/net expectancy, paper gate) and `tl_tools/core/maturation.py` + `run_maturation.py`/`run_maturation.ps1` (offline-first; bounded `--online`; strict `as_of`; cached/memoized/budgeted journal review; atomic `data/maturation_status.json`; nonzero error exit; never mutates watchlists/portfolio/config). Allowlisted Windows tasks: `TrendlyneBenchTracker` (Mon–Fri 16:00), `TrendlynePlatformScout` (Sundays 10:00), `TrendlyneOutcomeMaturation` (Mon–Fri 16:15).
  - **Network Reliability**: `tl_tools/core/net.py` (`prefer_ipv4_if_enabled()`, opt-out `TL_ALLOW_IPV6=1`) eliminates `25–40×` Windows dead IPv6 connect hangs (`upstox_gate`: `30.66s → 0.74s`, `global_macro`: `100.27s → 4.12s`, `/api/market/refresh`: `~123s → 8.71s`).
  - **Tracking Bench & Backtest Lab**: `bench_tracker.py` (structured `trigger_rule_json` incl. `min_vol_ratio` enforcement across all trigger kinds, `NSE_EQ`/`BSE_EQ|<ISIN>` fallback, `TrendlyneBenchTracker` Mon–Fri 16:00 with `--skip-if-unchanged`) + `backtest_lab.py`.
  - **Deterministic Core (`tl_tools/core/`)**: `cache.py`, `rules.py`, `scoring.py`, `valuation.py`, `maturation.py`, `portfolio.py` (+ `portfolio_analytics.py`), `verifier.py`, `journal.py` (incl. `scan_quality` ablation + LLM usage/timeout columns), `memory.py`, `net.py`, `signal_card.py`, `evidence.py`, `evidence_scorecard.py`, `lenses.py`, `thesis.py`, `expectancy.py`, `flows.py`, `thesis_tracker.py`, `events.py`, `event_extraction.py`, `atlas.py`, `pit.py`, `sync_diff.py`, `divergence.py`, `attribution.py`, `validation.py`, `costs.py`, `walkforward.py`, `benchmark.py`, `pool_calibration.py`, `thesis_calibration.py`, `corp_actions.py`, `read_only_fetch.py`.
  - **Hardening (`Phases 0–9`)**: clean-clone test fixtures, fail-closed ASM/GSM + snapshot parsing, Radar floor 5 with verifier-downgraded picks report-only, top-2 finalist financials/shareholding enrichment, fail-closed watchlist mutation, idempotent journal/PIT writes, strict loopback Host/Origin + `confirm=true` mutations, AST-audited staged test bundles + redirect guards, Scout/loader/attribution error surfacing, LLM timeout/token/error accounting, numeric-only market evidence + source-tag scoped verifier grounding, critical-forensic cap precedence, strict JSON non-finite guards, and bounded journal-review fetch caches.
  - **Approved Read-Only Data Modules (`tl_tools/approved/`)**:
    - `market_pulse.py`, `upstox_data.py`, `global_macro.py`, `external_sentiment.py`, `asm_gsm_guard.py`, `upcoming_events.py`, `market_events.py`, `nse_corporate_actions.py`, `superstars_feed.py`, `swot_checklist.py`, `discover_bank.py`, `stock_notes.py`.
    - `trendlyne_alpha.py` — 6 live-verified feeds (`participants_oi`, `industry_results`, `broker_actions`, `discover_alerts`, `group_insider`, `equi_sector_breadth`).
    - `stock_section.py` — **10 finalist sections**: `shareholding`, `monthly_mf`, `financials`, `deals`, `buy_sell_zone`, `research_reports`, `corporate_actions`, `delivery`, `consensus`, and `insider_sast` (`180d` recency guard).
    - `nse_announcements.py` — BSE/NSE JSON + **top-1 material official PDF excerpt** via `pdfplumber` (allowlisted HTTPS hosts, `3 MB`, `8s`, `3` pages, `1,200` chars).
  - **Live Screeners (`11` configured)**: Original `9` + **`rising_delivery` (`82566`)** and **`pre_results_growth` (`479184`)**.
  - **Approved Screener Plugins (`tl_tools/approved/`)**: `cashflow_margin_expanders`, `debt_reduction_rerating`, `ocf_compounders_5y`, `rel_sector_compounders`, `self_pe_reset_compounders` (`SIGNATURE_COLUMNS` gated; included in `pytest.ini` `testpaths`).
  - **Offline Meta / Curiosity**: `platform_scout.py` (`TrendlynePlatformScout` Sundays 10:00 AM), `run_maturation.py`/`run_maturation.ps1`, `thesis_review.py`, `shadow_runner.py`, `screener_builder.py`, `tool_smith.py`, `page_profiler.py`, `tool_promoter.py`.
- **Honest Remaining Limits (Not Code Bugs)**:
  1. **30 / 90 / 180 / 365-day forward proof**: as of `2026-12-29` there are **0 matured reviews/theses** in `data/journal.db`; `calibration.json` remains `PRIOR_ONLY` and the paper gate remains `PAPER_ONLY`. Let daily runs accumulate outcomes before trusting edge. Paper-mode flags stay OFF (`ENABLE_EV_SIZING=False`, `DECISION_POLICY="legacy"`, `ENABLE_CALIBRATED_PROBABILITIES=False`; `EVENT_EXTRACTION_ENABLED=False`).
  2. **Valuation v1 is an earnings-power proxy**: `valuation.compute_valuation` uses PAT/PE scenario math (explicitly not a full FCFF DCF because multi-year OCF/capex fields are not reliably present). Treat `warnings`/`coverage_pct`/`confidence` and `INSUFFICIENT` outputs accordingly; `compute_fcff_dcf` is library-only until cash-flow inputs are available.
  3. **Portfolio caps unconfigured**: Copy `portfolio.example.json` → `data/portfolio.json` (or edit in **Portfolio & Auth**) to activate real sector/drawdown/cash-floor caps.
  4. **Live watchlist write (`add_to_trendlyne_watchlist`)**: Remains HITL-gated and paper-mode dry-run by design; first real add click stays manual/opt-in.
  5. **Staging cleanup**: `19` folders exist in `tl_tools/staging/` — `5` promoted copies remain alongside `approved/`, and `14` await review (`11` Tier A pure filters + `3` Tier B live connectors: `events_calendar`, `insider_trades`, `sector_analysis`).
