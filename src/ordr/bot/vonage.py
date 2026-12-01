"""WhatsApp through Vonage's Messages Sandbox. Same Channel interface as `meta.py`.

Send: POST https://messages-sandbox.nexmo.com/v1/messages with HTTP Basic auth (API key and
secret). Answer is 202. Text is message_type "text". Buttons are message_type "custom" holding the
same `interactive` object Meta takes. A number that has not joined the sandbox gets 403.
Limits: 1 message per second and 100 per month (then 429). So sends are spaced 1.1 s apart.

Receive: POST /vonage/inbound and /vonage/status, JSON, `Authorization: Bearer <JWT>`. The JWT is
HS256 with the signature secret. Claims we check: api_key, iat, payload_hash (SHA-256 hex of the
raw body). Nothing in the body is read before every check passes.

Inbound shapes: text (`message_type` "text", `text` a string) and button reply (`message_type`
"reply", `reply.id`) are from Vonage's docs and a live test of the reply. Audio is
`message_type` "audio" with `audio.url` (and an optional `audio.name`), from Vonage's OpenAPI spec
(InboundWhatsAppAudioMessage). The spec does not say how the media URL is authenticated: the URL
arrives inside a webhook Vonage signed, Basic auth goes to Vonage hosts only, and one redirect is
followed without it. Not yet tested live.

Voice out: Vonage takes audio by URL only (`message_type` "audio", `audio.url`; `.opus` is among
the listed formats). The bot keeps each voice note in memory for MEDIA_TTL seconds under a random
token and serves it at `<BOT_PUBLIC_URL>/vonage/media/<token>.opus` through the tunnel. Unknown or
expired tokens get 404. Without BOT_PUBLIC_URL, voice notes are skipped and text still goes.
"""

import asyncio
import base64
import binascii
import hmac
import json
import logging
import secrets
import time
from collections.abc import Awaitable, Callable
from hashlib import sha256
from typing import Any
from urllib.parse import urljoin, urlsplit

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

log = logging.getLogger("ordr.bot.vonage")

SEND_URL = "https://messages-sandbox.nexmo.com/v1/messages"
SEND_TIMEOUT = 15.0
MIN_GAP = 1.1  # seconds between sends. The sandbox allows 1 per second
MAX_TEXT = 4096
BUTTON_ID_BYTES = 256
AUTH_HEADER = "authorization"
MAX_TOKEN_CHARS = 4096
MAX_AGE = 300.0  # iat may be at most 5 minutes old
CLOCK_SKEW = 60.0  # and at most 1 minute ahead
FAILED_STATUSES = ("failed", "rejected")

MEDIA_PATH = "/vonage/media/"
MEDIA_SUFFIX = ".opus"
MAX_PHOTO_BYTES = 5 * 1024 * 1024  # WhatsApp's image limit
PHOTO_TYPES = {"image/jpeg": ".jpg", "image/png": ".png"}  # served back to Vonage by URL
MEDIA_TTL = 600.0  # seconds a voice note stays fetchable
MAX_MEDIA_ITEMS = 50  # oldest dropped first
TOKEN_BYTES = 32
MAX_MEDIA_URL = 2000  # Vonage's own limit on audio.url
MEDIA_HOSTS = ("nexmo.com", "vonage.com")  # Basic auth goes only to these and their subdomains
AUDIO_TYPES = {
    "ogg": "audio/ogg",
    "opus": "audio/ogg",
    "oga": "audio/ogg",
    "mp3": "audio/mpeg",
    "m4a": "audio/mp4",
    "aac": "audio/aac",
    "amr": "audio/amr",
}


class Vonage:
    def __init__(
        self,
        *,
        api_key: str,
        api_secret: str,
        signature_secret: str,
        sender: str,
        public_url: str = "",
        client: httpx.AsyncClient | None = None,
        wall_clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._api_key = api_key.strip()
        self._api_secret = api_secret.strip()
        self._secret = signature_secret.strip().encode("utf-8")
        self.sender = sender.strip()
        self.public_url = public_url.strip().rstrip("/")
        self._client = client or httpx.AsyncClient()
        self._wall_clock = wall_clock
        self._monotonic = monotonic
        self._sleep = sleep
        self._send_lock = asyncio.Lock()
        self._last_send: float | None = None
        # token -> (audio, mime, expiry on the monotonic clock). Memory only, never on disk
        self._media: dict[str, tuple[bytes, str, float, str]] = {}  # data, mime, until, suffix

    # ----- the webhook: checks -----------------------------------------------------------

    @property
    def can_receive(self) -> bool:
        """No webhook unless both the signature secret and the API key are set."""
        return bool(self._secret) and bool(self._api_key)

    def verify(self, headers: dict[str, str], body: bytes) -> bool:
        """Every check on the token and the raw body. Any failure: False. Reads nothing else."""
        if not self.can_receive:
            return False
        token = _bearer(headers)
        if token is None:
            return False
        parts = token.split(".")
        if len(parts) != 3 or not all(parts):
            return False
        header = _json_object(_b64url(parts[0]))
        if header is None or header.get("alg") != "HS256":  # exactly. Never "none"
            return False
        signature = _b64url(parts[2])
        if signature is None:
            return False
        expected = hmac.new(self._secret, f"{parts[0]}.{parts[1]}".encode("ascii"), sha256)
        if not hmac.compare_digest(signature, expected.digest()):
            return False
        # The signature is good, so the claims are ours to read.
        claims = _json_object(_b64url(parts[1]))
        if claims is None:
            return False
        key = claims.get("api_key")
        if not isinstance(key, str) or not hmac.compare_digest(
            key.encode("utf-8"), self._api_key.encode("utf-8")
        ):
            return False
        issued = claims.get("iat")
        if isinstance(issued, bool) or not isinstance(issued, int | float):
            return False
        age = self._wall_clock() - issued
        if not -CLOCK_SKEW <= age <= MAX_AGE:  # also False for NaN
            return False
        body_hash = claims.get("payload_hash")
        if not isinstance(body_hash, str):
            return False
        return hmac.compare_digest(
            body_hash.strip().lower().encode("utf-8"), sha256(body).hexdigest().encode("ascii")
        )

    # ----- the webhook: parsing ----------------------------------------------------------

    async def parse(self, body: bytes) -> list[Incoming]:
        """The message in an inbound payload (zero or one). Call only after `verify`."""
        data = _json_object(body)
        if data is None or data.get("channel") != "whatsapp":
            return []
        recipient = data.get("to")
        if not isinstance(recipient, str) or recipient.strip() != self.sender:
            return []  # not our number
        sender, message_id = data.get("from"), data.get("message_uuid")
        if not isinstance(sender, str) or not sender.strip():
            return []
        if not isinstance(message_id, str) or not message_id:
            return []
        sender = sender.strip()
        kind = data.get("message_type")
        if kind == "text":
            text = data.get("text")
            if isinstance(text, str):  # typed words are text, even if they match a button
                return [Incoming(message_id=message_id, number=sender, text=text)]
        elif kind == "audio":
            audio = data.get("audio")
            url = audio.get("url") if isinstance(audio, dict) else None
            name = audio.get("name") if isinstance(audio, dict) else None
            audio_type = _audio_type(name if isinstance(name, str) else None, url)
            if isinstance(url, str) and _media_url_ok(url):
                return [
                    Incoming(
                        message_id=message_id,
                        number=sender,
                        audio=b"",
                        audio_id=url,
                        audio_type=audio_type,
                    )
                ]
            # A voice note we cannot fetch: the pipeline answers "could not hear that".
            return [
                Incoming(message_id=message_id, number=sender, audio=b"", audio_type=audio_type)
            ]
        elif kind == "image":  # a problem report's photo (PRD v1.5 s. 9D)
            image = data.get("image")
            url = image.get("url") if isinstance(image, dict) else None
            if isinstance(url, str) and _media_url_ok(url):
                return [Incoming(message_id=message_id, number=sender, photo_id=url)]
        elif kind == "reply":
            reply = data.get("reply")
            reply_id = reply.get("id") if isinstance(reply, dict) else None
            decoded = decode_button(reply_id) if isinstance(reply_id, str) else None
            if decoded is not None:
                return [
                    Incoming(
                        message_id=message_id,
                        number=sender,
                        action=decoded.action,
                        ref=decoded.ref,
                        option=decoded.option,
                    )
                ]
        return []

    def log_status(self, body: bytes) -> None:
        """A delivery report. Only a failure is logged, and only its status and error code."""
        data = _json_object(body)
        status = data.get("status") if data else None
        if status not in FAILED_STATUSES:
            return
        code = ""
        error = data.get("error") if data else None
        if isinstance(error, dict):
            value = error.get("code", error.get("title"))
            if isinstance(value, bool):
                value = None
            if isinstance(value, int) or (
                isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 8
            ):
                code = f" (code {value})"
        log.warning("vonage reported a %s message%s", status, code)

    # ----- sending ----------------------------------------------------------------------

    async def _send(self, payload: dict[str, Any]) -> None:
        body = {"from": self.sender, "channel": "whatsapp", **payload}
        async with self._send_lock:  # one at a time, spaced
            if self._last_send is not None:
                wait = self._last_send + MIN_GAP - self._monotonic()
                if wait > 0:
                    await self._sleep(wait)
            try:
                response = await self._client.post(
                    SEND_URL,
                    json=body,
                    auth=httpx.BasicAuth(self._api_key, self._api_secret),
                    timeout=SEND_TIMEOUT,
                )
            except httpx.HTTPError as exc:
                # No retry here: a timed out send may have arrived, and a second one would
                # double it. The outbox decides whether to try again.
                raise ChannelError(f"vonage send failed: {type(exc).__name__}") from None
            finally:
                self._last_send = self._monotonic()
        status = response.status_code
        if status in (200, 202):
            return
        # 401, 403 (not joined) and 422 never work on a retry. 408 and 429 might.
        permanent = 400 <= status < 500 and status not in (408, 429)
        raise ChannelError(f"vonage send answered {status}", permanent=permanent)

    async def send_text(self, number: str, text: str) -> None:
        if not text or len(text) > MAX_TEXT:
            raise ChannelError("whatsapp text is empty or over 4096 characters", permanent=True)
        await self._send({"to": number, "message_type": "text", "text": text})

    async def send_buttons(self, number: str, text: str, buttons: list[Button]) -> None:
        if not text or len(text) > MAX_BUTTON_BODY:
            raise ChannelError(
                "a button message body is empty or over 1024 characters", permanent=True
            )
        check_buttons(buttons, id_bytes=BUTTON_ID_BYTES)
        interactive = {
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
        }
        await self._send(
            {
                "to": number,
                "message_type": "custom",
                "custom": {"type": "interactive", "interactive": interactive},
            }
        )

    # ----- voice out: the bot serves the file, Vonage fetches it ------------------------

    async def send_voice(self, number: str, audio: bytes, audio_type: str) -> None:
        if not self.public_url:
            raise ChannelError("BOT_PUBLIC_URL is not set", permanent=True)
        if not audio or len(audio) > MAX_VOICE_BYTES:
            raise ChannelError("voice audio is empty or over 5 MB", permanent=True)
        mime = (audio_type or "").split(";", 1)[0].strip().lower()
        if mime not in ("audio/ogg", "audio/opus") or not audio.startswith(b"OggS"):
            raise ChannelError("vonage voice needs OGG Opus audio", permanent=True)
        token = self.put_media(audio)
        url = f"{self.public_url}{MEDIA_PATH}{token}{MEDIA_SUFFIX}"
        await self._send({"to": number, "message_type": "audio", "audio": {"url": url}})

    async def forward_photo(self, number: str, photo_id: str) -> None:
        """A problem report's photo (PRD v1.5 s. 9D). Vonage takes images by URL only, as
        for voice out: fetched from the inbound URL into memory and served under a random token
        for MEDIA_TTL seconds. Never written to disk, never logged."""
        if not self.public_url:
            raise ChannelError("BOT_PUBLIC_URL is not set", permanent=True)
        data, mime = await self._download(photo_id, MAX_PHOTO_BYTES, "image")
        mime = mime if mime in PHOTO_TYPES else "image/jpeg"
        suffix = PHOTO_TYPES[mime]
        token = self.put_media(data, mime, suffix)
        url = f"{self.public_url}{MEDIA_PATH}{token}{suffix}"
        await self._send({"to": number, "message_type": "image", "image": {"url": url}})

    def put_media(self, data: bytes, mime: str = "audio/ogg", suffix: str = MEDIA_SUFFIX) -> str:
        """Keep a voice note (or photo) for MEDIA_TTL seconds. Returns its random token."""
        self._drop_old_media()
        while len(self._media) >= MAX_MEDIA_ITEMS:
            self._media.pop(next(iter(self._media)))  # oldest first: dicts keep order
        token = secrets.token_urlsafe(TOKEN_BYTES)
        self._media[token] = (data, mime, self._monotonic() + MEDIA_TTL, suffix)
        return token

    def media(self, name: str) -> tuple[bytes, str] | None:
        """The voice note for `<token>.opus` (or photo for `<token>.jpg`), or None if unknown,
        expired, malformed or asked for with another suffix."""
        self._drop_old_media()
        token, dot, ext = name.rpartition(".")
        if not dot or not token or len(token) > 64:
            return None
        if not all(c.isalnum() or c in "-_" for c in token):
            return None
        item = self._media.get(token)
        if item is None or item[3] != "." + ext:
            return None
        return item[0], item[1]

    def _drop_old_media(self) -> None:
        now = self._monotonic()
        for token in [t for t, (_, _, until, _) in self._media.items() if until <= now]:
            del self._media[token]

    async def send_list(
        self, number: str, text: str, buttons: list[Button], *, list_button: str = "Choose"
    ) -> None:
        if not text or len(text) > MAX_BUTTON_BODY:
            raise ChannelError(
                "a list message body is empty or over 1024 characters", permanent=True
            )
        check_list_buttons(buttons, id_bytes=200, list_button=list_button)
        interactive = {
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
        }
        await self._send(
            {
                "to": number,
                "message_type": "custom",
                "custom": {"type": "interactive", "interactive": interactive},
            }
        )

    # ----- voice in: fetch the note Vonage points to -------------------------------------

    async def download_audio(
        self, media_id: str, *, max_bytes: int = MAX_AUDIO_BYTES
    ) -> tuple[bytes, str]:
        """Fetch an inbound voice note from its `audio.url`, capped at `max_bytes`.

        The URL came inside a webhook Vonage signed. Basic auth goes to Vonage hosts only.
        One redirect is followed, without auth.
        """
        return await self._download(media_id, max_bytes, "audio")

    async def _download(self, media_id: str, max_bytes: int, want: str) -> tuple[bytes, str]:
        """Inbound media (`want` "audio" or "image") into memory, capped at `max_bytes`."""
        if not _media_url_ok(media_id):
            raise ChannelError("invalid vonage media url", permanent=True)
        url = media_id
        auth: httpx.Auth | None = (
            httpx.BasicAuth(self._api_key, self._api_secret)
            if _vonage_host(urlsplit(url).hostname)
            else None
        )
        for _ in range(2):  # the first answer, and at most one redirect
            try:
                async with self._client.stream(
                    "GET", url, auth=auth, timeout=SEND_TIMEOUT, follow_redirects=False
                ) as resp:
                    if resp.is_redirect:
                        target = urljoin(url, resp.headers.get("location", ""))
                        if not _media_url_ok(target):
                            raise ChannelError("vonage media redirect is not https", permanent=True)
                        url, auth = target, None  # never send our key to another host
                        continue
                    if resp.status_code != 200:
                        status = resp.status_code
                        permanent = 400 <= status < 500 and status not in (408, 429)
                        host = urlsplit(url).hostname or "?"
                        raise ChannelError(
                            f"vonage media download answered {status} from {host}",
                            permanent=permanent,
                        )
                    declared = resp.headers.get("content-length", "")
                    if declared.isdigit() and int(declared) > max_bytes:
                        raise AudioTooLarge()
                    chunks: list[bytes] = []
                    size = 0
                    async for chunk in resp.aiter_bytes():
                        size += len(chunk)
                        if size > max_bytes:
                            raise AudioTooLarge()
                        chunks.append(chunk)
                    mime = resp.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                    if want == "image":
                        mime = mime if mime in PHOTO_TYPES else "image/jpeg"
                    elif not mime.startswith("audio/"):
                        mime = _audio_type(None, media_id)
                    return b"".join(chunks), mime
            except httpx.HTTPError as exc:
                raise ChannelError(f"vonage media download failed: {type(exc).__name__}") from None
        raise ChannelError("vonage media redirected more than once", permanent=True)

    async def close(self) -> None:
        await self._client.aclose()


def _media_url_ok(url: str) -> bool:
    """An https URL with a host, no user info, ASCII, within Vonage's length limit."""
    if not url or len(url) > MAX_MEDIA_URL or not url.isascii() or not url.startswith("https://"):
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return bool(parts.hostname) and "@" not in parts.netloc


def _vonage_host(host: str | None) -> bool:
    host = (host or "").lower().rstrip(".")
    return any(host == base or host.endswith("." + base) for base in MEDIA_HOSTS)


def _audio_type(name: str | None, url: Any) -> str:
    """A MIME type from the file name or URL extension. WhatsApp voice notes are OGG Opus."""
    for source in (name, url if isinstance(url, str) else None):
        if source:
            path = urlsplit(source).path if "://" in source else source
            ext = path.rsplit(".", 1)[-1].lower() if "." in path else ""
            if ext in AUDIO_TYPES:
                return AUDIO_TYPES[ext]
    return "audio/ogg"


def _bearer(headers: dict[str, str]) -> str | None:
    for name, value in headers.items():
        if name.lower() == AUTH_HEADER:
            scheme, _, token = value.strip().partition(" ")
            token = token.strip()
            if scheme.lower() != "bearer" or not token:
                return None
            if len(token) > MAX_TOKEN_CHARS or not token.isascii():
                return None
            return token
    return None


def _b64url(segment: str) -> bytes | None:
    try:
        return base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))
    except (ValueError, binascii.Error):
        return None


def _json_object(raw: bytes | None) -> dict[str, Any] | None:
    if raw is None:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None
