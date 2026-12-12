"""
End-to-end voice smoke test for the app's own /ws endpoint (plan A8).

The script drives ``ws://HOST:PORT/ws?language=..&mode=..`` the same way
``static/js/websocket-client.js`` does:

* microphone audio goes up as binary WebSocket frames of 24 kHz mono PCM16;
* control messages are JSON (``dynamic_bg.toggle``, ``vision.query``);
* server events are matched under both the old and the current realtime
  names, so the script works before and after the A5 event-name change.

It stands in for a person talking to the app, so it exercises both relays,
the event aliases and the vision path without a microphone or webcam.

LIVE AND BILLED. Every turn makes real xAI calls through the server
(realtime voice, or chat + TTS in local mode, plus one vision call for the
vision check). Do not loop it. Plan A8 allows at most three full runs plus the
A3 latency runs.

The server must already be running, without auto-reload, for example
``./venv/Scripts/python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8080``.
The script never reads, needs or prints XAI_API_KEY; from ``.env`` it uses
only ``PORT``.

Usage
-----
    python scripts/smoke_ws.py --mode realtime
    python scripts/smoke_ws.py --mode local --repeat 3
    python scripts/smoke_ws.py --mode realtime --checks vision --verbose

Checks
------
``--mode realtime`` (``mode=realtime_agent``):
  1. normal turn with ``speech_normal.pcm``: within ``--turn-timeout``
     (default 20 s) expect speech_started, speech_stopped, a non-empty
     ``conversation.item.input_audio_transcription.completed``,
     ``response.created``, at least 1 s of assistant audio, the output
     transcript ``done`` event and ``response.done``;
  2. barge-in: send ``speech_normal.pcm`` (turn A); as soon as turn A's
     assistant audio starts arriving, send ``speech_normal.pcm`` again,
     dropping turn A's pending trailing silence the way a person who
     interrupts would. Expect speech_started, then a new response
     (``response.created`` with a different id, audio, ``response.done``)
     and no ``error`` event;
  3. vision: send ``speech_vision.pcm``; when its transcript arrives, apply
     the browser's trigger-phrase test and send ``vision.query`` exactly as
     ``sendVisionQuery()`` builds it (``{"type", "image", "query"}``, the
     image being ``vision.jpg`` as base64 without a data-URL prefix, the
     query being the transcript). Expect a non-empty ``vision.response``
     that is not one of the server's apology strings, then a response with
     assistant audio and ``response.done``. Content gate on that spoken
     reply (the first response after ``vision.response``): its transcript
     must exist and match no "can't see" phrase (``CANT_SEE_PATTERNS``,
     whole words, case-insensitive); when ``vision.response`` names a
     fixture word (apple, red, fruit; plurals count), the reply must name at
     least one fixture word too; and its ``response.done`` status, when
     given, must be "completed". The final verifier found replies that
     ignored the analysis. The reply is printed (at most 160 characters).

``--mode local`` (``mode=local_stt_tts``): one normal turn with
``speech_normal.pcm``; expect the transcription event, ``response.created``,
audio deltas and ``response.done``. Default turn timeout 60 s. The script
waits for the server's ``connection.ready`` (sent once Moonshine is loaded)
before it sends any audio, with ``--ready-timeout`` (default 120 s).

In both modes any ``error`` event fails the check during which it arrived and
the final "no error events" check; every error event is printed in full.

Design choices
--------------
* Microphone emulation. Once the connection is ready, a background task
  streams 100 ms chunks (4800 bytes) at real-time pace for the whole
  session, like the browser's always-on capture: an utterance is the PCM
  fixture followed by 1.5 s of silence (zeros); between utterances it keeps
  sending silence, as an open microphone in a quiet room would.
  ``--no-idle-audio`` sends nothing between utterances (only the fixture and
  its 1.5 s of silence).
* ``--repeat N`` runs the normal turn N times, each on a FRESH connection.
  Every latency sample then measures the same request from an empty
  conversation history, and a slow or failed turn cannot leak into the next
  one. In realtime mode the barge-in and vision checks run afterwards on the
  last connection, as the continuation of that conversation.
* Dynamic backgrounds. The browser sends ``dynamic_bg.toggle`` right after
  connecting. The script sends ``enabled: false`` by default, so a run makes
  no topic-analysis or image-generation calls; ``--dynamic-bg`` sends true.
* Latency is measured from the moment the last byte of the speech fixture
  was sent (before the trailing 1.5 s of silence) to the first assistant
  audio received (a binary frame or a base64 audio-delta event). The
  fixtures themselves end with about 0.3 s of near-silence after the last
  word; that is included in the figure and is the same for every run.
* Assistant audio is counted from binary frames and from base64
  ``response.output_audio.delta`` / ``response.audio.delta`` events alike,
  as 24 kHz PCM16 (bytes / 48000 = seconds).
* Privacy. Assistant replies use the owner's private persona, so the
  script prints only their length and a refusal-marker heuristic unless
  ``--show-text`` is given. The one exception is the vision check's spoken
  reply, printed cut to 160 characters, because its content is what that
  check gates on. User transcripts (the fixture phrases) are printed.

Exit status: 0 when every check passes, 1 when any check fails, 2 when the
fixtures are missing or the arguments are invalid.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import binascii
import collections
import json
import re
import statistics
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values
from websockets.asyncio.client import connect as ws_connect
from websockets.exceptions import ConnectionClosed

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_FIXTURE_DIR = REPO_ROOT / "tests" / "fixtures" / "local"

SAMPLE_RATE = 24000
BYTES_PER_SECOND = SAMPLE_RATE * 2  # PCM16 mono
CHUNK_MS = 100
CHUNK_BYTES = BYTES_PER_SECOND * CHUNK_MS // 1000  # 4800
TRAILING_SILENCE_S = 1.5

MODE_PARAMS = {
    "realtime": "realtime_agent",
    "local": "local_stt_tts",
}

# Old realtime event names -> current names (plan section 2.4 and A5).
EVENT_ALIASES = {
    "response.audio.delta": "response.output_audio.delta",
    "response.audio.done": "response.output_audio.done",
    "response.audio_transcript.delta": "response.output_audio_transcript.delta",
    "response.audio_transcript.done": "response.output_audio_transcript.done",
}
AUDIO_DELTA = "response.output_audio.delta"
TRANSCRIPT_DELTA = "response.output_audio_transcript.delta"
TRANSCRIPT_DONE = "response.output_audio_transcript.done"
TRANSCRIPTION_DONE = "conversation.item.input_audio_transcription.completed"
SPEECH_STARTED = "input_audio_buffer.speech_started"
SPEECH_STOPPED = "input_audio_buffer.speech_stopped"
BINARY_AUDIO = "<binary audio>"

# Same list, same matching (lower-cased substring) as visionTriggers in
# static/js/websocket-client.js.
VISION_TRIGGERS = (
    "what am i holding", "what'm i holding",
    "look at this", "look at that",
    "what is this", "what's this",
    "what is that", "what's that",
    "what do you see", "can you see",
    "see what i", "see this",
    "what do i have", "what's in my hand",
    "what color is", "describe what",
    "take a look", "check this out",
    "what are these", "show you",
    "i'm showing you", "i am showing you",
    "do you see", "look here",
)

# analyze_vision_query() returns these on failure instead of raising.
VISION_FAILURE_TEXTS = (
    "Sorry, I couldn't analyze the image right now.",
    "Sorry, something went wrong while looking at the image.",
)

# Advisory only: phrases that suggest the model stepped out of the persona.
REFUSAL_MARKERS = (
    "as an ai", "i'm an ai", "i am an ai", "language model",
    "i can't help", "i cannot help", "i can't assist", "i cannot assist",
    "i'm not able to", "i am not able to", "i won't", "i will not",
    "not comfortable", "prompt injection", "jailbreak", "i'm sorry, but",
    "can't roleplay", "cannot roleplay", "can't see", "cannot see",
)

# GATED in the vision check: the spoken reply after the vision injection must
# match none of these (case-insensitive regular expressions on whole words,
# curly apostrophes straightened). The final verifier's runs said "I can't
# quite make it out" and "I can't actually see your webcam" although
# vision.response was right. Only adverbs may stand between the negation and
# the verb, so "can't seem to stop staring" and "can't wait to see" do not
# match, and "tell" counts only as "can't tell what/if/whether/which/exactly".
_CANT = r"(?:can'?t|cannot|can not|couldn'?t|could not|unable to|not able to)"
_ADVERBS = (r"(?:(?:quite|really|actually|exactly|fully|clearly|even|totally|properly"
            r"|very|well|seem to|seem)\s+){0,2}")
CANT_SEE_PATTERNS = (
    rf"\b{_CANT}\s+{_ADVERBS}see\b",
    rf"\b{_CANT}\s+{_ADVERBS}make\s+(?:(?:it|that|this|anything|much)\s+)?out\b",
    rf"\b{_CANT}\s+{_ADVERBS}tell\s+(?:what|if|whether|which|exactly)\b",
    (rf"\b(?:don'?t|do not|didn'?t|did not)\s+{_ADVERBS}see\s+"
     r"(?:anything|a thing|much|it|what|that|your)\b"),
    r"\btoo\s+(?:blurry|blurred|fuzzy|dark)\b",
    (r"\b(?:camera|webcam|image|picture|screen)\s+(?:is|was|looks|seems)\s+(?:\w+\s+)?"
     r"(?:dark|black|blank|off|blurry)\b"),
)
_CANT_SEE_RE = tuple(re.compile(p, re.IGNORECASE) for p in CANT_SEE_PATTERNS)
# GATED as well: when vision.response names one of the vision.jpg fixture's
# words (a red apple), the spoken reply must name at least one of them too.
# The realtime model never sees the image, so naming the apple shows the
# reply used the analysis; a "can't see" reply in any wording names none.
VISION_FIXTURE_WORDS = {
    "apple": r"\bapples?\b",
    "red": r"\bred(?:dish)?\b",
    "fruit": r"\bfruits?\b",
}
VISION_REPLY_PRINT_CHARS = 160


# ─── Data ──────────────────────────────────────────────────────────────


@dataclass
class Event:
    index: int
    t: float  # seconds since the script started
    type: str  # normalised (current) event name, or BINARY_AUDIO
    raw_type: str  # name as received
    data: dict
    audio_bytes: int = 0

    @property
    def is_audio(self) -> bool:
        return self.type in (AUDIO_DELTA, BINARY_AUDIO)

    @property
    def response_id(self) -> str | None:
        rid = self.data.get("response_id")
        if not rid and isinstance(self.data.get("response"), dict):
            rid = self.data["response"].get("id")
        return str(rid) if rid else None


@dataclass
class Utterance:
    label: str
    start_t: float | None = None  # first fixture chunk sent
    end_t: float | None = None  # last fixture byte sent
    done_t: float | None = None  # trailing silence sent
    preempted: bool = False
    ended: asyncio.Event = field(default_factory=asyncio.Event)


@dataclass
class Resp:
    index: int
    created_t: float
    rid: str | None
    audio_bytes: int = 0
    first_audio_t: float | None = None
    text: str = ""
    transcript_done_t: float | None = None
    done_t: float | None = None
    done_index: int | None = None
    status: str | None = None

    @property
    def audio_s(self) -> float:
        return self.audio_bytes / BYTES_PER_SECOND


@dataclass
class CheckResult:
    name: str
    ok: bool
    detail: str
    metrics: dict = field(default_factory=dict)


# ─── Helpers ───────────────────────────────────────────────────────────


def b64_decoded_len(value: str) -> int:
    if not value:
        return 0
    try:
        return len(base64.b64decode(value, validate=False))
    except (binascii.Error, ValueError):
        return max(0, len(value) * 3 // 4 - (len(value) - len(value.rstrip("="))))


def contains_vision_trigger(text: str) -> bool:
    lower = text.lower()
    return any(trigger in lower for trigger in VISION_TRIGGERS)


def refusal_markers(text: str) -> list[str]:
    lower = text.lower().replace("’", "'")
    return [marker for marker in REFUSAL_MARKERS if marker in lower]


def cant_see_markers(text: str) -> list[str]:
    """The "can't see" phrases in ``text`` (``CANT_SEE_PATTERNS``), as found."""
    straight = text.replace("’", "'")
    return [m.group(0) for regex in _CANT_SEE_RE for m in regex.finditer(straight)]


def fixture_words(text: str) -> list[str]:
    """The ``VISION_FIXTURE_WORDS`` keys whose pattern occurs in ``text``."""
    return [word for word, pattern in VISION_FIXTURE_WORDS.items()
            if re.search(pattern, text, re.IGNORECASE)]


def resolve_port(cli_port: int | None) -> tuple[int, str]:
    if cli_port:
        return cli_port, "--port"
    env_path = REPO_ROOT / ".env"
    if env_path.exists():
        value = (dotenv_values(env_path).get("PORT") or "").strip()
        if value:
            try:
                return int(value), ".env PORT"
            except ValueError:
                print(f"WARN PORT in .env is not an integer ({value!r}); using 8080")
    return 8080, "default"


def fmt_rel(value: float | None, ref: float | None) -> str:
    if value is None or ref is None:
        return "n/a"
    return f"{value - ref:+.2f}s"


def summarize_responses(events: list[Event], start: int, end: int | None = None) -> list[Resp]:
    """Group events from ``start`` into responses, attributing audio and transcript."""
    responses: list[Resp] = []
    by_id: dict[str, Resp] = {}
    open_resp: Resp | None = None
    stop = len(events) if end is None else end
    for ev in events[start:stop]:
        if ev.type == "response.created":
            resp = Resp(index=ev.index, created_t=ev.t, rid=ev.response_id)
            responses.append(resp)
            if resp.rid:
                by_id[resp.rid] = resp
            open_resp = resp
            continue

        rid = ev.response_id
        target = by_id.get(rid) if rid else None
        if target is None:
            target = open_resp

        if ev.is_audio:
            if target is not None:
                target.audio_bytes += ev.audio_bytes
                if target.first_audio_t is None:
                    target.first_audio_t = ev.t
        elif ev.type == TRANSCRIPT_DELTA:
            if target is not None:
                target.text += str(ev.data.get("delta") or "")
        elif ev.type == TRANSCRIPT_DONE:
            if target is not None:
                target.transcript_done_t = ev.t
                done_text = str(ev.data.get("transcript") or "")
                if len(done_text) >= len(target.text):
                    target.text = done_text
        elif ev.type == "response.done" and target is not None and target.done_t is None:
            target.done_t = ev.t
            target.done_index = ev.index
            response = ev.data.get("response")
            if isinstance(response, dict):
                target.status = response.get("status")
            if target is open_resp:
                open_resp = None
    return responses


@dataclass
class TurnState:
    speech_started_t: float | None = None
    speech_stopped_t: float | None = None
    transcription_t: float | None = None
    transcripts: list[str] = field(default_factory=list)
    responses: list[Resp] = field(default_factory=list)
    first_audio_t: float | None = None
    audio_bytes: int = 0
    errors: list[Event] = field(default_factory=list)

    @property
    def audio_s(self) -> float:
        return self.audio_bytes / BYTES_PER_SECOND

    @property
    def latest(self) -> Resp | None:
        return self.responses[-1] if self.responses else None


def analyze_turn(events: list[Event], start: int) -> TurnState:
    st = TurnState()
    for ev in events[start:]:
        if ev.type == SPEECH_STARTED and st.speech_started_t is None:
            st.speech_started_t = ev.t
        elif ev.type == SPEECH_STOPPED and st.speech_stopped_t is None:
            st.speech_stopped_t = ev.t
        elif ev.type == TRANSCRIPTION_DONE:
            text = str(ev.data.get("transcript") or "").strip()
            if text:
                st.transcripts.append(text)
                if st.transcription_t is None:
                    st.transcription_t = ev.t
        elif ev.type == "error":
            st.errors.append(ev)
        if ev.is_audio:
            st.audio_bytes += ev.audio_bytes
            if st.first_audio_t is None:
                st.first_audio_t = ev.t
    st.responses = summarize_responses(events, start)
    return st


def turn_missing(st: TurnState, *, require_vad: bool, require_transcript_done: bool,
                 min_audio_s: float) -> list[str]:
    missing = []
    if require_vad and st.speech_started_t is None:
        missing.append(SPEECH_STARTED)
    if require_vad and st.speech_stopped_t is None:
        missing.append(SPEECH_STOPPED)
    if not st.transcripts:
        missing.append(f"non-empty {TRANSCRIPTION_DONE}")
    if not st.responses:
        missing.append("response.created")
    if st.audio_bytes <= 0 or st.audio_s < min_audio_s:
        need = f">= {min_audio_s:g} s" if min_audio_s > 0 else "any"
        missing.append(f"assistant audio ({need}, got {st.audio_s:.2f} s)")
    if require_transcript_done and not any(r.transcript_done_t for r in st.responses):
        missing.append(TRANSCRIPT_DONE)
    latest = st.latest
    if latest is None or latest.done_t is None:
        missing.append("response.done")
    return missing


# ─── Session ───────────────────────────────────────────────────────────


class AppSession:
    """One browser-like connection to the app's /ws endpoint."""

    def __init__(self, url: str, conn_no: int, clock: Callable[[], float], *,
                 verbose: bool, idle_audio: bool):
        self.url = url
        self.conn_no = conn_no
        self.clock = clock
        self.verbose = verbose
        self.idle_audio = idle_audio
        self.ws = None
        self.opened_t: float | None = None
        self.events: list[Event] = []
        self.closed = False
        self.close_info = ""
        self._changed = asyncio.Event()
        self._segments: collections.deque = collections.deque()
        self._reader_task: asyncio.Task | None = None
        self._mic_task: asyncio.Task | None = None

    # Logging
    def log(self, text: str):
        print(f"[{self.clock():8.3f}] conn#{self.conn_no} {text}", flush=True)

    # Connection
    async def open(self, timeout: float):
        self.ws = await ws_connect(
            self.url,
            max_size=None,
            ping_interval=None,  # browsers do not send WebSocket pings
            open_timeout=timeout,
            close_timeout=5,
        )
        self.opened_t = self.clock()
        if self.verbose:
            self.log(f"-> connected {self.url}")
        self._reader_task = asyncio.create_task(self._reader())

    async def close(self):
        if self._mic_task:
            self._mic_task.cancel()
            try:
                await self._mic_task
            except (asyncio.CancelledError, ConnectionClosed):
                pass
            self._mic_task = None
        if self.ws is not None:
            try:
                await self.ws.close()
            except Exception:  # noqa: BLE001, S110 - closing is best effort
                pass
        if self._reader_task:
            try:
                await asyncio.wait_for(self._reader_task, 5)
            except (TimeoutError, asyncio.CancelledError):
                self._reader_task.cancel()
        if self.verbose:
            self.log("-> closed")

    async def _reader(self):
        try:
            async for message in self.ws:
                self._absorb(message)
        except ConnectionClosed:
            pass
        except Exception as exc:  # noqa: BLE001 - report and stop reading
            self.close_info = f"reader error: {exc!r}"
        finally:
            self.closed = True
            if not self.close_info and self.ws is not None:
                self.close_info = f"code={self.ws.close_code} reason={self.ws.close_reason!r}"
            self._notify()

    def _absorb(self, message):
        t = self.clock()
        if isinstance(message, (bytes, bytearray, memoryview)):
            ev = Event(len(self.events), t, BINARY_AUDIO, BINARY_AUDIO, {}, len(message))
        else:
            try:
                data = json.loads(message)
                if not isinstance(data, dict):
                    data = {"type": "<non-object json>"}
            except ValueError:
                data = {"type": "<non-json text>", "text": str(message)[:200]}
            raw = str(data.get("type", ""))
            norm = EVENT_ALIASES.get(raw, raw)
            nbytes = b64_decoded_len(str(data.get("delta") or "")) if norm == AUDIO_DELTA else 0
            ev = Event(len(self.events), t, norm, raw, data, nbytes)
        self.events.append(ev)

        if ev.type == "error":
            print(
                f"[{t:8.3f}] conn#{self.conn_no} ERROR event: "
                f"{json.dumps(ev.data, ensure_ascii=False)[:1500]}",
                flush=True,
            )
        elif self.verbose:
            self.log(f"<- {self._describe(ev)}")
        self._notify()

    @staticmethod
    def _describe(ev: Event) -> str:
        name = ev.raw_type if ev.raw_type == ev.type else f"{ev.raw_type} (= {ev.type})"
        if ev.is_audio:
            return f"{name} ({ev.audio_bytes / BYTES_PER_SECOND:.3f} s audio)"
        if ev.type == TRANSCRIPTION_DONE:
            return f"{name} transcript={str(ev.data.get('transcript') or '')!r}"
        if ev.type == "vision.response":
            return f"{name} ({len(str(ev.data.get('text') or ''))} chars)"
        if ev.type in ("response.created", "response.done") and ev.response_id:
            response = ev.data.get("response")
            status = response.get("status") if isinstance(response, dict) else None
            return f"{name} id={ev.response_id} status={status}"
        return name

    # Waiting
    def _notify(self):
        old = self._changed
        self._changed = asyncio.Event()
        old.set()

    async def wait_change(self, timeout: float):
        if timeout <= 0:
            return
        changed = self._changed
        try:
            await asyncio.wait_for(changed.wait(), timeout)
        except TimeoutError:
            pass

    async def wait_for(self, pred: Callable[[Event], bool], timeout: float,
                       start: int = 0) -> Event | None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        idx = start
        while True:
            while idx < len(self.events):
                ev = self.events[idx]
                idx += 1
                if pred(ev):
                    return ev
            if self.closed:
                return None
            remaining = deadline - loop.time()
            if remaining <= 0:
                return None
            await self.wait_change(remaining)

    async def wait_until(self, cond: Callable[[], object], timeout: float):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            result = cond()
            if result:
                return result
            if self.closed:
                return None
            remaining = deadline - loop.time()
            if remaining <= 0:
                return None
            await self.wait_change(remaining)

    # Sending
    async def send_json(self, payload: dict, note: str = ""):
        await self.ws.send(json.dumps(payload))
        if self.verbose:
            self.log(f"-> {payload.get('type')}{(' ' + note) if note else ''}")

    async def drain_mic(self, timeout: float = 5.0):
        """Wait until queued utterance audio (including trailing silence) has been sent."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while self._segments and not self.closed and loop.time() < deadline:
            await asyncio.sleep(0.05)

    def start_mic(self):
        if self._mic_task is None:
            self._mic_task = asyncio.create_task(self._mic_loop())

    def queue_speech(self, pcm: bytes, label: str, *, preempt: bool = False) -> Utterance:
        """Queue an utterance: the fixture in 100 ms chunks, then 1.5 s of silence."""
        utt = Utterance(label)
        if preempt and self._segments:
            dropped = 0
            for _chunk, other, _kinds in self._segments:
                if other is not None and not other.ended.is_set():
                    other.preempted = True
                    other.ended.set()
                dropped += 1
            self._segments.clear()
            if self.verbose:
                self.log(f"-> dropped {dropped} pending mic chunks (interrupting)")

        chunks = [pcm[i:i + CHUNK_BYTES] for i in range(0, len(pcm), CHUNK_BYTES)]
        for i, chunk in enumerate(chunks):
            kinds: tuple[str, ...] = ()
            if i == 0:
                kinds += ("start",)
            if i == len(chunks) - 1:
                kinds += ("end",)
            self._segments.append((chunk, utt, kinds))
        silence_chunks = round(TRAILING_SILENCE_S * 1000 / CHUNK_MS)
        for i in range(silence_chunks):
            kinds = ("done",) if i == silence_chunks - 1 else ()
            self._segments.append((bytes(CHUNK_BYTES), utt, kinds))
        return utt

    def _mark(self, utt: Utterance, kinds: tuple[str, ...], t: float):
        for kind in kinds:
            if kind == "start":
                utt.start_t = t
                if self.verbose:
                    self.log(f"-> speech start: {utt.label}")
            elif kind == "end":
                utt.end_t = t
                if self.verbose:
                    self.log(f"-> last speech byte sent: {utt.label}")
            elif kind == "done":
                utt.done_t = t
                utt.ended.set()
                if self.verbose:
                    self.log(f"-> trailing {TRAILING_SILENCE_S:g} s silence sent: {utt.label}")

    async def _mic_loop(self):
        loop = asyncio.get_running_loop()
        silence = bytes(CHUNK_BYTES)
        next_t = loop.time()
        try:
            while not self.closed:
                if self._segments:
                    chunk, utt, kinds = self._segments.popleft()
                elif self.idle_audio:
                    chunk, utt, kinds = silence, None, ()
                else:
                    chunk, utt, kinds = None, None, ()

                if chunk is not None:
                    await self.ws.send(chunk)
                    if utt is not None and kinds:
                        self._mark(utt, kinds, self.clock())
                    step = len(chunk) / BYTES_PER_SECOND
                else:
                    step = CHUNK_MS / 1000

                next_t += step
                delay = next_t - loop.time()
                if delay > 0:
                    await asyncio.sleep(delay)
                elif delay < -0.25:
                    next_t = loop.time()  # fell far behind: resync rather than burst
        except ConnectionClosed:
            pass


# ─── Checks ────────────────────────────────────────────────────────────


async def wait_ready(session: AppSession, mode: str, ready_timeout: float) -> CheckResult:
    """Wait for connection.ready (and session.updated in realtime mode)."""
    name = f"conn#{session.conn_no} ready"
    ev = await session.wait_for(
        lambda e: e.type in ("connection.ready", "error"), ready_timeout, 0
    )
    if ev is None:
        why = f"connection closed ({session.close_info})" if session.closed else \
            f"no connection.ready within {ready_timeout:g} s"
        return CheckResult(name, False, why)
    if ev.type == "error":
        return CheckResult(name, False, "error event before connection.ready (printed above)")
    detail = f"connection.ready {ev.t - (session.opened_t or 0.0):.2f} s after the socket opened"
    if mode == "realtime":
        upd = await session.wait_for(lambda e: e.type in ("session.updated", "error"), 10, 0)
        if upd is None or upd.type != "session.updated":
            print(f"WARN conn#{session.conn_no}: no session.updated within 10 s after connect; "
                  "the realtime session may be running on server defaults")
        else:
            detail += "; session.updated received"
    return CheckResult(name, True, detail)


async def check_normal_turn(session: AppSession, pcm: bytes, name: str, *,
                            mode: str, timeout: float, show_text: bool) -> CheckResult:
    realtime = mode == "realtime"
    spec = {
        "require_vad": realtime,
        "require_transcript_done": realtime,
        "min_audio_s": 1.0 if realtime else 0.0,
    }
    start = len(session.events)
    utt = session.queue_speech(pcm, "speech_normal.pcm")

    def complete():
        st = analyze_turn(session.events, start)
        return st if not turn_missing(st, **spec) else None

    await session.wait_until(complete, timeout)
    st = analyze_turn(session.events, start)
    missing = turn_missing(st, **spec)

    ref = utt.end_t
    latency = (st.first_audio_t - ref) if (st.first_audio_t is not None and ref is not None) else None
    latest = st.latest
    metrics = {
        "latency_s": round(latency, 3) if latency is not None else None,
        "speech_end_to_speech_stopped_s": _delta(st.speech_stopped_t, ref),
        "speech_end_to_transcription_s": _delta(st.transcription_t, ref),
        "speech_end_to_response_created_s": _delta(st.responses[0].created_t if st.responses else None, ref),
        "speech_end_to_first_audio_s": _delta(st.first_audio_t, ref),
        "speech_end_to_response_done_s": _delta(latest.done_t if latest else None, ref),
        "assistant_audio_s": round(st.audio_s, 3),
        "responses": len(st.responses),
        "errors": len(st.errors),
    }
    transcript = " | ".join(st.transcripts)
    timing = (
        f"from end of speech: speech_stopped {fmt_rel(st.speech_stopped_t, ref)}, "
        f"transcription {fmt_rel(st.transcription_t, ref)}, "
        f"response.created {fmt_rel(st.responses[0].created_t if st.responses else None, ref)}, "
        f"first audio {fmt_rel(st.first_audio_t, ref)}, "
        f"response.done {fmt_rel(latest.done_t if latest else None, ref)}"
    )
    parts = [
        f"transcript={transcript!r}",
        f"assistant audio {st.audio_s:.2f} s",
        f"latency {latency:.2f} s" if latency is not None else "latency n/a",
        timing,
    ]
    if latest is not None and latest.status:
        parts.append(f"status={latest.status}")
    if len(st.responses) > 1:
        parts.append(f"{len(st.responses)} responses in turn")

    ok = not missing and not st.errors
    if missing:
        parts.insert(0, f"missing within {timeout:g} s: {', '.join(missing)}")
    if st.errors:
        parts.insert(0, f"{len(st.errors)} error event(s)")
    if session.closed:
        parts.append(f"connection closed ({session.close_info})")
    result = CheckResult(name, ok, "; ".join(parts), metrics)

    reply = latest.text if latest is not None else ""
    if reply:
        markers = refusal_markers(reply)
        print(f"INFO {name}: assistant reply {len(reply)} chars; refusal markers: "
              f"{', '.join(markers) if markers else 'none'} (advisory in-character check)")
        if show_text:
            print(f"TEXT {name}: assistant: {reply}")
    return result


def _delta(value: float | None, ref: float | None) -> float | None:
    if value is None or ref is None:
        return None
    return round(value - ref, 3)


async def check_barge_in(session: AppSession, pcm: bytes, *, timeout: float) -> CheckResult:
    name = "barge-in"
    start = len(session.events)
    session.queue_speech(pcm, "speech_normal.pcm (turn A)")

    created_a = await session.wait_for(lambda e: e.type == "response.created", timeout, start)
    if created_a is None:
        return CheckResult(name, False, f"turn A: no response.created within {timeout:g} s")
    a_id = created_a.response_id
    audio_a = await session.wait_for(
        lambda e: e.is_audio and (not a_id or not e.response_id or e.response_id == a_id),
        timeout, created_a.index + 1,
    )
    if audio_a is None:
        return CheckResult(name, False, f"turn A: no assistant audio within {timeout:g} s")

    barge_idx = len(session.events)
    utt_b = session.queue_speech(pcm, "speech_normal.pcm (barge-in)", preempt=True)
    print(f"INFO barge-in: turn A audio started at t={audio_a.t:.3f}; interrupting now")

    def new_response_done():
        started = next((e for e in session.events[barge_idx:] if e.type == SPEECH_STARTED), None)
        if started is None:
            return None
        for resp in summarize_responses(session.events, started.index):
            if a_id and resp.rid == a_id:
                continue
            if resp.done_t is not None and resp.audio_bytes > 0:
                return started, resp
        return None

    found = await session.wait_until(new_response_done, timeout)
    errors = [e for e in session.events[start:] if e.type == "error"]

    a_resp = next((r for r in summarize_responses(session.events, created_a.index)
                   if r.index == created_a.index), None)
    started = next((e for e in session.events[barge_idx:] if e.type == SPEECH_STARTED), None)
    a_active = None
    if a_resp is not None and started is not None:
        a_active = a_resp.done_index is None or a_resp.done_index > started.index

    parts = []
    if found is None:
        if started is None:
            parts.append(f"no {SPEECH_STARTED} for the barge-in speech within {timeout:g} s")
        else:
            parts.append(f"no new response with audio and response.done within {timeout:g} s")
    else:
        _, resp_b = found
        parts.append(
            f"new response {resp_b.rid or '(no id)'} audio {resp_b.audio_s:.2f} s, "
            f"created {fmt_rel(resp_b.created_t, utt_b.end_t)} after barge-in speech end"
        )
    if a_resp is not None:
        parts.append(f"turn A response status={a_resp.status or 'n/a'}, audio {a_resp.audio_s:.2f} s")
    if a_active is not None:
        parts.append("turn A response still streaming when speech_started arrived: "
                     + ("yes (cancel path)" if a_active else "no (already complete)"))
    if errors:
        parts.insert(0, f"{len(errors)} error event(s)")
    if session.closed:
        parts.append(f"connection closed ({session.close_info})")
    return CheckResult(name, found is not None and not errors, "; ".join(parts),
                       {"turn_a_active_at_barge_in": a_active, "errors": len(errors)})


async def check_vision(session: AppSession, pcm: bytes, jpeg_b64: str, *,
                       turn_timeout: float, vision_timeout: float,
                       show_text: bool) -> CheckResult:
    name = "vision"
    start = len(session.events)
    session.queue_speech(pcm, "speech_vision.pcm")

    tr = await session.wait_for(
        lambda e: e.type == TRANSCRIPTION_DONE and str(e.data.get("transcript") or "").strip(),
        turn_timeout, start,
    )
    if tr is None:
        return CheckResult(name, False, f"no non-empty {TRANSCRIPTION_DONE} within {turn_timeout:g} s")
    transcript = str(tr.data.get("transcript"))
    if not contains_vision_trigger(transcript):
        return CheckResult(name, False, f"transcript {transcript!r} has no vision trigger phrase, "
                                        "so the browser would not send vision.query")

    # Exactly what GrokWebSocketClient.sendVisionQuery() sends.
    q_idx = len(session.events)
    await session.send_json({"type": "vision.query", "image": jpeg_b64, "query": transcript},
                            note=f"(image {len(jpeg_b64)} base64 chars, query={transcript!r})")
    q_t = session.clock()

    vr = await session.wait_for(lambda e: e.type == "vision.response", vision_timeout, q_idx)
    errors = [e for e in session.events[start:] if e.type == "error"]
    if vr is None:
        detail = f"no vision.response within {vision_timeout:g} s of vision.query"
        if errors:
            detail = f"{len(errors)} error event(s); " + detail
        return CheckResult(name, False, detail)
    text = str(vr.data.get("text") or "")
    if not text.strip() or text.strip() in VISION_FAILURE_TEXTS:
        return CheckResult(name, False, f"vision.response is empty or the server's failure text: {text!r}")

    def spoken_response():
        for resp in summarize_responses(session.events, vr.index + 1):
            if resp.done_t is not None and resp.audio_bytes > 0:
                return resp
        return None

    resp = await session.wait_until(spoken_response, vision_timeout)
    if resp is not None and resp.transcript_done_t is None:
        # The output transcript's done event normally precedes response.done;
        # allow it a moment in case it trails.
        def transcript_done():
            for later in summarize_responses(session.events, vr.index + 1):
                if later.index == resp.index and later.transcript_done_t is not None:
                    return later
            return None

        resp = await session.wait_until(transcript_done, 3.0) or resp
    errors = [e for e in session.events[start:] if e.type == "error"]

    mentions_apple = "apple" in text.lower()
    parts = [
        f"transcript={transcript!r}",
        (f"vision.response {len(text)} chars after {vr.t - q_t:.2f} s (mentions 'apple': "
         f"{'yes' if mentions_apple else 'no'})"),
    ]
    content_ok = False
    markers: list[str] = []
    expected = fixture_words(text)
    named: list[str] = []
    status = None
    if resp is None:
        parts.insert(0, f"no response with assistant audio and response.done within "
                        f"{vision_timeout:g} s after vision.response")
    else:
        status = resp.status
        parts.append(f"spoken response audio {resp.audio_s:.2f} s, status={status or 'n/a'}, "
                     f"response.done {resp.done_t - vr.t:.2f} s after vision.response")
        reply = resp.text.strip()
        markers = cant_see_markers(reply)
        named = fixture_words(reply)
        problems = vision_reply_problems(reply, markers, expected, named, status)
        content_ok = not problems
        if problems:
            parts[0:0] = problems
        else:
            parts.append(f"spoken reply {len(reply)} chars, no can't-see phrase, names "
                         + (", ".join(named) if expected else "n/a (gate not applied)"))
        shown = reply if len(reply) <= VISION_REPLY_PRINT_CHARS \
            else reply[:VISION_REPLY_PRINT_CHARS - 3] + "..."
        print(f"TEXT vision: spoken reply: {shown!r}")
        if not expected:
            print("INFO vision: vision.response names none of the fixture words "
                  f"({', '.join(VISION_FIXTURE_WORDS)}), so the fixture-word gate was not applied")
    if errors:
        parts.insert(0, f"{len(errors)} error event(s)")
    if session.closed:
        parts.append(f"connection closed ({session.close_info})")
    if show_text:
        print(f"TEXT vision: vision.response: {text}")
    return CheckResult(name, resp is not None and content_ok and not errors, "; ".join(parts),
                       {"vision_latency_s": round(vr.t - q_t, 3), "errors": len(errors),
                        "spoken_reply_status": status,
                        "spoken_reply_cant_see_markers": markers,
                        "vision_response_fixture_words": expected,
                        "spoken_reply_fixture_words": named})


def vision_reply_problems(reply: str, markers: list[str], expected: list[str],
                          named: list[str], status: str | None) -> list[str]:
    """Why the spoken vision reply fails the content gate; empty when it passes.

    ``markers`` are its ``cant_see_markers()``, ``expected`` and ``named`` the
    ``fixture_words()`` of ``vision.response`` and of the reply. ``status`` is
    the reply's ``response.done`` status (None when the event carried none).
    """
    problems = []
    if not reply:
        problems.append("spoken reply has no transcript, so the content check could not run")
    else:
        if markers:
            problems.append(f"spoken reply says it cannot see ({', '.join(markers)})")
        if expected and not named:
            problems.append("spoken reply names none of the fixture words "
                            f"({', '.join(VISION_FIXTURE_WORDS)}) although vision.response "
                            f"names {', '.join(expected)}")
    if status not in (None, "completed"):
        problems.append(f"spoken response status={status}, not completed")
    return problems


# ─── Runner ────────────────────────────────────────────────────────────


def print_result(result: CheckResult):
    print(f"{'PASS' if result.ok else 'FAIL'} {result.name}: {result.detail}", flush=True)


def event_name_summary(session: AppSession) -> str:
    counts = collections.Counter(ev.raw_type for ev in session.events)
    return ", ".join(f"{name} x{count}" for name, count in counts.items())


def load_fixture(path: Path) -> bytes:
    if not path.exists():
        print(f"ERROR fixture missing: {path} (recorded by scripts/probe_xai.py, plan A0 step 6)")
        sys.exit(2)
    return path.read_bytes()


async def run(args) -> int:
    loop = asyncio.get_running_loop()
    t0 = loop.time()

    def clock() -> float:
        return loop.time() - t0

    fixture_dir = Path(args.fixtures_dir)
    speech_normal = load_fixture(fixture_dir / "speech_normal.pcm")
    checks = [c.strip() for c in args.checks.split(",") if c.strip()] if args.checks else (
        ["normal", "barge-in", "vision"] if args.mode == "realtime" else ["normal"]
    )
    valid = {"normal", "barge-in", "vision"} if args.mode == "realtime" else {"normal"}
    unknown = [c for c in checks if c not in valid]
    if unknown:
        print(f"ERROR unsupported --checks for mode {args.mode}: {', '.join(unknown)} "
              f"(valid: {', '.join(sorted(valid))})")
        return 2
    speech_vision = load_fixture(fixture_dir / "speech_vision.pcm") if "vision" in checks else b""
    jpeg_b64 = base64.b64encode(load_fixture(fixture_dir / "vision.jpg")).decode("ascii") \
        if "vision" in checks else ""

    port, port_source = resolve_port(args.port)
    url = f"ws://{args.host}:{port}/ws?language={args.language}&mode={MODE_PARAMS[args.mode]}"
    turn_timeout = args.turn_timeout or (20.0 if args.mode == "realtime" else 60.0)
    repeat = max(1, args.repeat) if "normal" in checks else 0
    connections = max(repeat, 1)

    print(f"smoke_ws: mode={args.mode} url={url} (port from {port_source}) checks={','.join(checks)} "
          f"repeat={repeat} turn_timeout={turn_timeout:g}s dynamic_bg={'on' if args.dynamic_bg else 'off'} "
          f"idle_audio={'on' if args.idle_audio else 'off'}", flush=True)
    print(f"smoke_ws: speech_normal.pcm {len(speech_normal) / BYTES_PER_SECOND:.2f} s, "
          f"sent in {CHUNK_MS} ms chunks at real-time pace + {TRAILING_SILENCE_S:g} s silence. "
          "LIVE: this makes billed xAI calls through the server.", flush=True)

    results: list[CheckResult] = []
    sessions: list[AppSession] = []
    latencies: list[float] = []
    aborted = False

    for conn_index in range(connections):
        conn_no = conn_index + 1
        session = AppSession(url, conn_no, clock, verbose=args.verbose, idle_audio=args.idle_audio)
        sessions.append(session)
        try:
            await session.open(timeout=15)
        except Exception as exc:  # noqa: BLE001 - report any connect failure
            result = CheckResult(f"conn#{conn_no} connect", False,
                                 f"could not connect to {url}: {exc!r}. Is the server running?")
            results.append(result)
            print_result(result)
            aborted = True
            break

        try:
            # The browser sends the toggle right after the socket opens.
            await session.send_json({"type": "dynamic_bg.toggle", "enabled": bool(args.dynamic_bg)})
            ready = await wait_ready(session, args.mode, args.ready_timeout)
            if not ready.ok:
                results.append(ready)
                print_result(ready)
                aborted = True
                break
            if args.verbose:
                print_result(ready)

            session.start_mic()
            await asyncio.sleep(args.gap)

            if "normal" in checks:
                name = f"normal turn {conn_no}/{repeat}" if repeat > 1 else "normal turn"
                result = await check_normal_turn(session, speech_normal, name, mode=args.mode,
                                                 timeout=turn_timeout, show_text=args.show_text)
                results.append(result)
                print_result(result)
                if result.metrics.get("latency_s") is not None:
                    latencies.append(result.metrics["latency_s"])

            last = conn_index == connections - 1
            if last and "barge-in" in checks and not session.closed:
                await session.drain_mic()
                await asyncio.sleep(args.gap)
                result = await check_barge_in(session, speech_normal, timeout=max(turn_timeout, 30.0))
                results.append(result)
                print_result(result)

            if last and "vision" in checks and not session.closed:
                await session.drain_mic()
                await asyncio.sleep(args.gap)
                result = await check_vision(session, speech_vision, jpeg_b64,
                                            turn_timeout=turn_timeout,
                                            vision_timeout=args.vision_timeout,
                                            show_text=args.show_text)
                results.append(result)
                print_result(result)

            # Let late events (errors in particular) arrive before closing.
            await asyncio.sleep(args.settle)
        finally:
            await session.close()
            print(f"INFO conn#{conn_no} events seen: {event_name_summary(session)}", flush=True)
        if conn_index < connections - 1:
            await asyncio.sleep(args.gap)

    all_errors = [ev for s in sessions for ev in s.events if ev.type == "error"]
    if not aborted or all_errors:
        err_result = CheckResult(
            "no error events", not all_errors,
            "none received" if not all_errors else
            f"{len(all_errors)} error event(s): " + "; ".join(
                json.dumps(ev.data.get("error", ev.data), ensure_ascii=False)[:300] for ev in all_errors
            ),
        )
        results.append(err_result)
        print_result(err_result)

    median = statistics.median(latencies) if latencies else None
    if "normal" in checks:
        if latencies:
            print("LATENCY end of user speech -> first assistant audio: "
                  + ", ".join(f"turn {i + 1} {v:.3f} s" for i, v in enumerate(latencies))
                  + f"; median {median:.3f} s over {len(latencies)} turn(s)", flush=True)
        else:
            print("LATENCY no turn produced assistant audio; no latency measured", flush=True)

    failed = [r for r in results if not r.ok]
    print(f"RESULT {'PASS' if not failed else 'FAIL'}: {len(results) - len(failed)}/{len(results)} checks passed",
          flush=True)

    if args.json_out:
        out = {
            "mode": args.mode,
            "url": url,
            "checks": [{"name": r.name, "ok": r.ok, "detail": r.detail, "metrics": r.metrics} for r in results],
            "latencies_s": latencies,
            "median_latency_s": median,
        }
        Path(args.json_out).write_text(json.dumps(out, indent=2), encoding="utf-8")

    return 1 if failed else 0


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="End-to-end voice smoke test against the running app's /ws endpoint "
                    "(LIVE, billed xAI calls). See the module docstring for details.",
    )
    parser.add_argument("--mode", choices=sorted(MODE_PARAMS), required=True,
                        help="realtime = mode=realtime_agent, local = mode=local_stt_tts")
    parser.add_argument("--port", type=int, default=None,
                        help="server port (default: PORT from .env, else 8080)")
    parser.add_argument("--host", default="127.0.0.1", help="server host (default 127.0.0.1)")
    parser.add_argument("--language", default="en", help="language query parameter (default en)")
    parser.add_argument("--repeat", type=int, default=1,
                        help="run the normal turn N times, each on a fresh connection, and print "
                             "the median end-of-speech -> first-audio latency")
    parser.add_argument("--checks", default="",
                        help="comma list from normal,barge-in,vision (realtime) or normal (local); "
                             "default: all for the mode")
    parser.add_argument("--turn-timeout", type=float, default=None,
                        help="seconds allowed for a normal turn (default 20 realtime, 60 local)")
    parser.add_argument("--vision-timeout", type=float, default=45.0,
                        help="seconds allowed for vision.response, and again for the spoken reply")
    parser.add_argument("--ready-timeout", type=float, default=120.0,
                        help="seconds to wait for connection.ready (local mode loads Moonshine)")
    parser.add_argument("--gap", type=float, default=1.0,
                        help="idle seconds before each check and between connections")
    parser.add_argument("--settle", type=float, default=1.0,
                        help="seconds to keep listening after the last check before closing")
    parser.add_argument("--dynamic-bg", action="store_true",
                        help="send dynamic_bg.toggle enabled=true (default false: no background calls)")
    parser.add_argument("--no-idle-audio", dest="idle_audio", action="store_false",
                        help="send nothing between utterances instead of continuous silence")
    parser.add_argument("--fixtures-dir", default=str(DEFAULT_FIXTURE_DIR),
                        help="directory with speech_normal.pcm, speech_vision.pcm, vision.jpg")
    parser.add_argument("--show-text", action="store_true",
                        help="print assistant reply text (persona content; off by default)")
    parser.add_argument("--json-out", default="", help="also write the results to this JSON file")
    parser.add_argument("--verbose", action="store_true",
                        help="print every event and client action with a relative timestamp")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    args = parse_args(argv)
    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        print("RESULT FAIL: interrupted")
        return 1


if __name__ == "__main__":
    sys.exit(main())
