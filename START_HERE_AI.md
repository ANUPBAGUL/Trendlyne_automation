# Start Here — 60-Second Guide for AI Coding Agents

> **Baseline**: Commit `6c74898` (`2026-12-30`) — **`725 passed, 2 warnings`** offline `pytest` | Live CDP pipeline & direct Groq Critic verified | Forward edge: **`0/30` matured (`PAPER_ONLY`, `PRIOR_ONLY`)**.

Read this file first before wading into the larger historical docs. It tells you **what we are building**, **what works**, **where code lives**, **what is still broken/unproven**, and **the hard rules you must never violate**.

---

## 1. What We Are Building

A **₹0 extra-cost, local-first Indian equity (NSE/BSE) multi-agent research desk** on Windows 10/11.
- Uses an **existing standard Trendlyne web subscription** (NO Trendlyne API/MCP), **read-only Upstox V3 daily candles**, **public BSE/NSE filings/events**, **public macro/sentiment JSON**, and **free-tier LLMs** (Google AI Studio + Groq).
- **Primary strategy**: **Long-Term Compounder & Multibagger Seeds (6–36M+ LTCG)** — where fundamental/forensic data shines and Indian tax/friction drag is ~7× lower than short-term churning.
- **Secondary opt-in sleeves**: **Swing (2–8W)** & **1-Week** (require higher liquidity + STCG-aware R:R hurdles, `NO_ACTION` in chop/bear markets).
- **1-Day mode (`event_1d`)**: Strictly **Event & Risk Desk only** (filings, binary events, volume/delivery shocks, surveillance) — **no 1-day buy calls** (no intraday edge on EOD data).
- **NOT a trading bot**: Zero broker/order APIs, zero auto-execution, zero login/CAPTCHA/paywall bypass. Watchlist mutations require explicit human `y/n` (`confirm=true`) and remain dry-run while `PAPER_ONLY`.

---

## 2. How the System Works End-to-End

```text
Chrome CDP (127.0.0.1:9222, signed-in)   Upstox V3 / Yahoo / Tickertape / CNN / BSE / NSE (HTTP)
                │                                           │
                └──────────────────┬────────────────────────┘
                                   ▼
   [1. Market Context]  market_pulse + alpha feeds + global_macro + ASM/GSM + NSE events
                        -> deterministic 5-regime matrix + 2-session hysteresis + playbook
                                   │
                                   ▼
   [2. Commander]       gemini-3.1-flash-lite picks screener + bounded filters (hard bounds)
                                   │
                                   ▼
   [3. Screener]        Playwright CSV export (2-screener union, max 50 rows) + pandas filters
                        + Stage-1 Upstox pre-screen (excludes ASM/GSM & ADV < Rs 2 Cr/d)
                        + 14d hard-block cooldowns (tl_tools/core/universe.py)
                                   │
                                   ▼
   [4. Researcher]      Top 5 finalists -> Trendlyne snapshot (<=2,500 chars) + 10 sections
                        + BSE/NSE filings (top-1 material PDF excerpt, up to 1,200 chars)
                                   │
                                   ▼
   [5. Quant + Forensics + Valuation (0 LLM tokens)]
                        scoring.py    -> Two-Score (business_score vs timing_score),
                                         quant_score, multibagger_profile, sleeve_hurdle,
                                         horizon-matched stops, valuation_base target
                        valuation.py  -> Piotroski/Sloan/Altman/D/E/Pledge forensics
                                         + tanh-faded two-stage valuation (cyclical haircut)
                        signal_card.py -> compact evidence bundle per finalist
                                   │
                                   ▼
   [6. Analyst]         gemini-3.1-flash-lite (fallback: Groq gpt-oss-120b)
                        Writes independent analysis_memo BEFORE scoring (no QUANT_PRIOR anchor).
                                   │
                                   ▼
   [7. Critic]          CROSS-PROVIDER Pre-Mortem: Groq gpt-oss-120b primary (fallback: Gemini)
                        Assumes -30% 12M loss; attacks analysis_memo, conflicts & accounting.
                        Logs CROSS_PROVIDER_DEGRADED if Groq falls back to Gemini.
                                   │
                                   ▼
   [8. Verifier (0 LLM tokens)]  tl_tools/core/verifier.py
                        Ticker allowlist, source-scoped numeric grounding (±1%), valid tag list,
                        contradictions, non-Cr unit ban, stop < LTP, critical-forensic caps.
                                   │
                                   ▼
   [HITL PAUSE: interrupt_before=["executor"]]  ──► Report (.md) + journal.db + Bench sync
```

---

## 3. Core Repo Map (Where Everything Lives)

| Path | Responsibility |
| --- | --- |
| `config.py` | **Single source of truth**: `SCREENERS` (11), `CORE_LONG_TERM_SCREENERS`, `OPT_IN_TACTICAL_SCREENERS`, `SLEEVE_RULES`, `HORIZON_PROFILES` (`auto`, `event_1d`, `swing_1w`, `positional_1m`, `long_term`, `multibagger`), `FILTER_BOUNDS`, `LIMITS`, `MODELS`, feature flags (all experimental flags **OFF**). |
| `graph.py` | LangGraph state machine (`SqliteSaver` in `data/checkpoints.db`), Commander/Analyst/Critic prompts, HITL pause, Markdown report, journal persistence. |
| `tools.py` | Deterministic Playwright CDP (`127.0.0.1:9222`) CSV export, ticker autocomplete, priority-compacted snapshots (`<=2,500` chars), idempotent watchlist adds, Telegram export. |
| `tl_tools/core/scoring.py` | `compute_business_score` (0–100, zero technicals), `compute_timing_score` (0–100, zero fundamentals), `classify_two_score_bucket` (`CORE_WATCH` protects Grade-A pullbacks), `assess_multibagger_profile` (requires both YoY growths, base-rate caveat), `evaluate_sleeve_hurdle`, horizon-matched stops (`swing` `3%+`, `long_term` `8–25%`), `target_price` (`valuation_base` → `high_52w` → `swing_high_20d`; consensus = `consensus_reference` only). |
| `tl_tools/core/valuation.py` | Forensic flags (`Piotroski`, `Sloan`, `Altman`, `D/E` w/ BFSI exemption, `Pledge`, divergence) + smooth `tanh`-faded two-stage valuation (cyclical haircut, no low-PE doubling) + pure FCFF DCF helper. |
| `tl_tools/core/verifier.py` | Zero-token grounding & safety gate (overrides LLM actions on bad numbers, invented tags, contradictions, critical forensics, Critic reject/downgrade). |
| `tl_tools/core/universe.py` | Read-only 14-day hard-block cooldowns (`LOW_LIQUIDITY`, `ASM_GSM_SURVEILLANCE`, `FORENSIC_ACCRUAL_RISK`, `CORP_ACTION_SUSPECT`) + curated Grade-A core universe (`max_size=30`). |
| `tl_tools/core/validation.py` | Forward scorecard, paper-mode gate (`PAPER_ONLY` until 30 matured 30d actionable reviews), **López de Prado math**: `deflated_sharpe_ratio()`, `purged_embargoed_splits()`, `probability_of_backtest_overfitting()`. |
| `tl_tools/core/tool_lifecycle.py` | Read-only health/gap audit for promoted filter plugins + circular-consensus detection (`source_screeners`). |
| `tl_tools/core/thesis.py` | Probabilistic thesis Pydantic schema, `derive_scenario_anchors()` (Mauboussin expectations-first default), SQLite store (`data/journal.db`). |
| `tl_tools/core/pit.py`, `atlas.py` | Append-only bi-temporal `data/pit_snapshots.db` + 41-feature / 1,373-param Trendlyne semantic ontology. |
| `tl_tools/core/maturation.py`, `run_maturation.py` | Offline-first outcome maturation (`30/90/180/365d`), calibration, `data/maturation_status.json`, never mutates watchlists/portfolio. |
| `tl_tools/approved/` | Live-verified read-only modules: `upstox_data.py`, `market_pulse.py`, `global_macro.py`, `external_sentiment.py`, `asm_gsm_guard.py`, `upcoming_events.py`, `nse_announcements.py`, `market_events.py`, `trendlyne_alpha.py` (`group_insider` dedupe + `₹1 Cr` filter), `stock_section.py` (10 readers), plus 5 promoted filter plugins. |
| `ui_server.py` + `ui/` | Local FastAPI SPA (`http://127.0.0.1:8765`, 14 tabs, zero-build, no `.innerHTML`, loopback/Origin guard, `confirm=true` on mutations). |
| `bench_tracker.py`, `single_stock_research.py`, `backtest_lab.py`, `platform_scout.py` | Lifecycle Bench tracker, single-stock deep dive (full guard parity), forensic backtest CSV analyzer (STCG/LTCG corrected), weekly curiosity/lifecycle scout. |

---

## 4. Non-Negotiable Rules (Read Before Editing)

1. **Zero-LLM browser / zero bypass**: Never send HTML/screenshots to LLMs. Never bypass login, CAPTCHA, 2FA, or paywalls.
2. **Keep safety gates ON**: Do NOT flip `ENABLE_EV_SIZING`, `ENABLE_CALIBRATED_PROBABILITIES`, `EVENT_EXTRACTION_ENABLED`, or `DECISION_POLICY="thesis_v1"` until real matured outcomes clear `PAPER_ONLY`/`PRIOR_ONLY`.
3. **Strict mutation guards**: Every live watchlist/portfolio/scheduler write requires explicit human approval (`y/n` / `confirm=true`). Use `--dry-run --report-only` for autonomous scan tests.
4. **Never fabricate metrics or track record**: Missing data lowers coverage/score explicitly; never fill defaults silently or commit `.env`, `chrome_profile/`, `data/*.db`, or `exports/`.
5. **Windows PowerShell 5.1**: Avoid bash chaining (`&&`, `||`, `grep`, `head`); invoke tools via `python -m pytest`, `python -m ruff`, `python -m mypy`.
6. **Verify honestly**: Distinguish *offline unit test* vs. *live read-only* vs. *live mutation* vs. *forward investing edge*.

---

## 5. Key Commands

```powershell
# Offline test suite (baseline: 725 passed, 2 warnings; no keys or browser needed)
python -m pytest -q --tb=short

# Safe full live scan (requires signed-in Chrome on CDP 127.0.0.1:9222; watchlists untouched)
python graph.py --dry-run --report-only

# Local 14-tab UI (http://127.0.0.1:8765)
python ui_server.py --port 8765

# Offline outcome maturation check
python run_maturation.py --offline
```

---

## 6. Known Honest Gaps (Do Not Claim These Are Solved)

- **Proven edge = `0/30` matured reviews (`PAPER_ONLY`, `PRIOR_ONLY`)** — good infrastructure ≠ proven profit yet.
- **Forensics CSV gap**: `sloan_ratio` & `altman_z` are missing on `13/18` rows when `rel_sector_compounders` runs (user needs to add those columns in Trendlyne's web UI).
- **Approved filter plugins**: `4/5` hit `missing_columns`, `1/5` `circular_skipped` on `quality_growth` (`0/5` contributed on latest live run).
- **Discovery pool lenses**: `momentum_leadership`, `money_flow_accumulation`, and `narrative_catalyst` often show `0` at pool stage because delivery/shareholding/broker sections load only on the 5 finalists.
- **Free-tier LLM latency**: Commander occasionally hangs (`~170s`) and Groq Critic occasionally hits `APIStatusError` (falling back to Gemini, now flagged as `CROSS_PROVIDER_DEGRADED`).
- **UI parity**: `Two-Score`, `Multibagger Seed`, and `CROSS_PROVIDER_DEGRADED` render in Markdown reports (`exports/report_*.md`), not yet as dedicated Story Replay pills in `ui/app.js`.

---

## 7. Where to Go Next

- **System & components**: [ARCHITECTURE.md](ARCHITECTURE.md)
- **Scoring, multibagger, valuation & validation math**: [SCORING_FRAMEWORK.md](SCORING_FRAMEWORK.md)
- **Data schemas & SQLite tables**: [DATA_MODEL.md](DATA_MODEL.md)
- **Detailed LangGraph contracts & full history**: [AGENTS.md](AGENTS.md)
- **Testing & honesty rules**: [TESTING_STRATEGY.md](TESTING_STRATEGY.md)
- **Operator runbook & UI tabs**: [USER_GUIDE.md](USER_GUIDE.md)
