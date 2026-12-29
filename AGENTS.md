# Multi-Agent Design & Contracts

> **New AI coding agent?** Read **[START_HERE_AI.md](START_HERE_AI.md)** first for a concise 60-second overview before diving into the full contracts and historical phase log below.

## Design Philosophy: Zero-LLM Browser + Bounded Reasoning

- **Deterministic Python (`tools.py`)**: All Chrome CDP navigation, CSV downloads, `pandas` filtering, ticker autocomplete lookups, compact snapshot extraction, idempotent watchlist adds, report writing, and Telegram pushes. LLMs **never** see raw HTML, screenshots, or accessibility trees.
- **Structured Free-Tier LLMs (`graph.py`)**:
  - **Commander**: `gemini-3.1-flash-lite` (Google AI Studio free tier)
  - **Analyst**: `gemini-3.1-flash-lite` (Google AI Studio free tier) wrapped with `.with_fallbacks([openai/gpt-oss-120b])`; writes independent `analysis_memo` before scoring (no `QUANT_PRIOR` anchoring)
  - **Critic (cross-provider Pre-Mortem)**: `openai/gpt-oss-120b` (Groq) primary wrapped with `.with_fallbacks([gemini-3.1-flash-lite])` so shared model-family blind spots cannot rubber-stamp theses
  - **Optional offline swap**: Local Ollama model (for zero-cloud mode)

---

## Pipeline Topology

```text
START
  │
  ▼
[commander]        (gemini-3.1-flash-lite -> screener key + bounded filter overrides)
  │
  ▼
[screener]         (deterministic Playwright CDP CSV export + pandas filter -> top 8-10 rows)
  │
  ▼
[researcher]       (deterministic Playwright CDP autocomplete + snapshot -> 3-5 stocks, <=2,500 chars each)
  │
  ▼
[analyst]          (gemini-3.1-flash-lite primary + openai/gpt-oss-120b fallback -> structured scores + proposed_actions)
  │
  ▼
<should_retry?>
  ├─► attempt == 1 AND count(conviction_score >= 7) < 2  ──► switch to "backup_value", attempt = 2 ──► [screener]
  └─► else ──────────────────────────────────────────────► [HITL PAUSE: interrupt_before=["executor"]]
                                                               │
                                                  user input: y / n
                                                    ├─ y ──► [executor] (watchlist adds + report + Telegram) ──► END
                                                    └─ n ──► log cancelled ──► END
```

---

## Shared State Schema (`ResearchState`)

```python
class ResearchState(TypedDict):
    user_goal: str                       # Natural-language scan objective
    attempt: int                         # 1 (primary screener) or 2 (backup_value)
    selected_screener: str               # Key in config.SCREENERS
    active_filters: dict[str, Any]       # Validated numeric cutoffs bounded by config.FILTER_BOUNDS
    applied_filters: dict[str, Any]      # Filters whose CSV columns actually existed and ran
    skipped_filters: list[str]           # Filters skipped because column was missing from CSV
    filtered_candidates: list[dict]      # Top 8-10 rows after deterministic filtering
    deep_snapshots: list[dict]           # 3-5 compact snapshots (<=2,500 chars max each)
    needs_retry: bool                    # True if Pass 1 triggered Pass 2 ("backup_value")
    llm_fallback_used: bool              # True when Analyst used deterministic fallback (suppresses retry)
    llm_usage: dict                      # calls/attempts/retries/timeouts/elapsed_ms + provider tokens when reported
    evaluations: list[dict]              # Structured analyst evaluations (merged across passes)
    proposed_actions: list[dict]         # [{ticker, stock_name, action, watchlist, conviction_score, thesis, risks}]
    execution_logs: list[str]            # Audit strings from executor or cancellation
```

State is persisted to `data/checkpoints.db` via LangGraph **`SqliteSaver`** so runs can pause cleanly at `interrupt_before=["executor"]` and resume later in the same or a new terminal session.

---

## Node Specifications

### 1. `commander` (`gemini-3.1-flash-lite`)
- **Input**: `user_goal`, available keys in `config.SCREENERS`, default `config.FILTERS`.
- **Output**: Structured JSON `{selected_screener, filter_overrides, reasoning}` merged safely with hardcoded bounds (LLM cannot loosen safety caps like `max_deep_snapshots` or remove hard disqualifiers).
- **Failure fallback**: If API fails, default to `"quality_growth"` with base `config.FILTERS`.

### 2. `screener` (Deterministic — `tools.py`)
- Calls `export_and_filter_screener(SCREENERS[selected_screener], active_filters)`.
- Cleans CSV column whitespace with `pandas`, drops missing/invalid numeric rows, applies hard cutoffs, ranks candidates, and returns top `8–10` rows.
- If `0` rows remain, sets `filtered_candidates = []` and lets router trigger Pass 2 (`backup_value`) or finish cleanly.

### 3. `researcher` (Deterministic — `tools.py`)
- Selects top `3–5` rows from `filtered_candidates` (strict page-visit cap to protect your Trendlyne account).
- For each ticker, calls `inspect_stock_snapshot(ticker)` using `navigate_to_stock_by_ticker(page, ticker)` via Trendlyne's top autocomplete bar.
- Extracts compact structured blocks only (DVM scores, technical summary, promoter/FII holding change, top 3 recent news/corporate triggers — **capped at ~2,500 chars/stock**).
- If login expiry or CAPTCHA is detected, halts immediately and logs auth-required status (never bypasses).

### 4. `analyst` (`gemini-3.1-flash-lite` with `.with_fallbacks([openai/gpt-oss-120b])`)
- Reads **only** `filtered_candidates` (top 8–10 numeric rows) + `deep_snapshots` (3–5 compact dicts).
- Wraps scraped news/corporate text inside `<untrusted_market_data>...</untrusted_market_data>` tags to defend against prompt injection.
- Produces structured JSON per analyzed stock:
  - `ticker`, `conviction_score` (`1–10`)
  - `bull_points` (citing exact numbers from input)
  - `bear_risks` (explicit red flags / thesis breakers)
  - `recommended_action`: `ADD_TO_WATCHLIST` | `ALERT_ONLY` | `SKIP`
  - `one_line_verdict`
- Only stocks with `conviction_score >= 7` (configurable) are placed into `proposed_actions` for watchlist addition.

### 5. Conditional Retry Router (`should_retry`)
- If `attempt == 1` **and** `count(score >= 7) < 2`:
  - Sets `attempt = 2`, `selected_screener = "backup_value"`, `needs_retry = True`
  - Loops back to `screener` once.
- Otherwise:
  - Sets `needs_retry = False` and proceeds to `executor` (which pauses at `interrupt_before=["executor"]`).

### 6. `executor` (Deterministic — `tools.py`, gated by `interrupt_before=["executor"]`)
- **CLI Review**: Prints a clean table of `proposed_actions` (ticker, score, thesis, top risk, target watchlist) and prompts: `Approve execution? (y/n)`.
- **Unattended mode (`--report-only`)**: Saves the Markdown report (+ optional Telegram alert unless `--dry-run`) with the `--thread-id ... --resume` command without blocking on `input()`.
- **On `y`**:
  - Calls `add_to_trendlyne_watchlist(ticker, watchlist_name)` for each approved `ADD_TO_WATCHLIST` item (idempotent: skips if already `"Added"`).
  - Calls `send_summary_alert(report_text)` to save a timestamped Markdown report in `exports/` and optionally send a free Telegram Bot message (`send_telegram=False` when `--dry-run`).
  - Appends results to `execution_logs`.
- **On `n`**: Skips all mutations, saves report titled `REVIEWED_DECLINED` (`send_telegram=False`), persists log via `app.update_state`, and exits cleanly.

---

## v2 Evolution Plan: 4 Roles (2 Daily + 2 Offline)

To research top-down like a human **without** bloating daily tokens or risking account flags, v2 splits daily runtime roles from offline improvement roles:

### Daily Runtime Roles (2–4 LLM calls, ~8k–15k tokens/scan observed (e.g., 12,363 tokens on 2026-12-28))

| Role | Purpose | Key Guardrails |
| --- | --- | --- |
| **Orchestrator** *(replaces `commander`)* | Reads cached `market_pulse` + deterministic `market_regime`, `playbook.json` rules, and a **compact 1-line tool registry** (~250 tokens — never heavy `bind_tools` JSON schemas). Outputs a bounded `ResearchPlan` (2–5 steps, optional 1-shot re-plan). | Hard caps: `max_page_loads`, `max_tool_calls`, `max_replans` |
| **Analyst / Critic** *(upgrades `analyst`)* | Judges only distilled, pre-scored, delta-filtered, red-flag-annotated finalists. Separates **Observed Facts** vs **Bull Thesis** vs **Disconfirming Evidence** vs **Data Gaps**. Explicitly allows **`NO_ACTION`**. | Concise Pydantic caps (`<= 3` bullets × `<= 12` words; verdict `<= 20` words) + passed through zero-token `verifier.py` |

### Offline / On-Demand Meta Roles (0 daily scan tokens)

| Role | Runs When | Output | Safety Boundary |
| --- | :---: | --- | --- |
| **Platform Scout** (`platform_scout.py`, `run_scout.ps1` — *Implemented*) | Weekly / on-demand | Audits `journal.db`, `exports/`, `cache.db`, `playbook.json`, and `trendlyne_params_india.json` → writes `exports/scout_memo_<date>.md`, updates `data/curiosity_backlog.json`, optionally auto-stages validated drafts via `--stage-top N` | Never auto-edits core code or `playbook.json`; never auto-promotes; no autonomous Trendlyne crawling loops |
| **Tool Builder** (`screener_builder.py`, `tool_smith.py`, `page_profiler.py`, `tool_promoter.py`, `tl_tools/loader.py` — *Implemented*) | On-demand per preset/gap/URL | Reuse-first search (`tool_smith.py --find`) → builds declarative **Tier A** filter plugins (`tool_smith.py`) or **Tier B** allowlisted read-only live table/card/JSON connectors (`page_profiler.py` → `tl_tools/core/read_only_fetch.py`) strictly inside `tl_tools/staging/<name>/` (or writes `data/tool_requests/<name>.md` handoff ticket if locked/complex) → verifies AST + `py_compile` + `pytest` + real CSV/live smoke. Once promoted, `tl_tools/loader.py` auto-discovers, AST-rechecks, runs, tracks usage, and computes multi-tool consensus with zero core edits | Cannot touch `tl_tools/core/`, `.env`, `chrome_profile/`, or watchlist writes; non-HTTPS/non-allowlisted/paywalled URLs blocked; **Tier B** always requires explicit human `y/n` |

---

## Zero-Token Hallucination Guard (`tl_tools/core/verifier.py`, *Implemented*)

Runs in pure Python immediately after `Analyst / Critic` (**0 tokens** on clean runs):
1. **Ticker allowlist**: Drops any ticker not in `filtered_candidates`.
2. **Numeric grounding**: Extracts numbers/percentages from `bull_points`, `bear_risks`, and `one_line_verdict`, verifying each matches the stock's actual evidence bundle within tolerance (`±1%` relative with `0.1` floor; allows whole-integer rounding and strips contextual `52W`/`20d`/`1m`/`3m` labels). Flags ungrounded values as `[UNVERIFIED_NUMBER]`.
3. **Source verification**: Confirms every cited tag (`[screener]`, `[snapshot]`, `[market_pulse]`, `[upstox]`, `[filings]`, `[announcements]`, `[red_flag]`) corresponds to an executed, non-failed tool call.
4. **Contradiction rules**: Flags deterministic per-line sign mismatches (e.g., `"growing revenue"` when YoY/QoQ growth `< 0`, or `"bullish"` when `RSI < 40` and `MACD < 0`).
5. **Hard action gate**: Overrides `ADD_TO_WATCHLIST` / `PRIORITY_WATCHLIST` when score `< 7`, no verified equity snapshot exists, a critical red flag fired (`FALLING_KNIFE`, `EARNINGS_QUALITY_LOW`, `HIGH_PROMOTER_PLEDGE`), Critic rejected/downgraded, or verification errors remain.

---

## Active Read-Only Data Modules (`tl_tools/approved/`)

- `market_pulse.py`: Live-verified `/markets-today-loggedin/` parser (NIFTY50/SENSEX A/D breadth, GIFT NIFTY, FII/DII, 52W extremes) + standalone Upstox `india_vix` backfill with TTL-safe `remaining_ttl` (`30m` TTL cache).
- `global_macro.py`: Live-verified public Yahoo Finance JSON (`USDINR`, `BRENT`, `US10Y`, `DXY`, `GOLD`, `SP500`) with deterministic `HEADWIND`/`NEUTRAL`/`TAILWIND` backdrop (`1h` TTL, `0` Trendlyne pages).
- `external_sentiment.py`: Live-verified public HTTP `GET` Tickertape MMI (India `0–100`) & CNN Fear & Greed (US macro) (`1h` TTL cache, `0` Trendlyne pages).
- `upstox_data.py`: Live-verified strictly read-only Upstox V3 daily candles, DMA/RSI/MACD/RS, India VIX, 4 broad indices, 9-sector 1M rotation, **`avg_tv_cr_20d`**, **`atr_14_pct`**, 20d swing/gap-down, and Radar triggers (`6h` TTL cache).
- `asm_gsm_guard.py`: Live-verified Trendlyne active ASM/GSM surveillance list (**`803`** tickers, `24h` TTL cache -> `ASM_GSM_SURVEILLANCE`).
- `upcoming_events.py`: Live-verified official NSE `/api/event-calendar` JSON (**`59`** upcoming tickers, `0` Trendlyne pages, `6h` TTL cache -> `BINARY_EVENT_NEAR` within `<= 7` days).
- `nse_announcements.py`: Live-verified finalist-only BSE/NSE corporate announcements & concall/risk alerts (`6h` TTL cache; zero bypass).
- `market_events.py`: Live-verified read-only feeds (`market_insights` `2h`, `rapid_results` `4h`, `conference_calls` `6h`, `corp_announcements` `4h`, `recommended` `4h`) paired with zero-token `compute_news_reaction_flag(...)` (`ALREADY_PRICED_IN`, `SELL_THE_NEWS_RISK`, `FRESH_CATALYST_SETUP`, `UNPRICED_BAD_NEWS`) and hard `verifier.py` downgrade gates.
- `stock_section.py`: Live-verified **10** finalist readers: `shareholding` (`24h`), `monthly_mf` (`24h`, flags/filters arbitrage funds), `financials` (`7d`, YoY + absolute Rs Cr levels), `deals` (`12h`, skips intraday flips), `buy_sell_zone` (`24h`), `research_reports` (`24h`), `corporate_actions` (`7d`), `delivery` (`24h`), `consensus` (`24h`), and `insider_sast` (`24h`, 180-day recency guard).
- `superstars_feed.py`: Live-verified Superstar shareholders recent buys/sells discovery feed (`7d` cache, consumed by `platform_scout.py`).

## Additional Implemented Entry Points (Dec 24–29)

- `setup_system.bat` & `upstox_auth.py`: One-click Windows launcher + read-only Upstox token checker/masked updater (`--check`, `--update-token`, `--oauth`).
- `single_stock_research.py`: Click-only single-stock deep dive (CLI + UI button) with full guard parity (`asm_gsm`, `upcoming_events`, `sector_rotation`, `book_context`, `market_regime`, deterministic sizing) plus deterministic valuation/forensics, critical-forensic deterministic caps, and `## Valuation & Forensics` report output.
- `bench_tracker.py`: Persistent `tracked_positions` + `position_events` lifecycle tracker (`NSE_EQ`/`BSE_EQ|<ISIN>` CSV ISIN fallback; scheduled `TrendlyneBenchTracker` Mon–Fri 16:00 with `--skip-if-unchanged`).
- `backtest_lab.py`: Offline forensic Trendlyne backtest CSV analyzer (`Net 1% RT`, `Ex-Top5%`, `STCG/LTCG`, `<₹50` liquidity, regime splits).
- `run_maturation.py` / `run_maturation.ps1` / `tl_tools/core/maturation.py`: Offline-first outcome maturation orchestrator (strict `as_of`, bounded `--online`, atomic `data/maturation_status.json`, nonzero error exit, allowlisted Windows task `TrendlyneOutcomeMaturation` Mon–Fri 16:15; never mutates watchlists/portfolio/config).
- `thesis_review.py`: Local-first calibration/maturation CLI (fast 30d pool + slow 30/90/180/365d theses; bounded `--online`; writes outcomes, `data/calibration.json`, and `exports/thesis_review_*.md`).
- `shadow_runner.py`: Side-effect-suppressed Track B shadow comparison logger (`data/shadow_runs.jsonl`).
- `journal_review.py`: Cached/memoized/budgeted multi-horizon reviewer (`as_of` read-only due queries; `JOURNAL_REVIEW_MAX_ENTRIES=250`, `JOURNAL_REVIEW_MAX_FETCH_TICKERS=100`) writing `data/journal_reviews.json` and `exports/journal_review_*.md`.
- **Guardrails in `graph.py`, `rules.py`, `verifier.py`**:
  - `format_session_header()` (IST date/session/results-season) + full Market Context Brief.
  - Explicit `HORIZON_PROFILES` precedence (`swing_1w`/`long_term` overrides LLM prose) and `RISK_OFF` breakout/retry blocking.
  - Analyst receives **only** snapshotted finalists (`~750` fewer noisy tokens); Critic receives `surveillance`, `upcoming_events`, `sector_rotation`, and `book_context`.
  - Purely deterministic vol/drawdown position sizing (`compute_deterministic_position_plan`, tier-consistent weight clamping; `size_tier` removed from LLM schema).
  - Snapshot `SECTOR :` / `INDUSTRY :` DOM fallback in `tools.py` powers `SECTOR_HEADWIND` and `SECTOR_CROWDING`.
  - Additional red flags: `LOW_LIQUIDITY`, `EXTREME_VOLATILITY`, `SECTOR_HEADWIND`, `SECTOR_CROWDING`, `ASM_GSM_SURVEILLANCE`, `BINARY_EVENT_NEAR`, `CYCLICAL_PEAK_RISK`, `QTR_DECEL_WARNING`.
  - `verifier.py` also bans non-Cr currency units (`₹T`/`₹B`) and enforces `invalidation_price < LTP` before the hard action gate.
  - **2026-12-27 updates (`08fac51` → `382687f`)**:
    - `tl_tools/core/scoring.py`: Zero-token deterministic `compute_quant_score()` (re-normalizes present metrics, whitespace-insensitive Trendlyne CSV aliases including `'ROE Ann  %'`, `'ROCE Ann  %'`, `'Rev  Growth Ann  YoY %'`, `'PAT YoY Gr  FY%'`, preserves `0.0`), `compute_trade_plan()`, and `apply_quant_layer()` (repairs invalid/unqualified LLM `entry_zone`, `invalidation_price`, and `trigger_rule`).
    - `tl_tools/loader.py` + `tl_tools/approved/*/tool.py`: `SIGNATURE_COLUMNS` gating skips plugins whose required columns are absent (`status="missing_columns"`), eliminating fake `3/3` consensus.
    - `tl_tools/core/portfolio.py` + `portfolio.example.json`: Optional local gitignored `data/portfolio.json` wired into `book_context`, `check_red_flags()` (real sector crowding `>= 85%` of cap), and `compute_deterministic_position_plan()` (drawdown brakes, sector room, cash floor, max positions, single-stock add-on room). Never fabricates holdings/cash when unconfigured.
    - `tl_tools/core/journal.py` + `graph.py` + `tl_tools/core/verifier.py`: Added `scan_quality` scorecard table, `entry_zone` `>8%` unqualified contradiction check + `discipline_warnings`, `BSE_EQ|<ISIN>` CSV lookup, `tape_1d` + `structural_trend` regime split, `Date Alignment Note`, Gift Nifty headline dedupe, `TIER_A_ALLOWED_IMPORTS` strict allowlist in `tool_promoter.py`, and snapshot priority compaction in `tools.py`.
    - `tl_tools/approved/upstox_data.py`: `check_radar_price_triggers()` now evaluates structured `trigger_rule_json` first and normalizes Unicode dashes (`[\u2010-\u2015\u2212]`) + `ma`/`day ma`/`dma` guards in legacy prose fallback.
    - `pytest.ini`: `testpaths = tests tl_tools/approved` (all approved plugin tests included and passing; current full suite `725 passed, 2 warnings`).
    - **Dashboard overhaul (`5a1fe3c` → `ceeb26e`)**: Fixed mtime CSV sorting, removed silent `"NEUTRAL"`/`"OK"` defaults, surfaced `errors: []` across APIs, exposed `scan_quality`/`quant_*`/`tape_1d`/`structural_trend`/`discipline_warnings`/`approved_plugins_used`/6 hidden Story speakers, added **Market Today**, **Portfolio & Auth** (editable `data/portfolio.json`, live Upstox token check/masked updater, Reports Archive, allowlisted Windows Task Scheduler, Cache Maintenance), full Bench actions (`Sold`/`Audited`/`Note`/`Horizon`), and **Staging-Only Builders** (`Tool Smith`, `Screener Builder`, `Page Profiler`) behind `confirm=true` + `_loopback_origin_guard`.
  - **2026-12-28 updates (`9a4e19e` → `683ebf3`)**:
    - **5-Regime Playbook Matrix & Holiday Gate (`1491315`, `0ab198b`, `dd93f57`)**: Added `BULL_EXPANSION` / `BULL_PULLBACK` / `EARLY_RECOVERY` / `SIDEWAYS_CHOP` / `BEAR_DEFENSIVE` / `UNKNOWN` playbooks, Upstox NIFTY 50 bar-change holiday gate (`--skip-if-unchanged`), and `min_vol_ratio` enforcement on `macd_positive`.
    - **Quant Guard Upgrades (`d5fae96`)**: Decoupled `MMI >= 75` from blocking breakouts → **`0.75x`** euphoria sizing multiplier; Pass 2 retry is now opt-in (`allow_retry=False` / `--allow-retry` / Run Lab checkbox); added 2-session `apply_regime_hysteresis()` (`meta:regime_hysteresis`, instant crash override on `BEAR_DEFENSIVE` + `VIX >= 22`); added `sub_regime`, `playbook_preferred_screener`, and `commander_selected_screener` ablation columns to `scan_quality`.
    - **Opportunity Discovery & 2-Screener Union (`0a99205`, `7eb4392`)**: Per-screener `SCREENER_FILTERS` (`self_pe_reset_compounders`: `25/25` vs old `0/25` wipeout), whitespace-/alias-normalized `rank_candidates()` (`100%` metric coverage), `max_rows=50` full-table export + non-blocking `BSE_ONLY` tag, Stage-1 Upstox pre-screen (`ACTIVE_SETUP` vs `REVERSAL_WATCH` — risky/oversold kept!) + 3-day freshness rotation, and **2-screener union** (`+1` Trendlyne page, cross-screener overlap boost).
    - **Unstructured Filings & 6 Live-Verified Trendlyne Alpha Feeds (`7eb4392`, `41162cb`, `3931dfb`)**:
      - `nse_announcements.py`: Top-1 material official BSE/NSE PDF excerpt via `pdfplumber` (allowlisted HTTPS hosts, `3 MB`, `8s`, `3` pages, `1,200` chars).
      - `stock_section.py` (`10` finalist sections): Added **`delivery`** (`24h`), **`consensus`** (`24h`), and **`insider_sast`** (`24h`, 180-day recency guard).
      - `trendlyne_alpha.py`: Added **`participants_oi`** (`6h`), **`industry_results`** (`24h`), **`broker_actions`** (`6h`), **`discover_alerts`** (`4h`, CFO/CEO/MD/auditor resignations + FDA warnings + order wins/LOA/capex/USFDA), **`group_insider`** (`6h`, 14-col parser with badge suffix stripping), and **`equi_sector_breadth`** (`6h`).
      - `config.py`: Added public screeners **`rising_delivery` (`82566`)** and **`pre_results_growth` (`479184`)** (`11` configured screeners total).
    - **One-Click Pipeline, Speed & Dashboard Polish (`23a18d8`, `06b03b5`, `c7627b4`, `d4a3af4`, `a9c4809`, `c4a5fb4`, `dbefa05`, `683ebf3`)**:
      - `tl_tools/core/net.py`: `prefer_ipv4_if_enabled()` (opt-out `TL_ALLOW_IPV6=1`) eliminates Windows dead IPv6 hangs (`upstox_gate`: `30.66s → 0.74s`, `global_macro`: `100.27s → 4.12s`, `/api/market/refresh`: `~123s → 8.71s`).
      - `ui_server.py` + `ui/`: **14 tabs** (**Story Replay**, **Discovery Desk**, **Market Today**, **Recommended Stocks**, **Tracking Bench**, **Theses & Sell State**, **Stock Dossier**, **Radar & Audit**, **Backtest Lab**, **Run Lab**, **Portfolio & Auth**, **Curiosity & Tools**, **Journal & Edge**, **Guide & Checklist**), global **`Run Full Analysis`** sidebar button (`POST /api/pipeline/run-full`, strictly dry-run/report-only), zero-token **Executive Brief** card (`Buy / Radar / Skip` + `LTP`/`Trigger`/`Stop`/`Size` + ablation + Bench pills), **`Alpha Signals`** card in **Market Today**, **`Ablation (PB vs Cmd)`** + **Feature Attribution & Shadow Lab** + **Discovery/Thesis Calibration** in **Journal & Edge**, `delivery`/`consensus`/`insider_sast` in **Run Lab** Sandbox, **Trendlyne Semantic Atlas / PIT Memory / Sync Diff** in **Curiosity & Tools**, allowlisted scheduler (`TrendlyneBenchTracker`, `TrendlynePlatformScout`, `TrendlyneOutcomeMaturation`), `Cache-Control: no-store` + `?v=20261231b`, and fixed `force_refresh` + `fetch_upcoming_event_calendar` in `/api/market/refresh`.
  - **Trendlyne-Native Dual-Track Blueprint (Phases 1–4, `90d858f` → `445f8ee`+)**:
    - **Phase 1 — Semantic Spine (`tl_tools/core/atlas.py`, `data/trendlyne_atlas.json`, `data/trendlyne_param_ontology.json`)**: `41` features + `6` semantic rules + `1,373 / 1,373` parameter ontology (`22` concepts, polarity, BFSI scope, `3` NULL traps); injected into Analyst/Critic prompts and zero-token `verifier.py` (`check_semantic_contradictions()`).
    - **Phase 2 — Bi-Temporal Memory & Read-Only Sync Diff (`tl_tools/core/pit.py`, `tl_tools/core/sync_diff.py`)**: Append-only `data/pit_snapshots.db` (`valid_time` + `knowledge_time`, SHA-256 dedupe, strict `as_of` queries, Windows `conn.close()` context manager, test-isolated beside `journal.db_path`), screener schema drift (with CSV abbreviation aliases), live read-only Watchlist Diff (`/portfolio/show/Watchlist/default/`), `GET /api/atlas`, `POST /api/sync/diff`, and **Curiosity & Tools → Trendlyne Semantic Atlas, PIT Memory & Sync Diff** card.
    - **Phase 3 — Track B Mirrors, Divergence Engine & Shadow Runner (`tl_tools/core/divergence.py`, `tl_tools/approved/swot_checklist.py`, `tl_tools/approved/discover_bank.py`, `shadow_runner.py`)**: `compute_pit_velocities()`, 6 deterministic setup/trap archetypes (`HIDDEN_ACCUMULATION`, `PEAD_REVISION_IGNITION`, `QUALITY_RESET_WITH_FLOOR`, `DISTRIBUTED_TRAP`, `CONCALL_TONE_BREAK`, `REGIME_LEADER_ROTATION`), live-verified SWOT/Checklist (`24h` TTL) & Concalls (`7d` TTL), parameterized `/discover/?search_phrase=` Query Bank (`4h` TTL), and side-effect-suppressed `shadow_runner.py` (`data/shadow_runs.jsonl`).
    - **Phase 4 — HITL Stock Notes Mirror & Attribution (`tl_tools/approved/stock_notes.py`, `tl_tools/core/attribution.py`)**: Idempotent `[AI-DESK:<thread_id>]` thesis/stop/tripwire mirror targeting live-verified `/member/diary/modal/{id}/{ticker}/{slug}/` (`confirm=False` dry-run default), honest `GET /api/attribution` (`INSUFFICIENT_MATURED_DATA` until `>= 30` matured reviews), and **Journal & Edge → Feature Attribution, Ablation & Shadow Lab** card.
  - **Hardening Phases 0–7 (`Dec 28, 2026`)**: Tracked clean-clone test fixtures; fail-closed ASM/GSM + explicit snapshot parse statuses; Radar floor `min_conviction_for_radar=5` with verifier-downgraded picks report-only; top-2 finalist `financials` + `shareholding` enrichment inside page budget; watchlist DOM fail-closed with zero fallback clicks; idempotent journal/PIT writes; strict loopback Host/Origin checks + `confirm=true` mutations; staged tool `test_tool.py` AST audit + exact bundle allowlist (documented as guardrail, not an OS sandbox) + PDF/browser redirect guards; single-stock quant-layer parity + guarded bench audit date + freshness scope; Scout/loader/attribution corrupt-input error surfacing; explicit LLM request timeout (`llm_timeout_sec=30`, SDK retries disabled) and call/attempt/retry/timeout/latency/token accounting persisted to reports and `scan_quality`.
  - **Forward Validation, Costs & Risk Edge (`Dec 29, 2026`)**: Added `tl_tools/core/validation.py` (forward expectancy/hit-rate/MAE/MFE/R:R, NIFTY 500 benchmark portfolio metrics, conviction/downgrade calibration, approved/declined/skipped cohorts, paper-mode gate), `tl_tools/core/costs.py` (NSE/BSE delivery statutory charges, spread + sqrt-participation slippage, ADV caps), `tl_tools/core/walkforward.py` (next-open OOS portfolio engine with ex-top-5%, microcap/liquidity, survivorship, lagged-benchmark rejection gates), `tl_tools/core/benchmark.py` (cached live Upstox NIFTY 500 price + dividend-yield proxy, explicitly not official TRI), `tl_tools/approved/nse_corporate_actions.py` + `tl_tools/core/corp_actions.py` (official NSE corporate-action verification of large gaps), PIT velocity signal-card wiring + PIT consensus-upside ranking, portfolio drawdown/regime kill-switch, correlation-cluster/gross/heat caps, partial-exit plans and entry-discipline/limit-order guards. Executor/UI force `dry_run=True` while paper mode is active (`<30` matured 30d actionable reviews). New endpoints: `GET/POST /api/validation`, `POST /api/backtests/refresh-benchmark`.
  - **Systematic Research Desk Phase 0–2 (`Dec 29, 2026`)**: Added `tl_tools/core/evidence_scorecard.py` (sector-relative multi-axis percentiles, coverage-shrunk composite, BFSI exemptions, negative-PE/QoQ fixes, canonical evidence input), `tl_tools/core/evidence.py` (`evidence_runs`/`candidate_evidence` in `data/journal.db`, idempotent `replace_scan`, bounded canonical evidence features, `persist_evidence_from_state`), `tl_tools/core/events.py` (unified `events`/`event_thesis_links`, deterministic adapters for filings/alpha/sections/calendar/triggers, exact+near-dup collapse, reliability/materiality/PIT), raw screener rows preserved in `tools.filter_screener_csv_with_meta`, and graph `persist_journal_from_state` now writes evidence + events best-effort. **Phase 2 added**: `tl_tools/core/lenses.py` (6 deterministic lenses + L0 hard gates incl. unknown-surveillance tags + `prefilter_priority` + lens-diverse `pick_snapshot_slate`), graph researcher layered discovery wiring (`discovery_pool`, `prefilter_tech`, `evidence_scorecard` in state, Pass-2 per-ticker merge, lens-aware slate ordering), analyst finalist scorecard/lens recompute from full snapshots/sections, Signal Card `AXES:` line + critic `lenses`/`scorecard_axes`/`axis_conflicts` context, conditional report sections (`## Discovery Lenses (Layered Gates)`, `## Multi-Axis Scorecard`), additive `GET /api/discovery`, `/api/journal`, `/api/stocks/{ticker}`, `/api/atlas` keys, and **Discovery Desk** UI tab with lens filters/workflow funnel. Full plan in `SYSTEMATIC_RESEARCH_DESK_PLAN.md` (Phase 3 thesis engine/EV completed; Phase 4 tracker/sell state completed; Phase 5 residual LLM event extraction completed; Phase 6 portfolio/analytics completed; Phase 7 calibration completed; Phase 8 signal-leak hardening + automated maturation completed; Phase 9 deterministic valuation/forensics completed).
  - **Systematic Research Desk Phase 3 (`Dec 29, 2026`)**: Added `tl_tools/core/thesis.py` (Pydantic `ThesisDraft`/scenario/KPI/catalyst/invalidation/exit-rule schemas, `normalize_scenario_probabilities`, `derive_scenario_anchors`, `validate_scenario_structure`, deterministic fallback builder, `compute_thesis_hash`, `verify_thesis_draft` with numeric/source/anchor grounding, bounded LLM prompt/parse/skip-fingerprint/ledger helpers, and `ThesisStore` in `data/journal.db` with idempotent hash, version snapshots, legal status transitions/history and `thesis_outcomes`/`position_fills` tables) and `tl_tools/core/expectancy.py` (`compute_scenario_ev` with labeled hurdle + explicit confidence components, `fractional_kelly_fraction` with 1.25x bear gap-through-stop, `compute_liquidity_cap_pct`, `build_thesis_ev`, `select_action_policy`). Wired deterministic thesis/EV shadow into graph evaluations, verifier sizing/action policy shadow, `journal_entries` (`thesis_id`, `ev_*`, `sizing_model`), report shadow line, `portfolio.py` `total_capital_inr`, and `rules.compute_deterministic_position_plan(..., thesis_ev=..., sizing_policy=...)` (default flags OFF: `DECISION_POLICY="legacy"`, `ENABLE_EV_SIZING=False`; EV may only lower/block size). No live LLM thesis call enabled yet. Tests: `tests/test_thesis_engine.py`, `tests/test_thesis_ev_sizing.py`.
  - **Systematic Research Desk Phase 4 (`Dec 29, 2026`)**: Added `tl_tools/core/flows.py` (PIT-only ACCUMULATION/NEUTRAL/DISTRIBUTION/UNKNOWN flow inference with lookback/same-day as_of and market flow helper) and `tl_tools/core/thesis_tracker.py` (pure deterministic sell state machine, 2-bar hysteresis/HARD immediate rules, verified-event/KPI/invalidation/flow/regime/time-stop/rotation rules, corporate-action guard + `CORP_ACTION_ADJUST_NEEDED`/`CORP_ACTION_ADJUSTED` clear path, chain-linked ex-corp-action P&L). Extended `bench_tracker.py` additively (schema migrations, `record_fill` with fees/dedupe/BEGIN IMMEDIATE, trim/ack/override/clear_corp_action, entry exit-rule generation, `run_check` local-only providers, event cooldown dedupe, suggestion output), `tl_tools/core/thesis.py` (`override_status`, fills helper), and `ui_server.py` (`GET /api/theses*`, confirm-gated `POST /api/theses/{id}/action`, extended bench actions, read-only GET paths using `open_db_ro`/`ensure_schema=False`, write lock, payload sanitization). UI adds **Theses & Sell State** tab, Bench thesis pills/trim/ack actions, and Dossier thesis summary. Two review agents (`code-explorer` + `architect`, then `python-reviewer` + `security-reviewer`) informed hardening (fail-closed corp guard, sticky flag clearing, thesis-scoped trim consumption, P&L preservation on errors, sell price guard, GET read-only contract, create_from_eval trust checks). Tests: `tests/test_thesis_state_machine.py`, `tests/test_bench_thesis.py`. Docs/tests: `thesis.py`/`events.py`/`bench_tracker.py` read-only mode (`ensure_schema=False`), `db.py::open_db_ro`.
  - **Systematic Research Desk Phase 5 (`Dec 29, 2026`)**: Added `tl_tools/core/event_extraction.py` (Pydantic `EventExtraction` contract, strict quote-substring + boundary-aware no-unit-conversion numeric grounding, model-text sanitization, context-only downgrade with `verified=0`, Python-recomputed reliability/materiality with LLM reliability capped `<0.60`, parser-first ≥90% residual selection + existing-title skip, bounded ≤5-snippet static-prefix prompt with untrusted envelope escaping, fail-closed lock-protected atomic daily ledger ≤30 calls with bounded days/processed-hash cache, injected-callable-only extraction with no network/model construction). Extended `events.py` (`has_content_hash`, `get_event_by_content_hash`, `list_events_for_thesis` with cross-ticker linked events, aligned `upsert_many` IDs, parser-wins near-dup guard, richer near-dup replacement), `db.py` read-only `immutable=1` when no WAL (no sidecar files), added flag-gated (`EVENT_EXTRACTION_ENABLED=False`) approved/non-dry-run graph hook, read-only `GET /api/events` with filters/errors, thesis-detail linked/context-only event flags + missing-links honesty, and read-only Event Timeline UI. Tests: `tests/test_event_extraction.py`, `tests/test_events_api.py`. Independent `python-reviewer` + `security-reviewer` findings addressed (merge trust boundary, ledger shape/lock/pruning, numeric alphanumeric boundary, sidecar-free reads, aligned partial upsert failures, cross-ticker links, prompt/model-text bounds, dry-run gating, config wiring).
  - **Systematic Research Desk Phase 6 (`Dec 29, 2026`)**: Added `tl_tools/core/portfolio_analytics.py` (pure deterministic paper-book totals, fills replay audit with no double counting, paper-vs-real segregation, per-thesis P&L + NIFTY 500 proxy vs return with caveat, scenario EV/expected-return aggregation with explicit `INCOMPLETE`/`MIXED_HORIZONS`/`NO_WEIGHTS`, advisory scenario heat, exposure groups/cap breaches, validation trade stats). Extended `portfolio.py` with optional v2 holding fields (`entry_date`, `stop_price`, `thesis_id`, `correlation_group`), validation, atomic save and narrow patch preserving unknown keys; `benchmark.py` cache-only `read_nifty500_proxy_close`; `bench_tracker.py` read-only `read_bench_book`; `ui_server.py` additive `/api/bench` + `/api/stocks/{ticker}` analytics, `GET /api/portfolio/analytics`, confirm-gated `POST /api/portfolio` (corrupt 409/`replace_corrupt`, unknown-key/cap preservation, duplicate/extra validation) + `POST /api/portfolio/holdings/{ticker}`; read-only Evidence/Journal/sync_diff/Dossier paths; Bench/Dossier/Portfolio UI cards with trim/exit confirm flows and cache `v=20261230a`. Independent `code-explorer` + `architect` then `python-reviewer` + `security-reviewer` findings addressed (benchmark malformed timestamp guard, unknown-weight/unknown-horizon honesty, overlap de-dup, live gate key, stale-LTP EV guard, unknown-qty/archived handling, fills filter-before-limit, manual cluster context, read-only cache/evidence/journal GETs, replay fee/finite guards, corrupt-save 409, thesis fail-closed). Tests: `tests/test_portfolio_analytics.py`, `tests/test_portfolio_api.py`.
  - **Systematic Research Desk Phase 7 (`Dec 29, 2026`)**: Added `tl_tools/core/pool_calibration.py` (fast loop: `candidate_outcomes` table via additive DDL, frozen 30d entry/exit/excess/MAE/MFE outcomes, axis Spearman + cross-section IC, lens hit-rate/expectancy/lift, read-only scorecard), `tl_tools/core/thesis_calibration.py` (slow loop: 30/90/180/365d thesis outcomes, direction-aware first-touch scenario with conservative bear same-bar tie-break, KPI/invalidation/benchmark/MAE/MFE fields, Brier/log-loss/ECE/calibration vs base, primary-horizon distinct-thesis EV quantile/rank IC, realistic notional net expectancy via `costs.py`, rule attribution incl. prior-window exclusion/forward-only execution/fills/override, event reliability by source/type/polarity, atomic `calibration.json` `PRIOR_ONLY|CALIBRATED` with strict schema/generated_at fail-safe, bounded-simplex Bayesian `adjust_probabilities` gated by `ENABLE_CALIBRATED_PROBABILITIES=False` (library-only), `PAPER_ONLY` → `PROMOTABLE` gate requiring 30 min/100 full + Brier/ECE/EV IC/net expectancy criteria), `thesis_review.py` local-first CLI (`--online` explicit bounded fetch opt-in) + detailed Markdown report, shared `validation.py` stats (`spearman_rank_ic`, `compute_probability_scores`, `compute_quantile_ic`, gap-bounded `close_on_or_after`) and additive `/api/validation` `pool_calibration`, read-only `EvidenceStore.iter_pool_observations`, `ThesisStore.upsert_outcome/list_outcomes/get_outcomes_for_thesis` (never downgrades existing OK outcomes; bounded valid JSON; optional batch wrapper), optional `walkforward.run_thesis_walk_forward` threshold grid (newest 200 signals, direction/consistent anchors, `ev_tier` excludes LOW), additive `attribution.py` thesis/rule summaries (primary-horizon distinct-thesis maturity), `platform_scout.py` review-only `calibration_proposals.json` lifecycle (any non-proposed status preserved, derived IDs, bounded payload, corrupt never overwritten), `GET /api/calibration`, `GET /api/calibration/proposals`, confirm-gated local-only `POST /api/calibration/refresh` (strict bools; `allow_network` explicit opt-in; capped cached fetch; read-only GETs stay byte-identical), thesis detail `outcomes`, and Journal & Edge fast/slow calibration cards (cache `v=20261231a`). Independent `code-explorer` + `architect` then `python-reviewer` + `security-reviewer` findings addressed (costs notional, probability sample gate, horizon dedupe/PIT clamps, overwrite protection, offline network default, first-touch direction, attribution/invalidation bounds). Tests: `tests/test_calibration_stats.py`, `tests/test_pool_calibration.py`, `tests/test_thesis_calibration.py`, `tests/test_calibration_api_ui.py` (+ existing walkforward/attribution suites).
  - **Systematic Research Desk Phase 8 — Signal-Leak Hardening & Automated Maturation (`Dec 29, 2026`)**: Fixed verifier false positives by attaching compact numeric-only market/global-macro context to each verifier bundle (`_market_evidence_context`; drops timestamps/free text/headlines/URLs/errors) and making numeric grounding source-tag scoped (market/macro numbers only ground lines that cite a market source tag; all other lines use stock evidence only). Added derived `lenses`/`scorecard`/`axes` source tags only when discovery ran; propagated provider errors into aggregate `llm_usage.error_types` and report LLM line; marked deterministic fallback evaluations in reports; replaced misleading `LIMIT` order lines for watch-only/`NONE`-size picks with `NO ACTIVE ORDER`. Added `tl_tools/core/maturation.py` + `run_maturation.py` + `run_maturation.ps1` (offline-first; bounded `--online`; strict `as_of` validation; calls `thesis_review` + cached/memoized/budgeted journal review; atomic `data/maturation_status.json`; nonzero exit on errors; never mutates watchlists/portfolio/config), added allowlisted scheduler task `TrendlyneOutcomeMaturation` (Mon–Fri 16:15) to `ui_server` + Setup checklist, and isolated default status path in `tests/conftest.py`. `journal_review.run_reviews` now shares a `TTLCache`, memoizes per-ticker fetches across horizons, bounds entries/tickers (`JOURNAL_REVIEW_MAX_ENTRIES`/`JOURNAL_REVIEW_MAX_FETCH_TICKERS`), and honors `as_of` in read-only queries. Tests: `tests/test_phase8_signal_leaks_maturation.py`.
  - **Systematic Research Desk Phase 9 — Deterministic Valuation & Forensics Core (`Dec 29, 2026`)**: Added `tl_tools/core/valuation.py` (input extraction from metrics/snapshot financials/consensus/shareholding; forensic checks for Piotroski, leverage with BFSI exemption, promoter pledge, Sloan accrual risk, Altman distress, negative profit, revenue/profit divergence, earnings deceleration, ROE/ROCE reversion; two-stage earnings-multiple scenario valuation with bear/base/bull probabilities, expected upside, reverse-implied growth, peer-relative spreads, explicit `INSUFFICIENT`/missing/proxy warnings; non-finite/bounds guards; pure FCFF DCF helper for future data). Extended `stock_section.parse_financials_text`/`financials_to_metrics` to capture absolute quarterly/annual Revenue & Net Profit Rs Cr levels (including negative/parenthesized losses) + backfill legacy cache highlights. Wired valuation/forensics into `graph.py` bundle construction, Signal Card prompt lines/caveats, critic compact bundle, verifier critical-forensic hard cap with fail-closed cap precedence (`VERIFY_GAP`/`ALERT_ONLY`), report lines, `single_stock_research.py` parity, and `journal_entries` additive `valuation_json`/`forensics_json` columns (old-schema additive migration, strict JSON bounds). Tests: `tests/test_valuation_forensics.py`, `tests/test_single_stock_research.py`.
  - **2026-12-30 updates (`17f755b` → `89dc1cd`) — Research Methodology, Strategy Separation & Audit Hardening**:
    - **Audit Fixes & Tool Lifecycle (`17f755b`, `9cbf3a7`, `b275f5f`)**: Fixed STCG loss-erasure bug in `backtest_lab.py`; fixed `data_gaps` handling, transient-only LLM retries, and SKIP thesis suppression in `graph.py`; added `tl_tools/core/tool_lifecycle.py` (`GET /api/tools/lifecycle`, Scout lifecycle/gap audit, circular-consensus `source_screeners` skip, `consecutive_missing_columns`); raised `max_prefilter_upstox=60`; guarded `bench_tracker.py` enrollment triggers (`TRIGGER_REVIEW_DIRECTION` / `TRIGGER_ALREADY_MET_AT_ENROLLMENT`).
    - **Gold-Standard Research Methodology (`5efa6d5`)**:
      - `graph.py`: Raised `top_pdf_excerpt` slice from `[:600]` → `[:1200]` (matching `nse_announcements.py`); added `delivery`/`consensus`/`insider_sast` to `executed_sources` when present; added `StockEvaluation.analysis_memo` and un-anchored Analyst prompt (explicit valid source tags, forbids `[data_gaps]`/`[technical]`, score consistency in `model_gap_reason`); switched Critic to genuinely **cross-provider** Groq `openai/gpt-oss-120b` primary → Gemini fallback with **Pre-Mortem** framing (`-30%` 12M failure test).
      - `tl_tools/approved/trendlyne_alpha.py`: Added `(stock, client, action, rounded_value)` deduplication and `MATERIAL_INSIDER_MIN_CR = 1.0` noise filter in `parse_group_insider_rows()` (preserving unknown-value rows).
      - `tl_tools/core/lenses.py`: `build_pool_context()` now accepts both `{upgrades, downgrades}` dicts and flat `broker_actions` lists.
      - `tl_tools/core/thesis.py`: `derive_scenario_anchors()` defaults to Mauboussin expectations-first (`use_consensus_as_base=False`), exposing `consensus_reference` separately instead of blindly anchoring `base` on consensus.
      - `tl_tools/core/scoring.py`: Horizon-matched `_volatility_floor_stop(..., track=...)` (`swing`: `max(1.5×ATR, 3%)`; `long_term`: `min(25%, max(2.5×ATR, 8%))`).
      - `tl_tools/core/validation.py`: Added zero-dependency López de Prado primitives: `deflated_sharpe_ratio()` (wired into `compute_validation_scorecard()`), `purged_embargoed_splits()`, and `probability_of_backtest_overfitting()` (CSCV).
    - **Two-Score Separation, Multibagger Seeds, Sleeve Hurdles & Core Universe (`89dc1cd`)**:
      - `tl_tools/core/scoring.py`: Added orthogonal `compute_business_score()` (`0–100`, zero technicals/macro), `compute_timing_score()` (`0–100`, zero ROE/ROCE/PE), `classify_two_score_bucket()` (`BLOCKED`/`ACT_NOW`/`CORE_WATCH`/`TACTICAL_SWING_ONLY`/`PASS` — Grade-A compounders on pullbacks stay `CORE_WATCH` → `TRACK_WAIT_FOR_ENTRY`, never `SKIP`), `assess_multibagger_profile()` (`₹500–20,000 Cr` runway, `ROCE/ROE >= 18%`, `Rev >= 15%`, `PAT >= 20%`, `D/E <= 0.5`, `Pledge <= 1%`, clean forensics, `ADV >= ₹2 Cr/d`, explicit base-rate caveat), and `evaluate_sleeve_hurdle()`. Removed `consensus_target` as #1 in `_derive_target()` (now `valuation_base` → `high_52w` → `swing_high_20d`; consensus exposed strictly as `consensus_reference` / `consensus_gap_pct`).
      - `config.py`: Separated `CORE_LONG_TERM_SCREENERS` vs `OPT_IN_TACTICAL_SCREENERS`; added `SLEEVE_RULES` and `HORIZON_PROFILES["event_1d"]` (`diagnostic_only=True`, no buy calls) + `HORIZON_PROFILES["multibagger"]`; defaulted `auto` to core long-term compounders.
      - `tl_tools/core/universe.py`: Added read-only `get_hard_block_cooldowns(days=14)` (wired into `graph.py` snapshot selection to deprioritize `LOW_LIQUIDITY`/`ASM_GSM_SURVEILLANCE`/`FORENSIC_ACCRUAL_RISK`/`CORP_ACTION_SUSPECT`) and `build_core_universe(max_size=30)`.
      - `graph.py`: Renders `Two-Score`, `Multibagger Seed`, `Consensus Ref`, and `Sleeve Hurdle` lines in reports.
- **Live Edge & Score Calibration (`6c74898`)**: Smooth Mauboussin `tanh` growth fade + cyclical peak haircut + no low-PE doubling in `valuation.py`; multibagger data gate (`8`-criteria denominator, both YoY growths required, rejects negative upside); `SECTOR_DISAGREEMENT` note + `WAIT_ENTRY_ZONE_BREACHED` bucket alignment; `CROSS_PROVIDER_DEGRADED` Critic fallback warning in `graph.py`.
  - **Current baseline**: **`725 passed, 2 warnings`** (offline `pytest`, workspace; live scans `scan_20261230_012818_261685` & `scan_20261230_020151_732653` + direct Groq Pre-Mortem Critic verified).

---

## Low-Cost "Training" & Memory Strategy (No Early Fine-Tuning)

Skip cloud weight fine-tuning until 500+ verified `(evidence → verdict → forward outcome)` traces exist (at which point a local 3B–8B Ollama LoRA becomes optional for 0 cloud tokens). Achieve immediate savings at ₹0 via:
1. **Concise output contracts**: Cap bullet counts and word lengths (~40–60% fewer output tokens).
2. **Golden examples (`data/examples.json`)**: 2–3 tiny verified JSON examples (`ADD_TO_WATCHLIST`, `ALERT_ONLY`, `NO_ACTION`) in ~150–200 tokens.
3. **Distilled playbook memory (`data/playbook.json`)**: 1-line rules learned from past runs and `y/n` decisions; inject only top 2–3 matching rules (~60–100 tokens).
4. **Static prompt prefix**: Keep `system prompt + 1-line tool registry + golden examples` identical at the top of every call so implicit prefix caching applies.

---

## Rate-Limit & Failure Policy

- **LLM timeout/accounting**: Providers are configured with `request_timeout/timeout = config.LIMITS["llm_timeout_sec"]` (`30s`) and SDK retries disabled; `invoke_with_backoff()` uses `llm_max_retries`/`llm_backoff_base_sec` and records `calls`, `attempts`, `retries`, `timeouts`, `elapsed_ms`, and provider token counts when exposed in `llm_usage` (report line + `scan_quality` columns; honest `tokens=n/a` when a provider does not report usage).
- **Gemini HTTP 429 / Timeout** → automatic fallback to `openai/gpt-oss-120b` via `.with_fallbacks([...])`.
- **Groq HTTP 429 / Timeout** → brief backoff/fallback; on persistent failure, save deterministic `pandas` shortlist report to `exports/` so no scan is wasted.
- **Playwright Auth / CAPTCHA** → immediate graceful pause with clear console message + optional Telegram alert (`"Please sign into Trendlyne in the debug Chrome window."`).

---

## Testing Standard (Required for All Coding Agents)

Follow [TESTING_STRATEGY.md](TESTING_STRATEGY.md) before claiming any feature works:
- Separate **offline `pytest`**, **live read-only smoke**, **UI/SSE forensic audit**, and **30/90/180/365d forward edge** statuses honestly.
- Always run `python -m pytest -q` (and `python tool_promoter.py --check <name>` for staged drafts).
- Never mutate real watchlists, bypass login/CAPTCHA/paywalls, or commit `.env`, `chrome_profile/`, `data/`, `exports/`, or `*.db`.
