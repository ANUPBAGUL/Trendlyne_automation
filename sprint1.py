"""Sprint 1: Verify Trendlyne screener CSV export via Chrome CDP (port 9222).

Read-only verification script:
- Connects to your already running, logged-in Chrome debug window.
- Opens a temporary tab to the configured screener URL.
- Stops immediately if login / CAPTCHA / anti-bot verification is detected.
- Triggers CSV export into exports/ and prints exact pandas column headers.
- Closes its temporary tab cleanly without disturbing your other tabs.

Usage:
    python sprint1.py
    python sprint1.py --url "https://trendlyne.com/equity/screeners/..."
    python sprint1.py --screener quality_growth
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

import config
import tools
from tl_tools.core.net import prefer_ipv4_if_enabled


def run_sprint1(
    screener_key: str,
    screener_url: str,
    browser_mode: str | None = None,
    profile_name: str | None = None,
) -> int:
    if "REPLACE_WITH_" in screener_url:
        print(
            "[ERROR] Please set your real Trendlyne screener URL in config.py "
            "or pass --url <URL>."
        )
        return 1

    mode = (browser_mode or config.BROWSER_MODE).strip().lower()
    print(f"[Sprint 1] Opening Trendlyne via browser_mode='{mode}' ...")
    try:
        with tools.open_trendlyne_page(browser_mode=mode, profile_name=profile_name) as page:
            print(f"[Sprint 1] Navigating to: {screener_url}")
            page.goto(
                screener_url,
                wait_until="domcontentloaded",
                timeout=int(config.LIMITS["page_timeout_ms"]),
            )
            tools._polite_pause()
            tools._check_auth_or_challenge(page)

            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            out_path: Path = config.EXPORTS_DIR / f"{screener_key}_{timestamp}.csv"
            sel_used = tools.trigger_screener_csv_download(page, out_path)
            print(f"[Sprint 1] Exported using selector: {sel_used}")
            print(f"[Sprint 1] Downloaded: {out_path}")
    except tools.AuthRequiredError as exc:
        print(f"[PAUSED] {exc}")
        print("Please sign in / complete verification manually in Chrome and re-run sprint1.py.")
        return 2
    except Exception as exc:
        print(f"[ERROR] {exc}")
        if mode == "cdp":
            print("\nLaunch debug Chrome first with:")
            print(
                f'  & "{config.CHROME_EXE}" --remote-debugging-port=9222 '
                f'--remote-debugging-address=127.0.0.1 '
                f'--user-data-dir="{config.CHROME_PROFILE_DIR}"'
            )
        return 1

    try:
        tools._validate_csv_file(out_path)
    except ValueError as exc:
        print(f"\n[ERROR] {exc}")
        return 4

    df = pd.read_csv(out_path)
    df.columns = df.columns.astype(str).str.strip()

    print(f"\n[SUCCESS] Loaded {len(df)} rows x {len(df.columns)} columns.")
    if len(df) == 10:
        print(
            "[WARN] Export contains exactly 10 rows — Trendlyne's 'This Table' export "
            "may only capture the current Page Size (10). Check the Page Size selector on the screener."
        )
    print("\n=== EXACT CSV COLUMN HEADERS (copy into config.FILTER_COLUMNS) ===")
    for idx, col in enumerate(df.columns, start=1):
        print(f"  {idx:>2}. {col!r}")

    print("\n=== FIRST 3 ROWS (PREVIEW) ===")
    print(df.head(3).to_string(index=False))
    return 0


def main() -> int:
    prefer_ipv4_if_enabled()
    parser = argparse.ArgumentParser(description="Sprint 1 Trendlyne CSV Export Verifier")
    parser.add_argument("--screener", default="quality_growth", help="Key in config.SCREENERS")
    parser.add_argument("--url", default=None, help="Override screener URL directly")
    parser.add_argument(
        "--browser-mode",
        choices=("cdp", "default_profile"),
        default=None,
        help="Browser mode override (default from config.BROWSER_MODE)",
    )
    parser.add_argument(
        "--profile",
        default=None,
        help="Chrome profile directory name for default_profile mode (e.g., 'Default', 'Profile 1')",
    )
    args = parser.parse_args()

    url = args.url or config.SCREENERS.get(args.screener, "")
    if not url:
        print(f"[ERROR] Unknown screener key '{args.screener}'. Options: {list(config.SCREENERS)}")
        return 1
    return run_sprint1(args.screener, url, browser_mode=args.browser_mode, profile_name=args.profile)


if __name__ == "__main__":
    sys.exit(main())
