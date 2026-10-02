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

    used_fallback: bool = False
    circuit_breaker_tripped: bool = False
    rate_limited: bool = False

    @abstractmethod
    def generate_text(self, prompt: str, *, system_prompt: str | None = None, temperature: float = 0.2) -> str:
        """Generate a text response from a prompt."""


class LocalFallbackLLMClient(BaseLLMClient):
    """Runs without external LLM services and provides deterministic fallback content."""

    def __init__(self) -> None:
        self.used_fallback = True
        self.circuit_breaker_tripped = False
        self.rate_limited = False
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

    def __init__(
        self,
        provider: str,
        api_key: str,
        model: str,
        base_url: str | None = None,
        max_retries: int | None = None,
        timeout: float | None = None,
        min_interval: float | None = None,
    ) -> None:
        self.provider = provider.lower()
        self.api_key = api_key
        self.model = model or "gpt-4o-mini"
        self.used_fallback = False
        self.circuit_breaker_tripped = False
        self.rate_limited = False

        self.max_retries = (
            max_retries if max_retries is not None else int(getattr(settings, "LLM_MAX_RETRIES", 1))
        )
        self.timeout = (
            timeout if timeout is not None else float(getattr(settings, "LLM_TIMEOUT", 20.0))
        )
        configured_interval = float(getattr(settings, "LLM_MIN_INTERVAL", 2.0))
        self.min_interval = (
            max(min_interval, configured_interval) if min_interval is not None else configured_interval
        )
        self._last_call_time = 0.0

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
        if self.circuit_breaker_tripped:
            self.used_fallback = True
            logger.info("Circuit breaker active; skipping LLM call and using local fallback.")
            return LocalFallbackLLMClient().generate_text(prompt, system_prompt=system_prompt, temperature=temperature)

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

        total_attempts = self.max_retries + 1  # 1 initial + max_retries
        for attempt in range(total_attempts):
            # Enforce minimum interval between LLM calls
            if self._last_call_time > 0 and self.min_interval > 0:
                elapsed = time.time() - self._last_call_time
                if elapsed < self.min_interval:
                    time.sleep(self.min_interval - elapsed)
            self._last_call_time = time.time()

            try:
                response = requests.post(
                    url=f"{self.base_url}/chat/completions",
                    headers={
                        "Authorization": f"Bearer {self.api_key}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                    timeout=self.timeout,
                )

                if response.status_code == 429:
                    self.rate_limited = True
                    if attempt < self.max_retries:
                        sleep_time: float | None = None
                        retry_after = response.headers.get("Retry-After")
                        if retry_after:
                            try:
                                sleep_time = float(retry_after)
                            except (ValueError, TypeError):
                                pass
                        if sleep_time is None:
                            backoffs = [2.0, 4.0]
                            sleep_time = backoffs[attempt] if attempt < len(backoffs) else 4.0
                        logger.warning(
                            "HTTP 429 rate limit encountered on attempt %d/%d; retrying in %ss",
                            attempt + 1,
                            total_attempts,
                            sleep_time,
                        )
                        time.sleep(sleep_time)
                        continue
                    else:
                        self.circuit_breaker_tripped = True
                        self.used_fallback = True
                        logger.warning(
                            "HTTP 429 rate limit persisted after retries; tripping circuit breaker for generation run."
                        )
                        return LocalFallbackLLMClient().generate_text(prompt, system_prompt=system_prompt, temperature=temperature)

                if response.status_code in {401, 403, 404}:
                    self.circuit_breaker_tripped = True
                    self.used_fallback = True
                    logger.warning("Permanent HTTP %d error from LLM provider; tripping circuit breaker without retry.", response.status_code)
                    return LocalFallbackLLMClient().generate_text(prompt, system_prompt=system_prompt, temperature=temperature)

                if response.status_code >= 400:
                    response.raise_for_status()

                data = response.json()
                content = self._extract_content(data)
                if content:
                    return content.strip()

                self.circuit_breaker_tripped = True
                self.used_fallback = True
                return LocalFallbackLLMClient().generate_text(prompt, system_prompt=system_prompt, temperature=temperature)

            except Exception as exc:
                if isinstance(exc, requests.HTTPError) and getattr(exc, "response", None) is not None:
                    if exc.response.status_code in {401, 403, 404}:
                        self.circuit_breaker_tripped = True
                        self.used_fallback = True
                        logger.warning("Permanent HTTP error %s; tripping circuit breaker.", exc.response.status_code)
                        return LocalFallbackLLMClient().generate_text(prompt, system_prompt=system_prompt, temperature=temperature)

                if attempt < self.max_retries:
                    backoffs = [2.0, 4.0]
                    sleep_time = backoffs[attempt] if attempt < len(backoffs) else 4.0
                    logger.warning(
                        "Transient LLM failure on attempt %d/%d (%s); retrying in %ss",
                        attempt + 1,
                        total_attempts,
                        exc,
                        sleep_time,
                    )
                    time.sleep(sleep_time)
                    continue

                self.circuit_breaker_tripped = True
                self.used_fallback = True
                logger.warning("LLM request failed after retries; tripping circuit breaker: %s", exc)
                return LocalFallbackLLMClient().generate_text(prompt, system_prompt=system_prompt, temperature=temperature)

        self.circuit_breaker_tripped = True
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
        max_retries=settings.LLM_MAX_RETRIES,
        timeout=settings.LLM_TIMEOUT,
        min_interval=settings.LLM_MIN_INTERVAL,
    )
