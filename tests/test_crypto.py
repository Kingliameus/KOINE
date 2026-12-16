import os

import pytest

from koine.crypto import (
    CryptoFailure,
    build_envelope,
    mint_postage,
    open_envelope,
    postage_bits,
)
from koine.identity import Identity
from koine.packet import Envelope, Intent, SemanticPacket

from .test_packet import make_packet


@pytest.fixture
def alice():
    return Identity.generate()


@pytest.fixture
def bob():
    return Identity.generate()


def test_roundtrip_encode_sign_seal_open_verify(alice, bob):
    pkt = make_packet()
    env = build_envelope(alice, bob.ed_pub, pkt, postage_bits=8)
    wire = env.encode()
    env2 = Envelope.decode(wire)
    assert open_envelope(bob, env2) == pkt
    assert postage_bits(env2) >= 8


def test_body_is_opaque(alice, bob):
    pkt = make_packet(gist="secret gist text about {topic}")
    wire = build_envelope(alice, bob.ed_pub, pkt).encode()
    assert b"secret gist" not in wire
    assert pkt.emb not in wire
    assert b"INV-2291" not in wire


def test_wrong_recipient_cannot_open(alice, bob):
    eve = Identity.generate()
    env = build_envelope(alice, bob.ed_pub, make_packet())
    with pytest.raises(CryptoFailure):
        open_envelope(eve, env)


def test_tampered_byte_anywhere_rejected(alice, bob):
    """§11: a tampered byte anywhere in the envelope → rejected."""
    pkt = SemanticPacket(thread=os.urandom(16), intent=Intent.inform, gist="hello")
    wire = build_envelope(alice, bob.ed_pub, pkt, postage_bits=4).encode()
    for i in range(len(wire)):
        for flip in (0x01, 0x80):
            bad = bytearray(wire)
            bad[i] ^= flip
            with pytest.raises(Exception):  # noqa: B017 - any failure is a rejection
                open_envelope(bob, Envelope.decode(bytes(bad)))


def test_forged_sender_rejected(alice, bob):
    mallory = Identity.generate()
    env = build_envelope(alice, bob.ed_pub, make_packet())
    forged = env.model_copy(update={"sender": mallory.ed_pub})
    with pytest.raises(CryptoFailure):
        open_envelope(bob, forged)


def test_postage_difficulty():
    s, t, n = b"a" * 32, b"b" * 32, b"n" * 24
    stamp = mint_postage(s, t, 123, n, 10)
    env = Envelope(sender=s, to=t, ts=123, nonce=n, postage=stamp, body=b"")
    assert postage_bits(env) >= 10
    # non-minimal counter encoding is refused
    assert postage_bits(env.model_copy(update={"postage": b"\0" + stamp})) == 0
    assert mint_postage(s, t, 123, n, 0) == b""
