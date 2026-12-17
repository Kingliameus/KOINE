"""One Koine node per hub user: own key (0600), store and endpoint {hub}/u/<id>.

Nodes load lazily into a bounded LRU. A tenant's mailbox is the Gmail or Graph API with
the user's sealed tokens, refreshed on demand.
"""

from __future__ import annotations

import logging
import re
import shutil
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any

from ..config import KEYFILE
from ..llm.base import LLMProvider
from ..mail import GmailMailbox, GraphMailbox, Mailbox, MailError
from ..node import Node, create_app
from ..transport.base import Transport
from .config import HubConfig
from .db import HubDB, now_ms
from .oidc import OIDC, OIDCError

log = logging.getLogger("koine.hub")
UID_RE = re.compile(r"^[0-9a-f]{16}$")


class Tenants:
    def __init__(self, cfg: HubConfig, db: HubDB, oidc: OIDC, provider: LLMProvider,
                 transport: Transport | None = None, http: Any = None) -> None:  # fmt: skip
        self.cfg, self.db, self.oidc = cfg, db, oidc
        self.provider, self.transport, self.http = provider, transport, http
        self.root = cfg.data / "users"
        self.root.mkdir(parents=True, exist_ok=True)
        self.root.chmod(0o700)
        self._cache: OrderedDict[str, tuple[Node, Any]] = OrderedDict()
        self._lock = threading.RLock()
        self._refresh_locks: dict[str, threading.Lock] = {}

    def home(self, uid: str) -> Path:
        if not UID_RE.match(uid):
            raise ValueError("bad user id")
        return self.root / uid

    def endpoint(self, uid: str) -> str:
        return f"{self.cfg.base_url}/u/{uid}"

    def provision(self, uid: str, name: str) -> None:
        home = self.home(uid)
        if (home / KEYFILE).exists():
            return
        Node.init(home, name=name, endpoint=self.endpoint(uid), llm=self.cfg.llm, tz="UTC")

    def _load(self, uid: str) -> tuple[Node, Any]:
        with self._lock:
            hit = self._cache.get(uid)
            if hit is not None:
                self._cache.move_to_end(uid)
                return hit
            if self.db.user(uid) is None or not (self.home(uid) / KEYFILE).exists():
                raise KeyError(uid)
            node = Node(self.home(uid), self.transport, self.provider, self.mailbox(uid))
            node.config.mail_footer_link = f"{self.cfg.base_url}/?from=mail"  # recipients join
            entry = (node, create_app(node, mcp=False))
            self._cache[uid] = entry
            while len(self._cache) > self.cfg.max_cached_nodes:
                self._cache.popitem(last=False)
            return entry

    def node(self, uid: str) -> Node:
        return self._load(uid)[0]

    def app(self, uid: str) -> Any:
        return self._load(uid)[1]

    def evict(self, uid: str) -> None:
        with self._lock:
            self._cache.pop(uid, None)

    def delete(self, uid: str) -> None:
        self.evict(uid)
        shutil.rmtree(self.home(uid), ignore_errors=True)

    # --- mailbox ---------------------------------------------------------------------
    def mailbox(self, uid: str) -> Mailbox | None:
        user = self.db.user(uid)
        if user is None or not user["mail"]:
            return None
        cls = {"google": GmailMailbox, "microsoft": GraphMailbox}.get(user["idp"])
        if cls is None or user["idp"] not in self.oidc.idps:
            return None
        return cls(user["email"], lambda: self.access_token(uid), client=self.http)

    def access_token(self, uid: str) -> str:
        refresh, access, exp = self.db.mail_tokens(uid)
        if access and exp > now_ms() + 60_000:
            return access
        with self._lock:
            lock = self._refresh_locks.setdefault(uid, threading.Lock())
        with lock:
            refresh, access, exp = self.db.mail_tokens(uid)  # another thread may have won
            if access and exp > now_ms() + 60_000:
                return access
            user = self.db.user(uid)
            if not refresh or user is None:
                raise MailError("mail access expired: sign in to the hub again")
            try:
                new, rotated, exp = self.oidc.refresh(self.oidc.idps[user["idp"]], refresh)
            except OIDCError as e:
                self.db.set_mail(uid, False)  # revoked or expired: stop polling
                self.evict(uid)
                raise MailError(f"mail access lost ({e}); sign in to the hub again") from None
            self.db.put_mail_tokens(uid, rotated, new, exp)
            return new

    def sync_all(self) -> int:
        """One pass over every mail-enabled user; returns packets ingested."""
        n = 0
        for uid in self.db.mail_users():
            t0 = time.monotonic()
            try:
                for r in self.node(uid).sync_mail():
                    n += len(r.get("packets", []))
            except Exception as e:  # noqa: BLE001 - one tenant must not stop the rest
                log.warning("mail sync failed for a tenant: %s", type(e).__name__)
            if time.monotonic() - t0 > 30:
                log.info("slow mail sync for a tenant: %.0fs", time.monotonic() - t0)
        return n
