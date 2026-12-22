"""MCP server: lets Claude Code (or any MCP client) talk Koine with the node's identity.

Local (stdio):  claude mcp add koine -- koine --home ~/.koine mcp
Remote (HTTP):  `koine mcp-token` once, then `koine serve` exposes /mcp behind that bearer
                token: claude mcp add --transport http koine https://<node>/mcp \
                         --header "Authorization: Bearer <token>"
Sends go out with this node's key. The stdio server and `koine serve` share the node's
SQLite store safely (WAL).
"""

from __future__ import annotations

import functools
import hmac
import json
import os
import secrets
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

from .compiler import CompilerOutput

if TYPE_CHECKING:
    from .node import Node

INSTRUCTIONS = """Koine is a compact, signed and encrypted messaging protocol between agents.
Use it to coordinate with other people's agents (teammates, vendors) instead of email.
- koine_send: write `text` as the message in plain English (it is the email itself for
  people without Koine) AND fill `packet` yourself: intent, one slot per hard fact (dates,
  money, ids, paths, people), and a short gist that refers to slots as {name}. Filling
  `packet` keeps facts exact and means the node runs no language model and bills no API.
  Address a contact by name, a group as @name, or anyone by email address. Reuse a thread
  id to continue a conversation.
- koine_check_mail: pull new Koine email now (the node also syncs on its own).
- Large context (plans, diffs, specs): koine_put_context once, then pass its sha256 in
  `context` on later sends. Peers get each blob once; later messages carry only its hash.
- koine_inbox / koine_thread to read (typed slots and gist included: read those, they are
  exact); koine_get_context to fetch a referenced blob.
- Drafts the node prepared on its own need koine_approve before they are sent."""

MAX_CONTEXT_RETURN = 256 * 1024
TOKEN_FILE = "mcp.token"
F = TypeVar("F", bound=Callable[..., Any])


class _NodeProxy:
    """Resolves the node per call: one server can serve many nodes (the hosted hub)."""

    def __init__(self, resolve: Callable[[], Node]) -> None:
        self._resolve = resolve

    def __getattr__(self, name: str) -> Any:
        return getattr(self._resolve(), name)


def _expected_errors(fn: F) -> F:
    """Turn anticipated failures into MCP tool errors the model can read and act on."""
    from mcp.server.mcpserver.exceptions import ToolError

    from .blobs import BlobError
    from .compiler import CompileError
    from .llm.base import LLMError
    from .mail import MailError

    @functools.wraps(fn)
    def wrapper(*a: Any, **kw: Any) -> Any:
        try:
            return fn(*a, **kw)
        except KeyError as e:
            raise ToolError(str(e.args[0]) if e.args else "not found") from None
        except BlobError as e:
            raise ToolError(f"context blob: {e.reason}") from None
        except (ValueError, OSError, CompileError, LLMError, MailError) as e:
            raise ToolError(str(e)) from None

    return wrapper  # type: ignore[return-value]


def _send_rows(outs: list[Any]) -> list[dict[str, Any]]:
    return [
        {
            "packet_id": o.packet_id,
            "status": o.status,
            "intent": o.pkt.intent_name,
            "thread": o.pkt.thread.hex(),
            "packet_bytes": o.wire_bytes,
            "blob_bytes": o.blob_bytes,
            "email_wire_bytes": o.email_wire_bytes,
            "peer_receipt": o.result.detail,
        }
        for o in outs
    ]


def _payload(row: Any) -> dict[str, Any]:
    try:
        return json.loads(row["payload"] or "{}")
    except ValueError:
        return {}


def build_server(
    node: Node | Callable[[], Node], *, local_files: bool = True, **server_kw: Any
) -> Any:
    """`node` may be a resolver (called per tool call). `local_files=False` for remote
    servers: tools never read server paths. `server_kw` goes to MCPServer (auth)."""
    from mcp.server.mcpserver import MCPServer
    from mcp_types import ToolAnnotations

    from . import __version__
    from .mail import is_email

    if callable(node):
        node = _NodeProxy(node)  # type: ignore[assignment]
    srv = MCPServer("koine", version=__version__, instructions=INSTRUCTIONS, **server_kw)
    read = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
    write = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=True)

    def blobs_for(context: list[str] | None) -> list[Any]:
        out = []
        for sha in context or []:
            got = node.blob(sha)
            if got is None:
                raise ValueError(f"unknown context blob {sha!r}; use koine_put_context first")
            row, data = got
            out.append(node.put_blob(data, row["name"], row["media"]))
        return out

    @srv.tool(annotations=read)
    @_expected_errors
    def koine_whoami() -> dict[str, Any]:
        """This node's identity and endpoints."""
        return node.well_known()

    @srv.tool(annotations=read)
    @_expected_errors
    def koine_contacts() -> list[dict[str, Any]]:
        """Known contacts (name, DID, trust level) and groups (@name with members)."""
        rows: list[dict[str, Any]] = [
            {
                "name": c.name,
                "did": c.did,
                "trust": c.trust,
                "endpoint": c.endpoint,
                "email": c.email,
            }
            for c in node.store.contacts()
        ]
        for g in node.store.groups():
            _, members = node.store.group(g["gid"])
            names = []
            for pub in members:
                c = node.store.contact_by_pub(pub)
                names.append("me" if pub == node.identity.ed_pub else (c.name if c else "?"))
            rows.append({"name": "@" + g["name"], "group": True, "members": names})
        return rows

    @srv.tool(annotations=write)
    @_expected_errors
    def koine_send(
        to: str,
        text: str,
        packet: CompilerOutput | None = None,
        thread: str | None = None,
        context: list[str] | None = None,
        subject: str | None = None,
    ) -> list[dict[str, Any]]:
        """Send a message. `to`: contact name/DID, @group, or an email address. `text`: the
        message in plain English (the email body for people without Koine). `packet`: the
        same message as typed facts, filled by you (recommended: exact, and the node then
        uses no language model). `thread`: hex id to continue. `context`: sha256s from
        koine_put_context (sent once per peer). `subject`: email subject for an address."""
        th = bytes.fromhex(thread) if thread else None
        attach = blobs_for(context)
        if to.startswith("@"):
            outs = node.send_group(to, text, thread=th, attach=attach, fields=packet)
        elif is_email(to):
            outs = [
                node.send_email(to, text, subject=subject, thread=th, attach=attach, fields=packet)
            ]
        else:
            outs = [node.send_text(to, text, thread=th, attach=attach, fields=packet)]
        return _send_rows(outs)

    @srv.tool(annotations=write)
    @_expected_errors
    def koine_check_mail() -> dict[str, Any]:
        """Fetch new Koine email now: learns senders' keys and routes sealed messages."""
        res = node.sync_mail()
        return {
            "emails": len(res),
            "packets": sum(len(r.get("packets", [])) for r in res),
            "new_contacts": [
                r["peer"]["contact"] for r in res if r.get("peer") and r["peer"].get("added")
            ],  # fmt: skip
            "conflicts": [
                r["peer"]["conflict"] for r in res if r.get("peer") and r["peer"].get("conflict")
            ],  # fmt: skip
        }

    @srv.tool(annotations=read)
    @_expected_errors
    def koine_inbox(thread: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        """Received messages, newest last, rendered to English with routing notes."""
        rows = node.store.inbox(thread)[-max(1, min(limit, 200)) :]
        out = []
        for r in rows:
            c = node.store.contact_by_ref(r["peer"])
            p = node.store.packet(r["packet_id"])
            out.append(
                {
                    "packet_id": r["packet_id"],
                    "from": c.name if c else r["peer"],
                    "thread": r["thread"],
                    "intent": r["intent"],
                    "slots": _payload(p).get("slots", {}) if p else {},
                    "gist": _payload(p).get("gist", "") if p else "",
                    "subject": r["subject"],
                    "body": r["body"],
                    "route": r["route"],
                    "needs_approval": bool(r["needs_approval"]),
                    "context": [x["sha256"] for x in _payload(p).get("refs", [])] if p else [],
                }
            )
        return out

    @srv.tool(annotations=read)
    @_expected_errors
    def koine_thread(thread: str) -> list[dict[str, Any]]:
        """Every packet in a thread (both directions) as typed facts: intent, slots, gist."""
        rows = [r for r in node.store.packets() if (r["thread"] or "").startswith(thread)]
        out = []
        for r in rows:
            c = node.store.contact_by_ref(r["peer"])
            pl = _payload(r)
            out.append(
                {
                    "packet_id": r["id"],
                    "direction": r["direction"],
                    "peer": c.name if c else r["peer"],
                    "intent": r["intent"],
                    "slots": pl.get("slots", {}),
                    "gist": pl.get("gist", ""),
                    "context": [x["sha256"] for x in pl.get("refs", [])],
                    "status": r["status"],
                }
            )
        return out

    @srv.tool(annotations=write)
    @_expected_errors
    def koine_put_context(
        content: str | None = None,
        path: str | None = None,
        name: str = "context.md",
        to: list[str] | None = None,
    ) -> dict[str, Any]:
        """Store a context blob (text `content` or a file `path`) and optionally push it to
        contacts/@groups now. Returns its sha256 for `context` on koine_send."""
        if (content is None) == (path is None):
            raise ValueError("give exactly one of content or path")
        if path is not None and not local_files:
            raise ValueError("this server cannot read files; pass the text as `content`")
        if path is not None:
            p = Path(path).expanduser()
            data, name = p.read_bytes(), p.name
        else:
            data = content.encode()  # type: ignore[union-attr]
        media = "text/markdown" if name.endswith(".md") else "text/plain"
        blob = node.put_blob(data, name, media)
        pushed = {}
        for t in to or []:
            members = (
                [node.store.contact_by_pub(m) for m in node.group_ref(t).members]
                if t.startswith("@")
                else [node.contact(t)]
            )
            for c in members:
                if c is not None and c.ed_pub != node.identity.ed_pub:
                    pushed[c.name] = node.share(c.did, blob)
        return {"sha256": blob.hex, "name": blob.name, "bytes": len(data), "pushed": pushed}

    @srv.tool(annotations=read)
    @_expected_errors
    def koine_get_context(sha256: str) -> dict[str, Any]:
        """Fetch a context blob by sha256 (or unique prefix) as text."""
        got = node.blob(sha256)
        if got is None:
            raise ValueError("no such blob here (not received yet, or prefix not unique)")
        row, data = got
        text = data[:MAX_CONTEXT_RETURN].decode("utf-8", errors="replace")
        return {
            "sha256": row["sha"],
            "name": row["name"],
            "media": row["media"],
            "bytes": len(data),
            "truncated": len(data) > MAX_CONTEXT_RETURN,
            "text": text,
        }

    @srv.tool(annotations=read)
    @_expected_errors
    def koine_drafts() -> list[dict[str, Any]]:
        """Replies the node drafted on its own and is holding for approval."""
        out = []
        for d in node.store.drafts():
            pl = _payload(d)
            out.append(
                {
                    "draft_id": d["id"],
                    "to": d["peer"],
                    "intent": pl.get("intent_name"),
                    "slots": pl.get("slots", {}),
                    "gist": pl.get("gist", ""),
                    "reason": d["reason"],
                    "risk": d["risk"],
                }
            )
        return out

    @srv.tool(annotations=write)
    @_expected_errors
    def koine_approve(draft_id: str) -> list[dict[str, Any]]:
        """Send a held draft."""
        return _send_rows([node.approve(draft_id)])

    return srv


def run(node: Node) -> None:
    build_server(node).run("stdio")


# --- remote (streamable HTTP) -----------------------------------------------------
def ensure_token(home: Path, rotate: bool = False) -> str:
    """The node owner's bearer token for /mcp (mode 0600). Returned, never logged."""
    path = Path(home) / TOKEN_FILE
    if path.exists() and not rotate:
        return path.read_text().strip()
    token = secrets.token_urlsafe(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(token + "\n")
    os.chmod(path, 0o600)
    return token


def load_token(home: Path) -> str | None:
    path = Path(home) / TOKEN_FILE
    return path.read_text().strip() or None if path.exists() else None


class StaticTokenVerifier:
    """One bearer token, one owner (self-hosted nodes)."""

    def __init__(self, token: str, subject: str) -> None:
        self._token, self._subject = token, subject

    async def verify_token(self, token: str) -> Any:
        from mcp.server.auth.provider import AccessToken

        if not hmac.compare_digest(token.encode(), self._token.encode()):
            return None
        return AccessToken(token=token, client_id="owner", scopes=[], subject=self._subject)


def http_app(
    node: Node | Callable[[], Node], path: str = "/mcp", **server_kw: Any
) -> tuple[Any, Any]:
    """(Starlette app serving MCP at `path`, MCPServer). Run `srv.session_manager.run()`
    in the parent app's lifespan when mounting. Stateless JSON: any number of workers."""
    from mcp.server.transport_security import TransportSecuritySettings

    srv = build_server(node, local_files=False, **server_kw)
    app = srv.streamable_http_app(
        streamable_http_path=path,
        stateless_http=True,
        json_response=True,
        # bearer auth guards every request; Host checks would break reverse proxies
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    return app, srv


def owner_http_app(node: Node, token: str) -> tuple[Any, Any]:
    from mcp.server.auth.settings import AuthSettings

    auth = AuthSettings(issuer_url=node.config.endpoint, resource_server_url=None)
    return http_app(node, auth=auth, token_verifier=StaticTokenVerifier(token, node.did))
