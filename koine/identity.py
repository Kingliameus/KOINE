"""Identity: Ed25519 keys, did:key addresses and the derived X25519 sealing keys.

Private key material never appears in reprs, logs or exceptions. Key files are
created with mode 0600 and refused on load if group/other can read them.
"""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from pathlib import Path

from nacl.public import PrivateKey, PublicKey
from nacl.signing import SigningKey, VerifyKey

_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_ED25519_MULTICODEC = b"\xed\x01"
DID_PREFIX = "did:key:"
KOINE_PREFIX = "koine:"


def b58encode(data: bytes) -> str:
    n = int.from_bytes(data, "big")
    out = []
    while n:
        n, r = divmod(n, 58)
        out.append(_B58[r])
    pad = len(data) - len(data.lstrip(b"\0"))
    return "1" * pad + "".join(reversed(out))


def b58decode(s: str) -> bytes:
    n = 0
    for ch in s:
        idx = _B58.find(ch)
        if idx < 0:
            raise ValueError("invalid base58 character")
        n = n * 58 + idx
    body = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    pad = len(s) - len(s.lstrip("1"))
    return b"\0" * pad + body


def did_from_pub(ed_pub: bytes) -> str:
    if len(ed_pub) != 32:
        raise ValueError("ed25519 public key must be 32 bytes")
    return DID_PREFIX + "z" + b58encode(_ED25519_MULTICODEC + ed_pub)


def pub_from_did(did: str) -> bytes:
    """Accepts `did:key:z6Mk…` or `koine:did:key:z6Mk…`."""
    if did.startswith(KOINE_PREFIX):
        did = did[len(KOINE_PREFIX) :]
    if not did.startswith(DID_PREFIX + "z"):
        raise ValueError("not a did:key (base58btc) identifier")
    raw = b58decode(did[len(DID_PREFIX) + 1 :])
    if raw[:2] != _ED25519_MULTICODEC or len(raw) != 34:
        raise ValueError("did:key is not an ed25519 key")
    return raw[2:]


def koine_address(ed_pub: bytes) -> str:
    return KOINE_PREFIX + did_from_pub(ed_pub)


@dataclass(frozen=True)
class PublicIdentity:
    ed_pub: bytes

    @property
    def did(self) -> str:
        return did_from_pub(self.ed_pub)

    @property
    def address(self) -> str:
        return koine_address(self.ed_pub)

    @property
    def verify_key(self) -> VerifyKey:
        return VerifyKey(self.ed_pub)

    @property
    def x25519_pub(self) -> bytes:
        return bytes(self.verify_key.to_curve25519_public_key())

    @classmethod
    def from_did(cls, did: str) -> PublicIdentity:
        return cls(pub_from_did(did))


class Identity:
    """A node's private identity. Never print or log the seed."""

    __slots__ = ("_sk",)

    def __init__(self, signing_key: SigningKey) -> None:
        self._sk = signing_key

    @classmethod
    def generate(cls) -> Identity:
        return cls(SigningKey.generate())

    @classmethod
    def from_seed(cls, seed: bytes) -> Identity:
        return cls(SigningKey(seed))

    @property
    def public(self) -> PublicIdentity:
        return PublicIdentity(bytes(self._sk.verify_key))

    @property
    def ed_pub(self) -> bytes:
        return bytes(self._sk.verify_key)

    @property
    def did(self) -> str:
        return self.public.did

    def sign(self, msg: bytes) -> bytes:
        return self._sk.sign(msg).signature

    def x25519_private(self) -> PrivateKey:
        return self._sk.to_curve25519_private_key()

    def x25519_public(self) -> PublicKey:
        return self.x25519_private().public_key

    # --- persistence -----------------------------------------------------
    def save(self, path: Path) -> None:
        """Write the seed with mode 0600. Refuses to overwrite."""
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.fchmod(fd, 0o600)
            os.write(fd, self._sk.encode().hex().encode() + b"\n")
        finally:
            os.close(fd)

    @classmethod
    def load(cls, path: Path) -> Identity:
        path = Path(path)
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode & 0o077:
            raise PermissionError(f"key file {path} must be mode 0600 (is {oct(mode)})")
        seed = bytes.fromhex(path.read_text().strip())
        return cls.from_seed(seed)

    def __repr__(self) -> str:
        return f"Identity(did={self.did!r})"

    __str__ = __repr__

    def __reduce__(self):  # pragma: no cover - prevent accidental pickling of secrets
        raise TypeError("Identity is not picklable")
