"""Router (spec §6 steps 4–5): handler registry, intent+vector scoring, risk gate."""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .embed import EmbeddingSpace, cosine, get_space, registry
from .handlers.base import Handler
from .interpreter import DecodedPacket
from .packet import Intent

W_INTENT, W_VEC = 0.6, 0.4
FALLBACK = "human_inbox"


@dataclass
class RouteDecision:
    handler: str
    score: float
    fallback: bool  # True when the packet vector was not usable (unknown / foreign emb_id)
    needs_approval: bool = False
    reason: str = ""
    scores: dict[str, float] = field(default_factory=dict)


def risk_reason(d: DecodedPacket) -> str | None:
    """Inbound risk gate: money and autonomous commitments go to the human."""
    p = d.pkt
    has_money = any(s.t == "money" for s in p.slots.values())
    if p.intent == Intent.pay_request:
        return "payment request"
    if p.intent == Intent.accept and has_money:
        return "acceptance involving money"
    if p.auth == 2 and not (d.contact and d.contact.trusted):
        return "autonomous agent, untrusted contact"
    return None


class Router:
    def __init__(self, space: EmbeddingSpace, handlers: list[Handler], threshold: float) -> None:
        self.space = space
        self.handlers = {h.name: h for h in handlers}
        self.threshold = threshold
        # descriptors pass through the same quantiser as wire vectors
        self._desc: dict[str, np.ndarray] = {}
        for h in handlers:
            if h.descriptors:
                vecs = space.vectors(h.descriptors)
                self._desc[h.name] = np.stack([space.decode(space.encode_vec(v)) for v in vecs])

    def packet_vector(self, d: DecodedPacket) -> tuple[np.ndarray, bool]:
        p = d.pkt
        if p.emb is not None and p.emb_id in registry() and self.space.same_space(p.emb_id):
            try:
                return get_space(p.emb_id).decode(p.emb), False
            except ValueError:
                pass
        # unknown or foreign space: route on intent + gist, re-embedded locally
        return self.space.vector(p.embed_input()), True

    def route(self, d: DecodedPacket, node: object) -> RouteDecision:
        if d.gate != "pass":
            return RouteDecision(FALLBACK, 0.0, False, True, "quarantined: unknown sender")
        v, fallback = self.packet_vector(d)
        scores: dict[str, float] = {}
        for name, h in self.handlers.items():
            if name == FALLBACK or not h.accepts(d, node):
                continue
            intent = 1.0 if d.pkt.intent in h.intents else 0.0
            sim = max((cosine(v, dv) for dv in self._desc.get(name, [])), default=0.0)
            scores[name] = round(W_INTENT * intent + W_VEC * max(sim, 0.0), 4)
        best = max(scores, key=scores.__getitem__, default=None)
        risky = risk_reason(d)
        if risky:
            return RouteDecision(FALLBACK, 0.0, fallback, True, f"risk gate: {risky}", scores)
        if best is None or scores[best] < self.threshold:
            return RouteDecision(FALLBACK, scores.get(best, 0.0) if best else 0.0, fallback,
                                 False, "no handler above threshold", scores)  # fmt: skip
        return RouteDecision(best, scores[best], fallback, False, "best handler", scores)
