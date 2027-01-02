"""Connect the dashboard to your own Zerodha Kite, read-only. Run it yourself, on your own PC.

  python -m mit.kite.connect setup     # once: save your Kite Connect API key and secret (hidden typing)
  python -m mit.kite.connect login     # every morning: opens Zerodha's login page in your browser
  python -m mit.kite.connect status    # is today's login still good?
  python -m mit.kite.connect forget    # delete the saved key, secret and session

Redirect URL to enter at developers.kite.trade:  http://127.0.0.1:8077/kite

You type your Kite password and OTP only on Zerodha's own page. This tool never sees them.
Leave the static IP setting at Zerodha empty: this app never places orders.
"""
from __future__ import annotations

import argparse
import getpass
import hmac
import re
import secrets
import sys
import time
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, quote, urlsplit

from ..models import IST
from . import store
from .client import KiteError, exchange

PORT = 8077
REDIRECT = f"http://127.0.0.1:{PORT}/kite"
KEY = re.compile(r"[A-Za-z0-9]{6,64}")
TOKEN = re.compile(r"[A-Za-z0-9]{6,128}")
PAGE = """<!doctype html><meta charset="utf-8"><title>Kite login</title>
<body style="font:16px system-ui;background:#080b10;color:#d9e1ea;padding:60px;text-align:center"><p>{}</p>"""


def login_url(api_key: str, state: str) -> str:
    return f"https://kite.zerodha.com/connect/login?v=3&api_key={api_key}&redirect_params={quote('state=' + state, safe='')}"


class _Return(BaseHTTPRequestHandler):
    """Receives the one page load with which Zerodha sends the browser back."""

    def do_GET(self):
        u = urlsplit(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        ok = (self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}" and u.path == "/kite"
              and hmac.compare_digest(q.get("state", "").encode(), self.server.state.encode())
              and TOKEN.fullmatch(q.get("request_token", "")))
        if ok and q.get("status") == "success":
            self.server.token = q["request_token"]
            text = "Zerodha login received. Go back to the terminal window; you can close this tab."
        else:
            text = "This is not the login this tool is waiting for. Nothing was saved."
        body = PAGE.format(text).encode()
        self.send_response(200 if ok else 400)
        for k, v in (("Content-Type", "text/html; charset=utf-8"), ("Content-Length", str(len(body))),
                     ("Referrer-Policy", "no-referrer"), ("Cache-Control", "no-store")):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass                                             # the address holds the one-time login token


def wait_for_login(state: str, opened, port: int = PORT, seconds: int = 300) -> str | None:
    """Listen on this computer only, until Zerodha sends the browser back or the time is up."""
    with HTTPServer(("127.0.0.1", port), _Return) as srv:
        srv.state, srv.token, srv.timeout = state, None, 1
        opened()
        end = time.monotonic() + seconds
        while srv.token is None and time.monotonic() < end:
            srv.handle_request()
        return srv.token


def _setup():
    print(f"At developers.kite.trade your app's redirect URL must be exactly:  {REDIRECT}")
    print("Leave the static IP setting empty. What you type below stays hidden.")
    key = getpass.getpass("API key: ").strip()
    hidden = getpass.getpass("API secret: ").strip()
    if not KEY.fullmatch(key) or not KEY.fullmatch(hidden):
        sys.exit("That doesn't look like a Kite API key and secret (letters and numbers only). Nothing was saved.")
    store.save_app(store.App(key, hidden))
    print("Saved, encrypted for your Windows user. Now run:  python -m mit.kite.connect login")


def _login():
    app = store.load_app()
    if app is None:
        sys.exit("Run this first:  python -m mit.kite.connect setup")
    state = secrets.token_urlsafe(24)
    print("Opening Zerodha's login page in your browser. Waiting up to 5 minutes...")
    try:
        got = wait_for_login(state, lambda: webbrowser.open(login_url(app.api_key, state)))
    except OSError:
        sys.exit(f"Port {PORT} is in use. Close the other login window and try again.")
    if got is None:
        sys.exit("No login arrived. Check that the redirect URL of your Kite app is exactly " + REDIRECT)
    try:
        access = exchange(app.api_key, app.api_secret, got)
    except KiteError as e:
        sys.exit(f"Login failed: {e}. Check the API secret (run setup again), then retry.")
    store.save_session(store.Session(app.api_key, access, datetime.now(IST)))
    print("Logged in until 6 AM tomorrow. A running dashboard picks it up within a minute.")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="mit.kite.connect")
    ap.add_argument("cmd", choices=["setup", "login", "status", "forget"])
    cmd = ap.parse_args(argv).cmd
    if cmd == "setup":
        _setup()
    elif cmd == "login":
        _login()
    elif cmd == "status":
        now = store.load_session()
        good = now is not None and datetime.now(IST) < now.ends
        print("Logged in until 6 AM." if good else "Not logged in. Run:  python -m mit.kite.connect login"
              if store.has_app() else "Not set up. Run:  python -m mit.kite.connect setup")
    else:
        print("Deleted the saved key and session." if store.forget() else "Nothing was saved.")
        print("To cut access at Zerodha too, delete the app at developers.kite.trade.")


if __name__ == "__main__":
    main()
