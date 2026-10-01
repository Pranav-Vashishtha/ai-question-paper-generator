import base64
import hashlib
import json
import os
from pathlib import Path
import sys
from typing import Any

_PROJECT_ROOT = str(Path(__file__).resolve().parents[1])
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

import streamlit as st

from frontend.api_client import API_BASE_URL, api_download

EXPORT_FORMAT_VERSION = 3


@st.fragment
def render_paper_download_buttons(paper: dict[str, Any], key_namespace: str) -> None:
    export_cache_payload = {"format_version": EXPORT_FORMAT_VERSION, "paper": paper}
    paper_signature = hashlib.sha256(json.dumps(export_cache_payload, sort_keys=True).encode("utf-8")).hexdigest()
    artifacts_ready = all(
        key in st.session_state
        for key in ("export_pdf_data", "export_docx_data", "export_json_data")
    )

    if st.session_state.get("export_artifacts_signature") != paper_signature or not artifacts_ready:
        export_payload = {"paper": paper, "file_name": "question-paper"}
        with st.spinner("Preparing paper downloads..."):
            for fmt, key, endpoint in [
                ("PDF",  "export_pdf_data",  "/api/paper/download/pdf"),
                ("DOCX", "export_docx_data", "/api/paper/download/docx"),
                ("JSON", "export_json_data", "/api/paper/download/json"),
            ]:
                try:
                    st.session_state[key] = api_download("POST", endpoint, export_payload)
                except Exception as exc:
                    if fmt == "JSON":
                        # JSON is optional — fall back to client-side serialisation
                        st.session_state[key] = json.dumps(paper, indent=2).encode("utf-8")
                    else:
                        st.warning(f"{fmt} export failed: {exc}")
        st.session_state["export_artifacts_signature"] = paper_signature

    artifacts_ready = all(
        key in st.session_state
        for key in ("export_pdf_data", "export_docx_data", "export_json_data")
    )
    if st.session_state.get("export_artifacts_signature") == paper_signature and artifacts_ready:
        pdf_column, docx_column, json_column = st.columns(3)
        pdf_column.download_button(
            "Download PDF",
            data=st.session_state["export_pdf_data"],
            file_name="question-paper.pdf",
            mime="application/pdf",
            key=f"{key_namespace}_paper_pdf_download_{paper_signature}",
        )
        docx_column.download_button(
            "Download DOCX",
            data=st.session_state["export_docx_data"],
            file_name="question-paper.docx",
            mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            key=f"{key_namespace}_paper_docx_download_{paper_signature}",
        )
        json_column.download_button(
            "Download JSON",
            data=st.session_state["export_json_data"],
            file_name="question-paper.json",
            mime="application/json",
            key=f"{key_namespace}_paper_json_download_{paper_signature}",
        )

        api_base = os.getenv("API_BASE_URL", API_BASE_URL).rstrip("/")
        direct_pdf_url = f"{api_base}/api/paper/download/pdf"
        direct_docx_url = f"{api_base}/api/paper/download/docx"
        direct_json_url = f"{api_base}/api/paper/download/json"

        st.caption("Alternative direct links (bypasses browser download popup blockers):")
        d_col1, d_col2, d_col3 = st.columns(3)
        d_col1.link_button("Direct PDF Link ↗", direct_pdf_url, help="Directly open or download PDF via backend")
        d_col2.link_button("Direct DOCX Link ↗", direct_docx_url, help="Directly download DOCX via backend")
        d_col3.link_button("Direct JSON Link ↗", direct_json_url, help="Directly view JSON via backend")

        with st.expander("📄 In-Browser PDF Preview", expanded=False):
            b64_pdf = base64.b64encode(st.session_state["export_pdf_data"]).decode("utf-8")
            pdf_embed = f'<iframe src="data:application/pdf;base64,{b64_pdf}" width="100%" height="700" type="application/pdf"></iframe>'
            st.markdown(pdf_embed, unsafe_allow_html=True)