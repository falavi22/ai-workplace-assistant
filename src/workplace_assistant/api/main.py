"""FastAPI application: REST endpoints over services and the agent layer."""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import sqlite3
import time
from collections.abc import Iterator
from contextlib import asynccontextmanager
from typing import Any

from agent_framework import SupportsChatGetResponse
from fastapi import Depends, FastAPI, Query, Request
from fastapi.responses import JSONResponse

from ..agent import extraction
from ..agent.assistant import Assistant, conversation_messages, narrate_summary
from ..agent.client import make_chat_client, ollama_status
from ..config import Settings, get_settings
from ..db import connect, init_and_seed
from ..errors import AppError
from ..logging_setup import configure_logging, kv
from ..models import ChatRequest, ChatResponse, NewEmail, PendingAction, ProposeRequest, ReviseEventTime, SlotRequest
from ..services import actions, calendar, inbox, reports, tasks

log = logging.getLogger("workplace_assistant.api")


def create_app(settings: Settings | None = None, chat_client: SupportsChatGetResponse | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        init_and_seed(settings.db_path, settings.data_dir, settings.seed_on_startup)
        log.info("api started %s", kv(model=settings.ollama_model, today=settings.today()))
        yield

    app = FastAPI(title="AI Workplace Assistant", version="1.0.0", lifespan=lifespan)
    client = chat_client or make_chat_client(settings)
    llm_lock = asyncio.Lock()
    app.state.settings = settings
    app.state.client = client
    app.state.llm_lock = llm_lock
    app.state.assistant = Assistant(settings, client, settings.db_path, llm_lock)
    assumptions_path = settings.data_dir / "savings_assumptions.json"

    def db() -> Iterator[sqlite3.Connection]:
        conn = connect(settings.db_path)
        try:
            yield conn
        finally:
            conn.close()

    @app.middleware("http")
    async def timing(request: Request, call_next):
        started = time.perf_counter()
        response = await call_next(request)
        log.info(
            "request %s",
            kv(
                method=request.method,
                path=request.url.path,
                status=response.status_code,
                ms=round((time.perf_counter() - started) * 1000),
            ),
        )
        return response

    @app.exception_handler(AppError)
    async def app_error(_: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code, content={"detail": str(exc), "errors": getattr(exc, "errors", [])}
        )

    @app.exception_handler(Exception)
    async def unexpected(_: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled error %s", kv(type=type(exc).__name__))
        return JSONResponse(status_code=500, content={"detail": "internal error"})

    # ---------------- health ----------------

    @app.get("/health")
    def health(conn: sqlite3.Connection = Depends(db)) -> dict[str, Any]:
        conn.execute("SELECT 1").fetchone()
        o = ollama_status(settings)
        return {
            "status": "ok" if o["model_available"] else "degraded",
            "database": "ok",
            "ollama": o,
            "today": settings.today().isoformat(),
        }

    # ---------------- inbox ----------------

    @app.get("/people")
    def people(conn: sqlite3.Connection = Depends(db)) -> list[dict[str, Any]]:
        return inbox.list_people(conn)

    @app.get("/emails")
    def emails(conn: sqlite3.Connection = Depends(db)) -> list[dict[str, Any]]:
        return inbox.list_emails(conn)

    @app.post("/emails", status_code=201)
    def add_email(email: NewEmail, conn: sqlite3.Connection = Depends(db)) -> dict[str, str]:
        user = _user(conn)
        return {"id": inbox.add_email(conn, email, user["email"])}

    @app.get("/emails/{email_id}")
    def email(email_id: str, conn: sqlite3.Connection = Depends(db)) -> dict[str, Any]:
        return inbox.get_email(conn, email_id)

    @app.post("/emails/{email_id}/analyze")
    async def analyze_email(email_id: str, conn: sqlite3.Connection = Depends(db)) -> dict[str, Any]:
        item, user = inbox.get_email(conn, email_id), _user(conn)
        async with llm_lock:
            ex = await extraction.analyze_email(client, settings, item, user)
        proposals = [
            actions.propose(
                conn,
                settings,
                "create_task",
                {
                    "title": t.title,
                    "due_date": t.deadline,
                    "priority": t.priority,
                    "description": f"From email '{item['subject']}' ({item['sender_name']})",
                    "source": f"email:{email_id}",
                },
                "extraction",
                email_id,
            )
            for t in ex.value.tasks
        ]
        return _store_analysis(conn, "emails", email_id, "email_analyzed", ex, proposals)

    @app.get("/transcripts")
    def transcripts(conn: sqlite3.Connection = Depends(db)) -> list[dict[str, Any]]:
        return inbox.list_transcripts(conn)

    @app.get("/transcripts/{transcript_id}")
    def transcript(transcript_id: str, conn: sqlite3.Connection = Depends(db)) -> dict[str, Any]:
        return inbox.get_transcript(conn, transcript_id)

    @app.post("/transcripts/{transcript_id}/analyze")
    async def analyze_transcript(transcript_id: str, conn: sqlite3.Connection = Depends(db)) -> dict[str, Any]:
        item = inbox.get_transcript(conn, transcript_id)
        async with llm_lock:
            ex = await extraction.analyze_transcript(client, settings, item)
        proposals = []
        for t in ex.value.action_items:
            owner_ids, _ = inbox.resolve_people(conn, [t.owner]) if t.owner else ([], [])
            proposals.append(
                actions.propose(
                    conn,
                    settings,
                    "create_task",
                    {
                        "title": t.title,
                        "due_date": t.deadline,
                        "priority": t.priority,
                        "owner": owner_ids[0] if owner_ids else t.owner,
                        "description": f"Action item from meeting '{item['title']}' ({item['meeting_date']})",
                        "source": f"meeting:{transcript_id}",
                    },
                    "extraction",
                    transcript_id,
                )
            )
        return _store_analysis(conn, "transcripts", transcript_id, "transcript_analyzed", ex, proposals)

    def _store_analysis(
        conn: sqlite3.Connection,
        table: str,
        item_id: str,
        event: str,
        ex: extraction.Extraction,
        proposals: list[PendingAction],
    ) -> dict[str, Any]:
        result = {
            "analysis": ex.value.model_dump(mode="json"),
            "warnings": ex.warnings,
            "attempts": ex.attempts,
            "latency_s": round(ex.latency_s, 1),
            "model": settings.ollama_model,
            "action_ids": [p.id for p in proposals],
        }
        with conn:
            inbox.save_analysis(conn, table, item_id, result)
            actions.audit(conn, event, None, item=item_id, items=len(proposals))
        return {**result, "actions": [p.model_dump(mode="json") for p in proposals]}

    # ---------------- tasks & calendar ----------------

    @app.get("/tasks")
    def list_tasks(
        status: str | None = None, open_only: bool = False, conn: sqlite3.Connection = Depends(db)
    ) -> list[dict[str, Any]]:
        return tasks.list_tasks(conn, status=status, open_only=open_only)

    @app.get("/events")
    def list_events(
        start: dt.date | None = None,
        end: dt.date | None = None,
        include_cancelled: bool = False,
        conn: sqlite3.Connection = Depends(db),
    ) -> list[dict[str, Any]]:
        start = start or settings.today()
        return calendar.list_events(conn, start, end or start + dt.timedelta(days=13), include_cancelled)

    @app.get("/calendar/conflicts")
    def conflicts(
        start: dt.date | None = None, end: dt.date | None = None, conn: sqlite3.Connection = Depends(db)
    ) -> list[dict[str, Any]]:
        start = start or settings.today()
        return calendar.find_conflicts(calendar.list_events(conn, start, end or start + dt.timedelta(days=13)))

    @app.post("/calendar/suggest-slots")
    def suggest_slots(req: SlotRequest, conn: sqlite3.Connection = Depends(db)) -> list[dict[str, Any]]:
        ids, unknown = inbox.resolve_people(conn, req.attendees)
        if unknown:
            raise AppError(f"unknown attendees: {', '.join(unknown)}")
        slots = calendar.suggest_slots(
            conn,
            duration=dt.timedelta(minutes=req.duration_minutes),
            attendees=sorted({settings.user_id, *ids}),
            earliest=max(req.earliest or settings.today(), settings.today()),
            days=req.days,
            workday_start=settings.workday_start,
            workday_end=settings.workday_end,
            limit=req.limit,
        )
        return [s.model_dump(mode="json") for s in slots]

    # ---------------- approvals ----------------

    @app.get("/actions")
    def list_actions(
        status: str | None = Query(None, pattern="^(pending|executed|rejected|failed|expired)$"),
        conn: sqlite3.Connection = Depends(db),
    ) -> list[PendingAction]:
        return actions.list_actions(conn, status)

    @app.post("/actions", status_code=201)
    def propose(req: ProposeRequest, conn: sqlite3.Connection = Depends(db)) -> PendingAction:
        return actions.propose(conn, settings, req.kind, req.payload, "manual")

    @app.get("/actions/{action_id}")
    def get_action(action_id: int, conn: sqlite3.Connection = Depends(db)) -> PendingAction:
        return actions.get_action(conn, action_id)

    @app.post("/actions/{action_id}/approve")
    def approve(action_id: int, conn: sqlite3.Connection = Depends(db)) -> PendingAction:
        return actions.approve(conn, settings, action_id)

    @app.post("/actions/{action_id}/reject")
    def reject(action_id: int, conn: sqlite3.Connection = Depends(db)) -> PendingAction:
        return actions.reject(conn, action_id)

    @app.post("/actions/{action_id}/revise")
    def revise(action_id: int, req: ReviseEventTime, conn: sqlite3.Connection = Depends(db)) -> PendingAction:
        return actions.revise_event_time(conn, settings, action_id, req.start_at, req.end_at)

    # ---------------- assistant ----------------

    @app.post("/assistant/chat")
    async def chat(req: ChatRequest) -> ChatResponse:
        return await app.state.assistant.chat(req.message, req.conversation_id)

    @app.get("/assistant/conversations/{conversation_id}")
    def conversation(conversation_id: str, conn: sqlite3.Connection = Depends(db)) -> list[dict[str, Any]]:
        return conversation_messages(conn, conversation_id)

    # ---------------- reports ----------------

    @app.get("/summary/daily")
    async def daily(
        date: dt.date | None = None, narrative: bool = False, conn: sqlite3.Connection = Depends(db)
    ) -> dict[str, Any]:
        day = date or settings.today()
        summary = reports.daily_summary(conn, day)
        already = conn.execute(
            "SELECT 1 FROM audit_log WHERE event = 'daily_summary' AND detail = ?",
            (f'{{"date": "{day.isoformat()}"}}',),
        ).fetchone()
        if not already:
            with conn:
                actions.audit(conn, "daily_summary", None, date=day.isoformat())
        if narrative:
            async with llm_lock:
                summary["narrative"] = await narrate_summary(client, settings, summary)
        return summary

    @app.get("/savings")
    def savings(conn: sqlite3.Connection = Depends(db)) -> dict[str, Any]:
        return reports.savings_estimate(conn, reports.load_assumptions(assumptions_path))

    @app.get("/audit")
    def audit_log(limit: int = Query(100, ge=1, le=1000), conn: sqlite3.Connection = Depends(db)) -> list[dict]:
        return [dict(r) for r in conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,))]

    def _user(conn: sqlite3.Connection) -> dict[str, Any]:
        return next(p for p in inbox.list_people(conn) if p["id"] == settings.user_id)

    return app


def main() -> None:
    import uvicorn

    s = get_settings()
    uvicorn.run(create_app(s), host=s.api_bind_host, port=s.api_bind_port, log_level="warning")
