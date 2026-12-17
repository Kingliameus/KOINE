"""Koine over email: an Autocrypt-style discovery header plus sealed packet attachments.

Every email a node sends carries a signed `Koine:` header (sender address, DID, optional
endpoint). When the recipient's key is known, the email also carries the sealed envelope
(`koine.cbor`) and any context blobs the recipient doesn't have yet. People without Koine
just read a normal email; a Koine node reads the attachment and learns the sender's key
from the header, so the next message can be sealed (or go direct over HTTPS).

Mailboxes: SMTP + IMAP (app passwords), the Gmail API and Microsoft Graph (OAuth access
tokens supplied by the caller, e.g. the hosted hub). Credentials never reach the logs.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import imaplib
import json
import os
import smtplib
import ssl
import stat
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import formataddr, formatdate, make_msgid
from pathlib import Path
from typing import Any

import httpx
from nacl.exceptions import BadSignatureError

from .identity import Identity, PublicIdentity
from .packet import MAX_WIRE
from .transport.base import MEDIA_TYPE
from .transport.http import BLOB_MEDIA_TYPE

HEADER = "Koine"
SIG_CONTEXT = b"koine-mail-v1\n"
ATTACH_NAME = "koine.cbor"
BLOB_SUFFIX = ".koineblob"
MAIL_CONFIG = "mail.json"
FOOTER = (
    "Sent with Koine, so AI assistants can read this exactly: https://github.com/Kingliameus/KOINE"
)
JOIN_FOOTER = "Sent with Koine, so AI assistants read it exactly.\nGet it in one click: {link}"
MAX_HEADER = 1024
MAX_MESSAGE = 26 * 1024 * 1024
MAX_PARTS = 16
MAX_BLOB_WIRE = 16 * 1024 * 1024 + 4096  # mirrors blobs.MAX_BLOB_WIRE
FETCH_LIMIT = 50

PRESETS: dict[str, dict[str, Any]] = {
    # app password required (Google: 2-Step Verification -> App passwords)
    "gmail": {"smtp_host": "smtp.gmail.com", "smtp_port": 587, "imap_host": "imap.gmail.com"},
    "icloud": {"smtp_host": "smtp.mail.me.com", "smtp_port": 587, "imap_host": "imap.mail.me.com"},
    "fastmail": {
        "smtp_host": "smtp.fastmail.com",
        "smtp_port": 465,
        "imap_host": "imap.fastmail.com",
    },
}


class MailError(Exception):
    pass


def norm_addr(addr: str) -> str:
    return addr.strip().strip("<>").lower()


def is_email(ref: str) -> bool:
    ref = ref.strip()
    return "@" in ref and not ref.startswith(("did:", "koine:", "@")) and " " not in ref


def _b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def _unb64u(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


# --- discovery header ----------------------------------------------------------
@dataclass(frozen=True)
class MailPeer:
    addr: str
    did: str
    endpoint: str  # "" when the node is reachable by email only


def _sig_input(addr: str, did: str, endpoint: str) -> bytes:
    return SIG_CONTEXT + f"{addr}\n{did}\n{endpoint}".encode()


def _valid_endpoint(ep: str) -> bool:
    return ep == "" or ep.startswith(("https://", "http://", "a2a+https://", "a2a+http://"))


def header_value(identity: Identity, addr: str, endpoint: str = "") -> str:
    """`v=1; addr=…; did=…; [endpoint=…;] sig=…` signed by the node key over addr/did/endpoint."""
    addr = norm_addr(addr)
    if not _valid_endpoint(endpoint):
        raise ValueError("endpoint must be http(s) or a2a+http(s)")
    sig = identity.sign(_sig_input(addr, identity.did, endpoint))
    parts = ["v=1", f"addr={addr}", f"did={identity.did}"]
    if endpoint:
        parts.append(f"endpoint={endpoint}")
    parts.append(f"sig={_b64u(sig)}")
    return "; ".join(parts)


def parse_header(value: str, from_addr: str) -> MailPeer | None:
    """Verified peer, or None. The header must name the email's own From address."""
    value = " ".join(str(value).split())
    if len(value) > MAX_HEADER:
        return None
    kv: dict[str, str] = {}
    for part in value.split(";"):
        k, sep, v = part.strip().partition("=")
        if sep and k.strip().lower() not in kv:
            kv[k.strip().lower()] = v.strip()
    if kv.get("v") != "1" or not {"addr", "did", "sig"} <= kv.keys():
        return None
    addr, endpoint = norm_addr(kv["addr"]), kv.get("endpoint", "")
    if addr != norm_addr(from_addr) or not _valid_endpoint(endpoint):
        return None
    try:
        pub = PublicIdentity.from_did(kv["did"])
        pub.verify_key.verify(_sig_input(addr, pub.did, endpoint), _unb64u(kv["sig"]))
    except (ValueError, KeyError, BadSignatureError, binascii.Error, TypeError):
        return None
    return MailPeer(addr, pub.did, endpoint)


# --- compose / parse -------------------------------------------------------------
def message_id(packet_id: str, addr: str) -> str:
    return f"<koine.{packet_id[:40]}@{norm_addr(addr).rpartition('@')[2] or 'koine.invalid'}>"


def compose(
    identity: Identity,
    from_name: str,
    from_addr: str,
    to_addr: str,
    subject: str,
    body: str,
    *,
    endpoint: str = "",
    wire: bytes | None = None,
    blob_wires: list[tuple[str, bytes]] | None = None,
    files: list[tuple[str, str, bytes]] | None = None,
    msg_id: str | None = None,
    in_reply_to: str | None = None,
    footer: bool | str = True,
) -> EmailMessage:
    """A normal email for the human, with the signed header and sealed parts for the agent.
    `footer`: True for the default line, a string for a custom one, False for none."""
    m = EmailMessage()
    m["From"] = formataddr((from_name, from_addr))
    m["To"] = to_addr
    m["Subject"] = subject
    m["Date"] = formatdate(localtime=True)
    m["Message-ID"] = msg_id or make_msgid(domain=norm_addr(from_addr).rpartition("@")[2] or None)
    if in_reply_to:
        m["In-Reply-To"] = in_reply_to
        m["References"] = in_reply_to
    m[HEADER] = header_value(identity, from_addr, endpoint)
    line = footer if isinstance(footer, str) else FOOTER if footer else ""
    text = body.rstrip() + ("\n\n-- \n" + line if line else "") + "\n"
    m.set_content(text)
    if wire is not None:
        m.add_attachment(wire, maintype="application", subtype="koine+cbor", filename=ATTACH_NAME)
    for sha, bw in blob_wires or []:
        m.add_attachment(
            bw, maintype="application", subtype="koine-blob+cbor", filename=sha[:12] + BLOB_SUFFIX
        )
    for name, media, data in files or []:
        maintype, _, subtype = (media or "application/octet-stream").partition("/")
        m.add_attachment(data, maintype=maintype, subtype=subtype or "octet-stream", filename=name)
    return m


@dataclass
class Inbound:
    message_id: str
    from_addr: str
    from_name: str
    subject: str
    peer: MailPeer | None
    packets: list[bytes] = field(default_factory=list)
    blobs: list[bytes] = field(default_factory=list)


def parse(raw: bytes) -> Inbound:
    if len(raw) > MAX_MESSAGE:
        raise MailError("message too large")
    msg = BytesParser(policy=policy.default).parsebytes(raw)
    try:
        frm = msg["From"].addresses[0]
        from_addr, from_name = norm_addr(frm.addr_spec), frm.display_name or ""
    except (AttributeError, IndexError, TypeError):
        from_addr, from_name = "", ""
    peer = None
    for v in msg.get_all(HEADER) or []:
        peer = parse_header(str(v), from_addr)
        if peer:
            break
    inb = Inbound(
        message_id=str(msg.get("Message-ID", "")).strip(),
        from_addr=from_addr,
        from_name=from_name,
        subject=str(msg.get("Subject", "")),
        peer=peer,
    )
    for part in msg.walk():
        if part.is_multipart():
            continue
        ctype = part.get_content_type()
        if ctype not in (MEDIA_TYPE, BLOB_MEDIA_TYPE):
            continue
        if len(inb.packets) + len(inb.blobs) >= MAX_PARTS:
            break
        data = part.get_payload(decode=True) or b""
        if ctype == MEDIA_TYPE and 0 < len(data) <= MAX_WIRE:
            inb.packets.append(data)
        elif ctype == BLOB_MEDIA_TYPE and 0 < len(data) <= MAX_BLOB_WIRE:
            inb.blobs.append(data)
    return inb


# --- mailboxes -------------------------------------------------------------------
Seen = Callable[[str], bool]


class Mailbox(ABC):
    address: str
    provider: str = "base"

    @abstractmethod
    def send(self, msg: EmailMessage) -> None: ...

    @abstractmethod
    def fetch(self, seen: Seen | None = None) -> list[tuple[str, bytes]]:
        """Recent inbox messages that carry a Koine header: (provider id, raw RFC 5322).
        `seen(id)` true: already ingested, skip the download."""


def _since(days: int) -> datetime:
    return datetime.now(UTC) - timedelta(days=days)


class SmtpImapMailbox(Mailbox):
    provider = "smtp"

    def __init__(
        self,
        address: str,
        smtp_host: str,
        imap_host: str,
        password: str,
        username: str | None = None,
        smtp_port: int = 587,
        imap_port: int = 993,
        since_days: int = 7,
        smtp_factory: Callable[..., Any] | None = None,
        imap_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.address = norm_addr(address)
        self.smtp_host, self.smtp_port = smtp_host, smtp_port
        self.imap_host, self.imap_port = imap_host, imap_port
        self.username = username or self.address
        self._password = password
        self.since_days = since_days
        self._smtp_factory = smtp_factory
        self._imap_factory = imap_factory

    def __repr__(self) -> str:  # never show the password
        return f"SmtpImapMailbox({self.address!r}, {self.smtp_host!r}, {self.imap_host!r})"

    def send(self, msg: EmailMessage) -> None:
        ctx = ssl.create_default_context()
        try:
            if self._smtp_factory is not None:
                s = self._smtp_factory(self.smtp_host, self.smtp_port)
            elif self.smtp_port == 465:
                s = smtplib.SMTP_SSL(self.smtp_host, self.smtp_port, context=ctx, timeout=30)
            else:
                s = smtplib.SMTP(self.smtp_host, self.smtp_port, timeout=30)
            with s:
                if self.smtp_port != 465 and self._smtp_factory is None:
                    s.starttls(context=ctx)
                s.login(self.username, self._password)
                s.send_message(msg)
        except (smtplib.SMTPException, OSError) as e:
            raise MailError(f"smtp send failed: {type(e).__name__}") from None

    def fetch(self, seen: Seen | None = None) -> list[tuple[str, bytes]]:
        try:
            if self._imap_factory is not None:
                imap = self._imap_factory(self.imap_host, self.imap_port)
            else:
                imap = imaplib.IMAP4_SSL(
                    self.imap_host, self.imap_port, ssl_context=ssl.create_default_context()
                )
            try:
                imap.login(self.username, self._password)
                imap.select("INBOX", readonly=True)
                since = _since(self.since_days).strftime("%d-%b-%Y")
                typ, data = imap.uid("SEARCH", None, "SINCE", since, "HEADER", HEADER, '""')
                if typ != "OK":
                    raise MailError("imap search failed")
                uids = (data[0] or b"").split()[-FETCH_LIMIT:]
                out = []
                for uid in uids:
                    if seen and seen(uid.decode()):
                        continue
                    typ, d = imap.uid("FETCH", uid, "(BODY.PEEK[])")  # PEEK: leave unread
                    if typ == "OK" and d and isinstance(d[0], tuple):
                        out.append((uid.decode(), d[0][1]))
                return out
            finally:
                with contextlib.suppress(Exception):
                    imap.logout()
        except (imaplib.IMAP4.error, OSError) as e:
            raise MailError(f"imap fetch failed: {type(e).__name__}") from None


class _ApiMailbox(Mailbox):
    def __init__(
        self,
        address: str,
        token: Callable[[], str],
        client: httpx.Client | None = None,
        since_days: int = 7,
    ) -> None:
        self.address = norm_addr(address)
        self._token = token
        self._client = client or httpx.Client(timeout=30)
        self.since_days = since_days
        self._plain: dict[str, None] = {}  # ids known to carry no Koine header (bounded)

    def _remember_plain(self, mid: str) -> None:
        self._plain[mid] = None
        while len(self._plain) > 4 * FETCH_LIMIT:
            self._plain.pop(next(iter(self._plain)))

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.address!r})"

    def _req(self, method: str, url: str, **kw: Any) -> httpx.Response:
        headers = {"Authorization": f"Bearer {self._token()}", **kw.pop("headers", {})}
        try:
            r = self._client.request(method, url, headers=headers, **kw)
        except httpx.HTTPError as e:
            raise MailError(f"{self.provider} request failed: {type(e).__name__}") from None
        if r.status_code >= 400:
            raise MailError(f"{self.provider} {method} {r.status_code}")
        return r


class GmailMailbox(_ApiMailbox):
    """Gmail API: scopes gmail.send + gmail.readonly."""

    provider = "gmail"
    API = "https://gmail.googleapis.com/gmail/v1/users/me"

    def send(self, msg: EmailMessage) -> None:
        raw = _b64u(msg.as_bytes(policy=policy.SMTP))
        self._req("POST", f"{self.API}/messages/send", json={"raw": raw})

    def fetch(self, seen: Seen | None = None) -> list[tuple[str, bytes]]:
        r = self._req(
            "GET",
            f"{self.API}/messages",
            params={"q": f"in:inbox newer_than:{self.since_days}d", "maxResults": FETCH_LIMIT},
        )
        out = []
        for m in r.json().get("messages", []):
            mid = str(m.get("id", ""))
            if mid in self._plain or (seen and seen(mid)):
                continue
            meta = self._req(
                "GET",
                f"{self.API}/messages/{mid}",
                params={"format": "metadata", "metadataHeaders": HEADER},
            ).json()
            names = {h.get("name", "").lower() for h in meta.get("payload", {}).get("headers", [])}
            if HEADER.lower() not in names:
                self._remember_plain(mid)
                continue
            raw = self._req("GET", f"{self.API}/messages/{mid}", params={"format": "raw"}).json()
            out.append((mid, _unb64u(raw["raw"])))
        return out


class GraphMailbox(_ApiMailbox):
    """Microsoft Graph: scopes Mail.Send + Mail.Read."""

    provider = "outlook"
    API = "https://graph.microsoft.com/v1.0/me"

    def send(self, msg: EmailMessage) -> None:
        mime = base64.b64encode(msg.as_bytes(policy=policy.SMTP))
        self._req(
            "POST", f"{self.API}/sendMail", content=mime, headers={"Content-Type": "text/plain"}
        )

    def fetch(self, seen: Seen | None = None) -> list[tuple[str, bytes]]:
        since = _since(self.since_days).strftime("%Y-%m-%dT%H:%M:%SZ")
        r = self._req(
            "GET",
            f"{self.API}/mailFolders/inbox/messages",
            params={
                "$top": FETCH_LIMIT,
                "$select": "id,internetMessageHeaders",
                "$filter": f"receivedDateTime ge {since}",
            },
        )
        out = []
        for m in r.json().get("value", []):
            names = {h.get("name", "").lower() for h in m.get("internetMessageHeaders") or []}
            if HEADER.lower() not in names:
                continue
            mid = str(m["id"])
            if seen and seen(mid):
                continue
            out.append((mid, self._req("GET", f"{self.API}/messages/{mid}/$value").content))
        return out


# --- self-hosted config (mail.json, 0600) ------------------------------------------
def save_config(home: Path, cfg: dict[str, Any]) -> Path:
    path = Path(home) / MAIL_CONFIG
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(cfg, f, indent=2)
        f.write("\n")
    os.chmod(path, 0o600)
    return path


def load_mailbox(home: Path) -> Mailbox | None:
    """SMTP/IMAP mailbox from mail.json; the password may instead come from KOINE_MAIL_PASSWORD."""
    path = Path(home) / MAIL_CONFIG
    if not path.exists():
        return None
    if stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise MailError(f"{path} must be mode 0600 (it holds a mail password)")
    cfg = json.loads(path.read_text())
    password = os.environ.get("KOINE_MAIL_PASSWORD") or cfg.get("password", "")
    if not password:
        raise MailError("no mail password: set it in mail.json or KOINE_MAIL_PASSWORD")
    return SmtpImapMailbox(
        address=cfg["address"],
        smtp_host=cfg["smtp_host"],
        imap_host=cfg["imap_host"],
        password=password,
        username=cfg.get("username"),
        smtp_port=int(cfg.get("smtp_port", 587)),
        imap_port=int(cfg.get("imap_port", 993)),
    )
