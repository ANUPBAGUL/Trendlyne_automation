# System Architecture

> [!NOTE]
> **Implementation Status (2026-12-23)**:
> - **Implemented & Tested (`672 passed, 2 warnings` offline `pytest`, workspace + clean clone, 2026-12-29)**: Full v1–v3 daily pipeline (`market_pulse` + Upstox NIFTY DMA -> `commander` -> `screener` -> `researcher` + Upstox OHLCV + BSE/NSE filings -> `analyst` -> conditional cross-model `critic` + `verifier.py` -> HITL `executor`), `tl_tools/core/`, `tl_tools/approved/`, `screener_builder.py` (catalog-validated), `tool_promoter.py`, `journal_review.py`, and offline `platform_scout.py` + `run_scout.ps1`.
> - **Manual UI Setup Pending**: Creating the 4 target watchlists in Trendlyne and saving custom screener URLs (`Page Size: 50`) into `config.SCREENERS`.

## v2 Target Flow: Bounded Planner–Tool Orchestrator

```mermaid
flowchart TD
    TRIG["Trigger: Manual CLI / Task Scheduler (run_scan.ps1)"] --> CHROME["Real Chrome (127.0.0.1:9222, chrome_profile)"]
    TRIG --> CACHE["TTL Cache (data/cache.db)"]

    subgraph DAILY["Daily Runtime (2–4 LLM calls, ~2.5k–5k tokens)"]
        PULSE["1. Market Pulse + Regime Rules\n(0 LLM tokens; cached 30–60m)"]
        ORCH["2. Orchestrator / Planner (LLM)\n1-line tool menu + regime -> ResearchPlan"]
        RUN["3. Deterministic Tool Runner (tl_tools/approved/)\nBudget-capped + rank_candidates + scan_diff + check_red_flags"]
        CHECK{"Evidence gap?\n(budget left & replans < 2)"}
        REPLAN["Optional 1-Shot Re-Plan (LLM)"]
        ANA["4. Honest Analyst + Critic (LLM)\nConcise capped output; NO_ACTION allowed"]
        VER["5. Zero-Token Hallucination Guard\n(verifier.py: grounding, tags, contradictions, hard gate)"]
        GATE["6. HITL Pause: interrupt_before=['executor'] (y/n)"]
        EXEC["Executor (core: Watchlist Add + Honest Memo + Telegram)"]
    end

    subgraph OFFLINE["Offline / On-Demand Meta-Loop (0 daily tokens)"]
        SCOUT["Platform Scout\nAudits checkpoints.db + exports/ + free web docs"]
        BUILDER["Tool Builder\nWrites read-only tool into tl_tools/staging/"]
        PROMOTE["AST Check + pytest + Human y/n\nPromotes staging/ -> approved/"]
    end

    PULSE --> ORCH --> RUN --> CHECK
    CHECK -- "Yes" --> REPLAN --> RUN
    CHECK -- "No" --> ANA --> VER --> GATE
    GATE -- "y" --> EXEC
    GATE -- "n" --> END["Log REVIEWED_DECLINED & Save Report"]

    PULSE <--> CACHE
    RUN <--> CACHE
    PULSE <--> CHROME
    RUN <--> CHROME
    EXEC <--> CHROME
    CHROME <--> TL["Trendlyne Web App"]
    SCOUT -. "tool_gap memo" .-> BUILDER -.-> PROMOTE -.-> RUN
```

## v1 Current Flow (Implemented Today)

```text
START -> commander -> screener -> researcher -> analyst -> should_retry?
  ├─ Pass 1 & not llm_fallback_used & <2 ADD_TO_WATCHLIST & distinct backup -> prepare_retry -> screener
  └─ else -> [HITL PAUSE: interrupt_before=['executor']] -> y/n -> executor -> END
```

---

## Core Architecture Rules

1. **Zero-LLM Browser Extraction**: LLMs never inspect raw HTML, screenshots, or accessibility trees. Playwright + Chrome CDP handles every navigation, CSV download, autocomplete search, snapshot scrape, and button click deterministically.
2. **Deterministic Math & Caching Before AI Reasoning**: `pandas`, TTL caching, pre-scoring (`rank_candidates`), delta filtering (`scan_diff`), and red-flag checks (`check_red_flags`) run in pure Python before any LLM sees data.
3. **Compact 1-Line Tool Registry (No `bind_tools` Bloat)**: Never bind 20–30 full JSON tool schemas to every LLM call (~3k–6k wasted tokens/call). Expose tools as a static 1-line menu (~250 tokens total) inside the Orchestrator's Pydantic `ResearchPlan` prompt.
4. **Zero-Token Hallucination Guard**: Every LLM evaluation passes deterministic numeric grounding, tool-source verification, contradiction rules, and hard action gates (`verifier.py`) before reaching human review.
5. **Staged Tool Factory (Human-Gated Expansion)**: An offline Tool Builder agent may write new **read-only** tools only into `tl_tools/staging/`. Nothing enters `tl_tools/approved/` without passing `py_compile`, `pytest`, AST safety checks, and explicit `y/n` approval.
6. **Human-in-the-Loop Execution Gate**: `SqliteSaver` + `interrupt_before=["executor"]` guarantees **zero** watchlist mutations or live outbound alerts occur without explicit `y` confirmation.

---

## Directory & File Structure

All paths resolve relative to `BASE_DIR = Path(__file__).resolve().parent` (currently `d:\Projects\trendlyne_automation_researcher`; portable across directories).

```text
trendlyne_automation_researcher/
├── README.md
├── ARCHITECTURE.md
├── AGENTS.md
├── TRENDLYNE_AUTOMATION.md
├── DATA_MODEL.md
├── SCORING_FRAMEWORK.md
├── IMPLEMENTATION_PLAN.md
├── SECURITY_AND_COMPLIANCE.md
├── .env                        # (Gitignored) GROQ_API_KEY, GOOGLE_API_KEY, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
├── .env.example                # Non-secret template
├── .gitignore                  # Excludes chrome_profile/, exports/, data/, .env, *.db
├── requirements.txt            # Pinned compatible package ranges
├── config.py                   # SCREENERS, FILTERS, FILTER_BOUNDS, REQUIRED_FILTERS, SELECTORS, LIMITS, MODELS
├── tools.py                    # v1 deterministic Playwright CDP + pandas + Telegram/report tools
├── graph.py                    # LangGraph ResearchState, nodes, fallbacks, retry/merge, HITL CLI
├── sprint1.py                  # Standalone Sprint 1 CSV export & column-header verifier
├── open_chrome.bat             # One-click debug Chrome launcher (127.0.0.1:9222)
├── run_scan.ps1                # Launches debug Chrome (if closed) and runs graph.py (-DryRun, -ReportOnly)
├── run_scout.ps1               # Runs offline Platform Scout weekly (-Offline, -StageTop, -RegisterWeeklyTask)
├── platform_scout.py           # Offline curiosity, gap-finder & cost auditor (stages drafts to staging/)
├── screener_builder.py         # Catalog-validated custom Trendlyne screener & staged tool generator
├── tool_promoter.py            # AST security audit + py_compile + pytest + human y/n promoter
├── journal_review.py           # 0-token multi-horizon (30/90/180/365d) excess return reviewer vs NIFTY 50
├── pytest.ini                  # testpaths = tests tl_tools/approved + --import-mode=importlib (isolates staging/)
├── tests/                      # 65 offline unit & integration tests passing
│   ├── test_offline.py
│   ├── test_v2_core.py
│   ├── test_v2_stage2.py
│   ├── test_v3_researcher.py
│   ├── test_tool_factory.py
│   ├── test_upstox_and_journal.py
│   ├── test_nse_announcements.py
│   ├── test_platform_scout.py
│   └── test_stock_sections_and_superstars.py
├── tl_tools/                   # Modular read-only tool & plugin factory (MCP-ready)
│   ├── core/                   # Trusted: cache.py, rules.py, verifier.py, journal.py, memory.py
│   ├── approved/               # Live read-only tools: market_pulse.py, upstox_data.py, nse_announcements.py,
│   │                           #   stock_section.py, superstars_feed.py
│   ├── staging/                # Draft tools (5 validated screeners staged; NEVER auto-imported)
│   └── registry.py             # Compact 1-line menu generator (strictly ignores staging/)
├── exports/                    # (Gitignored) Downloaded CSVs, report_*.md & scout_memo_*.md
├── chrome_profile/             # (Gitignored) Dedicated signed-in Chrome user-data-dir
└── data/                       # (Gitignored) checkpoints.db, cache.db, journal.db, examples.json, playbook.json,
                                #   trendlyne_params_india.json, screener_specs/, curiosity_backlog.json, scout_memos/, screenshots/
```

---

## Component Specifications

### `config.py` (Centralized Configuration & Selectors)
Isolating selectors and thresholds in one file means UI changes on Trendlyne require editing a single line instead of touching agent code:
- **`SCREENERS`**: Strategy dictionary mapping `"quality_growth"`, `"momentum_breakout"`, and `"backup_value"` to saved Trendlyne screener URLs. Placeholder URLs are filtered out automatically before LLM routing.
- **`FILTERS` / `FILTER_BOUNDS` / `REQUIRED_FILTERS`**: Hard `pandas` cutoffs mapped to verified CSV columns (`FILTER_COLUMNS`), with hardcoded min/max bounds and non-nullable required disqualifiers so LLMs cannot weaken safety caps.
- **`SELECTORS`**: Verified Trendlyne locators (`EXPORT_DROPDOWN`, `EXPORT_THIS_TABLE_OPT`, `EXPORT_BTN`, `SEARCH_INPUT`, `WATCHLIST_BTN`, `WATCHLIST_MODAL_ITEM`, `WATCHLIST_SAVE_BTN`).
- **`LIMITS`**: `max_filtered_rows=10`, `max_deep_snapshots=5`, `max_snapshot_chars=2500`, `delay_min_sec=2.0`, `delay_max_sec=3.0`, `min_conviction_for_action=7`, `min_conviction_for_radar=5`, `min_opportunities_before_retry=2`, `llm_timeout_sec=30`, `llm_max_retries=2`, `llm_backoff_base_sec=1.0`.
- **`MODELS`**: `commander="gemini-3.1-flash-lite"`, `analyst="gemini-3.1-flash-lite"`, `analyst_fallback="openai/gpt-oss-120b"`, `critic="gemini-3.1-flash-lite"`, `critic_fallback="openai/gpt-oss-120b"`.

### `tools.py` (v1) → `tl_tools/` (v2 Planned)
Every browser function attaches to `http://127.0.0.1:9222` (`config.CDP_URL`) via `chromium.connect_over_cdp`, opens a temporary tab (reused across the `researcher` pass), executes with polite 2–3s delays, and closes cleanly:

- **v1 Implemented**:
  1. `export_and_filter_screener_with_meta(screener_url, filters, screener_key)` — CSV download + HTML-page validation + `applied_filters`/`skipped_filters` tracking.
  2. `navigate_to_stock_by_ticker(page, ticker, stock_name=None)` — autocomplete navigation with `"Show only Indian results"`, BSE company-name fallback, and strict `/equity/<id>/` URL verification.
  3. `inspect_stock_snapshot(ticker, stock_name=None)` / `_capture_snapshot_on_page` — compact snapshot strictly `<= 2,500` chars including `char_count`.
  4. `add_to_trendlyne_watchlist(ticker, watchlist_name, dry_run, stock_name)` — idempotent add-only flow (still requires one live UI test).
  5. `send_summary_alert(report_text, title, send_telegram)` — Markdown export + optional chunked Telegram push.
- **v2 Planned** (in `tl_tools/`):
  - `core/cache.py` — TTL SQLite/JSON cache (shareholding/financials `24h–7d`, market pulse `30–60m`, CSVs `4–12h`).
  - `core/rules.py` — `compute_market_regime`, `rank_candidates`, `scan_diff`, `check_red_flags`.
  - `core/verifier.py` — zero-token hallucination guard (numeric grounding, source tags, contradictions, hard action gate).
  - `approved/market_pulse.py` — `/markets-today-loggedin/` regime digest (indices, breadth, VIX, FII/DII, sectors, top 3 headlines).
  - `approved/stock_section.py` — targeted deep reads (`shareholding`, `financials`, `technicals`, `deals_news`) only for 2–3 finalists.
  - `approved/sector_peers.py` — peer median valuation/DVM percentile check.
  - `registry.py` + `tool_promoter.py` — 1-line menu generator + AST/pytest promotion gate from `staging/` to `approved/`.

### `graph.py` (Multi-Agent State Machine)
- **State**: `ResearchState` persisted via `SqliteSaver` (`data/checkpoints.db`).
- **Commander (v1) → Orchestrator (v2)**: `gemini-3.1-flash-lite` picks screener + bounded filter overrides (v1), evolving to a market-aware `ResearchPlan` over the 1-line tool registry with `max_replans` budget (v2).
- **Analyst / Critic**: `gemini-3.1-flash-lite` primary wrapped with `.with_fallbacks([openai/gpt-oss-120b])`; concise capped Pydantic outputs, explicit `NO_ACTION` support, hallucination guard verification, and Pass 1+2 winner merging.
- **Future MCP Exposure**: Keeping `tl_tools/approved/` + `registry.py` standalone allows wrapping the exact same approved read-only tools as a local MCP server later with zero tool rewrites.

---

## Risk Mitigation Matrix

| Risk | Built-In Mitigation |
| --- | --- |
| Trendlyne anti-bot / account flag | Real signed-in Chrome (`chrome_profile`), 2–3s polite delays, single reused tab per pass, strict page-load budget, TTL caching |
| Wrong-page scraping (e.g., BSE codes) | Strict `/equity/<id>/` URL + symbol/name verification; raises error instead of returning homepage |
| LLM hallucinations / spin | Zero-token `verifier.py` (ticker allowlist, numeric grounding, source tags, contradiction checks, hard action gate) |
| Free API quota exhaustion (429) | Deterministic tools + TTL cache + `scan_diff` + 1-line tool menu + concise output caps + Groq/Gemini fallback |
| Unreviewed AI-written tools | Tool Builder writes only to `tl_tools/staging/`; AST check + `pytest` + human `y/n` required before promotion to `approved/` |
| Accidental un-watchlisting | Add-only v1, inspects button state before clicking; skips already-listed stocks |
| Unintended actions | `SqliteSaver` + `interrupt_before=["executor"]` blocks mutations without explicit `y` |
| Selector drift | All locators centralized in `config.py` with clear failure screenshots |

---

## Local Environment Status (Verified 2026-12-25)

- **Python**: `3.12.6`
- **Chrome**: `C:\Program Files\Google\Chrome\Application\chrome.exe` (present)
- **Installed dependencies**: pinned compatible ranges in `requirements.txt` (includes `fastapi`, `uvicorn`, `pydantic`, `playwright`, `pandas`, `langgraph`, `langgraph-checkpoint-sqlite`, `langchain-groq`, `langchain-google-genai`, `python-dotenv`, `requests`, `pytest`).

## 2026-12-25 Architecture Delta

- **New Approved Read-Only Modules (`tl_tools/approved/`)**: `global_macro.py` (Yahoo Finance 6-asset macro backdrop), `asm_gsm_guard.py` (`803` active ASM/GSM surveillance tickers, `24h` cache), `upcoming_events.py` (official NSE `/api/event-calendar` JSON, `59` upcoming tickers, `6h` cache), plus standalone Upstox `india_vix` backfill with TTL-safe `remaining_ttl` in `market_pulse.py`.
- **Upstox Enrichment (`upstox_data.py`)**: Added `fetch_market_internals` (India VIX, 4 broad cap indices, 9-sector 1M rotation), `avg_tv_cr_20d`, `atr_14_pct`, `swing_low_20d`, `swing_high_20d`, `max_gap_down_20d_pct`, and `BSE_EQ|<ISIN>` compatibility.
- **New Entry Points**: `setup_system.bat`, `upstox_auth.py`, `single_stock_research.py` (full guard & sizing parity), `bench_tracker.py` (`21/21` NSE+BSE CSV ISIN resolution + `TrendlyneBenchTracker` scheduled task), `backtest_lab.py`.
- **Pipeline Hardening (`graph.py`)**: IST date/session/results-season header, `all_candidates`/`all_snapshots` cross-pass retention, explicit `HORIZON_PROFILES` precedence guard, trimmed Analyst prompt (snapshotted finalists only), Critic enriched with `surveillance`/`upcoming_events`/`sector_rotation`/`book_context`, and purely deterministic vol/drawdown sizing.

## 2026-12-27 Architecture Delta (`08fac51` → `382687f`)

- **Zero-Token Quant Engine (`tl_tools/core/scoring.py`)**: Computes `quant_score`, `quant_coverage_pct`, `quant_action`, and mathematically grounded trade plans (`entry_zone`, `invalidation_price`, `trigger_rule`) strictly from real inputs with whitespace-insensitive Trendlyne aliases.
- **Portfolio-Aware Sizing (`tl_tools/core/portfolio.py`, `portfolio.example.json`)**: Loads optional gitignored `data/portfolio.json` (never fabricates holdings/cash) and enforces real drawdown brakes, sector caps, deployable cash floor, max positions, and single-stock add-on headroom across `graph.py` and `single_stock_research.py`.
- **Research-Discipline & Security Hardening**:
  - `tl_tools/loader.py`: `SIGNATURE_COLUMNS` gating skips approved plugins missing required CSV columns (`status="missing_columns"`).
  - `tl_tools/core/verifier.py`: Flags unqualified `entry_zone >8%` above LTP and emits `discipline_warnings`.
  - `tl_tools/core/journal.py`: Added `scan_quality` scorecard table; `get_open_radar_triggers()` now exposes `trigger_rule_json`.
  - `tl_tools/approved/upstox_data.py`: `check_radar_price_triggers()` prioritizes structured `trigger_rule_json` and hardens Unicode-dash prose fallback.
  - `tool_promoter.py`: Strict `TIER_A_ALLOWED_IMPORTS` allowlist and `TIER_A_BLOCKED_CALLS`.
  - `tools.py`: Priority-ordered `_cap_snapshot_dict()` compaction protects `red_flag_filings`, `financials_yoy`, `news_reaction`, and `upstox_tech`.
  - `tl_tools/core/rules.py`: Split `tape_1d` and `structural_trend` inside `compute_market_regime()`, added `Date Alignment Note`, deduplicated Gift Nifty headline in `market_pulse.py`.
  - `pytest.ini`: Includes `tl_tools/approved` (`672 passed, 2 warnings` offline `pytest`, workspace + clean clone).
- **Dashboard Honesty & Full Feature Parity (`5a1fe3c` → `ceeb26e`)**: `ui_server.py` + `ui/app.js` now sort CSVs by `st_mtime`, propagate real `errors: []`, remove silent `"NEUTRAL"`/`"OK"` defaults, expose **Market Today** & **Portfolio & Auth** (real `data/portfolio.json` editor, Upstox live check/masked updater, Reports Archive, allowlisted Windows Task Scheduler, `cache.db` Maintenance), full Bench actions, `scan_quality` scorecard, and `confirm=true` staging-only Builders (`Tool Smith`, `Screener Builder`, `Page Profiler`). Live watchlist writes stay HITL-gated.

## 2026-12-28 Architecture Delta (`9a4e19e` → `683ebf3`)

- **Flipped Opportunity Discovery Funnel (`config.py`, `tools.py`, `tl_tools/core/rules.py`, `graph.py`)**:
  ```text
  2-Screener Union (+1 TL page, per-screener SCREENER_FILTERS, max_rows=50, BSE_ONLY tag)
     │  (cross-screener overlap boosted; 100% whitespace-/alias-normalized rank_candidates)
     ▼
  Stage-1 Upstox OHLCV Pre-Screen (0 TL pages, up to 25 rows, cached 6h)
     │  + 3-day freshness rotation (avoids repeating the same 5 stocks)
     ├─ ACTIVE_SETUP (up to 3)   ──┐
     └─ REVERSAL_WATCH (up to 2) ──┴─► Finalist Trendlyne Snapshots (max 5)
                                         + Top-1 material BSE/NSE PDF excerpt (pdfplumber)
                                         + 2 signal-driven tabs (delivery / consensus / insider_sast)
                                         + Broker & Discover match alerts
  ```
- **5-Regime Matrix, Hysteresis & Sizing (`tl_tools/core/rules.py`, `graph.py`)**: Explicit `BULL_EXPANSION` / `BULL_PULLBACK` / `EARLY_RECOVERY` / `SIDEWAYS_CHOP` / `BEAR_DEFENSIVE` / `UNKNOWN` playbooks; 2-session `apply_regime_hysteresis()` (`meta:regime_hysteresis`, crash override `BEAR_DEFENSIVE` + `VIX >= 22`); `MMI >= 75` converted from hard breakout lockout to **`0.75x`** sizing multiplier; Pass 2 retry made opt-in (`--allow-retry` / Run Lab checkbox); Upstox NIFTY 50 bar-change holiday gate (`--skip-if-unchanged`).
- **Trendlyne Alpha Layer (`tl_tools/approved/trendlyne_alpha.py`, `stock_section.py`, `nse_announcements.py`)**:
  - `trendlyne_alpha.py`: 6 live-verified read-only feeds (`participants_oi`, `industry_results`, `broker_actions`, `discover_alerts`, `group_insider`, `equi_sector_breadth`) feeding `Market Context Brief` and **Market Today → Alpha Signals**.
  - `stock_section.py`: Expanded from `7` → **`10`** finalist sections with `delivery` (`24h`), `consensus` (`24h`), and `insider_sast` (`24h`, 180-day recency guard).
  - `nse_announcements.py`: Top-1 material official BSE/NSE PDF excerpt (`pdfplumber`, allowlisted HTTPS exchange hosts, `3 MB`, `8s`, `3` pages, `1,200` chars).
- **Network Reliability (`tl_tools/core/net.py`)**: `prefer_ipv4_if_enabled()` called in `main()` of `ui_server.py`, `graph.py`, and `bench_tracker.py` (opt-out `TL_ALLOW_IPV6=1`) eliminates `25–40×` Windows dead IPv6 connect hangs.
- **One-Click Dashboard Orchestration (`ui_server.py`, `ui/`)**: `12` tabs (added **Guide & Checklist**), global **`Run Full Analysis`** button (`POST /api/pipeline/run-full`: pre-flight → feeds+pulse → CSV export+scan → report+journal → bench sync → auto-refresh Story Replay, strictly dry-run/report-only), zero-token **Executive Brief** card (`0 Buy / Radar / Alert / Skip`), `Ablation (PB vs Cmd)` + **Feature Attribution & Shadow Lab** in **Journal & Edge**, **Trendlyne Semantic Atlas, PIT Memory & Sync Diff** in **Curiosity & Tools**, `delivery`/`consensus`/`insider_sast` in **Run Lab** Sandbox, and `Cache-Control: no-store` + `?v=20261228`.
- **Valuation, Forensics & Outcome Maturation (Phases 8–9)**: `tl_tools/core/valuation.py` computes deterministic forensic flags (Piotroski/leverage/pledge/Sloan/Altman/profit divergence/deceleration) and a two-stage earnings-multiple scenario valuation with reverse-implied growth, peer-relative PE/ROE/ROCE/growth, expected upside and explicit proxy/missing warnings, plus a pure FCFF DCF helper for future cash-flow data. Results flow into Signal Cards (`VALUATION:`/`FORENSICS:`), critic bundles, verifier critical-forensic caps (source-tag scoped grounding; numeric-only market context), Markdown reports, single-stock research parity, and additive `journal_entries.valuation_json/forensics_json`. `tl_tools/core/maturation.py` + `run_maturation.py`/`.ps1` automate outcome maturation and cached/bounded journal review (offline-first; bounded `--online`; strict `as_of`; nonzero error exit) writing atomic `data/maturation_status.json`; scheduled task `TrendlyneOutcomeMaturation` (Mon–Fri 16:15) is in the allowlist; derived `lenses` source tags are accepted when discovery ran; fallback/provider errors are surfaced in reports. Current baseline: **`672 passed, 2 warnings`** (offline `pytest`, workspace + clean clone).
- **Trendlyne-Native Dual-Track Spine (Phases 1–4)**: Single CDP/cache/journal spine with **Track A** (stable daily desk) + **Track B** (side-effect-suppressed shadow lab via `shadow_runner.py` → `data/shadow_runs.jsonl`), `tl_tools/core/atlas.py` (`41` features + `1,373`-param ontology wired into prompts & `verifier.py`), bi-temporal `data/pit_snapshots.db` (`tl_tools/core/pit.py`), read-only `tl_tools/core/sync_diff.py` (`GET /api/atlas`, `POST /api/sync/diff`), `tl_tools/core/divergence.py` (6 archetypes + PIT velocities), `tl_tools/approved/swot_checklist.py`, `tl_tools/approved/discover_bank.py`, HITL-gated `tl_tools/approved/stock_notes.py`, and honest `tl_tools/core/attribution.py` (`GET /api/attribution`). Current baseline: **`672 passed, 2 warnings`** (offline `pytest`, workspace + clean clone).
