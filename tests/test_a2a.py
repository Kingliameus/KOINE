"""A2A v1.0 binding: a Koine packet round-trips through JSON-RPC SendMessage."""

from __future__ import annotations

import base64
import json

import httpx
import pytest

from koine import a2a
from koine.crypto import build_envelope

from .test_http import _wait, live  # noqa: F401  (fixture)


def _rpc(url: str, body: dict, version: str | None = "1.0") -> dict:
    headers = {"A2A-Version": version} if version else {}
    return httpx.post(url, json=body, headers=headers, timeout=5).json()


def _call(wire: bytes, method: str = "SendMessage", mt: str = a2a.MEDIA_TYPE) -> dict:
    part = {"raw": base64.b64encode(wire).decode(), "mediaType": mt}
    msg = {"messageId": "m1", "role": "ROLE_USER", "parts": [part]}
    return {"jsonrpc": "2.0", "id": 7, "method": method, "params": {"message": msg}}


def test_agent_card_shape(live):  # noqa: F811
    _, b = live
    card = httpx.get(b.config.endpoint + a2a.CARD_PATH).json()
    for key in ("name", "description", "supportedInterfaces", "version", "capabilities",
                "defaultInputModes", "defaultOutputModes", "skills"):  # fmt: skip
        assert key in card, key
    iface = card["supportedInterfaces"][0]
    assert iface == {"url": b.config.endpoint + "/a2a/v1", "protocolBinding": "JSONRPC",
                     "protocolVersion": "1.0"}  # fmt: skip
    ext = card["capabilities"]["extensions"][0]
    assert ext["uri"] == a2a.EXTENSION_URI and ext["params"]["did"] == b.did
    assert a2a.discover_did("a2a+" + iface["url"]) == (b.did, "Bob")


def test_round_trip_over_a2a(live):  # noqa: F811
    a, b = live
    # Alice reaches Bob through his A2A interface instead of the native inbox.
    a.store.set_endpoint(b.did, "a2a+" + b.config.endpoint + "/a2a/v1")
    out = a.send_text("Bob", "Can we meet Tuesday 3pm CT about the TAI data license? Budget $40k.")
    assert out.result.ok and out.result.detail["route"] == "scheduler"
    assert out.result.detail["id"] == out.packet_id
    # Bob's scheduler answers over the native transport; the thread completes.
    assert _wait(lambda: any(r["intent"] == "counter" for r in a.store.inbox()))
    pkt_in = b.store.packet(out.packet_id)
    assert pkt_in is not None and pkt_in["wire"] == a.store.packet(out.packet_id)["wire"]


def test_jsonrpc_errors(live):  # noqa: F811
    a, b = live
    url = b.config.endpoint + "/a2a/v1"
    env = build_envelope(a.identity, b.identity.ed_pub, a.compile("The Q1 report is ready."),
                         postage_bits=0)  # fmt: skip
    wire = env.encode()
    assert _rpc(url, _call(wire), version=None)["error"]["code"] == a2a.VERSION_NOT_SUPPORTED
    assert _rpc(url, _call(wire), version="0.3")["error"]["code"] == a2a.VERSION_NOT_SUPPORTED
    assert _rpc(url, _call(wire, "GetTask"))["error"]["code"] == a2a.METHOD_NOT_FOUND
    r = _rpc(url, _call(wire, mt="text/plain"))
    assert r["error"]["code"] == a2a.CONTENT_TYPE_NOT_SUPPORTED and r["id"] == 7
    assert _rpc(url, {"id": 1})["error"]["code"] == a2a.INVALID_REQUEST
    bad = _call(wire)
    bad["params"]["message"]["parts"][0]["raw"] = "***"
    assert _rpc(url, bad)["error"]["code"] == a2a.INVALID_PARAMS
    raw = httpx.post(url, content=b"{nope", headers={"A2A-Version": "1.0"}).json()
    assert raw["error"]["code"] == a2a.PARSE_ERROR
    # Valid envelope, tampered signature → Koine rejection mapped into the error data.
    t = bytearray(wire)
    t[-1] ^= 1
    r = _rpc(url, _call(bytes(t)))
    assert r["error"]["data"]["koine_status"] == 401
    ok = _rpc(url, _call(wire))
    assert ok["result"]["message"]["role"] == "ROLE_AGENT"
    assert ok["result"]["message"]["parts"][0]["mediaType"] == "application/json"
    # Replay of the same envelope is refused.
    assert _rpc(url, _call(wire))["error"]["data"]["koine_status"] == 409


def test_a2a_transport_maps_errors():
    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        assert req.headers["A2A-Version"] == "1.0"
        assert body["method"] == "SendMessage"
        part = body["params"]["message"]["parts"][0]
        assert part["mediaType"] == a2a.MEDIA_TYPE and base64.b64decode(part["raw"]) == b"x"
        return httpx.Response(200, json=a2a.error_response(body["id"], -32602, "postage",
                                                           {"koine_status": 402}))  # fmt: skip

    t = a2a.A2ATransport(client=httpx.Client(transport=httpx.MockTransport(handler)))
    res = t.send("a2a+http://peer/a2a/v1", b"x")
    assert not res.ok and res.status == 402


@pytest.mark.parametrize("v,ok", [("1.0", True), ("1.0.1", True), ("0.3", False), (None, False)])
def test_version_rule(v, ok):
    if ok:
        a2a.check_version(v)
    else:
        with pytest.raises(a2a.A2AError):
            a2a.check_version(v)
