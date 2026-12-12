"""See-Through layer decomposition through its Gradio API (Path B, B3).

``SeeThroughDecomposer.decompose()`` sends one character image to a
See-Through Gradio app (the Hugging Face Space ``24yearsold/see-through-demo``
or a self-hosted copy of it), waits for the layered PSD and returns its bytes.

Recorded facts this code relies on (B0, gradio_client 2.7.2):

* Endpoint ``/inference(image: filepath, resolution: float, seed: float,
  tblr_split: bool) -> (download_layered_psd: filepath, separated_layers:
  gallery of 24 images)``.
* ``Client(src, token=...)``; ``client.submit(..., api_name="/inference")``
  returns a Job with ``status()``, ``done()``, ``result(timeout=)`` and
  ``cancel()``.
* Status codes seen: STARTING, IN_QUEUE {rank (0-based), queue_size, eta in
  seconds}, PROCESSING, FINISHED. **FINISHED is not completion**: the job is
  complete only when ``job.done()`` is true. IN_QUEUE can come and go between
  two polls.
* B0's recorded raw output message (``tests/fixtures/seethrough/s4_run.json``)
  shows ``data[0]`` as a FileData dict (``path``, ``url``, ``size``,
  ``orig_name``, ...). B0 itself ran with the default ``download_files``, so
  it saw a downloaded local path. That ``Client(download_files=False)``
  returns the dict unchanged is derived from the gradio_client 2.7.2 source
  (``process_predictions`` downloads only when ``download_files`` is set);
  it has not yet been observed in a live run of this module (plan B3 "Done
  when", outstanding). The 24 gallery images (about 30 s) are therefore never
  downloaded. Only the PSD (``result[0]``) is fetched, by this module, with
  the 128 MB cap enforced while streaming: first without credentials, and
  only after a 401/403 with the HF token as ``X-HF-Authorization`` (never as
  a plain ``Authorization`` header, which would reach the Space's own code).

Threading and the ``on_status`` contract
----------------------------------------
gradio_client is blocking, so each ``decompose()`` call runs its own daemon
worker thread. The worker polls the job about once a second and checks a
``threading.Event``; cancelling the awaiting task (or the overall timeout)
sets that event, the worker calls ``job.cancel()`` (which removes a queued job
from the remote queue) and exits, and ``decompose()`` waits up to
``CANCEL_GRACE_S`` for it before re-raising.

``on_status(text)`` receives short English, user-facing progress texts. It is
always called **on the event loop thread** (delivered with
``loop.call_soon_threadsafe``), only when the text changes, and never after
``decompose()`` has returned or raised. It must be quick and must not block;
exceptions it raises are logged and ignored.

Errors
------
Every failure is a ``DecomposeError(kind, message)`` with ``kind`` one of
``quota``, ``timeout``, ``unavailable``, ``bad_output``, ``config``.
``message`` is safe to show to the user; ``detail`` holds the technical cause
for logs (with the token redacted). Asyncio cancellation is re-raised as
``asyncio.CancelledError``.

Configuration (read from ``os.environ`` at call time, after ``load_dotenv``):
``HF_TOKEN``, ``SEETHROUGH_SPACE``, ``SEETHROUGH_URL``,
``SEETHROUGH_RESOLUTION_HF``, ``SEETHROUGH_RESOLUTION_SELF``,
``SEETHROUGH_TIMEOUT_S``. The token is never logged.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import os
import re
import threading
import time
import urllib.parse
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from app.character_store import MAX_PSD_BYTES, psd_header_ok

logger = logging.getLogger(__name__)

PROVIDERS = ("hf_space", "self_hosted")
DEFAULT_SPACE = "24yearsold/see-through-demo"
DEFAULT_RESOLUTION_HF = 768
DEFAULT_RESOLUTION_SELF = 1280
DEFAULT_TIMEOUT_S = 900
DEFAULT_SEED = 42
API_NAME = "/inference"

POLL_INTERVAL_S = 1.0
CANCEL_GRACE_S = 5.0  # how long decompose() waits for the worker after a cancel
BACKSTOP_GRACE_S = 30.0  # asyncio-side deadline = timeout_s + this
_DOWNLOAD_CHUNK = 1 << 16
_MAX_READ_TIMEOUT_S = 60.0
_MAX_REDIRECTS = 5  # for the PSD download

# User-facing messages, by error kind (plan B3).
MESSAGES = {
    "quota": (
        "Hugging Face's free GPU quota for today is used up. Try again tomorrow, "
        "add a Hugging Face PRO token, or use your own GPU server."
    ),
    "unavailable": "The layer-separation service could not be reached.",
    "timeout": "Layer separation took too long and was stopped.",
    "bad_output": (
        "The layer-separation service returned something that is not a layered image."
    ),
    "config": "The layer-separation service is not set up correctly.",
}
APP_ERROR_MESSAGE = "The layer-separation service failed while processing the image."
BAD_TOKEN_MESSAGE = (
    "Hugging Face did not accept the HF_TOKEN in .env. Check the token, "
    "or remove it to run without one."
)

# Progress texts passed to on_status.
STATUS_CONNECTING = "Connecting to the layer-separation service"
STATUS_SENDING = "Sending the image to the layer-separation service"
STATUS_PROCESSING = "Separating layers (this usually takes 1-3 minutes)"
STATUS_DOWNLOADING = "Downloading the layered image"
_QUEUE_LABELS = {
    "hf_space": "Waiting in the Hugging Face queue",
    "self_hosted": "Waiting in the GPU server's queue",
}

# ZeroGPU quota wording, matched case-insensitively against the error message
# and title. The first pattern is the real wording, RECORDED on 2026-12-11
# (tests/fixtures/seethrough/b3_run.json, with an HF_TOKEN set):
#   AppError: You have exceeded your free ZeroGPU quota (180s requested vs.
#   172s left). Try again in 20:44:49. Subscribe to Hugging Face PRO to get
#   40 min of ZeroGPU quota a day - https://huggingface.co/subscribe/pro?from=ZeroGPU
#   | ZeroGPU quota exceeded
# The others remain UNVERIFIED: phrasings the `spaces` package and Hugging Face
# are known to use (anonymous and PRO wording included), kept as a safety net.
QUOTA_ERROR_PATTERNS = [
    r"exceeded your (?:free )?zerogpu quota",
    r"exceeded your (?:free )?gpu quota",
    r"gpu quota",
    r"zerogpu quota",
    r"quota exceeded",
    r"run+ing out of daily zerogpu",
    r"try again in \d",
    r"\bzerogpu\b",
]
# Checked before the quota list: ZeroGPU wording that is NOT about the quota.
# Also unverified. "GPU task aborted" is the Space's own GPU time cap.
GPU_TIMEOUT_PATTERNS = [r"gpu task aborted"]
GPU_UNAVAILABLE_PATTERNS = [r"no gpu was available", r"zerogpu worker error"]

_QUOTA_RE = [re.compile(p, re.IGNORECASE) for p in QUOTA_ERROR_PATTERNS]
_GPU_TIMEOUT_RE = [re.compile(p, re.IGNORECASE) for p in GPU_TIMEOUT_PATTERNS]
_GPU_UNAVAILABLE_RE = [re.compile(p, re.IGNORECASE) for p in GPU_UNAVAILABLE_PATTERNS]
# Hugging Face's retry time in the quota text ("Try again in 20:44:49"), a
# duration counted from the refusal (hours:minutes:seconds).
_RETRY_IN_RE = re.compile(r"try again in (\d{1,3}):(\d{2}):(\d{2})\b", re.IGNORECASE)
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
           "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _local_now() -> datetime:
    """This computer's local time (patched in tests)."""
    return datetime.now()


def quota_message(text: str, now: datetime | None = None) -> str:
    """The user-facing quota message: the plan's sentence, then Hugging
    Face's retry time when the error text gives one.

    Hugging Face gives a duration counted from the refusal. The message is
    saved on the character record and shown unchanged later, with no failure
    time next to it, so the duration is turned into a local clock time here
    (``now``, default ``_local_now()``, plus the duration, rounded up to the
    minute so it is never early). The quota window is rolling, not daily, so
    this time is more precise than "tomorrow"."""
    match = _RETRY_IN_RE.search(text or "")
    if not match:
        return MESSAGES["quota"]
    hours, minutes, seconds = (int(part) for part in match.groups())
    when = (now or _local_now()) + timedelta(hours=hours, minutes=minutes, seconds=seconds)
    if when.second or when.microsecond:
        when = when.replace(second=0, microsecond=0) + timedelta(minutes=1)
    return (
        f"{MESSAGES['quota']} Hugging Face says you can try again after "
        f"{when:%H:%M} on {when.day} {_MONTHS[when.month - 1]} {when.year} (local time)."
    )


class DecomposeError(Exception):
    """A failed decomposition. ``message`` is user-facing English."""

    def __init__(self, kind: str, message: str, detail: str | None = None):
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.detail = detail

    def __repr__(self) -> str:
        return f"DecomposeError({self.kind!r}, {self.message!r})"


class _Stopped(Exception):
    """Internal: the worker was asked to stop (task cancelled)."""


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------


def _code_name(code: object) -> str:
    value = getattr(code, "value", code)
    return str(value or "").upper()


def status_text(update: object, provider: str = "hf_space") -> str | None:
    """The on_status text for one gradio StatusUpdate, or None to keep the last."""
    code = _code_name(getattr(update, "code", None))
    if code in ("STARTING", "JOINING_QUEUE", "SENDING_DATA"):
        return STATUS_SENDING
    if code == "IN_QUEUE":
        label = _QUEUE_LABELS.get(provider, _QUEUE_LABELS["self_hosted"])
        rank = getattr(update, "rank", None)
        if not isinstance(rank, int) or isinstance(rank, bool) or rank < 0:
            return label
        parts = [f"position {rank + 1}"]
        size = getattr(update, "queue_size", None)
        if isinstance(size, int) and not isinstance(size, bool) and size > rank:
            parts[0] += f" of {size}"
        eta = getattr(update, "eta", None)
        if isinstance(eta, (int, float)) and not isinstance(eta, bool) and eta > 0:
            parts.append(f"about {max(1, round(eta))} s")
        return f"{label} ({', '.join(parts)})"
    if code in ("PROCESSING", "PROGRESS", "ITERATING"):
        return STATUS_PROCESSING
    return None


def _error_text(exc: BaseException) -> str:
    pieces = [str(exc)]
    for attr in ("title", "message"):
        value = getattr(exc, attr, None)
        if isinstance(value, str) and value not in pieces:
            pieces.append(value)
    return " | ".join(p for p in pieces if p)


def _http_status(exc: BaseException) -> int | None:
    response = getattr(exc, "response", None)
    code = getattr(response, "status_code", None)
    return code if isinstance(code, int) else None


def _origin(url: str) -> tuple[str, str, int] | None:
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    scheme = (parts.scheme or "").lower()
    if scheme not in ("http", "https") or not parts.hostname:
        return None
    return scheme, parts.hostname.lower(), port or (443 if scheme == "https" else 80)


def _strip_userinfo(url: str) -> str:
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return url
    if "@" not in parts.netloc:
        return url
    return urllib.parse.urlunsplit(parts._replace(netloc=parts.netloc.rsplit("@", 1)[1]))


def _default_client_factory(src: str, token: str | None) -> Any:
    """Build a real gradio_client.Client (blocking: it fetches the app config)."""
    # gradio_client 2.7.2 computes `analytics_enabled or env == "True"`, so
    # passing False alone does not turn telemetry off (it would send the src
    # URL, which for self_hosted is a private address). Respect an explicit
    # user setting.
    os.environ.setdefault("GRADIO_ANALYTICS_ENABLED", "False")
    from gradio_client import Client

    # token=False stops huggingface_hub from falling back to a locally saved
    # token or the HF_TOKEN env var (that would send the HF token to a
    # self-hosted server).
    return Client(
        src,
        token=token if token else False,
        download_files=False,
        verbose=False,
        analytics_enabled=False,
    )


def _handle_file(path: Path) -> Any:
    from gradio_client import handle_file

    return handle_file(str(path))


# --------------------------------------------------------------------------
# The decomposer
# --------------------------------------------------------------------------


class SeeThroughDecomposer:
    """One See-Through target (an HF Space ID or a Gradio base URL).

    ``client_factory(src, token)`` and ``http_transport`` (an httpx transport
    used for the PSD download) exist for tests; production uses the defaults.
    """

    def __init__(
        self,
        src: str,
        token: str | None,
        resolution: int,
        seed: int = DEFAULT_SEED,
        timeout_s: int = DEFAULT_TIMEOUT_S,
        *,
        provider: str = "hf_space",
        client_factory: Callable[[str, str | None], Any] | None = None,
        http_transport: httpx.BaseTransport | None = None,
        poll_interval_s: float = POLL_INTERVAL_S,
    ):
        self.src = src
        self._token = token or None
        self.resolution = int(resolution)
        self.seed = int(seed)
        self.timeout_s = float(timeout_s)
        self.provider = provider
        self._client_factory = client_factory or _default_client_factory
        self._http_transport = http_transport
        self.poll_interval_s = float(poll_interval_s)

    def __repr__(self) -> str:  # never shows the token
        return (
            f"SeeThroughDecomposer(provider={self.provider!r}, "
            f"target={self.target!r}, resolution={self.resolution})"
        )

    @property
    def authenticated(self) -> bool:
        return self._token is not None

    @property
    def target(self) -> str:
        """The Space ID or URL, without any user:password part."""
        return _strip_userinfo(self.src)

    def describe(self) -> dict:
        """The ``decomposer`` block for character.json (without duration_s)."""
        return {
            "provider": self.provider,
            "target": self.target,
            "resolution": self.resolution,
            "seed": self.seed,
        }

    # ---------------------------------------------------------------- async

    async def decompose(self, image_path: Path, on_status: Callable[[str], None]) -> bytes:
        """Decompose ``image_path`` and return the PSD bytes (``8BPS`` v1).

        Raises DecomposeError, or asyncio.CancelledError if the awaiting task
        is cancelled (the remote job is cancelled first). See the module
        docstring for the on_status contract.
        """
        image_path = Path(image_path)
        if not image_path.is_file():
            raise DecomposeError("config", "The character's source image is missing.")

        loop = asyncio.get_running_loop()
        stop = threading.Event()
        result: asyncio.Future[bytes] = loop.create_future()
        delivering = {"open": True}
        last_text: list[str | None] = [None]

        def deliver(text: str) -> None:  # event loop thread
            if not delivering["open"]:
                return
            try:
                on_status(text)
            except Exception:
                logger.exception("on_status callback failed")

        def post(fn: Callable[..., None], *args: Any) -> None:  # any thread
            try:
                loop.call_soon_threadsafe(fn, *args)
            except RuntimeError:
                pass  # the loop is closed; nobody is listening any more

        def report(text: str | None) -> None:  # worker thread
            if text is None or stop.is_set() or text == last_text[0]:
                return
            last_text[0] = text
            post(deliver, text)

        def settle(data: bytes | None, exc: BaseException | None) -> None:  # loop
            if result.done():
                return
            if exc is not None:
                result.set_exception(exc)
            else:
                result.set_result(data)  # type: ignore[arg-type]

        def worker() -> None:
            try:
                data = self._run_blocking(image_path, report, stop)
            except (DecomposeError, _Stopped) as exc:
                post(settle, None, exc)
            except BaseException as exc:  # a bug; still report it cleanly
                logger.exception("Unexpected error in the See-Through worker")
                post(settle, None, DecomposeError(
                    "unavailable", MESSAGES["unavailable"],
                    self._redact(f"{type(exc).__name__}: {exc}"),
                ))
            else:
                post(settle, data, None)

        thread = threading.Thread(target=worker, name="seethrough-decompose", daemon=True)
        thread.start()
        try:
            return await asyncio.wait_for(
                asyncio.shield(result), timeout=self.timeout_s + BACKSTOP_GRACE_S
            )
        except TimeoutError:
            # Backstop only: the worker enforces timeout_s itself and normally
            # raises DecomposeError("timeout") before this fires.
            stop.set()
            await _wait_thread(thread, CANCEL_GRACE_S)
            raise DecomposeError(
                "timeout", MESSAGES["timeout"], "worker did not finish in time"
            ) from None
        except asyncio.CancelledError:
            stop.set()
            await _wait_thread(thread, CANCEL_GRACE_S)
            raise
        finally:
            delivering["open"] = False
            stop.set()
            # After a cancel or the backstop, the worker may still settle the
            # future; mark that outcome as retrieved so asyncio does not log it.
            result.add_done_callback(_consume)

    # --------------------------------------------------------------- worker

    def _run_blocking(
        self,
        image_path: Path,
        report: Callable[[str | None], None],
        stop: threading.Event,
    ) -> bytes:
        deadline = time.monotonic() + self.timeout_s
        report(STATUS_CONNECTING)
        client = self._connect(stop, deadline)
        try:
            self._check(stop, deadline)
            try:
                job = client.submit(
                    image=_handle_file(image_path),
                    resolution=self.resolution,
                    seed=self.seed,
                    tblr_split=False,
                    api_name=API_NAME,
                )
            except Exception as exc:
                raise self._classify(exc) from exc
            outputs = self._wait_for_job(job, report, stop, deadline)
            report(STATUS_DOWNLOADING)
            return self._fetch_psd(client, outputs, stop, deadline)
        finally:
            _close_client(client)

    def _check(self, stop: threading.Event, deadline: float) -> None:
        if stop.is_set():
            raise _Stopped()
        if time.monotonic() >= deadline:
            raise DecomposeError("timeout", MESSAGES["timeout"], "deadline reached")

    def _connect(self, stop: threading.Event, deadline: float) -> Any:
        """Build the client in a helper thread so a stop or deadline is prompt.

        Building a client fetches the Space's state and config, and blocks for
        as long as the Space is building; that cannot be interrupted, so the
        helper thread is abandoned (and closes its client) if we stop first.
        """
        box: dict[str, Any] = {}
        guard = threading.Lock()
        abandoned = threading.Event()

        def target() -> None:
            try:
                client = self._client_factory(self.src, self._token)
            except Exception as exc:  # noqa: BLE001 - handed back to the worker below
                with guard:
                    box["error"] = exc
                return
            with guard:
                if abandoned.is_set():
                    _close_client(client)
                else:
                    box["client"] = client

        helper = threading.Thread(target=target, name="seethrough-connect", daemon=True)
        helper.start()
        try:
            while helper.is_alive():
                self._check(stop, deadline)
                helper.join(timeout=0.1)
        except BaseException:
            with guard:
                abandoned.set()
                if "client" in box:
                    _close_client(box.pop("client"))
            raise
        if "error" in box:
            exc = box["error"]
            raise self._classify(exc, connecting=True) from exc
        if "client" not in box:
            raise DecomposeError("unavailable", MESSAGES["unavailable"], "no client was built")
        return box["client"]

    def _wait_for_job(
        self,
        job: Any,
        report: Callable[[str | None], None],
        stop: threading.Event,
        deadline: float,
    ) -> Any:
        try:
            while not job.done():
                self._check(stop, deadline)
                try:
                    report(status_text(job.status(), self.provider))
                except Exception:  # a status glitch must not end the run
                    logger.debug("job.status() failed", exc_info=True)
                stop.wait(self.poll_interval_s)
        except BaseException:
            _cancel_job(job)
            raise
        try:
            return job.result(timeout=0)
        except concurrent.futures.CancelledError as exc:
            if stop.is_set():
                raise _Stopped() from exc
            raise DecomposeError("unavailable", MESSAGES["unavailable"], "job cancelled") from exc
        except Exception as exc:
            raise self._classify(exc) from exc

    # ------------------------------------------------------------- download

    def _client_base(self, client: Any) -> str | None:
        for attr in ("src_prefixed", "src"):
            value = getattr(client, attr, None)
            if isinstance(value, str) and _origin(value):
                return value if value.endswith("/") else value + "/"
        return None

    def _psd_url(self, client: Any, outputs: Any) -> tuple[str, int | None]:
        if not isinstance(outputs, (tuple, list)) or not outputs:
            raise DecomposeError("bad_output", MESSAGES["bad_output"], "empty result")
        first = outputs[0]
        if not isinstance(first, dict):
            # Objects with attributes (a FileData-like dataclass) are accepted too.
            if hasattr(first, "path") or hasattr(first, "url"):
                first = {k: getattr(first, k, None) for k in ("path", "url", "size")}
            else:
                raise DecomposeError(
                    "bad_output", MESSAGES["bad_output"],
                    f"result[0] is {type(first).__name__}, not a file",
                )
        size = first.get("size")
        size = size if isinstance(size, int) and not isinstance(size, bool) else None
        base = self._client_base(client)
        url = first.get("url")
        path = first.get("path")
        # Only download from the app we called: a URL on another origin is
        # never fetched (so the token never goes anywhere else); rebuild it
        # from the server path the way gradio_client does instead.
        if isinstance(url, str) and base and _origin(url) == _origin(base):
            return url, size
        if isinstance(path, str) and path and base:
            return base + "file=" + urllib.parse.quote(path, safe="/"), size
        raise DecomposeError("bad_output", MESSAGES["bad_output"], "result[0] has no file URL")

    def _fetch_psd(self, client: Any, outputs: Any, stop: threading.Event, deadline: float) -> bytes:
        url, size = self._psd_url(client, outputs)
        if size is not None and size > MAX_PSD_BYTES:
            raise DecomposeError("bad_output", MESSAGES["bad_output"], f"PSD is {size} bytes")
        # Space outputs are normally public, so the first try sends no
        # credentials. Only when the file route refuses it (401/403) is the
        # HF token sent, and then only the way gradio_client 2.7.2 sends it
        # on its own requests to the Space: as X-HF-Authorization. Never as a
        # plain Authorization header, which goes through to the Space's own
        # code (a third party's) and could be read there. Not a paid call.
        data = self._download(url, {}, stop, deadline)
        if data is None and self._token and self.provider == "hf_space":
            data = self._download(
                url, {"x-hf-authorization": f"Bearer {self._token}"}, stop, deadline
            )
        if data is None:
            raise DecomposeError(
                "unavailable", MESSAGES["unavailable"], "PSD download refused (401/403)"
            )
        if not psd_header_ok(data):
            raise DecomposeError("bad_output", MESSAGES["bad_output"], "not an 8BPS v1 PSD")
        return data

    def _download(
        self, url: str, headers: dict[str, str], stop: threading.Event, deadline: float
    ) -> bytes | None:
        """Stream ``url`` with the 128 MB cap. None means HTTP 401/403.

        Redirects are followed here rather than by httpx, so ``headers`` (which
        may carry the HF token) go only to ``url``'s own origin: httpx drops
        Authorization on a cross-origin redirect but keeps a custom header
        such as X-HF-Authorization.
        """
        self._check(stop, deadline)
        read_timeout = max(1.0, min(_MAX_READ_TIMEOUT_S, deadline - time.monotonic()))
        timeout = httpx.Timeout(15.0, read=read_timeout)
        origin = _origin(url)
        try:
            with httpx.Client(
                transport=self._http_transport, timeout=timeout, follow_redirects=False
            ) as http:
                for _hop in range(_MAX_REDIRECTS + 1):
                    same_origin = origin is not None and _origin(url) == origin
                    hop_headers = headers if same_origin else {}
                    with http.stream("GET", url, headers=hop_headers) as response:
                        if response.is_redirect:
                            url = str(response.url.join(response.headers["location"]))
                            continue
                        return self._read_psd(response, stop, deadline)
            raise DecomposeError(
                "unavailable", MESSAGES["unavailable"], "PSD download: too many redirects"
            )
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            raise DecomposeError(
                "unavailable", MESSAGES["unavailable"], self._redact(f"download: {exc!r}")
            ) from exc

    def _read_psd(
        self, response: httpx.Response, stop: threading.Event, deadline: float
    ) -> bytes | None:
        if response.status_code in (401, 403):
            return None
        if response.status_code != 200:
            raise DecomposeError(
                "unavailable", MESSAGES["unavailable"],
                f"PSD download returned HTTP {response.status_code}",
            )
        declared = response.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > MAX_PSD_BYTES:
            raise DecomposeError(
                "bad_output", MESSAGES["bad_output"], f"PSD is {declared} bytes"
            )
        buf = bytearray()
        for chunk in response.iter_bytes(_DOWNLOAD_CHUNK):
            self._check(stop, deadline)
            buf.extend(chunk)
            if len(buf) > MAX_PSD_BYTES:
                raise DecomposeError(
                    "bad_output", MESSAGES["bad_output"], "PSD is over 128 MB"
                )
        return bytes(buf)

    # --------------------------------------------------------------- errors

    def _redact(self, text: str) -> str:
        if self._token:
            text = text.replace(self._token, "***")
        return text[:500]

    def _classify(self, exc: BaseException, connecting: bool = False) -> DecomposeError:
        """Map any exception from gradio_client / huggingface_hub to a DecomposeError."""
        if isinstance(exc, DecomposeError):
            return exc
        text = _error_text(exc)
        detail = self._redact(f"{type(exc).__name__}: {text}")
        if any(r.search(text) for r in _GPU_TIMEOUT_RE):
            return DecomposeError("timeout", MESSAGES["timeout"], detail)
        if any(r.search(text) for r in _GPU_UNAVAILABLE_RE):
            return DecomposeError("unavailable", MESSAGES["unavailable"], detail)
        if any(r.search(text) for r in _QUOTA_RE):
            return DecomposeError("quota", quota_message(text), detail)
        status = _http_status(exc)
        if status == 401 and self._token and self.provider == "hf_space":
            return DecomposeError("config", BAD_TOKEN_MESSAGE, detail)
        if type(exc).__name__ == "AppError" and not connecting:
            # The remote app ran and raised; it was reachable.
            return DecomposeError("unavailable", APP_ERROR_MESSAGE, detail)
        return DecomposeError("unavailable", MESSAGES["unavailable"], detail)


def classify_error(exc: BaseException, provider: str = "hf_space") -> DecomposeError:
    """Public form of the error mapping (no token to redact)."""
    return SeeThroughDecomposer("", None, DEFAULT_RESOLUTION_HF, provider=provider)._classify(exc)


def _cancel_job(job: Any) -> None:
    try:
        job.cancel()
    except Exception:
        logger.debug("job.cancel() failed", exc_info=True)


def _close_client(client: Any) -> None:
    close = getattr(client, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            logger.debug("client.close() failed", exc_info=True)


def _consume(fut: asyncio.Future) -> None:
    if not fut.cancelled():
        fut.exception()


async def _wait_thread(thread: threading.Thread, limit_s: float) -> None:
    end = time.monotonic() + limit_s
    while thread.is_alive() and time.monotonic() < end:
        await asyncio.sleep(0.02)
    if thread.is_alive():
        logger.warning("See-Through worker thread still running after %.0f s", limit_s)


# --------------------------------------------------------------------------
# Providers
# --------------------------------------------------------------------------


def _env(name: str) -> str:
    return (os.environ.get(name) or "").strip()


def _env_int(name: str, default: int, low: int, high: int) -> int:
    raw = _env(name)
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise DecomposeError("config", f"{name} must be a whole number.") from None
    if not low <= value <= high:
        raise DecomposeError("config", f"{name} must be between {low} and {high}.")
    return value


def providers_status() -> dict:
    """The body of ``GET /characters/providers``. Never includes the token."""
    return {
        "hf_space": {"configured": True, "authenticated": bool(_env("HF_TOKEN"))},
        "self_hosted": {"configured": bool(_env("SEETHROUGH_URL"))},
    }


def make_decomposer(
    provider: str,
    *,
    client_factory: Callable[[str, str | None], Any] | None = None,
    http_transport: httpx.BaseTransport | None = None,
) -> SeeThroughDecomposer:
    """Build the decomposer for ``provider`` from the environment.

    Raises DecomposeError("config", ...) for an unknown or unconfigured
    provider or a malformed setting.
    """
    timeout_s = _env_int("SEETHROUGH_TIMEOUT_S", DEFAULT_TIMEOUT_S, 1, 24 * 3600)
    if provider == "hf_space":
        return SeeThroughDecomposer(
            _env("SEETHROUGH_SPACE") or DEFAULT_SPACE,
            _env("HF_TOKEN") or None,
            _env_int("SEETHROUGH_RESOLUTION_HF", DEFAULT_RESOLUTION_HF, 256, 4096),
            DEFAULT_SEED,
            timeout_s,
            provider="hf_space",
            client_factory=client_factory,
            http_transport=http_transport,
        )
    if provider == "self_hosted":
        url = _env("SEETHROUGH_URL")
        if not url:
            raise DecomposeError(
                "config",
                "The self-hosted layer-separation server is not configured. "
                "Set SEETHROUGH_URL in .env.",
            )
        if _origin(url) is None:
            raise DecomposeError(
                "config", "SEETHROUGH_URL must be an http:// or https:// address."
            )
        return SeeThroughDecomposer(
            url,
            None,  # never send the Hugging Face token to a self-hosted server
            _env_int("SEETHROUGH_RESOLUTION_SELF", DEFAULT_RESOLUTION_SELF, 256, 4096),
            DEFAULT_SEED,
            timeout_s,
            provider="self_hosted",
            client_factory=client_factory,
            http_transport=http_transport,
        )
    raise DecomposeError("config", "Unknown layer-separation provider.")
