"""Settings from environment / .env. Secrets live ONLY in .env (git-ignored); see .env.example."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", env_file_encoding="utf-8", extra="ignore")

    mode: Literal["paper", "live"] = "paper"            # LIVE also needs a UI confirmation (Phase 5)
    database_url: str = f"sqlite:///{ROOT / 'data' / 'firm.db'}"
    redis_url: str = "redis://localhost:6379/0"
    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:3000"])
    sandbox_timeout_s: int = 120
    sandbox_mem_mb: int = 2048
    optimize_timeout_s: int = 900
    max_parallel_runs: int = 2
    default_data_source: Literal["sample", "csv", "yahoo", "fyers"] = "sample"
    fyers_app_id: str = ""
    fyers_access_token: str = ""
    anthropic_api_key: str = ""                          # research agent (optional)
    claude_model: str = "claude-sonnet-5-5"              # owner chose a cheaper model; claude-haiku-5-5 is cheaper still
    replay_step_seconds: float = 2.0
    reconcile_interval_s: float = 60.0                  # wall-clock reconcile, also when the agents are paused
    telegram_bot_token: str = ""                        # Phase 4: approve / reject from your phone
    telegram_chat_id: str = ""
    telegram_allowed_user_ids: list[int] = Field(default_factory=list)   # empty = only the chat id itself
    telegram_notify_fills: bool = False


@lru_cache(maxsize=1)
def settings() -> Settings:
    return Settings()
