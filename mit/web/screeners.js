"use strict";
// Screeners page: links only. Nothing is requested from StockScans by this app; the
// browser opens their site when the owner clicks. Showing their results here needs
// their written permission. Names are theirs, descriptions are ours. Checked 1 Jan 2027.
// Loaded before app.js, which supplies esc and api by the time the page is drawn.
const SS = "https://www.stockscans.in";
const SCREENERS = [
  { id: "growth", title: "Growing companies", items: [
    ["Techno Funda", "scans/popular/techno+funda", "Strong earnings growth at a reasonable valuation, with the chart agreeing"],
    ["High Growth Early Phases", "scans/popular/High+Growth+Early+Phases", "Sales and earnings speeding up while the price trend is still young"],
    ["Super Growth Scan", "scans/popular/super+growth+scan", "Fast sales and EPS growth, good return on capital, strong price trend"],
    ["Explosive Growth", "scans/popular/explosive+growth", "Very fast sales and earnings growth, trading near the yearly high"],
    ["Buoyant Growth", "scans/popular/buoyant+growth", "Rising profit and revenue with higher volume, near the yearly high"],
    ["Strong Quarterly Growth", "scans/popular/quarterly+growth+picks", "Strong latest quarter at a healthy valuation"],
  ] },
  { id: "quality", title: "Improving business", items: [
    ["Margin Mavericks", "scans/popular/margin+mavericks", "Wider margins, less debt, better return on capital"],
    ["Margin Expansion", "scans/popular/margin+expansion", "Margins improving in this results season"],
    ["Driving Deleverage", "scans/popular/driving+deleverage", "Paying down debt while profit grows, at a reasonable valuation"],
    ["Heavy Capex Businesses", "scans/popular/heavy+capex+businesses", "Building a lot of new capacity while still growing"],
  ] },
  { id: "owners", title: "Who is buying and selling", items: [
    ["Smart Money Moves", "scans/popular/smart+money+moves", "Indian and foreign institutions raising their stake, near the yearly high"],
    ["Institutional Influx", "scans/popular/institutional+influx", "Recent favourites of institutional investors"],
    ["Bulk Block Deals", "scans/popular/bulk+block+deals", "Large deals worth more than 0.5% of the company"],
    ["Insider Trading Buying", "scans/popular/insider+trading+buying", "Insiders bought more than they sold"],
    ["Insider Trading Selling", "scans/popular/insider+trading+selling", "Insiders sold more than they bought"],
  ] },
  { id: "results", title: "Results", items: [
    ["Result Calendar", "scans/popular/result+calendar", "Companies with results due in the next two weeks"],
    ["Post Earnings Announcement Drift", "scans/popular/post+earnings+announcement+drift", "Stocks that gapped up after their results"],
  ] },
  { id: "warnings", title: "Warning signs", items: [
    ["Stage 4 Breakdown", "technical-scans/pre-built/stage-4-breakdown", "Broke three months of support, below a falling 150-day average"],
    ["Failed Breakout", "technical-scans/pre-built/failed-breakout", "Broke above resistance, then fell back under it"],
    ["Double Top Breakdown", "technical-scans/pre-built/double-top", "Two matching highs, then a fall through the low between them"],
    ["Head and Shoulders", "technical-scans/pre-built/head-and-shoulders", "A topping pattern that has closed below its neckline"],
    ["Descending Triangle", "technical-scans/pre-built/descending-triangle", "Lower and lower highs pressing on a flat support"],
    ["Bear Flag", "technical-scans/pre-built/bear-flag", "A sharp fall followed by only a weak recovery"],
  ] },
  { id: "breakouts", title: "Breakouts and volume", items: [
    ["Short Term Breakout", "scans/popular/short+term+breakout", "Leaving a short sideways range"],
    ["Long Term Breakout", "scans/popular/long+term+breakout", "Leaving a long sideways range"],
    ["Breakout Horizon", "scans/popular/breakout+horizon", "Breaking above highs that stood for years"],
    ["Fresh 52-Week Highs", "scans/popular/fresh-52-week-high", "New yearly high in the last five sessions, and still close to it"],
    ["Gap Up 4%", "scans/popular/fresh-gap-open", "Opened at least 4% above the previous close"],
    ["4% Smart Money Entering", "scans/popular/smart+money+entering", "Up 4% or more in one session with decent volume"],
    ["Movers & Shakers", "scans/popular/Movers+Shakers", "The day's big price movers"],
    ["Early Volume Signs", "scans/popular/early+volume+signs", "Volume picking up while beating the index"],
    ["Volume Rocketing", "scans/popular/volume+rocketing", "A recent surge in volume, with returns ahead of the index"],
    ["Highest Ever Weekly Volume", "scans/popular/highest-ever-weekly-volume", "This week's volume is a record"],
    ["Highest Ever Monthly Volume", "scans/popular/highest-ever-monthly-volume", "This month's volume is a record"],
  ] },
  { id: "trend", title: "Trend and strength", items: [
    ["Early Stage 2", "scans/popular/Early+Stage2", "At the start of a new uptrend"],
    ["Early Growth & Relative Strength", "scans/popular/early+growth+relative+strength", "Growth picking up in a stock that is beating the market"],
    ["Weekly Trend Twist", "scans/popular/weekly+trend+twist", "The weekly trend has turned up"],
    ["Monthly Trend Twist", "scans/popular/monthly+trend+twist", "The monthly trend has turned up"],
    ["Cyclone", "scans/popular/cyclone", "Strong momentum on RSI, ADX and VStop"],
    ["Turbo Surge", "scans/popular/turbo+surge", "20%+ sales and profit growth with strong momentum"],
    ["Alpha Leaders", "scans/popular/alpha+leaders", "Beating the index, with the chart in support"],
    ["The Consolidators", "scans/popular/the+consolidators", "Flat or slightly down over six months"],
    ["Bombed Out IPO", "scans/popular/bombed+out+ipo", "Recent listings far below their yearly high"],
    ["Index Outperformance 3 Months", "scans/popular/index+outperformance+3+months", "Ahead of the Nifty 500 by 20% in three months"],
    ["Index Outperformance 1 Year", "scans/popular/index+outperformance+1+year", "Ahead of the Nifty 500 by 60% in a year"],
    ["Industry Outperformance 3 Months", "scans/popular/industry+outperformance+3+months", "Ahead of its industry by 20% in three months"],
    ["Industry Outperformance 1 Year", "scans/popular/industry+outperformance+1+year", "Ahead of its industry by 60% in a year"],
  ] },
  { id: "patterns", title: "Chart patterns", items: [
    ["Cup and Handle", "technical-scans/pre-built/cup-and-handle", "A rounded base with a small pullback near the top"],
    ["Volatility Contraction (VCP)", "technical-scans/pre-built/vcp", "Pullbacks getting smaller after a rise"],
    ["Flat Base", "technical-scans/pre-built/flat-base", "Weeks of shallow sideways trading after a rise"],
    ["Bull Flag", "technical-scans/pre-built/bull-flag", "A sharp rise followed by a small pause"],
    ["Ascending Triangle", "technical-scans/pre-built/ascending-triangle", "Higher and higher lows pressing on a flat ceiling"],
    ["Double Bottom Breakout", "technical-scans/pre-built/double-bottom", "Two matching lows, then a rise above the high between them"],
    ["Golden Crossover", "technical-scans/pre-built/golden-crossover", "The 50-day average has just crossed above the 200-day"],
    ["Pullback to 50 DMA", "technical-scans/pre-built/pullback-to-50-dma", "An uptrend dipping to its rising 50-day average"],
  ] },
];
const scr = { group: "", q: "" };
const ssLink = (path, label, cls = "") => `<a class="${cls}" href="${esc(`${SS}/${path}`)}" target="_blank" rel="noopener noreferrer">${label} ↗</a>`;
const ssStock = (symbol) => `${ssLink(`company/NSE:${encodeURIComponent(symbol)}`, "Fundamentals")} ${ssLink(`charts/NSE:${encodeURIComponent(symbol)}`, "Chart")}`;

async function screenersView(el) {
  const [holds, lists] = await Promise.all([api("/api/holdings"), api("/api/watchlists")]);
  const held = holds.map((h) => h.symbol), watched = [...new Set(lists.flatMap((w) => w.symbols))].filter((s) => !held.includes(s));
  const stocks = [...held.map((s) => [s, "Holding"]), ...watched.map((s) => [s, "Watchlist"])];
  el.innerHTML = `<h1>Screeners</h1><p class="sub">StockScans' ready-made screeners, sorted by what you're looking for. They open on StockScans in a new tab, where you may need to sign in. A match is a starting point for research, not a signal to buy or sell.</p>
    <div class="stack">
      <section class="panel"><div class="filters"><button class="chip" data-group="">All</button>${SCREENERS.map((g) => `<button class="chip" data-group="${g.id}">${esc(g.title)}</button>`).join("")}
        <input class="inp" id="scrQ" placeholder="Find a screener, e.g. debt" aria-label="Find a screener" value="${esc(scr.q)}"></div><div id="scrList"></div></section>
      <section class="panel"><div class="panel-head">Your stocks on StockScans<span class="meta">opening one tells StockScans which stock you looked at</span></div>
        ${stocks.map(([s, kind]) => `<div class="mini line"><a class="sym" href="#company/${encodeURIComponent(s)}">${esc(s)}</a><span class="tag">${kind}</span><span class="end line">${ssStock(s)}</span></div>`).join("") || `<div class="empty">Add stocks you own or watch to get their links here.</div>`}</section>
    </div>`;
  const draw = () => {
    const q = scr.q.trim().toLowerCase();
    el.querySelectorAll("[data-group]").forEach((b) => { const on = b.dataset.group === scr.group; b.classList.toggle("on", on); b.setAttribute("aria-pressed", on); });
    $("#scrList").innerHTML = SCREENERS.filter((g) => !scr.group || g.id === scr.group).map((g) => {
      const hits = g.items.filter(([name, , text]) => `${name} ${text} ${g.title}`.toLowerCase().includes(q));
      return hits.length ? `<div class="scr-group"><h2>${esc(g.title)}</h2><div class="scr-grid">${hits.map(([name, path, text]) => `<div class="scr">${ssLink(path, esc(name))}<div class="muted small">${esc(text)}</div></div>`).join("")}</div></div>` : "";
    }).join("") || `<div class="empty">No screener matches that.</div>`;
  };
  el.querySelectorAll("[data-group]").forEach((b) => (b.onclick = () => { scr.group = b.dataset.group; draw(); }));
  $("#scrQ").oninput = (e) => { scr.q = e.target.value; draw(); };
  draw();
}
