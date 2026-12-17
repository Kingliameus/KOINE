"""M2 over real HTTP: two uvicorn daemons on localhost; latency excluding the LLM."""

import json
import os
import socket
import statistics
import threading
import time

import httpx
import pytest
import uvicorn

from koine.crypto import build_envelope
from koine.node import Node, create_app
from koine.transport import HttpTransport

from .helpers import BOB_AVAILABILITY


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server(threading.Thread):
    def __init__(self, node: Node) -> None:
        super().__init__(daemon=True)
        cfg = uvicorn.Config(create_app(node), host="127.0.0.1", port=node.config.port,
                             log_level="warning", lifespan="off")  # fmt: skip
        self.server = uvicorn.Server(cfg)

    def run(self) -> None:
        self.server.run()

    def stop(self) -> None:
        self.server.should_exit = True
        self.join(5)


@pytest.fixture
def live(tmp_path):
    pa, pb = _free_port(), _free_port()
    Node.init(tmp_path / "a", "Alice", port=pa, tz="America/Chicago", emb_id=900)
    Node.init(tmp_path / "b", "Bob", port=pb, tz="America/Chicago", emb_id=900)
    (tmp_path / "b" / "availability.json").write_text(json.dumps(BOB_AVAILABILITY))
    a, b = Node(tmp_path / "a"), Node(tmp_path / "b")
    a.add_contact(b.did, b.config.endpoint, "Bob", trusted=True)
    b.add_contact(a.did, a.config.endpoint, "Alice", trusted=True)
    servers = [Server(a), Server(b)]
    for s in servers:
        s.start()
    for n in (a, b):
        for _ in range(100):
            try:
                httpx.get(n.config.endpoint + "/koine/v1/health", timeout=0.2)
                break
            except httpx.HTTPError:
                time.sleep(0.05)
    yield a, b
    for s in servers:
        s.stop()


def _wait(pred, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.05)
    return False


def test_two_daemons_meeting_flow(live):
    a, b = live
    wk = httpx.get(b.config.endpoint + "/.well-known/koine.json").json()
    assert wk["did"] == b.did and wk["emb_ids"] == [900]
    out = a.send_text("Bob", "Can we meet Tuesday 3pm CT about the TAI data license? Budget $40k.")
    assert out.result.status == 202 and out.result.detail["route"] == "scheduler"
    assert _wait(lambda: any(r["intent"] == "counter" for r in a.store.inbox()))
    body = a.store.inbox()[0]["body"]
    assert "16:00 CT" in body and "the TAI data license" in body


def test_http_rejections(live):
    a, b = live
    r = httpx.post(b.config.endpoint + "/koine/v1/inbox", content=b"\xa0garbage")
    assert r.status_code == 400
    r = httpx.post(b.config.endpoint + "/koine/v1/inbox", content=b"\0" * (65 * 1024))
    assert r.status_code == 413
    pkt = a.compile("FYI the report is posted.")
    wire = build_envelope(a.identity, b.identity.ed_pub, pkt).encode()
    assert HttpTransport().send(b.config.endpoint, wire).status == 202
    assert HttpTransport().send(b.config.endpoint, wire).status == 409  # replay


def test_node_to_node_latency_under_50ms(live):
    """§11: node-to-node latency excluding the LLM < 50 ms on localhost.

    Shared CI runners are noisy, so CI raises the budget via KOINE_LATENCY_BUDGET_MS;
    the 50 ms target is the default for local runs.
    """
    a, b = live
    b.config.rate_burst = 1000
    t = HttpTransport()
    pkt = a.compile("FYI the report is posted.")  # LLM work done up front
    samples = []
    for _ in range(30):
        t0 = time.perf_counter()
        env = build_envelope(a.identity, b.identity.ed_pub, pkt, postage_bits=a.config.postage_bits)
        res = t.send(b.config.endpoint, env.encode())  # verify+unseal+route+persist on Bob
        samples.append((time.perf_counter() - t0) * 1000)
        assert res.ok
    med = statistics.median(samples[5:])
    print(f"latency median {med:.1f} ms, p90 {sorted(samples)[int(len(samples) * 0.9)]:.1f} ms")
    assert med < float(os.environ.get("KOINE_LATENCY_BUDGET_MS", "50"))
