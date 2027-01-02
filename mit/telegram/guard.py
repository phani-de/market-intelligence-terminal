"""Request-level guard inside the Telegram client.

Two independent checks, both refusing by default:

  1. `_call`: every request made through the client is checked before Telethon
     touches it.
  2. The outgoing queue: Telethon puts every message for an established
     session in one queue, already turned into bytes, just before encryption.
     The guarded queue decodes those bytes again and judges what would really
     be sent. Code that skips `_call`, wraps a request in another one, fakes a
     class name or changes a request after it was checked is still refused.
     (Below this point the data is encrypted and can no longer be inspected.)

History may be read only from the pinned channels given when the client is
created: a private chat, group, the account itself or an unpinned channel is
refused, and with no channels given nothing can be read.

Allowed requests, by purpose:
    reader   GetHistoryRequest (pinned channels only), GetStateRequest
             ("am I logged in?"), GetConfigRequest (data-centre addresses)
    sign-in  the code and password steps, GetStateRequest, GetConfigRequest
    pinning  ResolveUsernameRequest (only names the owner added),
             GetStateRequest, GetConfigRequest
    files    what the reader may do, plus GetFileRequest for an image or PDF
             attached to a post just read from a pinned channel, and
             ExportAuthorizationRequest for a data centre holding such a file

Telegram keeps many files in other data centres. The files client may open a
second connection there; it has its own guarded queue, which passes only the
import of the login just exported for it and GetFileRequest for the same files.
The guard itself decides which files qualify, from Telegram's answer to a
history request it allowed. No other code can add one.

Telethon's own habit of fetching the account's profile and pending updates
(which can hold private messages) on connect and login is switched off.
"""
from __future__ import annotations

import copy
import importlib
from typing import Iterable

READER_REQUESTS = frozenset({"GetHistoryRequest", "GetStateRequest", "GetConfigRequest"})
LOGIN_REQUESTS = frozenset({"SendCodeRequest", "SignInRequest", "GetPasswordRequest", "CheckPasswordRequest",
                            "GetStateRequest", "GetConfigRequest"})
PIN_REQUESTS = frozenset({"ResolveUsernameRequest", "GetStateRequest", "GetConfigRequest"})
FILE_REQUESTS = READER_REQUESTS | {"GetFileRequest", "ExportAuthorizationRequest"}
FILE_CONNECTION_REQUESTS = frozenset({"ImportAuthorizationRequest", "GetFileRequest"})

# Where Telethon defines each request. Nothing outside this table can ever be allowed.
_MODULES = {
    "GetHistoryRequest": "messages", "GetStateRequest": "updates", "GetConfigRequest": "help",
    "SendCodeRequest": "auth", "SignInRequest": "auth", "CheckPasswordRequest": "auth",
    "GetPasswordRequest": "account", "ResolveUsernameRequest": "contacts",
    "GetFileRequest": "upload", "ExportAuthorizationRequest": "auth", "ImportAuthorizationRequest": "auth",
}
MAX_HISTORY = 100
CHUNK = 512 * 1024
MAX_FILE = {"pdf": 25 * 1024 * 1024, "image": 10 * 1024 * 1024}


class BlockedRequest(PermissionError):
    pass


def _refuse(what: str):
    raise BlockedRequest(f"Telegram request {what} is blocked: this app may only read allowlisted channels")


def describe_file(message) -> dict | None:
    """The image or PDF attached to a Telegram message, or None. Reads the message only; downloads nothing."""
    from telethon.tl import types
    media = getattr(message, "media", None)
    if type(media) is types.MessageMediaDocument and type(media.document) is types.Document:
        d = media.document
        name = next((a.file_name for a in d.attributes if type(a) is types.DocumentAttributeFilename), "") or ""
        if d.mime_type == "application/pdf" or (d.mime_type == "application/octet-stream" and name.lower().endswith(".pdf")):
            kind = "pdf"
        elif d.mime_type in ("image/jpeg", "image/png"):
            kind = "image"
        else:
            return None
        return {"kind": kind, "name": name, "size": d.size, "dc": d.dc_id,
                "location": types.InputDocumentFileLocation(d.id, d.access_hash, d.file_reference, "")}
    if type(media) is types.MessageMediaPhoto and type(media.photo) is types.Photo:
        p, sizes = media.photo, []
        for s in p.sizes:
            if type(s) is types.PhotoSize:
                sizes.append((s.size, s.type))
            elif type(s) is types.PhotoSizeProgressive and s.sizes:
                sizes.append((max(s.sizes), s.type))
        if sizes:
            size, thumb = max(sizes)
            return {"kind": "image", "name": "", "size": size, "dc": p.dc_id,
                    "location": types.InputPhotoFileLocation(p.id, p.access_hash, p.file_reference, thumb)}
    return None


class _Files:
    """Files seen in posts of pinned channels: the only ones that may be downloaded."""

    def __init__(self):
        self._by_post: dict[tuple[int, int], dict] = {}
        self._by_location: dict[bytes, dict] = {}
        self._login: bytes | None = None                         # the login export being handed to a second connection

    def note(self, peer, result):
        from telethon.tl import types
        for m in getattr(result, "messages", None) or []:
            if type(m) is not types.Message or type(m.peer_id) is not types.PeerChannel \
                    or m.peer_id.channel_id != peer.channel_id:
                continue
            f = describe_file(m)
            if f and 0 < f["size"] <= MAX_FILE[f["kind"]]:
                self._by_post[(peer.channel_id, m.id)] = f
                self._by_location[bytes(f["location"])] = f

    def get(self, channel_id: int, message_id: int) -> dict | None:
        return self._by_post.get((channel_id, message_id))

    def check(self, request):
        f = self._by_location.get(bytes(request.location))
        if f is None:
            _refuse("GetFileRequest for a file that is not in a post of a pinned channel")
        if request.precise or request.cdn_supported or request.limit != CHUNK \
                or type(request.offset) is not int or request.offset % CHUNK or not 0 <= request.offset <= f["size"]:
            _refuse("GetFileRequest with unexpected options")

    def has_dc(self, dc_id) -> bool:
        return any(f["dc"] == dc_id for f in self._by_post.values())


class Policy:
    """What one client may send. Fixed when the client is created."""
    __slots__ = ("_classes", "_channels", "_usernames", "_files", "_greeting")

    def __init__(self, allowed: Iterable[str], channels: Iterable[tuple[int, int]] = (), usernames: Iterable[str] = (),
                 files: _Files | None = None, greeting: str = "GetConfigRequest"):
        unknown = set(allowed) - set(_MODULES)
        if unknown:
            raise BlockedRequest(f"not a permitted request type: {', '.join(sorted(unknown))}")
        classes = {n: getattr(importlib.import_module("telethon.tl.functions." + _MODULES[n]), n) for n in allowed}
        object.__setattr__(self, "_classes", classes)
        object.__setattr__(self, "_channels", frozenset((int(i), int(h)) for i, h in channels))
        object.__setattr__(self, "_usernames", frozenset(u.lower() for u in usernames))
        object.__setattr__(self, "_files", files or _Files())    # empty: no file can be downloaded
        object.__setattr__(self, "_greeting", greeting)

    def __setattr__(self, name, value):
        raise PermissionError("the request policy can't be changed")

    def check(self, request) -> None:
        """Refuse unless `request` is exactly an allowed Telethon request with allowed targets."""
        name = type(request).__name__
        if self._classes.get(name) is not type(request):         # exact class: no look-alikes or subclasses
            _refuse(name)
        if name == "GetHistoryRequest":
            self._check_history(request)
        elif name == "ResolveUsernameRequest":
            if not isinstance(request.username, str) or request.username.lower() not in self._usernames:
                _refuse("ResolveUsernameRequest for a name that is not on the allowlist")
        elif name == "GetFileRequest":
            self._files.check(request)
        elif name == "ExportAuthorizationRequest":
            if not self._files.has_dc(request.dc_id):
                _refuse("ExportAuthorizationRequest for a data centre that holds no allowed file")
        elif name == "ImportAuthorizationRequest":
            if self._files._login is None or bytes(request) != self._files._login:
                _refuse("ImportAuthorizationRequest for a login this app did not just export")

    def _check_history(self, request) -> None:
        from telethon.tl.types import InputPeerChannel
        peer = request.peer
        if type(peer) is not InputPeerChannel or (peer.channel_id, peer.access_hash) not in self._channels:
            _refuse("GetHistoryRequest for a chat that is not a pinned channel")
        if type(request.limit) is not int or not 0 < request.limit <= MAX_HISTORY:
            _refuse("GetHistoryRequest with an out-of-range limit")

    def check_bytes(self, data) -> None:
        """Judge a serialised message by its bytes, not by the object it came from."""
        from telethon.extensions import BinaryReader
        from telethon.tl import functions as fn, types
        if type(data) is not bytes:
            _refuse("with unreadable content")
        try:
            obj = BinaryReader(data).tgread_object()
            exact = bytes(obj) == data                           # no hidden or trailing content
        except Exception:
            exact = False
        if not exact:
            _refuse("with unreadable content")
        if type(obj) in (types.MsgsAck, types.MsgsStateInfo, fn.PingRequest):
            return                                               # connection upkeep, carries no user action
        layered = type(obj) is fn.InvokeWithLayerRequest
        if layered:
            obj = obj.query
        if type(obj) is not fn.InvokeWithoutUpdatesRequest:      # otherwise Telegram would push private updates
            _refuse(type(obj).__name__ + " without the no-updates wrapper")
        obj = obj.query
        if layered:                                              # Telethon's connection greeting, nothing else
            if type(obj) is not fn.InitConnectionRequest or type(obj.query).__name__ != self._greeting:
                _refuse(type(obj).__name__ + " in a connection greeting")
            obj = obj.query
        self.check(obj)


def check(request, allowed: Iterable[str], channels: Iterable[tuple[int, int]] = (),
          usernames: Iterable[str] = ()) -> None:
    """Check one request or a list of them."""
    policy = Policy(allowed, channels, usernames)
    for r in (request if isinstance(request, (list, tuple)) else [request]):
        policy.check(r)


def _guarded_queue(policy: Policy, sender):
    """Replace the sender's outgoing queue with one that checks everything entering and leaving it."""
    from telethon.extensions.messagepacker import MessagePacker
    from telethon.network.requeststate import RequestState

    def verify(state):
        if type(state) is not RequestState:
            _refuse("in an unknown form")
        policy.check_bytes(state.data)

    class GuardedQueue(MessagePacker):
        def append(self, state):
            verify(state)
            super().append(state)

        def extend(self, states):
            states = list(states)
            for s in states:
                verify(s)
            super().extend(states)

        async def get(self):
            while True:
                if not self._deque:
                    self._ready.clear()
                    await self._ready.wait()
                self._drop_refused()                             # last look, right before encryption
                if self._deque:
                    return await super().get()                   # doesn't pause while the queue has items

        def _drop_refused(self):
            waiting = list(self._deque)
            self._deque.clear()
            for s in waiting:
                try:
                    verify(s)
                except BlockedRequest as e:
                    fut = getattr(s, "future", None)
                    if fut is not None and not fut.done():
                        fut.set_exception(e)
                else:
                    self._deque.append(s)

    sender._send_queue = GuardedQueue(sender._state, loggers=sender._loggers)


def guarded_client_class(allowed: Iterable[str], channels: Iterable[tuple[int, int]] = (),
                         usernames: Iterable[str] = ()):
    """A TelegramClient subclass that can only send what this policy permits."""
    from telethon import TelegramClient
    allowed = frozenset(allowed)
    Policy(allowed, channels, usernames)                         # refuses an unknown request type right away
    may_read_files = "GetFileRequest" in allowed

    class GuardedTelegramClient(TelegramClient):
        def __init__(self, *args, **kwargs):
            kwargs["receive_updates"] = False                    # never ask Telegram to push messages
            kwargs["catch_up"] = False
            super().__init__(*args, **kwargs)
            self._files = _Files()
            self._policy = Policy(allowed, channels, usernames, self._files)
            self._file_senders = {}
            _guarded_queue(self._policy, self._sender)

        async def _call(self, sender, request, ordered=False, flood_sleep_threshold=None):
            for r in (request if isinstance(request, (list, tuple)) else [request]):
                self._policy.check(r)
            if sender is not self._sender:
                _refuse("over a second connection")
            out = await super()._call(sender, request, ordered=ordered, flood_sleep_threshold=flood_sleep_threshold)
            if may_read_files and type(request).__name__ == "GetHistoryRequest":
                self._files.note(request.peer, out)
            return out

        async def read_post_file(self, channel_id: int, message_id: int) -> bytes | None:
            """The image or PDF in a post this client has just read from a pinned channel. None if there is none."""
            from telethon.tl import functions as fn, types
            if not may_read_files:
                _refuse("GetFileRequest")
            f = self._files.get(channel_id, message_id)
            if f is None:
                return None
            data = bytearray()
            while len(data) <= f["size"]:
                req = fn.upload.GetFileRequest(f["location"], len(data), CHUNK)
                if f["dc"] == self.session.dc_id:
                    part = await self(req)
                else:
                    part = await (await self._file_sender(f["dc"])).send(fn.InvokeWithoutUpdatesRequest(req))
                if type(part) is not types.upload.File:
                    raise ValueError("Telegram sent the file in a form this app does not accept")
                data += part.bytes
                if len(part.bytes) < CHUNK:
                    break
            if not data or (f["kind"] == "pdf" and len(data) != f["size"]):    # a photo's announced size is approximate
                raise ValueError("the file arrived incomplete or larger than announced")
            return bytes(data)

        async def _file_sender(self, dc_id):
            """A connection to another data centre that can fetch allowed files and do nothing else."""
            if dc_id in self._file_senders:
                return self._file_senders[dc_id]
            from telethon.network import MTProtoSender
            from telethon.tl import functions as fn
            from telethon.tl.alltlobjects import LAYER
            login = await self(fn.auth.ExportAuthorizationRequest(dc_id))
            give = fn.auth.ImportAuthorizationRequest(id=login.id, bytes=login.bytes)
            dc = await self._get_dc(dc_id)
            sender = MTProtoSender(None, loggers=self._log)
            _guarded_queue(Policy(FILE_CONNECTION_REQUESTS, files=self._files, greeting="ImportAuthorizationRequest"), sender)
            self._file_senders[dc_id] = sender                   # registered first, so disconnect() always closes it
            hello = copy.copy(self._init_request)
            hello.query = give
            self._files._login = bytes(give)
            try:
                await sender.connect(self._connection(dc.ip_address, dc.port, dc.id, loggers=self._log,
                                                      proxy=self._proxy, local_addr=self._local_addr))
                await sender.send(fn.InvokeWithLayerRequest(LAYER, fn.InvokeWithoutUpdatesRequest(hello)))
            except BaseException:
                self._file_senders.pop(dc_id, None)
                await sender.disconnect()
                raise
            finally:
                self._files._login = None
            return sender

        async def disconnect(self):
            for s in list(self._file_senders.values()):
                await s.disconnect()
            self._file_senders.clear()
            await super().disconnect()

        # Telethon calls these by itself on connect, reconnect and login. The originals fetch the
        # account's profile and pending updates; the app needs neither.
        async def get_me(self, input_peer=False):
            return None

        async def _on_login(self, user):
            self._authorized = True
            return user

        async def _update_loop(self):
            while True:                                          # anything pushed anyway is thrown away unread
                await self._updates_queue.get()

        # Telethon's own extra connections have an unguarded queue. Only _file_sender above may open one.
        async def _create_exported_sender(self, dc_id):
            _refuse("over a second connection")

        async def _borrow_exported_sender(self, dc_id):
            _refuse("over a second connection")

        async def _get_cdn_client(self, cdn_redirect):
            _refuse("over a second connection")

    return GuardedTelegramClient
