"""M1: English → packet → English keeps every slot value (kill gate #2)."""

import json
from collections import Counter
from pathlib import Path

import pytest

from koine.bench import load_corpus, value_key
from koine.compiler import CompileContext, CompileError, compile_message
from koine.crypto import build_envelope, open_envelope
from koine.embed import get_space
from koine.identity import Identity
from koine.llm.base import LLMProvider, LLMRequest
from koine.llm.mock import MockProvider
from koine.packet import Envelope
from koine.render import missing_values, render_packet

CORPUS = load_corpus(Path(__file__).parent / "corpus" / "corpus.toml")
IDS = [m["id"] for m in CORPUS.messages]
ALICE, BOB = Identity.generate(), Identity.generate()


def ctx() -> CompileContext:
    return CompileContext(default_tz=CORPUS.default_tz, ref_time=CORPUS.ref_time)


def test_corpus_size():
    assert len(CORPUS.messages) >= 30


@pytest.mark.parametrize("msg", CORPUS.messages, ids=IDS)
def test_slot_values_survive_roundtrip(msg):
    p = MockProvider()
    text = msg["text"].strip()
    pkt = compile_message(text, p, get_space(900), ctx())
    env = build_envelope(ALICE, BOB.ed_pub, pkt, postage_bits=0)
    wire = env.encode()
    assert len(wire) <= 1024, "typical packet must be <= 1 KB"
    got = open_envelope(BOB, Envelope.decode(wire))
    assert got == pkt

    have = Counter(value_key(s) for s in got.slots.values())
    for exp in msg["expect"]:
        assert have[value_key(exp)], f"expected fact not captured: {exp}"
    assert got.intent_name == msg["intent"]

    r = render_packet(got, p, "Will", "Bob")
    assert r.method == "llm"
    assert missing_values(got, r.text) == []
    for s in got.slots.values():
        assert s.display() in r.text

    again = compile_message(r.text, p, None, ctx())
    assert Counter(value_key(s) for s in again.slots.values()) == have


def test_gist_never_restates_slot_values():
    p = MockProvider()
    for msg in CORPUS.messages:
        pkt = compile_message(msg["text"].strip(), p, None, ctx())
        for s in pkt.slots.values():
            if s.t in ("money", "datetime", "ref"):
                assert s.display() not in pkt.gist


class LossyProvider(LLMProvider):
    """Drops every slot value: forces retry then the template fallback."""

    def __init__(self) -> None:
        self.calls = 0

    def complete(self, req: LLMRequest) -> str:
        self.calls += 1
        return "Subject: hi\n\nHi Bob, let's talk soon.\n"


def test_render_retry_then_template_fallback():
    pkt = compile_message(CORPUS.messages[0]["text"], MockProvider(), None, ctx())
    lossy = LossyProvider()
    r = render_packet(pkt, lossy, "Will", "Bob")
    assert lossy.calls == 2 and r.method == "template"
    assert missing_values(pkt, r.text) == []


class FlakyCompiler(LLMProvider):
    def __init__(self, bad: int) -> None:
        self.bad, self.calls = bad, 0
        self.mock = MockProvider()

    def complete(self, req: LLMRequest) -> str:
        self.calls += 1
        if self.calls <= self.bad:
            return json.dumps({"intent": "teleport", "slots": {}, "gist": ""})
        return self.mock.complete(req)


def test_compile_retries_once():
    p = FlakyCompiler(bad=1)
    pkt = compile_message("Hi, can we meet Tuesday 3pm CT?", p, None, ctx())
    assert p.calls == 2 and pkt.intent_name == "schedule"
    with pytest.raises(CompileError):
        compile_message("Hi, can we meet Tuesday 3pm CT?", FlakyCompiler(bad=2), None, ctx())


def test_unknown_gist_refs_are_unbraced():
    out = {"intent": "inform", "slots": {}, "gist": "see {nothing}"}

    class P(LLMProvider):
        def complete(self, req):
            return json.dumps(out)

    assert compile_message("x", P(), None, ctx()).gist == "see nothing"
