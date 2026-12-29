# Security, Privacy & Compliance Guardrails

> **Current baseline (2026-12-30)**: **`721 passed, 2 warnings`** offline `pytest` (commit `89dc1cd`); Phase 5–9 guardrails below plus cross-provider Pre-Mortem Critic & 14d hard-block cooldowns are implemented and tested; forward calibration stays `PRIOR_ONLY`/`PAPER_ONLY` with executor forced dry-run until the forward gate clears.

## 1. Zero-Bypass Automation Rules
- **No CAPTCHA / Anti-Bot Bypass**: Uses your real signed-in Chrome profile (`chrome_profile`). If Trendlyne displays a login screen, 2FA prompt, CAPTCHA, or rate limit (`429`), the script **pauses immediately** and alerts you—never attempts to bypass.
- **No Paywall Evasion**: Only accesses pages and CSV exports included in your own standard web subscription.
- **No Stored Passwords**: You sign in manually in Chrome; no Trendlyne credentials exist in code or `.env`.
- **Polite Traffic**: Single temporary tab, `2–3s` delays, and strict cap of `3–5` deep-dive stock pages per run.

---

## 2. Secrets & Local File Hygiene
- `.gitignore` must exclude `.env`, `chrome_profile/`, `exports/`, `data/`, and `*.db*`.
- Free API keys (`GROQ_API_KEY`, `GOOGLE_API_KEY`) and optional `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` live only in `.env`—never hardcoded or printed in logs.
- Chrome remote debugging (`--remote-debugging-port=9222 --remote-debugging-address=127.0.0.1`) stays explicitly bound to loopback only.
- Treat `chrome_profile/` like a live password—never zip, upload, or share it.

---

## 3. Prompt-Injection Defense
- All news headlines, snapshots, and market pulse text scraped from Trendlyne are wrapped inside `<untrusted_market_data>...</untrusted_market_data>` tags (with embedded closing tags neutralized) and treated strictly as passive data.
- LLMs **cannot** call Playwright directly, pick arbitrary URLs, or mutate watchlists—they only emit bounded structured plans, scores, and candidate proposals.
- `interrupt_before=["executor"]` guarantees **zero** real mutations without explicit human `y` confirmation.
- **Prompt-injection firewall for Tool Builder**: Untrusted scraped web text must **never** directly trigger code generation or auto-execute inside the Tool Builder.

---

## 4. Staged Tool Factory Safety Rules (Implemented)
- **Strict directory isolation**: The Tool Builder agent may write **only** inside `tl_tools/staging/<tool_name>/`. Live scans and `registry.py` **never** import from `staging/`.
- **`tl_tools/core/` is off-limits**: Browser session handling, auth/CAPTCHA pause logic, secrets, cache plumbing, verifier gates, and watchlist mutations are human-maintained only.
- **Read-only plugin contract**: Staging tools may only read/compute/cache compact JSON (`<= 2,500` chars).
- **Exact bundle allowlist**: Promotion validation rejects sibling `.py` files, `conftest.py`, nested extras, and symlinks; only `tool.py`, `test_tool.py`, `SPEC.md`, and optional `connector_spec.json` are allowed. Promotion copies only those allowlisted files.
- **Mandatory promotion gate**: Every draft tool must pass `py_compile`, offline `pytest`, deterministic AST audits on **both** `tool.py` and `test_tool.py`, and explicit human `y/n` approval before moving to `tl_tools/approved/`. Bundle inventory rejects `__pycache__`/`.pytest_cache`, symlinks, sibling Python modules, and `conftest.py`; staged tests execute only from an isolated temp copy of allowlisted files outside the repo cwd, with `--noconftest`, cache disabled, secret env vars scrubbed, and repo `.env` loading disabled (`TL_DISABLE_DOTENV=1`). This AST audit is a guardrail, **not** a true OS sandbox; run only trusted-ish staged tests in an isolated environment if stronger isolation is required.
- **Generated-source escaping**: LLM-provided tool descriptions are rendered as repr-safe docstrings so generated `tool.py` can never be broken out of via injected triple quotes.
- **Redirect guards**: Official PDF/announcement fetches use `allow_redirects=False` and HTTPS host revalidation; browser connectors validate `page.url` after navigation and after JS/late redirects (returning `blocked_redirect` on host escapes).
- **No autonomous Trendlyne crawling**: The offline Platform Scout analyzes local logs (`checkpoints.db`, `exports/`) and public documentation/official feeds — never open-ended crawling of your signed-in Trendlyne session.
- **UI mutation gate**: All persistent HTTP mutations and read-only probe endpoints require `confirm=true`; loopback Host/Origin validation is strict (`localhost`/`127.0.0.1`/`[::1]` only); security headers include `Content-Security-Policy`, `X-Content-Type-Options`, `X-Frame-Options`, and `Referrer-Policy`.

---

## 5. Operational Safety
- **Idempotent Watchlist Adds**: Always inspect `"Added"` vs `"Add"` state before clicking so existing watchlist items are never toggled off.
- **Add-Only v1**: Never automate removing stocks or altering Trendlyne account settings.
- **Personal Research Only**: Not SEBI-registered investment advice and zero automated order/trade execution. Do not redistribute or publicly mirror Trendlyne data.
- **Read-Only Upstox Boundary**: `tl_tools/approved/upstox_data.py` permits ONLY `GET` requests to Upstox V3 historical candle endpoints (`UPSTOX_ACCESS_TOKEN`). Zero order, trading, or account-mutation endpoints may ever be added, and auth headers/tokens are never logged.
- **Read-Only Exchange Filings Boundary**: `tl_tools/approved/nse_announcements.py` queries public BSE/NSE JSON feeds strictly for shortlisted finalists (`6h` TTL cache, no login, no CAPTCHA/challenge bypass). If blocked or unavailable, it returns `status="unavailable"` cleanly.
- **Platform Scout Boundary**: `platform_scout.py` audits local artifacts (`journal.db`, `exports/`, `cache.db`, `playbook.json`, catalog JSON) and stages validated read-only drafts solely in `tl_tools/staging/`. It never edits `tl_tools/core/`, `playbook.json`, or `tl_tools/approved/`.
- **Paper Mode / No Auto-Trading**: `ENABLE_EV_SIZING=False`, `DECISION_POLICY="legacy"`, `ENABLE_CALIBRATED_PROBABILITIES=False`, and `EVENT_EXTRACTION_ENABLED=False` are defaults. While forward validation is paper-only (`<30` matured 30d actionable reviews), executor and UI force `dry_run=True` and log `PAPER_ONLY_FORWARD_VALIDATION`; calibration flags are never auto-edited and require explicit human config edits only after `PROMOTABLE` (`>=100` matured theses + Brier/ECE/EV IC/net expectancy criteria). NIFTY 500 benchmark is a price-index proxy (`is_tri=false`), never presented as official TRI.

---

## 6. Deterministic Research Desk Guardrails (Phases 5–9)

- **Source-scoped grounding (Phase 8)**: Verifier numeric grounding separates stock evidence from market/macro context. `_market_evidence_context` recursively keeps only finite numeric values (drops timestamps, dates, free-text notes, errors, headlines, URLs, ticker-name lists; percentages parsed from index/Gift Nifty notes only). Market/macro numbers ground **only** claim lines citing a market source tag (`[global_macro]`, `[market_pulse]`, `[external_sentiment]`, `[participants_oi]`, `[equi_sector_breadth]`, `[industry_results]`, `[group_insider]`, `[market_events]`); all other lines can only use stock evidence. Derived `[lenses]`/`[scorecard]`/`[axes]` tags are valid only when discovery ran; `[valuation]`/`[forensics]` only when computation status succeeded.
- **Critical forensic cap precedence (Phase 9)**: `valuation.py` emits deterministic forensic flags; any `critical` flag (or `has_critical=True` fail-closed) caps verifier actions to `VERIFY_GAP` (v3) / `ALERT_ONLY` (legacy). Stronger caps always win over `TRACK_WAIT_FOR_ENTRY`; `single_stock_research.py` has the same valuation/forensics bundle + critical gate parity, and failed/insufficient computations are never listed as citeable source tags.
- **Bounded input/math/JSON**: Valuation/forensics list explicit `missing`/`INSUFFICIENT`; non-finite/overflow/extreme inputs clear scenarios and emit warnings, never NaN/Inf; `journal_entries` JSON fields sanitize non-finite values and serialize with `allow_nan=False` and bounded size; `maturation_status.json` is written atomically with `allow_nan=False`; `ui_server._safe_json` strips non-finite values.
- **Bounded maturation/journal review (`Phase 8`)**: `run_maturation.py` defaults to offline (no network), accepts `--online` only as explicit bounded read-only fetch opt-in, validates `--as-of` (`YYYY-MM-DD`, not future; invalid exits `2`), returns nonzero on recorded errors, and writes only outcome tables/calibration/reports/status. `journal_review.run_reviews` uses read-only `as_of` due queries, one shared `TTLCache`, per-ticker fetch memoization across horizons, and caps entries (`JOURNAL_REVIEW_MAX_ENTRIES=250`) / distinct fetched tickers (`JOURNAL_REVIEW_MAX_FETCH_TICKERS=100`). `maturation` never mutates watchlists, portfolio, or config.
- **Residual LLM event extraction (`Phase 5`)**: Flag-gated `EVENT_EXTRACTION_ENABLED=False` by default; model output must pass ticker allowlist, exact quote-substring grounding, boundary-aware numeric grounding (no unit conversion), allowlisted types/polarities, Python-recomputed reliability/materiality (LLM reliability capped `<0.60`), context-only downgrade (`verified=0`) when ungrounded, fail-closed lock-protected daily ledger `<=30` calls, bounded static-prefix prompt with untrusted envelope escaping; parser-first residual selection (`>=90%`) means LLM only sees residual snippets; no network/model construction inside extractor (injected callable only).
- **Bi-temporal memory & sync diff (`Phases 1–4`)**: `pit_snapshots.db` is append-only with SHA-256 dedupe and strict `as_of` queries; `sync_diff.py` read-only watchlist diff never writes; `shadow_runner.py` suppresses side effects and logs only `data/shadow_runs.jsonl`; stock-notes mirror defaults to `confirm=False` dry-run and idempotent `[AI-DESK:<thread_id>]` markers; Atlas/ontology are local JSON fixtures; `discover_bank.py`/`swot_checklist.py` are read-only TTL-cached Trendlyne pages with fail-fast auth/CAPTCHA handling.
- **Portfolio/calibration API gates (`Phases 6–7`)**: Read-only GET paths use `open_db_ro`/`ensure_schema=False` and stay sidecar-free; all mutation endpoints require strict loopback Host/Origin + `confirm=true`; `POST /api/portfolio` returns 409 on corrupt existing file unless `replace_corrupt=true` (with backup) and preserves unknown keys; `POST /api/calibration/refresh` is local-only by default with explicit strict-bool `allow_network` opt-in and capped/cached fetch; `POST /api/sync/diff` is read-only; `GET /api/atlas`, `/api/events`, `/api/discovery`, `/api/validation`, `/api/calibration`, `/api/theses` are read-only with `errors: []`.
- **Prompt/tool guardrails on LLM outputs**: Verifier ticker allowlist drops out-of-pool tickers; arithmetic/valuation/forensics/expectancy are computed in Python (LLMs never set position sizes, `size_tier`, or scenario probability math); all scraped text stays inside escaped `<untrusted_market_data>`; unknown/hallucinated source tags are flagged.

---

## 7. Scheduler & Local Automation Boundaries

- **Allowlisted UI scheduler tasks only**: `TrendlyneBenchTracker` (`run_bench.ps1`, Mon–Fri 16:00), `TrendlynePlatformScout` (`run_scout.ps1`, Sundays 10:00), and `TrendlyneOutcomeMaturation` (`run_maturation.ps1`, Mon–Fri 16:15) via `_ALLOWED_TASKS` + Pydantic `Literal`; registration/unregistration/run-now require `confirm=true` and strict loopback origin. `run_maturation.ps1` registers/runs only its own fixed script/task name.
- **Task behavior**: `run_bench.ps1` uses `--sync --check --skip-if-unchanged` (adds `--telegram` only when requested; scheduled task uses `-Telegram`); `run_maturation.ps1` task runs `-Online` (bounded read-only), manual default is offline, logs to `exports/maturation_runs.log`; `run_scan.ps1 -RegisterDailyTask` schedules dry-run/report-only scan with `--skip-if-unchanged`; `run_scout.ps1` runs offline Scout and only stages validated drafts, never auto-promotes or mutates core code/playbook.
- **No unexpected network in tests**: offline `pytest` scrubs credentials/network and redirects default paths (`data/`, `exports/`, `maturation_status.json`, calibration/proposal paths) to temp dirs via `tests/conftest.py`; fixture catalogs live under `tests/fixtures/catalogs/` with no secrets/portfolio/live data.
- **Git & artifact hygiene**: never commit `.env`, `chrome_profile/`, `data/`, `exports/`, `*.db*`, screenshots, or personal portfolio/calibration files. Use `git status --short` and `git diff --cached --name-only` before committing.
