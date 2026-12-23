# Security, Privacy & Compliance Guardrails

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

## 4. Staged Tool Factory Safety Rules (v2 Planned)
- **Strict directory isolation**: The Tool Builder agent may write **only** inside `tl_tools/staging/<tool_name>/`. Live scans and `registry.py` **never** import from `staging/`.
- **`tl_tools/core/` is off-limits**: Browser session handling, auth/CAPTCHA pause logic, secrets, cache plumbing, verifier gates, and watchlist mutations are human-maintained only.
- **Read-only plugin contract**: Staging tools may only read/compute/cache compact JSON (`<= 2,500` chars).
- **Mandatory promotion gate**: Every draft tool must pass `py_compile`, offline `pytest`, deterministic AST checks (blocking `subprocess`, `os.system`, `eval`, `exec`, `.env`/`chrome_profile` access, and mutation imports), and explicit human `y/n` approval before moving to `tl_tools/approved/`.
- **No autonomous Trendlyne crawling**: The offline Platform Scout analyzes local logs (`checkpoints.db`, `exports/`) and public documentation/official feeds — never open-ended crawling of your signed-in Trendlyne session.

---

## 5. Operational Safety
- **Idempotent Watchlist Adds**: Always inspect `"Added"` vs `"Add"` state before clicking so existing watchlist items are never toggled off.
- **Add-Only v1**: Never automate removing stocks or altering Trendlyne account settings.
- **Personal Research Only**: Not SEBI-registered investment advice and zero automated order/trade execution. Do not redistribute or publicly mirror Trendlyne data.
- **Read-Only Upstox Boundary**: `tl_tools/approved/upstox_data.py` permits ONLY `GET` requests to Upstox V3 historical candle endpoints (`UPSTOX_ACCESS_TOKEN`). Zero order, trading, or account-mutation endpoints may ever be added, and auth headers/tokens are never logged.
- **Read-Only Exchange Filings Boundary**: `tl_tools/approved/nse_announcements.py` queries public BSE/NSE JSON feeds strictly for shortlisted finalists (`6h` TTL cache, no login, no CAPTCHA/challenge bypass). If blocked or unavailable, it returns `status="unavailable"` cleanly.
- **Platform Scout Boundary**: `platform_scout.py` audits local artifacts (`journal.db`, `exports/`, `cache.db`, `playbook.json`, catalog JSON) and stages validated read-only drafts solely in `tl_tools/staging/`. It never edits `tl_tools/core/`, `playbook.json`, or `tl_tools/approved/`.
