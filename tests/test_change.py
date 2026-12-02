"""Change after Confirm (PRD v1.5 s. 9E, W2 part A).

While the order waits for the approver, the asker's "✏ Change" moves it back to PREPARED in
one transaction. The approver's card stops working and they are told. The asker gets the
read-back again and can change it by speech, then Confirm again. Nothing in the store changes.
"""

import pytest
from bot_fakes import PARENT as BOT_PARENT
from bot_fakes import FakeReplier
from test_actions import ActWorld
from test_bot_pipeline import make, press
from test_service import ATTA, KID, MILK, PARENT, SUGAR, item

from ordr.bot.seen import SeenStore
from ordr.contracts import LABELS, LABELS_KN, Action, Role, State, label_units
from ordr.gate import db as gdb
from ordr.gate.messages import render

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


def open_windows(w) -> int:
    return (
        w.db.conn()
        .execute("SELECT COUNT(*) FROM prompts WHERE kind = 'add' AND used_at IS NULL")
        .fetchone()[0]
    )


async def test_the_waiting_message_has_change_and_stop(w):
    await w.confirmed()
    [sent] = w.outbox("sent_to_kid")
    assert sent["buttons"] == ["change", "urgent", "stop"]
    text = render("sent_to_kid", Role.PARENT, sent, lang="en").text
    assert "✏ Change" in text and "❌ Stop" in text


async def test_change_goes_back_to_prepared_and_tells_both(w):
    mandate_id = await w.confirmed()
    calls = len(w.calls)
    assert await w.code("change", mandate_id, PARENT) == "changing"
    assert w.state(mandate_id) is State.PREPARED
    [told] = w.outbox("asker_changing")
    assert told["to"] == "kid"
    kid_text = render("asker_changing", Role.KID, told, lang="en", phrase="blue mango").text
    assert "no longer works" in kid_text
    readback = w.outbox("readback")[-1]
    assert readback["to"] == "parent" and readback["changing"] is True
    text = render("readback", Role.PARENT, readback, lang="en").text
    assert text.startswith("✏ Your order is back with you")
    assert not WRITES & set(w.calls[calls:])  # nothing in the store changes


async def test_the_old_card_stops_working_after_change(w):
    mandate_id = await w.confirmed()
    assert await w.code("change", mandate_id, PARENT) == "changing"
    for action in ("approve", "reject"):
        assert await w.code(action, mandate_id) == "not_current"
    assert w.state(mandate_id) is State.PREPARED
    assert "checkout" not in w.calls


async def test_confirm_again_sends_a_new_card_and_approve_works(w):
    mandate_id = await w.confirmed()
    assert await w.code("change", mandate_id, PARENT) == "changing"
    assert await w.code("confirm", mandate_id, PARENT) == "confirmed"
    assert len(w.outbox("kid_card")) == 2
    assert await w.code("approve", mandate_id) == "placed"


async def test_a_spoken_change_replaces_the_order(w):
    mandate_id = await w.confirmed()
    assert await w.code("change", mandate_id, PARENT) == "changing"
    await w.search("atta", "milk", "sugar")
    out = await w.prepare(item(ATTA), item(MILK), item(SUGAR))
    assert out["mandate_id"] != mandate_id
    assert w.state(out["mandate_id"]) is State.PREPARED
    assert w.state(mandate_id) is not State.PREPARED  # the old one is replaced
    assert await w.code("confirm", mandate_id, PARENT) == "not_current"


async def test_change_closes_an_add_window_left_open(w):
    mandate_id = await w.prepared()
    assert await w.code("add_more", mandate_id, PARENT) == "add_open"
    assert open_windows(w) == 1
    assert await w.code("confirm", mandate_id, PARENT) == "confirmed"
    assert await w.code("change", mandate_id, PARENT) == "changing"
    assert open_windows(w) == 0  # "remove the chips" is a normal change, not an add


async def test_change_only_while_waiting_for_the_approver(w):
    mandate_id = await w.prepared()
    assert await w.code("change", mandate_id, PARENT) == "not_current"  # not confirmed yet
    assert await w.code("confirm", mandate_id, PARENT) == "confirmed"
    assert await w.code("approve", mandate_id) == "placed"
    assert await w.code("change", mandate_id, PARENT) == "not_current"  # approved already
    assert w.outbox("asker_changing") == []


async def test_change_is_the_askers_press_only(w):
    mandate_id = await w.confirmed()
    out = await w.press("change", mandate_id, KID)
    assert out["ok"] is False
    assert w.state(mandate_id) is State.PARENT_CONFIRMED


async def test_change_after_reject_does_nothing(w):
    mandate_id = await w.confirmed()
    assert await w.code("reject", mandate_id) == "rejected"
    assert await w.code("change", mandate_id, PARENT) == "not_current"


def test_the_change_label_fits_in_both_languages():
    for labels in (LABELS, LABELS_KN):
        text = labels[Action.CHANGE]
        assert label_units(text) <= 20 and "️" not in text


async def test_a_change_press_follows_the_order_for_the_model(seen):
    llm = FakeReplier()
    pipeline, gate, channel, _ = make(seen, llm=llm)
    gate.act_result = {"ok": True, "code": "changing"}
    await pipeline.handle(press(Action.CHANGE, BOT_PARENT, "p9", "m9"))
    assert [(a[0], a[2], a[3]) for a in gate.acts] == [(BOT_PARENT, "change", "m9")]
    assert llm.tracked == [(BOT_PARENT, "m9")]
    assert llm.calls == []  # the press never reaches the model (rule 2)
