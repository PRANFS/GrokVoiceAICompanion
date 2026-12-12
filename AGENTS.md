# AGENTS.md — Grok Voice AI Companion

> **Project**: Grok Voice AI Companion  
> **Purpose**: Real-time voice-first AI companion with a Live2D avatar or an AI-generated 2D character, powered by xAI Grok APIs.  
> **Tech Stack**: Python (FastAPI), Vanilla JS + PixiJS 7 + Live2D Cubism 4, WebGL1 (vendored Anime2.5DRig for custom characters), WebSockets, Web Audio API.

This document provides the high-level overview and architecture for anyone (or any agent) working on the codebase.

---

## 1. High-Level Project Overview

**Grok Voice AI Companion** is a browser-based interactive voice companion application. It lets users have natural spoken conversations with a highly customizable anime-style avatar backed by xAI's Grok models: the Live2D Kei model, or a 2D character the user generates from a text description.

### Core Value Proposition
- **Two voice pipelines** (user-switchable at runtime):
  1. **Grok Voice Agent (default)** — True low-latency bidirectional realtime voice (`grok-voice-3.0`).
  2. **STT/TTS Mode** — Local streaming STT (Moonshine) + `grok-4.6` chat through the Responses API (reasoning effort `low`) + Grok streaming TTS. Billed per reply instead of per connected minute, so usually cheaper for long sessions, especially with pauses (English-only).
- Rich **Live2D avatar** with believable idle behavior + vowel-driven lip sync.
- **Custom 2D characters** — The user describes a character, picks one of the Grok Imagine portraits (two by default), and See-Through splits it into layers; the vendored Anime2.5DRig rig animates it in the browser (idle, blinks, pointer tracking, hair physics, lip sync in both pipelines, mood expressions).
- **Vision** — The avatar can "see" the user's webcam when the user says phrases like "look at this".
- **Dynamic AI-generated backgrounds** that react to conversation mood/topic (powered by Grok Imagine Image 2.0). The same topic analysis drives the character's mood expressions.
- Full **multi-language support** (24 languages) in realtime mode with automatic English subtitles.
- Deep **personality customization** persisted across restarts.

All model IDs live in one configuration block in `app/xai_client.py` and can be overridden from `.env` (`XAI_CHAT_MODEL`, `XAI_CHAT_REASONING_EFFORT`, `XAI_VOICE_MODEL`, `XAI_VOICE_REASONING_EFFORT`, `XAI_IMAGE_MODEL`, `XAI_BACKGROUND_RESOLUTION`; see `.env.example`).

The project is a mature, feature-rich prototype/demo rather than a production service. It is designed for personal/local use.

---

## 2. System Architecture

```
┌──────────────────────────────────────────────────────────────────────────────┐
│                              BROWSER (Frontend)                              │
│  ┌──────────────────┐   ┌───────────────────────────────┐                    │
│  │  Live2D Avatar   │◄──│  live2d-avatar.js             │                    │
│  │  (PixiJS 7 +     │   │  - Vowel morph targets        │                    │
│  │   Cubism 4)      │   │  - Breathing, blinks, eyes    │                    │
│  └──────────────────┘   │  - pause()/resume()           │                    │
│                         └───────────────────────────────┘                    │
│  ┌──────────────────┐   ┌───────────────────────────────┐   ┌─────────────┐  │
│  │ Custom character │◄──│  character-avatar.js          │◄──│ PSD worker  │  │
│  │ #character-canvas│   │  character-rig-core.js        │   │ (ag-psd +   │  │
│  │ (own WebGL1)     │   │  vendor/anime25drig/ renderer │   │  rigger.js) │  │
│  └──────────────────┘   └───────────────────────────────┘   └─────────────┘  │
│           ▲ activeAvatar.setLipSync(value, vowel), activeAvatar.setMood?(m)  │
│           │                                                                  │
│  ┌────────┴──────────────────────────────────────────────────────────────┐   │
│  │                        app.js (Orchestration)                         │   │
│  │  - Pipeline mode switching (localStorage pipeline_mode)               │   │
│  │  - Active avatar: Live2D or a character (avatar_selection)            │   │
│  │  - Personality modal + /voices + /personality                         │   │
│  │  - Transcript UI, dynamic BG updates, vision indicator, notices       │   │
│  └──────────────┬──────────────────────────────────────┬─────────────────┘   │
│                 │                                      │                     │
│  ┌──────────────▼────────────────────┐  ┌──────────────▼─────────────────┐   │
│  │  websocket-client.js              │  │  character-creator.js          │   │
│  │  • Mic capture (24kHz PCM16)      │  │  • Create Character modal      │   │
│  │  • Playback queue + vowel         │  │  • My characters list          │   │
│  │    formant analysis               │  │  • /characters API + polling   │   │
│  │  • Vision trigger + audio hold    │  │  • Tuning import (B8)          │   │
│  │  • Webcam capture (JPEG base64)   │  └──────────────┬─────────────────┘   │
│  │  • Old + current event names      │                 │                     │
│  └──────────────┬────────────────────┘                 │                     │
└─────────────────┼──────────────────────────────────────┼─────────────────────┘
                  │ WebSocket (/ws?language=xx&mode=yy)  │ HTTP JSON /characters
                  │ Binary PCM + JSON control messages   │ + /character-files
┌─────────────────▼──────────────────────────────────────▼─────────────────────┐
│                           FastAPI Backend (app/)                             │
│  main.py: /ws endpoint + relay factory, lifespan, CrossSiteWriteGuard,       │
│           /health /config /personality /voices, static mounts                │
│  ┌──────────────────────────────┐   ┌──────────────────────────────┐         │
│  │  GrokRelay  (main.py)        │   │  LocalPipelineRelay (main.py)│         │
│  │  (Realtime Agent Mode)       │   │  (STT/TTS Mode)              │         │
│  │  • Proxies to Grok Realtime  │   │  • Moonshine Transcriber     │         │
│  │    WS (grok-voice-3.0)       │   │  • grok-4.6 via Responses API│         │
│  │  • session.update + VAD      │   │  • Grok TTS WS streaming     │         │
│  │  • Event-name aliasing       │   │  • Conversation history      │         │
│  │  • Guarded response.cancel   │   │    (bounded to 16 messages)  │         │
│  │  • Tools: web_search/x_search│   │                              │         │
│  │  • Vision injection          │   │                              │         │
│  └──────────────┬───────────────┘   └──────────────┬───────────────┘         │
│                 │       ┌──────────────────────────▼───────────────────┐     │
│                 │       │  xai_client.py: model IDs, URLs, API key,    │     │
│                 │       │  grok_respond (Responses), generate_image,   │     │
│                 │       │  shared httpx client (opened by lifespan)    │     │
│                 │       └──────────────────────────▲───────────────────┘     │
│  ┌──────────────┼──────────────────────────────────┴───────────────────┐     │
│  │  characters.py (APIRouter /characters): portraits + image checks,   │     │
│  │                job runner (one decomposition at a time), fake mode  │     │
│  │  character_store.py: characters/ on disk (atomic JSON, ID checks)   │     │
│  │  decomposer.py: SeeThroughDecomposer (gradio_client, /inference)    │     │
│  └──────────────┼──────────────────────────────────┬───────────────────┘     │
└─────────────────┼──────────────────────────────────┼─────────────────────────┘
                  │ HTTPS + WSS (relays, xai_client) │ Gradio API (decomposer)
┌─────────────────▼───────────────────┐  ┌───────────▼─────────────────────────┐
│  xAI APIs (https://api.x.ai/v1)     │  │  See-Through (Gradio /inference)    │
│  • Realtime WS  grok-voice-3.0      │  │  • HF Space 24yearsold/see-through- │
│  • POST /responses  grok-4.6        │  │    demo (ZeroGPU, HF_TOKEN)         │
│  • POST /images/generations         │  │  • or your own GPU server           │
│      grok-imagine-image-2.0         │  │    (SEETHROUGH_URL)                 │
│  • TTS WS /tts                      │  └─────────────────────────────────────┘
│  + Moonshine STT (local, no API)    │
└─────────────────────────────────────┘
```

### 2.1 Two Pipeline Modes — Detailed Comparison

| Aspect                    | Realtime Agent (`realtime_agent`)                  | Local STT/TTS (`local_stt_tts`)                     |
|---------------------------|----------------------------------------------------|-----------------------------------------------------|
| **Latency**               | Lowest (true streaming; about 1.5 s from end of speech to first audio in the smoke test) | Higher (turn-based; about 5–9 s in testing, because the whole reply is generated before TTS starts) |
| **Cost**                  | $0.08 / connected minute, plus $0.004 per text input | `grok-4.6` $2.00 in / $6.00 out per 1M tokens (always reasons) + TTS $15.00 per 1M characters; about $0.01 per short turn in testing |
| **Languages**             | 24 (full)                                          | English only (hardcoded)                            |
| **Listening Style**       | Push-to-talk (mic button or Space)                 | Always listening (auto-starts)                      |
| **STT**                   | Grok server-side (`server_vad`, threshold 0.2)     | Moonshine English Medium Streaming (local)          |
| **LLM**                   | Embedded in `grok-voice-3.0` (`reasoning.effort` `high`) | `grok-4.6` via `POST /v1/responses`, `reasoning.effort` `low`, `store: false` |
| **TTS**                   | Grok Realtime output (`response.output_audio.delta`) | Separate Grok TTS WS (`/v1/tts`), re-emitted as `response.output_audio.delta` |
| **Tools**                 | `web_search` + `x_search` in session ($5 per 1k calls) | None (chat only)                                 |
| **Vision**                | Full support (audio hold + guarded cancels)        | Full support                                        |
| **Dynamic Backgrounds**   | Yes                                                | Yes                                                 |
| **Custom characters**     | Yes (lip sync, moods)                              | Yes (lip sync, moods)                               |
| **Mic Button**            | Visible + functional                               | Hidden (always-on behavior)                         |

Vision, background topic checks and the character image checks also use `grok-4.6` through the Responses API. Backgrounds and character portraits use `grok-imagine-image-2.0` ($0.06 per image at 2k, $0.04 at 1k). Prices are from the xAI docs as read on 2026-12-10.

**Mode switching** is handled entirely client-side in `app.js` + query param `?mode=...` on the WS connection. Server validates the mode.

---

## 3. Key Subsystems & Data Flows

### 3.1 Live2D Lip Sync (Client-Side Only)
- **Why client-side?** Grok Realtime returns raw PCM; no phoneme stream.
- Implementation: `websocket-client.js:analyzeVowelFromAudio()` performs lightweight formant analysis (zero-crossing rate + high-frequency energy ratio) on every playback buffer.
- Maps to 5 Live2D parameters on the special `kei_vowels_pro` model: `ParamA/I/U/E/O`.
- Smoothing + semi-binary open/close logic in `live2d-avatar.js:setLipSync()`.
- `app.js` sends lip sync to `activeAvatar`, so a custom character receives the same `setLipSync(value, vowel)` calls (section 3.6).
- **Limitation**: Custom models usually lack these exact vowel parameters → lip sync degrades (documented in README).

### 3.2 Vision System (The "Audio Hold" Trick)
This is one of the most sophisticated parts of the frontend:

1. User finishes speaking → `input_audio_buffer.speech_stopped` arrives.
2. Client immediately enters **holding mode** (`_startHoldingAudio`): all incoming AI audio deltas (`response.output_audio.delta`) + transcripts are buffered instead of played. A 3 s safety timeout releases the buffer if no user transcript arrives.
3. When user's final transcript arrives (`conversation.item.input_audio_transcription.completed`):
   - If it contains any of `visionTriggers` → **discard** held audio, set `visionSuppressing = true`, flush the playback queue, capture webcam frame, send `vision.query`.
   - Otherwise the held audio is released for playback.
4. Backend, realtime mode (`GrokRelay`):
   1. **Guarded cancel**: `_cancel_in_flight_response("Vision query")` sends `response.cancel` only while a response is in flight (section 4), then cancels the pending background task and resets the response state.
   2. `analyze_vision_query()` sends the frame to `grok-4.6` through the Responses API (`input_image` data URL, `detail: "auto"`, temperature 0.7, 30 s timeout). On failure it returns one of the two apology strings in `VISION_FAILURE_TEXTS`.
   3. **Stale-response cancel**: a reply to the trigger phrase whose `response.created` arrived during the analysis is cancelled too (`"Vision query (stale response)"`, also guarded). The analysis took about 3 to 12 s in the live smoke runs. The cancel keeps that reply from colliding with the injected `response.create`. Grok can still send audio for it while the cancel is on its way, and `vision.response` goes out at once, which lifts the browser's suppression. So the relay drops the audio of every cancelled reply (see "Cancelled-response bookkeeping" below), and that audio cannot play before the vision reply. The stale cancel never fired in the live smoke runs; this path is covered by unit tests only.
   4. Sends `vision.response`, then the two events from the pure `build_vision_injection()`, so the avatar speaks about the image:
      - First, a synthetic user message (`conversation.item.create`, one `input_text` part) that **carries the analysis itself**. `build_vision_context_text()` writes it as `[The user is showing you something on their webcam and asked: "<query>". You can see it. What the camera shows: <analysis> Answer them about it in character, …; 2-3 short sentences.]`. Speech tags such as `[giggle]` are stripped from the analysis. Non-English sessions get " Answer in <language> only." at the end. If the analysis failed (a `VISION_FAILURE_TEXTS` string, or empty), the item says the image could not be analyzed and asks the avatar to say so in character.
      - Then `response.create`, whose `instructions` are the persona, the language instruction and a short vision note.
      - **Do not move the analysis back into `response.instructions` alone.** On `grok-voice-3.0`, the final verifier's two live runs put the analysis only there, and the spoken reply said the avatar could not make the object out or could not see the webcam. With the analysis in the item, 3 of 3 live runs described the apple. `scripts/smoke_ws.py` now fails a spoken reply that says it cannot see, or that names none of the fixture words (apple, red, fruit) when the analysis names one.
      - The cancelled trigger reply (if any) stays in the realtime conversation. Deleting it (`conversation.item.delete`) was not needed.
5. Backend, local mode (`LocalPipelineRelay._handle_vision_query`): cancels the active response task, runs the same analysis, sends `vision.response`, then speaks the analysis as the assistant reply (`assistant_override`), so the history stays coherent.
6. On `vision.response` → client releases suppression and stops the webcam (privacy).

**Cancelled-response bookkeeping.** Every response the relay cancels (barge-in, vision, stale) is recorded in `GrokRelay.cancelled_response_ids` (plus the `active_response_key` for a response that carried no id). Audio that Grok sent for it before the cancel arrived is **dropped**, not forwarded: `response.output_audio.delta` whose response id is in the set, and binary frames (which carry no id) while the set is non-empty and no other response is in flight. Without this, the audio would play over the user after a barge-in, and before the vision reply after the stale-response cancel. Its trailing transcript events and its `response.done` (status `cancelled`) are still forwarded to the browser unchanged, but they do not rebuild the transcript state or queue a background/mood update for a reply the user never heard. After a stale-response cancel, that reply's text could therefore still appear in the transcript panel (not seen live). A `response.done` with status `cancelled` from the server is treated the same way. An id leaves the set on its `response.done`, or when a new `response.created` reuses the key.

The hold depends on the order `speech_stopped` → `transcription.completed` → `response.created`. Probe V2 (A0) showed `grok-voice-3.0` emits the transcription event without any `audio.input.transcription` block in the session, in that order. Local mode produces the same order (section 4, Moonshine callbacks).

This prevents the AI from saying "I can't see you" before the vision result is ready.

### 3.3 Dynamic Background Generation
- Triggered from assistant transcripts (both pipelines). Realtime: queued early once a reply reaches `REALTIME_BG_MIN_CHARS = 90` or a sentence end at 35+ chars (`REALTIME_BG_MIN_SENTENCE_CHARS`), otherwise at `response.done`. Local: when the reply text is ready. Cancelled replies queue nothing (section 3.2).
- `analyze_topic_change()` (server) calls `grok-4.6` through `xai_client.grok_respond` with `TOPIC_ANALYZER_PROMPT` (temperature 0.3, 15 s timeout), parses the JSON with `xai_client.parse_json_reply`, and returns `(changed, topic, mood)`. Any failure returns `(False, "", "")`.
- If changed, `update_background_if_needed()` first sends `{"type": "avatar.mood", "mood": "<free text>"}` to the browser (best effort, before the slow image request), then `generate_background_image()` → `xai_client.generate_image` with `grok-imagine-image-2.0` (16:9, `BACKGROUND_RESOLUTION` = `2k` by default, URL format) → push `background.update` to client.
- The browser hands `avatar.mood` to `activeAvatar?.setMood?.(mood)`. Live2D has no `setMood`, so only a custom character reacts (section 3.6).
- Per-connection state: `conversation_topics` + `dynamic_bg_enabled` dicts (cleaned on disconnect).
- Toggle is sent live via `dynamic_bg.toggle`, and again right after each connect (the server defaults a new connection to on). The browser saves it in `localStorage` `dynamic_bg_enabled` (`'true'`/`'false'`; missing means on) and restores the checkbox at start-up. While it is off, `update_background_if_needed()` returns before the analysis, so there are no topic checks, no backgrounds and **no moods**.

### 3.4 Personality & Voice System
- **Server truth**: `VOICE`, `SELECTED_LANGUAGE`, `BASE_INSTRUCTIONS` globals in `app/main.py`.
- Persisted to `personality_settings.json` on every `/personality` POST (the voice is validated against `static/voices.json`).
- Loaded at startup + on every server reload.
- **Voice fallback**: `resolve_saved_voice()` replaces a saved voice that `static/voices.json` no longer lists with `FALLBACK_VOICE = "eve"` and logs a warning. `personality_settings.json` is not rewritten.
- Frontend: `/voices` returns the full 164-voice registry with gender/language/multilingual flags (28 multilingual built-in voices, the rest per language). Modal does rich client-side filtering.
- `scripts/sync_voices.py` reconciles the catalog with `GET /v1/tts/voices`: no flags prints the three ID lists (free); `--validate --results FILE` tries every voice once through the TTS WebSocket (billed); `--apply --results FILE [--dry-run]` rewrites the file offline (removes only rejected voices, adds accepted API-only ones); `--realtime-check VOICE...` spot-checks the realtime `voice` field (billed). The listing returns only the built-in voices, so the opaque IDs were kept after TTS accepted them.
- Language change sends `language.change` → server rebuilds `session.update` (realtime) or ignores (local mode is English-only).
- Instructions are **prepended** with language-specific directives via `build_language_instruction()`.

### 3.5 Audio Plumbing
- **Capture**: 24 kHz mono PCM16 (ScriptProcessorNode — legacy but reliable). Echo/noise/gain on.
- **Playback**: Queued `AudioContext` buffers. Gain ramp on start to avoid clicks. Separate contexts for capture vs playback. When the queue empties (and on `flushAudioQueue`) the client sends explicit lip-sync zeros.
- Realtime path receives base64 `response.output_audio.delta` (probe V3 saw no binary frames; binary PCM frames are still forwarded as is if they ever arrive).
- Local path only receives base64 from the TTS WS, re-emitted as `response.output_audio.delta`.

### 3.6 Custom Characters (Path B)

**Pipeline**
1. `POST /characters/candidates` (`{"description"}`, 1–500 chars): one candidate job at a time (a second one gets 409). `xai_client.generate_image(IMAGE_PROMPT_TEMPLATE, aspect_ratio="1:1", resolution=CHARACTER_IMAGE_RESOLUTION (1k), n=CHARACTER_CANDIDATES (2), response_format="b64_json")`, saved through the store; then one image check per portrait, concurrently, with `grok-4.6` (`IMAGE_CHECK_INSTRUCTION`, parsed by `parse_json_reply`). A failed check gives `checks: null`; checks never block anything. 502 carries the image API's message (moderation refusals), 503 means no API key.
2. `POST /characters` (`{"job_id", "index", "name", "provider"}`): copies the portrait into a new character with status `queued`, returns 202 and starts the job. 409 if the same portrait is already being made (double-click guard); 400 for an unknown job or index or an unconfigured provider.
3. **Job runner** (`characters.py`): one `asyncio.Semaphore(1)` for the whole server; waiting characters show "Waiting for another character to finish". `SeeThroughDecomposer.decompose()` (`decomposer.py`) runs `gradio_client` in a daemon worker thread: `/inference` with `resolution` (768 Space / 1280 self-hosted), `seed` 42, `tblr_split` false, status texts delivered on the loop thread into `status_detail`, overall timeout `SEETHROUGH_TIMEOUT_S` (900 s). The Gradio client gets `HF_TOKEN` for the Space (none for a self-hosted server) and uses `download_files=False`; the module fetches only the PSD itself (128 MB cap while streaming, `8BPS` version 1 check, the token sent only as `X-HF-Authorization` after a 401/403 and never to another origin). The 24 gallery images are never downloaded. Success → `layers.psd`, status `ready` with `duration_s`; failure → `failed` with `error_kind` (`quota`, `timeout`, `unavailable`, `bad_output`, `config`, `interrupted`) and an English message. No automatic retries anywhere; `DELETE` cancels the local task and the remote job.
4. Startup (`characters.startup()` from the lifespan) creates the folders, prunes candidate jobs older than 24 h and marks characters left `queued`/`decomposing` as failed `interrupted` ("The server restarted while this character was being made."). Shutdown cancels running jobs.
5. The browser polls `GET /characters/{id}` every 3 s while the modal is open and every 10 s after it closes, stopping at `ready` or `failed`; then `window.onCharacterReady(id)` (app.js) refreshes the "My Characters" optgroup and offers "Use now".

**Fake mode** (`CHARACTER_FAKE_BACKEND=1`, development only): no xAI or Hugging Face calls for characters. Candidates are the fixture `character_source.{png,jpg,jpeg,webp}` repeated `CHARACTER_CANDIDATES` times with `FAKE_CHECKS` (all true) after 1 s; `FakeDecomposer` copies `character.psd` after 5 s with two status texts. Fixtures come from `tests/fixtures/local/` or `CHARACTER_FAKE_FIXTURES`. The real provider configuration is still validated, a `!!!` warning banner is logged at startup, and the server refuses to start (RuntimeError in the lifespan) when the fixtures are missing. Voice, backgrounds and vision stay real.

**Store layout** (`character_store.py`, `CHARACTERS_DIR = characters/`, git-ignored):
```
characters/
  _candidates/<job_id>/0.jpg … and job.json   (portraits; pruned at startup once 24 h old)
  <id>/character.json        schema 1: name (1–40 chars), description, image_prompt, image_model,
                             status, status_detail, error, error_kind, checks, decomposer,
                             rig {merge_neck}, files {source, psd, rig_settings}
  <id>/source.<png|jpg|webp> the chosen portrait (format by magic bytes)
  <id>/layers.psd            See-Through output, once status is "ready"
  <id>/rig-settings.json     optional tuning import (B8)
```
- IDs and job IDs are `uuid4().hex`, checked against `^[0-9a-f]{32}$` before any disk access; every path is also resolved and checked to stay inside `CHARACTERS_DIR`.
- Every write or delete goes through one `asyncio.Lock`, runs in a worker thread, and writes a temporary file then `os.replace` (with `PermissionError` retries for Windows).
- The folder is served read-only at `/character-files/` (`StaticFiles` over the whole folder, so `character.json` and `_candidates/<job>/job.json` are reachable too).

**Player (browser)**
- `character-psd-worker.js` (classic Web Worker): `importScripts` the vendored `ag-psd.min.js`, `rigger.js`, `runtime.js` by absolute URL; validates and reads the PSD; `Rigger.cleanPsdLayers`; optional neck merge (`mergeNeckIntoTopwear`, a pure function: the neck is alpha-composited under `topwear`); `Rigger.buildRig` with the built-in generic closed eyes and mouth; posts the rig with its buffers transferred. Its `id` is the PSD fingerprint (`modelId`).
- `character-rig-core.js` (UMD, no DOM or GL, runs in Node): a port of the animation code of upstream `lib/app.js` at commit `7ddbd99` (`deform`, `fadeAlpha`, `updateSprings`, `buildBangWeights` verbatim; changes marked `// PORT:`). `CharacterRigCore.create(rig, opts)` → `step(now, dt, inputs)`, `frame()`, `setSpeech`, `setMood`, `setPreset`, `applySettings`; static `checkSettings` and `createFingerprint` for the tuning import. Companion defaults: `idle`, `blink`, `rand`, `mouse`, `phys` on; `talk` (upstream's random mouth flapping), `mic`, `cam` off.
- `character-avatar.js` (`CharacterAvatar`): its own WebGL1 context on `#character-canvas` (alpha, premultiplied, transparent clear so the dynamic background shows through), the vendored `RigRenderer`, the render loop (`dt` clamped to 0.05 s; iris-mask fallback), pointer tracking on `window`, layout identical to `Live2DAvatar.positionModel` (at most 80 % width / 90 % height, centred, 50 px below centre). `load({id, psdUrl, settingsUrl, mergeNeck})` refuses PSDs over 128 MB and checks `MAX_TEXTURE_SIZE` / `MAX_VIEWPORT_DIMS`. User-facing errors are English; upstream's Japanese messages go to the console.
- `app.js`: `avatar` (Live2D), `characterAvatar` and `activeAvatar`. Selecting a character **pauses and hides Live2D** (`Live2DAvatar.pause()`: stops the PixiJS ticker and the model's auto-update, cancels the animation frame, clears the blink timer); selecting Live2D destroys the character player (frees GPU memory) and calls `resume()`. A newer selection cancels a character load still in flight. The choice is saved in `localStorage` `avatar_selection` (`character:<id>` or a Live2D URL) and restored at start-up if the character is still ready. `settingsUrl` is sent only when `files.rig_settings` is set.
- `character-creator.js`: the modal (Describe, Choose, Wait), the "My characters" list (rename, delete, retry, "Fix neck seam", Download PSD, "Import tuning…", "Remove tuning"), `window.CharacterApi` (also used by app.js) and the polling. All user text goes in with `textContent`. While portraits are being generated a `beforeunload` prompt is active, and a finished set is kept in `sessionStorage` (`character_candidate_job`) for 24 h.

**Lip sync** — same contract as Live2D: `setLipSync(value, vowel)` → `core.setSpeech()`, which **holds the level until the next value**. The client's explicit zeros close the mouth (queue empty, `flushAudioQueue`, and `app.js` calling `setLipSync(0)` when the assistant stops speaking); `LIP_SYNC.staleMs` (5000) is only a safety net for a lost zero. Mouth target `max(T.mouthOpen, clamp((level - 0.08) / 0.6, 0, 1))`; vowels: `i` +0.45 and `e` +0.30 on `mouthForm`, `o` −0.25 and `u` −0.40 on `mouthForm` with `mouthScale` 0.92, `a` unchanged. The mouth is a crossfade between the open and closed images plus a mesh stretch, not five vowel shapes.

**Moods** — `CharacterAvatar.setMood(text)` maps the free-text mood with `moodToPreset()`: happy, excited, playful, romantic → `smile`; surprised, shocked → `surprise`; calm, relaxed, sleepy, sad → `usume`; annoyed, sceptical → `jito`; anything else (and a negated word such as "not happy") → `neutral`. It calls `core.setMood(preset, {holdMs: 20000})`, which adds the preset's offsets **except `mouthOpen`** and keeps blinking. The hold is 20 s of animation time (longer in wall time below 20 fps, because `dt` is clamped).

**Tuning import (B8)** — `_onTuningFile` checks size (256 KB), JSON and shape, then `CharacterRigCore.checkSettings` against the PSD fingerprint: the on-screen player's `core.modelId`, or `createFingerprint` streamed over `/character-files/<id>/layers.psd`. A refused file (`format`, `model-mismatch`, `invalid`) is never stored. Accepted files go to `PUT /characters/{id}/rig-settings`; "Remove tuning" calls `DELETE /characters/{id}/rig-settings`. At load the player applies `rig-settings.json` through `core.applySettings` (`RigRuntime.settings` against the fingerprint) and reports `settings: 'applied' | 'mismatch' | 'invalid' | 'none'`. The neck merge changes layer ids, so imported settings then report missing or unknown layers; parameters and anchors still apply.

**WebGL context loss** — every canvas gets one permanent `webglcontextlost` listener that calls `preventDefault()` (`destroy()` keeps it), so the browser can restore the context even while no player exists. `load()` on a lost context waits up to `CONTEXT_WAIT_MS` (5 s). For the character on screen, a context not restored within `RESTORE_TIMEOUT_MS` (10 s), or a failed re-upload, calls `onError` with `MESSAGES.redraw`; `app.js` shows the notice and falls back to Live2D. `characterCanvasWithLiveContext()` swaps in a fresh canvas if the context is still lost when a character is chosen. Stale GL handles of the lost context are dropped before any re-upload.

**Vendored files** — `static/vendor/anime25drig/` holds `rigger.js`, `runtime.js`, `renderer.js`, `genericparts.js`, `ag-psd.min.js` and `LICENSE` from commit `7ddbd9943ea3152561b3dc8348fd752c850f3e95`, **byte-identical and unmodified**. `NOTICE.md` lists their hashes, what was left out and every licence (Anime2.5DRig MIT; ag-psd 31.0.2 MIT and the code bundled with it); a local `.gitattributes` (`* -text`) keeps line endings unchanged. Prefer wrapping to editing; any change must be listed in `NOTICE.md`.

**Decisions that differ from the plan's text**:
- **The 150 ms lip-sync rule (B5) was replaced.** The client sends one value per playback buffer (buffers of up to about 3 s), so treating a value as stale after 150 ms closed the mouth mid-buffer. The level is now held until the next value; the client's zeros close the mouth.
- **Moods use `setMood`, not `setPreset`.** Upstream presets suspend blinking and some hold the mouth open in silence. `setPreset` is kept for upstream compatibility but is never used for moods.
- **`merge_neck` defaults to false** (`DEFAULT_MERGE_NECK`). The S7 check found no neck seam on the fixture, and merging changed nothing visible. "Fix neck seam" turns it on per character.
- Also beyond the plan: tuning files are checked before they are stored (the plan only validated them in the player), with `DELETE /characters/{id}/rig-settings` and "Remove tuning" as the way back; and no `language_hint` map was added, because the realtime session has no transcription block (probe V2).

---

## 4. Important Implementation Details & Gotchas

### Backend (app/)
- **`app/main.py` is 2,148 lines**, still one file on purpose, with clear class separation (`GrokRelay` vs `LocalPipelineRelay`). The xAI configuration and request helpers moved to `app/xai_client.py`; the character feature lives in `app/characters.py`, `app/character_store.py` and `app/decomposer.py`. For Part B, `main.py` only includes the router, mounts `/character-files` and calls `characters.startup()` / `characters.shutdown()`. `app/` is a package (`app/__init__.py`, absolute imports `from app import xai_client`).
- **Model IDs** appear only in the configuration block of `app/xai_client.py` (`grep -rn "grok-" app/*.py`). Each can be overridden with an `XAI_*` variable; `xai_client` calls `load_dotenv()` itself because it may be imported before `main.py`. The resolved models are logged at startup (`🧠 Models: ...`) and returned under `models` by `/health`.
- **Responses API helpers in `xai_client`**: `grok_respond(input_items, *, temperature=None, timeout=30.0)` posts `build_responses_payload()` (`model`, `input`, `reasoning: {"effort": CHAT_REASONING_EFFORT}`, `store: false`, optional `temperature` and `stream`) and returns `extract_output_text()` (joins every `output_text` part of every `message` item and skips the encrypted reasoning item `grok-4.6` always returns). Also `system_and_user()` (a `system` item in `input`, probe R2), `image_and_text()`, `parse_json_reply()` (strips fences, raises `ValueError`), `generate_image()` and the errors `GrokResponseError(RuntimeError)` / `ImageGenerationError` with `status_code` and the API's message. `grok-4.6` rejects reasoning effort `"none"` with HTTP 400. Call the helpers as `xai_client.grok_respond(...)` so tests can monkeypatch them.
- **Shared HTTP client**: `xai_client.open()` / `close()` manage one `httpx.AsyncClient`; without `open()` (tests, scripts) each call uses a short-lived client, because pooled connections are tied to the event loop that opened them.
- **Lifespan**: `lifespan()` replaces the deprecated `@app.on_event("startup")`: `xai_client.open()`, the Moonshine warm-up, `characters.startup()`; on shutdown `characters.shutdown()` then `xai_client.close()`.
- **Realtime event-name aliasing**: `REALTIME_EVENT_ALIASES` maps the old names (`response.audio.delta`, `response.audio.done`, `response.audio_transcript.delta`, `response.audio_transcript.done`) to the current `response.output_audio*` names. `normalize_realtime_event()` (pure, returns a copy) runs once in `GrokRelay._handle_grok_message()` before the `if/elif` chain, so the relay and the browser only see current names. `LocalPipelineRelay` emits the current names too. The browser keeps the old names as fall-through `case` labels above the current ones in `websocket-client.js`, so a stale server or cached script cannot go silent. The realtime server also sends `ping` events and `conversation.item.added`; unknown types are forwarded and ignored by the browser.
- **The `response.cancel` guard and V4 error swallowing**: cancelling with no active response returns `error` "Cancellation failed: no active response found" (probe V4), which the browser would show as a toast. `in_flight_response_ids` is filled on `response.created` and emptied on `response.done`; `_cancel_in_flight_response()` sends `response.cancel` only while it is non-empty (barge-in, vision, stale response) and logs "⏭️ … no response in flight, no response.cancel sent" otherwise. If that error still arrives within `CANCEL_ERROR_GRACE_S` (5 s) of a cancel we sent (a race with the response finishing), `_is_expected_cancel_error()` logs it at info and does **not** forward it. Every other error is forwarded.
- **`session.update`** is built by the pure `build_realtime_session_update()` (instructions, voice, `reasoning.effort`, `server_vad` 0.2 / 300 ms / 500 ms, PCM 24 kHz in and out, `web_search` + `x_search`, no transcription block) and sent once, on whichever of `session.created` / `conversation.created` arrives first. No `OpenAI-Beta` header.
- **Lost upstream**: one failing Grok message is logged and skipped. If the Grok socket ends while the relay is not closing, the browser gets `error` "Lost connection to Grok. Reconnect to continue." and its socket is closed with code 1011.
- **Moonshine callbacks run on the loop thread**: `moonshine_voice` 0.1.6 calls `on_line_started` / `on_line_completed` synchronously from `Transcriber.add_audio`, which runs on the event loop thread. `_schedule_coroutine` creates their tasks right there, in order, so the browser gets `speech_stopped` → `transcription.completed` → `response.created` (the audio-hold order). A callback arriving from another thread is handed to the loop whole with `call_soon_threadsafe`.
- **`CrossSiteWriteGuard`** (pure ASGI middleware in `main.py`): POST, PUT, PATCH and DELETE with an `Origin` header that is not the request's own host:port get 403. Requests without `Origin` (curl, scripts, tests) pass; the `/ws` handshake is not covered.
- **The 415 JSON rule**: every `/characters` route that reads a body (both POSTs, PATCH, the rig-settings PUT) answers 415 unless the Content-Type is `application/json` (parameters allowed). Frontend code must send that header with every JSON body (`CharacterApi` does).
- Moonshine is **optional** at import time so realtime mode still works if the native package is missing. Importing `app.main` needs no API key.
- Importing `app.main` creates `characters/_candidates` (the static mount needs the folder), also under pytest.
- Background and vision tasks are fire-and-forget with cancellation guards. Transcripts are logged once on `.done` through `logger` (no per-delta `print()`, which failed on a cp1252 stdout).
- Connection ID is a simple global counter (resets on server restart).
- No auth beyond the single `XAI_API_KEY` from `.env`. `run.py` and `main()` bind `HOST` (default `127.0.0.1`, this computer only; `0.0.0.0` opens the app and the key to the LAN, and `run.py` then prints a warning) with `reload=True`; for test runs start `uvicorn app.main:app --host 127.0.0.1 --port <port>` without `--reload`. `run.py` prints an emoji banner, which fails when stdout is redirected on Windows (cp1252) unless `PYTHONUTF8=1` is set.

### Frontend
- No build step, no framework. Script order in `index.html`: `live2d-avatar.js`; the vendored `rigger.js`, `runtime.js`, `genericparts.js`, `renderer.js`; `character-rig-core.js`; `character-avatar.js`; `websocket-client.js`; `character-creator.js`; `app.js`. `ag-psd.min.js` loads only inside the worker.
- `pixi.js` 7.4.3 and `pixi-live2d-display` 0.4.0 (Cubism 4 build); staying on PixiJS v7 keeps the tested Live2D plugin. The character player does not use PixiJS.
- Heavy use of `console.log` for debugging audio/lip-sync/vision flows.
- `ScriptProcessorNode` is deprecated but still the simplest cross-browser way to get raw PCM without worklets.
- Webcam is only active during active vision queries (good privacy).
- Transcript lines in `app.js` are still inserted with `innerHTML` (model text is treated as HTML); the character UI uses `textContent` only.
- Notices with actions ("Use now", character errors) go to `#notice-stack`.

### Live2D Models
- Primary model (`kei_vowels_pro`) lives in two places (`models/kei_en/kei_vowels_pro/` and `static/models/kei_vowels_pro/`). The one served is `static/models/kei_vowels_pro/runtime/kei_vowels_pro.model3.json`. Keep them in sync.
- Custom model loading via file picker creates object URLs (memory leak risk on many loads).
- Motion sounds are explicitly disabled on load.
- `live2d-avatar.js` changed only by the additive `pause()` / `resume()` (both safe to call twice).

### Configuration
- `.env` is git-ignored (correctly). Contains real key in dev environments. `.env.example` lists every variable with its default.
- `PORT`, `HOST` (default `127.0.0.1`), `XAI_API_KEY`, optional `MOONSHINE_VOICE_CACHE`, the `XAI_*` model overrides, and for characters `HF_TOKEN`, `SEETHROUGH_SPACE`, `SEETHROUGH_URL`, `SEETHROUGH_RESOLUTION_HF`, `SEETHROUGH_RESOLUTION_SELF`, `SEETHROUGH_TIMEOUT_S`, `CHARACTER_CANDIDATES`, `CHARACTER_IMAGE_RESOLUTION`, `CHARACTER_IMAGE_QUALITY`, `CHARACTER_FAKE_BACKEND`, `CHARACTER_FAKE_FIXTURES`. `HF_TOKEN` is never logged or returned (`/characters/providers` reports only whether it is set).
- Hardcoded constants for topic detection and chunking live in `main.py`.
- Git-ignored runtime data: `characters/`, `tests/fixtures/local/`, `scripts/probe_results.json`, `__pycache__/`.

---

## 5. Development & Debugging Workflow

### Running
```powershell
# Windows (PowerShell)
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt      # Python 3.11+; requirements-dev.txt adds pytest, ruff, psd-tools
python run.py                        # auto-reload on
# Open http://localhost:8080

# Without auto-reload (tests, smoke runs):
python -m uvicorn app.main:app --host 127.0.0.1 --port 8080

# Characters without paid calls:
$env:CHARACTER_FAKE_BACKEND = "1"; python -m uvicorn app.main:app --host 127.0.0.1 --port 8080
```

First run in local STT mode downloads the Moonshine medium streaming model (~few hundred MB).

### Useful Endpoints
- `GET /health` — quick sanity: API key present, voice, Moonshine status, resolved `models`
- `GET /config`, `/personality`, `/voices`
- `POST /personality` — the only way to mutate personality state (also updates the JSON file)
- WebSocket `/ws?language=ja&mode=realtime_agent`
- Characters (`app/characters.py`; errors are `{"detail": "..."}`):
  - `GET /characters/providers` — `{"hf_space": {"configured": true, "authenticated": <HF_TOKEN set>}, "self_hosted": {"configured": <SEETHROUGH_URL set>}}`
  - `POST /characters/candidates` — 200 `{job_id, candidates: [{index, url, checks}]}`; 400, 409, 502, 503
  - `POST /characters` — 202 summary; 400, 409
  - `GET /characters` — summaries, newest first; `GET /characters/{id}` — the full `character.json`
  - `PATCH /characters/{id}` — `{"name"}` and/or `{"rig": {"merge_neck": bool}}`
  - `POST /characters/{id}/retry` — 202, only when `failed`
  - `DELETE /characters/{id}` — 204, cancels the job first
  - `PUT /characters/{id}/rig-settings` — 204, a JSON object of at most 256 KB; `DELETE /characters/{id}/rig-settings` — 204, idempotent
  - `GET /character-files/...` — static files from `characters/`
  - A malformed or unknown id is 404; non-JSON bodies are 415; cross-site writes are 403.

### Debugging Tips
- Browser console is extremely verbose (volume, vowel, hold buffer, audio queue length; `[CharacterAvatar]` load results and rig warnings).
- Backend logs every major event (speech start/stop, topic changes, `🎭 Sent avatar mood`, vision, session updates, `⏭️`/`⏹️` cancel decisions, `Characters: ...` at startup with the fake-mode banner if on).
- To force a background change, steer conversation to a distinctly new mood/topic for ~90+ characters.
- Vision triggers are substring matches (case-insensitive) — easy to extend in `websocket-client.js`.
- `node tests/js/inspect_fixture.js [psdPath]` builds the rig from a See-Through PSD in Node and prints the anchors, warnings and layer roles (exit 1 if the face, an eye or the mouth is missing).

### Tests and lint
```powershell
pip install -r requirements-dev.txt
python -m pytest                        # pytest.ini: testpaths tests, asyncio_mode auto
python -m ruff check app tests scripts  # ruff defaults; main.py has a file-level noqa for BLE001, S110
node --test tests/js/                   # Node 22; tests/js/index.js loads every *.test.js
```
- Python (`tests/`): `test_api_shapes.py` (Responses payload/parser, event aliases, cancel guard, session.update, the vision injection, dropped audio of cancelled replies, a replay of the recorded realtime session, local-mode order), `test_smoke_ws.py` (the smoke script's vision content gate), `test_helpers.py`, `test_character_store.py`, `test_characters_api.py`, `test_decomposer.py`, `test_cross_site.py`, `test_b7_mood.py`. No network: HTTP goes through `httpx.MockTransport` or fakes, and an autouse guard in `test_api_shapes.py` fails any real HTTP client.
- JavaScript (`tests/js/`): rig core, worker, avatar, creator (with the small DOM stand-in `tests/js/helpers/dom.js`), the fixture test, and upstream's `rigger.test.js` / `runtime.test.js` under `tests/js/vendor/`. Tests that need `tests/fixtures/local/character.psd` skip when it is absent (`CHARACTER_FIXTURE_PSD` overrides the path).
- Recorded fixtures: `tests/fixtures/xai/` (Responses replies, the realtime event log) and `tests/fixtures/seethrough/` (See-Through API and run records) are committed; `tests/fixtures/local/` (speech PCM, `vision.jpg`, `character_source.jpg`, `character.psd`) is git-ignored and was written by the probe scripts.

### End-to-end smoke test (live and billed)
- `scripts/smoke_ws.py --mode realtime|local [--repeat N] [--port P] [--verbose]` drives `/ws` the way the browser does (binary PCM fixtures at real-time pace, `vision.query`), accepts old and current event names, and prints one PASS/FAIL line per check (realtime: normal turn, barge-in, vision; local: normal turn; no `error` events), then a latency line. The vision check also gates on content. It fails when the spoken reply's transcript is missing, when the transcript matches a `CANT_SEE_PATTERNS` phrase (whole words: "can't quite see", "can't make it out", "can't tell what", "too blurry", …; "can't seem" and "can't wait to see" do not match), when `vision.response` names a fixture word (apple, red, fruit; plurals count) but the reply names none, or when the reply's `response.done` status is not `completed`. It prints that reply, cut to 160 characters. `tests/test_smoke_ws.py` covers the gate offline. The server must already run without reload. **Every run makes real xAI calls (under about $0.25 for a full run); never loop it.**
- Other live scripts: `scripts/probe_xai.py` and `scripts/probe_seethrough.py` (the A0/B0 probes that recorded the fixtures), `scripts/sync_voices.py` (section 3.4), `scripts/record_b3_run.py` (one real decomposition through `SeeThroughDecomposer`: about a minute of ZeroGPU time, needs 3 minutes of quota left to start, no xAI cost; writes `tests/fixtures/seethrough/b3_run.json`).

### Adding a New Live2D Model
1. Put folder under `static/models/yourmodel/`.
2. Add `<option>` to `index.html` dropdown (or rely on "Load Custom" button).
3. For good lip sync you must either:
   - Use the vowel parameter names (`ParamA` etc.), or
   - Extend `setLipSync` + formant logic for that model's mouth parameters.

### Adding a Language
- Add entry to `LANGUAGE_CONFIG` in `main.py`.
- Add matching voices to `static/voices.json`.
- The rest (instruction prefix, UI, translation) is automatic.

---

## 6. Code Style & Conventions Observed

- Python: Long but well-commented files. Clear separation between relay classes; pure helpers (payload builders, event normalisation) kept separate so they can be unit tested. Heavy use of `logger.info` with emoji prefixes. `ruff check app tests scripts` is clean with ruff's default rules.
- JS: JSDoc on most methods. Private methods prefixed with `_`. Very defensive (null checks, readyState guards). The character modules are UMD so Node tests can `require()` them.
- No TypeScript. No formatter enforced in repo, and no CI.
- Error handling is pragmatic (try/catch + user-facing toasts) rather than exhaustive. User-facing character errors are short English sentences.
- State that must survive reloads lives in `personality_settings.json` (server), `characters/` (server), or `localStorage` (`pipeline_mode`, `avatar_selection`, `dynamic_bg_enabled`).

---

## 7. Current Limitations & Future Directions (for context)

- Tests and recorded fixtures now exist (pytest, `node --test tests/js/`, `scripts/smoke_ws.py`), but there is no CI, and the live and manual checks are run by hand.
- Still to be checked by a person (no automation can): how voices sound, lip sync and barge-in with a real microphone, vision with a real webcam (also with a character shown), backgrounds and moods after a real topic shift, a character made through the Hugging Face Space, GPU memory after many avatar switches on real hardware, and the self-hosted See-Through provider.
- `SeeThroughDecomposer`'s own download path (`download_files=False`, PSD fetched by the module) has not completed live yet. It awaits one owner run of `scripts/record_b3_run.py` after 2026-12-11 22:18 local time (14:18 UTC). The one run so far (`tests/fixtures/seethrough/b3_run.json`) hit the ZeroGPU quota after 7 s and was correctly mapped to `quota`.
- **ZeroGPU quota facts** (from that refusal, recorded on 2026-12-11): "You have exceeded your free ZeroGPU quota (180s requested vs. 172s left). Try again in 20:44:49. … | ZeroGPU quota exceeded".
  - The fine-grained `HF_TOKEN` counts against the account quota: 300 s, with 172 s left after two runs of about 62-66 s each.
  - The window is rolling, not daily (no midnight reset). Presumably the seconds a run uses come back 24 h after that run. The one observed retry time ("Try again in 20:44:49") pointed 24 h after the first run in the window. Whether everything resets then is not verified; a single refusal cannot tell.
  - So after 22:18 local on 2026-12-11, expect only the first run's 62 s back (about 234 s left): enough for one run. A second run may be refused until about 23:00 local, when the second run's 66 s return.
  - The Space reserves 180 s per call, so a fresh free account allows about two runs per rolling 24 h.
  - In `decomposer.py`, the first `QUOTA_ERROR_PATTERNS` entry (`exceeded your (?:free )?zerogpu quota`) matches this recorded wording; the other patterns, and the timeout and unavailable patterns, are still unverified.
  - `quota_message()` appends the retry time to the plan's quota sentence when the text has a "Try again in H:MM:SS" duration. The message is saved on the character record and has no failure time next to it, so the duration (counted from the refusal) is turned into a local clock time, rounded up to the minute: "Hugging Face says you can try again after 22:18 on 11 Dec 2026 (local time)." Tests pin the clock through `decomposer._local_now`.
  - `tests/test_decomposer.py` replays the real text (`test_real_recorded_quota_error`).
- Single-process FastAPI (fine for 1–few concurrent users). One character is decomposed at a time.
- `ScriptProcessorNode` deprecation.
- Moonshine dependency is heavy and platform-specific.
- Vision only works while the user is actively speaking a trigger phrase.
- Custom Live2D models have poor lip sync unless they expose the same 5 vowel parameters.
- Custom characters: moods only with dynamic backgrounds on; generic closed eyes and mouth (See-Through never produces them); one open-mouth shape; on some characters the repainted collar covers the neck under the chin, which "Fix neck seam" does not change; characters are not Spine or Live2D files.
- STT/TTS replies are not streamed into TTS (the whole `grok-4.6` reply comes first); the A3 measurement showed no slowdown against the old model, so streaming was not added.
- No rate limiting or per-user isolation on background generation costs; no Origin check on `/ws`; setting `HOST=0.0.0.0` exposes all of that to the LAN (the default is `127.0.0.1`).

---

## 8. Quick Reference — Where Things Live

| Concern                        | Primary File(s)                              |
|--------------------------------|----------------------------------------------|
| Backend entry, relays, backgrounds, vision | `app/main.py` (2,148 lines)      |
| xAI models, URLs, key, request helpers | `app/xai_client.py`                  |
| Character API + job runner     | `app/characters.py`                          |
| Character storage on disk      | `app/character_store.py`                     |
| See-Through client             | `app/decomposer.py`                          |
| Server startup                 | `run.py`                                     |
| Avatar rendering & animation   | `static/js/live2d-avatar.js`                 |
| Character player               | `static/js/character-avatar.js`              |
| Character animation core       | `static/js/character-rig-core.js`            |
| PSD parsing + rig building     | `static/js/character-psd-worker.js`          |
| Create Character modal         | `static/js/character-creator.js`             |
| Vendored rig/renderer          | `static/vendor/anime25drig/` (+ `NOTICE.md`) |
| WS protocol, audio, vision     | `static/js/websocket-client.js`              |
| UI, modes, personality editor, avatar switching | `static/js/app.js`          |
| Voice catalog                  | `static/voices.json`, `scripts/sync_voices.py` |
| Persisted personality          | `personality_settings.json` (runtime)        |
| Custom characters (runtime)    | `characters/`                                |
| HTML skeleton                  | `static/index.html`                          |
| Styles                         | `static/css/style.css`                       |
| Dependencies                   | `requirements.txt`, `requirements-dev.txt`   |
| Configuration template         | `.env.example`                               |
| Tests                          | `tests/`, `tests/js/`, `pytest.ini`          |
| Voice smoke test               | `scripts/smoke_ws.py`                        |
| Self-hosted See-Through        | `docs/see-through-self-hosted.md`            |
| Documentation                  | `README.md`                                  |

---

**Maintained by**: Original author + contributors.  
**Last major architecture review**: 2026-12-11 (platform refresh to Grok 4.6 / Voice 3.0 / Imagine Image 2.0, and custom 2D characters).

When making changes, keep the dual-pipeline abstraction clean, preserve the vision audio-hold safety logic (and the realtime event order it depends on), keep the vendored Anime2.5DRig files unmodified, and update this file if you change core flows.
