"""One open order per approver, and Ordr's queue (PRD v1.5 section 6).

A held order is only the asker's item list, in Ordr. It never touches the store cart and is not
priced. When the open order ends, the oldest held order is searched again and goes through the
normal path. "Not now" pauses releases. An unreviewed NEEDS_REVIEW refuses new orders.
"""

import asyncio
import json
from datetime import timedelta

import pytest
from gate_fakes import add_asker
from test_actions import ActWorld
from test_service import ATTA, KID, MILK, PARENT, T0, TOKEN, item

from ordr.contracts import Role, State
from ordr.gate import db as gdb
from ordr.gate import messages
from ordr.gate.app import _stale
from ordr.gate.service import GateError
from ordr.store.server import STORE

COOK, MAID, DRIVER, GARDENER = "919800000004", "919800000005", "919800000006", "919800000007"
EGGS = ("sku_ff_eggs_12", "spin_ff_eggs_12")


class QueueWorld(ActWorld):
    """ActWorld plus more askers. `amma` is the first asker (number PARENT)."""

    def __init__(self, tmp_path, monkeypatch) -> None:
        super().__init__(tmp_path, monkeypatch)
        self.amma = self.parent

    def asker(self, number: str, label: str):
        with self.db.tx() as conn:
            add_asker(conn, self.hid, number, label=label)
        return self.gate.authenticate(TOKEN, number)

    async def order(self, caller, *items: dict, queries=("atta", "milk")) -> dict:
        for query in queries:
            await self.gate.search_products(caller, query)
        return await self.gate.prepare_order(caller, list(items))

    def store_writes(self) -> int:
        return self.calls.count("update_cart") + self.calls.count("clear_cart")

    def to(self, kind: str, mandate_id: str) -> list[str]:
        return [m["to"] for m in self.outbox(kind) if m.get("mandate_id") == mandate_id]

    def member_of(self, kind: str, mandate_id: str) -> list[str]:
        rows = self.db.conn().execute(
            "SELECT member_id, payload_json FROM outbox WHERE kind = ? ORDER BY id", (kind,)
        )
        return [
            r["member_id"]
            for r in rows
            if json.loads(r["payload_json"]).get("mandate_id") == mandate_id
        ]


@pytest.fixture
def w(tmp_path, monkeypatch):
    world = QueueWorld(tmp_path, monkeypatch)
    yield world
    world.db.close()


async def amma_prepared(w) -> str:
    return (await w.order(w.amma, item(ATTA), item(MILK)))["mandate_id"]


# ----- holding -------------------------------------------------------------------------------


async def test_another_askers_order_is_held_in_ordr_not_in_the_store_cart(w):
    first = await amma_prepared(w)
    cart, writes = dict(STORE.cart), w.store_writes()
    cook = w.asker(COOK, "Cook")
    out = await w.order(cook, item(ATTA, 2))
    assert out["status"] == "held"
    held = w.row(out["mandate_id"])
    assert held["state"] == State.HELD.value and held["asker_id"] == cook.member_id
    assert held["cart_json"] is None and held["total_paise"] is None  # not priced
    assert STORE.cart == cart and w.store_writes() == writes  # store cart untouched
    assert w.state(first) is State.PREPARED  # never replaced
    assert w.open_count() == 1
    # Told by code, with Stop. No read-back for the cook, nothing to the approver.
    assert w.member_of("held", out["mandate_id"]) == [cook.member_id]
    assert w.to("readback", out["mandate_id"]) == []
    assert w.to("replace_cart", out["mandate_id"]) == []


async def test_two_askers_at_once_one_open_and_one_held(w):
    cook = w.asker(COOK, "Cook")
    for caller in (w.amma, cook):
        await w.gate.search_products(caller, "atta")
    results = await asyncio.gather(
        w.gate.prepare_order(w.amma, [item(ATTA)]), w.gate.prepare_order(cook, [item(ATTA, 2)])
    )
    assert sorted(r["status"] for r in results) == ["held", "prepared"]
    assert w.open_count() == 1
    [live] = [r for r in results if r["status"] == "prepared"]
    request = json.loads(w.row(live["mandate_id"])["request_json"])["items"]
    assert STORE.cart == {i["spin_id"]: i["qty"] for i in request}


async def test_one_held_order_per_asker_and_at_most_three_per_approver(w):
    await amma_prepared(w)
    cook = w.asker(COOK, "Cook")
    assert (await w.order(cook, item(ATTA)))["status"] == "held"
    with pytest.raises(GateError) as err:  # their second order: one held per asker
        await w.order(cook, item(MILK))
    assert err.value.code == "order_already_open"
    for number, label in ((MAID, "Maid"), (DRIVER, "Driver")):
        assert (await w.order(w.asker(number, label), item(ATTA)))["status"] == "held"
    with pytest.raises(GateError) as err:
        await w.order(w.asker(GARDENER, "Gardener"), item(ATTA))
    assert err.value.code == "queue_full"
    with w.db.tx() as conn:
        assert gdb.held_count(conn, "acct1") == 3


async def test_an_askers_own_confirmed_order_still_refuses_a_new_one(w):
    first = await amma_prepared(w)
    assert await w.code("confirm", first, PARENT) == "confirmed"
    with pytest.raises(GateError) as err:
        await w.order(w.amma, item(ATTA))
    assert err.value.code == "order_already_open"
    assert w.state(first) is State.PARENT_CONFIRMED


async def test_an_unreviewed_needs_review_holds_instead_of_refusing(w):
    # PRD v1.5 s. 9E (2 Dec): the asker is never stuck. Held, nothing in the store cart.
    w.fake(State.NEEDS_REVIEW, reviewed_at=None)
    cook = w.asker(COOK, "Cook")
    out = await w.order(cook, item(ATTA))
    assert w.state(out["mandate_id"]) is State.HELD
    with w.db.tx() as conn:
        assert gdb.held_count(conn, "acct1") == 1
    [held] = [m for m in w.outbox("held") if m["mandate_id"] == out["mandate_id"]]
    assert held["review"] is True


# ----- release -------------------------------------------------------------------------------


async def end_by_reject(w, first):
    assert await w.code("confirm", first, PARENT) == "confirmed"
    assert await w.code("reject", first) == "rejected"


async def end_by_stop(w, first):
    assert await w.code("stop", first, PARENT) == "stopped"


async def end_by_abort_tool(w, first):
    await w.gate.abort_order(w.amma, first)


async def end_by_paying(w, first):
    assert await w.code("confirm", first, PARENT) == "confirmed"
    assert await w.code("approve", first) == "placed"
    assert await w.code("pay", first) == "paid"


async def end_by_not_paying(w, first):
    assert await w.code("confirm", first, PARENT) == "confirmed"
    assert await w.code("approve", first) == "placed"
    w.now[0] += timedelta(minutes=5)  # the store has failed the unpaid order by now
    assert await w.code("dont_pay", first) == "unpaid"


async def end_by_review(w, first):
    assert await w.code("confirm", first, PARENT) == "confirmed"
    assert await w.code("approve", first) == "placed"
    assert await w.code("dont_pay", first) == "needs_review"  # the store still says pending
    assert await w.code("reviewed", first) == "reviewed"


async def end_by_expiry(w, first):
    w.now[0] = T0 + timedelta(minutes=61)  # the first order expires; the held one is newer
    await w.gate.sweep_queue()


async def end_by_block(w, first):
    assert await w.code("confirm", first, PARENT) == "confirmed"
    STORE.switch_add_expensive_item()  # someone else changed the cart
    assert await w.code("approve", first) == "blocked"


@pytest.mark.parametrize(
    "end, ended, released",
    [
        (end_by_reject, State.REJECTED, State.PREPARED),
        (end_by_stop, State.ABORTED, State.PREPARED),
        (end_by_abort_tool, State.ABORTED, State.PREPARED),
        (end_by_paying, State.PAID, State.PREPARED),
        (end_by_not_paying, State.UNPAID, State.PREPARED),
        # Held before the order went to review; released once the approver has checked it.
        (end_by_review, State.NEEDS_REVIEW, State.PREPARED),
        (end_by_expiry, State.EXPIRED, State.PREPARED),
        # The cart has someone else's item now: not ours, so the approver is asked (rule 7).
        (end_by_block, State.BLOCKED, State.WAITING_FOR_CART),
    ],
)
async def test_when_the_open_order_ends_the_held_order_gets_its_turn(w, end, ended, released):
    first = await amma_prepared(w)
    cook = w.asker(COOK, "Cook")
    w.now[0] += timedelta(minutes=5)  # held later, so it expires later than the first order
    held = (await w.order(cook, item(ATTA, 2), queries=("atta",)))["mandate_id"]
    await end(w, first)
    assert w.state(first) is ended
    assert w.state(held) is released
    if released is State.PREPARED:
        assert w.member_of("readback", held) == [cook.member_id]  # the normal read-back
        assert STORE.cart == {ATTA[1]: 2}
    else:
        assert w.to("replace_cart", held) == ["kid"]


async def test_held_orders_are_released_oldest_first(w):
    first = await amma_prepared(w)
    cook, maid = w.asker(COOK, "Cook"), w.asker(MAID, "Maid")
    a = (await w.order(cook, item(ATTA), queries=("atta",)))["mandate_id"]
    w.now[0] += timedelta(seconds=1)
    b = (await w.order(maid, item(ATTA, 3), queries=("atta",)))["mandate_id"]
    await end_by_stop(w, first)
    assert (w.state(a), w.state(b)) == (State.PREPARED, State.HELD)
    assert await w.code("stop", a, COOK) == "stopped"
    assert w.state(b) is State.PREPARED
    assert w.member_of("readback", b) == [maid.member_id]


async def test_a_new_order_waits_behind_held_ones_even_if_the_account_looks_free(w):
    first = await amma_prepared(w)
    cook = w.asker(COOK, "Cook")
    held = (await w.order(cook, item(ATTA), queries=("atta",)))["mandate_id"]
    # End it with a bare state move, so no release runs yet.
    with w.db.tx() as conn:
        gdb.transition(conn, first, State.PREPARED, State.ABORTED, event="test")
    maid = w.asker(MAID, "Maid")
    out = await w.order(maid, item(MILK), queries=("milk",))
    assert out["status"] == "held"  # behind the cook
    assert w.state(held) is State.PREPARED  # and the cook was released at once
    assert w.state(out["mandate_id"]) is State.HELD


async def test_release_searches_again_and_never_swaps_a_gone_item(w):
    first = await amma_prepared(w)
    cook, maid = w.asker(COOK, "Cook"), w.asker(MAID, "Maid")
    gone = (await w.order(cook, item(MILK), queries=("milk",)))["mandate_id"]
    w.now[0] += timedelta(seconds=1)
    nxt = (await w.order(maid, item(ATTA), queries=("atta",)))["mandate_id"]
    STORE.switch_out_of_stock(MILK[0])
    searches = w.calls.count("search_products")
    await end_by_stop(w, first)
    assert w.calls.count("search_products") > searches  # searched again at release
    assert w.state(gone) is State.ABORTED
    failed = [m for m in w.outbox("order_failed") if m["mandate_id"] == gone]
    assert [(m["to"], m["code"]) for m in failed] == [("parent", "not_available")]  # asker only
    assert w.state(nxt) is State.PREPARED  # the next one gets its turn
    assert STORE.cart == {ATTA[1]: 1}  # no milk of any kind


async def test_release_refreshes_the_search_so_rule_5_still_holds(w):
    first = await amma_prepared(w)
    cook = w.asker(COOK, "Cook")
    held = (await w.order(cook, item(ATTA), queries=("atta",)))["mandate_id"]
    w.now[0] += timedelta(minutes=20)  # older than the 15 min search window
    await end_by_stop(w, first)
    assert w.state(held) is State.PREPARED
    seen = (
        w.db.conn()
        .execute("SELECT seen_at FROM search_results WHERE sku_id = ? AND spin_id = ?", ATTA)
        .fetchone()["seen_at"]
    )
    assert seen == gdb.iso(w.now[0])


async def test_release_gives_a_fresh_expiry(w):
    first = await amma_prepared(w)
    cook = w.asker(COOK, "Cook")
    STORE.switch_add_expensive_item()  # so the release stops at the Replace prompt
    held = (await w.order(cook, item(ATTA), queries=("atta",)))["mandate_id"]
    w.now[0] += timedelta(minutes=50)
    await end_by_stop(w, first)
    row = w.row(held)
    assert row["state"] == State.WAITING_FOR_CART.value
    assert row["expires_at"] == gdb.iso(w.now[0] + timedelta(minutes=60))


# ----- stop, expiry, removal -----------------------------------------------------------------


async def test_the_asker_can_stop_a_held_order(w):
    first = await amma_prepared(w)
    cook = w.asker(COOK, "Cook")
    held = (await w.order(cook, item(ATTA), queries=("atta",)))["mandate_id"]
    writes = w.store_writes()
    assert await w.code("stop", held, COOK) == "stopped"
    assert w.state(held) is State.ABORTED
    assert w.to("stopped", held) == ["parent"]  # the approver never saw it
    assert w.store_writes() == writes and w.state(first) is State.PREPARED
    assert await w.code("stop", held, PARENT) == "not_found"  # Amma cannot stop the cook's


async def test_abort_order_stops_a_held_order(w):
    await amma_prepared(w)
    cook = w.asker(COOK, "Cook")
    held = (await w.order(cook, item(ATTA), queries=("atta",)))["mandate_id"]
    assert (await w.gate.abort_order(cook, held))["state"] == "ABORTED"
    assert (await w.gate.get_order_status(cook, held))["state"] == "ABORTED"


async def test_a_held_order_expires_from_when_it_was_held(w):
    first = await amma_prepared(w)
    assert await w.code("confirm", first, PARENT) == "confirmed"  # open until T0 + 60 min
    w.now[0] += timedelta(minutes=1)
    cook = w.asker(COOK, "Cook")
    held = (await w.order(cook, item(ATTA), queries=("atta",)))["mandate_id"]
    w.now[0] = T0 + timedelta(minutes=59)
    await w.gate.sweep_queue()
    assert w.state(held) is State.HELD
    w.now[0] = T0 + timedelta(minutes=62)  # both are past their time: neither is released
    await w.gate.sweep_queue()
    assert (w.state(first), w.state(held)) == (State.EXPIRED, State.EXPIRED)
    assert w.to("expired", held) == ["parent"]  # the asker only
    assert w.to("readback", held) == []


async def test_removing_an_asker_stops_their_held_order(w):
    await amma_prepared(w)
    cook = w.asker(COOK, "Cook")
    held = (await w.order(cook, item(ATTA), queries=("atta",)))["mandate_id"]
    assert w.actions.command(KID, "remove")["code"] == "asked"
    [ask] = w.outbox("remove_choose")
    stored = w.db.conn().execute(
        "SELECT payload_json FROM prompts WHERE prompt_id = ?", (ask["prompt_id"],)
    )
    options = json.loads(stored.fetchone()["payload_json"])["options"]
    option = [o["member_id"] for o in options].index(cook.member_id)
    out = await w.actions.act(KID, "rm-1", "remove_member", ask["prompt_id"], option)
    assert out["code"] == "removed"
    assert w.state(held) is State.ABORTED


async def test_a_held_order_whose_asker_left_is_skipped_at_release(w):
    first = await amma_prepared(w)
    cook, maid = w.asker(COOK, "Cook"), w.asker(MAID, "Maid")
    gone = (await w.order(cook, item(ATTA), queries=("atta",)))["mandate_id"]
    w.now[0] += timedelta(seconds=1)
    nxt = (await w.order(maid, item(ATTA, 3), queries=("atta",)))["mandate_id"]
    with w.db.tx() as conn:  # removed without the usual stop, to test the release check
        gdb.remove_member(conn, cook.member_id)
    await end_by_stop(w, first)
    assert w.state(gone) is State.ABORTED and w.reason(gone) == "asker no longer active"
    assert w.state(nxt) is State.PREPARED


# ----- rule 7 and Not now --------------------------------------------------------------------


async def test_release_never_replaces_the_approvers_own_cart_without_a_tap(w):
    first = await amma_prepared(w)
    cook = w.asker(COOK, "Cook")
    held = (await w.order(cook, item(ATTA, 2), queries=("atta",)))["mandate_id"]
    await end_by_stop(w, first)
    assert w.state(held) is State.PREPARED  # the cart was ours, so it was filled
    # Second round: the approver's own items are in the cart when the next order is released.
    maid = w.asker(MAID, "Maid")
    nxt = (await w.order(maid, item(MILK), queries=("milk",)))["mandate_id"]
    assert w.state(nxt) is State.HELD
    STORE.switch_preload_cart()  # the approver shops for themselves in the store app
    own = dict(STORE.cart)
    assert await w.code("stop", held, COOK) == "stopped"
    assert w.state(nxt) is State.WAITING_FOR_CART
    assert w.to("replace_cart", nxt) == ["kid"]
    assert STORE.cart == own  # untouched until the tap


async def not_now_with_two_held(w):
    """Amma's order, then cook and maid held. The approver's own items go in the cart, Amma
    stops, the cook's order asks Replace / Not now, and the approver taps Not now."""
    first = await amma_prepared(w)
    cook, maid = w.asker(COOK, "Cook"), w.asker(MAID, "Maid")
    a = (await w.order(cook, item(ATTA), queries=("atta",)))["mandate_id"]
    w.now[0] += timedelta(seconds=1)
    b = (await w.order(maid, item(ATTA, 3), queries=("atta",)))["mandate_id"]
    STORE.switch_preload_cart()
    await end_by_stop(w, first)
    assert w.state(a) is State.WAITING_FOR_CART
    assert await w.code("not_now", a) == "not_now"
    assert w.state(a) is State.ABORTED
    return a, b


async def test_not_now_pauses_releases_for_30_minutes(w):
    _, b = await not_now_with_two_held(w)
    own = dict(STORE.cart)
    told = len(w.member_of("held", b))
    paused_at = w.now[0]
    for minutes in (0, 10, 29):
        w.now[0] = paused_at + timedelta(minutes=minutes)
        await w.gate.sweep_queue()
        assert w.state(b) is State.HELD
    assert len(w.outbox("replace_cart")) == 1  # one Replace prompt in the pause
    assert len(w.member_of("held", b)) == told  # the held asker hears nothing new
    assert STORE.cart == own
    w.now[0] = paused_at + timedelta(minutes=31)
    await w.gate.sweep_queue()
    assert w.state(b) is State.WAITING_FOR_CART  # asks again, still never replaces
    assert len(w.outbox("replace_cart")) == 2 and STORE.cart == own


async def test_an_empty_store_cart_ends_the_pause_at_the_next_sweep(w):
    _, b = await not_now_with_two_held(w)
    await w.gate.sweep_queue()
    assert w.state(b) is State.HELD
    STORE.clear_cart()  # the approver checked out their own things in the store app
    await w.gate.sweep_queue()
    assert w.state(b) is State.PREPARED  # empty is ours: straight to the read-back
    assert len(w.outbox("replace_cart")) == 1
    assert "releases_resumed" in w.events()


async def test_a_new_order_in_the_pause_is_held_too(w):
    a, b = await not_now_with_two_held(w)
    out = await w.order(w.amma, item(ATTA), queries=("atta",))
    assert out["status"] == "held"
    assert len(w.outbox("replace_cart")) == 1


async def test_a_held_order_still_expires_in_the_pause(w):
    _, b = await not_now_with_two_held(w)
    w.now[0] = T0 + timedelta(minutes=61)  # the maid's order was held at T0 plus 1 s
    await w.gate.sweep_queue()
    assert w.state(b) is State.EXPIRED and w.to("expired", b) == ["parent"]


# ----- what people see ---------------------------------------------------------------------


async def test_the_approvers_card_says_how_many_orders_wait(w):
    first = await amma_prepared(w)
    for number, label in ((COOK, "Cook"), (MAID, "Maid")):
        await w.order(w.asker(number, label), item(ATTA), queries=("atta",))
    assert await w.code("confirm", first, PARENT) == "confirmed"
    [card] = w.outbox("kid_card")
    assert card["waiting"] == 2
    text = messages.render("kid_card", Role.KID, card, lang="en", phrase="blue").text
    assert "2 more orders waiting." in text
    one = messages.render("kid_card", Role.KID, {**card, "waiting": 1}, lang="kn", phrase="x")
    assert "ಇನ್ನೂ 1 ಆರ್ಡರ್ ಕಾಯುತ್ತಿದೆ." in one.text
    none = messages.render("kid_card", Role.KID, {**card, "waiting": 0}, lang="en", phrase="x")
    assert "waiting" not in none.text


@pytest.mark.parametrize("lang", ["en", "kn"])
def test_the_held_message_has_stop_and_is_spoken(lang):
    out = messages.render("held", Role.PARENT, {"mandate_id": "m" * 32}, lang=lang)
    assert [action.value for action, _ in out.buttons] == ["stop"]
    assert out.speak
    if lang == "en":
        assert out.text.startswith("Your order is in line. I will tell you when it is your turn.")


def test_the_card_limit_matches_the_queue_limit():
    assert messages.MAX_HELD == gdb.MAX_HELD


async def test_the_held_message_is_dropped_once_the_order_moved_on(w):
    first = await amma_prepared(w)
    cook = w.asker(COOK, "Cook")
    held = (await w.order(cook, item(ATTA), queries=("atta",)))["mandate_id"]
    conn = w.db.conn()
    assert _stale(conn, "held", {"mandate_id": held}) is None
    await end_by_stop(w, first)
    assert _stale(conn, "held", {"mandate_id": held}) == "state_PREPARED"


# ----- database rules ------------------------------------------------------------------------


def _held(conn, w, asker_id):
    return gdb.create_mandate(
        conn,
        household_id=w.hid,
        asker_id=asker_id,
        request_json="{}",
        ttl=timedelta(minutes=60),
        now=w.now[0],
        held=True,
    )


def test_the_database_keeps_one_held_per_asker_and_three_per_account(w):
    cook = w.asker(COOK, "Cook")
    with w.db.tx() as conn:
        _held(conn, w, w.asker_id)
        # HELD is not open: an open order can be made next to it.
        gdb.create_mandate(
            conn,
            household_id=w.hid,
            asker_id=cook.member_id,
            request_json="{}",
            ttl=timedelta(minutes=60),
            now=w.now[0],
        )
    with pytest.raises(gdb.AlreadyHeld), w.db.tx() as conn:
        _held(conn, w, w.asker_id)
    ids = [w.asker(n, label).member_id for n, label in ((MAID, "Maid"), (DRIVER, "Driver"))]
    with w.db.tx() as conn:
        for asker_id in ids:
            _held(conn, w, asker_id)
    gardener = w.asker(GARDENER, "Gardener")
    with pytest.raises(gdb.QueueFull), w.db.tx() as conn:
        _held(conn, w, gardener.member_id)


def test_held_moves_only_to_waiting_aborted_or_expired(w):
    for target in State:
        allowed = target in (State.WAITING_FOR_CART, State.ABORTED, State.EXPIRED)
        assert (target in gdb.TRANSITIONS[State.HELD]) is allowed
    assert State.HELD not in gdb.OPEN_STATES
    assert all(State.HELD not in nexts for nexts in gdb.TRANSITIONS.values())  # only by insert


def test_release_needs_a_fresh_expiry_and_nothing_else(w):
    with w.db.tx() as conn:
        mid = _held(conn, w, w.asker_id)
    with pytest.raises(ValueError), w.db.tx() as conn:
        gdb.transition(conn, mid, State.HELD, State.WAITING_FOR_CART, event="t")
    with pytest.raises(ValueError, match="cannot set"), w.db.tx() as conn:
        gdb.transition(
            conn,
            mid,
            State.HELD,
            State.WAITING_FOR_CART,
            event="t",
            set_fields={"expires_at": w.now[0], "cart_hash": "x"},
        )
    with w.db.tx() as conn:
        assert gdb.transition(
            conn,
            mid,
            State.HELD,
            State.WAITING_FOR_CART,
            event="t",
            set_fields={"expires_at": w.now[0] + timedelta(minutes=60)},
        )
