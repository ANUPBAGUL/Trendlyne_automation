"""Lightweight zero-cost conditioning helpers (golden examples + playbook rules)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import config

DEFAULT_EXAMPLES_PATH = config.DATA_DIR / "examples.json"
DEFAULT_PLAYBOOK_PATH = config.DATA_DIR / "playbook.json"


def load_examples_snippet(path: Path | str | None = None, limit: int = 3) -> str:
    """Return compact JSON string of 2-3 golden examples for static prompt prefix."""
    fp = Path(path) if path is not None else DEFAULT_EXAMPLES_PATH
    if not fp.exists():
        return ""
    try:
        data = json.loads(fp.read_text(encoding="utf-8"))
        if not isinstance(data, list):
            return ""
        return json.dumps(data[:limit], separators=(",", ":"), ensure_ascii=False)
    except Exception:
        return ""


def load_matching_playbook_rules(
    regime_stance: str = "NEUTRAL",
    path: Path | str | None = None,
    limit: int = 3,
) -> list[str]:
    """Return top 2-3 matching 1-line rules from playbook.json."""
    fp = Path(path) if path is not None else DEFAULT_PLAYBOOK_PATH
    if not fp.exists():
        return []
    try:
        data: Any = json.loads(fp.read_text(encoding="utf-8"))
        if not isinstance(data, list):
            return []
        target = (regime_stance or "NEUTRAL").upper()
        matched: list[str] = []
        for entry in data:
            if not isinstance(entry, dict):
                continue
            r_tag = str(entry.get("regime", "")).upper()
            rule = str(entry.get("rule", "")).strip()
            if rule and r_tag in (target, "ALL"):
                matched.append(rule)
            if len(matched) >= limit:
                break
        return matched
    except Exception:
        return []
