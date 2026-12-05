import datetime as dt

from workplace_assistant.services import calendar

D = dt.datetime


def ev(i, start, end, attendees):
    return {"id": i, "title": f"e{i}", "start_at": start, "end_at": end, "attendees": attendees}


def test_overlap_is_half_open():
    assert calendar.overlaps(D(2026, 1, 1, 9), D(2026, 1, 1, 10), D(2026, 1, 1, 9, 30), D(2026, 1, 1, 11))
    assert not calendar.overlaps(D(2026, 1, 1, 9), D(2026, 1, 1, 10), D(2026, 1, 1, 10), D(2026, 1, 1, 11))


def test_conflicts_require_shared_attendee():
    events = [
        ev(1, "2026-12-07T09:00:00", "2026-12-07T10:00:00", ["a", "b"]),
        ev(2, "2026-12-07T09:30:00", "2026-12-07T10:30:00", ["c"]),  # overlaps, nobody shared
        ev(3, "2026-12-07T09:45:00", "2026-12-07T11:00:00", ["b"]),  # overlaps 1 via b
        ev(4, "2026-12-07T10:00:00", "2026-12-07T10:30:00", ["a"]),  # back-to-back with 1
    ]
    found = calendar.find_conflicts(events)
    assert [(c["event_a"]["id"], c["event_b"]["id"]) for c in found] == [(1, 3)]
    assert found[0]["overlap_minutes"] == 15 and found[0]["shared_attendees"] == ["b"]


def test_seed_data_has_exactly_three_conflicts(conn):
    found = calendar.find_conflicts(calendar.list_events(conn, dt.date(2026, 12, 7), dt.date(2026, 12, 18)))
    titles = {(c["event_a"]["title"], c["event_b"]["title"]) for c in found}
    assert titles == {
        ("Vendor review: packaging supplier", "Interview: warehouse shift lead"),
        ("Safety committee", "Carrier contract call"),
        ("Budget sign-off", "Ops budget Q&A"),
    }


def test_conflicts_for_excludes_the_event_itself(conn):
    start, end = D(2026, 12, 9, 9, 30), D(2026, 12, 9, 10, 30)
    ids = {c["id"] for c in calendar.conflicts_for(conn, start, end, ["alex"])}
    assert ids == {8, 9}
    assert {c["id"] for c in calendar.conflicts_for(conn, start, end, ["alex"], exclude_event_id=8)} == {9}


def test_suggest_slots_respects_busy_time_hours_and_weekends(conn, settings):
    slots = calendar.suggest_slots(
        conn,
        duration=dt.timedelta(minutes=60),
        attendees=["alex", "tom"],
        earliest=dt.date(2026, 12, 11),
        days=2,
        workday_start=settings.workday_start,
        workday_end=settings.workday_end,
        limit=20,
    )
    assert slots, "expected free slots"
    for s in slots:
        assert s.start_at.weekday() < 5
        assert s.start_at.time() >= settings.workday_start and s.end_at.time() <= settings.workday_end
        assert calendar.conflicts_for(conn, s.start_at, s.end_at, ["alex", "tom"]) == []
    assert {s.start_at.date() for s in slots} == {dt.date(2026, 12, 11), dt.date(2026, 12, 14)}  # skips weekend


def test_suggest_slots_limit(conn, settings):
    slots = calendar.suggest_slots(
        conn,
        duration=dt.timedelta(minutes=30),
        attendees=["alex"],
        earliest=dt.date(2026, 12, 8),
        days=5,
        workday_start=settings.workday_start,
        workday_end=settings.workday_end,
        limit=3,
    )
    assert len(slots) == 3
