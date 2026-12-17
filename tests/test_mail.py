"""Koine over email: signed discovery header, sealed attachments, mailboxes, node flows."""

import base64
import json
import os
import stat
from email import policy
from email.parser import BytesParser

import httpx
import pytest

from koine import mail
from koine.identity import Identity
from koine.mail import (
    GmailMailbox,
    GraphMailbox,
    MailError,
    SmtpImapMailbox,
    compose,
    header_value,
    parse,
    parse_header,
)
from koine.node import Node

from .helpers import make_mail_pair

MEETING = "Can we meet Tuesday 3pm CT about the TAI data license? Budget $40k."


# --- header ----------------------------------------------------------------------
def test_header_roundtrip_and_binding():
    me = Identity.generate()
    v = header_value(me, "Alice@A.example", "https://alice.example")
    peer = parse_header(v, "alice@a.example")
    assert peer == mail.MailPeer("alice@a.example", me.did, "https://alice.example")
    assert parse_header(v, "mallory@evil.example") is None  # must match From
    assert parse_header(v.replace("alice.example", "evil.example"), "alice@a.example") is None
    assert parse_header(v.replace("v=1", "v=2"), "alice@a.example") is None
    assert parse_header("garbage", "alice@a.example") is None
    assert parse_header(v + ";" + "x=" * 600, "alice@a.example") is None  # length cap
    # email-only node: no endpoint, still signed
    assert parse_header(header_value(me, "a@x.example"), "a@x.example").endpoint == ""


def test_header_rejects_unsafe_endpoints():
    me = Identity.generate()
    with pytest.raises(ValueError):
        header_value(me, "a@x.example", "javascript:alert(1)")
    forged = header_value(me, "a@x.example").replace("; sig=", "; endpoint=file:///etc; sig=")
    assert parse_header(forged, "a@x.example") is None


def test_compose_parse_roundtrip():
    me = Identity.generate()
    msg = compose(
        me, "Alice", "alice@a.example", "bob@b.example", "Hi", "Body text",
        endpoint="", wire=b"\x01" * 300, blob_wires=[("ab" * 32, b"\x02" * 900)],
        files=[("notes.txt", "text/plain", b"plain file")],
    )  # fmt: skip
    raw = msg.as_bytes(policy=policy.SMTP)
    inb = parse(raw)
    assert inb.from_addr == "alice@a.example" and inb.from_name == "Alice"
    assert inb.peer and inb.peer.did == me.did
    assert inb.packets == [b"\x01" * 300] and inb.blobs == [b"\x02" * 900]
    text = BytesParser(policy=policy.default).parsebytes(raw).get_body(("plain",)).get_content()
    assert "Body text" in text and "Sent with Koine" in text


def test_parse_caps_parts_and_sizes():
    me = Identity.generate()
    big = compose(me, "A", "a@x.example", "b@y.example", "s", "b", wire=b"\x01" * 70_000)
    assert parse(big.as_bytes()).packets == []  # larger than any envelope: ignored
    many = compose(me, "A", "a@x.example", "b@y.example", "s", "b",
                   blob_wires=[(f"{i:064x}", b"x") for i in range(40)])  # fmt: skip
    assert len(parse(many.as_bytes()).blobs) == mail.MAX_PARTS


# --- node flows over email ------------------------------------------------------
def test_first_contact_then_sealed_upgrade(tmp_path):
    a, b, net = make_mail_pair(tmp_path)
    out = a.send_text("bob@b.example", "Hi Bob, quick intro from Alice.")
    assert out.status == "emailed" and out.result.detail["first_contact"]
    first = parse(net.boxes["bob@b.example"][0])
    assert first.peer.did == a.did and first.packets == []  # no key for Bob yet: header only

    assert b.sync_mail()[0]["peer"]["contact"] is None  # learned, but not a contact
    assert b.store.mail_peer("alice@a.example")["did"] == a.did

    # Bob writes back: Alice's key is known, so the packet is sealed and attached
    back = b.send_text("alice@a.example", MEETING)
    assert back.status == "sent" and back.result.detail["via"] == "mail"
    sealed = parse(net.boxes["alice@a.example"][-1])
    assert len(sealed.packets) == 1 and sealed.peer.did == b.did

    got = a.sync_mail()
    assert got[0]["peer"]["added"] and got[0]["packets"][0]["status"] == "routed"
    bob = a.store.contact_by_email("bob@b.example")
    assert bob and bob.did == b.did and bob.trust == "known"
    assert a.store.inbox()[0]["subject"]  # rendered for Alice

    # from now on Alice's emails to Bob carry sealed packets too
    again = a.send_text("bob@b.example", "Thanks, Tuesday works.")
    assert again.status == "sent" and parse(net.boxes["bob@b.example"][-1]).packets
    assert b.sync_mail()[0]["packets"][0]["status"] == "routed"
    assert a.sync_mail() == []  # nothing new, nothing reprocessed


def test_scheduler_replies_by_email(tmp_path):
    a, b, net = make_mail_pair(tmp_path)
    # contacts already exchanged keys (e.g. an earlier thread); they know only emails
    a.add_contact(b.did, "mailto:bob@b.example", "Bob", trusted=True)
    b.add_contact(a.did, "mailto:alice@a.example", "Alice", trusted=True)
    out = a.send_text("Bob", MEETING)
    assert out.result.detail["via"] == "mail"
    res = b.sync_mail()[0]["packets"][0]
    assert res["route"] == "scheduler"
    note = b.store.inbox()[0]["note"]
    assert "auto-sent counter" in note
    counter = parse(net.boxes["alice@a.example"][-1])
    assert counter.packets and counter.peer.did == b.did
    reply = BytesParser(policy=policy.default).parsebytes(net.boxes["alice@a.example"][-1])
    assert reply["In-Reply-To"] == mail.message_id(res["id"], "alice@a.example")
    a.sync_mail()
    assert a.store.inbox()[0]["intent"] == "counter"


def test_blobs_ride_along_once(tmp_path):
    a, b, net = make_mail_pair(tmp_path)
    a.add_contact(b.did, "mailto:bob@b.example", "Bob")
    b.add_contact(a.did, "mailto:alice@a.example", "Alice")
    plan = a.put_blob(b"# Plan\n" + b"step\n" * 500, "plan.md", "text/markdown")
    first = a.send_text("Bob", "Phase 2 starts Monday 9am CT.", attach=[plan])
    assert first.blob_bytes > 0 and len(parse(net.boxes["bob@b.example"][-1]).blobs) == 1
    second = a.send_text("Bob", "Reminder: phase 2 Monday.", attach=[plan])
    assert second.blob_bytes == 0 and parse(net.boxes["bob@b.example"][-1]).blobs == []
    b.sync_mail()
    assert b.blob(plan.hex)[1] == plan.data


def test_replayed_email_is_rejected(tmp_path):
    a, b, net = make_mail_pair(tmp_path)
    a.add_contact(b.did, "mailto:bob@b.example", "Bob")
    b.add_contact(a.did, "mailto:alice@a.example", "Alice")
    a.send_text("Bob", "FYI the report is posted.")
    raw = net.boxes["bob@b.example"][-1]
    assert b.ingest_email(raw)["packets"][0]["status"] == "routed"
    assert b.ingest_email(raw)["skipped"]  # same Message-ID
    assert b.ingest_email(raw, key="other")["packets"][0]["status"] == 409  # nonce replay


def test_spoofed_address_keeps_first_key(tmp_path):
    a, b, net = make_mail_pair(tmp_path)
    a.send_text("bob@b.example", "hello")
    b.sync_mail()  # Bob learns alice@ -> Alice's key
    mallory = Identity.generate()
    fake = compose(mallory, "Alice", "alice@a.example", "bob@b.example", "hi", "it's me")
    res = b.ingest_email(fake.as_bytes())
    assert "conflict" in res["peer"]
    assert b.store.mail_peer("alice@a.example")["did"] == a.did


def test_mail_window_is_wider_than_direct(tmp_path, monkeypatch):
    from koine import crypto, interpreter
    from koine.packet import Intent, SemanticPacket

    a, b, _ = make_mail_pair(tmp_path)
    b.add_contact(a.did, "mailto:alice@a.example", "Alice")
    hours_ago = crypto.now_ms() - 3 * 3600 * 1000
    pkt = SemanticPacket(thread=os.urandom(16), intent=Intent.inform, gist="late mail")
    wire = crypto.build_envelope(a.identity, b.identity.ed_pub, pkt, ts=hours_ago).encode()
    with pytest.raises(interpreter.Rejected):
        b.receive(wire)  # direct: 10-minute window
    assert b.receive(wire, via="mail")["status"] == "routed"


def test_direct_failure_falls_back_to_email(tmp_path):
    a, b, net = make_mail_pair(tmp_path)
    c = a.add_contact(b.did, "https://bob.unreachable.example", "Bob")
    a.store.set_contact_email(c.did, "bob@b.example")
    out = a.send_text("Bob", "FYI the report is posted.")  # LocalTransport has no such node
    assert out.status == "sent" and out.result.detail["via"] == "mail"
    assert parse(net.boxes["bob@b.example"][-1]).packets


def test_no_mailbox_is_a_clear_error(tmp_path):
    Node.init(tmp_path / "n", "N", port=3, emb_id=900)
    n = Node(tmp_path / "n")
    with pytest.raises(MailError, match="koine mail setup"):
        n.send_text("someone@example.com", "hi")


# --- self-hosted config ----------------------------------------------------------
def test_mail_config_permissions(tmp_path, monkeypatch):
    cfg = {"address": "me@x.example", "smtp_host": "smtp.x", "imap_host": "imap.x"}
    path = mail.save_config(tmp_path, cfg | {"password": "app-pass"})
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    mb = mail.load_mailbox(tmp_path)
    assert mb.address == "me@x.example" and "app-pass" not in repr(mb)
    os.chmod(path, 0o644)
    with pytest.raises(MailError, match="0600"):
        mail.load_mailbox(tmp_path)
    os.chmod(path, 0o600)
    path.write_text(json.dumps(cfg))
    os.chmod(path, 0o600)
    with pytest.raises(MailError, match="password"):
        mail.load_mailbox(tmp_path)
    monkeypatch.setenv("KOINE_MAIL_PASSWORD", "from-env")
    assert mail.load_mailbox(tmp_path)._password == "from-env"


def test_bad_mail_config_does_not_break_the_node(tmp_path):
    Node.init(tmp_path / "n", "N", port=3, emb_id=900)
    p = mail.save_config(tmp_path / "n", {"address": "x@y.example"})  # incomplete
    os.chmod(p, 0o600)
    n = Node(tmp_path / "n")
    assert n.mailbox is None and n.well_known()["email"] is False


# --- mailbox backends --------------------------------------------------------------
class _FakeSMTP:
    def __init__(self, log):
        self.log = log

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.log.append("quit")

    def login(self, user, pw):
        self.log.append(("login", user, pw))

    def send_message(self, msg):
        self.log.append(("send", msg["To"]))


class _FakeIMAP:
    def __init__(self, log, raw):
        self.log, self.raw = log, raw

    def login(self, user, pw):
        self.log.append(("login", user))

    def select(self, box, readonly=False):
        self.log.append(("select", box, readonly))

    def uid(self, cmd, *args):
        self.log.append((cmd, *args))
        if cmd == "SEARCH":
            return "OK", [b"7 9"]
        return "OK", [(b"7 (BODY[] {10}", self.raw)]

    def logout(self):
        self.log.append("logout")


def test_smtp_imap_mailbox():
    log: list = []
    raw = compose(Identity.generate(), "A", "a@x.example", "me@x.example", "s", "b").as_bytes()
    mb = SmtpImapMailbox(
        "Me@X.example", "smtp.x", "imap.x", password="pw",
        smtp_factory=lambda h, p: _FakeSMTP(log), imap_factory=lambda h, p: _FakeIMAP(log, raw),
    )  # fmt: skip
    mb.send(compose(Identity.generate(), "Me", "me@x.example", "b@y.example", "s", "b"))
    assert ("login", "me@x.example", "pw") in log and ("send", "b@y.example") in log
    got = mb.fetch()
    assert [g[0] for g in got] == ["7", "9"] and got[0][1] == raw
    search = next(e for e in log if e[0] == "SEARCH")
    assert search[-3:] == ("HEADER", "Koine", '""')
    assert ("select", "INBOX", True) in log  # read-only: never marks mail as read
    assert all(e[2] == "(BODY.PEEK[])" for e in log if e[0] == "FETCH")


def _api_client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_gmail_mailbox():
    seen = []
    with_header = compose(Identity.generate(), "A", "a@x.example", "me@g.example", "s", "b")
    raw_b64 = base64.urlsafe_b64encode(with_header.as_bytes()).decode()

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append((req.method, req.url.path, dict(req.url.params)))
        assert req.headers["Authorization"] == "Bearer tok"
        if req.url.path.endswith("/messages/send"):
            body = json.loads(req.content)
            assert b"Koine:" in base64.urlsafe_b64decode(body["raw"] + "==")
            return httpx.Response(200, json={"id": "s1"})
        if req.url.path.endswith("/messages"):
            return httpx.Response(200, json={"messages": [{"id": "m1"}, {"id": "m2"}]})
        mid = req.url.path.rsplit("/", 1)[-1]
        if req.url.params["format"] == "metadata":
            hdrs = [{"name": "Koine", "value": "v=1"}] if mid == "m1" else []
            return httpx.Response(200, json={"payload": {"headers": hdrs}})
        return httpx.Response(200, json={"raw": raw_b64})

    mb = GmailMailbox("me@g.example", lambda: "tok", client=_api_client(handler))
    mb.send(compose(Identity.generate(), "Me", "me@g.example", "b@y.example", "s", "b"))
    got = mb.fetch()
    assert [g[0] for g in got] == ["m1"] and parse(got[0][1]).peer is not None
    assert not any(p.get("format") == "raw" and path.endswith("m2") for _, path, p in seen)


def test_graph_mailbox_and_errors():
    mime = compose(Identity.generate(), "A", "a@x.example", "me@o.example", "s", "b").as_bytes()

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/sendMail"):
            assert req.headers["Content-Type"] == "text/plain"
            assert b"Koine:" in base64.b64decode(req.content)
            return httpx.Response(202)
        if req.url.path.endswith("/messages"):
            return httpx.Response(200, json={"value": [
                {"id": "x1", "internetMessageHeaders": [{"name": "Koine", "value": "v=1"}]},
                {"id": "x2", "internetMessageHeaders": [{"name": "Subject", "value": "hi"}]},
            ]})  # fmt: skip
        if req.url.path.endswith("/x1/$value"):
            return httpx.Response(200, content=mime)
        return httpx.Response(500)

    mb = GraphMailbox("me@o.example", lambda: "tok", client=_api_client(handler))
    mb.send(compose(Identity.generate(), "Me", "me@o.example", "b@y.example", "s", "b"))
    assert [g[0] for g in mb.fetch()] == ["x1"]

    broken = GraphMailbox("me@o.example", lambda: "tok",
                          client=_api_client(lambda r: httpx.Response(401)))  # fmt: skip
    with pytest.raises(MailError, match="401"):
        broken.fetch()
