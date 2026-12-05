"""Conversational assistant: Agent Framework agent + tools + human-in-the-loop approval mapped to pending actions.

Flow per chat turn:
1. Load the persisted AgentSession for the conversation (or create one).
2. If earlier approval requests of this conversation were decided (executed/rejected/expired) since the last
   turn, send the matching approval responses first; executed outcomes are passed to the tool via runtime
   kwargs so the model sees the real result. Undecided requests are expired (the user moved on).
3. Run the agent. Each new approval request becomes a validated pending action; nothing is executed.
4. Persist the session and the visible messages.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from collections import defaultdict
from pathlib import Path
from typing import Any

from agent_framework import Agent, AgentSession, Content, Message, SupportsChatGetResponse
from agent_framework.exceptions import ChatClientException

from ..config import Settings
from ..db import connection, now_iso
from ..errors import LLMUnavailableError, NotFoundError
from ..logging_setup import kv
from ..models import ChatResponse, PendingAction
from ..services import actions, inbox
from . import prompts
from .client import default_options
from .extraction import strip_images
from .tools import WRITE_TOOLS, build_tools, tool_call_to_action

log = logging.getLogger(__name__)

THINK_BLOCK = re.compile(r"<think>.*?</think>", re.DOTALL)
MAX_SESSION_CHARS = 30_000  # beyond this the 8k-token context would overflow; start a fresh session
CHANGE_INTENT = re.compile(
    r"\b(I will|I'll|I am going to|I'm going to|let me|proceeding to)\b[^.]*\b(cancel|create|add|schedule|"
    r"reschedule|move|update|mark|book|change)",
    re.IGNORECASE,
)
NUDGE = (
    "Call the appropriate change tool now (create_task, update_task, create_event, reschedule_event or "
    "cancel_event) with the details. The user will approve it separately."
)


def _tool_calls(result: Any) -> list[str]:
    return [c.name for m in result.messages for c in m.contents if c.type == "function_call" and c.name]


def _announces_change_without_tool(result: Any, tool_calls: list[str]) -> bool:
    return (
        not result.user_input_requests
        and not set(WRITE_TOOLS) & set(tool_calls)
        and bool(CHANGE_INTENT.search(result.text or ""))
    )


class Assistant:
    def __init__(
        self, settings: Settings, client: SupportsChatGetResponse, db_path: Path, lock: asyncio.Lock | None = None
    ):
        self.settings = settings
        self.client = client
        self.db_path = db_path
        self.tools = build_tools(db_path, settings)
        self._lock = lock or asyncio.Lock()  # one model call at a time: CPU inference does not parallelize

    def _agent(self, user: dict[str, Any]) -> Agent:
        s = self.settings
        return Agent(
            client=self.client,
            name="workplace_assistant",
            instructions=prompts.assistant_instructions(
                user["name"], user["role"], s.user_id, s.today(), f"{s.workday_start:%H:%M}", f"{s.workday_end:%H:%M}"
            ),
            tools=self.tools,
            default_options=default_options(s),
        )

    async def chat(self, message: str, conversation_id: str | None = None) -> ChatResponse:
        async with self._lock:
            return await self._chat(message, conversation_id)

    async def _chat(self, message: str, conversation_id: str | None) -> ChatResponse:
        started = time.perf_counter()
        notices: list[str] = []
        with connection(self.db_path) as conn:
            user = next(p for p in inbox.list_people(conn) if p["id"] == self.settings.user_id)
            session, conversation_id, is_new = self._load_session(conn, conversation_id, notices)
            responses, outcomes, to_expire, notified = self._approval_responses(conn, conversation_id)

        inputs: list[Message] = []
        if responses:
            inputs.append(Message("user", responses))
        inputs.append(Message("user", [message]))
        agent = self._agent(user)
        result = await self._run(agent, inputs, session, outcomes)
        tool_calls = _tool_calls(result)
        if _announces_change_without_tool(result, tool_calls):
            # Small models sometimes say "I will cancel it" and stop. One deterministic nudge, then accept.
            log.info("assistant nudge %s", kv(conversation=conversation_id[:8]))
            result = await self._run(agent, [Message("user", [NUDGE])], session, {})
            tool_calls += _tool_calls(result)
        with connection(self.db_path) as conn:
            for action_id in to_expire:
                actions.expire(conn, action_id, "not decided before the next message")
                notices.append(f"Proposal #{action_id} expired because a new message was sent before approval.")
            new_actions = [self._propose(conn, req, conversation_id) for req in result.user_input_requests]
            reply = strip_images(THINK_BLOCK.sub("", result.text or "")).strip()
            if new_actions:
                notices.append(f"{len(new_actions)} proposed change(s) need your approval before anything is modified.")
                if not reply:
                    reply = "I have prepared the following change(s) for your approval:\n" + "\n".join(
                        f"- #{a.id}: {a.summary}" for a in new_actions
                    )
            with conn:
                conn.executemany("UPDATE pending_actions SET agent_notified = 1 WHERE id = ?", [(i,) for i in notified])
                self._save(conn, conversation_id, session, is_new, message, reply)
        log.info(
            "assistant turn %s",
            kv(
                conversation=conversation_id[:8],
                tools=len(tool_calls),
                proposals=len(new_actions),
                latency_s=round(time.perf_counter() - started, 1),
            ),
        )
        return ChatResponse(
            conversation_id=conversation_id,
            reply=reply or "(no answer)",
            actions=new_actions,
            tool_calls=tool_calls,
            notices=notices,
        )

    # ---------------- helpers ----------------

    async def _run(self, agent: Agent, inputs: list[Message], session: AgentSession, outcomes: dict) -> Any:
        try:
            return await asyncio.wait_for(
                agent.run(inputs, session=session, function_invocation_kwargs={"outcomes": outcomes}),
                timeout=self.settings.ollama_timeout_s * 2,
            )
        except TimeoutError as exc:
            raise LLMUnavailableError("the assistant did not respond in time; please retry") from exc
        except ChatClientException as exc:
            raise LLMUnavailableError(f"model server error: {type(exc.__cause__ or exc).__name__}") from exc

    def _load_session(self, conn: Any, conversation_id: str | None, notices: list[str]):
        if conversation_id:
            row = conn.execute("SELECT session FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"conversation {conversation_id} not found")
            if len(row["session"]) > MAX_SESSION_CHARS:
                notices.append(
                    "The conversation got long; earlier context was cleared to stay within the model's context window."
                )
                self._expire_open(conn, conversation_id)
                return AgentSession(), conversation_id, False
            return AgentSession.from_dict(json.loads(row["session"])), conversation_id, False
        return AgentSession(), uuid.uuid4().hex, True

    def _expire_open(self, conn: Any, conversation_id: str) -> None:
        rows = conn.execute(
            "SELECT id, status FROM pending_actions WHERE origin = 'assistant' AND origin_ref = ? "
            "AND agent_notified = 0",
            (conversation_id,),
        ).fetchall()
        for r in rows:
            if r["status"] == "pending":
                actions.expire(conn, r["id"], "conversation context was reset")
        with conn:
            conn.execute(
                "UPDATE pending_actions SET agent_notified = 1 WHERE origin = 'assistant' AND origin_ref = ?",
                (conversation_id,),
            )

    def _approval_responses(self, conn: Any, conversation_id: str):
        """Build approval responses for earlier requests of this conversation."""
        rows = conn.execute(
            "SELECT id, status, agent_request, result FROM pending_actions WHERE origin = 'assistant' "
            "AND origin_ref = ? AND agent_notified = 0 AND agent_request IS NOT NULL ORDER BY id",
            (conversation_id,),
        ).fetchall()
        responses: list[Content] = []
        outcomes: dict[str, list[str]] = defaultdict(list)
        to_expire, notified = [], []
        for r in rows:
            request = Content.from_dict(json.loads(r["agent_request"]))
            approved = r["status"] == "executed"
            if r["status"] == "pending":
                to_expire.append(r["id"])
            if approved:
                result = json.loads(r["result"] or "{}")
                outcomes[request.function_call.name].append(
                    f"Approved by the user and executed (proposal #{r['id']}, result {json.dumps(result)})."
                )
            responses.append(request.to_function_approval_response(approved))
            notified.append(r["id"])
        return responses, dict(outcomes), to_expire, notified

    def _propose(self, conn: Any, request: Content, conversation_id: str) -> PendingAction:
        call = request.function_call
        args = call.arguments if isinstance(call.arguments, dict) else json.loads(call.arguments or "{}")
        try:
            kind, payload = tool_call_to_action(call.name, args, self.db_path)
        except ValueError:
            kind, payload = "create_task", {"title": None, "_invalid_tool": call.name}
        return actions.propose(
            conn, self.settings, kind, payload, "assistant", conversation_id, agent_request=request.to_dict()
        )

    def _save(
        self, conn: Any, conversation_id: str, session: AgentSession, is_new: bool, user_msg: str, reply: str
    ) -> None:
        data, ts = json.dumps(session.to_dict(), default=str), now_iso()
        if is_new:
            conn.execute(
                "INSERT INTO conversations (id, session, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (conversation_id, data, ts, ts),
            )
        else:
            conn.execute(
                "UPDATE conversations SET session = ?, updated_at = ? WHERE id = ?", (data, ts, conversation_id)
            )
        conn.executemany(
            "INSERT INTO conversation_messages (conversation_id, role, content, created_at) VALUES (?, ?, ?, ?)",
            [(conversation_id, "user", user_msg, ts), (conversation_id, "assistant", reply, ts)],
        )


def conversation_messages(conn: Any, conversation_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT role, content, created_at FROM conversation_messages WHERE conversation_id = ? ORDER BY id",
        (conversation_id,),
    )
    return [dict(r) for r in rows]


async def narrate_summary(client: SupportsChatGetResponse, settings: Settings, summary: dict[str, Any]) -> str:
    """Optional LLM briefing generated strictly from the deterministic summary JSON."""
    facts = {k: v for k, v in summary.items() if k != "text"}
    agent = Agent(
        client=client, instructions=prompts.narrative_instructions(), default_options=default_options(settings)
    )
    try:
        r = await asyncio.wait_for(agent.run(json.dumps(facts, default=str)), timeout=settings.ollama_timeout_s)
    except (TimeoutError, ChatClientException) as exc:
        raise LLMUnavailableError("model unavailable for the briefing") from exc
    return strip_images(r.text or "").strip()
