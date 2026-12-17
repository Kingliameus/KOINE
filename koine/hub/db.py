"""Hub state (SQLite): accounts, encrypted mailbox tokens, MCP OAuth clients/codes/tokens.

Bearer tokens and codes are stored as sha256 hashes; mailbox refresh/access tokens are
sealed with a key derived from the hub secret. Nothing here is ever logged.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from nacl.secret import SecretBox

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id TEXT PRIMARY KEY, idp TEXT NOT NULL, sub TEXT NOT NULL, email TEXT NOT NULL,
  name TEXT, mail INTEGER NOT NULL DEFAULT 0, created_ms INTEGER, login_ms INTEGER,
  UNIQUE(idp, sub)
);
CREATE TABLE IF NOT EXISTS mail_tokens (
  user_id TEXT PRIMARY KEY, refresh BLOB, access BLOB, expires_ms INTEGER
);
CREATE TABLE IF NOT EXISTS oauth_clients (
  client_id TEXT PRIMARY KEY, info TEXT NOT NULL, created_ms INTEGER
);
CREATE TABLE IF NOT EXISTS oauth_pending (
  id TEXT PRIMARY KEY, client_id TEXT NOT NULL, params TEXT NOT NULL, expires_ms INTEGER
);
CREATE TABLE IF NOT EXISTS oauth_codes (
  hash TEXT PRIMARY KEY, data TEXT NOT NULL, expires_ms INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS oauth_tokens (
  hash TEXT PRIMARY KEY, kind TEXT NOT NULL, client_id TEXT NOT NULL, user_id TEXT NOT NULL,
  scopes TEXT NOT NULL, resource TEXT, grant_id TEXT NOT NULL, expires_ms INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS oauth_tokens_grant ON oauth_tokens(grant_id);
CREATE INDEX IF NOT EXISTS oauth_tokens_user ON oauth_tokens(user_id);
"""


def now_ms() -> int:
    return int(time.time() * 1000)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class HubDB:
    def __init__(self, path: Path, secret: bytes) -> None:
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        os.chmod(path, 0o600)
        key = hashlib.blake2b(secret, digest_size=32, person=b"koine-hub-mail").digest()
        self._box = SecretBox(key)
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA busy_timeout=5000")
            self._db.executescript(SCHEMA)

    def _x(self, sql: str, args: tuple = ()) -> int:
        with self._lock:
            return self._db.execute(sql, args).rowcount

    def _one(self, sql: str, args: tuple = ()) -> sqlite3.Row | None:
        with self._lock:
            return self._db.execute(sql, args).fetchone()

    def _all(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    # --- accounts ------------------------------------------------------------------
    def user(self, uid: str) -> sqlite3.Row | None:
        return self._one("SELECT * FROM users WHERE id=?", (uid,))

    def user_by_login(self, idp: str, sub: str) -> sqlite3.Row | None:
        return self._one("SELECT * FROM users WHERE idp=? AND sub=?", (idp, sub))

    def upsert_user(
        self, idp: str, sub: str, email: str, name: str, mail: bool
    ) -> tuple[str, bool]:
        """(user id, created). The id is random: it appears in the public endpoint URL."""
        row = self.user_by_login(idp, sub)
        if row:
            self._x(
                "UPDATE users SET email=?, name=?, mail=?, login_ms=? WHERE id=?",
                (email, name, int(mail), now_ms(), row["id"]),
            )
            return row["id"], False
        uid = secrets.token_hex(8)
        self._x(
            "INSERT INTO users(id, idp, sub, email, name, mail, created_ms, login_ms)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (uid, idp, sub, email, name, int(mail), now_ms(), now_ms()),
        )
        return uid, True

    def users(self) -> list[sqlite3.Row]:
        return self._all("SELECT * FROM users ORDER BY created_ms")

    def mail_users(self) -> list[str]:
        return [r[0] for r in self._all("SELECT id FROM users WHERE mail=1")]

    def set_mail(self, uid: str, on: bool) -> None:
        self._x("UPDATE users SET mail=? WHERE id=?", (int(on), uid))

    def delete_user(self, uid: str) -> None:
        with self._lock:
            for t, col in (("oauth_tokens", "user_id"), ("mail_tokens", "user_id"),
                           ("users", "id")):  # fmt: skip
                self._db.execute(f"DELETE FROM {t} WHERE {col}=?", (uid,))

    # --- mailbox tokens (sealed) ---------------------------------------------------
    def _seal(self, s: str | None) -> bytes | None:
        return bytes(self._box.encrypt(s.encode())) if s else None

    def _open(self, b: bytes | None) -> str | None:
        return self._box.decrypt(b).decode() if b else None

    def put_mail_tokens(self, uid: str, refresh: str | None, access: str, expires_ms: int) -> None:
        """Keeps the stored refresh token when the IdP did not rotate it."""
        with self._lock:
            row = self._db.execute(
                "SELECT refresh FROM mail_tokens WHERE user_id=?", (uid,)
            ).fetchone()
            keep = row["refresh"] if row and not refresh else self._seal(refresh)
            self._db.execute(
                "INSERT OR REPLACE INTO mail_tokens(user_id, refresh, access, expires_ms)"
                " VALUES (?,?,?,?)",
                (uid, keep, self._seal(access), expires_ms),
            )

    def mail_tokens(self, uid: str) -> tuple[str | None, str | None, int]:
        row = self._one("SELECT * FROM mail_tokens WHERE user_id=?", (uid,))
        if row is None:
            return None, None, 0
        return self._open(row["refresh"]), self._open(row["access"]), int(row["expires_ms"] or 0)

    # --- MCP OAuth -----------------------------------------------------------------
    def put_client(self, client_id: str, info: str) -> None:
        self._x(
            "INSERT OR REPLACE INTO oauth_clients(client_id, info, created_ms) VALUES (?,?,?)",
            (client_id, info, now_ms()),
        )

    def client(self, client_id: str) -> str | None:
        row = self._one("SELECT info FROM oauth_clients WHERE client_id=?", (client_id,))
        return row[0] if row else None

    def put_pending(self, client_id: str, params: str, ttl_ms: int) -> str:
        rid = secrets.token_urlsafe(24)
        self._x("DELETE FROM oauth_pending WHERE expires_ms < ?", (now_ms(),))
        self._x(
            "INSERT INTO oauth_pending(id, client_id, params, expires_ms) VALUES (?,?,?,?)",
            (rid, client_id, params, now_ms() + ttl_ms),
        )
        return rid

    def pending(self, rid: str) -> sqlite3.Row | None:
        row = self._one("SELECT * FROM oauth_pending WHERE id=?", (rid,))
        return row if row and row["expires_ms"] >= now_ms() else None

    def take_pending(self, rid: str) -> sqlite3.Row | None:
        row = self.pending(rid)
        if row is None or not self._x("DELETE FROM oauth_pending WHERE id=?", (rid,)):
            return None
        return row

    def put_code(self, code: str, data: dict[str, Any], ttl_ms: int) -> None:
        self._x("DELETE FROM oauth_codes WHERE expires_ms < ?", (now_ms(),))
        self._x(
            "INSERT INTO oauth_codes(hash, data, expires_ms) VALUES (?,?,?)",
            (token_hash(code), json.dumps(data), now_ms() + ttl_ms),
        )

    def code(self, code: str) -> dict[str, Any] | None:
        row = self._one("SELECT * FROM oauth_codes WHERE hash=?", (token_hash(code),))
        return json.loads(row["data"]) if row and row["expires_ms"] >= now_ms() else None

    def take_code(self, code: str) -> bool:
        """Single use: true for exactly one caller."""
        return bool(self._x("DELETE FROM oauth_codes WHERE hash=?", (token_hash(code),)))

    def put_token(self, token: str, kind: str, client_id: str, uid: str, scopes: list[str],
                  resource: str | None, grant_id: str, expires_ms: int) -> None:  # fmt: skip
        self._x(
            "INSERT INTO oauth_tokens(hash, kind, client_id, user_id, scopes, resource,"
            " grant_id, expires_ms) VALUES (?,?,?,?,?,?,?,?)",
            (
                token_hash(token),
                kind,
                client_id,
                uid,
                " ".join(scopes),
                resource,
                grant_id,
                expires_ms,
            ),  # fmt: skip
        )

    def token(self, token: str, kind: str) -> sqlite3.Row | None:
        row = self._one(
            "SELECT * FROM oauth_tokens WHERE hash=? AND kind=?", (token_hash(token), kind)
        )
        return row if row and row["expires_ms"] >= now_ms() else None

    def take_token(self, token: str, kind: str) -> bool:
        return bool(
            self._x("DELETE FROM oauth_tokens WHERE hash=? AND kind=?", (token_hash(token), kind))
        )

    def user_clients(self, uid: str) -> list[tuple[str, str]]:
        """(client_id, client info JSON) for apps holding a live token for this user."""
        return [
            (r[0], r[1])
            for r in self._all(
                "SELECT DISTINCT t.client_id, c.info FROM oauth_tokens t"
                " JOIN oauth_clients c ON c.client_id = t.client_id"
                " WHERE t.user_id=? AND t.expires_ms >= ?",
                (uid, now_ms()),
            )
        ]

    def revoke_client(self, uid: str, client_id: str) -> None:
        self._x("DELETE FROM oauth_tokens WHERE user_id=? AND client_id=?", (uid, client_id))

    def revoke_grant(self, grant_id: str) -> None:
        self._x("DELETE FROM oauth_tokens WHERE grant_id=?", (grant_id,))

    def gc(self) -> None:
        t = now_ms()
        for table in ("oauth_tokens", "oauth_codes", "oauth_pending"):
            self._x(f"DELETE FROM {table} WHERE expires_ms < ?", (t,))
