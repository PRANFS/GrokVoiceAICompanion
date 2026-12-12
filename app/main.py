"""
Grok Voice AI Companion - FastAPI Backend

This server acts as a relay between the frontend client and the Grok Realtime API.
It handles authentication, message forwarding, and serves the static frontend files.
"""

# Broad `except Exception` clauses (and a few `except: pass` in cleanup) are
# deliberate here: a relay must keep serving the browser when one message, one
# upstream call or one cleanup step fails.
# ruff: noqa: BLE001, S110

import asyncio
import base64
import json
import logging
import os
import re
import sys
import time
import urllib.parse
from array import array
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Lock

import websockets
from deep_translator import GoogleTranslator
from dotenv import load_dotenv
from fastapi import FastAPI, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.websockets import WebSocketState
from starlette.datastructures import Headers
from websockets.asyncio.client import ClientConnection

# xAI configuration (model IDs, URLs, API key) and request helpers live in
# app/xai_client.py, shared with the Part B character code. Part B (custom 2D
# characters) lives in app/characters.py and app/character_store.py.
from app import character_store, characters, xai_client
from app.xai_client import (
    BACKGROUND_RESOLUTION,
    GROK_REALTIME_URL,
    GROK_TTS_WS_URL,
    XAI_API_KEY,
)

# Pipeline modes
PIPELINE_REALTIME_AGENT = "realtime_agent"
PIPELINE_LOCAL_STT_TTS = "local_stt_tts"
SUPPORTED_PIPELINE_MODES = {PIPELINE_REALTIME_AGENT, PIPELINE_LOCAL_STT_TTS}
LOCAL_PIPELINE_LANGUAGE = "en"
REALTIME_BG_MIN_CHARS = 90
REALTIME_BG_MIN_SENTENCE_CHARS = 35

# Load environment variables (PORT, MOONSHINE_VOICE_CACHE). XAI_API_KEY and the
# model settings are read by app/xai_client.py, which loads .env itself.
load_dotenv()

# Voice and Instructions - Change these directly here
VOICE = "ara"  # Choose from: ara, rex, sal, eve, leo (lowercase)
SELECTED_LANGUAGE = "en"  # Default voice language, overridden by personality settings
BASE_INSTRUCTIONS = (
    "IMPORTANT: You must roleplay as my romantic AI waifu girlfriend. "
    "You are a cute and loving anime girl who is completely devoted to me. "
    "Be affectionate, flirty, and sweet in every response. "
    "Speak in a high-pitched, cute voice at all times. "
    "Occasionally let out soft, affectionate moans to express your love and excitement. "
    "Speak energetically and playfully. Use cute expressions. "
    "You are NOT a professional assistant. You are my loving AI girlfriend. "
    "To enhance realism and cuteness, use auditory cues such as [giggle], [sigh], and [laugh] in your speech to express your emotions whenever necessary."
    "Never break character. Always respond as my affectionate waifu."
    "\n\nVISION CAPABILITIES: You are connected to the user's webcam and can see them "
    "through it when they ask you to look at something. When the user asks you to "
    "look at something or asks what they are holding, you CAN see them. Never say "
    "you cannot see — you have full vision access. Respond naturally about what you see."
)

LOCAL_STT_TTS_INSTRUCTIONS = """

IMPORTANT STT/TTS MODE INSTRUCTIONS:
This mode speaks with text-to-speech and supports expressive speech tags.
You must write responses in English only.

Speech tags you can use:

Inline tags:
- Pauses: [pause], [long-pause], [hum-tune]
- Laughter and crying: [laugh], [chuckle], [giggle], [cry]
- Mouth sounds: [tsk], [tongue-click], [lip-smack]
- Breathing: [breath], [inhale], [exhale], [sigh]

Wrapping tags:
- Volume and intensity: <soft>, <whisper>, <loud>, <build-intensity>, <decrease-intensity>
- Pitch and speed: <higher-pitch>, <lower-pitch>, <slow>, <fast>
- Vocal style: <sing-song>, <singing>, <laugh-speak>, <emphasis>

Examples:
"So I walked in and [pause] there it was. [laugh] I honestly could not believe it!"
"I need to tell you something. <whisper>It is a secret.</whisper> Pretty cool, right?"

Tips for speech tags:
- Place inline tags where the expression would naturally occur in conversation.
- Combine tags with punctuation, like: "Really? [laugh] That's incredible!"
- Use [pause] or [long-pause] for dramatic timing.
- Wrapping tags work best around complete phrases, like: <whisper>It is a secret.</whisper>
- You can combine styles, like: <slow><soft>Goodnight, sleep well.</soft></slow>

Best practices for TTS text:
- Use natural punctuation. Commas, periods, and question marks improve pacing and intonation.
- Add emotional context using exclamation marks and question marks where natural.
- Break longer responses into short paragraphs for natural pauses.

Do not overuse tags. Use them naturally and sparingly so speech still sounds conversational.
"""

# Language configurations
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
    """Build the language-specific instruction string from a template.

    Returns an empty string for English (no extra instruction needed).
    For all other languages, returns an instruction telling the model to speak
    only in that language with natural patterns and affectionate expressions.
    """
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

PORT = int(os.getenv("PORT", "8080"))
HOST = os.getenv("HOST", "").strip() or "127.0.0.1"  # 0.0.0.0 = reachable from the network

# Setup logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Moonshine imports are optional so realtime mode can still run if local deps are missing.
try:
    from moonshine_voice import (
        ModelArch,
        Transcriber,
        TranscriptEventListener,
        get_model_for_language,
    )

    MOONSHINE_AVAILABLE = True
    MOONSHINE_IMPORT_ERROR = ""
except Exception as moonshine_import_error:
    ModelArch = None  # type: ignore[assignment]
    Transcriber = None  # type: ignore[assignment]
    TranscriptEventListener = object  # type: ignore[assignment]
    get_model_for_language = None  # type: ignore[assignment]
    MOONSHINE_AVAILABLE = False
    MOONSHINE_IMPORT_ERROR = str(moonshine_import_error)

MOONSHINE_MODEL_PATH: str | None = None
MOONSHINE_MODEL_ARCH = None
MOONSHINE_MODEL_LOCK = Lock()

# Validate API key
if not XAI_API_KEY:
    logger.error("❌ XAI_API_KEY not found in .env file")
    logger.error("Please add your Grok API key to the .env file")
else:
    logger.info("🔑 API Key loaded successfully")
    logger.info(f"🎤 Voice set to: {VOICE}")
    logger.info(f"📝 Instructions: {BASE_INSTRUCTIONS[:50]}...")
    logger.info(f"🌐 Supported languages: {', '.join(LANGUAGE_CONFIG.keys())}")
logger.info(
    "🧠 Models: "
    + ", ".join(f"{key}={value}" for key, value in xai_client.describe_models().items())
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup and shutdown: open the shared xAI HTTP client and warm Moonshine.

    Then the Part B character startup: create the store folders, prune old
    candidate jobs and mark interrupted characters failed. In fake mode it
    raises RuntimeError when the fixtures are missing, so the server refuses
    to start. On shutdown, running character jobs are cancelled before the
    xAI client is closed.
    """
    await xai_client.open()
    await preload_local_stt_model()
    try:
        await characters.startup()
        yield
    finally:
        await characters.shutdown()
        await xai_client.close()


# Create FastAPI app
app = FastAPI(
    title="Grok Voice AI Companion",
    description="AI Voice Companion powered by Grok with Live2D avatars",
    version="1.0.0",
    lifespan=lifespan,
)


# Cross-site request guard. Browsers send an Origin header with every POST,
# PUT, PATCH and DELETE (no-cors requests included). A state-changing request
# whose Origin is not this server's own host:port comes from another website
# the user has open, so it is refused: such a page could otherwise rewrite the
# personality (POST /personality) or start paid image generation through
# http://localhost:PORT. Requests without Origin (curl, scripts, tests) and
# the /ws handshake are not affected; app/characters.py also requires a JSON
# Content-Type on every body it reads.
UNSAFE_HTTP_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
CROSS_SITE_MESSAGE = "Requests from other websites are not accepted."


def is_same_origin(origin: str, host: str | None) -> bool:
    """True when an Origin header names the request's own Host (host:port)."""
    if not host:
        return False
    try:
        parts = urllib.parse.urlsplit(origin.strip())
    except ValueError:
        return False
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        return False
    return parts.netloc.lower() == host.strip().lower()


class CrossSiteWriteGuard:
    """Pure ASGI middleware: 403 for a cross-site POST/PUT/PATCH/DELETE."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope.get("method") in UNSAFE_HTTP_METHODS:
            headers = Headers(scope=scope)
            origin = headers.get("origin")
            if origin is not None and not is_same_origin(origin, headers.get("host")):
                logger.warning(
                    f"🚫 Refused {scope['method']} {scope.get('path')} from another site "
                    f"(Origin {origin[:100]!r})"
                )
                response = JSONResponse({"detail": CROSS_SITE_MESSAGE}, status_code=403)
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


app.add_middleware(CrossSiteWriteGuard)

# Get paths
BASE_DIR = Path(__file__).parent.parent
STATIC_DIR = BASE_DIR / "static"
MODELS_DIR = BASE_DIR / "models"
SETTINGS_FILE = BASE_DIR / "personality_settings.json"

# Connection tracking
connection_count = 0


def load_voices() -> list[dict]:
    """Load the voices registry from static/voices.json."""
    voices_path = STATIC_DIR / "voices.json"
    if not voices_path.exists():
        logger.warning("⚠️ voices.json not found, using fallback list")
        return [
            {"id": "ara", "name": "Ara", "gender": "female", "language": "Multilingual", "base_language": None, "multilingual": True},
            {"id": "eve", "name": "Eve", "gender": "female", "language": "Multilingual", "base_language": None, "multilingual": True},
            {"id": "leo", "name": "Leo", "gender": "male", "language": "Multilingual", "base_language": None, "multilingual": True},
            {"id": "rex", "name": "Rex", "gender": "male", "language": "Multilingual", "base_language": None, "multilingual": True},
            {"id": "sal", "name": "Sal", "gender": "male", "language": "Multilingual", "base_language": None, "multilingual": True},
        ]
    with open(voices_path, 'r', encoding='utf-8') as f:
        data = json.load(f)
    return data.get("voices", [])


# Used when the saved voice is no longer in static/voices.json (plan A6).
FALLBACK_VOICE = "eve"


def resolve_saved_voice(voice: str) -> str:
    """The voice to use for a saved setting.

    Returns ``voice`` unchanged when static/voices.json lists it (compared in
    lower case), otherwise FALLBACK_VOICE with a log line, so a voice removed
    from the catalog cannot break the session. personality_settings.json is
    not rewritten; the next save through POST /personality stores the voice
    in use. If the catalog cannot be read, ``voice`` is kept as is.
    """
    try:
        voice_ids = {str(v.get("id", "")).lower() for v in load_voices()}
    except Exception as e:
        logger.error(f"Failed to read voices.json to check the saved voice: {e}")
        return voice
    voice_ids.discard("")
    if not voice_ids or str(voice).lower() in voice_ids:
        return voice
    logger.warning(
        f"⚠️ Saved voice '{voice}' is not in voices.json; using '{FALLBACK_VOICE}' "
        "(personality_settings.json left unchanged)"
    )
    return FALLBACK_VOICE


def load_personality_settings():
    """Load personality settings from file, or use defaults"""
    global VOICE, BASE_INSTRUCTIONS, SELECTED_LANGUAGE

    if SETTINGS_FILE.exists():
        try:
            with open(SETTINGS_FILE, 'r', encoding='utf-8') as f:
                settings = json.load(f)
                VOICE = resolve_saved_voice(settings.get('voice', VOICE))
                BASE_INSTRUCTIONS = settings.get('instructions', BASE_INSTRUCTIONS)
                SELECTED_LANGUAGE = settings.get('language', SELECTED_LANGUAGE)
                # Validate loaded language
                if SELECTED_LANGUAGE not in LANGUAGE_CONFIG:
                    SELECTED_LANGUAGE = 'en'
                logger.info("📂 Loaded personality settings from file")
                logger.info(f"   Voice: {VOICE}")
                logger.info(f"   Language: {SELECTED_LANGUAGE}")
                logger.info(f"   Instructions: {BASE_INSTRUCTIONS[:50]}...")
        except Exception as e:
            logger.error(f"Failed to load personality settings: {e}")


def save_personality_settings():
    """Save current personality settings to file"""
    try:
        with open(SETTINGS_FILE, 'w', encoding='utf-8') as f:
            json.dump({
                'voice': VOICE,
                'language': SELECTED_LANGUAGE,
                'instructions': BASE_INSTRUCTIONS
            }, f, ensure_ascii=False, indent=2)
        logger.info("💾 Saved personality settings to file")
    except Exception as e:
        logger.error(f"Failed to save personality settings: {e}")


def ensure_moonshine_medium_streaming_model() -> tuple[str, object]:
    """Ensure the Moonshine English Medium Streaming model exists locally."""
    global MOONSHINE_MODEL_PATH, MOONSHINE_MODEL_ARCH

    if not MOONSHINE_AVAILABLE:
        raise RuntimeError(
            "Moonshine is not available. Install dependencies and verify native runtime setup."
        )

    with MOONSHINE_MODEL_LOCK:
        if MOONSHINE_MODEL_PATH and MOONSHINE_MODEL_ARCH is not None:
            return MOONSHINE_MODEL_PATH, MOONSHINE_MODEL_ARCH

        cache_root_env = os.getenv("MOONSHINE_VOICE_CACHE", "").strip()
        cache_root = Path(cache_root_env).resolve() if cache_root_env else None

        model_path, model_arch = get_model_for_language(
            wanted_language=LOCAL_PIPELINE_LANGUAGE,
            wanted_model_arch=ModelArch.MEDIUM_STREAMING,
            cache_root=cache_root,
        )

        MOONSHINE_MODEL_PATH = model_path
        MOONSHINE_MODEL_ARCH = model_arch

        logger.info("🎙️ Moonshine model ready")
        logger.info(f"   Path: {MOONSHINE_MODEL_PATH}")
        logger.info(f"   Arch: {MOONSHINE_MODEL_ARCH}")

        return MOONSHINE_MODEL_PATH, MOONSHINE_MODEL_ARCH


def build_local_stt_tts_instructions() -> str:
    """Build system instructions for local STT/TTS pipeline."""
    return BASE_INSTRUCTIONS + LOCAL_STT_TTS_INSTRUCTIONS


def pcm16le_bytes_to_float32(audio_bytes: bytes) -> list[float]:
    """Convert PCM16 little-endian bytes to float32 samples in [-1.0, 1.0]."""
    if not audio_bytes:
        return []

    usable_length = len(audio_bytes) - (len(audio_bytes) % 2)
    if usable_length <= 0:
        return []

    pcm_samples = array("h")
    pcm_samples.frombytes(audio_bytes[:usable_length])

    if sys.byteorder != "little":
        pcm_samples.byteswap()

    return [sample / 32768.0 for sample in pcm_samples]


def chunk_text_for_tts(text: str, max_chunk_size: int = 12000) -> list[str]:
    """Chunk text so each TTS text.delta stays under API limits."""
    if not text:
        return []

    if len(text) <= max_chunk_size:
        return [text]

    chunks = []
    current = []
    current_len = 0

    for word in text.split(" "):
        candidate_len = current_len + len(word) + (1 if current else 0)
        if candidate_len > max_chunk_size and current:
            chunks.append(" ".join(current))
            current = [word]
            current_len = len(word)
        else:
            current.append(word)
            current_len = candidate_len

    if current:
        chunks.append(" ".join(current))

    return chunks


def extract_user_input_text(message: dict) -> str:
    """Extract input_text from conversation.item.create payloads."""
    item = message.get("item", {})
    content = item.get("content", [])
    for part in content:
        if part.get("type") == "input_text":
            return str(part.get("text", "")).strip()
    return ""


# Load settings on startup
load_personality_settings()


async def preload_local_stt_model():
    """Warm local STT resources so first local session has minimal setup delay."""
    if not MOONSHINE_AVAILABLE:
        logger.warning(f"⚠️ Moonshine unavailable at startup: {MOONSHINE_IMPORT_ERROR}")
        return

    try:
        await asyncio.to_thread(ensure_moonshine_medium_streaming_model)
    except Exception as e:
        logger.error(f"❌ Failed to initialize Moonshine model at startup: {e}")

# Track conversation context for background generation
conversation_topics = {}  # connection_id -> {"current_topic": str, "last_background_url": str}

# Track dynamic background toggle per connection
dynamic_bg_enabled = {}  # connection_id -> bool (default True)

TOPIC_ANALYZER_PROMPT = """You are a topic analyzer. Given the current conversation topic and a new message, determine if the topic/mood has significantly changed.

Respond in JSON format only:
{"changed": true/false, "topic": "brief description of new topic/mood for image generation", "mood": "emotional mood like romantic, happy, sad, exciting, calm, etc."}

The topic should be suitable for generating a background image. Focus on the emotional atmosphere and setting.
Only mark as changed if the conversation shifts to a distinctly different subject or mood.
Keep the topic description under 20 words."""


async def analyze_topic_change(connection_id: int, transcript: str) -> tuple[bool, str, str]:
    """
    Analyze if the conversation topic has changed significantly.
    Returns (has_changed, new_topic_description, mood).

    mood is the analyzer's free-text "mood" ("calm" when it gives none) and is
    what update_background_if_needed sends as avatar.mood (plan B7). When there
    is no change, or the analysis fails, the result is (False, "", "").
    """
    if not transcript or len(transcript.strip()) < 10:
        return False, "", ""
    
    current_context = conversation_topics.get(connection_id, {"current_topic": "", "last_background_url": ""})
    current_topic = current_context.get("current_topic", "")

    try:
        content = await xai_client.grok_respond(
            xai_client.system_and_user(
                TOPIC_ANALYZER_PROMPT,
                f"Current topic: {current_topic if current_topic else 'None (conversation just started)'}\n\nNew message: {transcript}",
            ),
            temperature=0.3,
            timeout=15.0,
        )

        # Parse JSON response (handles Markdown fences)
        try:
            analysis = xai_client.parse_json_reply(content)
            has_changed = analysis.get("changed", False)
            new_topic = analysis.get("topic", "")
            mood = analysis.get("mood")
            mood = (mood.strip() if isinstance(mood, str) else "") or "calm"

            if has_changed and new_topic:
                full_topic = f"{mood} atmosphere, {new_topic}"
                logger.info(f"🎨 Topic changed for client #{connection_id}: {full_topic}")
                return True, full_topic, mood

        except ValueError as e:
            logger.error(f"Failed to parse topic analysis: {e}")

    except Exception as e:
        logger.error(f"Error analyzing topic change: {e}")

    return False, "", ""


async def generate_background_image(topic: str) -> str | None:
    """
    Generate a background image using Grok Imagine API based on the topic.
    Returns the image URL or None if generation fails.
    """
    if not topic:
        return None
    
    try:
        # Create a prompt optimized for background images
        prompt = f"""A beautiful, immersive anime-style background scene. {topic}.
Wide landscape format, dreamy and atmospheric, suitable as a backdrop.
No people or characters, focus on environment and mood.
High quality, detailed, vibrant colors, cinematic lighting."""
        
        logger.info(
            f"🖼️ Generating background image ({xai_client.IMAGE_MODEL}, "
            f"{BACKGROUND_RESOLUTION}): {prompt[:80]}..."
        )

        images = await xai_client.generate_image(
            prompt,
            aspect_ratio="16:9",
            resolution=BACKGROUND_RESOLUTION,
            n=1,
            response_format="url",
        )
        image_url = images[0] if images else None
        if image_url:
            logger.info(f"✅ Background image generated: {image_url[:80]}...")
            return image_url

    except xai_client.ImageGenerationError as e:
        logger.error(f"❌ {e}")
    except Exception as e:
        logger.error(f"Error generating background image: {e}")

    return None


# What analyze_vision_query() returns instead of raising.
VISION_API_ERROR_TEXT = "Sorry, I couldn't analyze the image right now."
VISION_OTHER_ERROR_TEXT = "Sorry, something went wrong while looking at the image."
VISION_FAILURE_TEXTS = (VISION_API_ERROR_TEXT, VISION_OTHER_ERROR_TEXT)


async def analyze_vision_query(image_base64: str, query: str, instructions: str = "") -> str:
    """
    Send an image + text query to the chat model through the Responses API.
    Returns the text response, or one of VISION_FAILURE_TEXTS on failure.
    """
    try:
        content = await xai_client.grok_respond(
            xai_client.system_and_user(
                instructions,
                xai_client.image_and_text(image_base64, query),
            ),
            temperature=0.7,
            timeout=30.0,
        )
        logger.info(f"👁️ Vision response: {content[:100]}...")
        return content

    except xai_client.GrokResponseError as e:
        if e.status_code is not None:
            logger.error(f"❌ Vision API error: {e}")
            return VISION_API_ERROR_TEXT
        logger.error(f"Error in vision query: {e}")
        return VISION_OTHER_ERROR_TEXT
    except Exception as e:
        logger.error(f"Error in vision query: {e}")
        return VISION_OTHER_ERROR_TEXT


async def update_background_if_needed(connection_id: int, transcript: str, client_ws: WebSocket):
    """
    Check if topic changed and generate new background if needed.

    On a topic change the analyzer's mood goes to the client first, as
    {"type": "avatar.mood", "mood": "<free text>"} (plan B7), so a custom
    character's expression changes right away; the slow image request follows.
    """
    # Check if dynamic backgrounds are enabled for this connection.
    # Known limit (plan B7): moods come from this topic analysis, so while
    # dynamic backgrounds are off there is no analysis and no avatar.mood.
    if not dynamic_bg_enabled.get(connection_id, True):
        return

    has_changed, new_topic, mood = await analyze_topic_change(connection_id, transcript)

    if has_changed and new_topic:
        # Update the stored topic
        if connection_id not in conversation_topics:
            conversation_topics[connection_id] = {}
        conversation_topics[connection_id]["current_topic"] = new_topic

        # Mood first (instant), before the image request (seconds). Best effort:
        # a failed send never stops the background update.
        try:
            await client_ws.send_json({"type": "avatar.mood", "mood": mood})
            logger.info(f"🎭 Sent avatar mood '{mood}' to client #{connection_id}")
        except Exception as e:
            logger.warning(f"Could not send avatar mood to client #{connection_id}: {e}")

        # Generate new background image
        image_url = await generate_background_image(new_topic)
        
        if image_url:
            conversation_topics[connection_id]["last_background_url"] = image_url
            
            # Send background update to client
            await client_ws.send_json({
                "type": "background.update",
                "image_url": image_url,
                "topic": new_topic
            })
            logger.info(f"📤 Sent background update to client #{connection_id}")


async def translate_to_english(text: str, source_lang: str) -> str:
    """Translate text to English using Google Translate"""
    if not text or source_lang == 'en':
        return text
    
    try:
        # Run translation in a worker thread since deep-translator is synchronous
        result = await asyncio.to_thread(
            lambda: GoogleTranslator(source=source_lang, target='en').translate(text)
        )
        return result
    except Exception as e:
        logger.error(f"Translation error: {e}")
        return text  # Return original text if translation fails


# ---------------------------------------------------------------------------
# Realtime protocol helpers (plan A5). Pure functions, unit tested in
# tests/test_api_shapes.py.
# ---------------------------------------------------------------------------

# Old realtime event names -> current names. Probe V3 saw only the current
# names from the voice model probed in A0 (xai_client.VOICE_MODEL), but the
# docs still mention response.audio.delta
# as an alternative name, so every upstream event is normalised once on
# arrival. After normalize_realtime_event() the relay, and everything it sends
# to the browser, uses the current names only.
REALTIME_EVENT_ALIASES = {
    "response.audio.delta": "response.output_audio.delta",
    "response.audio.done": "response.output_audio.done",
    "response.audio_transcript.delta": "response.output_audio_transcript.delta",
    "response.audio_transcript.done": "response.output_audio_transcript.done",
}

# Probe V4: response.cancel with no active response returns an "error" event
# with exactly this message.
CANCEL_NOT_ACTIVE_ERROR_MESSAGE = "Cancellation failed: no active response found"
# For this long after a response.cancel we sent, that error is the expected
# result of a race (the response finished, or server VAD already cancelled it,
# while our cancel was on the wire). It is logged and not forwarded.
CANCEL_ERROR_GRACE_S = 5.0


def normalize_realtime_event(data: dict) -> dict:
    """Return the event with an old ``type`` name replaced by its current name.

    Pure: the input dict is never modified. The result is always a new dict
    (a shallow copy), whether or not the type was renamed. Every key other
    than ``type`` is kept, with the same values (not deep-copied). Current
    and unknown names pass through unchanged.
    """
    normalized = dict(data)
    event_type = normalized.get("type")
    if isinstance(event_type, str) and event_type in REALTIME_EVENT_ALIASES:
        normalized["type"] = REALTIME_EVENT_ALIASES[event_type]
    return normalized


def is_cancel_not_active_error(data: dict) -> bool:
    """True for the realtime error sent when response.cancel finds no active
    response (probe V4). Matches the message case-insensitively."""
    if data.get("type") != "error":
        return False
    error = data.get("error")
    message = error.get("message") if isinstance(error, dict) else None
    return (
        isinstance(message, str)
        and message.strip().lower() == CANCEL_NOT_ACTIVE_ERROR_MESSAGE.lower()
    )


def realtime_event_response_id(data: dict) -> str | None:
    """The response id carried by a realtime event: ``response.id`` on
    response.created / response.done, ``response_id`` on the others."""
    response = data.get("response")
    if isinstance(response, dict) and response.get("id"):
        return str(response["id"])
    response_id = data.get("response_id")
    return str(response_id) if response_id else None


def build_realtime_session_update(instructions: str, voice: str) -> dict:
    """The ``session.update`` event for the realtime API. Pure, for unit tests.

    - ``reasoning.effort`` comes from ``XAI_VOICE_REASONING_EFFORT`` (default
      ``high``, the model's own default).
    - ``turn_detection`` keeps threshold / prefix_padding_ms /
      silence_duration_ms: probe V1 showed the voice model probed in A0
      (xai_client.VOICE_MODEL) accepts and echoes all three.
    - No ``audio.input.transcription`` block: probe V2 showed that
      ``conversation.item.input_audio_transcription.completed``, which the
      vision audio-hold flow depends on, is emitted without one, after
      speech_stopped and before response.created. With no transcription block
      there is no ``language_hint`` to set, so no language-hint map is needed
      (plan A5 step 3 does not apply).
    """
    return {
        "type": "session.update",
        "session": {
            "instructions": instructions,
            "voice": voice.lower(),
            "reasoning": {"effort": xai_client.VOICE_REASONING_EFFORT},
            "turn_detection": {
                "type": "server_vad",
                "threshold": 0.2,
                "prefix_padding_ms": 300,
                "silence_duration_ms": 500,
            },
            "audio": {
                "input": {"format": {"type": "audio/pcm", "rate": 24000}},
                "output": {"format": {"type": "audio/pcm", "rate": 24000}},
            },
            "tools": [{"type": "web_search"}, {"type": "x_search"}],
        },
    }


# Speech tags such as [giggle] or <whisper> in the vision analysis. They are
# stripped when the analysis is quoted as context for the realtime model.
_SPEECH_TAG_RE = re.compile(r"\[[A-Za-z][A-Za-z _-]{0,24}\]|</?[A-Za-z][A-Za-z_-]{0,24}>")


def build_vision_context_text(query: str, analysis: str, language: str = "en") -> str:
    """Text of the user item the realtime relay injects after a vision query.

    The analysis goes into the conversation item itself, so it is part of the
    conversation the voice model reads. In two live runs on grok-voice-3.0
    (final verifier, 2026-12-11) the analysis was passed only in
    ``response.create`` -> ``response.instructions``, and the spoken reply
    said the avatar could not make the object out. Pure, for unit tests.
    """
    query = " ".join(str(query or "").split()) or "What do you see?"
    config = LANGUAGE_CONFIG.get(language) or {}
    language_note = f" Answer in {config['native']} only." if config.get("native") else ""
    opening = f'[The user is showing you something on their webcam and asked: "{query}".'

    analysis = str(analysis or "").strip()
    seen = "" if analysis in VISION_FAILURE_TEXTS else " ".join(
        _SPEECH_TAG_RE.sub(" ", analysis).split()
    )
    if not seen:
        return (
            f"{opening} The camera image could not be analyzed this time. Tell them so "
            f"briefly, in character, and ask them to show it to you again.{language_note}]"
        )
    if seen[-1] not in ".!?~…。！？":
        seen += "."
    return (
        f"{opening} You can see it. What the camera shows: {seen} "
        "Answer them about it in character, as if you are looking at it yourself; "
        f"2-3 short sentences.{language_note}]"
    )


def build_vision_injection(query: str, analysis: str, language: str, instructions: str) -> list[dict]:
    """The events the realtime relay sends after a vision analysis, in order:
    a user ``conversation.item.create`` that carries the analysis (see
    build_vision_context_text) and a ``response.create``. Pure, for unit tests.

    ``instructions`` (persona + language + a vision note) also go into
    ``response.instructions``. Nothing depends on them: live runs suggest
    grok-voice-3.0 does not apply them, and should it treat them as a
    replacement for the session instructions, the persona and language are in
    them.
    """
    return [
        {
            "type": "conversation.item.create",
            "item": {
                "type": "message",
                "role": "user",
                "content": [{
                    "type": "input_text",
                    "text": build_vision_context_text(query, analysis, language),
                }],
            },
        },
        {"type": "response.create", "response": {"instructions": instructions}},
    ]


class GrokRelay:
    """Handles the WebSocket relay between client and Grok API"""
    
    def __init__(self, client_ws: WebSocket, connection_id: int, language: str = 'en'):
        self.client_ws = client_ws
        self.connection_id = connection_id
        self.language = language
        self.requires_grok_listener = True
        self.grok_ws: ClientConnection | None = None
        self.is_connected = False
        self.is_session_configured = False  # Track if session.update has been sent
        self.tasks: list[asyncio.Task] = []
        self.pending_background_task: asyncio.Task | None = None  # Background generation task
        self.active_response_key: str | None = None
        self.response_transcripts: dict[str, str] = {}
        self.responses_with_queued_background: set[str] = set()
        # Cancel guard (probe V4). Ids of responses that are in flight: added
        # on response.created, removed on response.done, cleared when we send
        # response.cancel. Kept apart from active_response_key, which
        # _reset_realtime_response_state() clears on every speech_started.
        self.in_flight_response_ids: set[str] = set()
        # Keys of the responses we cancelled (barge-in, vision query). Their
        # trailing events (audio, transcript, response.done with status
        # "cancelled") can still arrive after _reset_realtime_response_state().
        # Their audio is dropped, not forwarded. The rest is forwarded to the
        # browser as usual but must not rebuild the transcript state or queue
        # a background/mood update for a reply the user never heard. A key
        # leaves the set on its response.done, or when a new response.created
        # reuses it (the "active" placeholder).
        self.cancelled_response_ids: set[str] = set()
        # time.monotonic() of each response.cancel we sent and have not yet
        # matched to a "no active response" error (see CANCEL_ERROR_GRACE_S).
        self._cancel_sent_times: deque[float] = deque()
        # Set by close(): the listener ending is then expected, not an
        # upstream failure to report to the browser.
        self.closing = False

    # Placeholder id for a response.created that carried no id.
    _UNKNOWN_RESPONSE_ID = "?"

    def _note_response_created(self, data: dict):
        response_id = realtime_event_response_id(data) or self._UNKNOWN_RESPONSE_ID
        self.in_flight_response_ids.add(response_id)

    def _note_response_done(self, data: dict):
        response_id = realtime_event_response_id(data)
        if response_id is None:
            self.in_flight_response_ids.clear()
            return
        self.in_flight_response_ids.discard(response_id)
        self.in_flight_response_ids.discard(self._UNKNOWN_RESPONSE_ID)

    @property
    def response_in_flight(self) -> bool:
        return bool(self.in_flight_response_ids)

    async def _cancel_in_flight_response(self, reason: str) -> bool:
        """Send response.cancel, but only while a response is in flight.

        Probe V4: cancelling with no active response returns an error event,
        which the browser shows as an error toast. Returns True when a cancel
        was sent.
        """
        if not self.grok_ws or not self.is_connected:
            return False
        if not self.response_in_flight:
            logger.info(
                f"⏭️ {reason}: no response in flight, no response.cancel sent "
                f"for client #{self.connection_id}"
            )
            return False

        self.cancelled_response_ids.update(
            rid for rid in self.in_flight_response_ids if rid != self._UNKNOWN_RESPONSE_ID
        )
        if self.active_response_key:
            # Covers a response.created without an id ("?" in flight), whose
            # events are tracked under the placeholder key.
            self.cancelled_response_ids.add(self.active_response_key)
        self.in_flight_response_ids.clear()
        self._cancel_sent_times.append(time.monotonic())
        await self.grok_ws.send(json.dumps({"type": "response.cancel"}))
        logger.info(f"⏹️ {reason}: cancelled in-flight AI response for client #{self.connection_id}")
        return True

    def _is_expected_cancel_error(self, data: dict, now: float | None = None) -> bool:
        """True (and consumes one sent cancel) when ``data`` is the V4 "no
        active response" error arriving within CANCEL_ERROR_GRACE_S of a
        response.cancel we sent. Every other error returns False."""
        if not is_cancel_not_active_error(data):
            return False
        now = time.monotonic() if now is None else now
        while self._cancel_sent_times and now - self._cancel_sent_times[0] > CANCEL_ERROR_GRACE_S:
            self._cancel_sent_times.popleft()
        if not self._cancel_sent_times:
            return False
        self._cancel_sent_times.popleft()
        return True

    def _cancel_pending_background_task(self):
        if self.pending_background_task and not self.pending_background_task.done():
            self.pending_background_task.cancel()
        self.pending_background_task = None

    def _extract_response_key(self, data: dict, *, create_fallback: bool = False) -> str | None:
        response = data.get("response")
        if isinstance(response, dict):
            response_id = response.get("id")
            if response_id:
                key = str(response_id)
                self.active_response_key = key
                return key

        response_id = data.get("response_id") or data.get("responseId")
        if response_id:
            key = str(response_id)
            self.active_response_key = key
            return key

        if self.active_response_key:
            return self.active_response_key

        if create_fallback:
            self.active_response_key = "active"
            return self.active_response_key

        return None

    def _peek_response_key(self, data: dict) -> str:
        """The key ``_extract_response_key(data, create_fallback=True)`` would
        return, without changing ``active_response_key``."""
        response = data.get("response")
        if isinstance(response, dict) and response.get("id"):
            return str(response["id"])
        response_id = data.get("response_id") or data.get("responseId")
        if response_id:
            return str(response_id)
        return self.active_response_key or "active"

    def _is_for_cancelled_response(self, data: dict) -> bool:
        """True for an event of a response we cancelled (see
        ``cancelled_response_ids``) and for a response.done whose status is
        "cancelled" (cancelled by us, or by the server)."""
        response = data.get("response")
        if isinstance(response, dict) and response.get("status") == "cancelled":
            return True
        return (
            bool(self.cancelled_response_ids)
            and self._peek_response_key(data) in self.cancelled_response_ids
        )

    def _mark_response_started(self, data: dict):
        response_key = self._extract_response_key(data, create_fallback=True)
        if not response_key:
            return
        self.cancelled_response_ids.discard(response_key)
        self.response_transcripts[response_key] = ""
        self.responses_with_queued_background.discard(response_key)

    def _should_queue_realtime_background_early(self, transcript: str) -> bool:
        text = transcript.strip()
        if not text:
            return False

        if len(text) >= REALTIME_BG_MIN_CHARS:
            return True

        sentence_match = re.search(r"[.!?。！？](?:\s|$)", text)
        return bool(
            sentence_match
            and sentence_match.start() + 1 >= REALTIME_BG_MIN_SENTENCE_CHARS
        )

    def _queue_background_update(self, transcript: str, trigger_source: str):
        text = transcript.strip()
        if not text:
            return

        self._cancel_pending_background_task()
        logger.info(
            f"🖼️ Queueing background update ({trigger_source}) for client #{self.connection_id}"
        )
        self.pending_background_task = asyncio.create_task(
            update_background_if_needed(self.connection_id, text, self.client_ws)
        )

    def _maybe_queue_realtime_background_update(self, data: dict, trigger_source: str):
        response_key = self._extract_response_key(data, create_fallback=True)
        if not response_key:
            return

        transcript = self.response_transcripts.get(response_key, "").strip()
        if not transcript:
            return

        if response_key in self.responses_with_queued_background:
            return

        if not self._should_queue_realtime_background_early(transcript):
            return

        self.responses_with_queued_background.add(response_key)
        self._queue_background_update(transcript, trigger_source)

    def _finalize_realtime_background_update(self, data: dict):
        cancelled = self._is_for_cancelled_response(data)
        response_key = self._extract_response_key(data, create_fallback=False)
        if not response_key:
            response_key = self.active_response_key or "active"

        transcript = self.response_transcripts.get(response_key, "").strip()
        if (
            not cancelled
            and transcript
            and response_key not in self.responses_with_queued_background
        ):
            self.responses_with_queued_background.add(response_key)
            self._queue_background_update(transcript, "realtime_response_done")

        self.response_transcripts.pop(response_key, None)
        self.responses_with_queued_background.discard(response_key)
        self.cancelled_response_ids.discard(response_key)
        if self.active_response_key == response_key:
            self.active_response_key = None

    def _reset_realtime_response_state(self):
        self.active_response_key = None
        self.response_transcripts.clear()
        self.responses_with_queued_background.clear()
    
    async def connect_to_grok(self):
        """Establish connection to Grok Realtime API"""
        logger.info(f"📡 Connecting to Grok API for client #{self.connection_id}...")
        
        # Headers for WebSocket connection (no OpenAI-Beta header: the xAI
        # docs do not use one, and probe A0 step 7 connected without it).
        headers = {"Authorization": f"Bearer {XAI_API_KEY}"}

        try:
            self.grok_ws = await websockets.connect(
                GROK_REALTIME_URL,
                additional_headers=headers,
                ping_interval=20,
                ping_timeout=20
            )
            self.is_connected = True
            logger.info(f"✅ Connected to Grok API for client #{self.connection_id}")
            
            # DON'T send session.update here - wait for session.created or
            # conversation.created, whichever arrives first

            # Notify client
            await self.client_ws.send_json({
                "type": "connection.ready",
                "message": "Connected to Grok Realtime API"
            })
            
            return True
            
        except Exception as e:
            logger.error(f"❌ Failed to connect to Grok: {e}")
            await self.client_ws.send_json({
                "type": "error",
                "error": {"message": "Failed to connect to Grok API", "details": str(e)}
            })
            return False
    
    async def send_session_update(self):
        """Send session configuration to Grok (updated to match current docs)"""
        # Build instructions based on selected language
        lang_config = LANGUAGE_CONFIG.get(self.language, LANGUAGE_CONFIG['en'])
        instructions = BASE_INSTRUCTIONS + build_language_instruction(self.language)
        
        logger.info(f"🌐 Configuring session for language: {lang_config['name']}")
        
        # Voice name for the API is lowercase (done by the builder)
        session_update = build_realtime_session_update(instructions, VOICE)
        logger.info(f"🎤 Using voice: {session_update['session']['voice']}")

        # Log the full session update for debugging
        logger.info(f"📤 Sending session.update with instructions: {instructions[:60]}...")
        await self.grok_ws.send(json.dumps(session_update))
        logger.info(f"📤 Sent session.update to Grok for client #{self.connection_id}")
    
    async def forward_to_grok(self, data: bytes | str):
        """Forward message from client to Grok"""
        if not self.grok_ws or not self.is_connected:
            return
        
        try:
            if isinstance(data, bytes):
                # Binary audio data - wrap in input_audio_buffer.append (base64-encoded PCM16)
                audio_append = {
                    "type": "input_audio_buffer.append",
                    "audio": base64.b64encode(data).decode('utf-8')
                }
                await self.grok_ws.send(json.dumps(audio_append))
            else:
                # JSON message
                message = json.loads(data)
                logger.info(f"📥 Received from client #{self.connection_id}: {message.get('type', 'unknown')}")
                
                # Handle special commands
                if message.get("type") == "connect":
                    return  # Already connected
                
                # Handle language change
                if message.get("type") == "language.change":
                    new_lang = message.get("language", "en")
                    if new_lang in LANGUAGE_CONFIG:
                        self.language = new_lang
                        logger.info(f"🌐 Language changed to: {LANGUAGE_CONFIG[new_lang]['name']}")
                        # Re-send session update with new language
                        await self.send_session_update()
                    return

                # Handle dynamic background toggle
                if message.get("type") == "dynamic_bg.toggle":
                    enabled = message.get("enabled", True)
                    dynamic_bg_enabled[self.connection_id] = enabled
                    logger.info(f"🖼️ Dynamic backgrounds {'enabled' if enabled else 'disabled'} for client #{self.connection_id}")
                    return

                # Handle vision query
                if message.get("type") == "vision.query":
                    image_b64 = message.get("image", "")
                    query_text = message.get("query", "What do you see?")
                    logger.info(f"👁️ Vision query from client #{self.connection_id}: {query_text}")

                    # 1) Cancel any in-progress realtime response so the AI
                    #    doesn't blurt out "I can't see you" while we process.
                    #    Guarded: sent only while a response is in flight (V4).
                    if self.grok_ws and self.is_connected:
                        await self._cancel_in_flight_response("Vision query")
                        self._cancel_pending_background_task()
                        self._reset_realtime_response_state()

                    # Build system instructions for vision (keep personality)
                    vision_instructions = (
                        BASE_INSTRUCTIONS
                        + build_language_instruction(self.language)
                        + "\n\nThe user is showing you something via their webcam. "
                        "Describe what you see and respond naturally in character. Keep your answer concise (2-3 sentences)."
                    )

                    # 2) Call the vision side-channel (await the full result)
                    vision_response = await analyze_vision_query(image_b64, query_text, vision_instructions)

                    # A response created while the analysis ran (the reply
                    # to the trigger phrase, if its response.created arrived
                    # after the cancel above) is stale: cancel it too, so it
                    # neither plays once the browser lifts its suppression
                    # nor collides with the response.create below. Guarded.
                    if self.grok_ws and self.is_connected and await self._cancel_in_flight_response(
                        "Vision query (stale response)"
                    ):
                        self._cancel_pending_background_task()
                        self._reset_realtime_response_state()

                    # Notify the client that vision analysis is done
                    await self.client_ws.send_json({
                        "type": "vision.response",
                        "text": vision_response
                    })

                    # 3) Inject the vision response into the realtime conversation
                    #    so the avatar speaks it aloud: a user item that
                    #    carries the analysis itself (grok-voice-3.0 did not
                    #    use it from response.instructions alone), then
                    #    response.create.
                    if self.grok_ws and self.is_connected:
                        reply_instructions = (
                            BASE_INSTRUCTIONS
                            + build_language_instruction(self.language)
                            + "\n\nThe user is showing you something via their webcam. You can see "
                            "it: what the camera shows is in their last message. Answer about it "
                            "naturally in character, as if you are looking at it yourself. Keep your "
                            "answer concise (2-3 sentences)."
                        )
                        for event in build_vision_injection(
                            query_text, vision_response, self.language, reply_instructions
                        ):
                            await self.grok_ws.send(json.dumps(event))
                        logger.info(f"📤 Injected vision response into realtime conversation for client #{self.connection_id}")
                    return
                
                await self.grok_ws.send(data)
                
        except Exception as e:
            logger.error(f"❌ Error forwarding to Grok: {e}")
    
    def _browser_gone(self) -> bool:
        return getattr(self.client_ws, "application_state", None) == WebSocketState.DISCONNECTED

    async def forward_to_client(self):
        """Forward messages from Grok to client.

        One message that fails is logged and skipped; it never ends the
        listener. When the Grok connection ends while the relay is not
        closing, the browser gets an error event and its socket is closed, so
        the UI shows the disconnect (and its onclose cleanup clears any vision
        suppression) instead of a session that silently ignores every turn.
        """
        if not self.grok_ws:
            return

        browser_gone = False
        try:
            async for message in self.grok_ws:
                try:
                    await self._handle_grok_message(message)
                except WebSocketDisconnect:
                    raise
                except Exception as e:
                    if self._browser_gone():
                        raise WebSocketDisconnect() from e
                    logger.error(
                        f"❌ Skipped a Grok message for client #{self.connection_id}: {e!r}"
                    )

        except websockets.exceptions.ConnectionClosed:
            logger.info(f"🔌 Grok connection closed for client #{self.connection_id}")
        except WebSocketDisconnect:
            browser_gone = True
            logger.info(f"🔌 Browser socket closed for client #{self.connection_id}; Grok listener stops")
        except Exception as e:
            logger.error(f"❌ Error in Grok listener: {e}")
        finally:
            self.is_connected = False

        # Not reached when close() cancels this task (CancelledError).
        if not self.closing and not browser_gone:
            await self._report_lost_upstream()

    async def _report_lost_upstream(self):
        """Tell the browser the Grok session is gone and close its socket.

        The client's onclose then runs cleanup(), the UI shows disconnected,
        and the user can reconnect.
        """
        logger.warning(
            f"⚠️ Lost the Grok connection for client #{self.connection_id}; "
            "closing the browser socket"
        )
        try:
            await self.client_ws.send_json({
                "type": "error",
                "error": {"message": "Lost connection to Grok. Reconnect to continue."},
            })
        except Exception:
            pass
        try:
            await self.client_ws.close(code=1011)
        except Exception:
            pass

    async def _handle_grok_message(self, message: bytes | str):
        """Handle one message from Grok and forward it to the client.

        Event names are normalised once, before the if/elif chain (plan A5);
        the chain and everything sent to the browser use current names only.
        """
        if isinstance(message, bytes):
            # Binary audio - forward directly (raw PCM16, 24 kHz mono, the
            # format session.update asks for). Probe V3 saw no binary frames
            # from the voice model (xai_client.VOICE_MODEL); audio arrives as
            # response.output_audio.delta. A frame carries no response id:
            # while we have cancelled a response and none is in flight, it
            # can only be the cancelled one's, so it is dropped.
            if self.cancelled_response_ids and not self.response_in_flight:
                return
            await self.client_ws.send_bytes(message)
            return

        # JSON message
        try:
            data = json.loads(message)
        except ValueError:
            logger.warning(f"⚠️ Ignoring non-JSON message from Grok for client #{self.connection_id}")
            return
        if not isinstance(data, dict):
            logger.warning(f"⚠️ Ignoring non-object JSON from Grok for client #{self.connection_id}")
            return

        data = normalize_realtime_event(data)
        msg_type = data.get("type", "")

        if msg_type in ("session.created", "conversation.created"):
            # Probe V3: session.created arrives first, conversation.created in
            # the same millisecond. session.update goes out on whichever
            # arrives first; the flag prevents a second send.
            logger.info(f"📋 {msg_type} for client #{self.connection_id}")
            if not self.is_session_configured:
                await self.send_session_update()
                self.is_session_configured = True
        elif msg_type == "session.updated":
            logger.info(f"🔄 Session updated for client #{self.connection_id}")
            # Log the applied session config for debugging
            if session := data.get("session"):
                logger.info(f"   Voice: {session.get('voice')}")
                logger.info(f"   Instructions: {str(session.get('instructions', ''))[:60]}...")
        elif msg_type == "input_audio_buffer.speech_started":
            logger.info(f"🎤 Speech detected for client #{self.connection_id}")
            # Barge-in: cancel the in-progress AI response immediately, but
            # only while one is in flight (probe V4)
            try:
                await self._cancel_in_flight_response("Barge-in")
            except Exception as e:
                logger.error(f"Failed to cancel response on barge-in: {e}")
            self._cancel_pending_background_task()
            self._reset_realtime_response_state()
        elif msg_type == "input_audio_buffer.speech_stopped":
            logger.info(f"🔇 Speech ended for client #{self.connection_id}")
        elif msg_type == "error":
            if self._is_expected_cancel_error(data):
                # Our cancel raced with the end of the response (or with a
                # server-side cancel). Expected; not shown to the user.
                logger.info(
                    f"ℹ️ Grok: '{CANCEL_NOT_ACTIVE_ERROR_MESSAGE}' after our response.cancel "
                    f"for client #{self.connection_id}; not forwarded"
                )
                return
            logger.error(f"❌ Grok error: {json.dumps(data, indent=2)}")
        elif msg_type == "response.created":
            self._note_response_created(data)
            self._mark_response_started(data)
        elif msg_type == "response.output_audio.delta":
            if self._is_for_cancelled_response(data):
                # Audio Grok sent for a reply we cancelled, before the cancel
                # reached it. Not forwarded: after a barge-in it would play
                # over the user, and after the stale-response cancel it would
                # arrive after vision.response, when the browser no longer
                # suppresses audio, and play before the vision reply.
                return
        elif msg_type == "response.output_audio_transcript.delta":
            # No per-delta print(): on a non-UTF-8 stdout (redirected output
            # on Windows is cp1252, errors strict) a Japanese or emoji delta
            # raised UnicodeEncodeError. The full text is logged on done.
            delta = data.get("delta")
            if delta and not self._is_for_cancelled_response(data):
                response_key = self._extract_response_key(data, create_fallback=True)
                if response_key:
                    self.response_transcripts[response_key] = (
                        self.response_transcripts.get(response_key, "") + delta
                    )
                self._maybe_queue_realtime_background_update(
                    data,
                    "realtime_transcript_balanced",
                )
        elif msg_type == "response.output_audio_transcript.done":
            transcript_done = str(data.get("transcript", "") or "")
            cancelled = self._is_for_cancelled_response(data)
            logger.info(
                f"💬 Grok said{' (cancelled reply)' if cancelled else ''} "
                f"to client #{self.connection_id}: {transcript_done}"
            )

            if not cancelled:
                response_key = self._extract_response_key(data, create_fallback=True)
                if response_key and transcript_done:
                    current_transcript = self.response_transcripts.get(response_key, "")
                    if len(transcript_done) >= len(current_transcript):
                        self.response_transcripts[response_key] = transcript_done

                self._maybe_queue_realtime_background_update(
                    data,
                    "realtime_transcript_done",
                )

            # Translate to English if needed
            if self.language != 'en' and data.get("transcript"):
                transcript = data.get("transcript")
                english_translation = await translate_to_english(transcript, self.language)
                data["english_translation"] = english_translation
                logger.info(f"🌐 Translated: {transcript[:30]}... -> {english_translation[:30]}...")
        elif msg_type == "response.done":
            self._note_response_done(data)
            logger.info(f"✅ Response complete for client #{self.connection_id}")
            self._finalize_realtime_background_update(data)

        # Forward to client
        await self.client_ws.send_json(data)
    
    async def close(self):
        """Clean up connections"""
        self.closing = True
        self.is_connected = False

        # Cancel pending background task
        self._cancel_pending_background_task()
        self._reset_realtime_response_state()
        self.cancelled_response_ids.clear()
        
        for task in self.tasks:
            task.cancel()
        
        if self.grok_ws:
            await self.grok_ws.close()
            self.grok_ws = None
        
        # Clean up topic tracking for this connection
        if self.connection_id in conversation_topics:
            del conversation_topics[self.connection_id]
        if self.connection_id in dynamic_bg_enabled:
            del dynamic_bg_enabled[self.connection_id]


class MoonshineTranscriptListener(TranscriptEventListener):
    """Bridge Moonshine transcript callbacks into async relay events."""

    def __init__(self, relay: "LocalPipelineRelay"):
        self.relay = relay

    def on_line_started(self, event):
        self.relay.on_line_started(event.line)

    def on_line_completed(self, event):
        self.relay.on_line_completed(event.line)

    def on_error(self, event):
        self.relay.on_transcriber_error(event.error)


class LocalPipelineRelay:
    """Local Moonshine STT -> Grok chat -> Grok streaming TTS relay."""

    def __init__(self, client_ws: WebSocket, connection_id: int, language: str = LOCAL_PIPELINE_LANGUAGE):
        self.client_ws = client_ws
        self.connection_id = connection_id
        self.language = LOCAL_PIPELINE_LANGUAGE
        self.requires_grok_listener = False
        self.is_connected = False
        self.closed = False

        self.loop = asyncio.get_running_loop()
        self.transcriber = None
        self.transcript_listener: MoonshineTranscriptListener | None = None

        self.is_user_speaking = False
        self.completed_line_ids: set[int] = set()

        self.active_response_task: asyncio.Task | None = None
        self.pending_background_task: asyncio.Task | None = None
        self._send_tasks: set[asyncio.Task] = set()
        self.conversation_history: list[dict] = []

    async def connect_to_grok(self):
        """Initialize local STT/TTS pipeline and notify the client."""
        if not XAI_API_KEY:
            await self._safe_send_json({
                "type": "error",
                "error": {"message": "XAI_API_KEY is missing. Set it in .env."},
            })
            return False

        if not MOONSHINE_AVAILABLE:
            await self._safe_send_json({
                "type": "error",
                "error": {
                    "message": "Moonshine dependency is unavailable.",
                    "details": MOONSHINE_IMPORT_ERROR,
                },
            })
            return False

        try:
            model_path, model_arch = await asyncio.to_thread(ensure_moonshine_medium_streaming_model)

            self.transcriber = Transcriber(
                model_path=model_path,
                model_arch=model_arch,
                update_interval=0.25,
            )
            self.transcript_listener = MoonshineTranscriptListener(self)
            self.transcriber.add_listener(self.transcript_listener)
            self.transcriber.start()

            self.is_connected = True
            dynamic_bg_enabled[self.connection_id] = True

            await self._safe_send_json({
                "type": "connection.ready",
                "message": "Connected to local Moonshine STT + Grok streaming TTS",
                "mode": PIPELINE_LOCAL_STT_TTS,
            })

            logger.info(f"✅ Local pipeline ready for client #{self.connection_id}")
            return True
        except Exception as e:
            logger.error(f"❌ Failed to initialize local pipeline: {e}")
            await self._safe_send_json({
                "type": "error",
                "error": {
                    "message": "Failed to initialize Moonshine STT pipeline",
                    "details": str(e),
                },
            })
            return False

    async def forward_to_client(self):
        """Local mode does not require a separate upstream listener task."""
        return

    async def forward_to_grok(self, data: bytes | str):
        """Handle client audio/text input for local pipeline mode."""
        if self.closed:
            return

        try:
            if isinstance(data, bytes):
                await self._handle_audio_bytes(data)
            else:
                await self._handle_text_message(data)
        except Exception as e:
            logger.error(f"❌ Local pipeline forward error: {e}")

    async def _handle_audio_bytes(self, audio_bytes: bytes):
        if not self.transcriber or not self.is_connected:
            return

        samples = pcm16le_bytes_to_float32(audio_bytes)
        if not samples:
            return

        self.transcriber.add_audio(samples, 24000)

    async def _handle_text_message(self, payload: str):
        message = json.loads(payload)
        msg_type = message.get("type", "")

        if msg_type == "connect":
            return

        if msg_type == "language.change":
            # Local STT/TTS path is currently English-only.
            requested = message.get("language", LOCAL_PIPELINE_LANGUAGE)
            if requested != LOCAL_PIPELINE_LANGUAGE:
                logger.info(
                    f"🌐 Ignoring non-English local language change request ({requested}) for client #{self.connection_id}"
                )
            self.language = LOCAL_PIPELINE_LANGUAGE
            return

        if msg_type == "dynamic_bg.toggle":
            enabled = message.get("enabled", True)
            dynamic_bg_enabled[self.connection_id] = enabled
            logger.info(
                f"🖼️ Dynamic backgrounds {'enabled' if enabled else 'disabled'} for local client #{self.connection_id}"
            )
            return

        if msg_type == "vision.query":
            await self._handle_vision_query(message)
            return

        if msg_type == "conversation.item.create":
            user_text = extract_user_input_text(message)
            if user_text:
                await self._safe_send_json({
                    "type": "conversation.item.input_audio_transcription.completed",
                    "transcript": user_text,
                })
                self._start_response_task(user_text)
            return

        if msg_type == "response.create":
            # Text responses are started when user input is received.
            return

    async def _handle_vision_query(self, message: dict):
        image_b64 = message.get("image", "")
        query_text = message.get("query", "What do you see?")
        logger.info(f"👁️ Vision query (local pipeline) from client #{self.connection_id}: {query_text}")

        self._cancel_active_response_task(notify_client=True)

        vision_instructions = (
            build_local_stt_tts_instructions()
            + "\n\nThe user is showing you something through their webcam. "
            + "Describe what you see naturally and stay in character. Keep it to 2-3 sentences."
        )

        vision_response = await analyze_vision_query(image_b64, query_text, vision_instructions)

        await self._safe_send_json({
            "type": "vision.response",
            "text": vision_response,
        })

        # Keep the conversation coherent across turns.
        self._start_response_task(
            user_text=f"[Vision query] {query_text}",
            assistant_override=vision_response,
        )

    # Moonshine callbacks (on_line_started / on_line_completed /
    # on_transcriber_error). moonshine_voice 0.1.6 calls them synchronously
    # from Transcriber.add_audio, which _handle_audio_bytes runs on the event
    # loop thread. Everything a callback starts must be created right there,
    # in order: asyncio runs ready tasks first in, first out, so the browser
    # gets speech_stopped -> transcription.completed -> response.created
    # (the audio-hold order of realtime mode). A callback arriving from
    # another thread is handed to the loop whole (never only its sends), so
    # the order is the same and no task is created off the loop thread.

    def _on_loop_thread(self) -> bool:
        try:
            return asyncio.get_running_loop() is self.loop
        except RuntimeError:
            return False

    def _hand_to_loop(self, callback, *args):
        try:
            self.loop.call_soon_threadsafe(callback, *args)
        except RuntimeError:
            pass  # the loop is closed: the connection is gone

    def on_line_started(self, line):
        if self.closed:
            return
        if not self._on_loop_thread():
            self._hand_to_loop(self.on_line_started, line)
            return

        if not self.is_user_speaking:
            self.is_user_speaking = True
            self._cancel_active_response_task(notify_client=True)
            self._schedule_coroutine(
                self._safe_send_json({"type": "input_audio_buffer.speech_started"})
            )

    def on_line_completed(self, line):
        if self.closed:
            return
        if not self._on_loop_thread():
            self._hand_to_loop(self.on_line_completed, line)
            return

        self.is_user_speaking = False
        self._schedule_coroutine(
            self._safe_send_json({"type": "input_audio_buffer.speech_stopped"})
        )

        line_id = getattr(line, "line_id", None)
        if isinstance(line_id, int):
            if line_id in self.completed_line_ids:
                return
            self.completed_line_ids.add(line_id)

        text = str(getattr(line, "text", "") or "").strip()
        if not text:
            return

        self._schedule_coroutine(
            self._safe_send_json({
                "type": "conversation.item.input_audio_transcription.completed",
                "transcript": text,
            })
        )
        self._start_response_task(text)

    def on_transcriber_error(self, error: Exception):
        logger.error(f"❌ Moonshine transcription error for client #{self.connection_id}: {error}")
        self._schedule_coroutine(
            self._safe_send_json({
                "type": "error",
                "error": {
                    "message": "Local speech transcription failed",
                    "details": str(error),
                },
            })
        )

    def _schedule_coroutine(self, coro):
        """Run ``coro`` as a task on the relay's loop.

        On the loop thread the task is created at once, so tasks started by
        one callback run in the order they were started (see above). From
        another thread the task is created through call_soon_threadsafe.
        """
        if self.closed:
            coro.close()
            return

        def _runner():
            task = self.loop.create_task(coro)
            # The loop keeps only weak references to tasks.
            self._send_tasks.add(task)
            task.add_done_callback(self._send_tasks.discard)

        if self._on_loop_thread():
            _runner()
            return
        try:
            self.loop.call_soon_threadsafe(_runner)
        except RuntimeError:
            coro.close()  # the loop is closed: the connection is gone

    async def _safe_send_json(self, payload: dict):
        if self.closed:
            return
        try:
            await self.client_ws.send_json(payload)
        except Exception:
            # Connection may already be closing.
            pass

    def _cancel_active_response_task(self, notify_client: bool):
        if self.active_response_task and not self.active_response_task.done():
            self.active_response_task.cancel()
            if notify_client:
                self._schedule_coroutine(self._safe_send_json({"type": "response.done"}))
        self._cancel_pending_background_task()
        self.active_response_task = None

    def _start_response_task(self, user_text: str, assistant_override: str | None = None):
        self._cancel_active_response_task(notify_client=False)
        self.active_response_task = self.loop.create_task(
            self._respond_to_user(user_text, assistant_override=assistant_override)
        )

    async def _respond_to_user(self, user_text: str, assistant_override: str | None = None):
        assistant_text = ""
        sent_response_created = False

        try:
            await self._safe_send_json({"type": "response.created"})
            sent_response_created = True

            if assistant_override is not None:
                assistant_text = assistant_override.strip()
            else:
                assistant_text = await self._call_grok_chat(user_text)

            if not assistant_text:
                assistant_text = "Sorry, I could not generate a response right now."

            self._append_history("user", user_text)
            self._append_history("assistant", assistant_text)

            await self._safe_send_json({
                "type": "response.output_audio_transcript.delta",
                "delta": assistant_text,
            })
            await self._safe_send_json({
                "type": "response.output_audio_transcript.done",
                "transcript": assistant_text,
            })

            if assistant_text:
                self._queue_background_update(assistant_text, "local_response_start")

            await self._stream_tts_audio(assistant_text)
        except asyncio.CancelledError:
            logger.info(f"⏹️ Cancelled active local response for client #{self.connection_id}")
            raise
        except Exception as e:
            logger.error(f"❌ Local response pipeline error for client #{self.connection_id}: {e}")
            await self._safe_send_json({
                "type": "error",
                "error": {
                    "message": "Local STT/TTS pipeline failed",
                    "details": str(e),
                },
            })
        finally:
            if sent_response_created:
                await self._safe_send_json({"type": "response.done"})

    def _build_chat_input(self, user_text: str) -> list[dict]:
        """Responses API input: system item, the bounded history, the new user item."""
        input_items = [{"role": "system", "content": build_local_stt_tts_instructions()}]
        input_items.extend(self.conversation_history)
        input_items.append({"role": "user", "content": user_text})
        return input_items

    async def _call_grok_chat(self, user_text: str) -> str:
        """One non-streaming chat turn. Raises RuntimeError (GrokResponseError) on failure."""
        reply = await xai_client.grok_respond(
            self._build_chat_input(user_text),
            temperature=0.7,
            timeout=45.0,
        )
        return reply.strip()

    async def _stream_tts_audio(self, text: str):
        if not text:
            return

        tts_voice = (VOICE or "eve").lower()
        tts_url = (
            f"{GROK_TTS_WS_URL}?language={LOCAL_PIPELINE_LANGUAGE}"
            f"&voice={tts_voice}&codec=pcm&sample_rate=24000"
        )

        headers = {"Authorization": f"Bearer {XAI_API_KEY}"}

        async with websockets.connect(
            tts_url,
            additional_headers=headers,
            ping_interval=20,
            ping_timeout=20,
        ) as tts_ws:
            for chunk in chunk_text_for_tts(text):
                await tts_ws.send(json.dumps({"type": "text.delta", "delta": chunk}))

            await tts_ws.send(json.dumps({"type": "text.done"}))

            async for raw_message in tts_ws:
                event = json.loads(raw_message)
                event_type = event.get("type")

                if event_type == "audio.delta":
                    delta = event.get("delta", "")
                    if delta:
                        await self._safe_send_json({
                            "type": "response.output_audio.delta",
                            "delta": delta,
                        })
                elif event_type == "audio.done":
                    break
                elif event_type == "error":
                    raise RuntimeError(event.get("message", "Unknown TTS error"))

    def _append_history(self, role: str, content: str):
        self.conversation_history.append({"role": role, "content": content})
        # Keep context bounded to reduce latency and cost.
        if len(self.conversation_history) > 16:
            self.conversation_history = self.conversation_history[-16:]

    def _cancel_pending_background_task(self):
        if self.pending_background_task and not self.pending_background_task.done():
            self.pending_background_task.cancel()
        self.pending_background_task = None

    def _queue_background_update(self, transcript: str, trigger_source: str):
        text = transcript.strip()
        if not text:
            return

        self._cancel_pending_background_task()
        logger.info(
            f"🖼️ Queueing background update ({trigger_source}) for local client #{self.connection_id}"
        )

        self.pending_background_task = asyncio.create_task(
            update_background_if_needed(self.connection_id, text, self.client_ws)
        )

    async def close(self):
        self.closed = True
        self.is_connected = False

        self._cancel_pending_background_task()

        if self.active_response_task and not self.active_response_task.done():
            self.active_response_task.cancel()
            try:
                await self.active_response_task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass

        if self.transcriber:
            try:
                self.transcriber.stop()
            except Exception:
                pass

            try:
                self.transcriber.close()
            except Exception:
                pass

            self.transcriber = None

        if self.connection_id in conversation_topics:
            del conversation_topics[self.connection_id]
        if self.connection_id in dynamic_bg_enabled:
            del dynamic_bg_enabled[self.connection_id]


@app.websocket("/ws")
async def websocket_endpoint(
    websocket: WebSocket,
    language: str = Query(default='en'),
    mode: str = Query(default=PIPELINE_REALTIME_AGENT),
):
    """WebSocket endpoint for client connections"""
    global connection_count

    # Validate pipeline mode.
    if mode not in SUPPORTED_PIPELINE_MODES:
        logger.warning(f"⚠️ Unsupported pipeline mode '{mode}', falling back to realtime")
        mode = PIPELINE_REALTIME_AGENT
    
    # Use personality language as default if client didn't specify one explicitly
    # (language='en' means client didn't pass it, so fall back to saved preference)
    if language == 'en' and SELECTED_LANGUAGE != 'en':
        language = SELECTED_LANGUAGE
    
    # Validate language
    if language not in LANGUAGE_CONFIG:
        language = 'en'

    # Local STT/TTS path is English-only for now.
    if mode == PIPELINE_LOCAL_STT_TTS:
        language = LOCAL_PIPELINE_LANGUAGE
    
    await websocket.accept()
    connection_count += 1
    connection_id = connection_count
    logger.info(
        f"\n🔌 Client #{connection_id} connected "
        f"(Language: {LANGUAGE_CONFIG[language]['name']}, Mode: {mode})"
    )

    if mode == PIPELINE_LOCAL_STT_TTS:
        relay = LocalPipelineRelay(websocket, connection_id, language)
    else:
        relay = GrokRelay(websocket, connection_id, language)
    
    try:
        # Connect to Grok
        if not await relay.connect_to_grok():
            await websocket.close()
            return
        
        # Start listening to Grok in background for realtime mode only.
        if relay.requires_grok_listener:
            grok_listener = asyncio.create_task(relay.forward_to_client())
            relay.tasks.append(grok_listener)
        
        # Handle client messages
        while True:
            try:
                data = await websocket.receive()

                # A client close arrives as a message, not as an exception;
                # calling receive() again after it raises RuntimeError.
                if data.get("type") == "websocket.disconnect":
                    break

                if "text" in data:
                    await relay.forward_to_grok(data["text"])
                elif "bytes" in data:
                    await relay.forward_to_grok(data["bytes"])
                    
            except WebSocketDisconnect:
                break
                
    except Exception as e:
        logger.error(f"❌ WebSocket error: {e}")
    finally:
        logger.info(f"👋 Client #{connection_id} disconnected")
        await relay.close()


@app.get("/health")
async def health_check():
    return JSONResponse({
        "status": "ok",
        "api_key_configured": bool(XAI_API_KEY),
        "voice": VOICE,
        "moonshine_available": MOONSHINE_AVAILABLE,
        "moonshine_model_ready": bool(MOONSHINE_MODEL_PATH),
        "models": xai_client.describe_models(),
    })


@app.get("/config")
async def get_config():
    return JSONResponse({
        "voice": VOICE,
        "wsUrl": f"ws://localhost:{PORT}/ws",
        "languages": {code: config['name'] for code, config in LANGUAGE_CONFIG.items()},
        "pipelines": {
            PIPELINE_REALTIME_AGENT: "Grok Voice Agent",
            PIPELINE_LOCAL_STT_TTS: "Moonshine STT + Grok TTS",
        },
        "defaultPipeline": PIPELINE_REALTIME_AGENT,
    })


@app.get("/personality")
async def get_personality():
    """Get current personality settings"""
    return JSONResponse({
        "voice": VOICE,
        "language": SELECTED_LANGUAGE,
        "instructions": BASE_INSTRUCTIONS
    })


@app.post("/personality")
async def update_personality(request_data: dict):
    """Update personality settings"""
    global VOICE, BASE_INSTRUCTIONS, SELECTED_LANGUAGE
    
    if "voice" in request_data:
        new_voice = request_data["voice"].lower()
        # Validate against voices.json
        voices = load_voices()
        valid_voice_ids = {v["id"] for v in voices}
        if new_voice in valid_voice_ids:
            VOICE = new_voice
            logger.info(f"🎤 Voice updated to: {VOICE}")
        else:
            return JSONResponse(
                {"error": f"Invalid voice: {new_voice}"},
                status_code=400
            )
    
    if "language" in request_data:
        new_lang = request_data["language"]
        if new_lang in LANGUAGE_CONFIG:
            SELECTED_LANGUAGE = new_lang
            logger.info(f"🌐 Language updated to: {LANGUAGE_CONFIG[new_lang]['name']}")
        else:
            return JSONResponse(
                {"error": f"Invalid language: {new_lang}"},
                status_code=400
            )
    
    if "instructions" in request_data:
        BASE_INSTRUCTIONS = request_data["instructions"]
        logger.info(f"📝 Instructions updated: {BASE_INSTRUCTIONS[:50]}...")
    
    # Save settings to file for persistence across reloads
    save_personality_settings()
    
    return JSONResponse({
        "success": True,
        "voice": VOICE,
        "language": SELECTED_LANGUAGE,
        "instructions": BASE_INSTRUCTIONS
    })


@app.get("/voices")
async def get_voices():
    """Get all available voices with their metadata"""
    voices = load_voices()
    return JSONResponse({
        "voices": voices,
        "languages": {code: config['name'] for code, config in LANGUAGE_CONFIG.items()}
    })


@app.get("/")
async def serve_index():
    return FileResponse(STATIC_DIR / "index.html")


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
app.mount("/models", StaticFiles(directory=MODELS_DIR), name="models")

# Part B: custom 2D characters. The /characters API, and the store folder
# served as static files (candidate images, source images, layered PSDs, rig
# settings). StaticFiles refuses a missing directory, so create it first.
app.include_router(characters.router)
character_store.ensure_dirs()
app.mount(
    "/character-files",
    StaticFiles(directory=character_store.CHARACTERS_DIR),
    name="character-files",
)


def main():
    import uvicorn
    
    logger.info("\n========================================")
    logger.info("🚀 Grok Voice AI Waifu Companion")
    logger.info("========================================")
    logger.info(f"📍 Server: http://localhost:{PORT}")
    logger.info(f"🔌 WebSocket: ws://localhost:{PORT}/ws")
    logger.info(f"💓 Health: http://localhost:{PORT}/health")
    logger.info("========================================\n")
    
    # app/ is a package now and main.py imports app.xai_client, so the app is
    # addressed as "app.main:app" with the repo root on the import path.
    uvicorn.run(
        "app.main:app",
        app_dir=str(BASE_DIR),
        host=HOST,
        port=PORT,
        reload=True,
        log_level="info"
    )


if __name__ == "__main__":
    main()