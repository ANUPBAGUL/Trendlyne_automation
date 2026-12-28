"""Phase 6 regression tests: single-stock parity, error visibility, trigger/date fixes."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

import bench_tracker
import graph
import platform_scout
import single_stock_research
import ui_server
from tl_tools import loader
from tl_tools.approved import upstox_data
from tl_tools.approved.stock_section import parse_insider_sast_rows
from tl_tools.core import attribution
from tl_tools.core.journal import ResearchJournal
from tl_tools.core.scoring import compute_trade_plan
from tl_tools.core.verifier import coerce_conviction_score, verify_evaluation


def _candles(n: int = 210) -> list[dict]:
    d = date(2026, 1, 1)
    out = []
    for i in range(n):
        while d.weekday() >= 5:
            d += timedelta(days=1)
        px = 100.0 + i * 0.15
        out.append(
            {
                "date": d.isoformat(),
                "open": px,
                "high": px * 1.01,
                "low": px * 0.99,
                "close": px,
                "volume": 500_000.0,
            }
        )
        d += timedelta(days=1)
    return out


class _Batch:
    def __init__(self, evaluations):
        self.evaluations = evaluations


class _Eval:
    def __init__(self, data):
        self._data = data

    def model_dump(self):
        return dict(self._data)


class _Assess:
    def __init__(self, ticker):
        self.ticker = ticker
        self.entry_verdict = "CONFIRM"
        self.biggest_risk = ""
        self.is_value_trap = False
        self.revisit_trigger = ""

    def model_dump(self):
        return {"ticker": self.ticker, "entry_verdict": self.entry_verdict}


class _Chain:
    def __init__(self, result):
        self._result = result

    def invoke(self, _messages):
        return self._result


def _single_snapshot(ticker: str) -> dict:
    return {
        "ticker": ticker,
        "url": f"https://trendlyne.com/equity/5/{ticker}/{ticker.lower()}/",
        "stock_name": f"{ticker} Ltd",
        "snapshot_status": "ok",
    }


def _sections_ok(_url, sec):
    if sec == "financials":
        return {
            "status": "ok",
            "summary": "Revenue up 15%",
            "metrics": {"revenue_yoy_pct": 15.0, "pat_yoy_pct": 20.0},
        }
    if sec == "shareholding":
        return {"status": "ok", "summary": "Promoter 52%", "latest_pct": {"promoter": 52.0, "fii": 18.0}}
    return {}


def test_single_stock_deterministic_gets_quant_layer_trade_plan(tmp_path):
    res = single_stock_research.research_single_stock(
        "QUANTCO",
        horizon="long_term",
        use_llm=False,
        save_report=False,
        persist_journal=False,
        snapshot_fn=_single_snapshot,
        section_fn=_sections_ok,
        filings_fn=lambda _t: {"announcements": [], "risk_alerts": []},
        upstox_fn=lambda _k: (_candles(), "ok"),
        journal_db=tmp_path / "j.db",
    )
    ev = res["evaluation"]
    assert isinstance(ev.get("quant_score"), int)
    assert "quant_coverage_pct" in ev and "quant_action" in ev
    assert ev.get("entry_zone")
    assert ev.get("invalidation_price") is not None
    assert float(ev["invalidation_price"]) < float(res["upstox_tech"]["ltp"])
    assert isinstance(ev.get("trigger_rule"), dict)
    assert ev["trigger_rule"].get("kind")


def test_single_stock_llm_bad_trade_plan_repaired_before_verifier(tmp_path):
    bad_eval = {
        "ticker": "LLMBAD",
        "conviction_score": 8,
        "recommended_action": "PRIORITY_WATCHLIST",
        "bull_points": ["Clean setup [snapshot]"],
        "bear_risks": [],
        "one_line_verdict": "Clean setup",
        "entry_zone": "9999-10000",
        "invalidation_price": 9999.0,
        "revisit_trigger": "Break above 9999 on volumes",
        "trigger_rule": {"kind": "price_above", "value": 9999.0, "min_vol_ratio": None},
        "track": "long_term",
    }
    analyst = _Chain(_Batch([_Eval(bad_eval)]))
    critic = _Chain(SimpleNamespace(assessments=[_Assess("LLMBAD")]))
    res = single_stock_research.research_single_stock(
        "LLMBAD",
        horizon="long_term",
        use_llm=True,
        save_report=False,
        persist_journal=False,
        snapshot_fn=_single_snapshot,
        section_fn=_sections_ok,
        filings_fn=lambda _t: {"announcements": [], "risk_alerts": []},
        upstox_fn=lambda _k: (_candles(), "ok"),
        analyst_chain=analyst,
        critic_chain=critic,
        journal_db=tmp_path / "j.db",
    )
    ev = res["evaluation"]
    ltp = float(res["upstox_tech"]["ltp"])
    assert res["mode"] == "llm"
    assert float(ev["invalidation_price"]) < ltp
    assert "9999" not in str(ev.get("entry_zone") or "")
    assert isinstance(ev.get("trigger_rule"), dict)
    assert ev["trigger_rule"].get("kind") != "manual_fundamental"
    assert ev["quant_score"] >= 1
    # Repaired plan must not itself create trade-plan contradictions in the verifier.
    assert not any("invalidation_price" in c or "entry_zone" in c for c in res["verification"].get("contradictions", []))


def test_single_stock_missing_financials_does_not_clear_bench_audit_flag(tmp_path):
    j_db = tmp_path / "journal.db"
    j = ResearchJournal(j_db)
    j.log_entries(
        "old_scan",
        [{"ticker": "NOSEC", "quality_grade": "A", "action": "TRACK_WAIT_FOR_ENTRY", "run_date": "2026-10-01"}],
    )
    bt = bench_tracker.BenchTracker(j_db)
    bt.sync_from_journal()
    before = {p["ticker"]: p for p in bt.list_positions()}["NOSEC"]["last_fundamental_audit_date"]
    assert before == "2026-10-01"

    res = single_stock_research.research_single_stock(
        "NOSEC",
        horizon="long_term",
        use_llm=False,
        save_report=False,
        persist_journal=True,
        snapshot_fn=_single_snapshot,
        section_fn=lambda _u, _s: {"status": "unavailable"},
        filings_fn=lambda _t: {"announcements": [], "risk_alerts": []},
        upstox_fn=lambda _k: (_candles(), "ok"),
        journal_db=j_db,
    )
    assert res["bench_audit_updated"] is False
    assert any("Bench audit" in w for w in res["warnings"])
    assert "Bench audit not updated" in res["markdown"]
    after = {p["ticker"]: p for p in bt.list_positions()}["NOSEC"]["last_fundamental_audit_date"]
    assert after == before


def test_bench_sync_ignores_manual_single_journal_entries(tmp_path):
    j_db = tmp_path / "journal.db"
    j = ResearchJournal(j_db)
    j.log_entries(
        "single_ONLYMAN_20261228_100000",
        [
            {
                "ticker": "ONLYMAN",
                "quality_grade": "A",
                "action": "TRACK_WAIT_FOR_ENTRY",
                "regime": "MANUAL_SINGLE",
            }
        ],
    )
    bt = bench_tracker.BenchTracker(j_db)
    bt.sync_from_journal()
    assert bt.list_positions(include_archived=True) == []

    # A newer manual single row must not shadow/enroll even if a grade/action qualifies.
    j.log_entries(
        "single_SHADOW_20261228_100001",
        [{"ticker": "SHADOW", "quality_grade": "A", "action": "PRIORITY_WATCHLIST"}],
    )
    # Force regime marker only on thread prefix (simulating older/partial manual rows).
    bt.sync_from_journal()
    assert "SHADOW" not in {p["ticker"] for p in bt.list_positions(include_archived=True)}


def test_graph_freshness_excludes_manual_single_and_uses_local_datetime(tmp_path):
    j_db = tmp_path / "journal.db"
    j = ResearchJournal(j_db)
    j.log_entries(
        "scan_thread",
        [
            {"ticker": "FRESH", "run_date": "2026-12-27T09:00:00"},
            {"ticker": "JUST_INSIDE", "run_date": "2026-12-25T11:00:00"},
            {"ticker": "TOO_OLD_T", "run_date": "2026-12-25T08:00:00"},
        ],
    )
    j.log_entries(
        "single_MANUAL_20261227_100000",
        [{"ticker": "MANUAL", "run_date": "2026-12-27T12:00:00", "regime": "MANUAL_SINGLE"}],
    )
    j.log_entries(
        "single_PREFIX_20261227_100001",
        [{"ticker": "MANUAL_PREFIX", "run_date": "2026-12-27T12:00:00", "regime": "NEUTRAL"}],
    )
    seen = graph._recently_seen_tickers(j_db, days=3, now=datetime(2026, 12, 28, 10, 0, 0))
    assert seen == {"FRESH", "JUST_INSIDE"}


def test_attribution_surfaces_corrupt_reviews_shadow_and_db_errors(tmp_path):
    j_db = tmp_path / "journal.db"
    ResearchJournal(j_db).log_entries("t1", [{"ticker": "AAA", "action": "ALERT_ONLY"}])
    reviews = tmp_path / "journal_reviews.json"
    reviews.write_text("{broken", encoding="utf-8")
    shadow = tmp_path / "shadow_runs.jsonl"
    shadow.write_text(
        '{"run_at": "2026-12-28T16:00:00", "evaluated_count": 2, "traps_flagged": 1, "archetypes_found": 1}\n'
        "not-json\n"
        "[1, 2, 3]\n",
        encoding="utf-8",
    )
    out = attribution.compute_attribution_scorecard(
        journal_db=j_db, reviews_path=reviews, shadow_log=shadow, min_required_for_edge=2
    )
    err_txt = " | ".join(out["errors"])
    assert "journal_reviews.json" in err_txt
    assert "shadow_runs.jsonl" in err_txt
    assert out["shadow_summary"]["traps_flagged"] == 1
    assert out["maturity"]["status"] == "INSUFFICIENT_MATURED_DATA"

    bad_db = tmp_path / "bad_journal.db"
    bad_db.write_bytes(b"not a sqlite database")
    out_bad = attribution.compute_attribution_scorecard(
        journal_db=bad_db, reviews_path=tmp_path / "missing.json", shadow_log=tmp_path / "missing.jsonl"
    )
    assert any("bad_journal.db" in e or "journal" in e.lower() for e in out_bad["errors"])


def test_attribution_api_preserves_corruption_errors():
    from fastapi.testclient import TestClient

    Path(attribution.DEFAULT_REVIEWS_PATH).write_text("{broken", encoding="utf-8")
    client = TestClient(ui_server.app, base_url="http://127.0.0.1:8765")
    r = client.get("/api/attribution")
    assert r.status_code == 200
    d = r.json()
    assert d["errors"], "corrupt reviews must surface in API errors, not be hardcoded []"


def test_scout_surfaces_corrupt_backlog_journal_cache_spec_and_library(tmp_path):
    backlog = tmp_path / "curiosity_backlog.json"
    backlog.write_text("{broken", encoding="utf-8")
    bad_journal = tmp_path / "journal.db"
    bad_journal.write_bytes(b"not a sqlite database")
    bad_cache = tmp_path / "cache.db"
    bad_cache.write_bytes(b"not a sqlite database")
    specs = tmp_path / "specs"
    specs.mkdir()
    (specs / "bad.json").write_text("{broken", encoding="utf-8")
    library = tmp_path / "research_library.json"
    library.write_text("{broken", encoding="utf-8")
    exports = tmp_path / "exports"
    memos = tmp_path / "memos"

    jout = platform_scout.audit_journal(bad_journal)
    assert jout["errors"]
    cout = platform_scout.audit_cache(bad_cache)
    assert cout["errors"]
    assert platform_scout._load_backlog(backlog) == {}

    res = platform_scout.run_scout(
        offline=True,
        stage_top=0,
        exports_dir=exports,
        memos_dir=memos,
        journal_db=bad_journal,
        cache_db=bad_cache,
        specs_dir=specs,
        staging_dir=tmp_path / "staging",
        approved_dir=tmp_path / "approved",
        backlog_path=backlog,
        research_library_path=library,
    )
    blob = " | ".join(res["errors"])
    assert "backlog" in blob.lower()
    assert "journal.db" in blob
    assert "cache.db" in blob
    assert "bad.json" in blob
    assert "research_library.json" in blob
    assert res["audit"]["errors"] == res["errors"]
    memo = Path(res["memo_path"]).read_text(encoding="utf-8")
    assert "Audit" in memo and "backlog" in memo.lower()


def test_loader_and_curiosity_surface_blocked_plugin_errors(tmp_path, monkeypatch):
    approved = tmp_path / "approved"
    evil = approved / "evil_plugin"
    evil.mkdir(parents=True)
    (evil / "tool.py").write_text("import subprocess\ndef run(rows, top_n=5):\n    return {'top': []}\n", encoding="utf-8")
    (evil / "SPEC.md").write_text("# evil\nMenu: - evil(rows, top_n): x\n", encoding="utf-8")

    out = loader.run_matching_approved_plugins([{"ticker": "INFY"}], approved_dir=approved)
    assert out["discovery_errors"], "blocked plugins must be reported, not silently dropped"
    assert out["discovery_errors"][0]["tool"] == "evil_plugin"
    assert out["discovery_errors"][0]["status"] == "blocked_ast"
    assert out["discovery_errors"][0]["errors"]
    assert loader.run_matching_approved_plugins([], approved_dir=approved)["discovery_errors"]

    # UI curiosity endpoint includes per-plugin errors and top-level errors.
    monkeypatch.setattr(ui_server, "APPROVED_DIR", approved)
    monkeypatch.setattr(ui_server, "STAGING_DIR", tmp_path / "staging")
    import tool_promoter

    monkeypatch.setattr(tool_promoter, "STAGING_DIR", tmp_path / "staging")
    data = ui_server.api_curiosity()
    assert data["errors"], "top-level errors must mention blocked approved plugin"
    assert any("evil_plugin" in e for e in data["errors"])
    evil_row = [p for p in data["approved_plugins"] if p["name"] == "evil_plugin"][0]
    assert evil_row["status"] == "blocked_ast"
    assert evil_row["errors"]


def test_verifier_coerces_non_integer_and_invalid_conviction_scores():
    assert coerce_conviction_score("7.5") == 7
    assert coerce_conviction_score("abc") == 0
    assert coerce_conviction_score(float("nan")) == 0
    assert coerce_conviction_score("999") == 10
    assert coerce_conviction_score(-3) == 0
    ev = {
        "ticker": "TEST",
        "conviction_score": "7.5",
        "recommended_action": "PRIORITY_WATCHLIST",
        "bull_points": [],
        "bear_risks": [],
        "one_line_verdict": "ok",
    }
    bundle = {
        "metrics": {},
        "snapshot": {"url": "https://trendlyne.com/equity/1/TEST/test/", "snapshot_status": "ok"},
        "red_flags": [],
    }
    updated, res = verify_evaluation(
        ev, bundle, {"screener", "snapshot"}, min_conviction_for_action=7
    )
    assert updated["conviction_score"] == 7
    assert res["final_action"] == "PRIORITY_WATCHLIST"
    # graph helper also tolerates malformed scores
    proposed = graph._build_proposed_actions([updated], 7)
    assert proposed and proposed[0]["conviction_score"] == 7


def test_radar_rsi_rule_respects_min_vol_ratio():
    low = {"ltp": 100.0, "rsi_14": 40.0, "vol_ratio_20d": 0.2}
    high = {"ltp": 100.0, "rsi_14": 40.0, "vol_ratio_20d": 1.2}
    rule = {"kind": "rsi_above", "value": 35.0, "min_vol_ratio": 1.0}
    assert upstox_data._eval_structured_radar_rule(rule, low) == []
    assert upstox_data._eval_structured_radar_rule(rule, high)
    assert upstox_data._eval_structured_radar_rule(
        {"kind": "rsi_below", "value": 45.0, "min_vol_ratio": 1.0}, low
    ) == []
    assert upstox_data._eval_structured_radar_rule(
        {"kind": "rsi_below", "value": 45.0, "min_vol_ratio": 1.0}, high
    )

    entries = [
        {
            "ticker": "RSI_LOWVOL",
            "revisit_trigger": "RSI turns above 35 on >= 1.0x volume",
            "trigger_rule_json": '{"kind": "rsi_above", "value": 35.0, "min_vol_ratio": 1.0}',
        }
    ]
    tech_map = {"RSI_LOWVOL": {"status": "ok", **low}}
    assert upstox_data.check_radar_price_triggers(entries, tech_map) == []
    tech_map["RSI_LOWVOL"] = {"status": "ok", **high}
    assert len(upstox_data.check_radar_price_triggers(entries, tech_map)) == 1


def test_radar_legacy_rsi_below_and_volume_prose():
    tech = {"status": "ok", "ltp": 100.0, "rsi_14": 30.0, "vol_ratio_20d": 0.5}
    entries = [
        {"ticker": "AAA", "revisit_trigger": "RSI falls below 35 on >= 1.2x volume"},
        {"ticker": "WITH_VOL", "revisit_trigger": "RSI below 35 with 1.5x volume"},
        {"ticker": "DMA_VOL", "revisit_trigger": "Above 50-DMA on 1.5x volume"},
        {"ticker": "PE_ONLY", "revisit_trigger": "PE over 20x and RSI below 35"},
    ]
    tech_map = {
        "AAA": tech,
        "WITH_VOL": {"status": "ok", "ltp": 100.0, "rsi_14": 30.0, "vol_ratio_20d": 0.5},
        "DMA_VOL": {"status": "ok", "ltp": 120.0, "dma_50": 100.0, "vol_ratio_20d": 1.0},
        "PE_ONLY": {"status": "ok", "ltp": 100.0, "rsi_14": 30.0, "vol_ratio_20d": 0.2},
    }
    first = upstox_data.check_radar_price_triggers(entries, tech_map)
    assert [f["ticker"] for f in first] == ["PE_ONLY"]  # "PE over 20x" is not a 20x volume filter
    for tk in ("AAA", "WITH_VOL", "DMA_VOL", "PE_ONLY"):
        tech_map[tk]["vol_ratio_20d"] = 1.6
    fired = upstox_data.check_radar_price_triggers(entries, tech_map)
    by_ticker = {f["ticker"]: f for f in fired}
    assert {"AAA", "WITH_VOL", "DMA_VOL", "PE_ONLY"}.issubset(by_ticker)


def test_trigger_rules_tolerate_malformed_and_zero_volume_filters():
    # Non-numeric min_vol_ratio / value must never raise; malformed volume rule fails closed.
    bad = {"kind": "rsi_above", "value": 35, "min_vol_ratio": "1.0x"}
    assert upstox_data._eval_structured_radar_rule(bad, {"ltp": 100, "rsi_14": 50, "vol_ratio_20d": 2}) == []
    assert bench_tracker.evaluate_trigger_rule(bad, {"ltp": 100, "rsi_14": 50, "vol_ratio_20d": 2})["fired"] is False
    malformed_val = {"kind": "price_above", "value": "not-a-number"}
    assert upstox_data._eval_structured_radar_rule(malformed_val, {"ltp": 100}) == []
    assert bench_tracker.evaluate_trigger_rule(malformed_val, {"ltp": 100})["fired"] is False

    # min_vol_ratio <= 0 means no volume filter, even when volume data is unavailable.
    zero = {"kind": "rsi_above", "value": 35, "min_vol_ratio": 0}
    tech_novol = {"ltp": 100, "rsi_14": 50}
    assert upstox_data._eval_structured_radar_rule(zero, tech_novol)
    assert bench_tracker.evaluate_trigger_rule(zero, tech_novol)["fired"] is True

    # One malformed radar row must not abort evaluation of other rows.
    entries = [
        {"ticker": "BAD", "revisit_trigger": "x", "trigger_rule_json": '{"kind": "rsi_above", "value": "oops"}'},
        {"ticker": "GOOD", "revisit_trigger": "RSI above 40", "trigger_rule_json": '{"kind": "rsi_above", "value": 40}'},
    ]
    tech_map = {
        "BAD": {"status": "ok", "ltp": 100, "rsi_14": 50},
        "GOOD": {"status": "ok", "ltp": 100, "rsi_14": 50},
    }
    errs: list[str] = []
    fired = upstox_data.check_radar_price_triggers(entries, tech_map, errors_out=errs)
    assert [f["ticker"] for f in fired] == ["GOOD"]


def test_bench_trigger_rule_respects_min_vol_ratio_for_rsi_and_price_below():
    tech = {
        "ltp": 100.0,
        "dma_20": 95.0,
        "dma_50": 90.0,
        "dma_200": 80.0,
        "rsi_14": 60.0,
        "macd": 1.0,
        "macd_signal": 0.5,
        "vol_ratio_20d": 0.5,
        "rs_vs_nifty_1m": 2.0,
    }
    assert bench_tracker.evaluate_trigger_rule(
        {"kind": "rsi_above", "value": 55.0, "min_vol_ratio": 1.0}, tech
    )["fired"] is False
    assert bench_tracker.evaluate_trigger_rule(
        {"kind": "rsi_below", "value": 65.0, "min_vol_ratio": 1.0}, tech
    )["fired"] is False
    assert bench_tracker.evaluate_trigger_rule(
        {"kind": "price_below", "value": 105.0, "min_vol_ratio": 1.0}, tech
    )["fired"] is False
    tech["vol_ratio_20d"] = 1.4
    assert bench_tracker.evaluate_trigger_rule(
        {"kind": "rsi_above", "value": 55.0, "min_vol_ratio": 1.0}, tech
    )["fired"] is True
    assert bench_tracker.evaluate_trigger_rule(
        {"kind": "rsi_below", "value": 65.0, "min_vol_ratio": 1.0}, tech
    )["fired"] is True
    assert bench_tracker.evaluate_trigger_rule(
        {"kind": "price_below", "value": 105.0, "min_vol_ratio": 1.0}, tech
    )["fired"] is True
    assert bench_tracker.evaluate_trigger_rule(
        {"kind": "rs_1m_positive", "min_vol_ratio": 2.0}, tech
    )["fired"] is False


def test_falling_knife_trade_plan_prose_matches_structured_rule():
    bundle = {
        "metrics": {},
        "snapshot": {
            "url": "https://trendlyne.com/equity/1/FK/fk/",
            "upstox_tech": {
                "ltp": 100.0,
                "rsi_14": 25.0,
                "pct_vs_dma50": -20.0,
                "atr_14_pct": 3.0,
                "swing_low_20d": 95.0,
            },
        },
        "red_flags": [{"code": "FALLING_KNIFE", "severity": "warning"}],
        "classification": {"entry_timing": "FALLING_KNIFE"},
    }
    plan = compute_trade_plan(bundle, track="long_term")
    rule = plan["trigger_rule"]
    assert rule["kind"] == "rsi_above"
    assert rule["min_vol_ratio"] == 1.0
    # Prose must not ask for a DMA reclaim/1.2x volume while the rule is RSI 35/1.0x.
    assert "DMA" not in plan["entry_zone"]
    assert "1.2x" not in plan["entry_zone"]
    assert "1.2x" not in plan["revisit_trigger"]
    assert "RSI" in plan["entry_zone"] and "1.0x" in plan["entry_zone"]
    assert "RSI" in plan["revisit_trigger"] and "1.0x" in plan["revisit_trigger"]


def test_insider_sast_unparseable_date_does_not_count_as_recent():
    bad_row = [
        "Acme Promoters LLP",
        "Promoter",
        "Acquisition",
        "not-a-date",
        "50,000",
        "50%",
        "0.50%",
        "120",
        "6,000,000",
        "19 Dec 2026",
        "Insider Trading",
        "Equity",
        "Market Purchase",
    ]
    out = parse_insider_sast_rows([bad_row], today=datetime(2026, 12, 28, 9, 30))
    assert out["promoter_open_mkt_buys"] == 0
    assert out["signal"] == "NEUTRAL"

    good_row = list(bad_row)
    good_row[3] = "20 Dec 2026"
    out_ok = parse_insider_sast_rows([good_row], today=datetime(2026, 12, 28, 9, 30))
    assert out_ok["promoter_open_mkt_buys"] == 1


def test_freshness_helper_legacy_schema_and_corrupt_db(tmp_path):
    import sqlite3

    legacy = tmp_path / "legacy.db"
    with sqlite3.connect(str(legacy)) as conn:
        conn.execute("CREATE TABLE journal_entries (ticker TEXT, run_date TEXT)")
        conn.execute("INSERT INTO journal_entries VALUES (?, ?)", ("LEGACY", "2026-12-27T09:00:00"))
        conn.commit()
    seen = graph._recently_seen_tickers(legacy, days=3, now=datetime(2026, 12, 28, 10, 0, 0))
    assert "LEGACY" in seen

    bad = tmp_path / "bad.db"
    bad.write_bytes(b"not a sqlite database")
    errs: list[str] = []
    seen_bad = graph._recently_seen_tickers(bad, errors_out=errs)
    assert seen_bad == set()
    assert errs and "freshness" in errs[0]


def test_peak_since_entry_normalizes_timestamp_entry_date():
    candles = [
        {"date": "2026-12-23", "close": 100.0},
        {"date": "2026-12-24", "close": 120.0},
        {"date": "2026-12-25", "close": 110.0},
    ]
    assert bench_tracker._peak_since(candles, "2026-12-24T09:15:00") == 120.0
    assert bench_tracker._peak_since(candles, "   ") is None
