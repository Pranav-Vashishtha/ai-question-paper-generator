"""Flask configuration — reads the same .env as the FastAPI backend."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
load_dotenv(_PROJECT_ROOT / ".env")

_secret = os.getenv("FLASK_SECRET_KEY", "").strip()
if not _secret:
    raise RuntimeError(
        "FLASK_SECRET_KEY is not set.\n"
        "Generate one and add it to .env:\n"
        "  python -c \"import secrets; print('FLASK_SECRET_KEY=' + secrets.token_hex(32))\""
    )


class FlaskConfig:
    # ── Flask core ────────────────────────────────────────────────────────────
    SECRET_KEY: str = _secret
    DEBUG: bool = os.getenv("FLASK_DEBUG", "false").lower() == "true"
    TESTING: bool = False

    # ── Upload limits ─────────────────────────────────────────────────────────
    MAX_CONTENT_LENGTH: int = 10 * 1024 * 1024  # 10 MB; Flask enforces this globally
    ALLOWED_EXTENSIONS: frozenset[str] = frozenset({"txt", "pdf", "docx"})
    UPLOAD_TEMP_DIR: Path = _PROJECT_ROOT / "data" / "uploads"

    # ── Session store configuration ───────────────────────────────────────────
    SESSION_STORE_BACKEND: str = os.getenv("SESSION_STORE_BACKEND", "db").lower().strip()
    SESSION_FILE_DIR: Path = _PROJECT_ROOT / "data" / "sessions"
    SESSION_TTL_SECONDS: int = 7200  # 2 hours

    # ── Flask signed-cookie settings ──────────────────────────────────────────
    SESSION_COOKIE_HTTPONLY: bool = True
    SESSION_COOKIE_SAMESITE: str = "Lax"
    # Set SESSION_COOKIE_SECURE=true (or FLASK_COOKIE_SECURE=true) when serving over HTTPS in production
    SESSION_COOKIE_SECURE: bool = (
        os.getenv("SESSION_COOKIE_SECURE", os.getenv("FLASK_COOKIE_SECURE", "false")).lower()
        in ("true", "1", "yes")
    )

    # ── LLM / database (same env vars as the FastAPI backend) ─────────────────
    LLM_PROVIDER: str = os.getenv("LLM_PROVIDER", "local")
    LLM_API_KEY: str = os.getenv("LLM_API_KEY", os.getenv("GROQ_API_KEY", ""))
    LLM_MODEL: str = os.getenv("LLM_MODEL", os.getenv("GROQ_MODEL", "local-fallback"))
    LLM_BASE_URL: str = os.getenv("LLM_BASE_URL", os.getenv("GROQ_BASE_URL", ""))
    LLM_MAX_RETRIES: int = int(os.getenv("LLM_MAX_RETRIES", "1"))
    LLM_TIMEOUT: float = float(os.getenv("LLM_TIMEOUT", "20.0"))
    LLM_MIN_INTERVAL: float = float(os.getenv("LLM_MIN_INTERVAL", "2.0"))
    LLM_TPM_LIMIT: int = int(os.getenv("LLM_TPM_LIMIT", "6000"))
    LLM_BATCH_SIZE: int = int(os.getenv("LLM_BATCH_SIZE", "4"))
    SYLLABUS_AI_PARSE: str = os.getenv("SYLLABUS_AI_PARSE", "0")
    _raw_db = os.getenv("DATABASE_URL", "sqlite:///./question_paper.db").strip()
    DATABASE_URL: str = ("postgresql://" + _raw_db[len("postgres://"):]) if _raw_db.startswith("postgres://") else _raw_db


class TestingConfig(FlaskConfig):
    """Used by the Flask test suite (Phase 5)."""
    SECRET_KEY: str = "test-secret-key-not-for-production"   # explicit, not random
    TESTING: bool = True
    DEBUG: bool = True
    SESSION_FILE_DIR: Path = _PROJECT_ROOT / "data" / "test_sessions"
    UPLOAD_TEMP_DIR: Path = _PROJECT_ROOT / "data" / "test_uploads"
    SESSION_COOKIE_SECURE: bool = False
    # Ensure tests always use local SQLite, never external database URL
    DATABASE_URL: str = os.getenv("TEST_DATABASE_URL", "sqlite:///./question_paper.db")
