"""The message pipeline (TRD section 4). Channel independent.

Order of work for every message, no exceptions:
1. The gate says who the number is (`/internal/member`), on every message. Unknown or removed:
   dropped. Gate down: dropped and logged. A repeated message ID: dropped (the bot's own SQLite).
   Invited (row 3): any message only asks the gate for the Join buttons. Never the model.
2. Button press: straight to the gate. Never the model, never queued behind anything. The gate
   checks the member, role and mandate again itself.
3. "language" / "ಭಾಷೆ" or "voice" / "ಧ್ವನಿ", from anyone, and "forget" / "ಮರೆತುಬಿಡಿ" from an
   asker: the gate shows the buttons. Never the model, and the word itself changes nothing.
4. Approver's text or contact card: "log", else the gate's command step ("add", a contact,
   the label for a pending add, "remove"), else a fixed reply. Never the model.
5. Asker's voice: a fixed reply for now.
6. Asker's text: the model, in the asker's own language, one message at a time per person, in
   arrival order.

No number is kept here. Who is who lives only in the gate's members table.

The channel's signature check happens before this (see `app.py`).
"""

import asyncio
import logging
from typing import Protocol

from ordr.bot import texts
from ordr.bot.channel import MAX_BUTTONS, ChannelError
from ordr.bot.gate_client import GateApi, GateUnavailable
from ordr.bot.llm import Reply
from ordr.bot.seen import SeenStore
from ordr.contracts import Action, Button, Channel, Incoming

log = logging.getLogger("ordr.bot.pipeline")

LOG_TEXT_MAX = 3800  # Telegram allows 4096 per message. We send the newest part
STALE_CODES = frozenset({"not_found", "not_current"})


class Replier(Protocol):
    """The model side. Returns text to send to the parent, or None if the gate already spoke."""

    async def reply(self, number: str, text: str, lang: str | None = None) -> str | None: ...


class Pipeline:
    def __init__(
        self,
        *,
        seen: SeenStore,
        gate: GateApi,
        channel: Channel,
        llm: Replier,
    ) -> None:
        self.seen = seen
        self.gate = gate
        self.channel = channel
        self.llm = llm
        self._locks: dict[str, asyncio.Lock] = {}

    # ----- entry ------------------------------------------------------------------------

    async def handle(self, incoming: Incoming) -> None:
        """Handle one verified message. Never raises."""
        try:
            await self._handle(incoming)
        except Exception as exc:  # one bad message must not stop the bot. No details: PII
            log.error("message handling failed: %s", type(exc).__name__)

    async def _handle(self, inc: Incoming) -> None:
        number = (inc.number or "").strip()
        if not number:
            return
        if inc.action is not None:  # a press never waits behind a model turn
            member = await self._member(number)
            if member is None:
                return
            if not inc.message_id or not self.seen.claim(inc.message_id):
                return  # a repeat
            await self._press(inc, number, _lang(member))
            return
        # Everything else keeps order per person. The lock is taken before the lookup awaits.
        # asyncio locks wake waiters first come, first served, so arrival order is kept.
        async with self._locks.setdefault(number, asyncio.Lock()):
            member = await self._member(number)
            if member is None:
                return
            if not inc.message_id or not self.seen.claim(inc.message_id):
                return  # a repeat
            kind = texts.ask_kind(inc.text)
            if kind == "forget" and member["role"] == "kid":
                kind = None  # the approver has no item memory: their normal fixed reply
            if member.get("status") == "invited":  # only the Join buttons, whatever they sent
                await self._ask(number, "join", _lang(member))
            elif kind is not None:
                await self._ask(number, kind, _lang(member))
            elif member["role"] == "kid":
                await self._kid_message(inc, number, _lang(member))
            else:
                await self._parent_message(inc, number, _lang(member))

    async def _member(self, number: str) -> dict | None:
        """The gate's answer for this number now. None for a stranger, a removed member, or no
        answer from the gate (logged, nothing sent: we do not know who it is)."""
        try:
            member = await self.gate.member(number)
        except GateUnavailable:
            log.error("member lookup failed; message dropped")
            return None
        if member is None or member.get("role") not in ("parent", "kid"):
            return None
        if member.get("status", "active") not in ("active", "invited"):
            return None
        return member

    # ----- presses ----------------------------------------------------------------------

    async def _press(self, inc: Incoming, number: str, lang: str) -> None:
        if not inc.ref:
            return
        try:
            result = await self.gate.act(
                number, inc.message_id, inc.action.value, inc.ref, inc.option
            )
        except GateUnavailable:
            await self._say(number, texts.pick(texts.GATE_DOWN, lang))
            return
        code = result.get("code") if isinstance(result, dict) else None
        if isinstance(result, dict) and result.get("ok"):
            if inc.action is Action.PICK:
                sentence = result.get("sentence")
                if not isinstance(sentence, str) or not sentence.strip():
                    name = result.get("name")
                    pack = result.get("pack")
                    sku_id = result.get("sku_id")
                    if all(isinstance(v, str) and v for v in (name, pack, sku_id)):
                        sentence = f"The asker chose: {name}, {pack}, sku {sku_id}."
                if isinstance(sentence, str) and sentence.strip():
                    async with self._locks.setdefault(number, asyncio.Lock()):
                        await self._ask_model(number, sentence, lang)
            elif inc.action is Action.SAY_AGAIN:
                async with self._locks.setdefault(number, asyncio.Lock()):
                    reset = getattr(self.llm, "reset", None)
                    if callable(reset):
                        reset(number)
                    if code == "say_again":
                        await self._say(number, texts.pick(texts.SAY_ORDER_AGAIN, lang), lang=lang)
            return  # otherwise the gate writes what comes next into its outbox
        if code in STALE_CODES:
            await self._say(number, texts.pick(texts.BUTTON_STALE, lang))
        elif code == "error":
            await self._say(number, texts.pick(texts.PRESS_FAILED, lang))
        # Any other refusal (blocked, expired, ...) already has its own message from the gate.

    # ----- settings words ---------------------------------------------------------------

    async def _ask(self, number: str, kind: str, lang: str) -> None:
        """The gate writes the buttons into its outbox. Nothing else happens here."""
        try:
            await self.gate.ask(number, kind)
        except GateUnavailable:
            await self._say(number, texts.pick(texts.GATE_DOWN, lang))

    # ----- the kid ----------------------------------------------------------------------

    async def _kid_message(self, inc: Incoming, number: str, lang: str) -> None:
        if inc.contact is not None or (
            inc.text is not None and inc.text.strip() and inc.text.strip().lower() != "log"
        ):
            try:
                result = await self.gate.command(number, text=inc.text, contact=inc.contact)
            except GateUnavailable:
                await self._say(number, texts.pick(texts.GATE_DOWN, lang))
                return
            if not isinstance(result, dict) or result.get("code") == "not_command":
                await self._say(number, texts.pick(texts.KID_TEXT, lang))
            return  # anything else: the gate's outbox replies
        if inc.text is not None and inc.text.strip().lower() == "log":
            try:
                text = await self.gate.log(number)
            except GateUnavailable:
                await self._say(number, texts.pick(texts.GATE_DOWN, lang))
                return
            await self._say(number, _newest(text))
            return
        await self._say(number, texts.pick(texts.KID_TEXT, lang))

    # ----- the parent -------------------------------------------------------------------

    async def _parent_message(self, inc: Incoming, number: str, lang: str) -> None:
        if inc.audio is not None:
            await self._say(number, texts.pick(texts.VOICE_SOON, lang), lang=lang)
            return
        text = (inc.text or "").strip()
        if not text:
            return
        await self._ask_model(number, text, lang)

    async def _ask_model(self, number: str, text: str, lang: str) -> None:
        try:
            respond = getattr(self.llm, "respond", None)
            if callable(respond):
                reply = await respond(number, text, lang)
            else:
                reply = Reply(await self.llm.reply(number, text, lang))
        except Exception as exc:  # the model side should not raise. If it does: fixed text
            log.error("model step failed: %s", type(exc).__name__)
            reply = Reply(texts.pick(texts.TRY_AGAIN, lang))
        if reply.text:
            await self._say(number, reply.text, reply.buttons, lang=lang)

    # ----- sending ----------------------------------------------------------------------

    async def _say(
        self,
        number: str,
        text: str,
        buttons: list[Button] | None = None,
        *,
        lang: str = "en",
    ) -> None:
        try:
            if buttons and len(buttons) > MAX_BUTTONS:
                await self.channel.send_list(
                    number, text, buttons, list_button=texts.pick(texts.LIST_BUTTON, lang)
                )
            elif buttons:
                await self.channel.send_buttons(number, text, buttons)
            else:
                await self.channel.send_text(number, text)
        except ChannelError as exc:
            log.error("reply not sent: %s", exc)


def _lang(member: dict) -> str:
    lang = member.get("lang")
    return lang if lang in texts.LANGS else "en"


def _newest(text: str) -> str:
    """The end of a long log. Whole lines only, so no half line is shown."""
    if len(text) <= LOG_TEXT_MAX:
        return text
    lines = text.splitlines()
    kept: list[str] = []
    size = 0
    for line in reversed(lines[1:]):
        if size + len(line) + 1 > LOG_TEXT_MAX - 60:
            break
        kept.append(line)
        size += len(line) + 1
    kept.reverse()
    return "\n".join([lines[0] if lines else "", "(older entries left out)", *kept])
