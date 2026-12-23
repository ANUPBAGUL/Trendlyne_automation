"""Offline contract test for declarative connector: sector_analysis."""

from __future__ import annotations

import json
from pathlib import Path

from tl_tools.core import read_only_fetch


def test_connector_spec_is_allowlisted_and_safe():
    spec_path = Path(__file__).resolve().parent / "connector_spec.json"
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    assert spec["name"] == 'sector_analysis'
    assert spec["mode"] in ("table", "cards", "json")
    read_only_fetch.validate_allowed_url(spec["url"])
    assert float(spec.get("ttl_hours", 0)) >= 0.5
    assert int(spec.get("max_items", 0)) <= read_only_fetch.MAX_ITEMS_CAP
    assert int(spec.get("max_chars", 0)) <= read_only_fetch.MAX_CHARS_CAP
