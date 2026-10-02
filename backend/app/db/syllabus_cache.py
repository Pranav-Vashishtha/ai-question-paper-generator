from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from sqlalchemy.orm import sessionmaker

from backend.app.db.models import SyllabusParseCache
from backend.app.db.session import engine

logger = logging.getLogger(__name__)


def get_cached_syllabus(text_hash: str) -> tuple[dict, str] | None:
    """Retrieve cached syllabus parse if key exists and has not expired."""
    try:
        session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine, future=True)
        now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
        with session_factory() as db:
            row = (
                db.query(SyllabusParseCache)
                .filter(
                    SyllabusParseCache.key == text_hash,
                    SyllabusParseCache.expires_at > now_utc,
                )
                .first()
            )
            if row and row.parse_result:
                return dict(row.parse_result), str(row.parse_method or "cache")
    except Exception as exc:
        logger.warning("Cache lookup error for key %s: %s", text_hash, exc)
    return None


def set_cached_syllabus(
    text_hash: str,
    subject: str,
    parse_result: dict,
    parse_method: str = "llm",
    ttl_days: int = 30,
) -> None:
    """Store or update cached syllabus parse with TTL."""
    try:
        session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine, future=True)
        now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
        expires_at = now_utc + timedelta(days=ttl_days)
        with session_factory() as db:
            existing = (
                db.query(SyllabusParseCache)
                .filter(SyllabusParseCache.key == text_hash)
                .first()
            )
            if existing:
                existing.subject = subject
                existing.parse_result = parse_result
                existing.parse_method = parse_method
                existing.expires_at = expires_at
            else:
                entry = SyllabusParseCache(
                    key=text_hash,
                    subject=subject,
                    parse_result=parse_result,
                    parse_method=parse_method,
                    created_at=now_utc,
                    expires_at=expires_at,
                )
                db.add(entry)
            db.commit()
    except Exception as exc:
        logger.warning("Failed to cache syllabus parse (key=%s): %s", text_hash, exc)


def cleanup_expired_syllabus_cache() -> int:
    """Delete expired cache entries."""
    try:
        session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine, future=True)
        now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
        with session_factory() as db:
            deleted = (
                db.query(SyllabusParseCache)
                .filter(SyllabusParseCache.expires_at <= now_utc)
                .delete()
            )
            db.commit()
            return int(deleted or 0)
    except Exception as exc:
        logger.warning("Failed to cleanup expired syllabus cache: %s", exc)
        return 0
