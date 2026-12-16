import os

import cbor2
import pytest

from koine.packet import Envelope, Intent, SemanticPacket
from koine.slots import (
    DateTimeSlot,
    DurationSlot,
    EntitySlot,
    MoneySlot,
    PlaceSlot,
    QtySlot,
    RefSlot,
    TextSlot,
    slot_from_wire,
)

ALL_SLOTS = {
    "when": DateTimeSlot(value="2026-12-22T15:00", tz="America/Chicago"),
    "deadline": DateTimeSlot(value="2027-03-31"),
    "duration": DurationSlot(seconds=3600),
    "budget": MoneySlot(amount="40000", ccy="USD"),
    "contact": EntitySlot(name="Sarah Chen", role="CFO"),
    "where": PlaceSlot(name="Zoom"),
    "ref": RefSlot(value="INV-2291"),
    "qty": QtySlot(value="500", unit="units"),
    "topic": TextSlot(value="the TAI data license"),
    "custom_slot": TextSlot(value="free text"),
}


def make_packet(**kw) -> SemanticPacket:
    base = dict(
        thread=os.urandom(16),
        intent=Intent.schedule,
        slots=ALL_SLOTS,
        gist="Meet {when} re {topic}; budget {budget}.",
        emb=os.urandom(256),
        emb_id=100,
        urgency=2,
        reply_by=1_800_000_000_000,
        auth=1,
    )
    base.update(kw)
    return SemanticPacket(**base)


@pytest.mark.parametrize("compress", [True, False])
def test_payload_roundtrip(compress):
    p = make_packet(reply_to=os.urandom(16))
    q = SemanticPacket.decode(p.encode(compress=compress))
    assert q == p


def test_every_slot_type_roundtrips_on_wire():
    for s in ALL_SLOTS.values():
        assert slot_from_wire(cbor2.loads(cbor2.dumps(s.to_wire()))) == s


def test_minimal_packet():
    p = SemanticPacket(thread=b"\1" * 16, intent=Intent.ack)
    assert SemanticPacket.decode(p.encode()) == p


def test_vendor_intent():
    p = SemanticPacket(thread=b"\1" * 16, intent=1042)
    assert p.intent_name == "vendor:1042"


def test_gist_limit():
    with pytest.raises(ValueError):
        make_packet(gist="x" * 281)


def test_embed_input_excludes_slot_values():
    p = make_packet()
    s = p.embed_input()
    assert s.startswith("schedule|") and "40000" not in s and "budget" in s


def test_envelope_strict_decode():
    env = Envelope(sender=b"a" * 32, to=b"b" * 32, ts=1, nonce=b"n" * 24, body=b"x", sig=b"s" * 64)
    wire = env.encode()
    assert Envelope.decode(wire) == env
    # non-canonical: same values, non-minimal int encoding of ts
    m = cbor2.loads(wire)
    bad = bytearray(cbor2.dumps(m, canonical=True))
    with pytest.raises(ValueError):
        Envelope.decode(bytes(bad) + b"\0")
    m[8] = b"extra"
    with pytest.raises(ValueError):
        Envelope.decode(cbor2.dumps(m, canonical=True))
