from __future__ import annotations

import re
from typing import Iterable

from backend.app.schemas import QuestionModel

GENERIC_TOPIC_WORDS = {
    "and", "the", "for", "with", "system", "systems", "management",
    "introduction", "intro", "basics", "basic", "overview", "concept",
    "concepts", "fundamentals", "fundamental", "theory", "principles",
    "principle", "part", "unit", "data", "methods", "techniques",
}


def _match_topic_relevance(slot_topic: str, cand_topic: str) -> int:
    """
    Score relevance between slot topic and question bank candidate topic.
    Matches against candidate topic ONLY (never unit or question text).
    Returns a score > 0 only if there is a genuine, non-generic topic match.
    """
    slot_clean = slot_topic.lower().strip()
    cand_clean = cand_topic.lower().strip()
    if not slot_clean or not cand_clean:
        return 0

    # 1. Exact match (case-insensitive)
    if slot_clean == cand_clean:
        return 10

    # 2. Meaningful whole-phrase substring (min 4 chars)
    if len(slot_clean) >= 4 and slot_clean in cand_clean:
        return 9
    if len(cand_clean) >= 4 and cand_clean in slot_clean:
        return 9

    # 3. Meaningful token overlap (excluding generic words)
    slot_words = {w for w in re.split(r"\W+", slot_clean) if len(w) > 2 and w not in GENERIC_TOPIC_WORDS}
    cand_words = {w for w in re.split(r"\W+", cand_clean) if len(w) > 2 and w not in GENERIC_TOPIC_WORDS}

    if not slot_words or not cand_words:
        return 0

    overlap = slot_words & cand_words
    if overlap:
        min_len = min(len(slot_words), len(cand_words))
        if len(overlap) / min_len >= 0.5:
            return 6 + len(overlap) * 2

    return 0


def find_relevant_questions(
    question_bank: Iterable[QuestionModel],
    *,
    keyword: str = "",
    unit: str | None = None,
    subject: str = "",
) -> list[QuestionModel]:
    """
    Search question bank matching candidate topic ONLY against the slot keyword.
    Does not match against unit strings or question text.
    Filters by subject when a subject is provided (empty-subject questions match only when no subject filter is given).
    Returns matches meeting the topic relevance threshold, sorted by score descending.
    """
    scored_matches: list[tuple[int, QuestionModel]] = []
    slot_topic = keyword.strip()
    target_subject = subject.strip().lower()

    if not slot_topic:
        return []

    for question in question_bank:
        if target_subject:
            cand_subject = str(question.subject or "").strip().lower()
            if not cand_subject:
                # empty-subject questions match only when no subject filter is given
                continue
            if target_subject not in cand_subject and cand_subject not in target_subject:
                continue

        cand_topic = str(question.topic or "").strip()
        score = _match_topic_relevance(slot_topic, cand_topic)
        if score > 0:
            scored_matches.append((score, question))

    scored_matches.sort(key=lambda item: item[0], reverse=True)
    return [question for _, question in scored_matches]
