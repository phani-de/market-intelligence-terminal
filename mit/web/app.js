"use strict";
// Market Intelligence Terminal front end. Plain JavaScript, no build step.
// Every piece of text from a source is escaped before it reaches the page.

const $ = (s, el = document) => el.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const safeUrl = (u) => (/^https?:\/\//i.test(u || "") ? u : "");
const api = async (path, opts = {}) => {
  const r = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
  if (!r.ok) { let m = r.statusText; try { m = (await r.json()).detail || m; } catch (_) {} throw new Error(m); }
  return r.json();
};
const post = (p, body) => api(p, { method: "POST", body: JSON.stringify(body || {}) });
const del = (p) => api(p, { method: "DELETE" });

const state = { status: null, view: "live", filters: { pri: new Set(), q: "", source: "" }, lastAlertIds: new Set(), notify: false };

function toast(msg) { const t = $("#toast"); t.textContent = msg; t.hidden = false; clearTimeout(t._h); t._h = setTimeout(() => (t.hidden = true), 2600); }

function fmtTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  return d.toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "Asia/Kolkata" });
}
function fmtDate(iso) {
  if (!iso) return "";
  return new Date(iso).toLocaleString("en-IN", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "Asia/Kolkata" });
}
function ago(iso) {
  if (!iso) return "never";
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (s < 60) return `${Math.max(0, Math.round(s))}s ago`;
  if (s < 3600) return `${Math.round(s / 60)}m ago`;
  if (s < 86400) return `${Math.round(s / 3600)}h ago`;
  return `${Math.round(s / 86400)}d ago`;
}
function sentClass(s) {
  if (!s) return "s-neu";
  if (s.includes("Positive")) return "s-pos";
  if (s.includes("Negative")) return "s-neg";
  if (s === "Mixed") return "s-mix";
  return "s-neu";
}
function relClass(r) { return r === "Officially confirmed" ? "conf" : r === "Rumour" ? "rum" : ""; }
function srcLabel(s) {
  if (!s) return "";
  if (s === "nse") return "NSE"; if (s === "bse") return "BSE";
  return s.startsWith("telegram:") ? "TG · " + s.slice(9) : s;
}

// ------------------------------------------------------------------ rows
function storyRow(s) {
  const syms = (s.symbols || []).slice(0, 3).map((x) => `<span class="tag sym">${esc(x)}</span>`).join("");
  const more = (s.symbols || []).length > 3 ? `<span class="tag">+${s.symbols.length - 3}</span>` : "";
  const sent = s.sentiment ? `<span class="sent ${sentClass(s.sentiment)}">${esc(s.sentiment)}</span>` : "";
  const ai = s.ai && s.ai.model !== "rules" ? `<span class="tag" title="AI report by ${esc(s.ai.model)}">AI</span>` : "";
  const mock = s.is_mock ? `<span class="mocktag">MOCK</span>` : "";
  const multi = s.source_count > 1 ? `<span>· ${s.source_count} sources</span>` : "";
  return `<div class="row" data-story="${s.story_id}">
    <div class="t">${fmtTime(s.published_at)}</div>
    <div class="pri ${esc(s.priority || "P4")}">${esc(s.priority || "P4")}</div>
    <div><div class="hl">${esc(s.headline)}</div>
      <div class="src"><span>${esc(srcLabel(s.source))}</span>${multi}<span class="rel ${relClass(s.reliability)}">${esc(s.reliability || "")}</span><span>${esc(s.importance || "")}</span>${mock}</div></div>
    <div class="tags">${syms}${more}${sent}${ai}</div>
  </div>`;
}
function bindRows(root) { root.querySelectorAll("[data-story]").forEach((el) => el.addEventListener("click", () => openStory(el.dataset.story))); }

// ------------------------------------------------------------------ status bar
async function loadStatus() {
  const st = await api("/api/status");
  state.status = st;
  document.body.classList.toggle("mock", st.is_mock);
  $("#mockBanner").hidden = !st.is_mock;
  const pills = st.sources.map((h) => {
    const cls = h.ok ? "ok" : "bad";
    const tip = `${h.source}: ${h.ok ? h.count + " items" : "error"} · checked ${fmtDate(h.checked_at)}${h.error ? " · " + h.error : ""}`;
    return `<span class="pill ${cls}" title="${esc(tip)}"><span class="dot"></span>${esc(srcLabel(h.source))}</span>`;
  });
  const ai = st.ai || {};
  pills.push(`<span class="pill ${ai.available ? "ok" : "idle"}" title="${esc(ai.detail || "")}"><span class="dot"></span>AI ${esc(ai.available ? (ai.model || "ready") : "off")}${ai.busy ? " · working" : ""}</span>`);
  $("#statusBar").innerHTML = pills.join("");
  $("#alertCount").textContent = st.counts.unseen_alerts || "";
  $("#navFoot").innerHTML = `${st.is_mock ? "<b style='color:#ffd27a'>Mock mode</b><br>" : ""}Last update ${esc(ago(st.last_cycle))}<br>Telegram account: ${esc(st.telegram_account)}${st.cycle_error ? `<br><span style="color:var(--neg)">${esc(st.cycle_error)}</span>` : ""}`;
  return st;
}

// ------------------------------------------------------------------ views
const views = {};

views.live = async (el) => {
  const f = state.filters;
  const qs = new URLSearchParams({ priority: [...f.pri].join(","), q: f.q, source: f.source });
  const [feed, alerts, holds, wls] = await Promise.all([api("/api/feed?" + qs), api("/api/alerts?unseen=1&limit=12"), api("/api/holdings"), api("/api/watchlists")]);
  const breaking = alerts.length ? alerts.map((a) => `<div class="bcard ${esc(a.priority)}" data-story="${a.story_id}">
      <div class="top"><span class="pri ${esc(a.priority)}" style="padding:0 6px">${esc(a.priority)}</span>${a.symbol ? `<span class="tag sym">${esc(a.symbol)}</span>` : ""}<span>${fmtTime(a.published_at)}</span>${a.is_mock ? `<span class="mocktag">MOCK</span>` : ""}</div>
      <div class="hl">${esc(a.headline)}</div>
      <div class="top"><span class="sent ${sentClass(a.sentiment)}">${esc(a.sentiment || "")}</span><span class="rel ${relClass(a.reliability)}">${esc(a.reliability || "")}</span></div></div>`).join("")
    : `<div class="empty" style="width:100%">No unseen alerts.</div>`;
  const chips = ["P1", "P2", "P3", "P4"].map((p) => `<button class="chip ${f.pri.has(p) ? "on" : ""}" data-pri="${p}">${p}</button>`).join("");
  const sources = [...new Set((state.status?.sources || []).map((h) => h.source.split(" ")[0]))];
  el.innerHTML = `
    <h1>Live Market News</h1><p class="sub">Every story from NSE, BSE and your authorised Telegram channels, newest first. Priority (P1–P4) and sentiment are scored separately.</p>
    <div class="breaking">${breaking}</div>
    <div class="grid">
      <section class="panel">
        <div class="filters">${chips}
          <select id="srcSel"><option value="">All sources</option>${sources.map((s) => `<option value="${esc(s)}" ${f.source === s ? "selected" : ""}>${esc(srcLabel(s))}</option>`).join("")}</select>
          <input class="inp" id="feedQ" placeholder="Filter" value="${esc(f.q)}" style="flex:1;min-width:120px">
          <span class="muted">${feed.length} stories</span></div>
        <div class="panel-body" id="feed">${feed.map(storyRow).join("") || `<div class="empty">No stories yet. The first fetch runs a few seconds after start.</div>`}</div>
      </section>
      <div style="display:flex;flex-direction:column;gap:14px">
        <section class="panel"><div class="panel-head">My Holdings<span class="meta"><a href="#holdings">Manage</a></span></div>
          ${miniList(holds.map((h) => ({ sym: h.symbol, s: h.stories[0], n: h.stories.length })), "Add holdings to get P1 alerts.")}</section>
        <section class="panel"><div class="panel-head">Watchlists<span class="meta"><a href="#watchlist">Manage</a></span></div>
          ${wls.length ? wls.map((w) => `<div class="mini"><div class="sym">${esc(w.name)}</div><div class="n">${w.symbols.map(esc).join(" · ") || "empty"}</div></div>`).join("") : `<div class="empty">No watchlists yet.</div>`}</section>
      </div>
    </div>`;
  bindRows(el);
  el.querySelectorAll("[data-pri]").forEach((b) => b.onclick = () => { const p = b.dataset.pri; f.pri.has(p) ? f.pri.delete(p) : f.pri.add(p); render(); });
  $("#srcSel").onchange = (e) => { f.source = e.target.value; render(); };
  $("#feedQ").onkeydown = (e) => { if (e.key === "Enter") { f.q = e.target.value.trim(); render(); } };
};

function miniList(list, emptyMsg) {
  if (!list.length) return `<div class="empty">${esc(emptyMsg)}</div>`;
  return list.map((x) => `<div class="mini" ${x.s ? `data-story="${x.s.story_id}" style="cursor:pointer"` : ""}>
    <div style="display:flex;gap:8px;align-items:center"><a class="sym" href="#company/${esc(x.sym)}" onclick="event.stopPropagation()">${esc(x.sym)}</a>
    ${x.s ? `<span class="pri ${esc(x.s.priority)}" style="padding:0 5px">${esc(x.s.priority)}</span><span class="sent ${sentClass(x.s.sentiment)}">${esc(x.s.sentiment)}</span>` : ""}
    <span class="muted" style="margin-left:auto;font-size:11.5px">${x.n} stories</span></div>
    <div class="n">${x.s ? esc(x.s.headline) : "No news yet."}</div></div>`).join("");
}

views.breaking = async (el) => {
  const alerts = await api("/api/alerts?unseen=1&limit=300");
  el.innerHTML = `<h1>Breaking News Alerts</h1><p class="sub">Unseen alerts, most important first. One alert per story; it alerts again only if its priority rises or an exchange filing confirms it.</p>
    <section class="panel"><div class="panel-head">${alerts.length} unseen<span class="meta"><button class="btn ghost" id="seenAll">Mark all as seen</button></span></div>
    <div class="panel-body">${alerts.map(alertRow).join("") || `<div class="empty">You're up to date.</div>`}</div></section>`;
  bindAlertRows(el);
  $("#seenAll").onclick = async () => { await post("/api/alerts/seen-all"); toast("All alerts marked as seen"); render(); };
};
function alertRow(a) {
  return `<div class="row" data-story="${a.story_id}" data-alert="${a.id}">
    <div class="t">${fmtTime(a.published_at)}</div><div class="pri ${esc(a.priority)}">${esc(a.priority)}</div>
    <div><div class="hl">${esc(a.headline)}</div><div class="src"><span>${esc(srcLabel(a.source))}</span><span>${esc(a.reason)}</span><span class="rel ${relClass(a.reliability)}">${esc(a.reliability || "")}</span>${a.is_mock ? `<span class="mocktag">MOCK</span>` : ""}${a.seen ? "<span>seen</span>" : ""}</div></div>
    <div class="tags">${a.symbol ? `<span class="tag sym">${esc(a.symbol)}</span>` : ""}<span class="sent ${sentClass(a.sentiment)}">${esc(a.sentiment || "")}</span></div></div>`;
}
function bindAlertRows(el) {
  el.querySelectorAll("[data-alert]").forEach((r) => r.addEventListener("click", () => { post(`/api/alerts/${r.dataset.alert}/seen`).catch(() => {}); }));
  bindRows(el);
}

views.holdings = async (el) => {
  const hs = await api("/api/holdings");
  el.innerHTML = `<h1>My Holdings Intelligence</h1><p class="sub">Entered by you; no broker connection. High or Critical news on a holding is P1, Medium is P2.</p>
    <section class="panel"><div class="form">
      <input class="inp" id="hSym" placeholder="NSE symbol, e.g. INFY" style="width:180px">
      <input class="inp" id="hQty" placeholder="Quantity (optional)" style="width:150px" type="number" step="any">
      <input class="inp" id="hAvg" placeholder="Average price (optional)" style="width:180px" type="number" step="any">
      <input class="inp" id="hNote" placeholder="Note" style="flex:1;min-width:120px">
      <button class="btn" id="hAdd">Add or update</button></div>
    ${hs.length ? hs.map((h) => `<div class="panel" style="margin:12px;border-color:#1a2531">
      <div class="panel-head"><a href="#company/${esc(h.symbol)}" class="mono" style="color:#fff">${esc(h.symbol)}</a>
        <span class="muted" style="font-weight:400">${h.quantity != null ? esc(h.quantity) + " shares" : ""}${h.avg_price != null ? " · avg ₹" + esc(h.avg_price) : ""}${h.notes ? " · " + esc(h.notes) : ""}</span>
        <span class="meta"><button class="btn danger" data-delh="${esc(h.symbol)}">Remove</button></span></div>
      <div class="panel-body">${h.stories.map(storyRow).join("") || `<div class="empty">No news on ${esc(h.symbol)} yet.</div>`}</div></div>`).join("") : `<div class="empty">No holdings yet. Add one above.</div>`}
    </section>`;
  bindRows(el);
  $("#hAdd").onclick = async () => {
    const num = (v) => (v === "" ? null : Number(v));
    try { await post("/api/holdings", { symbol: $("#hSym").value, quantity: num($("#hQty").value), avg_price: num($("#hAvg").value), notes: $("#hNote").value }); toast("Holding saved"); render(); }
    catch (e) { toast(e.message); }
  };
  el.querySelectorAll("[data-delh]").forEach((b) => b.onclick = async () => { if (confirm(`Remove ${b.dataset.delh} from your holdings?`)) { await del(`/api/holdings/${b.dataset.delh}`); render(); } });
};

views.watchlist = async (el) => {
  const wls = await api("/api/watchlists");
  const feed = await api("/api/feed?relevance=watchlist&limit=100");
  el.innerHTML = `<h1>My Watchlist Intelligence</h1><p class="sub">Medium or higher news on a watchlist stock is P2.</p>
    <div class="grid"><section class="panel"><div class="panel-head">Watchlist news<span class="meta">${feed.length} stories</span></div>
      <div class="panel-body">${feed.map(storyRow).join("") || `<div class="empty">No watchlist news yet.</div>`}</div></section>
    <section class="panel"><div class="form"><input class="inp" id="wName" placeholder="New watchlist name" style="flex:1"><button class="btn" id="wAdd">Create</button></div>
      ${wls.map((w) => `<div class="mini"><div style="display:flex;align-items:center;gap:8px"><b>${esc(w.name)}</b><span class="meta" style="margin-left:auto"><button class="icon" data-delw="${w.id}" title="Delete watchlist">✕</button></span></div>
        <div style="display:flex;gap:6px;flex-wrap:wrap;margin:8px 0">${w.symbols.map((s) => `<span class="tag sym">${esc(s)} <a href="#" data-rm="${w.id}|${esc(s)}" style="color:var(--muted)">×</a></span>`).join("") || `<span class="muted">empty</span>`}</div>
        <div style="display:flex;gap:6px"><input class="inp" data-addto="${w.id}" placeholder="Add NSE symbol" style="flex:1"></div></div>`).join("") || `<div class="empty">Create your first watchlist.</div>`}
    </section></div>`;
  bindRows(el);
  $("#wAdd").onclick = async () => { try { await post("/api/watchlists", { name: $("#wName").value }); render(); } catch (e) { toast(e.message); } };
  el.querySelectorAll("[data-addto]").forEach((i) => i.onkeydown = async (e) => { if (e.key === "Enter") { try { await post(`/api/watchlists/${i.dataset.addto}/symbols`, { symbol: i.value }); render(); } catch (er) { toast(er.message); } } });
  el.querySelectorAll("[data-rm]").forEach((a) => a.onclick = async (e) => { e.preventDefault(); const [w, s] = a.dataset.rm.split("|"); await del(`/api/watchlists/${w}/symbols/${s}`); render(); });
  el.querySelectorAll("[data-delw]").forEach((b) => b.onclick = async () => { if (confirm("Delete this watchlist?")) { await del(`/api/watchlists/${b.dataset.delw}`); render(); } });
};

views.opportunities = async (el) => {
  const feed = await api("/api/feed?relevance=market&priority=P3&limit=150");
  el.innerHTML = `<h1>All-Market Opportunities</h1><p class="sub">High or Critical news on companies outside your holdings and watchlists. These are developments to study, not buy or sell signals.</p>
    <section class="panel"><div class="panel-body">${feed.map(storyRow).join("") || `<div class="empty">Nothing significant outside your lists yet.</div>`}</div></section>`;
  bindRows(el);
};

views.assistant = async (el) => {
  const ai = state.status?.ai || {};
  el.innerHTML = `<h1>AI Research Assistant</h1><p class="sub">Answers only from news and research notes stored on this computer, with the items it used. ${ai.available ? "" : "The local model is off, so you'll get the matching items without a written answer."}</p>
    <section class="panel"><div class="ask"><input class="inp" id="q" placeholder="e.g. What happened with Yes Bank's rating? What orders did infra companies win?"><button class="btn" id="go">Ask</button></div>
    <div id="ans"></div></section>`;
  const go = async () => {
    const q = $("#q").value.trim(); if (!q) return;
    $("#ans").innerHTML = `<div class="answer muted">Searching${ai.available ? " and asking the local model" : ""}…</div>`;
    try {
      const r = await post("/api/ask", { question: q });
      $("#ans").innerHTML = `<div class="answer">${esc(r.answer)}</div><div class="panel-head">Stored items used<span class="meta">${esc(r.model)}</span></div>
        ${(r.sources || []).map((s, i) => `<div class="row" data-story="${s.story_id}"><div class="t">[${i + 1}]</div><div class="t">${fmtTime(s.published_at)}</div><div><div class="hl">${esc(s.headline)}</div><div class="src">${esc(srcLabel(s.source))} ${s.is_mock ? '<span class="mocktag">MOCK</span>' : ""}</div></div><div class="tags">${s.symbol ? `<span class="tag sym">${esc(s.symbol)}</span>` : ""}</div></div>`).join("")}`;
      bindRows($("#ans"));
    } catch (e) { $("#ans").innerHTML = `<div class="answer">${esc(e.message)}</div>`; }
  };
  $("#go").onclick = go; $("#q").onkeydown = (e) => { if (e.key === "Enter") go(); };
};

views.company = async (el, arg) => {
  if (!arg) {
    el.innerHTML = `<h1>Company Intelligence</h1><p class="sub">Search a symbol at the top, or pick one below.</p><section class="panel"><div class="form"><input class="inp" id="cSym" placeholder="NSE symbol" style="width:220px"><button class="btn" id="cGo">Open</button></div></section>`;
    $("#cGo").onclick = () => (location.hash = "#company/" + $("#cSym").value.trim().toUpperCase());
    return;
  }
  const c = await api("/api/company/" + encodeURIComponent(arg));
  el.innerHTML = `<h1 class="mono">${esc(c.symbol)} <span class="muted" style="font-family:var(--sans);font-weight:400">${esc(c.info?.name || "")}</span></h1>
    <p class="sub">${esc(c.info?.industry || "Industry not known yet")} ${c.in_holdings ? " · <b style='color:var(--p1)'>in your holdings</b>" : ""}${c.in_watchlists.length ? " · on " + c.in_watchlists.map(esc).join(", ") : ""}</p>
    <div class="grid"><section class="panel"><div class="panel-head">News history<span class="meta">${c.stories.length} stories</span></div><div class="panel-body">${c.stories.map(storyRow).join("") || `<div class="empty">No stored news for ${esc(c.symbol)}.</div>`}</div></section>
    <section class="panel"><div class="panel-head">Research memory</div>${c.notes.map((n) => `<div class="mini"><div class="n mono">${fmtDate(n.noted_at)} · ${esc(n.kind)}</div><div>${esc(n.text)}</div></div>`).join("") || `<div class="empty">No research notes yet. Notes are added when a P1–P3 story is analysed.</div>`}
      <div class="form" style="border-top:1px solid var(--line);border-bottom:0">${c.in_holdings ? "" : `<button class="btn ghost" id="addHold">Add to holdings</button>`}</div></section></div>`;
  bindRows(el);
  const ah = $("#addHold"); if (ah) ah.onclick = async () => { await post("/api/holdings", { symbol: c.symbol }); toast("Added to holdings"); render(); };
};

views.market = async (el) => {
  el.innerHTML = `<h1>Market Overview</h1><p class="sub">Indices and sector performance.</p>
    <section class="panel"><div class="empty">No market data source is authorised yet, so nothing is shown here. This panel never shows simulated or stale numbers as live.<br><br>Pick a data source you're allowed to use and it can be connected here.</div></section>`;
};

views.history = async (el) => {
  const all = await api("/api/alerts?limit=1000");
  el.innerHTML = `<h1>Alert History</h1><p class="sub">Every alert raised, with when and why.</p>
    <section class="panel"><div class="filters"><input class="inp" id="hq" placeholder="Search headline or symbol" style="flex:1"><span class="muted">${all.length} alerts</span></div>
    <div class="panel-body" id="hl">${all.map(alertRow).join("") || `<div class="empty">No alerts yet.</div>`}</div></section>`;
  bindAlertRows(el);
  $("#hq").oninput = (e) => {
    const q = e.target.value.toLowerCase();
    $("#hl").innerHTML = all.filter((a) => (a.headline + " " + (a.symbol || "")).toLowerCase().includes(q)).map(alertRow).join("");
    bindAlertRows($("#hl"));
  };
};

views.settings = async (el) => {
  const [src, audit] = await Promise.all([api("/api/sources"), api("/api/audit?limit=60")]);
  const st = state.status || {};
  const ai = st.ai || {};
  const rows = src.sources.map((s) => `<tr><td>${esc(s.kind === "telegram_public" ? "Telegram public preview" : s.kind.toUpperCase())}</td><td class="mono">${esc(s.name)}</td><td class="muted">${esc(s.note)}</td>
    <td>${["telegram_public", "nse", "bse"].includes(s.kind) ? `<button class="toggle ${s.authorized ? "on" : ""}" data-src="${s.id}" data-on="${s.authorized}" title="${s.authorized ? "Authorised" : "Off"}"></button>` : ""}</td></tr>`).join("");
  el.innerHTML = `<h1>Settings &amp; Integrations</h1><p class="sub">Sources, Telegram, the AI model and the audit log.</p>
    <div class="grid"><div style="display:flex;flex-direction:column;gap:14px">
    <section class="panel"><div class="panel-head">News sources${st.is_mock ? '<span class="meta">Mock mode reads saved data; these switches apply to live mode</span>' : ""}</div>
      <table class="table"><tr><th>Type</th><th>Name</th><th>Note</th><th>On</th></tr>${rows}</table></section>
    <section class="panel"><div class="panel-head">Telegram account (read-only reader)</div>
      <div class="kv"><div class="k">Status</div><div>${esc(st.telegram_account || "")}</div>
      <div class="k">Allowlisted channels</div><div>${src.telegram_account_allowlist.length ? src.telegram_account_allowlist.map((c) => `<span class="tag">${esc(c.username)}${c.pinned ? "" : " (not pinned)"}</span>`).join(" ") : "none"}</div>
      <div class="k">How to change</div><div class="muted">Channels can only be added with the login tool in a terminal, after you approve the security review. This page can't add channels or touch your account.</div></div></section>
    <section class="panel"><div class="panel-head">Alerts on this computer</div><div class="kv"><div class="k">Desktop notifications</div><div><button class="btn ghost" id="notifBtn">${state.notify ? "On for P1 and P2" : "Turn on for P1 and P2"}</button></div></div></section>
    </div>
    <div style="display:flex;flex-direction:column;gap:14px">
    <section class="panel"><div class="panel-head">AI model</div><div class="kv">
      <div class="k">Provider</div><div>${esc(ai.provider || "")} ${ai.model ? `· <span class="mono">${esc(ai.model)}</span>` : ""}</div>
      <div class="k">Status</div><div>${esc(ai.detail || "")}</div><div class="k">Queue</div><div>${esc(ai.queued ?? 0)} waiting${ai.busy ? ", one running" : ""}</div></div></section>
    <section class="panel"><div class="panel-head">Audit log<span class="meta">no secrets or message text from private chats are ever logged</span></div>
      <table class="table">${audit.map((a) => `<tr><td class="mono muted">${esc(a.at)}</td><td>${esc(a.component)}</td><td>${esc(a.action)}</td><td class="muted">${esc(a.detail)}</td></tr>`).join("")}</table></section>
    </div></div>`;
  el.querySelectorAll("[data-src]").forEach((b) => b.onclick = async () => { await post(`/api/sources/${b.dataset.src}`, { authorized: b.dataset.on !== "1" }); toast("Saved. It applies from the next fetch."); render(); });
  $("#notifBtn").onclick = async () => {
    if (!("Notification" in window)) return toast("This browser has no notifications");
    const p = await Notification.requestPermission(); state.notify = p === "granted"; localStorage.setItem("mit.notify", state.notify ? "1" : "0"); render();
  };
};

// ------------------------------------------------------------------ story drawer (the nine-field report)
async function openStory(id) {
  const s = await api("/api/story/" + id);
  const r = s.report;
  $("#drawerTitle").textContent = `Story · ${s.priority || "P4"}`;
  const list = (xs) => (xs && xs.length ? `<ul>${xs.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : `<p class="muted">Nothing noted.</p>`);
  const companies = r ? r.affected.companies.map((c) => `<a class="tag sym" href="#company/${esc(c.symbol)}">${esc(c.symbol)}</a>${c.name ? ` <span class="muted">${esc(c.name)}</span>` : ""}`).join(" ") : (s.symbols || []).map((x) => `<span class="tag sym">${esc(x)}</span>`).join(" ");
  $("#drawerBody").innerHTML = `<div class="rep">
    ${s.is_mock ? `<div class="note">MOCK DATA: a saved item replayed for testing, not live news.</div>` : ""}
    <h2>${esc(s.headline)}</h2>
    <div class="facts">
      <div class="fact"><div class="k">Priority</div><div class="v"><span class="pri ${esc(s.priority)}" style="padding:0 6px">${esc(s.priority)}</span></div></div>
      <div class="fact"><div class="k">Sentiment</div><div class="v ${sentClass(r?.sentiment || s.sentiment)}" style="background:none">${esc(r?.sentiment || s.sentiment)}</div></div>
      <div class="fact"><div class="k">Importance</div><div class="v">${esc(s.importance)}</div></div>
      <div class="fact"><div class="k">Source</div><div class="v rel ${relClass(s.reliability)}" style="font-size:12px">${esc(s.reliability)}</div></div>
    </div>
    ${r ? `
    <div class="sec"><h3>1 · News summary</h3><p>${esc(r.summary)}</p></div>
    <div class="sec"><h3>2 · Affected companies and sectors</h3><p>${companies || "None identified"}${r.affected.sectors.length ? `<br><span class="muted">Sectors: ${r.affected.sectors.map(esc).join(", ")}</span>` : ""}</p></div>
    <div class="sec"><h3>3 · Overall sentiment</h3><p>${esc(r.sentiment)}</p></div>
    <div class="sec"><h3>4 · Fundamental impact</h3><p>${esc(r.fundamental_impact)}</p></div>
    <div class="sec"><h3>5 · Trading impact (potential)</h3><p>${esc(r.trading_impact)}</p>${r.risks?.length ? `<p class="muted" style="margin-top:6px">What could go against it:</p>${list(r.risks)}` : ""}<div class="note">${esc(r.observed_reaction)}</div></div>
    <div class="sec"><h3>6 · News importance</h3><p>${esc(r.importance)} · priority ${esc(r.priority)}</p></div>
    <div class="sec"><h3>7 · Source reliability</h3><p>${esc(r.reliability)}${r.reliability_reason ? ` <span class="muted">(${esc(r.reliability_reason)})</span>` : ""}</p></div>
    <div class="sec"><h3>8 · AI confidence</h3><p>${esc(r.confidence)} · ${esc(r.confidence_reason)}</p></div>
    <div class="sec"><h3>9 · What to watch next</h3>${list(r.watch_next)}</div>
    <div class="sec"><h3>Analysis details</h3><p class="muted">Model: ${esc(r.model)}${r.checks?.length ? "<br>Checks: " + r.checks.map(esc).join("; ") : ""}</p>
      <p style="margin-top:8px"><button class="btn ghost" id="reAnalyse">Analyse again</button></p></div>`
    : `<div class="note">No report yet. Reports are written for P1–P3 stories.</div><button class="btn ghost" id="reAnalyse">Analyse this story</button>`}
    <div class="sec"><h3>Why this priority</h3>${list(s.reasons)}</div>
    <div class="sec"><h3>Sources (${s.items.length})</h3>${s.items.map((it) => `<div class="src-item"><span class="mono muted">${fmtDate(it.published_at)}</span> · ${esc(srcLabel(it.source))} ${it.is_mock ? '<span class="mocktag">MOCK</span>' : ""}${it.timestamp_ok ? "" : ` <span style="color:var(--warn)">time check: ${esc(it.timestamp_note)}</span>`}
      <div>${safeUrl(it.link) ? `<a href="${esc(safeUrl(it.link))}" target="_blank" rel="noopener noreferrer">${esc(it.headline)}</a>` : esc(it.headline)}</div>
      ${it.body ? `<div class="muted" style="margin-top:3px;white-space:pre-wrap">${esc(it.body.slice(0, 600))}</div>` : ""}</div>`).join("")}</div>
  </div>`;
  $("#drawer").hidden = false;
  const b = $("#reAnalyse"); if (b) b.onclick = async () => { await post(`/api/story/${id}/analyse`); toast("Queued for analysis"); };
}
$("#drawerClose").onclick = () => ($("#drawer").hidden = true);
document.addEventListener("keydown", (e) => { if (e.key === "Escape") $("#drawer").hidden = true; });

// ------------------------------------------------------------------ search
let sugT;
$("#globalSearch").addEventListener("input", (e) => {
  clearTimeout(sugT);
  const q = e.target.value.trim();
  if (!q) { $("#searchSuggest").hidden = true; return; }
  sugT = setTimeout(async () => {
    const list = await api("/api/symbols?q=" + encodeURIComponent(q));
    const box = $("#searchSuggest");
    box.innerHTML = list.map((s) => `<div data-sym="${esc(s.symbol)}"><span class="mono">${esc(s.symbol)}</span><span class="muted">${esc(s.name)}</span></div>`).join("") + `<div data-q="${esc(q)}"><span>Search news for “${esc(q)}”</span></div>`;
    box.hidden = false;
    box.querySelectorAll("[data-sym]").forEach((d) => d.onclick = () => { box.hidden = true; location.hash = "#company/" + d.dataset.sym; });
    box.querySelectorAll("[data-q]").forEach((d) => d.onclick = () => { box.hidden = true; state.filters.q = d.dataset.q; location.hash = "#live"; render(); });
  }, 150);
});
$("#globalSearch").addEventListener("keydown", (e) => { if (e.key === "Enter") { $("#searchSuggest").hidden = true; state.filters.q = e.target.value.trim(); location.hash = "#live"; render(); } });
document.addEventListener("click", (e) => { if (!e.target.closest(".search")) $("#searchSuggest").hidden = true; });

// ------------------------------------------------------------------ routing, live updates, notifications
async function render() {
  const [name, arg] = (location.hash.slice(1) || "live").split("/");
  state.view = views[name] ? name : "live";
  document.querySelectorAll("#nav a").forEach((a) => a.classList.toggle("active", a.dataset.view === state.view));
  const el = $("#view");
  const scroll = el.scrollTop;
  try { await views[state.view](el, arg ? decodeURIComponent(arg) : ""); el.scrollTop = scroll; }
  catch (e) { el.innerHTML = `<div class="empty">Couldn't load this view: ${esc(e.message)}</div>`; }
}
window.addEventListener("hashchange", () => { $("#drawer").hidden = true; $("#view").scrollTop = 0; render(); });

async function checkNewAlerts() {
  const alerts = await api("/api/alerts?unseen=1&limit=50");
  const fresh = alerts.filter((a) => !state.lastAlertIds.has(a.id));
  if (state.lastAlertIds.size && state.notify) {
    fresh.filter((a) => a.priority === "P1" || a.priority === "P2").slice(0, 3).forEach((a) => {
      try { new Notification(`${a.priority} ${a.symbol || ""}`.trim(), { body: a.headline, tag: "mit-" + a.id }); } catch (_) {}
    });
  }
  alerts.forEach((a) => state.lastAlertIds.add(a.id));
}

let pending = false;
function onUpdate() {
  if (pending) return;
  pending = true;
  setTimeout(async () => {
    pending = false;
    await loadStatus().catch(() => {});
    await checkNewAlerts().catch(() => {});
    if (!document.activeElement || !["INPUT", "SELECT"].includes(document.activeElement.tagName)) render();
  }, 400);
}
function connect() {
  const es = new EventSource("/api/stream");
  es.onmessage = onUpdate;
  es.onerror = () => { $("#statusBar").insertAdjacentHTML("afterbegin", `<span class="pill bad"><span class="dot"></span>Disconnected, retrying</span>`); };
}
setInterval(() => { $("#clock").textContent = new Date().toLocaleString("en-IN", { weekday: "short", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false, timeZone: "Asia/Kolkata" }) + " IST"; }, 1000);
setInterval(() => loadStatus().catch(() => {}), 15000);

state.notify = localStorage.getItem("mit.notify") === "1" && "Notification" in window && Notification.permission === "granted";
loadStatus().then(checkNewAlerts).finally(() => { render(); connect(); });
