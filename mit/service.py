"""The running terminal: polls sources, stores and scores news, runs the AI agents in the background.

Modes
  mock  saved NSE filings and mock Telegram channels replayed through the real read-only
        reader; separate database (data/mock.db); everything flagged MOCK.
  live  public Telegram channels (and NSE or BSE) you switch on in Settings, all off at first, and the
        Telegram account reader only when MIT_TELEGRAM_ACCOUNT=approved after your review.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from . import catchup, pipeline, portfolio
from . import db as dbm
from .ai import agents
from .ai.provider import Provider
from .analysis.symbols import SymbolMaster
from .kite import feed as kite
from .models import IST
from .reports import extract
from .reports import store as reports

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
        self._wanted: list[tuple[str, int]] = []         # reports the owner has open, summarised before anything else
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._tg_reader = None
        self._file_reader = None
        self._tg_lock = threading.Lock()                 # one Telegram connection at a time
        self._files_after = 0.0                          # Telegram asked us to wait until then
        self._folder_seen: dict[str, tuple] = {}
        self._mock_nse_done = False
        self._reread = False
        self._digest_after = 0.0                         # when to look again whether the catch-up text needs writing
        self.ai_busy = False
        self._seed()
        for sym, x in portfolio.extras(con).items():
            if x["name"] or sym not in self.symbols.directory:
                self.symbols.name_stock(sym, x["name"])
        if mode == "mock":
            from .kite.mock import MockKite
            self.kite = kite.KiteFeed(con, {}, client=MockKite(self.clock), is_mock=True)
        else:                                            # silent until the owner logs in with mit.kite.connect
            self.kite = kite.KiteFeed(con, kite.isin_map(settings.equity_csv), settings.poll_seconds)
        if mode == "live":
            pipeline.reclassify(con, self.symbols)
            reports.sort_older(con, self.symbols)
            reports.link_images(con, settings.db_path.parent)

    # ------------------------------------------------------------ setup
    def _seed(self):
        c = self.con
        with dbm.lock:
            c.execute("INSERT OR IGNORE INTO sources(kind, name, authorized, note) VALUES ('nse','NSE announcements',0,?)",
                      ("official; off by default because NSE's website terms prohibit automated collection",))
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
                # after a start: the newest 100 posts per pinned channel (owner's decision, 2 Jan 2027)
                self._tg_reader = ReadOnlyTelegramReader(first_run_limit=catchup.PAGE)
            before = catchup.last_posts(self.con, [c.username for c in self._tg_reader.channels])
            with self._tg_lock:
                msgs = self._tg_reader.fetch_new()
            posts: dict[str, list[int]] = {}
            for m in [*msgs, *self._tg_reader.files]:
                posts.setdefault(m.channel_username, []).append(m.message_id)
            catchup.note_gaps(self.con, catchup.find_gaps(before, posts), self.clock())
            reports.note_files(self.con, self._tg_reader.files)      # downloaded later, so news never waits for files
            for k, h in self._tg_reader.health.items():
                self._health(k + " (account)", h["ok"], h["count"], h["error"])
            return glue.to_items(msgs, mock=False)
        except Exception as e:
            self._health("telegram account", False, 0, f"{e.__class__.__name__}: {str(e)[:200]}")
            return []

    # ------------------------------------------------------------ images and PDFs
    def fetch_one_file(self) -> bool:
        """Download and read the next waiting image or PDF. Only reached in approved account mode."""
        if not self.s.telegram_account_enabled or time.time() < self._files_after:
            return False
        att = reports.next_file(self.con)
        if att is None:
            return False
        try:
            if self._file_reader is None:
                from .telegram.readonly import ChannelFileReader
                self._file_reader = ChannelFileReader()
            with self._tg_lock:
                data = self._file_reader.fetch(att["channel"], att["message_id"])
            if data is None:
                reports.finish_file(self.con, att["id"], "gone", "the post no longer has this file")
                return True
            path = reports.save_bytes(self.s.db_path.parent, att["kind"], data)
            if att["kind"] == "pdf":
                reports.add_report(self.con, self.symbols, path, file_name=att["name"] or att["caption"][:80] or "report.pdf",
                                   source=f"telegram:{att['channel']}", link=att["link"], received_at=att["posted_at"])
                reports.finish_file(self.con, att["id"], "done")
            else:
                text = extract.run("image", path)[0]
                reports.keep_image(self.con, att["id"], path)
                item = reports.image_news(self.con, att, text)
                if item:
                    self._store([item], datetime.now(IST))
                reports.finish_file(self.con, att["id"], "done" if text.strip() else "no_text")
        except Exception as e:                           # one bad file never stops the rest
            wait = getattr(e, "seconds", None)           # Telegram's "slow down"
            if isinstance(wait, int):
                self._files_after = time.time() + wait + 5
                return False
            reports.fail_file(self.con, att, f"{e.__class__.__name__}: {e}" if isinstance(e, extract.Unreadable) else e.__class__.__name__)
            log.warning("file from %s could not be read (%s)", att["channel"], e.__class__.__name__)
            self._files_after = time.time() + 20
        self.version += 1
        return True

    def read_folder(self) -> int:
        """PDFs the owner saved in data/reports."""
        found = 0
        for p in sorted(reports.folder(self.s.db_path.parent).glob("*.pdf")):
            st = p.stat()
            mark = (st.st_size, st.st_mtime)
            if self._folder_seen.get(p.name) == mark or time.time() - st.st_mtime < 3 or not 0 < st.st_size <= 50 * 1024 * 1024:
                continue                                 # known, still being copied, or not a sensible size
            self._folder_seen[p.name] = mark
            try:
                reports.add_report(self.con, self.symbols, p, file_name=p.name, source="folder",
                                   received_at=datetime.fromtimestamp(st.st_mtime, IST).isoformat())
                found += 1
            except Exception as e:
                log.warning("report in data/reports could not be read (%s)", e.__class__.__name__)
        if found:
            self.version += 1
        return found

    def reread_one_image(self) -> bool:
        att = reports.next_reread(self.con)
        if att is None:
            if self._reread:                             # all done: work out companies and priorities again, without alerts
                self._reread = False
                pipeline.reclassify(self.con, self.symbols, force=True)
                self.version += 1
            return False
        path, text = reports.image_path(self.con, self.s.db_path.parent, att["id"]), ""
        if path:
            try:
                text = extract.run("image", path)[0]
            except extract.Unreadable:
                pass                                     # keep what was read before
        self._reread = reports.reread_image(self.con, att, text) or self._reread
        return True

    def _files_loop(self):
        while not self._stop.is_set():
            try:
                self.read_folder()
                busy = self.fetch_one_file() or self.reread_one_image()
            except Exception as e:
                busy = False
                log.warning("reading files failed: %s", e.__class__.__name__)
            self._stop.wait(2 if busy else 10)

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
        now = self.clock(items)
        out = self._store(items, now)
        self.last_cycle = datetime.now(IST).isoformat(timespec="seconds")
        self.version += 1
        return out

    def _store(self, items, now) -> dict:
        pipeline.analyse_items(items, self.symbols)
        self._learn_companies(items)
        touched = pipeline.store_items(self.con, items, fetched_at=now)
        alerts = pipeline.score_stories(self.con, touched, now=now, replay=self.mode == "mock")
        for sid in touched:
            r = self.con.execute("SELECT priority FROM scores WHERE story_id=?", (sid,)).fetchone()
            if r and r[0] in ("P1", "P2", "P3"):
                self.queue_ai(sid)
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
    def name_stock(self, symbol: str, name: str):
        """The company name of a stock outside NSE's list. Looks for it in the last days' news too, without raising alerts."""
        portfolio.note_extra(self.con, symbol, name=name)
        self.symbols.name_stock(symbol, name)
        pipeline.reclassify(self.con, self.symbols, force=True)
        self.version += 1

    def queue_ai(self, sid: int):
        if sid not in self._ai_pending:
            self._ai_pending.add(sid)
            self._ai_q.put(sid)

    def want_summary(self, kind: str, item: int):
        """kind: call | report. The latest one opened goes first."""
        if (kind, item) in self._wanted:
            self._wanted.remove((kind, item))
        self._wanted.append((kind, item))

    def _ai_loop(self):
        while not self._stop.is_set():
            if self._wanted:
                self._summarise_report()
                continue
            if self._write_digest():
                continue
            try:
                sid = self._ai_q.get(timeout=1)
            except queue.Empty:
                self._summarise_report()                 # news first; report summaries use the idle time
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

    def _write_digest(self) -> bool:
        """The short text above "New since you last caught up". Goes before single stories: it is read first."""
        if not self.last_cycle or time.monotonic() < self._digest_after:
            return False
        self._digest_after = time.monotonic() + 60
        try:
            stories = catchup.due(self.con, self.clock()) if self.provider.available() else []
            if not stories:
                return False
            self.ai_busy = True
            catchup.write(self.con, self.provider, stories, self.clock())
            self.version += 1
            return True
        except Exception as e:
            log.warning("catch-up summary failed: %s", e.__class__.__name__)
            self._digest_after = time.monotonic() + 300
            return False
        finally:
            self.ai_busy = False

    def _summarise_report(self):
        try:
            job = None
            while self._wanted and job is None:
                kind, item = self._wanted.pop()
                if reports.waiting(self.con, kind, item):
                    job = (reports.summarise if kind == "call" else reports.summarise_report), item
            job = job or reports.next_job(self.con)
            if job is None or not self.provider.available():
                return
            self.ai_busy = True
            job[0](self.con, job[1], self.provider)
            self.version += 1
        except Exception as e:
            log.warning("report summary failed: %s", e.__class__.__name__)
        finally:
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

    def price_tick(self):
        if self.kite.tick(self.clock()):
            self.version += 1

    def _prices_loop(self):
        while not self._stop.is_set():
            try:
                self.price_tick()
            except Exception as e:
                log.warning("reading prices failed: %s", e.__class__.__name__)
            self._stop.wait(15)

    def start(self):
        threading.Thread(target=self._loop, name="mit-poll", daemon=True).start()
        if self.mode == "live":
            threading.Thread(target=self._files_loop, name="mit-files", daemon=True).start()
        threading.Thread(target=self._prices_loop, name="mit-prices", daemon=True).start()
        threading.Thread(target=self._ai_loop, name="mit-ai", daemon=True).start()

    def refresh_now(self):
        self._wake.set()

    def stop(self):
        self._stop.set()
        self._wake.set()
