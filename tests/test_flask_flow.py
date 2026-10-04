"""Comprehensive Flask integration test suite for Question Paper Generator."""
import io
import json
import logging
import os
from unittest import mock

import pytest
import requests

from flask.testing import FlaskClient
from flask_app import create_app
from flask_app.config import TestingConfig


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setattr("backend.app.config.settings.LLM_PROVIDER", "local")
    app = create_app(TestingConfig)

    class AutoCsrfClient(FlaskClient):
        def open(self, *args, **kwargs):
            headers = kwargs.get("headers")
            if headers is None:
                headers = {}
                kwargs["headers"] = headers
            elif isinstance(headers, list):
                headers = dict(headers)
                kwargs["headers"] = headers

            suppress = headers.pop("X-Suppress-Csrf", None)
            if not suppress and "X-CSRF-Token" not in headers:
                with self.session_transaction() as sess:
                    if "csrf_token" not in sess:
                        import uuid
                        sess["csrf_token"] = uuid.uuid4().hex
                    token = sess["csrf_token"]
                headers["X-CSRF-Token"] = token
            return super().open(*args, **kwargs)

    app.test_client_class = AutoCsrfClient
    return app


@pytest.fixture
def client(app):
    return app.test_client()


# ── 1. Startup and Homepage ──────────────────────────────────────────────────

def test_startup_and_homepage(client):
    r_home = client.get("/")
    assert r_home.status_code == 200
    assert "QPaper" in r_home.text
    assert "Syllabus Upload" in r_home.text

    # Cookie security attributes
    cookie_header = r_home.headers.get("Set-Cookie", "")
    assert "HttpOnly" in cookie_header or "httponly" in cookie_header.lower()
    assert "SameSite=Lax" in cookie_header or "samesite=lax" in cookie_header.lower()

    r_health = client.get("/health")
    assert r_health.status_code == 200
    assert r_health.json.get("status") == "ok"


def test_favicon(client):
    r_fav = client.get("/favicon.ico")
    assert r_fav.status_code == 200
    assert r_fav.mimetype == "image/vnd.microsoft.icon"
    assert len(r_fav.data) > 0

    r_home = client.get("/")
    assert 'rel="icon"' in r_home.text
    assert "favicon.ico" in r_home.text


def test_about_page(client):
    """GET /about returns 200 without a session, contains 'Built by', the sidebar link exists on another page, and existing page still renders."""
    # /about returns 200 without requiring prior session
    r_about = client.get("/about")
    assert r_about.status_code == 200
    assert "About QPaper" in r_about.text
    assert "Upload syllabus" in r_about.text
    assert "Choose units and topics" in r_about.text
    assert "Configure blueprint" in r_about.text
    assert "Generate, review and export" in r_about.text
    assert "Flask" in r_about.text
    assert "PostgreSQL (Neon)" in r_about.text
    assert "Groq LLM" in r_about.text
    assert "Render" in r_about.text
    assert "AI-generated questions should be reviewed by a teacher before use." in r_about.text
    assert "Built by" in r_about.text
    assert "Pranav Prakash Vashishtha" in r_about.text
    # GitHub & LinkedIn links exist
    assert 'href="https://github.com/Pranav-Vashishtha"' in r_about.text
    assert "GitHub" in r_about.text
    assert 'href="https://www.linkedin.com/in/pranav-prakash-vashishtha-230ba8332/"' in r_about.text
    assert "LinkedIn" in r_about.text
    assert 'rel="noopener noreferrer"' in r_about.text
    assert 'target="_blank"' in r_about.text

    # No email or mailto: anywhere on the page
    assert "mailto:" not in r_about.text
    assert "Email me" not in r_about.text

    # If LinkedIn constant is empty, hide that link
    with mock.patch("flask_app.routes.main.LINKEDIN_URL", ""):
        r_empty = client.get("/about")
        assert "LinkedIn" not in r_empty.text

    # Sidebar link exists on another page (e.g., home)
    r_home = client.get("/")
    assert r_home.status_code == 200
    assert "/about" in r_home.text
    assert "About" in r_home.text

    # Existing page still renders
    assert "QPaper" in r_home.text
    assert "Syllabus Upload" in r_home.text


# ── 2. Server-side Step Order Enforcement ────────────────────────────────────

def test_step_enforcement_redirects(client):
    # Without syllabus, blueprint redirects to upload
    r_bp = client.get("/blueprint")
    assert r_bp.status_code == 302
    assert "/upload" in r_bp.headers.get("Location")

    # Without blueprint or syllabus, review redirects to upload
    r_rev = client.get("/review")
    assert r_rev.status_code == 302
    assert "/upload" in r_rev.headers.get("Location")

    # Without paper, export redirects to upload
    r_exp = client.get("/export")
    assert r_exp.status_code == 302
    assert "/upload" in r_exp.headers.get("Location")


# ── 3. File Upload Validation & Edge Cases ────────────────────────────────────

def test_upload_missing_file(client):
    r = client.post("/upload", data={"subject": "Math"}, follow_redirects=True)
    assert r.status_code == 200
    assert "No file" in r.text or "alert-error" in r.text


def test_upload_bad_extension(client):
    data = {"file": (io.BytesIO(b"some content"), "bad.json"), "subject": "Math"}
    r = client.post("/upload", data=data, follow_redirects=True)
    assert r.status_code == 200
    assert "Unsupported file type" in r.text or "alert-error" in r.text


def test_upload_empty_file(client):
    data = {"file": (io.BytesIO(b""), "empty.txt"), "subject": "Math"}
    r = client.post("/upload", data=data, follow_redirects=True)
    assert r.status_code == 200
    assert "empty or unreadable" in r.text or "alert-error" in r.text


def test_upload_oversized_file(client):
    # TestingConfig MAX_CONTENT_LENGTH is 10MB; 11MB payload must trigger 413
    big_bytes = b"x" * (11 * 1024 * 1024)
    data = {"file": (io.BytesIO(big_bytes), "oversized.txt"), "subject": "Math"}
    r = client.post("/upload", data=data, follow_redirects=True)
    assert r.status_code == 413
    assert "File too large" in r.text or "413" in r.text


# ── 4. Full Flow on Sample Syllabus (Operating Systems) ───────────────────────

def test_full_flow_sample_syllabus(client):
    # Step 1: Upload syllabus
    with open("data/sample/syllabus.txt", "rb") as f:
        r_up = client.post(
            "/upload",
            data={"file": (f, "syllabus.txt"), "subject": "Operating Systems"},
            follow_redirects=True,
        )
    assert r_up.status_code == 200
    assert "Parsed Syllabus" in r_up.text
    assert "Units Detected" in r_up.text

    # Step 2: Preview
    r_prev = client.get("/upload/preview")
    assert r_prev.status_code == 200
    assert "Operating Systems" in r_prev.text
    assert "Unit 1: Introduction to Operating Systems" in r_prev.text

    # Step 3: Configure and validate blueprint
    blueprint_payload = {
        "institution": "Sample University",
        "exam_name": "Mid-Semester Examination",
        "academic_session": "2025-26",
        "subject": "Operating Systems",
        "course_code": "CS201",
        "semester": "4th Semester",
        "exam_date": "2025-10-15",
        "duration": "2 Hours",
        "total_marks": 30,
        "instructions": ["Answer all questions in Section A", "Answer all questions in Section B"],
        "number_of_sections": 2,
        "number_of_questions": 7,
        "sections": [
            {
                "name": "Section A",
                "question_type": "MCQ",
                "required_question_count": 5,
                "marks_per_question": 2,
                "difficulty": "EASY",
                "bloom_level": "REMEMBER",
                "internal_choice": False,
                "choice_pair_count": 0,
            },
            {
                "name": "Section B",
                "question_type": "SHORT_ANSWER",
                "required_question_count": 2,
                "marks_per_question": 10,
                "difficulty": "MEDIUM",
                "bloom_level": "UNDERSTAND",
                "internal_choice": False,
                "choice_pair_count": 0,
            },
        ],
    }

    r_val = client.post("/blueprint/validate", json={"blueprint": blueprint_payload})
    assert r_val.status_code == 200
    assert r_val.json.get("is_valid") is True

    # Step 4: Generate questions and assemble paper
    r_gen = client.post("/generate", json={})
    assert r_gen.status_code == 200
    assert r_gen.json.get("status") == "ok"

    # Step 5: Review assembled paper
    r_rev = client.get("/review")
    assert r_rev.status_code == 200
    assert "Mid-Semester Examination" in r_rev.text
    assert "Total Marks: 30" in r_rev.text
    assert "Section A" in r_rev.text
    assert "Section B" in r_rev.text

    # Step 6: Export / Download all formats
    r_pdf = client.get("/export/pdf")
    assert r_pdf.status_code == 200
    assert r_pdf.headers.get("Content-Type") == "application/pdf"
    assert len(r_pdf.data) > 1000

    r_docx = client.get("/export/docx")
    assert r_docx.status_code == 200
    assert "wordprocessingml" in r_docx.headers.get("Content-Type")
    assert len(r_docx.data) > 1000

    r_json = client.get("/export/json")
    assert r_json.status_code == 200
    exported_data = json.loads(r_json.data)
    assert exported_data.get("total_marks") == 30
    assert len(exported_data.get("sections", [])) == 2


# ── 5. Full Flow on Second Syllabus (Data Structures, 4 Units, 12 Topics) ──────

def test_full_flow_second_syllabus(client):
    # Upload syllabus_ds.txt with 4 units and 12 topics
    with open("data/sample/syllabus_ds.txt", "rb") as f:
        r_up = client.post(
            "/upload",
            data={"file": (f, "syllabus_ds.txt"), "subject": "Data Structures and Algorithms"},
            follow_redirects=True,
        )
    assert r_up.status_code == 200
    assert "Parsed Syllabus" in r_up.text

    # Verify 4 units are displayed in preview
    r_prev = client.get("/upload/preview")
    assert r_prev.status_code == 200
    assert "Linear Data Structures" in r_prev.text
    assert "Trees and Hierarchical Structures" in r_prev.text
    assert "Graphs and Advanced Structures" in r_prev.text
    assert "Sorting, Searching, and Hashing" in r_prev.text

    # Blueprint for DS with 40 total marks
    ds_blueprint = {
        "institution": "Polytechnic Institute",
        "exam_name": "Final Semester Examination",
        "academic_session": "2025-26",
        "subject": "Data Structures and Algorithms",
        "course_code": "CS401",
        "semester": "6th Semester",
        "exam_date": "2025-12-05",
        "duration": "3 Hours",
        "total_marks": 40,
        "instructions": ["Answer all questions."],
        "number_of_sections": 2,
        "number_of_questions": 6,
        "sections": [
            {
                "name": "Part A - Objective",
                "question_type": "MCQ",
                "required_question_count": 4,
                "marks_per_question": 5,
                "difficulty": "EASY",
                "bloom_level": "REMEMBER",
                "internal_choice": False,
                "choice_pair_count": 0,
            },
            {
                "name": "Part B - Algorithms",
                "question_type": "SHORT_ANSWER",
                "required_question_count": 2,
                "marks_per_question": 10,
                "difficulty": "MEDIUM",
                "bloom_level": "APPLY",
                "internal_choice": False,
                "choice_pair_count": 0,
            },
        ],
    }

    r_val = client.post("/blueprint/validate", json={"blueprint": ds_blueprint})
    assert r_val.status_code == 200
    assert r_val.json.get("is_valid") is True

    # Generate, review, export
    r_gen = client.post("/generate", json={})
    assert r_gen.status_code == 200

    r_rev = client.get("/review")
    assert r_rev.status_code == 200
    assert "Final Semester Examination" in r_rev.text
    assert "Total Marks: 40" in r_rev.text

    r_pdf = client.get("/export/pdf")
    assert r_pdf.status_code == 200
    assert len(r_pdf.data) > 1000

    r_docx = client.get("/export/docx")
    assert r_docx.status_code == 200
    assert len(r_docx.data) > 1000


# ── 6. LLM Failure & Fallback Handling (Timeout, 401, Malformed) ─────────────

def _setup_blueprint_session(client, monkeypatch=None):
    if monkeypatch:
        monkeypatch.setenv("LLM_PROVIDER", "groq")
        monkeypatch.setenv("LLM_API_KEY", "test-key")
        monkeypatch.setenv("LLM_MODEL", "test-model")
        monkeypatch.setenv("LLM_BASE_URL", "https://api.groq.com/openai/v1")
        for target in ("backend.app.config.settings", "backend.ai.llm_client.settings"):
            monkeypatch.setattr(f"{target}.LLM_PROVIDER", "groq")
            monkeypatch.setattr(f"{target}.LLM_API_KEY", "test-key")
            monkeypatch.setattr(f"{target}.LLM_MODEL", "test-model")
            monkeypatch.setattr(f"{target}.LLM_BASE_URL", "https://api.groq.com/openai/v1")
    with open("data/sample/syllabus.txt", "rb") as f:
        client.post("/upload", data={"file": (f, "syllabus.txt"), "subject": "Operating Systems"}, follow_redirects=True)
    bp = {
        "institution": "Univ", "exam_name": "Exam", "academic_session": "2025",
        "subject": "Operating Systems", "course_code": "CS1", "semester": "1",
        "exam_date": "2025-01-01", "duration": "1h", "total_marks": 10,
        "instructions": ["Ans all"], "number_of_sections": 1, "number_of_questions": 2,
        "sections": [
            {
                "name": "Section A", "question_type": "SHORT_ANSWER",
                "required_question_count": 2, "marks_per_question": 5,
                "difficulty": "EASY", "bloom_level": "REMEMBER",
                "internal_choice": False, "choice_pair_count": 0,
            }
        ],
    }
    client.post("/blueprint/validate", json={"blueprint": bp})


def test_llm_failure_timeout_fallback(client, caplog, monkeypatch):
    _setup_blueprint_session(client, monkeypatch)

    with caplog.at_level(logging.WARNING):
        with mock.patch("time.sleep"):
            with mock.patch("backend.ai.llm_client.requests.post", side_effect=requests.Timeout("Connection timed out to Groq")):
                r_gen = client.post("/generate", json={})

    assert r_gen.status_code == 200
    data = r_gen.json
    assert data.get("fallback_used") is True
    assert "local fallback" in data.get("_warning", "").lower()

    # Verify server logged the failure and fallback
    log_text = caplog.text
    assert "Connection timed out" in log_text or "falling back to local generation" in log_text
    assert "local fallback used" in log_text

    # Review page must explicitly show fallback warning to user
    r_rev = client.get("/review")
    assert r_rev.status_code == 200
    assert "local fallback generation" in r_rev.text


def test_llm_failure_401_unauthorized(client, caplog, monkeypatch):
    _setup_blueprint_session(client, monkeypatch)

    response_401 = mock.MagicMock()
    response_401.status_code = 401
    response_401.raise_for_status.side_effect = requests.HTTPError("401 Client Error: Unauthorized for url")

    with caplog.at_level(logging.WARNING):
        with mock.patch("time.sleep"):
            with mock.patch("backend.ai.llm_client.requests.post", return_value=response_401):
                r_gen = client.post("/generate", json={})

    assert r_gen.status_code == 200
    data = r_gen.json
    assert data.get("fallback_used") is True

    # Review page shows clean message without exposing API key or trace
    r_rev = client.get("/review")
    assert r_rev.status_code == 200
    assert "local fallback" in r_rev.text


def test_llm_failure_malformed_response(client, caplog, monkeypatch):
    _setup_blueprint_session(client, monkeypatch)

    response_malformed = mock.MagicMock()
    response_malformed.status_code = 200
    response_malformed.raise_for_status.return_value = None
    response_malformed.json.return_value = {"error": "unexpected payload format"}

    with caplog.at_level(logging.WARNING):
        with mock.patch("time.sleep"):
            with mock.patch("backend.ai.llm_client.requests.post", return_value=response_malformed):
                r_gen = client.post("/generate", json={})

    assert r_gen.status_code == 200
    data = r_gen.json
    assert data.get("fallback_used") is True


def test_caplog_server_side_error_logging_on_llm_failure(client, caplog, monkeypatch):
    """Explicitly verify caplog records capture both backend and Flask route error logs on LLM failure."""
    _setup_blueprint_session(client, monkeypatch)

    with caplog.at_level(logging.WARNING):
        with mock.patch("time.sleep"):
            with mock.patch(
                "backend.ai.llm_client.requests.post",
                side_effect=requests.ConnectionError("Simulated network outage to Groq"),
            ):
                r_gen = client.post("/generate", json={})

    assert r_gen.status_code == 200
    assert r_gen.json.get("fallback_used") is True

    # Assert exact logger names and log content
    logger_names = [r.name for r in caplog.records]
    assert any("llm_client" in name for name in logger_names)
    assert any("generation" in name for name in logger_names)

    messages = [r.message for r in caplog.records]
    assert any("Simulated network outage" in msg or "falling back to local generation" in msg for msg in messages)
    assert any("local fallback used" in msg for msg in messages)


# ── 7. Session Isolation ─────────────────────────────────────────────────────

def test_session_isolation(app):
    client1 = app.test_client()
    client2 = app.test_client()

    # Client 1 uploads OS syllabus
    with open("data/sample/syllabus.txt", "rb") as f:
        client1.post("/upload", data={"file": (f, "syllabus.txt"), "subject": "Operating Systems"}, follow_redirects=True)

    # Client 2 uploads DS syllabus
    with open("data/sample/syllabus_ds.txt", "rb") as f:
        client2.post("/upload", data={"file": (f, "syllabus_ds.txt"), "subject": "Data Structures and Algorithms"}, follow_redirects=True)

    # Client 1 sees only Operating Systems
    r_prev1 = client1.get("/upload/preview")
    assert "Operating Systems" in r_prev1.text
    assert "Trees and Hierarchical Structures" not in r_prev1.text

    # Client 2 sees only Data Structures
    r_prev2 = client2.get("/upload/preview")
    assert "Data Structures and Algorithms" in r_prev2.text
    assert "Process Management" not in r_prev2.text


# ── 8. Marks Stripping in Post-Processing ────────────────────────────────────

def test_strip_marks_from_text_unit():
    from backend.ai.hybrid_engine import strip_marks_from_text

    cases = [
        ("Explain process scheduling in an operating system. (5 marks)", "Explain process scheduling in an operating system."),
        ("What is normalization? [10 Marks]", "What is normalization?"),
        ("Describe two page replacement algorithms (Marks: 5)", "Describe two page replacement algorithms"),
        ("Which of the following is correct? (1 mark)", "Which of the following is correct?"),
        ("Explain virtual memory - 5 marks", "Explain virtual memory"),
        ("Calculate effective access time. (2 pts)", "Calculate effective access time."),
        ("Benchmark marks in standard testing are important.", "Benchmark marks in standard testing are important."),
    ]
    for raw, expected in cases:
        assert strip_marks_from_text(raw) == expected


def test_generation_strips_marks_from_llm_output(client, monkeypatch):
    """Verify that if LLM returns '(5 marks)' inside text, it is stripped before saving and assembling."""
    _setup_blueprint_session(client, monkeypatch)

    dirty_llm_response = (
        "Explain the fundamental mechanism of process scheduling in an operating system. (5 marks)"
    )
    with mock.patch("backend.ai.llm_client.requests.post") as mock_post:
        mock_resp = mock.MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "choices": [{"message": {"content": dirty_llm_response}}]
        }
        mock_post.return_value = mock_resp

        r_gen = client.post("/generate", json={})
        assert r_gen.status_code == 200

    r_rev = client.get("/review")
    assert r_rev.status_code == 200
    # The rendered question must NOT contain '(5 marks)' inside the question text
    assert "(5 marks)" not in r_rev.text


# ── 9. Syllabus Parser Non-Content & Ignore Mode Tests ───────────────────────

def test_parser_ignores_non_content_sections_in_middle():
    from backend.app.ai.services.syllabus_parser import parse_syllabus_text

    text = """
    Computer Science 101

    Unit 1: Operating Systems
    - Process Management
    - Scheduling Algorithms

    Distribution of marks:
    - Unit 1: 30 marks
    - Unit 2: 40 marks

    Suggested practical list:
    - 1. Shell scripting basics
    - 2. Implement FCFS scheduling in C

    Course Outcomes:
    - CO1: Understand OS concepts

    References:
    - Operating System Concepts by Silberschatz

    Unit 2: Database Management Systems
    - Relational Algebra
    - Normalization
    """

    result = parse_syllabus_text(text)
    assert len(result.units) == 2
    assert result.units[0].name == "Operating Systems"
    assert result.units[0].topics == ["Process Management", "Scheduling Algorithms"]

    assert result.units[1].name == "Database Management Systems"
    assert result.units[1].topics == ["Relational Algebra", "Normalization"]

    all_topics = result.topics
    assert "Distribution of marks" not in all_topics
    assert "Suggested practical list" not in all_topics
    assert "Shell scripting basics" not in all_topics
    assert "Implement FCFS scheduling in C" not in all_topics
    assert "Course Outcomes" not in all_topics
    assert "Operating System Concepts by Silberschatz" not in all_topics


# ── 10. Question Bank Retrieval Relevance Threshold Tests ────────────────────

def test_retriever_rejects_unrelated_memory_management_for_dbms_normalization():
    from backend.app.ai.services.retriever import find_relevant_questions
    from backend.app.schemas import QuestionModel

    dbms_normalization_question = QuestionModel(
        id="bank-dbms-1",
        question_text="Explain First, Second, and Third Normal Forms (1NF, 2NF, 3NF) with an example.",
        question_type="SHORT_ANSWER",
        marks=5,
        unit="Unit 2: Database Management Systems",
        topic="Normalization",
        difficulty="MEDIUM",
        bloom_level="UNDERSTAND",
    )

    bank = [dbms_normalization_question]

    # Slot for OS Memory Management must NOT match DBMS Normalization question
    # even though 'Management' and 'System' appear in unit strings
    matches = find_relevant_questions(bank, keyword="Memory Management", unit="Unit 1: Operating Systems")
    assert len(matches) == 0, f"Expected 0 matches, but got: {matches}"


def test_retriever_accepts_genuine_topic_match():
    from backend.app.ai.services.retriever import find_relevant_questions
    from backend.app.schemas import QuestionModel

    os_scheduling_question = QuestionModel(
        id="bank-os-1",
        question_text="Explain First-Come First-Served (FCFS) and Round-Robin CPU scheduling algorithms.",
        question_type="SHORT_ANSWER",
        marks=5,
        unit="Unit 1: Operating Systems",
        topic="Scheduling Algorithms",
        difficulty="MEDIUM",
        bloom_level="UNDERSTAND",
    )

    bank = [os_scheduling_question]

    # Genuine exact/near match must succeed
    matches = find_relevant_questions(bank, keyword="Scheduling Algorithms", unit="Unit 1: Operating Systems")
    assert len(matches) == 1
    assert matches[0].id == "bank-os-1"
    assert matches[0].topic == "Scheduling Algorithms"

    # Token overlap match on non-generic words must also succeed
    matches_overlap = find_relevant_questions(bank, keyword="CPU Scheduling", unit="Unit 1: Operating Systems")
    assert len(matches_overlap) == 1
    assert matches_overlap[0].id == "bank-os-1"


# ── 11. Phase F1: Question Bank, Subject Filtering, CSV & Ownership Tests ─────

def test_question_search_empty_filters_lists_all_questions(client):
    """Bug fix verification: empty filters in /questions/search return all questions."""
    r = client.post("/questions/search", json={})
    assert r.status_code == 200
    data = r.get_json()
    assert "questions" in data
    assert data["count"] >= 2
    assert any("scheduler" in q["question_text"].lower() for q in data["questions"])
    assert any("normalization" in q["question_text"].lower() for q in data["questions"])


def test_question_retrieval_subject_filter_and_empty_subject_behavior():
    """Verify subject filtering and that empty-subject questions match only when no subject filter is given."""
    from backend.app.ai.services.retriever import find_relevant_questions
    from backend.app.schemas import QuestionModel

    q_os = QuestionModel(
        id="q-os",
        question_text="Explain virtual memory in operating systems.",
        question_type="SHORT_ANSWER",
        marks=5,
        unit="Unit 1",
        subject="Operating Systems",
        topic="Virtual Memory",
    )
    q_db = QuestionModel(
        id="q-db",
        question_text="Explain buffer pool memory in database systems.",
        question_type="SHORT_ANSWER",
        marks=5,
        unit="Unit 2",
        subject="Database Management Systems",
        topic="Virtual Memory",
    )
    q_empty = QuestionModel(
        id="q-empty",
        question_text="Explain virtual memory concepts generically.",
        question_type="SHORT_ANSWER",
        marks=5,
        unit="Unit X",
        subject="",  # empty subject
        topic="Virtual Memory",
    )

    bank = [q_os, q_db, q_empty]

    # When subject filter is provided, empty-subject questions do NOT match
    matches_os = find_relevant_questions(bank, keyword="Virtual Memory", subject="Operating Systems")
    assert len(matches_os) == 1
    assert matches_os[0].id == "q-os"

    # When no subject filter is provided, all questions matching the topic are returned
    matches_all = find_relevant_questions(bank, keyword="Virtual Memory", subject="")
    assert len(matches_all) == 3
    assert {m.id for m in matches_all} == {"q-os", "q-db", "q-empty"}


def test_add_question_manual_valid_and_invalid(client):
    """Test manual question addition with validation and owner ID scoping."""
    # 1. Valid Short Answer
    r_valid = client.post("/questions/add", json={
        "question_text": "Explain deadlock detection in distributed operating systems.",
        "question_type": "SHORT_ANSWER",
        "marks": 6,
        "subject": "Operating Systems",
        "topic": "Deadlocks",
        "unit": "Unit 3",
        "difficulty": "HARD",
        "bloom_level": "ANALYZE",
    })
    assert r_valid.status_code == 200
    q_data = r_valid.get_json()["question"]
    assert q_data["source"] == "user"
    assert q_data["marks"] == 6
    assert q_data["subject"] == "Operating Systems"

    # 2. Valid MCQ
    r_mcq = client.post("/questions/add", json={
        "question_text": "Which algorithm is non-preemptive?",
        "question_type": "MCQ",
        "marks": 1,
        "subject": "Operating Systems",
        "topic": "Scheduling",
        "options": ["Round Robin", "FCFS", "SRTF", "Preemptive Priority"],
        "correct_answer": "B",
    })
    assert r_mcq.status_code == 200
    mcq_data = r_mcq.get_json()["question"]
    assert len(mcq_data["options"]) == 4
    assert mcq_data["options"][1] == "B) FCFS"
    assert mcq_data["correct_answer"] == "B) FCFS"

    # 3. Invalid: missing text
    r_bad_text = client.post("/questions/add", json={"question_text": "   ", "marks": 5})
    assert r_bad_text.status_code == 400

    # 4. Invalid: non-positive marks
    r_bad_marks = client.post("/questions/add", json={"question_text": "Valid text?", "marks": 0})
    assert r_bad_marks.status_code == 400

    # 5. Invalid MCQ: fewer than 4 options
    r_bad_mcq = client.post("/questions/add", json={
        "question_text": "Incomplete MCQ?",
        "question_type": "MCQ",
        "marks": 1,
        "options": ["A", "B"],
    })
    assert r_bad_mcq.status_code == 400


def test_import_csv_valid_and_invalid(client):
    """Test CSV import: header validation, row rejection with reasons, and row limits."""
    # 1. Non-csv rejection
    r_bad_ext = client.post(
        "/questions/import",
        data={"file": (io.BytesIO(b"dummy text"), "questions.txt")},
        headers={"X-Requested-With": "XMLHttpRequest"},
    )
    assert r_bad_ext.status_code == 400
    assert "Only .csv files are supported" in r_bad_ext.get_json()["error"]

    # 2. Valid CSV with mixed Short Answer and MCQ
    valid_csv_content = (
        "question_text,marks,question_type,subject,topic,options,correct_answer\n"
        "Explain Peterson algorithm for mutual exclusion.,5,SHORT_ANSWER,Operating Systems,Synchronization,,\n"
        "Which layer handles end-to-end packet delivery?,1,MCQ,Computer Networks,Transport Layer,Physical|Data Link|Network|Transport,D\n"
    )
    r_valid = client.post(
        "/questions/import",
        data={"file": (io.BytesIO(valid_csv_content.encode("utf-8")), "import_test.csv")},
        headers={"X-Requested-With": "XMLHttpRequest"},
    )
    assert r_valid.status_code == 200
    res = r_valid.get_json()
    assert res["status"] == "ok"
    assert res["imported"] == 2
    assert res["rejected"] == 0

    # 3. CSV with bad rows: one missing text, one bad marks, one malformed MCQ
    dirty_csv_content = (
        "question_text,marks,question_type,subject,topic,options,correct_answer\n"
        ",5,SHORT_ANSWER,OS,Empty text,,\n"
        "What is semaphores?,not_an_int,SHORT_ANSWER,OS,Sync,,\n"
        "Malformed MCQ question?,1,MCQ,OS,Sync,OnlyTwo|Options,A\n"
        "Good question in dirty batch,4,SHORT_ANSWER,OS,Sync,,\n"
    )
    r_dirty = client.post(
        "/questions/import",
        data={"file": (io.BytesIO(dirty_csv_content.encode("utf-8")), "dirty_test.csv")},
        headers={"X-Requested-With": "XMLHttpRequest"},
    )
    assert r_dirty.status_code == 200
    res_dirty = r_dirty.get_json()
    assert res_dirty["imported"] == 1
    assert res_dirty["rejected"] == 3
    assert len(res_dirty["errors"]) == 3
    # Check that error row numbers and reasons are reported
    assert any(err["row"] == 2 for err in res_dirty["errors"])
    assert any(err["row"] == 3 for err in res_dirty["errors"])
    assert any(err["row"] == 4 for err in res_dirty["errors"])


def test_owner_isolation_question_bank(app):
    """Test that User A's created questions are isolated from User B, while shared seeds remain visible to both."""
    client_a = app.test_client()
    client_b = app.test_client()

    # User A adds a question
    r_a = client_a.post("/questions/add", json={
        "question_text": "Confidential kernel architecture design by User A.",
        "question_type": "SHORT_ANSWER",
        "marks": 10,
        "subject": "Operating Systems",
        "topic": "Microkernels",
    })
    assert r_a.status_code == 200

    # User A searches: sees their question
    res_a = client_a.post("/questions/search", json={"keyword": "Confidential kernel"}).get_json()
    assert res_a["count"] == 1
    assert "Confidential kernel" in res_a["questions"][0]["question_text"]

    # User B searches: does NOT see User A's question
    res_b = client_a_search_by_b = client_b.post("/questions/search", json={"keyword": "Confidential kernel"}).get_json()
    assert res_b["count"] == 0

    # But User B still sees shared seed questions
    res_b_seeds = client_b.post("/questions/search", json={"keyword": "scheduler"}).get_json()
    assert res_b_seeds["count"] >= 1


# ── 12. Phase F2: Review Page Question Actions, CSRF & Owner Scoping Tests ───

def _setup_session_paper(client, app, custom_sections=None):
    """Helper to populate session with a valid syllabus, blueprint, and assembled paper."""
    from backend.app.schemas import QuestionModel, PaperResponse, PaperSection
    from flask_app.utils import get_store

    with client.session_transaction() as sess:
        sid = sess["sid"]
        csrf_token = sess["csrf_token"]
        owner_id = sess["owner_id"]

    store = app.session_store
    syllabus = {
        "subject": "Operating Systems",
        "units": [
            {"name": "Unit 1", "topics": ["Process Management", "CPU Scheduling"]},
            {"name": "Unit 2", "topics": ["Memory Management", "Virtual Memory"]},
        ],
        "topics": ["Process Management", "CPU Scheduling", "Memory Management", "Virtual Memory"],
    }
    blueprint = {
        "subject": "Operating Systems",
        "total_marks": 15,
        "number_of_sections": 2,
        "number_of_questions": 2,
        "sections": [
            {
                "name": "Section A",
                "question_type": "SHORT_ANSWER",
                "required_question_count": 1,
                "marks_per_question": 5,
                "difficulty": "MEDIUM",
                "bloom_level": "UNDERSTAND",
                "internal_choice": False,
                "choice_pair_count": 0,
            },
            {
                "name": "Section B",
                "question_type": "MCQ",
                "required_question_count": 1,
                "marks_per_question": 10,
                "difficulty": "EASY",
                "bloom_level": "REMEMBER",
                "internal_choice": False,
                "choice_pair_count": 0,
            }
        ],
        "bloom_distribution": {"UNDERSTAND": 50, "REMEMBER": 50},
    }

    q1 = {
        "id": "q-1",
        "question_text": "Explain process scheduling states in operating systems.",
        "question_type": "SHORT_ANSWER",
        "marks": 5,
        "unit": "Unit 1",
        "topic": "Process Management",
        "subject": "Operating Systems",
        "difficulty": "MEDIUM",
        "bloom_level": "UNDERSTAND",
        "source": "generated",
        "question_number": 1,
        "is_alternative": False,
        "section_name": "Section A",
        "options": None,
        "correct_answer": None,
        "metadata": {"used_local_fallback": False},
    }
    q2 = {
        "id": "q-2",
        "question_text": "Which memory management technique divides memory into fixed-size frames?",
        "question_type": "MCQ",
        "marks": 10,
        "unit": "Unit 2",
        "topic": "Memory Management",
        "subject": "Operating Systems",
        "difficulty": "EASY",
        "bloom_level": "REMEMBER",
        "source": "generated",
        "question_number": 2,
        "is_alternative": False,
        "section_name": "Section B",
        "options": ["A) Segmentation", "B) Paging", "C) Swapping", "D) Compaction"],
        "correct_answer": "B) Paging",
        "metadata": {"used_local_fallback": False},
    }

    sections = [
        {"title": "Section A", "questions": [q1]},
        {"title": "Section B", "questions": [q2]},
    ]
    paper = {
        "paper_id": "paper-f2-test",
        "title": "Operating Systems Examination",
        "subject": "Operating Systems",
        "total_marks": 15,
        "target_total_marks": 15,
        "question_count": 2,
        "required_question_count": 2,
        "displayed_question_count": 2,
        "sections": sections,
        "validation": {"status": "valid", "bloom_distribution": {"is_valid": True}},
    }

    store.put_many(sid, {
        "syllabus": syllabus,
        "blueprint": blueprint,
        "assembled_paper": paper,
        "generated_questions": [q1, q2],
    })
    return csrf_token, paper


def test_generation_bank_retrieval_scoped_to_seeds_plus_current_owner(app):
    """Verify that during paper generation, Owner B cannot retrieve Owner A's private question."""
    client_a = app.test_client()
    client_b = app.test_client()

    # Initialise session/owner for both
    client_a.get("/questions")
    client_b.get("/questions")

    # Owner A adds a very specific private question
    r_add = client_a.post("/questions/add", json={
        "question_text": "Explain Owner A proprietary scheduling algorithm for supercomputers.",
        "question_type": "SHORT_ANSWER",
        "marks": 5,
        "subject": "Operating Systems",
        "topic": "CPU Scheduling",
        "unit": "Unit 1",
    })
    assert r_add.status_code == 200

    # Verify Owner A's question is in DB with Owner A's owner_id
    with client_a.session_transaction() as sess_a:
        owner_a_id = sess_a["owner_id"]
    with client_b.session_transaction() as sess_b:
        owner_b_id = sess_b["owner_id"]
    assert owner_a_id != owner_b_id

    # Verify the hybrid engine bank loading logic directly with both owners
    from backend.ai.hybrid_engine import _load_available_question_bank
    bank_for_b = _load_available_question_bank(default_subject="Operating Systems", owner_id=owner_b_id)
    assert not any("Owner A proprietary" in q.question_text for q in bank_for_b)

    bank_for_a = _load_available_question_bank(default_subject="Operating Systems", owner_id=owner_a_id)
    assert any("Owner A proprietary" in q.question_text for q in bank_for_a)


def test_save_to_bank_from_review_and_duplicate_rejection(client, app):
    """Test 'Save to bank' action from review page, including owner scoping and duplicate rejection."""
    client.get("/")
    csrf_token, _ = _setup_session_paper(client, app)

    # 1. Successful save to bank
    r_save = client.post(
        "/review/save-to-bank",
        json={"section_idx": 0, "question_idx": 0},
        headers={"X-CSRF-Token": csrf_token},
    )
    assert r_save.status_code == 200
    assert r_save.get_json()["status"] == "ok"

    # 2. Saving the exact same question again must reject as duplicate
    r_dup = client.post(
        "/review/save-to-bank",
        json={"section_idx": 0, "question_idx": 0},
        headers={"X-CSRF-Token": csrf_token},
    )
    assert r_dup.status_code == 400
    assert "already exists in your question bank" in r_dup.get_json()["error"]


def test_replace_question_locks_attributes_and_sets_user_source(client, app):
    """Test replacing question locks marks/type/unit/topic, sets source='user', and updates UI."""
    client.get("/")
    csrf_token, _ = _setup_session_paper(client, app)

    # Attempt to replace Section A Question 0 (5 marks, SHORT_ANSWER, Unit 1, Topic: Process Management)
    # Even if client maliciously supplies different marks or type, server locks to slot definition!
    new_text = "Explain the five-state process model and describe each state transition."
    r_rep = client.post(
        "/review/replace-question",
        json={
            "section_idx": 0,
            "question_idx": 0,
            "question_text": new_text + " (10 marks)",  # dirty marks suffix should be stripped
            "marks": 999,  # must be ignored / locked
            "question_type": "MCQ",  # must be ignored / locked
            "difficulty": "HARD",
            "bloom_level": "ANALYZE",
        },
        headers={"X-CSRF-Token": csrf_token},
    )
    assert r_rep.status_code == 200
    res = r_rep.get_json()
    assert res["status"] == "ok"
    updated_q = res["question"]
    assert updated_q["question_text"] == new_text  # '(10 marks)' stripped
    assert updated_q["marks"] == 5  # LOCKED to original slot marks
    assert updated_q["question_type"] == "SHORT_ANSWER"  # LOCKED to original slot type
    assert updated_q["unit"] == "Unit 1"  # LOCKED
    assert updated_q["topic"] == "Process Management"  # LOCKED
    assert updated_q["source"] == "user"

    # Check Review UI HTML reflects changes and displays 'source: user' badge
    r_ui = client.get("/review")
    assert r_ui.status_code == 200
    assert new_text in r_ui.text
    assert "source: user" in r_ui.text
    assert "Explain process scheduling states" not in r_ui.text


def test_replace_question_rejects_empty_text_and_malformed_mcq(client, app):
    """Test that empty question text and malformed MCQ replacements are strictly rejected."""
    client.get("/")
    csrf_token, _ = _setup_session_paper(client, app)

    # 1. Empty text
    r_empty = client.post(
        "/review/replace-question",
        json={"section_idx": 0, "question_idx": 0, "question_text": "   "},
        headers={"X-CSRF-Token": csrf_token},
    )
    assert r_empty.status_code == 400
    assert "cannot be empty" in r_empty.get_json()["error"]

    # 2. Section B is MCQ: replace with missing options
    r_bad_mcq = client.post(
        "/review/replace-question",
        json={
            "section_idx": 1,
            "question_idx": 0,
            "question_text": "Which algorithm is used in paging?",
            "options": ["A", "B"],  # only 2 options instead of 4
            "correct_answer": "A",
        },
        headers={"X-CSRF-Token": csrf_token},
    )
    assert r_bad_mcq.status_code == 400
    assert "MCQ questions require exactly 4" in r_bad_mcq.get_json()["error"]


def test_replace_question_rejects_duplicate_in_paper(client, app):
    """Test that replacing a question with one duplicate to another in the paper is rejected."""
    client.get("/")
    csrf_token, _ = _setup_session_paper(client, app)

    # Question in Section B is:
    # "Which memory management technique divides memory into fixed-size frames?"
    # Try replacing Question in Section A with Section B's text
    r_dup = client.post(
        "/review/replace-question",
        json={
            "section_idx": 0,
            "question_idx": 0,
            "question_text": "Which memory management technique divides memory into fixed-size frames?",
        },
        headers={"X-CSRF-Token": csrf_token},
    )
    assert r_dup.status_code == 400
    assert "duplicate or too similar" in r_dup.get_json()["error"]


def test_replace_question_bloom_distribution_warning(client, app):
    """Test that altering the Bloom distribution returns a clear warning message while accepting the question."""
    client.get("/")
    csrf_token, paper = _setup_session_paper(client, app)

    # Set blueprint requiring 100% UNDERSTAND
    with client.session_transaction() as sess:
        sid = sess["sid"]
    store = app.session_store
    bp = store.get(sid, "blueprint")
    bp["bloom_distribution"] = {"UNDERSTAND": 100}
    store.put(sid, "blueprint", bp)

    # Replace Section A with CREATE bloom level (0 UNDERSTAND vs 2 expected -> triggers warning)
    r_warn = client.post(
        "/review/replace-question",
        json={
            "section_idx": 0,
            "question_idx": 0,
            "question_text": "Design and synthesize a new hybrid page replacement algorithm.",
            "bloom_level": "CREATE",
        },
        headers={"X-CSRF-Token": csrf_token},
    )
    assert r_warn.status_code == 200
    data = r_warn.get_json()
    assert data["status"] == "ok"
    assert data["warning"] is not None
    assert "altered Bloom distribution" in data["warning"]


def test_csrf_protection_on_new_post_endpoints(client, app):
    """Test CSRF protection blocks requests with missing or invalid CSRF token."""
    client.get("/")
    _, _ = _setup_session_paper(client, app)

    # 1. Missing CSRF token
    r_no_csrf = client.post(
        "/review/save-to-bank",
        json={"section_idx": 0, "question_idx": 0},
        headers={"X-Suppress-Csrf": "true"},
    )
    assert r_no_csrf.status_code == 403

    # 2. Invalid CSRF token
    r_bad_csrf = client.post(
        "/review/replace-question",
        json={"section_idx": 0, "question_idx": 0, "question_text": "Valid text"},
        headers={"X-CSRF-Token": "bad-token-value"},
    )
    assert r_bad_csrf.status_code == 403


def test_replace_question_also_saves_to_bank(client, app):
    """Test that 'Also save to my bank' saves the replaced question into the user's question bank."""
    client.get("/")
    csrf_token, _ = _setup_session_paper(client, app)

    unique_text = "Compare and contrast preemptive and non-preemptive kernel architectures."
    r_save = client.post(
        "/review/replace-question",
        json={
            "section_idx": 0,
            "question_idx": 0,
            "question_text": unique_text,
            "also_save_to_bank": True,
        },
        headers={"X-CSRF-Token": csrf_token},
    )
    assert r_save.status_code == 200
    assert "Also saved to your question bank" in r_save.get_json()["message"]

    # Verify question is searchable in user's bank
    r_search = client.post("/questions/search", json={"keyword": "preemptive kernel architectures"})
    assert r_search.status_code == 200
    assert r_search.get_json()["count"] == 1


def test_exports_remain_clean_without_user_source_badge(client, app):
    """Confirm exports contain the replaced question text but no 'source: user' or 'badge-user' leaks."""
    client.get("/")
    csrf_token, _ = _setup_session_paper(client, app)

    replaced_text = "Explain thrashing and working set model in demand paging systems."
    client.post(
        "/review/replace-question",
        json={
            "section_idx": 0,
            "question_idx": 0,
            "question_text": replaced_text,
        },
        headers={"X-CSRF-Token": csrf_token},
    )

    # 1. JSON export
    r_json = client.get("/export/json")
    assert r_json.status_code == 200
    json_data = json.loads(r_json.data)
    all_q_texts = [
        q["question_text"]
        for s in json_data["sections"]
        for q in s["questions"]
    ]
    assert replaced_text in all_q_texts
    assert "badge-user" not in replaced_text
    assert "source: user" not in replaced_text

    # 2. PDF export
    r_pdf = client.get("/export/pdf")
    assert r_pdf.status_code == 200
    import pypdf
    reader = pypdf.PdfReader(io.BytesIO(r_pdf.data))
    pdf_text = "".join(page.extract_text() or "" for page in reader.pages)
    assert "thrashing and working set model" in pdf_text
    assert "badge" not in pdf_text
    assert "source: user" not in pdf_text


# ── 13. Phase F3: Saved Papers, Owner Scoping & Re-export Tests ──────────────

def test_save_paper_reads_from_assembled_paper_including_replacements(client, app):
    """Test saving a paper reads from session's assembled_paper with replacements, not client data."""
    client.get("/")
    csrf_token, _ = _setup_session_paper(client, app)

    # 1. Replace Question 0 in Section A
    replaced_text = "Compare preemptive vs non-preemptive CPU scheduling mechanisms."
    r_rep = client.post(
        "/review/replace-question",
        json={
            "section_idx": 0,
            "question_idx": 0,
            "question_text": replaced_text,
        },
        headers={"X-CSRF-Token": csrf_token},
    )
    assert r_rep.status_code == 200

    # 2. Save paper to SQLite archive (reads from session assembled_paper)
    r_save = client.post("/review/save-paper", json={})
    assert r_save.status_code == 200
    save_data = r_save.get_json()
    assert save_data["status"] == "ok"
    paper_id = save_data["paper_id"]

    # 3. Reload paper from saved view — replacement is verified to be present
    r_view = client.get(f"/saved-papers/{paper_id}")
    assert r_view.status_code == 200
    assert replaced_text in r_view.text
    assert "source: user" in r_view.text
    assert "Papers are tied to this browser" not in r_view.text

    # Check list page contains the note
    r_list = client.get("/saved-papers")
    assert r_list.status_code == 200
    assert "Papers are tied to this browser" in r_list.text
    assert "Operating Systems" in r_list.text


def test_saved_papers_owner_isolation_and_foreign_id_returns_404(app):
    """Verify that Owner B cannot view, download, or delete Owner A's saved paper."""
    client_a = app.test_client()
    client_b = app.test_client()

    client_a.get("/")
    client_b.get("/")

    # Setup paper and save for Owner A
    csrf_a, _ = _setup_session_paper(client_a, app)
    r_save_a = client_a.post("/review/save-paper", json={})
    assert r_save_a.status_code == 200
    paper_a_id = r_save_a.get_json()["paper_id"]

    # Owner A can view and list
    r_view_a = client_a.get(f"/saved-papers/{paper_a_id}")
    assert r_view_a.status_code == 200

    # Owner B cannot view Owner A's paper -> 404, no traceback
    r_view_b = client_b.get(f"/saved-papers/{paper_a_id}")
    assert r_view_b.status_code == 404

    # Owner B cannot download Owner A's paper -> 404
    for fmt in ["pdf", "docx", "json"]:
        r_dl_b = client_b.get(f"/saved-papers/{paper_a_id}/download/{fmt}")
        assert r_dl_b.status_code == 404

    # Owner B cannot delete Owner A's paper -> 404
    r_del_b = client_b.post(f"/saved-papers/{paper_a_id}/delete")
    assert r_del_b.status_code == 404

    # Owner B cannot load Owner A's paper into session -> 404
    r_load_b = client_b.post(f"/saved-papers/{paper_a_id}/load")
    assert r_load_b.status_code == 404

    # Owner B's listing does not show Owner A's paper
    r_list_b = client_b.get("/saved-papers")
    assert r_list_b.status_code == 200
    assert f"/saved-papers/{paper_a_id}" not in r_list_b.text

    # Non-existent or invalid paper ID returns 404 without traceback
    assert client_a.get("/saved-papers/999999").status_code == 404
    assert client_a.get("/saved-papers/999999/download/pdf").status_code == 404


def test_saved_papers_downloads_reuse_exporters_and_stay_clean(client, app):
    """Test PDF, DOCX, and JSON downloads for saved papers reuse exporters and do not leak badges."""
    client.get("/")
    csrf_token, _ = _setup_session_paper(client, app)

    replaced_text = "Explain dirty page writeback and inverted page tables."
    client.post(
        "/review/replace-question",
        json={"section_idx": 0, "question_idx": 0, "question_text": replaced_text},
    )
    r_save = client.post("/review/save-paper", json={})
    paper_id = r_save.get_json()["paper_id"]

    # 1. JSON download
    r_json = client.get(f"/saved-papers/{paper_id}/download/json")
    assert r_json.status_code == 200
    json_data = json.loads(r_json.data)
    all_q_texts = [q["question_text"] for s in json_data["sections"] for q in s["questions"]]
    assert replaced_text in all_q_texts
    assert "badge-user" not in replaced_text
    assert "source: user" not in replaced_text

    # 2. PDF download
    r_pdf = client.get(f"/saved-papers/{paper_id}/download/pdf")
    assert r_pdf.status_code == 200
    import pypdf
    reader = pypdf.PdfReader(io.BytesIO(r_pdf.data))
    pdf_text = "".join(page.extract_text() or "" for page in reader.pages)
    assert "dirty page writeback" in pdf_text
    assert "badge" not in pdf_text
    assert "source: user" not in pdf_text

    # 3. DOCX download
    r_docx = client.get(f"/saved-papers/{paper_id}/download/docx")
    assert r_docx.status_code == 200
    from docx import Document
    doc = Document(io.BytesIO(r_docx.data))
    docx_text = "\n".join(p.text for p in doc.paragraphs)
    assert "dirty page writeback" in docx_text
    assert "badge" not in docx_text
    assert "source: user" not in docx_text


def test_delete_saved_paper_requires_csrf_and_removes_record(client, app):
    """Test delete endpoint requires CSRF and successfully deletes the paper."""
    client.get("/")
    _setup_session_paper(client, app)

    r_save = client.post("/review/save-paper", json={})
    paper_id = r_save.get_json()["paper_id"]

    # Missing CSRF token is rejected with 403
    r_no_csrf = client.post(
        f"/saved-papers/{paper_id}/delete",
        headers={"X-Suppress-Csrf": "true"},
    )
    assert r_no_csrf.status_code == 403

    # Valid delete succeeds
    r_del = client.post(f"/saved-papers/{paper_id}/delete")
    assert r_del.status_code in (200, 302)

    # After deletion, paper view returns 404
    assert client.get(f"/saved-papers/{paper_id}").status_code == 404


def test_load_saved_paper_into_session(client, app):
    """Test loading a saved paper restores assembled_paper in session store and redirects to review."""
    client.get("/")
    _setup_session_paper(client, app)

    unique_text = "Describe memory mapped files and shared memory IPC mechanisms."
    client.post(
        "/review/replace-question",
        json={"section_idx": 0, "question_idx": 0, "question_text": unique_text},
    )
    r_save = client.post("/review/save-paper", json={})
    paper_id = r_save.get_json()["paper_id"]

    # Clear active session paper to verify restoration
    with client.session_transaction() as sess:
        sid = sess["sid"]
    app.session_store.delete(sid, "assembled_paper")
    assert app.session_store.get(sid, "assembled_paper") is None

    # Load saved paper
    r_load = client.post(f"/saved-papers/{paper_id}/load")
    assert r_load.status_code == 200
    restored_paper = app.session_store.get(sid, "assembled_paper")
    assert restored_paper is not None
    assert restored_paper["sections"][0]["questions"][0]["question_text"] == unique_text


def test_csrf_protection_on_older_post_routes(client, app):
    """Test CSRF enforcement on upload, blueprint validate, and generate routes."""
    client.get("/")

    # 1. /upload with missing CSRF
    r_up_bad = client.post(
        "/upload",
        data={"subject": "Math"},
        headers={"X-Suppress-Csrf": "true"},
    )
    assert r_up_bad.status_code == 403

    # 2. /blueprint/validate with missing CSRF
    r_val_bad = client.post(
        "/blueprint/validate",
        json={"blueprint": {}},
        headers={"X-Suppress-Csrf": "true"},
    )
    assert r_val_bad.status_code == 403

    # 3. /generate with missing CSRF
    r_gen_bad = client.post(
        "/generate",
        json={},
        headers={"X-Suppress-Csrf": "true"},
    )
    assert r_gen_bad.status_code == 403


def test_reset_session_clears_active_paper_and_redirects(client, app):
    """Test that POST /reset clears in-progress workflow state while keeping owner_id."""
    # Setup session with syllabus & blueprint
    _setup_blueprint_session(client)
    r_home = client.get("/")
    assert "Active Session" in r_home.text
    assert "Start New Paper" in r_home.text

    # Store owner_id before reset
    with client.session_transaction() as sess:
        initial_owner = sess.get("owner_id")
        old_sid = sess.get("sid")

    assert app.session_store.get(old_sid, "syllabus") is not None

    # Call /reset
    r_reset = client.post("/reset", follow_redirects=True)
    assert r_reset.status_code == 200
    assert "Session reset" in r_reset.text
    assert "Parse Syllabus" in r_reset.text

    # Verify old session data is cleared and owner_id is preserved
    with client.session_transaction() as sess:
        new_sid = sess.get("sid")
        assert new_sid != old_sid
        assert sess.get("owner_id") == initial_owner

    assert app.session_store.get(new_sid, "syllabus") is None
    assert app.session_store.get(new_sid, "blueprint") is None
    assert app.session_store.get(new_sid, "assembled_paper") is None


# ── 15. Unit Selection Feature & SID Validation Tests ─────────────────────────

def test_session_store_path_strictly_rejects_non_hex_sid(app):
    """SessionStore._path() must reject any non-hex SID with ValueError without character filtering."""
    from flask_app.session_store import SessionStore
    store = app.session_store if hasattr(app.session_store, "_path") else SessionStore(app.config["SESSION_FILE_DIR"])
    p = store._path("0123456789abcdefABCDEF")
    assert p.name == "0123456789abcdefABCDEF.json"

    with pytest.raises(ValueError, match="Invalid session ID"):
        store._path("invalid-sid-with-dashes")

    with pytest.raises(ValueError, match="Invalid session ID"):
        store._path("../../traversal")

    with pytest.raises(ValueError, match="Invalid session ID"):
        store._path("")


def test_session_store_write_raw_retries_on_permission_error(app, monkeypatch):
    """SessionStore._write_raw retries os.replace up to 3 times, 50ms apart, on PermissionError."""
    from flask_app.session_store import SessionStore
    store = app.session_store if hasattr(app.session_store, "_path") else SessionStore(app.config["SESSION_FILE_DIR"])
    sid = "0123456789abcdef"

    sleep_calls = []
    monkeypatch.setattr("flask_app.session_store.time.sleep", lambda s: sleep_calls.append(s))

    # 1. Eventual success: fails twice with PermissionError, succeeds on 3rd attempt
    call_count = 0
    real_replace = os.replace

    def mock_replace_eventual_success(src, dst):
        nonlocal call_count
        call_count += 1
        if call_count <= 2:
            raise PermissionError("Access is denied (locked by anti-virus or search indexer)")
        return real_replace(src, dst)

    monkeypatch.setattr("flask_app.session_store.os.replace", mock_replace_eventual_success)
    store.put(sid, "retry_key", "retry_val")

    assert call_count == 3
    assert sleep_calls == [0.05, 0.05]
    assert store.get(sid, "retry_key") == "retry_val"

    # 2. Exhausted retries: fails with PermissionError on all 4 attempts (1 initial + 3 retries)
    sleep_calls.clear()
    fail_count = 0

    def mock_replace_always_fails(src, dst):
        nonlocal fail_count
        fail_count += 1
        raise PermissionError("Permanent lock")

    monkeypatch.setattr("flask_app.session_store.os.replace", mock_replace_always_fails)
    with pytest.raises(PermissionError):
        store.put(sid, "fail_key", "fail_val")

    assert fail_count == 4
    assert sleep_calls == [0.05, 0.05, 0.05]


def test_upload_new_syllabus_clears_selected_units_blueprint_and_paper(client, app):
    """Uploading a new syllabus must clear selected_units, blueprint, and assembled paper."""
    _setup_blueprint_session(client)
    with client.session_transaction() as sess:
        sid = sess["sid"]

    app.session_store.put(sid, "selected_units", [0, 1])
    app.session_store.put(sid, "assembled_paper", {"title": "Old Paper"})

    # Upload new syllabus
    with open("data/sample/syllabus.txt", "rb") as f:
        r_up = client.post(
            "/upload",
            data={"file": (f, "syllabus.txt"), "subject": "Operating Systems"},
            follow_redirects=True,
        )
    assert r_up.status_code == 200
    assert app.session_store.get(sid, "selected_units") is None
    assert app.session_store.get(sid, "blueprint") is None
    assert app.session_store.get(sid, "assembled_paper") is None


def test_select_units_validation_dedup_sort_and_rejections(client, app):
    """POST /upload/select-units validates indexes, dedupes, sorts, and rejects out-of-range/empty."""
    with open("data/sample/syllabus.txt", "rb") as f:
        client.post("/upload", data={"file": (f, "syllabus.txt"), "subject": "Operating Systems"}, follow_redirects=True)

    with client.session_transaction() as sess:
        sid = sess["sid"]

    # 1. Zero units selected -> rejected
    r_empty = client.post("/upload/select-units", data={}, follow_redirects=True)
    assert r_empty.status_code == 200
    assert "Select at least one unit" in r_empty.text

    # 2. Non-integer index -> rejected
    r_non_int = client.post("/upload/select-units", data={"selected_units": ["abc"]}, follow_redirects=True)
    assert r_non_int.status_code == 200
    assert "Invalid unit index" in r_non_int.text

    # 3. Out of range index -> rejected
    r_oor = client.post("/upload/select-units", data={"selected_units": ["99"]}, follow_redirects=True)
    assert r_oor.status_code == 200
    assert "out of range" in r_oor.text

    # 4. Valid, unsorted, duplicate indexes -> deduped, sorted, stored
    r_valid = client.post("/upload/select-units", data={"selected_units": ["2", "0", "2", "0"]}, follow_redirects=True)
    assert r_valid.status_code == 200
    assert "Blueprint Designer" in r_valid.text

    stored_units = app.session_store.get(sid, "selected_units")
    assert stored_units == [0, 2]


def test_select_units_changing_selection_clears_blueprint_and_paper(client, app):
    """Changing unit selection when blueprint/paper exists clears them and flashes notice."""
    _setup_blueprint_session(client)
    with client.session_transaction() as sess:
        sid = sess["sid"]

    app.session_store.put(sid, "selected_units", [0, 1])
    app.session_store.put(sid, "assembled_paper", {"title": "Existing Paper"})

    # Change selection
    r_change = client.post("/upload/select-units", data={"selected_units": ["1", "2"]}, follow_redirects=True)
    assert r_change.status_code == 200
    assert "Unit selection updated" in r_change.text

    assert app.session_store.get(sid, "blueprint") is None
    assert app.session_store.get(sid, "assembled_paper") is None
    assert app.session_store.get(sid, "selected_units") == [1, 2]


def test_select_units_valid_subset_and_generation(client, app):
    """Selecting only Unit 0 ensures all slots and questions belong only to Unit 0."""
    with open("data/sample/syllabus.txt", "rb") as f:
        client.post("/upload", data={"file": (f, "syllabus.txt"), "subject": "Operating Systems"}, follow_redirects=True)

    # Select Unit 0 only
    client.post("/upload/select-units", data={"selected_units": ["0"]}, follow_redirects=True)

    bp = {
        "institution": "Univ", "exam_name": "Unit 1 Exam", "academic_session": "2025",
        "subject": "Operating Systems", "course_code": "CS1", "semester": "1",
        "exam_date": "2025-01-01", "duration": "1h", "total_marks": 10,
        "instructions": ["Ans all"], "number_of_sections": 1, "number_of_questions": 2,
        "sections": [
            {
                "name": "Section A", "question_type": "SHORT_ANSWER",
                "required_question_count": 2, "marks_per_question": 5,
                "difficulty": "EASY", "bloom_level": "REMEMBER",
                "internal_choice": False, "choice_pair_count": 0,
            }
        ],
    }
    r_bp = client.post("/blueprint/validate", json={"blueprint": bp})
    assert r_bp.status_code == 200
    assert r_bp.json.get("is_valid") is True

    r_gen = client.post("/generate", json={})
    assert r_gen.status_code == 200

    with client.session_transaction() as sess:
        sid = sess["sid"]
    paper = app.session_store.get(sid, "assembled_paper")
    assert paper is not None

    all_qs = [q for s in paper.get("sections", []) for q in s.get("questions", [])]
    assert len(all_qs) == 2
    for q in all_qs:
        # All questions must belong to the selected Unit (Unit 1: Introduction to Operating Systems)
        assert "Introduction to Operating Systems" in q.get("unit", "")


def test_blueprint_warns_on_too_small_selection_without_blocking(client):
    """Blueprint validator warns if sections count exceeds selected units count without blocking."""
    with open("data/sample/syllabus.txt", "rb") as f:
        client.post("/upload", data={"file": (f, "syllabus.txt"), "subject": "Operating Systems"}, follow_redirects=True)

    # Select only 1 unit
    client.post("/upload/select-units", data={"selected_units": ["0"]}, follow_redirects=True)

    # Blueprint with 2 sections (2 > 1 selected unit)
    bp = {
        "institution": "Univ", "exam_name": "Multi-Section Exam", "academic_session": "2025",
        "subject": "Operating Systems", "course_code": "CS1", "semester": "1",
        "exam_date": "2025-01-01", "duration": "1h", "total_marks": 20,
        "instructions": ["Ans all"], "number_of_sections": 2, "number_of_questions": 2,
        "sections": [
            {
                "name": "Section A", "question_type": "SHORT_ANSWER",
                "required_question_count": 1, "marks_per_question": 10,
                "difficulty": "EASY", "bloom_level": "REMEMBER",
                "internal_choice": False, "choice_pair_count": 0,
            },
            {
                "name": "Section B", "question_type": "SHORT_ANSWER",
                "required_question_count": 1, "marks_per_question": 10,
                "difficulty": "MEDIUM", "bloom_level": "UNDERSTAND",
                "internal_choice": False, "choice_pair_count": 0,
            },
        ],
    }
    r_val = client.post("/blueprint/validate", json={"blueprint": bp})
    assert r_val.status_code == 200
    res_data = r_val.json
    assert res_data.get("is_valid") is True
    # Warning present but does not block is_valid
    warnings = res_data.get("warnings", [])
    assert any("Selected unit count (1) is smaller than the number of sections (2)" in w for w in warnings)

    # Blueprint page displays selected units banner
    r_bp_get = client.get("/blueprint")
    assert r_bp_get.status_code == 200
    assert "Selected Units (1 of 3)" in r_bp_get.text


def test_unit_coverage_ignores_unselected_units_and_fails_on_missing_selected_unit():
    """Unit coverage evaluates against filtered syllabus: ignores unselected, fails on missing selected."""
    from scripts.evaluate import evaluate_generated_paper

    raw_units = [
        {"name": "Unit 1: Process Management", "topics": ["Processes"]},
        {"name": "Unit 2: Memory Management", "topics": ["Paging"]},
        {"name": "Unit 3: Storage Management", "topics": ["Disks"]},
    ]

    # Case 1: Paper with Unit 1 & Unit 2 against filtered syllabus of Units 1 & 2 -> 100% compliant
    paper_filtered = {
        "total_marks": 10,
        "target_total_marks": 10,
        "required_question_count": 2,
        "syllabus": {"units": [raw_units[0], raw_units[1]]},
        "sections": [{
            "questions": [
                {"marks": 5, "validation_status": "valid", "unit": "Unit 1: Process Management", "question_text": "Q1"},
                {"marks": 5, "validation_status": "valid", "unit": "Unit 2: Memory Management", "question_text": "Q2"},
            ]
        }],
    }
    m_filtered = evaluate_generated_paper(paper_filtered)
    assert m_filtered["unit_coverage"]["covered_count"] == 2
    assert m_filtered["unit_coverage"]["total_units"] == 2
    assert m_filtered["unit_coverage"]["coverage_rate"] == 1.0
    assert m_filtered["blueprint_compliance"] is True

    # Case 2: Same questions against 3-unit syllabus -> unit 3 missing -> fails compliance
    paper_full = {
        "total_marks": 10,
        "target_total_marks": 10,
        "required_question_count": 2,
        "syllabus": {"units": raw_units},
        "sections": [{
            "questions": [
                {"marks": 5, "validation_status": "valid", "unit": "Unit 1: Process Management", "question_text": "Q1"},
                {"marks": 5, "validation_status": "valid", "unit": "Unit 2: Memory Management", "question_text": "Q2"},
            ]
        }],
    }
    m_full = evaluate_generated_paper(paper_full)
    assert m_full["unit_coverage"]["covered_count"] == 2
    assert m_full["unit_coverage"]["total_units"] == 3
    assert m_full["unit_coverage"]["coverage_rate"] < 1.0
    assert m_full["blueprint_compliance"] is False

    # Case 3: Filtered syllabus of Units 1 & 2, but paper only covers Unit 1 -> selected Unit 2 missing -> fails compliance
    paper_missing_selected = {
        "total_marks": 10,
        "target_total_marks": 10,
        "required_question_count": 2,
        "syllabus": {"units": [raw_units[0], raw_units[1]]},
        "sections": [{
            "questions": [
                {"marks": 5, "validation_status": "valid", "unit": "Unit 1: Process Management", "question_text": "Q1"},
                {"marks": 5, "validation_status": "valid", "unit": "Unit 1: Process Management", "question_text": "Q2"},
            ]
        }],
    }
    m_missing = evaluate_generated_paper(paper_missing_selected)
    assert m_missing["unit_coverage"]["covered_count"] == 1
    assert m_missing["unit_coverage"]["total_units"] == 2
    assert m_missing["unit_coverage"]["coverage_rate"] == 0.5
    assert m_missing["blueprint_compliance"] is False


def test_saved_papers_keep_filtered_units_and_restore_on_reload(client, app):
    """Saved papers keep filtered units, download clean, and restore filtered units on reload."""
    with open("data/sample/syllabus.txt", "rb") as f:
        client.post("/upload", data={"file": (f, "syllabus.txt"), "subject": "Operating Systems"}, follow_redirects=True)

    # Select Unit 0 only
    client.post("/upload/select-units", data={"selected_units": ["0"]}, follow_redirects=True)

    bp = {
        "institution": "Sample Univ", "exam_name": "Unit Subset Exam", "academic_session": "2025-26",
        "subject": "Operating Systems", "course_code": "CS201", "semester": "4",
        "exam_date": "2025-10-15", "duration": "1 Hour", "total_marks": 10,
        "instructions": ["Ans all"], "number_of_sections": 1, "number_of_questions": 2,
        "sections": [
            {
                "name": "Section A", "question_type": "SHORT_ANSWER",
                "required_question_count": 2, "marks_per_question": 5,
                "difficulty": "EASY", "bloom_level": "REMEMBER",
                "internal_choice": False, "choice_pair_count": 0,
            }
        ],
    }
    client.post("/blueprint/validate", json={"blueprint": bp})
    client.post("/generate", json={})

    # Save to SQLite archive
    r_save = client.post("/review/save-paper", json={})
    assert r_save.status_code == 200
    paper_id = r_save.json.get("paper_id")
    assert paper_id is not None

    # Verify JSON download contains only the filtered unit
    r_dl = client.get(f"/saved-papers/{paper_id}/download/json")
    assert r_dl.status_code == 200
    dl_data = r_dl.json
    assert len(dl_data.get("syllabus", {}).get("units", [])) == 1
    assert "Introduction to Operating Systems" in dl_data["syllabus"]["units"][0]["name"]

    # Reset active session
    client.post("/reset")

    with client.session_transaction() as sess:
        sid_reset = sess["sid"]
    assert app.session_store.get(sid_reset, "assembled_paper") is None

    # Load saved paper back into session
    r_load = client.post(f"/saved-papers/{paper_id}/load")
    assert r_load.status_code == 200

    # Verify session restored filtered syllabus and selected_units
    loaded_paper = app.session_store.get(sid_reset, "assembled_paper")
    assert loaded_paper is not None
    assert app.session_store.get(sid_reset, "selected_units") == [0]
    loaded_syllabus = app.session_store.get(sid_reset, "syllabus")
    assert len(loaded_syllabus.get("units", [])) == 1


def test_select_units_works_on_second_syllabus_multi_module(client, app):
    """Multi-module syllabus works with unit selection: select 2 of 4 units, generate, verify slots."""
    second_syllabus_text = """
Course: Data Structures and Algorithms
Course Code: CS202

Module 1: Linear Data Structures
Arrays, Stacks, Queues, Linked Lists.

Module 2: Trees and Graphs
Binary Search Trees, AVL Trees, Graph Traversals, Breadth First Search.

Module 3: Sorting and Searching Algorithms
Merge Sort, Quick Sort, Binary Search, Hash Tables.

Module 4: Advanced Algorithms
Dynamic Programming, Greedy Algorithms, Backtracking, Divide and Conquer.
"""
    r_up = client.post(
        "/upload",
        data={"file": (io.BytesIO(second_syllabus_text.encode("utf-8")), "dsa_syllabus.txt"), "subject": "Data Structures"},
        follow_redirects=True,
    )
    assert r_up.status_code == 200
    assert "4 unit(s)" in r_up.text

    # Select Module 1 (index 0) and Module 3 (index 2)
    r_sel = client.post("/upload/select-units", data={"selected_units": ["0", "2"]}, follow_redirects=True)
    assert r_sel.status_code == 200

    # Configure blueprint for these 2 modules
    bp = {
        "institution": "Tech Institute", "exam_name": "Midterm DSA", "academic_session": "2025-26",
        "subject": "Data Structures", "course_code": "CS202", "semester": "3",
        "exam_date": "2025-11-01", "duration": "1 Hour", "total_marks": 10,
        "instructions": ["Answer all questions."], "number_of_sections": 1, "number_of_questions": 2,
        "sections": [
            {
                "name": "Core DSA", "question_type": "SHORT_ANSWER",
                "required_question_count": 2, "marks_per_question": 5,
                "difficulty": "EASY", "bloom_level": "REMEMBER",
                "internal_choice": False, "choice_pair_count": 0,
            }
        ],
    }
    client.post("/blueprint/validate", json={"blueprint": bp})
    r_gen = client.post("/generate", json={})
    assert r_gen.status_code == 200

    with client.session_transaction() as sess:
        sid = sess["sid"]
    paper = app.session_store.get(sid, "assembled_paper")
    all_qs = [q for s in paper.get("sections", []) for q in s.get("questions", [])]

    # Verify every question belongs only to Module 1 or Module 3 (never Module 2 or 4)
    for q in all_qs:
        unit_name = q.get("unit", "")
        assert ("Linear Data Structures" in unit_name) or ("Sorting and Searching" in unit_name)
        assert "Trees and Graphs" not in unit_name
        assert "Advanced Algorithms" not in unit_name


# ── 16. Render Deployment Readiness Tests ────────────────────────────────────

def test_database_url_postgres_scheme_normalization():
    """DATABASE_URL starting with postgres:// must be normalized to postgresql://."""
    from backend.app.config import Settings
    s = Settings(DATABASE_URL="postgres://render_user:secret_pass@dpg-host.render.com/app_db")
    assert s.DATABASE_URL == "postgresql://render_user:secret_pass@dpg-host.render.com/app_db"

    # Standard sqlite URL remains unchanged
    s_sqlite = Settings(DATABASE_URL="sqlite:///./test.db")
    assert s_sqlite.DATABASE_URL == "sqlite:///./test.db"


def test_session_cookie_secure_configurable_by_env_var(monkeypatch):
    """SESSION_COOKIE_SECURE must be configurable by environment variable."""
    import importlib
    import flask_app.config as f_cfg

    monkeypatch.setenv("SESSION_COOKIE_SECURE", "true")
    importlib.reload(f_cfg)
    assert f_cfg.FlaskConfig.SESSION_COOKIE_SECURE is True

    monkeypatch.setenv("SESSION_COOKIE_SECURE", "false")
    importlib.reload(f_cfg)
    assert f_cfg.FlaskConfig.SESSION_COOKIE_SECURE is False


def test_init_db_creates_tables_and_seeds_bank_on_fresh_db():
    """init_db creates tables and seeds default question bank on fresh database."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from backend.app.db.session import init_db
    from backend.app.db.models import Question

    mem_engine = create_engine("sqlite:///:memory:")
    init_db(mem_engine)

    maker = sessionmaker(bind=mem_engine)
    with maker() as session:
        qs = session.query(Question).all()
        assert len(qs) >= 2
        subjects = {q.subject for q in qs}
        assert "Operating Systems" in subjects
        assert "Database Management Systems" in subjects

    # Verify idempotency (calling init_db again does not duplicate records)
    init_db(mem_engine)
    with maker() as session:
        count = session.query(Question).count()
        assert count == len(qs)


def test_health_endpoint_for_render_health_check(client):
    """Render health check endpoint GET /health returns 200 OK and status ok."""
    r = client.get("/health")
    assert r.status_code == 200
    data = r.json
    assert data.get("status") == "ok"
    assert "service" in data


def test_data_folders_auto_created_on_startup(app):
    """Session and upload temporary directories are auto-created on application startup."""
    from pathlib import Path
    assert Path(app.config["SESSION_FILE_DIR"]).exists()
    assert Path(app.config["UPLOAD_TEMP_DIR"]).exists()


def test_fresh_db_seeded_through_create_app(tmp_path):
    """create_app() must automatically initialize and seed questions on a fresh database."""
    from flask_app import create_app
    from flask_app.config import TestingConfig
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from backend.app.db.models import Question

    db_path = tmp_path / "fresh_app.db"
    fresh_db_url = f"sqlite:///{db_path}"

    class FreshConfig(TestingConfig):
        DATABASE_URL = fresh_db_url
        SESSION_FILE_DIR = tmp_path / "sessions"
        UPLOAD_TEMP_DIR = tmp_path / "uploads"

    test_app = create_app(FreshConfig)

    # Inspect the newly seeded database
    eng = create_engine(fresh_db_url)
    maker = sessionmaker(bind=eng)
    with maker() as session:
        count = session.query(Question).count()
        assert count >= 2
        subjects = {q.subject for q in session.query(Question).all()}
        assert "Operating Systems" in subjects


def test_sidebar_labels_not_double_escaped(client):
    """Sidebar labels in base.html must not contain double-escaped '&amp;'."""
    r = client.get("/")
    assert r.status_code == 200
    html = r.text
    # Should render clean 'Configure &amp; Blueprint' in HTML markup (so browser displays 'Configure & Blueprint')
    assert "Configure &amp; Blueprint" in html
    assert "Generate &amp; Review" in html
    # Must NOT have double-escaped &amp;amp;
    assert "Configure &amp;amp; Blueprint" not in html
    assert "Generate &amp;amp; Review" not in html


def test_flask_generate_rate_limited_returns_clear_message_and_banner(client, monkeypatch):
    """When the LLM provider returns 429, Flask generation completes with fallback questions,
    sets fallback_used=True, rate_limited=True, and presents a clear user message and review banner."""
    import time
    import requests

    # Upload syllabus
    with open("data/sample/syllabus.txt", "rb") as f:
        r_up = client.post(
            "/upload",
            data={"file": (f, "syllabus.txt"), "subject": "Operating Systems"},
            follow_redirects=True,
        )
    assert r_up.status_code == 200

    # Configure blueprint
    blueprint_payload = {
        "institution": "Sample University",
        "exam_name": "Mid-Semester Examination",
        "academic_session": "2025-26",
        "subject": "Operating Systems",
        "course_code": "CS201",
        "semester": "4th Semester",
        "exam_date": "2025-10-15",
        "duration": "2 Hours",
        "total_marks": 10,
        "instructions": ["Answer all questions"],
        "number_of_sections": 1,
        "number_of_questions": 2,
        "sections": [
            {
                "name": "Section A",
                "question_type": "SHORT_ANSWER",
                "required_question_count": 2,
                "marks_per_question": 5,
                "difficulty": "MEDIUM",
                "bloom_level": "UNDERSTAND",
                "internal_choice": False,
                "choice_pair_count": 0,
            },
        ],
    }
    r_val = client.post("/blueprint/validate", json={"blueprint": blueprint_payload})
    assert r_val.status_code == 200

    # Mock provider to Groq returning 429
    monkeypatch.setattr("backend.app.config.settings.LLM_PROVIDER", "groq")
    monkeypatch.setattr("backend.app.config.settings.LLM_API_KEY", "dummy-key")
    monkeypatch.setattr("backend.app.config.settings.LLM_MODEL", "llama-3.1-8b-instant")
    monkeypatch.setattr(time, "sleep", lambda s: None)

    class Mock429Response:
        status_code = 429
        headers = {"Retry-After": "2"}
        text = "Rate limit reached"
        def json(self):
            return {"error": {"message": "Rate limit reached"}}

    monkeypatch.setattr(requests, "post", lambda *args, **kwargs: Mock429Response())

    # Call /generate
    r_gen = client.post("/generate", json={})
    assert r_gen.status_code == 200
    data = r_gen.get_json()
    assert data["status"] == "ok"
    assert data["fallback_used"] is True
    assert data["rate_limited"] is True
    expected_msg = "The AI provider is rate limited. Some questions used the backup generator. Try again in a minute."
    assert expected_msg in (data.get("_warning") or data.get("warning") or data.get("message") or "")

    # GET /review must render the warning banner
    r_rev = client.get("/review")
    assert r_rev.status_code == 200
    assert expected_msg in r_rev.text


# ── 12. Topic Selection Tests ────────────────────────────────────────────────

def test_preview_page_renders_topic_checkboxes_ticked_by_default(client):
    """Preview page renders a checkbox for each topic, all ticked by default."""
    with open("data/sample/syllabus.txt", "rb") as f:
        r_up = client.post("/upload", data={"file": (f, "syllabus.txt"), "subject": "Operating Systems"}, follow_redirects=True)
    assert r_up.status_code == 200

    r_prev = client.get("/upload/preview")
    assert r_prev.status_code == 200
    html = r_prev.text
    assert 'class="topic-select-checkbox' in html
    # Topics in Unit 1 are displayed with checked checkboxes
    assert 'name="selected_topics" value="0_0"' in html
    assert 'value="0_0" class="topic-select-checkbox topic-unit-0" checked' in html


def test_select_topics_untick_topic_and_generate_never_appears(client, app):
    """Unticked topic never appears in slots, questions, or assembled paper."""
    with open("data/sample/syllabus.txt", "rb") as f:
        client.post("/upload", data={"file": (f, "syllabus.txt"), "subject": "Operating Systems"}, follow_redirects=True)

    with client.session_transaction() as sess:
        sid = sess["sid"]

    syllabus = app.session_store.get(sid, "syllabus")
    unit_0_topics = syllabus["units"][0]["topics"]
    assert len(unit_0_topics) >= 2
    unticked_topic = unit_0_topics[-1]  # untick the last topic of Unit 0

    # Submit selection: select Unit 0, only tick topic 0
    payload = {
        "selected_units": ["0"],
        "selected_topics": ["0_0"],
        "topics_submitted": "1",
    }
    r_sel = client.post("/upload/select-units", data=payload, follow_redirects=True)
    assert r_sel.status_code == 200
    assert "Blueprint Designer" in r_sel.text

    bp = {
        "institution": "Univ", "exam_name": "Topic Test Exam", "academic_session": "2025-26",
        "subject": "Operating Systems", "course_code": "CS201", "semester": "4",
        "exam_date": "2025-10-15", "duration": "1 Hour", "total_marks": 10,
        "instructions": ["Ans all"], "number_of_sections": 1, "number_of_questions": 2,
        "sections": [
            {
                "name": "Section A", "question_type": "SHORT_ANSWER",
                "required_question_count": 2, "marks_per_question": 5,
                "difficulty": "EASY", "bloom_level": "REMEMBER",
                "internal_choice": False, "choice_pair_count": 0,
            }
        ],
    }
    r_bp = client.post("/blueprint/validate", json={"blueprint": bp})
    assert r_bp.status_code == 200

    r_gen = client.post("/generate", json={})
    assert r_gen.status_code == 200

    paper = app.session_store.get(sid, "assembled_paper")
    assert paper is not None

    all_qs = [q for s in paper.get("sections", []) for q in s.get("questions", [])]
    assert len(all_qs) == 2
    for q in all_qs:
        # Unticked topic must never appear in any question or topic slot
        assert q.get("topic") != unticked_topic
        assert unticked_topic.lower() not in (q.get("topic") or "").lower()


def test_select_topics_zero_topics_in_unit_handled(client, app):
    """If a selected unit has zero ticked topics, treat it as unselected; never pass an empty unit to blueprint/generation.
    If no units have ticked topics, reject with a clear message."""
    with open("data/sample/syllabus.txt", "rb") as f:
        client.post("/upload", data={"file": (f, "syllabus.txt"), "subject": "Operating Systems"}, follow_redirects=True)

    with client.session_transaction() as sess:
        sid = sess["sid"]

    # 1. Selected units: 0 and 1. Unit 0 has topic 0_0 ticked, Unit 1 has 0 topics ticked.
    # Unit 1 must be treated as unselected and never passed to blueprint/generation.
    payload_partial = {
        "selected_units": ["0", "1"],
        "selected_topics": ["0_0"],
        "topics_submitted": "1",
    }
    r_partial = client.post("/upload/select-units", data=payload_partial, follow_redirects=True)
    assert r_partial.status_code == 200
    assert "Blueprint Designer" in r_partial.text

    stored_units = app.session_store.get(sid, "selected_units")
    stored_topics = app.session_store.get(sid, "selected_topics")
    # Unit 1 was treated as unselected because it had zero ticked topics
    assert stored_units == [0]
    assert stored_topics == {"0": [0]}
    assert "1" not in stored_topics

    # Check effective syllabus contains only Unit 0, never an empty unit
    from flask_app.utils import get_effective_syllabus
    raw_syl = app.session_store.get(sid, "syllabus")
    eff_syl = get_effective_syllabus(raw_syl, stored_units, stored_topics)
    assert len(eff_syl["units"]) == 1
    assert eff_syl["units"][0]["name"] == raw_syl["units"][0]["name"]
    assert len(eff_syl["units"][0]["topics"]) == 1
    # Verify no empty unit in effective syllabus
    assert all(len(u.get("topics", [])) > 0 for u in eff_syl["units"])

    # 2. If all selected units have zero ticked topics, reject with a clear message
    payload_all_empty = {
        "selected_units": ["0"],
        "topics_submitted": "1",
    }
    r_empty = client.post("/upload/select-units", data=payload_all_empty, follow_redirects=True)
    assert r_empty.status_code == 200
    assert "Select at least one unit with at least one topic to proceed." in r_empty.text


def test_select_topics_invalid_index_rejected(client):
    """Invalid topic indices (non-integer, out-of-range topic, out-of-range unit) are rejected cleanly."""
    with open("data/sample/syllabus.txt", "rb") as f:
        client.post("/upload", data={"file": (f, "syllabus.txt"), "subject": "Operating Systems"}, follow_redirects=True)

    # 1. Non-integer topic index
    r1 = client.post("/upload/select-units", data={
        "selected_units": ["0"],
        "selected_topics": ["0_abc"],
        "topics_submitted": "1",
    }, follow_redirects=True)
    assert r1.status_code == 200
    assert "Invalid topic index" in r1.text

    # 2. Out of range topic index
    r2 = client.post("/upload/select-units", data={
        "selected_units": ["0"],
        "selected_topics": ["0_99"],
        "topics_submitted": "1",
    }, follow_redirects=True)
    assert r2.status_code == 200
    assert "out of range for unit 0" in r2.text

    # 3. Out of range unit index in topic string
    r3 = client.post("/upload/select-units", data={
        "selected_units": ["0"],
        "selected_topics": ["99_0"],
        "topics_submitted": "1",
    }, follow_redirects=True)
    assert r3.status_code == 200
    assert "out of range" in r3.text


def test_selected_topics_cleared_on_unit_change_and_new_upload(client, app):
    """selected_topics is cleared when unit selection changes or a new syllabus is uploaded."""
    with open("data/sample/syllabus.txt", "rb") as f:
        client.post("/upload", data={"file": (f, "syllabus.txt"), "subject": "Operating Systems"}, follow_redirects=True)

    with client.session_transaction() as sess:
        sid = sess["sid"]

    # Select Unit 0 and topic 0_0
    client.post("/upload/select-units", data={
        "selected_units": ["0"],
        "selected_topics": ["0_0"],
        "topics_submitted": "1",
    }, follow_redirects=True)
    assert app.session_store.get(sid, "selected_topics") == {"0": [0]}

    # Change unit selection to Unit 1 and 2 without topic payload -> selected_topics is cleared
    client.post("/upload/select-units", data={"selected_units": ["1", "2"]}, follow_redirects=True)
    assert app.session_store.get(sid, "selected_topics") is None

    # Set topic selection again
    client.post("/upload/select-units", data={
        "selected_units": ["1"],
        "selected_topics": ["1_0"],
        "topics_submitted": "1",
    }, follow_redirects=True)
    assert app.session_store.get(sid, "selected_topics") is not None

    # Upload a new syllabus -> clears selected_topics
    with open("data/sample/syllabus.txt", "rb") as f:
        client.post("/upload", data={"file": (f, "syllabus.txt"), "subject": "Operating Systems"}, follow_redirects=True)
    assert app.session_store.get(sid, "selected_topics") is None


def test_upload_preview_renders_for_cbse_six_units_shape(client, app):
    """/upload/preview renders 200 for any shape of units, including units with zero topics,
    string topic values, and different shapes of selected_topics (None, list, dict)."""
    sid = "cbfe001122334455"
    cbse_syllabus = {
        "subject": "COMPUTER SCIENCE",
        "units": [
            {"name": "Computer Systems and Organisation", "description": "Desc 1", "topics": ["Learning Outcomes"]},
            {"name": "Computational Thinking and Programming - I", "description": "Desc 2", "topics": []},
            {"name": "Society, Law and Ethics", "description": "Desc 3", "topics": []},
            {"name": "Computational Thinking and Programming - 2", "description": "Desc 4", "topics": []},
            {"name": "Computer Networks", "description": "Desc 5", "topics": []},
            {"name": "Database Management", "description": "Desc 6", "topics": []},
        ],
        "topics": ["Learning Outcomes"],
        "subtopics": [],
        "learning_objectives": [],
        "raw_text": "Sample text",
    }
    app.session_store.put(sid, "syllabus", cbse_syllabus)

    with client.session_transaction() as sess:
        sess["sid"] = sid

    # 1. Test render with selected_topics as None
    r1 = client.get("/upload/preview")
    assert r1.status_code == 200
    assert "Computer Systems and Organisation" in r1.text
    assert "Database Management" in r1.text
    assert "No specific topics detected." in r1.text

    # 2. Test render when selected_topics is a list (which previously caused 500)
    app.session_store.put(sid, "selected_topics", ["0_0"])
    r2 = client.get("/upload/preview")
    assert r2.status_code == 200
    assert "Computer Systems and Organisation" in r2.text

    # 3. Test render when selected_topics is a dict
    app.session_store.put(sid, "selected_topics", {"0": [0]})
    r3 = client.get("/upload/preview")
    assert r3.status_code == 200
    assert "Computer Systems and Organisation" in r3.text


# ── 22. Database-backed Workflow Sessions (DbSessionStore) ───────────────────

def test_db_session_store_state_persists_across_requests(client, app):
    """Workflow state in DbSessionStore persists across multiple client requests."""
    client.get("/")
    with client.session_transaction() as sess:
        sid = sess["sid"]

    app.session_store.put(sid, "blueprint_draft", {"subject": "Physics", "total_marks": 50})
    r = client.get("/blueprint")
    assert r.status_code in (200, 302)
    assert app.session_store.get(sid, "blueprint_draft")["subject"] == "Physics"


def test_db_session_store_expired_rows_rejected_and_cleaned(app):
    """Expired workflow_sessions rows are rejected on read and removed by cleanup()."""
    from datetime import datetime, timedelta, timezone
    from backend.app.db.models import WorkflowSession
    from backend.app.db.session import SessionLocal

    store = app.session_store
    sid = "aabbccddeeff00112233445566778899"
    past = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=10)
    with SessionLocal() as db:
        db.query(WorkflowSession).filter(WorkflowSession.sid == sid).delete()
        db.add(WorkflowSession(sid=sid, data='{"foo": "bar"}', expires_at=past))
        db.commit()

    assert store.get(sid, "foo") is None

    sid2 = "112233445566778899aabbccddeeff00"
    with SessionLocal() as db:
        db.query(WorkflowSession).filter(WorkflowSession.sid == sid2).delete()
        db.add(WorkflowSession(sid=sid2, data='{"baz": 123}', expires_at=past))
        db.commit()

    cleaned = store.cleanup()
    assert cleaned >= 1
    with SessionLocal() as db:
        assert db.query(WorkflowSession).filter(WorkflowSession.sid == sid2).first() is None


def test_db_session_store_clients_are_isolated(app):
    """Two different clients (distinct SIDs) have isolated session state."""
    store = app.session_store
    sid_a = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    sid_b = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"

    store.put(sid_a, "unit_choice", [1, 2])
    store.put(sid_b, "unit_choice", [3, 4])

    assert store.get(sid_a, "unit_choice") == [1, 2]
    assert store.get(sid_b, "unit_choice") == [3, 4]

    store.clear(sid_a)
    assert store.get(sid_a, "unit_choice") is None
    assert store.get(sid_b, "unit_choice") == [3, 4]
    store.clear(sid_b)


def test_db_session_owner_id_and_saved_papers_scoping_unchanged(client):
    """Browser cookie owner_id and saved papers scoping are preserved with DB sessions."""
    r = client.get("/")
    assert r.status_code == 200
    with client.session_transaction() as sess:
        owner_id = sess.get("owner_id")
        assert owner_id is not None
        assert len(owner_id) == 32

    r_saved = client.get("/saved-papers")
    assert r_saved.status_code == 200
    assert "Saved Papers" in r_saved.text


def test_db_session_store_db_failure_no_raw_trace(client, monkeypatch):
    """When the DB connection fails, DbSessionStore logs gracefully and status is 200 or 302 (never 500)."""
    from sqlalchemy.exc import OperationalError

    def broken_get_session(*args, **kwargs):
        raise OperationalError("SELECT 1", {}, Exception("Connection refused"))

    monkeypatch.setattr("flask_app.session_store.DbSessionStore._get_session", broken_get_session)
    r = client.get("/")
    assert r.status_code in (200, 302)
    assert r.status_code != 500
    assert "Traceback (most recent call last)" not in r.text


def test_db_session_store_failed_read_does_not_overwrite(app, monkeypatch):
    """A failed read followed by put must abort and NOT overwrite existing stored data."""
    store = app.session_store
    sid = "0123456789abcdef0123456789abcdef"

    # Write initial data to DB
    store.put(sid, "key1", "original_value")
    assert store.get(sid, "key1") == "original_value"

    # Simulate read failure (e.g. DB error or corrupt JSON)
    monkeypatch.setattr(store, "_read_raw", lambda s: None)
    store.put(sid, "key2", "new_value")

    # Restore read and verify original data wasn't wiped or replaced with just key2
    monkeypatch.undo()
    assert store.get(sid, "key1") == "original_value"
    assert store.get(sid, "key2") is None
    store.clear(sid)


def test_db_session_store_second_instance_reads_data(app):
    """A second DbSessionStore instance reads data written by the first."""
    from flask_app.session_store import DbSessionStore
    store1 = app.session_store
    store2 = DbSessionStore(ttl_seconds=app.config["SESSION_TTL_SECONDS"])
    sid = "fedcba9876543210fedcba9876543210"

    store1.put(sid, "shared_key", "hello_from_1")
    assert store2.get(sid, "shared_key") == "hello_from_1"

    store2.put(sid, "shared_key_2", "hello_from_2")
    assert store1.get(sid, "shared_key_2") == "hello_from_2"
    store1.clear(sid)


# ── 23. Topic Pruning & Preview Rendering Tests ──────────────────────────────

def test_get_effective_syllabus_prunes_unselected_unit_topics():
    """Topics of unselected units are excluded from get_effective_syllabus and selected_topic_indexes."""
    from flask_app.utils import get_effective_syllabus

    raw_syllabus = {
        "subject": "Computer Science",
        "units": [
            {"name": "Unit 0", "topics": ["Topic 0.0", "Topic 0.1"]},
            {"name": "Unit 1", "topics": ["Topic 1.0", "Topic 1.1"]},
            {"name": "Unit 2", "topics": ["Topic 2.0", "Topic 2.1"]},
        ],
        "topics": ["Topic 0.0", "Topic 0.1", "Topic 1.0", "Topic 1.1", "Topic 2.0", "Topic 2.1"],
    }

    # Unit 1 is unselected, but raw selected_topics contains entries for unit 1
    selected_units = [0, 2]
    selected_topics = {"0": [0], "1": [0, 1], "2": [1]}

    res = get_effective_syllabus(raw_syllabus, selected_units, selected_topics)

    # Unit 1 is excluded from units and selected_topic_indexes
    assert len(res["units"]) == 2
    assert [u["name"] for u in res["units"]] == ["Unit 0", "Unit 2"]
    assert "1" not in res["selected_topic_indexes"]
    assert res["selected_topic_indexes"] == {"0": [0], "2": [1]}
    assert res["topics"] == ["Topic 0.0", "Topic 2.1"]


def test_get_effective_syllabus_string_and_int_keys_work():
    """prune_selected_topics accepts both integer and string keys."""
    from flask_app.utils import get_effective_syllabus

    raw_syllabus = {
        "subject": "CS",
        "units": [
            {"name": "Unit 0", "topics": ["T0"]},
            {"name": "Unit 1", "topics": ["T1"]},
        ],
    }

    # Integer keys
    res_int = get_effective_syllabus(raw_syllabus, selected_units=[0], selected_topics={0: [0], 1: [0]})
    assert res_int["selected_topic_indexes"] == {"0": [0]}

    # String keys
    res_str = get_effective_syllabus(raw_syllabus, selected_units=[0], selected_topics={"0": ["0"], "1": ["0"]})
    assert res_str["selected_topic_indexes"] == {"0": [0]}


def test_preview_render_unselected_unit_topics_unchecked_and_disabled(client, app):
    """Preview render shows topics of unselected units as unchecked, disabled, and dimmed."""
    sid = "a1b2c3d4e5f60718293a4b5c6d7e8f90"
    raw_syllabus = {
        "subject": "Operating Systems",
        "units": [
            {"name": "Process Management", "topics": ["Scheduling", "Threads"]},
            {"name": "Memory Management", "topics": ["Paging", "Segmentation"]},
        ],
        "topics": ["Scheduling", "Threads", "Paging", "Segmentation"],
        "learning_objectives": [],
    }

    app.session_store.put(sid, "syllabus", raw_syllabus)
    # Unit 1 is unselected
    app.session_store.put(sid, "selected_units", [0])
    app.session_store.put(sid, "selected_topics", {"0": [0, 1], "1": [0, 1]})

    with client.session_transaction() as sess:
        sess["sid"] = sid

    r = client.get("/upload/preview")
    assert r.status_code == 200
    html = r.text

    # Unit 0 is selected: container not dimmed, checkboxes checked and not disabled
    assert 'id="topics-container-0" class="topics-indent"' in html or 'id="topics-container-0" class="topics-indent "' in html
    assert 'value="0_0" class="topic-select-checkbox topic-unit-0" checked' in html

    # Unit 1 is unselected: container is dimmed, checkboxes not checked and disabled
    assert 'id="topics-container-1" class="topics-indent dimmed"' in html
    assert 'value="1_0" class="topic-select-checkbox topic-unit-1"  disabled' in html or \
           'value="1_0" class="topic-select-checkbox topic-unit-1"   disabled' in html or \
           ('value="1_0"' in html and 'disabled' in html and 'value="1_0" class="topic-select-checkbox topic-unit-1" checked' not in html)


def test_selected_unit_keeps_chosen_topics(client, app):
    """Submitting and retrieving selected unit keeps only its chosen topics."""
    _setup_blueprint_session(client)
    with client.session_transaction() as sess:
        sid = sess["sid"]

    # Submit only topic 1 of unit 0
    r = client.post(
        "/upload/select-units",
        data={
            "selected_units": ["0"],
            "selected_topics": ["0_1"],
            "topics_submitted": "1",
        },
    )
    assert r.status_code == 302

    stored_topics = app.session_store.get(sid, "selected_topics")
    assert stored_topics == {"0": [1]}

    from flask_app.utils import get_effective_syllabus
    syllabus = app.session_store.get(sid, "syllabus")
    eff = get_effective_syllabus(syllabus, [0], stored_topics)
    assert len(eff["units"][0]["topics"]) == 1
    assert eff["units"][0]["topics"][0] == syllabus["units"][0]["topics"][1]


def test_blueprint_page_renders_stepper_buttons(client):
    """Rendered blueprint page contains the +/- stepper buttons, numeric inputmode, and section-count input."""
    _setup_blueprint_session(client)
    r = client.get("/blueprint")
    assert r.status_code == 200
    html = r.get_data(as_text=True)

    assert 'id="sec-count-dec"' in html
    assert 'id="sec-count-inc"' in html
    assert 'id="section-count"' in html
    assert 'inputmode="numeric"' in html
    assert 'stepSectionCount(-1)' in html
    assert 'stepSectionCount(1)' in html
    # Assert +/- button labels/text are rendered
    assert ">-</button>" in html or ">−</button>" in html
    assert ">+</button>" in html


def test_server_rejects_section_counts_outside_1_to_30_and_mismatch(client):
    """Server rejects section counts outside 1-30 (e.g. 0, 31) and count/rows mismatch."""
    from backend.app.ai.services.blueprint_engine import validate_blueprint

    base_sec = {
        "name": "Section 1",
        "question_type": "SHORT_ANSWER",
        "required_question_count": 2,
        "marks_per_question": 5,
        "difficulty": "EASY",
        "bloom_level": "REMEMBER",
        "internal_choice": False,
        "choice_pair_count": 0,
    }
    base_bp = {
        "subject": "CS",
        "total_marks": 10,
        "number_of_sections": 1,
        "sections": [base_sec],
    }

    # 1. Reject count 0
    bp_0 = dict(base_bp, number_of_sections=0, sections=[])
    res_0 = validate_blueprint(bp_0)
    assert not res_0.is_valid
    assert any("greater than zero" in e.lower() for e in res_0.errors)

    # 2. Reject count 31
    secs_31 = [
        dict(base_sec, name=f"Section {i}", required_question_count=1, marks_per_question=1)
        for i in range(1, 32)
    ]
    bp_31 = dict(base_bp, total_marks=31, number_of_sections=31, sections=secs_31)
    res_31 = validate_blueprint(bp_31)
    assert not res_31.is_valid
    assert any("cannot exceed 30" in e.lower() or "more than 30" in e.lower() for e in res_31.errors)

    # 3. Reject > 30 sections even when number_of_sections is absent
    bp_no_num_31 = dict(base_bp, total_marks=31, number_of_sections=None, sections=secs_31)
    res_no_num_31 = validate_blueprint(bp_no_num_31)
    assert not res_no_num_31.is_valid
    assert any("more than 30" in e.lower() for e in res_no_num_31.errors)

    # 4. Reject 0 sections even when number_of_sections is absent
    bp_no_num_0 = dict(base_bp, number_of_sections=None, sections=[])
    res_no_num_0 = validate_blueprint(bp_no_num_0)
    assert not res_no_num_0.is_valid
    assert any("at least one section" in e.lower() for e in res_no_num_0.errors)

    # 5. Reject count / rows mismatch
    bp_mismatch = dict(base_bp, number_of_sections=3, sections=[base_sec])  # 3 vs 1
    res_mismatch = validate_blueprint(bp_mismatch)
    assert not res_mismatch.is_valid
    assert any("does not match" in e.lower() for e in res_mismatch.errors)

    # 6. Verify via /blueprint/validate route as well
    _setup_blueprint_session(client)
    for bp_payload in [bp_0, bp_31, bp_mismatch]:
        r = client.post("/blueprint/validate", json={"blueprint": bp_payload})
        assert r.status_code == 200
        data = r.get_json()
        assert data["is_valid"] is False
        assert len(data["errors"]) > 0


def test_localdatetime_filter(app):
    """Test that localdatetime converts UTC timestamps to Indian Standard Time (Asia/Kolkata)."""
    from datetime import datetime, timezone
    filter_fn = app.jinja_env.filters["localdatetime"]

    # 2026-10-04 21:08:00 UTC corresponds to 2026-10-05 02:38:00 IST
    utc_dt = datetime(2026, 10, 4, 21, 8, 0, tzinfo=timezone.utc)
    res = filter_fn(utc_dt)
    assert "05 Oct 2026, 02:38 AM" in res

    # Naive datetime from database (assumed UTC)
    naive_dt = datetime(2026, 10, 4, 21, 8, 0)
    res_naive = filter_fn(naive_dt)
    assert "05 Oct 2026, 02:38 AM" in res_naive

    # None returns dash
    assert filter_fn(None) == "—"
















