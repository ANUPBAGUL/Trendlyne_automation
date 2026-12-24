"""Offline unit tests for backtest_lab.py forensic CSV analyzer & report renderer."""

from __future__ import annotations

from pathlib import Path

import backtest_lab


_SAMPLE_CSV = """As on Date,Stock,Start Price,End Price,Change,Avg Change %,Weightage of Each stock %,NAV (Initial 100)
""
2018-03-28 to 2019-03-28,,,,,,,
,AAA (INE1),100.0,80.0,-20.0,,50
,BBB (INE2),40.0,36.0,-10.0,,50
Total Change,,,,,-15.0,,85.0
""
2019-03-28 to 2020-03-28,,,,,,,
,AAA (INE1),80.0,120.0,50.0,,50
,CCC (INE3),200.0,260.0,30.0,,50
Total Change,,,,,40.0,,119.0
""
2020-03-28 to 2021-03-28,,,,,,,
,AAA (INE1),120.0,180.0,50.0,,50
,CCC (INE3),260.0,312.0,20.0,,50
Total Change,,,,,35.0,,160.65
"""


def test_analyze_backtest_csv_metrics_and_tax_bucket(tmp_path: Path):
    p = tmp_path / "backtest_demo_123.csv"
    p.write_text(_SAMPLE_CSV, encoding="utf-8")

    r = backtest_lab.analyze_backtest_csv(p, label="demo_yearly")
    assert r["freq"] == "12M"
    assert r["periods"] == 3
    assert r["total_slots"] == 6
    assert r["unique_tickers"] == 3
    assert r["avg_stocks_per_period"] == 2.0
    assert r["tax_bucket"] == "LTCG"
    assert r["max_drawdown_pct"] == 15.0
    assert r["gross_cagr_pct"] > r["net_cagr_1pct_rt"] > r["net_cagr_2pct_rt"]
    assert r["pct_lt50"] > 0.0
    assert "CONCENTRATED" in r["cautions"]


def test_render_lab_markdown_includes_leaderboard_and_blockers(tmp_path: Path):
    p = tmp_path / "backtest_demo_123.csv"
    p.write_text(_SAMPLE_CSV, encoding="utf-8")
    r = backtest_lab.analyze_backtest_csv(p, label="demo_yearly")

    md = backtest_lab.render_lab_markdown([r], blockers={"smart_money": "MF holding change 3Month%"})
    assert "demo_yearly" in md
    assert "Net 1% RT" in md
    assert "LTCG" in md
    assert "smart_money" in md
    assert "MF holding change 3Month%" in md


def test_analyze_local_empty_dir_is_safe(tmp_path: Path):
    out = backtest_lab.analyze_local(exports_dir=tmp_path, save_outputs=False)
    assert out["results"] == []
    assert "No backtest CSVs found" in out["markdown"]
