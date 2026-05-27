# AGENTS.md — Grok Voice AI Companion

> **Project**: Grok Voice AI Companion  
> **Purpose**: Real-time voice-first AI companion with Live2D avatar, powered by xAI Grok APIs.  
> **Tech Stack**: Python (FastAPI), Vanilla JS + PixiJS + Live2D Cubism 4, WebSockets, Web Audio API.

This document provides the high-level overview and architecture for anyone (or any agent) working on the codebase.

---

## 1. High-Level Project Overview

**Grok Voice AI Companion** is a browser-based interactive voice companion application. It lets users have natural spoken conversations with a highly customizable anime-style Live2D avatar backed by xAI's Grok models.

### Core Value Proposition
- **Two voice pipelines** (user-switchable at runtime):
  1. **Grok Voice Agent (default)** — True low-latency bidirectional realtime voice (grok-voice-think-fast-1.0).
  2. **STT/TTS Mode** — Local streaming STT (Moonshine) + Grok-4.3 chat + Grok streaming TTS. Significantly cheaper for long sessions (English-only).
- Rich **Live2D avatar** with believable idle behavior + vowel-driven lip sync.
- **Vision** — Avatar can "see" the user's webcam when the user says phrases like "look at this".
- **Dynamic AI-generated backgrounds** that react to conversation mood/topic (powered by Grok Imagine).
- Full **multi-language support** (24 languages) in realtime mode with automatic English subtitles.
- Deep **personality customization** persisted across restarts.

The project is a mature, feature-rich prototype/demo rather than a production service. It is designed for personal/local use.

---

## 2. System Architecture

```
┌─────────────────────────────────────────────────────────────────────┐
│                           BROWSER (Frontend)                         │
│  ┌─────────────────┐   ┌──────────────────────────────┐            │
│  │  Live2D Avatar  │◄──│  live2d-avatar.js            │            │
│  │  (PixiJS +      │   │  - Vowel morph targets       │            │
│  │   Cubism 4)     │   │  - Breathing, blinks, eyes   │            │
│  └────────┬────────┘   │  - Mouse tracking, motions   │            │
│           │            └──────────────────────────────┘            │
│           │ lipSync(value, vowel)                                   │
│           ▼                                                         │
│  ┌─────────────────────────────────────────────────────────────┐   │
│  │                    app.js (Orchestration)                   │   │
│  │  - Pipeline mode switching (localStorage)                   │   │
│  │  - Personality modal + /voices + /personality               │   │
│  │  - Transcript UI, dynamic BG updates, vision indicator      │   │
│  └──────────────────────────────┬──────────────────────────────┘   │
│                                 │                                   │
│  ┌──────────────────────────────▼──────────────────────────────┐   │
│  │              websocket-client.js                            │   │
│  │  • Mic capture (24kHz PCM16 via ScriptProcessor)            │   │
│  │  • Audio playback queue + vowel formant analysis            │   │
│  │  • Vision trigger detection + audio hold buffer             │   │
│  │  • Webcam capture (JPEG base64)                             │   │
│  │  • All protocol handling + suppression flags                │   │
│  └──────────────────────────────┬──────────────────────────────┘   │
└─────────────────────────────────┼───────────────────────────────────┘
                                  │ WebSocket (/ws?language=xx&mode=yy)
                                  │ Binary PCM + JSON control messages
┌─────────────────────────────────▼───────────────────────────────────┐
│                        FastAPI Backend (app/main.py)                │
│  ┌────────────────────────────────────────────────────────────────┐ │
│  │  WebSocket Endpoint + Relay Factory                             │ │
│  │    • Chooses GrokRelay or LocalPipelineRelay based on mode      │ │
│  └────────────────────────────────────────────────────────────────┘ │
│                                                                     │
│  ┌──────────────────────────────┐   ┌────────────────────────────┐ │
│  │       GrokRelay              │   │   LocalPipelineRelay       │ │
│  │  (Realtime Agent Mode)       │   │  (STT/TTS Mode)            │ │
│  │                              │   │                            │ │
│  │  • Proxies to Grok Realtime  │   │  • Moonshine Transcriber   │ │
│  │    WS (voice-think-fast)     │   │  • Grok /chat/completions  │ │
│  │  • session.update + VAD      │   │  • Grok TTS WS streaming   │ │
│  │  • Tools: web_search/x_search│   │  • Conversation history    │ │
│  │  • Vision injection          │   │    (bounded to 16 turns)   │ │
│  │  • Language switching        │   │                            │ │
│  └──────────────┬───────────────┘   └──────────────┬─────────────┘ │
│                 │                                  │               │
│  ┌──────────────▼───────────────┐   ┌──────────────▼─────────────┐ │
│  │   Grok Realtime API          │   │   Grok Chat + TTS APIs     │ │
│  │   wss://api.x.ai/v1/realtime │   │   + Moonshine (local)      │ │
│  └──────────────────────────────┘   └────────────────────────────┘ │
│                                                                     │
│  Shared Backend Services:                                           │
│  • Dynamic Backgrounds: analyze_topic_change() + generate_...()     │
│  • Vision: analyze_vision_query() via grok-4.3 vision               │
│  • Translation (non-English realtime transcripts)                   │
│  • Personality persistence (personality_settings.json)              │
│  • Voices registry (static/voices.json — 89 voices)                 │
└─────────────────────────────────────────────────────────────────────┘
```

### 2.1 Two Pipeline Modes — Detailed Comparison

| Aspect                    | Realtime Agent (`realtime_agent`)                  | Local STT/TTS (`local_stt_tts`)                     |
|---------------------------|----------------------------------------------------|-----------------------------------------------------|
| **Latency**               | Lowest (true streaming)                            | Higher (turn-based)                                 |
| **Cost**                  | ~$0.05 / connected minute                          | Much lower (~$0.005–0.015/min)                      |
| **Languages**             | 24 (full)                                          | English only (hardcoded)                            |
| **Listening Style**       | Push-to-talk (mic button or Space)                 | Always listening (auto-starts)                      |
| **STT**                   | Grok server-side (VAD built-in)                    | Moonshine English Medium Streaming (local)          |
| **LLM**                   | Embedded in Realtime model                         | Explicit `grok-4.3` + `reasoning_effort: "none"`    |
| **TTS**                   | Grok Realtime output                               | Separate Grok TTS WS (`/v1/tts`)                    |
| **Tools**                 | web_search + x_search in session                   | None (chat only)                                    |
| **Vision**                | Full support (with audio hold logic)               | Full support                                        |
| **Dynamic Backgrounds**   | Yes                                                | Yes                                                 |
| **Mic Button**            | Visible + functional                               | Hidden (always-on behavior)                         |

**Mode switching** is handled entirely client-side in `app.js` + query param `?mode=...` on the WS connection. Server validates the mode.

---

## 3. Key Subsystems & Data Flows

### 3.1 Live2D Lip Sync (Client-Side Only)
- **Why client-side?** Grok Realtime returns raw PCM; no phoneme stream.
- Implementation: `websocket-client.js:analyzeVowelFromAudio()` performs lightweight formant analysis (zero-crossing rate + high-frequency energy ratio) on every playback buffer.
- Maps to 5 Live2D parameters on the special `kei_vowels_pro` model: `ParamA/I/U/E/O`.
- Smoothing + semi-binary open/close logic in `live2d-avatar.js:setLipSync()`.
- **Limitation**: Custom models usually lack these exact vowel parameters → lip sync degrades (documented in README).

### 3.2 Vision System (The "Audio Hold" Trick)
This is one of the most sophisticated parts of the frontend:

1. User finishes speaking → `speech_stopped` arrives.
2. Client immediately enters **holding mode** (`_startHoldingAudio`): all incoming AI audio deltas + transcripts are buffered instead of played.
3. When user's final transcript arrives (`conversation.item.input_audio_transcription.completed`):
   - If it contains any of `visionTriggers` → **discard** held audio, set `visionSuppressing = true`, capture webcam frame, send `vision.query`.
   - Backend: cancels any in-flight realtime response, runs `analyze_vision_query()` against grok-4.3, sends result back as `vision.response`, then injects a synthetic user message + `response.create` so the avatar speaks the analysis.
4. On `vision.response` → client releases suppression and stops the webcam (privacy).

This prevents the AI from saying "I can't see you" before the vision result is ready.

### 3.3 Dynamic Background Generation
- Triggered from response transcript deltas (both pipelines).
- `analyze_topic_change()` (server) calls grok-4.3 with a small prompt to decide if mood/topic shifted meaningfully.
- Thresholds: `REALTIME_BG_MIN_CHARS = 90`, sentence-end heuristic at 35 chars.
- If changed: `generate_background_image()` → Grok Imagine (`grok-imagine-image`, 16:9 2k) → push `background.update` to client.
- Per-connection state: `conversation_topics` + `dynamic_bg_enabled` dicts (cleaned on disconnect).
- Toggle is sent live via `dynamic_bg.toggle`.

### 3.4 Personality & Voice System
- **Server truth**: `VOICE`, `SELECTED_LANGUAGE`, `BASE_INSTRUCTIONS` globals in `app/main.py`.
- Persisted to `personality_settings.json` on every `/personality` POST.
- Loaded at startup + on every server reload.
- Frontend: `/voices` returns the full 89-voice registry with gender/language/multilingual flags. Modal does rich client-side filtering.
- Language change sends `language.change` → server rebuilds `session.update` (realtime) or ignores (local mode is English-only).
- Instructions are **prepended** with language-specific directives via `build_language_instruction()`.

### 3.5 Audio Plumbing
- **Capture**: 24 kHz mono PCM16 (ScriptProcessorNode — legacy but reliable). Echo/noise/gain on.
- **Playback**: Queued `AudioContext` buffers. Gain ramp on start to avoid clicks. Separate contexts for capture vs playback.
- Realtime path receives both binary PCM blobs **and** base64 `response.audio.delta`.
- Local path only receives base64 from the TTS WS.

---

## 4. Important Implementation Details & Gotchas

### Backend (app/main.py)
- **~1680 lines** in a single file — intentional for a small project. Clear class separation (`GrokRelay` vs `LocalPipelineRelay`).
- Moonshine is **optional** at import time so realtime mode still works if the native package is missing.
- Background and vision tasks are fire-and-forget with cancellation guards.
- Connection ID is a simple global counter (resets on server restart).
- No auth beyond the single `XAI_API_KEY` from `.env`.

### Frontend
- No build step, no framework. Three script tags in strict load order.
- Heavy use of `console.log` for debugging audio/lip-sync/vision flows.
- `ScriptProcessorNode` is deprecated but still the simplest cross-browser way to get raw PCM without worklets.
- Webcam is only active during active vision queries (good privacy).

### Live2D Models
- Primary model (`kei_vowels_pro`) lives in two places (`models/` and `static/models/`). Keep them in sync or document which one is served.
- Custom model loading via file picker creates object URLs (memory leak risk on many loads).
- Motion sounds are explicitly disabled on load.

### Configuration
- `.env` is git-ignored (correctly). Contains real key in dev environments.
- `PORT`, `XAI_API_KEY`, optional `MOONSHINE_VOICE_CACHE`.
- Hardcoded constants for topic detection and chunking live in `main.py`.

---

## 5. Development & Debugging Workflow

### Running
```powershell
# Windows (PowerShell)
.\venv\Scripts\Activate.ps1
python run.py
# Open http://localhost:8080
```

First run in local STT mode downloads the Moonshine medium streaming model (~few hundred MB).

### Useful Endpoints
- `GET /health` — quick sanity + moonshine status
- `GET /config`, `/personality`, `/voices`
- `POST /personality` — the only way to mutate state (also updates the JSON file)
- WebSocket `/ws?language=ja&mode=realtime_agent`

### Debugging Tips
- Browser console is extremely verbose (volume, vowel, hold buffer, audio queue length).
- Backend logs every major event (speech start/stop, topic changes, vision, session updates).
- To force a background change, steer conversation to a distinctly new mood/topic for ~90+ characters.
- Vision triggers are substring matches (case-insensitive) — easy to extend in `websocket-client.js`.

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

- Python: Long but well-commented single file. Clear separation between relay classes. Heavy use of `logger.info` with emoji prefixes.
- JS: JSDoc on most methods. Private methods prefixed with `_`. Very defensive (null checks, readyState guards).
- No TypeScript. No linting/formatting enforced in repo.
- Error handling is pragmatic (try/catch + user-facing toasts) rather than exhaustive.
- State that must survive reloads lives in `personality_settings.json` (server) or `localStorage` (pipeline mode only).

---

## 7. Current Limitations & Future Directions (for context)

- No tests or CI.
- Single-process FastAPI (fine for 1–few concurrent users).
- `ScriptProcessorNode` deprecation.
- Moonshine dependency is heavy and platform-specific.
- Vision only works while the user is actively speaking a trigger phrase.
- Custom Live2D models have poor lip sync unless they expose the same 5 vowel parameters.
- No rate limiting or per-user isolation on background generation costs.

---

## 8. Quick Reference — Where Things Live

| Concern                        | Primary File(s)                              |
|--------------------------------|----------------------------------------------|
| Backend entry + all logic      | `app/main.py` (~1680 LOC)                    |
| Server startup                 | `run.py`                                     |
| Avatar rendering & animation   | `static/js/live2d-avatar.js`                 |
| WS protocol, audio, vision     | `static/js/websocket-client.js`              |
| UI, modes, personality editor  | `static/js/app.js`                           |
| Voice catalog                  | `static/voices.json`                         |
| Persisted personality          | `personality_settings.json` (runtime)        |
| HTML skeleton                  | `static/index.html`                          |
| Styles                         | `static/css/style.css`                       |
| Dependencies                   | `requirements.txt`                           |
| Documentation                  | `README.md`                                  |

---

**Maintained by**: Original author + contributors.  
**Last major architecture review**: 2026 (based on current code state).

When making changes, keep the dual-pipeline abstraction clean, preserve the vision audio-hold safety logic, and update this file if you change core flows.