"""Puts the bot's parts together for one channel.

Used by `__main__` (Telegram) and `app` (Meta, Vonage).
"""

import asyncio
import contextlib
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeVar

import anthropic

from ordr.bot.gate_client import HttpGate
from ordr.bot.gemini import FallbackClient, Gemini, GeminiClient
from ordr.bot.llm import Llm
from ordr.bot.mcp_tools import CallLog, McpTools, Tools
from ordr.bot.outbox import Outbox
from ordr.bot.pipeline import Pipeline
from ordr.bot.seen import SeenStore
from ordr.bot.settings import BotSettings, llm_provider, speech_provider
from ordr.bot.speech import ElevenLabsStt, SarvamStt, Transcriber
from ordr.bot.tts import ElevenLabsTts, SarvamTts, Speaker
from ordr.contracts import Channel

log = logging.getLogger("ordr.bot.runtime")

T = TypeVar("T")


@dataclass
class Runtime:
    pipeline: Pipeline
    outbox: Outbox
    gate: HttpGate
    seen: SeenStore
    stt: Transcriber | None = None
    tts: Speaker | None = None
    backup_llm: FallbackClient | GeminiClient | None = None  # closed on stop
    _task: asyncio.Task | None = None

    def start(self) -> None:
        """Start sending the gate's outbox. Call from inside the running event loop."""
        self._task = asyncio.create_task(self.outbox.run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        await self.gate.close()
        if self.backup_llm is not None:
            await self.backup_llm.close()
        if self.stt is not None:
            await self.stt.close()
        if self.tts is not None:
            await self.tts.close()
        self.seen.close()


def build_runtime(settings: BotSettings, channel: Channel) -> Runtime:
    gate = HttpGate(settings.gate_url, settings.internal_token)
    calls = CallLog(settings.mcp_log_path)

    def tools_for(number: str) -> Tools:
        return McpTools(settings.gate_url, settings.internal_token, number, calls)

    client, backup = make_llm_client(settings)
    llm = Llm(
        client=client,
        model=settings.llm_model,
        tools_for=tools_for,
        lang="en",  # only a fallback: each asker's language comes from the gate per message
        create_choice=gate.create_choice,
        report=lambda number, why: gate.event(number, "question_blocked", why),
    )
    seen = SeenStore(settings.bot_db_path)
    stt = make_stt(settings)
    tts = make_tts(settings)
    pipeline = Pipeline(
        seen=seen,
        gate=gate,
        channel=channel,
        llm=llm,
        stt=stt,
        tts=tts,
    )
    return Runtime(
        pipeline=pipeline,
        outbox=Outbox(gate, channel, tts=tts, store_app_url=settings.store_app_url),
        gate=gate,
        seen=seen,
        stt=stt,
        tts=tts,
        backup_llm=backup,
    )


def make_llm_client(
    settings: BotSettings,
) -> tuple[object, FallbackClient | GeminiClient | None]:
    """The client `Llm` calls, and the part to close on stop (None if nothing to close).
    LLM_PROVIDER=gemini: Gemini only. Otherwise Claude, with Gemini behind it if there is a key."""
    if llm_provider(settings) == "gemini":
        client = GeminiClient(Gemini(api_key=settings.gemini_api_key))
        return client, client
    claude = anthropic.AsyncAnthropic(api_key=settings.anthropic_api_key, max_retries=1)
    backup = make_backup_llm(settings, claude)
    return backup or claude, backup


def make_backup_llm(
    settings: BotSettings, claude: anthropic.AsyncAnthropic
) -> FallbackClient | None:
    """Claude with Gemini behind it, or None if there is no Gemini key."""
    key = settings.gemini_api_key.strip()
    if not key:
        return None
    return FallbackClient(
        primary=claude, backup=Gemini(api_key=key), backup_model=settings.gemini_model.strip()
    )


def _pick(
    kind: str,
    chosen: str,
    builders: dict[str, Callable[[], T | None]],
    fallback: bool,
) -> T | None:
    """Build the chosen provider. If it has no key, the other one, with one log line."""
    made = builders[chosen]()
    if made is not None or not fallback:
        return made
    other = "sarvam" if chosen == "elevenlabs" else "elevenlabs"
    made = builders[other]()
    if made is not None:
        log.warning("%s_PROVIDER=%s has no key; using %s", kind, chosen, other)
    return made


def make_stt(
    settings: BotSettings, provider: str | None = None, *, fallback: bool = True
) -> Transcriber | None:
    """Speech-to-text from settings, or None (voice in off) if no provider has a key."""
    chosen = speech_provider(provider or settings.stt_provider, "STT_PROVIDER")
    eleven_key = settings.elevenlabs_api_key.strip()
    sarvam_key = settings.stt_api_key.strip()
    builders: dict[str, Callable[[], Transcriber | None]] = {
        "elevenlabs": lambda: ElevenLabsStt(api_key=eleven_key) if eleven_key else None,
        "sarvam": lambda: SarvamStt(api_key=sarvam_key) if sarvam_key else None,
    }
    return _pick("STT", chosen, builders, fallback)


def make_tts(
    settings: BotSettings, provider: str | None = None, *, fallback: bool = True
) -> Speaker | None:
    """Text-to-speech from settings, or None (voice out off) if no provider has a key.

    ElevenLabs also needs at least one voice ID. A missing language uses the other's voice.
    """
    chosen = speech_provider(provider or settings.tts_provider, "TTS_PROVIDER")
    eleven_key = settings.elevenlabs_api_key.strip()
    voices = {"en": settings.elevenlabs_voice_en, "kn": settings.elevenlabs_voice_kn}
    has_voice = any(v.strip() for v in voices.values())
    sarvam_key = (settings.tts_api_key or settings.stt_api_key).strip()
    builders: dict[str, Callable[[], Speaker | None]] = {
        "elevenlabs": lambda: (
            ElevenLabsTts(api_key=eleven_key, voices=voices) if eleven_key and has_voice else None
        ),
        "sarvam": lambda: SarvamTts(api_key=sarvam_key) if sarvam_key else None,
    }
    return _pick("TTS", chosen, builders, fallback)


def secrets_of(settings: BotSettings) -> list[str]:
    """Values to blank if one ever reaches a log line."""
    return [
        settings.internal_token,
        settings.telegram_bot_token,
        settings.meta_token,
        settings.meta_app_secret,
        settings.meta_verify_token,
        settings.vonage_api_key,
        settings.vonage_api_secret,
        settings.vonage_signature_secret,
        settings.anthropic_api_key,
        settings.gemini_api_key,
        settings.elevenlabs_api_key,
        settings.stt_api_key,
        settings.tts_api_key,
    ]
