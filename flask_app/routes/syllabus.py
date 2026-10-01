"""Syllabus routes — Phase 3: templates + SID-validated upload path."""
from __future__ import annotations

import logging
import re
import shutil
from pathlib import Path

from flask import (Blueprint, current_app, flash, redirect,
                   render_template, request, url_for)
from werkzeug.utils import secure_filename

from backend.app.ai.services.syllabus_parser import parse_syllabus_text
from flask_app.utils import allowed_file, get_sid, get_store

bp = Blueprint("syllabus", __name__)
_logger = logging.getLogger(__name__)

_HEX_RE = re.compile(r"^[0-9a-fA-F]{1,64}$")


def _valid_sid(sid: str) -> bool:
    return bool(sid and _HEX_RE.match(sid))


def _extract_text(path: Path) -> str:
    name = path.name.lower()
    if name.endswith(".pdf"):
        try:
            from pypdf import PdfReader
            reader = PdfReader(str(path))
            return "\n".join(page.extract_text() or "" for page in reader.pages)
        except Exception as exc:
            _logger.warning("pypdf failed (%s); using bytes fallback", exc)
            return path.read_bytes().decode("utf-8", errors="ignore")
    if name.endswith(".docx"):
        try:
            from docx import Document
            doc = Document(str(path))
            return "\n".join(p.text for p in doc.paragraphs)
        except Exception as exc:
            _logger.warning("python-docx failed (%s); using bytes fallback", exc)
            return path.read_bytes().decode("utf-8", errors="ignore")
    return path.read_bytes().decode("utf-8", errors="ignore")


@bp.get("/upload")
def upload_form():
    sid = get_sid()
    store = get_store()
    syllabus = store.get(sid, "syllabus") if sid else None
    return render_template("syllabus_upload.html",
                           subject=(syllabus or {}).get("subject", ""),
                           syllabus=syllabus)


@bp.post("/upload")
def upload():
    from flask_app.utils import validate_csrf
    if not validate_csrf():
        flash("Invalid or missing CSRF token.", "error")
        return redirect(url_for("syllabus.upload_form")), 403

    sid = get_sid()

    # ── SID must be hex before using as a path component ─────────────────────
    if not _valid_sid(sid):
        flash("Invalid session. Refresh and try again.", "error")
        return redirect(url_for("syllabus.upload_form"))

    if "file" not in request.files:
        flash("No file in request.", "error")
        return redirect(url_for("syllabus.upload_form"))

    upload_file = request.files["file"]
    if not upload_file.filename:
        flash("No file selected.", "error")
        return redirect(url_for("syllabus.upload_form"))

    if not allowed_file(upload_file.filename):
        allowed = ", ".join(sorted(current_app.config["ALLOWED_EXTENSIONS"]))
        flash(f"Unsupported file type. Allowed: {allowed}", "error")
        return redirect(url_for("syllabus.upload_form"))

    filename = secure_filename(upload_file.filename)
    upload_dir: Path = current_app.config["UPLOAD_TEMP_DIR"] / sid  # validated hex — no traversal
    upload_dir.mkdir(parents=True, exist_ok=True)
    temp_path = upload_dir / filename
    text = ""

    try:
        upload_file.save(temp_path)
        _logger.info("Upload saved: session=%s file=%s size=%d",
                     sid, filename, temp_path.stat().st_size)
        text = _extract_text(temp_path)
    except OSError as exc:
        _logger.exception("Upload save/read failed")
        flash(f"Could not read uploaded file: {exc}", "error")
        return redirect(url_for("syllabus.upload_form"))
    finally:
        # Delete temp file and session upload dir — always, even on parse failure
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
        try:
            shutil.rmtree(upload_dir, ignore_errors=True)
        except OSError:
            pass

    if not text.strip():
        flash("Uploaded file is empty or unreadable.", "error")
        return redirect(url_for("syllabus.upload_form"))

    subject = (request.form.get("subject") or "").strip()
    try:
        result = parse_syllabus_text(text, subject)
    except Exception as exc:
        _logger.exception("Syllabus parse failed")
        flash(f"Parsing failed: {exc}", "error")
        return redirect(url_for("syllabus.upload_form"))

    store = get_store()
    store.delete(sid, "blueprint", "blueprint_draft", "generated_questions",
                 "assembled_paper", "export_artifacts_signature", "selected_units")
    store.put(sid, "syllabus", result.model_dump())
    _logger.info("Parsed: session=%s units=%d topics=%d", sid, len(result.units), len(result.topics))

    n_topics = sum(len(u.topics) for u in result.units)
    flash(f"Syllabus parsed: {len(result.units)} unit(s), {n_topics} topic(s).", "success")
    return redirect(url_for("syllabus.upload_preview"))


@bp.get("/upload/preview")
def upload_preview():
    sid = get_sid()
    store = get_store()
    syllabus = store.get(sid, "syllabus") if sid else None
    if not syllabus:
        flash("No syllabus in session. Upload a file first.", "info")
        return redirect(url_for("syllabus.upload_form"))
    selected_units = store.get(sid, "selected_units")
    return render_template("syllabus_preview.html",
                           syllabus=syllabus,
                           selected_units=selected_units,
                           has_blueprint=bool(store.get(sid, "blueprint")))


@bp.post("/upload/select-units")
def select_units():
    """Validate unit selection, update session, reset downstream artifacts if changed, and continue."""
    from flask_app.utils import validate_csrf
    if not validate_csrf():
        flash("Invalid or missing CSRF token.", "error")
        return redirect(url_for("syllabus.upload_preview"))

    sid = get_sid()
    store = get_store()
    syllabus = store.get(sid, "syllabus") if sid else None
    if not syllabus:
        flash("No syllabus in session. Upload a file first.", "info")
        return redirect(url_for("syllabus.upload_form"))

    raw_indexes = request.form.getlist("selected_units")
    if not raw_indexes:
        flash("Select at least one unit to proceed.", "error")
        return redirect(url_for("syllabus.upload_preview"))

    total_units = len(syllabus.get("units", []))
    valid_indexes: list[int] = []
    for val in raw_indexes:
        try:
            idx = int(val)
        except (ValueError, TypeError):
            flash(f"Invalid unit index: '{val}'.", "error")
            return redirect(url_for("syllabus.upload_preview"))
        if idx < 0 or idx >= total_units:
            flash(f"Unit index {idx} is out of range (0 to {total_units - 1}).", "error")
            return redirect(url_for("syllabus.upload_preview"))
        if idx not in valid_indexes:
            valid_indexes.append(idx)

    valid_indexes.sort()

    old_selection = store.get(sid, "selected_units")
    has_downstream = bool(store.get(sid, "blueprint") or store.get(sid, "assembled_paper"))
    if old_selection is not None and sorted(old_selection) != valid_indexes and has_downstream:
        store.delete(sid, "blueprint", "blueprint_draft", "generated_questions",
                     "assembled_paper", "export_artifacts_signature")
        flash("Unit selection updated: previous blueprint and paper were reset.", "info")

    store.put(sid, "selected_units", valid_indexes)
    return redirect(url_for("blueprint.blueprint_form"))

