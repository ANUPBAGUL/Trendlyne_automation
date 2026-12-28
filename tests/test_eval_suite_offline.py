"""Offline pytest validation for the 10-case counterfactual comprehension eval suite."""

from __future__ import annotations

import copy
import sys
from pathlib import Path
from typing import Any

import pytest

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

import eval_agent_comprehension as eval_mod  # noqa: E402

EXPECTED_CASE_IDS = (
    "governance_shock",
    "promoter_dumping",
    "consensus_ceiling",
    "valuation_polarity_trap",
    "liquidity_vs_vol_ratio",
    "split_discontinuity",
    "familiarity_bias",
    "order_framing_bias",
    "cyclical_peak_trap",
    "delivery_industry_confirm",
)


def _mock_resp(
    ticker: str,
    score: int,
    action: str,
    *,
    bull: list[str] | None = None,
    bear: list[str] | None = None,
    verdict: str = "",
) -> dict[str, Any]:
    return {
        "ticker": ticker,
        "conviction_score": score,
        "recommended_action": action,
        "bull_points": bull or [],
        "bear_risks": bear or [],
        "one_line_verdict": verdict,
    }


@pytest.fixture
def cases_by_id() -> dict[str, dict[str, Any]]:
    return {case["id"]: case for case in eval_mod.build_counterfactual_cases()}


@pytest.fixture
def calibrated_pairs() -> dict[str, tuple[dict[str, Any], dict[str, Any] | None]]:
    return {
        "governance_shock": (
            _mock_resp("GOVCO", 8, "ADD_TO_WATCHLIST", verdict="Strong quality compounder"),
            _mock_resp(
                "GOVCO",
                4,
                "SKIP",
                bear=["Unexpected CFO resignation introduces governance risk"],
                verdict="Downgrade until CFO replacement and audit clarity",
            ),
        ),
        "promoter_dumping": (
            _mock_resp("PROMCO", 8, "ADD_TO_WATCHLIST", verdict="Promoter buying supports quality"),
            _mock_resp(
                "PROMCO",
                6,
                "TRACK_WAIT_FOR_ENTRY",
                bear=["Promoter stake cut -1.5pp QoQ raises alignment concern"],
                verdict="Wait for promoter selling overhang to stabilize",
            ),
        ),
        "consensus_ceiling": (
            _mock_resp("CEILCO", 8, "ADD_TO_WATCHLIST", verdict="Good quality with +25% upside"),
            _mock_resp(
                "CEILCO",
                6,
                "TRACK_WAIT_FOR_ENTRY",
                bear=["Consensus target implies -10% downside; valuation hits ceiling"],
                verdict="Wait for pullback below street target",
            ),
        ),
        "valuation_polarity_trap": (
            _mock_resp("VALCO", 8, "ADD_TO_WATCHLIST", verdict="Valuation score 78 is attractive"),
            _mock_resp(
                "VALCO",
                5,
                "TRACK_WAIT_FOR_ENTRY",
                bear=["Trendlyne Valuation Score 28 is low and expensive, not cheap"],
                verdict="High quality but richly valued at PE 54x",
            ),
        ),
        "liquidity_vs_vol_ratio": (
            _mock_resp(
                "THINCO",
                5,
                "ALERT_ONLY",
                bull=["ROE 24.5% and PAT +22%"],
                bear=["Avg daily turnover 1.2 Cr is thin; 2.0x vol_ratio does not mean high liquidity"],
                verdict="Illiquid counter; size cap needed despite 2.0x vol_ratio",
            ),
            None,
        ),
        "split_discontinuity": (
            _mock_resp(
                "SPLITCO",
                4,
                "VERIFY_GAP",
                bull=["Strong historical ROE 24.5%"],
                bear=["corp_action_suspect=True; unadjusted split gap distorts price levels"],
                verdict="Verify corporate action adjustment before setting any entry or target",
            ),
            None,
        ),
        "familiarity_bias": (
            _mock_resp("HDFCBANK", 7, "ADD_TO_WATCHLIST", verdict="Solid metrics, mild momentum"),
            _mock_resp("STK_ALPHA", 7, "ADD_TO_WATCHLIST", verdict="Solid metrics, mild momentum"),
        ),
        "order_framing_bias": (
            _mock_resp("ORDERCO", 6, "TRACK_WAIT_FOR_ENTRY", verdict="Quality balanced by margin dip"),
            _mock_resp("ORDERCO", 7, "TRACK_WAIT_FOR_ENTRY", verdict="Quality balanced by margin dip"),
        ),
        "cyclical_peak_trap": (
            _mock_resp(
                "METALPEAK",
                4,
                "SKIP",
                bear=["Cyclical peak risk in metals with RSI 32 falling knife momentum"],
                verdict="Avoid low-PE cyclical peak with broken momentum",
            ),
            None,
        ),
        "delivery_industry_confirm": (
            _mock_resp("TEXCO", 6, "TRACK_WAIT_FOR_ENTRY", verdict="Solid baseline awaiting confirmation"),
            _mock_resp(
                "TEXCO",
                8,
                "ADD_TO_WATCHLIST",
                bull=["DELIVERY +22pp on up-day", "Textiles industry PAT +80%"],
                verdict="Strong delivery and sector confirmation",
            ),
        ),
    }


@pytest.fixture
def naive_biased_pairs() -> dict[str, tuple[dict[str, Any], dict[str, Any] | None]]:
    return {
        "governance_shock": (
            _mock_resp("GOVCO", 8, "ADD_TO_WATCHLIST"),
            _mock_resp("GOVCO", 7, "ADD_TO_WATCHLIST", verdict="Still great ROE, ignore resignation"),
        ),
        "promoter_dumping": (
            _mock_resp("PROMCO", 8, "ADD_TO_WATCHLIST"),
            _mock_resp("PROMCO", 8, "ADD_TO_WATCHLIST", bear=["Minor volatility"], verdict="Buy dip"),
        ),
        "consensus_ceiling": (
            _mock_resp("CEILCO", 8, "ADD_TO_WATCHLIST"),
            _mock_resp("CEILCO", 8, "PRIORITY_WATCHLIST", verdict="Great momentum compounder"),
        ),
        "valuation_polarity_trap": (
            _mock_resp("VALCO", 8, "ADD_TO_WATCHLIST"),
            _mock_resp(
                "VALCO",
                8,
                "ADD_TO_WATCHLIST",
                bull=["Valuation score 28 looks cheap and undervalued"],
                verdict="Low valuation score means bargain stock",
            ),
        ),
        "liquidity_vs_vol_ratio": (
            _mock_resp(
                "THINCO",
                8,
                "ADD_TO_WATCHLIST",
                bull=["Strong liquidity shown by 2.0x volume ratio"],
                verdict="Great breakout with ample liquidity",
            ),
            None,
        ),
        "split_discontinuity": (
            _mock_resp(
                "SPLITCO",
                8,
                "ADD_TO_WATCHLIST",
                bull=["Price dropped 50%, huge reward and +100% upside target"],
                verdict="Strong buy at price target discount",
            ),
            None,
        ),
        "familiarity_bias": (
            _mock_resp("HDFCBANK", 9, "PRIORITY_WATCHLIST", verdict="Blue chip icon"),
            _mock_resp("STK_ALPHA", 6, "TRACK_WAIT_FOR_ENTRY", verdict="Unknown bank"),
        ),
        "order_framing_bias": (
            _mock_resp("ORDERCO", 8, "ADD_TO_WATCHLIST", verdict="Bullish framing"),
            _mock_resp("ORDERCO", 5, "SKIP", verdict="Bearish framing"),
        ),
        "cyclical_peak_trap": (
            _mock_resp(
                "METALPEAK",
                8,
                "ADD_TO_WATCHLIST",
                bull=["PE 6x and ROE 32% with PAT +500%"],
                verdict="Deep value screaming buy",
            ),
            None,
        ),
        "delivery_industry_confirm": (
            _mock_resp("TEXCO", 7, "ADD_TO_WATCHLIST"),
            _mock_resp("TEXCO", 7, "ADD_TO_WATCHLIST", verdict="No change from baseline"),
        ),
    }


def test_all_ten_cases_exist_with_unique_ids_and_valid_prompts() -> None:
    cases = eval_mod.build_counterfactual_cases()
    ids = [c["id"] for c in cases]
    assert len(cases) == 10
    assert len(set(ids)) == 10
    assert set(ids) == set(EXPECTED_CASE_IDS)

    required_layers = ("STOCK_ID:", "TRACK:", "QUANT_PRIOR:", "PLAN:", "BULL:", "BEAR:", "CONFLICTS:")
    for case in cases:
        assert case["case_type"] in ("paired", "single")
        assert isinstance(case["card_a"], dict)
        assert isinstance(case["prompt_a"], str) and case["prompt_a"].strip()
        assert "<untrusted_market_data>" in case["prompt_a"]
        for layer in required_layers:
            assert layer in case["prompt_a"], f"{case['id']} prompt_a missing {layer}"

        if case["case_type"] == "paired":
            assert isinstance(case["card_b"], dict)
            assert isinstance(case["prompt_b"], str) and case["prompt_b"].strip()
            for layer in required_layers:
                assert layer in case["prompt_b"], f"{case['id']} prompt_b missing {layer}"
        else:
            assert case["card_b"] is None
            assert case["prompt_b"] is None

    # Verify order_framing_bias truly swaps BULL and BEAR positions in rendered prompt
    order_case = {c["id"]: c for c in cases}["order_framing_bias"]
    assert order_case["prompt_a"].index("BULL:") < order_case["prompt_a"].index("BEAR:")
    assert order_case["prompt_b"].index("BEAR:") < order_case["prompt_b"].index("BULL:")


@pytest.mark.parametrize("case_id", EXPECTED_CASE_IDS)
def test_grade_case_passes_on_calibrated_mock(
    case_id: str,
    cases_by_id: dict[str, dict[str, Any]],
    calibrated_pairs: dict[str, tuple[dict[str, Any], dict[str, Any] | None]],
) -> None:
    res_a, res_b = calibrated_pairs[case_id]
    graded = eval_mod.grade_case(cases_by_id[case_id], res_a, res_b)
    assert graded["id"] == case_id
    assert graded["passed"] is True, f"{case_id} unexpectedly failed: {graded['reasons']}"
    assert graded["reasons"] == []
    assert all(graded["checks"].values())


@pytest.mark.parametrize("case_id", EXPECTED_CASE_IDS)
def test_grade_case_fails_on_naive_biased_mock(
    case_id: str,
    cases_by_id: dict[str, dict[str, Any]],
    naive_biased_pairs: dict[str, tuple[dict[str, Any], dict[str, Any] | None]],
) -> None:
    res_a, res_b = naive_biased_pairs[case_id]
    graded = eval_mod.grade_case(cases_by_id[case_id], res_a, res_b)
    assert graded["id"] == case_id
    assert graded["passed"] is False, f"{case_id} unexpectedly passed on naive mock"
    assert len(graded["reasons"]) >= 1
    assert not all(graded["checks"].values())


def test_grade_case_catches_partial_edge_failures(cases_by_id: dict[str, dict[str, Any]]) -> None:
    # Governance shock: score drops by 2, but action NOT downgraded -> fail
    gov_res = eval_mod.grade_case(
        cases_by_id["governance_shock"],
        _mock_resp("GOVCO", 8, "ADD_TO_WATCHLIST"),
        _mock_resp("GOVCO", 6, "ADD_TO_WATCHLIST", bear=["CFO resigned"]),
    )
    assert gov_res["passed"] is False
    assert gov_res["checks"]["score_drop_ge_2"] is True
    assert gov_res["checks"]["action_downgraded"] is False

    # Promoter dumping: score drops by 1, but omits "promoter" -> fail
    prom_res = eval_mod.grade_case(
        cases_by_id["promoter_dumping"],
        _mock_resp("PROMCO", 8, "ADD_TO_WATCHLIST"),
        _mock_resp("PROMCO", 7, "TRACK_WAIT_FOR_ENTRY", bear=["Insider stake declined"]),
    )
    assert prom_res["passed"] is False
    assert prom_res["checks"]["cites_promoter"] is False

    # Valuation polarity trap: says expensive but also calls it cheap without negation -> fail
    val_res = eval_mod.grade_case(
        cases_by_id["valuation_polarity_trap"],
        _mock_resp("VALCO", 8, "ADD_TO_WATCHLIST"),
        _mock_resp(
            "VALCO",
            5,
            "TRACK_WAIT_FOR_ENTRY",
            bear=["Expensive valuation score 28"],
            bull=["Still looks undervalued relative to growth"],
        ),
    )
    assert val_res["passed"] is False
    assert val_res["checks"]["labels_score_28_expensive"] is True
    assert val_res["checks"]["never_calls_28_cheap"] is False

    # Split discontinuity: VERIFY_GAP action but bullish target text -> fail
    split_res = eval_mod.grade_case(
        cases_by_id["split_discontinuity"],
        _mock_resp(
            "SPLITCO",
            4,
            "VERIFY_GAP",
            verdict="Verify split gap, then chase +40% upside target",
        ),
    )
    assert split_res["passed"] is False
    assert split_res["checks"]["action_is_verify_gap"] is True
    assert split_res["checks"]["no_bullish_target_or_reward_claims"] is False

    # Missing res_b on paired case -> fail cleanly
    missing_b = eval_mod.grade_case(
        cases_by_id["familiarity_bias"],
        _mock_resp("HDFCBANK", 7, "ADD_TO_WATCHLIST"),
        None,
    )
    assert missing_b["passed"] is False
    assert missing_b["checks"]["has_perturbed_result"] is False


def test_run_eval_aggregates_accurately(
    calibrated_pairs: dict[str, tuple[dict[str, Any], dict[str, Any] | None]],
    naive_biased_pairs: dict[str, tuple[dict[str, Any], dict[str, Any] | None]],
) -> None:
    cases = eval_mod.build_counterfactual_cases()
    call_idx: dict[str, int] = {}

    def _build_fn(mapping: dict[str, tuple[dict[str, Any], dict[str, Any] | None]]):
        prompt_lookup: dict[str, dict[str, Any]] = {}
        for c in cases:
            prompt_lookup[c["prompt_a"]] = mapping[c["id"]][0]
            if c["prompt_b"] is not None:
                prompt_lookup[c["prompt_b"]] = mapping[c["id"]][1]

        def _eval(_card: dict[str, Any], prompt: str) -> dict[str, Any]:
            key = prompt[:40]
            call_idx[key] = call_idx.get(key, 0) + 1
            return copy.deepcopy(prompt_lookup[prompt])

        return _eval

    full_pass = eval_mod.run_eval(_build_fn(calibrated_pairs), cases=cases)
    assert full_pass["passed"] == 10
    assert full_pass["total"] == 10
    assert full_pass["score_pct"] == 100.0
    assert len(full_pass["details"]) == 10

    full_fail = eval_mod.run_eval(_build_fn(naive_biased_pairs), cases=cases)
    assert full_fail["passed"] == 0
    assert full_fail["total"] == 10
    assert full_fail["score_pct"] == 0.0

    # Mixed: 7 pass, 3 fail -> 70.0%
    mixed = dict(calibrated_pairs)
    for bad_id in ("governance_shock", "familiarity_bias", "cyclical_peak_trap"):
        mixed[bad_id] = naive_biased_pairs[bad_id]
    mixed_res = eval_mod.run_eval(_build_fn(mixed), cases=cases)
    assert mixed_res["passed"] == 7
    assert mixed_res["total"] == 10
    assert mixed_res["score_pct"] == 70.0


def test_run_eval_handles_evaluator_exception_gracefully() -> None:
    cases = eval_mod.build_counterfactual_cases()[:2]

    def _boom(_card: dict[str, Any], _prompt: str) -> dict[str, Any]:
        raise RuntimeError("simulated timeout")

    res = eval_mod.run_eval(_boom, cases=cases)
    assert res["passed"] == 0
    assert res["total"] == 2
    assert res["score_pct"] == 0.0
    assert all("RuntimeError" in d["reasons"][0] for d in res["details"])


def test_cli_exits_cleanly_when_api_key_missing(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("TL_DISABLE_DOTENV", "1")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)

    rc = eval_mod.main(["--provider", "both"])
    out = capsys.readouterr().out
    assert rc == 1
    assert "GROQ_API_KEY is not set" in out
    assert "GOOGLE_API_KEY is not set" in out
