"""Context blobs: sealed once per peer, referenced by sha256 from packets."""

from __future__ import annotations

import logging
import os
import stat

import cbor2
import httpx
import pytest

from koine import blobs
from koine.blobs import BlobError, make_blob
from koine.identity import Identity

from .helpers import make_pair
from .test_http import _wait, live  # noqa: F401

PLAN = "# Build plan\n" + "\n".join(f"- step {i}: wire module {i} to the bus" for i in range(800))
PLAN_BYTES = PLAN.encode()


def test_seal_open_round_trip_and_compression():
    a, b = Identity.generate(), Identity.generate()
    blob = make_blob(PLAN_BYTES, "../../etc/plan.md", "text/markdown")
    assert blob.name == "plan.md"
    wire = blobs.seal(a, b.ed_pub, blob)
    assert len(wire) < len(PLAN_BYTES) // 3  # zstd inside the seal
    sender, got = blobs.open_(b, wire)
    assert sender == a.ed_pub and got.data == PLAN_BYTES and got.sha256 == blob.sha256


def test_tamper_misaddress_and_size():
    a, b, c = Identity.generate(), Identity.generate(), Identity.generate()
    wire = blobs.seal(a, b.ed_pub, make_blob(b"secret context", "ctx.txt"))
    m = cbor2.loads(wire)
    m[4] = bytes([m[4][0] ^ 1]) + m[4][1:]
    with pytest.raises(BlobError) as e:
        blobs.open_(b, cbor2.dumps(m, canonical=True))
    assert e.value.status == 401
    with pytest.raises(BlobError) as e:
        blobs.open_(c, wire)
    assert e.value.status == 421
    with pytest.raises(BlobError) as e:
        make_blob(b"x" * (blobs.MAX_BLOB + 1), "big")
    assert e.value.status == 413
    with pytest.raises(BlobError):
        blobs.peek_sender(b"\xa0")


def test_hash_mismatch_rejected():
    a, b = Identity.generate(), Identity.generate()
    blob = make_blob(b"real", "x")
    forged = blobs.Blob(blob.sha256, "x", "text/plain", b"fake")
    with pytest.raises(BlobError, match="hash mismatch"):
        blobs.open_(b, blobs.seal(a, b.ed_pub, forged))


def test_share_dedupe_refs_and_inbox(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    a, b, t = make_pair(tmp_path)
    blob = a.put_blob(PLAN_BYTES, "plan.md", "text/markdown")
    assert a.share("Bob", blob) > 0
    assert a.share("Bob", blob) == 0  # Bob already has it: no bytes move
    assert len(t.blobs_sent) == 1
    # Bob never echoes it back to Alice.
    assert b.store.blob_sent(blob.hex, a.did)
    out = a.send_text("Bob", "Please review the build plan before Friday.", refs=[blob.ref()])
    assert out.result.ok
    without = a.compile("Please review the build plan before Friday.")
    assert out.wire_bytes - a.send_packet(a.contact("Bob"), without, "sent").wire_bytes < 60
    row = b.store.inbox()[0]
    assert "blob:plan.md" in row["body"] and "(ready)" in row["body"]
    got = b.blob(blob.hex[:10])
    assert got is not None and got[1] == PLAN_BYTES and got[0]["origin"] == a.did
    p = b.blobdir.path(blob.hex)
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(b.blobdir.root).st_mode) == 0o700
    assert "wire module 7" not in caplog.text


def test_blob_from_unknown_or_blocked_sender(tmp_path):
    a, b, _ = make_pair(tmp_path)
    stranger = Identity.generate()
    wire = blobs.seal(stranger, b.identity.ed_pub, make_blob(b"spam", "x"))
    with pytest.raises(BlobError) as e:
        b.receive_blob(wire)
    assert e.value.status == 403
    b.store.set_trust(a.did, "blocked")
    with pytest.raises(BlobError) as e:
        b.receive_blob(blobs.seal(a.identity, b.identity.ed_pub, make_blob(b"x", "x")))
    assert e.value.status == 403


def test_missing_blob_marked(tmp_path):
    a, b, _ = make_pair(tmp_path)
    blob = a.put_blob(b"never pushed", "notes.txt")
    a.send_text("Bob", "See my notes.", refs=[blob.ref()])
    assert "(missing)" in b.store.inbox()[0]["body"]


def test_blob_over_http_and_a2a(live):  # noqa: F811
    a, b = live
    blob = a.put_blob(PLAN_BYTES, "plan.md", "text/markdown")
    assert a.share("Bob", blob)
    assert b.blob(blob.hex) is not None
    r = httpx.post(b.config.endpoint + blobs.BLOB_PATH, content=b"\x00" * 10)
    assert r.status_code == 400
    # Same push over the A2A carrier.
    blob2 = a.put_blob(b"second context " * 100, "ctx2.txt")
    a.store.set_endpoint(b.did, "a2a+" + b.config.endpoint + "/a2a/v1")
    assert a.share("Bob", blob2)
    assert b.blob(blob2.hex)[1] == b"second context " * 100
    out = a.send_text("Bob", "Both contexts are up.", refs=[blob.ref(), blob2.ref()])
    assert out.result.ok
    assert _wait(lambda: any("ctx2.txt" in (r["body"] or "") for r in b.store.inbox()))
