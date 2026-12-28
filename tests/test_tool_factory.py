"""Offline tests for the Staged Tool Factory (tool_promoter, screener_builder, registry)."""

from __future__ import annotations

from pathlib import Path

from screener_builder import (
    PRESET_SPECS,
    SmartScreenerSpec,
    _default_spec,
    build_staged_screener_bundle,
    load_param_catalog,
    validate_spec_params,
)
from tl_tools.registry import get_allowed_tool_names, render_tool_menu
from tool_promoter import ast_audit_file, promote_staged_tool, validate_staged_tool


def test_ast_audit_blocks_dangerous_imports_calls_and_secrets(tmp_path: Path):
    bad = tmp_path / "bad_tool.py"
    bad.write_text(
        "import subprocess\n"
        "from tools import add_to_trendlyne_watchlist\n"
        "def run():\n"
        "    eval('1+1')\n"
        "    x = '.env'\n"
        "    y = 'https://api.upstox.com/v3/order/place'\n"
        "    return x, y\n",
        encoding="utf-8",
    )
    violations = ast_audit_file(bad)
    joined = " ".join(violations)
    assert "subprocess" in joined
    assert "add_to_trendlyne_watchlist" in joined
    assert "eval()" in joined
    assert ".env" in joined
    assert "/v3/order" in joined


def test_screener_builder_creates_valid_passing_staged_bundle(tmp_path: Path):
    staging = tmp_path / "staging"
    specs = tmp_path / "specs"
    spec = _default_spec("Quality Compounders!", "High ROE midcaps with strong YoY growth", track="long_term")
    bundle = build_staged_screener_bundle(spec, staging_dir=staging, specs_dir=specs)
    assert bundle["name"] == "quality_compounders"
    assert Path(bundle["spec_json"]).is_file()

    check = validate_staged_tool("quality_compounders", staging_dir=staging, run_pytest=True)
    assert check["passed"] is True, check["errors"]
    assert "Menu:" in check["menu_line"]


def test_promote_staged_tool_moves_and_refuses_overwrite(tmp_path: Path):
    staging = tmp_path / "staging"
    approved = tmp_path / "approved"
    specs = tmp_path / "specs"
    spec = _default_spec("swing_leaders", "Breakout swing setups on high volume", track="swing")
    build_staged_screener_bundle(spec, staging_dir=staging, specs_dir=specs)

    dry = promote_staged_tool("swing_leaders", staging_dir=staging, approved_dir=approved, dry_run=True)
    assert dry["promoted"] is False and dry["reason"] == "dry_run"
    assert not (approved / "swing_leaders").exists()

    ok = promote_staged_tool("swing_leaders", staging_dir=staging, approved_dir=approved)
    assert ok["promoted"] is True
    assert (approved / "swing_leaders" / "tool.py").is_file()

    # Second promotion must NOT overwrite existing approved tool
    dup = promote_staged_tool("swing_leaders", staging_dir=staging, approved_dir=approved)
    assert dup["promoted"] is False and "already_exists" in dup["reason"]


def test_promote_blocks_unsafe_staged_tool(tmp_path: Path):
    bad_dir = tmp_path / "staging" / "evil"
    bad_dir.mkdir(parents=True)
    (bad_dir / "tool.py").write_text("import os\ndef run(): os.system('echo hi')\n", encoding="utf-8")
    (bad_dir / "test_tool.py").write_text("def test_ok(): assert True\n", encoding="utf-8")
    (bad_dir / "SPEC.md").write_text("# evil\nMenu: - evil() [0pg]: bad\n", encoding="utf-8")

    res = promote_staged_tool("evil", staging_dir=tmp_path / "staging", approved_dir=tmp_path / "approved")
    assert res["promoted"] is False
    assert res["reason"] == "validation_failed"
    assert any("os.system" in e for e in res["check"]["errors"])


def test_registry_discovers_only_approved_and_ignores_staging(tmp_path: Path):
    approved = tmp_path / "approved"
    (approved / "my_alpha").mkdir(parents=True)
    (approved / "my_alpha" / "SPEC.md").write_text(
        "# my_alpha\nMenu: - my_alpha(rows) [0pg]: Custom alpha filter\n",
        encoding="utf-8",
    )
    menu = render_tool_menu(approved_dir=approved)
    assert "my_alpha(rows) [0pg]: Custom alpha filter" in menu
    assert "my_alpha" in get_allowed_tool_names(approved_dir=approved)


def test_load_param_catalog_respects_max_tier_and_preserves_exact_names(tmp_path: Path, data_fixture_dir):
    import json

    fake_cat = tmp_path / "catalog.json"
    fake_cat.write_text(
        json.dumps({
            "tiers_rank": {"No": 0, "Basic Plan": 1, "GuruQ/ Pro": 2, "StratQ/ ProPlus": 3},
            "parameters": [
                {"name": "ROE Annual %", "tier": "No", "backtest": True},
                {"name": "Trendlyne Durability Score", "tier": "Basic Plan", "backtest": True},
                {"name": "Pro Only Metric", "tier": "GuruQ/ Pro", "backtest": False},
                {"name": "StratQ Only Metric", "tier": "StratQ/ ProPlus", "backtest": False},
            ],
        }),
        encoding="utf-8",
    )
    basic = load_param_catalog(max_tier="Basic Plan", catalog_path=fake_cat)
    assert "ROE Annual %" in basic
    assert "Trendlyne Durability Score" in basic
    assert "Pro Only Metric" not in basic
    assert "StratQ Only Metric" not in basic

    free_only = load_param_catalog(max_tier="No", catalog_path=fake_cat)
    assert "ROE Annual %" in free_only
    assert "Trendlyne Durability Score" not in free_only

    # Real catalog includes exact Trendlyne spellings (incl. upstream typo/spacing quirks)
    real = load_param_catalog(
        max_tier="Basic Plan",
        catalog_path=data_fixture_dir / "trendlyne_params_india_full.json",
    )
    assert "Operting Profit Margin Annual %" in real
    assert "MF holding change 3Month%" in real


def test_validate_spec_params_catches_unknown_and_tier_blocked_and_passes_presets(tmp_path: Path, data_fixture_dir):
    import json

    cat_path = data_fixture_dir / "trendlyne_params_india_full.json"
    for preset_name, spec in PRESET_SPECS.items():
        res = validate_spec_params(spec, max_tier="Basic Plan", catalog_path=cat_path)
        assert res["valid"] is True, f"{preset_name} failed: {res['errors']}"

    # Default templates also use only verified names
    assert validate_spec_params(_default_spec("d1", "long term value", "long_term"))["valid"] is True
    assert validate_spec_params(_default_spec("d2", "swing breakout", "swing"))["valid"] is True

    # Unknown / hallucinated parameter is rejected
    bad_spec = SmartScreenerSpec(
        name="bad_spec",
        track="long_term",
        description="Has fake metric",
        one_line_menu="Bad test spec",
        trendlyne_query="( Made Up Magic Ratio > 10 ) and ( Market Capitalization > 500 )",
        required_columns=["Stock", "Fake Column XYZ"],
    )
    bad_res = validate_spec_params(bad_spec, max_tier="Basic Plan")
    assert bad_res["valid"] is False
    assert "Made Up Magic Ratio" in bad_res["unknown_params"]
    assert "Fake Column XYZ" in bad_res["unknown_params"]

    # Tier-blocked parameter is flagged explicitly
    fake_cat = tmp_path / "catalog.json"
    fake_cat.write_text(
        json.dumps({
            "tiers_rank": {"No": 0, "Basic Plan": 1, "GuruQ/ Pro": 2, "StratQ/ ProPlus": 3},
            "parameters": [
                {"name": "Market Capitalization", "tier": "No", "backtest": True},
                {"name": "Pro Metric X", "tier": "GuruQ/ Pro", "backtest": False},
            ],
        }),
        encoding="utf-8",
    )
    tier_spec = SmartScreenerSpec(
        name="tier_spec",
        track="long_term",
        description="Uses pro metric",
        one_line_menu="Tier test spec",
        trendlyne_query="( Pro Metric X > 5 ) and ( Market Capitalization > 500 )",
        required_columns=["Stock", "Market Capitalization"],
    )
    tier_res = validate_spec_params(tier_spec, max_tier="Basic Plan", catalog_path=fake_cat)
    assert tier_res["valid"] is False
    assert any(item["name"] == "Pro Metric X" and item["tier"] == "GuruQ/ Pro" for item in tier_res["tier_blocked_params"])
