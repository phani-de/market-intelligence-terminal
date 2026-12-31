"""One-time setup for the read-only Telegram account mode. Run it yourself, on your own PC.

  python -m mit.telegram.login setup            # log in (api_id, api_hash, phone, code)
  python -m mit.telegram.login allow NAME ...   # add channel usernames to the allowlist
  python -m mit.telegram.login pin              # resolve new names once, confirm, pin to ids
  python -m mit.telegram.login show             # list the allowlist
  python -m mit.telegram.login remove NAME      # take a channel off the allowlist
  python -m mit.telegram.login forget           # delete the local credentials file

What this tool does with your account: `setup` asks Telegram for a login code
and signs in (it never creates an account; an unknown number stops). `pin`
looks up each username you added (a public read) and accepts it only if it is
a broadcast channel, after you confirm its title. Nothing else. Secrets are
typed with hidden input, never printed or logged, and saved only by
secure_store (DPAPI-encrypted on Windows), outside the repository.
"""
from __future__ import annotations

import argparse
import asyncio
import getpass
import logging
import re

from . import secure_store as st

logging.getLogger("telethon").setLevel(logging.WARNING)
USERNAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")


def _client(api_id: int, api_hash: str, session: str = "", lookup: list[str] | None = None):
    """Without `lookup`: sign-in steps only. With it: only looks up those usernames. Neither can read messages."""
    from telethon.sessions import StringSession
    from .guard import LOGIN_REQUESTS, PIN_REQUESTS, guarded_client_class
    if lookup is None:
        cls = guarded_client_class(LOGIN_REQUESTS)
    else:
        cls = guarded_client_class(PIN_REQUESTS, usernames=lookup)
    return cls(StringSession(session), api_id, api_hash, receive_updates=False, catch_up=False)


async def _setup():
    from telethon import errors
    print("Get api_id and api_hash at https://my.telegram.org > API development tools.")
    api_id = int(input("api_id: ").strip())
    api_hash = getpass.getpass("api_hash (hidden): ").strip()
    phone = getpass.getpass("Phone number with country code, e.g. +91... (hidden): ").strip()
    client = _client(api_id, api_hash)
    await client.connect()
    try:
        sent = await client.send_code_request(phone)
        code = getpass.getpass("Login code Telegram sent you (hidden): ").strip()
        try:
            await client.sign_in(phone=phone, code=code, phone_code_hash=sent.phone_code_hash)
        except errors.SessionPasswordNeededError:
            pw = getpass.getpass("Two-step verification password (hidden): ")
            await client.sign_in(password=pw)
            del pw
        except errors.PhoneNumberUnoccupiedError:
            print("No Telegram account uses that number. This tool never creates accounts. Stopped.")
            return
        session = client.session.save()
    finally:
        await client.disconnect()
        del phone
    st.save_credentials(st.Credentials(api_id, api_hash, session))
    print(f"Logged in. Credentials saved (protected) in {st.home()}")


async def _pin():
    from telethon.tl.types import Channel
    chans = st.load_allowlist()
    todo = [c for c in chans if not c.pinned]
    if not todo:
        print("Nothing to pin.")
        return
    creds = st.load_credentials()
    client = _client(creds.api_id, creds.api_hash, creds.session, lookup=[c.username for c in todo])
    del creds
    await client.connect()
    try:
        if not await client.is_user_authorized():
            print("Not logged in. Run setup first.")
            return
        done = {c.username: c for c in chans if c.pinned}
        for c in todo:
            try:
                ent = await client.get_entity(c.username)
            except Exception as e:
                print(f"@{c.username}: could not resolve ({e.__class__.__name__}); left unpinned.")
                continue
            if not isinstance(ent, Channel) or not getattr(ent, "broadcast", False) or getattr(ent, "megagroup", False):
                print(f"@{c.username}: not a broadcast channel (group or user); refused.")
                continue
            ans = input(f"@{c.username} is the channel '{ent.title}' (id {ent.id}). Allow it? [y/N] ").strip().lower()
            if ans != "y":
                print("  skipped")
                continue
            done[c.username] = st.AllowedChannel(c.username, ent.id, ent.access_hash, ent.title)
            print("  pinned")
    finally:
        await client.disconnect()
    st.save_allowlist([done.get(c.username, c) for c in chans])


def main(argv=None):
    ap = argparse.ArgumentParser(prog="mit.telegram.login")
    ap.add_argument("cmd", choices=["setup", "allow", "pin", "show", "remove", "forget"])
    ap.add_argument("names", nargs="*")
    a = ap.parse_args(argv)
    if a.cmd == "setup":
        asyncio.run(_setup())
    elif a.cmd == "pin":
        asyncio.run(_pin())
    elif a.cmd == "allow":
        chans = st.load_allowlist()
        have = {c.username for c in chans}
        for n in a.names:
            n = n.strip().lstrip("@").removeprefix("https://t.me/").removeprefix("s/").lower()
            if not USERNAME.match(n):
                print(f"'{n}' is not a valid channel username; skipped.")
                continue
            if n not in have:
                chans.append(st.AllowedChannel(n))
                have.add(n)
        st.save_allowlist(chans)
        print("Added. Run `pin` to confirm and pin them.")
    elif a.cmd == "remove":
        drop = {n.lstrip("@").lower() for n in a.names}
        st.save_allowlist([c for c in st.load_allowlist() if c.username not in drop])
        print("Removed.")
    elif a.cmd == "show":
        for c in st.load_allowlist():
            print(f"@{c.username:<32} {'pinned id ' + str(c.id) if c.pinned else 'NOT pinned'}  {c.title}")
    elif a.cmd == "forget":
        print("Deleted local credentials." if st.delete_credentials() else "No credentials found.")
        print("To end the session on Telegram's side too: Telegram app > Settings > Devices > terminate it.")


if __name__ == "__main__":
    main()
