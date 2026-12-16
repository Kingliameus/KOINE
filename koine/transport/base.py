"""L1 transport interface: packets are opaque bytes."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

MEDIA_TYPE = "application/koine+cbor"


@dataclass
class SendResult:
    ok: bool
    status: int = 0
    detail: dict[str, Any] = field(default_factory=dict)


class Transport(ABC):
    @abstractmethod
    def send(self, endpoint: str, wire: bytes) -> SendResult: ...
