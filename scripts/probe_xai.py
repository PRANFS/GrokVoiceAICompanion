#!/usr/bin/env python
"""Live xAI API probe (Path B plan, section 3, work package A0).

Resolves the PROBE items R1-R5 and V1-V5 of plan section 2 by calling the live
xAI API and recording what comes back.

THIS SCRIPT MAKES REAL, BILLED CALLS (roughly $0.10-0.20 for a full run).
Run it once; rerun only a failing step:

    ./venv/Scripts/python.exe scripts/probe_xai.py              # all steps
    ./venv/Scripts/python.exe scripts/probe_xai.py --steps 7    # one step

Steps:
  1  GET /v1/language-models, /v1/image-generation-models, /v1/models
  2  POST /v1/responses on grok-4.6 (effort low, system + user, temperature),
     then the same with store=false                           -> R1 R2 R3 R4
  3  the same call on grok-4.3 with effort none               -> latency baseline
  4  POST /v1/responses with an input_image data URL          -> R5
  5  POST /v1/images/generations on grok-imagine-image-2.0    -> image shape
  6  TTS WebSocket, two utterances on one connection          -> speech fixtures
  7  realtime WebSocket on grok-voice-3.0                     -> V1 V2 V3 V4
  8  GET /v1/tts/voices, diff against static/voices.json      -> V5 / A6

Outputs:
  scripts/probe_results.json      top-level key "xai" only (read-modify-write;
                                  other keys, e.g. "seethrough", are preserved)
  tests/fixtures/xai/*.json       sanitized, committable fixtures
  tests/fixtures/local/*          speech PCM + JPEG (git-ignored)

The API key is loaded from .env through python-dotenv and is never printed or
written. Base64 audio/image payloads are replaced with "<base64 N chars>",
encrypted reasoning with "<encrypted N chars>", and the saved personality
instructions with "<instructions N chars>". No call is retried automatically.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import io
import json
import os
import re
import sys
import time
from array import array
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import websockets
from dotenv import load_dotenv
from PIL import Image, ImageDraw

# ---------------------------------------------------------------------------
# Paths and constants
# ---------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parent.parent
RESULTS_PATH = ROOT / "scripts" / "probe_results.json"
FIXTURES_XAI = ROOT / "tests" / "fixtures" / "xai"
FIXTURES_LOCAL = ROOT / "tests" / "fixtures" / "local"
SETTINGS_PATH = ROOT / "personality_settings.json"
VOICES_PATH = ROOT / "static" / "voices.json"

SPEECH_NORMAL_PCM = FIXTURES_LOCAL / "speech_normal.pcm"
SPEECH_VISION_PCM = FIXTURES_LOCAL / "speech_vision.pcm"
VISION_JPG = FIXTURES_LOCAL / "vision.jpg"

API_BASE = "https://api.x.ai/v1"
REALTIME_URL = "wss://api.x.ai/v1/realtime?model=grok-voice-3.0"
TTS_WS_URL = "wss://api.x.ai/v1/tts"

CHAT_MODEL = "grok-4.6"
BASELINE_MODEL = "grok-4.3"
IMAGE_MODEL = "grok-imagine-image-2.0"
VOICE_MODEL = "grok-voice-3.0"

# Step 3 latency baseline prompt (also step 2's first run, 2026-12-10). On
# grok-4.6 that run showed the model receiving this instruction but rejecting it
# as a "prompt injection", for both the system item and the instructions field,
# so step 2 now tests R2 with a topic-analyzer style JSON instruction, which is
# what app/main.py:analyze_topic_change actually depends on.
SYSTEM_PROMPT = "Always answer in exactly three words, all uppercase."
USER_PROMPT = "What colour is the sky on a clear day?"

R2_SYSTEM_PROMPT = (
    "You are a topic analyzer. Given a new message, describe its topic and mood.\n\n"
    "Respond in JSON format only:\n"
    '{"topic": "brief description of the topic, under 10 words", "mood": "one word"}'
)
R2_USER_PROMPT = "New message: I love walking on the beach at sunset with you."

VISION_SYSTEM_PROMPT = "You describe images. Answer in one short sentence."
VISION_USER_PROMPT = "What is in this image?"

IMAGE_PROMPT = "a calm beach at sunset, anime background art"

TTS_PHRASE_NORMAL = "Tell me a short joke about cats."
TTS_PHRASE_VISION = "Look at this, what am I holding?"

REALTIME_TEXT_TURN = "Say hello in one short sentence."

PCM_RATE = 24000
PCM_CHUNK_BYTES = PCM_RATE * 2 // 10  # 100 ms of 24 kHz mono PCM16

TRANSCRIPTION_COMPLETED = "conversation.item.input_audio_transcription.completed"

# Copied from app/main.py (LANGUAGE_CONFIG + build_language_instruction) so the
# probe sends exactly what GrokRelay.send_session_update sends today, without
# importing app.main (which would load Moonshine and the FastAPI app).
LANGUAGE_CONFIG = {
    'en': {'name': 'English', 'native': '', 'script': ''},
    'ja': {'name': 'Japanese', 'native': 'Japanese', 'script': '日本語', 'extras': ', honorifics'},
    'ko': {'name': 'Korean', 'native': 'Korean', 'script': '한국어'},
    'zh': {'name': 'Chinese', 'native': 'Chinese', 'script': '中文/普通话'},
    'es': {'name': 'Spanish', 'native': 'Spanish', 'script': 'Español'},
    'fr': {'name': 'French', 'native': 'French', 'script': 'Français', 'expression': 'romantic'},
    'de': {'name': 'German', 'native': 'German', 'script': 'Deutsch'},
    'ar': {'name': 'Arabic', 'native': 'Arabic', 'script': 'العربية'},
    'bn': {'name': 'Bangla', 'native': 'Bangla', 'script': 'বাংলা'},
    'ca': {'name': 'Catalan', 'native': 'Catalan', 'script': 'Català'},
    'da': {'name': 'Danish', 'native': 'Danish', 'script': 'Dansk'},
    'nl': {'name': 'Dutch', 'native': 'Dutch', 'script': 'Nederlands'},
    'fi': {'name': 'Finnish', 'native': 'Finnish', 'script': 'Suomi'},
    'hi': {'name': 'Hindi', 'native': 'Hindi', 'script': 'हिन्दी'},
    'hu': {'name': 'Hungarian', 'native': 'Hungarian', 'script': 'Magyar'},
    'id': {'name': 'Indonesian', 'native': 'Indonesian', 'script': 'Bahasa Indonesia'},
    'it': {'name': 'Italian', 'native': 'Italian', 'script': 'Italiano'},
    'pl': {'name': 'Polish', 'native': 'Polish', 'script': 'Polski'},
    'pt': {'name': 'Portuguese', 'native': 'Portuguese', 'script': 'Português'},
    'ru': {'name': 'Russian', 'native': 'Russian', 'script': 'Русский'},
    'sv': {'name': 'Swedish', 'native': 'Swedish', 'script': 'Svenska'},
    'th': {'name': 'Thai', 'native': 'Thai', 'script': 'ไทย'},
    'tr': {'name': 'Turkish', 'native': 'Turkish', 'script': 'Türkçe'},
    'vi': {'name': 'Vietnamese', 'native': 'Vietnamese', 'script': 'Tiếng Việt'},
}


def build_language_instruction(lang_code: str) -> str:
    """Copy of app.main.build_language_instruction."""
    config = LANGUAGE_CONFIG.get(lang_code)
    if not config or not config.get('native'):
        return ''

    extras = config.get('extras', '')
    expression = config.get('expression', 'affectionate')

    return (
        f"\n\nIMPORTANT LANGUAGE INSTRUCTION: You MUST speak and respond ONLY in "
        f"{config['native']} ({config['script']}). "
        f"Use natural {config['native']} speech patterns{extras} and {expression} expressions. "
        f"Do NOT use any English in your spoken responses."
    )


def build_session_update(instructions: str, voice: str, *, add_transcription: bool = False) -> dict:
    """Copy of the payload GrokRelay.send_session_update builds today (app/main.py ~749-800).

    add_transcription=True adds audio.input.transcription = {"model": "grok-transcribe"}
    for the V2 fallback session; everything else is unchanged.
    """
    session_update = {
        "type": "session.update",
        "session": {
            "instructions": instructions,
            "voice": voice.lower(),
            "turn_detection": {
                "type": "server_vad",
                "threshold": 0.2,
                "prefix_padding_ms": 300,
                "silence_duration_ms": 500
            },
            "audio": {
                "input": {
                    "format": {
                        "type": "audio/pcm",
                        "rate": 24000
                    }
                },
                "output": {
                    "format": {
                        "type": "audio/pcm",
                        "rate": 24000
                    }
                }
            },
            "tools": [
                {
                    "type": "web_search"
                },
                {
                    "type": "x_search"
                }
            ]
        }
    }
    if add_transcription:
        session_update["session"]["audio"]["input"]["transcription"] = {"model": "grok-transcribe"}
    return session_update


# ---------------------------------------------------------------------------
# Sanitizing
# ---------------------------------------------------------------------------

_B64_RE = re.compile(r"^[A-Za-z0-9+/_\-\r\n]+={0,2}$")


def _looks_like_base64(value: str) -> bool:
    return len(value) >= 200 and _B64_RE.match(value) is not None


class Sanitizer:
    """Recursively strips secrets and payloads from JSON-like data."""

    def __init__(self, api_key: str, persona: str):
        self.api_key = api_key or ""
        persona = persona or ""
        # A distinctive prefix of the owner's instructions; any string containing
        # it is replaced. Short personas are matched whole.
        self.persona_probe = persona[:60] if len(persona) >= 20 else persona

    def __call__(self, obj: Any, *, redact_instructions_key: bool = False) -> Any:
        return self._walk(obj, None, None, redact_instructions_key)

    def _walk(self, obj: Any, key: str | None, parent_type: str | None, redact_instr: bool) -> Any:
        if isinstance(obj, dict):
            own_type = obj.get("type") if isinstance(obj.get("type"), str) else parent_type
            return {k: self._walk(v, k, own_type, redact_instr) for k, v in obj.items()}
        if isinstance(obj, list):
            return [self._walk(v, key, parent_type, redact_instr) for v in obj]
        if isinstance(obj, str):
            return self._string(obj, key, parent_type, redact_instr)
        return obj

    def _string(self, value: str, key: str | None, parent_type: str | None, redact_instr: bool) -> str:
        if self.api_key and self.api_key in value:
            value = value.replace(self.api_key, "<redacted-key>")
        if key == "encrypted_content":
            return f"<encrypted {len(value)} chars>"
        if key in ("audio", "b64_json"):
            return f"<base64 {len(value)} chars>"
        if key == "delta" and parent_type and "audio" in parent_type and "transcript" not in parent_type:
            return f"<base64 {len(value)} chars>"
        if value.startswith("data:") and ";base64," in value:
            return f"<base64 {len(value)} chars>"
        if _looks_like_base64(value):
            return f"<base64 {len(value)} chars>"
        if self.persona_probe and self.persona_probe in value:
            return f"<instructions {len(value)} chars>"
        if redact_instr and key == "instructions":
            return f"<instructions {len(value)} chars>"
        return value


def redact_assistant_text(obj: Any, event_type: str = "") -> Any:
    """Replace the assistant's spoken text in a realtime event with a placeholder.

    The replies are in the owner's private persona, so the committed fixture keeps
    only their length. User items and input-audio transcription events are kept.
    """
    if isinstance(obj, dict):
        etype = obj.get("type") if isinstance(obj.get("type"), str) and not event_type else event_type
        if etype.startswith("conversation.item.input_audio_transcription") or obj.get("role") == "user":
            return obj
        out = {}
        for k, v in obj.items():
            if isinstance(v, str) and v and (
                k == "transcript"
                or (k == "delta" and etype == "response.output_audio_transcript.delta")
                or (k == "text" and obj.get("type") in ("output_text", "text"))
            ):
                out[k] = f"<assistant transcript {len(v)} chars>"
            else:
                out[k] = redact_assistant_text(v, etype)
        return out
    if isinstance(obj, list):
        return [redact_assistant_text(v, event_type) for v in obj]
    return obj


def check_clean(text: str, api_key: str) -> list[str]:
    """Return problems found in serialized output (empty list = clean)."""
    problems = []
    if api_key and api_key in text:
        problems.append("api key present")
    if re.search(r"[A-Za-z0-9+/]{400,}", text):
        problems.append("long base64-like run present")
    return problems


# ---------------------------------------------------------------------------
# Results file and fixtures
# ---------------------------------------------------------------------------

def read_results_file() -> dict:
    if not RESULTS_PATH.exists():
        return {}
    last_error = None
    for _ in range(10):
        try:
            return json.loads(RESULTS_PATH.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, PermissionError) as e:  # concurrent writer
            last_error = e
            time.sleep(0.2)
    raise RuntimeError(f"cannot read {RESULTS_PATH.name}: {last_error}")


def write_xai_results(update: dict, api_key: str) -> None:
    """Read-modify-write of ONLY the top-level "xai" key, atomically."""
    data = read_results_file()  # re-read just before writing
    xai = data.get("xai") if isinstance(data.get("xai"), dict) else {}
    xai.update(update)
    xai["updated_at"] = datetime.now(UTC).isoformat(timespec="seconds")
    data["xai"] = xai
    text = json.dumps(data, indent=2, ensure_ascii=False)
    problems = check_clean(json.dumps(xai, ensure_ascii=False), api_key)
    if problems:
        raise RuntimeError(f"refusing to write results: {problems}")
    RESULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = RESULTS_PATH.with_name(f"probe_results.json.xai-{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    for attempt in range(10):
        try:
            os.replace(tmp, RESULTS_PATH)
            return
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(0.2)


def write_fixture(name: str, obj: Any, api_key: str) -> dict:
    FIXTURES_XAI.mkdir(parents=True, exist_ok=True)
    path = FIXTURES_XAI / name
    text = json.dumps(obj, indent=2, ensure_ascii=False) + "\n"
    problems = check_clean(text, api_key)
    if problems:
        raise RuntimeError(f"refusing to write fixture {name}: {problems}")
    path.write_text(text, encoding="utf-8")
    return {"path": str(path.relative_to(ROOT)).replace("\\", "/"), "bytes": path.stat().st_size}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def make_probe_jpeg() -> bytes:
    """A 320x240 JPEG of a red apple with a brown stem and a green leaf on white."""
    img = Image.new("RGB", (320, 240), (255, 255, 255))
    d = ImageDraw.Draw(img)
    red = (205, 25, 35)
    d.ellipse((92, 78, 172, 200), fill=red)       # left lobe
    d.ellipse((148, 78, 228, 200), fill=red)      # right lobe
    d.ellipse((110, 100, 210, 212), fill=red)     # body / bottom
    d.ellipse((122, 100, 142, 135), fill=(240, 130, 130))  # highlight
    d.rectangle((156, 48, 164, 92), fill=(110, 65, 25))    # stem
    d.polygon([(164, 70), (190, 50), (222, 48), (200, 68), (172, 78)], fill=(40, 150, 45))  # leaf
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def image_format_from_magic(data: bytes) -> str:
    if data[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    return f"unknown (first bytes {data[:12].hex()})"


def pcm_stats(pcm: bytes) -> dict:
    usable = len(pcm) - (len(pcm) % 2)
    samples = array("h")
    samples.frombytes(pcm[:usable])
    if sys.byteorder != "little":
        samples.byteswap()
    n = len(samples)
    if n == 0:
        return {"bytes": len(pcm), "samples": 0, "seconds": 0.0, "peak": 0, "rms": 0.0}
    peak = max(abs(s) for s in samples)
    rms = (sum(s * s for s in samples) / n) ** 0.5
    return {
        "bytes": len(pcm),
        "samples": n,
        "seconds": round(n / PCM_RATE, 3),
        "peak": peak,
        "rms": round(rms, 1),
    }


def extract_output_text(response_json: dict) -> str:
    """Concatenate every output_text part of every message item (plan R1 rule)."""
    parts = []
    for item in response_json.get("output") or []:
        if not isinstance(item, dict) or item.get("type") != "message":
            continue
        for part in item.get("content") or []:
            if isinstance(part, dict) and part.get("type") == "output_text":
                parts.append(str(part.get("text", "")))
    return "".join(parts)


def describe_response(js: dict) -> dict:
    """Structural summary of a /v1/responses body (no payloads)."""
    items = []
    for i, item in enumerate(js.get("output") or []):
        if not isinstance(item, dict):
            items.append({"index": i, "python_type": type(item).__name__})
            continue
        entry: dict[str, Any] = {"index": i, "type": item.get("type"), "keys": sorted(item.keys())}
        if item.get("type") == "message":
            content = item.get("content") or []
            entry["role"] = item.get("role")
            entry["content_part_types"] = [p.get("type") for p in content if isinstance(p, dict)]
            entry["content_part_keys"] = [sorted(p.keys()) for p in content if isinstance(p, dict)]
        elif item.get("type") == "reasoning":
            enc = item.get("encrypted_content")
            entry["encrypted_content_chars"] = len(enc) if isinstance(enc, str) else None
            entry["summary"] = item.get("summary")
        items.append(entry)
    echo_keys = ("model", "status", "temperature", "store", "reasoning", "instructions",
                 "max_output_tokens", "top_p", "text", "truncation", "previous_response_id")
    return {
        "top_level_keys": sorted(js.keys()),
        "output_items": items,
        "has_top_level_output_text": "output_text" in js,
        "echo": {k: js.get(k) for k in echo_keys if k in js},
        "usage": js.get("usage"),
    }


def follows_three_uppercase_words(text: str) -> bool:
    words = re.findall(r"[A-Za-z']+", text)
    return len(words) == 3 and all(w == w.upper() for w in words)


def follows_json_topic_format(text: str) -> bool:
    """True if the reply is a JSON object with "topic" and "mood" (fences tolerated)."""
    body = text.strip()
    if "```" in body:
        body = body.split("```")[1]
        body = body.removeprefix("json")
    try:
        obj = json.loads(body.strip())
    except ValueError:
        return False
    return isinstance(obj, dict) and "topic" in obj and "mood" in obj


def error_text(body: Any) -> str:
    if isinstance(body, (dict, list)):
        return json.dumps(body, ensure_ascii=False)
    return str(body)


def short(text: str, n: int = 160) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 3] + "..."


class Ctx:
    def __init__(self, api_key: str):
        self.api_key = api_key
        settings = {}
        if SETTINGS_PATH.exists():
            settings = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        self.voice = str(settings.get("voice") or "eve").lower()
        self.language = settings.get("language") or "en"
        if self.language not in LANGUAGE_CONFIG:
            self.language = "en"
        self.persona = str(settings.get("instructions") or "")
        self.sanitize = Sanitizer(api_key, self.persona)
        existing = read_results_file().get("xai")
        self.results: dict = existing if isinstance(existing, dict) else {}
        self.stop_required = False
        self.stop_reason = ""

    @property
    def auth_headers(self) -> dict:
        return {"Authorization": f"Bearer {self.api_key}"}

    def http(self, timeout: float = 60.0) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=API_BASE, headers=self.auth_headers, timeout=timeout)

    def placeholder(self, text: str) -> str:
        return f"<instructions {len(text)} chars>"


async def timed_post(client: httpx.AsyncClient, path: str, body: dict) -> tuple[int, Any, float]:
    t0 = time.perf_counter()
    resp = await client.post(path, json=body)
    latency = time.perf_counter() - t0
    try:
        payload = resp.json()
    except ValueError:
        payload = resp.text
    return resp.status_code, payload, latency


async def timed_get(client: httpx.AsyncClient, path: str) -> tuple[int, Any, float]:
    t0 = time.perf_counter()
    resp = await client.get(path)
    latency = time.perf_counter() - t0
    try:
        payload = resp.json()
    except ValueError:
        payload = resp.text
    return resp.status_code, payload, latency


# ---------------------------------------------------------------------------
# Step 1: models
# ---------------------------------------------------------------------------

def _model_entries(payload: Any) -> list[dict]:
    if isinstance(payload, dict):
        for key in ("models", "data"):
            if isinstance(payload.get(key), list):
                return [m for m in payload[key] if isinstance(m, dict)]
    if isinstance(payload, list):
        return [m for m in payload if isinstance(m, dict)]
    return []


def _ids_and_aliases(entries: list[dict]) -> tuple[list[str], dict[str, list[str]]]:
    ids = [str(m.get("id")) for m in entries if m.get("id")]
    aliases = {str(m.get("id")): list(m.get("aliases") or []) for m in entries if m.get("aliases")}
    return ids, aliases


async def step1(ctx: Ctx) -> tuple[bool, str, dict]:
    out: dict[str, Any] = {}
    async with ctx.http(30.0) as c:
        for label, path in (("language_models", "/language-models"),
                            ("image_generation_models", "/image-generation-models"),
                            ("models", "/models")):
            status, payload, _latency = await timed_get(c, path)
            entries = _model_entries(payload)
            ids, aliases = _ids_and_aliases(entries)
            out[label] = {
                "status": status,
                "ids": ids,
                "aliases": aliases,
                "entry_fields": sorted({k for m in entries for k in m}),
                "sample_entry": ctx.sanitize(entries[0]) if entries else None,
                "error": ctx.sanitize(payload) if status != 200 else None,
            }

    def available(name: str, *labels: str) -> bool:
        for label in labels:
            info = out[label]
            if name in info["ids"]:
                return True
            if any(name in al for al in info["aliases"].values()):
                return True
        return False

    list_labels = ("language_models", "image_generation_models", "models")

    def where(name: str) -> list[str]:
        return [label for label in list_labels if available(name, label)]

    out["grok_4_6_available"] = available(CHAT_MODEL, "language_models", "models")
    out["grok_4_3_available"] = available(BASELINE_MODEL, "language_models", "models")
    out["grok_imagine_image_2_0_available"] = available(IMAGE_MODEL, "image_generation_models", "models")
    out["grok_voice_3_0_listed_in"] = where(VOICE_MODEL)
    out["voice_models_listed"] = sorted({i for label in list_labels for i in out[label]["ids"] if "voice" in i})

    ok = out["grok_4_6_available"] and out["grok_imagine_image_2_0_available"]
    if not ok:
        ctx.stop_required = True
        missing = [m for m, flag in ((CHAT_MODEL, out["grok_4_6_available"]),
                                     (IMAGE_MODEL, out["grok_imagine_image_2_0_available"])) if not flag]
        ctx.stop_reason = f"target model(s) not available to the key: {missing}"
    line = (f"grok-4.6={out['grok_4_6_available']} grok-imagine-image-2.0={out['grok_imagine_image_2_0_available']} "
            f"grok-voice-3.0 listed in={out['grok_voice_3_0_listed_in'] or 'nowhere'} "
            f"(status lm={out['language_models']['status']} img={out['image_generation_models']['status']} "
            f"models={out['models']['status']})")
    return ok, line, out


# ---------------------------------------------------------------------------
# Step 2: Responses API on grok-4.6
# ---------------------------------------------------------------------------

def _call_record(ctx: Ctx, label: str, body: dict, status: int, payload: Any, latency: float) -> dict:
    rec: dict[str, Any] = {
        "label": label,
        "request": ctx.sanitize(body),
        "status": status,
        "latency_s": round(latency, 3),
    }
    if status == 200 and isinstance(payload, dict):
        rec["reply_text"] = extract_output_text(payload)
        rec["shape"] = describe_response(payload)
        rec["response"] = ctx.sanitize(payload)
    else:
        rec["error"] = ctx.sanitize(payload)
    return rec


async def step2(ctx: Ctx) -> tuple[bool, str, dict]:
    input_items = [
        {"role": "system", "content": R2_SYSTEM_PROMPT},
        {"role": "user", "content": R2_USER_PROMPT},
    ]
    calls = []
    out: dict[str, Any] = {"system_prompt": R2_SYSTEM_PROMPT, "user_prompt": R2_USER_PROMPT,
                           "r2_check": "reply is a JSON object with topic and mood keys"}

    async with ctx.http(90.0) as c:
        body_a = {"model": CHAT_MODEL, "input": input_items, "reasoning": {"effort": "low"}, "temperature": 0.7}
        status, payload, latency = await timed_post(c, "/responses", body_a)
        rec_a = _call_record(ctx, "A: system+user, effort low, temperature 0.7", body_a, status, payload, latency)
        calls.append(rec_a)
        print(f"  step2 call A: HTTP {status} in {latency:.2f}s reply={short(rec_a.get('reply_text', error_text(rec_a.get('error'))))!r}")

        temperature_ok = status == 200
        base_body = dict(body_a)
        good_payload = payload if status == 200 else None
        if status == 400 and "temperature" in error_text(payload).lower():
            # R3 negative: one diagnostic call without temperature to still get the shape.
            base_body = {k: v for k, v in body_a.items() if k != "temperature"}
            status, payload, latency = await timed_post(c, "/responses", base_body)
            rec = _call_record(ctx, "A2: as A without temperature", base_body, status, payload, latency)
            calls.append(rec)
            print(f"  step2 call A2 (no temperature): HTTP {status} in {latency:.2f}s")
            if status == 200:
                good_payload = payload

        body_b = dict(base_body)
        body_b["store"] = False
        status_b, payload_b, latency_b = await timed_post(c, "/responses", body_b)
        rec_b = _call_record(ctx, "B: as A plus store false", body_b, status_b, payload_b, latency_b)
        calls.append(rec_b)
        print(f"  step2 call B (store false): HTTP {status_b} in {latency_b:.2f}s reply={short(rec_b.get('reply_text', error_text(rec_b.get('error'))))!r}")
        store_ok = status_b == 200
        if good_payload is None and status_b == 200:
            good_payload = payload_b

        reply = extract_output_text(good_payload) if isinstance(good_payload, dict) else ""
        system_followed = follows_json_topic_format(reply) if reply else None
        if store_ok and isinstance(payload_b, dict):
            reply_b = extract_output_text(payload_b)
            system_followed_b = follows_json_topic_format(reply_b)
        else:
            system_followed_b = None

        instructions_followed = None
        if good_payload is not None and not (system_followed and system_followed_b is not False):
            # R2 unclear: try the top-level instructions field once.
            body_c = {k: v for k, v in base_body.items() if k != "input"}
            body_c["instructions"] = R2_SYSTEM_PROMPT
            body_c["input"] = [{"role": "user", "content": R2_USER_PROMPT}]
            status_c, payload_c, latency_c = await timed_post(c, "/responses", body_c)
            rec_c = _call_record(ctx, "C: top-level instructions + user item", body_c, status_c, payload_c, latency_c)
            calls.append(rec_c)
            print(f"  step2 call C (instructions field): HTTP {status_c} in {latency_c:.2f}s reply={short(rec_c.get('reply_text', ''))!r}")
            if status_c == 200 and isinstance(payload_c, dict):
                instructions_followed = follows_json_topic_format(extract_output_text(payload_c))

    out["calls"] = calls
    out["temperature_accepted"] = temperature_ok
    out["store_false_accepted"] = store_ok
    out["store_echo"] = (payload_b.get("store") if isinstance(payload_b, dict) else None)
    out["store_echo_without_store_field"] = (good_payload.get("store") if isinstance(good_payload, dict) else None)
    out["temperature_echo"] = (good_payload.get("temperature") if isinstance(good_payload, dict) else None)
    out["system_item_followed"] = system_followed
    out["system_item_followed_store_call"] = system_followed_b
    out["instructions_field_followed"] = instructions_followed
    out["latency_s_by_call"] = {c_["label"]: c_["latency_s"] for c_ in calls}

    if isinstance(good_payload, dict):
        out["output_item_types"] = [i.get("type") for i in good_payload.get("output") or [] if isinstance(i, dict)]
        out["extracted_text"] = reply
        fx_payload = good_payload
        fixture = {
            "_comment": ("Recorded by scripts/probe_xai.py step 2 (plan A0): POST /v1/responses on "
                         f"{CHAT_MODEL}, reasoning effort low, system item + user item, temperature "
                         f"{body_a.get('temperature') if temperature_ok else 'omitted'}. Sanitized: base64 and "
                         "encrypted payloads replaced with placeholders."),
            "recorded_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "request": ctx.sanitize(body_a if temperature_ok else base_body),
            "expected_output_text": reply,
            "response": ctx.sanitize(fx_payload),
        }
        out["fixture"] = write_fixture("responses_grok46.json", fixture, ctx.api_key)

    out["r2_resolved"] = bool(system_followed) or bool(instructions_followed)
    # PASS needs a 200 response AND a decided R2 (plan rule needs one option to be honoured).
    ok = good_payload is not None and out["r2_resolved"]
    line = (f"HTTP A={calls[0]['status']} latency={calls[0]['latency_s']}s; temperature accepted={temperature_ok}; "
            f"store:false accepted={store_ok} (echo store={out['store_echo']}); system item followed={system_followed}"
            f"{'' if instructions_followed is None else f'; instructions field followed={instructions_followed}'}; "
            f"output types={out.get('output_item_types')}")
    return ok, line, out


# ---------------------------------------------------------------------------
# Step 3: grok-4.3 baseline
# ---------------------------------------------------------------------------

async def step3(ctx: Ctx) -> tuple[bool, str, dict]:
    body = {
        "model": BASELINE_MODEL,
        "input": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": USER_PROMPT},
        ],
        "reasoning": {"effort": "none"},
        "temperature": 0.7,
    }
    async with ctx.http(90.0) as c:
        status, payload, latency = await timed_post(c, "/responses", body)
    rec = _call_record(ctx, "grok-4.3 effort none", body, status, payload, latency)
    out = {"call": rec, "latency_s": rec["latency_s"]}
    step2_latency = None
    s2 = ctx.results.get("step2", {}).get("data", {})
    for c_ in s2.get("calls", []):
        if c_.get("status") == 200:
            step2_latency = c_.get("latency_s")
            break
    out["grok46_latency_s_step2_first_ok"] = step2_latency
    ok = status == 200
    line = (f"HTTP {status} latency={rec['latency_s']}s (grok-4.6 step-2 first OK call: {step2_latency}s) "
            f"reply={short(rec.get('reply_text', error_text(rec.get('error'))))!r}")
    return ok, line, out


# ---------------------------------------------------------------------------
# Step 4: vision via input_image
# ---------------------------------------------------------------------------

async def step4(ctx: Ctx) -> tuple[bool, str, dict]:
    jpeg = make_probe_jpeg()
    FIXTURES_LOCAL.mkdir(parents=True, exist_ok=True)
    VISION_JPG.write_bytes(jpeg)
    data_url = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")

    s2 = ctx.results.get("step2", {}).get("data", {})
    extras: dict[str, Any] = {}
    if s2.get("temperature_accepted") is not False:
        extras["temperature"] = 0.7
    if s2.get("store_false_accepted"):
        extras["store"] = False

    out: dict[str, Any] = {"image": {"bytes": len(jpeg), "size": [320, 240], "content": "red apple, brown stem, green leaf, white background"},
                           "extras_from_step2": extras, "attempts": []}
    chosen = None
    async with ctx.http(90.0) as c:
        for detail in ("auto", "high"):
            body = {
                "model": CHAT_MODEL,
                "input": [
                    {"role": "system", "content": VISION_SYSTEM_PROMPT},
                    {"role": "user", "content": [
                        {"type": "input_image", "image_url": data_url, "detail": detail},
                        {"type": "input_text", "text": VISION_USER_PROMPT},
                    ]},
                ],
                "reasoning": {"effort": "low"},
                **extras,
            }
            status, payload, latency = await timed_post(c, "/responses", body)
            rec = _call_record(ctx, f"detail={detail}", body, status, payload, latency)
            out["attempts"].append(rec)
            print(f"  step4 detail={detail}: HTTP {status} in {latency:.2f}s reply={short(rec.get('reply_text', error_text(rec.get('error'))))!r}")
            if status == 200:
                chosen = (detail, body, payload, rec)
                break
            if status != 400:
                break

    out["detail_auto_accepted"] = out["attempts"][0]["status"] == 200
    if len(out["attempts"]) > 1:
        out["detail_high_accepted"] = out["attempts"][1]["status"] == 200
    if chosen:
        detail, body, payload, rec = chosen
        reply = rec.get("reply_text", "")
        out["working_detail"] = detail
        out["mentions_apple"] = "apple" in reply.lower()
        out["working_request_shape"] = ctx.sanitize(body)
        fixture = {
            "_comment": ("Recorded by scripts/probe_xai.py step 4 (plan A0): POST /v1/responses on "
                         f"{CHAT_MODEL} with an input_image data URL (320x240 JPEG of a red apple), detail={detail}. "
                         "Sanitized: base64 and encrypted payloads replaced with placeholders."),
            "recorded_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "request": ctx.sanitize(body),
            "expected_output_text": reply,
            "response": ctx.sanitize(payload),
        }
        out["fixture"] = write_fixture("responses_vision.json", fixture, ctx.api_key)
    ok = chosen is not None
    line = (f"detail=auto accepted={out['detail_auto_accepted']}"
            f"{'' if 'detail_high_accepted' not in out else ' detail=high accepted=' + str(out['detail_high_accepted'])}; "
            f"working detail={out.get('working_detail')}; mentions apple={out.get('mentions_apple')}; "
            f"latency={chosen[3]['latency_s'] if chosen else None}s")
    return ok, line, out


# ---------------------------------------------------------------------------
# Step 5: image generation
# ---------------------------------------------------------------------------

async def step5(ctx: Ctx) -> tuple[bool, str, dict]:
    body = {
        "model": IMAGE_MODEL,
        "prompt": IMAGE_PROMPT,
        "n": 1,
        "aspect_ratio": "16:9",
        "resolution": "1k",
        "response_format": "b64_json",
    }
    async with ctx.http(180.0) as c:
        status, payload, latency = await timed_post(c, "/images/generations", body)
    out: dict[str, Any] = {"request": body, "status": status, "latency_s": round(latency, 3)}
    ok = False
    if status == 200 and isinstance(payload, dict):
        out["response_keys"] = sorted(payload.keys())
        data = payload.get("data") or []
        out["data_len"] = len(data)
        if data and isinstance(data[0], dict):
            out["data_item_keys"] = sorted(data[0].keys())
            b64 = data[0].get("b64_json")
            if isinstance(b64, str) and b64:
                out["b64_has_data_uri_prefix"] = b64.startswith("data:")
                raw_b64 = b64.split(",", 1)[1] if b64.startswith("data:") else b64
                raw = base64.b64decode(raw_b64)
                out["image_format"] = image_format_from_magic(raw)
                out["image_bytes"] = len(raw)
                try:
                    with Image.open(io.BytesIO(raw)) as im:
                        out["image_size"] = list(im.size)
                        out["pil_format"] = im.format
                except Exception as e:  # noqa: BLE001
                    out["image_size_error"] = str(e)
                ok = True
        out["response"] = ctx.sanitize(payload)
    else:
        out["error"] = ctx.sanitize(payload)
    line = (f"HTTP {status} in {latency:.2f}s keys={out.get('response_keys')} item keys={out.get('data_item_keys')} "
            f"format={out.get('image_format')} size={out.get('image_size')} bytes={out.get('image_bytes')}")
    return ok, line, out


# ---------------------------------------------------------------------------
# Step 6: TTS WebSocket
# ---------------------------------------------------------------------------

async def _tts_utterance(ctx: Ctx, ws, text: str) -> tuple[bytes, dict]:
    t0 = time.perf_counter()
    await ws.send(json.dumps({"type": "text.delta", "delta": text}))
    await ws.send(json.dumps({"type": "text.done"}))
    pcm = bytearray()
    types: list[str] = []
    non_audio_events = []
    first_audio = None
    done_event = None
    while True:
        raw = await asyncio.wait_for(ws.recv(), timeout=45)
        if isinstance(raw, bytes):
            types.append("<binary>")
            continue
        event = json.loads(raw)
        etype = event.get("type")
        types.append(str(etype))
        if etype == "audio.delta":
            delta = event.get("delta") or ""
            if delta:
                if first_audio is None:
                    first_audio = time.perf_counter() - t0
                pcm += base64.b64decode(delta)
            if set(event.keys()) - {"type", "delta"} and len(non_audio_events) < 3:
                non_audio_events.append(ctx.sanitize(event))
        elif etype == "audio.done":
            done_event = ctx.sanitize(event)
            break
        elif etype == "error":
            raise RuntimeError(f"TTS error event: {ctx.sanitize(event)}")
        else:
            non_audio_events.append(ctx.sanitize(event))
    info = {
        "text": text,
        "message_type_counts": dict(Counter(types)),
        "message_types_in_order_compressed": _compress(types),
        "first_audio_s": round(first_audio, 3) if first_audio is not None else None,
        "total_s": round(time.perf_counter() - t0, 3),
        "audio_done_event": done_event,
        "other_events": non_audio_events,
        "pcm": pcm_stats(bytes(pcm)),
    }
    return bytes(pcm), info


def _compress(types: list[str]) -> list[str]:
    """['a','a','a','b'] -> ['a x3', 'b']"""
    out = []
    prev, count = None, 0
    for t in types + [None]:  # type: ignore[list-item]
        if t == prev:
            count += 1
            continue
        if prev is not None:
            out.append(prev if count == 1 else f"{prev} x{count}")
        prev, count = t, 1
    return out


async def step6(ctx: Ctx) -> tuple[bool, str, dict]:
    FIXTURES_LOCAL.mkdir(parents=True, exist_ok=True)
    VISION_JPG.write_bytes(make_probe_jpeg())
    url = f"{TTS_WS_URL}?language=en&voice={ctx.voice}&codec=pcm&sample_rate=24000"
    out: dict[str, Any] = {"url": url, "voice": ctx.voice, "utterances": []}
    connections = 1
    async with websockets.connect(url, additional_headers=ctx.auth_headers, ping_interval=20,
                                  ping_timeout=20, max_size=2 ** 24, open_timeout=20) as ws:
        pcm1, info1 = await _tts_utterance(ctx, ws, TTS_PHRASE_NORMAL)
        out["utterances"].append(info1)
        SPEECH_NORMAL_PCM.write_bytes(pcm1)
        print(f"  step6 utterance 1: {info1['pcm']['seconds']}s audio, types={info1['message_type_counts']}")
        stayed_open = True
        try:
            pcm2, info2 = await _tts_utterance(ctx, ws, TTS_PHRASE_VISION)
        except websockets.exceptions.ConnectionClosed as e:
            stayed_open = False
            out["closed_after_first_audio_done"] = {"code": e.rcvd.code if e.rcvd else None,
                                                    "reason": e.rcvd.reason if e.rcvd else None}
            pcm2 = b""
            info2 = None
        if info2 is not None:
            # Anything else arriving shortly after the second audio.done?
            try:
                extra = await asyncio.wait_for(ws.recv(), timeout=1.0)
                out["message_after_second_audio_done"] = ctx.sanitize(json.loads(extra)) if isinstance(extra, str) else f"<binary {len(extra)} bytes>"
            except TimeoutError:
                out["message_after_second_audio_done"] = None
            except websockets.exceptions.ConnectionClosed as e:
                out["message_after_second_audio_done"] = f"connection closed code={e.rcvd.code if e.rcvd else None}"
    if info2 is None:
        connections = 2
        async with websockets.connect(url, additional_headers=ctx.auth_headers, ping_interval=20,
                                      ping_timeout=20, max_size=2 ** 24, open_timeout=20) as ws2:
            pcm2, info2 = await _tts_utterance(ctx, ws2, TTS_PHRASE_VISION)
    out["utterances"].append(info2)
    SPEECH_VISION_PCM.write_bytes(pcm2)
    print(f"  step6 utterance 2: {info2['pcm']['seconds']}s audio, types={info2['message_type_counts']}")
    out["socket_stays_open_after_audio_done"] = stayed_open
    out["connections_used"] = connections
    out["message_types_seen"] = sorted(set(info1["message_type_counts"]) | set(info2["message_type_counts"]))
    out["files"] = {
        str(p.relative_to(ROOT)).replace("\\", "/"): p.stat().st_size
        for p in (SPEECH_NORMAL_PCM, SPEECH_VISION_PCM, VISION_JPG)
    }
    ok = len(pcm1) > PCM_RATE and len(pcm2) > PCM_RATE and info1["pcm"]["peak"] > 1000 and info2["pcm"]["peak"] > 1000
    line = (f"types={out['message_types_seen']} stays open after audio.done={stayed_open}; "
            f"normal={info1['pcm']['seconds']}s vision={info2['pcm']['seconds']}s; files={out['files']}")
    return ok, line, out


# ---------------------------------------------------------------------------
# Step 7: realtime WebSocket
# ---------------------------------------------------------------------------

class RealtimeLog:
    def __init__(self, ctx: Ctx):
        self.ctx = ctx
        self.t0 = time.perf_counter()
        self.entries: list[dict] = []   # server events and client markers, in order
        self.server_raw: list[dict] = []  # raw (unsanitized, in memory only) server events
        self.new_event = asyncio.Event()
        self.closed: dict | None = None

    def now(self) -> float:
        return round(time.perf_counter() - self.t0, 3)

    def client(self, what: str, **extra) -> None:
        self.entries.append({"t": self.now(), "dir": "client", "type": what, **extra})

    def server(self, event: Any) -> int:
        idx = len(self.server_raw)
        if isinstance(event, bytes):
            raw = {"type": "<binary>", "bytes": len(event)}
        else:
            raw = event
        self.server_raw.append(raw)
        self.entries.append({"t": self.now(), "dir": "server", "idx": idx, "type": raw.get("type")})
        self.new_event.set()
        return idx

    async def wait_for(self, pred: Callable[[dict], bool], timeout: float, start: int = 0) -> int | None:
        deadline = time.perf_counter() + timeout
        idx = start
        while True:
            while idx < len(self.server_raw):
                if pred(self.server_raw[idx]):
                    return idx
                idx += 1
            remaining = deadline - time.perf_counter()
            if remaining <= 0 or self.closed is not None:
                return None
            self.new_event.clear()
            try:
                await asyncio.wait_for(self.new_event.wait(), remaining)
            except TimeoutError:
                return None

    def types_since(self, start: int) -> list[str]:
        return [str(e.get("type")) for e in self.server_raw[start:]]

    def sanitized_events(self) -> list[dict]:
        out = []
        for entry in self.entries:
            if entry["dir"] == "client":
                out.append(dict(entry))
            else:
                raw = self.server_raw[entry["idx"]]
                ev = self.ctx.sanitize(raw, redact_instructions_key=True)
                out.append({"t": entry["t"], "dir": "server", **ev})
        return out


async def _receiver(ws, log: RealtimeLog) -> None:
    try:
        async for message in ws:
            if isinstance(message, bytes):
                log.server(message)
            else:
                try:
                    log.server(json.loads(message))
                except json.JSONDecodeError:
                    log.server({"type": "<non-json text>", "text": message[:200]})
    except websockets.exceptions.ConnectionClosed as e:
        log.closed = {"code": e.rcvd.code if e.rcvd else None, "reason": e.rcvd.reason if e.rcvd else None}
    finally:
        if log.closed is None:
            log.closed = {"code": getattr(ws, "close_code", None), "reason": getattr(ws, "close_reason", None)}
        log.new_event.set()


async def _stream_pcm(ws, log: RealtimeLog, pcm: bytes, silence_s: float = 1.0) -> None:
    chunks = [pcm[i:i + PCM_CHUNK_BYTES] for i in range(0, len(pcm), PCM_CHUNK_BYTES)]
    silence = [bytes(PCM_CHUNK_BYTES)] * round(silence_s * 10)
    log.client("input_audio_buffer.append stream start", speech_chunks=len(chunks), silence_chunks=len(silence),
               chunk_ms=100)
    start = time.perf_counter()
    for i, chunk in enumerate(chunks + silence):
        if i == len(chunks):
            log.client("speech audio sent; silence start")
        await ws.send(json.dumps({"type": "input_audio_buffer.append",
                                  "audio": base64.b64encode(chunk).decode("ascii")}))
        delay = start + (i + 1) * 0.1 - time.perf_counter()
        if delay > 0:
            await asyncio.sleep(delay)
    log.client("input_audio_buffer.append stream end (silence sent)")


def _is_transcription_final(ev: dict) -> bool:
    t = str(ev.get("type", ""))
    return "input_audio_transcription" in t and t.endswith((".completed", ".failed"))


def _first_index(types: list[str], name: str) -> int | None:
    try:
        return types.index(name)
    except ValueError:
        return None


async def _audio_phase(ws, log: RealtimeLog, pcm: bytes, label: str) -> dict:
    start_idx = len(log.server_raw)
    await _stream_pcm(ws, log, pcm)
    found = await log.wait_for(_is_transcription_final, 10.0, start=start_idx)
    if found is not None:
        # Linger briefly so the order of the surrounding events is captured.
        await log.wait_for(lambda ev: False, 2.0, start=len(log.server_raw))
    types = log.types_since(start_idx)
    relevant = [t for t in types if not ("delta" in t and "audio" in t and "transcript" not in t)]
    order_names = [
        "input_audio_buffer.speech_started",
        "input_audio_buffer.speech_stopped",
        "input_audio_buffer.committed",
        "conversation.item.added",
        "conversation.item.created",
        "conversation.item.input_audio_transcription.delta",
        "conversation.item.input_audio_transcription.updated",
        TRANSCRIPTION_COMPLETED,
        "conversation.item.input_audio_transcription.failed",
        "response.created",
    ]
    first_positions = {n: _first_index(types, n) for n in order_names}
    stopped = first_positions["input_audio_buffer.speech_stopped"]
    completed = first_positions[TRANSCRIPTION_COMPLETED]
    transcript = None
    if found is not None:
        transcript = log.server_raw[found].get("transcript")
    return {
        "label": label,
        "event_types_in_order_compressed": _compress(relevant),
        "event_type_counts": dict(Counter(types)),
        "first_positions": first_positions,
        "transcription_final_event": log.server_raw[found].get("type") if found is not None else None,
        "transcript": transcript,
        "completed_emitted": completed is not None,
        "speech_stopped_before_completed": (stopped is not None and completed is not None and stopped < completed),
        "updated_events": first_positions["conversation.item.input_audio_transcription.updated"] is not None,
        "response_created_before_completed": (
            first_positions["response.created"] is not None and completed is not None
            and first_positions["response.created"] < completed),
    }


async def _realtime_connect(ctx: Ctx, log: RealtimeLog):
    log.client("connect", url=REALTIME_URL, headers=["Authorization: Bearer <redacted>"], openai_beta_header=False)
    ws = await websockets.connect(REALTIME_URL, additional_headers=ctx.auth_headers, ping_interval=20,
                                  ping_timeout=20, max_size=2 ** 24, open_timeout=20)
    log.client("connected")
    return ws


async def _await_initial_events(log: RealtimeLog) -> None:
    first = await log.wait_for(lambda ev: True, 10.0)
    if first is None:
        return
    # Give the second of session.created / conversation.created a moment to arrive.
    await log.wait_for(lambda ev: False, 1.5, start=len(log.server_raw))


async def _send_session_update(ws, log: RealtimeLog, payload: dict) -> int | None:
    start = len(log.server_raw)
    log.client("session.update", transcription_block=("transcription" in payload["session"]["audio"]["input"]))
    await ws.send(json.dumps(payload))
    return await log.wait_for(lambda ev: ev.get("type") in ("session.updated", "error"), 10.0, start=start)


def _session_update_fixture_copy(ctx: Ctx, payload: dict) -> dict:
    return ctx.sanitize(payload, redact_instructions_key=True)


async def step7(ctx: Ctx) -> tuple[bool, str, dict]:
    if not SPEECH_VISION_PCM.exists() or SPEECH_VISION_PCM.stat().st_size < PCM_RATE:
        return False, f"missing {SPEECH_VISION_PCM.relative_to(ROOT)}; run step 6 first", {}
    speech = SPEECH_VISION_PCM.read_bytes()
    instructions = ctx.persona + build_language_instruction(ctx.language)
    session_update = build_session_update(instructions, ctx.voice)
    out: dict[str, Any] = {
        "url": REALTIME_URL,
        "openai_beta_header_sent": False,
        "voice": ctx.voice,
        "language": ctx.language,
        "session_update_sent": _session_update_fixture_copy(ctx, session_update),
        "today_session_update_has_transcription_block": "transcription" in session_update["session"]["audio"]["input"],
    }

    log = RealtimeLog(ctx)
    try:
        ws = await _realtime_connect(ctx, log)
    except Exception as e:  # noqa: BLE001
        status = getattr(getattr(e, "response", None), "status_code", None)
        body = getattr(getattr(e, "response", None), "body", None)
        out["connect_error"] = {"error": ctx.sanitize(repr(e)), "status": status,
                                "body": ctx.sanitize(body.decode("utf-8", "replace")) if isinstance(body, bytes) else None}
        ctx.stop_required = True
        ctx.stop_reason = f"cannot connect to realtime {VOICE_MODEL}: {ctx.sanitize(repr(e))}"
        return False, f"connect failed: {ctx.sanitize(repr(e))} status={status}", out

    recv_task = asyncio.create_task(_receiver(ws, log))
    try:
        # --- V3: first events on connect ---
        await _await_initial_events(log)
        initial = [(e["t"], e["type"]) for e in log.entries if e["dir"] == "server"]
        out["initial_events"] = initial
        out["first_event_type"] = initial[0][1] if initial else None

        # --- V1: session.update unchanged ---
        idx = await _send_session_update(ws, log, session_update)
        su_reply = log.server_raw[idx] if idx is not None else None
        out["session_update_reply_type"] = su_reply.get("type") if su_reply else None
        if su_reply and su_reply.get("type") == "session.updated":
            sess = su_reply.get("session") or {}
            td = sess.get("turn_detection")
            out["session_updated_echo"] = ctx.sanitize(su_reply, redact_instructions_key=True)
            out["turn_detection_echo"] = td
            out["v1_fields"] = {
                f: {"echoed": isinstance(td, dict) and f in td,
                    "value": td.get(f) if isinstance(td, dict) else None,
                    "sent": session_update["session"]["turn_detection"][f]}
                for f in ("threshold", "prefix_padding_ms", "silence_duration_ms")
            }
            out["instructions_echo_matches_sent"] = sess.get("instructions") == instructions
            out["voice_echo"] = sess.get("voice")
            audio_in = ((sess.get("audio") or {}).get("input") or {})
            out["echo_audio_input"] = ctx.sanitize(audio_in)
            out["echo_has_transcription_block"] = "transcription" in audio_in
        elif su_reply:
            out["session_update_error"] = ctx.sanitize(su_reply, redact_instructions_key=True)
        # Any error events between session.update and now?
        await log.wait_for(lambda ev: False, 0.5, start=len(log.server_raw))

        # --- V4: response.cancel with nothing active ---
        cancel_start = len(log.server_raw)
        log.client("response.cancel (no response active)")
        t_cancel = time.perf_counter()
        await ws.send(json.dumps({"type": "response.cancel"}))
        await log.wait_for(lambda ev: False, 2.5, start=cancel_start)
        out["cancel_window_s"] = round(time.perf_counter() - t_cancel, 2)
        out["cancel_reply_events"] = [ctx.sanitize(e, redact_instructions_key=True)
                                      for e in log.server_raw[cancel_start:]]
        out["cancel_returned_error"] = any(e.get("type") == "error" for e in log.server_raw[cancel_start:])

        # --- V3: text turn ---
        turn_start = len(log.server_raw)
        log.client("conversation.item.create (input_text)", text=REALTIME_TEXT_TURN)
        await ws.send(json.dumps({
            "type": "conversation.item.create",
            "item": {"type": "message", "role": "user",
                     "content": [{"type": "input_text", "text": REALTIME_TEXT_TURN}]},
        }))
        log.client("response.create")
        await ws.send(json.dumps({"type": "response.create"}))
        done_idx = await log.wait_for(lambda ev: ev.get("type") in ("response.done",), 40.0, start=turn_start)
        turn_types = log.types_since(turn_start)
        out["text_turn"] = {
            "response_done": done_idx is not None,
            "event_type_counts": dict(Counter(turn_types)),
            "event_types_in_order_compressed": _compress(turn_types),
            "distinct_types_in_first_seen_order": list(dict.fromkeys(turn_types)),
            "audio_event_names": sorted({t for t in turn_types if "audio" in t and "transcript" not in t}),
            "transcript_event_names": sorted({t for t in turn_types if "transcript" in t}),
            "binary_frames": turn_types.count("<binary>"),
            "errors": [ctx.sanitize(e) for e in log.server_raw[turn_start:] if e.get("type") == "error"],
        }
        tdone = next((e for e in log.server_raw[turn_start:]
                      if str(e.get("type", "")).endswith("audio_transcript.done")), None)
        out["text_turn"]["assistant_transcript"] = tdone.get("transcript") if tdone else None
        print(f"  step7 text turn: done={done_idx is not None} types={out['text_turn']['distinct_types_in_first_seen_order']}")

        # --- V2: stream speech_vision.pcm ---
        out["audio_phase"] = await _audio_phase(ws, log, speech, "session as configured today")
        print(f"  step7 audio phase: completed={out['audio_phase']['completed_emitted']} "
              f"order={out['audio_phase']['event_types_in_order_compressed']}")
    except Exception as e:  # noqa: BLE001  keep the partial log for the fixture
        out["phase_error"] = ctx.sanitize(repr(e))
        print(f"  step7 phase error: {out['phase_error']}")
    finally:
        log.client("close")
        try:
            await ws.close()
        except Exception:  # noqa: BLE001, S110  best-effort close; the socket may already be gone
            pass
        try:
            await asyncio.wait_for(recv_task, 5)
        except Exception:  # noqa: BLE001
            recv_task.cancel()

    all_types = [str(e.get("type")) for e in log.server_raw]
    out["all_event_type_counts"] = dict(Counter(all_types))
    out["all_event_types_in_order_compressed"] = _compress(all_types)
    out["closed"] = log.closed
    events_main = log.sanitized_events()

    # --- V2 fallback: one extra short session with a transcription block ---
    events_extra = None
    if not out.get("audio_phase", {}).get("completed_emitted"):
        log2 = RealtimeLog(ctx)
        su2 = build_session_update(instructions, ctx.voice, add_transcription=True)
        out["v2_fallback"] = {"session_update_sent": _session_update_fixture_copy(ctx, su2)}
        ws2 = await _realtime_connect(ctx, log2)
        recv2 = asyncio.create_task(_receiver(ws2, log2))
        try:
            await _await_initial_events(log2)
            idx2 = await _send_session_update(ws2, log2, su2)
            reply2 = log2.server_raw[idx2] if idx2 is not None else None
            out["v2_fallback"]["session_update_reply"] = ctx.sanitize(reply2, redact_instructions_key=True) if reply2 else None
            out["v2_fallback"]["audio_phase"] = await _audio_phase(ws2, log2, speech, "with audio.input.transcription grok-transcribe")
        finally:
            log2.client("close")
            try:
                await ws2.close()
            except Exception:  # noqa: BLE001, S110  best-effort close; the socket may already be gone
                pass
            try:
                await asyncio.wait_for(recv2, 5)
            except Exception:  # noqa: BLE001
                recv2.cancel()
        events_extra = log2.sanitized_events()
        print(f"  step7 V2 fallback: {out['v2_fallback']['audio_phase']['event_types_in_order_compressed']}")

    fixture = {
        "_comment": ("Recorded by scripts/probe_xai.py step 7 (plan A0) against "
                     f"{REALTIME_URL} with no OpenAI-Beta header. Events in arrival order; "
                     "dir=client entries mark what the probe sent. Audio payloads replaced with "
                     "'<base64 N chars>', the saved personality instructions with '<instructions N chars>', "
                     "and the assistant's (in-persona) spoken text with '<assistant transcript N chars>'."),
        "recorded_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "session_update_sent": out["session_update_sent"],
        "text_turn_prompt": REALTIME_TEXT_TURN,
        "audio_input": "tests/fixtures/local/speech_vision.pcm (TTS of 'Look at this, what am I holding?') "
                       "in 100 ms chunks at real-time pace, then 1 s of silence",
        "events": [redact_assistant_text(e) for e in events_main],
    }
    if events_extra is not None:
        fixture["v2_fallback_session_update_sent"] = out["v2_fallback"]["session_update_sent"]
        fixture["v2_fallback_events"] = [redact_assistant_text(e) for e in events_extra]
    out["fixture"] = write_fixture("realtime_events.json", fixture, ctx.api_key)

    ap = out.get("audio_phase", {})
    ok = (out.get("session_update_reply_type") == "session.updated"
          and out.get("text_turn", {}).get("response_done")
          and ap.get("first_positions", {}).get("input_audio_buffer.speech_stopped") is not None)
    line = (f"first event={out.get('first_event_type')}; session.update -> {out.get('session_update_reply_type')}; "
            f"V1 echoed={ {k: v['echoed'] for k, v in out.get('v1_fields', {}).items()} }; "
            f"cancel->error={out.get('cancel_returned_error')}; "
            f"audio events={out.get('text_turn', {}).get('audio_event_names')}; "
            f"V2 completed={ap.get('completed_emitted')} stopped-before-completed={ap.get('speech_stopped_before_completed')}")
    return bool(ok), line, out


# ---------------------------------------------------------------------------
# Step 8: TTS voices
# ---------------------------------------------------------------------------

def _voice_entries(payload: Any) -> list[dict]:
    if isinstance(payload, dict):
        for key in ("voices", "data", "items"):
            if isinstance(payload.get(key), list):
                return [v for v in payload[key] if isinstance(v, dict)]
    if isinstance(payload, list):
        return [v for v in payload if isinstance(v, dict)]
    return []


def _voice_id(entry: dict) -> str | None:
    for key in ("voice_id", "id", "voice"):
        if entry.get(key):
            return str(entry[key])
    return None


async def step8(ctx: Ctx) -> tuple[bool, str, dict]:
    async with ctx.http(30.0) as c:
        status, payload, latency = await timed_get(c, "/tts/voices")
    out: dict[str, Any] = {"status": status, "latency_s": round(latency, 3)}
    if status != 200:
        out["error"] = ctx.sanitize(payload)
        return False, f"HTTP {status}", out
    entries = _voice_entries(payload)
    out["top_level"] = sorted(payload.keys()) if isinstance(payload, dict) else type(payload).__name__
    out["api_count"] = len(entries)
    out["api_voice_fields"] = sorted({k for v in entries for k in v})
    out["sample_entry"] = ctx.sanitize(entries[0]) if entries else None
    out["sample_entries_first3"] = [ctx.sanitize(v) for v in entries[:3]]
    id_field = next((k for k in ("voice_id", "id", "voice") if entries and k in entries[0]), None)
    out["api_id_field"] = id_field
    api_ids = [vid for vid in (_voice_id(v) for v in entries) if vid]
    file_entries = json.loads(VOICES_PATH.read_text(encoding="utf-8")).get("voices", [])
    file_ids = [str(v.get("id")) for v in file_entries if v.get("id")]
    out["file_count"] = len(file_ids)

    api_l = {i.lower(): i for i in api_ids}
    file_l = {i.lower(): i for i in file_ids}
    both = sorted(set(api_l) & set(file_l))
    only_file = sorted(set(file_l) - set(api_l))
    only_api = sorted(set(api_l) - set(file_l))
    out["in_both"] = {"count": len(both), "ids": both}
    out["only_in_file"] = {"count": len(only_file), "ids": only_file,
                           "entries": [v for v in file_entries if str(v.get("id", "")).lower() in set(only_file)]}
    out["only_in_api"] = {"count": len(only_api), "ids": only_api,
                          "entries": [ctx.sanitize(v) for v in entries if (_voice_id(v) or "").lower() in set(only_api)]}
    out["case_differences"] = sorted(f"{api_l[k]} (api) vs {file_l[k]} (file)" for k in both if api_l[k] != file_l[k])
    out["duplicate_ids_in_file"] = sorted(k for k, n in Counter(i.lower() for i in file_ids).items() if n > 1)
    out["duplicate_ids_in_api"] = sorted(k for k, n in Counter(i.lower() for i in api_ids).items() if n > 1)
    out["saved_voice"] = ctx.voice
    out["saved_voice_in_api"] = ctx.voice.lower() in api_l
    ui_fields = ("name", "gender", "language", "base_language", "multilingual")
    out["api_supplies_ui_fields"] = {f: f in out["api_voice_fields"] for f in ui_fields}
    out["voices_response"] = ctx.sanitize(payload)
    ok = bool(entries)
    line = (f"api={len(api_ids)} file={len(file_ids)} both={len(both)} only-file={len(only_file)} "
            f"only-api={len(only_api)}; api fields={out['api_voice_fields']}; saved voice "
            f"'{ctx.voice}' in api={out['saved_voice_in_api']}")
    return ok, line, out


# ---------------------------------------------------------------------------
# Answers summary
# ---------------------------------------------------------------------------

def build_answers(results: dict) -> dict:
    def data(n: int) -> dict:
        return (results.get(f"step{n}") or {}).get("data") or {}

    s1, s2, s3, s4, s5, s6, s7, s8 = (data(i) for i in range(1, 9))
    answers: dict[str, Any] = {}
    if s1:
        answers["MODELS"] = {
            "grok-4.6": s1.get("grok_4_6_available"),
            "grok-imagine-image-2.0": s1.get("grok_imagine_image_2_0_available"),
            "grok-voice-3.0_listed_in": s1.get("grok_voice_3_0_listed_in"),
        }
    if s2:
        answers["R1"] = {"output_item_types": s2.get("output_item_types"),
                         "rule": "concatenate output_text parts of message items; skip other items"}
        answers["R2"] = {"test": s2.get("r2_check", "three uppercase words"),
                         "system_item_followed": s2.get("system_item_followed"),
                         "instructions_field_followed": s2.get("instructions_field_followed")}
        prev2 = (results.get("step2_previous") or {}).get("data") or {}
        if prev2:
            answers["R2"]["previous_run"] = {
                "test": prev2.get("r2_check", "three uppercase words"),
                "system_item_followed": prev2.get("system_item_followed"),
                "instructions_field_followed": prev2.get("instructions_field_followed"),
                "latency_s_by_call": prev2.get("latency_s_by_call"),
            }
        answers["R3"] = {"temperature_accepted": s2.get("temperature_accepted"),
                         "temperature_echo": s2.get("temperature_echo")}
        answers["R4"] = {"store_false_accepted": s2.get("store_false_accepted"), "store_echo": s2.get("store_echo")}
    if s4:
        answers["R5"] = {"detail_auto_accepted": s4.get("detail_auto_accepted"),
                         "working_detail": s4.get("working_detail")}
    if s2 or s3:
        answers["LAT"] = {"grok-4.6_low_s": s2.get("latency_s_by_call"), "grok-4.3_none_s": s3.get("latency_s")}
    if s5:
        answers["IMG"] = {k: s5.get(k) for k in ("status", "response_keys", "data_item_keys", "image_format",
                                                 "image_size", "image_bytes", "b64_has_data_uri_prefix")}
    if s6:
        answers["TTS"] = {"message_types": s6.get("message_types_seen"),
                          "socket_stays_open_after_audio_done": s6.get("socket_stays_open_after_audio_done"),
                          "files": s6.get("files")}
    if s7:
        ap = s7.get("audio_phase") or {}
        answers["V1"] = s7.get("v1_fields") or s7.get("session_update_error")
        answers["V2"] = {"completed_emitted": ap.get("completed_emitted"),
                         "speech_stopped_before_completed": ap.get("speech_stopped_before_completed"),
                         "fallback": (s7.get("v2_fallback") or {}).get("audio_phase")}
        answers["V3"] = {"first_event": s7.get("first_event_type"), "initial_events": s7.get("initial_events"),
                         "audio_event_names": (s7.get("text_turn") or {}).get("audio_event_names"),
                         "transcript_event_names": (s7.get("text_turn") or {}).get("transcript_event_names")}
        answers["V4"] = {"cancel_returned_error": s7.get("cancel_returned_error"),
                         "events": s7.get("cancel_reply_events")}
    if s8:
        answers["V5"] = {"in_both": s8.get("in_both", {}).get("count"),
                         "only_in_file": s8.get("only_in_file", {}).get("count"),
                         "only_in_api": s8.get("only_in_api", {}).get("count"),
                         "saved_voice_in_api": s8.get("saved_voice_in_api")}
    return answers


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

STEPS: dict[int, Callable] = {1: step1, 2: step2, 3: step3, 4: step4, 5: step5, 6: step6, 7: step7, 8: step8}


def parse_steps(value: str) -> list[int]:
    if value.strip().lower() in ("", "all"):
        return sorted(STEPS)
    steps = []
    for part in value.split(","):
        n = int(part.strip())
        if n not in STEPS:
            raise argparse.ArgumentTypeError(f"unknown step {n}")
        steps.append(n)
    return steps


async def main_async(steps: list[int]) -> int:
    load_dotenv(ROOT / ".env")
    api_key = os.getenv("XAI_API_KEY") or ""
    if not api_key:
        print("FAIL: XAI_API_KEY is not set (expected in .env)")
        return 2
    ctx = Ctx(api_key)
    failures = 0
    for n in steps:
        t0 = time.perf_counter()
        try:
            ok, line, data = await STEPS[n](ctx)
        except Exception as e:  # noqa: BLE001
            ok, line, data = False, f"exception: {ctx.sanitize(repr(e))}", {"exception": ctx.sanitize(repr(e))}
        elapsed = round(time.perf_counter() - t0, 2)
        record = {"ok": ok, "line": ctx.sanitize(line), "elapsed_s": elapsed,
                  "ran_at": datetime.now(UTC).isoformat(timespec="seconds"), "data": data}
        update: dict[str, Any] = {}
        previous = ctx.results.get(f"step{n}")
        if previous is not None:  # a rerun keeps the earlier run's evidence
            ctx.results[f"step{n}_previous"] = previous
            update[f"step{n}_previous"] = previous
        ctx.results[f"step{n}"] = record
        print(f"STEP {n} {'PASS' if ok else 'FAIL'} ({elapsed}s): {ctx.sanitize(line)}", flush=True)
        if not ok:
            failures += 1
        update.update({f"step{n}": record, "answers": build_answers(ctx.results),
                       "stop_required": ctx.stop_required, "stop_reason": ctx.stop_reason})
        write_xai_results(update, api_key)
        if ctx.stop_required:
            print(f"STOP: {ctx.stop_reason}")
            break
    return 1 if failures else 0


def main() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001, S110  stdout may not support reconfigure
        pass
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--steps", type=parse_steps, default=sorted(STEPS),
                        help="comma-separated step numbers (default: all 1-8)")
    args = parser.parse_args()
    sys.exit(asyncio.run(main_async(args.steps)))


if __name__ == "__main__":
    main()
