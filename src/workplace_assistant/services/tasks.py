"""Task repository. Mutating functions are called only by the action executor."""

from __future__ import annotations

import datetime as dt
import sqlite3
from typing import Any

from ..db import now_iso
from ..errors import NotFoundError
from ..models import CreateTask, UpdateTask

PRIORITY_ORDER = "CASE priority WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END"


def list_tasks(
    conn: sqlite3.Connection,
    status: str | None = None,
    due_before: dt.date | None = None,
    open_only: bool = False,
) -> list[dict[str, Any]]:
    sql, args = "SELECT * FROM tasks WHERE 1=1", []
    if status:
        sql += " AND status = ?"
        args.append(status)
    if open_only:
        sql += " AND status IN ('open', 'in_progress')"
    if due_before:
        sql += " AND due_date IS NOT NULL AND due_date <= ?"
        args.append(due_before.isoformat())
    sql += f" ORDER BY {PRIORITY_ORDER}, due_date IS NULL, due_date, id"
    return [dict(r) for r in conn.execute(sql, args)]


def get_task(conn: sqlite3.Connection, task_id: int) -> dict[str, Any]:
    r = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if r is None:
        raise NotFoundError(f"task {task_id} not found")
    return dict(r)


def find_open_by_title(conn: sqlite3.Connection, title: str) -> dict[str, Any] | None:
    r = conn.execute(
        "SELECT * FROM tasks WHERE lower(title) = lower(?) AND status IN ('open', 'in_progress')", (title,)
    ).fetchone()
    return dict(r) if r else None


def create_task(conn: sqlite3.Connection, t: CreateTask) -> int:
    ts = now_iso()
    cur = conn.execute(
        "INSERT INTO tasks (title, description, due_date, priority, owner, source, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (t.title, t.description, t.due_date.isoformat() if t.due_date else None, t.priority, t.owner, t.source, ts, ts),
    )
    return int(cur.lastrowid)


def update_task(conn: sqlite3.Connection, u: UpdateTask) -> None:
    changes = u.model_dump(exclude={"task_id"}, exclude_unset=True)
    if "due_date" in changes and changes["due_date"] is not None:
        changes["due_date"] = changes["due_date"].isoformat()
    cols = ", ".join(f"{k} = ?" for k in changes)  # keys come from the validated model, not user input
    conn.execute(
        f"UPDATE tasks SET {cols}, updated_at = ? WHERE id = ?",  # noqa: S608
        (*changes.values(), now_iso(), u.task_id),
    )
