"use strict";
// Research Reports page. Loaded before app.js, which supplies esc, api, post and the drawer.
const rep = { show: "", q: "" };
const DIRECTION = { up: ["▲ Upside", "s-pos"], down: ["▼ Downside", "s-neg"], neutral: ["● Neutral", "s-neu"], "": ["Not stated", "s-neu"] };
const rupees = (v) => (v == null ? `<span class="muted">Not stated</span>` : "₹" + Number(v).toLocaleString("en-IN", { maximumFractionDigits: 2 }));
const upside = (c) => (c.upside == null ? `<span class="muted">Not stated</span>` : `<span class="${c.upside > 0 ? "c-pos" : c.upside < 0 ? "c-neg" : ""}">${c.upside > 0 ? "▲ +" : c.upside < 0 ? "▼ " : ""}${c.upside}%</span>`);
const rating = (c) => `<span class="sent ${DIRECTION[c.direction][1]}">${esc(c.rating || DIRECTION[c.direction][0])}</span>`;
const pdfLink = (id, text) => `<a href="/api/reports/${id}/file" target="_blank" rel="noopener noreferrer">${text}</a>`;
function summaryState(c) {
  if (c.short) return esc(c.short);
  if (c.model === "table") return `<span class="muted">From the broker's ratings table, which gives no reasons.</span>`;
  const ai = state.status?.ai || {};
  return `<span class="muted">${c.model ? "No reliable summary could be written. Open it for details." : ai.available ? "Summary is being written…" : "Waiting for the local AI, which is off."}</span>`;
}

// The day printed in the report. Only the month is known for some; without either, say when it arrived.
function reportDay(r) {
  const d = r.report_date || "", [y, m, day] = d.split("-").map(Number);
  if (!d) return `${fmtDate(r.received_at).split(",")[0]} (received)`;
  const month = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"][m - 1];
  return day ? `${String(day).padStart(2, "0")} ${month} ${y}` : `${month} ${y}`;
}
function morningPanel(notes) {
  if (!notes?.length) return "";
  return `<section class="panel morning"><div class="panel-head">Morning presentations<span class="meta">brokers' views, from the first 3 pages</span></div><div class="notes">${notes.map((n) => `<article class="note-card" data-report="${n.id}" tabindex="0">
    <div class="line"><b>${esc(n.broker || n.title)}</b>${n.broker ? `<span class="muted small">${esc(n.title)}</span>` : ""}<span class="muted small end">${esc(reportDay(n))}</span></div>
    <ul>${(n.points.length ? n.points : [n.short]).map((p) => `<li>${esc(p)}</li>`).join("")}</ul>
    <div class="line">${n.stocks.map((s) => `<a class="tag sym ${s.mine ? "mine" : ""}" href="#company/${encodeURIComponent(s.symbol)}">${esc(s.symbol)}${s.mine ? " · yours" : ""}</a>`).join("")}<span class="end line">${n.by_ai ? `<span class="muted small">AI summary</span>` : ""}${pdfLink(n.id, "PDF ↗")}</span></div></article>`).join("")}</div></section>`;
}

const KIND = { stock: "One stock", sector: "Sector", morning: "Morning presentations", market: "Market and economy", list: "Several stocks", other: "Other" };
const pageCount = (n) => (n ? `${n} ${n === 1 ? "page" : "pages"}` : "");
const viewClass = (v) => (/positive|overweight|attractive|constructive/i.test(v) ? "s-pos" : /negative|underweight|cautious/i.test(v) ? "s-neg" : "s-neu");
const mineTag = (x) => (x.held ? ` <span class="tag">Holding</span>` : x.watched ? ` <span class="tag">Watchlist</span>` : "");
const callMini = (c) => `<div class="mini" data-call="${c.id}" tabindex="0" style="cursor:pointer"><div class="line">${rating(c)}<span>${esc(c.broker) || "Broker not stated"}</span><span class="end">${c.target == null ? "" : "Target " + rupees(c.target)} ${c.upside == null ? "" : upside(c)}</span></div><div class="n">${c.short ? esc(c.short) : esc(c.title)} · ${esc(reportDay(c))}</div></div>`;
function stockLine(s) {
  const c = s.call, about = c ? `${rating(c)} <span class="muted">${c.target == null ? "" : "Target " + rupees(c.target)}</span> ${c.upside == null ? "" : upside(c)}` : "";
  const why = s.why || (c ? c.short : `Named ${s.mentions} ${s.mentions === 1 ? "time" : "times"} in the report`);
  return `<div class="mini" ${c ? `data-call="${c.id}"` : s.report_id ? `data-report="${s.report_id}"` : ""} ${c || s.report_id ? 'tabindex="0" style="cursor:pointer"' : ""}><div class="line"><b class="mono">${esc(s.symbol)}</b>${mineTag(s)}<span class="muted small">${esc(s.company)}</span><span class="end line">${about}</span></div><div class="n">${esc(why)}</div></div>`;
}
function bindReports(el) {
  const on = (attr, fn) => el.querySelectorAll(`[data-${attr}]`).forEach((r) => { const go = () => fn(r.dataset[attr]); r.onclick = (e) => { if (!e.target.closest("a")) go(); }; r.onkeydown = (e) => { if (e.key === "Enter") go(); }; });
  on("call", openCall); on("report", openReport);
}

async function reportsView(el, arg) {
  const tab = ["sectors", "all"].includes(arg) ? arg : "stocks";
  const d = await api("/api/reports"), waiting = d.files.waiting || 0;
  const tabs = [["stocks", `Stock Calls (${d.calls.length})`], ["sectors", `Sectors (${d.sectors.length})`], ["all", `All Reports (${d.reports.length})`]];
  el.innerHTML = `<h1>Research Reports</h1><p class="sub">What brokers say in the PDFs from your channels. These are their opinions, not verified facts or advice.</p>
    <div class="subtabs" role="tablist">${tabs.map(([k, t]) => `<a role="tab" href="#reports/${k}" aria-selected="${k === tab}" class="${k === tab ? "on" : ""}">${t}</a>`).join("")}</div>
    ${waiting ? `<div class="note">${waiting} ${waiting === 1 ? "file is" : "files are"} waiting to be downloaded and read.</div>` : ""}<div class="stack" id="repBody"></div>`;
  const body = $("#repBody");
  body.innerHTML = { stocks: callsTab, sectors: sectorsTab, all: allTab }[tab](d);
  body.querySelectorAll("[data-show]").forEach((b) => (b.onclick = () => { rep.show = b.dataset.show; render(); }));
  const q = $("#repQ"); if (q) q.onchange = (e) => { rep.q = e.target.value; e.target.blur(); render(); };
  bindReports(body);
}

function callsTab(d) {
  const keep = { "": () => true, up: (c) => c.direction === "up", down: (c) => c.direction === "down", mine: (c) => c.held || c.watched, why: (c) => c.model !== "table" }[rep.show];
  const rows = d.calls.filter(keep).filter((c) => `${c.symbol} ${c.company} ${c.broker} ${c.title} ${c.rating}`.toLowerCase().includes(rep.q.trim().toLowerCase()));
  return `<section class="panel"><div class="filters">${[["", "All"], ["why", "With reasons"], ["up", "Upside"], ["down", "Downside"], ["mine", "My stocks"]].map(([k, t]) => `<button class="chip ${rep.show === k ? "on" : ""}" data-show="${k}" aria-pressed="${rep.show === k}">${t}</button>`).join("")}
      <input class="inp" id="repQ" placeholder="Stock or broker" aria-label="Filter by stock or broker" value="${esc(rep.q)}"><span class="muted end">${rows.length} of ${d.calls.length}</span></div>
    ${rows.length ? `<div class="scroll"><table class="table calls"><thead><tr><th>Stock</th><th>Rating</th><th>By</th><th class="num">Price in report</th><th class="num">Target</th><th class="num">Upside</th><th>Summary</th><th>Report date</th></tr></thead><tbody>
      ${rows.map((c) => `<tr data-call="${c.id}" tabindex="0"><td><b class="mono">${esc(c.symbol)}</b>${mineTag(c)}<div class="muted small">${esc(c.company)}</div></td>
        <td>${rating(c)}</td><td>${esc(c.broker) || `<span class="muted">Not stated</span>`}</td><td class="num">${rupees(c.price)}</td><td class="num">${rupees(c.target)}</td><td class="num">${upside(c)}</td>
        <td class="two-line"><div>${summaryState(c)}</div></td><td class="muted small nowrap">${esc(reportDay(c))}</td></tr>`).join("")}</tbody></table></div><div class="note gap">Upside is measured from the price printed in the report, not today's price.</div>`
    : `<div class="empty">${d.calls.length ? "Nothing matches that." : "No stock recommendations yet. They appear here when a report arrives in your Telegram channels, or when you save a PDF in the data\\reports folder."}</div>`}</section>`;
}

function sectorsTab(d) {
  if (!d.sectors.length) return `<section class="panel"><div class="empty">No sector reports yet. When one arrives, its view and the stocks to watch appear here.</div></section>`;
  return `<div class="sectors">${d.sectors.map((g) => `<section class="panel"><div class="panel-head">${esc(g.name)}<span class="meta">${g.reports.length} ${g.reports.length === 1 ? "report" : "reports"}</span></div>
    ${g.reports.slice(0, 4).map((r) => `<div class="mini" data-report="${r.id}" tabindex="0" style="cursor:pointer"><div class="line"><b>${esc(r.title)}</b>${r.sector_view ? `<span class="sent ${viewClass(r.sector_view)}">${esc(r.sector_view)}</span>` : ""}<span class="muted small end">${esc(r.broker)} ${esc(reportDay(r))}</span></div>${r.kind === "stock" && r.calls ? "" : `<div class="n">${summaryState(r)}</div>`}</div>`).join("")}
    <div class="panel-head">Stocks to watch<span class="meta">rated or discussed in these reports</span></div>${g.stocks.map(stockLine).join("") || `<div class="empty">No stock stands out in these reports.</div>`}</section>`).join("")}</div>`;
}

function allTab(d) {
  const groups = Object.entries(KIND).map(([k, t]) => [t, d.reports.filter((r) => r.kind === k)]).filter(([, rs]) => rs.length);
  return (groups.map(([t, rs]) => `<section class="panel"><div class="panel-head">${t}<span class="meta">${rs.length}</span></div>${rs.map((r) => `<div class="mini" data-report="${r.id}" tabindex="0" style="cursor:pointer"><div class="line"><b>${esc(r.title)}</b>${r.sector ? `<span class="tag">${esc(r.sector)}</span>` : ""}${r.calls ? `<span class="tag">${r.calls} stock ${r.calls === 1 ? "call" : "calls"}</span>` : ""}<span class="muted small end">${esc([r.broker, pageCount(r.pages), reportDay(r)].filter(Boolean).join(" · "))}</span>${pdfLink(r.id, "PDF ↗")}</div>
      <div class="n">${r.note ? esc(r.note) : r.kind === "stock" && r.calls ? "" : summaryState(r)}</div></div>`).join("")}</section>`).join("") || `<section class="panel"><div class="empty">No reports yet.</div></section>`)
    + (d.problems.length ? `<section class="panel"><div class="panel-head">Files that could not be read</div>${d.problems.map((p) => `<div class="mini line"><span>${esc(p.name || p.kind)}</span><span class="muted">${esc(p.channel)} · ${esc(p.status === "too_large" ? "larger than the download limit" : p.error)}</span></div>`).join("")}</section>` : "");
}

const WRITING = "The local AI is writing this now. It usually takes about a minute.";
// Opening a report moves it to the front of the AI's queue, then the panel refreshes itself when the summary is ready.
let asked = "";
function wantSummary(kind, id) {
  if (!state.status?.ai?.available) return false;
  const key = `${kind}:${id}`, url = kind === "call" ? `/api/reports/calls/${id}` : `/api/reports/${id}`;
  if (asked === key) return true;
  asked = key;
  post(url + "/summarise").catch(() => {});
  const look = async () => {
    if (asked !== key) return;
    if ($("#drawer").hidden || !$("#drawerBody").querySelector(`[data-open="${key}"]`)) { asked = ""; return; }
    const r = await api(url).catch(() => null);
    if (r && r.model) { asked = ""; return kind === "call" ? openCall(id) : openReport(id); }
    setTimeout(look, 4000);
  };
  setTimeout(look, 4000);
  return true;
}
const bullets = (xs, none) => (xs?.length ? `<ul>${xs.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : `<p class="muted">${none}</p>`);
async function openReport(id) {
  let r;
  try { r = await api("/api/reports/" + id); } catch (e) { return toast(e.message); }
  const t = r.detail || {}, link = safeUrl(r.link), single = r.kind === "stock" && r.stocks.find((s) => s.call);
  if (single) return openCall(single.call.id);
  const writing = !r.note && !r.model && wantSummary("report", id);
  const none = r.note ? esc(r.note) : writing ? WRITING : r.model ? "Nothing reliable could be taken from the report." : "Not written yet.";
  $("#drawerTitle").textContent = `${KIND[r.kind] || "Report"} report`;
  $("#drawerBody").innerHTML = `<div class="rep" data-open="report:${r.id}"><h2>${esc(r.title)}</h2>
    <p class="line">${r.sector ? `<span class="tag">${esc(r.sector)}</span>` : ""}${r.kind === "sector" ? `<span class="sent ${viewClass(r.sector_view)}">Sector view: ${esc(r.sector_view || "Not stated")}</span>` : ""}<span class="muted">${esc([r.broker || "Broker not stated", "dated " + reportDay(r), pageCount(r.pages)].filter(Boolean).join(" · "))}</span></p>
    <div class="sec"><h3>In short</h3><p>${r.note ? esc(r.note) : summaryState(r)}</p></div>
    <div class="sec"><h3>Full summary</h3><p>${t.view ? esc(t.view) : `<span class="muted">${none}</span>`}</p></div>
    <div class="sec"><h3>Main points</h3>${bullets(t.reasons?.length ? t.reasons : t.points, none)}</div>
    <div class="sec"><h3>Risks</h3>${bullets(t.risks, r.model ? "The summary found no risks stated. Check the report itself." : none)}</div>
    <div class="sec"><h3>Stocks in this report</h3>${r.stocks.map(stockLine).join("") || `<p class="muted">No listed company was recognised.</p>`}</div>
    <div class="sec"><h3>Source</h3><p class="line">${pdfLink(r.id, "Open the original PDF ↗")}${link ? `<a href="${esc(link)}" target="_blank" rel="noopener noreferrer">Telegram post ↗</a>` : ""}</p></div>
    <div class="note">${r.model && r.model !== "failed" ? `Summary written on this computer by ${esc(r.model)} from the first pages; check important points in the PDF.` : "The lines above are the report's own sentences. The broker's opinion, not advice."}${t.checks?.length ? "<br>" + t.checks.map(esc).join("<br>") : ""}</div>
    ${r.model ? `<button class="btn ghost" id="sumAgain">Write the summary again</button>` : ""}</div>`;
  $("#drawer").hidden = false; $("#drawerBody").scrollTop = 0;
  bindReports($("#drawerBody"));
  const b = $("#sumAgain"); if (b) b.onclick = async () => { await post(`/api/reports/${id}/summarise`); toast("Queued. It will be rewritten when the AI is free."); };
}

async function openCall(id) {
  let c;
  try { c = await api("/api/reports/calls/" + id); } catch (e) { return toast(e.message); }
  const t = c.detail || {}, fact = (k, v) => `<div class="fact"><div class="k">${k}</div><div class="v">${v}</div></div>`;
  const table = c.model === "table";
  const writing = !c.model && wantSummary("call", id);
  const none = table ? "The report only lists this stock in a table, without reasons." : writing ? WRITING : c.model ? "Nothing reliable could be taken from the report." : "Not written yet.";
  const link = safeUrl(c.link);
  $("#drawerTitle").textContent = `Research report · ${c.symbol}`;
  $("#drawerBody").innerHTML = `<div class="rep" data-open="call:${c.id}"><h2>${esc(c.company)} <a class="tag sym" href="#company/${encodeURIComponent(c.symbol)}">${esc(c.symbol)}</a></h2>
    <div class="facts">${fact("Rating", rating(c))}${fact("Price in report", rupees(c.price))}${fact("Target", rupees(c.target))}${fact("Upside", upside(c))}</div>
    <div class="sec"><h3>Rated by</h3><p>${esc(c.broker) || "Not stated"}${` · report dated ${esc(reportDay(c))}`}</p></div>
    <div class="sec"><h3>In short</h3><p>${summaryState(c)}</p></div>
    <div class="sec"><h3>Full summary</h3><p>${t.view ? esc(t.view) : `<span class="muted">${none}</span>`}</p></div>
    <div class="sec"><h3>Main reasons</h3>${bullets(t.reasons, none)}</div>
    <div class="sec"><h3>Risks</h3>${bullets(t.risks, c.model && !table ? "The summary found no risks stated. Check the report itself." : none)}</div>
    <div class="sec"><h3>Source</h3><p>${esc(c.title)} · page ${c.page} of ${c.pages}</p><p class="line" style="margin-top:8px">${pdfLink(c.report_id, "Open the original PDF ↗")}${link ? `<a href="${esc(link)}" target="_blank" rel="noopener noreferrer">Telegram post ↗</a>` : ""}</p></div>
    <div class="note">One broker's opinion. ${c.upside_from === "calculated" ? "Upside is calculated from the price and target printed in the report." : c.upside_from === "printed" ? "Upside is the figure printed in the report." : ""} ${c.model && c.model !== "failed" && !table ? `Summary written on this computer by ${esc(c.model)}; check important points in the PDF.` : ""}${t.checks?.length ? "<br>" + t.checks.map(esc).join("<br>") : ""}</div>
    ${c.model && !table ? `<button class="btn ghost" id="sumAgain">Write the summary again</button>` : ""}</div>`;
  $("#drawer").hidden = false;
  const b = $("#sumAgain"); if (b) b.onclick = async () => { await post(`/api/reports/calls/${id}/summarise`); toast("Queued. It will be rewritten when the AI is free."); };
}
