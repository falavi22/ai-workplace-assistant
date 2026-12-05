"""SQLite access: connection setup, schema initialization, idempotent seeding."""

from __future__ import annotations

import datetime as dt
import json
import logging
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from .config import PACKAGE_DIR
from .logging_setup import kv

log = logging.getLogger(__name__)


def now_iso() -> str:
    return dt.datetime.now().replace(microsecond=0).isoformat()


def connect(db_path: Path | str) -> sqlite3.Connection:
    if str(db_path) != ":memory:":
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    if str(db_path) != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")  # safe with WAL; avoids an fsync per commit
    return conn


@contextmanager
def connection(db_path: Path | str) -> Iterator[sqlite3.Connection]:
    conn = connect(db_path)
    try:
        yield conn
    finally:
        conn.close()


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript("BEGIN;\n" + (PACKAGE_DIR / "schema.sql").read_text() + "\nCOMMIT;")


def is_seeded(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT COUNT(*) FROM people").fetchone()[0] > 0


def seed(conn: sqlite3.Connection, data_dir: Path, *, force: bool = False) -> bool:
    """Load synthetic data from JSON files. Skips if data exists unless force=True. Returns True if seeded."""
    if is_seeded(conn) and not force:
        return False
    load = lambda name: json.loads((data_dir / name).read_text())  # noqa: E731
    ts = now_iso()
    with conn:  # single transaction
        if force:
            for table in (
                "conversation_messages",
                "conversations",
                "audit_log",
                "pending_actions",
                "events",
                "tasks",
                "transcripts",
                "emails",
                "people",
            ):
                conn.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed table names
            conn.execute("DELETE FROM sqlite_sequence")
        conn.executemany(
            "INSERT INTO people (id, name, role, team, email) VALUES (:id, :name, :role, :team, :email)",
            load("people.json"),
        )
        conn.executemany(
            "INSERT INTO emails (id, sender, sender_name, recipients, subject, body, received_at) "
            "VALUES (:id, :sender, :sender_name, :recipients, :subject, :body, :received_at)",
            [{**e, "recipients": json.dumps(e["recipients"])} for e in load("emails.json")],
        )
        conn.executemany(
            "INSERT INTO transcripts (id, title, meeting_date, attendees, content) "
            "VALUES (:id, :title, :meeting_date, :attendees, :content)",
            [{**t, "attendees": json.dumps(t["attendees"])} for t in load("transcripts.json")],
        )
        conn.executemany(
            "INSERT INTO tasks (title, description, due_date, priority, status, owner, source, created_at, updated_at) "
            "VALUES (:title, :description, :due_date, :priority, :status, :owner, :source, :ts, :ts)",
            [{"description": "", "owner": None, "source": "manual", **t, "ts": ts} for t in load("tasks.json")],
        )
        conn.executemany(
            "INSERT INTO events (title, start_at, end_at, attendees, location, source, created_at, updated_at) "
            "VALUES (:title, :start_at, :end_at, :attendees, :location, 'seed', :ts, :ts)",
            [{"location": "", **e, "attendees": json.dumps(e["attendees"]), "ts": ts} for e in load("events.json")],
        )
    log.info("database seeded %s", kv(data_dir=data_dir.name))
    return True


def init_and_seed(db_path: Path | str, data_dir: Path, seed_data: bool = True) -> None:
    with connection(db_path) as conn:
        init_db(conn)
        if seed_data:
            seed(conn, data_dir)
