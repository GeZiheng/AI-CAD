"""Runtime configuration for the AI CAD MCP server and CLI."""

from __future__ import annotations

from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

_DEFAULT_DATA_DIR = Path(__file__).resolve().parents[1] / "data"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="AI_CAD_",
        extra="ignore",
    )

    data_dir: Path = Field(
        default=_DEFAULT_DATA_DIR,
        validation_alias=AliasChoices("AI_CAD_DATA_DIR", "DATA_DIR"),
    )
    sandbox_timeout_sec: float = Field(
        default=15.0,
        validation_alias=AliasChoices("AI_CAD_SANDBOX_TIMEOUT_SEC", "SANDBOX_TIMEOUT_SEC"),
    )
    sandbox_memory_mb: int = Field(
        default=1024,
        validation_alias=AliasChoices("AI_CAD_SANDBOX_MEMORY_MB", "SANDBOX_MEMORY_MB"),
    )
    step_schema: str = Field(
        default="AP242",
        validation_alias=AliasChoices("AI_CAD_STEP_SCHEMA", "STEP_SCHEMA"),
    )
