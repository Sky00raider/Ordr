"""Any wording works (PRD v1.5 s. 9E).

"Where is my order" answers for every state, not only after payment. "my settings" shows what
Ordr knows. "help" lists every command by role. A message that is not an order goes to code
through the bot-side `route_request` step: the model only names the kind, code answers.
"""

import pytest
from bot_fakes import KID as BOT_KID
from bot_fakes import PARENT as BOT_PARENT
from bot_fakes import (
    TOOL_DEFS,
    FakeAnthropic,
    FakeChannel,
    FakeGate,
    FakeReplier,
    FakeTools,
    FakeTranscriber,
    ForbiddenReplier,
    response,
    tool_use,
)
from test_actions import ActWorld
from test_service import ATTA, KID, MILK, PARENT, item
from test_tracking import paid

from ordr.bot import texts
from ordr.bot.llm import ROUTE_TOOL, ROUTES, Llm, Routed
from ordr.bot.mcp_tools import ToolResult
from ordr.bot.pipeline import Pipeline
from ordr.bot.seen import SeenStore
from ordr.contracts import Incoming, Role
from ordr.gate import db as gdb
from ordr.gate.messages import TRACK_STATES, render

WRITES = {"checkout", "update_cart", "clear_cart", "confirm_order"}


@pytest.fixture
def w(tmp_path, monkeypatch):
    world = ActWorld(tmp_path, monkeypatch)
    yield world
    assert gdb.verify_chain(world.db.conn())
    world.db.close()


@pytest.fixture
def seen(tmp_path):
    store = SeenStore(tmp_path / "bot.db")
    yield store
    store.close()


def states(w) -> list[str]:
    return [m["state"] for m in w.outbox("track_state")]


# ----- the gate: status for every state ------------------------------------------------------


async def test_a_prepared_order_says_tap_confirm(w):
    await w.prepared()
    assert await w.actions.where_is(PARENT) == {"ok": True, "code": "state"}
    assert states(w) == ["confirm"]
    [msg] = w.outbox("track_state")
    assert msg["to"] == "parent"
    assert "tap Confirm" in render("track_state", Role.PARENT, msg, lang="en").text


async def test_a_confirmed_order_says_it_waits_for_the_approver(w):
    await w.confirmed()
    calls = len(w.calls)
    assert (await w.actions.where_is(PARENT))["code"] == "state"
    assert states(w) == ["approve_wait"]
    [msg] = w.outbox("track_state")
    approver = msg["approver"]
    assert approver and approver in render("track_state", Role.PARENT, msg, lang="en").text
    assert not WRITES & set(w.calls[calls:])  # read only


async def test_a_rejected_order_says_nothing_was_ordered(w):
    mandate_id = await w.confirmed()
    assert await w.code("reject", mandate_id) == "rejected"
    await w.actions.where_is(PARENT)
    assert states(w) == ["rejected"]
    assert w.outbox("track_none") == []


async def test_a_paid_order_and_a_newer_one_both_answer(w):
    await paid(w)
    await w.search("atta", "milk")
    await w.prepare(item(ATTA), item(MILK))
    assert (await w.actions.where_is(PARENT))["code"] == "status"
    kinds = [m["kind"] for m in w.outbox() if m["kind"] in ("delivery_status", "track_state")]
    assert kinds == ["delivery_status", "track_state"]
    assert states(w) == ["confirm"]


async def test_nothing_at_all_still_says_none(w):
    assert (await w.actions.where_is(PARENT))["code"] == "none"
    assert [m["kind"] for m in w.outbox("track_none")] == ["track_none"]


@pytest.mark.parametrize("lang", ["en", "kn"])
@pytest.mark.parametrize("state", sorted(TRACK_STATES))
def test_every_state_has_words_in_both_languages(state, lang):
    text = render("track_state", Role.PARENT, {"state": state, "approver": "Ravi"}, lang=lang).text
    assert text and "{" not in text


def test_an_unknown_state_is_refused():
    with pytest.raises(Exception):  # noqa: B017, PT011
        render("track_state", Role.PARENT, {"state": "made_up", "approver": "Ravi"}, lang="en")


# ----- the gate: my settings -----------------------------------------------------------------


@pytest.mark.parametrize("number", [PARENT, KID])
async def test_settings_show_address_caps_and_approver(w, number):
    assert w.actions.ask(number, "settings") == {"ok": True, "code": "asked"}
    [msg] = w.outbox("settings_show")
    role = Role.KID if number == KID else Role.PARENT
    phrase = "blue mango" if role is Role.KID else ""
    text = render("settings_show", role, msg, lang="en", phrase=phrase).text
    household = w.db.conn().execute("SELECT address_text FROM households").fetchone()
    assert household["address_text"] in text
    if role is Role.KID:  # the approver sees every limit (gate.limits)
        assert "Rs 1,500 per order" in text and "Rs 6,000 per month" in text
    else:
        assert "Limit per order: Rs 1,500" in text
    assert msg["approver"] in text
    kn = render("settings_show", role, msg, lang="kn", phrase=phrase).text
    assert "{" not in kn


async def test_settings_count_this_months_orders(w):
    before = None
    w.actions.ask(PARENT, "settings")
    before = w.outbox("settings_show")[-1]["month_left"]
    await paid(w)
    w.actions.ask(PARENT, "settings")
    after = w.outbox("settings_show")[-1]["month_left"]
    assert after < before


def test_settings_for_an_unknown_number_is_refused(w):
    assert w.actions.ask("919999999999", "settings")["code"] == "not_found"
    assert w.outbox("settings_show") == []


# ----- the gate: "problem" before delivery ---------------------------------------------------


async def test_problem_before_delivery_says_on_the_way(w):
    await paid(w)
    assert w.actions.ask(PARENT, "problem") == {"ok": True, "code": "on_the_way"}
    assert w.outbox("problem_none") == []
    assert w.outbox("problem_which") == []


def test_problem_with_no_order_still_says_none(w):
    assert w.actions.ask(PARENT, "problem") == {"ok": True, "code": "asked"}
    assert len(w.outbox("problem_none")) == 1


# ----- the bot: words ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        "where is my delivery bro",
        "Where is the delivery now?",
        "order yelli",
        "ನನ್ನ ಡೆಲಿವರಿ ಎಲ್ಲಿದೆ",
        "track parcel",
        "status of my order please",
    ],
)
def test_more_track_words(body):
    assert texts.is_track(body)


@pytest.mark.parametrize(
    "body",
    ["where is the atta", "where is my order of milk", "order milk and eggs", "where", "help"],
)
def test_still_not_track_words(body):
    assert not texts.is_track(body)


@pytest.mark.parametrize(
    "body", ["help", "Help!", "commands", "what can you do", "How do I use this?", "ಸಹಾಯ"]
)
def test_help_words(body):
    assert texts.is_help(body)


@pytest.mark.parametrize("body", ["hi", "milk", "help me order milk", None, ""])
def test_not_help_words(body):
    assert not texts.is_help(body)


@pytest.mark.parametrize("body", ["my settings", "settings", "ನನ್ನ ಸೆಟ್ಟಿಂಗ್ಸ್"])
def test_settings_words(body):
    assert texts.ask_kind(body) == "settings"


# ----- the bot: help and settings never reach the model --------------------------------------


def pipe(seen, llm=None, stt=None):
    gate, channel = FakeGate(), FakeChannel()
    pipeline = Pipeline(
        seen=seen, gate=gate, channel=channel, llm=llm or ForbiddenReplier(), stt=stt
    )
    return pipeline, gate, channel


async def test_asker_help_is_fixed_text(seen):
    pipeline, gate, channel = pipe(seen)
    await pipeline.handle(Incoming(message_id="t1", number=BOT_PARENT, text="help"))
    assert channel.texts(BOT_PARENT) == [texts.HELP_ASKER["en"]]


async def test_approver_help_is_their_own_list(seen):
    pipeline, gate, channel = pipe(seen)
    await pipeline.handle(Incoming(message_id="t1", number=BOT_KID, text="commands"))
    assert channel.texts(BOT_KID) == [texts.HELP_APPROVER["en"]]
    assert gate.commands == []


async def test_heard_kannada_help(seen):
    stt = FakeTranscriber("ಸಹಾಯ")
    pipeline, gate, channel = pipe(seen, stt=stt)
    gate.members[BOT_PARENT]["lang"] = "kn"
    await pipeline.handle(
        Incoming(message_id="v1", number=BOT_PARENT, audio_id="media", audio_type="audio/ogg")
    )
    assert channel.texts(BOT_PARENT)[-1] == texts.HELP_ASKER["kn"]


@pytest.mark.parametrize("number", [BOT_PARENT, BOT_KID])
async def test_settings_goes_to_the_gate(seen, number):
    pipeline, gate, channel = pipe(seen)
    await pipeline.handle(Incoming(message_id="t1", number=number, text="my settings"))
    assert gate.asks == [(number, "settings")]


async def test_problem_word_before_delivery_answers_with_tracking(seen):
    pipeline, gate, channel = pipe(seen)

    async def on_the_way(number, kind):
        gate.asks.append((number, kind))
        return {"ok": True, "code": "on_the_way"}

    gate.ask = on_the_way
    await pipeline.handle(Incoming(message_id="t1", number=BOT_PARENT, text="problem"))
    assert gate.asks == [(BOT_PARENT, "problem")]
    assert gate.wheres == [BOT_PARENT]


# ----- the bot: the model routes, code answers -----------------------------------------------


@pytest.mark.parametrize(
    ("kind", "asks", "wheres"),
    [
        ("where_is_order", [], [BOT_PARENT]),
        ("problem_after_delivery", [(BOT_PARENT, "problem")], []),
        ("my_settings", [(BOT_PARENT, "settings")], []),
        ("language", [(BOT_PARENT, "lang")], []),
        ("voice", [(BOT_PARENT, "voice")], []),
        ("urgent", [(BOT_PARENT, "urgent")], []),
        ("daily", [(BOT_PARENT, "daily")], []),
        ("share", [], []),
        ("help", [], []),
    ],
)
async def test_a_routed_message_goes_to_code(seen, kind, asks, wheres):
    replier = FakeReplier(answer=Routed(kind))
    pipeline, gate, channel = pipe(seen, llm=replier)
    await pipeline.handle(Incoming(message_id="t1", number=BOT_PARENT, text="where is the atta"))
    assert gate.asks == asks
    assert gate.wheres == wheres
    if kind == "help":
        assert channel.texts(BOT_PARENT) == [texts.HELP_ASKER["en"]]
    if kind == "share":
        assert len(channel.texts(BOT_PARENT)) == 1
        assert "Ordr" in channel.texts(BOT_PARENT)[0]


def make_llm(script):
    client = FakeAnthropic(script)
    tools = FakeTools({"search_products": ToolResult(True, data={"products": []})})
    llm = Llm(client=client, model="m", tools_for=lambda n: tools, lang="en")
    return llm, client, tools


async def test_the_model_can_route_and_nothing_else_runs():
    llm, client, tools = make_llm(
        [
            response(
                [tool_use("r1", "route_request", {"kind": "problem_after_delivery"})], "tool_use"
            )
        ]
    )
    answer = await llm.reply(BOT_PARENT, "the atta did not come")
    assert answer == Routed("problem_after_delivery")
    assert tools.calls == []
    names = [t["name"] for t in client.requests[0]["tools"]]
    assert "route_request" in names
    assert {t["name"] for t in TOOL_DEFS} <= set(names) or "search_products" in names


async def test_a_made_up_route_is_not_followed():
    llm, client, tools = make_llm(
        [response([tool_use("r1", "route_request", {"kind": "pay_now"})], "tool_use")]
    )
    assert await llm.reply(BOT_PARENT, "pay it") == texts.NOT_UNDERSTOOD["en"]
    assert tools.calls == []


def test_the_route_tool_takes_only_a_kind():
    schema = ROUTE_TOOL["input_schema"]
    assert set(schema["properties"]) == {"kind"}
    assert schema["additionalProperties"] is False
    assert tuple(schema["properties"]["kind"]["enum"]) == ROUTES


async def test_approver_voice_note_routes_commands_without_llm(seen):
    from tests.bot_fakes import KID as BOT_KID
    from tests.bot_fakes import FakeTranscriber

    replier = FakeReplier(answer="should never run")
    stt = FakeTranscriber(transcript="help")
    pipeline, gate, channel = pipe(seen, llm=replier, stt=stt)
    await pipeline.handle(
        Incoming(message_id="k1", number=BOT_KID, audio=b"OggS", audio_type="audio/ogg")
    )
    assert replier.calls == []
    assert any(texts.HELP_APPROVER["en"] in t for t in channel.texts(BOT_KID))

    stt.transcript = "my settings"
    await pipeline.handle(
        Incoming(message_id="k2", number=BOT_KID, audio=b"OggS", audio_type="audio/ogg")
    )
    assert replier.calls == []
    assert (BOT_KID, "settings") in gate.asks

    stt.transcript = "yes"
    await pipeline.handle(
        Incoming(message_id="k3", number=BOT_KID, audio=b"OggS", audio_type="audio/ogg")
    )
    assert replier.calls == []
    assert any(texts.KID_TEXT["en"] in t for t in channel.texts(BOT_KID))
