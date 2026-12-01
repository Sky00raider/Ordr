"""Sends the gate's outbox to the channel (TRD section 6).

The gate writes the final text. This sends it exactly as given: no edits, no cuts. A row is
acknowledged only after the channel accepted its text. If a send fails, the rest of that person's
rows wait, so their order is kept, and the row is tried again on the next round. Another person's
rows go on. One failure never stops the loop.

A row that can never be sent as it is (BadMessage: too long, a bad button; or a malformed row) is
logged, acked and skipped, so it cannot hold up everything after it for that person. A person who
cannot be reached right now (closed 24 h window, blocked bot) is still held: their rows wait.

Text first (PRD v1.5 s. 11D): a row's text with buttons goes out, then its voice note is made and
sent in the background, in that person's lane (`lanes.py`). A failed voice note is logged and
skipped; the row stays acked, since its text was sent.
"""

import asyncio
import logging
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

from ordr.bot import texts
from ordr.bot.channel import BadMessage, ChannelError, needs_list
from ordr.bot.gate_client import GateApi, GateUnavailable
from ordr.bot.lanes import Lanes, lanes_for
from ordr.bot.photos import PhotoShelf
from ordr.bot.timing import OrderClock, Trace, clock_for, tracing
from ordr.bot.tts import Speaker, spoken_text
from ordr.contracts import Action, Button, Channel

log = logging.getLogger("ordr.bot.outbox")

INTERVAL = 0.5
MAX_BACKOFF = 10.0
# Rows acked by this process, remembered so a read that started before the ack landed cannot
# send them again. Bounded by count and age.
RECENT_ACKS = 500
RECENT_ACK_SECONDS = 300.0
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
        lanes: Lanes | None = None,
        clock_fn: Callable[[], float] = time.monotonic,
        photos: PhotoShelf | None = None,
    ) -> None:
        self.gate = gate
        # Problem report photos, shared with the pipeline (PRD v1.5 s. 9D). Memory only.
        self.photos = photos if photos is not None else PhotoShelf()
        self.channel = channel
        self.interval = interval
        self.tts = tts
        self.store_app_url = web_app_url(store_app_url.strip())
        self.clock = clock or clock_for(channel)
        self.lanes = lanes or lanes_for(channel)
        self._failures = 0
        self._late_failure = False
        self._delivering: dict[str, asyncio.Task] = {}
        self._now = clock_fn
        self._in_flight: set[Any] = set()  # row ids handed to a delivery, not yet finished
        self._acked: OrderedDict[Any, float] = OrderedDict()  # row id -> when acked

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
        """Send one row's text in its person's lane and wait for it. Its voice note (if any)
        follows in the background. Raises ChannelError (or ValueError/KeyError/TypeError for
        a bad row); then no voice note is made."""
        number = str(row["number"])
        text = str(row["text"])
        buttons = _buttons(row)
        lang = str(row.get("lang") or "en")
        speak = self.tts is not None and bool(row.get("speak"))
        # The gate may say what to speak when it is less than the text (an "Added" read-back).
        said = row.get("spoken") if isinstance(row.get("spoken"), str) else text
        await self.lanes.deliver(
            self.channel,
            number,
            lambda: self._send_text(row, number, text, buttons),
            tts=self.tts,
            spoken=spoken_text(said, buttons, lang) if speak else None,
            lang=lang,
        )

    async def _forward_photo(self, row: dict[str, Any], number: str) -> None:
        """A problem report's photo, just before its text. Taken from memory once: a retry of
        the text never sends it twice. Lost (restart) or refused: the text goes without it."""
        photo_id = self.photos.take(row.get("photo"))
        forward = getattr(self.channel, "forward_photo", None)
        if photo_id is None or forward is None:
            if row.get("photo") is not None:
                log.warning("outbox row %s: photo not forwarded", row.get("id"))
            return
        try:
            await forward(number, photo_id)
        except ChannelError as exc:  # no details: the message never holds the reference
            log.warning("outbox row %s: photo not forwarded (%s)", row.get("id"), exc)

    async def _send_with_link(
        self, number: str, text: str, buttons: list[Button], link: Any
    ) -> bool:
        """Telegram only: the text, its buttons and a Mini App link button (a problem report's
        Report to store). The link has no callback: never a press. False if not sent this way."""
        send = getattr(self.channel, "send_buttons_with_link", None)
        if send is None or not isinstance(link, dict):
            return False
        url = web_app_url(str(link.get("url") or ""))
        label = link.get("label")
        if url is None or not isinstance(label, str) or not label:
            return False
        try:
            await send(number, text, buttons, label, url)
        except ChannelError as exc:
            if not exc.permanent:
                raise
            log.warning("link button refused, sending the link as text: %s", exc)
            return False
        return True

    async def _send_text(
        self, row: dict[str, Any], number: str, text: str, buttons: list[Button]
    ) -> None:
        if row.get("photo") is not None:
            await self._forward_photo(row, number)
        if row.get("link") and not needs_list(buttons):
            if await self._send_with_link(number, text, buttons, row["link"]):
                return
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

    async def tick(self, *, wait: bool = True) -> bool:
        """One round: each person's rows go to a delivery of their own, all in parallel.

        Rows are tracked by id: a row in flight or acked recently is never sent again, even if
        this read started before its ack landed. A person whose delivery from an earlier round
        is still running is skipped: their new rows are not acked, so they come back next
        round, in order. `wait=False` (the loop) does not
        wait for the deliveries, so one person's slow voice note never delays another person's
        next round; their failures count toward the next round's result instead.
        True if the read worked and every row this round was sent and acknowledged.
        """
        try:
            rows = await self.gate.outbox()
        except GateUnavailable as exc:
            log.warning("outbox not read: %s", exc)
            return False
        clean = not self._late_failure
        self._late_failure = False
        self._forget_old_acks()
        per_person: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            row_id = row.get("id")
            if row_id in self._in_flight or row_id in self._acked:
                continue  # already being sent, or sent: this read is older than its ack
            per_person.setdefault(str(row.get("number")), []).append(row)
        started: list[asyncio.Task] = []
        for number, own in per_person.items():
            if number in self._delivering:
                continue
            self._in_flight.update(row.get("id") for row in own)
            task = asyncio.ensure_future(self._deliver(number, own, report_late=not wait))
            self._delivering[number] = task
            task.add_done_callback(lambda _t, n=number: self._delivering.pop(n, None))
            started.append(task)
        if wait and started:
            clean = all(await asyncio.gather(*started)) and clean
        return clean

    async def _deliver(self, number: str, rows: list[dict[str, Any]], *, report_late: bool) -> bool:
        """One person's rows, in order. Stops at the first failure: the rest wait a round."""
        try:
            ok = await self._send_rows(number, rows)
        except Exception as exc:  # last guard: this may run unwatched. No details: they hold text
            log.error("outbox delivery failed: %s", type(exc).__name__)
            ok = False
        finally:
            # Acked rows are in `_acked` by now; the others may be read and sent again.
            self._in_flight.difference_update(row.get("id") for row in rows)
        if not ok and report_late:
            self._late_failure = True
        return ok

    async def _send_rows(self, number: str, rows: list[dict[str, Any]]) -> bool:
        for row in rows:
            trace = Trace("out", str(row.get("kind")))
            if row.get("kind") == "readback":
                trace.on_done.append(self.clock.readback(number))
            with tracing(trace):
                try:
                    await self.send_row(row)
                except (BadMessage, ValueError, KeyError, TypeError) as exc:
                    # This row can never go out as it is. Skip it so the rest are not stuck
                    log.error(
                        "outbox row %s (%s) skipped, cannot be sent: %s",
                        row.get("id"),
                        row.get("kind"),
                        exc,
                    )
                except ChannelError as exc:
                    log.error(
                        "outbox row %s (%s) not sent: %s", row.get("id"), row.get("kind"), exc
                    )
                    return False
                try:
                    await self.gate.ack([int(row["id"])])
                except GateUnavailable as exc:
                    # It may be sent again next round. Buttons are single use, so that is safe.
                    log.warning("outbox row %s not acknowledged: %s", row.get("id"), exc)
                    return False
                self._acked[row.get("id")] = self._now()
        return True

    def _forget_old_acks(self) -> None:
        cutoff = self._now() - RECENT_ACK_SECONDS
        while self._acked and (
            len(self._acked) > RECENT_ACKS or next(iter(self._acked.values())) < cutoff
        ):
            self._acked.popitem(last=False)

    async def drain(self) -> None:
        """Wait for running deliveries and their voice notes. For tests and shutdown."""
        while self._delivering:
            await asyncio.wait(list(self._delivering.values()))
        await self.lanes.drain()

    async def run(self) -> None:
        while True:
            try:
                clean = await self.tick(wait=False)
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
