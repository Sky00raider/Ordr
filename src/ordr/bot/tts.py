"""Text-to-speech for voice-on askers (PRD v1.5 section 5, TRD section 2).

Speaks exact code-written text (or clarifying questions) in the member's language using
ElevenLabs `eleven_v3` (default) or Sarvam `bulbul:v4-flash` (fallback), and appends
code-written spoken button hints.
"""

import asyncio
import base64
import binascii
import logging
import re
import shutil
import subprocess
from typing import Protocol
from urllib.parse import quote

import httpx

from ordr.contracts import OPTION_ACTIONS, Action, Button, button_label

log = logging.getLogger("ordr.bot.tts")

SARVAM_TTS_URL = "https://api.sarvam.ai/text-to-speech"
DEFAULT_TTS_MODEL = "bulbul:v4-flash"
LANG_CODES = {"en": "en-IN", "kn": "kn-IN"}
# A Kannada persona for Kannada. English keeps the model's default speaker.
SPEAKERS = {"kn": "chaitra_kn_conversation"}
# Opus (an OGG file, a WhatsApp voice note) works only at 8000, 16000, 24000 or 48000 Hz.
# Sarvam's default is 22050, which it refuses for opus.
SAMPLE_RATE = 16000
# ElevenLabs: eleven_v3 lists Kannada (kn); flash_v2_5 and multilingual_v2 do not.
# elevenlabs.io/docs/models, checked 2026-12-01. eleven_v3 takes up to 5,000 characters.
ELEVENLABS_TTS_URL = "https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
DEFAULT_ELEVENLABS_TTS_MODEL = "eleven_v3"
# The docs do not say if this is wrapped in OGG; ensure_ogg_opus handles either, and a
# result that is still not OGG is refused.
ELEVENLABS_OUTPUT_FORMAT = "opus_48000_32"
MAX_TTS_CHARS = 1500
MAX_VOICE_BYTES = 5 * 1024 * 1024

# Emoji, and the bullet that starts list lines: neither is read aloud.
_EMOJI_RE = re.compile(r"[\U0001F000-\U0001FFFF\u2022\u21A9\u2300-\u23FF\u2600-\u27BF\uFE0F]")

BUTTON_HINTS: dict[Action, dict[str, str]] = {
    Action.CONFIRM: {
        "en": "Tap the green tick to confirm.",
        "kn": "ಖಚಿತಪಡಿಸಲು ಹಸಿರು ಗುರುತು ಒತ್ತಿ.",
    },
    Action.STOP: {
        "en": "Tap the red cross to stop.",
        "kn": "ನಿಲ್ಲಿಸಲು ಕೆಂಪು ಗುರುತು ಒತ್ತಿ.",
    },
    Action.ADD_MORE: {
        "en": "Tap the plus to add more items.",
        "kn": "ಇನ್ನೂ ಸೇರಿಸಲು ಪ್ಲಸ್ ಗುರುತು ಒತ್ತಿ.",
    },
    Action.SAY_AGAIN: {
        "en": "Tap the microphone to say it again.",
        "kn": "ಮತ್ತೆ ಹೇಳಲು ಮೈಕ್ ಗುರುತು ಒತ್ತಿ.",
    },
    Action.APPROVE: {
        "en": "Tap the green tick to approve and pay.",
        "kn": "ಒಪ್ಪಿ ಪಾವತಿಸಲು ಹಸಿರು ಗುರುತು ಒತ್ತಿ.",
    },
    Action.REJECT: {
        "en": "Tap the red cross to reject.",
        "kn": "ತಿರಸ್ಕರಿಸಲು ಕೆಂಪು ಗುರುತು ಒತ್ತಿ.",
    },
    Action.PAY: {
        "en": "Tap the card button to pay.",
        "kn": "ಪಾವತಿಸಲು ಕಾರ್ಡ್ ಬಟನ್ ಒತ್ತಿ.",
    },
    Action.DONT_PAY: {
        "en": "Tap the red cross to not pay.",
        "kn": "ಪಾವತಿಸದೆ ಇರಲು ಕೆಂಪು ಗುರುತು ಒತ್ತಿ.",
    },
    Action.JOIN: {
        "en": "Tap the green tick to join.",
        "kn": "ಸೇರಲು ಹಸಿರು ಗುರುತು ಒತ್ತಿ.",
    },
    Action.DECLINE_JOIN: {
        "en": "Tap the red cross to say no.",
        "kn": "ಬೇಡ ಎನ್ನಲು ಕೆಂಪು ಗುರುತು ಒತ್ತಿ.",
    },
}


class TtsError(Exception):
    """Text-to-speech failed. Never holds API keys, URLs or message text."""


class Speaker(Protocol):
    async def synthesize(self, text: str, lang: str) -> tuple[bytes, str]: ...

    async def close(self) -> None: ...


def strip_emoji(text: str) -> str:
    """Remove emoji and variation selectors so TTS does not read Unicode names aloud."""
    return " ".join(_EMOJI_RE.sub(" ", text).split())


def spoken_text(text: str, buttons: list[Button] | None, lang: str) -> str:
    """Build the spoken script from code-written text and optional buttons."""
    lang = lang if lang in ("en", "kn") else "en"
    parts = [strip_emoji(text)]
    seen_actions: set[Action] = set()
    for button in buttons or []:
        if button.action in seen_actions:
            continue
        seen_actions.add(button.action)
        hint_table = BUTTON_HINTS.get(button.action)
        if hint_table is not None:
            parts.append(hint_table[lang])
        elif button.action not in OPTION_ACTIONS:
            label = strip_emoji(button_label(button.action, lang))
            if label:
                parts.append(f"Tap {label}." if lang == "en" else f"{label} ಒತ್ತಿ.")
    return " ".join(p for p in parts if p).strip()


def _clip_tts(text: str, limit: int = MAX_TTS_CHARS) -> str:
    clean = " ".join(text.split())
    if len(clean) <= limit:
        return clean
    head = clean[:limit]
    sent_cut = max(head.rfind(". "), head.rfind("? "), head.rfind("! "))
    if sent_cut > limit // 2:
        return head[: sent_cut + 1].strip()
    word_cut = head.rfind(" ")
    return (head[:word_cut] if word_cut > limit // 2 else head).strip()


def _detect_mime(audio: bytes, fallback: str = "audio/ogg") -> str:
    if audio.startswith(b"OggS"):
        return "audio/ogg"
    if audio.startswith(b"RIFF"):
        return "audio/wav"
    if audio.startswith((b"ID3", b"\xff\xfb", b"\xff\xf3", b"\xff\xf2")):
        return "audio/mpeg"
    return fallback


def _ffmpeg_exe() -> str | None:
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg  # type: ignore[import-not-found]

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def ensure_ogg_opus(audio: bytes, mime: str) -> tuple[bytes, str]:
    """Return OGG Opus bytes if already OGG or ffmpeg can convert; else return as-is."""
    if audio.startswith(b"OggS"):
        return audio, "audio/ogg"
    ffmpeg = _ffmpeg_exe()
    if not ffmpeg:
        return audio, mime
    try:
        proc = subprocess.run(
            [
                ffmpeg,
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                "pipe:0",
                "-c:a",
                "libopus",
                "-b:a",
                "24k",
                "-vbr",
                "on",
                "-f",
                "ogg",
                "pipe:1",
            ],
            input=audio,
            capture_output=True,
            timeout=10,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.startswith(b"OggS"):
            return proc.stdout, "audio/ogg"
    except Exception:
        pass
    return audio, mime


class SarvamTts:
    """Sarvam `bulbul:v4-flash` text-to-speech client."""

    name = "sarvam"

    def __init__(
        self,
        *,
        api_key: str,
        model: str = DEFAULT_TTS_MODEL,
        client: httpx.AsyncClient | None = None,
        timeout: float = 30.0,
    ) -> None:
        self._api_key = api_key.strip()
        self.model = model
        self._client = client or httpx.AsyncClient()
        self._timeout = timeout

    async def synthesize(self, text: str, lang: str) -> tuple[bytes, str]:
        clipped = _clip_tts(text)
        if not clipped:
            raise TtsError("text is empty")
        lang_code = LANG_CODES.get(lang, "en-IN")
        try:
            response = await self._client.post(
                SARVAM_TTS_URL,
                headers={"api-subscription-key": self._api_key},
                json={
                    "text": clipped,
                    "language_code": lang_code,
                    "model": self.model,
                    "output_audio_codec": "opus",
                    "speech_sample_rate": SAMPLE_RATE,
                }
                | ({"speaker": SPEAKERS[lang]} if lang in SPEAKERS else {}),
                timeout=self._timeout,
            )
        except httpx.HTTPError as exc:
            raise TtsError(f"tts request failed: {type(exc).__name__}") from None
        if response.status_code != 200:
            raise TtsError(f"tts answered {response.status_code}")
        try:
            body = response.json()
        except ValueError:
            raise TtsError("tts returned invalid json") from None
        audios = body.get("audios") if isinstance(body, dict) else None
        if not isinstance(audios, list) or not audios or not isinstance(audios[0], str):
            raise TtsError("tts returned unexpected shape")
        try:
            raw = base64.b64decode(audios[0], validate=True)
        except (binascii.Error, ValueError):
            raise TtsError("tts returned invalid audio") from None
        if not raw or len(raw) > MAX_VOICE_BYTES:
            raise TtsError("tts audio size out of range")
        return await asyncio.to_thread(ensure_ogg_opus, raw, _detect_mime(raw))

    async def close(self) -> None:
        await self._client.aclose()


class ElevenLabsTts:
    """ElevenLabs text-to-speech client. One voice ID per language."""

    name = "elevenlabs"

    def __init__(
        self,
        *,
        api_key: str,
        voices: dict[str, str],
        model: str = DEFAULT_ELEVENLABS_TTS_MODEL,
        client: httpx.AsyncClient | None = None,
        timeout: float = 30.0,
    ) -> None:
        self._voices = {lang: v.strip() for lang, v in voices.items() if v and v.strip()}
        if not self._voices:
            raise ValueError("no ElevenLabs voice ID")
        self._api_key = api_key.strip()
        self.model = model
        self._client = client or httpx.AsyncClient()
        self._timeout = timeout

    def _voice_for(self, lang: str) -> str:
        """The language's own voice, else the other language's voice."""
        return self._voices.get(lang) or next(iter(self._voices.values()))

    async def synthesize(self, text: str, lang: str) -> tuple[bytes, str]:
        clipped = _clip_tts(text)
        if not clipped:
            raise TtsError("text is empty")
        lang = lang if lang in LANG_CODES else "en"
        url = ELEVENLABS_TTS_URL.format(voice_id=quote(self._voice_for(lang), safe=""))
        try:
            response = await self._client.post(
                url,
                params={"output_format": ELEVENLABS_OUTPUT_FORMAT},
                headers={"xi-api-key": self._api_key},
                json={"text": clipped, "model_id": self.model, "language_code": lang},
                timeout=self._timeout,
            )
        except httpx.HTTPError as exc:
            raise TtsError(f"tts request failed: {type(exc).__name__}") from None
        # Never the body: an error detail can echo the input text.
        if response.status_code != 200:
            raise TtsError(f"tts answered {response.status_code}")
        raw = response.content
        if not raw or len(raw) > MAX_VOICE_BYTES:
            raise TtsError("tts audio size out of range")
        audio, _mime = await asyncio.to_thread(ensure_ogg_opus, raw, _detect_mime(raw))
        if not audio.startswith(b"OggS"):
            raise TtsError("tts audio is not ogg opus")
        return audio, "audio/ogg"

    async def close(self) -> None:
        await self._client.aclose()
