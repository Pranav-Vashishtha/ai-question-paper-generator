from pathlib import Path
import sys

_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

import streamlit as st

from frontend.api_client import api_request

st.title("Question Bank")

try:
    all_questions = api_request("GET", "/api/questions")
except Exception as exc:
    all_questions = []
    st.error(f"Unable to load question bank: {exc}")

units = sorted({str(question.get("unit", "")).strip() for question in all_questions if question.get("unit")})
search = st.text_input("Search questions", value="")
unit_filter = st.selectbox("Unit", ["All", *units])

displayed_questions = all_questions
is_filtered = bool(search.strip() or unit_filter != "All")

if st.button("Search") or is_filtered:
    try:
        displayed_questions = api_request(
            "POST",
            "/api/questions/search",
            {"keyword": search.strip(), "unit": unit_filter if unit_filter != "All" else ""},
        )
    except Exception as exc:
        st.error(f"Search failed: {exc}")
        displayed_questions = []

if displayed_questions:
    st.write(f"Showing {len(displayed_questions)} question(s):")
    st.dataframe(displayed_questions)
else:
    st.info("No questions found matching your criteria.")

st.divider()
st.subheader("Next step")
col_qb1, col_qb2 = st.columns(2)
col_qb1.page_link("app_pages/blueprint-designer.py", label="Configure Blueprint ➔", icon=":material/design_services:")
col_qb2.page_link("app_pages/generated-paper-review.py", label="Proceed to Generated Paper Review ➔", icon=":material/rate_review:")
