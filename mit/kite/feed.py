"""Keeps prices, history and Zerodha holdings up to date while the dashboard runs.

Does nothing until the owner has logged in with `python -m mit.kite.connect`. Never logs in by itself,
never logs or audits prices, quantities or keys.
"""
from __future__ import annotations

import csv
import io
import logging
import re
import time
from datetime import datetime, timedelta
from datetime import time as clock_time

from .. import db as dbm
from .. import pipeline, portfolio
from ..models import IST
from . import prices, store
from .client import KiteClient, KiteError, number

log = logging.getLogger("mit.kite")
SYMBOL = re.compile(r"[A-Z0-9&\-]{1,20}")
SERIES = ("BE", "BZ", "SM", "ST", "RR", "IV")            # Kite writes some stocks as SYMBOL-BE
GONE = "Not in Zerodha at the last check"
LIMIT = 400                                              # stocks followed at once


def _when(text) -> datetime | None:
    try:
        t = datetime.strptime(str(text), "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
        return t if t.year >= 2000 else None             # Kite sends 1970 or year 1 for "never traded"
    except ValueError:
        return None


def isin_map(path) -> dict[str, str]:
    """ISIN -> NSE symbol, from NSE's company list (`refresh-symbols`)."""
    if not path.exists():
        return {}
    rows = csv.DictReader(io.StringIO(path.read_text(encoding="utf-8-sig", errors="replace")))
    clean = ({(k or "").strip(): (v or "").strip() for k, v in r.items() if isinstance(v, str)} for r in rows)
    return {r["ISIN NUMBER"]: r["SYMBOL"] for r in clean if r.get("ISIN NUMBER") and SYMBOL.fullmatch(r.get("SYMBOL", ""))}


def market_hours(now: datetime) -> bool:
    return now.weekday() < 5 and clock_time(9, 0) <= now.time() <= clock_time(15, 50)


class KiteFeed:
    def __init__(self, con, isin: dict[str, str], poll: int = 60, client=None, is_mock: bool = False):
        self.con, self.isin, self.poll, self.is_mock = con, isin, max(poll, 15), is_mock
        self._listed = set(isin.values())
        self._fixed, self.client = client, client        # mock mode passes a stand-in
        self.session, self._mark = None, -1
        self.state, self.detail, self.last_ok = ("on", "", "") if client else ("off", "", "")
        self._reset()

    def _reset(self):
        self._wait_until = 0.0
        self._quoted: datetime | None = None
        self._hold_next: datetime | None = None
        self._asked: set[str] = set()
        self._names = {s: x["kite_name"] for s, x in portfolio.extras(self.con).items() if x["kite_name"]}       # our symbol -> Kite's name for it
        self._token: dict[str, int] = {}
        self._stamp: dict[str, datetime] = {}            # when Zerodha made the quote
        self._day_done: dict[str, str] = {}
        self._minute_done: dict[str, datetime] = {}
        self._minutes: dict[str, list] = {}
        self._absent: set[str] = set()
        self.skipped = 0

    # ------------------------------------------------------------ state
    def status(self) -> dict:
        return {"state": self.state, "detail": self.detail, "last_ok": self.last_ok, "is_mock": self.is_mock,
                "skipped": self.skipped, "ends": self.session.ends.isoformat() if self.session else ""}

    def _ready(self, now: datetime) -> bool:
        if self._fixed:
            return True
        mark = store.session_mark()
        if mark != self._mark:
            self._mark = mark
            self._reset()
            try:
                self.session = store.load_session()
            except Exception:                            # a damaged file: the owner logs in again
                self.session = None
            self.client = KiteClient(self.session.api_key, self.session.access_token) if self.session else None
            self.state = "on" if self.session else "off"
            self.detail = ""
        if self.session is None:
            self.state = "login" if store.has_app() else "off"
            return False
        if now >= self.session.ends:
            self.state, self.detail = "login", "Zerodha ends every session at 6 AM"
        return self.state != "login"                     # after Zerodha ends it, wait for the owner's next login

    def tick(self, now: datetime) -> bool:
        """One round. True if something on the dashboard changed."""
        before = (self.state, self.detail)
        if not self._ready(now):
            return (self.state, self.detail) != before
        if time.monotonic() < self._wait_until:
            return False
        try:
            changed = self._holdings(now)
            changed = self._quotes(now) or changed
            changed = self._history(now) or changed
            self.state, self.detail = "on", ""
            if changed:
                self.last_ok = now.isoformat(timespec="seconds")
        except KiteError as e:
            self.state, self.detail = ("login" if e.kind == "login" else "problem"), str(e)
            self._wait_until = time.monotonic() + {"plan": 1800, "busy": 60}.get(e.kind, 120)
            changed = True
        return changed or (self.state, self.detail) != before

    # ------------------------------------------------------------ holdings
    def _symbol(self, h: dict) -> str:
        """NSE symbol of a Zerodha holding, or nothing if it can't be told for certain."""
        known = self.isin.get(str(h.get("isin") or ""))
        if known:
            return known
        name = str(h.get("tradingsymbol") or "")
        if h.get("exchange") == "BSE" and SYMBOL.fullmatch(name):
            sym = f"{name[:16]}-BSE" if name in self._listed else name            # NSE uses these letters for another company
            if self._names.get(sym) != f"BSE:{name}":
                self._names[sym] = f"BSE:{name}"
                portfolio.note_extra(self.con, sym, f"BSE:{name}")
            return sym
        if h.get("exchange") != "NSE" or not SYMBOL.fullmatch(name):
            return ""
        base, _, series = name.rpartition("-")
        return base if base and series in SERIES else name

    def _holdings(self, now: datetime) -> bool:
        if self._hold_next and now < self._hold_next:
            return False
        rows = self.client.holdings()
        got: dict[str, dict] = {}
        skipped = 0
        for h in rows:
            count = lambda k, src=h: int(src.get(k) or 0) if isinstance(src.get(k) or 0, (int, float)) else 0
            mtf = h.get("mtf") if isinstance(h.get("mtf"), dict) else {}
            qty = count("quantity") + count("t1_quantity")
            other = count("collateral_quantity") + count("quantity", mtf)
            if qty <= 0 and other <= 0:
                continue
            sym = self._symbol(h)
            if not sym:
                skipped += 1
                continue
            g = got.setdefault(sym, {"qty": 0, "cost": 0.0, "priced": True, "other": 0})
            avg = number(h.get("average_price"))
            g["qty"] += max(qty, 0)
            g["cost"] += max(qty, 0) * (avg or 0)
            g["priced"] = g["priced"] and avg is not None
            g["other"] += other
        self.skipped = skipped
        con, new, removed = self.con, 0, 0
        with dbm.lock:
            old = {r["symbol"]: r for r in con.execute("SELECT * FROM holdings")}
            for sym, g in got.items():
                avg = round(g["cost"] / g["qty"], 4) if g["qty"] and g["priced"] else None
                note = f"{g['other']} more pledged or margin-funded shares are reported separately" if g["other"] else ""
                new += sym not in old
                con.execute("""INSERT INTO holdings(symbol, source, kite_qty, kite_avg, kite_note) VALUES (?,'kite',?,?,?)
                               ON CONFLICT(symbol) DO UPDATE SET kite_qty=excluded.kite_qty, kite_avg=excluded.kite_avg,
                               kite_note=excluded.kite_note""", (sym, g["qty"], avg, note))
            absent = {s for s, r in old.items() if r["kite_qty"] is not None and s not in got}
            for sym in absent & self._absent:            # missing twice in a row: one odd answer removes nothing
                elsewhere = con.execute("SELECT 1 FROM broker_holdings WHERE symbol=?", (sym,)).fetchone()
                if old[sym]["source"] == "kite" and not old[sym]["notes"] and not elsewhere:
                    con.execute("DELETE FROM holdings WHERE symbol=?", (sym,))
                    removed += 1
                else:
                    con.execute("UPDATE holdings SET kite_qty=NULL, kite_avg=NULL, kite_note=? WHERE symbol=?", (GONE, sym))
            self._absent = absent - self._absent
            con.commit()
        self._hold_next = now + timedelta(minutes=10 if self._absent else 30 if market_hours(now) else 360)
        if new or removed:
            dbm.audit(con, "kite", "holdings read", f"{new} added, {removed} removed")
            pipeline.rescore_all(con, quiet=True)        # an import is not news: no alerts for older stories
        return True

    # ------------------------------------------------------------ prices
    def _wanted(self) -> list[str]:
        return [r[0] for r in self.con.execute("""SELECT symbol FROM holdings UNION SELECT symbol FROM watchlist_members
                                                  ORDER BY 1 LIMIT ?""", (LIMIT,)) if SYMBOL.fullmatch(r[0])]

    def _quotes(self, now: datetime) -> bool:
        names = prices.INDICES + self._wanted()
        new = [n for n in names if n not in self._asked]
        q = self._quoted
        late = q and not market_hours(now) and market_hours(q)                 # the day's final prices, once
        next_day = q and now.date() != q.date() and now.hour >= 6
        if not (new or late or next_day or (market_hours(now) and (now - q).total_seconds() >= self.poll)):
            return False
        ask = names if not q or late or next_day or market_hours(now) else new
        got = self.client.quotes([self._names.get(n, n) for n in ask])
        data = {n: got[self._names.get(n, n)] for n in ask if self._names.get(n, n) in got}
        unknown = [n for n in new if n not in data and n not in prices.INDICES]
        if unknown:                                      # stocks in another series, for example SYMBOL-BE, or only on BSE
            other = self.client.quotes([x for n in unknown for x in [*(f"{n}-{s}" for s in SERIES), f"BSE:{n}"]])
            for n in unknown:
                for s in SERIES:
                    if f"{n}-{s}" in other:
                        self._names[n], data[n] = f"{n}-{s}", other[f"{n}-{s}"]
                        break
                else:
                    if f"BSE:{n}" in other:
                        self._names[n], data[n] = f"BSE:{n}", other[f"BSE:{n}"]
                        portfolio.note_extra(self.con, n, f"BSE:{n}")
        self._asked |= set(ask)
        for n, one in data.items():
            self._keep(n, one)
        with dbm.lock:
            self.con.commit()
        self._quoted = now
        return True

    def _keep(self, name: str, q: dict):
        price, stamp = number(q.get("last_price")), _when(q.get("timestamp"))
        at = _when(q.get("last_trade_time")) or stamp
        if not price or not at:
            return                                       # never traded: show nothing
        ohlc = q.get("ohlc") if isinstance(q.get("ohlc"), dict) else {}
        if isinstance(q.get("instrument_token"), int):
            self._token[name] = q["instrument_token"]
        self._stamp[name] = stamp or at
        volume = q.get("volume") if isinstance(q.get("volume"), int) else None
        with dbm.lock:
            self.con.execute("""INSERT INTO price_last(symbol, price, prev_close, volume, traded_at, is_mock) VALUES (?,?,?,?,?,?)
                                ON CONFLICT(symbol) DO UPDATE SET price=excluded.price, prev_close=excluded.prev_close,
                                volume=excluded.volume, traded_at=excluded.traded_at, is_mock=excluded.is_mock""",
                             (name, price, number(ohlc.get("close")), volume, at.isoformat(), int(self.is_mock)))
        self._short_moves(name)

    def _short_moves(self, name: str):
        r = self.con.execute("SELECT price, traded_at FROM price_last WHERE symbol=?", (name,)).fetchone()
        end = prices.session_end(datetime.fromisoformat(r["traded_at"]), self._stamp[name])
        mins = self._minutes.get(name, [])
        with dbm.lock:
            self.con.execute("UPDATE price_last SET m15=?, h1=? WHERE symbol=?",
                             (prices.move_since(mins, r["price"], end, 15), prices.move_since(mins, r["price"], end, 60), name))

    # ------------------------------------------------------------ history
    def _history(self, now: datetime) -> bool:
        """Daily prices once a day, today's minutes every 5 minutes. Stops after 20 seconds and goes on next round."""
        stop, changed, today = time.monotonic() + 20, False, now.date().isoformat()
        for name in [*prices.INDICES, *self._wanted()]:
            token = self._token.get(name)
            if not token:
                continue
            if self._day_done.get(name) != today and time.monotonic() < stop:
                rows = self._candles(token, "day", now - timedelta(days=400), now)
                if rows:
                    with dbm.lock:                       # replaced as a whole, so split-adjusted prices never mix with old ones
                        self.con.execute("DELETE FROM price_days WHERE symbol=?", (name,))
                        self.con.executemany("INSERT OR REPLACE INTO price_days VALUES (?,?,?,?,?,?,?)",
                                             [(name, r[0].date().isoformat(), *r[1:]) for r in rows if r[0].date() < now.date()])
                        self.con.commit()
                self._day_done[name], changed = today, True
            if name in prices.INDICES:
                continue
            done, trading = self._minute_done.get(name), market_hours(now)
            due = done is None or (now - done >= timedelta(minutes=5) if trading else
                                   market_hours(done) or done.date() != now.date())
            if due and time.monotonic() < stop:
                r = self.con.execute("SELECT traded_at FROM price_last WHERE symbol=?", (name,)).fetchone()
                day = datetime.fromisoformat(r["traded_at"])
                self._minutes[name] = self._candles(token, "minute", day.replace(hour=9, minute=15, second=0, microsecond=0),
                                                    day.replace(hour=15, minute=30, second=0, microsecond=0))
                self._short_moves(name)
                self._minute_done[name], changed = now, True
        if changed:
            with dbm.lock:
                self.con.commit()
        return changed

    def _candles(self, token, step, start, end) -> list:
        try:
            return self.client.candles(token, step, start, end)
        except KiteError as e:
            if e.kind != "answer":
                raise
            return []                                    # no history for this one stock: its columns stay empty
