"""Renderer: packet → English (spec §7 / L5).

Every slot's canonical display string must appear verbatim in the output.
Checked after generation; one retry; then a deterministic template.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .llm.base import LLMProvider, LLMRequest
from .llm.mock import INTENT_SUBJECT, fill
from .packet import SemanticPacket

SYSTEM_PROMPT = """Write a short, natural business email from {sender} to {recipient}
expressing this Koine packet. Intent: {intent}. Gist (with {{slot}} references): {gist}
Slot values (copy each EXACTLY as written, character for character): {slots}
Start with a line 'Subject: ...'. No facts beyond the packet."""


@dataclass
class Rendered:
    subject: str
    body: str
    method: str  # llm | llm-retry | template
    missing: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return f"Subject: {self.subject}\n\n{self.body}"


def displays(pkt: SemanticPacket) -> dict[str, str]:
    return {name: s.display() for name, s in pkt.slots.items()}


def missing_values(pkt: SemanticPacket, text: str) -> list[str]:
    return [d for d in displays(pkt).values() if d not in text]


def _split(text: str) -> tuple[str, str]:
    lines = text.strip().splitlines()
    if lines and lines[0].lower().startswith("subject:"):
        return lines[0][8:].strip(), "\n".join(lines[1:]).strip() + "\n"
    return "", text.strip() + "\n"


def subject_for(pkt: SemanticPacket) -> str:
    subject = INTENT_SUBJECT.get(pkt.intent_name, pkt.intent_name)
    topic = pkt.slots.get("topic")
    return f"{subject}: {topic.display()}" if topic is not None else subject


def split_email(text: str) -> tuple[str, str]:
    return _split(text)


def template_render(pkt: SemanticPacket, sender: str, recipient: str) -> str:
    d = displays(pkt)
    subject = INTENT_SUBJECT.get(pkt.intent_name, pkt.intent_name)
    lines = [f"Subject: {subject}", "", f"Hi {recipient},", ""]
    if pkt.gist:
        lines += [fill(pkt.gist, d), ""]
    lines += [f"- {k}: {v}" for k, v in d.items()]
    lines += ["", f"— {sender} (via Koine)"]
    return "\n".join(lines) + "\n"


def render_packet(
    pkt: SemanticPacket, provider: LLMProvider, sender: str, recipient: str
) -> Rendered:
    d = displays(pkt)
    req = LLMRequest(
        task="render",
        system=SYSTEM_PROMPT.format(
            sender=sender, recipient=recipient, intent=pkt.intent_name, gist=pkt.gist, slots=d
        ),
        prompt="Write the email.",
        context={
            "packet": {"intent": pkt.intent_name, "gist": pkt.gist, "displays": d},
            "sender": sender,
            "recipient": recipient,
        },
    )
    for method in ("llm", "llm-retry"):
        try:
            text = provider.complete(req)
        except Exception:  # provider failure → template
            break
        miss = missing_values(pkt, text)
        if not miss:
            return Rendered(*_split(text), method=method)
        req.prompt = (
            f"Rewrite this draft so it contains each of these exact values verbatim: {miss}\n\n"
            f"{text}"
        )
    text = template_render(pkt, sender, recipient)
    return Rendered(*_split(text), method="template", missing=missing_values(pkt, text))
