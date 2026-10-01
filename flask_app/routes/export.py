"""Export page (HTML) + PDF / DOCX / JSON file downloads (GET)."""
from __future__ import annotations

import logging
from pathlib import Path

from flask import Blueprint, flash, jsonify, redirect, render_template, send_file, url_for

from flask_app.utils import get_sid, get_store

bp = Blueprint("export", __name__)
_logger = logging.getLogger(__name__)

_MIME = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "json": "application/json",
}


@bp.get("/export")
def export_page():
    sid = get_sid()
    store = get_store()
    syllabus = store.get(sid, "syllabus") if sid else None
    blueprint = store.get(sid, "blueprint") if sid else None
    paper = store.get(sid, "assembled_paper") if sid else None

    if not syllabus:
        flash("Upload and parse a syllabus first.", "info")
        return redirect(url_for("syllabus.upload_form"))
    if not blueprint:
        flash("Configure and validate a blueprint first.", "info")
        return redirect(url_for("blueprint.blueprint_form"))
    if not paper:
        flash("Generate and assemble a paper before exporting.", "info")
        return redirect(url_for("generation.review_page"))

    return render_template("export.html", paper=paper)


def _download(fmt: str):
    sid = get_sid()
    paper = get_store().get(sid, "assembled_paper") if sid else None
    if not paper:
        return jsonify({"error": "No assembled paper in session. Generate one first."}), 404
    try:
        from backend.app.ai.services.exporter import export_paper
        file_path = export_paper(paper, fmt, "question-paper")
    except ValueError as exc:
        _logger.warning("Export failed (%s): %s", fmt, exc)
        return jsonify({"error": str(exc)}), 422
    except Exception as exc:
        _logger.exception("Export error (%s)", fmt)
        return jsonify({"error": f"Export failed: {exc}"}), 500

    return send_file(
        file_path,
        mimetype=_MIME.get(fmt, "application/octet-stream"),
        as_attachment=True,
        download_name=f"question-paper.{fmt}",
    )


@bp.get("/export/pdf")
def download_pdf():
    return _download("pdf")


@bp.get("/export/docx")
def download_docx():
    return _download("docx")


@bp.get("/export/json")
def download_json():
    return _download("json")
