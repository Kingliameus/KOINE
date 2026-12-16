from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from koine.llm.extract import extract

REF = datetime(2026, 12, 16, 10, 0, tzinfo=ZoneInfo("America/Chicago"))  # a Wednesday


def slots(text):
    return list(extract(text, REF, "America/Chicago").slots.values())


@pytest.mark.parametrize(
    "text,amount,ccy",
    [
        ("Budget $40k.", "40000", "USD"),
        ("about $1.2M total", "1200000", "USD"),
        ("cap of $2 million", "2000000", "USD"),
        ("EUR 18,750 due", "18750", "EUR"),
        ("costs 5,000 USD", "5000", "USD"),
        ("£86,400 ex VAT", "86400", "GBP"),
        ("$1,249.99 charged", "1249.99", "USD"),
    ],
)
def test_money(text, amount, ccy):
    s = [x for x in slots(text) if x["t"] == "money"]
    assert s == [{"t": "money", "amount": amount, "ccy": ccy}]


@pytest.mark.parametrize(
    "text,value",
    [
        ("Tuesday 3pm CT", "2026-12-22T15:00:00-06:00"),
        ("Tue 22 Dec 2026, 15:00 CT", "2026-12-22T15:00:00-06:00"),
        ("3pm CT on Tuesday", "2026-12-22T15:00:00-06:00"),
        ("on 12/22 at 9:30 am", "2026-12-22T09:30:00-06:00"),
        ("tomorrow at noon", "2026-12-17T12:00:00-06:00"),
    ],
)
def test_datetimes(text, value):
    s = [x for x in slots(text) if x["t"] == "datetime"]
    assert s[0]["value"] == value


def test_date_only_and_nearest_year():
    assert slots("by March 31")[0]["value"] == "2027-03-31"
    assert slots("charged on December 14")[0]["value"] == "2026-12-14"


def test_duration_combo():
    s = slots("allow 1 hour 30 minutes")
    assert s == [{"t": "duration", "seconds": 5400}]


def test_ids_not_read_as_dates_or_money():
    s = slots("Per SOW-2026-04 and INV-3310.")
    assert [x["t"] for x in s] == ["ref", "ref"]


def test_greeting_and_signoff_stripped():
    e = extract("Hi Bob,\n\nAll good here.\n\nBest,\nWill", REF, "UTC")
    assert e.gist == "All good here."


def test_reply_by():
    e = extract("Please reply by December 23 to confirm.", REF, "America/Chicago")
    assert e.reply_by == "2026-12-23T17:00:00"
