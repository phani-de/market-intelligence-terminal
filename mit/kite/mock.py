"""Made-up prices for mock mode and tests. Same calls as KiteClient, no network, always flagged MOCK."""
from __future__ import annotations

import random
import zlib
from datetime import datetime, timedelta


class MockKite:
    def __init__(self, clock, holdings: list[dict] | None = None):
        self._clock, self._held = clock, holdings or []
        self._walks: dict[int, list] = {}
        self._name: dict[int, str] = {}

    def holdings(self):
        return self._held

    def _days(self, token: int) -> list[tuple]:
        if token not in self._walks:
            rnd, price, rows = random.Random(token), 50 + token % 2000, []
            day = self._clock().replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=400)
            while day.date() <= self._clock().date():
                if day.weekday() < 5:
                    o, price = price, price * (1 + rnd.gauss(0.0005, 0.015))
                    rows.append((day, round(o, 2), round(max(o, price) * 1.004, 2), round(min(o, price) * 0.996, 2), round(price, 2),
                                 rnd.randint(50_000, 400_000)))
                day += timedelta(days=1)
            self._walks[token] = rows
        return self._walks[token]

    def quotes(self, names):
        out = {}
        for n in names:
            token = zlib.crc32(n.encode()) % 900_000 + 1
            rows = self._days(token)
            day = rows[-1][0]
            at = min(max(self._clock(), day.replace(hour=9, minute=15)), day.replace(hour=15, minute=30)).strftime("%Y-%m-%d %H:%M:%S")
            out[n] = {"instrument_token": token, "timestamp": at, "last_trade_time": at, "last_price": rows[-1][4],
                      "volume": rows[-1][5], "ohlc": {"close": rows[-2][4]}}
        return out

    def candles(self, token, step, start: datetime, end: datetime):
        rows = self._days(token)
        if step == "day":
            return [r for r in rows if start <= r[0] <= end]
        _, o, _, _, c, _ = rows[-1]
        at = lambda i: round(o + (c - o) * i / 375, 2)
        t0 = rows[-1][0].replace(hour=9, minute=15)
        return [(t0 + timedelta(minutes=i), at(i), at(i + 1), at(i), at(i + 1), 100) for i in range(375)]
