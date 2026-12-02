"""The message pipeline (TRD section 4). Channel independent.

Order of work for every message, no exceptions:
1. The gate says who the number is (`/internal/member`), on every message. Unknown or removed:
   dropped. Gate down: dropped and logged. A repeated message ID: dropped (the bot's own SQLite).
   Invited (row 3): any message only asks the gate for the Join buttons. Never the model.
2. Button press: straight to the gate. Never the model, never queued behind anything. The gate
   checks the member, role and mandate again itself.
3. "language" / "ಭಾಷೆ", "voice" / "ಧ್ವನಿ", "connect AI" or "disconnect AI" from anyone, and
   "forget" / "ಮರೆತುಬಿಡಿ" from an asker: the gate shows the buttons. Never the model,
   and the word itself changes nothing. A new agent key comes back once in the press answer
   and is sent as text.
4. Approver's text or contact card: "log", else the gate's command step ("add", a contact,
   the label for a pending add, "remove"), else a fixed reply. Never the model.
5. Asker's voice: speech-to-text in the member's language, delete audio, send "I heard: ...",
   then route to settings words or the model. Over 60 s gets a fixed reply.
6. Asker's text: the model, in the asker's own language, one message at a time per person, in
   arrival order.
7. "Same as last time" from an asker (typed or heard, PRD v1.5 s. 7): the gate finds their last
   paid order and searches it again. The whole message was the phrase and every item is back:
   the gate orders it, no model. Otherwise (an item missing, or more words such as "but no
   sugar") the model gets the gate's answer as a note with the asker's full text.
8. "Where is my order" from an asker (typed or heard, PRD v1.5 s. 9C): the gate reads the store
   and answers through its outbox. Never the model.
9. After delivery (PRD v1.5 s. 9D): "problem" / "ಸಮಸ್ಯೆ" is an ask word (askers only). While a
   problem report waits (the gate's member lookup says `problem_open`), the asker's voice note
   is transcribed and goes to the gate as the report's note, never the model. A photo from an
   asker goes to the gate as a random token; the photo's reference stays in this process
   (`photos.py`) until the outbox forwards it with the report. No open report: a fixed reply.

Sending (PRD v1.5 s. 11D): every reply goes text first, in that person's lane (`lanes.py`).
A voice-on asker's voice note is made and sent after it in the background, so the person can tap
at once and nobody else waits for it. One line of step timings per message (`timing.py`).

No number is kept here. Who is who lives only in the gate's members table.

The channel's signature check happens before this (see `app.py`).
"""

import asyncio
import logging
import time
from typing import Protocol

from ordr import metrics
from ordr.bot import texts
from ordr.bot.channel import AudioTooLarge, ChannelError, needs_list
from ordr.bot.gate_client import GateApi, GateUnavailable
from ordr.bot.lanes import Lanes, lanes_for, showing
from ordr.bot.llm import Routed, reorder_note
from ordr.bot.photos import PhotoShelf
from ordr.bot.seen import SeenStore
from ordr.bot.settings import safe_home_url
from ordr.bot.speech import (
    MAX_AUDIO_BYTES,
    MAX_AUDIO_SECONDS,
    SpeechError,
    Transcriber,
    ogg_opus_duration,
)
from ordr.bot.timing import (
    OrderClock,
    Trace,
    clock_for,
    count_model_rounds,
    current,
    timed,
    tracing,
)
from ordr.bot.tts import Speaker, spoken_text
from ordr.contracts import Action, Button, Channel, Incoming

log = logging.getLogger("ordr.bot.pipeline")

LOG_TEXT_MAX = 3800  # Telegram allows 4096 per message. We send the newest part
MAX_TRANSCRIPT_CHARS = 2000
STALE_CODES = frozenset({"not_found", "not_current"})


class Replier(Protocol):
    """The model side. Returns text to send to the parent, or None if the gate already spoke."""

    async def reply(
        self, number: str, text: str, lang: str | None = None, note: str | None = None
    ) -> str | None: ...

    def track(self, number: str, mandate_id: str) -> None:
        """Follow an order the gate made without the model, so later messages can change it."""

    def answered(self, number: str) -> None:
        """The asker tapped an option: that question does not count as an unclear round."""


class Pipeline:
    def __init__(
        self,
        *,
        seen: SeenStore,
        gate: GateApi,
        channel: Channel,
        llm: Replier,
        stt: Transcriber | None = None,
        tts: Speaker | None = None,
        clock: OrderClock | None = None,
        lanes: Lanes | None = None,
        photos: PhotoShelf | None = None,
        home_page_url: str = "",
    ) -> None:
        self.seen = seen
        self.photos = photos if photos is not None else PhotoShelf()
        self.home_page_url = safe_home_url(home_page_url)
        self.gate = gate
        self.channel = channel
        self.llm = llm
        self.stt = stt
        self.tts = tts
        self.clock = clock or clock_for(channel)
        self.lanes = lanes or lanes_for(channel)
        self._locks: dict[str, asyncio.Lock] = {}
        count_model_rounds(llm)

    # ----- entry ------------------------------------------------------------------------

    async def drain(self) -> None:
        """Wait for voice notes still being made or sent. For tests."""
        await self.lanes.drain()

    async def handle(self, incoming: Incoming) -> None:
        """Handle one verified message. Never raises. Logs one timing line (no text).
        Records one metrics event: kind, time taken, failed or not, and a hashed number."""
        kind = _in_kind(incoming)
        start = time.perf_counter()
        status = 200
        try:
            with tracing(Trace("in", kind)):
                await self._handle(incoming)
        except Exception as exc:  # one bad message must not stop the bot. No details: PII
            status = 500
            log.error("message handling failed: %s", type(exc).__name__)
        finally:
            number = (incoming.number or "").strip()
            metrics.record(
                service="bot",
                method="MSG",
                route=kind,
                detail=incoming.action.value if incoming.action is not None else "",
                status=status,
                ms=(time.perf_counter() - start) * 1000.0,
                actor=metrics.actor_key("chat", number) if number else None,
                kind="message",
            )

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
            await self._press(
                inc, number, _lang(member), _speak(member), member.get("status", "active")
            )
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
            if kind in texts.ASKER_ONLY and member["role"] == "kid":
                kind = None  # no item memory for the approver: the fixed reply
            if member.get("status") == "invited":  # only the Join buttons, whatever they sent
                await self._ask(number, "join", _lang(member))
                return
            await self._maybe_pin_help(number, _lang(member))
            if texts.is_help(inc.text):
                await self._help(number, member["role"], _lang(member), _speak(member))
            elif texts.is_share(inc.text):
                await self._share(number, member["role"], _lang(member), _speak(member))
            elif kind is not None:
                await self._ask(number, kind, _lang(member), _speak(member))
            elif member["role"] == "kid":
                await self._kid_message(inc, number, _lang(member), _speak(member))
            else:
                await self._parent_message(
                    inc,
                    number,
                    _lang(member),
                    _speak(member),
                    problem_open=member.get("problem_open") is True,
                )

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

    async def _press(
        self, inc: Incoming, number: str, lang: str, speak: bool = False, status: str = "active"
    ) -> None:
        if not inc.ref:
            return
        try:
            result = await self.gate.act(
                number, inc.message_id, inc.action.value, inc.ref, inc.option
            )
        except GateUnavailable:
            await self._say(number, texts.pick(texts.GATE_DOWN, lang), lang=lang, speak=speak)
            return
        code = result.get("code") if isinstance(result, dict) else None
        once = result.get("show_once") if isinstance(result, dict) else None
        if isinstance(once, str) and once:
            # A new agent key, written by the gate. Sent once, as text only: never spoken,
            # never logged, never kept here. If it is lost, the asker asks for a new key.
            await self._say(number, once)
        if isinstance(result, dict) and result.get("ok"):
            if inc.action is Action.PICK:
                sentence = result.get("sentence")
                if isinstance(sentence, str) and sentence.strip():
                    async with self._locks.setdefault(number, asyncio.Lock()):
                        self.llm.answered(number)
                        await self._model(number, sentence, lang, speak=speak)
            elif inc.action is Action.ADD_MORE:
                if code == "add_open":  # the next message is a change to this order
                    self.llm.adding(number, inc.ref)
            elif inc.action is Action.CHANGE:
                if code == "changing":  # back to the read-back: speech changes this order
                    self.llm.adding(number, inc.ref)
            elif inc.action is Action.SAY_AGAIN:
                if code == "say_again":
                    async with self._locks.setdefault(number, asyncio.Lock()):
                        await self._say(
                            number, texts.pick(texts.SAY_IT_AGAIN, lang), lang=lang, speak=speak
                        )
            elif inc.action is Action.DECLINE_JOIN and code == "declined":
                await self._say(number, texts.JOIN_DECLINED)
            elif inc.action is Action.NUDGE_YES:
                mandate_id = result.get("mandate_id")
                if isinstance(mandate_id, str) and mandate_id:
                    self.llm.track(number, mandate_id)
            elif inc.action is Action.NUDGE_ADD:
                mandate_id = result.get("mandate_id")
                if isinstance(mandate_id, str) and mandate_id:
                    self.llm.adding(number, mandate_id)
            return  # otherwise the gate writes what comes next into its outbox
        if inc.action in (Action.PICK, Action.SHOW_MORE, Action.SAY_AGAIN) and code in (
            "expired",
            "not_current",
            "not_found",
        ):
            return
        if code in STALE_CODES:
            if inc.action in (Action.JOIN, Action.DECLINE_JOIN) and code == "not_current":
                reply = (
                    texts.JOIN_STALE
                    if status == "invited"
                    else texts.pick(texts.ALREADY_JOINED, lang)
                )
                await self._say(number, reply, lang=lang, speak=speak)
            else:
                await self._say(
                    number, texts.pick(texts.BUTTON_STALE, lang), lang=lang, speak=speak
                )
        elif code == "error":
            await self._say(number, texts.pick(texts.PRESS_FAILED, lang), lang=lang, speak=speak)
        # Any other refusal (blocked, expired, ...) already has its own message from the gate.

    # ----- settings words ---------------------------------------------------------------

    async def _ask(self, number: str, kind: str, lang: str, speak: bool = False) -> None:
        """The gate writes the buttons into its outbox. Nothing else happens here, except for a
        problem word before delivery: that is answered with the order's tracking."""
        try:
            result = await self.gate.ask(number, kind)
        except GateUnavailable:
            await self._say(number, texts.pick(texts.GATE_DOWN, lang), lang=lang, speak=speak)
            return
        if kind == "problem" and isinstance(result, dict) and result.get("code") == "on_the_way":
            await self._where(number, lang, speak=speak)

    # ----- the kid ----------------------------------------------------------------------

    async def _kid_message(
        self, inc: Incoming, number: str, lang: str, speak: bool = False
    ) -> None:
        text = inc.text
        if (inc.audio is not None or inc.audio_id is not None) and self.stt is not None:
            transcript = await self._transcribe(inc, number, lang, speak=speak)
            if transcript is None:
                return
            await self._say(number, texts.pick(texts.I_HEARD, lang).format(transcript=transcript))
            if texts.is_help(transcript):
                await self._help(number, "kid", lang, speak)
                return
            if texts.is_share(transcript):
                await self._share(number, "kid", lang, speak)
                return
            kind = texts.ask_kind(transcript)
            if kind is not None and kind not in texts.ASKER_ONLY:
                await self._ask(number, kind, lang, speak=speak)
                return
            text = transcript
        if inc.contact is not None or (
            text is not None and text.strip() and text.strip().lower() != "log"
        ):
            try:
                result = await self.gate.command(number, text=text, contact=inc.contact)
            except GateUnavailable:
                await self._say(number, texts.pick(texts.GATE_DOWN, lang), lang=lang, speak=speak)
                return
            if not isinstance(result, dict) or result.get("code") == "not_command":
                await self._say(number, texts.pick(texts.KID_TEXT, lang), lang=lang, speak=speak)
            return  # anything else: the gate's outbox replies
        if text is not None and text.strip().lower() == "log":
            try:
                log_text = await self.gate.log(number)
            except GateUnavailable:
                await self._say(number, texts.pick(texts.GATE_DOWN, lang), lang=lang, speak=speak)
                return
            await self._say(number, _newest(log_text))
            return
        await self._say(number, texts.pick(texts.KID_TEXT, lang), lang=lang, speak=speak)

    # ----- the parent -------------------------------------------------------------------

    async def _has_prepared(self, number: str) -> bool:
        fn = getattr(self.gate, "has_prepared", None)
        if fn is None:
            return False
        try:
            return bool(await fn(number))
        except GateUnavailable:
            return False

    async def _parent_message(
        self,
        inc: Incoming,
        number: str,
        lang: str,
        speak: bool = False,
        *,
        problem_open: bool = False,
    ) -> None:
        if inc.photo_id is not None:
            await self._photo(inc.photo_id, number, lang, speak=speak)
            return
        if inc.audio is not None or inc.audio_id is not None:
            text = await self._transcribe(inc, number, lang, speak=speak)
            if text is None:
                return
            await self._say(number, texts.pick(texts.I_HEARD, lang).format(transcript=text))
            if problem_open and await self._problem_note(number, text):
                return  # the gate sent the report with these words, and tells the asker
            kind = texts.ask_kind(text)
            if kind is not None:
                await self._ask(number, kind, lang, speak=speak)
                return
            if texts.is_help(text):
                await self._help(number, "parent", lang, speak)
                return
            if texts.is_share(text):
                await self._share(number, "parent", lang, speak)
                return
        else:
            text = (inc.text or "").strip()
            if not text:
                return
            if texts.is_bare_confirm(text) and await self._has_prepared(number):
                await self._say(
                    number, texts.pick(texts.TAP_CONFIRM_HINT, lang), lang=lang, speak=speak
                )
                return
        if texts.is_greeting(text):
            await self._say(number, texts.pick(texts.WELCOME_ASKER, lang), lang=lang, speak=speak)
            return
        if texts.is_track(text):
            await self._where(number, lang, speak=speak)
            return
        trace = current()
        if trace is not None:  # the order's clock starts when the message came in
            self.clock.start(number, "voice" if inc.audio_id or inc.audio else "text", trace.start)
        how = texts.reorder_kind(text)
        if how is not None:
            await self._reorder(number, text, lang, exact=how == "exact", speak=speak)
            return
        await self._model(number, text, lang, speak=speak)

    async def _model(
        self, number: str, text: str, lang: str, note: str | None = None, speak: bool = False
    ) -> None:
        try:
            async with showing(self.channel, number, "typing"):
                with timed("model"):
                    answer = await self.llm.reply(number, text, lang, note)
        except Exception as exc:  # the model side should not raise. If it does: fixed text
            log.error("model step failed: %s", type(exc).__name__)
            answer = texts.pick(texts.TRY_AGAIN, lang)
        if isinstance(answer, Routed):
            await self._route(number, answer.kind, lang, speak)
            return
        if answer:
            await self._say(number, answer, lang=lang, speak=speak)

    async def _route(self, number: str, kind: str, lang: str, speak: bool) -> None:
        """The model said what a non-order message is about (PRD v1.5 s. 9E). Code answers:
        the gate for status, problem and settings, fixed text for help. Nothing is ordered."""
        if kind == "where_is_order":
            await self._where(number, lang, speak=speak)
        elif kind == "problem_after_delivery":
            await self._ask(number, "problem", lang, speak=speak)
        elif kind == "help":
            await self._help(number, "parent", lang, speak)
        elif kind == "my_settings":
            await self._ask(number, "settings", lang, speak=speak)
        elif kind == "language":
            await self._ask(number, "lang", lang, speak=speak)
        elif kind == "voice":
            await self._ask(number, "voice", lang, speak=speak)
        elif kind == "urgent":
            await self._ask(number, "urgent", lang, speak=speak)
        elif kind == "share":
            await self._share(number, "parent", lang, speak)
        elif kind == "daily":
            await self._ask(number, "daily", lang, speak=speak)

    async def _help(self, number: str, role: str, lang: str, speak: bool) -> None:
        """Every command for this role, code-written. Spoken too when voice is on."""
        table = texts.HELP_APPROVER if role == "kid" else texts.HELP_ASKER
        await self._say(number, texts.pick(table, lang), lang=lang, speak=speak)

    async def _share(self, number: str, role: str, lang: str, speak: bool) -> None:
        """Home page link to share Ordr, code-written. No rewards (PRD v1.5 s. 9E)."""
        await self._say(
            number,
            texts.share_text(lang, self.home_page_url),
            lang=lang,
            speak=speak,
        )

    async def _reorder(
        self, number: str, text: str, lang: str, *, exact: bool, speak: bool = False
    ) -> None:
        """ "Same as last time". The gate looks up and searches the last paid order itself."""
        try:
            result = await self.gate.reorder(number, prepare=exact)
        except GateUnavailable:
            await self._say(number, texts.pick(texts.GATE_DOWN, lang), lang=lang, speak=speak)
            return
        code = result.get("code")
        if result.get("ok") and code == "ask":
            note = reorder_note(result.get("items"), result.get("missing"))
            await self._model(number, text, lang, note, speak=speak)
            return
        if result.get("ok"):
            # The gate speaks: the read-back, "in line", "waiting", or "no paid order yet".
            mandate_id = result.get("mandate_id")
            if isinstance(mandate_id, str) and mandate_id:
                self.llm.track(number, mandate_id)
            return
        await self._say(number, texts.prepare_failed(code, lang), lang=lang, speak=speak)

    async def _problem_note(self, number: str, text: str) -> bool:
        """The voice note's words for the waiting problem report. True if the gate sent the
        report; False (no report waits any more, or the gate is down) means: route as usual."""
        try:
            result = await self.gate.problem_note(number, text=text)
        except GateUnavailable:
            return False
        return result.get("code") == "sent"

    async def _photo(self, photo_id: str, number: str, lang: str, speak: bool = False) -> None:
        """An asker's photo: for the waiting problem report, or a fixed reply. The reference
        stays here under a token; the gate gets only the token."""
        token = self.photos.put(photo_id)
        try:
            result = await self.gate.problem_note(number, photo=token)
        except GateUnavailable:
            self.photos.drop(token)
            await self._say(number, texts.pick(texts.GATE_DOWN, lang), lang=lang, speak=speak)
            return
        if result.get("code") != "sent":
            self.photos.drop(token)
            await self._say(number, texts.pick(texts.PHOTO_NOT_NOW, lang), lang=lang, speak=speak)

    async def _where(self, number: str, lang: str, speak: bool = False) -> None:
        """ "Where is my order". The gate writes the answer into its outbox, from store data."""
        try:
            result = await self.gate.where(number)
        except GateUnavailable:
            await self._say(number, texts.pick(texts.GATE_DOWN, lang), lang=lang, speak=speak)
            return
        if not result.get("ok"):
            await self._say(number, texts.pick(texts.TRY_AGAIN, lang), lang=lang, speak=speak)

    async def _transcribe(
        self, inc: Incoming, number: str, lang: str, speak: bool = False
    ) -> str | None:
        if self.stt is None:
            await self._say(number, texts.pick(texts.VOICE_SOON, lang), lang=lang, speak=speak)
            return None
        if inc.audio_duration is not None and inc.audio_duration > MAX_AUDIO_SECONDS:
            await self._say(number, texts.pick(texts.VOICE_TOO_LONG, lang), lang=lang, speak=speak)
            return None
        audio_bytes = b""
        audio_type = inc.audio_type or "audio/ogg"
        if inc.audio:
            audio_bytes = inc.audio
        elif inc.audio_id:
            try:
                with timed("download"):
                    audio_bytes, dl_type = await self.channel.download_audio(inc.audio_id)
                audio_type = dl_type or audio_type
            except AudioTooLarge:
                await self._say(
                    number, texts.pick(texts.VOICE_TOO_LONG, lang), lang=lang, speak=speak
                )
                return None
            except ChannelError as exc:
                log.error("audio download failed: %s", exc)
                await self._say(number, texts.pick(texts.TRY_AGAIN, lang), lang=lang, speak=speak)
                return None
        else:
            await self._say(number, texts.pick(texts.VOICE_FAILED, lang), lang=lang, speak=speak)
            return None

        if len(audio_bytes) > MAX_AUDIO_BYTES:
            await self._say(number, texts.pick(texts.VOICE_TOO_LONG, lang), lang=lang, speak=speak)
            return None
        duration = ogg_opus_duration(audio_bytes)
        if duration is not None and duration > MAX_AUDIO_SECONDS:
            await self._say(number, texts.pick(texts.VOICE_TOO_LONG, lang), lang=lang, speak=speak)
            return None

        try:
            with timed("stt"):
                transcript = await self.stt.transcribe(audio_bytes, audio_type, lang)
        except SpeechError as exc:
            log.warning("speech-to-text failed: %s", type(exc).__name__)
            await self._say(number, texts.pick(texts.TRY_AGAIN, lang), lang=lang, speak=speak)
            return None
        except Exception as exc:
            log.error("speech-to-text failed: %s", type(exc).__name__)
            await self._say(number, texts.pick(texts.TRY_AGAIN, lang), lang=lang, speak=speak)
            return None
        finally:
            audio_bytes = b""

        transcript = transcript.strip()
        if not transcript:
            await self._say(number, texts.pick(texts.VOICE_FAILED, lang), lang=lang, speak=speak)
            return None
        if len(transcript) > MAX_TRANSCRIPT_CHARS:
            transcript = transcript[:MAX_TRANSCRIPT_CHARS].rstrip()
        return transcript

    # ----- sending ----------------------------------------------------------------------

    async def _maybe_pin_help(self, number: str, lang: str) -> None:
        """Pin a one-time help tip on channels that support pinning (Telegram)."""
        pin = getattr(self.channel, "pin_text", None)
        if not callable(pin) or not self.seen.claim_pin(number):
            return
        try:
            await pin(number, texts.pick(texts.PIN_HELP, lang))
        except ChannelError as exc:
            log.warning("pin help failed: %s", exc)

    async def _say(
        self,
        number: str,
        text: str,
        buttons: list[Button] | None = None,
        *,
        lang: str = "en",
        speak: bool = False,
    ) -> None:
        """Text first, in this person's lane. A voice note follows in the background."""
        spoken = spoken_text(text, buttons, lang) if speak and self.tts is not None else None
        try:
            await self.lanes.deliver(
                self.channel,
                number,
                lambda: self._send(number, text, buttons, lang),
                tts=self.tts,
                spoken=spoken,
                lang=lang,
            )
        except ChannelError as exc:
            log.error("reply not sent: %s", exc)

    async def _send(self, number: str, text: str, buttons: list[Button] | None, lang: str) -> None:
        if buttons and needs_list(buttons):
            await self.channel.send_list(
                number, text, buttons, list_button=texts.pick(texts.LIST_BUTTON, lang)
            )
        elif buttons:
            await self.channel.send_buttons(number, text, buttons)
        else:
            await self.channel.send_text(number, text)


def _in_kind(inc: Incoming) -> str:
    """What came in, for the timing line. A fixed word, never content."""
    if inc.action is not None:
        return "press"
    if inc.photo_id is not None:
        return "photo"
    if inc.audio_id or inc.audio is not None:
        return "voice"
    if inc.contact is not None:
        return "contact"
    return "text"


def _lang(member: dict) -> str:
    lang = member.get("lang")
    return lang if lang in texts.LANGS else "en"


def _speak(member: dict) -> bool:
    return bool(member.get("voice"))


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
