from io import BytesIO
from pathlib import Path
import sys

_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

import streamlit as st

from frontend.api_client import api_request

st.title("Syllabus Upload")

# Upload section at the top
st.markdown("Upload course syllabi in TXT, PDF, or DOCX format to parse and extract structured units, topics, and learning objectives.")

uploaded = st.file_uploader("Upload syllabus file", type=["txt", "pdf", "docx"])
text = ""
if uploaded is not None:
    file_bytes = uploaded.read()
    name = uploaded.name.lower()

    if name.endswith(".pdf"):
        try:
            from pypdf import PdfReader

            reader = PdfReader(BytesIO(file_bytes))
            text = "\n".join(page.extract_text() or "" for page in reader.pages)
        except Exception:
            text = file_bytes.decode("utf-8", errors="ignore")
    elif name.endswith(".docx"):
        try:
            from docx import Document

            doc = Document(BytesIO(file_bytes))
            text = "\n".join(paragraph.text for paragraph in doc.paragraphs)
        except Exception:
            text = file_bytes.decode("utf-8", errors="ignore")
    else:
        text = file_bytes.decode("utf-8", errors="ignore")

    st.success(f"Loaded: {uploaded.name}")
    preview = text[:2000].strip()
    if preview:
        with st.expander("📄 View raw syllabus text preview", expanded=False):
            st.text_area(
                "Syllabus preview",
                value=preview,
                height=180,
                disabled=True,
                label_visibility="collapsed",
            )

subject = st.text_input("Subject", st.session_state.get("subject", ""), placeholder="e.g. Operating Systems")
st.session_state["subject"] = subject

if st.button("Parse syllabus", type="primary"):
    if not text:
        st.warning("Please upload a syllabus file before parsing.")
    else:
        with st.spinner("Parsing syllabus..."):
            try:
                result = api_request("POST", "/api/syllabus/parse", {"subject": subject, "syllabus_text": text})
                st.session_state["syllabus"] = result
                st.success("Syllabus parsed successfully.")
            except Exception as exc:  # pragma: no cover - UI feedback
                st.error(f"Parsing failed: {exc}")

if "syllabus" in st.session_state:
    st.divider()
    syllabus = st.session_state["syllabus"]
    subject_title = syllabus.get("subject", "Unknown subject")
    units = syllabus.get("units", [])
    objectives = syllabus.get("learning_objectives", [])
    all_topics = syllabus.get("topics", [])

    st.subheader(f"📖 Parsed Syllabus: {subject_title}")

    # Summary metric cards
    col_m1, col_m2, col_m3 = st.columns(3)
    col_m1.metric("Units Detected", len(units))
    total_topics_count = sum(len(u.get("topics", [])) for u in units if isinstance(u, dict)) or len(all_topics)
    col_m2.metric("Topics Extracted", total_topics_count)
    col_m3.metric("Learning Objectives", len(objectives))

    # Learning objectives in a readable section
    if objectives:
        st.markdown("### 🎯 Learning Objectives")
        for objective in objectives:
            st.markdown(f"- {objective}")
        st.write("")

    # Units as expandable sections/cards with topics as bullet points
    st.markdown("### 📚 Syllabus Units & Topics")
    if units:
        for index, unit in enumerate(units, start=1):
            unit_name = unit.get("name", "Untitled unit")
            unit_topics = unit.get("topics", [])
            description = unit.get("description", "")
            if isinstance(description, list):
                description = " ".join(description).strip()
            else:
                description = str(description).strip()

            expander_title = f"Unit {index}: {unit_name} ({len(unit_topics)} topics)"
            with st.expander(expander_title, expanded=(index == 1)):
                if description:
                    st.markdown(f"*{description}*")
                if unit_topics:
                    st.markdown("**Topics:**")
                    for topic in unit_topics:
                        st.markdown(f"- {topic}")
                else:
                    st.caption("No specific topics detected for this unit.")
    else:
        st.info("No units were detected in the uploaded syllabus.")

    # Any unassigned general topics if present
    assigned_topics = {
        topic for unit in units if isinstance(unit, dict) for topic in unit.get("topics", [])
    }
    unassigned = [topic for topic in all_topics if topic not in assigned_topics]
    if unassigned:
        with st.expander(f"📌 Additional Topics ({len(unassigned)})", expanded=False):
            for topic in unassigned:
                st.markdown(f"- {topic}")

    # Next step navigation
    st.divider()
    st.subheader("Next step")
    if "blueprint" in st.session_state:
        st.success("A valid blueprint is ready.")
        col_next1, col_next2 = st.columns(2)
        col_next1.page_link(
            "app_pages/blueprint-designer.py",
            label="Review Blueprint ➔",
            icon=":material/design_services:",
        )
        col_next2.page_link(
            "app_pages/generated-paper-review.py",
            label="Generate, validate, and assemble paper ➔",
            icon=":material/rate_review:",
        )
    else:
        st.info("Syllabus parsed. Design and validate the examination pattern next.")
        st.page_link("app_pages/blueprint-designer.py", label="Open Blueprint Designer ➔", icon=":material/design_services:")
