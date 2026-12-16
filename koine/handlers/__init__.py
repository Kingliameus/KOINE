from .auto_ack import AutoAck
from .base import Draft, Handler, HandlerResult
from .human_inbox import HumanInbox
from .scheduler import Availability, Scheduler


def default_handlers() -> list[Handler]:
    return [HumanInbox(), Scheduler(), AutoAck()]


__all__ = [
    "Availability", "AutoAck", "Draft", "Handler", "HandlerResult", "HumanInbox", "Scheduler",
    "default_handlers",
]  # fmt: skip
