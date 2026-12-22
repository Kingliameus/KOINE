"""Koine node: runtime (`Node`) and FastAPI daemon (`create_app`).

POST /koine/v1/inbox          raw envelope bytes (application/koine+cbor)
GET  /.well-known/koine.json  {did, endpoints[], emb_ids[], ...}
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import statistics
import threading
import uuid
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

from fastapi import BackgroundTasks, FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from . import PROTOCOL_VERSION, __version__, a2a, blobs, mail
from .a2a import A2A_PATH, AutoTransport
from .baseline import email_wire_bytes
from .blobs import Blob, BlobDir, BlobError, make_blob
from .compiler import CompileContext, CompilerOutput, compile_fields, compile_message
from .config import AVAILABILITY, DB, KEYFILE, NodeConfig
from .crypto import build_envelope, open_envelope
from .embed import default_emb_id, get_space
from .handlers import Availability, default_handlers
from .handlers.base import Draft
from .handlers.scheduler import first_when
from .identity import Identity, PublicIdentity
from .interpreter import DecodedPacket, RateLimiter, Rejected, interpret
from .llm.base import LLMProvider, get_provider
from .mail import Mailbox, MailError
from .packet import (
    MAX_WIRE,
    AttachmentRef,
    Envelope,
    GroupRef,
    Intent,
    SemanticPacket,
    packet_from_json,
    packet_id,
    packet_to_json,
    size_report,
)
from .render import render_packet, split_email, subject_for, template_render
from .router import Router
from .store import Contact, Store
from .transport import SendResult, Transport

log = logging.getLogger("koine.node")
Fields = CompilerOutput | dict[str, Any]  # caller-extracted facts (MCP `packet`)


@dataclass
class SendOutcome:
    packet_id: str
    status: str
    wire_bytes: int
    english_bytes: int
    email_wire_bytes: int
    result: SendResult
    pkt: SemanticPacket
    blob_bytes: int = 0  # context blob bytes pushed for this send (0 when deduped)


class Node:
    def __init__(
        self,
        home: Path,
        transport: Transport | None = None,
        provider: LLMProvider | None = None,
        mailbox: Mailbox | None = None,
    ) -> None:
        self.home = Path(home)
        self.config = NodeConfig.load(self.home)
        self.identity = Identity.load(self.home / KEYFILE)
        self.store = Store(self.home / DB)
        self.space = get_space(self.config.emb_id)
        self.provider = provider or get_provider(os.environ.get("KOINE_LLM") or self.config.llm)
        self.transport = transport or AutoTransport()
        self.rate = RateLimiter()
        self.blobdir = BlobDir(self.home / "blobs")
        self.handlers = {h.name: h for h in default_handlers()}
        self.router = Router(self.space, list(self.handlers.values()), self.config.route_threshold)
        self._mail_error = ""
        self.mailbox = mailbox
        if mailbox is None:
            try:
                self.mailbox = mail.load_mailbox(self.home)
            except (MailError, OSError, ValueError, KeyError) as e:  # bad mail.json: mail off
                self._mail_error = str(e)
                log.warning("email disabled: %s", e)

    # --- setup -----------------------------------------------------------
    @classmethod
    def init(cls, home: Path, name: str, **cfg: Any) -> NodeConfig:
        home = Path(home)
        home.mkdir(parents=True, exist_ok=True)
        os.chmod(home, 0o700)
        if (home / KEYFILE).exists():
            raise FileExistsError(f"node already initialised at {home}")
        cfg.setdefault("emb_id", default_emb_id())
        config = NodeConfig(name=name, **cfg)
        Identity.generate().save(home / KEYFILE)
        config.save(home)
        Availability(tz=config.tz, path=home / AVAILABILITY).save()
        return config

    @property
    def did(self) -> str:
        return self.identity.did

    def well_known(self) -> dict[str, Any]:
        return {
            "v": PROTOCOL_VERSION,
            "did": self.did,
            "name": self.config.name,
            "endpoints": [self.config.endpoint],
            "a2a": self.config.endpoint.rstrip("/") + A2A_PATH,
            "emb_ids": [self.config.emb_id],
            "postage_bits": self.config.min_postage_unknown,
            "email": self.mailbox is not None,
            "software": f"koine/{__version__}",
        }

    def availability(self) -> Availability:
        return Availability.load(self.home / AVAILABILITY, self.config.tz)

    def add_contact(self, did: str, endpoint: str, name: str, trusted: bool = False) -> Contact:
        pub = PublicIdentity.from_did(did)
        self.store.add_contact(
            pub.did, pub.ed_pub, name, endpoint, "trusted" if trusted else "known"
        )
        c = self.store.contact_by_pub(pub.ed_pub)
        assert c is not None
        return c

    def contact(self, ref: str) -> Contact:
        c = self.store.contact_by_ref(ref)
        if c is None:
            raise KeyError(f"unknown contact {ref!r}; add it with `koine contact add`")
        return c

    # --- outbound --------------------------------------------------------
    def compile(self, text: str, thread: bytes | None = None, reply_to: bytes | None = None,
                auth: int = 0, fields: Fields | None = None) -> SemanticPacket:  # fmt: skip
        """`fields`: facts the calling agent already extracted (MCP `packet`). Then no LLM
        runs here, so a Claude or ChatGPT subscription does the language work."""
        ctx = CompileContext(default_tz=self.config.tz, thread=thread, reply_to=reply_to, auth=auth)
        if fields is not None:
            return compile_fields(fields, self.space, ctx)
        return compile_message(text, self.provider, self.space, ctx)

    def send_text(
        self,
        to: str,
        text: str,
        thread: bytes | None = None,
        refs: list[AttachmentRef] | None = None,
        attach: list[Blob] | None = None,
        fields: Fields | None = None,
    ) -> SendOutcome:
        """Compile and send to one contact (or an email address). `attach` blobs are
        pushed first (deduped); over email they ride in the same message."""
        if mail.is_email(to):  # addressed by email: it goes by email, Koine rides along
            return self.send_email(to, text, thread=thread, attach=attach, fields=fields)
        c = self.contact(to)
        pkt = self.compile(text, thread=thread, auth=0, fields=fields)
        moved = sum(self.share(c.did, b) for b in attach or [])
        pkt.refs = list(refs or []) + [b.ref() for b in attach or []]
        return self.send_packet(
            c, pkt, status="sent", english=(subject_for(pkt), text), blob_bytes=moved
        )

    # --- groups ----------------------------------------------------------
    def create_group(self, name: str, members: list[str]) -> GroupRef:
        pubs = [self.identity.ed_pub] + [self.contact(m).ed_pub for m in members]
        pubs = list(dict.fromkeys(pubs))
        ref = GroupRef(gid=os.urandom(16), name=name.removeprefix("@"), members=pubs)
        self.store.put_group(ref.gid.hex(), ref.name, ref.members, "self")
        return ref

    def group_ref(self, name: str) -> GroupRef:
        g = self.store.group(name)
        if g is None:
            raise KeyError(f"unknown group {name!r}; create it with `koine group create`")
        row, members = g
        return GroupRef(gid=bytes.fromhex(row["gid"]), name=row["name"], members=members)

    def send_group(
        self,
        name: str,
        text: str,
        thread: bytes | None = None,
        attach: list[Blob] | None = None,
        fields: Fields | None = None,
    ) -> list[SendOutcome]:
        """Compile once, then seal and send one envelope per member on a shared thread."""
        g = self.group_ref(name)
        pkt = self.compile(text, thread=thread, auth=0, fields=fields)
        pkt.refs = [b.ref() for b in attach or []]
        pkt.group = g
        outs = []
        for pub in g.members:
            if pub == self.identity.ed_pub:
                continue
            c = self.store.contact_by_pub(pub)
            if c is None or c.trust == "blocked":
                log.info("group %s: skipping member without contact", g.name)
                continue
            moved = sum(self.share(c.did, b) for b in attach or [])
            outs.append(
                self.send_packet(c, pkt, "sent", english=(subject_for(pkt), text), blob_bytes=moved)
            )
        return outs

    # --- context blobs ---------------------------------------------------
    def put_blob(self, data: bytes, name: str, media: str = "application/octet-stream") -> Blob:
        """Store content locally (content-addressed) without sending it."""
        blob = make_blob(data, name, media)
        self.blobdir.put(blob)
        self.store.add_blob(blob.hex, blob.name, blob.media, len(blob.data), "self")
        return blob

    def share(self, to: str, blob: Blob) -> int:
        """Push a blob to a contact unless they already have it. Returns wire bytes moved."""
        c = self.contact(to)
        if self.store.blob_sent(blob.hex, c.did) or c.endpoint.startswith("mailto:"):
            return 0  # email contacts get blobs attached to the next email
        wire = blobs.seal(self.identity, c.ed_pub, blob)
        res = self.transport.send_blob(c.endpoint, wire)
        if not res.ok:
            raise BlobError(res.status or 502, str(res.detail.get("error", "blob push failed")))
        self.store.mark_blob_sent(blob.hex, c.did)
        log.info("blob %s -> %s %dB", blob.hex[:8], c.name, len(wire))
        return len(wire)

    def receive_blob(self, wire: bytes) -> dict[str, Any]:
        sender, _ = blobs.peek_sender(wire)
        contact = self.store.contact_by_pub(sender)
        if contact is None or contact.trust == "blocked":
            raise BlobError(403, "blobs are accepted from contacts only")
        if not self.rate.allow(sender, self.config.rate_per_min, self.config.rate_burst):
            raise BlobError(429, "rate limited")
        _, blob = blobs.open_(self.identity, wire)
        self.blobdir.put(blob)
        self.store.add_blob(blob.hex, blob.name, blob.media, len(blob.data), contact.did)
        self.store.mark_blob_sent(blob.hex, contact.did)  # they have it; never echo it back
        log.info("blob %s from %s %dB", blob.hex[:8], contact.name, len(blob.data))
        return {"sha256": blob.hex, "size": len(blob.data), "stored": True}

    def blob(self, sha_prefix: str) -> tuple[Any, bytes] | None:
        row = self.store.blob(sha_prefix)
        if row is None:
            return None
        data = self.blobdir.get(row["sha"])
        return (row, data) if data is not None else None

    def _attachments(self, pkt: SemanticPacket) -> list[tuple[str, str, bytes]]:
        """Files an email would have to carry for this packet (baseline accounting)."""
        out = []
        for r in pkt.refs:
            got = self.blob(r.sha256.hex())
            if got is not None:
                out.append((got[0]["name"], got[0]["media"], got[1]))
        return out

    def _refs_note(self, pkt: SemanticPacket) -> str:
        if not pkt.refs:
            return ""
        lines = []
        for r in pkt.refs:
            have = self.blobdir.get(r.sha256.hex()) is not None
            lines.append(f"- {r.uri} {r.sha256.hex()[:12]} ({'ready' if have else 'missing'})")
        return "\n\nContext:\n" + "\n".join(lines)

    def send_packet(self, c: Contact, pkt: SemanticPacket, status: str,
                    english: tuple[str, str] | None = None,
                    blob_bytes: int = 0, via: str | None = None) -> SendOutcome:  # fmt: skip
        """`english` = (subject, body) of the equivalent email; template-rendered if None.
        `via="mail"` (or a `mailto:` endpoint) delivers by email with the packet attached."""
        if pkt.emb is None:
            pkt.emb, pkt.emb_id = self.space.encode(pkt.embed_input()), self.space.emb_id
        env = build_envelope(self.identity, c.ed_pub, pkt, postage_bits=self.config.postage_bits)
        wire = env.encode()
        pid = packet_id(wire).hex()
        by_mail = via == "mail" or c.endpoint.startswith("mailto:")
        if by_mail and english is None:  # a human reads this one: render properly
            r = render_packet(pkt, self.provider, self.config.name, c.name)
            english = (r.subject, r.body)
        subject, body = english or split_email(template_render(pkt, self.config.name, c.name))
        english_bytes = len(body.encode())
        ewire = email_wire_bytes(subject, body, self.config.name, c.name,
                                 attachments=self._attachments(pkt))  # fmt: skip
        if by_mail:
            res, moved = self._deliver_mail(c, wire, pkt, pid, (subject, body))
            blob_bytes += moved
        else:
            res = self.transport.send(c.endpoint, wire)
            if not res.ok and c.email and self.mailbox and self.config.mail_fallback:
                log.info("direct delivery to %s failed; falling back to email", c.name)
                res, moved = self._deliver_mail(c, wire, pkt, pid, (subject, body))
                blob_bytes += moved
                by_mail = res.ok
        final = status if res.ok else "failed"
        self.store.add_packet(
            id=pid, direction="out", peer=c.did, thread=pkt.thread.hex(),
            reply_to=pkt.reply_to.hex() if pkt.reply_to else None, ts=env.ts,
            intent=pkt.intent_name, status=final, wire=wire, wire_bytes=len(wire),
            english_bytes=english_bytes, email_wire_bytes=ewire, payload=_json(packet_to_json(pkt)),
            blob_bytes=blob_bytes, via="mail" if by_mail else "direct",
        )  # fmt: skip
        log.info("out %s -> %s %s %dB %s", pid[:8], c.name, pkt.intent_name, len(wire), final)
        if res.ok and pkt.intent == Intent.accept:
            fw = first_when(pkt)
            if fw and not fw[1].is_date:
                dur = next((s.seconds for s in pkt.slots.values() if s.t == "duration"), None)
                self.availability().book(
                    fw[1].as_datetime(),
                    timedelta(seconds=dur or 60 * self.availability().default_duration_min),
                    f"Koine: {c.name}",
                )
        return SendOutcome(pid, final, len(wire), english_bytes, ewire, res, pkt, blob_bytes)

    # --- inbound ---------------------------------------------------------
    def receive(self, wire: bytes, via: str = "direct") -> dict[str, Any]:
        """Verify, gate, decode, route and persist. Fast path: no LLM calls."""
        window = self.config.mail_window_ms if via == "mail" else None
        d = interpret(self, wire, window_ms=window)
        g = d.pkt.group
        if (
            g is not None
            and d.gate == "pass"
            and d.env.sender in g.members
            and self.identity.ed_pub in g.members
        ):
            self.store.put_group(g.gid.hex(), g.name, g.members, d.sender.did)
        dec = self.router.route(d, self)
        status = "quarantined" if d.gate == "quarantine" else "routed"
        self.store.add_packet(
            id=d.id, direction="in", peer=d.sender.did, thread=d.pkt.thread.hex(),
            reply_to=d.pkt.reply_to.hex() if d.pkt.reply_to else None, ts=d.env.ts,
            intent=d.pkt.intent_name, status=status, route=dec.handler, score=dec.score,
            fallback=int(dec.fallback), wire=wire, wire_bytes=len(wire),
            payload=_json(packet_to_json(d.pkt)), note=dec.reason, via=via,
        )  # fmt: skip
        log.info("in %s from %s -> %s (%s)", d.id[:8], d.sender_name, dec.handler, status)
        return {
            "id": d.id,
            "status": status,
            "route": dec.handler,
            "score": dec.score,
            "fallback": dec.fallback,
            "needs_approval": dec.needs_approval,
            "reason": dec.reason,
        }

    def dispatch(self, pid: str) -> None:
        """Run the routed handler, render for the human, apply outbound policy to drafts."""
        row = self.store.packet(pid)
        if row is None or row["status"] not in ("routed", "quarantined"):
            return
        env = Envelope.decode(row["wire"])
        pkt = open_envelope(self.identity, env)
        contact = self.store.contact_by_pub(env.sender)
        gate = "pass" if contact else "quarantine"
        d = DecodedPacket(
            pid, env, pkt, PublicIdentity(env.sender), contact, gate, len(row["wire"]),
            row["created_ms"],
        )  # fmt: skip
        handler = self.handlers.get(row["route"] or "human_inbox", self.handlers["human_inbox"])
        try:
            result = handler.handle(d, self)
        except Exception as e:  # handler bugs must not lose the packet
            log.exception("handler %s failed", handler.name)
            handler = self.handlers["human_inbox"]
            result = handler.handle(d, self)
            result.note = f"handler error ({type(e).__name__}); " + result.note
        notes = [row["note"] or "", result.note]
        if contact is not None:
            for draft in result.drafts:
                notes.append(self._apply_policy(contact, draft, pid, via=row["via"]))
        r = render_packet(pkt, self.provider, d.sender_name, self.config.name)
        body = r.body + self._refs_note(pkt)
        self.store.add_inbox(
            pid, subject=r.subject, body=body, method=r.method, handled_by=handler.name,
            note="; ".join(n for n in notes if n),
            needs_approval=int(gate != "pass" or "risk gate" in (row["note"] or "")),
        )  # fmt: skip
        self.store.update_packet(pid, status="handled" if d.gate == "pass" else "quarantined-held",
                                 english_bytes=len(r.body.encode()),
                                 email_wire_bytes=email_wire_bytes(r.subject, r.body, d.sender_name,
                                                                   self.config.name))  # fmt: skip

    def _apply_policy(
        self, c: Contact, draft: Draft, in_reply_to: str, via: str | None = None
    ) -> str:
        """Replies go back on the carrier the message arrived on (email stays email)."""
        a = self.config.autonomy
        auto = c.trusted and (a == 2 or (a == 1 and draft.risk == "low"))
        if auto:
            draft.pkt.auth = 2
            out = self.send_packet(c, draft.pkt, status="auto-sent", via=via)
            return f"auto-sent {draft.pkt.intent_name} {out.packet_id[:8]} ({draft.reason})"
        draft.pkt.auth = 0
        did = uuid.uuid4().hex[:12]
        self.store.add_draft(did, c.did, in_reply_to, packet_to_json(draft.pkt), draft.reason,
                             draft.risk)  # fmt: skip
        return (
            f"draft {draft.pkt.intent_name} {did} awaiting `koine approve {did}` ({draft.reason})"
        )

    def approve(self, draft_id: str) -> SendOutcome:
        row = self.store.draft(draft_id)
        if row is None or row["status"] != "pending":
            raise KeyError(f"no pending draft {draft_id!r}")
        c = self.store.contact_by_ref(row["peer"])
        if c is None:
            raise KeyError("draft peer is no longer a contact")
        pkt = packet_from_json(_unjson(row["payload"]))
        pkt.auth = 0
        orig = self.store.packet(row["in_reply_to"]) if row["in_reply_to"] else None
        out = self.send_packet(c, pkt, status="sent", via=orig["via"] if orig else None)
        self.store.update_draft(row["id"], status="sent" if out.result.ok else "failed",
                                sent_packet=out.packet_id)  # fmt: skip
        return out

    # --- email -----------------------------------------------------------
    def _mailbox(self) -> Mailbox:
        if self.mailbox is None:
            raise MailError(self._mail_error or "email is not set up; run `koine mail setup`")
        return self.mailbox

    def _public_endpoint(self) -> str:
        """Advertise the endpoint only if others can reach it (not loopback)."""
        ep = self.config.endpoint
        host = ep.split("://", 1)[-1].split("/", 1)[0].rsplit(":", 1)[0].strip("[]")
        if host in ("localhost", "0.0.0.0", "::1") or host.startswith("127."):
            return ""
        return ep

    def _deliver_mail(
        self, c: Contact, wire: bytes, pkt: SemanticPacket, pid: str, english: tuple[str, str]
    ) -> tuple[SendResult, int]:
        try:
            mb = self._mailbox()
        except MailError as e:
            return SendResult(False, 0, {"error": str(e), "via": "mail"}), 0
        to = c.email or c.endpoint.removeprefix("mailto:")
        blob_wires: list[tuple[str, bytes]] = []
        for ref in pkt.refs:  # context the recipient doesn't have yet rides along, sealed
            sha = ref.sha256.hex()
            got = None if self.store.blob_sent(sha, c.did) else self.blob(sha)
            if got is not None:
                b = make_blob(got[1], got[0]["name"], got[0]["media"])
                blob_wires.append((sha, blobs.seal(self.identity, c.ed_pub, b)))
        msg = mail.compose(
            self.identity, self.config.name, mb.address, to, english[0], english[1],
            endpoint=self._public_endpoint(), wire=wire, blob_wires=blob_wires,
            msg_id=mail.message_id(pid, mb.address),
            in_reply_to=mail.message_id(pkt.reply_to.hex(), to) if pkt.reply_to else None,
            footer=self._footer(),
        )  # fmt: skip
        try:
            mb.send(msg)
        except MailError as e:
            return SendResult(False, 0, {"error": str(e), "via": "mail"}), 0
        for sha, _ in blob_wires:
            self.store.mark_blob_sent(sha, c.did)
        self.store.add_mail_out(to, pid, english[0])
        log.info("mail %s -> %s %dB packet", pid[:8], c.name, len(wire))
        return SendResult(True, 250, {"via": "mail"}), sum(len(w) for _, w in blob_wires)

    def send_email(
        self,
        to: str,
        text: str,
        subject: str | None = None,
        thread: bytes | None = None,
        attach: list[Blob] | None = None,
        fields: Fields | None = None,
    ) -> SendOutcome:
        """Email `to`. Koine recipients (key known) get the sealed packet attached; anyone
        else gets a normal email whose signed header introduces this node."""
        to = mail.norm_addr(to)
        mb = self._mailbox()
        pkt = self.compile(text, thread=thread, auth=0, fields=fields)
        pkt.refs = [b.ref() for b in attach or []]
        subject = subject or subject_for(pkt)
        c = self.store.contact_by_email(to) or self._promote_mail_peer(to)
        if c is not None:
            return self.send_packet(c, pkt, "sent", english=(subject, text), via="mail")
        files = [(b.name, b.media, b.data) for b in attach or []]
        msg = mail.compose(
            self.identity, self.config.name, mb.address, to, subject, text,
            endpoint=self._public_endpoint(), files=files, footer=self._footer(),
        )  # fmt: skip
        try:
            mb.send(msg)
        except MailError as e:
            res = SendResult(False, 0, {"error": str(e), "via": "mail"})
        else:
            res = SendResult(True, 250, {"via": "mail", "first_contact": True})
            self.store.add_mail_out(to, None, subject)
        raw = msg.as_bytes()
        log.info("mail first contact -> %s %s", to.split("@")[-1], "ok" if res.ok else "failed")
        return SendOutcome("", "emailed" if res.ok else "failed", 0, len(text.encode()),
                           len(raw), res, pkt)  # fmt: skip

    def _footer(self) -> bool | str:
        link = self.config.mail_footer_link
        if not self.config.mail_footer or not link:
            return self.config.mail_footer
        return mail.JOIN_FOOTER.format(link=link)

    def _promote_mail_peer(self, addr: str) -> Contact | None:
        """You email someone whose node introduced itself: they become a contact."""
        row = self.store.mail_peer(addr)
        if row is None or row["conflict"]:
            return None
        c = self.store.contact_by_ref(row["did"])
        if c is None:
            c = self.add_contact(row["did"], f"mailto:{addr}", row["name"] or addr)
        self.store.set_contact_email(c.did, addr)
        return self.store.contact_by_ref(c.did)

    def ingest_email(self, raw: bytes, key: str | None = None) -> dict[str, Any]:
        """Process one received email: learn the sender's key, then any sealed parts."""
        inb = mail.parse(raw)
        key = key or inb.message_id or packet_id(raw).hex()
        if self.store.mail_seen(key):
            return {"key": key, "skipped": "already processed"}
        out: dict[str, Any] = {"key": key, "from": inb.from_addr, "peer": None,
                               "packets": [], "blobs": []}  # fmt: skip
        if inb.peer is not None:
            out["peer"] = self._learn_mail_peer(inb.peer, inb.from_name)
        for bw in inb.blobs:
            try:
                out["blobs"].append(self.receive_blob(bw))
            except BlobError as e:
                out["blobs"].append({"error": e.reason, "status": e.status})
        for w in inb.packets:
            try:
                res = self.receive(w, via="mail")
            except Rejected as e:
                out["packets"].append({"error": e.reason, "status": e.status})
                continue
            self.dispatch(res["id"])
            out["packets"].append(res)
        self.store.mark_mail_seen(key)
        return out

    def _learn_mail_peer(self, peer: mail.MailPeer, name: str) -> dict[str, Any]:
        conflict = self.store.put_mail_peer(peer.addr, peer.did, peer.endpoint, name)
        if conflict:
            log.warning("mail key conflict: %s", conflict)
            return {"did": peer.did, "conflict": conflict}
        pub = PublicIdentity.from_did(peer.did)
        c = self.store.contact_by_pub(pub.ed_pub)
        if c is not None:
            if not c.email:
                self.store.set_contact_email(c.did, peer.addr)
            if peer.endpoint and c.endpoint != peer.endpoint:  # signed by their key
                self.store.set_endpoint(c.did, peer.endpoint)
            return {"did": peer.did, "contact": c.name}
        if self.store.emailed(peer.addr):  # you wrote to them first: a correspondent
            c = self._promote_mail_peer(peer.addr)
            if c is not None and peer.endpoint:
                self.store.set_endpoint(c.did, peer.endpoint)
            return {"did": peer.did, "contact": c.name if c else None, "added": True}
        return {"did": peer.did, "contact": None}

    def sync_mail(self) -> list[dict[str, Any]]:
        mb = self._mailbox()
        results = []
        for mid, raw in mb.fetch(seen=lambda m: self.store.mail_seen(f"{mb.provider}:{m}")):
            key = f"{mb.provider}:{mid}"
            if self.store.mail_seen(key):
                continue
            try:
                results.append(self.ingest_email(raw, key=key))
            except MailError as e:
                self.store.mark_mail_seen(key)
                results.append({"key": key, "error": str(e)})
        return results

    def start_mail_poller(self, interval_s: int | None = None) -> threading.Thread | None:
        interval = self.config.mail_poll_s if interval_s is None else interval_s
        if self.mailbox is None or interval <= 0:
            return None
        stop = threading.Event()

        def loop() -> None:
            while not stop.wait(interval):
                try:
                    for r in self.sync_mail():
                        log.info("mail in %s: %d packet(s)", r.get("from", "?").split("@")[-1],
                                 len(r.get("packets", [])))  # fmt: skip
                except Exception as e:  # noqa: BLE001 - keep polling
                    log.warning("mail sync failed: %s", type(e).__name__)

        t = threading.Thread(target=loop, name="koine-mail", daemon=True)
        t.stop = stop  # type: ignore[attr-defined]
        t.start()
        return t

    # --- reporting -------------------------------------------------------
    def stats(self) -> dict[str, Any]:
        """Packet bytes vs the equivalent email: as transmitted (gate-1 baseline) and body only."""
        rows = [r for r in self.store.packets() if r["wire_bytes"] and r["email_wire_bytes"]]
        out: dict[str, Any] = {"packets": len(self.store.packets()), "measured": len(rows)}
        if rows:
            med = statistics.median
            wires = [r["wire_bytes"] for r in rows]
            ewire = [r["email_wire_bytes"] for r in rows]
            body = [r["english_bytes"] for r in rows]
            out |= {
                "median_packet_bytes": med(wires),
                "median_email_wire_bytes": med(ewire),
                "median_email_body_bytes": med(body),
                "ratio_vs_email_wire": round(
                    med(e / w for e, w in zip(ewire, wires, strict=True)), 3
                ),
                "ratio_vs_email_body": round(
                    med(e / w for e, w in zip(body, wires, strict=True)), 3
                ),
                "total_packet_bytes": sum(wires),
                "total_blob_bytes": sum(r["blob_bytes"] or 0 for r in rows),
                "total_email_wire_bytes": sum(ewire),
            }
            koine_total = out["total_packet_bytes"] + out["total_blob_bytes"]
            out["ratio_total_vs_email_wire"] = round(sum(ewire) / koine_total, 3)
            last = rows[-1]
            env = Envelope.decode(last["wire"])
            pkt = open_envelope(self.identity, env) if last["direction"] == "in" else None
            out["last_packet_breakdown"] = size_report(env, pkt)
        return out


def _json(d: Any) -> str:
    import json

    return json.dumps(d, separators=(",", ":"))


def _unjson(s: str) -> Any:
    import json

    return json.loads(s)


# --- HTTP daemon ---------------------------------------------------------
def _mcp_mount(node: Node) -> tuple[Any, Any] | None:
    """Remote MCP at /mcp when the owner created a token (`koine mcp-token`)."""
    from .mcp_server import load_token

    token = load_token(node.home)
    if not token:
        return None
    try:
        from .mcp_server import owner_http_app

        return owner_http_app(node, token)
    except ImportError:
        log.warning("mcp.token exists but the mcp extra is not installed; /mcp disabled")
        return None


def create_app(node: Node, mcp: bool = True) -> FastAPI:
    mounted = _mcp_mount(node) if mcp else None

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> Any:
        if mounted is None:
            yield
            return
        async with mounted[1].session_manager.run():
            yield

    app = FastAPI(
        title="koine node", version=__version__, docs_url=None, redoc_url=None, lifespan=lifespan
    )

    @app.post("/koine/v1/inbox")
    async def inbox(request: Request, bg: BackgroundTasks) -> JSONResponse:
        if int(request.headers.get("content-length") or 0) > MAX_WIRE:
            return JSONResponse({"error": "envelope too large"}, status_code=413)
        buf = bytearray()
        async for chunk in request.stream():
            buf += chunk
            if len(buf) > MAX_WIRE:
                return JSONResponse({"error": "envelope too large"}, status_code=413)
        wire = bytes(buf)
        try:
            res = await run_in_threadpool(node.receive, wire)
        except Rejected as e:
            log.info("rejected packet: %s", e.reason)
            return JSONResponse({"error": e.reason}, status_code=e.status)
        bg.add_task(node.dispatch, res["id"])
        return JSONResponse(res, status_code=202)

    @app.post(blobs.BLOB_PATH)
    async def blob_in(request: Request) -> JSONResponse:
        if int(request.headers.get("content-length") or 0) > blobs.MAX_BLOB_WIRE:
            return JSONResponse({"error": "blob too large"}, status_code=413)
        buf = bytearray()
        async for chunk in request.stream():
            buf += chunk
            if len(buf) > blobs.MAX_BLOB_WIRE:
                return JSONResponse({"error": "blob too large"}, status_code=413)
        try:
            res = await run_in_threadpool(node.receive_blob, bytes(buf))
        except BlobError as e:
            log.info("rejected blob: %s", e.reason)
            return JSONResponse({"error": e.reason}, status_code=e.status)
        return JSONResponse(res, status_code=201)

    @app.post(A2A_PATH)
    async def a2a_rpc(request: Request, bg: BackgroundTasks) -> JSONResponse:
        if int(request.headers.get("content-length") or 0) > a2a.MAX_REQUEST:
            return JSONResponse({"error": "request too large"}, status_code=413)
        buf = bytearray()
        async for chunk in request.stream():
            buf += chunk
            if len(buf) > a2a.MAX_REQUEST:
                return JSONResponse({"error": "request too large"}, status_code=413)
        raw = bytes(buf)
        try:
            body = json.loads(raw)
        except ValueError:
            return JSONResponse(a2a.error_response(None, a2a.PARSE_ERROR, "invalid JSON"))
        rid = body.get("id") if isinstance(body, dict) else None
        try:
            rid, media, wire = a2a.parse_call(body, request.headers.get("A2A-Version"))
            if media == blobs.BLOB_MEDIA_TYPE:
                res = await run_in_threadpool(node.receive_blob, wire)
                return JSONResponse(a2a.receipt(rid, res, context=res["sha256"]))
            res = await run_in_threadpool(node.receive, wire)
        except a2a.A2AError as e:
            return JSONResponse(a2a.error_response(rid, e.code, e.message, e.data))
        except BlobError as e:
            data = {"koine_status": e.status, "reason": e.reason}
            return JSONResponse(a2a.error_response(rid, a2a.INVALID_PARAMS, e.reason, data))
        except Rejected as e:
            log.info("rejected A2A packet: %s", e.reason)
            data = {"koine_status": e.status, "reason": e.reason}
            return JSONResponse(a2a.error_response(rid, a2a.INVALID_PARAMS, e.reason, data))
        bg.add_task(node.dispatch, res["id"])
        return JSONResponse(a2a.receipt(rid, res))

    @app.get(a2a.CARD_PATH)
    async def agent_card() -> dict[str, Any]:
        return a2a.agent_card(node)

    @app.get("/.well-known/koine.json")
    async def well_known() -> dict[str, Any]:
        return node.well_known()

    @app.get("/koine/v1/health")
    async def health() -> dict[str, Any]:
        return {"ok": True, "did": node.did, "mcp": mounted is not None}

    if mounted is not None:
        app.mount("/", mounted[0])  # after every route above: it only serves /mcp
    return app
