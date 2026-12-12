"""Record one real See-Through decomposition through app.decomposer (plan B3).

B3's "Done when" asks for one real decomposition through the full API, run
once and recorded. B0's probe does not count: it used gradio_client's own
file download, while ``SeeThroughDecomposer`` uses ``download_files=False``
and fetches the PSD itself (first without credentials, then with the HF token
as X-HF-Authorization after a 401/403). This script runs exactly that code
path once and writes what it saw.

LIVE, NOT BILLED BY xAI: one run on the Hugging Face Space (about 60 s of
ZeroGPU time; a free account gets about 1-2 runs a day). Do not loop it.

Usage
-----
    ./venv/Scripts/python.exe scripts/record_b3_run.py
    ./venv/Scripts/python.exe scripts/record_b3_run.py --image path/to/portrait.png

The image defaults to ``tests/fixtures/local/character_source.*``. The record
goes to ``tests/fixtures/seethrough/b3_run.json`` (``--out`` to change it):
the duration, the status texts, the raw ``result[0]`` FileData, every PSD
download request (URL, HTTP status, which credential header was sent), the
PSD size and header check, and the error if the run failed. The PSD itself
goes to ``tests/fixtures/local/b3_run.psd`` (git-ignored).

Secrets: ``HF_TOKEN`` is read from ``.env`` by python-dotenv and passed to the
decomposer only; it is never printed or written (the record keeps only
whether a credential header was present).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from dotenv import load_dotenv

from app import decomposer as dec
from app.character_store import psd_header_ok

FIXTURES_LOCAL = REPO_ROOT / "tests" / "fixtures" / "local"
DEFAULT_OUT = REPO_ROOT / "tests" / "fixtures" / "seethrough" / "b3_run.json"
DEFAULT_PSD_OUT = FIXTURES_LOCAL / "b3_run.psd"
SOURCE_NAMES = ("character_source.png", "character_source.jpg",
                "character_source.jpeg", "character_source.webp")


class RecordingTransport(httpx.BaseTransport):
    """Delegates to ``inner`` and records each request without its headers."""

    def __init__(self, inner: httpx.BaseTransport):
        self.inner = inner
        self.requests: list[dict[str, Any]] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        entry: dict[str, Any] = {
            "url": str(request.url),
            "sent_x_hf_authorization": "x-hf-authorization" in request.headers,
            "sent_authorization": "authorization" in request.headers,
        }
        self.requests.append(entry)
        try:
            response = self.inner.handle_request(request)
        except Exception as exc:
            entry["error"] = type(exc).__name__
            raise
        entry["status"] = response.status_code
        entry["location"] = response.headers.get("location")
        return response

    def close(self) -> None:
        self.inner.close()


class RecordingJob:
    def __init__(self, job: Any, record: dict):
        self._job = job
        self._record = record

    def result(self, *args: Any, **kwargs: Any) -> Any:
        outputs = self._job.result(*args, **kwargs)
        first = outputs[0] if isinstance(outputs, (list, tuple)) and outputs else outputs
        self._record["result0"] = _jsonable(first)
        self._record["result_types"] = [type(o).__name__ for o in outputs] if isinstance(
            outputs, (list, tuple)) else type(outputs).__name__
        return outputs

    def __getattr__(self, name: str) -> Any:
        return getattr(self._job, name)


class RecordingClient:
    def __init__(self, client: Any, record: dict):
        self._client = client
        self._record = record

    def submit(self, *args: Any, **kwargs: Any) -> RecordingJob:
        return RecordingJob(self._client.submit(*args, **kwargs), self._record)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._client, name)


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return {"type": type(value).__name__, "repr": repr(value)[:300]}


def make_inner_transport() -> httpx.BaseTransport:
    return httpx.HTTPTransport()


def default_image() -> Path | None:
    for name in SOURCE_NAMES:
        if (FIXTURES_LOCAL / name).is_file():
            return FIXTURES_LOCAL / name
    return None


async def record_run(image: Path, client_factory: Any = None) -> tuple[dict, bytes | None]:
    record: dict[str, Any] = {
        "recorded_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "image": image.name,
        "status_texts": [],
    }
    factory = client_factory or dec._default_client_factory
    transport = RecordingTransport(make_inner_transport())

    def recording_factory(src: str, token: str | None) -> RecordingClient:
        record["hf_token_set"] = bool(token)
        return RecordingClient(factory(src, token), record)

    engine = dec.make_decomposer(
        "hf_space", client_factory=recording_factory, http_transport=transport
    )
    record["decomposer"] = engine.describe()
    started = time.monotonic()
    data: bytes | None = None
    try:
        data = await engine.decompose(image, record["status_texts"].append)
    except dec.DecomposeError as exc:
        record["error"] = {"kind": exc.kind, "message": exc.message, "detail": exc.detail}
    finally:
        record["duration_s"] = round(time.monotonic() - started, 1)
        record["psd_downloads"] = transport.requests
        record["token_retry_fired"] = any(r["sent_x_hf_authorization"] for r in transport.requests)
    if data is not None:
        record["psd"] = {"bytes": len(data), "header_ok": psd_header_ok(data)}
    return record, data


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--image", type=Path, default=None)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--psd-out", type=Path, default=DEFAULT_PSD_OUT)
    args = parser.parse_args(argv)

    load_dotenv(REPO_ROOT / ".env")
    image = args.image or default_image()
    if image is None or not image.is_file():
        print("No image: pass --image or put character_source.* in tests/fixtures/local/.")
        return 2

    print(f"record_b3_run: one live run on the Hugging Face Space with {image.name}.")
    record, data = asyncio.run(record_run(image))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if data is not None:
        args.psd_out.parent.mkdir(parents=True, exist_ok=True)
        args.psd_out.write_bytes(data)
    outcome = "error " + record["error"]["kind"] if "error" in record else "PSD " + str(record["psd"])
    print(f"record_b3_run: {outcome}; {record['duration_s']} s; written to {args.out}")
    return 1 if "error" in record else 0


if __name__ == "__main__":
    sys.exit(main())
