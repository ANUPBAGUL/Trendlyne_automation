"""Regression tests for the 4 forensic deep-research bugs caught live on 2026-12-24."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from tl_tools.approved import nse_announcements, stock_section, upstox_data
from tl_tools.core.rules import check_red_flags, compute_news_reaction_flag

IST = timezone(timedelta(hours=5, minutes=30))


def test_nse_filings_sort_by_real_date_and_drop_stale():
    raw = [
        {"an_dt": "29-Apr-2023", "desc": "Results", "attchmntText": "Revised Audited Financial results for FY23"},
        {"an_dt": "14-Jul-2026", "desc": "Results", "attchmntText": "Financial results for period ended Jun 30, 2026"},
        {"an_dt": "14-Nov-2026", "desc": "Results", "attchmntText": "Audited financial results for period ended Sep 30, 2026"},
    ]
    out = nse_announcements.parse_and_rank_filings(raw, source="NSE", today=date(2026, 12, 24), max_age_days=180)
    dates = [f["date"] for f in out["filings"]]
    assert dates == ["14-Nov-2026", "14-Jul-2026"]
    assert out["stale_dropped"] == 1


def test_financials_parses_numeric_yoy_and_triggers_red_flags():
    txt = (
        "Quarterly Revenue Coforge Sep-2026 Quarterly Revenue is Rs 3,884 Cr which is growth of 72.9% YoY.\n"
        "Quarterly Net Profit Coforge Sep-2026 Quarterly Net Profit is Rs 210 Cr which is growth of -36.7% YoY.\n"
        "Annual Revenue Coforge Mar-2026 Annual Revenue is Rs 10,502 Cr which is growth of 73.8% YoY.\n"
    )
    parsed = stock_section.parse_financials_text(txt)
    assert parsed["metrics"]["revenue_yoy_pct"] == 72.9
    assert parsed["metrics"]["pat_yoy_pct"] == -36.7
    assert parsed["metrics"]["annual_revenue_yoy_pct"] == 73.8

    bundle = {
        "metrics": {},
        "financials": parsed["metrics"],
        "snapshot": {"url": "https://trendlyne.com/equity/942/COFORGE/coforge-ltd/"},
    }
    codes = {f["code"] for f in check_red_flags(bundle)}
    assert "SHARP_PROFIT_DROP" in codes


def test_monthly_mf_flags_unsigned_net_change_honestly():
    txt = "93 MFs bought and 141 MFs sold Coforge in the month of Nov 2026 for a net change of 12,457,450 stocks"
    out = stock_section.parse_monthly_mf_data(txt, [])
    assert out["buyers_count"] == 93
    assert out["sellers_count"] == 141
    assert "Sign omitted" in out["flow_direction_note"]


def test_intraday_partial_volume_skips_false_low_vol_and_sell_the_news():
    # Create 25 simple candles ending today (2026-12-24)
    candles = []
    for i in range(25):
        d = date(2026, 11, 20) + timedelta(days=i)
        candles.append({"date": d.isoformat(), "open": 100, "high": 115, "low": 99, "close": 100 + i * 0.8, "volume": 1000})
    candles[-1]["date"] = "2026-12-24"
    candles[-1]["volume"] = 250  # partial intraday volume

    mid_day = datetime(2026, 12, 24, 14, 15, tzinfo=IST)
    after_close = datetime(2026, 12, 24, 16, 0, tzinfo=IST)

    tech_mid = upstox_data.compute_technicals_from_candles(candles, now_ist=mid_day)
    tech_eod = upstox_data.compute_technicals_from_candles(candles, now_ist=after_close)
    assert tech_mid["volume_partial"] is True
    assert "(partial)" in tech_mid["technicals_summary"]
    assert tech_eod["volume_partial"] is False

    # LOW_VOLUME_RALLY suppressed on partial intraday bar, fires after close
    b_mid = {
        "metrics": {"Durability Score": 80, "Momentum Score": 70},
        "snapshot": {"url": "https://trendlyne.com/equity/1/X/x/", "upstox_tech": {"ret_1w_pct": 11.0, "vol_ratio_20d": 0.25, "volume_partial": True}},
    }
    b_eod = {
        "metrics": {"Durability Score": 80, "Momentum Score": 70},
        "snapshot": {"url": "https://trendlyne.com/equity/1/X/x/", "upstox_tech": {"ret_1w_pct": 11.0, "vol_ratio_20d": 0.25, "volume_partial": False}},
    }
    assert "LOW_VOLUME_RALLY" not in {f["code"] for f in check_red_flags(b_mid)}
    assert "LOW_VOLUME_RALLY" in {f["code"] for f in check_red_flags(b_eod)}

    # SELL_THE_NEWS_RISK suppressed on partial intraday bar
    r_mid = compute_news_reaction_flag({"ret_1w_pct": -5.0, "vol_ratio_20d": 2.0, "volume_partial": True}, catalyst_polarity="positive")
    r_eod = compute_news_reaction_flag({"ret_1w_pct": -5.0, "vol_ratio_20d": 2.0, "volume_partial": False}, catalyst_polarity="positive")
    assert r_mid["code"] != "SELL_THE_NEWS_RISK"
    assert r_eod["code"] == "SELL_THE_NEWS_RISK"
