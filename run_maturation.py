"""CLI for scheduled outcome maturation (Phase 8; zero LLM watchlist mutations).

Examples:
    python run_maturation.py --offline
    python run_maturation.py --online
    python run_maturation.py --online --horizons 30 90 180 365
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date

from tl_tools.core.maturation import run_maturation


def main() -> int:
    parser = argparse.ArgumentParser(description="Run deterministic outcome maturation (0 LLM tokens)")
    parser.add_argument("--as-of", default=date.today().isoformat())
    parser.add_argument("--online", action="store_true", help="Allow bounded read-only Upstox fetch.")
    parser.add_argument("--offline", action="store_true", help="Force offline/local-only mode (default).")
    parser.add_argument("--horizons", nargs="+", type=int, default=[30, 90, 180, 365])
    parser.add_argument("--no-save", action="store_true")
    parser.add_argument("--no-journal", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    online = bool(args.online) and not bool(args.offline)
    if online:
        try:
            from tl_tools.core.net import prefer_ipv4_if_enabled

            prefer_ipv4_if_enabled()
        except Exception:
            pass
    try:
        res = run_maturation(
            as_of=args.as_of,
            online=online,
            horizons=args.horizons,
            save=not args.no_save,
            run_journal=not args.no_journal,
        )
    except ValueError as exc:
        print(f"[maturation] error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(res, indent=2, default=str))
    else:
        t = res.get("thesis") or {}
        j = res.get("journal") or {}
        print(
            f"[maturation] status={res.get('status')} as_of={res.get('as_of')} online={res.get('online')} "
            f"thesis={t.get('status')}/{t.get('calibration_status')} gate={t.get('paper_gate_status')} "
            f"journal={j.get('status')} status_path={res.get('status_path') or '-'}"
        )
        for w in res.get("warnings") or []:
            print(f"  warning: {w}")
        for e in res.get("errors") or []:
            print(f"  error: {e}")
    return 0 if not res.get("errors") else 1


if __name__ == "__main__":
    sys.exit(main())
