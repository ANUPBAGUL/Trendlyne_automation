"""Targeted offline tests for bench ops, CHROME_EXE overrides, screener timeout retry, and optional regime caution cap."""

from __future__ import annotations

import importlib
import subprocess
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import config
import graph
import tools
import bench_tracker
from tl_tools.core.journal import ResearchJournal
from tl_tools.core.rules import compute_market_regime


def _make_candles(closes: list[float], *, start: str = "2026-01-01", volume: float = 500_000.0) -> list[dict]:
    cur = date.fromisoformat(start)
    out = []
    for px in closes:
        while cur.weekday() >= 5:
            cur += timedelta(days=1)
        out.append({"date": cur.isoformat(), "open": px, "high": px * 1.01, "low": px * 0.99, "close": px, "volume": volume})
        cur += timedelta(days=1)
    return out


def test_run_check_tickers_filter_only_evaluates_requested_subset(tmp_path: Path):
    db = tmp_path / "journal.db"
    j = ResearchJournal(db)
    j.log_entries(
        "t1",
        [
            {"ticker": "OLDCO", "quality_grade": "A", "action": "TRACK_WAIT_FOR_ENTRY", "ltp_at_call": 100.0},
            {"ticker": "NEWCO", "quality_grade": "A", "action": "TRACK_WAIT_FOR_ENTRY", "ltp_at_call": 200.0},
        ],
    )
    bt = bench_tracker.BenchTracker(db)
    bt.sync_from_journal()

    fetched: list[str] = []
    candles = _make_candles([100.0 + i * 0.2 for i in range(60)])

    def _fetch(key: str):
        fetched.append(key)
        return candles, "ok"

    res = bt.run_check(
        candle_fetcher=_fetch,
        resolver=lambda tk: f"NSE_EQ|{tk}",
        nifty_candles=candles,
        tickers=["newco"],
    )
    assert res["status"] == "ok"
    assert res["checked"] == 1
    assert res["total_active"] == 1
    assert fetched == ["NSE_EQ|NEWCO"]

    by_tk = {p["ticker"]: p for p in bt.list_positions()}
    assert by_tk["NEWCO"]["last_ltp"] is not None
    assert by_tk["OLDCO"]["last_ltp"] is None

    empty_res = bt.run_check(
        candle_fetcher=_fetch,
        resolver=lambda tk: f"NSE_EQ|{tk}",
        nifty_candles=candles,
        tickers=[],
    )
    assert empty_res == {"status": "ok", "checked": 0, "total_active": 0, "transitions": [], "alerts": [], "errors": []}


def test_stale_bar_warning_weekday_after_1900_ist():
    ist = timezone(timedelta(hours=5, minutes=30))
    # Monday 19:05 IST with Friday bar -> warn
    mon_evening = datetime(2026, 12, 28, 19, 5, tzinfo=ist)
    warn = bench_tracker._stale_bar_warning("2026-12-25", now_ist=mon_evening)
    assert "[STALE_BAR]" in warn
    assert "2026-12-25" in warn

    # Same Monday evening with today's bar -> no warn
    assert bench_tracker._stale_bar_warning("2026-12-28", now_ist=mon_evening) == ""
    # Same Monday before 19:00 IST -> no warn
    assert bench_tracker._stale_bar_warning("2026-12-25", now_ist=datetime(2026, 12, 28, 18, 45, tzinfo=ist)) == ""
    # Saturday evening -> no warn
    assert bench_tracker._stale_bar_warning("2026-12-25", now_ist=datetime(2026, 12, 26, 20, 0, tzinfo=ist)) == ""


def test_main_sync_check_skip_if_unchanged_evaluates_newly_enrolled(monkeypatch, capsys):
    seen_tickers: list[object] = []
    marked: list[object] = []

    class _FakeBT:
        def sync_from_journal(self):
            return {"enrolled": ["FRESH1", "FRESH2"], "refreshed": [], "skipped_cap": [], "backfilled_rules": 0}

        def run_check(self, *, regime_stance="NEUTRAL", send_telegram=False, tickers=None):
            seen_tickers.append(tickers)
            return {"status": "ok", "checked": 2, "total_active": 2, "transitions": [], "alerts": [], "errors": []}

    monkeypatch.setattr(bench_tracker, "BenchTracker", lambda: _FakeBT())
    monkeypatch.setattr(bench_tracker, "_detect_current_regime", lambda: "NEUTRAL")
    monkeypatch.setattr(
        bench_tracker.upstox_data,
        "check_market_session_changed",
        lambda scope="bench": {"changed": False, "reason": "same bar", "latest_bar_date": "2026-12-25", "latest_close": 24000.0},
    )
    monkeypatch.setattr(
        bench_tracker.upstox_data,
        "mark_market_session_seen",
        lambda *args, **kwargs: marked.append((args, kwargs)),
    )
    monkeypatch.setattr(bench_tracker, "_stale_bar_warning", lambda _d: "[STALE_BAR] test warning")

    rc = bench_tracker.main(["--sync", "--check", "--skip-if-unchanged"])
    out = capsys.readouterr().out
    assert rc == 0
    assert seen_tickers == [["FRESH1", "FRESH2"]]
    assert marked == []
    assert "[STALE_BAR] test warning" in out
    assert "evaluating 2 newly enrolled ticker(s)" in out


def test_config_chrome_exe_honors_env_override(monkeypatch):
    default_chrome = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
    custom_chrome = r"D:\CustomBrowser\chrome.exe"
    try:
        monkeypatch.setenv("CHROME_EXE", custom_chrome)
        importlib.reload(config)
        assert config.CHROME_EXE == custom_chrome

        monkeypatch.delenv("CHROME_EXE", raising=False)
        importlib.reload(config)
        assert config.CHROME_EXE == default_chrome
    finally:
        monkeypatch.delenv("CHROME_EXE", raising=False)
        importlib.reload(config)


def test_open_chrome_bat_respects_env_var():
    bat_text = (Path(__file__).resolve().parent.parent / "open_chrome.bat").read_text(encoding="utf-8")
    assert 'if not defined CHROME_EXE set "CHROME_EXE=' in bat_text


def test_compute_market_regime_optional_caution_cap():
    bull_pulse = {
        "indices": {"NIFTY50": "+1.1%"},
        "breadth": {"advances": 38, "declines": 12, "ratio": 3.1},
        "india_vix": 13.0,
        "fii_dii_net_cr": {"fii": 1500.0, "dii": 400.0},
        "nifty_trend": {"pct_vs_dma50": 3.5, "pct_vs_dma200": 8.2},
    }
    # Without optional args -> untouched RISK_ON
    base = compute_market_regime(bull_pulse)
    assert base["stance"] == "RISK_ON"

    # Explicit kwargs triggering both weak breadth & heavy FII index shorts -> NEUTRAL
    capped = compute_market_regime(
        bull_pulse,
        equi_sector_breadth={"status": "ok", "market_avg_gt_sma50_pct": 31.2},
        participants_oi={"status": "ok", "net_future_index": {"fii": -62000}},
    )
    assert capped["stance"] == "NEUTRAL"
    assert any("Caution cap: RISK_ON -> NEUTRAL" in r for r in capped["reasons"])

    # Via pulse dict keys works identically
    pulse_with_alpha = {
        **bull_pulse,
        "equi_sector_breadth": {"market_avg_gt_sma50_pct": 28.0},
        "participants_oi": {"net_future_index": {"fii": -55000}},
    }
    assert compute_market_regime(pulse_with_alpha)["stance"] == "NEUTRAL"

    # Only one condition met -> stays RISK_ON
    only_breadth = compute_market_regime(
        bull_pulse,
        equi_sector_breadth={"status": "ok", "market_avg_gt_sma50_pct": 31.2},
        participants_oi={"status": "ok", "net_future_index": {"fii": -10000}},
    )
    assert only_breadth["stance"] == "RISK_ON"

    # Non-ok status ignored honestly
    bad_status = compute_market_regime(
        bull_pulse,
        equi_sector_breadth={"status": "unavailable", "market_avg_gt_sma50_pct": 10.0},
        participants_oi={"status": "ok", "net_future_index": {"fii": -90000}},
    )
    assert bad_status["stance"] == "RISK_ON"


def test_screener_retries_once_on_timeout_but_not_auth_error():
    attempts = {"count": 0}

    def flaky_screener(_url, _filters, screener_key="quality_growth"):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise TimeoutError("download timed out")
        return [{"ticker": "RETRYOK", "Durability Score": 75, "Valuation Score": 60}]

    app = graph.build_graph(
        screener_fn=flaky_screener,
        snapshot_fn=lambda ticker: {"ticker": ticker, "url": f"https://trendlyne.com/equity/1/{ticker}/"},
        analyst_chain=None,
    )
    res = app.invoke(
        {
            "user_goal": "retry test",
            "attempt": 1,
            "selected_screener": "quality_growth",
            "active_filters": dict(config.FILTERS),
            "filtered_candidates": [],
            "deep_snapshots": [],
            "evaluations": [],
            "proposed_actions": [],
            "execution_logs": [],
            "auth_paused": False,
            "dry_run": True,
        },
        config={"configurable": {"thread_id": "t_retry_timeout"}},
    )
    assert attempts["count"] == 2
    assert any("retrying after TimeoutError" in ln for ln in res.get("execution_logs", []))
    assert [r["ticker"] for r in res.get("filtered_candidates", [])] == ["RETRYOK"]

    auth_attempts = {"count": 0}

    def auth_fail_screener(_url, _filters, screener_key="quality_growth"):
        auth_attempts["count"] += 1
        raise tools.AuthRequiredError("login expired")

    app_auth = graph.build_graph(
        screener_fn=auth_fail_screener,
        snapshot_fn=lambda ticker: {"ticker": ticker},
        analyst_chain=None,
    )
    res_auth = app_auth.invoke(
        {
            "user_goal": "auth test",
            "attempt": 1,
            "selected_screener": "quality_growth",
            "active_filters": dict(config.FILTERS),
            "filtered_candidates": [],
            "deep_snapshots": [],
            "evaluations": [],
            "proposed_actions": [],
            "execution_logs": [],
            "auth_paused": False,
            "dry_run": True,
        },
        config={"configurable": {"thread_id": "t_no_retry_auth"}},
    )
    assert auth_attempts["count"] == 1
    assert res_auth["auth_paused"] is True


def test_run_scan_ps1_syntax_and_defaults():
    script_path = Path(__file__).resolve().parent.parent / "run_scan.ps1"
    ps_text = script_path.read_text(encoding="utf-8")
    assert '[string]$TaskTime = "18:45"' in ps_text
    assert "$env:CHROME_EXE" in ps_text
    assert "scan_runs.log" in ps_text
    assert "Send-ScanFailureAlert" in ps_text
    assert "exit $ExitCode" in ps_text

    cmd = (
        "$errors = $null; "
        f"[System.Management.Automation.Language.Parser]::ParseFile('{script_path}', [ref]$null, [ref]$errors) | Out-Null; "
        "if ($errors.Count -gt 0) { $errors | ForEach-Object { Write-Error $_.ToString() }; exit 1 } else { Write-Output 'OK:0' }"
    )
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-Command", cmd],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 0, f"PowerShell parse error: {proc.stderr} {proc.stdout}"
    assert "OK:0" in proc.stdout
