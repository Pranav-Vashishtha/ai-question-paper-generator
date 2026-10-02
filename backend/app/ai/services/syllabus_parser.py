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

    for line in lines:
        unit_match = re.match(
            r"^(unit|module|chapter|part)\s+(\d+|[ivxlcdm]+)\s*[:.\-]?\s*(.*)$",
            line,
            flags=re.I,
        )
        if unit_match:
            kind, number, title = unit_match.groups()
            unit_name = title.strip() or f"{kind.title()} {number}"
            current_unit = {"name": unit_name, "description": [], "topics": []}
            parsed_units.append(current_unit)
            current_section = "unit"
            open_bullet = False
            prev_line = line
            continue

        if NON_CONTENT_HEADER_PATTERN.match(line) or STRICT_NON_CONTENT_HEADER_PATTERN.match(line):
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
            if normalized_label.startswith("topic"):
                topics.append(value)
                if current_unit is not None:
                    current_unit["topics"].append(value)
                else:
                    unassigned_topics.append(value)
            else:
                subtopics.append(value)
                if current_unit is not None:
                    current_unit["topics"].append(value)
            prev_line = line
            continue

        if any(b in line for b in ("●", "•")):
            open_bullet = True

        # Treat any non-unit heading ending with ":" as ignore mode, unless continuing a bullet paragraph or previous line ended with comma
        if line.endswith(":") and len(line) < 120 and not line.startswith(("-", "*", "•", "●")):
            if not (prev_line.endswith(",") or open_bullet):
                current_section = "ignore"
                open_bullet = False
                prev_line = line
                continue

        # Skip all content lines while inside an ignored section until next unit header resumes normal parsing
        if current_section == "ignore":
            prev_line = line
            continue

        bullet_match = re.match(r"^(?:[-*•]|\d+[.)])\s+(.+)$", line)
        if bullet_match and not re.search(r"[●•]", bullet_match.group(1)):
            value = bullet_match.group(1).strip()
            if current_section == "objectives":
                learning_objectives.append(value)
            else:
                topics.append(value)
                if current_unit is not None:
                    current_unit["topics"].append(value)
                else:
                    unassigned_topics.append(value)
            prev_line = line
            continue

        if current_unit is None:
            if not detected_subject and not subject and len(line) < 100:
                detected_subject = line
        else:
            if current_section == "objectives":
                learning_objectives.append(line)
            else:
                current_unit["description"].append(line)
        prev_line = line

    final_subject = subject.strip() or detected_subject.strip()

    if not parsed_units:
        fallback_topics = unassigned_topics or topics
        parsed_units.append({
            "name": final_subject or "Syllabus",
            "description": [],
            "topics": list(dict.fromkeys(fallback_topics)),
        })
    elif unassigned_topics:
        first_unit_topics = parsed_units[0]["topics"]
        first_unit_topics.extend(topic for topic in unassigned_topics if topic not in first_unit_topics)

    for unit in parsed_units:
        desc_text = " ".join(unit["description"]) if isinstance(unit.get("description"), list) else str(unit.get("description", ""))
        if re.search(r"[●•]", desc_text):
            # Split description on "●" and "•" (not commas)
            segments = re.split(r"[●•]", desc_text)
            extracted_topics: list[str] = []
            for seg in segments:
                seg_clean = seg.strip()
                if not seg_clean or len(seg_clean) < 3:
                    continue
                # For each segment, the topic is the text before the first ":" (trimmed, max ~80 chars), or the whole segment if there is no colon
                if ":" in seg_clean:
                    topic_candidate = seg_clean.split(":", 1)[0].strip()
                else:
                    topic_candidate = seg_clean.strip()
                topic_candidate = topic_candidate[:80].rstrip(".;:-").strip()
                if topic_candidate and len(topic_candidate) >= 3:
                    if topic_candidate not in extracted_topics:
                        extracted_topics.append(topic_candidate)
                    if seg_clean not in subtopics:
                        subtopics.append(seg_clean)
            if extracted_topics:
                unit["topics"] = extracted_topics

        # If a unit still has no topics after that, use the unit name as its single topic
        if not unit["topics"]:
            unit_name = str(unit.get("name", "")).strip()
            if unit_name:
                unit["topics"].append(unit_name)

        for topic in unit["topics"]:
            if topic not in topics:
                topics.append(topic)

    units = [
        SyllabusUnit(
            name=str(unit["name"]),
            description=" ".join(unit["description"]).strip(),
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
    )


def parse_document(path: str | Path) -> SyllabusParseResult:
    file_path = Path(path)
    text = file_path.read_text(encoding="utf-8") if file_path.suffix.lower() in {".txt"} else ""
    if file_path.suffix.lower() == ".pdf":
        try:
            from pypdf import PdfReader

            reader = PdfReader(str(file_path))
            text = "\n".join(page.extract_text() or "" for page in reader.pages)
        except Exception:
            text = ""
    elif file_path.suffix.lower() == ".docx":
        try:
            from docx import Document

            doc = Document(str(file_path))
            text = "\n".join(paragraph.text for paragraph in doc.paragraphs)
        except Exception:
            text = ""

    return parse_syllabus_text(text, subject=file_path.stem.replace("_", " ").title())
