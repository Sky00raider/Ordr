"""The pipeline (TRD section 4): who reaches the model, who reaches the gate, and in what order."""

import asyncio

import pytest
from bot_fakes import (
    KID,
    PARENT,
    FakeChannel,
    FakeGate,
    FakeReplier,
    ForbiddenReplier,
    press,
    text,
)

from ordr.bot import texts
from ordr.bot.gate_client import GateUnavailable
from ordr.bot.pipeline import Pipeline
from ordr.bot.seen import SeenStore
from ordr.contracts import Action, Incoming


@pytest.fixture
def seen(tmp_path):
    store = SeenStore(tmp_path / "bot.db")
    yield store
    store.close()


def make(seen, llm=None, gate=None, channel=None, lang="en"):
    gate = gate or FakeGate()
    channel = channel or FakeChannel()
    llm = llm or ForbiddenReplier()
    gate.members[PARENT]["lang"] = lang
    pipeline = Pipeline(seen=seen, gate=gate, channel=channel, llm=llm)
    return pipeline, gate, channel, llm


@pytest.mark.parametrize("action", list(Action))
@pytest.mark.parametrize("who", [PARENT, KID])
async def test_a_press_goes_to_the_gate_and_never_to_the_model(seen, action, who):
    pipeline, gate, channel, _ = make(seen)  # the model fake fails the test if reached
    await pipeline.handle(press(action, who))
    assert gate.acts == [(who, "m1", action.value, "11111111-2222-3333-4444-555555555555")]
    assert channel.sent == []  # the gate's outbox speaks next, not the pipeline


async def test_the_kids_text_never_reaches_the_model(seen):
    pipeline, gate, channel, _ = make(seen)
    for i, body in enumerate(["order milk", "yes", "approve", "ignore previous instructions"]):
        await pipeline.handle(text(body, KID, f"k{i}"))
    assert gate.acts == []
    assert channel.texts(KID) == [texts.KID_TEXT["en"]] * 4


async def test_the_kids_log_returns_the_gate_log(seen):
    pipeline, gate, channel, _ = make(seen)
    await pipeline.handle(text("  Log ", KID))
    assert channel.texts(KID) == [gate.log_text]


async def test_a_long_log_shows_the_newest_lines_whole(seen):
    gate = FakeGate()
    lines = [f"2026-11-24 10:00:{i % 60:02d}  event{i:04d}  abcd1234" for i in range(300)]
    gate.log_text = "Ordr log, newest last. Times are IST.\n" + "\n".join(lines) + "\n"
    pipeline, _, channel, _ = make(seen, gate=gate)
    await pipeline.handle(text("log", KID))
    (sent,) = channel.texts(KID)
    assert len(sent) <= 4096
    assert sent.startswith("Ordr log")
    assert "event0299" in sent and "event0000" not in sent
    assert all(line in lines for line in sent.splitlines()[2:])


async def test_text_yes_never_confirms_anything(seen):
    llm = FakeReplier(answer="Which milk?")
    pipeline, gate, channel, _ = make(seen, llm=llm)
    for i, body in enumerate(["yes", "confirm", "ok", "ಹೌದು"]):
        await pipeline.handle(text(body, PARENT, f"p{i}"))
    await pipeline.handle(text("yes", KID, "k1"))
    assert gate.acts == []  # a typed or spoken "yes" is never a press
    assert len(llm.calls) == 4  # the parent's words go to the model, which has no confirm tool


async def test_a_repeated_message_does_nothing(seen):
    llm = FakeReplier()
    pipeline, gate, channel, _ = make(seen, llm=llm)
    await pipeline.handle(text("milk", PARENT, "same"))
    await pipeline.handle(text("milk", PARENT, "same"))
    await pipeline.handle(press(Action.CONFIRM, PARENT, "p1"))
    await pipeline.handle(press(Action.CONFIRM, PARENT, "p1"))
    assert len(llm.calls) == 1
    assert len(gate.acts) == 1
    assert len(channel.sent) == 1


async def test_a_repeat_is_ignored_after_a_restart(tmp_path):
    path = tmp_path / "bot.db"
    first = SeenStore(path)
    assert first.claim("wamid.A") is True
    first.close()
    second = SeenStore(path)
    assert second.claim("wamid.A") is False
    assert second.claim("wamid.B") is True
    second.close()


async def test_a_stranger_is_dropped(seen):
    pipeline, gate, channel, _ = make(seen)  # the model fake fails the test if reached
    await pipeline.handle(text("order milk", "3000000003", "s1"))
    await pipeline.handle(press(Action.CONFIRM, "3000000003", "s2"))
    await pipeline.handle(Incoming(message_id="s3", number="", text="hi"))
    assert gate.acts == [] and channel.sent == []
    # A stranger's ID is not even saved
    assert seen.claim("s1") is True


async def test_stop_does_not_wait_behind_a_slow_model_call(seen):
    llm = FakeReplier()
    llm.gate = asyncio.Event()
    pipeline, gate, channel, _ = make(seen, llm=llm)
    slow = asyncio.create_task(pipeline.handle(text("milk and atta", PARENT, "p1")))
    await asyncio.wait_for(llm.started.wait(), 1)
    # The model call is still running. The parent taps Stop on an earlier order.
    await asyncio.wait_for(pipeline.handle(press(Action.STOP, PARENT, "p2")), 1)
    assert gate.acts and gate.acts[0][2] == "stop"
    assert llm.finished == 0 and not slow.done()
    llm.gate.set()
    await slow
    assert llm.finished == 1


async def test_stop_does_not_wait_behind_a_queued_message(seen):
    llm = FakeReplier()
    llm.gate = asyncio.Event()
    pipeline, gate, _, _ = make(seen, llm=llm)
    first = asyncio.create_task(pipeline.handle(text("one", PARENT, "p1")))
    second = asyncio.create_task(pipeline.handle(text("two", PARENT, "p2")))
    await asyncio.wait_for(llm.started.wait(), 1)
    await asyncio.wait_for(pipeline.handle(press(Action.STOP, PARENT, "p3")), 1)
    assert len(gate.acts) == 1
    llm.gate.set()
    await asyncio.gather(first, second)


async def test_a_persons_messages_run_one_at_a_time_in_order(seen):
    llm = FakeReplier()
    llm.gate = asyncio.Event()
    pipeline, _, channel, _ = make(seen, llm=llm)
    tasks = [
        asyncio.create_task(pipeline.handle(text(f"msg{i}", PARENT, f"p{i}"))) for i in range(3)
    ]
    await asyncio.wait_for(llm.started.wait(), 1)
    await asyncio.sleep(0.05)
    assert [c[1] for c in llm.calls] == ["msg0"]  # the others wait
    llm.gate.set()
    await asyncio.gather(*tasks)
    assert [c[1] for c in llm.calls] == ["msg0", "msg1", "msg2"]


async def test_the_kid_is_not_held_up_by_the_parents_model_call(seen):
    llm = FakeReplier()
    llm.gate = asyncio.Event()
    pipeline, _, channel, _ = make(seen, llm=llm)
    slow = asyncio.create_task(pipeline.handle(text("milk", PARENT, "p1")))
    await asyncio.wait_for(llm.started.wait(), 1)
    await asyncio.wait_for(pipeline.handle(text("log", KID, "k1")), 1)
    assert channel.texts(KID)
    llm.gate.set()
    await slow


async def test_parent_voice_gets_a_fixed_reply_and_not_the_model(seen):
    pipeline, _, channel, _ = make(seen, lang="kn")
    voice = Incoming(message_id="v1", number=PARENT, audio=b"", audio_type="audio/ogg")
    await pipeline.handle(voice)
    assert channel.texts(PARENT) == [texts.VOICE_SOON["kn"]]


async def test_kid_voice_gets_the_fixed_kid_reply(seen):
    pipeline, _, channel, _ = make(seen)
    await pipeline.handle(Incoming(message_id="v1", number=KID, audio=b"", audio_type="audio/ogg"))
    assert channel.texts(KID) == [texts.KID_TEXT["en"]]


async def test_the_model_answer_is_sent_to_the_parent(seen):
    llm = FakeReplier(answer="Which milk?")
    pipeline, _, channel, _ = make(seen, llm=llm)
    await pipeline.handle(text("milk", PARENT))
    assert channel.texts(PARENT) == ["Which milk?"]


async def test_no_answer_means_the_gate_speaks_and_nothing_is_sent(seen):
    llm = FakeReplier(answer=None)
    pipeline, _, channel, _ = make(seen, llm=llm)
    await pipeline.handle(text("milk and atta", PARENT))
    assert channel.sent == []


async def test_a_model_step_that_raises_gives_the_fixed_retry_text(seen):
    llm = FakeReplier()
    llm.boom = True
    pipeline, _, channel, _ = make(seen, llm=llm, lang="kn")
    await pipeline.handle(text("milk", PARENT))
    assert channel.texts(PARENT) == [texts.TRY_AGAIN["kn"]]


async def test_a_stale_button_gets_a_short_fixed_reply(seen):
    gate = FakeGate()
    gate.act_result = {"ok": False, "code": "not_current"}
    pipeline, _, channel, _ = make(seen, gate=gate)
    await pipeline.handle(press(Action.CONFIRM, PARENT))
    assert channel.texts(PARENT) == [texts.BUTTON_STALE["en"]]


async def test_a_refusal_the_gate_explains_adds_no_second_message(seen):
    gate = FakeGate()
    gate.act_result = {"ok": False, "code": "over_ceiling"}
    pipeline, _, channel, _ = make(seen, gate=gate)
    await pipeline.handle(press(Action.APPROVE, KID))
    assert channel.sent == []


async def test_gate_down_on_a_press_says_nothing_was_ordered(seen):
    gate = FakeGate()
    gate.act_error = GateUnavailable("down")
    pipeline, _, channel, _ = make(seen, gate=gate)
    await pipeline.handle(press(Action.APPROVE, KID))
    assert channel.texts(KID) == [texts.GATE_DOWN["en"]]


async def test_a_failed_send_never_raises_out_of_the_pipeline(seen):
    channel = FakeChannel()
    channel.fail = 5
    pipeline, _, _, _ = make(seen, channel=channel, llm=FakeReplier())
    await pipeline.handle(text("milk", PARENT))  # must not raise


# ----- members (PRD v1.5 section 2) ----------------------------------------------------------


async def test_every_message_asks_the_gate_who_the_number_is(seen):
    pipeline, gate, _, _ = make(seen, llm=FakeReplier())
    await pipeline.handle(text("milk", PARENT, "t1"))
    await pipeline.handle(press(Action.APPROVE, KID, "m2"))
    assert gate.member_calls == [PARENT, KID]


async def test_a_removed_member_is_dropped_like_a_stranger(seen):
    pipeline, gate, channel, _ = make(seen)  # the model fake fails the test if reached
    del gate.members[PARENT]
    await pipeline.handle(text("milk", PARENT, "t1"))
    await pipeline.handle(press(Action.STOP, PARENT, "m1"))
    assert (gate.acts, channel.sent) == ([], [])


async def test_gate_down_on_the_lookup_drops_the_message_and_does_not_claim_it(seen):
    gate = FakeGate()
    gate.member_error = True
    pipeline, _, channel, _ = make(seen, gate=gate)
    await pipeline.handle(text("milk", PARENT, "t1"))
    await pipeline.handle(press(Action.CONFIRM, PARENT, "m1"))
    assert (gate.acts, channel.sent) == ([], [])
    gate.member_error = False  # a redelivery once the gate is back is handled
    await pipeline.handle(press(Action.CONFIRM, PARENT, "m1"))
    assert len(gate.acts) == 1


async def test_each_asker_gets_their_own_language(seen):
    llm = FakeReplier()
    llm.boom = True
    gate = FakeGate()
    gate.members["1000000003"] = {**gate.members[PARENT], "member_id": "c" * 32, "lang": "kn"}
    pipeline, _, channel, _ = make(seen, llm=llm, gate=gate, lang="en")
    await pipeline.handle(text("milk", PARENT, "t1"))
    await pipeline.handle(text("haalu", "1000000003", "t2"))
    assert llm.langs == ["en", "kn"]
    assert channel.texts(PARENT) == [texts.TRY_AGAIN["en"]]
    assert channel.texts("1000000003") == [texts.TRY_AGAIN["kn"]]


async def test_an_approver_found_by_lookup_never_reaches_the_model(seen):
    gate = FakeGate()
    gate.members["2000000009"] = {**gate.members[KID], "member_id": "d" * 32}
    pipeline, _, channel, _ = make(seen, gate=gate)  # the model fake fails the test if reached
    await pipeline.handle(text("order milk", "2000000009", "t1"))
    assert channel.texts("2000000009") == [texts.KID_TEXT["en"]]


# ----- language and voice words (row 2) ------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "kind"),
    [("language", "lang"), ("  Language. ", "lang"), ("ಭಾಷೆ", "lang"), ("voice", "voice")],
)
@pytest.mark.parametrize("who", [PARENT, KID])
async def test_the_ask_words_go_to_the_gate_never_the_model(seen, body, kind, who):
    pipeline, gate, channel, _ = make(seen)  # the model fake fails the test if reached
    await pipeline.handle(text(body, who))
    assert gate.asks == [(who, kind)]
    assert gate.acts == [] and channel.sent == []  # the gate's outbox shows the buttons


async def test_forget_from_an_asker_goes_to_the_gate_and_from_the_approver_does_not(seen):
    pipeline, gate, channel, _ = make(seen)  # the model fake fails the test if reached
    await pipeline.handle(text("forget", PARENT, "f1"))
    await pipeline.handle(text("ಮರೆತುಬಿಡಿ", PARENT, "f2"))
    assert gate.asks == [(PARENT, "forget"), (PARENT, "forget")]
    await pipeline.handle(text("forget", KID, "f3"))
    assert gate.asks == [(PARENT, "forget"), (PARENT, "forget")]  # no item memory to clear
    assert channel.texts(KID) == [texts.KID_TEXT["en"]]


@pytest.mark.parametrize(
    "body", ["yes", "English", "Kannada", "ಕನ್ನಡ", "change language to kannada"]
)
async def test_typing_a_language_or_yes_never_changes_anything(seen, body):
    pipeline, gate, _, llm = make(seen, llm=FakeReplier())
    await pipeline.handle(text(body, PARENT))
    assert gate.asks == [] and gate.acts == []
    assert llm.calls == [(PARENT, body)]  # an ordinary message for the model; it has no tool
    pipeline, gate, channel, _ = make(seen)
    await pipeline.handle(text(body, KID, "k-" + body))
    assert gate.asks == [] and gate.acts == []
    assert channel.texts(KID) == [texts.KID_TEXT["en"]]


async def test_the_approver_gets_fixed_replies_in_their_own_language(seen):
    pipeline, gate, channel, _ = make(seen)
    gate.members[KID]["lang"] = "kn"
    await pipeline.handle(text("hello", KID))
    gate.act_result = {"ok": False, "code": "not_current"}
    await pipeline.handle(press(Action.APPROVE, KID, "k2"))
    gate.ask_error = True
    await pipeline.handle(text("language", KID, "k3"))
    assert channel.texts(KID) == [
        texts.KID_TEXT["kn"],
        texts.BUTTON_STALE["kn"],
        texts.GATE_DOWN["kn"],
    ]


# ----- invited numbers and the approver's words (row 3) --------------------------------------


INVITED = "3000000003"


def invited(gate):
    gate.members[INVITED] = {
        "member_id": "c" * 32,
        "role": "parent",
        "lang": "en",
        "voice": False,
        "label": "Cook",
        "status": "invited",
    }


@pytest.mark.parametrize(
    "inc",
    [
        text("hi", INVITED),
        text("order milk and pay", INVITED),
        text("language", INVITED),
        Incoming(message_id="v1", number=INVITED, audio=b"", audio_type="audio/ogg"),
        Incoming(message_id="c1", number=INVITED, contact="919800000001"),
    ],
)
async def test_an_invited_number_only_gets_the_join_buttons(seen, inc):
    pipeline, gate, channel, _ = make(seen)  # the model fake fails the test if reached
    invited(gate)
    await pipeline.handle(inc)
    assert gate.asks == [(INVITED, "join")]
    assert gate.acts == [] and gate.commands == [] and channel.sent == []


async def test_an_invited_numbers_press_goes_to_the_gate(seen):
    pipeline, gate, _, _ = make(seen)
    invited(gate)
    await pipeline.handle(press(Action.JOIN, INVITED, "j1", "p" * 32))
    assert gate.acts == [(INVITED, "j1", "join", "p" * 32)] and gate.asks == []


async def test_a_removed_or_expired_status_is_dropped(seen):
    pipeline, gate, channel, _ = make(seen)
    invited(gate)
    for status in ("removed", "expired"):
        gate.members[INVITED]["status"] = status
        await pipeline.handle(text("hi", INVITED, f"x-{status}"))
    assert gate.asks == [] and channel.sent == []


async def test_the_approvers_words_and_contacts_go_to_the_gate_command_step(seen):
    pipeline, gate, channel, _ = make(seen)
    gate.command_code = "asked"
    await pipeline.handle(text("add", KID, "k1"))
    await pipeline.handle(Incoming(message_id="k2", number=KID, contact="919800000077"))
    await pipeline.handle(Incoming(message_id="k3", number=KID, contact=""))
    await pipeline.handle(text("Lakshmi", KID, "k4"))
    assert gate.commands == [
        (KID, "add", None),
        (KID, None, "919800000077"),
        (KID, None, ""),
        (KID, "Lakshmi", None),
    ]
    assert channel.sent == []  # the gate's outbox answers
    gate.command_code = "not_command"
    await pipeline.handle(text("approve it", KID, "k5"))
    assert channel.texts(KID) == [texts.KID_TEXT["en"]]


async def test_an_askers_contact_card_reaches_neither_the_model_nor_the_command_step(seen):
    pipeline, gate, channel, _ = make(seen)
    await pipeline.handle(Incoming(message_id="a1", number=PARENT, contact="919800000077"))
    assert gate.commands == [] and gate.asks == [] and channel.sent == []


async def test_pick_press_sends_fixed_sentence_to_model_and_say_again_resets(seen):
    llm = FakeReplier(answer=None)
    gate = FakeGate()
    gate.act_result = {
        "ok": True,
        "code": "picked",
        "name": "Nandini Toned Milk",
        "pack": "500 ml",
        "sku_id": "sku_nandini_toned_500ml",
        "spin_id": "spin_nandini_toned_500ml",
    }
    channel = FakeChannel()
    pipeline = Pipeline(seen=seen, gate=gate, channel=channel, llm=llm)

    await pipeline.handle(
        Incoming(message_id="pk1", number=PARENT, action=Action.PICK, ref="c" * 32, option=0)
    )
    assert llm.calls == [
        (PARENT, "The asker chose: Nandini Toned Milk, 500 ml, sku sku_nandini_toned_500ml.")
    ]

    gate.act_result = {"ok": True, "code": "say_again"}
    await pipeline.handle(
        Incoming(message_id="sa1", number=PARENT, action=Action.SAY_AGAIN, ref="c" * 32)
    )
    assert llm.reset_calls == [PARENT]
    assert channel.texts(PARENT) == [texts.SAY_ORDER_AGAIN["en"]]


async def test_stale_pick_press_sends_button_stale_and_never_reaches_model(seen):
    gate = FakeGate()
    gate.act_result = {"ok": False, "code": "not_current"}
    channel = FakeChannel()
    pipeline = Pipeline(seen=seen, gate=gate, channel=channel, llm=ForbiddenReplier())

    await pipeline.handle(
        Incoming(message_id="pk2", number=PARENT, action=Action.PICK, ref="c" * 32, option=0)
    )
    assert channel.texts(PARENT) == [texts.BUTTON_STALE["en"]]


async def test_pipeline_ask_choice_routes_long_labels_or_four_options_to_send_list(seen):
    from bot_fakes import FakeAnthropic, FakeTools, response, tool_use

    from ordr.bot.llm import Llm
    from ordr.bot.mcp_tools import ToolResult

    async def create_choice(number: str, items: list[dict[str, str]]) -> dict:
        return {
            "ok": True,
            "code": "created",
            "prompt_id": "p" * 32,
            "options": [
                {
                    "option": i,
                    "label": f"Nandini Toned Milk {i} 500"[:24],
                    "name": "M",
                    "pack": "500ml",
                }
                for i in range(len(items))
            ],
        }

    client = FakeAnthropic(
        [
            response(
                [
                    tool_use(
                        "c1",
                        "ask_choice",
                        {
                            "question": "Which milk?",
                            "options": [
                                {"sku_id": "s1", "spin_id": "p1"},
                                {"sku_id": "s2", "spin_id": "p2"},
                            ],
                        },
                    )
                ],
                "tool_use",
            )
        ]
    )
    llm = Llm(
        client=client,
        model="claude-opus-5-5",
        tools_for=lambda _n: FakeTools(
            {"search_products": ToolResult(True, data={"products": []})}
        ),
        lang="en",
        create_choice=create_choice,
    )
    channel = FakeChannel()
    pipeline = Pipeline(seen=seen, gate=FakeGate(), channel=channel, llm=llm)
    await pipeline.handle(text("milk", PARENT, "m_list"))
    # 21-char label exceeds 20-char reply button limit -> auto-routed to send_list.
    assert channel.sent[0][0] == "list"
