"""Puts the bot's parts together for one channel.

Used by `__main__` (Telegram) and `app` (Meta, Vonage).
"""

import asyncio
import contextlib
from dataclasses import dataclass

import anthropic

from ordr.bot.gate_client import HttpGate
from ordr.bot.llm import Llm
from ordr.bot.mcp_tools import CallLog, McpTools, Tools
from ordr.bot.outbox import Outbox
from ordr.bot.pipeline import Pipeline
from ordr.bot.seen import SeenStore
from ordr.bot.settings import BotSettings
from ordr.bot.speech import SarvamStt, Transcriber
from ordr.bot.tts import SarvamTts, Speaker
from ordr.contracts import Channel


@dataclass
class Runtime:
    pipeline: Pipeline
    outbox: Outbox
    gate: HttpGate
    seen: SeenStore
    stt: Transcriber | None = None
    tts: Speaker | None = None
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

    llm = Llm(
        client=anthropic.AsyncAnthropic(api_key=settings.anthropic_api_key, max_retries=1),
        model=settings.llm_model,
        tools_for=tools_for,
        lang="en",  # only a fallback: each asker's language comes from the gate per message
        create_choice=gate.create_choice,
        report=lambda number, why: gate.event(number, "question_blocked", why),
    )
    seen = SeenStore(settings.bot_db_path)
    stt = SarvamStt(api_key=settings.stt_api_key) if settings.stt_api_key.strip() else None
    tts_key = (settings.tts_api_key or settings.stt_api_key).strip()
    tts = SarvamTts(api_key=tts_key) if tts_key else None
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
        outbox=Outbox(gate, channel, tts=tts),
        gate=gate,
        seen=seen,
        stt=stt,
        tts=tts,
    )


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
        settings.stt_api_key,
        settings.tts_api_key,
    ]
