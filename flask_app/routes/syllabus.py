"""Syllabus routes — Phase 3: templates + SID-validated upload path."""
from __future__ import annotations

import logging
import re
import shutil
from pathlib import Path

from flask import (Blueprint, current_app, flash, jsonify, redirect,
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
            try:
                return "\n".join(page.extract_text(extraction_mode="layout") or "" for page in reader.pages)
            except Exception:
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
        from backend.app.ai.services.syllabus_extractor import (
            extract_and_clean_syllabus,
            PasswordProtectedPDFError,
            ScannedPDFError,
            CorruptPDFError,
        )
        text = extract_and_clean_syllabus(temp_path)
    except ScannedPDFError as exc:
        _logger.warning("Scanned PDF detected: %s", exc)
        flash(str(exc), "error")
        return redirect(url_for("syllabus.upload_form"))
    except PasswordProtectedPDFError as exc:
        _logger.warning("Password-protected PDF uploaded: %s", exc)
        flash(str(exc), "error")
        return redirect(url_for("syllabus.upload_form"))
    except CorruptPDFError as exc:
        _logger.warning("Corrupt PDF uploaded: %s", exc)
        flash(str(exc), "error")
        return redirect(url_for("syllabus.upload_form"))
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
        from backend.app.ai.services.syllabus_parser import parse_syllabus
        result, parse_method, _ = parse_syllabus(text, subject=subject, use_llm=True)
    except Exception as exc:
        _logger.exception("Syllabus parse failed")
        flash(f"Parsing failed: {exc}", "error")
        return redirect(url_for("syllabus.upload_form"))

    store = get_store()
    store.delete(sid, "blueprint", "blueprint_draft", "generated_questions",
                 "assembled_paper", "export_artifacts_signature", "selected_units", "selected_topics")
    store.put(sid, "syllabus", result.model_dump())
    _logger.info("Parsed: session=%s units=%d topics=%d method=%s", sid, len(result.units), len(result.topics), parse_method)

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
    selected_topics = store.get(sid, "selected_topics")

    # Sanitize units and ensure topics are strictly string lists
    if isinstance(syllabus, dict):
        raw_units = syllabus.get("units") or []
        clean_units = []
        for u in raw_units:
            if isinstance(u, dict):
                u_copy = dict(u)
                raw_topics = u_copy.get("topics") or []
                u_copy["topics"] = [
                    str(t.get("name", t) if isinstance(t, dict) else t).strip()
                    for t in raw_topics
                    if str(t.get("name", t) if isinstance(t, dict) else t).strip()
                ]
                clean_units.append(u_copy)
            else:
                clean_units.append({"name": str(u), "topics": [], "description": ""})
        syllabus["units"] = clean_units
        raw_topics = syllabus.get("topics") or []
        syllabus["topics"] = [
            str(t.get("name", t) if isinstance(t, dict) else t).strip()
            for t in raw_topics
            if str(t.get("name", t) if isinstance(t, dict) else t).strip()
        ]

    # Normalize and prune selected_topics against selected_units
    from flask_app.utils import prune_selected_topics
    total_units = len(syllabus.get("units", [])) if isinstance(syllabus, dict) else 0
    normalized_selected_topics = prune_selected_topics(selected_topics, selected_units, total_units)

    # If selected_topics in session contained unselected units, persist the pruned selection
    if selected_topics is not None and normalized_selected_topics is not None and normalized_selected_topics != selected_topics:
        store.put(sid, "selected_topics", normalized_selected_topics)

    return render_template(
        "syllabus_preview.html",
        syllabus=syllabus,
        selected_units=selected_units,
        selected_topics=normalized_selected_topics if normalized_selected_topics is not None else selected_topics,
        has_blueprint=bool(store.get(sid, "blueprint")),
    )


@bp.post("/upload/select-units")
def select_units():
    """Validate unit and topic selection, update session, reset downstream artifacts if changed, and continue."""
    from flask_app.utils import validate_csrf
    if not validate_csrf():
        if request.is_json:
            return jsonify({"error": "Invalid or missing CSRF token."}), 403
        flash("Invalid or missing CSRF token.", "error")
        return redirect(url_for("syllabus.upload_preview"))

    sid = get_sid()
    store = get_store()
    syllabus = store.get(sid, "syllabus") if sid else None
    if not syllabus:
        if request.is_json:
            return jsonify({"error": "No syllabus in session. Upload a file first."}), 400
        flash("No syllabus in session. Upload a file first.", "info")
        return redirect(url_for("syllabus.upload_form"))

    def _err(msg: str, code: int = 400):
        if request.is_json:
            return jsonify({"error": msg}), code
        flash(msg, "error")
        return redirect(url_for("syllabus.upload_preview"))

    raw_indexes = request.form.getlist("selected_units")
    if not raw_indexes and request.is_json:
        raw_indexes = (request.get_json(silent=True) or {}).get("selected_units", [])
    if not raw_indexes:
        return _err("Select at least one unit to proceed.")

    total_units = len(syllabus.get("units", []))
    valid_indexes: list[int] = []
    for val in raw_indexes:
        try:
            idx = int(val)
        except (ValueError, TypeError):
            return _err(f"Invalid unit index: '{val}'.")
        if idx < 0 or idx >= total_units:
            return _err(f"Unit index {idx} is out of range (0 to {total_units - 1}).")
        if idx not in valid_indexes:
            valid_indexes.append(idx)

    valid_indexes.sort()

    # Topic selection handling
    topics_submitted = False
    raw_topics = None
    if request.is_json:
        json_data = request.get_json(silent=True) or {}
        if "selected_topics" in json_data:
            topics_submitted = True
            raw_topics = json_data.get("selected_topics")
    else:
        if "topics_submitted" in request.form or "selected_topics" in request.form:
            topics_submitted = True
            raw_topics = request.form.getlist("selected_topics")
        else:
            # Check for per-unit topic inputs like selected_topics_0
            per_unit_found = any(f"selected_topics_{u}" in request.form for u in range(total_units))
            if per_unit_found:
                topics_submitted = True

    validated_topics_dict: dict[str, list[int]] = {str(u): [] for u in valid_indexes}

    if topics_submitted:
        if isinstance(raw_topics, dict):
            for u_k, t_list in raw_topics.items():
                try:
                    u_idx = int(u_k)
                except (ValueError, TypeError):
                    return _err(f"Invalid unit index in topic selection: '{u_k}'.")
                if u_idx < 0 or u_idx >= total_units:
                    return _err(f"Unit index {u_idx} in topic selection is out of range.")
                if u_idx not in valid_indexes:
                    continue
                unit_topics = syllabus["units"][u_idx].get("topics", [])
                if not isinstance(t_list, list):
                    return _err(f"Topic indices for unit {u_idx} must be a list.")
                for t_val in t_list:
                    try:
                        t_idx = int(t_val)
                    except (ValueError, TypeError):
                        return _err(f"Invalid topic index: '{t_val}'.")
                    if t_idx < 0 or t_idx >= len(unit_topics):
                        return _err(f"Topic index {t_idx} is out of range for unit {u_idx}.")
                    if t_idx not in validated_topics_dict[str(u_idx)]:
                        validated_topics_dict[str(u_idx)].append(t_idx)
        else:
            items_to_process = []
            if isinstance(raw_topics, list):
                items_to_process.extend(raw_topics)
            # Also check per-unit form inputs
            for u_idx in valid_indexes:
                items_to_process.extend([f"{u_idx}_{t}" for t in request.form.getlist(f"selected_topics_{u_idx}")])

            for item in items_to_process:
                delim = None
                for candidate in ("_", ":", "."):
                    if candidate in str(item):
                        delim = candidate
                        break
                if delim:
                    parts = str(item).split(delim, 1)
                    try:
                        u_idx = int(parts[0])
                        t_idx = int(parts[1])
                    except (ValueError, TypeError):
                        return _err(f"Invalid topic index: '{item}'.")
                    if u_idx < 0 or u_idx >= total_units:
                        return _err(f"Unit index {u_idx} in topic selection is out of range.")
                    if u_idx not in valid_indexes:
                        continue
                    unit_topics = syllabus["units"][u_idx].get("topics", [])
                    if t_idx < 0 or t_idx >= len(unit_topics):
                        return _err(f"Topic index {t_idx} is out of range for unit {u_idx}.")
                    if t_idx not in validated_topics_dict[str(u_idx)]:
                        validated_topics_dict[str(u_idx)].append(t_idx)
                else:
                    # Single integer provided
                    try:
                        t_idx = int(item)
                    except (ValueError, TypeError):
                        return _err(f"Invalid topic index: '{item}'.")
                    if len(valid_indexes) == 1:
                        target_u = valid_indexes[0]
                        unit_topics = syllabus["units"][target_u].get("topics", [])
                        if t_idx < 0 or t_idx >= len(unit_topics):
                            return _err(f"Topic index {t_idx} is out of range for unit {target_u}.")
                        if t_idx not in validated_topics_dict[str(target_u)]:
                            validated_topics_dict[str(target_u)].append(t_idx)
                    else:
                        return _err(f"Topic index without unit prefix '{item}' is ambiguous when multiple units are selected.")

        for u_str in validated_topics_dict:
            validated_topics_dict[u_str].sort()

        # Prune topics against valid_indexes
        from flask_app.utils import prune_selected_topics
        validated_topics_dict = prune_selected_topics(validated_topics_dict, valid_indexes, total_units) or {}

        # If a selected unit has zero ticked topics, treat the unit as unselected
        valid_indexes = [u for u in valid_indexes if len(validated_topics_dict.get(str(u), [])) > 0]
        validated_topics_dict = {str(u): validated_topics_dict[str(u)] for u in valid_indexes}

        if not valid_indexes:
            return _err("Select at least one unit with at least one topic to proceed.")

    old_selection = store.get(sid, "selected_units")
    old_topics = store.get(sid, "selected_topics")
    unit_changed = (old_selection is not None and sorted(old_selection) != valid_indexes)
    topics_changed = (old_topics is not None and topics_submitted and old_topics != validated_topics_dict)
    has_downstream = bool(store.get(sid, "blueprint") or store.get(sid, "assembled_paper"))

    if unit_changed:
        # Unit selection changed: clear old topics, blueprint, and paper
        store.delete(sid, "selected_topics", "blueprint", "blueprint_draft", "generated_questions",
                     "assembled_paper", "export_artifacts_signature")
        if has_downstream:
            flash("Unit selection updated: previous blueprint and paper were reset.", "info")
    elif topics_changed and has_downstream:
        store.delete(sid, "blueprint", "blueprint_draft", "generated_questions",
                     "assembled_paper", "export_artifacts_signature")
        flash("Topic selection updated: previous blueprint and paper were reset.", "info")

    store.put(sid, "selected_units", valid_indexes)
    if topics_submitted:
        store.put(sid, "selected_topics", validated_topics_dict)

    if request.is_json:
        return jsonify({
            "status": "ok",
            "selected_units": valid_indexes,
            "selected_topics": validated_topics_dict if topics_submitted else None,
        })
    return redirect(url_for("blueprint.blueprint_form"))


@bp.post("/upload/edit-syllabus")
def edit_syllabus():
    """
    Round B: Edit syllabus units and topics directly on preview page.
    Validates edits server-side, escapes output, ensures session ownership,
    and resets downstream artifacts (blueprint, questions, paper, selections).
    """
    from flask_app.utils import validate_csrf
    if not validate_csrf():
        if request.is_json:
            return jsonify({"error": "Invalid or missing CSRF token."}), 403
        flash("Invalid or missing CSRF token.", "error")
        return redirect(url_for("syllabus.upload_preview")), 403

    sid = get_sid()
    if not _valid_sid(sid):
        if request.is_json:
            return jsonify({"error": "Invalid session. Refresh and try again."}), 403
        flash("Invalid session. Refresh and try again.", "error")
        return redirect(url_for("syllabus.upload_form"))

    store = get_store()
    syllabus = store.get(sid, "syllabus") if sid else None
    if not syllabus:
        if request.is_json:
            return jsonify({"error": "No syllabus in session. Upload a file first."}), 400
        flash("No syllabus in session. Upload a file first.", "info")
        return redirect(url_for("syllabus.upload_form"))

    def _err(msg: str, code: int = 400):
        if request.is_json:
            return jsonify({"error": msg}), code
        flash(msg, "error")
        return redirect(url_for("syllabus.upload_preview"))

    raw_units = None
    if request.is_json:
        payload = request.get_json(silent=True) or {}
        raw_units = payload.get("units")
    else:
        units_json = request.form.get("units_json")
        if units_json:
            try:
                import json
                raw_units = json.loads(units_json)
            except Exception:
                return _err("Invalid syllabus JSON format.")

    if not isinstance(raw_units, list) or len(raw_units) == 0:
        return _err("Syllabus must contain at least one unit.")

    if len(raw_units) > 100:
        return _err("Too many units (maximum 100).")

    sanitized_units: list[dict[str, object]] = []
    all_topics: list[str] = []

    for i, u in enumerate(raw_units):
        if not isinstance(u, dict):
            return _err(f"Unit {i + 1} must be an object.")

        name = str(u.get("name") or "").strip()
        if not name:
            return _err(f"Unit {i + 1} name cannot be empty.")
        if len(name) > 200:
            return _err(f"Unit {i + 1} name exceeds 200 characters.")

        raw_topics = u.get("topics", [])
        if not isinstance(raw_topics, list):
            return _err(f"Topics for Unit '{name}' must be a list.")

        sanitized_topics: list[str] = []
        seen_topics: set[str] = set()
        for t in raw_topics:
            t_str = str(t.get("name", t) if isinstance(t, dict) else t).strip()
            if not t_str:
                continue
            if len(t_str) > 200:
                return _err(f"Topic '{t_str[:30]}...' in Unit '{name}' exceeds 200 characters.")
            t_lower = t_str.lower()
            if t_lower not in seen_topics:
                seen_topics.add(t_lower)
                sanitized_topics.append(t_str)
                if t_str not in all_topics:
                    all_topics.append(t_str)

        sanitized_units.append({
            "name": name,
            "description": str(u.get("description") or "").strip()[:500],
            "topics": sanitized_topics,
        })

    has_downstream = bool(store.get(sid, "blueprint") or store.get(sid, "assembled_paper"))
    store.delete(
        sid,
        "blueprint",
        "blueprint_draft",
        "generated_questions",
        "assembled_paper",
        "export_artifacts_signature",
        "selected_units",
        "selected_topics",
    )
    if has_downstream:
        flash("Syllabus updated: previous blueprint and paper were reset.", "info")
    else:
        flash("Syllabus updated successfully.", "success")

    syllabus_copy = dict(syllabus)
    syllabus_copy["units"] = sanitized_units
    syllabus_copy["topics"] = all_topics
    store.put(sid, "syllabus", syllabus_copy)

    if request.is_json:
        return jsonify({
            "status": "ok",
            "message": "Syllabus updated successfully.",
            "units": sanitized_units,
        })
    return redirect(url_for("syllabus.upload_preview"))


