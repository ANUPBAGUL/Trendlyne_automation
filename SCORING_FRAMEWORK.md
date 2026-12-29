# Screening & Conviction Scoring Framework

> **Current baseline (2026-12-30)**: **`725 passed, 2 warnings`** offline `pytest` (commit `6c74898`). Phase 8 grounding guards, Phase 9 valuation/forensics, Two-Score separation, Multibagger Seeds, tax-aware sleeve hurdles, horizon-matched stops, expectations-first anchors, cross-provider Pre-Mortem Critic, and López de Prado validation math (`DSR`, `Purged/Embargoed CV`, `CSCV PBO`) are implemented; paper-mode flags stay OFF/legacy until forward outcomes mature.

## Two-Score Separation, Multibagger Seeds & Sleeve Hurdles (2026-12-30)

- **`compute_business_score(bundle)` (`0–100`, `scoring.py`)**: Purely fundamental — Durability, ROE/ROCE, YoY growth, valuation vs. own/model value, and forensics (*zero* RSI/MACD/DMA/RS/macro inputs). Critical forensic/governance/surveillance flags apply a `-25` penalty and set `ownable=False`.
- **`compute_timing_score(bundle, regime=...)` (`0–100`, `scoring.py`)**: Purely tactical — 50/200-DMA trend, Momentum Score, RS vs. Nifty 1M, RSI sweet spot, volume ratio, `news_reaction`, and macro regime (*zero* ROE/ROCE/PE inputs). Labels: `READY`, `WAIT`, `EXTENDED`, `BROKEN`.
- **Two-Score Action Matrix (`classify_two_score_bucket`)**: `BLOCKED` | `ACT_NOW` | `CORE_WATCH` | `TACTICAL_SWING_ONLY` | `PASS`. Grade-A ownable compounders on pullbacks stay **`CORE_WATCH` → `TRACK_WAIT_FOR_ENTRY`** instead of getting `SKIP`ped.
- **Multibagger Seed Diagnostic (`assess_multibagger_profile`)**: Checks `₹500–20,000 Cr` market-cap runway, `ROCE/ROE >= 18%`, `Rev YoY >= 15%`, `PAT YoY >= 20%`, `D/E <= 0.5`, `Pledge <= 1%`, reasonable multiple (`PE <= 45` or `UNDERVALUED`), and `ADV >= ₹2 Cr/day`. Hard-disqualifies mega-caps, illiquid, surveillance, and critical forensic flags (`FORENSIC_ACCRUAL_RISK`) and carries an explicit base-rate warning.
- **Expectations-First Valuation & Target Priority**:
  - `thesis.py::derive_scenario_anchors()` defaults to `use_consensus_as_base=False` — sell-side consensus is stored strictly as `consensus_reference`.
  - `scoring.py::_derive_target()` ranks `valuation_base` (earnings-power model when `status="OK"`) → `high_52w` → `swing_high_20d`; `consensus_target` is exposed strictly as `consensus_reference` / `consensus_gap_pct`.
- **Horizon-Matched Stop Floors (`_volatility_floor_stop`)**: `swing` uses `max(1.5×ATR14%, 3.0%)`; `long_term` uses `min(25.0%, max(2.5×ATR14%, 8.0%))`.
- **Tax-Aware Sleeve Rules (`config.SLEEVE_RULES` / `evaluate_sleeve_hurdle`)**:
  - `event_1d`: `diagnostic_only=True` (Event & Risk Desk only — no buy calls).
  - `swing_1w`: `ADV >= ₹10 Cr/d`, `RISK_ON` only, `R:R >= 2.5` (STCG/churn hurdle).
  - `positional_1m`: `ADV >= ₹5 Cr/d`, `RISK_ON`/`NEUTRAL`, `R:R >= 2.0`.
  - `long_term` (default in `auto`): `ADV >= ₹2 Cr/d`, `R:R >= 1.5`, LTCG-advantaged.
  - `multibagger`: `ADV >= ₹2 Cr/d`, `R:R >= 2.0`, 12–36M+ compounding.
- **Institutional Validation Math (`tl_tools/core/validation.py`)**: Zero-dependency `deflated_sharpe_ratio()` (wired into `compute_validation_scorecard()`), `purged_embargoed_splits()`, and `probability_of_backtest_overfitting()` (CSCV).

The system splits evaluation into two clean layers:
1. **Deterministic `pandas` pre-filter** (`config.FILTERS` in `config.py`) — strips ~85% of rows using exact math **before** any LLM call.
2. **Qualitative Analyst scoring** (`graph.py`) — evaluates the top 3–5 deep-dived candidates on a `1–10` `conviction_score` scale using compact snapshots and numeric metrics.

---

## Phase 8 Signal-Leak & Grounding Guards (Deterministic, Zero-Token)

- **Source-tag scoped numeric grounding (`verifier.py`)**: Stock evidence (metrics, snapshot, sections, valuation/forensics) is always allowed. Market/macro context numbers ground **only** claim lines that cite a market source tag (`[global_macro]`, `[market_pulse]`, `[external_sentiment]`, `[participants_oi]`, `[equi_sector_breadth]`, `[industry_results]`, `[group_insider]`, `[market_events]`). Untagged or stock-tagged lines cannot borrow macro numbers (e.g., a timestamp cannot ground an RSI value).
- **Numeric-only market context (`graph._market_evidence_context`)**: Recursively strips free text, timestamps, dates, errors, headlines, URLs, and ticker lists, keeping finite numeric sections (`global_macro`, `india_vix`, `fii_dii_net_cr`, `breadth`, `sensex_breadth`, `nifty_trend`, `tickertape_mmi`, `cnn_fear_greed`, `participants_oi`, `equi_sector_breadth`, `industry_results`, `broad_indices`, `group_insider`) plus parsed percentage-only values from index/gift notes and regime numerics. Raw `global_macro` free text is never attached to verifier bundles.
- **Derived source tags**: `[lenses]`, `[scorecard]`, `[axes]` are accepted only when discovery ran (evaluation/discovery pool present); `[valuation]`/`[forensics]` only when their status is `OK` / `OK|PARTIAL`, and single-stock/LLM runs add them to executed sources only on success.
- **Report honesty**: Provider errors aggregate into `llm_usage.error_types` and the report LLM line; deterministic fallback evaluations are marked `llm_fallback=True` and called out in reports; watch-only/`NONE`-size picks render `NO ACTIVE ORDER` instead of a misleading LIMIT price.

## Phase 9 Valuation & Forensics Formulas (Deterministic, Zero-Token)

- **Inputs**: normalized Trendlyne/screener metrics (PE TTM, industry PE, ROE/ROCE vs industry, Piotroski, Debt/Equity, Prom Pledge, Sloan Ratio, Altman Z, PAT/Revenue annual & quarterly growth, Market Cap) + snapshot financials absolute levels (quarterly/annual Revenue & PAT Rs Cr, including negative/parenthesized losses) + shareholding/consensus; missing inputs are listed, never fabricated. BFSI companies (classification/sector/industry detection) skip corporate leverage red flags.
- **Forensics (`valuation.compute_forensics`)**:
  - Piotroski `<=4` warning; `>=7` positive.
  - Debt/Equity `>1.5` warning, `>3.0` critical (non-BFSI; unknown/UNKNOWN when BFSI).
  - Promoter pledge `>=10%` warning, `>=25%` critical.
  - Sloan ratio `>0.10` warning, `>0.20` critical (high accruals); `<=0.10` positive.
  - Altman Z `<1.8` warning, `<1.1` critical; `>=3` positive.
  - Negative annual/quarterly profit critical; revenue/profit divergence warning when revenue grows but PAT falls or lags by >25pp; earnings deceleration warning when quarter PAT growth is >15pp below annual; ROE `<70%` of industry warning; ROE>45% or ROCE>50% triggers `FORENSIC_HIGH_ROE_REVERSION` warning (cycle/leverage check).
  - Coverage = present core checks / 9; `OK` at >=6, `PARTIAL` at >=3, else `INSUFFICIENT`. Any `critical` forensic flag (or `has_critical=true` fail-closed) hard-caps verifier action to `VERIFY_GAP` (v3 labels) / `ALERT_ONLY` (legacy); stronger cap wins over `TRACK_WAIT_FOR_ENTRY` and is appended with codes (or `has_critical_true`).
- **Scenario valuation (`valuation.compute_valuation`)**: v1 two-stage earnings-power proxy (explicitly not a full FCFF DCF until cash-flow data exists). Current EPS anchor = LTP/PE (else PAT/market cap); annual PAT required only when `LTP/PE` is not usable. Base growth = weighted annual PAT (0.4), quarterly PAT (0.3), consensus PAT growth (0.3), floored at −15% and capped at `VALUATION_MAX_BASE_GROWTH_PCT` (default 30%); bear = 0.25×base (negative base: 1.25×base), bull = base + max(5pp, 0.25×|base|), clamped; exit PE base = min(current PE, industry PE) clamped 8–45 (`VALUATION_EXIT_PE_MIN/MAX`), bear 0.75×, bull 1.15×. Fair value per scenario = `EPS × (1+g)^horizon × exit_PE / (1+r)^horizon` (r=12% bounded 4–40, horizon=2 bounded 1–10, policy priors 25/50/25 normalized; expected value/upside/annualized derived). `reverse_implied_growth_pct = r − 100/PE` (extreme clamped with warning); `growth_gap_pp = base_growth − implied_growth`. Verdict: `UNDERVALUED` if expected upside >=20% and PE premium <=15%; `OVERVALUED` if expected upside <=−10% (or PE premium >=25% with negative upside); else `FAIRLY_VALUED`; `INSUFFICIENT` when EPS/PE/growth anchors are missing or negative earnings. Non-finite/overflow outputs clear scenarios, set `INSUFFICIENT`, and add a warning (`NON_FINITE_VALUATION_OUTPUT`), so strict JSON (`allow_nan=False`) never contains NaN/Inf.
- **Peer relative**: PE discount vs industry = `(1 − PE/industry_PE) × 100` (>=10% DISCOUNT, <=−10% PREMIUM); ROE/ROCE/PAT-growth spreads in pp; quality vs industry from average available spreads.
- **FCFF DCF helper**: pure `compute_fcff_dcf` two-stage FCFF (stage 1 growth, terminal growth, WACC > terminal growth, net debt; missing net debt warns and assumes 0; bounds/non-finite guards) returns enterprise/equity value and per-share, or explicit `INSUFFICIENT`; not auto-substituted until OCF/capex fields are reliably available.
- **Confidence/coverage**: coverage = present of 19 key inputs; HIGH confidence only when LTP, PE, industry PE, annual/quarterly PAT, annual/quarterly PAT growth, annual/quarterly revenue growth, market cap are present; warnings always note proxy method/FCF not verified/scenario priors uncalibrated (`METHOD_LIMITATION`, `EXIT_MULTIPLE_ANCHORED_TO_CURRENT_OR_INDUSTRY_PE`, `OCF_CAPEX_UNAVAILABLE`).
- **Integration**: Signal Cards include `VALUATION:`/`FORENSICS:` lines with method/missing/caveat; Critic receives compact valuation/forensics; reports and single-stock reports show `- **Valuation**:` / `- **Forensics**:`; `journal_entries` persists bounded strict-JSON `valuation_json`/`forensics_json`.

## Phase 7 Calibration Formulas (Deterministic, Zero-Token)

- **Fast loop (30d pool)**: `call_date=scan_date`; mature only when `as_of - call_date >= 30d`; entry = scan evidence LTP else first close on/after `call_date`; exit = first close on/after `call_date+30d`; both entry/exit/benchmark lookups are **clamped to candles dated `<= as_of`** and bounded to a **7-calendar-day max gap** (rejects stale/suspended far-future bars); benchmark = NIFTY 500 cached price-index proxy (`is_tri=false`, no dividend add-back point-to-point); excess = stock return - proxy return; MAE/MFE via `validation.compute_mae_mfe` on clamped candles. Frozen lenses/axes copied from `candidate_evidence` at call time. Unknown lens/axis labels are capped (25 lenses / 20 axes) with omitted counts; axis top/bottom spreads require n>=20.
- **Rank IC**: pure-Python Spearman with midrank ties over `(axis score, excess return)` (`LOW_SAMPLE`/<min_n, `NO_VARIANCE`, t-stat heuristic); report pooled IC + mean cross-section IC (per scan date) + `n_scans>=3` gate. Top-minus-bottom quartile spread and hit rates accompany each axis.
- **Lens expectancy**: per lens `hit_rate = 100*mean(excess>0)`, mean/median excess, wing/loss means, 5% trimmed mean, `hit_lift_pp` and `excess_lift_pp` vs all-observation base; overlapping lens membership explicitly not deduped; `OK` only at min_n and >=3 scans.
- **Slow loop outcomes**: horizons 30/90/180/365d anchored at thesis `run_date`; entry `entry_ltp` else close on/after anchor (clamped `<= as_of`, 7-day gap guard); benchmark proxy excess; first-touch scenario scans bars strictly after entry: **touch is direction-aware relative to entry reference** (target below entry touched by `low <= target`, target above by `high >= target`), bear-before-bull and **bear wins same-bar ambiguity**, then base, else `none` (0 hit). KPI hit % = MET/(MET+MISSED). Price invalidations scan intrabar levels; non-price invalidation only from explicit broken/exit status history **strictly inside the horizon** (not `user_override`).
- **Probability calibration**: Brier = mean((p-y)^2); baseline Brier = p_base(1-p_base); log-loss with 1e-6 clamp; ECE/MCE over `(0,.2],(.2,.4],...` bins with first bin including 0; pairs are theses × declared standard scenarios at the primary horizon (never mix horizons); sample gate counts **distinct theses with declared probabilities and classifiable realization** (unanchored rows excluded; explicit censored `none` scored as no scenario realized and counted separately); `INSUFFICIENT` until >=30 such matured theses.
- **EV quantile IC**: latest `journal_entries` EV (`ev_excess_pct` primary, `ev_per_unit_risk`, `conviction_score`) vs matured `excess_ret_pct` at the **primary horizon only, one row per distinct thesis**; Spearman min_n=30; quantile buckets (quintiles <100, deciles >=100) with top-minus-bottom spread and monotonicity flag.
- **Net expectancy after costs**: per distinct matured primary-horizon thesis `stock_ret_pct - costs.round_trip_cost_pct(entry_px, exit_px, qty, exchange)` with `qty = CALIBRATION_COST_NOTIONAL_INR / entry_px` (default ₹1,00,000 notional, so fixed DP/GST charges do not distort low-priced shares); statutory+DP deducted, slippage excluded from primary and reported separately as conservative; `status=OK` only at `>=30` rows and no cost errors.
- **Horizon dedupe**: EV IC, net expectancy, scenario calibration and paper-gate maturity all use the primary horizon (default 30d) and distinct theses; 90/180/365d outcomes never inflate 30d sample counts.
- **Rule attribution**: trigger counts by `rule_key`, forward +30d excess state using injected candles, protective-rule false-positive recovery (`forward excess > 0`), suggestion-vs-execution matching within 7 days, override forward outcomes; `INSUFFICIENT` under `min_n`.
- **Event reliability**: groups by `(source,event_type,polarity)` min 3 events, forward excess after event date; direction consistency = positive: excess>0; negative: excess<0; neutral/mixed: `|excess| <= 2%`; group `OK` only with `forward_n >= 10`.
- **Probability shrink (`adjust_probabilities`, library-only, flag default OFF, not wired to live prompts)**: ONLY when `ENABLE_CALIBRATED_PROBABILITIES=True`, `calibration.status == CALIBRATED`, fresh (`stale=false`), generated_at present, horizon matches, and standard scenarios exist. Standard names only: `w = min(n,200)/(min(n,200)+20)`, target `w*empirical_pct + (1-w)*declared_pct`, projected onto sum=100 within `declared ± 0.25` (1–99% clamp) via bounded simplex projection after rounding; non-standard names/probabilities and targets untouched; `applied=true` only when probabilities actually changed; otherwise unchanged normalized probabilities with explicit reason (`DISABLED`/`PRIOR_ONLY`/`STALE`/`MISSING_GENERATED_AT`/`HORIZON_MISMATCH`/`NO_MATURED_DATA`/`NO_STANDARD_SCENARIOS`/`NO_CHANGE`).
- **Calibration status gate**: `CALIBRATED` only when `n_matured >= 30` (primary-horizon distinct theses with probabilities), Brier < baseline, Brier skill > 0, ECE <= 0.10, no calibration errors; otherwise `PRIOR_ONLY`. Missing/unsupported `schema_version` or missing/invalid `generated_at` on a `CALIBRATED` file fails safe to `PRIOR_ONLY`.
- **Thesis paper gate**: `PROMOTABLE` only when primary-horizon `matured >= 100` (minimum 30 implied) AND Brier beats base AND ECE <= 0.10 AND EV rank IC > 0 (`status OK`) AND net expectancy after costs > 0 with status OK, primary horizon, no calibration errors; 30–99 with all criteria pass = `PAPER_ONLY` + `promotion_candidate=true`. `CALIBRATED` probability status alone still emits `CALIBRATED_BUT_EV_OR_NET_NOT_CONFIRMED` warning when EV/net fail. Any `PAPER_ONLY` with flags prematurely enabled emits `CONFIG_PRECEDES_GATE` warning; flags are never auto-edited.
- **Thesis walk-forward (`walkforward.run_thesis_walk_forward`, library-only, optional)**: long-only signals require positive `entry_ltp`, base target > entry (else nearest target above entry), and stops only from `price_below` levels strictly below entry (nearest/highest stop); keeps the **newest 200** signals; `ev_kelly` weights by available Kelly cap, `ev_tier` excludes LOW-confidence signals (counted in `excluded_low_confidence`); zero-weight entries are skipped; existing rejection gates (ex-top-5%, liquidity, survivorship, lagged benchmark) remain required.

## Layer 1: Deterministic `pandas` Hard Filters (`config.FILTERS`)

Exact CSV column names are locked in after running **Sprint 1 (`sprint1.py`)**. Default filter knobs:

| Filter Key | Purpose | Example Default (tune in Sprint 1) |
| --- | --- | --- |
| `min_roe` | Minimum Return on Equity (%) | `15.0` |
| `max_pe` | Maximum P/E multiple | `45.0` |
| `min_dvm_durability` | Minimum Trendlyne Durability score | `55` |
| `min_volume_shock` | Optional volume expansion filter (momentum strategy) | `1.5` (nullable for non-momentum scans) |

**Sorting & Cap**: After filtering, sort candidates by primary quality/momentum columns and keep only the **top 8–10 rows** for LLM context (`filtered_candidates`). Deep Trendlyne page visits are capped at **3–5 stocks per run**.

---

## Layer 2: Analyst `conviction_score` (1–10) & Action Rule

| Score | Interpretation | Proposed Action |
| --- | --- | --- |
| **8–10** | Strong fundamentals + clean ownership + supportive technicals/catalyst | `ADD_TO_WATCHLIST` (requires `y` approval) |
| **7** | Solid opportunity meeting strategy bar with manageable risks | `ADD_TO_WATCHLIST` (requires `y` approval) |
| **5–6** | Watch / interesting but missing confirmation or valuation comfort | `ALERT_ONLY` (included in Markdown report) |
| **1–4** | Weak setup, value trap, pledge/governance flag, or stretched risk/reward | `SKIP` (logged in report only) |

---

## Self-Correcting 2-Pass Retry Rule (Opt-In)

- **Pass 1** uses the Commander/playbook chosen screener (default `"quality_growth"`).
- **Pass 2 is opt-in** (`allow_retry=True` / `--allow-retry` / Run Lab checkbox). It runs only when: `attempt == 1`, `llm_fallback_used` is `False`, market is not defensive (`RISK_OFF` / bear defensive), page budget leaves room (`page_loads_used + 3 <= max_page_loads`), Pass 1 has fewer than `min_opportunities_before_retry=2` stocks with `conviction_score >= min_conviction_for_action=7` and actionable label (`ADD_TO_WATCHLIST`/`PRIORITY_WATCHLIST`), and a distinct backup screener exists. Default: stop cleanly with `NO_ACTION` / wait for triggers.
- Pass 1 and Pass 2 evaluations are merged/deduplicated by ticker (keeping the higher score) before pausing at `interrupt_before=["executor"]`.

---

## v2/v3 Deterministic Pre-Compute & Honesty Gates (Implemented & Tested)

To minimize LLM tokens and prevent forced bullish picks:

| Deterministic Rule / Tool | Zero-Token Behavior |
| --- | --- |
| `compute_market_regime(pulse)` | Classifies today's market as `RISK_ON` / `NEUTRAL` / `RISK_OFF` from index move, breadth, VIX, FII/DII flows, and Upstox NIFTY 50/200 DMA trend |
| `rank_candidates(rows, preset)` | Weighted `pandas` multi-factor ranker (`quality`, `long_term`, `swing`, `value`, `momentum`) with YoY→QoQ fallback |
| `scan_diff(today, prev_run)` | Labels rows `NEW`, `SCORE_UP`, `DROPPED`, `UNCHANGED` via `data/cache.db` |
| `check_red_flags(bundle)` | YoY-first seasonality + BFSI-specific rules (`CFO/PAT` & `D/E` skipped for BFSI); flags `FALLING_KNIFE`, `EARNINGS_QUALITY_LOW`, `HIGH_DEBT`, `INSTITUTIONAL_EXIT`, `REVENUE_PROFIT_DIVERGENCE`, `BFSI_RICH_PB_VS_ROE` |
| `classify_quality_and_timing(bundle, flags)` | Splits quality grade (`A/B/C`) from entry timing (`READY`/`WAIT`/`FALLING_KNIFE`) and track (`long_term`/`swing`) |
| `verifier.py` (Hallucination Guard) | Zero-token **source-tag scoped** numeric grounding (`±1%` relative tol, `0.1` floor; numeric-only market context grounds only market-tagged lines), source verification (incl. `filings`, `upstox`, `red_flag`, derived `lenses`/`scorecard`/`axes`, `valuation`/`forensics` only when succeeded), per-line contradiction/semantic rules, critical-forensic caps with precedence, and hard deterministic action caps |
| `valuation.py` (Deterministic Valuation + Forensics) | Two-stage earnings-multiple scenario valuation + forensic flags + FCFF DCF helper; explicit `INSUFFICIENT`/missing/warnings; no LLM arithmetic |
| Conditional Cross-Model `critic` | Runs `gemini-3.1-flash-lite` red-team review ONLY on finalists with `conviction_score >= 7` (0 tokens when no finalists clear bar) |
| **5-State Action Taxonomy** | `PRIORITY_WATCHLIST`, `TRACK_WAIT_FOR_ENTRY` (`AI_Research_Radar`), `VERIFY_GAP`, `SKIP`, `NO_ACTION` (plus v1 compatibility) |

## 2026-12-25 Guardrails & Deterministic Sizing Additions

- **Expanded Red Flags (`tl_tools/core/rules.py`)**:
  - `ASM_GSM_SURVEILLANCE` (`warning` for Short Term ASM / Stage I; `critical` for GSM or Long Term Stage II–IV)
  - `BINARY_EVENT_NEAR` (`warning` when an official NSE binary event is `<= 7` days away)
  - `SECTOR_HEADWIND` (`warning` when stock sector/industry matches a bottom-3 lagging sector trading `< 50 DMA`)
  - `SECTOR_CROWDING` (`warning` when `>= 3` active bench positions share the same sector)
  - `LOW_LIQUIDITY` (`warning` if `avg_tv_cr_20d < 2.0 Cr/day`; `critical` if `< 0.5 Cr/day`)
  - `EXTREME_VOLATILITY` (`warning` if `atr_14_pct >= 5.0%` or `max_gap_down_20d_pct <= -8.0%`)
  - `CYCLICAL_PEAK_RISK` & `QTR_DECEL_WARNING` (`warning`)
- **Purely Deterministic Volatility/Drawdown Sizing (`compute_deterministic_position_plan`)**:
  - LLMs do **not** choose `size_tier`. Python computes `stop_distance_pct` (`invalidation_price` -> `swing_low_20d` -> `2x ATR-14`), applies an illustrative `0.75%` portfolio risk unit (capped at `10%` single-stock), multiplies by `RISK_OFF 0.5x` and warning multipliers (`0.75x` / `0.6x`), enforces hard tier caps (`NONE | STARTER | HALF | FULL`), and mathematically clamps `suggested_weight_pct` to tier ceilings (`NONE: 0.0%`, `STARTER: <= 2.9%`, `HALF: <= 6.4%`, `FULL: <= 10.0%`).
- **Additional Verifier Gates (`tl_tools/core/verifier.py`)**:
  - Rejects hallucinated non-Cr currency units (`₹T`/`₹B`/Trillion/Billion).
  - Enforces `invalidation_price < LTP` for actionable long setups **before** the hard action gate (downgrading invalid setups to `VERIFY_GAP` + `size_tier = "NONE"`).
- **Backtest Honesty Rule (`backtest_lab.py`)**:
  - `under_valued` `SMALLCAP 12M #600327` (`43.55%` net / `3.6%` DD) carries proven universe survivorship/lookahead bias; use `All NSE 12M #600194` (`28.14%` net / `64.9%` DD, further discounted to `~15–22%` expectations) as the honest reference hypothesis. Only 30/90/180/365-day forward outcomes validate true edge.

## 2026-12-27 Quant Scoring, Portfolio Caps & Discipline Gates (`08fac51` → `382687f`)

- **Zero-Token Quant Score (`tl_tools/core/scoring.py`)**:
  - Re-normalizes factor weights strictly over **present** real metrics (`quality`, `valuation`, `growth`, `trend`, `rs`); missing inputs lower `quant_coverage_pct` instead of being fabricated (`0%` → `VERIFY_GAP`).
  - Matches whitespace- and case-insensitive Trendlyne CSV column aliases (e.g., `'ROE Ann  %'`, `'ROCE Ann  %'`, `'Rev  Growth Ann  YoY %'`, `'PAT YoY Gr  FY%'`) and preserves `0.0`.
  - Applies objective red-flag and regime penalties and matches `verifier.py` action gates (`FALLING_KNIFE`/`ALREADY_PRICED_IN`/`SELL_THE_NEWS_RISK` → max `TRACK_WAIT_FOR_ENTRY`).
  - `apply_quant_layer()` repairs missing/contradictory LLM `invalidation_price`, `entry_zone`, and `trigger_rule` deterministically from real OHLCV/DMA/ATR data.
- **Portfolio-Aware Sizing Caps (`tl_tools/core/portfolio.py`, optional `data/portfolio.json`)**:
  - Real sector exposure `>= 85%` of `max_sector_weight_pct` triggers `SECTOR_CROWDING`.
  - Drawdown brakes (`>= 5%` → `HALF` / `0.75x`, `>= 10%` → `STARTER` / `0.5x`), hard blocks (`sector_cap_full`, `cash_floor_reached`, `max_positions_reached`, `already_at_max_weight`), and headroom clamps (`sector_room_pct`, `deployable_cash_pct`, existing single-stock weight). Inactive when `data/portfolio.json` is absent.
- **Research-Discipline Verifier Checks (`tl_tools/core/verifier.py`)**:
  - Flags unqualified `entry_zone >8%` above LTP as a contradiction and downgrades actionable picks.
  - Emits non-fatal `discipline_warnings` (`trigger_missing_volume_filter`, `trigger_already_extended`, `trigger_should_be_price`).
- **Plugin Consensus Honesty (`tl_tools/loader.py`)**:
  - Approved screener plugins declare `SIGNATURE_COLUMNS` and are skipped with `status="missing_columns"` when those columns are absent from the exported CSV.

## 2026-12-28 Regime Matrix, Discovery & Sizing Updates (`9a4e19e` → `683ebf3`)

- **5-Regime Playbook Matrix (`REGIME_PLAYBOOKS`, `get_regime_playbook`)**: Maps `(structural_trend, tape_1d)` into `BULL_EXPANSION`, `BULL_PULLBACK`, `EARLY_RECOVERY`, `SIDEWAYS_CHOP`, `BEAR_DEFENSIVE`, or `UNKNOWN` with explicit `allowed_screeners`, `preferred_screener`, and `block_breakouts`.
- **2-Session Regime Hysteresis (`apply_regime_hysteresis`)**: Requires 2 consecutive sessions to change `sub_regime` (same-session dedupe); instant crash override applies only on `BEAR_DEFENSIVE` with `india_vix >= 22.0`.
- **Sentiment Decoupled from Strategy Blocking**: `MMI >= 75` no longer subtracts `-0.75` from regime score or hard-blocks breakouts — instead `compute_deterministic_position_plan()` applies a **`0.75x` euphoria sizing multiplier**. (`RISK_OFF` and `CNN F&G < 25` still block breakouts defensively.)
- **Opt-In Pass 2 Retry**: `should_retry()` skips Pass 2 unless `allow_retry=True` (`--allow-retry` CLI / Run Lab checkbox), avoiding forced B-grade trades on thin setups.
- **Per-Screener `SCREENER_FILTERS` (`config.py`)**: Prevents global `PE<=35–45` / `Val>=50–55` caps from wiping out specialized screens (`self_pe_reset_compounders`: `Val>=20, PE<=90`; `momentum_breakout` & `rel_momentum_leaders`: `D>=45, Val>=20, PE<=100`; `rising_delivery` & `pre_results_growth`: `min_market_cap: 100.0` only).
- **100% `rank_candidates()` Alias Coverage (`tl_tools/core/rules.py`)**: Whitespace-/case-insensitive aliases resolve `ROE Ann  %`, `PAT YoY Gr  FY%`, `Rev  Growth Ann  YoY %`, etc., eliminating silent `Durability`-only collapse.
- **Opportunity Pool Selection & Freshness Rotation (`graph.py`)**: Stage-1 Upstox pre-screen classifies up to 25 rows into `ACTIVE_SETUP` vs `REVERSAL_WATCH` (risky/oversold setups kept, not censored), picking up to `3 ACTIVE_SETUP + 2 REVERSAL_WATCH` while rotating past tickers analyzed in the last 3 days.
- **Radar Trigger Guard (`dd93f57`)**: Trigger rules enforce `min_vol_ratio` in both `bench_tracker.py` and `tl_tools/approved/upstox_data.py` (now across `rsi_above`, `rsi_below`, `price_below`, `rs_1m_positive`, plus existing `price_above`/`dma_reclaim`/`macd_positive`/`vol_ratio_above`; `min_vol_ratio <= 0` means no filter, malformed values fail closed without raising).
- **Insider Recency Guard (`stock_section.py`)**: `insider_sast` restricts `PROMOTER_OPEN_MKT_BUY` / `PROMOTER_DISPOSAL` signals to disclosures reported within `180` days; unparseable/future dates no longer count as recent.

## 2026-12-28 Hardening Additions (Phases 0–7)

- **Fail-closed data guards (`rules.py`, `verifier.py`, `asm_gsm_guard.py`)**: ASM/GSM unavailable/empty data is a critical `ASM_GSM_DATA_UNAVAILABLE` flag capping actions to `VERIFY_GAP`/`ALERT_ONLY`; explicit `snapshot_status="empty"` fails closed via `SNAPSHOT_PARSE_EMPTY`; `metric_float` preserves real `0.0` and rejects NaN/inf while resolving real Trendlyne CSV headers; substantive verifier gates also cap direct `TRACK_WAIT_FOR_ENTRY`.
- **Radar floor & report-only downgrades (`graph.py`, `config.py`)**: `_build_proposed_actions()` requires score `>= 7` for actionable adds and `>= 5` (`min_conviction_for_radar`) for direct `TRACK_WAIT_FOR_ENTRY`; any `verifier_downgraded` pick remains report-only and is never proposed.
- **Finalist enrichment & honest tags (`graph.py`, `stock_section.py`)**: `financials` + `shareholding` are fetched for top-2 finalists inside the page cap; missing sections create explicit data gaps; Critic outage/init failure sets `critic_unavailable`; snapshot/Upstox/filings source tags only appear when the source actually succeeded.
- **Single-stock parity & freshness scope (`single_stock_research.py`, `bench_tracker.py`, `graph.py`)**: Single-stock LLM + deterministic evaluations pass through `apply_quant_layer()`; bench audit dates clear only when financials were refreshed; manual single-stock journal rows cannot auto-enroll bench positions or pollute 3-day scanner rotation; freshness uses local datetime parsing + legacy-schema fallback.
- **LLM timeout & cost accounting (`graph.py`, `journal.py`)**: Providers use `llm_timeout_sec=30` with SDK retries disabled; `invoke_with_backoff()` tracks calls/attempts/retries/timeouts/latency and provider token usage when available (`llm_usage` state, report `LLM Usage` line, `scan_quality.llm_*` columns). Zero-evaluation scans are still logged; `llm_tokens_total` stays `NULL` when tokens were not reported (report prints `tokens=n/a`).
- **Error visibility (`platform_scout.py`, `tl_tools/loader.py`, `tl_tools/core/attribution.py`, `ui_server.py`)**: Corrupt backlog/journal/cache/spec/library/playbook/review/shadow inputs and blocked/errored plugins surface explicit `errors` / `discovery_errors` instead of being silently treated as clean/empty.
- **Hard quant caps & wired sections (`verifier.py`, `scoring.py`, `graph.py`, `stock_section.py`, 2026-12-29)**: `ASM_GSM_SURVEILLANCE` (any severity), `CORP_ACTION_SUSPECT`, and `broken_trend_cap` are hard verifier/action caps (never proposed); `delivery` and `consensus` section payloads persist into snapshots/bundles so delivery scoring and consensus targets actually reach the plan/signal card; deterministic single-stock verdicts use the quant action/score directly.
- **Staged tool & redirect security (`tool_promoter.py`, `tool_smith.py`, `nse_announcements.py`, `read_only_fetch.py`)**: Staged bundles require an exact file allowlist; `test_tool.py` is AST-audited before pytest runs with `--noconftest`, no cache, scrubbed secret env, and dotenv disabled (AST audit is a guardrail, not an OS sandbox); generated docstrings are escaped; PDF/announcement/browser connectors disable redirects and revalidate final HTTPS hosts.
- **Phase 8/9 hardening (2026-12-29)**:
  - **Source-scoped grounding + numeric-only market context**: prevents timestamps/free text/headlines from grounding fabricated numbers; only market-tagged lines can use market/macro numbers; derived tags accepted only when discovery/valuation/forensics actually ran.
  - **Critical-forensic cap precedence**: `_cap_rank` ensures `VERIFY_GAP`/`PASS` outranks `TRACK_WAIT_FOR_ENTRY`; `has_critical=true` fails closed even with empty flags; reason lists codes (or `has_critical_true`).
  - **Single-stock parity**: `single_stock_research.py` computes valuation/forensics, passes them to Analyst/Critic, caps deterministic actions on critical forensic flags, and renders `## Valuation & Forensics` (failed sources omitted from citeable tags).
  - **Bounded maturation/journal review**: `run_reviews` accepts `as_of`, shares `TTLCache`, memoizes per-ticker fetches across horizons, validates horizons, caps entries (`JOURNAL_REVIEW_MAX_ENTRIES=250`) and fetched tickers (`JOURNAL_REVIEW_MAX_FETCH_TICKERS=100`); `run_maturation.py` rejects invalid/future `as_of` (exit 2), returns nonzero on errors, writes atomic strict-JSON `maturation_status.json`.
  - **Paper-gate execution guard**: `executor` checks `compute_forward_validation_gate(journal_reviews.json)`; when the forward gate is paper-only (`<30` matured 30d actionable reviews), executor forces `dry_run=True` and logs `PAPER_ONLY_FORWARD_VALIDATION` (0 watchlist mutations, report-only). UI executor/force paths also stay dry-run while paper mode is active.
