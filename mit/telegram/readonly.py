"""Read-only Telegram account adapter.

This is the ONLY module that talks to Telegram with the user's account while
the app runs. It can do exactly one thing: read new messages from channels on
the local allowlist that were pinned to a channel id, and the images and PDFs
attached to them (ChannelFileReader, approved by the owner on 1 Jan 2027). There is no code here to
send, forward, edit, delete, pin, react, join, leave, change the profile, read
contacts or list chats, and tests/test_telegram_readonly.py fails if any such
call appears in the package.

Layered safeguards (see SECURITY.md):
  1. Minimal code: only connect, is_user_authorized, iter_messages, disconnect.
  2. guard.py: the Telethon client itself refuses everything except reading
     the history of the pinned channels (plus login-state and config checks),
     both when a request is made and again on its bytes before encryption.
  3. A guard object wraps the Telethon client; any other attribute raises
     PermissionError, and iter_messages only accepts pinned allowlisted peers.
  4. Allowlist of channel ids pinned once by the user; no discovery, no
     username lookups at run time.
  5. Fail closed: a message whose channel id isn't the expected allowlisted id,
     or can't be read, is dropped.
  6. No login here: if the session isn't authorised, it stops. It never asks
     for a phone number or code.
  7. Downstream code only gets TgMessage (channel id, username, message id,
     time, text, link), TgFile (the same plus kind, file name and size) and a
     file's bytes: never the client, session or credentials.
"""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Iterable

from .guard import describe_file
from .secure_store import AllowedChannel, Credentials, load_allowlist, load_credentials

log = logging.getLogger("mit.telegram")
logging.getLogger("telethon").setLevel(logging.WARNING)

MAX_TEXT = 4000
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2066-\u2069]")


class NotLoggedIn(RuntimeError):
    pass


class AllowlistError(RuntimeError):
    pass


@dataclass(frozen=True)
class TgMessage:
    """Sanitised message: the only Telegram data that leaves this module."""
    channel_id: int
    channel_username: str
    message_id: int
    time_utc: datetime
    text: str
    link: str


@dataclass(frozen=True)
class TgFile:
    """An image or PDF seen in an allowlisted post. A description only: nothing is downloaded yet."""
    channel_id: int
    channel_username: str
    message_id: int
    time_utc: datetime
    kind: str                   # pdf | image
    name: str
    size: int
    caption: str
    link: str


def sanitise(text: str | None) -> str:
    t = CONTROL.sub("", text or "")
    return t[:MAX_TEXT].strip()


class _ReadOnlyClient:
    """Wraps a Telethon client and exposes only the four calls we need."""
    ALLOWED = frozenset({"connect", "disconnect", "is_user_authorized"})
    __slots__ = ("_c", "_peers")

    def __init__(self, client, allowed_peers: Iterable):
        object.__setattr__(self, "_c", client)
        object.__setattr__(self, "_peers", tuple(allowed_peers))

    def __getattribute__(self, name):            # covers _c too, so the raw client can't be taken out by name
        if name in _ReadOnlyClient.ALLOWED:
            return getattr(object.__getattribute__(self, "_c"), name)
        if name == "iter_messages" or (name.startswith("__") and name.endswith("__")):
            return object.__getattribute__(self, name)
        raise PermissionError(f"Telegram call '{name}' is not allowed by the read-only adapter")

    def __setattr__(self, name, value):
        raise PermissionError("read-only adapter")

    def iter_messages(self, peer, *, limit: int, min_id: int):
        if not any(peer is p for p in object.__getattribute__(self, "_peers")):
            raise PermissionError("iter_messages called with a peer that is not on the pinned allowlist")
        if not (isinstance(limit, int) and 0 < limit <= 100) or not (isinstance(min_id, int) and min_id >= 0):
            raise PermissionError("iter_messages arguments out of range")
        return object.__getattribute__(self, "_c").iter_messages(peer, limit=limit, min_id=min_id)


class _FileClient(_ReadOnlyClient):
    """Adds one call: the image or PDF of a single post in a pinned channel."""
    __slots__ = ()

    def __getattribute__(self, name):
        if name == "post_file":
            return object.__getattribute__(self, name)
        return super().__getattribute__(name)

    async def post_file(self, peer, channel_id: int, message_id: int) -> bytes | None:
        if not any(peer is p for p in object.__getattribute__(self, "_peers")):
            raise PermissionError("post_file called with a peer that is not on the pinned allowlist")
        if not isinstance(message_id, int) or message_id <= 0:
            raise PermissionError("post_file arguments out of range")
        raw = object.__getattribute__(self, "_c")
        async for msg in raw.iter_messages(peer, limit=1, offset_id=message_id + 1):       # a fresh look at that one post
            if getattr(msg, "id", None) != message_id or _message_channel_id(msg) != channel_id:
                return None                                                                 # deleted, or not ours
        return await raw.read_post_file(channel_id, message_id)


def _real_client(creds: Credentials, channels: Iterable[AllowedChannel] = (), files: bool = False):
    from telethon.sessions import StringSession
    from .guard import FILE_REQUESTS, READER_REQUESTS, guarded_client_class
    pinned = [(c.id, c.access_hash) for c in channels if c.pinned]
    cls = guarded_client_class(FILE_REQUESTS if files else READER_REQUESTS, channels=pinned)      # no channels: nothing can be read
    return cls(StringSession(creds.session), creds.api_id, creds.api_hash,
               receive_updates=False, catch_up=False)


def _real_peer(ch: AllowedChannel):
    from telethon.tl.types import InputPeerChannel
    return InputPeerChannel(ch.id, ch.access_hash)


def _message_channel_id(msg) -> int | None:
    peer = getattr(msg, "peer_id", None)
    cid = getattr(peer, "channel_id", None)
    return cid if isinstance(cid, int) else None


class ReadOnlyTelegramReader:
    """fetch_new() -> list[TgMessage] from pinned allowlisted channels only."""

    def __init__(self, allowlist: list[AllowedChannel] | None = None,
                 creds_loader: Callable[[], Credentials] = load_credentials,
                 client_factory: Callable[[Credentials], object] | None = None,
                 peer_factory: Callable[[AllowedChannel], object] = _real_peer,
                 first_run_limit: int = 20):
        chans = load_allowlist() if allowlist is None else list(allowlist)
        unpinned = [c.username for c in chans if not c.pinned]
        if unpinned:
            log.warning("ignoring channels not pinned yet (run telegram_login pin): %s", ", ".join(unpinned))
        self.channels = [c for c in chans if c.pinned]
        if not self.channels:
            raise AllowlistError("No pinned channels on the allowlist. Add some with "
                                 "python -m mit.telegram.login allow <username> and then pin.")
        self._creds_loader = creds_loader
        self._client_factory = client_factory or (lambda creds: _real_client(creds, self.channels))
        self._peer_factory = peer_factory
        self._first = first_run_limit
        self._last_id: dict[int, int] = {}
        self.health: dict[str, dict] = {}
        self.files: list[TgFile] = []                    # images and PDFs seen in the latest fetch

    def fetch_new(self) -> list[TgMessage]:
        return asyncio.run(self._fetch())

    async def _fetch(self) -> list[TgMessage]:
        creds = self._creds_loader()
        peers = {c.id: self._peer_factory(c) for c in self.channels}
        client = _ReadOnlyClient(self._client_factory(creds), peers.values())
        del creds
        out: list[TgMessage] = []
        self.files = []
        await client.connect()
        try:
            if not await client.is_user_authorized():
                raise NotLoggedIn("Telegram session is not authorised. Log in again with "
                                  "python -m mit.telegram.login setup")
            for ch in self.channels:
                key = f"telegram:{ch.username}"
                got = dropped = 0
                try:
                    last = self._last_id.get(ch.id, 0)
                    limit = self._first if last == 0 else 100
                    async for msg in client.iter_messages(peers[ch.id], limit=limit, min_id=last):
                        if _message_channel_id(msg) != ch.id:      # fail closed
                            dropped += 1
                            continue
                        mid, date = getattr(msg, "id", None), getattr(msg, "date", None)
                        if not isinstance(mid, int) or not isinstance(date, datetime):
                            dropped += 1
                            continue
                        self._last_id[ch.id] = max(self._last_id.get(ch.id, 0), mid)
                        text = sanitise(getattr(msg, "message", ""))
                        if date.tzinfo is None:
                            date = date.replace(tzinfo=timezone.utc)
                        f = describe_file(msg)
                        if f:
                            self.files.append(TgFile(ch.id, ch.username, mid, date, f["kind"], sanitise(f["name"])[:200],
                                                     f["size"], text, f"https://t.me/{ch.username}/{mid}"))
                        if not text:
                            continue
                        out.append(TgMessage(ch.id, ch.username, mid, date, text, f"https://t.me/{ch.username}/{mid}"))
                        got += 1
                    if dropped:
                        log.warning("%s: dropped %d message(s) whose channel could not be verified", key, dropped)
                    self.health[key] = {"ok": True, "count": got, "error": ""}
                except PermissionError:
                    raise
                except Exception as e:
                    self.health[key] = {"ok": False, "count": 0, "error": e.__class__.__name__}
                    log.warning("%s: read failed (%s)", key, e.__class__.__name__)
        finally:
            await client.disconnect()
        return out


class ChannelFileReader:
    """Downloads the image or PDF of posts in pinned channels, one short connection per call."""
    TIMEOUT = 180

    def __init__(self, allowlist: list[AllowedChannel] | None = None,
                 creds_loader: Callable[[], Credentials] = load_credentials,
                 client_factory: Callable[[Credentials], object] | None = None,
                 peer_factory: Callable[[AllowedChannel], object] = _real_peer):
        self.channels = {c.username: c for c in (load_allowlist() if allowlist is None else allowlist) if c.pinned}
        if not self.channels:
            raise AllowlistError("No pinned channels on the allowlist.")
        self._creds_loader = creds_loader
        self._client_factory = client_factory or (lambda creds: _real_client(creds, self.channels.values(), files=True))
        self._peer_factory = peer_factory

    def fetch(self, username: str, message_id: int) -> bytes | None:
        ch = self.channels.get(username)
        if ch is None:
            raise PermissionError("that channel is not on the pinned allowlist")
        return asyncio.run(asyncio.wait_for(self._fetch(ch, message_id), self.TIMEOUT))

    async def _fetch(self, ch: AllowedChannel, message_id: int) -> bytes | None:
        creds = self._creds_loader()
        peer = self._peer_factory(ch)
        client = _FileClient(self._client_factory(creds), [peer])
        del creds
        await client.connect()
        try:
            if not await client.is_user_authorized():
                raise NotLoggedIn("Telegram session is not authorised. Log in again with "
                                  "python -m mit.telegram.login setup")
            return await client.post_file(peer, ch.id, message_id)
        finally:
            await client.disconnect()
