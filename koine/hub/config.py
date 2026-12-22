"""Hub settings, all from the environment (12-factor).

KOINE_HUB_URL            public base URL, e.g. https://koine.example.com (required)
KOINE_HUB_DATA           data dir (default ~/.koine-hub): hub.sqlite, users/<id>/ nodes
KOINE_HUB_SECRET         signs sessions, seals mailbox tokens (default: generated, 0600 file)
GOOGLE_CLIENT_ID/SECRET  "Continue with Google" + Gmail send/read
MICROSOFT_CLIENT_ID/SECRET, MICROSOFT_TENANT (default common)
                         "Continue with Microsoft" + Outlook send/read
KOINE_HUB_LLM            compiler/renderer for every tenant (mock | anthropic | ollama)
KOINE_HUB_ALLOWED_DOMAINS  comma list: only these email domains may sign up (teams)
KOINE_HUB_MAIL_POLL_S    mailbox sync interval (default 120, 0 = off)
KOINE_HUB_OPERATOR       who runs this hub (name + contact), shown on /privacy
"""

from __future__ import annotations

import hashlib
import os
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse


@dataclass(frozen=True)
class IdPCreds:
    client_id: str
    client_secret: str
    tenant: str = "common"


@dataclass
class HubConfig:
    base_url: str
    data: Path
    secret: bytes
    google: IdPCreds | None = None
    microsoft: IdPCreds | None = None
    llm: str = "none"  # agents fill packets themselves: no API calls, no key
    allowed_domains: tuple[str, ...] = ()
    mail_poll_s: int = 120
    operator: str = "the operator of this site"
    max_cached_nodes: int = 256
    extra: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.base_url = self.base_url.rstrip("/")
        u = urlparse(self.base_url)
        local = u.hostname in ("localhost", "127.0.0.1", "::1")
        if u.scheme != "https" and not (u.scheme == "http" and local):
            raise ValueError("KOINE_HUB_URL must be https (http only for localhost)")
        if u.path or u.query or u.fragment:
            raise ValueError("KOINE_HUB_URL must be an origin: https://host[:port]")
        if len(self.secret) < 32:
            raise ValueError("hub secret must be at least 32 bytes")

    @property
    def secure_cookies(self) -> bool:
        return self.base_url.startswith("https://")

    @property
    def mcp_url(self) -> str:
        return self.base_url + "/mcp"

    def domain_allowed(self, email: str) -> bool:
        if not self.allowed_domains:
            return True
        return email.rsplit("@", 1)[-1].lower() in self.allowed_domains

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> HubConfig:
        env = os.environ if env is None else env
        base = env.get("KOINE_HUB_URL", "")
        if not base:
            raise ValueError("set KOINE_HUB_URL to the hub's public https URL")
        data = Path(env.get("KOINE_HUB_DATA", "~/.koine-hub")).expanduser()
        data.mkdir(parents=True, exist_ok=True)
        os.chmod(data, 0o700)

        def creds(prefix: str, **kw: str) -> IdPCreds | None:
            cid, sec = env.get(f"{prefix}_CLIENT_ID", ""), env.get(f"{prefix}_CLIENT_SECRET", "")
            return IdPCreds(cid, sec, **kw) if cid and sec else None

        domains = tuple(
            d.strip().lower() for d in env.get("KOINE_HUB_ALLOWED_DOMAINS", "").split(",")
            if d.strip()
        )  # fmt: skip
        return cls(
            base_url=base,
            data=data,
            secret=load_secret(data, env.get("KOINE_HUB_SECRET", "")),
            google=creds("GOOGLE"),
            microsoft=creds("MICROSOFT", tenant=env.get("MICROSOFT_TENANT", "common")),
            llm=env.get("KOINE_HUB_LLM", "none"),
            allowed_domains=domains,
            mail_poll_s=int(env.get("KOINE_HUB_MAIL_POLL_S", "120")),
            operator=env.get("KOINE_HUB_OPERATOR", "") or "the operator of this site",
        )


def load_secret(data: Path, given: str = "") -> bytes:
    """32-byte key: hashed from KOINE_HUB_SECRET, else generated once into data/hub.secret."""
    if given:
        if len(given) < 32:
            raise ValueError("KOINE_HUB_SECRET must be at least 32 characters")
        return hashlib.sha256(given.encode()).digest()
    path = data / "hub.secret"
    if not path.exists():
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_urlsafe(48) + "\n")
    return hashlib.sha256(path.read_text().strip().encode()).digest()
