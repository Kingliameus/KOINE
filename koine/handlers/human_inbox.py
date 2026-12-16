from __future__ import annotations

from typing import TYPE_CHECKING

from .base import Handler, HandlerResult

if TYPE_CHECKING:
    from ..interpreter import DecodedPacket
    from ..node import Node


class HumanInbox(Handler):
    """Fallback: the node renders the packet to English and files it for the human."""

    name = "human_inbox"

    def handle(self, d: DecodedPacket, node: Node) -> HandlerResult:
        return HandlerResult("for your review")
