"""Common item shape shared by every source."""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone, timedelta

IST = timezone(timedelta(hours=5, minutes=30))


@dataclass
class Item:
    source: str                 # "nse" | "bse" | "telegram:<channel>"
    source_id: str              # stable id inside that source (seq_id, NEWSID, post id)
    time_ist: datetime          # timezone-aware, IST
    headline: str
    text: str = ""
    link: str = ""
    company: str = ""           # company name as the source gives it
    symbol: str = ""            # NSE symbol when known
    bse_code: str = ""
    category: str = ""          # exchange category ("Outcome of Board Meeting", ...)
    extra: dict = field(default_factory=dict)

    # filled by the classifier
    score: int = 0
    price_moving: bool = False
    direction: str = "unknown"  # positive | negative | mixed | unknown
    reasons: list = field(default_factory=list)
    event_type: str = ""

    # filled by dedupe
    also_seen_in: list = field(default_factory=list)

    @property
    def uid(self) -> str:
        return f"{self.source}:{self.source_id}"

    def full_text(self) -> str:
        return " \n".join(p for p in (self.category, self.headline, self.text) if p)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["time_ist"] = self.time_ist.isoformat()
        return d


def to_ist(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    return dt.astimezone(IST)
