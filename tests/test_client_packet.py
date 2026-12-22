"""Agent-filled packets: the calling Claude/ChatGPT does the language work, so a node with
no LLM of its own (KOINE_LLM=none, the hub default) never makes a billed API call."""

from __future__ import annotations

import asyncio
import json

import pytest

pytest.importorskip("mcp")

from koine.llm.base import LLMRequest, NoLLM  # noqa: E402
from koine.mcp_server import build_server  # noqa: E402
from koine.node import Node  # noqa: E402

from .helpers import LocalTransport, MailNet  # noqa: E402


class CountingNoLLM(NoLLM):
    def __init__(self) -> None:
        self.calls: list[str] = []

    def complete(self, req: LLMRequest) -> str:
        self.calls.append(req.task)
        return super().complete(req)


WHEN = {"t": "datetime", "value": "2027-01-04T09:00", "tz": "America/Chicago"}
PACKET = {
    "intent": "schedule",
    "slots": {"when": WHEN, "ref": {"t": "ref", "value": "PLAN-42"}},
    "gist": "Start {ref} step 1 at {when}.",
}


def _call(srv, tool: str, **args):
    res = asyncio.run(srv.call_tool(tool, args))
    assert not res.is_error, res
    sc = res.structured_content
    if sc is not None:
        return sc["result"] if set(sc) == {"result"} else sc
    return json.loads(res.content[0].text)


def _team(tmp_path, names=("Alice", "Bob", "Carol")):
    t, nodes, llms = LocalTransport(), [], []
    for i, n in enumerate(names):
        Node.init(tmp_path / n, n, port=10 + i, tz="America/Chicago", emb_id=900, llm="none")
        llms.append(CountingNoLLM())
        nodes.append(Node(tmp_path / n, transport=t, provider=llms[-1]))
    t.nodes = {n.config.endpoint: n for n in nodes}
    for x in nodes:
        for y in nodes:
            if x is not y:
                x.add_contact(y.did, y.config.endpoint, y.config.name, trusted=True)
    return nodes, llms


def test_team_send_with_agent_packet_makes_no_llm_call(tmp_path):
    (a, b, c), llms = _team(tmp_path)
    a.create_group("core", ["Bob", "Carol"])
    sent = _call(build_server(a), "koine_send", to="@core", packet=PACKET,
                 text="Start PLAN-42 step 1 Monday Jan 4 at 9am CT.")  # fmt: skip
    assert len(sent) == 2 and {s["intent"] for s in sent} == {"schedule"}
    for node in (b, c):
        row = _call(build_server(node), "koine_inbox")[-1]
        assert row["slots"]["when"]["value"].startswith("2027-01-04T09:00")  # exact
        assert row["slots"]["ref"]["value"] == "PLAN-42"
        assert row["gist"] == "Start {ref} step 1 at {when}."
        assert "PLAN-42" in row["body"]  # template rendering, no model
    assert all(x.calls == [] or set(x.calls) == {"render"} for x in llms)
    # render attempts fail over to the template without leaving the process
    assert not any("compile" in x.calls for x in llms)


def test_plain_text_without_llm_tells_agent_to_fill_packet(tmp_path):
    from mcp.server.mcpserver.exceptions import ToolError

    (a, _, _), _ = _team(tmp_path)
    srv = build_server(a)
    with pytest.raises(ToolError, match="fill `packet`"):
        asyncio.run(srv.call_tool("koine_send", {"to": "Bob", "text": "Meet Monday 9am?"}))
    with pytest.raises(ToolError, match="unknown intent"):
        asyncio.run(srv.call_tool("koine_send", {"to": "Bob", "text": "x",
                                                 "packet": {"intent": "gossip"}}))  # fmt: skip
    with pytest.raises(ToolError, match="invalid packet"):
        asyncio.run(srv.call_tool("koine_send", {"to": "Bob", "text": "x", "packet": {
            "intent": "inform", "reply_by": "next week"}}))  # fmt: skip


def test_tool_schema_describes_the_packet(tmp_path):
    (a, _, _), _ = _team(tmp_path)
    tools = {t.name: t for t in asyncio.run(build_server(a).list_tools())}
    schema = json.dumps(tools["koine_send"].input_schema)
    for word in ('"packet"', '"schedule"', '"pay_request"', "datetime", "ccy", "{name}"):
        assert word in schema, word


def test_email_with_agent_packet_makes_no_llm_call(tmp_path):
    net = MailNet()
    llm_a, llm_b = CountingNoLLM(), CountingNoLLM()
    for n in ("a", "b"):
        Node.init(tmp_path / n, n.upper(), port=1, tz="America/Chicago", emb_id=900, llm="none")
    a = Node(tmp_path / "a", transport=LocalTransport(), provider=llm_a,
             mailbox=net.mailbox("alice@a.example"))  # fmt: skip
    b = Node(tmp_path / "b", transport=LocalTransport(), provider=llm_b,
             mailbox=net.mailbox("bob@b.example"))  # fmt: skip
    sa, sb = build_server(a), build_server(b)
    intro = {"intent": "intro", "gist": "Alice here."}
    first = _call(sa, "koine_send", to="bob@b.example", subject="Intro",
                  text="Hi Bob, Alice here.", packet=intro)  # fmt: skip
    assert first[0]["status"] == "emailed"
    assert _call(sb, "koine_check_mail")["emails"] == 1
    slots = {
        "amount": {"t": "money", "amount": "1250.50", "ccy": "USD"},
        "ref": {"t": "ref", "value": "INV-7"},
        "deadline": {"t": "datetime", "value": "2027-01-15", "tz": None},
    }
    bill = {"intent": "pay_request", "gist": "{ref} is {amount}.", "slots": slots}
    _call(sb, "koine_send", to="alice@a.example", packet=bill,
          text="Invoice INV-7 is $1,250.50, due Jan 15.")  # fmt: skip
    assert _call(sa, "koine_check_mail")["packets"] == 1
    row = _call(sa, "koine_inbox")[-1]
    assert row["intent"] == "pay_request" and row["slots"]["amount"]["amount"] == "1250.50"
    assert "compile" not in llm_a.calls + llm_b.calls
