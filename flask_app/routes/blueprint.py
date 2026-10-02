"""Blueprint configure + validate routes."""
from __future__ import annotations

import logging

from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for

from flask_app.utils import get_sid, get_store

bp = Blueprint("blueprint", __name__)
_logger = logging.getLogger(__name__)


@bp.get("/blueprint")
def blueprint_form():
    sid = get_sid()
    store = get_store()
    syllabus = store.get(sid, "syllabus") if sid else None
    if not syllabus:
        flash("Parse a syllabus before designing the blueprint.", "info")
        return redirect(url_for("syllabus.upload_form"))

    selected_units = store.get(sid, "selected_units")
    selected_topics = store.get(sid, "selected_topics")
    from flask_app.utils import get_effective_syllabus
    effective_syllabus = get_effective_syllabus(syllabus, selected_units, selected_topics)

    blueprint_draft = store.get(sid, "blueprint_draft") or store.get(sid, "blueprint") or {}

    # Extract unit and topic lists from effective syllabus for optional weight inputs
    units = [
        u.get("name", "") if isinstance(u, dict) else str(u)
        for u in effective_syllabus.get("units", [])
    ]
    units = [u for u in units if u]

    topics = list(dict.fromkeys(
        [str(t) for t in effective_syllabus.get("topics", []) if str(t).strip()] +
        [
            str(t)
            for u in effective_syllabus.get("units", [])
            if isinstance(u, dict)
            for t in u.get("topics", [])
            if str(t).strip()
        ]
    ))

    total_syllabus_units = len(syllabus.get("units", []))

    return render_template(
        "blueprint.html",
        syllabus=effective_syllabus,
        raw_syllabus=syllabus,
        selected_units=selected_units,
        total_syllabus_units=total_syllabus_units,
        blueprint_draft=blueprint_draft,
        units=units,
        topics=topics,
    )


@bp.post("/blueprint/validate")
def blueprint_validate():
    """AJAX — validate blueprint; returns JSON."""
    from flask_app.utils import validate_csrf
    if not validate_csrf():
        return jsonify({"error": "Invalid or missing CSRF token."}), 403

    sid = get_sid()
    if not sid:
        return jsonify({"error": "No session."}), 400

    store = get_store()
    syllabus = store.get(sid, "syllabus")
    if not syllabus:
        return jsonify({"error": "No syllabus in session. Upload one first."}), 400

    payload = request.get_json(silent=True)
    if not payload:
        return jsonify({"error": "JSON body required"}), 400

    blueprint_data = payload.get("blueprint", payload)

    # Always store the draft (even if invalid) so the form can be repopulated
    store.put(sid, "blueprint_draft", blueprint_data)

    selected_units = store.get(sid, "selected_units")
    selected_topics = store.get(sid, "selected_topics")
    from flask_app.utils import get_effective_syllabus
    effective_syllabus = get_effective_syllabus(syllabus, selected_units, selected_topics)

    try:
        from backend.app.ai.services.blueprint_engine import validate_blueprint
        result = validate_blueprint(blueprint_data, effective_syllabus)
    except Exception as exc:
        _logger.exception("Blueprint validation error")
        return jsonify({"error": f"Validation error: {exc}"}), 500

    # Advisory warning on small unit selection (non-blocking)
    active_unit_count = len(effective_syllabus.get("units", []))
    section_count = len(blueprint_data.get("sections", []))
    total_marks = int(blueprint_data.get("total_marks", 0) or 0)
    if active_unit_count > 0:
        if active_unit_count < section_count:
            result.warnings.append(
                f"Selected unit count ({active_unit_count}) is smaller than the number of sections ({section_count}); questions will be concentrated in fewer units."
            )
        elif active_unit_count == 1 and total_marks >= 50:
            result.warnings.append(
                f"Only 1 unit selected for a large exam ({total_marks} marks); all questions will be drawn from this single unit."
            )

    if result.is_valid:
        store.delete(sid, "generated_questions", "assembled_paper", "export_artifacts_signature")
        store.put(sid, "blueprint", blueprint_data)

    return jsonify(result.model_dump())
