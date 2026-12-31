// Research Desk Story UI — strict textContent DOM construction (zero innerHTML XSS)

const state = {
  view: "story",
  runs: [],
  activeThreadId: null,
  storyMode: "story", // "story" | "table"
  activeStory: null,
  tickers: [],
  activeTicker: null,
  screenersCfg: null,
  activeSource: null,
  discoveryLens: "",
  discoveryEligibleOnly: false,
  thesesStatusFilter: "",
  activeThesisId: null,
};

const VIEW_META = {
  story: ["Research Story", "Honest step-by-step conversation across nodes, critics, and zero-token guards"],
  discovery: ["Discovery Desk", "Layered gates, six discovery lenses, and sector-relative multi-axis scorecard from the Evidence Lake"],
  market: ["Market Today", "Cached snapshot of Trendlyne pulse, Upstox rotation, global macro, sentiment, ASM/GSM & NSE events"],
  shortlist: ["Recommended Stocks", "All unique flagged picks grouped by Priority, Radar (Wait-for-Entry), and Alert Only"],
  bench: ["Tracking Bench", "Persistent lifecycle tracker (0 LLM tokens, completed Upstox EOD bars, 2-close hysteresis)"],
  theses: ["Theses & Sell State", "Probabilistic thesis registry, scenario EV, KPIs, event timeline, and HITL sell/trim suggestions"],
  dossier: ["Stock Dossier", "Unified view of cached DVM, Upstox technicals, BSE/NSE filings, Trendlyne tabs, and journal"],
  radar: ["Radar & Audit", "Zero-token Event Radar (priced-in checks) and Cross-Source Forensic Auditor"],
  backtests: ["Backtest Lab", "13.8-year Trendlyne forensic leaderboard (Net 1% RT, Ex-Top5%, Tax, Drawdown & Liquidity)"],
  lab: ["Run Lab", "Launch dry-run or interactive scans with live SSE streaming and single-ticker sandboxes"],
  portfolio: ["Portfolio & Auth", "Local real portfolio.json caps, read-only Upstox token verification, and Reports Archive"],
  curiosity: ["Curiosity & Tool Lab", "Weekly Platform Scout audits, tool search, catalog, playbook memory, and staged tools"],
  journal: ["Journal & Edge", "Multi-horizon thesis tracking, scan quality scorecard, Radar triggers, and excess return vs NIFTY 50"],
  guide: ["Guide & Checklist", "Your daily/weekly routine, live setup checklist, copy-paste backtest twins, and tab cheat-sheet"],
};

function el(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = String(v);
    else if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, String(v));
  }
  for (const ch of Array.isArray(children) ? children : [children]) {
    if (ch === null || ch === undefined || ch === false) continue;
    node.appendChild(typeof ch === "string" ? document.createTextNode(ch) : ch);
  }
  return node;
}

function clear(node) {
  while (node.firstChild) node.removeChild(node.firstChild);
}

function toast(msg, kind = "info") {
  const host = document.getElementById("toast-host");
  const t = el("div", { class: `toast ${kind}`, text: msg });
  host.appendChild(t);
  setTimeout(() => t.remove(), 4500);
}

function openDrawer(title, payload) {
  document.getElementById("drawer-title").textContent = title;
  document.getElementById("drawer-body").textContent =
    typeof payload === "string" ? payload : JSON.stringify(payload, null, 2);
  document.getElementById("evidence-drawer").classList.add("open");
  document.getElementById("drawer-backdrop").classList.add("open");
}

function closeDrawer() {
  document.getElementById("evidence-drawer").classList.remove("open");
  document.getElementById("drawer-backdrop").classList.remove("open");
}

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const errMsg = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail || res.statusText);
    throw new Error(errMsg);
  }
  return data;
}

function renderErrorBanner(errors, prefix = "Data Error") {
  const list = (errors || []).filter(Boolean);
  if (!list.length) return null;
  return el("div", { class: "error-banner" }, [
    el("strong", { text: `${prefix}: ` }),
    document.createTextNode(list.join(" · ")),
  ]);
}

function fmtInr(v) {
  if (v === null || v === undefined || !Number.isFinite(Number(v))) return "—";
  return `₹${Number(v).toLocaleString("en-IN", { maximumFractionDigits: 2 })}`;
}

function fmtPctSigned(v) {
  if (v === null || v === undefined || !Number.isFinite(Number(v))) return "—";
  const n = Number(v);
  return `${n >= 0 ? "+" : ""}${n.toFixed(2)}%`;
}

function setPill(id, ok, okLabel = "READY", offLabel = "OFF", warn = false) {
  const node = document.getElementById(id);
  if (!node) return;
  node.textContent = ok ? okLabel : offLabel;
  node.className = `dot-pill ${ok ? "ok" : warn ? "warn" : "off"}`;
}

function setPillState(id, label, cls = "warn") {
  const node = document.getElementById(id);
  if (!node) return;
  node.textContent = label;
  node.className = `dot-pill ${cls}`;
}

async function refreshHealth() {
  try {
    const h = await api("/api/health");
    setPill("h-cdp", h.cdp?.online, "ONLINE", "CLOSED", true);
    setPill("h-google", h.keys?.google_configured, "SET", "MISSING");
    setPill("h-groq", h.keys?.groq_configured, "SET", "MISSING", true);
    const upSt = h.upstox?.status || (h.keys?.upstox_configured ? "set_unverified" : "missing");
    if (upSt === "cached_ok") setPillState("h-upstox", `OK ${h.upstox?.latest_bar_date ? h.upstox.latest_bar_date.slice(5) : ""}`.trim(), "ok");
    else if (upSt === "cached_stale") setPillState("h-upstox", "STALE", "warn");
    else if (upSt === "set_unverified") setPillState("h-upstox", "UNVERIFIED", "warn");
    else if (upSt === "error") setPillState("h-upstox", "ERR", "off");
    else setPillState("h-upstox", "MISSING", "warn");
    setPill("h-telegram", h.keys?.telegram_configured, "SET", "OFF", true);

    const dbh = h.db_health || {};
    const dbs = [dbh.checkpoints, dbh.journal, dbh.cache].filter(Boolean);
    const dbOk = dbs.filter((d) => d.ok).length;
    setPillState("h-dbs", `${dbOk}/${dbs.length || 3} OK`, dbOk === 3 ? "ok" : "off");

    const pf = h.portfolio || {};
    setPillState("h-portfolio", pf.configured ? `${pf.held_count || 0} HELD` : "NOT SET", pf.configured ? "ok" : "warn");

    const sq = h.latest_scan_quality;
    if (!sq) {
      setPillState("h-quality", "NONE", "warn");
    } else if (
      Number(sq.ltp_populated_pct) >= 100 &&
      Number(sq.sector_populated_pct) >= 100 &&
      Number(sq.verifier_flags_count || 0) === 0 &&
      !sq.llm_fallback_used
    ) {
      setPillState("h-quality", "CLEAN", "ok");
    } else {
      const issues = [];
      if (Number(sq.ltp_populated_pct) < 100) issues.push(`LTP ${sq.ltp_populated_pct}%`);
      if (Number(sq.verifier_flags_count || 0) > 0) issues.push(`${sq.verifier_flags_count} flag`);
      if (sq.llm_fallback_used) issues.push("fallback");
      setPillState("h-quality", issues[0] || "WARN", "warn");
    }
    return h;
  } catch (err) {
    setPillState("h-cdp", "API ERR", "off");
    setPillState("h-dbs", "API ERR", "off");
    setPillState("h-quality", "API ERR", "off");
    return null;
  }
}

function switchView(name) {
  state.view = name;
  document.querySelectorAll(".nav-btn").forEach((b) => b.classList.toggle("active", b.dataset.view === name));
  document.querySelectorAll(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${name}`));
  const [title, sub] = VIEW_META[name] || ["Research Desk", ""];
  document.getElementById("view-title").textContent = title;
  document.getElementById("view-subtitle").textContent = sub;
  clear(document.getElementById("topbar-actions"));

  if (name === "story") renderStoryView();
  else if (name === "discovery") renderDiscoveryView();
  else if (name === "market") renderMarketView();
  else if (name === "shortlist") renderShortlistView();
  else if (name === "bench") renderBenchView();
  else if (name === "theses") renderThesesView();
  else if (name === "dossier") renderDossierView(state.activeTicker);
  else if (name === "radar") renderRadarView();
  else if (name === "backtests") renderBacktestsView();
  else if (name === "lab") renderLabView();
  else if (name === "portfolio") renderPortfolioView();
  else if (name === "curiosity") renderCuriosityView();
  else if (name === "journal") renderJournalView();
  else if (name === "guide") renderGuideView();
}

function badgeClassForAction(action) {
  const a = String(action || "");
  if (a.includes("PRIORITY") || a.includes("ADD_TO_WATCHLIST")) return "green";
  if (a.includes("WAIT") || a.includes("ALERT") || a.includes("VERIFY")) return "amber";
  if (a.includes("SKIP")) return "rose";
  return "";
}

function makeStat(label, value, sub = "", meterPct = null, meterKind = "") {
  const kids = [
    el("div", { class: "stat-label", text: label }),
    el("div", { class: "stat-value", text: value }),
  ];
  if (sub) kids.push(el("div", { class: "stat-sub", text: sub }));
  if (meterPct !== null) {
    kids.push(
      el("div", { class: `meter ${meterKind}` }, [
        el("div", { style: `width:${Math.max(0, Math.min(100, meterPct))}%` }),
      ])
    );
  }
  return el("div", { class: "stat-card" }, kids);
}

// ---------------------------------------------------------------------------
// 1. STORY REPLAY VIEW
// ---------------------------------------------------------------------------
async function renderStoryView() {
  const host = document.getElementById("view-story");
  const actions = document.getElementById("topbar-actions");
  clear(actions);

  const sel = el("select", {
    onchange: async (e) => {
      state.activeThreadId = e.target.value;
      await loadStory(state.activeThreadId);
    },
  });
  for (const r of state.runs) {
    const lbl = `${r.thread_id} · ${r.regime} · ${r.eval_count} evals (${r.status})`;
    sel.appendChild(el("option", { value: r.thread_id, text: lbl, selected: r.thread_id === state.activeThreadId ? "selected" : null }));
  }
  actions.appendChild(sel);
  const toggleBtn = el("button", {
    class: "ghost-btn",
    text: state.storyMode === "story" ? "Table View" : "Story View",
    onclick: () => {
      state.storyMode = state.storyMode === "story" ? "table" : "story";
      toggleBtn.textContent = state.storyMode === "story" ? "Table View" : "Story View";
      renderStoryContent();
    },
  });
  actions.appendChild(toggleBtn);
  actions.appendChild(el("button", {
    class: "ghost-btn",
    text: "Refresh",
    onclick: async () => {
      const data = await api("/api/runs");
      state.runs = data.runs || [];
      if (!state.activeThreadId && state.runs.length) state.activeThreadId = state.runs[0].thread_id;
      await loadStory(state.activeThreadId);
    },
  }));

  if (!state.runs.length) {
    const data = await api("/api/runs");
    state.runs = data.runs || [];
    if (state.runs.length && !state.activeThreadId) state.activeThreadId = state.runs[0].thread_id;
    clear(sel);
    for (const r of state.runs) {
      sel.appendChild(el("option", { value: r.thread_id, text: `${r.thread_id} · ${r.regime} · ${r.eval_count} evals (${r.status})`, selected: r.thread_id === state.activeThreadId ? "selected" : null }));
    }
  }
  if (state.activeThreadId) sel.value = state.activeThreadId;

  if (!state.activeThreadId) {
    clear(host);
    host.appendChild(el("div", { class: "card empty", text: "No scan runs found in data/checkpoints.db yet. Open Run Lab to launch one." }));
    return;
  }
  await loadStory(state.activeThreadId);
}

async function loadStory(threadId) {
  const host = document.getElementById("view-story");
  clear(host);
  host.appendChild(el("div", { class: "empty", text: `Loading ${threadId}...` }));
  try {
    state.activeStory = await api(`/api/runs/${encodeURIComponent(threadId)}/story`);
    renderStoryContent();
  } catch (err) {
    clear(host);
    host.appendChild(el("div", { class: "card empty", text: `Failed to load story: ${err.message}` }));
  }
}

function renderStoryContent() {
  const host = document.getElementById("view-story");
  clear(host);
  const s = state.activeStory;
  if (!s) return;

  const pct = Math.round(((s.page_loads_used || 0) / (s.max_page_loads || 18)) * 100);
  const reg = s.market_regime || {};
  const stance = reg.stance || "UNKNOWN";
  const regSub = [
    reg.sub_regime ? `${reg.sub_regime}` : null,
    `Score: ${reg.score ?? "?"}`,
    reg.tape_1d ? `1D: ${reg.tape_1d}` : null,
    reg.structural_trend ? `Trend: ${reg.structural_trend}` : null,
  ].filter(Boolean).join(" · ");
  const ac = s.action_counts || {};
  const buyN = ac.buy ?? (s.proposed_actions || []).filter((p) => p.action === "ADD_TO_WATCHLIST" || p.action === "PRIORITY_WATCHLIST").length;
  const radarN = ac.radar ?? 0;
  const alertN = ac.alert ?? 0;
  const skipN = ac.skip ?? 0;
  host.appendChild(el("div", { class: "grid-4" }, [
    makeStat("Market Regime", stance, regSub),
    makeStat("Page Budget", `${s.page_loads_used} / ${s.max_page_loads}`, `${pct}% used`, pct, pct > 85 ? "warn" : "good"),
    makeStat("Evaluated", String((s.evaluations || []).length), `Attempt ${s.attempt} · ${s.selected_screener}`),
    makeStat("Buy / Radar / Alert / Skip", `${buyN} / ${radarN} / ${alertN} / ${skipN}`, s.dry_run ? "Dry-run · no watchlist writes" : (s.paused_at_executor ? "Awaiting y/n" : "Finished")),
  ]));

  // Zero-token Executive Brief card (deterministic summary + action table + ablation + bench strip)
  const briefKids = [
    el("div", { class: "between", style: "flex-wrap:wrap;gap:8px;" }, [
      el("div", { style: "font-weight:700;font-size:14px;", text: "Executive Brief (Deterministic · 0 Extra Tokens)" }),
      el("div", { class: "badges-row", style: "margin-top:0;" }, [
        el("span", { class: `badge ${buyN > 0 ? "green" : ""}`, text: `${buyN} Buy` }),
        el("span", { class: `badge ${radarN > 0 ? "amber" : ""}`, text: `${radarN} Radar` }),
        el("span", { class: `badge ${alertN > 0 ? "sky" : ""}`, text: `${alertN} Alert` }),
        el("span", { class: "badge", text: `${skipN} Skip` }),
      ]),
    ]),
  ];
  if (s.executive_takeaway) {
    briefKids.push(el("div", { style: "font-size:13px;line-height:1.45;", text: s.executive_takeaway }));
  }
  if ((s.evaluations || []).length && state.storyMode !== "table") {
    briefKids.push(buildEvalTable(s.evaluations || [], true));
  }
  const metaParts = [];
  if (s.playbook_preferred_screener || s.commander_selected_screener) {
    metaParts.push(`Ablation: Playbook=${s.playbook_preferred_screener || "—"} vs Commander=${s.commander_selected_screener || "—"}`);
  }
  if (s.router_note) metaParts.push(s.router_note);
  if (s.scan_quality) {
    metaParts.push(`Quality: LTP ${s.scan_quality.ltp_populated_pct ?? "?"}% · Sector ${s.scan_quality.sector_populated_pct ?? "?"}% · Triggers ${s.scan_quality.trigger_rule_pct ?? "?"}% · Flags ${s.scan_quality.verifier_flags_count ?? 0}`);
  }
  if (s.portfolio_configured === false) {
    metaParts.push("Portfolio caps unconfigured (set data/portfolio.json in Portfolio & Auth)");
  }
  if (metaParts.length) {
    briefKids.push(el("div", { class: "muted", style: "font-size:11.5px;line-height:1.5;", text: metaParts.join(" · ") }));
  }
  const benchSnap = s.bench_snapshot || [];
  if (benchSnap.length) {
    briefKids.push(el("div", { class: "badges-row", style: "margin-top:2px;flex-wrap:wrap;" }, [
      el("span", { class: "muted", style: "font-size:11.5px;align-self:center;", text: "Tracking Bench:" }),
      ...benchSnap.map((b) => el("button", {
        class: "ghost-btn",
        style: "padding:3px 8px;font-size:11.5px;",
        text: `${b.ticker}: ${b.bench_state} · ₹${b.last_ltp ?? "?"} (${b.last_eod_date || "?"})`,
        title: b.revisit_trigger || "",
        onclick: () => { state.activeTicker = b.ticker; switchView("dossier"); },
      })),
    ]));
  }
  host.appendChild(el("div", { class: "card stack", style: "margin-top:14px;gap:10px;" }, briefKids));

  const sysErrors = [];
  if (stance === "UNKNOWN") sysErrors.push("Market regime missing or failed to compute");
  if ((reg.missing_signals || []).length) sysErrors.push(`Missing regime signals: ${reg.missing_signals.join(", ")}`);
  if (s.llm_fallback_used) sysErrors.push("LLM fallback used (deterministic shortlist scoring)");
  if (s.auth_paused) sysErrors.push("Run paused for Trendlyne login / CAPTCHA");
  if (s.history_truncated) sysErrors.push("Checkpoint history reached limit (60) — earliest events may be omitted");
  const errBanner = renderErrorBanner(sysErrors, "Pipeline Warning / Error");
  if (errBanner) host.appendChild(errBanner);

  if (s.market_pulse_date && s.upstox_eod_date && s.market_pulse_date !== s.upstox_eod_date) {
    host.appendChild(el("div", { class: "gap-banner" }, [
      el("strong", { text: "Date Alignment Note: " }),
      document.createTextNode(`Trendlyne pulse is ${s.market_pulse_date}; Upstox completed EOD bars are ${s.upstox_eod_date}.`),
    ]));
  }

  if ((s.data_gaps || []).length) {
    host.appendChild(el("div", { class: "gap-banner" }, [
      el("strong", { text: "Honest Data Gaps: " }),
      document.createTextNode(s.data_gaps.join(" · ")),
    ]));
  }

  const plugins = s.approved_plugins_used || [];
  if (plugins.length) {
    host.appendChild(el("div", { class: "badges-row", style: "margin-top:12px;" }, [
      el("span", { class: "muted", style: "font-size:11.5px;align-self:center;", text: "Approved Plugins:" }),
      ...plugins.map((p) => el("span", {
        class: `badge ${p.status === "ok" ? "green" : p.status === "missing_columns" ? "amber" : "rose"}`,
        text: `${p.tool}: ${p.status}${p.status === "missing_columns" ? " (skipped)" : ` (${(p.top_tickers || []).length} hit)`}`,
      })),
    ]));
  }

  const fired = s.fired_radar_triggers || [];
  if (fired.length) {
    host.appendChild(el("div", { class: "gap-banner", style: "margin-top:12px;" }, [
      el("strong", { text: `Fired Radar Triggers (${fired.length}): ` }),
      document.createTextNode(fired.map((f) => `${f.ticker} (${(f.reasons || []).join(", ") || f.trigger})`).join(" · ")),
    ]));
  }

  if (state.storyMode === "table") {
    host.appendChild(buildEvalTable(s.evaluations || []));
  } else {
    const tl = el("div", { class: "timeline" });
    for (const ev of s.events || []) {
      tl.appendChild(buildStoryNode(ev));
    }
    host.appendChild(tl);
  }

  if (s.paused_at_executor) {
    host.appendChild(buildHitlCard(s));
  }
}

function buildStoryNode(ev) {
  if (ev.kind === "divider") {
    return el("div", { class: "divider", text: `${ev.title} (${(ev.badges || []).join(" · ")})` });
  }
  if (ev.kind === "note") {
    return el("div", { class: "note-line" }, [
      el("strong", { text: ev.speaker }),
      document.createTextNode(ev.message),
      ...(ev.badges || []).map((b) => el("span", { class: "badge", text: b })),
    ]);
  }
  if (ev.kind === "stock_card") {
    const e = ev.evaluation || {};
    const crit = ev.critic;
    const ver = ev.verification;
    const score = Number(e.conviction_score || 0);
    const cls = score >= 7 ? "stock-card" : score >= 5 ? "stock-card warn" : "stock-card skip";

    const cardKids = [
      el("div", { class: "between" }, [
        el("div", { class: "row" }, [
          el("button", {
            class: "ticker-link",
            text: e.ticker || ev.ticker,
            onclick: () => {
              state.activeTicker = e.ticker || ev.ticker;
              switchView("dossier");
            },
          }),
          e.stock_name ? el("span", { class: "muted", text: e.stock_name }) : null,
          el("span", { class: `badge ${badgeClassForAction(e.recommended_action)}`, text: e.recommended_action || "NO_ACTION" }),
          e.track ? el("span", { class: "badge sky", text: e.track }) : null,
          e.quality_grade ? el("span", { class: "badge", text: `${e.quality_grade}/${e.entry_timing || "?"}` }) : null,
        ]),
        el("div", { class: "row" }, [
          el("span", { class: "mono", style: "font-weight:700;", text: `${score}/10` }),
          ev.evidence_packet
            ? el("button", {
                class: "ghost-btn",
                style: "padding:4px 9px;font-size:11.5px;",
                text: "Evidence",
                onclick: () => openDrawer(`${ev.ticker} — Evidence Packet Seen by LLM`, ev.evidence_packet),
              })
            : null,
        ]),
      ]),
      el("div", { class: "bubble-msg", text: e.one_line_verdict || ev.message }),
      el("div", { class: "bull-bear" }, [
        el("div", { class: "mini-list" }, [
          el("h4", { text: "Bull Evidence" }),
          el("ul", {}, (e.bull_points || []).map((pt) => el("li", { text: pt }))),
        ]),
        el("div", { class: "mini-list" }, [
          el("h4", { text: "Bear Risks / Thesis Breakers" }),
          el("ul", {}, (e.bear_risks || []).map((pt) => el("li", { text: pt }))),
        ]),
      ]),
    ];

    if (e.quant_score != null) {
      const qCov = e.quant_coverage_pct != null ? `${e.quant_coverage_pct}% data` : "? data";
      cardKids.push(el("div", { class: "badges-row", style: "margin-top:8px;" }, [
        el("span", { class: `badge ${badgeClassForAction(e.quant_action)}`, text: `Quant (0 tok): ${e.quant_score}/10 · ${e.quant_action || "?"} (${qCov})` }),
        e.entry_zone ? el("span", { class: "badge", text: `Entry: ${e.entry_zone}` }) : null,
        e.invalidation_price != null ? el("span", { class: "badge", text: `Stop: ₹${e.invalidation_price}` }) : null,
        e.size_tier ? el("span", { class: `badge ${e.size_tier === "NONE" ? "rose" : "sky"}`, text: `Size: ${e.size_tier}${e.suggested_weight_pct != null ? ` ${e.suggested_weight_pct}%` : ""}${e.size_tier_cap ? ` [tier-cap ${e.size_tier_cap}]` : ""}` }) : null,
      ]));
    }
    if (e.revisit_trigger) {
      cardKids.push(el("div", { style: "margin-top:8px;font-size:12px;", class: "muted", text: `Revisit Trigger: ${e.revisit_trigger}` }));
    }
    if (crit || e.biggest_risk) {
      const cVerdict = String(crit?.entry_verdict || "");
      const cCls = cVerdict === "CONFIRM" ? "green" : cVerdict === "REJECT" ? "rose" : "amber";
      cardKids.push(el("div", { class: "critic-reply" }, [
        el("strong", { text: "Red-Team Critic: " }),
        document.createTextNode(crit?.biggest_risk || e.biggest_risk),
        cVerdict ? el("span", { class: `badge ${cCls}`, style: "margin-left:8px;", text: cVerdict }) : null,
      ]));
    }
    if (ver) {
      const hasDisc = (ver.discipline_warnings || []).length > 0;
      const flagged = !ver.passed || ver.action_downgraded || ver.dropped_unknown_ticker;
      const parts = [];
      if (ver.dropped_unknown_ticker) parts.push("dropped unknown ticker");
      if (ver.unverified_numbers?.length) parts.push(`unverified numbers: ${ver.unverified_numbers.join(", ")}`);
      if (ver.invalid_sources?.length) parts.push(`invalid sources: ${ver.invalid_sources.join(", ")}`);
      if (ver.contradictions?.length) parts.push(`contradictions: ${ver.contradictions.join("; ")}`);
      if (ver.gate_reasons?.length) parts.push(`gates: ${ver.gate_reasons.join(", ")}`);
      if (hasDisc) parts.push(`discipline warnings: ${ver.discipline_warnings.join("; ")}`);
      if (ver.action_downgraded) parts.push(`action capped → ${ver.final_action || "WAIT"}`);
      cardKids.push(el("div", {
        class: `guard-stamp ${flagged ? "flagged" : ""}`,
        text: (flagged || hasDisc)
          ? `Verifier Guard (0 tokens): ${parts.join(" · ") || "flagged"}`
          : "Verifier Guard (0 tokens): Numbers, sources & contradictions passed.",
      }));
    }
    return el("div", { class: cls }, cardKids);
  }

  return el("div", { class: "bubble", "data-role": ev.role || "system" }, [
    el("div", { class: "bubble-head" }, [
      el("span", { class: "speaker", text: ev.speaker }),
      ev.evidence_packet
        ? el("button", {
            class: "ghost-btn",
            style: "padding:3px 9px;font-size:11.5px;",
            text: "Inspect Packet",
            onclick: () => openDrawer(`${ev.speaker} — ${ev.title}`, ev.evidence_packet),
          })
        : null,
    ]),
    el("div", { class: "bubble-title", text: ev.title }),
    el("div", { class: "bubble-msg", text: ev.message }),
    (ev.badges || []).length
      ? el("div", { class: "badges-row" }, ev.badges.map((b) => el("span", { class: "badge", text: b })))
      : null,
  ]);
}

function buildEvalTable(evals, compact = false) {
  const wrap = el("div", { class: "table-wrap", style: compact ? "margin-top:4px;" : "margin-top:16px;" });
  const tbl = el("table");
  const headers = compact
    ? ["Ticker", "LLM (Quant)", "LTP", "Grade / Timing", "Action", "Trigger", "Stop", "Size"]
    : ["Ticker", "LLM", "Quant (0t)", "LTP", "Grade", "Size", "Track", "Action", "Trigger", "Stop", "Verdict"];
  tbl.appendChild(el("thead", {}, el("tr", {}, headers.map((h) => el("th", { text: h })))));
  const tb = el("tbody");
  for (const e of evals) {
    const qTxt = e.quant_score != null ? `${e.quant_score}/10 (${e.quant_coverage_pct ?? "?"}%)` : "—";
    const sTxt = e.size_tier ? `${e.size_tier}${e.suggested_weight_pct != null && e.size_tier !== "NONE" ? ` ${e.suggested_weight_pct}%` : ""}` : "—";
    const ltpTxt = e.ltp != null ? `₹${Number(e.ltp).toLocaleString("en-IN", { maximumFractionDigits: 2 })}` : "—";
    const stopTxt = e.invalidation_price != null ? `₹${e.invalidation_price}` : "—";
    const trigTxt = e.revisit_trigger || e.entry_zone || "—";
    const tickerCell = el("td", {}, el("button", { class: "ticker-link", style: "font-size:13px;", text: e.ticker, onclick: () => { state.activeTicker = e.ticker; switchView("dossier"); } }));
    const cells = compact
      ? [
          tickerCell,
          el("td", { class: "mono", style: "white-space:nowrap;", text: `${e.conviction_score ?? "?"}/10${e.quant_score != null ? ` (${e.quant_score}/10)` : ""}` }),
          el("td", { class: "mono", style: "white-space:nowrap;", text: ltpTxt }),
          el("td", { class: "mono", style: "white-space:nowrap;", text: `${e.quality_grade || "?"}/${e.entry_timing || "?"}` }),
          el("td", {}, el("span", { class: `badge ${badgeClassForAction(e.recommended_action)}`, text: e.recommended_action || "" })),
          el("td", { style: "font-size:12px;", text: trigTxt }),
          el("td", { class: "mono", style: "white-space:nowrap;", text: stopTxt }),
          el("td", {}, el("span", { class: `badge ${e.size_tier === "NONE" ? "rose" : "sky"}`, text: sTxt })),
        ]
      : [
          tickerCell,
          el("td", { class: "mono", text: `${e.conviction_score ?? "?"}/10` }),
          el("td", { class: "mono", text: qTxt }),
          el("td", { class: "mono", style: "white-space:nowrap;", text: ltpTxt }),
          el("td", { class: "mono", text: `${e.quality_grade || "?"}/${e.entry_timing || "?"}` }),
          el("td", { class: "mono", text: sTxt }),
          el("td", { text: e.track || "" }),
          el("td", {}, el("span", { class: `badge ${badgeClassForAction(e.recommended_action)}`, text: e.recommended_action || "" })),
          el("td", { style: "font-size:12px;", text: trigTxt }),
          el("td", { class: "mono", style: "white-space:nowrap;", text: stopTxt }),
          el("td", { text: e.one_line_verdict || "" }),
        ];
    tb.appendChild(el("tr", {}, cells));
  }
  tbl.appendChild(tb);
  wrap.appendChild(tbl);
  return wrap;
}

function buildHitlCard(story) {
  const props = story.proposed_actions || [];
  const ac = story.action_counts || {};
  const buyN = ac.buy ?? props.filter((p) => p.action === "ADD_TO_WATCHLIST" || p.action === "PRIORITY_WATCHLIST").length;
  const radarN = ac.radar ?? props.filter((p) => p.action === "TRACK_WAIT_FOR_ENTRY").length;
  const card = el("div", { class: "hitl-card" }, [
    el("div", { class: "between" }, [
      el("div", {}, [
        el("div", { style: "font-weight:700;font-size:15px;", text: "Human Approval Required (HITL Gate)" }),
        el("div", { class: "muted", text: `Thread ${story.thread_id} paused before executor · ${buyN} buy call(s), ${radarN} Wait-for-Entry Radar · dry_run=${story.dry_run}` }),
      ]),
      el("div", { class: "row" }, [
        el("button", {
          class: "danger-btn",
          text: "Decline (0 Mutations)",
          onclick: () => submitDecision(story.thread_id, "decline"),
        }),
        el("button", {
          class: "ok-btn",
          text: story.dry_run ? "Approve Dry-Run Execution" : "Approve & Execute Watchlist Adds",
          onclick: () => submitDecision(story.thread_id, "approve"),
        }),
      ]),
    ]),
  ]);
  if (props.length) {
    card.appendChild(el("div", { class: "badges-row", style: "margin-top:12px;" }, props.map((p) =>
      el("span", { class: "badge sky", text: `${p.ticker} (${p.conviction_score}/10) → ${p.watchlist}` })
    )));
  }
  return card;
}

async function submitDecision(threadId, decision) {
  const verb = decision === "approve" ? "EXECUTE" : "DECLINE";
  if (!window.confirm(`Confirm ${verb} for paused run '${threadId}'?`)) return;
  try {
    const res = await api(`/api/runs/${encodeURIComponent(threadId)}/decision`, {
      method: "POST",
      body: JSON.stringify({ decision, confirm: true }),
    });
    toast(`Run ${threadId}: ${res.status}`, "ok");
    await loadStory(threadId);
  } catch (err) {
    toast(`Decision failed: ${err.message}`, "err");
  }
}

// ---------------------------------------------------------------------------
// 1B. RECOMMENDED STOCKS VIEW (Deduplicated Shortlist)
// ---------------------------------------------------------------------------
const shortlistFilter = { track: "all", hideFalling: false };

async function renderShortlistView() {
  const host = document.getElementById("view-shortlist");
  const actions = document.getElementById("topbar-actions");
  clear(actions);
  const trSel = el("select", {
    onchange: (e) => { shortlistFilter.track = e.target.value; renderShortlistView(); },
  }, ["all", "long_term", "swing"].map((v) =>
    el("option", { value: v, text: v === "all" ? "Track: All" : v, selected: shortlistFilter.track === v ? "selected" : null })
  ));
  const fkChk = el("input", {
    type: "checkbox",
    checked: shortlistFilter.hideFalling ? "checked" : null,
    onchange: (e) => { shortlistFilter.hideFalling = e.target.checked; renderShortlistView(); },
  });
  actions.appendChild(trSel);
  actions.appendChild(el("label", { class: "row", style: "font-size:12.5px;color:var(--muted);" }, [fkChk, document.createTextNode("Hide Falling Knives")]));
  actions.appendChild(el("button", { class: "ghost-btn", text: "Refresh", onclick: renderShortlistView }));

  clear(host);
  let data;
  try {
    data = await api("/api/shortlist");
  } catch (err) {
    host.appendChild(el("div", { class: "card empty", text: `Failed to load shortlist: ${err.message}` }));
    return;
  }
  const applyF = (arr) => (arr || []).filter((x) => {
    if (shortlistFilter.track !== "all" && x.track !== shortlistFilter.track) return false;
    if (shortlistFilter.hideFalling && x.entry_timing === "FALLING_KNIFE") return false;
    return true;
  });

  const prio = applyF(data.buckets?.priority);
  const radar = applyF(data.buckets?.radar);
  const alert = applyF(data.buckets?.alert);

  const sErr = renderErrorBanner(data.errors, "Shortlist Error");
  if (sErr) host.appendChild(sErr);
  host.appendChild(el("div", { class: "grid-3" }, [
    makeStat("Priority / Ready Now", String(prio.length), prio.length ? "Cleared all hard gates" : "0 ready — system refuses to force buys"),
    makeStat("Radar (Wait For Entry)", String(radar.length), "AI_Research_Radar triggers"),
    makeStat("Alert Only / Watch", String(alert.length), "Monitor for stabilization or catalyst"),
  ]));

  const renderGroup = (title, items, emptyText) => {
    host.appendChild(el("h3", { style: "margin:20px 0 8px;font-size:14px;", text: `${title} (${items.length})` }));
    if (!items.length) {
      host.appendChild(el("div", { class: "card empty", text: emptyText }));
      return;
    }
    const grid = el("div", { class: "section-grid" });
    for (const s of items) {
      grid.appendChild(el("div", { class: `card stack`, style: "gap:8px;" }, [
        el("div", { class: "between" }, [
          el("div", { class: "row" }, [
            el("button", {
              class: "ticker-link",
              text: s.ticker,
              onclick: () => { state.activeTicker = s.ticker; switchView("dossier"); },
            }),
            s.stock_name ? el("span", { class: "muted", style: "font-size:12px;", text: s.stock_name }) : null,
          ]),
          el("span", { class: "mono", style: "font-weight:700;", text: `${s.conviction_score ?? "?"}/10` }),
        ]),
        el("div", { class: "badges-row", style: "margin-top:0;" }, [
          el("span", { class: `badge ${badgeClassForAction(s.action)}`, text: s.action }),
          el("span", { class: "badge sky", text: s.track || "?" }),
          el("span", { class: "badge", text: `${s.quality_grade || "?"}/${s.entry_timing || "?"}` }),
          el("span", { class: "badge", text: s.user_decision || "pending" }),
        ]),
        el("div", { style: "font-size:12.5px;", text: s.thesis || "" }),
        s.ltp_at_call != null || s.revisit_trigger
          ? el("div", { class: "muted", style: "font-size:12px;", text: [s.ltp_at_call != null ? `LTP @ call: ₹${Number(s.ltp_at_call).toLocaleString("en-IN", { maximumFractionDigits: 2 })}` : null, s.revisit_trigger ? `Trigger: ${s.revisit_trigger}` : null].filter(Boolean).join(" · ") })
          : null,
        s.biggest_risk
          ? el("div", { class: "critic-reply", style: "margin-top:2px;padding:7px 10px;", text: `Critic Risk: ${s.biggest_risk}` })
          : null,
      ]));
    }
    host.appendChild(grid);
  };

  renderGroup("Priority / Actionable Watchlist", prio, "0 immediate Priority buys right now. Run a live scan on momentum_breakout or smart_money in Run Lab to check active uptrends.");
  renderGroup("Radar — Wait For Entry", radar, "No Radar candidates match your filter.");
  renderGroup("Alert Only — Watchlist Candidates", alert, "No Alert Only candidates match your filter.");
}

// ---------------------------------------------------------------------------
// 2. STOCK DOSSIER VIEW
// ---------------------------------------------------------------------------
async function renderDossierView(ticker) {
  const host = document.getElementById("view-dossier");
  const actions = document.getElementById("topbar-actions");
  clear(actions);

  if (!state.tickers.length) {
    const res = await api("/api/stocks");
    state.tickers = res.tickers || [];
  }
  const input = el("input", { type: "search", placeholder: "Ticker (e.g. INFY, HINDZINC)", value: ticker || state.activeTicker || "" });
  const dHzSel = el("select", {}, [
    el("option", { value: "long_term", text: "Long-Term" }),
    el("option", { value: "positional_1m", text: "1-3M Positional" }),
    el("option", { value: "swing_1w", text: "1-Week Swing" }),
  ]);
  const goBtn = el("button", {
    class: "ghost-btn",
    text: "Load Dossier",
    onclick: () => {
      const sym = input.value.trim().toUpperCase();
      if (sym) {
        state.activeTicker = sym;
        loadDossier(sym);
      }
    },
  });
  const researchBtn = el("button", {
    class: "btn",
    text: "Research This Stock",
    onclick: async () => {
      const sym = input.value.trim().toUpperCase();
      if (!sym) return toast("Enter a ticker first", "warn");
      researchBtn.disabled = true;
      researchBtn.textContent = `Researching ${sym}...`;
      try {
        const res = await api(`/api/stocks/${encodeURIComponent(sym)}/research`, {
          method: "POST",
          body: JSON.stringify({ horizon: dHzSel.value, use_llm: true, confirm: true }),
        });
        toast(`${sym}: ${res.evaluation?.conviction_score ?? "?"}/10 (${res.evaluation?.recommended_action || "done"})`, "ok");
        openDrawer(`${sym} — Deep Research (${res.horizon})`, res.markdown || res);
        state.activeTicker = sym;
        if (!state.tickers.includes(sym)) state.tickers.unshift(sym);
        loadDossier(sym);
      } catch (e) {
        toast(`Research failed: ${e.message}`, "err");
      } finally {
        researchBtn.disabled = false;
        researchBtn.textContent = "Research This Stock";
      }
    },
  });
  input.addEventListener("keydown", (e) => { if (e.key === "Enter") goBtn.click(); });
  actions.appendChild(input);
  actions.appendChild(goBtn);
  actions.appendChild(dHzSel);
  actions.appendChild(researchBtn);

  const pickDefault = state.tickers.find((t) => !/^\d+$/.test(t)) || state.tickers[0] || "";
  const sym = (ticker || state.activeTicker || pickDefault).toUpperCase();
  state.activeTicker = sym;
  input.value = sym;
  if (sym) {
    await loadDossier(sym);
  } else {
    host.appendChild(el("div", { class: "empty", text: "No researched tickers yet. Run a scan first." }));
  }
}

async function loadDossier(sym) {
  const host = document.getElementById("view-dossier");
  clear(host);
  const alphaFirst = [...state.tickers].sort((a, b) => {
    const aNum = /^\d+$/.test(a) ? 1 : 0;
    const bNum = /^\d+$/.test(b) ? 1 : 0;
    return aNum - bNum || a.localeCompare(b);
  });
  const chipKids = alphaFirst.slice(0, 18).map((t) =>
    el("button", {
      class: `badge ${t === sym ? "sky" : ""}`,
      style: "cursor:pointer;",
      text: t,
      onclick: () => { state.activeTicker = t; renderDossierView(t); },
    })
  );
  if (alphaFirst.length > 18) {
    chipKids.push(el("span", { class: "muted", style: "font-size:11.5px;align-self:center;", text: `+${alphaFirst.length - 18} more (use search above)` }));
  }
  host.appendChild(el("div", { class: "badges-row", style: "margin-bottom:14px;" }, chipKids));

  let d;
  try {
    d = await api(`/api/stocks/${encodeURIComponent(sym)}`);
  } catch (err) {
    host.appendChild(el("div", { class: "card empty", text: err.message }));
    return;
  }

  const dErr = renderErrorBanner(d.errors, "Dossier Data Error");
  if (dErr) host.appendChild(dErr);

  const tech = d.technicals || {};
  const pf = d.portfolio_context || {};
  host.appendChild(el("div", { class: "grid-4" }, [
    makeStat("Ticker", d.ticker, d.csv_source ? `${d.csv_source}${d.csv_mtime ? ` (${d.csv_mtime.replace("T", " ")})` : ""}` : "No recent CSV row"),
    makeStat("Upstox LTP", tech.ltp != null ? `₹${tech.ltp}` : "—", tech.as_of || "Not cached"),
    makeStat("Swing Signal", tech.swing_signal || "—", tech.rsi_14 != null ? `RSI ${tech.rsi_14} · Vol20d ${tech.vol_ratio_20d ?? "?"}x` : ""),
    makeStat("Portfolio Book", pf.portfolio_configured ? (pf.already_held ? `HELD ${pf.current_weight_pct ?? "?"}%` : "NOT HELD") : "NOT SET", pf.portfolio_configured && pf.sector_room_pct != null ? `Sector room ${pf.sector_room_pct}% · Cash ${pf.deployable_cash_pct ?? "?"}%` : "Copy portfolio.example.json -> data/portfolio.json"),
  ]));

  const dpa = d.portfolio_analytics || {};
  const dpos = dpa.position;
  const dthesis = dpa.thesis;
  if (dpos || (dpa.portfolio && dpa.portfolio.in_portfolio)) {
    const pos = dpos || {};
    const thr = dthesis || {};
    const bm = dpa.benchmark || {};
    const trackedQty = Number(pos.qty || 0);
    const trimDossierBtn = trackedQty > 0 ? el("button", {
      class: "ghost-btn",
      style: "padding:4px 8px;font-size:11px;",
      title: "Paper ledger only — no broker order",
      text: "Trim",
      onclick: async () => {
        const rawPct = window.prompt(`Trim percent for ${d.ticker}:`, "25");
        if (rawPct === null) return;
        const pct = Number(rawPct);
        if (!Number.isFinite(pct) || pct <= 0 || pct > 100) return toast("Invalid trim percent", "err");
        const rawPx = window.prompt(`Trim price for ${d.ticker}:`, String(pos.last_ltp ?? ""));
        if (rawPx === null) return;
        const px = Number(rawPx);
        if (!Number.isFinite(px) || px <= 0) return toast("Invalid price", "err");
        try {
          await api(`/api/bench/${encodeURIComponent(d.ticker)}/action`, {
            method: "POST",
            body: JSON.stringify({ action: "trim", trim_pct: pct, price: px, rule_key: "manual_trim", confirm: true }),
          });
          toast(`Trimmed ${d.ticker}`, "ok");
          loadDossier(d.ticker);
        } catch (e) { toast(e.message, "err"); }
      },
    }) : null;
    const exitDossierBtn = trackedQty > 0 ? el("button", {
      class: "danger-btn",
      style: "padding:4px 8px;font-size:11px;",
      title: "Paper ledger only — no broker order",
      text: "Exit",
      onclick: async () => {
        const rawPx = window.prompt(`Exit price for ${d.ticker}:`, String(pos.last_ltp ?? ""));
        if (rawPx === null) return;
        const px = Number(rawPx);
        if (!Number.isFinite(px) || px <= 0) return toast("Invalid price", "err");
        try {
          await api(`/api/bench/${encodeURIComponent(d.ticker)}/action`, {
            method: "POST",
            body: JSON.stringify({ action: "sell", price: px, confirm: true }),
          });
          toast(`Exited ${d.ticker}`, "ok");
          loadDossier(d.ticker);
        } catch (e) { toast(e.message, "err"); }
      },
    }) : null;
    host.appendChild(el("div", { class: "card", style: "margin-top:12px;" }, [
      el("div", { class: "between" }, [
        el("strong", { text: "Portfolio Position & Thesis P&L" }),
        el("div", { class: "row" }, [
          dpos && dpos.track_mode === "real" ? el("span", { class: "badge amber", text: "REAL" }) : el("span", { class: "badge", text: dpos ? "PAPER" : "PORTFOLIO ONLY" }),
          trimDossierBtn,
          exitDossierBtn,
        ].filter(Boolean)),
      ]),
      el("div", { class: "grid-4", style: "margin-top:8px;" }, [
        makeStat("Qty / Avg Cost", `${pos.qty ?? "—"} / ${pos.avg_cost != null ? `₹${pos.avg_cost}` : "—"}`, `LTP ${pos.last_ltp != null ? `₹${pos.last_ltp}` : "—"} (${pos.ltp_source || "missing"})`),
        makeStat("Unrealized / Realized", `${fmtInr(pos.unrealized_pnl_inr)} / ${fmtInr(pos.realized_pnl_inr)}`, `basis ${pos.pnl_basis || "—"}`),
        makeStat("Return vs NIFTY 500 proxy", fmtPctSigned(pos.pnl_pct), `proxy ${fmtPctSigned(pos.benchmark_ret_pct)} · α ${fmtPctSigned(pos.alpha_vs_nifty500_proxy_pct)}`),
        makeStat("Thesis / EV", thr.thesis_status || pos.thesis_status || "—", thr.ev_status === "OK" ? `${fmtPctSigned(thr.expected_return_pct)} (${thr.ev_confidence || "EV"})` : (thr.ev_status || "INCOMPLETE")),
      ]),
      el("div", { class: "muted", style: "font-size:11.5px;margin-top:6px;", text: `${bm.warning || "NIFTY 500 price-index proxy; not official TRI."}${dpa.as_of ? ` · as of ${dpa.as_of}` : ""}` }),
      (pos.flags || []).length ? el("div", { class: "badges-row", style: "margin-top:6px;" }, (pos.flags || []).map((f) => el("span", { class: "badge amber", text: String(f) }))) : null,
    ].filter(Boolean)));
  } else {
    host.appendChild(el("div", { class: "card", style: "margin-top:12px;" }, el("div", { class: "muted", text: "Not in paper book or portfolio.json (no P&L shown)." })));
  }

  if ((d.candles || []).length >= 5) {
    host.appendChild(buildSparklineCard(d.ticker, d.candles));
  }

  if (d.csv_row && typeof d.csv_row === "object") {
    const skipKeys = new Set(["Sl No", "NSE Code", "BSE Code", "ISIN", "Stock"]);
    const items = [];
    for (const [k, val] of Object.entries(d.csv_row)) {
      if (skipKeys.has(k)) continue;
      if (val !== null && val !== undefined && String(val).trim() !== "") {
        items.push(el("div", { class: "stat-card" }, [
          el("div", { class: "stat-label", text: k }),
          el("div", { class: "stat-value", style: "font-size:15px;", text: String(val) }),
        ]));
      }
    }
    if (items.length) {
      host.appendChild(el("h3", { style: "margin:18px 0 8px;font-size:14px;", text: `Screener Fundamentals (${d.csv_source || "CSV"})` }));
      host.appendChild(el("div", { class: "grid-4" }, items));
    }
  }

  const secEntries = Object.entries(d.sections || {});
  if (secEntries.length) {
    host.appendChild(el("h3", { style: "margin:18px 0 8px;font-size:14px;", text: "Cached Trendlyne Section Reads" }));
    const grid = el("div", { class: "section-grid" });
    for (const [secName, payload] of secEntries) {
      const kids = [
        el("div", { class: "between" }, [
          el("span", { class: "speaker", text: secName }),
          el("button", {
            class: "ghost-btn",
            style: "padding:2px 8px;font-size:11px;",
            text: "Raw JSON",
            onclick: () => openDrawer(`${d.ticker} · ${secName}`, payload),
          }),
        ]),
        el("div", { class: "bubble-msg", style: "font-size:12.5px;", text: payload.summary || "Loaded" }),
      ];
      if (secName === "monthly_mf" && payload.top_buyer_is_arbitrage) {
        kids.push(el("div", { class: "badge amber", style: "margin-top:8px;", text: `Arbitrage noise filtered (${payload.arbitrage_funds_in_top_rows || 0})` }));
      }
      grid.appendChild(el("div", { class: "card" }, kids));
    }
    host.appendChild(grid);
  }

  if (d.filings) {
    host.appendChild(el("h3", { style: "margin:18px 0 8px;font-size:14px;", text: `BSE/NSE Corporate Announcements (${d.filings.source || "?"})` }));
    const list = (d.filings.filings || []).map((f) => el("li", { text: `[${f.category} ${f.date}] ${f.headline}` }));
    host.appendChild(el("div", { class: "card" }, [
      list.length ? el("ul", { style: "margin:0;padding-left:18px;font-size:12.5px;" }, list) : el("div", { class: "muted", text: d.filings.summary || "None" }),
    ]));
  }

  if ((d.journal_history || []).length) {
    host.appendChild(el("h3", { style: "margin:18px 0 8px;font-size:14px;", text: "Past Journal Verdicts" }));
    const wrap = el("div", { class: "table-wrap" });
    const tb = el("tbody");
    for (const j of d.journal_history) {
      tb.appendChild(el("tr", {}, [
        el("td", { class: "mono nowrap", text: String(j.run_date || "").slice(0, 10) }),
        el("td", { class: "mono nowrap", text: `${j.conviction_score ?? "?"}/10` }),
        el("td", {}, el("span", { class: `badge ${badgeClassForAction(j.action)}`, text: j.action })),
        el("td", { text: j.thesis || "" }),
        el("td", { class: "muted", text: j.revisit_trigger || "" }),
      ]));
    }
    wrap.appendChild(el("table", {}, [
      el("thead", {}, el("tr", {}, ["Date", "Score", "Action", "Thesis", "Revisit Trigger"].map((h) => el("th", { text: h })))),
      tb,
    ]));
    host.appendChild(wrap);
  }
  const thesisHost = el("div", { style: "margin-top:14px;" });
  host.appendChild(thesisHost);
  try {
    const td = await api(`/api/theses?ticker=${encodeURIComponent(sym)}`);
    const list = td.theses || [];
    if (!list.length) {
      thesisHost.appendChild(el("div", { class: "card empty", text: `No thesis linked yet for ${sym}.` }));
    } else {
      const t = list[0];
      const ev = t.ev || {};
      const pos = t.position || {};
      thesisHost.appendChild(el("div", { class: "card" }, [
        el("div", { class: "between" }, [
          el("strong", { text: `Thesis - ${t.ticker} (${t.status})` }),
          el("span", { class: `badge ${badgeClassForThesisStatus(t.status)}`, text: t.verification_status || "UNVERIFIED" }),
        ]),
        el("div", { style: "margin-top:6px;", text: t.key_thesis || "" }),
        el("div", { class: "muted", style: "font-size:12px;margin-top:4px;", text: t.variant_perception || "" }),
        el("div", { class: "badges-row" }, [
          el("span", { class: "badge sky", text: `EV ${ev.status === "INCOMPLETE" ? "unavailable (INCOMPLETE)" : `${ev.ev_return_pct ?? "-"}% / excess ${ev.ev_excess_pct ?? "-"}%`}` }),
          el("span", { class: "badge", text: `conf ${ev.ev_confidence || "-"}` }),
          pos.tracked ? el("span", { class: "badge", text: `qty ${pos.qty ?? "-"} | P&L ${pos.pnl_pct ?? "-"}%` }) : el("span", { class: "badge", text: "no tracked position" }),
          ...((t.suggestions || []).map((s) => el("span", { class: "badge rose", text: `${s.action} ${s.rule_key || ""}` }))),
        ]),
      ]));
    }
  } catch (e) {
    thesisHost.appendChild(el("div", { class: "card", text: `Thesis summary unavailable: ${e.message}` }));
  }
}

function buildSparklineCard(ticker, candles) {
  const w = 820, h = 150, pad = 16;
  const closes = candles.map((c) => Number(c.close));
  const min = Math.min(...closes);
  const max = Math.max(...closes);
  const span = max - min || 1;
  const pts = closes.map((val, i) => {
    const x = pad + (i / (closes.length - 1)) * (w - pad * 2);
    const y = h - pad - ((val - min) / span) * (h - pad * 2);
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  }).join(" ");

  const svgNS = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(svgNS, "svg");
  svg.setAttribute("viewBox", `0 0 ${w} ${h}`);
  svg.setAttribute("style", "width:100%;height:150px;display:block;");
  const poly = document.createElementNS(svgNS, "polyline");
  poly.setAttribute("fill", "none");
  poly.setAttribute("stroke", closes[closes.length - 1] >= closes[0] ? "#34d399" : "#fb7185");
  poly.setAttribute("stroke-width", "2.2");
  poly.setAttribute("points", pts);
  svg.appendChild(poly);

  return el("div", { class: "spark-box", style: "margin-top:14px;" }, [
    el("div", { class: "between", style: "margin-bottom:6px;" }, [
      el("span", { class: "speaker", text: `${ticker} — Last ${candles.length} Daily Closes (Upstox V3 Cache)` }),
      el("span", { class: "mono muted", style: "font-size:11.5px;", text: `Low ₹${min.toFixed(1)} · High ₹${max.toFixed(1)}` }),
    ]),
    svg,
  ]);
}

// ---------------------------------------------------------------------------
// 2a. TRACKING BENCH VIEW (Persistent Lifecycle — zero innerHTML)
// ---------------------------------------------------------------------------
const benchFilter = { state: "", includeArchived: false };

function badgeClassForBenchState(st) {
  if (st === "ENTRY_READY" || st === "HOLDING") return "green";
  if (st === "PULLBACK_ZONE" || st === "PROFIT_REVIEW") return "sky";
  if (st === "EXIT_REVIEW" || st === "STALE_REVIEW") return "rose";
  return "amber";
}

function badgeClassForThesisStatus(st) {
  if (st === "ON_TRACK" || st === "ACTIVE") return "green";
  if (st === "WATCH") return "amber";
  if (st === "TRIM") return "sky";
  if (st === "EXIT" || st === "THESIS_BROKEN" || st === "TIME_STOP" || st === "ROTATE") return "rose";
  return "amber";
}

async function renderBenchView() {
  const host = document.getElementById("view-bench");
  clear(host);
  host.appendChild(el("div", { class: "muted", text: "Loading Tracking Bench..." }));
  let data;
  try {
    const qs = new URLSearchParams();
    if (benchFilter.state) qs.set("state", benchFilter.state);
    if (benchFilter.includeArchived) qs.set("include_archived", "true");
    data = await api(`/api/bench?${qs.toString()}`);
  } catch (err) {
    clear(host);
    host.appendChild(el("div", { class: "card", text: `Error: ${err.message}` }));
    return;
  }
  clear(host);

  const counts = data.counts || {};
  const lastChk = data.last_check_at ? String(data.last_check_at).slice(0, 16).replace("T", " ") : "never";
  host.appendChild(el("div", { class: "grid-4" }, [
    makeStat("Active Bench", `${data.total_active || 0} / ${data.cap || 40}`, `Last check: ${lastChk}`),
    makeStat("Entry Ready", String(counts.ENTRY_READY || 0), `${data.custom_triggers_fired || 0} custom trigger(s) fired`),
    makeStat("Pullback / Wait", `${counts.PULLBACK_ZONE || 0} / ${counts.WAIT_FOR_ENTRY || 0}`, "near 50DMA / awaiting setup"),
    makeStat("Data Issues", String(data.issue_count || 0), `Holding ${counts.HOLDING || 0} · Exit Rev ${counts.EXIT_REVIEW || 0}`, data.issue_count > 0 ? Math.min(100, Math.round((data.issue_count / Math.max(1, data.total_active || 1)) * 100)) : 0, data.issue_count > 0 ? "warn" : "good"),
  ]));
  const benchErr = renderErrorBanner(data.errors, "Bench Error");
  if (benchErr) host.appendChild(benchErr);

  const psBench = data.proven_signals || null;
  if (psBench && (psBench.total || 0) > 0) {
    const psc = psBench.counts || {};
    const topMlv = (psBench.top_mom_lv || []).slice(0, 6);
    const psKids = [
      el("div", { class: "between" }, [
        el("strong", { text: "Proven Research Signals (Cached EOD)" }),
        el("span", { class: "badge", text: `${psBench.covered || 0}/${psBench.total || 0} cached · ${psBench.ranked_count || 0} ranked` }),
      ]),
      el("div", { class: "grid-4", style: "margin-top:8px;" }, [
        makeStat("PB 52WH 10–20%", String(psc.pb_52wh_10_20 || 0), `${psc.pb_rsi_oversold || 0} with RSI<42 · >200DMA`),
        makeStat("MOM+LowVol 12M Top 15", String(psc.mom_lv_top15 || 0), "50/50 risk-adj mom + low vol"),
        makeStat("RAM High (≥0.8)", String(psc.ram_high || 0), "6M/12M risk-adj momentum"),
        makeStat("Dip ≥ 10% (52WH)", String(psc.dip_10_pct || 0), "pullback off 52W high"),
      ]),
    ];
    if (topMlv.length) {
      psKids.push(el("div", { class: "badges-row", style: "margin-top:8px;" }, [
        el("span", { class: "muted", style: "font-size:11.5px;align-self:center;", text: "Top MOM+LV:" }),
        ...topMlv.map((item) => el("button", {
          class: "badge sky",
          style: "cursor:pointer;border:none;",
          text: `#${item.rank} ${item.ticker} (${item.mom_lv_score >= 0 ? "+" : ""}${Number(item.mom_lv_score).toFixed(2)})`,
          onclick: () => { state.activeTicker = item.ticker; switchView("dossier"); },
        })),
      ]));
    }
    if (psBench.evidence_note) {
      psKids.push(el("div", { class: "muted", style: "font-size:11px;margin-top:6px;", text: psBench.evidence_note }));
    }
    host.appendChild(el("div", { class: "card", style: "margin-top:12px;" }, psKids));
  }
  if ((data.issue_count || 0) > 0 || (data.custom_triggers_fired || 0) > 0) {
    const notes = [];
    if (data.issue_count > 0) notes.push(`${data.issue_count} ticker(s) have non-OK data status (unmapped NSE symbol or BSE-only numeric code).`);
    if (data.custom_triggers_fired > 0) notes.push(`${data.custom_triggers_fired} ticker(s) hit a CUSTOM_TRIGGER_FIRED condition.`);
    host.appendChild(el("div", { class: "gap-banner", style: "margin-top:12px;" }, [
      el("strong", { text: "Bench Alerts: " }),
      document.createTextNode(notes.join(" · ")),
    ]));
  }

  const pa = data.portfolio_analytics || null;
  if (pa && pa.paper_book) {
    const pb = pa.paper_book || {};
    const pm = pa.portfolio || {};
    const bm = pa.benchmark || {};
    const equityTxt = pb.pricing_complete === false ? "INCOMPLETE" : fmtInr(pb.open_market_value_inr);
    const eqSub = pb.pricing_complete === false
      ? `Missing price: ${(pb.unpriced_tickers || []).join(", ") || "unknown"}`
      : `Cost basis ${fmtInr(pb.open_cost_basis_inr)} · ${pb.open_positions || 0} open`;
    const retTxt = pb.alpha_pct == null ? "INCOMPLETE" : fmtPctSigned(pb.alpha_pct);
    const retSub = pb.return_pct == null ? (bm.source === "unavailable" ? "Benchmark unavailable" : "Missing price/cost") : `Book ${fmtPctSigned(pb.return_pct)} vs proxy ${fmtPctSigned(pb.bench_ret_pct)}`;
    const heatTxt = pm.open_heat_pct == null ? "INCOMPLETE" : `${pm.open_heat_pct}% / ${pm.max_portfolio_heat_pct ?? "-"}%`;
    const heatSub = `Scenario heat: ${pm.scenario_heat_pct != null ? `${pm.scenario_heat_pct}%` : (pm.scenario_heat_status || "INCOMPLETE")} · Expected return: ${pm.expected_return_status === "OK" ? fmtPctSigned(pm.expected_return_pct) : (pm.expected_return_status || "INCOMPLETE")}`;
    const paKids = [
      el("div", { class: "between" }, [
        el("strong", { text: "Paper Portfolio (tracked ledger)" }),
        el("span", { class: "badge", text: `${pa.status || "INCOMPLETE"} · paper only` }),
      ]),
      el("div", { class: "grid-4", style: "margin-top:8px;" }, [
        makeStat("Paper Book Equity", equityTxt, eqSub),
        makeStat("Unrealized / Realized", `${fmtInr(pb.unrealized_pnl_inr)} / ${fmtInr(pb.realized_pnl_inr)}`, `basis: ${pb.realized_basis || "-"}`),
        makeStat("Return vs NIFTY 500 proxy", retTxt, retSub),
        makeStat("Heat & Expected Return", heatTxt, heatSub),
      ]),
      el("div", { class: "muted", style: "font-size:11.5px;margin-top:6px;", text: bm.warning || "NIFTY 500 price-index proxy; not official TRI." }),
    ];
    if ((pa.real_book_excluded || {}).positions_count > 0) {
      paKids.push(el("div", { class: "badge amber", style: "margin-top:6px;", text: `${pa.real_book_excluded.positions_count} real-book position(s) excluded from paper totals` }));
    }
    if (bm.source === "unavailable") {
      paKids.push(el("div", { class: "badge amber", style: "margin-top:6px;", text: "BENCHMARK UNAVAILABLE" }));
    }
    if ((pm.cap_breaches || []).length) {
      paKids.push(el("div", { class: "badges-row", style: "margin-top:6px;" }, pm.cap_breaches.slice(0, 8).map((b) => el("span", { class: "badge rose", text: `${b.kind} ${b.key}: ${b.value}% > ${b.cap}%` }))));
    }
    if ((pb.flags || []).length) {
      paKids.push(el("div", { class: "badges-row", style: "margin-top:6px;" }, pb.flags.slice(0, 10).map((f) => el("span", { class: "badge amber", text: String(f) }))));
    }
    host.appendChild(el("div", { class: "card", style: "margin-top:12px;" }, paKids));

    const thRows = pa.theses || [];
    if (thRows.length) {
      const thTb = el("tbody");
      for (const tr of thRows) {
        thTb.appendChild(el("tr", {}, [
          el("td", { class: "mono nowrap", text: String(tr.thesis_id || "").slice(0, 18) }),
          el("td", { class: "mono", text: (tr.tickers || []).join(", ") }),
          el("td", {}, el("span", { class: `badge ${badgeClassForThesisStatus(tr.thesis_status)}`, text: tr.thesis_status || "UNKNOWN" })),
          el("td", { class: "mono", text: tr.weight_pct != null ? `${tr.weight_pct}%` : "—" }),
          el("td", { class: "mono", text: `${fmtInr(tr.unrealized_pnl_inr)} / ${fmtInr(tr.realized_pnl_inr)}` }),
          el("td", { class: "mono", text: `${fmtPctSigned(tr.return_pct)} / ${fmtPctSigned(tr.alpha_vs_nifty500_proxy_pct)}` }),
          el("td", { class: "mono", text: tr.ev_status === "OK" ? fmtPctSigned(tr.expected_return_pct) : (tr.ev_status || "INCOMPLETE") }),
        ]));
      }
      host.appendChild(el("div", { class: "card", style: "margin-top:12px;" }, [
        el("strong", { text: "Theses in Paper Book" }),
        el("div", { class: "table-wrap", style: "margin-top:6px;" }, el("table", {}, [
          el("thead", {}, el("tr", {}, ["Thesis", "Tickers", "Status", "Weight", "Unreal / Realized", "Return / Alpha vs Proxy", "Scenario EV"].map((h) => el("th", { text: h })))),
          thTb,
        ])),
      ]));
    }
  }

  const syncBtn = el("button", {
    class: "ghost-btn",
    text: "Sync From Journal",
    onclick: async () => {
      try {
        const res = await api("/api/bench/sync", { method: "POST", body: JSON.stringify({ confirm: true }) });
        toast(`Enrolled ${res.enrolled?.length || 0}, refreshed ${res.refreshed?.length || 0}`, "ok");
        renderBenchView();
      } catch (e) { toast(`Sync failed: ${e.message}`, "err"); }
    },
  });
  const checkBtn = el("button", {
    class: "btn",
    text: "Run EOD Check (0 tokens)",
    onclick: async () => {
      checkBtn.disabled = true;
      checkBtn.textContent = "Checking Upstox...";
      try {
        const res = await api("/api/bench/check", { method: "POST", body: JSON.stringify({ send_telegram: false, confirm: true }) });
        toast(`Checked ${res.checked || 0} | ${res.transitions?.length || 0} transition(s) | status=${res.status}`, res.status === "ok" ? "ok" : "warn");
        renderBenchView();
      } catch (e) { toast(`Check failed: ${e.message}`, "err"); }
      finally { checkBtn.disabled = false; checkBtn.textContent = "Run EOD Check (0 tokens)"; }
    },
  });

  const stateSel = el("select", {}, [
    ["", "All Active States"],
    ["ENTRY_READY", "ENTRY_READY"],
    ["PULLBACK_ZONE", "PULLBACK_ZONE"],
    ["WAIT_FOR_ENTRY", "WAIT_FOR_ENTRY"],
    ["HOLDING", "HOLDING"],
    ["EXIT_REVIEW", "EXIT_REVIEW"],
    ["PROFIT_REVIEW", "PROFIT_REVIEW"],
    ["STALE_REVIEW", "STALE_REVIEW"],
    ["ARCHIVED", "ARCHIVED"],
  ].map(([val, lbl]) => el("option", { value: val, text: lbl })));
  stateSel.value = benchFilter.state;
  stateSel.addEventListener("change", () => {
    benchFilter.state = stateSel.value;
    benchFilter.includeArchived = stateSel.value === "ARCHIVED";
    renderBenchView();
  });

  host.appendChild(el("div", { class: "card", style: "margin-top:14px;" }, [
    el("div", { class: "between" }, [
      el("div", { class: "row" }, [syncBtn, checkBtn]),
      el("div", { class: "row" }, [stateSel]),
    ]),
  ]));

  const rows = data.positions || [];
  if (!rows.length) {
    host.appendChild(el("div", { class: "card", style: "margin-top:14px;", text: "No tracked positions in this filter. Click 'Sync From Journal' to enroll vetted A/B picks." }));
    return;
  }

  const tb = el("tbody");
  for (const p of rows) {
    const retCall = p.ret_since_call_pct !== null && p.ret_since_call_pct !== undefined
      ? `${p.ret_since_call_pct >= 0 ? "+" : ""}${p.ret_since_call_pct.toFixed(1)}%` : "—";
    const buyBtn = p.bench_state !== "HOLDING" && p.bench_state !== "ARCHIVED"
      ? el("button", {
          class: "ok-btn",
          style: "padding:4px 8px;font-size:11px;",
          text: "Bought",
          onclick: async () => {
            const raw = window.prompt(`Entry price for ${p.ticker} (default ${p.last_ltp || p.first_called_price || ""}):`, String(p.last_ltp || p.first_called_price || ""));
            if (raw === null) return;
            const px = Number(raw);
            if (!Number.isFinite(px) || px <= 0) return toast("Invalid price", "err");
            const rawQty = window.prompt(`Quantity for ${p.ticker} (optional, enables fills/P&L/trim):`, "");
            if (rawQty === null) return;
            const qtyVal = rawQty.trim() === "" ? null : Number(rawQty);
            if (qtyVal !== null && (!Number.isFinite(qtyVal) || qtyVal <= 0)) return toast("Invalid quantity", "err");
            try {
              const payload = { action: "buy", price: px, confirm: true };
              if (qtyVal !== null) payload.qty = qtyVal;
              await api(`/api/bench/${encodeURIComponent(p.ticker)}/action`, { method: "POST", body: JSON.stringify(payload) });
              toast(`Marked ${p.ticker} HOLDING @ ₹${px}`, "ok");
              renderBenchView();
            } catch (e) { toast(e.message, "err"); }
          },
        })
      : null;
    const archBtn = p.bench_state !== "ARCHIVED"
      ? el("button", {
          class: "ghost-btn",
          style: "padding:4px 8px;font-size:11px;",
          text: "Archive",
          onclick: async () => {
            if (!window.confirm(`Archive ${p.ticker}?`)) return;
            try {
              await api(`/api/bench/${encodeURIComponent(p.ticker)}/action`, { method: "POST", body: JSON.stringify({ action: "archive", confirm: true }) });
              toast(`Archived ${p.ticker}`, "ok");
              renderBenchView();
            } catch (e) { toast(e.message, "err"); }
          },
        })
      : el("button", {
          class: "ghost-btn",
          style: "padding:4px 8px;font-size:11px;",
          text: "Re-activate",
          onclick: async () => {
            try {
              await api(`/api/bench/${encodeURIComponent(p.ticker)}/action`, { method: "POST", body: JSON.stringify({ action: "reactivate", confirm: true }) });
              toast(`Re-activated ${p.ticker}`, "ok");
              renderBenchView();
            } catch (e) { toast(e.message, "err"); }
          },
        });
    const sellBtn = p.bench_state === "HOLDING" || p.bench_state === "EXIT_REVIEW" || p.bench_state === "PROFIT_REVIEW"
      ? el("button", {
          class: "danger-btn",
          style: "padding:4px 8px;font-size:11px;",
          text: "Sold",
          onclick: async () => {
            const raw = window.prompt(`Exit price for ${p.ticker} (default ${p.last_ltp ?? ""}):`, String(p.last_ltp ?? ""));
            if (raw === null) return;
            const px = Number(raw);
            if (!Number.isFinite(px) || px <= 0) return toast("Invalid exit price", "err");
            try {
              await api(`/api/bench/${encodeURIComponent(p.ticker)}/action`, { method: "POST", body: JSON.stringify({ action: "sell", price: px, confirm: true }) });
              toast(`Marked ${p.ticker} SOLD @ ₹${px}`, "ok");
              renderBenchView();
            } catch (e) { toast(e.message, "err"); }
          },
        })
      : null;
    const auditBtn = el("button", {
      class: "ghost-btn",
      style: "padding:4px 8px;font-size:11px;",
      text: "Audited",
      onclick: async () => {
        try {
          await api(`/api/bench/${encodeURIComponent(p.ticker)}/action`, { method: "POST", body: JSON.stringify({ action: "mark_audited", confirm: true }) });
          toast(`Refreshed audit date for ${p.ticker}`, "ok");
          renderBenchView();
        } catch (e) { toast(e.message, "err"); }
      },
    });
    const noteBtn = el("button", {
      class: "ghost-btn",
      style: "padding:4px 8px;font-size:11px;",
      text: "Note",
      onclick: async () => {
        const txt = window.prompt(`Note for ${p.ticker}:`, String(p.user_note || ""));
        if (txt === null) return;
        try {
          await api(`/api/bench/${encodeURIComponent(p.ticker)}/action`, { method: "POST", body: JSON.stringify({ action: "note", note: txt.slice(0, 240), confirm: true }) });
          toast(`Saved note for ${p.ticker}`, "ok");
          renderBenchView();
        } catch (e) { toast(e.message, "err"); }
      },
    });
    const hzSel = el("select", {
      style: "padding:2px 4px;font-size:11px;",
      onchange: async (e) => {
        try {
          await api(`/api/bench/${encodeURIComponent(p.ticker)}/action`, { method: "POST", body: JSON.stringify({ action: "note", horizon: e.target.value, note: p.user_note || "", confirm: true }) });
          toast(`${p.ticker} horizon -> ${e.target.value}`, "ok");
        } catch (err) { toast(err.message, "err"); }
      },
    }, ["long_term", "positional_1m", "swing_1w"].map((h) => el("option", { value: h, text: h, selected: p.horizon === h ? "selected" : null })));
    const histBtn = el("button", {
      class: "ghost-btn",
      style: "padding:4px 8px;font-size:11px;",
      text: "Log",
      onclick: async () => {
        try {
          const ev = await api(`/api/bench/${encodeURIComponent(p.ticker)}/events`);
          openDrawer(`${p.ticker} — Lifecycle History`, { position: p, events: ev.events });
        } catch (e) { toast(e.message, "err"); }
      },
    });
    const resBtn = el("button", {
      class: "btn",
      style: "padding:4px 8px;font-size:11px;",
      text: "Research",
      onclick: async () => {
        resBtn.disabled = true;
        resBtn.textContent = "...";
        try {
          const res = await api(`/api/stocks/${encodeURIComponent(p.ticker)}/research`, {
            method: "POST",
            body: JSON.stringify({ horizon: p.horizon || "long_term", use_llm: true, confirm: true }),
          });
          toast(`${p.ticker}: ${res.evaluation?.conviction_score ?? "?"}/10 (${res.evaluation?.recommended_action || "done"})`, "ok");
          openDrawer(`${p.ticker} — Deep Research`, res.markdown || res);
          renderBenchView();
        } catch (e) {
          toast(`Research failed: ${e.message}`, "err");
        } finally {
          resBtn.disabled = false;
          resBtn.textContent = "Research";
        }
      },
    });
    const tr = p.trigger_rule;
    let trigTxt = "—";
    let trigWarn = false;
    if (tr && typeof tr === "object" && tr.kind) {
      if (tr.kind === "dma_reclaim") trigTxt = `dma>${tr.dma || 50}${tr.min_vol_ratio != null ? ` · vol>=${tr.min_vol_ratio}x` : " (no vol filter)"}`;
      else if (tr.kind === "price_above") trigTxt = `px>=${tr.value}${tr.min_vol_ratio != null ? ` · vol>=${tr.min_vol_ratio}x` : " (no vol filter)"}`;
      else if (tr.kind === "manual_fundamental") trigTxt = "manual";
      else trigTxt = `${tr.kind}${tr.value != null ? ` ${tr.value}` : ""}`;
      if ((tr.kind === "dma_reclaim" || tr.kind === "price_above") && tr.min_vol_ratio == null) trigWarn = true;
    }
    const trimBtn = (p.qty !== null && p.qty !== undefined && Number(p.qty) > 0)
      ? el("button", {
          class: "ghost-btn",
          style: "padding:4px 8px;font-size:11px;",
          text: "Trim",
          onclick: async () => {
            const rawPct = window.prompt(`Trim % of ${p.ticker} (current qty ${p.qty}):`, "25");
            if (rawPct === null) return;
            const pct = Number(rawPct);
            if (!Number.isFinite(pct) || pct <= 0 || pct > 100) return toast("Invalid trim %", "err");
            const rawPx = window.prompt(`Trim price for ${p.ticker}:`, String(p.last_ltp || ""));
            if (rawPx === null) return;
            const px = Number(rawPx);
            if (!Number.isFinite(px) || px <= 0) return toast("Invalid price", "err");
            try {
              await api(`/api/bench/${encodeURIComponent(p.ticker)}/action`, {
                method: "POST",
                body: JSON.stringify({ action: "trim", trim_pct: pct, price: px, rule_key: "manual_trim", note: "manual trim", confirm: true }),
              });
              toast(`Trimmed ${p.ticker} ${pct}%`, "ok");
              renderBenchView();
            } catch (e) { toast(e.message, "err"); }
          },
        })
      : null;
    const ackBtn = p.thesis_id
      ? el("button", {
          class: "ghost-btn",
          style: "padding:4px 8px;font-size:11px;",
          text: "Ack Thesis",
          onclick: async () => {
            const note = window.prompt(`Ack thesis ${p.thesis_id}:`, "reviewed") ?? "";
            try {
              await api(`/api/bench/${encodeURIComponent(p.ticker)}/action`, {
                method: "POST",
                body: JSON.stringify({ action: "ack", note, confirm: true }),
              });
              toast("Thesis acknowledged", "ok");
              renderBenchView();
            } catch (e) { toast(e.message, "err"); }
          },
        })
      : null;
    const rowErr = p.data_status && p.data_status !== "OK";
    const thesisFlags = (p.thesis_flags || []).slice(0, 3);
    const rowPs = p.proven_signals || null;
    const psBadges = [];
    if (rowPs) {
      if (rowPs.pb_52wh_10_20) psBadges.push(el("span", { class: "badge green", style: "font-size:10px;", text: rowPs.pb_rsi_oversold ? "PB_10_20*" : "PB_10_20" }));
      if (rowPs.in_mom_lv_top15 && rowPs.mom_lv_rank != null) psBadges.push(el("span", { class: "badge sky", style: "font-size:10px;", text: `MLV#${rowPs.mom_lv_rank}` }));
      if (rowPs.ram_high) psBadges.push(el("span", { class: "badge", style: "font-size:10px;", text: "RAM≥0.8" }));
      if (rowPs.dip_10_pct && !rowPs.pb_52wh_10_20) psBadges.push(el("span", { class: "badge amber", style: "font-size:10px;", text: "DIP≥10%" }));
    }
    const flagsBox = el("div", { class: "badges-row", style: "margin:0;" }, [
      ...psBadges,
      p.thesis_status ? el("span", { class: `badge ${badgeClassForThesisStatus(p.thesis_status)}`, style: "font-size:10px;", text: `TH:${p.thesis_status}` }) : null,
      ...thesisFlags.map((f) => el("span", { class: "badge amber", style: "font-size:10px;", text: f })),
      ...(p.flags || []).slice(0, 3).map((f) => el("span", { class: "badge amber", style: "font-size:10px;", text: f })),
      rowErr ? el("span", { class: "badge rose", style: "font-size:10px;", text: p.data_status }) : null,
      trigWarn ? el("span", { class: "badge amber", style: "font-size:10px;", text: trigTxt }) : (trigTxt !== "-" ? el("span", { class: "badge", style: "font-size:10px;", text: trigTxt }) : null),
    ]);
    const tkStr = String(p.ticker || "").trim().toUpperCase();
    const tvLink = tkStr ? el("a", {
      class: "ghost-btn",
      style: "padding:4px 8px;font-size:11px;text-decoration:none;display:inline-flex;align-items:center;",
      href: `https://in.tradingview.com/chart/?symbol=${/^\d+$/.test(tkStr) ? "BSE" : "NSE"}:${encodeURIComponent(tkStr)}`,
      target: "_blank",
      rel: "noopener noreferrer",
      title: "Open in TradingView chart",
      text: "Chart ↗",
    }) : null;
    tb.appendChild(el("tr", { class: rowErr ? "row-error" : "" }, [
      el("td", {}, el("button", { class: "ticker-link", style: "font-size:12.5px;", text: p.ticker, onclick: () => { state.activeTicker = p.ticker; switchView("dossier"); } })),
      el("td", {}, el("span", { class: `badge ${badgeClassForBenchState(p.bench_state)}`, text: p.bench_state })),
      el("td", { class: "mono nowrap", text: `${p.quality_grade || "?"} / ${p.horizon}` }),
      el("td", {}, [
        el("div", { class: "mono nowrap", text: p.last_ltp != null ? `₹${Number(p.last_ltp).toFixed(1)}` : "—" }),
        p.last_eod_date ? el("div", { class: "muted nowrap", style: "font-size:10.5px;", text: String(p.last_eod_date).slice(0, 10) }) : null,
      ]),
      el("td", {}, [
        el("div", { class: "mono", text: p.rsi_14 != null ? Number(p.rsi_14).toFixed(1) : "—" }),
        rowPs && rowPs.drawdown_52w_pct != null ? el("div", { class: "muted nowrap", style: "font-size:10px;", text: `52W ${Number(rowPs.drawdown_52w_pct).toFixed(1)}%` }) : null,
      ]),
      el("td", { class: "mono", text: retCall }),
      el("td", {}, flagsBox),
      el("td", { class: "mono nowrap", text: `${p.thesis_weight_pct != null ? `${p.thesis_weight_pct}%` : "—"} · ${p.track_mode || "paper"}` }),
      el("td", {}, [
        el("div", { class: "mono", text: `α ${fmtPctSigned(p.alpha_vs_nifty500_proxy_pct)}` }),
        el("div", { class: "muted", style: "font-size:10.5px;", text: `ret ${fmtPctSigned(p.pnl_pct)} · EV ${p.thesis_ev_status === "OK" ? fmtPctSigned(p.thesis_expected_return_pct) : (p.thesis_ev_status || "n/a")}` }),
      ]),
      el("td", {}, [
        el("div", { class: "mono", text: `${fmtInr(p.unrealized_pnl_inr)} / ${fmtInr(p.realized_pnl_inr)}` }),
        (p.analytics_flags || []).length ? el("div", { class: "muted", style: "font-size:10px;", text: (p.analytics_flags || []).slice(0, 2).join(", ") }) : null,
      ]),
      el("td", {}, el("div", { class: "row", style: "gap:4px;" }, [tvLink, resBtn, buyBtn, sellBtn, trimBtn, ackBtn, auditBtn, noteBtn, hzSel, archBtn, histBtn].filter(Boolean))),
    ]));
  }
  host.appendChild(el("div", { class: "table-wrap", style: "margin-top:14px;" }, el("table", {}, [
    el("thead", {}, el("tr", {}, ["Ticker", "State", "Grade/Hz", "LTP", "RSI", "vs Call", "Flags", "Wt/Track", "Thesis α vs NIFTY500", "Unreal / Real", "Actions"].map((h) => el("th", { text: h })))),
    tb,
  ])));
}

// ---------------------------------------------------------------------------
// 2c. THESES & SELL STATE VIEW (probabilistic thesis registry, HITL only)
// ---------------------------------------------------------------------------
async function renderThesesView() {
  const host = document.getElementById("view-theses");
  clear(host);
  host.appendChild(el("div", { class: "muted", text: "Loading Theses & Sell State..." }));
  const qs = state.thesesStatusFilter ? `?status=${encodeURIComponent(state.thesesStatusFilter)}` : "";
  let data;
  try {
    data = await api(`/api/theses${qs}`);
  } catch (err) {
    clear(host);
    host.appendChild(el("div", { class: "card", text: `Theses unavailable: ${err.message}` }));
    return;
  }
  clear(host);
  const list = data.theses || [];
  const counts = (data.counts || {}).by_status || {};
  host.appendChild(el("div", { class: "grid-4" }, [
    makeStat("Theses", String(list.length), Object.entries(counts).map(([k, v]) => `${k}:${v}`).join(" | ") || "No theses yet"),
    makeStat("On Track", String(counts.ON_TRACK || 0), "healthy thesis"),
    makeStat("Watch / Trim", `${counts.WATCH || 0} / ${counts.TRIM || 0}`, "2-bar hysteresis / hard price rules"),
    makeStat("Exit / Broken", `${counts.EXIT || 0} / ${counts.THESIS_BROKEN || 0}`, "HITL suggestions only - never auto-traded"),
  ]));
  if (Array.isArray(data.errors) && data.errors.length) {
    const b = renderErrorBanner(data.errors, "Theses Error");
    if (b) host.appendChild(b);
  }
  const filterSel = el("select", {}, [
    el("option", { value: "", text: "All statuses" }),
    ...["ACTIVE", "ON_TRACK", "WATCH", "TRIM", "EXIT", "THESIS_BROKEN", "TIME_STOP", "ROTATE", "ARCHIVED"].map((s) => el("option", { value: s, text: s })),
  ]);
  filterSel.value = state.thesesStatusFilter;
  filterSel.addEventListener("change", () => {
    state.thesesStatusFilter = filterSel.value;
    renderThesesView();
  });
  host.appendChild(el("div", { class: "card", style: "margin-top:12px;" }, [
    el("div", { class: "between" }, [
      el("strong", { text: "Theses & Sell State (HITL only)" }),
      el("div", { class: "row" }, [filterSel, el("button", { class: "ghost-btn", text: "Refresh", onclick: () => renderThesesView() })]),
    ]),
    el("div", { class: "muted", style: "font-size:12px;margin-top:4px;", text: "Deterministic tracker suggestions never execute automatically. Explicit confirm=true is required for trim, ack, note, or override." }),
  ]));
  const listHost = el("div", { style: "margin-top:12px;" });
  const detailHost = el("div", { style: "margin-top:12px;" });
  const eventsTicker = el("input", { type: "text", placeholder: "Ticker (optional)", style: "min-width:140px;" });
  const eventsSince = el("input", { type: "date" });
  const eventsOut = el("div", { style: "margin-top:8px;" });
  const eventsBtn = el("button", {
    class: "ghost-btn",
    text: "Load Event Timeline",
    onclick: async () => {
      clear(eventsOut);
      const q = new URLSearchParams();
      if (eventsTicker.value.trim()) q.set("ticker", eventsTicker.value.trim().toUpperCase());
      if (eventsSince.value) q.set("since", eventsSince.value);
      q.set("limit", "50");
      try {
        const ed = await api(`/api/events?${q.toString()}`);
        if (Array.isArray(ed.errors) && ed.errors.length) {
          eventsOut.appendChild(el("div", { class: "muted", text: `Errors: ${ed.errors.join("; ")}` }));
        }
        if (!(ed.events || []).length) {
          eventsOut.appendChild(el("div", { class: "empty", text: "No events match this filter." }));
          return;
        }
        for (const ev of ed.events) {
          const badges = el("div", { class: "badges-row" }, [
            el("span", { class: "badge mono", text: String(ev.event_date || "") }),
            el("span", { class: `badge ${ev.polarity === "positive" ? "green" : ev.polarity === "negative" ? "rose" : "amber"}`, text: String(ev.event_type || "other") }),
            el("span", { class: `badge ${ev.context_only ? "amber" : ev.verified ? "green" : "amber"}`, text: ev.context_only ? "CONTEXT ONLY" : ev.verified ? "VERIFIED" : "UNVERIFIED" }),
            String(ev.extraction_method || "") === "llm_residual" ? el("span", { class: "badge sky", text: "LLM RESIDUAL" }) : null,
            el("span", { class: "badge", text: String(ev.source || "") }),
          ].filter(Boolean));
          const facts = (ev.facts || []).map((f) => `- ${f.text}${f.quote ? ` ("${f.quote}")` : ""}`).join("\n");
          eventsOut.appendChild(el("div", { class: "card", style: "margin-bottom:8px;" }, [
            badges,
            el("div", { style: "margin-top:4px;", text: String(ev.title || "") }),
            facts ? el("pre", { style: "white-space:pre-wrap;font-size:11px;margin:6px 0 0;", text: facts }) : null,
          ].filter(Boolean)));
        }
      } catch (err) {
        eventsOut.appendChild(el("div", { class: "card", text: `Events unavailable: ${err.message}` }));
      }
    },
  });
  host.appendChild(el("div", { class: "card", style: "margin-top:12px;" }, [
    el("div", { class: "between" }, [
      el("strong", { text: "Event Timeline (read-only)" }),
      el("div", { class: "row" }, [eventsTicker, eventsSince, eventsBtn]),
    ]),
    el("div", { class: "muted", style: "font-size:12px;margin-top:4px;", text: "Unified PIT events. LLM-residual rows are quote-grounded; context-only rows are not verified evidence." }),
    eventsOut,
  ]));
  host.appendChild(listHost);
  host.appendChild(detailHost);
  if (!list.length) {
    listHost.appendChild(el("div", { class: "card empty", text: "No theses match this filter. Run a scan or create from a local evaluation." }));
    return;
  }
  async function loadThesisDetail(id) {
    clear(detailHost);
    detailHost.appendChild(el("div", { class: "muted", text: "Loading thesis detail..." }));
    let d;
    try {
      d = await api(`/api/theses/${encodeURIComponent(id)}`);
    } catch (e) {
      clear(detailHost);
      detailHost.appendChild(el("div", { class: "card", text: `Detail unavailable: ${e.message}` }));
      return;
    }
    clear(detailHost);
    const t = d.thesis || {};
    const pos = d.position || {};
    const kids = [
      el("div", { class: "between" }, [
        el("strong", { text: `${t.ticker || ""} - ${t.stock_name || ""} (${t.status || ""})` }),
        el("span", { class: "mono muted", text: `${t.thesis_id || ""} v${t.version || 1}` }),
      ]),
      el("div", { style: "margin-top:6px;", text: t.key_thesis || "" }),
      el("div", { class: "muted", style: "font-size:12px;margin-top:4px;", text: t.variant_perception || "" }),
    ];
    const scTable = el("tbody");
    for (const sc of (d.scenarios || [])) {
      scTable.appendChild(el("tr", {}, [
        el("td", { class: "mono", text: sc.name || "" }),
        el("td", { class: "mono", text: `${Number(sc.probability || 0).toFixed(1)}%` }),
        el("td", { class: "mono", text: sc.target != null ? Number(sc.target).toFixed(2) : "-" }),
        el("td", { text: sc.thesis_trigger || "" }),
      ]));
    }
    kids.push(el("div", { class: "table-wrap", style: "margin-top:10px;" }, el("table", {}, [
      el("thead", {}, el("tr", {}, ["Scenario", "Prob", "Target", "Trigger"].map((h) => el("th", { text: h })))),
      scTable,
    ])));
    kids.push(el("div", { style: "margin-top:8px;" }, [
      el("strong", { text: "KPIs" }),
      el("div", { class: "badges-row" }, (d.kpis || []).map((k) => el("span", {
        class: `badge ${k.status === "MET" ? "green" : k.status === "MISSED" ? "rose" : "amber"}`,
        text: `${k.key}: ${k.status} (${k.target ?? "-"})`,
      }))),
    ]));
    const ev = d.ev || {};
    kids.push(el("div", { class: "muted", style: "font-size:12px;margin-top:8px;", text: `EV: ${ev.status || "INCOMPLETE"} | return ${ev.ev_return_pct ?? "-"}% | excess ${ev.ev_excess_pct ?? "-"}% | confidence ${ev.ev_confidence || "-"} | Kelly cap ${ev.kelly_cap_weight_pct ?? "-"}%` }));
    kids.push(el("div", { class: "muted", style: "font-size:12px;margin-top:4px;", text: `Position: qty ${pos.qty ?? "-"} | avg ${pos.avg_cost ?? "-"} | P&L ${pos.pnl_pct ?? "-"}% | alpha ${pos.alpha_since_entry_pct ?? "-"}% | flags ${(pos.thesis_flags || []).join(", ") || "none"}` }));
    const hist = d.status_history || [];
    if (hist.length) {
      const hb = el("tbody");
      for (const h of hist.slice(-8)) {
        hb.appendChild(el("tr", {}, [
          el("td", { class: "mono", text: String(h.created_at || "").slice(0, 16) }),
          el("td", { text: `${h.from_status || ""} -> ${h.to_status || ""}` }),
          el("td", { text: h.reason_code || "" }),
          el("td", { text: h.reason_detail || "" }),
        ]));
      }
      kids.push(el("div", { style: "margin-top:8px;" }, [
        el("strong", { text: "Status History" }),
        el("div", { class: "table-wrap" }, el("table", {}, hb)),
      ]));
    }
    const outs = d.outcomes || [];
    if (outs.length) {
      const ob = el("tbody");
      for (const o of outs.slice(0, 12)) {
        const ft = o.data && o.data.first_touch ? o.data.first_touch.scenario : "-";
        ob.appendChild(el("tr", {}, [
          el("td", { class: "mono", text: `${o.horizon_days ?? "-"}d` }),
          el("td", { class: "mono", text: o.matured_at || "" }),
          el("td", { class: "mono", text: o.entry_px == null ? "-" : String(o.entry_px) }),
          el("td", { class: "mono", text: o.exit_px == null ? "-" : String(o.exit_px) }),
          el("td", { class: "mono", text: o.stock_ret_pct == null ? "-" : `${o.stock_ret_pct}%` }),
          el("td", { class: "mono", text: o.excess_ret_pct == null ? "-" : `${o.excess_ret_pct}%` }),
          el("td", { class: "mono", text: `${o.realized_scenario || "-"} (${ft})` }),
          el("td", { class: "mono", text: o.kpi_hit_pct == null ? "-" : `${o.kpi_hit_pct}%` }),
        ]));
      }
      kids.push(el("div", { style: "margin-top:8px;" }, [
        el("strong", { text: `Matured Outcomes (${outs.length})` }),
        el("div", { class: "table-wrap" }, el("table", {}, [
          el("thead", {}, el("tr", {}, ["Horizon", "Matured", "Entry", "Exit", "Stock %", "Excess %", "Scenario (FT)", "KPI %"].map((h) => el("th", { text: h })))),
          ob,
        ])),
      ]));
    }
    const evs = d.events || [];
    if (evs.length) {
      const evHost = el("div", { style: "margin-top:10px;" }, [
        el("strong", { text: `Linked Events (${d.events_linked_count || 0} linked / ${evs.length} shown)` }),
      ]);
      for (const ev of evs) {
        const badges = el("div", { class: "badges-row" }, [
          el("span", { class: "badge mono", text: String(ev.event_date || "") }),
          el("span", { class: `badge ${ev.polarity === "positive" ? "green" : ev.polarity === "negative" ? "rose" : "amber"}`, text: String(ev.event_type || "other") }),
          el("span", { class: `badge ${ev.context_only ? "amber" : ev.verified ? "green" : "amber"}`, text: ev.context_only ? "CONTEXT ONLY" : ev.verified ? "VERIFIED" : "UNVERIFIED" }),
          String(ev.extraction_method || "") === "llm_residual" ? el("span", { class: "badge sky", text: "LLM RESIDUAL" }) : null,
          ev.linked ? el("span", { class: "badge sky", text: `LINKED ${ev.link?.impact || ""}${ev.link?.kpi_key ? ` · ${ev.link.kpi_key}` : ""}` }) : null,
          el("span", { class: "badge", text: String(ev.source || "") }),
        ].filter(Boolean));
        const fText = (ev.facts || []).map((f) => `- ${f.text}${f.quote ? ` ("${f.quote}")` : ""}`).join("\n");
        evHost.appendChild(el("div", { class: "card", style: "margin-top:6px;padding:8px;" }, [
          badges,
          el("div", { style: "margin-top:4px;font-size:12px;", text: String(ev.title || "") }),
          fText ? el("pre", { style: "white-space:pre-wrap;font-size:11px;margin:4px 0 0;", text: fText }) : null,
        ].filter(Boolean)));
      }
      kids.push(evHost);
    }
    detailHost.appendChild(el("div", { class: "card", id: "thesis-detail-card" }, kids));
  }
  for (const t of list) {
    const ev = t.ev || {};
    const pos = t.position || {};
    const trimSuggestion = (t.suggestions || []).find((s) => s.action === "TRIM");
    const trimBtn = trimSuggestion && pos.tracked && Number(pos.qty) > 0
      ? el("button", {
          class: "ghost-btn",
          style: "padding:4px 8px;font-size:11px;",
          text: `Confirm Trim ${trimSuggestion.tranche_pct ?? 25}%`,
          onclick: async () => {
            const rawPx = window.prompt(`Trim price for ${t.ticker}:`, String(pos.last_ltp || ""));
            if (rawPx === null) return;
            const px = Number(rawPx);
            if (!Number.isFinite(px) || px <= 0) return toast("Invalid price", "err");
            try {
              await api(`/api/bench/${encodeURIComponent(t.ticker)}/action`, {
                method: "POST",
                body: JSON.stringify({
                  action: "trim",
                  trim_pct: trimSuggestion.tranche_pct ?? 25,
                  price: px,
                  rule_key: trimSuggestion.rule_key || "manual_trim",
                  detail_key: trimSuggestion.detail_key || "",
                  note: trimSuggestion.detail || "confirmed trim suggestion",
                  confirm: true,
                }),
              });
              toast(`Trimmed ${t.ticker}`, "ok");
              renderThesesView();
            } catch (e) { toast(e.message, "err"); }
          },
        })
      : null;
    const card = el("div", { class: "card", style: "margin-bottom:10px;" }, [
      el("div", { class: "between" }, [
        el("div", {}, [
          el("strong", { class: "mono", text: t.ticker || "" }),
          el("span", { style: "margin-left:8px;", text: t.stock_name || "" }),
          el("span", { class: `badge ${badgeClassForThesisStatus(t.status)}`, style: "margin-left:8px;", text: t.status || "UNKNOWN" }),
        ]),
        el("div", { class: "row" }, [
          el("button", { class: "ghost-btn", style: "padding:4px 8px;font-size:11px;", text: "Detail", onclick: () => { state.activeThesisId = t.thesis_id; loadThesisDetail(t.thesis_id); } }),
          el("button", {
            class: "ghost-btn",
            style: "padding:4px 8px;font-size:11px;",
            text: "Ack",
            onclick: async () => {
              try {
                await api(`/api/theses/${encodeURIComponent(t.thesis_id)}/action`, { method: "POST", body: JSON.stringify({ action: "ack", confirm: true, note: "Acknowledged in UI" }) });
                toast("Acknowledged", "ok");
                renderThesesView();
              } catch (e) { toast(e.message, "err"); }
            },
          }),
          trimBtn,
        ].filter(Boolean)),
      ]),
      el("div", { style: "margin-top:6px;", text: t.key_thesis || "" }),
      el("div", { class: "badges-row" }, [
        el("span", { class: "badge sky", text: `EV ${ev.status === "INCOMPLETE" ? "unavailable (INCOMPLETE)" : `${ev.ev_return_pct ?? "-"}% / excess ${ev.ev_excess_pct ?? "-"}%`}` }),
        el("span", { class: "badge", text: `conf ${ev.ev_confidence || "-"}` }),
        el("span", { class: "badge", text: `TH ${t.status || "-"}${t.pending_status ? ` -> ${t.pending_status} (${t.streak})` : ""}` }),
        pos.tracked ? el("span", { class: "badge", text: `qty ${pos.qty ?? "-"} | P&L ${pos.pnl_pct ?? "-"}%` }) : el("span", { class: "badge", text: "no tracked position" }),
        t.next_catalyst ? el("span", { class: "badge amber", text: `catalyst: ${t.next_catalyst.description || t.next_catalyst.window || "pending"}` }) : null,
        ...((t.suggestions || []).map((s) => el("span", { class: "badge rose", text: `${s.action} ${s.rule_key || ""}` }))),
      ]),
    ]);
    listHost.appendChild(card);
  }
  if (state.activeThesisId && list.some((t) => t.thesis_id === state.activeThesisId)) {
    loadThesisDetail(state.activeThesisId);
  }
}

// ---------------------------------------------------------------------------
// 2b. RADAR & CROSS-SOURCE AUDIT VIEW (strict textContent, zero innerHTML)
// ---------------------------------------------------------------------------
function makeMarkdownPre(mdText, emptyText) {
  return el("pre", {
    style: "max-height:420px;overflow:auto;background:var(--bg-soft);border:1px solid var(--border);border-radius:10px;padding:12px;margin:0;white-space:pre-wrap;font-family:var(--mono);font-size:12px;",
    text: mdText || emptyText,
  });
}

async function renderRadarView() {
  const host = document.getElementById("view-radar");
  clear(host);
  host.appendChild(el("div", { class: "muted", text: "Loading latest Event Radar and Cross-Source Audit reports..." }));
  let data;
  try {
    data = await api("/api/radar");
  } catch (err) {
    clear(host);
    host.appendChild(el("div", { class: "card", text: `Error: ${err.message}` }));
    return;
  }
  clear(host);

  const runRadarBtn = el("button", {
    class: "btn",
    text: "Run Event Radar (0 tokens)",
    onclick: async () => {
      runRadarBtn.disabled = true;
      runRadarBtn.textContent = "Running Radar...";
      try {
        const res = await api("/api/radar/run", { method: "POST", body: JSON.stringify({ max_stocks: 25, confirm: true }) });
        toast(`Event Radar saved: ${res.file || "done"}`, "ok");
        renderRadarView();
      } catch (e) {
        toast(`Radar failed: ${e.message}`, "err");
      } finally {
        runRadarBtn.disabled = false;
        runRadarBtn.textContent = "Run Event Radar (0 tokens)";
      }
    },
  });

  const tickerInp = el("input", {
    type: "text",
    placeholder: "Optional tickers (e.g. HINDZINC, MANAKSTEEL)",
    style: "min-width:260px;",
  });
  const runAuditBtn = el("button", {
    class: "ghost-btn",
    text: "Run Cross-Source Audit",
    onclick: async () => {
      runAuditBtn.disabled = true;
      runAuditBtn.textContent = "Auditing...";
      try {
        const res = await api("/api/audit/run", {
          method: "POST",
          body: JSON.stringify({ tickers: tickerInp.value.trim(), max_stocks: 4, confirm: true }),
        });
        toast(`Audit complete (${(res.audits || []).length} stock(s))`, "ok");
        renderRadarView();
      } catch (e) {
        toast(`Audit failed: ${e.message}`, "err");
      } finally {
        runAuditBtn.disabled = false;
        runAuditBtn.textContent = "Run Cross-Source Audit";
      }
    },
  });

  const staleNotes = [];
  if (data.latest_radar?.is_stale) staleNotes.push(`Event Radar is ${data.latest_radar.age_days}d old (${data.latest_radar.mtime})`);
  if (data.latest_audit?.is_stale) staleNotes.push(`Cross-Source Audit is ${data.latest_audit.age_days}d old (${data.latest_audit.mtime})`);
  host.appendChild(el("div", { class: "grid-2" }, [
    makeStat("Saved Event Radars", String(data.radar_count || 0), data.latest_radar ? `${data.latest_radar.file}${data.latest_radar.is_stale ? ` · STALE (${data.latest_radar.age_days}d)` : ""}` : "none yet"),
    makeStat("Saved Cross-Source Audits", String(data.audit_count || 0), data.latest_audit ? `${data.latest_audit.file}${data.latest_audit.is_stale ? ` · STALE (${data.latest_audit.age_days}d)` : ""}` : "none yet"),
  ]));
  if (staleNotes.length) {
    host.appendChild(el("div", { class: "gap-banner" }, [
      el("strong", { text: "Stale Reports: " }),
      document.createTextNode(staleNotes.join(" · ")),
    ]));
  }

  host.appendChild(el("div", { class: "card", style: "margin-top:14px;" }, [
    el("div", { class: "between" }, [
      el("div", {}, [
        el("h3", { style: "margin:0;font-size:14px;", text: "Zero-Token Checks" }),
        el("div", { class: "muted", style: "font-size:12px;", text: "Checks market-insights & rapid-results vs Upstox candles, and compares CSV vs financials page." }),
      ]),
      el("div", { class: "row" }, [runRadarBtn, tickerInp, runAuditBtn]),
    ]),
  ]));

  host.appendChild(el("div", { class: "card", style: "margin-top:14px;" }, [
    el("h3", { style: "margin:0 0 8px;font-size:14px;", text: `Latest Event Radar (${data.latest_radar?.file || "none"})` }),
    makeMarkdownPre(data.latest_radar?.markdown, "No Event Radar report yet. Click 'Run Event Radar (0 tokens)' above."),
  ]));

  host.appendChild(el("div", { class: "card", style: "margin-top:14px;" }, [
    el("h3", { style: "margin:0 0 8px;font-size:14px;", text: `Latest Cross-Source Audit (${data.latest_audit?.file || "none"})` }),
    makeMarkdownPre(data.latest_audit?.markdown, "No Cross-Source Audit report yet. Click 'Run Cross-Source Audit' above."),
  ]));
}

// ---------------------------------------------------------------------------
// 2c. BACKTEST LAB VIEW (strict textContent, zero innerHTML)
// ---------------------------------------------------------------------------
async function renderBacktestsView() {
  const host = document.getElementById("view-backtests");
  clear(host);
  host.appendChild(el("div", { class: "muted", text: "Loading Backtest Lab forensic leaderboard..." }));
  let data;
  try {
    data = await api("/api/backtests");
  } catch (err) {
    clear(host);
    host.appendChild(el("div", { class: "card", text: `Error: ${err.message}` }));
    return;
  }
  clear(host);

  const results = (data.results || []).filter((r) => (r.periods || 0) > 0)
    .sort((a, b) => (b.net_cagr_1pct_rt ?? -999) - (a.net_cagr_1pct_rt ?? -999));
  const unbiased = results.filter((r) => !r.bias_warning);
  const biasedCount = results.length - unbiased.length;
  const best = unbiased[0] || results[0];

  const btErr = renderErrorBanner(data.errors, "Backtest Data Error");
  if (btErr) host.appendChild(btErr);
  host.appendChild(el("div", { class: "grid-3" }, [
    makeStat("Backtest CSVs Analyzed", String(results.length), data.updated_at ? `Updated ${String(data.updated_at).slice(0, 16)}` : ""),
    makeStat("Top Unbiased Net 1% RT", best ? `${best.net_cagr_1pct_rt.toFixed(2)}%` : "n/a", best ? `${best.label} (${best.freq})${biasedCount ? ` · ${biasedCount} biased excl.` : ""}` : ""),
    makeStat("Blocked Screeners", String(Object.keys(data.blockers || {}).length), "non-backtestable Trendlyne fields"),
  ]));
  if (results.some((r) => r.bias_warning)) {
    host.appendChild(el("div", { class: "error-banner" }, [
      el("strong", { text: "Backtest Integrity Warning: " }),
      document.createTextNode("Rows marked SURVIVORSHIP BIAS reflect surviving smallcaps only. Use All NSE 12M #600194 as the honest reference."),
    ]));
  }
  const bmMeta = data.benchmark || {};
  host.appendChild(el("div", { class: "card", style: "margin-top:10px;" }, [
    el("div", { class: "between", style: "flex-wrap:wrap;gap:8px;" }, [
      el("strong", { text: "Live Benchmark & Walk-Forward Robustness Gate" }),
      el("span", { class: "badge sky", text: `Source: ${(bmMeta.sources || ["static_fallback"]).join(", ")} (not official TRI)` }),
    ]),
    el("div", { class: "muted", style: "font-size:12px;margin-top:4px;", text: bmMeta.note || "NIFTY 500 price index + dividend-yield proxy; robustness gate flags ex-top-5% collapse, microcap liquidity, high drawdown and survivorship-unverified CSVs." }),
  ]));

  const refreshBtn = el("button", {
    class: "ghost-btn",
    text: "Refresh Local CSVs",
    onclick: async () => {
      try {
        const res = await api("/api/backtests/analyze", { method: "POST", body: JSON.stringify({ confirm: true }) });
        toast(`Re-analyzed ${(res.results || []).length} CSV(s)`, "ok");
        renderBacktestsView();
      } catch (e) { toast(`Analyze failed: ${e.message}`, "err"); }
    },
  });
  const syncBtn = el("button", {
    class: "ghost-btn",
    text: "Sync From Trendlyne",
    onclick: async () => {
      syncBtn.disabled = true;
      syncBtn.textContent = "Syncing...";
      try {
        const res = await api("/api/backtests/fetch", { method: "POST", body: JSON.stringify({ confirm: true }) });
        toast(`Synced; downloaded ${(res.downloaded || []).length} new CSV(s)`, "ok");
        renderBacktestsView();
      } catch (e) { toast(`Sync failed: ${e.message}`, "err"); }
      finally { syncBtn.disabled = false; syncBtn.textContent = "Sync From Trendlyne"; }
    },
  });

  const scrSel = el("select", {}, (data.screeners || ["under_valued", "quality_growth"]).map((s) => el("option", { value: s, text: s })));
  if (scrSel.querySelector('option[value="under_valued"]')) scrSel.value = "under_valued";
  const freqSel = el("select", {}, (data.freqs || ["12M", "6M", "3M", "1M", "1W"]).map((f) => el("option", { value: f, text: f })));
  const grpSel = el("select", {}, (data.groups || ["MIDCAP", "SMALLCAP", "LARGECAP", "NSE", "NIFTY500"]).map((g) => el("option", { value: g, text: g })));
  if (grpSel.querySelector('option[value="MIDCAP"]')) grpSel.value = "MIDCAP";

  const queueBtn = el("button", {
    class: "btn",
    text: "Queue 1 Backtest",
    onclick: async () => {
      queueBtn.disabled = true;
      queueBtn.textContent = "Queuing...";
      try {
        const res = await api("/api/backtests/run", {
          method: "POST",
          body: JSON.stringify({ screener_key: scrSel.value, freq: freqSel.value, group: grpSel.value, confirm: true }),
        });
        toast(`${res.status}: ${res.trendlyne_status || res.reason || res.screener}`, res.status === "queued" ? "ok" : "warn");
      } catch (e) { toast(`Queue failed: ${e.message}`, "err"); }
      finally { queueBtn.disabled = false; queueBtn.textContent = "Queue 1 Backtest"; }
    },
  });

  host.appendChild(el("div", { class: "card", style: "margin-top:14px;" }, [
    el("div", { class: "between" }, [
      el("div", { class: "row" }, [refreshBtn, syncBtn]),
      el("div", { class: "row" }, [scrSel, freqSel, grpSel, queueBtn]),
    ]),
  ]));

  const fmtNum = (v, d = 2, suf = "") => (typeof v === "number" && Number.isFinite(v) ? `${v.toFixed(d)}${suf}` : "—");
  const tb = el("tbody");
  for (const r of results) {
    const vText = String(r.verdict || "");
    const verdictCls = vText.includes("ROBUST_CANDIDATE")
      ? "green"
      : (vText.includes("HIGH_DRAWDOWN") || vText.includes("OUTLIER_DRIVEN"))
        ? "rose"
        : (vText.includes("CONCENTRATED") || vText.includes("MICROCAP_LIQUIDITY"))
          ? "amber"
          : "";
    tb.appendChild(el("tr", { class: r.bias_warning ? "row-warn" : "" }, [
      el("td", {}, el("button", {
        class: "ticker-link",
        style: "font-size:12px;",
        text: r.label,
        onclick: () => openDrawer(`Backtest: ${r.label}`, r),
      })),
      el("td", { class: "mono", text: r.freq || "—" }),
      el("td", { class: "mono", text: fmtNum(r.gross_cagr_pct, 2, "%") }),
      el("td", { class: "mono", text: fmtNum(r.net_cagr_1pct_rt, 2, "%") }),
      el("td", { class: "mono", text: fmtNum(r.max_drawdown_pct, 1, "%") }),
      el("td", { class: "mono", text: fmtNum(r.avg_stocks_per_period, 1) }),
      el("td", { class: "mono", text: typeof r.median_trade_pct === "number" ? `${r.median_trade_pct >= 0 ? "+" : ""}${r.median_trade_pct.toFixed(2)}%` : "—" }),
      el("td", { class: "mono", text: typeof r.ex_top5_mean_pct === "number" ? `${r.ex_top5_mean_pct >= 0 ? "+" : ""}${r.ex_top5_mean_pct.toFixed(2)}%` : "—" }),
      el("td", { class: "mono", text: fmtNum(r.annualized_turnover_pct, 0, "%") }),
      el("td", {}, el("span", { class: `badge ${r.tax_bucket === "LTCG" ? "green" : "amber"}`, text: r.tax_bucket || "—" })),
      el("td", {}, el("div", { class: "badges-row", style: "margin:0;" }, [
        el("span", { class: `badge ${verdictCls}`, text: vText || "—" }),
        r.bias_warning ? el("span", { class: "badge rose", text: "SURVIVORSHIP BIAS" }) : null,
      ])),
    ]));
  }
  host.appendChild(el("div", { class: "table-wrap", style: "margin-top:14px;" }, el("table", {}, [
    el("thead", {}, el("tr", {}, ["Run", "Freq", "Gross", "Net 1% RT", "MaxDD", "Avg Stks", "Median", "Ex-Top5%", "Ann TO", "Tax", "Verdict"].map((h) => el("th", { text: h })))),
    tb,
  ])));

  const blockerEntries = Object.entries(data.blockers || {});
  if (blockerEntries.length) {
    host.appendChild(el("div", { class: "card", style: "margin-top:14px;" }, [
      el("h3", { style: "margin:0 0 8px;font-size:14px;", text: "Non-Backtestable Trendlyne Fields" }),
      ...blockerEntries.map(([k, msg]) => el("div", { class: "muted", style: "font-size:12px;margin:4px 0;", text: `${k}: ${msg}` })),
    ]));
  }

  // Copy-pasteable verbatim backtestable twin queries + honest pass bar
  const twinQueries = [
    {
      title: "Twin 1 — quality_growth (Liquid, Low-Debt, Quality Gate)",
      why: "Tests if D/E <= 0.5 + liquidity flips old median (-0.63%) & ex-Top5% (+0.10%) solidly positive.",
      query: [
        "Market Capitalization >= 500",
        "AND Current Price >= 50",
        "AND Consolidated 30day average end of day volume >= 50000",
        "AND Trendlyne Durability Score >= 65",
        "AND Trendlyne Valuation Score >= 45",
        "AND PE TTM Price to Earnings > 0",
        "AND PE TTM Price to Earnings <= 35",
        "AND ROE Annual % >= 15",
        "AND ROCE Annual % >= 15",
        "AND Total Debt to Total Equity Annual <= 0.5",
        "AND Piotroski Score >= 7",
        "AND Promoter holding pledge percentage % Qtr <= 5",
        "AND Revenue Growth Annual YoY % > 5",
        "AND Net Profit Annual YoY Growth % > 5",
      ].join("\n"),
    },
    {
      title: "Twin 2 — under_valued (No Microcap Fantasy)",
      why: "Tests how much of All NSE 12M #600194 (28.14% net, 64.89% DD) survives real size/liquidity floors.",
      query: [
        "Market Capitalization >= 500",
        "AND Current Price >= 50",
        "AND Consolidated 30day average end of day volume >= 50000",
        "AND Trendlyne Durability Score >= 55",
        "AND Trendlyne Valuation Score >= 60",
        "AND PE TTM Price to Earnings > 0",
        "AND PE TTM Price to Earnings <= 25",
        "AND Total Debt to Total Equity Annual <= 1",
        "AND Promoter holding pledge percentage % Qtr <= 10",
        "AND Net Profit Annual YoY Growth % > 0",
      ].join("\n"),
    },
    {
      title: "Twin 3 — ocf_compounders_5y (Without Blocked Dividend Yield)",
      why: "Tests your defensive BULL_PULLBACK / BEAR_DEFENSIVE cash-flow compounder thesis on 13.8Y data.",
      query: [
        "Market Capitalization >= 500",
        "AND Current Price >= 50",
        "AND Consolidated 30day average end of day volume >= 50000",
        "AND Trendlyne Durability Score >= 65",
        "AND Cash from Operating Activity Annual > 0",
        "AND Cash from Operating Activity Annual 1Yr Ago > 0",
        "AND Cash from Operating Activity Annual 2Yr Ago > 0",
        "AND Cash from Operating Activity Annual 3Yr Ago > 0",
        "AND Cash from Operating Activity Annual 4Yr Ago > 0",
        "AND Operating Cash Flow 5Yr Growth % >= 10",
        "AND Total Debt to Total Equity Annual <= 0.75",
        "AND Promoter holding pledge percentage % Qtr <= 5",
      ].join("\n"),
    },
  ];
  host.appendChild(el("div", { class: "card stack", style: "margin-top:14px;" }, [
    el("div", { class: "between" }, [
      el("h3", { style: "margin:0;font-size:14px;", text: "How to Backtest Properly (Verbatim Backtestable Twins)" }),
      el("span", { class: "badge sky", text: "All NSE · 12M → 6M → 3M" }),
    ]),
    el("div", { class: "muted", style: "font-size:12px;", text: "1) Create Screener in Trendlyne & paste query below. 2) Run Backtest on All NSE (never SMALLCAP — survivorship bias) at 12M, then 6M & 3M. 3) Save CSV to exports/backtest_<name>.csv & click 'Refresh Local CSVs'. Pass bar: Net 1% RT > Nifty500 (~13–14%), Median > +5%, Ex-Top5% > +5%, 12M LTCG holds up vs 3M STCG." }),
    ...twinQueries.map((tq) => el("div", { class: "card stack", style: "gap:6px;background:var(--bg-soft);" }, [
      el("div", { class: "between" }, [
        el("div", {}, [
          el("div", { style: "font-weight:700;font-size:13px;", text: tq.title }),
          el("div", { class: "muted", style: "font-size:11.5px;", text: tq.why }),
        ]),
        el("button", {
          class: "ghost-btn",
          style: "padding:4px 10px;font-size:11.5px;",
          text: "Copy Query",
          onclick: async () => {
            try {
              await navigator.clipboard.writeText(tq.query);
              toast(`Copied ${tq.title}`, "ok");
            } catch {
              openDrawer(tq.title, tq.query);
            }
          },
        }),
      ]),
      el("pre", { style: "margin:0;padding:8px;max-height:110px;overflow:auto;background:var(--bg-elev);border:1px solid var(--border);border-radius:7px;font-family:var(--mono);font-size:11px;white-space:pre-wrap;", text: tq.query }),
    ])),
  ]));
}

// ---------------------------------------------------------------------------
// 3. RUN LAB VIEW (Live SSE + Sandbox)
// ---------------------------------------------------------------------------
async function renderLabView() {
  const host = document.getElementById("view-lab");
  clear(host);
  if (!state.screenersCfg) state.screenersCfg = await api("/api/config/screeners");

  const goalInp = el("input", { type: "text", style: "width:100%;", value: "Find durable, reasonably valued Indian equities suited to the current market regime and selected horizon" });
  const horizons = state.screenersCfg.horizons || {};
  const hzSel = el("select", { style: "width:100%;" },
    Object.keys(horizons).length
      ? Object.entries(horizons).map(([k, v]) => el("option", { value: k, text: v.label || k }))
      : [el("option", { value: "auto", text: "Auto (Balanced by Regime)" })]
  );
  const profiles = state.screenersCfg.profiles || {};
  const scrSel = el("select", { style: "width:100%;" }, [
    el("option", { value: "", text: "Auto (Commander decides from regime & mood)" }),
    ...Object.keys(state.screenersCfg.screeners || {}).map((k) => {
      const p = profiles[k] || {};
      const fit = Array.isArray(p.regime_fit) ? ` [${p.regime_fit.join("/")}]` : "";
      return el("option", { value: k, text: `${k}${fit}` });
    }),
  ]);
  const dryChk = el("input", { type: "checkbox", checked: "checked", id: "lab-dry" });
  const repChk = el("input", { type: "checkbox", checked: "checked", id: "lab-rep" });
  const retryChk = el("input", { type: "checkbox", id: "lab-retry" });
  const budgetInp = el("input", { type: "number", min: "4", max: "25", value: String(state.screenersCfg.default_max_page_loads || 18), style: "width:80px;" });
  const feed = el("div", { class: "live-feed" }, [el("div", { class: "empty", text: "Live node events will stream here via SSE when you start a scan." })]);
  const startBtn = el("button", { class: "btn", text: "Start Live Scan" });

  // Manual click-only Single-Stock Deep Research card (0 auto-runs, 0 watchlist writes)
  const srTicker = el("input", { type: "text", placeholder: "Ticker (e.g. HINDZINC, PETRONET)", style: "min-width:220px;" });
  const srHz = el("select", {}, [
    el("option", { value: "long_term", text: "Long-Term" }),
    el("option", { value: "positional_1m", text: "1-3M Positional" }),
    el("option", { value: "swing_1w", text: "1-Week Swing" }),
  ]);
  const srLlm = el("input", { type: "checkbox", checked: "checked", id: "sr-llm" });
  const srBtn = el("button", {
    class: "btn",
    text: "Research This Stock",
    onclick: async () => {
      const sym = srTicker.value.trim().toUpperCase();
      if (!sym) return toast("Enter a ticker to research", "warn");
      srBtn.disabled = true;
      srBtn.textContent = `Researching ${sym}...`;
      try {
        const res = await api(`/api/stocks/${encodeURIComponent(sym)}/research`, {
          method: "POST",
          body: JSON.stringify({ horizon: srHz.value, use_llm: srLlm.checked, confirm: true }),
        });
        toast(`${sym}: ${res.evaluation?.conviction_score ?? "?"}/10 (${res.evaluation?.recommended_action || "done"})`, "ok");
        openDrawer(`${sym} — Deep Research (${res.horizon})`, res.markdown || res);
      } catch (e) {
        toast(`Research failed: ${e.message}`, "err");
      } finally {
        srBtn.disabled = false;
        srBtn.textContent = "Research This Stock";
      }
    },
  });
  host.appendChild(el("div", { class: "card", style: "margin-bottom:14px;" }, [
    el("div", { class: "between" }, [
      el("div", {}, [
        el("h3", { style: "margin:0;font-size:14px;", text: "Single-Stock Deep Research (Button Only)" }),
        el("div", { class: "muted", style: "font-size:12px;", text: "Runs Trendlyne snapshot + financials + shareholding + Upstox + filings + Analyst/Critic/Verifier on one stock. Never mutates watchlists." }),
      ]),
      el("div", { class: "row" }, [srTicker, srHz, el("label", { class: "row", style: "gap:5px;font-size:12px;" }, [srLlm, "Use LLM"]), srBtn]),
    ]),
  ]));

  startBtn.addEventListener("click", async () => {
    startBtn.disabled = true;
    clear(feed);
    try {
      const res = await api("/api/runs/start", {
        method: "POST",
        body: JSON.stringify({
          goal: goalInp.value.trim(),
          horizon: hzSel.value || "auto",
          dry_run: dryChk.checked,
          report_only: repChk.checked,
          allow_retry: retryChk.checked,
          screener_override: scrSel.value || null,
          max_page_loads: Number(budgetInp.value || 18),
          confirm: true,
        }),
      });
      toast(`Started ${res.thread_id}`, "ok");
      state.activeThreadId = res.thread_id;
      if (state.activeSource) state.activeSource.close();
      const es = new EventSource(res.stream_url);
      state.activeSource = es;
      es.onmessage = (evt) => {
        const msg = JSON.parse(evt.data);
        if (msg.event === "stream_end") {
          es.close();
          startBtn.disabled = false;
          refreshHealth();
          return;
        }
        const line = msg.event === "node_update"
          ? ` ${msg.summary || "completed"}`
          : ` ${msg.message || msg.error || ""}`;
        feed.appendChild(el("div", { class: "note-line" }, [
          el("strong", { text: msg.node || msg.event }),
          document.createTextNode(line),
        ]));
        feed.scrollTop = feed.scrollHeight;
        if (msg.event === "paused" || msg.event === "done") {
          feed.appendChild(el("button", {
            class: "btn",
            style: "align-self:flex-start;margin-top:6px;",
            text: `Open ${res.thread_id} in Story View`,
            onclick: () => { state.activeThreadId = res.thread_id; switchView("story"); },
          }));
        }
      };
      es.onerror = () => { es.close(); startBtn.disabled = false; };
    } catch (err) {
      toast(err.message, "err");
      startBtn.disabled = false;
    }
  });

  // Single-ticker read-only sandbox
  const pTicker = el("input", { type: "text", placeholder: "Ticker (e.g. INFY)", style: "width:140px;" });
  const pMode = el("select", {}, [
    "filings", "upstox", "snapshot", "buy_sell_zone", "shareholding",
    "monthly_mf", "financials", "deals", "research_reports", "corporate_actions",
    "delivery", "consensus", "insider_sast",
  ].map((m) => el("option", { value: m, text: m })));
  const pOut = el("pre", { class: "drawer-pre", style: "max-height:220px;background:var(--bg-soft);border-radius:9px;margin-top:10px;", text: "Probe result appears here." });
  const pBtn = el("button", {
    class: "ghost-btn",
    text: "Run Read-Only Probe",
    onclick: async () => {
      pOut.textContent = "Running...";
      try {
        const res = await api("/api/sandbox/probe", {
          method: "POST",
          body: JSON.stringify({ ticker: pTicker.value.trim().toUpperCase(), mode: pMode.value, confirm: true }),
        });
        pOut.textContent = JSON.stringify(res, null, 2);
      } catch (err) {
        pOut.textContent = `Error: ${err.message}`;
      }
    },
  });

  host.appendChild(el("div", { class: "grid-2" }, [
    el("div", { class: "card stack" }, [
      el("div", { style: "font-weight:700;", text: "Launch Scan (SSE Live Stream)" }),
      el("label", { class: "muted", text: "Research Goal" }), goalInp,
      el("label", { class: "muted", text: "Investment Timeline / Horizon" }), hzSel,
      el("label", { class: "muted", text: "Screener Override" }), scrSel,
      el("div", { class: "row", style: "flex-wrap:wrap;gap:12px;" }, [
        el("label", { class: "row" }, [dryChk, document.createTextNode("Dry-Run (no watchlist writes)")]),
        el("label", { class: "row" }, [repChk, document.createTextNode("Report Only")]),
        el("label", { class: "row" }, [retryChk, document.createTextNode("Allow Pass 2 backup retry")]),
      ]),
      el("div", { class: "row" }, [el("span", { class: "muted", text: "Max Page Loads:" }), budgetInp]),
      startBtn,
    ]),
    el("div", { class: "card stack" }, [
      el("div", { style: "font-weight:700;", text: "Single-Ticker Read-Only Sandbox" }),
      el("div", { class: "muted", text: "Test filings, Upstox technicals, or live Trendlyne sections on 1 stock without running a full scan." }),
      el("div", { class: "row" }, [pTicker, pMode, pBtn]),
      pOut,
    ]),
  ]));
  host.appendChild(el("div", { style: "margin-top:16px;" }, [
    el("div", { class: "speaker", style: "margin-bottom:6px;", text: "Live Event Stream" }),
    feed,
  ]));
}

// ---------------------------------------------------------------------------
// 4. CURIOSITY & TOOL LAB VIEW
// ---------------------------------------------------------------------------
async function renderCuriosityView() {
  const host = document.getElementById("view-curiosity");
  const actions = document.getElementById("topbar-actions");
  clear(actions);
  actions.appendChild(el("button", {
    class: "ghost-btn",
    text: "Run Scout (0 Tokens)",
    onclick: async () => {
      try {
        await api("/api/scout/run", { method: "POST", body: JSON.stringify({ offline: true, dynamic: false, stage_top: 0, confirm: true }) });
        toast("Offline Scout memo refreshed.", "ok");
        renderCuriosityView();
      } catch (err) { toast(err.message, "err"); }
    },
  }));
  actions.appendChild(el("button", {
    class: "btn",
    text: "Run Dynamic Scout",
    onclick: async () => {
      toast("Running Dynamic Scout...", "info");
      try {
        await api("/api/scout/run", { method: "POST", body: JSON.stringify({ offline: false, dynamic: true, stage_top: 1, confirm: true }) });
        toast("Dynamic Scout complete — check staged tools.", "ok");
        renderCuriosityView();
      } catch (err) { toast(err.message, "err"); }
    },
  }));

  clear(host);
  let data;
  try {
    data = await api("/api/curiosity");
  } catch (err) {
    host.appendChild(el("div", { class: "card empty", text: `Failed to load Curiosity data: ${err.message}` }));
    return;
  }
  const memo = data.latest_memo;
  const mpct = memo?.audit?.metrics_pct || {};
  if (memo?.timestamp) {
    document.getElementById("view-subtitle").textContent =
      `Snapshot memo: ${memo.timestamp} (click Run Scout to refresh against latest DBs)`;
  }

  const unpromoted = data.unpromoted_staged_count ?? (data.staged_tools || []).filter((s) => !s.already_approved).length;
  const dupCount = (data.staged_tools || []).length - unpromoted;
  const pluginCount = data.approved_plugin_count ?? (data.approved_plugins || []).length;
  const cErr = renderErrorBanner(data.errors, "Curiosity / Tool Data Error");
  if (cErr) host.appendChild(cErr);
  const catPct = mpct.full_catalog_coverage_pct;
  const fkPct = mpct.falling_knife_pct;
  const truncPct = mpct.truncated_report_pct;
  const usedCnt = memo?.audit?.coverage?.used_param_count;
  const fullCnt = memo?.audit?.coverage?.full_catalog_size;
  host.appendChild(el("div", { class: "grid-4" }, [
    makeStat("Catalog Coverage (Memo)", catPct != null ? `${catPct}%` : "n/a", `${usedCnt ?? "—"}/${fullCnt ?? "—"} (${memo?.timestamp || "no memo"})`, catPct ?? null),
    makeStat("Falling Knife Share (Memo)", fkPct != null ? `${fkPct}%` : "n/a", `Snapshot: ${memo?.timestamp || "none"}`, fkPct ?? null, "warn"),
    makeStat("Truncated Reports (Memo)", truncPct != null ? `${truncPct}%` : "n/a", "10-row legacy exports", truncPct ?? null, (truncPct ?? 0) > 25 ? "danger" : "good"),
    makeStat("Staged (Unpromoted)", `${unpromoted} (+${dupCount} dup)`, `${pluginCount} plugin(s) · ${(data.approved_tools || []).length} core files`),
  ]));

  // Trendlyne Semantic Atlas, Bi-Temporal PIT Memory & Read-Only Sync Diff (Phase 1+2)
  const atlasCard = el("div", { class: "card stack", style: "margin-top:14px;" }, [
    el("div", { class: "muted", style: "font-size:12px;", text: "Loading Trendlyne Atlas, PIT Memory & Sync Diff..." }),
  ]);
  host.appendChild(atlasCard);
  api("/api/atlas").then((atl) => {
    clear(atlasCard);
    const as = atl.summary || {};
    const ps = atl.pit_summary || {};
    const sd = atl.screener_drift || {};
    const lc = as.by_lifecycle || {};
    const wlOut = el("div", { class: "muted", style: "font-size:12px;margin-top:6px;", text: "Zero writes: click to diff local active Bench vs your live Trendlyne Watchlist." });
    const wlBtn = el("button", {
      class: "ghost-btn",
      style: "padding:4px 10px;font-size:11.5px;",
      text: "Check Live Watchlist Diff (Read-Only)",
      onclick: async () => {
        wlBtn.disabled = true; wlBtn.textContent = "Checking...";
        try {
          const r = await api("/api/sync/diff", { method: "POST", body: JSON.stringify({ include_live_watchlist: true, confirm: true }) });
          clear(wlOut);
          const pr = r.watchlist_probe || {};
          const wd = r.watchlist_diff;
          if (!wd) {
            wlOut.appendChild(el("span", { class: "badge amber", text: `${pr.status || "unavailable"}: ${pr.note || "no tickers read"}` }));
          } else {
            wlOut.appendChild(el("div", { class: "badges-row", style: "margin-top:4px;" }, [
              el("span", { class: `badge ${wd.status === "SYNCED" ? "green" : "amber"}`, text: `Watchlist ${wd.status}` }),
              el("span", { class: "badge", text: `Matched: ${wd.matched.length}` }),
              el("span", { class: `badge ${wd.only_on_bench.length ? "amber" : ""}`, text: `Only Bench (${wd.only_on_bench.length}): ${wd.only_on_bench.slice(0, 6).join(", ") || "none"}` }),
              el("span", { class: `badge ${wd.only_on_trendlyne.length ? "sky" : ""}`, text: `Only TL (${wd.only_on_trendlyne.length}): ${wd.only_on_trendlyne.slice(0, 6).join(", ") || "none"}` }),
            ]));
          }
        } catch (e) { wlOut.textContent = `Watchlist diff error: ${e.message}`; }
        finally { wlBtn.disabled = false; wlBtn.textContent = "Check Live Watchlist Diff (Read-Only)"; }
      },
    });
    const driftItems = (sd.items || []).filter((it) => it.status !== "NO_EXPORT");
    const driftBadges = driftItems.slice(0, 8).map((it) =>
      el("span", {
        class: `badge ${it.status === "SYNCED" ? "green" : "rose"}`,
        title: (it.missing_columns || []).length ? `Missing: ${it.missing_columns.join(", ")}` : (it.csv_file || ""),
        text: `${it.name}: ${it.status}${it.missing_columns?.length ? ` (${it.missing_columns.length} miss)` : ""}`,
      })
    );
    atlasCard.appendChild(el("div", { class: "between", style: "flex-wrap:wrap;gap:8px;" }, [
      el("div", { style: "font-weight:700;font-size:14px;", text: "Trendlyne Semantic Atlas, PIT Memory & Sync Diff" }),
      wlBtn,
    ]));
    atlasCard.appendChild(el("div", { class: "badges-row", style: "margin-top:4px;" }, [
      el("span", { class: "badge green", text: `Atlas: ${as.total_features ?? 0} features (${lc.PROMOTED_SYNCED ?? 0} synced · ${lc.DISCOVERED ?? 0} discovered · ${lc.PAYWALLED_LOCAL_TWIN ?? 0} twin)` }),
      el("span", { class: "badge sky", text: `Ontology: ${as.ontology_parameters ?? 0} params · ${as.semantic_rules_count ?? 0} rules` }),
      el("span", { class: "badge", text: `PIT Ledger: ${ps.total_rows ?? 0} rows · ${ps.unique_tickers ?? 0} tickers` }),
      el("span", { class: `badge ${(sd.drift_count ?? 0) > 0 ? "rose" : "green"}`, text: `Screener Drift: ${sd.synced_count ?? 0} synced · ${sd.drift_count ?? 0} drift · ${sd.no_export_count ?? 0} unexported` }),
    ]));
    if (driftBadges.length) {
      atlasCard.appendChild(el("div", { class: "badges-row", style: "margin-top:4px;" }, driftBadges));
    }
    atlasCard.appendChild(wlOut);
  }).catch((e) => {
    clear(atlasCard);
    atlasCard.appendChild(el("div", { class: "muted", style: "font-size:12px;", text: `Atlas unavailable: ${e.message}` }));
  });

  // Quick-access Tool Search, Catalog Search, Memory & Staging-Only Builders ABOVE the 19-card grid
  const tsInp = el("input", { type: "search", placeholder: "Search existing tools (e.g. dividend yield low debt)", style: "flex:1;min-width:220px;" });
  const tsOut = el("div", { class: "muted", style: "font-size:12px;margin-top:8px;", text: "Searches builtin, approved, and staging tools via tool_smith." });
  const tsBtn = el("button", {
    class: "ghost-btn",
    text: "Search Tools",
    onclick: async () => {
      try {
        const res = await api(`/api/tools/search?q=${encodeURIComponent(tsInp.value.trim())}`);
        clear(tsOut);
        if (!(res.matches || []).length) {
          tsOut.textContent = "No matching tools found.";
        } else {
          tsOut.appendChild(el("div", { class: "badges-row" }, res.matches.map((m) =>
            el("span", { class: `badge ${m.status === "approved" ? "green" : "sky"}`, text: `${m.name} (${m.status}, score ${m.score})` })
          )));
        }
      } catch (e) { tsOut.textContent = `Error: ${e.message}`; }
    },
  });
  const catInp = el("input", { type: "search", placeholder: "Search Trendlyne India catalog (e.g. ROE, Piotroski)", style: "flex:1;min-width:220px;" });
  const catOut = el("div", { class: "muted", style: "font-size:12px;margin-top:8px;", text: "Searches verbatim data/trendlyne_params_india.json." });
  const catBtn = el("button", {
    class: "ghost-btn",
    text: "Search Catalog",
    onclick: async () => {
      try {
        const res = await api(`/api/catalog/search?q=${encodeURIComponent(catInp.value.trim())}`);
        clear(catOut);
        if ((res.errors || []).length) { catOut.textContent = res.errors.join("; "); return; }
        catOut.appendChild(el("div", { class: "muted", style: "margin-bottom:6px;", text: `Showing ${(res.items || []).length} of ${res.total_catalog || 0} catalog params` }));
        catOut.appendChild(el("button", { class: "ghost-btn", style: "padding:3px 8px;font-size:11px;", text: "Open JSON Results", onclick: () => openDrawer(`Catalog Search: ${res.query}`, res.items) }));
      } catch (e) { catOut.textContent = `Error: ${e.message}`; }
    },
  });
  host.appendChild(el("div", { class: "grid-2", style: "margin-top:16px;" }, [
    el("div", { class: "card stack" }, [
      el("h3", { style: "margin:0;font-size:14px;", text: "Reuse-First Tool Search (tool_smith)" }),
      el("div", { class: "row" }, [tsInp, tsBtn]),
      tsOut,
    ]),
    el("div", { class: "card stack" }, [
      el("h3", { style: "margin:0;font-size:14px;", text: "Trendlyne Parameter Catalog" }),
      el("div", { class: "row" }, [catInp, catBtn]),
      catOut,
    ]),
  ]));

  const btReq = el("input", { type: "text", placeholder: "e.g. Low debt high ROE compounders with Piotroski >= 7", style: "flex:1;min-width:240px;" });
  const btForce = el("input", { type: "checkbox" });
  const btBtn = el("button", {
    class: "btn",
    text: "Build Staged Tool",
    onclick: async () => {
      if (!btReq.value.trim()) return toast("Enter a requirement first", "warn");
      if (!window.confirm("Draft & verify a new Tier-A tool in tl_tools/staging/? (Never auto-promotes)")) return;
      btBtn.disabled = true; btBtn.textContent = "Building...";
      try {
        const res = await api("/api/builders/tool", { method: "POST", body: JSON.stringify({ requirement: btReq.value.trim(), force_new: btForce.checked, confirm: true }) });
        toast(res.status === "existing_matches" ? "Existing tool matches found" : `Staged '${res.name}'`, res.status === "staged" ? "ok" : "warn");
        openDrawer(`Tool Smith: ${res.name || res.status}`, res);
        if (res.status === "staged") renderCuriosityView();
      } catch (e) { toast(e.message, "err"); }
      finally { btBtn.disabled = false; btBtn.textContent = "Build Staged Tool"; }
    },
  });
  const sbName = el("input", { type: "text", placeholder: "snake_case_name", style: "width:160px;" });
  const sbGoal = el("input", { type: "text", placeholder: "Screener goal (e.g. Quality midcaps with YoY growth)", style: "flex:1;min-width:200px;" });
  const sbTrack = el("select", {}, ["long_term", "swing"].map((t) => el("option", { value: t, text: t })));
  const sbBtn = el("button", {
    class: "btn",
    text: "Build Screener Spec",
    onclick: async () => {
      if (!sbName.value.trim() || !sbGoal.value.trim()) return toast("Enter name and goal", "warn");
      if (!window.confirm(`Stage custom screener '${sbName.value.trim()}' in tl_tools/staging/?`)) return;
      sbBtn.disabled = true; sbBtn.textContent = "Building...";
      try {
        const res = await api("/api/builders/screener", { method: "POST", body: JSON.stringify({ name: sbName.value.trim(), goal: sbGoal.value.trim(), track: sbTrack.value, confirm: true }) });
        toast(`Staged screener '${res.name}'`, "ok");
        openDrawer(`Screener Builder: ${res.name}`, res);
        renderCuriosityView();
      } catch (e) { toast(e.message, "err"); }
      finally { sbBtn.disabled = false; sbBtn.textContent = "Build Screener Spec"; }
    },
  });
  const ppName = el("input", { type: "text", placeholder: "connector_name", style: "width:150px;" });
  const ppUrl = el("input", { type: "text", placeholder: "https://allowlisted-url...", style: "flex:1;min-width:220px;" });
  const ppTtl = el("input", { type: "number", step: "0.5", value: "4", style: "width:70px;" });
  const ppBtn = el("button", {
    class: "ghost-btn",
    text: "Profile & Stage Connector",
    onclick: async () => {
      if (!ppName.value.trim() || !ppUrl.value.trim()) return toast("Enter name and https:// URL", "warn");
      if (!window.confirm(`Profile URL and stage Tier-B connector '${ppName.value.trim()}'? (Never auto-promotes)`)) return;
      ppBtn.disabled = true; ppBtn.textContent = "Profiling...";
      try {
        const res = await api("/api/builders/connector", { method: "POST", body: JSON.stringify({ name: ppName.value.trim(), url: ppUrl.value.trim(), ttl_hours: Number(ppTtl.value || 4), confirm: true }) });
        toast(`Connector result: ${res.status}`, res.status === "handoff_ticket" ? "warn" : "ok");
        openDrawer(`Page Profiler: ${ppName.value.trim()}`, res);
        renderCuriosityView();
      } catch (e) { toast(e.message, "err"); }
      finally { ppBtn.disabled = false; ppBtn.textContent = "Profile & Stage Connector"; }
    },
  });
  host.appendChild(el("div", { class: "card stack", style: "margin-top:14px;" }, [
    el("div", { class: "between" }, [
      el("h3", { style: "margin:0;font-size:14px;", text: "On-Demand Builders (Staging Only · Never Auto-Promotes)" }),
      el("div", { class: "row" }, [
        el("button", {
          class: "ghost-btn",
          style: "padding:4px 9px;font-size:11.5px;",
          text: "Prompt Memory",
          onclick: async () => {
            try { openDrawer("Prompt Memory & Saved Screener Specs", await api("/api/memory")); }
            catch (e) { toast(e.message, "err"); }
          },
        }),
        el("span", { class: "badge amber", text: "Writes to tl_tools/staging/" }),
      ]),
    ]),
    el("div", { class: "row" }, [btReq, el("label", { class: "row", style: "font-size:11.5px;gap:4px;" }, [btForce, "Force new"]), btBtn]),
    el("div", { class: "row" }, [sbName, sbGoal, sbTrack, sbBtn]),
    el("div", { class: "row" }, [ppName, ppUrl, ppTtl, el("span", { class: "muted", style: "font-size:11px;", text: "hrs TTL" }), ppBtn]),
  ]));

  // Staged tools review
  host.appendChild(el("h3", { style: "margin:18px 0 8px;font-size:14px;", text: "Staged Tools Sandbox (AST + pytest + Human Gate)" }));
  const sg = el("div", { class: "section-grid" });
  for (const st of data.staged_tools || []) {
    const tier = String(st.risk_tier || "UNKNOWN");
    const tierLbl = tier === "TIER_B_LIVE_CONNECTOR" ? "TIER B LIVE" : tier === "TIER_A_PURE_FILTER" ? "TIER A PURE" : tier;
    const tierCls = tier === "TIER_B_LIVE_CONNECTOR" ? "amber" : tier === "TIER_A_PURE_FILTER" ? "sky" : "rose";
    sg.appendChild(el("div", { class: "card stack" }, [
      el("div", { class: "between" }, [
        el("span", { class: "mono", style: "font-weight:700;", text: st.name }),
        el("div", { class: "row", style: "gap:4px;" }, [
          el("span", { class: `badge ${tierCls}`, text: tierLbl }),
          el("span", { class: `badge ${st.ast_ok ? "green" : "rose"}`, text: st.ast_ok ? "AST OK (no pytest)" : "BLOCKED" }),
        ]),
      ]),
      el("div", { class: "muted", style: "font-size:12px;", text: st.spec_json?.description || st.menu_line }),
      st.spec_json?.trendlyne_query
        ? el("pre", { style: "margin:0;padding:8px;max-height:110px;overflow:auto;background:var(--bg-soft);border-radius:7px;font-family:var(--mono);font-size:11px;white-space:pre-wrap;", text: st.spec_json.trendlyne_query })
        : null,
      el("div", { class: "row" }, [
        el("button", { class: "ghost-btn", style: "padding:5px 10px;font-size:12px;", text: "SPEC.md", onclick: () => openDrawer(`${st.name} — SPEC.md`, st.spec_md) }),
        el("button", {
          class: "ghost-btn",
          style: "padding:5px 10px;font-size:12px;",
          text: "Verify (AST+pytest)",
          onclick: async () => {
            try {
              const res = await api(`/api/tools/${encodeURIComponent(st.name)}/check`, { method: "POST", body: JSON.stringify({ confirm: true }) });
              toast(`${st.name}: ${res.passed ? "PASSED" : "FAILED"} (${res.risk_tier || "?"})`, res.passed ? "ok" : "err");
              openDrawer(`${st.name} — Full Verification`, res);
            } catch (err) { toast(err.message, "err"); }
          },
        }),
        st.already_approved
          ? el("span", { class: "badge green", text: "PROMOTED" })
          : el("button", {
              class: "ok-btn",
              style: "padding:5px 10px;font-size:12px;",
              text: "Promote (AST+pytest)",
              onclick: async () => {
                if (!window.confirm(`Run AST + pytest and promote '${st.name}' to tl_tools/approved/?`)) return;
                try {
                  await api(`/api/tools/${encodeURIComponent(st.name)}/promote`, { method: "POST", body: JSON.stringify({ confirm: true }) });
                  toast(`Promoted '${st.name}'!`, "ok");
                  renderCuriosityView();
                } catch (err) { toast(err.message, "err"); }
              },
            }),
      ]),
    ]));
  }
  host.appendChild(sg);

  // Promoted Approved Plugins (auto-loaded with usage telemetry)
  const plugins = data.approved_plugins || [];
  if (plugins.length) {
    host.appendChild(el("h3", { style: "margin:20px 0 8px;font-size:14px;", text: `Active Promoted Plugins (${plugins.length} Auto-Loaded)` }));
    const ptb = el("tbody");
    for (const p of plugins) {
      ptb.appendChild(el("tr", {}, [
        el("td", { class: "mono", style: "font-weight:600;", text: p.name }),
        el("td", {}, el("span", { class: `badge ${p.status === "ok" ? "green" : "rose"}`, text: p.status })),
        el("td", { text: p.track || "all" }),
        el("td", { class: "mono", text: p.rank_preset || "" }),
        el("td", { class: "mono", text: `${p.runs ?? 0} runs / ${p.hits ?? 0} hits` }),
      ]));
    }
    host.appendChild(el("div", { class: "table-wrap" }, el("table", {}, [
      el("thead", {}, el("tr", {}, ["Plugin", "Status", "Track", "Preset", "Telemetry"].map((h) => el("th", { text: h })))),
      ptb,
    ])));
    if (data.plugin_telemetry_note) {
      host.appendChild(el("div", { class: "muted", style: "font-size:11.5px;margin-top:6px;", text: data.plugin_telemetry_note }));
    }
  }

  const modStats = data.approved_module_status || [];
  if (modStats.length) {
    host.appendChild(el("h3", { style: "margin:20px 0 8px;font-size:14px;", text: `Approved Python Modules (${modStats.filter((m) => m.wired).length}/${modStats.length} Wired)` }));
    host.appendChild(el("div", { class: "badges-row" }, modStats.map((m) =>
      el("span", { class: `badge ${m.wired ? "green" : "rose"}`, text: `${m.name}: ${m.wired ? "WIRED" : "UNWIRED"}` })
    )));
  }

  // Research Library
  const fws = data.research_library?.frameworks || [];
  if (fws.length) {
    host.appendChild(el("h3", { style: "margin:20px 0 8px;font-size:14px;", text: `Evidence-Backed Research Library (${fws.length} Frameworks)` }));
    const tb = el("tbody");
    for (const fw of fws) {
      tb.appendChild(el("tr", {}, [
        el("td", { style: "font-weight:600;", text: fw.name }),
        el("td", {}, el("span", { class: "badge sky", text: fw.track })),
        el("td", { class: "mono", style: "font-size:11.5px;", text: (fw.best_regimes || []).join(", ") }),
        el("td", { class: "muted", text: fw.source_basis }),
      ]));
    }
    host.appendChild(el("div", { class: "table-wrap" }, el("table", {}, [
      el("thead", {}, el("tr", {}, ["Framework", "Track", "Best Regimes", "Source Basis"].map((h) => el("th", { text: h })))),
      tb,
    ])));
  }

  // Superstar moves
  const moves = data.superstars?.moves || [];
  if (moves.length) {
    host.appendChild(el("h3", { style: "margin:20px 0 8px;font-size:14px;", text: "Cached Superstar Investor Moves (7d TTL)" }));
    const tb = el("tbody");
    for (const m of moves.slice(0, 8)) {
      tb.appendChild(el("tr", {}, [
        el("td", { style: "font-weight:600;", text: m.superstar }),
        el("td", { class: "mono muted", text: m.portfolio || "" }),
        el("td", { style: "color:var(--green);", text: m.recently_bought || "—" }),
        el("td", { style: "color:var(--rose);", text: m.recently_sold || "—" }),
      ]));
    }
    host.appendChild(el("div", { class: "table-wrap" }, el("table", {}, [
      el("thead", {}, el("tr", {}, ["Investor", "Portfolio", "Recently Bought", "Recently Sold"].map((h) => el("th", { text: h })))),
      tb,
    ])));
  }

  // Curiosity backlog (if present)
  const blItems = Array.isArray(data.backlog) ? data.backlog : (data.backlog?.items || data.backlog?.hypotheses || []);
  if (blItems.length) {
    host.appendChild(el("h3", { style: "margin:20px 0 8px;font-size:14px;", text: `Curiosity Backlog (${blItems.length})` }));
    host.appendChild(el("div", { class: "card" }, [
      el("button", { class: "ghost-btn", text: "Inspect Backlog JSON", onclick: () => openDrawer("Curiosity Backlog (data/curiosity_backlog.json)", data.backlog) }),
    ]));
  }
}

// ---------------------------------------------------------------------------
// 1A. MARKET TODAY VIEW (All 6 cached market-context modules, 0 LLM tokens)
// ---------------------------------------------------------------------------
async function renderMarketView() {
  const host = document.getElementById("view-market");
  const actions = document.getElementById("topbar-actions");
  clear(actions);

  const pubBtn = el("button", {
    class: "ghost-btn",
    text: "Refresh Public Feeds",
    onclick: async () => {
      pubBtn.disabled = true;
      pubBtn.textContent = "Refreshing...";
      try {
        const res = await api("/api/market/refresh", { method: "POST", body: JSON.stringify({ include_pulse: false, confirm: true }) });
        toast((res.errors || []).length ? `Partial: ${res.errors.join("; ")}` : "Macro, sentiment & NSE events refreshed", (res.errors || []).length ? "warn" : "ok");
        renderMarketView();
      } catch (e) { toast(e.message, "err"); }
      finally { pubBtn.disabled = false; pubBtn.textContent = "Refresh Public Feeds"; }
    },
  });
  const cdpBtn = el("button", {
    class: "btn",
    text: "Refresh All (+Trendlyne CDP)",
    onclick: async () => {
      cdpBtn.disabled = true;
      cdpBtn.textContent = "Refreshing...";
      try {
        const res = await api("/api/market/refresh", { method: "POST", body: JSON.stringify({ include_pulse: true, confirm: true }) });
        toast((res.errors || []).length ? `Partial: ${res.errors.join("; ")}` : "All market caches refreshed", (res.errors || []).length ? "warn" : "ok");
        renderMarketView();
      } catch (e) { toast(e.message, "err"); }
      finally { cdpBtn.disabled = false; cdpBtn.textContent = "Refresh All (+Trendlyne CDP)"; }
    },
  });
  actions.appendChild(pubBtn);
  actions.appendChild(cdpBtn);

  clear(host);
  let data;
  try {
    data = await api("/api/market");
  } catch (err) {
    host.appendChild(el("div", { class: "card empty", text: `Failed to load market cache: ${err.message}` }));
    return;
  }
  const mErr = renderErrorBanner(data.errors, "Market Cache Error");
  if (mErr) host.appendChild(mErr);

  const reg = data.regime || {};
  const mp = data.market_pulse || {};
  const gm = data.global_macro || {};
  const mmi = data.tickertape_mmi || {};
  const cnn = data.cnn_fear_greed || {};
  const cm = data.cache_meta || {};

  host.appendChild(el("div", { class: "grid-4" }, [
    makeStat("Regime", reg.sub_regime || reg.stance || "UNKNOWN", `${reg.stance || "?"} · 1D: ${reg.tape_1d || "?"} · Trend: ${reg.structural_trend || "?"}`),
    makeStat("Global Macro", gm.backdrop?.stance || "—", cm.global_macro?.age_hours != null ? `Cached ${cm.global_macro.age_hours}h ago` : "Not cached"),
    makeStat("India MMI / US F&G", mmi.value != null ? `${Number(mmi.value).toFixed(1)} / ${cnn.score != null ? Number(cnn.score).toFixed(1) : "—"}` : "—", `${mmi.zone || "?"} / ${cnn.rating || "?"}`),
    makeStat("Guards Cached", `${data.asm_gsm_count || 0} ASM · ${data.upcoming_events_count || 0} NSE`, `Insights ${data.insights_count || 0} · Results ${data.rapid_results_count || 0}`),
  ]));

  const rpb = data.regime_playbook;
  if (reg.hysteresis_pending) {
    host.appendChild(el("div", { class: "gap-banner", style: "margin-top:12px;" }, [
      el("span", { class: "badge amber", style: "margin-right:8px;", text: "Hysteresis Pending" }),
      document.createTextNode(`Regime shift awaiting 2nd session confirmation: ${reg.hysteresis_pending} (holding ${reg.sub_regime}).`),
    ]));
  }
  if (rpb && (rpb.allowed_screeners || []).length) {
    host.appendChild(el("div", { class: "card stack", style: "margin-top:14px;gap:8px;" }, [
      el("div", { class: "between" }, [
        el("span", { style: "font-weight:700;font-size:13.5px;", text: `Strategy Playbook: ${rpb.sub_regime}` }),
        el("span", { class: `badge ${rpb.block_breakouts ? "amber" : "green"}`, text: rpb.block_breakouts ? "Breakouts BLOCKED" : "Breakouts ALLOWED" }),
      ]),
      el("div", { class: "muted", style: "font-size:12.5px;", text: rpb.posture || "" }),
      el("div", { class: "badges-row", style: "margin-top:0;" }, [
        el("span", { class: "muted", style: "font-size:11.5px;align-self:center;", text: "Allowed Screeners:" }),
        ...rpb.allowed_screeners.map((k) => el("span", { class: `badge ${k === rpb.preferred_screener ? "sky" : ""}`, text: k === rpb.preferred_screener ? `${k} (preferred)` : k })),
      ]),
    ]));
  }

  const mps = data.proven_signals || null;
  if (mps && (mps.nifty50_dip || mps.nifty500_dip)) {
    const dipRows = [mps.nifty50_dip, mps.nifty500_dip].filter(Boolean);
    const tierBadgeCls = (tier) => (tier === "STRONG_DIP" || tier === "DIP_ZONE") ? "green" : (tier === "NORMAL_PULLBACK" ? "sky" : "");
    host.appendChild(el("div", { class: "card stack", style: "margin-top:14px;gap:8px;" }, [
      el("div", { class: "between" }, [
        el("span", { style: "font-weight:700;font-size:13.5px;", text: "Market Dip Signal (≥10% / ≥15% off 52W High)" }),
        el("span", { class: `badge ${dipRows.some((x) => x.dip_active) ? "green" : ""}`, text: dipRows.some((x) => x.dip_active) ? "DIP ZONE ACTIVE" : "NO 10%+ DIP" }),
      ]),
      el("div", { class: "grid-2", style: "gap:10px;" }, dipRows.map((d) => {
        const ddTxt = d.drawdown_52w_pct != null ? `${Number(d.drawdown_52w_pct).toFixed(2)}%` : "n/a";
        const dmaTxt = d.vs_sma200_pct != null ? `${Number(d.vs_sma200_pct) >= 0 ? "+" : ""}${Number(d.vs_sma200_pct).toFixed(2)}%` : "n/a";
        return el("div", { class: "card stack", style: "padding:10px;gap:4px;" }, [
          el("div", { class: "between" }, [
            el("strong", { text: d.label || "Index" }),
            el("span", { class: `badge ${tierBadgeCls(d.signal_tier)}`, text: d.signal_tier || "UNKNOWN" }),
          ]),
          el("div", { class: "mono", style: "font-size:13px;", text: `Drawdown vs 52WH: ${ddTxt} · vs 200-DMA: ${dmaTxt}` }),
          el("div", { class: "muted mono", style: "font-size:11.5px;", text: `Close ${d.close ?? "—"} / 52WH ${d.high_52w ?? "—"} · ${d.bars || 0} bars · as of ${d.as_of || "?"}` }),
        ]);
      })),
      el("div", { class: "muted", style: "font-size:11px;", text: mps.evidence_note || "" }),
    ]));
  }

  if ((reg.missing_signals || []).length) {
    host.appendChild(renderErrorBanner([`Missing regime signals: ${reg.missing_signals.join(", ")}`], "Incomplete Regime"));
  }
  const expiredFeeds = Object.entries(cm)
    .filter(([, meta]) => meta?.expired)
    .map(([name, meta]) => `${name} (${meta.expired_mins != null ? `${meta.expired_mins}m` : ""} past TTL)`.replace("()", ""));
  if (expiredFeeds.length) {
    host.appendChild(el("div", { class: "gap-banner" }, [
      el("strong", { text: "Expired Cache (Stale): " }),
      document.createTextNode(`${expiredFeeds.join(" · ")} — click Refresh to update.`),
    ]));
  }
  const mpDate = String(mp.captured_at || "").slice(0, 10);
  const eodDate = String(mp.broad_indices_as_of || "").slice(0, 10);
  if (mpDate && eodDate && mpDate !== eodDate) {
    host.appendChild(el("div", { class: "gap-banner" }, [
      el("strong", { text: "Date Alignment Note: " }),
      document.createTextNode(`Trendlyne pulse is ${mpDate}; Upstox completed EOD bars are ${eodDate}.`),
    ]));
  }

  // Trendlyne Pulse summary (Indices, Breadth, FII/DII, 52W Extremes)
  const idxEntries = Object.entries(mp.indices || {});
  if (idxEntries.length || mp.breadth || mp.fii_dii_net_cr) {
    const bits = [];
    if (idxEntries.length) bits.push(`Indices: ${idxEntries.map(([k, v]) => `${k} ${v}`).join(" · ")}`);
    if (mp.breadth) bits.push(`NIFTY Breadth: ${mp.breadth.advances ?? "?"}A / ${mp.breadth.declines ?? "?"}D (ratio ${mp.breadth.ratio ?? "?"})`);
    if (mp.fii_dii_net_cr) bits.push(`FII ${mp.fii_dii_net_cr.fii ?? "?"} Cr · DII ${mp.fii_dii_net_cr.dii ?? "?"} Cr`);
    if (mp.india_vix != null) bits.push(`India VIX: ${mp.india_vix}`);
    if ((mp.new_52w_high || []).length) bits.push(`52W High: ${mp.new_52w_high.join(", ")}`);
    if ((mp.new_52w_low || []).length) bits.push(`52W Low: ${mp.new_52w_low.join(", ")}`);
    host.appendChild(el("div", { class: "card stack", style: "margin-top:14px;gap:6px;" }, [
      el("div", { class: "between" }, [
        el("span", { style: "font-weight:700;font-size:13.5px;", text: `Trendlyne Market Pulse (${mp.captured_at || "?"})` }),
        data.internals_source ? el("span", { class: "badge", text: `Internals: ${data.internals_source}` }) : null,
      ]),
      ...bits.map((b) => el("div", { class: "mono muted", style: "font-size:12px;", text: b })),
    ]));
  }

  // Alpha Signals card: F&O Participants OI · Industry Earnings Breadth · Broker Upgrades/Downgrades
  const poi = data.participants_oi;
  const ir = data.industry_results;
  const ba = data.broker_actions;
  const da = data.discover_alerts;
  const gi = data.group_insider;
  const esb = data.equi_sector_breadth;
  const alphaKids = [
    el("div", { class: "between" }, [
      el("span", { style: "font-weight:700;font-size:13.5px;", text: "Alpha Signals (OI · Breadth · Earnings · Insider · Discover · Broker)" }),
      poi?.tag ? el("span", { class: `badge ${poi.tag === "SMART_MONEY_SHORT_CAUTION" ? "amber" : poi.tag === "RISK_ON_POSITIONED" ? "green" : "sky"}`, text: poi.tag }) : null,
    ]),
  ];
  if (poi?.status === "ok" && poi.summary) {
    alphaKids.push(el("div", { class: "mono muted", style: "font-size:12px;", text: `F&O OI: ${poi.summary}` }));
  }
  if (esb?.status === "ok" && esb.summary) {
    alphaKids.push(el("div", { class: "mono muted", style: "font-size:12px;", text: `Equi-Weighted Breadth: ${esb.summary}` }));
  }
  if (ir?.status === "ok" && ir.summary) {
    alphaKids.push(el("div", { class: "mono muted", style: "font-size:12px;", text: `Earnings Breadth: ${ir.summary}` }));
  }
  if (gi?.status === "ok" && gi.summary) {
    alphaKids.push(el("div", { class: "mono muted", style: "font-size:12px;", text: `Market Insider/SAST: ${gi.summary}` }));
  }
  if (da?.status === "ok") {
    const dRisks = (da.risks || []).slice(0, 4);
    const dCats = (da.catalysts || []).slice(0, 5);
    if (dRisks.length) {
      alphaKids.push(el("div", { class: "badges-row", style: "margin-top:4px;flex-wrap:wrap;" }, [
        el("span", { class: "muted", style: "font-size:11.5px;align-self:center;", text: "Discover Risks:" }),
        ...dRisks.map((r) => el("span", { class: "badge rose", text: `${r.stock} (${r.date})` })),
      ]));
    }
    if (dCats.length) {
      alphaKids.push(el("div", { class: "badges-row", style: "margin-top:2px;flex-wrap:wrap;" }, [
        el("span", { class: "muted", style: "font-size:11.5px;align-self:center;", text: "Discover Catalysts:" }),
        ...dCats.map((c) => el("span", { class: "badge sky", text: `${c.stock} (${c.date})` })),
      ]));
    }
  }
  if (ba?.status === "ok") {
    const ups = (ba.upgrades || []).slice(0, 5);
    const dns = (ba.downgrades || []).slice(0, 3);
    if (ups.length) {
      alphaKids.push(el("div", { class: "badges-row", style: "margin-top:4px;flex-wrap:wrap;" }, [
        el("span", { class: "muted", style: "font-size:11.5px;align-self:center;", text: "Broker Upgrades:" }),
        ...ups.map((u) => el("span", { class: "badge green", text: `${u.stock}${u.upside_pct != null ? ` (+${u.upside_pct}%)` : ""} · ${u.broker}` })),
      ]));
    }
    if (dns.length) {
      alphaKids.push(el("div", { class: "badges-row", style: "margin-top:2px;flex-wrap:wrap;" }, [
        el("span", { class: "muted", style: "font-size:11.5px;align-self:center;", text: "Downgrades:" }),
        ...dns.map((d) => el("span", { class: "badge rose", text: `${d.stock} · ${d.broker}` })),
      ]));
    }
  }
  if (!poi && !ir && !ba && !da && !gi && !esb) {
    alphaKids.push(el("div", { class: "muted", style: "font-size:12px;", text: "Not cached yet — click 'Refresh All (+Trendlyne CDP)' above to load Alpha Signals." }));
  }
  host.appendChild(el("div", { class: "card stack", style: "margin-top:14px;gap:6px;" }, alphaKids));

  // ASM/GSM + Upcoming NSE Events lookup
  const chkInp = el("input", { type: "text", placeholder: "Check ticker in ASM/GSM & NSE events", style: "min-width:240px;" });
  const chkOut = el("div", { class: "muted", style: "font-size:12px;", text: "Uses cached 24h ASM/GSM list & 6h NSE event calendar." });
  const chkBtn = el("button", {
    class: "ghost-btn",
    text: "Check Ticker",
    onclick: async () => {
      const sym = chkInp.value.trim().toUpperCase();
      if (!sym) return;
      try {
        const res = await api(`/api/market?ticker=${encodeURIComponent(sym)}`);
        const tc = res.ticker_check || {};
        const surv = tc.surveillance;
        const evs = tc.upcoming_events || [];
        const hasAsmCache = Boolean(res.cache_meta?.asm_gsm?.present);
        const survTxt = surv ? `${surv.category || surv.list || "FLAGGED"} (${surv.severity || "warning"})` : (hasAsmCache ? "Clean" : "No cache");
        chkOut.textContent = `${sym}: Surveillance=${survTxt} | Upcoming Events=${evs.length ? evs.map((e) => `${e.date} ${e.purpose}`).join(", ") : "None within 30d"}`;
      } catch (e) { chkOut.textContent = `Error: ${e.message}`; }
    },
  });
  host.appendChild(el("div", { class: "card stack", style: "margin-top:14px;" }, [
    el("div", { class: "between" }, [
      el("span", { style: "font-weight:700;font-size:13.5px;", text: "Surveillance & Event Calendar Lookup" }),
      el("div", { class: "row" }, [chkInp, chkBtn]),
    ]),
    chkOut,
  ]));

  // Global Macro table
  const assets = Object.entries(gm.assets || {});
  if (assets.length) {
    host.appendChild(el("h3", { style: "margin:18px 0 8px;font-size:14px;", text: `Global Macro Assets (${gm.captured_at || "?"})` }));
    const tb = el("tbody");
    for (const [k, v] of assets) {
      tb.appendChild(el("tr", {}, [
        el("td", { class: "mono", style: "font-weight:600;", text: k }),
        el("td", { class: "mono", text: v.price != null ? String(v.price) : "—" }),
        el("td", { class: "mono", text: v.chg_1m_pct != null ? `${v.chg_1m_pct >= 0 ? "+" : ""}${v.chg_1m_pct}%` : "—" }),
      ]));
    }
    host.appendChild(el("div", { class: "table-wrap" }, el("table", {}, [
      el("thead", {}, el("tr", {}, ["Asset", "Price", "1M Change"].map((h) => el("th", { text: h })))),
      tb,
    ])));
  }

  // Sector rotation table
  const sectors = mp.sector_rotation || [];
  if (sectors.length) {
    host.appendChild(el("h3", { style: "margin:18px 0 8px;font-size:14px;", text: `Upstox 9-Sector Rotation (as of ${mp.broad_indices_as_of || "?"})` }));
    const stb = el("tbody");
    for (const s of sectors) {
      stb.appendChild(el("tr", {}, [
        el("td", { class: "mono", style: "font-weight:600;", text: s.sector }),
        el("td", { class: "mono", text: s.ret_1d_pct != null ? `${s.ret_1d_pct >= 0 ? "+" : ""}${s.ret_1d_pct}%` : "—" }),
        el("td", { class: "mono", text: s.ret_1w_pct != null ? `${s.ret_1w_pct >= 0 ? "+" : ""}${s.ret_1w_pct}%` : "—" }),
        el("td", { class: "mono", text: s.ret_1m_pct != null ? `${s.ret_1m_pct >= 0 ? "+" : ""}${s.ret_1m_pct}%` : "—" }),
        el("td", { class: "mono", text: s.pct_vs_dma50 != null ? `${s.pct_vs_dma50}%` : "—" }),
        el("td", { class: "mono", text: s.rsi_14 != null ? String(s.rsi_14) : "—" }),
      ]));
    }
    host.appendChild(el("div", { class: "table-wrap" }, el("table", {}, [
      el("thead", {}, el("tr", {}, ["Sector", "1D", "1W", "1M", "vs 50DMA", "RSI14"].map((h) => el("th", { text: h })))),
      stb,
    ])));
  }

  // Upcoming NSE Events sample
  const ups = data.upcoming_sample || [];
  if (ups.length) {
    host.appendChild(el("h3", { style: "margin:18px 0 8px;font-size:14px;", text: `Upcoming NSE Events (${data.upcoming_events_count} Total Tickers)` }));
    const utb = el("tbody");
    for (const u of ups) {
      utb.appendChild(el("tr", {}, [
        el("td", { class: "mono", style: "font-weight:600;", text: u.ticker }),
        el("td", { class: "mono", text: u.date || "—" }),
        el("td", { class: "mono", text: u.days_away != null ? `${u.days_away}d` : "—" }),
        el("td", { text: u.purpose || "" }),
      ]));
    }
    host.appendChild(el("div", { class: "table-wrap" }, el("table", {}, [
      el("thead", {}, el("tr", {}, ["Ticker", "Date", "In", "Purpose"].map((h) => el("th", { text: h })))),
      utb,
    ])));
  }
}

// ---------------------------------------------------------------------------
// 3B. PORTFOLIO, UPSTOX AUTH & REPORTS ARCHIVE VIEW
// ---------------------------------------------------------------------------
async function renderPortfolioView() {
  const host = document.getElementById("view-portfolio");
  clear(host);
  let pf, reps;
  try {
    [pf, reps] = await Promise.all([api("/api/portfolio"), api("/api/reports")]);
  } catch (err) {
    host.appendChild(el("div", { class: "card empty", text: `Failed loading Portfolio & Reports: ${err.message}` }));
    return;
  }
  let pfAna = null;
  try { pfAna = await api("/api/portfolio/analytics"); } catch (e) { pfAna = null; }
  const pErr = renderErrorBanner(pf.errors, "portfolio.json Error");
  if (pErr) host.appendChild(pErr);

  host.appendChild(el("div", { class: "grid-4" }, [
    makeStat("Portfolio Status", pf.configured ? "ACTIVE" : "NOT SET", pf.summary || ""),
    makeStat("Holdings", `${pf.held_count || 0} / ${pf.max_positions || 15}`, pf.invested_pct != null ? `Invested ${pf.invested_pct}%` : "No weights yet"),
    makeStat("Cash / Deployable", pf.cash_pct != null ? `${pf.cash_pct}%` : "—", pf.deployable_cash_pct != null ? `Deployable ${pf.deployable_cash_pct}% (floor ${pf.min_cash_pct}%)` : "Enter real cash %"),
    makeStat("Drawdown", pf.current_drawdown_pct != null ? `${pf.current_drawdown_pct}%` : "—", `Risk/trade ${pf.risk_per_trade_pct}% · Max sec ${pf.max_sector_weight_pct}%`),
  ]));

  if (pfAna && pfAna.paper_book) {
    const pb = pfAna.paper_book;
    const pm = pfAna.portfolio || {};
    host.appendChild(el("div", { class: "card", style: "margin-top:12px;" }, [
      el("div", { class: "between" }, [
        el("strong", { text: "Paper Portfolio Overview" }),
        el("span", { class: "badge", text: `${pfAna.status || "INCOMPLETE"} · paper only` }),
      ]),
      el("div", { class: "grid-4", style: "margin-top:8px;" }, [
        makeStat("Paper Book Equity", pb.pricing_complete === false ? "INCOMPLETE" : fmtInr(pb.open_market_value_inr), `Cost ${fmtInr(pb.open_cost_basis_inr)}`),
        makeStat("Unrealized / Realized", `${fmtInr(pb.unrealized_pnl_inr)} / ${fmtInr(pb.realized_pnl_inr)}`, `basis ${pb.realized_basis || "—"}`),
        makeStat("Return vs NIFTY 500 proxy", fmtPctSigned(pb.return_pct), `proxy ${fmtPctSigned(pb.bench_ret_pct)} · α ${fmtPctSigned(pb.alpha_pct)}`),
        makeStat("Expected Return / Heat", pm.expected_return_status === "OK" ? fmtPctSigned(pm.expected_return_pct) : (pm.expected_return_status || "INCOMPLETE"), `Scenario heat ${pm.scenario_heat_pct != null ? `${pm.scenario_heat_pct}%` : (pm.scenario_heat_status || "INCOMPLETE")} · Open heat ${pm.open_heat_pct != null ? `${pm.open_heat_pct}%` : "—"}`),
      ]),
      el("div", { class: "muted", style: "font-size:11.5px;margin-top:6px;", text: (pfAna.benchmark || {}).warning || "NIFTY 500 price-index proxy; not official TRI." }),
    ]));
  }

  // Editable holdings state
  const holdingsDraft = (pf.holdings || []).map((h) => ({ ...h }));
  const numVal = (v) => (v === null || v === undefined ? "" : String(v));
  const capInp = el("input", { type: "number", placeholder: "Total capital ₹ (optional)", value: numVal(pf.total_capital_inr) });
  const cashInp = el("input", { type: "number", step: "0.1", placeholder: "Cash % (optional)", value: numVal(pf.cash_pct) });
  const ddInp = el("input", { type: "number", step: "0.1", placeholder: "Drawdown % (optional)", value: numVal(pf.current_drawdown_pct) });
  const riskInp = el("input", { type: "number", step: "0.05", value: numVal(pf.risk_per_trade_pct ?? 0.75) });
  const maxSingleInp = el("input", { type: "number", step: "0.5", value: numVal(pf.max_single_weight_pct ?? 10) });
  const maxSecInp = el("input", { type: "number", step: "1", value: numVal(pf.max_sector_weight_pct ?? 25) });
  const maxPosInp = el("input", { type: "number", step: "1", value: numVal(pf.max_positions ?? 15) });
  const minCashInp = el("input", { type: "number", step: "0.5", value: numVal(pf.min_cash_pct ?? 10) });
  const maxClusterInp = el("input", { type: "number", step: "1", value: numVal(pf.max_correlation_cluster_pct ?? 35) });
  const maxHeatInp = el("input", { type: "number", step: "0.5", value: numVal(pf.max_portfolio_heat_pct ?? 4) });

  const hBox = el("div", { class: "stack", style: "gap:6px;" });
  const drawHoldings = () => {
    clear(hBox);
    if (!holdingsDraft.length) {
      hBox.appendChild(el("div", { class: "muted", style: "font-size:12px;", text: "No holdings saved yet. Add real holdings below." }));
      return;
    }
    holdingsDraft.forEach((h, idx) => {
      hBox.appendChild(el("div", { class: "row" }, [
        el("input", { type: "text", placeholder: "TICKER", value: h.ticker || "", style: "width:110px;", onchange: (e) => { h.ticker = e.target.value.toUpperCase(); } }),
        el("input", { type: "text", placeholder: "SECTOR", value: h.sector || "", style: "width:140px;", onchange: (e) => { h.sector = e.target.value.toUpperCase(); } }),
        el("input", { type: "number", step: "0.1", placeholder: "Weight %", value: numVal(h.weight_pct), style: "width:95px;", onchange: (e) => { h.weight_pct = e.target.value === "" ? null : Number(e.target.value); } }),
        el("input", { type: "number", placeholder: "Value ₹", value: numVal(h.value_inr), style: "width:120px;", onchange: (e) => { h.value_inr = e.target.value === "" ? null : Number(e.target.value); } }),
        el("input", { type: "number", step: "0.1", placeholder: "Qty", value: numVal(h.qty), style: "width:80px;", onchange: (e) => { h.qty = e.target.value === "" ? null : Number(e.target.value); } }),
        el("input", { type: "number", step: "0.1", placeholder: "Avg ₹", value: numVal(h.avg_price), style: "width:95px;", onchange: (e) => { h.avg_price = e.target.value === "" ? null : Number(e.target.value); } }),
        el("input", { type: "date", title: "Entry date", value: h.entry_date || "", onchange: (e) => { h.entry_date = e.target.value || null; } }),
        el("input", { type: "number", step: "0.1", placeholder: "Stop ₹", value: numVal(h.stop_price), style: "width:95px;", onchange: (e) => { h.stop_price = e.target.value === "" ? null : Number(e.target.value); } }),
        el("input", { type: "text", placeholder: "Thesis ID", value: h.thesis_id || "", maxlength: "64", style: "width:150px;", onchange: (e) => { h.thesis_id = e.target.value.trim(); } }),
        el("input", { type: "text", placeholder: "Corr group (auto)", value: h.correlation_group_is_manual ? (h.correlation_group || "") : "", maxlength: "32", style: "width:150px;", onchange: (e) => { const v = e.target.value.trim(); h.correlation_group = v || null; h.correlation_group_is_manual = !!v; } }),
        el("button", { class: "danger-btn", style: "padding:4px 8px;font-size:11px;", text: "Remove", onclick: () => { holdingsDraft.splice(idx, 1); drawHoldings(); } }),
      ]));
    });
  };
  drawHoldings();

  const optN = (inp) => (inp.value.trim() === "" ? null : Number(inp.value));
  const toHoldingPayload = (h) => {
    const out = {
      ticker: h.ticker || "",
      sector: h.sector || "",
      weight_pct: h.weight_pct ?? null,
      value_inr: h.value_inr ?? null,
      qty: h.qty ?? null,
      avg_price: h.avg_price ?? null,
      entry_date: h.entry_date || null,
      stop_price: h.stop_price ?? null,
      thesis_id: h.thesis_id || null,
    };
    if (h.correlation_group_is_manual && h.correlation_group) out.correlation_group = h.correlation_group;
    return out;
  };
  host.appendChild(el("div", { class: "card stack", style: "margin-top:14px;" }, [
    el("div", { class: "between" }, [
      el("h3", { style: "margin:0;font-size:14px;", text: "Edit Real Portfolio (data/portfolio.json · Gitignored)" }),
      el("div", { class: "row" }, [
        el("button", { class: "ghost-btn", text: "+ Add Holding", onclick: () => { holdingsDraft.push({ ticker: "", sector: "", weight_pct: null, value_inr: null, qty: null, avg_price: null, entry_date: null, stop_price: null, thesis_id: null }); drawHoldings(); } }),
        el("button", {
          class: "ok-btn",
          text: "Save Portfolio",
          onclick: async () => {
            try {
              const saved = await api("/api/portfolio", {
                method: "POST",
                body: JSON.stringify({
                  total_capital_inr: optN(capInp),
                  cash_pct: optN(cashInp),
                  current_drawdown_pct: optN(ddInp),
                  risk_per_trade_pct: Number(riskInp.value || 0.75),
                  max_single_weight_pct: Number(maxSingleInp.value || 10),
                  max_sector_weight_pct: Number(maxSecInp.value || 25),
                  max_positions: Number(maxPosInp.value || 15),
                  min_cash_pct: Number(minCashInp.value || 10),
                  max_correlation_cluster_pct: optN(maxClusterInp),
                  max_portfolio_heat_pct: optN(maxHeatInp),
                  holdings: holdingsDraft.map(toHoldingPayload),
                  confirm: true,
                }),
              });
              toast(`Saved portfolio.json (${saved.held_count} holding(s))`, "ok");
              refreshHealth();
              renderPortfolioView();
            } catch (e) { toast(`Save failed: ${e.message}`, "err"); }
          },
        }),
      ]),
    ]),
    el("div", { class: "grid-4" }, [
      el("label", { class: "stack", style: "gap:3px;font-size:11.5px;" }, ["Total Capital ₹", capInp]),
      el("label", { class: "stack", style: "gap:3px;font-size:11.5px;" }, ["Cash %", cashInp]),
      el("label", { class: "stack", style: "gap:3px;font-size:11.5px;" }, ["Drawdown %", ddInp]),
      el("label", { class: "stack", style: "gap:3px;font-size:11.5px;" }, ["Risk / Trade %", riskInp]),
      el("label", { class: "stack", style: "gap:3px;font-size:11.5px;" }, ["Max Single %", maxSingleInp]),
      el("label", { class: "stack", style: "gap:3px;font-size:11.5px;" }, ["Max Sector %", maxSecInp]),
      el("label", { class: "stack", style: "gap:3px;font-size:11.5px;" }, ["Max Positions", maxPosInp]),
      el("label", { class: "stack", style: "gap:3px;font-size:11.5px;" }, ["Min Cash Floor %", minCashInp]),
      el("label", { class: "stack", style: "gap:3px;font-size:11.5px;" }, ["Max Correlation Cluster %", maxClusterInp]),
      el("label", { class: "stack", style: "gap:3px;font-size:11.5px;" }, ["Max Portfolio Heat %", maxHeatInp]),
    ]),
    hBox,
  ]));

  // Upstox Token Check & Masked Update
  const tokInp = el("input", { type: "password", placeholder: "Paste new Upstox V3 token (masked, never shown)", style: "flex:1;min-width:260px;" });
  const tokStatus = el("div", { class: "muted", style: "font-size:12px;", text: "Click 'Verify Token Live' to test Upstox V3 without caching." });
  host.appendChild(el("div", { class: "card stack", style: "margin-top:14px;" }, [
    el("h3", { style: "margin:0;font-size:14px;", text: "Upstox V3 Read-Only Auth (upstox_auth.py)" }),
    el("div", { class: "row" }, [
      el("button", {
        class: "ghost-btn",
        text: "Verify Token Live",
        onclick: async () => {
          tokStatus.textContent = "Checking Upstox V3...";
          try {
            const res = await api("/api/upstox/check", { method: "POST", body: JSON.stringify({ confirm: true }) });
            tokStatus.textContent = res.message || res.status;
            toast(res.ok ? "Upstox token valid" : "Upstox token invalid/expired", res.ok ? "ok" : "err");
          } catch (e) { tokStatus.textContent = `Error: ${e.message}`; }
        },
      }),
      tokInp,
      el("button", {
        class: "btn",
        text: "Verify & Save Token",
        onclick: async () => {
          if (!tokInp.value.trim()) return toast("Paste a token first", "warn");
          try {
            const res = await api("/api/upstox/token", { method: "POST", body: JSON.stringify({ token: tokInp.value.trim(), verify: true, confirm: true }) });
            tokInp.value = "";
            tokStatus.textContent = res.message || "Saved.";
            toast("Upstox token verified & saved to .env", "ok");
            refreshHealth();
          } catch (e) { toast(e.message, "err"); }
        },
      }),
    ]),
    tokStatus,
  ]));

  // Windows Task Scheduler & Cache Maintenance ABOVE Reports Archive
  const schedBox = el("div", { class: "card stack", style: "margin-top:18px;" }, [
    el("h3", { style: "margin:0;font-size:14px;", text: "Windows Task Scheduler (Allowlisted Tasks)" }),
    el("div", { class: "muted", style: "font-size:12px;", text: "Loading scheduled tasks..." }),
  ]);
  host.appendChild(schedBox);
  api("/api/scheduler").then((sc) => {
    clear(schedBox);
    schedBox.appendChild(el("h3", { style: "margin:0;font-size:14px;", text: "Windows Task Scheduler (Allowlisted Tasks)" }));
    const sErr = renderErrorBanner(sc.errors, "Scheduler Error");
    if (sErr) schedBox.appendChild(sErr);
    const stb = el("tbody");
    for (const t of sc.tasks || []) {
      const act = async (endpoint, label) => {
        if (!window.confirm(`${label} Windows Scheduled Task '${t.TaskName}'?`)) return;
        try {
          const res = await api(endpoint, { method: "POST", body: JSON.stringify({ task: t.TaskName, confirm: true }) });
          toast(`${t.TaskName}: ${res.status}`, "ok");
          renderPortfolioView();
        } catch (e) { toast(e.message, "err"); }
      };
      stb.appendChild(el("tr", {}, [
        el("td", { class: "mono", style: "font-weight:600;", text: t.TaskName }),
        el("td", {}, el("span", { class: `badge ${t.Exists ? "green" : "amber"}`, text: t.State || "?" })),
        el("td", { class: "muted nowrap", text: t.Schedule || "" }),
        el("td", { class: "mono muted nowrap", text: t.LastRunTime ? t.LastRunTime.replace("T", " ") : "—" }),
        el("td", { class: "mono muted nowrap", text: t.NextRunTime ? t.NextRunTime.replace("T", " ") : "—" }),
        el("td", {}, el("div", { class: "row", style: "gap:4px;" }, [
          el("button", { class: "ok-btn", style: "padding:4px 8px;font-size:11px;", text: t.Exists ? "Re-register" : "Register", onclick: () => act("/api/scheduler/register", "Register") }),
          t.Exists ? el("button", { class: "ghost-btn", style: "padding:4px 8px;font-size:11px;", text: "Run Now", onclick: () => act("/api/scheduler/run_now", "Run Now") }) : null,
          t.Exists ? el("button", { class: "danger-btn", style: "padding:4px 8px;font-size:11px;", text: "Unregister", onclick: () => act("/api/scheduler/unregister", "Unregister") }) : null,
        ])),
      ]));
    }
    schedBox.appendChild(el("div", { class: "table-wrap" }, el("table", {}, [
      el("thead", {}, el("tr", {}, ["Task", "State", "Schedule", "Last Run", "Next Run", "Actions"].map((h) => el("th", { text: h })))),
      stb,
    ])));
  }).catch((e) => { schedBox.appendChild(renderErrorBanner([e.message], "Scheduler Error")); });

  const cacheBox = el("div", { class: "card stack", style: "margin-top:18px;" }, [
    el("h3", { style: "margin:0;font-size:14px;", text: "Cache Maintenance (data/cache.db)" }),
    el("div", { class: "muted", style: "font-size:12px;", text: "Loading cache summary..." }),
  ]);
  host.appendChild(cacheBox);
  api("/api/cache/summary").then((cs) => {
    clear(cacheBox);
    const clearCache = async (mode, prefix = "") => {
      const desc = mode === "all" ? "ALL cache entries" : mode === "prefix" ? `all '${prefix}' cache entries` : "expired cache entries";
      if (!window.confirm(`Delete ${desc} from data/cache.db?`)) return;
      try {
        const res = await api("/api/cache/clear", { method: "POST", body: JSON.stringify({ mode, prefix, confirm: true }) });
        toast(`Cleared ${res.deleted} cache row(s) (${mode})`, "ok");
        renderPortfolioView();
      } catch (e) { toast(e.message, "err"); }
    };
    cacheBox.appendChild(el("div", { class: "between" }, [
      el("div", {}, [
        el("h3", { style: "margin:0;font-size:14px;", text: `Cache Maintenance (${cs.total_entries} keys · ${cs.total_kb} KB · ${cs.expired_count} expired)` }),
      ]),
      el("div", { class: "row" }, [
        el("button", { class: "ghost-btn", style: "padding:5px 10px;font-size:12px;", text: "Clear Expired", onclick: () => clearCache("expired") }),
        el("button", { class: "danger-btn", style: "padding:5px 10px;font-size:12px;", text: "Clear All Cache", onclick: () => clearCache("all") }),
      ]),
    ]));
    const cErr = renderErrorBanner(cs.errors, "Cache Error");
    if (cErr) cacheBox.appendChild(cErr);
    const ctb = el("tbody");
    for (const p of cs.prefixes || []) {
      ctb.appendChild(el("tr", {}, [
        el("td", { class: "mono", style: "font-weight:600;", text: p.prefix }),
        el("td", { class: "mono", text: String(p.count) }),
        el("td", { class: "mono", text: String(p.expired) }),
        el("td", { class: "mono", text: `${p.kb} KB` }),
        el("td", { class: "mono muted nowrap", text: p.newest_age_h != null ? `${p.newest_age_h}h ago` : "—" }),
        el("td", {}, el("button", { class: "danger-btn", style: "padding:3px 8px;font-size:11px;", text: "Clear", onclick: () => clearCache("prefix", p.prefix) })),
      ]));
    }
    cacheBox.appendChild(el("div", { class: "table-wrap", style: "max-height:300px;overflow-y:auto;" }, el("table", {}, [
      el("thead", {}, el("tr", {}, ["Prefix", "Keys", "Expired", "Size", "Newest", "Action"].map((h) => el("th", { text: h })))),
      ctb,
    ])));
  }).catch((e) => { cacheBox.appendChild(renderErrorBanner([e.message], "Cache Error")); });

  // Reports archive (scrollable so page stays compact)
  const rItems = reps.reports || [];
  host.appendChild(el("h3", { style: "margin:20px 0 8px;font-size:14px;", text: `Saved Reports Archive (${rItems.length} in exports/)` }));
  const rtb = el("tbody");
  for (const r of rItems) {
    rtb.appendChild(el("tr", {}, [
      el("td", {}, el("button", {
        class: "ticker-link",
        style: "font-size:12.5px;",
        text: r.name,
        onclick: async () => {
          try {
            const doc = await api(`/api/reports/${encodeURIComponent(r.name)}`);
            openDrawer(doc.name, doc.markdown);
          } catch (e) { toast(e.message, "err"); }
        },
      })),
      el("td", {}, el("span", { class: "badge", text: r.kind })),
      el("td", { class: "mono nowrap", text: `${r.size_kb} KB` }),
      el("td", { class: "mono muted nowrap", text: r.mtime.replace("T", " ") }),
    ]));
  }
  host.appendChild(el("div", { class: "table-wrap", style: "max-height:360px;overflow-y:auto;" }, el("table", {}, [
    el("thead", {}, el("tr", {}, ["Report", "Type", "Size", "Modified"].map((h) => el("th", { text: h })))),
    rtb,
  ])));
}

// ---------------------------------------------------------------------------
// 5. JOURNAL & EDGE VIEW
// ---------------------------------------------------------------------------
const journalFilters = { q: "", track: "all", timing: "all", decision: "all" };

async function renderJournalView() {
  const host = document.getElementById("view-journal");
  const actions = document.getElementById("topbar-actions");
  clear(actions);
  actions.appendChild(el("button", {
    class: "btn",
    text: "Run Multi-Horizon Review (0 Tokens)",
    onclick: async () => {
      try {
        const res = await api("/api/journal/review", { method: "POST", body: JSON.stringify({ confirm: true }) });
        toast(`Journal reviewed (${res.summary.scored_rows} scored rows)`, "ok");
        renderJournalView();
      } catch (err) { toast(err.message, "err"); }
    },
  }));

  clear(host);
  const qs = new URLSearchParams();
  if (journalFilters.q.trim()) qs.set("q", journalFilters.q.trim());
  if (journalFilters.track !== "all") qs.set("track", journalFilters.track);
  if (journalFilters.timing !== "all") qs.set("timing", journalFilters.timing);
  if (journalFilters.decision !== "all") qs.set("decision", journalFilters.decision);
  let data;
  try {
    data = await api(`/api/journal${qs.toString() ? "?" + qs.toString() : ""}`);
  } catch (err) {
    host.appendChild(el("div", { class: "card empty", text: `Failed to load journal: ${err.message}` }));
    return;
  }
  const rev = data.reviews;
  const jErr = renderErrorBanner(data.errors, "Journal Data Error");
  if (jErr) host.appendChild(jErr);

  host.appendChild(el("div", { class: "grid-3" }, [
    makeStat("Matching Journal Calls", String((data.entries || []).length), "Filtered from data/journal.db"),
    makeStat("Open Radar Triggers", String((data.open_radar || []).length), "Awaiting price/RSI/DMA trigger"),
    makeStat(
      "Matured Reviews vs NIFTY",
      rev ? String(rev.scored_rows || 0) : "0",
      rev?.scored_rows ? `Updated ${String(rev.updated_at).slice(0, 10)}` : "Too early — waits for 30/90/180/365d mileage"
    ),
  ]));
  if (rev?.scored_rows > 0 && rev.summary_by_track) {
    host.appendChild(el("div", { class: "card", style: "margin-top:12px;" }, [
      el("div", { class: "between" }, [
        el("strong", { text: "Multi-Horizon Edge Summary vs NIFTY 50" }),
        el("button", { class: "ghost-btn", text: "Inspect Breakdown", onclick: () => openDrawer("Journal Review Breakdown", rev) }),
      ]),
    ]));
  }

  const attrCard = el("div", { class: "card stack", style: "margin-top:14px;" }, [
    el("div", { class: "muted", style: "font-size:12px;", text: "Loading Feature Attribution & Shadow Summary..." }),
  ]);
  host.appendChild(attrCard);
  api("/api/attribution").then((at) => {
    clear(attrCard);
    const mat = at.maturity || {};
    const ab = at.ablation || {};
    const sh = at.shadow_summary || {};
    attrCard.appendChild(el("div", { class: "between", style: "flex-wrap:wrap;gap:8px;" }, [
      el("div", { style: "font-weight:700;font-size:14px;", text: "Feature Attribution, Ablation & Shadow Lab (Honest Edge Gate)" }),
      el("span", { class: `badge ${mat.status === "READY" ? "green" : "amber"}`, text: `${mat.status || "INSUFFICIENT_MATURED_DATA"} (${mat.matured_reviews_count ?? 0}/${mat.min_required_for_edge ?? 30})` }),
    ]));
    attrCard.appendChild(el("div", { class: "badges-row", style: "margin-top:4px;" }, [
      el("span", { class: "badge", text: `Ablation: ${ab.agreed_count ?? 0} agreed · ${ab.diverged_count ?? 0} diverged · ${ab.unknown_count ?? 0} legacy` }),
      el("span", { class: "badge sky", text: `Shadow Runs: ${sh.total_shadow_runs ?? 0} (${sh.tickers_evaluated ?? 0} evals · ${sh.traps_flagged ?? 0} traps · ${sh.archetypes_found ?? 0} archetypes)` }),
      el("span", { class: "badge", text: `Journal Entries: ${mat.total_journal_entries ?? 0}` }),
    ]));
    if (mat.status !== "READY") {
      attrCard.appendChild(el("div", { class: "muted", style: "font-size:12px;", text: "No fake win-rates shown: waits for 30+ matured 30/90/180d reviews vs NIFTY 50 before attributing edge by screener, regime, or archetype." }));
    }
  }).catch((e) => {
    clear(attrCard);
    attrCard.appendChild(el("div", { class: "muted", style: "font-size:12px;", text: `Attribution unavailable: ${e.message}` }));
  });

  const valCard = el("div", { class: "card stack", style: "margin-top:14px;" }, [
    el("div", { class: "muted", style: "font-size:12px;", text: "Loading Forward Validation Scorecard..." }),
  ]);
  host.appendChild(valCard);
  api("/api/validation").then((v) => {
    clear(valCard);
    const mat = v.maturity || {};
    const ts = v.trade_stats || {};
    const pf = v.portfolio || {};
    const gate = v.forward_gate || {};
    valCard.appendChild(el("div", { class: "between", style: "flex-wrap:wrap;gap:8px;" }, [
      el("div", { style: "font-weight:700;font-size:14px;", text: "Forward Validation Scorecard & Paper-Mode Gate" }),
      el("span", { class: `badge ${mat.status === "READY" ? "green" : "amber"}`, text: `${mat.status || "INSUFFICIENT_MATURED_DATA"} (${mat.matured_reviews_count ?? 0}/${mat.min_required_for_edge ?? 30})` }),
    ]));
    valCard.appendChild(el("div", { class: "badges-row", style: "margin-top:4px;" }, [
      el("span", { class: `badge ${gate.paper_only ? "amber" : "green"}`, text: gate.paper_only ? `PAPER MODE: ${gate.matured_30d_actionable ?? 0}/${gate.min_matured_30d ?? 30} matured 30d signals` : "LIVE GATE MET (explicit approval still required)" }),
      el("span", { class: "badge", text: `Expectancy ${ts.expectancy_pct == null ? "n/a" : `${ts.expectancy_pct}%`} • Hit ${ts.hit_rate_pct == null ? "n/a" : `${ts.hit_rate_pct}%`}` }),
      el("span", { class: "badge", text: `AvgWin/Loss ${ts.avg_win_pct == null ? "n/a" : `${ts.avg_win_pct}%`}/${ts.avg_loss_pct == null ? "n/a" : `${ts.avg_loss_pct}%`}` }),
      el("span", { class: "badge", text: `MAE/MFE ${ts.avg_mae_pct == null ? "n/a" : `${ts.avg_mae_pct}%`}/${ts.avg_mfe_pct == null ? "n/a" : `${ts.avg_mfe_pct}%`}` }),
      el("span", { class: "badge", text: `R:R plan ${ts.planned_rr_avg == null ? "n/a" : ts.planned_rr_avg} vs realized ${ts.realized_rr_avg == null ? "n/a" : ts.realized_rr_avg}` }),
      el("span", { class: "badge", text: `Portfolio CAGR ${pf.cagr_pct == null ? "n/a" : `${pf.cagr_pct}%`} • Sharpe ${pf.sharpe_ratio == null ? "n/a" : pf.sharpe_ratio} • Sortino ${pf.sortino_ratio == null ? "n/a" : pf.sortino_ratio} • Calmar ${pf.calmar_ratio == null ? "n/a" : pf.calmar_ratio} • MaxDD ${pf.max_drawdown_pct == null ? "n/a" : `${pf.max_drawdown_pct}%`} • WorstM ${pf.worst_month_pct == null ? "n/a" : `${pf.worst_month_pct}%`}` }),
      el("span", { class: "badge", text: `Benchmark NIFTY 500 (proxy) excess ${pf.excess_cagr_pct == null ? "n/a" : `${pf.excess_cagr_pct}%`}` }),
      el("span", { class: "badge", text: `Calibration Brier ${v.calibration?.brier == null ? "n/a" : v.calibration.brier} ECE ${v.calibration?.ece == null ? "n/a" : v.calibration.ece}` }),
      el("span", { class: "badge", text: `Downgrade lift ${v.downgrade_calibration?.downgraded?.lift_pp == null ? "n/a" : `${v.downgrade_calibration.downgraded.lift_pp}pp`}` }),
      el("span", { class: "badge", text: `Approved vs declined/skipped ${v.cohorts?.selection_lift_vs_declined_skipped_pct == null ? "n/a" : `${v.cohorts.selection_lift_vs_declined_skipped_pct}pp`}` }),
    ]));
    valCard.appendChild(el("div", { class: "muted", style: "font-size:12px;", text: "Honest gate: paper/report-only until ≥30 matured 30d actionable reviews; approved/declined/skipped cohorts are observational; benchmark is NIFTY 500 price index (not official TRI)." }));
    if ((v.errors || []).length) {
      valCard.appendChild(el("div", { class: "muted", style: "font-size:12px;color:#b45309;", text: `Validation data errors: ${v.errors.join(" | ")}` }));
    }
  }).catch((e) => {
    clear(valCard);
    valCard.appendChild(el("div", { class: "muted", style: "font-size:12px;", text: `Validation unavailable: ${e.message}` }));
  });

  const fastCard = el("div", { class: "card stack", style: "margin-top:14px;" }, [
    el("div", { class: "muted", style: "font-size:12px;", text: "Loading Discovery Calibration (fast loop)..." }),
  ]);
  host.appendChild(fastCard);
  const slowCard = el("div", { class: "card stack", style: "margin-top:14px;" }, [
    el("div", { class: "muted", style: "font-size:12px;", text: "Loading Thesis Calibration (slow loop)..." }),
  ]);
  host.appendChild(slowCard);

  const renderSlowCalibration = async () => {
    clear(slowCard);
    let calData;
    try {
      calData = await api("/api/calibration");
    } catch (e) {
      slowCard.appendChild(el("div", { class: "muted", style: "font-size:12px;", text: `Thesis calibration unavailable: ${e.message}` }));
      return;
    }
    const cal = calData.calibration || {};
    const gate = calData.paper_gate || {};
    const poolG = gate.criteria || {};
    slowCard.appendChild(el("div", { class: "between", style: "flex-wrap:wrap;gap:8px;" }, [
      el("div", { style: "font-weight:700;font-size:14px;", text: "Thesis Calibration & Promotion Gate (Slow Loop)" }),
      el("span", { class: `badge ${gate.status === "PROMOTABLE" ? "green" : "amber"}`, text: `${gate.status || "PAPER_ONLY"} · ${cal.status || "PRIOR_ONLY"}` }),
    ]));
    slowCard.appendChild(el("div", { class: "badges-row", style: "margin-top:4px;" }, [
      el("span", { class: "badge", text: `Matured ${gate.matured ?? 0}/${gate.min_matured ?? 30} (full ${gate.full_target ?? 100})` }),
      el("span", { class: "badge", text: `Brier ${cal.scenario_calibration?.brier ?? "n/a"} vs base ${cal.scenario_calibration?.brier_baseline ?? "n/a"}` }),
      el("span", { class: "badge", text: `ECE ${cal.scenario_calibration?.ece ?? "n/a"}` }),
      el("span", { class: "badge", text: `EV rank IC ${cal.ev_ic?.ev_rank_ic ?? "n/a"}` }),
      el("span", { class: "badge", text: `Net exp after costs ${cal.net_expectancy_after_costs_pct ?? "n/a"}%` }),
    ]));
    slowCard.appendChild(el("div", { class: "badges-row", style: "margin-top:4px;" }, [
      el("span", { class: `badge ${poolG.brier_beats_base ? "green" : "amber"}`, text: `Brier beats base: ${poolG.brier_beats_base ? "YES" : "NO"}` }),
      el("span", { class: `badge ${poolG.ece_le_0_1 ? "green" : "amber"}`, text: `ECE <= 0.10: ${poolG.ece_le_0_1 ? "YES" : "NO"}` }),
      el("span", { class: `badge ${poolG.ev_rank_ic_positive ? "green" : "amber"}`, text: `EV IC > 0: ${poolG.ev_rank_ic_positive ? "YES" : "NO"}` }),
      el("span", { class: `badge ${poolG.net_expectancy_after_costs_positive ? "green" : "amber"}`, text: `Net expectancy > 0: ${poolG.net_expectancy_after_costs_positive ? "YES" : "NO"}` }),
    ]));
    if ((gate.blocking_reasons || []).length) {
      slowCard.appendChild(el("div", { class: "muted", style: "font-size:12px;", text: `Blocking: ${(gate.blocking_reasons || []).join(", ")}` }));
    }
    if (gate.config_precedence_warning) {
      slowCard.appendChild(el("div", { class: "badge rose", text: gate.config_precedence_warning }));
    }
    if (cal.stale) {
      slowCard.appendChild(el("div", { class: "badge amber", text: "CALIBRATION STALE" }));
    }
    const horizons = calData.thesis_summary?.outcomes_by_horizon || {};
    const horizonBadges = el("div", { class: "badges-row", style: "margin-top:4px;" },
      Object.entries(horizons).map(([h, n]) => el("span", { class: "badge", text: `${h}d outcomes: ${n}` })));
    if (Object.keys(horizons).length) slowCard.appendChild(horizonBadges);
    const rel = (cal.scenario_calibration?.reliability || []);
    if (rel.length) {
      slowCard.appendChild(el("div", { class: "muted", style: "font-size:11.5px;margin-top:4px;", text: `Reliability bins: ${rel.map((r) => `${r.bin}: n=${r.n} p=${r.avg_p} obs=${r.observed_rate}`).join(" | ")}` }));
    }
    const quants = (cal.ev_ic?.quantiles || []);
    if (quants.length) {
      slowCard.appendChild(el("div", { class: "muted", style: "font-size:11.5px;margin-top:4px;", text: `EV quantiles: ${quants.map((q) => `${q.label}: n=${q.n} excess=${q.mean_excess_pct}%`).join(" | ")}` }));
    }
    if ((cal.warnings || []).length) {
      slowCard.appendChild(el("div", { class: "muted", style: "font-size:11.5px;color:#b45309;", text: `Calibration warnings: ${(cal.warnings || []).join(" | ")}` }));
    }
    slowCard.appendChild(el("div", { class: "muted", style: "font-size:11.5px;", text: "PAPER_ONLY until >=30 matured minimum and 100 full target with Brier beats base, EV rank IC > 0, net expectancy > 0 after costs, ECE <= 0.10. NIFTY 500 proxy is not official TRI." }));
    let props = [];
    try {
      const pr = await api("/api/calibration/proposals");
      props = pr.proposals || [];
    } catch (e) { props = []; }
    slowCard.appendChild(el("div", { class: "between", style: "margin-top:8px;" }, [
      el("span", { class: "muted", style: "font-size:12px;", text: `Pending proposals (review-only, never auto-applied): ${props.filter((p) => (p.status || "proposed") === "proposed").length}` }),
      el("button", {
        class: "ghost-btn",
        text: "Refresh Calibration (confirm)",
        onclick: async () => {
          if (!window.confirm("Run deterministic calibration refresh? Proposals remain review-only; config flags never change.")) return;
          try {
            const res = await api("/api/calibration/refresh", { method: "POST", body: JSON.stringify({ confirm: true }) });
            toast(`Calibration refresh: theses ${res.theses?.written ?? 0}, pool ${res.pool?.written ?? 0}, status ${res.calibration_status || "?"}`, "ok");
            renderSlowCalibration();
          } catch (e) { toast(`Calibration refresh failed: ${e.message}`, "err"); }
        },
      }),
    ]));
    if (props.length) {
      for (const p of props.slice(0, 20)) {
        const st = String(p.status || "proposed");
        slowCard.appendChild(el("div", { class: "muted", style: "font-size:11.5px;margin-top:2px;" }, [
          el("span", { class: `badge ${st === "proposed" ? "amber" : st === "accepted" || st === "applied" ? "green" : "rose"}`, text: st }),
          el("span", { text: ` ${p.kind || ""} / ${p.scope_key || ""} - ${p.rationale || ""}` }),
        ]));
      }
    }
    if ((calData.errors || []).length) {
      slowCard.appendChild(el("div", { class: "muted", style: "font-size:12px;color:#b45309;", text: `Calibration errors: ${(calData.errors || []).join(" | ")}` }));
    }
  };
  renderSlowCalibration();

  api("/api/validation").then((v) => {
    clear(fastCard);
    const pc = v.pool_calibration || {};
    fastCard.appendChild(el("div", { class: "between", style: "flex-wrap:wrap;gap:8px;" }, [
      el("div", { style: "font-weight:700;font-size:14px;", text: "Discovery Calibration - Fast Loop (30d Pool Observations)" }),
      el("span", { class: `badge ${pc.status === "OK" ? "green" : "amber"}`, text: `${pc.status || "NO_DATA"} · ${pc.n_scored ?? 0} scored · ${pc.n_scans ?? 0} scans · ${pc.n_tickers ?? 0} tickers` }),
    ]));
    const axisTb = el("tbody");
    for (const a of (pc.by_axis || [])) {
      axisTb.appendChild(el("tr", {}, [
        el("td", { class: "mono", text: a.axis || "" }),
        el("td", { class: "mono", text: String(a.n ?? 0) }),
        el("td", { class: "mono", text: a.spearman_ic == null ? "n/a" : String(a.spearman_ic) }),
        el("td", { class: "mono", text: a.t_stat == null ? "n/a" : String(a.t_stat) }),
        el("td", { class: "mono", text: a.top_minus_bottom_quartile_spread_pct == null ? "n/a" : `${a.top_minus_bottom_quartile_spread_pct}%` }),
        el("td", {}, el("span", { class: `badge ${a.status === "OK" ? "green" : "amber"}`, text: a.status || "LOW_SAMPLE" })),
      ]));
    }
    if ((pc.by_axis || []).length) {
      fastCard.appendChild(el("div", { class: "table-wrap", style: "margin-top:6px;" }, el("table", {}, [
        el("thead", {}, el("tr", {}, ["Axis", "n", "Spearman IC", "t", "Top-Bottom Spread", "Status"].map((h) => el("th", { text: h })))),
        axisTb,
      ])));
    }
    const lensTb = el("tbody");
    for (const l of (pc.by_lens || []).slice(0, 10)) {
      lensTb.appendChild(el("tr", {}, [
        el("td", { class: "mono", text: l.lens || "" }),
        el("td", { class: "mono", text: String(l.n ?? 0) }),
        el("td", { class: "mono", text: l.hit_rate_pct == null ? "n/a" : `${l.hit_rate_pct}%` }),
        el("td", { class: "mono", text: l.mean_excess_pct == null ? "n/a" : `${l.mean_excess_pct}%` }),
        el("td", { class: "mono", text: l.hit_lift_pp == null ? "n/a" : `${l.hit_lift_pp}pp` }),
        el("td", {}, el("span", { class: `badge ${l.status === "OK" ? "green" : "amber"}`, text: l.status || "LOW_SAMPLE" })),
      ]));
    }
    if ((pc.by_lens || []).length) {
      fastCard.appendChild(el("div", { class: "table-wrap", style: "margin-top:6px;" }, el("table", {}, [
        el("thead", {}, el("tr", {}, ["Lens", "n", "Hit %", "Mean Excess %", "Hit Lift", "Status"].map((h) => el("th", { text: h })))),
        lensTb,
      ])));
    }
    fastCard.appendChild(el("div", { class: "muted", style: "font-size:11.5px;", text: (pc.caveats || []).join(" ") || "Observational only; wait for >=30 scored pool observations across >=3 scans." }));
    if ((pc.errors || []).length) {
      fastCard.appendChild(el("div", { class: "muted", style: "font-size:12px;color:#b45309;", text: `Pool calibration errors: ${(pc.errors || []).join(" | ")}` }));
    }
  }).catch((e) => {
    clear(fastCard);
    fastCard.appendChild(el("div", { class: "muted", style: "font-size:12px;", text: `Discovery calibration unavailable: ${e.message}` }));
  });

  const sqRows = data.scan_quality || [];
  if (sqRows.length) {
    host.appendChild(el("h3", { style: "margin:18px 0 8px;font-size:14px;", text: `Scan Quality Scorecard (${sqRows.length} Recent)` }));
    const stb = el("tbody");
    for (const q of sqRows) {
      const hasIssue = Number(q.ltp_populated_pct) < 100 || Number(q.verifier_flags_count || 0) > 0 || Number(q.discipline_warnings_count || 0) > 0 || Number(q.llm_timeouts || 0) > 0 || Boolean(q.llm_fallback_used);
      stb.appendChild(el("tr", { class: hasIssue ? "row-warn" : "" }, [
        el("td", { class: "mono", text: String(q.run_date || "").slice(0, 16).replace("T", " ") }),
        el("td", { class: "mono", text: q.screener || "" }),
        el("td", { class: "mono", style: "font-size:11.5px;", text: q.sub_regime ? `${q.regime || "?"} / ${q.sub_regime}` : (q.regime || "UNKNOWN") }),
        el("td", { class: "mono", style: "font-size:11px;", text: (q.playbook_preferred_screener || q.commander_selected_screener) ? `${q.playbook_preferred_screener || "-"} vs ${q.commander_selected_screener || "-"}` : "-" }),
        el("td", { class: "mono", text: `${q.ltp_populated_pct ?? "?"}%` }),
        el("td", { class: "mono", text: `${q.sector_populated_pct ?? "?"}%` }),
        el("td", { class: "mono", text: `${q.trigger_rule_pct ?? "?"}%` }),
        el("td", { class: "mono", text: String(q.verifier_flags_count ?? 0) }),
        el("td", { class: "mono", text: String(q.critic_downgrades_count ?? 0) }),
        el("td", { class: "mono", text: String(q.discipline_warnings_count ?? 0) }),
        el("td", { class: "mono", text: `${q.pages_used ?? "?"}/${q.max_pages ?? "?"}` }),
        el("td", { class: "mono", text: `${q.llm_calls ?? 0}/${q.llm_attempts ?? 0}${Number(q.llm_timeouts || 0) ? ` (${q.llm_timeouts} TO)` : ""}` }),
        el("td", { class: "mono", text: q.llm_tokens_total == null ? "n/a" : String(q.llm_tokens_total) }),
        el("td", {}, el("span", { class: `badge ${q.llm_fallback_used ? "rose" : "green"}`, text: q.llm_fallback_used ? "FALLBACK" : "OK" })),
      ]));
    }
    host.appendChild(el("div", { class: "table-wrap" }, el("table", {}, [
      el("thead", {}, el("tr", {}, ["Date", "Screener", "Regime", "Ablation (PB vs Cmd)", "LTP%", "Sector%", "Trig%", "Flags", "Crit Down", "Disc Warn", "Pages", "LLM Calls/Att", "Tokens", "LLM"].map((h) => el("th", { text: h })))),
      stb,
    ])));
  }

  if ((data.open_radar || []).length) {
    host.appendChild(el("h3", { style: "margin:18px 0 8px;font-size:14px;", text: "Open Radar Triggers (Wait-For-Entry)" }));
    host.appendChild(el("div", { class: "section-grid" }, data.open_radar.map((r) =>
      el("div", { class: "card" }, [
        el("div", { class: "between" }, [
          el("button", { class: "ticker-link", text: r.ticker, onclick: () => { state.activeTicker = r.ticker; switchView("dossier"); } }),
          el("span", { class: "badge amber", text: r.track }),
        ]),
        el("div", { class: "muted", style: "font-size:12px;margin-top:4px;", text: r.revisit_trigger }),
      ])
    )));
  }

  // Filter controls wired to /api/journal query params
  const qInp = el("input", { type: "search", placeholder: "Search ticker or name", value: journalFilters.q, style: "width:200px;" });
  const trSel = el("select", { onchange: (e) => { journalFilters.track = e.target.value; renderJournalView(); } },
    ["all", "long_term", "swing"].map((v) => el("option", { value: v, text: v === "all" ? "Track: All" : v, selected: journalFilters.track === v ? "selected" : null }))
  );
  const tmSel = el("select", { onchange: (e) => { journalFilters.timing = e.target.value; renderJournalView(); } },
    ["all", "READY", "WAIT", "FALLING_KNIFE"].map((v) => el("option", { value: v, text: v === "all" ? "Timing: All" : v, selected: journalFilters.timing === v ? "selected" : null }))
  );
  const decOpts = ["all", ...new Set(data.available_decisions || [])];
  const dcSel = el("select", { onchange: (e) => { journalFilters.decision = e.target.value; renderJournalView(); } },
    decOpts.map((v) => el("option", { value: v, text: v === "all" ? "Decision: All" : v, selected: journalFilters.decision === v ? "selected" : null }))
  );
  const applyQ = () => { journalFilters.q = qInp.value; renderJournalView(); };
  qInp.addEventListener("keydown", (e) => { if (e.key === "Enter") applyQ(); });
  const clearBtn = el("button", {
    class: "ghost-btn",
    text: "Clear",
    onclick: () => {
      journalFilters.q = ""; journalFilters.track = "all"; journalFilters.timing = "all"; journalFilters.decision = "all";
      renderJournalView();
    },
  });

  host.appendChild(el("div", { class: "between", style: "margin:18px 0 8px;" }, [
    el("h3", { style: "margin:0;font-size:14px;", text: "Journal History" }),
    el("div", { class: "row" }, [qInp, trSel, tmSel, dcSel, clearBtn]),
  ]));
  const tb = el("tbody");
  for (const e of data.entries || []) {
    tb.appendChild(el("tr", {}, [
      el("td", { class: "mono nowrap", text: String(e.run_date || "").slice(0, 10) }),
      el("td", {}, el("button", { class: "ticker-link", style: "font-size:13px;", text: e.ticker, onclick: () => { state.activeTicker = e.ticker; switchView("dossier"); } })),
      el("td", { text: e.track || "" }),
      el("td", { class: "mono", text: `${e.quality_grade || "?"}/${e.entry_timing || "?"}` }),
      el("td", { class: "mono", text: `${e.conviction_score ?? "?"}/10` }),
      el("td", {}, el("span", { class: `badge ${badgeClassForAction(e.action)}`, text: e.action })),
      el("td", { class: "muted", text: e.user_decision || "pending" }),
    ]));
  }
  host.appendChild(el("div", { class: "table-wrap" }, el("table", {}, [
    el("thead", {}, el("tr", {}, ["Date", "Ticker", "Track", "Qual/Timing", "Score", "Action", "Decision"].map((h) => el("th", { text: h })))),
    tb,
  ])));
}

// ---------------------------------------------------------------------------
// 6. GUIDE, ROUTINE & LIVE CHECKLIST VIEW
// ---------------------------------------------------------------------------
async function renderGuideView() {
  const host = document.getElementById("view-guide");
  clear(host);
  host.appendChild(el("div", { class: "muted", text: "Checking live setup status..." }));

  let h = null, sc = null, cur = null, jr = null, bt = null;
  try {
    [h, sc, cur, jr, bt] = await Promise.all([
      api("/api/health").catch(() => null),
      api("/api/scheduler").catch(() => null),
      api("/api/curiosity").catch(() => null),
      api("/api/journal").catch(() => null),
      api("/api/backtests").catch(() => null),
    ]);
  } catch {}
  clear(host);

  const tasksByName = Object.fromEntries(((sc?.tasks) || []).map((t) => [t.TaskName, t]));
  const unwired = ((cur?.approved_module_status) || []).filter((m) => !m.wired).map((m) => m.name);
  const jCount = (jr?.entries || []).length;
  const scoredRows = jr?.reviews?.scored_rows || 0;
  const btLabels = ((bt?.results) || []).map((r) => String(r.label || "").toLowerCase());
  const hasLiquidTwins = btLabels.some((l) => l.includes("liquid") || l.includes("twin") || l.includes("ocf"));

  const items = [
    {
      done: Boolean(h?.portfolio?.configured),
      title: "Configure your real Portfolio & Risk Caps (data/portfolio.json)",
      detail: h?.portfolio?.configured ? h.portfolio.summary : "Enter your real capital, cash %, drawdown %, and holdings so sizing & sector crowding caps use actual rupees.",
      go: "portfolio",
      cta: "Open Portfolio & Auth",
    },
    {
      done: h?.upstox?.status === "cached_ok",
      title: "Keep Upstox V3 Read-Only Token Fresh (expires daily)",
      detail: `Status: ${h?.upstox?.status || "unknown"}${h?.upstox?.latest_bar_date ? ` · latest bar ${h.upstox.latest_bar_date}` : ""}. Use 'Verify Token Live' or masked updater.`,
      go: "portfolio",
      cta: "Check Upstox Auth",
    },
    {
      done: Boolean(tasksByName.TrendlyneBenchTracker?.Exists),
      title: "Weekday Auto Bench Check (TrendlyneBenchTracker, Mon–Fri 16:00)",
      detail: tasksByName.TrendlyneBenchTracker?.Exists
        ? `Registered (${tasksByName.TrendlyneBenchTracker.State}) · auto-skips NSE holidays via --skip-if-unchanged.`
        : "Not registered. Click Register in Portfolio & Auth.",
      go: "portfolio",
      cta: "Manage Scheduler",
    },
    {
      done: Boolean(tasksByName.TrendlynePlatformScout?.Exists),
      title: "Weekly Platform Scout (TrendlynePlatformScout, Sun 10:00)",
      detail: tasksByName.TrendlynePlatformScout?.Exists
        ? `Registered (${tasksByName.TrendlynePlatformScout.State}) · next run ${tasksByName.TrendlynePlatformScout.NextRunTime || "scheduled"}.`
        : "Not registered. Click Register in Portfolio & Auth.",
      go: "portfolio",
      cta: "Manage Scheduler",
    },
    {
      done: Boolean(tasksByName.TrendlyneOutcomeMaturation?.Exists),
      title: "Weekday Outcome Maturation (TrendlyneOutcomeMaturation, Mon-Fri 16:15)",
      detail: tasksByName.TrendlyneOutcomeMaturation?.Exists
        ? `Registered (${tasksByName.TrendlyneOutcomeMaturation.State}) - matures candidate/thesis outcomes & recalibrates (0 LLM tokens, no watchlist writes).`
        : "Not registered. Click Register in Portfolio & Auth.",
      go: "portfolio",
      cta: "Manage Scheduler",
    },
    {
      done: hasLiquidTwins,
      title: "Run the 3 Backtestable Twin Queries on Trendlyne (All NSE · 12M/6M/3M)",
      detail: hasLiquidTwins
        ? "Twin backtest CSV(s) detected in Backtest Lab."
        : "Pending: open Backtest Lab, copy Twins 1–3, run on All NSE (never SMALLCAP), export CSVs, and click Refresh Local CSVs.",
      go: "backtests",
      cta: "Open Backtest Lab",
    },
    {
      done: unwired.length === 0,
      title: "Clean up unused/unwired Python modules in tl_tools/approved/",
      detail: unwired.length ? `Currently unwired: ${unwired.join(", ")} (safe to delete after closing editor tab).` : "All approved modules are actively wired.",
      go: "curiosity",
      cta: "Inspect Modules",
    },
    {
      done: scoredRows > 0,
      title: "Accumulate 30 / 90 / 180-Day Forward Calls (Real Edge Proof)",
      detail: `Current journal: ${jCount} call(s) logged · ${scoredRows} matured review(s) vs NIFTY 50. Freeze features for 60 days and measure honestly.`,
      go: "journal",
      cta: "Open Journal & Edge",
    },
  ];

  const doneCnt = items.filter((x) => x.done).length;
  host.appendChild(el("div", { class: "grid-3" }, [
    makeStat("Setup Checklist", `${doneCnt} / ${items.length}`, doneCnt === items.length ? "All items green" : `${items.length - doneCnt} pending item(s)`, Math.round((doneCnt / items.length) * 100), doneCnt === items.length ? "good" : "warn"),
    makeStat("Holiday Auto-Skip", "ACTIVE", "Checks live NIFTY50 bar; skips unchanged days"),
    makeStat("5-Regime Playbook", "ACTIVE", "BULL_EXPANSION / PULLBACK / RECOVERY / CHOP / BEAR"),
  ]));

  host.appendChild(el("h3", { style: "margin:20px 0 8px;font-size:14px;", text: "Live Action Checklist (Auto-Detected From Your System)" }));
  const cl = el("div", { class: "stack", style: "gap:8px;" });
  for (const it of items) {
    cl.appendChild(el("div", { class: "card", style: `border-left:4px solid var(--${it.done ? "green" : "amber"});` }, [
      el("div", { class: "between" }, [
        el("div", { style: "flex:1;min-width:220px;" }, [
          el("div", { class: "row", style: "gap:8px;" }, [
            el("span", { class: `badge ${it.done ? "green" : "amber"}`, text: it.done ? "DONE" : "TODO" }),
            el("strong", { text: it.title }),
          ]),
          el("div", { class: "muted", style: "font-size:12px;margin-top:4px;", text: it.detail }),
        ]),
        el("button", { class: "ghost-btn", style: "padding:5px 10px;font-size:12px;", text: it.cta, onclick: () => switchView(it.go) }),
      ]),
    ]));
  }
  host.appendChild(cl);

  // Operating Rhythm cards
  host.appendChild(el("h3", { style: "margin:22px 0 8px;font-size:14px;", text: "Your Operating Rhythm (How to Use This System)" }));
  host.appendChild(el("div", { class: "grid-2" }, [
    el("div", { class: "card stack", style: "gap:6px;" }, [
      el("strong", { text: "Daily (5 min · after 16:00 IST)" }),
      el("div", { class: "muted", style: "font-size:12.5px;", text: "1. If Upstox expired, refresh token in Portfolio & Auth." }),
      el("div", { class: "muted", style: "font-size:12.5px;", text: "2. Open Market Today → check sub_regime (e.g. BULL_PULLBACK) & Allowed Screeners." }),
      el("div", { class: "muted", style: "font-size:12.5px;", text: "3. Run scan from Run Lab (Dry-Run + Report Only). Scheduled CLI uses --skip-if-unchanged to skip NSE holidays automatically." }),
      el("div", { class: "muted", style: "font-size:12.5px;", text: "4. Review Story Replay (check Quant score, Critic risk, Verifier Guard, Trade Plan). Never rush Approve." }),
      el("div", { class: "muted", style: "font-size:12.5px;", text: "5. Check Tracking Bench for ENTRY_READY / EXIT_REVIEW / volume-confirmed triggers." }),
    ]),
    el("div", { class: "card stack", style: "gap:6px;" }, [
      el("strong", { text: "Weekly & Monthly" }),
      el("div", { class: "muted", style: "font-size:12.5px;", text: "Weekly (Sun): Check Curiosity & Tools after Platform Scout runs. Only promote tools that pass AST + pytest + real CSV smoke." }),
      el("div", { class: "muted", style: "font-size:12.5px;", text: "Weekly: Update real holdings/cash/drawdown in Portfolio & Auth whenever you buy/sell." }),
      el("div", { class: "muted", style: "font-size:12.5px;", text: "Weekly: Refresh Radar & Audit if reports show STALE (>2d) and you want fresh event-reaction checks." }),
      el("div", { class: "muted", style: "font-size:12.5px;", text: "Monthly (after 30d+): Click 'Run Multi-Horizon Review' in Journal & Edge to track real excess return vs NIFTY 50." }),
      el("div", { class: "muted", style: "font-size:12.5px;", text: "Rule: Freeze features for 60 days — measure before tweaking rules." }),
    ]),
  ]));

  // Tab cheat sheet
  const tabDocs = [
    ["Story Replay", "Review each scan step-by-step, Quant (0t) vs LLM, Verifier Guard, and HITL Approve/Decline."],
    ["Market Today", "See live regime (5-regime playbook), Trendlyne pulse, macro, sentiment, 9-sector rotation, ASM/GSM & NSE events."],
    ["Recommended Stocks", "Latest deduplicated actionable picks only (stale SKIP/NO_ACTION downgrades auto-excluded)."],
    ["Tracking Bench", "Persistent lifecycle tracker (0 LLM tokens). Mark Bought/Sold/Audited/Note/Horizon."],
    ["Stock Dossier", "Full stock deep dive (latest mtime CSV across NSE & BSE codes, Upstox sparkline, filings, journal)."],
    ["Radar & Audit", "Zero-token priced-in event check & CSV-vs-financials discrepancy auditor."],
    ["Backtest Lab", "Forensic 13.8Y backtest filter + copy-pasteable verbatim Twin 1–3 queries (never trust SMALLCAP)."],
    ["Run Lab", "Launch live SSE scans, Single-Stock Deep Research, and 1-stock read-only sandbox probes."],
    ["Portfolio & Auth", "Edit real data/portfolio.json, verify/update Upstox token, manage Scheduler, prune cache, browse Reports."],
    ["Curiosity & Tools", "Search existing tools/catalog, inspect Prompt Memory, stage Builders (never auto-promote), promote vetted tools."],
    ["Journal & Edge", "View Scan Quality Scorecard, open Radar triggers, full Journal history, and 30/90/180d reviews vs NIFTY."],
  ];
  const tb = el("tbody");
  for (const [name, desc] of tabDocs) {
    tb.appendChild(el("tr", {}, [
      el("td", { class: "mono nowrap", style: "font-weight:600;", text: name }),
      el("td", { text: desc }),
    ]));
  }
  host.appendChild(el("h3", { style: "margin:22px 0 8px;font-size:14px;", text: "Dashboard Feature Cheat-Sheet" }));
  host.appendChild(el("div", { class: "table-wrap" }, el("table", {}, [
    el("thead", {}, el("tr", {}, ["Tab", "When & How to Use It"].map((h) => el("th", { text: h })))),
    tb,
  ])));
}

// ---------------------------------------------------------------------------
// BOOT
// ---------------------------------------------------------------------------
async function startFullAnalysis() {
  const btn = document.getElementById("full-analysis-btn");
  const st = document.getElementById("full-analysis-status");
  if (!btn || btn.disabled) return;
  btn.disabled = true;
  btn.textContent = "Running Full Analysis...";
  if (st) {
    st.style.display = "block";
    st.textContent = "Starting pipeline...";
  }

  let finishedThread = null;
  let scanRan = false;
  let summaryMsg = "";
  let errs = [];
  let es = null;

  const resetBtn = () => {
    btn.disabled = false;
    btn.textContent = "Run Full Analysis";
  };

  try {
    const res = await api("/api/pipeline/run-full", {
      method: "POST",
      body: JSON.stringify({ confirm: true }),
    });
    finishedThread = res.thread_id;
    state.activeThreadId = res.thread_id;
    if (state.activeSource) state.activeSource.close();
    es = new EventSource(res.stream_url);
    state.activeSource = es;

    es.onmessage = async (evt) => {
      const msg = JSON.parse(evt.data);
      if (msg.event === "step" && st) {
        st.textContent = msg.label || msg.step || "Working...";
      } else if (msg.event === "node_update" && st) {
        st.textContent = `3/5 ${msg.node}: ${msg.summary || "done"}`;
      } else if (msg.event === "error") {
        errs = msg.errors || [msg.error || "Unknown error"];
        if (st) st.textContent = `Failed: ${msg.error || errs[0]}`;
        toast(`Full analysis error: ${msg.error || errs[0]}`, "err");
      } else if (msg.event === "paused" || msg.event === "done") {
        scanRan = Boolean(msg.scan_ran);
        errs = msg.errors || [];
        const ac = msg.action_counts || {};
        summaryMsg = `Done · ${ac.buy ?? 0} buy / ${ac.radar ?? 0} radar / ${ac.alert ?? 0} alert / ${ac.skip ?? 0} skip`;
        if (msg.bench_summary) summaryMsg += ` · Bench (${msg.bench_summary})`;
        if (st) st.textContent = errs.length ? `${summaryMsg} (${errs.length} warn)` : summaryMsg;
      } else if (msg.event === "stream_end") {
        if (es) es.close();
        state.activeSource = null;
        resetBtn();
        // Force fresh data across all pages (incl. Story Replay run dropdown)
        state.runs = [];
        state.tickers = [];
        state.screenersCfg = null;
        await refreshHealth();
        if (scanRan && finishedThread) {
          state.activeThreadId = finishedThread;
          switchView("story");
          toast(errs.length ? `${summaryMsg} — Warnings: ${errs.join("; ")}` : summaryMsg, errs.length ? "warn" : "ok");
        } else {
          switchView(state.view);
        }
      }
    };
    es.onerror = () => {
      if (es) es.close();
      state.activeSource = null;
      resetBtn();
      if (st) st.textContent = "Stream interrupted — check server logs.";
      toast("Full analysis stream interrupted", "err");
    };
  } catch (err) {
    resetBtn();
    if (st) st.textContent = `Error: ${err.message}`;
    toast(`Could not start: ${err.message}`, "err");
  }
}

function init() {
  document.querySelectorAll(".nav-btn").forEach((b) =>
    b.addEventListener("click", () => switchView(b.dataset.view))
  );
  const fullBtn = document.getElementById("full-analysis-btn");
  if (fullBtn) fullBtn.addEventListener("click", startFullAnalysis);
  document.getElementById("drawer-close").addEventListener("click", closeDrawer);
  document.getElementById("drawer-backdrop").addEventListener("click", closeDrawer);
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeDrawer(); });

  const savedTheme = localStorage.getItem("tl_theme") || "dark";
  document.documentElement.setAttribute("data-theme", savedTheme);
  const tBtn = document.getElementById("theme-toggle");
  const syncLabel = () => { tBtn.textContent = document.documentElement.getAttribute("data-theme") === "dark" ? "Switch to Light" : "Switch to Dark"; };
  syncLabel();
  tBtn.addEventListener("click", () => {
    const nxt = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", nxt);
    localStorage.setItem("tl_theme", nxt);
    syncLabel();
  });

  refreshHealth();
  setInterval(refreshHealth, 30000);
  switchView("story");
}

async function renderDiscoveryView() {
  const host = document.getElementById("view-discovery");
  clear(host);
  host.appendChild(el("div", { class: "muted", text: "Loading Discovery Desk..." }));
  const qp = [];
  if (state.discoveryLens) qp.push(`lens=${encodeURIComponent(state.discoveryLens)}`);
  if (state.discoveryEligibleOnly) qp.push("eligible_only=true");
  const url = `/api/discovery${qp.length ? `?${qp.join("&")}` : ""}`;
  let data;
  try {
    data = await api(url);
  } catch (err) {
    clear(host);
    host.appendChild(el("div", { class: "card", text: `Discovery unavailable: ${err.message}` }));
    return;
  }
  clear(host);
  const scan = data.latest_scan || {};
  const counts = data.lens_counts || {};
  const gates = data.gate_counts || {};
  const summary = data.summary || {};
  const labels = data.lens_labels || {};
  const lensesList = data.lenses || [];
  host.appendChild(el("div", { class: "grid-4" }, [
    makeStat("Universe / Eligible / Union", `${scan.universe_size ?? 0} / ${scan.eligible_count ?? 0} / ${scan.union_size ?? 0}`, scan.scan_id ? `Scan ${String(scan.scan_id).slice(0, 28)}` : "No scan evidence yet"),
    makeStat("Eligible / Excluded", `${scan.eligible_count ?? 0} / ${scan.excluded_count ?? 0}`, "Hard gates are safety/liquidity only"),
    makeStat("Lens Members", Object.values(counts).reduce((a, b) => a + Number(b || 0), 0), Object.keys(counts).length ? Object.entries(counts).map(([k, v]) => `${k}:${v}`).join(" | ") : "Run a scan to populate evidence"),
    makeStat("Evidence Lake", String(summary.candidates ?? 0), `${summary.scans ?? 0} scan(s), ${summary.unique_tickers ?? 0} ticker(s)`),
  ]));
  if (Array.isArray(data.errors) && data.errors.length) host.appendChild(renderErrorBanner(data.errors, "Discovery Error"));
  host.appendChild(el("div", { class: "card", style: "margin-top:12px;" }, [
    el("strong", { text: "Workflow Funnel" }),
    el("div", { class: "muted", style: "font-size:12px;margin-top:4px;", text: "Discovery Desk (pool + lenses) -> Stock Dossier (deep evidence) -> Tracking Bench / Portfolio (thesis tracking). One narrow pre-filter never decides the pool." }),
  ]));
  const filterChips = [
    el("button", {
      class: state.discoveryLens ? "ghost-btn" : "btn",
      text: `All lenses (${scan.universe_size ?? 0})`,
      onclick: () => { state.discoveryLens = ""; renderDiscoveryView(); },
    }),
  ];
  for (const lensKey of lensesList) {
    filterChips.push(el("button", {
      class: state.discoveryLens === lensKey ? "btn" : "ghost-btn",
      text: `${labels[lensKey] || lensKey} (${counts[lensKey] ?? 0})`,
      onclick: () => { state.discoveryLens = lensKey; renderDiscoveryView(); },
    }));
  }
  filterChips.push(el("button", {
    class: state.discoveryEligibleOnly ? "btn" : "ghost-btn",
    text: state.discoveryEligibleOnly ? "Eligible only: ON" : "Eligible only: OFF",
    onclick: () => { state.discoveryEligibleOnly = !state.discoveryEligibleOnly; renderDiscoveryView(); },
  }));
  filterChips.push(el("button", {
    class: "ghost-btn",
    text: "Refresh",
    onclick: () => renderDiscoveryView(),
  }));
  host.appendChild(el("div", { class: "card", style: "margin-top:12px;" }, [
    el("strong", { text: "Lens Filters" }),
    el("div", { class: "badges-row", style: "margin-top:6px;flex-wrap:wrap;" }, filterChips),
  ]));
  if (gates && Object.keys(gates).length) {
    host.appendChild(el("div", { class: "card", style: "margin-top:12px;" }, [
      el("strong", { text: "Hard Eligibility Gates" }),
      el("div", { class: "badges-row", style: "margin-top:6px;" }, Object.entries(gates).map(([k, v]) => el("span", { class: "badge amber", text: `${k}: ${v}` }))),
      el("div", { class: "muted", style: "font-size:12px;margin-top:6px;", text: "Excluded candidates remain visible below with reasons; gates are safety/liquidity only (never LLM-relaxed)." }),
    ]));
  }
  const cands = data.candidates || [];
  if (!cands.length) {
    host.appendChild(el("div", { class: "card empty", style: "margin-top:12px;", text: state.discoveryLens || state.discoveryEligibleOnly ? "No candidates match the active discovery filter." : "No evidence lake scan yet. Run a report-only analysis to populate discovery evidence." }));
    return;
  }
  const tbody = el("tbody");
  for (const c of cands.slice(0, 200)) {
    const ev = c.evidence || {};
    const axes = c.axes || ev.axes || {};
    const lensNames = (c.lenses || []).map((x) => (typeof x === "string" ? x : x.lens || "")).filter(Boolean);
    const axTxt = ["quality", "valuation", "growth", "momentum", "money_flow", "narrative", "risk"].map((a) => {
      const v = typeof axes[a] === "number" ? axes[a] : (axes[a] && axes[a].score);
      return typeof v === "number" ? v.toFixed(0) : "-";
    }).join(" / ");
    tbody.appendChild(el("tr", { class: c.eligible ? "" : "row-warn" }, [
      el("td", { class: "mono", text: c.ticker || "" }),
      el("td", { text: (c.sector || "") + (c.industry ? ` / ${c.industry}` : "") }),
      el("td", {}, el("span", { class: `badge ${c.eligible ? "green" : "rose"}`, text: c.eligible ? "ELIGIBLE" : (c.gate_reasons || []).join(",") || "BLOCKED" })),
      el("td", {}, el("div", { class: "badges-row" }, (lensNames.length ? lensNames : ["none"]).map((l) => el("span", { class: "badge sky", text: l })))),
      el("td", { class: "mono", style: "font-size:11px;", text: axTxt }),
      el("td", { class: "mono", text: `${c.confidence || "-"} (${c.coverage_pct ?? 0}%)` }),
    ]));
  }
  host.appendChild(el("div", { class: "card", style: "margin-top:12px;" }, [
    el("strong", { text: `Discovery Pool (${cands.length}) - axes: Q / V / G / M / Flow / News / Risk` }),
    el("div", { class: "muted", style: "font-size:12px;margin:4px 0 8px;", text: "Axes are sector-relative percentiles shrunk toward 50 for missing data; no single axis gates action. Composite is diagnostic only." }),
    el("div", { class: "table-wrap" }, el("table", {}, [
      el("thead", {}, el("tr", {}, ["Ticker", "Sector / Industry", "Gate", "Lenses", "Axes (0-100)", "Conf / Cov"].map((h) => el("th", { text: h })))),
      tbody,
    ])),
  ]));
}

init();
