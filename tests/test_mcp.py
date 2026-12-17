"""MCP server tools, driven in-process against two LocalTransport nodes."""

from __future__ import annotations

import asyncio
import json

import pytest

pytest.importorskip("mcp")

from koine.mcp_server import build_server  # noqa: E402

from .helpers import make_team  # noqa: E402


def _call(srv, tool: str, **args):
    res = asyncio.run(srv.call_tool(tool, args))
    assert not res.is_error, res
    sc = res.structured_content
    if sc is not None:
        return sc["result"] if set(sc) == {"result"} else sc
    return json.loads(res.content[0].text)


def test_tools_listed_with_annotations(tmp_path):
    (a, _, _), _ = make_team(tmp_path)
    tools = {t.name: t for t in asyncio.run(build_server(a).list_tools())}
    assert {"koine_send", "koine_inbox", "koine_thread", "koine_put_context",
            "koine_get_context", "koine_drafts", "koine_approve", "koine_contacts",
            "koine_whoami"} <= set(tools)  # fmt: skip
    assert tools["koine_inbox"].annotations.read_only_hint is True
    assert tools["koine_send"].annotations.read_only_hint is False


def test_agent_workflow_over_mcp(tmp_path):
    (a, b, c), t = make_team(tmp_path)
    a.create_group("core", ["Bob", "Carol"])
    sa, sb = build_server(a), build_server(b)
    contacts = _call(sa, "koine_contacts")
    assert any(x["name"] == "@core" and set(x["members"]) == {"me", "Bob", "Carol"}
               for x in contacts)  # fmt: skip
    plan = "# Plan\n" + "\n".join(f"- step {i}" for i in range(500))
    put = _call(sa, "koine_put_context", content=plan, name="plan.md", to=["@core"])
    assert set(put["pushed"]) == {"Bob", "Carol"} and all(v > 0 for v in put["pushed"].values())
    sent = _call(sa, "koine_send", to="@core", text="Start step 1 Monday 9am CT.",
                 context=[put["sha256"]])  # fmt: skip
    assert len(sent) == 2 and all(s["blob_bytes"] == 0 for s in sent)  # already pushed
    inbox = _call(sb, "koine_inbox")
    assert inbox[-1]["context"] == [put["sha256"]]
    got = _call(sb, "koine_get_context", sha256=put["sha256"][:12])
    assert got["text"] == plan and got["name"] == "plan.md"
    th = _call(sb, "koine_thread", thread=sent[0]["thread"])
    assert th[0]["slots"]["when"]["t"] == "datetime"
    reply = _call(sb, "koine_send", to="@core", text="On it.", thread=sent[0]["thread"])
    assert reply[0]["thread"] == sent[0]["thread"]
    assert _call(sa, "koine_drafts") == []


def test_expected_failures_reach_the_model(tmp_path):
    # In-process call_tool raises ToolError; the protocol layer turns it into is_error=True
    # with this message (UnexpectedToolError would hide the text as a crash).
    from mcp.server.mcpserver.exceptions import ToolError

    (a, _, _), _ = make_team(tmp_path)
    srv = build_server(a)
    with pytest.raises(ToolError, match="unknown context blob"):
        asyncio.run(srv.call_tool("koine_send", {"to": "Bob", "text": "x", "context": ["ab" * 32]}))
    with pytest.raises(ToolError, match="unknown contact"):
        asyncio.run(srv.call_tool("koine_send", {"to": "Mallory", "text": "x"}))
    with pytest.raises(ToolError, match="exactly one"):
        asyncio.run(srv.call_tool("koine_put_context", {}))


def test_email_over_mcp(tmp_path):
    from .helpers import make_mail_pair

    a, b, net = make_mail_pair(tmp_path)
    sa, sb = build_server(a), build_server(b)
    first = _call(sa, "koine_send", to="bob@b.example", text="Hi Bob, Alice here.",
                  subject="Intro")  # fmt: skip
    assert first[0]["status"] == "emailed"
    checked = _call(sb, "koine_check_mail")
    assert checked["emails"] == 1 and checked["packets"] == 0
    _call(sb, "koine_send", to="alice@a.example", text="Can we meet Tuesday 3pm CT?")
    got = _call(sa, "koine_check_mail")
    assert got["packets"] == 1 and got["new_contacts"] == ["Bob"]
    assert any(c["email"] == "bob@b.example" for c in _call(sa, "koine_contacts"))


def test_remote_server_never_reads_paths(tmp_path):
    from mcp.server.mcpserver.exceptions import ToolError

    (a, _, _), _ = make_team(tmp_path)
    srv = build_server(a, local_files=False)
    secret = tmp_path / "secret.txt"
    secret.write_text("server file")
    with pytest.raises(ToolError, match="cannot read files"):
        asyncio.run(srv.call_tool("koine_put_context", {"path": str(secret)}))
