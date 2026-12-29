"""On-demand, reuse-first Tool Builder with honest AST + pytest + real-CSV verification.

Workflow:
1. Search existing tools FIRST (`builtin`, `approved`, `staging`) — never rebuild duplicates.
2. If no strong match exists, synthesize a safe declarative plugin spec for the requirement
   (using Gemini/Groq structured output when configured, strictly bounded to known rules).
3. Render a clean, AST-safe `tool.py`, `test_tool.py`, and `SPEC.md` into `tl_tools/staging/<name>/`.
4. Verify honestly:
   - `tool_promoter.validate_staged_tool()` (AST security + py_compile + offline pytest)
   - Smoke-run `tool.py` against real exported CSV(s) in `exports/*.csv` (reports matched rows,
     found vs missing columns, and top real tickers — zero bluffing).
5. Human approves (`y/n`) via `tool_promoter.py --promote <name>` -> immediately auto-discovered
   and executed by `tl_tools/loader.py` on all future scans with zero code edits.

Usage:
    python tool_smith.py --find "dividend yield low debt"
    python tool_smith.py --require "Low debt high ROE compounders with Piotroski >= 7"
    python tool_smith.py --verify cashflow_margin_expanders
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Literal

import pandas as pd
from pydantic import BaseModel, Field

import config
import tools
from tl_tools import loader, registry
from tool_promoter import APPROVED_DIR, STAGING_DIR, promote_staged_tool, validate_staged_tool

_STOP_WORDS = {
    "the", "and", "for", "with", "that", "from", "into", "find", "show", "need",
    "want", "build", "make", "tool", "stock", "stocks", "check", "high", "good",
    "best", "using", "based", "data", "filter", "rank", "screen", "screener", "all",
    "our", "new", "requirement", "which", "over", "under", "more", "than", "less",
}


class RuleClause(BaseModel):
    column: str = Field(description="CSV column name (e.g. 'ROE Annual %', 'Debt to Equity', 'Piotroski Score')")
    op: Literal[">=", "<=", ">", "<"] = ">="
    threshold: float = Field(description="Numeric cutoff value")
    label: str = Field(description="Short <=6 word reason tag")


class OnDemandToolSpec(BaseModel):
    name: str = Field(description="snake_case identifier (a-z, 0-9, _)")
    track: Literal["long_term", "swing", "all"] = "long_term"
    rank_preset: Literal["quality", "long_term", "swing", "value", "momentum"] = "quality"
    description: str = Field(description="Plain-English purpose (<=20 words)")
    menu_summary: str = Field(description="Compact <=10 word tool menu summary")
    rules: list[RuleClause] = Field(default_factory=list, description="Up to 5 deterministic numeric filter rules")


def _tokenize(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    return {w for w in words if len(w) >= 3 and w not in _STOP_WORDS}


def _read_spec_summary(spec_path: Path) -> str:
    if not spec_path.is_file():
        return ""
    lines = spec_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    keep = [ln.strip() for ln in lines[:12] if ln.strip()]
    return " ".join(keep)


def find_existing_tools(
    requirement: str,
    *,
    approved_dir: Path | None = None,
    staging_dir: Path | None = None,
    min_score: float = 0.35,
) -> list[dict[str, Any]]:
    """Search builtin, approved, and staging tools FIRST to avoid rebuilding existing tools."""
    q_tokens = _tokenize(requirement)
    if not q_tokens:
        return []

    a_dir = approved_dir or APPROVED_DIR
    s_dir = staging_dir or STAGING_DIR
    candidates: list[tuple[str, str, str]] = []

    for spec in registry.TOOL_CATALOG:
        candidates.append(("builtin", spec.name, f"{spec.name} {spec.summary}"))
    for base, status in ((a_dir, "approved"), (s_dir, "staging")):
        if not base.is_dir():
            continue
        for child in sorted(base.iterdir()):
            if not child.is_dir() or child.name.startswith("__"):
                continue
            txt = f"{child.name.replace('_', ' ')} {_read_spec_summary(child / 'SPEC.md')}"
            candidates.append((status, child.name, txt))

    matches: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for status, name, blob in candidates:
        if (status, name) in seen:
            continue
        seen.add((status, name))
        t_tokens = _tokenize(blob)
        overlap = sorted(q_tokens & t_tokens)
        if not overlap:
            continue
        score = round(len(overlap) / len(q_tokens), 2)
        if score >= min_score or len(overlap) >= 2:
            matches.append(
                {
                    "status": status,
                    "name": name,
                    "score": score,
                    "matched_terms": overlap,
                }
            )
    status_rank = {"approved": 0, "builtin": 1, "staging": 2}
    matches.sort(key=lambda m: (-m["score"], status_rank.get(m["status"], 9), m["name"]))
    return matches


def _sanitize_name(raw: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_]+", "_", (raw or "").strip().lower()).strip("_")
    return cleaned[:40] or "custom_research_tool"


def _build_llm_chain():
    google_key = os.getenv("GOOGLE_API_KEY", "").strip()
    groq_key = os.getenv("GROQ_API_KEY", "").strip()
    models = []
    if google_key:
        from langchain_google_genai import ChatGoogleGenerativeAI

        models.append(
            ChatGoogleGenerativeAI(
                model=config.MODELS["commander"],
                google_api_key=google_key,
                request_timeout=float(config.LIMITS.get("llm_timeout_sec", 30)),
                retries=0,
            ).with_structured_output(OnDemandToolSpec)
        )
    if groq_key:
        from langchain_groq import ChatGroq

        models.append(
            ChatGroq(
                model=config.MODELS["analyst_fallback"],
                temperature=0.0,
                groq_api_key=groq_key,
                timeout=float(config.LIMITS.get("llm_timeout_sec", 30)),
                max_retries=0,
            ).with_structured_output(OnDemandToolSpec)
        )
    if not models:
        return None
    if len(models) == 1:
        return models[0]
    return models[0].with_fallbacks(models[1:])


def draft_spec_from_requirement(requirement: str, *, llm_chain=None) -> OnDemandToolSpec:
    """Synthesize a bounded declarative ToolSpec from a natural-language requirement."""
    chain = llm_chain if llm_chain is not None else _build_llm_chain()
    if chain is not None:
        from langchain_core.messages import HumanMessage, SystemMessage

        known_cols = [
            "Durability Score", "Valuation Score", "Momentum Score",
            "ROE Annual %", "ROCE Annual %", "PE TTM", "PBV Adjusted",
            "Debt to Equity", "Revenue YoY Growth %", "Net Profit YoY Growth %",
            "Operating Profit Margin Annual %", "Piotroski Score", "Sloan Ratio",
            "Altman Zscore", "Promoter holding pledge percentage % Qtr",
            "Market Cap", "Dividend Yield %", "Day volume multiple of week",
        ]
        sys_msg = SystemMessage(
            content=(
                "Design a compact, read-only Indian stock filter/ranking plugin spec.\n"
                f"Prefer column names from: {known_cols}.\n"
                "Include at most 5 numeric RuleClause entries with realistic thresholds. "
                "Output only structured JSON matching OnDemandToolSpec."
            )
        )
        human_msg = HumanMessage(content=f"New research requirement: {requirement}")
        spec: OnDemandToolSpec = chain.invoke([sys_msg, human_msg])
        spec.name = _sanitize_name(spec.name)
        spec.rules = spec.rules[:5]
        return spec

    # Deterministic offline fallback when no LLM key is configured
    low = (requirement or "").lower()
    rules: list[RuleClause] = []
    if "roe" in low:
        rules.append(RuleClause(column="ROE Annual %", op=">=", threshold=15.0, label="ROE >= 15%"))
    if "debt" in low:
        rules.append(RuleClause(column="Debt to Equity", op="<=", threshold=0.5, label="Low debt <= 0.5"))
    if "piotroski" in low:
        rules.append(RuleClause(column="Piotroski Score", op=">=", threshold=7.0, label="Piotroski >= 7"))
    if "dividend" in low:
        rules.append(RuleClause(column="Dividend Yield %", op=">=", threshold=1.5, label="Dividend yield >= 1.5%"))
    if "durability" in low or not rules:
        rules.append(RuleClause(column="Durability Score", op=">=", threshold=65.0, label="Durability >= 65"))
    track: Literal["long_term", "swing", "all"] = "swing" if any(k in low for k in ("swing", "momentum", "breakout")) else "long_term"
    preset: Literal["quality", "long_term", "swing", "value", "momentum"] = "swing" if track == "swing" else "long_term"
    slug = "_".join(sorted(_tokenize(requirement))[:3]) or "custom_filter"
    return OnDemandToolSpec(
        name=_sanitize_name(slug),
        track=track,
        rank_preset=preset,
        description=(requirement or "Custom research filter")[:100],
        menu_summary=f"Custom {track} filter ({len(rules)} rule(s))",
        rules=rules[:5],
    )


def _render_tool_py(spec: OnDemandToolSpec) -> str:
    rules_json = json.dumps([r.model_dump() for r in spec.rules], indent=4, ensure_ascii=False)
    safe_purpose = re.sub(r"[\r\n]+", " ", str(spec.description or "")).strip()[:200]
    docstring = (
        f"Auto-generated read-only plugin: {spec.name}\n\n"
        f"Purpose: {safe_purpose}\n"
        "Generated by tool_smith.py from declarative rules (AST-safe, 0 LLM tokens)."
    )
    return f'''{docstring!r}

from __future__ import annotations

import re
from typing import Any

from tl_tools.core.rules import check_red_flags, classify_quality_and_timing, rank_candidates

TRACK = {spec.track!r}
RANK_PRESET = {spec.rank_preset!r}
RULES: list[dict[str, Any]] = {rules_json}


def _norm_key(name: str) -> str:
    return re.sub(r"\\s+", " ", str(name or "").replace(".", " ")).strip().lower()


def _to_num(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).replace(",", "").replace("₹", "").replace("%", "").strip()
    if not s or s.lower() in ("nan", "none", "-", "--", "na", "n/a"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _get_col_value(row: dict[str, Any], target_col: str) -> tuple[bool, float | None]:
    target_norm = _norm_key(target_col)
    for k, v in row.items():
        if _norm_key(k) == target_norm:
            return True, _to_num(v)
    return False, None


def run(rows: list[dict[str, Any]], top_n: int = 5) -> dict[str, Any]:
    """Filter rows by declarative rules, rank deterministically, and report missing columns."""
    kept: list[dict[str, Any]] = []
    found_cols: set[str] = set()
    missing_cols: set[str] = set()

    for row in rows or []:
        ok = True
        for rule in RULES:
            col = str(rule["column"])
            op = str(rule["op"])
            thr = float(rule["threshold"])
            exists, num = _get_col_value(row, col)
            if not exists:
                missing_cols.add(col)
                continue
            found_cols.add(col)
            if num is None:
                ok = False
                break
            if op == ">=" and not (num >= thr):
                ok = False
                break
            if op == "<=" and not (num <= thr):
                ok = False
                break
            if op == ">" and not (num > thr):
                ok = False
                break
            if op == "<" and not (num < thr):
                ok = False
                break
        if ok:
            kept.append(row)

    ranked = rank_candidates(kept, preset=RANK_PRESET, top_n=top_n)
    top = []
    for row in ranked:
        bundle = {{"metrics": row, "snapshot": row.get("snapshot") or {{}}}}
        flags = check_red_flags(bundle)
        cls = classify_quality_and_timing(bundle, flags)
        top.append({{
            "ticker": row.get("ticker", ""),
            "rank_score": row.get("rank_score", 0.0),
            "quality_grade": cls["quality_grade"],
            "entry_timing": cls["entry_timing"],
            "track": cls["track"],
            "red_flags": [f["code"] for f in flags],
        }})
    return {{
        "tool": {spec.name!r},
        "track": TRACK,
        "preset": RANK_PRESET,
        "input_rows": len(rows or []),
        "matched_rows": len(kept),
        "found_columns": sorted(found_cols),
        "missing_columns": sorted(missing_cols),
        "top": top,
    }}
'''


def _render_test_py(spec: OnDemandToolSpec) -> str:
    return f'''"""Offline unit test for staged plugin: {spec.name}."""

from __future__ import annotations

import importlib.util
from pathlib import Path


def _load_tool():
    p = Path(__file__).resolve().parent / "tool.py"
    spec = importlib.util.spec_from_file_location("staged_{spec.name}", str(p))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_run_returns_expected_contract():
    mod = _load_tool()
    rows = [
        {{"ticker": "ALPHA", "Durability Score": 85, "Valuation Score": 60, "ROE Annual %": 22, "Debt to Equity": 0.2, "Piotroski Score": 8, "Dividend Yield %": 2.5}},
        {{"ticker": "BETA", "Durability Score": 40, "Valuation Score": 30, "ROE Annual %": 6, "Debt to Equity": 2.5, "Piotroski Score": 3, "Dividend Yield %": 0.2}},
    ]
    out = mod.run(rows, top_n=5)
    assert out["tool"] == {spec.name!r}
    assert isinstance(out["top"], list)
    assert out["input_rows"] == 2
'''


def _render_spec_md(spec: OnDemandToolSpec) -> str:
    rules_md = "\n".join(
        f"- `{r.column}` `{r.op}` `{r.threshold}` — {r.label}" for r in spec.rules
    ) or "- *(No numeric filter rules; pure ranking)*"
    return (
        f"# {spec.name}\n\n"
        f"Menu: - {spec.name}(rows, top_n) [0pg]: {spec.menu_summary}\n\n"
        f"- **Track**: `{spec.track}`\n"
        f"- **Rank Preset**: `{spec.rank_preset}`\n"
        f"- **Description**: {spec.description}\n"
        f"Hypothesis: {spec.description}\n"
        f"Target Blind Spot: Specify the recurring VERIFY_GAP or missing data axis this tool addresses.\n"
        f"Kill Criterion: Retire if missing_columns >= 50% over 3+ runs, or if mean forward excess <= 0% / IC <= 0 after n >= 30 matured observations.\n\n"
        f"## Rules\n\n{rules_md}\n"
    )


def write_staged_tool(
    spec: OnDemandToolSpec,
    *,
    staging_dir: Path | None = None,
    overwrite: bool = False,
) -> Path:
    """Write validated plugin bundle strictly inside `tl_tools/staging/<name>/`."""
    base = staging_dir or STAGING_DIR
    name = _sanitize_name(spec.name)
    spec = spec.model_copy(update={"name": name})
    out_dir = base / name
    if out_dir.exists() and not overwrite:
        raise FileExistsError(f"Staged tool '{name}' already exists at {out_dir}")
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "tool.py").write_text(_render_tool_py(spec), encoding="utf-8")
    (out_dir / "test_tool.py").write_text(_render_test_py(spec), encoding="utf-8")
    (out_dir / "SPEC.md").write_text(_render_spec_md(spec), encoding="utf-8")
    return out_dir


def verify_tool_on_real_csvs(
    tool_name: str,
    *,
    staging_dir: Path | None = None,
    exports_dir: Path | None = None,
    max_csvs: int = 2,
) -> dict[str, Any]:
    """Honestly smoke-run a staged plugin against latest real exported CSVs in `exports/`."""
    s_dir = staging_dir or STAGING_DIR
    tool_py = s_dir / tool_name / "tool.py"
    if not tool_py.is_file():
        return {"status": "missing_tool", "csvs": []}

    e_dir = exports_dir or config.EXPORTS_DIR
    csvs = sorted(e_dir.glob("*.csv"), key=lambda p: p.stat().st_mtime, reverse=True)[:max_csvs] if e_dir.is_dir() else []
    if not csvs:
        return {"status": "no_csvs", "csvs": []}

    spec = importlib.util.spec_from_file_location(f"smoke_{tool_name}", str(tool_py))
    if spec is None or spec.loader is None:
        return {"status": "load_error", "csvs": []}
    mod = importlib.util.module_from_spec(spec)
    old_bytecode = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = old_bytecode

    results = []
    for csv_path in csvs:
        try:
            df = pd.read_csv(csv_path)
            df.columns = [re.sub(r"\s+", " ", str(c)).strip() for c in df.columns]
            rows = df.to_dict(orient="records")
            for r in rows:
                if "ticker" not in r:
                    r["ticker"] = str(r.get("NSE code") or r.get("BSE code") or r.get("Stock") or "").strip().upper()
            out = mod.run(rows, top_n=5)
            results.append(
                {
                    "csv": csv_path.name,
                    "input_rows": len(rows),
                    "matched_rows": out.get("matched_rows", len(out.get("top") or [])),
                    "found_columns": out.get("found_columns", []),
                    "missing_columns": out.get("missing_columns", []),
                    "top_tickers": [x.get("ticker") for x in (out.get("top") or []) if x.get("ticker")],
                }
            )
        except Exception as exc:
            results.append({"csv": csv_path.name, "error": f"{type(exc).__name__}: {exc}"})
    return {"status": "ok", "csvs": results}


def verify_staged_tool_honestly(
    tool_name: str,
    *,
    staging_dir: Path | None = None,
    exports_dir: Path | None = None,
) -> dict[str, Any]:
    """Full honest check: AST + py_compile + offline pytest + real exported CSV smoke."""
    gate = validate_staged_tool(tool_name, staging_dir=staging_dir, run_pytest=True)
    smoke = verify_tool_on_real_csvs(tool_name, staging_dir=staging_dir, exports_dir=exports_dir) if gate["passed"] else {"status": "skipped_failed_gate", "csvs": []}
    return {"tool_name": tool_name, "gate": gate, "real_csv_smoke": smoke}


def main() -> int:
    parser = argparse.ArgumentParser(description="Reuse-first on-demand Tool Builder with honest verification")
    parser.add_argument("--find", default=None, help="Search existing builtin/approved/staging tools first")
    parser.add_argument("--require", default=None, help="New research requirement: reuse first, else build & verify")
    parser.add_argument("--verify", default=None, help="Run AST + pytest + real-CSV smoke test on a staged tool")
    parser.add_argument("--force", action="store_true", help="Build even if a similar tool already exists")
    parser.add_argument("--interactive", action="store_true", help="Prompt y/n to promote after passing verification")
    args = parser.parse_args()

    if args.find:
        matches = find_existing_tools(args.find)
        if not matches:
            print("No matching existing tools found. Safe to build a new one.")
            return 0
        print("Existing matching tools (reuse before rebuilding):")
        for m in matches:
            print(f"  - [{m['status']}] {m['name']} (score={m['score']}, terms={m['matched_terms']})")
        return 0

    if args.verify:
        res = verify_staged_tool_honestly(args.verify)
        print(json.dumps(res, indent=2))
        return 0 if res["gate"]["passed"] else 1

    if args.require:
        existing = find_existing_tools(args.require)
        strong = [m for m in existing if m["score"] >= 0.5]
        if strong and not args.force:
            print("[REUSE] Found strong existing match(es) — skipping duplicate build:")
            for m in strong:
                print(f"  - [{m['status']}] {m['name']} (score={m['score']}, terms={m['matched_terms']})")
            print("Use --force if you genuinely need a separate new tool.")
            return 0

        spec = draft_spec_from_requirement(args.require)
        out_dir = write_staged_tool(spec, overwrite=args.force)
        print(f"[STAGED] Created {out_dir}")
        res = verify_staged_tool_honestly(spec.name)
        print(json.dumps(res, indent=2))
        if not res["gate"]["passed"]:
            return 1
        if args.interactive:
            ans = input(f"\nPromote '{spec.name}' to tl_tools/approved/ now? (y/n): ").strip().lower()
            if ans in ("y", "yes"):
                p_out = promote_staged_tool(spec.name, run_pytest=False)
                print(f"[PROMOTED] -> {p_out.get('destination')}" if p_out.get("promoted") else f"[ERROR] {p_out.get('reason')}")
                return 0 if p_out.get("promoted") else 1
        else:
            print(f"\nTo make permanent & auto-discovered on all future scans:")
            print(f"  python tool_promoter.py --promote {spec.name}")
        return 0

    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
