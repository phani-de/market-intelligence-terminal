"""Price-moving classifier: transparent rules first, an LLM hook for later.

Every item gets a 0-100 score, an event type, a direction and human-readable
reasons. `price_moving` is score >= THRESHOLD. Weights are starting guesses;
tune them on your own labelled history (see tests/label_*.csv for the format).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable, Optional, Protocol

THRESHOLD = 55


@dataclass
class Rule:
    event: str
    base: int
    direction: str          # positive | negative | mixed | unknown
    patterns: list[str]
    amount_sensitive: bool = False


# Order matters only for picking the primary event; all matching rules add reasons.
RULES: list[Rule] = [
    Rule("results", 60, "mixed", [r"financial results", r"\bq[1-4]\s?fy\d{2}\b.*(profit|revenue|ebitda|loss)",
                                  r"\b(net|quarterly) (profit|loss)\b", r"\bpat\b.*(rise|fall|jump|decline|up|down)",
                                  r"un-?audited .*results"]),
    Rule("guidance_mgmt_commentary", 62, "mixed", [r"\bguidance\b", r"\bexpects?\b.*(revenue|ebitda|margin|pat|growth|order)",
                                                    r"\b(ceo|md|cfo|chairman|founder|management)\b.*\b(says?|said|told|expects?|sees)\b",
                                                    r"\binterview\b", r"\bhighest-ever\b",
                                                    r"\btargets?\b.*\b(revenue|profit|ebitda|capacity)\b",
                                                    r"\b(margins?|revenue growth|volume growth|demand)\b.*\bto be (impacted|lower|higher|weak|strong)", r"\brecord (quarterly|revenue|order book)\b",
                                                    r"\bsays co\b", r"\bcommentary\b"]),
    Rule("order_win", 65, "positive", [r"\b(bags?|wins?|won|secures?d?|receives?d?|bagged|awarded|bagging)\b.*\b(order|contract|loa|letter of award|project)s?\b",
                                       r"\border (inflow|book)\b", r"\blowest bidder\b", r"\bl1\b",
                                       r"\bnotice to proceed\b", r"\blntp\b", r"\border wins?\b"], amount_sensitive=True),
    Rule("m_and_a", 65, "mixed", [r"\bacquisition\b", r"\bacquire[sd]?\b", r"\bamalgamation\b", r"\bmerger\b", r"\bdemerger\b",
                                  r"\bshare purchase agreement\b", r"\bstake (sale|buy|purchase)\b", r"\bopen offer\b",
                                  r"\bwholly owned subsidiary\b.*\b(became|become|acquir)"], amount_sensitive=True),
    Rule("fund_raise", 55, "mixed", [r"\bqip\b", r"\bpreferential (issue|allotment)\b", r"\brights issue\b", r"\bfund ?rais",
                                     r"\braise[sd]?\b.*\b(crore|cr|funds)\b", r"\bncds?\b.*\b(issue|allot)", r"\bwarrants\b"],
         amount_sensitive=True),
    Rule("capital_return", 60, "positive", [r"\bbuy-?back\b", r"\bdividend\b", r"\bbonus (issue|shares)\b", r"\bstock split\b",
                                            r"\bsplit of (equity )?shares\b"]),
    Rule("rating_change", 50, "mixed", [r"\bupgrade[sd]?\b", r"\bdowngrade[sd]?\b", r"\boutlook\b.*\b(revised|changed|negative|positive)\b",
                                        r"\bcredit rating\b"]),
    Rule("regulatory_action", 55, "negative", [r"\bsebi\b.*\b(order|penalty|bar|ban|probe|show cause)\b", r"\bshow cause\b",
                                               r"\bsearch\b.*\b(income tax|it department|ed)\b", r"\braid\b", r"\bfraud\b",
                                               r"\bnclt\b.*\b(insolvency|cirp)\b", r"\binsolvency\b", r"\bdefault\b",
                                               r"\busfda\b.*\b(warning letter|oai|import alert|observations?)\b",
                                               r"\bwarning letter\b", r"\bplant shutdown\b", r"\bfire\b.*\b(plant|factory|unit)\b"]),
    Rule("tax_or_penalty_order", 35, "negative", [r"\b(gst|tax|excise|customs)\b.*\b(demand|order|penalty)\b",
                                                  r"\bpenalty of rs\b", r"\baction\(s\) (taken|initiated) or orders passed\b"],
         amount_sensitive=True),
    Rule("governance_red_flag", 65, "negative", [r"\bauditor\b.*\bresign", r"\bresignation of (the )?(statutory )?auditor",
                                                 r"\b(ceo|cfo|md|managing director)\b.*\b(resign|cessation|steps down)",
                                                 r"\bforensic audit\b", r"\bpledge\b.*\b(invok|increase|creat)", r"\binvocation\b",
                                                 r"\bpromoter\b.*\b(dispute|refute|allegation)", r"\brefutes?\b"]),
    Rule("kmp_change", 35, "mixed", [r"\bchange in (management|director)", r"\bcessation\b", r"\bresign(ed|ation)\b",
                                     r"\bappointment of\b.*\b(ceo|cfo|md|director)\b", r"\bnominee director\b"]),
    Rule("block_bulk_deal", 50, "mixed", [r"\bblock deal\b", r"\bbulk deal\b", r"\bpromoter\b.*\b(sells?|buys?|offload|stake)\b",
                                          r"\bofs\b", r"\boffer for sale\b"]),
    Rule("capacity_capex", 45, "positive", [r"\bcommission(ed|ing)\b.*\b(plant|capacity|unit|line)\b", r"\bcapex\b",
                                            r"\bnew (plant|facility|capacity)\b", r"\bcommercial production\b"], amount_sensitive=True),
    Rule("customer_loss", 58, "negative", [
        r"\b(biggest|largest|key|major|top) (customer|client)s?\b.*\b(shift\w*|leav\w+|exit\w*|insourc\w+|mov\w+) ?(away|out|to)?\b",
        r"\b(loses?|lost)\b.*\b(customer|client|contract)\b"]),
    Rule("approval_product", 50, "positive", [r"\busfda\b.*\b(approval|nod|eir)\b", r"\b(approval|nod)\b.*\b(launch|drug|product)\b",
                                              r"\blaunch(es|ed)?\b.*\b(product|drug|model)\b"], amount_sensitive=True),
    Rule("price_move_report", 45, "mixed", [r"\bshares? (surge|jump|rally|rallies|soar|crash|plunge|tank|slump|fall|rise)s?\b",
                                            r"\b(upper|lower) circuit\b", r"\b\d{1,2}(\.\d)?% (jump|surge|crash|fall|rally)\b",
                                            r"\bbiggest (1|one)-day\b", r"\bstocks? to watch\b"]),
    Rule("securitisation_assignment", 30, "mixed", [r"\bsecuriti[sz]ation\b", r"\bdirect assignment\b"]),
]

# When the key rule matches, the listed rules are dropped (they matched for the wrong reason).
SUPPRESSED_BY = {
    "securitisation_assignment": {"fund_raise"},
    "tax_or_penalty_order": {"order_win"},
}

# Procedural steps of something already known: cap at 40.
PROCEDURAL = [r"intimation of effective date", r"\beffective date of the scheme\b", r"\bscheme .* became effective\b",
              r"\b(extends?|revises?)\b.*\b(completion )?(timeline|deadline)\b"]
TRIAL = r"\b(pilot|trial|proof of concept|poc|mou)\b"

# Look-back pieces that mention big % moves but carry no fresh news.
REVIEW = [r"\bwinners and losers\b", r"\b(worst|best) performers\b", r"\byear-end\b", r"\byear in review\b",
          r"\bof the year\b", r"\bis now worth\b"]

PCT_MOVE = re.compile(r"(\d{1,3}(?:\.\d)?)\s?(?:%|percent)", re.I)

# Routine filings that almost never move a price: they cap the score.
NOISE = [
    r"\btrading window\b", r"\bnewspaper (publication|advertisement)\b", r"\bsustainability report\b",
    r"\bcode of conduct\b", r"\bloss of share certificate\b", r"\besop\b|\besos\b", r"\bregulation 74\s?\(5\)\b",
    r"\bcompliance certificate\b", r"\bregistrar and share transfer\b", r"\binvestor (meet|conference)\b.*\bintimation\b",
    r"\banalysts?/institutional investor meet\b", r"\bclosure of trading window\b", r"\bresubmission\b",
    r"\bcopy of (newspaper|advertisement)\b", r"\bpostal ballot\b", r"\bduplicate share\b", r"\bbrsr\b",
]

POS = r"\b(record|highest|jump|surge|rise|rises|rose|beat|upgrade|wins?|bags?|secures?|approval|growth|profit up|strong|rally)\b"
NEG = r"\b(loss|decline|fall|falls|fell|plunge|crash|downgrade|penalty|resign|cessation|default|fraud|warning|probe|lower circuit|miss|lower|impacted|weak|delay)\b"
# "up 29% YoY", "+23%" and "down 16.5%", "-8%": what the figures themselves say
UP = re.compile(r"\b(?:up|rises?|rose|grew|grows?|jumps?|climbs?|increased)\s+(?:by\s+)?\d+(?:\.\d+)?\s?%|(?<![\w.])\+\d+(?:\.\d+)?\s?%", re.I)
DOWN = re.compile(r"\b(?:down|declin\w+|fell|falls?|drops?|dropped|slips?|decreased)\s+(?:by\s+)?\d+(?:\.\d+)?\s?%|(?<![\w.])[-–]\d+(?:\.\d+)?\s?%", re.I)
# the channel says it outright: "NEGATIVE FOR DELHIVERY", "... In Focus - Positive"
SAID = re.compile(r"\b(positive|negative)\s+for\b|[-–:]\s*(positive|negative)\s*$", re.I)
NO_IMPACT = r"\b(no material impact|does not expect material impact|no impact on (the )?(operations|financial))\b"
FLASH = r"(#justin|#newsalert|#breaking|\bbreaking\b|\bexclusive\b|\bsources\b|\bcnbc-?tv18\b|\bet ?now\b|\bndtv profit\b|\bsays\b)"
MACRO = r"\b(rbi|repo rate|fed|tariff|gdp|inflation|fiscal deficit|budget|crude|rupee|fii|dii)\b"

AMOUNT_RX = re.compile(r"(?:₹|rs\.?|inr)\s*([\d,]+(?:\.\d+)?)\s*(crore|cr|lakh|lk|bn|billion|mn|million)?", re.I)
BARE_CR_RX = re.compile(r"\b([\d,]+(?:\.\d+)?)\s*(crore|cr)\b", re.I)            # "8,000 to 10,000 Cr"
USD_RX = re.compile(r"(?:us\$|usd|\$)\s*([\d,]+(?:\.\d+)?)\s*(bn|billion|b|mn|million|m)\b", re.I)
USD_INR = 90                                                                      # rough; update as needed


def amount_in_crore(text: str) -> float:
    """Largest money amount mentioned, in ₹ crore (rough)."""
    best = 0.0
    for num, unit in AMOUNT_RX.findall(text):
        try:
            v = float(num.replace(",", ""))
        except ValueError:
            continue
        u = (unit or "").lower()
        if u in ("crore", "cr"):
            cr = v
        elif u in ("lakh", "lk"):
            cr = v / 100
        elif u in ("bn", "billion"):
            cr = v * 100            # assume ₹ billion
        elif u in ("mn", "million"):
            cr = v / 10
        else:                        # plain rupees, e.g. "Rs. 39,73,66,470"
            if v < 1e5:              # "Rs 100-150 Cr" style range: the unit comes later
                continue
            cr = v / 1e7
        best = max(best, cr)
    for num, _ in BARE_CR_RX.findall(text):
        try:
            best = max(best, float(num.replace(",", "")))
        except ValueError:
            pass
    for num, unit in USD_RX.findall(text):
        try:
            v = float(num.replace(",", ""))
        except ValueError:
            continue
        mult = 1e9 if unit.lower() in ("bn", "billion", "b") else 1e6
        best = max(best, v * mult * USD_INR / 1e7)
    return best


@dataclass
class Verdict:
    score: int
    event_type: str
    direction: str
    reasons: list[str]

    @property
    def price_moving(self) -> bool:
        return self.score >= THRESHOLD


class Classifier(Protocol):
    def classify(self, item) -> Verdict: ...


class RuleClassifier:
    def classify(self, item) -> Verdict:
        text = item.full_text()
        low = text.lower()
        reasons, hits = [], []
        # "former SBI chairman says ..." is an outsider's opinion, not management commentary
        low_r = re.sub(r"\b(former|ex-)\s*(\S+\s+){0,3}?(ceo|md|cfo|chairman|founder)\b", "ex-official", low)
        for r in RULES:
            for p in r.patterns:
                if re.search(p, low_r):
                    hits.append(r)
                    reasons.append(f"{r.event} (matched '{p}')")
                    break
        drop = set().union(*(SUPPRESSED_BY.get(r.event, set()) for r in hits)) if hits else set()
        if drop:
            reasons = [x for x in reasons if x.split(" ", 1)[0] not in drop]
            hits = [r for r in hits if r.event not in drop]
        if not hits:
            score, event, direction = 10, "other", "unknown"
        else:
            primary = max(hits, key=lambda r: r.base)
            event, direction = primary.event, primary.direction
            score = primary.base + 5 * (len(hits) - 1)     # several signals together
            if any(r.amount_sensitive for r in hits):
                cr = amount_in_crore(text)
                if cr >= 500:
                    score += 15; reasons.append(f"large amount ~₹{cr:,.0f} cr")
                elif cr >= 100:
                    score += 8; reasons.append(f"amount ~₹{cr:,.0f} cr")
                elif 0 < cr < 25:
                    score -= 15; reasons.append(f"small amount ~₹{cr:,.1f} cr")

        if any(re.search(p, low) for p in PROCEDURAL):
            score = min(score, 40); reasons.append("procedural step of a known event (capped)")
        if hits and event == "price_move_report" and item.symbol:
            # size of today's move = first % in the headline (later % are often yearly figures)
            moves = [float(x) for x in PCT_MOVE.findall(item.headline.lower())[:1]]
            if any(re.search(p, low) for p in REVIEW):
                score = min(score, 30); reasons.append("look-back piece, no fresh news")
            elif re.search(r"\b(upper|lower) circuit\b", low) or any(5 <= m <= 60 for m in moves):
                score += 15; reasons.append(f"named stock with a big move ({max(moves) if moves else 'circuit'}%)")
        if hits and re.search(TRIAL, low):
            score -= 15; reasons.append("pilot/trial/MoU, not a firm order")
        if re.search(NO_IMPACT, low):
            score -= 15; reasons.append("filing says no material impact")
        if any(re.search(p, low) for p in NOISE):
            score = min(score, 20); event = event if hits else "routine"
            reasons.append("routine filing (capped)")

        is_tg = item.source.startswith("telegram")
        if is_tg:
            if re.search(FLASH, low):
                score += 8; reasons.append("flash/TV-style post")
            if not item.symbol and item.extra.get("unresolved_company"):
                score = min(score, 60)
                reasons.append(f"company '{item.extra['unresolved_company']}' not in symbol list")
            elif not item.symbol:
                if re.search(MACRO, low):
                    event = "macro" if event in ("other", "price_move_report") else event
                    score = min(score, 50); reasons.append("market-wide, no single stock")
                else:
                    score = min(score, 35); reasons.append("no listed company identified")
            if event == "price_move_report":
                reasons.append("reports a move that already happened")

        if direction in ("mixed", "unknown"):
            def lean(t):
                return (len(re.findall(POS, t)) + len(UP.findall(t))) - (len(re.findall(NEG, t)) + len(DOWN.findall(t)))
            way = lean(item.headline.lower()) or lean(low)            # the headline decides; the body only if it is silent
            if way:
                direction = "positive" if way > 0 else "negative"
        said = SAID.search(item.headline.strip())
        if said:
            direction = (said[1] or said[2]).lower()
            reasons.append(f"the post itself calls it {direction}")

        return Verdict(max(0, min(100, score)), event, direction, reasons)


class HybridClassifier:
    """Rules for everything; ask an LLM only for borderline scores.

    `llm` is any callable(item, rule_verdict) -> Verdict. Plug in Claude or a
    local model there; nothing in the pipeline changes.
    """
    def __init__(self, llm: Optional[Callable] = None, band=(35, 70)):
        self.rules = RuleClassifier()
        self.llm = llm
        self.band = band

    def classify(self, item) -> Verdict:
        v = self.rules.classify(item)
        if self.llm and self.band[0] <= v.score <= self.band[1]:
            try:
                return self.llm(item, v)
            except Exception as e:     # never lose an alert because the LLM failed
                v.reasons.append(f"llm error: {e}")
        return v


LLM_PROMPT = """You screen Indian stock market news for traders.
Item source: {source}  time: {time}  company: {company} ({symbol})
Headline: {headline}
Text: {text}
Rule engine said: score {score}, event {event}, reasons {reasons}.
Reply as JSON: {{"score": 0-100 likelihood this moves the stock >2% next session,
"event_type": "...", "direction": "positive|negative|mixed", "reason": "one line"}}"""


def apply(items, clf: Classifier | None = None):
    clf = clf or RuleClassifier()
    for it in items:
        v = clf.classify(it)
        it.score, it.event_type, it.direction, it.reasons = v.score, v.event_type, v.direction, v.reasons
        it.price_moving = v.price_moving
    return items
