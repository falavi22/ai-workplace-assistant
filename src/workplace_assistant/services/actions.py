"""Pending-action lifecycle: propose → validate → approve (re-validate, execute) or reject. Audit everything.

This module is the only code path that mutates tasks or events.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import sqlite3
from typing import Any

from pydantic import ValidationError

from ..config import Settings
from ..db import now_iso
from ..errors import InvalidActionError, NotFoundError
from ..logging_setup import kv
from ..models import (
    PAYLOAD_MODELS,
    CancelEvent,
    CreateEvent,
    CreateTask,
    PendingAction,
    Strict,
    UpdateEvent,
    UpdateTask,
    Validation,
)
from . import calendar, tasks
from .inbox import resolve_people

log = logging.getLogger(__name__)


def audit(conn: sqlite3.Connection, event: str, action_id: int | None = None, **detail: Any) -> None:
    conn.execute(
        "INSERT INTO audit_log (ts, event, action_id, detail) VALUES (?, ?, ?, ?)",
        (now_iso(), event, action_id, json.dumps(detail, default=str)),
    )


def _schema_errors(exc: ValidationError) -> list[str]:
    return [f"{'.'.join(map(str, e['loc'])) or 'payload'}: {e['msg']}" for e in exc.errors()]


# ---------------- validation ----------------


def validate(
    conn: sqlite3.Connection, settings: Settings, kind: str, payload: dict[str, Any], exclude_action: int | None = None
) -> tuple[Strict | None, Validation]:
    """Deterministic validation. Returns the normalized payload model (None if schema-invalid) and findings."""
    v = Validation()
    model_cls = PAYLOAD_MODELS.get(kind)
    if model_cls is None:
        v.errors.append(f"unknown action kind: {kind}")
        return None, v
    payload = dict(payload)
    if kind == "create_event":
        ids, unknown = resolve_people(conn, [str(a) for a in payload.get("attendees") or []])
        if unknown:
            v.errors.append(f"unknown attendees: {', '.join(unknown)}")
        payload["attendees"] = [settings.user_id] + [i for i in ids if i != settings.user_id]
    try:
        model = model_cls.model_validate(payload)
    except ValidationError as exc:
        v.errors.extend(_schema_errors(exc))
        return None, v

    today = settings.today()
    if isinstance(model, CreateTask):
        if model.due_date and model.due_date < today:
            v.warnings.append(f"due date {model.due_date} is in the past")
        if tasks.find_open_by_title(conn, model.title):
            v.warnings.append("an open task with the same title already exists")
    elif isinstance(model, UpdateTask):
        try:
            tasks.get_task(conn, model.task_id)
        except NotFoundError as e:
            v.errors.append(str(e))
    elif isinstance(model, (CreateEvent, UpdateEvent)):
        exclude_event = None
        attendees = model.attendees if isinstance(model, CreateEvent) else []
        if isinstance(model, UpdateEvent):
            try:
                ev = calendar.get_event(conn, model.event_id)
                if ev["status"] != "confirmed":
                    v.errors.append(f"event {model.event_id} is cancelled")
                attendees, exclude_event = ev["attendees"], ev["id"]
            except NotFoundError as e:
                v.errors.append(str(e))
                return model, v
        _check_time(model.start_at, model.end_at, today, settings, v)
        clashes = calendar.conflicts_for(conn, model.start_at, model.end_at, attendees, exclude_event)
        if clashes:
            for c in clashes:
                v.errors.append(
                    f"conflicts with event {c['id']} '{c['title']}' ({c['start_at'][11:16]}-{c['end_at'][11:16]}) "
                    f"for {', '.join(c['shared_attendees'])}"
                )
            v.suggestions = calendar.suggest_slots(
                conn,
                duration=model.end_at - model.start_at,
                attendees=attendees,
                earliest=max(model.start_at.date(), today),
                days=5,
                workday_start=settings.workday_start,
                workday_end=settings.workday_end,
                limit=3,
                exclude_event_id=exclude_event,
            )
    elif isinstance(model, CancelEvent):
        try:
            ev = calendar.get_event(conn, model.event_id)
            if ev["status"] != "confirmed":
                v.errors.append(f"event {model.event_id} is already cancelled")
        except NotFoundError as e:
            v.errors.append(str(e))
    return model, v


def _check_time(start: dt.datetime, end: dt.datetime, today: dt.date, s: Settings, v: Validation) -> None:
    if start.date() < today:
        v.errors.append(f"start {start:%Y-%m-%d %H:%M} is in the past")
    if start.weekday() >= 5:
        v.warnings.append("event is on a weekend")
    if start.time() < s.workday_start or end.time() > s.workday_end or end.date() != start.date():
        v.warnings.append(f"event is outside working hours ({s.workday_start:%H:%M}-{s.workday_end:%H:%M})")


def describe(conn: sqlite3.Connection, kind: str, model: Strict | None, payload: dict[str, Any]) -> str:
    """Deterministic one-line description shown to the approver."""
    if model is None:
        return f"{kind.replace('_', ' ')} (invalid payload)"
    if isinstance(model, CreateTask):
        due = f", due {model.due_date}" if model.due_date else ", no due date"
        owner = f", owner {model.owner}" if model.owner else ""
        return f"Create task '{model.title}' ({model.priority}{due}{owner})"
    if isinstance(model, UpdateTask):
        changes = ", ".join(f"{k} → {v}" for k, v in model.model_dump(exclude={"task_id"}, exclude_unset=True).items())
        return f"Update task #{model.task_id} '{_title(conn, 'tasks', model.task_id)}': {changes}"
    if isinstance(model, CreateEvent):
        return (
            f"Create event '{model.title}' on {model.start_at:%a %Y-%m-%d %H:%M}-{model.end_at:%H:%M} "
            f"with {', '.join(model.attendees)}"
        )
    if isinstance(model, UpdateEvent):
        return (
            f"Reschedule event #{model.event_id} '{_title(conn, 'events', model.event_id)}' to "
            f"{model.start_at:%a %Y-%m-%d %H:%M}-{model.end_at:%H:%M}"
        )
    if isinstance(model, CancelEvent):
        return f"Cancel event #{model.event_id} '{_title(conn, 'events', model.event_id)}'"
    return kind


def _title(conn: sqlite3.Connection, table: str, item_id: int) -> str:
    r = conn.execute(f"SELECT title FROM {table} WHERE id = ?", (item_id,)).fetchone()  # noqa: S608
    return r[0] if r else "unknown"


# ---------------- lifecycle ----------------


def _to_action(r: sqlite3.Row) -> PendingAction:
    d = dict(r)
    return PendingAction(
        id=d["id"],
        kind=d["kind"],
        payload=json.loads(d["payload"]),
        status=d["status"],
        validation=Validation.model_validate_json(d["validation"]),
        origin=d["origin"],
        origin_ref=d["origin_ref"],
        summary=d["summary"],
        result=json.loads(d["result"]) if d["result"] else None,
        created_at=d["created_at"],
        decided_at=d["decided_at"],
    )


def get_action(conn: sqlite3.Connection, action_id: int) -> PendingAction:
    r = conn.execute("SELECT * FROM pending_actions WHERE id = ?", (action_id,)).fetchone()
    if r is None:
        raise NotFoundError(f"action {action_id} not found")
    return _to_action(r)


def list_actions(conn: sqlite3.Connection, status: str | None = None, limit: int = 200) -> list[PendingAction]:
    sql, args = "SELECT * FROM pending_actions", []
    if status:
        sql += " WHERE status = ?"
        args.append(status)
    rows = conn.execute(sql + " ORDER BY id DESC LIMIT ?", (*args, limit))
    return [_to_action(r) for r in rows]


def propose(
    conn: sqlite3.Connection,
    settings: Settings,
    kind: str,
    payload: dict[str, Any],
    origin: str,
    origin_ref: str | None = None,
    agent_request: dict[str, Any] | None = None,
) -> PendingAction:
    """Record a proposed mutation. Never changes tasks or events."""
    model, v = validate(conn, settings, kind, payload)
    stored = model.model_dump(mode="json", exclude_unset=isinstance(model, UpdateTask)) if model else payload
    if isinstance(model, UpdateTask):
        stored["task_id"] = model.task_id
    with conn:
        cur = conn.execute(
            "INSERT INTO pending_actions (kind, payload, validation, origin, origin_ref, summary, agent_request, "
            "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                kind,
                json.dumps(stored, default=str),
                v.model_dump_json(),
                origin,
                origin_ref,
                describe(conn, kind, model, payload),
                json.dumps(agent_request) if agent_request else None,
                now_iso(),
            ),
        )
        action_id = int(cur.lastrowid)
        audit(conn, "proposed", action_id, kind=kind, origin=origin, errors=len(v.errors))
    log.info("action proposed %s", kv(action_id=action_id, kind=kind, origin=origin, errors=len(v.errors)))
    return get_action(conn, action_id)


def _claim(conn: sqlite3.Connection, action_id: int) -> None:
    """Take the write lock and ensure the action is still pending (prevents double execution)."""
    cur = conn.execute(
        "UPDATE pending_actions SET decided_at = ? WHERE id = ? AND status = 'pending'", (now_iso(), action_id)
    )
    if cur.rowcount != 1:
        status = conn.execute("SELECT status FROM pending_actions WHERE id = ?", (action_id,)).fetchone()
        if status is None:
            raise NotFoundError(f"action {action_id} not found")
        raise InvalidActionError(f"action {action_id} is already {status[0]}")


def approve(conn: sqlite3.Connection, settings: Settings, action_id: int) -> PendingAction:
    """Explicit human approval: re-validate against current state, then execute atomically."""
    try:
        with conn:
            _claim(conn, action_id)
            row = conn.execute("SELECT kind, payload FROM pending_actions WHERE id = ?", (action_id,)).fetchone()
            model, v = validate(conn, settings, row["kind"], json.loads(row["payload"]))
            if model is None or not v.ok:
                raise InvalidActionError("action failed re-validation and was not executed", v.errors)
            result = _execute(conn, model)
            conn.execute(
                "UPDATE pending_actions SET status = 'executed', result = ?, validation = ? WHERE id = ?",
                (json.dumps(result), v.model_dump_json(), action_id),
            )
            audit(conn, "executed", action_id, kind=row["kind"], **result)
    except InvalidActionError as exc:
        if exc.errors:  # record the failed attempt; the action stays pending so the user can reject or revise
            with conn:
                audit(conn, "approval_blocked", action_id, errors=exc.errors)
        log.info("approval blocked %s", kv(action_id=action_id, reason=str(exc)))
        raise
    log.info("action executed %s", kv(action_id=action_id, **result))
    return get_action(conn, action_id)


def _execute(conn: sqlite3.Connection, model: Strict) -> dict[str, Any]:
    if isinstance(model, CreateTask):
        return {"task_id": tasks.create_task(conn, model)}
    if isinstance(model, UpdateTask):
        tasks.update_task(conn, model)
        return {"task_id": model.task_id}
    if isinstance(model, CreateEvent):
        return {"event_id": calendar.create_event(conn, model)}
    if isinstance(model, UpdateEvent):
        calendar.update_event(conn, model)
        return {"event_id": model.event_id}
    if isinstance(model, CancelEvent):
        calendar.cancel_event(conn, model.event_id)
        return {"event_id": model.event_id}
    raise InvalidActionError(f"unsupported action {type(model).__name__}")


def _close(conn: sqlite3.Connection, action_id: int, status: str, reason: str) -> PendingAction:
    with conn:
        _claim(conn, action_id)
        conn.execute(
            "UPDATE pending_actions SET status = ?, result = ? WHERE id = ?",
            (status, json.dumps({"reason": reason}), action_id),
        )
        audit(conn, status, action_id, reason=reason)
    log.info("action closed %s", kv(action_id=action_id, status=status))
    return get_action(conn, action_id)


def reject(conn: sqlite3.Connection, action_id: int, reason: str = "rejected by user") -> PendingAction:
    return _close(conn, action_id, "rejected", reason[:300])


def expire(conn: sqlite3.Connection, action_id: int, reason: str) -> PendingAction:
    return _close(conn, action_id, "expired", reason[:300])


def revise_event_time(
    conn: sqlite3.Connection, settings: Settings, action_id: int, start_at: dt.datetime, end_at: dt.datetime
) -> PendingAction:
    """Replace a pending event proposal with one at a new time (e.g. a suggested slot)."""
    old = get_action(conn, action_id)
    if old.kind not in ("create_event", "update_event"):
        raise InvalidActionError("only event proposals can be revised")
    if old.status != "pending":
        raise InvalidActionError(f"action {action_id} is already {old.status}")
    payload = {**old.payload, "start_at": start_at.isoformat(), "end_at": end_at.isoformat()}
    new = propose(conn, settings, old.kind, payload, old.origin, old.origin_ref)
    _close(conn, action_id, "rejected", f"superseded by action {new.id}")
    return new
