"""Phase A unit tests for institutional post-tax, benchmark, and Calmar metrics in backtest_lab.py."""

from __future__ import annotations

from pathlib import Path

import pytest

import backtest_lab

_HEADER = (
    "As on Date,Stock,Start Price,End Price,Change,Avg Change %,"
    "Weightage of Each stock %,NAV (Initial 100)\n"
)


def _write_csv(path: Path, periods: list[tuple[str, str, list[tuple[str, float, float, float]], float]]) -> Path:
    lines = [_HEADER]
    nav = 100.0
    for start, end, trades, avg_chg in periods:
        nav *= max(0.01, 1.0 + avg_chg / 100.0)
        lines.append('""\n')
        lines.append(f"{start} to {end},,,,,,,\n")
        weight = round(100.0 / len(trades), 2) if trades else 0.0
        for ticker, spx, epx, chg in trades:
            lines.append(f",{ticker},{spx},{epx},{chg},,{weight}\n")
        lines.append(f"Total Change,,,,,{avg_chg},,{nav:.2f}\n")
    path.write_text("".join(lines), encoding="utf-8")
    return path


def _diversified_trades(tickers: list[str], start_px: float = 100.0, chg: float = 10.0) -> list[tuple[str, float, float, float]]:
    return [(t, start_px, round(start_px * (1.0 + chg / 100.0), 2), chg) for t in tickers]


def test_stcg_20pct_post_tax_and_lagged_benchmark(tmp_path: Path):
    """Quarterly full-turnover net run ~14.22% taxed on positive period gains drops to ~11.26% (< 12.44% BM)."""
    # Period 1: 0% turnover; Periods 2..4: 100% turnover -> avg_to = 1.0, ppy = 4 -> ann_to = 400% -> STCG.
    # Each period cost = 1.0% except period 1 (0%). To land net_cagr_1pct_rt near 14.24%:
    # gross factors across 4 quarters -> net factor = 1.1424.
    # Period 1: +3.38%, Periods 2..4: +4.38% (net +3.38% each) -> 1.0338^4 = 1.1422.
    csv_path = _write_csv(
        tmp_path / "backtest_stcg_weak.csv",
        [
            ("2022-01-01", "2022-04-01", _diversified_trades([f"A{i}" for i in range(6)], chg=3.38), 3.38),
            ("2022-04-01", "2022-07-01", _diversified_trades([f"B{i}" for i in range(6)], chg=4.38), 4.38),
            ("2022-07-01", "2022-10-01", _diversified_trades([f"C{i}" for i in range(6)], chg=4.38), 4.38),
            ("2022-10-01", "2023-01-01", _diversified_trades([f"D{i}" for i in range(6)], chg=4.38), 4.38),
        ],
    )

    r = backtest_lab.analyze_backtest_csv(csv_path, label="stcg_weak")

    assert r["tax_bucket"] == "STCG"
    assert r["net_cagr_1pct_rt"] == pytest.approx(14.22, abs=0.05)
    # Per-period STCG: each net +3.38% period becomes +2.704% after 20% tax on gains.
    expected_stcg = round((((1.0 + 0.0338 * 0.80) ** 4) - 1.0) * 100.0, 2)
    assert r["est_post_tax_cagr_pct"] == expected_stcg
    assert r["est_post_tax_cagr_pct"] == 11.26
    assert r["benchmark_post_tax_10y_cagr_pct"] == 12.44
    assert r["est_excess_post_tax_vs_bm_pct"] == round(r["est_post_tax_cagr_pct"] - 12.44, 2)
    assert r["est_excess_post_tax_vs_bm_pct"] < 0
    assert "LAGGED_BENCHMARK" in r["cautions"]
    assert "LAGGED_BENCHMARK" in r["verdict"]


def test_ltcg_12_5pct_post_tax_and_benchmark_outperformance(tmp_path: Path):
    """Annual low-turnover run uses 12.5% LTCG drag and clears 12.43% BM."""
    tickers = [f"L{i}" for i in range(6)]
    csv_path = _write_csv(
        tmp_path / "backtest_ltcg_strong.csv",
        [
            ("2020-01-01", "2021-01-01", _diversified_trades(tickers, chg=20.0), 20.0),
            ("2021-01-01", "2022-01-01", _diversified_trades(tickers, chg=20.0), 20.0),
            ("2022-01-01", "2023-01-01", _diversified_trades(tickers, chg=20.0), 20.0),
        ],
    )

    r = backtest_lab.analyze_backtest_csv(csv_path, label="ltcg_strong")

    assert r["tax_bucket"] == "LTCG"
    assert r["net_cagr_1pct_rt"] == 20.0
    # Deferred terminal 12.5% LTCG on 1.2^3 gross multiple -> 17.86% post-tax CAGR.
    expected_ltcg = round((((1.0 + ((1.2 ** 3) - 1.0) * 0.875) ** (1.0 / 3.0)) - 1.0) * 100.0, 2)
    assert expected_ltcg == 17.86
    assert r["est_post_tax_cagr_pct"] == expected_ltcg
    assert r["benchmark_post_tax_10y_cagr_pct"] == 12.44
    assert r["est_excess_post_tax_vs_bm_pct"] == round(expected_ltcg - 12.44, 2)
    assert r["est_excess_post_tax_vs_bm_pct"] == 5.42
    assert "LAGGED_BENCHMARK" not in r["cautions"]
    assert r["verdict"] == "ROBUST_CANDIDATE"


def test_benchmark_post_tax_10y_math_default_and_custom(tmp_path: Path):
    """13.5% deferred 10Y LTCG -> ~12.43%; custom benchmark overrides reference."""
    tickers = [f"M{i}" for i in range(6)]
    csv_path = _write_csv(
        tmp_path / "backtest_bm.csv",
        [
            ("2021-01-01", "2022-01-01", _diversified_trades(tickers, chg=15.0), 15.0),
            ("2022-01-01", "2023-01-01", _diversified_trades(tickers, chg=15.0), 15.0),
        ],
    )

    default_res = backtest_lab.analyze_backtest_csv(csv_path, benchmark_cagr_pct=13.5)
    expected_default = round((((1.0 + ((1.135 ** 10) - 1.0) * 0.875) ** 0.1) - 1.0) * 100.0, 2)
    assert expected_default == 12.44
    assert default_res["benchmark_cagr_pct"] == 13.5
    assert default_res["benchmark_post_tax_10y_cagr_pct"] == 12.44
    assert "LAGGED_BENCHMARK" not in default_res["cautions"]

    high_bm = backtest_lab.analyze_backtest_csv(csv_path, benchmark_cagr_pct=18.0)
    expected_high = round((((1.0 + ((1.18 ** 10) - 1.0) * 0.875) ** 0.1) - 1.0) * 100.0, 2)
    assert high_bm["benchmark_post_tax_10y_cagr_pct"] == expected_high
    assert high_bm["est_excess_post_tax_vs_bm_pct"] < 0
    assert "LAGGED_BENCHMARK" in high_bm["cautions"]
    assert "LAGGED_BENCHMARK" in high_bm["verdict"]


def test_calmar_ratio_normal_and_zero_drawdown(tmp_path: Path):
    """Calmar is net_cagr_1pct_rt / max_dd when max_dd > 0, and None when max_dd == 0."""
    tickers = [f"C{i}" for i in range(6)]
    flat_up = _write_csv(
        tmp_path / "backtest_no_dd.csv",
        [
            ("2021-01-01", "2022-01-01", _diversified_trades(tickers, chg=18.0), 18.0),
            ("2022-01-01", "2023-01-01", _diversified_trades(tickers, chg=12.0), 12.0),
        ],
    )
    r_zero = backtest_lab.analyze_backtest_csv(flat_up)
    assert r_zero["max_drawdown_pct"] == 0.0
    assert r_zero["calmar_ratio"] is None

    with_dd = _write_csv(
        tmp_path / "backtest_with_dd.csv",
        [
            ("2020-01-01", "2021-01-01", _diversified_trades(tickers, chg=-20.0), -20.0),
            ("2021-01-01", "2022-01-01", _diversified_trades(tickers, chg=50.0), 50.0),
            ("2022-01-01", "2023-01-01", _diversified_trades(tickers, chg=25.0), 25.0),
        ],
    )
    r_dd = backtest_lab.analyze_backtest_csv(with_dd)
    assert r_dd["max_drawdown_pct"] == 20.0
    assert r_dd["calmar_ratio"] == round(r_dd["net_cagr_1pct_rt"] / 20.0, 2)


def test_lagged_benchmark_always_in_verdict_even_with_multiple_cautions(tmp_path: Path):
    """Even when 2+ other cautions fire, LAGGED_BENCHMARK stays visible in verdict."""
    csv_path = _write_csv(
        tmp_path / "backtest_multi_caution.csv",
        [
            ("2020-01-01", "2021-01-01", [("PENNY", 10.0, 3.0, -70.0)], -70.0),
            ("2021-01-01", "2022-01-01", [("PENNY", 3.0, 4.0, 33.3)], 33.3),
        ],
    )
    r = backtest_lab.analyze_backtest_csv(csv_path)
    assert "CONCENTRATED" in r["cautions"]
    assert "MICROCAP_LIQUIDITY" in r["cautions"]
    assert "HIGH_DRAWDOWN" in r["cautions"]
    assert "LAGGED_BENCHMARK" in r["cautions"]
    assert "LAGGED_BENCHMARK" in r["verdict"]


def test_empty_csv_and_negative_benchmark_edge_cases(tmp_path: Path):
    """Empty CSV returns safe EMPTY summary; extreme benchmark values avoid div-by-zero/complex."""
    empty_csv = tmp_path / "backtest_empty.csv"
    empty_csv.write_text(_HEADER, encoding="utf-8")
    r_empty = backtest_lab.analyze_backtest_csv(empty_csv)
    assert r_empty["periods"] == 0
    assert r_empty["verdict"] == "EMPTY"

    assert backtest_lab._compute_benchmark_post_tax_10y_cagr_pct(-100.0) == -100.0
    assert backtest_lab._compute_benchmark_post_tax_10y_cagr_pct(-120.0) == -100.0


def test_render_lab_markdown_shows_new_columns_and_footnote(tmp_path: Path):
    """Leaderboard markdown displays Post-Tax, vs BM, Calmar columns and assumption footnote."""
    tickers = [f"R{i}" for i in range(6)]
    csv_path = _write_csv(
        tmp_path / "backtest_md.csv",
        [
            ("2020-01-01", "2021-01-01", _diversified_trades(tickers, chg=-10.0), -10.0),
            ("2021-01-01", "2022-01-01", _diversified_trades(tickers, chg=30.0), 30.0),
        ],
    )
    r = backtest_lab.analyze_backtest_csv(csv_path, label="md_run")
    md = backtest_lab.render_lab_markdown([r])

    assert "| Post-Tax | vs BM |" in md
    assert "| Calmar |" in md
    assert f"{r['est_post_tax_cagr_pct']:.2f}%" in md
    assert f"{r['est_excess_post_tax_vs_bm_pct']:+.2f}%" in md
    assert f"{r['calmar_ratio']:.2f}" in md
    assert "Nifty 500 TRI" in md
    assert "20% STCG" in md
    assert "12.5% LTCG" in md


def test_render_lab_markdown_handles_legacy_dict_without_new_keys():
    """Legacy backtest_results.json rows missing new keys render as n/a without KeyError."""
    legacy_row = {
        "label": "legacy_run",
        "freq": "12M",
        "periods": 3,
        "gross_cagr_pct": 18.0,
        "net_cagr_1pct_rt": 17.0,
        "max_drawdown_pct": 25.0,
        "avg_stocks_per_period": 10.0,
        "median_trade_pct": 5.0,
        "ex_top5_mean_pct": 4.0,
        "win_rate_pct": 55.0,
        "annualized_turnover_pct": 40.0,
        "tax_bucket": "LTCG",
        "verdict": "ROBUST_CANDIDATE",
        "pct_lt20": 0.0,
        "pct_lt50": 0.0,
        "cash_periods": 0,
        "single_stock_periods": 0,
        "top_repeats": [],
    }
    md = backtest_lab.render_lab_markdown([legacy_row])
    assert "legacy_run" in md
    assert "| n/a | n/a | 25.0% | n/a |" in md
