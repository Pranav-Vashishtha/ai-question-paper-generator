from pathlib import Path
import sys

_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

import streamlit as st

st.title("📝 AI Question Paper Generator")
st.markdown("#### Automated, curriculum-aligned exam generation with deterministic rules and AI assistance.")

st.markdown("""
Welcome! This application converts academic syllabi into balanced, validated examination papers.
Follow the workflow below to create your paper:
""")

st.divider()

col1, col2, col3 = st.columns(3)

with col1:
    st.markdown("### 1. 📄 Syllabus Upload")
    st.write("Upload course syllabi in TXT, PDF, or DOCX format. The parser automatically structures units, topics, and learning objectives.")
    st.page_link("app_pages/syllabus-upload.py", label="Go to Syllabus Upload ➔", icon="📄")

with col2:
    st.markdown("### 2. 📐 Blueprint Designer")
    st.write("Configure total marks, sections, question types (MCQ, Short Answer, etc.), difficulty distributions, Bloom levels, and internal choices.")
    st.page_link("app_pages/blueprint-designer.py", label="Go to Blueprint Designer ➔", icon="📐")

with col3:
    st.markdown("### 3. 📚 Question Bank")
    st.write("Browse and filter existing questions from the repository. Questions matching your blueprint can be reused automatically.")
    st.page_link("app_pages/question-bank.py", label="Explore Question Bank ➔", icon="📚")

st.write("")
col4, col5, col6 = st.columns(3)

with col4:
    st.markdown("### 4. 📋 Generated Paper Review")
    st.write("Generate and assemble questions using deterministic rules, local retrieval, and LLM fallback. Validates duplicate screening and Bloom levels.")
    st.page_link("app_pages/generated-paper-review.py", label="Go to Paper Review ➔", icon="📋")

with col5:
    st.markdown("### 5. 📥 Export & Download")
    st.write("Download production-ready examination papers formatted in PDF, DOCX (Word), or JSON with clear MCQ option layouts.")
    st.page_link("app_pages/export.py", label="Go to Export ➔", icon="📥")

with col6:
    st.markdown("### ⚡ Quick Start")
    st.write("Begin the paper generation process with a sample syllabus or your own syllabus file.")
    if st.button("Start Workflow Now ➔", type="primary"):
        st.switch_page("app_pages/syllabus-upload.py")

st.divider()
st.caption("AI-Assisted Question Paper Generator • FastAPI + Streamlit")
