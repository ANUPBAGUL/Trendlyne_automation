"""Offline tests for new Backtest Lab, Radar & Audit, and Promoted Plugins UI endpoints."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

import ui_server


def test_ui_has_zero_innerhtml_and_new_tabs():
    app_js = Path("ui/app.js").read_text(encoding="utf-8")
    assert ".innerHTML" not in app_js
    assert "renderRadarView" in app_js
    assert "renderBacktestsView" in app_js

    html = Path("ui/index.html").read_text(encoding="utf-8")
    assert 'data-view="radar"' in html
    assert 'data-view="backtests"' in html
    assert 'id="view-radar"' in html
    assert 'id="view-backtests"' in html


def test_new_dashboard_endpoints_respond_cleanly():
    client = TestClient(ui_server.app, base_url="http://127.0.0.1:8765")

    r_bt = client.get("/api/backtests")
    assert r_bt.status_code == 200
    bt_data = r_bt.json()
    assert "results" in bt_data
    assert "MIDCAP" in bt_data["groups"]
    assert "12M" in bt_data["freqs"]

    r_rd = client.get("/api/radar")
    assert r_rd.status_code == 200
    rd_data = r_rd.json()
    assert "radar_count" in rd_data and "audit_count" in rd_data

    r_cur = client.get("/api/curiosity")
    assert r_cur.status_code == 200
    cur_data = r_cur.json()
    plugin_names = {p["name"] for p in cur_data.get("approved_plugins", [])}
    assert {"ocf_compounders_5y", "rel_sector_compounders", "self_pe_reset_compounders"}.issubset(plugin_names)

    r_bn = client.get("/api/bench")
    assert r_bn.status_code == 200
    assert "positions" in r_bn.json()
    assert "cap" in r_bn.json()
