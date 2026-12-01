"""Sends the gate's outbox to the channel (TRD section 6).

The gate writes the final text. This sends it exactly as given: no edits, no cuts. A row is
acknowledged only after the channel accepted it. If a send fails, the rest of that person's rows
wait, so their order is kept, and the row is tried again on the next round. Another person's rows
go on. One failure never stops the loop.
"""

import asyncio
import logging
from typing import Any

from ordr.bot import texts
from ordr.bot.channel import ChannelError, needs_list
from ordr.bot.gate_client import GateApi, GateUnavailable
from ordr.bot.timing import OrderClock, Trace, clock_for, timed, tracing
from ordr.bot.tts import Speaker, TtsError, spoken_text
from ordr.contracts import Action, Button, Channel

log = logging.getLogger("ordr.bot.outbox")

INTERVAL = 0.5
MAX_BACKOFF = 10.0
# "Open in store" messages. On a channel with Mini Apps (Telegram) they also get a button that
# opens STORE_APP_URL. That button is a link: it has no callback, so it can never be a press.
WEB_APP_KINDS = frozenset({"handoff_ready", "handoff_differs"})


def web_app_url(url: str) -> str | None:
    """STORE_APP_URL if a Mini App can open it (https, no spaces), else None."""
    if not url.lower().startswith("https://") or len(url) <= len("https://"):
        return None
    if any(c.isspace() for c in url):
        return None
    return url


def _buttons(row: dict[str, Any]) -> list[Button]:
    return [
        Button(
            Action(item["action"]),
            str(item["ref"]),
            str(item["label"]),
            item["option"] if isinstance(item.get("option"), int) else None,
        )
        for item in row.get("buttons") or []
    ]


class Outbox:
    def __init__(
        self,
        gate: GateApi,
        channel: Channel,
        *,
        interval: float = INTERVAL,
        tts: Speaker | None = None,
        store_app_url: str = "",
        clock: OrderClock | None = None,
    ) -> None:
        self.gate = gate
        self.channel = channel
        self.interval = interval
        self.tts = tts
        self.store_app_url = web_app_url(store_app_url.strip())
        self.clock = clock or clock_for(channel)
        self._failures = 0

    async def _send_with_store_button(self, number: str, text: str, lang: str) -> bool:
        """Telegram only: the text with a Mini App button. False if not sent this way."""
        send = getattr(self.channel, "send_web_app_link", None)
        if self.store_app_url is None or send is None:
            return False
        try:
            await send(number, text, texts.pick(texts.OPEN_STORE, lang), self.store_app_url)
        except ChannelError as exc:
            if not exc.permanent:
                raise
            # Telegram refused the button (say, its URL). The link is in the text: send that
            log.warning("store button refused, sending the link as text: %s", exc)
            return False
        return True

    async def send_row(self, row: dict[str, Any]) -> None:
        """Send one row. Raises ChannelError (or ValueError/KeyError/TypeError for a bad row)."""
        number = str(row["number"])
        text = str(row["text"])
        buttons = _buttons(row)
        if self.tts is not None and bool(row.get("speak")):
            lang = str(row.get("lang") or "en")
            try:
                with timed("tts"):
                    audio, mime = await self.tts.synthesize(spoken_text(text, buttons, lang), lang)
                with timed("send.voice", mark=True):
                    await self.channel.send_voice(number, audio, mime)
            except (TtsError, ChannelError) as exc:
                log.warning("voice note skipped: %s", type(exc).__name__)
        with timed("send.text", mark=True):
            await self._send_text(row, number, text, buttons)

    async def _send_text(
        self, row: dict[str, Any], number: str, text: str, buttons: list[Button]
    ) -> None:
        if needs_list(buttons):
            lang = str(row.get("lang") or "en")
            await self.channel.send_list(
                number, text, buttons, list_button=texts.pick(texts.LIST_BUTTON, lang)
            )
        elif buttons:
            await self.channel.send_buttons(number, text, buttons)
        elif not (
            row.get("kind") in WEB_APP_KINDS
            and await self._send_with_store_button(number, text, str(row.get("lang") or "en"))
        ):
            await self.channel.send_text(number, text)

    async def tick(self) -> bool:
        """One round. True if every row was sent and acknowledged."""
        try:
            rows = await self.gate.outbox()
        except GateUnavailable as exc:
            log.warning("outbox not read: %s", exc)
            return False
        clean = True
        blocked: set[str] = set()
        for row in rows:
            number = str(row.get("number"))
            if number in blocked:
                clean = False
                continue
            trace = Trace("out", str(row.get("kind")))
            if row.get("kind") == "readback":
                trace.on_done.append(self.clock.readback(number))
            with tracing(trace):
                try:
                    await self.send_row(row)
                except (ChannelError, ValueError, KeyError, TypeError) as exc:
                    log.error(
                        "outbox row %s (%s) not sent: %s", row.get("id"), row.get("kind"), exc
                    )
                    blocked.add(number)
                    clean = False
                    continue
                try:
                    await self.gate.ack([int(row["id"])])
                except GateUnavailable as exc:
                    # It may be sent again next round. Buttons are single use, so that is safe.
                    log.warning("outbox row %s not acknowledged: %s", row.get("id"), exc)
                    return False
        return clean

    async def run(self) -> None:
        while True:
            try:
                clean = await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # last guard. No details: they could hold text
                log.error("outbox round failed: %s", type(exc).__name__)
                clean = False
            self._failures = 0 if clean else self._failures + 1
            delay = (
                min(self.interval * 2**self._failures, MAX_BACKOFF)
                if self._failures
                else (self.interval)
            )
            await asyncio.sleep(delay)
