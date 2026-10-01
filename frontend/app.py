from pathlib import Path
import sys

_PROJECT_ROOT = str(Path(__file__).resolve().parents[1])
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

import streamlit as st

st.set_page_config(page_title="Question Paper Generator", page_icon="📝", layout="wide")

home_page = st.Page("app_pages/home.py", title="Home", icon=":material/home:", default=True)
upload_page = st.Page("app_pages/syllabus-upload.py", title="Syllabus Upload", icon=":material/upload_file:")
blueprint_page = st.Page("app_pages/blueprint-designer.py", title="Blueprint Designer", icon=":material/design_services:")
bank_page = st.Page("app_pages/question-bank.py", title="Question Bank", icon=":material/inventory_2:")
review_page = st.Page("app_pages/generated-paper-review.py", title="Generated Paper Review", icon=":material/rate_review:")
export_page = st.Page("app_pages/export.py", title="Export", icon=":material/download:")

nav = st.navigation(
    [
        home_page,
        upload_page,
        blueprint_page,
        bank_page,
        review_page,
        export_page,
    ],
    position="sidebar",
)
nav.run()
