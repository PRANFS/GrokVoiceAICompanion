"""Filesystem store for custom 2D characters and candidate images (Path B, B1).

No network access; everything here is unit-testable against a temporary
directory.

Layout (all under ``CHARACTERS_DIR``)::

    _candidates/<job_id>/0.png ... 9.webp   candidate portraits, pruned after 24 h
    <id>/character.json                      metadata, always written atomically
    <id>/source.<png|jpg|webp>               the chosen portrait
    <id>/layers.psd                          See-Through output, once status is "ready"
    <id>/rig-settings.json                   optional tuning import (B8)

Rules
-----
* ``CHARACTERS_DIR`` and ``clock`` are module attributes read at call time, so
  tests can monkeypatch them (``tmp_path`` and a fake clock).
* IDs and job IDs are ``uuid4().hex``. Every function that takes one checks it
  against ``^[0-9a-f]{32}$`` before touching the disk, and every path helper
  also resolves the final path and checks that it stays inside
  ``CHARACTERS_DIR`` (defence in depth against ``../`` and symlinks).
* Sync or async:
    - **sync** (no lock, safe to call from anywhere): ``new_id``, ``valid_id``,
      ``clean_name``, ``clean_description``, ``detect_image_ext``,
      ``psd_header_ok``, ``summary``, ``ensure_dirs``, the path helpers
      (``character_dir``, ``candidate_dir``, ``candidate_path``,
      ``read_candidate``, ``source_path``, ``psd_path``, ``rig_settings_path``),
      and the readers ``read`` and ``list_summaries``.
    - **async** (every write or delete; serialized by one module-level
      ``asyncio.Lock``, disk work runs in a worker thread so the event loop is
      never blocked): ``save_candidates``, ``prune_candidates``, ``create``,
      ``update``, ``write_psd``, ``write_rig_settings``,
      ``delete_rig_settings``, ``delete``, ``recover_interrupted``.
* Writes go to a temporary file in the same directory, then ``os.replace``.
  On Windows ``os.replace`` (and opening a file for reading) can fail with
  ``PermissionError`` while another handle has the file open, so both retry
  briefly.

Errors: ``InvalidIdError`` (bad ID or a path outside the store),
``ValidationError`` (bad input; ``PayloadTooLargeError`` for size limits),
``CharacterNotFoundError``. All derive from ``CharacterStoreError``; the first
two are also ``ValueError`` and the third is a ``LookupError``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import tempfile
import time
import unicodedata
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent.parent
CHARACTERS_DIR: Path = BASE_DIR / "characters"
CANDIDATES_DIRNAME = "_candidates"
FILES_URL_PREFIX = "/character-files"

# Clock used for created_at and candidate pruning (seconds since the epoch).
clock: Callable[[], float] = time.time

SCHEMA_VERSION = 1
ID_RE = re.compile(r"^[0-9a-f]{32}$")

NAME_MAX_CHARS = 40
DESCRIPTION_MAX_CHARS = 500
STATUS_DETAIL_MAX_CHARS = 300
ERROR_MAX_CHARS = 1000

MAX_PSD_BYTES = 128 * 1024 * 1024  # same limit as the rig's PSD loader
MAX_RIG_SETTINGS_BYTES = 256 * 1024
MAX_IMAGE_BYTES = 32 * 1024 * 1024  # per candidate or source image
MAX_CANDIDATES = 10  # the image API's n limit

STATUSES = ("queued", "decomposing", "ready", "failed")
ACTIVE_STATUSES = ("queued", "decomposing")
ERROR_KINDS = ("quota", "timeout", "unavailable", "bad_output", "config", "interrupted")
IMAGE_EXTS = ("png", "jpg", "webp")

CHARACTER_FILE = "character.json"
PSD_FILE = "layers.psd"
RIG_SETTINGS_FILE = "rig-settings.json"

INTERRUPTED_MESSAGE = "The server restarted while this character was being made."
DEFAULT_STATUS_DETAIL = "Waiting to start"

_TMP_PREFIX = ".tmp-"
_IO_RETRIES = 10  # PermissionError retries on Windows: about 2.25 s in total
_IO_RETRY_STEP_S = 0.05

# Characters dropped from names: bidi embeddings, overrides and isolates
# (they can make a name display as something else) and line/paragraph
# separators. C0/C1 controls are dropped by category.
_NAME_DROP = frozenset(
    map(chr, (0x2028, 0x2029, 0x202A, 0x202B, 0x202C, 0x202D, 0x202E,
              0x2066, 0x2067, 0x2068, 0x2069))
)


# --------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------


class CharacterStoreError(Exception):
    """Base class for every error raised by this module."""


class InvalidIdError(CharacterStoreError, ValueError):
    """An ID or job ID is malformed, or a path would leave CHARACTERS_DIR."""


class ValidationError(CharacterStoreError, ValueError):
    """Input that the store refuses. The message is safe to show to a user."""


class PayloadTooLargeError(ValidationError):
    """Input over a size limit (PSD, image, rig settings)."""


class CharacterNotFoundError(CharacterStoreError, LookupError):
    """No character with that ID exists."""


# --------------------------------------------------------------------------
# Pure helpers (sync)
# --------------------------------------------------------------------------


def new_id() -> str:
    """Return a fresh ID (``uuid4().hex``) for a character or candidate job."""
    return uuid.uuid4().hex


def valid_id(value: object) -> bool:
    """True if ``value`` is a 32-character lower-case hex string."""
    return isinstance(value, str) and ID_RE.fullmatch(value) is not None


def _require_id(value: object, what: str = "ID") -> str:
    if not valid_id(value):
        raise InvalidIdError(f"Invalid {what}.")
    return value  # type: ignore[return-value]


def clean_name(value: object) -> str:
    """Return the cleaned character name or raise ValidationError.

    Control characters, bidi overrides and line separators are removed, then
    surrounding whitespace is stripped; the result must be 1 to 40 characters.
    """
    if not isinstance(value, str):
        raise ValidationError("The name must be text.")
    kept = "".join(
        ch
        for ch in value
        if unicodedata.category(ch) != "Cc" and ch not in _NAME_DROP
    ).strip()
    if not 1 <= len(kept) <= NAME_MAX_CHARS:
        raise ValidationError(f"The name must be 1 to {NAME_MAX_CHARS} characters.")
    return kept


def clean_description(value: object) -> str:
    """Return the cleaned description or raise ValidationError.

    Control characters (including newlines and tabs) become spaces, runs of
    whitespace collapse to one space, and the result must be 1 to 500
    characters.
    """
    if not isinstance(value, str):
        raise ValidationError("The description must be text.")
    spaced = "".join(
        " " if unicodedata.category(ch) == "Cc" or ch in _NAME_DROP else ch
        for ch in value
    )
    cleaned = " ".join(spaced.split())
    if not 1 <= len(cleaned) <= DESCRIPTION_MAX_CHARS:
        raise ValidationError(
            f"The description must be 1 to {DESCRIPTION_MAX_CHARS} characters."
        )
    return cleaned


def detect_image_ext(data: bytes) -> str | None:
    """Return "png", "jpg" or "webp" from the magic bytes, else None."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        return None
    head = bytes(data[:12])
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    return None


def psd_header_ok(data: bytes) -> bool:
    """True if ``data`` starts like a PSD: signature ``8BPS``, version 1.

    Version 2 (PSB, large document format) is refused on purpose; the rig's
    PSD reader expects a plain PSD. 26 bytes is the size of the PSD header.
    """
    if not isinstance(data, (bytes, bytearray, memoryview)) or len(data) < 26:
        return False
    head = bytes(data[:6])
    return head[:4] == b"8BPS" and head[4:6] == b"\x00\x01"


def _utc_iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clip_text(value: object, limit: int, what: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValidationError(f"{what} must be text.")
    text = "".join(" " if unicodedata.category(ch) == "Cc" else ch for ch in value)
    text = text.strip()
    return text[:limit] if text else None


def _jsonable(value: Any, what: str) -> Any:
    try:
        json.dumps(value, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"{what} must be plain JSON data.") from exc
    return value


def summary(record: dict) -> dict:
    """The short form used by ``GET /characters`` (newest first)."""
    char_id = record.get("id")
    source = (record.get("files") or {}).get("source")
    thumb = None
    if valid_id(char_id) and isinstance(source, str) and re.fullmatch(
        r"source\.(png|jpg|webp)", source
    ):
        thumb = f"{FILES_URL_PREFIX}/{char_id}/{source}"
    return {
        "id": char_id,
        "name": record.get("name"),
        "status": record.get("status"),
        "created_at": record.get("created_at"),
        "thumbnail_url": thumb,
    }


# --------------------------------------------------------------------------
# Paths (sync). Every helper validates the ID and checks containment.
# --------------------------------------------------------------------------


def _root() -> Path:
    return Path(CHARACTERS_DIR).resolve()


def _contained(path: Path) -> Path:
    """Resolve ``path`` and require it to lie strictly inside CHARACTERS_DIR."""
    root = _root()
    resolved = Path(path).resolve()
    if resolved == root or not resolved.is_relative_to(root):
        raise InvalidIdError("Path is outside the characters directory.")
    return resolved


def ensure_dirs() -> Path:
    """Create CHARACTERS_DIR and its candidate folder; return CHARACTERS_DIR.

    ``main.py`` calls this before mounting ``/character-files``, because
    ``StaticFiles`` refuses a missing directory.
    """
    root = Path(CHARACTERS_DIR)
    (root / CANDIDATES_DIRNAME).mkdir(parents=True, exist_ok=True)
    return root


def character_dir(char_id: str) -> Path:
    return _contained(Path(CHARACTERS_DIR) / _require_id(char_id))


def candidate_dir(job_id: str) -> Path:
    return _contained(
        Path(CHARACTERS_DIR) / CANDIDATES_DIRNAME / _require_id(job_id, "job ID")
    )


def _check_index(index: object) -> int:
    if isinstance(index, bool) or not isinstance(index, int):
        raise ValidationError("The candidate index must be a whole number.")
    if not 0 <= index < MAX_CANDIDATES:
        raise ValidationError("The candidate index is out of range.")
    return index


def candidate_path(job_id: str, index: int) -> Path | None:
    """Path of candidate ``index`` of ``job_id`` whatever its extension, or None.

    Raises InvalidIdError / ValidationError for a malformed job ID or index.
    """
    folder = candidate_dir(job_id)
    idx = _check_index(index)
    for ext in IMAGE_EXTS:
        path = _contained(folder / f"{idx}.{ext}")
        if path.is_file():
            return path
    return None


def read_candidate(job_id: str, index: int) -> tuple[bytes, str] | None:
    """Return ``(bytes, ext)`` of a saved candidate, or None if it is missing."""
    path = candidate_path(job_id, index)
    if path is None:
        return None
    try:
        data = _read_bytes(path)
    except FileNotFoundError:
        return None
    return data, path.suffix[1:]


def source_path(char_id: str) -> Path | None:
    folder = character_dir(char_id)
    for ext in IMAGE_EXTS:
        path = _contained(folder / f"source.{ext}")
        if path.is_file():
            return path
    return None


def psd_path(char_id: str) -> Path:
    return _contained(character_dir(char_id) / PSD_FILE)


def rig_settings_path(char_id: str) -> Path:
    return _contained(character_dir(char_id) / RIG_SETTINGS_FILE)


def _meta_path(char_id: str) -> Path:
    return _contained(character_dir(char_id) / CHARACTER_FILE)


# --------------------------------------------------------------------------
# Low-level IO with Windows-friendly retries (run in worker threads)
# --------------------------------------------------------------------------


def _retry_permission(fn: Callable[[], Any]) -> Any:
    for attempt in range(_IO_RETRIES):
        try:
            return fn()
        except PermissionError:
            if attempt == _IO_RETRIES - 1:
                raise
            time.sleep(_IO_RETRY_STEP_S * (attempt + 1))
    return None  # pragma: no cover


def _read_bytes(path: Path) -> bytes:
    return _retry_permission(path.read_bytes)


def _atomic_write(path: Path, data: bytes) -> None:
    """Write ``data`` to a temp file next to ``path``, then os.replace it."""
    path = Path(path)
    fd, tmp_name = tempfile.mkstemp(prefix=_TMP_PREFIX, suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        _retry_permission(lambda: os.replace(tmp_name, path))
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _rmtree(path: Path) -> None:
    _retry_permission(lambda: shutil.rmtree(path))


def _encode_record(record: dict) -> bytes:
    try:
        text = json.dumps(record, ensure_ascii=False, indent=2, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValidationError("Character metadata must be plain JSON data.") from exc
    return (text + "\n").encode("utf-8")


def _load_record(char_id: str) -> dict:
    path = _meta_path(char_id)
    try:
        raw = _read_bytes(path)
    except FileNotFoundError:
        raise CharacterNotFoundError(f"No character {char_id}.") from None
    try:
        record = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CharacterStoreError(f"character.json of {char_id} is unreadable.") from exc
    if not isinstance(record, dict):
        raise CharacterStoreError(f"character.json of {char_id} is not an object.")
    record["id"] = char_id  # the directory name is the truth
    return record


def _save_record(record: dict) -> None:
    _atomic_write(_meta_path(record["id"]), _encode_record(record))


# --------------------------------------------------------------------------
# The single write lock
# --------------------------------------------------------------------------

_lock: asyncio.Lock | None = None
_lock_loop: asyncio.AbstractEventLoop | None = None


def _store_lock() -> asyncio.Lock:
    """The store's write lock for the running loop.

    The server has one event loop, so this is one lock. Tests start a new loop
    per test, and an asyncio.Lock must not be shared between loops, so a new
    lock is made when the running loop changes.
    """
    global _lock, _lock_loop
    loop = asyncio.get_running_loop()
    if _lock is None or _lock_loop is not loop:
        _lock = asyncio.Lock()
        _lock_loop = loop
    return _lock


async def _locked(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    async with _store_lock():
        work = asyncio.ensure_future(asyncio.to_thread(fn, *args, **kwargs))
        try:
            return await asyncio.shield(work)
        except asyncio.CancelledError:
            # The disk work runs in a thread and cannot be stopped. Keep the
            # lock until it has finished, so the next writer (for example
            # delete() right after a cancelled job's update()) never runs
            # alongside it; then let the cancellation through.
            work.add_done_callback(_retrieve_outcome)
            while not work.done():
                try:
                    await asyncio.wait({work})
                except asyncio.CancelledError:
                    continue
            raise


def _retrieve_outcome(fut: asyncio.Future) -> None:
    """Mark a finished future's exception as retrieved (no asyncio log noise)."""
    if not fut.cancelled():
        fut.exception()


# --------------------------------------------------------------------------
# Readers (sync, no lock)
# --------------------------------------------------------------------------


def read(char_id: str) -> dict:
    """Return the full character.json as a dict.

    Raises InvalidIdError, CharacterNotFoundError, or CharacterStoreError if
    the file is unreadable.
    """
    return _load_record(_require_id(char_id))


def _character_ids() -> list[str]:
    root = Path(CHARACTERS_DIR)
    if not root.is_dir():
        return []
    return [entry.name for entry in root.iterdir() if entry.is_dir() and valid_id(entry.name)]


def list_summaries() -> list[dict]:
    """Summaries of every readable character, newest first.

    Each is ``{"id", "name", "status", "created_at", "thumbnail_url"}`` with
    ``thumbnail_url`` = ``/character-files/<id>/source.<ext>``. Unreadable
    entries are skipped with a warning.
    """
    rows: list[tuple[str, int, dict]] = []
    for char_id in _character_ids():
        try:
            record = _load_record(char_id)
        except CharacterNotFoundError:
            continue  # a directory without metadata (being created or deleted)
        except CharacterStoreError as exc:
            logger.warning("Skipping character %s: %s", char_id, exc)
            continue
        src = source_path(char_id)
        tiebreak = src.stat().st_mtime_ns if src is not None else 0
        rows.append((str(record.get("created_at") or ""), tiebreak, summary(record)))
    rows.sort(key=lambda row: (row[0], row[1]), reverse=True)
    return [row[2] for row in rows]


# --------------------------------------------------------------------------
# Candidates
# --------------------------------------------------------------------------


def _save_candidates_sync(job_id: str, images: list[bytes]) -> list[str]:
    exts = []
    for i, data in enumerate(images):
        ext = detect_image_ext(data)
        if ext is None:
            raise ValidationError(f"Candidate {i} is not a PNG, JPEG or WebP image.")
        if len(data) > MAX_IMAGE_BYTES:
            raise PayloadTooLargeError(f"Candidate {i} is too large.")
        exts.append(ext)
    folder = candidate_dir(job_id)
    folder.parent.mkdir(parents=True, exist_ok=True)
    try:
        folder.mkdir()
    except FileExistsError:
        raise ValidationError("That candidate job already exists.") from None
    urls = []
    try:
        for i, (data, ext) in enumerate(zip(images, exts, strict=True)):
            _atomic_write(_contained(folder / f"{i}.{ext}"), bytes(data))
            urls.append(f"{FILES_URL_PREFIX}/{CANDIDATES_DIRNAME}/{job_id}/{i}.{ext}")
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return urls


async def save_candidates(job_id: str, images: list[bytes]) -> list[str]:
    """Save candidate images as ``_candidates/<job_id>/<i>.<ext>``.

    The format of each image is detected from its magic bytes (PNG, JPEG or
    WebP); anything else is refused with ValidationError before any file is
    written. Returns the URLs, in order:
    ``/character-files/_candidates/<job_id>/<i>.<ext>``.
    """
    _require_id(job_id, "job ID")
    if not isinstance(images, (list, tuple)) or not 1 <= len(images) <= MAX_CANDIDATES:
        raise ValidationError(f"Expected 1 to {MAX_CANDIDATES} candidate images.")
    return await _locked(_save_candidates_sync, job_id, list(images))


def _prune_candidates_sync(max_age_s: float, now: float) -> int:
    base = Path(CHARACTERS_DIR) / CANDIDATES_DIRNAME
    if not base.is_dir():
        return 0
    removed = 0
    for entry in base.iterdir():
        if not (entry.is_dir() and valid_id(entry.name)):
            continue
        try:
            folder = candidate_dir(entry.name)
            age = now - folder.stat().st_mtime
        except (OSError, InvalidIdError):
            continue
        if age <= max_age_s:
            continue
        try:
            _rmtree(folder)
            removed += 1
        except OSError as exc:
            logger.warning("Could not prune candidate job %s: %s", entry.name, exc)
    return removed


async def prune_candidates(max_age_hours: float = 24, *, now: float | None = None) -> int:
    """Delete candidate jobs whose folder is older than ``max_age_hours``.

    Age is measured from the folder's modification time to ``now`` (default
    ``clock()``). Returns how many jobs were removed.
    """
    current = clock() if now is None else now
    return await _locked(_prune_candidates_sync, float(max_age_hours) * 3600.0, current)


# --------------------------------------------------------------------------
# Characters
# --------------------------------------------------------------------------

_CREATE_FIELDS = frozenset(
    {"name", "description", "image_prompt", "image_model", "checks", "decomposer",
     "rig", "status_detail"}
)
_UPDATE_FIELDS = frozenset(
    {"name", "status", "status_detail", "error", "error_kind", "checks", "decomposer", "rig"}
)


def _clean_rig(value: object, base: dict | None = None) -> dict:
    if not isinstance(value, dict):
        raise ValidationError("rig must be an object.")
    unknown = set(value) - {"merge_neck"}
    if unknown:
        raise ValidationError(f"Unknown rig field: {min(unknown)}.")
    rig = dict(base or {"merge_neck": False})
    if "merge_neck" in value:
        if not isinstance(value["merge_neck"], bool):
            raise ValidationError("rig.merge_neck must be true or false.")
        rig["merge_neck"] = value["merge_neck"]
    return rig


def _create_sync(record: dict, source_bytes: bytes, ext: str) -> dict:
    folder = character_dir(record["id"])
    folder.parent.mkdir(parents=True, exist_ok=True)
    folder.mkdir()  # a fresh uuid4: never exists
    try:
        _atomic_write(_contained(folder / f"source.{ext}"), bytes(source_bytes))
        _save_record(record)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return record


async def create(meta: dict, source_bytes: bytes, ext: str) -> dict:
    """Create a character with status "queued" and return its full record.

    ``meta`` may hold: ``name`` and ``description`` (required, validated),
    ``image_prompt``, ``image_model``, ``checks`` (dict or None),
    ``decomposer`` (dict), ``rig`` (``{"merge_neck": bool}``) and
    ``status_detail``. Unknown keys raise ValidationError. ``ext`` must be
    png, jpg (or jpeg) or webp and must match the image's magic bytes.
    """
    if not isinstance(meta, dict):
        raise ValidationError("meta must be an object.")
    unknown = set(meta) - _CREATE_FIELDS
    if unknown:
        raise ValidationError(f"Unknown character field: {min(unknown)}.")
    name = clean_name(meta.get("name"))
    description = clean_description(meta.get("description"))
    norm_ext = (ext or "").lower().lstrip(".")
    norm_ext = "jpg" if norm_ext == "jpeg" else norm_ext
    if norm_ext not in IMAGE_EXTS:
        raise ValidationError("The source image must be PNG, JPEG or WebP.")
    if detect_image_ext(source_bytes) != norm_ext:
        raise ValidationError("The source image does not match its file type.")
    if len(source_bytes) > MAX_IMAGE_BYTES:
        raise PayloadTooLargeError("The source image is too large.")
    checks = meta.get("checks")
    if checks is not None and not isinstance(checks, dict):
        raise ValidationError("checks must be an object or null.")
    decomposer = meta.get("decomposer") or {}
    if not isinstance(decomposer, dict):
        raise ValidationError("decomposer must be an object.")
    image_prompt = meta.get("image_prompt")
    image_model = meta.get("image_model")
    for value, what in ((image_prompt, "image_prompt"), (image_model, "image_model")):
        if value is not None and not isinstance(value, str):
            raise ValidationError(f"{what} must be text.")
    record = {
        "schema": SCHEMA_VERSION,
        "id": new_id(),
        "name": name,
        "description": description,
        "image_prompt": image_prompt,
        "image_model": image_model,
        "created_at": _utc_iso(clock()),
        "status": "queued",
        "status_detail": _clip_text(meta.get("status_detail"), STATUS_DETAIL_MAX_CHARS,
                                    "status_detail") or DEFAULT_STATUS_DETAIL,
        "error": None,
        "error_kind": None,
        "checks": _jsonable(checks, "checks"),
        "decomposer": _jsonable(dict(decomposer), "decomposer"),
        "rig": _clean_rig(meta.get("rig") or {}),
        "files": {"source": f"source.{norm_ext}", "psd": None, "rig_settings": None},
    }
    _encode_record(record)  # fail early on anything that is not JSON
    return await _locked(_create_sync, record, source_bytes, norm_ext)


def _apply_update(record: dict, fields: dict) -> dict:
    out = dict(record)
    if "name" in fields:
        out["name"] = clean_name(fields["name"])
    if "status" in fields:
        status = fields["status"]
        if status not in STATUSES:
            raise ValidationError(f"Unknown status: {status!r}.")
        out["status"] = status
        if status != "failed":
            # Leaving "failed" (retry) or progressing clears the old error,
            # unless the caller sets these explicitly in the same call.
            if "error" not in fields:
                out["error"] = None
            if "error_kind" not in fields:
                out["error_kind"] = None
    if "status_detail" in fields:
        out["status_detail"] = _clip_text(
            fields["status_detail"], STATUS_DETAIL_MAX_CHARS, "status_detail"
        )
    if "error" in fields:
        out["error"] = _clip_text(fields["error"], ERROR_MAX_CHARS, "error")
    if "error_kind" in fields:
        kind = fields["error_kind"]
        if kind is not None and kind not in ERROR_KINDS:
            raise ValidationError(f"Unknown error_kind: {kind!r}.")
        out["error_kind"] = kind
    if "checks" in fields:
        checks = fields["checks"]
        if checks is not None and not isinstance(checks, dict):
            raise ValidationError("checks must be an object or null.")
        out["checks"] = _jsonable(checks, "checks")
    if "decomposer" in fields:
        value = fields["decomposer"]
        if not isinstance(value, dict):
            raise ValidationError("decomposer must be an object.")
        merged = dict(out.get("decomposer") or {})
        merged.update(value)
        out["decomposer"] = _jsonable(merged, "decomposer")
    if "rig" in fields:
        out["rig"] = _clean_rig(fields["rig"], out.get("rig") or None)
    return out


def _update_sync(char_id: str, fields: dict) -> dict:
    record = _load_record(char_id)
    out = _apply_update(record, fields)
    if out.get("status") == "ready" and fields.get("status") == "ready":
        files = out.get("files") or {}
        if files.get("psd") != PSD_FILE or not psd_path(char_id).is_file():
            raise ValidationError("A character can only be ready once its PSD is saved.")
    _save_record(out)
    return out


async def update(char_id: str, **fields: Any) -> dict:
    """Change fields of a character and return the full updated record.

    Allowed fields: ``name`` (validated), ``status`` (one of STATUSES),
    ``status_detail``, ``error``, ``error_kind`` (one of ERROR_KINDS or None),
    ``checks`` (replaced), ``decomposer`` (shallow-merged into the existing
    dict), ``rig`` (``{"merge_neck": bool}``, merged). Setting a status other
    than "failed" clears ``error`` and ``error_kind`` unless they are given in
    the same call. ``status="ready"`` requires the PSD to be saved first
    (``write_psd``). Unknown fields raise ValidationError.
    """
    _require_id(char_id)
    unknown = set(fields) - _UPDATE_FIELDS
    if unknown:
        raise ValidationError(f"Unknown character field: {min(unknown)}.")
    return await _locked(_update_sync, char_id, fields)


def _write_psd_sync(char_id: str, data: bytes) -> dict:
    record = _load_record(char_id)
    _atomic_write(psd_path(char_id), data)
    files = dict(record.get("files") or {})
    files["psd"] = PSD_FILE
    record["files"] = files
    _save_record(record)
    return record


async def write_psd(char_id: str, data: bytes) -> dict:
    """Save ``layers.psd`` (atomically) and record it; return the record.

    Refuses anything over 128 MB (PayloadTooLargeError) and anything that is
    not ``8BPS`` version 1 (ValidationError). Does not change the status.
    """
    _require_id(char_id)
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise ValidationError("The PSD must be bytes.")
    if len(data) > MAX_PSD_BYTES:
        raise PayloadTooLargeError("The layered image is larger than 128 MB.")
    if not psd_header_ok(data):
        raise ValidationError("The layered image is not a PSD file.")
    return await _locked(_write_psd_sync, char_id, bytes(data))


def _write_rig_settings_sync(char_id: str, payload: bytes) -> dict:
    record = _load_record(char_id)
    _atomic_write(rig_settings_path(char_id), payload)
    files = dict(record.get("files") or {})
    files["rig_settings"] = RIG_SETTINGS_FILE
    record["files"] = files
    _save_record(record)
    return record


async def write_rig_settings(char_id: str, obj: object) -> dict:
    """Save ``rig-settings.json`` (B8) and record it; return the record.

    ``obj`` must be a JSON object (a dict) whose UTF-8 JSON encoding is at
    most 256 KB; otherwise ValidationError / PayloadTooLargeError.
    """
    _require_id(char_id)
    if not isinstance(obj, dict):
        raise ValidationError("Rig settings must be a JSON object.")
    try:
        payload = json.dumps(obj, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValidationError("Rig settings must be plain JSON data.") from exc
    if len(payload) > MAX_RIG_SETTINGS_BYTES:
        raise PayloadTooLargeError("Rig settings are larger than 256 KB.")
    return await _locked(_write_rig_settings_sync, char_id, payload)


def _delete_rig_settings_sync(char_id: str) -> dict:
    record = _load_record(char_id)
    files = dict(record.get("files") or {})
    if files.get("rig_settings") is not None:
        # The record first: the browser applies the file only while
        # files.rig_settings names it, so a failure after this line leaves at
        # worst an unused file, never a record naming a missing one.
        files["rig_settings"] = None
        record["files"] = files
        _save_record(record)
    path = rig_settings_path(char_id)
    try:
        _retry_permission(path.unlink)
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise CharacterStoreError(
            f"Could not remove the rig settings of {char_id}: {exc}"
        ) from exc
    return record


async def delete_rig_settings(char_id: str) -> dict:
    """Remove ``rig-settings.json`` (B8) and set ``files.rig_settings`` to
    null; return the record.

    Idempotent: a character without rig settings is returned unchanged.
    Raises InvalidIdError, CharacterNotFoundError, or CharacterStoreError if
    Windows keeps the file locked past the retries.
    """
    _require_id(char_id)
    return await _locked(_delete_rig_settings_sync, char_id)


def _delete_sync(char_id: str) -> bool:
    folder = character_dir(char_id)
    if not folder.exists():
        return False
    try:
        _rmtree(folder)
    except OSError as exc:
        raise CharacterStoreError(f"Could not delete character {char_id}: {exc}") from exc
    return True


async def delete(char_id: str) -> bool:
    """Remove the character's whole directory. False if it did not exist.

    Cancelling a running decomposition is the caller's job (do it first).
    Raises CharacterStoreError if Windows keeps a file locked past the retries.
    """
    _require_id(char_id)
    return await _locked(_delete_sync, char_id)


def _recover_sync() -> list[str]:
    changed = []
    for char_id in _character_ids():
        folder = Path(CHARACTERS_DIR) / char_id
        for leftover in folder.glob(f"{_TMP_PREFIX}*"):
            try:
                leftover.unlink()
            except OSError:
                pass
        try:
            record = _load_record(char_id)
        except CharacterStoreError as exc:
            if not isinstance(exc, CharacterNotFoundError):
                logger.warning("Skipping character %s during recovery: %s", char_id, exc)
            continue
        if record.get("status") not in ACTIVE_STATUSES:
            continue
        record["status"] = "failed"
        record["error_kind"] = "interrupted"
        record["error"] = INTERRUPTED_MESSAGE
        record["status_detail"] = INTERRUPTED_MESSAGE
        _save_record(record)
        changed.append(char_id)
    return changed


async def recover_interrupted() -> list[str]:
    """At startup: mark characters left "queued" or "decomposing" as failed.

    They get ``error_kind`` "interrupted" and the detail "The server restarted
    while this character was being made." Also removes leftover temporary
    files from interrupted writes. Returns the IDs that changed.
    """
    return await _locked(_recover_sync)
