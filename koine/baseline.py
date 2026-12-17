"""Gate-1 baseline: the equivalent email *as transmitted* (RFC 5322 over SMTP).

A Koine packet is a complete transmission unit (addressing, sender auth, encryption).
The comparable email unit is the message an MTA sends: headers, multipart/alternative
body (text + HTML) and a DKIM signature, with CRLF line endings. This model is
deliberately conservative: no Received / ARC / Authentication-Results hops, no
X-headers, minimal HTML, a short DKIM header list.

The DKIM-Signature is a same-length placeholder for an RSA-2048 / rsa-sha256 signature
(bh = 44 base64 chars, b = 344); `tests/test_baseline.py` checks it against a real
dkimpy signature.
"""

from __future__ import annotations

import html
from datetime import datetime
from email import policy
from email.message import EmailMessage
from email.utils import format_datetime

DKIM_DOMAIN = "example.com"
DKIM_SELECTOR = "selector1"
DKIM_HEADERS = "from:to:subject:date:message-id:mime-version"
_RSA2048_B64 = 344
_SHA256_B64 = 44


Attachment = tuple[str, str, bytes]  # (filename, media type, data)


def email_message(
    subject: str, body: str, sender: str = "sender", to: str = "recipient",
    when: datetime | None = None, attachments: list[Attachment] | None = None,
) -> EmailMessage:  # fmt: skip
    m = EmailMessage()
    m["From"] = f"{sender} <{sender.lower().replace(' ', '.')}@{DKIM_DOMAIN}>"
    m["To"] = f"{to} <{to.lower().replace(' ', '.')}@example.org>"
    m["Subject"] = subject
    m["Date"] = format_datetime(when or datetime(2026, 12, 16, 16, 0).astimezone())
    m["Message-ID"] = f"<{'0' * 32}@{DKIM_DOMAIN}>"
    m.set_content(body)
    paras = "".join(f"<p>{html.escape(p)}</p>" for p in body.split("\n\n"))
    m.add_alternative(f"<html><body>{paras}</body></html>", subtype="html")
    for name, media, data in attachments or []:
        maintype, _, subtype = (media or "application/octet-stream").partition("/")
        m.add_attachment(data, maintype=maintype, subtype=subtype or "octet-stream",
                         filename=name)  # fmt: skip
    return m


def dkim_placeholder(ts: int = 1_797_000_000) -> bytes:
    """DKIM-Signature header with RSA-2048 field lengths, folded like common signers."""
    tags = [
        "v=1;", "a=rsa-sha256;", "c=relaxed/relaxed;", f"d={DKIM_DOMAIN};",
        f"s={DKIM_SELECTOR};", f"t={ts};", f"h={DKIM_HEADERS};", f"bh={'A' * _SHA256_B64};",
    ]  # fmt: skip
    lines, cur = [], "DKIM-Signature:"
    for t in tags:
        if len(cur) + 1 + len(t) > 76:
            lines.append(cur)
            cur = "\t" + t
        else:
            cur += " " + t
    b = "b=" + "A" * _RSA2048_B64
    lines.append(cur)
    lines += ["\t" + b[i : i + 70] for i in range(0, len(b), 70)]
    return ("\r\n".join(lines) + "\r\n").encode()


def email_wire_bytes(
    subject: str,
    body: str,
    sender: str = "sender",
    to: str = "recipient",
    dkim: bool = True,
    attachments: list[Attachment] | None = None,
) -> int:
    """Bytes of the conservative authenticated email on the wire.

    Email re-attaches files on every message (base64 MIME parts); Koine pushes a
    context blob once per peer and then references it by hash.
    """
    msg = email_message(subject, body, sender, to, attachments=attachments)
    raw = msg.as_bytes(policy=policy.SMTP)
    return len(raw) + (len(dkim_placeholder()) if dkim else 0)
