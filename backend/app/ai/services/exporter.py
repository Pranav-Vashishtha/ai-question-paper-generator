from __future__ import annotations

import json
from pathlib import Path
from xml.sax.saxutils import escape

from docx import Document
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

QUESTION_TYPE_TITLES = {
    "MCQ": "Multiple Choice Questions (MCQ)",
    "VERY_SHORT_ANSWER": "Very Short Answer Questions",
    "SHORT_ANSWER": "Short Answer Questions",
    "DESCRIPTIVE": "Descriptive Questions",
    "NUMERICAL": "Numerical Questions",
    "PROBLEM_SOLVING": "Problem-Solving Questions",
    "CASE_BASED": "Case-Based Questions",
    "TRUE_FALSE": "True / False Questions",
}


def _type_groups(questions: list[dict]) -> list[tuple[str, list[dict]]]:
    grouped: dict[str, list[dict]] = {}
    for question in questions:
        question_type = str(question.get("question_type", "OTHER")).upper()
        grouped.setdefault(question_type, []).append(question)
    ordered_types = [kind for kind in QUESTION_TYPE_TITLES if kind in grouped]
    ordered_types.extend(sorted(set(grouped) - set(ordered_types)))
    return [(kind, grouped[kind]) for kind in ordered_types]


def _type_title(question_type: str) -> str:
    return QUESTION_TYPE_TITLES.get(
        question_type,
        "Other Questions" if question_type == "OTHER" else f"{question_type.replace('_', ' ').title()} Questions",
    )


def _paper_sections(paper: dict) -> list[dict]:
    source_sections = paper.get("sections") or [{"questions": paper.get("questions", [])}]
    sections: list[dict] = []
    for source_section in source_sections:
        section_title = str(source_section.get("title", "")).strip()
        section_type = str(source_section.get("question_type", "")).upper()
        questions = source_section.get("questions", [])
        if section_type == "MIXED" or not section_title or section_title.lower() == "questions":
            for question_type, grouped_questions in _type_groups(questions):
                title = _type_title(question_type)
                if section_title and section_title.lower() != "questions":
                    title = f"{section_title} - {title}"
                sections.append({"title": title, "questions": grouped_questions})
        elif section_type:
            sections.append({
                "title": f"{section_title} - {_type_title(section_type)}",
                "questions": questions,
            })
        else:
            sections.append({"title": section_title, "questions": questions})
    return sections


def _question_total(sections: list[dict]) -> int:
    return sum(
        int(question.get("marks", 0) or 0)
        for section in sections
        for question in section.get("questions", [])
        if not question.get("is_alternative", False)
    )


def _paper_heading(paper: dict) -> tuple[str, list[str]]:
    title = str(paper.get("exam_name") or paper.get("title") or "Question Paper").strip()
    details: list[str] = []
    for label, key in (
        ("Institution", "institution"),
        ("Academic Session", "academic_session"),
        ("Subject", "subject"),
        ("Course Code", "course_code"),
        ("Semester", "semester"),
        ("Exam Date", "exam_date"),
        ("Duration", "duration"),
    ):
        value = str(paper.get(key, "")).strip()
        if value:
            details.append(f"{label}: {value}")
    return title, details


def _instructions(paper: dict) -> list[str]:
    instructions = paper.get("instructions", [])
    if isinstance(instructions, str):
        instructions = instructions.splitlines()
    return [str(instruction).strip() for instruction in instructions if str(instruction).strip()]


def validate_final_paper(paper: dict) -> list[str]:
    errors: list[str] = []
    source_sections = paper.get("sections") or []
    if not source_sections:
        errors.append("The paper has no sections to export.")

    required_count = 0
    displayed_count = 0
    required_marks = 0
    for section in source_sections:
        questions = section.get("questions", [])
        required_questions = [question for question in questions if not question.get("is_alternative", False)]
        section_marks = 0
        choice_groups: dict[str, list[dict]] = {}
        for question in questions:
            if not str(question.get("question_text", "")).strip():
                errors.append(f"{section.get('title', 'Section')}: question text cannot be empty.")
            try:
                marks = int(question.get("marks", 0))
            except (TypeError, ValueError):
                marks = 0
            if marks <= 0:
                errors.append(f"{section.get('title', 'Section')}: question marks must be greater than zero.")
            if not question.get("unit") or not question.get("topic"):
                errors.append(f"{section.get('title', 'Section')}: each question needs a syllabus unit and topic.")
            if not question.get("is_alternative", False):
                section_marks += marks
            choice_group_id = question.get("choice_group_id")
            if question.get("is_alternative", False) and not choice_group_id:
                errors.append("An alternative question is missing its OR-pair identifier.")
            if choice_group_id:
                choice_groups.setdefault(str(choice_group_id), []).append(question)

        for pair_id, pair in choice_groups.items():
            if len(pair) != 2 or sum(bool(question.get("is_alternative", False)) for question in pair) != 1:
                errors.append(f"Internal-choice group '{pair_id}' must contain one question and one alternative.")
            elif int(pair[0].get("marks", 0)) != int(pair[1].get("marks", 0)):
                errors.append(f"Internal-choice group '{pair_id}' has mismatched marks.")
        expected_pairs = section.get("internal_choice_pair_count")
        if expected_pairs is not None and expected_pairs != len(choice_groups):
            errors.append(f"{section.get('title', 'Section')}: internal-choice pair count does not match its contents.")

        section_required = len(required_questions)
        section_displayed = len(questions)
        if section.get("required_question_count", section_required) != section_required:
            errors.append(f"{section.get('title', 'Section')}: required question count does not match its contents.")
        if section.get("displayed_question_count", section_displayed) != section_displayed:
            errors.append(f"{section.get('title', 'Section')}: displayed question count does not match its contents.")
        if section.get("required_marks", section_marks) != section_marks:
            errors.append(f"{section.get('title', 'Section')}: required marks do not match its questions.")
        required_count += section_required
        displayed_count += section_displayed
        required_marks += section_marks

    if paper.get("required_question_count", required_count) != required_count:
        errors.append("Paper required question count does not match its sections.")
    if paper.get("displayed_question_count", displayed_count) != displayed_count:
        errors.append("Paper displayed question count does not match its sections.")
    target_total = paper.get("target_total_marks")
    if target_total is not None and int(target_total) != required_marks:
        errors.append(f"Paper required marks total {required_marks} does not match target {target_total}.")
    validation = paper.get("validation")
    if isinstance(validation, dict) and validation.get("status") == "invalid":
        errors.append("The paper is marked invalid and cannot be exported.")
    return errors


def export_paper(paper: dict, export_format: str, file_name: str = "question-paper") -> str:
    errors = validate_final_paper(paper)
    if errors:
        raise ValueError("Paper validation failed: " + "; ".join(errors))
    out_dir = Path("data").resolve() / "sample"
    out_dir.mkdir(parents=True, exist_ok=True)
    sections = _paper_sections(paper)
    total_marks = _question_total(sections)
    title, heading_details = _paper_heading(paper)

    if export_format == "json":
        file_path = out_dir / f"{file_name}.json"
        export_data = {**paper, "title": title, "sections": sections, "total_marks": total_marks}
        file_path.write_text(json.dumps(export_data, indent=2), encoding="utf-8")
        return str(file_path)

    if export_format == "docx":
        doc = Document()
        doc.core_properties.title = title
        doc.add_heading(title, 0)
        for detail in heading_details:
            doc.add_paragraph(detail)
        doc.add_paragraph(f"Maximum Marks: {total_marks}")
        instructions = _instructions(paper)
        if instructions:
            doc.add_heading("Instructions", level=1)
            for instruction in instructions:
                doc.add_paragraph(instruction, style="List Number")

        question_number = 0
        for section in sections:
            if section.get("title"):
                doc.add_heading(section["title"], level=1)
            for question in section.get("questions", []):
                question_number += 1
                if question.get("is_alternative", False):
                    doc.add_paragraph("OR")
                display_number = question.get("question_number") or question_number
                marks = int(question.get("marks", 0) or 0)
                doc.add_paragraph(
                    f"Q{display_number}. {str(question.get('question_text', '')).strip()} ({marks} marks)"
                )
                options = question.get("options") or []
                if options:
                    for opt in options:
                        doc.add_paragraph(f"    {str(opt).strip()}")

        total_paragraph = doc.add_paragraph()
        total_run = total_paragraph.add_run(f"Total Marks: {total_marks}")
        total_run.bold = True
        file_path = out_dir / f"{file_name}.docx"
        doc.save(file_path)
        return str(file_path)

    if export_format == "pdf":
        file_path = out_dir / f"{file_name}.pdf"
        document = SimpleDocTemplate(
            str(file_path),
            pagesize=A4,
            rightMargin=20 * mm,
            leftMargin=20 * mm,
            topMargin=18 * mm,
            bottomMargin=18 * mm,
            title=title,
        )
        styles = getSampleStyleSheet()
        question_style = ParagraphStyle(
            "PaperQuestion",
            parent=styles["BodyText"],
            fontName="Helvetica",
            fontSize=11,
            leading=15,
            spaceAfter=12,
        )
        option_style = ParagraphStyle(
            "MCQOption",
            parent=styles["BodyText"],
            fontName="Helvetica",
            fontSize=10,
            leading=14,
            leftIndent=15,
            spaceAfter=3,
        )
        heading_style = ParagraphStyle(
            "PaperSection",
            parent=styles["Heading2"],
            spaceBefore=8,
            spaceAfter=6,
        )
        story = [Paragraph(escape(title), styles["Title"])]
        story.extend(Paragraph(escape(detail), styles["Normal"]) for detail in heading_details)
        story.extend((Paragraph(f"Maximum Marks: {total_marks}", styles["Normal"]), Spacer(1, 10)))
        instructions = _instructions(paper)
        if instructions:
            story.append(Paragraph("Instructions", heading_style))
            story.extend(
                Paragraph(f"{index}. {escape(instruction)}", styles["Normal"])
                for index, instruction in enumerate(instructions, start=1)
            )
            story.append(Spacer(1, 8))

        question_number = 0
        for section in sections:
            if section.get("title"):
                story.append(Paragraph(escape(section["title"]), heading_style))
            for question in section.get("questions", []):
                question_number += 1
                if question.get("is_alternative", False):
                    story.append(Paragraph("<b>OR</b>", styles["Normal"]))
                display_number = question.get("question_number") or question_number
                marks = int(question.get("marks", 0) or 0)
                # Escape raw text THEN replace newlines with <br/> — safe for ReportLab XML
                raw_text = str(question.get("question_text", "")).strip()
                question_text = escape(raw_text).replace("\n", "<br/>")
                options = question.get("options") or []
                story.append(Paragraph(
                    f"Q{display_number}. {question_text} <font color='#555555'>({marks} marks)</font>",
                    question_style if not options else ParagraphStyle("QStem", parent=question_style, spaceAfter=4),
                ))
                if options:
                    for opt in options:
                        story.append(Paragraph(escape(str(opt).strip()), option_style))
                    story.append(Spacer(1, 6))
        story.extend((Spacer(1, 8), Paragraph(f"<b>Total Marks: {total_marks}</b>", styles["Normal"])))
        try:
            document.build(story)
        except Exception as exc:
            raise ValueError(f"PDF rendering failed: {exc}") from exc
        return str(file_path)

    raise ValueError(f"Unsupported export format: {export_format}")