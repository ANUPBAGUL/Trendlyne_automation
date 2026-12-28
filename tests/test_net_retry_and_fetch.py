"""Offline tests for HTTP retry, fetch_page_checked resilience, HTML debug masking, and OAuth JSON guard."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import requests

import config
import tools
import upstox_auth
from tl_tools.core.net import http_get_with_retry


def test_http_get_with_retry_retries_once_on_503_and_preserves_kwargs():
    calls: list[dict] = []
    responses = [SimpleNamespace(status_code=503), SimpleNamespace(status_code=200)]

    def fake_get(url, **kwargs):
        calls.append({"url": url, "kwargs": kwargs})
        return responses[len(calls) - 1]

    with patch("tl_tools.core.net.time.sleep") as mock_sleep:
        resp = http_get_with_retry(
            "https://example.test/api",
            getter=fake_get,
            retries=1,
            backoff_sec=0.4,
            headers={"Accept": "application/json"},
            timeout=5,
        )
    assert resp.status_code == 200
    assert len(calls) == 2
    assert calls[0]["kwargs"] == {"headers": {"Accept": "application/json"}, "timeout": 5}
    mock_sleep.assert_called_once_with(0.4)


def test_http_get_with_retry_returns_last_retryable_status_after_budget():
    calls = 0

    def always_503(_url):
        nonlocal calls
        calls += 1
        return SimpleNamespace(status_code=503)

    with patch("tl_tools.core.net.time.sleep"):
        resp = http_get_with_retry("https://example.test/api", getter=always_503, retries=1, backoff_sec=0.1)
    assert resp.status_code == 503
    assert calls == 2


def test_http_get_with_retry_retries_once_on_timeout_and_connection_error():
    attempts = {"n": 0}

    def flaky_timeout(_url, timeout=5):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise TimeoutError("timed out")
        return SimpleNamespace(status_code=200)

    with patch("tl_tools.core.net.time.sleep"):
        resp = http_get_with_retry("https://example.test/api", getter=flaky_timeout, retries=1, backoff_sec=0.2, timeout=5)
    assert resp.status_code == 200
    assert attempts["n"] == 2

    conn_calls = {"n": 0}

    def always_conn_err(_url):
        conn_calls["n"] += 1
        raise requests.ConnectionError("reset")

    with patch("tl_tools.core.net.time.sleep"):
        with pytest.raises(requests.ConnectionError):
            http_get_with_retry("https://example.test/api", getter=always_conn_err, retries=1, backoff_sec=0.1)
    assert conn_calls["n"] == 2


@pytest.mark.parametrize("code", [401, 403, 404])
def test_http_get_with_retry_does_not_retry_client_errors(code: int):
    calls = 0

    def client_err(_url):
        nonlocal calls
        calls += 1
        return SimpleNamespace(status_code=code)

    with patch("tl_tools.core.net.time.sleep") as mock_sleep:
        resp = http_get_with_retry("https://example.test/api", getter=client_err, retries=2, backoff_sec=0.5)
    assert resp.status_code == code
    assert calls == 1
    mock_sleep.assert_not_called()


def test_save_debug_html_snippet_caps_and_masks_passwords(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(config, "SCREENSHOTS_DIR", tmp_path)
    raw_html = (
        "<html><body>"
        '<input type="password" name="pw" value="SUPER_SECRET_1">'
        '<input value=\'SUPER_SECRET_2\' type=\'password\'>'
        '<input type="password" value=SUPER_SECRET_3>'
        + ("A" * 500)
        + "</body></html>"
    )
    page = MagicMock()
    page.content.return_value = raw_html

    out = tools._save_debug_html_snippet(page, "http_500", max_chars=250)
    assert out is not None and out.is_file()
    saved = out.read_text(encoding="utf-8")
    assert len(saved) <= 250
    assert "SUPER_SECRET_1" not in saved
    assert "SUPER_SECRET_2" not in saved
    assert "SUPER_SECRET_3" not in saved
    assert "[REDACTED]" in saved


def test_fetch_page_checked_retries_once_on_transient_timeout_and_net_error():
    page = MagicMock()
    page.url = "https://trendlyne.com/equity/1/TCS/tcs/"
    page.goto.side_effect = [TimeoutError("navigation timeout"), SimpleNamespace(status=200)]
    with patch.object(tools, "_polite_pause"), patch.object(tools, "_check_auth_or_challenge") as m_auth:
        resp = tools.fetch_page_checked(page, page.url)
    assert resp.status == 200
    assert page.goto.call_count == 2
    m_auth.assert_called_once_with(page)

    page2 = MagicMock()
    page2.url = "https://trendlyne.com/equity/1/TCS/tcs/"
    page2.goto.side_effect = [RuntimeError("net::ERR_CONNECTION_RESET"), SimpleNamespace(status=200)]
    with patch.object(tools, "_polite_pause"), patch.object(tools, "_check_auth_or_challenge"):
        resp2 = tools.fetch_page_checked(page2, page2.url)
    assert resp2.status == 200
    assert page2.goto.call_count == 2


def test_fetch_page_checked_no_retry_on_auth_error_or_403():
    page_auth = MagicMock()
    page_auth.url = "https://trendlyne.com/login/"
    page_auth.goto.side_effect = tools.AuthRequiredError("login needed")
    with pytest.raises(tools.AuthRequiredError):
        tools.fetch_page_checked(page_auth, page_auth.url)
    assert page_auth.goto.call_count == 1

    page_403 = MagicMock()
    page_403.url = "https://trendlyne.com/equity/1/TCS/tcs/"
    page_403.goto.return_value = SimpleNamespace(status=403)
    with patch.object(tools, "_save_debug_screenshot") as m_png, patch.object(
        tools, "_save_debug_html_snippet"
    ) as m_html:
        with pytest.raises(RuntimeError, match="HTTP 403"):
            tools.fetch_page_checked(page_403, page_403.url)
    assert page_403.goto.call_count == 1
    m_png.assert_called_once_with(page_403, "http_403")
    m_html.assert_called_once_with(page_403, "http_403")


def test_fetch_page_checked_saves_png_and_html_on_http_500(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(config, "SCREENSHOTS_DIR", tmp_path)
    page = MagicMock()
    page.url = "https://trendlyne.com/equity/1/TCS/tcs/"
    page.goto.return_value = SimpleNamespace(status=500)
    page.content.return_value = '<html><input type="password" value="mysecret">Server Error</html>'

    def fake_shot(path: str):
        Path(path).write_bytes(b"png")

    page.screenshot.side_effect = fake_shot

    with pytest.raises(RuntimeError, match="HTTP 500"):
        tools.fetch_page_checked(page, page.url)

    assert page.goto.call_count == 1
    pngs = list(tmp_path.glob("http_500_*.png"))
    htmls = list(tmp_path.glob("http_500_*.html"))
    assert len(pngs) == 1
    assert len(htmls) == 1
    html_text = htmls[0].read_text(encoding="utf-8")
    assert "mysecret" not in html_text
    assert "[REDACTED]" in html_text


def test_upstox_auth_oauth_handles_non_json_200_gracefully(tmp_path: Path, capsys):
    env = tmp_path / ".env"
    env.write_text(
        "UPSTOX_API_KEY=k1\nUPSTOX_API_SECRET=s1\nUPSTOX_REDIRECT_URI=http://127.0.0.1:8080/cb\n",
        encoding="utf-8",
    )

    class BadJsonResp:
        status_code = 200
        text = "<html>RAW_GATEWAY_BODY_SECRET</html>"

        def json(self):
            raise ValueError("No JSON object could be decoded")

    with patch("upstox_auth.webbrowser.open"), patch("builtins.input", return_value="AUTH_CODE_1"):
        rc = upstox_auth.run_oauth_interactive(env_path=env, http_post=lambda *_a, **_kw: BadJsonResp())
    out = capsys.readouterr().out
    assert rc == 2
    assert "non-JSON" in out
    assert "RAW_GATEWAY_BODY_SECRET" not in out
    assert "UPSTOX_ACCESS_TOKEN=" not in env.read_text(encoding="utf-8")

    with patch("upstox_auth.webbrowser.open"), patch("builtins.input", return_value="AUTH_CODE_2"):
        rc2 = upstox_auth.run_oauth_interactive(
            env_path=env,
            http_post=lambda *_a, **_kw: SimpleNamespace(status_code=200, json=lambda: ["unexpected"]),
        )
    out2 = capsys.readouterr().out
    assert rc2 == 2
    assert "unexpected JSON payload" in out2
