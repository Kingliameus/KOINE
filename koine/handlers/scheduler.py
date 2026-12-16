"""Scheduler handler: answers meeting packets from a local availability JSON.

availability.json
  {"tz": "America/Chicago",
   "working_hours": {"mon": ["09:00", "17:00"], ...},
   "weekly_busy": [{"day": "tue", "start": "14:00", "end": "16:00", "label": "Board"}],
   "busy": [{"start": "<iso>", "end": "<iso>", "label": "..."}],
   "default_duration_min": 30}
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from ..packet import Intent, SemanticPacket
from ..slots import DateTimeSlot, DurationSlot
from .base import Draft, Handler, HandlerResult

if TYPE_CHECKING:
    from ..interpreter import DecodedPacket
    from ..node import Node

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
MAX_AUTO_REPLIES_PER_THREAD = 3


def _hm(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))


@dataclass
class Availability:
    tz: str = "UTC"
    working_hours: dict[str, list[str]] = field(
        default_factory=lambda: {d: ["09:00", "17:00"] for d in DAYS[:5]}
    )
    weekly_busy: list[dict[str, str]] = field(default_factory=list)
    busy: list[dict[str, str]] = field(default_factory=list)
    default_duration_min: int = 30
    path: Path | None = None

    @classmethod
    def load(cls, path: Path, tz: str) -> Availability:
        if path.exists():
            data: dict[str, Any] = json.loads(path.read_text())
            data.setdefault("tz", tz)
            return cls(**data, path=path)
        return cls(tz=tz, path=path)

    def save(self) -> None:
        if self.path:
            data = {k: v for k, v in self.__dict__.items() if k != "path"}
            self.path.write_text(json.dumps(data, indent=2) + "\n")

    def _intervals(self, day: date) -> tuple[list[tuple[datetime, datetime]], tuple | None]:
        z = ZoneInfo(self.tz)
        key = DAYS[day.weekday()]
        wh = self.working_hours.get(key)
        work = (
            (datetime.combine(day, _hm(wh[0]), z), datetime.combine(day, _hm(wh[1]), z))
            if wh
            else None
        )
        busy = [
            (datetime.combine(day, _hm(b["start"]), z), datetime.combine(day, _hm(b["end"]), z))
            for b in self.weekly_busy
            if b["day"] == key
        ]
        busy += [
            (datetime.fromisoformat(b["start"]), datetime.fromisoformat(b["end"]))
            for b in self.busy
        ]
        return busy, work

    def is_free(self, start: datetime, dur: timedelta) -> bool:
        local = start.astimezone(ZoneInfo(self.tz))
        busy, work = self._intervals(local.date())
        end = start + dur
        if not work or start < work[0] or end > work[1]:
            return False
        return all(end <= b0 or start >= b1 for b0, b1 in busy)

    def next_free(self, after: datetime, dur: timedelta, horizon_days: int = 14) -> datetime | None:
        step = timedelta(minutes=30)
        t = after.astimezone(ZoneInfo(self.tz))
        minute = (t.minute // 30 + (1 if t.minute % 30 or t.second else 0)) * 30
        t = t.replace(minute=0, second=0, microsecond=0) + timedelta(minutes=minute)
        end = t + timedelta(days=horizon_days)
        while t < end:
            if self.is_free(t, dur):
                return t
            t += step
        return None

    def book(self, start: datetime, dur: timedelta, label: str) -> None:
        self.busy.append(
            {"start": start.isoformat(), "end": (start + dur).isoformat(), "label": label}
        )
        self.save()


def first_when(pkt: SemanticPacket) -> tuple[str, DateTimeSlot] | None:
    items = [(k, s) for k, s in pkt.slots.items() if isinstance(s, DateTimeSlot)]
    items.sort(key=lambda kv: (kv[0] != "when", kv[0]))
    return items[0] if items else None


class Scheduler(Handler):
    name = "scheduler"
    intents = frozenset({Intent.schedule, Intent.propose, Intent.accept, Intent.counter})
    descriptors = [
        "schedule|can we meet at {when} to discuss {topic}|when,topic",
        "schedule|set up a call or meeting, are you free or available at {when}|duration,when",
        "counter|that time does not work, could we do {when} instead|when,when2",
        "accept|{when} works for me, see you then, calendar invite|when",
        "propose|how about {when} for the meeting|when",
    ]

    def accepts(self, d: DecodedPacket, node: Node) -> bool:
        return first_when(d.pkt) is not None

    def handle(self, d: DecodedPacket, node: Node) -> HandlerResult:
        pkt = d.pkt
        av = node.availability()
        name, when = first_when(pkt)  # type: ignore[misc]
        dur_s = next((s.seconds for s in pkt.slots.values() if isinstance(s, DurationSlot)), None)
        dur = timedelta(seconds=dur_s) if dur_s else timedelta(minutes=av.default_duration_min)
        tz = when.tz or av.tz
        thread = pkt.thread.hex()

        if pkt.intent == Intent.accept:
            if when.is_date:
                return HandlerResult(f"accepted for {when.display()} (no time given)")
            av.book(when.as_datetime(), dur, f"Koine: {d.sender_name}")
            return HandlerResult(f"booked {when.display()} in calendar")

        if node.store.auto_replies_in_thread(thread) >= MAX_AUTO_REPLIES_PER_THREAD:
            return HandlerResult("negotiation limit reached; over to you")

        def reply(intent: Intent, slots: dict, gist: str, reason: str, risk: str) -> Draft:
            extra = {k: v for k, v in pkt.slots.items() if k in ("topic", "where")}
            if dur_s:
                extra["duration"] = DurationSlot(seconds=dur_s)
            return Draft(
                SemanticPacket(
                    thread=pkt.thread,
                    reply_to=bytes.fromhex(d.id),
                    intent=intent,
                    slots={**slots, **extra},
                    gist=gist + (" Re {topic}." if "topic" in extra else ""),
                ),
                reason,
                risk,  # type: ignore[arg-type]
            )

        if when.is_date:
            start = datetime.combine(date.fromisoformat(when.value), time(0), ZoneInfo(av.tz))
            nxt = av.next_free(start, dur)
            if not nxt:
                return HandlerResult("no free slot found in the next 14 days")
            slot = DateTimeSlot.from_datetime(nxt, tz)
            draft = reply(Intent.propose, {"when": slot}, "How about {when}?",
                          f"proposed first free slot {slot.display()}", "low")  # fmt: skip
            return HandlerResult(f"no time given; proposing {slot.display()}", [draft])

        start = when.as_datetime()
        if av.is_free(start, dur):
            draft = reply(Intent.accept, {"when": when}, "{when} works for me.",
                          f"calendar free at {when.display()}", "commitment")  # fmt: skip
            return HandlerResult(f"calendar free at {when.display()}; drafted accept", [draft])
        nxt = av.next_free(start, dur)
        if not nxt:
            return HandlerResult(f"busy at {when.display()} and no free slot in 14 days")
        alt = DateTimeSlot.from_datetime(nxt, tz)
        draft = reply(
            Intent.counter,
            {"when": alt, "when2": when},
            "{when2} doesn't work for me. Could we do {when} instead?",
            f"busy at {when.display()}; next free {alt.display()}",
            "low",
        )
        return HandlerResult(f"busy at {when.display()}; counter with {alt.display()}", [draft])
