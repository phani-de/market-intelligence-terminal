"""Turn the text read from a news picture into a headline, leaving out logos, handles and letterheads."""
from __future__ import annotations

import re

READER = 1                    # raise it when reading or headlines improve: stored pictures are read again
# what surrounds the news in a screenshot: account names, TV logos, clocks, calls to follow
NOISE = re.compile(r"@|•\s*\d+\s*[mhsd]\b|redbox\s?g[il1]oba[il1]|^\W*(?:e|g|i|x)?\W*$|news\s*alert|^news$|^alert$|et\s?now|tnow\.in|^today$|^live$|"
                   r"^breaking(?: news)?$|^(?:cnbc|tv ?18|mint|moneycontrol|ndtv profit)\b.{0,12}$|follow us|subscribe|^source\b|https?:|www\.", re.I)
LETTER = re.compile(r"scrip code|dalal street|bandra[- ]kurla|listing (?:department|operat)|dear sir|company secretary|compliance officer|regulation 30", re.I)
SUBJECT = re.compile(r"\b(?:sub(?:ject)?)\s*[:.-]+\s*(.{12,})", re.I)
COMPANY = re.compile(r"^[A-Z][\w&.,()' -]{3,70}\b(?:limited|ltd)\b\.?", re.I)
EXCHANGE = re.compile(r"stock exchange|^bse\b|^nse\b", re.I)


def headline(text: str, limit: int = 180) -> str:
    """The news in the picture as one line, or empty when there is none."""
    lines = [re.sub(r"^(?:\w )?I (?=[A-Z])", "", re.sub(r"\s+", " ", x).strip()) for x in text.split("\n")]
    if LETTER.search(" ".join(lines)):                                # a company's letter to the exchange
        flat = " ".join(lines)
        subject = SUBJECT.search(flat)
        if subject:
            who = next((m[0] for m in map(COMPANY.match, lines) if m and not EXCHANGE.search(m[0])), "")
            said = re.split(r"(?<=[a-z)])\.\s|\bdear\b|\bref\b|\bwe (?:wish|hereby|would)\b|\bpursuant\b", subject[1], maxsplit=1, flags=re.I)[0]
            return _cut(f"{who}: {said}" if who else said, limit)
    news = [x for x in lines if len(re.findall(r"[A-Za-z]", x)) >= 3 and not NOISE.search(x)]
    out = ""
    for x in news:
        if out and len(out) + len(x) > limit:
            break
        out = f"{out} {x}".strip()
    return _cut(out or (news[0] if news else ""), limit) if len(re.findall(r"[A-Za-z]{2,}", out or "".join(news[:1]))) >= 2 else ""


def _cut(s: str, limit: int) -> str:
    s = s.strip(" -:;,")
    return s if len(s) <= limit else s[:limit].rsplit(" ", 1)[0] + "…"
