"""Sarvam speech-to-text client and OGG Opus duration/splitting. No network."""

import json
import struct

import httpx
import pytest

from ordr.bot.speech import (
    OPUS_SAMPLE_RATE,
    SarvamStt,
    SpeechError,
    _build_ogg_page,
    ogg_opus_duration,
    split_ogg_opus,
)

API_KEY = "sarvam-secret-key-for-tests"


def make_ogg_opus(seconds: float, *, pre_skip: int = 312, step_seconds: int = 5) -> bytes:
    """Build a minimal valid OGG Opus stream of `seconds` duration."""
    serial = 0x12345678
    opus_head = struct.pack("<8sBBHIhB", b"OpusHead", 1, 1, pre_skip, 48000, 0, 0)
    opus_tags = struct.pack("<8sI", b"OpusTags", 4) + b"ordr" + struct.pack("<I", 0)
    pages = [
        _build_ogg_page(0x02, 0, serial, 0, bytes([len(opus_head)]), opus_head),
        _build_ogg_page(0x00, 0, serial, 1, bytes([len(opus_tags)]), opus_tags),
    ]
    total_samples = int(seconds * OPUS_SAMPLE_RATE) + pre_skip
    step_samples = step_seconds * OPUS_SAMPLE_RATE
    granule = pre_skip
    seq = 2
    while granule < total_samples:
        granule = min(total_samples, granule + step_samples)
        ht = 0x04 if granule >= total_samples else 0x00
        payload = b"\x00" * 16
        pages.append(_build_ogg_page(ht, granule, serial, seq, bytes([len(payload)]), payload))
        seq += 1
    return b"".join(pages)


def test_ogg_opus_duration_reads_valid_streams_and_rejects_non_ogg():
    assert ogg_opus_duration(b"not-ogg") is None
    assert ogg_opus_duration(b"OggS\x01" + b"\x00" * 30) is None
    dur = ogg_opus_duration(make_ogg_opus(12.5))
    assert dur is not None and abs(dur - 12.5) < 0.01


def test_split_ogg_opus_keeps_short_audio_and_splits_long_audio():
    short = make_ogg_opus(20)
    assert split_ogg_opus(short) == [short]

    long_audio = make_ogg_opus(45)
    chunks = split_ogg_opus(long_audio)
    assert len(chunks) == 2
    durs = [ogg_opus_duration(c) for c in chunks]
    assert all(d is not None and d <= 30.0 for d in durs)
    assert abs(sum(d for d in durs if d is not None) - 45.0) < 0.1


async def test_sarvam_stt_sends_key_language_and_clean_mime():
    seen: list[tuple[dict[str, str], bytes]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((dict(request.headers), request.content))
        return httpx.Response(200, json={"transcript": "  two packets milk  "})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    stt = SarvamStt(api_key=API_KEY, client=client)
    try:
        out = await stt.transcribe(make_ogg_opus(5), "audio/ogg; codecs=opus", "kn")
    finally:
        await stt.close()

    assert out == "two packets milk"
    assert len(seen) == 1
    headers, body = seen[0]
    assert headers["api-subscription-key"] == API_KEY
    assert b"kn-IN" in body
    assert b"saaras:v4" in body
    assert b"audio/ogg" in body
    assert b"codecs=opus" not in body


async def test_sarvam_stt_splits_over_28s_and_joins_transcripts():
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"transcript": f"part{calls}"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    stt = SarvamStt(api_key=API_KEY, client=client)
    try:
        out = await stt.transcribe(make_ogg_opus(45), "audio/ogg", "en")
    finally:
        await stt.close()

    assert calls == 2
    assert out == "part1 part2"


async def test_sarvam_stt_raises_speech_error_without_leaking_key():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text=json.dumps({"error": "bad"}))

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    stt = SarvamStt(api_key=API_KEY, client=client)
    try:
        with pytest.raises(SpeechError) as info:
            await stt.transcribe(b"abc", "audio/ogg", "en")
        assert API_KEY not in str(info.value)
        assert "500" in str(info.value)
    finally:
        await stt.close()


async def test_sarvam_stt_rejects_empty_audio():
    stt = SarvamStt(api_key=API_KEY)
    try:
        with pytest.raises(SpeechError):
            await stt.transcribe(b"", "audio/ogg", "en")
    finally:
        await stt.close()
