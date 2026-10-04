from __future__ import annotations

import logging
import threading
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

import requests

from backend.app.config import settings

logger = logging.getLogger(__name__)


class GenerationCancelledError(Exception):
    """Raised when question generation is cancelled during an LLM wait or call."""
    pass


class TokenPacer:
    """Thread-safe, process-wide sliding 60-second window rate limiter for LLM tokens."""

    def __init__(self, tpm_limit: int | None = None) -> None:
        self.tpm_limit = tpm_limit if tpm_limit is not None else int(getattr(settings, "LLM_TPM_LIMIT", 6000))
        self._lock = threading.Lock()
        # List of [timestamp: float, token_count: int, reservation_id: str]
        self._window: list[list[Any]] = []

    def set_tpm_limit(self, limit: int) -> None:
        with self._lock:
            self.tpm_limit = limit

    def _prune(self, now: float) -> None:
        cutoff = now - 60.0
        self._window = [entry for entry in self._window if entry[0] >= cutoff]

    def current_tokens_used(self) -> int:
        with self._lock:
            self._prune(time.monotonic())
            return sum(entry[1] for entry in self._window)

    def wait_and_reserve(
        self,
        estimated_tokens: int,
        max_wait_seconds: float = 30.0,
        check_cancelled: Any | None = None,
    ) -> str:
        """
        Wait until window has room for estimated_tokens within tpm_limit, then reserve them.
        Returns a reservation_id. If wait times out, reserves anyway with warning.
        Honours check_cancelled by sleeping in short slices (<= 0.5s) and raising GenerationCancelledError.
        """
        start_wait = time.monotonic()
        reservation_id = f"res_{time.monotonic()}_{id(self)}_{len(self._window)}"

        while True:
            if check_cancelled and check_cancelled():
                raise GenerationCancelledError("Generation cancelled during token pacing wait")

            with self._lock:
                now = time.monotonic()
                self._prune(now)
                current_total = sum(entry[1] for entry in self._window)

                if current_total + estimated_tokens <= self.tpm_limit or not self._window:
                    self._window.append([now, estimated_tokens, reservation_id])
                    return reservation_id

                oldest_ts = self._window[0][0]
                sleep_needed = max(0.05, (oldest_ts + 60.0) - now + 0.05)

            elapsed = time.monotonic() - start_wait
            if elapsed >= max_wait_seconds:
                logger.warning(
                    "TokenPacer wait cap (%.1fs) reached waiting for %d tokens (current: %d, limit: %d). Proceeding.",
                    max_wait_seconds,
                    estimated_tokens,
                    current_total,
                    self.tpm_limit,
                )
                with self._lock:
                    self._window.append([time.monotonic(), estimated_tokens, reservation_id])
                return reservation_id

            total_sleep = min(sleep_needed, 2.0, max(0.01, max_wait_seconds - elapsed))
            rem_sleep = total_sleep
            while rem_sleep > 0:
                if check_cancelled and check_cancelled():
                    raise GenerationCancelledError("Generation cancelled during token pacing wait")
                step = min(rem_sleep, 0.5)
                time.sleep(step)
                rem_sleep -= step
            if check_cancelled and check_cancelled():
                raise GenerationCancelledError("Generation cancelled during token pacing wait")

    def commit(self, reservation_id: str, real_tokens: int) -> None:
        """Replace reserved token count with real usage."""
        with self._lock:
            self._prune(time.monotonic())
            for entry in self._window:
                if entry[2] == reservation_id:
                    entry[1] = real_tokens
                    return
            if real_tokens > 0:
                self._window.append([time.monotonic(), real_tokens, reservation_id])

    def reset(self) -> None:
        """Reset the token window (useful in tests)."""
        with self._lock:
            self._window.clear()


GLOBAL_TOKEN_PACER = TokenPacer()


def get_token_pacer() -> TokenPacer:
    return GLOBAL_TOKEN_PACER


class BaseLLMClient(ABC):
    """Abstract interface for model providers."""

    used_fallback: bool = False
    circuit_breaker_tripped: bool = False
    rate_limited: bool = False
    last_finish_reason: str = ""
    last_tokens_used: int = 0

    @abstractmethod
    def generate_text(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
        temperature: float = 0.2,
        max_tokens: int = 500,
        check_cancelled: Any | None = None,
        allow_partial: bool = False,
        **kwargs: Any,
    ) -> str:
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

    def generate_text(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
        temperature: float = 0.2,
        max_tokens: int = 500,
        check_cancelled: Any | None = None,
    ) -> str:
        if check_cancelled and check_cancelled():
            raise GenerationCancelledError("Generation cancelled")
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
        token_pacer: TokenPacer | None = None,
    ) -> None:
        self.provider = provider.lower()
        self.api_key = api_key
        self.model = model or "gpt-4o-mini"
        self.used_fallback = False
        self.circuit_breaker_tripped = False
        self.rate_limited = False
        self.token_pacer = token_pacer if token_pacer is not None else GLOBAL_TOKEN_PACER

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
        self.backoff_factor = 2.0
        self._last_call_time = 0.0
        self._reasoning_effort_supported: bool | None = None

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

        if self.provider == "groq" and "70b" in self.model.lower():
            # Groq free tier limit is 6000 TPM for 70B models
            self.token_pacer.set_tpm_limit(min(self.token_pacer.tpm_limit, 5500))

    def _supports_reasoning_effort(self) -> bool:
        if self._reasoning_effort_supported is not None:
            return self._reasoning_effort_supported
        m = self.model.lower()
        # Reasoning models or Groq endpoints supporting reasoning_effort
        return any(k in m for k in ["o1", "o3", "r1", "reasoning", "deepseek-r1"]) or self.provider == "groq"

    def _extract_content(self, response_json: dict[str, Any]) -> str:
        choices = response_json.get("choices", [])
        if not choices:
            return ""
        message = choices[0].get("message", {})
        content = message.get("content", "")
        if isinstance(content, list):
            return "".join(part.get("text", "") for part in content)
        return str(content or "")

    def generate_text(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
        temperature: float = 0.2,
        max_tokens: int = 500,
        check_cancelled: Any | None = None,
        allow_partial: bool = False,
        **kwargs: Any,
    ) -> str:
        if check_cancelled and check_cancelled():
            raise GenerationCancelledError("Generation cancelled before LLM call")

        if self.circuit_breaker_tripped:
            self.used_fallback = True
            logger.info("Circuit breaker active; skipping LLM call and using local fallback.")
            return LocalFallbackLLMClient().generate_text(
                prompt, system_prompt=system_prompt, temperature=temperature, max_tokens=max_tokens, check_cancelled=check_cancelled
            )

        self.used_fallback = False
        if not self.api_key:
            self.used_fallback = True
            logger.info("No LLM API key configured; using local fallback generation.")
            return LocalFallbackLLMClient().generate_text(
                prompt, system_prompt=system_prompt, temperature=temperature, max_tokens=max_tokens, check_cancelled=check_cancelled
            )

        messages: list[dict[str, str]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        # Token pacing reservation: prompt tokens + realistic expected completion tokens
        prompt_len = len(prompt) + (len(system_prompt) if system_prompt else 0)
        est_prompt_tokens = (prompt_len // 4) + 20
        est_completion_tokens = min(max_tokens, 1100)
        reservation_tokens = est_prompt_tokens + est_completion_tokens
        res_id = self.token_pacer.wait_and_reserve(
            reservation_tokens, max_wait_seconds=30.0, check_cancelled=check_cancelled
        )

        total_attempts = 1 + max(1, getattr(self, "max_retries", 1))  # 1 initial call + retries for 429/transient error
        for attempt in range(total_attempts):
            if check_cancelled and check_cancelled():
                raise GenerationCancelledError("Generation cancelled")

            # Enforce minimum interval between LLM calls
            if self._last_call_time > 0 and self.min_interval > 0:
                elapsed = time.time() - self._last_call_time
                if elapsed < self.min_interval:
                    rem_interval = self.min_interval - elapsed
                    while rem_interval > 0:
                        if check_cancelled and check_cancelled():
                            raise GenerationCancelledError("Generation cancelled during min-interval wait")
                        step = min(rem_interval, 0.5)
                        time.sleep(step)
                        rem_interval -= step
                    if check_cancelled and check_cancelled():
                        raise GenerationCancelledError("Generation cancelled during min-interval wait")
            self._last_call_time = time.time()

            payload: dict[str, Any] = {
                "model": self.model,
                "messages": messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
            }
            if self._supports_reasoning_effort():
                payload["reasoning_effort"] = "low"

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

                # If rejected due to reasoning_effort parameter, disable and retry immediately
                if response.status_code == 400 and "reasoning_effort" in response.text:
                    self._reasoning_effort_supported = False
                    payload.pop("reasoning_effort", None)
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
                    if attempt < total_attempts - 1:
                        sleep_time = float(getattr(self, "backoff_factor", 2.0) * (2**attempt))
                        retry_after_hdr = response.headers.get("Retry-After")
                        if retry_after_hdr:
                            try:
                                sleep_time = min(float(retry_after_hdr), 20.0)
                            except (ValueError, TypeError):
                                pass
                        else:
                            import re
                            try:
                                body_text = getattr(response, "text", "") or ""
                                m = re.search(r"try again in ([\d\.]+)s", body_text, re.IGNORECASE)
                                if m:
                                    sleep_time = min(float(m.group(1)) + 0.5, 20.0)
                                else:
                                    m_ms = re.search(r"try again in ([\d\.]+)ms", body_text, re.IGNORECASE)
                                    if m_ms:
                                        sleep_time = min((float(m_ms.group(1)) / 1000.0) + 0.5, 20.0)
                            except Exception:
                                pass

                        sleep_time = min(max(sleep_time, 1.0), 20.0)
                        logger.warning(
                            "HTTP 429 rate limit encountered on attempt %d/%d; waiting %.1fs and retrying.",
                            attempt + 1,
                            total_attempts,
                            sleep_time,
                        )
                        rem_retry = sleep_time
                        while rem_retry > 0:
                            if check_cancelled and check_cancelled():
                                raise GenerationCancelledError("Generation cancelled during Retry-After sleep")
                            step = min(rem_retry, 0.5)
                            time.sleep(step)
                            rem_retry -= step
                        if check_cancelled and check_cancelled():
                            raise GenerationCancelledError("Generation cancelled during Retry-After sleep")
                        continue
                    else:
                        # 429 persisted after all retries: do NOT trip circuit breaker
                        self.used_fallback = True
                        logger.warning(
                            "HTTP 429 rate limit persisted after %d retries; falling back for this call without tripping circuit breaker.",
                            total_attempts,
                        )
                        self.token_pacer.commit(res_id, est_prompt_tokens)
                        return LocalFallbackLLMClient().generate_text(
                            prompt, system_prompt=system_prompt, temperature=temperature, max_tokens=max_tokens
                        )

                if response.status_code in {401, 403, 404}:
                    self.circuit_breaker_tripped = True
                    self.used_fallback = True
                    logger.warning(
                        "Permanent HTTP %d error from LLM provider; tripping circuit breaker without retry.",
                        response.status_code,
                    )
                    self.token_pacer.commit(res_id, est_prompt_tokens)
                    return LocalFallbackLLMClient().generate_text(
                        prompt, system_prompt=system_prompt, temperature=temperature, max_tokens=max_tokens
                    )

                if response.status_code >= 400:
                    response.raise_for_status()

                data = response.json()
                usage = data.get("usage", {})
                real_tokens = usage.get("total_tokens")
                choices = data.get("choices", [])
                finish_reason = str(choices[0].get("finish_reason") or "") if choices else ""

                content = self._extract_content(data)
                self.last_finish_reason = finish_reason
                self.last_tokens_used = int(real_tokens) if real_tokens is not None else (est_prompt_tokens + (len(content) // 4))

                # Commit actual tokens if provided, else prompt + completion estimate
                if real_tokens is not None:
                    self.token_pacer.commit(res_id, int(real_tokens))
                else:
                    self.token_pacer.commit(res_id, est_prompt_tokens + (len(content) // 4))

                if finish_reason == "length":
                    logger.warning("LLM response finished with finish_reason='length' (truncated).")
                    if allow_partial and content:
                        self.used_fallback = False
                        return content.strip()
                    self.used_fallback = True
                    return LocalFallbackLLMClient().generate_text(
                        prompt, system_prompt=system_prompt, temperature=temperature, max_tokens=max_tokens
                    )

                if not content or not content.strip():
                    logger.warning("LLM response is empty; treating call as failure.")
                    self.used_fallback = True
                    return LocalFallbackLLMClient().generate_text(
                        prompt, system_prompt=system_prompt, temperature=temperature, max_tokens=max_tokens
                    )

                return content.strip()

            except Exception as exc:
                if isinstance(exc, GenerationCancelledError):
                    raise
                if isinstance(exc, requests.HTTPError) and getattr(exc, "response", None) is not None:
                    if exc.response.status_code in {401, 403, 404}:
                        self.circuit_breaker_tripped = True
                        self.used_fallback = True
                        logger.warning("Permanent HTTP error %s; tripping circuit breaker.", exc.response.status_code)
                        self.token_pacer.commit(res_id, est_prompt_tokens)
                        return LocalFallbackLLMClient().generate_text(
                            prompt, system_prompt=system_prompt, temperature=temperature, max_tokens=max_tokens
                        )

                if attempt == 0:
                    sleep_time = 2.0
                    logger.warning(
                        "Transient LLM failure on attempt 1/2 (%s); retrying in %ss",
                        exc,
                        sleep_time,
                    )
                    time.sleep(sleep_time)
                    continue

                # Repeated 5xx or network failures trip the breaker
                self.circuit_breaker_tripped = True
                self.used_fallback = True
                logger.warning("LLM request failed after retries; tripping circuit breaker: %s", exc)
                self.token_pacer.commit(res_id, est_prompt_tokens)
                return LocalFallbackLLMClient().generate_text(
                    prompt, system_prompt=system_prompt, temperature=temperature, max_tokens=max_tokens
                )

        self.used_fallback = True
        self.token_pacer.commit(res_id, est_prompt_tokens)
        return LocalFallbackLLMClient().generate_text(
            prompt, system_prompt=system_prompt, temperature=temperature, max_tokens=max_tokens
        )


def get_llm_client() -> BaseLLMClient:
    provider = (settings.LLM_PROVIDER or "local").lower().strip()
    api_key = (settings.LLM_API_KEY or "").strip()
    model = (settings.LLM_MODEL or "").strip()

    # Smart auto-detection if provider is "local" or empty, but an API key is present:
    if provider in {"", "local", "mock"} and api_key:
        if api_key.startswith("gsk_"):
            provider = "groq"
            if model in {"", "local-fallback"}:
                model = "llama-3.3-70b-versatile"
        elif api_key.startswith("sk-proj-") or api_key.startswith("sk-"):
            provider = "openai"
            if model in {"", "local-fallback"}:
                model = "gpt-4o-mini"
        elif api_key.startswith("AIzaSy"):
            provider = "gemini"
            if model in {"", "local-fallback"}:
                model = "gemini-2.0-flash"
        else:
            provider = "groq"

    if provider in {"", "local", "mock"} and not api_key:
        return LocalFallbackLLMClient()

    if provider == "groq" and model in {"", "local-fallback"}:
        model = "llama-3.3-70b-versatile"

    return OpenAICompatibleLLMClient(
        provider=provider,
        api_key=api_key,
        model=model or "local-fallback",
        base_url=settings.LLM_BASE_URL or None,
        max_retries=settings.LLM_MAX_RETRIES,
        timeout=settings.LLM_TIMEOUT,
        min_interval=settings.LLM_MIN_INTERVAL,
    )
