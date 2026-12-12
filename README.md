# Grok Voice AI Companion

AI Companion powered by xAI's Grok Voice Agent API with customizable Live2D avatars and AI-generated 2D characters.

![License](https://img.shields.io/badge/license-MIT-blue.svg)

![](https://raw.githubusercontent.com/PRANFS/GrokVoiceAICompanion/main/static/images/GrokVoice_Imagine.png)

## Features

- **Real-time Voice Conversation** - Talk naturally with Grok AI over a WebSocket audio stream (Grok Voice 3.0)
- **Dual Voice Pipelines** - Switch between Grok Voice Agent and STT/TTS mode from the top-left toggle
- **Natural Animations** - Eye blinks, breathing, head movements & lip sync (WIP)
- **Custom 2D Characters** - Describe a character, pick one of the generated portraits (two by default), and it becomes an animated avatar that talks with lip sync (see [Custom Characters](#custom-characters))
- **Dynamic Backgrounds** - AI-generated backgrounds that change based on conversation topics
- **Vision Capabilities** - AI Companion can see your webcam when you ask it to, and respond to visual cues
- **Multi-Language Support** - Supports 24 languages including Japanese, Korean, Chinese, Spanish, French, German, Arabic, Hindi, and more
- **STT/TTS Mode (English-only)** - Moonshine English Medium Streaming STT -> Grok 4.6 (reasoning effort low) -> Grok Streaming TTS
- **Customizable Models** - Load your own Live2D models
- **Voice Selection** - Choose from 164 AI voices created by xAI, including 28 multilingual voices
- **Personality Customization** - Modify AI personality and behavior via API
- **Live Transcripts** - See what you and the AI are saying in real-time
- **Translation Support** - Automatic translation for multi-language conversations

## Project Structure

```
GrokVoiceAICompanion/
├── app/
│   ├── __init__.py
│   ├── main.py              # FastAPI server: WebSocket relays (both pipelines), backgrounds, vision
│   ├── xai_client.py        # xAI model IDs, URLs, API key and request helpers
│   ├── characters.py        # /characters API: portraits, image checks, layer-separation jobs
│   ├── character_store.py   # On-disk store for characters and candidate portraits
│   └── decomposer.py        # See-Through client (Hugging Face Space or your own GPU server)
├── static/
│   ├── index.html           # Main HTML page
│   ├── voices.json          # Voice registry (164 voices)
│   ├── css/
│   │   └── style.css        # Styles
│   ├── js/
│   │   ├── app.js                   # Main application logic, avatar switching
│   │   ├── live2d-avatar.js         # Live2D controller
│   │   ├── websocket-client.js      # WebSocket + audio handling, vision
│   │   ├── character-avatar.js      # Custom character player (WebGL)
│   │   ├── character-rig-core.js    # Character animation (port of Anime2.5DRig)
│   │   ├── character-psd-worker.js  # Web Worker: reads the layered PSD, builds the rig
│   │   └── character-creator.js     # "Create Character" window and "My characters" list
│   ├── vendor/
│   │   └── anime25drig/     # Anime2.5DRig rig + renderer (MIT, unmodified; see NOTICE.md)
│   └── models/              # Live2D model files
│       └── kei_vowels_pro/  # Default Kei model (vowel lip sync)
├── models/                  # Original Live2D models
├── characters/              # Your custom characters (created at runtime, git-ignored)
├── docs/
│   └── see-through-self-hosted.md   # Running layer separation on your own GPU machine
├── scripts/                 # Voice smoke test, voice catalog sync, API probes
├── tests/                   # Python tests, JavaScript tests (tests/js/), fixtures
├── .env.example             # Configuration template (copy to .env)
├── requirements.txt         # Python dependencies
├── requirements-dev.txt     # Test and lint dependencies
├── requirements.lock        # Exact tested versions (pip freeze of a fresh venv)
├── pytest.ini               # pytest settings
├── run.py                   # Start script
└── venv/                    # Python virtual environment
```

## Prerequisites

- Python 3.11 or higher
- Grok API key from [x.ai](https://x.ai/api)
- Modern browser with microphone support (and WebGL for custom characters)
- Optional: a [Hugging Face](https://huggingface.co) account and read token, for custom characters
- Optional: Node.js 22, only to run the JavaScript tests

## Quick Start

### 1. Setup Virtual Environment

```bash
# Create virtual environment (if not already done)
python -m venv venv

# Activate it
# Windows:
venv\Scripts\activate

# macOS/Linux:
source venv/bin/activate
```

### 2. Install Dependencies

```bash
pip install -r requirements.txt
```

For running the tests and the linter, install `requirements-dev.txt` instead (it includes `requirements.txt`). `requirements.lock` holds the exact versions the test suite passed with (Python 3.13.2, Windows 11); use `pip install -r requirements.lock` in a fresh venv to reproduce them.

### 3. Configure API Key

> **Note:** see [Models and Pricing](#models-and-pricing) below. The Grok Voice Agent costs **$0.08 per minute connected**, and each dynamic background image costs **$0.06** (at the 2k resolution the app requests).

Copy `.env.example` to `.env` in the project root and fill in your key:

```bash
# Windows:
copy .env.example .env

# macOS/Linux:
cp .env.example .env
```

```env
XAI_API_KEY=your_grok_api_key_here
PORT=8080
```

Every other setting in `.env.example` is optional and shown with its default. `HF_TOKEN` is only needed for custom characters. Never commit `.env`.

**Get your API key from [x.ai/api](https://x.ai/api)**

### 4. Run the Server

```bash
python run.py
```

> First startup with STT/TTS mode may take longer while the backend auto-downloads Moonshine's English Medium Streaming model.

### 5. Open in Browser

Navigate to: **http://localhost:8080**

The server listens only on this computer (`Uvicorn running on http://127.0.0.1:8080`). To reach it from other devices, set `HOST` in `.env` (see [Model and API settings](#model-and-api-settings-env)).

Click the microphone button 🎙️ to start talking!

## Models and Pricing

| What | Model | Price |
|---|---|---|
| Grok Voice Agent (realtime voice) | `grok-voice-3.0` | **$0.08 per minute connected** (plus $0.004 per text input, used by the vision flow) |
| Web and X search in Voice Agent mode | `web_search`, `x_search` tools | $5 per 1,000 calls |
| Chat in STT/TTS mode, background topic checks, vision, character image checks | `grok-4.6` (Responses API, reasoning effort `low`) | **$2.00 / M input tokens** ($0.50 cached) + **$6.00 / M output tokens** |
| Speech in STT/TTS mode | Grok TTS | **$15.00 / M characters** (charged only for generated output) |
| Speech recognition in STT/TTS mode | Moonshine English Medium Streaming (local) | **$0** (open-source) |
| Dynamic backgrounds | `grok-imagine-image-2.0` | **$0.06 per image at 2k** (what the app requests), $0.04 at 1k |
| Creating a custom character | `grok-imagine-image-2.0` + `grok-4.6` | **about $0.10**, plus one See-Through run on Hugging Face (free quota, rolling 24 hours) |

Cost notes:

- **`grok-4.6` always reasons.** Reasoning cannot be switched off on this model (`none` is rejected); the app uses `low`, the smallest accepted effort. Reasoning tokens are billed as output tokens, and in testing each call also carried about 1,150 cached input tokens beyond the prompt. Topic checks and STT/TTS replies therefore cost a few times more per call than on older Grok models.
- **STT/TTS mode** is billed per reply, not per connected minute, so long sessions, especially with pauses, usually cost less than in Voice Agent mode. In testing, one short reply (one `grok-4.6` call plus about 250 characters of speech) cost about $0.01. Replies take several seconds to start (about 5 to 9 seconds in testing), because the whole reply is generated before speech synthesis begins.
- **Voice Agent mode** is billed per connected minute. Stop the conversation when you are done.
- **Dynamic backgrounds** cost one `grok-4.6` topic check per assistant reply while the toggle is on, plus one image ($0.06) whenever the topic or mood changes. Set `XAI_BACKGROUND_RESOLUTION=1k` to pay $0.04 per image, or turn the toggle off to stop both (character moods then stop too).
- **Custom characters**: generating a set of portraits costs about $0.10 (two 1k images at $0.04 each plus two short `grok-4.6` image checks; `CHARACTER_CANDIDATES` changes the count). Creating the character from a portrait, and Retry, make no xAI calls; they use Hugging Face's free GPU quota (see [Cost and daily quota](#cost-and-daily-quota)).

### Model and API settings (`.env`)

All optional; the defaults are shown. An empty value counts as unset.

| Variable | Default | Meaning |
|---|---|---|
| `XAI_API_KEY` | (none, required) | Your xAI API key |
| `PORT` | `8080` | Port the web server listens on |
| `HOST` | `127.0.0.1` | Address the web server listens on. `127.0.0.1` accepts only this computer. `0.0.0.0` lets other devices on your network use the app, and your xAI key, because there is no login; their browsers also allow the microphone only over HTTPS. |
| `MOONSHINE_VOICE_CACHE` | Moonshine's own default | Folder for the Moonshine STT model cache |
| `XAI_CHAT_MODEL` | `grok-4.6` | LLM for STT/TTS chat, background topic analysis, vision and character image checks |
| `XAI_CHAT_REASONING_EFFORT` | `low` | Reasoning effort for the chat model (`grok-4.6`: `low`, `medium`, `high` or `xhigh`) |
| `XAI_VOICE_MODEL` | `grok-voice-3.0` | Model for the realtime voice agent |
| `XAI_VOICE_REASONING_EFFORT` | `high` | Reasoning effort for the realtime voice agent (`high` or `none`) |
| `XAI_IMAGE_MODEL` | `grok-imagine-image-2.0` | Image model for dynamic backgrounds and character portraits |
| `XAI_BACKGROUND_RESOLUTION` | `2k` | Resolution of dynamic background images (`1k` or `2k`) |

The resolved models are logged at startup (`🧠 Models: ...`) and returned by `GET /health`. The settings for custom characters are listed under [Custom Characters](#character-settings-env).

## Usage

1. **Start a conversation** - Click the microphone button or press Space
2. **Talk** - Speak naturally, the AI will respond with voice
3. **Watch the avatar** - Lips sync to the AI's speech
4. **Load custom model** - Click "Load Custom" to browse for your own Live2D models
5. **Change voice & edit personality** - Click "Edit Personality" to choose a language, filter voices by gender, select from 164 voices, and customize the AI's personality
6. **Toggle dynamic background** - Click the dynamic background toggle to turn on/off AI-generated backgrounds that change based on conversation topics (the browser remembers your choice)
7. **Create a character** - Click "✨ Create Character" to make your own animated 2D avatar (see [Custom Characters](#custom-characters))

### Voice Pipeline Modes

- **Grok Voice Agent (default)**:
   - Realtime voice-to-voice mode on `grok-voice-3.0`, with web and X search available to the model.
   - Language and voice configured via the Edit Personality modal.
   - You can interrupt the avatar by speaking; its reply stops.

- **STT/TTS Mode (English-only)**:
   - Uses Moonshine English Medium Streaming STT locally.
   - Sends the transcript text, with the recent conversation history, to `grok-4.6` through the Responses API with reasoning effort `low`.
   - Speaks the reply through Grok Streaming TTS.
   - Starts listening automatically (no dedicated on/off button).

## Custom Characters

Make your own animated companion from a text description:

1. Click **✨ Create Character** and describe the character in up to 500 characters, for example "a shy librarian with silver twin-tails and round glasses". Click **Generate** (about $0.10).
2. Two portraits appear (set `CHARACTER_CANDIDATES` for more), generated by Grok Imagine. Each has small check chips (one character, facing viewer, eyes open, mouth open, face clear, plain background); ⚠ marks a likely problem, with the reason on hover. The checks only inform your choice. Pick a portrait and give it a name.
3. Click **Create**. The portrait is split into animation layers by [See-Through](https://github.com/shitagaki-lab/see-through), which usually takes a few minutes. You can close the window: the character keeps being made, and a message appears when it is ready (with **Use now**) or if it fails.

The character then appears under **My Characters** in the avatar menu. It idles, blinks, follows your mouse pointer, moves its hair with spring physics, and moves its mouth when the AI speaks, in both voice pipelines. With dynamic backgrounds on, its expression follows the mood of the conversation (smile, surprise, half-closed eyes or a flat stare) for 20 seconds at a time. The Kei Live2D avatar is unchanged; choose it from the menu to switch back. Live2D is paused while a character is shown, so only one avatar uses the graphics card at a time.

### Hugging Face token (`HF_TOKEN`)

Layer separation runs on the public Hugging Face Space [`24yearsold/see-through-demo`](https://huggingface.co/spaces/24yearsold/see-through-demo) by default. Without a token, runs count against the smallest, anonymous GPU quota, which may be too small for a run to start (see [Cost and daily quota](#cost-and-daily-quota)). Create a Hugging Face **read** token and add it to `.env`:

```env
HF_TOKEN=your_hugging_face_read_token
```

The token is never logged. Calling a public Space needs no special permission, so a **fine-grained** token with no scopes works too. Testing on 2026-12-11 confirmed that runs made with a fine-grained token count against your account's quota, not the anonymous one. After two runs of about a minute each, Hugging Face reported 172 of the account's 300 seconds left.

### Cost and daily quota

- **xAI:** about $0.10 per set of portraits (two 1k images from `grok-imagine-image-2.0` plus two short `grok-4.6` image checks).
- **Hugging Face:** one See-Through run per character (and per Retry). The Space runs on ZeroGPU, which gives each user an amount of GPU time: about **2 minutes** without a token, **5 minutes** with a free account, and **40 minutes** with a PRO account.
  - The window is a **rolling 24 hours**, not a calendar day, so nothing resets at midnight. As far as testing showed, the time a run uses comes back 24 hours after that run, so after two runs the first run's time returns first.
  - One run used about 1 minute of GPU time in testing. But ZeroGPU starts a run only while the 180 seconds the Space requests are still left in your quota.
  - So a fresh free account allows about **two characters per rolling 24 hours**. In testing, the third run was refused with 172 seconds left. Without a token, a run may not start at all.
  - A PRO account or your own GPU server lifts that limit.
- When the quota is used up, the character is marked failed with a clear message: *"Hugging Face's free GPU quota for today is used up. Try again tomorrow, add a Hugging Face PRO token, or use your own GPU server."*
  - When Hugging Face's error gives a retry time, it is added to the message as a time on this computer's clock, rounded up to the minute, for example *"Hugging Face says you can try again after 22:18 on 11 Dec 2026 (local time)."* The time stays correct however long after the failure you read it.
  - Hugging Face's full wording goes to the server log.
  - Nothing retries automatically; use **Retry** on that character later.
- One character is made at a time. Others wait with "Waiting for another character to finish".

### Privacy

- Your description is sent to xAI to generate the portraits, and the portraits are sent to `grok-4.6` for the image check (with `store: false`).
- With the default provider, **the portrait you choose is sent to Hugging Face** for layer separation. The window says so before you generate.
- To keep it on your own hardware, run See-Through on your own GPU machine (an NVIDIA GPU with at least 8 GB of VRAM) and set `SEETHROUGH_URL` in `.env`, for example `SEETHROUGH_URL=http://192.168.1.20:7860`. "My GPU server" then becomes selectable in the window. See [docs/see-through-self-hosted.md](docs/see-through-self-hosted.md); running the Space outside Hugging Face has not been verified yet.
- Characters are stored locally in `characters/` (git-ignored): `character.json`, the chosen portrait, the layered `layers.psd` and an optional `rig-settings.json`. Generated portraits are deleted when the server starts and they are more than 24 hours old (the chosen one is copied into the character's folder first).

### Managing characters

The **My characters** list at the bottom of the Create Character window offers Rename, Delete, Retry (failed characters only), **Download PSD**, **Fix neck seam**, **Import tuning…** and **Remove tuning**.

- **Fix neck seam** merges the neck layer into the clothing layer, for a character whose neck tears away from its body when the head turns. It is off by default, because the test character showed no seam.
- **Import tuning…** fixes eyes or a mouth that were detected in the wrong place:
  1. Click **Download PSD** on that character.
  2. Open the Anime2.5DRig demo at [https://852wa.github.io/Anime2.5DRig/](https://852wa.github.io/Anime2.5DRig/). It runs entirely in your browser and uploads nothing.
  3. Drop the PSD in, fix the anchors (press `E` for the anchor editor), and export the settings.
  4. Back here, choose **Import tuning…** on that character and pick the exported file.

  The file is checked against the character's PSD before it is stored. A settings file made for a different PSD, or a file that is not an Anime2.5DRig settings export, is refused and nothing is stored. **Remove tuning** deletes an imported file again.

### Character settings (`.env`)

All optional; the defaults are shown.

| Variable | Default | Meaning |
|---|---|---|
| `HF_TOKEN` | empty | Hugging Face read token (empty = anonymous quota). Never logged. |
| `SEETHROUGH_SPACE` | `24yearsold/see-through-demo` | Hugging Face Space used by the default provider |
| `SEETHROUGH_URL` | empty | Base URL of your own See-Through server, for example `http://192.168.1.20:7860`. Empty = that provider is off. |
| `SEETHROUGH_RESOLUTION_HF` | `768` | Resolution sent to the Hugging Face Space |
| `SEETHROUGH_RESOLUTION_SELF` | `1280` | Resolution sent to your own server |
| `SEETHROUGH_TIMEOUT_S` | `900` | Overall time limit per character in seconds, queue time included |
| `CHARACTER_CANDIDATES` | `2` | Portraits generated per request (1 to 10) |
| `CHARACTER_IMAGE_RESOLUTION` | `1k` | Portrait resolution (`1k` or `2k`; See-Through works at 768 to 1280, so `2k` only adds cost) |
| `CHARACTER_IMAGE_QUALITY` | empty | Portrait quality (`low`, `medium` or `auto`; empty = the API default, `auto`) |
| `CHARACTER_FAKE_BACKEND` | `0` | `1` = development mode without paid calls (see below) |
| `CHARACTER_FAKE_FIXTURES` | `tests/fixtures/local` | Folder with the fake backend's fixtures |

### Development without paid calls (fake backend)

With `CHARACTER_FAKE_BACKEND=1`, character creation makes no xAI or Hugging Face calls. The portraits are a recorded test image repeated `CHARACTER_CANDIDATES` times, with every check passing, and "layer separation" copies a recorded PSD after about 5 seconds. Voice conversations, backgrounds and vision still use the real APIs.

The fixtures are `character_source.png` (or `.jpg` / `.webp`) and `character.psd` in `tests/fixtures/local/` (git-ignored; written once by `scripts/probe_seethrough.py`, which makes live calls), or in the folder named by `CHARACTER_FAKE_FIXTURES` (a relative path is resolved from the repo root). In fake mode the server logs a warning banner at startup, and it refuses to start if the fixtures are missing.

### Known limits

- **Moods need dynamic backgrounds on.** They come from the same topic analysis, so with the background toggle off the character keeps a neutral face.
- **Closed eyes and closed mouth are generic.** See-Through never produces closed eyes or a closed mouth, so blinking and the closed mouth use built-in generic parts, scaled and coloured to fit the character.
- **The mouth has one open shape.** It crossfades between the open and the closed mouth and is stretched by vowel; it does not have the five vowel shapes of the Kei model.
- **Neck under the chin.** On some characters the clothing layer's repainted collar covers the neck under the chin (a grey "bib" where the portrait shows skin). Fix neck seam does not change this.
- **Not Spine or Live2D.** A character is a layered PSD plus optional tuning settings for the Anime2.5DRig rig. It cannot be opened in the Spine or Live2D editors.
- **Reloading during generation.** Reloading the page while portraits are still being generated loses that set (the page asks before leaving). A finished set survives a reload.

### Licences

- **See-Through** (layer separation): code under Apache-2.0, model weights under OpenRAIL++. The weights' use restrictions must be passed on only if you offer the decomposer to other people (for example as a service); using it for yourself, through the Space or on your own GPU, adds no obligations.
- **Anime2.5DRig** (rig and renderer, vendored unmodified in `static/vendor/anime25drig/`): MIT, © 2026 hakoniwa.
- **ag-psd** (PSD reader, inside `ag-psd.min.js`): MIT. The bundle also contains pako (MIT, with zlib-licensed parts), base64-js (MIT), buffer (MIT), ieee754 (BSD-3-Clause) and a JPEG decoder under Apache-2.0. All licence texts are in [static/vendor/anime25drig/NOTICE.md](static/vendor/anime25drig/NOTICE.md).

## Adding Custom Live2D Models (Lipsync may not work properly on custom models)

1. Place your model folder in `static/models/`
2. Add an option to the dropdown in `static/index.html`:
   ```html
   <option value="/static/models/your_model/your_model.model3.json">Your Model</option>
   ```
3. Or use the "Load Custom" button to browse for `.model3.json` files

## Testing

```bash
pip install -r requirements-dev.txt

python -m pytest                        # Python tests
python -m ruff check app tests scripts  # lint
node --test tests/js/                   # JavaScript tests (Node.js 22)
```

The automated tests make no network calls. The JavaScript tests that use the recorded character `tests/fixtures/local/character.psd` are skipped when it is absent.

### End-to-end voice test (live and billed)

`scripts/smoke_ws.py` talks to the app's own `/ws` endpoint the way the browser does, using recorded speech instead of a microphone, and checks a normal turn, barge-in and vision (Voice Agent mode) or a normal turn (STT/TTS mode). The vision check also looks at what the avatar said. It fails if the spoken reply uses a common "can't see" phrase ("I can't quite see it", "I can't make it out", "it's too blurry", …), or if it does not name the apple in the test picture (apple, red or fruit) although the vision analysis does. It prints that reply, cut to 160 characters. Start the server without auto-reload first, then run it from a second terminal:

```bash
python -m uvicorn app.main:app --host 127.0.0.1 --port 8080

python scripts/smoke_ws.py --mode realtime
python scripts/smoke_ws.py --mode local
```

> **Cost warning:** every run makes real, billed xAI calls through your server (realtime voice plus one vision call, or chat and TTS). A full run costs under about $0.25. Do not loop it. It needs the recorded speech fixtures in `tests/fixtures/local/` (`speech_normal.pcm`, `speech_vision.pcm`, `vision.jpg`), which `scripts/probe_xai.py` records (also billed).

Other scripts in `scripts/`:

- `sync_voices.py` compares `static/voices.json` with xAI's voice list (free); its `--validate` and `--realtime-check` options make billed calls.
- `probe_xai.py` and `probe_seethrough.py` are the live API probes that recorded the test fixtures (billed / uses Hugging Face quota).
- `record_b3_run.py` records one real layer-separation run through the app's own See-Through client (about a minute of Hugging Face GPU time, and 3 minutes of quota must be left for it to start; no xAI cost).

## License

MIT. Third-party code vendored for custom characters keeps its own licence; see [Licences](#licences).
