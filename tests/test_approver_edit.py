"""The approver asks for a change (PRD v1.5 s. 9E, W2 part B, as decided 2 Dec).

The approver's words never reach the model or the tools (`caller_for`). Text from the approver
while an asker's order waits says how to change it with taps: Open in store and edit the cart in
the store app, or Reject and the asker taps Change. Nothing about the order changes.
"""

import pytest
from bot_fakes import KID as BOT_KID
from bot_fakes import FakeChannel, FakeGate, ForbiddenReplier
from test_actions import ActWorld
from test_service import KID, PARENT

from ordr.bot import texts
from ordr.bot.pipeline import Pipeline
from ordr.bot.seen import SeenStore
from ordr.contracts import Incoming, Role, State
from ordr.gate import db as gdb
from ordr.gate.messages import render

URL = "https://demo-store.example.org"


@pytest.fixture
def w(tmp_path, monkeypatch):
    world = ActWorld(tmp_path, monkeypatch)
    yield world
    assert gdb.verify_chain(world.db.conn())
    world.db.close()


async def test_text_while_a_card_waits_says_how_to_change_it(w):
    w.actions.store_app_url = URL
    mandate_id = await w.confirmed()
    calls = len(w.calls)
    assert w.actions.command(KID, text="remove the chips") == {"ok": True, "code": "edit_how"}
    [told] = w.outbox("edit_how")
    assert told["to"] == "kid" and told["mandate_id"] == mandate_id and told["store"] is True
    text = render("edit_how", Role.KID, told, lang="en", phrase="blue door").text
    assert "🛒 Open in store" in text and "✏ Change" in text and "❌ Reject" in text
    assert "ಬದಲಿಸಿ" in render("edit_how", Role.KID, told, lang="kn", phrase="blue door").text
    assert w.state(mandate_id) is State.PARENT_CONFIRMED  # nothing changed
    assert w.calls[calls:] == []  # no store call


async def test_without_a_store_app_it_says_reject_and_change_only(w):
    w.actions.store_app_url = ""
    await w.confirmed()
    assert w.actions.command(KID, text="make the milk 2")["code"] == "edit_how"
    [told] = w.outbox("edit_how")
    assert told["store"] is False
    text = render("edit_how", Role.KID, told, lang="en", phrase="blue door").text
    assert "Open in store" not in text and "✏ Change" in text


async def test_no_waiting_card_is_the_usual_reply(w):
    assert w.actions.command(KID, text="remove the chips")["code"] == "not_command"
    await w.prepared()  # not confirmed yet: not waiting for the approver
    assert w.actions.command(KID, text="remove the chips")["code"] == "not_command"
    assert w.outbox("edit_how") == []


async def test_commands_still_work_while_a_card_waits(w):
    await w.confirmed()
    assert w.actions.command(KID, text="add")["code"] == "asked"
    assert w.outbox("edit_how") == []


async def test_an_asker_gets_nothing_from_command(w):
    await w.confirmed()
    assert w.actions.command(PARENT, text="remove the chips")["code"] == "not_found"


async def test_the_bot_never_sends_the_approver_text_to_the_model(tmp_path):
    seen = SeenStore(tmp_path / "bot.db")
    try:
        gate, channel = FakeGate(), FakeChannel()
        gate.command_code = "edit_how"
        pipeline = Pipeline(seen=seen, gate=gate, channel=channel, llm=ForbiddenReplier())
        await pipeline.handle(Incoming(message_id="k1", number=BOT_KID, text="remove the chips"))
        assert [c[1] for c in gate.commands] == ["remove the chips"]
        assert texts.KID_TEXT["en"] not in channel.texts(BOT_KID)  # the gate's outbox answers
    finally:
        seen.close()
