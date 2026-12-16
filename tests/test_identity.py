import logging
import stat

import pytest

from koine.identity import Identity, PublicIdentity, b58decode, b58encode, pub_from_did


def test_did_roundtrip():
    i = Identity.generate()
    assert i.did.startswith("did:key:z6Mk")
    assert pub_from_did(i.did) == i.ed_pub
    assert pub_from_did("koine:" + i.did) == i.ed_pub
    assert PublicIdentity.from_did(i.did).ed_pub == i.ed_pub


def test_b58_leading_zeros():
    for data in [b"", b"\0", b"\0\0\x01", bytes(range(40))]:
        assert b58decode(b58encode(data)) == data


def test_x25519_derivation_agrees():
    a, b = Identity.generate(), Identity.generate()
    assert bytes(a.x25519_public()) == a.public.x25519_pub
    assert bytes(b.x25519_public()) == PublicIdentity(b.ed_pub).x25519_pub


def test_key_file_mode_0600(tmp_path):
    i = Identity.generate()
    p = tmp_path / "keys" / "node.key"
    i.save(p)
    assert stat.S_IMODE(p.stat().st_mode) == 0o600
    assert Identity.load(p).ed_pub == i.ed_pub
    with pytest.raises(FileExistsError):
        i.save(p)


def test_key_file_world_readable_refused(tmp_path):
    p = tmp_path / "node.key"
    Identity.generate().save(p)
    p.chmod(0o644)
    with pytest.raises(PermissionError):
        Identity.load(p)


def test_secret_never_in_repr_or_logs(caplog):
    i = Identity.generate()
    seed_hex = i._sk.encode().hex()
    caplog.set_level(logging.DEBUG)
    logging.getLogger("koine").info("identity %s %r", i, i)
    assert seed_hex not in repr(i) and seed_hex not in str(i)
    assert seed_hex not in caplog.text
