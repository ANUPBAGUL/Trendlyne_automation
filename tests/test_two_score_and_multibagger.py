"""Offline tests for Two-Score separation, Multibagger profile, sleeve hurdles,
consensus-as-reference, and curated core-universe hard-block cooldowns.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date
from pathlib import Path

import config
from tl_tools.core import scoring, universe


def _compounder_bundle(*, rsi=29.0, pct50=-12.0, pct200=-6.0, rs1m=-7.0, mom=32.0, flags=None, mcap=3500.0, entry_timing="WAIT"):
    return {
        "metrics": {
            "Durability Score": 85,
            "Valuation Score": 65,
            "Momentum Score": mom,
            "PE TTM": 24.0,
            "ROE Annual %": 22.0,
            "ROCE Annual %": 25.0,
            "Revenue YoY Growth %": 20.0,
            "Net Profit YoY Growth %": 28.0,
            "Debt/Equity": 0.15,
            "Prom Pledge Qtr%": 0.0,
            "Piotroski Score": 8.0,
            "Market Cap": mcap,
        },
        "snapshot": {
            "upstox_tech": {
                "ltp": 500.0,
                "pct_vs_dma50": pct50,
                "pct_vs_dma200": pct200,
                "rsi_14": rsi,
                "rs_vs_nifty_1m": rs1m,
                "vol_ratio_20d": 1.1,
                "atr_14_pct": 2.5,
                "avg_tv_cr_20d": 12.0,
                "high_52w": 620.0,
            }
        },
        "consensus": {"target_price": 700.0},
        "valuation": {"status": "OK", "verdict": "UNDERVALUED", "scenarios": [{"name": "base", "fair_value": 640.0}]},
        "forensics": {"status": "OK", "has_critical": False, "flags": []},
        "red_flags": list(flags or []),
        "classification": {"entry_timing": entry_timing, "track": "long_term"},
    }


def test_business_and_timing_scores_are_orthogonal():
    b_calm = _compounder_bundle(rsi=58.0, pct50=4.0, pct200=12.0, rs1m=6.0, mom=75.0, entry_timing="READY")
    b_drop = _compounder_bundle(
        rsi=27.0, pct50=-15.0, pct200=-10.0, rs1m=-9.0, mom=28.0,
        flags=[{"code": "FALLING_KNIFE", "severity": "warning"}],
    )
    bs_calm = scoring.compute_business_score(b_calm)
    bs_drop = scoring.compute_business_score(b_drop)
    assert bs_calm["score"] == bs_drop["score"]
    assert bs_calm["ownable"] is True and bs_drop["ownable"] is True

    ts_calm = scoring.compute_timing_score(b_calm, regime={"stance": "RISK_ON"})
    ts_drop = scoring.compute_timing_score(b_drop, regime={"stance": "RISK_OFF"})
    assert ts_calm["label"] == "READY"
    assert ts_drop["label"] == "BROKEN"
    assert ts_calm["score"] > ts_drop["score"] + 40

    # Timing ignores ROE/ROCE/PE completely
    b_weak_biz = json.loads(json.dumps(b_calm))
    b_weak_biz["metrics"].update({"ROE Annual %": 4.0, "ROCE Annual %": 5.0, "PE TTM": 95.0, "Durability Score": 30})
    assert scoring.compute_timing_score(b_weak_biz)["score"] == scoring.compute_timing_score(b_calm)["score"]


def test_grade_a_pullback_lands_in_core_watch_not_skip():
    b = _compounder_bundle(
        rsi=28.0, pct50=-12.0, pct200=-5.0, rs1m=-8.0, mom=30.0,
        flags=[{"code": "BEARISH_MOMENTUM", "severity": "warning"}],
    )
    q = scoring.compute_quant_score(b, regime={"stance": "NEUTRAL"}, horizon="long_term")
    assert q["two_score_bucket"] == "CORE_WATCH"
    assert q["business_ownable"] is True
    assert q["quant_action"] == "TRACK_WAIT_FOR_ENTRY"  # Never SKIPped!


def test_weak_business_strong_trend_is_tactical_swing_only():
    b = _compounder_bundle(rsi=58.0, pct50=5.0, pct200=12.0, rs1m=6.0, mom=76.0, entry_timing="READY")
    b["metrics"].update({"Durability Score": 32, "ROE Annual %": 5.0, "ROCE Annual %": 6.0, "PE TTM": 90.0, "Valuation Score": 22})
    b["valuation"] = {"status": "OK", "verdict": "OVERVALUED"}
    q = scoring.compute_quant_score(b, regime={"stance": "RISK_ON"}, horizon="long_term")
    assert q["two_score_bucket"] == "TACTICAL_SWING_ONLY"
    assert q["business_ownable"] is False


def test_multibagger_profile_seed_vs_blockers():
    seed = scoring.assess_multibagger_profile(_compounder_bundle(mcap=3500.0))
    assert seed["candidate"] is True
    assert seed["tier"] == "HIGH_CONVICTION_SEED"
    assert "Base-rate warning" in seed["caveat"]

    # Mega-cap is NOT tagged as high-runway multibagger seed
    mega = scoring.assess_multibagger_profile(_compounder_bundle(mcap=250000.0))
    assert "mega_cap_lower_runway" in mega["failed_criteria"]
    assert mega["candidate"] is False

    # Critical accrual risk immediately disqualifies (like 534535)
    accr = _compounder_bundle(mcap=2000.0)
    accr["forensics"] = {"status": "OK", "has_critical": True, "flags": [{"code": "FORENSIC_ACCRUAL_RISK", "severity": "critical"}]}
    bad = scoring.assess_multibagger_profile(accr)
    assert bad["candidate"] is False
    assert "HARD_BLOCKER" in bad["failed_criteria"]


def test_sleeve_hurdles_and_horizon_profiles():
    assert config.HORIZON_PROFILES["event_1d"]["preferred_screeners"]
    ev_1d = scoring.evaluate_sleeve_hurdle("event_1d", avg_tv_cr_20d=50.0, rr_ratio=5.0, regime_stance="RISK_ON")
    assert ev_1d["diagnostic_only"] is True
    assert ev_1d["passed"] is False

    sw_fail = scoring.evaluate_sleeve_hurdle("swing_1w", avg_tv_cr_20d=4.0, rr_ratio=1.8, regime_stance="NEUTRAL")
    assert sw_fail["passed"] is False
    assert any("regime_NEUTRAL_blocked" in x for x in sw_fail["failures"])
    assert any("adv_4.00Cr<min_10Cr" in x for x in sw_fail["failures"])
    assert any("rr_1.80<min_2.5" in x for x in sw_fail["failures"])

    lt_ok = scoring.evaluate_sleeve_hurdle("long_term", avg_tv_cr_20d=3.0, rr_ratio=1.6, regime_stance="RISK_OFF")
    assert lt_ok["passed"] is True


def test_core_universe_and_hard_block_cooldowns(tmp_path: Path):
    db = tmp_path / "journal.db"
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE journal_entries ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, ticker TEXT, stock_name TEXT, sector TEXT, "
        "run_date TEXT, quality_grade TEXT, quant_score INTEGER, conviction_score INTEGER, "
        "action TEXT, ltp_at_call REAL, entry_timing TEXT, red_flags_json TEXT, forensics_json TEXT)"
    )
    conn.executemany(
        "INSERT INTO journal_entries (ticker, stock_name, sector, run_date, quality_grade, quant_score, conviction_score, action, ltp_at_call, entry_timing, red_flags_json, forensics_json) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("GOODCO", "Good Co", "IT", "2026-12-28", "A", 7, 7, "TRACK_WAIT_FOR_ENTRY", 500.0, "WAIT", "[]", "{}"),
            ("PASUPTAC", "Pasupati", "Textiles", "2026-12-29", "A", 3, 3, "SKIP", 56.5, "FALLING_KNIFE", json.dumps([{"code": "LOW_LIQUIDITY"}]), "{}"),
            ("534535", "String Meta", "IT", "2026-12-29", "A", 7, 6, "VERIFY_GAP", 7.0, "WAIT", "[]", json.dumps({"flags": [{"code": "FORENSIC_ACCRUAL_RISK"}]})),
            ("OLDLOW", "Old Low", "Auto", "2026-11-01", "A", 4, 4, "SKIP", 100.0, "WAIT", json.dumps([{"code": "LOW_LIQUIDITY"}]), "{}"),
        ],
    )
    conn.commit()
    conn.close()

    cd = universe.get_hard_block_cooldowns(db, days=14, as_of=date(2026, 12, 30))
    assert "PASUPTAC" in cd and "534535" in cd
    assert "OLDLOW" not in cd  # older than 14 days
    assert "GOODCO" not in cd

    core = universe.build_core_universe(db, max_size=30, cooldown_days=14, as_of=date(2026, 12, 30))
    assert [r["ticker"] for r in core] == ["GOODCO", "OLDLOW"]
