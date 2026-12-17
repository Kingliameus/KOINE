"""Groups: one compile, per-member sealed fan-out on a shared thread, reply-all."""

from __future__ import annotations

import os

import pytest

from koine.packet import GroupRef, SemanticPacket

from .helpers import make_team

PLAN = b"# Migration plan\n" + b"".join(
    b"- move service %d to the new queue\n" % i for i in range(400)
)


def test_fan_out_with_shared_context(tmp_path):
    (a, b, c), t = make_team(tmp_path)
    a.create_group("core", ["Bob", "Carol"])
    plan = a.put_blob(PLAN, "plan.md", "text/markdown")
    outs = a.send_group("@core", "Phase 2 starts Monday. Review the plan by Friday.", attach=[plan])
    assert [o.result.ok for o in outs] == [True, True]
    assert len(t.blobs_sent) == 2  # one sealed copy per member
    assert len({o.pkt.thread for o in outs}) == 1
    for n in (b, c):
        row, members = n.store.group("core")
        assert set(members) == {a.identity.ed_pub, b.identity.ed_pub, c.identity.ed_pub}
        assert n.blob(plan.hex)[1] == PLAN
        assert "(ready)" in n.store.inbox()[0]["body"]
    # Reply-all from Bob: same gid, reaches Alice and Carol, no blob re-push.
    thread = outs[0].pkt.thread
    replies = b.send_group("core", "Looks good, I'll take services 1-200.", thread=thread)
    assert len(replies) == 2 and all(r.result.ok for r in replies)
    assert all(r.pkt.thread == thread for r in replies)
    assert len(c.store.inbox()) == 2 and len(a.store.inbox()) == 1
    # Resending the plan to the group moves no new bytes.
    a.send_group("core", "Plan unchanged, see attached.", attach=[plan])
    assert len(t.blobs_sent) == 2


def test_group_wire_cost(tmp_path):
    (a, b, c), _ = make_team(tmp_path)
    a.create_group("core", ["Bob", "Carol"])
    solo = a.send_text("Bob", "Standup moved to 10am.")
    grp = a.send_group("core", "Standup moved to 10am.")
    # gid 16 + name + 3 x 32-byte keys + CBOR framing
    assert grp[0].wire_bytes - solo.wire_bytes < 16 + 6 + 3 * 34 + 8


def test_group_spoofing_ignored(tmp_path):
    (a, b, c), _ = make_team(tmp_path)
    # Alice claims a group that does not include herself → receivers ignore it.
    bogus = GroupRef(gid=os.urandom(16), name="x", members=[b.identity.ed_pub, c.identity.ed_pub])
    pkt = a.compile("hello")
    pkt.group = bogus
    a.send_packet(a.contact("Bob"), pkt, "sent")
    assert b.store.group("x") is None
    # A group that omits the receiver is ignored too.
    pkt.group = GroupRef(
        gid=os.urandom(16), name="y", members=[a.identity.ed_pub, c.identity.ed_pub]
    )
    a.send_packet(a.contact("Bob"), pkt, "sent")
    assert b.store.group("y") is None


def test_group_name_clash_and_validation(tmp_path):
    (a, b, c), _ = make_team(tmp_path)
    b.create_group("core", ["Carol"])
    a.create_group("core", ["Bob", "Carol"])
    a.send_group("core", "hi team")
    names = sorted(r["name"] for r in b.store.groups())
    assert names[0] == "core" and names[1].startswith("core-")
    with pytest.raises(ValueError):
        GroupRef(gid=os.urandom(16), name="d", members=[b"\x01" * 32, b"\x01" * 32])
    wire = SemanticPacket(thread=os.urandom(16), intent=0, group=a.group_ref("core")).encode()
    assert SemanticPacket.decode(wire).group == a.group_ref("core")


def test_dev_team_thread_vs_email(tmp_path):
    """10 messages to a 3-person team about one 27 KB plan: Koine total vs email total."""
    (a, b, c), _ = make_team(tmp_path)
    a.create_group("core", ["Bob", "Carol"])
    plan = a.put_blob(PLAN, "plan.md", "text/markdown")
    msgs = [
        "Phase 2 starts Monday. Plan attached.",
        "Bob owns services 1-200, Carol 201-400.",
        "Reminder: freeze the schema before Wednesday.",
        "Service 37 needs the retry fix first.",
        "Load test moved to Thursday 2pm CT.",
        "Carol, please pair with Bob on the queue adapter.",
        "Rollback steps are in section 4 of the plan.",
        "Staging is green; promoting at 5pm CT.",
        "Postmortem template is in the plan appendix.",
        "Phase 2 done. Thanks all.",
    ]
    thread = None
    for m in msgs:
        outs = a.send_group("core", m, thread=thread, attach=[plan])
        thread = outs[0].pkt.thread
    st = a.stats()
    assert st["total_blob_bytes"] < len(PLAN) // 5  # sealed + zstd, once per member
    assert st["ratio_total_vs_email_wire"] > 20
