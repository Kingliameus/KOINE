"""Context blobs: share large content once, then reference it by hash.

A build plan, a diff or a context dump is pushed to each recipient once, sealed for
that recipient. Packets then carry only an `AttachmentRef(uri="blob:<name>", sha256)`
(~40 bytes), so ten messages about one 40 KB plan cost 40 KB + 10 x ~40 B, where
email would re-attach the file every time.

Blob wire (canonical CBOR map):
    0 v=1 | 1 from ed_pub | 2 to ed_pub | 3 nonce(24) | 4 ciphertext | 5 sig(64)
    sig   = Ed25519(from, b"koine-blob-v1" || CBOR{0..4})
    inner = CBOR{0 sha256(data), 1 name, 2 media type, 3 zstd flag, 4 body}
    key   = BLAKE2b(X25519 || from || to, person "koine-blob-v1"); AAD = CBOR[v, from, to]
Receivers accept blobs only from known, unblocked contacts and verify sha256 after
decryption, so the hash in the signed packet binds the content.
"""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from pathlib import Path

import cbor2
import zstandard
from nacl.exceptions import BadSignatureError
from nacl.signing import VerifyKey

from .crypto import CryptoFailure, open_blob, seal_blob
from .identity import Identity
from .packet import AttachmentRef
from .transport.http import BLOB_MEDIA_TYPE, BLOB_PATH

__all__ = ["BLOB_MEDIA_TYPE", "BLOB_PATH", "Blob", "BlobDir", "BlobError", "make_blob"]

BLOB_VERSION = 1
MAX_BLOB = 16 * 1024 * 1024
MAX_BLOB_WIRE = MAX_BLOB + 4096
URI_PREFIX = "blob:"
_SIG_CTX = b"koine-blob-v1"


class BlobError(Exception):
    def __init__(self, status: int, reason: str) -> None:
        super().__init__(reason)
        self.status, self.reason = status, reason


@dataclass
class Blob:
    sha256: bytes
    name: str
    media: str
    data: bytes

    @property
    def hex(self) -> str:
        return self.sha256.hex()

    def ref(self) -> AttachmentRef:
        return AttachmentRef(uri=URI_PREFIX + self.name, sha256=self.sha256)


def safe_name(name: str) -> str:
    base = os.path.basename(name.replace("\\", "/")) or "blob"
    return re.sub(r"[^\w.\-+]", "_", base)[:128]


def make_blob(data: bytes, name: str, media: str = "application/octet-stream") -> Blob:
    if len(data) > MAX_BLOB:
        raise BlobError(413, f"blob larger than {MAX_BLOB} bytes")
    return Blob(hashlib.sha256(data).digest(), safe_name(name), media[:100], data)


def _aad(sender: bytes, to: bytes) -> bytes:
    return cbor2.dumps([BLOB_VERSION, sender, to], canonical=True)


def seal(identity: Identity, to: bytes, blob: Blob) -> bytes:
    body, flag = blob.data, False
    if len(body) > 256:
        z = zstandard.ZstdCompressor(level=10).compress(body)
        if len(z) < len(body):
            body, flag = z, True
    inner = cbor2.dumps({0: blob.sha256, 1: blob.name, 2: blob.media, 3: flag, 4: body},
                        canonical=True)  # fmt: skip
    nonce = os.urandom(24)
    ct = seal_blob(identity, to, inner, nonce, _aad(identity.ed_pub, to))
    head = {0: BLOB_VERSION, 1: identity.ed_pub, 2: to, 3: nonce, 4: ct}
    sig = identity.sign(_SIG_CTX + cbor2.dumps(head, canonical=True))
    return cbor2.dumps({**head, 5: sig}, canonical=True)


def peek_sender(wire: bytes) -> tuple[bytes, bytes]:
    """(from, to) after verifying structure and signature. Nothing is decrypted."""
    if len(wire) > MAX_BLOB_WIRE:
        raise BlobError(413, "blob too large")
    try:
        m = cbor2.loads(wire)
    except Exception:
        raise BlobError(400, "malformed blob") from None
    if not isinstance(m, dict) or sorted(m) != [0, 1, 2, 3, 4, 5] or m[0] != BLOB_VERSION:
        raise BlobError(400, "malformed blob")
    if not all(isinstance(m[k], bytes) for k in (1, 2, 3, 4, 5)) or len(m[3]) != 24:
        raise BlobError(400, "malformed blob")
    head = {k: m[k] for k in range(5)}
    try:
        VerifyKey(m[1]).verify(_SIG_CTX + cbor2.dumps(head, canonical=True), m[5])
    except (BadSignatureError, ValueError):
        raise BlobError(401, "bad signature") from None
    return m[1], m[2]


def open_(identity: Identity, wire: bytes) -> tuple[bytes, Blob]:
    sender, to = peek_sender(wire)
    if to != identity.ed_pub:
        raise BlobError(421, "misaddressed")
    m = cbor2.loads(wire)
    try:
        inner = cbor2.loads(open_blob(identity, sender, m[4], m[3], _aad(sender, to)))
    except CryptoFailure:
        raise BlobError(400, "unseal failed") from None
    body = inner[4]
    if inner[3]:
        try:
            body = zstandard.ZstdDecompressor().decompress(body, max_output_size=MAX_BLOB)
        except zstandard.ZstdError:
            raise BlobError(400, "bad compression") from None
    if hashlib.sha256(body).digest() != inner[0]:
        raise BlobError(400, "hash mismatch")
    return sender, Blob(inner[0], safe_name(inner[1]), str(inner[2])[:100], body)


class BlobDir:
    """Plaintext blob files (0600) under <home>/blobs, named by sha256 hex."""

    def __init__(self, root: Path) -> None:
        self.root = root
        root.mkdir(mode=0o700, exist_ok=True)

    def path(self, sha_hex: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{64}", sha_hex):
            raise ValueError("bad sha256")
        return self.root / sha_hex

    def put(self, blob: Blob) -> Path:
        p = self.path(blob.hex)
        if not p.exists():
            tmp = p.with_suffix(".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(blob.data)
            os.replace(tmp, p)
        return p

    def get(self, sha_hex: str) -> bytes | None:
        p = self.path(sha_hex)
        return p.read_bytes() if p.exists() else None
