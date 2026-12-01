"""The outbox sender: exact text, ack only after a send, order kept, one failure never stops it."""

import asyncio

import pytest
from bot_fakes import KID, PARENT, FakeChannel, FakeGate, row

from ordr.bot.channel import BadMessage, ChannelError
from ordr.bot.outbox import Outbox
from ordr.contracts import Action


def make():
    gate, channel = FakeGate(), FakeChannel()
    return Outbox(gate, channel, interval=0.01), gate, channel


async def test_text_and_buttons_are_sent_exactly_as_given_and_then_acked():
    outbox, gate, channel = make()
    buttons = [
        {"action": "confirm", "ref": "m-1", "label": "Confirm"},
        {"action": "stop", "ref": "m-1", "label": "Stop"},
    ]
    text = "  Line one\n\nLine   two with  spaces, ಕನ್ನಡ  "
    gate.rows = [row(1, PARENT, text, buttons), row(2, KID, "plain")]
    assert await outbox.tick() is True
    kind, number, sent_text, sent_buttons = channel.sent[0]
    assert (kind, number, sent_text) == ("buttons", PARENT, text)
    assert [(b.action, b.ref, b.label) for b in sent_buttons] == [
        (Action.CONFIRM, "m-1", "Confirm"),
        (Action.STOP, "m-1", "Stop"),
    ]
    assert channel.sent[1] == ("text", KID, "plain", None)
    assert gate.acked == [1, 2]


async def test_a_failed_send_is_not_acked_and_is_tried_again():
    outbox, gate, channel = make()
    gate.rows = [row(1, PARENT, "first")]
    channel.fail = 1
    assert await outbox.tick() is False
    assert gate.acked == [] and channel.sent == []
    assert await outbox.tick() is True
    assert gate.acked == [1] and channel.texts(PARENT) == ["first"]


async def test_order_is_kept_for_a_person_when_an_earlier_row_fails():
    outbox, gate, channel = make()
    gate.rows = [row(1, PARENT, "readback"), row(2, PARENT, "second"), row(3, KID, "kid card")]
    channel.fail_for = {PARENT}
    assert await outbox.tick() is False
    # The parent's row 1 failed, so row 2 waits behind it. The kid's row still goes.
    assert gate.acked == [3]
    assert channel.texts(PARENT) == []
    channel.fail_for = set()
    assert await outbox.tick() is True
    assert channel.texts(PARENT) == ["readback", "second"]
    assert gate.acked == [3, 1, 2]


async def test_a_permanent_failure_is_still_never_acked():
    outbox, gate, channel = make()
    gate.rows = [row(1, PARENT, "x")]
    channel.fail_for = {PARENT}
    channel.permanent = True
    for _ in range(3):
        assert await outbox.tick() is False
    assert gate.acked == []


async def test_a_malformed_row_is_skipped_and_never_holds_up_the_rows_after_it():
    outbox, gate, channel = make()
    bad = row(1, PARENT, "x", [{"action": "not-an-action", "ref": "m", "label": "Hi"}])
    gate.rows = [bad, row(2, PARENT, "next"), row(3, KID, "fine")]
    await outbox.tick()
    assert sorted(gate.acked) == [1, 2, 3]
    assert channel.texts(PARENT) == ["next"]


async def test_a_bad_message_is_skipped_and_the_next_row_still_goes():
    outbox, gate, channel = make()
    sent: list[str] = []

    async def refuse_long(number, text):
        if text == "too long":
            raise BadMessage("text over the limit")
        sent.append(text)

    channel.send_text = refuse_long
    gate.rows = [row(1, PARENT, "too long"), row(2, PARENT, "after")]
    assert await outbox.tick() is True
    assert gate.acked == [1, 2] and sent == ["after"]


async def test_when_the_ack_fails_the_row_is_sent_again_next_round():
    outbox, gate, channel = make()
    gate.rows = [row(1, PARENT, "pay now")]
    gate.ack_error = True
    assert await outbox.tick() is False
    gate.ack_error = False
    assert await outbox.tick() is True
    assert channel.texts(PARENT) == ["pay now", "pay now"]  # safe: buttons are single use
    assert gate.acked == [1]


async def test_gate_down_does_not_stop_the_loop():
    outbox, gate, channel = make()
    gate.outbox_errors = 2
    gate.rows = [row(1, PARENT, "hello")]
    task = asyncio.create_task(outbox.run())
    for _ in range(200):
        if gate.acked:
            break
        await asyncio.sleep(0.02)
    task.cancel()
    assert gate.acked == [1]
    assert channel.texts(PARENT) == ["hello"]


async def test_an_unexpected_error_in_a_round_does_not_stop_the_loop():
    outbox, gate, channel = make()
    calls = {"n": 0}
    real = outbox.tick

    async def flaky(**kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("surprise")
        return await real(**kwargs)

    outbox.tick = flaky
    gate.rows = [row(1, PARENT, "hello")]
    task = asyncio.create_task(outbox.run())
    for _ in range(200):
        if gate.acked:
            break
        await asyncio.sleep(0.02)
    task.cancel()
    assert gate.acked == [1]


async def test_outbox_sends_buttons_before_the_voice_note_and_falls_back_on_tts_error():
    from bot_fakes import FakeSpeaker

    from ordr.bot.tts import TtsError

    gate, channel = FakeGate(), FakeChannel()
    tts = FakeSpeaker()
    outbox = Outbox(gate, channel, interval=0.01, tts=tts)
    r1 = row(
        1,
        PARENT,
        "Order: Milk 500 ml.",
        buttons=[{"action": "confirm", "ref": "m1", "label": "✅ Confirm"}],
        kind="readback",
    )
    r1["speak"] = True
    r1["lang"] = "en"
    r2 = row(2, KID, "Order from Amma", kind="kid_card")
    r2["speak"] = False
    gate.rows = [r1, r2]

    assert await outbox.tick() is True
    await outbox.drain()
    # Text first: the asker can tap at once. The kid's text does not wait for the voice note.
    assert [s[0] for s in channel.sent] == ["buttons", "text", "voice"]
    assert len(tts.calls) == 1
    assert "Tap the green tick to confirm." in tts.calls[0][0]

    # TTS failure must never block sending the text/buttons row.
    tts.error = TtsError("tts down")
    r3 = row(3, PARENT, "Order is in line.", kind="held")
    r3["speak"] = True
    gate.rows = [r3]
    assert await outbox.tick() is True
    await outbox.drain()
    assert channel.texts(PARENT)[-1] == "Order is in line."
    assert 3 in gate.acked


async def test_outbox_routes_more_than_three_buttons_to_send_list():
    from bot_fakes import FakeChannel, FakeGate, row

    from ordr.bot.outbox import Outbox

    gate = FakeGate()
    channel = FakeChannel()
    prompt_id = "r" * 32
    gate.rows = [
        row(
            1,
            KID,
            "Choose who to remove:",
            buttons=[
                {
                    "action": "remove_member",
                    "ref": prompt_id,
                    "label": f"❌ {i + 1}. A",
                    "option": i,
                }
                for i in range(4)
            ],
            kind="remove_choose",
        )
    ]
    assert await Outbox(gate, channel).tick() is True
    assert channel.sent[0][0] == "list"
    assert len(channel.sent[0][3]) == 4


async def test_outbox_routes_choice_ask_with_four_or_more_buttons_to_send_list():
    from bot_fakes import PARENT, FakeChannel, FakeGate, row

    from ordr.bot.outbox import Outbox

    gate = FakeGate()
    channel = FakeChannel()
    prompt_id = "c" * 32
    buttons = [
        {"action": "pick", "ref": prompt_id, "label": f"Nandini Milk Pack {i}", "option": i}
        for i in range(4)
    ]
    buttons.append({"action": "say_again", "ref": prompt_id, "label": "🎤 Say again"})
    gate.rows = [row(1, PARENT, "Which milk?", buttons=buttons, kind="choice_ask")]
    assert await Outbox(gate, channel).tick() is True
    assert channel.sent[0][0] == "list"
    assert len(channel.sent[0][3]) == 5


# ----- Open in store: the Telegram Mini App button -------------------------------------------

STORE_URL = "https://store.example.test/cart"
LINK_TEXT = f"Your store cart has this order.\n\n{STORE_URL}\n\nOrdr will not place this order."


class MiniAppChannel(FakeChannel):
    """A channel with Mini Apps (Telegram)."""

    def __init__(self) -> None:
        super().__init__()
        self.refuse = False
        self.links: list[tuple[str, str]] = []

    async def send_web_app_link(self, number: str, text: str, label: str, url: str) -> None:
        self._maybe_fail(number)
        if self.refuse:
            raise ChannelError("telegram sendMessage answered 400", permanent=True)
        self.sent.append(("web_app", number, text, None))
        self.links.append((label, url))


def mini(url: str = STORE_URL):
    gate, channel = FakeGate(), MiniAppChannel()
    return Outbox(gate, channel, interval=0.01, store_app_url=url), gate, channel


@pytest.mark.parametrize("kind", ["handoff_ready", "handoff_differs"])
async def test_open_in_store_on_telegram_gets_the_mini_app_button_and_keeps_the_link(kind):
    outbox, gate, channel = mini()
    gate.rows = [row(1, KID, LINK_TEXT, kind=kind)]
    assert await outbox.tick() is True
    assert channel.sent == [("web_app", KID, LINK_TEXT, None)]  # the text, link included, as is
    assert channel.links == [("\U0001f6d2 Open store", STORE_URL)]
    assert gate.acked == [1]


async def test_the_mini_app_button_speaks_the_approvers_language():
    outbox, gate, channel = mini()
    gate.rows = [{**row(1, KID, LINK_TEXT, kind="handoff_ready"), "lang": "kn"}]
    await outbox.tick()
    assert channel.links == [("\U0001f6d2 ಅಂಗಡಿ ತೆರೆಯಿರಿ", STORE_URL)]


@pytest.mark.parametrize(
    "url", ["", "http://store.example.test/cart", "https://", "https://a b", "ftp://x"]
)
async def test_no_mini_app_button_without_an_https_store_url(url):
    outbox, gate, channel = mini(url)
    gate.rows = [row(1, KID, LINK_TEXT, kind="handoff_ready")]
    assert await outbox.tick() is True
    assert channel.sent == [("text", KID, LINK_TEXT, None)]


@pytest.mark.parametrize("kind", ["handoff_warn", "handoff_failed", "card", "receipt", "k"])
async def test_other_messages_never_get_the_mini_app_button(kind):
    outbox, gate, channel = mini()
    gate.rows = [row(1, KID, "text", kind=kind)]
    await outbox.tick()
    assert channel.sent == [("text", KID, "text", None)]


async def test_channels_without_mini_apps_send_the_link_as_text_only():
    # Meta, Vonage and console have no send_web_app_link: nothing changes there.
    gate, channel = FakeGate(), FakeChannel()
    outbox = Outbox(gate, channel, interval=0.01, store_app_url=STORE_URL)
    gate.rows = [row(1, KID, LINK_TEXT, kind="handoff_ready")]
    assert await outbox.tick() is True
    assert channel.sent == [("text", KID, LINK_TEXT, None)]


def test_only_telegram_has_the_mini_app_button():
    from ordr.bot.console import Console
    from ordr.bot.meta import Meta
    from ordr.bot.telegram import Telegram
    from ordr.bot.vonage import Vonage

    assert hasattr(Telegram, "send_web_app_link")
    for other in (Meta, Vonage, Console):
        assert not hasattr(other, "send_web_app_link")


async def test_a_refused_button_falls_back_to_the_link_in_text():
    outbox, gate, channel = mini()
    channel.refuse = True
    gate.rows = [row(1, KID, LINK_TEXT, kind="handoff_ready")]
    assert await outbox.tick() is True
    assert channel.sent == [("text", KID, LINK_TEXT, None)]
    assert gate.acked == [1]


async def test_a_passing_send_failure_is_retried_not_dropped():
    outbox, gate, channel = mini()
    channel.fail = 1
    gate.rows = [row(1, KID, LINK_TEXT, kind="handoff_ready")]
    assert await outbox.tick() is False and gate.acked == []
    assert await outbox.tick() is True
    assert channel.sent == [("web_app", KID, LINK_TEXT, None)]


async def test_a_row_with_its_own_spoken_text_speaks_that_not_the_whole_message():
    from bot_fakes import FakeSpeaker

    gate, channel = FakeGate(), FakeChannel()
    tts = FakeSpeaker()
    outbox = Outbox(gate, channel, interval=0.01, tts=tts)
    full = (
        "Added: 2 x Milk (1 L). Now 4 items, total Rs 435.\n\n"
        "1 x Atta, 5 kg: Rs 270\nDeliver to: home"
    )
    r1 = row(
        1,
        PARENT,
        full,
        buttons=[
            {"action": "confirm", "ref": "m1", "label": "✅ Confirm"},
            {"action": "add_more", "ref": "m1", "label": "➕ Add item"},
            {"action": "stop", "ref": "m1", "label": "❌ Stop"},
        ],
        kind="readback",
    )
    r1["speak"] = True
    r1["lang"] = "en"
    r1["spoken"] = "Added: 2 x Milk (1 L). Now 4 items, total Rs 435."
    gate.rows = [r1]
    assert await outbox.tick() is True
    await outbox.drain()
    assert channel.sent[0][0] == "buttons"  # the full text goes out as text
    [(spoken, _lang)] = [(c[0], c[1]) for c in tts.calls]
    assert spoken.startswith("Added: 2 x Milk (1 L). Now 4 items, total Rs 435.")
    assert "Atta" not in spoken and "Deliver" not in spoken  # not the whole list
    assert "Tap the plus to add more items." in spoken
