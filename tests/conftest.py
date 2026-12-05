from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
from agent_framework import BaseChatClient, ChatResponse, Content, FunctionInvocationLayer, Message

from workplace_assistant.config import REPO_ROOT, Settings
from workplace_assistant.db import connect, init_and_seed

ScriptItem = Message | Callable[[Sequence[Message]], Message]


class FakeChatClient(FunctionInvocationLayer, BaseChatClient):
    """Deterministic chat client: replays scripted assistant messages and records every request."""

    def __init__(self, script: list[ScriptItem] | None = None):
        super().__init__()
        self.script: list[ScriptItem] = list(script or [])
        self.requests: list[list[Message]] = []

    def push(self, *items: ScriptItem) -> None:
        self.script.extend(items)

    def _inner_get_response(self, *, messages, stream, options, **kwargs):
        async def respond() -> ChatResponse:
            self.requests.append(list(messages))
            if not self.script:
                raise AssertionError("FakeChatClient script exhausted")
            item = self.script.pop(0)
            msg = item(messages) if callable(item) else item
            return ChatResponse(messages=[msg])

        return respond()


def text(value: str | dict) -> Message:
    return Message("assistant", [value if isinstance(value, str) else json.dumps(value)])


def call(name: str, call_id: str = "call-1", **arguments: Any) -> Message:
    return Message("assistant", [Content.from_function_call(call_id=call_id, name=name, arguments=arguments)])


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        db_path=tmp_path / "test.db",
        data_dir=REPO_ROOT / "data",
        app_today=dt.date(2026, 12, 7),
        ollama_host="http://127.0.0.1:9",  # nothing listens here: tests never reach a real model
        llm_max_retries=1,
        ollama_timeout_s=10,
    )


@pytest.fixture
def conn(settings: Settings):
    init_and_seed(settings.db_path, settings.data_dir)
    c = connect(settings.db_path)
    yield c
    c.close()


@pytest.fixture
def fake() -> FakeChatClient:
    return FakeChatClient()


def counts(c) -> dict[str, int]:
    return {t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("tasks", "events")} | {
        "confirmed_events": c.execute("SELECT COUNT(*) FROM events WHERE status='confirmed'").fetchone()[0],
        "task_fingerprint": hash(tuple(tuple(r) for r in c.execute("SELECT * FROM tasks ORDER BY id"))),
        "event_fingerprint": hash(tuple(tuple(r) for r in c.execute("SELECT * FROM events ORDER BY id"))),
    }
