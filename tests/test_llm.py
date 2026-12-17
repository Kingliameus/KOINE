"""Real LLM providers, exercised against fake transports (no network, no key)."""

from __future__ import annotations

import json
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
import pytest

from koine.compiler import CompileContext, CompilerOutput, api_schema, compile_message
from koine.llm.anthropic import FALLBACK_BETA, AnthropicProvider
from koine.llm.base import LLMError, LLMRequest, get_provider
from koine.llm.ollama import OllamaProvider
from koine.packet import Intent
from koine.render import render_packet

REF = datetime(2026, 12, 16, 10, 0, tzinfo=ZoneInfo("America/Chicago"))

GOOD = {
    "intent": "propose",
    "slots": [
        {"name": "when", "slot": {"t": "datetime", "value": "2026-12-22T14:00",
                                  "tz": "America/Chicago"}},
        {"name": "amount", "slot": {"t": "money", "amount": "40000", "ccy": "USD"}},
        {"name": "contact", "slot": {"t": "entity", "name": "Dana Ruiz", "did": None,
                                     "role": "CFO"}},
        {"name": "topic", "slot": {"t": "text", "value": "Q1 budget"}},
    ],
    "gist": "Can we meet {when} to settle the {amount} line with {contact}?",
    "urgency": 1,
    "reply_by": None,
}  # fmt: skip


def _resp(text: str, stop: str = "end_turn") -> SimpleNamespace:
    return SimpleNamespace(stop_reason=stop, content=[SimpleNamespace(type="text", text=text)])


class FakeMessages:
    def __init__(self, replies: list[SimpleNamespace]) -> None:
        self.replies = replies
        self.calls: list[dict] = []

    def create(self, **kw):
        self.calls.append(kw)
        return self.replies.pop(0)


class FakeAnthropic:
    def __init__(self, replies: list[SimpleNamespace]) -> None:
        self.messages = FakeMessages(replies)
        self.beta = SimpleNamespace(messages=self.messages)


def test_api_schema_is_structured_output_safe():
    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                assert node["additionalProperties"] is False
                assert set(node["required"]) == set(node["properties"])
            for bad in ("minLength", "maxLength", "minimum", "maximum", "$ref"):
                assert bad not in node
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    s = api_schema()
    walk(s)
    assert s["properties"]["intent"]["enum"] == [i.name for i in Intent]


def test_slot_list_form_validates():
    out = CompilerOutput.model_validate(GOOD)
    assert set(out.slots) == {"when", "amount", "contact", "topic"}
    assert out.slots["contact"].display() == "Dana Ruiz (CFO)"
    with pytest.raises(ValueError):
        CompilerOutput.model_validate({**GOOD, "slots": GOOD["slots"] * 2})


def test_anthropic_compile_request_shape():
    fake = FakeAnthropic([_resp(json.dumps(GOOD))])
    p = AnthropicProvider(client=fake)
    pkt = compile_message("text", p, None, CompileContext("America/Chicago", REF))
    assert pkt.intent_name == "propose" and pkt.slots["amount"].display() == "$40,000"
    kw = fake.messages.calls[0]
    assert kw["model"] == "claude-opus-5-5"
    assert kw["output_config"]["format"] == {"type": "json_schema", "schema": api_schema()}
    assert kw["output_config"]["effort"] == "medium"
    assert kw["betas"] == [FALLBACK_BETA] and kw["fallbacks"] == "default"
    assert "thinking" not in kw and "temperature" not in kw
    assert kw["messages"] == [{"role": "user", "content": "text"}]


def test_anthropic_model_override_and_no_fallback(monkeypatch):
    monkeypatch.setenv("KOINE_LLM_MODEL", "claude-haiku-5-5")
    monkeypatch.setenv("KOINE_LLM_EFFORT", "low")
    fake = FakeAnthropic([_resp("Subject: x\n\nhi")])
    p = AnthropicProvider(client=fake)
    p.complete(LLMRequest(task="render", system="s", prompt="p"))
    kw = fake.messages.calls[0]
    assert kw["model"] == "claude-haiku-5-5" and "betas" not in kw and "fallbacks" not in kw
    assert kw["output_config"] == {"effort": "low"}


@pytest.mark.parametrize("stop", ["refusal", "max_tokens"])
def test_anthropic_bad_stop_raises(stop):
    p = AnthropicProvider(client=FakeAnthropic([_resp("{}", stop)]))
    with pytest.raises(LLMError):
        p.complete(LLMRequest(task="compile", system="s", prompt="p"))


def test_anthropic_sdk_error_wrapped():
    class Boom:
        def create(self, **kw):
            raise RuntimeError("connection reset")

    fake = SimpleNamespace(messages=Boom(), beta=SimpleNamespace(messages=Boom()))
    with pytest.raises(LLMError, match="RuntimeError"):
        AnthropicProvider(client=fake).complete(LLMRequest(task="render", system="", prompt=""))


def test_anthropic_compile_retries_invalid_json():
    fake = FakeAnthropic([_resp("not json"), _resp(json.dumps(GOOD))])
    pkt = compile_message("t", AnthropicProvider(client=fake), None, CompileContext("UTC", REF))
    assert pkt.intent_name == "propose"
    assert "invalid" in fake.messages.calls[1]["messages"][0]["content"]


def test_render_retry_sends_draft_then_template_on_error():
    pkt = compile_message(
        "t",
        AnthropicProvider(client=FakeAnthropic([_resp(json.dumps(GOOD))])),
        None,
        CompileContext("America/Chicago", REF),
    )
    good = "Subject: Q1 budget\n\n" + ", ".join(s.display() for s in pkt.slots.values())
    fake = FakeAnthropic([_resp("Subject: hi\n\nmissing everything"), _resp(good)])
    r = render_packet(pkt, AnthropicProvider(client=fake), "Alice", "Bob")
    assert r.method == "llm-retry"
    assert "missing everything" in fake.messages.calls[1]["messages"][0]["content"]
    assert not r.missing


def test_render_falls_back_to_template_on_provider_error():
    pkt = compile_message(
        "t",
        AnthropicProvider(client=FakeAnthropic([_resp(json.dumps(GOOD))])),
        None,
        CompileContext("America/Chicago", REF),
    )
    r = render_packet(pkt, AnthropicProvider(client=FakeAnthropic([_resp("", "refusal")])),
                      "Alice", "Bob")  # fmt: skip
    assert r.method == "template" and not r.missing


def test_ollama_request_and_parse():
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        assert request.url.path == "/api/chat"
        return httpx.Response(200, json={"message": {"role": "assistant",
                                                     "content": json.dumps(GOOD)}})  # fmt: skip

    p = OllamaProvider(model="qwen3:8b", host="http://ollama:11434",
                       client=httpx.Client(transport=httpx.MockTransport(handler)))  # fmt: skip
    pkt = compile_message("t", p, None, CompileContext("America/Chicago", REF))
    assert pkt.slots["when"].display() == "Tue 22 Dec 2026, 14:00 CT"
    body = seen[0]
    assert body["model"] == "qwen3:8b" and body["stream"] is False
    assert body["format"] == api_schema()
    assert body["messages"][0]["role"] == "system"


def test_ollama_http_error():
    p = OllamaProvider(client=httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(500, text="boom"))))  # fmt: skip
    with pytest.raises(LLMError):
        p.complete(LLMRequest(task="render", system="", prompt=""))


def test_get_provider_names():
    assert get_provider("anthropic").name == "anthropic"
    assert get_provider("ollama").name == "ollama"
    with pytest.raises(ValueError):
        get_provider("gpt")
