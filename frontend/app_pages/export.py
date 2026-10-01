from pathlib import Path
import sys

_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

import streamlit as st

from frontend.paper_downloads import render_paper_download_buttons

st.title("Export")

paper = st.session_state.get("assembled_paper")
if paper:
    st.write(f"{paper.get('title', 'Question Paper')} - {paper.get('total_marks', 0)} marks")
    render_paper_download_buttons(paper, key_namespace="export_page")
    st.divider()
    st.page_link("app_pages/home.py", label="Return to Home ➔", icon=":material/home:")
else:
    st.info("Generate, validate, and assemble a paper before exporting it.")
    st.page_link("app_pages/generated-paper-review.py", label="Go to Generated Paper Review ➔", icon=":material/rate_review:")
