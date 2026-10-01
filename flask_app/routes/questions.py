"""Question bank — list (HTML), search (AJAX JSON), add manual, and CSV import."""
from __future__ import annotations

import csv
import io
import json
import logging
import re

from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for
from sqlalchemy import or_

from backend.app.db.models import Question as QuestionRecord
from backend.app.db.session import SessionLocal
from backend.app.schemas import QuestionModel
from flask_app.utils import get_owner_id

bp = Blueprint("questions", __name__)
_logger = logging.getLogger(__name__)

MAX_CSV_SIZE = 1 * 1024 * 1024  # 1 MB
MAX_CSV_ROWS = 1000
ALLOWED_QTYPES = {
    "MCQ", "SHORT_ANSWER", "LONG_ANSWER", "VERY_SHORT_ANSWER",
    "DESCRIPTIVE", "NUMERICAL", "PROBLEM_SOLVING", "CASE_BASED", "TRUE_FALSE"
}


def _to_model(r: QuestionRecord) -> dict:
    return QuestionModel(
        id=str(r.id),
        question_text=r.question_text,
        question_type=r.question_type,
        marks=r.marks,
        unit=r.unit,
        topic=r.topic,
        subject=r.subject or "",
        owner_id=r.owner_id,
        difficulty=r.difficulty,
        bloom_level=r.bloom_level,
        source=r.source,
        options=r.options or None,
        correct_answer=r.correct_answer or None,
        explanation=r.explanation or None,
        validation_status=r.validation_status,
        metadata=r.metadata_json or {},
    ).model_dump()


def _parse_mcq_options(raw: str) -> list[str]:
    raw = (raw or "").strip()
    if not raw:
        return []
    if raw.startswith("[") and raw.endswith("]"):
        try:
            val = json.loads(raw)
            if isinstance(val, list):
                parts = [str(x).strip() for x in val if str(x).strip()]
                if len(parts) == 4:
                    return parts
        except Exception:
            pass
    for sep in ["|", ";", "\n"]:
        if sep in raw:
            parts = [p.strip() for p in raw.split(sep) if p.strip()]
            if len(parts) == 4:
                return parts
    return []


def _format_options_and_answer(opts: list[str], ans: str) -> tuple[list[str], str]:
    formatted: list[str] = []
    for idx, opt in enumerate(opts[:4]):
        opt_str = opt.strip()
        prefix = f"{chr(65 + idx)}) "
        if not re.match(r"^[A-D][\)\.]\s*", opt_str, re.IGNORECASE):
            opt_str = f"{prefix}{opt_str}"
        formatted.append(opt_str)

    ans_clean = (ans or "").strip().upper()
    resolved_ans = ""
    if ans_clean in ("A", "B", "C", "D"):
        idx = ord(ans_clean) - ord("A")
        resolved_ans = formatted[idx]
    else:
        for opt in formatted:
            if ans and (ans.lower() in opt.lower() or opt.lower() in ans.lower()):
                resolved_ans = opt
                break
    if not resolved_ans and formatted:
        resolved_ans = formatted[0]
    return formatted, resolved_ans


@bp.get("/questions")
def question_bank():
    owner_id = get_owner_id()
    try:
        with SessionLocal() as db:
            records = (
                db.query(QuestionRecord)
                .filter(or_(QuestionRecord.owner_id == owner_id, QuestionRecord.owner_id.is_(None)))
                .order_by(QuestionRecord.created_at.desc())
                .all()
            )
            questions = [_to_model(r) for r in records]
    except Exception:
        _logger.exception("Failed to load question bank")
        questions = []
    units = sorted({str(q.get("unit", "")).strip() for q in questions if q.get("unit")})
    subjects = sorted({str(q.get("subject", "")).strip() for q in questions if q.get("subject")})
    return render_template("question_bank.html", questions=questions, units=units, subjects=subjects)


@bp.post("/questions/search")
def question_search():
    """AJAX — returns JSON list of matching questions."""
    payload = request.get_json(silent=True) or {}
    keyword = str(payload.get("keyword", "")).strip()
    unit_filter = str(payload.get("unit", "")).strip()
    subject_filter = str(payload.get("subject", "")).strip()
    owner_id = get_owner_id()

    try:
        with SessionLocal() as db:
            q = db.query(QuestionRecord).filter(
                or_(QuestionRecord.owner_id == owner_id, QuestionRecord.owner_id.is_(None))
            )
            if subject_filter:
                q = q.filter(QuestionRecord.subject.ilike(f"%{subject_filter}%"))
            if keyword:
                pat = f"%{keyword}%"
                q = q.filter(or_(
                    QuestionRecord.question_text.ilike(pat),
                    QuestionRecord.topic.ilike(pat),
                ))
            if unit_filter:
                q = q.filter(QuestionRecord.unit == unit_filter)

            records = q.order_by(QuestionRecord.created_at.desc()).all()
            questions = [_to_model(r) for r in records]
    except Exception as exc:
        _logger.exception("Question search failed")
        return jsonify({"error": str(exc)}), 500

    return jsonify({"questions": questions, "count": len(questions)})


def _fail(msg: str, status_code: int = 400, is_json: bool = False):
    if is_json:
        return jsonify({"error": msg}), status_code
    flash(msg, "error")
    return redirect(url_for("questions.question_bank"))


@bp.post("/questions/add")
def add_question():
    """Add a question to the user's question bank."""
    from flask_app.utils import validate_csrf
    is_json = request.is_json
    if not validate_csrf():
        return _fail("Invalid or missing CSRF token.", 403, is_json)

    owner_id = get_owner_id()
    data = request.get_json(silent=True) if is_json else request.form

    question_text = str(data.get("question_text", "")).strip()
    if not question_text:
        return _fail("Question text is required and cannot be empty.", 400, is_json)

    subject = str(data.get("subject", "")).strip()
    if not subject:
        return _fail("Subject is required and cannot be empty.", 400, is_json)

    try:
        marks = int(data.get("marks", 1))
        if marks <= 0:
            raise ValueError("Marks must be positive.")
    except (TypeError, ValueError):
        return _fail("Marks must be a positive integer.", 400, is_json)

    q_type = str(data.get("question_type", "SHORT_ANSWER")).upper().strip()
    if q_type not in ALLOWED_QTYPES:
        q_type = "SHORT_ANSWER"

    options = None
    correct_answer = None
    if q_type == "MCQ":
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
            return _fail("MCQ questions require exactly 4 non-empty options.", 400, is_json)

        raw_ans = str(data.get("correct_answer", "")).strip()
        options, correct_answer = _format_options_and_answer(opts_list, raw_ans)

    record = QuestionRecord(
        owner_id=owner_id,
        subject=str(data.get("subject", "")).strip(),
        unit=str(data.get("unit", "")).strip(),
        topic=str(data.get("topic", "")).strip(),
        question_text=question_text,
        question_type=q_type,
        marks=marks,
        difficulty=str(data.get("difficulty", "MEDIUM")).upper(),
        bloom_level=str(data.get("bloom_level", "UNDERSTAND")).upper(),
        source="user",
        options=options,
        correct_answer=correct_answer,
        explanation=str(data.get("explanation", "")).strip() or None,
        validation_status="valid",
        metadata_json={"source": "user", "added_by": "owner"},
    )

    try:
        with SessionLocal() as db:
            db.add(record)
            db.commit()
            db.refresh(record)
            created = _to_model(record)
    except Exception as exc:
        _logger.exception("Failed to add question")
        return _fail(f"Failed to save question: {exc}", 500, is_json)

    if is_json:
        return jsonify({"status": "ok", "question": created})
    flash("Question successfully added to your question bank.", "success")
    return redirect(url_for("questions.question_bank"))


@bp.post("/questions/import")
def import_csv():
    """Import questions from a CSV file scoped to the current user."""
    from flask_app.utils import validate_csrf
    is_json = request.is_json or (request.headers.get("X-Requested-With") == "XMLHttpRequest")
    if not validate_csrf():
        return _fail("Invalid or missing CSRF token.", 403, is_json)

    owner_id = get_owner_id()

    if "file" not in request.files:
        return _fail("No file selected.", 400, is_json)

    uploaded_file = request.files["file"]
    filename = (uploaded_file.filename or "").lower()
    if not filename.endswith(".csv"):
        return _fail("Only .csv files are supported for import.", 400, is_json)

    content = uploaded_file.read()
    if len(content) > MAX_CSV_SIZE:
        limit_mb = MAX_CSV_SIZE // (1024 * 1024)
        return _fail(f"File exceeds maximum allowed size of {limit_mb} MB.", 413, is_json)

    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = content.decode("latin-1")
        except Exception as exc:
            return _fail(f"Unable to decode CSV file: {exc}", 400, is_json)

    csv_file = io.StringIO(text)
    reader = csv.DictReader(csv_file)
    if not reader.fieldnames:
        return _fail("CSV file is empty or missing headers.", 400, is_json)

    normalized_fields = {fn.strip().lower(): fn for fn in reader.fieldnames if fn}
    if "question_text" not in normalized_fields and "question" not in normalized_fields:
        return _fail("CSV header must include 'question_text' column.", 400, is_json)

    q_text_col = normalized_fields.get("question_text", normalized_fields.get("question"))
    marks_col = normalized_fields.get("marks")
    type_col = normalized_fields.get("question_type", normalized_fields.get("type"))
    unit_col = normalized_fields.get("unit")
    topic_col = normalized_fields.get("topic")
    subject_col = normalized_fields.get("subject")
    diff_col = normalized_fields.get("difficulty")
    bloom_col = normalized_fields.get("bloom_level", normalized_fields.get("bloom"))
    opts_col = normalized_fields.get("options")
    ans_col = normalized_fields.get("correct_answer", normalized_fields.get("answer"))
    expl_col = normalized_fields.get("explanation")

    imported_records: list[QuestionRecord] = []
    errors: list[dict[str, object]] = []
    row_count = 0

    for idx, row in enumerate(reader):
        row_count += 1
        if row_count > MAX_CSV_ROWS:
            msg = f"File exceeded maximum limit of {MAX_CSV_ROWS} rows. Processing stopped."
            errors.append({"row": row_count, "reason": msg})
            break

        row_num = idx + 2
        q_text = (row.get(q_text_col) or "").strip()
        if not q_text:
            errors.append({"row": row_num, "reason": "Missing or empty question_text."})
            continue

        subj = (row.get(subject_col) or "").strip() if subject_col else ""
        if not subj:
            errors.append({"row": row_num, "reason": "Subject is required and cannot be empty."})
            continue

        raw_marks = (row.get(marks_col) or "").strip() if marks_col else "5"
        try:
            marks = int(raw_marks)
            if marks <= 0:
                raise ValueError()
        except (TypeError, ValueError):
            errors.append({"row": row_num, "reason": f"Invalid marks '{raw_marks}'; must be a positive integer."})
            continue

        q_type = ((row.get(type_col) or "").strip().upper()) if type_col else "SHORT_ANSWER"
        if not q_type or q_type not in ALLOWED_QTYPES:
            q_type = "SHORT_ANSWER"

        options = None
        correct_answer = None
        if q_type == "MCQ":
            raw_opts = (row.get(opts_col) or "").strip() if opts_col else ""
            opts_list = _parse_mcq_options(raw_opts)
            if len(opts_list) != 4:
                errors.append({"row": row_num, "reason": "MCQ requires 4 options (e.g. A|B|C|D)."})
                continue
            raw_ans = (row.get(ans_col) or "").strip() if ans_col else ""
            options, correct_answer = _format_options_and_answer(opts_list, raw_ans)

        rec = QuestionRecord(
            owner_id=owner_id,
            subject=(row.get(subject_col) or "").strip() if subject_col else "",
            unit=(row.get(unit_col) or "").strip() if unit_col else "",
            topic=(row.get(topic_col) or "").strip() if topic_col else "",
            question_text=q_text,
            question_type=q_type,
            marks=marks,
            difficulty=((row.get(diff_col) or "").strip().upper()) if diff_col else "MEDIUM",
            bloom_level=((row.get(bloom_col) or "").strip().upper()) if bloom_col else "UNDERSTAND",
            source="user",
            options=options,
            correct_answer=correct_answer,
            explanation=(row.get(expl_col) or "").strip() if expl_col else None,
            validation_status="valid",
            metadata_json={"source": "csv_import", "owner": owner_id},
        )
        imported_records.append(rec)

    if imported_records:
        try:
            with SessionLocal() as db:
                db.add_all(imported_records)
                db.commit()
        except Exception as exc:
            _logger.exception("Failed to commit imported questions")
            return _fail(f"Failed to save imported questions: {exc}", 500, is_json)

    status_msg = f"CSV import complete: {len(imported_records)} question(s) imported, {len(errors)} row(s) rejected."
    if errors:
        _logger.warning("CSV import had %d rejected rows: %s", len(errors), errors[:5])

    if is_json:
        return jsonify({
            "status": "ok",
            "imported": len(imported_records),
            "rejected": len(errors),
            "errors": errors,
            "message": status_msg,
        })

    flash(status_msg, "success" if len(imported_records) > 0 else "error")
    return redirect(url_for("questions.question_bank"))
