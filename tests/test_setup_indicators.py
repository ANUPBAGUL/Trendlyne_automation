"""Offline unit tests for deterministic setup indicators & regime-matched router."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from tl_tools.core import setup_indicators as si


def _make_bars(
    closes: list[float],
    *,
    volumes: list[float] | None = None,
    spread_pct: float = 0.015,
    start: str = "2025-06-01",
    lows_override: dict[int, float] | None = None,
    highs_override: dict[int, float] | None = None,
) -> list[dict[str, Any]]:
    cur = date.fromisoformat(start)
    out: list[dict[str, Any]] = []
    for i, px in enumerate(closes):
        while cur.weekday() >= 5:
            cur += timedelta(days=1)
        vol = volumes[i] if volumes is not None else 500_000.0
        lo = lows_override[i] if lows_override and i in lows_override else px * (1.0 - spread_pct)
        hi = highs_override[i] if highs_override and i in highs_override else px * (1.0 + spread_pct)
        out.append({
            "date": cur.isoformat(),
            "open": round(px * 0.998, 2),
            "high": round(max(hi, px), 2),
            "low": round(min(lo, px), 2),
            "close": round(px, 2),
            "volume": vol,
        })
        cur += timedelta(days=1)
    return out


def _stage2_vcp_bars(*, breakout: bool = True, extended: bool = False, cascading_low: bool = False) -> list[dict[str, Any]]:
    # 220 bars rising steadily from 100 -> 200 (clear Stage 2 template)
    closes = [100.0 + i * 0.45 for i in range(220)]
    vols = [1_200_000.0] * 220
    # 30-bar base with wider swings (196..206)
    for i in range(30):
        closes.append(200.0 + (4.0 if i % 4 < 2 else -4.0))
        vols.append(1_200_000.0)
    # 10-bar tight VCP contraction with dry-up volume (199..202)
    for i in range(10):
        closes.append(200.5 + (0.6 if i % 2 == 0 else -0.6))
        vols.append(600_000.0)
    bars = _make_bars(closes, volumes=vols, spread_pct=0.008)
    # Make base wider on -41..-11 so ATR10/ATR30 clearly contracts
    for i in range(220, 250):
        bars[i]["high"] = round(bars[i]["close"] * 1.04, 2)
        bars[i]["low"] = round(bars[i]["close"] * 0.96, 2)
    if cascading_low:
        bars[-3]["low"] = 180.0
    if breakout:
        pivot = max(b["high"] for b in bars[-21:-1])
        px = round(pivot * (1.08 if extended else 1.02), 2)
        last_dt = date.fromisoformat(bars[-1]["date"]) + timedelta(days=1)
        while last_dt.weekday() >= 5:
            last_dt += timedelta(days=1)
        bars.append({
            "date": last_dt.isoformat(),
            "open": round(pivot * 0.995, 2),
            "high": round(px * 1.005, 2),
            "low": round(pivot * 0.99, 2),
            "close": px,
            "volume": 2_400_000.0,
        })
    return bars


def _flat_nifty_bars(n: int = 265) -> list[dict[str, Any]]:
    closes = [22000.0 + i * 2.0 for i in range(n)]
    return _make_bars(closes, volumes=[10_000_000.0] * n, spread_pct=0.004)


def test_tradingview_url_routes_nse_and_bse():
    assert si.build_tradingview_url("pghl") == "https://in.tradingview.com/chart/?symbol=NSE:PGHL"
    assert si.build_tradingview_url("534535") == "https://in.tradingview.com/chart/?symbol=BSE:534535"
    assert si.build_tradingview_url("") == ""


def test_minervini_5star_confirmed_breakout_and_risk_adj_momentum():
    bars = _stage2_vcp_bars(breakout=True, extended=False)
    nifty = _flat_nifty_bars(len(bars))
    res = si.evaluate_setup_indicator(
        "ALPHA",
        bars,
        nifty_candles=nifty,
        metrics={"Sector": "IT", "Market Cap": 5000.0},
        regime_stance="RISK_ON",
        sleeve="swing_1w",
        sector_headwind=False,
        earnings_accelerating=True,
        drop_partial_intraday=False,
    )
    assert res["archetype"] == "STAGE2_LEADER"
    assert res["indicator"] == "minervini_vcp_breakout"
    assert res["stars"] == 5
    assert res["max_stars"] == 5
    assert res["state"] == "READY"
    assert res["eligible"] is True
    assert res["extended"] is False
    assert res["stop_ref"] is not None and res["stop_ref"] < res["continuous_factors"]["close"]
    assert res["continuous_factors"]["risk_adj_mom_6m"] is not None
    assert res["continuous_factors"]["risk_adj_mom_12m"] is not None
    assert res["tradingview_url"] == "https://in.tradingview.com/chart/?symbol=NSE:ALPHA"


def test_minervini_t_minus_1_coiling_detected_before_breakout():
    bars = _stage2_vcp_bars(breakout=False)
    nifty = _flat_nifty_bars(len(bars))
    res = si.evaluate_setup_indicator(
        "COILCO",
        bars,
        nifty_candles=nifty,
        metrics={"Sector": "Auto"},
        regime_stance="RISK_ON",
        sector_headwind=False,
        earnings_accelerating=True,
        drop_partial_intraday=False,
    )
    assert res["t_minus_1_coiling"] is True
    assert res["state"] == "FORMING"
    assert res["stars"] == 4


def test_minervini_extended_and_cascading_lows_penalized():
    ext_bars = _stage2_vcp_bars(breakout=True, extended=True)
    ext_res = si.evaluate_setup_indicator(
        "CHASE",
        ext_bars,
        nifty_candles=_flat_nifty_bars(len(ext_bars)),
        regime_stance="RISK_ON",
        sector_headwind=False,
        earnings_accelerating=True,
        drop_partial_intraday=False,
    )
    assert ext_res["extended"] is True
    assert ext_res["state"] == "EXTENDED"
    assert ext_res["stars"] < 5

    casc_bars = _stage2_vcp_bars(breakout=False, cascading_low=True)
    casc_res = si.evaluate_setup_indicator(
        "CASC",
        casc_bars,
        nifty_candles=_flat_nifty_bars(len(casc_bars)),
        regime_stance="RISK_ON",
        sector_headwind=False,
        earnings_accelerating=True,
        drop_partial_intraday=False,
    )
    assert casc_res["continuous_factors"]["base_floor_intact"] is False
    assert casc_res["t_minus_1_coiling"] is False
    assert any("cascading lows" in r for r in casc_res["reasons_fail"])


def test_risk_off_and_stage0_vetoes_block_breakouts():
    bars = _stage2_vcp_bars(breakout=True)
    nifty = _flat_nifty_bars(len(bars))

    # RISK_OFF never returns minervini_vcp_breakout READY
    roff = si.evaluate_setup_indicator(
        "ROFF",
        bars,
        nifty_candles=nifty,
        regime_stance="RISK_OFF",
        sector_headwind=False,
        earnings_accelerating=True,
        drop_partial_intraday=False,
    )
    assert roff["comparison"]["minervini_vcp_breakout"]["state"] == "BLOCKED"

    # Stage 0 vetoes
    vetoed = si.evaluate_setup_indicator(
        "RISKY",
        bars,
        nifty_candles=nifty,
        forensics={"flags": [{"code": "FORENSIC_ACCRUAL_RISK", "severity": "critical"}]},
        regime_stance="RISK_ON",
        surveillance=True,
        binary_event_near=True,
        drop_partial_intraday=False,
    )
    assert vetoed["eligible"] is False
    assert vetoed["state"] == "BLOCKED"
    assert "ASM_GSM_SURVEILLANCE" in vetoed["vetoes"]
    assert "BINARY_EVENT_NEAR" in vetoed["vetoes"]
    assert "FORENSIC_ACCRUAL_RISK" in vetoed["vetoes"]

    # BFSI exempt from accrual/leverage forensic vetoes
    bfsi = si.evaluate_setup_indicator(
        "HDFCBANK",
        bars,
        nifty_candles=nifty,
        metrics={"Sector": "Banking", "Industry": "Private Sector Bank"},
        forensics={"flags": [{"code": "FORENSIC_ACCRUAL_RISK", "severity": "critical"}]},
        business_score=78.0,
        regime_stance="NEUTRAL",
        drop_partial_intraday=False,
    )
    assert bfsi["archetype"] == "BFSI_FINANCIAL"
    assert bfsi["eligible"] is True
    assert "FORENSIC_ACCRUAL_RISK" not in bfsi["vetoes"]


def test_quality_pullback_ltcg_ready_and_insufficient_history():
    # Build 220 bars rising to 160 then pulling back ~14% to 138 near 200DMA with dry-up & RSI bounce
    closes = [100.0 + i * 0.35 for i in range(180)]  # peaks ~162.65
    closes += [162.0 - i * 0.85 for i in range(32)]  # pulls back to ~135.6
    closes += [135.5, 136.0, 136.8, 137.4, 138.2]
    vols = [700_000.0] * 180 + [650_000.0] * 25 + [300_000.0] * 12
    bars = _make_bars(closes, volumes=vols, spread_pct=0.01)
    # Bullish close in upper half on final bar
    bars[-1]["low"] = round(bars[-1]["close"] * 0.985, 2)
    bars[-1]["high"] = round(bars[-1]["close"] * 1.003, 2)

    res = si.evaluate_setup_indicator(
        "COMPOUND",
        bars,
        metrics={"Sector": "Healthcare", "Industry": "Pharmaceuticals"},
        business_score=82.0,
        regime_stance="NEUTRAL",
        sleeve="long_term",
        drop_partial_intraday=False,
    )
    assert res["archetype"] == "QUALITY_COMPOUNDER"
    assert res["indicator"] == "quality_pullback"
    assert res["stars"] >= 3
    assert res["state"] == "READY"
    assert res["stop_ref"] is not None

    short = si.evaluate_setup_indicator("NEWIPO", bars[:80], regime_stance="RISK_ON", drop_partial_intraday=False)
    assert short["eligible"] is False
    assert short["state"] == "BLOCKED"
    assert any("INSUFFICIENT_HISTORY" in v for v in short["vetoes"])


def test_edge_cases_intraday_drop_routing_sector_headwind_and_bad_bars():
    from datetime import datetime, timedelta, timezone

    ist = timezone(timedelta(hours=5, minutes=30))
    bars = _stage2_vcp_bars(breakout=True)
    nifty = _flat_nifty_bars(len(bars))

    # 1. drop_partial_intraday=True drops today's incomplete bar during market hours (11:00 IST)
    today_dt = date.fromisoformat(bars[-1]["date"])
    during_mkt = datetime(today_dt.year, today_dt.month, today_dt.day, 11, 0, tzinfo=ist)
    # Only drop on weekdays; if synthetic date lands on weekend, pick next Monday
    if during_mkt.weekday() >= 5:
        during_mkt += timedelta(days=(7 - during_mkt.weekday()))
        bars[-1]["date"] = during_mkt.date().isoformat()
    f_dropped = si.compute_continuous_factors(bars, drop_partial_intraday=True, now_ist=during_mkt)
    f_kept = si.compute_continuous_factors(bars, drop_partial_intraday=False, now_ist=during_mkt)
    assert f_dropped["bars_count"] == f_kept["bars_count"] - 1

    # 2. Malformed / zero-price / None / negative-volume bars sanitized safely
    dirty = [None, {"date": "", "close": 100}, {"date": "2025-01-01", "close": -5}, {"date": "2025-01-02", "close": float("nan")}]
    dirty += bars[-5:]
    dirty[-1] = {**dirty[-1], "volume": -100.0, "high": 0.0, "low": 0.0, "open": None}
    fd = si.compute_continuous_factors(dirty, drop_partial_intraday=False)
    assert fd["bars_count"] == 5
    assert fd["close"] == bars[-1]["close"]

    # 3. Empty/single-bar input returns safe empty metrics
    assert si.compute_continuous_factors([])["close"] is None
    assert si.compute_continuous_factors(bars[:1])["bars_count"] == 1

    # 4. Cyclical routing & CATALYST_PEAD archetype priority
    cyc = si.evaluate_setup_indicator(
        "METALCO",
        bars,
        nifty_candles=nifty,
        metrics={"Sector": "Metals & Mining", "Industry": "Steel"},
        regime_stance="RISK_ON",
        sector_headwind=True,
        earnings_accelerating=True,
        drop_partial_intraday=False,
    )
    assert cyc["archetype"] == "CYCLICAL_OR_TURNAROUND"
    assert cyc["indicator"] == "minervini_vcp_breakout"
    assert any("sector headwind" in r for r in cyc["reasons_fail"])

    cat = si.evaluate_setup_indicator(
        "CATCO",
        bars,
        nifty_candles=nifty,
        has_catalyst=True,
        business_score=80.0,
        regime_stance="RISK_ON",
        sector_headwind=False,
        earnings_accelerating=True,
        drop_partial_intraday=False,
    )
    assert cat["archetype"] == "CATALYST_PEAD"
    # High-star breakout in RISK_ON upgrades catalyst stock to breakout indicator
    assert cat["indicator"] == "minervini_vcp_breakout"

    # 5. NEUTRAL chop downgrades READY breakout -> FORMING
    neut = si.evaluate_setup_indicator(
        "NEUTCO",
        bars,
        nifty_candles=nifty,
        regime_stance="NEUTRAL",
        sector_headwind=False,
        earnings_accelerating=True,
        drop_partial_intraday=False,
    )
    assert neut["indicator"] == "minervini_vcp_breakout"
    assert neut["state"] == "FORMING"
    assert "NEUTRAL chop" in neut["route_note"]

    # 6. LOW_LIQUIDITY veto triggers on swing_1w (< Rs 10 Cr/d)
    illiquid = [{**b, "volume": 1000.0} for b in bars]
    ill_res = si.evaluate_setup_indicator(
        "THINCO",
        illiquid,
        nifty_candles=nifty,
        sleeve="swing_1w",
        regime_stance="RISK_ON",
        drop_partial_intraday=False,
    )
    assert ill_res["eligible"] is False
    assert ill_res["state"] == "BLOCKED"
    assert any("LOW_LIQUIDITY" in v for v in ill_res["vetoes"])


def test_dual_mom_12_1_factor_pass_fail_and_missing_history():
    # Rising stock beats flat NIFTY on 12M-1M (skipping last 21 bars)
    up_bars = _make_bars([100.0 + i * 0.4 for i in range(260)], volumes=[1_000_000.0] * 260)
    flat_n = _flat_nifty_bars(260)
    f_pass = si.compute_continuous_factors(up_bars, nifty_candles=flat_n, drop_partial_intraday=False)
    assert f_pass["ret_12m_1m_pct"] is not None and f_pass["ret_12m_1m_pct"] > 50.0
    assert f_pass["rs_12m_1m_pct"] is not None and f_pass["rs_12m_1m_pct"] > 0.0
    assert f_pass["dual_mom_12_1_pass"] is True

    # Declining stock fails absolute check
    dn_bars = _make_bars([200.0 - i * 0.3 for i in range(260)], volumes=[1_000_000.0] * 260)
    f_dn = si.compute_continuous_factors(dn_bars, nifty_candles=flat_n, drop_partial_intraday=False)
    assert f_dn["ret_12m_1m_pct"] is not None and f_dn["ret_12m_1m_pct"] < 0.0
    assert f_dn["dual_mom_12_1_pass"] is False

    # Rising stock that lags a faster-rising benchmark fails relative check
    hot_n = _make_bars([20000.0 + i * 200.0 for i in range(260)], volumes=[10_000_000.0] * 260)
    f_lag = si.compute_continuous_factors(up_bars, nifty_candles=hot_n, drop_partial_intraday=False)
    assert f_lag["ret_12m_1m_pct"] > 0.0 and f_lag["rs_12m_1m_pct"] < 0.0
    assert f_lag["dual_mom_12_1_pass"] is False

    # Short history leaves 12M-1M cleanly as None
    f_short = si.compute_continuous_factors(up_bars[:180], nifty_candles=flat_n[:180], drop_partial_intraday=False)
    assert f_short["ret_12m_1m_pct"] is None
    assert f_short["dual_mom_12_1_pass"] is None


