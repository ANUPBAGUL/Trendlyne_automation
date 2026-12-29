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
from datetime import date, datetime, timedelta
from typing import Any
from urllib.parse import quote

import tools
from tl_tools.core.cache import TTLCache

PARTICIPANTS_OI_URL = "https://trendlyne.com/futures-options/reports/participants-wise-oi/"
INDUSTRY_RESULTS_URL = "https://trendlyne.com/dashboard/results/industry/"
BROKER_UPGRADES_URL = "https://trendlyne.com/research-reports/recent-upgrades/"
BROKER_DOWNGRADES_URL = "https://trendlyne.com/research-reports/recent-downgrades/"
DISCOVER_BASE_URL = "https://trendlyne.com/discover/"
GROUP_INSIDER_URL = "https://trendlyne.com/equity/group-insider-trading-sast/"
EQUI_SECTOR_BREADTH_URL = "https://trendlyne.com/equity/sector-bullish-bearish-breadth/equi-weighted/"

KEY_PARTICIPANTS_OI = "trendlyne_alpha:participants_oi"
KEY_INDUSTRY_RESULTS = "trendlyne_alpha:industry_results"
KEY_BROKER_ACTIONS = "trendlyne_alpha:broker_actions"
KEY_DISCOVER_ALERTS = "trendlyne_alpha:discover_alerts"
KEY_GROUP_INSIDER = "trendlyne_alpha:group_insider"
KEY_EQUI_SECTOR_BREADTH = "trendlyne_alpha:equi_sector_breadth"

TTL_PARTICIPANTS_OI_SEC = 6 * 3600
TTL_INDUSTRY_RESULTS_SEC = 24 * 3600
TTL_BROKER_ACTIONS_SEC = 6 * 3600
TTL_DISCOVER_ALERTS_SEC = 4 * 3600
TTL_GROUP_INSIDER_SEC = 6 * 3600
TTL_EQUI_SECTOR_BREADTH_SEC = 6 * 3600

_DISCOVER_RISK_QUERY = (
    '"Resignation of Chief Financial Officer" OR "Resignation of Chief Executive Officer" '
    'OR "Resignation of Managing Director" OR "resignation of auditor" OR FDA "warning letter"'
)
_DISCOVER_CATALYST_QUERY = (
    '"order win" OR "bags order" OR "letter of award" OR "capacity expansion" OR "USFDA approval"'
)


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
    """Match cached market-wide broker upgrades/downgrades strictly by exact ticker or company name."""
    if not actions_payload or not isinstance(actions_payload, dict):
        return []
    items = list(actions_payload.get("upgrades") or []) + list(actions_payload.get("downgrades") or [])
    if not items:
        return []
    tk_u = str(ticker or "").strip().upper()

    def _norm_company(raw: Any) -> str:
        s = re.sub(r"[().,]+", " ", str(raw or ""))
        s = re.sub(r"\b(ltd|limited|india|industries|corp|corporation|co|inc)\b", "", s, flags=re.I)
        return re.sub(r"\s+", " ", s).strip().lower()

    name_clean = _norm_company(stock_name)
    hits: list[dict[str, Any]] = []
    for it in items:
        raw_stock = str(it.get("stock") or "").strip()
        if not raw_stock:
            continue
        it_ticker = str(it.get("ticker") or "").strip().upper()
        st_clean = _norm_company(raw_stock)
        ticker_match = bool(
            tk_u
            and (
                (it_ticker and it_ticker == tk_u)
                or raw_stock.upper() == tk_u
                or re.search(rf"\({re.escape(tk_u)}\)", raw_stock, re.I)
            )
        )
        name_match = bool(
            name_clean
            and len(name_clean) >= 4
            and (st_clean == name_clean or (len(st_clean) >= 6 and len(name_clean) >= 6 and st_clean.startswith(name_clean + " ")))
        )
        if ticker_match or name_match:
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
        tools.fetch_page_checked(page, PARTICIPANTS_OI_URL, wait_selector="table", timeout_ms=30000, pause_range=(1.8, 2.5))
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
        tools.fetch_page_checked(page, INDUSTRY_RESULTS_URL, wait_selector="table", timeout_ms=30000, pause_range=(1.8, 2.5))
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
            tools.fetch_page_checked(page, url, wait_selector="table", timeout_ms=30000, pause_range=(1.8, 2.5))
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


def parse_discover_cards(cards: list[str], *, kind: str = "catalyst", max_items: int = 10) -> list[dict[str, str]]:
    """Parse Trendlyne Discover filing cards (filters out search-help boilerplate)."""
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    dt_re = re.compile(r"(?:\d{1,2}:\d{2}\s*[AP]M\s*\|\s*)?(\d{1,2}\s+[A-Za-z]{3}\s+'?\d{2,4})\s+(.+?)\s+(?:Ltd\.|Limited)", re.I)
    for raw in cards or []:
        txt = re.sub(r"\s+", " ", str(raw or "")).strip()
        if len(txt) < 40:
            continue
        if "find exact phrase" in txt.lower() or "credit rating rating" in txt.lower() or "searches " in txt.lower()[:120]:
            continue
        m = dt_re.search(txt)
        if not m:
            continue
        dt_s = m.group(1).strip()
        stock_s = re.sub(r"\s+", " ", m.group(2)).strip()[:50]
        # Avoid help text or duplicate company/date entries
        sig = f"{stock_s.lower()}|{dt_s.lower()}"
        if sig in seen:
            continue
        seen.add(sig)
        out.append({
            "kind": kind,
            "date": dt_s,
            "stock": stock_s,
            "headline": txt[:180],
        })
        if len(out) >= max_items:
            break
    return out


def match_discover_alerts(
    ticker: str,
    stock_name: str | None,
    payload: dict[str, Any] | None,
) -> list[dict[str, str]]:
    """Match cached Discover risk/catalyst filings strictly by ticker or normalized company name."""
    if not payload or not isinstance(payload, dict):
        return []
    items = list(payload.get("risks") or []) + list(payload.get("catalysts") or [])
    if not items:
        return []
    tk_u = str(ticker or "").strip().upper()

    def _norm(raw: Any) -> str:
        s = re.sub(r"[^a-z0-9]+", " ", str(raw or "").lower())
        s = re.sub(r"\b(ltd|limited|india|industries|industry|corp|corporation|co|company|inc|plc)\b", " ", s)
        return re.sub(r"\s+", " ", s).strip()

    name_clean = _norm(stock_name)
    hits: list[dict[str, str]] = []
    for it in items:
        raw_stock = str(it.get("stock") or "").strip()
        if not raw_stock:
            continue
        st_clean = _norm(raw_stock)
        ticker_match = bool(
            tk_u
            and (
                raw_stock.upper() == tk_u
                or re.search(rf"\({re.escape(tk_u)}\)", raw_stock, re.I)
            )
        )
        name_match = bool(
            name_clean
            and len(name_clean) >= 4
            and st_clean
            and (
                st_clean == name_clean
                or (len(raw_stock) >= 45 and len(st_clean) >= 6 and name_clean.startswith(st_clean))
            )
        )
        if ticker_match or name_match:
            hits.append(it)
    return hits[:3]


MATERIAL_INSIDER_MIN_CR = 1.0


def parse_group_insider_rows(
    table_rows: list[list[str]],
    *,
    max_items: int = 20,
    material_min_cr: float = MATERIAL_INSIDER_MIN_CR,
) -> dict[str, Any]:
    """Parse market-wide Insider Trading & SAST table (verified live 2026-12-28).

    Columns (14): [STOCK, CLIENT, CATEGORY, ACTION, REPORTED, QTY, POST_HOLD, TRADED%, AVG_PX, VALUE, PERIOD, REG, SEC_TYPE, MODE]
    Deduplicates repeated (stock, client, action, rounded_value) disclosures and filters
    explicitly tiny trades (< material_min_cr Cr, e.g. Rs 0.01 Cr noise) from the material
    lists while preserving disclosures with unknown numeric value.
    """
    prom_buys: list[dict[str, Any]] = []
    prom_sells: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str, str, float | None]] = set()
    total_rows = 0
    deduped_count = 0
    immaterial_filtered = 0
    all_prom_buys = 0
    all_prom_sells = 0
    for row in table_rows or []:
        if len(row) < 10:
            continue
        stock = str(row[0] or "").strip()
        stock = re.sub(
            r"\s+(?:52\s+WEEK\s+(?:LOW|HIGH)|10-?YEAR\s+(?:LOW|HIGH)|ALL\s+TIME\s+(?:LOW|HIGH)|RESULTS|NEW|HOT)$",
            "",
            stock,
            flags=re.I,
        ).strip()
        if not stock or stock.upper() == "STOCK":
            continue
        total_rows += 1
        client = str(row[1] or "").strip()[:40]
        category = str(row[2] or "").strip()
        action = str(row[3] or "").strip()
        reported = str(row[4] or "").strip()
        traded_pct = str(row[7] or "").strip() if len(row) > 7 else ""
        avg_px = _to_float(row[8]) if len(row) > 8 else None
        val_num = _to_float(row[9]) if len(row) > 9 else None
        mode = str(row[13] or "").strip() if len(row) > 13 else ""

        value_cr = round(val_num / 1e7, 2) if val_num is not None and val_num >= 1e5 else None
        raw_value_cr = (val_num / 1e7) if val_num is not None else None
        dedupe_key = (
            stock.upper()[:45],
            client.upper(),
            action.lower()[:20],
            round(raw_value_cr, 2) if raw_value_cr is not None else None,
        )
        if dedupe_key in seen_keys:
            deduped_count += 1
            continue
        seen_keys.add(dedupe_key)

        is_prom = "promoter" in category.lower()
        is_mkt = "market" in mode.lower()
        is_buy = any(w in action.lower() for w in ("acquis", "buy", "purchase"))
        is_sell = any(w in action.lower() for w in ("dispos", "sell", "sale"))
        entry = {
            "stock": stock[:45],
            "client": client,
            "category": category[:24],
            "action": action[:20],
            "reported": reported,
            "traded_pct": traded_pct,
            "avg_px": avg_px,
            "value_cr": value_cr,
            "mode": mode[:24],
        }
        is_immaterial = (raw_value_cr is not None) and (raw_value_cr < max(0.0, float(material_min_cr)))
        if is_prom and is_mkt and is_buy:
            all_prom_buys += 1
            if is_immaterial:
                immaterial_filtered += 1
            elif len(prom_buys) < max_items:
                prom_buys.append(entry)
        elif is_prom and is_sell:
            all_prom_sells += 1
            if is_immaterial:
                immaterial_filtered += 1
            elif len(prom_sells) < max_items:
                prom_sells.append(entry)

    if total_rows == 0:
        return {
            "source": "group_insider",
            "status": "empty",
            "promoter_market_buys": [],
            "promoter_disposals": [],
            "total_rows": 0,
            "deduped_count": 0,
            "immaterial_filtered": 0,
            "material_min_cr": float(material_min_cr),
            "summary": "No market-wide insider disclosures",
        }

    top_b = ", ".join(f"{x['stock']}" + (f" (₹{x['value_cr']}Cr)" if x.get("value_cr") else "") for x in prom_buys[:4])
    top_s = ", ".join(f"{x['stock']}" + (f" (₹{x['value_cr']}Cr)" if x.get("value_cr") else "") for x in prom_sells[:3])
    bits = [f"{total_rows} disclosures"]
    if prom_buys:
        bits.append(f"Promoter Mkt Buys [{top_b}]")
    if prom_sells:
        bits.append(f"Promoter Disposals [{top_s}]")
    if immaterial_filtered:
        bits.append(f"filtered<{material_min_cr:g}Cr:{immaterial_filtered}")
    return {
        "source": "group_insider",
        "status": "ok",
        "total_rows": total_rows,
        "deduped_count": deduped_count,
        "immaterial_filtered": immaterial_filtered,
        "material_min_cr": float(material_min_cr),
        "all_promoter_buys_count": all_prom_buys,
        "all_promoter_disposals_count": all_prom_sells,
        "promoter_market_buys": prom_buys,
        "promoter_disposals": prom_sells,
        "summary": " | ".join(bits),
        "captured_at": datetime.now().isoformat(timespec="seconds"),
    }


def parse_equi_sector_breadth_rows(table_rows: list[list[str]]) -> dict[str, Any]:
    """Parse Equal-Weighted Sector Rotation Breadth (verified live 2026-12-28).

    Columns (12): [NAME, NO_OF_STOCKS, MCAP, MOM_SCORE, RSI>50, MFI>50, >SMA20, >SMA50, >SMA200, SMA50>200, DAY_GAIN%, WK_GAIN%]
    """
    items: list[dict[str, Any]] = []
    for row in table_rows or []:
        if len(row) < 10:
            continue
        name = re.sub(r"^\d+\s+", "", str(row[0] or "").strip())
        if not name or name.upper() == "NAME":
            continue
        n_stk = _to_float(row[1])
        mom = _to_float(row[3])
        rsi50 = _to_float(row[4])
        gt50 = _to_float(row[7])
        gt200 = _to_float(row[8])
        wk_g = _to_float(row[11]) if len(row) > 11 else None
        if gt50 is None and gt200 is None:
            continue
        score = round(((gt50 or 0.0) * 0.4) + ((gt200 or 0.0) * 0.35) + ((mom or 0.0) * 0.25), 1)
        items.append({
            "sector": name[:40],
            "stocks": int(n_stk) if n_stk is not None else None,
            "momentum": mom,
            "rsi_gt_50_pct": rsi50,
            "gt_sma50_pct": gt50,
            "gt_sma200_pct": gt200,
            "wk_gainers_pct": wk_g,
            "score": score,
        })

    if not items:
        return {"source": "equi_sector_breadth", "status": "empty", "sectors": [], "summary": "No equal-weighted breadth data"}

    items.sort(key=lambda x: x["score"], reverse=True)
    avg50 = round(sum(x["gt_sma50_pct"] for x in items if x.get("gt_sma50_pct") is not None) / max(1, sum(1 for x in items if x.get("gt_sma50_pct") is not None)), 1)
    avg200 = round(sum(x["gt_sma200_pct"] for x in items if x.get("gt_sma200_pct") is not None) / max(1, sum(1 for x in items if x.get("gt_sma200_pct") is not None)), 1)
    top3 = items[:3]
    bot3 = list(reversed(items[-3:])) if len(items) >= 4 else []
    top_s = ", ".join(f"{x['sector']} ({x['gt_sma50_pct']:.0f}%>50D)" for x in top3 if x.get("gt_sma50_pct") is not None)
    bot_s = ", ".join(f"{x['sector']} ({x['gt_sma50_pct']:.0f}%>50D)" for x in bot3 if x.get("gt_sma50_pct") is not None)
    return {
        "source": "equi_sector_breadth",
        "status": "ok",
        "market_avg_gt_sma50_pct": avg50,
        "market_avg_gt_sma200_pct": avg200,
        "top": top3,
        "weak": bot3,
        "sectors": items[:25],
        "summary": f"Market Avg: {avg50:.1f}%>50D, {avg200:.1f}%>200D | Top [{top_s}] | Weak [{bot_s}]",
        "captured_at": datetime.now().isoformat(timespec="seconds"),
    }


def fetch_discover_alerts(*, cache: TTLCache | None = None, force_refresh: bool = False, lookback_days: int = 3) -> dict[str, Any]:
    store = cache if cache is not None else TTLCache()
    if not force_refresh:
        cached = store.get(KEY_DISCOVER_ALERTS)
        if isinstance(cached, dict):
            return {**cached, "cache_hit": True}

    end_d = date.today().isoformat()
    start_d = (date.today() - timedelta(days=lookback_days)).isoformat()
    risks: list[dict[str, str]] = []
    catalysts: list[dict[str, str]] = []
    with tools.open_trendlyne_page() as page:
        for kind, query in (("risk", _DISCOVER_RISK_QUERY), ("catalyst", _DISCOVER_CATALYST_QUERY)):
            url = f"{DISCOVER_BASE_URL}?start_date={start_d}&end_date={end_d}&search_phrase={quote(query)}&post_category=all"
            tools.fetch_page_checked(page, url, timeout_ms=30000, pause_range=(2.0, 2.8))
            body = page.inner_text("body") or ""
            if _is_paywalled(body):
                continue
            cards = page.evaluate("""() => {
                return Array.from(document.querySelectorAll('article, .post, .card, [class*="feed"], [class*="result"]'))
                    .map(el => (el.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 220))
                    .filter(s => s.length > 40)
                    .slice(0, 30);
            }""") or []
            parsed = parse_discover_cards(cards, kind=kind, max_items=10)
            if kind == "risk":
                risks = parsed
            else:
                catalysts = parsed

    status = "ok" if (risks or catalysts) else "empty"
    data: dict[str, Any] = {
        "source": "discover_alerts",
        "status": status,
        "risks": risks,
        "catalysts": catalysts,
        "summary": f"{len(risks)} risk alert(s), {len(catalysts)} fresh catalyst(s)",
        "captured_at": datetime.now().isoformat(timespec="seconds"),
        "cache_hit": False,
    }
    if status == "ok":
        store.set(KEY_DISCOVER_ALERTS, data, ttl_sec=TTL_DISCOVER_ALERTS_SEC)
    return data


def fetch_group_insider(*, cache: TTLCache | None = None, force_refresh: bool = False) -> dict[str, Any]:
    store = cache if cache is not None else TTLCache()
    if not force_refresh:
        cached = store.get(KEY_GROUP_INSIDER)
        if isinstance(cached, dict):
            return {**cached, "cache_hit": True}

    with tools.open_trendlyne_page() as page:
        tools.fetch_page_checked(page, GROUP_INSIDER_URL, wait_selector="table", timeout_ms=30000, pause_range=(1.8, 2.5))
        body = page.inner_text("body") or ""
        if _is_paywalled(body):
            return {"source": "group_insider", "status": "unavailable", "reason": "paywall_or_login", "cache_hit": False}
        rows = _extract_table_rows(page, max_rows=80)

    data = parse_group_insider_rows(rows)
    data["cache_hit"] = False
    if data.get("status") == "ok":
        store.set(KEY_GROUP_INSIDER, data, ttl_sec=TTL_GROUP_INSIDER_SEC)
    return data


def fetch_equi_sector_breadth(*, cache: TTLCache | None = None, force_refresh: bool = False) -> dict[str, Any]:
    store = cache if cache is not None else TTLCache()
    if not force_refresh:
        cached = store.get(KEY_EQUI_SECTOR_BREADTH)
        if isinstance(cached, dict):
            return {**cached, "cache_hit": True}

    with tools.open_trendlyne_page() as page:
        tools.fetch_page_checked(page, EQUI_SECTOR_BREADTH_URL, wait_selector="table", timeout_ms=30000, pause_range=(1.8, 2.5))
        body = page.inner_text("body") or ""
        if _is_paywalled(body):
            return {"source": "equi_sector_breadth", "status": "unavailable", "reason": "paywall_or_login", "cache_hit": False}
        rows = _extract_table_rows(page, max_rows=40)

    data = parse_equi_sector_breadth_rows(rows)
    data["cache_hit"] = False
    if data.get("status") == "ok":
        store.set(KEY_EQUI_SECTOR_BREADTH, data, ttl_sec=TTL_EQUI_SECTOR_BREADTH_SEC)
    return data
