"""Enheder og invitationer til Pantry-appen.

En enhed er en browser, der er logget ind: et navn og en session. Cookien er en tilfældig værdi, og kun
dens SHA-256 gemmes. Navnet bliver `actor` i hændelsesloggen. En enhed kan tilbagekaldes alene.

En invitation er et link til én enhed. Den kan kun indløses én gang og udløber efter INVITE_TTL.
Alle funktioner kaldes under appens databaselås.
"""

import hashlib
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta

from pantry_mcp import clock
from pantry_mcp.services.tx import transaction

INVITE_TTL = timedelta(minutes=15)
NAME_MAX = 40
SEEN_EVERY = timedelta(minutes=10)  # last_seen_at skrives højst så ofte, ikke ved hver request


@dataclass(frozen=True)
class Device:
    id: int
    name: str
    created_at: str
    last_seen_at: str


@dataclass(frozen=True)
class Invite:
    code: str
    name: str
    expires_at: datetime


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def clean_name(text: str | None, fallback: str) -> str:
    """Et navn til listen og historikken: mellemrum samlet, højst NAME_MAX tegn, ellers `fallback`."""
    return " ".join((text or "").split())[:NAME_MAX] or fallback


def start_session(conn: sqlite3.Connection, name: str) -> str:
    """Opret en enhed og returnér værdien til dens cookie."""
    cookie = secrets.token_urlsafe(32)
    now = clock.iso(clock.now())
    conn.execute("INSERT INTO access_devices (name, session_hash, created_at, last_seen_at) VALUES (?, ?, ?, ?)",
                 (name, _digest(cookie), now, now))
    return cookie


def find(conn: sqlite3.Connection, cookie: str) -> Device | None:
    row = conn.execute("SELECT * FROM access_devices WHERE session_hash = ?", (_digest(cookie),)).fetchone()
    if row is None:
        return None
    now = clock.now()
    seen = row["last_seen_at"]
    if datetime.fromisoformat(seen) <= now - SEEN_EVERY:
        seen = clock.iso(now)
        conn.execute("UPDATE access_devices SET last_seen_at = ? WHERE id = ?", (seen, row["id"]))
    return Device(row["id"], row["name"], row["created_at"], seen)


def list_devices(conn: sqlite3.Connection) -> list[Device]:
    rows = conn.execute("SELECT * FROM access_devices ORDER BY last_seen_at DESC, id DESC").fetchall()
    return [Device(r["id"], r["name"], r["created_at"], r["last_seen_at"]) for r in rows]


def revoke(conn: sqlite3.Connection, device_id: int) -> bool:
    return conn.execute("DELETE FROM access_devices WHERE id = ?", (device_id,)).rowcount == 1


def invite(conn: sqlite3.Connection, name: str) -> Invite:
    now = clock.now()
    code = secrets.token_urlsafe(24)
    expires = now + INVITE_TTL
    with transaction(conn):
        conn.execute("DELETE FROM access_invites WHERE expires_at <= ?", (now.timestamp(),))
        conn.execute("INSERT INTO access_invites (code_hash, name, expires_at, created_at) VALUES (?, ?, ?, ?)",
                     (_digest(code), name, expires.timestamp(), clock.iso(now)))
    return Invite(code, name, expires)


def invited_name(conn: sqlite3.Connection, code: str) -> str | None:
    """Navnet på en gyldig invitation, uden at bruge den. None: ukendt, brugt eller udløbet."""
    row = conn.execute("SELECT name FROM access_invites WHERE code_hash = ? AND expires_at > ?",
                       (_digest(code), clock.now().timestamp())).fetchone()
    return row["name"] if row else None


def redeem(conn: sqlite3.Connection, code: str, name: str | None = None) -> str | None:
    """Brug invitationen og returnér cookien til den nye enhed. None: ukendt, brugt eller udløbet."""
    with transaction(conn):
        rows = conn.execute("DELETE FROM access_invites WHERE code_hash = ? AND expires_at > ? RETURNING name",
                            (_digest(code), clock.now().timestamp())).fetchall()
        if not rows:
            return None
        return start_session(conn, clean_name(name, rows[0]["name"]))
