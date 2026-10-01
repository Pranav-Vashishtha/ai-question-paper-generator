from __future__ import annotations

from typing import Any

from backend.app.schemas import QuestionModel, QuestionValidationResult, ValidationIssue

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
}
VALID_DIFFICULTIES = {"EASY", "MEDIUM", "HARD"}
VALID_BLOOMS = {"REMEMBER", "UNDERSTAND", "APPLY", "ANALYZE", "EVALUATE", "CREATE"}


def validate_question(question: QuestionModel | dict[str, Any], *, slot: dict[str, Any] | None = None) -> QuestionValidationResult:
    """Validate a generated question against schema and content rules."""
    if isinstance(question, dict):
        question = QuestionModel(**question)

    issues: list[ValidationIssue] = []

    if not question.question_text or not question.question_text.strip():
        issues.append(ValidationIssue(field="question_text", message="Question text is required."))

    if question.marks <= 0:
        issues.append(ValidationIssue(field="marks", message="Marks must be greater than zero."))

    if question.question_type.upper() not in VALID_QUESTION_TYPES:
        issues.append(ValidationIssue(field="question_type", message="Question type is invalid."))

    if question.difficulty.upper() not in VALID_DIFFICULTIES:
        issues.append(ValidationIssue(field="difficulty", message="Difficulty is invalid."))

    if question.bloom_level.upper() not in VALID_BLOOMS:
        issues.append(ValidationIssue(field="bloom_level", message="Bloom level is invalid."))

    if question.question_type == "MCQ":
        options = question.options or []
        if len(options) < 4:
            issues.append(ValidationIssue(field="options", message="MCQ questions require at least 4 options."))
        if not question.correct_answer:
            issues.append(ValidationIssue(field="correct_answer", message="MCQ question must include a valid correct answer."))
        elif question.correct_answer not in options:
            issues.append(ValidationIssue(field="correct_answer", message="Correct answer must match one of the supplied options."))

    if slot:
        if slot.get("marks") and question.marks != int(slot["marks"]):
            issues.append(ValidationIssue(field="marks", message="Question marks do not match the slot allocation."))
        if slot.get("question_type") and question.question_type != str(slot["question_type"]):
            issues.append(ValidationIssue(field="question_type", message="Question type does not match the slot allocation."))
        if slot.get("difficulty") and question.difficulty.upper() != str(slot["difficulty"]).upper():
            issues.append(ValidationIssue(field="difficulty", message="Question difficulty does not match the slot difficulty."))
        if slot.get("bloom_level") and question.bloom_level.upper() != str(slot["bloom_level"]).upper():
            issues.append(ValidationIssue(field="bloom_level", message="Question Bloom category does not match the slot requirement."))
        if slot.get("section_name") and question.section_name != str(slot["section_name"]):
            issues.append(ValidationIssue(field="section_name", message="Question section does not match the slot allocation."))
        if slot.get("unit") and question.unit != str(slot["unit"]):
            issues.append(ValidationIssue(field="unit", message="Question unit does not match the slot allocation."))
        if slot.get("topic") and question.topic != str(slot["topic"]):
            issues.append(ValidationIssue(field="topic", message="Question topic does not match the slot allocation."))

    return QuestionValidationResult(is_valid=not issues, issues=issues)
