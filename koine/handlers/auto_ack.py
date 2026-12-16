from __future__ import annotations

from typing import TYPE_CHECKING

from ..packet import Intent, SemanticPacket
from .base import Draft, Handler, HandlerResult

if TYPE_CHECKING:
    from ..interpreter import DecodedPacket
    from ..node import Node


class AutoAck(Handler):
    """Replies `ack` to `inform` packets from trusted contacts (and still files them)."""

    name = "auto_ack"
    intents = frozenset({Intent.inform})
    descriptors = [
        "inform|update for your information, no reply needed|",
        "inform|heads up notice reminder announcement|",
    ]

    def accepts(self, d: DecodedPacket, node: Node) -> bool:
        return bool(d.contact and d.contact.trusted and d.pkt.intent == Intent.inform)

    def handle(self, d: DecodedPacket, node: Node) -> HandlerResult:
        ack = SemanticPacket(
            thread=d.pkt.thread,
            reply_to=bytes.fromhex(d.id),
            intent=Intent.ack,
            gist="Received, thanks.",
        )
        return HandlerResult("auto-acknowledged", [Draft(ack, "auto-ack inform", "low")])
