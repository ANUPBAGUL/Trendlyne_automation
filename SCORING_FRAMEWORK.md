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

## v2 Deterministic Pre-Compute & Honesty Gates (Planned)

To minimize LLM tokens and prevent forced bullish picks:

| Deterministic Rule / Tool | Zero-Token Behavior |
| --- | --- |
| `compute_market_regime(pulse)` | Classifies today's market as `RISK_ON` / `NEUTRAL` / `RISK_OFF` from index move, advance/decline ratio, VIX, and FII/DII flows |
| `rank_candidates(rows, preset)` | Weighted `pandas` multi-factor ranker (quality / value / momentum presets) before LLM sees anything |
| `scan_diff(today, prev_run)` | Labels rows `NEW`, `SCORE_UP`, `DROPPED`, `UNCHANGED` so unchanged stocks aren't re-analyzed unnecessarily |
| `check_red_flags(bundle)` | Flags promoter pledge spikes, 2Q profit drops, falling MF/FII, PE > peer median, or extreme RSI |
| `verifier.py` (Hallucination Guard) | Blocks `ADD_TO_WATCHLIST` if unverified numbers exist, cited tool wasn't run, contradiction rule fires, or no verified equity snapshot exists |
| **Honest `NO_ACTION` Outcome** | In `RISK_OFF` markets or when 0 stocks clear hard gates, explicitly report *"0 actionable ideas today — stay on the sidelines"* instead of lowering thresholds |
