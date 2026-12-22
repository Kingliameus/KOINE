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

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .embed import EmbeddingSpace
from .llm.base import LLMProvider, LLMRequest
from .packet import GIST_MAX, SLOT_NAMES, Intent, SemanticPacket
from .slots import Slot

SYSTEM_PROMPT = """You compile one business message into a Koine semantic packet.
Return ONLY JSON matching the schema. Reference time: {ref} (default zone {tz}).
- intent: the sender's main act, one of {intents}.
- slots: one entry per hard fact. Prefer these names (codebook, 1 byte on the wire):
  {names}. Use name2 for a second fact of the same kind (when2, amount2).
  t=datetime: value "YYYY-MM-DDTHH:MM" local to tz (IANA, e.g. America/Chicago),
    or "YYYY-MM-DD" with tz null for a date without a time. Resolve relative dates.
  t=duration: seconds. t=money: amount as a plain decimal string ("40000", "1250.50")
    and ISO 4217 ccy. t=qty: decimal value + unit ("%", "units"). t=entity: person or
    org name, role if stated. t=place: location. t=ref: ids, invoice/PO/ticket numbers,
    URLs, commit SHAs, file paths. t=text: short topic (<= 140 chars) under name "topic".
  Copy names, ids and numbers exactly as written.
- gist: <= 280 chars of residual nuance NOT captured by slots, in the sender's voice.
  Refer to slots as {{name}}; never restate slot values. Drop greetings, sign-offs,
  pleasantries.
- urgency: 0 none, 1 soon, 2 today, 3 now. reply_by: ISO-8601 deadline or null."""


class CompilerOutput(BaseModel):
    """Typed facts of one message. Also the MCP `packet` argument: an agent that fills it
    itself needs no compile call (the node then makes no LLM call at all)."""

    model_config = ConfigDict(extra="ignore")
    intent: str = Field(
        description="The sender's main act.",
        json_schema_extra={"enum": [i.name for i in Intent]},
    )
    slots: dict[str, Slot] = Field(
        default_factory=dict,
        description=(
            "One entry per hard fact (dates, times, money, people, places, ids, quantities). "
            "Prefer these names: " + ", ".join(SLOT_NAMES) + "; name2 for a second fact of "
            "the same kind. Copy names, ids and numbers exactly. datetime value is "
            "'YYYY-MM-DDTHH:MM' with an IANA tz, or 'YYYY-MM-DD' with tz null; money amount "
            "is a plain decimal string with an ISO 4217 ccy; topic is a short text slot."
        ),
    )
    gist: str = Field(
        default="",
        max_length=GIST_MAX,
        description=(
            "Remaining nuance in the sender's voice, referring to slots as {name} and never "
            "restating their values. No greetings or sign-offs."
        ),
    )
    urgency: int = Field(default=0, ge=0, le=3, description="0 none, 1 soon, 2 today, 3 now.")
    reply_by: str | None = Field(default=None, description="ISO-8601 reply deadline, or null.")

    @field_validator("slots", mode="before")
    @classmethod
    def _slot_list(cls, v: Any) -> Any:
        # Structured-output form: [{"name": ..., "slot": {...}}] → {name: slot}
        if isinstance(v, list):
            out: dict[str, Any] = {}
            for item in v:
                if not isinstance(item, dict) or "name" not in item or "slot" not in item:
                    raise ValueError("slot list items need 'name' and 'slot'")
                if item["name"] in out:
                    raise ValueError(f"duplicate slot name {item['name']!r}")
                out[item["name"]] = {k: x for k, x in item["slot"].items() if x is not None}
            return out
        return v


def _obj(props: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": props,
        "required": list(props),
        "additionalProperties": False,
    }


_STR = {"type": "string"}
_OPT_STR = {"anyOf": [{"type": "string"}, {"type": "null"}]}


def api_schema() -> dict[str, Any]:
    """CompilerOutput as a JSON schema that LLM structured-output modes accept.

    Constraints those modes reject (maps with typed values, maxLength, minimum) are
    replaced by a slot list and enforced by pydantic after the call.
    """
    slot_types = [
        _obj({"t": {"const": "datetime"}, "value": _STR, "tz": _OPT_STR}),
        _obj({"t": {"const": "duration"}, "seconds": {"type": "integer"}}),
        _obj({"t": {"const": "money"}, "amount": _STR, "ccy": _STR}),
        _obj({"t": {"const": "entity"}, "name": _STR, "did": _OPT_STR, "role": _OPT_STR}),
        _obj({"t": {"const": "place"}, "name": _STR}),
        _obj({"t": {"const": "ref"}, "value": _STR}),
        _obj({"t": {"const": "qty"}, "value": _STR, "unit": _STR}),
        _obj({"t": {"const": "text"}, "value": _STR}),
    ]
    slot_item = _obj({"name": _STR, "slot": {"anyOf": slot_types}})
    return _obj(
        {
            "intent": {"type": "string", "enum": [i.name for i in Intent]},
            "slots": {"type": "array", "items": slot_item},
            "gist": _STR,
            "urgency": {"type": "integer", "enum": [0, 1, 2, 3]},
            "reply_by": _OPT_STR,
        }
    )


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


def compile_fields(
    fields: CompilerOutput | dict[str, Any], space: EmbeddingSpace | None, ctx: CompileContext
) -> SemanticPacket:
    """A packet from facts the caller already extracted: no LLM involved."""
    try:
        out = CompilerOutput.model_validate(fields)
    except ValidationError as e:
        errs = "; ".join(
            f"{'.'.join(str(x) for x in er['loc'])}: {er['msg']}" for er in e.errors()[:5]
        )
        raise CompileError(f"invalid packet: {errs}") from None
    try:
        return compile_output(out, space, ctx)
    except ValueError as e:  # e.g. a malformed reply_by
        raise CompileError(f"invalid packet: {e}") from None


def compile_message(
    text: str, provider: LLMProvider, space: EmbeddingSpace | None, ctx: CompileContext
) -> SemanticPacket:
    ref = ctx.ref_time or datetime.now(ZoneInfo(ctx.default_tz))
    req = LLMRequest(
        task="compile",
        system=SYSTEM_PROMPT.format(
            intents=", ".join(i.name for i in Intent),
            names=", ".join(SLOT_NAMES),
            ref=ref.isoformat(),
            tz=ctx.default_tz,
        ),
        prompt=text,
        json_schema=api_schema(),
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
