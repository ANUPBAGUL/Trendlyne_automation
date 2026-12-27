"""Deterministic safety gate & human-approved promoter: tl_tools/staging -> tl_tools/approved.

Checks performed before promotion:
1. Required bundle files: tool.py, test_tool.py, SPEC.md
2. AST static security audit (blocks subprocess, eval/exec, .env/chrome_profile, mutations/orders)
3. py_compile on tool.py & test_tool.py
4. Offline pytest execution on test_tool.py
5. Interactive human y/n approval via CLI (never auto-promotes)
"""

from __future__ import annotations

import argparse
import ast
import py_compile
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import config

STAGING_DIR = config.BASE_DIR / "tl_tools" / "staging"
APPROVED_DIR = config.BASE_DIR / "tl_tools" / "approved"

BLOCKED_IMPORTS = {
    "subprocess",
    "shutil",
    "ctypes",
    "socket",
    "pickle",
    "marshal",
}
BLOCKED_CALL_NAMES = {"eval", "exec", "compile", "__import__"}
TIER_A_ALLOWED_IMPORTS = {
    "__future__",
    "typing",
    "math",
    "re",
    "datetime",
    "statistics",
    "collections",
    "functools",
    "itertools",
    "pandas",
    "tl_tools.core.rules",
    "tl_tools.core.cache",
}
TIER_A_BLOCKED_CALLS = {"open", "getattr", "setattr", "delattr", "globals", "locals", "vars"}
BLOCKED_ATTR_CALLS = {
    ("os", "system"),
    ("os", "popen"),
    ("os", "remove"),
    ("os", "unlink"),
    ("os", "rmdir"),
}
BLOCKED_LITERALS = (
    ".env",
    "chrome_profile",
    "UPSTOX_ACCESS_TOKEN",
    "GOOGLE_API_KEY",
    "GROQ_API_KEY",
    "TELEGRAM_BOT_TOKEN",
    "add_to_trendlyne_watchlist",
    "/v2/order",
    "/v3/order",
    "place-order",
)


def ast_audit_file(py_path: Path, *, strict_tier_a: bool = False) -> list[str]:
    """Return list of security violations found via static AST analysis."""
    source = py_path.read_text(encoding="utf-8")
    violations: list[str] = []

    try:
        tree = ast.parse(source, filename=str(py_path))
    except SyntaxError as exc:
        return [f"SyntaxError: {exc}"]

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if top in BLOCKED_IMPORTS:
                    violations.append(f"Blocked import '{alias.name}' (line {node.lineno})")
                elif strict_tier_a and alias.name not in TIER_A_ALLOWED_IMPORTS:
                    violations.append(f"TIER_A import '{alias.name}' not in allowlist (line {node.lineno})")
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            top = mod.split(".")[0]
            if top in BLOCKED_IMPORTS:
                violations.append(f"Blocked import from '{mod}' (line {node.lineno})")
            elif strict_tier_a and mod not in TIER_A_ALLOWED_IMPORTS:
                violations.append(f"TIER_A import from '{mod}' not in allowlist (line {node.lineno})")
            for alias in node.names:
                if alias.name == "add_to_trendlyne_watchlist":
                    violations.append(f"Blocked mutation import '{alias.name}' (line {node.lineno})")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in BLOCKED_CALL_NAMES:
                violations.append(f"Blocked call '{node.func.id}()' (line {node.lineno})")
            elif strict_tier_a and isinstance(node.func, ast.Name) and node.func.id in TIER_A_BLOCKED_CALLS:
                violations.append(f"TIER_A blocked call '{node.func.id}()' (line {node.lineno})")
            elif isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
                pair = (node.func.value.id, node.func.attr)
                if pair in BLOCKED_ATTR_CALLS:
                    violations.append(f"Blocked call '{pair[0]}.{pair[1]}()' (line {node.lineno})")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            low = node.value.lower()
            for tok in BLOCKED_LITERALS:
                if tok.lower() in low:
                    violations.append(f"Blocked literal '{tok}' (line {node.lineno})")

    return list(dict.fromkeys(violations))


_LIVE_CONNECTOR_TOKENS = (
    "read_only_fetch",
    "open_trendlyne_page",
    "requests",
    "playwright",
    "urllib",
    "connector_spec.json",
)


def classify_risk_tier(tool_dir: Path) -> str:
    """Classify a staged/approved tool bundle into honest safety tiers.

    - TIER_A_PURE_FILTER: Zero network/browser imports; pure deterministic filtering/ranking.
    - TIER_B_LIVE_CONNECTOR: Uses read-only allowlisted web/JSON connector (always requires y/n).
    - TIER_C_BLOCKED: Missing tool.py or fails static AST security audit.
    """
    tool_py = tool_dir / "tool.py"
    if not tool_py.is_file():
        return "TIER_C_BLOCKED"
    if ast_audit_file(tool_py):
        return "TIER_C_BLOCKED"
    src = tool_py.read_text(encoding="utf-8", errors="ignore")
    if (tool_dir / "connector_spec.json").is_file() or any(tok in src for tok in _LIVE_CONNECTOR_TOKENS):
        return "TIER_B_LIVE_CONNECTOR"
    return "TIER_A_PURE_FILTER"


def validate_staged_tool(
    tool_name: str,
    *,
    staging_dir: Path | None = None,
    run_pytest: bool = True,
) -> dict[str, Any]:
    """Validate a staged plugin bundle strictly before promotion."""
    base = staging_dir or STAGING_DIR
    tool_dir = base / tool_name
    errors: list[str] = []

    if not tool_dir.is_dir():
        return {"tool_name": tool_name, "passed": False, "errors": [f"Missing staging folder: {tool_dir}"]}

    required = ("tool.py", "test_tool.py", "SPEC.md")
    for fname in required:
        if not (tool_dir / fname).is_file():
            errors.append(f"Missing required file: {fname}")
    if errors:
        return {"tool_name": tool_name, "passed": False, "errors": errors}

    # 1. AST security check on tool.py (strict allowlist for TIER_A pure filters)
    risk_tier = classify_risk_tier(tool_dir)
    is_tier_a = risk_tier == "TIER_A_PURE_FILTER"
    errors.extend(f"[AST] {v}" for v in ast_audit_file(tool_dir / "tool.py", strict_tier_a=is_tier_a))

    # 2. Syntax compile check
    for fname in ("tool.py", "test_tool.py"):
        try:
            py_compile.compile(str(tool_dir / fname), doraise=True)
        except py_compile.PyCompileError as exc:
            errors.append(f"[COMPILE] {fname}: {exc}")

    # 3. Run offline pytest on test_tool.py
    if run_pytest and not errors:
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", str(tool_dir / "test_tool.py")],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if proc.returncode != 0:
            tail = (proc.stdout + "\n" + proc.stderr).strip()[-400:]
            errors.append(f"[PYTEST] Failed (exit {proc.returncode}): {tail}")

    spec_text = (tool_dir / "SPEC.md").read_text(encoding="utf-8", errors="ignore")
    menu_line = next((ln.strip() for ln in spec_text.splitlines() if ln.strip().startswith("Menu:")), "")
    risk_tier = classify_risk_tier(tool_dir)
    return {
        "tool_name": tool_name,
        "passed": len(errors) == 0,
        "risk_tier": risk_tier,
        "errors": errors,
        "menu_line": menu_line,
        "tool_dir": str(tool_dir),
    }


def promote_staged_tool(
    tool_name: str,
    *,
    staging_dir: Path | None = None,
    approved_dir: Path | None = None,
    dry_run: bool = False,
    run_pytest: bool = True,
) -> dict[str, Any]:
    """Validate and promote a staged tool bundle to tl_tools/approved/<name>/."""
    s_dir = staging_dir or STAGING_DIR
    a_dir = approved_dir or APPROVED_DIR
    check = validate_staged_tool(tool_name, staging_dir=s_dir, run_pytest=run_pytest)
    if not check["passed"]:
        return {"promoted": False, "reason": "validation_failed", "check": check}

    dest = a_dir / tool_name
    if dest.exists():
        return {"promoted": False, "reason": f"already_exists: {dest}", "check": check}

    if dry_run:
        return {"promoted": False, "reason": "dry_run", "destination": str(dest), "check": check}

    a_dir.mkdir(parents=True, exist_ok=True)
    shutil.copytree(s_dir / tool_name, dest)
    return {"promoted": True, "destination": str(dest), "check": check}


def list_staged_tools(staging_dir: Path | None = None) -> list[str]:
    base = staging_dir or STAGING_DIR
    if not base.is_dir():
        return []
    return sorted(p.name for p in base.iterdir() if p.is_dir() and not p.name.startswith("__"))


def main() -> int:
    parser = argparse.ArgumentParser(description="Safe promoter for tl_tools/staging -> tl_tools/approved")
    parser.add_argument("--list", action="store_true", help="List staged tool bundles")
    parser.add_argument("--check", default=None, help="Run AST + compile + pytest checks on a staged tool")
    parser.add_argument("--promote", default=None, help="Validate and promote a staged tool (asks y/n)")
    parser.add_argument("--dry-run", action="store_true", help="Preview promotion without copying")
    args = parser.parse_args()

    if args.list:
        tools_list = list_staged_tools()
        print("Staged tools:" if tools_list else "No staged tools found.")
        for name in tools_list:
            tier = classify_risk_tier(STAGING_DIR / name)
            print(f"  - [{tier}] {name}")
        return 0

    if args.check:
        res = validate_staged_tool(args.check)
        print(f"[check] {args.check} [{res.get('risk_tier', '?')}]: {'PASSED' if res['passed'] else 'FAILED'}")
        for err in res["errors"]:
            print(f"  - {err}")
        if res.get("menu_line"):
            print(f"  {res['menu_line']}")
        return 0 if res["passed"] else 1

    if args.promote:
        res = validate_staged_tool(args.promote)
        if not res["passed"]:
            print(f"[ERROR] '{args.promote}' failed validation:")
            for err in res["errors"]:
                print(f"  - {err}")
            return 1
        print(f"[READY] '{args.promote}' [{res.get('risk_tier', '?')}] passed AST + compile + pytest.")
        if res.get("menu_line"):
            print(f"  {res['menu_line']}")
        if args.dry_run:
            print("[DRY_RUN] Promotion skipped.")
            return 0
        ans = input(f"Promote '{args.promote}' to tl_tools/approved/? (y/n): ").strip().lower()
        if ans not in ("y", "yes"):
            print("Promotion cancelled.")
            return 0
        out = promote_staged_tool(args.promote, run_pytest=False)
        if out.get("promoted"):
            print(f"[PROMOTED] -> {out.get('destination')}")
            print("[LIVE] Auto-discovered by tl_tools.loader — next scan will offer & run it (0 core edits needed).")
        else:
            print(f"[ERROR] {out.get('reason')}")
        return 0 if out.get("promoted") else 1

    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
