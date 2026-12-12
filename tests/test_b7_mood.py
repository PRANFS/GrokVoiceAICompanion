"""Plan B7, server side: the topic analyzer's mood reaches the browser.

When analyze_topic_change detects a change, update_background_if_needed sends
{"type": "avatar.mood", "mood": "<free text>"} at once, before the slow
background image request, and then carries on as before. With dynamic
backgrounds off there is no analysis, so there is no mood either (a documented
limit). Both relays queue update_background_if_needed, so both modes get moods.

No network: grok_respond and generate_image are fakes, and a guard fails any
test that would open a real HTTP client.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest

from app import main, xai_client

CID = -7
TEXT = "We just won the lottery, so let's throw a big party tonight!"
IMAGE_URL = "https://example.test/bg.jpg"


def analyzer_reply(changed=True, topic="a festival at night", mood="happy") -> str:
    return json.dumps({"changed": changed, "topic": topic, "mood": mood})


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    """Dummy key, no real HTTP client, fresh per-connection state."""

    def no_real_client(*args, **kwargs):
        pytest.fail("test tried to open a real HTTP client")

    monkeypatch.setattr(httpx, "AsyncClient", no_real_client)
    monkeypatch.setattr(xai_client, "XAI_API_KEY", "test-key-not-real")
    monkeypatch.setattr(main, "conversation_topics", {})
    monkeypatch.setattr(main, "dynamic_bg_enabled", {})


@pytest.fixture
def fakes(monkeypatch):
    """Fake analyzer and image calls that write to one shared timeline."""
    timeline: list[tuple[str, object]] = []
    state = {
        "reply": analyzer_reply(),
        "respond_error": None,
        "images": [IMAGE_URL],
        "image_error": None,
    }

    async def fake_respond(input_items, *, temperature=None, timeout=30.0):
        timeline.append(("grok_respond", None))
        if state["respond_error"] is not None:
            raise state["respond_error"]
        return state["reply"]

    async def fake_generate_image(prompt, **kwargs):
        timeline.append(("generate_image", prompt))
        if state["image_error"] is not None:
            raise state["image_error"]
        return state["images"]

    monkeypatch.setattr(xai_client, "grok_respond", fake_respond)
    monkeypatch.setattr(xai_client, "generate_image", fake_generate_image)
    return SimpleNamespace(timeline=timeline, state=state)


class RecordingClient:
    """Stands in for the browser WebSocket; sends go onto the shared timeline."""

    def __init__(self, timeline: list, fail_types: tuple[str, ...] = ()):
        self.timeline = timeline
        self.fail_types = set(fail_types)
        self.sent: list[dict] = []

    async def send_json(self, payload: dict):
        if payload.get("type") in self.fail_types:
            raise RuntimeError("socket is closing")
        self.sent.append(payload)
        self.timeline.append(("send", payload.get("type")))

    def types(self) -> list[str]:
        return [message.get("type") for message in self.sent]


def steps(timeline: list) -> list[str]:
    return [f"send:{detail}" if kind == "send" else kind for kind, detail in timeline]


# ---------------------------------------------------------------------------
# update_background_if_needed
# ---------------------------------------------------------------------------
async def test_mood_is_sent_on_a_topic_change(fakes):
    client = RecordingClient(fakes.timeline)
    await main.update_background_if_needed(CID, TEXT, client)

    assert client.sent == [
        {"type": "avatar.mood", "mood": "happy"},
        {
            "type": "background.update",
            "image_url": IMAGE_URL,
            "topic": "happy atmosphere, a festival at night",
        },
    ]
    assert main.conversation_topics[CID] == {
        "current_topic": "happy atmosphere, a festival at night",
        "last_background_url": IMAGE_URL,
    }


async def test_mood_is_sent_before_the_image_request(fakes):
    client = RecordingClient(fakes.timeline)
    await main.update_background_if_needed(CID, TEXT, client)

    assert steps(fakes.timeline) == [
        "grok_respond",
        "send:avatar.mood",
        "generate_image",
        "send:background.update",
    ]


async def test_mood_is_sent_when_backgrounds_are_explicitly_on(fakes):
    main.dynamic_bg_enabled[CID] = True
    client = RecordingClient(fakes.timeline)
    await main.update_background_if_needed(CID, TEXT, client)
    assert client.types() == ["avatar.mood", "background.update"]


@pytest.mark.parametrize(
    "reply",
    [
        analyzer_reply(changed=False),
        analyzer_reply(changed=True, topic=""),  # a change without a topic is no change
        "I am not JSON",
    ],
    ids=["unchanged", "changed-without-topic", "unparseable"],
)
async def test_no_mood_without_a_change(fakes, reply):
    fakes.state["reply"] = reply
    client = RecordingClient(fakes.timeline)
    await main.update_background_if_needed(CID, TEXT, client)

    assert client.sent == []
    assert steps(fakes.timeline) == ["grok_respond"]  # no image request either
    assert CID not in main.conversation_topics


async def test_no_mood_when_the_analysis_fails(fakes):
    fakes.state["respond_error"] = xai_client.GrokResponseError(500, "boom")
    client = RecordingClient(fakes.timeline)
    await main.update_background_if_needed(CID, TEXT, client)

    assert client.sent == []
    assert steps(fakes.timeline) == ["grok_respond"]


async def test_no_mood_for_a_too_short_transcript(fakes):
    client = RecordingClient(fakes.timeline)
    await main.update_background_if_needed(CID, "ok", client)

    assert client.sent == []
    assert fakes.timeline == []


async def test_no_mood_when_dynamic_backgrounds_are_off(fakes):
    # The documented B7 limit: the mood rides on the topic analysis, which
    # does not run while dynamic backgrounds are off.
    main.dynamic_bg_enabled[CID] = False
    client = RecordingClient(fakes.timeline)
    await main.update_background_if_needed(CID, TEXT, client)

    assert client.sent == []
    assert fakes.timeline == []  # no analysis, no image request
    assert CID not in main.conversation_topics


async def test_mood_is_still_sent_when_the_image_fails(fakes):
    fakes.state["image_error"] = xai_client.ImageGenerationError(400, "rejected")
    client = RecordingClient(fakes.timeline)
    await main.update_background_if_needed(CID, TEXT, client)

    assert client.sent == [{"type": "avatar.mood", "mood": "happy"}]
    assert steps(fakes.timeline) == [
        "grok_respond",
        "send:avatar.mood",
        "generate_image",
    ]
    # The topic is still recorded, as before B7.
    assert main.conversation_topics[CID]["current_topic"] == (
        "happy atmosphere, a festival at night"
    )


async def test_a_failed_mood_send_does_not_stop_the_background(fakes):
    client = RecordingClient(fakes.timeline, fail_types=("avatar.mood",))
    await main.update_background_if_needed(CID, TEXT, client)

    assert client.types() == ["background.update"]
    assert steps(fakes.timeline) == [
        "grok_respond",
        "generate_image",
        "send:background.update",
    ]


# ---------------------------------------------------------------------------
# analyze_topic_change: the mood value
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"mood": "surprised"}, "surprised"),
        ({"mood": "  Excited "}, "Excited"),  # stripped, otherwise passed through
        ({}, "calm"),  # missing: the default, as before B7
        ({"mood": None}, "calm"),
        ({"mood": "   "}, "calm"),
        ({"mood": 3}, "calm"),
    ],
)
async def test_analyzer_mood_value(fakes, fields, expected):
    fakes.state["reply"] = json.dumps(
        {"changed": True, "topic": "a quiet beach", **fields}
    )
    assert await main.analyze_topic_change(CID, TEXT) == (
        True,
        f"{expected} atmosphere, a quiet beach",
        expected,
    )


# ---------------------------------------------------------------------------
# Both pipelines reach it through their background queue
# ---------------------------------------------------------------------------
def make_realtime_relay(client):
    return main.GrokRelay(client, CID, "en")


def make_local_relay(client):
    return main.LocalPipelineRelay(client, CID)


@pytest.mark.parametrize(
    "make_relay", [make_realtime_relay, make_local_relay], ids=["realtime", "local"]
)
async def test_both_relays_send_the_mood(fakes, make_relay):
    client = RecordingClient(fakes.timeline)
    relay = make_relay(client)

    relay._queue_background_update(TEXT, "test")
    assert relay.pending_background_task is not None
    await relay.pending_background_task

    assert client.types() == ["avatar.mood", "background.update"]
    assert client.sent[0] == {"type": "avatar.mood", "mood": "happy"}
