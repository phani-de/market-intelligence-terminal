"""Pick a report's own key sentences, without AI. Shown at once, and used to give the local AI less to read."""
from __future__ import annotations

import re

BULLET = re.compile(r"/g\d+|[•▪■●❑\uf000-\uf0ff]|(?<=\n)\s*[-–]\s")
SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z₹“\"])")
ABBREVIATION = re.compile(r"\b(?:Rs|Dr|Mr|Ms|Ltd|Inc|Co|No|vs|approx|i\.e|e\.g|est)\.$", re.I)
NOISE = re.compile(r"disclos|disclaim|disseminat|https?:|www\.|@|bloomberg|factset|sebi reg|research analyst|copyright|please refer|investors are advised|"
                   r"investment advice|subject to market risk|indices status|for information only|^source\b|^exhibit|^figure|^table|click here|all rights|this report is intended|dear investor", re.I)
VIEW = re.compile(r"\b(?:initiat\w+|maintain\w*|reiterat\w+|iterate|retain\w*|upgrad\w+|downgrad\w+|recommend\w*)\b.{0,60}\b(?:buy|sell|hold|add|reduce|"
                  r"accumulate|neutral|coverage|rating|outperform|view)\b|\bpositive (?:view|stance)\b", re.I)
OUTLOOK = re.compile(r"\b(?:we (?:expect|believe|estimate|like|see)|is expected to|are expected to|likely to|outlook|guid\w+|remains?|well[- ]placed|key beneficiar)", re.I)
DRIVER = re.compile(r"\b(?:growth|grew|rose|fell|margins?|demand|driven|led by|supported by|expansion|orders?|volumes?|earnings|credit|inflation|crude|"
                    r"exports?|capacity|CAGR|valuations?|risks?)\b", re.I)
INDIA = re.compile(r"\b(?:nifty|sensex|indian?|rupee|rbi|fiis?|dii)\b", re.I)


def sentences(pages: list[str]) -> list[tuple[int, str]]:
    """(page number, sentence) for ordinary prose only. Tables, chart labels and legal text are left out."""
    out, seen = [], set()
    for no, page in enumerate(pages, 1):
        blocks, cur = [], ""
        for raw in BULLET.sub("\n\n", page.replace("\u00a0", " ")).split("\n"):
            line = re.sub(r"\s+", " ", raw).strip()
            new = not line or (cur and len(cur.rsplit("\n", 1)[-1]) < 45 and line[:1].isupper() and not cur.endswith((",", "-")))
            if new and cur:
                blocks.append(cur); cur = ""
            if line:
                cur = f"{cur}\n{line}" if cur else line
        blocks.append(cur)
        for b in blocks:
            parts: list[str] = []
            for s in SPLIT.split(b.replace("\n", " ")):
                if parts and ABBREVIATION.search(parts[-1]):
                    parts[-1] += " " + s
                else:
                    parts.append(s)
            for s in map(str.strip, parts):
                words = s.split()
                numbers = sum(bool(re.search(r"\d", w)) for w in words)
                if len(words) < 7 or len(s) > 420 or s[-1] not in ".!?" or not (s[0].isupper() or s[0].isdigit()) or numbers > 0.35 * len(words) \
                        or NOISE.search(s) or s.lower() in seen:
                    continue
                seen.add(s.lower())
                out.append((no, s))
    return out


def _score(page: int, s: str, company: str) -> float:
    name = company.split()[0].lower() if company else ""
    return (3 * bool(VIEW.search(s)) + 2 * bool(OUTLOOK.search(s)) + min(2, len(DRIVER.findall(s))) + (1.5 if name and name in s.lower() else 0)
            - 0.4 * (page - 1) - (1.5 if len(s) > 260 else 0))


def key_lines(pages: list[str], company: str = "", n: int = 2, morning: bool = False) -> list[str]:
    """The n most telling sentences, in the order the report gives them. A morning note is scored for the Indian market."""
    found = sentences(pages)
    rank = sorted(range(len(found)), key=lambda i: (-_score(*found[i], company) - 2 * (morning and bool(INDIA.search(found[i][1])))
                                                     + (0.1 if morning else 0.03) * i, i))[:n]
    return [found[i][1] for i in sorted(rank)]


def for_ai(pages: list[str], company: str = "", limit: int = 3200) -> str:
    """The most telling sentences up to `limit` characters, in order. Reading is the slow part on a laptop without a graphics card."""
    found = sentences(pages)
    risk = re.compile(r"\brisks?\b", re.I)
    rank = sorted(range(len(found)), key=lambda i: (-_score(*found[i], company) - 2 * bool(risk.search(found[i][1])) + 0.03 * i, i))
    keep, size = [], 0
    for i in rank:
        if size + len(found[i][1]) > limit:
            continue
        keep.append(i); size += len(found[i][1]) + 1
    return "\n".join(found[i][1] for i in sorted(keep))
