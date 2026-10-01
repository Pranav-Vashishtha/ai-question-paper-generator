"""Shared helpers used across Flask route modules."""
from __future__ import annotations

from flask import current_app, session

from flask_app.session_store import SessionStore


def get_sid() -> str:
    """Return the current request's server-side session ID."""
    return session.get("sid", "")


def get_owner_id() -> str:
    """Return the current browser's persistent owner ID."""
    owner_id = session.get("owner_id", "")
    if not isinstance(owner_id, str) or len(owner_id) != 32 or not all(c in "0123456789abcdefABCDEF" for c in owner_id):
        import uuid
        owner_id = uuid.uuid4().hex
        session["owner_id"] = owner_id
        session.permanent = True
    return owner_id


def get_store() -> SessionStore:
    """Return the SessionStore attached to the current app."""
    return current_app.session_store  # type: ignore[attr-defined]


def allowed_file(filename: str) -> bool:
    """Return True if *filename* has an allowed extension."""
    if "." not in filename:
        return False
    ext = filename.rsplit(".", 1)[-1].lower()
    return ext in current_app.config["ALLOWED_EXTENSIONS"]


def validate_csrf(token: str | None = None) -> bool:
    """Validate CSRF token from header, argument, or request payload against session."""
    from flask import request
    import hmac

    expected = session.get("csrf_token")
    if not expected or not isinstance(expected, str):
        return False

    candidate = token
    if not candidate:
        candidate = request.headers.get("X-CSRF-Token")
    if not candidate:
        if request.is_json:
            candidate = (request.get_json(silent=True) or {}).get("csrf_token")
        else:
            candidate = request.form.get("csrf_token")
    if not candidate:
        return False

    return hmac.compare_digest(str(candidate), str(expected))


def get_effective_syllabus(raw_syllabus: dict | None, selected_units: list[int] | None) -> dict:
    """Return a syllabus view containing only the selected unit indices.

    If selected_units is None, returns raw_syllabus untouched.
    If selected_units is provided, filters units and their topics.
    """
    if not raw_syllabus or not isinstance(raw_syllabus, dict):
        return {}
    if selected_units is None:
        return raw_syllabus

    raw_units = raw_syllabus.get("units", [])
    selected_set = set(selected_units)
    filtered_units = [
        unit for idx, unit in enumerate(raw_units)
        if idx in selected_set
    ]

    filtered_topics: list[str] = []
    for u in filtered_units:
        if isinstance(u, dict):
            for t in u.get("topics", []):
                t_str = str(t).strip()
                if t_str and t_str not in filtered_topics:
                    filtered_topics.append(t_str)

    filtered_syllabus = dict(raw_syllabus)
    filtered_syllabus["units"] = filtered_units
    filtered_syllabus["topics"] = filtered_topics
    filtered_syllabus["selected_unit_indexes"] = sorted(selected_set)
    return filtered_syllabus


