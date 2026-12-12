"""Tests for the vision content gate of scripts/smoke_ws.py (no network).

The script is loaded from its file; nothing here connects to a server.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parent.parent / "scripts" / "smoke_ws.py"
_spec = importlib.util.spec_from_file_location("smoke_ws_under_test", _PATH)
smoke = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = smoke  # dataclasses look the module up by name
_spec.loader.exec_module(smoke)

# A vision.response like the live runs' (it names apple and red).
ANALYSIS = "Aww, senpai~ you're holding a shiny red apple with a little green leaf!"

# The final verifier's two real replies that ignored the analysis, then the
# reviewer's wordings that the old substring list let through.
CANT_SEE_REPLIES = [
    "I can't actually see your webcam, but tell me about it!",
    "I can't quite make it out this time~ Maybe try holding it a little closer to the cam?",
    "Hmm, I can't quite see it, senpai~ hold it closer?",
    "I can't quite make out what you're holding~",
    "I can't make out what that is, sorry!",
    "I couldn't see anything, the camera was dark.",
    "It's too blurry for me, senpai~ show me again?",
    "I can't tell what it is~",
    "I don't see anything on my side, senpai.",
]

# The three real spoken replies of the fix runs (section 5 of the notes), and
# wordings that must not be mistaken for "can't see".
GOOD_REPLIES = [
    ("Mmm, a shiny red apple~ [sigh] It makes me want to take a little nibble right "
     "off your fingers, senpai~"),
    ("Mmm, it's a cute little red apple with a stem and leaf~ [laugh] Are you "
     "offering it to me, senpai?"),
    "Aww, senpai~ you're holding such a cute, shiny red apple with a little green leaf!",
    "Mmm, I can’t seem to stop staring at that shiny red apple~",
    "I can't wait to see you bite into those apples~",
    "I can't tell you how cute that fruit is!",
    "I don't see why not, it's a red apple!",
]


def problems(reply, analysis=ANALYSIS, status="completed"):
    return smoke.vision_reply_problems(
        reply, smoke.cant_see_markers(reply), smoke.fixture_words(analysis),
        smoke.fixture_words(reply), status,
    )


@pytest.mark.parametrize("reply", CANT_SEE_REPLIES)
def test_cant_see_replies_fail(reply):
    assert problems(reply)
    assert smoke.cant_see_markers(reply)


@pytest.mark.parametrize("reply", GOOD_REPLIES)
def test_replies_about_the_apple_pass(reply):
    assert smoke.cant_see_markers(reply) == []
    assert problems(reply) == []


def test_a_reply_that_names_no_fixture_word_fails_when_the_analysis_does():
    reply = "Ooh, how pretty, senpai~ is that a present for me?"
    assert smoke.cant_see_markers(reply) == []
    (problem,) = problems(reply)
    assert "names none of the fixture words" in problem
    # The gate applies only when vision.response itself names one.
    assert problems(reply, analysis="Something round and shiny.") == []


def test_fixture_words_are_whole_words_with_plurals():
    assert smoke.fixture_words("Two Apples and some FRUITS, reddish too") == [
        "apple", "red", "fruit",
    ]
    assert smoke.fixture_words("pineapple, shredded, fruitful") == []


def test_missing_transcript_and_unfinished_status_fail():
    assert problems("") == [
        "spoken reply has no transcript, so the content check could not run"
    ]
    assert problems(GOOD_REPLIES[0], status="cancelled") == [
        "spoken response status=cancelled, not completed"
    ]
    assert problems(GOOD_REPLIES[0], status=None) == []
