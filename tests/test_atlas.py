"""Unit tests for the Trendlyne Semantic Atlas & Parameter Ontology (Phase 1)."""

from __future__ import annotations

import config
from tl_tools.approved.stock_section import TTL_BY_SECTION
from tl_tools.core.atlas import (
    build_parameter_ontology,
    check_semantic_contradictions,
    format_semantic_prompt_rules,
    get_atlas_summary,
    is_bfsi_stock,
    load_atlas,
    load_ontology,
    lookup_param,
)
from tl_tools.core.verifier import verify_evaluation


def test_atlas_covers_all_configured_screeners_sections_and_alpha_feeds():
    atlas = load_atlas()
    feats = atlas["features"]
    for key in config.SCREENERS:
        assert key in feats, f"Screener {key} missing from trendlyne_atlas.json"
    for sec in TTL_BY_SECTION:
        assert sec in feats, f"Stock section {sec} missing from trendlyne_atlas.json"
    for alpha in (
        "participants_oi",
        "industry_results",
        "broker_actions",
        "discover_alerts",
        "group_insider",
        "equi_sector_breadth",
    ):
        assert alpha in feats, f"Alpha feed {alpha} missing from trendlyne_atlas.json"

    valid_states = set(atlas["lifecycle_states"])
    for fid, meta in feats.items():
        assert meta["lifecycle_state"] in valid_states, f"Invalid lifecycle_state on {fid}"
        assert meta["source_of_truth"], f"Missing source_of_truth on {fid}"
        assert meta["plan_tier"] in ("free", "basic", "pro"), f"Unexpected plan_tier on {fid}"


def test_ontology_covers_full_catalog_and_key_semantics():
    ont = load_ontology()
    assert ont["total_parameters"] == 1373
    assert len(ont["parameters"]) == 1373

    val = lookup_param("Trendlyne Valuation Score", ont)
    assert val is not None
    assert val["concept_group"] == "dvm_score"
    assert val["polarity"] == "higher_is_better"
    assert "HIGHER=CHEAPER" in val["semantic_note"]

    prev_dur = lookup_param("Prev Month Trendlyne Durability Score", ont)
    assert prev_dur is not None
    assert prev_dur["concept_group"] == "dvm_velocity"

    threats = lookup_param("SWOT Threats", ont)
    assert threats is not None and threats["polarity"] == "lower_is_better"

    neg_chk = lookup_param("TL Checklist Negative Score", ont)
    assert neg_chk is not None and neg_chk["polarity"] == "lower_is_better"

    gsm = lookup_param("GSM stage", ont)
    assert gsm is not None and gsm["null_trap"] is True

    sloan = lookup_param("Sloan Ratio", ont)
    assert sloan is not None and sloan["sector_scope"] == "non_bfsi"

    ic_post = lookup_param("Interest Coverage Post Tax Annual %", ont)
    assert ic_post is not None and ic_post["polarity"] == "higher_is_better"


def test_semantic_contradictions_catch_valuation_score_inversion_and_allow_qualified():
    bundle = {
        "metrics": {"Trendlyne Valuation Score": 32.8},
        "snapshot": {"sector": "Specialty Chemicals", "industry": "Chemicals"},
    }
    bad = check_semantic_contradictions("High-quality stock, cheap valuation 32.8 [screener]", bundle)
    assert any("Valuation Score polarity mismatch" in x for x in bad)

    # Honest qualified wording must NOT trigger a false positive
    ok = check_semantic_contradictions(
        "Valuation score 32.8 is expensive vs market, though below own historical PE [screener]",
        bundle,
    )
    assert ok == []

    # Inline detection even without metric dict entry
    inline_bad = check_semantic_contradictions("Attractive valuation; Valuation Score 30.3 cheap", {"metrics": {}, "snapshot": {}})
    assert any("polarity mismatch" in x for x in inline_bad)


def test_semantic_contradictions_catch_dvm_and_bfsi_misuse():
    bank_bundle = {
        "metrics": {
            "Trendlyne Durability Score": 80,
            "Trendlyne Momentum Score": 28,
        },
        "snapshot": {"sector": "Banking & Finance", "industry": "Public Sector Bank"},
    }
    assert is_bfsi_stock(bank_bundle) is True

    issues = check_semantic_contradictions(
        "Weak durability and strong momentum, but Debt-to-Equity ratio looks elevated",
        bank_bundle,
    )
    assert any("low durability" in x.lower() for x in issues)
    assert any("strong momentum" in x.lower() for x in issues)
    assert any("BFSI semantic rule violation" in x for x in issues)

    # Explicitly excluding non-BFSI metric must pass cleanly
    ok = check_semantic_contradictions(
        "Skip Debt-to-Equity (not applicable for banks); check GNPA and ROA instead",
        bank_bundle,
    )
    assert not any("BFSI semantic rule violation" in x for x in ok)


def test_verifier_integrates_semantic_guard_and_downgrades_actionable():
    ev = {
        "ticker": "TITAN",
        "conviction_score": 8,
        "recommended_action": "ADD_TO_WATCHLIST",
        "one_line_verdict": "Cheap valuation 30.3 leader [screener]",
        "bull_points": ["Durability 90 [screener]"],
        "bear_risks": ["Low volume [snapshot]"],
        "invalidation_price": 4500.0,
    }
    bundle = {
        "metrics": {"Trendlyne Valuation Score": 30.3, "Trendlyne Durability Score": 90},
        "snapshot": {
            "url": "https://trendlyne.com/equity/1390/TITAN/titan-company-ltd/",
            "sector": "Consumer Discretionary",
            "upstox_tech": {"ltp": 4776.0},
        },
        "red_flags": [],
    }
    updated, res = verify_evaluation(ev, bundle, executed_sources={"screener", "snapshot"})
    assert res["passed"] is False
    assert any("Valuation Score polarity mismatch" in c for c in res["contradictions"])
    assert res["action_downgraded"] is True
    assert updated["recommended_action"] == "ALERT_ONLY"


def test_prompt_rules_and_summary_bounded():
    a_rules = format_semantic_prompt_rules("analyst", max_chars=700)
    c_rules = format_semantic_prompt_rules("critic", max_chars=700)
    assert len(a_rules) <= 700 and "HIGHER=CHEAPER" in a_rules
    assert len(c_rules) <= 700 and "BFSI" in c_rules or "Banks" in c_rules

    summary = get_atlas_summary()
    assert summary["total_features"] >= 35
    assert summary["ontology_parameters"] == 1373
    assert summary["semantic_rules_count"] >= 5


def test_build_parameter_ontology_writes_valid_json(tmp_path):
    out_file = tmp_path / "ont.json"
    ont = build_parameter_ontology(output_path=out_file)
    assert out_file.is_file()
    assert ont["total_parameters"] == 1373
    assert ont["summary"]["null_trap_count"] == 3
