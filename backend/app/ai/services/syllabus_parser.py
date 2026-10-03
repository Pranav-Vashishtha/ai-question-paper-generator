from __future__ import annotations

import re
from pathlib import Path

from backend.app.schemas import SyllabusParseResult, SyllabusUnit


# Strict anchor pattern: ONLY for skills, evaluation, marking scheme
STRICT_NON_CONTENT_HEADER_PATTERN = re.compile(
    r"^(?:\d+[\.\)]|[ivxlcdm]+[\.\)])?\s*(?:"
    r"skills?|"
    r"evaluation(?:\s+scheme)?|"
    r"marking\s+scheme"
    r")\s*[:\-]?\s*$",
    re.I,
)

# Prefix pattern with word boundary \b: all other non-content headings
NON_CONTENT_HEADER_PATTERN = re.compile(
    r"^(?:\d+[\.\)]|[ivxlcdm]+[\.\)])?\s*(?:"
    r"learning\s+outcomes?|"
    r"learning\s+objectives?|"
    r"course\s+objectives?|"
    r"course\s+outcomes?|"
    r"program\s+outcomes?|"
    r"assessment\s+pattern|"
    r"examination\s+scheme|"
    r"scheme\s+of\s+examination|"
    r"distribution\s+of\s+(?:theory\s+)?marks|"
    r"course\s+structure|"
    r"unit\s*[/]?\s*chapters?\s*[/]?\s*marks|"
    r"suggested\s+practicals?(?:\s+list)?|"
    r"practical(?:\s+list)?|"
    r"practicals?|"
    r"laboratory\s+(?:work|experiments?)|"
    r"lab\s+(?:experiments?|work|test)|"
    r"references?|"
    r"reference\s+books?|"
    r"text\s+books?|textbooks?|"
    r"suggested\s+reading(?:\s+material)?|"
    r"assignments?|"
    r"project(?:\s+work)?|"
    r"prerequisites?"
    r")\b",
    re.I,
)

CLASS_HEADER_PATTERN = re.compile(
    r"^\s*class\s+(xi\s*i|xii|xi)(?![\s\-–—]*(?:-|to|and|&)\s*(?:xi|xii))\b"
    r"(?:[\s\-–—]+\d{4}[-–—\s\d]*|\s*\([^)]*\)|\s*(?:physics|chemistry|computer\s+science|theory|code\s*(?:no\.?)?\s*\d+)|\s*class\s+(?:xi\s*i|xii|xi))*\s*$",
    re.I,
)

ROMAN_NUMERALS_20 = (
    r"XX|XIX|XVIII|XVII|XVI|XV|XIV|XIII|XII|XI|X|IX|VIII|VII|VI|V|IV|III|II|I"
)
ROMAN_TO_INT = {
    "I": 1, "II": 2, "III": 3, "IV": 4, "V": 5, "VI": 6, "VII": 7, "VIII": 8, "IX": 9, "X": 10,
    "XI": 11, "XII": 12, "XIII": 13, "XIV": 14, "XV": 15, "XVI": 16, "XVII": 17, "XVIII": 18, "XIX": 19, "XX": 20,
}
VALID_NUMERAL_TOKEN = rf"(?:{ROMAN_NUMERALS_20}|\d+|[A-D])"


def _split_outside_parens(text: str, delimiters=(",", ".", ";", "?")) -> list[str]:
    text = re.sub(r"\s+,", ",", text)
    masked_text = re.sub(r"(?<=\b[A-Za-z])\.(?=[A-Za-z])", "\uE000", text)
    chunks: list[str] = []
    current: list[str] = []
    depth = 0
    for char in masked_text:
        if char == "(":
            depth += 1
            current.append(char)
        elif char == ")":
            if depth > 0:
                depth -= 1
            current.append(char)
        elif depth == 0 and char in delimiters:
            chunk = "".join(current).replace("\uE000", ".").strip()
            if len(chunk) >= 3:
                chunks.append(chunk)
            current = []
        else:
            current.append(char)
    if current:
        chunk = "".join(current).replace("\uE000", ".").strip()
        if len(chunk) >= 3:
            chunks.append(chunk)
    return chunks


def _format_topic_name(raw_topic: str) -> str:
    raw_topic = re.sub(r"[ \t]+", " ", raw_topic).strip()
    raw_topic = re.sub(r"(\b\w+)\s+-\s*(\w+)", r"\1-\2", raw_topic)
    raw_topic = re.sub(r"^\d{1,3}\s+", "", raw_topic)
    raw_topic = re.sub(r"^chapter\s*[-–—.]?\s*\d+\s*[:.\-–—]?\s*", "", raw_topic, flags=re.I)
    if not re.match(r"^(?:topic|module|unit|chapter|part)\s+\d+$", raw_topic, re.I):
        raw_topic = re.sub(r"(?<=[.\w])\s+\d{1,3}\s*$", "", raw_topic).strip()
    raw_topic = re.sub(r"^\d{1,3}\s*$", "", raw_topic).strip()
    if re.match(r"^(?:max\.?\s*marks?|total(?:\s+marks?)?|\d+\s+marks?|time\s*:\s*\d+.*)$", raw_topic, re.I):
        return ""
    if ":" in raw_topic:
        cand = raw_topic.split(":", 1)[0].strip()
        if cand and len(cand) >= 3:
            raw_topic = cand
    topic = raw_topic.rstrip(".;:-").strip()
    if len(topic) <= 120:
        return topic
    shortened = topic[:120]
    last_space = shortened.rfind(" ")
    if last_space > 0:
        shortened = shortened[:last_space]
    shortened = shortened.rstrip(",;:- ")
    if shortened.count("(") > shortened.count(")"):
        paren_idx = shortened.rfind("(")
        if paren_idx > 0:
            shortened = shortened[:paren_idx]
        shortened = shortened.rstrip(",;:- ")
    return shortened.rstrip(",;:- ") + "…"


def _is_marks_table_pseudo_unit(unit: dict) -> bool:
    content_lines = [l.strip() for l in unit.get("main_content", []) if l.strip()]
    if not content_lines:
        return False

    def _is_table_line(l: str) -> bool:
        l_norm = re.sub(r"^\d{1,3}\s+", "", l).strip()
        if re.match(r"^(?:chapter|unit)\s*[-–—.]?\s*(?:[ivxlcdm]+|\d+)\b", l_norm, re.I):
            return True
        if re.match(r"^(?:total\s+)?\d+(?:\s+marks?)?$", l_norm, re.I):
            return True
        if re.match(r"^(?:time\s*:\s*\d+|theory|course\s+structure)\b", l_norm, re.I):
            return True
        if not re.search(r"[,;:.!?]", l_norm) and len(l_norm.split()) <= 10:
            return True
        return False

    if all(_is_table_line(l) for l in content_lines):
        return True

    return False


def parse_syllabus_text(text: str, subject: str = "") -> SyllabusParseResult:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    parsed_units: list[dict[str, object]] = []
    topics: list[str] = []
    subtopics: list[str] = []
    learning_objectives: list[str] = []
    unassigned_topics: list[str] = []
    current_unit: dict[str, object] | None = None
    detected_subject: str = ""
    current_section: str = "unit"
    prev_line: str = ""
    open_bullet: bool = False
    current_class: str | None = None
    detected_classes: set[str] = set()
    in_note_block: bool = False

    has_unit_headings = any(
        re.search(r"^\s*unit[\s:.\-–—]+(?:" + ROMAN_NUMERALS_20 + r"|\d+)(?=[\s:.\-–—]|$)", l, re.I)
        for l in lines
    )
    unit_prefix = r"(unit|module|part)" if has_unit_headings else r"(unit|module|chapter|part)"
    unit_regex = re.compile(
        rf"^{unit_prefix}[\s:.\-–—]+({VALID_NUMERAL_TOKEN})(?=[\s:.\-–—]|$)(?:[\s:.\-–—]+(.*)|$)",
        re.I,
    )

    has_prefix_headings = any(unit_regex.match(l) for l in lines)
    numbered_unit_regex = re.compile(r"^\s*(\d{1,2})\.\s+([A-Z][A-Za-z0-9\s,\-–—]{2,60})\s*$")

    for line in lines:
        match_line = re.sub(r"^#+\s*", "", line).strip()
        norm_line_for_class = re.sub(r"(?<=[XIVxiv])\s+(?=[XIVxiv])", "", match_line)
        m_cls = CLASS_HEADER_PATTERN.match(norm_line_for_class)
        if m_cls:
            c_raw = m_cls.group(1).upper().replace(" ", "")
            current_class = "Class XII" if c_raw == "XII" else "Class XI"
            detected_classes.add(current_class)
            current_unit = None
            prev_line = line
            continue

        unit_match = unit_regex.match(match_line)
        if not unit_match and not has_prefix_headings:
            m_num = numbered_unit_regex.match(match_line)
            if m_num:
                num_str, title_str = m_num.groups()
                class MockMatch:
                    def groups(self):
                        return ("Unit", num_str, title_str)
                unit_match = MockMatch()
        if unit_match:
            in_note_block = False
            kind, number, title = unit_match.groups()
            unit_name = (title or "").strip() or f"{kind.title()} {number}"
            current_unit = {
                "name": unit_name,
                "description": [],
                "main_content": [],
                "topics": [],
                "class": current_class,
                "numeral": (number or "").strip().upper(),
            }
            parsed_units.append(current_unit)
            current_section = "unit"
            open_bullet = False
            prev_line = line
            continue

        if NON_CONTENT_HEADER_PATTERN.match(line) or STRICT_NON_CONTENT_HEADER_PATTERN.match(line):
            in_note_block = False
            obj_match = re.match(
                r"^(?:\d+[\.\)]|[ivxlcdm]+[\.\)])?\s*(?:learning\s+objectives?|course\s+objectives?|objectives?)\s*[:\-]?\s*(.*)$",
                line,
                flags=re.I,
            )
            if obj_match:
                current_section = "objectives"
                val = obj_match.group(1).strip()
                if val:
                    learning_objectives.append(val)
            else:
                current_section = "ignore"
            open_bullet = False
            prev_line = line
            continue

        subject_match = re.match(
            r"^(?:subject|course(?:\s+name)?|title)\s*[:\-]\s*(.+)$",
            line,
            flags=re.I,
        )
        if subject_match:
            if not detected_subject:
                detected_subject = subject_match.group(1).strip()
            prev_line = line
            continue

        label_match = re.match(
            r"^(topics?|subtopics?)\s*[:\-]\s*(.*)$",
            line,
            flags=re.I,
        )
        if label_match:
            label, value = label_match.groups()
            value = value.strip()
            if not value:
                current_section = "topics"
                prev_line = line
                continue
            normalized_label = label.lower()
            formatted_val = _format_topic_name(value)
            if normalized_label.startswith("topic"):
                topics.append(formatted_val)
                if current_unit is not None:
                    current_unit["topics"].append(formatted_val)
                    current_unit["description"].append(line)
                else:
                    unassigned_topics.append(formatted_val)
            else:
                subtopics.append(value)
                if current_unit is not None:
                    current_unit["topics"].append(formatted_val)
                    current_unit["description"].append(line)
            prev_line = line
            continue

        if any(b in line for b in ("●", "•")):
            open_bullet = True

        # Treat any non-unit heading ending with ":" as ignore mode when outside a unit
        if current_unit is None and line.endswith(":") and len(line) < 120 and not line.startswith(("-", "*", "•", "●")):
            if not (prev_line.endswith(",") or open_bullet):
                current_section = "ignore"
                open_bullet = False
                prev_line = line
                continue

        # Skip all content lines while inside an ignored section until next unit header resumes normal parsing
        if current_section == "ignore":
            prev_line = line
            continue

        if current_unit is not None:
            if in_note_block:
                current_unit["description"].append(line)
                prev_line = line
                continue

            note_m = re.search(r"\bnote\s*:", line, re.I)
            if note_m:
                pre = line[:note_m.start()].strip()
                note_part = line[note_m.start():].strip()
                if pre:
                    current_unit["main_content"].append(pre)
                    current_unit["description"].append(pre)
                current_unit["description"].append(note_part)
                in_note_block = True
                prev_line = line
                continue

            bullet_match = re.match(r"^(?:[-*•]|\d+[.)])\s+(.+)$", line)
            if bullet_match and not re.search(r"[●•]", bullet_match.group(1)):
                value = bullet_match.group(1).strip()
                if current_section == "objectives":
                    learning_objectives.append(value)
                else:
                    formatted_val = _format_topic_name(value)
                    if formatted_val and len(formatted_val) >= 3:
                        topics.append(formatted_val)
                        current_unit["topics"].append(formatted_val)
                    current_unit["description"].append(line)
                prev_line = line
                continue

            current_unit["main_content"].append(line)
            current_unit["description"].append(line)
        else:
            if not detected_subject and not subject and len(line) < 100:
                detected_subject = line
        prev_line = line

    final_subject = subject.strip() or detected_subject.strip()

    parsed_units = [u for u in parsed_units if not _is_marks_table_pseudo_unit(u)]

    has_xi_xii_title = bool(re.search(r"\b(?:class\s*)?xi\s*[-–—]\s*xii\b", text[:3000], re.I))
    if has_xi_xii_title and len(detected_classes) < 2:
        max_numeral_val = 0
        restart_idx = None
        for idx, u in enumerate(parsed_units):
            numeral = str(u.get("numeral", "")).strip().upper()
            val = ROMAN_TO_INT.get(numeral, 0)
            if val == 1 and max_numeral_val >= 10:
                restart_idx = idx
                break
            if val > max_numeral_val:
                max_numeral_val = val

        if restart_idx is not None:
            for idx in range(restart_idx):
                parsed_units[idx]["class"] = "Class XI"
            for idx in range(restart_idx, len(parsed_units)):
                parsed_units[idx]["class"] = "Class XII"
            detected_classes.add("Class XI")
            detected_classes.add("Class XII")

    has_multiple_classes = len(detected_classes) >= 2

    for unit in parsed_units:
        if has_multiple_classes and unit.get("class"):
            unit["name"] = f"{unit['class']} – {unit['name']}"

        chapter_topics: list[str] = []
        normalized_content: list[str] = []
        for l in unit.get("main_content", []):
            chap_m = re.match(r"^chapter\s*[-–—.]?\s*\d+\s*[:.\-–—]?\s*(.*)$", l, re.I)
            if chap_m:
                chap_title = _format_topic_name(chap_m.group(1))
                if chap_title and len(chap_title) >= 3 and chap_title not in chapter_topics:
                    chapter_topics.append(chap_title)
            else:
                normalized_content.append(l)

        main_text = " ".join(normalized_content)
        main_text = re.sub(r"[ \t]+", " ", main_text).strip()

        desc_raw = " ".join(unit["description"]) if isinstance(unit.get("description"), list) else str(unit.get("description", ""))
        desc_clean = re.sub(r"[ \t]+", " ", desc_raw).strip()
        desc_clean = re.sub(r"(\b\w+)\s+-\s*(\w+)", r"\1-\2", desc_clean)
        desc_clean = re.sub(r"(?<=[.\w])\s+\d{1,3}\s*$", "", desc_clean).strip()
        unit["description_text"] = desc_clean

        if re.search(r"[●•]", main_text):
            segments = re.split(r"[●•]", main_text)
            extracted_topics: list[str] = list(chapter_topics)
            for seg in segments:
                seg_clean = seg.strip()
                if not seg_clean or len(seg_clean) < 3:
                    continue
                topic_candidate = _format_topic_name(seg_clean)
                if topic_candidate and len(topic_candidate) >= 3:
                    if topic_candidate not in extracted_topics:
                        extracted_topics.append(topic_candidate)
                    if seg_clean not in subtopics:
                        subtopics.append(seg_clean)
            if extracted_topics:
                unit["topics"] = extracted_topics
        elif not unit["topics"] or (len(unit["topics"]) == 1 and len(main_text) > 300):
            prose_candidates = _split_outside_parens(main_text)
            extracted_topics = list(chapter_topics)
            for cand in prose_candidates:
                formatted = _format_topic_name(cand)
                if formatted and len(formatted) >= 3 and formatted not in extracted_topics:
                    extracted_topics.append(formatted)
            # If prose splitting yields exactly one fragment longer than 8 words,
            # use the unit title as the single topic instead (keep sentence in description).
            if len(extracted_topics) == 1 and len(extracted_topics[0].split()) > 8:
                extracted_topics = []

            if extracted_topics:
                unit["topics"] = extracted_topics
            else:
                unit_name = str(unit.get("name", "")).strip()
                if unit_name:
                    unit["topics"] = [unit_name]

        for topic in unit["topics"]:
            if topic not in topics:
                topics.append(topic)

    if not parsed_units:
        fallback_topics = unassigned_topics or topics
        parsed_units.append({
            "name": final_subject or "Syllabus",
            "description": [],
            "main_content": [],
            "topics": list(dict.fromkeys(fallback_topics)),
        })
    elif unassigned_topics:
        first_unit_topics = parsed_units[0]["topics"]
        first_unit_topics.extend(topic for topic in unassigned_topics if topic not in first_unit_topics)

    units = [
        SyllabusUnit(
            name=str(unit["name"]),
            description=unit.get("description_text", " ".join(unit["description"])).strip(),
            topics=list(dict.fromkeys(unit["topics"])),
        )
        for unit in parsed_units
    ]

    return SyllabusParseResult(
        subject=final_subject,
        units=units,
        topics=list(dict.fromkeys(topics)),
        subtopics=list(dict.fromkeys(subtopics)),
        learning_objectives=list(dict.fromkeys(learning_objectives)),
        raw_text=text,
        parse_method="fallback",
    )


def parse_document(path: str | Path, use_llm: bool = False) -> SyllabusParseResult:
    res, _, _ = parse_syllabus(path, use_llm=use_llm)
    return res


def parse_syllabus(
    text_or_path: str | Path, subject: str = "", use_llm: bool = True
) -> tuple[SyllabusParseResult, str, float]:
    """
    Unified entry point for syllabus parsing across all boards and formats.
    Pipeline:
      1. Stage 1: Extraction & Section Pruning
      2. Stage 2: SQLite Cache Lookup -> Groq LLM Structuring with Strict Grounding
      3. Stage 3: Deterministic Hardened Fallback Parser
    Returns (result, parse_method, grounding_seconds).
    """
    import os
    import hashlib
    import time
    from backend.app.config import settings
    from backend.app.ai.services.syllabus_extractor import (
        extract_and_clean_syllabus,
        prune_non_syllabus_sections,
        _clean_page_lines,
    )
    from backend.app.db.syllabus_cache import get_cached_syllabus, set_cached_syllabus

    ai_flag = os.getenv("SYLLABUS_AI_PARSE", getattr(settings, "SYLLABUS_AI_PARSE", "0"))
    ai_enabled = str(ai_flag).strip().lower() in {"1", "true", "yes", "on"}
    effective_use_llm = bool(use_llm and ai_enabled)

    t0 = time.monotonic()
    cleaned_text = ""
    is_path = False

    try:
        p = Path(text_or_path)
        if p.exists() and p.is_file():
            is_path = True
            cleaned_text = extract_and_clean_syllabus(p)
            if not subject:
                subject = p.stem.replace("_", " ").title()
    except Exception:
        pass

    if not is_path:
        raw_text = str(text_or_path)
        cleaned_text = prune_non_syllabus_sections("\n".join(_clean_page_lines(raw_text)))

    grounding_time = 0.0
    text_hash = hashlib.sha256(cleaned_text.encode("utf-8")).hexdigest()

    # Cache lookup (works for both basic and AI parses)
    cached = get_cached_syllabus(text_hash)
    if cached is not None:
        cached_data, cached_method = cached
        res = SyllabusParseResult(**cached_data)
        res.parse_method = cached_method
        return res, cached_method, 0.0

    if effective_use_llm and cleaned_text:
        from backend.app.ai.services.syllabus_llm_parser import parse_syllabus_with_llm
        llm_res, method, g_time = parse_syllabus_with_llm(cleaned_text, subject=subject, wall_clock_start=t0)
        grounding_time = g_time
        if llm_res is not None:
            return llm_res, method, grounding_time
        fallback_res = parse_syllabus_text(cleaned_text, subject=subject)
        fallback_res.parse_method = "fallback"
        return fallback_res, "fallback", grounding_time

    # SYLLABUS_AI_PARSE off / disabled: skip LLM entirely, parse_method="basic"
    basic_res = parse_syllabus_text(cleaned_text, subject=subject)
    basic_res.parse_method = "basic"
    set_cached_syllabus(
        text_hash,
        subject=subject or "Syllabus",
        parse_result=basic_res.model_dump(),
        parse_method="basic",
    )
    return basic_res, "basic", 0.0
