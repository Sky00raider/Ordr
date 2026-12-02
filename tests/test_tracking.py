"""Delivery tracking (PRD v1.5 s. 9C).

The demo store moves a confirmed order PLACED, PACKED, OUT_FOR_DELIVERY, DELIVERED on a clock.
The gate's sweep sends each new stage once: the asker's update and a short line to the approver
(one message to the approver for a self-order). "Where is my order" goes from the bot to the
gate, never the model. Tracking is read only: no checkout, no cart tool, no state change.
"""

import json
from datetime import timedelta

import pytest
from bot_fakes import KID as BOT_KID
from bot_fakes import PARENT as BOT_PARENT
from bot_fakes import FakeChannel, FakeGate, FakeTranscriber, ForbiddenReplier
from test_actions import KEY, ActWorld
from test_one_tap import OneTapWorld
from test_queue import QueueWorld
from test_service import ATTA, KID, MILK, PARENT, TOKEN, item

from ordr.bot import texts
from ordr.bot.pipeline import Pipeline
from ordr.bot.seen import SeenStore
from ordr.config import Settings, load_policy
from ordr.contracts import Incoming, Role, State
from ordr.gate import db as gdb
from ordr.gate.actions import TRACK_WINDOW, Actions
from ordr.gate.app import pull_outbox
from ordr.gate.db import Database
from ordr.gate.messages import render
from ordr.gate.service import Gate
from ordr.gate.store_client import StoreUnavailable, parse_delivery
from ordr.store.server import STORE
from ordr.store.state import DemoStore, StoreError

STEP = 20  # seconds per stage in these tests
# Tools that change an order or a cart. Tracking must never call one.
WRITES = {"checkout", "update_cart", "clear_cart", "confirm_order"}


def later(w, seconds: float) -> None:
    w.now[0] = w.now[0] + timedelta(seconds=seconds)


def tracking(w, kind: str | None = None) -> list[dict]:
    kinds = {"delivery_status", "delivery_line", "track_none", "track_unknown", "track_fallback"}
    return [m for m in w.outbox(kind) if m["kind"] in kinds]


def stages_sent(w, mandate_id: str) -> list[str]:
    rows = w.db.conn().execute(
        "SELECT json_extract(data_json, '$.stage') AS s FROM audit_log "
        "WHERE mandate_id = ? AND event = 'delivery_stage' ORDER BY seq",
        (mandate_id,),
    )
    return [r["s"] for r in rows]


async def paid(w) -> str:
    mandate_id = await w.waiting_for_payment()
    assert await w.code("pay", mandate_id) == "paid"
    return mandate_id


@pytest.fixture
def w(tmp_path, monkeypatch):
    world = ActWorld(tmp_path, monkeypatch)
    monkeypatch.setattr(STORE, "stage_seconds", STEP)
    yield world
    assert gdb.verify_chain(world.db.conn())
    world.db.close()


@pytest.fixture
def seen(tmp_path):
    store = SeenStore(tmp_path / "bot.db")
    yield store
    store.close()


# ----- the store -------------------------------------------------------------------------------


def cash_order(store: DemoStore) -> str:
    store.cart = {"spin_sunrise_atta_5kg": 1}
    return store.app_checkout()["order_id"]


def test_the_store_moves_a_confirmed_order_through_the_stages_on_a_clock():
    now = [1000.0]
    store = DemoStore(clock=lambda: now[0], stage_seconds=STEP)
    order_id = cash_order(store)  # a Cash order is confirmed when placed

    def at(seconds: float) -> dict:
        now[0] = 1000.0 + seconds
        return store.get_delivery_status(order_id, "addr_home")

    seen = [(s["stage"], s["etaMinutes"], s["delivered"]) for s in map(at, (0, 19, 20, 40, 50, 59))]
    assert seen == [
        ("PLACED", None, False),
        ("PLACED", None, False),
        ("PACKED", None, False),
        ("OUT_FOR_DELIVERY", 8, False),
        ("OUT_FOR_DELIVERY", 4, False),
        ("OUT_FOR_DELIVERY", 1, False),
    ]
    done = at(60)
    assert (done["stage"], done["delivered"], done["etaMinutes"]) == ("DELIVERED", True, None)
    assert at(10_000)["stage"] == "DELIVERED"
    # Swiggy's documented fields are all there.
    assert {"orderId", "deliveryBy", "serverNow", "etaText", "cancelled", "delivered"} <= set(done)
    assert {"disabled", "statusText", "pollIntervalSec"} <= set(done)
    assert done["deliveryBy"] == int((1000.0 + 3 * STEP) * 1000)


def test_get_orders_and_the_app_show_the_stage_but_status_stays_confirmed():
    now = [1000.0]
    store = DemoStore(clock=lambda: now[0], stage_seconds=STEP)
    order_id = cash_order(store)
    now[0] += 45
    [row] = store.get_orders()["orders"]
    assert row["status"] == "CONFIRMED"  # the gate's payment read-back checks this
    assert (row["currentStatus"], row["statusMessage"]) == ("OUT_FOR_DELIVERY", "Out for delivery")
    assert row["isActive"] is True and "estimatedDeliveryTime" in row
    view = store.app_order(order_id)
    assert (view["stage"], view["minutes_left"]) == ("OUT_FOR_DELIVERY", 6)
    now[0] += 60
    [row] = store.get_orders()["orders"]
    assert row["currentStatus"] == "DELIVERED" and row["isActive"] is False
    assert "estimatedDeliveryTime" not in row
    assert store.get_orders(active_only=True)["orders"] == []
    assert store.app_orders()[0]["stage"] == "DELIVERED"


def test_an_unpaid_order_has_no_stage_and_the_address_must_match():
    now = [1000.0]
    store = DemoStore(clock=lambda: now[0], stage_seconds=STEP)
    store.cart = {"spin_sunrise_atta_5kg": 1}
    placed = store.checkout("addr_home", "UPI")
    status = store.get_delivery_status(placed["orderId"], "addr_home")
    assert (status["stage"], status["statusText"], status["deliveryBy"]) == (
        None,
        "Waiting for payment",
        None,
    )
    assert store.get_orders()["orders"][0]["currentStatus"] == "PENDING_PAYMENT"
    with pytest.raises(StoreError):
        store.get_delivery_status(placed["orderId"], "addr_other")
    with pytest.raises(StoreError):
        store.get_delivery_status("IM-1", "addr_home")
    store.pay(placed["paasId"])
    now[0] += 30  # stages count from confirm_order, not from checkout or payment
    store.confirm_order(placed["orderId"], placed["paasId"])
    assert store.get_delivery_status(placed["orderId"], "addr_home")["stage"] == "PLACED"


def test_the_stage_length_is_a_setting(monkeypatch):
    monkeypatch.setenv("DELIVERY_STAGE_SECONDS", "7")
    assert Settings().delivery_stage_seconds == 7
    assert Settings(_env_file=None).delivery_stage_seconds > 0


@pytest.mark.parametrize(
    "data",
    [
        {"orderId": "IM-1", "stage": "LOST", "delivered": False},
        {"orderId": "IM-1", "stage": None, "delivered": False},
        {"orderId": "IM-2", "stage": "PACKED", "delivered": False},
        {"orderId": "IM-1", "stage": "PACKED", "delivered": True},
        {"orderId": "IM-1", "stage": "OUT_FOR_DELIVERY", "delivered": False, "etaMinutes": 0},
        {"orderId": "IM-1", "stage": "OUT_FOR_DELIVERY", "delivered": False, "etaMinutes": "5"},
    ],
)
def test_the_gate_refuses_an_odd_delivery_answer(data):
    with pytest.raises(StoreUnavailable):
        parse_delivery(data, "IM-1")


# ----- automatic updates -------------------------------------------------------------------


async def test_each_stage_is_sent_once_to_the_asker_and_the_approver(w):
    mandate_id = await paid(w)
    before = len(w.outbox())
    calls = len(w.calls)

    assert await w.actions.sweep_delivery() == [mandate_id]  # PLACED: recorded, not sent
    assert stages_sent(w, mandate_id) == ["PLACED"]
    assert len(w.outbox()) == before  # the receipt already said "confirmed"

    later(w, STEP)
    assert await w.actions.sweep_delivery() == [mandate_id]
    assert await w.actions.sweep_delivery() == []  # same stage: nothing again
    [update] = tracking(w, "delivery_status")
    assert update["to"] == "parent" and update["stage"] == "PACKED"
    lines = json.loads(w.row(mandate_id)["quote_json"])["lines"]  # store data, not the model
    assert update["items"] == [line["name"] for line in lines][:2]
    assert update["more"] == max(0, len(lines) - 2)
    [line] = tracking(w, "delivery_line")
    assert line["to"] == "kid" and line["stage"] == "PACKED" and line["asker_label"]

    later(w, STEP + 5)
    await w.actions.sweep_delivery()
    out = tracking(w, "delivery_status")[-1]
    assert (out["stage"], out["minutes_left"]) == ("OUT_FOR_DELIVERY", 6)

    later(w, STEP)
    await w.actions.sweep_delivery()
    assert stages_sent(w, mandate_id) == ["PLACED", "PACKED", "OUT_FOR_DELIVERY", "DELIVERED"]
    assert [m["stage"] for m in tracking(w, "delivery_status")] == [
        "PACKED",
        "OUT_FOR_DELIVERY",
        "DELIVERED",
    ]
    assert len(tracking(w, "delivery_line")) == 3

    # DELIVERED ends tracking: the store is not even asked any more.
    asked = w.calls.count("get_delivery_status")
    later(w, 600)
    assert await w.actions.sweep_delivery() == []
    assert w.calls.count("get_delivery_status") == asked
    # Read only: no order or cart tool, and the mandate stays PAID.
    assert not WRITES & set(w.calls[calls:])
    assert w.state(mandate_id) is State.PAID


async def test_the_messages_are_written_by_code_in_both_languages(w):
    mandate_id = await paid(w)
    later(w, 2 * STEP)
    await w.actions.sweep_delivery()
    [update] = tracking(w, "delivery_status")
    [line] = tracking(w, "delivery_line")
    en = render("delivery_status", Role.PARENT, update, lang="en")
    assert en.text.startswith("Your order is on the way. About 8 minutes left.")
    assert "Sunrise Whole Wheat Atta" in en.text and en.speak is True and en.buttons == ()
    kn = render("delivery_status", Role.PARENT, update, lang="kn")
    assert "ಸುಮಾರು 8 ನಿಮಿಷ" in kn.text
    approver = render("delivery_line", Role.KID, line, lang="en", phrase="blue mango")
    assert approver.text.startswith(f"Order from {line['asker_label']}: out for delivery")
    assert approver.speak is False
    assert w.row(mandate_id)["state"] == State.PAID.value


async def test_a_mid_stage_minutes_change_is_not_a_new_message(w):
    await paid(w)
    later(w, 2 * STEP)
    await w.actions.sweep_delivery()
    later(w, 10)
    await w.actions.sweep_delivery()
    assert [m["minutes_left"] for m in tracking(w, "delivery_status")] == [8]


async def test_a_missed_stage_is_skipped_and_only_the_latest_is_sent(w):
    mandate_id = await paid(w)
    later(w, 2 * STEP + 1)  # the gate was down through PLACED and PACKED
    await w.actions.sweep_delivery()
    assert stages_sent(w, mandate_id) == ["OUT_FOR_DELIVERY"]
    assert [m["stage"] for m in tracking(w, "delivery_status")] == ["OUT_FOR_DELIVERY"]


async def test_nothing_repeats_after_a_restart(w, tmp_path):
    mandate_id = await paid(w)
    later(w, STEP)
    await w.actions.sweep_delivery()
    sent = len(tracking(w))
    # A new process: a new database connection, gate and actions on the same file.
    w.db.close()
    db = Database(tmp_path / "gate.db")
    gate = Gate(db, w.store, load_policy(), TOKEN, clock=lambda: w.now[0])
    fresh = Actions(gate, w.upi, KEY)
    assert await fresh.sweep_delivery() == []
    assert len(tracking(w)) == sent
    later(w, STEP)
    assert await fresh.sweep_delivery() == [mandate_id]
    assert len(tracking(w)) == sent + 2  # the next stage, once, to both
    db.close()


async def test_tracking_stops_after_three_hours(w, monkeypatch):
    monkeypatch.setattr(STORE, "stage_seconds", 4 * 3600)  # the store never gets there
    mandate_id = await paid(w)
    later(w, 60)
    await w.actions.sweep_delivery()
    assert stages_sent(w, mandate_id) == ["PLACED"]
    later(w, TRACK_WINDOW.total_seconds())
    asked = w.calls.count("get_delivery_status")
    assert await w.actions.sweep_delivery() == []
    assert w.calls.count("get_delivery_status") == asked


async def test_store_trouble_skips_a_round_and_sends_nothing(w):
    await paid(w)
    later(w, STEP)

    async def down(real, args):
        raise StoreUnavailable("get_delivery_status failed")

    w.on_call("get_delivery_status", replace=down)
    assert await w.actions.sweep_delivery() == []
    assert tracking(w) == []


async def test_unpaid_blocked_and_review_orders_are_never_tracked(w):
    # Unpaid: Don't pay after the store failed the order.
    mandate_id = await w.waiting_for_payment()
    later(w, 6 * 60)
    assert await w.code("dont_pay", mandate_id) == "unpaid"
    # Blocked and in review, each with an order id and even a "paid" audit row.
    others = [
        w.fake(State.BLOCKED, order_id="IM-900001"),
        w.fake(State.NEEDS_REVIEW, order_id="IM-900002"),
    ]
    with w.db.tx() as conn:
        for other in [mandate_id, *others]:
            gdb.append_audit(conn, w.hid, other, "paid", {}, w.now[0])
    later(w, STEP)
    asked = w.calls.count("get_delivery_status")
    assert await w.actions.sweep_delivery() == []
    assert w.calls.count("get_delivery_status") == asked
    assert tracking(w) == []


async def test_a_voice_on_asker_gets_a_voice_note_and_the_approver_text(w):
    with w.db.tx() as conn:
        gdb.set_member_setting(conn, w.asker_id, voice=True)
    await paid(w)
    later(w, STEP)
    await w.actions.sweep_delivery()
    rows = pull_outbox(w.actions, Settings(_env_file=None, safe_phrase="blue mango"))
    spoken = {r["kind"]: r["speak"] for r in rows}
    assert spoken["delivery_status"] is True and spoken["delivery_line"] is False


async def test_a_removed_asker_gets_nothing_but_the_approver_still_hears(w):
    mandate_id = await paid(w)
    with w.db.tx() as conn:
        assert gdb.remove_member(conn, w.asker_id)
    later(w, STEP)
    assert await w.actions.sweep_delivery() == [mandate_id]
    assert tracking(w, "delivery_status") == []
    assert [m["to"] for m in tracking(w, "delivery_line")] == ["kid"]


# ----- self-order: one message, to the approver -----------------------------------------------


@pytest.fixture
def own(tmp_path, monkeypatch):
    world = OneTapWorld(tmp_path, monkeypatch)
    monkeypatch.setattr(STORE, "stage_seconds", STEP)
    yield world
    world.db.close()


async def test_a_self_order_gets_one_message_to_the_approver(own):
    mandate_id = await own.own_prepared()
    assert await own.code("approve", mandate_id) == "placed"
    assert await own.code("pay", mandate_id) == "paid"
    for _ in range(3):
        later(own, STEP)
        await own.actions.sweep_delivery()
    updates = tracking(own)
    assert [(m["kind"], m["to"]) for m in updates] == [("delivery_status", "kid")] * 3
    assert [m["stage"] for m in updates] == ["PACKED", "OUT_FOR_DELIVERY", "DELIVERED"]
    assert own.to_parent() == []
    text = render("delivery_status", Role.KID, updates[0], lang="en", phrase="blue mango").text
    assert (
        text.startswith("Your order is packed.") and "blue mango" not in text
    )  # status: no phrase


# ----- "where is my order" in the gate --------------------------------------------------------


async def test_no_paid_order_says_none_on_the_way(w):
    assert await w.actions.where_is(PARENT) == {"ok": True, "code": "none"}
    [reply] = tracking(w)
    assert (reply["kind"], reply["to"]) == ("track_none", "parent")
    assert render("track_none", Role.PARENT, reply, lang="en").text == (
        "You have no order on the way."
    )
    assert "get_delivery_status" not in w.calls


async def test_where_reads_the_live_stage_even_placed(w):
    mandate_id = await paid(w)
    later(w, 5)
    calls = len(w.calls)
    assert await w.actions.where_is(PARENT) == {"ok": True, "code": "status"}
    [reply] = tracking(w)
    assert (reply["kind"], reply["to"], reply["stage"]) == ("delivery_status", "parent", "PLACED")
    assert reply["mandate_id"] == mandate_id
    assert w.calls[calls:] == ["get_delivery_status"]  # one read, nothing else
    assert stages_sent(w, mandate_id) == []  # asking does not count as a sent stage


async def test_where_after_three_hours_says_none(w):
    await paid(w)
    later(w, TRACK_WINDOW.total_seconds() + 1)
    assert (await w.actions.where_is(PARENT))["code"] == "none"


async def test_where_with_the_store_down_says_so(w):
    await paid(w)

    async def down(real, args):
        raise StoreUnavailable("get_delivery_status failed")

    w.on_call("get_delivery_status", replace=down)
    assert (await w.actions.where_is(PARENT))["code"] == "unknown"
    assert [m["kind"] for m in tracking(w)] == ["track_fallback"]


async def test_where_is_for_askers_only(w):
    await paid(w)
    for number in (KID, "919999999999"):
        assert await w.actions.where_is(number) == {"ok": False, "code": "not_found"}
    assert tracking(w) == []


async def test_where_shows_only_the_askers_own_order(tmp_path, monkeypatch):
    w = QueueWorld(tmp_path, monkeypatch)
    try:
        cook = w.asker("919800000004", "Cook")
        out = await w.order(cook, item(ATTA), item(MILK))
        assert await w.code("confirm", out["mandate_id"], "919800000004") == "confirmed"
        assert await w.code("approve", out["mandate_id"]) == "placed"
        assert await w.code("pay", out["mandate_id"]) == "paid"
        assert (await w.actions.where_is(PARENT))["code"] == "none"  # Amma has none
        assert (await w.actions.where_is("919800000004"))["code"] == "status"
    finally:
        w.db.close()


# ----- "where is my order" in the bot: code, never the model ---------------------------------


@pytest.mark.parametrize(
    "body",
    [
        "where is my order",
        "Where is my order?",
        "Where's my order?",
        "wheres my order",
        "where is my order please",
        "Order status",
        "track my order",
        "ಆರ್ಡರ್ ಎಲ್ಲಿದೆ",
        "ನನ್ನ ಆರ್ಡರ್ ಎಲ್ಲಿದೆ?",
        "ದಯವಿಟ್ಟು ಆರ್ಡರ್ ಎಲ್ಲಿದೆ",
    ],
)
def test_track_words(body):
    assert texts.is_track(body)


@pytest.mark.parametrize(
    "body",
    ["", "order", "my order", "where is my milk", "where is my order of milk", "order atta", None],
)
def test_not_track_words(body):
    assert not texts.is_track(body)


def pipe(seen, stt=None):
    gate, channel = FakeGate(), FakeChannel()
    llm = ForbiddenReplier()
    return Pipeline(seen=seen, gate=gate, channel=channel, llm=llm, stt=stt), gate, channel


async def test_typed_where_goes_to_the_gate_never_the_model(seen):
    pipeline, gate, channel = pipe(seen)
    await pipeline.handle(Incoming(message_id="t1", number=BOT_PARENT, text="Where's my order?"))
    assert gate.wheres == [BOT_PARENT]
    assert channel.sent == []  # the gate's outbox answers


async def test_heard_kannada_where_goes_to_the_gate_never_the_model(seen):
    stt = FakeTranscriber("ಆರ್ಡರ್ ಎಲ್ಲಿದೆ")
    pipeline, gate, channel = pipe(seen, stt=stt)
    gate.members[BOT_PARENT]["lang"] = "kn"
    await pipeline.handle(
        Incoming(message_id="v1", number=BOT_PARENT, audio_id="media", audio_type="audio/ogg")
    )
    assert gate.wheres == [BOT_PARENT]
    assert channel.texts(BOT_PARENT) == [texts.I_HEARD["kn"].format(transcript="ಆರ್ಡರ್ ಎಲ್ಲಿದೆ")]


async def test_the_approver_asking_gets_the_fixed_reply(seen):
    pipeline, gate, channel = pipe(seen)
    await pipeline.handle(Incoming(message_id="t1", number=BOT_KID, text="where is my order"))
    assert gate.wheres == []


async def test_gate_down_or_refused_gets_fixed_text(seen):
    pipeline, gate, channel = pipe(seen)
    gate.where_error = True
    await pipeline.handle(Incoming(message_id="t1", number=BOT_PARENT, text="where is my order"))
    gate.where_error = False
    gate.where_result = {"ok": False, "code": "error"}
    await pipeline.handle(Incoming(message_id="t2", number=BOT_PARENT, text="order status"))
    assert channel.texts(BOT_PARENT) == [texts.GATE_DOWN["en"], texts.TRY_AGAIN["en"]]
