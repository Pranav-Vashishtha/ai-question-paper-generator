from __future__ import annotations

from pathlib import Path

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application configuration loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    LLM_PROVIDER: str = "local"
    LLM_API_KEY: str = Field(default="", validation_alias=AliasChoices("LLM_API_KEY", "GROQ_API_KEY"))
    LLM_MODEL: str = Field(default="local-fallback", validation_alias=AliasChoices("LLM_MODEL", "GROQ_MODEL"))
    LLM_BASE_URL: str = Field(default="", validation_alias=AliasChoices("LLM_BASE_URL", "GROQ_BASE_URL"))
    LLM_MAX_RETRIES: int = Field(default=1, validation_alias=AliasChoices("LLM_MAX_RETRIES"))
    LLM_TIMEOUT: float = Field(default=20.0, validation_alias=AliasChoices("LLM_TIMEOUT"))
    LLM_MIN_INTERVAL: float = Field(default=2.0, validation_alias=AliasChoices("LLM_MIN_INTERVAL"))
    LLM_TPM_LIMIT: int = Field(default=6000, validation_alias=AliasChoices("LLM_TPM_LIMIT"))
    LLM_BATCH_SIZE: int = Field(default=4, validation_alias=AliasChoices("LLM_BATCH_SIZE"))
    SYLLABUS_AI_PARSE: str = Field(default="0", validation_alias=AliasChoices("SYLLABUS_AI_PARSE"))
    DATABASE_URL: str = "sqlite:///./question_paper.db"
    PROJECT_ROOT: str = str(Path(__file__).resolve().parents[2])

    @field_validator("DATABASE_URL", mode="before")
    @classmethod
    def _normalize_database_url(cls, v: str) -> str:
        if isinstance(v, str):
            v = v.strip()
            if v.startswith("postgres://"):
                return "postgresql://" + v[len("postgres://"):]
        return v


settings = Settings()


def get_settings() -> Settings:
    return settings

