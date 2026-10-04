"""Home, health, and session management routes."""
from __future__ import annotations

import os
import uuid
from flask import Blueprint, current_app, flash, jsonify, redirect, render_template, request, send_from_directory, session, url_for

from flask_app.utils import get_sid, get_store, validate_csrf

bp = Blueprint("main", __name__)

# Author and contact constants for the About page
AUTHOR_NAME = "Pranav Prakash Vashishtha"
GITHUB_URL = "https://github.com/Pranav-Vashishtha"
LINKEDIN_URL = "https://www.linkedin.com/in/pranav-prakash-vashishtha-230ba8332/"


@bp.get("/")
def home():
    return render_template("home.html")


@bp.get("/about")
def about():
    return render_template(
        "about.html",
        author_name=AUTHOR_NAME,
        github_url=GITHUB_URL,
        linkedin_url=LINKEDIN_URL,
    )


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
