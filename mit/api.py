"""FastAPI backend for the dashboard. Listens on 127.0.0.1 only (see cli.py).

The API never exposes Telegram credentials, sessions or a way to act on Telegram.
Telegram account channels can only be added with the login tool in a terminal.
"""
from __future__ import annotations

import asyncio
import csv
import json
import re
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.datastructures import Headers, MutableHeaders
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import JSONResponse

from . import db as dbm
from . import catchup, pipeline, portfolio, today
from .ai import agents, assistant
from .kite import prices
from .kite.feed import isin_map
from .reports import store as reports

WEB = Path(__file__).resolve().parent / "web"
SYMBOL = re.compile(r"^[A-Z0-9&\-]{1,20}$")


FRESH = {"Cache-Control": "no-cache"}        # the browser asks for the newest page every time, so an update never mixes old and new files


class PageFiles(StaticFiles):
    def file_response(self, *a, **k):
        r = super().file_response(*a, **k)
        r.headers.update(FRESH)
        return r


LOCAL_HOSTS = ["127.0.0.1", "localhost"]


class SameSiteOnly:
    """Refuse API calls and changes that come from any web page other than this dashboard.

    Browsers label requests with Origin and Sec-Fetch-Site; a page can't fake them. Programs that
    aren't browsers send neither and are not covered (they already run as the owner's Windows user).
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        h = Headers(scope=scope)
        if scope["path"].startswith("/api") or scope["method"] not in ("GET", "HEAD"):
            origin, site = h.get("origin"), h.get("sec-fetch-site")
            if (origin is not None and origin != f"http://{h.get('host', '')}") or site not in (None, "same-origin", "none"):
                return await JSONResponse({"detail": "Requests from other sites are refused"}, 403)(scope, receive, send)

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                out = MutableHeaders(scope=message)
                out["X-Frame-Options"] = "DENY"              # no other page can frame the dashboard
                out["X-Content-Type-Options"] = "nosniff"
            await send(message)
        await self.app(scope, receive, send_with_headers)


class HoldingIn(BaseModel):
    symbol: str = Field(..., max_length=20)
    quantity: float | None = None
    avg_price: float | None = None
    notes: str = Field("", max_length=300)
    broker: str = Field("", max_length=40)


class WatchlistIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=60)


class SymbolIn(BaseModel):
    symbol: str = Field(..., max_length=20)


class AskIn(BaseModel):
    question: str = Field(..., min_length=2, max_length=500)


class NameIn(BaseModel):
    name: str = Field(..., min_length=3, max_length=120)


class ImportText(BaseModel):
    kind: str = Field(..., pattern="^(holding|watchlist)$")
    text: str = Field(..., max_length=400_000)
    columns: dict[str, int] | None = None


class ImportRow(BaseModel):
    symbol: str = Field(..., max_length=20)
    name: str = Field("", max_length=120)
    quantity: float | None = Field(None, gt=0, allow_inf_nan=False)
    avg_price: float | None = Field(None, gt=0, allow_inf_nan=False)


class ImportIn(BaseModel):
    rows: list[ImportRow] = Field(..., min_length=1, max_length=portfolio.MAX_ROWS)
    broker: str = Field("", max_length=40)
    watchlist: int = 0
    replace: bool = False


class CaughtUpIn(BaseModel):
    upto: int = Field(..., ge=0)


class SourceToggle(BaseModel):
    authorized: bool


def _sym(s: str) -> str:
    s = s.strip().upper()
    if not SYMBOL.match(s):
        raise HTTPException(400, "Use the NSE symbol, for example RELIANCE or INFY")
    return s


def _broker(s: str) -> str:
    s = re.sub(r"\s+", " ", s).strip()
    if not portfolio.BROKER.fullmatch(s):
        raise HTTPException(400, "Give the broker's name, for example Groww")
    if s.lower() in ("zerodha", "kite", "zerodha kite"):
        raise HTTPException(400, "Zerodha's shares come in by themselves from Kite. Leave the broker empty to type them by hand")
    return s


def create_app(term) -> FastAPI:
    app = FastAPI(title="Market Intelligence Terminal", docs_url=None, redoc_url=None)
    app.add_middleware(SameSiteOnly)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=LOCAL_HOSTS, www_redirect=False)     # stops DNS rebinding
    con = term.con

    def rows(sql, args=()):
        return [dict(r) for r in con.execute(sql, args).fetchall()]

    def bump_and_rescore():
        pipeline.rescore_all(con)
        term.version += 1

    STORY_SQL = """SELECT st.id AS story_id, st.symbol, st.first_seen, st.source_count, st.updated_at,
                          n.headline, n.body, n.link, n.source, n.published_at, n.is_mock, n.company, n.category,
                          sc.priority, sc.importance, sc.sentiment, sc.reliability, sc.relevance, sc.rule_score,
                          sc.reasons, (SELECT report FROM analyses a WHERE a.story_id=st.id ORDER BY a.id DESC LIMIT 1) AS report
                   FROM stories st JOIN news_items n ON n.id = st.first_item_id
                   LEFT JOIN scores sc ON sc.story_id = st.id"""

    def shape(r):
        r["reasons"] = json.loads(r.get("reasons") or "[]")
        rep = json.loads(r.pop("report") or "null")
        r["ai"] = {"model": rep["model"], "summary": rep["summary"], "sentiment": rep["sentiment"],
                   "confidence": rep["confidence"]} if rep else None
        r["body"] = (r.get("body") or "")[:400]
        r["symbols"] = pipeline.story_symbols(con, r["story_id"])
        return r

    @app.get("/")
    def index():
        return FileResponse(WEB / "index.html", headers=FRESH)

    app.mount("/static", PageFiles(directory=WEB), name="static")

    @app.get("/api/status")
    def status():
        health = rows("SELECT * FROM source_health ORDER BY source")
        counts = con.execute("""SELECT (SELECT COUNT(*) FROM news_items), (SELECT COUNT(*) FROM stories),
                                (SELECT COUNT(*) FROM alerts WHERE seen=0),
                                (SELECT COUNT(*) FROM alerts WHERE seen=0 AND priority IN ('P1','P2'))""").fetchone()
        return {"mode": term.mode, "is_mock": term.mode == "mock", "version": term.version,
                "sources_on": term.mode == "mock" or term.s.telegram_account_enabled
                              or bool(con.execute("SELECT 1 FROM sources WHERE authorized=1").fetchone()),
                "last_cycle": term.last_cycle, "cycle_error": term.cycle_error, "sources": health,
                "ai": term.provider.status() | {"busy": term.ai_busy, "queued": term._ai_q.qsize()},
                "telegram_account": "connected (approved)" if term.s.telegram_account_enabled else
                                    ("mock channels" if term.mode == "mock" else "not connected: waiting for your security review"),
                "kite": term.kite.status(), "can_import": True,
                "counts": {"items": counts[0], "stories": counts[1], "unseen_alerts": counts[2], "unseen_mine": counts[3]}}

    @app.get("/api/feed")
    def feed(priority: str = "", q: str = "", source: str = "", relevance: str = "", limit: int = 150):
        where, args = [], []
        if priority:
            ps = [p for p in priority.split(",") if p in ("P1", "P2", "P3", "P4")]
            where.append(f"sc.priority IN ({','.join('?' * len(ps))})"); args += ps
        if relevance:
            where.append("sc.relevance = ?"); args.append(relevance)
        if source:
            where.append("st.id IN (SELECT story_id FROM news_items WHERE source LIKE ?)"); args.append(source + "%")
        if q:
            where.append("st.id IN (SELECT story_id FROM news_items WHERE headline LIKE ? OR body LIKE ? OR symbol = ?)")
            args += [f"%{q}%", f"%{q}%", q.upper()]
        sql = STORY_SQL + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY n.published_at DESC LIMIT ?"
        return [shape(r) for r in rows(sql, args + [min(limit, 500)])]

    @app.get("/api/today")
    def today_page():
        return today.build(con, term.clock())

    @app.get("/api/catchup")
    def catch_up():
        return catchup.build(con, term.clock())

    @app.post("/api/catchup/done")
    def catch_up_done(c: CaughtUpIn):
        catchup.caught_up(con, c.upto, term.clock())
        term.version += 1
        return {"ok": True}

    @app.get("/api/indices")
    def index_levels():
        return prices.indices(con)

    @app.get("/api/story/{sid}")
    def story(sid: int):
        r = rows(STORY_SQL + " WHERE st.id=?", (sid,))
        if not r:
            raise HTTPException(404, "No such story")
        out = shape(r[0])
        out["items"] = rows("""SELECT n.uid, n.source, n.published_at, n.headline, n.body, n.link, n.is_mock, n.timestamp_ok,
                               n.timestamp_note, m.rule_score, m.event_type FROM news_items n
                               LEFT JOIN item_meta m ON m.item_id=n.id WHERE n.story_id=? ORDER BY n.published_at""", (sid,))
        for it in out["items"]:
            it["pictures"] = [r[0] for r in con.execute("""SELECT id FROM attachments WHERE kind='image' AND file<>''
                              AND 'telegram:' || channel || ':' || message_id = ?""", (it.pop("uid"),))]
        out["report"] = agents.latest_report(con, sid)
        return out

    @app.post("/api/story/{sid}/analyse")
    def analyse(sid: int):
        term.queue_ai(sid)
        return {"queued": True}

    @app.get("/api/alerts")
    def alerts(unseen: int = 0, limit: int = 200):
        sql = """SELECT a.id, a.story_id, a.priority, a.reason, a.created_at, a.seen, n.headline, n.source, n.link,
                        n.published_at, n.is_mock, sc.sentiment, sc.importance, sc.reliability, st.symbol
                 FROM alerts a JOIN stories st ON st.id=a.story_id JOIN news_items n ON n.id=st.first_item_id
                 LEFT JOIN scores sc ON sc.story_id=a.story_id"""
        sql += " WHERE a.seen=0" if unseen else ""
        return rows(sql + " ORDER BY a.priority, a.created_at DESC LIMIT ?", (min(limit, 1000),))

    @app.post("/api/alerts/{aid}/seen")
    def seen(aid: int):
        with dbm.lock:
            con.execute("UPDATE alerts SET seen=1 WHERE id=?", (aid,)); con.commit()
        term.version += 1
        return {"ok": True}

    @app.post("/api/alerts/seen-all")
    def seen_all():
        with dbm.lock:
            con.execute("UPDATE alerts SET seen=1"); con.commit()
        term.version += 1
        return {"ok": True}

    # ---------------------------------------------------------------- holdings
    @app.get("/api/holdings")
    def holdings():
        hs = rows("SELECT * FROM holdings ORDER BY symbol")
        for h in hs:
            h["brokers"] = rows("SELECT broker, quantity, avg_price FROM broker_holdings WHERE symbol=? ORDER BY broker", (h["symbol"],))
            h["stories"] = [shape(r) for r in rows(STORY_SQL + """ WHERE st.id IN (SELECT n2.story_id FROM item_companies ic
                            JOIN news_items n2 ON n2.id=ic.item_id WHERE ic.symbol=?) ORDER BY n.published_at DESC LIMIT 20""",
                                                   (h["symbol"],))]
        return hs

    @app.post("/api/holdings")
    def add_holding(h: HoldingIn):
        s = _sym(h.symbol)
        if h.broker.strip():
            broker = _broker(h.broker)
            if not h.quantity or h.quantity <= 0:
                raise HTTPException(400, f"Enter how many shares you hold at {broker}")
            portfolio.set_broker(con, s, broker, h.quantity, h.avg_price)
            if h.notes:
                with dbm.lock:
                    con.execute("UPDATE holdings SET notes=? WHERE symbol=?", (h.notes, s)); con.commit()
            dbm.audit(con, "holdings", "upsert", s)
            bump_and_rescore()
            return {"ok": True}
        with dbm.lock:
            con.execute("""INSERT INTO holdings(symbol, quantity, avg_price, notes) VALUES (?,?,?,?)
                           ON CONFLICT(symbol) DO UPDATE SET quantity=excluded.quantity, avg_price=excluded.avg_price,
                           notes=excluded.notes,
                           source=CASE WHEN excluded.quantity IS NULL AND excluded.avg_price IS NULL THEN source ELSE 'manual' END""", (s, h.quantity, h.avg_price, h.notes)); con.commit()
        dbm.audit(con, "holdings", "upsert", s)
        bump_and_rescore()
        return {"ok": True}

    @app.delete("/api/holdings/{symbol}")
    def del_holding(symbol: str):
        s = _sym(symbol)
        with dbm.lock:
            con.execute("DELETE FROM holdings WHERE symbol=?", (s,))
            con.execute("DELETE FROM broker_holdings WHERE symbol=?", (s,)); con.commit()
        dbm.audit(con, "holdings", "delete", s)
        bump_and_rescore()
        return {"ok": True}

    @app.delete("/api/holdings/{symbol}/brokers/{broker}")
    def del_broker(symbol: str, broker: str):
        s = _sym(symbol)
        portfolio.drop_broker(con, s, _broker(broker))
        dbm.audit(con, "holdings", "delete", s)
        bump_and_rescore()
        return {"ok": True}

    @app.post("/api/stocks/{symbol}/name")
    def name_stock(symbol: str, n: NameIn):
        """The company name of a stock outside NSE's list, so that its news can be found."""
        s = _sym(symbol)
        if s in term.symbols.directory and s not in term.symbols.outside:
            raise HTTPException(400, "NSE's list already has this company's name")
        term.name_stock(s, re.sub(r"\s+", " ", n.name).strip())
        return {"ok": True}

    # ---------------------------------------------------------------- many stocks at once
    @app.post("/api/import/preview")
    def import_preview(t: ImportText):
        """Reads pasted text or a CSV. Saves nothing."""
        match = portfolio.Matcher(term.symbols, isin_map(term.s.equity_csv), portfolio.extras(con))
        try:
            return portfolio.read_names(t.text, match) if t.kind == "watchlist" else portfolio.read_holdings(t.text, match, t.columns)
        except csv.Error:
            raise HTTPException(400, "This does not look like a table. Save the file as CSV, or copy the cells and paste them")

    @app.post("/api/import/save")
    def import_save(d: ImportIn):
        syms = [_sym(r.symbol) for r in d.rows]
        if len(set(syms)) != len(syms):
            raise HTTPException(400, "The same stock is in the list twice")
        removed = 0
        if d.watchlist:
            if not con.execute("SELECT 1 FROM watchlists WHERE id=?", (d.watchlist,)).fetchone():
                raise HTTPException(404, "No such watchlist")
            with dbm.lock:
                con.executemany("INSERT OR IGNORE INTO watchlist_members VALUES (?,?)", [(d.watchlist, s) for s in syms]); con.commit()
        else:
            broker = _broker(d.broker)
            if any(r.quantity is None for r in d.rows):
                raise HTTPException(400, "Every stock needs a quantity")
            removed = portfolio.save_broker(con, broker, [(s, r.quantity, r.avg_price) for s, r in zip(syms, d.rows)], d.replace)
        named = False
        for s, r in zip(syms, d.rows):
            if (s not in term.symbols.directory or s in term.symbols.outside) and not term.symbols.outside.get(s):
                name = re.sub(r"\s+", " ", r.name).strip()
                name = name if len(name) >= 3 else ""
                portfolio.note_extra(con, s, name=name)
                term.symbols.name_stock(s, name)
                named = named or bool(name)
        dbm.audit(con, "watchlist" if d.watchlist else "holdings", "many added", f"{len(syms)} stocks, {removed} removed")
        if named:
            pipeline.reclassify(con, term.symbols, force=True)
        pipeline.rescore_all(con, quiet=True)            # a list is not news: no alerts for older stories
        term.version += 1
        return {"saved": len(syms), "removed": removed}

    # ---------------------------------------------------------------- watchlists
    @app.get("/api/watchlists")
    def watchlists():
        ws = rows("SELECT * FROM watchlists ORDER BY name")
        for w in ws:
            w["symbols"] = [r["symbol"] for r in rows("SELECT symbol FROM watchlist_members WHERE watchlist_id=? ORDER BY symbol", (w["id"],))]
        return ws

    @app.post("/api/watchlists")
    def add_watchlist(w: WatchlistIn):
        with dbm.lock:
            try:
                con.execute("INSERT INTO watchlists(name) VALUES (?)", (w.name.strip(),)); con.commit()
            except Exception:
                raise HTTPException(400, "A watchlist with that name exists")
        term.version += 1
        return {"ok": True}

    @app.delete("/api/watchlists/{wid}")
    def del_watchlist(wid: int):
        with dbm.lock:
            con.execute("DELETE FROM watchlist_members WHERE watchlist_id=?", (wid,))
            con.execute("DELETE FROM watchlists WHERE id=?", (wid,)); con.commit()
        bump_and_rescore()
        return {"ok": True}

    @app.post("/api/watchlists/{wid}/symbols")
    def add_member(wid: int, m: SymbolIn):
        s = _sym(m.symbol)
        if not con.execute("SELECT 1 FROM watchlists WHERE id=?", (wid,)).fetchone():
            raise HTTPException(404, "No such watchlist")
        with dbm.lock:
            con.execute("INSERT OR IGNORE INTO watchlist_members VALUES (?,?)", (wid, s)); con.commit()
        bump_and_rescore()
        return {"ok": True}

    @app.delete("/api/watchlists/{wid}/symbols/{symbol}")
    def del_member(wid: int, symbol: str):
        with dbm.lock:
            con.execute("DELETE FROM watchlist_members WHERE watchlist_id=? AND symbol=?", (wid, _sym(symbol))); con.commit()
        bump_and_rescore()
        return {"ok": True}

    @app.get("/api/my-stocks")
    def my_stocks(kind: str = "holding", watchlist: int = 0):
        """One subtab of My Stocks. Prices come from the read-only Kite connection, or are missing."""
        lists = watchlists()
        if kind == "holding":
            stocks = portfolio.holdings(con)
        elif kind == "watchlist":
            chosen = [w for w in lists if not watchlist or w["id"] == watchlist]
            stocks = [{"symbol": s, "lists": [{"id": w["id"], "name": w["name"]} for w in chosen if s in w["symbols"]]}
                      for s in sorted({s for w in chosen for s in w["symbols"]})]
        else:
            raise HTTPException(400, "kind must be holding or watchlist")
        syms = [s["symbol"] for s in stocks]
        status, notes = today.stock_news(con, syms, term.clock())
        quoted = prices.for_symbols(con, syms)
        extra = portfolio.extras(con)
        for s in stocks:
            s["quote"] = quoted.get(s["symbol"])
            s["gain"] = prices.pct(s["quote"]["price"], s.get("avg_price")) if s["quote"] else None
            s |= status[s["symbol"]] | {"name": term.symbols.directory.get(s["symbol"], "")}
            x = extra.get(s["symbol"])
            s["exchange"] = "BSE" if x and x["kite_name"].startswith("BSE:") else ""
            s["needs_name"] = not s["name"]
        marks = ",".join("?" * len(syms))
        news = [shape(r) for r in rows(STORY_SQL + f""" WHERE st.id IN (SELECT n2.story_id FROM item_companies ic
                JOIN news_items n2 ON n2.id=ic.item_id WHERE ic.symbol IN ({marks})) ORDER BY n.published_at DESC LIMIT 150""",
                                            syms)] if syms else []
        return {"kind": kind, "stocks": stocks, "need_to_know": notes, "news": news, "kite": term.kite.status(),
                "lists": [{"id": w["id"], "name": w["name"], "count": len(w["symbols"])} for w in lists]}

    # ---------------------------------------------------------------- company, assistant
    @app.get("/api/company/{symbol}")
    def company(symbol: str):
        s = _sym(symbol)
        info = con.execute("SELECT * FROM companies WHERE symbol=?", (s,)).fetchone()
        stories = [shape(r) for r in rows(STORY_SQL + """ WHERE st.id IN (SELECT n2.story_id FROM item_companies ic
                    JOIN news_items n2 ON n2.id=ic.item_id WHERE ic.symbol=?) ORDER BY n.published_at DESC LIMIT 100""", (s,))]
        notes = rows("SELECT noted_at, kind, text, source_link FROM research_notes WHERE symbol=? ORDER BY noted_at DESC LIMIT 50", (s,))
        return {"symbol": s, "name": term.symbols.directory.get(s, ""), "info": dict(info) if info else None, "stories": stories, "notes": notes,
                "broker_calls": reports.calls_on(con, s),
                "in_holdings": bool(con.execute("SELECT 1 FROM holdings WHERE symbol=?", (s,)).fetchone()),
                "in_watchlists": [r["name"] for r in rows("""SELECT w.name FROM watchlists w JOIN watchlist_members m
                                  ON m.watchlist_id=w.id WHERE m.symbol=?""", (s,))]}

    # ---------------------------------------------------------------- research reports
    @app.get("/api/reports")
    def report_list():
        return reports.listing(con)

    @app.get("/api/reports/calls/{call_id}")
    def report_call(call_id: int):
        c = reports.one_call(con, call_id)
        if not c:
            raise HTTPException(404, "No such report entry")
        return c

    @app.post("/api/reports/calls/{call_id}/summarise")
    def report_again(call_id: int):
        with dbm.lock:
            n = con.execute("UPDATE report_calls SET model='' WHERE id=?", (call_id,)).rowcount; con.commit()
        if not n:
            raise HTTPException(404, "No such report entry")
        term.want_summary("call", call_id)
        return {"ok": True}

    @app.get("/api/reports/{report_id}")
    def report_one(report_id: int):
        r = reports.one_report(con, report_id)
        if not r:
            raise HTTPException(404, "No such report")
        return r

    @app.post("/api/reports/{report_id}/summarise")
    def report_summary_again(report_id: int):
        with dbm.lock:
            n = con.execute("UPDATE reports SET model='' WHERE id=?", (report_id,)).rowcount; con.commit()
        if not n:
            raise HTTPException(404, "No such report")
        term.want_summary("report", report_id)
        return {"ok": True}

    @app.get("/api/reports/{report_id}/file")
    def report_file(report_id: int):
        r = con.execute("SELECT path FROM reports WHERE id=?", (report_id,)).fetchone()
        home = reports.folder(term.s.db_path.parent).resolve()
        path = Path(r["path"]).resolve() if r else None
        if not path or not path.is_relative_to(home) or path.suffix.lower() != ".pdf" or not path.is_file():
            raise HTTPException(404, "The PDF is no longer on this computer")
        return FileResponse(path, media_type="application/pdf", content_disposition_type="inline", filename="report.pdf")

    @app.get("/api/pictures/{att_id}")
    def picture(att_id: int):
        path = reports.image_path(con, term.s.db_path.parent, att_id)
        if not path:
            raise HTTPException(404, "The picture is no longer on this computer")
        return FileResponse(path, media_type="image/png" if path.suffix == ".png" else "image/jpeg")

    @app.get("/api/symbols")
    def symbols(q: str = ""):
        return term.symbols.search(q[:60])

    @app.post("/api/ask")
    def ask(a: AskIn):
        return assistant.answer(con, a.question, term.provider)

    # ---------------------------------------------------------------- settings
    @app.get("/api/sources")
    def sources():
        from .telegram import secure_store
        try:
            account = [{"username": c.username, "pinned": c.pinned, "title": c.title} for c in secure_store.load_allowlist()]
        except Exception:
            account = []
        return {"sources": rows("SELECT * FROM sources ORDER BY kind, name"), "telegram_account_allowlist": account,
                "telegram_account_enabled": term.s.telegram_account_enabled}

    @app.post("/api/sources/{src_id}")
    def toggle_source(src_id: int, t: SourceToggle):
        r = con.execute("SELECT kind, name FROM sources WHERE id=?", (src_id,)).fetchone()
        if not r:
            raise HTTPException(404, "No such source")
        if r["kind"] not in ("telegram_public", "nse", "bse"):
            raise HTTPException(400, "This source can't be changed here")
        with dbm.lock:
            con.execute("UPDATE sources SET authorized=? WHERE id=?", (int(t.authorized), src_id)); con.commit()
        dbm.audit(con, "settings", "source " + ("authorised" if t.authorized else "turned off"), f"{r['kind']}:{r['name']}")
        term.version += 1
        return {"ok": True}

    @app.post("/api/refresh")
    def refresh():
        term.refresh_now()
        return {"ok": True}

    @app.get("/api/audit")
    def audit_log(limit: int = 100):
        return rows("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (min(limit, 500),))

    @app.get("/api/stream")
    async def stream():
        async def gen():
            last = -1
            while True:
                if term.version != last:
                    last = term.version
                    yield f"data: {json.dumps({'version': last})}\n\n"
                else:
                    yield ": ping\n\n"
                await asyncio.sleep(1.5)
        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    return app
