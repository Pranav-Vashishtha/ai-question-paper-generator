"""Saved papers routes — list, view, download (PDF/DOCX/JSON), and delete."""
from __future__ import annotations

import logging
from typing import Any

from flask import (
    Blueprint,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
)

from backend.app.ai.services.exporter import export_paper
from backend.app.db.models import Paper as PaperRecord
from backend.app.db.session import SessionLocal
from flask_app.utils import get_owner_id, get_sid, get_store, validate_csrf

bp = Blueprint("saved_papers", __name__)
_logger = logging.getLogger(__name__)

_MIME = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "json": "application/json",
}
ALLOWED_FORMATS = {"pdf", "docx", "json"}


def _get_user_paper(paper_id: int, owner_id: str) -> PaperRecord | None:
    try:
        with SessionLocal() as db:
            return (
                db.query(PaperRecord)
                .filter(PaperRecord.id == paper_id, PaperRecord.owner_id == owner_id)
                .first()
            )
    except Exception:
        _logger.exception("Database error while fetching paper %s", paper_id)
        return None


@bp.get("/saved-papers")
def list_papers():
    """List all saved papers owned by the current browser session."""
    owner_id = get_owner_id()
    try:
        with SessionLocal() as db:
            records = (
                db.query(PaperRecord)
                .filter(PaperRecord.owner_id == owner_id)
                .order_by(PaperRecord.created_at.desc())
                .all()
            )
            papers = [
                {
                    "id": r.id,
                    "title": r.title,
                    "subject": r.subject,
                    "semester": r.semester,
                    "total_marks": r.total_marks,
                    "question_count": r.question_count,
                    "fallback_used": r.fallback_used,
                    "created_at": r.created_at,
                }
                for r in records
            ]
    except Exception:
        _logger.exception("Failed to load saved papers for owner %s", owner_id)
        papers = []

    return render_template("saved_papers.html", papers=papers)


@bp.get("/saved-papers/<int:paper_id>")
def view_paper(paper_id: int):
    """View details of a saved paper. Returns 404 for invalid or foreign ID."""
    owner_id = get_owner_id()
    paper = _get_user_paper(paper_id, owner_id)
    if not paper:
        return render_template("error.html", code=404, message="Paper not found or access denied."), 404

    payload = paper.payload or {}
    return render_template(
        "saved_paper_view.html",
        paper_id=paper.id,
        title=paper.title,
        subject=paper.subject,
        created_at=paper.created_at,
        fallback_used=paper.fallback_used,
        paper=payload,
    )


@bp.get("/saved-papers/<int:paper_id>/download/<fmt>")
def download_saved_paper(paper_id: int, fmt: str):
    """Download a saved paper as PDF, DOCX, or JSON. Reuses existing exporters."""
    fmt = fmt.lower().strip()
    if fmt not in ALLOWED_FORMATS:
        return render_template("error.html", code=404, message="Unsupported export format."), 404

    owner_id = get_owner_id()
    paper = _get_user_paper(paper_id, owner_id)
    if not paper:
        return render_template("error.html", code=404, message="Paper not found or access denied."), 404

    payload = paper.payload or {}
    try:
        file_path = export_paper(payload, fmt, f"paper-{paper_id}")
    except ValueError as exc:
        _logger.warning("Export validation failed for paper %s: %s", paper_id, exc)
        return jsonify({"error": str(exc)}), 422
    except Exception as exc:
        _logger.exception("Export failed for saved paper %s", paper_id)
        return jsonify({"error": f"Export failed: {exc}"}), 500

    filename = f"{paper.title or 'question-paper'}.{fmt}".replace(" ", "_")
    return send_file(
        file_path,
        mimetype=_MIME.get(fmt, "application/octet-stream"),
        as_attachment=True,
        download_name=filename,
    )


@bp.post("/saved-papers/<int:paper_id>/delete")
def delete_paper(paper_id: int):
    """Delete a saved paper. Requires valid CSRF token."""
    if not validate_csrf():
        return jsonify({"error": "Invalid or missing CSRF token."}), 403

    owner_id = get_owner_id()
    is_json = request.is_json or (request.headers.get("X-Requested-With") == "XMLHttpRequest")

    try:
        with SessionLocal() as db:
            paper = (
                db.query(PaperRecord)
                .filter(PaperRecord.id == paper_id, PaperRecord.owner_id == owner_id)
                .first()
            )
            if not paper:
                if is_json:
                    return jsonify({"error": "Paper not found or access denied."}), 404
                return render_template("error.html", code=404, message="Paper not found or access denied."), 404

            db.delete(paper)
            db.commit()
    except Exception as exc:
        _logger.exception("Failed to delete paper %s", paper_id)
        if is_json:
            return jsonify({"error": f"Failed to delete paper: {exc}"}), 500
        flash("Failed to delete paper.", "error")
        return redirect(url_for("saved_papers.list_papers"))

    if is_json:
        return jsonify({"status": "ok", "message": "Paper deleted successfully."})

    flash("Paper deleted successfully.", "success")
    return redirect(url_for("saved_papers.list_papers"))


@bp.post("/saved-papers/<int:paper_id>/load")
def load_paper_to_session(paper_id: int):
    """Load a saved paper back into the active browser session for review/export."""
    if not validate_csrf():
        return jsonify({"error": "Invalid or missing CSRF token."}), 403

    owner_id = get_owner_id()
    paper = _get_user_paper(paper_id, owner_id)
    if not paper:
        return jsonify({"error": "Paper not found or access denied."}), 404

    sid = get_sid()
    store = get_store()
    payload = paper.payload or {}

    updates = {
        "assembled_paper": payload,
        "fallback_used": paper.fallback_used,
    }
    if payload.get("syllabus"):
        updates["syllabus"] = payload["syllabus"]
        if payload["syllabus"].get("selected_unit_indexes"):
            updates["selected_units"] = payload["syllabus"]["selected_unit_indexes"]

    store.put_many(sid, updates)
    store.delete(sid, "export_artifacts_signature")

    return jsonify({
        "status": "ok",
        "redirect": url_for("generation.review_page"),
        "message": "Paper loaded into active session.",
    })

