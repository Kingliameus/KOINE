"""Envelope crypto: Ed25519 signatures, X25519 sealing, hashcash postage.

Suite `koine-v1`:
  * sign:  Ed25519 over b"koine-env-v1" || canonical CBOR(envelope keys 0..6)
  * seal:  XChaCha20-Poly1305, key = BLAKE2b(X25519(sk, pk) || from || to,
           person="koine-seal-v1"), nonce = envelope nonce, AAD = [v, from, to, ts]
  * stamp: hashcash, SHA-256(b"koine-postage" || from || to || ts || nonce || ctr)
           with >= `bits` leading zero bits; postage = minimal big-endian ctr.

Keep this module the only place that knows the suite, so a PQ KEM / hardware
backend can replace it (spec §13).
"""

from __future__ import annotations

import hashlib
import os
import time

from nacl import bindings
from nacl.exceptions import BadSignatureError, CryptoError
from nacl.signing import VerifyKey

from .identity import Identity, PublicIdentity
from .packet import Envelope, SemanticPacket

SUITE = "koine-v1"
NONCE_LEN = 24
DEFAULT_POSTAGE_BITS = 12


class CryptoFailure(Exception):
    """Raised for any verification/decryption failure. Never carries secrets."""


# --- sealing -------------------------------------------------------------
def _seal_key(
    my: Identity, peer_ed_pub: bytes, sender: bytes, to: bytes, person: bytes = b"koine-seal-v1"
) -> bytes:
    peer_x = PublicIdentity(peer_ed_pub).x25519_pub
    try:
        shared = bindings.crypto_scalarmult(bytes(my.x25519_private()), peer_x)
    except Exception as e:  # low-order point etc.
        raise CryptoFailure("key agreement failed") from e
    return hashlib.blake2b(shared + sender + to, digest_size=32, person=person).digest()


BLOB_PERSON = b"koine-blob-v1"


def seal_blob(sender: Identity, to: bytes, plaintext: bytes, nonce: bytes, aad: bytes) -> bytes:
    """Context blobs use their own key (domain-separated from packet sealing)."""
    key = _seal_key(sender, to, sender.ed_pub, to, BLOB_PERSON)
    return bindings.crypto_aead_xchacha20poly1305_ietf_encrypt(plaintext, aad, nonce, key)


def open_blob(recipient: Identity, sender: bytes, ct: bytes, nonce: bytes, aad: bytes) -> bytes:
    key = _seal_key(recipient, sender, sender, recipient.ed_pub, BLOB_PERSON)
    try:
        return bindings.crypto_aead_xchacha20poly1305_ietf_decrypt(ct, aad, nonce, key)
    except CryptoError as e:
        raise CryptoFailure("unseal failed") from e


def seal(sender: Identity, to: bytes, plaintext: bytes, nonce: bytes, aad: bytes) -> bytes:
    key = _seal_key(sender, to, sender.ed_pub, to)
    return bindings.crypto_aead_xchacha20poly1305_ietf_encrypt(plaintext, aad, nonce, key)


def open_sealed(recipient: Identity, sender: bytes, ct: bytes, nonce: bytes, aad: bytes) -> bytes:
    key = _seal_key(recipient, sender, sender, recipient.ed_pub)
    try:
        return bindings.crypto_aead_xchacha20poly1305_ietf_decrypt(ct, aad, nonce, key)
    except CryptoError as e:
        raise CryptoFailure("unseal failed") from e


# --- signatures ----------------------------------------------------------
def sign_envelope(identity: Identity, env: Envelope) -> Envelope:
    if env.sender != identity.ed_pub:
        raise ValueError("envelope sender does not match identity")
    return env.model_copy(update={"sig": identity.sign(env.signing_bytes())})


def verify_envelope(env: Envelope) -> None:
    if len(env.sig) != 64:
        raise CryptoFailure("bad signature length")
    try:
        VerifyKey(env.sender).verify(env.signing_bytes(), env.sig)
    except (BadSignatureError, ValueError) as e:
        raise CryptoFailure("bad signature") from e


# --- postage (hashcash) --------------------------------------------------
def _stamp_prefix(sender: bytes, to: bytes, ts: int, nonce: bytes) -> bytes:
    return b"koine-postage" + sender + to + ts.to_bytes(8, "big") + nonce


def _leading_zero_bits(h: bytes) -> int:
    n = int.from_bytes(h, "big")
    return len(h) * 8 - n.bit_length()


def _ctr_bytes(c: int) -> bytes:
    return c.to_bytes(max(1, (c.bit_length() + 7) // 8), "big")


def mint_postage(sender: bytes, to: bytes, ts: int, nonce: bytes, bits: int) -> bytes:
    if bits <= 0:
        return b""
    prefix = hashlib.sha256(_stamp_prefix(sender, to, ts, nonce))
    c = 0
    while True:
        h = prefix.copy()
        cb = _ctr_bytes(c)
        h.update(cb)
        if _leading_zero_bits(h.digest()) >= bits:
            return cb
        c += 1


def postage_bits(env: Envelope) -> int:
    if not env.postage:
        return 0
    if len(env.postage) > 8 or (len(env.postage) > 1 and env.postage[0] == 0):
        return 0  # non-minimal counters are rejected
    h = hashlib.sha256(_stamp_prefix(env.sender, env.to, env.ts, env.nonce) + env.postage)
    return _leading_zero_bits(h.digest())


# --- high level ----------------------------------------------------------
def now_ms() -> int:
    return int(time.time() * 1000)


def build_envelope(
    sender: Identity,
    to: bytes,
    pkt: SemanticPacket,
    *,
    ts: int | None = None,
    postage_bits: int = DEFAULT_POSTAGE_BITS,
    nonce: bytes | None = None,
) -> Envelope:
    """Encode → seal → stamp → sign."""
    ts = now_ms() if ts is None else ts
    nonce = os.urandom(NONCE_LEN) if nonce is None else nonce
    env = Envelope(sender=sender.ed_pub, to=to, ts=ts, nonce=nonce, body=b"")
    body = seal(sender, to, pkt.encode(), nonce, env.aad())
    stamp = mint_postage(sender.ed_pub, to, ts, nonce, postage_bits)
    env = env.model_copy(update={"body": body, "postage": stamp})
    return sign_envelope(sender, env)


def open_envelope(recipient: Identity, env: Envelope) -> SemanticPacket:
    """Verify signature, check addressee, unseal and decode."""
    verify_envelope(env)
    if env.to != recipient.ed_pub:
        raise CryptoFailure("not addressed to this node")
    pt = open_sealed(recipient, env.sender, env.body, env.nonce, env.aad())
    try:
        return SemanticPacket.decode(pt)
    except Exception as e:
        raise CryptoFailure("payload decode failed") from e
