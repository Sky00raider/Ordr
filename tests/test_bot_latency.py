"""Latency part 1 (PRD v1.5 s. 11D): text first, voice notes in the background, order kept per
person, step timings with no content, Telegram chat actions. Fakes only, no network."""

import asyncio
import json
import logging
import re
from types import SimpleNamespace

import httpx
import pytest
from bot_fakes import (
    KID,
    MANDATE,
    PARENT,
    FakeAnthropic,
    FakeChannel,
    FakeGate,
    FakeReplier,
    FakeSpeaker,
    FakeTranscriber,
    row,
    text,
)

from ordr.bot.channel import ChannelError
from ordr.bot.console import Console
from ordr.bot.lanes import Lanes, showing
from ordr.bot.meta import Meta
from ordr.bot.outbox import Outbox
from ordr.bot.pipeline import Pipeline
from ordr.bot.seen import SeenStore
from ordr.bot.telegram import Telegram
from ordr.bot.timing import Trace, count_model_rounds, tracing
from ordr.bot.vonage import Vonage
from ordr.contracts import Incoming

OTHER = "1000000003"  # a second asker
CONFIRM = [{"action": "confirm", "ref": "m1", "label": "✅ Confirm"}]
TIMING_LINE = re.compile(r"^timing( order)?( [a-z][a-z0-9_.]*=([a-z][a-z0-9_]*|\d+ms|\d+))+$")


@pytest.fixture
def seen(tmp_path):
    store = SeenStore(tmp_path / "bot.db")
    yield store
    store.close()


class SlowSpeaker(FakeSpeaker):
    """Text-to-speech that waits until `release` is set (for one number's text, if `only`)."""

    def __init__(self, only: str | None = None) -> None:
        super().__init__()
        self.release = asyncio.Event()
        self.only = only

    async def synthesize(self, text: str, lang: str) -> tuple[bytes, str]:
        if self.only is None or self.only in text:
            await self.release.wait()
        return await super().synthesize(text, lang)


class ActionChannel(FakeChannel):
    """A channel with chat actions, like Telegram."""

    def __init__(self) -> None:
        super().__init__()
        self.actions: list[tuple[str, str]] = []

    async def send_chat_action(self, number: str, action: str) -> None:
        self.actions.append((number, action))


async def settle(rounds: int = 20) -> None:
    for _ in range(rounds):
        await asyncio.sleep(0)


def spoken_row(row_id: int, number: str, body: str, kind: str = "readback") -> dict:
    r = row(row_id, number, body, buttons=CONFIRM if kind == "readback" else None, kind=kind)
    r["speak"] = True
    return r


def two_askers() -> FakeGate:
    gate = FakeGate()
    gate.members[OTHER] = dict(gate.members[PARENT], member_id="c" * 32, label="Cook")
    return gate


# ----- text first ----------------------------------------------------------------------------


async def test_outbox_sends_the_text_before_the_voice_note_is_even_made():
    gate, channel, tts = FakeGate(), FakeChannel(), SlowSpeaker()
    outbox = Outbox(gate, channel, tts=tts)
    gate.rows = [spoken_row(1, PARENT, "Please check your order:")]
    assert await outbox.tick() is True
    # The read-back is on the phone and acked while the voice note is still being made.
    assert [s[0] for s in channel.sent] == ["buttons"] and gate.acked == [1]
    tts.release.set()
    await outbox.drain()
    assert [s[0] for s in channel.sent] == ["buttons", "voice"]


async def test_pipeline_sends_the_text_before_the_voice_note_is_even_made(seen):
    gate, channel, tts = FakeGate(), FakeChannel(), SlowSpeaker()
    pipeline = Pipeline(
        seen=seen, gate=gate, channel=channel, llm=FakeReplier("Which milk?"), tts=tts
    )
    await pipeline.handle(text("milk", PARENT, "a1"))  # returns without waiting for the voice
    assert channel.sent == [("text", PARENT, "Which milk?", None)]
    tts.release.set()
    await pipeline.drain()
    assert [s[0] for s in channel.sent] == ["text", "voice"]


# ----- one person's voice note never holds up another person -------------------------------


async def test_slow_tts_for_one_person_does_not_delay_another_persons_rows():
    gate, channel, tts = FakeGate(), FakeChannel(), SlowSpeaker()
    outbox = Outbox(gate, channel, tts=tts)
    gate.rows = [spoken_row(1, PARENT, "Please check your order:")]
    assert await outbox.tick(wait=False) is True
    await settle()
    # Next rounds, while the parent's voice note is still being made.
    gate.rows += [row(2, KID, "Order from Amma")]
    await outbox.tick(wait=False)
    await settle()
    gate.rows += [row(4, KID, "Paid")]
    await outbox.tick(wait=False)
    await settle()
    assert channel.texts(KID) == ["Order from Amma", "Paid"]
    assert 2 in gate.acked and 4 in gate.acked
    assert [s[0] for s in channel.sent if s[1] == PARENT] == ["buttons"]
    tts.release.set()
    await outbox.drain()
    assert [s[0] for s in channel.sent if s[1] == PARENT] == ["buttons", "voice"]


async def test_slow_tts_in_the_pipeline_does_not_delay_another_asker(seen):
    gate, channel, tts = two_askers(), FakeChannel(), SlowSpeaker()
    llm = FakeReplier("Which milk?")
    pipeline = Pipeline(seen=seen, gate=gate, channel=channel, llm=llm, tts=tts)
    await pipeline.handle(text("milk", PARENT, "p1"))
    gate.members[OTHER]["voice"] = False
    await asyncio.wait_for(pipeline.handle(text("rice", OTHER, "o1")), timeout=1)
    assert channel.texts(OTHER) == ["Which milk?"]
    assert [s[0] for s in channel.sent if s[1] == PARENT] == ["text"]
    tts.release.set()
    await pipeline.drain()


async def test_a_persons_messages_never_overtake_each_other(seen):
    """Text 1, voice 1, text 2, voice 2 when each voice note is ready before the next text."""
    gate, channel, tts = FakeGate(), FakeChannel(), FakeSpeaker()
    outbox = Outbox(gate, channel, tts=tts)
    pipeline = Pipeline(seen=seen, gate=gate, channel=channel, llm=FakeReplier("second"), tts=tts)
    gate.rows = [spoken_row(1, PARENT, "first", kind="held")]
    await outbox.tick()
    await settle()
    await pipeline.handle(text("milk", PARENT, "s1"))
    await pipeline.drain()
    assert [(s[0], s[2]) for s in channel.sent] == [
        ("text", "first"),
        ("voice", "audio/ogg"),
        ("text", "second"),
        ("voice", "audio/ogg"),
    ]


async def test_a_voice_note_already_made_is_sent_before_the_next_text(seen):
    """Only a voice note still being made is dropped. One being sent keeps its place."""

    class SlowVoice(FakeChannel):
        def __init__(self) -> None:
            super().__init__()
            self.release = asyncio.Event()

        async def send_voice(self, number: str, audio: bytes, audio_type: str) -> None:
            await self.release.wait()
            await super().send_voice(number, audio, audio_type)

    gate, channel, tts = FakeGate(), SlowVoice(), FakeSpeaker()
    outbox = Outbox(gate, channel, tts=tts)
    gate.rows = [spoken_row(1, PARENT, "first", kind="held"), row(2, PARENT, "second")]
    await outbox.tick(wait=False)
    await settle()
    assert channel.texts(PARENT) == ["first"]  # the voice note is on its way: "second" waits
    channel.release.set()
    await outbox.drain()
    assert [(s[0], s[2]) for s in channel.sent] == [
        ("text", "first"),
        ("voice", "audio/ogg"),
        ("text", "second"),
    ]


async def test_a_slow_readback_voice_note_does_not_delay_the_next_text_for_that_person(caplog):
    gate, channel, tts = FakeGate(), FakeChannel(), SlowSpeaker(only="check")
    outbox = Outbox(gate, channel, tts=tts)
    gate.rows = [spoken_row(1, PARENT, "Please check your order:")]
    await outbox.tick(wait=False)
    await settle()
    gate.rows += [spoken_row(2, PARENT, "Sent to the approver.", kind="sent_to_kid")]
    with caplog.at_level(logging.INFO, logger="ordr.bot.lanes"):
        await asyncio.wait_for(outbox.tick(), timeout=1)  # the read-back's TTS never finishes
        await outbox.drain()
    assert [(s[0], s[2]) for s in channel.sent] == [
        ("buttons", "Please check your order:"),
        ("text", "Sent to the approver."),
        ("voice", "audio/ogg"),
    ]
    assert gate.acked == [1, 2]
    assert [call[0] for call in tts.calls] == ["Sent to the approver."]  # read-back's was dropped
    assert "voice note skipped: superseded" in caplog.text


# ----- the same row is never sent twice ------------------------------------------------------


async def test_a_read_that_started_before_an_ack_landed_does_not_send_the_row_again():
    """tick() reads X, X's delivery acks it and finishes, then the stale read returns X."""

    class RacyGate(FakeGate):
        def __init__(self) -> None:
            super().__init__()
            self.acked_now = asyncio.Event()
            self.stale_read = False

        async def ack(self, ids: list[int]) -> None:
            await super().ack(ids)
            self.acked_now.set()

        async def outbox(self) -> list[dict]:
            rows = await super().outbox()  # read before the ack
            if self.stale_read:
                await self.acked_now.wait()  # the ack lands while this read is in flight
                for _ in range(20):
                    await asyncio.sleep(0)  # and the delivery finishes
            return rows

    gate, channel = RacyGate(), FakeChannel()
    outbox = Outbox(gate, channel)
    channel_gate = asyncio.Event()
    real_send = channel.send_text

    async def slow_send(number: str, body: str) -> None:
        await channel_gate.wait()
        await real_send(number, body)

    channel.send_text = slow_send
    gate.rows = [row(1, PARENT, "pay now")]
    await outbox.tick(wait=False)  # delivery of row 1 starts and waits on the send
    await settle()
    gate.stale_read = True
    second = asyncio.ensure_future(outbox.tick(wait=False))  # reads row 1, not yet acked
    await settle()
    channel_gate.set()  # row 1 is sent and acked; its delivery ends
    await second
    await outbox.drain()
    assert channel.texts(PARENT) == ["pay now"]
    assert gate.acked == [1]


async def test_recent_acks_are_bounded_by_count_and_age():
    from ordr.bot import outbox as outbox_module

    now = [0.0]
    gate, channel = FakeGate(), FakeChannel()
    outbox = Outbox(gate, channel, clock_fn=lambda: now[0])
    gate.rows = [row(i, PARENT, f"m{i}") for i in range(outbox_module.RECENT_ACKS + 10)]
    await outbox.tick()
    await outbox.tick()  # trims to the bound
    assert len(outbox._acked) == outbox_module.RECENT_ACKS
    now[0] = outbox_module.RECENT_ACK_SECONDS + 1
    await outbox.tick()
    assert len(outbox._acked) == 0


# ----- failures ------------------------------------------------------------------------------


async def test_a_failed_voice_note_still_sends_and_acks_the_text(caplog):
    gate, channel = FakeGate(), FakeChannel()
    channel.voice_error = ChannelError("voice down")
    outbox = Outbox(gate, channel, tts=FakeSpeaker())
    gate.rows = [spoken_row(1, PARENT, "Please check your order:"), row(2, PARENT, "next")]
    with caplog.at_level(logging.WARNING):
        assert await outbox.tick() is True
        await outbox.drain()
    assert channel.texts(PARENT) == ["Please check your order:", "next"]
    assert gate.acked == [1, 2]
    assert "voice note skipped: ChannelError" in caplog.text


async def test_a_failed_text_sends_no_voice_note_and_the_row_is_tried_again():
    gate, channel, tts = FakeGate(), FakeChannel(), FakeSpeaker()
    outbox = Outbox(gate, channel, tts=tts)
    gate.rows = [spoken_row(1, PARENT, "Please check your order:")]
    channel.fail_for = {PARENT}
    assert await outbox.tick() is False
    await outbox.drain()
    assert channel.sent == [] and gate.acked == []
    channel.fail_for = set()
    assert await outbox.tick() is True
    await outbox.drain()
    assert [s[0] for s in channel.sent] == ["buttons", "voice"] and gate.acked == [1]


async def test_a_late_failure_counts_toward_the_next_round():
    gate, channel = FakeGate(), FakeChannel()
    outbox = Outbox(gate, channel)
    gate.rows = [row(1, PARENT, "x")]
    channel.fail_for = {PARENT}
    assert await outbox.tick(wait=False) is True  # not known yet
    await outbox.drain()
    channel.fail_for = set()
    gate.rows = []
    assert await outbox.tick(wait=False) is False  # the failure shows up here, once
    assert await outbox.tick(wait=False) is True


# ----- timing lines --------------------------------------------------------------------------


async def test_timing_lines_hold_only_step_names_and_milliseconds(seen, caplog):
    transcript = "two packets of milk, call 9876543210"
    answer = "Which milk? Rs 345"
    gate, channel, tts = FakeGate(), FakeChannel(), FakeSpeaker()
    pipeline = Pipeline(
        seen=seen,
        gate=gate,
        channel=channel,
        llm=FakeReplier(answer),
        stt=FakeTranscriber(transcript),
        tts=tts,
    )
    outbox = Outbox(gate, channel, tts=tts)
    voice = Incoming(message_id="v1", number=PARENT, audio_id="file-123", audio_type="audio/ogg")
    with caplog.at_level(logging.INFO, logger="ordr.bot.timing"):
        await pipeline.handle(voice)
        await pipeline.drain()
        gate.rows = [spoken_row(1, PARENT, f"Please check your order: milk Rs 345 {MANDATE}")]
        await outbox.tick()
        await outbox.drain()
    lines = [r.getMessage() for r in caplog.records if r.name == "ordr.bot.timing"]
    assert len(lines) == 3, lines
    for line in lines:
        assert TIMING_LINE.match(line), line
        for secret in (PARENT, "9876543210", "Rs 345", "milk", "file-123", MANDATE, "Which"):
            assert secret not in line
    incoming, out, order = lines
    for step in ("download", "stt", "model", "send.text", "tts", "send.voice"):
        assert f" {step}=" in incoming, step
    assert incoming.startswith("timing in=voice ") and " rounds=0 " in incoming
    assert out.startswith("timing out=readback ") and " send.voice=" in out
    assert order.startswith("timing order from=voice readback_text=")
    assert " readback_voice=" in order


async def test_gate_calls_are_timed_by_route_only():
    from ordr.bot.gate_client import HttpGate

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"role": "parent", "lang": "en"})

    client = httpx.AsyncClient(base_url="http://gate", transport=httpx.MockTransport(handler))
    gate = HttpGate("http://gate", "internal-token-value", client=client)
    trace = Trace("in", "text")
    with tracing(trace):
        await gate.member(PARENT)
        await gate.ask(PARENT, "lang")
    assert [name for name, _ in trace.steps] == ["gate.member", "gate.ask"]
    await gate.close()


def test_a_kind_or_step_that_is_not_a_plain_word_is_logged_as_other():
    trace = Trace("out", "Hello Amma 9876543210")
    trace.add("tool.Search Milk", 0.01)
    assert trace.label == "out=other"
    assert TIMING_LINE.match(trace.line()) and "9876543210" not in trace.line()


async def test_model_rounds_are_counted_without_changing_the_client():
    fake = FakeAnthropic([SimpleNamespace(content=[], stop_reason="end_turn")] * 2)
    llm = SimpleNamespace(client=fake)
    count_model_rounds(llm)
    count_model_rounds(llm)  # once only
    trace = Trace("in", "text")
    with tracing(trace):
        await llm.client.beta.messages.create(model="m", messages=[])
        await llm.client.beta.messages.create(model="m", messages=[])
    assert [name for name, _ in trace.steps] == ["model.round", "model.round"]
    assert len(fake.requests) == 2 and llm.client.requests is fake.requests


# ----- chat actions --------------------------------------------------------------------------


async def test_typing_while_the_model_works_and_record_voice_while_making_a_voice_note(seen):
    gate, channel, tts = FakeGate(), ActionChannel(), SlowSpeaker()
    llm = FakeReplier("Which milk?")
    llm.gate = asyncio.Event()
    pipeline = Pipeline(seen=seen, gate=gate, channel=channel, llm=llm, tts=tts)
    task = asyncio.ensure_future(pipeline.handle(text("milk", PARENT, "c1")))
    await llm.started.wait()
    await settle()
    assert channel.actions == [(PARENT, "typing")]
    llm.gate.set()
    await task
    await settle()
    assert channel.actions == [(PARENT, "typing"), (PARENT, "record_voice")]
    tts.release.set()
    await pipeline.drain()
    assert channel.actions == [(PARENT, "typing"), (PARENT, "record_voice")]


async def test_no_chat_actions_for_a_voice_off_person_or_on_channels_without_them(seen):
    gate, channel = FakeGate(), ActionChannel()
    gate.members[PARENT]["voice"] = False
    outbox = Outbox(gate, channel, tts=FakeSpeaker())
    gate.rows = [row(1, PARENT, "plain")]
    await outbox.tick()
    await outbox.drain()
    assert channel.actions == []
    # Only Telegram has chat actions. WhatsApp (Meta, Vonage) and the console send nothing extra.
    for other in (Meta, Vonage, Console):
        assert not hasattr(other, "send_chat_action")
    plain = FakeChannel()
    async with showing(plain, PARENT, "typing"):
        pass
    assert plain.sent == []


async def test_telegram_sends_the_chat_action_and_refuses_unknown_ones():
    calls: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.url.path.rsplit("/", 1)[-1], json.loads(request.content)))
        return httpx.Response(200, json={"ok": True, "result": True})

    tg = Telegram("123:abc", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    await tg.send_chat_action(PARENT, "typing")
    await tg.send_chat_action(PARENT, "record_voice")
    with pytest.raises(ChannelError):
        await tg.send_chat_action(PARENT, "upload_photo")
    assert calls == [
        ("sendChatAction", {"chat_id": int(PARENT), "action": "typing"}),
        ("sendChatAction", {"chat_id": int(PARENT), "action": "record_voice"}),
    ]
    await tg.close()


async def test_a_failing_chat_action_never_stops_the_work():
    class Broken(FakeChannel):
        async def send_chat_action(self, number: str, action: str) -> None:
            raise ChannelError("telegram sendChatAction answered 429")

    done = False
    async with showing(Broken(), PARENT, "typing"):
        await asyncio.sleep(0)
        done = True
    assert done


async def test_lanes_run_different_people_in_parallel_and_one_person_in_order():
    lanes, seen_order = Lanes(), []
    hold = asyncio.Event()

    async def job(name: str, wait: bool = False) -> None:
        if wait:
            await hold.wait()
        seen_order.append(name)

    lanes.submit("a", lambda: job("a1", wait=True))
    lanes.submit("a", lambda: job("a2"))
    lanes.submit("b", lambda: job("b1"))
    await settle()
    assert seen_order == ["b1"] and lanes.busy("a") and not lanes.busy("b")
    hold.set()
    await lanes.drain()
    assert seen_order == ["b1", "a1", "a2"] and not lanes.busy("a")
