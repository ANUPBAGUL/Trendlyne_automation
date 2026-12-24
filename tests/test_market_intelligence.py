"""Offline tests for global_macro, asm_gsm_guard, format_market_context_brief, and agent prompt wiring."""

from __future__ import annotations

from types import SimpleNamespace

import graph
from tl_tools.approved import asm_gsm_guard, global_macro
from tl_tools.core.rules import check_red_flags, format_market_context_brief


def test_global_macro_classification_and_fetch():
    def fake_get(url: str, **_kw):
        prices = {
            "INR=X": (92.8, 91.0),    # +1.98% INR weakening -> headwind
            "BZ=F": (98.0, 90.0),     # >=95 & +8.9% -> headwind
            "%5ETNX": (5.05, 4.9),    # >=4.75 -> headwind
            "DX-Y.NYB": (106.1, 103.8),  # +2.2% -> headwind
            "GC=F": (3648.0, 3560.0),
            "%5EGSPC": (7434.0, 7200.0),
        }
        for key, (px, prev) in prices.items():
            if key in url or key.replace("%5E", "^") in url:
                return SimpleNamespace(
                    status_code=200,
                    json=lambda p=px, pr=prev: {"chart": {"result": [{"meta": {"regularMarketPrice": p, "chartPreviousClose": pr}}]}},
                )
        return SimpleNamespace(status_code=404, json=lambda: {})

    res = global_macro.fetch_global_macro(http_get=fake_get, force_refresh=True)
    assert res["status"] == "ok"
    assert res["backdrop"]["stance"] == "HEADWIND"
    assert len(res["backdrop"]["headwinds"]) >= 3


def test_asm_gsm_guard_and_red_flags():
    rows = [
        {"href": "/equity/698/JSWHL/jsw-holdings-ltd/", "stock_name": "JSW Holdings", "exchange": "BSE", "term": "Short Term ASM", "stage": "Stage I", "entry_date": "23 Dec 2026"},
        {"href": "/equity/999/RISKYCO/risky/", "stock_name": "Risky Co", "exchange": "NSE", "term": "Long Term ASM", "stage": "Stage IV", "entry_date": "10 Dec 2026"},
    ]
    asm_payload = {"by_ticker": asm_gsm_guard.extract_surveillance_map(rows)}
    assert asm_gsm_guard.check_ticker_surveillance("INFY", asm_payload) is None

    st_hit = asm_gsm_guard.check_ticker_surveillance("jswhl", asm_payload)
    assert st_hit and st_hit["stage"] == "Stage I"
    flags_st = {f["code"]: f["severity"] for f in check_red_flags({"metrics": {"Durability Score": 75}, "snapshot": {"url": "https://trendlyne.com/equity/1/JSWHL/j/"}, "surveillance": st_hit})}
    assert flags_st["ASM_GSM_SURVEILLANCE"] == "warning"

    lt_hit = asm_gsm_guard.check_ticker_surveillance("RISKYCO", asm_payload)
    flags_lt = {f["code"]: f["severity"] for f in check_red_flags({"metrics": {"Durability Score": 75}, "snapshot": {"url": "https://trendlyne.com/equity/2/RISKYCO/r/"}, "surveillance": lt_hit})}
    assert flags_lt["ASM_GSM_SURVEILLANCE"] == "critical"


def test_sector_headwind_flag_fires_for_lagging_sector_below_50dma():
    sec_rot = [
        {"sector": "PHARMA", "ret_1m_pct": 11.9, "pct_vs_dma50": 11.1},
        {"sector": "AUTO", "ret_1m_pct": 2.0, "pct_vs_dma50": 3.0},
        {"sector": "IT", "ret_1m_pct": 1.0, "pct_vs_dma50": 1.0},
        {"sector": "ENERGY", "ret_1m_pct": -1.2, "pct_vs_dma50": -0.9},
        {"sector": "PSU_BANK", "ret_1m_pct": -3.2, "pct_vs_dma50": 2.4},
        {"sector": "METAL", "ret_1m_pct": -3.3, "pct_vs_dma50": -4.7},
    ]
    metal_flags = {f["code"] for f in check_red_flags({"metrics": {"Sector": "Metals & Mining"}, "snapshot": {"url": "https://trendlyne.com/equity/1/M/m/"}, "sector_rotation": sec_rot})}
    assert "SECTOR_HEADWIND" in metal_flags

    pharma_flags = {f["code"] for f in check_red_flags({"metrics": {"Sector": "Pharmaceuticals"}, "snapshot": {"url": "https://trendlyne.com/equity/2/P/p/"}, "sector_rotation": sec_rot})}
    assert "SECTOR_HEADWIND" not in pharma_flags


def test_sector_fallback_from_snapshot_and_journal_persistence(tmp_path):
    import tools
    from tl_tools.core.journal import ResearchJournal

    body = (
        "SECTOR : METALS & MINING\n"
        "INDUSTRY : NON-FERROUS METALS\n"
        "HINDUSTAN ZINC LTD.\n"
        "Durability Score 82/100\n"
        "Day RSI: 46.7\n"
    )
    snap = tools.extract_snapshot_from_text("HINDZINC", "https://trendlyne.com/equity/561/HINDZINC/hindustan-zinc-ltd/", body)
    assert snap["sector"] == "METALS & MINING"
    assert snap["industry"] == "NON-FERROUS METALS"

    sec_rot = [
        {"sector": "PHARMA", "ret_1m_pct": 11.9, "pct_vs_dma50": 11.1},
        {"sector": "AUTO", "ret_1m_pct": 2.0, "pct_vs_dma50": 3.0},
        {"sector": "IT", "ret_1m_pct": 1.0, "pct_vs_dma50": 1.0},
        {"sector": "METAL", "ret_1m_pct": -3.3, "pct_vs_dma50": -4.7},
    ]
    # CSV row lacks Sector/Industry completely — snapshot fallback must trigger SECTOR_HEADWIND
    flags = {f["code"] for f in check_red_flags({"metrics": {}, "snapshot": snap, "sector_rotation": sec_rot})}
    assert "SECTOR_HEADWIND" in flags

    j = ResearchJournal(tmp_path / "journal.db")
    count = graph.persist_journal_from_state(
        "sec_fallback_test",
        {
            "evaluations": [{"ticker": "HINDZINC", "stock_name": "Hindustan Zinc", "conviction_score": 7, "recommended_action": "ALERT_ONLY", "one_line_verdict": "Hold"}],
            "all_candidates": [{"ticker": "HINDZINC", "LTP": 532.95}],
            "all_snapshots": [snap],
            "market_regime": {"stance": "RISK_OFF"},
        },
        "pending",
        journal_store=j,
    )
    assert count == 1
    import sqlite3

    with sqlite3.connect(tmp_path / "journal.db") as conn:
        row = conn.execute("SELECT sector FROM journal_entries WHERE thread_id='sec_fallback_test'").fetchone()
    assert row is not None and row[0] == "METALS & MINING"


def test_market_context_brief_reaches_commander_analyst_and_critic():
    pulse = {
        "indices": {"NIFTY50": "-0.96%"},
        "breadth": {"advances": 8, "declines": 42, "ratio": 0.19},
        "sensex_breadth": {"advances": 1, "declines": 29, "ratio": 0.03},
        "gift_nifty_note": "Gift Nifty is trading 0.37% higher than NIFTY 50",
        "india_vix": 13.07,
        "india_vix_chg_5d_pct": -10.36,
        "fii_dii_net_cr": {"fii": -1855.15, "dii": 2211.2},
        "broad_indices": {"SMALLCAP250": {"as_of": "2026-12-23", "ret_1m_pct": 1.74, "pct_vs_dma50": 1.77}},
        "sector_rotation": [
            {"sector": "PHARMA", "ret_1m_pct": 11.88, "pct_vs_dma50": 11.07},
            {"sector": "PVT_BANK", "ret_1m_pct": 2.05, "pct_vs_dma50": 5.11},
            {"sector": "IT", "ret_1m_pct": 1.58, "pct_vs_dma50": -0.39},
            {"sector": "METAL", "ret_1m_pct": -3.27, "pct_vs_dma50": -4.73},
        ],
        "global_macro": {
            "backdrop": {"stance": "HEADWIND"},
            "assets": {"US10Y": {"price": 5.03, "chg_1m_pct": 2.57}, "DXY": {"price": 106.08, "chg_1m_pct": 2.19}},
        },
        "tickertape_mmi": {"value": 56.24, "zone": "GREED"},
        "new_52w_high": ["COHANCE"],
        "new_52w_low": ["IRCTC"],
    }
    regime = {"stance": "RISK_OFF", "score": -1.25, "data_quality": "complete", "missing_signals": []}
    brief = format_market_context_brief(pulse, regime)
    for token in ("0.19", "13.07", "-1855.15", "SMALLCAP250", "PHARMA +11.9%", "METAL -3.3%", "US10Y 5.03", "DXY 106.08", "HEADWIND", "COHANCE", "IRCTC"):
        assert token in brief, f"Missing {token!r} in brief: {brief}"

    seen_prompts = {"cmd": "", "ana": "", "cri": ""}

    class FakeCmd:
        def invoke(self, msgs):
            seen_prompts["cmd"] = msgs[1].content
            return graph.CommanderDecision(selected_screener="quality_growth", rank_preset="quality", filter_overrides={}, reasoning="ok")

    class FakeAna:
        def invoke(self, msgs):
            seen_prompts["ana"] = msgs[1].content
            return graph.AnalystBatch(
                evaluations=[graph.StockEvaluation(ticker="METALCO", conviction_score=8, bull_points=[], bear_risks=[], recommended_action="PRIORITY_WATCHLIST", one_line_verdict="Test")]
            )

    class FakeCri:
        def invoke(self, msgs):
            seen_prompts["cri"] = msgs[1].content
            return graph.CriticBatch(assessments=[graph.CriticAssessment(ticker="METALCO", biggest_risk="Sector weak", entry_verdict="DOWNGRADE_TO_WAIT")])

    app = graph.build_graph(
        screener_fn=lambda *_a, **_kw: [{"ticker": "METALCO", "Sector": "Metals", "Durability Score": 80, "Valuation Score": 60}],
        snapshot_fn=lambda t: {"ticker": t, "url": f"https://trendlyne.com/equity/1/{t}/m/"},
        market_pulse_fn=lambda: pulse,
        commander_chain=FakeCmd(),
        analyst_chain=FakeAna(),
        critic_chain=FakeCri(),
    )
    app.invoke({"user_goal": "Test brief wiring", "attempt": 1, "active_filters": {}}, config={"configurable": {"thread_id": "brief_wire"}})
    for role in ("cmd", "ana", "cri"):
        assert "US10Y 5.03" in seen_prompts[role], f"{role} did not receive global macro!"
        assert "METAL -3.3%" in seen_prompts[role], f"{role} did not receive sector rotation!"
        assert "0.19" in seen_prompts[role], f"{role} did not receive breadth!"
