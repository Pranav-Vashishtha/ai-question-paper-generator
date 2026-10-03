import json
import logging
import re
import time
from typing import Any

from backend.ai.llm_client import GenerationCancelledError, get_llm_client
from backend.ai.validators import validate_question
from backend.app.schemas import QuestionGenerationRequest, QuestionModel
from backend.app.ai.services.bloom_checker import BLOOM_KEYWORDS, classify_bloom
from backend.app.ai.services.blueprint_engine import validate_blueprint
from backend.app.ai.services.duplicate_checker import is_duplicate
from backend.app.ai.services.retriever import find_relevant_questions
from backend.app.ai.services.slot_generator import generate_slots

logger = logging.getLogger(__name__)

FALLBACK_PHRASINGS = [
    "Explain {topic} in the context of {unit}.",
    "Describe the fundamental principles and operation of {topic} in {unit}.",
    "Discuss the practical applications, key benefits, and challenges of {topic} in {unit}.",
    "Analyze the role and significance of {topic} within {unit}.",
    "Compare the main concepts and techniques associated with {topic} in {unit}.",
]

BLOOM_FALLBACK_PHRASINGS: dict[str, list[str]] = {
    "REMEMBER": [
        "Define {topic} and list its essential characteristics in {unit}.",
        "State and identify the primary purpose of {topic} in {unit}.",
        "Recall the standard definitions and components associated with {topic} in {unit}.",
    ],
    "UNDERSTAND": [
        "Explain {topic} in the context of {unit}.",
        "Describe the fundamental principles and operation of {topic} in {unit}.",
        "Discuss the main concepts, advantages, and limitations of {topic} in {unit}.",
    ],
    "APPLY": [
        "Demonstrate how to apply {topic} to solve a scenario in {unit}.",
        "Solve a practical problem using the techniques of {topic} in {unit}.",
        "Illustrate the application of {topic} in an operational environment within {unit}.",
    ],
    "ANALYZE": [
        "Analyze the role and performance characteristics of {topic} within {unit}.",
        "Differentiate the primary techniques and trade-offs of {topic} in {unit}.",
        "Examine the architectural components and behavior of {topic} in {unit}.",
    ],
    "EVALUATE": [
        "Evaluate the effectiveness and critical trade-offs of {topic} in {unit}.",
        "Assess the advantages and limitations of {topic} implementations in {unit}.",
        "Critique the design decisions associated with {topic} in {unit}.",
    ],
    "CREATE": [
        "Design an effective architecture or solution utilizing {topic} in {unit}.",
        "Develop a comprehensive scheme based on {topic} for {unit}.",
        "Formulate a practical approach to implement {topic} in {unit}.",
    ],
}

_MARKS_PATTERN = re.compile(
    r"""(?ix)
    (?:
        \s*[\(\[]\s*(?:marks?|pts?|points?)\s*[:=]?\s*\d+\s*[\)\]]
      | \s*[\(\[]\s*\d+\s*(?:marks?|pts?|points?)\s*[\)\]]
      | \s*[-–—:]\s*\d+\s*(?:marks?|pts?|points?)\s*$
      | \s*\b\d+\s*(?:marks?|pts?|points?)\s*$
    )
    """
)


def strip_marks_from_text(text: str) -> str:
    """Post-processing to strip accidental marks allocations like '(2 marks)' or '[5 Marks]'."""
    if not text:
        return ""
    cleaned = _MARKS_PATTERN.sub("", text).strip()
    return re.sub(r" {2,}", " ", cleaned)


def _load_available_question_bank(
    existing_questions: list[QuestionModel] | None = None,
    default_subject: str = "",
    owner_id: str | None = None,
) -> list[QuestionModel]:
    bank: list[QuestionModel] = []
    if existing_questions:
        for q in existing_questions:
            if not getattr(q, "subject", "") and default_subject:
                q = q.model_copy(update={"subject": default_subject})
            bank.append(q)
    try:
        from sqlalchemy import or_
        from backend.app.db.models import Question as QuestionRecord
        from backend.app.db.session import SessionLocal

        with SessionLocal() as session:
            q = session.query(QuestionRecord).filter(
                QuestionRecord.validation_status != "invalid"
            )
            if owner_id:
                q = q.filter(or_(QuestionRecord.owner_id == owner_id, QuestionRecord.owner_id.is_(None)))
            else:
                q = q.filter(QuestionRecord.owner_id.is_(None))
            records = q.all()
            for r in records:
                if not any(q.id == str(r.id) for q in bank):
                    bank.append(QuestionModel(
                        id=str(r.id),
                        question_text=r.question_text,
                        question_type=r.question_type,
                        marks=r.marks,
                        unit=r.unit,
                        subject=getattr(r, "subject", "") or "",
                        owner_id=getattr(r, "owner_id", None),
                        topic=r.topic,
                        difficulty=r.difficulty,
                        bloom_level=r.bloom_level,
                        source=r.source or "bank",
                        options=r.options or None,
                        correct_answer=r.correct_answer or None,
                        explanation=r.explanation or None,
                        validation_status=r.validation_status or "valid",
                        metadata=r.metadata_json or {},
                    ))
    except Exception as exc:
        logger.debug("Database question bank query skipped: %s", exc)
    return bank


def _parse_mcq_response(raw_text: str, topic: str, unit: str) -> dict[str, Any] | None:
    if not raw_text or not raw_text.strip():
        return None
    text = raw_text.strip()

    json_candidate = None
    if "```json" in text:
        match = re.search(r"```json\s*(\{.*?\})\s*```", text, re.DOTALL)
        if match:
            json_candidate = match.group(1)
    elif "```" in text:
        match = re.search(r"```\s*(\{.*?\})\s*```", text, re.DOTALL)
        if match:
            json_candidate = match.group(1)
    elif text.startswith("{") and text.endswith("}"):
        json_candidate = text
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end > start:
            json_candidate = text[start : end + 1]

    data = None
    if json_candidate:
        try:
            data = json.loads(json_candidate)
        except Exception:
            data = None

    if isinstance(data, dict):
        q_text = str(data.get("question", "")).strip()
        opts = data.get("options")
        ans = str(data.get("correct_answer", "")).strip()
        expl = str(data.get("explanation", "")).strip()

        formatted_opts: list[str] = []
        if isinstance(opts, list) and len(opts) >= 4:
            for idx, opt in enumerate(opts[:4]):
                opt_str = str(opt).strip()
                prefix = f"{chr(65 + idx)}) "
                if not re.match(r"^[A-D][\)\.]\s*", opt_str, re.IGNORECASE):
                    opt_str = f"{prefix}{opt_str}"
                formatted_opts.append(opt_str)
        elif isinstance(opts, dict) and len(opts) >= 4:
            for key in ["A", "B", "C", "D"]:
                val = str(opts.get(key, opts.get(key.lower(), ""))).strip()
                formatted_opts.append(f"{key}) {val}")

        if q_text and len(formatted_opts) == 4:
            resolved_ans = None
            ans_clean = ans.strip(" .):").upper()
            if ans_clean in ("A", "B", "C", "D"):
                idx = ord(ans_clean) - ord("A")
                resolved_ans = formatted_opts[idx]
            else:
                for opt in formatted_opts:
                    if ans.lower() in opt.lower() or opt.lower() in ans.lower():
                        resolved_ans = opt
                        break
            if not resolved_ans:
                resolved_ans = formatted_opts[0]

            return {
                "question": strip_marks_from_text(q_text),
                "options": formatted_opts,
                "correct_answer": resolved_ans,
                "explanation": expl or f"Standard correct choice for {topic}.",
            }

    # Text extraction fallback
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    q_lines: list[str] = []
    opt_map: dict[str, str] = {}
    found_answer: str | None = None

    for line in lines:
        opt_match = re.match(r"^([A-D])[\)\.\:]\s*(.+)$", line, re.IGNORECASE)
        ans_match = re.match(r"^(?:Answer|Correct Answer)[\:\s]+([A-D]|.+)$", line, re.IGNORECASE)
        if opt_match:
            letter = opt_match.group(1).upper()
            opt_map[letter] = f"{letter}) {opt_match.group(2).strip()}"
        elif ans_match:
            found_answer = ans_match.group(1).strip()
        elif not opt_map:
            q_lines.append(line)

    if len(opt_map) == 4:
        q_text = " ".join(q_lines).strip() or f"Which of the following is correct regarding {topic} in {unit}?"
        formatted_opts = [opt_map["A"], opt_map["B"], opt_map["C"], opt_map["D"]]
        resolved_ans = formatted_opts[0]
        if found_answer:
            ans_upper = found_answer.strip(" .):").upper()
            if ans_upper in ("A", "B", "C", "D"):
                resolved_ans = opt_map[ans_upper]
            else:
                for opt in formatted_opts:
                    if found_answer.lower() in opt.lower():
                        resolved_ans = opt
                        break
        return {
            "question": strip_marks_from_text(q_text),
            "options": formatted_opts,
            "correct_answer": resolved_ans,
            "explanation": f"Correct answer for {topic}.",
        }

    return None


def _build_question_from_slot(
    slot: dict[str, Any],
    syllabus: dict[str, Any],
    index: int,
    existing_texts: list[str] | None = None,
) -> QuestionModel:
    topic = str(slot.get("topic", "")).strip()
    unit = str(slot.get("unit", "")).strip()
    question_type = str(slot.get("question_type", "SHORT_ANSWER")).upper()
    bloom = str(slot.get("bloom_level", "UNDERSTAND")).upper()
    phrasings = BLOOM_FALLBACK_PHRASINGS.get(bloom, FALLBACK_PHRASINGS)
    question_text = phrasings[0].format(topic=topic, unit=unit) if phrasings else f"Explain {topic} in the context of {unit}."

    if existing_texts:
        for template in phrasings:
            candidate_text = template.format(topic=topic, unit=unit)
            is_dup, _ = is_duplicate(candidate_text, existing_texts)
            if not is_dup:
                question_text = candidate_text
                break

    options = None
    correct_answer = None
    if question_type == "MCQ":
        question_text = f"Which of the following statements best describes {topic} in {unit}?"
        options = [
            f"A) Core operational principle of {topic}",
            f"B) Secondary auxiliary mechanism in {unit}",
            f"C) Deprecated protocol in {unit}",
            f"D) Non-standard extension of {topic}",
        ]
        correct_answer = options[0]

    return QuestionModel(
        id=f"q{slot.get('slot_id', index + 1)}",
        question_text=question_text,
        question_type=question_type,
        marks=int(slot.get("marks", 5)),
        section_name=str(slot.get("section_name", "")),
        question_number=index + 1,
        unit=unit,
        topic=str(topic),
        difficulty=str(slot.get("difficulty", "MEDIUM")).upper(),
        bloom_level=bloom,
        is_alternative=bool(slot.get("is_alternative", False)),
        choice_group_id=slot.get("choice_group_id"),
        source="hybrid",
        options=options,
        correct_answer=correct_answer,
        explanation=f"Standard explanation for {topic} in {unit}." if question_type != "MCQ" else f"Option A describes {topic}.",
        validation_status="pending",
        metadata={
            "used_local_fallback": True,
            "generation_source": "fallback",
        },
    )


def _call_generate_text(
    client: Any,
    prompt: str,
    max_tokens: int = 500,
    check_cancelled: Any | None = None,
) -> str:
    """Invoke client.generate_text with max_tokens and check_cancelled if supported."""
    try:
        return client.generate_text(prompt, max_tokens=max_tokens, check_cancelled=check_cancelled)
    except TypeError:
        try:
            return client.generate_text(prompt, max_tokens=max_tokens)
        except TypeError:
            return client.generate_text(prompt)


def generate_question_batch(
    request: QuestionGenerationRequest | dict[str, Any],
    existing_generated: list[QuestionModel | dict[str, Any]] | None = None,
    max_wall_clock_seconds: float | None = None,
    check_cancelled: Any | None = None,
) -> list[QuestionModel]:
    """Generate a batch of questions following the hybrid architecture."""
    if isinstance(request, dict):
        request = QuestionGenerationRequest(**request)

    validation = validate_blueprint(request.blueprint, request.syllabus)
    if not validation.is_valid:
        raise ValueError("; ".join(validation.errors) or "Blueprint validation failed")

    required_question_count = sum(section.required_question_count for section in request.blueprint.sections)
    if request.question_count is not None and request.question_count != required_question_count:
        raise ValueError(
            f"Requested question count {request.question_count} does not match the blueprint's "
            f"{required_question_count} required questions."
        )

    slots = generate_slots(request.blueprint, request.syllabus)
    if not slots:
        raise ValueError("No generation slots could be generated for the provided blueprint.")

    subject_context = (
        request.subject
        or (getattr(request.blueprint, "subject", "") or "")
        or (request.syllabus.get("subject") if isinstance(request.syllabus, dict) else "")
        or "General Course"
    ).strip()

    candidate_bank = _load_available_question_bank(
        request.existing_questions,
        default_subject=subject_context,
        owner_id=getattr(request, "owner_id", None),
    )
    used_bank_ids: set[str] = set()
    accepted_texts: list[str] = []
    results: list[QuestionModel] = []

    # Resume from previously generated questions in this session if provided
    if existing_generated:
        for item in existing_generated:
            qm = item if isinstance(item, QuestionModel) else QuestionModel(**item)
            results.append(qm)
            accepted_texts.append(qm.question_text.strip())
            if qm.metadata and qm.metadata.get("source_id"):
                used_bank_ids.add(str(qm.metadata["source_id"]))

    llm_client: Any = None
    circuit_breaker_tripped = False
    rate_limited = False
    start_time = time.monotonic()

    try:
        for index, slot in enumerate(slots):
            # Skip slots already completed
            if index < len(results):
                continue

            # Cancellation check
            if check_cancelled and check_cancelled():
                logger.info("Generation cancelled; stopping at slot %d/%d.", len(results), len(slots))
                return results

            # Time budget check per chunk
            if max_wall_clock_seconds is not None:
                elapsed = time.monotonic() - start_time
                if elapsed >= max_wall_clock_seconds:
                    logger.info(
                        "Generation time cap reached (%.1fs); returning %d/%d questions for this chunk.",
                        elapsed,
                        len(results),
                        len(slots),
                    )
                    return results

            slot_topic = str(slot.get("topic", "")).strip()
            slot_unit = str(slot.get("unit", "")).strip()
            slot_marks = int(slot.get("marks", 5))
            slot_type = str(slot.get("question_type", "SHORT_ANSWER")).upper()
            slot_diff = str(slot.get("difficulty", "MEDIUM")).upper()
            slot_bloom = str(slot.get("bloom_level", "UNDERSTAND")).upper()

            # Step 1: Retrieval from existing question repository/bank with duplicate screening
            retrieved_question: QuestionModel | None = None
            if candidate_bank:
                candidates = find_relevant_questions(
                    candidate_bank,
                    keyword=slot_topic,
                    unit=slot_unit,
                    subject=subject_context,
                )
                for candidate in candidates:
                    cand_id = candidate.id or ""
                    if cand_id and cand_id in used_bank_ids:
                        continue
                    if candidate.marks != slot_marks:
                        continue
                    if candidate.question_type.upper() != slot_type:
                        continue
                    if slot_diff != "MIXED" and candidate.difficulty.upper() != slot_diff:
                        continue
                    if slot_bloom != "MIXED" and candidate.bloom_level.upper() != slot_bloom:
                        continue

                    # Screen candidate against already accepted questions in this paper
                    is_dup, dup_score = is_duplicate(candidate.question_text, accepted_texts)
                    if is_dup:
                        logger.info("Bank candidate %s skipped as duplicate (similarity %.2f)", cand_id, dup_score)
                        continue

                    adapted = QuestionModel(
                        id=f"retrieved-{candidate.id or slot.get('slot_id', index + 1)}",
                        question_text=candidate.question_text.strip(),
                        question_type=candidate.question_type,
                        marks=slot_marks,
                        section_name=str(slot.get("section_name", "")),
                        question_number=index + 1,
                        unit=candidate.unit or slot_unit,
                        topic=candidate.topic or slot_topic,
                        subject=candidate.subject or subject_context,
                        difficulty=slot_diff if slot_diff != "MIXED" else candidate.difficulty,
                        bloom_level=slot_bloom if slot_bloom != "MIXED" else candidate.bloom_level,
                        is_alternative=bool(slot.get("is_alternative", False)),
                        choice_group_id=slot.get("choice_group_id"),
                        source="bank",
                        options=candidate.options,
                        correct_answer=candidate.correct_answer,
                        explanation=candidate.explanation or "Retrieved from question bank.",
                        validation_status="pending",
                        metadata={
                            **(candidate.metadata or {}),
                            "retrieved_from_bank": True,
                            "source_id": candidate.id,
                            "used_local_fallback": False,
                            "generation_source": "bank",
                        },
                    )
                    check = validate_question(adapted, slot=slot)
                    if check.is_valid:
                        adapted.validation_status = "valid"
                        retrieved_question = adapted
                        if cand_id:
                            used_bank_ids.add(cand_id)
                        break

            if retrieved_question is not None:
                logger.info("Slot %s fulfilled by question bank retrieval: %s", slot.get("slot_id"), retrieved_question.id)
                accepted_texts.append(retrieved_question.question_text.strip())
                results.append(retrieved_question)
                continue

            # Step 2: Fall back to LLM generation when no suitable bank question matches
            if llm_client is None:
                llm_client = get_llm_client()

            # Circuit breaker check: skip LLM for remaining slots in this run if breaker is active
            breaker_active = circuit_breaker_tripped or getattr(llm_client, "circuit_breaker_tripped", False)
            if breaker_active:
                question = _build_question_from_slot(slot, request.syllabus, index, existing_texts=accepted_texts)
                used_local_fallback = True
                question.metadata["used_local_fallback"] = True
                question.metadata["generation_source"] = "fallback"
                if rate_limited or getattr(llm_client, "rate_limited", False):
                    question.metadata["rate_limited"] = True
                question.validation_status = "valid"
                accepted_texts.append(question.question_text.strip())
                results.append(question)
                continue

            question = _build_question_from_slot(slot, request.syllabus, index, existing_texts=accepted_texts)
            is_mcq = (question.question_type.upper() == "MCQ")
            bloom_verbs = BLOOM_KEYWORDS.get(question.bloom_level, [])
            bloom_guide = (
                f"Bloom level: {question.bloom_level} (target action verbs: {', '.join(bloom_verbs[:3])}).\n"
                if bloom_verbs
                else f"Bloom level: {question.bloom_level}\n"
            )

            if is_mcq:
                mcq_prompt = (
                    f"Subject: {subject_context}\n"
                    f"Generate one multiple choice question (MCQ) in JSON format strictly within the curriculum of '{subject_context}'.\n"
                    f"Topic: {question.topic}\n"
                    f"Unit: {question.unit}\n"
                    f"Marks: {question.marks}\n"
                    f"Difficulty: {question.difficulty}\n"
                    f"{bloom_guide}"
                    "Important constraints:\n"
                    f"- The question and all options must be strictly relevant to '{subject_context}' and '{question.topic}'.\n"
                    "- Do not drift into unrelated fields, legal jurisdictions, or external programming languages unless explicitly specified in the topic.\n"
                    "- Do not include marks, point values, or allocations like '(2 marks)' or '[5 Marks]' in the question text or options.\n"
                    "Return ONLY a valid JSON object with this exact structure:\n"
                    "{\n"
                    '  "question": "Question text ending with a question mark?",\n'
                    '  "options": ["A) First option", "B) Second option", "C) Third option", "D) Fourth option"],\n'
                    '  "correct_answer": "A) First option",\n'
                    '  "explanation": "Brief explanation"\n'
                    "}"
                )
                llm_response = _call_generate_text(llm_client, mcq_prompt, max_tokens=700, check_cancelled=check_cancelled)
                if getattr(llm_client, "circuit_breaker_tripped", False):
                    circuit_breaker_tripped = True
                if getattr(llm_client, "rate_limited", False):
                    rate_limited = True

                parsed_mcq = _parse_mcq_response(llm_response, question.topic, question.unit)
                if parsed_mcq is None and llm_response and not circuit_breaker_tripped and not getattr(llm_client, "used_fallback", False):
                    retry_prompt = (
                        f"{mcq_prompt}\n"
                        "Important: Respond strictly with valid JSON containing keys 'question', 'options' (4 choices A-D), and 'correct_answer'."
                    )
                    retry_resp = _call_generate_text(llm_client, retry_prompt, max_tokens=700, check_cancelled=check_cancelled)
                    if getattr(llm_client, "circuit_breaker_tripped", False):
                        circuit_breaker_tripped = True
                    if getattr(llm_client, "rate_limited", False):
                        rate_limited = True
                    parsed_mcq = _parse_mcq_response(retry_resp, question.topic, question.unit)

                if parsed_mcq:
                    parsed_mcq["question"] = strip_marks_from_text(parsed_mcq["question"])
                    # Duplicate screening for MCQ question stem
                    is_dup, dup_score = is_duplicate(parsed_mcq["question"], accepted_texts)
                    if is_dup:
                        # Don't run duplicate avoidance retry when LLM already failed / used fallback
                        if getattr(llm_client, "used_fallback", False) or circuit_breaker_tripped:
                            logger.info("MCQ question duplicate and LLM failed; skipping avoidance retry and using differentiated template.")
                            question = _build_question_from_slot(slot, request.syllabus, index, existing_texts=accepted_texts)
                            used_local_fallback = True
                        else:
                            attempts = 0
                            while is_dup and attempts < 2:
                                avoid_prompt = (
                                    f"{mcq_prompt}\n"
                                    f"Important: Do not duplicate or closely paraphrase: '{parsed_mcq['question']}'. "
                                    f"Generate a distinct MCQ on a different aspect of {question.topic}."
                                )
                                retry_resp = _call_generate_text(llm_client, avoid_prompt, max_tokens=700, check_cancelled=check_cancelled)
                                if getattr(llm_client, "circuit_breaker_tripped", False):
                                    circuit_breaker_tripped = True
                                if getattr(llm_client, "rate_limited", False):
                                    rate_limited = True
                                new_mcq = _parse_mcq_response(retry_resp, question.topic, question.unit)
                                if new_mcq:
                                    parsed_mcq = new_mcq
                                    parsed_mcq["question"] = strip_marks_from_text(parsed_mcq["question"])
                                is_dup, _ = is_duplicate(parsed_mcq["question"], accepted_texts)
                                attempts += 1

                            if is_dup:
                                logger.warning("MCQ question remained duplicate after retries; falling back to deterministic template.")
                                question = _build_question_from_slot(slot, request.syllabus, index, existing_texts=accepted_texts)
                                used_local_fallback = True
                            else:
                                question.question_text = strip_marks_from_text(parsed_mcq["question"])
                                question.options = parsed_mcq["options"]
                                question.correct_answer = parsed_mcq["correct_answer"]
                                question.explanation = parsed_mcq.get("explanation") or "Generated MCQ."
                                used_local_fallback = bool(getattr(llm_client, "used_fallback", False))
                    else:
                        question.question_text = strip_marks_from_text(parsed_mcq["question"])
                        question.options = parsed_mcq["options"]
                        question.correct_answer = parsed_mcq["correct_answer"]
                        question.explanation = parsed_mcq.get("explanation") or "Generated MCQ."
                        used_local_fallback = bool(getattr(llm_client, "used_fallback", False))
                else:
                    question = _build_question_from_slot(slot, request.syllabus, index, existing_texts=accepted_texts)
                    used_local_fallback = True
            else:
                question_type = question.question_type.replace("_", " ").lower()
                generation_prompt = (
                    f"Subject: {subject_context}\n"
                    f"Generate one concise exam question strictly within the curriculum of '{subject_context}'.\n"
                    f"Section: {question.section_name}\n"
                    f"Question type: {question_type}\n"
                    f"Topic: {question.topic}\n"
                    f"Unit: {question.unit}\n"
                    f"Marks: {question.marks}\n"
                    f"Difficulty: {question.difficulty}\n"
                    f"{bloom_guide}"
                    "Important constraints:\n"
                    f"- The question must be strictly relevant to the subject '{subject_context}' and the topic '{question.topic}'.\n"
                    "- Do not drift into unrelated domains, legal jurisdictions, or external programming languages unless specified in the topic.\n"
                    "- Do not include marks, point values, or allocations like '(2 marks)' or '[5 Marks]' anywhere in the question text.\n"
                    "Use at most two clear sentences. Do not include an answer, explanation, heading, or unrelated background."
                )
                llm_response = _call_generate_text(llm_client, generation_prompt, max_tokens=500, check_cancelled=check_cancelled)
                if getattr(llm_client, "circuit_breaker_tripped", False):
                    circuit_breaker_tripped = True
                if getattr(llm_client, "rate_limited", False):
                    rate_limited = True

                candidate_text = strip_marks_from_text(llm_response.strip()) if llm_response and len(llm_response) > 20 else ""

                # Step 3: Duplicate screening for LLM-generated questions
                if candidate_text:
                    is_dup, dup_score = is_duplicate(candidate_text, accepted_texts)
                    if is_dup:
                        # Don't run duplicate avoidance retry when LLM already failed / used fallback
                        if getattr(llm_client, "used_fallback", False) or circuit_breaker_tripped:
                            logger.info("LLM already failed/fallback used and candidate is duplicate; skipping avoidance retry and using differentiated template.")
                            question = _build_question_from_slot(slot, request.syllabus, index, existing_texts=accepted_texts)
                            used_local_fallback = True
                        else:
                            attempts = 0
                            while is_dup and attempts < 2:
                                logger.info(
                                    "LLM output for slot %s is duplicate (similarity %.2f); retrying with avoidance prompt",
                                    slot.get("slot_id"),
                                    dup_score,
                                )
                                avoid_prompt = (
                                    f"{generation_prompt}\n"
                                    f"Important: Do not duplicate or closely paraphrase this question: '{candidate_text}'. "
                                    f"Generate a distinct question on a different subconcept or practical angle of {slot_topic}."
                                )
                                retry_resp = _call_generate_text(llm_client, avoid_prompt, max_tokens=500, check_cancelled=check_cancelled)
                                if getattr(llm_client, "circuit_breaker_tripped", False):
                                    circuit_breaker_tripped = True
                                if getattr(llm_client, "rate_limited", False):
                                    rate_limited = True
                                if retry_resp and len(retry_resp) > 20:
                                    candidate_text = retry_resp.strip()
                                is_dup, dup_score = is_duplicate(candidate_text, accepted_texts)
                                attempts += 1

                            # Bloom check and alignment retry
                            if not is_dup and candidate_text and bloom_verbs and question.bloom_level != "MIXED" and not circuit_breaker_tripped:
                                detected_bloom = classify_bloom(candidate_text)
                                if detected_bloom != question.bloom_level:
                                    bloom_retry_prompt = (
                                        f"{generation_prompt}\n"
                                        f"Important: Frame this question specifically at the {question.bloom_level} Bloom level "
                                        f"using appropriate action verbs (such as {', '.join(bloom_verbs[:3])})."
                                    )
                                    bloom_retry_resp = _call_generate_text(llm_client, bloom_retry_prompt, max_tokens=500, check_cancelled=check_cancelled)
                                    if getattr(llm_client, "circuit_breaker_tripped", False):
                                        circuit_breaker_tripped = True
                                    if getattr(llm_client, "rate_limited", False):
                                        rate_limited = True
                                    if bloom_retry_resp and len(bloom_retry_resp) > 20:
                                        retry_candidate = bloom_retry_resp.strip()
                                        if not is_duplicate(retry_candidate, accepted_texts)[0]:
                                            candidate_text = retry_candidate

                            if is_dup:
                                logger.warning("LLM question remained duplicate after retries; falling back to differentiated template.")
                                question = _build_question_from_slot(slot, request.syllabus, index, existing_texts=accepted_texts)
                                used_local_fallback = True
                            else:
                                question.question_text = candidate_text
                                used_local_fallback = bool(getattr(llm_client, "used_fallback", False))
                    else:
                        if candidate_text and bloom_verbs and question.bloom_level != "MIXED" and not getattr(llm_client, "used_fallback", False) and not circuit_breaker_tripped:
                            detected_bloom = classify_bloom(candidate_text)
                            if detected_bloom != question.bloom_level:
                                bloom_retry_prompt = (
                                    f"{generation_prompt}\n"
                                    f"Important: Frame this question specifically at the {question.bloom_level} Bloom level "
                                    f"using appropriate action verbs (such as {', '.join(bloom_verbs[:3])})."
                                )
                                bloom_retry_resp = _call_generate_text(llm_client, bloom_retry_prompt, max_tokens=500)
                                if getattr(llm_client, "circuit_breaker_tripped", False):
                                    circuit_breaker_tripped = True
                                if getattr(llm_client, "rate_limited", False):
                                    rate_limited = True
                                if bloom_retry_resp and len(bloom_retry_resp) > 20:
                                    retry_candidate = bloom_retry_resp.strip()
                                    if not is_duplicate(retry_candidate, accepted_texts)[0]:
                                        candidate_text = retry_candidate

                        question.question_text = candidate_text
                        used_local_fallback = bool(getattr(llm_client, "used_fallback", False))
                else:
                    used_local_fallback = True

            question.metadata["used_local_fallback"] = used_local_fallback
            question.metadata["generation_source"] = "fallback" if used_local_fallback else "llm"
            if rate_limited or getattr(llm_client, "rate_limited", False):
                question.metadata["rate_limited"] = True
            question.question_text = strip_marks_from_text(question.question_text)

            validation_result = validate_question(question, slot=slot)
            attempts = 0
            while not validation_result.is_valid and attempts < 2:
                logger.warning("Question %s failed validation: %s", question.id, validation_result.issues)
                question.question_text = question.question_text + " Clarify the task and ensure the answer is measurable."
                validation_result = validate_question(question, slot=slot)
                attempts += 1

            if not validation_result.is_valid:
                logger.warning(
                    "Question %s could not be validated after retries; falling back to deterministic template: %s",
                    question.id,
                    validation_result.issues,
                )
                question = _build_question_from_slot(slot, request.syllabus, index, existing_texts=accepted_texts)
                question.metadata["used_local_fallback"] = True
                question.metadata["generation_source"] = "fallback"
                question.validation_status = "valid"
            else:
                question.validation_status = "valid"

            accepted_texts.append(question.question_text.strip())
            results.append(question)
    except GenerationCancelledError:
        logger.info("Generation cancelled via GenerationCancelledError; stopping at slot %d/%d.", len(results), len(slots))

    return results


def regenerate_fallback_questions(
    questions: list[QuestionModel | dict[str, Any]],
    blueprint: dict[str, Any],
    syllabus: dict[str, Any],
    subject: str = "",
    max_wall_clock_seconds: float = 38.0,
    check_cancelled: Any | None = None,
) -> tuple[list[QuestionModel], int, int]:
    """
    Regenerates ONLY questions where metadata['generation_source'] == 'fallback'.
    Leaves all other questions untouched (including LLM-generated and bank questions).
    Returns (updated_questions_list, retried_count, newly_succeeded_count).
    """
    start_time = time.monotonic()
    model_questions: list[QuestionModel] = [
        q if isinstance(q, QuestionModel) else QuestionModel(**q) for q in questions
    ]

    # Collect texts of all questions to prevent replacement questions from duplicating existing ones
    accepted_texts = [
        q.question_text.strip()
        for q in model_questions
        if q.metadata.get("generation_source") != "fallback"
    ]

    subject_context = (
        subject
        or (blueprint.get("subject", "") if isinstance(blueprint, dict) else "")
        or (syllabus.get("subject", "") if isinstance(syllabus, dict) else "")
        or "General Course"
    ).strip()

    llm_client = get_llm_client()
    retried_count = 0
    succeeded_count = 0

    try:
        for idx, question in enumerate(model_questions):
            if question.metadata.get("generation_source") != "fallback":
                continue

            if check_cancelled and check_cancelled():
                break

            if time.monotonic() - start_time >= max_wall_clock_seconds:
                break

            if getattr(llm_client, "circuit_breaker_tripped", False):
                break

            retried_count += 1
            is_mcq = (question.question_type.upper() == "MCQ")
            bloom_verbs = BLOOM_KEYWORDS.get(question.bloom_level, [])
            bloom_guide = (
                f"Bloom level: {question.bloom_level} (target action verbs: {', '.join(bloom_verbs[:3])}).\n"
                if bloom_verbs
                else f"Bloom level: {question.bloom_level}\n"
            )

            if is_mcq:
                mcq_prompt = (
                    f"Subject: {subject_context}\n"
                    f"Generate one multiple choice question (MCQ) in JSON format strictly within the curriculum of '{subject_context}'.\n"
                    f"Topic: {question.topic}\n"
                    f"Unit: {question.unit}\n"
                    f"Marks: {question.marks}\n"
                    f"Difficulty: {question.difficulty}\n"
                    f"{bloom_guide}"
                    "Important constraints:\n"
                    f"- The question and all options must be strictly relevant to '{subject_context}' and '{question.topic}'.\n"
                    "- Do not drift into unrelated fields, legal jurisdictions, or external programming languages unless explicitly specified in the topic.\n"
                    "- Do not include marks, point values, or allocations like '(2 marks)' or '[5 Marks]' in the question text or options.\n"
                    "Return ONLY a valid JSON object with this exact structure:\n"
                    "{\n"
                    '  "question": "Question text ending with a question mark?",\n'
                    '  "options": ["A) First option", "B) Second option", "C) Third option", "D) Fourth option"],\n'
                    '  "correct_answer": "A) First option",\n'
                    '  "explanation": "Brief explanation"\n'
                    "}"
                )
                llm_response = _call_generate_text(llm_client, mcq_prompt, max_tokens=700, check_cancelled=check_cancelled)
                parsed_mcq = _parse_mcq_response(llm_response, question.topic, question.unit)
                if parsed_mcq and not getattr(llm_client, "used_fallback", False):
                    clean_q = strip_marks_from_text(parsed_mcq["question"])
                    is_dup, _ = is_duplicate(clean_q, accepted_texts)
                    if not is_dup:
                        question.question_text = clean_q
                        question.options = parsed_mcq["options"]
                        question.correct_answer = parsed_mcq["correct_answer"]
                        question.explanation = parsed_mcq.get("explanation") or "Generated MCQ."
                        question.metadata["used_local_fallback"] = False
                        question.metadata["generation_source"] = "llm"
                        question.metadata.pop("rate_limited", None)
                        question.validation_status = "valid"
                        accepted_texts.append(clean_q)
                        succeeded_count += 1
            else:
                q_type = question.question_type.replace("_", " ").lower()
                generation_prompt = (
                    f"Subject: {subject_context}\n"
                    f"Generate one concise exam question strictly within the curriculum of '{subject_context}'.\n"
                    f"Section: {question.section_name}\n"
                    f"Question type: {q_type}\n"
                    f"Topic: {question.topic}\n"
                    f"Unit: {question.unit}\n"
                    f"Marks: {question.marks}\n"
                    f"Difficulty: {question.difficulty}\n"
                    f"{bloom_guide}"
                    "Important constraints:\n"
                    f"- The question must be strictly relevant to the subject '{subject_context}' and the topic '{question.topic}'.\n"
                    "- Do not drift into unrelated domains, legal jurisdictions, or external programming languages unless specified in the topic.\n"
                    "- Do not include marks, point values, or allocations like '(2 marks)' or '[5 Marks]' anywhere in the question text.\n"
                    "Use at most two clear sentences. Do not include an answer, explanation, heading, or unrelated background."
                )
                llm_response = _call_generate_text(llm_client, generation_prompt, max_tokens=500, check_cancelled=check_cancelled)
                if llm_response and len(llm_response) > 20 and not getattr(llm_client, "used_fallback", False):
                    clean_text = strip_marks_from_text(llm_response.strip())
                    is_dup, _ = is_duplicate(clean_text, accepted_texts)
                    if not is_dup:
                        question.question_text = clean_text
                        question.metadata["used_local_fallback"] = False
                        question.metadata["generation_source"] = "llm"
                        question.metadata.pop("rate_limited", None)
                        question.validation_status = "valid"
                        accepted_texts.append(clean_text)
                        succeeded_count += 1
    except GenerationCancelledError:
        logger.info("Regenerate fallback cancelled via GenerationCancelledError.")

    return model_questions, retried_count, succeeded_count
