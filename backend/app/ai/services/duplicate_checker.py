from __future__ import annotations

import re
from typing import Iterable

from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity


def normalize_text(text: str) -> str:
    text = text.lower()
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def detect_duplicates(question_bank: Iterable[str]) -> list[dict[str, float | str]]:
    entries = list(question_bank)
    if len(entries) < 2:
        return []

    vectorizer = TfidfVectorizer(stop_words="english")
    matrix = vectorizer.fit_transform([normalize_text(item) for item in entries])
    sims = cosine_similarity(matrix)
    warnings: list[dict[str, float | str]] = []

    for i in range(len(entries)):
        for j in range(i + 1, len(entries)):
            score = float(sims[i, j])
            if score >= 0.8:
                warnings.append({"first": entries[i], "second": entries[j], "similarity": round(score, 4)})
    return warnings


def is_duplicate(
    candidate: str,
    existing_questions: Iterable[str],
    threshold: float = 0.8,
) -> tuple[bool, float]:
    candidate_norm = normalize_text(candidate)
    if not candidate_norm:
        return False, 0.0

    existing_list = [q for q in existing_questions if normalize_text(q)]
    if not existing_list:
        return False, 0.0

    for existing in existing_list:
        if candidate_norm == normalize_text(existing):
            return True, 1.0

    all_entries = [*existing_list, candidate]
    try:
        vectorizer = TfidfVectorizer(stop_words="english")
        matrix = vectorizer.fit_transform([normalize_text(item) for item in all_entries])
        candidate_vector = matrix[-1]
        existing_vectors = matrix[:-1]
        sims = cosine_similarity(candidate_vector, existing_vectors)[0]
        max_sim = float(max(sims)) if len(sims) > 0 else 0.0
        if max_sim >= threshold:
            return True, round(max_sim, 4)
    except ValueError:
        pass

    return False, 0.0
