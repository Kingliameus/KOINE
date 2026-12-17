"""koine CLI (typer)."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Annotated, Any

import httpx
import typer

from .config import default_home, local_tz
from .identity import PublicIdentity

app = typer.Typer(no_args_is_help=True, add_completion=False, help="Koine node CLI")
contact_app = typer.Typer(no_args_is_help=True, help="Manage contacts")
app.add_typer(contact_app, name="contact")

HomeOpt = Annotated[
    Path | None, typer.Option("--home", envvar="KOINE_HOME", help="Node home directory")
]
_state: dict[str, Any] = {}


@app.callback()
def main(home: HomeOpt = None, verbose: bool = typer.Option(False, "-v")) -> None:
    _state["home"] = (home or default_home()).expanduser()
    logging.basicConfig(level=logging.INFO if verbose else logging.WARNING, format="%(message)s")


def _node():
    from .node import Node

    home: Path = _state["home"]
    if not (home / "config.json").exists():
        typer.echo(f"no node at {home}; run `koine init` first", err=True)
        raise typer.Exit(1)
    return Node(home)


def _out(obj: Any) -> None:
    typer.echo(json.dumps(obj, indent=2, default=str))


@app.command()
def init(
    name: str = typer.Option(..., help="Display name"),
    port: int = typer.Option(7420),
    host: str = typer.Option("127.0.0.1"),
    endpoint: str = typer.Option("", help="Public base URL (default http://host:port)"),
    tz: str = typer.Option("", help="IANA time zone (default: local)"),
    autonomy: int = typer.Option(1, min=0, max=2),
    embedder: str = typer.Option("auto", help="auto | nomic | nomic-binary | hash | hash-binary"),
) -> None:
    """Create a node: keypair (0600), config, availability."""
    from .embed import default_emb_id
    from .node import Node

    cfg = Node.init(
        _state["home"], name, host=host, port=port, endpoint=endpoint, tz=tz or local_tz(),
        autonomy=autonomy, emb_id=default_emb_id(embedder),
    )  # fmt: skip
    node = Node(_state["home"])
    typer.echo(f"initialised {cfg.name} at {_state['home']}")
    typer.echo(f"did:      {node.did}")
    typer.echo(f"endpoint: {cfg.endpoint}  emb_id: {cfg.emb_id}  tz: {cfg.tz}")


@app.command()
def whoami(as_json: bool = typer.Option(False, "--json")) -> None:
    """Print this node's DID (or its well-known document)."""
    node = _node()
    if as_json:
        _out(node.well_known())
    else:
        typer.echo(node.did)


@app.command()
def serve(
    host: str = typer.Option("", help="Bind address (default: from config)"),
    port: int = typer.Option(0, help="Bind port (default: from config)"),
) -> None:
    """Run the node daemon."""
    import uvicorn

    from .node import create_app

    node = _node()
    logging.getLogger("koine").setLevel(logging.INFO)
    typer.echo(f"koine node {node.config.name} {node.did} on {node.config.endpoint}")
    if node.start_mail_poller():
        typer.echo(f"email: {node.mailbox.address} synced every {node.config.mail_poll_s}s")
    uvicorn.run(
        create_app(node),
        host=host or node.config.host,
        port=port or node.config.port,
        log_level="warning",
        proxy_headers=True,
    )


@contact_app.command("add")
def contact_add(
    did: str,
    endpoint: str,
    trust: bool = typer.Option(False, "--trust", help="Allow auto-handlers and auto-replies"),
    name: str = typer.Option("", help="Display name (default: from .well-known)"),
) -> None:
    """Add a contact by DID and endpoint."""
    node = _node()
    pub = PublicIdentity.from_did(did)
    if not name:
        from .a2a import SCHEME, discover_did

        try:
            if endpoint.startswith(SCHEME):
                adv, name = discover_did(endpoint)
            else:
                wk = httpx.get(endpoint.rstrip("/") + "/.well-known/koine.json", timeout=3).json()
                adv, name = wk.get("did"), wk.get("name")
            if adv != pub.did:
                typer.echo("warning: endpoint advertises a different DID", err=True)
        except (httpx.HTTPError, ValueError, AttributeError):
            name = ""
    c = node.add_contact(pub.did, endpoint, name or pub.did[-8:], trusted=trust)
    typer.echo(f"added {c.name} ({c.trust}) {c.did} @ {c.endpoint}")


@contact_app.command("list")
def contact_list() -> None:
    for c in _node().store.contacts():
        typer.echo(f"{c.name:<12} {c.trust:<8} {c.did}  {c.endpoint}")


@contact_app.command("block")
def contact_block(ref: str) -> None:
    node = _node()
    c = node.contact(ref)
    node.store.set_trust(c.did, "blocked")
    typer.echo(f"blocked {c.name}")


def _load_blobs(node: Any, paths: list[Path]) -> list[Any]:
    import mimetypes

    out = []
    for p in paths:
        media = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        out.append(node.put_blob(p.read_bytes(), p.name, media))
    return out


@app.command()
def send(
    to: str = typer.Argument(..., help="Contact DID or name, or @group"),
    text: str = typer.Argument(..., help="English message"),
    thread: str = typer.Option("", help="Thread id (hex) to continue"),
    attach: Annotated[
        list[Path] | None,
        typer.Option(
            "--attach",
            "-a",
            exists=True,
            dir_okay=False,
            help="File to share as a context blob (pushed once per peer)",
        ),
    ] = None,  # fmt: skip
    show: bool = typer.Option(False, "--show", help="Print the compiled packet"),
    subject: str = typer.Option("", "--subject", "-s", help="Email subject (email recipients)"),
) -> None:
    """Compile English to a packet, seal it and send it (fan-out for @group).
    An email address as `to` sends email: Koine users get the sealed packet attached."""
    from .blobs import BlobError
    from .compiler import CompileError
    from .llm.base import LLMError
    from .mail import MailError, is_email
    from .packet import packet_to_json

    node = _node()
    th = bytes.fromhex(thread) if thread else None
    try:
        blobs = _load_blobs(node, attach or [])
        if to.startswith("@"):
            outs = node.send_group(to, text, thread=th, attach=blobs)
        elif is_email(to):
            outs = [node.send_email(to, text, subject=subject or None, thread=th, attach=blobs)]
        else:
            outs = [node.send_text(to, text, thread=th, attach=blobs)]
    except MailError as e:
        typer.echo(f"email failed: {e}", err=True)
        raise typer.Exit(2) from None
    except (CompileError, LLMError) as e:
        typer.echo(f"compile failed: {e}", err=True)
        raise typer.Exit(3) from None
    except BlobError as e:
        typer.echo(f"blob push failed: {e.reason}", err=True)
        raise typer.Exit(2) from None
    except KeyError as e:
        typer.echo(str(e).strip("'\""), err=True)
        raise typer.Exit(1) from None
    for out in outs:
        if out.result.detail.get("first_contact"):
            typer.echo(f"{out.status} {to} (first contact: plain email + Koine header)")
            continue
        if out.result.detail.get("via") == "mail":
            out.result.detail.setdefault("route", "email")
        peer = out.result.detail.get("route", out.result.status)
        koine_b = out.wire_bytes + out.blob_bytes
        blob = f" +blob={out.blob_bytes}B" if out.blob_bytes else ""
        typer.echo(
            f"{out.status} {out.packet_id} {out.pkt.intent_name} packet={out.wire_bytes}B{blob} "
            f"email-on-wire={out.email_wire_bytes}B "
            f"({out.email_wire_bytes / koine_b:.2f}x) -> {peer}"
        )
    if outs:
        typer.echo(f"thread {outs[0].pkt.thread.hex()}")
    if show and outs:
        _out(packet_to_json(outs[0].pkt))
    if any(o.status == "failed" for o in outs):
        raise typer.Exit(2)


@app.command()
def share(
    path: Path = typer.Argument(..., exists=True, dir_okay=False),
    to: Annotated[
        list[str] | None, typer.Option("--to", help="Contact or @group (repeatable)")
    ] = None,
) -> None:
    """Push a file to contacts as a context blob; reference it later by its sha256."""
    from .blobs import BlobError

    node = _node()
    (blob,) = _load_blobs(node, [path])
    targets: list[str] = []
    for t in to or []:
        if t.startswith("@"):
            targets += [
                c.did for pub in node.group_ref(t).members
                if (c := node.store.contact_by_pub(pub)) is not None
            ]  # fmt: skip
        else:
            targets.append(node.contact(t).did)
    for did in dict.fromkeys(targets):
        try:
            moved = node.share(did, blob)
        except BlobError as e:
            typer.echo(f"{did[-8:]}: failed ({e.reason})", err=True)
            raise typer.Exit(2) from None
        status = f"sent {moved}B sealed" if moved else "already has it"
        typer.echo(f"{node.contact(did).name}: {status}")
    typer.echo(f"blob:{blob.name} {blob.hex} {len(blob.data)}B")


blob_app = typer.Typer(no_args_is_help=True, help="Context blobs (content-addressed)")
app.add_typer(blob_app, name="blob")


@blob_app.command("list")
def blob_list() -> None:
    node = _node()
    for r in node.store.blobs():
        origin = "self" if r["origin"] == "self" else node.contact(r["origin"]).name
        typer.echo(f"{r['sha'][:16]}  {r['size']:>9}B  {r['name']:<24} from {origin}")


@blob_app.command("get")
def blob_get(
    sha: str = typer.Argument(..., help="sha256 hex or unique prefix"),
    out: Path | None = typer.Option(None, "-o", help="Write to file instead of stdout"),
) -> None:
    got = _node().blob(sha)
    if got is None:
        typer.echo("no such blob (or prefix not unique)", err=True)
        raise typer.Exit(1)
    _, data = got
    if out:
        out.write_bytes(data)
    else:
        typer.echo(data.decode("utf-8", errors="replace"), nl=False)


group_app = typer.Typer(no_args_is_help=True, help="Groups of contacts (fan-out, reply-all)")
app.add_typer(group_app, name="group")


@group_app.command("create")
def group_create(name: str, members: list[str]) -> None:
    g = _node().create_group(name, members)
    typer.echo(f"@{g.name} {g.gid.hex()} ({len(g.members)} members incl. you)")


@group_app.command("list")
def group_list() -> None:
    node = _node()
    for r in node.store.groups():
        _, members = node.store.group(r["gid"])
        names = []
        for pub in members:
            c = node.store.contact_by_pub(pub)
            names.append("you" if pub == node.identity.ed_pub else (c.name if c else "?"))
        typer.echo(f"@{r['name']:<16} {', '.join(names)}")


@app.command()
def inbox(
    thread: str = typer.Option("", help="Filter by thread id prefix"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Show rendered inbound messages and routing decisions."""
    node = _node()
    rows = node.store.inbox(thread or None)
    if as_json:
        _out([dict(r) for r in rows])
        return
    for r in rows:
        peer = node.store.contact_by_ref(r["peer"])
        flag = " [NEEDS APPROVAL]" if r["needs_approval"] else ""
        typer.echo(f"── {r['packet_id'][:12]}  from {peer.name if peer else r['peer'][-8:]}"
                   f"  thread {r['thread'][:8]}  intent={r['intent']}{flag}")  # fmt: skip
        fb = " fallback" if r["fallback"] else ""
        typer.echo(f"   route: {r['handled_by']} (score {r['score']:.2f}{fb}) — {r['note']}")
        typer.echo(f"   Subject: {r['subject']}")
        for line in r["body"].rstrip().splitlines():
            typer.echo(f"   │ {line}")
    pending = node.store.drafts("pending")
    if pending and not thread:
        typer.echo(f"\n{len(pending)} draft(s) awaiting approval — `koine drafts`")


@app.command()
def drafts(as_json: bool = typer.Option(False, "--json")) -> None:
    """List agent drafts held for human approval."""
    from .packet import packet_from_json
    from .render import displays

    node = _node()
    rows = node.store.drafts("pending")
    if as_json:
        _out([dict(r) for r in rows])
        return
    for r in rows:
        pkt = packet_from_json(json.loads(r["payload"]))
        peer = node.store.contact_by_ref(r["peer"])
        typer.echo(f"{r['id']}  to {peer.name if peer else r['peer']}  {pkt.intent_name}  "
                   f"risk={r['risk']}  {displays(pkt)}  ({r['reason']})")  # fmt: skip


@app.command()
def approve(draft_id: str) -> None:
    """Approve and send a held draft."""
    node = _node()
    try:
        out = node.approve(draft_id)
    except KeyError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(1) from e
    typer.echo(f"{out.status} {out.packet_id} {out.pkt.intent_name} wire={out.wire_bytes}B")


@app.command()
def stats(as_json: bool = typer.Option(False, "--json")) -> None:
    """Bytes on the wire vs the equivalent email."""
    s = _node().stats()
    if as_json or "median_packet_bytes" not in s:
        _out(s)
        return
    typer.echo(f"packets:               {s['packets']} ({s['measured']} measured)")
    typer.echo(f"median packet bytes:   {s['median_packet_bytes']}")
    typer.echo(f"median email on wire:  {s['median_email_wire_bytes']}  (headers + MIME + DKIM)")
    typer.echo(f"median email body:     {s['median_email_body_bytes']}")
    typer.echo(f"ratio vs email wire:   {s['ratio_vs_email_wire']}x  (median, gate-1 baseline)")
    typer.echo(f"ratio vs email body:   {s['ratio_vs_email_body']}x  (median)")
    typer.echo(f"last packet:           {s['last_packet_breakdown']}")


if __name__ == "__main__":  # pragma: no cover
    app()


@app.command("mcp-token")
def mcp_token(
    rotate: bool = typer.Option(False, help="Replace the token (old one stops working)"),
) -> None:
    """Create (or show) the bearer token that protects /mcp on `koine serve`."""
    from .mcp_server import ensure_token

    node = _node()
    token = ensure_token(node.home, rotate=rotate)
    url = node.config.endpoint.rstrip("/") + "/mcp"
    typer.echo(f"token saved to {node.home / 'mcp.token'} (0600); restart `koine serve`.")
    typer.echo(f"Claude Code:\n  claude mcp add --transport http koine {url} "
               f'--header "Authorization: Bearer {token}"')  # fmt: skip


@app.command()
def mcp() -> None:
    """Run the MCP server on stdio (for Claude Code and other MCP clients)."""
    try:
        from .mcp_server import run
    except ImportError:  # pragma: no cover
        typer.echo("install the mcp extra: uv sync --extra mcp", err=True)
        raise typer.Exit(1) from None
    run(_node())


mail_app = typer.Typer(no_args_is_help=True, help="Koine over email (works with any mailbox)")
app.add_typer(mail_app, name="mail")


@mail_app.command("setup")
def mail_setup(
    address: str = typer.Option(..., prompt=True, help="Your email address"),
    provider: str = typer.Option("gmail", help="gmail | icloud | fastmail | custom"),
    smtp_host: str = typer.Option("", help="SMTP host (custom)"),
    smtp_port: int = typer.Option(0, help="SMTP port (587 STARTTLS, 465 TLS)"),
    imap_host: str = typer.Option("", help="IMAP host (custom)"),
    imap_port: int = typer.Option(993),
    username: str = typer.Option("", help="Login name if it isn't the address"),
    store_password: bool = typer.Option(
        True, help="Save the app password in mail.json (0600); otherwise set KOINE_MAIL_PASSWORD"
    ),
) -> None:
    """Connect a mailbox with an app password (Gmail: Google Account -> App passwords)."""
    from . import mail

    preset = mail.PRESETS.get(provider, {})
    if provider != "custom" and not preset:
        typer.echo(f"unknown provider {provider!r}; use custom with --smtp-host/--imap-host")
        raise typer.Exit(1)
    cfg = {
        "address": address.strip(),
        "smtp_host": smtp_host or preset.get("smtp_host", ""),
        "smtp_port": smtp_port or preset.get("smtp_port", 587),
        "imap_host": imap_host or preset.get("imap_host", ""),
        "imap_port": imap_port,
    }
    if username:
        cfg["username"] = username
    if not cfg["smtp_host"] or not cfg["imap_host"]:
        typer.echo("custom provider needs --smtp-host and --imap-host", err=True)
        raise typer.Exit(1)
    if store_password:
        cfg["password"] = typer.prompt("App password", hide_input=True)
    home = _node().home
    path = mail.save_config(home, cfg)
    typer.echo(f"saved {path} (0600). Test it with: koine mail sync")


@mail_app.command("sync")
def mail_sync(
    watch: int = typer.Option(0, help="Keep syncing every N seconds"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Fetch new Koine email: learn senders' keys, route sealed packets."""
    import time

    from .mail import MailError

    node = _node()
    while True:
        try:
            res = node.sync_mail()
        except MailError as e:
            typer.echo(f"email failed: {e}", err=True)
            raise typer.Exit(2) from None
        if as_json:
            _out(res)
        else:
            for r in res:
                peer = r.get("peer") or {}
                who = peer.get("contact") or r.get("from", "?")
                flag = f"  ! {peer['conflict']}" if peer.get("conflict") else ""
                typer.echo(f"{who}: {len(r.get('packets', []))} packet(s){flag}")
            if not res and not watch:
                typer.echo("no new Koine email")
        if not watch:
            return
        time.sleep(watch)


@mail_app.command("peers")
def mail_peers() -> None:
    """Addresses whose Koine header this node has seen (trust on first use)."""
    node = _node()
    for r in node.store.mail_peers():
        c = node.store.contact_by_ref(r["did"])
        flag = f"  ! {r['conflict']}" if r["conflict"] else ""
        typer.echo(f"{r['addr']}  {r['did']}  {'contact ' + c.name if c else 'not a contact'}"
                   f"{flag}")  # fmt: skip


hub_app = typer.Typer(no_args_is_help=True, help="Hosted multi-user hub (sign-in + connector)")
app.add_typer(hub_app, name="hub")


@hub_app.command("serve")
def hub_serve(
    host: str = typer.Option("127.0.0.1", help="Bind address"),
    port: int = typer.Option(8000, help="Bind port"),
) -> None:
    """Run the hub. Settings come from the environment (KOINE_HUB_URL, GOOGLE_CLIENT_ID, ...)."""
    import uvicorn

    try:
        from .hub import HubConfig, create_hub_app
    except ImportError:
        typer.echo('the hub needs extras: pip install "koine-node[hub]"', err=True)
        raise typer.Exit(2) from None
    try:
        cfg = HubConfig.from_env()
    except ValueError as e:
        typer.echo(f"hub config: {e}", err=True)
        raise typer.Exit(2) from None
    logging.getLogger("koine").setLevel(logging.INFO)
    idps = ", ".join(n for n, c in (("google", cfg.google), ("microsoft", cfg.microsoft)) if c)
    typer.echo(f"koine hub on {cfg.base_url} (sign-in: {idps or 'none configured'}; "
               f"llm: {cfg.llm}; data: {cfg.data})")  # fmt: skip
    uvicorn.run(create_hub_app(cfg), host=host, port=port, log_level="warning",
                proxy_headers=True)  # fmt: skip
