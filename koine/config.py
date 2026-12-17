"""Node home directory: config.json, node.key (0600), koine.sqlite, availability.json."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

CONFIG = "config.json"
KEYFILE = "node.key"
DB = "koine.sqlite"
AVAILABILITY = "availability.json"


def default_home() -> Path:
    return Path(os.environ.get("KOINE_HOME", "~/.koine")).expanduser()


def local_tz() -> str:
    tz = os.environ.get("TZ")
    if tz:
        try:
            ZoneInfo(tz)
            return tz
        except Exception:
            pass
    try:
        return Path("/etc/timezone").read_text().strip() or "UTC"
    except OSError:
        return "UTC"


@dataclass
class NodeConfig:
    name: str
    host: str = "127.0.0.1"
    port: int = 7420
    endpoint: str = ""
    tz: str = "UTC"
    autonomy: int = 1  # 0 hold all drafts · 1 auto-send low-risk to trusted · 2 autonomous
    emb_id: int = 900
    llm: str = "mock"
    postage_bits: int = 12  # minted on outbound packets
    min_postage_unknown: int = 12  # required from senders not in contacts
    ts_window_ms: int = 10 * 60 * 1000
    rate_per_min: float = 120  # per known contact
    rate_burst: int = 30
    rate_per_min_unknown: float = 10  # per unknown sender key
    rate_burst_unknown: int = 5
    route_threshold: float = 0.55
    mail_window_ms: int = 7 * 24 * 3600 * 1000  # email is store-and-forward
    mail_footer: bool = True
    mail_footer_link: str = ""  # signup link in the footer (the hub sets its own)
    mail_poll_s: int = 60  # `koine serve` syncs the mailbox this often (0 = off)
    mail_fallback: bool = True  # email a contact when direct delivery fails
    extra: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.endpoint:
            self.endpoint = f"http://{self.host}:{self.port}"
        ZoneInfo(self.tz)

    def save(self, home: Path) -> None:
        (home / CONFIG).write_text(json.dumps(asdict(self), indent=2) + "\n")

    @classmethod
    def load(cls, home: Path) -> NodeConfig:
        data = json.loads((home / CONFIG).read_text())
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in data.items() if k in known})
