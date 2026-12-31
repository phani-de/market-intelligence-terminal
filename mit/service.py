"""The running terminal: polls sources, stores and scores news, runs the AI agents in the background.

Modes
  mock  saved NSE filings and mock Telegram channels replayed through the real read-only
        reader; separate database (data/mock.db); everything flagged MOCK.
  live  NSE (and BSE if enabled), public Telegram channels you authorise in Settings, and the
        Telegram account reader only when MIT_TELEGRAM_ACCOUNT=approved after your review.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from . import db as dbm
from . import pipeline
from .ai import agents
from .ai.provider import Provider
from .analysis.symbols import SymbolMaster
from .models import IST

log = logging.getLogger("mit.service")
ROOT = Path(__file__).resolve().parent.parent
NSE_FIXTURE = ROOT / "tests" / "fixtures" / "nse_announcements_2026-12-31.json"
PUBLIC_CHANNELS = ["share_market_news_livee", "MarketIndexViews", "cnbc_tv18", "moneycontrolcom"]
MOCK_HOLDINGS = ["CUPID", "YESBANK"]
MOCK_WATCHLIST = {"Demo watchlist": ["HINDCOPPER", "SWIGGY", "DBL", "LAURUSLABS"]}


class Terminal:
    def __init__(self, settings, mode: str, con, provider: Provider):
        assert mode in ("mock", "live")
        self.s, self.mode, self.con, self.provider = settings, mode, con, provider
        self.symbols = SymbolMaster()
        if settings.equity_csv.exists():
            self.symbols.load_equity_csv(settings.equity_csv)
        self.version = 0
        self.last_cycle: str = ""
        self.cycle_error: str = ""
        self._ai_q: "queue.Queue[int]" = queue.Queue()
        self._ai_pending: set[int] = set()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._tg_reader = None
        self._mock_nse_done = False
        self.ai_busy = False
        self._seed()

    # ------------------------------------------------------------ setup
    def _seed(self):
        c = self.con
        with dbm.lock:
            c.execute("INSERT OR IGNORE INTO sources(kind, name, authorized, note) VALUES ('nse','NSE announcements',1,'official')")
            c.execute("INSERT OR IGNORE INTO sources(kind, name, authorized, note) VALUES ('bse','BSE announcements',?,?)",
                      (int(self.s.use_bse), "BSE refused automated requests in tests; set MIT_USE_BSE=1 to try"))
            for ch in PUBLIC_CHANNELS:
                c.execute("INSERT OR IGNORE INTO sources(kind, name, authorized, note) VALUES ('telegram_public',?,0,?)",
                          (ch, "public t.me preview, no login; turn on in Settings"))
            if self.mode == "mock":
                dbm.set_setting(c, "is_mock", "1")
                if not c.execute("SELECT 1 FROM holdings").fetchone():
                    for s in MOCK_HOLDINGS:
                        c.execute("INSERT OR IGNORE INTO holdings(symbol, notes) VALUES (?, 'MOCK demo holding')", (s,))
                    for name, syms in MOCK_WATCHLIST.items():
                        wid = c.execute("INSERT OR IGNORE INTO watchlists(name) VALUES (?)", (name,)).lastrowid
                        wid = wid or c.execute("SELECT id FROM watchlists WHERE name=?", (name,)).fetchone()[0]
                        for s in syms:
                            c.execute("INSERT OR IGNORE INTO watchlist_members VALUES (?,?)", (wid, s))
            c.commit()
        dbm.audit(c, "service", "start", f"mode={self.mode}")

    # ------------------------------------------------------------ sources
    def _health(self, source, ok, count=0, error=""):
        with dbm.lock:
            self.con.execute("""INSERT INTO source_health VALUES (?,?,?,?,?) ON CONFLICT(source) DO UPDATE SET
                                ok=excluded.ok, count=excluded.count, error=excluded.error, checked_at=excluded.checked_at""",
                             (source, int(ok), count, error[:300], datetime.now(IST).isoformat()))
            self.con.commit()

    def _collect_mock(self):
        from .ingest import nse
        from .telegram import mock as tgmock
        items = []
        if not self._mock_nse_done:
            got = nse.load_fixture(NSE_FIXTURE)
            for it in got:
                it.extra["is_mock"] = True
            items += got
            self._mock_nse_done = True
            self._health("nse", True, len(got), "MOCK: saved filings from 31 Dec 2026")
        if self._tg_reader is None:
            self._tg_reader, _ = tgmock.mock_reader()
        msgs = self._tg_reader.fetch_new()
        items += tgmock.to_items(msgs, mock=True)
        for k, h in self._tg_reader.health.items():
            self._health(k, h["ok"], h["count"], "MOCK channel" if h["ok"] else h["error"])
        return items

    def _collect_live(self):
        from .http import PoliteSession
        from .ingest import bse, nse, telegram_public
        items = []
        sess = PoliteSession()
        auth = {(r["kind"], r["name"]) for r in self.con.execute("SELECT kind, name FROM sources WHERE authorized=1")}
        jobs = []
        if ("nse", "NSE announcements") in auth:
            jobs.append(("nse", lambda: nse.fetch(sess)))
        if ("bse", "BSE announcements") in auth:
            jobs.append(("bse", lambda: bse.fetch(sess)))
        for kind, name in sorted(auth):
            if kind == "telegram_public":
                jobs.append((f"telegram:{name}", (lambda n=name: telegram_public.fetch(n))))
        for name, fn in jobs:
            try:
                got = fn()
                items += got
                self._health(name, True, len(got))
            except Exception as e:
                self._health(name, False, 0, f"{e.__class__.__name__}: {str(e)[:200]}")
        if self.s.telegram_account_enabled:
            items += self._collect_account()
        return items

    def _collect_account(self):
        """Only reached when MIT_TELEGRAM_ACCOUNT=approved. Reads pinned allowlisted channels only."""
        from .telegram import mock as glue
        from .telegram.readonly import ReadOnlyTelegramReader
        try:
            if self._tg_reader is None:
                self._tg_reader = ReadOnlyTelegramReader()
            msgs = self._tg_reader.fetch_new()
            for k, h in self._tg_reader.health.items():
                self._health(k + " (account)", h["ok"], h["count"], h["error"])
            return glue.to_items(msgs, mock=False)
        except Exception as e:
            self._health("telegram account", False, 0, f"{e.__class__.__name__}: {str(e)[:200]}")
            return []

    # ------------------------------------------------------------ cycle
    def clock(self, items=None) -> datetime:
        """Real time in live mode. In mock mode the clock follows the replayed data."""
        if self.mode == "live":
            return datetime.now(IST)
        times = [it.time_ist for it in (items or [])]
        latest = self.con.execute("SELECT MAX(published_at) FROM news_items").fetchone()[0]
        if latest:
            times.append(datetime.fromisoformat(latest))
        return (max(times) if times else datetime.now(IST)) + timedelta(minutes=2)

    def cycle(self) -> dict:
        items = self._collect_mock() if self.mode == "mock" else self._collect_live()
        pipeline.analyse_items(items, self.symbols)
        self._learn_companies(items)
        now = self.clock(items)
        touched = pipeline.store_items(self.con, items, fetched_at=now)
        alerts = pipeline.score_stories(self.con, touched, now=now, replay=self.mode == "mock")
        for sid in touched:
            r = self.con.execute("SELECT priority FROM scores WHERE story_id=?", (sid,)).fetchone()
            if r and r[0] in ("P1", "P2", "P3"):
                self.queue_ai(sid)
        self.last_cycle = datetime.now(IST).isoformat(timespec="seconds")
        self.version += 1
        if alerts:
            dbm.audit(self.con, "alerts", "raised", f"{len(alerts)} alert(s)")
        return {"items": len(items), "stories": len(touched), "alerts": alerts}

    def _learn_companies(self, items):
        with dbm.lock:
            for it in items:
                if it.source == "nse" and it.symbol:
                    self.con.execute("""INSERT INTO companies(symbol, name, isin, industry) VALUES (?,?,?,?)
                                        ON CONFLICT(symbol) DO UPDATE SET name=COALESCE(NULLIF(excluded.name,''), name),
                                        isin=COALESCE(NULLIF(excluded.isin,''), isin),
                                        industry=COALESCE(NULLIF(excluded.industry,''), industry)""",
                                     (it.symbol, it.company, it.extra.get("isin") or "", it.extra.get("industry") or ""))
            self.con.commit()

    # ------------------------------------------------------------ AI worker
    def queue_ai(self, sid: int):
        if sid not in self._ai_pending:
            self._ai_pending.add(sid)
            self._ai_q.put(sid)

    def _ai_loop(self):
        while not self._stop.is_set():
            try:
                sid = self._ai_q.get(timeout=1)
            except queue.Empty:
                continue
            self.ai_busy = True
            try:
                rep = agents.build_report(self.con, sid, self.provider)
                agents.save_report(self.con, sid, rep)
                self.version += 1
            except Exception as e:
                log.warning("analysis of story %s failed: %s", sid, e.__class__.__name__)
            finally:
                self._ai_pending.discard(sid)
                self.ai_busy = False

    def reanalyse_missing_models(self):
        """When the model becomes available, redo reports that were rules-only."""
        rows = self.con.execute("""SELECT s.story_id FROM scores s WHERE s.priority IN ('P1','P2','P3')
                                   AND NOT EXISTS (SELECT 1 FROM analyses a WHERE a.story_id=s.story_id AND a.model<>'rules')""")
        for (sid,) in rows.fetchall():
            self.queue_ai(sid)

    # ------------------------------------------------------------ loop
    def _loop(self):
        interval = 20 if self.mode == "mock" else self.s.poll_seconds
        had_model = False
        while not self._stop.is_set():
            try:
                self.cycle()
                self.cycle_error = ""
            except Exception as e:
                self.cycle_error = f"{e.__class__.__name__}: {str(e)[:200]}"
                log.exception("cycle failed")
            has_model = self.provider.available()
            if has_model and not had_model:
                self.reanalyse_missing_models()
            had_model = has_model
            self._wake.wait(interval)
            self._wake.clear()

    def start(self):
        threading.Thread(target=self._loop, name="mit-poll", daemon=True).start()
        threading.Thread(target=self._ai_loop, name="mit-ai", daemon=True).start()

    def refresh_now(self):
        self._wake.set()

    def stop(self):
        self._stop.set()
        self._wake.set()
