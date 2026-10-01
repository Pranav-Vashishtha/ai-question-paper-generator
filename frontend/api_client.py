from __future__ import annotations

import os
from typing import Any

import requests

API_BASE_URL = os.getenv("API_BASE_URL", "http://127.0.0.1:8000")


def api_request(
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    *,
    timeout: float = 30,
) -> dict[str, Any]:
    """Call the FastAPI backend and return a JSON payload."""
    url = f"{API_BASE_URL.rstrip('/')}{path}"
    response = requests.request(method, url, json=payload or {}, timeout=timeout)
    try:
        response.raise_for_status()
    except requests.HTTPError as exc:  # pragma: no cover - thin wrapper
        raise RuntimeError(f"API request failed: {response.status_code} {response.text}") from exc

    if not response.content:
        return {}
    try:
        return response.json()
    except ValueError:
        return {"raw": response.text}


def api_download(
    method: str,
    path: str,
    payload: dict[str, Any],
    *,
    timeout: float = 30,
) -> bytes:
    """Call the API and return a downloadable file response."""
    url = f"{API_BASE_URL.rstrip('/')}{path}"
    response = requests.request(method, url, json=payload, timeout=timeout)
    try:
        response.raise_for_status()
    except requests.HTTPError as exc:  # pragma: no cover - thin wrapper
        raise RuntimeError(f"API request failed: {response.status_code} {response.text}") from exc
    return response.content

