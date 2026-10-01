from __future__ import annotations

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.app.config import settings
from backend.app.db.models import Base

engine = create_engine(
    settings.DATABASE_URL,
    connect_args={"check_same_thread": False} if settings.DATABASE_URL.startswith("sqlite") else {},
    future=True,
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine, future=True)


def _migrate_and_tag_seeds(target_engine=None) -> None:
    eng = target_engine or engine
    with eng.begin() as conn:
        res = conn.exec_driver_sql("PRAGMA table_info(questions);")
        cols = {row[1] for row in res.fetchall()}
        if cols:
            if "subject" not in cols:
                conn.exec_driver_sql("ALTER TABLE questions ADD COLUMN subject VARCHAR(255) DEFAULT '';")
            if "owner_id" not in cols:
                conn.exec_driver_sql("ALTER TABLE questions ADD COLUMN owner_id VARCHAR(64) DEFAULT NULL;")

            conn.exec_driver_sql(
                "UPDATE questions SET subject = 'Operating Systems' "
                "WHERE (subject IS NULL OR subject = '') AND (topic LIKE '%Scheduling%' OR question_text LIKE '%scheduler%');"
            )
            conn.exec_driver_sql(
                "UPDATE questions SET subject = 'Database Management Systems' "
                "WHERE (subject IS NULL OR subject = '') AND (topic LIKE '%Normalization%' OR question_text LIKE '%database%');"
            )

        res_p = conn.exec_driver_sql("PRAGMA table_info(papers);")
        pcols = {row[1] for row in res_p.fetchall()}
        if pcols:
            if "fallback_used" not in pcols:
                conn.exec_driver_sql("ALTER TABLE papers ADD COLUMN fallback_used BOOLEAN DEFAULT 0;")
            if "owner_id" not in pcols:
                conn.exec_driver_sql("ALTER TABLE papers ADD COLUMN owner_id VARCHAR(64) DEFAULT NULL;")


def init_db(target_engine=None) -> None:
    eng = target_engine or engine
    Base.metadata.create_all(bind=eng)
    _migrate_and_tag_seeds(eng)
