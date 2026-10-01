from __future__ import annotations

from fastapi import FastAPI
from contextlib import asynccontextmanager

from backend.app.api.routes import blueprint, export, generation, health, questions, syllabus
from backend.app.db.session import init_db


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield

app = FastAPI(
    title="Question Paper Generator",
    version="1.0.0",
    description="AI-assisted question paper generation using deterministic rules, retrieval and LLM fallback.",
    lifespan=lifespan,
)

app.include_router(health.router)
app.include_router(syllabus.router)
app.include_router(blueprint.router)
app.include_router(generation.router)
app.include_router(questions.router)
app.include_router(export.router)


@app.get("/")
def root() -> dict[str, str]:
    return {"message": "Question Paper Generator API is running."}
