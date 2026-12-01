"""WhatsApp Cloud API adapter (Meta). Checked against Meta's docs on 24 Nov 2026.

Send: POST https://graph.facebook.com/v27.0/<phone id>/messages with a bearer token. Reply
buttons: at most 3, title 20 characters, id 256 characters, body 1024 characters.
Receive: a signed webhook. `X-Hub-Signature-256: sha256=<HMAC-SHA256 of the raw body, app secret>`.
A message can come as text, audio or an interactive button reply. Status updates (sent, delivered,
read) are dropped. Only our own phone number id is accepted.

Not tested on a real number yet. Without a template, a person must have messaged us in the last
24 hours, so both phones send "hi" first.
"""

import hmac
import json
import logging
from hashlib import sha256
from typing import Any

import httpx

from ordr.bot.channel import (
    MAX_BUTTON_BODY,
    AudioTooLarge,
    ChannelError,
    check_buttons,
    check_list_buttons,
    decode_button,
    encode_button,
)
from ordr.bot.speech import MAX_AUDIO_BYTES
from ordr.bot.tts import MAX_VOICE_BYTES
from ordr.contracts import Button, Incoming

log = logging.getLogger("ordr.bot.meta")

GRAPH = "https://graph.facebook.com/v27.0"
SEND_TIMEOUT = 15.0
MAX_TEXT = 4096
BUTTON_ID_BYTES = 256
MAX_PHOTO_BYTES = 5 * 1024 * 1024  # WhatsApp's image limit
PHOTO_TYPES = {"image/jpeg": ".jpg", "image/png": ".png"}  # what WhatsApp sends as an image
LIST_ID_BYTES = 200
SIGNATURE_HEADER = "x-hub-signature-256"


class Meta:
    def __init__(
        self,
        *,
        token: str,
        app_secret: str,
        phone_id: str,
        verify_token: str,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._token = token.strip()
        self._secret = app_secret.strip().encode("utf-8")
        self.phone_id = phone_id.strip()
        self._verify_token = verify_token.strip().encode("utf-8")
        self._client = client or httpx.AsyncClient()

    # ----- the webhook: checks -----------------------------------------------------------

    @property
    def can_receive(self) -> bool:
        """No webhook unless the app secret is set."""
        return bool(self._secret)

    def verify(self, headers: dict[str, str], body: bytes) -> bool:
        """The signature on the raw body, in constant time. Missing or wrong: False."""
        if not self._secret:
            return False
        sent = ""
        for name, value in headers.items():
            if name.lower() == SIGNATURE_HEADER:
                sent = value.strip()
                break
        prefix = "sha256="
        if not sent.startswith(prefix) or not sent.isascii():
            return False
        expected = hmac.new(self._secret, body, sha256).hexdigest()
        return hmac.compare_digest(sent[len(prefix) :].lower().encode("ascii"), expected.encode())

    def check_verify_token(self, mode: str | None, token: str | None) -> bool:
        """Meta's GET handshake: mode `subscribe` and our verify token, in constant time."""
        if not self._verify_token or mode != "subscribe" or token is None:
            return False
        return hmac.compare_digest(token.encode("utf-8"), self._verify_token)

    # ----- the webhook: parsing ----------------------------------------------------------

    async def parse(self, body: bytes) -> list[Incoming]:
        """Messages in a payload, in order. Call only after `verify`."""
        try:
            data = json.loads(body)
        except ValueError:
            return []
        if not isinstance(data, dict) or data.get("object") != "whatsapp_business_account":
            return []
        out: list[Incoming] = []
        for entry in _list(data.get("entry")):
            for change in _list(entry.get("changes") if isinstance(entry, dict) else None):
                value = change.get("value") if isinstance(change, dict) else None
                if not isinstance(value, dict) or change.get("field") != "messages":
                    continue
                metadata = value.get("metadata")
                if (
                    not isinstance(metadata, dict)
                    or metadata.get("phone_number_id") != self.phone_id
                ):
                    continue  # not our number
                for message in _list(value.get("messages")):  # `statuses` is not read at all
                    incoming = _incoming(message)
                    if incoming is not None:
                        out.append(incoming)
        return out

    # ----- sending ----------------------------------------------------------------------

    async def _send(self, payload: dict[str, Any]) -> None:
        body = {"messaging_product": "whatsapp", "recipient_type": "individual", **payload}
        try:
            response = await self._client.post(
                f"{GRAPH}/{self.phone_id}/messages",
                json=body,
                headers={"Authorization": f"Bearer {self._token}"},
                timeout=SEND_TIMEOUT,
            )
        except httpx.HTTPError as exc:
            raise ChannelError(f"meta send failed: {type(exc).__name__}") from None
        if response.status_code == 200:
            return
        status = response.status_code
        code = ""
        try:
            error = response.json().get("error", {})
            if isinstance(error.get("code"), int):
                code = f" (code {error['code']})"
        except (ValueError, AttributeError):
            pass
        permanent = 400 <= status < 500 and status not in (408, 429)
        raise ChannelError(f"meta send answered {status}{code}", permanent=permanent)

    async def send_text(self, number: str, text: str) -> None:
        if not text or len(text) > MAX_TEXT:
            raise ChannelError("whatsapp text is empty or over 4096 characters", permanent=True)
        await self._send(
            {"to": number, "type": "text", "text": {"body": text, "preview_url": False}}
        )

    async def send_buttons(self, number: str, text: str, buttons: list[Button]) -> None:
        if not text or len(text) > MAX_BUTTON_BODY:
            raise ChannelError(
                "a button message body is empty or over 1024 characters", permanent=True
            )
        check_buttons(buttons, id_bytes=BUTTON_ID_BYTES)
        await self._send(
            {
                "to": number,
                "type": "interactive",
                "interactive": {
                    "type": "button",
                    "body": {"text": text},
                    "action": {
                        "buttons": [
                            {
                                "type": "reply",
                                "reply": {"id": encode_button(button), "title": button.label},
                            }
                            for button in buttons
                        ]
                    },
                },
            }
        )

    async def send_voice(self, number: str, audio: bytes, audio_type: str) -> None:
        if not audio or len(audio) > MAX_VOICE_BYTES:
            raise ChannelError("voice audio is empty or over 5 MB", permanent=True)
        mime = (audio_type or "audio/ogg").split(";", 1)[0].strip().lower() or "audio/ogg"
        media_id = await self._upload(audio, mime, "voice.ogg")
        await self._send({"to": number, "type": "audio", "audio": {"id": media_id, "voice": True}})

    async def forward_photo(self, number: str, photo_id: str) -> None:
        """A problem report's photo (PRD v1.5 s. 9D): fetched from Meta into memory, uploaded
        again and sent. Never written to disk, never logged, dropped when this returns."""
        data, mime = await self.download_audio(photo_id, max_bytes=MAX_PHOTO_BYTES)
        mime = mime if mime in PHOTO_TYPES else "image/jpeg"
        media_id = await self._upload(data, mime, "photo" + PHOTO_TYPES[mime])
        await self._send({"to": number, "type": "image", "image": {"id": media_id}})

    async def _upload(self, data: bytes, mime: str, name: str) -> str:
        """Upload media to Meta. Returns its media id."""
        try:
            upload = await self._client.post(
                f"{GRAPH}/{self.phone_id}/media",
                headers={"Authorization": f"Bearer {self._token}"},
                files={"file": (name, data, mime)},
                data={"messaging_product": "whatsapp", "type": mime},
                timeout=SEND_TIMEOUT,
            )
        except httpx.HTTPError as exc:
            raise ChannelError(f"meta media upload failed: {type(exc).__name__}") from None
        if upload.status_code != 200:
            status = upload.status_code
            permanent = 400 <= status < 500 and status not in (408, 429)
            raise ChannelError(f"meta media upload answered {status}", permanent=permanent)
        try:
            media_id = upload.json().get("id")
        except (ValueError, AttributeError):
            media_id = None
        if not isinstance(media_id, str) or not media_id:
            raise ChannelError("meta media upload returned no id")
        return media_id

    async def send_list(
        self, number: str, text: str, buttons: list[Button], *, list_button: str = "Choose"
    ) -> None:
        if not text or len(text) > MAX_BUTTON_BODY:
            raise ChannelError(
                "a list message body is empty or over 1024 characters", permanent=True
            )
        check_list_buttons(buttons, id_bytes=LIST_ID_BYTES, list_button=list_button)
        await self._send(
            {
                "to": number,
                "type": "interactive",
                "interactive": {
                    "type": "list",
                    "body": {"text": text},
                    "action": {
                        "button": list_button,
                        "sections": [
                            {
                                "title": list_button,
                                "rows": [
                                    {"id": encode_button(button), "title": button.label}
                                    for button in buttons
                                ],
                            }
                        ],
                    },
                },
            }
        )

    async def download_audio(
        self, media_id: str, *, max_bytes: int = MAX_AUDIO_BYTES
    ) -> tuple[bytes, str]:
        """Fetch a voice note (or a problem report's photo) from Meta's media endpoint, capped
        at `max_bytes`. In memory only."""
        if (
            not media_id
            or len(media_id) > 256
            or not media_id.isascii()
            or not all(c.isalnum() or c in "-_" for c in media_id)
        ):
            raise ChannelError("invalid media id", permanent=True)
        try:
            meta_resp = await self._client.get(
                f"{GRAPH}/{media_id}",
                headers={"Authorization": f"Bearer {self._token}"},
                timeout=SEND_TIMEOUT,
            )
        except httpx.HTTPError as exc:
            raise ChannelError(f"meta media lookup failed: {type(exc).__name__}") from None
        if meta_resp.status_code != 200:
            status = meta_resp.status_code
            permanent = 400 <= status < 500 and status not in (408, 429)
            raise ChannelError(f"meta media lookup answered {status}", permanent=permanent)
        try:
            info = meta_resp.json()
        except ValueError:
            raise ChannelError("meta media lookup returned invalid json") from None
        url = info.get("url") if isinstance(info, dict) else None
        if not isinstance(url, str) or not url.startswith("https://"):
            raise ChannelError("meta media lookup returned no url")
        file_size = info.get("file_size") if isinstance(info, dict) else None
        if isinstance(file_size, int) and not isinstance(file_size, bool) and file_size > max_bytes:
            raise AudioTooLarge()
        mime = (
            info.get("mime_type")
            if isinstance(info.get("mime_type"), str) and info.get("mime_type")
            else "audio/ogg"
        )
        chunks: list[bytes] = []
        size = 0
        try:
            async with self._client.stream(
                "GET",
                url,
                headers={"Authorization": f"Bearer {self._token}"},
                timeout=SEND_TIMEOUT,
                follow_redirects=False,
            ) as resp:
                if resp.status_code != 200:
                    permanent = 400 <= resp.status_code < 500 and resp.status_code not in (408, 429)
                    raise ChannelError(
                        f"meta media download answered {resp.status_code}", permanent=permanent
                    )
                async for chunk in resp.aiter_bytes():
                    size += len(chunk)
                    if size > max_bytes:
                        raise AudioTooLarge()
                    chunks.append(chunk)
        except httpx.HTTPError as exc:
            raise ChannelError(f"meta media download failed: {type(exc).__name__}") from None
        return b"".join(chunks), mime

    async def close(self) -> None:
        await self._client.aclose()


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _contact_id(message: dict[str, Any]) -> str:
    """The shared person's WhatsApp id (`wa_id`). "" unless exactly one contact with exactly one
    WhatsApp id: a phone number typed into the card is never used, it may not be on WhatsApp."""
    contacts = _list(message.get("contacts"))
    if len(contacts) != 1 or not isinstance(contacts[0], dict):
        return ""
    ids = {
        phone.get("wa_id")
        for phone in _list(contacts[0].get("phones"))
        if isinstance(phone, dict) and isinstance(phone.get("wa_id"), str)
    }
    ids.discard("")
    return ids.pop() if len(ids) == 1 else ""


def _incoming(message: Any) -> Incoming | None:
    if not isinstance(message, dict):
        return None
    sender, message_id = message.get("from"), message.get("id")
    if not isinstance(sender, str) or not sender or not isinstance(message_id, str):
        return None  # `from` is missing for people hidden behind a username. We cannot match them
    kind = message.get("type")
    if kind == "text":
        text = (message.get("text") or {}).get("body")
        if isinstance(text, str):
            return Incoming(message_id=message_id, number=sender, text=text)
    elif kind == "image":
        image = message.get("image") or {}
        media_id = image.get("id") if isinstance(image.get("id"), str) and image.get("id") else None
        if media_id is not None:
            return Incoming(message_id=message_id, number=sender, photo_id=media_id)
    elif kind == "contacts":
        return Incoming(message_id=message_id, number=sender, contact=_contact_id(message))
    elif kind == "audio":
        audio = message.get("audio") or {}
        mime = audio.get("mime_type") if isinstance(audio.get("mime_type"), str) else "audio/ogg"
        media_id = audio.get("id") if isinstance(audio.get("id"), str) and audio.get("id") else None
        return Incoming(
            message_id=message_id,
            number=sender,
            audio=b"",
            audio_type=mime,
            audio_id=media_id,
        )
    elif kind == "interactive":
        interactive = message.get("interactive") or {}
        itype = interactive.get("type")
        reply = interactive.get(itype) if itype in ("button_reply", "list_reply") else None
        decoded = (
            decode_button(reply["id"])
            if isinstance(reply, dict) and isinstance(reply.get("id"), str)
            else None
        )
        if decoded is not None:
            return Incoming(
                message_id=message_id,
                number=sender,
                action=decoded.action,
                ref=decoded.ref,
                option=decoded.option,
            )
    return None
