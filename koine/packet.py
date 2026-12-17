"""Packet schemas and the CBOR integer-key codec (spec §4).

Wire = canonical CBOR of the outer envelope (§4.1). The sealed body is the
AEAD ciphertext of the inner semantic packet (§4.2), which is CBOR and then
zstd when that is smaller (detected by the zstd frame magic; a CBOR map never
starts with 0x28).
"""

from __future__ import annotations

import hashlib
from enum import IntEnum
from typing import Any

import cbor2
import zstandard
from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import PROTOCOL_VERSION
from .slots import Slot, slot_from_wire

MAX_WIRE = 64 * 1024
MAX_PLAINTEXT = 64 * 1024
GIST_MAX = 280
_ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"


class Intent(IntEnum):
    inform = 0
    request = 1
    question = 2
    answer = 3
    propose = 4
    accept = 5
    decline = 6
    counter = 7
    schedule = 8
    pay_request = 9
    pay_confirm = 10
    ack = 11
    intro = 12
    follow_up = 13


def intent_name(code: int) -> str:
    try:
        return Intent(code).name
    except ValueError:
        return f"vendor:{code}" if code >= 1000 else f"unknown:{code}"


# v1 slot-name codebook: common names travel as small ints, others as strings.
SLOT_NAMES = [
    "when", "deadline", "duration", "amount", "budget", "price", "topic", "ref",
    "contact", "where", "qty", "rate", "org", "url", "when2", "amount2",
]  # fmt: skip
_SLOT_CODE = {n: i for i, n in enumerate(SLOT_NAMES)}


class AttachmentRef(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    uri: str
    sha256: bytes = Field(min_length=32, max_length=32)


MAX_GROUP = 64


class GroupRef(BaseModel):
    """Audience of a group message, so every member can reply to all (key 11)."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    gid: bytes = Field(min_length=16, max_length=16)
    name: str = Field(min_length=1, max_length=64)
    members: list[bytes] = Field(min_length=1, max_length=MAX_GROUP)

    @field_validator("members")
    @classmethod
    def _pubs(cls, v: list[bytes]) -> list[bytes]:
        if any(len(m) != 32 for m in v) or len(set(v)) != len(v):
            raise ValueError("members must be distinct 32-byte Ed25519 keys")
        return v


class SemanticPacket(BaseModel):
    """§4.2 sealed payload."""

    model_config = ConfigDict(extra="forbid")

    thread: bytes = Field(min_length=16, max_length=16)
    reply_to: bytes | None = Field(default=None, min_length=16, max_length=16)
    intent: int = Field(ge=0)
    slots: dict[str, Slot] = Field(default_factory=dict)
    gist: str = Field(default="", max_length=GIST_MAX)
    emb: bytes | None = None
    emb_id: int | None = None
    urgency: int = Field(default=0, ge=0, le=3)
    reply_by: int | None = None
    refs: list[AttachmentRef] = Field(default_factory=list)
    auth: int = Field(default=1, ge=0, le=2)
    group: GroupRef | None = None

    @field_validator("slots")
    @classmethod
    def _names(cls, v: dict[str, Any]) -> dict[str, Any]:
        for k in v:
            if not k or len(k) > 32:
                raise ValueError("slot names must be 1..32 chars")
        return v

    @property
    def intent_name(self) -> str:
        return intent_name(self.intent)

    # --- wire ------------------------------------------------------------
    def to_wire_map(self) -> dict[int, Any]:
        m: dict[int, Any] = {0: self.thread, 2: self.intent}
        if self.reply_to is not None:
            m[1] = self.reply_to
        if self.slots:
            m[3] = {_SLOT_CODE.get(k, k): s.to_wire() for k, s in self.slots.items()}
        if self.gist:
            m[4] = self.gist
        if self.emb is not None:
            m[5] = self.emb
            m[6] = self.emb_id
        if self.urgency:
            m[7] = self.urgency
        if self.reply_by is not None:
            m[8] = self.reply_by
        if self.refs:
            m[9] = [[r.uri, r.sha256] for r in self.refs]
        m[10] = self.auth
        if self.group is not None:
            m[11] = [self.group.gid, self.group.name, list(self.group.members)]
        return m

    @classmethod
    def from_wire_map(cls, m: dict[int, Any]) -> SemanticPacket:
        if not isinstance(m, dict) or any(not isinstance(k, int) or k > 11 for k in m):
            raise ValueError("bad payload map")
        slots = {}
        for k, w in (m.get(3) or {}).items():
            name = SLOT_NAMES[k] if isinstance(k, int) else k
            slots[name] = slot_from_wire(w)
        return cls(
            thread=m[0],
            reply_to=m.get(1),
            intent=m[2],
            slots=slots,
            gist=m.get(4, ""),
            emb=m.get(5),
            emb_id=m.get(6),
            urgency=m.get(7, 0),
            reply_by=m.get(8),
            refs=[AttachmentRef(uri=u, sha256=h) for u, h in m.get(9, [])],
            auth=m.get(10, 1),
            group=GroupRef(gid=m[11][0], name=m[11][1], members=m[11][2]) if 11 in m else None,
        )

    def encode(self, compress: bool = True) -> bytes:
        raw = cbor2.dumps(self.to_wire_map(), canonical=True)
        if compress:
            z = zstandard.ZstdCompressor(
                level=19, write_checksum=False, write_content_size=False, write_dict_id=False
            ).compress(raw)
            if len(z) < len(raw):
                return z
        return raw

    @classmethod
    def decode(cls, data: bytes) -> SemanticPacket:
        if data[:4] == _ZSTD_MAGIC:
            data = zstandard.ZstdDecompressor().decompress(data, max_output_size=MAX_PLAINTEXT)
        return cls.from_wire_map(cbor2.loads(data))

    def embed_input(self) -> str:
        """Canonical embedding input (§5): intent | gist | slot keys. No slot values."""
        return f"{self.intent_name}|{self.gist}|{','.join(sorted(self.slots))}"


class Envelope(BaseModel):
    """§4.1 outer envelope. Plaintext, needed for routing; carries no semantics."""

    model_config = ConfigDict(extra="forbid")

    v: int = PROTOCOL_VERSION
    sender: bytes = Field(min_length=32, max_length=32)
    to: bytes = Field(min_length=32, max_length=32)
    ts: int = Field(ge=0)
    nonce: bytes = Field(min_length=24, max_length=24)
    postage: bytes = b""
    body: bytes
    sig: bytes = Field(default=b"", max_length=64)

    def _map(self, with_sig: bool) -> dict[int, Any]:
        m = {
            0: self.v,
            1: self.sender,
            2: self.to,
            3: self.ts,
            4: self.nonce,
            5: self.postage,
            6: self.body,
        }
        if with_sig:
            m[7] = self.sig
        return m

    def signing_bytes(self) -> bytes:
        return b"koine-env-v1" + cbor2.dumps(self._map(False), canonical=True)

    def aad(self) -> bytes:
        """Associated data binding the sealed body to the routing header."""
        return cbor2.dumps([self.v, self.sender, self.to, self.ts], canonical=True)

    def encode(self) -> bytes:
        return cbor2.dumps(self._map(True), canonical=True)

    @classmethod
    def decode(cls, data: bytes) -> Envelope:
        """Strict decode: any non-canonical or unexpected byte is rejected."""
        if len(data) > MAX_WIRE:
            raise ValueError("envelope too large")
        m = cbor2.loads(data)
        if not isinstance(m, dict) or set(m) != set(range(8)):
            raise ValueError("envelope must have exactly keys 0..7")
        for k in (1, 2, 4, 5, 6, 7):
            if not isinstance(m[k], bytes):
                raise ValueError(f"envelope key {k} must be bytes")
        for k in (0, 3):
            if not isinstance(m[k], int) or isinstance(m[k], bool):
                raise ValueError(f"envelope key {k} must be uint")
        env = cls(
            v=m[0], sender=m[1], to=m[2], ts=m[3], nonce=m[4], postage=m[5], body=m[6], sig=m[7]
        )
        if env.encode() != data:
            raise ValueError("non-canonical envelope encoding")
        return env

    def packet_id(self) -> bytes:
        return packet_id(self.encode())


def packet_id(wire: bytes) -> bytes:
    """16-byte packet hash, used for ids and `reply_to`."""
    return hashlib.sha256(wire).digest()[:16]


def size_report(env: Envelope, pkt: SemanticPacket | None = None) -> dict[str, int]:
    """Byte accounting for `koine stats` and the kill-gate report."""
    wire = env.encode()
    r = {
        "wire": len(wire),
        "header": len(wire) - len(env.body),
        "body_sealed": len(env.body),
        "postage": len(env.postage),
    }
    if pkt is not None:
        raw = cbor2.dumps(pkt.to_wire_map(), canonical=True)
        r["payload_cbor"] = len(raw)
        r["payload_encoded"] = len(pkt.encode())
        r["emb"] = len(pkt.emb or b"")
        r["gist"] = len(pkt.gist.encode())
        r["slots"] = len(cbor2.dumps(pkt.to_wire_map().get(3, {}), canonical=True))
    return r


def packet_to_json(pkt: SemanticPacket) -> dict[str, Any]:
    """JSON form for storage and drafts. Never includes the vector."""
    return {
        "thread": pkt.thread.hex(),
        "reply_to": pkt.reply_to.hex() if pkt.reply_to else None,
        "intent": pkt.intent,
        "intent_name": pkt.intent_name,
        "slots": {k: s.model_dump() for k, s in pkt.slots.items()},
        "gist": pkt.gist,
        "emb_id": pkt.emb_id,
        "urgency": pkt.urgency,
        "reply_by": pkt.reply_by,
        "refs": [{"uri": r.uri, "sha256": r.sha256.hex()} for r in pkt.refs],
        "auth": pkt.auth,
        "group": {
            "gid": pkt.group.gid.hex(),
            "name": pkt.group.name,
            "members": [m.hex() for m in pkt.group.members],
        }
        if pkt.group
        else None,
    }


def packet_from_json(d: dict[str, Any]) -> SemanticPacket:
    return SemanticPacket(
        thread=bytes.fromhex(d["thread"]),
        reply_to=bytes.fromhex(d["reply_to"]) if d.get("reply_to") else None,
        intent=d["intent"],
        slots=d.get("slots", {}),
        gist=d.get("gist", ""),
        urgency=d.get("urgency", 0),
        reply_by=d.get("reply_by"),
        refs=[
            AttachmentRef(uri=r["uri"], sha256=bytes.fromhex(r["sha256"]))
            for r in d.get("refs", [])
        ],
        auth=d.get("auth", 1),
        group=GroupRef(
            gid=bytes.fromhex(d["group"]["gid"]),
            name=d["group"]["name"],
            members=[bytes.fromhex(m) for m in d["group"]["members"]],
        )
        if d.get("group")
        else None,
    )
