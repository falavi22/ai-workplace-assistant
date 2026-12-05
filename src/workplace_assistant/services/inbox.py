"""Read access to people, emails and meeting transcripts."""

from __future__ import annotations

import json
import secrets
import sqlite3
from typing import Any

from ..db import now_iso
from ..errors import InvalidActionError, NotFoundError
from ..models import NewEmail


def _row(r: sqlite3.Row, json_fields: tuple[str, ...] = ()) -> dict[str, Any]:
    d = dict(r)
    for f in json_fields:
        d[f] = json.loads(d[f])
    return d


def list_people(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute("SELECT * FROM people ORDER BY name")]


def resolve_people(conn: sqlite3.Connection, refs: list[str]) -> tuple[list[str], list[str]]:
    """Map ids, emails, full or first names (case-insensitive) to person ids. Returns (ids, unresolved)."""
    people = list_people(conn)
    ids: list[str] = []
    unresolved: list[str] = []
    for ref in refs:
        key = ref.strip().lower()
        exact = [p for p in people if key in (p["id"], p["email"].lower(), p["name"].lower())]
        first = [p for p in people if p["name"].lower().split()[0] == key]
        match = exact or (first if len(first) == 1 else [])
        if match:
            if match[0]["id"] not in ids:
                ids.append(match[0]["id"])
        else:
            unresolved.append(ref)
    return ids, unresolved


def list_emails(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, sender, sender_name, subject, received_at, analyzed_at FROM emails ORDER BY received_at DESC"
    )
    return [dict(r) for r in rows]


def get_email(conn: sqlite3.Connection, email_id: str) -> dict[str, Any]:
    r = conn.execute("SELECT * FROM emails WHERE id = ?", (email_id,)).fetchone()
    if r is None:
        raise NotFoundError(f"email {email_id} not found")
    d = _row(r, ("recipients",))
    d["analysis"] = json.loads(d["analysis"]) if d["analysis"] else None
    return d


def add_email(conn: sqlite3.Connection, email: NewEmail, recipient: str) -> str:
    email_id = "e-" + secrets.token_hex(4)
    with conn:
        conn.execute(
            "INSERT INTO emails (id, sender, sender_name, recipients, subject, body, received_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (email_id, email.sender, email.sender_name, json.dumps([recipient]), email.subject, email.body, now_iso()),
        )
    return email_id


def list_transcripts(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, title, meeting_date, attendees, analyzed_at FROM transcripts ORDER BY meeting_date DESC"
    )
    return [_row(r, ("attendees",)) for r in rows]


def get_transcript(conn: sqlite3.Connection, transcript_id: str) -> dict[str, Any]:
    r = conn.execute("SELECT * FROM transcripts WHERE id = ?", (transcript_id,)).fetchone()
    if r is None:
        raise NotFoundError(f"transcript {transcript_id} not found")
    d = _row(r, ("attendees",))
    d["analysis"] = json.loads(d["analysis"]) if d["analysis"] else None
    return d


def save_analysis(conn: sqlite3.Connection, table: str, item_id: str, analysis: dict[str, Any]) -> None:
    if table not in ("emails", "transcripts"):
        raise InvalidActionError(f"unknown table {table}")
    conn.execute(
        f"UPDATE {table} SET analyzed_at = ?, analysis = ? WHERE id = ?",  # noqa: S608
        (now_iso(), json.dumps(analysis, default=str), item_id),
    )
