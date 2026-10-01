from __future__ import annotations

import json
from pathlib import Path
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from backend.app.config import settings
from backend.app.db.models import Base, Question

engine = create_engine(
    settings.DATABASE_URL,
    connect_args={"check_same_thread": False} if settings.DATABASE_URL.startswith("sqlite") else {},
    pool_pre_ping=True,
    future=True,
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine, future=True)


def _migrate_and_tag_seeds(target_engine=None) -> None:
    """Idempotently add missing columns across SQLite and PostgreSQL."""
    eng = target_engine or engine
    inspector = inspect(eng)
    table_names = inspector.get_table_names()

    with eng.begin() as conn:
        if "questions" in table_names:
            cols = {col["name"] for col in inspector.get_columns("questions")}
            if "subject" not in cols:
                conn.execute(text("ALTER TABLE questions ADD COLUMN subject VARCHAR(255) DEFAULT ''"))
            if "owner_id" not in cols:
                conn.execute(text("ALTER TABLE questions ADD COLUMN owner_id VARCHAR(64) DEFAULT NULL"))

            conn.execute(
                text(
                    "UPDATE questions SET subject = 'Operating Systems' "
                    "WHERE (subject IS NULL OR subject = '') AND (topic LIKE '%Scheduling%' OR question_text LIKE '%scheduler%')"
                )
            )
            conn.execute(
                text(
                    "UPDATE questions SET subject = 'Database Management Systems' "
                    "WHERE (subject IS NULL OR subject = '') AND (topic LIKE '%Normalization%' OR question_text LIKE '%database%')"
                )
            )

        if "papers" in table_names:
            pcols = {col["name"] for col in inspector.get_columns("papers")}
            if "fallback_used" not in pcols:
                conn.execute(text("ALTER TABLE papers ADD COLUMN fallback_used BOOLEAN DEFAULT FALSE"))
            if "owner_id" not in pcols:
                conn.execute(text("ALTER TABLE papers ADD COLUMN owner_id VARCHAR(64) DEFAULT NULL"))


def seed_bank_if_empty(target_engine=None) -> int:
    """Populate default seed questions on a fresh database."""
    eng = target_engine or engine
    session_factory = sessionmaker(autocommit=False, autoflush=False, bind=eng, future=True)

    with session_factory() as session:
        count = session.query(Question).count()
        if count == 0:
            question_bank_path = Path(__file__).resolve().parents[3] / "data" / "sample" / "question_bank.json"
            if not question_bank_path.exists():
                question_bank_path = Path("data/sample/question_bank.json")
            if question_bank_path.exists():
                data = json.loads(question_bank_path.read_text(encoding="utf-8"))
                for item in data:
                    session.add(
                        Question(
                            question_text=item["question_text"],
                            question_type=item["question_type"],
                            marks=item["marks"],
                            unit=item.get("unit", ""),
                            subject=item.get("subject", ""),
                            topic=item.get("topic", ""),
                            difficulty=item.get("difficulty", "MEDIUM"),
                            bloom_level=item.get("bloom_level", "UNDERSTAND"),
                            source=item.get("source", "seed"),
                            options=item.get("options"),
                            correct_answer=item.get("correct_answer"),
                            explanation=item.get("explanation"),
                            validation_status=item.get("validation_status", "valid"),
                            metadata_json=item.get("metadata", {}),
                        )
                    )
                session.commit()
                return len(data)
    return 0


def init_db(target_engine=None) -> None:
    eng = target_engine or engine
    Base.metadata.create_all(bind=eng)
    _migrate_and_tag_seeds(eng)
    seed_bank_if_empty(eng)
