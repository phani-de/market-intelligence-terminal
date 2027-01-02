"""Command line.

  python -m mit.cli serve --mock         dashboard on mock data (no internet, no Telegram account)
  python -m mit.cli serve --port 8060    use another port if 8050 is taken
  python -m mit.cli serve                live: NSE + public channels you turn on in Settings
  python -m mit.cli refresh-symbols      download NSE's company list (do this once a day)
  python -m mit.cli check-ai             is the local model (Ollama) ready?
  python -m mit.cli once [--mock]        one fetch-and-score pass, printed

Telegram account mode is separate and off by default; see SECURITY.md.
"""
from __future__ import annotations

import argparse
import logging
import socket
import sys
import threading
import webbrowser

from . import config, db


def _terminal(mode: str):
    from .ai.provider import from_settings
    from .service import Terminal
    s = config.load()
    path = s.mock_db_path if mode == "mock" else s.db_path
    con = db.open_db(path)
    return Terminal(s, mode, con, from_settings(s)), s


def port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    """True if something already answers on host:port, or the port can't be bound."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as c:
        c.settimeout(0.5)
        if c.connect_ex((host, port)) == 0:
            return True
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as b:
        try:
            b.bind((host, port))
        except OSError:
            return True
    return False


def main(argv=None):
    ap = argparse.ArgumentParser(prog="mit.cli")
    ap.add_argument("cmd", choices=["serve", "once", "refresh-symbols", "check-ai"])
    ap.add_argument("--mock", action="store_true", help="use mock data and data/mock.db")
    ap.add_argument("--port", type=int, help="dashboard port on 127.0.0.1 (default 8050, or MIT_PORT)")
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    if a.cmd == "refresh-symbols":
        from .http import PoliteSession
        s = config.load()
        r = PoliteSession().get("https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv",
                                headers={"Referer": "https://www.nseindia.com/"})
        s.equity_csv.write_bytes(r.content)
        print(f"Saved {s.equity_csv} ({len(r.content):,} bytes)")
        return
    if a.cmd == "check-ai":
        from .ai.provider import from_settings
        print(from_settings(config.load()).status())
        return
    mode = "mock" if a.mock else "live"
    if a.cmd == "serve":
        port = a.port or config.load().port
        if not 1 <= port <= 65535:
            sys.exit(f"--port must be between 1 and 65535, not {port}")
        if port_in_use(port):
            sys.exit(f"Port {port} is already in use on this computer (another app, or the terminal already "
                     f"running). Pick another port, for example:  python -m mit.cli serve{' --mock' if a.mock else ''} "
                     f"--port {port + 1 if port < 65535 else 8051}")
    term, s = _terminal(mode)
    if a.cmd == "once":
        out = term.cycle()
        print(f"{out['items']} items, {out['stories']} stories touched, {len(out['alerts'])} alerts")
        for al in out["alerts"]:
            print(" ", al)
        return
    import uvicorn
    from .api import create_app
    term.start()
    port = a.port or s.port
    url = f"http://127.0.0.1:{port}"
    print(f"\n  Market Intelligence Terminal ({'MOCK DATA' if mode == 'mock' else 'live'}) at {url}\n")
    if not a.no_browser:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    uvicorn.run(create_app(term), host="127.0.0.1", port=port, log_level="warning",
                timeout_graceful_shutdown=2)         # an open browser tab keeps a live connection: do not wait for it


if __name__ == "__main__":
    main()
