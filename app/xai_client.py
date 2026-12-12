"""
xAI API configuration and request helpers.

Every model ID, endpoint URL and the API key live here, so that ``app/main.py``
and the Part B character code (``app/characters.py``) share one definition and
one HTTP connection pool without importing each other.

Configuration
    Read from the environment after ``load_dotenv()`` (this module may be
    imported before ``main.py`` loads ``.env``). Every model setting can be
    overridden from ``.env``; an empty value counts as unset.

HTTP client
    ``open()`` creates one shared ``httpx.AsyncClient`` and ``close()`` closes it.
    The FastAPI lifespan in ``main.py`` calls both. If ``open()`` was never
    called (unit tests, standalone scripts), each helper call uses a short-lived
    client of its own instead, so the helpers always work and nothing is left
    open, at the cost of one TLS handshake per call. A shared client is not
    created lazily on purpose: an ``httpx.AsyncClient`` keeps pooled connections
    tied to the event loop that opened them, and tests run several loops.

Importing this module needs no API key and makes no network call.
"""

from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv

logger = logging.getLogger(__name__)

_ENV_FILE = Path(__file__).resolve().parent.parent / ".env"
if _ENV_FILE.exists():
    load_dotenv(_ENV_FILE)
else:
    load_dotenv()


def _env(name: str, default: str) -> str:
    value = os.getenv(name, "").strip()
    return value or default


# ---------------------------------------------------------------------------
# Configuration block. The only place in app/ that names a model.
# ---------------------------------------------------------------------------
XAI_API_BASE = "https://api.x.ai/v1"
XAI_WS_BASE = "wss://api.x.ai/v1"

CHAT_MODEL = _env("XAI_CHAT_MODEL", "grok-4.6")
CHAT_REASONING_EFFORT = _env("XAI_CHAT_REASONING_EFFORT", "low")
VOICE_MODEL = _env("XAI_VOICE_MODEL", "grok-voice-3.0")
VOICE_REASONING_EFFORT = _env("XAI_VOICE_REASONING_EFFORT", "high")
IMAGE_MODEL = _env("XAI_IMAGE_MODEL", "grok-imagine-image-2.0")
BACKGROUND_RESOLUTION = _env("XAI_BACKGROUND_RESOLUTION", "2k")

GROK_RESPONSES_URL = f"{XAI_API_BASE}/responses"
GROK_IMAGINE_URL = f"{XAI_API_BASE}/images/generations"
GROK_TTS_WS_URL = f"{XAI_WS_BASE}/tts"
GROK_REALTIME_URL = f"{XAI_WS_BASE}/realtime?model={VOICE_MODEL}"
# ---------------------------------------------------------------------------

XAI_API_KEY: str | None = os.getenv("XAI_API_KEY", "").strip() or None

# Probe R5: "auto" is accepted for input_image detail.
IMAGE_INPUT_DETAIL = "auto"
# Default timeouts in seconds.
DEFAULT_RESPONSES_TIMEOUT = 30.0
IMAGE_REQUEST_TIMEOUT = 120.0

_ERROR_BODY_LIMIT = 1000

_client: httpx.AsyncClient | None = None


class GrokResponseError(RuntimeError):
    """A Responses API call failed: HTTP error status, network error, bad body,
    or no API key. ``status_code`` is None when no HTTP status was received."""

    def __init__(self, status_code: int | None, message: str):
        self.status_code = status_code
        self.message = message
        prefix = f"HTTP {status_code}: " if status_code is not None else ""
        super().__init__(f"Grok request failed: {prefix}{message}")


class ImageGenerationError(Exception):
    """An image generation call failed. ``status_code`` is the HTTP status (None
    for network errors or a missing API key); ``message`` is the API's own error
    message when it sent one, for example a moderation refusal."""

    def __init__(self, status_code: int | None, message: str):
        self.status_code = status_code
        self.message = message
        prefix = f"HTTP {status_code}: " if status_code is not None else ""
        super().__init__(f"Image generation failed: {prefix}{message}")


def describe_models() -> dict[str, str]:
    """The resolved model settings, for the startup log and /health."""
    return {
        "chat": CHAT_MODEL,
        "chat_reasoning_effort": CHAT_REASONING_EFFORT,
        "voice": VOICE_MODEL,
        "voice_reasoning_effort": VOICE_REASONING_EFFORT,
        "image": IMAGE_MODEL,
        "background_resolution": BACKGROUND_RESOLUTION,
    }


# ---------------------------------------------------------------------------
# Shared HTTP client
# ---------------------------------------------------------------------------
async def open(*, transport: httpx.AsyncBaseTransport | None = None) -> None:
    """Create the shared client. Idempotent. ``transport`` is for tests
    (for example ``httpx.MockTransport``)."""
    global _client
    if _client is not None and not _client.is_closed:
        return
    _client = httpx.AsyncClient(
        timeout=httpx.Timeout(60.0, connect=10.0),
        transport=transport,
    )


async def close() -> None:
    """Close the shared client. Safe to call when it is not open."""
    global _client
    client, _client = _client, None
    if client is not None and not client.is_closed:
        await client.aclose()


def is_open() -> bool:
    return _client is not None and not _client.is_closed


@asynccontextmanager
async def _client_session() -> AsyncIterator[httpx.AsyncClient]:
    """Yield the shared client, or a short-lived one when ``open()`` was not called."""
    if _client is not None and not _client.is_closed:
        yield _client
        return
    async with httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=10.0)) as client:
        yield client


def _auth_headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {XAI_API_KEY}",
        "Content-Type": "application/json",
    }


def _api_error_message(response: httpx.Response) -> str:
    """The error message the API sent, else the start of the body."""
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            message = error.get("message") or error.get("code")
            if message:
                return str(message)
        elif isinstance(error, str) and error:
            return error
        for key in ("message", "detail", "code"):
            if body.get(key):
                return str(body[key])
    text = response.text.strip()
    return text[:_ERROR_BODY_LIMIT] if text else response.reason_phrase


# ---------------------------------------------------------------------------
# Responses API (LLM calls)
# ---------------------------------------------------------------------------
def system_and_user(system: str, user_content: Any) -> list[dict]:
    """Build the ``input`` list: a system item (probe R2) when ``system`` is
    non-empty, then one user item. ``user_content`` is a string or a list of
    content parts (see ``image_and_text``)."""
    items: list[dict] = []
    if system:
        items.append({"role": "system", "content": system})
    items.append({"role": "user", "content": user_content})
    return items


def image_and_text(
    image_base64: str, text: str, *, mime_type: str = "image/jpeg"
) -> list[dict]:
    """User content parts for an image question: the image as a data URL, then
    the text. ``image_base64`` may already be a ``data:`` URL."""
    if image_base64.startswith("data:"):
        image_url = image_base64
    else:
        image_url = f"data:{mime_type};base64,{image_base64}"
    return [
        {"type": "input_image", "image_url": image_url, "detail": IMAGE_INPUT_DETAIL},
        {"type": "input_text", "text": text},
    ]


def build_responses_payload(
    input_items: list[dict],
    *,
    temperature: float | None = None,
    stream: bool = False,
) -> dict:
    """The JSON body for ``POST /v1/responses``. Pure, for unit tests.

    Always sends ``store: false`` (probe R4: the app keeps its own history and
    webcam frames should not be retained) and the configured reasoning effort.
    ``temperature`` is sent only when given (probe R3: accepted).
    """
    payload: dict[str, Any] = {
        "model": CHAT_MODEL,
        "input": input_items,
        "reasoning": {"effort": CHAT_REASONING_EFFORT},
        "store": False,
    }
    if temperature is not None:
        payload["temperature"] = temperature
    if stream:
        payload["stream"] = True
    return payload


def extract_output_text(response_json: Any) -> str:
    """Join the text of every ``output_text`` part of every ``message`` item in
    a Responses API result (probe R1). Reasoning items, including their plain
    text summaries, and all other item types are skipped. Returns "" when there
    is no text."""
    if not isinstance(response_json, dict):
        return ""
    output = response_json.get("output")
    if not isinstance(output, list):
        return ""
    texts: list[str] = []
    for item in output:
        if not isinstance(item, dict) or item.get("type") != "message":
            continue
        content = item.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            if (
                isinstance(part, dict)
                and part.get("type") == "output_text"
                and isinstance(part.get("text"), str)
            ):
                texts.append(part["text"])
    return "".join(texts)


async def grok_respond(
    input_items: list[dict],
    *,
    temperature: float | None = None,
    timeout: float = DEFAULT_RESPONSES_TIMEOUT,
) -> str:
    """Call the Responses API with the chat model and return the reply text.

    Raises ``GrokResponseError`` (a ``RuntimeError``) on a non-200 status (the
    status code and body are in the message), on a network error, on a body
    that is not JSON, or when ``XAI_API_KEY`` is not set.
    """
    if not XAI_API_KEY:
        raise GrokResponseError(None, "XAI_API_KEY is not set")

    payload = build_responses_payload(input_items, temperature=temperature)
    try:
        async with _client_session() as client:
            response = await client.post(
                GROK_RESPONSES_URL,
                headers=_auth_headers(),
                json=payload,
                timeout=timeout,
            )
    except httpx.HTTPError as e:
        raise GrokResponseError(None, f"{type(e).__name__}: {e}") from e

    if response.status_code != 200:
        raise GrokResponseError(response.status_code, response.text[:_ERROR_BODY_LIMIT])

    try:
        data = response.json()
    except ValueError as e:
        raise GrokResponseError(
            response.status_code, "response body is not JSON"
        ) from e
    return extract_output_text(data)


_JSON_FENCE_RE = re.compile(r"```(?:json|JSON)?\s*(.*?)```", re.DOTALL)


def parse_json_reply(text: str) -> dict:
    """Parse a JSON object out of an LLM reply.

    Accepts a bare object, an object in a Markdown code fence (with or without
    a ``json`` tag), or an object with text around it. Raises ``ValueError``
    when no JSON object can be parsed.
    """
    if not isinstance(text, str) or not text.strip():
        raise ValueError("empty reply")

    candidates: list[str] = []
    fenced = _JSON_FENCE_RE.search(text)
    if fenced:
        candidates.append(fenced.group(1))
    candidates.append(text)
    start, end = text.find("{"), text.rfind("}")
    if 0 <= start < end:
        candidates.append(text[start : end + 1])

    last_error: Exception | None = None
    for candidate in candidates:
        try:
            value = json.loads(candidate.strip())
        except json.JSONDecodeError as e:
            last_error = e
            continue
        if isinstance(value, dict):
            return value
        last_error = ValueError(f"expected a JSON object, got {type(value).__name__}")
    raise ValueError(f"no JSON object in reply: {last_error}")


# ---------------------------------------------------------------------------
# Image generation
# ---------------------------------------------------------------------------
async def generate_image(
    prompt: str,
    *,
    aspect_ratio: str,
    resolution: str,
    n: int = 1,
    response_format: str = "url",
    quality: str | None = None,
) -> list[str]:
    """Generate images with the configured image model.

    Returns one URL (``response_format="url"``) or one base64 string with no
    data-URI prefix (``"b64_json"``) per image. ``quality`` is sent only when
    given; the API default is ``auto``.

    Raises ``ImageGenerationError`` on any failure, carrying the HTTP status and
    the API's error message.
    """
    if not XAI_API_KEY:
        raise ImageGenerationError(None, "XAI_API_KEY is not set")

    payload: dict[str, Any] = {
        "model": IMAGE_MODEL,
        "prompt": prompt,
        "n": n,
        "aspect_ratio": aspect_ratio,
        "resolution": resolution,
        "response_format": response_format,
    }
    if quality is not None:
        payload["quality"] = quality

    try:
        async with _client_session() as client:
            response = await client.post(
                GROK_IMAGINE_URL,
                headers=_auth_headers(),
                json=payload,
                timeout=IMAGE_REQUEST_TIMEOUT,
            )
    except httpx.HTTPError as e:
        raise ImageGenerationError(None, f"{type(e).__name__}: {e}") from e

    if response.status_code != 200:
        raise ImageGenerationError(response.status_code, _api_error_message(response))

    try:
        body = response.json()
    except ValueError as e:
        raise ImageGenerationError(
            response.status_code, "response body is not JSON"
        ) from e

    field = "b64_json" if response_format == "b64_json" else "url"
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, list) or not data:
        raise ImageGenerationError(response.status_code, "response contained no images")

    results: list[str] = []
    for item in data:
        value = item.get(field) if isinstance(item, dict) else None
        if not isinstance(value, str) or not value:
            raise ImageGenerationError(
                response.status_code, f"image item has no '{field}'"
            )
        results.append(value)
    return results
