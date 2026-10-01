from __future__ import annotations

from typing import Any
from uuid import uuid4

from backend.ai.validators import validate_question
from backend.app.ai.services.bloom_checker import validate_bloom_distribution
from backend.app.ai.services.blueprint_engine import validate_blueprint
from backend.app.ai.services.duplicate_checker import detect_duplicates
from backend.app.schemas import BlueprintRequest, PaperResponse, PaperSection, QuestionModel


def _section_unit_names(syllabus: dict[str, Any]) -> set[str]:
    return {
        str(unit.get("name", "")).strip().casefold()
        for unit in syllabus.get("units", [])
        if isinstance(unit, dict) and str(unit.get("name", "")).strip()
    }


def _syllabus_topic_names(syllabus: dict[str, Any]) -> set[str]:
    topics = {str(topic).strip().casefold() for topic in syllabus.get("topics", []) if str(topic).strip()}
    for unit in syllabus.get("units", []):
        if isinstance(unit, dict):
            topics.update(str(topic).strip().casefold() for topic in unit.get("topics", []) if str(topic).strip())
    return topics


def assemble_paper(
    questions: list[QuestionModel | dict[str, Any]],
    blueprint: BlueprintRequest | dict[str, Any],
    subject: str | None = None,
    syllabus: dict[str, Any] | None = None,
) -> PaperResponse:
    if isinstance(blueprint, dict):
        blueprint = BlueprintRequest.model_validate(blueprint)
    syllabus = syllabus or {}
    validation = validate_blueprint(blueprint, syllabus)
    if not validation.is_valid:
        raise ValueError("Blueprint validation failed: " + "; ".join(validation.errors))

    parsed_questions = [
        question if isinstance(question, QuestionModel) else QuestionModel.model_validate(question)
        for question in questions
    ]
    expected_displayed_count = int(validation.details["displayed_question_count"])
    if len(parsed_questions) != expected_displayed_count:
        raise ValueError(
            f"Paper requires {expected_displayed_count} displayed questions from the blueprint, "
            f"but received {len(parsed_questions)}."
        )

    if len(blueprint.sections) == 1:
        for question in parsed_questions:
            if not question.section_name:
                question.section_name = blueprint.sections[0].name

    questions_by_section: dict[str, list[QuestionModel]] = {
        section.name: [] for section in blueprint.sections
    }
    for question in parsed_questions:
        if question.section_name not in questions_by_section:
            raise ValueError(f"Question {question.id or ''} has an unknown section '{question.section_name}'.")
        questions_by_section[question.section_name].append(question)

    allowed_units = _section_unit_names(syllabus)
    allowed_topics = _syllabus_topic_names(syllabus)
    paper_sections: list[PaperSection] = []
    required_total = 0
    required_count = 0
    displayed_count = 0
    question_number = 1

    for blueprint_section in blueprint.sections:
        section_questions = questions_by_section[blueprint_section.name]
        if blueprint_section.question_type.upper() == "MIXED":
            type_order = {
                "MCQ": 0,
                "VERY_SHORT_ANSWER": 1,
                "SHORT_ANSWER": 2,
                "DESCRIPTIVE": 3,
                "NUMERICAL": 4,
                "PROBLEM_SOLVING": 5,
                "CASE_BASED": 6,
                "TRUE_FALSE": 7,
            }
            section_questions.sort(key=lambda question: type_order.get(question.question_type, len(type_order)))
        required_questions = [question for question in section_questions if not question.is_alternative]
        alternatives = [question for question in section_questions if question.is_alternative]
        section_required_count = blueprint_section.required_question_count
        expected_pair_count = blueprint_section.choice_pair_count if blueprint_section.internal_choice else 0

        if len(required_questions) != section_required_count:
            raise ValueError(
                f"{blueprint_section.name} requires {section_required_count} answered questions, "
                f"but received {len(required_questions)}."
            )
        expected_section_displayed = section_required_count + expected_pair_count
        if len(section_questions) != expected_section_displayed:
            raise ValueError(
                f"{blueprint_section.name} should display {expected_section_displayed} questions, "
                f"but received {len(section_questions)}."
            )

        choice_groups: dict[str, list[QuestionModel]] = {}
        for question in section_questions:
            if question.marks != blueprint_section.marks_per_question:
                raise ValueError(
                    f"{blueprint_section.name} question marks must be {blueprint_section.marks_per_question}, "
                    f"not {question.marks}."
                )
            if blueprint_section.question_type.upper() != "MIXED" and question.question_type != blueprint_section.question_type.upper():
                raise ValueError(f"{blueprint_section.name} contains a question with the wrong question type.")
            if blueprint_section.difficulty.upper() != "MIXED" and question.difficulty != blueprint_section.difficulty.upper():
                raise ValueError(f"{blueprint_section.name} contains a question with the wrong difficulty.")
            if blueprint_section.bloom_level.upper() != "MIXED" and question.bloom_level != blueprint_section.bloom_level.upper():
                raise ValueError(f"{blueprint_section.name} contains a question with the wrong Bloom level.")
            if not question.unit or not question.topic:
                raise ValueError(f"{blueprint_section.name} contains a question without a syllabus unit or topic.")
            if allowed_units and question.unit.casefold() not in allowed_units:
                raise ValueError(f"Question unit '{question.unit}' is not present in the uploaded syllabus.")
            if allowed_topics and question.topic.casefold() not in allowed_topics:
                raise ValueError(f"Question topic '{question.topic}' is not present in the uploaded syllabus.")
            question_validation = validate_question(question)
            if not question_validation.is_valid:
                issue_text = "; ".join(issue.message for issue in question_validation.issues)
                raise ValueError(f"Question {question.id or ''} failed validation: {issue_text}")
            if question.choice_group_id:
                choice_groups.setdefault(question.choice_group_id, []).append(question)
            elif question.is_alternative:
                raise ValueError("An alternative question must belong to an internal-choice pair.")

        if len(choice_groups) != expected_pair_count:
            raise ValueError(
                f"{blueprint_section.name} requires {expected_pair_count} OR-pair(s), "
                f"but received {len(choice_groups)}."
            )
        for pair_id, pair_questions in choice_groups.items():
            if len(pair_questions) != 2 or sum(question.is_alternative for question in pair_questions) != 1:
                raise ValueError(f"Internal-choice group '{pair_id}' must contain one question and one alternative.")
            first, second = pair_questions
            if first.marks != second.marks or first.question_type != second.question_type:
                raise ValueError(f"Internal-choice group '{pair_id}' must have matching marks and question types.")

        for question in section_questions:
            question.question_number = question_number
            question_number += 1

        section_required_marks = sum(question.marks for question in required_questions)
        required_total += section_required_marks
        required_count += len(required_questions)
        displayed_count += len(section_questions)
        paper_sections.append(PaperSection(
            title=blueprint_section.name,
            question_type=blueprint_section.question_type,
            required_question_count=len(required_questions),
            displayed_question_count=len(section_questions),
            internal_choice_pair_count=len(choice_groups),
            required_marks=section_required_marks,
            questions=section_questions,
        ))

    if required_total != blueprint.total_marks:
        raise ValueError(
            f"Assembled required marks total {required_total}, but the blueprint target is {blueprint.total_marks}."
        )

    return PaperResponse(
        paper_id=f"paper-{uuid4().hex[:12]}",
        subject=subject or blueprint.subject,
        title=blueprint.exam_name or f"{subject or blueprint.subject or 'Question'} Paper",
        total_marks=required_total,
        target_total_marks=blueprint.total_marks,
        question_count=required_count,
        required_question_count=required_count,
        displayed_question_count=displayed_count,
        institution=blueprint.institution,
        exam_name=blueprint.exam_name,
        academic_session=blueprint.academic_session,
        course_code=blueprint.course_code,
        semester=blueprint.semester,
        exam_date=blueprint.exam_date,
        duration=blueprint.duration,
        instructions=blueprint.instructions,
        sections=paper_sections,
        validation={
            "status": "valid",
            "required_question_count": required_count,
            "displayed_question_count": displayed_count,
            "required_marks": required_total,
            "target_marks": blueprint.total_marks,
            "internal_choice_pairs": sum(section.choice_pair_count for section in blueprint.sections),
            "duplicate_warnings": detect_duplicates([q.question_text for q in parsed_questions if q.question_text]),
            "duplicate_count": len(detect_duplicates([q.question_text for q in parsed_questions if q.question_text])),
            "bloom_distribution": validate_bloom_distribution(
                blueprint.bloom_distribution or {},
                [q.model_dump() for q in parsed_questions if not q.is_alternative],
            ),
        },
    )
