"""Offline tests for Phase 7 shared calibration statistics (pure functions)."""

from __future__ import annotations

import math

import pytest

from tl_tools.core.validation import (
    close_on_or_after,
    compute_probability_scores,
    compute_quantile_ic,
    spearman_rank_ic,
)


def test_spearman_rank_ic_perfect_ties_low_sample_and_no_variance():
    up = spearman_rank_ic(list(range(10)), [x * 2.0 for x in range(10)], min_n=10)
    assert up["status"] == "OK" and up["spearman_ic"] == pytest.approx(1.0, abs=1e-6)
    down = spearman_rank_ic(list(range(10)), [-x for x in range(10)], min_n=10)
    assert down["status"] == "OK" and down["spearman_ic"] == pytest.approx(-1.0, abs=1e-6)
    low = spearman_rank_ic([1, 2, 3], [1, 2, 3], min_n=5)
    assert low["status"] == "LOW_SAMPLE" and low["spearman_ic"] is None
    flat = spearman_rank_ic([1] * 10, list(range(10)), min_n=10)
    assert flat["status"] == "NO_VARIANCE" and flat["spearman_ic"] is None
    # Ties use midranks; missing values are dropped before n/min_n checks.
    ties = spearman_rank_ic([1, 1, 2, 2, 3, 3], [1, 2, 2, 3, 3, 4], min_n=5)
    assert ties["status"] == "OK" and ties["spearman_ic"] is not None
    missing = spearman_rank_ic([1, None, 3, 4, 5, float("nan")], [2, 3, 4, 5, 6, 7], min_n=4)
    assert missing["status"] == "OK" and missing["n"] == 4


def test_probability_scores_brier_logloss_ece_and_sample_gate():
    pairs = [(0.9, 1), (0.85, 1), (0.1, 0), (0.15, 0)]
    res = compute_probability_scores(pairs, min_n=4)
    assert res["status"] == "OK" and res["n"] == 4
    expected_brier = sum((p - y) ** 2 for p, y in pairs) / 4.0
    assert res["brier"] == pytest.approx(expected_brier, abs=1e-4)
    assert res["base_rate"] == pytest.approx(0.5)
    assert res["brier_baseline"] == pytest.approx(0.25)
    assert res["brier_skill_score"] == pytest.approx(1 - expected_brier / 0.25, abs=1e-4)
    expected_ll = -sum(y * math.log(p) + (1 - y) * math.log(1 - p) for p, y in pairs) / 4.0
    assert res["log_loss"] == pytest.approx(expected_ll, abs=1e-4)
    assert res["log_loss_baseline"] == pytest.approx(math.log(2), abs=1e-4)
    assert res["ece"] == pytest.approx(0.125, abs=1e-6)
    assert res["mce"] == pytest.approx(0.125, abs=1e-6)
    assert res["reliability"]
    small = compute_probability_scores(pairs, min_n=30)
    assert small["status"] == "INSUFFICIENT" and small["brier"] is None and small["ece"] is None


def test_quantile_ic_monotonic_and_close_helper():
    xs = list(range(1, 21))
    ys = [x * 0.2 for x in xs]
    q = compute_quantile_ic(xs, ys, quantiles=5, min_n=10)
    assert q["status"] == "OK" and q["n"] == 20
    assert q["top_minus_bottom_pct"] is not None and q["top_minus_bottom_pct"] > 0
    assert q["monotonic"] is True
    assert len(q["groups"]) == 5
    low = compute_quantile_ic(xs[:3], ys[:3], quantiles=5, min_n=10)
    assert low["status"] == "INSUFFICIENT" and low["groups"] == []
    candles = [
        {"date": "2026-11-01", "close": 100.0},
        {"date": "2026-11-03", "close": 102.0},
        {"date": "2026-11-05", "close": 105.0},
    ]
    assert close_on_or_after(candles, "2026-11-02") == 102.0
    assert close_on_or_after(candles, "2026-11-01") == 100.0
    assert close_on_or_after(candles, "2026-11-09") is None
    assert close_on_or_after([], "2026-11-01") is None
    # Max-gap guard rejects a far-future bar used as an entry/exit price.
    assert close_on_or_after(candles, "2026-10-20", max_gap_days=7) is None
    assert close_on_or_after(candles, "2026-10-24", max_gap_days=7) is None
    assert close_on_or_after(candles, "2026-10-25", max_gap_days=7) == 100.0
    assert close_on_or_after(candles, "not-a-date") is None


def test_probability_scores_boundaries_and_degenerate_baseline():
    # Boundary p values (0, .2, 1) land in defined bins and never produce NaN/None Brier.
    pairs = [(0.0, 0), (0.2, 0), (1.0, 1)]
    res = compute_probability_scores(pairs, min_n=3)
    assert res["status"] == "OK"
    assert res["brier"] == pytest.approx(0.04 / 3.0, abs=1e-4)
    assert res["ece"] == pytest.approx(0.2 / 3.0, abs=1e-4)
    assert res["brier_skill_score"] is not None
    all_pos = compute_probability_scores([(0.5, 1), (0.5, 1)], min_n=2)
    assert all_pos["status"] == "OK" and all_pos["brier_skill_score"] is None
