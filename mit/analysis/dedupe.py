"""Group the same news seen in several sources (NSE + BSE + Telegram).

Two items are the same story when they are about the same symbol, fall within
`window` of each other, and either share the same event type or their
headlines overlap enough (token Jaccard). The earliest item is kept as the
primary; the others are listed in `also_seen_in`, which also tells you which
source was fastest.
"""
from __future__ import annotations

import re
from datetime import timedelta

STOP = set("the a an of to in for on and with as by at is are its from has have co ltd limited shares stock".split())


def tokens(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", s.lower()) if w not in STOP and len(w) > 2}


def jaccard(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def dedupe(items, window=timedelta(hours=12), min_overlap=0.35):
    items = sorted(items, key=lambda i: i.time_ist)
    kept = []
    for it in items:
        tk = tokens(it.headline + " " + it.text[:200])
        match = None
        for k in reversed(kept):
            if it.time_ist - k.time_ist > window:
                break
            same_stock = it.symbol and it.symbol == k.symbol
            if not same_stock:
                continue
            if (it.event_type and it.event_type == k.event_type) or \
               jaccard(tk, tokens(k.headline + " " + k.text[:200])) >= min_overlap:
                match = k
                break
        if match:
            match.also_seen_in.append({"source": it.source, "time_ist": it.time_ist.isoformat(),
                                       "link": it.link, "lag_min": round((it.time_ist - match.time_ist).total_seconds() / 60, 1)})
            if it.score > match.score:          # keep the strongest signal on the primary
                match.score, match.reasons = it.score, match.reasons + [f"via {it.source}: " + "; ".join(it.reasons[:2])]
                match.price_moving = match.price_moving or it.price_moving
        else:
            kept.append(it)
    return kept
