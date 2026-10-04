"""Tests for token pacing, max_tokens, finish_reason, non-tripping 429, chunked generation, and backup questions retry."""
from __future__ import annotations

import json
import logging
import threading
import time
from unittest import mock

import pytest
import requests

from backend.ai.hybrid_engine import generate_question_batch, regenerate_fallback_questions
from backend.ai.llm_client import (
    GLOBAL_TOKEN_PACER,
    BaseLLMClient,
    GenerationCancelledError,
    LocalFallbackLLMClient,
    OpenAICompatibleLLMClient,
    TokenPacer,
)
from backend.app.schemas import QuestionGenerationRequest, QuestionModel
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


def test_token_pacer_sliding_window_reservation_and_commit() -> None:
    """TokenPacer tracks tokens in sliding 60s window, allows reservation and commit."""
    pacer = TokenPacer(tpm_limit=1000)
    pacer.reset()

    # Reserve 300 tokens
    res_id = pacer.wait_and_reserve(300, max_wait_seconds=1.0)
    assert pacer.current_tokens_used() == 300

    # Commit real usage of 250 tokens
    pacer.commit(res_id, 250)
    assert pacer.current_tokens_used() == 250

    # Reserve another 500 tokens (total 750 <= 1000)
    res_id2 = pacer.wait_and_reserve(500, max_wait_seconds=1.0)
    assert pacer.current_tokens_used() == 750

    # Commit 400
    pacer.commit(res_id2, 400)
    assert pacer.current_tokens_used() == 650

    # Test thread safety with concurrent reservations
    threads = []
    def worker():
        rid = pacer.wait_and_reserve(10, max_wait_seconds=1.0)
        pacer.commit(rid, 10)

    for _ in range(10):
        t = threading.Thread(target=worker)
        threads.append(t)
        t.start()
    for t in threads:
        t.join()

    assert pacer.current_tokens_used() == 750


def test_token_pacer_prunes_expired_entries() -> None:
    """Entries older than 60s are pruned from window total."""
    pacer = TokenPacer(tpm_limit=5000)
    pacer.reset()

    # Manually inject an old entry from 65 seconds ago
    old_time = time.monotonic() - 65.0
    with pacer._lock:
        pacer._window.append([old_time, 2000, "old_res"])

    assert pacer.current_tokens_used() == 0


def test_openai_client_reasoning_effort_and_max_tokens() -> None:
    """OpenAICompatibleLLMClient passes max_tokens and reasoning_effort='low' for supported models."""
    pacer = TokenPacer(tpm_limit=10000)
    client = OpenAICompatibleLLMClient(
        provider="groq",
        api_key="test-key",
        model="llama-3.3-70b-versatile",
        token_pacer=pacer,
    )

    recorded_payloads = []

    class MockResp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self):
            return {
                "choices": [{"message": {"content": "What is round robin scheduling?"}, "finish_reason": "stop"}],
                "usage": {"total_tokens": 85},
            }

    def fake_post(url, headers, json, timeout):
        recorded_payloads.append(json)
        return MockResp()

    with mock.patch("backend.ai.llm_client.requests.post", side_effect=fake_post):
        res = client.generate_text("Generate a question on scheduling", max_tokens=700)

    assert res == "What is round robin scheduling?"
    assert len(recorded_payloads) == 1
    assert recorded_payloads[0]["max_tokens"] == 700
    assert recorded_payloads[0].get("reasoning_effort") == "low"
    assert pacer.current_tokens_used() == 85


def test_openai_client_retries_without_reasoning_effort_if_unsupported() -> None:
    """If provider returns 400 indicating reasoning_effort is unsupported, retries without it."""
    client = OpenAICompatibleLLMClient(
        provider="openai",
        api_key="test-key",
        model="gpt-4o-mini",
    )
    client._reasoning_effort_supported = True

    calls = []

    class Mock400Resp:
        status_code = 400
        text = "Unsupported parameter: 'reasoning_effort' is not supported with this model."
        def raise_for_status(self):
            raise requests.HTTPError(self.text)
        def json(self):
            return {"error": {"message": self.text}}

    class Mock200Resp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self):
            return {
                "choices": [{"message": {"content": "Explain process scheduling in OS."}, "finish_reason": "stop"}],
                "usage": {"total_tokens": 50},
            }

    def fake_post(url, headers, json, timeout):
        calls.append(dict(json))
        if len(calls) == 1:
            return Mock400Resp()
        return Mock200Resp()

    with mock.patch("backend.ai.llm_client.requests.post", side_effect=fake_post):
        res = client.generate_text("Explain scheduling", max_tokens=500)

    assert res == "Explain process scheduling in OS."
    assert len(calls) == 2
    assert "reasoning_effort" in calls[0]
    assert "reasoning_effort" not in calls[1]
    assert client._reasoning_effort_supported is False


def test_finish_reason_length_treated_as_call_failure_without_tripping_breaker() -> None:
    """When finish_reason == 'length', treat as failure for that call, fall back, breaker stays intact."""
    client = OpenAICompatibleLLMClient(
        provider="groq",
        api_key="test-key",
        model="llama-3.1-8b-instant",
    )

    class MockLengthResp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self):
            return {
                "choices": [{"message": {"content": "This question was truncated mid-sent"}, "finish_reason": "length"}],
                "usage": {"total_tokens": 500},
            }

    with mock.patch("backend.ai.llm_client.requests.post", return_value=MockLengthResp()):
        res = client.generate_text("Topic: Memory Management\nGenerate a question", max_tokens=500)

    # Must use local fallback
    assert "Explain the concept of" in res
    assert client.used_fallback is True
    # Breaker must NOT be tripped
    assert client.circuit_breaker_tripped is False


def test_empty_response_treated_as_call_failure_without_tripping_breaker() -> None:
    """When content is empty, treat as failure for that call, fall back, breaker stays intact."""
    client = OpenAICompatibleLLMClient(
        provider="groq",
        api_key="test-key",
        model="llama-3.1-8b-instant",
    )

    class MockEmptyResp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self):
            return {
                "choices": [{"message": {"content": "   "}, "finish_reason": "stop"}],
                "usage": {"total_tokens": 10},
            }

    with mock.patch("backend.ai.llm_client.requests.post", return_value=MockEmptyResp()):
        res = client.generate_text("Topic: Deadlocks\nGenerate question", max_tokens=500)

    assert "Explain the concept of" in res
    assert client.used_fallback is True
    assert client.circuit_breaker_tripped is False


def test_429_rate_limit_retries_once_and_never_trips_breaker() -> None:
    """HTTP 429 reads Retry-After (capped at 20s), retries once, and NEVER trips circuit breaker."""
    client = OpenAICompatibleLLMClient(
        provider="groq",
        api_key="test-key",
        model="llama-3.1-8b-instant",
        min_interval=0.0,
    )

    class Mock429Resp:
        status_code = 429
        headers = {"Retry-After": "25"}  # Should be capped at 20s
        text = "Rate limit reached"
        def raise_for_status(self):
            raise requests.HTTPError("429 Rate Limit")
        def json(self):
            return {"error": {"message": "Rate limit reached"}}

    slept_durations = []
    fake_clock = [1000.0]
    def fake_time():
        return fake_clock[0]
    def fake_sleep(duration):
        slept_durations.append(duration)
        fake_clock[0] += duration

    call_count = 0
    def fake_post(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        return Mock429Resp()

    with mock.patch("backend.ai.llm_client.requests.post", side_effect=fake_post):
        with mock.patch("backend.ai.llm_client.time.sleep", side_effect=fake_sleep):
            with mock.patch("backend.ai.llm_client.time.time", side_effect=fake_time):
                res = client.generate_text("Topic: CPU Scheduling", max_tokens=500)

    # 1 initial + 1 retry = 2 calls
    assert call_count == 2
    # Capped at 20s and sliced in <=0.5s intervals
    assert pytest.approx(sum(slept_durations)) == 20.0
    assert all(d <= 0.5 for d in slept_durations)
    assert client.rate_limited is True
    assert client.used_fallback is True
    # Breaker must NOT be tripped
    assert client.circuit_breaker_tripped is False
    assert "Explain the concept of" in res


def test_generation_source_metadata_tags() -> None:
    """Generated questions have source='hybrid' and metadata['generation_source'] in {'llm', 'fallback'}."""
    # Test fallback path
    req = QuestionGenerationRequest(
        subject="Computer Science",
        syllabus={"units": [{"name": "Unit 1", "topics": ["Processes"]}]},
        blueprint={
            "subject": "Computer Science",
            "total_marks": 5,
            "sections": [{
                "name": "Section A",
                "question_type": "SHORT_ANSWER",
                "marks_per_question": 5,
                "required_question_count": 1,
            }],
        },
        question_count=1,
        existing_questions=[],
    )

    # Use local fallback client
    with mock.patch("backend.ai.hybrid_engine.get_llm_client", return_value=LocalFallbackLLMClient()):
        questions = generate_question_batch(req)

    assert len(questions) == 1
    assert questions[0].source == "hybrid"
    assert questions[0].metadata["generation_source"] == "fallback"
    assert questions[0].metadata["used_local_fallback"] is True

    # Test LLM path
    class FakeLLM:
        used_fallback = False
        rate_limited = False
        circuit_breaker_tripped = False

        def generate_text(self, prompt, **kwargs):
            return "Explain CPU process scheduling mechanisms."

    with mock.patch("backend.ai.hybrid_engine.get_llm_client", return_value=FakeLLM()):
        llm_questions = generate_question_batch(req)

    assert len(llm_questions) == 1
    assert llm_questions[0].source == "hybrid"
    assert llm_questions[0].metadata["generation_source"] == "llm"
    assert llm_questions[0].metadata["used_local_fallback"] is False


def test_chunked_generation_with_time_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """generate_question_batch stops when max_wall_clock_seconds reached and returns partial batch."""
    req = QuestionGenerationRequest(
        subject="Computer Science",
        syllabus={"units": [{"name": "Unit 1", "topics": ["P1", "P2", "P3", "P4"]}]},
        blueprint={
            "subject": "Computer Science",
            "total_marks": 20,
            "sections": [{
                "name": "Section A",
                "question_type": "SHORT_ANSWER",
                "marks_per_question": 5,
                "required_question_count": 4,
            }],
        },
        question_count=4,
        existing_questions=[],
    )

    clock = [100.0]
    monkeypatch.setenv("LLM_BATCH_SIZE", "1")
    monkeypatch.setattr("time.monotonic", lambda: clock[0])
    monkeypatch.setattr("backend.ai.hybrid_engine.time.monotonic", lambda: clock[0])
    monkeypatch.setattr("time.sleep", lambda s: None)

    class ControlledTimeLLMClient(LocalFallbackLLMClient):
        def generate_text(self, prompt, **kwargs):
            clock[0] += 5.0
            return f"Distinct question on topic: {prompt[:35]}"

    fake_client = ControlledTimeLLMClient()
    monkeypatch.setattr("backend.ai.hybrid_engine.get_llm_client", lambda: fake_client)

    # First chunk with 7.0s budget: slot 1 starts at 0s, takes 5s -> elapsed 5s < 7s;
    # slot 2 starts at 5s, takes 5s -> elapsed 10s >= 7s. Stops after 2 questions.
    chunk1 = generate_question_batch(
        req,
        max_wall_clock_seconds=7.0,
    )
    assert len(chunk1) == 2
    assert len(chunk1) < 4

    # Second chunk resumes with existing questions and completes the batch
    chunk2 = generate_question_batch(
        req,
        existing_generated=chunk1,
        max_wall_clock_seconds=20.0,
    )
    assert len(chunk2) == 4
    assert chunk2[0].id == chunk1[0].id
    assert chunk2[1].id == chunk1[1].id
    # Assert all 4 questions are unique (no duplicates)
    assert len({q.id for q in chunk2}) == 4
    assert len({q.question_text for q in chunk2}) == 4


def test_regenerate_fallback_questions_touches_only_fallback() -> None:
    """regenerate_fallback_questions re-runs generation ONLY for questions marked 'fallback'."""
    q_llm = QuestionModel(
        id="q1",
        question_text="Original LLM question that must not be changed.",
        question_type="SHORT_ANSWER",
        marks=5,
        section_name="Section A",
        question_number=1,
        unit="Unit 1",
        topic="Topic 1",
        source="hybrid",
        validation_status="valid",
        metadata={"generation_source": "llm", "used_local_fallback": False},
    )
    q_fallback = QuestionModel(
        id="q2",
        question_text="Explain Topic 2 in the context of Unit 1.",
        question_type="SHORT_ANSWER",
        marks=5,
        section_name="Section A",
        question_number=2,
        unit="Unit 1",
        topic="Topic 2",
        source="hybrid",
        validation_status="valid",
        metadata={"generation_source": "fallback", "used_local_fallback": True},
    )

    questions = [q_llm, q_fallback]
    blueprint = {
        "subject": "CS",
        "sections": [{"name": "Section A", "required_question_count": 2}],
    }
    syllabus = {"units": [{"name": "Unit 1", "topics": ["Topic 1", "Topic 2"]}]}

    class SuccessLLMClient(LocalFallbackLLMClient):
        def __init__(self):
            super().__init__()
            self.used_fallback = False
        def generate_text(self, prompt, **kwargs):
            return "How does Topic 2 provide isolation in modern operating systems?"

    with mock.patch("backend.ai.hybrid_engine.get_llm_client", return_value=SuccessLLMClient()):
        updated, retried, succeeded = regenerate_fallback_questions(
            questions, blueprint, syllabus, max_wall_clock_seconds=10.0
        )

    assert retried == 1
    assert succeeded == 1
    assert len(updated) == 2
    # Q1 was untouched
    assert updated[0].question_text == "Original LLM question that must not be changed."
    assert updated[0].metadata["generation_source"] == "llm"
    # Q2 was replaced
    assert updated[1].question_text == "How does Topic 2 provide isolation in modern operating systems?"
    assert updated[1].metadata["generation_source"] == "llm"
    assert updated[1].metadata["used_local_fallback"] is False


def test_flask_chunked_generate_and_retry_fallback_routes(client, monkeypatch) -> None:
    """Test full Flask flow for chunked generation progress, session lock, and retry-fallback endpoint."""
    with open("data/sample/syllabus.txt", "rb") as f:
        client.post(
            "/upload",
            data={"file": (f, "syllabus.txt"), "subject": "Operating Systems"},
            follow_redirects=True,
        )

    blueprint_payload = {
        "institution": "Tech University",
        "exam_name": "Midterms",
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
        "sections": [{
            "name": "Section A",
            "question_type": "SHORT_ANSWER",
            "required_question_count": 2,
            "marks_per_question": 5,
            "difficulty": "MEDIUM",
            "bloom_level": "UNDERSTAND",
        }],
    }
    client.post("/blueprint/validate", json={"blueprint": blueprint_payload})

    # Call /generate
    r_gen = client.post("/generate", json={"restart": True})
    assert r_gen.status_code == 200
    data = r_gen.get_json()
    assert data["status"] == "ok"
    assert data["completed"] == 2
    assert data["total"] == 2

    # GET /review should load correctly and show fallback banner with retry button if fallback used
    r_rev = client.get("/review")
    assert r_rev.status_code == 200
    assert "Tech University" in r_rev.text

    # Test /generate/retry-fallback endpoint
    r_retry = client.post("/generate/retry-fallback", json={})
    assert r_retry.status_code == 200
    retry_data = r_retry.get_json()
    assert retry_data["status"] == "ok"
    assert "retried_count" in retry_data

    # Test /generate/cancel endpoint
    r_cancel = client.post("/generate/cancel", json={})
    assert r_cancel.status_code == 200
    assert r_cancel.get_json()["status"] == "cancelled"


def test_cancel_during_token_pacer_wait_stops_within_2s() -> None:
    """Cancellation callback honoured inside TokenPacer wait, raising within ~2s."""
    pacer = TokenPacer(tpm_limit=500)
    # Fill window with 500 tokens
    pacer.wait_and_reserve(500)

    start = time.monotonic()
    cancelled = False

    def cancel_check():
        return cancelled

    def trigger_cancel():
        time.sleep(0.3)
        nonlocal cancelled
        cancelled = True

    t = threading.Thread(target=trigger_cancel)
    t.start()

    with pytest.raises(GenerationCancelledError):
        pacer.wait_and_reserve(500, max_wait_seconds=30.0, check_cancelled=cancel_check)

    duration = time.monotonic() - start
    t.join()
    assert duration < 2.0


def test_cancel_during_min_interval_sleep_stops_within_2s() -> None:
    """Cancellation callback honoured inside min_interval pacing sleep, raising within ~2s."""
    client = OpenAICompatibleLLMClient(
        provider="groq",
        api_key="test-key",
        model="llama-3.1-8b-instant",
        min_interval=5.0,  # 5s sleep needed
    )
    client._last_call_time = time.time()  # simulated previous call just now

    start = time.monotonic()
    cancelled = False

    def cancel_check():
        return cancelled

    def trigger_cancel():
        time.sleep(0.3)
        nonlocal cancelled
        cancelled = True

    t = threading.Thread(target=trigger_cancel)
    t.start()

    with mock.patch("backend.ai.llm_client.requests.post"):
        with pytest.raises(GenerationCancelledError):
            client.generate_text("test prompt", check_cancelled=cancel_check)

    duration = time.monotonic() - start
    t.join()
    assert duration < 2.0


def test_cancel_during_429_retry_after_sleep_stops_within_2s() -> None:
    """Cancellation callback honoured inside 429 Retry-After sleep (20s cap), raising within ~2s."""
    client = OpenAICompatibleLLMClient(
        provider="groq",
        api_key="test-key",
        model="llama-3.1-8b-instant",
        min_interval=0.0,
    )

    class Mock429Resp:
        status_code = 429
        headers = {"Retry-After": "20"}
        text = "Rate limited"
        def raise_for_status(self):
            raise requests.HTTPError("429")
        def json(self):
            return {"error": {"message": "Rate limited"}}

    start = time.monotonic()
    cancelled = False

    def cancel_check():
        return cancelled

    def trigger_cancel():
        time.sleep(0.3)
        nonlocal cancelled
        cancelled = True

    t = threading.Thread(target=trigger_cancel)
    t.start()

    with mock.patch("backend.ai.llm_client.requests.post", return_value=Mock429Resp()):
        with pytest.raises(GenerationCancelledError):
            client.generate_text("test prompt", check_cancelled=cancel_check)

    duration = time.monotonic() - start
    t.join()
    assert duration < 2.0


def test_cancel_during_retry_backup_flow(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cancellation callback is honoured in regenerate_fallback_questions."""
    monkeypatch.setenv("LLM_BATCH_SIZE", "1")
    questions = [
        QuestionModel(
            id=f"q{i}",
            question_text=f"Fallback question {i}",
            question_type="SHORT_ANSWER",
            marks=5,
            section_name="Section A",
            question_number=i,
            unit="Unit 1",
            topic=f"Topic {i}",
            source="hybrid",
            validation_status="valid",
            metadata={"generation_source": "fallback", "used_local_fallback": True},
        )
        for i in range(1, 5)
    ]
    blueprint = {
        "subject": "CS",
        "total_marks": 20,
        "sections": [{
            "name": "Section A",
            "question_type": "SHORT_ANSWER",
            "required_question_count": 4,
            "marks_per_question": 5,
        }],
    }
    syllabus = {"units": [{"name": "Unit 1", "topics": [f"Topic {i}" for i in range(1, 5)]}]}

    call_count = 0
    def cancel_after_one():
        nonlocal call_count
        call_count += 1
        return call_count > 1

    with mock.patch("backend.ai.hybrid_engine.get_llm_client", return_value=LocalFallbackLLMClient()):
        updated, retried, succeeded = regenerate_fallback_questions(
            questions, blueprint, syllabus, check_cancelled=cancel_after_one
        )
    # Stopped early because cancelled
    assert retried <= 2


def test_conditional_state_writes_cancel_always_wins(client) -> None:
    """When cancel is persisted in DB, in-flight chunk state write yields to cancel (cancel always wins)."""
    with open("data/sample/syllabus.txt", "rb") as f:
        client.post(
            "/upload",
            data={"file": (f, "syllabus.txt"), "subject": "Operating Systems"},
            follow_redirects=True,
        )

    blueprint_payload = {
        "institution": "Tech University",
        "exam_name": "Midterms",
        "academic_session": "2025-26",
        "subject": "Operating Systems",
        "total_marks": 10,
        "sections": [{
            "name": "Section A",
            "question_type": "SHORT_ANSWER",
            "required_question_count": 2,
            "marks_per_question": 5,
        }],
    }
    client.post("/blueprint/validate", json={"blueprint": blueprint_payload})

    with client.session_transaction() as sess:
        sid = sess["sid"]
    store = client.application.session_store

    # Pre-set generation state as cancelled in the DB
    store.put(sid, "generation_state", {
        "status": "cancelled",
        "cancelled": True,
        "completed_count": 1,
        "total_count": 2,
    })

    # In-flight chunk finishing / calling /generate
    r = client.post("/generate", json={"restart": False})
    data = r.get_json()
    assert data["status"] == "cancelled"

    # Verify stored state was NOT overwritten with 'in_progress' or 'completed'
    state_in_db = store.get(sid, "generation_state")
    assert state_in_db["status"] == "cancelled"
    assert state_in_db["cancelled"] is True


def test_reload_after_cancel_does_not_resume(client) -> None:
    """Review page renders data-status='cancelled' and data-cancelled='true', so reload does not auto-resume."""
    with open("data/sample/syllabus.txt", "rb") as f:
        client.post(
            "/upload",
            data={"file": (f, "syllabus.txt"), "subject": "Operating Systems"},
            follow_redirects=True,
        )

    blueprint_payload = {
        "institution": "Tech University",
        "subject": "Operating Systems",
        "total_marks": 10,
        "sections": [{
            "name": "Section A",
            "question_type": "SHORT_ANSWER",
            "required_question_count": 2,
            "marks_per_question": 5,
        }],
    }
    client.post("/blueprint/validate", json={"blueprint": blueprint_payload})

    with client.session_transaction() as sess:
        sid = sess["sid"]
    store = client.application.session_store

    store.put(sid, "generation_state", {
        "status": "cancelled",
        "cancelled": True,
        "completed_count": 1,
        "total_count": 2,
    })

    resp = client.get("/review")
    assert resp.status_code == 200
    assert 'data-status="cancelled"' in resp.text
    assert 'data-cancelled="true"' in resp.text


def test_stale_lock_expires_after_2_minutes(client) -> None:
    """Lock older than 120s without heartbeat is ignored as stale and cleared."""
    with open("data/sample/syllabus.txt", "rb") as f:
        client.post(
            "/upload",
            data={"file": (f, "syllabus.txt"), "subject": "Operating Systems"},
            follow_redirects=True,
        )

    blueprint_payload = {
        "institution": "Tech University",
        "subject": "Operating Systems",
        "total_marks": 5,
        "sections": [{
            "name": "Section A",
            "question_type": "SHORT_ANSWER",
            "required_question_count": 1,
            "marks_per_question": 5,
        }],
    }
    client.post("/blueprint/validate", json={"blueprint": blueprint_payload})

    with client.session_transaction() as sess:
        sid = sess["sid"]
    store = client.application.session_store

    # Put a stale lock from 130s ago
    store.put(sid, "generation_state", {
        "status": "in_progress",
        "completed_count": 0,
        "total_count": 1,
        "locked_at": time.time() - 130.0,
        "heartbeat_at": time.time() - 130.0,
        "cancelled": False,
    })

    # Calling /generate should NOT return 'already in progress' but proceed
    r = client.post("/generate", json={"restart": False})
    data = r.get_json()
    assert r.status_code == 200
    assert data["status"] in ("ok", "in_progress")
    assert data.get("message") != "Generation already in progress (0 of 1)."


def test_resume_and_start_over_leave_no_lock_behind(client) -> None:
    """'Resume' continues from saved questions, 'Start over' clears state, and neither leaves a lock."""
    with open("data/sample/syllabus.txt", "rb") as f:
        client.post(
            "/upload",
            data={"file": (f, "syllabus.txt"), "subject": "Operating Systems"},
            follow_redirects=True,
        )

    blueprint_payload = {
        "institution": "Tech University",
        "subject": "Operating Systems",
        "total_marks": 10,
        "sections": [{
            "name": "Section A",
            "question_type": "SHORT_ANSWER",
            "required_question_count": 2,
            "marks_per_question": 5,
        }],
    }
    client.post("/blueprint/validate", json={"blueprint": blueprint_payload})

    with client.session_transaction() as sess:
        sid = sess["sid"]
    store = client.application.session_store

    syl = store.get(sid, "syllabus")
    unit_name = syl["units"][0]["name"]
    topic_name = syl["units"][0]["topics"][0]

    # Put 1 saved question in cancelled state
    saved_q = {
        "id": "q1",
        "question_text": "Saved question 1",
        "question_type": "SHORT_ANSWER",
        "marks": 5,
        "section_name": "Section A",
        "question_number": 1,
        "unit": unit_name,
        "topic": topic_name,
        "source": "hybrid",
        "validation_status": "valid",
        "metadata": {"generation_source": "llm"},
    }
    store.put(sid, "generated_questions", [saved_q])
    store.put(sid, "generation_state", {
        "status": "cancelled",
        "cancelled": True,
        "completed_count": 1,
        "total_count": 2,
    })

    # 1. Resume (call /generate with restart=False, resume=True)
    r_resume = client.post("/generate", json={"restart": False, "resume": True})
    assert r_resume.status_code == 200
    data_resume = r_resume.get_json()
    assert data_resume["completed"] == 2
    state_after_resume = store.get(sid, "generation_state")
    assert state_after_resume.get("locked_at") is None  # No lock left behind

    # 2. Start over (/generate/reset)
    r_reset = client.post("/generate/reset", json={})
    assert r_reset.status_code == 200
    assert store.get(sid, "generation_state") is None
    assert store.get(sid, "generated_questions") is None
    assert store.get(sid, "assembled_paper") is None


def test_progress_bar_styling_var_accent(client) -> None:
    """Progress bar element uses var(--accent, #4f8ef7) and responsive container for 375px."""
    with open("data/sample/syllabus.txt", "rb") as f:
        client.post(
            "/upload",
            data={"file": (f, "syllabus.txt"), "subject": "Operating Systems"},
            follow_redirects=True,
        )

    blueprint_payload = {
        "institution": "Tech University",
        "subject": "Operating Systems",
        "total_marks": 5,
        "sections": [{
            "name": "Section A",
            "question_type": "SHORT_ANSWER",
            "required_question_count": 1,
            "marks_per_question": 5,
        }],
    }
    client.post("/blueprint/validate", json={"blueprint": blueprint_payload})

    resp = client.get("/review")
    assert resp.status_code == 200
    assert "var(--accent, #4f8ef7)" in resp.text
    assert 'id="generate-progress-bar"' in resp.text
    assert 'id="generate-progress-container"' in resp.text


def test_batch_of_4_returns_4_valid_items_one_call(monkeypatch: pytest.MonkeyPatch) -> None:
    """Batch of 4 returns 4 valid items -> 1 call, all tagged 'llm'."""
    monkeypatch.setenv("LLM_BATCH_SIZE", "4")
    req = QuestionGenerationRequest(
        subject="Mathematics",
        syllabus={"units": [{"name": "Calculus", "topics": ["Limits", "Derivatives", "Integrals", "Series"]}]},
        blueprint={
            "subject": "Mathematics",
            "total_marks": 20,
            "sections": [{
                "name": "Section A",
                "question_type": "SHORT_ANSWER",
                "marks_per_question": 5,
                "required_question_count": 4,
            }],
        },
        question_count=4,
        existing_questions=[],
    )

    call_count = 0
    class Batch4Client(BaseLLMClient):
        def generate_text(self, prompt: str, **kwargs: Any) -> str:
            nonlocal call_count
            call_count += 1
            return json.dumps([
                {"index": 1, "question": "Evaluate the limit of sin(x)/x as x approaches 0."},
                {"index": 2, "question": "Find the derivative of f(x) = x^3 - 4x + 1."},
                {"index": 3, "question": "Calculate the definite integral of e^x from 0 to 1."},
                {"index": 4, "question": "Determine if the harmonic series converges or diverges."},
            ])

    monkeypatch.setattr("backend.ai.hybrid_engine.get_llm_client", lambda: Batch4Client())
    questions = generate_question_batch(req)

    assert len(questions) == 4
    assert call_count == 1
    assert all(q.source == "hybrid" for q in questions)
    assert all(q.metadata.get("generation_source") == "llm" for q in questions)
    assert all(q.metadata.get("used_local_fallback") is False for q in questions)
    assert all(q.validation_status == "valid" for q in questions)


def test_batch_invalid_and_duplicate_items_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    """Array with 1 invalid and 1 duplicate item -> only those 2 retried, others untouched."""
    monkeypatch.setenv("LLM_BATCH_SIZE", "4")
    req = QuestionGenerationRequest(
        subject="Mathematics",
        syllabus={"units": [{"name": "Algebra", "topics": ["Matrices", "Vectors", "Determinants", "Eigenvalues"]}]},
        blueprint={
            "subject": "Mathematics",
            "total_marks": 20,
            "sections": [{
                "name": "Section A",
                "question_type": "SHORT_ANSWER",
                "marks_per_question": 5,
                "required_question_count": 4,
            }],
        },
        question_count=4,
        existing_questions=[],
    )

    calls = []
    class RetryClient(BaseLLMClient):
        def generate_text(self, prompt: str, **kwargs: Any) -> str:
            calls.append(prompt)
            if len(calls) == 1:
                return json.dumps([
                    {"index": 1, "question": "Explain matrix multiplication properties."},
                    {"index": 2, "question": ""},  # invalid (empty)
                    {"index": 3, "question": "Explain matrix multiplication properties."},  # duplicate of index 1
                    {"index": 4, "question": "Define the concept of eigenvalues in linear algebra."},
                ])
            # Retry call for items 2 and 3:
            return json.dumps([
                {"index": 1, "question": "Explain the geometric interpretation of dot products of vectors."},
                {"index": 2, "question": "Calculate the determinant of a 2x2 matrix."},
            ])

    monkeypatch.setattr("backend.ai.hybrid_engine.get_llm_client", lambda: RetryClient())
    questions = generate_question_batch(req)

    assert len(questions) == 4
    assert len(calls) == 2  # 1 initial batch + 1 retry batch
    assert all(q.metadata.get("generation_source") == "llm" for q in questions)
    assert len({q.question_text for q in questions}) == 4  # All 4 unique


def test_batch_truncated_json_salvage_and_halves_size(monkeypatch: pytest.MonkeyPatch) -> None:
    """Truncated JSON -> salvage complete items, batch size halves."""
    monkeypatch.setenv("LLM_BATCH_SIZE", "4")
    req = QuestionGenerationRequest(
        subject="Physics",
        syllabus={"units": [{"name": "Mechanics", "topics": ["Kinematics", "Dynamics", "Work", "Energy"]}]},
        blueprint={
            "subject": "Physics",
            "total_marks": 20,
            "sections": [{
                "name": "Section A",
                "question_type": "SHORT_ANSWER",
                "marks_per_question": 5,
                "required_question_count": 4,
            }],
        },
        question_count=4,
        existing_questions=[],
    )

    calls = 0
    class TruncatedClient(BaseLLMClient):
        def generate_text(self, prompt: str, **kwargs: Any) -> str:
            nonlocal calls
            calls += 1
            if calls == 1:
                self.last_finish_reason = "length"
                # Incomplete JSON truncated mid-stream after item 2
                return (
                    '[\n'
                    '  {"index": 1, "question": "Derive the kinematic equations for constant acceleration."},\n'
                    '  {"index": 2, "question": "State Newton\'s second law of motion with unit analysis."},\n'
                    '  {"index": 3, "question": "Explain the work-energy'
                )
            # Retry call completes the remaining items
            self.last_finish_reason = "stop"
            return json.dumps([
                {"index": 1, "question": "State the work-energy theorem and discuss its implications."},
                {"index": 2, "question": "Explain conservation of mechanical energy in isolated systems."},
            ])

    monkeypatch.setattr("backend.ai.hybrid_engine.get_llm_client", lambda: TruncatedClient())
    questions = generate_question_batch(req)

    assert len(questions) == 4
    # Item 1 and 2 salvaged from truncated stream
    assert "constant acceleration" in questions[0].question_text
    assert "Newton's second law" in questions[1].question_text
    # Item 3 and 4 generated in retry
    assert "work-energy" in questions[2].question_text.lower()
    assert "mechanical energy" in questions[3].question_text.lower()
    assert all(q.metadata.get("generation_source") == "llm" for q in questions)


def test_batch_size_one_rollback_regression(monkeypatch: pytest.MonkeyPatch) -> None:
    """LLM_BATCH_SIZE=1 -> identical call count and results to the old path (regression)."""
    monkeypatch.setenv("LLM_BATCH_SIZE", "1")
    req = QuestionGenerationRequest(
        subject="Computer Science",
        syllabus={"units": [{"name": "Unit 1", "topics": ["Process", "Thread"]}]},
        blueprint={
            "subject": "Computer Science",
            "total_marks": 10,
            "sections": [{
                "name": "Section A",
                "question_type": "SHORT_ANSWER",
                "marks_per_question": 5,
                "required_question_count": 2,
                "bloom_level": "UNDERSTAND",
            }],
        },
        question_count=2,
        existing_questions=[],
    )

    call_count = 0
    class SingleCallClient(BaseLLMClient):
        def generate_text(self, prompt: str, **kwargs: Any) -> str:
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return "Describe how processes manage virtual address spaces in modern operating systems."
            return "Analyze thread synchronization mechanisms and mutual exclusion primitives."

    monkeypatch.setattr("backend.ai.hybrid_engine.get_llm_client", lambda: SingleCallClient())
    questions = generate_question_batch(req)

    assert len(questions) == 2
    assert call_count == 2
    assert "processes" in questions[0].question_text.lower()
    assert "thread" in questions[1].question_text.lower()


def test_mcq_never_mixed_with_other_types(monkeypatch: pytest.MonkeyPatch) -> None:
    """MCQ never mixed with other types; each question keeps its own topic/unit/Bloom."""
    monkeypatch.setenv("LLM_BATCH_SIZE", "4")
    req = QuestionGenerationRequest(
        subject="Chemistry",
        syllabus={"units": [{"name": "Organic", "topics": ["Alkanes", "Alkenes", "Alkynes", "Benzene"]}]},
        blueprint={
            "subject": "Chemistry",
            "total_marks": 12,
            "sections": [
                {
                    "name": "Section A",
                    "question_type": "MCQ",
                    "marks_per_question": 1,
                    "required_question_count": 2,
                },
                {
                    "name": "Section B",
                    "question_type": "SHORT_ANSWER",
                    "marks_per_question": 5,
                    "required_question_count": 2,
                },
            ],
        },
        question_count=4,
        existing_questions=[],
    )

    batch_prompts = []
    class MixedCheckClient(BaseLLMClient):
        def generate_text(self, prompt: str, **kwargs: Any) -> str:
            batch_prompts.append(prompt)
            if "multiple choice questions (MCQs)" in prompt:
                return json.dumps([
                    {
                        "index": 1,
                        "question": "Which alkane has the formula CH4?",
                        "options": ["A) Methane", "B) Ethane", "C) Propane", "D) Butane"],
                        "correct_answer": "A) Methane",
                        "explanation": "Methane is CH4.",
                    },
                    {
                        "index": 2,
                        "question": "Which alkene contains a double bond?",
                        "options": ["A) Ethene", "B) Ethane", "C) Methane", "D) Propane"],
                        "correct_answer": "A) Ethene",
                        "explanation": "Ethene is C2H4.",
                    },
                ])
            else:
                return json.dumps([
                    {"index": 1, "question": "Describe the hybridization of alkynes."},
                    {"index": 2, "question": "Explain the aromatic stability of benzene."},
                ])

    monkeypatch.setattr("backend.ai.hybrid_engine.get_llm_client", lambda: MixedCheckClient())
    questions = generate_question_batch(req)

    assert len(questions) == 4
    assert len(batch_prompts) == 2
    assert "multiple choice questions" in batch_prompts[0]
    assert "concise exam questions" in batch_prompts[1]
    assert questions[0].question_type == "MCQ"
    assert questions[1].question_type == "MCQ"
    assert questions[2].question_type == "SHORT_ANSWER"
    assert questions[3].question_type == "SHORT_ANSWER"


def test_batch_cancel_stops_promptly(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cancel mid-batch stops within ~2s."""
    monkeypatch.setenv("LLM_BATCH_SIZE", "4")
    req = QuestionGenerationRequest(
        subject="Physics",
        syllabus={"units": [{"name": "Optics", "topics": ["Reflection", "Refraction", "Diffraction", "Polarization"]}]},
        blueprint={
            "subject": "Physics",
            "total_marks": 20,
            "sections": [{
                "name": "Section A",
                "question_type": "SHORT_ANSWER",
                "marks_per_question": 5,
                "required_question_count": 4,
            }],
        },
        question_count=4,
        existing_questions=[],
    )

    cancelled = True
    def check_canc():
        return cancelled

    start = time.monotonic()
    questions = generate_question_batch(req, check_cancelled=check_canc)
    duration = time.monotonic() - start

    assert duration < 2.0
    assert len(questions) == 0


def test_batch_token_pacer_and_429_handling() -> None:
    """TokenPacer reservation corrected by usage; 429 retried once without tripping breaker."""
    pacer = TokenPacer(tpm_limit=6000)
    client = OpenAICompatibleLLMClient(
        provider="groq",
        api_key="test-key",
        model="llama-3.3-70b-versatile",
        token_pacer=pacer,
    )

    class Mock429ThenSuccess:
        call_count = 0
        def __call__(self, url, headers, json, timeout):
            self.call_count += 1
            class Resp:
                def raise_for_status(self): pass
            if self.call_count == 1:
                r = Resp()
                r.status_code = 429
                r.headers = {"Retry-After": "1"}
                r.text = "Rate limited"
                def rfs(): raise requests.HTTPError("429")
                r.raise_for_status = rfs
                r.json = lambda: {"error": {"message": "Rate limited"}}
                return r
            r = Resp()
            r.status_code = 200
            r.headers = {}
            r.json = lambda: {
                "choices": [{"message": {"content": '[{"index": 1, "question": "Sample?"}]'}, "finish_reason": "stop"}],
                "usage": {"total_tokens": 120},
            }
            return r

    mock_post = Mock429ThenSuccess()
    with mock.patch("backend.ai.llm_client.requests.post", side_effect=mock_post):
        with mock.patch("backend.ai.llm_client.time.sleep", return_value=None):
            res = client.generate_text("Batch prompt", max_tokens=1000)

    assert mock_post.call_count == 2
    assert client.circuit_breaker_tripped is False
    assert client.used_fallback is False
    assert pacer.current_tokens_used() == 120


def test_regenerate_fallback_questions_batched(monkeypatch: pytest.MonkeyPatch) -> None:
    """Retry-backup uses batches and touches only fallback questions."""
    monkeypatch.setenv("LLM_BATCH_SIZE", "4")
    q_llm = QuestionModel(
        id="q1",
        question_text="Preserved LLM question.",
        question_type="SHORT_ANSWER",
        marks=5,
        section_name="Section A",
        question_number=1,
        unit="Unit 1",
        topic="Topic 1",
        source="hybrid",
        validation_status="valid",
        metadata={"generation_source": "llm", "used_local_fallback": False},
    )
    q_fb1 = QuestionModel(
        id="q2",
        question_text="Fallback question 1.",
        question_type="SHORT_ANSWER",
        marks=5,
        section_name="Section A",
        question_number=2,
        unit="Unit 1",
        topic="Topic 2",
        source="hybrid",
        validation_status="valid",
        metadata={"generation_source": "fallback", "used_local_fallback": True},
    )
    q_fb2 = QuestionModel(
        id="q3",
        question_text="Fallback question 2.",
        question_type="SHORT_ANSWER",
        marks=5,
        section_name="Section A",
        question_number=3,
        unit="Unit 1",
        topic="Topic 3",
        source="hybrid",
        validation_status="valid",
        metadata={"generation_source": "fallback", "used_local_fallback": True},
    )

    questions = [q_llm, q_fb1, q_fb2]
    blueprint = {"subject": "Physics", "sections": [{"name": "Section A", "required_question_count": 3}]}
    syllabus = {"units": [{"name": "Unit 1", "topics": ["Topic 1", "Topic 2", "Topic 3"]}]}

    call_count = 0
    class BatchFallbackClient(BaseLLMClient):
        def generate_text(self, prompt: str, **kwargs: Any) -> str:
            nonlocal call_count
            call_count += 1
            return json.dumps([
                {"index": 1, "question": "Analyze harmonic motion and resonance frequencies in Topic 2."},
                {"index": 2, "question": "Calculate thermodynamic efficiency of a Carnot engine in Topic 3."},
            ])

    monkeypatch.setattr("backend.ai.hybrid_engine.get_llm_client", lambda: BatchFallbackClient())
    updated, retried, succeeded = regenerate_fallback_questions(questions, blueprint, syllabus)

    assert call_count == 1  # 2 fallback items batched into 1 LLM call
    assert retried == 2
    assert succeeded == 2
    assert updated[0].question_text == "Preserved LLM question."
    assert updated[0].metadata["generation_source"] == "llm"
    assert "Topic 2" in updated[1].question_text
    assert updated[1].metadata["generation_source"] == "llm"
    assert "Topic 3" in updated[2].question_text
    assert updated[2].metadata["generation_source"] == "llm"


def test_twenty_seven_question_paper_makes_seven_to_nine_calls_with_bank(monkeypatch: pytest.MonkeyPatch) -> None:
    """27-question paper at LLM_BATCH_SIZE=4 makes roughly 7-9 calls; bank hits don't shrink batches."""
    monkeypatch.setenv("LLM_BATCH_SIZE", "4")
    bank_questions = [
        QuestionModel(
            id="bank-mcq-1",
            subject="Mathematics",
            question_text="Bank MCQ question on limits?",
            question_type="MCQ",
            marks=1,
            unit="Unit 1",
            topic="Limits",
            difficulty="MEDIUM",
            bloom_level="UNDERSTAND",
            options=["A) 1", "B) 2", "C) 3", "D) 4"],
            correct_answer="A) 1",
            validation_status="valid",
        ),
        QuestionModel(
            id="bank-sa-1",
            subject="Mathematics",
            question_text="Bank Short Answer question on matrices.",
            question_type="SHORT_ANSWER",
            marks=5,
            unit="Unit 2",
            topic="Matrices",
            difficulty="MEDIUM",
            bloom_level="UNDERSTAND",
            validation_status="valid",
        ),
    ]

    req = QuestionGenerationRequest(
        subject="Mathematics",
        syllabus={
            "units": [
                {"name": "Unit 1", "topics": ["Limits", "Derivatives", "Continuity", "Integrals"]},
                {"name": "Unit 2", "topics": ["Matrices", "Vectors", "Determinants", "Eigenvalues"]},
                {"name": "Unit 3", "topics": ["Geometry", "Algebra", "Probability", "Statistics"]},
            ]
        },
        blueprint={
            "subject": "Mathematics",
            "total_marks": 130,
            "sections": [
                {
                    "name": "Section A",
                    "question_type": "MCQ",
                    "marks_per_question": 1,
                    "required_question_count": 10,
                    "difficulty": "MEDIUM",
                    "bloom_level": "UNDERSTAND",
                },
                {
                    "name": "Section B",
                    "question_type": "SHORT_ANSWER",
                    "marks_per_question": 5,
                    "required_question_count": 10,
                    "difficulty": "MEDIUM",
                    "bloom_level": "UNDERSTAND",
                },
                {
                    "name": "Section C",
                    "question_type": "LONG_ANSWER",
                    "marks_per_question": 10,
                    "required_question_count": 7,
                    "difficulty": "MEDIUM",
                    "bloom_level": "UNDERSTAND",
                },
            ],
        },
        question_count=27,
        existing_questions=[q.model_dump() for q in bank_questions],
    )

    distinct_templates = [
        "Differentiate between {t} and auxiliary algebraic structures.",
        "Formulate a rigorous proof involving {t} and boundary constraints.",
        "Derive the fundamental relationship between {t} and matrix representations.",
        "Analyze the asymptotic behavior of {t} in numerical simulations.",
        "Compute the eigenvalues associated with the linear transformation of {t}.",
        "Evaluate the continuity conditions necessary for applying {t}.",
        "Construct an orthogonal basis using principles derived from {t}.",
        "Demonstrate how {t} simplifies tensor contraction in differential forms.",
        "Explain the geometric significance of curvature associated with {t}.",
        "Investigate the spectral decomposition properties of operators in {t}.",
        "Synthesize the topological invariants preserved under continuous deformation of {t}.",
        "Calculate the gradient flow dynamics governed by potential functions of {t}.",
        "Determine the convergence radius for power series expansions of {t}.",
        "Compare deterministic and stochastic approaches to modeling {t}.",
        "Illustrate the application of Green theorem to closed boundaries in {t}.",
        "Establish the necessary and sufficient conditions for invertibility in {t}.",
        "Examine Hamiltonian mechanics formulations utilizing coordinate transforms of {t}.",
        "Verify the Cauchy Riemann equations for analytic functions related to {t}.",
        "Outline the algorithmic complexity of computing determinants in {t}.",
        "Describe Fourier transform dualities emerging from symmetrical structures in {t}.",
        "Assess variational principles applied to optimization problems in {t}.",
        "Characterize singularity classifications occurring in the state space of {t}.",
        "Solve boundary value differential systems incorporating parameters from {t}.",
        "Interpret physical manifestations of conserved quantities related to {t}.",
        "Explore non Euclidean geometric projections that preserve angular metrics of {t}.",
        "Develop asymptotic expansions for perturbational analysis in {t}.",
        "Generalize the mean value theorem to multivariate functions involving {t}.",
        "Identify critical points and Morse index classifications for functions in {t}.",
        "State the fundamental properties and applications of {t} in analysis.",
        "Discuss the historical development and modern importance of {t}.",
    ]

    llm_calls = 0
    tmpl_counter = 0

    class CountingFakeClient(BaseLLMClient):
        def generate_text(self, prompt: str, **kwargs: Any) -> str:
            nonlocal llm_calls, tmpl_counter
            llm_calls += 1
            lines = [line for line in prompt.splitlines() if "<DATA>Topic:" in line]
            topics = [line.split("<DATA>Topic:")[1].split("</DATA>")[0].strip() for line in lines]
            items = []
            for i, t in enumerate(topics):
                tmpl = distinct_templates[tmpl_counter % len(distinct_templates)]
                tmpl_counter += 1
                q_text = tmpl.format(t=t)
                if "multiple choice questions (MCQs)" in prompt:
                    items.append({
                        "index": i + 1,
                        "question": q_text + "?",
                        "options": [
                            f"A) True regarding {t}",
                            f"B) False regarding {t}",
                            f"C) Undefined in {t}",
                            f"D) Independent of {t}",
                        ],
                        "correct_answer": f"A) True regarding {t}",
                        "explanation": f"Explanation for {t}.",
                    })
                else:
                    items.append({
                        "index": i + 1,
                        "question": q_text,
                    })
            return json.dumps(items)

    monkeypatch.setattr("backend.ai.hybrid_engine.get_llm_client", lambda: CountingFakeClient())
    questions = generate_question_batch(req)

    assert len(questions) == 27
    bank_qs = [q for q in questions if q.metadata.get("generation_source") == "bank"]
    assert len(bank_qs) == 2
    assert 7 <= llm_calls <= 9
    assert llm_calls == 8


def test_batch_results_land_in_original_slot_order(monkeypatch: pytest.MonkeyPatch) -> None:
    """Non-adjacent slots batched together land back precisely in their original slot positions."""
    monkeypatch.setenv("LLM_BATCH_SIZE", "4")
    # Interleaved blueprint: Section A (MCQ, 1m), Section B (SA, 5m), Section C (MCQ, 1m)
    req = QuestionGenerationRequest(
        subject="Mathematics",
        syllabus={
            "units": [
                {"name": "Unit 1", "topics": ["Limits", "Derivatives", "Integrals"]},
                {"name": "Unit 2", "topics": ["Matrices", "Determinants"]},
            ]
        },
        blueprint={
            "subject": "Mathematics",
            "total_marks": 19,
            "sections": [
                {
                    "name": "Section A",
                    "question_type": "MCQ",
                    "marks_per_question": 1,
                    "required_question_count": 2,
                    "difficulty": "EASY",
                    "bloom_level": "REMEMBER",
                },
                {
                    "name": "Section B",
                    "question_type": "SHORT_ANSWER",
                    "marks_per_question": 5,
                    "required_question_count": 3,
                    "difficulty": "MEDIUM",
                    "bloom_level": "APPLY",
                },
                {
                    "name": "Section C",
                    "question_type": "MCQ",
                    "marks_per_question": 1,
                    "required_question_count": 2,
                    "difficulty": "HARD",
                    "bloom_level": "ANALYZE",
                },
            ],
        },
        question_count=7,
        existing_questions=[],
    )

    class OrderPreservingClient(BaseLLMClient):
        def generate_text(self, prompt: str, **kwargs: Any) -> str:
            lines = [line for line in prompt.splitlines() if "<DATA>Topic:" in line]
            topics = [line.split("<DATA>Topic:")[1].split("</DATA>")[0].strip() for line in lines]
            items = []
            for i, t in enumerate(topics):
                if "multiple choice questions (MCQs)" in prompt:
                    items.append({
                        "index": i + 1,
                        "question": f"MCQ on {t} with unique phrasing?",
                        "options": ["A) Op 1", "B) Op 2", "C) Op 3", "D) Op 4"],
                        "correct_answer": "A) Op 1",
                        "explanation": f"Explanation for {t}",
                    })
                else:
                    items.append({
                        "index": i + 1,
                        "question": f"Explain in detail the mathematical significance of {t}.",
                    })
            return json.dumps(items)

    monkeypatch.setattr("backend.ai.hybrid_engine.get_llm_client", lambda: OrderPreservingClient())
    questions = generate_question_batch(req)

    assert len(questions) == 7
    # Section A (slots 0, 1): MCQ, marks 1, question_number 1 and 2
    assert questions[0].section_name == "Section A"
    assert questions[0].question_number == 1
    assert questions[0].question_type == "MCQ"
    assert questions[0].marks == 1

    assert questions[1].section_name == "Section A"
    assert questions[1].question_number == 2
    assert questions[1].question_type == "MCQ"
    assert questions[1].marks == 1

    # Section B (slots 2, 3, 4): SHORT_ANSWER, marks 5, question_number 3, 4, 5
    assert questions[2].section_name == "Section B"
    assert questions[2].question_number == 3
    assert questions[2].question_type == "SHORT_ANSWER"
    assert questions[2].marks == 5

    assert questions[3].section_name == "Section B"
    assert questions[3].question_number == 4
    assert questions[3].question_type == "SHORT_ANSWER"
    assert questions[3].marks == 5

    assert questions[4].section_name == "Section B"
    assert questions[4].question_number == 5
    assert questions[4].question_type == "SHORT_ANSWER"
    assert questions[4].marks == 5

    # Section C (slots 5, 6): MCQ, marks 1, question_number 6, 7
    assert questions[5].section_name == "Section C"
    assert questions[5].question_number == 6
    assert questions[5].question_type == "MCQ"
    assert questions[5].marks == 1

    assert questions[6].section_name == "Section C"
    assert questions[6].question_number == 7
    assert questions[6].question_type == "MCQ"
    assert questions[6].marks == 1


def test_batch_progress_callback_invoked(monkeypatch) -> None:
    """Verify that progress_callback is invoked with correct batch metadata during batch generation."""
    from backend.ai.hybrid_engine import generate_question_batch
    from backend.app.schemas import BlueprintRequest, QuestionGenerationRequest

    bp = BlueprintRequest(
        subject="Physics",
        total_marks=2,
        sections=[{
            "name": "Section A",
            "question_type": "MCQ",
            "required_question_count": 2,
            "marks_per_question": 1,
        }],
    )
    req = QuestionGenerationRequest(
        subject="Physics",
        blueprint=bp,
        syllabus={"units": [{"name": "Mechanics", "topics": ["Kinematics"]}]},
    )

    reported_batches = []
    def on_progress(meta):
        reported_batches.append(dict(meta))

    class MockBatchClient:
        def generate_text(self, prompt: str) -> str:
            return json.dumps([
                {"index": 1, "question": "Kinematics Q1", "options": ["A", "B", "C", "D"], "answer": "A"},
                {"index": 2, "question": "Kinematics Q2", "options": ["A", "B", "C", "D"], "answer": "B"},
            ])

    monkeypatch.setattr("backend.ai.hybrid_engine.get_llm_client", lambda: MockBatchClient())
    questions = generate_question_batch(req, progress_callback=on_progress)

    assert len(questions) == 2
    assert len(reported_batches) >= 1
    assert reported_batches[0]["section_name"] == "Section A"
    assert reported_batches[0]["question_type"] == "MCQ"
    assert reported_batches[0]["marks"] == 1
    assert reported_batches[0]["batch_size"] == 2


def test_generate_status_endpoint(client) -> None:
    """Verify GET /generate/status returns current generation state and batch metadata."""
    import uuid
    store = client.application.session_store
    sid = uuid.uuid4().hex

    with client.session_transaction() as sess:
        sess["sid"] = sid
        sess["csrf_token"] = uuid.uuid4().hex
        sess["owner_id"] = uuid.uuid4().hex
    
    store.put(sid, "generation_state", {
        "status": "in_progress",
        "completed_count": 5,
        "total_count": 20,
        "current_batch": {
            "section_name": "Section B",
            "question_type": "SHORT_ANSWER",
            "marks": 5,
            "batch_size": 3,
            "topics": ["Limits"],
            "completed": 5,
            "total": 20,
        },
    })

    res = client.get("/generate/status")
    assert res.status_code == 200
    data = res.get_json()
    assert data["status"] == "in_progress"
    assert data["completed"] == 5
    assert data["total"] == 20
    assert data["progress_percent"] == 25
    assert data["current_batch"]["section_name"] == "Section B"
    assert data["current_batch"]["batch_size"] == 3


def test_regenerate_single_slot_question(monkeypatch) -> None:
    """Verify regenerate_single_slot_question locks slot constraints and regenerates valid question."""
    from backend.ai.hybrid_engine import regenerate_single_slot_question

    slot = {
        "marks": 5,
        "question_type": "SHORT_ANSWER",
        "unit": "Calculus",
        "topic": "Integrals",
        "difficulty": "HARD",
        "bloom_level": "APPLY",
        "section_name": "Section B",
        "question_number": 4,
    }

    class MockSingleClient:
        def generate_text(self, prompt: str) -> str:
            assert "Integrals" in prompt
            return json.dumps({
                "question": "Evaluate the integral of x*exp(x) dx using integration by parts.",
            })

    monkeypatch.setattr("backend.ai.hybrid_engine.get_llm_client", lambda: MockSingleClient())

    new_q = regenerate_single_slot_question(
        slot=slot,
        subject_context="Mathematics",
        syllabus={"units": [{"name": "Calculus", "topics": ["Integrals"]}]},
        existing_texts=["Old different question"],
        old_question_text="Old Question 4",
    )

    assert new_q.marks == 5
    assert new_q.question_type == "SHORT_ANSWER"
    assert new_q.question_number == 4
    assert new_q.section_name == "Section B"
    assert new_q.topic == "Integrals"
    assert new_q.difficulty == "HARD"
    assert new_q.bloom_level == "APPLY"
    assert "integral of x*exp(x)" in new_q.question_text


def test_review_regenerate_question_route(client, monkeypatch) -> None:
    """Verify POST /review/regenerate-question endpoint regenerates target question and updates paper."""
    import uuid
    store = client.application.session_store
    sid = uuid.uuid4().hex
    csrf = uuid.uuid4().hex

    with client.session_transaction() as sess:
        sess["sid"] = sid
        sess["csrf_token"] = csrf

    store.put(sid, "syllabus", {"subject": "Physics", "units": [{"name": "Mechanics", "topics": ["Forces"]}]})
    store.put(sid, "blueprint", {
        "subject": "Physics",
        "total_marks": 10,
        "sections": [{
            "name": "Section A",
            "question_type": "SHORT_ANSWER",
            "required_question_count": 2,
            "marks_per_question": 5,
        }],
    })
    store.put(sid, "assembled_paper", {
        "title": "Physics Exam",
        "total_marks": 10,
        "sections": [{
            "title": "Section A",
            "questions": [
                {
                    "id": "q1",
                    "question_number": 1,
                    "question_text": "Original Question 1 about Newton laws",
                    "question_type": "SHORT_ANSWER",
                    "marks": 5,
                    "unit": "Mechanics",
                    "topic": "Forces",
                    "difficulty": "MEDIUM",
                    "bloom_level": "UNDERSTAND",
                },
                {
                    "id": "q2",
                    "question_number": 2,
                    "question_text": "Original Question 2 about friction",
                    "question_type": "SHORT_ANSWER",
                    "marks": 5,
                    "unit": "Mechanics",
                    "topic": "Forces",
                    "difficulty": "MEDIUM",
                    "bloom_level": "UNDERSTAND",
                },
            ],
        }],
    })
    store.put(sid, "generated_questions", [
        {"id": "q1", "question_text": "Original Question 1 about Newton laws", "question_number": 1},
        {"id": "q2", "question_text": "Original Question 2 about friction", "question_number": 2},
    ])

    class MockRegenClient:
        def generate_text(self, prompt: str) -> str:
            return json.dumps({
                "question": "Newly generated question on Newton second law with acceleration.",
            })

    monkeypatch.setattr("backend.ai.hybrid_engine.get_llm_client", lambda: MockRegenClient())

    # CSRF missing/invalid check
    res_no_csrf = client.post(
        "/review/regenerate-question",
        json={"section_idx": 0, "question_idx": 0},
        headers={"X-Suppress-Csrf": "1"},
    )
    assert res_no_csrf.status_code == 403

    # Out of range check
    res_oor = client.post(
        "/review/regenerate-question",
        json={"section_idx": 99, "question_idx": 0},
    )
    assert res_oor.status_code == 404

    # Successful single question regeneration
    res = client.post(
        "/review/regenerate-question",
        json={"section_idx": 0, "question_idx": 0},
    )
    assert res.status_code == 200
    data = res.get_json()
    assert data["status"] == "ok"
    assert "Newton second law" in data["question"]["question_text"]
    assert data["question"]["question_number"] == 1
    assert data["question"]["marks"] == 5

    # Check store was updated
    paper = store.get(sid, "assembled_paper")
    assert paper["sections"][0]["questions"][0]["question_text"] == data["question"]["question_text"]
    # Question 2 was untouched
    assert paper["sections"][0]["questions"][1]["question_text"] == "Original Question 2 about friction"


def test_get_llm_client_auto_detects_provider(monkeypatch) -> None:
    """If LLM_PROVIDER is 'local' but GROQ_API_KEY is supplied, auto-detect groq client."""
    from backend.ai.llm_client import OpenAICompatibleLLMClient, get_llm_client
    from backend.app.config import settings

    monkeypatch.setattr(settings, "LLM_PROVIDER", "local")
    monkeypatch.setattr(settings, "LLM_API_KEY", "gsk_test1234567890abcdef")
    monkeypatch.setattr(settings, "LLM_MODEL", "local-fallback")

    client = get_llm_client()
    assert isinstance(client, OpenAICompatibleLLMClient)
    assert client.provider == "groq"
    assert client.model == "llama-3.3-70b-versatile"
    assert client.api_key == "gsk_test1234567890abcdef"




