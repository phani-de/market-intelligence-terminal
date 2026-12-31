"""FastAPI backend for the dashboard. Listens on 127.0.0.1 only (see cli.py).

The API never exposes Telegram credentials, sessions or a way to act on Telegram.
Telegram account channels can only be added with the login tool in a terminal.
"""
from __future__ import annotations

import asyncio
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
from . import pipeline
from .ai import agents, assistant

WEB = Path(__file__).resolve().parent / "web"
SYMBOL = re.compile(r"^[A-Z0-9&\-]{1,20}$")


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


class WatchlistIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=60)


class SymbolIn(BaseModel):
    symbol: str = Field(..., max_length=20)


class AskIn(BaseModel):
    question: str = Field(..., min_length=2, max_length=500)


class SourceToggle(BaseModel):
    authorized: bool


def _sym(s: str) -> str:
    s = s.strip().upper()
    if not SYMBOL.match(s):
        raise HTTPException(400, "Use the NSE symbol, for example RELIANCE or TATAMOTORS")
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
                          n.headline, n.body, n.link, n.source, n.published_at, n.is_mock, n.company,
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
        return FileResponse(WEB / "index.html")

    app.mount("/static", StaticFiles(directory=WEB), name="static")

    @app.get("/api/status")
    def status():
        health = rows("SELECT * FROM source_health ORDER BY source")
        counts = con.execute("""SELECT (SELECT COUNT(*) FROM news_items), (SELECT COUNT(*) FROM stories),
                                (SELECT COUNT(*) FROM alerts WHERE seen=0)""").fetchone()
        return {"mode": term.mode, "is_mock": term.mode == "mock", "version": term.version,
                "last_cycle": term.last_cycle, "cycle_error": term.cycle_error, "sources": health,
                "ai": term.provider.status() | {"busy": term.ai_busy, "queued": term._ai_q.qsize()},
                "telegram_account": "connected (approved)" if term.s.telegram_account_enabled else
                                    ("mock channels" if term.mode == "mock" else "not connected: waiting for your security review"),
                "counts": {"items": counts[0], "stories": counts[1], "unseen_alerts": counts[2]}}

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

    @app.get("/api/story/{sid}")
    def story(sid: int):
        r = rows(STORY_SQL + " WHERE st.id=?", (sid,))
        if not r:
            raise HTTPException(404, "No such story")
        out = shape(r[0])
        out["items"] = rows("""SELECT n.source, n.published_at, n.headline, n.body, n.link, n.is_mock, n.timestamp_ok,
                               n.timestamp_note, m.rule_score, m.event_type FROM news_items n
                               LEFT JOIN item_meta m ON m.item_id=n.id WHERE n.story_id=? ORDER BY n.published_at""", (sid,))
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
            h["stories"] = [shape(r) for r in rows(STORY_SQL + """ WHERE st.id IN (SELECT n2.story_id FROM item_companies ic
                            JOIN news_items n2 ON n2.id=ic.item_id WHERE ic.symbol=?) ORDER BY n.published_at DESC LIMIT 20""",
                                                   (h["symbol"],))]
        return hs

    @app.post("/api/holdings")
    def add_holding(h: HoldingIn):
        s = _sym(h.symbol)
        with dbm.lock:
            con.execute("""INSERT INTO holdings(symbol, quantity, avg_price, notes) VALUES (?,?,?,?)
                           ON CONFLICT(symbol) DO UPDATE SET quantity=excluded.quantity, avg_price=excluded.avg_price,
                           notes=excluded.notes""", (s, h.quantity, h.avg_price, h.notes)); con.commit()
        dbm.audit(con, "holdings", "upsert", s)
        bump_and_rescore()
        return {"ok": True}

    @app.delete("/api/holdings/{symbol}")
    def del_holding(symbol: str):
        s = _sym(symbol)
        with dbm.lock:
            con.execute("DELETE FROM holdings WHERE symbol=?", (s,)); con.commit()
        dbm.audit(con, "holdings", "delete", s)
        bump_and_rescore()
        return {"ok": True}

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

    # ---------------------------------------------------------------- company, assistant
    @app.get("/api/company/{symbol}")
    def company(symbol: str):
        s = _sym(symbol)
        info = con.execute("SELECT * FROM companies WHERE symbol=?", (s,)).fetchone()
        stories = [shape(r) for r in rows(STORY_SQL + """ WHERE st.id IN (SELECT n2.story_id FROM item_companies ic
                    JOIN news_items n2 ON n2.id=ic.item_id WHERE ic.symbol=?) ORDER BY n.published_at DESC LIMIT 100""", (s,))]
        notes = rows("SELECT noted_at, kind, text, source_link FROM research_notes WHERE symbol=? ORDER BY noted_at DESC LIMIT 50", (s,))
        return {"symbol": s, "info": dict(info) if info else None, "stories": stories, "notes": notes,
                "in_holdings": bool(con.execute("SELECT 1 FROM holdings WHERE symbol=?", (s,)).fetchone()),
                "in_watchlists": [r["name"] for r in rows("""SELECT w.name FROM watchlists w JOIN watchlist_members m
                                  ON m.watchlist_id=w.id WHERE m.symbol=?""", (s,))]}

    @app.get("/api/symbols")
    def symbols(q: str = ""):
        q = q.strip().upper()
        if len(q) < 1:
            return []
        known = sorted({s for s in term.symbols.symbols if s.startswith(q)})[:12]
        names = [(n, s) for n, s in term.symbols.name_to_symbol.items() if n.upper().startswith(q)][:12]
        out = [{"symbol": s, "name": ""} for s in known] + [{"symbol": s, "name": n} for n, s in names if s not in known]
        return out[:15]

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
