"""Offline tests for reuse-first on-demand tool_smith.py."""

from __future__ import annotations

from pathlib import Path

import tool_smith
from tool_promoter import validate_staged_tool


def test_find_existing_tools_reuses_approved_and_staging(tmp_path: Path):
    approved = tmp_path / "approved"
    staging = tmp_path / "staging"
    (approved / "dividend_compounders").mkdir(parents=True)
    (approved / "dividend_compounders" / "SPEC.md").write_text(
        "# dividend_compounders\nMenu: - dividend_compounders(rows, top_n) [0pg]: High dividend yield low debt\n",
        encoding="utf-8",
    )
    (staging / "cashflow_margin_expanders").mkdir(parents=True)
    (staging / "cashflow_margin_expanders" / "SPEC.md").write_text(
        "# cashflow_margin_expanders\nOperating cash flow margin expansion compounders\n",
        encoding="utf-8",
    )

    hits = tool_smith.find_existing_tools(
        "dividend yield low debt",
        approved_dir=approved,
        staging_dir=staging,
    )
    assert hits
    assert hits[0]["name"] == "dividend_compounders"
    assert hits[0]["status"] == "approved"


def test_write_validate_and_real_csv_smoke(tmp_path: Path):
    staging = tmp_path / "staging"
    exports = tmp_path / "exports"
    exports.mkdir()
    (exports / "sample_20261223.csv").write_text(
        "NSE code,Durability Score,ROE Annual %,Debt to Equity,Piotroski Score\n"
        "ALPHA,85,22,0.2,8\n"
        "BETA,50,8,1.9,4\n"
        "GAMMA,78,19,0.4,7\n",
        encoding="utf-8",
    )

    spec = tool_smith.OnDemandToolSpec(
        name="low_debt_roe_test",
        track="long_term",
        rank_preset="long_term",
        description="Low debt high ROE compounders",
        menu_summary="Low debt high ROE Piotroski filter",
        rules=[
            tool_smith.RuleClause(column="ROE Annual %", op=">=", threshold=15.0, label="ROE>=15"),
            tool_smith.RuleClause(column="Debt to Equity", op="<=", threshold=0.5, label="D/E<=0.5"),
            tool_smith.RuleClause(column="Piotroski Score", op=">=", threshold=7.0, label="Piot>=7"),
        ],
    )
    out_dir = tool_smith.write_staged_tool(spec, staging_dir=staging)
    assert (out_dir / "tool.py").is_file()
    assert (out_dir / "test_tool.py").is_file()
    assert (out_dir / "SPEC.md").is_file()

    gate = validate_staged_tool(spec.name, staging_dir=staging, run_pytest=True)
    assert gate["passed"] is True, gate["errors"]

    smoke = tool_smith.verify_tool_on_real_csvs(spec.name, staging_dir=staging, exports_dir=exports)
    assert smoke["status"] == "ok"
    row0 = smoke["csvs"][0]
    assert row0["input_rows"] == 3
    assert row0["matched_rows"] == 2
    assert set(row0["top_tickers"]) == {"ALPHA", "GAMMA"}
    assert "ROE Annual %" in row0["found_columns"]
