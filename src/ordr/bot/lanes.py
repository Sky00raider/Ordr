"""Sending order per person, text first, voice notes in the background (PRD v1.5 s. 11D).

Each person has a lane: their sends run one at a time, in the order they were queued. Lanes of
different people run in parallel, so one person's slow voice note never holds up anyone else.

A message for a voice-on asker is two jobs in their lane: the text with its buttons, then the
voice note. Text-to-speech starts at once, while the text is going out. So on the phone it is
always: text card, its voice note, the next text. The person can tap as soon as the text lands.
If the text fails, its voice note is dropped. If the voice note fails, it is logged and skipped.

A newer text never waits for an old voice note: if the person's previous voice note is still
being made when their next text is ready, that voice note is dropped ("superseded") and the new
text goes at once. It would only read out a message the person has already moved past.

The voice note speaks only `spoken_text` of the code-written text (rule 3). Nothing here reads
or decides a press (rule 2).

The pipeline and the outbox of one bot share one channel object, so `lanes_for(channel)` gives
them the same lanes without extra wiring.
"""

import asyncio
import contextlib
import logging
import weakref
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from ordr.bot.channel import ChannelError
from ordr.bot.timing import current, timed
from ordr.bot.tts import Speaker, TtsError

log = logging.getLogger("ordr.bot.lanes")

ACTION_EVERY = 4.0  # Telegram shows a chat action for about 5 s


class Lanes:
    def __init__(self) -> None:
        self._tails: dict[str, asyncio.Task] = {}
        self._tasks: set[asyncio.Task] = set()
        self._making: dict[str, asyncio.Task] = {}  # text-to-speech still running, per person

    def submit(self, number: str, job: Callable[[], Awaitable[Any]]) -> asyncio.Task:
        """Run `job` after everything already queued for `number`. Returns its task."""
        before = self._tails.get(number)

        async def run() -> Any:
            if before is not None:
                await asyncio.wait([before])  # its result or error is not ours
            return await job()

        task = asyncio.ensure_future(run())
        self._tails[number] = task
        self._tasks.add(task)

        def done(finished: asyncio.Task) -> None:
            self._tasks.discard(finished)
            if self._tails.get(number) is finished:
                del self._tails[number]

        task.add_done_callback(done)
        return task

    def busy(self, number: str) -> bool:
        return number in self._tails

    async def drain(self) -> None:
        """Wait until every queued job has finished. For tests and shutdown."""
        while self._tasks:
            await asyncio.wait(list(self._tasks))

    async def deliver(
        self,
        channel: Any,
        number: str,
        send_text: Callable[[], Awaitable[None]],
        *,
        tts: Speaker | None = None,
        spoken: str | None = None,
        lang: str = "en",
    ) -> None:
        """Send the text in `number`'s lane and wait for it; raises what the send raised.
        Then queue the voice note of `spoken` (if any) behind it, without waiting."""
        older = self._making.pop(number, None)
        if older is not None and not older.done():
            older.cancel()  # its voice job sees this, logs "superseded" and frees the lane
        trace = current()
        audio: asyncio.Task | None = None
        if tts is not None and spoken:
            if trace is not None:
                trace.hold()
            audio = asyncio.ensure_future(_synthesize(tts, spoken, lang))
            self._making[number] = audio
            audio.add_done_callback(lambda t: self._forget_making(number, t))

        async def text_job() -> None:
            with timed("send.text", mark=True):
                await send_text()

        try:
            await self.submit(number, text_job)
        except BaseException:
            if audio is not None:
                audio.cancel()
                audio.add_done_callback(_quiet)
                if trace is not None:
                    trace.release()
            raise
        if audio is None:
            return

        async def voice_job() -> None:
            try:
                if not audio.done():
                    async with showing(channel, number, "record_voice"):
                        await asyncio.wait([audio])
                if audio.cancelled():
                    log.info("voice note skipped: superseded")
                    return
                found = audio.result()
                if found is None:
                    return
                with timed("send.voice", mark=True):
                    await channel.send_voice(number, *found)
            except ChannelError as exc:
                log.warning("voice note skipped: %s", type(exc).__name__)
            except Exception as exc:  # never let a voice note break the lane. No details
                log.error("voice note failed: %s", type(exc).__name__)
            finally:
                if trace is not None:
                    trace.release()

        self.submit(number, voice_job)

    def _forget_making(self, number: str, task: asyncio.Task) -> None:
        if self._making.get(number) is task:
            del self._making[number]


async def _synthesize(tts: Speaker, spoken: str, lang: str) -> tuple[bytes, str] | None:
    try:
        with timed("tts"):
            return await tts.synthesize(spoken, lang)
    except TtsError as exc:
        log.warning("voice note skipped: %s", type(exc).__name__)
    except Exception as exc:
        log.error("text-to-speech failed: %s", type(exc).__name__)
    return None


def _quiet(task: asyncio.Task) -> None:
    if not task.cancelled():
        task.exception()


_lanes: "weakref.WeakKeyDictionary[Any, Lanes]" = weakref.WeakKeyDictionary()


def lanes_for(channel: Any) -> Lanes:
    """The lanes of this channel object, made on first use."""
    try:
        found = _lanes.get(channel)
        if found is None:
            found = _lanes[channel] = Lanes()
        return found
    except TypeError:  # not weak-referenceable: lanes of its own
        return Lanes()


@contextlib.asynccontextmanager
async def showing(channel: Any, number: str, action: str) -> AsyncIterator[None]:
    """Show "typing" or "record_voice" while the block runs, on channels that have chat
    actions (Telegram). Others: nothing. Best effort: a failure only stops the indicator."""
    send = getattr(channel, "send_chat_action", None)
    if send is None:
        yield
        return

    async def keep_showing() -> None:
        while True:
            try:
                await send(number, action)
            except ChannelError as exc:
                log.warning("chat action not shown: %s", exc)
                return
            await asyncio.sleep(ACTION_EVERY)

    task = asyncio.ensure_future(keep_showing())
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task
