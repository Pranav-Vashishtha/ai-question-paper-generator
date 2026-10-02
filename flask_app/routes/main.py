"""Home, health, and session management routes."""
from __future__ import annotations

import os
import uuid
from flask import Blueprint, current_app, flash, jsonify, redirect, render_template, request, send_from_directory, session, url_for

from flask_app.utils import get_sid, get_store, validate_csrf

bp = Blueprint("main", __name__)


@bp.get("/")
def home():
    return render_template("home.html")


@bp.get("/health")
def health():
    return jsonify({"status": "ok", "service": "question-paper-generator (Flask)"})


@bp.get("/favicon.ico")
def favicon():
    return send_from_directory(
        os.path.join(current_app.root_path, "static"),
        "favicon.ico",
        mimetype="image/vnd.microsoft.icon",
    )


@bp.post("/reset")
def reset_session():
    """Clear active syllabus, blueprint, and paper state, preserving owner_id and saved papers."""
    if not validate_csrf():
        flash("Invalid or missing CSRF token.", "error")
        return redirect(url_for("main.home"))

    sid = get_sid()
    store = get_store()
    if sid:
        store.clear(sid)

    # Issue a fresh session ID for new working state
    session["sid"] = uuid.uuid4().hex
    flash("Session reset. You can now start a new question paper.", "success")
    return redirect(url_for("syllabus.upload_form"))
