"""Typed slots: the exact facts of a packet. Facts never travel only as vectors.

Each slot type has
  * a pydantic model (JSON / LLM schema side),
  * a compact CBOR array form (wire side, `to_wire` / `slot_from_wire`),
  * a canonical `display()` string that the renderer must reproduce verbatim.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator, model_validator

# Short display names for common IANA zones (display only; wire carries IANA).
TZ_DISPLAY = {
    "America/Chicago": "CT",
    "America/New_York": "ET",
    "America/Los_Angeles": "PT",
    "America/Denver": "MT",
    "Europe/London": "UK time",
    "Europe/Berlin": "CET",
    "Asia/Singapore": "SGT",
    "Asia/Tokyo": "JST",
    "Australia/Sydney": "AET",
    "Asia/Kolkata": "IST",
    "UTC": "UTC",
}
CCY_SYMBOL = {"USD": "$", "EUR": "€", "GBP": "£"}


class _Slot(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    def display(self) -> str:  # pragma: no cover - abstract
        raise NotImplementedError

    def to_wire(self) -> list[Any]:  # pragma: no cover - abstract
        raise NotImplementedError

    def key(self) -> tuple:
        """Value identity used for fidelity checks (ignores slot name)."""
        return tuple(self.model_dump().items())


class DateTimeSlot(_Slot):
    """ISO-8601 local date-time with IANA tz, or a bare ISO date."""

    t: Literal["datetime"] = "datetime"
    value: str
    tz: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _canonical(cls, data: Any) -> Any:
        """Canonical form: bare date, or zone-local `YYYY-MM-DDTHH:MM:SS±HH:MM` + IANA tz."""
        if not isinstance(data, dict) or not isinstance(data.get("value"), str):
            return data
        v, tz = data["value"], data.get("tz")
        if tz is not None:
            ZoneInfo(tz)
        if len(v) == 10:
            date.fromisoformat(v)
            return data
        dt = datetime.fromisoformat(v)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=ZoneInfo(tz or "UTC"))
        tz = tz or "UTC"
        dt = dt.astimezone(ZoneInfo(tz)).replace(microsecond=0)
        return {**data, "value": dt.isoformat(), "tz": tz}

    @property
    def is_date(self) -> bool:
        return len(self.value) == 10

    def as_datetime(self) -> datetime:
        dt = datetime.fromisoformat(self.value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=ZoneInfo(self.tz or "UTC"))
        return dt

    @classmethod
    def from_datetime(cls, dt: datetime, tz: str) -> DateTimeSlot:
        return cls(value=dt.astimezone(ZoneInfo(tz)).isoformat(), tz=tz)

    def display(self) -> str:
        if self.is_date:
            d = date.fromisoformat(self.value)
            return d.strftime("%a %d %b %Y").replace(" 0", " ", 1)
        dt = self.as_datetime()
        if self.tz:
            dt = dt.astimezone(ZoneInfo(self.tz))
        tzs = TZ_DISPLAY.get(self.tz or "", self.tz or dt.strftime("UTC%z"))
        day = dt.strftime("%a %d %b %Y").replace(" 0", " ", 1)
        return f"{day}, {dt:%H:%M} {tzs}"

    def to_wire(self) -> list[Any]:
        if self.is_date:
            return [0, self.value]
        return [0, int(self.as_datetime().timestamp()), self.tz]


class DurationSlot(_Slot):
    t: Literal["duration"] = "duration"
    seconds: int = Field(ge=0)

    def display(self) -> str:
        s = self.seconds
        parts = []
        for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60), ("second", 1)):
            n, s = divmod(s, size)
            if n:
                parts.append(f"{n} {unit}{'s' if n != 1 else ''}")
        return " ".join(parts) or "0 minutes"

    def to_wire(self) -> list[Any]:
        return [1, self.seconds]


def _fmt_decimal(amount: str) -> str:
    d = Decimal(amount)
    sign = "-" if d < 0 else ""
    d = abs(d)
    if "." in amount:
        whole, frac = amount.lstrip("-").split(".", 1)
        return f"{sign}{int(whole):,}.{frac}"
    return f"{sign}{int(d):,}"


class MoneySlot(_Slot):
    t: Literal["money"] = "money"
    amount: str  # decimal string, never float
    ccy: str = Field(min_length=3, max_length=3)

    @field_validator("amount")
    @classmethod
    def _dec(cls, v: str) -> str:
        try:
            d = Decimal(v)
        except InvalidOperation as e:
            raise ValueError("amount must be a decimal string") from e
        if not d.is_finite():
            raise ValueError("amount must be finite")
        return v

    @field_validator("ccy")
    @classmethod
    def _ccy(cls, v: str) -> str:
        return v.upper()

    def display(self) -> str:
        sym = CCY_SYMBOL.get(self.ccy)
        num = _fmt_decimal(self.amount)
        return f"{sym}{num}" if sym else f"{self.ccy} {num}"

    def to_wire(self) -> list[Any]:
        return [2, self.amount, self.ccy]


class EntitySlot(_Slot):
    t: Literal["entity"] = "entity"
    name: str
    did: str | None = None
    role: str | None = None

    def display(self) -> str:
        return f"{self.name} ({self.role})" if self.role else self.name

    def to_wire(self) -> list[Any]:
        w: list[Any] = [3, self.name, self.role]
        if self.did:
            w.append(self.did)
        return w


class PlaceSlot(_Slot):
    t: Literal["place"] = "place"
    name: str

    def display(self) -> str:
        return self.name

    def to_wire(self) -> list[Any]:
        return [4, self.name]


class RefSlot(_Slot):
    t: Literal["ref"] = "ref"
    value: str

    def display(self) -> str:
        return self.value

    def to_wire(self) -> list[Any]:
        return [5, self.value]


class QtySlot(_Slot):
    t: Literal["qty"] = "qty"
    value: str  # decimal string
    unit: str

    @field_validator("value")
    @classmethod
    def _dec(cls, v: str) -> str:
        Decimal(v)
        return v

    def display(self) -> str:
        num = _fmt_decimal(self.value)
        return f"{num}%" if self.unit == "%" else f"{num} {self.unit}"

    def to_wire(self) -> list[Any]:
        return [6, self.value, self.unit]


class TextSlot(_Slot):
    t: Literal["text"] = "text"
    value: str = Field(max_length=140)

    def display(self) -> str:
        return self.value

    def to_wire(self) -> list[Any]:
        return [7, self.value]


Slot = Annotated[
    DateTimeSlot | DurationSlot | MoneySlot | EntitySlot | PlaceSlot | RefSlot | QtySlot | TextSlot,
    Field(discriminator="t"),
]
SlotAdapter: TypeAdapter[Any] = TypeAdapter(Slot)
SLOT_TYPES = ["datetime", "duration", "money", "entity", "place", "ref", "qty", "text"]


def slot_from_wire(w: list[Any]) -> _Slot:
    code = w[0]
    if code == 0:
        if isinstance(w[1], str):
            return DateTimeSlot(value=w[1])
        ts, tz = w[1], w[2]
        dt = datetime.fromtimestamp(ts, tz=UTC)
        return DateTimeSlot.from_datetime(dt, tz or "UTC")
    if code == 1:
        return DurationSlot(seconds=w[1])
    if code == 2:
        return MoneySlot(amount=w[1], ccy=w[2])
    if code == 3:
        return EntitySlot(name=w[1], role=w[2], did=w[3] if len(w) > 3 else None)
    if code == 4:
        return PlaceSlot(name=w[1])
    if code == 5:
        return RefSlot(value=w[1])
    if code == 6:
        return QtySlot(value=w[1], unit=w[2])
    if code == 7:
        return TextSlot(value=w[1])
    raise ValueError(f"unknown slot type code {code}")
