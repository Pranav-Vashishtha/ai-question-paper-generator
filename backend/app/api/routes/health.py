from __future__ import annotations

from fastapi import APIRouter

from backend.app.schemas import HealthResponse

router = APIRouter(prefix="", tags=["health"])


@router.get("/health", response_model=HealthResponse)
def get_health() -> HealthResponse:
    return HealthResponse(status="ok", service="question-paper-generator")
