from __future__ import annotations

from fastapi import APIRouter

from backend.app.ai.services.syllabus_parser import parse_syllabus_text
from backend.app.schemas import SyllabusParseResult

router = APIRouter(prefix="/api/syllabus", tags=["syllabus"])


@router.post("/upload")
def upload_syllabus(payload: dict[str, str]) -> dict[str, str]:
    text = payload.get("syllabus_text", "")
    return {"status": "received", "length": str(len(text))}


@router.post("/parse", response_model=SyllabusParseResult)
def parse_syllabus(payload: dict[str, str]) -> SyllabusParseResult:
    text = payload.get("syllabus_text", "")
    subject = payload.get("subject", "")
    return parse_syllabus_text(text, subject)
