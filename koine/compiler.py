"""Compiler: English → semantic packet (spec §7).

LLM with a strict JSON schema → pydantic validation → embed → packet.
Sealing happens later in `crypto.build_envelope`.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .embed import EmbeddingSpace
from .llm.base import LLMProvider, LLMRequest
from .packet import GIST_MAX, Intent, SemanticPacket
from .slots import Slot

SYSTEM_PROMPT = """You compile a business email into a Koine semantic packet.
Return ONLY JSON matching the schema.
- intent: one of {intents}.
- slots: every hard fact (dates/times with IANA tz, durations in seconds, money as decimal
  string + ISO 4217 code, people/orgs, places, reference ids, quantities, short topic).
  Resolve relative dates against the reference time {ref} ({tz}).
- gist: <= 280 chars of residual nuance NOT captured by slots. Refer to slots as {{name}};
  never restate slot values. Drop greetings, sign-offs and pleasantries.
- urgency 0-3; reply_by ISO-8601 or null."""


class CompilerOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")
    intent: str
    slots: dict[str, Slot] = Field(default_factory=dict)
    gist: str = Field(default="", max_length=GIST_MAX)
    urgency: int = Field(default=0, ge=0, le=3)
    reply_by: str | None = None


class CompileError(Exception):
    pass


@dataclass
class CompileContext:
    default_tz: str = "UTC"
    ref_time: datetime | None = None
    thread: bytes | None = None
    reply_to: bytes | None = None
    auth: int = 1


def _intent_code(name: str) -> int:
    try:
        return Intent[name].value
    except KeyError:
        if name.isdigit() and int(name) >= 1000:
            return int(name)
        raise CompileError(f"unknown intent {name!r}") from None


def _clean_gist(gist: str, slots: dict[str, Any]) -> str:
    # unknown {refs} lose their braces; known ones stay
    return re.sub(r"\{(\w+)\}", lambda m: m.group(0) if m.group(1) in slots else m.group(1), gist)


def _reply_by_ms(s: str | None, tz: str) -> int | None:
    if not s:
        return None
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo(tz))
    return int(dt.timestamp() * 1000)


def compile_output(
    out: CompilerOutput, space: EmbeddingSpace | None, ctx: CompileContext
) -> SemanticPacket:
    pkt = SemanticPacket(
        thread=ctx.thread or os.urandom(16),
        reply_to=ctx.reply_to,
        intent=_intent_code(out.intent),
        slots=out.slots,
        gist=_clean_gist(out.gist, out.slots),
        urgency=out.urgency,
        reply_by=_reply_by_ms(out.reply_by, ctx.default_tz),
        auth=ctx.auth,
    )
    if space is not None:
        pkt.emb = space.encode(pkt.embed_input())
        pkt.emb_id = space.emb_id
    return pkt


def compile_message(
    text: str, provider: LLMProvider, space: EmbeddingSpace | None, ctx: CompileContext
) -> SemanticPacket:
    ref = ctx.ref_time or datetime.now(ZoneInfo(ctx.default_tz))
    req = LLMRequest(
        task="compile",
        system=SYSTEM_PROMPT.format(
            intents=", ".join(i.name for i in Intent), ref=ref.isoformat(), tz=ctx.default_tz
        ),
        prompt=text,
        json_schema=CompilerOutput.model_json_schema(),
        context={"text": text, "ref_time": ref, "default_tz": ctx.default_tz},
    )
    last: Exception | None = None
    for _ in range(2):  # one retry on invalid output
        raw = provider.complete(req)
        try:
            out = CompilerOutput.model_validate(json.loads(raw))
            return compile_output(out, space, ctx)
        except (ValidationError, ValueError, CompileError) as e:
            last = e
            req.prompt = f"{text}\n\nYour previous output was invalid: {e}. Return valid JSON."
    raise CompileError(f"compiler output invalid after retry: {last}")
