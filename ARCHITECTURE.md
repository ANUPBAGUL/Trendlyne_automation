# System Architecture

> **New AI coding agent?** Read **[START_HERE_AI.md](START_HERE_AI.md)** first (60-second overview, repo map, hard rules, and known gaps).

> [!NOTE]
> **Implementation Status (2026-12-29)**:
> - **Implemented & Tested (`725 passed, 2 warnings` offline `pytest`)**: Full v1–v3 daily pipeline (`market_pulse` + Upstox NIFTY DMA -> `commander`/playbook -> `screener`/2-screener union -> `researcher` + Upstox OHLCV + BSE/NSE `1,200`-char PDF filings + 14d hard-block cooldowns -> un-anchored `analyst` (`analysis_memo`) -> cross-provider Groq Pre-Mortem `critic` + `verifier.py` -> `executor` HITL), `tl_tools/core/` (incl. `universe.py`, `tool_lifecycle.py`, Two-Score + Multibagger + DSR/PBO/purged CV), `tl_tools/approved/`, deterministic valuation/forensics (`valuation.py`), automated outcome maturation (`maturation.py`, `run_maturation.py/.ps1`, `thesis_review.py`), `screener_builder.py` (catalog-validated), `tool_promoter.py`, `journal_review.py`, offline `platform_scout.py` + `run_scout.ps1`, 14-tab FastAPI SPA (`ui_server.py` + `ui/`), and scheduled task `TrendlyneOutcomeMaturation` (Mon–Fri 16:15).
> - **Manual/External Setup Pending on a Fresh Clone**: Creating the 4 target watchlists in Trendlyne, saving/pasting custom screener URLs (`Page Size: 50`) into `config.SCREENERS` if personal IDs differ, registering scheduled tasks (`run_bench.ps1`/`run_scout.ps1`/`run_maturation.ps1 -RegisterWeekdayTask`), and optionally configuring `.env`/Upstox/Telegram. Forward calibration remains `PRIOR_ONLY`/`PAPER_ONLY` until matured outcomes exist.

## v2 Target Flow: Bounded Planner–Tool Orchestrator

```mermaid
flowchart TD
    TRIG["Trigger: Manual CLI / Task Scheduler (run_scan.ps1)"] --> CHROME["Real Chrome (127.0.0.1:9222, chrome_profile)"]
    TRIG --> CACHE["TTL Cache (data/cache.db)"]

    subgraph DAILY["Daily Runtime (2–4 LLM calls, ~8k–15k tokens/scan observed)"]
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

## v1/v3 Current Flow (Implemented Today)

```text
START -> commander (playbook + LLM) -> screener (union/pre-screen) -> researcher
  -> analyst (Signal Cards + compact market context + valuation/forensics)
  -> should_retry?
       ├─ Pass 1 & allow_retry & not llm_fallback_used & <2 strong picks & distinct backup
       │      -> prepare_retry -> screener
       └─ else -> critic (optional, conviction>=7) -> verifier (source-scoped grounding + hard caps)
             -> [HITL PAUSE: interrupt_before=['executor']] -> y/n -> executor -> END

Offline (0 LLM tokens, never mutates watchlists/portfolio/config):
  run_maturation.py/.ps1 -> thesis_review (pool + thesis calibration) + journal_review (cached/bounded)
    -> candidate_outcomes / thesis_outcomes / calibration.json / journal_reviews.json /
       exports/*_review_*.md / atomic data/maturation_status.json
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
├── README.md / ARCHITECTURE.md / AGENTS.md / SYSTEMATIC_RESEARCH_DESK_PLAN.md
├── SETUP.md / USER_GUIDE.md / SYSTEM_BRIEF.md / DATA_MODEL.md / SCORING_FRAMEWORK.md
├── TESTING_STRATEGY.md / SECURITY_AND_COMPLIANCE.md / TRENDLYNE_AUTOMATION.md / IMPLEMENTATION_PLAN.md
├── .env                        # (Gitignored) GROQ_API_KEY, GOOGLE_API_KEY, TELEGRAM_*, UPSTOX_ACCESS_TOKEN
├── .env.example                # Non-secret template
├── .gitignore                  # Excludes chrome_profile/, exports/, data/, .env, *.db
├── requirements.txt            # Pinned compatible package ranges
├── config.py                   # 11 SCREENERS, SCREENER_PROFILES/FILTERS, FILTERS/BOUNDS, SELECTORS, LIMITS,
│                               #   MODELS, VALUATION_*, JOURNAL_REVIEW_MAX_*, paper-mode/experimental flags
├── tools.py                    # Deterministic Playwright CDP + pandas + Telegram/report tools
├── graph.py                    # LangGraph ResearchState, nodes, playbook/hysteresis, valuation/forensics,
│                               #   fallbacks, retry/merge, report, persistence, HITL CLI
├── single_stock_research.py    # On-demand single-stock deep dive with full guard/valuation/sizing parity
├── bench_tracker.py            # Persistent tracked_positions/position_events lifecycle tracker
├── backtest_lab.py             # Offline Trendlyne backtest CSV forensic analyzer
├── event_radar.py / audit_report.py  # Event Radar + cross-source audit tools
├── journal_review.py           # 0-token multi-horizon (30/90/180/365d) reviewer vs NIFTY 500 proxy
├── thesis_review.py            # Calibration/maturation CLI: pool + thesis outcomes, calibration.json
├── run_maturation.py           # Combined maturation CLI (offline-first, bounded --online)
├── run_maturation.ps1          # Scheduler launcher + -RegisterWeekdayTask (TrendlyneOutcomeMaturation)
├── run_bench.ps1 / run_scout.ps1 / run_scan.ps1  # Scheduler launchers
├── shadow_runner.py            # Side-effect-suppressed Track B shadow run logger
├── open_chrome.bat / open_ui.bat / setup_system.bat / upstox_auth.py
├── platform_scout.py / screener_builder.py / tool_smith.py / page_profiler.py / tool_promoter.py
├── ui_server.py                # Loopback-only FastAPI backend + SSE + confirm-gated mutations
├── ui/                         # Zero-build .innerHTML-free SPA (14 tabs: index.html, styles.css, app.js)
├── pytest.ini                  # testpaths = tests tl_tools/approved + --import-mode=importlib
├── tests/                      # 672 offline tests passing (workspace + clean clone)
├── tl_tools/
│   ├── core/                   # Trusted: cache, rules, scoring, valuation, maturation, verifier, journal,
│   │                           #   memory, net, portfolio(+analytics), signal_card, evidence(+scorecard),
│   │                           #   lenses, thesis, expectancy, flows, thesis_tracker, events, event_extraction,
│   │                           #   atlas, pit, sync_diff, divergence, attribution, validation, costs,
│   │                           #   walkforward, benchmark, pool_calibration, thesis_calibration, corp_actions,
│   │                           #   read_only_fetch, db, clock, maintenance, pead_ranker
│   ├── approved/               # Read-only modules (market_pulse, upstox_data, global_macro, external_sentiment,
│   │                           #   asm_gsm_guard, upcoming_events, nse_announcements, market_events,
│   │                           #   nse_corporate_actions, trendlyne_alpha, stock_section, superstars_feed,
│   │                           #   swot_checklist, discover_bank, stock_notes) + 5 promoted screener plugins
│   ├── staging/                # Draft tools (19 folders: 5 promoted copies + 14 awaiting review; NEVER auto-imported)
│   └── registry.py             # Compact 1-line menu generator (strictly ignores staging/)
├── exports/                    # (Gitignored) CSVs, report_*/single_research_*/thesis_review_*/journal_review_*.md
├── chrome_profile/             # (Gitignored) Dedicated signed-in Chrome user-data-dir
└── data/                       # (Gitignored) checkpoints.db, cache.db, journal.db, pit_snapshots.db,
                                #   calibration.json, journal_reviews.json, maturation_status.json, portfolio.json,
                                #   event_llm_ledger.json, shadow_runs.jsonl, atlas/ontology, params/catalog files
```

---

## Component Specifications

### `config.py` (Centralized Configuration & Selectors)
Isolating selectors and thresholds in one file means UI changes on Trendlyne require editing a single line instead of touching agent code:
- **`SCREENERS` / `SCREENER_PROFILES` / `SCREENER_FILTERS`**: 11 configured screeners (`quality_growth`, `momentum_breakout`, `backup_value`, `smart_money`, `under_valued`, `rel_sector_compounders`, `rel_momentum_leaders`, `self_pe_reset_compounders`, `ocf_compounders_5y`, `rising_delivery`, `pre_results_growth`) with track/regime fit, breakout risk, ranking preset, and per-screener filter overrides. Placeholder URLs are filtered out before routing.
- **`FILTERS` / `FILTER_BOUNDS` / `REQUIRED_FILTERS`**: Hard `pandas` cutoffs mapped to verified CSV columns (`FILTER_COLUMNS`), with hardcoded min/max bounds and non-nullable required disqualifiers so LLMs cannot weaken safety caps.
- **`HORIZON_PROFILES` / `SLEEVE_RULES` / `CORE_LONG_TERM_SCREENERS` / `REGIME_PLAYBOOKS`**: 6 horizon profiles (`auto`, `event_1d` diagnostic-only, `swing_1w`, `positional_1m`, `long_term`, `multibagger`), STCG/LTCG tax-aware sleeve rules, core vs opt-in screener separation, and 5-regime playbook matrix (`BULL_EXPANSION`, `BULL_PULLBACK`, `EARLY_RECOVERY`, `SIDEWAYS_CHOP`, `BEAR_DEFENSIVE`, `UNKNOWN`).
- **`SELECTORS`**: Verified Trendlyne locators (`EXPORT_DROPDOWN`, `EXPORT_THIS_TABLE_OPT`, `EXPORT_BTN`, `SEARCH_INPUT`, `WATCHLIST_BTN`, `WATCHLIST_MODAL_ITEM`, `WATCHLIST_SAVE_BTN`).
- **`LIMITS` / evaluation constants**: `max_filtered_rows=10`, `max_deep_snapshots=5`, `max_snapshot_chars=2500`, `delay_min_sec=2.0`, `delay_max_sec=3.0`, `min_conviction_for_action=7`, `min_conviction_for_radar=5`, `min_opportunities_before_retry=2`, `llm_timeout_sec=30`, `llm_max_retries=2`, `llm_backoff_base_sec=1.0`, `VALUATION_*`, `CALIBRATION_MAX_FETCH_TICKERS=100`, `JOURNAL_REVIEW_MAX_ENTRIES=250`, `JOURNAL_REVIEW_MAX_FETCH_TICKERS=100`.
- **Paper-mode / experimental flags (default OFF/legacy)**: `ENABLE_EV_SIZING=False`, `DECISION_POLICY="legacy"`, `ENABLE_CALIBRATED_PROBABILITIES=False`, `EVENT_EXTRACTION_ENABLED=False`.
- **`MODELS`**: `commander="gemini-3.1-flash-lite"`, `analyst="gemini-3.1-flash-lite"`, `analyst_fallback="openai/gpt-oss-120b"`, `critic="openai/gpt-oss-120b"` (cross-provider Groq primary), `critic_fallback="gemini-3.1-flash-lite"`.

### `tools.py` (v1) → `tl_tools/` (Implemented Modules)
Every browser function attaches to `http://127.0.0.1:9222` (`config.CDP_URL`) via `chromium.connect_over_cdp`, opens a temporary tab (reused across the `researcher` pass), executes with polite 2–3s delays, and closes cleanly:

- **Implemented in `tools.py`**:
  1. `export_and_filter_screener_with_meta(screener_url, filters, screener_key, max_rows=50)` — CSV download + HTML-page validation + `applied_filters`/`skipped_filters` tracking + raw-row preservation.
  2. `navigate_to_stock_by_ticker(page, ticker, stock_name=None)` — autocomplete navigation with `"Show only Indian results"`, BSE company-name fallback, and strict `/equity/<id>/` URL verification.
  3. `inspect_stock_snapshot(ticker, stock_name=None)` / `_capture_snapshot_on_page` — compact snapshot strictly `<= 2,500` chars including `char_count` (priority compaction protects red-flag/financials/technicals fields).
  4. `add_to_trendlyne_watchlist(ticker, watchlist_name, dry_run, stock_name)` — idempotent add-only flow with DOM fail-closed behavior and zero fallback clicks (HITL/paper-mode guarded).
  5. `send_summary_alert(report_text, title, send_telegram)` — Markdown export + optional chunked Telegram push.
- **Implemented in `tl_tools/core/`**:
  - `cache.py` — SQLite TTL cache + `remaining_ttl`; `rules.py` — regime/playbook/hysteresis, session header, red flags, deterministic sizing; `scoring.py` — `compute_quant_score`/`compute_trade_plan`/`apply_quant_layer`.
  - `valuation.py` — deterministic forensics + two-stage earnings-multiple scenario valuation + pure FCFF DCF helper; `maturation.py` — atomic status + orchestration.
  - `verifier.py` — zero-token hallucination guard: numeric grounding (source-tag scoped; market context numeric-only), source tags, contradiction/semantic rules, critical-forensic caps with precedence, hard action gate, discipline warnings.
  - `journal.py` — `data/journal.db`, `scan_quality`, additive `valuation_json`/`forensics_json`; `signal_card.py` — bounded signal cards with valuation/forensics lines.
  - `evidence.py`/`evidence_scorecard.py`/`lenses.py`, `thesis.py`/`expectancy.py`/`flows.py`/`thesis_tracker.py`, `events.py`/`event_extraction.py`, `atlas.py`/`pit.py`/`sync_diff.py`/`divergence.py`/`attribution.py`, `validation.py`/`costs.py`/`walkforward.py`/`benchmark.py`/`pool_calibration.py`/`thesis_calibration.py`, `portfolio.py`/`portfolio_analytics.py`, `corp_actions.py`, `net.py`, `read_only_fetch.py`.
- **Implemented in `tl_tools/approved/`**:
  - `market_pulse.py` (`30m`), `upstox_data.py` (`6h`), `global_macro.py` (`1h`), `external_sentiment.py` (`1h`), `asm_gsm_guard.py` (`24h`), `upcoming_events.py` (`6h`), `nse_announcements.py` (`6h`), `market_events.py` (`2h–6h` feeds), `nse_corporate_actions.py` (`24h`), `trendlyne_alpha.py` (`4h–24h` feeds), `stock_section.py` (`12h–7d`, 10 sections), `superstars_feed.py` (`7d`), `swot_checklist.py` (`24h`/`7d`), `discover_bank.py` (`4h`), `stock_notes.py` (HITL mirror), plus 5 promoted screener plugins.

### `graph.py` (Multi-Agent State Machine)
- **State**: `ResearchState` persisted via `SqliteSaver` (`data/checkpoints.db`); see [DATA_MODEL.md](DATA_MODEL.md) for the full field list.
- **Commander / Playbook**: deterministic 5-regime playbook + hysteresis proposes/overrides screener selection; `gemini-3.1-flash-lite` Commander can refine screener/filter/plugin preferences within hard `FILTER_BOUNDS` (LLM cannot loosen safety caps).
- **Analyst / Critic**: Un-anchored **Analyst** (`gemini-3.1-flash-lite` primary → `openai/gpt-oss-120b` fallback) writes `analysis_memo` before scoring, citing only valid tags; **Critic** runs genuinely cross-provider (`openai/gpt-oss-120b` Groq primary → `gemini-3.1-flash-lite` fallback) with **Pre-Mortem** framing (`-30%` 12M failure test) on conviction `>= 7` finalists with `analysis_memo`, surveillance, events, rotation, book context, valuation, and forensics.
- **Verifier**: source-tag scoped numeric grounding, `±1%` relative tolerance (`0.1` floor), non-Cr currency ban, `invalidation_price < LTP`, semantic contradictions, entry-zone discipline, critical-forensic caps (`VERIFY_GAP`/`ALERT_ONLY`, fail-closed precedence), and deterministic size caps.
- **Maturation / Calibration (offline)**: `run_maturation.py`/`.ps1` → `maturation.py` → `thesis_review.py` + `journal_review.py`; `run_maturation.ps1 -RegisterWeekdayTask` registers allowlisted task `TrendlyneOutcomeMaturation` (Mon–Fri 16:15).
- **Future MCP Exposure**: Keeping `tl_tools/approved/` + `registry.py` standalone allows wrapping the exact same approved read-only tools as a local MCP server later with zero tool rewrites.

---

## Risk Mitigation Matrix

| Risk | Built-In Mitigation |
| --- | --- |
| Trendlyne anti-bot / account flag | Real signed-in Chrome (`chrome_profile`), 2–3s polite delays, single reused tab per pass, strict page-load budget, TTL caching |
| Wrong-page scraping (e.g., BSE codes) | Strict `/equity/<id>/` URL + symbol/name verification; raises error instead of returning homepage |
| LLM hallucinations / spin | Zero-token `verifier.py` (ticker allowlist, source-tag scoped numeric grounding, numeric-only market context, source tags, contradiction checks, critical-forensic cap precedence, hard action gate) |
| Free API quota exhaustion (429) | Deterministic tools + TTL cache + `scan_diff` + 1-line tool menu + concise output caps + Groq/Gemini fallback |
| Unreviewed AI-written tools | Tool Builder writes only to `tl_tools/staging/`; AST check + `pytest` + human `y/n` required before promotion to `approved/` |
| Accidental un-watchlisting | Add-only v1, inspects button state before clicking; skips already-listed stocks |
| Unintended actions | `SqliteSaver` + `interrupt_before=["executor"]` blocks mutations without explicit `y`; paper mode keeps executor writes dry-run while calibration gate is `PAPER_ONLY`; all UI mutations require loopback origin + `confirm=true` |
| Premature strategy promotion | `calibration.json` stays `PRIOR_ONLY` / paper gate `PAPER_ONLY` until >=30/100 matured outcomes clear Brier/ECE/EV IC/net-expectancy criteria; flags remain OFF/legacy by default |
| Misleading valuation precision | v1 valuation is explicitly an earnings-power proxy (`method`, `missing`, warnings, `coverage_pct`, `confidence`, `INSUFFICIENT`); critical forensic flags cap actions; FCFF DCF helper is library-only until cash-flow data exists |
| Selector drift | All locators centralized in `config.py` with clear failure screenshots |

---

## Local Environment Status (Verified 2026-12-29)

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
  - `pytest.ini`: Includes `tl_tools/approved` (`725 passed, 2 warnings` offline `pytest`).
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
- **One-Click Dashboard Orchestration (`ui_server.py`, `ui/`)**: `14` tabs (added **Discovery Desk**, **Theses & Sell State**, and **Guide & Checklist** to the earlier 11), global **`Run Full Analysis`** button (`POST /api/pipeline/run-full`: pre-flight → feeds+pulse → CSV export+scan → report+journal → bench sync → auto-refresh Story Replay, strictly dry-run/report-only), zero-token **Executive Brief** card (`0 Buy / Radar / Alert / Skip`), `Ablation (PB vs Cmd)` + **Feature Attribution & Shadow Lab** + **Discovery/Thesis Calibration** in **Journal & Edge**, **Trendlyne Semantic Atlas, PIT Memory & Sync Diff** in **Curiosity & Tools**, `delivery`/`consensus`/`insider_sast` in **Run Lab** Sandbox, and `Cache-Control: no-store` + `?v=20261231b`.
- **Valuation, Forensics & Outcome Maturation (Phases 8–9)**: `tl_tools/core/valuation.py` computes deterministic forensic flags (Piotroski/leverage/pledge/Sloan/Altman/profit divergence/deceleration) and a two-stage earnings-multiple scenario valuation with reverse-implied growth, peer-relative PE/ROE/ROCE/growth, expected upside and explicit proxy/missing warnings, plus a pure FCFF DCF helper for future cash-flow data. Results flow into Signal Cards (`VALUATION:`/`FORENSICS:`), critic bundles, verifier critical-forensic caps (source-tag scoped grounding; numeric-only market context), Markdown reports, single-stock research parity, and additive `journal_entries.valuation_json/forensics_json`. `tl_tools/core/maturation.py` + `run_maturation.py`/`.ps1` automate outcome maturation and cached/bounded journal review (offline-first; bounded `--online`; strict `as_of`; nonzero error exit) writing atomic `data/maturation_status.json`; scheduled task `TrendlyneOutcomeMaturation` (Mon–Fri 16:15) is in the allowlist; derived `lenses` source tags are accepted when discovery ran; fallback/provider errors are surfaced in reports. Current baseline: **`725 passed, 2 warnings`** (offline `pytest`, commit `6c74898`).
- **Trendlyne-Native Dual-Track Spine (Phases 1–4)**: Single CDP/cache/journal spine with **Track A** (stable daily desk) + **Track B** (side-effect-suppressed shadow lab via `shadow_runner.py` → `data/shadow_runs.jsonl`), `tl_tools/core/atlas.py` (`41` features + `1,373`-param ontology wired into prompts & `verifier.py`), bi-temporal `data/pit_snapshots.db` (`tl_tools/core/pit.py`), read-only `tl_tools/core/sync_diff.py` (`GET /api/atlas`, `POST /api/sync/diff`), `tl_tools/core/divergence.py` (6 archetypes + PIT velocities), `tl_tools/approved/swot_checklist.py`, `tl_tools/approved/discover_bank.py`, HITL-gated `tl_tools/approved/stock_notes.py`, and honest `tl_tools/core/attribution.py` (`GET /api/attribution`).

## 2026-12-30 Architecture Delta (`17f755b` → `89dc1cd`)

- **Audit Fixes & Tool Lifecycle (`17f755b`, `9cbf3a7`, `b275f5f`)**: Fixed STCG loss-erasure in `backtest_lab.py`; fixed `data_gaps`, transient-only LLM retries, and SKIP thesis suppression in `graph.py`; added `tl_tools/core/tool_lifecycle.py` (`GET /api/tools/lifecycle`, Scout lifecycle/gap audit, circular-consensus `source_screeners` skip, `consecutive_missing_columns`); raised `max_prefilter_upstox=60`; guarded `bench_tracker.py` enrollment triggers.
- **Research Methodology Upgrades (`5efa6d5`)**: `top_pdf_excerpt` raised `600 → 1,200` chars; `delivery`/`consensus`/`insider_sast` added to `executed_sources` when present; `group_insider` dedupe + `₹1.0 Cr` materiality filter; flat-list `broker_actions` support in `lenses.py`; un-anchored Analyst (`analysis_memo` + valid citation tags); cross-provider Groq `openai/gpt-oss-120b` primary **Pre-Mortem Critic**; Mauboussin expectations-first `derive_scenario_anchors()`; horizon-matched `_volatility_floor_stop()`; López de Prado `deflated_sharpe_ratio()`, `purged_embargoed_splits()`, and `probability_of_backtest_overfitting()` in `validation.py`.
- **Two-Score, Multibagger Seeds, Sleeve Hurdles & Core Universe (`89dc1cd`)**: Orthogonal `compute_business_score()` / `compute_timing_score()` + `classify_two_score_bucket()` (Grade-A pullbacks protected on `CORE_WATCH`), `assess_multibagger_profile()` + `HORIZON_PROFILES["multibagger"]` / `["event_1d"]`, `config.SLEEVE_RULES` + `CORE_LONG_TERM_SCREENERS` vs `OPT_IN_TACTICAL_SCREENERS`, `consensus_target` demoted to diagnostic `consensus_reference` in `_derive_target()`, and `tl_tools/core/universe.py` (14d hard-block cooldowns + curated core universe).
- **Live Edge & Score Calibration (`6c74898`)**: Smooth Mauboussin `tanh` growth fade + cyclical peak haircut + no low-PE doubling (`LOW_PE_NO_EXPANSION_FLOOR`) in `valuation.py`; `assess_multibagger_profile()` requires both `rev_yoy` & `pat_yoy` present, divides by all `8` criteria, and rejects negative upside; `compute_business_score()` caps expensive proxy boost + flags `SECTOR_DISAGREEMENT`; `compute_timing_score()` / `apply_quant_layer()` align `ACT_NOW` & `READY` with `entry_timing` and `WAIT_ENTRY_ZONE_BREACHED`; `graph.py` logs `CROSS_PROVIDER_DEGRADED` when Critic falls back to Gemini.
