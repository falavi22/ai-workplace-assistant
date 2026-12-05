"""The single place where the LLM chat client is created (see REASONING.md)."""

from __future__ import annotations

from typing import Any

import httpx
from agent_framework.ollama import OllamaChatClient
from ollama import AsyncClient

from ..config import Settings


def make_chat_client(settings: Settings) -> OllamaChatClient:
    return OllamaChatClient(
        model=settings.ollama_model,
        client=AsyncClient(host=settings.ollama_host, timeout=settings.ollama_timeout_s),
    )


def default_options(settings: Settings) -> dict[str, Any]:
    """Per-request model options: explicit context size, low temperature, fixed seed, no 'thinking' tokens."""
    return {
        "num_ctx": settings.ollama_num_ctx,
        "temperature": settings.llm_temperature,
        "seed": settings.llm_seed,
        "think": False,
    }


def ollama_status(settings: Settings, timeout: float = 3.0) -> dict[str, Any]:
    """Health information: is Ollama reachable and is the configured model pulled?"""
    try:
        r = httpx.get(f"{settings.ollama_host.rstrip('/')}/api/tags", timeout=timeout)
        r.raise_for_status()
        names = {m["name"] for m in r.json().get("models", [])}
        wanted = settings.ollama_model if ":" in settings.ollama_model else f"{settings.ollama_model}:latest"
        return {"reachable": True, "model": settings.ollama_model, "model_available": wanted in names}
    except (httpx.HTTPError, ValueError) as exc:
        return {
            "reachable": False,
            "model": settings.ollama_model,
            "model_available": False,
            "error": type(exc).__name__,
        }
