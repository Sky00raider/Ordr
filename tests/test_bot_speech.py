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


def test_split_ogg_opus_never_exceeds_chunk_seconds_and_respects_packet_boundaries():
    # 7 s per page on a 49 s stream: pre-append check keeps every chunk <= 28 s (4 pages = 28 s).
    stream = make_ogg_opus(49, step_seconds=7)
    chunks = split_ogg_opus(stream, chunk_seconds=28)
    assert len(chunks) == 2
    durs = [ogg_opus_duration(c) for c in chunks]
    assert all(d is not None and d <= 28.0 for d in durs)
    assert abs(sum(d for d in durs if d is not None) - 49.0) < 0.1

    # Packet spanning two pages (lacing value 255 on first page): must not split mid-packet.
    serial = 0x11223344
    opus_head = struct.pack("<8sBBHIhB", b"OpusHead", 1, 1, 0, 48000, 0, 0)
    opus_tags = struct.pack("<8sI", b"OpusTags", 4) + b"ordr" + struct.pack("<I", 0)
    p0 = _build_ogg_page(0x02, 0, serial, 0, bytes([len(opus_head)]), opus_head)
    p1 = _build_ogg_page(0x00, 0, serial, 1, bytes([len(opus_tags)]), opus_tags)
    p2 = _build_ogg_page(0x00, 20 * OPUS_SAMPLE_RATE, serial, 2, bytes([255]), b"\x00" * 255)
    p3 = _build_ogg_page(0x01, 30 * OPUS_SAMPLE_RATE, serial, 3, bytes([10]), b"\x00" * 10)
    p4 = _build_ogg_page(0x04, 40 * OPUS_SAMPLE_RATE, serial, 4, bytes([10]), b"\x00" * 10)
    spanned = p0 + p1 + p2 + p3 + p4
    spanned_chunks = split_ogg_opus(spanned, chunk_seconds=28)
    assert len(spanned_chunks) == 2


async def test_sarvam_stt_uses_matching_extension_for_mime():
    bodies: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(request.content)
        return httpx.Response(200, json={"transcript": "milk"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    stt = SarvamStt(api_key=API_KEY, client=client)
    try:
        await stt.transcribe(b"mp3-bytes", "audio/mpeg", "en")
    finally:
        await stt.close()

    assert b'filename="voice.mp3"' in bodies[0]
