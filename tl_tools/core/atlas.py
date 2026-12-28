"""Trendlyne Semantic Atlas & Parameter Ontology (Phase 1 — zero-token semantic spine).

Defines what every Trendlyne feature and parameter MEANS once in code/JSON so
Router, Analyst, Critic, and zero-token Verifier share the exact same contract:
  - data/trendlyne_atlas.json           (features, plan tier, source of truth, sync contract, traps)
  - data/trendlyne_param_ontology.json  (1,373 params tagged w/ concept, polarity, sector_scope, null_trap)

Run directly to rebuild the ontology from data/trendlyne_params_india_full.json:
    python -m tl_tools.core.atlas --build-ontology
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

import config

ATLAS_PATH = config.DATA_DIR / "trendlyne_atlas.json"
ONTOLOGY_PATH = config.DATA_DIR / "trendlyne_param_ontology.json"
FULL_CATALOG_PATH = config.DATA_DIR / "trendlyne_params_india_full.json"

_BFSI_SECTOR_RE = re.compile(
    r"\b(?:bank(?:ing|s)?|nbfc|financial\s+services|housing\s+finance|microfinance|"
    r"insurance|life\s+insurance|general\s+insurance|asset\s+management|amc|lending|bfsi)\b",
    re.I,
)
_VALUATION_CHEAP_RE = re.compile(
    r"\b(?:cheap(?:\s+valuation)?|undervalued|attractive(?:ly)?\s+(?:valued|priced)|"
    r"inexpensive|bargain\s+valuation|low\s+valuation)\b",
    re.I,
)
_VALUATION_NEGATION_RE = re.compile(
    r"\b(?:not\s+cheap|expensive|rich(?:ly)?\s+valued|overvalued|premium\s+valuation|"
    r"unattractive|below\s+own\s+(?:historical|\d+\s*y)|historical\s+pe|own\s+avg)\b",
    re.I,
)
_NON_BFSI_METRIC_RE = re.compile(
    r"\b(?:sloan\s+ratio|altman\s+z[-\s]?score|debt[\s-]+to[\s-]+equity|d\s*/\s*e\s+(?:ratio)?|"
    r"ev\s*/\s*ebitda|cfo\s*/\s*pat|free\s+cash\s+flow\s+yield)\b",
    re.I,
)
_BFSI_QUALIFIED_RE = re.compile(
    r"\b(?:not\s+applicable|n/a|skip|exclude|ignore|invalid\s+for\s+(?:banks?|bfsi|nbfc)|"
    r"cannot\s+apply|do\s+not\s+use)\b",
    re.I,
)
_LOW_DURABILITY_RE = re.compile(r"\b(?:low|weak|poor)\s+durability\b", re.I)
_HIGH_DURABILITY_RE = re.compile(r"\b(?:high|strong|excellent)\s+durability\b", re.I)
_LOW_MOMENTUM_RE = re.compile(r"\b(?:weak|poor|low|bearish)\s+momentum\b", re.I)
_HIGH_MOMENTUM_RE = re.compile(r"\b(?:strong|high|bullish)\s+momentum\b", re.I)

_SCORE_NUM_RE = r"(\d{1,3}(?:\.\d+)?)"
_VALUATION_SCORE_RE = re.compile(
    rf"(?:trendlyne\s+)?val(?:uation)?(?:\s+score)?\s*(?:is|=|:|of|at|\(|)?\s*{_SCORE_NUM_RE}",
    re.I,
)
_DURABILITY_SCORE_RE = re.compile(
    rf"(?:trendlyne\s+)?dur(?:ability)?(?:\s+score)?\s*(?:is|=|:|of|at|\(|)?\s*{_SCORE_NUM_RE}",
    re.I,
)
_MOMENTUM_SCORE_RE = re.compile(
    rf"(?:trendlyne\s+)?mom(?:entum)?(?:\s+score)?\s*(?:is|=|:|of|at|\(|)?\s*{_SCORE_NUM_RE}",
    re.I,
)

# Exact parameter-name patterns for deterministic classification
_NULL_TRAP_RE = re.compile(r"\b(?:gsm\s+stage|asm\s+(?:long|short)\s+term\s+stage)\b", re.I)
_BFSI_ONLY_RE = re.compile(
    r"\b(?:gnpa|nnpa|npa\b|casa\b|nim\b|net\s+interest\s+margin|net\s+interest\s+income|"
    r"provision(?:s|\s+coverage)|gross\s+advances|deposits?\b|per\s+branch|"
    r"capital\s+adequacy|car\b|slippage|credit\s+cost|earning\s+assets|tier\s*1)\b",
    re.I,
)
_NON_BFSI_ONLY_RE = re.compile(
    r"\b(?:sloan\s+ratio|altman\s+zscore|debt\s+to\s+(?:total\s+)?equity|"
    r"interest\s+coverage|ev\s+per\s+ebitda|ebitda|ebit\b|inventory|receivable|"
    r"working\s+capital|cash\s+from\s+operating|operating\s+cash\s+flow|"
    r"operting\s+profit|operating\s+profit\s+margin)\b",
    re.I,
)
_LOWER_IS_BETTER_RE = re.compile(
    r"\b(?:debt\b|pledge\b|weakness|threat|negative\s+score|sell\s+zone|"
    r"days\s+traded\s+below|downgrade|beta\b|volatility|drawdown|"
    r"npa\b|provision|slippage|tax\b|expense|pe\s+ttm|price\s+to\s+book|"
    r"price\s+to\s+sales|price\s+to\s+cashflow|ev\s+per\s+ebitda|peg\s+ttm|"
    r"discount\s+to\s+52\s*week\s+high|insider\s+sell|sast\s+sell|"
    r"asm\s+(?:long|short)|gsm\s+stage|bearish|resistance|graham\s+ratio)\b",
    re.I,
)
_HIGHER_IS_BETTER_RE = re.compile(
    r"\b(?:trendlyne\s+valuation\s+score|trendlyne\s+durability\s+score|"
    r"trendlyne\s+momentum\s+score|normalized\s+momentum\s+score|"
    r"prev\s+(?:day|week|month)\s+trendlyne\s+(?:valuation|durability|momentum)\s+score|"
    r"piotroski|altman\s+zscore|swot\s+strengths|swot\s+opportunities|"
    r"tl\s+checklist\s+positive|buy\s+zone|roe\b|roce\b|roic\b|roa\b|"
    r"return\s+on\s+(?:equity|assets)|growth|margin|operating\s+cash\s+flow|"
    r"interest\s+coverage|sharpe\s+ratio|relative\s+returns|dividend\s+yield|"
    r"upgrade|upside|target\s+price|eps\b|casa\b|nim\b|ebitda\s+margin|"
    r"net\s+profit\s+margin|operating\s+profit\s+margin|tobin\s+q)\b",
    re.I,
)
_FLAG_RE = re.compile(r"^(?:is\s+|has\s+)|(?:cross(?:es|over)?|zone$)", re.I)


def classify_parameter(param: dict[str, Any]) -> dict[str, Any]:
    """Deterministically tag one Trendlyne parameter with concept, polarity, scope, and traps."""
    name = str(param.get("name") or "").strip()
    cat = str(param.get("category") or "").strip()
    sub = str(param.get("sub_category") or "").strip()
    low = name.lower()
    cat_low = cat.lower()
    sub_low = sub.lower()

    # 1. Concept group
    if sub_low == "dvm score":
        concept = "dvm_velocity" if low.startswith("prev ") else "dvm_score"
    elif sub_low in ("swot", "tl checklist"):
        concept = "swot_checklist"
    elif sub_low == "pe/pbv zone":
        concept = "pe_pbv_zone"
    elif sub_low == "banking parameters" or _BFSI_ONLY_RE.search(name):
        concept = "bfsi_specific"
    elif _NULL_TRAP_RE.search(name) or sub_low in ("asm", "gsm", "risk parameters"):
        concept = "surveillance_risk"
    elif "pledge" in low:
        concept = "ownership_pledge"
    elif cat_low == "insider trades" or "sast" in sub_low:
        concept = "insider_sast"
    elif cat_low == "broker reports":
        concept = "broker_consensus"
    elif cat_low == "shareholding":
        concept = "ownership_holding"
    elif cat_low == "group metrics":
        concept = "relative_strength"
    elif cat_low == "f&o":
        concept = "fno_positioning"
    elif sub_low in ("valuation",) or re.search(r"\b(?:pe\s+\d+yr|pe\s+ttm|price\s+to|ev\s+per|peg\b|graham)", low):
        concept = "valuation_multiple"
    elif sub_low in ("sloan ratio", "debt to equity", "interest coverage ratio") or "altman" in low:
        concept = "leverage_solvency"
    elif cat_low == "cash flow" or "cash from operating" in low or "operating cash flow" in low:
        concept = "cash_flow"
    elif sub_low in ("dividend", "dividends"):
        concept = "dividend_capital"
    elif sub_low in ("roe", "roce", "roic", "return on equity", "return on assets") or "piotroski" in low or "margin" in low:
        concept = "profitability_quality"
    elif "growth" in low or sub_low in ("revenue", "profit", "earnings", "eps", "revenue growth", "net profit growth"):
        concept = "growth_earnings"
    elif cat_low.startswith("technicals"):
        concept = "technical_trend"
    elif cat_low == "price & volume":
        concept = "price_volume"
    elif cat_low in ("balance sheet", "income statement", "financial ratios", "ratios"):
        concept = "financial_statement"
    else:
        concept = "metadata_other"

    # 2. Sector scope
    if sub_low == "banking parameters" or _BFSI_ONLY_RE.search(name):
        sector_scope = "bfsi_only"
    elif _NON_BFSI_ONLY_RE.search(name):
        sector_scope = "non_bfsi"
    else:
        sector_scope = "all"

    # 3. Null trap
    null_trap = bool(_NULL_TRAP_RE.search(name))

    # 4. Polarity (check explicit overrides BEFORE regexes)
    semantic_note = ""
    if "trendlyne valuation score" in low:
        polarity = "higher_is_better"
        semantic_note = "0-100 where HIGHER=CHEAPER (>=60 cheap, 40-59 mid, <=35 expensive vs market)."
    elif "trendlyne durability score" in low:
        polarity = "higher_is_better"
        semantic_note = "0-100 financial strength/stability; higher is stronger."
    elif "trendlyne momentum score" in low or "normalized momentum score" in low:
        polarity = "higher_is_better"
        semantic_note = "0-100 price/trend strength; higher is stronger."
    elif "swot threats" in low or "swot weakness" in low or "tl checklist negative" in low:
        polarity = "lower_is_better"
        semantic_note = "Count of red flags/weaknesses; lower is cleaner."
    elif "days traded below current" in low:
        polarity = "lower_is_better"
        semantic_note = "Lower % means cheaper vs stock's own historical valuation band."
    elif "is stock in pe buy zone" in low or "is stock in pbv buy zone" in low:
        polarity = "flag"
        semantic_note = "1 = cheap vs own historical band (not necessarily vs peers/market)."
    elif "is stock in pe sell zone" in low or "is stock in pbv sell zone" in low:
        polarity = "flag"
        semantic_note = "1 = expensive vs own historical band."
    elif null_trap:
        polarity = "lower_is_better"
        semantic_note = "NULL TRAP: non-surveillance stocks store NULL, NOT 0; never filter with '= 0'."
    elif _FLAG_RE.search(name) and not re.search(r"score|ratio|%", low):
        polarity = "flag"
    elif "interest coverage" in low:
        polarity = "higher_is_better"
    elif "sloan ratio" in low:
        polarity = "neutral"
        semantic_note = "Sweet spot near 0 (-10% to +10%); extreme positive signals accrual bloat. Non-BFSI only."
    elif _HIGHER_IS_BETTER_RE.search(name) and not re.search(r"\b(?:sell|negative|weakness|threat|expense|tax|debt)\b", low):
        polarity = "higher_is_better"
    elif _LOWER_IS_BETTER_RE.search(name):
        polarity = "lower_is_better"
    else:
        polarity = "neutral"

    if sector_scope == "non_bfsi" and not semantic_note:
        semantic_note = "Do not apply to Banks/NBFCs/Insurers."
    elif sector_scope == "bfsi_only" and not semantic_note:
        semantic_note = "Applicable to Banks/NBFCs/BFSI only."

    entry: dict[str, Any] = {
        "name": name,
        "category": cat,
        "sub_category": sub,
        "tier": str(param.get("tier") or "No"),
        "backtest": bool(param.get("backtest", False)),
        "concept_group": concept,
        "polarity": polarity,
        "sector_scope": sector_scope,
        "null_trap": null_trap,
    }
    if semantic_note:
        entry["semantic_note"] = semantic_note
    return entry


def build_parameter_ontology(
    catalog_path: Path | None = None,
    output_path: Path | None = None,
) -> dict[str, Any]:
    """Generate data/trendlyne_param_ontology.json from the full India parameter catalog."""
    cat_path = catalog_path or FULL_CATALOG_PATH
    out_path = output_path or ONTOLOGY_PATH
    raw = json.loads(cat_path.read_text(encoding="utf-8"))
    raw_params = raw.get("parameters") or []
    entries = [classify_parameter(p) for p in raw_params]

    ontology = {
        "version": "1.0",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "source_catalog": cat_path.name,
        "total_parameters": len(entries),
        "summary": {
            "by_concept_group": dict(Counter(e["concept_group"] for e in entries).most_common()),
            "by_polarity": dict(Counter(e["polarity"] for e in entries).most_common()),
            "by_sector_scope": dict(Counter(e["sector_scope"] for e in entries).most_common()),
            "by_tier": dict(Counter(e["tier"] for e in entries).most_common()),
            "null_trap_count": sum(1 for e in entries if e["null_trap"]),
            "backtestable_count": sum(1 for e in entries if e["backtest"]),
        },
        "parameters": entries,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(ontology, indent=2, ensure_ascii=False), encoding="utf-8")
    return ontology


@lru_cache(maxsize=4)
def _load_json_cached(path_str: str, mtime_ns: int) -> dict[str, Any]:
    return json.loads(Path(path_str).read_text(encoding="utf-8"))


def load_atlas(path: Path | None = None) -> dict[str, Any]:
    """Load data/trendlyne_atlas.json with mtime-safe caching."""
    p = path or ATLAS_PATH
    if not p.is_file():
        return {"version": "missing", "features": {}, "semantic_rules": []}
    return _load_json_cached(str(p.resolve()), p.stat().st_mtime_ns)


def load_ontology(path: Path | None = None) -> dict[str, Any]:
    """Load data/trendlyne_param_ontology.json with mtime-safe caching."""
    p = path or ONTOLOGY_PATH
    if not p.is_file():
        return {"version": "missing", "total_parameters": 0, "summary": {}, "parameters": []}
    return _load_json_cached(str(p.resolve()), p.stat().st_mtime_ns)


def lookup_param(name: str, ontology: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Case- and whitespace-insensitive parameter lookup in the ontology."""
    target = re.sub(r"\s+", " ", (name or "").strip().lower())
    if not target:
        return None
    ont = ontology if ontology is not None else load_ontology()
    for entry in ont.get("parameters") or []:
        norm = re.sub(r"\s+", " ", str(entry.get("name") or "").strip().lower())
        if norm == target:
            return entry
    return None


def is_bfsi_stock(evidence_bundle: dict[str, Any]) -> bool:
    """Return True strictly when observed sector/industry text indicates a BFSI stock."""
    snap = evidence_bundle.get("snapshot") or {}
    metrics = evidence_bundle.get("metrics") or {}
    parts = [
        str(snap.get("sector") or ""),
        str(snap.get("industry") or ""),
        str(metrics.get("Sector") or ""),
        str(metrics.get("Industry") or ""),
    ]
    return bool(_BFSI_SECTOR_RE.search(" | ".join(parts)))


def _extract_dvm_score(bundle: dict[str, Any], key_hint: str) -> float | None:
    metrics = bundle.get("metrics") or {}
    for k, v in metrics.items():
        if key_hint in re.sub(r"\s+", " ", str(k).lower()):
            try:
                if v is not None and not isinstance(v, bool):
                    return float(str(v).replace(",", "").strip())
            except (TypeError, ValueError):
                pass
    # Fallback: parse compact snapshot line like "DVM: D=85, V=30.3, M=62" or full words
    snap = bundle.get("snapshot") or {}
    text = f"{snap.get('dvm_scores', '')} {snap.get('summary', '')}"
    pat = {
        "valuation": r"(?:valuation|\bV\b)\s*[:=]\s*(\d{1,3}(?:\.\d+)?)",
        "durability": r"(?:durability|\bD\b)\s*[:=]\s*(\d{1,3}(?:\.\d+)?)",
        "momentum": r"(?:momentum|\bM\b)\s*[:=]\s*(\d{1,3}(?:\.\d+)?)",
    }.get(key_hint)
    if pat:
        m = re.search(pat, text, re.I)
        if m:
            try:
                return float(m.group(1))
            except ValueError:
                return None
    return None


def check_semantic_contradictions(line: str, evidence_bundle: dict[str, Any]) -> list[str]:
    """Zero-token Trendlyne semantic checks grounded in the Atlas & Ontology."""
    text = str(line or "").strip()
    if not text:
        return []
    issues: list[str] = []

    # 1. Trendlyne Valuation Score polarity (0-100 where HIGHER = CHEAPER, <=35 = expensive)
    val_score = _extract_dvm_score(evidence_bundle, "valuation")
    if val_score is not None and val_score < 40.0:
        if _VALUATION_CHEAP_RE.search(text) and not _VALUATION_NEGATION_RE.search(text):
            issues.append(
                f"Trendlyne Valuation Score polarity mismatch: calls valuation cheap while score is {val_score:.1f}/100 (higher=cheaper; <40 is expensive vs market)"
            )
    else:
        # Also catch self-contradictory prose like "cheap valuation 32.8" even if metric key absent
        m_vs = _VALUATION_SCORE_RE.search(text)
        if m_vs:
            inline_v = float(m_vs.group(1))
            if 0.0 <= inline_v < 40.0 and _VALUATION_CHEAP_RE.search(text) and not _VALUATION_NEGATION_RE.search(text):
                issues.append(
                    f"Trendlyne Valuation Score polarity mismatch: calls score {inline_v:.1f}/100 cheap (higher=cheaper; <40 is expensive vs market)"
                )

    # 2. Durability / Momentum polarity sanity
    dur_score = _extract_dvm_score(evidence_bundle, "durability")
    if dur_score is not None:
        if dur_score >= 65.0 and _LOW_DURABILITY_RE.search(text):
            issues.append(f"Claims low durability while Trendlyne Durability Score is {dur_score:.1f}/100")
        elif dur_score < 40.0 and _HIGH_DURABILITY_RE.search(text):
            issues.append(f"Claims high durability while Trendlyne Durability Score is {dur_score:.1f}/100")

    mom_score = _extract_dvm_score(evidence_bundle, "momentum")
    if mom_score is not None:
        if mom_score >= 70.0 and _LOW_MOMENTUM_RE.search(text):
            issues.append(f"Claims weak momentum while Trendlyne Momentum Score is {mom_score:.1f}/100")
        elif mom_score < 35.0 and _HIGH_MOMENTUM_RE.search(text):
            issues.append(f"Claims strong momentum while Trendlyne Momentum Score is {mom_score:.1f}/100")

    # 3. BFSI ratio exclusion rule (never grade banks/NBFCs on Sloan/Altman/D/E/EV-EBITDA/CFO-PAT)
    if is_bfsi_stock(evidence_bundle):
        m_nb = _NON_BFSI_METRIC_RE.search(text)
        if m_nb and not _BFSI_QUALIFIED_RE.search(text):
            issues.append(
                f"BFSI semantic rule violation: cites non-BFSI metric '{m_nb.group(0)}' on a BFSI stock (use GNPA/NNPA/ROA/NIM/CAR instead)"
            )

    return issues


def format_semantic_prompt_rules(audience: str = "analyst", max_chars: int = 700) -> str:
    """Return compact static Trendlyne semantic rules for LLM prefix caching."""
    atlas = load_atlas()
    rules = atlas.get("semantic_rules") or []
    parts: list[str] = []
    for r in rules:
        applies = r.get("applies_to") or []
        if audience not in applies and "all" not in applies:
            continue
        txt = str(r.get("prompt_rule") or "").strip()
        if not txt:
            continue
        candidate = " ".join(parts + [txt])
        if len(candidate) > max_chars:
            break
        parts.append(txt)
    if not parts:
        return (
            "Trendlyne Valuation Score is 0-100 where HIGHER=CHEAPER (>=60 cheap, <=35 expensive vs market); "
            "never apply D/E, Sloan, Altman, or CFO/PAT to BFSI stocks."
        )
    return " ".join(parts)


def get_atlas_summary() -> dict[str, Any]:
    """Compact Atlas + Ontology status snapshot for dashboards/tests/scout."""
    atlas = load_atlas()
    ont = load_ontology()
    feats = atlas.get("features") or {}
    return {
        "atlas_version": atlas.get("version"),
        "default_plan_tier": atlas.get("default_plan_tier"),
        "total_features": len(feats),
        "by_lifecycle": dict(Counter(f.get("lifecycle_state", "unknown") for f in feats.values())),
        "by_source_of_truth": dict(Counter(f.get("source_of_truth", "unknown") for f in feats.values())),
        "by_plan_tier": dict(Counter(f.get("plan_tier", "unknown") for f in feats.values())),
        "semantic_rules_count": len(atlas.get("semantic_rules") or []),
        "ontology_parameters": int(ont.get("total_parameters") or 0),
        "ontology_summary": ont.get("summary") or {},
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Trendlyne Semantic Atlas & Parameter Ontology utility")
    parser.add_argument("--build-ontology", action="store_true", help="Rebuild data/trendlyne_param_ontology.json")
    parser.add_argument("--summary", action="store_true", help="Print compact Atlas + Ontology summary JSON")
    args = parser.parse_args(argv)
    if args.build_ontology:
        ont = build_parameter_ontology()
        print(f"Built {ONTOLOGY_PATH} ({ont['total_parameters']} parameters)")
        print(json.dumps(ont["summary"], indent=2))
    if args.summary or not args.build_ontology:
        print(json.dumps(get_atlas_summary(), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
