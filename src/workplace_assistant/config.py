"""Environment-driven configuration. All settings are validated at startup."""

from __future__ import annotations

import datetime as dt
import os
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, Field, field_validator

PACKAGE_DIR = Path(__file__).resolve().parent
REPO_ROOT = PACKAGE_DIR.parent.parent


class Settings(BaseModel):
    # LLM
    ollama_host: str = "http://localhost:11434"
    ollama_model: str = "qwen3:4b-instruct"
    ollama_num_ctx: int = Field(8192, ge=2048, le=131072)
    ollama_timeout_s: float = Field(240.0, gt=0)
    llm_temperature: float = Field(0.1, ge=0, le=2)
    llm_seed: int = 42
    llm_max_retries: int = Field(2, ge=0, le=5)

    # Data
    db_path: Path = REPO_ROOT / "var" / "app.db"
    data_dir: Path = REPO_ROOT / "data"
    seed_on_startup: bool = True
    app_today: dt.date | None = dt.date(2026, 12, 7)  # fixed "today" for reproducible demos; empty = real date

    # Business rules
    user_id: str = "alex"  # the assistant's user (a person id from data/people.json)
    workday_start: dt.time = dt.time(9, 0)
    workday_end: dt.time = dt.time(17, 0)
    max_input_chars: int = Field(12000, ge=500)

    # Service
    api_bind_host: str = "127.0.0.1"
    api_bind_port: int = Field(8600, ge=1, le=65535)
    ui_bind_host: str = "127.0.0.1"
    ui_bind_port: int = Field(8601, ge=1, le=65535)
    api_url: str = "http://127.0.0.1:8600"
    log_level: str = "INFO"

    @field_validator("app_today", mode="before")
    @classmethod
    def _empty_today(cls, v: object) -> object:
        return None if v in ("", "none", "None") else v

    @field_validator("log_level")
    @classmethod
    def _level(cls, v: str) -> str:
        v = v.upper()
        if v not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
            raise ValueError("LOG_LEVEL must be DEBUG, INFO, WARNING or ERROR")
        return v

    def today(self) -> dt.date:
        return self.app_today or dt.date.today()


def load_settings(env: dict[str, str] | None = None) -> Settings:
    """Build settings from environment variables named like the fields, upper-cased."""
    env = os.environ if env is None else env
    values = {name: env[name.upper()] for name in Settings.model_fields if name.upper() in env}
    return Settings(**values)


@lru_cache
def get_settings() -> Settings:
    return load_settings()
