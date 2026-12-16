"""M2: interpreter, router, handlers, policy and store — in-process transport."""

import logging
import os
import stat

import pytest

from koine.crypto import build_envelope
from koine.identity import Identity
from koine.interpreter import Rejected
from koine.node import Node
from koine.packet import Intent, SemanticPacket
from koine.slots import MoneySlot, RefSlot

from .helpers import make_pair

MEETING = "Can we meet Tuesday 3pm CT about the TAI data license? Budget $40k."


@pytest.fixture
def pair(tmp_path):
    return make_pair(tmp_path)


def test_meeting_request_counter_flow(pair):
    a, b, _ = pair
    out = a.send_text("Bob", MEETING)
    assert out.status == "sent" and out.result.detail["route"] == "scheduler"
    assert out.wire_bytes <= 1024

    bob_in = b.store.inbox()
    assert bob_in[0]["handled_by"] == "scheduler" and "auto-sent counter" in bob_in[0]["note"]

    alice_in = a.store.inbox()
    assert len(alice_in) == 1 and alice_in[0]["intent"] == "counter"
    body = alice_in[0]["body"]
    assert "Tue 22 Dec 2026, 16:00 CT" in body or "16:00 CT" in body  # next free slot
    assert "the TAI data license" in body

    drafts = a.store.drafts("pending")
    assert len(drafts) == 1 and drafts[0]["risk"] == "commitment"
    sent = a.approve(drafts[0]["id"])
    assert sent.pkt.intent == Intent.accept and sent.pkt.auth == 0
    assert b.availability().busy and "Alice" in b.availability().busy[0]["label"]
    assert a.availability().busy  # Alice's calendar booked too


def test_threads_are_linked(pair):
    a, b, _ = pair
    a.send_text("Bob", MEETING)
    rows = a.store.packets()
    assert len({r["thread"] for r in rows}) == 1
    counter = [r for r in rows if r["direction"] == "in"][0]
    sent = [r for r in rows if r["direction"] == "out"][0]
    assert counter["reply_to"] == sent["id"]


def _raw(a: Node, b: Node, pkt: SemanticPacket, **kw) -> bytes:
    return build_envelope(a.identity, b.identity.ed_pub, pkt, **kw).encode()


def _pkt(intent=Intent.inform, **kw) -> SemanticPacket:
    return SemanticPacket(thread=os.urandom(16), intent=intent, gist=kw.pop("gist", "hello"), **kw)


def test_replayed_nonce_rejected(pair):
    a, b, _ = pair
    wire = _raw(a, b, _pkt())
    b.receive(wire)
    with pytest.raises(Rejected) as e:
        b.receive(wire)
    assert e.value.status == 409


@pytest.mark.parametrize("skew_ms", [-11 * 60_000, 11 * 60_000])
def test_timestamp_window(pair, skew_ms):
    from koine.crypto import now_ms

    a, b, _ = pair
    with pytest.raises(Rejected) as e:
        b.receive(_raw(a, b, _pkt(), ts=now_ms() + skew_ms))
    assert "window" in e.value.reason
    b.receive(_raw(a, b, _pkt(), ts=now_ms() - 9 * 60_000))  # inside window: fine


def test_tampered_envelope_rejected(pair):
    a, b, _ = pair
    wire = bytearray(_raw(a, b, _pkt()))
    for i in (5, len(wire) // 2, len(wire) - 3):
        bad = bytearray(wire)
        bad[i] ^= 0x40
        with pytest.raises(Rejected):
            b.receive(bytes(bad))


def test_unknown_sender_quarantined(pair, tmp_path):
    _, b, t = pair
    Node.init(tmp_path / "eve", "Eve", port=3, tz="UTC", emb_id=900)
    eve = Node(tmp_path / "eve", transport=t)
    eve.add_contact(b.did, b.config.endpoint, "Bob")
    out = eve.send_text("Bob", MEETING)  # mints 12-bit postage by default
    assert out.result.detail["status"] == "quarantined"
    row = b.store.inbox()[0]
    assert row["needs_approval"] == 1 and row["handled_by"] == "human_inbox"
    assert not b.store.drafts("pending") and not b.availability().busy  # no auto-handling


def test_unknown_sender_needs_postage(pair):
    _, b, _ = pair
    stranger = Identity.generate()
    wire = build_envelope(stranger, b.identity.ed_pub, _pkt(), postage_bits=0).encode()
    with pytest.raises(Rejected) as e:
        b.receive(wire)
    assert e.value.status == 402


def test_blocked_sender_dropped(pair):
    a, b, _ = pair
    b.store.set_trust(a.did, "blocked")
    with pytest.raises(Rejected) as e:
        b.receive(_raw(a, b, _pkt()))
    assert e.value.status == 403


def test_misaddressed_rejected(pair):
    a, b, _ = pair
    wire = build_envelope(a.identity, a.identity.ed_pub, _pkt()).encode()
    with pytest.raises(Rejected):
        b.receive(wire)


def test_unknown_emb_id_falls_back(pair):
    a, b, _ = pair
    pkt = a.compile(MEETING)
    pkt.emb, pkt.emb_id = os.urandom(97), 4242
    res = b.receive(_raw(a, b, pkt))
    assert res["fallback"] is True and res["route"] == "scheduler"


def test_missing_emb_falls_back(pair):
    a, b, _ = pair
    pkt = a.compile(MEETING)
    pkt.emb = pkt.emb_id = None
    res = b.receive(_raw(a, b, pkt))
    assert res["fallback"] is True and res["route"] == "scheduler"


def test_pay_request_held_by_risk_gate(pair):
    a, b, _ = pair
    pkt = _pkt(Intent.pay_request, slots={"amount": MoneySlot(amount="12450.00", ccy="USD"),
                                           "ref": RefSlot(value="INV-2291")})  # fmt: skip
    res = b.receive(_raw(a, b, pkt))
    assert res["route"] == "human_inbox" and res["needs_approval"]
    b.dispatch(res["id"])
    row = b.store.inbox()[0]
    assert row["needs_approval"] == 1 and "$12,450.00" in row["body"]


def test_auto_ack_for_trusted_inform(pair):
    a, b, t = pair
    a.send_text("Bob", "FYI: the Q4 deck is final and posted to the shared drive.")
    bob = b.store.inbox()[0]
    assert bob["handled_by"] == "auto_ack"
    acks = [r for r in a.store.inbox() if r["intent"] == "ack"]
    assert acks and "Received" in acks[0]["body"]


def test_known_but_untrusted_gets_drafts_not_autosend(pair):
    a, b, _ = pair
    b.store.set_trust(a.did, "known")
    a.send_text("Bob", MEETING)
    assert not a.store.inbox()  # nothing auto-sent back
    assert b.store.drafts("pending")[0]["risk"] == "low"


def test_no_vectors_or_keys_persisted_or_logged(pair, caplog, tmp_path):
    caplog.set_level(logging.DEBUG)
    a, b, _ = pair
    out = a.send_text("Bob", MEETING)
    seeds = [n.identity._sk.encode().hex() for n in (a, b)]
    emb_hex = out.pkt.emb.hex()
    for s in seeds:
        assert s not in caplog.text
    assert emb_hex not in caplog.text
    for n in (a, b):
        for r in n.store.packets():
            assert '"emb"' not in r["payload"]
        blob = b"".join(p.read_bytes() for p in n.home.glob("koine.sqlite*"))
        for s in seeds:
            assert bytes.fromhex(s) not in blob and s.encode() not in blob
        assert out.pkt.emb not in blob and emb_hex.encode() not in blob
        key = n.home / "node.key"
        assert stat.S_IMODE(key.stat().st_mode) == 0o600


def test_stats_report_ratio(pair):
    a, b, _ = pair
    a.send_text("Bob", MEETING)
    s = a.stats()
    assert s["median_packet_bytes"] > 0
    assert s["ratio_vs_email_wire"] > 1 and s["median_email_wire_bytes"] > s["median_packet_bytes"]
    assert "ratio_vs_email_body" in s
    assert s["last_packet_breakdown"]["wire"] > 0


def test_negotiation_loop_is_bounded(pair):
    a, b, _ = pair
    # both calendars busy all Tuesday + autonomous Alice: replies must stop
    a.config.autonomy = 2
    for n in (a, b):
        av = n.availability()
        av.working_hours = {"tue": ["09:00", "17:00"], "wed": ["09:00", "17:00"]}
        av.save()
    a.send_text("Bob", MEETING)
    for n in (a, b):
        assert n.store.auto_replies_in_thread(n.store.packets()[0]["thread"]) <= 3


def test_store_migrates_old_schema(tmp_path):
    import sqlite3

    from koine.store import Store

    db = tmp_path / "old.sqlite"
    con = sqlite3.connect(db)
    con.execute(  # packets table exactly as the M2 build created it
        "CREATE TABLE packets (id TEXT PRIMARY KEY, direction TEXT NOT NULL, peer TEXT NOT NULL,"
        " thread TEXT, reply_to TEXT, ts INTEGER, intent TEXT, status TEXT, route TEXT,"
        " score REAL, fallback INTEGER DEFAULT 0, wire BLOB, wire_bytes INTEGER,"
        " english_bytes INTEGER, payload TEXT, note TEXT, created_ms INTEGER)"
    )
    con.close()
    Store(db).add_packet(id="x", direction="out", peer="p", email_wire_bytes=1)


def test_rate_limit_per_contact(pair):
    a, b, _ = pair
    b.config.rate_burst, b.config.rate_per_min = 3, 0.0001
    for _ in range(3):
        b.receive(_raw(a, b, _pkt()))
    with pytest.raises(Rejected) as e:
        b.receive(_raw(a, b, _pkt()))
    assert e.value.status == 429


def test_rate_limiter_refills():
    from koine.interpreter import RateLimiter

    rl = RateLimiter(max_keys=2)
    assert rl.allow(b"k", 60, 1, now=0.0) and not rl.allow(b"k", 60, 1, now=0.5)
    assert rl.allow(b"k", 60, 1, now=1.6)
    for k in (b"x", b"y", b"z"):
        rl.allow(k, 60, 1, now=0.0)
    assert len(rl._b) == 2
