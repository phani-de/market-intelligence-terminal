"""Public Telegram channels through the web preview, t.me/s/<channel>.

No account, no API key. The preview shows the latest ~20 posts; `?before=<id>`
pages back. Polling every 30-60 s per channel is fine for a handful of
channels. For lower latency (push, seconds) or private channels, use a
Telegram user client (Telethon/Pyrogram with your own api_id), see README.
"""
from __future__ import annotations

import re
from datetime import datetime

from bs4 import BeautifulSoup

from ..http import PoliteSession, USING_CURL_CFFI
from ..models import Item, to_ist

BASE = "https://t.me/s/{}"
_session: PoliteSession | None = None


class TelegramUnreachable(RuntimeError):
    """t.me answered with an SSL error or a reset connection (often a network/ISP block)."""


UNREACHABLE_HINT = ("t.me could not be reached from Python ({err}). If t.me opens in your browser, your network "
                    "is likely filtering non-browser connections. {fix}Try another network or a trusted proxy "
                    "(MIT_PROXY), or use read-only account mode (see README and SECURITY.md).")
FIX_CFFI = "Install curl_cffi (pip install curl_cffi) so Python connects like Chrome. "


def _sess() -> PoliteSession:
    global _session
    if _session is None:
        _session = PoliteSession(min_interval=1.0)
    return _session


def fetch_html(channel: str, before: int | None = None) -> str:
    url = BASE.format(channel) + (f"?before={before}" if before else "")
    try:
        r = _sess().get(url, headers={"Accept": "text/html", "Accept-Language": "en"}, retries=2)
    except Exception as e:                       # requests/curl_cffi raise different classes
        name = e.__class__.__name__
        text = str(e)
        if any(k in (name + text) for k in ("SSL", "Reset", "10054", "Connection", "curl: (35)", "curl: (56)")):
            fix = "" if USING_CURL_CFFI else FIX_CFFI
            raise TelegramUnreachable(UNREACHABLE_HINT.format(err=f"{name}: {text[:100]}", fix=fix)) from e
        raise
    return r.text


def _text(el) -> str:
    if el is None:
        return ""
    for br in el.find_all("br"):
        br.replace_with("\n")
    return re.sub(r"[ \t]+", " ", el.get_text()).strip()


def parse(html: str, channel: str) -> list[Item]:
    soup = BeautifulSoup(html, "lxml")
    items = []
    for msg in soup.select("div.tgme_widget_message[data-post]"):
        post = msg["data-post"]                       # "channel/12345"
        pid = post.rsplit("/", 1)[-1]
        body = _text(msg.select_one("div.tgme_widget_message_text"))
        prev_title = _text(msg.select_one(".link_preview_title"))
        prev_desc = _text(msg.select_one(".link_preview_description"))
        tm = msg.select_one("time[datetime]")
        if not tm or not (body or prev_title):
            continue
        t = to_ist(datetime.fromisoformat(tm["datetime"]))
        lines = [l.strip() for l in (body or prev_title).split("\n") if l.strip()]
        first_line = lines[0] if lines else ""
        if first_line.endswith(":") and len(lines) > 1:     # "VEDANTA:" then the news on the next line
            first_line = f"{first_line} {lines[1]}"
        rest = "\n".join(x for x in (body, prev_desc) if x)
        link_el = msg.select_one("a.tgme_widget_message_link_preview")
        items.append(Item(
            source=f"telegram:{channel}",
            source_id=pid,
            time_ist=t,
            headline=first_line[:300],
            text=rest,
            link=f"https://t.me/{post}",
            extra={"article": link_el["href"] if link_el and link_el.has_attr("href") else ""},
        ))
    return items


def fetch(channel: str, pages: int = 1) -> list[Item]:
    out, before = [], None
    for _ in range(pages):
        batch = parse(fetch_html(channel, before), channel)
        if not batch:
            break
        out.extend(batch)
        before = min(int(i.source_id) for i in batch)
    return out
