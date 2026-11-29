"""Row 7: one reminder to the approver (PRD v1.5 s. 8).

If the approver has not acted on the card within `approver_reminder_minutes` of the asker's
Confirm, the same card goes again, headed "Reminder", with the same Approve / Reject (same
mandate_id, so only one press can count), and the asker hears "Still waiting for {approver}".
Never a second reminder, never a state change, never an automatic approval.
"""

import asyncio
import json
import sqlite3
from datetime import timedelta

import pytest
from pydantic import ValidationError
from test_queue import COOK, QueueWorld
from test_service import ATTA, KID, MILK, PARENT, item

from ordr.config import Policy, load_policy
from ordr.contracts import Action, Role, State
from ordr.gate import app as gate_app
from ordr.gate import db as gdb
from ordr.gate.app import _stale
from ordr.gate.messages import render

MIN = timedelta(minutes=1)


@pytest.fixture
def w(tmp_path, monkeypatch):
    world = QueueWorld(tmp_path, monkeypatch)
    yield world
    assert gdb.verify_chain(world.db.conn())
    world.db.close()


def reminder_cards(w, mandate_id: str) -> list[dict]:
    return [m for m in w.outbox("kid_card") if m["mandate_id"] == mandate_id and m.get("reminder")]


def still_waiting(w, mandate_id: str) -> list[dict]:
    return [m for m in w.outbox("still_waiting") if m["mandate_id"] == mandate_id]


def reminded(w) -> list[str]:
    return w.actions.sweep_reminders()


# ----- when ----------------------------------------------------------------------------------


async def test_nothing_before_the_time_then_exactly_one(w):
    mandate_id = await w.confirmed()
    w.now[0] += 9 * MIN
    assert reminded(w) == []
    w.now[0] += MIN  # 10 minutes after Confirm
    assert reminded(w) == [mandate_id]
    w.now[0] += 20 * MIN  # still waiting: never a second
    assert reminded(w) == []
    assert len(reminder_cards(w, mandate_id)) == 1
    assert len(still_waiting(w, mandate_id)) == 1
    assert w.events().count("approver_reminded") == 1


async def test_the_clock_starts_at_confirm_not_at_the_read_back(w):
    mandate_id = await w.prepared()
    w.now[0] += 8 * MIN
    assert await w.code("confirm", mandate_id, PARENT) == "confirmed"
    w.now[0] += 2 * MIN  # 10 after the read-back, 2 after Confirm
    assert reminded(w) == []
    w.now[0] += 8 * MIN
    assert reminded(w) == [mandate_id]


async def test_no_reminder_for_an_order_still_at_the_read_back(w):
    await w.prepared()
    w.now[0] += 30 * MIN
    assert reminded(w) == []


@pytest.mark.parametrize(
    ("action", "who", "code"),
    [("approve", KID, "placed"), ("reject", KID, "rejected"), ("stop", PARENT, "stopped")],
)
async def test_no_reminder_once_someone_acted(w, action, who, code):
    mandate_id = await w.confirmed()
    w.now[0] += MIN
    assert await w.code(action, mandate_id, who) == code
    w.now[0] += 30 * MIN
    assert reminded(w) == []
    assert reminder_cards(w, mandate_id) == [] and still_waiting(w, mandate_id) == []


async def test_no_reminder_for_an_order_past_its_expiry(w):
    mandate_id = await w.confirmed()
    w.now[0] += 61 * MIN  # expired, and the expiry sweep has not run yet
    assert reminded(w) == []
    assert w.state(mandate_id) is State.PARENT_CONFIRMED


# ----- what ----------------------------------------------------------------------------------


async def test_the_reminder_is_the_same_card_and_changes_no_state(w):
    mandate_id = await w.confirmed()
    before = dict(w.row(mandate_id))
    [first] = [m for m in w.outbox("kid_card") if m["mandate_id"] == mandate_id]
    w.now[0] += 10 * MIN
    reminded(w)
    assert dict(w.row(mandate_id)) == before  # no state, expiry, total or signature change
    [card] = reminder_cards(w, mandate_id)
    assert card["to"] == "kid" and card["buttons"] == ["approve", "reject"]
    for key in ("lines", "total_paise", "max_total_paise", "address_text", "asker_label"):
        assert card[key] == first[key]
    [told] = still_waiting(w, mandate_id)
    assert told["to"] == "parent" and told["approver_label"] == "Approver"
    rows = (
        w.db.conn().execute("SELECT member_id FROM outbox WHERE kind = 'still_waiting'").fetchall()
    )
    assert [r["member_id"] for r in rows] == [w.amma.member_id]


async def test_only_one_press_counts_across_the_card_and_the_reminder(w):
    mandate_id = await w.confirmed()
    w.now[0] += 10 * MIN
    reminded(w)
    assert await w.code("approve", mandate_id) == "placed"
    assert await w.code("approve", mandate_id) != "placed"  # the other card's button
    assert w.attempts == 1


async def test_a_reminder_not_yet_sent_is_dropped_after_the_approver_acts(w):
    mandate_id = await w.confirmed()
    w.now[0] += 10 * MIN
    reminded(w)
    conn = w.db.conn()
    for kind, payload in (
        ("kid_card", reminder_cards(w, mandate_id)[0]),
        ("still_waiting", still_waiting(w, mandate_id)[0]),
    ):
        assert _stale(conn, kind, payload) is None
    assert await w.code("reject", mandate_id) == "rejected"
    for kind, payload in (
        ("kid_card", reminder_cards(w, mandate_id)[0]),
        ("still_waiting", still_waiting(w, mandate_id)[0]),
    ):
        assert _stale(conn, kind, payload) == "state_REJECTED"


async def test_the_reminder_card_leaves_out_the_queue_line(w):
    mandate_id = await w.confirmed()
    cook = w.asker(COOK, "Cook")
    assert (await w.order(cook, item(ATTA, 2)))["status"] == "held"
    w.now[0] += 10 * MIN
    reminded(w)
    [card] = reminder_cards(w, mandate_id)
    for lang in ("en", "kn"):
        text = render("kid_card", Role.KID, card, lang=lang, phrase="blue kettle").text
        assert "waiting" not in text and "ಕಾಯುತ್ತಿದೆ" not in text
    text = render("kid_card", Role.KID, card, lang="en", phrase="blue kettle").text
    assert text.startswith("Reminder: order from Amma:")


@pytest.mark.parametrize("lang", ["en", "kn"])
def test_the_asker_message_names_the_approver_and_keeps_stop(lang):
    out = render(
        "still_waiting",
        Role.PARENT,
        {"mandate_id": "m1", "approver_label": "Ravi"},
        lang=lang,
    )
    assert "Ravi" in out.text and [a for a, _ in out.buttons] == [Action.STOP]
    if lang == "en":
        assert out.text.startswith("Still waiting for Ravi.")


async def test_one_household_failing_does_not_stop_the_others(w, monkeypatch):
    mandate_id = await w.confirmed()
    w.now[0] += 10 * MIN
    real = gdb.approver_of
    calls = []

    def flaky(conn, household_id):
        calls.append(household_id)
        if len(calls) == 1:
            raise RuntimeError("boom")
        return real(conn, household_id)

    monkeypatch.setattr(gdb, "approver_of", flaky)
    assert reminded(w) == []  # failed, and rolled back: no row, so it is tried again
    assert reminded(w) == [mandate_id]


# ----- the table ---------------------------------------------------------------------------


async def test_a_reminder_row_never_changes_or_goes(w):
    mandate_id = await w.confirmed()
    w.now[0] += 10 * MIN
    reminded(w)
    with w.db.tx() as conn:
        assert gdb.mark_reminded(conn, mandate_id, w.now[0]) is False
    for sql in ("UPDATE reminders SET sent_at = 'x'", "DELETE FROM reminders"):
        with pytest.raises(sqlite3.IntegrityError), w.db.tx() as conn:
            conn.execute(sql)


# ----- policy ------------------------------------------------------------------------------


def test_policy_has_the_reminder_key():
    assert load_policy().approver_reminder_minutes == 10


@pytest.mark.parametrize("minutes", [0, -5, 60, 61, None, "10"])
def test_policy_refuses_a_reminder_that_could_never_be_sent(minutes):
    raw = json.loads(load_policy().model_dump_json())
    raw["approver_reminder_minutes"] = minutes
    with pytest.raises(ValidationError):
        Policy.model_validate_json(json.dumps(raw))


def test_policy_refuses_a_missing_reminder_key():
    raw = json.loads(load_policy().model_dump_json())
    del raw["approver_reminder_minutes"]
    with pytest.raises(ValidationError):
        Policy.model_validate_json(json.dumps(raw))


# ----- the timer ---------------------------------------------------------------------------


async def test_the_timer_sends_the_reminder(w, monkeypatch):
    mandate_id = await w.confirmed()
    w.now[0] += 10 * MIN

    class Stop(Exception):
        pass

    async def stop(_seconds):
        raise Stop

    monkeypatch.setattr(gate_app.asyncio, "sleep", stop)
    with pytest.raises(Stop):
        await gate_app.sweep_forever(w.actions, 5.0)
    assert len(reminder_cards(w, mandate_id)) == 1
    monkeypatch.setattr(gate_app.asyncio, "sleep", asyncio.sleep)


async def test_two_milk_orders_in_a_row_each_get_their_own_reminder(w):
    first = await w.confirmed()
    w.now[0] += 10 * MIN
    assert reminded(w) == [first]
    assert await w.code("reject", first) == "rejected"
    await w.search("atta", "milk")
    second = (await w.prepare(item(ATTA), item(MILK, 2)))["mandate_id"]
    assert await w.code("confirm", second, PARENT) == "confirmed"
    w.now[0] += 10 * MIN
    assert reminded(w) == [second]
