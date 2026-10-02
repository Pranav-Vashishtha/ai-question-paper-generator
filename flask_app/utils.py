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


def get_effective_syllabus(
    raw_syllabus: dict | None,
    selected_units: list[int] | None = None,
    selected_topics: dict | list | None = None,
) -> dict:
    """Return a syllabus view containing only the selected unit indices and topic indices.

    If selected_units is None, all units in raw_syllabus are considered.
    If selected_topics is None, all topics in the selected units are retained.
    Only ticked topics go into effective units and topics.
    """
    if not raw_syllabus or not isinstance(raw_syllabus, dict):
        return {}
    if selected_units is None and selected_topics is None:
        return raw_syllabus

    raw_units = raw_syllabus.get("units", [])
    selected_set = set(selected_units) if selected_units is not None else set(range(len(raw_units)))

    filtered_units = []
    filtered_topics: list[str] = []

    for idx, unit in enumerate(raw_units):
        if idx not in selected_set:
            continue
        unit_copy = dict(unit) if isinstance(unit, dict) else {"name": str(unit), "topics": []}
        u_topics = list(unit_copy.get("topics", []))

        # Filter topics if selected_topics is provided
        if selected_topics is not None:
            allowed_t_indexes = None
            if isinstance(selected_topics, dict):
                if str(idx) in selected_topics:
                    allowed_t_indexes = set(selected_topics[str(idx)])
                elif idx in selected_topics:
                    allowed_t_indexes = set(selected_topics[idx])
            elif isinstance(selected_topics, list):
                allowed_t_indexes = set()
                for item in selected_topics:
                    if isinstance(item, str) and any(delim in item for delim in ("_", ":", ".")):
                        delim = "_" if "_" in item else (":" if ":" in item else ".")
                        parts = item.split(delim, 1)
                        if parts[0] == str(idx):
                            try:
                                allowed_t_indexes.add(int(parts[1]))
                            except ValueError:
                                pass
                    elif isinstance(item, int) and len(selected_set) == 1:
                        allowed_t_indexes.add(item)

            if allowed_t_indexes is not None:
                u_topics = [t for t_i, t in enumerate(u_topics) if t_i in allowed_t_indexes]

        # Never pass an empty unit (with zero ticked topics) to blueprint/generation
        if unit.get("topics") and not u_topics:
            continue

        unit_copy["topics"] = u_topics
        filtered_units.append(unit_copy)

        for t in u_topics:
            t_str = str(t).strip()
            if t_str and t_str not in filtered_topics:
                filtered_topics.append(t_str)

    filtered_syllabus = dict(raw_syllabus)
    filtered_syllabus["units"] = filtered_units
    filtered_syllabus["topics"] = filtered_topics
    if selected_units is not None:
        filtered_syllabus["selected_unit_indexes"] = sorted(selected_set)
    if selected_topics is not None:
        filtered_syllabus["selected_topic_indexes"] = selected_topics
    return filtered_syllabus


