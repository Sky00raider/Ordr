"""Fakes for the bot tests. No network, no paid calls."""

import asyncio
from types import SimpleNamespace
from typing import Any

from ordr.bot.channel import ChannelError
from ordr.bot.gate_client import GateUnavailable
from ordr.bot.mcp_tools import ToolResult
from ordr.bot.speech import SpeechError
from ordr.bot.tts import TtsError
from ordr.contracts import Action, Button, Incoming

PARENT = "1000000001"
KID = "2000000002"
MANDATE = "11111111-2222-3333-4444-555555555555"


def press(action: Action, who: str = PARENT, mid: str = "m1", mandate: str = MANDATE) -> Incoming:
    return Incoming(message_id=mid, number=who, action=action, ref=mandate)


def text(body: str, who: str = PARENT, mid: str = "t1") -> Incoming:
    return Incoming(message_id=mid, number=who, text=body)


class FakeChannel:
    """Records what was sent. `fail` makes the next sends raise, `fail_for` fails one number."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str, list[Button] | None]] = []
        self.fail = 0
        self.fail_for: set[str] = set()
        self.permanent = False
        self.voices: list[tuple[str, bytes, str]] = []
        self.voice_error: ChannelError | None = None
        self.audio_bytes: bytes = b"fake-ogg-bytes"
        self.audio_type: str = "audio/ogg"
        self.download_error: ChannelError | None = None
        self.downloads: list[str] = []

    def _maybe_fail(self, number: str) -> None:
        if number in self.fail_for or self.fail > 0:
            if self.fail > 0 and number not in self.fail_for:
                self.fail -= 1
            raise ChannelError("down", permanent=self.permanent)

    async def send_text(self, number: str, text: str) -> None:
        self._maybe_fail(number)
        self.sent.append(("text", number, text, None))

    async def send_buttons(self, number: str, text: str, buttons: list[Button]) -> None:
        self._maybe_fail(number)
        self.sent.append(("buttons", number, text, list(buttons)))

    async def send_voice(self, number: str, audio: bytes, audio_type: str) -> None:
        self._maybe_fail(number)
        if self.voice_error is not None:
            raise self.voice_error
        self.voices.append((number, audio, audio_type))
        self.sent.append(("voice", number, audio_type, None))

    async def send_list(
        self, number: str, text: str, buttons: list[Button], *, list_button: str = "Choose"
    ) -> None:
        self._maybe_fail(number)
        self.sent.append(("list", number, text, list(buttons)))

    async def forward_photo(self, number: str, photo_id: str) -> None:
        self._maybe_fail(number)
        self.sent.append(("photo", number, photo_id, None))

    async def send_buttons_with_link(
        self, number: str, text: str, buttons: list[Button], label: str, url: str
    ) -> None:
        self._maybe_fail(number)
        self.sent.append(("buttons_link", number, text, [*buttons, (label, url)]))

    async def download_audio(self, media_id: str, *, max_bytes: int = 0) -> tuple[bytes, str]:
        self.downloads.append(media_id)
        if self.download_error is not None:
            raise self.download_error
        return self.audio_bytes, self.audio_type

    def verify(self, headers: dict[str, str], body: bytes) -> bool:
        return True

    async def parse(self, body: bytes) -> list[Incoming]:
        return []

    def texts(self, number: str) -> list[str]:
        return [item[2] for item in self.sent if item[1] == number]


class FakeSpeaker:
    """Records TTS calls and returns synthetic OGG Opus bytes or raises `TtsError`."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.error: TtsError | None = None

    async def synthesize(self, text: str, lang: str) -> tuple[bytes, str]:
        self.calls.append((text, lang))
        if self.error is not None:
            raise self.error
        return b"OggS-fake-tts", "audio/ogg"

    async def close(self) -> None:
        pass


class FakeTranscriber:
    """Records STT calls and returns a scripted transcript or raises `SpeechError`."""

    def __init__(self, transcript: str = "two packets of milk") -> None:
        self.transcript = transcript
        self.calls: list[tuple[bytes, str, str]] = []
        self.error: SpeechError | None = None

    async def transcribe(self, audio: bytes, audio_type: str, lang: str) -> str:
        self.calls.append((audio, audio_type, lang))
        if self.error is not None:
            raise self.error
        return self.transcript

    async def close(self) -> None:
        pass


class FakeGate:
    """Stands in for the gate's /internal API."""

    def __init__(self) -> None:
        self.acts: list[tuple[str, str, str, str]] = []
        self.options: list[int | None] = []
        self.act_result: dict[str, Any] = {"ok": True, "code": "confirmed"}
        self.act_error: Exception | None = None
        self.rows: list[dict[str, Any]] = []
        self.acked: list[int] = []
        self.events: list[tuple[str, str, str]] = []
        self.log_text = (
            "Ordr log, newest last. Times are IST.\n2026-11-24 10:00:00  prepared  abcd1234\n"
        )
        self.outbox_errors = 0
        self.ack_error = False
        # Who each number is, as the gate's /internal/member would say. Edit per test.
        self.members: dict[str, dict[str, Any]] = {
            PARENT: {
                "member_id": "a" * 32,
                "role": "parent",
                "lang": "en",
                "voice": True,
                "label": "Amma",
            },
            KID: {
                "member_id": "b" * 32,
                "role": "kid",
                "lang": "en",
                "voice": False,
                "label": "Approver",
            },
        }
        self.member_error = False
        self.member_calls: list[str] = []
        self.asks: list[tuple[str, str]] = []
        self.ask_error = False
        self.commands: list[tuple[str, str | None, str | None]] = []
        self.command_code = "not_command"
        self.choices: list[tuple[str, str, list[dict[str, str]]]] = []
        self.choice_result: dict[str, Any] | None = None
        self.reorders: list[tuple[str, bool]] = []
        self.reorder_result: dict[str, Any] = {
            "ok": True,
            "code": "prepared",
            "mandate_id": MANDATE,
        }
        self.reorder_error = False
        self.wheres: list[str] = []
        self.where_result: dict[str, Any] = {"ok": True, "code": "status"}
        self.where_error = False
        # Problem report notes (PRD v1.5 s. 9D): (number, text, photo token)
        self.notes: list[tuple[str, str | None, str | None]] = []
        self.note_result: dict[str, Any] = {"ok": True, "code": "sent", "report_id": 7}
        self.nudges: list[str | None] = []
        self.nudge_result: dict[str, Any] = {"ok": True, "code": "nudged", "count": 1}

    async def act(
        self, number: str, message_id: str, action: str, ref: str, option: int | None = None
    ) -> dict:
        self.acts.append((number, message_id, action, ref))
        self.options.append(option)
        if self.act_error is not None:
            raise self.act_error
        return self.act_result

    async def outbox(self) -> list[dict[str, Any]]:
        if self.outbox_errors > 0:
            self.outbox_errors -= 1
            raise GateUnavailable("down")
        return [row for row in self.rows if row["id"] not in self.acked]

    async def ack(self, ids: list[int]) -> None:
        if self.ack_error:
            raise GateUnavailable("down")
        self.acked.extend(ids)

    async def log(self, number: str) -> str:
        return self.log_text

    async def member(self, number: str) -> dict[str, Any] | None:
        self.member_calls.append(number)
        if self.member_error:
            raise GateUnavailable("down")
        found = self.members.get(number)
        return dict(found) if found else None

    async def ask(self, number: str, kind: str) -> dict[str, Any]:
        if self.ask_error:
            raise GateUnavailable("down")
        self.asks.append((number, kind))
        return {"ok": True, "code": "asked"}

    async def command(
        self, number: str, *, text: str | None = None, contact: str | None = None
    ) -> dict[str, Any]:
        self.commands.append((number, text, contact))
        return {"ok": self.command_code != "not_command", "code": self.command_code}

    async def create_choice(
        self, number: str, question: str, options: list[dict[str, str]]
    ) -> dict[str, Any]:
        self.choices.append((number, question, list(options)))
        if self.choice_result is not None:
            return self.choice_result
        return {
            "ok": True,
            "code": "asked",
            "prompt_id": "c" * 32,
        }

    async def event(self, number: str, event: str, why: str) -> None:
        self.events.append((number, event, why))

    async def nudge(self, number: str | None = None) -> dict[str, Any]:
        self.nudges.append(number)
        return dict(self.nudge_result)

    async def reorder(self, number: str, *, prepare: bool) -> dict[str, Any]:
        """`reorder_result` is what the gate answers. Edit per test."""
        self.reorders.append((number, prepare))
        if self.reorder_error:
            raise GateUnavailable("down")
        return dict(self.reorder_result)

    async def problem_note(
        self, number: str, *, text: str | None = None, photo: str | None = None
    ) -> dict[str, Any]:
        self.notes.append((number, text, photo))
        return dict(self.note_result)

    async def where(self, number: str) -> dict[str, Any]:
        """ "Where is my order". `where_result` is what the gate answers. Edit per test."""
        self.wheres.append(number)
        if self.where_error:
            raise GateUnavailable("down")
        return dict(self.where_result)


class FakeReplier:
    """The model side of the pipeline. `gate` makes `reply` wait until set. `boom` raises."""

    def __init__(self, answer: str | None = "Which milk?") -> None:
        self.answer = answer
        self.calls: list[tuple[str, str]] = []
        self.langs: list[str | None] = []
        self.started = asyncio.Event()
        self.gate: asyncio.Event | None = None
        self.finished = 0
        self.boom = False
        self.notes: list[str | None] = []
        self.tracked: list[tuple[str, str]] = []
        self.picked: list[str] = []

    def track(self, number: str, mandate_id: str) -> None:
        self.tracked.append((number, mandate_id))

    def adding(self, number: str, mandate_id: str) -> None:
        self.tracked.append((number, mandate_id))

    def answered(self, number: str) -> None:
        self.picked.append(number)

    async def reply(
        self, number: str, text: str, lang: str | None = None, note: str | None = None
    ) -> str | None:
        self.calls.append((number, text))
        self.langs.append(lang)
        self.notes.append(note)
        self.started.set()
        if self.gate is not None:
            await self.gate.wait()
        if self.boom:
            raise RuntimeError("model broke")
        self.finished += 1
        return self.answer


class ForbiddenReplier:
    """Fails the test if the model is ever reached. Following a gate-made order is allowed."""

    def __init__(self) -> None:
        self.tracked: list[tuple[str, str]] = []
        self.picked: list[str] = []

    def track(self, number: str, mandate_id: str) -> None:
        self.tracked.append((number, mandate_id))

    def adding(self, number: str, mandate_id: str) -> None:
        self.tracked.append((number, mandate_id))

    def answered(self, number: str) -> None:
        self.picked.append(number)

    async def reply(
        self, number: str, text: str, lang: str | None = None, note: str | None = None
    ) -> str | None:
        raise AssertionError("the model was reached")


def row(
    row_id: int,
    number: str,
    text: str = "hello",
    buttons: list[dict] | None = None,
    kind: str = "k",
) -> dict[str, Any]:
    return {
        "id": row_id,
        "number": number,
        "kind": kind,
        "text": text,
        "speak": False,
        "lang": "en",
        "buttons": buttons or [],
    }


# ----- model fakes ---------------------------------------------------------------------------


def text_block(body: str) -> SimpleNamespace:
    return SimpleNamespace(type="text", text=body)


def thinking_block() -> SimpleNamespace:
    return SimpleNamespace(type="thinking", thinking="", signature="sig")


def tool_use(call_id: str, name: str, arguments: dict[str, Any]) -> SimpleNamespace:
    return SimpleNamespace(type="tool_use", id=call_id, name=name, input=arguments)


def response(blocks: list[Any], stop: str) -> SimpleNamespace:
    return SimpleNamespace(content=blocks, stop_reason=stop)


class FakeAnthropic:
    """`client.beta.messages.create(...)` that plays back scripted responses."""

    def __init__(self, script: list[Any]) -> None:
        self.script = list(script)
        self.requests: list[dict[str, Any]] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    async def _create(self, **kwargs: Any) -> Any:
        self.requests.append({**kwargs, "messages": list(kwargs["messages"])})
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        if callable(item):
            return await item()
        return item


TOOL_DEFS = [
    {"name": name, "description": name, "input_schema": {"type": "object", "properties": {}}}
    for name in (
        "search_products",
        "prepare_order",
        "get_order_status",
        "abort_order",
        "get_audit_log",
    )
]


class FakeTools:
    """A fake MCP connection. `results` maps a tool name to its ToolResult, or to a list of
    them given out in turn (the last one repeats)."""

    def __init__(self, results: dict[str, Any] | None = None) -> None:
        self.results = results or {}
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def __aenter__(self) -> "FakeTools":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def list_tools(self) -> list[dict[str, Any]]:
        return TOOL_DEFS

    async def call(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        self.calls.append((name, arguments))
        result = self.results.get(name, ToolResult(True, data={"ok": True}))
        if isinstance(result, list):
            return result.pop(0) if len(result) > 1 else result[0]
        return result
