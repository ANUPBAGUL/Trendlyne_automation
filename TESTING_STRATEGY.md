# Honest Testing Strategy — Agents, Tools & UI

> **Audience**: Future coding agents and human contributors working in `d:\Projects\trendlyne_automation_researcher`.  
> **Baseline**: Current offline suite **`721 passed, 2 warnings`** (`2026-12-30`, commit `89dc1cd`; live scan `scan_20261230_012818_261685` + direct Groq Pre-Mortem Critic verified; Windows PowerShell 5.1).
> **Golden Rule**: **Never claim something "works live" based only on mocked unit tests.** Report offline tests, live read-only checks, live mutations, and investing-edge validation as **four separate statuses**.

---

## 1. The 5-Tier Testing Pyramid

```mermaid
flowchart BT
    T1["Tier 1 — Offline Unit Tests (pytest, ~70s for 672 tests, 0 tokens, 0 network)\nEvery parser, rule, verifier, valuation/forensics, maturation, cache, AST check, API contract"] --> T2["Tier 2 — Contract & Security Gates\nNo secrets leaked, no .innerHTML, confirm=true, read-only Upstox/BSE/NSE, prompt-injection, source-scoped grounding"]
    T2 --> T3["Tier 3 — Live Read-Only Smoke Tests (Chrome CDP + Upstox + BSE/NSE)\nDOM drift, CSV double spaces, NULL traps, arbitrage noise, non-bank leaks, live dry-run report valuation/forensics"]
    T3 --> T4["Tier 4 — UI End-to-End & Forensic Audit\nDB count match, real SSE stream, dry-run HITL decline, scheduler/task checks, Playwright 0 console errors + screenshots"]
    T4 --> T5["Tier 5 — Investing Edge Validation (30/90/180/365d)\njournal_review.py + thesis_review.py + run_maturation.py vs NIFTY 500 price-index proxy + Trendlyne backtester (NOT pytest!)"]
```

| Tier | Proves | Does **NOT** Prove | Required Before |
| --- | --- | --- | --- |
| **1. Offline Unit (`pytest`)** | Logic, edge cases, bounds, error handling, char caps | Live Trendlyne DOM, API auth, real returns | Every PR / commit |
| **2. Security & Contract** | Zero secret leaks, XSS safety, mutation gates, AST safety | Real-world UX or market edge | Every UI / tool / agent change |
| **3. Live Read-Only Smoke** | Selectors, URLs, CSV headers, real HTTP 200 JSON, plan tier | Safe watchlist write clicks, profit | Promoting any new scraper/screener |
| **4. UI Forensic Audit** | No fake/hardcoded stats, real SSE + HITL resume, 0 JS errors | Predictive alpha | Shipping any UI / `ui_server.py` change |
| **5. Forward Edge (`journal_review.py`, `thesis_review.py`, `run_maturation.py`)** | Whether strategies actually beat the **NIFTY 500 price-index proxy** | Nothing before 30–100d matured mileage; proxy is not official TRI | Calling any strategy "effective" |

---

## 2. Testing Rules by Component Type (For Upcoming Agents)

### A. New Read-Only Data Tool (`tl_tools/approved/*.py` or `tl_tools/staging/*`)
1. **Inspect live DOM/API first** (1 read-only visit, polite `2–3s` delay, `_check_auth_or_challenge`). Record exact URL pattern, table column indices, and whether any paywall/login gate appears (**never bypass**).
2. **Split parsing from I/O**: Put pure parsing in an offline-testable function (`parse_<name>_data(body_text, table_rows)`).
3. **Offline fixture tests** must cover:
   - Realistic sample copied from the live page (including Trendlyne quirks)
   - Empty / missing / malformed input (`status="empty"` or `"unavailable"`, zero crash)
   - Strict `char_count <= max_chars` cap
   - Noise filtering (SEO subtitles, button labels, intraday flips, arbitrage funds, compliance spam)
   - `TTLCache` hit vs miss (no duplicate fetch on second call)
4. **Live smoke test on 1 ticker** (e.g., `INFY`): confirm `status="ok"`, non-empty signal, no junk text leaking into `summary`.
5. **Security gate**: Draft tools go strictly into `tl_tools/staging/<name>/` and must pass `python tool_promoter.py --check <name>` (AST + `py_compile` + `pytest`).

### B. New Trendlyne Custom Screener (`screener_builder.py` / `platform_scout.py`)
1. **Catalog validation**: Every query param & column must exist verbatim in `data/trendlyne_params_india_full.json` within `max_tier="Basic Plan"`.
2. **Known Trendlyne trap checks**:
   - Use uppercase `AND` / `OR` and single `=`.
   - **Never** use `GSM stage = 0` or `ASM Long term stage = 0` (clean stocks are `NULL` — wipes out results!).
   - **Verify `PREVIEW RESULTS` count > 0** live in `create-screener/1/`.
   - **Check top 6 stock names** (not just row count!) — catches sector leaks like `NIM Ann %` letting non-banks pass a BFSI screen.
   - **Test saving via `screener-v2/create`** — some params (e.g., `Price to Book Value`) pass preview yet fail save with `"Unable to find param price"`!
   - **Test exported CSV headers** — Trendlyne replaces dots with spaces (`'ROE Ann  %'` double space).
3. **Human sanity check on signs**: Verify generated inequalities match Trendlyne's sign convention (e.g., whether `Discount to 52Week High %` is stored positive or negative!).

### C. New LLM Agent / Node (`graph.py` or upcoming PDF/Concall/Sector agents)
1. **Mocked schema & boundary tests**:
   - Structured output happy path + malformed/API error fallback
   - `429`/timeout triggers `invoke_with_backoff` and/or `.with_fallbacks(...)`
   - Prompt-injection test: embedded `</untrusted_market_data>` inside scraped text is neutralized before hitting the LLM
   - Verifier test: hallucinated ticker dropped, ungrounded number flagged (`±1%` tol, `0.1` floor), bad `[source]` tag flagged, contradiction caught per line, hard action cap overrides LLM
   - **Never trust LLM math**: Pre-compute every percentage/ratio in Python before prompting.
2. **Dynamic routing tests**:
   - Manual `screener_override` locks `selected_screener` and skips Commander LLM call
   - `RISK_OFF` suppresses Pass 2 retry
   - `page_loads_used + 3 > max_pages` suppresses Pass 2 retry (no snapshot-less LLM waste)
   - `choose_pass2_screener()` picks distinct configured URLs matching goal & regime
   - `choose_stock_sections()` stays capped at 2 sections per finalist
3. **Run-cost check**: Log `page_loads_used / max_page_loads`, number of LLM calls, and whether Critic skipped cleanly (`0` tokens when no finalists `>= 7`).

### D. UI & Server (`ui_server.py`, `ui/index.html`, `ui/styles.css`, `ui/app.js`)
Every UI change must pass **all 4 checks**:
1. **FastAPI `TestClient` tests** (`tests/test_ui_server.py`):
   - Static routes return `200`; **no `.innerHTML`** in `ui/app.js` (strict `textContent` XSS defense)
   - `/api/health` never leaks `.env` values (inject dummy secrets via `monkeypatch.setenv` and assert none appear in response text)
   - Mutating `POST` endpoints (`/decision`, `/promote`) reject `confirm=false` and path-traversal names (`..evil`)
   - Filter query params (`/api/journal?track=...&timing=...&decision=...&q=...`) return only matching rows
   - Every function imported from `graph.py` / `tools.py` is asserted to exist (`hasattr(ui_server.graph, "format_markdown_report")`)
2. **Forensic DB Cross-Check (No Fluke Stats)**:
   - Compare `/api/health`, `/api/runs`, `/api/journal`, `/api/curiosity` counts against raw `sqlite3` counts in `checkpoints.db`, `journal.db`, `cache.db`, and `tl_tools/staging/`.
   - Verify snapshot/memo views clearly display their **timestamp** so stale weekly memos aren't confused with live DB counts.
   - Verify missing ticker (`DOESNOTEXIST`) and oldest v1 checkpoint replay cleanly without 500s.
3. **Real Live SSE + Dry-Run HITL Test**:
   - Actually trigger `POST /api/runs/start` (`dry_run=True, report_only=True`) and consume `GET /api/runs/stream/{id}` to completion — catches runtime bugs mocked tests miss (like our real `graph.format_report` `AttributeError`!).
   - Actually trigger `POST /api/runs/{dry_run_thread}/decision` (`{"decision": "decline", "confirm": true}`) and confirm `200 OK`, saved `REVIEWED_DECLINED` report, and `paused_at_executor: False`.
   - Never run live watchlist mutations (`dry_run=False`, `decision="approve"`) in automated tests!
4. **Playwright Visual + Console Audit**:
   - Open `http://127.0.0.1:8765` at `1400x900` via CDP, assert **0 `console.error` and 0 `pageerror`** (including no `/favicon.ico` 404!).
   - Exercise every interactive control (drawer open + `Escape`, Story/Table toggle, run switcher, Journal filters + `Clear`, Light/Dark theme toggle, read-only sandbox probe).
   - **Visually inspect screenshots** (`read_file`) to catch contrast bugs (like unstyled white `<input type="number">` on dark theme!), clipping, or bad defaults (like sorting numeric BSE code `506532` ahead of `HINDZINC`).

### E. Forward Investing-Edge Testing (`journal_review.py` + `thesis_review.py` + `run_maturation.py` + Trendlyne Backtester)
- Passing `pytest` **never** proves a stock strategy makes money.
- Treat any new screener or agent thesis as **unproven** until:
  1. Backtestable params (`backtest: true` in `data/trendlyne_params_india_full.json`) are checked inside Trendlyne's native backtester.
  2. `python journal_review.py --horizons 30 90 180 365` accumulates realized excess returns vs the **NIFTY 500 price-index proxy** in `data/journal_reviews.json` (capped/memoized, read-only `as_of` cutoff; not official TRI, no dividends).
  3. `python thesis_review.py --horizons 30 90 180 365 --as-of YYYY-MM-DD` matures pool/thesis outcomes into `data/calibration.json`; check `calibration.status` (`PRIOR_ONLY` until >=30 matured distinct theses with probabilities, Brier beating base, ECE <=0.10) and `paper_gate.status` (`PAPER_ONLY` until >=100 matured + Brier/ECE/EV IC/net expectancy after costs criteria).
  4. `python run_maturation.py --offline` (or `--online` bounded) verifies the combined maturation path and atomic `data/maturation_status.json`; offline mode must skip network and record `skipped_offline` honestly.
  5. **Rule**: Compare honestly against simply holding a Nifty 50 / Quality 30 index fund. Retire rules that persistently lag. Until matured outcomes exist (`0` as of 2026-12-29), executor stays forced dry-run (`PAPER_ONLY_FORWARD_VALIDATION`, `ENABLE_EV_SIZING=False`, `DECISION_POLICY="legacy"`, `ENABLE_CALIBRATED_PROBABILITIES=False`).

---

## 3. Exact Verification Commands (Windows PowerShell 5.1)

> Note: PowerShell 5.1 does **not** support `&&` / `||` or POSIX `grep`/`head`/`rm -rf`. Use `;` and check `$LASTEXITCODE`.

```powershell
# 1. Syntax + full isolated offline test suite (ignores staging/ drafts via pytest.ini)
python -m py_compile config.py tools.py graph.py single_stock_research.py journal_review.py ui_server.py platform_scout.py screener_builder.py run_maturation.py tl_tools/core/valuation.py tl_tools/core/maturation.py tl_tools/core/verifier.py
python -m pytest -q
node --check ui/app.js
git diff --check

# 1b. Clean-clone offline test (uses tracked fixtures, no data/ or exports/)
$path = python "$env:TEMP\opencode\clean_copy.py"; Push-Location $path; python -m pytest -q; Pop-Location

# 1c. Offline maturation smoke (no network, no watchlist/portfolio/config writes)
python run_maturation.py --offline
python run_maturation.py --as-of 2099-01-01 --no-save --no-journal   # expect exit 2

# 2. Check all staged bundles individually (never leave broken drafts)
python tool_promoter.py --list
python -m pytest -q tl_tools/staging/lt_compounders/test_tool.py tl_tools/staging/lt_bfsi_quality/test_tool.py

# 3. Verify git safety before every commit (zero secrets / DBs / profiles)
git status --short
git diff --cached --name-only
```

---

## 4. Real Bugs Caught by This Strategy (Lessons Log for Future Agents)

Keep this log short and real — every item below actually happened in this repo:

| Real Bug Caught | Which Tier Caught It | Permanent Guard Added |
| --- | --- | --- |
| `BSE` numeric codes silently scraped `/` & `/markets-today-loggedin/` | Tier 3 (Live snapshot audit) | Strict `/equity/<id>/` check + company-name retry |
| `Durability Score` missed (`"Valuation74.5 /100"` glued text, lowercase `"score"`) | Tier 3 (Live DVM inspect) | Case-insensitive `startsWith` + `(?<!\d|\.)` regex |
| `10-row` CSV truncation (`Page Size: 10` on `#865818`) | Tier 3 (Live export audit) | `Data Gaps` warning + new screeners default to `Page Size: 25` |
| `'ROE Ann  %'` double-space CSV header skipped `min_roe` | Tier 3 (Live scan audit) | Whitespace collapse + `FILTER_COLUMN_ALIASES` + regression test |
| `GSM stage = 0` / `ASM = 0` wiped out clean stocks (`NULL` in Trendlyne) | Tier 3 (Live preview) | `_NULL_TRAP_RE` blocker in `platform_scout.py` |
| `Price to Book Value` passed preview but broke `screener-v2/create` | Tier 3 (Live save API) | Removed from `lt_bfsi_quality` query; kept in CSV columns |
| `NIM Ann %` leaked non-banks (`Carraro`, `Britannia`) into BFSI screen | Tier 3 (Live CSV row inspect) | Added `GNPA > 0` & `NNPA > 0` (`#904161`) |
| `monthly_mf` top "buyers" were 13 non-directional Arbitrage funds | Tier 3 (Live table inspect) | Automatic arbitrage detection/filtering |
| Trendlyne `.dropdown-menu.wldd` duplicate hidden mobile node + `/relationships/remove/` toggle-off trap | Tier 3 (Live watchlist inspect) | `_any_visible_locator()` + `/relationships/remove/` check |
| `gemini-3.1-flash-lite` miscalculated `2/4` as `"28%"` & confused `FILTER_BOUNDS` keys with query params | Tier 3 (Live Scout memo) | Pre-computed Python `metrics_pct` + strict `validate_spec_params()` |
| `graph.py` rebound local `snap = _cap_snapshot_dict(...)` instead of `snapshots[idx]` | Tier 1/Code review | Fixed list-slot writeback |
| `ui_server.py` called non-existent `graph.format_report(...)` on SSE `report_only` & `decline` | Tier 4 (Real live SSE test) | Fixed to `graph.format_markdown_report(...)` + `hasattr` test |
| Unstyled white `<input type="number">` + `/favicon.ico` 404 + `506532` default dossier | Tier 4 (Playwright screenshots) | Fixed CSS, inline SVG favicon, smart alpha-first default |
| `rapid_results` verdict priority (`pat_yoy <= -15%` overrides high revenue growth like `SOLARWORLD`) | Tier 3 (Live smoke test) | Verified conservative `WEAK_RESULT` guard against margin-collapse spikes + added explicit `MIXED` unit test |
| `insider_trades` timed out on `domcontentloaded` & `events_calendar` returned `0` tables after `2s` pause | Tier 3 (Live `page_profiler.py` run) | Switched `read_only_fetch.py` to `wait_until="commit"` + `8s` table/card selector wait; 3/3 connectors (`sector_analysis`, `insider_trades`, `events_calendar`) succeeded live |
| `Borrowings Annual < Borrowings Annual 1Yr ago` returned `0` rows silently in `debt_reduction_rerating` | Tier 3 (Live preview isolation) | Removed `Borrowings` clause; verified `Long Term Debt To Equity Annual < 1Yr Ago` + `ICR > 3` returns `25+` clean deleveraging names |
| Numeric BSE code `515147.0` leaked float suffix & `check_red_flags` missed `PAT YoY Gr Qtr%` / `Debt/Equity` / `Prom Pledge Qtr%` CSV headers | Tier 3 (9/9 live CSV export audit) | Stripped `.0` in `tools._extract_ticker_from_row` + added real Trendlyne short CSV aliases in `rules.py` + removed hardcoded ticker defaults in `ui/app.js` |
| `nse_announcements` sorted `"29-Apr-2023"` above `"14-Nov-2026"` (lexicographic string sort); `financials` returned prose-only so `COFORGE`'s `-36.7%` YoY PAT produced `red_flags: []`; intraday `14:13 IST` partial volume falsely fired `LOW_VOLUME_RALLY`; `monthly_mf` omitted `+`/`-` sign | Tier 3 (Live deep check on `COFORGE`/`DBOL`/`ENRIN` + `2026-12-24` scan) | Real `datetime.date` sort + `180d` stale filter; numeric `financials_yoy` extraction wired into `check_red_flags`; `volume_partial` IST guard suppresses intraday volume traps; explicit `flow_direction_note` on unsigned MF header |
| Staged `test_tool.py`, sibling `conftest.py`/`helper.py`, and raw LLM `"""` docstrings could execute/inject during promotion | Tier 1/Code review (hardening Phase 5) | Exact staged-bundle allowlist + AST audit of `test_tool.py` before pytest + `--noconftest` + scrubbed env/dotenv disable; repr-safe generated docstrings; redirect guards on PDF/browser fetches |
| Corrupt `journal_reviews.json`/backlog/cache/spec silently looked like `0` matured reviews or clean backlog; manual single-stock rows polluted rotation/bench enrollment | Tier 1/Code review (hardening Phase 6) | Explicit `errors`/`discovery_errors` surfacing in Scout/API/scorecard; manual single rows excluded from scanner freshness + bench sync; bench audit clears only after financials refresh |
| Scans with zero evaluations left no `scan_quality` log; no LLM timeout/token accounting | Tier 1/Code review (hardening Phase 7) | Always log `scan_quality` (incl. zero-eval scans); provider request timeouts + `llm_usage` calls/attempts/retries/timeouts/latency and nullable provider token counts persisted to reports/`scan_quality` (honest `tokens=n/a`) |
| Timestamp/free text in market context could ground fabricated stock numbers; raw `global_macro` leaked dates/URLs into verifier bundles | Security review + Tier 1 (Phase 8) | Numeric-only `_market_evidence_context` (drops timestamps/free text/errors/headlines/URLs) + source-tag scoped numeric grounding; regression test proves `29` from a timestamp cannot ground `[screener]` RSI claim while `[market_pulse]` macro claim remains grounded |
| Critic `DOWNGRADE_TO_WAIT` masked a critical forensic cap (`VERIFY_GAP` should win); `has_critical=true` with stripped flags could pass | Tier 1/Code review (Phase 9) | `_cap_rank` cap precedence + fail-closed `has_critical` check + reason formatting (`forensic_critical=...` / `has_critical_true`) tests |
| `single_stock_research.py` bypassed valuation/forensics + critical gate that `graph.py` had | Python/security review (Phase 9) | Single-stock parity wiring + deterministic-mode critical forensic cap + report section + test; failed computation statuses not advertised as citeable sources |
| `journal_review.run_reviews` refetched candles per horizon/ticker with no budget and ignored `as_of` in due queries; maturation had no nonzero error exit | Security review + Tier 1 (Phase 8) | Shared `TTLCache`, per-key memoization, `as_of` read-only queries, validated horizons, entry/fetch caps, maturation strict `as_of` + nonzero exit + tests |
| Negative/parenthesized Rs Cr loss lines were dropped; extreme PE/growth inputs could produce NaN/Inf in valuation JSON | Python review + Tier 1 (Phase 9) | Parser handles negative/parenthesized amounts; finite/bounds guards + scenario clear + strict JSON (`allow_nan=False`) tests |

---

## 5. Definition of Done (Copy Into Every Agent Task)

Before telling the user *"done"*:
- [ ] `python -m pytest -q` passes with **0 failures** (state exact count + duration).
- [ ] Any changed Trendlyne/API/UI behavior was tested at the **highest safe tier** (offline + live read-only + Playwright/SSE where applicable).
- [ ] Clearly separate **verified live**, **verified offline only**, and **unverified/manual**.
- [ ] Zero secrets, tokens, `chrome_profile/`, `data/`, `exports/`, or `*.db` staged in git.
- [ ] Commit cleanly with a concise message; update docs if behavior/contracts changed.
