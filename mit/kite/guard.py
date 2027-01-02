"""The only way out to Zerodha. Everything that is not on the short list below is refused.

A Kite key can place orders and Zerodha offers no read-only key, so the limit has to live here.
The check runs on the bytes themselves, in `send`, immediately before they are encrypted. Code that
skips `client.py` and uses these connections directly meets the same check.

ReadConnection   GET holdings, quotes (NSE, and BSE since 2 Jan 2027, approved by the owner) and candles. Nothing else, and never a request body.
LoginConnection  POST /session/token, the last step of the owner's own login. Nothing else.

Do not add a request here without the owner's explicit approval. Orders, GTTs, alerts, funds,
mutual funds and account settings are never to be added.
"""
from __future__ import annotations

import functools
import http.client
import re
import ssl

HOST = "api.kite.trade"
_SYMBOL = r"(?:NSE|BSE):(?:[A-Z0-9\-]|%20|%26){1,30}"
_TIME = r"\d{4}-\d\d-\d\d%20\d\d:\d\d:\d\d"
READ_TARGET = re.compile(
    r"/portfolio/holdings"
    rf"|/quote\?i={_SYMBOL}(?:&i={_SYMBOL}){{0,199}}"
    rf"|/instruments/historical/\d{{1,10}}/(?:minute|day)\?from={_TIME}&to={_TIME}")
LOGIN_TARGET = re.compile(r"/session/token")
LOGIN_BODY = re.compile(rb"api_key=[A-Za-z0-9]{6,64}&request_token=[A-Za-z0-9]{6,128}&checksum=[0-9a-f]{64}")
HEADERS = {"host", "accept-encoding", "x-kite-version", "user-agent"}


class Refused(PermissionError):
    """The app tried to send something it is not allowed to send. Nothing left the computer."""


@functools.lru_cache(maxsize=1)
def _context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()                   # certificate and host name are always checked
    import certifi
    ctx.load_verify_locations(certifi.where())
    return ctx


class _Guarded(http.client.HTTPSConnection):
    METHOD, TARGET, EXTRA, BODY = "", re.compile(r"(?!)"), set(), None      # the base class can send nothing

    def __init__(self, timeout: float = 20):
        super().__init__(HOST, 443, timeout=timeout, context=_context())
        self._body_due = False

    def set_tunnel(self, *a, **k):
        raise Refused("proxies are not used for Kite")

    def connect(self):
        if (self.host, self.port) != (HOST, 443) or self._tunnel_host:
            raise Refused("only api.kite.trade is allowed")
        super().connect()

    def send(self, data):
        if type(data) is not bytes:
            raise Refused("only plain bytes can be checked")
        if self._body_due:
            self._body_due = False
            if not self.BODY.fullmatch(data):
                raise Refused("unexpected request body")
        else:
            self._check_head(data)
            self._body_due = self.BODY is not None
        super().send(data)

    def _check_head(self, data: bytes):
        head, end, rest = data.partition(b"\r\n\r\n")
        if not end or rest:
            raise Refused("one complete request at a time")
        first, *lines = head.decode("latin-1").split("\r\n")
        parts = first.split(" ")
        if len(parts) != 3 or parts[0] != self.METHOD or parts[2] != "HTTP/1.1" or not self.TARGET.fullmatch(parts[1]):
            raise Refused("this Kite request is not on the allowed list")
        names = []
        for line in lines:
            name, colon, value = line.partition(":")
            names.append(name.lower())
            if not colon or name.lower() not in HEADERS | self.EXTRA:
                raise Refused("this Kite request has a header that is not allowed")
            if name.lower() == "host" and value.strip() != HOST:
                raise Refused("only api.kite.trade is allowed")
        if len(names) != len(set(names)) or "\n" in head.decode("latin-1").replace("\r\n", ""):
            raise Refused("this Kite request is malformed")


class ReadConnection(_Guarded):
    METHOD, TARGET, EXTRA = "GET", READ_TARGET, {"authorization"}


class LoginConnection(_Guarded):
    METHOD, TARGET, EXTRA, BODY = "POST", LOGIN_TARGET, {"content-type", "content-length"}, LOGIN_BODY
