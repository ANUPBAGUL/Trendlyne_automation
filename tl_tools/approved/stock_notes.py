"""HITL-gated, idempotent Trendlyne Stock Notes mirror (Phase 4).

Uses live-verified modal URL & selectors (verified read-only 2026-12-28):
  - URL      : /member/diary/modal/{id}/{TICKER}/{slug}/
  - Form     : form[action*="/member/diary-notes/note/"]
  - Title    : input[name="field_title"]
  - Body     : textarea#id_add_notes  (name="add_notes")
  - Submit   : button[type="submit"] ("Save")

Safety contract:
  - `confirm=False` (default) ALWAYS returns a dry-run preview without touching Chrome.
  - `confirm=True` checks idempotency marker `[AI-DESK:<thread_id>]` before writing.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

import tools

_EQUITY_URL_RE = re.compile(r"/equity/(\d+)/([^/]+)/([^/?#]+)", re.I)


def derive_diary_url(equity_url: str) -> tuple[str, str]:
    """Derive live-verified Trendlyne My Notes modal URL from an equity URL."""
    m = _EQUITY_URL_RE.search(equity_url or "")
    if not m:
        raise ValueError(f"Not a valid Trendlyne equity URL: {equity_url!r}")
    stock_id, ticker, slug = m.group(1), m.group(2).upper(), m.group(3)
    return ticker, f"https://trendlyne.com/member/diary/modal/{stock_id}/{ticker}/{slug}/"


def format_stock_note(
    thread_id: str,
    ticker: str,
    evaluation: dict[str, Any],
    *,
    valid_time: str | None = None,
) -> dict[str, str]:
    """Format a concise, idempotent Trendlyne Stock Note stamped with `[AI-DESK:<thread_id>]`."""
    tk = str(ticker or "").strip().upper()
    tid = re.sub(r"[^A-Za-z0-9_-]", "", str(thread_id or "manual"))[:40]
    vt = (valid_time or datetime.now().strftime("%Y-%m-%d"))[:10]
    marker = f"[AI-DESK:{tid}]"

    action = str(evaluation.get("recommended_action") or evaluation.get("action") or "REVIEW")
    score = evaluation.get("conviction_score")
    score_txt = f"{score}/10" if score is not None else "n/a"
    verdict = re.sub(r"\s+", " ", str(evaluation.get("one_line_verdict") or evaluation.get("thesis") or "")).strip()[:160]
    risk = re.sub(r"\s+", " ", str(evaluation.get("biggest_risk") or "")).strip()[:140]
    trigger = re.sub(r"\s+", " ", str(evaluation.get("revisit_trigger") or "")).strip()[:120]
    stop = evaluation.get("invalidation_price")
    entry = str(evaluation.get("entry_zone") or "").strip()[:80]
    size = str(evaluation.get("size_tier") or "NONE")

    title = f"{tk} {action} ({score_txt}) — {vt} {marker}"[:120]
    lines = [
        f"{marker} | Date: {vt} | Action: {action} | Score: {score_txt} | Size: {size}",
        f"Thesis: {verdict or 'See dashboard report.'}",
    ]
    plan_bits = []
    if entry:
        plan_bits.append(f"Entry: {entry}")
    if stop is not None:
        plan_bits.append(f"Stop: Rs {stop}")
    if trigger:
        plan_bits.append(f"Trigger: {trigger}")
    if plan_bits:
        lines.append("Plan: " + " | ".join(plan_bits))
    if risk:
        lines.append(f"Risk/Tripwire: {risk}")
    body = "\n".join(lines)[:900]
    return {"marker": marker, "title": title, "body": body}


def push_stock_note(
    equity_url: str,
    thread_id: str,
    evaluation: dict[str, Any],
    *,
    confirm: bool = False,
    valid_time: str | None = None,
    timeout_ms: int = 22000,
) -> dict[str, Any]:
    """Preview (default) or HITL-gated write of a concise thesis note to Trendlyne."""
    ticker, diary_url = derive_diary_url(equity_url)
    note = format_stock_note(thread_id, ticker, evaluation, valid_time=valid_time)
    if not confirm:
        return {
            "status": "dry_run_preview",
            "ticker": ticker,
            "url": diary_url,
            "marker": note["marker"],
            "title": note["title"],
            "body": note["body"],
            "note": "Dry-run preview only. Pass confirm=True after explicit human y approval to write.",
        }

    try:
        with tools.open_trendlyne_page() as page:
            resp = page.goto(diary_url, wait_until="domcontentloaded", timeout=timeout_ms)
            tools._check_auth_or_challenge(page)
            tools._polite_pause(1.0, 1.6)
            status_code = resp.status if resp is not None else 200
            if status_code >= 400:
                return {"status": "error", "ticker": ticker, "url": page.url, "note": f"HTTP {status_code}"}
            existing_text = page.inner_text("body") or ""
            if note["marker"] in existing_text:
                return {
                    "status": "already_present",
                    "ticker": ticker,
                    "url": page.url,
                    "marker": note["marker"],
                    "note": "Skipped idempotently (marker already exists on Trendlyne Notes).",
                }
            form = page.locator('form[action*="/member/diary-notes/note/"]').first
            if form.count() == 0:
                return {"status": "error", "ticker": ticker, "url": page.url, "note": "Notes form not found on modal."}
            title_inp = form.locator('input[name="field_title"]').first
            body_inp = form.locator('textarea#id_add_notes, textarea[name="add_notes"]').first
            save_btn = form.locator('button[type="submit"]').first
            if title_inp.count() > 0:
                title_inp.fill(note["title"])
            body_inp.fill(note["body"])
            save_btn.click(timeout=8000)
            tools._polite_pause(1.0, 1.5)
            return {
                "status": "saved",
                "ticker": ticker,
                "url": page.url,
                "marker": note["marker"],
                "title": note["title"],
            }
    except Exception as exc:
        msg = str(exc)
        st = "auth_required" if "auth" in msg.lower() or "login" in msg.lower() else "error"
        return {"status": st, "ticker": ticker, "url": diary_url, "marker": note["marker"], "note": msg[:220]}
