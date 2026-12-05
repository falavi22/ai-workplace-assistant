"""Pydantic schemas: LLM output contracts, action payloads, and API models."""

from __future__ import annotations

import datetime as dt
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Priority = Literal["high", "medium", "low"]
TaskStatus = Literal["open", "in_progress", "done", "cancelled"]
ActionKind = Literal["create_task", "update_task", "create_event", "update_event", "cancel_event"]
ActionStatus = Literal["pending", "executed", "rejected", "failed", "expired"]

_TITLE = Field(min_length=1, max_length=200)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


# ---------- LLM output contracts (kept small: every field costs latency on CPU) ----------


class ExtractedTask(Strict):
    title: str = Field(min_length=3, max_length=200, description="Short imperative action, e.g. 'Send Q4 budget'")
    deadline: dt.date | None = Field(description="Due date as YYYY-MM-DD, or null if none is stated or implied")
    priority: Priority
    owner: str | None = Field(default=None, description="Person responsible, or null if it is the reader")


class EmailAnalysis(Strict):
    # Field order matters for generation: extracting tasks first measurably reduced missed requests.
    tasks: list[ExtractedTask] = Field(max_length=10, description="Action items for the reader; empty if none")
    summary: str = Field(min_length=10, max_length=400, description="One sentence describing what the email is about")


class MeetingActionItem(Strict):
    title: str = Field(min_length=3, max_length=200, description="Short imperative action")
    owner: str = Field(min_length=1, max_length=100, description="First name of the person who committed to it")
    deadline: dt.date | None = Field(description="Due date as YYYY-MM-DD, or null if none was mentioned")
    priority: Priority


class MeetingAnalysis(Strict):
    action_items: list[MeetingActionItem] = Field(max_length=15)
    decisions: list[str] = Field(max_length=10, description="Explicit decisions or agreements")
    summary: str = Field(min_length=10, max_length=600, description="At most three sentences describing the meeting")


# ---------- Action payloads (validated before proposal and again before execution) ----------


class CreateTask(Strict):
    title: str = _TITLE
    description: str = Field(default="", max_length=2000)
    due_date: dt.date | None = None
    priority: Priority = "medium"
    owner: str | None = Field(default=None, max_length=100)
    source: str = Field(default="manual", max_length=100)


class UpdateTask(Strict):
    task_id: int = Field(gt=0)
    title: str | None = Field(default=None, min_length=1, max_length=200)
    due_date: dt.date | None = None
    priority: Priority | None = None
    status: TaskStatus | None = None

    @model_validator(mode="after")
    def _has_change(self) -> UpdateTask:
        if not self.model_fields_set - {"task_id"}:
            raise ValueError("at least one field to change is required")
        return self


class CreateEvent(Strict):
    title: str = _TITLE
    start_at: dt.datetime
    end_at: dt.datetime
    attendees: list[str] = Field(default_factory=list, max_length=30)
    location: str = Field(default="", max_length=200)
    source: str = Field(default="manual", max_length=100)

    @model_validator(mode="after")
    def _order(self) -> CreateEvent:
        if self.end_at <= self.start_at:
            raise ValueError("end_at must be after start_at")
        if (self.end_at - self.start_at) > dt.timedelta(hours=10):
            raise ValueError("events longer than 10 hours are not supported")
        return self


class UpdateEvent(Strict):
    event_id: int = Field(gt=0)
    start_at: dt.datetime
    end_at: dt.datetime
    title: str | None = Field(default=None, min_length=1, max_length=200)

    @model_validator(mode="after")
    def _order(self) -> UpdateEvent:
        if self.end_at <= self.start_at:
            raise ValueError("end_at must be after start_at")
        return self


class CancelEvent(Strict):
    event_id: int = Field(gt=0)


PAYLOAD_MODELS: dict[str, type[Strict]] = {
    "create_task": CreateTask,
    "update_task": UpdateTask,
    "create_event": CreateEvent,
    "update_event": UpdateEvent,
    "cancel_event": CancelEvent,
}


# ---------- Domain / API models ----------


class Slot(BaseModel):
    start_at: dt.datetime
    end_at: dt.datetime


class Validation(BaseModel):
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    suggestions: list[Slot] = Field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


class PendingAction(BaseModel):
    id: int
    kind: ActionKind
    payload: dict[str, Any]
    status: ActionStatus
    validation: Validation
    origin: str
    origin_ref: str | None
    summary: str
    result: dict[str, Any] | None
    created_at: str
    decided_at: str | None


class ProposeRequest(BaseModel):
    kind: ActionKind
    payload: dict[str, Any]


class ReviseEventTime(BaseModel):
    start_at: dt.datetime
    end_at: dt.datetime


class NewEmail(Strict):
    sender: str = Field(min_length=3, max_length=200)
    sender_name: str = Field(min_length=1, max_length=100)
    subject: str = Field(min_length=1, max_length=300)
    body: str = Field(min_length=1, max_length=12000)


class ChatRequest(Strict):
    message: str = Field(min_length=1, max_length=4000)
    conversation_id: str | None = Field(default=None, max_length=64)

    @field_validator("message")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("message must not be blank")
        return v


class ChatResponse(BaseModel):
    conversation_id: str
    reply: str
    actions: list[PendingAction] = Field(default_factory=list)
    tool_calls: list[str] = Field(default_factory=list)
    notices: list[str] = Field(default_factory=list)


class SlotRequest(Strict):
    duration_minutes: int = Field(ge=15, le=480)
    attendees: list[str] = Field(default_factory=list, max_length=30)
    earliest: dt.date | None = None
    days: int = Field(default=5, ge=1, le=20)
    limit: int = Field(default=5, ge=1, le=20)
