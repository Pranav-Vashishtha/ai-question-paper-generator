"""Flask application factory — Phase 3: adds context processor + HTML error pages."""
from __future__ import annotations

import logging
import uuid

from flask import Flask, jsonify, render_template, request, session

from flask_app.config import FlaskConfig
from flask_app.session_store import SessionStore


def create_app(config_class: type = FlaskConfig) -> Flask:
    app = Flask(__name__, template_folder="templates", static_folder="static")
    app.config.from_object(config_class)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    app.logger.setLevel(logging.INFO)

    # DB (shared SQLite/PostgreSQL with FastAPI)
    from backend.app.db.session import init_db, set_engine, engine as default_engine
    with app.app_context():
        target_engine = app.config.get("SQLALCHEMY_ENGINE")
        if not target_engine and app.config.get("DATABASE_URL") and str(app.config.get("DATABASE_URL")) != str(default_engine.url):
            from sqlalchemy import create_engine
            db_url = app.config["DATABASE_URL"]
            target_engine = create_engine(
                db_url,
                connect_args={"check_same_thread": False} if db_url.startswith("sqlite") else {},
                pool_pre_ping=True,
                pool_recycle=300,
                future=True,
            )
            set_engine(target_engine)
        init_db(target_engine)

    # Auto-create data directories on startup (sessions, uploads)
    from pathlib import Path
    for cfg_key in ("SESSION_FILE_DIR", "UPLOAD_TEMP_DIR"):
        p = app.config.get(cfg_key)
        if p:
            Path(p).mkdir(parents=True, exist_ok=True)

    # Session store (DB-backed default with file-backed fallback via SESSION_STORE_BACKEND="file")
    backend_choice = str(app.config.get("SESSION_STORE_BACKEND", "db")).lower().strip()
    if backend_choice == "file":
        store = SessionStore(
            app.config["SESSION_FILE_DIR"],
            app.config["SESSION_TTL_SECONDS"],
        )
    else:
        from flask_app.session_store import DbSessionStore
        store = DbSessionStore(
            session_factory=None,
            ttl_seconds=app.config["SESSION_TTL_SECONDS"],
        )
    app.session_store = store  # type: ignore[attr-defined]

    # Session ID & Owner ID — set once per browser, stored in signed HttpOnly cookie
    @app.before_request
    def _ensure_session_id() -> None:
        if "sid" not in session:
            session["sid"] = uuid.uuid4().hex
        if "owner_id" not in session or not isinstance(session.get("owner_id"), str) or len(session["owner_id"]) != 32:
            session["owner_id"] = uuid.uuid4().hex
            session.permanent = True
        if "csrf_token" not in session or not isinstance(session.get("csrf_token"), str) or len(session["csrf_token"]) != 32:
            session["csrf_token"] = uuid.uuid4().hex

    # Lightweight periodic cleanup (every ~100 requests)
    _req_counter: list[int] = [0]

    @app.before_request
    def _periodic_cleanup() -> None:
        _req_counter[0] += 1
        if _req_counter[0] % 100 == 0:
            try:
                removed = store.cleanup()
                if removed:
                    app.logger.info("Session cleanup: removed %d expired session(s)", removed)
            except Exception as exc:
                app.logger.error("Session cleanup failed: %s", exc)

    # ── Workflow state & CSRF — injected into every template ─────────────────
    @app.context_processor
    def _inject_workflow():
        sid = session.get("sid", "")
        has_syllabus = has_blueprint = has_paper = False
        if sid:
            try:
                data = store.get_all(sid)
                has_syllabus = bool(data.get("syllabus"))
                has_blueprint = bool(data.get("blueprint"))
                has_paper = bool(data.get("assembled_paper"))
            except Exception as exc:
                app.logger.error("Workflow state injection error: %s", exc)
        return {
            "csrf_token": session.get("csrf_token", ""),
            "workflow": {
                "has_syllabus": has_syllabus,
                "has_blueprint": has_blueprint,
                "has_paper": has_paper,
            }
        }

    # ── Jinja Template Filters ───────────────────────────────────────────────
    @app.template_filter("localdatetime")
    def _localdatetime_filter(dt, fmt: str = "%d %b %Y, %I:%M %p"):
        """Format UTC datetime into user timezone (defaults to Asia/Kolkata / IST)."""
        if not dt:
            return "—"
        try:
            import os
            from datetime import datetime, timezone
            from zoneinfo import ZoneInfo
            if isinstance(dt, str):
                try:
                    dt = datetime.fromisoformat(dt.replace("Z", "+00:00"))
                except Exception:
                    return dt
            if isinstance(dt, datetime):
                tz_name = os.getenv("APP_TIMEZONE", os.getenv("TZ", "Asia/Kolkata"))
                try:
                    target_tz = ZoneInfo(tz_name)
                except Exception:
                    target_tz = ZoneInfo("Asia/Kolkata")
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                local_dt = dt.astimezone(target_tz)
                return local_dt.strftime(fmt)
        except Exception:
            pass
        if hasattr(dt, "strftime"):
            return dt.strftime(fmt)
        return str(dt)

    # ── Blueprints ────────────────────────────────────────────────────────────
    from flask_app.routes.main import bp as main_bp
    from flask_app.routes.syllabus import bp as syllabus_bp
    from flask_app.routes.blueprint import bp as blueprint_bp
    from flask_app.routes.questions import bp as questions_bp
    from flask_app.routes.generation import bp as generation_bp
    from flask_app.routes.export import bp as export_bp
    from flask_app.routes.saved_papers import bp as saved_papers_bp

    app.register_blueprint(main_bp)
    app.register_blueprint(syllabus_bp)
    app.register_blueprint(blueprint_bp)
    app.register_blueprint(questions_bp)
    app.register_blueprint(generation_bp)
    app.register_blueprint(export_bp)
    app.register_blueprint(saved_papers_bp)

    # ── Error handlers — HTML for browsers, JSON for XHR ─────────────────────
    def _wants_json() -> bool:
        return request.accept_mimetypes.best == "application/json" or \
               request.headers.get("X-Requested-With") == "XMLHttpRequest"

    @app.errorhandler(400)
    def bad_request(exc):
        if _wants_json():
            return jsonify({"error": "Bad request", "detail": str(exc)}), 400
        return render_template("error.html", code=400, message="Bad request."), 400

    @app.errorhandler(404)
    def not_found(exc):
        if _wants_json():
            return jsonify({"error": "Not found"}), 404
        return render_template("error.html", code=404, message="Page not found."), 404

    @app.errorhandler(413)
    def request_too_large(exc):
        limit_mb = app.config.get("MAX_CONTENT_LENGTH", 0) // (1024 * 1024)
        msg = f"File too large. Maximum upload size is {limit_mb} MB."
        if _wants_json():
            return jsonify({"error": msg}), 413
        return render_template("error.html", code=413, message=msg), 413

    @app.errorhandler(415)
    def unsupported_media(exc):
        allowed = ", ".join(sorted(app.config.get("ALLOWED_EXTENSIONS", set())))
        msg = f"Unsupported file type. Allowed: {allowed}"
        if _wants_json():
            return jsonify({"error": msg}), 415
        return render_template("error.html", code=415, message=msg), 415

    @app.errorhandler(500)
    def internal_error(exc):
        app.logger.exception("Unhandled server error")
        msg = "An internal error occurred. Check server logs."
        if _wants_json():
            return jsonify({"error": msg}), 500
        return render_template("error.html", code=500, message=msg), 500

    return app
