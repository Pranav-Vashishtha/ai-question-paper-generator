from __future__ import annotations

from fastapi import APIRouter
from sqlalchemy import or_

from backend.app.db.models import Question as QuestionRecord
from backend.app.db.session import SessionLocal
from backend.app.schemas import QuestionModel

router = APIRouter(prefix="/api", tags=["questions"])


@router.get("/questions")
def list_questions() -> list[QuestionModel]:
    with SessionLocal() as session:
        records = session.query(QuestionRecord).order_by(QuestionRecord.created_at.desc()).all()
        return [_to_question_model(record) for record in records]


@router.post("/questions/search")
def search_questions(payload: dict[str, object]) -> list[QuestionModel]:
    keyword = str(payload.get("keyword", "")).strip()
    unit_filter = str(payload.get("unit", "")).strip()
    subject_filter = str(payload.get("subject", "")).strip()

    with SessionLocal() as session:
        query = session.query(QuestionRecord)
        if subject_filter:
            query = query.filter(QuestionRecord.subject.ilike(f"%{subject_filter}%"))
        if keyword:
            pattern = f"%{keyword}%"
            query = query.filter(or_(
                QuestionRecord.question_text.ilike(pattern),
                QuestionRecord.topic.ilike(pattern),
            ))
        if unit_filter:
            query = query.filter(QuestionRecord.unit == unit_filter)
        records = query.order_by(QuestionRecord.created_at.desc()).all()
        return [_to_question_model(record) for record in records]


def _to_question_model(record: QuestionRecord) -> QuestionModel:
    return QuestionModel(
        id=str(record.id),
        question_text=record.question_text,
        question_type=record.question_type,
        marks=record.marks,
        unit=record.unit,
        topic=record.topic,
        subject=record.subject or "",
        owner_id=record.owner_id,
        difficulty=record.difficulty,
        bloom_level=record.bloom_level,
        source=record.source,
        options=record.options or None,
        correct_answer=record.correct_answer or None,
        explanation=record.explanation or None,
        validation_status=record.validation_status,
        metadata=record.metadata_json or {},
    )
