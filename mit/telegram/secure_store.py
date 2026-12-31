"""Local, protected storage for Telegram credentials and the channel allowlist.

Where: %LOCALAPPDATA%\\market-intelligence-terminal on Windows, ~/.config/market-intelligence-terminal elsewhere
(override with MIT_HOME). Never inside the git repository: if the
folder resolves to a path inside this repo, every call fails closed.

How: on Windows the credentials file is encrypted with DPAPI (CryptProtectData,
tied to your Windows user account), so a copied file is useless on another
account or PC. On macOS/Linux it is written with mode 0600 (owner-only); it is
not encrypted there.

Nothing in this module logs or prints secret values.
"""
from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
CRED_WIN = "telegram_credentials.dpapi"
CRED_POSIX = "telegram_credentials.json"
ALLOWLIST = "telegram_allowlist.json"


class StoreError(RuntimeError):
    pass


def home() -> Path:
    env = os.getenv("MIT_HOME")
    if env:
        p = Path(env)
    elif sys.platform == "win32":
        p = Path(os.getenv("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "market-intelligence-terminal"
    else:
        p = Path.home() / ".config" / "market-intelligence-terminal"
    p = p.resolve()
    if p == REPO_ROOT or REPO_ROOT in p.parents:
        raise StoreError("Refusing to keep Telegram secrets inside the git repository. "
                         "Set MIT_HOME to a folder outside it.")
    return p


def _ensure_dir() -> Path:
    p = home()
    p.mkdir(parents=True, exist_ok=True)
    if sys.platform != "win32":
        os.chmod(p, 0o700)
    return p


# ---------------------------------------------------------------- Windows DPAPI
def _dpapi(data: bytes, protect: bool) -> bytes:
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(data, len(data))
    blob_in = DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = DATA_BLOB()
    CRYPTPROTECT_UI_FORBIDDEN = 0x1
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    ok = fn(ctypes.byref(blob_in), None, None, None, None, CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(blob_out))
    if not ok:
        raise StoreError("Windows could not " + ("encrypt" if protect else "decrypt") + " the credentials file.")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def _write_private(path: Path, data: bytes):
    tmp = path.with_suffix(path.suffix + ".tmp")
    if sys.platform != "win32":
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
    else:
        tmp.write_bytes(data)
    os.replace(tmp, path)


# ---------------------------------------------------------------- credentials
@dataclass(frozen=True)
class Credentials:
    api_id: int
    api_hash: str
    session: str          # Telethon StringSession

    def __repr__(self):   # never show secrets, even in a traceback or debugger
        return "Credentials(api_id=***, api_hash=***, session=***)"

    __str__ = __repr__


def save_credentials(c: Credentials):
    d = _ensure_dir()
    raw = json.dumps({"api_id": c.api_id, "api_hash": c.api_hash, "session": c.session}).encode()
    if sys.platform == "win32":
        _write_private(d / CRED_WIN, _dpapi(raw, protect=True))
    else:
        _write_private(d / CRED_POSIX, raw)


def load_credentials() -> Credentials:
    d = home()
    try:
        if sys.platform == "win32":
            raw = _dpapi((d / CRED_WIN).read_bytes(), protect=False)
        else:
            raw = (d / CRED_POSIX).read_bytes()
    except FileNotFoundError:
        raise StoreError("Not logged in. Run: python -m mit.telegram.login setup") from None
    j = json.loads(raw)
    return Credentials(int(j["api_id"]), j["api_hash"], j["session"])


def delete_credentials() -> bool:
    gone = False
    for name in (CRED_WIN, CRED_POSIX):
        p = home() / name
        if p.exists():
            p.unlink()
            gone = True
    return gone


# ---------------------------------------------------------------- allowlist
@dataclass(frozen=True)
class AllowedChannel:
    username: str
    id: int | None = None           # pinned channel id (None until `pin` runs)
    access_hash: int | None = None
    title: str = ""

    @property
    def pinned(self) -> bool:
        return self.id is not None and self.access_hash is not None


def load_allowlist() -> list[AllowedChannel]:
    p = home() / ALLOWLIST
    if not p.exists():
        return []
    j = json.loads(p.read_text(encoding="utf-8"))
    out = []
    for c in j.get("channels", []):
        out.append(AllowedChannel(str(c["username"]).lstrip("@").lower(),
                                  int(c["id"]) if c.get("id") is not None else None,
                                  int(c["access_hash"]) if c.get("access_hash") is not None else None,
                                  str(c.get("title", ""))))
    return out


def save_allowlist(chans: list[AllowedChannel]):
    d = _ensure_dir()
    j = {"channels": [{"username": c.username, "id": c.id, "access_hash": c.access_hash, "title": c.title}
                      for c in chans]}
    _write_private(d / ALLOWLIST, json.dumps(j, indent=2).encode("utf-8"))
