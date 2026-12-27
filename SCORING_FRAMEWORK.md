# Screening & Conviction Scoring Framework

The system splits evaluation into two clean layers:
1. **Deterministic `pandas` pre-filter** (`config.FILTERS` in `config.py`) — strips ~85% of rows using exact math **before** any LLM call.
2. **Qualitative Analyst scoring** (`graph.py`) — evaluates the top 3–5 deep-dived candidates on a `1–10` `conviction_score` scale using compact snapshots and numeric metrics.

---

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

## Self-Correcting 2-Pass Retry Rule (v1)

- **Pass 1** uses the Commander's chosen screener (default `"quality_growth"`).
- If Pass 1 returns **fewer than 2 stocks** with `conviction_score >= 7` **and** `recommended_action == "ADD_TO_WATCHLIST"` (and `llm_fallback_used` is `False` and `backup_value` has a distinct non-placeholder URL), `graph.py` automatically runs **Pass 2** using `"backup_value"`.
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
| `verifier.py` (Hallucination Guard) | Zero-token numeric grounding (`±1%` relative tol, `0.1` floor), source verification (incl. `filings`, `upstox`, `red_flag`), per-line contradiction rules, and hard deterministic action caps |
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
