from __future__ import annotations

import json
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.app.db.models import Base, Question
from backend.app.db.session import SessionLocal, engine


def seed() -> None:
    Base.metadata.create_all(bind=engine)
    session = SessionLocal()
    question_bank_path = Path(__file__).resolve().parents[1] / "data" / "sample" / "question_bank.json"
    data = json.loads(question_bank_path.read_text(encoding="utf-8"))

    existing = session.query(Question).count()
    if existing == 0:
        for item in data:
            session.add(
                Question(
                    question_text=item["question_text"],
                    question_type=item["question_type"],
                    marks=item["marks"],
                    unit=item["unit"],
                    subject=item.get("subject", ""),
                    topic=item["topic"],
                    difficulty=item["difficulty"],
                    bloom_level=item["bloom_level"],
                    source=item["source"],
                    options=item.get("options"),
                    correct_answer=item.get("correct_answer"),
                    explanation=item.get("explanation"),
                    validation_status=item.get("validation_status", "valid"),
                    metadata_json=item.get("metadata", {}),
                )
            )
        session.commit()
    session.close()
    print(f"Seeded {len(data)} question-bank records.")


if __name__ == "__main__":
    seed()
