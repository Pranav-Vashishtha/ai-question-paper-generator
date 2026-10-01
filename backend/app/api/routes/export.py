from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, JSONResponse

from backend.app.ai.services.exporter import export_paper
from backend.app.ai.services.paper_assembler import assemble_paper
from backend.app.db.models import Paper
from backend.app.db.session import SessionLocal
from backend.app.schemas import ExportRequest, PaperAssemblyRequest, PaperResponse

router = APIRouter(prefix="/api", tags=["export"])

def _export_or_422(payload: ExportRequest, export_format: str) -> str:
    try:
        return export_paper(payload.paper, export_format, payload.file_name)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/paper/assemble")
def assemble_paper_route(payload: PaperAssemblyRequest) -> PaperResponse:
    try:
        paper = assemble_paper(
            payload.questions,
            payload.blueprint,
            subject=payload.blueprint.subject,
            syllabus=payload.syllabus,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    session = SessionLocal()
    try:
        record = Paper(
            title=paper.title,
            subject=paper.subject,
            semester=paper.semester,
            total_marks=paper.total_marks,
            question_count=paper.required_question_count,
            payload=paper.model_dump(),
        )
        session.add(record)
        session.commit()
        session.refresh(record)
        paper.paper_id = str(record.id)
        record.payload = paper.model_dump()
        session.commit()
        return paper
    except Exception as exc:  # pragma: no cover - database failure
        session.rollback()
        raise HTTPException(status_code=500, detail="Could not store the assembled paper.") from exc
    finally:
        session.close()


@router.post("/paper/export/json")
def export_paper_json(payload: ExportRequest) -> JSONResponse:
    path = _export_or_422(payload, "json")
    return JSONResponse({"status": "ok", "format": "json", "file_name": payload.file_name, "path": path})


@router.post("/paper/export/pdf")
def export_paper_pdf(payload: ExportRequest) -> JSONResponse:
    path = _export_or_422(payload, "pdf")
    return JSONResponse({"status": "ok", "format": "pdf", "file_name": payload.file_name, "path": path})


@router.post("/paper/export/docx")
def export_paper_docx(payload: ExportRequest) -> JSONResponse:
    path = _export_or_422(payload, "docx")
    return JSONResponse({"status": "ok", "format": "docx", "file_name": payload.file_name, "path": path})


@router.post("/paper/download/pdf")
def download_paper_pdf(payload: ExportRequest) -> FileResponse:
    path = _export_or_422(payload, "pdf")
    return FileResponse(path, media_type="application/pdf", filename=f"{payload.file_name}.pdf")


@router.get("/paper/download/pdf")
def get_download_paper_pdf() -> FileResponse:
    path = Path("data").resolve() / "sample" / "question-paper.pdf"
    if not path.exists():
        raise HTTPException(status_code=404, detail="No PDF has been generated yet.")
    return FileResponse(
        str(path),
        media_type="application/pdf",
        filename="question-paper.pdf",
        headers={"Content-Disposition": 'attachment; filename="question-paper.pdf"'},
    )


@router.post("/paper/download/docx")
def download_paper_docx(payload: ExportRequest) -> FileResponse:
    path = _export_or_422(payload, "docx")
    return FileResponse(
        path,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        filename=f"{payload.file_name}.docx",
    )


@router.get("/paper/download/docx")
def get_download_paper_docx() -> FileResponse:
    path = Path("data").resolve() / "sample" / "question-paper.docx"
    if not path.exists():
        raise HTTPException(status_code=404, detail="No DOCX has been generated yet.")
    return FileResponse(
        str(path),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        filename="question-paper.docx",
        headers={"Content-Disposition": 'attachment; filename="question-paper.docx"'},
    )


@router.post("/paper/download/json")
def download_paper_json(payload: ExportRequest) -> FileResponse:
    path = _export_or_422(payload, "json")
    return FileResponse(path, media_type="application/json", filename=f"{payload.file_name}.json")


@router.get("/paper/download/json")
def get_download_paper_json() -> FileResponse:
    path = Path("data").resolve() / "sample" / "question-paper.json"
    if not path.exists():
        raise HTTPException(status_code=404, detail="No JSON has been generated yet.")
    return FileResponse(
        str(path),
        media_type="application/json",
        filename="question-paper.json",
        headers={"Content-Disposition": 'attachment; filename="question-paper.json"'},
    )


@router.get("/paper/{paper_id}/download/{export_format}")
def download_paper_by_id(paper_id: str, export_format: str) -> FileResponse:
    try:
        record_id = int(paper_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Paper not found.") from exc
    session = SessionLocal()
    try:
        record = session.get(Paper, record_id)
        if record is None:
            raise HTTPException(status_code=404, detail="Paper not found.")
        paper_dict = record.payload
    finally:
        session.close()

    try:
        path = export_paper(paper_dict, export_format, f"paper-{paper_id}")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    media_types = {
        "pdf": "application/pdf",
        "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "json": "application/json",
    }
    return FileResponse(
        path,
        media_type=media_types.get(export_format, "application/octet-stream"),
        filename=f"paper-{paper_id}.{export_format}",
        headers={"Content-Disposition": f'attachment; filename="paper-{paper_id}.{export_format}"'},
    )


@router.get("/paper/{paper_id}", response_model=PaperResponse)
def get_paper(paper_id: str) -> PaperResponse:
    try:
        record_id = int(paper_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Paper not found.") from exc
    session = SessionLocal()
    try:
        record = session.get(Paper, record_id)
        if record is None:
            raise HTTPException(status_code=404, detail="Paper not found.")
        return PaperResponse.model_validate(record.payload)
    finally:
        session.close()
