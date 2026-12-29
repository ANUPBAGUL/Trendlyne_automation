# Concrete Implementation Plan — Systematic Research Desk

> Status: **implementation complete for Phases 0-9 + 2026-12-30 research methodology & strategy upgrades** (offline baseline **`721 passed, 2 warnings`**, commit `89dc1cd`; forward paper-mode validation remains ongoing until 30/100 matured observations). Phase 0-1 added the evidence scorecard, Evidence Lake, unified deterministic events, and raw screener rows; Phase 2 added six discovery lenses, hard gates, Discovery Desk API/UI, and finalist scorecard/lens wiring; Phase 3 added the Pydantic-validated thesis registry/versioning/status history, deterministic fallback theses, anchor/structure repair + numeric/source verification, scenario EV with labeled hurdle, fractional Kelly with 1.25x bear gap-stop, liquidity cap, shadow EV logging, and opt-in EV-only-lowers sizing; Phase 4 added PIT flow inference, the pure thesis sell-state machine with 2-bar hysteresis/HARD immediate rules, corporate-action guard + clear path + chain-linked P&L, idempotent fills/P&L/trim/ack/override, `run_check` providers + event cooldown dedupe, read-only `/api/theses` GETs, confirm-gated actions, and the Theses & Sell State UI + Bench/Dossier thesis cards; Phase 5 added the residual LLM event extractor with deterministic quote/numeric grounding, context-only downgrade, fail-closed daily ledger, parser-first residual selection, bounded static-prefix prompts, read-only `/api/events`, linked-event thesis detail, and read-only Event Timeline UI; Phase 6 added portfolio analytics/attribution, optional portfolio v2 metadata, confirm-gated portfolio APIs, and read-only GET hardening; Phase 7 added fast 30d pool calibration + slow 30/90/180/365d thesis calibration, Brier/log-loss/ECE/EV IC/net expectancy, paper gate, library-only Bayesian shrink (flag OFF), review-only proposals, and Journal & Edge calibration UI; Phase 8 added signal-leak hardening (source-tag scoped grounding, numeric-only market context, provider error visibility, fallback/report honesty, `NO ACTIVE ORDER`) and offline-first automated maturation (`run_maturation.py/.ps1` + `maturation.py`, atomic `data/maturation_status.json`, `TrendlyneOutcomeMaturation` Mon–Fri 16:15, bounded/memoized journal review); Phase 9 added deterministic valuation/forensics (`valuation.py`, two-stage earnings-multiple scenario proxy + FCFF DCF helper, forensic flags, financials absolute-level parsing, Signal Card/critic/verifier/report/journal wiring, single-stock parity, critical-forensic cap precedence, strict JSON guards).
> Goal: move from "one narrow pre-filter -> 4 finalists -> arbitrary 1-10 score" to a systematic research desk that uses all collected market/stock/story data through **layered filtering**, **multi-axis evidence**, **probabilistic theses**, **risk-first sizing**, **continuous tracking**, and **trim/sell recommendations**.
>
> Hard constraints: paper mode + HITL retained; no live watchlist/portfolio mutation without `confirm=true`; no raw HTML/screenshots to LLMs; deterministic Python owns all math/gates/risk; no Trendlyne login/CAPTCHA/paywall bypass; no new dependencies.

---

## 1. Current baseline and gaps

**Reusable foundation:** `market_pulse.py`, `upstox_data.py`, `global_macro.py`, `external_sentiment.py`, `stock_section.py` (financials, shareholding, delivery, consensus, insider_sast, buy_sell_zone, deals, monthly_mf, research_reports, corporate_actions), `nse_announcements.py`, `upcoming_events.py`, `trendlyne_alpha.py` (`participants_oi`, `industry_results`, `broker_actions`, `discover_alerts`, `group_insider`, `equi_sector_breadth`), `market_events.py`, `asm_gsm_guard.py`, `nse_corporate_actions.py`; `scoring.py`, `rules.py`, `verifier.py`, `portfolio.py`, `costs.py`, `walkforward.py`, `validation.py`, `attribution.py`, `pit.py`, `journal.py`, `bench_tracker.py`; existing `journal_entries` / `scan_quality` / `tracked_positions` / `position_events` / `pit_snapshots` tables.

**Gaps addressed by this plan:**
1. Filtered shortlist discards raw exported rows; all collected data is not persisted in one queryable candidate evidence record.
2. One hand-weighted 1-10 score mixes correlated factors, uses crude absolute PE anchors, lacks sector-relative normalization and probability calibration; missing data renormalizes upward.
3. LLM conviction score and quant score are not linked; Critic downgraded 10/10 score>=7 rows to WAIT (reported separately).
4. No thesis registry, no dated news/story timeline linked to theses, no scenario probabilities/expected value, no continuous thesis tracker, no sell state machine.
5. Calibration is blocked on long-horizon maturation; no fast 30-day discovery feedback loop.

**Non-goals:** no promise of top-0.1% returns; no auto-trading; no unverified hosts; no LLM price-target invention; no change to existing action thresholds in Phase A/2.

---

## 2. Target architecture

```text
All data feeds (market, flows, fundamentals, results, news/filings, concalls, technicals)
  -> [1] Evidence Lake (journal.db: scan-wide candidate evidence + unified dated events)
  -> [2] Market & Money-Flow Operating Picture (regime, sectors, FII/Pro OI, breadth, macro)
  -> [3] Layered Filtering
        L0 hard eligibility gates (fail closed; never LLM-relaxed)
        L1 multi-lens discovery (6 broad lenses; union pool 30-80; missing != negative)
        L2 multi-axis sector-relative scorecard (axes separate; coverage-shrunk)
  -> [4] Deep Researcher (page-budgeted, lens-diverse + fresh)
  -> [5] Thesis Engine (story/variant perception/KPIs/scenarios/EV/invalidation)
  -> [6] Risk & Portfolio Engine (fractional Kelly/risk budget/caps/kill-switch)
  -> [7] HITL Executor (paper/report-only default)
  -> [8] Thesis Tracker & Sell State Machine (HOLD/WATCH/TRIM/EXIT/THESIS_BROKEN/TIME_STOP/ROTATE)
  -> [9] Calibration: fast 30d pool feedback + slow thesis outcomes -> proposals
```

**Rule:** data is used twice - broadly for discovery (deterministic lenses/scorecard on all candidates), deeply for selected finalists (evidence/thesis). Filtering is layered and specialized, not one global PE/Durability cutoff.

---

## 3. Filtering model

### L0 - Hard eligibility gates (all candidates; excluded rows remain visible in lake/API)
| Gate | Condition | Effect |
|---|---|---|
| `ASM_GSM_SURVEILLANCE` | ticker/BSE code in loaded surveillance list | `eligible=false` |
| `ADV_BELOW_FLOOR` | known `avg_tv_cr_20d` below configured prefilter floor (reuse existing constant/threshold; candidate threshold 2-3 Cr, configurable) | `eligible=false` |
| `CORP_ACTION_SUSPECT` | price discontinuity/unverified corp action | `eligible=false` (levels suspended) |
| `INVALID_PRICE` | known LTP <= 0 | `eligible=false` |

Unknown ADV -> not gated (tag `adv_unknown`, lower confidence). `ASM_GSM_DATA_UNAVAILABLE` -> not gated (tag `surveillance_unknown`, existing behavior). Stage-2 `check_red_flags`/`verifier` remain unchanged and final authority. Every row gets `{eligible, gate_reasons, tags, missing}`.

### L1 - Multi-lens discovery (exact deterministic criteria)
| Lens | Membership criteria (initial; versioned constants) | Score ingredients |
|---|---|---|
| `quality_compounder` | Durability >=60 AND (ROE >=12 or ROCE >=15; BFSI: ROE >=14 or ROCE >=16) AND (PAT qtr/fy >=0) AND pledge <=10 when known AND non-BFSI D/E <=2 when known AND no critical earnings-quality flag; BFSI exempts D/E/Piotroski | weighted components durability .25, ROE .15, ROCE .15, PAT qtr .15, PAT fy .10, rev .10, D/E .05, pledge .05; coverage-shrink |
| `pead_earnings_inflection` | Reuse `pead_ranker.rank_pead_universe`; member if PAT qtr >=15 OR (PAT qtr >=5 and qtr-fy >=10) OR (PAT qtr>0 and rev>0 and rapid_results match); rev not collapsing; no `SHARP_PROFIT_DROP`/`FALLING_KNIFE` | 0.5 PEAD percentile + 0.3 acceleration + 0.2 confirmation (DMA/RS) |
| `valuation_reset` | Requires `PE TTM > 0`, durability >=45, no falling knife/sharp drop; member on >=20% discount to 5y/3y/10y avg or industry PE, OR Valuation Score >=60, OR buy zone; BFSI uses P/B+ROE/zone proxy | cheapness vs history .30, vs industry .25, valuation score .20, drawdown reset .10, quality guard .15 |
| `momentum_leadership` | RS1M >=3 + above 50DMA + 200DMA >=0, OR RS3M >=5 + within 12% of 52W high, OR `BREAKOUT_VOLUME` + vol >=1.5; `chase_risk` if pct50 >18 (member visible, score capped 55); RISK_OFF x0.85; sector lead +/-3 | RS1M .25, RS3M .20, DMA50 .15, DMA200 .15, momentum .15, 52W proximity .10; RSI 50-72 bonus, >75 penalty |
| `money_flow_accumulation` | Member on delivery delta >=5pp/rising, FII+MF QoQ >=0.5, MF/FII holding 3M change >=0.2, promoter qoq/buy, group-insider buy, net block/bulk buy; blocker on promoter selling/institutional exit; missing sections -> coverage 0, never negative | delivery trend .25, delivery % .15, FII .15, MF .15, promoter .10, insider .10, deals .10; OI/breadth context only |
| `narrative_catalyst` | Positive catalyst required: matched order/capex/FDA/LOA events, Discover catalyst, broker upgrade, FRESH_CATALYST_SETUP, industry tailwind + confirmation, filings/concalls disclosure; negative-only -> member false with `negative_catalyst`; no feeds fetched -> not member | catalysts .30, upgrades .15, news reaction .20, industry .15, disclosure .10, negative -0.20 |

Lens output: `{member, score 0-100, coverage_pct, reasons (actual numbers), blockers}`. Union pool sorted by `(lens count, max lens score, PEAD score, rank score)`, target 30-80; `LIMITS["discovery_pool_max"]` soft cap. `pick_snapshot_slate` preserves existing freshness/active/reversal/backfill tiers, ordering inside tiers by lens strength, and reserves up to one slot per unrepresented lens when budget permits.

### L2 - Multi-axis scorecard (draft `scorecard.py` -> rename `evidence_scorecard.py`)
Axes: `quality, valuation, growth, momentum, money_flow, narrative, risk` (risk = safety).
- Canonical input from Evidence Lake `evidence_json.features`; legacy `context_by_ticker` bundle supported as fallback.
- Sector-relative percentile when sector has >=5 peers; 50/50 sector+pool blend for 3-4 peers (`basis="sector_blend"`, `peer_count`); else pool. Store basis/peer_count per component; majority at axis level.
- Coverage denominator counts only components available anywhere in the pool; BFSI excludes D/E/Piotroski/OCF-cashflow-quality from denominator; list `not_exported_components`.
- Axis score = `50 + (raw_percentile - 50) * coverage`; composite = `50 + (mean axis - 50) * overall_coverage`, `None` if coverage <35% or <3 axes populated; composite is diagnostic only, never action/membership.
- Fixes mandatory before wiring: coverage-shrunk composite; remove QoQ alias from YoY (add QoQ diagnostic only); exclude PE <= 0; narrative reads canonical evidence and distinguishes fetched-zero vs not-fetched; remove sector-constant `industry_pat_yoy` from growth (use `opm_change`, `ocf_yoy`, `qtr_accel`); narrative/money-flow components from canonical bundle/sections; explicit axis conflicts (`VALUE_HIGH_QUALITY_LOW`, `MOMENTUM_HIGH_FLOW_LOW`, `GROWTH_HIGH_RISK_HIGH`); no `action` key.
- Legacy quant score/action/threshold remain untouched in Phase A/2; axes/lenses feed discovery, selection, prompts, reports, UI.

---

## 4. Data & storage (single DB for new tables, PIT unchanged)

**Decision:** all new operational tables live in **`data/journal.db`** (same DB as journal/bench; trivial joins, backup, API/tests), keeping **`data/pit_snapshots.db`** unchanged for bi-temporal feature deltas. `tl_tools/core/db.py::open_db` already sets `PRAGMA journal_mode=WAL` and `busy_timeout` (15s default); add an explicit concurrency test for read-during-write and keep every connection on `open_db`.

### 4.1 Tables (idempotent migrations)

**Evidence Lake (created in Phase 1):**
```sql
evidence_runs(
  scan_id TEXT PRIMARY KEY, scan_date TEXT, knowledge_time TEXT,
  screener TEXT, attempt INTEGER, regime TEXT, sub_regime TEXT,
  universe_size INTEGER, eligible_count INTEGER, excluded_count INTEGER, union_size INTEGER,
  lens_counts_json TEXT, gate_counts_json TEXT, context_json TEXT,
  schema_version INTEGER, updated_at TEXT
)
candidate_evidence(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  scan_id TEXT, scan_date TEXT, ticker TEXT,
  stock_name TEXT, sector TEXT, industry TEXT, exchange_flag TEXT,
  eligible INTEGER, gate_reasons_json TEXT,
  lenses_json TEXT, lens_membership TEXT,
  axes_json TEXT, confidence TEXT, coverage_pct REAL, rank_score REAL,
  red_flags_json TEXT, missing_json TEXT,
  evidence_json TEXT,            -- canonical features/flags/catalysts/events/sources/missing, <=8 KB
  content_hash TEXT, valid_time TEXT, knowledge_time TEXT, created_at TEXT,
  UNIQUE(scan_id, ticker, valid_time, content_hash)
)
```
- `valid_time` = underlying fact date (`upstox_tech.as_of` else scan_date); `knowledge_time` = capture timestamp; `get_ticker_history(as_of=...)` filters `knowledge_time <= as_of`.
- `EvidenceStore.replace_scan(scan_id, run, candidates)` replaces one scan in a transaction (idempotent report-only -> approve/resume; same `scan_id=thread_id`).
- Canonical `evidence_json.features` flat snake_case map: durability, valuation, momentum, pe_ttm/3y/5y/10y, industry_pe, pb, roe, roce, debt_equity, piotroski, pat_qtr_yoy, pat_fy_yoy, rev_yoy, rev_qtr_yoy, opm, opm_change, ocf_yoy, promoter_pledge, market_cap, ltp, div_yield, technicals (DMA/RSI/MACD/ATR/ADV/52W/gap/RS/corp action), delivery_* and FII/MF/promoter qoq, consensus_*, insider counts, broker upgrades/downgrades, catalyst counts, days_to_next_event, BFSI flag, PIT deltas. Bounded catalysts (<=6x140 chars), flags (<=12), events (<=5), missing list; no raw HTML/large text.
- `prefilter_tech`: compact Upstox tech map for <=25 prefetched pool rows in state (not persisted separately; evidence_json holds normalized fields).

**Unified events table (created in Phase 1 with Phase 5 columns nullable/defaulted; NO separate `evidence_items` table):**
```sql
events(
  event_id TEXT PRIMARY KEY, ticker TEXT, stock_name TEXT,
  event_date TEXT, published_at TEXT, knowledge_time TEXT,
  source TEXT, source_url TEXT, source_id TEXT, source_reliability REAL,
  event_type TEXT, polarity TEXT, severity TEXT, materiality_score REAL,
  title TEXT, summary TEXT, content_hash TEXT, dedupe_key TEXT,
  extraction_method TEXT, verified INTEGER, raw_ref TEXT,
  facts_json TEXT, kpi_hints_json TEXT, llm_meta_json TEXT, created_at TEXT,
  UNIQUE(content_hash)
)
event_thesis_links(event_id TEXT, thesis_id TEXT, kpi_key TEXT, impact TEXT,
  materiality REAL, linked_at TEXT, linked_by TEXT, UNIQUE(event_id, thesis_id))
```
Deterministic event adapters (filings, alpha feeds, sections, calendar, snapshot triggers) and exact/near-dup collapse are built in Phase 1; Phase 5 only adds residual LLM extraction/enrichment on the same table (no duplicate writes/migrations). `candidate_evidence` remains the per-candidate snapshot/feature record; `events` is the dated cross-scan timeline. Numeric flow facts also recorded to PIT (`flow:<section>`, `event:<type>`).

**Theses & tracker (Phase 3/4; trimmed relational surface):**
- Relational queryable tables only:
  - `theses` (current head): `thesis_id`, ticker/name/sector/horizon/lens, `status`, `version`, origin, source thread/run date, entry LTP, created/updated/valid/knowledge time, thesis_hash, key_thesis, variant_perception, quant/conviction scores, verification_status/json, evidence_refs_json, llm_meta_json, semantic JSON columns: `scenarios_json`, `kpis_json`, `catalysts_json`, `invalidation_json`, `exit_rules_json` (Pydantic-validated), superseded_by/previous_thesis_id, indexes `(ticker,status)`, `knowledge_time`.
  - `thesis_versions` (append-only snapshots + changed_fields_json + reason)
  - `thesis_status_history` (thesis_id, from/to, reason_code/detail, price, evidence_event_ids_json, created_at)
  - `thesis_outcomes` (matured returns/scenario hit/KPI hit/invalidation hit, unique per thesis/horizon)
  - `events`, `event_thesis_links`, `position_fills` (real/paper fills: ticker, thesis_id, book, side, qty, price, fees_inr from `costs.py`, trade_date, note, dedupe hash)
- `tracked_positions` additive columns: `thesis_id`, `thesis_status` (orthogonal to existing `bench_state`), `thesis_status_pending`, `thesis_status_streak`, `thesis_last_eval_date`, `thesis_flags_json`, `qty`, `avg_cost`, `realized_pnl_inr`, `unrealized_pnl_inr`, `pnl_pct`, `alpha_since_entry_pct`, `benchmark_entry_px`, `track_mode` (`real|paper`). `position_events` add `thesis_id`, `rule_key`, `detail_key`.
- `candidate_outcomes` (Phase 7 fast loop): ticker/scan_id, horizon_days (default 30), entry_px, exit_px, stock/NIFTY-500 returns, excess, MAE/MFE, lens tags/axis snapshots at call time, computed_at (from `candidate_evidence` + Upstox candles).
- `journal_entries` additive columns: `lens_tags_json`, `scorecard_json`, `evidence_confidence`, and in Phase 3 `thesis_id`, `ev_return_pct`, `ev_excess_pct`, `ev_confidence`, `ev_per_unit_risk`, `sizing_model`.

### 4.2 Raw rows, persistence hooks & data-source matrix
- Extend `tools.filter_screener_csv_with_meta` to add `meta["raw_rows"]` (up to 50 JSON-safe rows) + `meta["filtered_count"]`; `screener_node` stores union `raw_candidates` in `ResearchState`.
- `persist_journal_from_state` calls `persist_evidence_from_state(state_vals, scan_id=thread_id, db_path=journal.db_path.parent / "journal.db")` inside try/except (never breaks scan/report); writes `evidence_runs` + `candidate_evidence`; does not touch `pit.record_run_snapshots`.
- Source -> evidence: screeners -> fundamentals/valuation/growth for every candidate; finalist snapshot/sections -> financials/delivery/consensus/shareholding/insider/deals/MF/reports/corp actions; filings/alpha/market feeds -> unified `events` + narrative/money-flow evidence; market pulse/macro/sentiment -> `evidence_runs.context_json` + regime modifiers; Upstox -> momentum/risk/liquidity/corp action; ASM/GSM -> L0 gates; PIT -> velocity/delta modifiers.
- `tests/conftest.py` isolates all new defaults (journal.db already patched; `candidate_outcomes`/calibration paths patched later).

---

## 5. Phased implementation plan

### Phase 0 - Rename/refine evidence scorecard (0.5-1 day)
- Rename untracked `tl_tools/core/scorecard.py` -> `tl_tools/core/evidence_scorecard.py` (no references today; avoid collision with validation/attribution scorecards).
- Apply fixes listed in Section 3 L2; keep `assess_candidates` entry point; legacy `context_by_ticker` supported.
- Add `tests/test_evidence_scorecard.py`: sector vs blend vs pool basis/peer_count; coverage-shrink/composite None; negative PE/QoQ regression; BFSI exemption; narrative canonical evidence vs missing; fetched-zero vs not-fetched; axis conflicts; no action key; legacy bundle fallback; corrupt/empty input.
- **Exit:** unit tests green; no production behavior changed.

### Phase 1 - Evidence Lake + raw rows + deterministic events (1.5-2.5 days)
- New `tl_tools/core/evidence.py`: `EvidenceStore` (schema, `replace_scan`, `get_scan`, `latest_scan`, `list_scans`, `list_candidates`, `get_ticker_history(as_of)`, `get_summary`), `normalize_candidate_evidence`, `persist_evidence_from_state`, `get_evidence_summary`.
- New `tl_tools/core/events.py` deterministic portion: `EventStore` (unified `events` schema, exact + near-dup collapse same ticker/window/token Jaccard, keep higher reliability, `upsert_event/many`, `link_thesis`, `list_events`, `events_for_ticker_since`, `to_pit`): pure adapters from existing fetched payloads `events_from_stock_announcements`, `events_from_market_bundle`, `events_from_trendlyne_alpha`, `events_from_stock_sections` (+ flow facts to PIT), `events_from_snapshot_triggers` (low reliability/context only), `events_from_upcoming_calendar`; regex-first classification, polarity/negation, deterministic materiality, source reliability table (official NSE/BSE 0.95, NSE calendar 0.9, Trendlyne ownership/delivery/insider 0.85, concall 0.8, broker/rapid 0.7, Discover 0.6, insight/recommended/snapshot 0.5-0.55); only verified + reliability >=0.6 events may later trigger HARD.
- Extend `tools.filter_screener_csv_with_meta` (`raw_rows`/`filtered_count`); `ResearchState` add `raw_candidates`, `prefilter_tech`, `discovery_pool`, `evidence_scorecard` (compact); `screener_node`/`researcher_node` collect raw/priority tech; `persist_journal_from_state` persist evidence; `graph` researcher best-effort `events.from_bundle` with errors logged; `journal_entries` additive columns (`lens_tags_json`, `scorecard_json`, `evidence_confidence`).
- Wire event adapters into graph/single-stock best-effort; `event_radar.py` optionally persists; no new network.
- Tests: `tests/test_evidence_lake.py` (replace_scan idempotent, alias mapping/no fabrication, valid/knowledge time/as_of, 60-row pool bounded <=8KB, PIT unchanged) + `tests/test_events_pipeline.py` deterministic half (adapters, dedupe/near-dup, reliability/materiality/polarity, PIT no look-ahead, malformed payload errors) + WAL concurrency test.
- **Exit:** live `--report-only --dry-run` scan stores all pool candidates + events in journal.db; zero new pages; suite green.

### Phase 2 - Multi-lens discovery + scorecard wiring + Discovery API/UI (2-3 days)
- New `tl_tools/core/lenses.py`: `LENS_ORDER`, `build_pool_context(rows, state_like)`, `prefilter_priority(rows)`, `evaluate_hard_gates(...)`, `evaluate_lens_scores(...)`, `discover_candidates(...)`, `pick_snapshot_slate(...)`; exact L0/L1 definitions in Section 3; returns gates/lenses/union/blocked/stats/errors; union sorted by `(lens count, max score, PEAD, rank)`.
- `graph.py` `researcher_node`: priority prefetch <=25 rows; keep `_filter_investable_candidates` untouched; compute pool context via existing matchers (`match_industry_entry`, `match_insider_stock`, `match_events_for_stock`, `match_broker_actions`, `match_discover_alerts`); run scorecard/discovery; `pick_snapshot_slate` with existing freshness/active/reversal/backfill tiers + lens diversity; Pass-2 merge per ticker; wrap in try/except fallback; logs `[discovery] Lenses=... gates=... union=...`; return compact `prefilter_tech`/`discovery_pool`/`evidence_scorecard`.
- `analyst_node`: build canonical evidence from finalist bundles, recompute scorecard with full sections/flags/context; attach `lenses`/`scorecard_axes`/`evidence_confidence` to bundles and evaluations; `build_signal_card` optional scorecard/lenses adds one `AXES: Q.. V.. ... | LENSES: ...` line after `STOCK_ID`/before `BULL:` (preserve existing card ordering/tests; omit when absent; ~25 tokens).
- `critic_node`: add compact `lenses`/`scorecard_axes`/`axis_conflicts` to `f_bundle`; do not change verifier/actions/retry thresholds in this phase.
- Report: conditional `## Discovery Lenses (Layered Gates)` (universe/eligible/excluded/union + lens counts/top3) and `## Multi-Axis Scorecard (Sector-Relative, Diagnostic)` (<=10 rows axes/confidence/coverage/lenses); per-eval lens/axes lines only when populated.
- API: `GET /api/discovery?scan_id=&lens=&eligible_only=&limit=` (flat JSON + `errors: []`; empty DB -> 200 honest empty; unknown lens -> 400); additive keys in `/api/journal` (`discovery` summary), `/api/stocks/{ticker}` (`evidence_history`), `/api/atlas` (`evidence_summary`); existing endpoints unchanged.
- UI: new **Discovery Desk** tab (nav + view in `ui/index.html`, `VIEW_META`/`switchView`/`renderDiscoveryView` in `ui/app.js`); stat chips (universe/eligible/union/lens counts), lens filter chips, candidate table with lens badges/gate reasons/confidence/coverage/axes; text-only helpers, no `innerHTML`; bump cache version. Workflow funnel: Discovery -> Dossier/Thesis -> Bench/Portfolio.
- Tests: `tests/test_lenses.py` (hard gates preserve excluded; each lens positive/negative/blocker; negative PE/value-trap; chase risk; missing vs zero; 50-row union >=30; deterministic; prefilter priority; slate diversity/backfill), `tests/test_phase_a_discovery_graph.py` (state keys, report sections conditional, signal-card ordering, persistence idempotent/isolated, discovery failure fallback), `tests/test_ui_discovery.py` (empty 200, seeded filters, unknown lens 400, UI static guards).
- **Exit:** union pool 30-80 from raw rows; >=3 lenses on mixed fixture; hard gates block with reasons; `/api/discovery` 200 live smoke; existing tests + new green.

### Phase 3 - Thesis Engine + probabilistic EV + EV-shadow sizing (2-3 days)
- New `tl_tools/core/thesis.py`: trimmed schema from Section 4.1; `ThesisStore` (`create_thesis` idempotent by `thesis_hash`, version bump on structural change, `get_active_thesis`, `list_theses`, `update_thesis`, `set_status` with legal transitions + `thesis_status_history`, JSON columns validated by Pydantic for scenarios/kpis/catalysts/invalidation/exit_rules); pure functions `normalize_scenario_probabilities` (clamp/renormalize; fallback 25/50/25 flag), `derive_scenario_anchors(ltp, invalidation, target, consensus, 52w, atr)`, `validate_scenario_structure` (bear<=ltp<=bull, base inside, target sanity; repair from anchors or None+issue), `build_deterministic_thesis` fallback, `compute_thesis_hash`, `verify_thesis_draft` (public wrappers in `verifier.py` for collect numbers/extract claims/matches/source tags) -> `VERIFIED|FLAGGED|FALLBACK` (`FLAGGED` cannot auto-exceed WATCH).
- New `tl_tools/core/expectancy.py`: `compute_scenario_ev` (probabilities normalized; target sanity; returns EV %, expected excess vs labeled hurdle [benchmark/portfolio expected return else RF-prorated], downside/upside, EV per unit risk, confidence with explicit components coverage x verification x freshness x calibration x dispersion; `INCOMPLETE/None` when <2 targets); `fractional_kelly_fraction(scenarios, ltp, *, fraction=0.25, max_lookup=0.5)` deterministic grid maximizing sum p*log(1+f*r) with **1.25x gap-through-stop multiplier applied to Bear drawdown** (tight stops must not inflate allowed size), long-only/no leverage, returns full/fractional Kelly, cap weight, `NO_POSITIVE_EDGE/INCOMPLETE`; `compute_liquidity_cap_pct` using `costs.max_position_value_inr`; `build_thesis_ev` bundle.
- LLM contract (bounded): `ThesisDraft` Pydantic schema; static prefix + golden example + untrusted evidence packet; LLM targets restricted to deterministic anchors; probabilities normalized in Python; numeric/source verification; ticker allowlist; SKIP LLM when active verified thesis only has price changes; batch <=3, daily cap 40, timeout, no SDK retries, ledger; deterministic fallback always.
- Action policy: `decision_policy="legacy"` default; `thesis_v1` behind flag requires EV > hurdle, min coverage/confidence, R:R >=1.5, no hard gates; legacy `conviction_score` actions preserved and shadow `thesis_v1` fields logged for later validation.
- Sizing: extend `rules.compute_deterministic_position_plan(..., thesis_ev=None, sizing_policy=None)` backwards-compatible (byte-identical numeric output when `thesis_ev=None`). When `enable_ev_sizing` (default false): EV <=0 -> NONE; EV/risk tiers cap HALF/STARTER; confidence scales size; Kelly cap (with gap-stop multiplier); liquidity/ADV cap; existing cluster/gross/heat/sector/cash/single-weight/kill-switch run last; output `sizing_model`, `ev_*`, `kelly_cap_weight_pct`, `liquidity_cap_pct`, `binding_constraint`, `ev_reasons`. EV only blocks/lowers size, never upgrades action. `verifier.py` passes `thesis_ev` when present; `portfolio.py` context adds `total_capital_inr`; optional config keys `benchmark_expected_return_pct`, `thesis_kelly_fraction`, `min_ev_per_unit_risk`, `enable_ev_sizing` (clamped/defaults).
- Tests: `tests/test_thesis_engine.py`, `tests/test_thesis_ev_sizing.py` - schema idempotency/hash/versioning/transitions, probability/ordering/anchor repair, ungrounded number/fake tag rejection, deterministic fallback, EV/Kelly gap-stop multiplier/edge cases, liquidity cap, legacy sizing identity, EV-only-lowers/block, persistence.
- **Exit:** theses with scenarios/EV persisted in paper mode; EV shadow-reported; flags default off; full suite green.

### Phase 4 - Thesis Tracker + Sell State Machine (2-3 days)
- Extend `bench_tracker.py` additively (Section 4.1 columns/table); `thesis_status` orthogonal to `bench_state`; legal transitions `ON_TRACK -> WATCH|TRIM|EXIT|THESIS_BROKEN|TIME_STOP|ROTATE -> ARCHIVED`; 2-bar hysteresis/cooldown like existing bench logic except HARD rules immediate; precommitted rules immutable unless user edits with note.
- **Corporate-action guard:** in `evaluate_thesis_state`, call `nse_corporate_actions`/corp-action state for tracked ticker: if ex-date action or unadjusted discontinuity on evaluation date, downgrade price-based HARD EXIT/stop rules to `WATCH` with `CORP_ACTION_ADJUST_NEEDED` until prices/fills adjusted; exclude corporate-action jump days from P&L/outcome return math (prevents false HARD exit/P&L corruption on bonus/split/demerger).
- New `tl_tools/core/flows.py`: `flow_state_from_history(pit_store, ticker, as_of, lookback_days=30)` from PIT deltas (FII/DII/MF/promoter/pledge/delivery/insider/consensus) -> `ACCUMULATION|NEUTRAL|DISTRIBUTION|UNKNOWN` (never guess on missing data); market flow state helper; brief for prompt/report.
- `evaluate_thesis_state(thesis, position, evidence, events, market_ctx, now_ist)` returns status/pending/streak/suggested actions (`TRIM/EXIT/ROTATE/REVIEW` with tranche %, rule_key, priority, detail), rule hits/flags/KPI updates/invalidation hits/data_status. Deterministic rules:
  - Precommitted exit rules from `compute_partial_exit_plan` (TP1/TP2 trims, stop to BE, runner trail), invalidation cross (EXIT 100% HARD), horizon rules (`trail_dd`, DMA break, `time_stop`, stale fundamentals), scenario target reached (TRIM/trail), extension/profit review (advisory).
  - Verified events: hard contradiction (guidance cut/CFO/auditor/regulatory/pledge/insider sell/credit downgrade) -> THESIS_BROKEN; KPI miss HARD/SOFT; KPI met/catalyst clears WATCH; `SELL_THE_NEWS_RISK`/`ALREADY_PRICED_IN` + target reached -> TRIM suggestion; unverified/low-reliability -> WATCH only.
  - Flow: DISTRIBUTION + below 50DMA -> WATCH; with profit review -> TRIM suggestion; ACCUMULATION supports ON_TRACK only, never adds size.
  - Regime: BEAR_DEFENSIVE + VIX>=22 / RISK_OFF -> WATCH not auto EXIT; ROTATE only with precommitted rule or stronger bench candidate + sector headwind/crowding (HITL suggestion).
  - Time stop: elapsed >= horizon and progress below threshold or EV decayed below hurdle -> TIME_STOP.
- Fills/P&L: `record_fill` (weighted avg cost, fees via `costs.py`, realized/unrealized, benchmark alpha, idempotent dedupe); `apply_user_action` extends buy/sell and adds `trim` (pct/qty+price, logs SELL fill/rule key, keeps HOLDING with remaining), `ack_thesis`/`override_thesis` (logged; overrides tracked in calibration), stop rules created on entry when missing. No auto trade/trim; `confirm=true` + HITL only.
- `run_check` integration: optional providers `thesis_evaluator`, `events_provider`, `flow_provider`, `sector_rotation/market_pulse`; defaults read local DB only (no network/LLM in EOD check); updates thesis status/history/events/flags/P&L; appends `THESIS_<STATUS>` events with cooldown dedupe (`rule_key`/`detail_key`, HARD bypass once); return payload includes suggestions; existing auth/sync paths unchanged.
- API/UI: `GET /api/theses` (status/EV/confidence/next catalyst/suggestions/errors), `GET /api/theses/{thesis_id}` (scenarios/KPIs/invalidation/exit rules/events/status history/position P&L), `POST /api/theses/{thesis_id}/action` (`ack|override_status|note|create_from_eval`, confirm=true), extend `POST /api/bench/{ticker}/action` with trim/ack/override, `GET /api/bench` additive fields; UI Bench/Dossier/Theses cards with status pill, scenario table, KPI checklist, event timeline, suggested actions + confirm flows (no innerHTML, no silent defaults).
- Tests: `tests/test_thesis_state_machine.py`, `tests/test_bench_thesis.py` (schema migration on old DB, transitions/hysteresis/HARD immediate, corp-action guard downgrades HARD to WATCH, rule families, flow states, fills/P&L/idempotency/trim bounds, run_check injected providers/no network, API confirm/loopback/errors, back-compat bench tests).
- **Exit:** seeded holding with verified KPI break/stop breach emits EXIT/TRIM recommendation with evidence; corp action never causes false HARD exit; user approval logs decision; existing APIs/tests unchanged.

### Phase 5 - Residual LLM event extraction & event enrichment (1 day; optional after deterministic baseline)
- Unified `events` table already exists from Phase 1; Phase 5 only adds `extract_events_llm` for unstructured residual snippets (<=1,200 chars PDF/concall/alert) linked to active/user-requested theses:
  - `EventExtraction` JSON (ticker, event_type, polarity, severity, <=3 facts with exact quote substring + numeric value, <=2 kpi_hints, headline <=20 words); deterministic post-validation: ticker allowlist, quote normalized substring, numeric appears in quote, type/polarity allowlists, caps, materiality recomputed in Python; ungrounded -> `verified=0` context-only; batched <=5, daily cap 30, static prefix, usage ledger; regex/parser-first threshold >=90% so LLM residual only.
- Wire `GET /api/events?ticker=&since=` read-only, thesis detail linked events; no new host/network.
- Tests: LLM validator quote grounding/drop ungrounded/caps/wrong ticker, verified-only mapping, token cap; no duplicate table/writes.
- **Status (Dec 29, 2026):** Implemented in `tl_tools/core/event_extraction.py` + additive `events.py` helpers (`has_content_hash`, `list_events_for_thesis`, richer near-dup replacement), flag-gated graph hook (`EVENT_EXTRACTION_ENABLED=False` by default), read-only `GET /api/events`, thesis detail linked events/context-only flags, and read-only Event Timeline UI. Tests: `tests/test_event_extraction.py`, `tests/test_events_api.py`. Offline baseline: **`633 passed, 2 warnings`** (workspace + clean clone).

### Phase 6 - Portfolio, tracking & attribution upgrades (2-3 days)
- `portfolio.py`: optional holdings fields `entry_date`, `stop_price`, `thesis_id`, `correlation_group`; portfolio-level thesis status/P&L attribution/expected return/heat; existing caps/kill-switch unchanged.
- Extend bench/Dossier UI with paper portfolio equity, per-thesis return vs NIFTY 500 proxy, realized/unrealized, trim/exit actions; reuse validation metrics.
- **Status (Dec 29, 2026):** Implemented `tl_tools/core/portfolio_analytics.py` (pure deterministic paper-book/fills replay, per-thesis attribution & scenario EV, weighted expected return without horizon mixing, advisory scenario heat, exposure groups/cap breaches/kill-switch reuse, validation trade stats), optional portfolio v2 fields (`entry_date`, `stop_price`, `thesis_id`, `correlation_group`) with validation/atomic save/narrow patch, cache-only NIFTY 500 proxy reader, read-only `bench_tracker.read_bench_book`, additive `/api/bench` + `/api/stocks/{ticker}` analytics, `GET /api/portfolio/analytics`, confirm-gated `POST /api/portfolio` (corrupt 409 / `replace_corrupt`, unknown-key preservation) + `POST /api/portfolio/holdings/{ticker}`, read-only Evidence/Journal/Dossier cache paths, and Bench/Dossier/Portfolio UI cards. Tests: `tests/test_portfolio_analytics.py`, `tests/test_portfolio_api.py`. Offline baseline: **`633 passed, 2 warnings`** (workspace + clean clone).

### Phase 7 - Calibration: fast discovery loop + slow thesis loop
- **Fast loop (L1/L2 discovery; 30-day feedback):** `candidate_outcomes` computed for the full 30-80 union pool from `candidate_evidence` + Upstox candles (30d forward returns, excess vs NIFTY 500 proxy, MAE/MFE, lens membership/axis snapshots at call time). Track rank IC/Spearman of each axis and lens hit/expectancy across hundreds of pool observations within 1-2 months; validates lenses/scorecard axes before waiting for long theses. Extend `/api/validation` with lens/axis IC breakdown.
- **Slow loop (theses):** `tl_tools/core/thesis_calibration.py` + `thesis_review.py` (CLI/scheduled; reuses journal_review helpers/`validation.compute_mae_mfe`, NIFTY 500 proxy): matured thesis outcomes at 30/90/180/365d, realized scenario by first-touch anchors, KPI hit %, invalidation hit, benchmark excess, MAE/MFE; scenario Brier/log-loss/ECE/reliability vs base rate (`INSUFFICIENT` until >=30 matured); EV decile/rank IC; rule attribution (trigger frequency/forward excess/false-positive recovery/suggestion-vs-executed/user override outcome); event reliability by source/type/polarity.
- `calibration.json` (`PRIOR_ONLY|CALIBRATED`), `adjust_probabilities` Bayesian shrink only when calibrated; `compute_thesis_paper_gate` stays `PAPER_ONLY` until `PROMOTABLE` (30 matured minimum, 100 full target, Brier beats base, positive EV rank IC, net expectancy >0 after `costs.py`, ECE <=0.1); `enable_ev_sizing`/`thesis_v1` only enabled by explicit human config after `PROMOTABLE`; proposals (`calibration_proposals.json`/Scout lifecycle) never auto-applied.
- `walkforward.py` adds optional `run_thesis_walk_forward` using EV/Kelly weights + existing rejection gates (ex-top5, liquidity, survivorship, lagged benchmark) + threshold grid saved as proposals; `attribution.py`/`validation.py` additive payloads; `platform_scout.py` writes proposals.
- Docs: `ARCHITECTURE.md`, `DATA_MODEL.md`, `SCORING_FRAMEWORK.md`, `USER_GUIDE.md`, `TESTING_STRATEGY.md`, `AGENTS.md`.
- **Status (Dec 29, 2026):** Implemented `tl_tools/core/pool_calibration.py` (`candidate_outcomes`, frozen lens/axis snapshots, Spearman axis IC/cross-section IC, lens hit/expectancy/lift), `tl_tools/core/thesis_calibration.py` (30/90/180/365d outcomes, conservative first-touch scenario, Brier/log-loss/ECE vs base, EV quantile/rank IC, net expectancy after `costs.py`, rule/event attribution, `calibration.json`, Bayesian shrink, paper gate), `thesis_review.py` CLI + report, additive `validation.py` stats/pool payload, read-only Evidence pool iterator/outcome columns in `thesis.py`, `walkforward.py` optional thesis grid, `attribution.py` additive thesis/rule summaries, `platform_scout.py` review-only proposals, `GET /api/calibration`, `GET /api/calibration/proposals`, confirm-gated `POST /api/calibration/refresh`, thesis detail `outcomes`, and Journal & Edge fast/slow calibration cards. All new flags default OFF. Tests: `tests/test_calibration_stats.py`, `tests/test_pool_calibration.py`, `tests/test_thesis_calibration.py`, `tests/test_calibration_api_ui.py`. **Post-review hardening:** realistic ₹1,00,000-notional costs; distinct-thesis-with-probs scenario sample gate; primary-horizon dedupe for EV IC/net/gate; candle clamp `<= as_of` + 7-day `close_on_or_after` gap guard; never downgrade existing OK outcomes; API refresh local-only by default with explicit strict-bool `allow_network` opt-in and capped/cached fetch; direction-aware first-touch base target; date-bounded non-price invalidation; newest-200 walkforward signals, consistent long anchors and ev_tier LOW exclusion; prior-window executions rejected/fills wired; valid bounded JSON; read-only GET/temporary-table byte invariance tests. Offline baseline: **`657 passed, 2 warnings`** (workspace + clean clone).

### Phase 8 - Signal-leak hardening & automated outcome maturation
- Fix verifier grounding of legitimate macro/market citations by attaching compact numeric-only `market_context` (no timestamps/free text/headlines/URLs) to each bundle and making numeric grounding source-tag scoped (market numbers only ground lines citing a market source tag); add derived `lenses`/`scorecard`/`axes` sources only when discovery ran.
- Report LLM provider errors in aggregate usage and mark deterministic fallback evaluations; watch-only/`NONE`-size picks show `NO ACTIVE ORDER` instead of a misleading LIMIT price.
- Add offline-first `run_maturation.py`/`run_maturation.ps1` + `tl_tools/core/maturation.py` (thesis/pool maturation + cached/memoized/budgeted journal review, strict `as_of`, atomic `data/maturation_status.json`, nonzero error exit) and allowlisted Windows task `TrendlyneOutcomeMaturation` (Mon-Fri 16:15).
- **Status (Dec 29, 2026):** Implemented + tested (`tests/test_phase8_signal_leaks_maturation.py`); independent review findings addressed (source-scoped grounding, bounded journal fetch/entry caps, `as_of` PIT alignment, scheduler allowlist/script flag parity). Live verification on 2026-12-29: full dry-run report rendered valuation/forensics + `NO ACTIVE ORDER`, 0 stream errors; `TrendlyneOutcomeMaturation` registered and visible in `/api/scheduler`; `run_maturation.py --offline` exited `0` and wrote `maturation_status.json`.

### Phase 9 - Deterministic valuation & forensics core
- New `tl_tools/core/forensics` logic inside `tl_tools/core/valuation.py`: Piotroski, leverage/BFSI exemption, pledge, Sloan, Altman, profit/revenue divergence, deceleration, ROE reversion, explicit missing/coverage.
- New two-stage earnings-multiple scenario valuation (bear/base/bull, expected upside, reverse-implied growth, peer-relative PE/ROE/ROCE/growth spreads, provenance/warnings, non-finite/bounds guards) + pure FCFF DCF helper; no LLM arithmetic.
- Enrich financials parser to keep absolute annual/quarterly Revenue/PAT Rs Cr levels (negative/parenthesized losses) and backfill legacy cached highlights; wire valuation/forensics into Signal Cards (method/missing/caveat), critic bundle, verifier critical forensic cap with precedence, report, `single_stock_research.py` parity, and additive `journal_entries.valuation_json/forensics_json`.
- **Status (Dec 29, 2026):** Implemented + tested (`tests/test_valuation_forensics.py`, `tests/test_single_stock_research.py`); independent review findings addressed (BFSI classification, LTP/PE-only EPS anchor, finite/strict-JSON guards, cap precedence, single-stock parity). Post-Phase-9 upgrades (`17f755b` → `89dc1cd`): STCG backtest fix, Tool Lifecycle Manager, `1,200`-char PDF preservation, `group_insider` dedupe + `₹1 Cr` filter, un-anchored Analyst (`analysis_memo`) + cross-provider Groq Pre-Mortem Critic, expectations-first anchors, horizon-matched stops, Two-Score separation, Multibagger Seeds, tax-aware sleeve hurdles, 14d hard-block cooldowns, and López de Prado `DSR`/`Purged CV`/`CSCV PBO`. Current baseline: **`721 passed, 2 warnings`** (offline `pytest`).

---

## 6. Cross-cutting rules

- **LLM budget/contract:** keep 3-4 calls/scan; at most 1 bounded thesis-synthesis batch (top finalists, static prefix + Pydantic schema + verifier) and residual event extraction only; timeout 30s, SDK retries off, explicit daily caps and usage ledger; no raw HTML/screenshots; untrusted text wrapped.
- **No extra Trendlyne pages:** discovery uses already-exported CSV rows + cached alpha feeds + selected finalist sections inside 18-page budget; deep dives by lens diversity/freshness.
- **Security/HITL:** all mutations/status-changing POSTs require `confirm=true` + loopback guard; paper mode (`dry_run=True`) unchanged until 30-100 matured; secrets/env scrubbed in tests; no new network host unverified.
- **SQLite concurrency:** `open_db` WAL + busy_timeout verified on every connection (existing 15s timeout; reviewer asked >=5000ms); add read-during-write concurrency test.
- **Error honesty:** new APIs return `errors: []`; corrupt DB/JSON/missing source logs explicit gap; never fabricated scores/evidence.
- **Migrations:** additive `ALTER TABLE`/`CREATE TABLE IF NOT EXISTS` via `open_db`; idempotent scans; `conftest.py` redirects all defaults to temp paths.
- **No new deps:** standard library + existing packages.

---

## 7. Test & verification gates (every phase)

1. TDD: tests first, offline fixtures only; no live network in pytest (`conftest` credential scrub).
2. `python -m pytest -q` (current baseline **721 passed, 2 warnings**; update docs count after each phase).
3. Clean working-copy test via `$env:TEMP\opencode\clean_copy.py` + pytest.
4. `node --check ui/app.js`, `git diff --check`, secret-pattern scan.
5. Live read-only smoke: `/api/health`, `/api/curiosity` (0 errors, 19 staged `ast_ok`, 5 approved plugins ok), `/api/discovery`, `/api/calibration`, `/api/scheduler`, `/api/stocks/{ticker}`, new endpoints 200; confirm guards 400 without `confirm=true`; paper gate remains `PAPER_ONLY`.
6. Maturation/valuation smoke: `python run_maturation.py --offline` exits `0` and writes atomic `data/maturation_status.json`; future/invalid `--as-of` exits `2`; live full dry-run report includes `- **Valuation**:`/`- **Forensics**:` lines and `NO ACTIVE ORDER`, with 0 SSE errors and no invalid source tags.
7. No watchlist/portfolio/token/scheduler mutations without explicit approval; commit logically per phase; clean worktree/data artifacts. Scheduler registration is allowed only through allowlisted tasks/scripts with explicit user opt-in.

---

## 8. Sequence, estimates & decisions

| Phase | Deliverable | Estimate | Exit gate |
|---|---|---|---|
| 0 | Rename/fix `evidence_scorecard.py` + tests | 0.5-1d | unit tests green |
| 1 | Evidence Lake + raw rows + unified events table + deterministic adapters | 1.5-2.5d | live scan stores all candidates/events; suite green |
| 2 | Multi-lens discovery + scorecard wiring + Discovery tab/API | 2-3d | union pool 30-80; `/api/discovery` 200; suite green |
| 3 | Thesis Engine + EV/Kelly shadow sizing | 2-3d | theses persisted; EV shadow only; paper mode |
| 4 | Tracker + Sell State Machine + corp-action guard | 2-3d | trim/exit recommendations on seeded holdings; HITL only |
| 5 | Residual LLM event extraction/enrichment | 1d | quoted/grounded/capped events; no extra table |
| 6 | Portfolio/attribution upgrades | 2-3d | thesis-linked paper P&L vs NIFTY 500 |
| 7 | Fast pool calibration + slow thesis calibration | ongoing | 30d pool IC early; 30-100 matured for Brier/gate |
| 8 | Signal-leak hardening + automated maturation/scheduler | 1-2d | `maturation_status.json` atomic; source-scoped grounding; scheduler allowlisted |
| 9 | Deterministic valuation + forensics core | 1-2d | explicit `INSUFFICIENT`/warnings; critical-forensic cap; single-stock parity |

**Decisions resolved:**
- **Storage:** all new tables in **`data/journal.db`** (`evidence_runs`, `candidate_evidence`, unified `events`, `event_thesis_links`, trimmed thesis tables, `position_fills`, `candidate_outcomes`); `data/pit_snapshots.db` untouched for feature deltas. WAL/busy_timeout verified.
- **Naming:** rename `scorecard.py` -> `evidence_scorecard.py`; never create duplicate `evidence_items` table (single unified `events`).
- **UI:** add **Discovery Desk** tab + enrich Dossier/Bench/Journal; funnel Discovery -> Dossier/Thesis -> Bench/Portfolio.
- **Action policy:** `decision_policy="legacy"` default; shadow-log `thesis_v1` + EV fields with `enable_ev_sizing=false` until `PROMOTABLE` (30-100 matured + calibration criteria); human config flip only.
- **`prefilter_tech`:** compact <=25-ticker tech map kept in state for pool-wide scorecard/lens recompute; full detail in `candidate_evidence`.
- **`scan_quality`:** no new columns Phase A (evidence_runs covers lens/gate counts).

**First slice:** Phase 0 + Phase 1 (rename/fix scorecard + tests; preserve raw screener rows; create unified evidence/event tables + deterministic adapters + persistence hook + concurrency test) - low risk, zero new pages, no live mutations, immediately unlocks pool-wide evidence and fast 30-day feedback.
