"""Bi-temporal Point-in-Time (PIT) snapshot ledger (data/pit_snapshots.db).

Trendlyne overwrites DVM scores, Consensus targets, SWOT, and shareholding in place.
Storing immutable snapshots with TWO timelines unlocks look-ahead-free replay and
velocity signals (30d/90d DVM slope, Forecaster revision slope, SWOT delta):
  - valid_time     : date/period the fact applies to (e.g. EOD bar date "2026-12-24")
  - knowledge_time : ISO timestamp when our system actually observed it

Append-only with SHA-256 content dedupe so identical re-captures never bloat SQLite.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterator

import config
from tl_tools.core.db import open_db

DEFAULT_PIT_DB = config.DATA_DIR / "pit_snapshots.db"


def _canonical_json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def _content_hash(canonical: str) -> str:
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:20]


def _extract_numeric(obj: dict[str, Any], field: str) -> float | None:
    if field not in obj or obj[field] is None or isinstance(obj[field], bool):
        return None
    try:
        return float(str(obj[field]).replace(",", "").replace("%", "").strip())
    except (TypeError, ValueError):
        return None


def _parse_iso_dt(raw: str | None) -> datetime | None:
    if not raw:
        return None
    s = str(raw).strip().replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        try:
            return datetime.strptime(s[:10], "%Y-%m-%d")
        except ValueError:
            return None


class PITStore:
    """Append-only bi-temporal SQLite ledger for Trendlyne/market snapshots."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else DEFAULT_PIT_DB
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._ensure_schema()

    def _connect(self):
        return open_db(self.db_path)

    def _ensure_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS pit_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ticker TEXT NOT NULL,
                    feature TEXT NOT NULL,
                    valid_time TEXT NOT NULL,
                    knowledge_time TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    UNIQUE(ticker, feature, valid_time, content_hash)
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_pit_lookup ON pit_snapshots(ticker, feature, knowledge_time)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_pit_valid ON pit_snapshots(ticker, feature, valid_time)"
            )
            conn.commit()

    def record_snapshot(
        self,
        ticker: str,
        feature: str,
        payload: dict[str, Any],
        *,
        valid_time: str | None = None,
        knowledge_time: str | None = None,
    ) -> bool:
        """Insert one immutable snapshot. Returns True if newly stored, False if duplicate."""
        tk = str(ticker or "").strip().upper()
        feat = str(feature or "").strip().lower()
        if not tk or not feat or not isinstance(payload, dict) or not payload:
            return False
        kt = knowledge_time or datetime.now().isoformat(timespec="seconds")
        vt = (valid_time or kt[:10]).strip()
        canonical = _canonical_json(payload)
        chash = _content_hash(canonical)
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO pit_snapshots
                    (ticker, feature, valid_time, knowledge_time, content_hash, payload_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (tk, feat, vt, kt, chash, canonical),
            )
            conn.commit()
            return cur.rowcount > 0

    def get_history(
        self,
        ticker: str,
        feature: str,
        *,
        as_of: str | None = None,
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        """Return snapshots newest-first, strictly honoring point-in-time `as_of`."""
        tk = str(ticker or "").strip().upper()
        feat = str(feature or "").strip().lower()
        sql = (
            "SELECT ticker, feature, valid_time, knowledge_time, content_hash, payload_json "
            "FROM pit_snapshots WHERE ticker = ? AND feature = ?"
        )
        params: list[Any] = [tk, feat]
        if as_of:
            sql += " AND knowledge_time <= ?"
            params.append(str(as_of))
        sql += " ORDER BY valid_time DESC, knowledge_time DESC, id DESC LIMIT ?"
        params.append(max(1, int(limit)))
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            out.append(
                {
                    "ticker": r["ticker"],
                    "feature": r["feature"],
                    "valid_time": r["valid_time"],
                    "knowledge_time": r["knowledge_time"],
                    "content_hash": r["content_hash"],
                    "payload": json.loads(r["payload_json"]),
                }
            )
        return out

    def compute_metric_delta(
        self,
        ticker: str,
        feature: str,
        field: str,
        *,
        lookback_days: int = 30,
        as_of: str | None = None,
    ) -> dict[str, Any] | None:
        """Compute delta for a numeric field against the closest snapshot >= ~lookback_days prior."""
        hist = self.get_history(ticker, feature, as_of=as_of, limit=120)
        if len(hist) < 2:
            return None
        cur_row = hist[0]
        cur_val = _extract_numeric(cur_row["payload"], field)
        cur_dt = _parse_iso_dt(cur_row["valid_time"]) or _parse_iso_dt(cur_row["knowledge_time"])
        if cur_val is None or cur_dt is None:
            return None

        target_dt = cur_dt - timedelta(days=max(1, int(lookback_days)))
        chosen = None
        for row in hist[1:]:
            val = _extract_numeric(row["payload"], field)
            dt = _parse_iso_dt(row["valid_time"]) or _parse_iso_dt(row["knowledge_time"])
            if val is None or dt is None:
                continue
            if dt <= target_dt:
                chosen = (row, val, dt)
                break
        if chosen is None:
            # No row old enough yet — compare against oldest available row for honest partial slope
            for row in reversed(hist[1:]):
                val = _extract_numeric(row["payload"], field)
                dt = _parse_iso_dt(row["valid_time"]) or _parse_iso_dt(row["knowledge_time"])
                if val is not None and dt is not None and dt < cur_dt:
                    chosen = (row, val, dt)
                    break
        if chosen is None:
            return None
        prior_row, prior_val, prior_dt = chosen
        return {
            "ticker": str(ticker).upper(),
            "feature": feature,
            "field": field,
            "current": cur_val,
            "prior": prior_val,
            "delta": round(cur_val - prior_val, 4),
            "days_apart": (cur_dt.date() - prior_dt.date()).days,
            "valid_time_current": cur_row["valid_time"],
            "valid_time_prior": prior_row["valid_time"],
            "lookback_met": (cur_dt.date() - prior_dt.date()).days >= int(lookback_days),
        }

    def get_summary(self) -> dict[str, Any]:
        """Compact ledger stats for dashboards & health checks."""
        with self._connect() as conn:
            total = int(conn.execute("SELECT COUNT(*) FROM pit_snapshots").fetchone()[0])
            uniq_t = int(conn.execute("SELECT COUNT(DISTINCT ticker) FROM pit_snapshots WHERE ticker != '__MARKET__'").fetchone()[0])
            by_feat = {
                str(r[0]): int(r[1])
                for r in conn.execute(
                    "SELECT feature, COUNT(*) FROM pit_snapshots GROUP BY feature ORDER BY COUNT(*) DESC"
                ).fetchall()
            }
            bounds = conn.execute(
                "SELECT MIN(knowledge_time), MAX(knowledge_time), MIN(valid_time), MAX(valid_time) FROM pit_snapshots"
            ).fetchone()
        return {
            "db_exists": self.db_path.is_file(),
            "total_rows": total,
            "unique_tickers": uniq_t,
            "by_feature": by_feat,
            "earliest_knowledge_time": bounds[0] if bounds else None,
            "latest_knowledge_time": bounds[1] if bounds else None,
            "earliest_valid_time": bounds[2] if bounds else None,
            "latest_valid_time": bounds[3] if bounds else None,
        }


def open_pit_store_if_exists(db_path: Path | str | None = None) -> PITStore | None:
    """Open an existing PIT DB read-mostly without creating a new DB from a read path."""
    fp = Path(db_path) if db_path is not None else DEFAULT_PIT_DB
    if not fp.is_file():
        return None
    return PITStore(fp)


def latest_numeric_by_ticker(
    store: PITStore | None,
    feature: str,
    field: str,
    tickers: list[str],
    *,
    as_of: str | None = None,
) -> dict[str, float]:
    """Latest finite numeric field per ticker from PIT history (payload[field] or payload['metrics'][field])."""
    if store is None:
        return {}
    out: dict[str, float] = {}
    for tk in tickers:
        clean = str(tk or "").strip().upper()
        if not clean:
            continue
        try:
            hist = store.get_history(clean, feature, as_of=as_of, limit=1)
        except Exception:
            continue
        if not hist:
            continue
        payload = hist[0].get("payload") if isinstance(hist[0], dict) else None
        if not isinstance(payload, dict):
            continue
        raw = payload.get(field)
        if raw is None and isinstance(payload.get("metrics"), dict):
            raw = payload["metrics"].get(field)
        if raw is None or isinstance(raw, bool):
            continue
        try:
            val = float(str(raw).replace(",", "").replace("%", "").strip())
        except (TypeError, ValueError):
            continue
        if val == val and abs(val) != float("inf"):
            out[clean] = val
    return out


def _pick_keys(row: dict[str, Any], max_keys: int = 24) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in (row or {}).items():
        if len(out) >= max_keys:
            break
        if isinstance(v, (str, int, float, bool)) or v is None:
            out[str(k)] = v
    return out


def record_run_snapshots(
    deep_snapshots: list[dict[str, Any]],
    filtered_candidates: list[dict[str, Any]] | None = None,
    market_regime: dict[str, Any] | None = None,
    *,
    db_path: Path | str | None = None,
    knowledge_time: str | None = None,
) -> dict[str, int]:
    """Persist compact PIT snapshots from a completed scan (0 network calls, 0 LLM tokens)."""
    store = PITStore(db_path)
    kt = knowledge_time or datetime.now().isoformat(timespec="seconds")
    counts = {"inserted": 0, "deduped": 0}

    def _rec(tk: str, feat: str, payload: dict[str, Any], vt: str | None = None) -> None:
        if store.record_snapshot(tk, feat, payload, valid_time=vt, knowledge_time=kt):
            counts["inserted"] += 1
        else:
            counts["deduped"] += 1

    # Market regime snapshot
    if isinstance(market_regime, dict) and market_regime:
        vt_m = str(market_regime.get("as_of") or kt[:10])
        _rec("__MARKET__", "market_regime", {
            "stance": market_regime.get("stance"),
            "sub_regime": market_regime.get("sub_regime"),
            "score": market_regime.get("score"),
            "tape_1d": market_regime.get("tape_1d"),
            "structural_trend": market_regime.get("structural_trend"),
            "data_quality": market_regime.get("data_quality"),
            "sizing_multiplier": market_regime.get("sizing_multiplier"),
        }, vt=vt_m)

    # Screener candidate rows (tracks DVM & valuation/growth metrics over time!)
    cand_by_ticker: dict[str, dict[str, Any]] = {}
    for row in filtered_candidates or []:
        if not isinstance(row, dict):
            continue
        tk = str(row.get("ticker") or "").strip().upper()
        if not tk:
            continue
        cand_by_ticker[tk] = row
        dvm_compact = {}
        for k, v in row.items():
            kl = str(k).lower()
            if any(tok in kl for tok in ("durability", "valuation", "momentum", "pe ttm", "pbv", "roe", "roce", "current price", "market cap", "pledge", "swot", "checklist")):
                if isinstance(v, (int, float, str, bool)):
                    dvm_compact[str(k)] = v
        if dvm_compact:
            _rec(tk, "screener_dvm", dvm_compact, vt=kt[:10])

    # Deep snapshots & live-captured Trendlyne finalist sections
    for snap in deep_snapshots or []:
        if not isinstance(snap, dict):
            continue
        tk = str(snap.get("ticker") or "").strip().upper()
        if not tk:
            continue
        ut = snap.get("upstox_tech") or {}
        vt = str(ut.get("as_of") or kt[:10])
        if ut:
            _rec(tk, "upstox_tech", _pick_keys(ut, max_keys=20), vt=vt)
        if snap.get("dvm_scores") or snap.get("sector"):
            _rec(tk, "snapshot_core", {
                "dvm_scores": snap.get("dvm_scores"),
                "sector": snap.get("sector"),
                "industry": snap.get("industry"),
                "url": snap.get("url"),
            }, vt=vt)
        for sec in ("delivery", "consensus", "insider_sast", "shareholding", "buy_sell_zone", "deals", "financials", "monthly_mf"):
            val = snap.get(sec)
            if isinstance(val, dict) and val:
                _rec(tk, sec, _pick_keys(val, max_keys=20), vt=str(val.get("as_of") or vt))
        # Also capture graph.py's actual flat snapshot keys (live Track A format)
        flat_sections: list[tuple[str, dict[str, Any]]] = []
        if snap.get("delivery_summary"):
            flat_sections.append(("delivery", {"summary": str(snap["delivery_summary"])[:240]}))
        if snap.get("consensus_summary") or isinstance(snap.get("consensus_metrics"), dict):
            p_cons: dict[str, Any] = {}
            if snap.get("consensus_summary"):
                p_cons["summary"] = str(snap["consensus_summary"])[:240]
            if isinstance(snap.get("consensus_metrics"), dict):
                p_cons.update(_pick_keys(snap["consensus_metrics"], max_keys=16))
            flat_sections.append(("consensus", p_cons))
        if snap.get("insider_sast_summary") or snap.get("insider_signal"):
            p_ins: dict[str, Any] = {}
            if snap.get("insider_sast_summary"):
                p_ins["summary"] = str(snap["insider_sast_summary"])[:240]
            if snap.get("insider_signal"):
                p_ins["signal"] = str(snap["insider_signal"])
            flat_sections.append(("insider_sast", p_ins))
        if snap.get("valuation_zone"):
            flat_sections.append(("buy_sell_zone", {"zone": str(snap["valuation_zone"])[:180]}))
        if snap.get("ownership_trend"):
            flat_sections.append(("shareholding", {"summary": str(snap["ownership_trend"])[:240]}))
        if snap.get("mf_monthly_note"):
            flat_sections.append(("monthly_mf", {"summary": str(snap["mf_monthly_note"])[:240]}))
        if snap.get("bulk_deals_note"):
            flat_sections.append(("deals", {"summary": str(snap["bulk_deals_note"])[:240]}))
        if snap.get("financials_summary") or isinstance(snap.get("financials_yoy"), dict):
            p_fin: dict[str, Any] = {}
            if snap.get("financials_summary"):
                p_fin["summary"] = str(snap["financials_summary"])[:240]
            if isinstance(snap.get("financials_yoy"), dict):
                p_fin.update(_pick_keys(snap["financials_yoy"], max_keys=16))
            flat_sections.append(("financials", p_fin))
        if snap.get("filings_summary") or snap.get("top_pdf_excerpt") or snap.get("discover_alert"):
            p_qual: dict[str, Any] = {}
            if snap.get("filings_summary"):
                p_qual["filings_summary"] = str(snap["filings_summary"])[:300]
            if snap.get("top_pdf_excerpt"):
                p_qual["top_pdf_excerpt"] = str(snap["top_pdf_excerpt"])[:400]
            if snap.get("discover_alert"):
                p_qual["discover_alert"] = str(snap["discover_alert"])[:240]
            flat_sections.append(("qualitative_filings", p_qual))
        for feat_name, payload_d in flat_sections:
            if payload_d and not isinstance(snap.get(feat_name), dict):
                _rec(tk, feat_name, payload_d, vt=vt)
    return counts


def get_pit_summary(db_path: Path | str | None = None) -> dict[str, Any]:
    p = Path(db_path) if db_path is not None else DEFAULT_PIT_DB
    if not p.is_file():
        return {
            "db_exists": False,
            "total_rows": 0,
            "unique_tickers": 0,
            "by_feature": {},
            "earliest_knowledge_time": None,
            "latest_knowledge_time": None,
            "earliest_valid_time": None,
            "latest_valid_time": None,
        }
    return PITStore(p).get_summary()
