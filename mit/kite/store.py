"""Kite key and daily session, kept outside the repository and encrypted for this Windows user.

Uses the same protected folder and encryption as the Telegram credentials, in separate files.
The dashboard only ever opens the session file, which does not contain the API secret.
"""
from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta

from ..models import IST
from ..telegram import secure_store as box

EXT = ".dpapi" if sys.platform == "win32" else ".json"
APP, SESSION = "kite_app" + EXT, "kite_session" + EXT


@dataclass(frozen=True)
class App:
    api_key: str
    api_secret: str

    def __repr__(self):
        return "App(***)"


@dataclass(frozen=True)
class Session:
    api_key: str
    access_token: str
    login_at: datetime

    def __repr__(self):
        return "Session(***)"

    @property
    def ends(self) -> datetime:
        """Zerodha ends every session at 6 AM on the next day (kite.trade/docs/connect/v3/user)."""
        t = self.login_at.astimezone(IST)
        six = t.replace(hour=6, minute=0, second=0, microsecond=0)
        return six if t < six else six + timedelta(days=1)


def _save(name: str, values: dict):
    raw = json.dumps(values).encode()
    box._write_private(box._ensure_dir() / name, box._dpapi(raw, protect=True) if sys.platform == "win32" else raw)


def _load(name: str) -> dict | None:
    try:
        raw = (box.home() / name).read_bytes()
    except FileNotFoundError:
        return None
    return json.loads(box._dpapi(raw, protect=False) if sys.platform == "win32" else raw)


def save_app(a: App):
    _save(APP, {"api_key": a.api_key, "api_secret": a.api_secret})


def load_app() -> App | None:
    v = _load(APP)
    return App(v["api_key"], v["api_secret"]) if v else None


def has_app() -> bool:
    return (box.home() / APP).exists()


def save_session(s: Session):
    _save(SESSION, {"api_key": s.api_key, "access_token": s.access_token, "login_at": s.login_at.isoformat()})


def load_session() -> Session | None:
    v = _load(SESSION)
    return Session(v["api_key"], v["access_token"], datetime.fromisoformat(v["login_at"])) if v else None


def session_mark() -> int:
    """Changes when the owner logs in again, so a running dashboard notices without a restart."""
    try:
        return (box.home() / SESSION).stat().st_mtime_ns
    except FileNotFoundError:
        return 0


def forget() -> bool:
    gone = False
    for name in (APP, SESSION):
        p = box.home() / name
        if p.exists():
            p.unlink()
            gone = True
    return gone
