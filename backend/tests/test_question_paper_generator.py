from __future__ import annotations

from io import BytesIO
from pathlib import Path

import pytest
from docx import Document as WordDocument
from fastapi.testclient import TestClient
from pypdf import PdfReader
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.ai.services.blueprint_engine import validate_blueprint
from backend.app.ai.services.duplicate_checker import detect_duplicates
from backend.app.ai.services.paper_assembler import assemble_paper
from backend.app.ai.services.slot_generator import generate_slots
from backend.app.ai.services.syllabus_parser import parse_syllabus_text
from backend.app.ai.services.bloom_checker import classify_bloom, validate_bloom_distribution
from backend.app.config import Settings
from backend.app.db.models import Question as QuestionRecord
from backend.app.db.models import Base
from backend.ai.llm_client import BaseLLMClient, LocalFallbackLLMClient, OpenAICompatibleLLMClient
from backend.ai.validators import validate_question
from backend.app.main import app
from backend.app.schemas import BlueprintRequest, BlueprintSection, QuestionModel

client = TestClient(app)


@pytest.fixture
def isolated_database(monkeypatch: pytest.MonkeyPatch) -> Any:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    monkeypatch.setattr("backend.app.api.routes.export.SessionLocal", session_factory)
    monkeypatch.setattr("backend.app.api.routes.questions.SessionLocal", session_factory)
    try:
        yield session_factory
    finally:
        engine.dispose()


def test_health_endpoint() -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_syllabus_parsing() -> None:
    text = "Unit 1: Operating Systems\nTopic: Scheduling\nSubtopic: Process Scheduling"
    result = parse_syllabus_text(text, "Computer Science")
    assert result.subject == "Computer Science"
    assert any(unit.name == "Operating Systems" for unit in result.units)
    assert "Scheduling" in result.topics


def test_syllabus_parse_api_uses_real_parser() -> None:
    response = client.post(
        "/api/syllabus/parse",
        json={"subject": "Computer Science", "syllabus_text": "Unit 1: Operating Systems\nTopic: Scheduling\nSubtopic: Process Scheduling"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["subject"] == "Computer Science"
    assert any(unit["name"] == "Operating Systems" for unit in body["units"])
    assert "Scheduling" in body["topics"]


def test_gemini_provider_uses_google_openai_compatible_endpoint() -> None:
    client = OpenAICompatibleLLMClient(provider="gemini", api_key="test-key", model="gemini-2.0-flash")
    assert client.base_url == "https://generativelanguage.googleapis.com/v1beta/openai"


def test_groq_provider_uses_groq_openai_compatible_endpoint() -> None:
    client = OpenAICompatibleLLMClient(provider="groq", api_key="test-key", model="openai/gpt-oss-120b")
    assert client.base_url == "https://api.groq.com/openai/v1"


def test_groq_environment_variable_aliases() -> None:
    settings = Settings(_env_file=None, GROQ_API_KEY="test-key", GROQ_MODEL="openai/gpt-oss-120b")
    assert settings.LLM_API_KEY == "test-key"
    assert settings.LLM_MODEL == "openai/gpt-oss-120b"


def test_successful_model_text_is_not_marked_as_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeResponse:
        status_code = 200

        def raise_for_status(self) -> None:
            pass

        def json(self) -> dict[str, object]:
            return {"choices": [{"message": {"content": "Explain the concept of photosynthesis with examples."}}]}

    monkeypatch.setattr("backend.ai.llm_client.requests.post", lambda **kwargs: FakeResponse())
    llm_client = OpenAICompatibleLLMClient(provider="groq", api_key="test-key", model="test-model")

    text = llm_client.generate_text("Generate a question about photosynthesis.")

    assert text.startswith("Explain the concept of")
    assert llm_client.used_fallback is False


@pytest.mark.parametrize(
    ("export_format", "media_type", "signature"),
    [
        ("pdf", "application/pdf", b"%PDF"),
        (
            "docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            b"PK\x03\x04",
        ),
    ],
)
def test_paper_export_endpoints_return_downloads(export_format: str, media_type: str, signature: bytes) -> None:
    file_name = f"test-paper-download-{export_format}"
    file_path = Path("data").resolve() / "sample" / f"{file_name}.{export_format}"
    payload = {
        "paper": {
            "subject": "Computer Science",
            "total_marks": 999,
            "sections": [{
                "title": "Questions",
                "questions": [
                    {
                        "question_text": "Explain photosynthesis, including inputs, outputs, and its biological significance.",
                        "marks": 3,
                        "question_type": "MCQ",
                        "unit": "Unit 1",
                        "topic": "Photosynthesis",
                        "difficulty": "HARD",
                        "bloom_level": "ANALYZE",
                        "validation_status": "valid",
                    },
                    {
                        "question_text": "Describe energy transfer in a food chain.",
                        "marks": 4,
                        "question_type": "LONG_ANSWER",
                        "unit": "Unit 1",
                        "topic": "Food chains",
                    },
                ],
            }],
        },
        "export_format": export_format,
        "file_name": file_name,
    }
    try:
        response = client.post(f"/api/paper/download/{export_format}", json=payload)
        assert response.status_code == 200
        assert response.headers["content-type"] == media_type
        assert response.content.startswith(signature)
        if export_format == "pdf":
            pages = PdfReader(BytesIO(response.content)).pages
            exported_text = "\n".join(page.extract_text() or "" for page in pages)
        else:
            exported_text = "\n".join(
                paragraph.text for paragraph in WordDocument(BytesIO(response.content)).paragraphs
            )
        assert "Maximum Marks: 7" in exported_text
        assert "Total Marks: 7" in exported_text
        assert "Multiple Choice Questions (MCQ)" in exported_text
        assert "Long Answer Questions" in exported_text
        assert "biological significance" in exported_text
        assert "(3 marks)" in exported_text
        assert "(4 marks)" in exported_text
        assert "difficulty" not in exported_text.lower()
        assert "validation_status" not in exported_text.lower()
    finally:
        file_path.unlink(missing_ok=True)


def test_invalid_final_paper_is_not_exported() -> None:
    payload = {
        "paper": {
            "subject": "Computer Science",
            "total_marks": 10,
            "target_total_marks": 10,
            "required_question_count": 1,
            "displayed_question_count": 1,
            "sections": [{
                "title": "Section A",
                "required_question_count": 1,
                "displayed_question_count": 1,
                "required_marks": 5,
                "questions": [{
                    "question_text": "Explain trees.",
                    "question_type": "SHORT_ANSWER",
                    "marks": 5,
                    "unit": "Unit 1",
                    "topic": "Trees",
                }],
            }],
        },
        "file_name": "invalid-paper-must-not-export",
    }

    response = client.post("/api/paper/download/pdf", json=payload)

    assert response.status_code == 422
    assert "target 10" in response.json()["detail"]


def test_blueprint_validation() -> None:
    blueprint = BlueprintRequest(
        subject="Computer Science",
        total_marks=50,
        number_of_questions=10,
        sections=[
            BlueprintSection(name="Section A", question_type="SHORT_ANSWER", marks_per_question=5, question_count=10)
        ],
    )
    result = validate_blueprint(blueprint)
    assert result.is_valid is True


def test_blueprint_validation_api_accepts_dynamic_syllabus_wrapper() -> None:
    blueprint = {
        "subject": "Data Structures",
        "total_marks": 50,
        "number_of_sections": 3,
        "number_of_questions": 17,
        "sections": [
            {"name": "Objective", "question_type": "MCQ", "required_question_count": 10, "marks_per_question": 1},
            {"name": "Short Response", "question_type": "SHORT_ANSWER", "required_question_count": 5, "marks_per_question": 4},
            {"name": "Problems", "question_type": "PROBLEM_SOLVING", "required_question_count": 2, "marks_per_question": 10},
        ],
    }
    response = client.post(
        "/api/blueprint/validate",
        json={
            "blueprint": blueprint,
            "syllabus": {"units": [{"name": "Trees", "topics": ["Traversal"]}], "topics": ["Traversal"]},
        },
    )

    assert response.status_code == 200
    assert response.json()["is_valid"] is True
    assert response.json()["details"]["calculated_total_marks"] == 50


def test_blueprint_invalid() -> None:
    payload = {
        "subject": "Computer Science",
        "total_marks": 50,
        "number_of_questions": 10,
        "sections": [{"name": "A", "question_type": "SHORT_ANSWER", "marks_per_question": 5, "question_count": 9}],
    }
    response = client.post("/api/blueprint/validate", json=payload)
    assert response.status_code == 200
    body = response.json()
    assert body["is_valid"] is False
    created = client.post("/api/blueprint/create", json=payload)
    assert created.status_code == 422


def test_slot_generation() -> None:
    blueprint = BlueprintRequest(
        total_marks=30,
        number_of_questions=3,
        sections=[
            BlueprintSection(name="Section A", question_type="SHORT_ANSWER", marks_per_question=10, question_count=3)
        ],
    )
    slots = generate_slots(blueprint)
    assert len(slots) == 3
    assert slots[0]["marks"] == 10


@pytest.mark.parametrize(
    ("target_total", "section_patterns"),
    [
        pytest.param(50, [(10, 1), (5, 4), (2, 10)], id="test-a-50-marks"),
        pytest.param(70, [(10, 1), (5, 4), (4, 10)], id="test-b-70-marks"),
        pytest.param(100, [(20, 2), (6, 5), (3, 10)], id="test-c-100-marks"),
    ],
)
def test_dynamic_blueprint_total_patterns(target_total: int, section_patterns: list[tuple[int, int]]) -> None:
    required_count = sum(count for count, _ in section_patterns)
    blueprint = {
        "subject": "Dynamic Subject",
        "total_marks": target_total,
        "number_of_sections": len(section_patterns),
        "number_of_questions": required_count,
        "sections": [
            {
                "name": f"Custom Section {index}",
                "question_type": "MIXED",
                "required_question_count": count,
                "marks_per_question": marks,
                "difficulty": "MIXED",
                "bloom_level": "MIXED",
            }
            for index, (count, marks) in enumerate(section_patterns, start=1)
        ],
    }

    result = validate_blueprint(blueprint)

    assert result.is_valid is True
    assert result.details["calculated_total_marks"] == target_total
    assert result.details["target_total_marks"] == target_total


def test_blueprint_rejects_mismatched_total() -> None:
    blueprint = {
        "total_marks": 100,
        "number_of_sections": 2,
        "number_of_questions": 25,
        "sections": [
            {"name": "Section Alpha", "required_question_count": 20, "marks_per_question": 2},
            {"name": "Section Beta", "required_question_count": 5, "marks_per_question": 10},
        ],
    }

    result = validate_blueprint(blueprint)

    assert result.is_valid is False
    assert result.details["calculated_total_marks"] == 90
    assert any("Target total is 100" in error for error in result.errors)


def test_internal_choices_do_not_increase_required_marks(isolated_database: Any) -> None:
    blueprint = BlueprintRequest.model_validate({
        "subject": "Data Structures",
        "total_marks": 40,
        "number_of_sections": 1,
        "number_of_questions": 4,
        "sections": [{
            "name": "Section C",
            "question_type": "DESCRIPTIVE",
            "required_question_count": 4,
            "marks_per_question": 10,
            "difficulty": "MIXED",
            "bloom_level": "MIXED",
            "internal_choice": True,
            "choice_pair_count": 4,
        }],
    })
    syllabus = {"units": [{"name": "Trees", "topics": ["Traversal", "Search"]}], "topics": ["Traversal", "Search"]}

    slots = generate_slots(blueprint, syllabus)
    questions = [
        QuestionModel(
            id=f"q{index + 1}",
            question_text=f"Explain {slot['topic']} in a structured manner.",
            question_type=slot["question_type"],
            marks=slot["marks"],
            section_name=slot["section_name"],
            unit=slot["unit"],
            topic=slot["topic"],
            difficulty=slot["difficulty"],
            bloom_level=slot["bloom_level"],
            is_alternative=slot["is_alternative"],
            choice_group_id=slot["choice_group_id"],
        )
        for index, slot in enumerate(slots)
    ]
    paper = assemble_paper(questions, blueprint, syllabus=syllabus)

    assert len(slots) == 8
    assert sum(slot["is_alternative"] for slot in slots) == 4
    assert paper.required_question_count == 4
    assert paper.displayed_question_count == 8
    assert paper.total_marks == 40
    assert paper.sections[0].required_marks == 40
    assert paper.sections[0].internal_choice_pair_count == 4

    response = client.post(
        "/api/paper/assemble",
        json={
            "blueprint": blueprint.model_dump(),
            "syllabus": syllabus,
            "questions": [question.model_dump() for question in questions],
        },
    )
    assert response.status_code == 200
    assert response.json()["total_marks"] == 40
    assert response.json()["required_question_count"] == 4
    assert response.json()["displayed_question_count"] == 8
    loaded_paper = client.get(f"/api/paper/{response.json()['paper_id']}")
    assert loaded_paper.status_code == 200
    assert loaded_paper.json()["displayed_question_count"] == 8


def test_slots_adapt_to_six_module_syllabus() -> None:
    syllabus_text = "\n".join(
        line
        for index in range(1, 7)
        for line in (f"Module {index}: Module {index} Topics", f"Topic: Topic {index}")
    )
    syllabus = parse_syllabus_text(syllabus_text, "Networks").model_dump()
    blueprint = BlueprintRequest.model_validate({
        "subject": "Networks",
        "total_marks": 6,
        "number_of_sections": 1,
        "number_of_questions": 6,
        "sections": [{
            "name": "Mixed Section",
            "question_type": "MIXED",
            "required_question_count": 6,
            "marks_per_question": 1,
            "difficulty": "MIXED",
            "bloom_level": "MIXED",
        }],
    })

    slots = generate_slots(blueprint, syllabus)

    assert len(syllabus["units"]) == 6
    assert {slot["unit"] for slot in slots} == {unit["name"] for unit in syllabus["units"]}
    assert {slot["topic"] for slot in slots} == {f"Topic {index}" for index in range(1, 7)}
    assert {slot["difficulty"] for slot in slots} == {"EASY", "MEDIUM", "HARD"}
    assert {slot["bloom_level"] for slot in slots} == {
        "REMEMBER", "UNDERSTAND", "APPLY", "ANALYZE", "EVALUATE", "CREATE"
    }


def test_duplicate_detection() -> None:
    records = [
        "Explain the role of a process scheduler in an operating system.",
        "Explain the role of a process scheduler within an operating system in detail.",
        "Describe the concept of normalization in database design.",
    ]
    warnings = detect_duplicates(records)
    assert any(warning["similarity"] >= 0.8 for warning in warnings)


def test_bloom_distribution() -> None:
    required = {"REMEMBER": 50, "UNDERSTAND": 50}
    generated = [{"bloom_level": "REMEMBER"}, {"bloom_level": "UNDERSTAND"}]
    result = validate_bloom_distribution(required, generated)
    assert result["is_valid"] is True


def test_question_validation() -> None:
    question = QuestionModel(
        id="q1",
        question_text="Explain the purpose of memory management in an operating system.",
        question_type="SHORT_ANSWER",
        marks=5,
        unit="Unit 1",
        topic="Memory Management",
        difficulty="MEDIUM",
        bloom_level="UNDERSTAND",
    )
    validation = validate_question(question)
    assert validation.is_valid is True


def test_paper_assembly() -> None:
    questions = [
        QuestionModel(id="q1", question_text="A question.", question_type="SHORT_ANSWER", marks=10, unit="Unit 1", topic="Process Management", difficulty="MEDIUM", bloom_level="UNDERSTAND"),
        QuestionModel(id="q2", question_text="Another question.", question_type="SHORT_ANSWER", marks=10, unit="Unit 2", topic="Normalization", difficulty="MEDIUM", bloom_level="UNDERSTAND"),
        QuestionModel(id="q3", question_text="Third question.", question_type="SHORT_ANSWER", marks=10, unit="Unit 3", topic="Network Security", difficulty="MEDIUM", bloom_level="UNDERSTAND"),
    ]
    blueprint = BlueprintRequest(subject="Computer Science", total_marks=30, number_of_questions=3, sections=[BlueprintSection(name="Section A", question_type="SHORT_ANSWER", marks_per_question=10, question_count=3)])
    paper = assemble_paper(questions, blueprint)
    assert paper.total_marks == 30
    assert paper.question_count == 3


def test_question_generation_api(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("backend.ai.hybrid_engine.get_llm_client", lambda: LocalFallbackLLMClient())
    payload = {
        "subject": "Computer Science",
        "syllabus": {"topics": ["Operating Systems", "Database Management"], "units": ["Unit 1", "Unit 2"]},
        "blueprint": {
            "subject": "Computer Science",
            "total_marks": 20,
            "number_of_questions": 2,
            "sections": [{"name": "Section A", "question_type": "SHORT_ANSWER", "marks_per_question": 10, "question_count": 2}],
            "unit_weightage": {"Unit 1": 50, "Unit 2": 50},
            "difficulty_distribution": {"EASY": 20, "MEDIUM": 60, "HARD": 20},
            "bloom_distribution": {"REMEMBER": 30, "UNDERSTAND": 60, "APPLY": 10},
        },
        "question_count": 2,
        "existing_questions": [],
    }
    response = client.post("/api/questions/generate", json=payload)
    assert response.status_code == 200
    assert "questions" in response.json()
    assert all(question["metadata"]["used_local_fallback"] is True for question in response.json()["questions"])


def test_question_bank_uses_database_records(isolated_database: Any) -> None:
    session = isolated_database()
    record = QuestionRecord(
        question_text="Explain routing in a network.",
        question_type="SHORT_ANSWER",
        marks=3,
        unit="Module 6",
        topic="Routing",
        difficulty="MEDIUM",
        bloom_level="APPLY",
        source="test",
        validation_status="valid",
    )
    session.add(record)
    session.commit()
    session.refresh(record)
    record_id = record.id
    session.close()

    try:
        listed = client.get("/api/questions")
        searched = client.post("/api/questions/search", json={"keyword": "Routing"})
        assert any(question["id"] == str(record_id) for question in listed.json())
        assert any(question["topic"] == "Routing" for question in searched.json())
    finally:
        session = isolated_database()
        session.query(QuestionRecord).filter(QuestionRecord.id == record_id).delete()
        session.commit()
        session.close()


def test_syllabus_parsing_preamble_and_objectives() -> None:
    text = (
        "Operating Systems 101\n\n"
        "Unit 1: Process Management\n"
        "- Scheduling Algorithms\n"
        "- Synchronization\n\n"
        "Unit 2: Memory Management\n"
        "- Paging\n"
        "- Segmentation\n\n"
        "Learning Objectives:\n"
        "- Understand process scheduling\n"
        "- Analyze memory fragmentation\n"
    )
    result = parse_syllabus_text(text)
    assert result.subject == "Operating Systems 101"
    assert len(result.units) == 2
    assert "Operating Systems 101" not in result.units[0].topics
    assert "Operating Systems 101" not in result.topics
    assert result.units[0].topics == ["Scheduling Algorithms", "Synchronization"]
    assert result.units[1].topics == ["Paging", "Segmentation"]
    assert len(result.learning_objectives) == 2
    assert "Understand process scheduling" in result.learning_objectives
    assert "Understand process scheduling" not in result.units[1].topics


def test_generation_preserves_slots_on_validation_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    class FailingLLMClient(BaseLLMClient):
        def generate_text(self, prompt: str, *, system_prompt: str | None = None, temperature: float = 0.2) -> str:
            return ""

    monkeypatch.setattr("backend.ai.hybrid_engine.get_llm_client", lambda: FailingLLMClient())
    payload = {
        "subject": "Computer Science",
        "syllabus": {"topics": ["Process Scheduling", "Paging"], "units": [{"name": "Unit 1", "topics": ["Process Scheduling"]}, {"name": "Unit 2", "topics": ["Paging"]}]},
        "blueprint": {
            "subject": "Computer Science",
            "total_marks": 20,
            "number_of_questions": 2,
            "sections": [{"name": "Section A", "question_type": "SHORT_ANSWER", "marks_per_question": 10, "required_question_count": 2}],
        },
        "question_count": 2,
        "existing_questions": [],
    }
    response = client.post("/api/questions/generate", json=payload)
    assert response.status_code == 200
    questions = response.json()["questions"]
    assert len(questions) == 2
    assert all(q["validation_status"] == "valid" for q in questions)
    assert all(q["metadata"]["used_local_fallback"] is True for q in questions)


def test_retriever_find_relevant_questions() -> None:
    from backend.app.ai.services.retriever import find_relevant_questions

    bank = [
        QuestionModel(
            id="q-sched",
            question_text="Explain round robin scheduling.",
            question_type="SHORT_ANSWER",
            marks=5,
            unit="Unit 1",
            topic="Scheduling",
        ),
        QuestionModel(
            id="q-norm",
            question_text="Explain third normal form in DBMS.",
            question_type="SHORT_ANSWER",
            marks=5,
            unit="Unit 2",
            topic="Normalization",
        ),
    ]
    results = find_relevant_questions(bank, keyword="scheduling", unit="Unit 1")
    assert len(results) >= 1
    assert results[0].id == "q-sched"


def test_retrieval_prefers_existing_questions_over_llm(monkeypatch: pytest.MonkeyPatch) -> None:
    llm_call_count = 0

    class CountingLLMClient(BaseLLMClient):
        def generate_text(self, prompt: str, *, system_prompt: str | None = None, temperature: float = 0.2) -> str:
            nonlocal llm_call_count
            llm_call_count += 1
            return "Generated text for unretrieved slot topic."

    monkeypatch.setattr("backend.ai.hybrid_engine.get_llm_client", lambda: CountingLLMClient())

    bank_question = QuestionModel(
        id="bank-sched-1",
        question_text="What is preemptive scheduling?",
        question_type="SHORT_ANSWER",
        marks=5,
        unit="Unit 1",
        topic="Process Scheduling",
        difficulty="MEDIUM",
        bloom_level="UNDERSTAND",
        validation_status="valid",
    )

    payload = {
        "subject": "Operating Systems",
        "syllabus": {
            "topics": ["Process Scheduling", "Virtual Memory"],
            "units": [
                {"name": "Unit 1", "topics": ["Process Scheduling"]},
                {"name": "Unit 2", "topics": ["Virtual Memory"]},
            ],
        },
        "blueprint": {
            "subject": "Operating Systems",
            "total_marks": 10,
            "number_of_questions": 2,
            "sections": [{
                "name": "Section A",
                "question_type": "SHORT_ANSWER",
                "marks_per_question": 5,
                "required_question_count": 2,
                "difficulty": "MEDIUM",
                "bloom_level": "UNDERSTAND",
            }],
            "unit_weightage": {"Unit 1": 50, "Unit 2": 50},
        },
        "question_count": 2,
        "existing_questions": [bank_question.model_dump()],
    }

    response = client.post("/api/questions/generate", json=payload)
    assert response.status_code == 200
    questions = response.json()["questions"]
    assert len(questions) == 2

    # First slot matches bank question: should be retrieved, avoiding LLM
    retrieved = [q for q in questions if q.get("metadata", {}).get("retrieved_from_bank")]
    generated = [q for q in questions if not q.get("metadata", {}).get("retrieved_from_bank")]

    assert len(retrieved) == 1
    assert retrieved[0]["question_text"] == "What is preemptive scheduling?"
    assert retrieved[0]["source"] == "bank"

    # Second slot has no match in bank: should be generated via LLM
    assert len(generated) == 1
    assert llm_call_count == 1


def test_duplicate_screening_rejects_duplicate_bank_candidate(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeLLM(BaseLLMClient):
        def generate_text(self, prompt: str, *, system_prompt: str | None = None, temperature: float = 0.2) -> str:
            return "Describe how banker's algorithm avoids deadlock."

    monkeypatch.setattr("backend.ai.hybrid_engine.get_llm_client", lambda: FakeLLM())

    bank = [
        QuestionModel(
            id="q-orig",
            question_text="Explain the concept of deadlock prevention in modern operating systems.",
            question_type="SHORT_ANSWER",
            marks=5,
            unit="Unit 1",
            topic="Deadlocks",
            difficulty="MEDIUM",
            bloom_level="UNDERSTAND",
        ),
        QuestionModel(
            id="q-near-dup",
            question_text="Explain the concept of deadlock prevention within modern operating systems in detail.",
            question_type="SHORT_ANSWER",
            marks=5,
            unit="Unit 1",
            topic="Deadlocks",
            difficulty="MEDIUM",
            bloom_level="UNDERSTAND",
        ),
    ]

    payload = {
        "subject": "Operating Systems",
        "syllabus": {"topics": ["Deadlocks"], "units": [{"name": "Unit 1", "topics": ["Deadlocks"]}]},
        "blueprint": {
            "subject": "Operating Systems",
            "total_marks": 10,
            "number_of_questions": 2,
            "sections": [{
                "name": "Section A",
                "question_type": "SHORT_ANSWER",
                "marks_per_question": 5,
                "required_question_count": 2,
                "difficulty": "MEDIUM",
                "bloom_level": "UNDERSTAND",
            }],
        },
        "question_count": 2,
        "existing_questions": [q.model_dump() for q in bank],
    }

    response = client.post("/api/questions/generate", json=payload)
    assert response.status_code == 200
    questions = response.json()["questions"]
    assert len(questions) == 2

    # Slot 1 is retrieved from q-orig
    assert questions[0]["metadata"].get("retrieved_from_bank") is True
    # Slot 2 must reject q-near-dup because similarity >= 0.8 to slot 1, and fall back to LLM
    assert questions[1]["metadata"].get("retrieved_from_bank") is not True
    assert "banker" in questions[1]["question_text"].lower()


def test_duplicate_screening_retries_and_differentiates_llm_questions(monkeypatch: pytest.MonkeyPatch) -> None:
    prompts_seen: list[str] = []

    class DuplicateMockLLM(BaseLLMClient):
        def generate_text(self, prompt: str, *, system_prompt: str | None = None, temperature: float = 0.2) -> str:
            prompts_seen.append(prompt)
            if "Important: Do not duplicate" in prompt:
                return "Analyze the algorithmic complexity of banker's deadlock avoidance."
            return "Explain the role of deadlocks in an operating system."

    monkeypatch.setattr("backend.ai.hybrid_engine.get_llm_client", lambda: DuplicateMockLLM())

    payload = {
        "subject": "Operating Systems",
        "syllabus": {"topics": ["Deadlocks"], "units": [{"name": "Unit 1", "topics": ["Deadlocks"]}]},
        "blueprint": {
            "subject": "Operating Systems",
            "total_marks": 10,
            "number_of_questions": 2,
            "sections": [{
                "name": "Section A",
                "question_type": "SHORT_ANSWER",
                "marks_per_question": 5,
                "required_question_count": 2,
                "difficulty": "MEDIUM",
                "bloom_level": "UNDERSTAND",
            }],
        },
        "question_count": 2,
        "existing_questions": [],
    }

    response = client.post("/api/questions/generate", json=payload)
    assert response.status_code == 200
    questions = response.json()["questions"]
    assert len(questions) == 2
    # Ensure questions are not identical
    assert questions[0]["question_text"] != questions[1]["question_text"]
    assert "banker" in questions[1]["question_text"].lower()
    # Confirm retry prompt was triggered
    assert any("Important: Do not duplicate" in p for p in prompts_seen)


def test_paper_assembly_includes_duplicate_detection_metadata() -> None:
    questions = [
        QuestionModel(
            id="q1",
            question_text="Explain process scheduling in an operating system.",
            question_type="SHORT_ANSWER",
            marks=5,
            section_name="Section A",
            unit="Unit 1",
            topic="Scheduling",
        ),
        QuestionModel(
            id="q2",
            question_text="Describe virtual memory paging algorithms in detail.",
            question_type="SHORT_ANSWER",
            marks=5,
            section_name="Section A",
            unit="Unit 2",
            topic="Paging",
        ),
    ]
    blueprint = BlueprintRequest(
        subject="Operating Systems",
        total_marks=10,
        number_of_questions=2,
        sections=[BlueprintSection(name="Section A", question_type="SHORT_ANSWER", marks_per_question=5, question_count=2)],
    )
    paper = assemble_paper(questions, blueprint)
    assert "duplicate_warnings" in paper.validation
    assert paper.validation["duplicate_count"] == 0


def test_bloom_classification_action_verbs() -> None:
    assert classify_bloom("Define the term semaphore in operating systems.") == "REMEMBER"
    assert classify_bloom("Explain the difference between paging and segmentation.") == "UNDERSTAND"
    assert classify_bloom("Demonstrate how to calculate the turnaround time.") == "APPLY"
    assert classify_bloom("Analyze the bottleneck in the given pipeline architecture.") == "ANALYZE"
    assert classify_bloom("Evaluate the trade-offs of using monolithic vs microkernel.") == "EVALUATE"
    assert classify_bloom("Design a distributed lock manager using consensus protocols.") == "CREATE"


def test_bloom_distribution_validation_success_and_failure() -> None:
    # Matching distribution
    required = {"REMEMBER": 50, "UNDERSTAND": 50}
    generated = [{"bloom_level": "REMEMBER"}, {"bloom_level": "UNDERSTAND"}]
    res = validate_bloom_distribution(required, generated)
    assert res["is_valid"] is True

    # Violating distribution (100% REMEMBER requested, but 0 REMEMBER generated)
    required_strict = {"REMEMBER": 100}
    generated_mismatch = [{"bloom_level": "UNDERSTAND"}, {"bloom_level": "UNDERSTAND"}]
    res_mismatch = validate_bloom_distribution(required_strict, generated_mismatch)
    assert res_mismatch["is_valid"] is False


def test_paper_assembly_includes_bloom_distribution_validation() -> None:
    questions = [
        QuestionModel(
            id="q1",
            question_text="Define process states.",
            question_type="SHORT_ANSWER",
            marks=5,
            section_name="Section A",
            unit="Unit 1",
            topic="Processes",
            bloom_level="REMEMBER",
        ),
        QuestionModel(
            id="q2",
            question_text="Explain virtual memory concepts.",
            question_type="SHORT_ANSWER",
            marks=5,
            section_name="Section A",
            unit="Unit 2",
            topic="Memory",
            bloom_level="UNDERSTAND",
        ),
    ]
    blueprint = BlueprintRequest(
        subject="OS",
        total_marks=10,
        number_of_questions=2,
        sections=[BlueprintSection(name="Section A", question_type="SHORT_ANSWER", marks_per_question=5, question_count=2)],
        bloom_distribution={"REMEMBER": 50, "UNDERSTAND": 50},
    )
    paper = assemble_paper(questions, blueprint)
    assert "bloom_distribution" in paper.validation
    assert paper.validation["bloom_distribution"]["is_valid"] is True


def test_mcq_generation_with_structured_options_and_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    mcq_json = (
        '{\n'
        '  "question": "Which scheduling algorithm is strictly non-preemptive?",\n'
        '  "options": [\n'
        '    "A) First-Come, First-Served (FCFS)",\n'
        '    "B) Round Robin",\n'
        '    "C) Shortest Remaining Time First",\n'
        '    "D) Priority Scheduling with Preemption"\n'
        '  ],\n'
        '  "correct_answer": "A) First-Come, First-Served (FCFS)",\n'
        '  "explanation": "FCFS does not interrupt a running process."\n'
        '}'
    )

    class MCQMockLLM(BaseLLMClient):
        def generate_text(self, prompt: str, *, system_prompt: str | None = None, temperature: float = 0.2) -> str:
            return mcq_json

    monkeypatch.setattr("backend.ai.hybrid_engine.get_llm_client", lambda: MCQMockLLM())

    payload = {
        "subject": "Operating Systems",
        "syllabus": {"topics": ["CPU Scheduling"], "units": [{"name": "Unit 1", "topics": ["CPU Scheduling"]}]},
        "blueprint": {
            "subject": "Operating Systems",
            "total_marks": 2,
            "number_of_questions": 2,
            "sections": [{
                "name": "Section A",
                "question_type": "MCQ",
                "marks_per_question": 1,
                "required_question_count": 2,
            }],
        },
        "question_count": 2,
        "existing_questions": [],
    }

    response = client.post("/api/questions/generate", json=payload)
    assert response.status_code == 200
    questions = response.json()["questions"]
    assert len(questions) == 2
    first_q = questions[0]
    assert first_q["question_type"] == "MCQ"
    assert len(first_q["options"]) == 4
    assert any("FCFS" in opt for opt in first_q["options"])
    assert first_q["correct_answer"] == "A) First-Come, First-Served (FCFS)"
    assert first_q["validation_status"] == "valid"


def test_mcq_fallback_when_llm_fails_or_invalid_json(monkeypatch: pytest.MonkeyPatch) -> None:
    class FailingLLM(BaseLLMClient):
        def generate_text(self, prompt: str, *, system_prompt: str | None = None, temperature: float = 0.2) -> str:
            return "This is unparseable text with no JSON."

    monkeypatch.setattr("backend.ai.hybrid_engine.get_llm_client", lambda: FailingLLM())

    payload = {
        "subject": "Operating Systems",
        "syllabus": {"topics": ["Virtual Memory"], "units": [{"name": "Unit 1", "topics": ["Virtual Memory"]}]},
        "blueprint": {
            "subject": "Operating Systems",
            "total_marks": 1,
            "number_of_questions": 1,
            "sections": [{
                "name": "Section A",
                "question_type": "MCQ",
                "marks_per_question": 1,
                "required_question_count": 1,
            }],
        },
        "question_count": 1,
        "existing_questions": [],
    }

    response = client.post("/api/questions/generate", json=payload)
    assert response.status_code == 200
    questions = response.json()["questions"]
    assert len(questions) == 1
    q = questions[0]
    assert q["question_type"] == "MCQ"
    assert len(q["options"]) == 4
    assert q["correct_answer"] in q["options"]
    assert q["validation_status"] == "valid"
    assert q["metadata"]["used_local_fallback"] is True


def test_mcq_export_pdf_and_docx_renders_options() -> None:
    paper_payload = {
        "title": "MCQ Exam Paper",
        "subject": "Computer Science",
        "total_marks": 2,
        "target_total_marks": 2,
        "required_question_count": 2,
        "displayed_question_count": 2,
        "sections": [{
            "title": "Section A",
            "question_type": "MCQ",
            "required_marks": 2,
            "required_question_count": 2,
            "displayed_question_count": 2,
            "questions": [
                {
                    "question_text": "What is 2 + 2?",
                    "question_type": "MCQ",
                    "marks": 1,
                    "unit": "Unit 1",
                    "topic": "Math",
                    "options": ["A) 1", "B) 2", "C) 3", "D) 4"],
                    "correct_answer": "D) 4",
                    "validation_status": "valid",
                },
                {
                    "question_text": "What is the capital of France?",
                    "question_type": "MCQ",
                    "marks": 1,
                    "unit": "Unit 1",
                    "topic": "Geography",
                    "options": ["A) Berlin", "B) Madrid", "C) Paris", "D) Rome"],
                    "correct_answer": "C) Paris",
                    "validation_status": "valid",
                },
            ],
        }],
    }

    # Test PDF download
    pdf_resp = client.post("/api/paper/download/pdf", json={"paper": paper_payload, "file_name": "mcq-test"})
    assert pdf_resp.status_code == 200
    reader = PdfReader(BytesIO(pdf_resp.content))
    pdf_text = "".join(page.extract_text() for page in reader.pages)
    assert "What is 2 + 2?" in pdf_text
    assert "A) 1" in pdf_text
    assert "D) 4" in pdf_text

    # Test DOCX download
    docx_resp = client.post("/api/paper/download/docx", json={"paper": paper_payload, "file_name": "mcq-test"})
    assert docx_resp.status_code == 200
    doc = WordDocument(BytesIO(docx_resp.content))
    docx_text = "\n".join(p.text for p in doc.paragraphs)
    assert "What is 2 + 2?" in docx_text
    assert "A) 1" in docx_text
    assert "C) Paris" in docx_text

    # Test JSON download
    json_resp = client.post("/api/paper/download/json", json={"paper": paper_payload, "file_name": "mcq-test"})
    assert json_resp.status_code == 200
    assert json_resp.headers["content-type"] == "application/json"
    downloaded_data = json_resp.json()
    assert downloaded_data["title"] == "MCQ Exam Paper"


def test_evaluate_generated_paper_metrics() -> None:
    from scripts.evaluate import evaluate_generated_paper

    paper = {
        "title": "Final Operating Systems Paper",
        "subject": "Operating Systems",
        "total_marks": 10,
        "target_total_marks": 10,
        "required_question_count": 2,
        "displayed_question_count": 2,
        "syllabus": {
            "subject": "Operating Systems",
            "units": [
                {"name": "Unit 1", "topics": ["Processes"]},
                {"name": "Unit 2", "topics": ["Memory"]},
            ],
        },
        "sections": [{
            "title": "Section A",
            "question_type": "SHORT_ANSWER",
            "required_marks": 10,
            "required_question_count": 2,
            "displayed_question_count": 2,
            "questions": [
                {
                    "question_text": "Define process states in modern operating systems.",
                    "question_type": "SHORT_ANSWER",
                    "marks": 5,
                    "unit": "Unit 1",
                    "topic": "Processes",
                    "bloom_level": "REMEMBER",
                    "validation_status": "valid",
                },
                {
                    "question_text": "Explain memory paging and address translation.",
                    "question_type": "SHORT_ANSWER",
                    "marks": 5,
                    "unit": "Unit 2",
                    "topic": "Memory",
                    "bloom_level": "UNDERSTAND",
                    "validation_status": "valid",
                },
            ],
        }],
        "validation": {"status": "valid"},
    }

    metrics = evaluate_generated_paper(paper)
    assert metrics["blueprint_compliance"] is True
    assert metrics["marks_correctness"] == 10
    assert metrics["question_count"] == 2
    assert metrics["unit_coverage"]["covered_count"] == 2
    assert metrics["unit_coverage"]["coverage_rate"] == 1.0
    assert metrics["duplicate_rate"] == 0.0
    assert metrics["validation_pass_rate"] == 1.0
    assert metrics["bloom_distribution"]["actual_counts"]["REMEMBER"] == 1
    assert metrics["bloom_distribution"]["actual_counts"]["UNDERSTAND"] == 1


def test_evaluate_generated_paper_detects_non_compliance() -> None:
    from scripts.evaluate import evaluate_generated_paper

    paper_mismatched = {
        "total_marks": 10,
        "target_total_marks": 20,
        "required_question_count": 2,
        "sections": [{
            "questions": [
                {"marks": 5, "validation_status": "valid", "unit": "Unit 1", "question_text": "Question 1?"},
            ],
        }],
    }
    metrics = evaluate_generated_paper(paper_mismatched)
    assert metrics["blueprint_compliance"] is False


def test_llm_rate_limiting_429_single_retry_then_breaker() -> None:
    """HTTP 429 triggers max 1 retry by default, backoff, then trips the circuit breaker."""
    from unittest.mock import MagicMock, patch
    from backend.ai.llm_client import OpenAICompatibleLLMClient

    client = OpenAICompatibleLLMClient("groq", "test-key", "test-model", max_retries=1)

    mock_resp_429 = MagicMock()
    mock_resp_429.status_code = 429
    mock_resp_429.headers = {}

    clock = [1000.0]
    slept = []
    def fake_sleep(d):
        slept.append(d)
        clock[0] += d

    with patch("backend.ai.llm_client.requests.post", return_value=mock_resp_429) as mock_post:
        with patch("backend.ai.llm_client.time.sleep", side_effect=fake_sleep):
            with patch("backend.ai.llm_client.time.time", side_effect=lambda: clock[0]):
                res = client.generate_text("Generate a question on CPU scheduling.")

    # 1 initial + 1 retry = 2 total requests
    assert mock_post.call_count == 2
    # Default backoff on attempt 0 is 2.0s sliced into <=0.5s intervals for cancellation responsiveness
    assert sum(slept) == 2.0
    assert all(d <= 0.5 for d in slept)
    assert client.rate_limited is True
    assert client.circuit_breaker_tripped is False
    assert client.used_fallback is True
    assert "Explain the concept of" in res


def test_llm_rate_limiting_honors_retry_after_header() -> None:
    """HTTP 429 honors the Retry-After header for backoff duration."""
    from unittest.mock import MagicMock, patch
    from backend.ai.llm_client import OpenAICompatibleLLMClient

    client = OpenAICompatibleLLMClient("groq", "test-key", "test-model", max_retries=1)

    mock_resp_429 = MagicMock()
    mock_resp_429.status_code = 429
    mock_resp_429.headers = {"Retry-After": "7.5"}

    mock_resp_200 = MagicMock()
    mock_resp_200.status_code = 200
    mock_resp_200.raise_for_status.return_value = None
    mock_resp_200.json.return_value = {
        "choices": [{"message": {"content": "What is the primary role of a short-term scheduler?"}}]
    }

    clock = [1000.0]
    slept = []
    def fake_sleep(d):
        slept.append(d)
        clock[0] += d

    with patch("backend.ai.llm_client.requests.post", side_effect=[mock_resp_429, mock_resp_200]) as mock_post:
        with patch("backend.ai.llm_client.time.sleep", side_effect=fake_sleep):
            with patch("backend.ai.llm_client.time.time", side_effect=lambda: clock[0]):
                res = client.generate_text("Generate a question on CPU scheduling.")

    assert mock_post.call_count == 2
    # Verify sleep honored Retry-After 7.5s sliced into <=0.5s intervals for cancellation responsiveness
    assert sum(slept) == 7.5
    assert all(d <= 0.5 for d in slept)
    assert client.circuit_breaker_tripped is False
    assert res == "What is the primary role of a short-term scheduler?"


def test_llm_never_retries_401_or_404() -> None:
    """HTTP 401 and 404 client errors must never be retried and trip breaker immediately."""
    from unittest.mock import MagicMock, patch
    from backend.ai.llm_client import OpenAICompatibleLLMClient

    for status in (401, 404):
        client = OpenAICompatibleLLMClient("groq", "test-key", "test-model", max_retries=1)

        mock_resp = MagicMock()
        mock_resp.status_code = status

        with patch("backend.ai.llm_client.requests.post", return_value=mock_resp) as mock_post:
            with patch("backend.ai.llm_client.time.sleep") as mock_sleep:
                res = client.generate_text("Generate question")

        # Must not retry: exactly 1 call
        assert mock_post.call_count == 1
        assert mock_sleep.call_count == 0
        assert client.circuit_breaker_tripped is True
        assert client.used_fallback is True
        assert len(res) > 0


def test_circuit_breaker_skips_llm_for_remaining_slots() -> None:
    """After permanent failure trips circuit breaker, remaining slots in the run skip LLM calls."""
    from unittest.mock import MagicMock, patch
    from backend.ai.hybrid_engine import generate_question_batch
    from backend.ai.llm_client import OpenAICompatibleLLMClient
    from backend.app.schemas import QuestionGenerationRequest

    client = OpenAICompatibleLLMClient("groq", "test-key", "test-model", max_retries=1, min_interval=0.0)

    mock_resp_401 = MagicMock()
    mock_resp_401.status_code = 401

    req = QuestionGenerationRequest(
        subject="Operating Systems",
        syllabus={
            "subject": "Operating Systems",
            "units": [
                {"name": "Unit 1", "topics": ["Scheduling", "Processes", "Threads"]},
            ],
        },
        blueprint={
            "subject": "Operating Systems",
            "total_marks": 15,
            "sections": [{
                "name": "Section A",
                "question_type": "SHORT_ANSWER",
                "marks_per_question": 5,
                "required_question_count": 3,
                "difficulty": "MEDIUM",
                "bloom_level": "UNDERSTAND",
            }],
        },
        question_count=3,
        existing_questions=[],
    )

    with patch("backend.ai.hybrid_engine.get_llm_client", return_value=client):
        with patch("backend.ai.llm_client.requests.post", return_value=mock_resp_401) as mock_post:
            with patch("backend.ai.llm_client.time.sleep"):
                questions = generate_question_batch(req)

    assert len(questions) == 3
    # Slot 1 made 1 call and tripped circuit breaker without retry.
    # Slots 2 and 3 must make 0 calls to LLM because circuit breaker is active!
    assert mock_post.call_count == 1
    assert client.circuit_breaker_tripped is True
    assert all(q.metadata.get("used_local_fallback") for q in questions)


def test_duplicate_avoidance_skipped_when_llm_failed() -> None:
    """When LLM already failed, duplicate avoidance retry is not invoked on the dead LLM."""
    from unittest.mock import patch
    from backend.ai.hybrid_engine import generate_question_batch
    from backend.ai.llm_client import LocalFallbackLLMClient
    from backend.app.schemas import QuestionGenerationRequest

    req = QuestionGenerationRequest(
        subject="Operating Systems",
        syllabus={
            "subject": "Operating Systems",
            "units": [
                {"name": "Unit 1", "topics": ["Process Scheduling"]},
            ],
        },
        blueprint={
            "subject": "Operating Systems",
            "total_marks": 10,
            "sections": [{
                "name": "Section A",
                "question_type": "SHORT_ANSWER",
                "marks_per_question": 5,
                "required_question_count": 2,
                "difficulty": "MEDIUM",
                "bloom_level": "UNDERSTAND",
            }],
        },
        question_count=2,
        existing_questions=[],
    )

    client = LocalFallbackLLMClient()
    calls = []
    orig_generate_text = client.generate_text

    def tracking_generate_text(prompt, **kwargs):
        calls.append(prompt)
        return orig_generate_text(prompt, **kwargs)

    client.generate_text = tracking_generate_text

    with patch("backend.ai.hybrid_engine.get_llm_client", return_value=client):
        questions = generate_question_batch(req)

    assert len(questions) == 2
    # Avoidance prompt must NOT be in calls because LLM already failed (used_fallback=True)
    assert not any("Important: Do not duplicate" in p for p in calls)
    # The two fallback questions must still be differentiated using templates
    assert questions[0].question_text != questions[1].question_text


def test_parser_learning_outcomes_after_unit_adds_no_topics() -> None:
    """Non-content headings like 'Learning Outcomes' or 'Evaluation' after a unit add no topics."""
    from backend.app.ai.services.syllabus_parser import parse_syllabus_text

    text = """
    Operating Systems 101

    Unit 1: Process Management
    - CPU Scheduling
    - Process Synchronization

    Learning Outcomes:
    - Understand concurrency mechanisms
    - Analyze deadlock conditions

    Course Objectives:
    - Master operating system fundamentals

    Skills:
    - C programming
    - Multithreading debug

    Evaluation:
    - Midterm: 30%
    - Final: 70%

    Marking Scheme:
    - Theory: 80 marks
    - Practical: 20 marks

    Unit 2: Storage Management
    - File Systems
    - Disk Scheduling
    """

    res = parse_syllabus_text(text)
    assert len(res.units) == 2
    assert res.units[0].name == "Process Management"
    assert res.units[0].topics == ["CPU Scheduling", "Process Synchronization"]

    assert res.units[1].name == "Storage Management"
    assert res.units[1].topics == ["File Systems", "Disk Scheduling"]

    # None of the non-content text leaked into topics
    all_topics = res.topics
    for non_content in [
        "Learning Outcomes", "Understand concurrency mechanisms", "Analyze deadlock conditions",
        "Course Objectives", "Master operating system fundamentals",
        "Skills", "C programming", "Multithreading debug",
        "Evaluation", "Midterm: 30%", "Final: 70%",
        "Marking Scheme", "Theory: 80 marks", "Practical: 20 marks",
    ]:
        assert non_content not in all_topics
        assert non_content not in res.units[0].topics
        assert non_content not in res.units[1].topics


def test_parser_topics_starting_with_non_content_words_retained() -> None:
    """Topics starting with non-content words (e.g. 'Evaluation of expressions', 'Skills in problem solving')
    remain valid topics and do not cause subsequent topics in the unit to be ignored."""
    from backend.app.ai.services.syllabus_parser import parse_syllabus_text

    text = """
    Data Structures & Programming

    Unit 1: Stacks and Applications
    - Infix to Postfix Conversion
    - Evaluation of expressions
    - Skills in problem solving
    - Recursion using Stacks

    Unit 2: Trees
    - Binary Search Trees
    - Tree Traversals
    """

    res = parse_syllabus_text(text)
    assert len(res.units) == 2
    u1_topics = res.units[0].topics
    assert "Evaluation of expressions" in u1_topics
    assert "Skills in problem solving" in u1_topics
    assert "Recursion using Stacks" in u1_topics
    assert u1_topics == [
        "Infix to Postfix Conversion",
        "Evaluation of expressions",
        "Skills in problem solving",
        "Recursion using Stacks",
    ]


def test_parser_non_content_split_patterns() -> None:
    """'2. Learning Outcomes', 'Suggested Practical List (any 8)', 'Reference Books:'
    still switch to ignore mode; 'Evaluation of expressions' and 'Skills in problem solving' stay topics."""
    from backend.app.ai.services.syllabus_parser import parse_syllabus_text

    text = """
    Operating Systems & Algorithms

    Unit 1: Core Fundamentals
    - Process Management
    - Evaluation of expressions
    - Skills in problem solving
    - Deadlock Handling
    2. Learning Outcomes
    - Should be able to analyze processes
    - Ignored outcome topic
    Suggested Practical List (any 8)
    - Experiment 1: Fork
    - Experiment 2: Pipe
    Reference Books:
    - Tanenbaum: Modern Operating Systems
    - Silberschatz: Operating System Concepts

    Unit 2: Memory Management
    - Paging
    - Segmentation
    """
    res = parse_syllabus_text(text)
    assert len(res.units) == 2
    u1_topics = res.units[0].topics
    assert "Evaluation of expressions" in u1_topics
    assert "Skills in problem solving" in u1_topics
    assert "Process Management" in u1_topics
    assert "Deadlock Handling" in u1_topics

    # All non-content items under the headings must be ignored and not present in topics
    ignored_items = [
        "2. Learning Outcomes",
        "Should be able to analyze processes",
        "Ignored outcome topic",
        "Suggested Practical List (any 8)",
        "Experiment 1: Fork",
        "Experiment 2: Pipe",
        "Reference Books:",
        "Tanenbaum: Modern Operating Systems",
        "Silberschatz: Operating System Concepts",
    ]
    for item in ignored_items:
        assert item not in u1_topics
        assert item not in res.topics

    assert res.units[1].topics == ["Paging", "Segmentation"]


def test_parser_cbse_inline_bullets_extraction() -> None:
    """Text shaped like CBSE syllabus with inline bullets extracts topics before colons,
    and falls back to unit name as single topic when a unit has no topics."""
    from backend.app.ai.services.syllabus_parser import parse_syllabus_text

    text = (
        "Unit 1: Computer Systems and Organisation\n"
        "● Basic Computer Organisation: Introduction to computer system, hardware "
        "● Types of Software: System software "
        "● Boolean Logic: NOT, AND, OR\n"
        "\n"
        "Unit 2: Computational Thinking\n"
        "This unit covers basic algorithmic principles without bullet points.\n"
    )

    res = parse_syllabus_text(text)
    assert len(res.units) == 2

    # Expect 3 topics: "Basic Computer Organisation", "Types of Software", "Boolean Logic"
    assert res.units[0].name == "Computer Systems and Organisation"
    assert res.units[0].topics == [
        "Basic Computer Organisation",
        "Types of Software",
        "Boolean Logic",
    ]

    # Unit 2 still has no topics after split -> uses unit name as its single topic
    assert res.units[1].name == "Computational Thinking"
    assert res.units[1].topics == ["Computational Thinking"]


def test_parser_three_bullet_segments_in_one_line_expecting_three_topics() -> None:
    """Parser with three '●' segments in one line expects three topics."""
    from backend.app.ai.services.syllabus_parser import parse_syllabus_text

    text = (
        "Unit 1: Computer Systems and Organisation\n"
        "● Basic Computer Organisation: Introduction to computer system, hardware "
        "● Types of Software: System software "
        "● Boolean Logic: NOT, AND, OR\n"
    )

    res = parse_syllabus_text(text)
    assert len(res.units) == 1
    assert res.units[0].topics == [
        "Basic Computer Organisation",
        "Types of Software",
        "Boolean Logic",
    ]


def test_parser_bullet_paragraph_continuation_with_colon_line() -> None:
    """A unit's '●' paragraph continuation over 2-3 lines (including a line ending with ':')
    is not cut off into ignore mode, and all bullets become topics."""
    from backend.app.ai.services.syllabus_parser import parse_syllabus_text

    text = (
        "Unit 2: Computational Thinking and Programming\n"
        "● Introduction to Problem-solving: Steps for Problem-solving (Analyzing the problem,\n"
        "developing an algorithm, coding, testing, and debugging), representation of\n"
        "algorithms using flowchart and pseudocode, decomposition\n"
        "● Familiarization with the basics of Python programming: Introduction to Python,\n"
        "Features of Python, executing a simple \"hello world\" program, execution modes:\n"
        "interactive mode and script mode, Python character set, Python tokens\n"
        "● Knowledge of data types: Number(integer, floating point), boolean, sequence\n"
        "● Operators: arithmetic operators, relational operators, logical operators\n"
    )

    res = parse_syllabus_text(text)
    assert len(res.units) == 1
    u = res.units[0]
    assert u.name == "Computational Thinking and Programming"
    assert len(u.topics) == 4
    assert u.topics == [
        "Introduction to Problem-solving",
        "Familiarization with the basics of Python programming",
        "Knowledge of data types",
        "Operators",
    ]


def test_parser_chemistry_unit_9_excerpt_with_note() -> None:
    """Chemistry Unit 9 Hydrocarbons extracts prose topics and excludes Note block from topics."""
    from backend.app.ai.services.syllabus_parser import parse_syllabus_text

    text = """
    Unit 9: Hydrocarbons
    Classification, Alkanes, Alkenes, Alkynes, Aromatic Hydrocarbon, Carcinogenic and Toxicity.

    Note: The following topics are included in the syllabus but will be assessed only formatively to reinforce understanding without adding to summative assessments. This reduces academic stress while ensuring meaningful learning. Schools can integrate these with existing chapters as they align well with related concepts. These are not to be evaluated in school -based internal assessments or year -end examinations.

    1. Free radical mechanism of halogenation, combustion and pyrolysis.
    """
    res = parse_syllabus_text(text)
    assert len(res.units) == 1
    u = res.units[0]
    assert u.name == "Hydrocarbons"
    assert u.topics == [
        "Classification",
        "Alkanes",
        "Alkenes",
        "Alkynes",
        "Aromatic Hydrocarbon",
        "Carcinogenic and Toxicity",
    ]
    assert "Free radical mechanism of halogenation" not in u.topics
    assert "Free radical mechanism" in u.description
    assert "school-based" in u.description


def test_parser_chemistry_unit_19_biomolecules_excerpt_with_note() -> None:
    """Chemistry Biomolecules extracts prose topics and keeps Note text in description only."""
    from backend.app.ai.services.syllabus_parser import parse_syllabus_text

    text = """
    Unit 10: Biomolecules
    Carbohydrates. Proteins , Enzymes, Vitamins Nucleic Acids, Hormones

    Note: The following topics are included in the syllabus but will be assessed only formatively to reinforce understanding without adding to summative assessments. This reduces academic stress while ensuring meaningful learning. Schools can integrate these with existing chapters as they align well with related concepts. These are not to be evaluated in school -based internal assessments or year -end examinations.

    1. General introduction to DNA and RNA.
    """
    res = parse_syllabus_text(text)
    assert len(res.units) == 1
    u = res.units[0]
    assert u.name == "Biomolecules"
    assert u.topics == [
        "Carbohydrates",
        "Proteins",
        "Enzymes",
        "Vitamins Nucleic Acids",
        "Hormones",
    ]
    assert "General introduction to DNA and RNA" not in u.topics
    assert "General introduction" in u.description


def test_parser_midline_note_handling() -> None:
    """'Note:' starting mid-line leaves prior text in unit content and subsequent text in description only."""
    from backend.app.ai.services.syllabus_parser import parse_syllabus_text

    text = """
    Unit 1: Thermodynamics
    Concepts of system, types of systems, surroundings. Note: First law of thermodynamics is evaluated formatively only.
    1. Mathematical formulation of first law.
    """
    res = parse_syllabus_text(text)
    assert len(res.units) == 1
    u = res.units[0]
    assert u.topics == ["Concepts of system", "types of systems", "surroundings"]
    assert "First law of thermodynamics" not in u.topics
    assert "Mathematical formulation" not in u.topics
    assert "First law of thermodynamics is evaluated formatively only" in u.description


def test_parser_class_header_traps_and_multiclass_prefixing() -> None:
    """Class header traps must NOT trigger class switching; real CLASS XI/XII in combined PDF prefixes units."""
    from backend.app.ai.services.syllabus_parser import parse_syllabus_text

    # 1. Traps: single class or references must NOT prefix unit names
    trap_text = """
    CLASSES XI-XII (2026-27)
    Class-XI, Published by NCERT
    Computer Science- Class XI
    QUESTION PAPER DESIGN CLASSES XI & XII

    Unit 1: Single Class Unit
    Topic A, Topic B, Topic C.
    """
    res_single = parse_syllabus_text(trap_text)
    assert len(res_single.units) == 1
    assert res_single.units[0].name == "Single Class Unit"

    # 2. Real combined PDF with both Class XI and Class XII prefixes with 'Class XII – <unit name>'
    multiclass_text = """
    CLASS XI (2025-26)
    Unit 1: Computer Systems
    Hardware, Software, Firmware.

    CLASS XII (2025-26)
    Unit 1: Computational Thinking
    Functions, Recursion, Files.
    """
    res_multi = parse_syllabus_text(multiclass_text)
    assert len(res_multi.units) == 2
    assert res_multi.units[0].name == "Class XI – Computer Systems"
    assert res_multi.units[1].name == "Class XII – Computational Thinking"


def test_parser_long_bullet_with_parentheses_and_smart_truncation() -> None:
    """Long bullet names are cut at word boundary before open parenthesis, never mid-word."""
    from backend.app.ai.services.syllabus_parser import parse_syllabus_text

    text = """
    Unit 1: File Operations
    ● Introduction to files, types of files (Text file, Binary file, CSV file), relative and absolute paths
    ● Some Long Topic Exceeding One Hundred Characters In Overall Length (With Additional Details In Parentheses That Should Be Cut Cleanly) And More
    """
    res = parse_syllabus_text(text)
    u = res.units[0]
    assert len(u.topics) == 2
    # Bullet 1: ~97 chars, parentheses closed -> smart truncation capped at word boundary
    assert "Introduction to files" in u.topics[0]
    assert not u.topics[0].endswith("re")  # Never ends in mid-word "...CSV file), re"
    # Bullet 2: cuts before open '(' without unclosed parenthesis
    assert "(" not in u.topics[1]
    assert u.topics[1].endswith("…")


def test_parser_trailing_page_number_stripped_from_description() -> None:
    """Trailing 1-3 digit page numbers at the end of descriptions after periods or words are stripped."""
    from backend.app.ai.services.syllabus_parser import parse_syllabus_text

    text = """
    Unit 1: Chemical Bonding
    Hydrogen Bonding. 3
    """
    res = parse_syllabus_text(text)
    u = res.units[0]
    assert u.description == "Hydrogen Bonding."
    assert not u.description.endswith("3")


def test_parser_glyph_split_class_headers_and_plain_text() -> None:
    """Class headers with glyph-split spaces like 'CLASS XI I' or 'CLASS X II' are normalized
    and yield the exact same 'Class XI –' and 'Class XII –' prefixes as layout mode."""
    from pathlib import Path
    from pypdf import PdfReader
    from backend.app.ai.services.syllabus_parser import parse_syllabus_text

    text = """
    CLASS XI
    Unit 1: Foundations
    Item 1, Item 2.

    CLASS XI I
    Unit 1: Advanced Topics
    Topic X, Topic Y.
    """
    res = parse_syllabus_text(text)
    assert len(res.units) == 2
    assert res.units[0].name == "Class XI – Foundations"
    assert res.units[1].name == "Class XII – Advanced Topics"

    text2 = """
    CLASS XI
    Unit 1: Foundations
    Item 1, Item 2.

    CLASS X II
    Unit 1: Advanced Topics
    Topic X, Topic Y.
    """
    res2 = parse_syllabus_text(text2)
    assert res2.units[1].name == "Class XII – Advanced Topics"

    chem_pdf = Path(r"C:\Users\prana\Downloads\Chemistry_SecP2_2026-27.pdf")
    if chem_pdf.exists():
        reader = PdfReader(str(chem_pdf))
        plain_text = "\n".join(p.extract_text() or "" for p in reader.pages)
        res_plain = parse_syllabus_text(plain_text)
        assert res_plain.units[0].name.startswith("Class XI – ")
        assert res_plain.units[-1].name.startswith("Class XII – ")


def test_parser_unit_header_rejections_and_valid_roman_numerals() -> None:
    """Marks headers and invalid tokens must not match; real unit roman numerals must match."""
    from backend.app.ai.services.syllabus_parser import parse_syllabus_text

    text = """
    Unit Chapters Marks
    23 Chapter –1: Units and Measurements
    Unit Marks
    Unit Mix
    Unit Name
    UNIT / CHAPTERS / MARKS

    Unit–I Physical World and Measurement
    Chapter –1: Units and Measurements
    Need for measurement: Units of measurement; systems of units; SI units.
    """
    res = parse_syllabus_text(text)
    # None of "Unit Chapters Marks", "Unit Marks", "Unit Mix", "Unit Name", "UNIT / CHAPTERS / MARKS" became units
    assert len(res.units) == 1
    assert res.units[0].name == "Physical World and Measurement"

    text2 = """
    UNIT-VIII
    Kinetic theory of gases, assumptions and pressure.

    Unit IV:
    Work, energy, power, kinetic energy.

    Unit 2:
    Motion in a straight line, uniform motion.
    """
    res2 = parse_syllabus_text(text2)
    assert len(res2.units) == 3
    assert res2.units[0].name == "Unit VIII"
    assert res2.units[1].name == "Unit IV"
    assert res2.units[2].name == "Unit 2"


def test_parser_physics_marks_table_and_real_units_excerpts() -> None:
    """Marks table pseudo-units are dropped; real units starting with Chapter–N are kept with Chapter-N stripped from topics."""
    from backend.app.ai.services.syllabus_parser import parse_syllabus_text

    text = """
    COURSE STRUCTURE
    Class XI - 2025 -26 (Theory)
    Time: 3 hrs. Max Marks: 70
    UNIT CHAPTERS MARKS
    Unit–I Physical World and Measurement
    23 Chapter –1: Units and Measurements
    Unit-II Kinematics
    Chapter –2: Motion in a Straight Line
    Chapter –3: Motion in a Plane
    Total 70

    Unit I: Physical World and Measurements
    Chapter –1: Units and Measurements
    Need for measurement: Units of measurement; systems of units; SI units, fundamental and
    derived units. significant figures , Determining the uncertainty in result . Dimensions of
    physical quantities, dimensional analysis and its applications.
    """
    res = parse_syllabus_text(text)
    # The marks table rows are dropped, only the real Unit I is kept
    assert len(res.units) == 1
    u = res.units[0]
    assert u.name == "Physical World and Measurements"
    assert "Chapter–1" not in u.topics
    assert "Chapter 1" not in u.topics
    assert "Chapter –1" not in u.topics
    assert "Units and Measurements" in u.topics
    assert "Need for measurement" in u.topics
    assert "systems of units" in u.topics
    assert "SI units" in u.topics
    assert "fundamental and derived units" in u.topics
    assert "significant figures" in u.topics
    assert "Determining the uncertainty in result" in u.topics
    assert "Dimensions of physical quantities" in u.topics
    assert "dimensional analysis and its applications" in u.topics
    # Description preserves the full raw text including Chapter label
    assert "Chapter –1: Units and Measurements" in u.description or "Chapter" in u.description


def test_parser_topic_name_formatting_and_number_stripping() -> None:
    """Trailing/leading numbers and Chapter–N: labels are stripped from topic names."""
    from backend.app.ai.services.syllabus_parser import _format_topic_name

    assert _format_topic_name("Chapter –1: Units and Measurements") == "Units and Measurements"
    assert _format_topic_name("23 Chapter –1: Units and Measurements") == "Units and Measurements"
    assert _format_topic_name("Chapter –1") == ""
    assert _format_topic_name("Chapter 1.") == ""
    assert _format_topic_name("Motion in a Plane 23") == "Motion in a Plane"
    assert (
        _format_topic_name("Chapter-14: Semiconductor Electronics: Materials, Devices and Simple Circuits")
        == "Semiconductor Electronics"
    )


def test_parser_chemistry_and_cs_counts_unaffected() -> None:
    """Chemistry and Computer Science PDFs parse identically with 19 and 6 units."""
    from pathlib import Path
    from backend.app.ai.services.syllabus_parser import parse_document

    chem_p = Path(r"C:\Users\prana\Downloads\Chemistry_SecP2_2026-27.pdf")
    cs_p = Path(r"C:\Users\prana\Downloads\Computer_Science_SrSec_2025-26.pdf")
    if chem_p.exists():
        chem_res = parse_document(chem_p)
        assert len(chem_res.units) == 19
        assert len(chem_res.topics) == 138
    if cs_p.exists():
        cs_res = parse_document(cs_p)
        assert len(cs_res.units) == 6
        assert len(cs_res.topics) == 48













