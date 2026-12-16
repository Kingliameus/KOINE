"""MockProvider: deterministic, offline stand-in for the compiler/renderer LLM."""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

from .base import LLMProvider, LLMRequest
from .extract import INTENT_SUBJECT, extract

INTENT_FALLBACK_LINE = {
    "ack": "Received, thanks.", "accept": "Confirmed.", "decline": "I'll have to pass on this one.",
    "follow_up": "Following up on this.",
}  # fmt: skip


def fill(gist: str, displays: dict[str, str]) -> str:
    return re.sub(r"\{(\w+)\}", lambda m: displays.get(m.group(1), m.group(0)), gist)


def mock_render(packet: dict[str, Any], sender: str, recipient: str) -> str:
    displays: dict[str, str] = packet["displays"]
    gist: str = packet.get("gist") or ""
    intent: str = packet["intent"]
    body = fill(gist, displays) if gist else INTENT_FALLBACK_LINE.get(intent, "")
    loose = [n for n in displays if "{" + n + "}" not in gist]
    if loose:
        details = "; ".join(f"{n}: {displays[n]}" for n in loose)
        body = (body + "\n\n" if body else "") + f"Details: {details}."
    subject = INTENT_SUBJECT.get(intent, intent.replace("_", " ").title())
    if "topic" in displays:
        subject += f": {displays['topic']}"
    return f"Subject: {subject}\n\nHi {recipient},\n\n{body}\n\nBest,\n{sender}\n"


class MockProvider(LLMProvider):
    name = "mock"

    def complete(self, req: LLMRequest) -> str:
        ctx = req.context
        if req.task == "compile":
            ref = ctx.get("ref_time") or datetime.now().astimezone()
            if isinstance(ref, str):
                ref = datetime.fromisoformat(ref)
            return json.dumps(extract(ctx["text"], ref, ctx["default_tz"]).as_json())
        if req.task == "render":
            return mock_render(
                ctx["packet"], ctx.get("sender", "there"), ctx.get("recipient", "there")
            )
        raise ValueError(f"unknown task {req.task}")
