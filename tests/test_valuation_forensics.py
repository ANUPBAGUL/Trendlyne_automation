"""Phase 9 tests: deterministic valuation, forensics, signal-card & persistence wiring."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

import config
import graph
from tl_tools.approved import stock_section
from tl_tools.core import valuation
from tl_tools.core.journal import ResearchJournal
from tl_tools.core.signal_card import build_signal_card, format_signal_card_prompt
from tl_tools.core.verifier import verify_evaluation


def _bundle(**overrides):
    metrics = {
        "Stock": "Procter & Gamble Health",
        "Sector": "Healthcare",
        "Industry": "Pharmaceuticals",
        "Durability Score": 80.0,
        "Valuation Score": 35.17,
        "PE TTM": 24.81,
        "Industry PE TTM": 41.44,
        "ROE Ann  %": 62.32,
        "Industry ROE": 16.6,
        "ROCE Ann  %": 76.8,
        "Industry ROCE": 19.96,
        "Piotroski Score": 8.0,
        "Debt/Equity": 0.0,
        "Prom Pledge Qtr%": 0.0,
        "Sloan Ratio": 0.05,
        "Altman Zscore": 5.2,
        "PAT YoY Gr  FY%": 39.5,
        "PAT YoY Gr  Qtr%": 25.9,
        "Rev  Growth Ann  YoY %": 50.9,
        "Industry Net Profit Growth Qtr YoY %": -2.79,
        "Market Cap": 9423.48,
    }
    financials = {
        "annual_revenue_cr": 1425.0,
        "annual_pat_cr": 327.0,
        "quarterly_revenue_cr": 386.0,
        "quarterly_pat_cr": 112.0,
        "annual_revenue_yoy_pct": 50.9,
        "annual_pat_yoy_pct": 39.5,
        "revenue_yoy_pct": 17.1,
        "pat_yoy_pct": 25.9,
    }
    snapshot = {
        "url": "https://trendlyne.com/equity/858/PGHL/procter-gamble-health-ltd/",
        "snapshot_status": "ok",
        "upstox_tech": {"ltp": 5684.0},
        "financials_yoy": dict(financials),
        "shareholding": {"promoter_qoq_change": 0.0, "fii_qoq_change": 0.1, "mf_qoq_change": -0.16},
        "consensus_metrics": {"target_price": 7230.0, "upside_pct": 27.2, "rating": "BUY", "analyst_count": 6},
    }
    b = {
        "ticker": "PGHL",
        "metrics": metrics,
        "financials": financials,
        "snapshot": snapshot,
        "shareholding": {"promoter_qoq_change": 0.0, "fii_qoq_change": 0.1, "mf_qoq_change": -0.16},
        "consensus": {"target_price": 7230.0, "upside_pct": 27.2, "rating": "BUY", "analyst_count": 6},
        "red_flags": [],
        "classification": {"entry_timing": "WAIT", "track": "long_term", "quality_grade": "A"},
        "lenses": ["quality_compounder", "pead_earnings_inflection"],
        "scorecard_axes": {"quality": {"score": 70.0}, "valuation": {"score": 18.0}},
    }
    b.update(overrides)
    return b


def test_extract_fundamental_inputs_and_clean_forensics():
    inputs = valuation.extract_fundamental_inputs(_bundle())
    assert inputs["ltp"] == 5684.0
    assert inputs["pe_ttm"] == 24.81
    assert inputs["industry_pe"] == 41.44
    assert inputs["annual_pat_cr"] == 327.0
    assert inputs["quarterly_pat_cr"] == 112.0
    assert inputs["pat_growth_annual_pct"] == 39.5
    assert inputs["pat_growth_quarter_pct"] == 25.9
    assert inputs["sloan_ratio"] == 0.05
    assert inputs["altman_z"] == 5.2
    assert inputs["market_cap_cr"] == 9423.48

    f = valuation.compute_forensics(_bundle())
    assert f["status"] == "OK"
    assert f["coverage_pct"] >= 70.0
    codes = {x["code"] for x in f["flags"]}
    assert "FORENSIC_HIGH_LEVERAGE" not in codes
    assert "FORENSIC_ACCRUAL_RISK" not in codes
    assert "FORENSIC_ALTMAN_DISTRESS" not in codes
    assert "FORENSIC_HIGH_PROMOTER_PLEDGE" not in codes
    assert "FORENSIC_NEGATIVE_PROFIT" not in codes
    assert f["has_critical"] is False
    assert f["positive_checks"]
    assert any("Piotroski" in x for x in f["positive_checks"])
    # High ROE/ROCE is flagged as a reversion-risk warning, not silently celebrated.
    assert "FORENSIC_HIGH_ROE_REVERSION" in codes


def test_forensics_flags_accounting_leverage_distress_and_growth_risks():
    weak_bundle = _bundle(
        metrics={
            **_bundle()["metrics"],
            "Piotroski Score": 3.0,
            "Debt/Equity": 3.5,
            "Prom Pledge Qtr%": 30.0,
            "Sloan Ratio": 0.30,
            "Altman Zscore": 0.9,
            "ROE Ann  %": 2.0,
            "Industry ROE": 16.0,
            "ROCE Ann  %": 3.0,
            "Industry ROCE": 18.0,
        },
        financials={
            **_bundle()["financials"],
            "annual_revenue_yoy_pct": 15.0,
            "annual_pat_yoy_pct": -25.0,
            "pat_yoy_pct": -35.0,
            "annual_pat_cr": -10.0,
            "quarterly_pat_cr": -5.0,
        },
    )
    f = valuation.compute_forensics(weak_bundle)
    codes = {x["code"]: x["severity"] for x in f["flags"]}
    assert codes.get("FORENSIC_PIOTROSKI_WEAK") == "warning"
    assert codes.get("FORENSIC_HIGH_LEVERAGE") == "critical"
    assert codes.get("FORENSIC_HIGH_PROMOTER_PLEDGE") == "critical"
    assert codes.get("FORENSIC_ACCRUAL_RISK") == "critical"
    assert codes.get("FORENSIC_ALTMAN_DISTRESS") == "critical"
    assert codes.get("FORENSIC_NEGATIVE_PROFIT") == "critical"
    assert "FORENSIC_REVENUE_PROFIT_DIVERGENCE" in codes
    assert f["has_critical"] is True

    # BFSI high debt/equity is not flagged as corporate leverage risk (even without classification).
    bank = _bundle(
        metrics={**_bundle()["metrics"], "Sector": "Financial Services", "Industry": "Private Sector Banks", "Debt/Equity": 8.0, "Piotroski Score": 8.0},
        classification={"track": "long_term"},
    )
    bank_f = valuation.compute_forensics(bank)
    bank_flags = {x["code"] for x in bank_f["flags"]}
    assert "FORENSIC_HIGH_LEVERAGE" not in bank_flags
    assert bank_f["checks"]["leverage"] == "UNKNOWN"

    empty = valuation.compute_forensics({"ticker": "EMPTY"})
    assert empty["status"] == "INSUFFICIENT"
    assert empty["coverage_pct"] == 0.0 and empty["missing"]


def test_valuation_scenarios_peer_relative_reverse_growth_and_insufficient():
    v = valuation.compute_valuation(_bundle())
    assert v["status"] == "OK"
    assert v["method"] == "two_stage_earnings_multiple_scenarios"
    assert v["verdict"] in ("UNDERVALUED", "FAIRLY_VALUED", "OVERVALUED")
    assert v["confidence"] in ("HIGH", "MEDIUM", "LOW")
    assert [s["name"] for s in v["scenarios"]] == ["bear", "base", "bull"]
    probs = sum(s["probability_pct"] for s in v["scenarios"])
    assert probs == pytest.approx(100.0, abs=0.01)
    fair = {s["name"]: s["fair_value"] for s in v["scenarios"]}
    assert fair["bear"] < fair["base"] < fair["bull"]
    assert v["expected_value"] < fair["bull"] and v["expected_value"] > fair["bear"]
    expected_upside = round((v["expected_value"] / 5684.0 - 1.0) * 100.0, 2)
    assert v["expected_upside_pct"] == pytest.approx(expected_upside, abs=0.05)
    assert v["reverse_implied_growth_pct"] == pytest.approx(12.0 - 100.0 / 24.81, abs=0.05)
    assert v["peer_relative"]["pe_discount_pct"] == pytest.approx((1 - 24.81 / 41.44) * 100, abs=0.05)
    assert v["peer_relative"]["roe_spread_pp"] == pytest.approx(62.32 - 16.6, abs=0.05)
    assert v["peer_relative"]["pe_vs_industry"] == "DISCOUNT"
    assert v["peer_relative"]["quality_vs_industry"] == "ABOVE"
    assert v["base_growth_pct"] is not None and v["growth_gap_pp"] is not None
    assert any("FCF" in w or "DCF" in w for w in v["warnings"])
    assert v["coverage_pct"] > 0

    # Cheap + growth => undervalued; expensive + shrinking => overvalued.
    cheap = _bundle(
        metrics={**_bundle()["metrics"], "PE TTM": 8.0, "Industry PE TTM": 16.0, "PAT YoY Gr  FY%": 28.0, "PAT YoY Gr  Qtr%": 24.0, "ROE Ann  %": 24.0},
        financials={**_bundle()["financials"], "annual_pat_yoy_pct": 28.0, "pat_yoy_pct": 24.0},
        snapshot={"url": "https://trendlyne.com/equity/1/PGHL/x/", "snapshot_status": "ok", "upstox_tech": {"ltp": 100.0}},
    )
    v_cheap = valuation.compute_valuation(cheap)
    # With Mauboussin growth fade and zero base-case PE expansion, modest growth at
    # 8x sits honestly positive in PV excess (>0% above 12% cost of equity).
    assert v_cheap["expected_upside_pct"] > 5.0
    assert v_cheap["verdict"] in ("UNDERVALUED", "FAIRLY_VALUED")
    very_cheap = _bundle(
        metrics={**_bundle()["metrics"], "PE TTM": 10.0, "Industry PE TTM": 20.0, "PAT YoY Gr  FY%": 50.0, "PAT YoY Gr  Qtr%": 45.0, "ROE Ann  %": 28.0},
        financials={**_bundle()["financials"], "annual_pat_yoy_pct": 50.0, "pat_yoy_pct": 45.0},
        snapshot={"url": "https://trendlyne.com/equity/1/PGHL/x/", "snapshot_status": "ok", "upstox_tech": {"ltp": 100.0}},
    )
    v_very_cheap = valuation.compute_valuation(very_cheap)
    assert v_very_cheap["expected_upside_pct"] >= 15.0
    assert v_very_cheap["verdict"] in ("UNDERVALUED", "FAIRLY_VALUED")
    # Over a 3Y compounding horizon, the faded 24% grower at 10x (half industry PE) clears the 20% MoS bar
    v_3y = valuation.compute_valuation(very_cheap, horizon_years=3)
    assert v_3y["verdict"] == "UNDERVALUED" and v_3y["expected_upside_pct"] >= 20.0

    expensive = _bundle(
        metrics={**_bundle()["metrics"], "PE TTM": 60.0, "Industry PE TTM": 25.0, "PAT YoY Gr  FY%": -10.0, "PAT YoY Gr  Qtr%": -12.0},
        financials={**_bundle()["financials"], "annual_pat_yoy_pct": -10.0, "pat_yoy_pct": -12.0},
        snapshot={"url": "https://trendlyne.com/equity/1/PGHL/x/", "snapshot_status": "ok", "upstox_tech": {"ltp": 100.0}},
    )
    v_exp = valuation.compute_valuation(expensive)
    assert v_exp["verdict"] == "OVERVALUED" and v_exp["expected_upside_pct"] < 0

    empty = valuation.compute_valuation({"ticker": "EMPTY"})
    assert empty["status"] == "INSUFFICIENT" and empty["verdict"] == "INSUFFICIENT"
    assert empty["scenarios"] == [] and empty["missing"]

    # Negative earnings cannot be valued with an earnings-power model.
    neg = _bundle(financials={**_bundle()["financials"], "annual_pat_cr": -5.0, "quarterly_pat_cr": -2.0})
    v_neg = valuation.compute_valuation(neg)
    assert v_neg["status"] == "INSUFFICIENT" and "positive_earnings" in v_neg["missing"]
    assert any("NEGATIVE_EARNINGS" in w for w in v_neg["warnings"])

    # LTP+PE alone is sufficient for EPS anchor; annual PAT not required when PE computes EPS.
    pe_only = {
        "ticker": "PEONLY",
        "metrics": {"PE TTM": 15.0, "PAT YoY Gr  FY%": 12.0, "Market Cap": 1500.0},
        "snapshot": {"url": "https://trendlyne.com/equity/1/PEONLY/x/", "snapshot_status": "ok",
                     "upstox_tech": {"ltp": 150.0}},
    }
    v_pe = valuation.compute_valuation(pe_only)
    assert v_pe["status"] == "OK" and "annual_pat_cr" not in v_pe["missing"]

    # Malformed/extreme inputs never emit inf/NaN.
    extreme = {
        "ticker": "TINY", "metrics": {"PE TTM": 1e-320, "PAT YoY Gr  FY%": 1000000.0, "Market Cap": 1e300},
        "financials": {"annual_pat_cr": 1e300, "quarterly_pat_cr": 1e300, "annual_pat_yoy_pct": 1000000.0},
        "snapshot": {"url": "https://trendlyne.com/equity/1/TINY/x/", "snapshot_status": "ok",
                     "upstox_tech": {"ltp": 100.0}},
    }
    v_ext = valuation.compute_valuation(extreme)
    assert v_ext["status"] == "INSUFFICIENT"
    assert v_ext["expected_upside_pct"] is None and v_ext["scenarios"] == []
    assert json.dumps(v_ext, allow_nan=False)  # must be strict-JSON serializable

    # Annual-only growth must not be fabricated as quarterly growth.
    annual_only = _bundle(
        metrics={"PE TTM": 20.0, "PAT YoY Gr  FY%": 18.0, "Market Cap": 2000.0},
        financials={"annual_pat_yoy_pct": 18.0},
        snapshot={"url": "https://trendlyne.com/equity/1/PGHL/x/", "snapshot_status": "ok",
                  "upstox_tech": {"ltp": 100.0}},
    )
    ex = valuation.extract_fundamental_inputs(annual_only)
    assert ex["pat_growth_annual_pct"] == 18.0 and ex["pat_growth_quarter_pct"] is None


def test_fcff_dcf_math_and_fail_closed_inputs():
    res = valuation.compute_fcff_dcf(
        fcf_base_cr=100.0,
        shares_cr=10.0,
        wacc_pct=12.0,
        growth_stage1_pct=10.0,
        years=2,
        growth_terminal_pct=4.0,
        net_debt_cr=50.0,
    )
    assert res["status"] == "OK"
    w, g1, gt = 0.12, 0.10, 0.04
    pv1 = sum(100.0 * (1 + g1) ** t / (1 + w) ** t for t in (1, 2))
    tv = (100.0 * (1 + g1) ** 2 * (1 + gt)) / (w - gt)
    ev = pv1 + tv / (1 + w) ** 2
    expected_ps = (ev - 50.0) / 10.0
    assert res["enterprise_value_cr"] == pytest.approx(ev, abs=0.1)
    assert res["equity_value_cr"] == pytest.approx(ev - 50.0, abs=0.1)
    assert res["per_share"] == pytest.approx(expected_ps, abs=0.01)

    bad = valuation.compute_fcff_dcf(fcf_base_cr=100.0, shares_cr=10.0, wacc_pct=4.0, growth_terminal_pct=4.0)
    assert bad["status"] == "INSUFFICIENT" and bad["errors"]


def test_signal_card_verifier_and_report_wiring_for_valuation_forensics():
    b = _bundle()
    b["forensics"] = valuation.compute_forensics(b)
    b["valuation"] = valuation.compute_valuation(b)
    card = build_signal_card(b)
    assert card["valuation"]["verdict"] == b["valuation"]["verdict"]
    assert card["forensics"]["status"] == "OK"
    assert "valuation" in card["signals_used"] and "forensics" in card["signals_used"]
    prompt = format_signal_card_prompt(card)
    assert "VALUATION:" in prompt and "FORENSICS:" in prompt
    assert prompt.index("STOP/TARGET/R:R:") < prompt.index("VALUATION:") < prompt.index("BULL:")

    # Verifier accepts grounded [valuation] count when source is allowed, and flags otherwise.
    v = b["valuation"]
    ev = {
        "ticker": "PGHL",
        "conviction_score": 6,
        "bull_points": [f"Expected upside {v['expected_upside_pct']:.2f}% [valuation]"],
        "bear_risks": ["Valuation expensive [screener]"],
        "recommended_action": "TRACK_WAIT_FOR_ENTRY",
        "one_line_verdict": "Wait for technical confirmation.",
    }
    updated, res = verify_evaluation(ev, b, executed_sources={"screener", "valuation", "forensics"})
    assert res["unverified_numbers"] == [] and res["invalid_sources"] == []
    assert updated["recommended_action"] == "TRACK_WAIT_FOR_ENTRY"
    _, res_no_src = verify_evaluation(ev, b, executed_sources={"screener"})
    assert "valuation" in res_no_src["invalid_sources"]

    # Critical forensic flag hard-caps actionable radar picks to VERIFY_GAP.
    b_crit = dict(b)
    b_crit["forensics"] = {
        **b["forensics"],
        "has_critical": True,
        "flags": [
            {"code": "FORENSIC_ALTMAN_DISTRESS", "severity": "critical", "detail": "Z 0.9"}
        ],
    }
    updated_c, res_c = verify_evaluation(ev, b_crit, executed_sources={"screener", "valuation", "forensics"})
    assert res_c["action_downgraded"] is True
    assert updated_c["recommended_action"] == "VERIFY_GAP"
    assert any("FORENSIC_ALTMAN_DISTRESS" in r for r in res_c["gate_reasons"])

    # Critic DOWNGRADE_TO_WAIT must not mask a critical forensic cap (VERIFY_GAP stronger).
    updated_m, res_m = verify_evaluation(
        ev, b_crit, executed_sources={"screener", "valuation", "forensics"},
        critic_result={"entry_verdict": "DOWNGRADE_TO_WAIT"},
    )
    assert updated_m["recommended_action"] == "VERIFY_GAP" and res_m["action_downgraded"] is True

    # has_critical=True with stripped flags still fails closed.
    b_hc = dict(b)
    b_hc["forensics"] = {**b["forensics"], "has_critical": True, "flags": []}
    updated_hc, res_hc = verify_evaluation(ev, b_hc, executed_sources={"screener", "valuation", "forensics"})
    assert updated_hc["recommended_action"] == "VERIFY_GAP"
    assert any("has_critical_true" in r for r in res_hc["gate_reasons"])

    # Markdown report shows valuation/forensics lines.
    state = {
        "user_goal": "Test",
        "selected_screener": "quality_growth",
        "attempt": 1,
        "applied_filters": {},
        "evaluations": [
            {
                "ticker": "PGHL",
                "stock_name": "Procter & Gamble Health",
                "conviction_score": 6,
                "quality_grade": "A",
                "entry_timing": "WAIT",
                "track": "long_term",
                "recommended_action": "TRACK_WAIT_FOR_ENTRY",
                "one_line_verdict": "Wait for pullback.",
                "entry_zone": "5550-5620",
                "invalidation_price": 5404.83,
                "target_price": 7230.0,
                "size_tier": "NONE",
                "valuation": b["valuation"],
                "forensics": b["forensics"],
            }
        ],
        "verification_results": [],
        "proposed_actions": [],
    }
    md = graph.format_markdown_report(state)
    assert "**Valuation**:" in md
    assert "**Forensics**:" in md
    assert "UNDERVALUED" in md or "FAIRLY_VALUED" in md or "OVERVALUED" in md


def test_financials_parser_absolute_levels_and_legacy_backfill():
    txt = (
        "Quarterly Revenue Procter & Gamble Health Sep-2026 Quarterly Revenue is Rs 386 Cr which is growth of 17.1% YoY.\n"
        "Quarterly Net Profit Procter & Gamble Health Sep-2026 Quarterly Net Profit is Rs 112 Cr which is growth of 25.9% YoY.\n"
        "Annual Revenue Procter & Gamble Health Mar-2026 Annual Revenue is Rs 1,425 Cr which is growth of 50.9% YoY.\n"
        "Annual Net Profit Procter & Gamble Health Mar-2026 Annual Net Profit is Rs 327 Cr which is growth of 39.5% YoY.\n"
    )
    parsed = stock_section.parse_financials_text(txt)
    m = parsed["metrics"]
    assert m["quarterly_revenue_cr"] == 386.0
    assert m["quarterly_pat_cr"] == 112.0
    assert m["annual_revenue_cr"] == 1425.0
    assert m["annual_pat_cr"] == 327.0
    assert m["revenue_yoy_pct"] == 17.1 and m["annual_pat_yoy_pct"] == 39.5

    legacy = {
        "section": "financials",
        "status": "ok",
        "metrics": {"revenue_yoy_pct": 17.1},
        "highlights": txt.strip().splitlines(),
    }
    backfilled = stock_section.financials_to_metrics(legacy)
    assert backfilled["annual_revenue_cr"] == 1425.0
    assert backfilled["annual_pat_cr"] == 327.0
    snap, ok = graph._apply_section_data_to_snapshot({"ticker": "PGHL"}, "financials", legacy)
    assert ok is True and snap["financials_yoy"]["annual_pat_cr"] == 327.0

    # Negative/parenthesized loss lines are parsed, not silently dropped.
    loss = stock_section.parse_financials_text(
        "Annual Net Profit LossCo Mar-2026 Annual Net Profit is Rs -10 Cr which is growth of -120% YoY.\n"
        "Quarterly Net Profit LossCo Sep-2026 Quarterly Net Profit is Rs (5) Cr which is growth of -150% YoY."
    )
    assert loss["metrics"]["annual_pat_cr"] == -10.0
    assert loss["metrics"]["quarterly_pat_cr"] == -5.0


def test_journal_persists_valuation_and_forensics_json(tmp_path):
    db = tmp_path / "journal.db"
    # Old schema without new columns should migrate additively.
    with sqlite3.connect(db) as conn:
        conn.execute(
            """
            CREATE TABLE journal_entries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                thread_id TEXT NOT NULL,
                run_date TEXT NOT NULL,
                ticker TEXT NOT NULL,
                stock_name TEXT DEFAULT '',
                sector TEXT DEFAULT '',
                is_bfsi INTEGER DEFAULT 0,
                track TEXT DEFAULT 'long_term',
                regime TEXT DEFAULT 'NEUTRAL',
                ltp_at_call REAL,
                quality_grade TEXT DEFAULT '',
                entry_timing TEXT DEFAULT '',
                conviction_score INTEGER,
                action TEXT NOT NULL,
                thesis TEXT DEFAULT '',
                biggest_risk TEXT DEFAULT '',
                revisit_trigger TEXT DEFAULT '',
                trigger_rule_json TEXT DEFAULT '',
                critic_verdict TEXT DEFAULT '',
                critic_is_value_trap INTEGER DEFAULT 0,
                user_decision TEXT DEFAULT 'pending'
            )
            """
        )
        conn.commit()
    j = ResearchJournal(db)
    with sqlite3.connect(db) as conn:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(journal_entries)")}
    assert {"valuation_json", "forensics_json"}.issubset(cols)

    b = _bundle()
    v = valuation.compute_valuation(b)
    f = valuation.compute_forensics(b)
    eval_item = {
        "ticker": "PGHL",
        "stock_name": "Procter & Gamble Health",
        "sector": "Healthcare",
        "is_bfsi": False,
        "track": "long_term",
        "conviction_score": 6,
        "recommended_action": "TRACK_WAIT_FOR_ENTRY",
        "one_line_verdict": "Wait.",
        "biggest_risk": "Valuation",
        "entry_zone": "5550-5620",
        "invalidation_price": 5404.83,
        "target_price": 7230.0,
        "quant_score": 6,
        "quant_action": "TRACK_WAIT_FOR_ENTRY",
        "size_tier": "NONE",
        "valuation": v,
        "forensics": f,
    }
    state = {
        "selected_screener": "quality_growth",
        "market_regime": {"stance": "NEUTRAL"},
        "all_candidates": [{"ticker": "PGHL", "Stock": "Procter & Gamble Health", "LTP": 5684.0}],
        "all_snapshots": [{"ticker": "PGHL", "snapshot_status": "ok"}],
        "evaluations": [eval_item],
        "verification_results": [{"ticker": "PGHL", "passed": True, "action_downgraded": False, "gate_reasons": []}],
        "llm_usage": {},
    }
    assert graph.persist_journal_from_state("phase9_test", state, "pending", journal_store=j) == 1
    with sqlite3.connect(db) as conn:
        conn.row_factory = sqlite3.Row
        row = dict(conn.execute("SELECT * FROM journal_entries WHERE thread_id='phase9_test'").fetchone())
    saved_v = json.loads(row["valuation_json"])
    saved_f = json.loads(row["forensics_json"])
    assert saved_v["verdict"] == v["verdict"]
    assert saved_f["status"] == f["status"]
    assert saved_f["flags"] == f["flags"]


def test_forensics_cfo_conversion_and_bfsi_exemption():
    # Strong cash conversion (CFO / PAT = 1.07x)
    strong = valuation.compute_forensics(_bundle(metrics={**_bundle()["metrics"], "Cash from Operating Activity Annual": 350.0}))
    assert strong["cfo_to_pat"] == 1.07
    assert strong["checks"]["accruals"] == "PASS"
    assert any("CFO/PAT 1.07x" in p for p in strong["positive_checks"])

    # Weak cash conversion (CFO / PAT = 0.31x)
    weak = valuation.compute_forensics(_bundle(metrics={**_bundle()["metrics"], "Cash from Operating Activity Annual": 100.0}))
    assert weak["cfo_to_pat"] == 0.31
    assert any(fl["code"] == "FORENSIC_LOW_CFO_CONVERSION" and fl["severity"] == "warning" for fl in weak["flags"])
    assert weak["checks"]["accruals"] == "WARN"

    # Negative CFO vs positive PAT (critical when < -0.5 * PAT)
    neg_crit = valuation.compute_forensics(_bundle(metrics={**_bundle()["metrics"], "Cash from Operating Activity Annual": -200.0}))
    assert any(fl["code"] == "FORENSIC_CFO_NEGATIVE_VS_PAT" and fl["severity"] == "critical" for fl in neg_crit["flags"])
    assert neg_crit["has_critical"] is True

    # Negative CFO without annual PAT -> warning only
    no_pat_bundle = _bundle(
        metrics={**_bundle()["metrics"], "Cash from Operating Activity Annual": -50.0},
        financials={**_bundle()["financials"], "annual_pat_cr": None},
        snapshot={**_bundle()["snapshot"], "financials_yoy": {**_bundle()["financials"], "annual_pat_cr": None}},
    )
    neg_no_pat = valuation.compute_forensics(no_pat_bundle)
    assert any(fl["code"] == "FORENSIC_NEGATIVE_CFO" and fl["severity"] == "warning" for fl in neg_no_pat["flags"])

    # Trendlyne live CSV abbreviates CFO header as 'Cash from Operating Act  Ann '
    abbr = valuation.compute_forensics(_bundle(metrics={**_bundle()["metrics"], "Cash from Operating Act  Ann ": 350.0}))
    assert abbr["cfo_to_pat"] == 1.07
    assert abbr["checks"]["accruals"] == "PASS"

    # BFSI is exempt from CFO accrual flags
    bank_bundle = _bundle(
        metrics={**_bundle()["metrics"], "Sector": "Banking", "Industry": "Private Sector Bank", "Cash from Operating Activity Annual": -5000.0},
        is_bfsi=True,
    )
    bank_f = valuation.compute_forensics(bank_bundle)
    assert not any(fl["code"].startswith("FORENSIC_CFO") or fl["code"] == "FORENSIC_NEGATIVE_CFO" for fl in bank_f["flags"])
    assert bank_f["cfo_to_pat"] is None

