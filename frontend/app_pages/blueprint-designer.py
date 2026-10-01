from pathlib import Path
import sys

_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

import streamlit as st

from frontend.api_client import api_request

QUESTION_TYPE_LABELS = {
    "MCQ": "MCQ",
    "VERY_SHORT_ANSWER": "Very Short Answer",
    "SHORT_ANSWER": "Short Answer",
    "DESCRIPTIVE": "Descriptive",
    "NUMERICAL": "Numerical",
    "PROBLEM_SOLVING": "Problem Solving",
    "CASE_BASED": "Case Based",
    "MIXED": "Mixed",
}
QUESTION_TYPES = list(QUESTION_TYPE_LABELS)
DIFFICULTIES = ["EASY", "MEDIUM", "HARD", "MIXED"]
BLOOM_LEVELS = ["REMEMBER", "UNDERSTAND", "APPLY", "ANALYZE", "EVALUATE", "CREATE", "MIXED"]


def _uniform_percentages(names: list[str]) -> dict[str, int]:
    if not names:
        return {}
    base, remainder = divmod(100, len(names))
    return {name: base + (index < remainder) for index, name in enumerate(names)}


def _section_label(index: int) -> str:
    label = ""
    value = index + 1
    while value:
        value, remainder = divmod(value - 1, 26)
        label = chr(65 + remainder) + label
    return f"Section {label}"


st.title("Blueprint Designer")

syllabus = st.session_state.get("syllabus")
if not syllabus:
    st.info("Parse a syllabus before designing its examination blueprint.")
    st.page_link("app_pages/syllabus-upload.py", label="Go to Syllabus Upload ➔", icon=":material/upload_file:")
    st.stop()

saved_blueprint = st.session_state.get("blueprint_draft", st.session_state.get("blueprint", {}))
saved_sections = saved_blueprint.get("sections", [])
units = [
    unit.get("name", "") if isinstance(unit, dict) else str(unit)
    for unit in syllabus.get("units", [])
]
units = [unit for unit in units if unit]
topics = list(dict.fromkeys(
    [str(topic) for topic in syllabus.get("topics", []) if str(topic).strip()]
    + [
        str(topic)
        for unit in syllabus.get("units", [])
        if isinstance(unit, dict)
        for topic in unit.get("topics", [])
        if str(topic).strip()
    ]
))

section_count_default = len(saved_sections) or len(units) or 1
number_of_sections = st.number_input(
    "Number of sections",
    min_value=1,
    max_value=30,
    value=min(section_count_default, 30),
    step=1,
)

saved_difficulty_distribution = saved_blueprint.get("difficulty_distribution", {})
saved_bloom_distribution = saved_blueprint.get("bloom_distribution", {})
saved_unit_weightage = saved_blueprint.get("unit_weightage", {})
saved_topic_weightage = saved_blueprint.get("topic_weightage", {})
configure_difficulty = st.checkbox(
    "Configure mixed difficulty percentages",
    value=bool(saved_difficulty_distribution),
)
configure_bloom = st.checkbox(
    "Configure mixed Bloom percentages",
    value=bool(saved_bloom_distribution),
)
configure_units = st.checkbox(
    "Configure unit weights",
    value=bool(saved_unit_weightage),
)
configure_topics = st.checkbox(
    "Configure topic weights",
    value=bool(saved_topic_weightage),
    disabled=not topics,
)

default_sections_total = sum(
    int(section.get("required_question_count", section.get("question_count", 0)))
    * int(section.get("marks_per_question", 0))
    for section in saved_sections
)
total_default = int(saved_blueprint.get("total_marks", 0)) or default_sections_total or int(number_of_sections)

with st.form("blueprint_form"):
    st.subheader("Examination details")
    institution_col, exam_col = st.columns(2)
    institution = institution_col.text_input("Institution / University", value=saved_blueprint.get("institution", ""))
    exam_name = exam_col.text_input("Exam name", value=saved_blueprint.get("exam_name", ""))
    session_col, subject_col = st.columns(2)
    academic_session = session_col.text_input("Academic session", value=saved_blueprint.get("academic_session", ""))
    subject = subject_col.text_input("Subject", value=saved_blueprint.get("subject", syllabus.get("subject", "")))
    course_col, semester_col = st.columns(2)
    course_code = course_col.text_input("Course code", value=saved_blueprint.get("course_code", ""))
    semester = semester_col.text_input("Semester", value=saved_blueprint.get("semester", ""))
    date_col, duration_col, marks_col = st.columns(3)
    exam_date = date_col.text_input("Exam date", value=saved_blueprint.get("exam_date", ""))
    duration = duration_col.text_input("Duration", value=saved_blueprint.get("duration", ""))
    total_marks = marks_col.number_input(
        "Target total marks",
        min_value=1,
        max_value=100000,
        value=min(max(total_default, 1), 100000),
        step=1,
    )
    instructions_text = st.text_area(
        "Paper instructions (one per line)",
        value="\n".join(saved_blueprint.get("instructions", [])),
    )

    if configure_difficulty:
        st.subheader("Mixed difficulty distribution")
        difficulty_defaults = {**_uniform_percentages(DIFFICULTIES[:3]), **saved_difficulty_distribution}
        difficulty_columns = st.columns(3)
        difficulty_distribution = {
            level: int(difficulty_columns[index].number_input(
                f"{level.title()} %",
                min_value=0,
                max_value=100,
                value=int(difficulty_defaults[level]),
                key=f"difficulty_percent_{level}",
            ))
            for index, level in enumerate(DIFFICULTIES[:3])
        }
    else:
        difficulty_distribution = {}

    if configure_bloom:
        st.subheader("Mixed Bloom distribution")
        bloom_levels = BLOOM_LEVELS[:-1]
        bloom_defaults = {**_uniform_percentages(bloom_levels), **saved_bloom_distribution}
        bloom_columns = st.columns(3)
        bloom_distribution = {}
        for index, level in enumerate(bloom_levels):
            column = bloom_columns[index % len(bloom_columns)]
            bloom_distribution[level] = int(column.number_input(
                f"{level.title()} %",
                min_value=0,
                max_value=100,
                value=int(bloom_defaults[level]),
                key=f"bloom_percent_{level}",
            ))
    else:
        bloom_distribution = {}

    if configure_units and units:
        st.subheader("Unit weights")
        unit_defaults = {**_uniform_percentages(units), **saved_unit_weightage}
        unit_columns = st.columns(3)
        unit_weightage = {
            unit: int(unit_columns[index % len(unit_columns)].number_input(
                f"{unit} %",
                min_value=0,
                max_value=100,
                value=int(unit_defaults[unit]),
                key=f"unit_weight_{index}",
            ))
            for index, unit in enumerate(units)
        }
    else:
        unit_weightage = {}

    if configure_topics and topics:
        st.subheader("Topic weights")
        topic_defaults = {**_uniform_percentages(topics), **saved_topic_weightage}
        topic_columns = st.columns(3)
        topic_weightage = {
            topic: int(topic_columns[index % len(topic_columns)].number_input(
                f"{topic} %",
                min_value=0,
                max_value=100,
                value=int(topic_defaults[topic]),
                key=f"topic_weight_{index}",
            ))
            for index, topic in enumerate(topics)
        }
    else:
        topic_weightage = {}

    st.subheader("Section configuration")
    section_payloads = []
    for index in range(int(number_of_sections)):
        previous = saved_sections[index] if index < len(saved_sections) else {}
        default_name = previous.get("name") or _section_label(index)
        count_default = int(previous.get("required_question_count", previous.get("question_count", 1)))
        count_default = max(1, count_default)
        marks_default = max(1, int(previous.get("marks_per_question", 1)))

        st.markdown(f"### Section {index + 1}")
        name_col, count_col, marks_per_col = st.columns([2, 1, 1])
        section_name = name_col.text_input("Section name", value=default_name, key=f"section_name_{index}")
        required_count = int(count_col.number_input(
            "Required questions",
            min_value=1,
            max_value=1000,
            value=min(count_default, 1000),
            key=f"required_count_{index}",
        ))
        marks_per_question = int(marks_per_col.number_input(
            "Marks per question",
            min_value=1,
            max_value=1000,
            value=min(marks_default, 1000),
            key=f"marks_per_question_{index}",
        ))

        type_col, difficulty_col, bloom_col = st.columns(3)
        previous_type = str(previous.get("question_type", "MIXED")).upper()
        section_type = type_col.selectbox(
            "Question type",
            QUESTION_TYPES,
            index=QUESTION_TYPES.index(previous_type) if previous_type in QUESTION_TYPES else QUESTION_TYPES.index("MIXED"),
            format_func=QUESTION_TYPE_LABELS.get,
            key=f"section_type_{index}",
        )
        previous_difficulty = str(previous.get("difficulty", "MIXED")).upper()
        section_difficulty = difficulty_col.selectbox(
            "Difficulty",
            DIFFICULTIES,
            index=DIFFICULTIES.index(previous_difficulty) if previous_difficulty in DIFFICULTIES else DIFFICULTIES.index("MIXED"),
            format_func=lambda value: value.title(),
            key=f"section_difficulty_{index}",
        )
        previous_bloom = str(previous.get("bloom_level", "MIXED")).upper()
        section_bloom = bloom_col.selectbox(
            "Bloom level",
            BLOOM_LEVELS,
            index=BLOOM_LEVELS.index(previous_bloom) if previous_bloom in BLOOM_LEVELS else BLOOM_LEVELS.index("MIXED"),
            format_func=lambda value: value.title(),
            key=f"section_bloom_{index}",
        )
        internal_choice = st.checkbox(
            "Enable internal choice",
            value=bool(previous.get("internal_choice", False)),
            key=f"internal_choice_{index}",
        )
        previous_pairs = int(previous.get("choice_pair_count", required_count if internal_choice else 0))
        choice_pair_count = int(st.number_input(
            "OR-pairs (each adds one displayed alternative)",
            min_value=0,
            max_value=required_count,
            value=min(max(previous_pairs, 0), required_count) if internal_choice else 0,
            disabled=not internal_choice,
            key=f"choice_pair_count_{index}",
        ))
        section_payloads.append({
            "name": section_name,
            "question_type": section_type,
            "required_question_count": required_count,
            "marks_per_question": marks_per_question,
            "difficulty": section_difficulty,
            "bloom_level": section_bloom,
            "internal_choice": internal_choice,
            "choice_pair_count": choice_pair_count if internal_choice else 0,
        })

    submitted = st.form_submit_button("Validate blueprint")

if submitted:
    payload = {
        "institution": institution.strip(),
        "exam_name": exam_name.strip(),
        "academic_session": academic_session.strip(),
        "subject": subject.strip(),
        "course_code": course_code.strip(),
        "semester": semester.strip(),
        "exam_date": exam_date.strip(),
        "duration": duration.strip(),
        "instructions": [line.strip() for line in instructions_text.splitlines() if line.strip()],
        "number_of_sections": int(number_of_sections),
        "total_marks": int(total_marks),
        "number_of_questions": sum(section["required_question_count"] for section in section_payloads),
        "sections": section_payloads,
        "unit_weightage": unit_weightage,
        "topic_weightage": topic_weightage,
        "difficulty_distribution": difficulty_distribution,
        "bloom_distribution": bloom_distribution,
    }
    st.session_state["blueprint_draft"] = payload
    try:
        result = api_request(
            "POST",
            "/api/blueprint/validate",
            {"blueprint": payload, "syllabus": syllabus},
        )
        details = result.get("details", {})
        st.subheader("Marks and question calculation")
        for section in details.get("section_calculations", []):
            st.write(
                f"{section['name']}: {section['required_question_count']} × "
                f"{section['marks_per_question']} = {section['required_marks']} marks; "
                f"{section['displayed_question_count']} displayed"
            )
        st.write(
            f"Calculated total: {details.get('calculated_total_marks', 0)} | "
            f"Target total: {details.get('target_total_marks', payload['total_marks'])} | "
            f"Required questions: {details.get('required_question_count', 0)} | "
            f"Displayed questions: {details.get('displayed_question_count', 0)}"
        )
        if result.get("is_valid"):
            st.session_state["blueprint"] = payload
            st.session_state.pop("generated_questions", None)
            st.session_state.pop("assembled_paper", None)
            st.success("Blueprint is valid and ready for generation.")
        else:
            st.session_state.pop("blueprint", None)
            for error in result.get("errors", []):
                st.error(error)
    except Exception as exc:  # pragma: no cover - UI feedback
        st.session_state.pop("blueprint", None)
        st.error(f"Validation failed: {exc}")

if "blueprint" in st.session_state:
    st.divider()
    st.subheader("Next step")
    st.info("Blueprint validated. Continue to Question Bank or proceed directly to Paper Review.")
    col_nav1, col_nav2 = st.columns(2)
    col_nav1.page_link("app_pages/question-bank.py", label="Explore Question Bank ➔", icon=":material/inventory_2:")
    col_nav2.page_link("app_pages/generated-paper-review.py", label="Proceed to Paper Review ➔", icon=":material/rate_review:")
    if st.button("Proceed to Paper Review ➔", type="primary", key="nav_to_paper_review"):
        st.switch_page("app_pages/generated-paper-review.py")
