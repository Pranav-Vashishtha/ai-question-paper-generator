"""Generate, validate, assemble (AJAX POST); review page (GET template)."""
from __future__ import annotations

import logging

from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for

from flask_app.utils import get_owner_id, get_sid, get_store

bp = Blueprint("generation", __name__)
_logger = logging.getLogger(__name__)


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
    if paper:
        for section in paper.get("sections", []):
            for q in section.get("questions", []):
                if isinstance(q.get("metadata"), dict) and q["metadata"].get("used_local_fallback"):
                    fallback_used = True
                    if q["metadata"].get("rate_limited"):
                        fallback_message = "The AI provider is rate limited. Some questions used the backup generator. Try again in a minute."
                    break

    return render_template(
        "paper_review.html",
        blueprint=blueprint,
        syllabus=effective_syllabus,
        paper=paper,
        fallback_used=fallback_used,
        fallback_message=fallback_message,
    )


@bp.post("/generate")
def generate():
    """
    AJAX — runs the full generate → validate → assemble pipeline.
    Reads syllabus + blueprint from session; stores results back.
    Returns JSON; frontend reloads /review on success.
    """
    from flask_app.utils import validate_csrf
    if not validate_csrf():
        return jsonify({"error": "Invalid or missing CSRF token."}), 403

    sid = get_sid()
    store = get_store()

    syllabus = store.get(sid, "syllabus") if sid else None
    blueprint = store.get(sid, "blueprint") if sid else None

    if not syllabus:
        return jsonify({"error": "No syllabus in session. Upload one first."}), 400
    if not blueprint:
        return jsonify({"error": "No validated blueprint. Configure one first."}), 400

    selected_units = store.get(sid, "selected_units") if sid else None
    selected_topics = store.get(sid, "selected_topics") if sid else None
    from flask_app.utils import get_effective_syllabus
    effective_syllabus = get_effective_syllabus(syllabus, selected_units, selected_topics)

    from backend.app.schemas import QuestionGenerationRequest
    required_count = sum(
        int(s.get("required_question_count", s.get("question_count", 0)))
        for s in blueprint.get("sections", [])
    )
    try:
        gen_req = QuestionGenerationRequest(
            subject=blueprint.get("subject", effective_syllabus.get("subject", "")),
            syllabus=effective_syllabus, blueprint=blueprint,
            question_count=required_count, existing_questions=[],
            owner_id=get_owner_id(),
        )
    except Exception as exc:
        return jsonify({"error": f"Invalid parameters: {exc}"}), 422

    # Generate
    try:
        from backend.ai.hybrid_engine import generate_question_batch
        questions = generate_question_batch(gen_req)
    except Exception as exc:
        _logger.exception("Generation failed")
        return jsonify({"error": f"Generation failed: {exc}"}), 500

    if not questions:
        return jsonify({"error": "Generation returned no questions."}), 500

    fallback_used = any(q.metadata.get("used_local_fallback") for q in questions)
    rate_limited = any(q.metadata.get("rate_limited") for q in questions)

    rate_limit_msg = "The AI provider is rate limited. Some questions used the backup generator. Try again in a minute."
    default_fallback_msg = (
        "One or more questions used local fallback generation — the LLM provider was unavailable. "
        "Check server logs for details."
    )
    user_msg = rate_limit_msg if rate_limited else default_fallback_msg

    if fallback_used:
        _logger.warning("Session %s: local fallback used%s — check LLM_PROVIDER config", sid, " (RATE LIMITED)" if rate_limited else "")

    # Validate
    try:
        from backend.ai.validators import validate_question
        for q in questions:
            r = validate_question(q)
            q.validation_status = "valid" if r.is_valid else "invalid"
    except Exception as exc:
        _logger.exception("Validation step failed")
        return jsonify({"error": f"Validation failed: {exc}"}), 500

    # Assemble
    try:
        from backend.app.ai.services.paper_assembler import assemble_paper
        paper = assemble_paper(
            [q.model_dump() for q in questions],
            blueprint,
            subject=blueprint.get("subject", effective_syllabus.get("subject", "")),
            syllabus=effective_syllabus,
        )
    except Exception as exc:
        _logger.exception("Assembly failed")
        return jsonify({"error": f"Assembly failed: {exc}"}), 500

    paper_dict = paper.model_dump()
    paper_dict["syllabus"] = effective_syllabus

    store.put_many(sid, {
        "generated_questions": [q.model_dump() for q in questions],
        "assembled_paper": paper_dict,
        "fallback_used": fallback_used,
        "fallback_message": user_msg if fallback_used else "",
    })
    store.delete(sid, "export_artifacts_signature")

    _logger.info("Session %s: paper assembled — %d displayed / %d required / %d marks%s",
                 sid, paper.displayed_question_count, paper.required_question_count,
                 paper.total_marks, " [FALLBACK]" if fallback_used else "")

    resp = {"status": "ok", "fallback_used": fallback_used, "rate_limited": rate_limited}
    if fallback_used:
        resp["_warning"] = user_msg
        resp["warning"] = user_msg
        resp["message"] = user_msg
    return jsonify(resp)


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


