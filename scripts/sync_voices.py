"""
Reconcile static/voices.json with the xAI voice listing (plan A6).

Steps, in the order they are meant to be run:

1. ``python scripts/sync_voices.py``
   GET /v1/tts/voices and print three lists: IDs in both, IDs only in the
   file, IDs only in the API. One free GET; nothing else.

2. ``python scripts/sync_voices.py --validate --results FILE``
   LIVE AND BILLED. The listing returns only the built-in voices (probe V5),
   so a missing ID does not prove that a voice is gone. This step asks the TTS
   service itself: for every voice in the file plus every API-only voice, it
   synthesises ``--phrase`` (default "Hi.", 3 characters) through the TTS
   WebSocket exactly as the app's STT/TTS mode does
   (``/v1/tts?language=en&voice=<id>&codec=pcm&sample_rate=24000``) and
   records whether audio came back. Each voice is tried once; there are no
   retries. At $15 per million characters, 164 voices x 3 characters is about
   $0.007. Results go to FILE (JSON), together with the API listing.

3. ``python scripts/sync_voices.py --apply --results FILE``
   Rewrite static/voices.json from saved results, with no network calls:

   * keep every file voice that TTS accepted, or that could not be tested
     conclusively (timeouts, rate limits, network errors), even when the
     listing omits it;
   * remove only voices that TTS rejected;
   * add API-only voices that TTS accepted, with ``name`` and ``gender`` from
     the API and ``language: "Multilingual"``, ``base_language: null``,
     ``multilingual: true`` (the API lists every voice as multilingual; the
     existing built-ins ara, eve, leo, rex and sal use the same fields). New
     entries go right after the existing built-ins, sorted by ID.

   ``--dry-run`` prints the changes without writing.

4. ``python scripts/sync_voices.py --realtime-check VOICE [VOICE ...]``
   LIVE AND BILLED (about a second of realtime session each). Spot-check the
   realtime ``voice`` field (probe V5): for each voice, open a realtime
   session, send ``session.update`` with only that voice, check that
   ``session.updated`` echoes it and that no ``error`` arrives, then close.

The API key is read from .env through python-dotenv (via app/xai_client.py)
and is never printed.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import binascii
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx
import websockets
from websockets.exceptions import ConnectionClosed, InvalidStatus

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# Imported after the sys.path change above, which makes the app package importable.
from app import xai_client

VOICES_FILE = REPO_ROOT / "static" / "voices.json"
TTS_VOICES_URL = f"{xai_client.XAI_API_BASE}/tts/voices"
TTS_LANGUAGE = "en"  # the app's STT/TTS mode always synthesises with language=en
DEFAULT_PHRASE = "Hi."
TTS_PRICE_PER_CHAR_USD = 15.0 / 1_000_000

ACCEPTED = "accepted"
REJECTED = "rejected"
INCONCLUSIVE = "inconclusive"

# HTTP statuses on the WebSocket handshake that mean "this voice/request is
# invalid", as opposed to auth, rate-limit or server trouble.
REJECT_STATUSES = {400, 404, 422}
# Error texts that point at load or transport problems rather than the voice.
TRANSIENT_MARKERS = ("rate limit", "too many", "quota", "timeout", "timed out",
                     "unavailable", "overloaded", "internal")


# ─── Catalog ───────────────────────────────────────────────────────────


def load_catalog(path: Path = VOICES_FILE) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def dump_catalog(catalog: dict) -> bytes:
    """Same layout as the checked-in file: 2-space indent, CRLF, trailing newline."""
    text = json.dumps(catalog, indent=2, ensure_ascii=False) + "\n"
    return text.replace("\n", "\r\n").encode("utf-8")


def fetch_api_voices() -> list[dict]:
    """GET /v1/tts/voices -> [{voice_id, name, language, gender}, ...]."""
    if not xai_client.XAI_API_KEY:
        raise SystemExit("XAI_API_KEY is not set in .env")
    response = httpx.get(
        TTS_VOICES_URL,
        headers={"Authorization": f"Bearer {xai_client.XAI_API_KEY}"},
        timeout=30.0,
    )
    response.raise_for_status()
    voices = response.json().get("voices")
    if not isinstance(voices, list):
        raise SystemExit(f"unexpected /v1/tts/voices body: keys {sorted(response.json())}")
    return voices


def diff_ids(file_voices: list[dict], api_voices: list[dict]) -> tuple[list[str], list[str], list[str]]:
    """(in both, only in the file, only in the API), each in source order."""
    file_ids = [str(v["id"]) for v in file_voices]
    api_ids = [str(v["voice_id"]) for v in api_voices]
    file_set, api_set = set(file_ids), set(api_ids)
    both = [i for i in file_ids if i in api_set]
    only_file = [i for i in file_ids if i not in api_set]
    only_api = [i for i in api_ids if i not in file_set]
    return both, only_file, only_api


def print_lists(file_voices: list[dict], api_voices: list[dict]) -> None:
    both, only_file, only_api = diff_ids(file_voices, api_voices)
    by_file = {str(v["id"]): v for v in file_voices}
    by_api = {str(v["voice_id"]): v for v in api_voices}
    print(f"voices.json: {len(file_voices)} voices; GET /v1/tts/voices: {len(api_voices)} voices")
    print(f"\nIN BOTH ({len(both)}): {', '.join(both)}")
    print(f"\nONLY IN THE FILE ({len(only_file)}):")
    for voice_id in only_file:
        v = by_file[voice_id]
        print(f"  {voice_id:<14} {v.get('name', '')!s:<14} {v.get('gender', '')!s:<7} {v.get('language', '')}")
    print(f"\nONLY IN THE API ({len(only_api)}):")
    for voice_id in only_api:
        v = by_api[voice_id]
        print(f"  {voice_id:<14} {v.get('name', '')!s:<14} {v.get('gender', '')!s:<7} {v.get('language', '')}")


# ─── TTS validation (billed) ──────────────────────────────────────────


def classify(outcome: dict) -> str:
    """accepted / rejected / inconclusive for one recorded TTS attempt."""
    kind = outcome.get("kind")
    if kind == "audio":
        return ACCEPTED
    if kind == "http_status":
        return REJECTED if outcome.get("http_status") in REJECT_STATUSES else INCONCLUSIVE
    if kind in ("error_event", "closed"):
        text = str(outcome.get("message") or outcome.get("reason") or "").lower()
        if any(marker in text for marker in TRANSIENT_MARKERS):
            return INCONCLUSIVE
        if kind == "closed" and outcome.get("code") in (1000, 1001, 1006, 1011, 1012, 1013):
            return INCONCLUSIVE  # normal close, going away, abnormal, server error, restart, try again
        return REJECTED
    return INCONCLUSIVE  # timeout, network error, anything unexpected


def _b64_len(value: str) -> int:
    try:
        return len(base64.b64decode(value, validate=False))
    except (binascii.Error, ValueError):
        return 0


async def tts_attempt(voice_id: str, phrase: str, timeout: float) -> dict:
    """Synthesise ``phrase`` with ``voice_id`` once. Returns a JSON-safe outcome."""
    url = (
        f"{xai_client.GROK_TTS_WS_URL}?language={TTS_LANGUAGE}"
        f"&voice={voice_id}&codec=pcm&sample_rate=24000"
    )
    headers = {"Authorization": f"Bearer {xai_client.XAI_API_KEY}"}
    started = time.monotonic()
    audio_bytes = 0
    first_audio_s = None
    try:
        async with asyncio.timeout(timeout):
            async with websockets.connect(
                url, additional_headers=headers, open_timeout=timeout, close_timeout=2
            ) as ws:
                await ws.send(json.dumps({"type": "text.delta", "delta": phrase}))
                await ws.send(json.dumps({"type": "text.done"}))
                async for raw in ws:
                    if isinstance(raw, bytes):
                        audio_bytes += len(raw)
                        continue
                    event = json.loads(raw)
                    event_type = event.get("type")
                    if event_type == "audio.delta":
                        size = _b64_len(str(event.get("delta") or ""))
                        if size and first_audio_s is None:
                            first_audio_s = round(time.monotonic() - started, 3)
                        audio_bytes += size
                    elif event_type == "audio.done":
                        if audio_bytes > 0:
                            return {"kind": "audio", "audio_bytes": audio_bytes,
                                    "first_audio_s": first_audio_s}
                        return {"kind": "error_event", "message": "audio.done with no audio"}
                    elif event_type == "error":
                        return {"kind": "error_event",
                                "message": str(event.get("message") or event.get("error") or event)[:300],
                                "audio_bytes": audio_bytes}
                return {"kind": "closed", "code": ws.close_code, "reason": str(ws.close_reason or "")[:300],
                        "audio_bytes": audio_bytes}
    except InvalidStatus as e:
        body = e.response.body or b""
        return {"kind": "http_status", "http_status": e.response.status_code,
                "message": body.decode("utf-8", "replace")[:300]}
    except ConnectionClosed as e:
        rcvd = e.rcvd
        return {"kind": "closed", "code": rcvd.code if rcvd else None,
                "reason": (rcvd.reason if rcvd else "")[:300], "audio_bytes": audio_bytes}
    except TimeoutError:
        return {"kind": "timeout", "after_s": timeout, "audio_bytes": audio_bytes}
    except Exception as e:  # noqa: BLE001 - record any failure as inconclusive
        return {"kind": "exception", "message": f"{type(e).__name__}: {e}"[:300]}


async def validate(voice_ids: list[str], phrase: str, concurrency: int, timeout: float) -> dict[str, dict]:
    semaphore = asyncio.Semaphore(concurrency)
    results: dict[str, dict] = {}
    done = 0

    async def one(voice_id: str):
        nonlocal done
        async with semaphore:
            outcome = await tts_attempt(voice_id, phrase, timeout)
        outcome["status"] = classify(outcome)
        results[voice_id] = outcome
        done += 1
        detail = outcome.get("message") or outcome.get("reason") or ""
        print(f"  [{done:3d}/{len(voice_ids)}] {voice_id:<14} {outcome['status']:<12} "
              f"{outcome['kind']}{(' ' + str(detail)[:120]) if detail else ''}", flush=True)

    await asyncio.gather(*(one(v) for v in voice_ids))
    return {v: results[v] for v in voice_ids}


# ─── Apply ─────────────────────────────────────────────────────────────


def builtin_entry(api_voice: dict) -> dict:
    return {
        "id": str(api_voice["voice_id"]),
        "name": str(api_voice.get("name") or api_voice["voice_id"]),
        "gender": str(api_voice.get("gender") or ""),
        "language": "Multilingual",
        "base_language": None,
        "multilingual": True,
    }


def plan_catalog(catalog: dict, results: dict[str, dict], api_voices: list[dict]) -> tuple[dict, dict]:
    """New catalog plus a change report. Pure."""
    voices = list(catalog.get("voices", []))
    status = {voice_id: r.get("status") for voice_id, r in results.items()}

    kept, removed, untested = [], [], []
    for v in voices:
        voice_id = str(v["id"])
        s = status.get(voice_id)
        if s == REJECTED:
            removed.append(voice_id)
            continue
        if s != ACCEPTED:
            untested.append(voice_id)
        kept.append(v)

    file_ids = {str(v["id"]) for v in voices}
    added_entries, skipped_api = [], []
    for api_voice in api_voices:
        voice_id = str(api_voice["voice_id"])
        if voice_id in file_ids:
            continue
        if status.get(voice_id) == ACCEPTED:
            added_entries.append(builtin_entry(api_voice))
        else:
            skipped_api.append(voice_id)
    added_entries.sort(key=lambda e: e["id"])

    # Insert after the leading block of built-in (multilingual) entries.
    insert_at = 0
    while insert_at < len(kept) and kept[insert_at].get("multilingual") is True:
        insert_at += 1
    new_voices = kept[:insert_at] + added_entries + kept[insert_at:]

    new_catalog = dict(catalog)
    new_catalog["voices"] = new_voices
    report = {
        "before": len(voices),
        "after": len(new_voices),
        "removed": removed,
        "added": [e["id"] for e in added_entries],
        "kept_untested": untested,
        "api_only_not_added": skipped_api,
    }
    return new_catalog, report


# ─── Realtime spot-check (billed) ──────────────────────────────────────


async def realtime_check(voice_id: str, timeout: float) -> dict:
    headers = {"Authorization": f"Bearer {xai_client.XAI_API_KEY}"}
    record: dict = {"voice": voice_id, "events": []}
    started = time.monotonic()
    try:
        async with asyncio.timeout(timeout):
            async with websockets.connect(
                xai_client.GROK_REALTIME_URL, additional_headers=headers, close_timeout=2
            ) as ws:
                sent_update = False
                async for raw in ws:
                    if isinstance(raw, bytes):
                        continue
                    event = json.loads(raw)
                    event_type = event.get("type")
                    record["events"].append(event_type)
                    if event_type in ("session.created", "conversation.created") and not sent_update:
                        await ws.send(json.dumps({"type": "session.update", "session": {"voice": voice_id}}))
                        sent_update = True
                    elif event_type == "session.updated":
                        session = event.get("session") or {}
                        output = ((session.get("audio") or {}).get("output") or {})
                        record["echo_voice"] = session.get("voice")
                        record["echo_output_voice"] = output.get("voice")
                        # Give a late error a moment to arrive, then close.
                        try:
                            async with asyncio.timeout(1.0):
                                async for late in ws:
                                    if isinstance(late, str):
                                        late_event = json.loads(late)
                                        record["events"].append(late_event.get("type"))
                                        if late_event.get("type") == "error":
                                            record["error"] = late_event.get("error")
                                            break
                        except TimeoutError:
                            pass
                        break
                    elif event_type == "error":
                        record["error"] = event.get("error")
                        break
    except TimeoutError:
        record["timeout"] = True
    except Exception as e:  # noqa: BLE001 - report any failure
        record["exception"] = f"{type(e).__name__}: {e}"[:300]
    record["seconds"] = round(time.monotonic() - started, 3)
    echoed = str(record.get("echo_voice") or "").lower() == voice_id.lower()
    record["ok"] = echoed and "error" not in record and "exception" not in record
    return record


# ─── Main ──────────────────────────────────────────────────────────────


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--validate", action="store_true",
                        help="LIVE, BILLED: synthesise --phrase for every file voice and API-only voice")
    parser.add_argument("--apply", action="store_true",
                        help="rewrite static/voices.json from --results (no network)")
    parser.add_argument("--dry-run", action="store_true", help="with --apply: print changes, do not write")
    parser.add_argument("--results", default="",
                        help="validation results JSON: written by --validate, read by --apply")
    parser.add_argument("--phrase", default=DEFAULT_PHRASE, help=f"text to synthesise (default {DEFAULT_PHRASE!r})")
    parser.add_argument("--concurrency", type=int, default=4, help="parallel TTS connections (default 4)")
    parser.add_argument("--timeout", type=float, default=20.0, help="seconds per voice (default 20)")
    parser.add_argument("--realtime-check", nargs="+", metavar="VOICE", default=[],
                        help="LIVE, BILLED: check the realtime voice field for these IDs")
    args = parser.parse_args(argv)

    if args.apply:
        if not args.results:
            parser.error("--apply needs --results FILE from a --validate run")
        saved = json.loads(Path(args.results).read_text(encoding="utf-8"))
        catalog = load_catalog()
        new_catalog, report = plan_catalog(catalog, saved["voices"], saved["api_voices"])
        print(json.dumps(report, indent=2))
        if args.dry_run:
            print("dry run: static/voices.json not written")
        else:
            VOICES_FILE.write_bytes(dump_catalog(new_catalog))
            print(f"wrote {VOICES_FILE} ({report['before']} -> {report['after']} voices)")
        return 0

    if args.realtime_check:
        if not xai_client.XAI_API_KEY:
            raise SystemExit("XAI_API_KEY is not set in .env")
        print(f"LIVE: {len(args.realtime_check)} short realtime session(s) on {xai_client.VOICE_MODEL}")
        failed = 0
        for voice_id in args.realtime_check:
            record = asyncio.run(realtime_check(voice_id, args.timeout))
            failed += not record["ok"]
            print(f"{'PASS' if record['ok'] else 'FAIL'} realtime voice {voice_id!r}: "
                  f"session.updated voice={record.get('echo_voice')!r} "
                  f"audio.output.voice={record.get('echo_output_voice')!r} "
                  f"error={record.get('error')!r} events={record['events']} {record['seconds']} s"
                  + (f" exception={record['exception']}" if "exception" in record else "")
                  + (" TIMEOUT" if record.get("timeout") else ""))
        return 1 if failed else 0

    catalog = load_catalog()
    file_voices = catalog.get("voices", [])
    api_voices = fetch_api_voices()
    print_lists(file_voices, api_voices)

    if not args.validate:
        return 0

    _both, _only_file, only_api = diff_ids(file_voices, api_voices)
    voice_ids = [str(v["id"]) for v in file_voices] + only_api
    chars = len(args.phrase) * len(voice_ids)
    print(f"\nLIVE: validating {len(voice_ids)} voices through the TTS WebSocket "
          f"(phrase {args.phrase!r}, language={TTS_LANGUAGE}, {chars} characters, "
          f"about ${chars * TTS_PRICE_PER_CHAR_USD:.4f}); one attempt each, no retries", flush=True)
    results = asyncio.run(validate(voice_ids, args.phrase, args.concurrency, args.timeout))

    counts: dict[str, int] = {}
    for r in results.values():
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    print(f"\nSUMMARY: {counts}")
    for status in (REJECTED, INCONCLUSIVE):
        ids = [v for v, r in results.items() if r["status"] == status]
        print(f"{status.upper()} ({len(ids)}): {', '.join(ids) if ids else 'none'}")

    if args.results:
        out = {
            "recorded_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "phrase": args.phrase,
            "language": TTS_LANGUAGE,
            "voices": results,
            "api_voices": api_voices,
        }
        Path(args.results).write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"results written to {args.results}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
