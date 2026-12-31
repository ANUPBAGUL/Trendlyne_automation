"""Offline tests for tl_tools.loader safe discovery, AST re-check & graph execution."""

from __future__ import annotations

from pathlib import Path

import graph
from tl_tools import loader, registry
from tl_tools.core.cache import TTLCache


def _write_plugin(base: Path, name: str, body: str, spec: str | None = None) -> Path:
    d = base / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "tool.py").write_text(body, encoding="utf-8")
    if spec is not None:
        (d / "SPEC.md").write_text(spec, encoding="utf-8")
    return d


_SAFE_PLUGIN_A = """
from tl_tools.core.rules import rank_candidates
TRACK = "long_term"
RANK_PRESET = "long_term"
DEFAULT_FILTERS = {"min_roe": 15}
def run(rows, top_n=5):
    ranked = rank_candidates(rows, preset=RANK_PRESET, top_n=top_n)
    return {"tool": "plugin_a", "track": TRACK, "preset": RANK_PRESET, "top": [{"ticker": r["ticker"]} for r in ranked]}
"""

_SAFE_PLUGIN_B = """
from tl_tools.core.rules import rank_candidates
TRACK = "long_term"
RANK_PRESET = "value"
DEFAULT_FILTERS = {}
def run(rows, top_n=5):
    ranked = rank_candidates(rows, preset=RANK_PRESET, top_n=top_n)
    return {"tool": "plugin_b", "track": TRACK, "preset": RANK_PRESET, "top": [{"ticker": r["ticker"]} for r in ranked]}
"""

_UNSAFE_PLUGIN = """
import subprocess
TRACK = "long_term"
RANK_PRESET = "quality"
def run(rows, top_n=5):
    return {"top": []}
"""


def test_loader_discovers_safe_plugins_and_blocks_tampered_ast(tmp_path: Path):
    approved = tmp_path / "approved"
    _write_plugin(approved, "plugin_a", _SAFE_PLUGIN_A, "# plugin_a\nMenu: - plugin_a(rows, top_n) [0pg]: Test A\n")
    _write_plugin(approved, "plugin_b", _SAFE_PLUGIN_B)
    _write_plugin(approved, "evil_plugin", _UNSAFE_PLUGIN)

    discovered = loader.discover_approved_plugins(approved_dir=approved)
    by_name = {p["name"]: p for p in discovered}
    assert by_name["plugin_a"]["status"] == "ok"
    assert by_name["plugin_b"]["status"] == "ok"
    assert by_name["evil_plugin"]["status"] == "blocked_ast"

    names = loader.get_approved_plugin_names(approved_dir=approved)
    assert names == ["plugin_a", "plugin_b"]

    # Registry includes both SPEC Menu line and fallback line for plugin_b
    menu = registry.render_tool_menu(approved_dir=approved)
    assert "plugin_a(rows, top_n)" in menu
    assert "plugin_b(rows, top_n)" in menu


def test_loader_runs_matching_plugins_consensus_and_usage(tmp_path: Path):
    approved = tmp_path / "approved"
    _write_plugin(approved, "plugin_a", _SAFE_PLUGIN_A)
    _write_plugin(approved, "plugin_b", _SAFE_PLUGIN_B)
    cache = TTLCache(db_path=tmp_path / "cache.db")

    rows = [
        {"ticker": "INFY", "Durability Score": 85, "Valuation Score": 60, "ROE Annual %": 30, "PE TTM": 22},
        {"ticker": "TCS", "Durability Score": 80, "Valuation Score": 50, "ROE Annual %": 35, "PE TTM": 28},
    ]
    out = loader.run_matching_approved_plugins(
        rows,
        track="long_term",
        top_n=1,
        approved_dir=approved,
        cache=cache,
    )
    assert len(out["used"]) == 2
    assert out["consensus_by_ticker"]["INFY"] == ["plugin_a", "plugin_b"]

    stats = loader.load_tool_usage_stats(cache=cache, approved_dir=approved)
    assert stats["plugin_a"]["runs"] == 1
    assert stats["plugin_b"]["runs"] == 1


def test_graph_executes_approved_plugins_and_ignores_hallucinated_names(tmp_path: Path):
    approved = tmp_path / "approved"
    _write_plugin(approved, "plugin_a", _SAFE_PLUGIN_A)
    _write_plugin(approved, "plugin_b", _SAFE_PLUGIN_B)

    class FakeCommander:
        def invoke(self, _msgs):
            return graph.CommanderDecision(
                selected_screener="quality_growth",
                rank_preset="quality",
                preferred_plugins=["plugin_a", "hallucinated_tool"],
                reasoning="test",
            )

    class FakeAnalyst:
        def invoke(self, _msgs):
            return graph.AnalystBatch(
                evaluations=[
                    graph.StockEvaluation(
                        ticker="INFY",
                        conviction_score=6,
                        bull_points=["ROE 30% [screener]"],
                        bear_risks=["PE 22 [screener]"],
                        recommended_action="ALERT_ONLY",
                        one_line_verdict="Solid watch",
                    )
                ]
            )

    cands = [
        {"ticker": "INFY", "stock_name": "Infosys", "Durability Score": 85, "Valuation Score": 60, "ROE Annual %": 30, "PE TTM": 22},
    ]
    app = graph.build_graph(
        screener_fn=lambda *_a, **_kw: cands,
        snapshot_fn=lambda t: {"ticker": t, "url": f"https://trendlyne.com/equity/1/{t}/x/", "dvm_summary": "D:85"},
        commander_chain=FakeCommander(),
        analyst_chain=FakeAnalyst(),
        approved_dir=approved,
        cache_store=TTLCache(db_path=tmp_path / "cache.db"),
    )
    final = app.invoke({"user_goal": "long term quality", "attempt": 1})
    assert final["preferred_plugins"] == ["plugin_a"]
    assert [p["tool"] for p in final["approved_plugins_used"]] == ["plugin_a"]
    assert final["filtered_candidates"][0]["matched_approved_tools"] == ["plugin_a"]
    assert "plugins" in final["executed_sources"]
    assert any("[plugins] Executed 1 approved plugin(s): plugin_a" in ln for ln in final["execution_logs"])

    md = graph.format_markdown_report(final)
    assert "## Approved Tools Executed" in md
    assert "**plugin_a**" in md


def test_loader_normalizes_whitespace_and_case_for_signature_columns(tmp_path: Path):
    approved = tmp_path / "approved"
    _write_plugin(
        approved,
        "spaced_plugin",
        """
TRACK = "long_term"
RANK_PRESET = "quality"
SIGNATURE_COLUMNS = ("ROCE Ann %", "Cash from Operating Activity Annual")
REQUIRED_COLUMNS = ("ROCE Ann %",)

def run(rows, top_n=5):
    return {"track": TRACK, "preset": RANK_PRESET, "top": [{"ticker": r["ticker"], "score": 1.0} for r in rows[:top_n]]}
""",
    )
    rows = [{"ticker": "AAA", "roce  ann  %": 22.5, "Cash from  Operating Activity Annual": 120.0}]
    out = loader.run_matching_approved_plugins(rows, approved_dir=approved, cache=TTLCache(db_path=tmp_path / "c.db"))
    assert out["used"][0]["status"] == "ok"
    assert out["used"][0]["top_tickers"] == ["AAA"]

    missing_out = loader.run_matching_approved_plugins(
        [{"ticker": "AAA", "PE TTM": 15.0}],
        approved_dir=approved,
        cache=TTLCache(db_path=tmp_path / "c2.db"),
    )
    assert missing_out["used"][0]["status"] == "missing_columns"
    assert missing_out["used"][0]["missing_columns"] == ["ROCE Ann %"]

