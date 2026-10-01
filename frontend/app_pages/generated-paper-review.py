from pathlib import Path
import sys

_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

import streamlit as st

from frontend.api_client import api_request
from frontend.paper_downloads import render_paper_download_buttons

st.title("Generated Paper Review")

blueprint = st.session_state.get("blueprint")
syllabus = st.session_state.get("syllabus")

if not blueprint:
    st.warning("Create and validate a blueprint before generating a paper.")
    st.page_link("app_pages/blueprint-designer.py", label="Go to Blueprint Designer ➔", icon=":material/design_services:")
    st.stop()
if not syllabus:
    st.warning("Parse a syllabus before generating a paper.")
    st.page_link("app_pages/syllabus-upload.py", label="Go to Syllabus Upload ➔", icon=":material/upload_file:")
    st.stop()

if st.button("Generate, validate, and assemble paper"):
    try:
        required_count = sum(
            int(section.get("required_question_count", section.get("question_count", 0)))
            for section in blueprint.get("sections", [])
        )
        payload = {
            "subject": blueprint.get("subject", syllabus.get("subject", "")),
            "syllabus": syllabus,
            "blueprint": blueprint,
            "question_count": required_count,
            "existing_questions": [],
        }
        generation_timeout = max(180, required_count * 100 + 30)
        result = api_request(
            "POST",
            "/api/questions/generate",
            payload,
            timeout=generation_timeout,
        )
        questions = result.get("questions", [])
        st.session_state["generated_questions"] = questions
        st.session_state.pop("assembled_paper", None)
        if not questions:
            raise RuntimeError("Generation returned no valid questions.")

        validation = api_request("POST", "/api/questions/validate", {"questions": questions})
        if not validation.get("is_valid"):
            details = "; ".join(
                issue.get("message", "Question validation failed.")
                for item in validation.get("questions", [])
                for issue in item.get("issues", [])
            )
            raise RuntimeError(details or "Question validation failed.")

        assembled = api_request(
            "POST",
            "/api/paper/assemble",
            {"blueprint": blueprint, "syllabus": syllabus, "questions": validation["questions"]},
        )
        st.session_state["assembled_paper"] = assembled
        st.success(
            f"Generated and assembled {assembled['displayed_question_count']} displayed question(s); "
            f"students answer {assembled['required_question_count']} for {assembled['total_marks']} marks."
        )
    except Exception as exc:
        st.error(f"Generation failed: {exc}")

paper = st.session_state.get("assembled_paper")
if paper:
    st.title(paper.get("title", "Question Paper"))
    paper_questions = [
        question
        for section in paper.get("sections", [])
        for question in section.get("questions", [])
    ]
    if any(
        isinstance(question.get("metadata"), dict)
        and question["metadata"].get("used_local_fallback") is True
        for question in paper_questions
    ):
        st.warning("One or more questions used local fallback generation. Check backend logs for provider errors.")
    for field, label in (
        ("institution", "Institution"),
        ("academic_session", "Academic Session"),
        ("subject", "Subject"),
        ("course_code", "Course Code"),
        ("semester", "Semester"),
        ("exam_date", "Exam Date"),
        ("duration", "Duration"),
    ):
        if paper.get(field):
            st.write(f"{label}: {paper[field]}")
    st.write(f"Maximum Marks: {paper['total_marks']}")
    if paper.get("instructions"):
        st.subheader("Instructions")
        for instruction in paper["instructions"]:
            st.markdown(f"- {instruction}")

    for section in paper.get("sections", []):
        st.subheader(section["title"])
        for question in section.get("questions", []):
            if question.get("is_alternative"):
                st.markdown("**OR**")
            st.markdown(f"**Q{question.get('question_number')}.** {question.get('question_text', '')}")
            if question.get("options"):
                for opt in question["options"]:
                    st.markdown(f"&nbsp;&nbsp;&nbsp;&nbsp;{opt}")
            st.caption(f"{question.get('marks', 0)} marks")
    st.markdown(f"**Total Marks: {paper['total_marks']}**")
    render_paper_download_buttons(paper, key_namespace="generated_paper_review")
    st.divider()
    st.subheader("Next step")
    st.page_link("app_pages/export.py", label="Proceed to Export & Final Downloads ➔", icon=":material/download:")
else:
    st.info("The assembled, validated paper will appear here after generation.")
