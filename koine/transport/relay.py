"""Store-and-forward relay transport — M4. Stub. A relay sees envelopes only."""

from .base import SendResult, Transport


class RelayTransport(Transport):
    def send(self, endpoint: str, wire: bytes) -> SendResult:
        raise NotImplementedError("relay transport lands in M4")
