"""Unit tests for continuous sector-neutral PEAD & factor ranker (tl_tools/core/pead_ranker.py)."""

from __future__ import annotations

from tl_tools.core.pead_ranker import rank_pead_universe


def _cand(tk, sector="Healthcare", pat=20.0, rev=15.0, roe=20.0, roce=22.0, dur=75.0, de=0.2, val=60.0, pe=20.0):
    return {
        "ticker": tk,
        "Stock Name": f"{tk} Ltd",
        "Sector": sector,
        "Net Profit YoY Growth %": pat,
        "Revenue YoY Growth %": rev,
        "ROE Annual %": roe,
        "ROCE Annual %": roce,
        "Durability Score": dur,
        "Debt to Equity": de,
        "Valuation Score": val,
        "PE TTM": pe,
    }


def test_ranks_strong_beat_liquid_winner_above_weak_and_excludes_asm_illiquid():
    pool = [
        _cand("LEADER", sector="Healthcare", pat=60, rev=30, roe=28, roce=30, dur=90, val=70, pe=18),
        _cand("LAGGARD", sector="FMCG", pat=-10, rev=2, roe=12, roce=14, dur=50, val=30, pe=55),
        _cand("ASMTICK", sector="Metals", pat=200, rev=80, roe=35, roce=40, dur=95, val=80, pe=10),
        _cand("THINTICK", sector="Chemicals", pat=150, rev=60, roe=30, roce=35, dur=90, val=75, pe=12),
    ]
    tech = {
        "LEADER": {"avg_tv_cr_20d": 12.0, "rs_vs_nifty_3m": 15.0, "rs_vs_nifty_1m": 5.0, "ret_3m_pct": 18.0, "ret_1m_pct": 4.0, "pct_vs_dma200": 14.0},
        "LAGGARD": {"avg_tv_cr_20d": 20.0, "rs_vs_nifty_3m": -12.0, "rs_vs_nifty_1m": -6.0, "ret_3m_pct": -10.0, "ret_1m_pct": -4.0, "pct_vs_dma200": -8.0},
        "THINTICK": {"avg_tv_cr_20d": 0.8, "rs_vs_nifty_3m": 20.0},
    }
    rapid = {
        "items": [
            {"ticker": "LEADER", "pat_yoy_pct": 65.0, "rev_yoy_pct": 32.0, "opm_yoy_pct": 3.5, "verdict": "STRONG_BEAT"},
            {"ticker": "LAGGARD", "pat_yoy_pct": -22.0, "rev_yoy_pct": -12.0, "verdict": "WEAK_RESULT"},
        ]
    }
    sec_rot = [
        {"sector": "PHARMA", "ret_1m_pct": 8.7},
        {"sector": "FMCG", "ret_1m_pct": -5.1},
    ]
    asm = {"status": "ok", "by_ticker": {"ASMTICK": {"term": "Long Term", "stage": "Stage I"}}}

    ranked = rank_pead_universe(
        pool,
        tech_by_ticker=tech,
        rapid_results=rapid,
        sector_rotation=sec_rot,
        asm_data=asm,
        min_adv_cr=3.0,
    )
    assert [r["ticker"] for r in ranked] == ["LEADER", "LAGGARD"]
    assert ranked[0]["pead_score"] > ranked[1]["pead_score"]
    assert ranked[0]["rapid_verdict"] == "STRONG_BEAT"
    assert ranked[0]["sector_tailwind"] > 0
    assert ranked[1]["sector_tailwind"] < 0
    assert ranked[0]["factor_coverage_pct"] == 100.0


def test_include_excluded_keeps_audit_reasons():
    pool = [_cand("OK", pat=20), _cand("SPLIT", pat=200)]
    tech = {"OK": {"avg_tv_cr_20d": 5.0}, "SPLIT": {"avg_tv_cr_20d": 10.0, "corp_action_suspect": True}}
    ranked = rank_pead_universe(pool, tech_by_ticker=tech, include_excluded=True)
    assert ranked[0]["ticker"] == "OK"
    assert ranked[1]["ticker"] == "SPLIT"
    assert ranked[1]["investable"] is False
    assert ranked[1]["exclude_reason"] == "CORP_ACTION_SUSPECT"


def test_sector_neutral_blending_with_three_peers():
    pool = [
        _cand("P1", sector="Pharma", pat=80, rev=40),
        _cand("P2", sector="Pharma", pat=40, rev=20),
        _cand("P3", sector="Pharma", pat=10, rev=5),
        _cand("C1", sector="Chemicals", pat=15, rev=10),
    ]
    ranked = rank_pead_universe(pool)
    by_t = {r["ticker"]: r for r in ranked}
    assert by_t["P1"]["pead_score"] > by_t["P2"]["pead_score"] > by_t["P3"]["pead_score"]
    # Best-in-sector P1 clearly beats weak P3 despite same sector
    assert by_t["P1"]["z_earnings"] > by_t["P3"]["z_earnings"]


def test_handles_empty_and_missing_data_honestly():
    assert rank_pead_universe([]) == []
    ranked = rank_pead_universe([{"ticker": "ONLYONE"}])
    assert len(ranked) == 1
    assert ranked[0]["factor_coverage_pct"] == 0.0
    assert ranked[0]["pead_score"] == 50.0


def test_real_trendlyne_csv_aliases_populated():
    rows = [
        {
            "NSE Code": "SPORTKING",
            "Stock": "Sportking",
            "Durability Score": "95",
            "PAT YoY Gr  Qtr%": "240.89",
            "Industry Net Profit Growth Qtr YoY %": "114.27",
            "ROE Ann  %": "10.72",
            "ROCE Ann  %": "14.18",
            "PE TTM": "12.52",
            "PE 5Yr Average": "20.0",
            "Piotroski Score": "9",
            "Debt/Equity": "0.41",
            "Valuation Score": "58.5",
            "Returns vs Sector month%": "12.4",
            "Momentum Score": "74",
            "Prev Month TL Momentum Score": "58",
        },
        {
            "NSE Code": "WEAKCO",
            "Stock": "WeakCo",
            "Durability Score": "55",
            "PAT YoY Gr  Qtr%": "-15.0",
            "Industry Net Profit Growth Qtr YoY %": "20.0",
            "ROE Ann  %": "8.0",
            "ROCE Ann  %": "9.0",
            "PE TTM": "45.0",
            "PE 5Yr Average": "30.0",
            "Piotroski Score": "4",
            "Debt/Equity": "1.6",
            "Valuation Score": "30.0",
            "Returns vs Sector month%": "-6.0",
            "Momentum Score": "38",
            "Prev Month TL Momentum Score": "52",
        },
    ]
    ranked = rank_pead_universe(rows)
    assert [r["ticker"] for r in ranked] == ["SPORTKING", "WEAKCO"]
    top = ranked[0]
    assert top["factor_coverage_pct"] == 100.0
    assert top["z_earnings"] is not None and top["z_earnings"] > 0
    assert top["z_momentum"] is not None and top["z_momentum"] > 0
    assert top["z_value"] is not None and top["z_value"] > 0
