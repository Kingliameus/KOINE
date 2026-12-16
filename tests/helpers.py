from __future__ import annotations

import json
from pathlib import Path

from koine.interpreter import Rejected
from koine.node import Node
from koine.transport.base import SendResult, Transport

BOB_AVAILABILITY = {
    "tz": "America/Chicago",
    "working_hours": {d: ["09:00", "17:00"] for d in ["mon", "tue", "wed", "thu", "fri"]},
    "weekly_busy": [{"day": "tue", "start": "14:00", "end": "16:00", "label": "Board"}],
    "busy": [],
    "default_duration_min": 30,
}


class LocalTransport(Transport):
    """In-process transport: delivers straight into the peer node and dispatches."""

    def __init__(self) -> None:
        self.nodes: dict[str, Node] = {}
        self.sent: list[bytes] = []

    def send(self, endpoint: str, wire: bytes) -> SendResult:
        self.sent.append(wire)
        node = self.nodes[endpoint]
        try:
            res = node.receive(wire)
        except Rejected as e:
            return SendResult(False, e.status, {"error": e.reason})
        node.dispatch(res["id"])
        return SendResult(True, 202, res)


def make_pair(tmp: Path) -> tuple[Node, Node, LocalTransport]:
    t = LocalTransport()
    Node.init(tmp / "a", "Alice", port=1, tz="America/Chicago", emb_id=900)
    Node.init(tmp / "b", "Bob", port=2, tz="America/Chicago", emb_id=900)
    (tmp / "b" / "availability.json").write_text(json.dumps(BOB_AVAILABILITY))
    a, b = Node(tmp / "a", transport=t), Node(tmp / "b", transport=t)
    t.nodes = {a.config.endpoint: a, b.config.endpoint: b}
    a.add_contact(b.did, b.config.endpoint, "Bob", trusted=True)
    b.add_contact(a.did, a.config.endpoint, "Alice", trusted=True)
    return a, b, t
