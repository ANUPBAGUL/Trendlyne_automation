"""Offline tests for multi-axis sector-relative evidence scorecard."""

from __future__ import annotations

from tl_tools.core import evidence_scorecard as esc


def _ev(ticker, sector, feats, *, flags=None, sources=None, catalysts=None):
    return {
        "ticker": ticker,
        "sector": sector,
        "industry": sector,
        "features": feats,
        "flags": flags or [],
        "sources": sources if sources is not None else ["screener"],
        "catalysts": catalysts or [],
    }


def _rows(evs):
    return [{"ticker": e["ticker"], "sector": e["sector"], "NSE Code": e["ticker"]} for e in evs]


def test_sector_vs_blend_vs_pool_basis_and_peer_count():
    # Sector A: 6 peers => pure sector; Sector B: 3 peers => sector_blend; Sector C: 1 => pool
    evs = []
    for i in range(6):
        evs.append(_ev(f"A{i}", "SECTORA", {"durability": 60 + i, "roe": 10 + i}))
    for i in range(3):
        evs.append(_ev(f"B{i}", "SECTORB", {"durability": 50 + i * 5, "roe": 8 + i}))
    evs.append(_ev("C0", "SECTORC", {"durability": 70, "roe": 20}))
    res = esc.assess_candidates(_rows(evs), evidence_by_ticker={e["ticker"]: e for e in evs})
    assert res["errors"] == []
    a = res["stocks"]["A5"]["axes"]["quality"]["components"]["durability"]
    assert a["basis"] == "sector" and a["peer_count"] == 6
    b = res["stocks"]["B2"]["axes"]["quality"]["components"]["durability"]
    assert b["basis"] == "sector_blend" and b["peer_count"] == 3
    c = res["stocks"]["C0"]["axes"]["quality"]["components"]["durability"]
    assert c["basis"] == "pool" and c["peer_count"] == 10
    assert "action" not in res["stocks"]["A5"]


def test_missing_data_shrinks_axis_and_composite():
    # 20% coverage ticker vs full-data ticker
    evs = [_ev(f"F{i}", "S1", {
        "durability": 80, "roe": 20, "roce": 25, "piotroski": 8,
        "debt_equity": 0.2, "promoter_pledge": 0, "valuation_score": 55,
        "pe_ttm": 20, "pe_5y": 25, "industry_pe": 22, "pat_qtr_yoy": 20,
        "pat_fy_yoy": 15, "rev_yoy": 12, "opm_change": 1.0, "ocf_yoy": 18,
        "momentum_score": 70, "rs_1m": 4, "pct_vs_dma50": 3, "pct_vs_dma200": 8,
        "atr_14_pct": 2.0, "avg_tv_cr_20d": 100.0,
    }) for i in range(5)]
    evs.append(_ev("LOW", "S1", {"durability": 95}))
    res = esc.assess_candidates(_rows(evs), evidence_by_ticker={e["ticker"]: e for e in evs})
    low = res["stocks"]["LOW"]
    assert low["confidence"] == "LOW"
    # with only 1/7 quality components (availability-aware) score shrinks close to 50
    q = low["axes"]["quality"]["score"]
    assert q is not None and abs(q - 50.0) < 8.0
    # composite None if overall coverage <35% or fewer than 3 axes
    assert low["composite_score"] is None
    full = res["stocks"]["F0"]
    assert full["confidence"] in ("MEDIUM", "HIGH")
    assert full["axes"]["quality"]["score"] is not None


def test_negative_pe_and_qoq_alias_regression():
    evs = [
        _ev("LOSS", "S1", {"pe_ttm": -40, "valuation_score": 50}),
        _ev("QOQONLY", "S1", {"Net Profit QoQ Growth %": 30, "PAT YoY Gr Qtr%": None}),
        _ev("OK", "S1", {"pe_ttm": 18, "pe_5y": 30, "valuation_score": 60}),
    ]
    res = esc.assess_candidates(_rows(evs), evidence_by_ticker={e["ticker"]: e for e in evs})
    loss_v = res["stocks"]["LOSS"]["axes"]["valuation"]["components"]
    assert "pe_ttm" not in loss_v
    # QoQ alias not read as YoY
    qoq = res["stocks"]["QOQONLY"]["axes"]["growth"]["components"]
    assert "pat_qtr_yoy" not in qoq
    ok = res["stocks"]["OK"]["axes"]["valuation"]["components"]
    assert "pe_ttm" in ok and "pe_vs_history" in ok and "pe_vs_industry" not in ok


def test_bfsi_excludes_debt_components():
    bank = _ev("BANK", "BANKING", {"durability": 70, "roe": 16, "roce": 14, "debt_equity": 8.0, "piotroski": 4, "ocf_yoy": -20})
    nonbank = _ev("MFG", "CAPITAL GOODS", {"durability": 70, "roe": 16, "roce": 14, "debt_equity": 0.3, "piotroski": 7, "ocf_yoy": 20})
    res = esc.assess_candidates(_rows([bank, nonbank]), evidence_by_ticker={bank["ticker"]: bank, nonbank["ticker"]: nonbank})
    bq = res["stocks"]["BANK"]["axes"]["quality"]
    assert "debt_equity" in bq["excluded_components"]
    assert "debt_equity" not in bq["components"]
    mg = res["stocks"]["MFG"]["axes"]["quality"]
    assert "debt_equity" in mg["components"]


def test_narrative_zero_vs_missing_and_axis_conflicts():
    # fetched feeds with zero catalysts -> real zero component
    zero = _ev("ZERO", "S1", {"catalyst_count": 0, "catalyst_risk_count": 0}, sources=["screener", "market_events"])
    missing = _ev("MISS", "S1", {"durability": 80}, sources=["screener"])
    res = esc.assess_candidates(_rows([zero, missing]), evidence_by_ticker={zero["ticker"]: zero, missing["ticker"]: missing})
    zc = res["stocks"]["ZERO"]["axes"]["narrative"]["components"]
    assert "positive_catalysts" in zc
    mc = res["stocks"]["MISS"]["axes"]["narrative"]["components"]
    assert "positive_catalysts" not in mc

    # conflict: high valuation percentile, low quality; high momentum low flow
    conflict = _ev("CONF", "S1", {
        "durability": 30, "roe": 4, "valuation_score": 95, "pe_ttm": 8, "pe_5y": 30,
        "momentum_score": 95, "rs_1m": 15, "pct_vs_dma50": 10, "delivery_chg_pp": -5,
    })
    others = [_ev(f"O{i}", "S1", {"durability": 85, "roe": 25, "roce": 28, "valuation_score": 45, "pe_ttm": 30, "pe_5y": 30, "momentum_score": 40, "rs_1m": -2, "pct_vs_dma50": -2, "delivery_chg_pp": 6}) for i in range(5)]
    res2 = esc.assess_candidates(_rows([conflict] + others), evidence_by_ticker={e["ticker"]: e for e in [conflict] + others})
    codes = {c["code"] for c in res2["stocks"]["CONF"]["axis_conflicts"]}
    assert "VALUE_HIGH_QUALITY_LOW" in codes
    assert "MOMENTUM_HIGH_FLOW_LOW" in codes


def test_not_exported_components_and_legacy_bundle_fallback():
    evs = [_ev("X", "S1", {"durability": 80, "roe": 20}), _ev("Y", "S1", {"durability": 70, "roe": 15})]
    res = esc.assess_candidates(_rows(evs), evidence_by_ticker={e["ticker"]: e for e in evs})
    assert any(x.startswith("valuation.") for x in res["not_exported_components"])
    # availability-aware denominator: quality has 2 exported components (durability, roe), so full coverage = 100%
    assert res["stocks"]["X"]["axes"]["quality"]["coverage_pct"] == 100.0

    # legacy bundle-shaped context still produces momentum/risk scores
    row = {"ticker": "LEG", "NSE Code": "LEG", "Durability Score": 80, "ROE Annual %": 20}
    ctx = {
        "snapshot": {"upstox_tech": {"ltp": 100, "rs_vs_nifty_1m": 4.0, "pct_vs_dma50": 3.0, "pct_vs_dma200": 8.0, "atr_14_pct": 2.0, "avg_tv_cr_20d": 50.0}},
        "red_flags": [{"code": "SECTOR_HEADWIND", "severity": "warning"}],
        "sources": ["screener", "upstox"],
    }
    res3 = esc.assess_candidates([row], context_by_ticker={"LEG": ctx})
    leg = res3["stocks"]["LEG"]
    assert leg["axes"]["momentum"]["score"] is not None
    assert leg["axes"]["risk"]["score"] is not None
    assert "action" not in leg
