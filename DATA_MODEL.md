# Data Model & Artifacts

This lightweight architecture uses **flat CSV exports**, **JSON-serializable LangGraph state**, **SQLite checkpointing (`SqliteSaver`)**, and **Markdown reports**—no heavy database migrations needed.

---

## 1. `ResearchState` (LangGraph + `SqliteSaver`)

Persisted automatically to `data/checkpoints.db` keyed by `thread_id` (e.g., `scan_20261221_1600`):

### v1 Fields (Implemented)

| Field | Type | Description |
| --- | --- | --- |
| `user_goal` | `str` | Natural-language prompt for the scan |
| `attempt` | `int` | `1` (primary screener) or `2` (`backup_value`) |
| `selected_screener` | `str` | Key in `config.SCREENERS` |
| `active_filters` | `dict[str, Any]` | Bounded `pandas` cutoffs requested by Commander |
| `applied_filters` | `dict[str, Any]` | Cutoffs actually enforced (column existed in CSV) |
| `skipped_filters` | `list[str]` | Filters skipped because column was missing from CSV |
| `filtered_candidates` | `list[dict]` | Top 8–10 rows after numeric filtering |
| `deep_snapshots` | `list[dict]` | 3–5 compact snapshots (strictly ≤ 2,500 chars each) |
| `needs_retry` | `bool` | Whether Pass 1 triggered Pass 2 |
| `llm_fallback_used` | `bool` | Whether Analyst fell back to deterministic mode (skips Pass 2) |
| `evaluations` | `list[dict]` | Full structured evaluations (merged across passes) |
| `proposed_actions` | `list[dict]` | Ranked recommendations awaiting `y/n` approval |
| `execution_logs` | `list[str]` | Status log for watchlist adds, reports, alerts |
| `auth_paused` | `bool` | True if login/CAPTCHA halted the run |
| `dry_run` | `bool` | True to skip watchlist clicks and live Telegram pushes |

### v2 Additional Fields (Planned)

| Field | Type | Description |
| --- | --- | --- |
| `market_pulse` | `dict` | Compact `/markets-today-loggedin/` snapshot (≤ 2,500 chars) |
| `market_regime` | `dict` | Deterministic `{stance, score, reasons}` (`RISK_ON` \| `NEUTRAL` \| `RISK_OFF`) |
| `research_plan` | `dict` | Bounded `ResearchPlan` chosen by Orchestrator |
| `replan_count` | `int` | Number of re-plan loops executed (capped at `<= 1` or `2`) |
| `page_loads_used` | `int` | Counter enforced against session `max_page_loads` |
| `evidence_bundles` | `list[dict]` | Per-stock combined metrics, sections, peer rank, `red_flags`, `scan_diff_status` |
| `verification_results` | `list[dict]` | Output of zero-token `verifier.py` hallucination guard |
| `data_gaps` | `list[str]` | Missing columns, failed pages, or unavailable sections |
| `tool_gaps` | `list[str]` | Missing capabilities logged for offline Platform Scout / Tool Builder |

---

## 2. Compact Stock Snapshot (`deep_snapshots[i]`)

```json
{
  "ticker": "INFY",
  "url": "https://trendlyne.com/equity/...",
  "captured_at": "2026-12-21T16:05:12+05:30",
  "dvm_summary": "D: 74 | V: 52 | M: 68 (Strong Performer)",
  "technicals_summary": "Above 50 & 200 DMA, RSI 58, Moderate bullish",
  "ownership_summary": "Promoter 14.6% (stable, 0% pledge), FII +0.4% QoQ, DII +0.2% QoQ",
  "recent_triggers": [
    "2026-12-18: Announced ...",
    "2026-12-10: Deal win ...",
    "2026-11-28: Board update ..."
  ],
  "char_count": 640
}
```

---

## 3. Proposed Action (`proposed_actions[i]`)

```json
{
  "ticker": "INFY",
  "stock_name": "Infosys Ltd",
  "action": "ADD_TO_WATCHLIST",
  "watchlist": "AI_Research_Shortlist",
  "conviction_score": 8,
  "thesis": "High durability compounder with improving institutional flow.",
  "risks": "IT discretionary spend slowdown ..."
}
```

---

## 4. v2 Planned Schemas (`ResearchPlan`, `MarketPulse`, `VerificationResult`, Memory)

### `MarketPulse` (`market_pulse`)
```json
{
  "captured_at": "2026-12-23T09:30:00+05:30",
  "indices": {"NIFTY50": "-0.45%", "BANKNIFTY": "-0.80%", "MIDCAP100": "+0.20%"},
  "breadth": {"advances": 1120, "declines": 1340, "ratio": 0.84},
  "india_vix": 14.8,
  "fii_dii_net_cr": {"fii": -1250.4, "dii": 1680.2},
  "top_sectors": ["Pharma", "IT"],
  "weak_sectors": ["Realty", "PSU Bank"],
  "top_headlines": ["...", "..."],
  "char_count": 620
}
```

### `ResearchPlan` (`research_plan`)
```json
{
  "market_stance": "NEUTRAL",
  "plan_summary": "Defensive quality scan; verify shareholding on top 2 finalists.",
  "steps": [
    {"tool": "export_screener", "args": {"key": "quality_growth"}},
    {"tool": "stock_section", "args": {"ticker": "TOP_2", "section": "shareholding"}}
  ],
  "stop_condition": "Conclude with NO_ACTION if breadth < 0.7 and no finalist passes red-flag check."
}
```

### `VerificationResult` (`verification_results[i]`)
```json
{
  "ticker": "VISAKAIND",
  "passed": true,
  "unverified_numbers": [],
  "invalid_sources": [],
  "contradictions": [],
  "action_downgraded": false
}
```

### `tl_tools/staging/<tool_name>/` Bundle (Tool Builder Output)
- `tool.py` — read-only function obeying compact JSON (`<= 2,500 chars`) & cache-key contract.
- `test_tool.py` — offline `pytest` unit test using a local fixture.
- `SPEC.md` — 1-line registry entry, cache TTL, page-load cost, and token-savings rationale.

---

## 5. Saved Local Files

| Path | Contents | Gitignored? |
| --- | --- | --- |
| `exports/<screener>_<ts>.csv` | Raw Trendlyne CSV exports | Yes |
| `exports/report_<ts>.md` | Timestamped Markdown summary report / honest memo | Yes |
| `exports/scout_memo_<ts>.md` | [v2] Platform Scout improvement proposals | Yes |
| `data/checkpoints.db` | LangGraph `SqliteSaver` run history & paused states | Yes |
| `data/cache.db` | SQLite TTL cache (market pulse, Upstox candles, BSE/NSE filings, shortlists) | Yes |
| `data/journal.db` | Multi-horizon Research Journal (`journal_entries`, open Radar triggers) | Yes |
| `data/examples.json` | 2–3 compact golden few-shot JSON examples | Yes |
| `data/playbook.json` | Distilled 1-line YoY-first regime rules | Yes |
| `data/trendlyne_params_india.json` | 116 curated verbatim Trendlyne India parameters (`No` / `Basic Plan`) | Yes |
| `data/trendlyne_params_india_full.json` | 1,373 eligible `No` + `Basic Plan` params (799 backtestable) | Yes |
| `data/research_library.json` | 8 evidence-backed equity frameworks (NSE factor indices, IIM-A, PEAD, etc.) | Yes |
| `data/screener_specs/*.json` | Saved `SmartScreenerSpec` JSON specs for presets & Scout drafts | Yes |
| `data/curiosity_backlog.json` | Platform Scout hypothesis lifecycle tracker (`proposed` / `staged` / `promoted` / `retired`) | Yes |
| `data/scout_memos/*.json` | Structured weekly Platform Scout archive | Yes |
| `data/screenshots/*.png` | Watchlist confirmation & auth/error screenshots | Yes |
| `chrome_profile/` | Dedicated signed-in Chrome profile | Yes |

## 2026-12-25 Schema Additions

- **`journal_entries` (in `data/journal.db`)**: Added `trigger_rule_json` (`price_above`, `price_below`, `dma_reclaim`, `rsi_above`, `rsi_below`, `macd_positive`, `vol_ratio_above`, `rs_1m_positive`, `manual_fundamental`), populated `sector` via snapshot DOM fallback, and reliable `ltp_at_call` fallback.
- **`tracked_positions` & `position_events` (in `data/journal.db`, `bench_tracker.py`)**: Persistent lifecycle state machine (`WAIT_FOR_ENTRY`, `HOLDING`, `EXIT_REVIEW`, `PROFIT_REVIEW`, `ARCHIVED`) storing `sector`, `avg_tv_cr`, `last_ltp`, `dma_50`, `dma_200`, `rsi_14`, `vol_ratio_20d`, `rs_1m_pct`, `trigger_rule_json`, `data_status`, and `flags_json` (`21/21` active positions covered via `NSE_EQ`/`BSE_EQ` ISIN fallback).
- **`ResearchState` additions (`graph.py`)**: `horizon`, `all_candidates`, `all_snapshots`, `asm_gsm_data`, `upcoming_events_data`, plus `market_pulse` enrichments (`breadth`, `sensex_breadth`, `india_vix_source`, `broad_indices`, `broad_indices_as_of`, `sector_rotation`, `global_macro`, `new_52w_high`, `new_52w_low`).
- **Calibration tables & files (Phase 7)**: `candidate_outcomes` in `data/journal.db` (`outcome_id`, `scan_id`, `scan_date`, `ticker`, `horizon_days=30`, `call_date`, `target_date`, `entry_px`, `exit_px`, `stock_ret_pct`, `benchmark_ret_pct`, `excess_ret_pct`, `mae_pct`, `mfe_pct`, `status`, `lenses_json`, `axes_json`, `rank_score`, `coverage_pct`, `evidence_hash`, `context_json`, `data_json`, `UNIQUE(scan_id,ticker,horizon_days)`, indexes on date/status/ticker). `thesis_outcomes` (already in `theses` schema) now receives `upsert_outcome` rows at 30/90/180/365d with first-touch scenario/KPI/invalidation/corp-action details in bounded `data_json` (<=4KB) and indexes `(horizon_days,matured_at)`/`(thesis_id)`. `data/calibration.json` (`status: PRIOR_ONLY|CALIBRATED`, `horizon_days`, `n_matured_theses`, `probability_map` priors/empirical/posterior, scenario Brier/log-loss/ECE/reliability, EV IC, net expectancy after costs, paper_gate, fit window/stale/errors); `data/calibration_proposals.json` (`proposed|accepted|rejected|applied` plus any other non-`proposed` human status preserved; `requires_human=true`, `applied=false`; IDs derived from `kind|scope`, payloads bounded, Scout never overwrites human decisions/corrupt files and does not create an empty file). `candidate_outcomes`/`thesis_outcomes` upserts never downgrade an existing valid OK row to a null/error row; JSON fields are bounded as valid JSON (truncation marker) rather than sliced mid-token; status codes `NO_CANDLES`/`NO_PRICE`/`NO_BENCHMARK` are reported but not written as new matured outcomes in `thesis_review.py`. `calibration.json` also carries `net_expectancy_status`/`net_expectancy_n`, scenario counts (`n_theses_with_probs`, `n_censored_none`, `n_unanchored`), and EV/net fields are primary-horizon/distinct-thesis. No schema rewrite of existing tables/indexes beyond additive `CREATE IF NOT EXISTS`; all calibration GETs use `open_db_ro`/`ensure_schema=False` and old/missing DBs stay byte-identical.
- **Valuation/Forensics & Maturation (Phases 8–9)**: `journal_entries` gets additive `valuation_json` (verdict, expected upside, reverse-implied growth, peer-relative spreads, scenarios/probabilities/warnings/coverage) and `forensics_json` (status, coverage, flags, positives, missing) via idempotent `ALTER TABLE` migration; old-schema DBs backfill columns on open. `financials_yoy`/cached financial section may include absolute Rs Cr levels (`quarterly_revenue_cr`, `quarterly_pat_cr`, `annual_revenue_cr`, `annual_pat_cr`). `data/maturation_status.json` is an atomic summary of the latest `run_maturation.py` run (`thesis`/`journal` summaries, warnings, errors, timestamps; status `ok`/`partial`); `run_maturation.ps1` logs to `exports/maturation_runs.log`. No new SQLite tables beyond existing; valuation/forensics values are pure derived fields.
- **Portfolio v2 (`data/portfolio.json`, `tl_tools/core/portfolio.py` + `portfolio_analytics.py`, Phase 6)**: Additive optional holding fields `entry_date` (`YYYY-MM-DD`, 1990-01-01..today+1), `stop_price` (`>0`), `thesis_id` (`<=64`, allowlisted chars), `correlation_group` (manual overrides derived sector cluster; `correlation_group_is_manual`), plus `schema_version=2`, `holdings_by_ticker`, `thesis_ids`, `correlation_groups`. Loader/server never fabricate missing values; unknown JSON keys are preserved on patch/full save. Deterministic read-only analytics (`GET /api/portfolio/analytics`, additive `/api/bench` `portfolio_analytics` + per-position fields, additive Dossier `portfolio_analytics`): paper vs real book segregation, fills replay audit (`position_field` is source of truth, replay only verifies/round-trips), cost-weighted return vs cached NIFTY 500 price-index proxy (`is_tri=false`, no dividend add-back; missing cache/entry px → `None` + flags), per-thesis status/P&L/EV attribution, weighted expected return with explicit `MIXED_HORIZONS`/`INCOMPLETE`/`NO_WEIGHTS`, advisory scenario heat (never feeds caps), sector/correlation groups, cap breaches + verbatim kill switch, validation trade stats/maturing gate. New confirm-gated narrow patch `POST /api/portfolio/holdings/{ticker}`; full `POST /api/portfolio` requires `confirm=true`, returns 409 on corrupt existing file unless `replace_corrupt=true` (with backup), preserves unsent caps/unknown keys and rejects duplicate/extra fields. No SQLite DDL added in Phase 6; read-only GETs use `open_db_ro`/`ensure_schema=False` (including Evidence/Journal/Dossier cache paths).
- **Unified `events` / `event_thesis_links` (Phase 5, `tl_tools/core/events.py` + `event_extraction.py`)**: Same table (`events` in `data/journal.db`; no duplicate event table/migration). Deterministic adapters remain parser/verified-primary; residual LLM rows use `extraction_method="llm_residual"`, `verified=1` only when fully quote/numeric-grounded with ≥1 fact (otherwise `verified=0` context-only), `source_reliability` hard-capped `<=0.55` (<0.60 verified-event gate), Python-recomputed `materiality_score`, bounded `facts_json` (≤3 grounded facts), `kpi_hints_json` (≤2), and `llm_meta_json` (`event_extraction_v1` metadata/issues; never raw snippet/response). Deduped by snippet-scoped `content_hash`; links use `event_thesis_links` (`linked_by="llm_residual"`, `impact="context_only"` when unverified). Daily residual ledger: `data/event_llm_ledger.json` (≤30 calls/day, token cap, fail-closed corrupt handling). Read APIs: read-only `GET /api/events` and thesis detail linked/context-only events.
- **Evaluation trade-plan fields**: `entry_zone`, `invalidation_price`, `why_now_vs_cash`, plus deterministic-only `size_tier`, `size_tier_cap`, `suggested_weight_pct`, `stop_distance_pct`, `sizing_basis`, and `size_cap_reasons` (`size_tier` removed from LLM output schema).
- **Cache keys (`data/cache.db`)**: Added `global_macro:latest` (`1h`), `asm_gsm:active_list` (`24h`), `nse:upcoming_event_calendar` (`6h`), and `TTLCache.remaining_ttl(key)`.

## 2026-12-27 Schema Additions (`08fac51` → `382687f`)

- **`scan_quality` (in `data/journal.db`, `tl_tools/core/journal.py`)**: Per-scan telemetry (`thread_id`, `run_date`, `screener`, `regime`, `regime_data_quality`, `missing_signals_count`, `eval_count`, `ltp_populated_pct`, `sector_populated_pct`, `trigger_rule_pct`, `verifier_flags_count`, `critic_downgrades_count`, `discipline_warnings_count`, `pages_used`, `max_pages`, `llm_fallback_used`, `commander_overridden`, plus `llm_calls`, `llm_attempts`, `llm_retries`, `llm_timeouts`, `llm_elapsed_ms`, nullable `llm_tokens_total`). Zero-evaluation scans are logged too.
- **`get_open_radar_triggers()`**: Now returns `trigger_rule_json` alongside `revisit_trigger` for deterministic evaluation.
- **`market_regime` split (`tl_tools/core/rules.py`)**: Adds derived `tape_1d` (`RISK_ON|NEUTRAL|RISK_OFF|unknown`) and `structural_trend` (`BULLISH|NEUTRAL|BEARISH|unknown`) alongside backwards-compatible `stance` and `score`.
- **Quant scoring fields on evaluations (`tl_tools/core/scoring.py`)**: `quant_score`, `quant_coverage_pct`, `quant_action`, `quant_components`, `track`.
- **Local portfolio config (`data/portfolio.json`, template `portfolio.example.json`, gitignored)**: `total_capital_inr`, `cash_pct`, `current_drawdown_pct`, `risk_per_trade_pct`, `max_single_weight_pct`, `max_sector_weight_pct`, `max_positions`, `min_cash_pct`, `holdings[]` (`ticker`, `sector`, `weight_pct`, `avg_price`, `qty`, `value_inr`).
- **Verification result field**: `discipline_warnings` list (`trigger_missing_volume_filter`, `trigger_already_extended`, `trigger_should_be_price`).

## 2026-12-28 Schema Additions (`9a4e19e` → `683ebf3`)

- **`scan_quality` ablation columns (`data/journal.db`, `tl_tools/core/journal.py`, safe `ALTER TABLE` migration)**: Added `sub_regime`, `playbook_preferred_screener`, and `commander_selected_screener` (raw LLM pick before guardrails) for ongoing LLM-vs-playbook ablation tracking.
- **`scan_quality` LLM accounting columns (safe `ALTER TABLE` migration)**: Added `llm_calls`, `llm_attempts`, `llm_retries`, `llm_timeouts`, `llm_elapsed_ms`, and nullable `llm_tokens_total` (`NULL` when the provider did not report usage).
- **`ResearchState` additions (`graph.py`)**: `allow_retry` (default `False`), `playbook_preferred_screener`, `commander_selected_screener`, `llm_usage` (`calls`, `attempts`, `retries`, `timeouts`, `elapsed_ms`, `prompt_tokens`, `completion_tokens`, `total_tokens`, `tokens_reported`, `by_role`).
- **`market_regime` additions (`tl_tools/core/rules.py`)**: `sub_regime`, `raw_sub_regime`, `hysteresis_pending`, `india_vix`, `mmi_value`.
- **Candidate & snapshot additions (`tools.py`, `graph.py`, `nse_announcements.py`, `stock_section.py`)**: `exchange_flag` (`"BSE_ONLY"` when `NSE Code` is blank), `source_screeners[]` (cross-screener union provenance), `opportunity_pool` (`"ACTIVE_SETUP"` | `"REVERSAL_WATCH"`), `top_pdf_excerpt`, `delivery_summary`, `consensus_summary`, `consensus_metrics`, `insider_sast_summary`, `insider_signal`, `broker_action_alert`, `discover_alert`.
- **New `cache.db` keys**:
  - `meta:regime_hysteresis` (persistent `{confirmed, pending, streak, last_session}`, `365d` TTL)
  - `trendlyne_alpha:participants_oi` (`6h`), `trendlyne_alpha:industry_results` (`24h`), `trendlyne_alpha:broker_actions` (`6h`), `trendlyne_alpha:discover_alerts` (`4h`), `trendlyne_alpha:group_insider` (`6h`), `trendlyne_alpha:equi_sector_breadth` (`6h`)
  - `stock_section:<TICKER>:{delivery,consensus,insider_sast}` (`24h` each)

## 2026-12-28 Dual-Track Blueprint Additions (Phases 1–4)

- **`data/trendlyne_atlas.json` (gitignored)**: `41` Trendlyne features (`plan_tier`, `source_of_truth`, `sync_direction`, `lifecycle_state`, `url_verified`, `local_twin`) + `6` machine-readable semantic rules.
- **`data/trendlyne_param_ontology.json` (gitignored, regenerated via `python -m tl_tools.core.atlas --build-ontology`)**: `1,373` eligible Free/Basic parameters tagged with `concept_group` (`22` groups), `polarity`, `sector_scope` (`all`/`bfsi_only`/`non_bfsi`), and `null_trap`.
- **`data/pit_snapshots.db` (gitignored, `tl_tools/core/pit.py`)**: Append-only bi-temporal `pit_snapshots` table (`ticker`, `feature`, `valid_time`, `knowledge_time`, `content_hash`, `payload_json`, `UNIQUE(ticker, feature, valid_time, content_hash)`).
- **`data/shadow_runs.jsonl` (gitignored, `shadow_runner.py`)**: Side-effect-suppressed Track B comparison logs (`mode`, `side_effects_suppressed`, `track_a_thread_id`, `traps_flagged`, `archetypes_found`, `results[]`).
- **New `cache.db` keys**: `swot_checklist:<TICKER>` (`24h`), `concalls:<TICKER>` (`7d`), `discover_bank:<template>:<TICKER|ALL>` (`4h`).
- **New API endpoints (`ui_server.py`)**: `GET /api/atlas`, `POST /api/sync/diff` (read-only), `GET /api/attribution`.
- **Story API enrichments (`/api/runs/{thread_id}/story`)**: `action_counts` (`{buy, radar, alert, skip}`), `executive_takeaway`, `router_note`, `portfolio_configured`, `scan_quality`, `bench_snapshot`, `playbook_preferred_screener`, `commander_selected_screener`, and per-evaluation `ltp`.
- **`/api/market` additions**: `participants_oi`, `industry_results`, `broker_actions`, `discover_alerts`, `group_insider`, `equi_sector_breadth` (plus matching `cache_meta` entries).
