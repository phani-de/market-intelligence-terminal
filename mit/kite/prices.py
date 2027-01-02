"""What the prices say: moves, and a few plain facts from daily history.

Everything here is arithmetic on Zerodha's figures. If a figure is missing, the answer is missing:
nothing is filled in or estimated. The labels describe; they are not buy or sell signals.
"""
from __future__ import annotations

import calendar
from datetime import date, datetime, time, timedelta

from ..models import IST

INDICES = ["NIFTY 50", "NIFTY BANK", "INDIA VIX"]
OPEN, CLOSE = time(9, 15), time(15, 30)
JUMP = 0.40                          # a bigger overnight change is more likely a split or bonus than a real move


def pct(now: float | None, then: float | None) -> float | None:
    return round((now / then - 1) * 100, 2) if now and then else None


def session_end(at: datetime, stamp: datetime) -> datetime:
    """The moment the 15-minute and 1-hour moves end: now, or the close of the last session that traded."""
    end = datetime.combine(at.date(), CLOSE, IST)
    return min(stamp, end) if stamp.date() == at.date() else end


def move_since(candles: list[tuple], price: float, end: datetime, minutes: int) -> float | None:
    """Move over the last `minutes` of the same session. Missing when the session is not that old yet."""
    target = end.replace(second=0, microsecond=0) - timedelta(minutes=minutes)
    if target < datetime.combine(end.date(), OPEN, IST):
        return None
    before = [c for c in candles if c[0].date() == end.date() and c[0] <= target]
    if not before:
        return None
    last = before[-1]
    return pct(price, last[1] if last[0] == target else last[4])


def _month_back(d: date) -> date:
    y, m = (d.year, d.month - 1) if d.month > 1 else (d.year - 1, 12)
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def _close_on(days: list[dict], target: date) -> tuple[int, float] | None:
    for i in range(len(days) - 1, -1, -1):
        d = date.fromisoformat(days[i]["day"])
        if d <= target:
            return (i, days[i]["close"]) if (target - d).days <= 10 else None
    return None


def _labels(days: list[dict], price: float, volume: int | None) -> list[str]:
    out = []
    if len(days) >= 240:
        year = days[-250:]
        high, low = max(d["high"] for d in year), min(d["low"] for d in year)
        if price > high:
            out.append("New 1-year high")
        elif price < low:
            out.append("New 1-year low")
        elif price >= high * 0.98:
            out.append("Within 2% of 1-year high")
        elif price <= low * 1.02:
            out.append("Within 2% of 1-year low")
    if len(days) >= 20 and not any(x.startswith("New") for x in out):
        if price > max(d["high"] for d in days[-20:]):
            out.append("Above its 20-day high")
        elif price < min(d["low"] for d in days[-20:]):
            out.append("Below its 20-day low")
    if len(days) >= 20 and volume:
        usual = sum(d["volume"] for d in days[-20:]) / 20
        if usual > 0 and volume >= 2 * usual:
            out.append(f"Volume {volume / usual:.1f}× usual")
    if len(days) >= 200:
        a50, a200 = sum(d["close"] for d in days[-50:]) / 50, sum(d["close"] for d in days[-200:]) / 200
        if price > a50 > a200:
            out.append("Above 50- and 200-day averages")
        elif price < a50 < a200:
            out.append("Below 50- and 200-day averages")
    return out


def describe(last: dict, days: list[dict]) -> dict:
    """One stock: price, when it traded, five moves and the labels."""
    price, at = last["price"], datetime.fromisoformat(last["traded_at"])
    days = [d for d in days if d["day"] < at.date().isoformat()]
    recent = _close_on(days, at.date())
    # Before the market opens Kite can already report the last price as "previous close": use the day before instead.
    prev = last["prev_close"]
    if prev is None or prev == price:
        prev = recent[1] if recent else prev
    jumps = [i for i in range(1, len(days)) if abs(days[i]["close"] / days[i - 1]["close"] - 1) > JUMP]
    if recent and prev and abs(prev / recent[1] - 1) > 0.25:
        jumps.append(len(days))                          # yesterday's price was reset, older prices were not
    after = jumps[-1] if jumps else 0                    # prices before a jump can't be compared with today's

    def since(target: date):
        hit = _close_on(days, target)
        return pct(price, hit[1]) if hit and hit[0] >= after else None
    return {"price": price, "at": last["traded_at"], "is_mock": last["is_mock"],
            "moves": {"15 min": last["m15"], "1 hour": last["h1"], "1 day": pct(price, prev),
                      "1 week": since(at.date() - timedelta(days=7)), "1 month": since(_month_back(at.date()))},
            "labels": _labels(days[after:], price, last["volume"]),
            "note": "A very large price jump in the history, often a split or bonus. Older prices are not compared." if jumps else ""}


def for_symbols(con, symbols: list[str]) -> dict[str, dict]:
    out = {}
    for s in symbols:
        last = con.execute("SELECT * FROM price_last WHERE symbol=?", (s,)).fetchone()
        if last:
            days = con.execute("SELECT day, high, low, close, volume FROM price_days WHERE symbol=? ORDER BY day", (s,)).fetchall()
            out[s] = describe(dict(last), [dict(d) for d in days])
    return out


def indices(con) -> list[dict]:
    got = for_symbols(con, INDICES)
    return [{"name": n, "price": got[n]["price"], "at": got[n]["at"], "is_mock": got[n]["is_mock"],
             "day": got[n]["moves"]["1 day"]} for n in INDICES if n in got]
