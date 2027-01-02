"use strict";
// Many stocks at once: holdings of another broker (CSV or pasted cells) or a pasted watchlist. Nothing is saved before "Save".
// The file is read by the browser and sent only to the terminal on this computer.

const many = { kind: "holding", list: 0, text: "", read: null, columns: null };
const COLS = { symbol: "Symbol", name: "Company name", isin: "ISIN", quantity: "Quantity", avg: "Average price" };

function openMany(kind, list) {
  if (!state.status?.can_import) return toast("Restart the terminal first: it was started before this was added");
  Object.assign(many, { kind, list: Number(list) || 0, text: "", read: null, columns: null });
  const own = kind === "holding";
  $("#manyTitle").textContent = own ? "Add holdings from another broker" : "Paste a watchlist";
  $("#manyBody").innerHTML = `${own ? `<label class="lbl" for="manyBroker">Broker</label><input class="inp wide" id="manyBroker" list="brokerNames" maxlength="40" placeholder="e.g. Groww" autocomplete="off">
      <label class="lbl" for="manyFile">CSV file from the broker</label><input class="wide" id="manyFile" type="file" accept=".csv,.txt,.tsv,text/csv">
      <label class="lbl" for="manyText">Or paste the table, with its header row. Cells copied from Excel work too</label>`
    : `<label class="lbl" for="manyList">Watchlist</label><select class="wide" id="manyList"></select><div id="manyNewRow"><label class="lbl" for="manyNew">Name of the new watchlist</label><input class="inp wide" id="manyNew" maxlength="60" value="My watchlist"></div>
      <label class="lbl" for="manyText">Symbols or company names, separated by commas or new lines</label>`}
    <textarea class="inp wide" id="manyText" rows="6" placeholder="${own ? "Symbol, Quantity, Average price&#10;ABC, 10, 250.50" : "INFY, TCS, SBIN"}"></textarea>
    <div id="manyOut"></div><p class="err" id="manyErr" role="alert"></p>
    <div class="line"><button class="btn ghost" id="manyRead">Check the list</button><button class="btn" id="manySave" hidden>Save</button></div>`;
  if (!own) {
    api("/api/watchlists").then((ws) => {
      const sel = $("#manyList");
      sel.innerHTML = ws.map((w) => `<option value="${w.id}">${esc(w.name)}</option>`).join("") + `<option value="0">New watchlist…</option>`;
      sel.value = ws.some((w) => w.id === many.list) ? many.list : ws[0]?.id || 0;
      sel.onchange = () => ($("#manyNewRow").hidden = sel.value !== "0"); sel.onchange();
    }).catch((e) => ($("#manyErr").textContent = e.message));
  } else {
    $("#manyFile").onchange = async (e) => {
      const f = e.target.files[0];
      if (!f) return;
      if (f.size > 380000) return ($("#manyErr").textContent = "This file is too large for a holdings list.");
      if (/\.(xlsx?|pdf)$/i.test(f.name)) return ($("#manyErr").textContent = "Open it in Excel, then save it as CSV, or copy the cells and paste them below.");
      $("#manyText").value = await f.text(); many.columns = null; readMany();
    };
  }
  $("#manyText").oninput = () => { many.columns = null; $("#manySave").hidden = true; $("#manyOut").innerHTML = ""; };
  $("#manyRead").onclick = readMany;
  $("#manySave").onclick = saveMany;
  $("#manyDlg").showModal();
}

async function readMany() {
  $("#manyErr").textContent = ""; $("#manySave").hidden = true;
  try { many.read = await post("/api/import/preview", { kind: many.kind, text: $("#manyText").value, columns: many.columns }); }
  catch (e) { $("#manyOut").innerHTML = ""; $("#manyErr").textContent = e.message; return; }
  const r = many.read, own = many.kind === "holding";
  const pick = own && r.header.length ? `<div class="cols">${Object.entries(COLS).map(([k, t]) => `<label class="lbl">${t}<select data-col="${k}"><option value="-1">none</option>${r.header.map((h, i) => `<option value="${i}" ${r.columns[k] === i ? "selected" : ""}>${esc(h || "column " + (i + 1))}</option>`).join("")}</select></label>`).join("")}</div>` : "";
  const note = { matched: "", outside: "Not in NSE's list. Saved as a BSE stock; check the symbol", "": "Not recognised. Type the symbol, or leave it empty to skip", "no quantity": "No quantity, skipped" };
  $("#manyOut").innerHTML = `${pick}${r.problem ? `<div class="note warn">${esc(r.problem)}</div>` : ""}${r.rows.length ? `<div class="scroll many"><table class="table"><thead><tr><th>In your list</th><th>Stock</th>${own ? `<th class="num">Quantity</th><th class="num">Average</th>` : ""}<th></th></tr></thead><tbody>
    ${r.rows.map((x, i) => `<tr><td>${esc(x.said)}</td><td>${x.how === "no quantity" ? "–" : `<input class="inp mono sy" data-row="${i}" value="${esc(x.symbol)}" maxlength="20" aria-label="Symbol for ${esc(x.said)}">`}</td>${own ? `<td class="num">${x.quantity ?? "–"}</td><td class="num">${x.avg_price ?? "–"}</td>` : ""}<td class="muted small">${esc(note[x.how])}</td></tr>`).join("")}</tbody></table></div>
    ${own ? `<label class="check"><input type="checkbox" id="manyAll"> This is the complete list for this broker. Remove this broker's stocks that are not in it, or whose symbol is left empty above</label>` : ""}` : ""}`;
  $("#manySave").hidden = !r.rows.some((x) => x.how !== "no quantity");
  $("#manyOut").querySelectorAll("[data-col]").forEach((s) => (s.onchange = () => {
    many.columns = Object.fromEntries([...$("#manyOut").querySelectorAll("[data-col]")].map((c) => [c.dataset.col, Number(c.value)]).filter(([, v]) => v >= 0)); readMany();
  }));
}

async function saveMany() {
  const own = many.kind === "holding", btn = $("#manySave");
  const rows = [...$("#manyOut").querySelectorAll("[data-row]")].map((i) => ({ x: many.read.rows[i.dataset.row], symbol: i.value.trim().toUpperCase() }))
    .filter((r) => r.symbol).map(({ x, symbol }) => ({ symbol, name: x.name || "", quantity: own ? x.quantity : null, avg_price: own ? x.avg_price : null }));
  $("#manyErr").textContent = ""; btn.disabled = true;
  try {
    if (!rows.length) throw new Error("No stock has a symbol yet");
    let watchlist = 0;
    if (!own) {
      watchlist = Number($("#manyList").value);
      if (!watchlist) {
        const name = $("#manyNew").value.trim();
        if (!name) throw new Error("Give the new watchlist a name");
        await post("/api/watchlists", { name });
        watchlist = (await api("/api/watchlists")).find((w) => w.name === name).id;
      }
    }
    const d = await post("/api/import/save", { rows, watchlist, broker: own ? $("#manyBroker").value : "", replace: own && $("#manyAll").checked });
    toast(`${d.saved} ${d.saved === 1 ? "stock" : "stocks"} saved${d.removed ? `, ${d.removed} removed` : ""}`);
    $("#manyDlg").close(); render();
  } catch (e) { $("#manyErr").textContent = typeof e.message === "string" ? e.message : "Could not save this list"; }
  finally { btn.disabled = false; }
}

async function nameStock(symbol) {
  const name = prompt(`Full company name of ${symbol}, as news writes it. Its Telegram news is found by this name.`);
  if (!name?.trim()) return;
  try { await post(`/api/stocks/${encodeURIComponent(symbol)}/name`, { name: name.trim() }); toast("Saved. Recent news was checked for this name"); }
  catch (e) { toast(e.message === "Not Found" ? "Restart the terminal first" : "Use the company's full name, at least 3 letters"); }
  render();
}
document.querySelector("#manyClose").onclick = () => document.querySelector("#manyDlg").close();
