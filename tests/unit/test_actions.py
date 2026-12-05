import datetime as dt
import json

import pytest

from tests.conftest import counts
from workplace_assistant.errors import InvalidActionError, NotFoundError
from workplace_assistant.services import actions, calendar, tasks


def test_propose_never_mutates(conn, settings):
    before = counts(conn)
    actions.propose(conn, settings, "create_task", {"title": "Write report", "priority": "high"}, "manual")
    actions.propose(conn, settings, "cancel_event", {"event_id": 1}, "manual")
    actions.propose(conn, settings, "update_task", {"task_id": 1, "status": "done"}, "manual")
    assert counts(conn) == before


def test_approve_executes_once_and_audits(conn, settings):
    a = actions.propose(
        conn, settings, "create_task", {"title": "Write report", "priority": "high", "due_date": "2026-12-09"}, "manual"
    )
    done = actions.approve(conn, settings, a.id)
    assert done.status == "executed"
    task = tasks.get_task(conn, done.result["task_id"])
    assert (task["title"], task["priority"], task["due_date"]) == ("Write report", "high", "2026-12-09")
    with pytest.raises(InvalidActionError, match="already executed"):
        actions.approve(conn, settings, a.id)
    events = [r[0] for r in conn.execute("SELECT event FROM audit_log WHERE action_id = ? ORDER BY id", (a.id,))]
    assert events == ["proposed", "executed"]


def test_reject_does_not_execute(conn, settings):
    before = counts(conn)
    a = actions.propose(conn, settings, "cancel_event", {"event_id": 1}, "manual")
    assert actions.reject(conn, a.id).status == "rejected"
    with pytest.raises(InvalidActionError):
        actions.approve(conn, settings, a.id)
    assert counts(conn) == before


@pytest.mark.parametrize(
    ("kind", "payload", "error"),
    [
        ("create_task", {"title": ""}, "title"),
        ("create_task", {"title": "x", "priority": "urgent"}, "priority"),
        ("update_task", {"task_id": 999, "status": "done"}, "task 999 not found"),
        ("update_task", {"task_id": 1}, "at least one field"),
        ("create_event", {"title": "x", "start_at": "2026-12-08T10:00", "end_at": "2026-12-08T09:00"}, "end_at"),
        ("create_event", {"title": "x", "start_at": "2026-12-01T10:00", "end_at": "2026-12-01T11:00"}, "in the past"),
        (
            "create_event",
            {"title": "x", "start_at": "2026-12-08T16:00", "end_at": "2026-12-08T16:30", "attendees": ["Zed"]},
            "unknown attendees",
        ),
        ("cancel_event", {"event_id": 999}, "event 999 not found"),
        ("delete_everything", {}, "unknown action kind"),
    ],
)
def test_validation_errors_block_approval(conn, settings, kind, payload, error):
    model, v = actions.validate(conn, settings, kind, payload)
    assert any(error in e for e in v.errors), v.errors


def test_conflicting_event_is_blocked_with_suggestions(conn, settings):
    a = actions.propose(
        conn,
        settings,
        "create_event",
        {"title": "Sync", "start_at": "2026-12-09T10:00", "end_at": "2026-12-09T10:30", "attendees": ["nora"]},
        "manual",
    )
    assert any("Carrier contract call" in e for e in a.validation.errors)
    assert len(a.validation.suggestions) == 3
    with pytest.raises(InvalidActionError):
        actions.approve(conn, settings, a.id)
    assert actions.get_action(conn, a.id).status == "pending"


def test_revalidation_catches_conflict_created_after_proposal(conn, settings):
    a = actions.propose(
        conn,
        settings,
        "create_event",
        {"title": "A", "start_at": "2026-12-08T11:00", "end_at": "2026-12-08T11:30"},
        "manual",
    )
    b = actions.propose(
        conn,
        settings,
        "create_event",
        {"title": "B", "start_at": "2026-12-08T11:15", "end_at": "2026-12-08T11:45"},
        "manual",
    )
    assert a.validation.ok and b.validation.ok
    actions.approve(conn, settings, a.id)
    with pytest.raises(InvalidActionError, match="re-validation"):
        actions.approve(conn, settings, b.id)


def test_revise_event_time_supersedes(conn, settings):
    a = actions.propose(
        conn,
        settings,
        "create_event",
        {"title": "Sync", "start_at": "2026-12-09T10:00", "end_at": "2026-12-09T10:30"},
        "manual",
    )
    slot = a.validation.suggestions[0]
    new = actions.revise_event_time(conn, settings, a.id, slot.start_at, slot.end_at)
    assert new.validation.ok and actions.get_action(conn, a.id).status == "rejected"
    assert actions.approve(conn, settings, new.id).status == "executed"


def test_update_and_cancel_event(conn, settings):
    up = actions.propose(
        conn,
        settings,
        "update_event",
        {"event_id": 6, "start_at": "2026-12-08T16:00", "end_at": "2026-12-08T16:30"},
        "manual",
    )
    assert up.validation.ok, up.validation
    actions.approve(conn, settings, up.id)
    assert calendar.get_event(conn, 6)["start_at"] == "2026-12-08T16:00:00"
    cx = actions.propose(conn, settings, "cancel_event", {"event_id": 6}, "manual")
    actions.approve(conn, settings, cx.id)
    assert calendar.get_event(conn, 6)["status"] == "cancelled"
    again = actions.propose(conn, settings, "cancel_event", {"event_id": 6}, "manual")
    assert "already cancelled" in again.validation.errors[0]


def test_warnings_do_not_block(conn, settings):
    a = actions.propose(
        conn, settings, "create_task", {"title": "Send weekly KPI report", "due_date": "2026-12-01"}, "manual"
    )
    assert a.validation.ok and len(a.validation.warnings) == 2
    assert actions.approve(conn, settings, a.id).status == "executed"


def test_attendee_names_are_resolved_and_user_added(conn, settings):
    a = actions.propose(
        conn,
        settings,
        "create_event",
        {
            "title": "Sync",
            "start_at": "2026-12-08T11:00",
            "end_at": "2026-12-08T11:30",
            "attendees": ["Nora", "daniel.okafor@brightwave.example"],
        },
        "manual",
    )
    assert a.payload["attendees"] == ["alex", "nora", "daniel"]


def test_not_found(conn):
    with pytest.raises(NotFoundError):
        actions.get_action(conn, 12345)


def test_payload_is_stored_normalized(conn, settings):
    a = actions.propose(
        conn, settings, "create_task", {"title": "  Spaced  ", "due_date": dt.date(2026, 12, 9)}, "manual"
    )
    stored = json.loads(conn.execute("SELECT payload FROM pending_actions WHERE id=?", (a.id,)).fetchone()[0])
    assert stored["title"] == "Spaced" and stored["due_date"] == "2026-12-09"
