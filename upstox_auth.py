"""Safe read-only Upstox token checker & updater for local .env (zero secret leakage).

Security contract:
- NEVER prints, logs, or echoes UPSTOX_ACCESS_TOKEN or UPSTOX_API_SECRET.
- Uses masked getpass input when updating tokens manually.
- Validates the token with a strictly read-only GET to Upstox V3 NIFTY 50 candles
  BEFORE saving it to .env.
- Never bypasses Upstox login, OTP, PIN, or 2FA.

Usage:
    python upstox_auth.py --check
    python upstox_auth.py --update-token --open
    python upstox_auth.py --oauth
"""

from __future__ import annotations

import argparse
import getpass
import os
import re
import sys
import webbrowser
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, quote, urlparse

import requests
from dotenv import load_dotenv

import config
from tl_tools.approved import upstox_data
from tl_tools.core.net import prefer_ipv4_if_enabled

UPSTOX_DEV_APPS_URL = "https://account.upstox.com/developer/apps"
UPSTOX_AUTH_DIALOG_URL = "https://api.upstox.com/v2/login/authorization/dialog"
UPSTOX_TOKEN_EXCHANGE_URL = "https://api.upstox.com/v2/login/authorization/token"
DEFAULT_ENV_PATH = config.BASE_DIR / ".env"


def _mask_status(token: str) -> str:
    return f"len={len(token)}" if token else "empty"


def upsert_env_var(env_path: Path, key: str, value: str) -> None:
    """Atomically set KEY=VALUE in a .env file while preserving all other lines."""
    clean_val = str(value).strip().replace("\r", "").replace("\n", "")
    lines: list[str] = []
    if env_path.is_file():
        lines = env_path.read_text(encoding="utf-8").splitlines()

    pattern = re.compile(rf"^\s*{re.escape(key)}\s*=")
    replaced = False
    new_lines: list[str] = []
    for line in lines:
        if pattern.match(line):
            if not replaced:
                new_lines.append(f"{key}={clean_val}")
                replaced = True
            # Drop duplicate entries of the same key
        else:
            new_lines.append(line)

    if not replaced:
        if new_lines and new_lines[-1].strip():
            new_lines.append("")
        new_lines.append(f"{key}={clean_val}")

    env_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = env_path.with_suffix(env_path.suffix + ".tmp")
    tmp_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    os.replace(tmp_path, env_path)


def check_token_status(
    *,
    token: str | None = None,
    env_path: Path | None = None,
    http_get: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Verify read-only Upstox V3 access via NIFTY 50 daily candles (no cache)."""
    target_env = env_path or DEFAULT_ENV_PATH
    if token is None:
        if target_env.is_file():
            load_dotenv(target_env, override=True)
        tok = upstox_data.get_upstox_token()
    else:
        tok = token.strip()

    if not tok:
        return {
            "status": "no_token",
            "ok": False,
            "latest_candle_date": "",
            "message": "UPSTOX_ACCESS_TOKEN is not set in .env.",
        }

    end_d = date.today()
    start_d = end_d - timedelta(days=14)
    candles, st = upstox_data.fetch_daily_candles(
        upstox_data.NIFTY50_KEY,
        days=max(1, (end_d - start_d).days),
        to_date=end_d,
        cache=None,
        http_get=http_get,
        token=tok,
    )
    if st == "ok" and candles:
        return {
            "status": "ok",
            "ok": True,
            "latest_candle_date": candles[-1]["date"],
            "candle_count": len(candles),
            "message": f"Upstox V3 token valid (latest NIFTY50 bar: {candles[-1]['date']}, {_mask_status(tok)}).",
        }
    if st == "auth_expired":
        return {
            "status": "auth_expired",
            "ok": False,
            "latest_candle_date": "",
            "message": f"Upstox token expired or rejected (HTTP 401, {_mask_status(tok)}).",
        }
    return {
        "status": st,
        "ok": False,
        "latest_candle_date": "",
        "message": f"Upstox check returned status '{st}'.",
    }


def _extract_auth_code(raw: str) -> str:
    txt = str(raw or "").strip()
    if not txt:
        return ""
    if "code=" in txt and (txt.startswith("http://") or txt.startswith("https://") or "?" in txt):
        qs = parse_qs(urlparse(txt).query)
        codes = qs.get("code") or []
        return codes[0].strip() if codes else ""
    return txt


def update_token_interactive(*, open_browser: bool = False, env_path: Path | None = None) -> int:
    target_env = env_path or DEFAULT_ENV_PATH
    print("\n=== Upstox Read-Only Token Refresh ===")
    print("1. Sign in yourself on Upstox (OTP / PIN / 2FA).")
    print(f"2. Open your app at: {UPSTOX_DEV_APPS_URL}")
    print("3. Generate / copy today's read-only Access Token.")
    if open_browser:
        webbrowser.open(UPSTOX_DEV_APPS_URL)
        print("[OK] Opened Upstox Developer Apps in your default browser.")

    token = getpass.getpass("\nPaste new UPSTOX_ACCESS_TOKEN (input hidden, Enter to cancel): ").strip()
    if not token:
        print("[CANCELLED] No token entered; .env unchanged.")
        return 1

    print("[CHECK] Verifying token against Upstox V3 NIFTY 50 candles...")
    res = check_token_status(token=token)
    if not res["ok"]:
        print(f"[FAILED] {res['message']}")
        save_anyway = input("Save anyway? (y/N): ").strip().lower()
        if save_anyway != "y":
            print("[CANCELLED] .env unchanged.")
            return 2

    upsert_env_var(target_env, upstox_data.UPSTOX_TOKEN_ENV, token)
    print(f"[OK] Saved UPSTOX_ACCESS_TOKEN to {target_env.name} ({res['message']})")
    return 0


def run_oauth_interactive(*, env_path: Path | None = None, http_post: Callable[..., Any] | None = None) -> int:
    """Optional official OAuth code exchange when UPSTOX_API_KEY/SECRET/REDIRECT_URI exist in .env."""
    target_env = env_path or DEFAULT_ENV_PATH
    if target_env.is_file():
        load_dotenv(target_env, override=True)

    api_key = os.getenv("UPSTOX_API_KEY", "").strip()
    api_secret = os.getenv("UPSTOX_API_SECRET", "").strip()
    redirect_uri = os.getenv("UPSTOX_REDIRECT_URI", "").strip()
    if not (api_key and api_secret and redirect_uri):
        print("[INFO] UPSTOX_API_KEY / UPSTOX_API_SECRET / UPSTOX_REDIRECT_URI are not configured in .env.")
        print("       Falling back to manual masked token refresh (no app secret needed).")
        return update_token_interactive(open_browser=True, env_path=target_env)

    dialog_url = (
        f"{UPSTOX_AUTH_DIALOG_URL}?response_type=code"
        f"&client_id={quote(api_key, safe='')}"
        f"&redirect_uri={quote(redirect_uri, safe='')}"
    )
    print("\n=== Upstox Official OAuth Login ===")
    print("Opening Upstox login in your browser. Complete login/OTP/PIN yourself,")
    print("then paste the full redirected URL (or just the 'code' query parameter).")
    webbrowser.open(dialog_url)

    raw = input("\nPaste redirected URL or code (Enter to cancel): ").strip()
    code = _extract_auth_code(raw)
    if not code:
        print("[CANCELLED] No authorization code entered.")
        return 1

    poster = http_post or requests.post
    resp = poster(
        UPSTOX_TOKEN_EXCHANGE_URL,
        headers={"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"},
        data={
            "code": code,
            "client_id": api_key,
            "client_secret": api_secret,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        },
        timeout=20,
    )
    if int(getattr(resp, "status_code", 0)) != 200:
        print(f"[FAILED] Token exchange returned HTTP {getattr(resp, 'status_code', 0)}.")
        return 2

    try:
        payload = resp.json()
    except Exception as exc:
        print(f"[FAILED] Token exchange returned non-JSON response ({type(exc).__name__}).")
        return 2
    if not isinstance(payload, dict):
        print("[FAILED] Token exchange returned unexpected JSON payload.")
        return 2

    token = str(payload.get("access_token") or "").strip()
    if not token:
        print("[FAILED] Response did not include access_token.")
        return 2

    check = check_token_status(token=token)
    if not check["ok"]:
        print(f"[WARNING] Exchange succeeded but check returned: {check['message']}")
    upsert_env_var(target_env, upstox_data.UPSTOX_TOKEN_ENV, token)
    print(f"[OK] Saved UPSTOX_ACCESS_TOKEN to {target_env.name} ({check['message']})")
    return 0


def main(argv: list[str] | None = None) -> int:
    prefer_ipv4_if_enabled()
    parser = argparse.ArgumentParser(description="Safe read-only Upstox token checker & updater")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--check", action="store_true", help="Verify current UPSTOX_ACCESS_TOKEN read-only")
    group.add_argument("--update-token", action="store_true", help="Prompt masked token, verify, and save to .env")
    group.add_argument("--oauth", action="store_true", help="Official OAuth flow (or falls back to --update-token)")
    parser.add_argument("--open", action="store_true", help="Open Upstox Developer Apps URL in browser")
    args = parser.parse_args(argv)

    if args.check:
        res = check_token_status()
        print(f"[UPSTOX] status={res['status']} | {res['message']}")
        return 0 if res["ok"] else 2
    if args.update_token:
        return update_token_interactive(open_browser=args.open)
    return run_oauth_interactive()


if __name__ == "__main__":
    sys.exit(main())
