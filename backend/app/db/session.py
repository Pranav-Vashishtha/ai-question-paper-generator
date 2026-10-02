from __future__ import annotations

import json
from pathlib import Path
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from backend.app.config import settings
from backend.app.db.models import Base, Question, WorkflowSession

engine = create_engine(
    settings.DATABASE_URL,
    connect_args={"check_same_thread": False} if settings.DATABASE_URL.startswith("sqlite") else {},
    pool_pre_ping=True,
    pool_recycle=300,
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


DEFAULT_SEED_QUESTIONS: list[dict] = [
    {
        "question_text": "Explain the role of a process scheduler in an operating system.",
        "question_type": "SHORT_ANSWER",
        "marks": 5,
        "unit": "Unit 1",
        "subject": "Operating Systems",
        "topic": "Scheduling Algorithms",
        "difficulty": "MEDIUM",
        "bloom_level": "UNDERSTAND",
        "source": "seed",
        "options": None,
        "correct_answer": None,
        "explanation": "Answer should describe process ordering and CPU allocation.",
        "validation_status": "valid",
        "metadata_json": {"source": "seed"},
    },
    {
        "question_text": "What is the purpose of normalization in a database design?",
        "question_type": "SHORT_ANSWER",
        "marks": 5,
        "unit": "Unit 2",
        "subject": "Database Management Systems",
        "topic": "Normalization",
        "difficulty": "MEDIUM",
        "bloom_level": "UNDERSTAND",
        "source": "seed",
        "options": None,
        "correct_answer": None,
        "explanation": "Answer should mention reducing redundancy and anomalies.",
        "validation_status": "valid",
        "metadata_json": {"source": "seed"},
    },
]


def set_engine(new_engine) -> None:
    """Allow updating global engine and SessionLocal binding."""
    global engine, SessionLocal
    engine = new_engine
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine, future=True)


def seed_bank_if_empty(target_engine=None) -> int:
    """Populate default seed questions on a fresh database."""
    eng = target_engine or engine
    session_factory = sessionmaker(autocommit=False, autoflush=False, bind=eng, future=True)

    with session_factory() as session:
        count = session.query(Question).count()
        if count == 0:
            candidate_paths = [
                Path(__file__).resolve().parents[3] / "data" / "sample" / "question_bank.json",
                Path.cwd() / "data" / "sample" / "question_bank.json",
                Path(__file__).resolve().parents[2] / "data" / "sample" / "question_bank.json",
            ]
            raw_data = None
            for p in candidate_paths:
                if p.is_file():
                    try:
                        raw_data = json.loads(p.read_text(encoding="utf-8"))
                        if raw_data:
                            break
                    except Exception:
                        pass

            if raw_data:
                to_insert = [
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
                    for item in raw_data
                ]
            else:
                to_insert = [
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
                        metadata_json=item.get("metadata_json", {}),
                    )
                    for item in DEFAULT_SEED_QUESTIONS
                ]

            for q in to_insert:
                session.add(q)
            session.commit()
            return len(to_insert)
    return 0


def init_db(target_engine=None) -> None:
    eng = target_engine or engine
    Base.metadata.create_all(bind=eng)
    _migrate_and_tag_seeds(eng)
    seed_bank_if_empty(eng)

