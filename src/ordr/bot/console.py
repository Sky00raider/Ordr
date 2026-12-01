"""Console channel (CHANNEL=console). Dev only: two terminal phones talk to the bot over loopback.

The bot listens on 127.0.0.1:8006 and nowhere else. Each phone is `python -m ordr.bot.phone`.
It runs the same pipeline, outbox and gate as WhatsApp, so a demo can be rehearsed with no
provider, no tunnel and no phones.

Safety. This is not a way around the webhook checks:
- It refuses to start unless the host is 127.0.0.1. Every request must come from loopback, to
  a loopback server, with a loopback Host header and no proxy or tunnel headers. Anything else:
  403. Port 8006 is never tunnelled.
- Every request is signed. A fresh random key is made at each start and written to
  `console.key` (gitignored by `*.key`). `X-Console-Signature: sha256=<HMAC-SHA256 of the raw
  body>` is checked in constant time before the body is read. There is no unsigned path.
- Meta's /webhook is not mounted. Message ids are `con:<number>:<id>`, so the seen store still
  drops repeats. Logs hold no numbers or message text.

Sends keep WhatsApp's limits (3 buttons, 20 characters, 1024 character button body), so a
message that would fail on WhatsApp fails here too.
"""

import asyncio
import base64
import binascii
import hmac
import json
import logging
import os
import secrets
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from hashlib import sha256
from pathlib import Path
from typing import Any

from fastapi import BackgroundTasks, FastAPI, Request, Response
from fastapi.responses import JSONResponse

from ordr.bot.channel import (
    MAX_BUTTON_BODY,
    BadMessage,
    ChannelError,
    check_buttons,
    check_list_buttons,
    decode_button,
    encode_button,
)
from ordr.bot.settings import BotSettings, StartupError
from ordr.bot.speech import MAX_AUDIO_BYTES
from ordr.contracts import Button, Incoming

log = logging.getLogger("ordr.bot.console")

HOST = "127.0.0.1"
PORT = 8006
SIGNATURE_HEADER = "x-console-signature"
MAX_TEXT = 4096
BUTTON_ID_BYTES = 256
MAX_QUEUE = 200  # per number. Full: the send fails and the outbox tries again later
MAX_BODY_BYTES = MAX_AUDIO_BYTES * 4 // 3 + 64 * 1024  # a voice note in base64, plus JSON
MAX_WAIT = 25.0
MAX_NUMBER_DIGITS = 20
LOOPBACK_CLIENTS = frozenset({"127.0.0.1", "::1"})
TUNNEL_HEADERS = (
    "forwarded",
    "x-forwarded-for",
    "x-forwarded-host",
    "x-forwarded-proto",
    "x-real-ip",
    "cf-connecting-ip",
    "cf-ray",
    "cf-visitor",
    "true-client-ip",
)
AUDIO_TYPES = frozenset({"audio/ogg", "audio/mpeg", "audio/wav", "audio/mp4", "audio/webm"})


def check_host(host: str) -> None:
    """The console must never listen on anything but loopback."""
    if host != HOST:
        raise StartupError("the console channel binds to 127.0.0.1 only")


def new_key() -> str:
    return secrets.token_hex(32)


def write_key(path: Path, key: str) -> None:
    """Owner read and write where the OS supports it. Replaced at every start."""
    with path.open("w", encoding="ascii") as handle:
        handle.write(key)
    if os.name != "nt":
        path.chmod(0o600)


def sign(key: str, body: bytes) -> str:
    return "sha256=" + hmac.new(key.encode("ascii"), body, sha256).hexdigest()


def _valid_number(value: Any) -> bool:
    return (
        isinstance(value, str)
        and 1 <= len(value) <= MAX_NUMBER_DIGITS
        and value.isascii()
        and value.isdigit()
    )


def _valid_id(value: Any) -> bool:
    return (
        isinstance(value, str)
        and 1 <= len(value) <= 64
        and value.isascii()
        and all(c.isalnum() or c == "-" for c in value)
    )


class Console:
    """The Channel interface, with an in-memory inbox per number for the phones to poll."""

    def __init__(self, key: str) -> None:
        self._key = key.strip().encode("ascii")
        self._inbox: dict[str, deque[dict[str, Any]]] = {}
        self._ready: dict[str, asyncio.Event] = {}

    # ----- checks -----------------------------------------------------------------------

    @property
    def can_receive(self) -> bool:
        return len(self._key) >= 32

    def verify(self, headers: dict[str, str], body: bytes) -> bool:
        """The signature on the raw body, in constant time. Missing or wrong: False."""
        if not self.can_receive:
            return False
        sent = ""
        for name, value in headers.items():
            if name.lower() == SIGNATURE_HEADER:
                sent = value.strip()
                break
        prefix = "sha256="
        if not sent.startswith(prefix) or not sent.isascii():
            return False
        expected = hmac.new(self._key, body, sha256).hexdigest()
        return hmac.compare_digest(sent[len(prefix) :].lower().encode("ascii"), expected.encode())

    # ----- incoming ---------------------------------------------------------------------

    async def parse(self, body: bytes) -> list[Incoming]:
        """One message from a phone. Call only after `verify`."""
        try:
            data = json.loads(body)
        except ValueError:
            return []
        if not isinstance(data, dict):
            return []
        number, message_no = data.get("number"), data.get("id")
        if not _valid_number(number) or not _valid_id(message_no):
            return []
        message_id = f"con:{number}:{message_no}"
        kind = data.get("kind")
        if kind == "text":
            text = data.get("text")
            if isinstance(text, str) and text.strip() and len(text) <= MAX_TEXT:
                return [Incoming(message_id=message_id, number=number, text=text)]
        elif kind == "button":
            raw = data.get("button")
            decoded = decode_button(raw) if isinstance(raw, str) else None
            if decoded is not None:
                return [
                    Incoming(
                        message_id=message_id,
                        number=number,
                        action=decoded.action,
                        ref=decoded.ref,
                        option=decoded.option,
                    )
                ]
        elif kind == "voice":
            audio = _audio(data.get("audio"))
            audio_type = data.get("audio_type")
            if audio and audio_type in AUDIO_TYPES:
                return [
                    Incoming(
                        message_id=message_id, number=number, audio=audio, audio_type=audio_type
                    )
                ]
        elif kind == "contact":
            contact = data.get("contact")
            found = contact if _valid_number(contact) else ""
            return [Incoming(message_id=message_id, number=number, contact=found)]
        return []

    # ----- sending: into the phone's inbox ------------------------------------------------

    def _put(self, number: str, item: dict[str, Any]) -> None:
        if not _valid_number(number):
            raise BadMessage("console number must be digits only")
        box = self._inbox.setdefault(number, deque())
        if len(box) >= MAX_QUEUE:
            raise ChannelError("console inbox is full: is that phone running?")
        box.append(item)
        self._event(number).set()

    def _event(self, number: str) -> asyncio.Event:
        return self._ready.setdefault(number, asyncio.Event())

    async def send_text(self, number: str, text: str) -> None:
        if not text or len(text) > MAX_TEXT:
            raise BadMessage("text is empty or over 4096 characters")
        self._put(number, {"kind": "text", "text": text})

    async def send_buttons(self, number: str, text: str, buttons: list[Button]) -> None:
        if not text or len(text) > MAX_BUTTON_BODY:
            raise BadMessage("a button message body is empty or over 1024 characters")
        check_buttons(buttons, id_bytes=BUTTON_ID_BYTES)
        self._put(
            number,
            {
                "kind": "buttons",
                "text": text,
                "buttons": [{"id": encode_button(b), "label": b.label} for b in buttons],
            },
        )

    async def send_list(
        self, number: str, text: str, buttons: list[Button], *, list_button: str = "Choose"
    ) -> None:
        if not text or len(text) > MAX_BUTTON_BODY:
            raise BadMessage("a list message body is empty or over 1024 characters")
        check_list_buttons(buttons, id_bytes=BUTTON_ID_BYTES, list_button=list_button)
        self._put(
            number,
            {
                "kind": "buttons",
                "text": text,
                "buttons": [{"id": encode_button(b), "label": b.label} for b in buttons],
            },
        )

    async def send_voice(self, number: str, audio: bytes, audio_type: str) -> None:
        """The phone shows a `[voice note]` line. The audio itself stays in the bot."""
        if not audio or len(audio) > MAX_AUDIO_BYTES:
            raise BadMessage("voice note is empty or too large")
        self._put(number, {"kind": "voice", "bytes": len(audio), "audio_type": audio_type})

    async def download_audio(
        self, media_id: str, *, max_bytes: int = MAX_AUDIO_BYTES
    ) -> tuple[bytes, str]:
        raise BadMessage("console voice notes arrive inline, never by id")

    async def take(self, number: str, wait: float) -> list[dict[str, Any]]:
        """Everything waiting for `number`, waiting up to `wait` seconds for the first one."""
        box = self._inbox.setdefault(number, deque())
        if not box and wait > 0:
            event = self._event(number)
            event.clear()
            try:
                await asyncio.wait_for(event.wait(), timeout=wait)
            except TimeoutError:
                pass
        out = list(box)
        box.clear()
        return out

    async def close(self) -> None:
        return None


def _audio(value: Any) -> bytes:
    if not isinstance(value, str) or len(value) > MAX_BODY_BYTES:
        return b""
    try:
        audio = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        return b""
    return audio if len(audio) <= MAX_AUDIO_BYTES else b""


# ----- the local HTTP server ------------------------------------------------------------


def _forbidden() -> Response:
    return JSONResponse({"detail": "forbidden"}, status_code=403)


def _local_only(request: Request, port: int) -> bool:
    """Loopback client, loopback server, loopback Host, and no sign of a proxy or tunnel."""
    client = request.client.host if request.client else ""
    server = request.scope.get("server") or ("", 0)
    if client not in LOOPBACK_CLIENTS or server[0] != HOST:
        return False
    if request.headers.get("host", "") not in {f"{HOST}:{port}", f"localhost:{port}"}:
        return False
    return not any(name in request.headers for name in TUNNEL_HEADERS)


async def _read_capped(request: Request, limit: int) -> bytes | None:
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > limit:
        return None
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def create_console_app(
    settings: BotSettings,
    console: Console,
    *,
    pipeline: Any = None,
    port: int = PORT,
) -> FastAPI:
    """`pipeline` is for tests. Otherwise it is built when the app starts."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        runtime = None
        if app.state.pipeline is None:
            from ordr.bot.runtime import build_runtime  # needs the API client: not in tests

            runtime = build_runtime(settings, console)
            app.state.pipeline = runtime.pipeline
            runtime.start()
        try:
            yield
        finally:
            if runtime is not None:
                await runtime.stop()

    app = FastAPI(
        title="Ordr console", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
    )
    app.state.pipeline = pipeline

    async def checked(request: Request) -> bytes | Response:
        if not _local_only(request, port) or SIGNATURE_HEADER not in request.headers:
            return _forbidden()
        body = await _read_capped(request, MAX_BODY_BYTES)
        if body is None:
            return JSONResponse({"detail": "too large"}, status_code=413)
        if not console.verify(dict(request.headers), body):
            return _forbidden()
        return body

    @app.post("/console/send")
    async def send(request: Request, background: BackgroundTasks) -> Response:
        body = await checked(request)
        if isinstance(body, Response):
            return body
        messages = await console.parse(body)
        if not messages:
            return JSONResponse({"detail": "not a message"}, status_code=400)
        running = app.state.pipeline
        if running is None:
            log.error("a signed message arrived but the bot is not running")
            return JSONResponse({"detail": "bot not running"}, status_code=503)
        for message in messages:
            background.add_task(running.handle, message)
        return JSONResponse({"ok": True})

    @app.post("/console/poll")
    async def poll(request: Request) -> Response:
        body = await checked(request)
        if isinstance(body, Response):
            return body
        try:
            data = json.loads(body)
        except ValueError:
            data = None
        number = data.get("number") if isinstance(data, dict) else None
        if not _valid_number(number):
            return JSONResponse({"detail": "bad number"}, status_code=400)
        wait = data.get("wait")
        seconds = (
            min(float(wait), MAX_WAIT)
            if isinstance(wait, int | float) and not isinstance(wait, bool) and wait > 0
            else 0.0
        )
        return JSONResponse({"messages": await console.take(number, seconds)})

    @app.post("/console/nudge")
    async def nudge(request: Request) -> Response:
        body = await checked(request)
        if isinstance(body, Response):
            return body
        try:
            data = json.loads(body) if body else {}
        except ValueError:
            return JSONResponse({"detail": "bad json"}, status_code=400)
        if not isinstance(data, dict):
            return JSONResponse({"detail": "bad json"}, status_code=400)
        number = data.get("number")
        if number is not None and not _valid_number(number):
            return JSONResponse({"detail": "bad number"}, status_code=400)
        running = app.state.pipeline
        if running is None:
            return JSONResponse({"detail": "bot not running"}, status_code=503)
        return JSONResponse(await running.gate.nudge(number))

    return app


def run_console(settings: BotSettings, *, host: str = HOST, port: int = PORT) -> None:
    """Make a fresh key, write it for the phones, serve on loopback, remove the key on exit."""
    check_host(host)
    import uvicorn

    key = new_key()
    path = settings.console_key_path
    write_key(path, key)
    console = Console(key)
    log.info("console channel on %s:%s. Start a phone: python -m ordr.bot.phone", host, port)
    try:
        uvicorn.run(
            create_console_app(settings, console, port=port),
            host=host,
            port=port,
            workers=1,
            access_log=False,
        )
    finally:
        try:
            path.unlink()
        except OSError:
            pass
