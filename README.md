# Trendlyne Zero-Cost Multi-Agent Stock Researcher

A **₹0**, local-first multi-agent system on **Windows 10/11** that autonomously researches Indian stock opportunities (NSE/BSE) using your **existing standard Trendlyne web subscription** (no Trendlyne MCP add-on, no paid LLM APIs) and executes safe, **human-approved** actions (adding high-conviction stocks to your Trendlyne watchlist, saving Markdown reports, and sending free Telegram alerts).

> [!IMPORTANT]
> **Research Automation Only — Not Financial Advice or Auto-Trading.**
> No broker connections, no automated orders. Every watchlist addition and alert is gated by `interrupt_before=["executor"]` for explicit `y/n` approval.

---

## Core Design Principles

1. **Zero-LLM Browser Extraction**: LLMs never touch raw HTML, screenshots, or accessibility trees. All navigation, CSV exports, ticker autocomplete lookups, and button clicks run through deterministic Playwright + Chrome CDP (`127.0.0.1:9222`).
2. **Deterministic Math & Caching Before AI Reasoning**: `pandas` filtering, TTL caching, pre-scoring (`rank_candidates`), delta checks (`scan_diff`), and red-flag rules (`check_red_flags`) run in Python before any LLM sees data.
3. **Low-Token Orchestration (v2 Design)**: Market-first **Bounded Planner–Tool Orchestrator** using a compact 1-line tool registry (~250 tokens — no `bind_tools` JSON bloat), concise capped outputs, `playbook.json` / `examples.json` memory, and a **zero-token hallucination guard** (`verifier.py`).
4. **Staged Tool Factory (v2 Design)**: Offline `Platform Scout` and `Tool Builder` agents propose and draft new read-only tools strictly in `tl_tools/staging/`; AST checks + `pytest` + human `y/n` approval are required before promotion to `tl_tools/approved/`.
5. **Human-in-the-Loop Execution Gate**: LangGraph + `SqliteSaver` pauses at `interrupt_before=["executor"]` so you explicitly approve (`y/n`) every watchlist mutation or live alert before it executes.

---

## ₹0 Tech Stack

| Layer | Choice | Cost |
| --- | --- | --- |
| OS & Scheduler | Windows 10/11 + Task Scheduler (`run_scan.ps1`) | ₹0 |
| Runtime | Python 3.12 + `pandas` + `playwright` (CDP port `9222`) | ₹0 |
| Browser | Real signed-in Google Chrome (`chrome_profile`) | ₹0 |
| Orchestration | `langgraph` + `SqliteSaver` (SQLite checkpointing) | ₹0 |
| Commander LLM | `gemini-3.1-flash-lite` (Google AI Studio free tier) | ₹0 |
| Analyst LLM | `openai/gpt-oss-120b` (Groq free tier) + `.with_fallbacks([gemini-3.1-flash-lite])` | ₹0 |
| Optional Offline LLM | Ollama (local weights, if zero cloud calls are desired) | ₹0 |
| Alerts | Timestamped Markdown reports in `exports/` + optional Telegram Bot API | ₹0 |
| Trendlyne Access | Existing standard web subscription | ₹0 extra |

---

## Documentation Index

| Document | Purpose |
| --- | --- |
| [ARCHITECTURE.md](ARCHITECTURE.md) | System diagram, directory structure, component specs (`config.py`, `tools.py`, `graph.py`) |
| [AGENTS.md](AGENTS.md) | LangGraph `ResearchState`, node specs, Gemini/Groq fallback, 2-pass retry loop, HITL gate |
| [TRENDLYNE_AUTOMATION.md](TRENDLYNE_AUTOMATION.md) | Chrome CDP (`9222`), CSV export workflow, autocomplete ticker lookup, watchlist idempotency |
| [DATA_MODEL.md](DATA_MODEL.md) | `ResearchState` fields, CSV/snapshot payloads, `SqliteSaver` checkpointing, Markdown report format |
| [SCORING_FRAMEWORK.md](SCORING_FRAMEWORK.md) | Deterministic `pandas` pre-filters + Analyst `conviction_score` (1–10) & Pass 2 retry rule |
| [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md) | **4-Sprint Build Schedule (~2.5 Hours)** with acceptance criteria |
| [SECURITY_AND_COMPLIANCE.md](SECURITY_AND_COMPLIANCE.md) | Zero-bypass rules, Chrome profile safety, `.env` hygiene, prompt-injection defense |

---

## Current Status

**Workspace**: `d:\Projects\trendlyne_automation_researcher` (all paths resolve from `BASE_DIR`).

- **v1 Implemented & offline-tested (16/16 `pytest` passing)**: `config.py`, `sprint1.py`, `tools.py`, `graph.py`, `run_scan.ps1`, `open_chrome.bat`, and `tests/test_offline.py`.
- **v2 Documented & ready to build**: See [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md) for the phased build of `tl_tools/` (`core/`, `approved/`, `staging/`), TTL cache, deterministic rules, zero-token hallucination guard, market-first Orchestrator, and offline `Platform Scout` / `Tool Builder`.
- **Remaining live checks**:
  1. Re-verify `Durability Score` extraction (`python tools.py --snapshot --ticker VISAKAIND`).
  2. Verify `add_to_trendlyne_watchlist` once on a single test ticker (`python tools.py --add-watchlist --ticker INFY`).
  3. Configure distinct URLs for `momentum_breakout` and `backup_value` in `config.SCREENERS`, and raise `Page Size` on saved screeners if >10 rows are desired.
  4. Set `GROQ_API_KEY` in `.env` to enable cross-provider 429 fallback (and optional `TELEGRAM_*` for alerts).
  5. Initialize git (`git init`) so `.gitignore` protects `.env`, `chrome_profile/`, `exports/`, and `data/`.
