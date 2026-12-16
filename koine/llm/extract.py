"""Deterministic rule-based English → (intent, slots, gist) extractor.

This is the brain of `MockProvider`: it stands in for the compiler LLM so that
tests and the demo need no network or API key. It is deliberately conservative:
it only emits a slot when the surface form is unambiguous, and everything else
stays in the gist. Real providers (M3) replace it behind the same JSON contract.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

GIST_MAX = 280

# Subject labels used by renderers; a subject that is only a label carries no topic.
INTENT_SUBJECT = {
    "inform": "Update", "request": "Request", "question": "Question", "answer": "Answer",
    "propose": "Proposal", "accept": "Confirmed", "decline": "Declined",
    "counter": "Counter-proposal",
    "schedule": "Meeting request", "pay_request": "Payment request", "pay_confirm": "Payment sent",
    "ack": "Received", "intro": "Introduction", "follow_up": "Following up",
}  # fmt: skip

# --- vocab ---------------------------------------------------------------
_WD = {
    "mon": 0, "monday": 0, "tue": 1, "tues": 1, "tuesday": 1, "wed": 2, "wednesday": 2,
    "thu": 3, "thur": 3, "thurs": 3, "thursday": 3, "fri": 4, "friday": 4,
    "sat": 5, "saturday": 5, "sun": 6, "sunday": 6,
}  # fmt: skip
_MO = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3, "apr": 4,
    "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7, "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9, "oct": 10, "october": 10, "nov": 11,
    "november": 11, "dec": 12, "december": 12,
}  # fmt: skip
_TZ = {
    "ct": "America/Chicago", "cst": "America/Chicago", "cdt": "America/Chicago",
    "central": "America/Chicago",
    "et": "America/New_York", "est": "America/New_York", "edt": "America/New_York",
    "eastern": "America/New_York",
    "pt": "America/Los_Angeles", "pst": "America/Los_Angeles", "pdt": "America/Los_Angeles",
    "pacific": "America/Los_Angeles",
    "mt": "America/Denver", "mst": "America/Denver", "mdt": "America/Denver",
    "utc": "UTC", "gmt": "UTC", "bst": "Europe/London", "uk time": "Europe/London",
    "london time": "Europe/London", "cet": "Europe/Berlin", "cest": "Europe/Berlin",
    "sgt": "Asia/Singapore", "jst": "Asia/Tokyo", "aest": "Australia/Sydney",
    "aedt": "Australia/Sydney", "aet": "Australia/Sydney", "ist": "Asia/Kolkata",
}  # fmt: skip

_WD_RE = r"(?:Mon(?:day)?|Tue(?:s(?:day)?)?|Wed(?:nesday)?|Thu(?:r(?:s(?:day)?)?)?|Fri(?:day)?|Sat(?:urday)?|Sun(?:day)?)"  # noqa: E501
_MO_RE = r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"  # noqa: E501
_TZ_RE = (
    r"(?:UK time|London time|C[SD]?T|E[SD]?T|P[SD]?T|M[SD]?T|UTC|GMT|BST|CES?T|SGT|JST|"
    r"AES?T|AEDT|AET|IST|Central|Eastern|Pacific|[A-Z][a-z]+/[A-Za-z_]+)"
)
_TIME_RE = (
    r"(?:(?P<h12>\d{1,2})(?::(?P<mi12>\d{2}))?\s*(?P<ap>[aApP])\.?[mM]\.?(?![A-Za-z])"
    r"|(?P<h24>[01]?\d|2[0-3]):(?P<mi24>[0-5]\d)(?!\d)"
    r"|(?P<noon>noon|midday|midnight))"
)
TIME_TZ = re.compile(rf"{_TIME_RE}(?:\s*(?P<tz>{_TZ_RE})\b)?")
DATE = re.compile(
    rf"(?P<iso>\b\d{{4}}-\d{{2}}-\d{{2}}\b)"
    rf"|(?:(?P<wd1>{_WD_RE}),?\s+)?(?P<d1>\d{{1,2}})(?:st|nd|rd|th)?\s+(?P<m1>{_MO_RE})\b\.?"
    rf"(?:,?\s+(?P<y1>\d{{4}}))?"
    rf"|(?:(?P<wd2>{_WD_RE}),?\s+)?(?P<m2>{_MO_RE})\.?\s+(?P<d2>\d{{1,2}})(?:st|nd|rd|th)?(?![\d:])"
    rf"(?:,?\s+(?P<y2>\d{{4}}))?"
    rf"|\b(?P<rel>today|tomorrow|tonight)\b"
    rf"|(?:\b(?:next|this|coming)\s+)?\b(?P<wd3>{_WD_RE})\b"
    rf"|\b(?P<usm>\d{{1,2}})/(?P<usd>\d{{1,2}})(?:/(?P<usy>\d{{2,4}}))?\b"
)
_TIME_AFTER = re.compile(rf"(?:,\s*|\s+)(?:at\s+|@\s*|from\s+)?{TIME_TZ.pattern}")
_TIME_BEFORE = re.compile(rf"{TIME_TZ.pattern}(?:,\s*|\s+)(?:on\s+)?$")

_CCY = r"(?:USD|EUR|GBP|CHF|JPY|SGD|AUD|CAD|HKD|CNY|INR|NZD|SEK|NOK|DKK)"
_NUM = r"(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"


def _mult(i: int) -> str:
    return rf"(?:\s?(?P<m{i}>k|K|mm|MM|m|M|bn|BN)\b|\s(?P<mw{i}>thousand|million|billion)\b)?"


MONEY = re.compile(
    rf"(?P<sym>US\$|\$|€|£|¥)\s?(?P<n1>{_NUM}){_mult(1)}"
    rf"|\b(?P<code>{_CCY})\s?(?P<n2>{_NUM}){_mult(2)}"
    rf"|\b(?P<n3>{_NUM}){_mult(3)}\s?(?P<code3>{_CCY}|dollars|euros|pounds)\b"
)
_MULTS = {
    "k": 1000, "thousand": 1000, "m": 1_000_000, "mm": 1_000_000, "million": 1_000_000,
    "bn": 1_000_000_000, "billion": 1_000_000_000,
}  # fmt: skip
_SYM = {"$": "USD", "US$": "USD", "€": "EUR", "£": "GBP", "¥": "JPY"}
_WORD_CCY = {"dollars": "USD", "euros": "EUR", "pounds": "GBP"}

_QUNITS = (
    r"business days|working days|basis points|percent|%|bps|seats?|licen[cs]es?|users?|units?|"
    r"pallets?|boxes|cases|kg|lbs?|tonnes?|tons?|TB|GB|MB|PB|shares|RSUs|options|contracts|lots|"
    r"pcs|pieces|employees|people|attendees|guests|nodes|GPUs?|servers|months?|years?|pages|"
    r"records|rows|SKUs?|vehicles|trucks|containers|sq ft|square feet|miles|km"
)
QTY = re.compile(rf"(?<![\w.$€£])(?P<n>{_NUM})(?:\s?|-)(?P<u>{_QUNITS})(?:(?<=%)|\b)")
_DUR_UNIT = r"(?P<u>seconds?|secs?|minutes?|mins?|hours?|hrs?|days?|weeks?|wks?)"
DUR = re.compile(rf"(?<![\w.$€£])(?P<n>\d+(?:\.\d+)?|an?|one|half an?)[\s-]?{_DUR_UNIT}\b", re.I)
_DUR_SECS = {
    "sec": 1,
    "min": 60,
    "hou": 3600,
    "hr": 3600,
    "day": 86400,
    "wee": 604800,
    "wk": 604800,
}

URL = re.compile(r"https?://[^\s<>()]+[^\s<>().,;:!?'\"]")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
LABELREF = re.compile(
    r"(?i:(?:reference|ref|confirmation|tracking|account|order|ticket|case)\s"
    r"(?:number|no\.?|#|code|id))(?:\s(?i:is)|:)?\s(?P<v>[A-Z0-9][A-Z0-9 -]{4,}[A-Z0-9])"
)
IDREF = re.compile(
    r"(?<![\w#/])(?:#[A-Z0-9][A-Z0-9-]{2,}|[A-Z]{1,6}-\d{2,}(?:[-/][A-Z0-9]+)*|[A-Z]{2,6}\d{3,})\b"
)
PHONE = re.compile(r"\+\d{1,3}[\s-]?\(?\d{1,4}\)?(?:[\s-]?\d{2,4}){2,4}|\(\d{3}\)\s?\d{3}-\d{4}")

_NAMEW = r"[A-Z][a-z]+(?:[-'][A-Z]?[a-z]+)?"
_NAME = rf"(?:(?:Dr|Mr|Ms|Mrs)\.\s)?{_NAMEW}(?:\s{_NAMEW}){{1,2}}"
ENTITY = [
    re.compile(rf"(?P<name>{_NAME})\s\((?P<role>[^()⟦⟧\n]{{2,50}})\)"),
    re.compile(
        rf"(?P<name>{_NAME}),\s(?:our|their|my|the)\s(?P<role>[A-Za-z][A-Za-z &-]{{1,40}}?)"
        rf"(?=[,.;)]|$)"
    ),
    re.compile(
        rf"(?i:our|their|my)\s(?P<role>[A-Za-z][A-Za-z &-]{{1,30}}?),\s"
        rf"(?P<name>{_NAME})(?=[,.;)\s])"
    ),
    re.compile(
        rf"(?i:introduce you to|introducing|loop(?:ing)? in|cc'?ing|connect you with|"
        rf"speak with|meet with|reach out to|contact:)\s(?P<name>{_NAME})"
    ),
]
PLACE = [
    re.compile(r"(?:via|over|on)\s(?P<p>Microsoft Teams|Teams|Zoom|Google Meet|Webex)\b"),
    re.compile(
        r"(?:at|in)\s(?P<p>(?:our|the|their)\s(?:[A-Z][\w&'-]*\s){1,3}"
        r"(?:office|offices|HQ|headquarters|campus|hotel|building))\b"
    ),
    re.compile(r"(?:at|in)\s(?P<p>(?:Conference\s)?Room\s[A-Z0-9][\w-]*)"),
    re.compile(r"(?i:where|location|venue):\s(?P<p>[^\n.;⟦⟧]{2,60})"),
]
TOPIC = re.compile(
    r"(?i:\babout|\bregarding|\bconcerning|\bre:|\bto discuss|topic:)\s"
    r"(?P<t>[^.?!;:,\n⟦⟧()]{3,80}?)"
    r"(?=\s*(?:[.?!;:,\n(]|$)|\s(?:and|so|but|if|before|by|with|next|this|on|at|for|today)\b)"
)
_PRONOUNS = {"it", "this", "that", "you", "us", "them", "him", "her", "me", "what", "how"}

GREETING = re.compile(
    r"^\s*(?:(?:hi|hello|hey|dear|good (?:morning|afternoon|evening)|greetings)\b[^\n,]{0,40},?"
    r"|(?:team|all|everyone|folks)\s*,)\s*$",
    re.I,
)
INLINE_GREETING = re.compile(r"^\s*(?:hi|hello|hey|dear)\s+[^,\n]{1,30},\s+", re.I)
VALEDICTION = re.compile(
    r"\s*(?i:best(?: regards| wishes)?|regards|kind regards|warm regards|warmly|thanks|thank you|"
    r"many thanks|cheers|sincerely|yours sincerely|yours truly|all the best|talk soon|talk then|"
    r"danke|thx|br|respectfully)[ ,.!]*(?:[A-Z][\w.'-]*(?: [A-Z][\w.'-]*)?)?\s*"
)
SIGNATURE = re.compile(r"[A-Z][\w.'&-]*(?: (?:[A-Z&][\w.'&-]*|of|at))*(?:, [A-Z][\w .'&-]*)?")
PLEASANTRY = [
    r"^(?:i )?hope (?:you|this|all|everything)\b",
    r"^thanks?(?: you)?(?: so much| again)?(?: for [^.]*)?[.!]?$",
    r"^(?:please )?(?:let me know|feel free to reach out) if you have any questions",
    r"^looking forward",
    r"^great (?:meeting|talking|speaking|to meet)",
    r"^happy to (?:help|walk through|discuss|answer)",
    r"^apologies for",
    r"^see you then",
    r"^have a (?:great|good|nice)",
]
_PLEASANTRY = [re.compile(p, re.I) for p in PLEASANTRY]

INTENT_RULES: list[tuple[str, str]] = [
    ("pay_confirm",
     r"payment (?:has been |was )?(?:sent|made|completed|initiated|processed|remitted)|"
     r"(?:we|i)(?:'ve| have)? (?:paid|wired|remitted|transferred)\b|"
     r"sent (?:a|the) (?:wire|payment|transfer)|wire (?:was |has been )?sent|paid in full"),
    ("pay_request",
     r"\binvoice\b|please (?:pay|remit|process (?:the )?payment)|process payment|"
     r"payment (?:is )?due|amount due|outstanding balance|past due|overdue|kindly remit"),
    ("inform", r"^(?:fyi|heads up|reminder|just a reminder)\b|\b(?:fyi|heads up)\b"),
    ("intro", r"\bintroduc(?:e|ing)\b|want you to meet|connecting you"),
    ("decline",
     r"\bunfortunately\b|(?:have to|must|will) (?:pass|decline)|\bunable to\b|not able to|"
     r"can(?:'|no)t make|won't be able|respectfully decline"),
    ("counter",
     r"\bcounter(?:-?offer|proposal)?\b|\binstead\b|\bhow about\b|could we do|we could do|"
     r"would you consider|can we push|alternatively"),
    ("accept",
     r"\b(?:we|i) (?:can |will |hereby |happily )?accept\b|\baccepted\b|\bagreed\b|"
     r"sounds good|\bconfirm(?:ed|ing)? (?:that )?\{when\}|works for (?:me|us)|\{when\} works|"
     r"happy to proceed|\bapproved\b|let's do it|we're in\b"),
    ("schedule",
     r"can we (?:meet|talk|chat|connect|hop on|get)|let's (?:meet|schedule|set up|find)|"
     r"set up an? (?:\{\w+\} )?(?:call|meeting|time)|schedule (?:a|an|the)\b|"
     r"are you (?:free|available)|(?:would|does|will) .{0,50}\bwork\b|find (?:a )?time|"
     r"book (?:a|some) time|do you have (?:\{duration\}|time)|meeting request"),
    ("propose", r"\bpropos(?:e|al)\b|\boffer\b|\bquote\b|our terms|\bsuggest\b"),
    ("follow_up",
     r"following up|follow(?:ing)?-up|checking in|circling back|bumping|any update|"
     r"wanted to check"),
    ("ack", r"\breceived\b|\bgot it\b|\bnoted\b|\backnowledge"),
    ("request",
     r"\b(?:could|can|would|will) you(?: please)? (?:send|share|provide|review|sign|forward|"
     r"process|refund|update|submit|prepare|introduce|approve|return)\b|"
     r"\bplease (?:send|share|provide|review|sign|forward|refund|update|submit|prepare|approve|"
     r"return)\b"),
    ("question",
     r"\?.*$|^(?:what|when|where|who|why|how|does|do|is|are|can|could|would|will)\b.*\?"),
    ("request", r"\bplease\b|could you|can you|would you|kindly|need you to|\brequest"),
]  # fmt: skip
_INTENT_RULES = [(n, re.compile(p, re.I | re.S)) for n, p in INTENT_RULES]


@dataclass
class Extraction:
    intent: str
    slots: dict[str, dict[str, Any]]
    gist: str
    urgency: int = 0
    reply_by: str | None = None
    subject: str | None = None
    debug: dict[str, Any] = field(default_factory=dict)

    def as_json(self) -> dict[str, Any]:
        return {
            "intent": self.intent,
            "slots": self.slots,
            "gist": self.gist,
            "urgency": self.urgency,
            "reply_by": self.reply_by,
        }


# --- helpers -------------------------------------------------------------
def _token(i: int) -> str:
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return f"⟦{s}⟧"


class _Work:
    """Working text in which extracted spans are replaced by ⟦X⟧ tokens."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.items: list[tuple[str, dict[str, Any], str]] = []  # (token, slot, base name)

    def take(self, start: int, end: int, slot: dict[str, Any], name: str) -> str:
        tok = _token(len(self.items))
        self.items.append((tok, slot, name))
        self.text = self.text[:start] + tok + self.text[end:]
        return tok

    def sub_all(self, rx: re.Pattern[str], fn) -> None:
        """Replace matches right-to-left; fn(match) -> (slot, name) | None."""
        for m in reversed(list(rx.finditer(self.text))):
            r = fn(m)
            if r:
                start, end, slot, name = r if len(r) == 4 else (m.start(), m.end(), *r)
                self.take(start, end, slot, name)

    def before(self, pos: int, n: int = 40) -> str:
        return self.text[max(0, pos - n) : pos].lower()


def _norm_num(n: str, mult: str | None = None) -> str:
    n = n.replace(",", "")
    if not mult:
        return n
    d = Decimal(n) * _MULTS[mult.lower()]
    return format(d.normalize(), "f")


def _nearest_year(ref: date, month: int, day: int) -> date | None:
    best = None
    for y in (ref.year - 1, ref.year, ref.year + 1):
        try:
            d = date(y, month, day)
        except ValueError:
            continue
        if best is None or abs((d - ref).days) < abs((best - ref).days):
            best = d
    return best


def _resolve_date(m: re.Match[str], ref: datetime) -> date | None:
    g = m.groupdict()
    today = ref.date()
    if g["iso"]:
        return date.fromisoformat(g["iso"])
    if g["d1"] or g["d2"]:
        day = int(g["d1"] or g["d2"])
        mon = _MO[(g["m1"] or g["m2"]).lower().rstrip(".")]
        yr = g["y1"] or g["y2"]
        if yr:
            try:
                return date(int(yr), mon, day)
            except ValueError:
                return None
        return _nearest_year(today, mon, day)
    if g["rel"]:
        return today + timedelta(days=1 if g["rel"].lower() == "tomorrow" else 0)
    if g["wd3"]:
        wd = _WD[g["wd3"].lower()]
        ahead = (wd - today.weekday()) % 7 or 7
        return today + timedelta(days=ahead)
    if g["usm"]:
        mon, day = int(g["usm"]), int(g["usd"])
        if not (1 <= mon <= 12 and 1 <= day <= 31):
            return None
        if g["usy"]:
            y = int(g["usy"])
            y = y + 2000 if y < 100 else y
            try:
                return date(y, mon, day)
            except ValueError:
                return None
        return _nearest_year(today, mon, day)
    return None


def _resolve_time(m: re.Match[str]) -> tuple[time, str | None] | None:
    g = m.groupdict()
    if g.get("noon"):
        t = time(0, 0) if g["noon"].lower() == "midnight" else time(12, 0)
    elif g.get("h12"):
        h, mi = int(g["h12"]), int(g["mi12"] or 0)
        if not 1 <= h <= 12:
            return None
        pm = g["ap"].lower() == "p"
        h = (h % 12) + (12 if pm else 0)
        t = time(h, mi)
    elif g.get("h24") is not None:
        t = time(int(g["h24"]), int(g["mi24"]))
    else:
        return None
    tz = g.get("tz")
    tzname = None
    if tz:
        tzname = _TZ.get(tz.lower()) or tz
        try:
            ZoneInfo(tzname)
        except Exception:
            tzname = None
    return t, tzname


def _strip_envelope(text: str) -> tuple[str | None, str]:
    """Split off subject, greeting and sign-off. Returns (subject, body)."""
    lines = text.strip().splitlines()
    subject = None
    if lines and lines[0].lower().startswith("subject:"):
        subject = re.sub(r"^(?:(?:re|fwd?):\s*)+", "", lines[0][8:].strip(), flags=re.I)
        lines = lines[1:]
    while lines and not lines[0].strip():
        lines.pop(0)
    if lines and GREETING.match(lines[0]):
        lines.pop(0)
    elif lines:
        lines[0] = INLINE_GREETING.sub("", lines[0])
    paras = [p.strip() for p in re.split(r"\n\s*\n", "\n".join(lines)) if p.strip()]
    # sign-off: trailing short paragraph(s) that start with a valediction or are just a name
    while len(paras) > 1:
        last = [ln.strip() for ln in paras[-1].splitlines()]
        short = all(len(ln.split()) <= 6 for ln in last) and len(last) <= 3
        if short and (
            VALEDICTION.fullmatch(last[0])
            or (len(last) == 1 and SIGNATURE.fullmatch(last[0]) and len(last[0].split()) <= 4)
        ):
            paras.pop()
            continue
        break
    if paras:  # trailing bare name line glued to the last paragraph ("...shuffle.\nMarcus")
        last = paras[-1].splitlines()
        if len(last) > 1 and re.fullmatch(r"[A-Z][a-z]+(?: [A-Z][a-z]+)?", last[-1].strip()):
            paras[-1] = "\n".join(last[:-1])
    body = "\n\n".join(paras)
    return subject, body


def _sentences(text: str) -> list[str]:
    text = re.sub(r"\s+", " ", text).strip()
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z⟦\"'(])", text)
    return [p.strip() for p in parts if p.strip()]


# --- main ----------------------------------------------------------------
def extract(text: str, ref_time: datetime, default_tz: str) -> Extraction:
    """English email → intent, typed slots (JSON-schema shaped), gist with {slot} refs."""
    ref = ref_time.astimezone(ZoneInfo(default_tz))
    subject, body = _strip_envelope(text)
    w = _Work(body)

    # 1. references (before numbers so ids are not read as amounts or dates)
    w.sub_all(URL, lambda m: ({"t": "ref", "value": m.group(0)}, "url"))
    w.sub_all(EMAIL, lambda m: ({"t": "ref", "value": m.group(0)}, "email"))
    w.sub_all(
        LABELREF,
        lambda m: (m.start("v"), m.end("v"), {"t": "ref", "value": m.group("v")}, "ref"),
    )
    w.sub_all(IDREF, lambda m: ({"t": "ref", "value": m.group(0)}, "ref"))
    w.sub_all(PHONE, lambda m: ({"t": "ref", "value": m.group(0)}, "phone"))

    # 2. money
    def money(m: re.Match[str]):
        g = m.groupdict()
        if g["n1"]:
            n, mult, ccy = g["n1"], g["m1"] or g["mw1"], _SYM[g["sym"]]
        elif g["n2"]:
            n, mult, ccy = g["n2"], g["m2"] or g["mw2"], g["code"]
        else:
            n, mult = g["n3"], g["m3"] or g["mw3"]
            ccy = _WORD_CCY.get(g["code3"].lower(), g["code3"])
        ctx = w.before(m.start(), 45) + " " + w.text[m.end() : m.end() + 12].lower()
        name = "amount"
        if re.search(r"\bbudget", ctx):
            name = "budget"
        elif re.search(r"\b(?:price|priced|costs?|quote|fees?|rate|salary|per|valued)\b", ctx):
            name = "price"
        return {"t": "money", "amount": _norm_num(n, mult), "ccy": ccy}, name

    w.sub_all(MONEY, money)

    # 3. date-times
    def dt(m: re.Match[str]):
        d = _resolve_date(m, ref)
        if d is None:
            return None
        start, end = m.start(), m.end()
        tm = _TIME_AFTER.match(w.text, end)
        tinfo = _resolve_time(tm) if tm else None
        if tinfo:
            end = tm.end()
        else:
            tb = _TIME_BEFORE.search(w.text[:start])
            tinfo = _resolve_time(tb) if tb else None
            if tinfo:
                start = tb.start()
        ctx = w.before(start, 30)
        name = "deadline" if re.search(
            r"\b(?:by|due|before|deadline|no later than|until|valid until|expires?(?: on)?)\s*"
            r"(?:on\s+)?$", ctx) else "when"  # fmt: skip
        if tinfo:
            t, tz = tinfo
            tz = tz or default_tz
            local = datetime.combine(d, t, tzinfo=ZoneInfo(tz))
            slot = {"t": "datetime", "value": local.isoformat(), "tz": tz}
        else:
            slot = {"t": "datetime", "value": d.isoformat(), "tz": None}
        return start, end, slot, name

    w.sub_all(DATE, dt)

    # 4. quantities (incl. %, months/years, business days) then durations
    def qty(m: re.Match[str]):
        u = m.group("u")
        n = _norm_num(m.group("n"))
        u = {"percent": "%", "basis points": "bps"}.get(u.lower(), u)
        if u.lower() in ("month", "year", "months", "years"):
            u = u.lower().rstrip("s") + ("" if n == "1" else "s")
        name = "rate" if u == "%" else "qty"
        return {"t": "qty", "value": n, "unit": u}, name

    w.sub_all(QTY, qty)

    def dur_secs(m: re.Match[str]) -> int:
        n = m.group("n").lower()
        val = (
            Decimal("0.5") if n.startswith("half") else Decimal(1 if n in ("a", "an", "one") else n)
        )
        unit = m.group("u").lower()
        return int(val * _DUR_SECS[next(k for k in _DUR_SECS if unit.startswith(k))])

    durs = list(DUR.finditer(w.text))
    groups: list[list[re.Match[str]]] = []
    for m in durs:  # merge "1 hour 30 minutes" / "1 hour and 30 minutes"
        if groups and re.fullmatch(r"\s+(?:and\s+)?", w.text[groups[-1][-1].end() : m.start()]):
            groups[-1].append(m)
        else:
            groups.append([m])
    for g in reversed(groups):
        w.take(g[0].start(), g[-1].end(), {"t": "duration", "seconds": sum(map(dur_secs, g))},
               "duration")  # fmt: skip

    # 5. entities, places, topic
    for rx in ENTITY:
        w.sub_all(
            rx,
            lambda m: (
                m.start("name"), m.end() if "role" in m.groupdict() else m.end("name"),
                {"t": "entity", "name": m.group("name"),
                 "role": (m.group("role").strip() if m.groupdict().get("role") else None)},
                "contact",
            ),
        )  # fmt: skip
    for rx in PLACE:
        w.sub_all(
            rx,
            lambda m: (
                m.start("p"),
                m.end("p"),
                {"t": "place", "name": m.group("p").strip()},
                "where",
            ),
        )  # noqa: E501
    tm_ = TOPIC.search(w.text)
    if tm_:
        t = tm_.group("t").strip()
        if t.split()[0].lower() not in _PRONOUNS and not t[0].isdigit() and len(t.split()) <= 9:
            w.take(tm_.start("t"), tm_.start("t") + len(tm_.group("t").rstrip()),
                   {"t": "text", "value": t}, "topic")  # fmt: skip
    if subject and not any(s["t"] == "text" and n == "topic" for _, s, n in w.items):
        subj = subject.strip()
        for label in INTENT_SUBJECT.values():  # "Meeting request: X" -> "X"; bare label -> none
            if subj.lower() == label.lower():
                subj = ""
            elif subj.lower().startswith(label.lower() + ":"):
                subj = subj[len(label) + 1 :].strip()
        if subj and len(subj) <= 140:
            w.items.append(("", {"t": "text", "value": subj}, "topic"))

    # 6. name slots (dedupe identical values), build gist with {name} refs
    slots: dict[str, dict[str, Any]] = {}
    tok2name: dict[str, str] = {}
    seen: dict[tuple, str] = {}
    for tok, slot, base in sorted(w.items, key=lambda it: _pos(w.text, it[0])):
        key = tuple(sorted((k, v) for k, v in slot.items()))
        if key in seen:
            tok2name[tok] = seen[key]
            continue
        name, i = base, 2
        while name in slots:
            name, i = f"{base}{i}", i + 1
        slots[name] = slot
        seen[key] = name
        if tok:
            tok2name[tok] = name
    marked = w.text
    for tok, name in tok2name.items():
        marked = marked.replace(tok, "{" + name + "}")

    intent = _intent(marked, slots)
    gist = _gist(marked)
    urgency = _urgency(body)
    reply_by = None
    rb = re.search(
        r"(?:reply|respond|confirm|let (?:me|us) know|get back to (?:me|us)|response)[^.]{0,30}"
        r"\bby\s+\{(\w+)\}", marked, re.I)  # fmt: skip
    if rb and rb.group(1) in slots and slots[rb.group(1)]["t"] == "datetime":
        v = slots[rb.group(1)]
        reply_by = v["value"] if "T" in v["value"] else f"{v['value']}T17:00:00"
    return Extraction(intent, slots, gist, urgency, reply_by, subject)


def _pos(text: str, tok: str) -> int:
    i = text.find(tok) if tok else -1
    return i if i >= 0 else len(text) + 1


def _intent(marked: str, slots: dict[str, dict[str, Any]]) -> str:
    has_dt = any(s["t"] == "datetime" for s in slots.values())
    flat = re.sub(r"\s+", " ", marked).strip()
    for name, rx in _INTENT_RULES:
        if name == "schedule" and not has_dt and "{duration}" not in flat:
            continue
        if name == "ack" and ("?" in flat or len(flat) > 260):
            continue
        if rx.search(flat):
            return name
    return "inform"


def _urgency(body: str) -> int:
    b = body.lower()
    if re.search(r"\burgent\b|\basap\b|\bimmediately\b", b):
        return 3
    if re.search(r"\btoday\b|\beod\b|end of day|time-sensitive", b):
        return 2
    if re.search(r"this week|at your earliest|\bsoon\b", b):
        return 1
    return 0


def _gist(marked: str) -> str:
    sents = [s for s in _sentences(marked) if "{" in s or not any(p.search(s) for p in _PLEASANTRY)]
    gist = " ".join(sents)
    if len(gist) <= GIST_MAX:
        return gist
    # keep sentences carrying slot refs first, in original order, then fill
    keep = [i for i, s in enumerate(sents) if "{" in s]
    rest = [i for i in range(len(sents)) if i not in keep]
    chosen: list[int] = []
    total = 0
    for i in keep + rest:
        if total + len(sents[i]) + 1 <= GIST_MAX:
            chosen.append(i)
            total += len(sents[i]) + 1
    gist = " ".join(sents[i] for i in sorted(chosen))
    if not gist:
        gist = sents[0][: GIST_MAX - 1].rsplit(" ", 1)[0] + "…"
    return gist
