"""Map company names in free text (Telegram posts) to NSE symbols.

Sources of names, in order:
  1. NSE's full equity list, EQUITY_L.csv (SYMBOL, NAME OF COMPANY ...):
     https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv
     Download it once a day with `python -m mit.cli refresh-symbols`.
  2. Names learnt on the fly from NSE announcements (sm_name -> symbol).
  3. A small hand-kept alias table for the short names newsrooms use
     ("SBI", "HUL", "Hindalco" ...). Extend data/aliases.csv as you go.
"""
from __future__ import annotations

import csv
import io
import re
from pathlib import Path

SUFFIXES = re.compile(
    r"\b(limited|ltd|ltd\.|pvt|private|corporation|corp|company|co|india|\(india\)|\(i\)|inc|plc)\b\.?",
    re.I)

SEED_ALIASES = {
    # short name used in news -> NSE symbol
    "SBI": "SBIN", "State Bank of India": "SBIN",
    "HUL": "HINDUNILVR", "Hindustan Unilever": "HINDUNILVR",
    "Hindalco": "HINDALCO", "Hindustan Copper": "HINDCOPPER",
    "Yes Bank": "YESBANK", "YES Bank": "YESBANK",
    "HDFC Bank": "HDFCBANK", "HDFC Life": "HDFCLIFE",
    "ICICI Bank": "ICICIBANK", "Axis Bank": "AXISBANK", "Kotak Mahindra Bank": "KOTAKBANK",
    "Reliance Industries": "RELIANCE", "RIL": "RELIANCE",
    "Infosys": "INFY", "TCS": "TCS", "Wipro": "WIPRO", "HCLTech": "HCLTECH", "HCL Tech": "HCLTECH",
    "Tata Motors": "TATAMOTORS", "Tata Steel": "TATASTEEL", "Larsen & Toubro": "LT", "L&T": "LT",
    "Adani Energy Solutions": "ADANIENSOL", "Adani Enterprises": "ADANIENT", "Adani Ports": "ADANIPORTS",
    "Dilip Buildcon": "DBL", "Dixon": "DIXON", "Dixon Technologies": "DIXON",
    "Cupid": "CUPID", "Anand Rathi": "ANANDRATHI", "Swiggy": "SWIGGY", "Laurus Labs": "LAURUSLABS",
    "Afcons": "AFCONS", "Afcons Infrastructure": "AFCONS", "PNC Infratech": "PNCINFRA",
    "Inox Wind": "INOXWIND", "Waaree Energies": "WAAREEENER", "BSE": "BSE",
    "Bharti Airtel": "BHARTIARTL", "Airtel": "BHARTIARTL", "Maruti Suzuki": "MARUTI", "Maruti": "MARUTI",
    "Sun Pharma": "SUNPHARMA", "Bajaj Finance": "BAJFINANCE", "ITC": "ITC", "NTPC": "NTPC", "ONGC": "ONGC",
    "Coal India": "COALINDIA", "Vedanta": "VEDL", "BHEL": "BHEL", "Bharat Heavy Electricals": "BHEL",
    "Raymond": "RAYMOND", "Kalyan Jewellers": "KALYANKJIL", "Zomato": "ETERNAL", "Eternal": "ETERNAL", "Paytm": "PAYTM",
}

# names that are also everyday words: only match them with the exact casing
AMBIGUOUS = {"cupid", "eternal", "dixon", "bse", "itc", "swiggy"}


def normalise(name: str) -> str:
    n = SUFFIXES.sub(" ", name)
    n = re.sub(r"[^A-Za-z0-9&]+", " ", n)
    return re.sub(r"\s+", " ", n).strip()


class SymbolMaster:
    def __init__(self):
        self.name_to_symbol: dict[str, str] = {}
        self.symbols: set[str] = set()
        for k, v in SEED_ALIASES.items():
            self.add(k, v)
        self._rx = None

    def add(self, name: str, symbol: str):
        if not name or not symbol:
            return
        self.symbols.add(symbol)
        for variant in {name.strip(), normalise(name)}:
            if len(variant) >= 3:
                self.name_to_symbol.setdefault(variant, symbol)
        self._rx = None

    def load_equity_csv(self, path_or_text: str | Path):
        p = Path(str(path_or_text))
        text = p.read_text(encoding="utf-8") if p.exists() else str(path_or_text)
        for row in csv.DictReader(io.StringIO(text)):
            row = {k.strip(): (v or "").strip() for k, v in row.items() if k}
            self.add(row.get("NAME OF COMPANY", ""), row.get("SYMBOL", ""))

    def learn_from(self, items):
        for it in items:
            if it.symbol and it.company:
                self.add(it.company, it.symbol)

    def _regex(self):
        if self._rx is None:
            names = sorted(self.name_to_symbol, key=len, reverse=True)
            self._rx = re.compile(r"(?<![A-Za-z0-9])(" + "|".join(re.escape(n) for n in names) + r")(?![A-Za-z0-9])", re.I)
        return self._rx

    def find(self, text: str) -> list[tuple[str, str]]:
        """Return [(matched_name, symbol)] in order of first appearance."""
        found, seen = [], set()
        for m in self._regex().finditer(text or ""):
            hit = m.group(1)
            key = next((k for k in self.name_to_symbol if k.lower() == hit.lower()), None)
            if key is None:
                continue
            if key.lower() in AMBIGUOUS and hit != key and f"#{hit}" not in text:
                continue
            sym = self.name_to_symbol[key]
            if sym not in seen:
                seen.add(sym)
                found.append((hit, sym))
        # $SYMBOL or #SYMBOL written as the ticker itself
        for tag in re.findall(r"[#$]([A-Z][A-Z0-9&]{2,15})\b", text or ""):
            if tag in self.symbols and tag not in seen:
                seen.add(tag)
                found.append((tag, tag))
        return found

    # "#StockInNews | Ceigall India’s subsidiary emerges ...", "Honasa Consumer is acquiring ..."
    COMPANY_LEAD = re.compile(
        r"^(?:[#\w]+\s*\|\s*)?((?:[A-Z][\w&.-]*\s){0,4}[A-Z][\w&.-]*?)(?:['’]s\b|\s+(?:is|has|to|says|signs|emerges|adds|bags|wins|"
        r"secures|receives|reports|posts|plans|board|shares?)\b)")

    # Flash channels in ALL CAPS: "CUPID: CO EXPECTS ...", "RAYMOND – ACQUIRES ...", "ALEMBIC PHARMACEUTICALS LTD : RECEIVES ..."
    CAPS_HEADER = re.compile(r"^([A-Z][A-Z0-9&.()' ]{1,60}?)\s*(?::|\s[–-]\s)")
    # a header that IS one of these words is not a company
    NOT_COMPANY = {"INDIA", "RBI", "SEBI", "GOVT", "GOVERNMENT", "PM", "US", "THE", "BREAKING", "JUSTIN", "NEWS",
                   "COPPER", "GOLD", "SILVER", "CRUDE", "OIL", "NIFTY", "SENSEX", "CHINA", "USA", "UK", "FED", "MARKET"}
    # a header that CONTAINS one of these words is macro data, not a company
    MACRO_WORDS = {"PMI", "GDP", "CPI", "WPI", "IIP", "INFLATION", "TARIFF", "TARIFFS", "ACTUAL", "FOREX"}

    def _ok_name(self, name: str) -> bool:
        words = set(re.findall(r"[A-Z]+", name.upper()))
        return bool(name) and name.upper() not in self.NOT_COMPANY and not (words & self.MACRO_WORDS)

    def guess_company(self, text: str) -> str:
        first = text.strip().split("\n", 1)[0]
        m = self.CAPS_HEADER.match(first)
        if m and self._ok_name(m.group(1).strip()):
            return m.group(1).strip()
        m = self.COMPANY_LEAD.match(first)
        if m and self._ok_name(m.group(1).strip()):
            return m.group(1).strip()
        return ""

    def lookup(self, name: str) -> str:
        """Exact name -> symbol, ignoring case and Ltd/Limited suffixes."""
        if not name:
            return ""
        if not hasattr(self, "_lower") or self._lower_n != len(self.name_to_symbol):
            self._lower = {k.lower(): v for k, v in self.name_to_symbol.items()}
            self._lower_n = len(self.name_to_symbol)
        return self._lower.get(name.lower()) or self._lower.get(normalise(name).lower(), "")

    def resolve(self, item):
        """Fill item.symbol/company for items that came without one."""
        if item.symbol:
            return item
        if item.company:
            sym = self.name_to_symbol.get(item.company) or self.name_to_symbol.get(normalise(item.company))
            if sym:
                item.symbol = sym
                return item
        guess = self.guess_company(item.headline) if item.source.startswith("telegram") else ""
        if guess and self.lookup(guess):
            item.company, item.symbol = guess, self.lookup(guess)
            return item
        # then a company named anywhere in the headline, then in the body
        hits = self.find(item.headline) or self.find(item.text)
        if hits:
            item.company, item.symbol = hits[0]
            if len(hits) > 1:
                item.extra["other_symbols"] = [s for _, s in hits[1:]]
        elif guess:
            if guess:
                item.company = guess
                item.extra["unresolved_company"] = guess
        return item
