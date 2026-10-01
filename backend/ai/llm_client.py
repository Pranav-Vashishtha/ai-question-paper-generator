from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

import requests

from backend.app.config import settings

logger = logging.getLogger(__name__)


class BaseLLMClient(ABC):
    """Abstract interface for model providers."""

    @abstractmethod
    def generate_text(self, prompt: str, *, system_prompt: str | None = None, temperature: float = 0.2) -> str:
        """Generate a text response from a prompt."""


class LocalFallbackLLMClient(BaseLLMClient):
    """Runs without external LLM services and provides deterministic fallback content."""

    def __init__(self) -> None:
        self.used_fallback = True
        self.prompt_dir = Path(__file__).resolve().parent / "prompts"

    def _read_prompt(self, template_name: str) -> str:
        path = self.prompt_dir / template_name
        if not path.exists():
            return "Generate a high-quality question for the provided syllabus topic."
        return path.read_text(encoding="utf-8")

    def generate_text(self, prompt: str, *, system_prompt: str | None = None, temperature: float = 0.2) -> str:
        topic = "topic"
        if "Topic:" in prompt:
            topic = prompt.split("Topic:", 1)[1].strip().splitlines()[0].strip()
        question = f"Explain the concept of {topic} in a concise and academically appropriate manner."
        if "rewrite" in prompt.lower():
            question = f"Rewrite the question to improve clarity while preserving its academic intent: {topic}."
        if "validate" in prompt.lower():
            question = "The question has clear instructions, a valid mark allocation, and a measurable learning objective."
        return question


class OpenAICompatibleLLMClient(BaseLLMClient):
    """Provider adapter for OpenAI-compatible chat completion APIs."""

    def __init__(self, provider: str, api_key: str, model: str, base_url: str | None = None) -> None:
        self.provider = provider.lower()
        self.api_key = api_key
        self.model = model or "gpt-4o-mini"
        self.used_fallback = False

        if base_url and base_url.strip():
            self.base_url = base_url.rstrip("/")
        elif self.provider in {"gemini", "google"}:
            self.base_url = "https://generativelanguage.googleapis.com/v1beta/openai"
        elif self.provider == "groq":
            self.base_url = "https://api.groq.com/openai/v1"
        else:
            self.base_url = "https://api.openai.com/v1"

        if self.provider and self.provider not in {"openai", "gemini", "google", "groq"} and not base_url:
            self.base_url = f"https://api.{self.provider}.com/v1"

    def _extract_content(self, response_json: dict[str, Any]) -> str:
        choices = response_json.get("choices", [])
        if not choices:
            return ""
        message = choices[0].get("message", {})
        content = message.get("content", "")
        if isinstance(content, list):
            return "".join(part.get("text", "") for part in content)
        return str(content or "")

    def generate_text(self, prompt: str, *, system_prompt: str | None = None, temperature: float = 0.2) -> str:
        self.used_fallback = False
        if not self.api_key:
            self.used_fallback = True
            logger.info("No LLM API key configured; using local fallback generation.")
            return LocalFallbackLLMClient().generate_text(prompt, system_prompt=system_prompt, temperature=temperature)

        messages: list[dict[str, str]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
        }

        last_error: Exception | None = None
        for attempt in range(3):
            try:
                response = requests.post(
                    url=f"{self.base_url}/chat/completions",
                    headers={
                        "Authorization": f"Bearer {self.api_key}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                    timeout=30,
                )
                if response.status_code in {429, 500, 502, 503, 504}:
                    raise requests.HTTPError(f"{response.status_code} {response.reason}")
                response.raise_for_status()
                data = response.json()
                content = self._extract_content(data)
                if content:
                    return content.strip()
                self.used_fallback = True
                return LocalFallbackLLMClient().generate_text(prompt, system_prompt=system_prompt, temperature=temperature)
            except Exception as exc:  # pragma: no cover - dependency on external service
                last_error = exc
                if attempt < 2:
                    time.sleep(1.5 * (attempt + 1))
                    logger.warning("Transient LLM request failure on attempt %s/%s, retrying: %s", attempt + 1, 3, exc)
                    continue
                logger.warning("LLM request failed after retries, falling back to local generation: %s", exc)
                self.used_fallback = True
                return LocalFallbackLLMClient().generate_text(prompt, system_prompt=system_prompt, temperature=temperature)

        if last_error is not None:
            logger.warning("LLM request failed, falling back to local generation: %s", last_error)
            self.used_fallback = True
            return LocalFallbackLLMClient().generate_text(prompt, system_prompt=system_prompt, temperature=temperature)
        self.used_fallback = True
        return LocalFallbackLLMClient().generate_text(prompt, system_prompt=system_prompt, temperature=temperature)


def get_llm_client() -> BaseLLMClient:
    provider = (settings.LLM_PROVIDER or "local").lower()
    if provider in {"", "local", "mock"}:
        return LocalFallbackLLMClient()
    return OpenAICompatibleLLMClient(
        provider=provider,
        api_key=settings.LLM_API_KEY,
        model=settings.LLM_MODEL,
        base_url=settings.LLM_BASE_URL or None,
    )
