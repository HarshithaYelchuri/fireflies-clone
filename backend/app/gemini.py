"""Minimal Gemini API client (REST, standard library only).

Callers treat every failure the same way: they catch `GeminiError` and fall back to the built-in,
non-LLM behaviour. So a missing key, a quota error or a Google outage never breaks a request.
"""

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from app.config import settings

logger = logging.getLogger("app.gemini")

API_ROOT = "https://generativelanguage.googleapis.com/v1beta"
TIMEOUT_SECONDS = 45
RETRYABLE_STATUS = {500, 502, 503, 504}


class GeminiError(Exception):
    """Gemini couldn't produce a usable answer (not configured, HTTP error, timeout, bad output)."""


def is_configured() -> bool:
    return bool(settings.gemini_api_key)


def model_name() -> str:
    return settings.gemini_model


def _post(url: str, body: dict[str, Any]) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "x-goog-api-key": settings.gemini_api_key or ""},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        return json.load(response)


def _call(body: dict[str, Any]) -> dict[str, Any]:
    """POST to generateContent, retrying once on a transient server error."""
    if not is_configured():
        raise GeminiError("GEMINI_API_KEY is not set")
    url = f"{API_ROOT}/models/{urllib.parse.quote(model_name())}:generateContent"
    for attempt in (1, 2):
        try:
            return _post(url, body)
        except urllib.error.HTTPError as error:
            detail = error.read().decode(errors="replace")[:300]
            if error.code in RETRYABLE_STATUS and attempt == 1:
                time.sleep(1.5)
                continue
            # 429 = free-tier quota exhausted; 400/403 = bad key or request; 404 = unknown model.
            raise GeminiError(f"Gemini returned HTTP {error.code}: {detail}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise GeminiError(f"Couldn't reach Gemini: {error}") from None
    raise GeminiError("Gemini request failed")  # pragma: no cover (loop always returns or raises)


def _text(response: dict[str, Any]) -> str:
    candidates = response.get("candidates") or []
    if not candidates:
        reason = (response.get("promptFeedback") or {}).get("blockReason", "no candidates")
        raise GeminiError(f"Gemini returned no answer ({reason})")
    parts = (candidates[0].get("content") or {}).get("parts") or []
    # Thinking models can return "thought" parts before the answer; only the answer is wanted.
    text = "".join(part.get("text", "") for part in parts if not part.get("thought"))
    if not text.strip():
        raise GeminiError(f"Gemini returned an empty answer ({candidates[0].get('finishReason', 'unknown')})")
    return text


def generate_text(prompt: str, *, system: str | None = None, temperature: float = 0.4) -> str:
    body: dict[str, Any] = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": temperature},
    }
    if system:
        body["systemInstruction"] = {"parts": [{"text": system}]}
    started = time.monotonic()
    text = _text(_call(body))
    logger.info("Gemini text answer in %.1fs (%d chars)", time.monotonic() - started, len(text))
    return text.strip()


def generate_json(
    prompt: str, schema: dict[str, Any], *, system: str | None = None, temperature: float = 0.2
) -> dict[str, Any]:
    """Ask for JSON matching `schema` (Gemini's OpenAPI-style response schema) and parse it."""
    body: dict[str, Any] = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": temperature,
            "responseMimeType": "application/json",
            "responseSchema": schema,
        },
    }
    if system:
        body["systemInstruction"] = {"parts": [{"text": system}]}
    started = time.monotonic()
    text = _text(_call(body))
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        raise GeminiError("Gemini returned invalid JSON") from None
    if not isinstance(data, dict):
        raise GeminiError("Gemini returned JSON that isn't an object")
    logger.info("Gemini JSON answer in %.1fs", time.monotonic() - started)
    return data
