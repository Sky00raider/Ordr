"""Urgent (PRD v1.5 s. 9E, W4 part 1).

The asker taps "⚡ Urgent" on the waiting message, or says "urgent". The approver gets the same
card again with an URGENT head and the same buttons, once per order. Nothing is approved or paid
by it, ever.
"""

import pytest
from bot_fakes import PARENT as BOT_PARENT
from bot_fakes import FakeChannel, FakeGate, ForbiddenReplier
from test_actions import ActWorld
from test_service import KID, PARENT

from ordr.bot import texts
from ordr.bot.pipeline import Pipeline
from ordr.bot.seen import SeenStore
from ordr.contracts import LABELS, LABELS_KN, Action, Incoming, Role, State, label_units
from ordr.gate import db as gdb
from ordr.gate.messages import render

WRITES = {"checkout", "update_cart", "clear_cart", "confirm_order"}


@pytest.fixture
def w(tmp_path, monkeypatch):
    world = ActWorld(tmp_path, monkeypatch)
    yield world
    assert gdb.verify_chain(world.db.conn())
    world.db.close()


def urgent_cards(w) -> list[dict]:
    return [m for m in w.outbox("kid_card") if m.get("urgent") is True]


async def test_the_waiting_message_has_change_urgent_and_stop(w):
    await w.confirmed()
    [sent] = w.outbox("sent_to_kid")
    assert sent["buttons"] == ["change", "urgent", "stop"]
    rendered = render("sent_to_kid", Role.PARENT, sent, lang="en")
    assert [b[0] for b in rendered.buttons] == [Action.CHANGE, Action.URGENT, Action.STOP]


async def test_urgent_sends_the_card_again_marked_urgent(w):
    mandate_id = await w.confirmed()
    calls = len(w.calls)
    assert await w.code("urgent", mandate_id, PARENT) == "urgent"
    [card] = urgent_cards(w)
    assert card["to"] == "kid" and card["mandate_id"] == mandate_id
    shown = render("kid_card", Role.KID, card, lang="en", phrase="blue door")
    assert shown.text.startswith("⚡ URGENT")
    assert Action.APPROVE in [b[0] for b in shown.buttons]
    assert "⚡ ತುರ್ತು" in render("kid_card", Role.KID, card, lang="kn", phrase="blue door").text
    [told] = w.outbox("urgent_sent")
    assert told["to"] == "parent"
    assert "call them" in render("urgent_sent", Role.PARENT, told, lang="en").text
    assert w.state(mandate_id) is State.PARENT_CONFIRMED  # never approves anything
    assert not WRITES & set(w.calls[calls:])


async def test_urgent_counts_once(w):
    mandate_id = await w.confirmed()
    assert await w.code("urgent", mandate_id, PARENT) == "urgent"
    assert await w.code("urgent", mandate_id, PARENT) == "urgent"
    assert len(urgent_cards(w)) == 1
    again = w.outbox("urgent_sent")[-1]
    assert again["again"] is True
    assert "already knows" in render("urgent_sent", Role.PARENT, again, lang="en").text


async def test_the_old_buttons_still_approve_after_urgent(w):
    mandate_id = await w.confirmed()
    assert await w.code("urgent", mandate_id, PARENT) == "urgent"
    assert await w.code("approve", mandate_id) == "placed"


async def test_urgent_only_from_the_asker_and_only_while_waiting(w):
    mandate_id = await w.prepared()
    assert await w.code("urgent", mandate_id, PARENT) == "not_current"
    assert await w.code("confirm", mandate_id, PARENT) == "confirmed"
    assert (await w.press("urgent", mandate_id, KID))["ok"] is False
    assert await w.code("approve", mandate_id) == "placed"
    assert await w.code("urgent", mandate_id, PARENT) == "not_current"
    assert urgent_cards(w) == []


async def test_the_urgent_word_finds_the_waiting_order(w):
    mandate_id = await w.confirmed()
    assert w.actions.ask(PARENT, "urgent") == {"ok": True, "code": "asked"}
    [card] = urgent_cards(w)
    assert card["mandate_id"] == mandate_id


def test_the_urgent_word_with_nothing_waiting_says_so(w):
    assert w.actions.ask(PARENT, "urgent") == {"ok": True, "code": "asked"}
    [none] = w.outbox("urgent_none")
    assert none["to"] == "parent"
    assert w.actions.ask(KID, "urgent")["code"] == "not_found"


@pytest.mark.parametrize("body", ["urgent", "Urgent!", "it is urgent", "ಅರ್ಜೆಂಟ್", "ತುರ್ತು"])
def test_urgent_words(body):
    assert texts.ask_kind(body) == "urgent"


def test_the_urgent_label_fits_in_both_languages():
    for labels in (LABELS, LABELS_KN):
        text = labels[Action.URGENT]
        assert label_units(text) <= 20 and "️" not in text


async def test_the_bot_sends_the_word_to_the_gate_never_the_model(tmp_path):
    seen = SeenStore(tmp_path / "bot.db")
    try:
        gate, channel = FakeGate(), FakeChannel()
        pipeline = Pipeline(seen=seen, gate=gate, channel=channel, llm=ForbiddenReplier())
        await pipeline.handle(Incoming(message_id="u1", number=BOT_PARENT, text="urgent"))
        assert gate.asks == [(BOT_PARENT, "urgent")]
    finally:
        seen.close()
