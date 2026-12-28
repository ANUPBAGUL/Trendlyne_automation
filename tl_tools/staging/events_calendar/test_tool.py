"""Offline contract test for declarative connector: events_calendar."""

from __future__ import annotations

from pathlib import Path

from tl_tools.core import read_only_fetch


def test_connector_spec_is_allowlisted_and_safe():
    spec_path = Path(__file__).resolve().parent / "connector_spec.json"
    spec = read_only_fetch.validate_connector_spec_file(spec_path, expected_name='events_calendar')
    assert spec["name"] == 'events_calendar'
    assert spec["mode"] in ("table", "cards", "json")
