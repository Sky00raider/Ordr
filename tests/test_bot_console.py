"""The console channel (dev only): loopback only, signed, same limits as WhatsApp. No network."""

import asyncio
import base64
import json
from pathlib import Path

import pytest
from bot_fakes import KID, MANDATE, PARENT
from fastapi.testclient import TestClient

from ordr.bot.channel import ChannelError, encode_button
from ordr.bot.console import (
    HOST,
    MAX_QUEUE,
    PORT,
    SIGNATURE_HEADER,
    TUNNEL_HEADERS,
    Console,
    check_host,
    create_console_app,
    run_console,
    sign,
)
from ordr.bot.phone import Phone
from ordr.bot.settings import BotSettings, StartupError, check_settings
from ordr.contracts import LABELS, Action, Button

# The phone passes a timeout per request; the in-memory TestClient warns about it and ignores it
pytestmark = pytest.mark.filterwarnings("ignore:You should not use the 'timeout' argument")

KEY = "k" * 64
BASE = f"http://{HOST}:{PORT}"


class RecordingPipeline:
    def __init__(self) -> None:
        self.handled = []

    async def handle(self, incoming) -> None:
        self.handled.append(incoming)


def make(*, client=(HOST, 50000), base_url=BASE):
    pipeline = RecordingPipeline()
    console = Console(KEY)
    app = create_console_app(BotSettings(), console, pipeline=pipeline)
    return TestClient(app, base_url=base_url, client=client), pipeline, console


def body(**fields) -> bytes:
    data = {"number": PARENT, "id": "abc123", "kind": "text", "text": "2 litres milk"} | fields
    return json.dumps(data).encode()


def post(client, raw: bytes, *, key: str | None = KEY, path="/console/send", headers=None):
    sent = {"content-type": "application/json", **(headers or {})}
    if key is not None:
        sent[SIGNATURE_HEADER] = sign(key, raw)
    return client.post(path, content=raw, headers=sent)


# ----- startup ---------------------------------------------------------------------------------


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "localhost", "192.168.1.5", ""])
def test_refuses_to_start_unless_bound_to_loopback(host):
    with pytest.raises(StartupError):
        check_host(host)
    with pytest.raises(StartupError):
        run_console(BotSettings(), host=host)


def test_refused_start_writes_no_key(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(StartupError):
        run_console(BotSettings(console_key_path=tmp_path / "console.key"), host="0.0.0.0")
    assert not (tmp_path / "console.key").exists()


def test_console_needs_no_provider_keys_but_still_the_gate_and_model():
    check_settings(BotSettings(channel="console", internal_token="t", anthropic_api_key="a"))
    with pytest.raises(StartupError, match="INTERNAL_TOKEN"):
        check_settings(BotSettings(channel="console", internal_token="", anthropic_api_key="a"))


def test_short_key_receives_nothing():
    console = Console("short")
    assert not console.can_receive
    raw = body()
    assert not console.verify({SIGNATURE_HEADER: sign("short", raw)}, raw)


# ----- the signature ---------------------------------------------------------------------------


def test_signed_text_reaches_the_pipeline():
    client, pipeline, _ = make()
    assert post(client, body()).status_code == 200
    [incoming] = pipeline.handled
    assert incoming.number == PARENT
    assert incoming.text == "2 litres milk"
    assert incoming.message_id == f"con:{PARENT}:abc123"


@pytest.mark.parametrize("key", [None, "x" * 64])
@pytest.mark.parametrize("path", ["/console/send", "/console/poll"])
def test_unsigned_or_wrongly_signed_gets_403(key, path):
    client, pipeline, _ = make()
    assert post(client, body(), key=key, path=path).status_code == 403
    assert pipeline.handled == []


def test_signature_covers_the_body():
    client, pipeline, _ = make()
    signature = sign(KEY, body())
    response = client.post(
        "/console/send", content=body(text="tampered"), headers={SIGNATURE_HEADER: signature}
    )
    assert response.status_code == 403
    assert pipeline.handled == []


def test_no_webhook_routes_in_console_mode():
    client, _, _ = make()
    raw = body()
    for path in ("/webhook", "/vonage/inbound", "/docs", "/openapi.json"):
        assert post(client, raw, path=path).status_code in (404, 405)


# ----- loopback only ---------------------------------------------------------------------------


@pytest.mark.parametrize("header", TUNNEL_HEADERS)
def test_tunnel_or_proxy_headers_get_403_even_when_signed(header):
    client, pipeline, _ = make()
    assert post(client, body(), headers={header: "203.0.113.9"}).status_code == 403
    assert pipeline.handled == []


@pytest.mark.parametrize("host", ["abc.trycloudflare.com", "evil.example:8006", "127.0.0.1:8003"])
def test_foreign_host_header_gets_403(host):
    client, pipeline, _ = make()
    assert post(client, body(), headers={"host": host}).status_code == 403
    assert pipeline.handled == []


def test_localhost_host_header_is_fine():
    client, _, _ = make()
    assert post(client, body(), headers={"host": f"localhost:{PORT}"}).status_code == 200


def test_non_loopback_client_gets_403():
    client, pipeline, _ = make(client=("192.168.1.5", 50000))
    assert post(client, body()).status_code == 403
    assert pipeline.handled == []


def test_server_not_on_loopback_gets_403():
    client, pipeline, _ = make(base_url=f"http://0.0.0.0:{PORT}")
    assert post(client, body(), headers={"host": f"{HOST}:{PORT}"}).status_code == 403
    assert pipeline.handled == []


# ----- parsing ---------------------------------------------------------------------------------


def test_button_press_round_trips():
    client, pipeline, _ = make()
    buttons = [
        Button(Action.APPROVE, MANDATE, LABELS[Action.APPROVE]),
        Button(Action.PICK, "f" * 32, "Amul", 2),
    ]
    for i, button in enumerate(buttons):
        raw = body(number=KID, id=f"b{i}", kind="button", button=encode_button(button))
        assert post(client, raw).status_code == 200
    for incoming, button in zip(pipeline.handled, buttons, strict=True):
        assert (incoming.action, incoming.ref, incoming.option) == (
            button.action,
            button.ref,
            button.option,
        )
        assert incoming.number == KID and incoming.text is None


@pytest.mark.parametrize(
    "fields",
    [
        {"number": "+911234"},
        {"number": "abc"},
        {"number": "1" * 21},
        {"id": ""},
        {"id": "a:b"},
        {"kind": "text", "text": "   "},
        {"kind": "button", "button": "approve"},
        {"kind": "button", "button": "nope:x"},
        {"kind": "voice", "audio": "!!!", "audio_type": "audio/ogg"},
        {"kind": "voice", "audio": base64.b64encode(b"x").decode(), "audio_type": "text/html"},
        {"kind": "sticker"},
    ],
)
def test_bad_messages_are_400_and_never_reach_the_pipeline(fields):
    client, pipeline, _ = make()
    assert post(client, body(**fields)).status_code == 400
    assert pipeline.handled == []


async def test_voice_and_contact_parse():
    console = Console(KEY)
    audio = b"OggS-fake"
    [voice] = await console.parse(
        body(kind="voice", audio=base64.b64encode(audio).decode(), audio_type="audio/ogg")
    )
    assert voice.audio == audio and voice.audio_type == "audio/ogg" and voice.audio_id is None
    [card] = await console.parse(body(kind="contact", contact=KID))
    assert card.contact == KID
    [bad] = await console.parse(body(kind="contact", contact="+91 not a number"))
    assert bad.contact == ""


# ----- sending ---------------------------------------------------------------------------------


async def test_sends_queue_per_number_in_order():
    console = Console(KEY)
    approve = Button(Action.APPROVE, MANDATE, LABELS[Action.APPROVE])
    await console.send_text(PARENT, "hello")
    await console.send_buttons(KID, "Card", [approve])
    await console.send_voice(PARENT, b"x" * 2048, "audio/ogg")
    assert await console.take(PARENT, 0) == [
        {"kind": "text", "text": "hello"},
        {"kind": "voice", "bytes": 2048, "audio_type": "audio/ogg"},
    ]
    assert await console.take(KID, 0) == [
        {
            "kind": "buttons",
            "text": "Card",
            "buttons": [{"id": encode_button(approve), "label": approve.label}],
        }
    ]
    assert await console.take(PARENT, 0) == []


async def test_keeps_whatsapp_limits():
    console = Console(KEY)
    ok = Button(Action.APPROVE, MANDATE, "ok")
    with pytest.raises(ChannelError):
        await console.send_buttons(PARENT, "x", [ok, ok, ok, ok])
    with pytest.raises(ChannelError):
        await console.send_buttons(PARENT, "x" * 1025, [ok])
    with pytest.raises(ChannelError):
        await console.send_buttons(PARENT, "x", [Button(Action.APPROVE, MANDATE, "y" * 21)])
    with pytest.raises(ChannelError):
        await console.send_text(PARENT, "x" * 4097)
    with pytest.raises(ChannelError):
        await console.download_audio("anything")


async def test_full_inbox_fails_softly_so_the_outbox_retries():
    console = Console(KEY)
    for _ in range(MAX_QUEUE):
        await console.send_text(PARENT, "hi")
    with pytest.raises(ChannelError) as caught:
        await console.send_text(PARENT, "one more")
    assert not caught.value.permanent


async def test_take_waits_for_the_first_message():
    console = Console(KEY)
    waiting = asyncio.create_task(console.take(PARENT, 5))
    await asyncio.sleep(0.01)
    await console.send_text(PARENT, "late")
    assert await asyncio.wait_for(waiting, 1) == [{"kind": "text", "text": "late"}]


def test_poll_returns_what_was_sent():
    client, _, console = make()
    asyncio.run(console.send_text(PARENT, "Your order"))
    response = post(client, json.dumps({"number": PARENT}).encode(), path="/console/poll")
    assert response.status_code == 200
    assert response.json() == {"messages": [{"kind": "text", "text": "Your order"}]}


# ----- the terminal phone ----------------------------------------------------------------------


def phone_against(tmp_path: Path):
    """A phone wired to the console app in memory, through the same signing code."""
    test_client, pipeline, console = make()
    key_path = tmp_path / "console.key"
    key_path.write_text(KEY, encoding="ascii")
    return Phone(PARENT, key_path, client=test_client), pipeline, console


def test_phone_taps_the_latest_buttons_by_number(tmp_path):
    phone, pipeline, _ = phone_against(tmp_path)
    confirm = Button(Action.CONFIRM, MANDATE, LABELS[Action.CONFIRM])
    stop = Button(Action.STOP, MANDATE, LABELS[Action.STOP])
    shown = phone.show(
        {
            "kind": "buttons",
            "text": "Read-back",
            "buttons": [{"id": encode_button(b), "label": b.label} for b in (confirm, stop)],
        }
    )
    assert f"[1] {confirm.label}" in shown and f"[2] {stop.label}" in shown
    assert phone.handle_line("2") == ""
    assert phone.handle_line("3").startswith("(tap 1 to 2")
    [incoming] = pipeline.handled
    assert (incoming.action, incoming.ref) == (Action.STOP, MANDATE)


def test_phone_sends_text_and_say(tmp_path):
    phone, pipeline, _ = phone_against(tmp_path)
    assert phone.handle_line("1").startswith("(no buttons")
    assert phone.handle_line("/say 1") == ""
    assert phone.handle_line("rice 5 kg") == ""
    assert [i.text for i in pipeline.handled] == ["1", "rice 5 kg"]


def test_phone_sends_a_voice_file(tmp_path):
    phone, pipeline, _ = phone_against(tmp_path)
    note = tmp_path / "note.ogg"
    note.write_bytes(b"OggS-fake-audio")
    assert phone.handle_line(f"/voice {note}") == ""
    assert phone.handle_line(f"/voice {tmp_path / 'note.txt'}").startswith("(/voice")
    [incoming] = pipeline.handled
    assert incoming.audio == b"OggS-fake-audio" and incoming.audio_type == "audio/ogg"


def test_phone_shows_voice_notes_as_a_line(tmp_path):
    phone, _, _ = phone_against(tmp_path)
    assert phone.show({"kind": "voice", "bytes": 14_000, "audio_type": "audio/ogg"}) == (
        "[voice note, 14 KB, audio/ogg]"
    )


def test_phone_polls_through_the_signature(tmp_path):
    phone, _, console = phone_against(tmp_path)
    asyncio.run(console.send_text(PARENT, "hi"))
    # The real phone waits up to 25 s. A queued message comes back at once
    assert phone.poll() == [{"kind": "text", "text": "hi"}]
