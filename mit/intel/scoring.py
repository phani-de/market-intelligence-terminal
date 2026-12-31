"""Importance, sentiment, source reliability and P1-P4 priority.

Priority (how much it matters to YOU) and sentiment (which way it points) are
computed separately: a strongly negative story on a holding is P1, and so is a
strongly positive one.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

IMPORTANCE = ["Low", "Medium", "High", "Critical"]
SENTIMENTS = ["Strongly Positive", "Positive", "Neutral", "Negative", "Strongly Negative", "Mixed", "Unclear"]
RELIABILITY = ["Officially confirmed", "Reported", "Unverified", "Rumour"]

# Telegram channels run by news organisations themselves (their posts are reports, not hearsay)
NEWS_OUTLET_CHANNELS = {"cnbc_tv18", "moneycontrolcom", "etnow", "ndtvprofit", "economictimes", "livemint",
                        "businessstandard", "zeebusiness", "et_markets"}
RUMOUR = re.compile(r"\b(rumou?rs?|buzz|speculat\w*|unconfirmed|market talk|chatter|whispers?)\b", re.I)
REPORTED = re.compile(r"\b(sources? said|people familiar|reportedly|according to|reports? say|cnbc|et now|ndtv|mint|reuters|bloomberg)\b", re.I)

BREAKING_MAX_AGE = timedelta(hours=3)


def importance_from(rule_score: int, reliability: str) -> str:
    if rule_score >= 80:
        imp = "Critical"
    elif rule_score >= 55:
        imp = "High"
    elif rule_score >= 35:
        imp = "Medium"
    else:
        imp = "Low"
    if reliability == "Rumour" and imp in ("Critical", "High"):
        imp = "Medium"                      # a rumour alone never makes a top alert
    return imp


def sentiment_from(direction: str, rule_score: int) -> str:
    strong = rule_score >= 75
    if direction == "positive":
        return "Strongly Positive" if strong else "Positive"
    if direction == "negative":
        return "Strongly Negative" if strong else "Negative"
    if direction == "mixed":
        return "Mixed"
    return "Unclear"


def reliability_from(sources: list[str], texts: list[str]) -> tuple[str, str]:
    """sources: item.source values in the story; texts: their headline+body."""
    if any(s in ("nse", "bse") for s in sources):
        return "Officially confirmed", "an exchange filing carries it"
    joined = " ".join(texts)
    if RUMOUR.search(joined):
        return "Rumour", "the text itself calls it a rumour or speculation"
    channels = {s.split(":", 1)[1] for s in sources if s.startswith("telegram:")}
    if len(channels) >= 2:
        return "Reported", f"{len(channels)} separate channels carry it"
    if channels & NEWS_OUTLET_CHANNELS or REPORTED.search(joined):
        return "Reported", "posted by or credited to a news organisation"
    return "Unverified", "one Telegram channel only, no exchange filing yet"


def priority_from(relevance: str, importance: str) -> str:
    rank = IMPORTANCE.index(importance)
    if relevance == "holding":
        return "P1" if rank >= 2 else ("P2" if rank == 1 else "P4")
    if relevance == "watchlist":
        return "P2" if rank >= 1 else "P4"
    return "P3" if rank >= 2 else "P4"


def check_timestamp(published: datetime, fetched: datetime) -> tuple[bool, str]:
    if published - fetched > timedelta(minutes=10):
        return False, "time is in the future"
    if fetched - published > timedelta(days=14):
        return False, "more than 14 days old"
    return True, ""


def is_fresh(published: datetime, now: datetime) -> bool:
    return now - published <= BREAKING_MAX_AGE
