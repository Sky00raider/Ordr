"""Prompt presses (contracts PR): one check for every non-order button (rule 6, PRD v1.5 s. 10).

The real handlers come with rows 2 and 3 and tap choices. Here a test handler records calls.
"""

import sqlite3
from datetime import timedelta

import pytest
from gate_fakes import add_asker
from test_actions import KEY, ActWorld
from test_service import KID, PARENT, T0

from ordr.contracts import Action, PromptKind
from ordr.gate import db as gdb
from ordr.gate.actions import Actions

COOK = "919800000061"


@pytest.fixture
def w(tmp_path, monkeypatch):
    world = ActWorld(tmp_path, monkeypatch)
    world.handled = []

    def handler(conn, prompt, member_id, action, option):
        world.handled.append((prompt["prompt_id"], member_id, action, option))
        conn.execute("UPDATE members SET voice = 0 WHERE member_id = ?", (member_id,))
        if world.handler_fails:
            raise RuntimeError("handler broke")
        return "done", {"extra": "yes"}

    world.handler_fails = False
    world.handler = handler
    for kind in PromptKind:
        world.actions.register_prompt(kind, handler)
    yield world
    assert gdb.verify_chain(world.db.conn())
    world.db.close()


def prompt(w, kind=PromptKind.VOICE, member_id=None, payload=None) -> str:
    with w.db.tx() as conn:
        return gdb.create_prompt(conn, member_id or w.asker_id, kind, payload, w.now[0])


def used(w, prompt_id) -> str | None:
    return (
        w.db.conn()
        .execute("SELECT used_at FROM prompts WHERE prompt_id = ?", (prompt_id,))
        .fetchone()["used_at"]
    )


def voice(w) -> int:
    return gdb.get_member(w.db.conn(), w.asker_id)["voice"]


async def press(w, action, ref, number=PARENT, option=None, mid=None):
    w._n += 1
    return await w.actions.act(number, mid or f"p{w._n}", action.value, ref, option)


# ----- the database ------------------------------------------------------------------------


def test_a_prompt_has_a_random_id_and_only_used_at_may_change_once(w):
    b, a = prompt(w), prompt(w)  # a is the newer one
    assert a != b and len(a) == 32
    with w.db.tx() as conn:
        assert gdb.use_prompt(conn, a, w.asker_id, Action.VOICE_OFF, w.now[0]) is not None
    for column, value in (
        ("member_id", "x"),
        ("kind", "join"),
        ("payload_json", '{"x":1}'),
        ("expires_at", "9999"),
        ("used_at", None),
    ):
        with pytest.raises(sqlite3.DatabaseError, match="prompt_fixed"), w.db.tx() as conn:
            conn.execute(f"UPDATE prompts SET {column} = ? WHERE prompt_id = ?", (value, a))  # noqa: S608


def test_prompts_are_for_active_members_only(w):
    with w.db.tx() as conn:
        gdb.remove_member(conn, w.asker_id)
    for who in (w.asker_id, "nobody"):
        with pytest.raises(ValueError), w.db.tx() as conn:
            gdb.create_prompt(conn, who, PromptKind.LANG)


def test_each_kind_expires_on_its_own_clock(w):
    kinds = [k for k in PromptKind if k is not PromptKind.JOIN]  # join: an invitee's (row 3)
    with w.db.tx() as conn:
        ids = {k: gdb.create_prompt(conn, w.asker_id, k, now=T0) for k in kinds}
    rows = {
        r["kind"]: r["expires_at"]
        for r in w.db.conn().execute("SELECT kind, expires_at FROM prompts")
    }
    for kind in kinds:
        assert rows[kind.value] == gdb.iso(T0 + gdb.PROMPT_TTL[kind]), ids[kind]
    assert gdb.PROMPT_TTL[PromptKind.CHOICE] == timedelta(minutes=15)
    assert gdb.PROMPT_TTL[PromptKind.ADD] == timedelta(minutes=15)
    assert gdb.PROMPT_TTL[PromptKind.JOIN] == gdb.INVITE_TTL == timedelta(hours=24)


def test_use_prompt_checks_member_kind_use_and_expiry_in_one_update(w):
    p = prompt(w)
    with w.db.tx() as conn:
        other = add_asker(conn, w.hid, COOK)
        cases = [
            (p, other, Action.VOICE_OFF, w.now[0]),  # someone else's
            (p, w.asker_id, Action.LANG_EN, w.now[0]),  # wrong kind
            (p, w.asker_id, Action.CONFIRM, w.now[0]),  # an order button
            (p, w.asker_id, Action.VOICE_OFF, w.now[0] + timedelta(hours=24)),  # expired
            ("nope", w.asker_id, Action.VOICE_OFF, w.now[0]),
        ]
        for args in cases:
            assert gdb.use_prompt(conn, *args) is None, args
        assert gdb.use_prompt(conn, p, w.asker_id, Action.VOICE_ON, w.now[0]) is not None
        assert gdb.use_prompt(conn, p, w.asker_id, Action.VOICE_ON, w.now[0]) is None  # once


def test_only_the_newest_prompt_of_a_kind_counts(w):
    old, other_kind = prompt(w), prompt(w, PromptKind.LANG)
    new = prompt(w)
    with w.db.tx() as conn:
        assert gdb.use_prompt(conn, old, w.asker_id, Action.VOICE_OFF, w.now[0]) is None
        assert gdb.use_prompt(conn, other_kind, w.asker_id, Action.LANG_KN, w.now[0]) is not None
        assert gdb.use_prompt(conn, new, w.asker_id, Action.VOICE_OFF, w.now[0]) is not None


# ----- presses -----------------------------------------------------------------------------


async def test_a_good_press_uses_the_prompt_and_makes_its_change_together(w):
    p = prompt(w)
    out = await press(w, Action.VOICE_OFF, p)
    assert out == {"ok": False, "code": "done", "extra": "yes"}
    assert w.handled == [(p, w.asker_id, Action.VOICE_OFF, None)]
    assert used(w, p) is not None and voice(w) == 0
    assert (w.attempts, w.placed) == (0, [])


async def test_a_prompt_counts_once_and_a_repeat_message_id_does_nothing(w):
    p = prompt(w)
    first = await press(w, Action.VOICE_OFF, p, mid="same")
    again = await press(w, Action.VOICE_OFF, p, mid="same")
    assert first["code"] == again["code"] == "done"
    assert (await press(w, Action.VOICE_ON, p))["code"] == "not_current"
    assert len(w.handled) == 1


async def test_only_the_prompts_own_active_member_may_press(w):
    p = prompt(w)
    with w.db.tx() as conn:
        add_asker(conn, w.hid, COOK)
    for number in (COOK, KID, "919800000099", "", None):
        assert (await press(w, Action.VOICE_OFF, p, number=number))["code"] == "not_found"
    with w.db.tx() as conn:
        gdb.remove_member(conn, w.asker_id)
    assert (await press(w, Action.VOICE_OFF, p))["code"] == "not_found"
    assert w.handled == [] and used(w, p) is None


async def test_the_action_must_fit_the_kind_and_an_order_ref_is_not_a_prompt(w):
    p = prompt(w, PromptKind.LANG)
    for action in (Action.VOICE_ON, Action.JOIN, Action.SAY_AGAIN):
        assert (await press(w, action, p))["code"] == "not_found"
    mandate_id = await w.prepared()
    assert (await press(w, Action.LANG_EN, mandate_id))["code"] == "not_found"
    assert (await press(w, Action.CONFIRM, p))["code"] == "not_found"  # a prompt is no mandate
    assert w.handled == [] and used(w, p) is None


async def test_an_expired_prompt_is_not_current_and_changes_nothing(w):
    p = prompt(w)
    w.now[0] += timedelta(hours=24)
    assert (await press(w, Action.VOICE_OFF, p))["code"] == "not_current"
    assert w.handled == [] and voice(w) == 1


async def test_a_failing_handler_leaves_the_prompt_unused_and_the_change_undone(w):
    p = prompt(w)
    w.handler_fails = True
    assert (await press(w, Action.VOICE_OFF, p))["code"] == "error"
    assert used(w, p) is None and voice(w) == 1  # one transaction: both rolled back


async def test_pick_needs_an_option_in_range_and_nothing_else_takes_one(w):
    choice = prompt(w, PromptKind.CHOICE, payload={"options": []})
    for option in (None, -1, 10, True):
        assert (await press(w, Action.PICK, choice, option=option))["code"] == "not_found"
    assert (await press(w, Action.SAY_AGAIN, choice, option=0))["code"] == "not_found"
    assert (await press(w, Action.PICK, choice, option=2))["code"] == "done"
    assert w.handled[-1][2:] == (Action.PICK, 2)
    mandate_id = await w.prepared()
    assert (await press(w, Action.CONFIRM, mandate_id, option=0))["code"] == "not_found"


async def test_a_kind_with_no_handler_yet_says_not_built_and_keeps_the_prompt(
    tmp_path, monkeypatch
):
    world = ActWorld(tmp_path, monkeypatch)
    try:
        bare = Actions(world.gate, world.upi, KEY)
        del bare._prompt_handlers[PromptKind.CHOICE]  # every kind has one now
        p = prompt(world, PromptKind.CHOICE)
        out = await bare.act(PARENT, "x1", Action.SAY_AGAIN.value, p)
        assert out == {"ok": False, "code": "not_built"}
        assert used(world, p) is None
    finally:
        world.db.close()


def test_prompt_rows_never_hold_a_number(w):
    prompt(w, PromptKind.CHOICE, payload={"options": [{"sku_id": "s", "label": "Milk"}]})
    rows = [tuple(r) for r in w.db.conn().execute("SELECT * FROM prompts")]
    assert PARENT not in repr(rows)
