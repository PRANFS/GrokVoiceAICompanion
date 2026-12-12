"""Tests for app/decomposer.py (Path B, B3) with a fake Gradio client.

No network: the client factory and the HTTP transport are injected.
"""

from __future__ import annotations

import asyncio
import threading
import time
from dataclasses import dataclass
from datetime import datetime

import httpx
import pytest
from gradio_client.exceptions import AppError
from gradio_client.utils import Status

from app import decomposer as dec

PSD = b"8BPS\x00\x01" + b"\x00" * 200
SPACE_BASE = "https://fake-space.hf.space/gradio_api/"
REMOTE_PATH = "/tmp/gradio/abc123/seethrough_output.psd"
PSD_URL = SPACE_BASE + "file=" + REMOTE_PATH
TOKEN = "hf_test_token_value_not_real"
PSD_SIZE = len(PSD)


@dataclass
class FakeStatus:
    code: object
    rank: int | None = None
    queue_size: int | None = None
    eta: float | None = None


def file_data(url=PSD_URL, path=REMOTE_PATH, size=PSD_SIZE):
    return {
        "path": path,
        "url": url,
        "size": size,
        "orig_name": "seethrough_output.psd",
        "mime_type": None,
        "is_stream": False,
        "meta": {"_type": "gradio.FileData"},
    }


GOOD_RESULT = (file_data(), [{"image": {"path": "/tmp/x.webp"}, "caption": "face"}])


class FakeJob:
    """Reports `statuses` one per poll; done() turns true after `done_after` polls."""

    def __init__(self, statuses=(), done_after=None, result=GOOD_RESULT, exc=None):
        self.statuses = list(statuses) or [FakeStatus("PROCESSING")]
        self.done_after = done_after  # None: never finishes
        self.done_calls = 0
        self.status_calls = 0
        self._result = result
        self._exc = exc
        self.cancelled = threading.Event()
        self.threads: set[threading.Thread] = set()
        self.lock = threading.Lock()

    @property
    def finished(self) -> bool:
        return self.done_after is not None and self.done_calls > self.done_after

    def done(self):
        with self.lock:
            self.threads.add(threading.current_thread())
            self.done_calls += 1
            return self.finished

    def status(self):
        with self.lock:
            self.threads.add(threading.current_thread())
            i = min(self.status_calls, len(self.statuses) - 1)
            self.status_calls += 1
            return self.statuses[i]

    def result(self, timeout=None):
        if self._exc is not None:
            raise self._exc
        return self._result

    def cancel(self):
        self.cancelled.set()
        return True


class FakeClient:
    def __init__(self, job, src_prefixed=SPACE_BASE):
        self.job = job
        self.src_prefixed = src_prefixed
        self.submitted: dict | None = None
        self.closed = threading.Event()

    def submit(self, **kwargs):
        self.submitted = kwargs
        return self.job

    def close(self):
        self.closed.set()


class Factory:
    def __init__(self, client=None, exc=None, block: threading.Event | None = None):
        self.client = client
        self.exc = exc
        self.block = block
        self.calls: list[tuple[str, str | None]] = []

    def __call__(self, src, token):
        self.calls.append((src, token))
        if self.block is not None:
            self.block.wait(10)
        if self.exc is not None:
            raise self.exc
        return self.client


class Server:
    """httpx MockTransport handler serving the PSD; records requests."""

    def __init__(self, body=PSD, status=200, require_token=False, job=None, headers=None):
        self.body = body
        self.status = status
        self.require_token = require_token  # 401 unless X-HF-Authorization is sent
        self.job = job
        self.headers = headers
        self.requests: list[httpx.Request] = []
        self.done_when_fetched: list[bool] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.job is not None:
            self.done_when_fetched.append(self.job.finished)
        if self.require_token and "x-hf-authorization" not in request.headers:
            return httpx.Response(401)
        return httpx.Response(self.status, content=self.body, headers=self.headers)

    @property
    def transport(self):
        return httpx.MockTransport(self)


ENV_VARS = ("HF_TOKEN", "SEETHROUGH_SPACE", "SEETHROUGH_URL", "SEETHROUGH_RESOLUTION_HF",
            "SEETHROUGH_RESOLUTION_SELF", "SEETHROUGH_TIMEOUT_S")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    """Tests must not see a real .env loaded by another test module."""
    for name in ENV_VARS:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def image(tmp_path):
    path = tmp_path / "source.jpg"
    path.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 64)
    return path


def make(job=None, *, factory=None, server=None, token=TOKEN, timeout_s=30,
         provider="hf_space", src="24yearsold/see-through-demo"):
    job = job if job is not None else FakeJob(done_after=1)
    factory = factory or Factory(FakeClient(job))
    server = server or Server(job=job)
    d = dec.SeeThroughDecomposer(
        src, token, 768, timeout_s=timeout_s, provider=provider,
        client_factory=factory, http_transport=server.transport, poll_interval_s=0.01,
    )
    return d, job, factory, server


class Recorder:
    def __init__(self):
        self.texts: list[str] = []
        self.thread_ids: set[int] = set()

    def __call__(self, text):
        self.texts.append(text)
        self.thread_ids.add(threading.get_ident())


# ------------------------------------------------------------- status texts


def test_queue_position_status_text():
    st = FakeStatus("IN_QUEUE", rank=1, queue_size=3, eta=42.4)
    assert dec.status_text(st) == "Waiting in the Hugging Face queue (position 2 of 3, about 42 s)"
    # The real gradio enum, rank 0 (0-based) and the eta recorded in B0 S4.
    st = FakeStatus(Status.IN_QUEUE, rank=0, queue_size=1, eta=115.93)
    assert dec.status_text(st) == "Waiting in the Hugging Face queue (position 1 of 1, about 116 s)"
    assert dec.status_text(FakeStatus("IN_QUEUE", rank=4)) == (
        "Waiting in the Hugging Face queue (position 5)"
    )
    assert dec.status_text(FakeStatus("IN_QUEUE")) == "Waiting in the Hugging Face queue"
    assert dec.status_text(FakeStatus("IN_QUEUE", rank=0, queue_size=2), "self_hosted") == (
        "Waiting in the GPU server's queue (position 1 of 2)"
    )
    assert dec.status_text(FakeStatus(Status.STARTING)) == dec.STATUS_SENDING
    assert dec.status_text(FakeStatus(Status.PROCESSING)) == dec.STATUS_PROCESSING
    assert dec.status_text(FakeStatus(Status.FINISHED)) is None  # not completion
    assert dec.status_text(FakeStatus(Status.LOG)) is None
    assert dec.status_text(object()) is None


# ------------------------------------------------------------- success path


@pytest.mark.asyncio
async def test_success_path(image):
    statuses = [
        FakeStatus(Status.STARTING),
        FakeStatus(Status.IN_QUEUE, rank=0, queue_size=1, eta=115.93),
        FakeStatus(Status.PROCESSING),
        FakeStatus(Status.PROCESSING),
        # Server FINISHED while the client is still busy: must keep waiting.
        FakeStatus(Status.FINISHED),
        FakeStatus(Status.FINISHED),
    ]
    job = FakeJob(statuses, done_after=len(statuses))
    d, job, factory, server = make(job)
    rec = Recorder()

    data = await d.decompose(image, rec)

    assert data == PSD
    assert rec.texts == [
        "Connecting to the layer-separation service",
        "Sending the image to the layer-separation service",
        "Waiting in the Hugging Face queue (position 1 of 1, about 116 s)",
        "Separating layers (this usually takes 1-3 minutes)",
        "Downloading the layered image",
    ]
    assert rec.thread_ids == {threading.get_ident()}  # delivered on the loop thread
    assert factory.calls == [("24yearsold/see-through-demo", TOKEN)]
    client = factory.client
    submitted = dict(client.submitted)
    img = submitted.pop("image")
    assert img["path"] == str(image) and img["meta"] == {"_type": "gradio.FileData"}
    assert submitted == {"resolution": 768, "seed": 42, "tblr_split": False,
                         "api_name": "/inference"}
    # Only the PSD is fetched, only after done(), from the Space, and without
    # credentials: Space outputs are public (SEC-2).
    assert [str(r.url) for r in server.requests] == [PSD_URL]
    assert server.done_when_fetched == [True]
    assert_no_token(server.requests[0])
    assert client.closed.is_set()
    assert not job.cancelled.is_set()
    assert d.describe() == {"provider": "hf_space", "target": "24yearsold/see-through-demo",
                            "resolution": 768, "seed": 42}


@pytest.mark.asyncio
async def test_url_on_another_origin_is_never_fetched(image):
    job = FakeJob(done_after=0, result=(file_data(url="https://elsewhere.example/x.psd"), []))
    d, _job, _factory, server = make(job)
    assert await d.decompose(image, lambda _t: None) == PSD
    assert [str(r.url) for r in server.requests] == [PSD_URL]


def assert_no_token(request: httpx.Request):
    assert "authorization" not in request.headers
    assert "x-hf-authorization" not in request.headers
    assert TOKEN not in str(request.url)


@pytest.mark.asyncio
async def test_download_sends_the_token_only_after_a_401(image):
    """Never a plain Authorization header (it reaches the Space's own code);
    X-HF-Authorization, as gradio_client sends it, and only on the retry."""
    job = FakeJob(done_after=0)
    server = Server(require_token=True)
    d, *_ = make(job, server=server)
    assert await d.decompose(image, lambda _t: None) == PSD
    first, second = server.requests
    assert_no_token(first)
    assert second.headers["x-hf-authorization"] == f"Bearer {TOKEN}"
    assert "authorization" not in second.headers
    assert str(second.url) == PSD_URL


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403])
async def test_download_refused_with_and_without_token_is_unavailable(image, status):
    server = Server(status=status)
    d, *_ = make(FakeJob(done_after=0), server=server)
    with pytest.raises(dec.DecomposeError) as info:
        await d.decompose(image, lambda _t: None)
    assert info.value.kind == "unavailable"
    assert info.value.detail == "PSD download refused (401/403)"
    assert ["x-hf-authorization" in r.headers for r in server.requests] == [False, True]


@pytest.mark.asyncio
async def test_download_without_a_token_is_tried_once(image):
    server = Server(status=401)
    d, *_ = make(FakeJob(done_after=0), server=server, token=None)
    with pytest.raises(dec.DecomposeError) as info:
        await d.decompose(image, lambda _t: None)
    assert info.value.kind == "unavailable"
    assert len(server.requests) == 1
    assert_no_token(server.requests[0])


class Router:
    """MockTransport handler with one response function per URL; records requests."""

    def __init__(self, routes):
        self.routes = routes
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.routes[str(request.url)](request)

    @property
    def transport(self):
        return httpx.MockTransport(self)


def needs_token(response):
    def route(request):
        if "x-hf-authorization" not in request.headers:
            return httpx.Response(401)
        return response(request)

    return route


def make_routed(router):
    d = dec.SeeThroughDecomposer(
        "24yearsold/see-through-demo", TOKEN, 768, timeout_s=30,
        client_factory=Factory(FakeClient(FakeJob(done_after=0))),
        http_transport=router.transport, poll_interval_s=0.01,
    )
    return d


@pytest.mark.asyncio
async def test_token_never_follows_a_redirect_to_another_origin(image):
    cdn = "https://cdn.example/seethrough_output.psd"
    router = Router({
        PSD_URL: needs_token(lambda _r: httpx.Response(302, headers={"location": cdn})),
        cdn: lambda _r: httpx.Response(200, content=PSD),
    })
    assert await make_routed(router).decompose(image, lambda _t: None) == PSD
    assert [str(r.url) for r in router.requests] == [PSD_URL, PSD_URL, cdn]
    assert "x-hf-authorization" in router.requests[1].headers
    assert_no_token(router.requests[2])


@pytest.mark.asyncio
async def test_token_follows_a_redirect_on_the_same_origin(image):
    moved = SPACE_BASE + "file=/tmp/gradio/moved/seethrough_output.psd"
    router = Router({
        PSD_URL: needs_token(lambda _r: httpx.Response(307, headers={"location": moved})),
        moved: needs_token(lambda _r: httpx.Response(200, content=PSD)),
    })
    assert await make_routed(router).decompose(image, lambda _t: None) == PSD
    assert [str(r.url) for r in router.requests] == [PSD_URL, PSD_URL, moved]
    assert router.requests[2].headers["x-hf-authorization"] == f"Bearer {TOKEN}"


@pytest.mark.asyncio
async def test_redirect_loop_is_unavailable(image):
    router = Router({PSD_URL: lambda _r: httpx.Response(302, headers={"location": PSD_URL})})
    with pytest.raises(dec.DecomposeError) as info:
        await make_routed(router).decompose(image, lambda _t: None)
    assert info.value.kind == "unavailable"
    assert "too many redirects" in info.value.detail
    assert len(router.requests) == dec._MAX_REDIRECTS + 1


@pytest.mark.asyncio
async def test_self_hosted_never_sends_a_token(image, monkeypatch):
    monkeypatch.setenv("HF_TOKEN", TOKEN)
    monkeypatch.setenv("SEETHROUGH_URL", "http://192.168.1.20:7860")
    job = FakeJob(done_after=0)
    client = FakeClient(job, src_prefixed="http://192.168.1.20:7860/gradio_api/")
    factory = Factory(client)
    server = Server()
    d = dec.make_decomposer("self_hosted", client_factory=factory,
                            http_transport=server.transport)
    d.poll_interval_s = 0.01
    assert await d.decompose(image, lambda _t: None) == PSD
    assert factory.calls == [("http://192.168.1.20:7860", None)]
    assert_no_token(server.requests[0])
    assert client.submitted["resolution"] == 1280


@pytest.mark.asyncio
async def test_self_hosted_never_sends_a_token_even_after_a_401(image, monkeypatch):
    monkeypatch.setenv("HF_TOKEN", TOKEN)
    monkeypatch.setenv("SEETHROUGH_URL", "http://192.168.1.20:7860")
    client = FakeClient(FakeJob(done_after=0), src_prefixed="http://192.168.1.20:7860/gradio_api/")
    server = Server(status=401)
    d = dec.make_decomposer("self_hosted", client_factory=Factory(client),
                            http_transport=server.transport)
    d.poll_interval_s = 0.01
    with pytest.raises(dec.DecomposeError):
        await d.decompose(image, lambda _t: None)
    assert len(server.requests) == 1
    assert_no_token(server.requests[0])


# -------------------------------------------------------------- bad output


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [b"<html>Error</html>" + b" " * 40, b"8BPS\x00\x02" + b"\x00" * 40, b""],
    ids=["html", "psb-version-2", "empty"],
)
async def test_bad_output_not_a_psd(image, body):
    d, *_ = make(FakeJob(done_after=0), server=Server(body=body))
    with pytest.raises(dec.DecomposeError) as info:
        await d.decompose(image, lambda _t: None)
    assert info.value.kind == "bad_output"
    assert info.value.message == dec.MESSAGES["bad_output"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "result",
    [None, (), [], ("C:/somewhere/local.psd",), ({"orig_name": "x.psd"},), (42, [])],
    ids=["none", "empty-tuple", "empty-list", "str-path", "no-url-or-path", "int"],
)
async def test_bad_output_missing_result(image, result):
    d, _job, _f, server = make(FakeJob(done_after=0, result=result))
    with pytest.raises(dec.DecomposeError) as info:
        await d.decompose(image, lambda _t: None)
    assert info.value.kind == "bad_output"
    assert server.requests == []


@pytest.mark.asyncio
async def test_bad_output_too_big_declared_by_gradio(image, monkeypatch):
    monkeypatch.setattr(dec, "MAX_PSD_BYTES", 100)
    d, _job, _f, server = make(FakeJob(done_after=0, result=(file_data(size=101), [])))
    with pytest.raises(dec.DecomposeError) as info:
        await d.decompose(image, lambda _t: None)
    assert info.value.kind == "bad_output"
    assert server.requests == []  # refused before downloading


@pytest.mark.asyncio
async def test_bad_output_too_big_content_length(image, monkeypatch):
    monkeypatch.setattr(dec, "MAX_PSD_BYTES", 100)
    d, *_ = make(FakeJob(done_after=0, result=(file_data(size=None), [])))
    with pytest.raises(dec.DecomposeError) as info:
        await d.decompose(image, lambda _t: None)
    assert info.value.kind == "bad_output"


@pytest.mark.asyncio
async def test_bad_output_too_big_while_streaming(image, monkeypatch):
    monkeypatch.setattr(dec, "MAX_PSD_BYTES", 1000)
    chunks_sent = []

    def handler(request):
        def body():
            for _ in range(100):  # 6.4 MB if read to the end
                chunks_sent.append(1)
                yield b"8BPS\x00\x01" + b"\x00" * 65530

        return httpx.Response(200, content=body())  # chunked, no Content-Length

    job = FakeJob(done_after=0, result=(file_data(size=None), []))
    d = dec.SeeThroughDecomposer(
        "space/x", TOKEN, 768, client_factory=Factory(FakeClient(job)),
        http_transport=httpx.MockTransport(handler), poll_interval_s=0.01,
    )
    with pytest.raises(dec.DecomposeError) as info:
        await d.decompose(image, lambda _t: None)
    assert info.value.kind == "bad_output"
    assert len(chunks_sent) < 100


@pytest.mark.asyncio
async def test_download_http_error_is_unavailable(image):
    d, *_ = make(FakeJob(done_after=0), server=Server(status=500))
    with pytest.raises(dec.DecomposeError) as info:
        await d.decompose(image, lambda _t: None)
    assert info.value.kind == "unavailable"


# ---------------------------------------------------------- error mapping


PLAN_QUOTA_MESSAGE = (
    "Hugging Face's free GPU quota for today is used up. Try again tomorrow, "
    "add a Hugging Face PRO token, or use your own GPU server."
)

# REAL: the refusal Hugging Face sent on 2026-12-11 (final verifier's
# scripts/record_b3_run.py run with an HF_TOKEN set; the `detail` in
# tests/fixtures/seethrough/b3_run.json). gradio_client raised an AppError
# with this message and title.
REAL_QUOTA_MESSAGE = (
    "You have exceeded your free ZeroGPU quota (180s requested vs. 172s left). "
    "Try again in 20:44:49. Subscribe to Hugging Face PRO to get 40 min of ZeroGPU "
    "quota a day - https://huggingface.co/subscribe/pro?from=ZeroGPU"
)
REAL_QUOTA_TITLE = "ZeroGPU quota exceeded"
# The refusal arrived at 17:33:02Z on 2026-12-10, which was 01:33:02 on
# 2026-12-11 on the recording machine's clock (UTC+8). 20:44:49 later is
# 22:17:51, shown rounded up to the minute.
REFUSAL_LOCAL = datetime(2026, 12, 11, 1, 33, 2)
REAL_QUOTA_DETAIL = (
    "AppError: You have exceeded your free ZeroGPU quota (180s requested vs. 172s left). "
    "Try again in 20:44:49. Subscribe to Hugging Face PRO to get 40 min of ZeroGPU quota "
    "a day - https://huggingface.co/subscribe/pro?from=ZeroGPU | ZeroGPU quota exceeded"
)


@pytest.fixture
def refusal_clock(monkeypatch):
    """The decomposer's local clock stopped at the recorded refusal."""
    monkeypatch.setattr(dec, "_local_now", lambda: REFUSAL_LOCAL)
    return REFUSAL_LOCAL


@pytest.mark.asyncio
async def test_real_recorded_quota_error(image, refusal_clock):
    d, *_ = make(FakeJob(done_after=0, exc=AppError(REAL_QUOTA_MESSAGE, title=REAL_QUOTA_TITLE)))
    with pytest.raises(dec.DecomposeError) as info:
        await d.decompose(image, lambda _t: None)
    assert info.value.kind == "quota"
    assert info.value.detail == REAL_QUOTA_DETAIL  # the same text as recorded
    # The relative "20:44:49" is stored as a clock time, so the saved message
    # stays right however late it is read.
    assert info.value.message == (
        PLAN_QUOTA_MESSAGE
        + " Hugging Face says you can try again after 22:18 on 11 Dec 2026 (local time)."
    )
    # The pattern for the recorded wording matches it on its own.
    assert dec._QUOTA_RE[0].search(REAL_QUOTA_DETAIL)


# SYNTHETIC messages: other wordings of the `spaces` package and Hugging Face,
# not observed for this Space (the patterns for them remain unverified).
SYNTHETIC_QUOTA_ERRORS = [
    (AppError("You have exceeded your free GPU quota (120s requested vs. 31s left). "
              "Try again in 21:12:05"),
     PLAN_QUOTA_MESSAGE
     + " Hugging Face says you can try again after 22:46 on 11 Dec 2026 (local time)."),
    (AppError("You have exceeded your GPU quota (60s requested vs. 12s left)."),
     PLAN_QUOTA_MESSAGE),
    (AppError("Something went wrong", title="ZeroGPU quota exceeded"), PLAN_QUOTA_MESSAGE),
    (AppError("Unlogged user is runnning out of daily ZeroGPU quotas. Signup for free"),
     PLAN_QUOTA_MESSAGE),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("exc", "message"), SYNTHETIC_QUOTA_ERRORS)
async def test_quota_mapping(image, exc, message, refusal_clock):
    d, *_ = make(FakeJob(done_after=0, exc=exc))
    with pytest.raises(dec.DecomposeError) as info:
        await d.decompose(image, lambda _t: None)
    assert info.value.kind == "quota"
    assert info.value.message == message
    assert info.value.message.startswith(dec.MESSAGES["quota"])


def test_quota_message_retry_time(refusal_clock):
    def retry(at):
        return f"{PLAN_QUOTA_MESSAGE} Hugging Face says you can try again after {at} (local time)."

    ten = datetime(2026, 12, 11, 10, 0, 0)
    assert dec.quota_message("") == PLAN_QUOTA_MESSAGE
    assert dec.quota_message("ZeroGPU quota exceeded") == PLAN_QUOTA_MESSAGE
    assert dec.quota_message("Try again in 5 minutes") == PLAN_QUOTA_MESSAGE
    # Rounded up to the next minute, never early; an exact minute is kept.
    assert dec.quota_message("try again in 0:05:12.", now=ten) == retry("10:06 on 11 Dec 2026")
    assert dec.quota_message("Try again in 1:00:00", now=ten) == retry("11:00 on 11 Dec 2026")
    # Across midnight and the year end.
    assert dec.quota_message(
        "Try again in 0:10:00", now=datetime(2026, 12, 31, 23, 50, 30)
    ) == retry("00:01 on 1 Jan 2027")
    # Without ``now``, the module's local clock (here the recorded refusal).
    assert dec.quota_message("Try again in 20:44:49") == retry("22:18 on 11 Dec 2026")


def test_error_mapping_table():
    def kind(exc):
        return dec.classify_error(exc).kind

    assert kind(AppError("GPU task aborted")) == "timeout"
    assert kind(AppError("No GPU was available after 60s. Retry later")) == "unavailable"
    assert kind(AppError("ZeroGPU worker error")) == "unavailable"
    assert kind(AppError("CUDA out of memory")) == "unavailable"
    assert dec.classify_error(AppError("CUDA out of memory")).message == dec.APP_ERROR_MESSAGE
    assert kind(httpx.ConnectError("connection refused")) == "unavailable"
    assert kind(ValueError("Could not find Space: x/y")) == "unavailable"
    assert kind(OSError("network down")) == "unavailable"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exc",
    [httpx.ConnectError("connection refused"), httpx.ReadTimeout("slow"),
     ValueError("The current space is in the invalid state: RUNTIME_ERROR"),
     ConnectionResetError("reset")],
)
async def test_unavailable_when_connect_fails(image, exc):
    d, *_ = make(factory=Factory(exc=exc))
    with pytest.raises(dec.DecomposeError) as info:
        await d.decompose(image, lambda _t: None)
    assert info.value.kind == "unavailable"
    assert info.value.message == "The layer-separation service could not be reached."


@pytest.mark.asyncio
async def test_rejected_token_is_config_and_redacted(image):
    class Unauthorized(Exception):
        def __init__(self):
            super().__init__(f"401 Client Error: Invalid credentials for {TOKEN}")
            self.response = type("R", (), {"status_code": 401})()

    d, *_ = make(factory=Factory(exc=Unauthorized()))
    with pytest.raises(dec.DecomposeError) as info:
        await d.decompose(image, lambda _t: None)
    assert info.value.kind == "config"
    assert TOKEN not in (info.value.detail or "")
    assert TOKEN not in repr(d) and TOKEN not in str(d.describe())


@pytest.mark.asyncio
async def test_missing_image_is_config(tmp_path):
    d, *_ = make()
    with pytest.raises(dec.DecomposeError) as info:
        await d.decompose(tmp_path / "missing.jpg", lambda _t: None)
    assert info.value.kind == "config"


@pytest.mark.asyncio
async def test_on_status_exceptions_are_ignored(image):
    def broken(_text):
        raise RuntimeError("callback bug")

    d, *_ = make(FakeJob(done_after=2))
    assert await d.decompose(image, broken) == PSD


# ------------------------------------------------------ timeout and cancel


@pytest.mark.asyncio
async def test_timeout_cancels_the_job(image):
    job = FakeJob([FakeStatus(Status.PROCESSING)], done_after=None)  # never finishes
    d, job, factory, server = make(job, timeout_s=0.3)
    rec = Recorder()
    started = time.monotonic()
    with pytest.raises(dec.DecomposeError) as info:
        await d.decompose(image, rec)
    assert time.monotonic() - started < 5
    assert info.value.kind == "timeout"
    assert info.value.message == "Layer separation took too long and was stopped."
    assert job.cancelled.is_set()
    # The worker posts the timeout and then exits; decompose() can return
    # before the thread has finished, so give it a moment (it must not hang).
    for thread in job.threads:
        thread.join(2)
    assert job.threads and not any(t.is_alive() for t in job.threads)
    assert factory.client.closed.is_set()
    assert server.requests == []


@pytest.mark.asyncio
async def test_timeout_while_connecting(image):
    release = threading.Event()
    job = FakeJob(done_after=0)
    factory = Factory(FakeClient(job), block=release)
    d, *_ = make(job, factory=factory, timeout_s=0.3)
    started = time.monotonic()
    with pytest.raises(dec.DecomposeError) as info:
        await d.decompose(image, lambda _t: None)
    assert info.value.kind == "timeout"
    assert time.monotonic() - started < 5
    # When the slow connect finally returns, the abandoned client is closed
    # and nothing is submitted.
    release.set()
    for _ in range(200):
        if factory.client.closed.is_set():
            break
        await asyncio.sleep(0.01)
    assert factory.client.closed.is_set()
    assert factory.client.submitted is None


@pytest.mark.asyncio
async def test_cancellation_cancels_the_remote_job(image):
    job = FakeJob([FakeStatus(Status.IN_QUEUE, rank=2, queue_size=3, eta=50)], done_after=None)
    d, job, factory, server = make(job, timeout_s=60)
    rec = Recorder()
    task = asyncio.create_task(d.decompose(image, rec))
    for _ in range(500):
        if any("queue" in t for t in rec.texts):
            break
        await asyncio.sleep(0.01)
    assert "Waiting in the Hugging Face queue (position 3 of 3, about 50 s)" in rec.texts

    task.cancel()
    started = time.monotonic()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert time.monotonic() - started < 5
    assert job.cancelled.is_set()
    assert job.threads and not any(t.is_alive() for t in job.threads)
    assert factory.client.closed.is_set()
    assert server.requests == []
    seen = len(rec.texts)
    await asyncio.sleep(0.1)
    assert len(rec.texts) == seen  # no status after decompose() ended


@pytest.mark.asyncio
async def test_cancellation_while_connecting(image):
    release = threading.Event()
    job = FakeJob(done_after=0)
    factory = Factory(FakeClient(job), block=release)
    d, *_ = make(job, factory=factory)
    task = asyncio.create_task(d.decompose(image, lambda _t: None))
    for _ in range(200):
        if factory.calls:
            break
        await asyncio.sleep(0.01)
    task.cancel()
    started = time.monotonic()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert time.monotonic() - started < 5
    release.set()
    for _ in range(200):
        if factory.client.closed.is_set():
            break
        await asyncio.sleep(0.01)
    assert factory.client.submitted is None
    assert factory.client.closed.is_set()


# ---------------------------------------------------------------- providers


def test_providers_status(monkeypatch):
    assert dec.providers_status() == {
        "hf_space": {"configured": True, "authenticated": False},
        "self_hosted": {"configured": False},
    }
    monkeypatch.setenv("HF_TOKEN", TOKEN)
    monkeypatch.setenv("SEETHROUGH_URL", "http://192.168.1.20:7860")
    status = dec.providers_status()
    assert status == {
        "hf_space": {"configured": True, "authenticated": True},
        "self_hosted": {"configured": True},
    }
    assert TOKEN not in str(status)


def test_make_decomposer_defaults():
    d = dec.make_decomposer("hf_space")
    assert (d.src, d.resolution, d.seed, d.timeout_s) == (
        "24yearsold/see-through-demo", 768, 42, 900)
    assert d.authenticated is False
    with pytest.raises(dec.DecomposeError) as info:
        dec.make_decomposer("self_hosted")
    assert info.value.kind == "config"
    with pytest.raises(dec.DecomposeError) as info:
        dec.make_decomposer("local_gpu")
    assert info.value.kind == "config"


def test_make_decomposer_from_env(monkeypatch):
    monkeypatch.setenv("HF_TOKEN", f"  {TOKEN}  ")
    monkeypatch.setenv("SEETHROUGH_SPACE", "someone/other-space")
    monkeypatch.setenv("SEETHROUGH_RESOLUTION_HF", "1024")
    monkeypatch.setenv("SEETHROUGH_TIMEOUT_S", "120")
    monkeypatch.setenv("SEETHROUGH_URL", "http://user:secret@192.168.1.20:7860")
    monkeypatch.setenv("SEETHROUGH_RESOLUTION_SELF", "1152")
    hf = dec.make_decomposer("hf_space")
    assert (hf.src, hf.resolution, hf.timeout_s, hf.authenticated) == (
        "someone/other-space", 1024, 120, True)
    selfh = dec.make_decomposer("self_hosted")
    assert selfh.authenticated is False
    assert selfh.resolution == 1152
    assert selfh.describe()["target"] == "http://192.168.1.20:7860"  # no credentials
    assert "secret" not in repr(selfh)


@pytest.mark.parametrize(
    ("name", "value"),
    [("SEETHROUGH_RESOLUTION_HF", "big"), ("SEETHROUGH_RESOLUTION_HF", "99999"),
     ("SEETHROUGH_TIMEOUT_S", "0"), ("SEETHROUGH_TIMEOUT_S", "1.5")],
)
def test_make_decomposer_bad_numbers(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(dec.DecomposeError) as info:
        dec.make_decomposer("hf_space")
    assert info.value.kind == "config"


@pytest.mark.parametrize("url", ["ftp://host/x", "192.168.1.20:7860", "http://"])
def test_make_decomposer_bad_url(monkeypatch, url):
    monkeypatch.setenv("SEETHROUGH_URL", url)
    with pytest.raises(dec.DecomposeError) as info:
        dec.make_decomposer("self_hosted")
    assert info.value.kind == "config"


def test_default_client_factory_arguments(monkeypatch):
    import gradio_client

    seen = {}

    class CapturingClient:
        def __init__(self, src, **kwargs):
            seen["src"] = src
            seen.update(kwargs)

    monkeypatch.setattr(gradio_client, "Client", CapturingClient)
    monkeypatch.setenv("GRADIO_ANALYTICS_ENABLED", "False")  # restored afterwards
    dec._default_client_factory("http://192.168.1.20:7860", None)
    assert seen["token"] is False  # no implicit HF token for a self-hosted server
    assert seen["download_files"] is False  # skip the 24 gallery downloads
    dec._default_client_factory("24yearsold/see-through-demo", TOKEN)
    assert seen["token"] == TOKEN
