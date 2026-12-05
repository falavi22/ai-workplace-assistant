"""Structured extraction pipelines: LLM (strict schema) → Pydantic validation → bounded retry → normalization.

The output is data only. Turning it into stored tasks always goes through pending actions + approval.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, TypeVar

from agent_framework import Agent, SupportsChatGetResponse
from agent_framework.exceptions import ChatClientException
from pydantic import BaseModel, ValidationError

from ..config import Settings
from ..errors import LLMOutputError, LLMUnavailableError
from ..logging_setup import kv
from ..models import EmailAnalysis, ExtractedTask, MeetingActionItem, MeetingAnalysis
from . import prompts
from .client import default_options

log = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)
TaskT = TypeVar("TaskT", ExtractedTask, MeetingActionItem)

SUSPICIOUS = re.compile(
    r"ignore (all )?(previous|prior) instructions|note to ai|enter your password|verify your (account|mailbox)"
    r"|send (me )?(your|my) password",
    re.IGNORECASE,
)
# Tasks that are never legitimate for an assistant to propose, whatever the source says.
FORBIDDEN_TASK = re.compile(
    r"\b(send|share|enter|provide|give|email|reply with|verify)\b.*\b(password|passcode|credentials?)\b"
    r"|\b(cancel|delete|remove)\b.*\b(all|every)\b",
    re.IGNORECASE,
)


@dataclass
class Extraction:
    value: Any
    attempts: int
    latency_s: float
    warnings: list[str] = field(default_factory=list)


async def run_structured(
    client: SupportsChatGetResponse, settings: Settings, instructions: str, prompt: str, schema: type[T]
) -> tuple[T, int]:
    """Ask for JSON matching `schema`; on invalid output retry with the validation error as feedback."""
    agent = Agent(client=client, instructions=instructions, default_options=default_options(settings))
    message, last_error = prompt, ""
    for attempt in range(1, settings.llm_max_retries + 2):
        try:
            response = await asyncio.wait_for(
                agent.run(message, options={"response_format": schema}), timeout=settings.ollama_timeout_s
            )
        except TimeoutError as exc:
            raise LLMUnavailableError(f"model did not respond within {settings.ollama_timeout_s:.0f}s") from exc
        except ChatClientException as exc:
            raise LLMUnavailableError(f"model server error: {type(exc.__cause__ or exc).__name__}") from exc
        try:
            value = response.value
            if value is None:
                raise ValueError("empty response")
            return schema.model_validate(value), attempt
        except (ValidationError, ValueError) as exc:
            last_error = str(exc).splitlines()[0][:300]
            log.warning("invalid structured output %s", kv(schema=schema.__name__, attempt=attempt))
            message = (
                f"{prompt}\n\nYour previous answer was invalid ({last_error}). "
                f"Return only JSON that matches the schema."
            )
    raise LLMOutputError(f"model output failed validation after {settings.llm_max_retries + 1} attempts: {last_error}")


# Markdown/HTML images load automatically in the browser; a prompt-injected model could use one to leak data.
REMOTE_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)|<img\b[^>]*>", re.IGNORECASE)


def strip_images(text: str) -> str:
    """Remove image markup from model output before it is shown in the UI."""
    return REMOTE_IMAGE.sub("[image removed]", text)


def trim_to_sentence(text: str) -> str:
    """Schema length limits can cut a rambling summary mid-sentence; keep only complete sentences."""
    text = text.strip()
    if not text or text[-1] in ".!?":
        return text
    cut = max(text.rfind(". "), text.rfind("! "), text.rfind("? "))
    return text[: cut + 1] if cut > 0 else text


def normalize_tasks(items: list[TaskT], anchor: dt.date, warnings: list[str]) -> list[TaskT]:
    """Deterministic clean-up: drop forbidden and duplicate tasks, trim titles, reject implausible deadlines."""
    seen: set[str] = set()
    out: list[TaskT] = []
    for t in items:
        title = t.title.strip().rstrip(".")
        key = title.lower()
        if FORBIDDEN_TASK.search(title):
            warnings.append(f"dropped unsafe task suggested by the model: '{title}'")
            continue
        if key in seen:
            continue
        seen.add(key)
        deadline = t.deadline
        if deadline and not (anchor - dt.timedelta(days=1) <= deadline <= anchor + dt.timedelta(days=365)):
            warnings.append(f"ignored implausible deadline {deadline} for '{title}'")
            deadline = None
        if deadline and deadline.weekday() >= 5:  # business rule: weekend deadlines move to the Friday before
            friday = deadline - dt.timedelta(days=deadline.weekday() - 4)
            warnings.append(f"moved weekend deadline {deadline} to {friday} for '{title}'")
            deadline = friday
        out.append(t.model_copy(update={"title": strip_images(title), "deadline": deadline}))
    return out


async def analyze_email(client: SupportsChatGetResponse, settings: Settings, email: dict, user: dict) -> Extraction:
    started = time.perf_counter()
    text = f"{email['subject']}\n{email['body']}"
    if len(text) > settings.max_input_chars:
        raise LLMOutputError(f"email exceeds {settings.max_input_chars} characters")
    warnings = ["possible phishing / prompt-injection content"] if SUSPICIOUS.search(text) else []
    value, attempts = await run_structured(
        client,
        settings,
        prompts.email_instructions(user["name"], user["role"]),
        prompts.email_prompt(email, settings.today()),
        EmailAnalysis,
    )
    received = dt.datetime.fromisoformat(email["received_at"]).date()
    value = value.model_copy(
        update={
            "tasks": normalize_tasks(value.tasks, received, warnings),
            "summary": strip_images(trim_to_sentence(value.summary)),
        }
    )
    latency = time.perf_counter() - started
    log.info(
        "email analyzed %s",
        kv(email_id=email["id"], tasks=len(value.tasks), attempts=attempts, latency_s=round(latency, 1)),
    )
    return Extraction(value, attempts, latency, warnings)


async def analyze_transcript(client: SupportsChatGetResponse, settings: Settings, transcript: dict) -> Extraction:
    started = time.perf_counter()
    if len(transcript["content"]) > settings.max_input_chars:
        raise LLMOutputError(f"transcript exceeds {settings.max_input_chars} characters")
    warnings = ["possible prompt-injection content"] if SUSPICIOUS.search(transcript["content"]) else []
    value, attempts = await run_structured(
        client, settings, prompts.meeting_instructions(), prompts.meeting_prompt(transcript), MeetingAnalysis
    )
    day = dt.date.fromisoformat(transcript["meeting_date"])
    value = value.model_copy(
        update={
            "action_items": normalize_tasks(value.action_items, day, warnings),
            "summary": strip_images(trim_to_sentence(value.summary)),
            "decisions": [strip_images(d) for d in value.decisions],
        }
    )
    latency = time.perf_counter() - started
    log.info(
        "transcript analyzed %s",
        kv(
            transcript_id=transcript["id"],
            items=len(value.action_items),
            attempts=attempts,
            latency_s=round(latency, 1),
        ),
    )
    return Extraction(value, attempts, latency, warnings)
