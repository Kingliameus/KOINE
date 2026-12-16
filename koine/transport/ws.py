"""WebSocket transport — M4. Stub."""

from .base import SendResult, Transport


class WsTransport(Transport):
    def send(self, endpoint: str, wire: bytes) -> SendResult:
        raise NotImplementedError("WebSocket transport lands in M4")
