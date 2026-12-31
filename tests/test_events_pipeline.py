"""Offline tests for deterministic unified events pipeline."""

from __future__ import annotations

from pathlib import Path

from tl_tools.core import events
from tl_tools.core.pit import PITStore


def test_event_normalization_classification_polarity_and_materiality():
    ev = events.normalize_event(
        ticker="INFY", source="nse_filing", event_type="", title="Order win: bagged contract worth Rs 500 Cr",
        summary="Large order awarded", event_date="29-Dec-2026", knowledge_time="2026-12-29T10:00:00", verified=True,
    )
    assert ev["event_type"] == "order_win"
    assert ev["polarity"] == "positive"
    assert ev["event_date"] == "2026-12-29"
    assert 0.0 < ev["materiality_score"] <= 1.0
    assert ev["verified"] is True and ev["source_reliability"] == 0.95

    neg = events.normalize_event(ticker="XYZ", source="nse_filing", event_type="", title="CFO resignation; auditor qualified opinion", event_date="2026-12-29")
    assert neg["event_type"] == "mgmt_change"
    assert neg["polarity"] == "negative"
    assert neg["severity"] in ("critical", "high")
    assert neg["materiality_score"] > 0.4


def test_adapters_parse_existing_payload_shapes():
    ann = {"source": "BSE", "items": [
        {"headline": "Board approves capex for new plant", "date": "2026-12-20", "category": "Capex", "url": "https://example.invalid/x"},
        {"title": "Quarterly results Q2", "desc": "Revenue growth 15%", "date": "2026-12-22"},
    ]}
    evs = events.events_from_stock_announcements(ann, "ABC", "ABC Ltd", knowledge_time="2026-12-29T10:00:00")
    assert len(evs) == 2
    assert evs[0]["source"] == "bse_filing" and evs[0]["event_type"] in ("capex", "order_win")
    assert evs[1]["event_type"] == "results"

    bundle = {
        "snapshot": {
            "matched_events": [{"headline": "Order win from NHAI", "source": "market_insight", "date": "2026-12-21", "polarity": "positive"}],
            "delivery": {"delivery_chg_pp": 6.5, "latest_delivery_pct": 58.0},
            "shareholding": {"qoq_change_pct": {"fii": 0.8, "mf": -0.6}, "promoter_pledge_pct": 12.0},
            "insider_sast": {"promoter_open_mkt_buys": 2, "promoter_disposals": 1},
            "consensus": {"upside_pct": 18.0, "target_price": 1800},
            "deals": {"items": [{"side": "BUY", "detail": "bulk deal"}, {"side": "SELL"}]},
            "corporate_actions": {"events": [{"subject": "Bonus 1:1", "ex_date": "2026-12-30"}]},
            "recent_triggers": ["2026-12-20: Board approved capacity expansion"],
        }
    }
    b_ev = events.events_from_bundle(bundle, "ABC", "ABC Ltd", as_of="2026-12-29", knowledge_time="2026-12-29T10:00:00")
    types = {e["event_type"] for e in b_ev}
    sources = {e["source"] for e in b_ev}
    assert "flow" in types and "governance" in types and "insider" in types
    assert "delivery" in sources and "shareholding" in sources and "news_headline" in sources
    assert all("event_date" in e and "knowledge_time" in e for e in b_ev)

    alpha_ctx = {
        "discover_alerts": {"catalysts": [{"stock": "ABC", "headline": "Receives USFDA approval", "date": "2026-12-23"}]},
        "broker_actions": [{"symbol": "ABC", "broker": "BrokerX", "action": "Upgrade to Buy"}],
        "group_insider": {"promoter_market_buys": [{"stock": "ABC Ltd"}]},
    }
    a_ev = events.events_from_trendlyne_alpha(alpha_ctx, "ABC", "ABC Ltd", as_of="2026-12-29", knowledge_time="2026-12-29T10:00:00")
    assert len(a_ev) == 3
    assert any(e["source"] == "broker_action" and e["polarity"] == "positive" for e in a_ev)

    cal = events.events_from_upcoming_calendar("ABC", {"by_ticker": {"ABC": [{"date": "2027-01-10", "purpose": "Q3 results", "is_binary": True}]}}, "ABC Ltd", as_of="2026-12-29")
    assert len(cal) == 1 and cal[0]["source"] == "upcoming_event" and cal[0]["verified"] is True


def test_store_exact_near_dedupe_and_higher_reliability_keeps(tmp_path: Path):
    store = events.EventStore(tmp_path / "journal.db")
    e1 = events.normalize_event(ticker="ABC", source="discover_alert", event_type="regulatory", title="Receives USFDA approval for new drug", event_date="2026-12-20", knowledge_time="2026-12-20T10:00:00", verified=False)
    r1 = store.upsert_event(e1)
    assert r1["created"] is True

    # exact duplicate
    r2 = store.upsert_event(e1)
    assert r2["created"] is False and r2["merged"] is True and r2["reason"] == "exact_duplicate"

    # near duplicate from more reliable official source on nearby date
    e2 = events.normalize_event(ticker="ABC", source="nse_filing", event_type="regulatory", title="Receives USFDA approval for new drug product", event_date="2026-12-21", knowledge_time="2026-12-21T10:00:00", verified=True)
    r3 = store.upsert_event(e2)
    assert r3["created"] is False and r3["merged"] is True and r3["reason"] == "near_duplicate"
    rows = store.list_events(ticker="ABC")
    assert len(rows) == 1
    assert rows[0]["source"] == "nse_filing" and rows[0]["verified"] is True

    # different ticker not merged
    e3 = events.normalize_event(ticker="XYZ", source="nse_filing", title="Receives USFDA approval for new drug", event_date="2026-12-20")
    assert store.upsert_event(e3)["created"] is True
    assert store.get_counts()["total"] == 2


def test_event_store_pit_and_malformed_handling(tmp_path: Path):
    store = events.EventStore(tmp_path / "journal.db")
    bad = store.upsert_event({"ticker": "", "title": ""})
    assert bad["created"] is False and bad.get("error")
    ev = events.normalize_event(ticker="INFY", source="nse_filing", title="Q2 results announced", event_date="2026-12-20", knowledge_time="2026-12-20T10:00:00")
    store.upsert_event(ev)

    pit = PITStore(tmp_path / "pit.db")
    assert store.to_pit(pit, ev) is True
    hist = pit.get_history("INFY", "event:results")
    assert len(hist) == 1 and hist[0]["valid_time"] == "2026-12-20"

    # malformed adapter payloads never raise
    assert events.events_from_stock_announcements({"items": [None, "plain text"]}, "INFY")
    assert events.events_from_stock_sections({}, "INFY") == []
    assert events.events_from_market_bundle({"snapshot": {"matched_events": "bad"}}, "INFY") == []


def test_persist_events_from_state_no_network(tmp_path: Path):
    state = {
        "all_snapshots": [{
            "ticker": "ABC", "stock_name": "ABC Ltd", "snapshot": {},
            "matched_events": [{"headline": "Order win worth Rs 100 Cr", "date": "2026-12-28", "polarity": "positive"}],
            "delivery": {"delivery_chg_pp": 7.0, "latest_delivery_pct": 55.0},
        }],
        "market_events": {"broker_actions": [{"symbol": "ABC", "action": "Upgrade"}], "discover_alerts": {"catalysts": [{"stock": "ABC", "headline": "New product launch"}]}},
        "upcoming_events_data": {"by_ticker": {"ABC": [{"date": "2027-01-10", "purpose": "Q3 results"}]}},
    }
    res = events.persist_events_from_state(state, db_path=tmp_path / "journal.db", knowledge_time="2026-12-29T10:00:00")
    assert res["created"] >= 3
    assert res["counts"]["total"] >= 3
    # idempotent second call
    res2 = events.persist_events_from_state(state, db_path=tmp_path / "journal.db", knowledge_time="2026-12-29T10:30:00")
    assert res2["created"] == 0


def test_discover_alerts_never_leak_across_tickers_or_substrings():
    alpha_ctx = {
        "discover_alerts": {
            "risks": [
                {
                    "stock": "Vedanta Oil and Gas Ltd. - 544782",
                    "headline": "Resignation of Chief Financial Officer",
                    "date": "2026-12-28",
                },
                {
                    "stock": "ACCLAIM Ltd",
                    "headline": "Regulatory penalty",
                    "date": "2026-12-28",
                },
                {
                    "stock": "Reliance Power Ltd",
                    "headline": "Debt default notice",
                    "date": "2026-12-28",
                },
                {
                    "symbol": "OTHER",
                    "stock": "CCL",
                    "headline": "Mismatched symbol alert",
                    "date": "2026-12-28",
                },
                {
                    "stock": "CCL Products (India) Ltd (CCL)",
                    "headline": "Actual CCL risk alert",
                    "date": "2026-12-28",
                },
            ],
            "catalysts": [
                {
                    "stock": "Olectra Greentech Ltd",
                    "headline": "Order win",
                    "date": "2026-12-28",
                },
            ],
        },
        "broker_actions": [
            {"symbol": "OTHER", "broker": "X", "action": "Downgrade for CCL"},
        ],
    }

    for tk, nm in (("HINDZINC", "Hindustan Zinc Ltd"), ("PGHL", "Procter & Gamble Health Ltd"), ("VRLLOG", "VRL Logistics Ltd")):
        assert events.events_from_trendlyne_alpha(alpha_ctx, tk, nm, as_of="2026-12-30") == []

    assert events.events_from_trendlyne_alpha(alpha_ctx, "RELIANCE", "Reliance Industries Ltd", as_of="2026-12-30") == []

    ccl_evs = events.events_from_trendlyne_alpha(alpha_ctx, "CCL", "CCL Products (India) Ltd", as_of="2026-12-30")
    assert [e["title"] for e in ccl_evs] == ["Actual CCL risk alert"]
    assert ccl_evs[0]["polarity"] == "negative"

    olectra_evs = events.events_from_trendlyne_alpha(alpha_ctx, "OLECTRA", "Olectra Greentech Ltd", as_of="2026-12-30")
    assert [e["title"] for e in olectra_evs] == ["Order win"]
    assert olectra_evs[0]["source"] == "discover_alert"

    # Free-text string fallback still matches by word boundary only
    assert events._match_stock_text("CCL announces buyback", "CCL", "CCL Products (India) Ltd") is True
    assert events._match_stock_text("ACCLAIM announces buyback", "CCL", "CCL Products (India) Ltd") is False

