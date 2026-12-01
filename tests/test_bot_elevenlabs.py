"""ElevenLabs text-to-speech and Scribe speech-to-text clients. Fake HTTP only, no network."""

import json

import httpx
import pytest
from test_bot_speech import make_ogg_opus

from ordr.bot import tts as tts_module
from ordr.bot.speech import ElevenLabsStt, SpeechError
from ordr.bot.tts import MAX_TTS_CHARS, ElevenLabsTts, TtsError

EL_KEY = "elevenlabs-secret-key-for-tests"
VOICES = {"en": "voice-en-1", "kn": "voice-kn-1"}
FAKE_OGG = b"OggS\x00\x02eleven-opus"
SPOKEN = "Amma wants 2 packets of milk"


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _tts(handler, voices: dict[str, str] | None = None) -> ElevenLabsTts:
    return ElevenLabsTts(api_key=EL_KEY, voices=voices or VOICES, client=_client(handler))


def _stt(handler) -> ElevenLabsStt:
    return ElevenLabsStt(api_key=EL_KEY, client=_client(handler))


def _leaky_error(status: int) -> httpx.Response:
    """An error body that echoes the key and the text. None of it may reach an error."""
    return httpx.Response(status, json={"detail": {"message": f"{SPOKEN} {EL_KEY}"}})


def _multipart_fields(request: httpx.Request) -> dict[str, list[bytes]]:
    """Field name to values, from a small multipart body."""
    boundary = request.headers["content-type"].split("boundary=", 1)[1].encode()
    fields: dict[str, list[bytes]] = {}
    for part in request.content.split(b"--" + boundary):
        head, sep, value = part.partition(b"\r\n\r\n")
        if not sep or b'name="' not in head:
            continue
        name = head.split(b'name="', 1)[1].split(b'"', 1)[0].decode()
        fields.setdefault(name, []).append(value.removesuffix(b"\r\n"))
    return fields


# Text-to-speech ----------------------------------------------------------------------------


async def test_tts_request_shape_for_kannada():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=FAKE_OGG)

    tts = _tts(handler)
    try:
        audio, mime = await tts.synthesize("ನಿಮ್ಮ ಆರ್ಡರ್", "kn")
    finally:
        await tts.close()

    assert (audio, mime) == (FAKE_OGG, "audio/ogg")
    request = seen[0]
    # From elevenlabs.io/docs/api-reference/text-to-speech/convert.
    assert request.method == "POST"
    assert request.url.host == "api.elevenlabs.io"
    assert request.url.path == "/v1/text-to-speech/voice-kn-1"
    assert request.url.params["output_format"] == "opus_48000_32"
    assert request.headers["xi-api-key"] == EL_KEY
    assert json.loads(request.content) == {
        "text": "ನಿಮ್ಮ ಆರ್ಡರ್",
        "model_id": "eleven_v3",
        "language_code": "kn",
    }


async def test_tts_voice_per_language_and_fallback_voice():
    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, json.loads(request.content)["language_code"]))
        return httpx.Response(200, content=FAKE_OGG)

    both = _tts(handler)
    only_en = _tts(handler, voices={"en": "voice-en-1", "kn": "  "})
    try:
        await both.synthesize("Your order", "en")
        await both.synthesize("Your order", "fr")  # unknown language: English
        await only_en.synthesize("ನಿಮ್ಮ ಆರ್ಡರ್", "kn")  # no Kannada voice: the English one
    finally:
        await both.close()
        await only_en.close()
    en_path = "/v1/text-to-speech/voice-en-1"
    assert seen == [(en_path, "en"), (en_path, "en"), (en_path, "kn")]


def test_tts_needs_at_least_one_voice():
    with pytest.raises(ValueError):
        ElevenLabsTts(api_key=EL_KEY, voices={"en": "", "kn": " "})


async def test_tts_clips_long_text():
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content)["text"])
        return httpx.Response(200, content=FAKE_OGG)

    tts = _tts(handler)
    try:
        await tts.synthesize("Milk one packet. " * 400, "en")
    finally:
        await tts.close()
    assert 0 < len(sent[0]) <= MAX_TTS_CHARS


async def test_tts_empty_text_makes_no_call():
    calls: list[httpx.Request] = []
    tts = _tts(lambda request: calls.append(request) or httpx.Response(200, content=FAKE_OGG))
    try:
        with pytest.raises(TtsError, match="empty"):
            await tts.synthesize(" \n ", "en")
    finally:
        await tts.close()
    assert calls == []


@pytest.mark.parametrize("status", [400, 401, 422, 429, 500])
async def test_tts_error_names_status_only(status, caplog):
    tts = _tts(lambda request: _leaky_error(status))
    try:
        with pytest.raises(TtsError) as info:
            await tts.synthesize(SPOKEN, "en")
    finally:
        await tts.close()
    assert str(info.value) == f"tts answered {status}"
    for leak in (EL_KEY, SPOKEN, "elevenlabs.io", "voice-en-1"):
        assert leak not in str(info.value)
        assert leak not in caplog.text


async def test_tts_network_error_names_type_only():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url} with {EL_KEY}")

    tts = _tts(handler)
    try:
        with pytest.raises(TtsError) as info:
            await tts.synthesize(SPOKEN, "en")
    finally:
        await tts.close()
    assert str(info.value) == "tts request failed: ConnectError"
    assert info.value.__cause__ is None
    assert info.value.__suppress_context__


@pytest.mark.parametrize("body", [b"", b"x" * (5 * 1024 * 1024 + 1)])
async def test_tts_rejects_empty_or_oversized_audio(body):
    tts = _tts(lambda request: httpx.Response(200, content=body))
    try:
        with pytest.raises(TtsError, match="size out of range"):
            await tts.synthesize("Your order", "en")
    finally:
        await tts.close()


async def test_tts_refuses_audio_that_is_not_ogg(monkeypatch):
    monkeypatch.setattr(tts_module, "_ffmpeg_exe", lambda: None)
    tts = _tts(lambda request: httpx.Response(200, content=b"\x4f\x70bare-opus-frames"))
    try:
        with pytest.raises(TtsError, match="not ogg opus"):
            await tts.synthesize("Your order", "en")
    finally:
        await tts.close()


# Speech-to-text (Scribe) -------------------------------------------------------------------


@pytest.mark.parametrize(("lang", "code", "other"), [("kn", b"kn", b"en"), ("en", b"en", b"kn")])
async def test_stt_request_shape(lang, code, other):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"text": "  ಎರಡು ಪ್ಯಾಕೆಟ್ milk  ", "language_code": "kan"})

    stt = _stt(handler)
    audio = make_ogg_opus(45)  # over Sarvam's 28 s chunk; Scribe takes it in one call
    try:
        out = await stt.transcribe(audio, "audio/ogg; codecs=opus", lang)
    finally:
        await stt.close()

    assert out == "ಎರಡು ಪ್ಯಾಕೆಟ್ milk"
    assert len(seen) == 1
    request = seen[0]
    # From elevenlabs.io/docs/api-reference/speech-to-text/convert.
    assert request.method == "POST"
    assert str(request.url) == "https://api.elevenlabs.io/v1/speech-to-text"
    assert request.headers["xi-api-key"] == EL_KEY
    fields = _multipart_fields(request)
    assert fields["model_id"] == [b"scribe_v3"]
    assert fields["language_code"] == [code]
    assert fields["secondary_language_codes"] == [other]
    assert fields["tag_audio_events"] == [b"false"]
    assert fields["file"] == [audio]
    assert b'filename="voice.ogg"' in request.content
    assert b"Content-Type: audio/ogg\r\n" in request.content


async def test_stt_unknown_language_is_english():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"text": "milk"})

    stt = _stt(handler)
    try:
        await stt.transcribe(make_ogg_opus(3), "audio/ogg", "xx")
    finally:
        await stt.close()
    assert _multipart_fields(seen[0])["language_code"] == [b"en"]


async def test_stt_keeps_the_60_second_and_size_limits():
    calls: list[httpx.Request] = []
    stt = _stt(lambda request: calls.append(request) or httpx.Response(200, json={"text": "x"}))
    try:
        with pytest.raises(SpeechError, match="too long"):
            await stt.transcribe(make_ogg_opus(61), "audio/ogg", "en")
        with pytest.raises(SpeechError, match="empty"):
            await stt.transcribe(b"", "audio/ogg", "en")
        with pytest.raises(SpeechError, match="too large"):
            await stt.transcribe(b"x" * (5 * 1024 * 1024 + 1), "audio/ogg", "en")
    finally:
        await stt.close()
    assert calls == []


@pytest.mark.parametrize("status", [400, 401, 422, 429, 500])
async def test_stt_error_names_status_only(status, caplog):
    stt = _stt(lambda request: _leaky_error(status))
    try:
        with pytest.raises(SpeechError) as info:
            await stt.transcribe(make_ogg_opus(5), "audio/ogg", "en")
    finally:
        await stt.close()
    assert str(info.value) == f"stt answered {status}"
    for leak in (EL_KEY, SPOKEN, "elevenlabs.io"):
        assert leak not in str(info.value)
        assert leak not in caplog.text


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={"transcript": "sarvam shape"}),
        httpx.Response(200, json=["text"]),
    ],
)
async def test_stt_bad_body(response):
    stt = _stt(lambda request: response)
    try:
        with pytest.raises(SpeechError, match="invalid json|unexpected shape"):
            await stt.transcribe(make_ogg_opus(5), "audio/ogg", "en")
    finally:
        await stt.close()


async def test_stt_network_error_names_type_only():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout(f"{request.url} {EL_KEY}")

    stt = _stt(handler)
    try:
        with pytest.raises(SpeechError) as info:
            await stt.transcribe(make_ogg_opus(5), "audio/ogg", "en")
    finally:
        await stt.close()
    assert str(info.value) == "stt request failed: ReadTimeout"
    assert info.value.__cause__ is None
