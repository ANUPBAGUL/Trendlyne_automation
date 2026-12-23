# System Brief — Trendlyne Zero-Cost Multi-Agent Stock Researcher

> **Snapshot**: Commit `033dfe1` (`68/68 pytest` passing, live-verified 2026-12-23)  
> **Disclaimer**: Personal research automation only — not financial advice, no broker/order APIs, every watchlist mutation requires explicit human `y/n` approval.

---

## 1. What It Does

A **₹0 extra-cost, local-first** multi-agent researcher for **Indian NSE/BSE stocks** (long-term investing + swing trading). It attaches to your existing signed-in Google Chrome (`127.0.0.1:9222`), combines **Trendlyne** + **read-only Upstox V3 candles** + **official BSE/NSE corporate announcements**, verifies every claim deterministically, and produces an honest shortlist — explicitly choosing **`NO_ACTION`** or **`TRACK_WAIT_FOR_ENTRY`** when markets or setups don't clear the bar.

**Core Principle — Zero-LLM Browser + Bounded Reasoning**  
LLMs **never** touch raw HTML, screenshots, or full CSVs. Deterministic Python collects, caches, filters, ranks, and verifies data first; free-tier LLMs only reason over tiny compact bundles (`<= 2,500 chars/stock`).

---

## 2. Architecture Overview

```mermaid
flowchart TD
    subgraph DAILY["Daily Research Pipeline (graph.py + SqliteSaver)"]
        MP["1. Market Pulse + Upstox NIFTY\n(30m cache, 0 LLM tokens)"] --> REG["market_regime\n(RISK_ON / NEUTRAL / RISK_OFF)"]
        REG --> CMD["2. Commander / Orchestrator\n(gemini-3.1-flash-lite + 1-line tool menu)"]
        CMD --> SCR["3. Screener Export + pandas\n(4 live Trendlyne URLs, 25 rows, rank + scan_diff)"]
        SCR --> RES["4. Researcher (Deterministic)\nSnapshots + Upstox OHLCV + BSE/NSE Filings\n+ top-2 stock_section (buy_sell_zone, shareholding)"]
        RES --> ANA["5. Analyst (gpt-oss-120b + Gemini fallback)\nYoY-first, BFSI-aware, NO_ACTION allowed"]
        ANA --> CRIT["6. Red-Team Critic (Gemini, score >= 7 only)\n+ verifier.py (0-token hallucination guard & hard caps)"]
        CRIT --> RETRY{"< 2 high-conviction &\nbudget left?"}
        RETRY -- "Yes (Pass 2: BFSI #904161)" --> SCR
        RETRY -- "No" --> HITL["7. HITL Pause (y/n approval)\ninterrupt_before=['executor']"]
        HITL -- "y" --> EXEC["Executor\nSplit Trendlyne watchlists + MD report + Telegram"]
        HITL -- "n" --> DECL["Log REVIEWED_DECLINED (0 mutations)"]
    end

    subgraph OFFLINE["Offline Curiosity & Self-Improvement Loop (0 daily tokens)"]
        REV["journal_review.py\n30/90/180/365d vs NIFTY 50\n-> data/journal_reviews.json"] --> SCOUT["platform_scout.py (Sundays 10 AM)\nAudits journal, reports, cache, Superstars,\nresearch_library.json (8 frameworks),\n1,373 Basic/Free Trendlyne params"]
        SCOUT --> STAGE["tl_tools/staging/\nValidated draft screeners"]
        STAGE --> PROM["tool_promoter.py\nAST + py_compile + pytest + y/n"]
        PROM --> APP["tl_tools/approved/"]
    end
```

---

## 3. The 4 System Layers

| Layer | Key Modules | Responsibility |
| --- | --- | --- |
| **1. Data & Browser (Deterministic)** | `config.py`, `tools.py`, `tl_tools/approved/` | Real signed-in Chrome CDP (`127.0.0.1:9222`), single reused tab, `2–3s` polite delays, fail-fast auth/CAPTCHA pause. Exports CSVs (normalizing Trendlyne double-spaced headers like `'ROE Ann  %'`), extracts DVM cards, fetches Upstox V3 candles, and reads public BSE/NSE JSON filings. |
| **2. Zero-Token Brain** | `tl_tools/core/` (`cache.py`, `rules.py`, `verifier.py`, `journal.py`, `memory.py`) | SQLite TTL cache (`30m–7d`), `compute_market_regime`, `rank_candidates`, `scan_diff`, YoY/BFSI red-flag checks (`FALLING_KNIFE`, pledge, earnings quality), `A/B/C` quality vs `READY/WAIT/FALLING_KNIFE` timing, numeric/source/contradiction guard (`±1%` tol, hard action caps), and persistent `data/journal.db`. |
| **3. Bounded LLM Orchestration** | `graph.py`, `tl_tools/registry.py` | Static 1-line tool registry (~250 tokens, zero `bind_tools` bloat). **Commander** (`gemini-3.1-flash-lite`) picks screener/filters, **Analyst** (`openai/gpt-oss-120b` → Gemini fallback) scores finalists, **Critic** (`gemini-3.1-flash-lite`) red-teams scores `>= 7`. Persisted in `data/checkpoints.db`. |
| **4. Curiosity & Tool Factory** | `platform_scout.py`, `screener_builder.py`, `tool_promoter.py`, `journal_review.py` | Runs weekly outside daily scans. Combines `data/research_library.json` (8 cited NSE/IIM-A/PEAD frameworks) + **1,373** verified Trendlyne params + exact pre-computed audit percentages + cached Superstar buys to generate novel screener drafts strictly in `tl_tools/staging/`. Promotion to `approved/` requires AST + `py_compile` + `pytest` + human `y/n`. |

---

## 4. Live Assets & Approved Read-Only Tools

### Saved Custom Trendlyne Screeners (`config.SCREENERS`, `Page Size: 25`)
| Key | Screener | Live URL |
| --- | --- | --- |
| `quality_growth` | AI LT Compounders | `https://trendlyne.com/fundamentals/stock-screener/904152/ai-lt-compounders/` |
| `momentum_breakout` | AI Swing Breakouts | `https://trendlyne.com/fundamentals/stock-screener/904153/ai-swing-breakouts/` |
| `backup_value` | AI LT BFSI Quality Banks | `https://trendlyne.com/fundamentals/stock-screener/904161/ai-lt-bfsi-quality-banks/` |
| `smart_money` | AI Smart Money Accumulation | `https://trendlyne.com/fundamentals/stock-screener/904154/ai-smart-money-accumulation/` |

### Target Watchlists (`config.WATCHLISTS`)
- `AI_Research_Shortlist` — Priority high-conviction setups (approved `y/n`)
- `AI_LongTerm_Core` — Long-term compounders & BFSI core
- `AI_Swing_Setups` — High-RS swing breakouts
- `AI_Research_Radar` — Strong fundamentals waiting for entry trigger

### Approved Read-Only Modules (`tl_tools/approved/`)
| Module | Cache TTL | Role |
| --- | :---: | --- |
| `market_pulse.py` | `30m` | Indices, FII/DII, breadth, headlines (`/markets-today-loggedin/`) |
| `upstox_data.py` | `6h` | Read-only Upstox V3 daily candles, 50/200 DMA, RSI, MACD, Vol20d, RS1M/3M, Radar triggers |
| `nse_announcements.py` | `6h` | Finalist-only BSE (45d) → NSE fallback corporate filings, concall/risk flags |
| `stock_section.py` | `12h–7d` | 7 live-verified tabs: `shareholding`, `monthly_mf` (arbitrage-filtered), `financials`, `deals` (non-intraday), `buy_sell_zone`, `research_reports`, `corporate_actions` *(daily `graph.py` auto-runs `buy_sell_zone` + `shareholding` on top 2 finalists)* |
| `superstars_feed.py` | `7d` | Tracked Superstar recent buys/sells discovery feed (consumed by `platform_scout.py`) |

---

## 5. Safety Guardrails & Cost Control

- **Zero-Bypass**: Uses real signed-in Chrome (`chrome_profile/`). Halts immediately on login expiry, 2FA, CAPTCHA, or `429`.
- **Read-Only Data**: Upstox V3 historical `GET` candles and public BSE/NSE JSON only — zero broker/order endpoints.
- **Prompt-Injection Defense**: Scraped text wrapped inside `<untrusted_market_data>` (closing tags escaped).
- **Idempotent Watchlist Guard**: Detects Trendlyne's `/relationships/remove/` attribute before clicking so existing stocks are never unwatched.
- **Hard Execution Gate**: `interrupt_before=["executor"]` + `SqliteSaver` blocks all mutations without `y`.
- **Budget Discipline**: `max_page_loads=18` (reserves Pass 2 headroom on Attempt 1), TTL caching across all feeds, `scan_diff`, and conditional Critic (`>= 7` only).
- **Git Hygiene**: `.gitignore` excludes `.env`, `chrome_profile/`, `data/`, `exports/`, and `*.db`.

---

## 6. Command Cheat Sheet

```powershell
# Launch local Research Desk Story UI (http://127.0.0.1:8765)
open_ui.bat
# or: python ui_server.py --port 8765

# Daily research scan (dry-run report only — safest default)
python graph.py --goal "Find strong long-term compounders and swing breakouts" --dry-run --report-only

# Live interactive scan (pauses for y/n before watchlist adds)
python graph.py --goal "Find strong long-term compounders and swing breakouts"

# Resume a paused thread later
python graph.py --thread-id <thread_id> --resume

# Run weekly curiosity & audit scout manually (already scheduled Sundays 10:00 AM)
powershell -NoProfile -ExecutionPolicy Bypass -File .\run_scout.ps1 -Dynamic -StageTop 1

# Review and promote a staged tool (AST + compile + pytest + y/n)
python tool_promoter.py --list
python tool_promoter.py --promote <tool_name>

# Multi-horizon journal review vs NIFTY 50 (0 LLM tokens)
python journal_review.py

# Run full offline test suite
python -m pytest -q
```

---

## 7. Honest Current Status

- **Live-Verified**: Chrome CDP, `market_pulse`, Upstox V3, BSE/NSE filings, all 4 saved screeners (`25` rows, `ROE Ann %` applied, BFSI-only `#904161`), `stock_section` (7/7 standalone; `buy_sell_zone` + `shareholding` inside `graph.py`), `superstars_feed`, Commander/Analyst/Critic + `verifier.py`, HITL pause, `ALREADY_PRESENT` watchlist guard, dynamic `platform_scout.py`, and scheduled weekly `TrendlynePlatformScout`.
- **Still Unverified Live / Pending**:
  - First non-creation watchlist *add* click (`[data-myaction*='/relationships/add/']`) on a stock not yet in the target watchlist.
  - Promoting a staged tool via `tool_promoter.py --promote`.
  - Matured 30/90/180/365-day outcomes in `journal_review.py` → `data/journal_reviews.json`.
  - Optional: Telegram alerts (`TELEGRAM_*` unset in `.env`), daily Task Scheduler for `run_scan.ps1`, deleting unused `#904156` in Trendlyne UI.

---

## 8. Related Documentation

- [README.md](README.md) · [ARCHITECTURE.md](ARCHITECTURE.md) · [AGENTS.md](AGENTS.md)
- [TRENDLYNE_AUTOMATION.md](TRENDLYNE_AUTOMATION.md) · [DATA_MODEL.md](DATA_MODEL.md)
- [SCORING_FRAMEWORK.md](SCORING_FRAMEWORK.md) · [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md) · [SECURITY_AND_COMPLIANCE.md](SECURITY_AND_COMPLIANCE.md)
