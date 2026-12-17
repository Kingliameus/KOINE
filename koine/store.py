"""SQLite store: contacts, packets, threads, inbox, drafts, nonces.

Vectors are never persisted (they are plaintext-equivalent); decoded payloads are
stored without `emb`. The sealed wire bytes are kept for audit.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS contacts (
  did TEXT PRIMARY KEY, ed_pub BLOB UNIQUE NOT NULL, name TEXT, endpoint TEXT,
  trust TEXT NOT NULL DEFAULT 'known', added_ms INTEGER
);
CREATE TABLE IF NOT EXISTS packets (
  id TEXT PRIMARY KEY, direction TEXT NOT NULL, peer TEXT NOT NULL, thread TEXT, reply_to TEXT,
  ts INTEGER, intent TEXT, status TEXT, route TEXT, score REAL, fallback INTEGER DEFAULT 0,
  wire BLOB, wire_bytes INTEGER, english_bytes INTEGER, email_wire_bytes INTEGER, payload TEXT,
  note TEXT, created_ms INTEGER, blob_bytes INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS packets_thread ON packets(thread);
CREATE TABLE IF NOT EXISTS threads (
  thread TEXT PRIMARY KEY, subject TEXT, created_ms INTEGER, last_ms INTEGER
);
CREATE TABLE IF NOT EXISTS inbox (
  packet_id TEXT PRIMARY KEY, subject TEXT, body TEXT, method TEXT, handled_by TEXT,
  note TEXT, needs_approval INTEGER DEFAULT 0, created_ms INTEGER
);
CREATE TABLE IF NOT EXISTS drafts (
  id TEXT PRIMARY KEY, peer TEXT NOT NULL, in_reply_to TEXT, payload TEXT NOT NULL,
  reason TEXT, risk TEXT, status TEXT NOT NULL DEFAULT 'pending', sent_packet TEXT,
  created_ms INTEGER
);
CREATE TABLE IF NOT EXISTS nonces (nonce BLOB PRIMARY KEY, ts INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS blobs (
  sha TEXT PRIMARY KEY, name TEXT, media TEXT, size INTEGER, origin TEXT, created_ms INTEGER
);
CREATE TABLE IF NOT EXISTS groups (
  gid TEXT PRIMARY KEY, name TEXT UNIQUE NOT NULL, origin TEXT, created_ms INTEGER
);
CREATE TABLE IF NOT EXISTS group_members (
  gid TEXT NOT NULL, ed_pub BLOB NOT NULL, PRIMARY KEY (gid, ed_pub)
);
CREATE TABLE IF NOT EXISTS blob_peers (
  sha TEXT NOT NULL, peer TEXT NOT NULL, created_ms INTEGER, PRIMARY KEY (sha, peer)
);
CREATE TABLE IF NOT EXISTS mail_peers (
  addr TEXT PRIMARY KEY, did TEXT NOT NULL, endpoint TEXT, name TEXT, conflict TEXT,
  first_ms INTEGER, last_ms INTEGER
);
CREATE TABLE IF NOT EXISTS mail_seen (key TEXT PRIMARY KEY, created_ms INTEGER);
CREATE TABLE IF NOT EXISTS mail_out (
  addr TEXT NOT NULL, packet_id TEXT, subject TEXT, created_ms INTEGER
);
CREATE INDEX IF NOT EXISTS mail_out_addr ON mail_out(addr);
"""


def now_ms() -> int:
    return int(time.time() * 1000)


@dataclass
class Contact:
    did: str
    ed_pub: bytes
    name: str
    endpoint: str
    trust: str  # trusted | known | blocked
    email: str = ""

    @property
    def trusted(self) -> bool:
        return self.trust == "trusted"


class Store:
    def __init__(self, path: Path | str) -> None:
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA busy_timeout=5000")
            self._db.executescript(SCHEMA)
            self._migrate()

    def _migrate(self) -> None:
        """Additive column migrations for stores created by earlier builds."""
        cols = {r[1] for r in self._db.execute("PRAGMA table_info(packets)")}
        if "email_wire_bytes" not in cols:
            self._db.execute("ALTER TABLE packets ADD COLUMN email_wire_bytes INTEGER")
        if "blob_bytes" not in cols:
            self._db.execute("ALTER TABLE packets ADD COLUMN blob_bytes INTEGER DEFAULT 0")
        if "via" not in cols:
            self._db.execute("ALTER TABLE packets ADD COLUMN via TEXT")
        ccols = {r[1] for r in self._db.execute("PRAGMA table_info(contacts)")}
        if "email" not in ccols:
            self._db.execute("ALTER TABLE contacts ADD COLUMN email TEXT")

    def _x(self, sql: str, args: tuple = ()) -> None:
        with self._lock:
            self._db.execute(sql, args)

    def _one(self, sql: str, args: tuple = ()) -> sqlite3.Row | None:
        with self._lock:
            return self._db.execute(sql, args).fetchone()

    def _all(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    def close(self) -> None:
        self._db.close()

    # --- contacts --------------------------------------------------------
    # --- groups ----------------------------------------------------------
    def put_group(self, gid: str, name: str, members: list[bytes], origin: str) -> str:
        """Insert or refresh a group; returns the local name (suffixed on a name clash)."""
        with self._lock:
            row = self._db.execute("SELECT name FROM groups WHERE gid=?", (gid,)).fetchone()
            if row is None:
                clash = self._db.execute("SELECT 1 FROM groups WHERE name=?", (name,)).fetchone()
                if clash:
                    name = f"{name}-{gid[:6]}"
                self._db.execute(
                    "INSERT INTO groups(gid, name, origin, created_ms) VALUES (?,?,?,?)",
                    (gid, name, origin, now_ms()),
                )
            else:
                name = row["name"]
            self._db.execute("DELETE FROM group_members WHERE gid=?", (gid,))
            self._db.executemany(
                "INSERT INTO group_members(gid, ed_pub) VALUES (?,?)", [(gid, m) for m in members]
            )
            return name

    def group(self, ref: str) -> tuple[sqlite3.Row, list[bytes]] | None:
        ref = ref.removeprefix("@")
        row = self._one("SELECT * FROM groups WHERE name=? OR gid=?", (ref, ref))
        if row is None:
            return None
        rows = self._all("SELECT ed_pub FROM group_members WHERE gid=?", (row["gid"],))
        return row, [r["ed_pub"] for r in rows]

    def groups(self) -> list[sqlite3.Row]:
        return self._all("SELECT * FROM groups ORDER BY created_ms")

    # --- context blobs ---------------------------------------------------
    def add_blob(self, sha: str, name: str, media: str, size: int, origin: str) -> None:
        self._x(
            "INSERT OR IGNORE INTO blobs(sha, name, media, size, origin, created_ms)"
            " VALUES (?,?,?,?,?,?)",
            (sha, name, media, size, origin, now_ms()),
        )

    def blob(self, sha_prefix: str) -> sqlite3.Row | None:
        rows = self._all("SELECT * FROM blobs WHERE sha LIKE ? LIMIT 2", (sha_prefix + "%",))
        return rows[0] if len(rows) == 1 else None

    def blobs(self) -> list[sqlite3.Row]:
        return self._all("SELECT * FROM blobs ORDER BY created_ms DESC")

    def blob_sent(self, sha: str, peer: str) -> bool:
        return self._one("SELECT 1 FROM blob_peers WHERE sha=? AND peer=?", (sha, peer)) is not None

    def mark_blob_sent(self, sha: str, peer: str) -> None:
        self._x(
            "INSERT OR IGNORE INTO blob_peers(sha, peer, created_ms) VALUES (?,?,?)",
            (sha, peer, now_ms()),
        )

    def set_endpoint(self, did: str, endpoint: str) -> None:
        self._x("UPDATE contacts SET endpoint=? WHERE did=?", (endpoint, did))

    def add_contact(self, did: str, ed_pub: bytes, name: str, endpoint: str, trust: str) -> None:
        self._x(
            "INSERT INTO contacts(did, ed_pub, name, endpoint, trust, added_ms)"
            " VALUES (?,?,?,?,?,?)"
            " ON CONFLICT(did) DO UPDATE SET name=excluded.name, endpoint=excluded.endpoint,"
            " trust=excluded.trust",
            (did, ed_pub, name, endpoint, trust, now_ms()),
        )

    def set_trust(self, did: str, trust: str) -> None:
        self._x("UPDATE contacts SET trust=? WHERE did=?", (trust, did))

    def set_contact_email(self, did: str, email: str) -> None:
        self._x("UPDATE contacts SET email=? WHERE did=?", (email.lower(), did))

    def contact_by_email(self, addr: str) -> Contact | None:
        r = self._one(
            "SELECT * FROM contacts WHERE lower(email)=lower(?) ORDER BY added_ms LIMIT 1",
            (addr.strip(),),
        )
        return self._contact(r)

    @staticmethod
    def _contact(r: sqlite3.Row | None) -> Contact | None:
        if r is None:
            return None
        return Contact(
            r["did"], r["ed_pub"], r["name"], r["endpoint"], r["trust"], r["email"] or ""
        )

    def contact_by_pub(self, ed_pub: bytes) -> Contact | None:
        return self._contact(self._one("SELECT * FROM contacts WHERE ed_pub=?", (ed_pub,)))

    def contact_by_ref(self, ref: str) -> Contact | None:
        ref = ref.removeprefix("koine:")
        r = self._one(
            "SELECT * FROM contacts WHERE did=? OR lower(name)=lower(?) OR lower(email)=lower(?)"
            " ORDER BY (did=?) DESC, added_ms LIMIT 1",
            (ref, ref, ref, ref),
        )
        return self._contact(r)

    # --- email -----------------------------------------------------------
    def mail_peer(self, addr: str) -> sqlite3.Row | None:
        return self._one("SELECT * FROM mail_peers WHERE addr=?", (addr.lower(),))

    def mail_peers(self) -> list[sqlite3.Row]:
        return self._all("SELECT * FROM mail_peers ORDER BY last_ms DESC")

    def put_mail_peer(self, addr: str, did: str, endpoint: str, name: str) -> str | None:
        """Trust on first use: an address stays bound to its first DID. Returns a conflict
        note (and keeps the old binding) when a different DID claims the address."""
        addr, t = addr.lower(), now_ms()
        with self._lock:
            r = self._db.execute("SELECT did FROM mail_peers WHERE addr=?", (addr,)).fetchone()
            if r is None:
                self._db.execute(
                    "INSERT INTO mail_peers(addr, did, endpoint, name, first_ms, last_ms)"
                    " VALUES (?,?,?,?,?,?)",
                    (addr, did, endpoint, name, t, t),
                )
                return None
            if r["did"] != did:
                note = f"{addr} claimed by a different key {did[-8:]}; kept {r['did'][-8:]}"
                self._db.execute(
                    "UPDATE mail_peers SET conflict=?, last_ms=? WHERE addr=?", (note, t, addr)
                )
                return note
            self._db.execute(
                "UPDATE mail_peers SET endpoint=?, name=?, last_ms=? WHERE addr=?",
                (endpoint, name, t, addr),
            )
            return None

    def mail_seen(self, key: str) -> bool:
        return self._one("SELECT 1 FROM mail_seen WHERE key=?", (key,)) is not None

    def mark_mail_seen(self, key: str) -> None:
        self._x("INSERT OR IGNORE INTO mail_seen(key, created_ms) VALUES (?,?)", (key, now_ms()))

    def add_mail_out(self, addr: str, packet_id: str | None, subject: str) -> None:
        self._x(
            "INSERT INTO mail_out(addr, packet_id, subject, created_ms) VALUES (?,?,?,?)",
            (addr.lower(), packet_id, subject, now_ms()),
        )

    def emailed(self, addr: str) -> bool:
        return self._one("SELECT 1 FROM mail_out WHERE addr=? LIMIT 1", (addr.lower(),)) is not None

    def contacts(self) -> list[Contact]:
        rows = self._all("SELECT * FROM contacts ORDER BY added_ms")
        return [c for r in rows if (c := self._contact(r))]

    # --- replay cache ----------------------------------------------------
    def check_and_store_nonce(self, nonce: bytes, ts: int, keep_after_ms: int) -> bool:
        """True if fresh (and now recorded); False if already seen."""
        with self._lock:
            self._db.execute("DELETE FROM nonces WHERE ts < ?", (keep_after_ms,))
            try:
                self._db.execute("INSERT INTO nonces(nonce, ts) VALUES (?,?)", (nonce, ts))
            except sqlite3.IntegrityError:
                return False
            return True

    # --- packets / threads ----------------------------------------------
    def add_packet(self, **f: Any) -> None:
        f.setdefault("created_ms", now_ms())
        cols = ",".join(f)
        self._x(f"INSERT INTO packets({cols}) VALUES ({','.join('?' * len(f))})", tuple(f.values()))
        if f.get("thread"):
            self._x(
                "INSERT INTO threads(thread, created_ms, last_ms) VALUES (?,?,?)"
                " ON CONFLICT(thread) DO UPDATE SET last_ms=excluded.last_ms",
                (f["thread"], f["created_ms"], f["created_ms"]),
            )

    def update_packet(self, pid: str, **f: Any) -> None:
        sets = ",".join(f"{k}=?" for k in f)
        self._x(f"UPDATE packets SET {sets} WHERE id=?", (*f.values(), pid))

    def packet(self, pid: str) -> sqlite3.Row | None:
        return self._one("SELECT * FROM packets WHERE id=?", (pid,))

    def packets(self, direction: str | None = None) -> list[sqlite3.Row]:
        if direction:
            return self._all(
                "SELECT * FROM packets WHERE direction=? ORDER BY created_ms", (direction,)
            )
        return self._all("SELECT * FROM packets ORDER BY created_ms")

    def auto_replies_in_thread(self, thread: str) -> int:
        r = self._one(
            "SELECT count(*) FROM packets"
            " WHERE thread=? AND direction='out' AND status='auto-sent'",
            (thread,),
        )
        return int(r[0])

    def set_thread_subject(self, thread: str, subject: str) -> None:
        self._x("UPDATE threads SET subject=coalesce(subject, ?) WHERE thread=?", (subject, thread))

    # --- inbox -----------------------------------------------------------
    def add_inbox(self, packet_id: str, **f: Any) -> None:
        f.setdefault("created_ms", now_ms())
        f["packet_id"] = packet_id
        cols = ",".join(f)
        self._x(
            f"INSERT OR REPLACE INTO inbox({cols}) VALUES ({','.join('?' * len(f))})",
            tuple(f.values()),
        )

    def inbox(self, thread: str | None = None) -> list[sqlite3.Row]:
        q = (
            "SELECT i.*, p.peer, p.thread, p.intent, p.route, p.status, p.ts, p.fallback, p.score"
            " FROM inbox i JOIN packets p ON p.id = i.packet_id"
        )
        if thread:
            return self._all(q + " WHERE p.thread LIKE ? ORDER BY i.created_ms", (thread + "%",))
        return self._all(q + " ORDER BY i.created_ms")

    # --- drafts ----------------------------------------------------------
    def add_draft(self, did: str, peer: str, in_reply_to: str | None, payload: dict[str, Any],
                  reason: str, risk: str, status: str = "pending") -> None:  # fmt: skip
        self._x(
            "INSERT INTO drafts(id, peer, in_reply_to, payload, reason, risk, status, created_ms)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (did, peer, in_reply_to, json.dumps(payload), reason, risk, status, now_ms()),
        )

    def draft(self, did: str) -> sqlite3.Row | None:
        return self._one("SELECT * FROM drafts WHERE id=? OR id LIKE ?", (did, did + "%"))

    def drafts(self, status: str | None = "pending") -> list[sqlite3.Row]:
        if status:
            return self._all("SELECT * FROM drafts WHERE status=? ORDER BY created_ms", (status,))
        return self._all("SELECT * FROM drafts ORDER BY created_ms")

    def update_draft(self, did: str, **f: Any) -> None:
        sets = ",".join(f"{k}=?" for k in f)
        self._x(f"UPDATE drafts SET {sets} WHERE id=?", (*f.values(), did))
