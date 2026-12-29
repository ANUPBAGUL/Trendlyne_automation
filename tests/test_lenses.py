"""Offline tests for layered hard gates and six discovery lenses."""

from __future__ import annotations

from tl_tools.core import lenses


def _row(tk, sector="IT", **kw):
    r = {"ticker": tk, "NSE Code": tk, "Stock": tk, "Sector": sector, "Industry": sector}
    r.update(kw)
    return r


def _ev(**features):
    return {"ticker": features.pop("_ticker", "X"), "features": features, "flags": [], "sources": ["screener"]}


def _ctx(ticker_payloads=None):
    return {"by_ticker": ticker_payloads or {}, "feeds_fetched": bool(ticker_payloads)}


def test_hard_gates_keep_excluded_visible():
    rows = [_row("OK"), _row("ASM"), _row("ILLIQ"), _row("CA"), _row("NOPRICE")]
    tech = {
        "OK": {"ltp": 100.0, "avg_tv_cr_20d": 50.0},
        "ILLIQ": {"ltp": 50.0, "avg_tv_cr_20d": 0.5},
        "CA": {"ltp": 50.0, "avg_tv_cr_20d": 50.0, "corp_action_suspect": True},
        "NOPRICE": {"ltp": 0.0, "avg_tv_cr_20d": 50.0},
        "ASM": {"ltp": 100.0, "avg_tv_cr_20d": 50.0},
    }
    ctx = _ctx({"ASM": {"surveillance": True}, "OK": {"surveillance": False}})
    gates = lenses.evaluate_hard_gates(rows, tech_by_ticker=tech, context=ctx, min_adv_cr=2.0)
    assert gates["OK"]["eligible"] is True
    assert gates["ASM"]["eligible"] is False and "ASM_GSM_SURVEILLANCE" in gates["ASM"]["gate_reasons"]
    assert "ADV_BELOW_FLOOR" in gates["ILLIQ"]["gate_reasons"]
    assert "CORP_ACTION_SUSPECT" in gates["CA"]["gate_reasons"]
    assert "INVALID_PRICE" in gates["NOPRICE"]["gate_reasons"]
    # unknown ADV not gated, tagged
    g2 = lenses.evaluate_hard_gates([_row("U")], tech_by_ticker={"U": {"ltp": 100.0}})
    assert g2["U"]["eligible"] is True and "adv_unknown" in g2["U"]["tags"]


def test_quality_compounder_and_bfsi_exemption():
    rows = [_row("Q1"), _row("BANK", sector="BANKING"), _row("WEAK")]
    ev = {
        "Q1": {"ticker": "Q1", "features": {"durability": 85, "roe": 22, "roce": 26, "debt_equity": 0.3, "promoter_pledge": 0, "pat_qtr_yoy": 18, "pat_fy_yoy": 15, "rev_yoy": 12}, "flags": []},
        "BANK": {"ticker": "BANK", "features": {"durability": 80, "roe": 16, "roce": 14, "debt_equity": 8.0, "promoter_pledge": 0, "pat_qtr_yoy": 10}, "flags": []},
        "WEAK": {"ticker": "WEAK", "features": {"durability": 80, "roe": 6, "roce": 8, "debt_equity": 0.2, "pat_qtr_yoy": 5}, "flags": []},
    }
    res = lenses.evaluate_lens_scores(rows, evidence_by_ticker=ev, context=_ctx())
    assert res["Q1"]["lenses"]["quality_compounder"]["member"] is True
    assert res["BANK"]["lenses"]["quality_compounder"]["member"] is True  # BFSI exempt debt
    assert any("bfsi" in r for r in res["BANK"]["lenses"]["quality_compounder"]["reasons"])
    assert res["WEAK"]["lenses"]["quality_compounder"]["member"] is False


def test_pead_membership_and_blocks():
    rows = [_row("P1"), _row("P2"), _row("P3")]
    ev = {
        "P1": {"ticker": "P1", "features": {"pat_qtr_yoy": 24, "pat_fy_yoy": 5, "rev_yoy": 12}, "flags": []},
        "P2": {"ticker": "P2", "features": {"pat_qtr_yoy": -5, "pat_fy_yoy": -2, "rev_yoy": 5}, "flags": []},
        "P3": {"ticker": "P3", "features": {"pat_qtr_yoy": 30, "pat_fy_yoy": 10, "rev_yoy": 15}, "flags": [{"code": "SHARP_PROFIT_DROP", "severity": "warning"}]},
    }
    res = lenses.evaluate_lens_scores(rows, evidence_by_ticker=ev, context=_ctx())
    assert res["P1"]["lenses"]["pead_earnings_inflection"]["member"] is True
    assert res["P2"]["lenses"]["pead_earnings_inflection"]["member"] is False
    assert res["P3"]["lenses"]["pead_earnings_inflection"]["member"] is False


def test_valuation_reset_blocks_negative_pe_and_value_trap():
    rows = [_row("V1"), _row("VNEG"), _row("VFK")]
    ev = {
        "V1": {"ticker": "V1", "features": {"pe_ttm": 18, "pe_5y": 30, "durability": 70, "valuation_score": 55}, "flags": []},
        "VNEG": {"ticker": "VNEG", "features": {"pe_ttm": -12, "pe_5y": 30, "durability": 70, "valuation_score": 55}, "flags": []},
        "VFK": {"ticker": "VFK", "features": {"pe_ttm": 18, "pe_5y": 30, "durability": 70, "valuation_score": 65}, "flags": [{"code": "FALLING_KNIFE", "severity": "warning"}]},
    }
    res = lenses.evaluate_lens_scores(rows, evidence_by_ticker=ev, context=_ctx())
    assert res["V1"]["lenses"]["valuation_reset"]["member"] is True
    assert res["VNEG"]["lenses"]["valuation_reset"]["member"] is False
    assert "non_positive_pe" in res["VNEG"]["lenses"]["valuation_reset"]["blockers"]
    assert res["VFK"]["lenses"]["valuation_reset"]["member"] is False


def test_momentum_chase_risk_and_regime_penalty():
    rows = [_row("M1"), _row("M2"), _row("M3")]
    ev = {
        "M1": {"ticker": "M1", "features": {"rs_1m": 4, "pct_dma50": 3, "pct_dma200": 8, "momentum_score": 70}, "flags": []},
        "M2": {"ticker": "M2", "features": {"rs_1m": 8, "pct_dma50": 22, "pct_dma200": 30, "momentum_score": 85}, "flags": []},
        "M3": {"ticker": "M3", "features": {}, "flags": []},
    }
    res = lenses.evaluate_lens_scores(rows, evidence_by_ticker=ev, context=_ctx())
    assert res["M1"]["lenses"]["momentum_leadership"]["member"] is True
    assert res["M2"]["lenses"]["momentum_leadership"]["member"] is True
    assert res["M2"]["lenses"]["momentum_leadership"]["score"] <= 55.0
    assert any("chase_risk" in b for b in res["M2"]["lenses"]["momentum_leadership"]["blockers"])
    assert res["M3"]["lenses"]["momentum_leadership"]["member"] is False
    # risk-off x0.85 lowers score
    res2 = lenses.evaluate_lens_scores(rows[:1], evidence_by_ticker={"M1": ev["M1"]}, context=_ctx(), regime={"stance": "RISK_OFF"})
    assert res2["M1"]["lenses"]["momentum_leadership"]["score"] < res["M1"]["lenses"]["momentum_leadership"]["score"]


def test_money_flow_and_narrative_missing_vs_positive():
    rows = [_row("F1"), _row("N1"), _row("N2")]
    ev = {
        "F1": {"ticker": "F1", "features": {"delivery_chg_pp": 8, "delivery_pct": 55, "mf_qoq": 0.6, "fii_qoq": 0.1}, "flags": []},
        "N1": {"ticker": "N1", "features": {}, "flags": []},
        "N2": {"ticker": "N2", "features": {}, "flags": []},
    }
    ctx = _ctx({
        "N1": {"feeds_fetched": True, "discover_catalysts": 1, "discover_risks": 0, "broker_upgrades": 1},
        "N2": {"feeds_fetched": True, "discover_catalysts": 0, "discover_risks": 2, "broker_upgrades": 0},
    })
    res = lenses.evaluate_lens_scores(rows, evidence_by_ticker=ev, context=ctx)
    assert res["F1"]["lenses"]["money_flow_accumulation"]["member"] is True
    assert res["N1"]["lenses"]["narrative_catalyst"]["member"] is True
    assert res["N2"]["lenses"]["narrative_catalyst"]["member"] is False
    assert "negative_catalyst_only" in res["N2"]["lenses"]["narrative_catalyst"]["blockers"]
    assert res["F1"]["lenses"]["narrative_catalyst"]["member"] is False  # no feeds


def test_discover_union_determinism_and_50_pool():
    rows = []
    ev = {}
    for i in range(50):
        tk = f"T{i:02d}"
        rows.append(_row(tk))
        if i < 15:
            ev[tk] = {"ticker": tk, "features": {"durability": 85, "roe": 22, "roce": 25, "debt_equity": 0.2, "pat_qtr_yoy": 15, "pat_fy_yoy": 12, "rev_yoy": 12}, "flags": []}
        elif i < 30:
            ev[tk] = {"ticker": tk, "features": {"pat_qtr_yoy": 25, "pat_fy_yoy": 5, "rev_yoy": 15}, "flags": []}
        elif i < 40:
            ev[tk] = {"ticker": tk, "features": {"pe_ttm": 15, "pe_5y": 30, "durability": 70, "valuation_score": 60}, "flags": []}
        else:
            ev[tk] = {"ticker": tk, "features": {"rs_1m": 5, "pct_dma50": 3, "pct_dma200": 5, "momentum_score": 70}, "flags": []}
    disc = lenses.discover_candidates(rows, context=_ctx(), evidence_by_ticker=ev)
    assert disc["universe_size"] == 50
    assert disc["eligible_count"] == 50
    assert disc["union_size"] >= 30
    assert len(disc["candidates"]) == 50
    assert disc["lens_counts"]["quality_compounder"] >= 15
    assert disc["lens_counts"]["pead_earnings_inflection"] >= 15
    disc2 = lenses.discover_candidates(rows, context=_ctx(), evidence_by_ticker=ev)
    assert disc["lens_counts"] == disc2["lens_counts"]
    assert disc["union_members"] == disc2["union_members"]


def test_prefilter_priority_and_snapshot_slate():
    rows = [
        _row("LOW", **{"Durability Score": 50, "Valuation Score": 30, "PE TTM": 60}),
        _row("HIGH", **{"Durability Score": 90, "Valuation Score": 75, "PE TTM": 15, "Net Profit YoY Growth %": 25}),
    ]
    prio = lenses.prefilter_priority(rows)
    assert prio["HIGH"] > prio["LOW"]
    ev = {
        "HIGH": {"ticker": "HIGH", "features": {"durability": 90, "roe": 24, "roce": 28, "debt_equity": 0.2, "pat_qtr_yoy": 20, "pat_fy_yoy": 18}, "flags": []},
        "LOW": {"ticker": "LOW", "features": {"pat_qtr_yoy": 22, "pat_fy_yoy": 4, "rev_yoy": 12}, "flags": []},
    }
    disc = lenses.discover_candidates(rows, context=_ctx(), evidence_by_ticker=ev)
    picked, logs = lenses.pick_snapshot_slate(rows, disc, max_snaps=1, pead_scores={"HIGH": 80, "LOW": 50})
    assert len(picked) == 1 and picked[0]["ticker"] == "HIGH"
    compact = lenses.compact_discovery(disc)
    assert compact["union_size"] == disc["union_size"]
    assert "members" in compact
    assert "quality_compounder" in compact["lens_tops"]


def test_hard_gates_tag_surveillance_unknown_without_gating():
    rows = [_row("X")]
    g = lenses.evaluate_hard_gates(
        rows, tech_by_ticker={"X": {"ltp": 100.0, "avg_tv_cr_20d": 20.0}}
    )
    assert g["X"]["eligible"] is True
    assert "surveillance_unknown" in g["X"]["tags"]
    assert "asm_gsm" in g["X"]["missing"]
    # Known surveillance dataset (status ok) resolves the tag for a non-listed ticker
    asm_ok = {"status": "ok", "by_ticker": {"OTHER": {"type": "ASM"}}}
    g2 = lenses.evaluate_hard_gates(
        rows, asm_data=asm_ok, tech_by_ticker={"X": {"ltp": 100.0, "avg_tv_cr_20d": 20.0}}
    )
    assert g2["X"]["eligible"] is True
    assert "surveillance_unknown" not in g2["X"]["tags"]
    # Listed ticker is gated
    asm_hit = {"status": "ok", "by_ticker": {"X": {"type": "GSM"}}}
    g3 = lenses.evaluate_hard_gates(
        rows, asm_data=asm_hit, tech_by_ticker={"X": {"ltp": 100.0, "avg_tv_cr_20d": 20.0}}
    )
    assert g3["X"]["eligible"] is False
    assert "ASM_GSM_SURVEILLANCE" in g3["X"]["gate_reasons"]


def test_valuation_reset_buy_zone_and_bfsi_pb_roe_proxy():
    rows = [_row("Z1"), _row("B1", sector="BANKING")]
    ev = {
        "Z1": {"ticker": "Z1", "features": {"durability": 60, "in_buy_zone": 1.0}, "flags": []},
        "B1": {"ticker": "B1", "features": {"durability": 60, "roe": 16, "pb": 1.8, "pe_ttm": -5, "is_bfsi": 1}, "flags": []},
    }
    res = lenses.evaluate_lens_scores(rows, evidence_by_ticker=ev, context=_ctx())
    assert res["Z1"]["lenses"]["valuation_reset"]["member"] is True
    assert "buy_zone" in res["Z1"]["lenses"]["valuation_reset"]["reasons"]
    assert res["B1"]["lenses"]["valuation_reset"]["member"] is True
    assert "bfsi_pb_roe_or_zone_proxy" in res["B1"]["lenses"]["valuation_reset"]["reasons"]


def test_narrative_disclosure_and_fetched_zero_vs_missing():
    rows = [_row("D1"), _row("Z0"), _row("U0")]
    ev = {
        "D1": {"ticker": "D1", "features": {"disclosure_quality": 1.0}, "flags": []},
        "Z0": {"ticker": "Z0", "features": {}, "flags": []},
        "U0": {"ticker": "U0", "features": {}, "flags": []},
    }
    ctx = _ctx({"Z0": {"feeds_fetched": True}})
    res = lenses.evaluate_lens_scores(rows, evidence_by_ticker=ev, context=ctx)
    assert res["D1"]["lenses"]["narrative_catalyst"]["member"] is True
    assert "filings_or_concall_disclosed" in res["D1"]["lenses"]["narrative_catalyst"]["reasons"]
    assert res["Z0"]["lenses"]["narrative_catalyst"]["member"] is False
    assert res["Z0"]["lenses"]["narrative_catalyst"]["coverage_pct"] == 100.0
    assert res["Z0"]["lenses"]["narrative_catalyst"]["score"] > 0
    # No feeds fetched at all -> coverage 0 and score 0 (never guessed)
    assert res["U0"]["lenses"]["narrative_catalyst"]["coverage_pct"] == 0.0
    assert res["U0"]["lenses"]["narrative_catalyst"]["score"] == 0.0


def test_snapshot_slate_diversity_keeps_quality_leader_and_adds_unrepresented_lens():
    rows = [_row(t) for t in ("A", "B", "C", "D", "E")]
    ev = {}
    for t in ("A", "B", "C", "D"):
        ev[t] = {
            "ticker": t,
            "features": {
                "durability": 85, "roe": 20, "roce": 22, "debt_equity": 0.3,
                "promoter_pledge": 0, "pat_qtr_yoy": 8, "pat_fy_yoy": 8, "rev_yoy": 10,
            },
            "flags": [],
        }
    ev["E"] = {"ticker": "E", "features": {"pat_qtr_yoy": 30, "pat_fy_yoy": 5, "rev_yoy": 12}, "flags": []}
    disc = lenses.discover_candidates(rows, context=_ctx(), evidence_by_ticker=ev)
    assert disc["lens_counts"]["quality_compounder"] == 4
    assert disc["lens_counts"]["pead_earnings_inflection"] >= 1
    tags = {t: "ACTIVE_SETUP" for t in ("A", "B", "C", "D")}
    tags["E"] = "REVERSAL_WATCH"
    picked, _logs = lenses.pick_snapshot_slate(
        rows, disc, max_snaps=4, pool_tag_by_t=tags, pead_scores={"E": 90.0}
    )
    tickers = [r["ticker"] for r in picked]
    assert len(tickers) == 4
    assert "E" in tickers  # unrepresented lens gets a diversity slot
    assert len(set(tickers) & {"A", "B", "C", "D"}) == 3


def test_snapshot_slate_backfills_excluded_only_when_clean_pool_short():
    row = _row("CA1")
    tech = {"CA1": {"ltp": 100.0, "avg_tv_cr_20d": 30.0, "corp_action_suspect": True}}
    disc = lenses.discover_candidates([row], context=_ctx(), tech_by_ticker=tech)
    assert disc["candidates"]["CA1"]["eligible"] is False
    picked, logs = lenses.pick_snapshot_slate(
        [], disc, max_snaps=2, excluded_rows=[row]
    )
    # rows arg empty -> no clean candidates; excluded backfill yields the row with a log
    assert [r["ticker"] for r in picked] == ["CA1"]
    assert any("Backfilled" in ln for ln in logs)
