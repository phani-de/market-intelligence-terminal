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
      <div class="src"><span>${esc(srcLabel(s.source))}</span>${multi}<span class="rel ${relClass(s.reliability)}">${esc(s.reliability || "")}</span><span>${esc(s.importance || "")}</span>${s.category === "image" ? `<span class="tag" title="Text read from a picture. It can contain reading mistakes.">read from image</span>` : ""}${mock}</div></div>
    <div class="tags">${syms}${more}${sent}${ai}</div>
  </div>`;
}
function bindRows(root) { root.querySelectorAll("[data-story]").forEach((el) => el.addEventListener("click", () => openStory(el.dataset.story))); }

// ------------------------------------------------------------------ prices (Zerodha Kite, read-only)
const money = (n) => "₹" + Number(n).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const moveText = (n) => (n == null ? `<span class="muted">–</span>` : `<span class="${n > 0 ? "c-pos" : n < 0 ? "c-neg" : "muted"}">${n > 0 ? "▲ +" : n < 0 ? "▼ −" : ""}${Math.abs(n).toFixed(2)}%</span>`);
function kiteNote(k, latest) {
  if (k.is_mock) return `<div class="note gap"><span class="mocktag">MOCK</span> These prices are made up for testing.</div>`;
  const old = latest ? ` Prices below are from ${esc(fmtDate(latest))} and are not updating.` : "";
  if (k.state === "off") return `<div class="note gap">Prices need your read-only Zerodha Kite connection, which is not set up. Nothing is estimated.${old}</div>`;
  if (k.state === "login") return `<div class="note warn gap">Log in to Kite to get today's prices: run <span class="mono">python -m mit.kite.connect login</span> in a terminal window.${old}</div>`;
  if (k.state === "problem") return `<div class="note warn gap">${esc(k.detail)}. The app will try again by itself.${old}</div>`;
  return `<div class="note gap">Prices from Zerodha Kite${latest ? `, latest trade ${esc(fmtDate(latest))}` : ": loading"}. Moves compare with the price that long ago. A dash means there isn't enough data. Labels describe the chart; they are not buy or sell signals.</div>`;
}
const indexRows = (xs) => (xs || []).map((x) => `<div class="mini"><div class="line"><span class="sym">${esc(x.name)}</span>${x.is_mock ? `<span class="mocktag">MOCK</span>` : ""}<span class="end mono">${Number(x.price).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</span><span class="mono">${moveText(x.day)}</span></div><div class="n">as of ${esc(fmtDate(x.at))}</div></div>`).join("");
const noIndices = `<div class="empty">Shown after you log in to Zerodha Kite. Nothing is estimated.</div>`;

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
  const ai = st.ai || {}, kt = st.kite || { state: "off" };
  if (kt.state !== "off") pills.push(`<span class="pill ${kt.state === "on" ? "ok" : kt.state === "login" ? "idle" : "bad"}" title="${esc(kt.detail || "Zerodha Kite, read-only")}"><span class="dot"></span>${{ on: "Kite prices", login: "Kite: log in", problem: "Kite: problem" }[kt.state]}</span>`);
  pills.push(`<span class="pill ${ai.available ? "ok" : "idle"}" title="${esc(ai.detail || "")}"><span class="dot"></span>AI ${esc(ai.available ? (ai.model || "ready") : "off")}${ai.busy ? " · working" : ""}</span>`);
  $("#statusBar").innerHTML = pills.join("");
  const c = st.counts, own = c.unseen_mine ?? c.unseen_alerts;              // other market news counts as one alert
  $("#alertCount").textContent = own + (c.unseen_alerts > own ? 1 : 0) || "";
  $("#navFoot").innerHTML = `${st.is_mock ? "<b style='color:#ffd27a'>Mock mode</b><br>" : ""}Last update ${esc(ago(st.last_cycle))}<br>Telegram account: ${esc(st.telegram_account)}${st.cycle_error ? `<br><span style="color:var(--neg)">${esc(st.cycle_error)}</span>` : ""}`;
  return st;
}

// ------------------------------------------------------------------ views
const views = {};

// "New since you last caught up": the owner's stocks, then big market news, then sectors, then a count
function catchupPanel(c) {
  if (!c) return "";
  const part = (title, xs, total) => xs.length ? `<div class="cu-head">${title}${total > xs.length ? ` <span class="muted">first ${xs.length} of ${total}</span>` : ""}</div>${xs.map(storyRow).join("")}` : "";
  const ai = c.ai ? `<ul class="brief">${c.ai.lines.map((l) => `<li>${esc(l.text)}${l.rumour ? ` <span class="rel rum">Rumour</span>` : ""} <button class="srclink" data-story="${Number(l.story)}" title="Open the original news">${esc(l.label)}</button></li>`).join("")}</ul>
      <div class="note gap">Written by the AI on this computer at ${esc(fmtTime(c.ai.at))} from the ${c.ai.read} most important stories. It can make mistakes, so check the source before relying on a line.${c.ai.newer ? ` ${c.ai.newer} newer important ${c.ai.newer === 1 ? "story is" : "stories are"} only in the list below.` : ""}</div>`
    : c.ai_waiting && state.status?.ai?.available ? `<div class="note gap">The AI is writing a short summary. The list below is ready now.</div>` : "";
  const gaps = c.gaps.length ? `<div class="note warn gap">Some posts are missing because the terminal was off: ${c.gaps.map((g) => `about ${Number(g.missed)} from ${esc(g.channel)}`).join(", ")}. You can read them in Telegram.</div>` : "";
  const sectors = c.sectors.length ? `<div class="cu-head">By sector <span class="muted">from sector words in the news</span></div>${c.sectors.map((g) => `<div class="mini" data-story="${g.top.story_id}" style="cursor:pointer"><div class="line"><b>${esc(g.name)}</b><span class="counts"><span class="c-pos">▲ ${g.pos} positive</span><span class="c-neg">▼ ${g.neg} negative</span><span class="muted">${g.other} unclear or mixed</span></span></div><div class="n">${esc(g.top.headline)}</div></div>`).join("")}` : "";
  return `<section class="panel catchup"><div class="panel-head">${c.since ? `New since ${esc(fmtDate(c.since))}` : "New in the last 24 hours"}<span class="meta">${c.total} ${c.total === 1 ? "story" : "stories"} ${c.total || c.gaps.length ? `<button class="btn" id="caughtUp" data-upto="${Number(c.upto)}" title="Clears this list and its alerts. The news stays in Live Market News.">Caught up</button>` : ""}</span></div>
    ${gaps}${c.total ? `${ai}${part("Your stocks", c.mine, c.mine_total)}${part("Big market news", c.market, c.market_total)}${sectors}
    ${c.rest ? `<div class="cu-foot muted">${c.rest} other ${c.rest === 1 ? "story" : "stories"} rated less important. <a href="#live">See all news</a></div>` : ""}` : `<div class="empty">You're up to date.</div>`}</section>`;
}

views.today = async (el) => {
  const [t, cu] = await Promise.all([api("/api/today"), api("/api/catchup").catch(() => null)]);      // null: a terminal started before this update
  const m = t.mood, total = m.pos + m.neg + m.other;
  const bar = (x) => { const n = x.pos + x.neg + x.other || 1; return `<div class="bar" aria-hidden="true"><span class="b-pos" style="width:${(x.pos / n) * 100}%"></span><span class="b-oth" style="width:${(x.other / n) * 100}%"></span><span class="b-neg" style="width:${(x.neg / n) * 100}%"></span></div>`; };
  const counts = (x) => `<span class="c-pos">▲ ${x.pos} positive</span> <span class="c-neg">▼ ${x.neg} negative</span> <span class="muted">${x.other} unclear or mixed</span>`;
  const cls = { "Negative news": "s-neg", "Positive news": "s-pos", "Mixed news": "s-mix" };
  const stocks = t.my_stocks.map((x) => `<div class="mini" ${x.top ? `data-story="${x.top.story_id}" style="cursor:pointer"` : ""}>
      <div class="line"><a class="sym" href="#company/${encodeURIComponent(x.symbol)}" data-stop>${esc(x.symbol)}</a><span class="tag">${x.kind === "holding" ? "Holding" : "Watchlist"}</span>
      <span class="sent ${cls[x.status] || "s-neu"}">${esc(x.status)}</span><span class="muted end">${x.count || ""}</span></div>
      ${x.top ? `<div class="n">${esc(x.top.headline)}</div>` : ""}</div>`).join("");
  const rows = (xs, none) => xs.map(storyRow).join("") || `<div class="empty">${none}</div>`;
  el.innerHTML = `<h1>Today</h1><p class="sub">The 24 hours up to ${esc(fmtDate(t.as_of))}, from the news stored on this computer.</p>
    ${state.status && !state.status.sources_on ? `<div class="note warn">No news source is switched on, so no news will arrive. <a href="#settings">Choose channels in Settings</a>.</div>` : ""}
    ${catchupPanel(cu)}
    <div class="today">
      <section class="panel"><div class="panel-head">In short</div><ul class="brief">${t.brief.map((b) => `<li>${esc(b)}</li>`).join("")}</ul></section>
      <section class="panel"><div class="panel-head">News mood<span class="meta">tone of news, not prices</span></div>
        <div class="pad">${total ? bar(m) + `<div class="counts">${counts(m)}</div>` : `<span class="muted">No important news yet.</span>`}</div></section>
    </div>
    ${morningPanel(t.morning)}
    <div class="grid">
      <div class="stack">
        <section class="panel"><div class="panel-head">Most important now<span class="meta"><a href="#live">All news</a></span></div><div class="panel-body">${rows(t.top, "No stories in the last 24 hours.")}</div></section>
        <section class="panel"><div class="panel-head">Market-wide news</div><div class="panel-body">${rows(t.market_wide, "No market-wide stories in the last 24 hours.")}</div></section>
      </div>
      <div class="stack">
        <section class="panel"><div class="panel-head">My stocks in the news<span class="meta"><button class="btn ghost" data-add>+ Add stock</button></span></div>${stocks || `<div class="empty">Add stocks you own or watch to see their news here.</div>`}</section>
        <section class="panel"><div class="panel-head">News by industry</div>${t.industries.map((g) => `<div class="mini"><div>${esc(g.name)}</div>${bar(g)}<div class="counts">${counts(g)}</div></div>`).join("") || `<div class="empty">No industry news yet.</div>`}</section>
        <section class="panel"><div class="panel-head">Indices and India VIX</div>${indexRows(t.indices) || noIndices}</section>
      </div>
    </div>`;
  el.querySelectorAll("[data-stop]").forEach((a) => a.addEventListener("click", (e) => e.stopPropagation()));
  bindRows(el); bindAdd(el); bindReports(el);
  const done = $("#caughtUp"); if (done) done.onclick = async () => { try { await post("/api/catchup/done", { upto: Number(done.dataset.upto) }); toast("Caught up. New news will start a fresh list."); await loadStatus(); } catch (e) { toast(e.message); } render(); };
};

views.live = async (el) => {
  const f = state.filters;
  const qs = new URLSearchParams({ priority: [...f.pri].join(","), q: f.q, source: f.source });
  const [feed, alerts, holds, wls] = await Promise.all([api("/api/feed?" + qs), api("/api/alerts?unseen=1&limit=12"), api("/api/holdings"), api("/api/watchlists")]);
  const own = alerts.filter((a) => a.priority !== "P3"), waiting = state.status?.counts || {}, others = (waiting.unseen_alerts || 0) - (waiting.unseen_mine ?? own.length);
  const group = others > 0 ? `<a class="bcard P3" href="#breaking"><div class="top"><span class="pri P3" style="padding:0 6px">P3</span><span>Grouped</span></div><div class="hl">${others} other market ${others === 1 ? "story" : "stories"}</div><div class="top"><span>Not about your stocks. Open the list</span></div></a>` : "";
  const breaking = own.length || group ? own.map((a) => `<div class="bcard ${esc(a.priority)}" data-story="${a.story_id}">
      <div class="top"><span class="pri ${esc(a.priority)}" style="padding:0 6px">${esc(a.priority)}</span>${a.symbol ? `<span class="tag sym">${esc(a.symbol)}</span>` : ""}<span>${fmtTime(a.published_at)}</span>${a.is_mock ? `<span class="mocktag">MOCK</span>` : ""}</div>
      <div class="hl">${esc(a.headline)}</div>
      <div class="top"><span class="sent ${sentClass(a.sentiment)}">${esc(a.sentiment || "")}</span><span class="rel ${relClass(a.reliability)}">${esc(a.reliability || "")}</span></div></div>`).join("") + group
    : `<div class="empty" style="width:100%">No unseen alerts.</div>`;
  const chips = ["P1", "P2", "P3", "P4"].map((p) => `<button class="chip ${f.pri.has(p) ? "on" : ""}" data-pri="${p}">${p}</button>`).join("");
  const sources = [...new Set((state.status?.sources || []).map((h) => h.source.split(" ")[0]))];
  el.innerHTML = `
    <h1>Live Market News</h1><p class="sub">Every story from NSE, BSE and your authorised Telegram channels, newest first. Priority (P1–P4) and sentiment are scored separately.</p>${state.status?.last_cycle ? `<p class="sub" id="fresh">Last checked ${fmtTime(state.status.last_cycle)} · ${feed.length ? `newest story ${f.pri.size || f.q || f.source ? "matching your filter " : ""}${fmtDate(feed[0].published_at)}` : "no stories yet"}</p>` : ""}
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
        <section class="panel"><div class="panel-head">My Holdings<span class="meta"><a href="#stocks/holdings">Manage</a></span></div>
          ${miniList(holds.map((h) => ({ sym: h.symbol, s: h.stories[0], n: h.stories.length })), "Add holdings to get P1 alerts.")}</section>
        <section class="panel"><div class="panel-head">Watchlists<span class="meta"><a href="#stocks/watchlist">Manage</a></span></div>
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
  const own = alerts.filter((a) => a.priority !== "P3"), others = alerts.filter((a) => a.priority === "P3");
  el.innerHTML = `<h1>Breaking News Alerts</h1><p class="sub">News on your stocks alerts you story by story. Other important market news is grouped into one alert.</p>
    <section class="panel"><div class="panel-head">Your stocks: ${own.length} unseen<span class="meta"><button class="btn ghost" id="seenAll">Mark all as seen</button></span></div>
    <div class="panel-body">${own.map(alertRow).join("") || `<div class="empty">No unseen news on your stocks.</div>`}</div></section>
    ${others.length ? `<details class="panel group" ${state.groupOpen ? "open" : ""}><summary class="panel-head"><span class="pri P3">P3</span>Other market news: ${others.length} ${others.length === 1 ? "story" : "stories"}<span class="meta">open or close</span></summary><div class="panel-body">${others.map(alertRow).join("")}</div></details>` : ""}`;
  bindAlertRows(el);
  const box = $("details.group", el); if (box) box.ontoggle = () => { state.groupOpen = box.open; };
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

// My Stocks: one tab, two subtabs (#stocks/holdings and #stocks/watchlist)
const mine = { list: 0, symbol: "" };
const MOVES = ["15 min", "1 hour", "1 day", "1 week", "1 month"];
views.stocks = async (el, arg) => {
  const watching = arg === "watchlist";
  const d = await api(`/api/my-stocks?kind=${watching ? "watchlist" : "holding"}${watching && mine.list ? "&watchlist=" + mine.list : ""}`);
  d.kite = d.kite || { state: "off" };                                   // a terminal started before this page was updated
  if (watching && mine.list && !d.lists.some((w) => w.id === mine.list)) { mine.list = 0; return views.stocks(el, arg); }
  if (!d.stocks.some((s) => s.symbol === mine.symbol)) mine.symbol = "";
  const cls = { "Negative news": "s-neg", "Positive news": "s-pos", "Mixed news": "s-mix" };
  const news = mine.symbol ? d.news.filter((n) => n.symbols.includes(mine.symbol)) : d.news;
  const parts = (s) => (s.parts || []).length > 1 || (s.parts || []).some((p) => p.broker !== "Zerodha") ? `<div class="parts">${s.parts.map((p) => `<span class="tag">${esc(p.broker)} ${Number(p.quantity)}${p.avg_price != null ? ` @ ₹${Number(p.avg_price)}` : ""}${p.broker === "Zerodha" ? "" : ` <button class="x" data-drop="${esc(p.broker)}" data-of="${esc(s.symbol)}" title="Remove the ${esc(p.broker)} shares" aria-label="Remove the ${esc(p.broker)} shares of ${esc(s.symbol)}">✕</button>`}</span>`).join(" ")}</div>` : "";
  const owned = (s) => [s.quantity != null ? `${s.quantity} shares` : "", s.avg_price != null ? `avg ₹${s.avg_price}` : "", s.from_kite ? "from Zerodha" : "", s.parts ? (s.typed != null && !s.typed_counted ? `you also typed ${s.typed} without a broker: not added to the total` : "") : s.from_kite && s.typed != null && s.typed !== s.quantity ? `you typed ${s.typed}` : "", (s.no_average || []).length && s.parts.length > 1 ? `no average price for ${s.no_average.join(", ")}` : "", s.kite_note || "", s.notes || ""].filter(Boolean).join(" · ");
  const table = d.stocks.length ? `<div class="scroll"><table class="table moves"><thead><tr><th>Stock</th><th class="num">Price</th>${MOVES.map((m) => `<th class="num">${m}</th>`).join("")}${watching ? "" : `<th class="num">Since you bought</th>`}<th>Breakouts and patterns</th><th>News, 24 h</th><th></th></tr></thead><tbody>
    ${d.stocks.map((s) => `<tr><td><a class="sym" href="#company/${encodeURIComponent(s.symbol)}">${esc(s.symbol)}</a> <span class="muted">${esc(s.name)}</span>${s.exchange ? ` <span class="tag" title="Price from BSE">${esc(s.exchange)}</span>` : ""}<div class="muted small">${esc(watching ? s.lists.map((w) => w.name).join(", ") : owned(s))}</div>${watching ? "" : parts(s)}${s.needs_name ? `<button class="srclink" data-name-stock="${esc(s.symbol)}" title="Its news is found by this name">Add company name to get its news</button>` : ""}</td>
      <td class="num" title="${s.quote ? "Last trade " + esc(fmtDate(s.quote.at)) : "No price"}">${s.quote ? money(s.quote.price) : `<span class="muted">–</span>`}</td>
      ${MOVES.map((m) => `<td class="num">${moveText(s.quote?.moves[m])}</td>`).join("")}${watching ? "" : `<td class="num">${moveText(s.gain)}</td>`}
      <td>${(s.quote?.labels || []).map((x) => `<span class="tag">${esc(x)}</span>`).join(" ") || `<span class="muted">–</span>`}${s.quote?.note ? `<div class="muted small">${esc(s.quote.note)}</div>` : ""}</td>
      <td><span class="sent ${cls[s.status] || "s-neu"}">${esc(s.status)}</span></td>
      <td class="acts">${watching ? "" : `<button class="btn ghost" data-add data-dest="holding" data-symbol="${esc(s.symbol)}">Edit</button> `}${!watching && s.source === "kite" && d.kite.state === "on" ? "" : `<button class="btn danger" data-remove="${esc(s.symbol)}">Remove</button>`}</td></tr>`).join("")}</tbody></table></div>
    ${kiteNote(d.kite, d.stocks.map((s) => s.quote?.at || "").sort().pop())}${!watching && d.kite.skipped ? `<div class="note gap">${Number(d.kite.skipped)} Zerodha holding(s) could not be recognised and are not shown.</div>` : ""}`
    : `<div class="empty">${watching ? "No stocks here yet. Use “+ Add stock” to start watching one." : "No holdings yet. Use “+ Add stock” to add one."}</div>`;
  const lists = watching ? `<div class="filters"><button class="chip ${mine.list ? "" : "on"}" data-list-pick="0">All lists</button>${d.lists.map((w) => `<button class="chip ${mine.list === w.id ? "on" : ""}" data-list-pick="${w.id}">${esc(w.name)} (${w.count})</button>`).join("")}
      <input class="inp" id="wName" placeholder="New watchlist name" maxlength="60" aria-label="New watchlist name"><button class="btn ghost" id="wAdd">Create list</button>${mine.list ? `<button class="btn danger" id="wDel">Delete this list</button>` : ""}</div>` : "";
  el.innerHTML = `<h1>My Stocks</h1>
    <div class="subtabs" role="tablist">${[["holdings", "My Holdings"], ["watchlist", "My Watchlist"]].map(([k, t]) => `<a role="tab" href="#stocks/${k}" aria-selected="${(k === "watchlist") === watching}" class="${(k === "watchlist") === watching ? "on" : ""}">${t}</a>`).join("")}</div>
    <div class="stack">
      <section class="panel"><div class="panel-head">How they're moving<span class="meta"><button class="btn" data-add data-dest="${watching ? "watchlist" : "holding"}" ${mine.list && watching ? `data-list="${mine.list}"` : ""}>+ Add stock</button> <button class="btn ghost" id="manyOpen">${watching ? "Paste many" : "Import from a broker"}</button></span></div>${lists}${table}</section>
      <section class="panel"><div class="panel-head">Need to know<span class="meta">from the last 24 hours of news</span></div>${d.need_to_know.map((n) => `<div class="mini" data-story="${n.story_id}" style="cursor:pointer"><div class="line"><span class="sym">${esc(n.symbol)}</span><span class="${n.tone === "neg" ? "c-neg" : n.tone === "pos" ? "c-pos" : ""}">${esc(n.why)}</span>${n.is_mock ? `<span class="mocktag">MOCK</span>` : ""}</div><div class="n">${esc(n.headline)}</div></div>`).join("") || `<div class="empty">Nothing stands out in the last 24 hours.</div>`}</section>
      <section class="panel"><div class="panel-head">News on these stocks<span class="meta"><select id="newsSym" aria-label="Show news for"><option value="">All stocks</option>${d.stocks.map((s) => `<option ${s.symbol === mine.symbol ? "selected" : ""}>${esc(s.symbol)}</option>`).join("")}</select></span></div><div class="panel-body">${news.map(storyRow).join("") || `<div class="empty">No stored news yet.</div>`}</div></section>
    </div>`;
  bindRows(el); bindAdd(el);
  const act = async (fn) => { try { await fn(); } catch (e) { toast(e.message); } render(); };
  $("#manyOpen").onclick = () => openMany(watching ? "watchlist" : "holding", mine.list);
  el.querySelectorAll("[data-name-stock]").forEach((b) => (b.onclick = () => nameStock(b.dataset.nameStock)));
  el.querySelectorAll("[data-drop]").forEach((b) => (b.onclick = () => { if (confirm(`Remove your ${b.dataset.drop} shares of ${b.dataset.of}?`)) act(() => del(`/api/holdings/${encodeURIComponent(b.dataset.of)}/brokers/${encodeURIComponent(b.dataset.drop)}`)); }));
  $("#newsSym").onchange = (e) => { mine.symbol = e.target.value; e.target.blur(); render(); };
  el.querySelectorAll("[data-list-pick]").forEach((b) => (b.onclick = () => { mine.list = Number(b.dataset.listPick); render(); }));
  el.querySelectorAll("[data-remove]").forEach((b) => (b.onclick = () => {
    const sym = b.dataset.remove, s = d.stocks.find((x) => x.symbol === sym), from = watching ? s.lists.map((w) => w.name).join(", ") : "your holdings";
    if (!confirm(`Remove ${sym} from ${from}?`)) return;
    act(async () => {
      if (!watching) return del(`/api/holdings/${encodeURIComponent(sym)}`);
      for (const w of s.lists) await del(`/api/watchlists/${w.id}/symbols/${encodeURIComponent(sym)}`);
    });
  }));
  if (!watching) return;
  $("#wAdd").onclick = () => { const name = $("#wName").value.trim(); if (!name) return toast("Type a name for the new watchlist"); act(() => post("/api/watchlists", { name })); };
  const wd = $("#wDel"); if (wd) wd.onclick = () => { const w = d.lists.find((x) => x.id === mine.list); if (confirm(`Delete the watchlist “${w.name}” and its ${w.count} stocks?`)) act(() => del(`/api/watchlists/${w.id}`)); };
};

views.opportunities = async (el) => {
  const feed = await api("/api/feed?relevance=market&priority=P3&limit=150");
  el.innerHTML = `<h1>All-Market Opportunities</h1><p class="sub">High or Critical news on companies outside your holdings and watchlists. These are developments to study, not buy or sell signals.</p>
    <section class="panel"><div class="panel-body">${feed.map(storyRow).join("") || `<div class="empty">Nothing significant outside your lists yet.</div>`}</div></section>`;
  bindRows(el);
};

views.screeners = screenersView;                                        // in screeners.js
views.reports = reportsView;                                            // in reports.js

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
  el.innerHTML = `<h1 class="mono">${esc(c.symbol)} <span class="muted" style="font-family:var(--sans);font-weight:400">${esc(c.name || c.info?.name || "")}</span></h1>
    <p class="sub">${esc(c.info?.industry || "Industry not known yet")} ${c.in_holdings ? " · <b style='color:var(--p1)'>in your holdings</b>" : ""}${c.in_watchlists.length ? " · on " + c.in_watchlists.map(esc).join(", ") : ""}</p>
    <div class="grid"><section class="panel"><div class="panel-head">News history<span class="meta">${c.stories.length} stories</span></div><div class="panel-body">${c.stories.map(storyRow).join("") || `<div class="empty">No stored news for ${esc(c.symbol)}.</div>`}</div></section>
    <section class="panel"><div class="panel-head">What brokers say</div>${(c.broker_calls || []).map(callMini).join("") || `<div class="empty">No broker report on ${esc(c.symbol)} yet.</div>`}
      <div class="panel-head" style="border-top:1px solid var(--line)">Research memory</div>${c.notes.map((n) => `<div class="mini"><div class="n mono">${fmtDate(n.noted_at)} · ${esc(n.kind)}</div><div>${esc(n.text)}</div></div>`).join("") || `<div class="empty">No research notes yet. Notes are added when a P1–P3 story is analysed.</div>`}
      <div class="form" style="border-top:1px solid var(--line);border-bottom:0"><button class="btn ghost" data-add data-symbol="${esc(c.symbol)}">${c.in_holdings ? "Edit holding or add to a watchlist" : "+ Add to holdings or a watchlist"}</button><span class="line">${ssStock(c.symbol)}</span><span class="muted small">on StockScans</span></div></section></div>`;
  bindRows(el); bindReports(el);
  bindAdd(el);
};

views.market = async (el) => {
  const xs = await api("/api/indices");
  el.innerHTML = `<h1>Market Overview</h1><p class="sub">Main indices and India VIX. Sector performance is not built yet.</p>
    <section class="panel"><div class="panel-head">Indices and India VIX<span class="meta">change since the previous close</span></div>${indexRows(xs) || noIndices}</section>`;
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
    <section class="panel"><div class="panel-head">News sources${st.is_mock ? '<span class="meta">Mock mode reads saved data. Live mode has its own switches and its own stocks</span>' : ""}</div>
      <table class="table"><tr><th>Type</th><th>Name</th><th>Note</th><th>On</th></tr>${rows}</table></section>
    <section class="panel"><div class="panel-head">Telegram account (read-only reader)</div>
      <div class="kv"><div class="k">Status</div><div>${esc(st.telegram_account || "")}</div>
      <div class="k">Allowlisted channels</div><div>${src.telegram_account_allowlist.length ? src.telegram_account_allowlist.map((c) => `<span class="tag">${esc(c.username)}${c.pinned ? "" : " (not pinned)"}</span>`).join(" ") : "none"}</div>
      <div class="k">How to change</div><div class="muted">Channels can only be added with the login tool in a terminal, after you approve the security review. This page can't add channels or touch your account.</div></div></section>
    <section class="panel"><div class="panel-head">Zerodha Kite (read-only)</div>
      <div class="kv"><div class="k">Status</div><div>${esc({ on: "Connected", off: "Not set up", login: "Log in needed", problem: "Problem" }[st.kite?.state] || "")}${st.kite?.is_mock ? ` <span class="mocktag">MOCK</span>` : ""}${st.kite?.detail ? ` · ${esc(st.kite.detail)}` : ""}</div>
      <div class="k">Can read</div><div>Prices, price history and your holdings</div>
      <div class="k">Blocked in the app</div><div>Orders, GTTs, alerts, funds and everything else</div>
      <div class="k">Login</div><div class="muted">Once a day, in a terminal window: <span class="mono">python -m mit.kite.connect login</span>. This page can't log in or see your key.</div></div></section>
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
      ${it.body ? `<div class="muted" style="margin-top:3px;white-space:pre-wrap">${esc(it.body.slice(0, 600))}</div>` : ""}
      ${(it.pictures || []).map((p) => `<a href="/api/pictures/${Number(p)}" target="_blank" rel="noopener noreferrer"><img class="post-pic" loading="lazy" src="/api/pictures/${Number(p)}" alt="Picture from this post"></a>`).join("")}</div>`).join("")}</div>
  </div>`;
  $("#drawer").hidden = false;
  const b = $("#reAnalyse"); if (b) b.onclick = async () => { await post(`/api/story/${id}/analyse`); toast("Queued for analysis"); };
}
$("#drawerClose").onclick = () => ($("#drawer").hidden = true);
document.addEventListener("keydown", (e) => { if (e.key === "Escape") $("#drawer").hidden = true; });

// ------------------------------------------------------------------ add a stock (holding or watchlist)
const add = { symbol: "", dest: "holding", list: "", timer: 0, seq: 0, holdings: [] };
function bindAdd(root) { root.querySelectorAll("[data-add]").forEach((b) => b.addEventListener("click", (e) => { e.stopPropagation(); openAdd(b.dataset); })); }

async function openAdd({ dest, symbol, list } = {}) {
  let lists;
  try { [add.holdings, lists] = await Promise.all([api("/api/holdings"), api("/api/watchlists")]); }
  catch (e) { return toast(e.message); }
  add.list = list || "";
  $("#addList").innerHTML = lists.map((w) => `<option value="${w.id}">${esc(w.name)}</option>`).join("") + `<option value="new">New watchlist…</option>`;
  if (add.list) $("#addList").value = add.list;
  $("#addNewList").value = lists.length ? "" : "My watchlist";
  setDest(dest || "holding");
  $("#addDlg").showModal();
  if (symbol) pickStock(symbol, (await api("/api/symbols?q=" + encodeURIComponent(symbol)).catch(() => [])).find((s) => s.symbol === symbol)?.name || "");
  else searchAgain();
}
function searchAgain() {
  add.symbol = ""; add.seq++;
  $("#addForm").hidden = true; $("#addResults").innerHTML = "";
  const s = $("#addSearch"); s.value = ""; s.hidden = false; s.focus();
}
function setDest(dest) {
  add.dest = dest;
  document.querySelectorAll("#addForm [data-dest]").forEach((b) => { const on = b.dataset.dest === dest; b.classList.toggle("on", on); b.setAttribute("aria-pressed", on); });
  $("#destHolding").hidden = dest !== "holding"; $("#destWatchlist").hidden = dest === "holding";
  $("#newListRow").hidden = $("#addList").value !== "new";
  const owned = add.holdings.some((h) => h.symbol === add.symbol);
  $("#addSave").textContent = dest === "watchlist" ? "Add to watchlist" : owned ? "Update holding" : "Add to holdings";
  $("#addErr").textContent = "";
}
function pickStock(symbol, name) {
  add.symbol = symbol; add.seq++;
  $("#addSym").textContent = symbol; $("#addName").textContent = name;
  const h = add.holdings.find((x) => x.symbol === symbol) || {};      // keep what is already saved for this holding
  const fill = (b) => { $("#addQty").value = b.quantity ?? ""; $("#addAvg").value = b.avg_price ?? ""; };
  const one = h.quantity == null && h.brokers?.length === 1 ? h.brokers[0] : null;      // opens on the only broker there is
  $("#addBroker").value = one?.broker ?? ""; fill(one || h); $("#addNote").value = h.notes ?? "";
  $("#addBroker").onchange = (e) => { const b = (h.brokers || []).find((x) => x.broker.toLowerCase() === e.target.value.trim().toLowerCase()); if (b) fill(b); };
  $("#brokerHint").textContent = h.kite_qty != null ? "Zerodha's shares of this stock are already counted. To add shares from elsewhere, name the broker." : "";
  $("#addSearch").hidden = true; $("#addResults").innerHTML = ""; $("#addForm").hidden = false;
  setDest(add.dest); $("#addSave").focus();
}
$("#addSearch").addEventListener("input", () => {
  clearTimeout(add.timer);
  add.timer = setTimeout(async () => {
    const q = $("#addSearch").value.trim(), seq = ++add.seq, box = $("#addResults");
    if (!q) { box.innerHTML = ""; return; }
    let found;
    try { found = await api("/api/symbols?q=" + encodeURIComponent(q)); } catch (e) { found = null; }
    if (seq !== add.seq) return;                                        // a newer search or a pick came first
    if (!found) { box.innerHTML = `<div class="empty">Search failed. Is the terminal still running?</div>`; return; }
    const typed = q.toUpperCase(), asIs = /^[A-Z0-9&-]{1,20}$/.test(typed) && !found.some((s) => s.symbol === typed);
    box.innerHTML = found.map((s) => `<button type="button" data-sym="${esc(s.symbol)}" data-name="${esc(s.name)}"><b class="mono">${esc(s.symbol)}</b><span>${esc(s.name)}</span></button>`).join("")
      + (found.length ? "" : `<div class="empty">No company found for “${esc(q)}”.</div>`)
      + (asIs && !found.length ? `<button type="button" data-sym="${esc(typed)}" data-name="not in the NSE list"><b class="mono">${esc(typed)}</b><span>Use this symbol anyway, for example a stock only on BSE</span></button>` : "");
    box.querySelectorAll("[data-sym]").forEach((b) => (b.onclick = () => pickStock(b.dataset.sym, b.dataset.name)));
  }, 150);
});
$("#addSearch").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); $("#addResults [data-sym]")?.click(); } });
document.querySelectorAll("#addForm [data-dest]").forEach((b) => (b.onclick = () => setDest(b.dataset.dest)));
$("#addList").onchange = () => setDest("watchlist");
$("#addChange").onclick = searchAgain;
$("#addClose").onclick = () => $("#addDlg").close();
$("#addStockBtn").onclick = () => openAdd();
$("#addForm").onsubmit = async (e) => {
  e.preventDefault();
  const num = (v) => (v === "" ? null : Number(v));
  $("#addSave").disabled = true;
  try {
    if (add.dest === "holding") {
      const broker = $("#addBroker").value.trim();
      if (broker && !state.status?.can_import) throw new Error("Restart the terminal first: it was started before brokers were added");
      await post("/api/holdings", { symbol: add.symbol, broker, quantity: num($("#addQty").value), avg_price: num($("#addAvg").value), notes: $("#addNote").value });
    } else {
      let id = $("#addList").value;
      if (id === "new") {
        const name = $("#addNewList").value.trim();
        if (!name) throw new Error("Give the new watchlist a name");
        await post("/api/watchlists", { name });
        id = (await api("/api/watchlists")).find((w) => w.name === name).id;
      }
      await post(`/api/watchlists/${id}/symbols`, { symbol: add.symbol });
    }
    toast(`${add.symbol} saved to your ${add.dest === "holding" ? "holdings" : "watchlist"}`);
    $("#addDlg").close(); render();
  } catch (err) { $("#addErr").textContent = err.message; }
  finally { $("#addSave").disabled = false; }
};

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
  const old = { "#holdings": "#stocks/holdings", "#watchlist": "#stocks/watchlist", "#stocks": "#stocks/holdings" }[location.hash];
  if (old) history.replaceState(null, "", old);                          // links from before the two pages were merged
  const [name, arg] = (location.hash.slice(1) || "today").split("/");
  state.view = views[name] ? name : "today";
  document.querySelectorAll("#nav a").forEach((a) => a.classList.toggle("active", a.dataset.view === state.view));
  if (state.shown !== state.view) $("#nav a.active")?.scrollIntoView({ block: "nearest", inline: "center" });
  state.shown = state.view;
  const el = $("#view");
  const scroll = el.scrollTop;
  try { await views[state.view](el, arg ? decodeURIComponent(arg) : ""); el.scrollTop = scroll; }
  catch (e) { el.innerHTML = `<div class="empty">${e.message === "Not Found" ? "This page is newer than the terminal that is running. Close the terminal's window or press Ctrl+C in it, start it again, then reload this page." : "Couldn't load this view: " + esc(e.message)}</div>`; }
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
