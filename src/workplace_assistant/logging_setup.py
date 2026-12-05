"""Structured, content-free logging (key=value). Never log email/transcript text."""

from __future__ import annotations

import logging
import sys


def configure_logging(level: str = "INFO") -> None:
    root = logging.getLogger()
    if getattr(root, "_wa_configured", False):
        root.setLevel(level)
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(asctime)s level=%(levelname)s logger=%(name)s %(message)s"))
    root.handlers[:] = [handler]
    root.setLevel(level)
    # Third-party loggers are noisy at INFO and may include payloads.
    for noisy in ("httpx", "httpcore", "agent_framework", "ollama"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    root._wa_configured = True  # type: ignore[attr-defined]


def kv(**fields: object) -> str:
    """Format fields as key=value pairs for log messages."""
    return " ".join(f"{k}={v}" for k, v in fields.items())
