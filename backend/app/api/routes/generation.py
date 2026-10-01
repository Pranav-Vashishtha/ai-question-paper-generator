from __future__ import annotations

from fastapi import APIRouter, HTTPException

from backend.app.ai.hybrid_engine import generate_question_batch
from backend.app.ai.validators import validate_question
from backend.app.schemas import QuestionGenerationRequest, QuestionModel

router = APIRouter(prefix="/api", tags=["generation"])


@router.post("/questions/generate")
def generate_questions(payload: QuestionGenerationRequest) -> dict[str, object]:
    try:
        questions = generate_question_batch(payload)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"status": "generated", "questions": [q.model_dump() for q in questions]}


@router.post("/questions/validate")
def validate_questions(payload: dict[str, object]) -> dict[str, object]:
    question_list = payload.get("questions", [])
    validated = []
    all_valid = True
    for item in question_list:
        question = QuestionModel.model_validate(item)
        result = validate_question(question)
        question.validation_status = "valid" if result.is_valid else "invalid"
        all_valid = all_valid and result.is_valid
        validated.append({
            **question.model_dump(),
            "valid": result.is_valid,
            "issues": [issue.model_dump() for issue in result.issues],
        })
    return {
        "status": "validated" if all_valid else "invalid",
        "is_valid": all_valid,
        "questions": validated,
    }
