"""Find who recommends what in a research report, by rules. Anything not printed stays empty."""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta

BROKERS = {name: name for name in (
    "Motilal Oswal", "ICICI Securities", "ICICI Direct", "HDFC Securities", "Kotak Institutional Equities", "Kotak Securities",
    "Axis Securities", "Axis Capital", "JM Financial", "Nuvama", "Emkay", "Prabhudas Lilladher", "PL Capital", "Sharekhan",
    "Mirae Asset", "Antique", "Elara", "Ambit", "Anand Rathi", "IIFL", "Systematix", "Yes Securities", "Nirmal Bang", "Geojit",
    "SBI Securities", "SBICAP Securities", "LKP Securities", "Centrum", "Choice", "BOB Capital Markets", "BOBCAPS", "Equirus",
    "PhillipCapital", "DAM Capital", "Dolat Capital", "InCred", "Jefferies", "Morgan Stanley", "Goldman Sachs", "JPMorgan",
    "Citi", "CLSA", "UBS", "Nomura", "Macquarie", "HSBC", "Bernstein", "BofA", "Investec", "Monarch Networth", "Ventura",
    "Arihant Capital", "Religare", "Edelweiss", "SMC Global", "Asit C Mehta", "Way2Wealth", "Keynote Capitals", "Haitong",
    "AMSEC", "Mirae Asset Sharekhan", "Deutsche Bank", "Bank of Baroda Capital", "Axis Direct", "Bajaj Broking", "Angel One", "Ashika", "Sushil Finance")}
BROKERS |= {"MOFSL": "Motilal Oswal", "MOSL": "Motilal Oswal", "Motilal": "Motilal Oswal", "I-Sec": "ICICI Securities",
            "ICICIdirect": "ICICI Direct", "HDFC Sec": "HDFC Securities", "KIE": "Kotak Institutional Equities", "JMFL": "JM Financial",
            "J.P. Morgan": "JPMorgan", "JP Morgan": "JPMorgan", "Citigroup": "Citi", "Phillip Capital": "PhillipCapital",
            "BofA Securities": "BofA", "Incred Equities": "InCred", "MS": "Morgan Stanley", "GS": "Goldman Sachs"}
SHORT = {"MS", "GS", "KIE", "UBS", "Citi", "Choice", "Antique", "Ambit", "Ventura", "MOSL"}     # also words or initials: exact case
BROKER_RX = re.compile(r"(?<![A-Za-z0-9])(" + "|".join(re.escape(b) for b in sorted(BROKERS, key=len, reverse=True)) + r")(?![A-Za-z0-9])", re.I)
BROKER_KEY = {b.lower(): b for b in BROKERS}

POSITIVE = ("Strong Buy", "Buy", "Accumulate", "Add", "Outperform", "Overweight")
NEUTRAL = ("Hold", "Neutral", "Market Perform", "Equal Weight", "Equal-weight", "Not Rated")
NEGATIVE = ("Strong Sell", "Sell", "Reduce", "Underperform", "Underweight")
RATINGS = {r.lower(): r for r in POSITIVE + NEUTRAL + NEGATIVE} | {"equalweight": "Equal Weight"}
_R = "|".join(sorted((re.escape(r) for r in RATINGS), key=len, reverse=True))
# "Add" or "Hold" in running text is an ordinary word: a rating must be labelled, capitalised or beside the target
RATED = re.compile(rf"\b(?i:rating|reco(?:mmendation)?|maintains?(?: our)?|reiterates?(?: our)?|retains?|upgraded? to|downgraded? to|"
                   rf"initiat\w+(?: coverage)? with(?: an?)?)\b[\s:–\-\"“'‘]{{0,6}}(?i:({_R}))\b")
CAPS = re.compile(rf"(?<![A-Za-z])({'|'.join(sorted((re.escape(r.upper()) for r in RATINGS.values()), key=len, reverse=True))}|"
                  rf"{'|'.join(sorted((re.escape(r) for r in RATINGS.values()), key=len, reverse=True))})(?![A-Za-z])")

_MONEY = r"(?:₹|`|\b(?:rs|inr)\.?(?![a-z]))?\s*(\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d{1,6}(?:\.\d+)?)(?![\d,]*\d|\.\d|[A-Za-z])(?!\s*(?:%|x\b|cr\b|crore|mn\b|bn\b|lakh|million|billion|times|months?|years?|days))"
_GAP = r"\s*(?:\([^)\n]{0,25}\))?\s*(?:[:=|–-]|(?:raised|revised|cut|increased|lowered)?\s*(?:of|to|at|is)\b)?\s*(?:/-)?\s*"
TARGET = re.compile(r"\b(?:target\s+price|price\s+target|target|TP|PT|fair\s+value)\b" + _GAP + _MONEY, re.I)
PRICE = re.compile(r"\b(?:CMP|current\s+(?:market\s+)?price|market\s+price|last\s+(?:traded\s+|closing\s+)?price|LTP|closing\s+price)\b" + _GAP + _MONEY, re.I)
UPSIDE = re.compile(r"\b(upside|downside)\b(?:\s*(?:potential|\(%\)))?\s*(?:[:=–]|of|\()?\s*([+-]?\d{1,3}(?:\.\d+)?)\s*%|([+-]?\d{1,3}(?:\.\d+)?)\s*%\s*(upside|downside)\b", re.I)
DATES = ((re.compile(r"(?<![A-Za-z0-9-])(\d{1,2})(?:st|nd|rd|th)?[ \u00a0-]+(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*[ \u00a0,'-]+(20\d\d|\d\d)\b", re.I), "dmy"),
         (re.compile(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*[ \u00a0]+(\d{1,2})(?:st|nd|rd|th)?,?[ \u00a0]+(20\d\d)\b", re.I), "mdy"))


@dataclass
class Call:
    symbol: str
    company: str
    rating: str = ""
    broker: str = ""
    price: float | None = None
    target: float | None = None
    upside: float | None = None
    upside_from: str = ""
    page: int = 1
    position: int = 0
    table: bool = False              # one row of a ratings table: the report gives no reasons


def number(s: str) -> float:
    return float(s.replace(",", ""))


def stance(rating: str, upside: float | None = None) -> str:
    """Up, down or neutral: the printed rating decides; the target decides only when there is no rating."""
    if rating in POSITIVE:
        return "up"
    if rating in NEGATIVE:
        return "down"
    if rating:
        return "neutral"
    return "" if upside is None else "up" if upside > 0 else "down" if upside < 0 else "neutral"


def brokers_in(text: str) -> list[tuple[int, int, str]]:
    out = []
    for m in BROKER_RX.finditer(text):
        key = BROKER_KEY[m[1].lower()]
        if key in SHORT and m[1] != key:
            continue
        out.append((m.start(), m.end(), BROKERS[key]))
    return out


def find_broker(pages: list[str], file_name: str) -> str:
    """The firm that wrote the report: in the file name, else the most named on the first and last pages."""
    named = brokers_in(re.sub(r"[_+]+", " ", file_name))
    if named:
        return named[0][2]
    votes = Counter(b for _, _, b in brokers_in(pages[0] if pages else ""))
    votes.update(b for _, _, b in brokers_in(pages[-1] if len(pages) > 1 else ""))
    top = votes.most_common(2)
    if not top or (len(top) > 1 and top[0][1] == top[1][1]):
        return ""                                                     # several firms equally: a digest, or unclear
    return top[0][0]


def find_date(text: str) -> str:
    for rx, order in DATES:
        for m in rx.finditer(text[:6000]):
            d, mon, y = (m[1], m[2], m[3]) if order == "dmy" else (m[2], m[1], m[3])
            try:
                return datetime.strptime(f"{d} {mon[:3].title()} {y if len(y) == 4 else '20' + y}", "%d %b %Y").date().isoformat()
            except ValueError:
                continue
    return ""


MONTH = re.compile(r"\b(january|february|march|april|may|june|july|august|september|october|november|december),? (20\d\d)\b", re.I)
NAMED_DATE = re.compile(r"(?<!\d)(\d{8}|\d{6})(?!\d)")


def report_date(pages: list[str], file_name: str, received: str = "") -> str:
    """The day the report was published (2026-12-29), the month when only that is printed (2026-12), or empty.
    Nothing later than the day it arrived is believed."""
    try:
        last = datetime.fromisoformat(received).date() + timedelta(days=1)
    except ValueError:
        last = date.today() + timedelta(days=1)
    for digits in NAMED_DATE.findall(file_name):                      # 010127, 270101, 20270101, 01012027
        for fmt in ("%d%m%Y", "%Y%m%d") if len(digits) == 8 else ("%d%m%y", "%y%m%d"):
            try:
                d = datetime.strptime(digits, fmt).date()
            except ValueError:
                continue
            if last - timedelta(days=45) <= d <= last:
                return d.isoformat()
    text = "\n".join(pages[:2])
    day = find_date(text)
    if day and day <= last.isoformat():
        return day
    months = [datetime.strptime(f"{m} {y}", "%B %Y").strftime("%Y-%m") for m, y in MONTH.findall(text)]
    return max((m for m in months if m <= last.isoformat()[:7]), default="")


def _companies(text: str, symbols) -> list[tuple[int, str, str]]:
    """(position, name, symbol), leaving out the broker's own name ("Motilal Oswal" is also a listed company)."""
    taken = [(a, b) for a, b, _ in brokers_in(text)]
    return [(p, n, s) for p, n, s in symbols.find_all(text) if not any(a <= p < b for a, b in taken)]


def _rating(text: str, near: int | None = None) -> str:
    hits = [(m.start(1), m[1]) for m in RATED.finditer(text)] or [(m.start(1), m[1]) for m in CAPS.finditer(text)]
    if not hits:
        return ""
    pos, word = min(hits, key=lambda h: abs(h[0] - near)) if near is not None else hits[0]
    return RATINGS[word.lower()]


def _upside(call: Call, text: str):
    if call.price and call.target:
        call.upside, call.upside_from = round((call.target / call.price - 1) * 100, 1), "calculated"
        return
    m = UPSIDE.search(text)
    if m:
        word, v = (m[1], m[2]) if m[1] else (m[4], m[3])
        v = float(v)
        call.upside, call.upside_from = (-abs(v) if word.lower() == "downside" else v), "printed"


def _plausible(price, target) -> bool:
    return not (price and target) or 0.2 <= target / price <= 5          # further apart means one was misread


def main_company(pages: list[str], file_name: str, symbols) -> tuple[str, str] | None:
    """The one company a report is about, or None for a report on many."""
    hits = _companies("\n".join(pages), symbols)
    if not hits:
        return None
    count = Counter(s for _, _, s in hits)
    titled = {s for _, _, s in _companies(re.sub(r"[_\-+]+", " ", file_name), symbols)}
    if len(titled) == 1 and count[next(iter(titled))] >= 2:              # the file is named after one company
        sym = titled.pop()
        return sym, next(name for _, name, s in hits if s == sym)
    sym, n = count.most_common(1)[0]
    first = _companies(re.sub(r"[_\-+]+", " ", file_name) + "\n" + pages[0][:1500], symbols)
    if n >= max(3 if len(count) > 1 else 2, 0.5 * len(hits)) and any(s == sym for _, _, s in first):
        return sym, next(name for _, name, s in hits if s == sym)
    return None


# column titles of a table of picks, in the order they may appear
COLUMNS = re.compile(r"(?P<price>\b(?:CMP|LTP|current\s+price|market\s+price|price)\b)|(?P<target>\b(?:target(?:\s+price)?|TP|PT)\b)|"
                     r"(?P<upside>\b(?:upside|downside|potential|returns?)\b)|(?P<other>\b(?:m\.?\s?cap|market\s+cap|mkt\s+cap)\b(?:\s*\((?:inr|rs\.?|usd)\s*(?:bn|mn|cr)\))?|\((?:inr|rs\.?|usd)\s*(?:bn|mn|cr)\)|\b(?:P/?E|EPS|ROE|"
                     r"P/?BV?|EV/EBITDA|FY\d\d\w?|stop\s*loss|SL|entry|weight)\b)", re.I)
TRADE = re.compile(r"\b(?:stop\s*-?\s*loss|SL|entry)\b", re.I)            # a day-trading table, not a research view
# short codes brokers use in tables instead of the NSE symbol
CODES = {"HDFCB": "HDFCBANK", "ICICIBC": "ICICIBANK", "AXSB": "AXISBANK", "KMB": "KOTAKBANK", "RBK": "RBLBANK", "FB": "FEDERALBNK",
         "KVB": "KARURVYSYA", "AUSFB": "AUBANK", "UJJIVANS": "UJJIVANSFB", "EQUITASB": "EQUITASBNK", "IIB": "INDUSINDBK"}
CELL = re.compile(r"(?<![\w.,])([+-]?\(?\d[\d,]*(?:\.\d+)?\)?)\s*%?(?![\w,])")


def _table_calls(text: str, page: int, broker: str, symbols) -> list[Call]:
    """Rows such as "State Bank of India  Banks  BUY  980  1,135  16%" under a line of column titles."""
    columns, out, pos = None, [], 0
    above: list[str] = []                                             # column titles are often split over several lines
    for line in text.split("\n"):
        at, pos = pos, pos + len(line) + 1
        titles = [line] if not re.search(r"\d{2,}[.,]?\d*\s+[\d-]", line) else []
        above = (above + [line.strip()])[-9:] if titles else above
        for block in titles and (line, " ".join(above)):
            kinds = [m.lastgroup for m in COLUMNS.finditer(re.sub(r"target\s+price", "target", block, flags=re.I))]
            if kinds.count("price") == 1 and kinds.count("target") == 1:
                last = max(i for i, k in enumerate(kinds) if k != "other")
                columns = None if TRADE.search(block) else kinds[:last + 1]
                break
        names = _companies(line, symbols)
        code = re.match(r"\s*([A-Z][A-Z0-9&-]+)\s", line)
        code = code and CODES.get(code[1], code[1])
        if code in symbols.symbols and not names and _rating(line):
            names = [(0, line.split()[0], code)]
        if not columns or not names or re.search(r"[A-Za-z]", line[:names[0][0]]):       # the row must start with the name
            continue
        tail = line[names[0][0] + len(names[0][1]):]
        cells = [c.strip("()") for c in CELL.findall(tail)]
        if len(cells) < len(columns):
            continue
        try:
            row = {k: number(v) for k, v in zip(columns, cells)}
        except ValueError:
            continue
        c = Call(names[0][2], names[0][1], _rating(tail), broker, row["price"], row["target"], page=page, position=at, table=True)
        if c.price <= 0 or c.target <= 0 or not _plausible(c.price, c.target):
            continue
        _upside(c, "")
        if "upside" in row and abs(abs(row["upside"]) - abs(c.upside)) > 3:
            continue                                                  # the row does not add up: columns misread
        out.append(c)
    return out


def find_calls(pages: list[str], file_name: str, symbols) -> tuple[str, list[Call]]:
    """(broker, stock calls)."""
    broker = find_broker(pages, file_name)
    one = main_company(pages, file_name, symbols)
    if one:
        p = next((m for m in map(PRICE.search, pages[:3]) if m), None)
        sane = [[t for t in TARGET.finditer(x) if p is None or _plausible(number(p[1]), number(t[1]))] for x in pages[:3]]
        misprint = any(sane)                                          # one sensible target exists, so skip any that is not
        for i, text in enumerate(pages[:3], 1):
            targets = sane[i - 1] if misprint else list(TARGET.finditer(text))
            if not targets and (misprint or not (i == 1 and RATED.search(text))):
                continue
            t = targets[0] if targets else None
            p = PRICE.search(text) or p
            c = Call(one[0], one[1], _rating(text, t.start() if t else None), broker,
                     number(p[1]) if p else None, number(t[1]) if t else None, page=i, position=t.start() if t else 0)
            if not _plausible(c.price, c.target):
                c.price = None
            _upside(c, text)
            return broker, [c]
        return broker, []

    calls: dict[tuple[str, str], Call] = {}
    for i, text in enumerate(pages, 1):
        names = _companies(text, symbols)
        firms = brokers_in(text)
        targets = list(TARGET.finditer(text))
        last = None
        for k, t in enumerate(targets):
            start = max(targets[k - 1].end() if k else 0, t.start() - 500)
            end = min(targets[k + 1].start() if k + 1 < len(targets) else len(text), t.end() + 200)
            before = [n for n in names if start <= n[0] < t.start()]
            if not before and k and number(t[1]) == number(targets[k - 1][1]) and last:
                p = PRICE.search(text[targets[k - 1].end():t.end()])  # the same target again, now beside the price
                if p and last.price is None and _plausible(number(p[1]), last.target):
                    last.price = number(p[1])
                    _upside(last, "")
            if not before:
                continue                                              # a target with no named company: not ours to guess
            pos, name, sym = before[-1]
            following = [n[0] for n in names if n[0] > t.end()]       # stop before the next company starts
            end = min([end] + following[:1])
            part = text[pos:end]
            p = PRICE.search(part)
            lead = text[max(start, text.rfind("\n", 0, pos) + 1):end]
            firm = next((b for a, _, b in firms if max(start, text.rfind("\n", 0, pos) + 1) <= a < end), broker)
            c = Call(sym, name, _rating(part, t.start() - pos) or _rating(lead), firm,
                     number(p[1]) if p else None, number(t[1]), page=i, position=pos)
            if not _plausible(c.price, c.target):
                c.price = None
            if not c.rating and c.price is None:
                continue                                              # "a target of 500 GW", or a tenant called Target
            _upside(c, part)
            old = calls.get((sym, firm))
            last = c if old is None or old.price is None else old
            if old is None or (old.price is None and (c.price or c.target == old.target)) or (not old.rating and c.rating and c.target == old.target):
                calls[(sym, firm)] = c
        for c in _table_calls(text, i, broker, symbols):
            old = calls.get((c.symbol, broker))
            if old is None or old.price is None:
                calls[(c.symbol, broker)] = c
    return broker, sorted(calls.values(), key=lambda c: (c.page, c.position))


# ---------------------------------------------------------------- what the report is about
SECTORS = {name: re.compile(r"\b(?:" + words + r")\b", re.I) for name, words in {
    "Banks and Finance": r"banks?|banking|bfsi|nbfcs?|financials?|financial services|lenders?|microfinance|mfi",
    "Insurance": r"insurance|insurers?",
    "Capital Markets": r"capital markets?|amcs?|brokerages?|exchanges|wealth management",
    "IT and Technology": r"it services|it sector|information technology|software|technology",
    "Auto": r"autos?|automobiles?|auto ancillar(?:y|ies)|two-?wheelers?|2w|passenger vehicles?|tractors?|commercial vehicles?",
    "Pharma and Healthcare": r"pharma(?:ceuticals?)?|healthcare|hospitals?|diagnostics|cdmo",
    "FMCG and Consumer": r"fmcg|consumer staples|consumer|retail|qsr|jewellery|paints?|consumer durables",
    "Oil and Gas": r"oil (?:&|and) gas|o&g|omcs?|city gas|cgd|refin(?:ery|ing|ers)",
    "Power and Renewables": r"power|renewables?|solar|wind energy|utilities|transmission",
    "Metals and Mining": r"metals?|steel|mining|alumini?um|copper",
    "Cement and Building": r"cement|building materials?|tiles|pipes",
    "Real Estate": r"real estate|realty|property developers?",
    "Infrastructure and Capital Goods": r"infrastructure|infra|capital goods|industrials|construction|epc|railways?",
    "Defence": r"defence|defense|aerospace|shipbuilding",
    "Telecom and Media": r"telecom|media|entertainment",
    "Chemicals and Agri": r"chemicals?|agrochemicals?|fertili[sz]ers?|sugar|agri",
    "Textiles": r"textiles?|apparel",
    "Logistics and Aviation": r"logistics|aviation|airlines?|ports?",
    "Internet and New Age": r"internet|new[- ]age|quick commerce|e-?commerce|platforms",
}.items()}
MARKET = re.compile(r"\b(morning|daily|weekly|monthly|market (?:outlook|wrap|view|strategy|update)|strategy|pre-?market|opening bell|closing bell|"
                    r"derivatives?|technicals?|economy|economics?|macro|budget|credit tracker|sectoral|fii|dii|nifty|sensex)\b", re.I)
LABEL = re.compile(r"\b(?:sector|industry)\s*[:–-]\s*([A-Za-z][A-Za-z &/,-]{1,40})", re.I)
_VIEW = r"(positive|negative|neutral|overweight|underweight|attractive|cautious|constructive|in-line)"
SECTOR_VIEW = re.compile(rf"\b(?:sector|industry)\s+(?:view|outlook|stance|rating|recommendation)\s*(?:is|remains)?\s*[:–-]?\s*{_VIEW}\b|"
                         rf"\b{_VIEW}\s+(?:view|stance|outlook)?\s*on\s+(?:the\s+)?[A-Za-z&/ -]{{0,40}}?(?:sector|industry|space)\b", re.I)


def _sector_of(text: str) -> str:
    score = {n: len(rx.findall(text)) for n, rx in SECTORS.items()}
    best = max(score, key=score.get)
    return best if score[best] and list(score.values()).count(score[best]) == 1 else ""


MORNING_NAME = re.compile(r"\bmorning\b|\bpre ?-?market\b|\bdaily brief\b|\bopening bell\b", re.I)
MORNING_TOP = re.compile(r"\b(?:good morning|morning (?:presentation|note|call|mantra|brief|meeting|insights?|updates?|report|technical)|pre ?-?market|"
                         r"daily brief|opening bell)\b", re.I)
MORNING_PAGES = 3                 # the owner wants only the opening pages of these


def is_morning(pages: list[str], file_name: str) -> bool:
    """A broker's daily morning presentation, from its name or the top of page 1."""
    return bool(MORNING_NAME.search(re.sub(r"[_+.-]+", " ", file_name)) or MORNING_TOP.search(" ".join((pages[0] if pages else "").split())[:400]))


def about(pages: list[str], file_name: str, calls: list[Call], symbols) -> tuple[str, str, str]:
    """(kind, sector, sector view as printed)."""
    title = re.sub(r"[_+.-]+", " ", file_name.rsplit(".", 1)[0])
    first = pages[0] if pages else ""
    head = title + "\n" + first[:300]                                 # the title is at the top of page 1
    label = LABEL.search(first)
    labelled = _sector_of(label[1]) if label else ""
    if main_company(pages, file_name, symbols):
        return "stock", labelled, ""
    top = " ".join(first.split())[:200]
    if re.search(r"\b(?:sector|industry) (?:update|report|note|review)\b", top, re.I) and _sector_of(top) and len(calls) < 40:
        v = SECTOR_VIEW.search("\n".join(pages[:3]))
        return "sector", _sector_of(top), (v[1] or v[2]).capitalize() if v else ""
    if MARKET.search(title):
        return "market", "", ""
    sector = labelled or _sector_of(title) or _sector_of(re.sub(BROKER_RX, " ", head))
    named = sector and (SECTORS[sector].search(title) or len(SECTORS[sector].findall(first)) >= 3)
    if sector and (named or labelled) and len(calls) < 40:            # more stocks than that is a broker's full list
        v = SECTOR_VIEW.search("\n".join(pages[:3]))
        return "sector", sector, (v[1] or v[2]).capitalize() if v else ""
    if MARKET.search(head) or len(calls) >= 40:
        return "market", "", ""
    return ("list" if calls else "other"), "", ""


def companies_named(pages: list[str], symbols, limit: int = 15) -> list[tuple[str, str, int]]:
    """(symbol, name, mentions), most mentioned first. The last page is usually disclosures about the broker's own dealings."""
    text = "\n".join(pages[:-1] if len(pages) > 3 else pages)
    hits = _companies(text, symbols)
    name = {}
    for _, n, s in hits:
        name.setdefault(s, n)
    return [(s, name[s], n) for s, n in Counter(s for _, _, s in hits).most_common(limit)]
