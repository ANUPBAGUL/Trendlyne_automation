"""Centralized configuration, selectors, and thresholds for Trendlyne automation.

Edit selectors and thresholds here instead of inside tools.py or graph.py.
Exact CSV column names in FILTER_COLUMNS should be locked in after running sprint1.py.
"""

import os
from pathlib import Path

from dotenv import load_dotenv

# Portable project paths (works here or if moved to C:\StockLangGraph)
BASE_DIR = Path(__file__).resolve().parent
EXPORTS_DIR = BASE_DIR / "exports"
DATA_DIR = BASE_DIR / "data"
SCREENSHOTS_DIR = DATA_DIR / "screenshots"
CHROME_PROFILE_DIR = BASE_DIR / "chrome_profile"
CHECKPOINTS_DB = DATA_DIR / "checkpoints.db"

for _dir in (EXPORTS_DIR, DATA_DIR, SCREENSHOTS_DIR, CHROME_PROFILE_DIR):
    _dir.mkdir(parents=True, exist_ok=True)

# Load .env keys if present (GOOGLE_API_KEY, GROQ_API_KEY, TELEGRAM_*)
if not os.getenv("TL_DISABLE_DOTENV"):
    load_dotenv(BASE_DIR / ".env")

# Browser connection mode:
#   "cdp"             -> attach to debug Chrome at CDP_URL (dedicated chrome_profile; stays open alongside normal Chrome)
#   "default_profile" -> launch real Chrome with your default User Data folder (close all Chrome windows first)
BROWSER_MODE = "cdp"
CDP_URL = "http://127.0.0.1:9222"
CHROME_EXE = os.getenv("CHROME_EXE", r"C:\Program Files\Google\Chrome\Application\chrome.exe") or r"C:\Program Files\Google\Chrome\Application\chrome.exe"
DEFAULT_CHROME_USER_DATA = Path.home() / "AppData" / "Local" / "Google" / "Chrome" / "User Data"
CHROME_PROFILE_NAME = "Default"  # or "Profile 1", "Profile 2", etc.
TRENDLYNE_HOME = "https://trendlyne.com/"

# Live-saved Trendlyne custom screener URLs (verified 2026-12-23, Page Size: 25 default)
SCREENERS: dict[str, str] = {
    "quality_growth": "https://trendlyne.com/fundamentals/stock-screener/904152/ai-lt-compounders/",
    "momentum_breakout": "https://trendlyne.com/fundamentals/stock-screener/904153/ai-swing-breakouts/",
    "backup_value": "https://trendlyne.com/fundamentals/stock-screener/904161/ai-lt-bfsi-quality-banks/",
    "smart_money": "https://trendlyne.com/fundamentals/stock-screener/904154/ai-smart-money-accumulation/",
    "under_valued": "https://trendlyne.com/fundamentals/stock-screener/865818/under-valued-stocks/others/stocks-plus-indices/",
    "rel_sector_compounders": "https://trendlyne.com/fundamentals/stock-screener/904263/ai-rel-sector-compounders/",
    "rel_momentum_leaders": "https://trendlyne.com/fundamentals/stock-screener/904264/ai-rel-momentum-leaders/",
    "self_pe_reset_compounders": "https://trendlyne.com/fundamentals/stock-screener/904265/ai-self-pe-reset-compounders/",
    "ocf_compounders_5y": "https://trendlyne.com/fundamentals/stock-screener/904266/ai-ocf-compounders-5y/",
    "rising_delivery": "https://trendlyne.com/fundamentals/stock-screener/82566/rising-delivery-percentage-compared-to-previous-day-and-month-strong-volumes/",
    "pre_results_growth": "https://trendlyne.com/fundamentals/stock-screener/479184/potential-outperformers-upcoming-results-from-high-revenue-and-net-profit-growth/",
    "piotroski_quality_12m": "https://trendlyne.com/fundamentals/stock-screener/906900/bt-piotroski-quality-12m/",
    "coffee_can_12m": "https://trendlyne.com/fundamentals/stock-screener/906899/bt-coffee-can-12m/",
}

# Compact screener descriptions so the Orchestrator picks accurately by market regime & mood
SCREENER_PROFILES: dict[str, dict[str, object]] = {
    "quality_growth": {
        "track": "long_term",
        "regime_fit": ("NEUTRAL", "RISK_ON", "RISK_OFF"),
        "breakout_risk": False,
        "preset": "quality",
        "summary": "High-ROE, low-debt compounders with Piotroski/Sloan/Altman checks",
    },
    "rel_sector_compounders": {
        "track": "long_term",
        "regime_fit": ("RISK_OFF", "NEUTRAL"),
        "breakout_risk": False,
        "preset": "long_term",
        "summary": "Beats industry PAT/ROE/ROCE while cheaper than industry PE",
    },
    "self_pe_reset_compounders": {
        "track": "long_term",
        "regime_fit": ("RISK_OFF", "NEUTRAL"),
        "breakout_risk": False,
        "preset": "value",
        "summary": "ROE/OCF compounders trading below own 3Y, 5Y & 10Y avg PE",
    },
    "ocf_compounders_5y": {
        "track": "long_term",
        "regime_fit": ("RISK_OFF", "NEUTRAL"),
        "breakout_risk": False,
        "preset": "long_term",
        "summary": "5Y consecutive positive operating cash flow + 3Y growth + dividend",
    },
    "smart_money": {
        "track": "long_term",
        "regime_fit": ("NEUTRAL", "RISK_ON"),
        "breakout_risk": False,
        "preset": "quality",
        "summary": "Rising MF/FII institutional accumulation with YoY earnings growth",
    },
    "backup_value": {
        "track": "long_term",
        "regime_fit": ("RISK_OFF", "NEUTRAL"),
        "breakout_risk": False,
        "preset": "value",
        "summary": "PURE BFSI Banks/NBFCs quality screen (GNPA>0 & NNPA>0)",
    },
    "under_valued": {
        "track": "long_term",
        "regime_fit": ("RISK_OFF", "NEUTRAL"),
        "breakout_risk": False,
        "preset": "value",
        "summary": "Generic undervalued screen (25 rows/page)",
    },
    "momentum_breakout": {
        "track": "swing",
        "regime_fit": ("RISK_ON",),
        "breakout_risk": True,
        "preset": "swing",
        "summary": "High-momentum swing breakouts above 50/200 DMA w/ volume",
    },
    "rel_momentum_leaders": {
        "track": "swing",
        "regime_fit": ("RISK_ON", "NEUTRAL"),
        "breakout_risk": True,
        "preset": "swing",
        "summary": "1M RS > +3% vs both industry & sector, rising momentum score",
    },
    "rising_delivery": {
        "track": "swing",
        "regime_fit": ("RISK_ON", "NEUTRAL"),
        "breakout_risk": False,
        "preset": "momentum",
        "summary": "Rising delivery % vs previous day and 1M avg with strong volumes",
    },
    "pre_results_growth": {
        "track": "swing",
        "regime_fit": ("RISK_ON", "NEUTRAL"),
        "breakout_risk": True,
        "preset": "momentum",
        "summary": "Upcoming results from prior high Rev & PAT YoY growth (binary gap risk)",
    },
    "piotroski_quality_12m": {
        "track": "long_term",
        "regime_fit": ("RISK_ON", "NEUTRAL", "RISK_OFF"),
        "breakout_risk": False,
        "preset": "quality",
        "summary": "Piotroski>=7, ROCE>=15, CFO>0, D/E<=0.6",
    },
    "coffee_can_12m": {
        "track": "long_term",
        "regime_fit": ("RISK_ON", "NEUTRAL", "RISK_OFF"),
        "breakout_risk": False,
        "preset": "quality",
        "summary": "ROCE>=15, Rev/PAT YoY>=10, D/E<=0.5",
    },
}

# Target watchlist names (split actionable setups from wait-for-entry radar)
DEFAULT_WATCHLIST = "AI_Research_Shortlist"
WATCHLISTS: dict[str, str] = {
    "PRIORITY_WATCHLIST": "AI_Research_Shortlist",
    "LONG_TERM": "AI_LongTerm_Core",
    "SWING": "AI_Swing_Setups",
    "TRACK_WAIT_FOR_ENTRY": "AI_Research_Radar",
}

# Hard pandas numeric filters (thresholds tuned to your strategy & actual Trendlyne CSV columns)
FILTERS: dict[str, float | int | None] = {
    "min_dvm_durability": 55,
    "min_valuation_score": 50,
    "max_pe": 45.0,
    "min_market_cap": 100.0,  # Cr
    "min_roe": None,          # Not in default screener export; enable if added to screener table
    "min_volume_shock": None,
}

# Per-screener filter profiles so global PE/Valuation caps never wipe out specialized opportunity screens
# (e.g., self_pe_reset_compounders holds high-ROE blue chips at PE 31-76 & Valuation Score 25-50).
SCREENER_FILTERS: dict[str, dict[str, float | int | None]] = {
    "self_pe_reset_compounders": {
        "min_dvm_durability": 50,
        "min_valuation_score": 20,
        "max_pe": 90.0,
        "min_market_cap": 100.0,
    },
    "momentum_breakout": {
        "min_dvm_durability": 45,
        "min_valuation_score": 20,
        "max_pe": 100.0,
        "min_market_cap": 100.0,
    },
    "rel_momentum_leaders": {
        "min_dvm_durability": 45,
        "min_valuation_score": 20,
        "max_pe": 100.0,
        "min_market_cap": 100.0,
    },
    "smart_money": {
        "min_dvm_durability": 50,
        "min_valuation_score": 30,
        "max_pe": 75.0,
        "min_market_cap": 100.0,
    },
    "ocf_compounders_5y": {
        "min_dvm_durability": 50,
        "min_valuation_score": 30,
        "max_pe": 70.0,
        "min_market_cap": 100.0,
    },
    "rel_sector_compounders": {
        "min_dvm_durability": 50,
        "min_valuation_score": 35,
        "max_pe": 65.0,
        "min_market_cap": 100.0,
    },
    "backup_value": {
        "min_dvm_durability": 50,
        "min_valuation_score": 40,
        "max_pe": 40.0,
        "min_market_cap": 100.0,
    },
    "rising_delivery": {
        "min_dvm_durability": None,
        "min_valuation_score": None,
        "max_pe": None,
        "min_market_cap": 100.0,
    },
    "pre_results_growth": {
        "min_dvm_durability": None,
        "min_valuation_score": None,
        "max_pe": None,
        "min_market_cap": 100.0,
    },
    "piotroski_quality_12m": {
        "min_dvm_durability": None,
        "min_valuation_score": None,
        "max_pe": None,
        "min_market_cap": 500.0,
    },
    "coffee_can_12m": {
        "min_dvm_durability": None,
        "min_valuation_score": None,
        "max_pe": None,
        "min_market_cap": 500.0,
    },
}

# Explicit strategy identity separation (core LTCG compounders vs opt-in tactical screens)
CORE_LONG_TERM_SCREENERS: tuple[str, ...] = (
    "piotroski_quality_12m",
    "coffee_can_12m",
    "quality_growth",
    "ocf_compounders_5y",
    "rel_sector_compounders",
    "self_pe_reset_compounders",
    "backup_value",
)
OPT_IN_TACTICAL_SCREENERS: tuple[str, ...] = (
    "momentum_breakout",
    "rel_momentum_leaders",
    "rising_delivery",
    "pre_results_growth",
)

# Tax- & friction-aware sleeve rules per investment horizon
SLEEVE_RULES: dict[str, dict[str, object]] = {
    "event_1d": {
        "diagnostic_only": True,
        "min_adv_cr": 0.0,
        "min_rr_ratio": 99.0,
        "allowed_regimes": (),
        "tax_note": "1-Day EOD stack has no intraday alpha edge: Event & Risk Desk only (no buy calls).",
    },
    "swing_1w": {
        "diagnostic_only": False,
        "min_adv_cr": 10.0,
        "min_rr_ratio": 2.5,
        "allowed_regimes": ("RISK_ON",),
        "tax_note": "STCG + turnover drag (~8-12%/yr extra hurdle); liquid RISK_ON setups only.",
    },
    "swing": {
        "diagnostic_only": False,
        "min_adv_cr": 10.0,
        "min_rr_ratio": 2.2,
        "allowed_regimes": ("RISK_ON", "NEUTRAL"),
        "tax_note": "STCG-adjusted hurdle (~2.2x R:R minimum on liquid setups).",
    },
    "positional_1m": {
        "diagnostic_only": False,
        "min_adv_cr": 5.0,
        "min_rr_ratio": 2.0,
        "allowed_regimes": ("RISK_ON", "NEUTRAL"),
        "tax_note": "STCG applies under 12M; prefer earnings-inflection/PEAD catalysts.",
    },
    "long_term": {
        "diagnostic_only": False,
        "min_adv_cr": 2.0,
        "min_rr_ratio": 1.5,
        "allowed_regimes": ("RISK_ON", "NEUTRAL", "RISK_OFF"),
        "tax_note": "LTCG-advantaged (12M+, ~7x lower tax/churn drag vs STCG).",
    },
    "multibagger": {
        "diagnostic_only": False,
        "min_adv_cr": 2.0,
        "min_rr_ratio": 2.0,
        "allowed_regimes": ("RISK_ON", "NEUTRAL", "RISK_OFF"),
        "tax_note": "LTCG multi-year compounding (6-36M+); small/mid-cap runway, strict forensics.",
    },
}

# Investment Timeline / Horizon Profiles (selectable from UI Run Lab & CLI --horizon)
HORIZON_PROFILES: dict[str, dict[str, object]] = {
    "auto": {
        "label": "Auto (Core Long-Term Default)",
        "track_default": "long_term",
        "rank_preset": "quality",
        "filters": dict(FILTERS),
        "preferred_screeners": list(CORE_LONG_TERM_SCREENERS),
        "journal_horizons": [30, 90, 180],
        "analyst_guidance": "Default to coherent long-term LTCG compounders/value screens unless user explicitly selects a tactical sleeve.",
    },
    "event_1d": {
        "label": "1-Day Event & Risk Desk (No Buy Calls)",
        "track_default": "long_term",
        "rank_preset": "quality",
        "filters": dict(FILTERS),
        "preferred_screeners": list(CORE_LONG_TERM_SCREENERS),
        "journal_horizons": [1, 5],
        "analyst_guidance": (
            "1-DAY EVENT & RISK DESK ONLY (NO BUY CALLS): Summarize material filings, results, "
            "governance risks, surveillance, and unusual volume/delivery changes. Do NOT recommend buys."
        ),
    },
    "swing_1w": {
        "label": "1-Week Swing (3–7 trading days)",
        "track_default": "swing",
        "rank_preset": "swing",
        "filters": {
            "min_dvm_durability": 50,
            "min_valuation_score": 25,
            "max_pe": 90.0,
            "min_market_cap": 500.0,
            "min_roe": None,
            "min_volume_shock": None,
        },
        "preferred_screeners": ["rel_momentum_leaders", "momentum_breakout", "smart_money"],
        "journal_horizons": [5, 10, 20],
        "analyst_guidance": (
            "1-WEEK SWING HORIZON (3-7 days): Prioritize fresh catalyst, RS1W/RS1M > 0, "
            "healthy RSI 52-68, and completed-bar volume confirmation. Always state a tight "
            "stop-loss/invalidation level and Day 5-7 time stop; never chase ALREADY_PRICED_IN spikes."
        ),
    },
    "positional_1m": {
        "label": "1–3 Month Positional",
        "track_default": "swing",
        "rank_preset": "momentum",
        "filters": {
            "min_dvm_durability": 55,
            "min_valuation_score": 40,
            "max_pe": 60.0,
            "min_market_cap": 300.0,
            "min_roe": None,
            "min_volume_shock": None,
        },
        "preferred_screeners": ["rel_sector_compounders", "under_valued", "rel_momentum_leaders", "smart_money", "quality_growth"],
        "journal_horizons": [20, 30, 60],
        "analyst_guidance": (
            "1-3 MONTH POSITIONAL HORIZON: Prioritize earnings beats, sector leadership, "
            "trend above 50/200 DMA, and institutional accumulation with clear invalidation."
        ),
    },
    "long_term": {
        "label": "Long-Term Compounder (6–24m+)",
        "track_default": "long_term",
        "rank_preset": "long_term",
        "filters": {
            "min_dvm_durability": 60,
            "min_valuation_score": 45,
            "max_pe": 65.0,
            "min_market_cap": 500.0,
            "min_roe": None,
            "min_volume_shock": None,
        },
        "preferred_screeners": ["under_valued", "quality_growth", "ocf_compounders_5y", "rel_sector_compounders", "self_pe_reset_compounders", "backup_value"],
        "journal_horizons": [90, 180, 365],
        "analyst_guidance": (
            "LONG-TERM HORIZON (6-24m+): Prioritize durable ROE/ROCE, 5Y operating cashflow, "
            "low debt/pledge, healthy ICR, and self-PE reset vs historical average."
        ),
    },
    "multibagger": {
        "label": "Potential Multibagger Seeds (12–36m+)",
        "track_default": "long_term",
        "rank_preset": "long_term",
        "filters": {
            "min_dvm_durability": 55,
            "min_valuation_score": 35,
            "max_pe": 55.0,
            "min_market_cap": 500.0,
            "min_roe": None,
            "min_volume_shock": None,
        },
        "preferred_screeners": ["quality_growth", "ocf_compounders_5y", "rel_sector_compounders", "self_pe_reset_compounders", "smart_money"],
        "journal_horizons": [180, 365],
        "analyst_guidance": (
            "POTENTIAL MULTIBAGGER SEED (12-36m+): Require Rs 500-20,000 Cr runway, ROCE/ROE >= 18%, "
            "Rev YoY >= 15%, PAT YoY >= 20%, D/E <= 0.5, pledge <= 1%, clean forensics, and ADV >= Rs 2 Cr/d. "
            "Never waive forensic/liquidity blocks; size conservatively with base-rate humility."
        ),
    },
}

# Hard safety bounds enforced when merging LLM filter overrides (prevents loosening disqualifiers)
FILTER_BOUNDS: dict[str, tuple[float | None, float | None]] = {
    "min_dvm_durability": (30.0, 95.0),
    "min_valuation_score": (25.0, 95.0),
    "max_pe": (5.0, 100.0),
    "min_market_cap": (50.0, 500000.0),
    "min_roe": (5.0, 60.0),
    "min_volume_shock": (0.5, 20.0),
}

# Filters that LLMs are NOT allowed to disable (set to None)
REQUIRED_FILTERS: set[str] = {
    "min_dvm_durability",
    "min_valuation_score",
    "max_pe",
    "min_market_cap",
}

# Comparison operator per filter key ("ge" means >=, "le" means <=)
FILTER_OPS: dict[str, str] = {
    "min_dvm_durability": "ge",
    "min_valuation_score": "ge",
    "max_pe": "le",
    "min_market_cap": "ge",
    "min_roe": "ge",
    "min_volume_shock": "ge",
}

# Exact CSV column headers VERIFIED live via Sprint 1 (2026-12-21)
FILTER_COLUMNS: dict[str, str] = {
    "ticker": "NSE Code",
    "ticker_fallback": "Stock",
    "bse_code": "BSE Code",
    "name": "Stock",
    "min_dvm_durability": "Durability Score",
    "min_valuation_score": "Valuation Score",
    "max_pe": "PE TTM",
    "min_market_cap": "Market Cap",
    "min_roe": "ROE Annual %",
    "min_volume_shock": "Day volume multiple of week",
}

# Preferred column name to rank candidates descending before slicing top rows
RANK_BY_COLUMN = "Durability Score"

# Centralized UI locators (VERIFIED live against Trendlyne 2026-12-21)
SELECTORS: dict[str, list[str]] = {
    # React-Select dropdown trigger below the "Export" label (avoids matching "Buy on STARFLIO")
    "EXPORT_DROPDOWN": [
        "#exportOptionContainer .react__select__control",
    ],
    "EXPORT_THIS_TABLE_OPT": [
        "#exportOptionContainer .export-custom-option:has-text('This Table')",
        ".export-custom-option:has-text('This Table')",
    ],
    "EXPORT_BTN": [
        "#exportOptionContainer .export-custom-option:has-text('This Table')",
        "button:has-text('Export CSV')",
        "a:has-text('Export CSV')",
    ],
    "SEARCH_INPUT": [
        "input[placeholder*='Search Stock, IPO, MF' i]",
        "input[placeholder*='Search for a stock' i]",
        "input[placeholder*='Search' i]",
        "input[type='search']",
    ],
    "SEARCH_RESULT_LINK": [
        "a[href*='/equity/']",
        ".ui-menu-item a",
        "[role='option']",
    ],
    "WATCHLIST_BTN": [
        "button[title='Add to watchlist']",
        "button[aria-label='Add to watchlist']",
        "button:has-text('Add to WL')",
        "main button:has-text('Watchlist')",
        "main button:has-text('Added')",
        "button:has-text('Watchlist')",
        "button:has-text('Added')",
    ],
    "WATCHLIST_MODAL_ITEM": [
        "label:has-text('{watchlist_name}')",
        "li:has-text('{watchlist_name}')",
        "div[role='menuitem']:has-text('{watchlist_name}')",
        "a:has-text('{watchlist_name}')",
    ],
    "WATCHLIST_SAVE_BTN": [
        "button:has-text('Save')",
        "button:has-text('Done')",
        "button:has-text('Apply')",
    ],
}

# Guardrails & polite pacing limits
LIMITS: dict[str, float | int] = {
    "delay_min_sec": 2.0,
    "delay_max_sec": 3.0,
    "max_filtered_rows": 10,
    "max_deep_snapshots": 5,
    "max_snapshot_chars": 2500,
    "max_page_loads": 18,
    "max_prefilter_upstox": 60,
    "min_conviction_for_action": 7,
    "min_conviction_for_radar": 5,
    "critic_min_score": 7,
    "min_opportunities_before_retry": 2,
    "download_timeout_ms": 30000,
    "page_timeout_ms": 45000,
    "llm_timeout_sec": 30,
    "llm_max_retries": 2,
    "llm_backoff_base_sec": 1.0,
    "telegram_chunk_size": 3800,
}

# Free-tier LLM models (gemini-3.1-flash-lite promoted to Analyst primary after 2026-12-28
# standalone 10-case counterfactual eval; Critic runs genuinely cross-provider with Groq
# primary -> Gemini fallback to avoid same-model blind-spot correlation).
MODELS: dict[str, str] = {
    "commander": "gemini-3.1-flash-lite",
    "analyst": "gemini-3.1-flash-lite",
    "analyst_fallback": "openai/gpt-oss-120b",
    "critic": "openai/gpt-oss-120b",
    "critic_fallback": "gemini-3.1-flash-lite",
}

# Phase 3 thesis / EV / sizing flags (defaults OFF; human-only flip after calibration PROMOTABLE)
ENABLE_EV_SIZING = False
DECISION_POLICY = "legacy"  # legacy | thesis_v1
BENCHMARK_EXPECTED_RETURN_PCT = 8.0
RISK_FREE_RATE_PCT = 6.5
THESIS_KELLY_FRACTION = 0.25
MIN_EV_PER_UNIT_RISK = 0.15
EV_MIN_CONFIDENCE = "MEDIUM"
EV_MIN_COVERAGE_PCT = 60.0
THESIS_LLM_DAILY_CAP = 40

# Phase 5 residual LLM event extraction (default OFF; hard-capped in code)
EVENT_EXTRACTION_ENABLED = False
EVENT_LLM_DAILY_CAP = 30
EVENT_LLM_DAILY_TOKEN_CAP = 60000
EVENT_LLM_MAX_BATCH = 5
EVENT_SNIPPET_MAX_CHARS = 1200
EVENT_LLM_MAX_OUTPUT_TOKENS = 900
EVENT_LLM_TIMEOUT_SEC = 30

# Phase 7 calibration (defaults safe; proposals are never auto-applied)
POOL_OUTCOME_HORIZON_DAYS = 30
CALIBRATION_MIN_POOL_OBS = 30
THESIS_CALIBRATION_MIN_MATURED = 30
THESIS_CALIBRATION_FULL_TARGET = 100
CALIBRATION_ECE_MAX = 0.10
CALIBRATION_PRIOR_WEIGHT = 20.0
CALIBRATION_MAX_EFFECTIVE_N = 200
CALIBRATION_MAX_SHIFT = 0.25
CALIBRATION_STALE_DAYS = 45
ENABLE_CALIBRATED_PROBABILITIES = False
CALIBRATION_WALKFORWARD_MAX_GRID = 12
THESIS_CALIBRATION_PRIMARY_HORIZON = 30
CALIBRATION_COST_NOTIONAL_INR = 100000.0
CALIBRATION_MAX_FETCH_TICKERS = 100

# Phase 9 deterministic valuation/forensics (earnings-power v1; not full FCFF DCF)
VALUATION_REQUIRED_RETURN_PCT = 12.0
VALUATION_HORIZON_YEARS = 2
VALUATION_MAX_BASE_GROWTH_PCT = 30.0
VALUATION_EXIT_PE_MIN = 8.0
VALUATION_EXIT_PE_MAX = 45.0
VALUATION_SCENARIO_PROBS = {"bear": 25.0, "base": 50.0, "bull": 25.0}
JOURNAL_REVIEW_MAX_ENTRIES = 250
JOURNAL_REVIEW_MAX_FETCH_TICKERS = 100
