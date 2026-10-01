from __future__ import annotations

from typing import Any

from backend.app.schemas import BlueprintRequest

QUESTION_TYPES = (
    "MCQ",
    "VERY_SHORT_ANSWER",
    "SHORT_ANSWER",
    "DESCRIPTIVE",
    "NUMERICAL",
    "PROBLEM_SOLVING",
    "CASE_BASED",
)
DIFFICULTIES = ("EASY", "MEDIUM", "HARD")
BLOOM_LEVELS = ("REMEMBER", "UNDERSTAND", "APPLY", "ANALYZE", "EVALUATE", "CREATE")


def _weighted_sequence(count: int, values: tuple[str, ...] | list[str], weights: dict[str, int] | None = None) -> list[str]:
    if count <= 0 or not values:
        return []
    normalized_weights = {
        value: max(0, int((weights or {}).get(value, (weights or {}).get(value.lower(), 0))))
        for value in values
    }
    if not any(normalized_weights.values()):
        normalized_weights = {value: 1 for value in values}

    total_weight = sum(normalized_weights.values())
    running = {value: 0 for value in values}
    sequence: list[str] = []
    for _ in range(count):
        for value in values:
            running[value] += normalized_weights[value]
        selected = max(values, key=lambda value: running[value])
        running[selected] -= total_weight
        sequence.append(selected)
    return sequence


def _syllabus_units(syllabus: dict[str, Any]) -> list[dict[str, Any]]:
    units: list[dict[str, Any]] = []
    for item in syllabus.get("units", []):
        if isinstance(item, dict):
            name = str(item.get("name", "")).strip()
            topics = [str(topic).strip() for topic in item.get("topics", []) if str(topic).strip()]
        else:
            name = str(item).strip()
            topics = []
        if name:
            units.append({"name": name, "topics": topics})

    global_topics = [str(topic).strip() for topic in syllabus.get("topics", []) if str(topic).strip()]
    if not units:
        fallback_topics = global_topics
        if not fallback_topics:
            fallback_topics = [
                line.strip(" -*\t")
                for line in str(syllabus.get("raw_text", "")).splitlines()
                if line.strip(" -*\t")
            ]
        if not fallback_topics:
            fallback_topics = [str(syllabus.get("subject", "Syllabus")).strip() or "Syllabus"]
        units.append({"name": str(syllabus.get("subject", "Syllabus")).strip() or "Syllabus", "topics": fallback_topics})
        return units

    unassigned_topics = [
        topic
        for topic in global_topics
        if not any(topic.casefold() == unit_topic.casefold() for unit in units for unit_topic in unit["topics"])
    ]
    for index, topic in enumerate(unassigned_topics):
        units[index % len(units)]["topics"].append(topic)

    for index, unit in enumerate(units):
        if not unit["topics"] and global_topics:
            unit["topics"] = global_topics[index::len(units)] or global_topics
        if not unit["topics"]:
            unit["topics"] = [unit["name"]]
    return units


def _section_values(preference: str, count: int, values: tuple[str, ...], distribution: dict[str, int]) -> list[str]:
    normalized_preference = preference.upper()
    if normalized_preference == "MIXED":
        normalized_distribution = {str(key).upper(): int(value) for key, value in distribution.items()}
        return _weighted_sequence(count, values, normalized_distribution)
    return [normalized_preference] * count


def generate_slots(blueprint: BlueprintRequest | dict[str, Any], syllabus: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    if isinstance(blueprint, dict):
        blueprint = BlueprintRequest.model_validate(blueprint)
    syllabus = syllabus or {}
    units = _syllabus_units(syllabus)
    unit_names = [unit["name"] for unit in units]
    unit_weights = {
        unit_name: int(next(
            (weight for configured_name, weight in blueprint.unit_weightage.items()
             if configured_name.casefold() == unit_name.casefold()),
            0,
        ))
        for unit_name in unit_names
    }

    total_displayed = sum(
        section.required_question_count + (section.choice_pair_count if section.internal_choice else 0)
        for section in blueprint.sections
    )
    unit_sequence = _weighted_sequence(total_displayed, unit_names, unit_weights)
    unit_topic_sequences: dict[str, list[str]] = {}
    unit_counts = {name: unit_sequence.count(name) for name in unit_names}
    for unit in units:
        local_topics = unit["topics"]
        topic_weights = {
            topic: int(next(
                (weight for configured_topic, weight in blueprint.topic_weightage.items()
                 if configured_topic.casefold() == topic.casefold()),
                0,
            ))
            for topic in local_topics
        }
        unit_topic_sequences[unit["name"]] = _weighted_sequence(
            unit_counts[unit["name"]],
            local_topics,
            topic_weights,
        )

    unit_cursor = 0
    topic_cursors = {name: 0 for name in unit_names}

    def next_syllabus_assignment() -> tuple[str, str]:
        nonlocal unit_cursor
        unit_name = unit_sequence[unit_cursor]
        unit_cursor += 1
        topics = unit_topic_sequences[unit_name]
        topic_index = topic_cursors[unit_name]
        topic_cursors[unit_name] += 1
        return unit_name, topics[topic_index]

    slots: list[dict[str, Any]] = []
    for section_index, section in enumerate(blueprint.sections, start=1):
        required_count = section.required_question_count
        question_count = required_count
        if section.question_type.upper() == "MIXED":
            question_types = _weighted_sequence(question_count, QUESTION_TYPES)
        else:
            question_types = [section.question_type.upper()] * question_count
        difficulty_values = _section_values(
            section.difficulty,
            question_count,
            DIFFICULTIES,
            blueprint.difficulty_distribution,
        )
        bloom_values = _section_values(
            section.bloom_level,
            question_count,
            BLOOM_LEVELS,
            blueprint.bloom_distribution,
        )
        pair_count = section.choice_pair_count if section.internal_choice else 0

        for question_index in range(required_count):
            choice_group_id = f"section-{section_index}-pair-{question_index + 1}" if question_index < pair_count else None
            unit_name, topic = next_syllabus_assignment()
            primary = {
                "slot_id": len(slots) + 1,
                "section_name": section.name.strip(),
                "unit": unit_name,
                "question_type": question_types[question_index],
                "marks": section.marks_per_question,
                "difficulty": difficulty_values[question_index],
                "bloom_level": bloom_values[question_index],
                "topic": topic,
                "is_alternative": False,
                "choice_group_id": choice_group_id,
            }
            slots.append(primary)

            if choice_group_id:
                alternative_unit, alternative_topic = next_syllabus_assignment()
                slots.append({
                    **primary,
                    "slot_id": len(slots) + 1,
                    "unit": alternative_unit,
                    "topic": alternative_topic,
                    "is_alternative": True,
                })

    return slots
