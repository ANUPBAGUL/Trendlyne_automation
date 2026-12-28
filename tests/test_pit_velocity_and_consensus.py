"""Offline tests for PIT velocity reading, consensus-upside PIT lookup & signal card wiring."""

from __future__ import annotations

from pathlib import Path

from tl_tools.core.divergence import compute_pit_velocities
from tl_tools.core.pit import PITStore, latest_numeric_by_ticker, open_pit_store_if_exists
from tl_tools.core.signal_card import build_signal_card


def test_pit_velocity_and_consensus_lookup_helpers(tmp_path: Path):
    db = tmp_path / "pit.db"
    assert open_pit_store_if_exists(db) is None  # never creates DB from read path
    store = PITStore(db)
    # durability improved +6 over ~30 days
    store.record_snapshot("INFY", "screener_dvm", {"Durability Score": 70, "Valuation Score": 50}, valid_time="2026-11-01", knowledge_time="2026-11-01T10:00:00")
    store.record_snapshot("INFY", "screener_dvm", {"Durability Score": 76, "Valuation Score": 55}, valid_time="2026-12-01", knowledge_time="2026-12-01T10:00:00")
    store.record_snapshot("INFY", "consensus", {"upside_pct": 22.0}, valid_time="2026-12-01", knowledge_time="2026-12-01T10:00:00")
    store.record_snapshot("TCS", "consensus", {"metrics": {"upside_pct": 14.9}}, valid_time="2026-12-01", knowledge_time="2026-12-01T10:00:00")

    store2 = open_pit_store_if_exists(db)
    assert store2 is not None
    vel = compute_pit_velocities("INFY", pit_store=store2, as_of="2026-12-02T00:00:00")
    assert vel["status"] == "ok"
    assert vel["deltas"]["durability_delta"]["delta"] == 6.0
    cmap = latest_numeric_by_ticker(store2, "consensus", "upside_pct", ["INFY", "TCS", "MISSING"], as_of="2026-12-02T00:00:00")
    assert cmap == {"INFY": 22.0, "TCS": 14.9}

    bundle = {
        "ticker": "INFY",
        "metrics": {"Durability Score": 76, "Valuation Score": 55, "Stock": "Infosys"},
        "snapshot": {"url": "https://trendlyne.com/equity/630/INFY/infosys-ltd/", "snapshot_status": "ok", "upstox_tech": {"ltp": 1500.0}},
        "red_flags": [],
    }
    card = build_signal_card(bundle, pit_velocities=vel)
    lines = card["bull_signals"] + card["bear_signals"]
    assert any("[pit_velocity]" in ln for ln in lines)
    assert "pit_velocities" not in card["data_gaps"]
    card_missing = build_signal_card(bundle, pit_velocities=None)
    assert "pit_velocities" in card_missing["data_gaps"]
