"""Telegram adapter: long polling with getUpdates. No public URL. For testing and as the backup.

The chat id is the "number". Private chats only. Buttons are inline buttons whose callback_data
is `action:ref` or `pick:ref:n` (64 bytes at most). Every callback is answered.

The bot token is part of every Telegram URL. So no URL, and no exception text from the HTTP
library, is ever logged or put in an error message here.
"""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from ordr.bot.channel import (
    TELEGRAM_DATA_BYTES,
    AudioTooLarge,
    BadMessage,
    ChannelError,
    check_buttons,
    check_list_buttons,
    decode_button,
    encode_button,
)
from ordr.bot.speech import MAX_AUDIO_BYTES
from ordr.bot.tts import MAX_VOICE_BYTES
from ordr.contracts import Button, Incoming

log = logging.getLogger("ordr.bot.telegram")

API = "https://api.telegram.org"
POLL_SECONDS = 30
SEND_TIMEOUT = 15.0
MAX_TEXT = 4096
ALLOWED_UPDATES = ["message", "callback_query"]
CHAT_ACTIONS = frozenset({"typing", "record_voice"})
ACTION_TIMEOUT = 5.0


class Telegram:
    def __init__(self, token: str, client: httpx.AsyncClient | None = None) -> None:
        clean = token.strip()
        self._base = f"{API}/bot{clean}"
        self._file_base = f"{API}/file/bot{clean}"
        self._client = client or httpx.AsyncClient()
        self._tasks: set[asyncio.Task] = set()

    # ----- the Bot API ------------------------------------------------------------------

    async def _call(self, method: str, payload: dict[str, Any], timeout: float) -> Any:
        try:
            response = await self._client.post(
                f"{self._base}/{method}", json=payload, timeout=timeout
            )
        except httpx.HTTPError as exc:
            raise ChannelError(f"telegram {method} failed: {type(exc).__name__}") from None
        try:
            body = response.json()
        except ValueError:
            body = {}
        if response.status_code != 200 or not body.get("ok"):
            status = response.status_code
            if status == 400:
                # Bad Request: this message (text, buttons, ids) is wrong. 403 (the person
                # blocked the bot) is about the person and stays held below.
                raise BadMessage(f"telegram {method} answered {status}")
            permanent = 400 <= status < 500 and status not in (408, 429)
            raise ChannelError(f"telegram {method} answered {status}", permanent=permanent)
        return body.get("result")

    async def send_text(self, number: str, text: str) -> None:
        if not text or len(text) > MAX_TEXT:
            raise BadMessage("telegram text is empty or over 4096 characters")
        await self._call("sendMessage", {"chat_id": _chat_id(number), "text": text}, SEND_TIMEOUT)

    async def pin_text(self, number: str, text: str) -> None:
        """Send a short tip message and pin it quietly in the chat. Pin failures are logged."""
        if not text or len(text) > MAX_TEXT:
            raise BadMessage("telegram text is empty or over 4096 characters")
        chat_id = _chat_id(number)
        result = await self._call("sendMessage", {"chat_id": chat_id, "text": text}, SEND_TIMEOUT)
        msg_id = result.get("message_id") if isinstance(result, dict) else None
        if isinstance(msg_id, int):
            try:
                await self._call(
                    "pinChatMessage",
                    {"chat_id": chat_id, "message_id": msg_id, "disable_notification": True},
                    SEND_TIMEOUT,
                )
            except ChannelError as exc:
                log.warning("telegram pinChatMessage failed: %s", exc)

    async def send_buttons(self, number: str, text: str, buttons: list[Button]) -> None:
        if not text or len(text) > MAX_TEXT:
            raise BadMessage("telegram text is empty or over 4096 characters")
        check_buttons(buttons, id_bytes=TELEGRAM_DATA_BYTES)
        keyboard = [
            [{"text": button.label, "callback_data": encode_button(button)} for button in buttons]
        ]
        await self._call(
            "sendMessage",
            {
                "chat_id": _chat_id(number),
                "text": text,
                "reply_markup": {"inline_keyboard": keyboard},
            },
            SEND_TIMEOUT,
        )

    async def send_web_app_link(self, number: str, text: str, label: str, url: str) -> None:
        """The text with one Mini App button that opens `url` inside Telegram.

        The button has no callback_data, so pressing it sends us nothing: it can never be a
        press, never reach the gate, never confirm, approve or pay (rule 2). Telegram needs https.
        """
        if not text or len(text) > MAX_TEXT:
            raise BadMessage("telegram text is empty or over 4096 characters")
        if not url.lower().startswith("https://") or any(c.isspace() for c in url):
            raise BadMessage("a Mini App link must be https")
        if not label:
            raise BadMessage("a Mini App button needs a label")
        keyboard = [[{"text": label, "web_app": {"url": url}}]]
        await self._call(
            "sendMessage",
            {
                "chat_id": _chat_id(number),
                "text": text,
                "reply_markup": {"inline_keyboard": keyboard},
            },
            SEND_TIMEOUT,
        )

    async def send_buttons_with_link(
        self, number: str, text: str, buttons: list[Button], label: str, url: str
    ) -> None:
        """The text, its buttons, and one Mini App button under them that opens `url` (a
        problem report's Report to store, PRD v1.5 s. 9D). The link button has no
        callback_data: pressing it sends us nothing, so it can never be a press (rule 2)."""
        if not text or len(text) > MAX_TEXT:
            raise BadMessage("telegram text is empty or over 4096 characters")
        check_buttons(buttons, id_bytes=TELEGRAM_DATA_BYTES)
        if not url.lower().startswith("https://") or any(c.isspace() for c in url):
            raise BadMessage("a Mini App link must be https")
        if not label:
            raise BadMessage("a Mini App button needs a label")
        keyboard = [
            [{"text": button.label, "callback_data": encode_button(button)} for button in buttons],
            [{"text": label, "web_app": {"url": url}}],
        ]
        await self._call(
            "sendMessage",
            {
                "chat_id": _chat_id(number),
                "text": text,
                "reply_markup": {"inline_keyboard": keyboard},
            },
            SEND_TIMEOUT,
        )

    async def forward_photo(self, number: str, photo_id: str) -> None:
        """A problem report's photo, by the file_id Telegram gave us (PRD v1.5 s. 9D). Telegram
        sends the same file again: we never download or keep it."""
        if not photo_id or len(photo_id) > 256 or not photo_id.isascii():
            raise BadMessage("invalid photo id")
        await self._call(
            "sendPhoto", {"chat_id": _chat_id(number), "photo": photo_id}, SEND_TIMEOUT
        )

    async def send_chat_action(self, number: str, action: str) -> None:
        """ "typing" or "recording a voice note" under the chat name, for about 5 s or until
        the next message. Only a hint: the caller ignores failures."""
        if action not in CHAT_ACTIONS:
            raise BadMessage("unknown chat action")
        await self._call(
            "sendChatAction", {"chat_id": _chat_id(number), "action": action}, ACTION_TIMEOUT
        )

    async def send_voice(self, number: str, audio: bytes, audio_type: str) -> None:
        if not audio or len(audio) > MAX_VOICE_BYTES:
            raise BadMessage("voice audio is empty or over 5 MB")
        mime = (audio_type or "audio/ogg").split(";", 1)[0].strip().lower() or "audio/ogg"
        try:
            response = await self._client.post(
                f"{self._base}/sendVoice",
                files={"voice": ("voice.ogg", audio, mime)},
                data={"chat_id": str(_chat_id(number))},
                timeout=SEND_TIMEOUT,
            )
        except httpx.HTTPError as exc:
            raise ChannelError(f"telegram sendVoice failed: {type(exc).__name__}") from None
        try:
            body = response.json()
        except ValueError:
            body = {}
        if response.status_code != 200 or not body.get("ok"):
            status = response.status_code
            permanent = 400 <= status < 500 and status not in (408, 429)
            raise ChannelError(f"telegram sendVoice answered {status}", permanent=permanent)

    async def send_list(
        self, number: str, text: str, buttons: list[Button], *, list_button: str = "Choose"
    ) -> None:
        if not text or len(text) > MAX_TEXT:
            raise BadMessage("telegram text is empty or over 4096 characters")
        check_list_buttons(buttons, id_bytes=TELEGRAM_DATA_BYTES, list_button=list_button)
        keyboard = [
            [{"text": button.label, "callback_data": encode_button(button)}] for button in buttons
        ]
        await self._call(
            "sendMessage",
            {
                "chat_id": _chat_id(number),
                "text": text,
                "reply_markup": {"inline_keyboard": keyboard},
            },
            SEND_TIMEOUT,
        )

    async def download_audio(
        self, media_id: str, *, max_bytes: int = MAX_AUDIO_BYTES
    ) -> tuple[bytes, str]:
        """Fetch a voice note from Telegram via getFile, capped at `max_bytes`."""
        if not media_id:
            raise BadMessage("invalid file id")
        result = await self._call("getFile", {"file_id": media_id}, SEND_TIMEOUT)
        file_path = result.get("file_path") if isinstance(result, dict) else None
        if (
            not isinstance(file_path, str)
            or not file_path
            or file_path.startswith("/")
            or ".." in file_path
        ):
            raise ChannelError("telegram getFile returned no file_path")
        file_size = result.get("file_size") if isinstance(result, dict) else None
        if isinstance(file_size, int) and not isinstance(file_size, bool) and file_size > max_bytes:
            raise AudioTooLarge()
        chunks: list[bytes] = []
        size = 0
        try:
            async with self._client.stream(
                "GET", f"{self._file_base}/{file_path}", timeout=SEND_TIMEOUT
            ) as resp:
                if resp.status_code != 200:
                    permanent = 400 <= resp.status_code < 500 and resp.status_code not in (408, 429)
                    raise ChannelError(
                        f"telegram file download answered {resp.status_code}", permanent=permanent
                    )
                async for chunk in resp.aiter_bytes():
                    size += len(chunk)
                    if size > max_bytes:
                        raise AudioTooLarge()
                    chunks.append(chunk)
        except httpx.HTTPError as exc:
            raise ChannelError(f"telegram file download failed: {type(exc).__name__}") from None
        return b"".join(chunks), ""

    async def answer_callback(self, callback_id: str) -> None:
        """Stops the button's spinner. Best effort: a late answer must not stop anything."""
        try:
            await self._call("answerCallbackQuery", {"callback_query_id": callback_id}, 5.0)
        except ChannelError as exc:
            log.warning("callback not answered: %s", exc)

    # ----- the Channel protocol's webhook half: not used with polling -------------------

    def verify(self, headers: dict[str, str], body: bytes) -> bool:
        return False  # Telegram is polled. Nothing is accepted from a webhook

    async def parse(self, body: bytes) -> list[Incoming]:
        """Parse a getUpdates answer (or one update). For tests and tools."""
        try:
            data = json.loads(body)
        except ValueError:
            return []
        updates = data.get("result", data) if isinstance(data, dict) else data
        if isinstance(updates, dict):
            updates = [updates]
        out: list[Incoming] = []
        for update in updates if isinstance(updates, list) else []:
            out.extend(self.parse_update(update))
        return out

    # ----- incoming ---------------------------------------------------------------------

    def parse_update(self, update: Any) -> list[Incoming]:
        """One update to zero or one message. Private chats only."""
        if not isinstance(update, dict):
            return []
        callback = update.get("callback_query")
        if isinstance(callback, dict):
            return _callback(callback)
        message = update.get("message")
        if isinstance(message, dict):
            return _message(message)
        return []

    async def poll(
        self, on_incoming: Callable[[Incoming], Awaitable[None]], *, answer: bool = True
    ) -> None:
        """Poll forever. Each message is handled in its own task, so polling never waits."""
        offset: int | None = None
        failures = 0
        while True:
            payload: dict[str, Any] = {"timeout": POLL_SECONDS, "allowed_updates": ALLOWED_UPDATES}
            if offset is not None:
                payload["offset"] = offset
            try:
                updates = await self._call("getUpdates", payload, POLL_SECONDS + 10)
                failures = 0
            except ChannelError as exc:
                failures += 1
                log.warning("polling failed: %s", exc)
                await asyncio.sleep(min(2.0**failures, 30.0))
                continue
            for update in updates or []:
                if not isinstance(update, dict) or not isinstance(update.get("update_id"), int):
                    continue
                offset = update["update_id"] + 1
                callback = update.get("callback_query")
                if answer and isinstance(callback, dict) and isinstance(callback.get("id"), str):
                    self._spawn(self.answer_callback(callback["id"]))
                for incoming in self.parse_update(update):
                    self._spawn(on_incoming(incoming))

    def _spawn(self, coro: Awaitable[None]) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def close(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        await self._client.aclose()


def _chat_id(number: str) -> int:
    try:
        return int(number)
    except ValueError:
        raise BadMessage("telegram number is not a chat id") from None


def _private_user(chat: Any, sender: Any) -> str | None:
    """The user's chat id if this is a private chat with that user, else None."""
    if not isinstance(chat, dict) or not isinstance(sender, dict):
        return None
    chat_id, user_id = chat.get("id"), sender.get("id")
    if chat.get("type") != "private" or not isinstance(chat_id, int) or chat_id != user_id:
        return None
    if sender.get("is_bot"):
        return None
    return str(chat_id)


def _message(message: dict[str, Any]) -> list[Incoming]:
    number = _private_user(message.get("chat"), message.get("from"))
    message_no = message.get("message_id")
    if number is None or not isinstance(message_no, int):
        return []
    message_id = f"tg:{number}:{message_no}"
    text = message.get("text")
    if isinstance(text, str):
        return [Incoming(message_id=message_id, number=number, text=text)]
    contact = message.get("contact")
    if isinstance(contact, dict):
        # Telegram knows people by user id, not phone number. No user_id: not a Telegram user,
        # or not one Telegram will name. The phone number in the card is never used.
        user_id = contact.get("user_id")
        found = str(user_id) if isinstance(user_id, int) and not isinstance(user_id, bool) else ""
        return [Incoming(message_id=message_id, number=number, contact=found)]
    photo = message.get("photo")
    if isinstance(photo, list) and photo:
        # Telegram sends each photo in several sizes, smallest first. The largest is forwarded.
        largest = photo[-1]
        file_id = largest.get("file_id") if isinstance(largest, dict) else None
        if isinstance(file_id, str) and file_id:
            return [Incoming(message_id=message_id, number=number, photo_id=file_id)]
        return []
    voice = message.get("voice") or message.get("audio")
    if isinstance(voice, dict):
        kind = voice.get("mime_type") if isinstance(voice.get("mime_type"), str) else "audio/ogg"
        file_id = (
            voice.get("file_id")
            if isinstance(voice.get("file_id"), str) and voice.get("file_id")
            else None
        )
        raw_dur = voice.get("duration")
        duration = (
            raw_dur
            if isinstance(raw_dur, int) and not isinstance(raw_dur, bool) and raw_dur >= 0
            else None
        )
        return [
            Incoming(
                message_id=message_id,
                number=number,
                audio=b"",
                audio_type=kind,
                audio_id=file_id,
                audio_duration=duration,
            )
        ]
    return []


def _callback(callback: dict[str, Any]) -> list[Incoming]:
    callback_id = callback.get("id")
    data = callback.get("data")
    chat = (callback.get("message") or {}).get("chat")
    number = _private_user(chat, callback.get("from"))
    if number is None or not isinstance(callback_id, str) or not isinstance(data, str):
        return []
    decoded = decode_button(data)
    if decoded is None:
        return []
    return [
        Incoming(
            message_id=f"tgcb:{callback_id}",
            number=number,
            action=decoded.action,
            ref=decoded.ref,
            option=decoded.option,
        )
    ]


async def whoami(token: str) -> None:
    """Print the chat id of whoever messages the bot (the numbers for `python -m ordr.setup`)."""
    channel = Telegram(token)
    seen: set[str] = set()

    async def show(incoming: Incoming) -> None:
        if incoming.number in seen:
            return
        seen.add(incoming.number)
        print(f"chat id: {incoming.number}", flush=True)
        try:
            await channel.send_text(incoming.number, f"Your Ordr number is {incoming.number}")
        except ChannelError as exc:
            log.warning("whoami reply not sent: %s", exc)

    print("Message the bot from each phone. Press Ctrl+C when done.", flush=True)
    try:
        await channel.poll(show)
    finally:
        await channel.close()
