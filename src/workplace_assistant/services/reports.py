"""Daily summary and business time-savings estimate. All figures are computed deterministically."""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from pathlib import Path
from typing import Any

from . import calendar, tasks


def daily_summary(conn: sqlite3.Connection, day: dt.date) -> dict[str, Any]:
    events = calendar.list_events(conn, day, day)
    open_tasks = tasks.list_tasks(conn, open_only=True)
    due_today = [t for t in open_tasks if t["due_date"] == day.isoformat()]
    overdue = [t for t in open_tasks if t["due_date"] and t["due_date"] < day.isoformat()]
    upcoming = [
        t
        for t in open_tasks
        if t["due_date"] and day.isoformat() < t["due_date"] <= (day + dt.timedelta(days=7)).isoformat()
    ]
    conflicts = calendar.find_conflicts(events)
    pending = conn.execute("SELECT COUNT(*) FROM pending_actions WHERE status = 'pending'").fetchone()[0]
    meeting_minutes = sum(
        (dt.datetime.fromisoformat(e["end_at"]) - dt.datetime.fromisoformat(e["start_at"])).seconds // 60
        for e in events
    )
    summary = {
        "date": day.isoformat(),
        "agenda": [
            {
                "id": e["id"],
                "title": e["title"],
                "start": e["start_at"][11:16],
                "end": e["end_at"][11:16],
                "attendees": e["attendees"],
            }
            for e in events
        ],
        "conflicts": conflicts,
        "due_today": due_today,
        "overdue": overdue,
        "upcoming_7_days": upcoming,
        "pending_approvals": pending,
        "stats": {
            "meetings": len(events),
            "meeting_minutes": meeting_minutes,
            "open_tasks": len(open_tasks),
            "high_priority_open": sum(t["priority"] == "high" for t in open_tasks),
        },
    }
    summary["text"] = render_summary(summary)
    return summary


def render_summary(s: dict[str, Any]) -> str:
    st = s["stats"]
    lines = [
        f"Daily summary for {s['date']}",
        f"- {st['meetings']} meetings ({st['meeting_minutes']} min), {st['open_tasks']} open tasks "
        f"({st['high_priority_open']} high priority), {s['pending_approvals']} pending approvals.",
    ]
    for e in s["agenda"]:
        lines.append(f"- {e['start']}-{e['end']} {e['title']}")
    for c in s["conflicts"]:
        lines.append(
            f"- CONFLICT: '{c['event_a']['title']}' overlaps '{c['event_b']['title']}' by {c['overlap_minutes']} min"
        )
    for t in s["overdue"]:
        lines.append(f"- OVERDUE ({t['due_date']}): {t['title']} [{t['priority']}]")
    for t in s["due_today"]:
        lines.append(f"- DUE TODAY: {t['title']} [{t['priority']}]")
    return "\n".join(lines)


# ---------------- savings ----------------

# Activity → audit events that count as one unit of that activity.
ACTIVITY_EVENTS = {
    "email_analysis": ("email_analyzed",),
    "meeting_summary": ("transcript_analyzed",),
    "scheduling": ("executed:create_event", "executed:update_event", "executed:cancel_event"),
    "task_capture": ("executed:create_task",),
    "daily_summary": ("daily_summary",),
}


def load_assumptions(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text())
    for key, a in data["activities"].items():
        if key not in ACTIVITY_EVENTS:
            raise ValueError(f"unknown activity in assumptions: {key}")
        if not 0 <= a["assisted_minutes"] <= a["manual_minutes"]:
            raise ValueError(f"{key}: assisted_minutes must be between 0 and manual_minutes")
    return data


def _observed_counts(conn: sqlite3.Connection) -> dict[str, int]:
    counts = {k: 0 for k in ACTIVITY_EVENTS}
    for r in conn.execute("SELECT event, detail FROM audit_log"):
        key = r["event"]
        if key == "executed":
            key = f"executed:{json.loads(r['detail']).get('kind')}"
        for activity, events in ACTIVITY_EVENTS.items():
            if key in events:
                counts[activity] += 1
    return counts


def savings_estimate(conn: sqlite3.Connection, assumptions: dict[str, Any]) -> dict[str, Any]:
    counts = _observed_counts(conn)
    weeks = assumptions["working_weeks_per_year"]
    rate = assumptions["hourly_cost"]
    rows = []
    for key, a in assumptions["activities"].items():
        per_unit = a["manual_minutes"] - a["assisted_minutes"]
        weekly_min = per_unit * a["weekly_volume"]
        rows.append(
            {
                "activity": key,
                "label": a["label"],
                "unit": a["unit"],
                "manual_minutes": a["manual_minutes"],
                "assisted_minutes": a["assisted_minutes"],
                "saved_minutes_per_unit": per_unit,
                "observed_units": counts[key],
                "observed_saved_minutes": round(per_unit * counts[key], 1),
                "weekly_volume": a["weekly_volume"],
                "weekly_saved_minutes": round(weekly_min, 1),
            }
        )
    weekly_hours = sum(r["weekly_saved_minutes"] for r in rows) / 60
    return {
        "activities": rows,
        "observed_saved_hours": round(sum(r["observed_saved_minutes"] for r in rows) / 60, 2),
        "projected_weekly_hours": round(weekly_hours, 2),
        "projected_annual_hours": round(weekly_hours * weeks, 1),
        "projected_annual_value": round(weekly_hours * weeks * rate),
        "currency": assumptions["currency"],
        "hourly_cost": rate,
        "working_weeks_per_year": weeks,
        "formula": "saved = (manual_minutes - assisted_minutes) x units; "
        "annual = sum(weekly_volume x saved_per_unit) / 60 x working_weeks; value = hours x hourly_cost",
        "notes": assumptions.get("notes", []),
    }
