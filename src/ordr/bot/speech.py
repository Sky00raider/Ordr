"""Speech-to-text for asker voice notes (PRD v1.5 section 5, TRD section 2).

ElevenLabs Scribe (default) takes OGG Opus and Kannada, and up to hours per file, so it gets
the whole note in one call. The member's language goes as `language_code` and the other one as
`secondary_language_codes`, for Kannada-English code-mix.

Sarvam (fallback) `saaras:v4` handles Kannada, English and code-mix, and accepts OGG Opus directly.
Its simple REST call caps at 30 s, while Ordr allows up to 60 s per voice note, so longer
OGG Opus streams are split into <= 28 s OGG Opus chunks in pure Python before calling Sarvam.
"""

import logging
import struct
from typing import Protocol

import httpx

log = logging.getLogger("ordr.bot.speech")

MAX_AUDIO_SECONDS = 60
MAX_AUDIO_BYTES = 5 * 1024 * 1024
MAX_CHUNK_SECONDS = 28
SARVAM_STT_URL = "https://api.sarvam.ai/speech-to-text"
DEFAULT_STT_MODEL = "saaras:v4"
OPUS_SAMPLE_RATE = 48000
LANG_CODES = {"en": "en-IN", "kn": "kn-IN"}
# elevenlabs.io/docs/api-reference/speech-to-text/convert, checked 2026-12-01.
# secondary_language_codes needs scribe_v3.
ELEVENLABS_STT_URL = "https://api.elevenlabs.io/v1/speech-to-text"
DEFAULT_ELEVENLABS_STT_MODEL = "scribe_v3"

_OGG_MAGIC = b"OggS"
_NO_GRANULE = 0xFFFFFFFFFFFFFFFF
_OGG_CRC_POLY = 0x04C11DB7


class SpeechError(Exception):
    """Speech-to-text failed. Never holds API keys, URLs or transcript text."""


class Transcriber(Protocol):
    async def transcribe(self, audio: bytes, audio_type: str, lang: str) -> str: ...

    async def close(self) -> None: ...


def _make_crc_table() -> tuple[int, ...]:
    table: list[int] = []
    for i in range(256):
        r = i << 24
        for _ in range(8):
            if r & 0x80000000:
                r = ((r << 1) ^ _OGG_CRC_POLY) & 0xFFFFFFFF
            else:
                r = (r << 1) & 0xFFFFFFFF
        table.append(r)
    return tuple(table)


_CRC_TABLE = _make_crc_table()


def _ogg_crc(data: bytes) -> int:
    crc = 0
    for b in data:
        crc = ((crc << 8) ^ _CRC_TABLE[((crc >> 24) ^ b) & 0xFF]) & 0xFFFFFFFF
    return crc


def _iter_ogg_pages(data: bytes) -> list[tuple[int, int, int, int, bytes, bytes]] | None:
    """Parse OGG pages as (header_type, granule, serial, seq, seg_table, body).

    Returns None if `data` is not a valid OGG stream.
    """
    if not data.startswith(_OGG_MAGIC):
        return None
    pages: list[tuple[int, int, int, int, bytes, bytes]] = []
    pos = 0
    total = len(data)
    while pos < total:
        if pos + 27 > total or data[pos : pos + 4] != _OGG_MAGIC:
            return None
        version = data[pos + 4]
        if version != 0:
            return None
        header_type = data[pos + 5]
        granule, serial, seq, _crc = struct.unpack_from("<QIII", data, pos + 6)
        num_segs = data[pos + 26]
        seg_start = pos + 27
        seg_end = seg_start + num_segs
        if seg_end > total:
            return None
        seg_table = data[seg_start:seg_end]
        body_len = sum(seg_table)
        body_end = seg_end + body_len
        if body_end > total:
            return None
        body = data[seg_end:body_end]
        pages.append((header_type, granule, serial, seq, seg_table, body))
        pos = body_end
    return pages if pages else None


def _build_ogg_page(
    header_type: int, granule: int, serial: int, seq: int, seg_table: bytes, body: bytes
) -> bytes:
    header = struct.pack(
        "<4sBBQIIIB",
        _OGG_MAGIC,
        0,
        header_type,
        granule,
        serial,
        seq,
        0,
        len(seg_table),
    )
    raw = header + seg_table + body
    crc = _ogg_crc(raw)
    return raw[:22] + struct.pack("<I", crc) + raw[26:]


def ogg_opus_duration(data: bytes) -> float | None:
    """Duration in seconds of an OGG Opus stream, or None if not valid OGG Opus."""
    pages = _iter_ogg_pages(data)
    if not pages:
        return None
    first_body = pages[0][5]
    if not first_body.startswith(b"OpusHead") or len(first_body) < 12:
        return None
    pre_skip = struct.unpack_from("<H", first_body, 10)[0]
    max_granule = 0
    found = False
    for _ht, granule, _serial, _seq, _segs, _body in pages:
        if granule != _NO_GRANULE:
            if not found or granule > max_granule:
                max_granule = granule
                found = True
    if not found:
        return None
    return max(0.0, (max_granule - pre_skip) / OPUS_SAMPLE_RATE)


def split_ogg_opus(data: bytes, chunk_seconds: int = MAX_CHUNK_SECONDS) -> list[bytes]:
    """Split an OGG Opus stream into valid OGG Opus chunks of at most `chunk_seconds`.

    Returns `[data]` unchanged if not OGG Opus or already within `chunk_seconds`.
    """
    duration = ogg_opus_duration(data)
    if duration is None or duration <= chunk_seconds:
        return [data]
    pages = _iter_ogg_pages(data)
    if not pages or len(pages) < 3:
        return [data]
    # Header pages: OpusHead (page 0), OpusTags (page 1) and any continuation/zero-granule
    # header pages before audio pages start.
    header_pages: list[tuple[int, int, int, int, bytes, bytes]] = []
    audio_pages: list[tuple[int, int, int, int, bytes, bytes]] = []
    in_headers = True
    for idx, page in enumerate(pages):
        if idx == 0:
            header_pages.append(page)
        elif in_headers and (page[5].startswith(b"OpusTags") or (page[0] & 0x01) or page[1] == 0):
            header_pages.append(page)
        else:
            in_headers = False
            audio_pages.append(page)
    if not audio_pages:
        return [data]

    pre_skip = struct.unpack_from("<H", header_pages[0][5], 10)[0]
    chunk_samples = chunk_seconds * OPUS_SAMPLE_RATE
    chunks: list[list[tuple[int, int, int, int, bytes, bytes]]] = []
    current: list[tuple[int, int, int, int, bytes, bytes]] = []
    chunk_start_granule = pre_skip
    prev_granule = pre_skip
    prev_packet_complete = True

    for page in audio_pages:
        granule = page[1]
        if (
            current
            and prev_packet_complete
            and granule != _NO_GRANULE
            and granule - chunk_start_granule > chunk_samples
        ):
            chunks.append(current)
            current = []
            chunk_start_granule = prev_granule
        current.append(page)
        if granule != _NO_GRANULE:
            prev_granule = granule
        segs = page[4]
        prev_packet_complete = bool(segs) and segs[-1] != 255
    if current:
        chunks.append(current)

    if len(chunks) <= 1:
        return [data]

    out: list[bytes] = []
    base_offset = pre_skip
    for chunk in chunks:
        parts: list[bytes] = []
        seq = 0
        for ht, granule, serial, _seq, segs, body in header_pages:
            parts.append(_build_ogg_page(ht, granule, serial, seq, segs, body))
            seq += 1
        last_idx = len(chunk) - 1
        chunk_max_granule = base_offset
        for idx, (ht, granule, serial, _seq, segs, body) in enumerate(chunk):
            new_ht = ht & ~0x04  # clear EOS; set it on the last page of this chunk
            if idx == last_idx:
                new_ht |= 0x04
            if granule == _NO_GRANULE:
                new_granule = _NO_GRANULE
            else:
                if granule > chunk_max_granule:
                    chunk_max_granule = granule
                new_granule = max(0, granule - base_offset + pre_skip)
            parts.append(_build_ogg_page(new_ht, new_granule, serial, seq, segs, body))
            seq += 1
        base_offset = chunk_max_granule
        out.append(b"".join(parts))
    return out


_MIME_FILENAMES = {
    "audio/ogg": "voice.ogg",
    "audio/opus": "voice.ogg",
    "audio/mpeg": "voice.mp3",
    "audio/mp3": "voice.mp3",
    "audio/mp4": "voice.m4a",
    "audio/m4a": "voice.m4a",
    "audio/wav": "voice.wav",
    "audio/x-wav": "voice.wav",
    "audio/webm": "voice.webm",
}


def _clean_mime(audio_type: str | None) -> str:
    if not audio_type:
        return "audio/ogg"
    base = audio_type.split(";", 1)[0].strip().lower()
    return base or "audio/ogg"


def _filename_for_mime(mime: str) -> str:
    return _MIME_FILENAMES.get(mime, "voice.ogg")


class ElevenLabsStt:
    """ElevenLabs Scribe speech-to-text client."""

    name = "elevenlabs"

    def __init__(
        self,
        *,
        api_key: str,
        model: str = DEFAULT_ELEVENLABS_STT_MODEL,
        client: httpx.AsyncClient | None = None,
        timeout: float = 60.0,
    ) -> None:
        self._api_key = api_key.strip()
        self.model = model
        self._client = client or httpx.AsyncClient()
        self._timeout = timeout

    async def transcribe(self, audio: bytes, audio_type: str, lang: str) -> str:
        if not audio:
            raise SpeechError("audio is empty")
        if len(audio) > MAX_AUDIO_BYTES:
            raise SpeechError("audio is too large")
        duration = ogg_opus_duration(audio)
        if duration is not None and duration > MAX_AUDIO_SECONDS:
            raise SpeechError("audio is too long")
        mime = _clean_mime(audio_type)
        lang = lang if lang in LANG_CODES else "en"
        other = "en" if lang == "kn" else "kn"
        try:
            response = await self._client.post(
                ELEVENLABS_STT_URL,
                headers={"xi-api-key": self._api_key},
                files={"file": (_filename_for_mime(mime), audio, mime)},
                data={
                    "model_id": self.model,
                    "language_code": lang,
                    "secondary_language_codes": [other],
                    "tag_audio_events": "false",
                },
                timeout=self._timeout,
            )
        except httpx.HTTPError as exc:
            raise SpeechError(f"stt request failed: {type(exc).__name__}") from None
        # Never the body: an error detail could echo what was said.
        if response.status_code != 200:
            raise SpeechError(f"stt answered {response.status_code}")
        try:
            body = response.json()
        except ValueError:
            raise SpeechError("stt returned invalid json") from None
        if not isinstance(body, dict) or not isinstance(body.get("text"), str):
            raise SpeechError("stt returned unexpected shape")
        return body["text"].strip()

    async def close(self) -> None:
        await self._client.aclose()


class SarvamStt:
    """Sarvam `saaras:v4` speech-to-text client."""

    name = "sarvam"

    def __init__(
        self,
        *,
        api_key: str,
        model: str = DEFAULT_STT_MODEL,
        client: httpx.AsyncClient | None = None,
        timeout: float = 30.0,
    ) -> None:
        self._api_key = api_key.strip()
        self.model = model
        self._client = client or httpx.AsyncClient()
        self._timeout = timeout

    async def transcribe(self, audio: bytes, audio_type: str, lang: str) -> str:
        if not audio:
            raise SpeechError("audio is empty")
        if len(audio) > MAX_AUDIO_BYTES:
            raise SpeechError("audio is too large")
        mime = _clean_mime(audio_type)
        lang_code = LANG_CODES.get(lang, "en-IN")
        chunks = split_ogg_opus(audio)
        parts: list[str] = []
        for chunk in chunks:
            text = await self._transcribe_one(chunk, mime, lang_code)
            if text:
                parts.append(text)
        return " ".join(parts).strip()

    async def _transcribe_one(self, audio: bytes, mime: str, lang_code: str) -> str:
        try:
            response = await self._client.post(
                SARVAM_STT_URL,
                headers={"api-subscription-key": self._api_key},
                files={"file": (_filename_for_mime(mime), audio, mime)},
                data={"model": self.model, "language_code": lang_code},
                timeout=self._timeout,
            )
        except httpx.HTTPError as exc:
            raise SpeechError(f"stt request failed: {type(exc).__name__}") from None
        if response.status_code != 200:
            raise SpeechError(f"stt answered {response.status_code}")
        try:
            body = response.json()
        except ValueError:
            raise SpeechError("stt returned invalid json") from None
        if not isinstance(body, dict) or not isinstance(body.get("transcript"), str):
            raise SpeechError("stt returned unexpected shape")
        return body["transcript"].strip()

    async def close(self) -> None:
        await self._client.aclose()
