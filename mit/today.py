"""The Today page: what the stored news says about the last 24 hours.

The news parts are counted from stories already in the local database. Index
levels come from the read-only Kite connection, and are empty without it.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

from .kite import prices

WINDOW = timedelta(hours=24)
ROUNDUP = 4                     # a story naming this many stocks says little about any one of them
POSITIVE = ("Strongly Positive", "Positive")
NEGATIVE = ("Strongly Negative", "Negative")
STATUS_ORDER = ["Negative news", "Mixed news", "Positive news", "Routine news", "No news"]


def _tone(sentiment: str) -> str:
    return "pos" if sentiment in POSITIVE else "neg" if sentiment in NEGATIVE else "other"


def _stories(con, since: str, until: str) -> list[dict]:
    rows = [dict(r) for r in con.execute(
        """SELECT st.id AS story_id, st.symbol, st.event_type, st.source_count, n.headline, n.source, n.published_at,
                  n.is_mock, sc.priority, sc.importance, sc.sentiment, sc.reliability, sc.relevance
           FROM stories st JOIN news_items n ON n.id=st.first_item_id JOIN scores sc ON sc.story_id=st.id
           WHERE n.published_at > ? AND n.published_at <= ? AND n.timestamp_ok=1
           ORDER BY sc.priority, n.published_at DESC""", (since, until))]
    by_story: dict[int, list[str]] = {}
    for sid, sym in con.execute("""SELECT DISTINCT n.story_id, ic.symbol FROM item_companies ic
                                   JOIN news_items n ON n.id=ic.item_id WHERE n.published_at > ?""", (since,)):
        by_story.setdefault(sid, []).append(sym)
    for r in rows:
        r["symbols"] = sorted(by_story.get(r["story_id"], []))
    return rows


def _status(stories: list[dict]) -> str:
    if not stories:
        return "No news"
    tones = {_tone(s["sentiment"]) for s in stories if s["importance"] != "Low"}
    if {"pos", "neg"} <= tones or (len(tones) == 1 and any(s["sentiment"] == "Mixed" for s in stories if s["importance"] != "Low")):
        return "Mixed news"
    return "Negative news" if "neg" in tones else "Positive news" if "pos" in tones else "Routine news"


def _own(stories: list[dict], symbol: str) -> list[dict]:
    """Stories about this stock, leaving out round-ups that only mention it."""
    return [s for s in stories if symbol in s["symbols"] and len(s["symbols"]) < ROUNDUP]


def stock_news(con, symbols: list[str], now: datetime) -> tuple[dict[str, dict], list[dict]]:
    """Per stock: news status, count and top story for the last 24 hours. Plus what deserves a closer look."""
    stories = _stories(con, (now - WINDOW).isoformat(), now.isoformat())
    status, notes = {}, []
    for sym in symbols:
        own = _own(stories, sym)
        status[sym] = {"status": _status(own), "count": len(own), "top": own[0] if own else None}
        for s in own:
            if s["reliability"] == "Rumour":
                why = "Unconfirmed rumour: check before relying on it"
            elif s["importance"] not in ("High", "Critical"):
                continue                                         # look-back articles and routine items
            elif s["event_type"] == "price_move_report":
                why = "The news reports a big price move"
            else:
                tone = _tone(s["sentiment"])
                why = {"neg": "Important negative news", "pos": "Important positive news"}.get(tone, "Important news, direction unclear")
            notes.append({"symbol": sym, "why": why, "story_id": s["story_id"], "headline": s["headline"],
                          "priority": s["priority"], "published_at": s["published_at"], "tone": _tone(s["sentiment"]),
                          "is_mock": s["is_mock"]})
    notes.sort(key=lambda n: n["published_at"], reverse=True)
    notes.sort(key=lambda n: (n["priority"], n["tone"] != "neg"))
    return status, notes[:10]


def _names(symbols: list[str], limit: int = 4) -> str:
    extra = len(symbols) - limit
    return ", ".join(symbols[:limit]) + (f" and {extra} more" if extra > 0 else "")


def _count(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _brief(stories, mine, mood) -> list[str]:
    if not stories:
        return ["No news stored for the last 24 hours."]
    out = [f"{_count(len(stories), 'story', 'stories')} in the last 24 hours; "
           f"{sum(s['importance'] in ('High', 'Critical') for s in stories)} rated High or Critical."]
    if mood["pos"] + mood["neg"]:
        out.append(f"Among important company and market news, {mood['pos']} read positive and {mood['neg']} negative.")
    if not mine:
        out.append("Add your holdings and watchlist stocks to see what affects you.")
        return out
    for status, text in (("Negative news", "Negative news on"), ("Mixed news", "Mixed news on"),
                         ("Positive news", "Positive news on")):
        syms = [m["symbol"] for m in mine if m["status"] == status]
        if syms:
            out.append(f"{text} {_names(syms)}.")
    quiet = sum(m["status"] == "No news" for m in mine)
    if quiet:
        out.append(f"No news on {quiet} of your {len(mine)} stocks.")
    return out


def _morning(con, since: str, until: str, mine: set[str]) -> list[dict]:
    """Brokers' morning notes that arrived in the window: key points from their first pages, and the stocks they name."""
    out = []
    for r in con.execute("""SELECT id, title, broker, report_date, received_at, short, detail, model, pages FROM reports
                            WHERE kind='morning' AND note='' AND received_at > ? AND received_at <= ? ORDER BY received_at DESC, id LIMIT 12""", (since, until)):
        d = dict(r)
        detail = json.loads(d.pop("detail") or "{}")
        points = detail.get("reasons") or detail.get("points") or []
        names = [x[0] for x in con.execute("SELECT symbol FROM report_stocks WHERE report_id=? ORDER BY mentions DESC, symbol", (r["id"],))]
        names.sort(key=lambda s: s not in mine)                       # the owner's stocks first
        out.append(d | {"points": points[:4], "by_ai": bool(detail.get("reasons")),
                        "stocks": [{"symbol": s, "mine": s in mine} for s in names[:8]]})
    return [d for d in out if d["points"] or d["short"]]


def build(con, now: datetime) -> dict:
    since = (now - WINDOW).isoformat()
    stories = _stories(con, since, now.isoformat())
    important = [s for s in stories if s["importance"] != "Low"]
    mood = {"pos": 0, "neg": 0, "other": 0}
    for s in important:
        mood[_tone(s["sentiment"])] += 1

    holdings = {r[0] for r in con.execute("SELECT symbol FROM holdings")}
    watch = {r[0] for r in con.execute("SELECT DISTINCT symbol FROM watchlist_members")}
    mine = []
    for sym in sorted(holdings | watch):
        own = _own(stories, sym)
        mine.append({"symbol": sym, "kind": "holding" if sym in holdings else "watchlist", "status": _status(own),
                     "count": len(own), "top": own[0] if own else None})
    mine.sort(key=lambda m: (STATUS_ORDER.index(m["status"]), m["kind"] != "holding", m["symbol"]))

    industry = {r[0]: r[1] for r in con.execute("SELECT symbol, industry FROM companies WHERE industry<>''")}
    groups: dict[str, dict] = {}
    for s in important:
        if len(s["symbols"]) >= ROUNDUP:
            continue
        for ind in {industry[x] for x in s["symbols"] if x in industry}:
            g = groups.setdefault(ind, {"name": ind, "pos": 0, "neg": 0, "other": 0})
            g[_tone(s["sentiment"])] += 1
    industries = sorted(groups.values(), key=lambda g: (-(g["pos"] + g["neg"] + g["other"]), g["name"]))[:8]

    return {"as_of": now.isoformat(), "since": since, "brief": _brief(stories, mine, mood), "mood": mood,
            "top": stories[:5], "my_stocks": mine, "industries": industries,
            "market_wide": [s for s in stories if s["event_type"] == "macro"][:5],
            "morning": _morning(con, since, now.isoformat(), holdings | watch),
            "indices": prices.indices(con)}
