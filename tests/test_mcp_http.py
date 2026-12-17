"""Remote MCP: /mcp on `koine serve`, guarded by the owner's bearer token."""

from __future__ import annotations

import asyncio
import json
import stat
import threading
import time

import httpx
import pytest

pytest.importorskip("mcp")

import uvicorn  # noqa: E402

from koine.mcp_server import ensure_token, load_token  # noqa: E402
from koine.node import Node, create_app  # noqa: E402

from .test_http import _free_port  # noqa: E402


class _Serve(threading.Thread):
    def __init__(self, app, port: int) -> None:
        super().__init__(daemon=True)
        cfg = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on")
        self.server = uvicorn.Server(cfg)

    def run(self) -> None:
        self.server.run()

    def stop(self) -> None:
        self.server.should_exit = True
        self.join(5)


def _wait(url: str) -> None:
    for _ in range(100):
        try:
            httpx.get(url, timeout=0.2)
            return
        except httpx.HTTPError:
            time.sleep(0.05)


@pytest.fixture
def served(tmp_path):
    port = _free_port()
    Node.init(tmp_path / "n", "Will", port=port, tz="UTC", emb_id=900)
    token = ensure_token(tmp_path / "n")
    node = Node(tmp_path / "n")
    s = _Serve(create_app(node), port)
    s.start()
    _wait(node.config.endpoint + "/koine/v1/health")
    yield node, token
    s.stop()


def test_token_file(tmp_path):
    t = ensure_token(tmp_path)
    assert stat.S_IMODE((tmp_path / "mcp.token").stat().st_mode) == 0o600
    assert ensure_token(tmp_path) == t and load_token(tmp_path) == t
    assert ensure_token(tmp_path, rotate=True) != t


def test_mcp_requires_token(served):
    node, _ = served
    url = node.config.endpoint + "/mcp"
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    hdrs = {"Accept": "application/json, text/event-stream"}
    assert httpx.post(url, json=body, headers=hdrs).status_code == 401
    bad = {**hdrs, "Authorization": "Bearer nope"}
    assert httpx.post(url, json=body, headers=bad).status_code == 401
    health = httpx.get(node.config.endpoint + "/koine/v1/health").json()
    assert health["mcp"] is True  # the node's own routes still work next to /mcp


def test_mcp_client_over_http(served):
    import httpx2
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    node, token = served

    async def run():
        client = httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=10)
        async with client, streamable_http_client(node.config.endpoint + "/mcp",
                                                  http_client=client) as streams:  # fmt: skip
            r, w = streams[0], streams[1]
            async with ClientSession(r, w) as s:
                await s.initialize()
                tools = {t.name for t in (await s.list_tools()).tools}
                who = await s.call_tool("koine_whoami", {})
                path = await s.call_tool("koine_put_context", {"path": "/etc/hostname"})
                return tools, who, path

    tools, who, path = asyncio.run(run())
    assert {"koine_send", "koine_check_mail", "koine_inbox"} <= tools
    data = who.structured_content or json.loads(who.content[0].text)
    assert data["did"] == node.did
    assert path.is_error  # remote servers never read server files


def test_no_token_no_mcp(tmp_path):
    Node.init(tmp_path / "n", "Will", port=_free_port(), tz="UTC", emb_id=900)
    app = create_app(Node(tmp_path / "n"))
    assert not any(
        getattr(r, "path", "") == "" for r in app.routes if r.__class__.__name__ == "Mount"
    )
