from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from backend.app.ai.services.blueprint_engine import validate_blueprint as validate_blueprint_data
from backend.app.schemas import BlueprintRequest, BlueprintValidationResult

router = APIRouter(prefix="/api/blueprint", tags=["blueprint"])


@router.post("/validate", response_model=BlueprintValidationResult)
def validate_blueprint(payload: dict[str, Any]) -> BlueprintValidationResult:
    blueprint = payload.get("blueprint", payload)
    syllabus = payload.get("syllabus")
    return validate_blueprint_data(blueprint, syllabus)


@router.post("/create")
def create_blueprint(payload: BlueprintRequest) -> dict[str, object]:
    validation = validate_blueprint_data(payload)
    if not validation.is_valid:
        raise HTTPException(status_code=422, detail={"errors": validation.errors, "details": validation.details})
    return {
        "status": "created",
        "subject": payload.subject,
        "total_marks": payload.total_marks,
        "number_of_questions": payload.number_of_questions,
        "blueprint": payload.model_dump(),
    }
