"""The few Kite questions this app asks, over the guarded connection. Reading only."""
from __future__ import annotations

import hashlib
import json
import math
import re
import time
from datetime import datetime
from urllib.parse import quote as enc

from .guard import LoginConnection, ReadConnection, Refused

MAX_ANSWER = 20 * 1024 * 1024
AGENT = {"X-Kite-Version": "3", "User-Agent": "local-reader"}


class KiteError(RuntimeError):
    """kind: login (log in again) | plan (not in the plan) | busy | network | answer (this one request failed)"""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


def _ask(con, method: str, target: str, headers: dict, body: bytes | None = None):
    try:
        con.request(method, target, body=body, headers=AGENT | headers)
        r = con.getresponse()
        raw, status = r.read(MAX_ANSWER + 1), r.status
    except Refused:
        raise
    except Exception as e:
        raise KiteError("network", f"Could not reach Zerodha ({e.__class__.__name__})") from None      # no request details
    finally:
        con.close()
    try:
        answer = json.loads(raw) if len(raw) <= MAX_ANSWER else None
    except ValueError:
        answer = None
    if not isinstance(answer, dict):
        answer = {}
    if status == 200 and answer.get("status") == "success":
        return answer.get("data")
    kind = str(answer.get("error_type") or "")
    if kind == "TokenException" or status == 401:
        raise KiteError("login", "Zerodha ended the session")
    if status == 403:
        raise KiteError("plan", "Zerodha refused this data. Check that your Kite app is on the Connect plan")
    if status == 429:
        raise KiteError("busy", "Zerodha asked the app to slow down")
    if status >= 500:
        raise KiteError("network", f"Zerodha has a problem right now (code {status})")
    raise KiteError("answer", f"Zerodha did not accept the request (code {status})")


def exchange(api_key: str, api_secret: str, request_token: str, connect=LoginConnection) -> str:
    """Last step of the owner's login: swap the one-time token for today's access token."""
    check = hashlib.sha256((api_key + request_token + api_secret).encode()).hexdigest()
    data = _ask(connect(), "POST", "/session/token", {"Content-Type": "application/x-www-form-urlencoded"},
                f"api_key={api_key}&request_token={request_token}&checksum={check}".encode())
    token = (data or {}).get("access_token")
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9]{8,256}", token):
        raise KiteError("answer", "Zerodha's answer had no usable session")
    return token


def number(x) -> float | None:
    """A positive, finite price, or nothing."""
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and x > 0 else None


class KiteClient:
    GAP = {"quote": 1.1, "history": 0.4, "other": 0.2}   # Zerodha allows 1, 3 and 10 requests a second

    def __init__(self, api_key: str, access_token: str, connect=ReadConnection, sleep=time.sleep):
        self._auth, self._connect, self._sleep = f"token {api_key}:{access_token}", connect, sleep
        self._last: dict[str, float] = {}

    def __repr__(self):
        return "KiteClient(***)"

    def _get(self, kind: str, target: str):
        wait = self._last.get(kind, -9.0) + self.GAP[kind] - time.monotonic()
        if wait > 0:
            self._sleep(wait)
        self._last[kind] = time.monotonic()
        return _ask(self._connect(), "GET", target, {"Authorization": self._auth})

    def holdings(self) -> list[dict]:
        data = self._get("other", "/portfolio/holdings")
        if not isinstance(data, list):
            raise KiteError("answer", "Zerodha's holdings could not be read")
        return [h for h in data if isinstance(h, dict)]

    def quotes(self, names: list[str]) -> dict[str, dict]:
        """Names are NSE symbols, or BSE ones written as BSE:ABC."""
        full = lambda n: n if n.startswith("BSE:") else "NSE:" + n
        out = {}
        for i in range(0, len(names), 200):
            part = names[i:i + 200]
            data = self._get("quote", "/quote?" + "&".join("i=" + enc(full(n), safe=":") for n in part))
            if not isinstance(data, dict):
                raise KiteError("answer", "Zerodha's prices could not be read")
            for n in part:
                q = data.get(full(n))
                if isinstance(q, dict):
                    out[n] = q
        return out

    def candles(self, token: int, step: str, start: datetime, end: datetime) -> list[tuple]:
        """step: minute | day. Each row: start time, open, high, low, close, volume."""
        t = lambda d: enc(d.strftime("%Y-%m-%d %H:%M:%S"), safe=":")
        data = self._get("history", f"/instruments/historical/{int(token)}/{step}?from={t(start)}&to={t(end)}")
        rows = []
        for c in (data or {}).get("candles") or []:
            try:
                at, prices = datetime.strptime(c[0], "%Y-%m-%dT%H:%M:%S%z"), [number(x) for x in c[1:5]]
                if None not in prices:
                    rows.append((at, *prices, int(c[5])))
            except (TypeError, ValueError, IndexError):
                continue                                 # a damaged row is left out, never guessed
        return sorted(rows)
