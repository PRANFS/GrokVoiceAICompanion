"""Unit tests for small helpers in app/main.py (plan A8). No network.

Covers chunk_text_for_tts, pcm16le_bytes_to_float32, extract_user_input_text,
GrokRelay._should_queue_realtime_background_early and the saved-voice
fallback (plan A6).
"""

from __future__ import annotations

import itertools
import json
import struct

import pytest

from app import main


# ---------------------------------------------------------------------------
# chunk_text_for_tts
# ---------------------------------------------------------------------------
def test_chunk_text_empty():
    assert main.chunk_text_for_tts("") == []


def test_chunk_text_short_text_is_one_chunk():
    assert main.chunk_text_for_tts("Hello there.") == ["Hello there."]
    exact = "x" * 12000
    assert main.chunk_text_for_tts(exact) == [exact]


def test_chunk_text_splits_on_spaces_within_limit():
    words = [f"word{i:03d}" for i in range(100)]  # 7 characters each
    text = " ".join(words)
    chunks = main.chunk_text_for_tts(text, max_chunk_size=50)

    assert len(chunks) > 1
    assert all(len(chunk) <= 50 for chunk in chunks)
    assert " ".join(chunks) == text  # nothing lost or reordered
    assert all(
        not chunk.startswith(" ") and not chunk.endswith(" ") for chunk in chunks
    )
    # Greedy: each chunk is as full as the next word allows.
    for chunk, following in itertools.pairwise(chunks):
        assert len(chunk) + 1 + len(following.split(" ")[0]) > 50


def test_chunk_text_default_limit_is_12000():
    text = " ".join(["abcd"] * 5000)  # 24999 characters
    chunks = main.chunk_text_for_tts(text)
    assert len(chunks) == 3
    assert all(len(chunk) <= 12000 for chunk in chunks)
    assert " ".join(chunks) == text


def test_chunk_text_overlong_word_is_kept_whole():
    long_word = "y" * 30
    chunks = main.chunk_text_for_tts(f"ab {long_word} cd", max_chunk_size=10)
    assert chunks == ["ab", long_word, "cd"]


# ---------------------------------------------------------------------------
# pcm16le_bytes_to_float32
# ---------------------------------------------------------------------------
def test_pcm_empty_and_single_byte():
    assert main.pcm16le_bytes_to_float32(b"") == []
    assert main.pcm16le_bytes_to_float32(b"\x01") == []


def test_pcm_known_values():
    samples = [0, 1, -1, 16384, 32767, -32768]
    data = struct.pack("<6h", *samples)
    assert main.pcm16le_bytes_to_float32(data) == [s / 32768.0 for s in samples]
    result = main.pcm16le_bytes_to_float32(data)
    assert result[-1] == -1.0
    assert all(-1.0 <= value < 1.0 for value in result)


def test_pcm_is_little_endian():
    assert main.pcm16le_bytes_to_float32(b"\x00\x01") == [256 / 32768.0]
    assert main.pcm16le_bytes_to_float32(b"\x00\x80") == [-1.0]


def test_pcm_odd_length_drops_the_trailing_byte():
    data = struct.pack("<2h", 100, -100) + b"\x7f"
    assert main.pcm16le_bytes_to_float32(data) == [100 / 32768.0, -100 / 32768.0]


def test_pcm_one_chunk_of_smoke_test_size():
    # 100 ms at 24 kHz, as the browser and scripts/smoke_ws.py send it.
    assert len(main.pcm16le_bytes_to_float32(bytes(4800))) == 2400


# ---------------------------------------------------------------------------
# extract_user_input_text
# ---------------------------------------------------------------------------
def test_extract_user_input_text_from_browser_message():
    message = {
        "type": "conversation.item.create",
        "item": {
            "type": "message",
            "role": "user",
            "content": [{"type": "input_text", "text": "  Hello there \n"}],
        },
    }
    assert main.extract_user_input_text(message) == "Hello there"


@pytest.mark.parametrize(
    "message",
    [
        {},
        {"item": {}},
        {"item": {"content": []}},
        {"item": {"content": [{"type": "input_audio", "audio": "AAAA"}]}},
        {"item": {"content": [{"type": "input_text"}]}},
    ],
)
def test_extract_user_input_text_missing(message):
    assert main.extract_user_input_text(message) == ""


def test_extract_user_input_text_first_text_part_wins_and_is_stringified():
    message = {
        "item": {
            "content": [
                {"type": "input_audio", "audio": "AAAA"},
                {"type": "input_text", "text": 42},
                {"type": "input_text", "text": "second"},
            ]
        }
    }
    assert main.extract_user_input_text(message) == "42"


# ---------------------------------------------------------------------------
# GrokRelay._should_queue_realtime_background_early
# ---------------------------------------------------------------------------
class _DummyClientWebSocket:
    async def send_json(self, payload):
        pass

    async def send_bytes(self, payload):
        pass


@pytest.fixture
def relay():
    return main.GrokRelay(_DummyClientWebSocket(), -1, "en")


def test_thresholds_are_the_documented_values():
    assert main.REALTIME_BG_MIN_CHARS == 90
    assert main.REALTIME_BG_MIN_SENTENCE_CHARS == 35


@pytest.mark.parametrize("text", ["", "   ", "\n\t"])
def test_background_early_empty(relay, text):
    assert relay._should_queue_realtime_background_early(text) is False


def test_background_early_on_length(relay):
    assert relay._should_queue_realtime_background_early("a" * 90) is True
    assert relay._should_queue_realtime_background_early("a" * 89) is False
    # Surrounding whitespace does not count.
    assert (
        relay._should_queue_realtime_background_early("  " + "a" * 89 + "  ") is False
    )


def test_background_early_on_sentence_end(relay):
    # The sentence end must be at character 35 or later.
    assert (
        relay._should_queue_realtime_background_early("a" * 34 + ". and more") is True
    )
    assert (
        relay._should_queue_realtime_background_early("a" * 33 + ". and more") is False
    )
    # At the very end of the text, and with ! or ?.
    assert relay._should_queue_realtime_background_early("b" * 40 + "!") is True
    assert relay._should_queue_realtime_background_early("b" * 40 + "?") is True


def test_background_early_cjk_sentence_end(relay):
    assert relay._should_queue_realtime_background_early("あ" * 40 + "。") is True
    assert relay._should_queue_realtime_background_early("あ" * 40 + "！ 続き") is True
    # Current behaviour: the mark must be followed by whitespace or the end
    # of the text, so unspaced Japanese mid-text does not count.
    assert relay._should_queue_realtime_background_early("あ" * 40 + "！続き") is False


def test_background_early_ignores_dots_inside_numbers(relay):
    assert (
        relay._should_queue_realtime_background_early(
            "Version 3.14159 is out and running fine"
        )
        is False
    )


def test_background_early_uses_the_first_sentence_end(relay):
    # Current behaviour: only the first sentence end counts, so an early short
    # sentence holds back the early trigger until the text reaches 90 chars.
    text = "Hi! " + "c" * 40 + ". more"
    assert len(text.strip()) < 90
    assert relay._should_queue_realtime_background_early(text) is False


# ---------------------------------------------------------------------------
# Saved voice fallback (plan A6)
# ---------------------------------------------------------------------------
CATALOG = [{"id": "eve"}, {"id": "ara"}, {"id": "0ab1c2d3"}]


def test_resolve_saved_voice_keeps_a_listed_voice(monkeypatch):
    monkeypatch.setattr(main, "load_voices", lambda: CATALOG)
    assert main.resolve_saved_voice("ara") == "ara"
    assert main.resolve_saved_voice("Ara") == "Ara"
    assert main.resolve_saved_voice("0ab1c2d3") == "0ab1c2d3"


def test_resolve_saved_voice_falls_back_to_eve(monkeypatch, caplog):
    monkeypatch.setattr(main, "load_voices", lambda: CATALOG)
    with caplog.at_level("WARNING"):
        assert main.resolve_saved_voice("removed-voice") == "eve"
    assert "removed-voice" in caplog.text
    assert main.FALLBACK_VOICE == "eve"


def test_resolve_saved_voice_keeps_voice_when_catalog_unreadable(monkeypatch):
    def broken():
        raise OSError("unreadable")

    monkeypatch.setattr(main, "load_voices", broken)
    assert main.resolve_saved_voice("anything") == "anything"
    monkeypatch.setattr(main, "load_voices", list)
    assert main.resolve_saved_voice("anything") == "anything"


def test_load_personality_settings_falls_back_without_rewriting(tmp_path, monkeypatch):
    settings_file = tmp_path / "personality_settings.json"
    raw = json.dumps(
        {"voice": "removed-voice", "language": "ja", "instructions": "Be kind."},
        indent=2,
    ).encode("utf-8")
    settings_file.write_bytes(raw)

    monkeypatch.setattr(main, "SETTINGS_FILE", settings_file)
    monkeypatch.setattr(main, "load_voices", lambda: CATALOG)
    # monkeypatch restores the module globals that load_personality_settings sets.
    monkeypatch.setattr(main, "VOICE", "ara")
    monkeypatch.setattr(main, "SELECTED_LANGUAGE", "en")
    monkeypatch.setattr(main, "BASE_INSTRUCTIONS", "x")

    main.load_personality_settings()

    assert main.VOICE == "eve"
    assert main.SELECTED_LANGUAGE == "ja"
    assert main.BASE_INSTRUCTIONS == "Be kind."
    assert settings_file.read_bytes() == raw  # file left unchanged


def test_shipped_catalog_contains_the_fallback_voice():
    ids = {voice["id"] for voice in main.load_voices()}
    assert main.FALLBACK_VOICE in ids
    assert len(ids) == len(main.load_voices())  # no duplicate ids
