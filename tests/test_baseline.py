"""The DKIM placeholder must match a real RSA-2048 DKIM signature's size."""

from email import policy

import dkim
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from koine.baseline import (
    DKIM_DOMAIN,
    DKIM_HEADERS,
    DKIM_SELECTOR,
    dkim_placeholder,
    email_message,
    email_wire_bytes,
)


def test_placeholder_matches_real_dkim_signature_size():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    )
    raw = email_message("Meeting request", "Can we meet Tue 22 Dec 2026, 15:00 CT?").as_bytes(
        policy=policy.SMTP
    )
    real = dkim.sign(
        raw, DKIM_SELECTOR.encode(), DKIM_DOMAIN.encode(), pem,
        canonicalize=(b"relaxed", b"relaxed"),
        include_headers=[h.encode() for h in DKIM_HEADERS.split(":")],
    )  # fmt: skip
    # conservative: never larger than a real signature, and within 64 B of it
    assert 0 <= len(real) - len(dkim_placeholder()) <= 64, (len(real), len(dkim_placeholder()))


def test_wire_email_includes_headers_mime_and_dkim():
    body = "Can we meet Tue 22 Dec 2026, 15:00 CT about the TAI data license?"
    n = email_wire_bytes("Meeting request", body)
    assert n > len(body) * 3
    assert email_wire_bytes("Meeting request", body, dkim=False) < n
