"""Events repository and deterministic scheduling: conflict detection and free-slot search."""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from typing import Any

from ..db import now_iso
from ..errors import NotFoundError
from ..models import CreateEvent, Slot, UpdateEvent


def _event(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["attendees"] = json.loads(d["attendees"])
    return d


def list_events(
    conn: sqlite3.Connection, start: dt.date, end: dt.date, include_cancelled: bool = False
) -> list[dict[str, Any]]:
    """Events overlapping [start, end] (inclusive dates)."""
    sql = "SELECT * FROM events WHERE start_at < ? AND end_at > ?"
    if not include_cancelled:
        sql += " AND status = 'confirmed'"
    args = ((end + dt.timedelta(days=1)).isoformat(), start.isoformat())
    return [_event(r) for r in conn.execute(sql + " ORDER BY start_at, id", args)]


def get_event(conn: sqlite3.Connection, event_id: int) -> dict[str, Any]:
    r = conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
    if r is None:
        raise NotFoundError(f"event {event_id} not found")
    return _event(r)


def create_event(conn: sqlite3.Connection, e: CreateEvent) -> int:
    ts = now_iso()
    cur = conn.execute(
        "INSERT INTO events (title, start_at, end_at, attendees, location, source, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (e.title, e.start_at.isoformat(), e.end_at.isoformat(), json.dumps(e.attendees), e.location, e.source, ts, ts),
    )
    return int(cur.lastrowid)


def update_event(conn: sqlite3.Connection, u: UpdateEvent) -> None:
    title_sql, args = ("title = ?, ", [u.title]) if u.title else ("", [])
    conn.execute(
        f"UPDATE events SET {title_sql}start_at = ?, end_at = ?, updated_at = ? WHERE id = ?",  # noqa: S608
        (*args, u.start_at.isoformat(), u.end_at.isoformat(), now_iso(), u.event_id),
    )


def cancel_event(conn: sqlite3.Connection, event_id: int) -> None:
    conn.execute("UPDATE events SET status = 'cancelled', updated_at = ? WHERE id = ?", (now_iso(), event_id))


# ---------------- scheduling (pure logic) ----------------


def overlaps(a_start: dt.datetime, a_end: dt.datetime, b_start: dt.datetime, b_end: dt.datetime) -> bool:
    """Half-open intervals: back-to-back meetings do not conflict."""
    return a_start < b_end and b_start < a_end


def _times(e: dict[str, Any]) -> tuple[dt.datetime, dt.datetime]:
    return dt.datetime.fromisoformat(e["start_at"]), dt.datetime.fromisoformat(e["end_at"])


def find_conflicts(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Pairs of overlapping events that share at least one attendee."""
    out = []
    ordered = sorted(events, key=lambda e: e["start_at"])
    for i, a in enumerate(ordered):
        a_s, a_e = _times(a)
        for b in ordered[i + 1 :]:
            b_s, b_e = _times(b)
            if b_s >= a_e:
                break
            shared = sorted(set(a["attendees"]) & set(b["attendees"]))
            if shared and overlaps(a_s, a_e, b_s, b_e):
                out.append(
                    {
                        "event_a": {
                            "id": a["id"],
                            "title": a["title"],
                            "start_at": a["start_at"],
                            "end_at": a["end_at"],
                        },
                        "event_b": {
                            "id": b["id"],
                            "title": b["title"],
                            "start_at": b["start_at"],
                            "end_at": b["end_at"],
                        },
                        "shared_attendees": shared,
                        "overlap_minutes": int((min(a_e, b_e) - max(a_s, b_s)).total_seconds() // 60),
                    }
                )
    return out


def conflicts_for(
    conn: sqlite3.Connection,
    start_at: dt.datetime,
    end_at: dt.datetime,
    attendees: list[str],
    exclude_event_id: int | None = None,
) -> list[dict[str, Any]]:
    """Confirmed events that overlap the interval and share an attendee."""
    found = []
    for e in list_events(conn, start_at.date(), end_at.date()):
        if e["id"] == exclude_event_id:
            continue
        e_s, e_e = _times(e)
        shared = sorted(set(attendees) & set(e["attendees"]))
        if shared and overlaps(start_at, end_at, e_s, e_e):
            found.append(
                {
                    "id": e["id"],
                    "title": e["title"],
                    "start_at": e["start_at"],
                    "end_at": e["end_at"],
                    "shared_attendees": shared,
                }
            )
    return found


def suggest_slots(
    conn: sqlite3.Connection,
    *,
    duration: dt.timedelta,
    attendees: list[str],
    earliest: dt.date,
    days: int,
    workday_start: dt.time,
    workday_end: dt.time,
    limit: int = 5,
    step_minutes: int = 30,
    exclude_event_id: int | None = None,
) -> list[Slot]:
    """First `limit` free slots on weekdays within working hours where all attendees are free."""
    busy = [
        _times(e)
        for e in list_events(conn, earliest, earliest + dt.timedelta(days=days + 7))
        if e["id"] != exclude_event_id and set(e["attendees"]) & set(attendees)
    ]
    slots: list[Slot] = []
    day, checked = earliest, 0
    while checked < days and len(slots) < limit:
        if day.weekday() < 5:
            checked += 1
            t = dt.datetime.combine(day, workday_start)
            day_end = dt.datetime.combine(day, workday_end)
            while t + duration <= day_end and len(slots) < limit:
                if not any(overlaps(t, t + duration, b_s, b_e) for b_s, b_e in busy):
                    slots.append(Slot(start_at=t, end_at=t + duration))
                    t += duration  # avoid near-duplicate suggestions
                else:
                    t += dt.timedelta(minutes=step_minutes)
        day += dt.timedelta(days=1)
    return slots
