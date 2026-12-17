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
        self.blobs_sent: list[bytes] = []

    def send(self, endpoint: str, wire: bytes) -> SendResult:
        self.sent.append(wire)
        node = self.nodes.get(endpoint)
        if node is None:  # like an unreachable host
            return SendResult(False, 0, {"error": "unreachable"})
        try:
            res = node.receive(wire)
        except Rejected as e:
            return SendResult(False, e.status, {"error": e.reason})
        node.dispatch(res["id"])
        return SendResult(True, 202, res)

    def send_blob(self, endpoint: str, wire: bytes) -> SendResult:
        from koine.blobs import BlobError

        self.blobs_sent.append(wire)
        try:
            return SendResult(True, 201, self.nodes[endpoint].receive_blob(wire))
        except BlobError as e:
            return SendResult(False, e.status, {"error": e.reason})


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


def make_team(
    tmp: Path, names: tuple[str, ...] = ("Alice", "Bob", "Carol")
) -> tuple[list[Node], LocalTransport]:
    """N nodes that all know and trust each other (a dev team)."""
    t = LocalTransport()
    nodes = []
    for i, n in enumerate(names):
        Node.init(tmp / n, n, port=10 + i, tz="America/Chicago", emb_id=900)
        nodes.append(Node(tmp / n, transport=t))
    t.nodes = {n.config.endpoint: n for n in nodes}
    for x in nodes:
        for y in nodes:
            if x is not y:
                x.add_contact(y.did, y.config.endpoint, y.config.name, trusted=True)
    return nodes, t


class MailNet:
    """In-memory email: every address has an inbox of raw RFC 5322 messages."""

    def __init__(self) -> None:
        self.boxes: dict[str, list[bytes]] = {}

    def mailbox(self, address: str) -> FakeMailbox:
        self.boxes.setdefault(address.lower(), [])
        return FakeMailbox(self, address.lower())


class FakeMailbox:
    provider = "fake"

    def __init__(self, net: MailNet, address: str) -> None:
        self.net, self.address = net, address
        self.sent: list[bytes] = []

    def send(self, msg) -> None:
        from email.utils import getaddresses

        raw = msg.as_bytes()
        self.sent.append(raw)
        for _, addr in getaddresses([str(msg["To"])]):
            self.net.boxes.setdefault(addr.lower(), []).append(raw)

    def fetch(self, seen=None) -> list[tuple[str, bytes]]:
        from koine import mail

        box = self.net.boxes.get(self.address, [])
        out = []
        for i, raw in enumerate(box):
            if f"\n{mail.HEADER}:".encode() in raw.replace(b"\r\n", b"\n"):
                out.append((str(i), raw))
        return out


def make_mail_pair(tmp: Path) -> tuple[Node, Node, MailNet]:
    """Two nodes that know nothing about each other, reachable only by email."""
    net = MailNet()
    Node.init(tmp / "a", "Alice", port=1, tz="America/Chicago", emb_id=900)
    Node.init(tmp / "b", "Bob", port=2, tz="America/Chicago", emb_id=900)
    (tmp / "b" / "availability.json").write_text(json.dumps(BOB_AVAILABILITY))
    a = Node(tmp / "a", transport=LocalTransport(), mailbox=net.mailbox("alice@a.example"))
    b = Node(tmp / "b", transport=LocalTransport(), mailbox=net.mailbox("bob@b.example"))
    return a, b, net
