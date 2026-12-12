"""Tests for app/characters.py (Path B: B2, and B3's job runner and fake mode).

FastAPI's TestClient on a small app with the characters router, the
/character-files mount and a lifespan calling characters.startup()/shutdown().
No network: xai_client.generate_image and grok_respond are fakes, the
decomposer is a fake (or the real one with a fake gradio client), and a guard
fails any test that opens a real HTTP connection or a real gradio client.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import threading
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx
import pytest
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient

from app import character_store as store
from app import characters, xai_client
from app import decomposer as dec

ENV_VARS = (
    "HF_TOKEN",
    "SEETHROUGH_SPACE",
    "SEETHROUGH_URL",
    "SEETHROUGH_RESOLUTION_HF",
    "SEETHROUGH_RESOLUTION_SELF",
    "SEETHROUGH_TIMEOUT_S",
    "CHARACTER_CANDIDATES",
    "CHARACTER_IMAGE_RESOLUTION",
    "CHARACTER_IMAGE_QUALITY",
    "CHARACTER_FAKE_BACKEND",
    "CHARACTER_FAKE_FIXTURES",
)
DESCRIPTION = "a shy librarian with silver twin-tails and round glasses"
PSD = b"8BPS\x00\x01" + b"\x00" * 64
GOOD_CHECK = {
    "single_character": True,
    "facing_viewer": True,
    "eyes_open": True,
    "mouth_open": False,
    "face_unobstructed": True,
    "plain_background": True,
    "note": "mouth looks closed",
}
WAIT_S = 10.0


def png(index: int) -> bytes:
    """A distinct fake PNG per candidate: byte 8 carries the index."""
    return b"\x89PNG\r\n\x1a\n" + bytes([index]) + b"candidate" + b"\x00" * 16


# --------------------------------------------------------------------------
# Fakes
# --------------------------------------------------------------------------


class FakeXai:
    """Replaces xai_client.generate_image and xai_client.grok_respond."""

    def __init__(self):
        self.image_calls: list[dict] = []
        self.check_calls: list[list[dict]] = []
        self.image_error: Exception | None = None
        self.images: list[bytes] | None = None
        self.raw_values: list[str] | None = None
        self.gate: threading.Event | None = None
        self.entered = threading.Event()
        # candidate index -> reply text, or an exception to raise
        self.replies: dict[int, object] = {}

    async def generate_image(
        self,
        prompt,
        *,
        aspect_ratio,
        resolution,
        n=1,
        response_format="url",
        quality=None,
    ):
        self.image_calls.append(
            {
                "prompt": prompt,
                "aspect_ratio": aspect_ratio,
                "resolution": resolution,
                "n": n,
                "response_format": response_format,
                "quality": quality,
            }
        )
        self.entered.set()
        if self.gate is not None:
            await asyncio.to_thread(self.gate.wait, WAIT_S)
        if self.image_error is not None:
            raise self.image_error
        if self.raw_values is not None:
            return list(self.raw_values)
        images = self.images if self.images is not None else [png(i) for i in range(n)]
        return [base64.b64encode(img).decode("ascii") for img in images]

    async def grok_respond(self, input_items, *, temperature=None, timeout=30.0):
        self.check_calls.append(input_items)
        image_url = input_items[-1]["content"][0]["image_url"]
        index = base64.b64decode(image_url.split(",", 1)[1])[8]
        reply = self.replies.get(index, json.dumps(GOOD_CHECK))
        if isinstance(reply, Exception):
            raise reply
        return reply


class FakeEngine:
    """A test decomposer: reports statuses, may wait on a gate, then returns or raises."""

    def __init__(
        self,
        result=PSD,
        statuses=("Connecting", "Connecting", "Separating"),
        gate: threading.Event | None = None,
    ):
        self.result = result
        self.statuses = statuses
        self.gate = gate
        self.started = threading.Event()
        self.cancelled = threading.Event()
        self.calls = 0
        self.images = []

    def describe(self):
        return {
            "provider": "hf_space",
            "target": "test/space",
            "resolution": 768,
            "seed": 42,
        }

    async def decompose(self, image_path, on_status):
        self.calls += 1
        self.images.append(image_path)
        self.started.set()
        for text in self.statuses:
            on_status(text)
        try:
            while self.gate is not None and not self.gate.is_set():
                await asyncio.sleep(0.01)
        except asyncio.CancelledError:
            self.cancelled.set()
            raise
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


class Engines:
    """Replaces decomposer.make_decomposer: hf_space gives ``current``; others are real."""

    def __init__(self, real):
        self.real = real
        self.current = FakeEngine()

    def __call__(self, provider, **kwargs):
        if provider == "hf_space":
            return self.current
        return self.real(provider, **kwargs)


# --------------------------------------------------------------------------
# Fixtures and helpers
# --------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def env(monkeypatch, tmp_path):
    """Clean env, a temporary store, a dummy key, short fake delays, no network."""
    for name in ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(store, "CHARACTERS_DIR", tmp_path / "characters")
    monkeypatch.setattr(xai_client, "XAI_API_KEY", "test-key-not-real")
    monkeypatch.setattr(characters, "FAKE_CANDIDATE_DELAY_S", 0.0)
    monkeypatch.setattr(characters, "FAKE_DECOMPOSE_DELAY_S", 0.1)
    violations: list[str] = []

    def no_network(*args, **kwargs):
        violations.append(repr(args)[:200])
        pytest.fail("test tried to use the network")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", no_network)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", no_network)
    monkeypatch.setattr(dec, "_default_client_factory", no_network)
    yield
    assert not violations, violations


@pytest.fixture(autouse=True)
def xai(monkeypatch):
    fake = FakeXai()
    monkeypatch.setattr(xai_client, "generate_image", fake.generate_image)
    monkeypatch.setattr(xai_client, "grok_respond", fake.grok_respond)
    return fake


@pytest.fixture(autouse=True)
def engines(monkeypatch):
    fake = Engines(dec.make_decomposer)
    monkeypatch.setattr(dec, "make_decomposer", fake)
    return fake


@pytest.fixture
def updates(monkeypatch):
    """Record every store.update call made by app/characters.py, in call order."""
    calls: list[tuple[str, dict]] = []
    real = store.update

    async def spy(char_id, **fields):
        calls.append((char_id, dict(fields)))
        return await real(char_id, **fields)

    monkeypatch.setattr(store, "update", spy)
    return calls


def make_app() -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app):
        await characters.startup()
        try:
            yield
        finally:
            await characters.shutdown()

    app = FastAPI(lifespan=lifespan)
    app.include_router(characters.router)
    store.ensure_dirs()
    app.mount(
        "/character-files",
        StaticFiles(directory=store.CHARACTERS_DIR),
        name="character-files",
    )
    return app


@pytest.fixture
def client():
    with TestClient(make_app()) as test_client:
        yield test_client


def wait_for(client, char_id, predicate, timeout=WAIT_S):
    deadline = time.monotonic() + timeout
    while True:
        response = client.get(f"/characters/{char_id}")
        record = response.json() if response.status_code == 200 else None
        if record is not None and predicate(record):
            return record
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out: HTTP {response.status_code} {record}")
        time.sleep(0.02)


def status_is(*statuses):
    return lambda record: record["status"] in statuses


def make_candidates(client, description=DESCRIPTION):
    response = client.post("/characters/candidates", json={"description": description})
    assert response.status_code == 200, response.text
    return response.json()


def make_character(client, name="Mira", index=0, provider="hf_space"):
    job = make_candidates(client)
    response = client.post(
        "/characters",
        json={
            "job_id": job["job_id"],
            "index": index,
            "name": name,
            "provider": provider,
        },
    )
    assert response.status_code == 202, response.text
    return response.json()


def details_of(updates, char_id):
    """status_detail-only writes (the on_status path), in order."""
    return [
        f["status_detail"]
        for cid, f in updates
        if cid == char_id and set(f) == {"status_detail"}
    ]


# --------------------------------------------------------------------------
# Happy path
# --------------------------------------------------------------------------


def test_happy_path_candidates_create_and_ready(client, xai, engines, updates):
    response = client.post(
        "/characters/candidates", json={"description": "  " + DESCRIPTION + "\n"}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    job_id = body["job_id"]
    assert store.valid_id(job_id)
    assert set(body) == {"job_id", "candidates"}

    prompt = characters.IMAGE_PROMPT_TEMPLATE.format(description=DESCRIPTION)
    assert prompt.startswith(
        "Anime-style character illustration of "
        + DESCRIPTION
        + ".\nExactly one character"
    )
    assert xai.image_calls == [
        {
            "prompt": prompt,
            "aspect_ratio": "1:1",
            "resolution": "1k",
            "n": 2,
            "response_format": "b64_json",
            "quality": None,
        }
    ]

    # One image check per candidate, in the B2 shape.
    assert len(xai.check_calls) == 2
    for items in xai.check_calls:
        assert items[0] == {
            "role": "system",
            "content": characters.IMAGE_CHECK_INSTRUCTION,
        }
        assert items[1]["role"] == "user"
        image_part, text_part = items[1]["content"]
        assert image_part["type"] == "input_image"
        assert image_part["detail"] == "auto"
        assert image_part["image_url"].startswith("data:image/png;base64,")
        assert text_part == {"type": "input_text", "text": "Check this illustration."}

    assert [c["index"] for c in body["candidates"]] == [0, 1]
    for i, candidate in enumerate(body["candidates"]):
        assert candidate["url"] == f"/character-files/_candidates/{job_id}/{i}.png"
        assert candidate["checks"] == GOOD_CHECK
        served = client.get(candidate["url"])
        assert served.status_code == 200
        assert served.content == png(i)

    # The candidate job keeps what POST /characters needs.
    job = json.loads(
        (store.candidate_dir(job_id) / "job.json").read_text(encoding="utf-8")
    )
    assert job["description"] == DESCRIPTION
    assert job["image_prompt"] == prompt
    assert [c["checks"] for c in job["candidates"]] == [GOOD_CHECK] * 2

    response = client.post(
        "/characters",
        json={
            "job_id": job_id,
            "index": 1,
            "name": "  Mira ",
            "provider": "hf_space",
        },
    )
    assert response.status_code == 202, response.text
    summary = response.json()
    char_id = summary["id"]
    assert summary["name"] == "Mira"
    assert summary["status"] == "queued"
    assert summary["thumbnail_url"] == f"/character-files/{char_id}/source.png"

    record = wait_for(client, char_id, status_is("ready", "failed"))
    assert record["status"] == "ready", record
    assert record["description"] == DESCRIPTION
    assert record["image_prompt"] == prompt
    assert record["image_model"] == xai_client.IMAGE_MODEL
    assert record["checks"] == GOOD_CHECK
    assert record["rig"] == {"merge_neck": False}
    assert record["files"] == {
        "source": "source.png",
        "psd": "layers.psd",
        "rig_settings": None,
    }
    assert record["status_detail"] is None
    assert record["error"] is None and record["error_kind"] is None
    d = record["decomposer"]
    assert (d["provider"], d["target"], d["resolution"], d["seed"]) == (
        "hf_space",
        "test/space",
        768,
        42,
    )
    assert isinstance(d["duration_s"], float)

    assert client.get(f"/character-files/{char_id}/layers.psd").content == PSD
    assert client.get(f"/character-files/{char_id}/source.png").content == png(1)
    assert engines.current.calls == 1
    assert engines.current.images[0].name == "source.png"

    # on_status texts reach status_detail once each, in order; then ready.
    assert details_of(updates, char_id) == ["Connecting", "Separating"]
    statuses = [f["status"] for cid, f in updates if cid == char_id and "status" in f]
    assert statuses == ["decomposing", "ready"]

    listing = client.get("/characters").json()
    assert listing == [
        {
            "id": char_id,
            "name": "Mira",
            "status": "ready",
            "created_at": record["created_at"],
            "thumbnail_url": summary["thumbnail_url"],
        }
    ]


def test_candidate_settings_come_from_env(client, xai, monkeypatch):
    monkeypatch.setenv("CHARACTER_CANDIDATES", "3")
    monkeypatch.setenv("CHARACTER_IMAGE_RESOLUTION", "2k")
    monkeypatch.setenv("CHARACTER_IMAGE_QUALITY", "medium")
    body = make_candidates(client)
    assert len(body["candidates"]) == 3
    assert xai.image_calls[-1]["n"] == 3
    assert xai.image_calls[-1]["resolution"] == "2k"
    assert xai.image_calls[-1]["quality"] == "medium"

    monkeypatch.setenv("CHARACTER_CANDIDATES", "11")
    monkeypatch.setenv("CHARACTER_IMAGE_RESOLUTION", "4k")
    monkeypatch.setenv("CHARACTER_IMAGE_QUALITY", "ultra")
    make_candidates(client)
    assert xai.image_calls[-1]["n"] == 2  # the default
    assert xai.image_calls[-1]["resolution"] == "1k"
    assert xai.image_calls[-1]["quality"] is None


def test_providers_endpoint(client, monkeypatch):
    assert client.get("/characters/providers").json() == {
        "hf_space": {"configured": True, "authenticated": False},
        "self_hosted": {"configured": False},
    }
    monkeypatch.setenv("HF_TOKEN", "hf_not_a_real_token")
    monkeypatch.setenv("SEETHROUGH_URL", "http://gpu.local:7860")
    body = client.get("/characters/providers").json()
    assert body == {
        "hf_space": {"configured": True, "authenticated": True},
        "self_hosted": {"configured": True},
    }
    assert "hf_not_a_real_token" not in json.dumps(body)


# --------------------------------------------------------------------------
# Candidate errors
# --------------------------------------------------------------------------


def test_candidates_502_carries_the_api_message(client, xai):
    message = "Generated image rejected by content moderation."
    xai.image_error = xai_client.ImageGenerationError(400, message)
    response = client.post("/characters/candidates", json={"description": DESCRIPTION})
    assert response.status_code == 502
    assert response.json() == {"detail": message}
    assert xai.check_calls == []
    assert list((store.CHARACTERS_DIR / store.CANDIDATES_DIRNAME).iterdir()) == []

    # The lock was released: the next job runs.
    xai.image_error = None
    make_candidates(client)


def test_candidates_409_while_another_job_runs(client, xai):
    xai.gate = threading.Event()
    results = {}

    def first():
        results["first"] = client.post(
            "/characters/candidates", json={"description": DESCRIPTION}
        )

    thread = threading.Thread(target=first)
    thread.start()
    try:
        assert xai.entered.wait(WAIT_S)
        second = client.post(
            "/characters/candidates", json={"description": DESCRIPTION}
        )
        assert second.status_code == 409
        assert "already being generated" in second.json()["detail"]
    finally:
        xai.gate.set()
        thread.join(WAIT_S)
    assert results["first"].status_code == 200
    assert len(xai.image_calls) == 1  # the double click paid once
    xai.gate = None
    make_candidates(client)
    assert len(xai.image_calls) == 2


def test_check_garbage_gives_null_checks(client, xai, monkeypatch):
    monkeypatch.setenv("CHARACTER_CANDIDATES", "4")  # one candidate per failure kind
    fenced_ok = (
        "```json\n" + json.dumps({**GOOD_CHECK, "note": "mouth\nclosed"}) + "\n```"
    )
    xai.replies = {
        0: fenced_ok,
        1: "I cannot evaluate this image.",
        2: xai_client.GrokResponseError(500, "upstream error"),
        3: json.dumps({**GOOD_CHECK, "eyes_open": "yes"}),
    }
    body = make_candidates(client)
    checks = [c["checks"] for c in body["candidates"]]
    assert checks[0] == {**GOOD_CHECK, "note": "mouth closed"}
    assert checks[1:] == [None, None, None]

    response = client.post(
        "/characters",
        json={
            "job_id": body["job_id"],
            "index": 1,
            "name": "Mira",
            "provider": "hf_space",
        },
    )
    assert response.status_code == 202
    record = wait_for(client, response.json()["id"], status_is("ready"))
    assert record["checks"] is None


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"description": ""},
        {"description": "   \n\t "},
        {"description": "x" * 501},
        {"description": 5},
        {"description": None},
        ["a list"],
        "not json",
    ],
)
def test_candidates_400_on_bad_input(client, xai, payload):
    if payload == "not json":
        response = client.post(
            "/characters/candidates",
            content=b"{oops",
            headers={"content-type": "application/json"},
        )
    else:
        response = client.post("/characters/candidates", json=payload)
    assert response.status_code == 400, response.text
    assert isinstance(response.json()["detail"], str)
    assert xai.image_calls == []


@pytest.mark.parametrize(
    "content_type",
    [
        None,
        "text/plain;charset=UTF-8",
        "application/x-www-form-urlencoded",
        "multipart/form-data; boundary=x",
        "application/jsonx",
    ],
)
def test_bodies_must_be_declared_as_json(client, xai, content_type):
    """Cross-site "simple requests" (text/plain, form, untyped) get 415 before
    anything runs, so another website cannot start paid generation."""
    char_id = make_character(client)["id"]
    wait_for(client, char_id, status_is("ready"))
    xai.image_calls.clear()
    headers = {"content-type": content_type} if content_type else {}
    body = json.dumps({"description": DESCRIPTION}).encode()
    for method, url in (
        ("POST", "/characters/candidates"),
        ("POST", "/characters"),
        ("PATCH", f"/characters/{char_id}"),
        ("PUT", f"/characters/{char_id}/rig-settings"),
    ):
        response = client.request(method, url, content=body, headers=headers)
        assert response.status_code == 415, (method, url, response.text)
        assert "application/json" in response.json()["detail"]
    assert xai.image_calls == []
    assert client.get(f"/characters/{char_id}").json()["files"]["rig_settings"] is None


def test_json_content_type_with_parameters_is_accepted(client, xai):
    response = client.post(
        "/characters/candidates",
        content=json.dumps({"description": DESCRIPTION}).encode(),
        headers={"content-type": "Application/JSON; charset=utf-8"},
    )
    assert response.status_code == 200, response.text


def test_candidates_description_of_500_characters_is_accepted(client, xai):
    make_candidates(client, "y" * 500)
    assert xai.image_calls[0]["prompt"].startswith(
        "Anime-style character illustration of yyy"
    )


def test_candidates_503_without_api_key(client, xai, monkeypatch):
    monkeypatch.setattr(xai_client, "XAI_API_KEY", None)
    response = client.post("/characters/candidates", json={"description": DESCRIPTION})
    assert response.status_code == 503
    assert "XAI_API_KEY" in response.json()["detail"]
    assert xai.image_calls == []


@pytest.mark.parametrize(
    "raw", [["%%%not base64%%%"], [base64.b64encode(b"GIF89a....").decode()]]
)
def test_candidates_502_on_unusable_image_data(client, xai, raw):
    xai.raw_values = raw
    response = client.post("/characters/candidates", json={"description": DESCRIPTION})
    assert response.status_code == 502
    assert response.json()["detail"] == characters.BAD_IMAGE_MESSAGE
    assert xai.check_calls == []
    assert list((store.CHARACTERS_DIR / store.CANDIDATES_DIRNAME).iterdir()) == []


# --------------------------------------------------------------------------
# POST /characters errors
# --------------------------------------------------------------------------


def test_create_400_for_unconfigured_provider(client):
    job = make_candidates(client)
    base = {"job_id": job["job_id"], "index": 0, "name": "Mira"}

    response = client.post("/characters", json={**base, "provider": "self_hosted"})
    assert response.status_code == 400
    assert "SEETHROUGH_URL" in response.json()["detail"]

    response = client.post("/characters", json={**base, "provider": "my_gpu"})
    assert response.status_code == 400
    assert response.json()["detail"] == "Unknown layer-separation provider."

    response = client.post("/characters", json={**base, "provider": 7})
    assert response.status_code == 400

    assert client.get("/characters").json() == []
    assert [p for p in store.CHARACTERS_DIR.iterdir() if p.name != "_candidates"] == []


def test_create_400_for_bad_job_index_or_name(client):
    job = make_candidates(client)
    good = {"job_id": job["job_id"], "index": 0, "name": "Mira", "provider": "hf_space"}
    cases = [
        {**good, "job_id": store.new_id()},  # unknown job
        {**good, "job_id": "../x"},
        {**good, "job_id": job["job_id"].upper()},
        {**good, "job_id": None},
        {**good, "index": 2},  # only 2 candidates (0 and 1)
        {**good, "index": 7},
        {**good, "index": 10},
        {**good, "index": -1},
        {**good, "index": "1"},
        {**good, "index": True},
        {**good, "index": 1.0},
        {**good, "name": ""},
        {**good, "name": "   "},
        {**good, "name": "x" * 41},
        {**good, "name": None},
    ]
    for payload in cases:
        response = client.post("/characters", json=payload)
        assert response.status_code == 400, (payload, response.text)
        assert isinstance(response.json()["detail"], str)
    assert client.get("/characters").json() == []


def test_create_409_when_the_same_candidate_is_used_twice(client):
    job = make_candidates(client)
    payload = {
        "job_id": job["job_id"],
        "index": 1,
        "name": "Mira",
        "provider": "hf_space",
    }
    first = client.post("/characters", json=payload)
    assert first.status_code == 202
    again = client.post("/characters", json=payload)
    assert again.status_code == 409
    # Another candidate of the same job is fine.
    assert client.post("/characters", json={**payload, "index": 0}).status_code == 202
    # After the first character is deleted, its candidate can be used again.
    wait_for(client, first.json()["id"], status_is("ready"))
    assert client.delete(f"/characters/{first.json()['id']}").status_code == 204
    assert client.post("/characters", json=payload).status_code == 202


# --------------------------------------------------------------------------
# IDs
# --------------------------------------------------------------------------

BAD_IDS = [
    "A" * 32,  # upper case
    "ABCDEF0123456789ABCDEF0123456789",
    "g" * 32,
    "a" * 31,
    "a" * 33,
    "_candidates",
    "candidates",
    "..",
    "...",
    "%2e%2e",
    "..%2Fx",
    "..%5Cx",
    "%2e%2e%2f%2e%2e%2fetc",
    "a" * 32 + "%00",
]


def test_invalid_ids_give_404_without_touching_the_disk(client, monkeypatch):
    touched: list[tuple[str, tuple]] = []
    for name in (
        "read",
        "update",
        "delete",
        "write_rig_settings",
        "delete_rig_settings",
        "character_dir",
        "source_path",
        "psd_path",
        "rig_settings_path",
    ):
        real = getattr(store, name)

        def spy(*args, _real=real, _name=name, **kwargs):
            touched.append((_name, args))
            return _real(*args, **kwargs)

        monkeypatch.setattr(store, name, spy)

    for bad in BAD_IDS:
        for method, path, kwargs in (
            ("GET", f"/characters/{bad}", {}),
            ("PATCH", f"/characters/{bad}", {"json": {"name": "X"}}),
            ("DELETE", f"/characters/{bad}", {}),
            ("POST", f"/characters/{bad}/retry", {}),
            ("PUT", f"/characters/{bad}/rig-settings", {"json": {"a": 1}}),
            ("DELETE", f"/characters/{bad}/rig-settings", {}),
        ):
            response = client.request(method, path, **kwargs)
            assert response.status_code == 404, (method, path, response.status_code)
    assert touched == []

    # A well-formed ID that does not exist is also 404.
    missing = store.new_id()
    assert client.get(f"/characters/{missing}").status_code == 404
    assert client.patch(f"/characters/{missing}", json={"name": "X"}).status_code == 404
    assert client.delete(f"/characters/{missing}").status_code == 404
    assert client.post(f"/characters/{missing}/retry").status_code == 404
    assert (
        client.put(f"/characters/{missing}/rig-settings", json={"a": 1}).status_code
        == 404
    )
    assert client.delete(f"/characters/{missing}/rig-settings").status_code == 404


# --------------------------------------------------------------------------
# Jobs: failure, retry, delete, one at a time, shutdown and restart
# --------------------------------------------------------------------------


def test_failed_job_records_kind_and_message_and_retry_only_when_failed(
    client, engines
):
    failing = FakeEngine(
        result=dec.DecomposeError(
            "quota",
            dec.MESSAGES["quota"],
            "SYNTHETIC: You have exceeded your GPU quota",
        )
    )
    engines.current = failing
    summary = make_character(client)
    char_id = summary["id"]
    record = wait_for(client, char_id, status_is("failed"))
    assert record["error_kind"] == "quota"
    assert record["error"] == dec.MESSAGES["quota"]
    assert record["status_detail"] == dec.MESSAGES["quota"]
    assert record["files"]["psd"] is None
    time.sleep(0.2)
    assert failing.calls == 1  # no automatic retry

    succeeding = FakeEngine()
    engines.current = succeeding
    response = client.post(f"/characters/{char_id}/retry")
    assert response.status_code == 202
    assert response.json()["status"] == "queued"
    record = wait_for(client, char_id, status_is("ready"))
    assert record["error"] is None and record["error_kind"] is None
    assert (failing.calls, succeeding.calls) == (1, 1)

    response = client.post(f"/characters/{char_id}/retry")
    assert response.status_code == 409  # ready


def test_retry_409_while_running(client, engines):
    gate = threading.Event()
    engines.current = FakeEngine(gate=gate)
    char_id = make_character(client)["id"]
    try:
        assert engines.current.started.wait(WAIT_S)
        assert client.post(f"/characters/{char_id}/retry").status_code == 409
    finally:
        gate.set()
    wait_for(client, char_id, status_is("ready"))


def test_unexpected_error_marks_failed(client, engines):
    engines.current = FakeEngine(result=ValueError("a bug"))
    char_id = make_character(client)["id"]
    record = wait_for(client, char_id, status_is("failed"))
    assert record["error_kind"] == "unavailable"
    assert record["error"] == characters.INTERNAL_ERROR_MESSAGE


def test_delete_cancels_a_running_job(client, engines):
    engine = FakeEngine(gate=threading.Event())  # never released
    engines.current = engine
    char_id = make_character(client)["id"]
    assert engine.started.wait(WAIT_S)
    wait_for(client, char_id, status_is("decomposing"))

    response = client.delete(f"/characters/{char_id}")
    assert response.status_code == 204
    assert response.content == b""
    assert engine.cancelled.is_set()
    assert client.get(f"/characters/{char_id}").status_code == 404
    assert not (store.CHARACTERS_DIR / char_id).exists()
    assert client.delete(f"/characters/{char_id}").status_code == 404


def test_one_job_at_a_time_and_delete_of_a_waiting_job(client, engines):
    gate = threading.Event()
    first = FakeEngine(gate=gate)
    engines.current = first
    a = make_character(client, name="A")["id"]
    assert first.started.wait(WAIT_S)

    second = FakeEngine()
    engines.current = second
    b = make_character(client, name="B")["id"]
    record = wait_for(
        client, b, lambda r: r["status_detail"] == characters.WAITING_TEXT
    )
    assert record["status"] == "queued"

    third = FakeEngine()
    engines.current = third
    c = make_character(client, name="C")["id"]
    wait_for(client, c, lambda r: r["status_detail"] == characters.WAITING_TEXT)
    assert client.delete(f"/characters/{c}").status_code == 204

    time.sleep(0.1)
    assert not second.started.is_set()
    # The runner builds its decomposer when the job's slot opens.
    engines.current = second
    gate.set()
    wait_for(client, a, status_is("ready"))
    wait_for(client, b, status_is("ready"))
    assert (first.calls, second.calls, third.calls) == (1, 1, 0)


def test_shutdown_cancels_jobs_and_startup_marks_them_interrupted(engines):
    engine = FakeEngine(gate=threading.Event())
    engines.current = engine
    with TestClient(make_app()) as client:
        char_id = make_character(client)["id"]
        assert engine.started.wait(WAIT_S)
        wait_for(client, char_id, status_is("decomposing"))
    assert engine.cancelled.is_set()
    assert store.read(char_id)["status"] == "decomposing"

    engines.current = FakeEngine()
    with TestClient(make_app()) as client:
        record = client.get(f"/characters/{char_id}").json()
        assert record["status"] == "failed"
        assert record["error_kind"] == "interrupted"
        assert record["error"] == store.INTERRUPTED_MESSAGE
        assert client.post(f"/characters/{char_id}/retry").status_code == 202
        wait_for(client, char_id, status_is("ready"))


def test_startup_prunes_old_candidates():
    store.ensure_dirs()
    old_job, new_job = store.new_id(), store.new_id()
    asyncio.run(store.save_candidates(old_job, [png(0)]))
    asyncio.run(store.save_candidates(new_job, [png(0)]))
    two_days_ago = time.time() - 48 * 3600
    os.utime(store.candidate_dir(old_job), (two_days_ago, two_days_ago))
    with TestClient(make_app()):
        pass
    assert not store.candidate_dir(old_job).exists()
    assert store.candidate_dir(new_job).exists()


# --------------------------------------------------------------------------
# PATCH and rig settings
# --------------------------------------------------------------------------


def test_patch_name_and_merge_neck(client):
    char_id = make_character(client)["id"]
    wait_for(client, char_id, status_is("ready"))
    url = f"/characters/{char_id}"

    response = client.patch(url, json={"name": "  Nova  "})
    assert response.status_code == 200
    assert response.json()["name"] == "Nova"
    assert set(response.json()) == {
        "id",
        "name",
        "status",
        "created_at",
        "thumbnail_url",
    }

    assert client.patch(url, json={"rig": {"merge_neck": True}}).status_code == 200
    assert client.get(url).json()["rig"] == {"merge_neck": True}
    assert (
        client.patch(url, json={"name": "Z", "rig": {"merge_neck": False}}).status_code
        == 200
    )
    record = client.get(url).json()
    assert (record["name"], record["rig"]) == ("Z", {"merge_neck": False})

    for body in (
        {},
        {"status": "ready"},
        {"rig": {"merge_neck": "yes"}},
        {"rig": {"x": 1}},
        {"rig": None},
        {"name": ""},
        {"name": "x" * 41},
        {"name": 3},
        [1],
    ):
        response = client.patch(url, json=body)
        assert response.status_code == 400, (body, response.text)
    assert client.get(url).json()["name"] == "Z"


def test_rig_settings_put_and_limits(client):
    char_id = make_character(client)["id"]
    wait_for(client, char_id, status_is("ready"))
    url = f"/characters/{char_id}/rig-settings"

    settings = {"version": 1, "anchors": {"mouth": [0.5, 0.62]}}
    response = client.put(url, json=settings)
    assert response.status_code == 204
    assert response.content == b""
    assert client.get(f"/characters/{char_id}").json()["files"]["rig_settings"] == (
        "rig-settings.json"
    )
    assert (
        client.get(f"/character-files/{char_id}/rig-settings.json").json() == settings
    )

    # Over 256 KB of JSON: 413, and the stored settings are unchanged.
    response = client.put(url, json={"blob": "x" * (300 * 1024)})
    assert response.status_code == 413
    assert (
        client.get(f"/character-files/{char_id}/rig-settings.json").json() == settings
    )

    # A pretty-printed export is judged by its JSON size, not its whitespace.
    numbers = {"weights": [0] * 60000}
    pretty = json.dumps(numbers, indent=2).encode()
    assert len(pretty) > store.MAX_RIG_SETTINGS_BYTES
    assert len(json.dumps(numbers).encode()) <= store.MAX_RIG_SETTINGS_BYTES
    headers = {"content-type": "application/json"}
    assert client.put(url, content=pretty, headers=headers).status_code == 204

    # A huge body is refused before it is parsed.
    huge = b'{"a": "' + b"x" * (characters.RIG_SETTINGS_BODY_LIMIT + 10) + b'"}'
    assert client.put(url, content=huge, headers=headers).status_code == 413

    for body in (b"[1, 2]", b'"text"', b"not json", b'{"a": NaN}', b""):
        response = client.put(url, content=body, headers=headers)
        assert response.status_code == 400, (body, response.text)


def test_rig_settings_delete(client):
    char_id = make_character(client)["id"]
    wait_for(client, char_id, status_is("ready"))
    url = f"/characters/{char_id}/rig-settings"
    file_url = f"/character-files/{char_id}/rig-settings.json"
    assert client.put(url, json={"version": 1}).status_code == 204
    assert client.get(file_url).status_code == 200

    response = client.delete(url)
    assert response.status_code == 204
    assert response.content == b""
    record = client.get(f"/characters/{char_id}").json()
    assert record["files"]["rig_settings"] is None
    assert record["files"]["psd"] == "layers.psd"  # nothing else changes
    assert record["status"] == "ready"
    assert client.get(file_url).status_code == 404

    # Idempotent: removing tuning that is not there is still 204.
    assert client.delete(url).status_code == 204
    assert client.get(f"/characters/{char_id}").json()["files"]["rig_settings"] is None

    # New tuning can be imported again afterwards.
    assert client.put(url, json={"version": 2}).status_code == 204
    assert client.get(file_url).json() == {"version": 2}
    assert client.get(f"/characters/{char_id}").json()["files"]["rig_settings"] == (
        "rig-settings.json"
    )


def test_rig_settings_delete_500_when_the_file_stays_locked(client, monkeypatch):
    char_id = make_character(client)["id"]
    wait_for(client, char_id, status_is("ready"))

    async def locked(_char_id):
        raise store.CharacterStoreError("file in use")

    monkeypatch.setattr(store, "delete_rig_settings", locked)
    response = client.delete(f"/characters/{char_id}/rig-settings")
    assert response.status_code == 500
    assert response.json()["detail"]


# --------------------------------------------------------------------------
# The real SeeThroughDecomposer behind the runner (fake gradio client)
# --------------------------------------------------------------------------

SPACE_BASE = "https://fake-space.hf.space/gradio_api/"
REMOTE_PATH = "/tmp/gradio/abc/seethrough_output.psd"


@dataclass
class GradioStatus:
    code: str
    rank: int | None = None
    queue_size: int | None = None
    eta: float | None = None


class GradioJob:
    def __init__(self):
        self.statuses = [
            GradioStatus("STARTING"),
            GradioStatus("IN_QUEUE", rank=0, queue_size=2, eta=30.0),
            GradioStatus("PROCESSING"),
        ]
        self.polls = 0

    def status(self):
        status = self.statuses[min(self.polls, len(self.statuses) - 1)]
        self.polls += 1
        return status

    def done(self):
        return self.polls > len(self.statuses)

    def result(self, timeout=None):
        url = SPACE_BASE + "file=" + REMOTE_PATH
        return ({"path": REMOTE_PATH, "url": url, "size": len(PSD)}, [])

    def cancel(self):
        return True


class GradioClient:
    src_prefixed = SPACE_BASE

    def __init__(self):
        self.job = GradioJob()
        self.submitted = None
        self.closed = False

    def submit(self, **kwargs):
        self.submitted = kwargs
        return self.job

    def close(self):
        self.closed = True


def test_runner_with_the_real_decomposer(client, engines, monkeypatch, updates):
    gradio = GradioClient()
    fetched = []

    def serve(request: httpx.Request) -> httpx.Response:
        fetched.append(str(request.url))
        return httpx.Response(200, content=PSD)

    real = engines.real

    def make(provider, **kwargs):
        engine = real(
            provider,
            client_factory=lambda src, token: gradio,
            http_transport=httpx.MockTransport(serve),
        )
        engine.poll_interval_s = 0.01
        return engine

    monkeypatch.setattr(dec, "make_decomposer", make)
    char_id = make_character(client)["id"]
    record = wait_for(client, char_id, status_is("ready", "failed"))
    assert record["status"] == "ready", record
    assert record["decomposer"]["target"] == dec.DEFAULT_SPACE
    assert gradio.submitted["resolution"] == 768
    assert gradio.submitted["seed"] == 42
    assert gradio.submitted["tblr_split"] is False
    assert gradio.submitted["api_name"] == "/inference"
    assert gradio.closed
    assert fetched == [SPACE_BASE + "file=" + REMOTE_PATH]
    assert client.get(f"/character-files/{char_id}/layers.psd").content == PSD
    assert details_of(updates, char_id) == [
        dec.STATUS_CONNECTING,
        dec.STATUS_SENDING,
        "Waiting in the Hugging Face queue (position 1 of 2, about 30 s)",
        dec.STATUS_PROCESSING,
        dec.STATUS_DOWNLOADING,
    ]


# --------------------------------------------------------------------------
# Fake mode
# --------------------------------------------------------------------------


def make_fixtures(folder, source=None, psd=PSD + b"fake fixture"):
    folder.mkdir(parents=True, exist_ok=True)
    if source is not None:
        (folder / "character_source.png").write_bytes(source)
    if psd is not None:
        (folder / "character.psd").write_bytes(psd)
    return folder


def test_fake_mode_end_to_end(tmp_path, monkeypatch, xai, engines, updates, caplog):
    source = png(7)
    psd = PSD + b"fake fixture"
    fixtures = make_fixtures(tmp_path / "fixtures", source=source, psd=psd)
    monkeypatch.setenv("CHARACTER_FAKE_BACKEND", "1")
    monkeypatch.setenv("CHARACTER_FAKE_FIXTURES", str(fixtures))
    monkeypatch.setenv("CHARACTER_CANDIDATES", "3")
    monkeypatch.setattr(xai_client, "XAI_API_KEY", None)  # fake mode needs no key
    monkeypatch.setattr(dec, "make_decomposer", engines.real)

    with (
        caplog.at_level(logging.WARNING, logger="app.characters"),
        TestClient(make_app()) as client,
    ):
        assert any(
            "FAKE character backend is ON" in r.getMessage() for r in caplog.records
        )
        assert (
            client.get("/characters/providers").json()["hf_space"]["configured"] is True
        )

        body = make_candidates(client)
        assert len(body["candidates"]) == 3
        for candidate in body["candidates"]:
            assert candidate["checks"] == characters.FAKE_CHECKS
            assert client.get(candidate["url"]).content == source

        base = {"job_id": body["job_id"], "index": 1, "name": "Fake"}
        response = client.post("/characters", json={**base, "provider": "self_hosted"})
        assert response.status_code == 400  # same provider rules as the real mode

        response = client.post("/characters", json={**base, "provider": "hf_space"})
        assert response.status_code == 202
        char_id = response.json()["id"]
        record = wait_for(client, char_id, status_is("ready", "failed"))
        assert record["status"] == "ready", record
        assert record["image_model"] == characters.FAKE_IMAGE_MODEL
        assert record["checks"] == characters.FAKE_CHECKS
        assert record["decomposer"]["target"] == characters.FAKE_TARGET
        assert record["decomposer"]["provider"] == "hf_space"
        assert client.get(f"/character-files/{char_id}/layers.psd").content == psd
        assert details_of(updates, char_id) == list(characters.FAKE_STATUS_TEXTS)

    assert xai.image_calls == [] and xai.check_calls == []


@pytest.mark.parametrize(
    "source,psd,expected",
    [
        (None, PSD, "no character_source"),
        (png(0), None, "character.psd is missing"),
        (b"GIF89a not an image we take", PSD, "not a PNG, JPEG or WebP"),
        (png(0), b"PK\x03\x04 a zip, not a psd" + b"\x00" * 30, "not a PSD"),
    ],
)
def test_fake_mode_refuses_to_start_without_usable_fixtures(
    tmp_path, monkeypatch, source, psd, expected
):
    fixtures = make_fixtures(tmp_path / "fixtures", source=source, psd=psd)
    monkeypatch.setenv("CHARACTER_FAKE_BACKEND", "1")
    monkeypatch.setenv("CHARACTER_FAKE_FIXTURES", str(fixtures))
    with pytest.raises(RuntimeError, match=expected):
        asyncio.run(characters.startup())
    with pytest.raises(RuntimeError), TestClient(make_app()):
        pass


def test_fake_mode_is_off_by_default_and_reads_truthy_values(monkeypatch):
    assert characters.fake_mode() is False
    for value in ("1", "true", "YES", " on "):
        monkeypatch.setenv("CHARACTER_FAKE_BACKEND", value)
        assert characters.fake_mode() is True
    for value in ("0", "", "false", "no"):
        monkeypatch.setenv("CHARACTER_FAKE_BACKEND", value)
        assert characters.fake_mode() is False


def test_normalize_checks():
    assert characters.normalize_checks(GOOD_CHECK) == GOOD_CHECK
    no_note = {k: v for k, v in GOOD_CHECK.items() if k != "note"}
    assert characters.normalize_checks(no_note) == {**no_note, "note": ""}
    assert characters.normalize_checks({**GOOD_CHECK, "extra": 1}) == GOOD_CHECK
    assert (
        characters.normalize_checks({**GOOD_CHECK, "note": "x" * 999})["note"]
        == "x" * 200
    )
    assert characters.normalize_checks({**GOOD_CHECK, "facing_viewer": 1}) is None
    assert characters.normalize_checks(no_note | {"plain_background": None}) is None
    assert characters.normalize_checks([GOOD_CHECK]) is None
