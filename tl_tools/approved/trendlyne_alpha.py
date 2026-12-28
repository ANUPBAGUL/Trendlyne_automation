"""Live-verified read-only Trendlyne platform alpha feeds (0 LLM tokens, TTL cached).

Verified open & un-paywalled inside logged-in Chrome CDP session (2026-12-28):
  - participants_oi   : /futures-options/reports/participants-wise-oi/ (6h TTL)
  - industry_results  : /dashboard/results/industry/                   (24h TTL)
  - broker_actions    : /research-reports/recent-upgrades/ &           (6h TTL)
                        /research-reports/recent-downgrades/

Strictly read-only, single temp CDP tab, polite pause, AuthRequiredError fail-fast,
zero paywall/CAPTCHA bypass.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

import tools
from tl_tools.core.cache import TTLCache

PARTICIPANTS_OI_URL = "https://trendlyne.com/futures-options/reports/participants-wise-oi/"
INDUSTRY_RESULTS_URL = "https://trendlyne.com/dashboard/results/industry/"
BROKER_UPGRADES_URL = "https://trendlyne.com/research-reports/recent-upgrades/"
BROKER_DOWNGRADES_URL = "https://trendlyne.com/research-reports/recent-downgrades/"

KEY_PARTICIPANTS_OI = "trendlyne_alpha:participants_oi"
KEY_INDUSTRY_RESULTS = "trendlyne_alpha:industry_results"
KEY_BROKER_ACTIONS = "trendlyne_alpha:broker_actions"

TTL_PARTICIPANTS_OI_SEC = 6 * 3600
TTL_INDUSTRY_RESULTS_SEC = 24 * 3600
TTL_BROKER_ACTIONS_SEC = 6 * 3600


def _to_float(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    s = str(raw).replace(",", "").replace("%", "").strip()
    if not s or s in ("-", "--", "N/A", "NA", "null"):
        return None
    m = re.search(r"[+-]?\d+(?:\.\d+)?", s)
    if not m:
        return None
    try:
        return float(m.group(0))
    except ValueError:
        return None


def _is_paywalled(body_text: str) -> bool:
    return bool(re.search(r"subscribe to view|upgrade to pro|unlock this feature|please login to continue", body_text or "", re.I))


def parse_participants_oi_rows(table_rows: list[list[str]]) -> dict[str, Any]:
    """Parse FII/DII/Pro/Retail open interest table (verified live 2026-12-28).

    Columns:
      [CLIENT TYPE, RETAIL, CHG, CHG%, DII, CHG, CHG%, FII, CHG, CHG%, PRO, CHG, CHG%, TOTAL, CHG, CHG%]
    """
    parsed: dict[str, dict[str, Any]] = {}
    for row in table_rows or []:
        if len(row) < 13:
            continue
        label = str(row[0] or "").strip()
        if not label or label.upper() == "CLIENT TYPE":
            continue
        low = label.lower()
        key = ""
        if "net future index" in low:
            key = "net_future_index"
        elif "future index long" in low:
            key = "future_index_long"
        elif "future index short" in low:
            key = "future_index_short"
        elif "future stock long" in low:
            key = "future_stock_long"
        elif "future stock short" in low:
            key = "future_stock_short"
        elif "net future stock" in low:
            key = "net_future_stock"
        if not key:
            continue
        parsed[key] = {
            "retail": _to_float(row[1]),
            "retail_chg": _to_float(row[2]),
            "retail_chg_pct": _to_float(row[3]),
            "dii": _to_float(row[4]),
            "dii_chg": _to_float(row[5]),
            "dii_chg_pct": _to_float(row[6]),
            "fii": _to_float(row[7]),
            "fii_chg": _to_float(row[8]),
            "fii_chg_pct": _to_float(row[9]),
            "pro": _to_float(row[10]),
            "pro_chg": _to_float(row[11]),
            "pro_chg_pct": _to_float(row[12]),
        }

    net = parsed.get("net_future_index")
    if not net:
        return {"source": "participants_oi", "status": "empty", "rows": {}, "tag": "UNKNOWN", "summary": "No participants OI data"}

    fii = net.get("fii")
    fii_chg = net.get("fii_chg")
    pro = net.get("pro")
    ret = net.get("retail")
    tag = "MIXED"
    if fii is not None and ret is not None:
        if fii < -50000 and ret > 50000:
            if fii_chg is not None and fii_chg > 10000:
                tag = "SHORT_COVERING_SETUP"
            else:
                tag = "SMART_MONEY_SHORT_CAUTION"
        elif fii > 25000 and (pro is None or pro >= -10000):
            tag = "RISK_ON_POSITIONED"
        elif fii < -25000 and fii_chg is not None and fii_chg > 10000:
            tag = "SHORT_COVERING_SETUP"

    bits: list[str] = []
    if fii is not None:
        bits.append(f"FII NetIdx {fii:,.0f}" + (f" ({net['fii_chg_pct']:+.1f}%)" if net.get("fii_chg_pct") is not None else ""))
    if pro is not None:
        bits.append(f"Pro {pro:,.0f}")
    if ret is not None:
        bits.append(f"Retail {ret:,.0f}" + (f" ({net['retail_chg_pct']:+.1f}%)" if net.get("retail_chg_pct") is not None else ""))
    bits.append(f"-> {tag}")

    return {
        "source": "participants_oi",
        "status": "ok",
        "tag": tag,
        "net_future_index": net,
        "rows": parsed,
        "summary": " | ".join(bits),
        "captured_at": datetime.now().isoformat(timespec="seconds"),
    }


def parse_industry_results_rows(table_rows: list[list[str]], *, min_companies: int = 10) -> dict[str, Any]:
    """Parse Trendlyne industry quarterly results dashboard (verified live 2026-12-28).

    Columns: [INDUSTRY, POS•NEG•PND, Rev YoY%, PAT YoY%, OperProfit YoY%, EBIT YoY%, OPM YoY%]
    """
    items: list[dict[str, Any]] = []
    for row in table_rows or []:
        if len(row) < 4:
            continue
        ind = str(row[0] or "").strip()
        if not ind or ind.upper() == "INDUSTRY":
            continue
        cnt_blob = str(row[1] or "")
        nums = re.findall(r"\d+", cnt_blob)
        pos = int(nums[0]) if len(nums) >= 1 else 0
        neg = int(nums[1]) if len(nums) >= 2 else 0
        total_dec = pos + neg
        beat_pct = round(100.0 * pos / total_dec, 1) if total_dec > 0 else None
        rev_yoy = _to_float(row[2])
        pat_yoy = _to_float(row[3])
        opm_yoy = _to_float(row[6]) if len(row) > 6 else None
        if total_dec < min_companies:
            continue
        # Composite score rewards high beat ratio + positive PAT & Rev growth
        pat_cap = max(-50.0, min(100.0, pat_yoy if pat_yoy is not None else 0.0))
        rev_cap = max(-30.0, min(60.0, rev_yoy if rev_yoy is not None else 0.0))
        score = round(((beat_pct or 50.0) * 0.5) + (pat_cap * 0.35) + (rev_cap * 0.15), 1)
        items.append({
            "industry": ind,
            "pos": pos,
            "neg": neg,
            "beat_pct": beat_pct,
            "rev_yoy_pct": rev_yoy,
            "pat_yoy_pct": pat_yoy,
            "opm_yoy_pct": opm_yoy,
            "score": score,
        })

    if not items:
        return {"source": "industry_results", "status": "empty", "top": [], "weak": [], "all": [], "summary": "No industry results data"}

    items.sort(key=lambda x: x["score"], reverse=True)
    top5 = items[:5]
    weak3 = list(reversed(items[-3:])) if len(items) >= 4 else []
    top_s = ", ".join(
        f"{x['industry']} ({x['pos']}/{x['neg']}, PAT {x['pat_yoy_pct']:+.1f}%)" if x.get("pat_yoy_pct") is not None else f"{x['industry']} ({x['pos']}/{x['neg']})"
        for x in top5[:3]
    )
    weak_s = ", ".join(
        f"{x['industry']} ({x['pos']}/{x['neg']}, PAT {x['pat_yoy_pct']:+.1f}%)" if x.get("pat_yoy_pct") is not None else f"{x['industry']} ({x['pos']}/{x['neg']})"
        for x in weak3[:3]
    )
    return {
        "source": "industry_results",
        "status": "ok",
        "count": len(items),
        "top": top5,
        "weak": weak3,
        "all": items[:40],
        "summary": f"Accelerating [{top_s}]" + (f" | Weak [{weak_s}]" if weak_s else ""),
        "captured_at": datetime.now().isoformat(timespec="seconds"),
    }


def parse_broker_actions_rows(table_rows: list[list[str]], *, kind: str = "upgrade", max_items: int = 20) -> list[dict[str, Any]]:
    """Parse broker research reports upgrades/downgrades table (verified live 2026-12-28).

    Columns: [Summary, DATE, STOCK, AUTHOR, LTP, TARGET, PRICE AT RECO, UPSIDE(%), TYPE, REPORT]
    """
    out: list[dict[str, Any]] = []
    for row in table_rows or []:
        if len(row) < 9:
            continue
        dt = str(row[1] or "").strip()
        stock = str(row[2] or "").strip()
        broker = str(row[3] or "").strip()
        if not stock or stock.upper() == "STOCK" or dt.upper() == "DATE":
            continue
        out.append({
            "kind": kind,
            "date": dt,
            "stock": stock,
            "broker": broker[:45],
            "ltp": _to_float(row[4]),
            "target": _to_float(row[5]),
            "upside_pct": _to_float(row[7]),
            "rating_type": str(row[8] or "").strip()[:30],
        })
        if len(out) >= max_items:
            break
    return out


def match_broker_actions(
    ticker: str,
    stock_name: str | None,
    actions_payload: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Match cached market-wide broker upgrades/downgrades against a stock name/ticker."""
    if not actions_payload or not isinstance(actions_payload, dict):
        return []
    items = list(actions_payload.get("upgrades") or []) + list(actions_payload.get("downgrades") or [])
    if not items:
        return []
    tk_u = str(ticker or "").strip().upper()
    name_clean = re.sub(r"\b(ltd|limited|india|industries|corp|corporation|co|inc)\b", "", str(stock_name or ""), flags=re.I)
    name_clean = re.sub(r"\s+", " ", name_clean).strip().lower()
    hits: list[dict[str, Any]] = []
    for it in items:
        st_l = str(it.get("stock") or "").strip().lower()
        if not st_l:
            continue
        if (tk_u and len(tk_u) >= 3 and tk_u.lower() in st_l) or (name_clean and len(name_clean) >= 4 and (name_clean in st_l or st_l in name_clean)):
            hits.append(it)
    return hits[:4]


def _extract_table_rows(page: Any, max_rows: int = 45) -> list[list[str]]:
    return page.evaluate(
        """(lim) => {
            const tables = Array.from(document.querySelectorAll('table'));
            let best = [];
            for (const t of tables) {
                const rows = Array.from(t.querySelectorAll('tr'))
                    .slice(0, lim)
                    .map(tr => Array.from(tr.querySelectorAll('th,td')).map(c => (c.innerText || '').trim().replace(/\\s+/g, ' ')));
                if (rows.length > best.length) best = rows;
            }
            return best;
        }""",
        max_rows,
    ) or []


def fetch_participants_oi(*, cache: TTLCache | None = None, force_refresh: bool = False) -> dict[str, Any]:
    store = cache if cache is not None else TTLCache()
    if not force_refresh:
        cached = store.get(KEY_PARTICIPANTS_OI)
        if isinstance(cached, dict):
            return {**cached, "cache_hit": True}

    with tools.open_trendlyne_page() as page:
        page.goto(PARTICIPANTS_OI_URL, wait_until="domcontentloaded", timeout=30000)
        tools._polite_pause(1.8, 2.5)
        tools._check_auth_or_challenge(page)
        body = page.inner_text("body") or ""
        if _is_paywalled(body):
            return {"source": "participants_oi", "status": "unavailable", "reason": "paywall_or_login", "cache_hit": False}
        rows = _extract_table_rows(page, max_rows=30)

    data = parse_participants_oi_rows(rows)
    data["cache_hit"] = False
    if data.get("status") == "ok":
        store.set(KEY_PARTICIPANTS_OI, data, ttl_sec=TTL_PARTICIPANTS_OI_SEC)
    return data


def fetch_industry_results(*, cache: TTLCache | None = None, force_refresh: bool = False) -> dict[str, Any]:
    store = cache if cache is not None else TTLCache()
    if not force_refresh:
        cached = store.get(KEY_INDUSTRY_RESULTS)
        if isinstance(cached, dict):
            return {**cached, "cache_hit": True}

    with tools.open_trendlyne_page() as page:
        page.goto(INDUSTRY_RESULTS_URL, wait_until="domcontentloaded", timeout=30000)
        tools._polite_pause(1.8, 2.5)
        tools._check_auth_or_challenge(page)
        body = page.inner_text("body") or ""
        if _is_paywalled(body):
            return {"source": "industry_results", "status": "unavailable", "reason": "paywall_or_login", "cache_hit": False}
        rows = _extract_table_rows(page, max_rows=80)

    data = parse_industry_results_rows(rows)
    data["cache_hit"] = False
    if data.get("status") == "ok":
        store.set(KEY_INDUSTRY_RESULTS, data, ttl_sec=TTL_INDUSTRY_RESULTS_SEC)
    return data


def fetch_broker_actions(*, cache: TTLCache | None = None, force_refresh: bool = False) -> dict[str, Any]:
    store = cache if cache is not None else TTLCache()
    if not force_refresh:
        cached = store.get(KEY_BROKER_ACTIONS)
        if isinstance(cached, dict):
            return {**cached, "cache_hit": True}

    upgrades: list[dict[str, Any]] = []
    downgrades: list[dict[str, Any]] = []
    with tools.open_trendlyne_page() as page:
        for kind, url in (("upgrade", BROKER_UPGRADES_URL), ("downgrade", BROKER_DOWNGRADES_URL)):
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            tools._polite_pause(1.8, 2.5)
            tools._check_auth_or_challenge(page)
            body = page.inner_text("body") or ""
            if _is_paywalled(body):
                continue
            rows = _extract_table_rows(page, max_rows=25)
            parsed = parse_broker_actions_rows(rows, kind=kind, max_items=15)
            if kind == "upgrade":
                upgrades = parsed
            else:
                downgrades = parsed

    status = "ok" if (upgrades or downgrades) else "empty"
    data: dict[str, Any] = {
        "source": "broker_actions",
        "status": status,
        "upgrades": upgrades,
        "downgrades": downgrades,
        "summary": f"{len(upgrades)} upgrade(s), {len(downgrades)} downgrade(s)",
        "captured_at": datetime.now().isoformat(timespec="seconds"),
        "cache_hit": False,
    }
    if status == "ok":
        store.set(KEY_BROKER_ACTIONS, data, ttl_sec=TTL_BROKER_ACTIONS_SEC)
    return data
