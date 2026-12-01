"""Sarvam text-to-speech client and spoken button hints. No network."""

import base64
import json

import httpx
import pytest

from ordr.bot.tts import SarvamTts, TtsError, ensure_ogg_opus, spoken_text, strip_emoji
from ordr.contracts import Action, Button

API_KEY = "sarvam-tts-secret-key"


def test_strip_emoji_and_spoken_text_in_english_and_kannada():
    assert strip_emoji("✅ Confirm  ⏳") == "Confirm"
    buttons = [
        Button(Action.CONFIRM, "m1", "✅ Confirm"),
        Button(Action.STOP, "m1", "❌ Stop"),
    ]
    en = spoken_text("Your order: Milk 500 ml.", buttons, "en")
    assert "Tap the green tick to confirm." in en
    assert "Tap the red cross to stop." in en
    assert "✅" not in en and "❌" not in en

    kn = spoken_text("ನಿಮ್ಮ ಆರ್ಡರ್: ಹಾಲು.", buttons, "kn")
    assert "ಖಚಿತಪಡಿಸಲು ಹಸಿರು ಗುರುತು ಒತ್ತಿ." in kn
    assert "ನಿಲ್ಲಿಸಲು ಕೆಂಪು ಗುರುತು ಒತ್ತಿ." in kn


def test_ensure_ogg_opus_passes_through_valid_ogg():
    audio, mime = ensure_ogg_opus(b"OggS\x00test", "audio/ogg")
    assert audio == b"OggS\x00test"
    assert mime == "audio/ogg"


async def test_sarvam_tts_sends_key_language_and_decodes_opus():
    seen: list[tuple[dict[str, str], dict]] = []
    fake_ogg = b"OggS\x00\x02opus-bytes"

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((dict(request.headers), json.loads(request.content)))
        return httpx.Response(200, json={"audios": [base64.b64encode(fake_ogg).decode()]})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    tts = SarvamTts(api_key=API_KEY, client=client)
    try:
        audio, mime = await tts.synthesize("ನಿಮ್ಮ ಆರ್ಡರ್", "kn")
    finally:
        await tts.close()

    assert audio == fake_ogg
    assert mime == "audio/ogg"
    headers, payload = seen[0]
    assert headers["api-subscription-key"] == API_KEY
    # Field names from Sarvam's REST reference (docs.sarvam.ai, text-to-speech/convert).
    assert payload["text"] == "ನಿಮ್ಮ ಆರ್ಡರ್"
    assert payload["language_code"] == "kn-IN"
    assert payload["model"] == "bulbul:v4-flash"
    assert payload["output_audio_codec"] == "opus"
    assert payload["speech_sample_rate"] == 16000  # opus is refused at the 22050 default
    assert payload["speaker"] == "chaitra_kn_conversation"
    assert not {"inputs", "target_language_code", "audio_format"} & payload.keys()


async def test_sarvam_tts_raises_tts_error_without_leaking_key():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="server error")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    tts = SarvamTts(api_key=API_KEY, client=client)
    try:
        with pytest.raises(TtsError) as info:
            await tts.synthesize("hello", "en")
        assert API_KEY not in str(info.value)
        assert "500" in str(info.value)
        with pytest.raises(TtsError):
            await tts.synthesize("   ", "en")
    finally:
        await tts.close()


def test_long_readback_is_not_truncated_and_mime_detection_works():
    from ordr.bot.tts import _clip_tts, _detect_mime

    long_readback = "Item line. " * 90 + "Total Rs 450. Tap the green tick to confirm."
    assert len(long_readback) > 900
    assert _clip_tts(long_readback) == long_readback

    # When clipping over limit, sentence punctuation is preserved.
    clipped = _clip_tts("First sentence here. " + ("word " * 400), limit=100)
    assert clipped.endswith(".") or not clipped.endswith(" ")

    assert _detect_mime(b"OggS\x00") == "audio/ogg"
    assert _detect_mime(b"RIFF\x00\x00\x00\x00WAVE") == "audio/wav"
    assert _detect_mime(b"ID3\x03\x00") == "audio/mpeg"


def test_the_add_item_button_has_a_spoken_hint_in_both_languages():
    buttons = [
        Button(Action.CONFIRM, "m1", "✅ Confirm"),
        Button(Action.ADD_MORE, "m1", "➕ Add item"),
        Button(Action.STOP, "m1", "❌ Stop"),
    ]
    line = "Added: 2 x Milk (1 L). Now 4 items, total Rs 435."
    en = spoken_text(line, buttons, "en")
    assert en == (
        f"{line} Tap the green tick to confirm. Tap the plus to add more items. "
        "Tap the red cross to stop."
    )
    kn = spoken_text("ಸೇರಿಸಿದ್ದು: ಹಾಲು.", buttons, "kn")
    assert "ಇನ್ನೂ ಸೇರಿಸಲು ಪ್ಲಸ್ ಗುರುತು ಒತ್ತಿ." in kn
    assert "➕" not in en and "➕" not in kn
