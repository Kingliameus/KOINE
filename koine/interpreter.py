"""Vector interpreter, receive side (spec §6 steps 1–3): verify → gate → decode."""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import TYPE_CHECKING

from . import PROTOCOL_VERSION
from .crypto import CryptoFailure, open_envelope, postage_bits, verify_envelope
from .identity import PublicIdentity
from .packet import Envelope, SemanticPacket, packet_id
from .store import Contact, now_ms

if TYPE_CHECKING:
    from .node import Node


class Rejected(Exception):
    def __init__(self, status: int, reason: str) -> None:
        super().__init__(reason)
        self.status, self.reason = status, reason


class RateLimiter:
    """Token bucket per sender key (spec §6: each contact is rate-limited). Bounded memory."""

    def __init__(self, max_keys: int = 10_000) -> None:
        self._b: OrderedDict[bytes, tuple[float, float]] = OrderedDict()
        self._lock = threading.Lock()
        self._max = max_keys

    def allow(self, key: bytes, per_min: float, burst: int, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        with self._lock:
            tokens, last = self._b.pop(key, (float(burst), now))
            tokens = min(float(burst), tokens + (now - last) * per_min / 60.0)
            ok = tokens >= 1.0
            self._b[key] = (tokens - 1.0 if ok else tokens, now)
            while len(self._b) > self._max:
                self._b.popitem(last=False)
            return ok


@dataclass
class DecodedPacket:
    id: str
    env: Envelope
    pkt: SemanticPacket
    sender: PublicIdentity
    contact: Contact | None
    gate: str  # pass | quarantine
    wire_bytes: int
    received_ms: int

    @property
    def sender_name(self) -> str:
        return self.contact.name if self.contact and self.contact.name else self.sender.did[-8:]


def interpret(
    node: Node, wire: bytes, now: int | None = None, window_ms: int | None = None
) -> DecodedPacket:
    """`window_ms` widens the timestamp window for store-and-forward carriers (email)."""
    now = now_ms() if now is None else now
    cfg = node.config
    window = window_ms or cfg.ts_window_ms
    # 1. verify
    try:
        env = Envelope.decode(wire)
    except Exception as e:
        raise Rejected(400, "malformed envelope") from e
    if env.v != PROTOCOL_VERSION:
        raise Rejected(400, "unsupported version")
    if env.to != node.identity.ed_pub:
        raise Rejected(421, "not addressed to this node")
    try:
        verify_envelope(env)
    except CryptoFailure as e:
        raise Rejected(401, "bad signature") from e
    if abs(now - env.ts) > window:
        raise Rejected(400, "timestamp outside window")
    contact = node.store.contact_by_pub(env.sender)
    per_min, burst = (
        (cfg.rate_per_min, cfg.rate_burst)
        if contact
        else (cfg.rate_per_min_unknown, cfg.rate_burst_unknown)
    )
    if not node.rate.allow(env.sender, per_min, burst):
        raise Rejected(429, "rate limited")
    need = 0 if contact else cfg.min_postage_unknown
    if postage_bits(env) < need:
        raise Rejected(402, "insufficient postage")
    # keep nonces for the widest window any carrier accepts, so no carrier can replay
    keep = 2 * max(cfg.ts_window_ms, cfg.mail_window_ms, window)
    if not node.store.check_and_store_nonce(env.nonce, env.ts, now - keep):
        raise Rejected(409, "replayed nonce")
    # 2. policy gate
    if contact and contact.trust == "blocked":
        raise Rejected(403, "sender blocked")
    gate = "pass" if contact else "quarantine"
    # 3. unseal + decode
    try:
        pkt = open_envelope(node.identity, env)
    except CryptoFailure as e:
        raise Rejected(400, "unseal failed") from e
    return DecodedPacket(
        id=packet_id(wire).hex(),
        env=env,
        pkt=pkt,
        sender=PublicIdentity(env.sender),
        contact=contact,
        gate=gate,
        wire_bytes=len(wire),
        received_ms=now,
    )
