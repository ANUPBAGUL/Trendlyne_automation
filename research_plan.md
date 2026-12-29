> **Historical note:** This is an early v1 design review kept for context. For the current implemented system, see [README.md](README.md), [ARCHITECTURE.md](ARCHITECTURE.md), [SYSTEMATIC_RESEARCH_DESK_PLAN.md](SYSTEMATIC_RESEARCH_DESK_PLAN.md), and [AGENTS.md](AGENTS.md).

This is a **strong, pragmatic v1 architecture**. Most people building agentic stock researchers fall into the trap of creating bloated multi-agent swarms that burn tokens debating surface-level ratios. Your instinct to put a **0-token deterministic funnel** in front of a lean 3-LLM pipeline—and to separate business quality from entry timing—puts this well ahead of typical LangChain finance projects.

That said, as currently designed, this will behave like a **top 5% quantamental screener**, not a **top 0.01% stock researcher**. Below is what you nailed, where the plan will break in live markets, and how to close the gap.

---

## What You Nailed (Don't Change These)

* **0-Token Funnel Before LLMs:** Filtering 50+ stocks deterministically and only running deep tabs + LLM reasoning on 2–3 finalists is the right way to control both cost and signal-to-noise ratio.
* **Decoupling Quality, Valuation, and Timing:** Splitting `quality_grade`, valuation, and `entry_timing` (`READY` / `WAIT` / `FALLING_KNIFE`) fixes the biggest flaw in single-score stock models.
* **Conditional Cross-Model Red-Team Critic:** Running a different model to attack the thesis only when `conviction >= 7` is a smart, low-cost way to counter single-model confirmation bias.
* **HITL + Research Journal:** Logging `user_decision` alongside market regime and revisit triggers in `journal.db` gives you a real feedback loop instead of a black box.



---

## 5 Critical Gaps to Fix

### 1. The Rule Engine Will Break on BFSI and Seasonal Businesses

* **Seasonality trap:** Your `REVENUE_PROFIT_DIVERGENCE` rule flags `Rev QoQ < -10%` while `PAT QoQ > +10%`. In India, seasonal businesses (AC makers, agri-chem, cement, textiles, tourism) routinely have >15% QoQ revenue drops that are completely normal. **Use YoY (same quarter last year) as the primary trigger**, and only use QoQ as a secondary check.


* **BFSI blind spot:** Rules like `CFO < 0.7 * PAT` and `Debt to Equity` are meaningless for banks, NBFCs, and insurers. Either explicitly **exclude BFSI** from these rules in `rules.py` or route them to a separate financial-sector check (NIM, GNPA/NNPA, P/B vs. ROE).



### 2. The "Data Ceiling" (Ratios Alone ≠ Top 0.01%)

Right now, your deepest data comes from Trendlyne's `financials`, `shareholding`, `peers`, and `deals_news` tabs. A top 0.01% analyst doesn't stop at ratios—they check **why** the numbers moved:

* Management commentary (concall transcripts / investor presentations)
* Order book, capex guidance, or capacity utilization
* Footnote red flags (related-party transactions, auditor resignations, pledging context)

**Upgrade:** Keep Trendlyne for screening and structured tables, but add a lightweight **finalist-only primary source step** (only for the 2–3 finalists) that pulls the latest BSE/NSE corporate announcements or concall summary PDFs. Even just feeding the last 1–2 management commentary summaries into the Deep Analyst will jump your research quality by an order of magnitude.

### 3. UI Scraping Fragility

Locking CSS selectors across 4 Trendlyne tabs (`financials`, `shareholding`, `peers`, `deals_news`) creates a steady maintenance tax—one DOM tweak breaks the pipeline.

* **Mitigation:** Decouple data sources where clean APIs exist. Use Trendlyne for what it's uniquely good at (custom screeners, DVM scores, peer tables), and consider official NSE/BSE endpoints or broker/market APIs for OHLCV/technicals (`RSI`, `MACD`, `50 DMA`) and corporate announcements.

### 4. Make `verifier.py` Strictly Deterministic (and Guard Free Tiers)

* **Verifier scope:** Checking "contradictions" deterministically in Python is hard unless you constrain the LLM's output strictly. Force both the Analyst and Critic to return **strict Pydantic schemas** (`with_structured_output`), and have `verifier.py` enforce hard invariants:
1. Every cited metric exists in the input JSON (within ±1% tolerance).
2. Any hard flag (`FALLING_KNIFE`, `EARNINGS_QUALITY_LOW`, `is_value_trap == True`) **automatically caps** the final action regardless of what the LLM recommends.


* **Free-tier reliability:** Running `gpt-oss-120b`, `qwen3.8-27b`, and `gemini-3.1-flash-lite` on free keys means you will hit RPM/TPM limits or occasional malformed JSON. Build exponential backoff + a clean fallback model into your LangGraph nodes before going live.



### 5. `journal_review.py` Horizon Is Too Short

Checking 30d/90d price changes vs. NIFTY is great for `momentum_breakout`, but for `quality_growth` or `backup_value` picks, 30–90 days is mostly market noise.

* **Upgrade:** Track **30d / 90d / 180d / 365d** returns, and log **thesis-level accuracy**: *Did the `revisit_trigger` fire? Did the Critic's `biggest_risk` actually happen?* That's how you calibrate the system without overfitting to short-term price swings.

---

## Recommendations on Your Open Decisions

1. **Step A Screeners:** Create the 3–4 screeners yourself in Trendlyne UI and paste the URLs into `config.py`—it takes 15 minutes and avoids brittle UI-automation for a one-time setup.


2. **Watchlist Split:** **Yes**, split them (`AI_Research_Shortlist` for `PRIORITY_WATCHLIST` and `AI_Research_Radar` for `TRACK_WAIT_FOR_ENTRY`). Mixing actionable setups with "wait for entry" stocks pollutes your watchlist and leads to premature buys.


3. **Critic Model:** Go with **`gemini-3.1-flash-lite`** against Groq's `gpt-oss-120b` for true cross-provider and cross-architecture diversity.


4. **Page Cap:** Raising `max_page_loads` from `12` to `15` is fine **only if** your 7d/24h/4h cache is verified working first, so repeat runs don't hammer Trendlyne.


