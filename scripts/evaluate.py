from __future__ import annotations

import json
from pathlib import Path
import sys
from typing import Any

# Ensure project root is on sys.path for direct CLI execution
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.ai.validators import validate_question
from backend.app.ai.services.bloom_checker import BLOOM_KEYWORDS, classify_bloom, validate_bloom_distribution
from backend.app.ai.services.duplicate_checker import detect_duplicates


def evaluate_generated_paper(paper_input: str | Path | dict[str, Any]) -> dict[str, Any]:
    if isinstance(paper_input, (str, Path)):
        paper = json.loads(Path(paper_input).read_text(encoding="utf-8"))
    else:
        paper = dict(paper_input)

    target_total_marks = paper.get("target_total_marks") or paper.get("total_marks", 0)
    all_questions: list[dict[str, Any]] = []
    for section in paper.get("sections", []):
        all_questions.extend(section.get("questions", []))

    required_questions = [q for q in all_questions if not q.get("is_alternative", False)]
    actual_marks = sum(int(q.get("marks", 0) or 0) for q in required_questions)
    target_count = paper.get("required_question_count") or len(required_questions)
    actual_count = len(required_questions)

    validation_meta = paper.get("validation", {})
    status_valid = validation_meta.get("status") != "invalid"
    marks_match = (actual_marks == target_total_marks) if target_total_marks else True
    count_match = (actual_count == target_count) if target_count else True
    # Unit coverage
    covered_units = sorted({str(q.get("unit", "")).strip() for q in all_questions if str(q.get("unit", "")).strip()})
    syllabus_units = [
        str(u.get("name", "")).strip()
        for u in paper.get("syllabus", {}).get("units", [])
        if str(u.get("name", "")).strip()
    ]
    total_unit_count = len(syllabus_units) if syllabus_units else len(covered_units)
    unit_coverage_rate = round(len(covered_units) / total_unit_count, 4) if total_unit_count > 0 else 1.0
    coverage_compliant = (unit_coverage_rate >= 1.0)

    is_compliant = bool(marks_match and count_match and status_valid and coverage_compliant)

    # Duplicate rate
    question_texts = [str(q.get("question_text", "")).strip() for q in all_questions if str(q.get("question_text", "")).strip()]
    duplicate_warnings = detect_duplicates(question_texts)
    duplicate_rate = round(len(duplicate_warnings) / len(question_texts), 4) if question_texts else 0.0

    # Validation pass rate
    valid_count = 0
    for q in all_questions:
        if q.get("validation_status") == "valid":
            valid_count += 1
        else:
            try:
                check = validate_question(q)
                if check.is_valid:
                    valid_count += 1
            except Exception:
                pass
    validation_pass_rate = round(valid_count / len(all_questions), 4) if all_questions else 1.0

    # Bloom distribution
    actual_bloom: dict[str, int] = {level: 0 for level in BLOOM_KEYWORDS}
    for q in all_questions:
        level = str(q.get("bloom_level") or classify_bloom(q.get("question_text", ""))).upper()
        actual_bloom[level] = actual_bloom.get(level, 0) + 1

    blueprint_bloom = paper.get("blueprint", {}).get("bloom_distribution") or {}
    bloom_val = validate_bloom_distribution(blueprint_bloom, required_questions)

    return {
        "blueprint_compliance": is_compliant,
        "blueprint_compliance_details": {
            "target_total_marks": target_total_marks,
            "actual_total_marks": actual_marks,
            "target_question_count": target_count,
            "actual_question_count": actual_count,
            "status_valid": status_valid,
            "coverage_compliant": coverage_compliant,
        },
        "marks_correctness": actual_marks,
        "question_count": len(all_questions),
        "required_question_count": actual_count,
        "unit_coverage": {
            "covered_units": covered_units,
            "covered_count": len(covered_units),
            "total_units": total_unit_count,
            "coverage_rate": unit_coverage_rate,
        },
        "duplicate_rate": duplicate_rate,
        "duplicate_details": {
            "duplicate_count": len(duplicate_warnings),
            "warnings": duplicate_warnings,
        },
        "validation_pass_rate": validation_pass_rate,
        "validation_details": {
            "valid_count": valid_count,
            "total_count": len(all_questions),
        },
        "bloom_distribution": {
            "actual_counts": actual_bloom,
            "validation": bloom_val,
        },
    }


if __name__ == "__main__":
    default_path = Path(__file__).resolve().parents[1] / "data" / "sample" / "paper.json"
    if default_path.exists():
        print(json.dumps(evaluate_generated_paper(default_path), indent=2))
    else:
        print("No generated paper found yet; create one using the API or seed data first.")
