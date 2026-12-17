"""Koine node: runtime (`Node`) and FastAPI daemon (`create_app`).

POST /koine/v1/inbox          raw envelope bytes (application/koine+cbor)
GET  /.well-known/koine.json  {did, endpoints[], emb_ids[], ...}
"""

from __future__ import annotations

import json
import logging
import os
import statistics
import uuid
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

from fastapi import BackgroundTasks, FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from . import PROTOCOL_VERSION, __version__, a2a
from .a2a import A2A_PATH, AutoTransport
from .baseline import email_wire_bytes
from .compiler import CompileContext, compile_message
from .config import AVAILABILITY, DB, KEYFILE, NodeConfig
from .crypto import build_envelope, open_envelope
from .embed import default_emb_id, get_space
from .handlers import Availability, default_handlers
from .handlers.base import Draft
from .handlers.scheduler import first_when
from .identity import Identity, PublicIdentity
from .interpreter import DecodedPacket, RateLimiter, Rejected, interpret
from .llm.base import LLMProvider, get_provider
from .packet import (
    MAX_WIRE,
    Envelope,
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


@dataclass
class SendOutcome:
    packet_id: str
    status: str
    wire_bytes: int
    english_bytes: int
    email_wire_bytes: int
    result: SendResult
    pkt: SemanticPacket


class Node:
    def __init__(
        self,
        home: Path,
        transport: Transport | None = None,
        provider: LLMProvider | None = None,
    ) -> None:
        self.home = Path(home)
        self.config = NodeConfig.load(self.home)
        self.identity = Identity.load(self.home / KEYFILE)
        self.store = Store(self.home / DB)
        self.space = get_space(self.config.emb_id)
        self.provider = provider or get_provider(os.environ.get("KOINE_LLM") or self.config.llm)
        self.transport = transport or AutoTransport()
        self.rate = RateLimiter()
        self.handlers = {h.name: h for h in default_handlers()}
        self.router = Router(self.space, list(self.handlers.values()), self.config.route_threshold)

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
                auth: int = 0) -> SemanticPacket:  # fmt: skip
        ctx = CompileContext(default_tz=self.config.tz, thread=thread, reply_to=reply_to, auth=auth)
        return compile_message(text, self.provider, self.space, ctx)

    def send_text(self, to: str, text: str, thread: bytes | None = None) -> SendOutcome:
        c = self.contact(to)
        pkt = self.compile(text, thread=thread, auth=0)
        return self.send_packet(c, pkt, status="sent", english=(subject_for(pkt), text))

    def send_packet(self, c: Contact, pkt: SemanticPacket, status: str,
                    english: tuple[str, str] | None = None) -> SendOutcome:  # fmt: skip
        """`english` = (subject, body) of the equivalent email; template-rendered if None."""
        if pkt.emb is None:
            pkt.emb, pkt.emb_id = self.space.encode(pkt.embed_input()), self.space.emb_id
        env = build_envelope(self.identity, c.ed_pub, pkt, postage_bits=self.config.postage_bits)
        wire = env.encode()
        pid = packet_id(wire).hex()
        subject, body = english or split_email(template_render(pkt, self.config.name, c.name))
        english_bytes = len(body.encode())
        ewire = email_wire_bytes(subject, body, self.config.name, c.name)
        res = self.transport.send(c.endpoint, wire)
        final = status if res.ok else "failed"
        self.store.add_packet(
            id=pid, direction="out", peer=c.did, thread=pkt.thread.hex(),
            reply_to=pkt.reply_to.hex() if pkt.reply_to else None, ts=env.ts,
            intent=pkt.intent_name, status=final, wire=wire, wire_bytes=len(wire),
            english_bytes=english_bytes, email_wire_bytes=ewire, payload=_json(packet_to_json(pkt)),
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
        return SendOutcome(pid, final, len(wire), english_bytes, ewire, res, pkt)

    # --- inbound ---------------------------------------------------------
    def receive(self, wire: bytes) -> dict[str, Any]:
        """Verify, gate, decode, route and persist. Fast path: no LLM calls."""
        d = interpret(self, wire)
        dec = self.router.route(d, self)
        status = "quarantined" if d.gate == "quarantine" else "routed"
        self.store.add_packet(
            id=d.id, direction="in", peer=d.sender.did, thread=d.pkt.thread.hex(),
            reply_to=d.pkt.reply_to.hex() if d.pkt.reply_to else None, ts=d.env.ts,
            intent=d.pkt.intent_name, status=status, route=dec.handler, score=dec.score,
            fallback=int(dec.fallback), wire=wire, wire_bytes=len(wire),
            payload=_json(packet_to_json(d.pkt)), note=dec.reason,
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
                notes.append(self._apply_policy(contact, draft, pid))
        r = render_packet(pkt, self.provider, d.sender_name, self.config.name)
        self.store.add_inbox(
            pid, subject=r.subject, body=r.body, method=r.method, handled_by=handler.name,
            note="; ".join(n for n in notes if n),
            needs_approval=int(gate != "pass" or "risk gate" in (row["note"] or "")),
        )  # fmt: skip
        self.store.update_packet(pid, status="handled" if d.gate == "pass" else "quarantined-held",
                                 english_bytes=len(r.body.encode()),
                                 email_wire_bytes=email_wire_bytes(r.subject, r.body, d.sender_name,
                                                                   self.config.name))  # fmt: skip

    def _apply_policy(self, c: Contact, draft: Draft, in_reply_to: str) -> str:
        a = self.config.autonomy
        auto = c.trusted and (a == 2 or (a == 1 and draft.risk == "low"))
        if auto:
            draft.pkt.auth = 2
            out = self.send_packet(c, draft.pkt, status="auto-sent")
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
        out = self.send_packet(c, pkt, status="sent")
        self.store.update_draft(row["id"], status="sent" if out.result.ok else "failed",
                                sent_packet=out.packet_id)  # fmt: skip
        return out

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
                "total_email_wire_bytes": sum(ewire),
            }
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
def create_app(node: Node) -> FastAPI:
    app = FastAPI(title="koine node", version=__version__, docs_url=None, redoc_url=None)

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

    @app.post(A2A_PATH)
    async def a2a_rpc(request: Request, bg: BackgroundTasks) -> JSONResponse:
        if int(request.headers.get("content-length") or 0) > 2 * MAX_WIRE:
            return JSONResponse({"error": "request too large"}, status_code=413)
        raw = await request.body()
        if len(raw) > 2 * MAX_WIRE:
            return JSONResponse({"error": "request too large"}, status_code=413)
        try:
            body = json.loads(raw)
        except ValueError:
            return JSONResponse(a2a.error_response(None, a2a.PARSE_ERROR, "invalid JSON"))
        rid = body.get("id") if isinstance(body, dict) else None
        try:
            rid, wire = a2a.parse_call(body, request.headers.get("A2A-Version"))
            res = await run_in_threadpool(node.receive, wire)
        except a2a.A2AError as e:
            return JSONResponse(a2a.error_response(rid, e.code, e.message, e.data))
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
        return {"ok": True, "did": node.did}

    return app
