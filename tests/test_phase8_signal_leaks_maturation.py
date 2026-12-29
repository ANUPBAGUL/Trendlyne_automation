"""Phase 8 tests: signal-leak fixes + automated outcome maturation."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

import graph
import journal_review
import run_maturation
import thesis_review
import ui_server
from tl_tools.core.verifier import verify_evaluation


def test_market_context_grounds_macro_claims_and_keeps_guard_fail_closed():
    pulse = {
        "global_macro": {
            "status": "ok",
            "backdrop": {"stance": "HEADWIND"},
            "assets": {"BRENT": {"pct_change": -7.4}, "USDINR": {"pct_change": 1.1}},
        },
        "india_vix": 12.95,
        "fii_dii_net_cr": {"fii": 1298.0, "dii": -442.0},
        "tickertape_mmi": {"value": 43.5, "zone": "FEAR"},
        "top_sectors": ["PHARMA (1M +8.4%)"],
        "weak_sectors": ["IT (1M -4.5%)"],
        "top_headlines": ["noise should not enter verifier bundle"],
        "source_url": "https://trendlyne.com/markets-today/",
    }
    ctx = graph._market_evidence_context(
        pulse, {"stance": "NEUTRAL", "score": 0.25, "sub_regime": "SIDEWAYS_CHOP"}
    )
    assert "global_macro" in ctx
    assert "india_vix" in ctx and ctx["india_vix"] == 12.95
    assert "top_headlines" not in ctx and "source_url" not in ctx
    # Timestamps/free text/error strings must never leak into numeric grounding context.
    dirty = {
        "global_macro": {
            "status": "ok", "captured_at": "2026-12-29T10:11:12", "errors": ["BRENT:http_500"],
            "assets": {"BRENT": {"price": 88.9, "chg_1m_pct": -7.4, "note": "29 Dec"}},
        },
        "nifty_trend": {"as_of": "2026-12-28", "ltp": 25390.65, "rsi_14": 48.6},
        "gift_nifty_note": "Gift Nifty is trading 0.09% higher than NIFTY 50",
        "broad_indices": {"BANKNIFTY": {"as_of": "2026-12-28", "ret_1m_pct": -0.23, "ltp": 63391.75}},
        "top_headlines": ["29 things"], "source_url": "https://x/2026/12/29",
    }
    clean = graph._market_evidence_context(dirty, {})
    blob = json.dumps(clean)
    assert "captured_at" not in blob and "2026-12-29" not in blob and "http_500" not in blob
    assert clean["nifty_trend"]["ltp"] == 25390.65
    assert clean["gift_nifty_pct"] == 0.09
    assert clean["broad_indices"]["BANKNIFTY"]["ret_1m_pct"] == -0.23
    # Timestamp/free-text numbers cannot ground a stock [screener] claim; tag scoping rejects 29.
    b_time = {
        "ticker": "HINDZINC",
        "metrics": {},
        "snapshot": {"url": "https://trendlyne.com/equity/123/HINDZINC/x/", "snapshot_status": "ok"},
        "red_flags": [],
        "market_context": {"captured_at": "2026-12-29T10:11:12", "gift_nifty_note": "0.09% higher than 29"},
    }
    ev_time = {
        "ticker": "HINDZINC", "conviction_score": 6,
        "bull_points": ["RSI 29 oversold [screener]"],
        "bear_risks": ["Gift Nifty -0.09% [market_pulse]"],
        "recommended_action": "TRACK_WAIT_FOR_ENTRY", "one_line_verdict": "Wait.",
    }
    _, res_time = verify_evaluation(ev_time, b_time, executed_sources={"screener", "market_pulse"})
    assert 29.0 in res_time["unverified_numbers"]
    assert 0.09 not in res_time["unverified_numbers"]

    bundle = {
        "ticker": "HINDZINC",
        "metrics": {"Durability Score": 95.0},
        "snapshot": {
            "url": "https://trendlyne.com/equity/123/HINDZINC/hindustan-zinc/",
            "snapshot_status": "ok",
        },
        "red_flags": [],
        "market_context": ctx,
    }
    ev = {
        "ticker": "HINDZINC",
        "conviction_score": 6,
        "bull_points": ["Durability 95 [screener]"],
        "bear_risks": ["Brent -7.4% macro headwind [global_macro]"],
        "recommended_action": "TRACK_WAIT_FOR_ENTRY",
        "one_line_verdict": "Wait for breakout confirmation.",
    }
    updated, res = verify_evaluation(ev, bundle, executed_sources={"screener", "global_macro"})
    assert res["unverified_numbers"] == []
    assert res["action_downgraded"] is False
    assert updated["recommended_action"] == "TRACK_WAIT_FOR_ENTRY"

    # Without market context the same ungrounded claim remains fail-closed.
    bundle_no_macro = dict(bundle)
    bundle_no_macro.pop("market_context")
    _, res2 = verify_evaluation(ev, bundle_no_macro, executed_sources={"screener", "global_macro"})
    assert -7.4 in res2["unverified_numbers"]


def test_derived_research_sources_allow_lenses_tag_only_when_discovery_ran():
    assert graph._derived_research_sources({}) == set()
    sources = graph._derived_research_sources(
        {"discovery_pool": {"members": {"CCL": {"lenses": ["valuation_reset"]}}}}
    )
    assert {"lenses", "scorecard", "axes"}.issubset(sources)

    bundle = {
        "ticker": "CCL",
        "metrics": {},
        "snapshot": {
            "url": "https://trendlyne.com/equity/999/CCL/ccl-products/",
            "snapshot_status": "ok",
        },
        "red_flags": [],
    }
    ev = {
        "ticker": "CCL",
        "conviction_score": 5,
        "bull_points": ["Valuation reset vs history [lenses]"],
        "bear_risks": ["Headwind macro [global_macro]"],
        "recommended_action": "ALERT_ONLY",
        "one_line_verdict": "Watch valuation reset.",
    }
    _, res = verify_evaluation(
        ev,
        bundle,
        executed_sources={"screener", "global_macro", *sources},
    )
    assert res["invalid_sources"] == []
    _, res_without = verify_evaluation(
        ev,
        bundle,
        executed_sources={"screener", "global_macro"},
    )
    assert "lenses" in res_without["invalid_sources"]


def test_llm_usage_errors_surface_in_aggregate_and_report():
    stats = {
        "calls": 1,
        "attempts": 1,
        "retries": 0,
        "timeouts": 0,
        "elapsed_ms": 50,
        "error_types": ["GoogleAPIError"],
    }
    usage = graph._merge_llm_usage({}, "analyst", stats, None)
    assert "GoogleAPIError" in usage.get("error_types", [])
    md = graph._format_llm_usage_markdown(usage)
    assert "GoogleAPIError" in md
    assert "calls=1" in md


def test_report_marks_fallback_and_suppresses_limit_order_for_watch_only():
    state = {
        "user_goal": "Find compounders",
        "selected_screener": "quality_growth",
        "attempt": 1,
        "applied_filters": {},
        "evaluations": [
            {
                "ticker": "HINDZINC",
                "stock_name": "Hindustan Zinc",
                "conviction_score": 6,
                "quality_grade": "A",
                "entry_timing": "WAIT",
                "track": "long_term",
                "recommended_action": "TRACK_WAIT_FOR_ENTRY",
                "one_line_verdict": "Wait for breakout.",
                "entry_zone": "536.8 - 540.0",
                "invalidation_price": 511.73,
                "target_price": 558.2,
                "target_source": "swing_high_20d",
                "risk_pct": 3.26,
                "reward_pct": 5.53,
                "rr_ratio": 1.7,
                "size_tier": "NONE",
                "size_tier_cap": "HALF",
                "entry_discipline": {
                    "status": "ALLOW",
                    "order_type": "LIMIT",
                    "limit_price": 528.95,
                    "max_participation_pct_of_adv": 5.0,
                    "note": "LIMIT orders only",
                },
                "llm_fallback": True,
            }
        ],
        "verification_results": [],
        "proposed_actions": [],
    }
    md = graph.format_markdown_report(state)
    assert "LLM fallback" in md or "Deterministic fallback" in md
    assert "NO ACTIVE ORDER" in md
    assert "LIMIT limit 528.95" not in md


def test_maturation_orchestrator_writes_status_and_handles_errors(tmp_path, monkeypatch):
    status_path = tmp_path / "maturation_status.json"
    calls = {}

    def fake_thesis(**kwargs):
        calls["thesis"] = kwargs
        return {
            "status": "ok",
            "calibration_status": "PRIOR_ONLY",
            "paper_gate": {"status": "PAPER_ONLY"},
            "pool": {"observations": 27, "matured": 0, "written": 0},
            "theses": {"matured": 1, "written": 1},
            "calibration_saved": True,
            "report_path": "/tmp/thesis_review.md",
            "warnings": ["FETCH_ISSUES: partial"],
            "errors": [],
        }

    def fake_journal(horizons, *, save=True, fetch_candles=None, as_of=None, cache=None):
        calls["journal"] = {
            "horizons": horizons, "save": save, "has_fetch": fetch_candles is not None,
            "as_of": as_of, "has_cache": cache is not None,
        }
        return {
            "status": "ok",
            "rows": [],
            "summary_path": "/tmp/journal_reviews.json",
            "report_path": "/tmp/journal_review.md",
            "warnings": [],
            "errors": [],
        }

    monkeypatch.setattr(thesis_review, "run_thesis_review", fake_thesis)
    monkeypatch.setattr(journal_review, "run_reviews", fake_journal)

    res = run_maturation.run_maturation(
        as_of=date.today().isoformat(),
        online=False,
        save=True,
        status_path=status_path,
        journal_fetch_candles=lambda key: ([], "injected"),
    )
    assert res["status"] == "ok"
    assert calls["thesis"]["offline"] is True
    assert calls["thesis"]["save"] is True
    assert calls["journal"]["has_fetch"] is True
    assert calls["journal"]["as_of"] is not None and calls["journal"]["as_of"].hour == 0
    assert status_path.is_file()
    saved = json.loads(status_path.read_text(encoding="utf-8"))
    assert saved["schema_version"] == 1
    assert saved["status"] == "ok"
    assert saved["thesis"]["calibration_status"] == "PRIOR_ONLY"
    assert saved["thesis"]["paper_gate_status"] == "PAPER_ONLY"
    assert saved["journal"]["status"] == "ok"
    assert saved["errors"] == []

    # Offline without injected journal fetch skips journal network work honestly.
    calls.clear()
    res_skip = run_maturation.run_maturation(
        as_of=date.today().isoformat(),
        online=False,
        save=False,
        status_path=tmp_path / "skip.json",
        journal_fetch_candles=None,
    )
    assert res_skip["status"] == "ok"
    assert res_skip["journal"]["status"] == "skipped_offline"
    assert "journal" not in calls
    assert not (tmp_path / "skip.json").exists()

    # Failure is surfaced as partial with errors; status JSON still written when save=True.
    def boom(**kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(thesis_review, "run_thesis_review", boom)
    res_err = run_maturation.run_maturation(
        as_of=date.today().isoformat(),
        online=False,
        save=True,
        status_path=tmp_path / "err.json",
        run_journal=False,
    )
    assert res_err["status"] == "partial"
    assert any("thesis_review: RuntimeError" in e for e in res_err["errors"])
    assert (tmp_path / "err.json").is_file()

    # Invalid / future as_of fails closed.
    with pytest.raises(ValueError):
        run_maturation.run_maturation(as_of="2026-13-99", save=False, run_journal=False, status_path=tmp_path / "bad.json")
    with pytest.raises(ValueError):
        run_maturation.run_maturation(as_of="2099-01-01", save=False, run_journal=False, status_path=tmp_path / "future.json")


def test_journal_review_as_of_memo_budget_and_truncation(monkeypatch):
    from datetime import datetime

    class FakeJournal:
        def __init__(self, entries):
            self.entries = entries
            self.calls = []

        def list_due_reviews(self, horizon_days=90, as_of=None):
            self.calls.append({"horizon_days": horizon_days, "as_of": as_of})
            return list(self.entries)

    entries = [
        {"ticker": f"SYM{i}", "run_date": "2026-01-01", "ltp_at_call": 100.0, "action": "TRACK_WAIT_FOR_ENTRY"}
        for i in range(3)
    ]
    fake_j = FakeJournal(entries)
    monkeypatch.setattr(journal_review, "resolve_instrument_key", lambda t, isin=None: t)
    fetch_calls = []
    candles = [
        {"date": "2026-01-01", "open": 100, "high": 101, "low": 99, "close": 100},
        {"date": "2026-02-02", "open": 102, "high": 104, "low": 101, "close": 103},
        {"date": "2026-04-02", "open": 105, "high": 108, "low": 104, "close": 107},
        {"date": "2026-12-31", "open": 110, "high": 112, "low": 109, "close": 111},
    ]

    def fake_fetch(key):
        fetch_calls.append(key)
        return (list(candles), "ok")

    as_of = datetime(2026, 12, 29)
    res = journal_review.run_reviews(
        [30, 30, 90, 999, "bad"],
        journal=fake_j,
        fetch_candles=fake_fetch,
        as_of=as_of,
        save=False,
        max_entries=3,
        max_tickers=2,
    )
    assert fake_j.calls and fake_j.calls[0]["as_of"] == as_of
    assert fake_j.calls[0]["horizon_days"] == 30
    assert {r["horizon_days"] for r in res["rows"]} == {30, 90}
    assert res["truncated_entries"] == 0
    # Benchmark fetched once + at most max_tickers distinct stock keys (memoized across horizons).
    assert fetch_calls[0] == journal_review.NIFTY500_KEY
    assert len(fetch_calls) == 1 + 2
    assert res["fetch_budget_skipped"] >= 1
    assert any("REVIEW_FETCH_BUDGET" in w for w in res["warnings"])

    fetch_calls.clear()
    res_trunc = journal_review.run_reviews(
        [30], journal=fake_j, fetch_candles=fake_fetch, as_of=as_of, save=False,
        max_entries=2, max_tickers=3,
    )
    assert res_trunc["truncated_entries"] == 1
    assert any("REVIEW_ENTRIES_TRUNCATED" in w for w in res_trunc["warnings"])
    assert len({r["ticker"] for r in res_trunc["rows"]}) == 2


def test_scheduler_allowlist_includes_outcome_maturation_task():
    import re as _re

    from pydantic import ValidationError

    assert "TrendlyneOutcomeMaturation" in ui_server._ALLOWED_TASKS
    meta = ui_server._ALLOWED_TASKS["TrendlyneOutcomeMaturation"]
    script = Path(ui_server.config.BASE_DIR) / meta["script"]
    assert script.is_file(), f"Missing scheduler script {script}"
    text = script.read_text(encoding="utf-8")
    # Every registered flag must be an actual param declared in the script.
    declared = {m.lower() for m in _re.findall(r"\[(?:switch|string)\]\s*\$(\w+)", text)}
    reg_flags = {a.lstrip("-").lower() for a in meta["register_args"] if a.startswith("-")}
    assert {"registerweekdaytask"} <= reg_flags
    assert reg_flags <= declared
    assert "run_maturation.py" in text and "--offline" in text and "-Online" in text
    req = ui_server.SchedulerActionRequest(task="TrendlyneOutcomeMaturation", confirm=True)
    assert req.task == "TrendlyneOutcomeMaturation"
    assert ui_server.SchedulerActionRequest(task="TrendlyneOutcomeMaturation").confirm is False
    with pytest.raises(ValidationError):
        ui_server.SchedulerActionRequest(task="ArbitraryTask", confirm=True)
