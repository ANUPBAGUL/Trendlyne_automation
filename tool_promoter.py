"""Deterministic safety gate & human-approved promoter: tl_tools/staging -> tl_tools/approved.

Checks performed before promotion:
1. Exact bundle allowlist: tool.py, test_tool.py, SPEC.md (optional connector_spec.json); no symlinks/extras
2. AST static security audit on both tool.py (strict allowlist for Tier A) and test_tool.py (guardrail, not an OS sandbox)
3. py_compile into a temp dir (no __pycache__ written into staging)
4. Offline pytest on an isolated temp copy outside repo cwd (--noconftest, cache off, secrets scrubbed, TL_DISABLE_DOTENV=1)
5. Explicit human y/n approval via CLI or confirm=true UI endpoint (never auto-promotes)
"""

from __future__ import annotations

import argparse
import ast
import os
import py_compile
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

import config

STAGING_DIR = config.BASE_DIR / "tl_tools" / "staging"
APPROVED_DIR = config.BASE_DIR / "tl_tools" / "approved"
RETIRED_DIR = config.BASE_DIR / "tl_tools" / "retired"
_VALID_TOOL_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")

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
TEST_TOOL_ALLOWED_IMPORTS = {
    "__future__",
    "importlib",
    "importlib.util",
    "pathlib",
    "typing",
    "math",
    "re",
    "datetime",
    "statistics",
    "collections",
    "functools",
    "itertools",
    "pytest",
    "tl_tools.core",
}
_TEST_ALLOWED_CORE_IMPORTS = {"read_only_fetch"}
_TEST_BLOCKED_NAMES = {
    "os",
    "sys",
    "subprocess",
    "requests",
    "config",
    "tools",
    "builtins",
    "io",
    "shutil",
    "socket",
    "glob",
}
_ALLOWED_READ_ONLY_FETCH_ATTRS = {
    "validate_allowed_url",
    "validate_connector_spec_file",
    "MAX_ITEMS_CAP",
    "MAX_CHARS_CAP",
    "ALLOWED_HOSTS",
    "MIN_TTL_SEC",
}
TEST_TOOL_BLOCKED_CALL_NAMES = {
    "eval",
    "exec",
    "compile",
    "__import__",
    "open",
    "getattr",
    "setattr",
    "delattr",
    "globals",
    "locals",
    "vars",
    "input",
    "breakpoint",
}
TEST_TOOL_BLOCKED_ATTR_CALLS = {
    "system",
    "popen",
    "remove",
    "unlink",
    "rmdir",
    "rename",
    "replace",
    "write_text",
    "write_bytes",
    "mkdir",
    "makedirs",
    "chmod",
    "touch",
    "symlink_to",
    "hardlink_to",
    "read_text",
    "read_bytes",
    "open",
    "glob",
    "rglob",
    "iterdir",
    "walk",
    "readlink",
    "import_module",
    "load_module",
    "read_csv",
    "read_json",
    "read_html",
    "read_pickle",
    "read_table",
    "read_parquet",
    "read_fwf",
    "read_xml",
}
ALLOWED_BUNDLE_FILES = frozenset({"tool.py", "test_tool.py", "SPEC.md", "connector_spec.json"})
_SECRET_ENV_KEYS = {
    "GROQ_API_KEY",
    "GOOGLE_API_KEY",
    "UPSTOX_ACCESS_TOKEN",
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_CHAT_ID",
}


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


def ast_audit_test_file(py_path: Path) -> list[str]:
    """Static audit for staged test_tool.py before pytest executes it."""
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
                if top in BLOCKED_IMPORTS or alias.name not in TEST_TOOL_ALLOWED_IMPORTS:
                    violations.append(f"Blocked test import '{alias.name}' (line {node.lineno})")
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            top = mod.split(".")[0]
            if top in BLOCKED_IMPORTS or mod not in TEST_TOOL_ALLOWED_IMPORTS:
                violations.append(f"Blocked test import from '{mod}' (line {node.lineno})")
            if mod == "tl_tools.core":
                for alias in node.names:
                    if alias.name not in _TEST_ALLOWED_CORE_IMPORTS:
                        violations.append(f"Blocked tl_tools.core import '{alias.name}' (line {node.lineno})")
            for alias in node.names:
                if alias.name == "add_to_trendlyne_watchlist":
                    violations.append(f"Blocked mutation import '{alias.name}' (line {node.lineno})")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in TEST_TOOL_BLOCKED_CALL_NAMES:
                violations.append(f"Blocked test call '{node.func.id}()' (line {node.lineno})")
            elif isinstance(node.func, ast.Attribute) and node.func.attr in TEST_TOOL_BLOCKED_ATTR_CALLS:
                violations.append(f"Blocked test attribute call '.{node.func.attr}()' (line {node.lineno})")
        elif isinstance(node, ast.Name) and node.id in _TEST_BLOCKED_NAMES:
            violations.append(f"Blocked test identifier '{node.id}' (line {node.lineno})")
        elif isinstance(node, ast.Attribute):
            if isinstance(node.value, ast.Name) and node.value.id == "read_only_fetch":
                if node.attr not in _ALLOWED_READ_ONLY_FETCH_ATTRS:
                    violations.append(f"Blocked read_only_fetch attribute '.{node.attr}' (line {node.lineno})")
            if node.attr.startswith("__") or node.attr.endswith("__"):
                violations.append(f"Blocked dunder attribute '.{node.attr}' (line {node.lineno})")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            low = node.value.lower()
            if "__pycache__" in low:
                violations.append(f"Blocked test literal '__pycache__' (line {node.lineno})")
            for tok in BLOCKED_LITERALS:
                if tok.lower() in low:
                    violations.append(f"Blocked test literal '{tok}' (line {node.lineno})")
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

    # 0. Exact bundle inventory: reject symlinks, sibling .py files, conftest.py, caches, extras.
    for entry in tool_dir.rglob("*"):
        rel = entry.relative_to(tool_dir)
        if entry.is_symlink():
            errors.append(f"Symlink not allowed in staged bundle: {rel}")
        elif entry.is_file() and len(rel.parts) == 1 and entry.name in ALLOWED_BUNDLE_FILES:
            continue
        else:
            errors.append(f"Unexpected bundle entry: {rel}")

    # 1. AST security check on BOTH tool.py and test_tool.py before any execution.
    risk_tier = classify_risk_tier(tool_dir)
    is_tier_a = risk_tier == "TIER_A_PURE_FILTER"
    errors.extend(f"[AST] {v}" for v in ast_audit_file(tool_dir / "tool.py", strict_tier_a=is_tier_a))
    errors.extend(f"[AST test_tool.py] {v}" for v in ast_audit_test_file(tool_dir / "test_tool.py"))
    spec_path = tool_dir / "connector_spec.json"
    if spec_path.is_file():
        try:
            from tl_tools.core import read_only_fetch

            read_only_fetch.validate_connector_spec_file(spec_path, expected_name=tool_name)
        except Exception as exc:
            errors.append(f"[SPEC] connector_spec.json: {type(exc).__name__}: {exc}")

    # 2. Syntax compile check into a temp dir (never write __pycache__ into staging)
    if not errors:
        with tempfile.TemporaryDirectory() as td:
            for fname in ("tool.py", "test_tool.py"):
                try:
                    py_compile.compile(
                        str(tool_dir / fname),
                        cfile=str(Path(td) / f"{fname}c"),
                        doraise=True,
                    )
                except py_compile.PyCompileError as exc:
                    errors.append(f"[COMPILE] {fname}: {exc}")

    # 3. Run offline pytest on an isolated temp copy (only allowlisted files, no repo cwd,
    #    secret env scrubbed, no conftest, no cache).
    if run_pytest and not errors:
        scrub_prefixes = ("PYTEST_", "COV_CORE_", "COVERAGE_")
        safe_env = {
            k: v
            for k, v in os.environ.items()
            if k not in _SECRET_ENV_KEYS and not k.startswith(scrub_prefixes)
        }
        safe_env["PYTHONDONTWRITEBYTECODE"] = "1"
        # Staged tests are not a security sandbox; prevent repo .env from being re-loaded in-process.
        safe_env["TL_DISABLE_DOTENV"] = "1"
        repo_root = str(Path(__file__).resolve().parent)
        prev_py = safe_env.get("PYTHONPATH", "")
        safe_env["PYTHONPATH"] = repo_root + (os.pathsep + prev_py if prev_py else "")
        with tempfile.TemporaryDirectory() as run_dir:
            run_root = Path(run_dir)
            for fname in ("tool.py", "test_tool.py", "SPEC.md", "connector_spec.json"):
                src = tool_dir / fname
                if src.is_file():
                    shutil.copy2(src, run_root / fname)
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "-q",
                    "--noconftest",
                    "-p",
                    "no:cacheprovider",
                    "-o",
                    "addopts=",
                    str(run_root / "test_tool.py"),
                ],
                capture_output=True,
                text=True,
                timeout=60,
                env=safe_env,
                cwd=str(run_root),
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
    dest.mkdir(parents=False, exist_ok=False)
    src_root = s_dir / tool_name
    for fname in ("tool.py", "test_tool.py", "SPEC.md", "connector_spec.json"):
        src_file = src_root / fname
        if src_file.is_file() and not src_file.is_symlink():
            shutil.copy2(src_file, dest / fname)
    return {"promoted": True, "destination": str(dest), "check": check}


def list_staged_tools(staging_dir: Path | None = None) -> list[str]:
    base = staging_dir or STAGING_DIR
    if not base.is_dir():
        return []
    return sorted(p.name for p in base.iterdir() if p.is_dir() and not p.name.startswith("__"))


def list_retired_tools(retired_dir: Path | None = None) -> list[str]:
    base = retired_dir or RETIRED_DIR
    if not base.is_dir():
        return []
    return sorted(p.name for p in base.iterdir() if p.is_dir() and not p.name.startswith("__"))


def retire_approved_tool(
    tool_name: str,
    *,
    reason: str = "",
    approved_dir: Path | None = None,
    retired_dir: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Reversibly archive an approved plugin into tl_tools/retired/<name>/ with RETIRED_REASON.md."""
    name = str(tool_name or "").strip()
    if not _VALID_TOOL_NAME_RE.match(name):
        return {"retired": False, "reason": f"invalid_tool_name: {name!r}"}
    a_dir = approved_dir or APPROVED_DIR
    r_dir = retired_dir or RETIRED_DIR
    src = a_dir / name
    dest = r_dir / name
    if not src.is_dir():
        return {"retired": False, "reason": f"not_found: {src}"}
    if src.is_symlink():
        return {"retired": False, "reason": f"refused_symlink: {src}"}
    if dest.exists():
        return {"retired": False, "reason": f"already_retired: {dest}"}
    clean_reason = str(reason or "").strip() or "Archived via tool_promoter.py --retire"
    if dry_run:
        return {"retired": False, "reason": "dry_run", "destination": str(dest)}

    r_dir.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dest))
    ts = datetime.now().isoformat(timespec="seconds")
    note = (
        f"# Retired: {name}\n\n"
        f"- **Retired At**: `{ts}`\n"
        f"- **Reason**: {clean_reason}\n"
        f"- **Original Path**: `tl_tools/approved/{name}/`\n\n"
        f"## Re-Activation\n\n"
        f"To restore after backing with a saved Trendlyne screener or new evidence, move this folder\n"
        f"back to `tl_tools/staging/{name}/` and run:\n\n"
        f"```powershell\npython tool_promoter.py --promote {name}\n```\n"
    )
    (dest / "RETIRED_REASON.md").write_text(note, encoding="utf-8")
    return {"retired": True, "destination": str(dest), "reason": clean_reason}


def main() -> int:
    parser = argparse.ArgumentParser(description="Safe promoter & archiver for tl_tools/staging <-> approved <-> retired")
    parser.add_argument("--list", action="store_true", help="List staged tool bundles")
    parser.add_argument("--list-retired", action="store_true", help="List retired tool bundles")
    parser.add_argument("--check", default=None, help="Run AST + compile + pytest checks on a staged tool")
    parser.add_argument("--promote", default=None, help="Validate and promote a staged tool (asks y/n)")
    parser.add_argument("--retire", default=None, help="Archive an approved tool into tl_tools/retired/ (asks y/n unless --yes)")
    parser.add_argument("--reason", default="", help="Reason recorded in RETIRED_REASON.md when using --retire")
    parser.add_argument("--yes", action="store_true", help="Skip interactive confirmation prompt")
    parser.add_argument("--dry-run", action="store_true", help="Preview promotion/retirement without moving files")
    args = parser.parse_args()

    if args.list_retired:
        retired_list = list_retired_tools()
        print("Retired tools:" if retired_list else "No retired tools found.")
        for name in retired_list:
            print(f"  - {name}")
        return 0

    if args.retire:
        if args.dry_run:
            out = retire_approved_tool(args.retire, reason=args.reason, dry_run=True)
            print(f"[DRY_RUN] {out}")
            return 0 if out.get("destination") else 1
        if not args.yes:
            ans = input(f"Retire '{args.retire}' from tl_tools/approved/ to tl_tools/retired/? (y/n): ").strip().lower()
            if ans not in ("y", "yes"):
                print("Retirement cancelled.")
                return 0
        out = retire_approved_tool(args.retire, reason=args.reason)
        if out.get("retired"):
            print(f"[RETIRED] -> {out.get('destination')}")
        else:
            print(f"[ERROR] {out.get('reason')}")
        return 0 if out.get("retired") else 1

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
