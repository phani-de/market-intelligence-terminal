"""Request-level guard inside the Telegram client.

Every request Telethon sends through `client(...)` passes `_call`. The guarded
client class refuses any request type that is not on a short allowlist, before
anything leaves the computer. This is independent of the wrapper in
readonly.py: even code that got hold of the raw client could not send a
message, join a channel, mark anything as read or touch contacts.

Run-time reader allowlist (reading channel history only):
    GetHistoryRequest   read messages of one allowlisted channel
    GetStateRequest     Telethon's "am I logged in?" check
    GetConfigRequest    Telegram data-centre configuration
Login tool allowlist adds the sign-in steps and one username lookup for pinning.
"""
from __future__ import annotations

READER_REQUESTS = frozenset({"GetHistoryRequest", "GetStateRequest", "GetConfigRequest"})
LOGIN_REQUESTS = READER_REQUESTS | frozenset({
    "SendCodeRequest", "SignInRequest", "GetPasswordRequest", "CheckPasswordRequest",
    "ResolveUsernameRequest", "GetUsersRequest", "GetFullUserRequest",
})


class BlockedRequest(PermissionError):
    pass


def _names(request) -> list[str]:
    reqs = list(request) if isinstance(request, (list, tuple)) else [request]
    return [type(r).__name__ for r in reqs]


def check(request, allowed: frozenset) -> None:
    bad = [n for n in _names(request) if n not in allowed]
    if bad:
        raise BlockedRequest(f"Telegram request {', '.join(bad)} is blocked: this app may only read allowlisted channels")


def guarded_client_class(allowed: frozenset):
    """A TelegramClient subclass whose every request is checked against `allowed`."""
    from telethon import TelegramClient

    class GuardedTelegramClient(TelegramClient):
        _ALLOWED = allowed

        async def _call(self, sender, request, ordered=False, flood_sleep_threshold=None):
            check(request, self._ALLOWED)
            return await super()._call(sender, request, ordered=ordered, flood_sleep_threshold=flood_sleep_threshold)

    return GuardedTelegramClient
