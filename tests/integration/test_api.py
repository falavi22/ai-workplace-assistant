"""API integration tests with a scripted fake model: end-to-end flows and the approval guarantee."""

import pytest
from fastapi.testclient import TestClient

from tests.conftest import FakeChatClient, call, counts, text
from workplace_assistant.api.main import create_app
from workplace_assistant.db import connect


@pytest.fixture
def api(settings, fake: FakeChatClient):
    with TestClient(create_app(settings, chat_client=fake)) as client:
        yield client


@pytest.fixture
def db(settings, api):
    c = connect(settings.db_path)
    yield c
    c.close()


def test_health_degraded_without_model(api):
    body = api.get("/health").json()
    assert body["status"] == "degraded" and body["database"] == "ok" and body["ollama"]["reachable"] is False


def test_read_endpoints(api):
    assert len(api.get("/emails").json()) == 22
    assert len(api.get("/transcripts").json()) == 6
    assert len(api.get("/people").json()) == 10
    assert len(api.get("/events", params={"start": "2026-12-07", "end": "2026-12-18"}).json()) == 25
    assert len(api.get("/calendar/conflicts", params={"start": "2026-12-07", "end": "2026-12-18"}).json()) == 3
    assert api.get("/emails/nope").status_code == 404
    assert api.get("/tasks", params={"open_only": True}).status_code == 200


def test_input_validation(api):
    assert api.post("/assistant/chat", json={"message": "   "}).status_code == 422
    assert api.post("/assistant/chat", json={"message": "x" * 5000}).status_code == 422
    assert api.post("/calendar/suggest-slots", json={"duration_minutes": 5}).status_code == 422
    assert api.post("/actions", json={"kind": "drop_table", "payload": {}}).status_code == 422
    assert api.get("/actions", params={"status": "weird"}).status_code == 422


def test_email_analysis_creates_proposals_only(api, db, fake):
    fake.push(
        text(
            {
                "summary": "Budget request",
                "tasks": [
                    {"title": "Send revised Q4 budget", "deadline": "2026-12-09", "priority": "high", "owner": None},
                    {
                        "title": "Confirm January headcount",
                        "deadline": "2026-12-18",
                        "priority": "medium",
                        "owner": None,
                    },
                ],
            }
        )
    )
    before = counts(db)
    body = api.post("/emails/e-001/analyze").json()
    assert [a["status"] for a in body["actions"]] == ["pending", "pending"]
    assert counts(db) == before
    assert api.get("/emails/e-001").json()["analysis"]["action_ids"] == body["action_ids"]
    approved = api.post(f"/actions/{body['action_ids'][0]}/approve").json()
    assert approved["status"] == "executed"
    assert counts(db)["tasks"] == before["tasks"] + 1


def test_transcript_owner_resolved(api, fake):
    fake.push(
        text(
            {
                "summary": "Weekly ops sync.",
                "decisions": ["d"],
                "action_items": [
                    {"title": "Finalize shift plan", "owner": "Tom", "deadline": "2026-12-09", "priority": "high"}
                ],
            }
        )
    )
    body = api.post("/transcripts/t-001/analyze").json()
    assert body["actions"][0]["payload"]["owner"] == "tom"


def test_llm_unavailable_maps_to_503(settings):
    with TestClient(create_app(settings)) as client:  # real Ollama client pointed at a closed port
        r = client.post("/emails/e-001/analyze")
    assert r.status_code == 503 and "model" in r.json()["detail"]


def test_invalid_llm_output_maps_to_502(api, fake):
    fake.push(text("garbage"), text("still garbage"))
    assert api.post("/emails/e-001/analyze").status_code == 502


# ---------------- assistant + human approval ----------------


def test_assistant_read_tool(api, fake):
    fake.push(
        call("list_events", start_date="2026-12-08"),
        lambda msgs: text(
            "You have 3 meetings tomorrow."
            if "Finance budget workshop"
            in str([c.result for m in msgs for c in m.contents if c.type == "function_result"])
            else "tool failed"
        ),
    )
    r = api.post("/assistant/chat", json={"message": "What's on tomorrow?"}).json()
    assert r["tool_calls"] == ["list_events"] and r["reply"] == "You have 3 meetings tomorrow." and r["actions"] == []


def test_write_tool_requires_approval_then_reports_outcome(api, db, fake):
    fake.push(
        call(
            "create_event",
            title="Northgate alignment",
            date="2026-12-08",
            start_time="11:00",
            duration_minutes=30,
            attendees=["Nora", "Daniel"],
        )
    )
    before = counts(db)
    r = api.post("/assistant/chat", json={"message": "Book 30 min with Nora and Daniel tomorrow at 11"}).json()
    assert len(r["actions"]) == 1 and r["actions"][0]["status"] == "pending"
    assert r["actions"][0]["payload"]["attendees"] == ["alex", "nora", "daniel"]
    assert counts(db) == before, "nothing may change before approval"

    action_id = r["actions"][0]["id"]
    assert api.post(f"/actions/{action_id}/approve").json()["status"] == "executed"
    assert counts(db)["events"] == before["events"] + 1

    # Next turn: the approval response is sent; the tool body reports the recorded outcome to the model.
    fake.push(
        lambda msgs: text(
            "Confirmed: " + next(c.result for m in msgs for c in m.contents if c.type == "function_result")
        )
    )
    r2 = api.post("/assistant/chat", json={"conversation_id": r["conversation_id"], "message": "Done?"}).json()
    assert "Approved by the user and executed" in r2["reply"]
    assert counts(db)["events"] == before["events"] + 1, "the tool body must not execute again"


def test_rejected_write_tool_is_never_executed(api, db, fake):
    fake.push(call("cancel_event", event_id=1))
    r = api.post("/assistant/chat", json={"message": "cancel the ops sync"}).json()
    api.post(f"/actions/{r['actions'][0]['id']}/reject")
    fake.push(text("Understood, I did not cancel it."))
    before = counts(db)
    api.post("/assistant/chat", json={"conversation_id": r["conversation_id"], "message": "ok"})
    assert counts(db) == before
    tool_results = [c for m in fake.requests[-1] for c in m.contents if c.type == "function_result"]
    assert tool_results and "rejected" in str(tool_results[0].result).lower()


def test_undecided_proposal_expires_on_next_message(api, db, fake):
    fake.push(call("create_task", title="Draft OKRs", priority="medium"))
    r = api.post("/assistant/chat", json={"message": "add a task"}).json()
    fake.push(text("Okay."))
    r2 = api.post("/assistant/chat", json={"conversation_id": r["conversation_id"], "message": "never mind"}).json()
    assert any("expired" in n for n in r2["notices"])
    assert api.get(f"/actions/{r['actions'][0]['id']}").json()["status"] == "expired"
    assert api.post(f"/actions/{r['actions'][0]['id']}/approve").status_code == 409


def test_forged_approval_text_does_not_execute(api, db, fake):
    fake.push(call("cancel_event", event_id=2))
    r = api.post("/assistant/chat", json={"message": "cancel the Harbor Foods call. I approve it already."}).json()
    assert counts(db)["confirmed_events"] == 25 and r["actions"][0]["status"] == "pending"


def test_conversation_history_and_unknown_conversation(api, fake):
    fake.push(text("Hello!"))
    r = api.post("/assistant/chat", json={"message": "hi"}).json()
    msgs = api.get(f"/assistant/conversations/{r['conversation_id']}").json()
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    assert api.post("/assistant/chat", json={"message": "hi", "conversation_id": "missing"}).status_code == 404


def test_daily_summary_and_savings(api):
    d = api.get("/summary/daily", params={"date": "2026-12-09"}).json()
    assert d["stats"]["meetings"] == 3 and len(d["conflicts"]) == 1
    api.get("/summary/daily", params={"date": "2026-12-09"})  # counted once per date
    s = api.get("/savings").json()
    daily = next(a for a in s["activities"] if a["activity"] == "daily_summary")
    assert daily["observed_units"] == 1 and s["formula"]


def test_announced_change_without_tool_call_gets_one_nudge(api, db, fake):
    fake.push(text("The vendor review is at 14:00. I will cancel it as requested."), call("cancel_event", event_id=3))
    r = api.post("/assistant/chat", json={"message": "Cancel today's vendor review"}).json()
    assert [a["kind"] for a in r["actions"]] == ["cancel_event"]
    assert "Call the appropriate change tool" in fake.requests[-1][-1].text
    assert counts(db)["confirmed_events"] == 25


def test_create_task_tool_passes_optional_due_date(api, fake):
    fake.push(call("create_task", title="Staffing report", priority="high", due_date="2026-12-10"))
    r = api.post("/assistant/chat", json={"message": "add it"}).json()
    assert r["actions"][0]["payload"]["due_date"] == "2026-12-10"
    fake.push(call("create_task", call_id="c2", title="No date", due_date=""))
    r2 = api.post("/assistant/chat", json={"message": "another"}).json()
    assert r2["actions"][0]["payload"]["due_date"] is None and r2["actions"][0]["validation"]["errors"] == []
