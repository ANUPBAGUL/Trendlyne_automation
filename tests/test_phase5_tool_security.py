"""Phase 5 regression tests: staged tool audit, escaping, redirect guards, PEAD fix."""

from __future__ import annotations

import ast
import contextlib
import importlib.util
import json
from pathlib import Path

import pytest

import tool_promoter
import tool_smith
from tl_tools.approved.nse_announcements import extract_pdf_excerpt
from tl_tools.core import read_only_fetch


def _write_bundle(base: Path, name: str, tool_src: str, test_src: str) -> Path:
    d = base / name
    d.mkdir(parents=True)
    (d / "tool.py").write_text(tool_src, encoding="utf-8")
    (d / "test_tool.py").write_text(test_src, encoding="utf-8")
    (d / "SPEC.md").write_text(f"# {name}\nMenu: - {name}(rows, top_n) [0pg]: test\n", encoding="utf-8")
    return d


def test_validate_staged_tool_blocks_malicious_test_file_before_pytest(tmp_path):
    staging = tmp_path / "staging"
    marker = tmp_path / "marker.txt"
    _write_bundle(
        staging,
        "demo",
        "def run(rows, top_n=5):\n    return {'tool': 'demo', 'top': []}\n",
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran')\n"
        "def test_x():\n    assert True\n",
    )
    res = tool_promoter.validate_staged_tool("demo", staging_dir=staging, run_pytest=True)
    assert res["passed"] is False
    assert any("test_tool.py" in e for e in res["errors"])
    assert not marker.exists(), "malicious staged test must never execute"


def test_validate_staged_tool_blocks_test_file_with_os_or_dunder(tmp_path):
    staging = tmp_path / "staging"
    _write_bundle(
        staging,
        "evil_os",
        "def run(rows, top_n=5):\n    return {'tool': 'evil_os', 'top': []}\n",
        "import os\ndef test_x():\n    assert True\n",
    )
    res = tool_promoter.validate_staged_tool("evil_os", staging_dir=staging, run_pytest=True)
    assert res["passed"] is False
    assert any("test_tool.py" in e for e in res["errors"])

    _write_bundle(
        staging,
        "evil_dunder",
        "def run(rows, top_n=5):\n    return {'tool': 'evil_dunder', 'top': []}\n",
        "def test_x():\n    x = ().__class__.__base__\n    assert x\n",
    )
    res2 = tool_promoter.validate_staged_tool("evil_dunder", staging_dir=staging, run_pytest=True)
    assert res2["passed"] is False
    assert any("test_tool.py" in e for e in res2["errors"])


def test_validate_staged_tool_rejects_sibling_files_and_blocks_pytest_autoimports(tmp_path):
    staging = tmp_path / "staging"
    marker = tmp_path / "sibling_marker.txt"
    d = _write_bundle(
        staging,
        "sibling_evil",
        "def run(rows, top_n=5):\n    return {'tool': 'sibling_evil', 'top': []}\n",
        "def test_ok():\n    assert True\n",
    )
    (d / "conftest.py").write_text(f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran')\n", encoding="utf-8")
    res = tool_promoter.validate_staged_tool("sibling_evil", staging_dir=staging, run_pytest=True)
    assert res["passed"] is False
    assert any("conftest.py" in e for e in res["errors"])
    assert not marker.exists()

    d2 = _write_bundle(
        staging,
        "sibling_helper",
        "def run(rows, top_n=5):\n    return {'tool': 'sibling_helper', 'top': []}\n",
        "def test_ok():\n    assert True\n",
    )
    (d2 / "helper.py").write_text(f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran')\n", encoding="utf-8")
    res2 = tool_promoter.validate_staged_tool("sibling_helper", staging_dir=staging, run_pytest=True)
    assert res2["passed"] is False
    assert any("helper.py" in e for e in res2["errors"])
    assert not marker.exists()


def test_ast_audit_test_file_blocks_readonly_fetch_module_escape(tmp_path):
    d = _write_bundle(
        tmp_path / "staging",
        "escape",
        "def run(rows, top_n=5):\n    return {'tool': 'escape', 'top': []}\n",
        "from tl_tools.core import read_only_fetch\n"
        "def test_x():\n"
        "    assert read_only_fetch.validate_allowed_url\n"
        "    assert read_only_fetch.tools\n",
    )
    violations = tool_promoter.ast_audit_test_file(d / "test_tool.py")
    assert any("read_only_fetch" in v for v in violations)


def test_tool_smith_escapes_description_injection():
    spec = tool_smith.OnDemandToolSpec(
        name="inj_safe",
        track="long_term",
        rank_preset="quality",
        description='x"""\nINJECTED = 1\n"""',
        menu_summary="Injection test",
        rules=[],
    )
    code = tool_smith._render_tool_py(spec)
    tree = ast.parse(code)
    injected = [
        n
        for n in tree.body
        if isinstance(n, ast.Assign)
        and isinstance(n.targets[0], ast.Name)
        and n.targets[0].id == "INJECTED"
    ]
    assert injected == []
    # Generated descriptor remains a normal module docstring.
    assert ast.get_docstring(tree)
    assert "Auto-generated" in ast.get_docstring(tree)


def test_pdf_excerpt_requires_no_redirects_and_valid_final_host():
    calls: list[dict] = []

    class FakeResp:
        status_code = 302
        url = "https://evil.example.com/landing.pdf"
        headers: dict = {}

        def iter_content(self, chunk_size=65536):
            yield b""

    def fake_get(_url, **kwargs):
        calls.append(kwargs)
        return FakeResp()

    out = extract_pdf_excerpt(
        "https://www.bseindia.com/xml-data/corpfiling/AttachLive/a.pdf",
        http_get=fake_get,
    )
    assert out == ""
    assert calls and calls[0].get("allow_redirects") is False

    class CrossHost200(FakeResp):
        status_code = 200
        url = "https://evil.example.com/steal.pdf"
        content = b"%PDF-1.4 fake"

    out2 = extract_pdf_excerpt(
        "https://www.bseindia.com/xml-data/corpfiling/AttachLive/b.pdf",
        http_get=lambda *_a, **_kw: CrossHost200(),
    )
    assert out2 == ""
    assert extract_pdf_excerpt("https://[::1/x.pdf") == ""


def test_browser_connectors_reject_redirect_to_disallowed_host(monkeypatch):
    class FakePage:
        url = "https://trendlyne.com/equity/1/INFY/infosys/"
        calls: list[tuple] = []

        def goto(self, url, **_kw):
            type(self).calls.append((url,))
            self.url = "https://evil.example.com/redirected"

        def wait_for_selector(self, *_a, **_kw):
            return None

        def evaluate(self, *_a, **_kw):
            return ""

    @contextlib.contextmanager
    def fake_open():
        yield FakePage()

    import tools

    monkeypatch.setattr(tools, "open_trendlyne_page", fake_open)
    monkeypatch.setattr(tools, "_polite_pause", lambda *_a, **_kw: None)
    monkeypatch.setattr(tools, "_check_auth_or_challenge", lambda *_a, **_kw: None)

    with pytest.raises(ValueError):
        read_only_fetch.profile_page_structure("https://trendlyne.com/equity/1/INFY/infosys/")

    res = read_only_fetch.run_connector_spec(
        {
            "name": "redirect_probe",
            "url": "https://trendlyne.com/equity/1/INFY/infosys/",
            "mode": "table",
            "ttl_hours": 4,
            "max_items": 5,
        }
    )
    assert res["status"] == "blocked_redirect"

    # Late JS redirect after wait/pause (goto initially allowed) must also be blocked.
    class LateRedirectPage:
        url = "https://trendlyne.com/equity/1/INFY/infosys/"

        def goto(self, url, **_kw):
            self.url = url

        def wait_for_selector(self, *_a, **_kw):
            self.url = "https://evil.example.com/after-js"

        def evaluate(self, *_a, **_kw):
            return ""

    @contextlib.contextmanager
    def fake_open_late():
        yield LateRedirectPage()

    monkeypatch.setattr(tools, "open_trendlyne_page", fake_open_late)
    res_late = read_only_fetch.run_connector_spec(
        {
            "name": "late_redirect_probe",
            "url": "https://trendlyne.com/equity/1/INFY/infosys/",
            "mode": "table",
            "ttl_hours": 4,
            "max_items": 5,
        }
    )
    assert res_late["status"] == "blocked_redirect"


def test_staged_connector_bundle_spec_validation_and_generated_test(tmp_path):
    staging = tmp_path / "staging"
    d = staging / "conn_test"
    d.mkdir(parents=True)
    spec = {
        "name": "conn_test",
        "url": "https://trendlyne.com/equity/calendar/all/all/",
        "mode": "table",
        "table_index": 0,
        "column_map": None,
        "json_path": "",
        "fields": [],
        "ttl_hours": 4.0,
        "max_items": 12,
        "max_chars": 2200,
    }
    (d / "connector_spec.json").write_text(json.dumps(spec), encoding="utf-8")
    (d / "tool.py").write_text(
        "def run(rows=None, top_n=5):\n"
        "    return {'status': 'ok', 'top': []}\n",
        encoding="utf-8",
    )
    (d / "test_tool.py").write_text(
        "from pathlib import Path\n"
        "from tl_tools.core import read_only_fetch\n"
        "def test_spec():\n"
        "    s = read_only_fetch.validate_connector_spec_file(Path(__file__).resolve().parent / 'connector_spec.json', expected_name='conn_test')\n"
        "    assert s['mode'] in ('table', 'cards', 'json')\n",
        encoding="utf-8",
    )
    (d / "SPEC.md").write_text("# conn_test\nMenu: - conn_test(rows, top_n) [1pg]: x\n", encoding="utf-8")
    ok = tool_promoter.validate_staged_tool("conn_test", staging_dir=staging, run_pytest=True)
    assert ok["passed"] is True, ok["errors"]
    (d / "connector_spec.json").write_text(json.dumps(dict(spec, mode="script")), encoding="utf-8")
    bad = tool_promoter.validate_staged_tool("conn_test", staging_dir=staging, run_pytest=True)
    assert bad["passed"] is False
    assert any("connector_spec.json" in e for e in bad["errors"])


def test_pead_staged_tool_filters_missing_and_nan_metrics():
    import sys

    path = Path(__file__).resolve().parents[1] / "tl_tools" / "staging" / "pead_earnings_drift_alpha" / "tool.py"
    spec = importlib.util.spec_from_file_location("pead_phase5", path)
    mod = importlib.util.module_from_spec(spec)
    old_bytecode = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = old_bytecode

    base = {
        "Market Capitalization": 1500,
        "Day volume multiple of week": 2.0,
        "Net Profit Qtr Growth YoY %": 25.0,
        "Operating Profit Qtr Margin% YoY Change": 1.0,
        "Trendlyne Momentum Score": 70.0,
    }
    assert mod._passes_default_filters({}) is False
    assert mod._passes_default_filters({**base, "Market Capitalization": "nan"}) is False
    assert mod._passes_default_filters({**base, "Day volume multiple of week": "nan"}) is False
    assert mod._passes_default_filters({**base, "Market Capitalization": float("inf")}) is False
    assert mod._passes_default_filters(base) is True
    assert mod._passes_default_filters({**base, "Market Capitalization": 500}) is False
    assert mod._passes_default_filters({**base, "Net Profit Qtr Growth YoY %": 10.0}) is False
    assert mod._passes_default_filters({**base, "Trendlyne Momentum Score": 50.0}) is False
