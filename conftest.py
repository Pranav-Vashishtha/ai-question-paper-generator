"""Root conftest ensuring project root is in sys.path, isolating LLM env, and blocking real LLM HTTP calls."""
from __future__ import annotations

import os
from pathlib import Path
import sys
from typing import Any

import pytest
import requests

_ROOT = str(Path(__file__).resolve().parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

os.environ.setdefault("FLASK_SECRET_KEY", "testing-secret-key-1234567890abcdef")


@pytest.fixture(autouse=True)
def _isolate_llm_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Autouse fixture ensuring offline test execution:
    1. Sets LLM key to empty in both env and settings (LLM_API_KEY and GROQ_API_KEY).
    2. Defaults LLM_PROVIDER to 'local'.
    3. Blocks any unmocked HTTP calls to LLM endpoints (fails loudly).
    """
    from backend.app.config import settings

    # Clear exact env vars and settings attribute read by the application
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setattr(settings, "LLM_API_KEY", "")
    monkeypatch.setattr(settings, "LLM_PROVIDER", "local")

    # Guard against real HTTP calls to external LLM providers
    orig_send = requests.Session.send

    def guarded_send(self: requests.Session, request: requests.PreparedRequest, **kwargs: Any) -> requests.Response:
        url_lower = str(getattr(request, "url", "")).lower()
        blocked_hosts = ("api.groq.com", "api.openai.com", "googleapis.com", "anthropic.com")
        if any(host in url_lower for host in blocked_hosts) or url_lower.endswith("/chat/completions"):
            raise RuntimeError(
                f"Real HTTP call to LLM endpoint blocked during test run: '{request.url}'. "
                "All LLM interactions in tests must be mocked or use LocalFallbackLLMClient!"
            )
        return orig_send(self, request, **kwargs)

    monkeypatch.setattr(requests.Session, "send", guarded_send)
