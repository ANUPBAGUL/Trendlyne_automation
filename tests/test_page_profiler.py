"""Offline unit tests for read_only_fetch, page_profiler, and tiered tool_promoter."""

from __future__ import annotations

from pathlib import Path

import pytest

import page_profiler
import tool_promoter
from tl_tools.core import read_only_fetch
from tl_tools.core.cache import TTLCache


def test_validate_allowed_url_blocks_unsafe_targets():
    assert read_only_fetch.validate_allowed_url("https://trendlyne.com/equity/group-insider-trading-sast/")
    assert read_only_fetch.validate_allowed_url("https://api.upstox.com/v3/historical-candle/x")

    for bad in (
        "http://trendlyne.com/foo",
        "https://evil.example.com/data",
        "https://127.0.0.1:8765/api/health",
        "https://localhost/secret",
        "https://user:pass@trendlyne.com/foo",
        "https://169.254.169.254/latest/meta-data/",
    ):
        with pytest.raises(ValueError):
            read_only_fetch.validate_allowed_url(bad)


def test_parse_table_and_cards_extract_caps_and_tickers():
    raw_table = {
        "headers": ["Company", "Action", "Value"],
        "rows": [
            {"cells": ["Infosys", "Buy", "12 Cr"], "href": "https://trendlyne.com/equity/630/INFY/infosys-ltd/"},
            {"cells": ["TCS", "Sell", "4 Cr"], "href": "/equity/100/TCS/tcs-ltd/"},
        ],
    }
    tbl = read_only_fetch.parse_table_extract(
        raw_table,
        source="insider_test",
        url="https://trendlyne.com/equity/group-insider-trading-sast/",
        column_map={"company": "Company", "action": 1, "value": "Value"},
    )
    assert tbl["status"] == "ok"
    assert tbl["item_count"] == 2
    assert tbl["items"][0]["ticker"] == "INFY"
    assert tbl["items"][0]["action"] == "Buy"

    cards = read_only_fetch.parse_cards_extract(
        [
            {"company": "BEL", "href": "/equity/50/BEL/bel/", "text": "B BEL wins order worth Rs 440 Cr"},
        ],
        source="cards_test",
        url="https://trendlyne.com/conference-calls/",
    )
    assert cards["status"] == "ok"
    assert cards["items"][0]["ticker"] == "BEL"
    assert cards["items"][0]["summary"].startswith("BEL wins")


def test_fetch_public_json_uses_get_cache_and_json_path(tmp_path: Path):
    calls = []

    class FakeResp:
        status_code = 200

        def json(self):
            return {"data": {"rows": [{"symbol": "INFY", "ltp": 1500, "extra": "drop"}]}}

    def fake_get(url, headers=None, timeout=15):
        calls.append((url, headers))
        return FakeResp()

    cache = TTLCache(db_path=tmp_path / "cache.db")
    r1 = read_only_fetch.fetch_public_json(
        "https://api.bseindia.com/BseIndiaAPI/test",
        source="bse_test",
        json_path="data.rows",
        fields=["symbol", "ltp"],
        cache=cache,
        http_get=fake_get,
    )
    assert r1["status"] == "ok"
    assert r1["cache_hit"] is False
    assert r1["items"] == [{"symbol": "INFY", "ltp": 1500}]
    assert len(calls) == 1

    r2 = read_only_fetch.fetch_public_json(
        "https://api.bseindia.com/BseIndiaAPI/test",
        source="bse_test",
        json_path="data.rows",
        fields=["symbol", "ltp"],
        cache=cache,
        http_get=fake_get,
    )
    assert r2["cache_hit"] is True
    assert len(calls) == 1


def test_write_connector_bundle_and_tiered_classification(tmp_path: Path):
    staging = tmp_path / "staging"
    out_dir = page_profiler.write_connector_bundle(
        "insider_trades_test",
        {
            "name": "insider_trades_test",
            "url": "https://trendlyne.com/equity/group-insider-trading-sast/",
            "mode": "table",
            "ttl_hours": 4,
            "max_items": 10,
        },
        staging_dir=staging,
    )
    assert (out_dir / "connector_spec.json").is_file()
    gate = tool_promoter.validate_staged_tool("insider_trades_test", staging_dir=staging, run_pytest=True)
    assert gate["passed"] is True, gate["errors"]
    assert gate["risk_tier"] == "TIER_B_LIVE_CONNECTOR"

    pure = staging / "pure_filter"
    pure.mkdir()
    (pure / "tool.py").write_text("from tl_tools.core.rules import rank_candidates\ndef run(rows, top_n=5): return {'top': []}\n", encoding="utf-8")
    assert tool_promoter.classify_risk_tier(pure) == "TIER_A_PURE_FILTER"

    bad = staging / "evil_mod"
    bad.mkdir()
    (bad / "tool.py").write_text("import subprocess\ndef run(rows, top_n=5): return {}\n", encoding="utf-8")
    assert tool_promoter.classify_risk_tier(bad) == "TIER_C_BLOCKED"


def test_handoff_ticket_written_for_locked_or_complex_page(tmp_path: Path):
    ticket = page_profiler.write_handoff_ticket(
        "paid_page",
        {
            "url": "https://trendlyne.com/paid/",
            "title": "Locked Feature",
            "locked": True,
            "table_count": 0,
            "card_count": 0,
            "body_excerpt": "Subscribe to unlock this table",
        },
        requests_dir=tmp_path / "requests",
    )
    assert ticket.is_file()
    content = ticket.read_text(encoding="utf-8")
    assert "zero bypass enforced" in content
    assert "https://trendlyne.com/paid/" in content
