"""FastAPI routes for custom 2D characters (Path B: B2 and B3's job runner).

Flow: ``POST /characters/candidates`` turns a description into candidate
portraits (Grok Imagine) and checks each one (a vision check with
``xai_client.CHAT_MODEL``);
``POST /characters`` copies the chosen portrait into a new character and
starts a background job that sends it to See-Through and saves the layered
PSD. Storage is ``app.character_store``; the See-Through client is
``app.decomposer``; all xAI calls go through ``app.xai_client``.

What ``app/main.py`` must do
----------------------------
::

    from app import character_store, characters

    # in the lifespan, after xai_client.open():
    await characters.startup()    # prunes candidates, recovers interrupted
                                  # characters; in fake mode it raises
                                  # RuntimeError (server refuses to start)
                                  # when the fixtures are missing
    ...
    # on shutdown, before xai_client.close():
    await characters.shutdown()   # cancels running decomposition jobs

    # at module level:
    app.include_router(characters.router)
    character_store.ensure_dirs()   # StaticFiles refuses a missing directory
    app.mount("/character-files",
              StaticFiles(directory=character_store.CHARACTERS_DIR),
              name="character-files")

Endpoints (errors are ``{"detail": "<readable message>"}``)
-------------------------------------------------------------
* ``GET  /characters/providers``           200 ``providers_status()``
* ``POST /characters/candidates``          200 ``{job_id, candidates: [{index, url, checks}]}``;
  400 bad input, 409 another candidate job is running, 502 image generation
  failed (the API's message), 503 no XAI_API_KEY (not in fake mode)
* ``POST /characters``                     202 summary; 400 unknown job, index
  or unconfigured provider, bad name; 409 the same candidate is already a
  character (double-click guard)
* ``GET  /characters``                     200 summaries, newest first
* ``GET  /characters/{id}``                200 the full character.json
* ``PATCH /characters/{id}``               200 summary; body ``{"name"}`` and/or
  ``{"rig": {"merge_neck": bool}}``
* ``POST /characters/{id}/retry``          202 summary; 409 unless ``failed``
* ``DELETE /characters/{id}``              204; cancels the job first
* ``PUT  /characters/{id}/rig-settings``   204; a JSON object of at most 256 KB
  (413 when larger, 400 when not an object)
* ``DELETE /characters/{id}/rig-settings`` 204; removes ``rig-settings.json``
  and sets ``files.rig_settings`` to null. Idempotent (204 when there is none)

A malformed or unknown ``{id}`` is 404; malformed IDs are refused before
anything touches the disk. Every route that reads a body (the two POSTs that
take one, PATCH and the rig-settings PUT) answers 415 unless the
Content-Type is ``application/json`` (cross-site request forgery guard).

Jobs
----
One ``asyncio.Semaphore(1)`` for the whole server: characters queue behind
each other with the detail "Waiting for another character to finish". There
are no automatic retries anywhere. Cancelling a job (DELETE, shutdown) also
cancels the remote See-Through job (the decomposer does that).

Fake mode (``CHARACTER_FAKE_BACKEND=1``, development only)
----------------------------------------------------------
No xAI or Hugging Face calls at all. Candidates are the fixture image
``character_source.{png,jpg,jpeg,webp}`` repeated ``CHARACTER_CANDIDATES``
times with ``FAKE_CHECKS``; decomposition copies ``character.psd`` after
``FAKE_DECOMPOSE_DELAY_S`` seconds with two status_detail updates. The
fixture folder is ``tests/fixtures/local`` or ``CHARACTER_FAKE_FIXTURES``.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import json
import logging
import os
import tempfile
import time
import unicodedata
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from app import character_store as store
from app import decomposer, xai_client

logger = logging.getLogger(__name__)

router = APIRouter(tags=["characters"])

BASE_DIR = Path(__file__).resolve().parent.parent

# --------------------------------------------------------------------------
# Prompts (plan B2, verbatim; S2 and S3 confirmed both work unchanged)
# --------------------------------------------------------------------------

IMAGE_PROMPT_TEMPLATE = """Anime-style character illustration of {description}.
Exactly one character, shown from the waist up, facing the viewer directly with the head
straight and centred. The whole head and all of the hair are inside the frame, with empty
space above the head. Both eyes are fully open and looking at the viewer. The mouth is
slightly open in a gentle smile. Both arms hang relaxed at the sides and do not cover the
body. Hair does not cover the eyes, and nothing is in front of the face or body.
Plain flat white background, no scenery, no text, no props.
Clean line art, flat cel shading, even lighting."""

IMAGE_CHECK_INSTRUCTION = """You check character illustrations before they are split into animation layers.
Reply with only this JSON object, using true or false for each field:
{"single_character": _, "facing_viewer": _, "eyes_open": _, "mouth_open": _,
 "face_unobstructed": _, "plain_background": _, "note": "<the biggest problem in at most 12 words, or empty>"}"""

# The user text sent with the image (the same as the S3 probe).
IMAGE_CHECK_USER_TEXT = "Check this illustration."

CHECK_BOOL_KEYS = (
    "single_character",
    "facing_viewer",
    "eyes_open",
    "mouth_open",
    "face_unobstructed",
    "plain_background",
)
CHECK_NOTE_MAX_CHARS = 200
CHECK_TIMEOUT_S = 60.0

# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------

DEFAULT_CANDIDATES = 2
DEFAULT_IMAGE_RESOLUTION = "1k"
IMAGE_RESOLUTIONS = ("1k", "2k")
IMAGE_QUALITIES = ("low", "medium", "auto")
DEFAULT_PROVIDER = "hf_space"
# S7: the fixture rig shows no neck seam, and merging the neck changes
# nothing visible, so the neck is not merged unless the user asks.
DEFAULT_MERGE_NECK = False

JOB_FILE = "job.json"  # candidate job metadata, next to the candidate images
JSON_BODY_LIMIT = 64 * 1024
# Raw body cap for rig settings; the 256 KB limit itself is applied by the
# store to the compact JSON, so a pretty-printed export is not refused.
RIG_SETTINGS_BODY_LIMIT = 4 * store.MAX_RIG_SETTINGS_BYTES
CANCEL_WAIT_S = 10.0  # the decomposer waits up to 5 s for its thread
SHUTDOWN_WAIT_S = 10.0

WAITING_TEXT = "Waiting for another character to finish"
STARTING_TEXT = "Starting layer separation"

NOT_FOUND_MESSAGE = "No such character."
NO_KEY_MESSAGE = (
    "XAI_API_KEY is not set in .env, so character images cannot be generated."
)
BUSY_MESSAGE = "Candidate images are already being generated. Wait for them to finish."
UNKNOWN_JOB_MESSAGE = (
    "Those candidate images are no longer available (they are kept for 24 hours). "
    "Generate new ones."
)
UNKNOWN_CANDIDATE_MESSAGE = "Choose one of the candidate images."
DUPLICATE_MESSAGE = "A character is already being made from this image."
BAD_IMAGE_MESSAGE = "The image service returned an image that could not be read."
INTERNAL_ERROR_MESSAGE = "Something went wrong while making this character. Try again."
IMAGE_MIME = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}

# --------------------------------------------------------------------------
# Fake mode
# --------------------------------------------------------------------------

FAKE_ENV = "CHARACTER_FAKE_BACKEND"
FAKE_FIXTURES_ENV = "CHARACTER_FAKE_FIXTURES"
DEFAULT_FAKE_FIXTURES = BASE_DIR / "tests" / "fixtures" / "local"
FAKE_SOURCE_NAMES = (
    "character_source.png",
    "character_source.jpg",
    "character_source.jpeg",
    "character_source.webp",
)
FAKE_PSD_NAME = "character.psd"
FAKE_CANDIDATE_DELAY_S = 1.0
FAKE_DECOMPOSE_DELAY_S = 5.0
FAKE_TARGET = "fake-backend"
FAKE_IMAGE_MODEL = "fake-backend"
FAKE_CHECKS = {
    "single_character": True,
    "facing_viewer": True,
    "eyes_open": True,
    "mouth_open": True,
    "face_unobstructed": True,
    "plain_background": True,
    "note": "",
}
FAKE_STATUS_TEXTS = (
    "Separating layers (fake backend: no GPU is used)",
    "Copying the test PSD (fake backend)",
)


def _env(name: str) -> str:
    return (os.environ.get(name) or "").strip()


def fake_mode() -> bool:
    """True when ``CHARACTER_FAKE_BACKEND`` is on (read at call time)."""
    return _env(FAKE_ENV).lower() in ("1", "true", "yes", "on")


def candidate_count() -> int:
    """``CHARACTER_CANDIDATES`` (1 to 10); 2 when unset or invalid."""
    raw = _env("CHARACTER_CANDIDATES")
    try:
        value = int(raw) if raw else DEFAULT_CANDIDATES
    except ValueError:
        return DEFAULT_CANDIDATES
    return value if 1 <= value <= store.MAX_CANDIDATES else DEFAULT_CANDIDATES


def image_resolution() -> str:
    """``CHARACTER_IMAGE_RESOLUTION`` (1k or 2k); 1k when unset or invalid."""
    raw = _env("CHARACTER_IMAGE_RESOLUTION").lower()
    return raw if raw in IMAGE_RESOLUTIONS else DEFAULT_IMAGE_RESOLUTION


def image_quality() -> str | None:
    """``CHARACTER_IMAGE_QUALITY`` (low, medium, auto); None means the API default."""
    raw = _env("CHARACTER_IMAGE_QUALITY").lower()
    return raw if raw in IMAGE_QUALITIES else None


def describe_config() -> dict:
    """The resolved character settings (for logs or /health). No secrets."""
    return {
        "fake_backend": fake_mode(),
        "candidates": candidate_count(),
        "image_resolution": image_resolution(),
        "image_quality": image_quality() or "api default",
        "merge_neck_default": DEFAULT_MERGE_NECK,
    }


def _config_warnings() -> list[str]:
    """One line per character setting in .env that is invalid and was ignored."""
    warnings = []
    raw = _env("CHARACTER_CANDIDATES")
    if raw and not (raw.isdigit() and 1 <= int(raw) <= store.MAX_CANDIDATES):
        warnings.append(
            f"CHARACTER_CANDIDATES={raw!r} is not 1 to 10; using {DEFAULT_CANDIDATES}"
        )
    raw = _env("CHARACTER_IMAGE_RESOLUTION")
    if raw and raw.lower() not in IMAGE_RESOLUTIONS:
        warnings.append(
            f"CHARACTER_IMAGE_RESOLUTION={raw!r} is not 1k or 2k; using {DEFAULT_IMAGE_RESOLUTION}"
        )
    raw = _env("CHARACTER_IMAGE_QUALITY")
    if raw and raw.lower() not in IMAGE_QUALITIES:
        warnings.append(
            f"CHARACTER_IMAGE_QUALITY={raw!r} is not low, medium or auto; using the API default"
        )
    return warnings


def fake_fixtures_dir() -> Path:
    """The fake-mode fixture folder (``CHARACTER_FAKE_FIXTURES``, relative to the repo)."""
    raw = _env(FAKE_FIXTURES_ENV)
    if not raw:
        return DEFAULT_FAKE_FIXTURES
    path = Path(raw).expanduser()
    return path if path.is_absolute() else BASE_DIR / path


def _head(path: Path, size: int) -> bytes:
    with path.open("rb") as handle:
        return handle.read(size)


def _fake_source_file(folder: Path) -> Path | None:
    for name in FAKE_SOURCE_NAMES:
        path = folder / name
        if path.is_file():
            return path
    return None


def check_fake_fixtures() -> tuple[Path, Path]:
    """Return (source image, PSD) of the fake-mode fixtures or raise RuntimeError."""
    folder = fake_fixtures_dir()
    problems = []
    source = _fake_source_file(folder)
    if source is None:
        problems.append(f"there is no character_source.png, .jpg or .webp in {folder}")
    elif store.detect_image_ext(_head(source, 16)) is None:
        problems.append(f"{source} is not a PNG, JPEG or WebP image")
    psd = folder / FAKE_PSD_NAME
    if not psd.is_file():
        problems.append(f"{psd} is missing")
    elif not store.psd_header_ok(_head(psd, 26)):
        problems.append(f"{psd} is not a PSD file (8BPS version 1)")
    if problems or source is None:
        raise RuntimeError(
            f"{FAKE_ENV}=1, but the fake-mode fixtures are not usable: "
            + "; ".join(problems)
            + ". Create them with scripts/probe_seethrough.py (B0 steps 2 and 4), "
            f"point {FAKE_FIXTURES_ENV} at a folder that has them, or set {FAKE_ENV}=0."
        )
    return source, psd


class FakeDecomposer:
    """Stands in for SeeThroughDecomposer in fake mode: copies the fixture PSD."""

    def __init__(self, provider: str):
        self.provider = provider

    def describe(self) -> dict:
        return {
            "provider": self.provider,
            "target": FAKE_TARGET,
            "resolution": decomposer.DEFAULT_RESOLUTION_HF,
            "seed": decomposer.DEFAULT_SEED,
        }

    async def decompose(self, image_path: Path, on_status) -> bytes:
        half = max(0.0, float(FAKE_DECOMPOSE_DELAY_S)) / 2
        on_status(FAKE_STATUS_TEXTS[0])
        await asyncio.sleep(half)
        on_status(FAKE_STATUS_TEXTS[1])
        await asyncio.sleep(half)
        try:
            _, psd = check_fake_fixtures()
            data = await asyncio.to_thread(psd.read_bytes)
        except (RuntimeError, OSError) as exc:
            raise decomposer.DecomposeError(
                "config", "The fake backend's test PSD is missing.", str(exc)
            ) from None
        if not store.psd_header_ok(data):
            raise decomposer.DecomposeError(
                "bad_output",
                decomposer.MESSAGES["bad_output"],
                "fake fixture is not a PSD",
            )
        return data


def _decomposer_for(provider: object) -> Any:
    """The decomposer for ``provider``; DecomposeError("config") if unusable.

    In fake mode the real configuration is still validated (that makes no
    network call), so the providers endpoint and POST /characters agree.
    """
    if not isinstance(provider, str):
        raise decomposer.DecomposeError("config", "Unknown layer-separation provider.")
    real = decomposer.make_decomposer(provider)
    if fake_mode():
        return FakeDecomposer(provider)
    return real


# --------------------------------------------------------------------------
# Per-event-loop runtime state
# --------------------------------------------------------------------------


class _Runtime:
    """Locks, the job slot and running jobs, for one event loop.

    The server has one loop, so this is module-level state in practice.
    Tests start a new loop per TestClient, and asyncio primitives must not
    be shared between loops, so a new runtime is made when the loop changes.
    """

    def __init__(self, loop: asyncio.AbstractEventLoop):
        self.loop = loop
        self.candidate_lock = asyncio.Lock()
        self.job_slot = asyncio.Semaphore(1)
        self.job_meta_lock = asyncio.Lock()
        self.jobs: dict[str, asyncio.Task] = {}
        self.claims: set[tuple[str, int]] = set()  # (job_id, index) being created
        self.retrying: set[str] = set()


_runtime: _Runtime | None = None


def _rt() -> _Runtime:
    global _runtime
    loop = asyncio.get_running_loop()
    if _runtime is None or _runtime.loop is not loop:
        _runtime = _Runtime(loop)
    return _runtime


def job_running(char_id: str) -> bool:
    """True if a decomposition task for ``char_id`` exists and has not finished."""
    task = _rt().jobs.get(char_id)
    return task is not None and not task.done()


# --------------------------------------------------------------------------
# Startup and shutdown
# --------------------------------------------------------------------------


async def startup() -> None:
    """Call from main.py's lifespan before serving.

    Creates the store folders, checks the fake-mode fixtures (RuntimeError if
    they are missing, so the server refuses to start), prunes candidate jobs
    older than 24 hours and marks interrupted characters as failed.
    """
    store.ensure_dirs()
    if fake_mode():
        source, psd = check_fake_fixtures()
        banner = "!" * 72
        logger.warning(banner)
        logger.warning(
            "%s=1: the FAKE character backend is ON. Character candidates and "
            "layered PSDs are test fixtures (%s, %s); no xAI or Hugging Face "
            "calls are made for characters.",
            FAKE_ENV,
            source,
            psd,
        )
        logger.warning(banner)
    for warning in _config_warnings():
        logger.warning("Characters: %s", warning)
    pruned = await store.prune_candidates()
    recovered = await store.recover_interrupted()
    logger.info(
        "Characters: %s; pruned %d old candidate job(s); %d interrupted character(s) "
        "marked failed",
        ", ".join(f"{k}={v}" for k, v in describe_config().items()),
        pruned,
        len(recovered),
    )


async def shutdown() -> None:
    """Call from main.py's lifespan on shutdown: cancels running jobs.

    The characters stay "queued" or "decomposing" on disk; the next
    ``startup()`` marks them failed with error_kind "interrupted".
    """
    if _runtime is None or _runtime.loop is not asyncio.get_running_loop():
        return
    tasks = [task for task in _runtime.jobs.values() if not task.done()]
    for task in tasks:
        task.cancel()
    if tasks:
        logger.info("Characters: cancelling %d running job(s)", len(tasks))
        _, pending = await asyncio.wait(tasks, timeout=SHUTDOWN_WAIT_S)
        if pending:
            logger.warning("Characters: %d job(s) did not stop in time", len(pending))


# --------------------------------------------------------------------------
# Request helpers
# --------------------------------------------------------------------------


async def _read_body(request: Request, limit: int) -> bytes:
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        raise HTTPException(413, "The request body is too large.")
    buf = bytearray()
    async for chunk in request.stream():
        buf.extend(chunk)
        if len(buf) > limit:
            raise HTTPException(413, "The request body is too large.")
    return bytes(buf)


def _parse_json(raw: bytes) -> Any:
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):
        raise HTTPException(400, "The request body must be valid JSON.") from None


def _require_json_content_type(request: Request) -> None:
    """415 unless the body is declared as application/json.

    Another website can make a browser send a text/plain, form or untyped
    POST here without a CORS preflight (a "simple request"); it cannot send
    application/json without one, and no CORS headers are served. So this
    check keeps other sites from starting paid image generation.
    """
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type != "application/json":
        raise HTTPException(415, "The request body must be JSON (Content-Type: application/json).")


async def _json_object(request: Request) -> dict:
    _require_json_content_type(request)
    body = _parse_json(await _read_body(request, JSON_BODY_LIMIT))
    if not isinstance(body, dict):
        raise HTTPException(400, "The request body must be a JSON object.")
    return body


def _require_char_id(char_id: str) -> str:
    """404 for anything that is not a well-formed ID, before any disk access."""
    if not store.valid_id(char_id):
        raise HTTPException(404, NOT_FOUND_MESSAGE)
    return char_id


def _store_http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, (store.InvalidIdError, store.CharacterNotFoundError)):
        return HTTPException(404, NOT_FOUND_MESSAGE)
    if isinstance(exc, store.PayloadTooLargeError):
        return HTTPException(413, str(exc))
    if isinstance(exc, store.ValidationError):
        return HTTPException(400, str(exc))
    logger.error("Character store error: %s", exc)
    return HTTPException(500, "The character's data could not be read or written.")


async def _read_record(char_id: str) -> dict:
    try:
        return await asyncio.to_thread(store.read, char_id)
    except store.CharacterStoreError as exc:
        raise _store_http_error(exc) from None


# --------------------------------------------------------------------------
# Candidate job metadata (job.json in the candidate folder)
# --------------------------------------------------------------------------


def _utc_now() -> str:
    return datetime.fromtimestamp(store.clock(), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _job_path(job_id: str) -> Path:
    return store.candidate_dir(job_id) / JOB_FILE  # validates the ID and containment


def _retry_on_permission(fn):
    for attempt in range(10):
        try:
            return fn()
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(0.05 * (attempt + 1))
    return None  # pragma: no cover


def _read_job_sync(job_id: str) -> dict | None:
    path = _job_path(job_id)
    try:
        raw = _retry_on_permission(path.read_bytes)
    except FileNotFoundError:
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        logger.warning("Candidate job %s has an unreadable %s", job_id, JOB_FILE)
        return None
    return data if isinstance(data, dict) else None


def _write_job_sync(job_id: str, job: dict) -> None:
    path = _job_path(job_id)
    payload = (json.dumps(job, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        _retry_on_permission(lambda: os.replace(tmp, path))
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


async def _remember_character(job_id: str, index: int, char_id: str) -> None:
    """Record in job.json which character was made from candidate ``index``."""
    async with _rt().job_meta_lock:
        try:
            job = await asyncio.to_thread(_read_job_sync, job_id)
            if job is None:
                return
            made = job.get("characters")
            made = dict(made) if isinstance(made, dict) else {}
            made[str(index)] = char_id
            job["characters"] = made
            await asyncio.to_thread(_write_job_sync, job_id, job)
        except (OSError, store.CharacterStoreError) as exc:
            logger.warning(
                "Could not update %s of candidate job %s: %s", JOB_FILE, job_id, exc
            )


def _candidate_checks(job: dict, index: int) -> dict | None:
    for item in job.get("candidates") or []:
        if isinstance(item, dict) and item.get("index") == index:
            checks = item.get("checks")
            return checks if isinstance(checks, dict) else None
    return None


def _character_exists(char_id: str) -> bool:
    try:
        return store.character_dir(char_id).is_dir()
    except store.InvalidIdError:
        return False


# --------------------------------------------------------------------------
# Candidate generation and the image check (B2)
# --------------------------------------------------------------------------


def _decode_image(value: str) -> bytes:
    if value.startswith("data:"):
        value = value.split(",", 1)[1] if "," in value else ""
    data = base64.b64decode("".join(value.split()), validate=True)
    if not data:
        raise ValueError("empty image")
    return data


def _clean_note(value: object) -> str:
    if not isinstance(value, str):
        return ""
    text = "".join(" " if unicodedata.category(ch) == "Cc" else ch for ch in value)
    return " ".join(text.split())[:CHECK_NOTE_MAX_CHARS]


def normalize_checks(parsed: object) -> dict | None:
    """The seven check fields, or None unless all six flags are real booleans."""
    if not isinstance(parsed, dict):
        return None
    checks: dict[str, Any] = {}
    for key in CHECK_BOOL_KEYS:
        value = parsed.get(key)
        if not isinstance(value, bool):
            return None
        checks[key] = value
    checks["note"] = _clean_note(parsed.get("note"))
    return checks


async def check_image(data: bytes) -> dict | None:
    """Run the B2 image check on one candidate. Any failure gives None."""
    mime = IMAGE_MIME.get(store.detect_image_ext(data) or "", "image/jpeg")
    content = xai_client.image_and_text(
        base64.b64encode(data).decode("ascii"), IMAGE_CHECK_USER_TEXT, mime_type=mime
    )
    items = xai_client.system_and_user(IMAGE_CHECK_INSTRUCTION, content)
    try:
        reply = await xai_client.grok_respond(items, timeout=CHECK_TIMEOUT_S)
        parsed = xai_client.parse_json_reply(reply)
    except Exception as exc:  # noqa: BLE001 - a check never blocks anything
        logger.warning("Character image check failed: %s", exc)
        return None
    checks = normalize_checks(parsed)
    if checks is None:
        logger.warning("Character image check reply has the wrong shape: %.200s", reply)
    return checks


async def _generate_images(prompt: str, count: int) -> list[bytes]:
    try:
        encoded = await xai_client.generate_image(
            prompt,
            aspect_ratio="1:1",
            resolution=image_resolution(),
            n=count,
            response_format="b64_json",
            quality=image_quality(),
        )
    except xai_client.ImageGenerationError as exc:
        logger.warning("Character image generation failed: %s", exc)
        raise HTTPException(502, exc.message or "Image generation failed.") from None
    images = []
    for value in encoded[: store.MAX_CANDIDATES]:
        try:
            images.append(_decode_image(value))
        except (binascii.Error, ValueError):
            logger.warning("Character image generation returned invalid base64")
            raise HTTPException(502, BAD_IMAGE_MESSAGE) from None
    return images


async def _fake_images(count: int) -> list[bytes]:
    await asyncio.sleep(max(0.0, float(FAKE_CANDIDATE_DELAY_S)))
    try:
        source, _ = check_fake_fixtures()
        data = await asyncio.to_thread(source.read_bytes)
    except (RuntimeError, OSError) as exc:
        logger.error("Fake backend: %s", exc)
        raise HTTPException(500, "The fake backend's test image is missing.") from None
    return [data] * count


async def _generate_candidates(description: str, fake: bool) -> dict:
    count = candidate_count()
    prompt = IMAGE_PROMPT_TEMPLATE.format(description=description)
    if fake:
        images = await _fake_images(count)
        image_model = FAKE_IMAGE_MODEL
    else:
        images = await _generate_images(prompt, count)
        image_model = xai_client.IMAGE_MODEL
    job_id = store.new_id()
    try:
        urls = await store.save_candidates(job_id, images)
    except store.ValidationError as exc:
        logger.warning("Character candidates refused by the store: %s", exc)
        raise HTTPException(502, BAD_IMAGE_MESSAGE) from None
    if fake:
        checks: list[dict | None] = [dict(FAKE_CHECKS) for _ in images]
    else:
        checks = list(await asyncio.gather(*(check_image(data) for data in images)))
    candidates = [
        {"index": i, "url": url, "checks": check}
        for i, (url, check) in enumerate(zip(urls, checks, strict=True))
    ]
    job = {
        "schema": 1,
        "job_id": job_id,
        "created_at": _utc_now(),
        "description": description,
        "image_prompt": prompt,
        "image_model": image_model,
        "fake": fake,
        "candidates": [
            {
                "index": c["index"],
                "file": c["url"].rsplit("/", 1)[1],
                "checks": c["checks"],
            }
            for c in candidates
        ],
        "characters": {},
    }
    try:
        await asyncio.to_thread(_write_job_sync, job_id, job)
    except OSError as exc:
        logger.error(
            "Could not save %s for candidate job %s: %s", JOB_FILE, job_id, exc
        )
        raise HTTPException(500, "The candidate images could not be saved.") from None
    logger.info(
        "Character candidates %s: %d image(s)%s",
        job_id,
        len(candidates),
        " (fake backend)" if fake else "",
    )
    return {"job_id": job_id, "candidates": candidates}


# --------------------------------------------------------------------------
# The decomposition job runner (B3)
# --------------------------------------------------------------------------


def _start_job(char_id: str, provider: str) -> asyncio.Task:
    rt = _rt()
    task = asyncio.get_running_loop().create_task(
        _run_job(char_id, provider), name=f"character-{char_id}"
    )
    rt.jobs[char_id] = task
    return task


async def _fail(char_id: str, error: decomposer.DecomposeError) -> None:
    logger.warning(
        "Character %s failed (%s): %s",
        char_id,
        error.kind,
        error.detail or error.message,
    )
    await store.update(
        char_id,
        status="failed",
        error=error.message,
        error_kind=error.kind,
        status_detail=error.message,
    )


async def _write_detail(char_id: str, text: str) -> None:
    try:
        await store.update(char_id, status_detail=text)
    except store.CharacterStoreError as exc:
        logger.debug("status_detail of %s not written: %s", char_id, exc)


async def _settle(tasks: list[asyncio.Task]) -> None:
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


async def _decompose(char_id: str, provider: str) -> None:
    record = await asyncio.to_thread(store.read, char_id)
    if record.get("status") != "queued":
        logger.info(
            "Character %s is %s, not queued; job skipped", char_id, record.get("status")
        )
        return
    try:
        engine = _decomposer_for(provider)
        image = await asyncio.to_thread(store.source_path, char_id)
        if image is None:
            raise decomposer.DecomposeError(
                "config", "The character's source image is missing."
            )
    except decomposer.DecomposeError as exc:
        await _fail(char_id, exc)
        return

    await store.update(
        char_id,
        status="decomposing",
        status_detail=STARTING_TEXT,
        decomposer={**engine.describe(), "duration_s": None},
    )
    logger.info("Character %s: decomposing with %s", char_id, engine.describe())

    writes: list[asyncio.Task] = []
    last = [STARTING_TEXT]

    def on_status(text: str) -> None:  # called on the event loop thread
        if not isinstance(text, str) or not text or text == last[0]:
            return
        last[0] = text
        writes.append(
            asyncio.get_running_loop().create_task(_write_detail(char_id, text))
        )

    started = time.monotonic()
    try:
        data = await engine.decompose(image, on_status)
    except decomposer.DecomposeError as exc:
        await _settle(writes)
        await _fail(char_id, exc)
        return
    except asyncio.CancelledError:
        for task in writes:
            task.cancel()
        raise
    duration = round(time.monotonic() - started, 1)
    await _settle(writes)  # no late status_detail may overwrite the final state
    try:
        await store.write_psd(char_id, data)
    except store.ValidationError as exc:
        await _fail(
            char_id,
            decomposer.DecomposeError(
                "bad_output", decomposer.MESSAGES["bad_output"], str(exc)
            ),
        )
        return
    await store.update(
        char_id, status="ready", status_detail=None, decomposer={"duration_s": duration}
    )
    logger.info("Character %s is ready (%.1f s)", char_id, duration)


async def _run_job(char_id: str, provider: str) -> None:
    rt = _rt()
    try:
        if rt.job_slot.locked():
            await _write_detail(char_id, WAITING_TEXT)
        async with rt.job_slot:
            await _decompose(char_id, provider)
    except asyncio.CancelledError:
        logger.info("Character %s: job cancelled", char_id)
        raise
    except store.CharacterNotFoundError:
        logger.info("Character %s disappeared while its job ran", char_id)
    except Exception:
        logger.exception("Character %s: job failed unexpectedly", char_id)
        with contextlib.suppress(store.CharacterStoreError):
            await _fail(
                char_id,
                decomposer.DecomposeError("unavailable", INTERNAL_ERROR_MESSAGE),
            )
    finally:
        if rt.jobs.get(char_id) is asyncio.current_task():
            del rt.jobs[char_id]


async def _cancel_job(char_id: str) -> bool:
    task = _rt().jobs.get(char_id)
    if task is None or task.done():
        return False
    task.cancel()
    await asyncio.wait({task}, timeout=CANCEL_WAIT_S)
    if not task.done():
        logger.warning(
            "Character %s: job did not stop within %.0f s", char_id, CANCEL_WAIT_S
        )
    return True


# --------------------------------------------------------------------------
# Routes. The two fixed paths come before /characters/{char_id}.
# --------------------------------------------------------------------------


@router.get("/characters/providers")
async def get_providers() -> dict:
    return decomposer.providers_status()


@router.post("/characters/candidates")
async def create_candidates(request: Request) -> dict:
    body = await _json_object(request)
    raw = body.get("description")
    if not isinstance(raw, str):
        raise HTTPException(400, "Describe the character in 1 to 500 characters.")
    try:
        description = store.clean_description(raw)
    except store.ValidationError as exc:
        raise HTTPException(400, str(exc)) from None
    fake = fake_mode()
    if not fake and not xai_client.XAI_API_KEY:
        raise HTTPException(503, NO_KEY_MESSAGE)
    lock = _rt().candidate_lock
    if lock.locked():
        raise HTTPException(409, BUSY_MESSAGE)
    await lock.acquire()  # free (checked just above), so this does not yield
    try:
        return await _generate_candidates(description, fake)
    finally:
        lock.release()


@router.post("/characters", status_code=202)
async def create_character(request: Request) -> JSONResponse:
    body = await _json_object(request)
    job_id = body.get("job_id")
    if not store.valid_id(job_id):
        raise HTTPException(400, UNKNOWN_JOB_MESSAGE)
    index = body.get("index")
    if (
        isinstance(index, bool)
        or not isinstance(index, int)
        or not 0 <= index < store.MAX_CANDIDATES
    ):
        raise HTTPException(400, UNKNOWN_CANDIDATE_MESSAGE)
    try:
        name = store.clean_name(body.get("name"))
    except store.ValidationError as exc:
        raise HTTPException(400, str(exc)) from None
    provider = body.get("provider", DEFAULT_PROVIDER)

    rt = _rt()
    key = (job_id, index)
    if key in rt.claims:
        raise HTTPException(409, DUPLICATE_MESSAGE)
    rt.claims.add(key)
    try:
        job = await asyncio.to_thread(_read_job_sync, job_id)
        if job is None:
            raise HTTPException(400, UNKNOWN_JOB_MESSAGE)
        candidate = await asyncio.to_thread(store.read_candidate, job_id, index)
        if candidate is None:
            raise HTTPException(400, UNKNOWN_CANDIDATE_MESSAGE)
        made = (job.get("characters") or {}).get(str(index))
        if store.valid_id(made) and await asyncio.to_thread(_character_exists, made):
            raise HTTPException(409, DUPLICATE_MESSAGE)
        try:
            engine = _decomposer_for(provider)
        except decomposer.DecomposeError as exc:
            raise HTTPException(400, exc.message) from None
        data, ext = candidate
        meta = {
            "name": name,
            "description": job.get("description"),
            "image_prompt": job.get("image_prompt"),
            "image_model": job.get("image_model"),
            "checks": _candidate_checks(job, index),
            "decomposer": engine.describe(),
            "rig": {"merge_neck": DEFAULT_MERGE_NECK},
        }
        try:
            record = await store.create(meta, data, ext)
        except store.CharacterStoreError as exc:
            raise _store_http_error(exc) from None
        _start_job(record["id"], provider)
        logger.info(
            "Character %s queued (%s, provider %s)", record["id"], name, provider
        )
        await _remember_character(job_id, index, record["id"])
        return JSONResponse(store.summary(record), status_code=202)
    finally:
        rt.claims.discard(key)


@router.get("/characters")
async def list_characters() -> list[dict]:
    return await asyncio.to_thread(store.list_summaries)


@router.get("/characters/{char_id}")
async def get_character(char_id: str) -> dict:
    return await _read_record(_require_char_id(char_id))


@router.patch("/characters/{char_id}")
async def patch_character(char_id: str, request: Request) -> dict:
    _require_char_id(char_id)
    body = await _json_object(request)
    if not body:
        raise HTTPException(400, "Nothing to change.")
    if set(body) - {"name", "rig"}:
        raise HTTPException(400, "Only name and rig can be changed.")
    try:
        record = await store.update(char_id, **body)
    except store.CharacterStoreError as exc:
        raise _store_http_error(exc) from None
    return store.summary(record)


@router.post("/characters/{char_id}/retry", status_code=202)
async def retry_character(char_id: str) -> JSONResponse:
    _require_char_id(char_id)
    rt = _rt()
    if job_running(char_id) or char_id in rt.retrying:
        raise HTTPException(409, "This character is already being made.")
    rt.retrying.add(char_id)
    try:
        record = await _read_record(char_id)
        if record.get("status") != "failed":
            raise HTTPException(409, "Only a character that failed can be retried.")
        provider = (record.get("decomposer") or {}).get("provider") or DEFAULT_PROVIDER
        try:
            _decomposer_for(provider)
        except decomposer.DecomposeError as exc:
            raise HTTPException(400, exc.message) from None
        try:
            record = await store.update(
                char_id, status="queued", status_detail=store.DEFAULT_STATUS_DETAIL
            )
        except store.CharacterStoreError as exc:
            raise _store_http_error(exc) from None
        _start_job(char_id, provider)
        logger.info("Character %s queued again (retry, provider %s)", char_id, provider)
        return JSONResponse(store.summary(record), status_code=202)
    finally:
        rt.retrying.discard(char_id)


@router.delete("/characters/{char_id}", status_code=204)
async def delete_character(char_id: str) -> Response:
    _require_char_id(char_id)
    if await _cancel_job(char_id):
        logger.info("Character %s: job cancelled for deletion", char_id)
    try:
        existed = await store.delete(char_id)
    except store.CharacterStoreError as exc:
        logger.error("Could not delete character %s: %s", char_id, exc)
        raise HTTPException(
            500,
            "The character could not be deleted because a file is in use. Try again.",
        ) from None
    if not existed:
        raise HTTPException(404, NOT_FOUND_MESSAGE)
    logger.info("Character %s deleted", char_id)
    return Response(status_code=204)


@router.put("/characters/{char_id}/rig-settings", status_code=204)
async def put_rig_settings(char_id: str, request: Request) -> Response:
    _require_char_id(char_id)
    _require_json_content_type(request)
    settings = _parse_json(await _read_body(request, RIG_SETTINGS_BODY_LIMIT))
    if not isinstance(settings, dict):
        raise HTTPException(400, "Rig settings must be a JSON object.")
    try:
        await store.write_rig_settings(char_id, settings)
    except store.CharacterStoreError as exc:
        raise _store_http_error(exc) from None
    return Response(status_code=204)


@router.delete("/characters/{char_id}/rig-settings", status_code=204)
async def delete_rig_settings(char_id: str) -> Response:
    """Remove imported tuning (B8). Idempotent: 204 also when there is none."""
    _require_char_id(char_id)
    try:
        await store.delete_rig_settings(char_id)
    except store.CharacterStoreError as exc:
        raise _store_http_error(exc) from None
    logger.info("Character %s: rig settings removed", char_id)
    return Response(status_code=204)
