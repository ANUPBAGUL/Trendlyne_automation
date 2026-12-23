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
