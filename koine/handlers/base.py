"""Handler interface. Handlers never send: they return drafts; the node applies policy."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from ..packet import SemanticPacket

if TYPE_CHECKING:
    from ..interpreter import DecodedPacket
    from ..node import Node


@dataclass
class Draft:
    pkt: SemanticPacket  # unembedded; the node embeds, seals and sends
    reason: str
    risk: Literal["low", "commitment", "money"] = "low"


@dataclass
class HandlerResult:
    note: str
    drafts: list[Draft] = field(default_factory=list)


class Handler(ABC):
    name: str = ""
    intents: frozenset[int] = frozenset()
    descriptors: list[str] = []
    risk: int = 0

    def accepts(self, d: DecodedPacket, node: Node) -> bool:
        return True

    @abstractmethod
    def handle(self, d: DecodedPacket, node: Node) -> HandlerResult: ...
