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

Telethon's own habit of fetching the account's profile and pending updates
(which can hold private messages) on connect and login is switched off.
"""
from __future__ import annotations

import importlib
from typing import Iterable

READER_REQUESTS = frozenset({"GetHistoryRequest", "GetStateRequest", "GetConfigRequest"})
LOGIN_REQUESTS = frozenset({"SendCodeRequest", "SignInRequest", "GetPasswordRequest", "CheckPasswordRequest",
                            "GetStateRequest", "GetConfigRequest"})
PIN_REQUESTS = frozenset({"ResolveUsernameRequest", "GetStateRequest", "GetConfigRequest"})

# Where Telethon defines each request. Nothing outside this table can ever be allowed.
_MODULES = {
    "GetHistoryRequest": "messages", "GetStateRequest": "updates", "GetConfigRequest": "help",
    "SendCodeRequest": "auth", "SignInRequest": "auth", "CheckPasswordRequest": "auth",
    "GetPasswordRequest": "account", "ResolveUsernameRequest": "contacts",
}
MAX_HISTORY = 100


class BlockedRequest(PermissionError):
    pass


def _refuse(what: str):
    raise BlockedRequest(f"Telegram request {what} is blocked: this app may only read allowlisted channels")


class Policy:
    """What one client may send. Fixed when the client is created."""
    __slots__ = ("_classes", "_channels", "_usernames")

    def __init__(self, allowed: Iterable[str], channels: Iterable[tuple[int, int]] = (), usernames: Iterable[str] = ()):
        unknown = set(allowed) - set(_MODULES)
        if unknown:
            raise BlockedRequest(f"not a permitted request type: {', '.join(sorted(unknown))}")
        classes = {n: getattr(importlib.import_module("telethon.tl.functions." + _MODULES[n]), n) for n in allowed}
        object.__setattr__(self, "_classes", classes)
        object.__setattr__(self, "_channels", frozenset((int(i), int(h)) for i, h in channels))
        object.__setattr__(self, "_usernames", frozenset(u.lower() for u in usernames))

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
            if type(obj) is not fn.InitConnectionRequest or type(obj.query).__name__ != "GetConfigRequest":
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
    policy = Policy(allowed, channels, usernames)

    class GuardedTelegramClient(TelegramClient):
        def __init__(self, *args, **kwargs):
            kwargs["receive_updates"] = False                    # never ask Telegram to push messages
            kwargs["catch_up"] = False
            super().__init__(*args, **kwargs)
            _guarded_queue(policy, self._sender)

        async def _call(self, sender, request, ordered=False, flood_sleep_threshold=None):
            for r in (request if isinstance(request, (list, tuple)) else [request]):
                policy.check(r)
            if sender is not self._sender:
                _refuse("over a second connection")
            return await super()._call(sender, request, ordered=ordered, flood_sleep_threshold=flood_sleep_threshold)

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

        # Extra connections to other data centres would have their own, unguarded queue.
        async def _create_exported_sender(self, dc_id):
            _refuse("over a second connection")

        async def _borrow_exported_sender(self, dc_id):
            _refuse("over a second connection")

        async def _get_cdn_client(self, cdn_redirect):
            _refuse("over a second connection")

    return GuardedTelegramClient
