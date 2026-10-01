from __future__ import annotations

import re
from typing import Any


BLOOM_KEYWORDS = {
    "REMEMBER": ["define", "list", "name", "recall", "identify"],
    "UNDERSTAND": ["explain", "describe", "summarize", "compare", "interpret"],
    "APPLY": ["apply", "use", "demonstrate", "solve"],
    "ANALYZE": ["analyze", "differentiate", "compare", "examine"],
    "EVALUATE": ["evaluate", "justify", "assess", "critique"],
    "CREATE": ["design", "create", "develop", "formulate", "construct"],
}


def classify_bloom(question_text: str) -> str:
    text = question_text.lower().strip()
    if not text:
        return "UNDERSTAND"

    # Prioritize leading imperative verb
    first_word_match = re.match(r"^([a-z]+)", text)
    if first_word_match:
        first_word = first_word_match.group(1)
        for bloom, keywords in BLOOM_KEYWORDS.items():
            if first_word in keywords:
                return bloom

    # Word-boundary search across text
    for bloom, keywords in BLOOM_KEYWORDS.items():
        for keyword in keywords:
            if re.search(rf"\b{re.escape(keyword)}\b", text):
                return bloom

    return "UNDERSTAND"


def validate_bloom_distribution(required: dict[str, int], generated: list[dict[str, Any]]) -> dict[str, Any]:
    actual_counts = {level: 0 for level in BLOOM_KEYWORDS}
    for item in generated:
        level = str(item.get("bloom_level", "UNDERSTAND")).upper()
        actual_counts.setdefault(level, 0)
        actual_counts[level] += 1

    total = len(generated)
    diffs: dict[str, dict[str, Any]] = {}
    if not required:
        return {"is_valid": True, "actual_counts": actual_counts, "distribution": diffs}

    is_percentage = sum(required.values()) == 100
    is_valid = True
    tolerance = 1 if total > 1 else 0

    for level, req in required.items():
        actual = actual_counts.get(level, 0)
        if is_percentage and total > 0:
            expected_count = round((req / 100) * total)
        else:
            expected_count = req

        if abs(actual - expected_count) > tolerance:
            is_valid = False

        diffs[level] = {
            "expected": req,
            "actual": actual,
            "expected_count": expected_count,
        }

    return {"is_valid": is_valid, "actual_counts": actual_counts, "distribution": diffs}
