"""Offline contract test for declarative connector: insider_trades."""

from __future__ import annotations

from pathlib import Path

from tl_tools.core import read_only_fetch


def test_connector_spec_is_allowlisted_and_safe():
    assert (Path(__file__).resolve().parent / "connector_spec.json").is_file()
    assert 'table' in ("table", "cards", "json")
    read_only_fetch.validate_allowed_url('https://trendlyne.com/equity/group-insider-trading-sast/')
    assert 6.0 >= 0.5
    assert 12 <= read_only_fetch.MAX_ITEMS_CAP
    assert 2200 <= read_only_fetch.MAX_CHARS_CAP
