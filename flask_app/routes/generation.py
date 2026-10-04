import logging
import threading
import time

from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for

from flask_app.utils import get_owner_id, get_sid, get_store

bp = Blueprint("generation", __name__)
_logger = logging.getLogger(__name__)

_ACTIVE_GENERATION_SIDS: set[str] = set()
_ACTIVE_SIDS_LOCK = threading.Lock()
LOCK_EXPIRY_SECONDS = 120.0  # 2 minutes without heartbeat


def _is_session_locked(sid: str, store) -> bool:
    """Return True if session is currently locked by an active generation chunk."""
    with _ACTIVE_SIDS_LOCK:
        in_memory = sid in _ACTIVE_GENERATION_SIDS

    gen_state = store.get(sid, "generation_state") or {}
    status = gen_state.get("status")
    heartbeat_at = gen_state.get("heartbeat_at") or gen_state.get("locked_at")

    if status == "in_progress" and heartbeat_at:
        now = time.time()
        if (now - heartbeat_at) < LOCK_EXPIRY_SECONDS:
            return True
        else:
            # Stale lock expired! Clear lock and in-memory set
            _logger.warning("Session %s generation lock expired after %.1fs without heartbeat", sid, now - heartbeat_at)
            gen_state["locked_at"] = None
            gen_state["heartbeat_at"] = None
            store.put(sid, "generation_state", gen_state)
            with _ACTIVE_SIDS_LOCK:
                _ACTIVE_GENERATION_SIDS.discard(sid)
            return False

    return in_memory


def _acquire_session_lock(sid: str, store) -> None:
    now = time.time()
    with _ACTIVE_SIDS_LOCK:
        _ACTIVE_GENERATION_SIDS.add(sid)
    gen_state = store.get(sid, "generation_state") or {}
    gen_state["locked_at"] = now
    gen_state["heartbeat_at"] = now
    store.put(sid, "generation_state", gen_state)


def _update_session_heartbeat(sid: str, store) -> None:
    gen_state = store.get(sid, "generation_state") or {}
    gen_state["heartbeat_at"] = time.time()
    store.put(sid, "generation_state", gen_state)


def _release_session_lock(sid: str, store) -> None:
    with _ACTIVE_SIDS_LOCK:
        _ACTIVE_GENERATION_SIDS.discard(sid)
    gen_state = store.get(sid, "generation_state") or {}
    gen_state["locked_at"] = None
    gen_state["heartbeat_at"] = None
    store.put(sid, "generation_state", gen_state)


def _is_cancelled(sid: str, store) -> bool:
    s = store.get(sid, "generation_state") or {}
    return bool(s.get("cancelled") or s.get("status") == "cancelled")


@bp.get("/review")
def review_page():
    sid = get_sid()
    store = get_store()
    syllabus = store.get(sid, "syllabus") if sid else None
    blueprint = store.get(sid, "blueprint") if sid else None
    paper = store.get(sid, "assembled_paper") if sid else None

    if not syllabus:
        flash("Upload and parse a syllabus before generating a paper.", "info")
        return redirect(url_for("syllabus.upload_form"))
    if not blueprint:
        flash("Configure and validate a blueprint before generating a paper.", "info")
        return redirect(url_for("blueprint.blueprint_form"))

    selected_units = store.get(sid, "selected_units") if sid else None
    selected_topics = store.get(sid, "selected_topics") if sid else None
    from flask_app.utils import get_effective_syllabus
    effective_syllabus = get_effective_syllabus(syllabus, selected_units, selected_topics)

    fallback_used = bool(store.get(sid, "fallback_used", False))
    fallback_message = store.get(sid, "fallback_message") if sid else None
    fallback_count = 0
    if paper:
        for section in paper.get("sections", []):
            for q in section.get("questions", []):
                meta = q.get("metadata") or {}
                if meta.get("generation_source") == "fallback":
                    fallback_count += 1
                if meta.get("used_local_fallback"):
                    fallback_used = True
                    if meta.get("rate_limited"):
                        fallback_message = "The AI provider is rate limited. Some questions used the backup generator. Try again in a minute."

    gen_state = store.get(sid, "generation_state") if sid else None

    return render_template(
        "paper_review.html",
        blueprint=blueprint,
        syllabus=effective_syllabus,
        paper=paper,
        fallback_used=fallback_used,
        fallback_message=fallback_message,
        fallback_count=fallback_count,
        generation_state=gen_state,
    )


@bp.post("/generate")
def generate():
    """
    AJAX — runs the chunked generate → validate → assemble pipeline.
    Each HTTP request generates for at most ~40 s of wall-clock time,
    saves questions produced so far to session, and returns progress.
    Returns JSON; frontend auto-continues until status is 'completed'.
    """
    from flask_app.utils import validate_csrf
    if not validate_csrf():
        return jsonify({"error": "Invalid or missing CSRF token."}), 403

    sid = get_sid()
    if not sid:
        return jsonify({"error": "No active session."}), 400
    store = get_store()

    syllabus = store.get(sid, "syllabus")
    blueprint = store.get(sid, "blueprint")

    if not syllabus:
        return jsonify({"error": "No syllabus in session. Upload one first."}), 400
    if not blueprint:
        return jsonify({"error": "No validated blueprint. Configure one first."}), 400

    selected_units = store.get(sid, "selected_units")
    selected_topics = store.get(sid, "selected_topics")
    from flask_app.utils import get_effective_syllabus
    effective_syllabus = get_effective_syllabus(syllabus, selected_units, selected_topics)

    required_count = sum(
        int(s.get("required_question_count", s.get("question_count", 0)))
        for s in blueprint.get("sections", [])
    )

    # Concurrency guard: second click while one is running joins the job or returns in-progress
    if _is_session_locked(sid, store):
        gen_state = store.get(sid, "generation_state") or {}
        curr_completed = int(gen_state.get("completed_count", 0))
        curr_total = int(gen_state.get("total_count", required_count))
        pct = int(curr_completed / max(curr_total, 1) * 100) if curr_total else 0
        return jsonify({
            "status": "in_progress",
            "completed": curr_completed,
            "total": curr_total,
            "progress_percent": pct,
            "message": f"Generation already in progress ({curr_completed} of {curr_total}).",
        })

    _acquire_session_lock(sid, store)

    try:
        from backend.app.schemas import QuestionGenerationRequest
        try:
            gen_req = QuestionGenerationRequest(
                subject=blueprint.get("subject", effective_syllabus.get("subject", "")),
                syllabus=effective_syllabus,
                blueprint=blueprint,
                question_count=required_count,
                existing_questions=[],
                owner_id=get_owner_id(),
            )
        except Exception as exc:
            return jsonify({"error": f"Invalid parameters: {exc}"}), 422

        req_data = request.get_json(silent=True) or {}
        gen_state = store.get(sid, "generation_state") or {}

        # If already cancelled and request is not an explicit resume or fresh restart, cancel wins
        if _is_cancelled(sid, store) and not req_data.get("restart") and not req_data.get("resume"):
            _release_session_lock(sid, store)
            comp = int(gen_state.get("completed_count", 0))
            return jsonify({
                "status": "cancelled",
                "completed": comp,
                "total": required_count,
                "progress_percent": int(comp / max(required_count, 1) * 100),
                "message": f"Generation was cancelled ({comp} of {required_count} kept).",
            })

        is_fresh = bool(req_data.get("restart")) or gen_state.get("status") not in ("in_progress", "cancelled")

        if is_fresh:
            existing_questions = []
            store.delete(sid, "generated_questions")
            store.delete(sid, "assembled_paper")
            first_sec = (blueprint.get("sections") or [{}])[0]
            sec_topics = first_sec.get("topics") or []
            gen_state = {
                "status": "in_progress",
                "completed_count": 0,
                "total_count": required_count,
                "current_batch": {
                    "section_name": str(first_sec.get("name") or "Section A"),
                    "question_type": str(first_sec.get("question_type", "Questions")),
                    "batch_size": min(5, int(first_sec.get("question_count", 5) or 5)),
                    "topics": [str(t) for t in sec_topics[:3] if t],
                    "completed": 0,
                    "total": required_count,
                },
                "started_at": time.time(),
                "locked_at": time.time(),
                "heartbeat_at": time.time(),
                "cancelled": False,
            }
            store.put(sid, "generation_state", gen_state)
        else:
            # Resuming from a previously cancelled or in_progress run
            if gen_state.get("status") == "cancelled" or gen_state.get("cancelled"):
                gen_state["cancelled"] = False
                gen_state["status"] = "in_progress"
                gen_state["locked_at"] = time.time()
                gen_state["heartbeat_at"] = time.time()
                store.put(sid, "generation_state", gen_state)

            existing_questions = store.get(sid, "generated_questions") or []

        def check_cancelled() -> bool:
            s = store.get(sid, "generation_state") or {}
            is_canc = bool(s.get("cancelled") or s.get("status") == "cancelled")
            if not is_canc:
                _update_session_heartbeat(sid, store)
            return is_canc

        current_batch_holder = [None]
        def on_batch_progress(meta: dict) -> None:
            current_batch_holder[0] = meta
            _update_session_heartbeat(sid, store)
            s_state = store.get(sid, "generation_state") or {}
            s_state["current_batch"] = meta
            if meta.get("completed") is not None:
                s_state["completed_count"] = int(meta["completed"])
            if meta.get("total") is not None:
                s_state["total_count"] = int(meta["total"])
            s_state["heartbeat_at"] = time.time()
            store.put(sid, "generation_state", s_state)

        # Generate chunk (up to 22s wall-clock time to safely fit within standard 30s timeouts)
        from backend.ai.hybrid_engine import generate_question_batch
        questions = generate_question_batch(
            gen_req,
            existing_generated=existing_questions,
            max_wall_clock_seconds=22.0,
            check_cancelled=check_cancelled,
            progress_callback=on_batch_progress,
        )

        completed_count = len(questions)
        pct = int(completed_count / max(required_count, 1) * 100)

        # Check if cancelled during chunk - CANCEL ALWAYS WINS!
        if _is_cancelled(sid, store):
            store.put(sid, "generated_questions", [q.model_dump() for q in questions])
            latest_state = store.get(sid, "generation_state") or {}
            latest_state["status"] = "cancelled"
            latest_state["cancelled"] = True
            latest_state["completed_count"] = completed_count
            latest_state["total_count"] = required_count
            latest_state["locked_at"] = None
            latest_state["heartbeat_at"] = None
            store.put(sid, "generation_state", latest_state)
            return jsonify({
                "status": "cancelled",
                "completed": completed_count,
                "total": required_count,
                "progress_percent": pct,
                "message": f"Generation was cancelled ({completed_count} of {required_count} kept).",
            })

        # Save progress so far (if not cancelled)
        store.put(sid, "generated_questions", [q.model_dump() for q in questions])

        # If not all slots are filled, return progress for next chunk fetch
        if completed_count < required_count:
            # Conditional write: cancel always wins if cancelled concurrently
            latest_state = store.get(sid, "generation_state") or {}
            if latest_state.get("cancelled") or latest_state.get("status") == "cancelled":
                latest_state["status"] = "cancelled"
                latest_state["cancelled"] = True
                latest_state["completed_count"] = completed_count
                latest_state["total_count"] = required_count
                latest_state["locked_at"] = None
                latest_state["heartbeat_at"] = None
                store.put(sid, "generation_state", latest_state)
                return jsonify({
                    "status": "cancelled",
                    "completed": completed_count,
                    "total": required_count,
                    "progress_percent": pct,
                    "message": f"Generation was cancelled ({completed_count} of {required_count} kept).",
                })

            latest_state["status"] = "in_progress"
            latest_state["completed_count"] = completed_count
            latest_state["total_count"] = required_count
            latest_state["heartbeat_at"] = time.time()
            if current_batch_holder[0]:
                latest_state["current_batch"] = current_batch_holder[0]
            store.put(sid, "generation_state", latest_state)
            return jsonify({
                "status": "in_progress",
                "completed": completed_count,
                "total": required_count,
                "progress_percent": pct,
                "current_batch": current_batch_holder[0],
                "message": f"Generated {completed_count} of {required_count} questions.",
            })

        # All slots completed: final check for cancel before assembling paper
        latest_state = store.get(sid, "generation_state") or {}
        if latest_state.get("cancelled") or latest_state.get("status") == "cancelled":
            latest_state["status"] = "cancelled"
            latest_state["cancelled"] = True
            latest_state["completed_count"] = completed_count
            latest_state["total_count"] = required_count
            latest_state["locked_at"] = None
            latest_state["heartbeat_at"] = None
            store.put(sid, "generation_state", latest_state)
            return jsonify({
                "status": "cancelled",
                "completed": completed_count,
                "total": required_count,
                "progress_percent": 100,
                "message": "Generation was cancelled.",
            })

        # Validate and assemble paper
        from backend.ai.validators import validate_question
        for q in questions:
            r = validate_question(q)
            q.validation_status = "valid" if r.is_valid else "invalid"

        from backend.app.ai.services.paper_assembler import assemble_paper
        paper = assemble_paper(
            [q.model_dump() for q in questions],
            blueprint,
            subject=blueprint.get("subject", effective_syllabus.get("subject", "")),
            syllabus=effective_syllabus,
        )
        paper_dict = paper.model_dump()
        paper_dict["syllabus"] = effective_syllabus

        fallback_used = any(q.metadata.get("used_local_fallback") for q in questions)
        rate_limited = any(q.metadata.get("rate_limited") for q in questions)
        fallback_count = sum(1 for q in questions if q.metadata.get("generation_source") == "fallback")

        rate_limit_msg = "The AI provider is rate limited. Some questions used the backup generator. Try again in a minute."
        default_fallback_msg = (
            "One or more questions used local fallback generation — the LLM provider was unavailable. "
            "Check server logs for details."
        )
        user_msg = rate_limit_msg if rate_limited else default_fallback_msg

        gen_state = store.get(sid, "generation_state") or {}
        if gen_state.get("cancelled") or gen_state.get("status") == "cancelled":
            gen_state["status"] = "cancelled"
            gen_state["cancelled"] = True
            gen_state["completed_count"] = completed_count
            gen_state["total_count"] = required_count
            gen_state["locked_at"] = None
            gen_state["heartbeat_at"] = None
            store.put(sid, "generation_state", gen_state)
            return jsonify({
                "status": "cancelled",
                "completed": completed_count,
                "total": required_count,
                "progress_percent": 100,
                "message": "Generation was cancelled.",
            })

        gen_state["status"] = "completed"
        gen_state["completed_count"] = completed_count
        gen_state["locked_at"] = None
        gen_state["heartbeat_at"] = None

        store.put_many(sid, {
            "generated_questions": [q.model_dump() for q in questions],
            "assembled_paper": paper_dict,
            "fallback_used": fallback_used,
            "fallback_message": user_msg if fallback_used else "",
            "generation_state": gen_state,
        })
        store.delete(sid, "export_artifacts_signature")

        if fallback_used:
            _logger.warning(
                "Session %s: local fallback used%s — check LLM_PROVIDER config",
                sid,
                " (RATE LIMITED)" if rate_limited else "",
            )

        _logger.info(
            "Session %s: paper assembled — %d displayed / %d required / %d marks%s",
            sid,
            paper.displayed_question_count,
            paper.required_question_count,
            paper.total_marks,
            " [FALLBACK]" if fallback_used else "",
        )

        resp = {
            "status": "ok",
            "generation_status": "completed",
            "completed": completed_count,
            "total": required_count,
            "progress_percent": 100,
            "fallback_used": fallback_used,
            "rate_limited": rate_limited,
            "fallback_count": fallback_count,
        }
        if fallback_used:
            resp["_warning"] = user_msg
            resp["warning"] = user_msg
            resp["message"] = user_msg
        return jsonify(resp)

    except Exception as exc:
        _logger.exception("Generation error")
        return jsonify({"error": f"Generation error: {exc}"}), 500
    finally:
        _release_session_lock(sid, store)


@bp.post("/generate/cancel")
def cancel_generation():
    """Cancel active question generation."""
    from flask_app.utils import validate_csrf
    if not validate_csrf():
        return jsonify({"error": "Invalid or missing CSRF token."}), 403

    sid = get_sid()
    store = get_store()
    if not sid:
        return jsonify({"error": "No active session."}), 400

    gen_state = store.get(sid, "generation_state") or {}
    gen_state["cancelled"] = True
    gen_state["status"] = "cancelled"
    gen_state["locked_at"] = None
    gen_state["heartbeat_at"] = None
    store.put(sid, "generation_state", gen_state)
    with _ACTIVE_SIDS_LOCK:
        _ACTIVE_GENERATION_SIDS.discard(sid)

    completed = int(gen_state.get("completed_count", 0))
    total = int(gen_state.get("total_count", 0))
    return jsonify({
        "status": "cancelled",
        "completed": completed,
        "total": total,
        "message": "Generation stopped.",
    })


@bp.get("/generate/status")
def generation_status():
    """Pollable endpoint for live generation progress, current batch info, and status."""
    sid = get_sid()
    store = get_store()
    if not sid:
        return jsonify({"status": "idle", "completed": 0, "total": 0})
    gen_state = store.get(sid, "generation_state") or {}
    status = gen_state.get("status", "idle")
    completed = int(gen_state.get("completed_count", 0))
    total = int(gen_state.get("total_count", 0))
    current_batch = gen_state.get("current_batch")
    if current_batch and isinstance(current_batch, dict):
        if completed == 0 and current_batch.get("completed") is not None:
            completed = int(current_batch["completed"])
        if total == 0 and current_batch.get("total") is not None:
            total = int(current_batch["total"])
    pct = int(completed / max(total, 1) * 100) if total else 0
    return jsonify({
        "status": status,
        "completed": completed,
        "total": total,
        "progress_percent": pct,
        "current_batch": current_batch,
    })



@bp.post("/generate/reset")
def reset_generation():
    """Start over: clears generation state, lock, and questions."""
    from flask_app.utils import validate_csrf
    if not validate_csrf():
        return jsonify({"error": "Invalid or missing CSRF token."}), 403

    sid = get_sid()
    if not sid:
        return jsonify({"error": "No active session."}), 400
    store = get_store()

    with _ACTIVE_SIDS_LOCK:
        _ACTIVE_GENERATION_SIDS.discard(sid)

    store.delete(sid, "generation_state")
    store.delete(sid, "generated_questions")
    store.delete(sid, "assembled_paper")
    store.delete(sid, "fallback_used")
    store.delete(sid, "fallback_message")
    store.delete(sid, "export_artifacts_signature")
    return jsonify({"status": "ok", "message": "Generation reset."})


@bp.post("/generate/retry-fallback")
def retry_fallback():
    """Regenerate only questions that used the backup/fallback generator."""
    from flask_app.utils import validate_csrf
    if not validate_csrf():
        return jsonify({"error": "Invalid or missing CSRF token."}), 403

    sid = get_sid()
    store = get_store()
    paper = store.get(sid, "assembled_paper") if sid else None
    blueprint = store.get(sid, "blueprint") if sid else None
    syllabus = store.get(sid, "syllabus") if sid else None
    if not paper or not blueprint or not syllabus:
        return jsonify({"error": "No paper, blueprint, or syllabus found in session."}), 400

    selected_units = store.get(sid, "selected_units") if sid else None
    selected_topics = store.get(sid, "selected_topics") if sid else None
    from flask_app.utils import get_effective_syllabus
    effective_syllabus = get_effective_syllabus(syllabus, selected_units, selected_topics)

    raw_questions = store.get(sid, "generated_questions") or []
    if not raw_questions:
        raw_questions = [q for sec in paper.get("sections", []) for q in sec.get("questions", [])]

    from backend.app.schemas import QuestionModel
    from backend.ai.hybrid_engine import regenerate_fallback_questions

    model_questions = [QuestionModel(**q) if isinstance(q, dict) else q for q in raw_questions]

    def check_cancelled() -> bool:
        s = store.get(sid, "generation_state") or {}
        return bool(s.get("cancelled") or s.get("status") == "cancelled")

    updated_questions, retried_count, succeeded_count = regenerate_fallback_questions(
        model_questions,
        blueprint=blueprint,
        syllabus=effective_syllabus,
        subject=blueprint.get("subject", effective_syllabus.get("subject", "")),
        max_wall_clock_seconds=38.0,
        check_cancelled=check_cancelled,
    )

    from backend.ai.validators import validate_question
    for q in updated_questions:
        v = validate_question(q)
        q.validation_status = "valid" if v.is_valid else "invalid"

    from backend.app.ai.services.paper_assembler import assemble_paper
    new_paper = assemble_paper(
        [q.model_dump() for q in updated_questions],
        blueprint,
        subject=blueprint.get("subject", effective_syllabus.get("subject", "")),
        syllabus=effective_syllabus,
    )
    paper_dict = new_paper.model_dump()
    paper_dict["syllabus"] = effective_syllabus

    remaining_fallback = sum(
        1 for q in updated_questions
        if (q.metadata or {}).get("generation_source") == "fallback"
    )
    fallback_used = (remaining_fallback > 0)

    store.put_many(sid, {
        "generated_questions": [q.model_dump() for q in updated_questions],
        "assembled_paper": paper_dict,
        "fallback_used": fallback_used,
        "fallback_message": (
            f"{remaining_fallback} question(s) still use the backup generator."
            if fallback_used else ""
        ),
    })
    store.delete(sid, "export_artifacts_signature")

    return jsonify({
        "status": "ok",
        "retried_count": retried_count,
        "succeeded_count": succeeded_count,
        "remaining_fallback": remaining_fallback,
        "fallback_used": fallback_used,
        "message": (
            f"Retried {retried_count} question(s); {succeeded_count} replaced with AI generation."
            if succeeded_count > 0 else f"Retried {retried_count} question(s); backup generator was kept."
        ),
    })


@bp.post("/review/save-to-bank")
def save_to_bank():
    """Save an assembled paper question to the current user's question bank."""
    from flask_app.utils import validate_csrf
    if not validate_csrf():
        return jsonify({"error": "Invalid or missing CSRF token."}), 403

    sid = get_sid()
    store = get_store()
    paper = store.get(sid, "assembled_paper") if sid else None
    if not paper:
        return jsonify({"error": "No assembled paper in session."}), 400

    data = request.get_json(silent=True) or {}
    try:
        sec_idx = int(data.get("section_idx"))
        q_idx = int(data.get("question_idx"))
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid section or question index."}), 400

    sections = paper.get("sections", [])
    if sec_idx < 0 or sec_idx >= len(sections):
        return jsonify({"error": "Section index out of range."}), 404
    questions = sections[sec_idx].get("questions", [])
    if q_idx < 0 or q_idx >= len(questions):
        return jsonify({"error": "Question index out of range."}), 404

    target_q = questions[q_idx]
    q_text = str(target_q.get("question_text", "")).strip()
    if not q_text:
        return jsonify({"error": "Question text is empty."}), 400

    owner_id = get_owner_id()

    from sqlalchemy import or_
    from backend.app.ai.services.duplicate_checker import is_duplicate
    from backend.app.db.models import Question as QuestionRecord
    from backend.app.db.session import SessionLocal

    with SessionLocal() as db:
        existing_records = db.query(QuestionRecord).filter(
            or_(QuestionRecord.owner_id == owner_id, QuestionRecord.owner_id.is_(None))
        ).all()
        existing_texts = [r.question_text for r in existing_records if r.question_text]
        is_dup, sim_score = is_duplicate(q_text, existing_texts)
        if is_dup:
            return jsonify({
                "error": f"This question already exists in your question bank (similarity: {sim_score:.2f})."
            }), 400

        new_record = QuestionRecord(
            owner_id=owner_id,
            subject=target_q.get("subject") or paper.get("subject", ""),
            unit=target_q.get("unit", ""),
            topic=target_q.get("topic", ""),
            question_text=q_text,
            question_type=target_q.get("question_type", "SHORT_ANSWER"),
            marks=int(target_q.get("marks", 1)),
            difficulty=str(target_q.get("difficulty", "MEDIUM")).upper(),
            bloom_level=str(target_q.get("bloom_level", "UNDERSTAND")).upper(),
            source="user",
            options=target_q.get("options") or None,
            correct_answer=target_q.get("correct_answer") or None,
            explanation=target_q.get("explanation") or None,
            validation_status="valid",
            metadata_json={"source": "user", "saved_from_review": True},
        )
        db.add(new_record)
        db.commit()

    return jsonify({"status": "ok", "message": "Question saved to bank successfully."})


@bp.post("/review/replace-question")
def replace_question():
    """Replace an existing question in the assembled paper with a user-supplied question."""
    from flask_app.utils import validate_csrf
    if not validate_csrf():
        return jsonify({"error": "Invalid or missing CSRF token."}), 403

    sid = get_sid()
    store = get_store()
    paper = store.get(sid, "assembled_paper") if sid else None
    blueprint = store.get(sid, "blueprint") if sid else None
    if not paper or not blueprint:
        return jsonify({"error": "No paper or blueprint found in session."}), 400

    data = request.get_json(silent=True) or {}
    try:
        sec_idx = int(data.get("section_idx"))
        q_idx = int(data.get("question_idx"))
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid section or question index."}), 400

    sections = paper.get("sections", [])
    if sec_idx < 0 or sec_idx >= len(sections):
        return jsonify({"error": "Section index out of range."}), 404
    questions = sections[sec_idx].get("questions", [])
    if q_idx < 0 or q_idx >= len(questions):
        return jsonify({"error": "Question index out of range."}), 404

    target_q = questions[q_idx]

    # READ LOCKED FIELDS FROM STORED SLOT — NEVER TRUST BROWSER FOR THESE
    locked_marks = int(target_q.get("marks", 1))
    locked_qtype = str(target_q.get("question_type", "SHORT_ANSWER")).upper()
    locked_unit = str(target_q.get("unit", ""))
    locked_topic = str(target_q.get("topic", ""))
    locked_qnum = target_q.get("question_number")
    locked_is_alt = bool(target_q.get("is_alternative", False))
    locked_pair_id = target_q.get("pair_id")
    locked_sec_name = target_q.get("section_name", sections[sec_idx].get("title", ""))

    raw_text = str(data.get("question_text", "")).strip()
    if not raw_text:
        return jsonify({"error": "Question text cannot be empty."}), 400

    from backend.ai.hybrid_engine import strip_marks_from_text
    new_text = strip_marks_from_text(raw_text)
    if not new_text:
        return jsonify({"error": "Question text cannot be empty."}), 400

    user_diff = str(data.get("difficulty") or target_q.get("difficulty", "MEDIUM")).upper()
    user_bloom = str(data.get("bloom_level") or target_q.get("bloom_level", "UNDERSTAND")).upper()

    options = None
    correct_answer = None
    if locked_qtype == "MCQ":
        from flask_app.routes.questions import _format_options_and_answer, _parse_mcq_options
        raw_opts = data.get("options")
        if isinstance(raw_opts, list):
            opts_list = [str(x).strip() for x in raw_opts if str(x).strip()]
        else:
            opts_list = _parse_mcq_options(str(raw_opts or ""))
            if len(opts_list) != 4:
                opt_a = str(data.get("option_a", "")).strip()
                opt_b = str(data.get("option_b", "")).strip()
                opt_c = str(data.get("option_c", "")).strip()
                opt_d = str(data.get("option_d", "")).strip()
                if opt_a and opt_b and opt_c and opt_d:
                    opts_list = [opt_a, opt_b, opt_c, opt_d]

        if len(opts_list) != 4:
            return jsonify({"error": "MCQ questions require exactly 4 non-empty options."}), 400
        raw_ans = str(data.get("correct_answer", "")).strip()
        options, correct_answer = _format_options_and_answer(opts_list, raw_ans)
        if not correct_answer:
            return jsonify({"error": "MCQ questions require a valid correct answer."}), 400

    # Duplicate check against other questions in the paper
    from backend.app.ai.services.duplicate_checker import is_duplicate
    other_texts = []
    for s_i, sec in enumerate(sections):
        for q_i, q in enumerate(sec.get("questions", [])):
            if s_i == sec_idx and q_i == q_idx:
                continue
            txt = q.get("question_text")
            if txt:
                other_texts.append(txt)

    is_dup, sim_score = is_duplicate(new_text, other_texts)
    if is_dup:
        return jsonify({
            "error": f"Replacement question is duplicate or too similar to another question in this paper (similarity: {sim_score:.2f})."
        }), 400

    # Validate candidate model against slot allocation
    from backend.ai.validators import validate_question
    from backend.app.schemas import QuestionModel

    candidate = QuestionModel(
        question_text=new_text,
        question_type=locked_qtype,
        marks=locked_marks,
        unit=locked_unit,
        topic=locked_topic,
        subject=target_q.get("subject") or paper.get("subject", ""),
        difficulty=user_diff,
        bloom_level=user_bloom,
        source="user",
        options=options,
        correct_answer=correct_answer,
        explanation=str(data.get("explanation", "")).strip() or None,
        question_number=locked_qnum,
        is_alternative=locked_is_alt,
        pair_id=locked_pair_id,
        section_name=locked_sec_name,
        validation_status="valid",
        metadata={**(target_q.get("metadata") or {}), "source": "user", "user_edited": True},
    )

    slot_spec = {
        "marks": locked_marks,
        "question_type": locked_qtype,
        "unit": locked_unit,
        "topic": locked_topic,
        "section_name": locked_sec_name,
    }
    v_res = validate_question(candidate, slot=slot_spec)
    if not v_res.is_valid:
        err_msgs = [i.message for i in v_res.issues]
        return jsonify({"error": "Validation failed: " + "; ".join(err_msgs)}), 400

    # Optional: also save to bank if explicitly requested
    also_save = bool(data.get("also_save_to_bank", False))
    bank_note = ""
    if also_save:
        owner_id = get_owner_id()
        from sqlalchemy import or_
        from backend.app.db.models import Question as QuestionRecord
        from backend.app.db.session import SessionLocal

        with SessionLocal() as db:
            bank_records = db.query(QuestionRecord).filter(
                or_(QuestionRecord.owner_id == owner_id, QuestionRecord.owner_id.is_(None))
            ).all()
            b_texts = [r.question_text for r in bank_records if r.question_text]
            is_bank_dup, _ = is_duplicate(new_text, b_texts)
            if not is_bank_dup:
                db_record = QuestionRecord(
                    owner_id=owner_id,
                    subject=candidate.subject or paper.get("subject", ""),
                    unit=locked_unit,
                    topic=locked_topic,
                    question_text=new_text,
                    question_type=locked_qtype,
                    marks=locked_marks,
                    difficulty=user_diff,
                    bloom_level=user_bloom,
                    source="user",
                    options=options,
                    correct_answer=correct_answer,
                    explanation=candidate.explanation,
                    validation_status="valid",
                    metadata_json={"source": "user", "saved_from_review": True},
                )
                db.add(db_record)
                db.commit()
                bank_note = " Also saved to your question bank."
            else:
                bank_note = " Note: Question was already in your bank (not saved again)."

    # Update paper in session
    candidate_dict = candidate.model_dump()
    sections[sec_idx]["questions"][q_idx] = candidate_dict

    # Check Bloom distribution warning
    warning_msg = None
    target_bloom_dist = blueprint.get("bloom_distribution", {})
    if target_bloom_dist:
        from backend.app.ai.services.bloom_checker import validate_bloom_distribution
        all_paper_non_alt = [
            q for s in sections for q in s.get("questions", []) if not q.get("is_alternative")
        ]
        b_check = validate_bloom_distribution(target_bloom_dist, all_paper_non_alt)
        if not b_check["is_valid"]:
            mismatches = []
            for lvl, info in b_check.get("distribution", {}).items():
                if abs(info.get("actual", 0) - info.get("expected_count", 0)) > 1:
                    mismatches.append(f"{lvl}: {info.get('actual')} actual vs {info.get('expected_count')} expected")
            warning_msg = (
                f"Note: Replacement altered Bloom distribution ({'; '.join(mismatches)}). Paper accepted."
                if mismatches else "Note: Replacement altered Bloom distribution. Paper accepted."
            )
        if "validation" in paper and isinstance(paper["validation"], dict):
            paper["validation"]["bloom_distribution"] = b_check

    store.put(sid, "assembled_paper", paper)

    # Sync generated_questions in store
    gen_qs = store.get(sid, "generated_questions") or []
    updated_gen = False
    for i, gq in enumerate(gen_qs):
        if gq.get("question_text") == target_q.get("question_text"):
            gen_qs[i] = candidate_dict
            updated_gen = True
            break
    if not updated_gen:
        gen_qs.append(candidate_dict)
    store.put(sid, "generated_questions", gen_qs)
    store.delete(sid, "export_artifacts_signature")

    final_msg = "Question replaced successfully." + bank_note
    if warning_msg:
        final_msg += f" ({warning_msg})"

    return jsonify({
        "status": "ok",
        "question": candidate_dict,
        "warning": warning_msg,
        "message": final_msg,
    })


@bp.post("/review/regenerate-question")
def regenerate_question():
    """Regenerate a single question using the LLM for that slot without changing other questions."""
    from flask_app.utils import validate_csrf
    if not validate_csrf():
        return jsonify({"error": "Invalid or missing CSRF token."}), 403

    sid = get_sid()
    store = get_store()
    paper = store.get(sid, "assembled_paper") if sid else None
    blueprint = store.get(sid, "blueprint") if sid else None
    syllabus = store.get(sid, "syllabus") if sid else None
    if not paper or not blueprint or not syllabus:
        return jsonify({"error": "No paper, blueprint, or syllabus found in session."}), 400

    data = request.get_json(silent=True) or {}
    try:
        sec_idx = int(data.get("section_idx"))
        q_idx = int(data.get("question_idx"))
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid section or question index."}), 400

    sections = paper.get("sections", [])
    if sec_idx < 0 or sec_idx >= len(sections):
        return jsonify({"error": "Section index out of range."}), 404
    questions = sections[sec_idx].get("questions", [])
    if q_idx < 0 or q_idx >= len(questions):
        return jsonify({"error": "Question index out of range."}), 404

    target_q = questions[q_idx]

    # Locked slot parameters from current question
    slot_spec = {
        "marks": int(target_q.get("marks", 1)),
        "question_type": str(target_q.get("question_type", "SHORT_ANSWER")).upper(),
        "unit": str(target_q.get("unit", "")),
        "topic": str(target_q.get("topic", "")),
        "difficulty": str(target_q.get("difficulty", "MEDIUM")).upper(),
        "bloom_level": str(target_q.get("bloom_level", "UNDERSTAND")).upper(),
        "section_name": target_q.get("section_name", sections[sec_idx].get("title", "")),
        "question_number": target_q.get("question_number"),
        "is_alternative": bool(target_q.get("is_alternative", False)),
        "choice_group_id": target_q.get("choice_group_id") or target_q.get("pair_id"),
        "slot_id": target_q.get("id"),
    }

    # Collect other question texts in paper to avoid collisions
    other_texts = []
    for s_i, sec in enumerate(sections):
        for q_i, q in enumerate(sec.get("questions", [])):
            if s_i == sec_idx and q_i == q_idx:
                continue
            txt = q.get("question_text")
            if txt:
                other_texts.append(txt)

    from flask_app.utils import get_effective_syllabus
    selected_units = store.get(sid, "selected_units") if sid else None
    selected_topics = store.get(sid, "selected_topics") if sid else None
    effective_syllabus = get_effective_syllabus(syllabus, selected_units, selected_topics)
    subject_context = blueprint.get("subject", effective_syllabus.get("subject", "General Course"))

    from backend.ai.hybrid_engine import regenerate_single_slot_question
    new_qm = regenerate_single_slot_question(
        slot=slot_spec,
        subject_context=subject_context,
        syllabus=effective_syllabus,
        existing_texts=other_texts,
        old_question_text=target_q.get("question_text"),
    )

    candidate_dict = new_qm.model_dump()
    sections[sec_idx]["questions"][q_idx] = candidate_dict
    store.put(sid, "assembled_paper", paper)

    # Sync generated_questions list
    gen_qs = store.get(sid, "generated_questions") or []
    updated_gen = False
    for i, gq in enumerate(gen_qs):
        if gq.get("question_text") == target_q.get("question_text") or (gq.get("id") and gq.get("id") == target_q.get("id")):
            gen_qs[i] = candidate_dict
            updated_gen = True
            break
    if not updated_gen:
        gen_qs.append(candidate_dict)
    store.put(sid, "generated_questions", gen_qs)
    store.delete(sid, "export_artifacts_signature")

    return jsonify({
        "status": "ok",
        "question": candidate_dict,
        "message": f"Q{slot_spec['question_number']} regenerated successfully!",
    })



@bp.post("/review/save-paper")
def save_paper():
    """Save current assembled paper from session to SQLite papers table."""
    from flask_app.utils import validate_csrf
    if not validate_csrf():
        return jsonify({"error": "Invalid or missing CSRF token."}), 403

    sid = get_sid()
    store = get_store()
    paper = store.get(sid, "assembled_paper") if sid else None
    if not paper:
        return jsonify({"error": "No assembled paper in session to save."}), 400

    owner_id = get_owner_id()
    fallback_used = bool(store.get(sid, "fallback_used", False))
    if not fallback_used and paper:
        for section in paper.get("sections", []):
            for q in section.get("questions", []):
                if isinstance(q.get("metadata"), dict) and q["metadata"].get("used_local_fallback"):
                    fallback_used = True
                    break

    from backend.app.db.models import Paper as PaperRecord
    from backend.app.db.session import SessionLocal

    try:
        with SessionLocal() as db:
            paper_record = PaperRecord(
                owner_id=owner_id,
                title=str(paper.get("title") or paper.get("exam_name") or "Question Paper").strip(),
                subject=str(paper.get("subject", "")).strip(),
                semester=str(paper.get("semester", "")).strip(),
                total_marks=int(paper.get("total_marks", 0)),
                question_count=int(paper.get("displayed_question_count", paper.get("question_count", 0))),
                fallback_used=fallback_used,
                payload=paper,
            )
            db.add(paper_record)
            db.commit()
            db.refresh(paper_record)
            saved_id = paper_record.id
    except Exception as exc:
        _logger.exception("Failed to save paper to database")
        return jsonify({"error": f"Failed to save paper: {exc}"}), 500

    return jsonify({
        "status": "ok",
        "paper_id": saved_id,
        "message": "Paper successfully saved to your Saved Papers archive.",
    })


