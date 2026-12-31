"""BSE corporate announcements.

Endpoint used by bseindia.com's own announcements page (and by the open-source
BseIndiaApi library):
    https://api.bseindia.com/BseIndiaAPI/api/AnnSubCategoryGetData/w
      ?pageno=1&strCat=-1&strPrevDate=YYYYMMDD&strToDate=YYYYMMDD
      &strScrip=&strSearch=P&strType=C&subcategory=-1
Needs Referer/Origin https://www.bseindia.com. Response: {"Table": [...],
"Table1": [{"ROWCNT": n}]}. Useful fields: NEWSID, SCRIP_CD, SLONGNAME,
NEWSSUB, HEADLINE, CATEGORYNAME, SUBCATNAME, NEWS_DT, DissemDT,
ATTACHMENTNAME, CRITICALNEWS, NSURL.

NOT TESTED LIVE: on 31 Dec 2026 BSE's Akamai front end refused the test
browser (HTTP 403 on every page) and the build machine can't reach it either.
Run `python -m mit.cli probe-bse` from your own machine (an Indian
residential/broadband IP normally works) and adjust field names if needed.
"""
from __future__ import annotations

from datetime import date, datetime

from ..http import PoliteSession
from ..models import Item, IST

API = "https://api.bseindia.com/BseIndiaAPI/api/AnnSubCategoryGetData/w"
HEADERS = {"Referer": "https://www.bseindia.com/corporates/ann.html", "Origin": "https://www.bseindia.com",
           "Sec-Fetch-Site": "same-site", "Sec-Fetch-Mode": "cors", "Sec-Fetch-Dest": "empty"}
WARM = "https://www.bseindia.com/corporates/ann.html"
ATTACH = "https://www.bseindia.com/xml-data/corpfiling/AttachLive/{}"


def fetch_raw(session: PoliteSession, day: date | None = None, page: int = 1) -> dict:
    d = (day or datetime.now(IST).date()).strftime("%Y%m%d")
    params = {"pageno": page, "strCat": "-1", "strPrevDate": d, "strToDate": d,
              "strScrip": "", "strSearch": "P", "strType": "C", "subcategory": "-1"}
    return session.get(API, params=params, headers=HEADERS, warm_url=WARM).json()


def _parse_dt(s: str | None):
    if not s:
        return None
    s = s.split(".")[0]
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%d/%m/%Y %H:%M:%S", "%d %b %Y %H:%M:%S"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=IST)
        except ValueError:
            pass
    return None


def parse(payload: dict) -> list[Item]:
    items = []
    for rec in payload.get("Table", []):
        t = _parse_dt(rec.get("DissemDT")) or _parse_dt(rec.get("NEWS_DT"))
        if not t:
            continue
        att = rec.get("ATTACHMENTNAME") or ""
        items.append(Item(
            source="bse",
            source_id=str(rec.get("NEWSID")),
            time_ist=t,
            headline=(rec.get("NEWSSUB") or "").strip(),
            text=(rec.get("HEADLINE") or "").strip(),
            link=ATTACH.format(att) if att else (rec.get("NSURL") or ""),
            company=(rec.get("SLONGNAME") or "").strip(),
            bse_code=str(rec.get("SCRIP_CD") or ""),
            category=" / ".join(x for x in (rec.get("CATEGORYNAME"), rec.get("SUBCATNAME")) if x),
            extra={"critical": rec.get("CRITICALNEWS")},
        ))
    return items


def fetch(session: PoliteSession | None = None, day: date | None = None, max_pages: int = 3) -> list[Item]:
    session = session or PoliteSession()
    out = []
    for p in range(1, max_pages + 1):
        payload = fetch_raw(session, day, p)
        batch = parse(payload)
        out.extend(batch)
        total = (payload.get("Table1") or [{}])[0].get("ROWCNT", 0)
        if not batch or len(out) >= int(total or 0):
            break
    return out
