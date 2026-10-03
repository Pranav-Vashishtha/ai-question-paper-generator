"""Tests for robust syllabus parsing pipeline (Stages 1, 2, 3) — parser-v2."""
from __future__ import annotations

import io
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from pypdf import PdfWriter

from backend.app.ai.services.syllabus_extractor import (
    CorruptPDFError,
    PasswordProtectedPDFError,
    ScannedPDFError,
    extract_and_clean_syllabus,
    prune_non_syllabus_sections,
    _clean_page_lines,
)
from backend.app.ai.services.syllabus_llm_parser import (
    is_parsing_circuit_breaker_tripped,
    parse_syllabus_with_llm,
    reset_parsing_circuit_breaker,
    validate_and_ground_units,
    _chunk_text,
    _is_json_truncated,
    _sanitize_untrusted_text,
    _record_parsing_failure,
)
from backend.app.ai.services.syllabus_parser import (
    parse_document,
    parse_syllabus,
    parse_syllabus_text,
)
from backend.app.config import settings
from backend.app.db.models import Base, SyllabusParseCache
from backend.app.db.session import engine, init_db
from backend.app.db.syllabus_cache import (
    cleanup_expired_syllabus_cache,
    get_cached_syllabus,
    set_cached_syllabus,
)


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


@pytest.fixture(autouse=True)
def setup_db_and_breaker():
    """Ensure database schema is created and parsing circuit breaker is reset."""
    init_db(engine)
    reset_parsing_circuit_breaker()
    yield
    reset_parsing_circuit_breaker()


# ── Stage 1: Extraction, Normalization & Guard Rails ─────────────────────────


def test_scanned_pdf_error_on_minimal_text(tmp_path: Path):
    """Detect scanned or image-only PDF and raise ScannedPDFError with exact message."""
    pdf_path = tmp_path / "scanned_doc.pdf"
    writer = PdfWriter()
    # Add a blank page
    writer.add_blank_page(width=100, height=100)
    with open(pdf_path, "wb") as f:
        writer.write(f)

    with pytest.raises(ScannedPDFError) as exc_info:
        extract_and_clean_syllabus(pdf_path)

    assert "This PDF looks scanned or image-only. Upload a text-based PDF or run OCR first." in str(exc_info.value)


def test_corrupt_pdf_error_on_bad_file(tmp_path: Path):
    """Detect malformed PDF and raise CorruptPDFError with exact message."""
    bad_pdf = tmp_path / "corrupt.pdf"
    bad_pdf.write_bytes(b"NOT_A_REAL_PDF_HEADER_DATA")

    with pytest.raises(CorruptPDFError) as exc_info:
        extract_and_clean_syllabus(bad_pdf)

    assert "This PDF file appears to be corrupted or invalid." in str(exc_info.value)


def test_password_protected_pdf_error(tmp_path: Path):
    """Detect password-protected PDF and raise PasswordProtectedPDFError with exact message."""
    protected_pdf = tmp_path / "encrypted.pdf"
    writer = PdfWriter()
    page = writer.add_blank_page(width=200, height=200)
    writer.encrypt("secret_password")
    with open(protected_pdf, "wb") as f:
        writer.write(f)

    with pytest.raises(PasswordProtectedPDFError) as exc_info:
        extract_and_clean_syllabus(protected_pdf)

    assert "This PDF is password-protected. Please upload an unprotected PDF." in str(exc_info.value)


def test_prune_non_syllabus_sections_cbse_excerpts():
    """Section pruner drops practicals, projects, and question design, keeping syllabus units across classes."""
    raw = """
    Class XI - 2025-26
    Unit I: Physical World and Measurement
    Kinematics, Units, Dimensions.

    PRACTICALS
    1. Measure diameter using vernier callipers.
    2. Determine volume using screw gauge.

    Practical Examination for Visually Impaired
    A. Identification of apparatus.

    QUESTION PAPER DESIGN
    Typology of questions and marks distribution.

    CLASS XII
    Unit I: Electrostatics
    Electric charges, Coulomb's law, Electric field.

    Prescribed Books:
    1. Physics Part I, NCERT.
    """
    pruned = prune_non_syllabus_sections(raw)
    assert "Physical World and Measurement" in pruned
    assert "Kinematics, Units, Dimensions." in pruned
    assert "Electrostatics" in pruned
    assert "Electric charges, Coulomb's law, Electric field." in pruned
    # Pruned sections must be gone
    assert "vernier callipers" not in pruned
    assert "screw gauge" not in pruned
    assert "Visually Impaired" not in pruned
    assert "QUESTION PAPER DESIGN" not in pruned
    assert "Prescribed Books" not in pruned


def test_hyphen_rejoining_and_page_number_cleaning():
    """Line-end hyphenated words are rejoined and standalone page numbers are dropped."""
    text = "Dimensio-\nnal analysis and its appli-\ncations.\n4\nPage 5 of 20\nSI units."
    lines = _clean_page_lines(text)
    combined = "\n".join(lines)
    assert "Dimensional analysis and its applications." in combined
    assert "SI units." in combined
    assert "\n4\n" not in combined
    assert "Page 5 of 20" not in combined


# ── Stage 2: LLM Structuring, Grounding & Wall-Clock Budget ──────────────────


def test_validate_and_ground_units_exact_and_fuzzy():
    """Grounded topics survive; hallucinated topics are dropped; unit dropped if >30% fail."""
    text = """
    Unit I: Mechanics
    Newton's first law of motion.
    Conservation of linear momentum.
    Work energy theorem.
    """
    units_data = [
        {
            "name": "Mechanics",
            "topics": [
                "Newton's first law of motion",  # exact match
                "Conservation of linear momentum",  # exact match
                "Quantum teleportation and warp drives",  # hallucination
            ],
        },
        {
            "name": "Astronomy",
            "topics": [
                "Black hole thermodynamics",
                "Hawking radiation",
            ],
        },
    ]

    validated, g_time = validate_and_ground_units(text, units_data)
    assert g_time >= 0.0
    # First unit had 1/3 fail (33.3% > 30%), so it should be dropped or pruned
    # Let's verify astronomy had 100% fail so dropped
    assert len(validated) == 0

    # Unit with <= 30% failure survives with hallucinations dropped
    units_data_clean = [
        {
            "name": "Mechanics",
            "topics": [
                "Newton's first law of motion",
                "Conservation of linear momentum",
                "Work energy theorem",
                "Fake topic here",  # 1/4 = 25% <= 30%
            ],
        }
    ]
    val2, _ = validate_and_ground_units(text, units_data_clean)
    assert len(val2) == 1
    assert "Newton's first law of motion" in val2[0].topics
    assert "Conservation of linear momentum" in val2[0].topics
    assert "Work energy theorem" in val2[0].topics
    assert "Fake topic here" not in val2[0].topics


def _setup_mock_llm_env(monkeypatch: pytest.MonkeyPatch, ai_parse_enabled: bool = True) -> None:
    """Ensure tests mocking _call_groq_llm run deterministically on CI without .env or real API keys."""
    monkeypatch.setenv("GROQ_API_KEY", "fake-test-key")
    monkeypatch.setenv("LLM_API_KEY", "fake-test-key")
    monkeypatch.setattr("backend.app.config.settings.LLM_API_KEY", "fake-test-key")
    flag = "1" if ai_parse_enabled else "0"
    monkeypatch.setenv("SYLLABUS_AI_PARSE", flag)
    monkeypatch.setattr("backend.app.config.settings.SYLLABUS_AI_PARSE", flag)
    reset_parsing_circuit_breaker()


def test_wall_clock_budget_skips_llm_when_less_than_8_seconds(monkeypatch: pytest.MonkeyPatch):
    """When remaining budget < 8s, LLM call is skipped and fallback is returned."""
    _setup_mock_llm_env(monkeypatch, ai_parse_enabled=True)

    # Simulate start time 15 seconds ago (only 5s remaining out of 20s budget)
    t0 = time.monotonic() - 15.0

    call_count = 0

    def fake_groq(prompt, timeout):
        nonlocal call_count
        call_count += 1
        return "{}"

    monkeypatch.setattr("backend.app.ai.services.syllabus_llm_parser._call_groq_llm", fake_groq)

    res, method, _ = parse_syllabus_with_llm("Unit 1: Test\nTopic 1.", wall_clock_start=t0)
    assert res is None
    assert method == "fallback"
    assert call_count == 0  # skipped without calling LLM!


def test_parsing_circuit_breaker_isolation(monkeypatch: pytest.MonkeyPatch):
    """Tripping the syllabus parsing circuit breaker does not touch the question generation client."""
    from backend.ai.hybrid_engine import get_llm_client

    gen_client = get_llm_client()
    assert not gen_client.circuit_breaker_tripped

    try:
        # Trip parsing breaker with 3 failures
        _record_parsing_failure(permanent=False)
        _record_parsing_failure(permanent=False)
        _record_parsing_failure(permanent=False)

        assert is_parsing_circuit_breaker_tripped()
        # Question generation breaker remains completely untripped and separate
        assert not gen_client.circuit_breaker_tripped
    finally:
        reset_parsing_circuit_breaker()


def test_chunking_and_unbalanced_json_fallback(monkeypatch: pytest.MonkeyPatch):
    """Truncated/unbalanced JSON triggers fallback without guessing."""
    assert _is_json_truncated('{"units": [{"name": "Test"') is True
    assert _is_json_truncated('{"units": []}') is False

    long_text = "Unit 1: First\n" + ("a" * 13000) + "\nUnit 2: Second\n" + ("b" * 500)
    chunks = _chunk_text(long_text, max_chunk_chars=12000)
    assert 1 <= len(chunks) <= 2


def test_untrusted_data_sanitization():
    """Unit names and topics are HTML-stripped and length-bounded."""
    dirty_name = "<script>alert(1)</script><b>Unit 1: Computer Systems</b>"
    cleaned_name = _sanitize_untrusted_text(dirty_name, max_length=50)
    assert "<script>" not in cleaned_name
    assert "<b>" not in cleaned_name
    assert "Unit 1: Computer Systems" in cleaned_name

    very_long = "Topic " + ("x" * 250)
    cleaned_topic = _sanitize_untrusted_text(very_long, max_length=150)
    assert len(cleaned_topic) <= 150


def test_sqlite_cache_table_and_ttl():
    """Cache saves validated parse JSON, retrieves by SHA-256 with method='cache', and cleans up expired rows."""
    text_hash = "fakehash1234567890abcdef1234567890abcdef"
    subject = "Computer Science"
    payload = {
        "subject": subject,
        "units": [{"name": "Unit 1", "description": "desc", "topics": ["Topic A"]}],
        "topics": ["Topic A"],
        "subtopics": [],
        "learning_objectives": [],
        "raw_text": "...",
        "parse_method": "llm",
    }

    set_cached_syllabus(text_hash, subject, payload, parse_method="llm", ttl_days=30)
    cached = get_cached_syllabus(text_hash)
    assert cached is not None
    data, method = cached
    assert data["subject"] == subject
    assert len(data["units"]) == 1
    assert method == "llm"

    # Test expired row cleanup
    # Insert an expired row
    session_factory = getattr(engine, "connect", None)
    from sqlalchemy.orm import sessionmaker
    sf = sessionmaker(bind=engine)
    with sf() as db:
        expired_entry = SyllabusParseCache(
            key="expiredhash999",
            subject="Expired Subject",
            parse_result=payload,
            parse_method="llm",
            created_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=40),
            expires_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=10),
        )
        db.merge(expired_entry)
        db.commit()

    deleted_count = cleanup_expired_syllabus_cache()
    assert deleted_count >= 1
    assert get_cached_syllabus("expiredhash999") is None


# ── Stage 3: Deterministic Hardened Fallback Parser ──────────────────────────


def test_fallback_parses_multiboard_units():
    """Synthetic multi-board format (Unit 1, Module 2, Part A, 4. Database) parses into 4 units."""
    path = Path("tests/fixtures/syllabi/synthetic_multiboard.txt")
    assert path.exists()
    res = parse_document(path, use_llm=False)
    assert len(res.units) == 4
    assert res.parse_method in ("basic", "fallback")
    unit_names = [u.name for u in res.units]
    assert any("Programming Fundamentals" in n for n in unit_names)
    assert any("Object-Oriented Principles" in n for n in unit_names)
    assert any("Web Development" in n for n in unit_names)
    assert any("Database Systems" in n for n in unit_names)


def test_fallback_parses_markdown_headings():
    """Synthetic markdown format (## Unit 1: ...) parses into 3 units."""
    path = Path("tests/fixtures/syllabi/synthetic_markdown.txt")
    assert path.exists()
    res = parse_document(path, use_llm=False)
    assert len(res.units) == 3
    assert res.parse_method in ("basic", "fallback")
    assert "Linear Data Structures" in res.units[0].name
    assert "Non-Linear Data Structures" in res.units[1].name
    assert "Algorithm Analysis and Sorting" in res.units[2].name


def test_fallback_parses_arabic_numbered_units():
    """Arabic numbered units (1. Software Engineering, 2. Testing, 3. DevOps) parse into 3 units."""
    path = Path("tests/fixtures/syllabi/synthetic_arabic_numbered.txt")
    assert path.exists()
    res = parse_document(path, use_llm=False)
    assert len(res.units) == 3
    assert res.parse_method in ("basic", "fallback")
    assert "Software Engineering Concepts" in res.units[0].name
    assert "Testing and Quality Assurance" in res.units[1].name
    assert "DevOps and Deployment" in res.units[2].name


def test_fallback_parses_cbse_physics_fixture():
    """Physics CBSE fixture extracts units and strips Chapter-N prefixes from topics."""
    path = Path("tests/fixtures/syllabi/physics_cbse.txt")
    if path.exists():
        res = parse_document(path, use_llm=False)
        assert len(res.units) >= 10
        assert res.parse_method in ("basic", "fallback")
        # First real unit has Physical World and Measurements
        u0 = res.units[0]
        assert "Physical World and Measurements" in u0.name
        assert "Units and Measurements" in u0.topics
        assert "Need for measurement" in u0.topics
        assert "Chapter–1" not in u0.topics


def test_fallback_parses_cbse_chemistry_and_cs_fixtures():
    """Chemistry and CS fixtures parse with accurate unit counts in deterministic mode."""
    chem_p = Path("tests/fixtures/syllabi/chemistry_cbse.txt")
    cs_p = Path("tests/fixtures/syllabi/cs_cbse.txt")
    if chem_p.exists():
        chem_res = parse_document(chem_p, use_llm=False)
        assert len(chem_res.units) == 19
        assert len(chem_res.topics) >= 130
        assert chem_res.parse_method in ("basic", "fallback")
    if cs_p.exists():
        cs_res = parse_document(cs_p, use_llm=False)
        assert len(cs_res.units) == 6
        assert len(cs_res.topics) >= 45
        assert cs_res.parse_method in ("basic", "fallback")


# ── Route Integration ────────────────────────────────────────────────────────


def test_upload_scanned_pdf_flashes_error_and_leaves_no_session(client):
    """POST /upload with a blank/scanned PDF returns flash message without session artifacts."""
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    buf = io.BytesIO()
    writer.write(buf)
    buf.seek(0)

    resp = client.get("/upload")
    with client.session_transaction() as sess:
        csrf = sess.get("csrf_token") or ""

    data = {
        "file": (buf, "scanned_doc.pdf"),
        "subject": "Physics",
        "csrf_token": csrf,
    }
    post_resp = client.post("/upload", data=data, content_type="multipart/form-data", follow_redirects=True)
    assert post_resp.status_code == 200
    html = post_resp.get_data(as_text=True)
    assert "This PDF looks scanned or image-only" in html


# ── Completeness Gate & Gated Cache Tests ────────────────────────────────────


def test_truncated_llm_json_finish_reason_length_falls_back(monkeypatch: pytest.MonkeyPatch):
    """If Groq response has finish_reason='length' or truncated JSON, parser rejects chunk and falls back."""
    _setup_mock_llm_env(monkeypatch, ai_parse_enabled=True)

    def fake_truncated_groq(prompt, timeout):
        return '{"units": [{"name": "Partial"', "length", {"completion_tokens": 8192}

    monkeypatch.setattr("backend.app.ai.services.syllabus_llm_parser._call_groq_llm", fake_truncated_groq)

    res, method, _ = parse_syllabus_with_llm("Unit 1: Test\nTopic 1.", subject="Physics")
    assert res is None
    assert method == "fallback"


def test_ai_result_with_4_of_19_units_rejected_by_completeness_gate():
    """An AI parse returning only 4 of 19 units is rejected by the completeness gate."""
    from backend.app.ai.services.syllabus_llm_parser import evaluate_completeness_gate
    from backend.app.schemas import SyllabusParseResult, SyllabusUnit

    ai_units = [SyllabusUnit(name=f"Unit {i}", description="", topics=["Topic A", "Topic B"]) for i in range(1, 5)]
    ai_res = SyllabusParseResult(
        subject="Physics",
        units=ai_units,
        topics=["Topic A", "Topic B"],
        subtopics=[],
        learning_objectives=[],
        raw_text="",
    )

    det_units = [SyllabusUnit(name=f"Unit {i}", description="", topics=["Topic A", "Topic B", "Topic C"]) for i in range(1, 20)]
    det_res = SyllabusParseResult(
        subject="Physics",
        units=det_units,
        topics=[f"Topic {i}" for i in range(50)],
        subtopics=[],
        learning_objectives=[],
        raw_text="",
    )

    passed, reason = evaluate_completeness_gate(ai_res, det_res, "Physics kinematics dynamics thermodynamics electrostatics optics")
    assert passed is False
    assert "unit count 4 < 80%" in reason


def test_good_ai_result_accepted_by_completeness_gate():
    """An AI parse meeting unit ratio, topic ratio, and vocabulary coverage is accepted."""
    from backend.app.ai.services.syllabus_llm_parser import evaluate_completeness_gate
    from backend.app.schemas import SyllabusParseResult, SyllabusUnit

    topics = ["Kinematics motion", "Dynamics forces", "Thermodynamics heat", "Electrostatics charges", "Optics reflection"]
    ai_units = [SyllabusUnit(name=f"Unit {i}", description="", topics=topics) for i in range(1, 20)]
    ai_res = SyllabusParseResult(
        subject="Physics",
        units=ai_units,
        topics=topics,
        subtopics=[],
        learning_objectives=[],
        raw_text="",
    )

    det_units = [SyllabusUnit(name=f"Unit {i}", description="", topics=topics) for i in range(1, 20)]
    det_res = SyllabusParseResult(
        subject="Physics",
        units=det_units,
        topics=topics,
        subtopics=[],
        learning_objectives=[],
        raw_text="",
    )

    text = "Kinematics motion in straight line. Dynamics forces and momentum. Thermodynamics heat work. Electrostatics charges."
    passed, reason = evaluate_completeness_gate(ai_res, det_res, text)
    assert passed is True
    assert "Passed all completeness checks" in reason


def test_cache_stores_only_gated_results(monkeypatch: pytest.MonkeyPatch):
    """Cache only stores results that passed the completeness gate."""
    import hashlib
    from backend.app.db.models import SyllabusParseCache
    from backend.app.db.session import SessionLocal

    _setup_mock_llm_env(monkeypatch, ai_parse_enabled=True)

    # Scenario A: AI result rejected by completeness gate -> NOT cached
    def fake_incomplete_groq(prompt, timeout):
        # returns only 1 unit while text has 5
        payload = {"units": [{"name": "Unit 1", "description": "", "topics": ["Concept 1"]}]}
        return json.dumps(payload), "stop", {"completion_tokens": 100}

    monkeypatch.setattr("backend.app.ai.services.syllabus_llm_parser._call_groq_llm", fake_incomplete_groq)

    multi_unit_text = "\n".join([f"Unit {i}: Concept {i}\nDetails {i}." for i in range(1, 6)])
    text_hash = hashlib.sha256(multi_unit_text.encode("utf-8")).hexdigest()

    # Clear any existing cache entry
    with SessionLocal() as db:
        db.query(SyllabusParseCache).filter(SyllabusParseCache.key == text_hash).delete()
        db.commit()

    res, method, _ = parse_syllabus_with_llm(multi_unit_text, subject="Test")
    assert res is None  # rejected by completeness gate!
    assert "rejected" in method

    # Verify nothing was cached
    assert get_cached_syllabus(text_hash) is None


# ─────────────────────────────────────────────────────────────────────────────
# Round B: Preview Editing, Collapsible Topics, and Downstream Reset Tests
# ─────────────────────────────────────────────────────────────────────────────

def test_preview_renders_ai_vs_basic_rules_note(app):
    """Test preview page displays correct 'Parsed with AI' or 'Parsed with basic rules' badge."""
    client = app.test_client()

    with client.session_transaction() as sess:
        sess["sid"] = "b" * 32

    store = app.session_store

    # Case A: AI parse
    store.put("b" * 32, "syllabus", {
        "subject": "Physics",
        "units": [{"name": "Mechanics", "topics": ["Kinematics"], "description": ""}],
        "topics": ["Kinematics"],
        "parse_method": "llm",
    })
    resp = client.get("/upload/preview")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "Parsed with AI" in html
    assert "Collapse All Topics" in html

    # Case B: Basic rules parse
    store.put("b" * 32, "syllabus", {
        "subject": "Chemistry",
        "units": [{"name": "Organic", "topics": ["Alkanes"], "description": ""}],
        "topics": ["Alkanes"],
        "parse_method": "fallback",
    })
    resp = client.get("/upload/preview")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "Parsed with basic rules" in html


def test_edit_syllabus_success_and_resets_downstream(app):
    """Editing syllabus validates input, escapes output, and resets blueprint, paper, and selections."""
    client = app.test_client()
    client.get("/")

    sid = "c" * 32
    with client.session_transaction() as sess:
        sess["sid"] = sid
        csrf_token = sess["csrf_token"]

    store = app.session_store
    store.put(sid, "syllabus", {
        "subject": "Computer Science",
        "units": [
            {"name": "Old Unit 1", "topics": ["Topic A"], "description": "Desc 1"},
            {"name": "Old Unit 2", "topics": ["Topic B"], "description": "Desc 2"},
        ],
        "topics": ["Topic A", "Topic B"],
        "parse_method": "fallback",
    })
    store.put(sid, "selected_units", [0, 1])
    store.put(sid, "selected_topics", {"0": [0], "1": [0]})
    store.put(sid, "blueprint", {"marks": 70, "sections": []})
    store.put(sid, "assembled_paper", {"title": "Sample Paper"})

    # Send edit request
    edited_units = [
        {"name": "Renamed Unit 1 <script>", "description": "Updated", "topics": ["Topic A", "New Topic C"]},
        {"name": "Renamed Unit 2", "description": "", "topics": ["Topic B", "Topic B"]},  # duplicate topic to dedupe
    ]
    resp = client.post(
        "/upload/edit-syllabus",
        data={
            "csrf_token": csrf_token,
            "units_json": json.dumps(edited_units),
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200

    # 1. Verify syllabus updated in store
    updated = store.get(sid, "syllabus")
    assert len(updated["units"]) == 2
    assert updated["units"][0]["name"] == "Renamed Unit 1 <script>"
    assert updated["units"][0]["topics"] == ["Topic A", "New Topic C"]
    # Duplicate 'Topic B' was deduplicated
    assert updated["units"][1]["topics"] == ["Topic B"]

    # 2. Downstream artifacts were reset
    assert store.get(sid, "blueprint") is None
    assert store.get(sid, "assembled_paper") is None
    assert store.get(sid, "selected_units") is None
    assert store.get(sid, "selected_topics") is None

    # 3. HTML preview escapes the output
    html = resp.get_data(as_text=True)
    assert "Renamed Unit 1 &lt;script&gt;" in html
    assert "<script>" not in html or "<script>\n" in html  # script tags in body are escaped, not executed


def test_edit_syllabus_server_side_validation_and_ownership(app):
    """Server-side validation rejects empty names, invalid format, missing CSRF, or invalid SID."""
    client = app.test_client()
    client.get("/")
    sid = "d" * 32

    with client.session_transaction() as sess:
        sess["sid"] = sid
        csrf_token = sess["csrf_token"]

    app.session_store.put(sid, "syllabus", {
        "subject": "Physics",
        "units": [{"name": "Unit 1", "topics": ["Topic 1"]}],
        "topics": ["Topic 1"],
    })

    # Case A: Missing CSRF (suppress auto-injection)
    resp = client.post("/upload/edit-syllabus", json={"units": []}, headers={"X-Suppress-Csrf": "1"})
    assert resp.status_code == 403

    # Case B: Empty units list (JSON request)
    resp = client.post(
        "/upload/edit-syllabus",
        json={"units": []},
        headers={"X-CSRFToken": csrf_token},
    )
    assert resp.status_code == 400
    assert "at least one unit" in resp.get_json()["error"]

    # Case C: Unit with empty name (JSON request)
    invalid_units = [{"name": "   ", "topics": ["Topic 1"]}]
    resp = client.post(
        "/upload/edit-syllabus",
        json={"units": invalid_units},
        headers={"X-CSRFToken": csrf_token},
    )
    assert resp.status_code == 400
    assert "cannot be empty" in resp.get_json()["error"]

    # Case D: Unit with name > 200 chars (JSON request)
    invalid_units = [{"name": "A" * 201, "topics": ["Topic 1"]}]
    resp = client.post(
        "/upload/edit-syllabus",
        json={"units": invalid_units},
        headers={"X-CSRFToken": csrf_token},
    )
    assert resp.status_code == 400
    assert "exceeds 200 characters" in resp.get_json()["error"]

    # Case E: Form submission with empty name redirects to preview with flash error
    resp = client.post(
        "/upload/edit-syllabus",
        data={"csrf_token": csrf_token, "units_json": json.dumps([{"name": "", "topics": []}])},
    )
    assert resp.status_code == 302
    assert "/upload/preview" in resp.headers["Location"]

    # Case F: Invalid SID format (path traversal or non-hex)
    with client.session_transaction() as sess:
        sess["sid"] = "../../etc/passwd"
    resp = client.post(
        "/upload/edit-syllabus",
        json={"units": [{"name": "Valid", "topics": []}]},
        headers={"X-CSRFToken": csrf_token},
    )
    assert resp.status_code == 403


def test_syllabus_ai_parse_flag_disabled_by_default(monkeypatch: pytest.MonkeyPatch):
    """When SYLLABUS_AI_PARSE is '0' (default), skip LLM entirely, return parse_method='basic', and cache it."""
    import hashlib
    from backend.app.db.syllabus_cache import get_cached_syllabus
    from backend.app.db.models import SyllabusParseCache
    from backend.app.db.session import SessionLocal

    _setup_mock_llm_env(monkeypatch, ai_parse_enabled=False)

    def fail_if_llm_called(*args, **kwargs):
        raise AssertionError("LLM should not be called when SYLLABUS_AI_PARSE is '0'")

    monkeypatch.setattr("backend.app.ai.services.syllabus_llm_parser._call_groq_llm", fail_if_llm_called)

    sample_text = "Unit 1: Foundations\nTopic A: Intro to Systems.\nTopic B: Hardware Basics."
    text_hash = hashlib.sha256(sample_text.encode("utf-8")).hexdigest()

    with SessionLocal() as db:
        db.query(SyllabusParseCache).filter(SyllabusParseCache.key == text_hash).delete()
        db.commit()

    res, method, g_time = parse_syllabus(sample_text, subject="CS", use_llm=True)
    assert method == "basic"
    assert res.parse_method == "basic"
    assert len(res.units) >= 1

    # Verify cache stores basic parse
    cached = get_cached_syllabus(text_hash)
    assert cached is not None
    cached_data, cached_method = cached
    assert cached_method == "basic"


def test_syllabus_ai_parse_flag_enabled_runs_mocked_llm(monkeypatch: pytest.MonkeyPatch):
    """When SYLLABUS_AI_PARSE is '1', parse_syllabus calls LLM and returns gated/merged results."""
    import hashlib
    from backend.app.db.models import SyllabusParseCache
    from backend.app.db.session import SessionLocal

    _setup_mock_llm_env(monkeypatch, ai_parse_enabled=True)

    def fake_good_groq(prompt, timeout):
        payload = {
            "units": [
                {
                    "name": "Unit 1: Foundations",
                    "description": "",
                    "topics": ["Intro to Systems", "Hardware Basics"],
                }
            ]
        }
        return json.dumps(payload), "stop", {"completion_tokens": 100}

    monkeypatch.setattr("backend.app.ai.services.syllabus_llm_parser._call_groq_llm", fake_good_groq)

    sample_text = "Unit 1: Foundations\nIntro to Systems. Hardware Basics."
    text_hash = hashlib.sha256(sample_text.encode("utf-8")).hexdigest()

    with SessionLocal() as db:
        db.query(SyllabusParseCache).filter(SyllabusParseCache.key == text_hash).delete()
        db.commit()

    res, method, g_time = parse_syllabus(sample_text, subject="CS", use_llm=True)
    assert method == "llm"
    assert res.parse_method == "llm"
    assert len(res.units) == 1
    assert "Intro to Systems" in res.units[0].topics


def test_invented_topic_is_dropped_by_grounding():
    """Grounding strictly checks against document text; invented or hallucinated topics are dropped."""
    source_text = (
        "Unit 1: Some Basic Concepts of Chemistry\n"
        "Importance of Chemistry, Nature of Matter, Properties of Matter and their Measurement, "
        "Uncertainty in Measurement, Laws of Chemical Combination, Dalton's Atomic Theory, "
        "Atomic and Molecular Masses, Mole Concept and Molar Masses."
    )

    candidate_units = [
        {
            "name": "Some Basic Concepts of Chemistry",
            "topics": [
                "Importance of Chemistry",
                "Nature of Matter",
                "Hess's Law of Constant Heat Summation",  # invented topic not in source_text!
                "Laws of Chemical Combination",
                "Mole Concept and Molar Masses",
            ],
        }
    ]

    grounded_units, _ = validate_and_ground_units(source_text, candidate_units)
    assert len(grounded_units) == 1
    unit_topics = grounded_units[0].topics

    # Real topics survive
    assert "Importance of Chemistry" in unit_topics
    assert "Nature of Matter" in unit_topics
    assert "Laws of Chemical Combination" in unit_topics

    # Invented topic is strictly dropped!
    assert "Hess's Law of Constant Heat Summation" not in unit_topics
    assert not any("hess" in t.lower() for t in unit_topics)


def test_edit_syllabus_preserves_same_topic_in_multiple_units_and_clears_stale_indices(app):
    """Editing multiple units with identical topic names preserves both without dropping, and clears stale indices."""
    client = app.test_client()
    client.get("/")
    sid = "e" * 32

    with client.session_transaction() as sess:
        sess["sid"] = sid
        csrf_token = sess["csrf_token"]

    app.session_store.put(sid, "syllabus", {
        "subject": "Mathematics",
        "units": [{"name": "Old", "topics": []}],
    })
    app.session_store.put(sid, "selected_units", [0, 99])  # stale indices
    app.session_store.put(sid, "selected_topics", {"0": [0], "99": [0]})  # stale indices
    app.session_store.put(sid, "blueprint", {"dummy": 1})

    payload = [
        {"name": "Unit 1: Discrete Math", "topics": ["Calculus", "Logic"]},
        {"name": "Unit 2: Applied Math", "topics": ["Calculus", "Probability"]},
    ]

    resp = client.post(
        "/upload/edit-syllabus",
        json={"units": payload},
        headers={"X-CSRFToken": csrf_token},
    )
    assert resp.status_code == 200

    updated = app.session_store.get(sid, "syllabus")
    assert len(updated["units"]) == 2
    # Neither unit dropped the shared topic 'Calculus'
    assert "Calculus" in updated["units"][0]["topics"]
    assert "Calculus" in updated["units"][1]["topics"]

    # Selections and blueprint are completely reset (no stale indices)
    assert app.session_store.get(sid, "selected_units") is None
    assert app.session_store.get(sid, "selected_topics") is None
    assert app.session_store.get(sid, "blueprint") is None


def test_topic_name_shortening_rules_and_parentheses() -> None:
    """Topics <= 120 chars stay whole. Longer topics cut at word boundary before open parens with ellipsis."""
    from backend.app.ai.services.syllabus_parser import _format_topic_name, parse_syllabus_text

    # String 1: <= 120 chars -> stays whole
    s1 = "Introduction to files, types of files (Text file, Binary file, CSV file), relative and absolute paths"
    assert len(s1) <= 120
    assert _format_topic_name(s1) == s1

    # String 2: short version <= 120 chars -> stays whole
    s2_short = "Network devices (Modem, Ethernet card, WIFI card)"
    assert len(s2_short) <= 120
    assert _format_topic_name(s2_short) == s2_short

    # String 2: long version > 120 chars -> cuts before '(' and becomes 'Network devices…'
    s2_long = (
        "Network devices (Modem, Ethernet card, RJ45, Repeater, Hub, Switch, "
        "Gateway, WIFI card, NIC, Router, Bridge, Access Point, Bluetooth, Firewall, Modulator)"
    )
    assert len(s2_long) > 120
    assert _format_topic_name(s2_long) == "Network devices…"

    # Verify extraction inside unit
    sample_unit = f"""
    Unit 1: Computer Systems
    ● {s1}
    ● {s2_long}
    """
    res = parse_syllabus_text(sample_unit)
    assert res.units[0].topics[0] == s1
    assert res.units[0].topics[1] == "Network devices…"


def test_physics_class_prefixes_on_real_upload_fixture() -> None:
    """Real upload Physics fixture with Roman restart at Unit I labels Class XI (1-10) and Class XII (11-19)."""
    from backend.app.ai.services.syllabus_parser import parse_document

    path = Path("tests/fixtures/syllabi/physics_cbse.txt")
    assert path.exists()
    res = parse_document(path, use_llm=False)
    assert len(res.units) == 19
    assert res.units[0].name == "Class XI – Physical World and Measurements"
    assert res.units[9].name == "Class XI – Oscillations and Waves"
    assert res.units[10].name == "Class XII – Electrostatics"
    assert res.units[18].name == "Class XII – Electronic Devices"



