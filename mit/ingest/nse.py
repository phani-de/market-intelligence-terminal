"""NSE corporate announcements (equity).

Live endpoint (tested 31 Dec 2026 from a browser, returns the latest 20 items):
    https://www.nseindia.com/api/corporate-announcements?index=equities
Optional params: from_date=DD-MM-YYYY&to_date=DD-MM-YYYY, symbol=XXX.
Each record carries symbol, sm_name, desc (category), attchmntText (subject),
attchmntFile (PDF), an_dt, seq_id and often voiceSummary, an AI summary of the
PDF that NSE itself publishes. voiceSummary is the richest text we get without
downloading the PDF, so the classifier reads it.

There is also a public RSS feed with less detail:
    https://nsearchives.nseindia.com/content/RSS/Online_announcements.xml
"""
from __future__ import annotations

import json
from datetime import datetime

from ..http import PoliteSession
from ..models import Item, IST

API = "https://www.nseindia.com/api/corporate-announcements"
WARM = "https://www.nseindia.com/companies-listing/corporate-filings-announcements"


def fetch_raw(session: PoliteSession, index: str = "equities", **params) -> list[dict]:
    r = session.get(API, params={"index": index, **params},
                    headers={"Referer": WARM}, warm_url=WARM)
    return r.json()


def parse(records: list[dict]) -> list[Item]:
    items = []
    for rec in records:
        try:
            t = datetime.strptime(rec["an_dt"], "%d-%b-%Y %H:%M:%S").replace(tzinfo=IST)
        except (KeyError, ValueError):
            continue
        subject = (rec.get("attchmntText") or "").strip()
        summary = (rec.get("voiceSummary") or "").strip()
        items.append(Item(
            source="nse",
            source_id=str(rec.get("seq_id") or rec.get("dt")),
            time_ist=t,
            headline=subject or rec.get("desc", ""),
            text=summary,
            link=rec.get("attchmntFile") or "",
            company=rec.get("sm_name", ""),
            symbol=rec.get("symbol", ""),
            category=rec.get("desc", ""),
            extra={"isin": rec.get("sm_isin"), "industry": rec.get("smIndustry")},
        ))
    return items


def fetch(session: PoliteSession | None = None, **params) -> list[Item]:
    session = session or PoliteSession()
    return parse(fetch_raw(session, **params))


def load_fixture(path) -> list[Item]:
    with open(path, encoding="utf-8") as f:
        return parse(json.load(f))
