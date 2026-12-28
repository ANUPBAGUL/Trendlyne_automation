"""Zero-token Event-First Fresh Catalyst Scanner (read-only).

Inverts the normal top-down screener flow:
1. Reads cached Trendlyne `market_insights` + `rapid_results` (2-4h TTL).
2. Resolves tickers to exact Upstox `NSE_EQ|<ISIN>` keys (public 7d map, 0 Trendlyne pages).
3. Computes Upstox V3 daily technicals + deterministic `compute_news_reaction_flag(...)`.
4. Separates FRESH_CATALYST_SETUP from ALREADY_PRICED_IN, SELL_THE_NEWS_RISK, and UNPRICED_BAD_NEWS.

Never mutates Trendlyne watchlists, never calls LLMs, and never bypasses logins/paywalls.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import config
from tl_tools.approved import market_events, upstox_data
from tl_tools.core.cache import TTLCache
from tl_tools.core.net import prefer_ipv4_if_enabled
from tl_tools.core.rules import compute_news_reaction_flag

BUCKETS = (
    "FRESH_CATALYST_SETUP",
    "ALREADY_PRICED_IN",
    "SELL_THE_NEWS_RISK",
    "UNPRICED_BAD_NEWS",
    "NEUTRAL_REACTION",
    "REACTION_UNVERIFIED",
)


def collect_event_candidates(
    events_bundle: dict[str, Any],
    *,
    max_stocks: int = 25,
) -> list[dict[str, Any]]:
    """Deduplicate actionable event tickers across market_insights and rapid_results."""
    by_ticker: dict[str, dict[str, Any]] = {}

    def _add(ticker: str, company: str, polarity: str, tag: str, detail: str, source: str) -> None:
        t = (ticker or "").strip().upper()
        if not t or t.isdigit():
            return
        cur = by_ticker.get(t)
        if cur is None:
            by_ticker[t] = {
                "ticker": t,
                "company": company or t,
                "polarity": polarity,
                "tags": [f"{source}:{tag}"],
                "details": [detail[:140]] if detail else [],
            }
            return
        cur["tags"].append(f"{source}:{tag}")
        if detail:
            cur["details"].append(detail[:140])
        if cur["polarity"] != polarity:
            if cur["polarity"] == "neutral":
                cur["polarity"] = polarity
            elif polarity != "neutral":
                cur["polarity"] = "mixed"

    for item in (events_bundle.get("market_insights") or {}).get("items") or []:
        pol = str(item.get("polarity") or "neutral")
        if pol not in ("positive", "negative"):
            continue
        _add(
            str(item.get("ticker") or ""),
            str(item.get("company") or ""),
            pol,
            str(item.get("tag") or "Insight"),
            str(item.get("insight") or ""),
            "insight",
        )

    for item in (events_bundle.get("rapid_results") or {}).get("items") or []:
        verdict = str(item.get("verdict") or "")
        if verdict == "STRONG_BEAT":
            pol = "positive"
        elif verdict == "WEAK_RESULT":
            pol = "negative"
        else:
            continue
        rev = item.get("rev_yoy_pct")
        pat = item.get("pat_yoy_pct")
        detail = f"Rev YoY {rev:+.1f}%, PAT YoY {pat:+.1f}%" if (rev is not None and pat is not None) else verdict
        _add(
            str(item.get("ticker") or ""),
            str(item.get("company") or ""),
            pol,
            verdict,
            detail,
            "result",
        )

    # Prioritize positive catalysts first, then negative alerts
    ordered = sorted(
        by_ticker.values(),
        key=lambda x: (0 if x["polarity"] == "positive" else (1 if x["polarity"] == "negative" else 2), x["ticker"]),
    )
    return ordered[:max_stocks]


def evaluate_event_candidates(
    candidates: list[dict[str, Any]],
    *,
    instrument_map: dict[str, str],
    tech_fetcher: Callable[[str], dict[str, Any] | None],
) -> dict[str, Any]:
    """Classify each event candidate by price reaction using deterministic rules."""
    grouped: dict[str, list[dict[str, Any]]] = {b: [] for b in BUCKETS}
    evaluated: list[dict[str, Any]] = []

    for cand in candidates:
        t = cand["ticker"]
        key = instrument_map.get(t)
        tech = tech_fetcher(key) if key else None
        reaction = compute_news_reaction_flag(
            tech,
            catalyst_polarity=cand["polarity"],
            filings_risk=(cand["polarity"] == "negative"),
        )
        code = reaction["code"] if reaction["code"] in grouped else "NEUTRAL_REACTION"
        row = {
            **cand,
            "instrument_key": key or "",
            "reaction_code": code,
            "reaction_detail": reaction.get("detail", ""),
            "ret_1w_pct": (tech or {}).get("ret_1w_pct"),
            "ret_1m_pct": (tech or {}).get("ret_1m_pct"),
            "pct_vs_dma50": (tech or {}).get("pct_vs_dma50"),
            "pct_vs_dma200": (tech or {}).get("pct_vs_dma200"),
            "rsi_14": (tech or {}).get("rsi_14"),
            "vol_ratio_20d": (tech or {}).get("vol_ratio_20d"),
            "rs_vs_nifty_1m": (tech or {}).get("rs_vs_nifty_1m"),
        }
        grouped[code].append(row)
        evaluated.append(row)

    return {
        "as_of": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "total_candidates": len(evaluated),
        "counts": {b: len(grouped[b]) for b in BUCKETS},
        "grouped": grouped,
        "rows": evaluated,
    }


def format_event_radar_markdown(report: dict[str, Any]) -> str:
    """Render an honest zero-token Event-First Fresh Catalyst Radar report."""
    counts = report.get("counts") or {}
    lines = [
        "# Event-First Catalyst Radar (Zero-Token, Read-Only)",
        "",
        f"Generated: {report.get('as_of', '')}",
        f"**Candidates Evaluated**: {report.get('total_candidates', 0)}",
        (
            f"**Fresh Setups**: {counts.get('FRESH_CATALYST_SETUP', 0)} | "
            f"**Already Priced In**: {counts.get('ALREADY_PRICED_IN', 0)} | "
            f"**Sell-the-News**: {counts.get('SELL_THE_NEWS_RISK', 0)} | "
            f"**Unpriced Bad News**: {counts.get('UNPRICED_BAD_NEWS', 0)} | "
            f"**Neutral**: {counts.get('NEUTRAL_REACTION', 0)} | "
            f"**Unverified**: {counts.get('REACTION_UNVERIFIED', 0)}"
        ),
        "",
        "> **Note**: Pre-filter only — not buy advice. Run full fundamental + Critic checks before watchlisting.",
        "",
    ]

    titles = (
        ("FRESH_CATALYST_SETUP", "Fresh Catalyst Setups (Worth Deep Research)"),
        ("ALREADY_PRICED_IN", "Already Priced In (Do Not Chase)"),
        ("SELL_THE_NEWS_RISK", "Sell-the-News Risk (Distribution on Good News)"),
        ("UNPRICED_BAD_NEWS", "Unpriced Bad News (Price Still Above 50 DMA)"),
        ("NEUTRAL_REACTION", "Neutral / Contained Reaction"),
        ("REACTION_UNVERIFIED", "Reaction Unverified (No Upstox Key / Data)"),
    )
    for bucket, heading in titles:
        rows = (report.get("grouped") or {}).get(bucket) or []
        if not rows:
            continue
        lines.append(f"## {heading} ({len(rows)})")
        lines.append("")
        lines.append("| Ticker | Event | 1W% | vs 50D% | RSI | Vol20d | RS1M | Note |")
        lines.append("| --- | --- | :---: | :---: | :---: | :---: | :---: | --- |")
        for r in rows:
            def _fmt(v: Any, suffix: str = "") -> str:
                return f"{v:+.1f}{suffix}" if isinstance(v, (int, float)) and suffix == "%" else (
                    f"{v:.1f}{suffix}" if isinstance(v, (int, float)) else "-"
                )
            ev = ", ".join(r.get("tags") or [])[:40]
            note = str(r.get("reaction_detail") or (r.get("details") or [""])[0]).replace("|", "/")
            lines.append(
                f"| **{r['ticker']}** ({r.get('company', '')[:22]}) | `{ev}` | "
                f"{_fmt(r.get('ret_1w_pct'), '%')} | {_fmt(r.get('pct_vs_dma50'), '%')} | "
                f"{_fmt(r.get('rsi_14'))} | {_fmt(r.get('vol_ratio_20d'), 'x')} | "
                f"{_fmt(r.get('rs_vs_nifty_1m'), '%')} | {note} |"
            )
        lines.append("")
    return "\n".join(lines)


def run_event_radar(*, max_stocks: int = 25, save_report: bool = True) -> tuple[dict[str, Any], Path | None]:
    """Run live read-only event-first catalyst scan using cached feeds & Upstox V3."""
    cache = TTLCache()
    events_bundle = {
        "market_insights": market_events.fetch_market_insights(cache=cache),
        "rapid_results": market_events.fetch_rapid_results(cache=cache),
    }
    candidates = collect_event_candidates(events_bundle, max_stocks=max_stocks)
    instrument_map = upstox_data.load_nse_instrument_map()

    if not upstox_data.get_upstox_token():
        report = evaluate_event_candidates(candidates, instrument_map=instrument_map, tech_fetcher=lambda _k: None)
    else:
        nifty_candles, n_status = upstox_data.fetch_daily_candles(upstox_data.NIFTY50_KEY, days=365, cache=cache)
        bench = nifty_candles if n_status in ("ok", "cache_hit") else None

        def _fetch_tech(inst_key: str) -> dict[str, Any] | None:
            sc, st = upstox_data.fetch_daily_candles(inst_key, days=365, cache=cache)
            if st in ("ok", "cache_hit") and sc:
                return upstox_data.compute_technicals_from_candles(sc, bench)
            return None

        report = evaluate_event_candidates(candidates, instrument_map=instrument_map, tech_fetcher=_fetch_tech)

    out_path: Path | None = None
    if save_report:
        md = format_event_radar_markdown(report)
        config.EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
        out_path = config.EXPORTS_DIR / f"event_radar_{datetime.now().strftime('%Y%m%d_%H%M%S')}.md"
        out_path.write_text(md, encoding="utf-8")
    return report, out_path


def main() -> None:
    prefer_ipv4_if_enabled()
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    parser = argparse.ArgumentParser(description="Zero-token Event-First Fresh Catalyst Radar (read-only)")
    parser.add_argument("--max-stocks", type=int, default=25, help="Max deduplicated event tickers to inspect")
    parser.add_argument("--no-save", action="store_true", help="Print summary without saving Markdown report")
    args = parser.parse_args()

    report, path = run_event_radar(max_stocks=args.max_stocks, save_report=not args.no_save)
    print(format_event_radar_markdown(report))
    if path is not None:
        print(f"\n[event_radar] Saved report: {path}")


if __name__ == "__main__":
    main()
