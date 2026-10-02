from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from backend.app.schemas import BlueprintRequest, BlueprintValidationResult

VALID_QUESTION_TYPES = {
    "MCQ",
    "VERY_SHORT_ANSWER",
    "SHORT_ANSWER",
    "LONG_ANSWER",
    "DESCRIPTIVE",
    "NUMERICAL",
    "PROBLEM_SOLVING",
    "CASE_BASED",
    "TRUE_FALSE",
    "MIXED",
}
VALID_DIFFICULTIES = {"EASY", "MEDIUM", "HARD", "MIXED"}
VALID_BLOOM_LEVELS = {"REMEMBER", "UNDERSTAND", "APPLY", "ANALYZE", "EVALUATE", "CREATE", "MIXED"}


def _syllabus_names(syllabus: dict[str, Any] | None, key: str) -> set[str]:
    if not syllabus:
        return set()
    values: list[str] = []
    for item in syllabus.get(key, []):
        if isinstance(item, dict):
            if key == "units":
                values.append(str(item.get("name", "")).strip())
            else:
                values.append(str(item.get("name", item.get("topic", ""))).strip())
        else:
            values.append(str(item).strip())
    if key == "topics" and syllabus.get("units"):
        for unit in syllabus["units"]:
            if isinstance(unit, dict):
                values.extend(str(topic).strip() for topic in unit.get("topics", []))
    return {value.casefold() for value in values if value}


def _validate_distribution(
    label: str,
    distribution: dict[str, int],
    allowed_values: set[str],
    errors: list[str],
) -> None:
    if not distribution:
        return
    total = 0
    for name, percentage in distribution.items():
        normalized_name = str(name).upper()
        if normalized_name not in allowed_values:
            errors.append(f"{label} distribution contains unsupported value '{name}'.")
        try:
            numeric_percentage = int(percentage)
        except (TypeError, ValueError):
            errors.append(f"{label} percentage for '{name}' must be an integer.")
            continue
        if numeric_percentage < 0 or numeric_percentage > 100:
            errors.append(f"{label} percentage for '{name}' must be between 0 and 100.")
        total += numeric_percentage
    if total != 100:
        errors.append(f"{label} percentages must total 100%; currently they total {total}%.")


def _validate_weights(
    label: str,
    weights: dict[str, int],
    known_names: set[str],
    errors: list[str],
) -> None:
    if not weights:
        return
    total = 0
    for name, weight in weights.items():
        if not str(name).strip():
            errors.append(f"{label} names cannot be blank.")
        try:
            numeric_weight = int(weight)
        except (TypeError, ValueError):
            errors.append(f"{label} weight for '{name}' must be an integer.")
            continue
        if numeric_weight < 0 or numeric_weight > 100:
            errors.append(f"{label} weight for '{name}' must be between 0 and 100.")
        total += numeric_weight
        if known_names and str(name).casefold() not in known_names:
            errors.append(f"{label} '{name}' was not found in the uploaded syllabus.")
    if total != 100:
        errors.append(f"{label} percentages must total 100%; currently they total {total}%.")


def validate_blueprint(
    blueprint: BlueprintRequest | dict[str, Any],
    syllabus: dict[str, Any] | None = None,
) -> BlueprintValidationResult:
    try:
        if isinstance(blueprint, dict):
            blueprint = BlueprintRequest.model_validate(blueprint)
    except (ValidationError, TypeError, ValueError) as exc:
        return BlueprintValidationResult(is_valid=False, errors=[str(exc)], details={})

    errors: list[str] = []
    sections = blueprint.sections
    section_calculations: list[dict[str, Any]] = []
    calculated_total = 0
    required_question_count = 0
    displayed_question_count = 0
    section_names: set[str] = set()

    if blueprint.total_marks <= 0:
        errors.append("Target total marks must be greater than zero.")
    if blueprint.number_of_sections is not None:
        if blueprint.number_of_sections <= 0:
            errors.append("Number of sections must be greater than zero.")
        elif blueprint.number_of_sections > 30:
            errors.append("Number of sections cannot exceed 30.")
        if blueprint.number_of_sections != len(sections):
            errors.append(
                f"Configured section count ({blueprint.number_of_sections}) does not match "
                f"the {len(sections)} section block(s)."
            )
    if not sections:
        errors.append("Add at least one section to the blueprint.")
    elif len(sections) > 30:
        errors.append("Blueprint cannot contain more than 30 sections.")

    for index, section in enumerate(sections, start=1):
        label = section.name.strip() or f"Section {index}"
        count = section.required_question_count
        marks = section.marks_per_question
        pairs = section.choice_pair_count
        if not section.name.strip():
            errors.append(f"Section {index} needs a name.")
        elif section.name.strip().casefold() in section_names:
            errors.append(f"Section name '{section.name.strip()}' must be unique.")
        section_names.add(section.name.strip().casefold())
        if count <= 0:
            errors.append(f"{label}: required question count must be greater than zero.")
        if marks <= 0:
            errors.append(f"{label}: marks per question must be greater than zero.")
        if section.question_type.upper() not in VALID_QUESTION_TYPES:
            errors.append(f"{label}: unsupported question type '{section.question_type}'.")
        if section.difficulty.upper() not in VALID_DIFFICULTIES:
            errors.append(f"{label}: unsupported difficulty '{section.difficulty}'.")
        if section.bloom_level.upper() not in VALID_BLOOM_LEVELS:
            errors.append(f"{label}: unsupported Bloom level '{section.bloom_level}'.")
        if section.internal_choice:
            if pairs <= 0:
                errors.append(f"{label}: internal choice requires at least one OR-pair.")
            if pairs > count:
                errors.append(f"{label}: OR-pairs cannot exceed the required question count.")
        elif pairs != 0:
            errors.append(f"{label}: set OR-pairs to zero when internal choice is disabled.")

        section_marks = max(0, count) * max(0, marks)
        section_displayed = max(0, count) + (max(0, pairs) if section.internal_choice else 0)
        calculated_total += section_marks
        required_question_count += max(0, count)
        displayed_question_count += section_displayed
        section_calculations.append({
            "name": label,
            "required_question_count": count,
            "choice_pair_count": pairs if section.internal_choice else 0,
            "displayed_question_count": section_displayed,
            "marks_per_question": marks,
            "required_marks": section_marks,
        })

    if blueprint.number_of_questions is not None and blueprint.number_of_questions != required_question_count:
        errors.append(
            f"Required question count ({blueprint.number_of_questions}) does not match "
            f"the section total ({required_question_count})."
        )
    if calculated_total != blueprint.total_marks:
        errors.append(
            f"Target total is {blueprint.total_marks} marks, but required questions calculate to "
            f"{calculated_total} marks."
        )

    _validate_distribution("Difficulty", blueprint.difficulty_distribution, {"EASY", "MEDIUM", "HARD"}, errors)
    _validate_distribution(
        "Bloom",
        blueprint.bloom_distribution,
        {"REMEMBER", "UNDERSTAND", "APPLY", "ANALYZE", "EVALUATE", "CREATE"},
        errors,
    )
    _validate_weights("Unit", blueprint.unit_weightage, _syllabus_names(syllabus, "units"), errors)
    _validate_weights("Topic", blueprint.topic_weightage, _syllabus_names(syllabus, "topics"), errors)

    return BlueprintValidationResult(
        is_valid=not errors,
        errors=errors,
        warnings=[],
        details={
            "section_calculations": section_calculations,
            "calculated_total_marks": calculated_total,
            "target_total_marks": blueprint.total_marks,
            "required_question_count": required_question_count,
            "displayed_question_count": displayed_question_count,
            "difficulty_distribution": blueprint.difficulty_distribution,
            "bloom_distribution": blueprint.bloom_distribution,
        },
    )


def create_blueprint(payload: dict[str, Any]) -> BlueprintRequest:
    return BlueprintRequest.model_validate(payload)
