# Operator User Guide — Pre-Checks, Daily Routine & Tool Management

> **Quick Reminder**: Research automation only — **not financial advice or auto-trading**. Zero broker orders, zero paywall/CAPTCHA bypass, and every watchlist mutation waits for your explicit `y/n` approval.

---

## 1. Pre-Flight Check (Run Before Every Session)

Do these **4 quick checks** before running a scan (takes ~60 seconds):

### Step 1 — Dedicated Debug Chrome (`127.0.0.1:9222`)
1. Double-click `open_chrome.bat` (or run `.\open_chrome.bat`).
2. Confirm you are **signed into Trendlyne** in that dedicated window (complete any 2FA/OTP/CAPTCHA yourself).
3. **Keep that Chrome window open** while scanning. *(Never share or commit `chrome_profile/`.)*

### Step 2 — `.env` Keys Check
Verify your local `.env` has (never paste keys into chat or git):
- `GOOGLE_API_KEY` — Commander + Critic + Analyst fallback (`gemini-3.1-flash-lite`)
- `GROQ_API_KEY` — Analyst primary (`openai/gpt-oss-120b`)
- `UPSTOX_ACCESS_TOKEN` — **read-only** daily token *(Upstox tokens expire daily — refresh when you see `auth_expired` in logs)*
- `TELEGRAM_BOT_TOKEN` & `TELEGRAM_CHAT_ID` — *(optional)* phone alerts

### Step 3 — Start the Local Web UI (`127.0.0.1:8765`)
Double-click `open_ui.bat` (or run `python ui_server.py --port 8765`).  
Opens **`http://127.0.0.1:8765`** strictly on loopback (`127.0.0.1`).

### Step 4 — 1-Command Health Check (PowerShell 5.1)
```powershell
Invoke-RestMethod -Uri "http://127.0.0.1:8765/api/health" -TimeoutSec 5 | ConvertTo-Json -Depth 4
```
Confirm:
- `cdp.online` is `true`
- `keys.google_configured`, `keys.groq_configured`, `keys.upstox_configured` are `true`
- `run_active` is `false`

> **Note (PowerShell 5.1)**: Do **not** use `&&` or `||` when chaining commands. Use `;` instead.

---

## 2. Daily Research Routine (Recommended Workflow)

### Step A — Zero-Token Event Radar (~11s, 0 LLM tokens, 0 watchlist writes)
Check today's `market_insights` + `rapid_results` vs Upstox V3 price action **first**:
```powershell
python event_radar.py --max-stocks 25
```
Saves `exports/event_radar_<timestamp>.md` grouped honestly into:
- **`FRESH_CATALYST_SETUP`**: Positive news/beat with contained price (`1W -3%..+7%`, healthy RSI, near/above 200 DMA) → *worth deeper research*
- **`ALREADY_PRICED_IN`**: Already rallied (`1W >= +10%`, `>= +15%` vs 50 DMA, or `RSI >= 72`) → *do not chase*
- **`SELL_THE_NEWS_RISK`**: Good news met heavy selling (`1W <= -3%` on `>= 1.5x` vol) → *distribution warning*
- **`UNPRICED_BAD_NEWS`**: Negative event/weak result while still above 50 DMA → *downside caution*

### Step B — Run the Multi-Agent Scan (Two Options)

**Option 1 — Web UI *(Recommended)*:**
1. Open **`Run Lab`** in `http://127.0.0.1:8765`.
2. Leave screener on **`Auto (Commander decides from regime & mood)`** (or lock a specific screener).
3. Keep **Dry Run** and **Report Only** checked for safe exploration.
4. Click **Start Live Scan** and watch live SSE node progress.

**Option 2 — CLI:**
```powershell
# Safe dry-run scan (no watchlist clicks, saves report in exports/)
python graph.py --report-only --dry-run

# Custom objective
python graph.py --report-only --dry-run --goal "Find quality long-term compounders with low debt and rising cash flows"

# Interactive mode (pauses at y/n prompt before mutating watchlists)
python graph.py --dry-run
```

### Step C — What to Read Honestly in Every Report (`exports/report_*.md`)
Check these **6 lines** before trusting *any* stock pick:
1. **Market Regime**: Combines Trendlyne `market_pulse` (NIFTY, breadth, VIX, FII/DII), Upstox `NIFTY50` `50/200 DMA`, **Tickertape MMI** (India `0–100`), and **CNN Fear & Greed** (US macro).
   - During **`RISK_OFF`**, **`MMI >= 75`** (euphoria), or **`CNN < 25`**, the defensive guardrail automatically blocks `[BREAKOUT]` screeners and Pass 2 chasing retries.
2. **Applied vs Skipped Filters**: Never assume a filter ran if it's listed under *Skipped Filters* (missing CSV column on Trendlyne).
3. **Qual/Timing & Action**:
   - `PRIORITY_WATCHLIST` → actionable high-conviction setup
   - `TRACK_WAIT_FOR_ENTRY` → strong business, wait for entry trigger (*goes to `AI_Research_Radar`*)
   - `VERIFY_GAP` / `ALERT_ONLY` → missing data, red flag, or Critic concern
   - `PASS` / `SKIP` / `NO_ACTION` → explicitly sidelined
4. **Red-Team Risk**: Independent cross-provider Critic's best argument *against* the thesis.
5. **Priced-In Check**: Shows `ALREADY_PRICED_IN`, `SELL_THE_NEWS_RISK`, `FRESH_CATALYST_SETUP`, or `UNPRICED_BAD_NEWS` when matched to events.
6. **Verification Guard Summary**: Lists any unverified number, invalid source tag, contradiction, or hard-cap downgrade (with exact `final_action` and `gate_reasons`).

### Step D — Approve or Decline Paused Actions (Human-in-the-Loop)
Every scan pauses at `interrupt_before=["executor"]`.
- **In UI**: Review proposed actions → click **Approve** or **Decline**.
- **In CLI**: Use the exact `--thread-id` printed at the end of the report:
  ```powershell
  python graph.py --thread-id scan_YYYYMMDD_HHMMSS --resume --dry-run
  ```
  *(Remove `--dry-run` **only** when you intentionally want to add approved picks to your live Trendlyne watchlists.)*

---

## 3. Using the Web UI Tabs (`http://127.0.0.1:8765`)

| Tab | What It's For |
| --- | --- |
| **Recommended Stocks** | Latest deduplicated verdict per ticker grouped into `Priority`, `Radar`, and `Alert Only`, with `Track` and `Hide Falling Knives` filters. |
| **Story Replay** | Step-by-step playback of how every agent collaborated (Market Pulse → Orchestrator → Screener → Researcher → Analyst → Critic → Verifier). |
| **Stock Dossier** | Deep view for any researched ticker, including 90-day Upstox SVG price sparkline and CSV metrics. |
| **Run Lab** | Live SSE scan runner (`Auto` or locked screener) + single-ticker read-only probe (`filings`, `upstox`, `snapshot`, `buy_sell_zone`, `shareholding`). |
| **Curiosity & Tool Lab** | Inspect Scout memos, research backlog, and staged tools. |
| **Journal & Edge** | Filterable log of all verdicts (`Search`, `Track`, `Timing`, `Decision`) and multi-horizon outcome tracking vs `NIFTY50`. |

---

## 4. All 9 Live Screener URLs (Configured in `config.py`)

The Orchestrator reads `config.SCREENER_PROFILES` to match each screener to today's market regime and mood:

| Key | Track | Regime Fit | Live Trendlyne URL |
| --- | :---: | :---: | --- |
| `quality_growth` | `long_term` | `NEUTRAL / RISK_ON / RISK_OFF` | `.../904152/ai-lt-compounders/` |
| `rel_sector_compounders` | `long_term` | `RISK_OFF / NEUTRAL` | `.../904263/ai-rel-sector-compounders/` |
| `self_pe_reset_compounders` | `long_term` | `RISK_OFF / NEUTRAL` | `.../904265/ai-self-pe-reset-compounders/` |
| `ocf_compounders_5y` | `long_term` | `RISK_OFF / NEUTRAL` | `.../904266/ai-ocf-compounders-5y/` |
| `smart_money` | `long_term` | `NEUTRAL / RISK_ON` | `.../904154/ai-smart-money-accumulation/` |
| `backup_value` *(pure BFSI)* | `long_term` | `RISK_OFF / NEUTRAL` | `.../904161/ai-lt-bfsi-quality-banks/` |
| `under_valued` | `long_term` | `RISK_OFF / NEUTRAL` | `.../865818/under-valued-stocks/...` |
| `momentum_breakout` `[BREAKOUT]` | `swing` | `RISK_ON` | `.../904153/ai-swing-breakouts/` |
| `rel_momentum_leaders` `[BREAKOUT]` | `swing` | `RISK_ON / NEUTRAL` | `.../904264/ai-rel-momentum-leaders/` |

**Target Watchlists in Trendlyne**: `AI_Research_Shortlist` (`PRIORITY_WATCHLIST`), `AI_LongTerm_Core` (`LONG_TERM`), `AI_Swing_Setups` (`SWING`), `AI_Research_Radar` (`TRACK_WAIT_FOR_ENTRY`).

---

## 5. Adding, Testing & Promoting Tools

Always **search before building** so we never duplicate an existing tool:

```powershell
# 1. Check existing builtin / approved / staging tools FIRST
python tool_smith.py --find "operating cashflow margin"

# 2. Build a new Tier-A pure filter plugin for a new requirement (runs AST + pytest + real CSV smoke)
python tool_smith.py --require "Find low-debt dividend compounders with ROE >= 15"

# 3. Re-verify any staged tool against real exported CSVs
python tool_smith.py --verify cashflow_margin_expanders

# 4. Build a new Tier-B read-only live web/JSON connector from an allowlisted HTTPS URL
python page_profiler.py --name insider_trades --url "https://trendlyne.com/equity/group-insider-trading-sast/" --ttl-hours 6

# 5. Build preset Trendlyne screener bundles
python screener_builder.py --preset all --offline
```

### Safe Promotion Gate (`tl_tools/staging/` → `tl_tools/approved/`)
Once a tool is promoted, `tl_tools/loader.py` **automatically discovers, AST-rechecks, runs it on future scans, tracks usage, and computes multi-tool consensus** — zero core code edits needed.

```powershell
python tool_promoter.py --list
python tool_promoter.py --check rel_sector_compounders
python tool_promoter.py --promote rel_sector_compounders   # asks explicit y/n
```

**Risk Tiers**:
- **`TIER_A_PURE_FILTER`**: Pure deterministic Python math (zero browser, zero network).
- **`TIER_B_LIVE_CONNECTOR`**: Allowlisted HTTPS read-only web/JSON connector (`read_only_fetch.py`). Always requires explicit human `y/n`.
- **`TIER_C_BLOCKED`**: Failed static AST security check — never promotable.

**Currently staged (18 total, awaiting your `y/n`)**:
- *Tier A (15)*: `cashflow_margin_expanders`, `debt_reduction_rerating`, `lt_bfsi_quality`, `lt_compounders`, `ocf_compounders_5y`, `pe_pbv_buy_zone_quality`, `rel_magic_quality`, `rel_momentum_leaders`, `rel_sector_compounders`, `rel_zulu_garp`, `risk_adjusted_momentum_pro`, `self_pe_reset_compounders`, `smart_delivery_insider`, `smart_money_accumulation`, `swing_breakouts`
- *Tier B (3)*: `events_calendar`, `insider_trades`, `sector_analysis`

---

## 6. Weekly Maintenance & Real Edge Tracking

### Check Forward Outcomes (0 LLM tokens)
Once picks reach `30 / 90 / 180 / 365` days in `data/journal.db`, score real returns vs `NIFTY50`:
```powershell
python journal_review.py --horizons 30 90 180 365
```
> Until matured outcomes exist, treat the system as a **disciplined research & trap-avoidance funnel**, not proven alpha.

### Platform Scout (Weekly Curiosity & Audit)
Scheduled in Windows Task Scheduler as **`TrendlynePlatformScout`** (**Sundays at 10:00 AM**, `-Dynamic -StageTop 1`).  
Run manually anytime:
```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\run_scout.ps1 -Dynamic -StageTop 1
```
Inspect scheduled job status:
```powershell
Get-ScheduledTask -TaskName "TrendlynePlatformScout" | Get-ScheduledTaskInfo
```

### Offline Verification Suite (After Any Code Edit)
```powershell
python -m pytest -q
```
Expected baseline: **`111 passed, 0 failed`**. Follow [TESTING_STRATEGY.md](TESTING_STRATEGY.md) for any coding changes.

---

## 7. Quick Troubleshooting

| Symptom | Fix |
| --- | --- |
| `cdp.online: false` | Run `open_chrome.bat`, confirm port `9222` Chrome window is open. |
| `[AUTH_PAUSED]` / login redirect / CAPTCHA | Sign into Trendlyne manually inside the debug Chrome window (never bypass). |
| `[upstox] status=auth_expired` | Refresh `UPSTOX_ACCESS_TOKEN` in `.env` (tokens expire daily). |
| `Skipping filter 'max_pe'` / `'min_valuation_score'` | Optional: add `PE TTM` and `Trendlyne Valuation Score` display columns to that saved Trendlyne screener. |
| UI feels stale after code changes | Stop the old `ui_server.py` window/task and re-run `open_ui.bat`. |
| `run_scout.ps1` blocked by ExecutionPolicy | Run with `-ExecutionPolicy Bypass` (exact command shown above). |
| Git safety check before pushing/committing | Run `git status --short`; **never** commit `.env`, `chrome_profile/`, `data/`, `exports/`, or `*.db`. |
