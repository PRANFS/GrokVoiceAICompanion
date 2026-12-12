"""Request and response shapes for the xAI helpers in app/xai_client.py (plan A2-A4).

No network: every HTTP call goes through httpx.MockTransport, and a guard fails
any test that would open a real HTTP client. The API key is replaced by a dummy.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest

from app import xai_client

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "xai"

CHAT_COMPLETIONS_ONLY_KEYS = {"messages", "reasoning_effort", "max_tokens"}
TEST_KEY = "test-key-not-real"


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """Dummy API key, and refuse any httpx client that is not a mock."""
    real_async_client = httpx.AsyncClient

    def guarded_async_client(*args, **kwargs):
        if not isinstance(kwargs.get("transport"), httpx.MockTransport):
            pytest.fail("test tried to open a real HTTP client")
        return real_async_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", guarded_async_client)
    monkeypatch.setattr(xai_client, "XAI_API_KEY", TEST_KEY)


@asynccontextmanager
async def mocked_api(handler):
    """Open the shared client on a MockTransport for the duration of a test."""
    await xai_client.close()
    await xai_client.open(transport=httpx.MockTransport(handler))
    try:
        yield
    finally:
        await xai_client.close()


def load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def find_keys(value, keys: set[str]) -> set[str]:
    """Every key from ``keys`` that appears anywhere in a nested structure."""
    found: set[str] = set()
    if isinstance(value, dict):
        found |= keys & set(value)
        for item in value.values():
            found |= find_keys(item, keys)
    elif isinstance(value, list):
        for item in value:
            found |= find_keys(item, keys)
    return found


# ---------------------------------------------------------------------------
# Responses payload builder
# ---------------------------------------------------------------------------
def test_payload_text_only():
    items = xai_client.system_and_user("You are terse.", "Hello")
    payload = xai_client.build_responses_payload(items)

    assert payload["model"] == xai_client.CHAT_MODEL
    assert payload["input"] == [
        {"role": "system", "content": "You are terse."},
        {"role": "user", "content": "Hello"},
    ]
    assert payload["reasoning"] == {"effort": xai_client.CHAT_REASONING_EFFORT}
    assert payload["store"] is False
    assert "temperature" not in payload
    assert "stream" not in payload
    assert not find_keys(payload, CHAT_COMPLETIONS_ONLY_KEYS)


def test_payload_with_image_input():
    content = xai_client.image_and_text("QUJD", "What am I holding?")
    payload = xai_client.build_responses_payload(
        xai_client.system_and_user("Describe images.", content), temperature=0.7
    )

    user = payload["input"][1]
    assert user["role"] == "user"
    assert user["content"] == [
        {
            "type": "input_image",
            "image_url": "data:image/jpeg;base64,QUJD",
            "detail": "auto",
        },
        {"type": "input_text", "text": "What am I holding?"},
    ]
    # Responses takes image_url as a plain string, not the chat-completions object.
    assert isinstance(user["content"][0]["image_url"], str)
    assert payload["temperature"] == 0.7
    assert payload["store"] is False
    assert not find_keys(payload, CHAT_COMPLETIONS_ONLY_KEYS)
    assert not find_keys(payload, {"url"})


def test_image_and_text_keeps_data_url_and_mime_type():
    assert xai_client.image_and_text("data:image/png;base64,AAAA", "x")[0][
        "image_url"
    ] == ("data:image/png;base64,AAAA")
    assert xai_client.image_and_text("AAAA", "x", mime_type="image/webp")[0][
        "image_url"
    ] == ("data:image/webp;base64,AAAA")


def test_system_and_user_without_system():
    assert xai_client.system_and_user("", "hi") == [{"role": "user", "content": "hi"}]


def test_payload_effort_value(monkeypatch):
    # Default when no override is configured; never "none", which grok-4.6 rejects.
    if not os.getenv("XAI_CHAT_REASONING_EFFORT", "").strip():
        assert xai_client.CHAT_REASONING_EFFORT == "low"
    assert xai_client.CHAT_REASONING_EFFORT != "none"

    monkeypatch.setattr(xai_client, "CHAT_REASONING_EFFORT", "medium")
    payload = xai_client.build_responses_payload([{"role": "user", "content": "x"}])
    assert payload["reasoning"] == {"effort": "medium"}


def test_payload_temperature_and_stream():
    items = [{"role": "user", "content": "x"}]
    assert (
        xai_client.build_responses_payload(items, temperature=0.3)["temperature"] == 0.3
    )
    assert (
        xai_client.build_responses_payload(items, temperature=0.0)["temperature"] == 0.0
    )
    assert "temperature" not in xai_client.build_responses_payload(
        items, temperature=None
    )
    assert xai_client.build_responses_payload(items, stream=True)["stream"] is True


# ---------------------------------------------------------------------------
# Responses output parser
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("name", ["responses_grok46.json", "responses_vision.json"])
def test_extract_output_text_matches_recorded_fixture(name):
    fixture = load_fixture(name)
    response = fixture["response"]
    assert response["output"][0]["type"] == "reasoning"

    text = xai_client.extract_output_text(response)
    assert text == fixture["expected_output_text"]

    for item in response["output"]:
        for summary in item.get("summary") or []:
            assert summary["text"] not in text


@pytest.mark.parametrize(
    "response",
    [
        {"output": []},
        {},
        {"output": None},
        None,
        "text",
        {"output": [{"type": "reasoning"}]},
    ],
)
def test_extract_output_text_empty(response):
    assert xai_client.extract_output_text(response) == ""


def test_extract_output_text_joins_message_parts_and_skips_others():
    response = {
        "output": [
            {
                "type": "reasoning",
                "summary": [{"type": "summary_text", "text": "SECRET"}],
            },
            {
                "type": "message",
                "content": [
                    {"type": "output_text", "text": "Hello, "},
                    {"type": "refusal", "refusal": "no"},
                    {"type": "output_text", "text": "world."},
                ],
            },
            {"type": "web_search_call", "status": "completed"},
            {"type": "message", "content": [{"type": "output_text", "text": " Bye."}]},
        ]
    }
    assert xai_client.extract_output_text(response) == "Hello, world. Bye."


# ---------------------------------------------------------------------------
# parse_json_reply
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "text",
    [
        '{"changed": true, "topic": "beach", "mood": "calm"}',
        '```json\n{"changed": true, "topic": "beach", "mood": "calm"}\n```',
        '```\n{"changed": true, "topic": "beach", "mood": "calm"}\n```',
        'Here you go:\n{"changed": true, "topic": "beach", "mood": "calm"}\nThanks.',
    ],
)
def test_parse_json_reply_accepts_fenced_and_bare(text):
    assert xai_client.parse_json_reply(text) == {
        "changed": True,
        "topic": "beach",
        "mood": "calm",
    }


@pytest.mark.parametrize(
    "text", ["not json", "", "   ", "```json\n{broken\n```", "[1, 2]", None]
)
def test_parse_json_reply_invalid_raises_value_error(text):
    with pytest.raises(ValueError):
        xai_client.parse_json_reply(text)


# ---------------------------------------------------------------------------
# grok_respond (mocked transport)
# ---------------------------------------------------------------------------
async def test_grok_respond_posts_payload_and_returns_text():
    fixture = load_fixture("responses_grok46.json")
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=fixture["response"])

    async with mocked_api(handler):
        text = await xai_client.grok_respond(
            xai_client.system_and_user("sys", "hi"), temperature=0.3
        )

    assert text == fixture["expected_output_text"]
    assert seen["url"] == xai_client.GROK_RESPONSES_URL
    assert seen["auth"] == f"Bearer {TEST_KEY}"
    assert seen["body"]["store"] is False
    assert seen["body"]["temperature"] == 0.3
    assert seen["body"]["reasoning"] == {"effort": xai_client.CHAT_REASONING_EFFORT}
    assert not find_keys(seen["body"], CHAT_COMPLETIONS_ONLY_KEYS)


async def test_grok_respond_raises_on_http_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400, json={"code": "bad", "error": "reasoning effort none"}
        )

    async with mocked_api(handler):
        with pytest.raises(RuntimeError) as info:
            await xai_client.grok_respond([{"role": "user", "content": "x"}])

    assert isinstance(info.value, xai_client.GrokResponseError)
    assert info.value.status_code == 400
    assert "400" in str(info.value)
    assert "reasoning effort none" in str(info.value)


async def test_grok_respond_without_key_raises(monkeypatch):
    monkeypatch.setattr(xai_client, "XAI_API_KEY", None)
    with pytest.raises(xai_client.GrokResponseError):
        await xai_client.grok_respond([{"role": "user", "content": "x"}])


# ---------------------------------------------------------------------------
# generate_image (mocked transport)
# ---------------------------------------------------------------------------
async def test_generate_image_url_request_shape():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "data": [
                    {"url": "https://example.test/a.jpg", "mime_type": "image/jpeg"}
                ],
                "usage": {"cost_in_usd_ticks": 400000000},
            },
        )

    async with mocked_api(handler):
        urls = await xai_client.generate_image(
            "a beach", aspect_ratio="16:9", resolution="2k"
        )

    assert urls == ["https://example.test/a.jpg"]
    assert seen["url"] == xai_client.GROK_IMAGINE_URL
    assert seen["body"] == {
        "model": xai_client.IMAGE_MODEL,
        "prompt": "a beach",
        "n": 1,
        "aspect_ratio": "16:9",
        "resolution": "2k",
        "response_format": "url",
    }
    assert "quality" not in seen["body"]


async def test_generate_image_b64_with_quality():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "data": [
                    {"b64_json": "QUFB", "mime_type": "image/jpeg"},
                    {"b64_json": "QkJC"},
                ]
            },
        )

    async with mocked_api(handler):
        images = await xai_client.generate_image(
            "a girl",
            aspect_ratio="1:1",
            resolution="1k",
            n=2,
            response_format="b64_json",
            quality="medium",
        )

    assert images == ["QUFB", "QkJC"]
    assert seen["body"]["n"] == 2
    assert seen["body"]["quality"] == "medium"
    assert seen["body"]["response_format"] == "b64_json"


@pytest.mark.parametrize(
    "body, expected",
    [
        (
            {
                "code": "Client specified an invalid argument",
                "error": "Image rejected by moderation.",
            },
            "Image rejected by moderation.",
        ),
        (
            {
                "error": {
                    "message": "Content policy violation",
                    "type": "invalid_request_error",
                }
            },
            "Content policy violation",
        ),
    ],
)
async def test_generate_image_error_carries_status_and_api_message(body, expected):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json=body)

    async with mocked_api(handler):
        with pytest.raises(xai_client.ImageGenerationError) as info:
            await xai_client.generate_image("x", aspect_ratio="1:1", resolution="1k")

    assert info.value.status_code == 400
    assert info.value.message == expected
    assert expected in str(info.value)


async def test_generate_image_plain_text_error_body():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="upstream unavailable")

    async with mocked_api(handler):
        with pytest.raises(xai_client.ImageGenerationError) as info:
            await xai_client.generate_image("x", aspect_ratio="1:1", resolution="1k")

    assert info.value.status_code == 503
    assert info.value.message == "upstream unavailable"


async def test_generate_image_network_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    async with mocked_api(handler):
        with pytest.raises(xai_client.ImageGenerationError) as info:
            await xai_client.generate_image("x", aspect_ratio="1:1", resolution="1k")

    assert info.value.status_code is None
    assert "ConnectError" in info.value.message


async def test_generate_image_missing_field_and_missing_key(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"mime_type": "image/jpeg"}]})

    async with mocked_api(handler):
        with pytest.raises(xai_client.ImageGenerationError):
            await xai_client.generate_image("x", aspect_ratio="1:1", resolution="1k")

    monkeypatch.setattr(xai_client, "XAI_API_KEY", None)
    with pytest.raises(xai_client.ImageGenerationError) as info:
        await xai_client.generate_image("x", aspect_ratio="1:1", resolution="1k")
    assert info.value.status_code is None


# ---------------------------------------------------------------------------
# Callers in app/main.py keep their contracts
# ---------------------------------------------------------------------------
async def test_generate_background_image_contract(monkeypatch):
    from app import main

    calls = []

    async def fake_generate_image(prompt, **kwargs):
        calls.append(kwargs)
        return ["https://example.test/bg.jpg"]

    monkeypatch.setattr(xai_client, "generate_image", fake_generate_image)
    assert await main.generate_background_image("calm atmosphere, a lake") == (
        "https://example.test/bg.jpg"
    )
    assert calls == [
        {
            "aspect_ratio": "16:9",
            "resolution": xai_client.BACKGROUND_RESOLUTION,
            "n": 1,
            "response_format": "url",
        }
    ]

    async def failing_generate_image(prompt, **kwargs):
        raise xai_client.ImageGenerationError(400, "rejected")

    monkeypatch.setattr(xai_client, "generate_image", failing_generate_image)
    assert await main.generate_background_image("calm atmosphere, a lake") is None
    assert await main.generate_background_image("") is None


async def test_analyze_topic_change_contract(monkeypatch):
    from app import main

    seen = {}

    async def fake_respond(input_items, *, temperature=None, timeout=30.0):
        seen["items"] = input_items
        seen["temperature"] = temperature
        return '```json\n{"changed": true, "topic": "beach at sunset", "mood": "romantic"}\n```'

    monkeypatch.setattr(xai_client, "grok_respond", fake_respond)
    result = await main.analyze_topic_change(
        -1, "Let's walk along the beach at sunset tonight."
    )
    # (changed, topic, mood): the mood also goes to the avatar (plan B7).
    assert result == (True, "romantic atmosphere, beach at sunset", "romantic")
    assert seen["temperature"] == 0.3
    assert [item["role"] for item in seen["items"]] == ["system", "user"]

    async def garbage_respond(input_items, **kwargs):
        return "I am not JSON"

    monkeypatch.setattr(xai_client, "grok_respond", garbage_respond)
    assert await main.analyze_topic_change(-1, "Let's walk along the beach.") == (
        False,
        "",
        "",
    )

    async def failing_respond(input_items, **kwargs):
        raise xai_client.GrokResponseError(500, "boom")

    monkeypatch.setattr(xai_client, "grok_respond", failing_respond)
    assert await main.analyze_topic_change(-1, "Let's walk along the beach.") == (
        False,
        "",
        "",
    )

    # Too short to analyse: no call at all, same empty result.
    async def unexpected_respond(input_items, **kwargs):
        pytest.fail("a too-short transcript must not be analysed")

    monkeypatch.setattr(xai_client, "grok_respond", unexpected_respond)
    assert await main.analyze_topic_change(-1, "hi") == (False, "", "")


async def test_analyze_vision_query_contract(monkeypatch):
    from app import main

    seen = {}

    async def fake_respond(input_items, *, temperature=None, timeout=30.0):
        seen["items"] = input_items
        seen["temperature"] = temperature
        return "A red apple."

    monkeypatch.setattr(xai_client, "grok_respond", fake_respond)
    assert (
        await main.analyze_vision_query("QUJD", "What am I holding?", "Be brief.")
        == "A red apple."
    )
    assert seen["temperature"] == 0.7
    assert seen["items"][0] == {"role": "system", "content": "Be brief."}
    assert seen["items"][1]["content"][0] == {
        "type": "input_image",
        "image_url": "data:image/jpeg;base64,QUJD",
        "detail": "auto",
    }

    async def http_error(input_items, **kwargs):
        raise xai_client.GrokResponseError(500, "boom")

    async def network_error(input_items, **kwargs):
        raise xai_client.GrokResponseError(None, "ConnectError")

    monkeypatch.setattr(xai_client, "grok_respond", http_error)
    assert await main.analyze_vision_query("QUJD", "q") == (
        "Sorry, I couldn't analyze the image right now."
    )
    monkeypatch.setattr(xai_client, "grok_respond", network_error)
    assert await main.analyze_vision_query("QUJD", "q") == (
        "Sorry, something went wrong while looking at the image."
    )


class _DummyWebSocket:
    async def send_json(self, payload):
        pass


async def test_local_chat_input_and_error_contract(monkeypatch):
    from app import main

    relay = main.LocalPipelineRelay(_DummyWebSocket(), -1)
    history = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello"},
    ]
    relay.conversation_history = list(history)
    seen = {}

    async def fake_respond(input_items, *, temperature=None, timeout=30.0):
        seen["items"] = input_items
        seen["temperature"] = temperature
        return "  a reply \n"

    monkeypatch.setattr(xai_client, "grok_respond", fake_respond)
    assert await relay._call_grok_chat("tell me a joke") == "a reply"
    items = seen["items"]
    assert items[0]["role"] == "system"
    assert items[0]["content"] == main.build_local_stt_tts_instructions()
    assert items[1:3] == history
    assert items[3] == {"role": "user", "content": "tell me a joke"}
    assert len(items) == 4
    assert seen["temperature"] == 0.7

    async def failing_respond(input_items, **kwargs):
        raise xai_client.GrokResponseError(400, "bad request")

    monkeypatch.setattr(xai_client, "grok_respond", failing_respond)
    with pytest.raises(RuntimeError):
        await relay._call_grok_chat("again")


def test_import_main_needs_no_moonshine_or_api_key():
    """Run in a fresh interpreter with Moonshine blocked and an empty key."""
    code = (
        "import sys\n"
        "sys.modules['moonshine_voice'] = None\n"
        "import app.main as m\n"
        "assert m.MOONSHINE_AVAILABLE is False\n"
        "assert m.XAI_API_KEY is None\n"
        "assert not m.xai_client.is_open()\n"
        "print('import-ok')\n"
    )
    env = dict(os.environ, XAI_API_KEY="", PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        check=False,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert result.returncode == 0, result.stderr[-1500:]
    assert "import-ok" in result.stdout


# ---------------------------------------------------------------------------
# Realtime protocol (plan A5): event aliases, session.update, cancel guard
# ---------------------------------------------------------------------------
OLD_TO_NEW_EVENT_NAMES = {
    "response.audio.delta": "response.output_audio.delta",
    "response.audio.done": "response.output_audio.done",
    "response.audio_transcript.delta": "response.output_audio_transcript.delta",
    "response.audio_transcript.done": "response.output_audio_transcript.done",
}
V4_ERROR = {
    "type": "error",
    "event_id": "f61c3925-ab40-4b96-bcfe-99d13b69c5ec",
    "error": {
        "type": "invalid_request_error",
        "code": "invalid_request_error",
        "message": "Cancellation failed: no active response found",
    },
}


def test_alias_map_is_exactly_the_plan_table():
    from app import main

    assert main.REALTIME_EVENT_ALIASES == OLD_TO_NEW_EVENT_NAMES
    # No chains: a current name is never itself an old name.
    assert not set(main.REALTIME_EVENT_ALIASES.values()) & set(
        main.REALTIME_EVENT_ALIASES
    )


@pytest.mark.parametrize("old, new", sorted(OLD_TO_NEW_EVENT_NAMES.items()))
def test_normalize_realtime_event_maps_old_names(old, new):
    from app import main

    original = {
        "type": old,
        "delta": "QUJD",
        "response_id": "r1",
        "nested": {"keep": [1, 2]},
    }
    snapshot = json.loads(json.dumps(original))
    result = main.normalize_realtime_event(original)

    assert result["type"] == new
    assert {k: v for k, v in result.items() if k != "type"} == {
        k: v for k, v in snapshot.items() if k != "type"
    }
    assert original == snapshot  # input not modified
    assert result is not original  # always a new dict (shallow copy)
    assert result["nested"] is original["nested"]  # values are shared, not deep-copied


@pytest.mark.parametrize(
    "event_type",
    [
        "response.output_audio.delta",
        "response.output_audio_transcript.done",
        "ping",
        "conversation.item.added",
        "input_audio_buffer.speech_started",
        "conversation.item.input_audio_transcription.completed",
        "error",
        "something.unknown",
        "",
    ],
)
def test_normalize_realtime_event_passes_other_names_through(event_type):
    from app import main

    original = {"type": event_type, "x": 1}
    result = main.normalize_realtime_event(original)
    assert result == {"type": event_type, "x": 1}
    assert result is not original


@pytest.mark.parametrize("event", [{}, {"x": 1}, {"type": None}, {"type": ["a"]}])
def test_normalize_realtime_event_without_string_type(event):
    from app import main

    assert main.normalize_realtime_event(event) == event


def test_recorded_realtime_events_already_use_current_names():
    """Probe V3: grok-voice-3.0 sent only current names."""
    from app import main

    events = load_fixture("realtime_events.json")["events"]
    server_types = {e["type"] for e in events if e.get("dir") == "server"}
    assert "response.output_audio.delta" in server_types
    assert not server_types & set(main.REALTIME_EVENT_ALIASES)


def test_build_realtime_session_update():
    from app import main

    update = main.build_realtime_session_update("Be nice.", "Eve")
    assert update["type"] == "session.update"
    session = update["session"]
    assert session["instructions"] == "Be nice."
    assert session["voice"] == "eve"
    assert session["reasoning"] == {"effort": xai_client.VOICE_REASONING_EFFORT}
    # Probe V1: all three VAD fields are accepted and echoed.
    assert session["turn_detection"] == {
        "type": "server_vad",
        "threshold": 0.2,
        "prefix_padding_ms": 300,
        "silence_duration_ms": 500,
    }
    pcm = {"type": "audio/pcm", "rate": 24000}
    assert session["audio"] == {"input": {"format": pcm}, "output": {"format": pcm}}
    assert session["tools"] == [{"type": "web_search"}, {"type": "x_search"}]
    # Probe V2: no input transcription block, hence no language_hint.
    assert not find_keys(
        update, {"transcription", "language_hint", "input_audio_transcription"}
    )


def test_build_realtime_session_update_effort_follows_config(monkeypatch):
    from app import main

    if not os.getenv("XAI_VOICE_REASONING_EFFORT", "").strip():
        assert xai_client.VOICE_REASONING_EFFORT == "high"
    monkeypatch.setattr(xai_client, "VOICE_REASONING_EFFORT", "none")
    update = main.build_realtime_session_update("x", "eve")
    assert update["session"]["reasoning"] == {"effort": "none"}


@pytest.mark.parametrize(
    "event, expected",
    [
        (V4_ERROR, True),
        (
            {
                "type": "error",
                "error": {
                    "message": "  cancellation FAILED: no active response found "
                },
            },
            True,
        ),
        ({"type": "error", "error": {"message": "Invalid voice"}}, False),
        (
            {"type": "error", "error": "Cancellation failed: no active response found"},
            False,
        ),
        ({"type": "error"}, False),
        ({"type": "response.done", "error": V4_ERROR["error"]}, False),
    ],
)
def test_is_cancel_not_active_error(event, expected):
    from app import main

    assert main.is_cancel_not_active_error(event) is expected


class _FakeGrokSocket:
    """Records what the relay sends upstream."""

    def __init__(self):
        self.sent: list[dict] = []

    async def send(self, message):
        self.sent.append(json.loads(message))

    def types(self) -> list[str]:
        return [m.get("type") for m in self.sent]


class _RecordingClient:
    """Records what the relay sends to the browser."""

    def __init__(self):
        self.json: list[dict] = []
        self.binary: list[bytes] = []

    async def send_json(self, payload):
        self.json.append(payload)

    async def send_bytes(self, payload):
        self.binary.append(payload)

    def types(self) -> list[str]:
        return [m.get("type") for m in self.json]


@pytest.fixture
def realtime_relay(monkeypatch):
    """A GrokRelay wired to fake sockets, with background updates stubbed out."""
    from app import main

    background_calls = []

    async def fake_update_background(connection_id, transcript, client_ws):
        background_calls.append(transcript)

    monkeypatch.setattr(main, "update_background_if_needed", fake_update_background)
    client = _RecordingClient()
    relay = main.GrokRelay(client, -1, "en")
    relay.grok_ws = _FakeGrokSocket()
    relay.is_connected = True
    relay.background_calls = background_calls
    return relay


async def feed(relay, *events):
    for event in events:
        await relay._handle_grok_message(json.dumps(event))


def created(rid):
    return {
        "type": "response.created",
        "response": {"id": rid, "status": "in_progress"},
    }


def done(rid):
    return {
        "type": "response.done",
        "response_id": rid,
        "response": {"id": rid, "status": "completed"},
    }


SPEECH_STARTED = {"type": "input_audio_buffer.speech_started"}


async def test_barge_in_without_response_in_flight_sends_no_cancel(realtime_relay):
    await feed(realtime_relay, SPEECH_STARTED)
    assert realtime_relay.grok_ws.sent == []
    assert realtime_relay.client_ws.types() == ["input_audio_buffer.speech_started"]


async def test_barge_in_after_response_done_sends_no_cancel(realtime_relay):
    await feed(realtime_relay, created("r1"), done("r1"), SPEECH_STARTED)
    assert "response.cancel" not in realtime_relay.grok_ws.types()


async def test_barge_in_while_in_flight_cancels_once(realtime_relay):
    relay = realtime_relay
    await feed(
        relay,
        created("r1"),
        {"type": "response.output_audio.delta", "response_id": "r1", "delta": "AAAA"},
    )
    assert relay.response_in_flight

    await feed(relay, SPEECH_STARTED)
    assert relay.grok_ws.types() == ["response.cancel"]
    assert not relay.response_in_flight
    # A second speech_started (nothing new in flight) sends nothing more.
    await feed(relay, SPEECH_STARTED)
    assert relay.grok_ws.types() == ["response.cancel"]


async def test_cancel_race_error_is_swallowed_once(realtime_relay):
    relay = realtime_relay
    await feed(relay, created("r1"), SPEECH_STARTED)
    assert relay.grok_ws.types() == ["response.cancel"]

    # The response ended while our cancel was on the wire: not shown to the user.
    await feed(relay, V4_ERROR)
    assert "error" not in relay.client_ws.types()

    # Only one error per cancel we sent; a second one is forwarded.
    await feed(relay, V4_ERROR)
    assert relay.client_ws.types().count("error") == 1


async def test_cancel_error_without_our_cancel_is_forwarded(realtime_relay):
    await feed(realtime_relay, V4_ERROR)
    assert realtime_relay.client_ws.json[-1] == V4_ERROR


async def test_cancel_error_after_grace_period_is_forwarded(realtime_relay):
    from app import main

    relay = realtime_relay
    await feed(relay, created("r1"), SPEECH_STARTED)
    sent_at = relay._cancel_sent_times[0]
    late = sent_at + main.CANCEL_ERROR_GRACE_S + 0.5
    assert relay._is_expected_cancel_error(V4_ERROR, now=late) is False
    assert not relay._cancel_sent_times  # the expired cancel was dropped


async def test_other_errors_are_forwarded_even_after_a_cancel(realtime_relay):
    relay = realtime_relay
    await feed(relay, created("r1"), SPEECH_STARTED)
    other = {"type": "error", "error": {"message": "Invalid voice: nope"}}
    await feed(relay, other)
    assert relay.client_ws.json[-1] == other
    assert len(relay._cancel_sent_times) == 1  # still waiting for a possible V4 error


async def test_overlapping_responses_are_tracked_by_id(realtime_relay):
    relay = realtime_relay
    await feed(relay, created("r1"), created("r2"), done("r1"))
    assert relay.response_in_flight  # r2 still running
    await feed(relay, SPEECH_STARTED)
    assert relay.grok_ws.types() == ["response.cancel"]


async def test_old_event_names_reach_the_browser_as_current_names(realtime_relay):
    relay = realtime_relay
    await feed(
        relay,
        created("r1"),
        {
            "type": "response.audio_transcript.delta",
            "response_id": "r1",
            "delta": "Hello ",
        },
        {"type": "response.audio.delta", "response_id": "r1", "delta": "AAAA"},
        {
            "type": "response.audio_transcript.done",
            "response_id": "r1",
            "transcript": "Hello there.",
        },
        {"type": "response.audio.done", "response_id": "r1"},
        done("r1"),
    )
    assert relay.client_ws.types() == [
        "response.created",
        "response.output_audio_transcript.delta",
        "response.output_audio.delta",
        "response.output_audio_transcript.done",
        "response.output_audio.done",
        "response.done",
    ]
    # The transcript handlers ran under the current names: response.done
    # queued a background update with the full transcript.
    assert relay.pending_background_task is not None
    await relay.pending_background_task
    assert relay.background_calls == ["Hello there."]


async def test_binary_frames_are_forwarded_unchanged(realtime_relay):
    await realtime_relay._handle_grok_message(b"\x01\x02")
    assert realtime_relay.client_ws.binary == [b"\x01\x02"]


async def test_session_update_sent_once_on_first_created_event(
    realtime_relay, monkeypatch
):
    from app import main

    monkeypatch.setattr(main, "VOICE", "Eve")
    relay = realtime_relay
    await feed(relay, {"type": "session.created", "session": {}})
    assert relay.grok_ws.types() == ["session.update"]
    assert relay.is_session_configured
    await feed(relay, {"type": "conversation.created", "conversation": {}})
    assert relay.grok_ws.types() == ["session.update"]
    assert relay.grok_ws.sent[0] == main.build_realtime_session_update(
        main.BASE_INSTRUCTIONS + main.build_language_instruction("en"), "Eve"
    )
    # Both events are still forwarded to the browser.
    assert relay.client_ws.types() == ["session.created", "conversation.created"]


async def test_session_update_on_conversation_created_if_it_comes_first(realtime_relay):
    await feed(
        realtime_relay, {"type": "conversation.created"}, {"type": "session.created"}
    )
    assert realtime_relay.grok_ws.types() == ["session.update"]


async def test_connect_sends_no_openai_beta_header(monkeypatch):
    from app import main

    seen = {}

    async def fake_connect(url, **kwargs):
        seen["url"] = url
        seen["headers"] = kwargs.get("additional_headers") or {}
        return _FakeGrokSocket()

    monkeypatch.setattr(main, "XAI_API_KEY", TEST_KEY)
    monkeypatch.setattr(main.websockets, "connect", fake_connect)
    client = _RecordingClient()
    relay = main.GrokRelay(client, -1, "en")
    assert await relay.connect_to_grok() is True
    assert seen["url"] == xai_client.GROK_REALTIME_URL
    assert f"model={xai_client.VOICE_MODEL}" in seen["url"]
    assert set(seen["headers"]) == {"Authorization"}
    assert client.types() == ["connection.ready"]


async def _vision_query(relay, monkeypatch, *, during_analysis=None, analysis="A red apple."):
    from app import main

    async def fake_analyze(image_b64, query, instructions=""):
        if during_analysis:
            await during_analysis()
        return analysis

    monkeypatch.setattr(main, "analyze_vision_query", fake_analyze)
    await relay.forward_to_grok(
        json.dumps(
            {"type": "vision.query", "image": "QUJD", "query": "What am I holding?"}
        )
    )


def _injected_text(relay) -> str:
    """The text of the user item the relay injected after the analysis."""
    (item_event,) = [m for m in relay.grok_ws.sent if m["type"] == "conversation.item.create"]
    item = item_event["item"]
    assert (item["type"], item["role"]) == ("message", "user")
    (part,) = item["content"]
    assert part["type"] == "input_text"
    return part["text"]


async def test_vision_query_with_no_response_in_flight_sends_no_cancel(
    realtime_relay, monkeypatch
):
    relay = realtime_relay
    await _vision_query(relay, monkeypatch)
    assert relay.grok_ws.types() == ["conversation.item.create", "response.create"]
    assert relay.client_ws.json == [{"type": "vision.response", "text": "A red apple."}]


async def test_vision_query_cancels_the_in_flight_reply_first(
    realtime_relay, monkeypatch
):
    relay = realtime_relay
    await feed(relay, created("r1"))
    await _vision_query(relay, monkeypatch)
    assert relay.grok_ws.types() == [
        "response.cancel",
        "conversation.item.create",
        "response.create",
    ]
    assert "A red apple." in _injected_text(relay)


async def test_vision_injection_puts_the_analysis_into_the_conversation_item(
    realtime_relay, monkeypatch
):
    """Final verifier: grok-voice-3.0 ignored an analysis passed only in
    response.instructions, so the user item itself carries it."""
    from app import main

    relay = realtime_relay
    await _vision_query(
        relay, monkeypatch, analysis="[giggle] Aww, senpai~! You're holding a shiny red apple!"
    )
    text = _injected_text(relay)
    assert text == (
        '[The user is showing you something on their webcam and asked: "What am I holding?". '
        "You can see it. What the camera shows: Aww, senpai~! You're holding a shiny red apple! "
        "Answer them about it in character, as if you are looking at it yourself; "
        "2-3 short sentences.]"
    )
    # response.create still follows the item; its instructions keep the
    # persona, but nothing depends on them.
    assert relay.grok_ws.types() == ["conversation.item.create", "response.create"]
    instructions = relay.grok_ws.sent[1]["response"]["instructions"]
    assert instructions.startswith(main.BASE_INSTRUCTIONS)
    assert "webcam" in instructions
    # The browser still gets the analysis unchanged, before the injection.
    assert relay.client_ws.json == [{
        "type": "vision.response",
        "text": "[giggle] Aww, senpai~! You're holding a shiny red apple!",
    }]


def test_vision_context_text_for_a_non_english_session():
    from app import main

    text = main.build_vision_context_text("これは何？", "赤いリンゴです", "ja")
    assert '"これは何？"' in text
    assert "What the camera shows: 赤いリンゴです. " in text
    assert text.endswith("2-3 short sentences. Answer in Japanese only.]")
    events = main.build_vision_injection("q", "An apple.", "ja", "persona")
    assert [e["type"] for e in events] == ["conversation.item.create", "response.create"]
    assert events[0]["item"]["content"][0]["text"].endswith("Answer in Japanese only.]")
    assert events[1] == {"type": "response.create", "response": {"instructions": "persona"}}


@pytest.mark.parametrize(
    "analysis",
    ["Sorry, I couldn't analyze the image right now.",
     "Sorry, something went wrong while looking at the image.",
     "", "  [giggle]  "],
)
def test_vision_context_text_when_the_analysis_failed(analysis):
    from app import main

    text = main.build_vision_context_text("Look at this", analysis)
    assert "You can see it" not in text
    assert "What the camera shows" not in text
    assert text == (
        '[The user is showing you something on their webcam and asked: "Look at this". '
        "The camera image could not be analyzed this time. Tell them so briefly, in "
        "character, and ask them to show it to you again.]"
    )


def test_vision_failure_texts_are_what_analyze_vision_query_returns():
    from app import main

    assert set(main.VISION_FAILURE_TEXTS) == {
        "Sorry, I couldn't analyze the image right now.",
        "Sorry, something went wrong while looking at the image.",
    }


def test_vision_context_text_strips_speech_tags_and_extra_whitespace():
    from app import main

    text = main.build_vision_context_text(
        "  what's\nthis? ", "[laugh]  It's a <whisper>red</whisper>\napple~"
    )
    assert text.startswith(
        '[The user is showing you something on their webcam and asked: "what\'s this?". '
        "You can see it. What the camera shows: It's a red apple~ Answer them"
    )
    assert main.build_vision_context_text(None, "An apple").startswith(
        '[The user is showing you something on their webcam and asked: "What do you see?". '
        "You can see it. What the camera shows: An apple. Answer"
    )


async def test_vision_query_cancels_a_reply_created_during_analysis(
    realtime_relay, monkeypatch
):
    relay = realtime_relay

    async def reply_arrives():
        await feed(relay, created("late"))

    await _vision_query(relay, monkeypatch, during_analysis=reply_arrives)
    assert relay.grok_ws.types() == [
        "response.cancel",
        "conversation.item.create",
        "response.create",
    ]
    assert relay.client_ws.types() == ["response.created", "vision.response"]


async def test_recorded_session_replay_keeps_the_audio_hold_order(realtime_relay):
    """Replay probe A0 step 7 through the relay: the browser sees current names,
    speech_stopped -> transcription.completed -> response.created in that order,
    and the relay sends one session.update and no response.cancel (the text
    turn had finished before the user spoke)."""
    relay = realtime_relay
    events = [
        {k: v for k, v in e.items() if k not in ("t", "dir")}
        for e in load_fixture("realtime_events.json")["events"]
        if e.get("dir") == "server"
    ]
    await feed(relay, *events)

    assert relay.grok_ws.types() == ["session.update"]
    browser = relay.client_ws.types()
    assert len(browser) == len(events)
    assert not set(browser) & set(OLD_TO_NEW_EVENT_NAMES)
    stopped = browser.index("input_audio_buffer.speech_stopped")
    completed = browser.index("conversation.item.input_audio_transcription.completed")
    assert stopped < completed < browser.index("response.created", completed)
    # The probe's own cancel error was not caused by the relay: forwarded.
    assert browser.count("error") == 1


async def test_local_relay_emits_current_event_names(monkeypatch):
    from app import main

    class FakeTTS:
        def __init__(self):
            self.sent = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def send(self, message):
            self.sent.append(json.loads(message))

        def __aiter__(self):
            async def events():
                yield json.dumps({"type": "audio.delta", "delta": "AAAA"})
                yield json.dumps({"type": "audio.done"})

            return events()

    async def fake_chat(self, user_text):
        return "Hi there."

    async def fake_update_background(connection_id, transcript, client_ws):
        return None

    monkeypatch.setattr(main, "XAI_API_KEY", TEST_KEY)
    monkeypatch.setattr(main.websockets, "connect", lambda *a, **k: FakeTTS())
    monkeypatch.setattr(main.LocalPipelineRelay, "_call_grok_chat", fake_chat)
    monkeypatch.setattr(main, "update_background_if_needed", fake_update_background)

    client = _RecordingClient()
    relay = main.LocalPipelineRelay(client, -1)
    await relay._respond_to_user("tell me a joke")
    relay._cancel_pending_background_task()

    assert client.types() == [
        "response.created",
        "response.output_audio_transcript.delta",
        "response.output_audio_transcript.done",
        "response.output_audio.delta",
        "response.done",
    ]
    assert client.json[3]["delta"] == "AAAA"


# ---------------------------------------------------------------------------
# LocalPipelineRelay event order (K2). moonshine_voice 0.1.6 calls its
# listeners synchronously from Transcriber.add_audio (Stream.add_audio ->
# update_transcription -> _emit), i.e. on the event-loop thread that runs
# forward_to_grok. The browser must see speech_stopped -> transcription ->
# response.created, as in realtime mode.
# ---------------------------------------------------------------------------


class _FakeLine:
    def __init__(self, line_id, text):
        self.line_id = line_id
        self.text = text


class _FakeEvent:
    def __init__(self, line):
        self.line = line


class _FakeTranscriber:
    """Emits queued line events synchronously from add_audio, like Moonshine."""

    def __init__(self, listener, events):
        self.listener = listener
        self.events = list(events)
        self.samples = 0

    def add_audio(self, samples, sample_rate):
        self.samples += len(samples)
        events, self.events = self.events, []
        for kind, line in events:
            if kind == "started":
                self.listener.on_line_started(_FakeEvent(line))
            else:
                self.listener.on_line_completed(_FakeEvent(line))


@pytest.fixture
def local_relay(monkeypatch):
    """A LocalPipelineRelay with fake chat, fake TTS and no background work."""
    from app import main

    class FakeTTS:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def send(self, message):
            pass

        def __aiter__(self):
            async def events():
                yield json.dumps({"type": "audio.delta", "delta": "AAAA"})
                yield json.dumps({"type": "audio.done"})

            return events()

    chats = []

    async def fake_chat(self, user_text):
        chats.append(user_text)
        return "Hi there."

    async def fake_update_background(connection_id, transcript, client_ws):
        return None

    monkeypatch.setattr(main, "XAI_API_KEY", TEST_KEY)
    monkeypatch.setattr(main.websockets, "connect", lambda *a, **k: FakeTTS())
    monkeypatch.setattr(main.LocalPipelineRelay, "_call_grok_chat", fake_chat)
    monkeypatch.setattr(main, "update_background_if_needed", fake_update_background)

    def make(events):
        relay = main.LocalPipelineRelay(_RecordingClient(), -1)
        relay.transcriber = _FakeTranscriber(main.MoonshineTranscriptListener(relay), events)
        relay.is_connected = True
        relay.chats = chats
        return relay

    return make


async def _settle_local(relay, timeout=5.0):
    """Wait for the response task, then let any queued send tasks run."""
    deadline = asyncio.get_running_loop().time() + timeout
    while relay.active_response_task is None:
        assert asyncio.get_running_loop().time() < deadline, "no response task started"
        await asyncio.sleep(0.01)
    await relay.active_response_task
    for _ in range(10):
        await asyncio.sleep(0)
    relay._cancel_pending_background_task()


LOCAL_TURN_ORDER = [
    "input_audio_buffer.speech_started",
    "input_audio_buffer.speech_stopped",
    "conversation.item.input_audio_transcription.completed",
    "response.created",
    "response.output_audio_transcript.delta",
    "response.output_audio_transcript.done",
    "response.output_audio.delta",
    "response.done",
]


async def test_local_relay_turn_order_through_forward_to_grok(local_relay):
    line = _FakeLine(7, "tell me a joke")
    relay = local_relay([("started", line), ("completed", line)])
    await relay.forward_to_grok(b"\x00\x00" * 480)
    await _settle_local(relay)

    assert relay.client_ws.types() == LOCAL_TURN_ORDER
    assert relay.client_ws.json[2]["transcript"] == "tell me a joke"
    assert relay.chats == ["tell me a joke"]


async def test_local_relay_turn_order_when_moonshine_calls_from_another_thread(
    local_relay,
):
    """Fallback: a callback from a worker thread is handed to the loop whole,
    so the order is the same and no task is created off the loop thread."""
    from app import main

    line = _FakeLine(3, "hello")
    relay = local_relay([])
    listener = main.MoonshineTranscriptListener(relay)

    def from_worker_thread():
        listener.on_line_started(_FakeEvent(line))
        listener.on_line_completed(_FakeEvent(line))

    await asyncio.to_thread(from_worker_thread)
    await _settle_local(relay)
    assert relay.client_ws.types() == LOCAL_TURN_ORDER


async def test_local_relay_completed_line_is_answered_once(local_relay):
    line = _FakeLine(9, "hi")
    relay = local_relay([("started", line), ("completed", line), ("completed", line)])
    await relay.forward_to_grok(b"\x00\x00" * 480)
    await _settle_local(relay)
    types = relay.client_ws.types()
    assert types.count("conversation.item.input_audio_transcription.completed") == 1
    assert types.count("response.created") == 1
    assert relay.chats == ["hi"]


async def test_local_relay_barge_in_cancels_the_reply_before_speech_started(
    local_relay, monkeypatch
):
    from app import main

    gate = asyncio.Event()

    async def slow_chat(self, user_text):
        await gate.wait()
        return "never"

    monkeypatch.setattr(main.LocalPipelineRelay, "_call_grok_chat", slow_chat)
    first, second = _FakeLine(1, "first"), _FakeLine(2, "second")
    relay = local_relay([("started", first), ("completed", first)])
    await relay.forward_to_grok(b"\x00\x00" * 480)
    for _ in range(5):
        await asyncio.sleep(0)
    reply = relay.active_response_task
    assert relay.client_ws.types()[-1] == "response.created"

    # The user speaks again while the reply is still waiting for the chat.
    relay.transcriber.events = [("started", second)]
    await relay.forward_to_grok(b"\x00\x00" * 480)
    for _ in range(5):
        await asyncio.sleep(0)
    assert reply.cancelled()
    tail = relay.client_ws.types()[4:]
    assert tail.index("response.done") < tail.index("input_audio_buffer.speech_started")


# ---------------------------------------------------------------------------
# GrokRelay: replies we cancelled queue no background or mood (VOICE-1)
# ---------------------------------------------------------------------------

STALE_REPLY = (
    "Aww sweetie, I can't actually see anything right now, "
    "but tell me all about it, I'm dying to know!"
)
VISION_REPLY = "Oh, a red apple! It looks so shiny."


def transcript_delta(rid, text):
    event = {"type": "response.output_audio_transcript.delta", "delta": text}
    if rid is not None:
        event["response_id"] = rid
    return event


def transcript_done(rid, text):
    event = {"type": "response.output_audio_transcript.done", "transcript": text}
    if rid is not None:
        event["response_id"] = rid
    return event


def cancelled_done(rid):
    return {
        "type": "response.done",
        "response_id": rid,
        "response": {"id": rid, "status": "cancelled"},
    }


async def test_trailing_events_of_the_reply_cancelled_by_vision_queue_nothing(
    realtime_relay, monkeypatch
):
    """The trigger phrase's reply r1 is cancelled by the vision query; its
    events already on the wire arrive during the analysis. They are forwarded
    but queue no background/mood; the vision reply r2 still does."""
    relay = realtime_relay
    await feed(relay, created("r1"), transcript_delta("r1", "Aww sweetie, "))

    async def trailing_events():
        await feed(relay, transcript_done("r1", STALE_REPLY), cancelled_done("r1"))

    await _vision_query(relay, monkeypatch, during_analysis=trailing_events)
    assert relay.grok_ws.types() == [
        "response.cancel",
        "conversation.item.create",
        "response.create",
    ]
    assert relay.pending_background_task is None
    assert relay.response_transcripts == {}
    assert relay.cancelled_response_ids == set()  # r1 left on its response.done
    # Still forwarded to the browser unchanged.
    assert relay.client_ws.types() == [
        "response.created",
        "response.output_audio_transcript.delta",
        "response.output_audio_transcript.done",
        "response.done",
        "vision.response",
    ]

    await feed(relay, created("r2"), transcript_delta("r2", VISION_REPLY), done("r2"))
    await relay.pending_background_task
    assert relay.background_calls == [VISION_REPLY]


async def test_trailing_events_after_a_barge_in_queue_nothing(realtime_relay):
    relay = realtime_relay
    await feed(relay, created("r1"), transcript_delta("r1", "Well, "), SPEECH_STARTED)
    assert relay.grok_ws.types() == ["response.cancel"]
    await feed(
        relay,
        transcript_delta("r1", STALE_REPLY),  # long enough for an early queue
        transcript_done("r1", "Well, " + STALE_REPLY),
        cancelled_done("r1"),
    )
    assert relay.pending_background_task is None
    assert relay.response_transcripts == {}
    assert relay.cancelled_response_ids == set()


async def test_a_reply_the_server_cancelled_queues_nothing_on_done(realtime_relay):
    relay = realtime_relay
    await feed(relay, created("r1"), transcript_delta("r1", "Hi."), cancelled_done("r1"))
    assert relay.pending_background_task is None
    assert relay.response_transcripts == {}


async def test_cancelled_reply_without_ids_queues_nothing(realtime_relay, monkeypatch):
    """Events without response ids use the "active" placeholder key."""
    relay = realtime_relay
    await feed(relay, {"type": "response.created"}, transcript_delta(None, "Aww "))

    async def trailing_events():
        await feed(
            relay,
            transcript_done(None, STALE_REPLY),
            {"type": "response.done", "response": {"status": "cancelled"}},
        )

    await _vision_query(relay, monkeypatch, during_analysis=trailing_events)
    assert relay.grok_ws.types()[0] == "response.cancel"
    assert relay.pending_background_task is None

    # The next reply reuses the placeholder key and is tracked again.
    await feed(
        relay,
        {"type": "response.created"},
        transcript_delta(None, VISION_REPLY),
        {"type": "response.done", "response": {"status": "completed"}},
    )
    await relay.pending_background_task
    assert relay.background_calls == [VISION_REPLY]


def audio_delta(rid, delta="AAAA"):
    event = {"type": "response.output_audio.delta", "delta": delta}
    if rid is not None:
        event["response_id"] = rid
    return event


def forwarded_audio(relay) -> list[str]:
    return [
        m.get("response_id") for m in relay.client_ws.json
        if m["type"] == "response.output_audio.delta"
    ]


async def test_audio_of_a_reply_cancelled_by_barge_in_is_not_forwarded(realtime_relay):
    """Audio Grok sent before our cancel reached it would play over the user."""
    relay = realtime_relay
    await feed(relay, created("r1"), audio_delta("r1"), SPEECH_STARTED)
    assert relay.grok_ws.types() == ["response.cancel"]
    await feed(relay, audio_delta("r1"), transcript_delta("r1", "Well, "), cancelled_done("r1"))
    assert forwarded_audio(relay) == ["r1"]  # only the delta from before the cancel
    # The transcript and response.done of the cancelled reply still go through.
    assert relay.client_ws.types()[-2:] == [
        "response.output_audio_transcript.delta",
        "response.done",
    ]

    await feed(relay, created("r2"), audio_delta("r2"), done("r2"))
    assert forwarded_audio(relay) == ["r1", "r2"]


async def test_audio_of_the_stale_vision_reply_is_not_forwarded(realtime_relay, monkeypatch):
    """A reply created during the analysis is cancelled after it. Its audio
    still on the wire would arrive after vision.response, when the browser no
    longer suppresses audio, and play before the vision reply."""
    relay = realtime_relay

    async def reply_arrives():
        await feed(relay, created("late"))

    await _vision_query(relay, monkeypatch, during_analysis=reply_arrives)
    assert relay.grok_ws.types() == [
        "response.cancel",
        "conversation.item.create",
        "response.create",
    ]
    await feed(relay, audio_delta("late"), audio_delta("late"), cancelled_done("late"))
    assert forwarded_audio(relay) == []
    assert relay.client_ws.types() == ["response.created", "vision.response", "response.done"]

    await feed(relay, created("vision"), audio_delta("vision"), done("vision"))
    assert forwarded_audio(relay) == ["vision"]


async def test_audio_without_ids_of_a_cancelled_reply_is_not_forwarded(realtime_relay):
    relay = realtime_relay
    await feed(relay, {"type": "response.created"}, audio_delta(None), SPEECH_STARTED)
    await feed(
        relay,
        audio_delta(None),
        {"type": "response.done", "response": {"status": "cancelled"}},
        {"type": "response.created"},
        audio_delta(None),
    )
    assert forwarded_audio(relay) == [None, None]  # before the cancel, then the new reply


async def test_binary_audio_is_dropped_only_while_a_cancelled_reply_is_alone(realtime_relay):
    relay = realtime_relay
    await feed(relay, created("r1"), SPEECH_STARTED)
    await relay._handle_grok_message(b"\x01")  # nothing else in flight: r1's
    await feed(relay, created("r2"))
    await relay._handle_grok_message(b"\x02")  # r2 in flight: forwarded
    await feed(relay, done("r2"), cancelled_done("r1"))
    await relay._handle_grok_message(b"\x03")  # nothing cancelled any more
    assert relay.client_ws.binary == [b"\x02", b"\x03"]


# ---------------------------------------------------------------------------
# GrokRelay listener: one bad message never ends it (VOICE-2); a lost Grok
# connection is reported and the browser socket closed (VOICE-3)
# ---------------------------------------------------------------------------


class _ScriptedGrokSocket(_FakeGrokSocket):
    """Upstream socket that yields scripted messages, then ends (Grok closed
    the connection) or raises ``end_with``."""

    def __init__(self, messages, end_with=None):
        super().__init__()
        self.messages = list(messages)
        self.end_with = end_with
        self.closed = False

    def __aiter__(self):
        async def messages():
            for message in self.messages:
                yield message if isinstance(message, (bytes, str)) else json.dumps(message)
            if self.end_with is not None:
                raise self.end_with

        return messages()

    async def close(self):
        self.closed = True


class _ClosableClient(_RecordingClient):
    def __init__(self, fail_on=None):
        super().__init__()
        self.close_codes: list[int] = []
        self.fail_on = fail_on  # (event type, exception) raised once

    async def send_json(self, payload):
        if self.fail_on and payload.get("type") == self.fail_on[0]:
            exc, self.fail_on = self.fail_on[1], None
            raise exc
        await super().send_json(payload)

    async def close(self, code=1000, reason=None):
        self.close_codes.append(code)


def listener_relay(monkeypatch, messages, *, end_with=None, client=None):
    from app import main

    async def fake_update_background(connection_id, transcript, client_ws):
        return None

    monkeypatch.setattr(main, "update_background_if_needed", fake_update_background)
    relay = main.GrokRelay(client or _ClosableClient(), -1, "en")
    relay.grok_ws = _ScriptedGrokSocket(messages, end_with)
    relay.is_connected = True
    relay.is_session_configured = True
    return relay


JAPANESE_TURN = [
    created("r1"),
    transcript_delta("r1", "こんにちは♡"),
    {"type": "response.output_audio.delta", "response_id": "r1", "delta": "AAAA"},
    transcript_done("r1", "こんにちは♡ 🚀"),
    done("r1"),
]


async def test_listener_survives_a_stdout_that_cannot_encode_the_reply(monkeypatch):
    """Redirected stdout on Windows is cp1252 with strict errors."""
    import io
    import sys

    monkeypatch.setattr(
        sys, "stdout", io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="strict")
    )
    relay = listener_relay(monkeypatch, JAPANESE_TURN)
    await relay.forward_to_client()
    relay._cancel_pending_background_task()
    assert relay.client_ws.types()[:5] == [
        "response.created",
        "response.output_audio_transcript.delta",
        "response.output_audio.delta",
        "response.output_audio_transcript.done",
        "response.done",
    ]


async def test_one_failing_message_does_not_end_the_listener(monkeypatch):
    client = _ClosableClient(fail_on=("response.created", RuntimeError("boom")))
    relay = listener_relay(monkeypatch, JAPANESE_TURN, client=client)
    await relay.forward_to_client()
    relay._cancel_pending_background_task()
    assert client.types()[:4] == [
        "response.output_audio_transcript.delta",
        "response.output_audio.delta",
        "response.output_audio_transcript.done",
        "response.done",
    ]


LOST_UPSTREAM = {
    "type": "error",
    "error": {"message": "Lost connection to Grok. Reconnect to continue."},
}


@pytest.mark.parametrize(
    "end_with",
    [None, "closed_error", ValueError("bad frame")],
    ids=["grok-closed", "connection-closed-error", "other-error"],
)
async def test_lost_grok_connection_is_reported_and_the_browser_socket_closed(
    monkeypatch, end_with
):
    from app import main

    if end_with == "closed_error":
        end_with = main.websockets.exceptions.ConnectionClosedError(None, None)
    relay = listener_relay(monkeypatch, [created("r1")], end_with=end_with)
    await relay.forward_to_client()
    assert relay.client_ws.json == [created("r1"), LOST_UPSTREAM]
    assert relay.client_ws.close_codes == [1011]
    assert relay.is_connected is False


async def test_no_report_when_the_relay_is_closing(monkeypatch):
    relay = listener_relay(monkeypatch, [created("r1")])
    relay.closing = True
    await relay.forward_to_client()
    assert relay.client_ws.types() == ["response.created"]
    assert relay.client_ws.close_codes == []


async def test_no_report_when_the_browser_is_gone(monkeypatch):
    from app import main

    client = _ClosableClient(fail_on=("response.created", main.WebSocketDisconnect(1006)))
    relay = listener_relay(monkeypatch, JAPANESE_TURN, client=client)
    await relay.forward_to_client()
    assert client.json == []  # the listener stopped at the first failed send
    assert client.close_codes == []
    assert relay.is_connected is False


async def test_close_cancels_the_listener_without_a_report(monkeypatch):
    relay = listener_relay(monkeypatch, [])
    gate = asyncio.Event()

    class Waiting(_ScriptedGrokSocket):
        def __aiter__(self):
            async def messages():
                await gate.wait()
                yield json.dumps(created("never"))

            return messages()

    relay.grok_ws = Waiting([])
    task = asyncio.create_task(relay.forward_to_client())
    relay.tasks.append(task)
    await asyncio.sleep(0)
    await relay.close()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert relay.client_ws.json == []
    assert relay.client_ws.close_codes == []


def test_ws_endpoint_closes_the_browser_socket_when_grok_goes_away(monkeypatch):
    """End to end through /ws: the browser sees the error, then a close (1011),
    so its onclose cleanup runs instead of a session that ignores every turn."""
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    from app import main

    upstream = _ScriptedGrokSocket([{"type": "session.created", "session": {}}])

    async def fake_connect(url, **kwargs):
        return upstream

    monkeypatch.setattr(main.websockets, "connect", fake_connect)
    with TestClient(main.app).websocket_connect("/ws?language=en") as browser:
        assert browser.receive_json()["type"] == "connection.ready"
        assert browser.receive_json()["type"] == "session.created"
        assert browser.receive_json() == LOST_UPSTREAM
        with pytest.raises(WebSocketDisconnect) as closed:
            browser.receive_json()
    assert closed.value.code == 1011
    assert upstream.types() == ["session.update"]
    assert upstream.closed  # relay.close() ran when the endpoint ended
