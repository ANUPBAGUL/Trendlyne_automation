"""Offline tests for PE_SELL_ZONE and LOW_VOLUME_RALLY trap guards."""

from __future__ import annotations

from tl_tools.core.rules import check_red_flags, classify_quality_and_timing


def test_pe_sell_zone_flag_and_wait_timing():
    bundle = {
        "metrics": {
            "Durability Score": 80,
            "Momentum Score": 65,
            "Is Stock in PE Sell Zone": "1",
        },
        "snapshot": {
            "url": "https://trendlyne.com/equity/10/ABC/abc/",
            "technicals_summary": "50 DMA: 100 | Day RSI: 60",
        },
    }
    flags = check_red_flags(bundle)
    codes = {f["code"] for f in flags}
    assert "PE_SELL_ZONE" in codes
    assert classify_quality_and_timing(bundle, flags)["entry_timing"] == "WAIT"


def test_low_volume_rally_flag_and_normal_volume_pass():
    thin_bundle = {
        "metrics": {"Durability Score": 75, "Momentum Score": 65},
        "snapshot": {
            "url": "https://trendlyne.com/equity/11/PUMP/pump/",
            "technicals_summary": "50 DMA: 100 | Day RSI: 64",
            "upstox_tech": {"ret_1w_pct": 11.2, "ret_1m_pct": 18.0, "vol_ratio_20d": 0.45},
        },
    }
    flags = check_red_flags(thin_bundle)
    assert "LOW_VOLUME_RALLY" in {f["code"] for f in flags}
    assert classify_quality_and_timing(thin_bundle, flags)["entry_timing"] == "WAIT"

    healthy_bundle = {
        "metrics": {"Durability Score": 75, "Momentum Score": 65},
        "snapshot": {
            "url": "https://trendlyne.com/equity/12/REAL/real/",
            "technicals_summary": "50 DMA: 100 | Day RSI: 64",
            "upstox_tech": {"ret_1w_pct": 11.2, "ret_1m_pct": 18.0, "vol_ratio_20d": 2.1},
        },
    }
    assert "LOW_VOLUME_RALLY" not in {f["code"] for f in check_red_flags(healthy_bundle)}


def test_low_interest_coverage_flag_and_bfsi_skip():
    warn_bundle = {
        "metrics": {"Durability Score": 70, "Interest Coverage Ratio Annual": 2.0, "Sector": "Metals"},
        "snapshot": {"url": "https://trendlyne.com/equity/20/STL/stl/"},
    }
    w_flags = {f["code"]: f["severity"] for f in check_red_flags(warn_bundle)}
    assert w_flags.get("LOW_INTEREST_COVERAGE") == "warning"

    crit_bundle = {
        "metrics": {"Durability Score": 70, "Interest Coverage Ratio Annual": 1.1, "Sector": "Textiles"},
        "snapshot": {"url": "https://trendlyne.com/equity/21/TXT/txt/"},
    }
    c_flags = {f["code"]: f["severity"] for f in check_red_flags(crit_bundle)}
    assert c_flags.get("LOW_INTEREST_COVERAGE") == "critical"

    bank_bundle = {
        "metrics": {"Durability Score": 80, "Interest Coverage Ratio Annual": 1.1, "Sector": "Banking", "stock_name": "HDFC Bank"},
        "snapshot": {"url": "https://trendlyne.com/equity/22/HDFCBANK/hdfc-bank/"},
    }
    assert "LOW_INTEREST_COVERAGE" not in {f["code"] for f in check_red_flags(bank_bundle)}


def test_cyclical_peak_risk_guard():
    peak_commodity = {
        "metrics": {
            "Durability Score": 80,
            "Valuation Score": 76,
            "PE TTM": 6.5,
            "ROE Annual %": 42.0,
            "Sector": "Electrodes & Refractories",
            "stock_name": "Graphite India",
        },
        "snapshot": {"url": "https://trendlyne.com/equity/30/GRAPHITE/graphite-india/"},
    }
    flags = {f["code"]: f["severity"] for f in check_red_flags(peak_commodity)}
    assert flags.get("CYCLICAL_PEAK_RISK") == "warning"

    rollover = {
        "metrics": {
            "Durability Score": 72,
            "PE TTM": 18.0,
            "ROE Annual %": 22.0,
            "PAT YoY Gr Qtr%": -12.0,
            "Sector": "Metals & Mining",
        },
        "snapshot": {"url": "https://trendlyne.com/equity/31/METL/metl/"},
    }
    assert "CYCLICAL_PEAK_RISK" in {f["code"] for f in check_red_flags(rollover)}

    it_compounder = {
        "metrics": {
            "Durability Score": 82,
            "Valuation Score": 72,
            "PE TTM": 11.0,
            "ROE Annual %": 30.0,
            "Sector": "IT Consulting & Software",
        },
        "snapshot": {"url": "https://trendlyne.com/equity/32/ITCO/itco/"},
    }
    assert "CYCLICAL_PEAK_RISK" not in {f["code"] for f in check_red_flags(it_compounder)}
