"""Open in store (N8, PRD v1.4.2 section 5 "Open in store path").

Ordr never places the order on this path: every test ends with zero checkout calls. The live
cart is the confirmed list: HANDED_OFF at once. Otherwise HANDOFF_WARNED, and the cart is written
only after the approver's Fill cart tap (rule 7). A handed-off cart is the approver's: the next
order waits for it to be checked out, or asks before replacing it.
"""

import ast
import asyncio
import json
from datetime import timedelta
from pathlib import Path

import pytest
from test_actions import KEY, ActWorld
from test_service import ATTA, KID, MILK, PARENT, STRANGER, item

from ordr.config import Settings
from ordr.contracts import Role, State
from ordr.gate import db as gdb
from ordr.gate.actions import Actions
from ordr.gate.app import StartupError, _stale, check_settings
from ordr.gate.messages import HANDOFF_WHY, LANGS, render
from ordr.gate.store_client import StoreUnavailable
from ordr.store.server import STORE

URL = "https://store-app.example/cart"
PHRASE = "blue mango"
ROOT = Path(__file__).parent.parent


class HandoffWorld(ActWorld):
    """ActWorld with STORE_APP_URL set."""

    def __init__(self, tmp_path, monkeypatch) -> None:
        super().__init__(tmp_path, monkeypatch)
        self.actions = Actions(self.gate, self.upi, KEY, URL)

    def writes(self) -> int:
        return self.calls.count("update_cart") + self.calls.count("clear_cart")

    def to(self, kind: str) -> list[dict]:
        return self.outbox(kind)

    def handed_off_event(self) -> dict:
        [row] = (
            self.db.conn()
            .execute("SELECT data_json FROM audit_log WHERE event = 'handed_off'")
            .fetchall()
        )
        return json.loads(row[0])

    def paused(self) -> bool:
        return gdb.releases_paused(self.db.conn(), "acct1", self.now[0])

    async def warned(self) -> str:
        """Confirmed, then the cart changed in the store app, then Open in store."""
        mandate_id = await self.confirmed()
        STORE.switch_add_expensive_item()
        assert await self.code("open_in_store", mandate_id) == "handoff_warned"
        return mandate_id


@pytest.fixture
def w(tmp_path, monkeypatch):
    world = HandoffWorld(tmp_path, monkeypatch)
    yield world
    assert world.attempts == 0 and world.placed == [] and STORE.orders == []
    assert world.outbox("payment") == []
    assert gdb.verify_chain(world.db.conn())
    everything = json.dumps(
        [list(r) for r in world.db.conn().execute("SELECT * FROM audit_log")], default=str
    )
    assert KID not in everything and PARENT not in everything
    world.db.close()


def _render(msg: dict, lang: str = "en"):
    role = Role.KID if msg["to"] == "kid" else Role.PARENT
    return render(msg["kind"], role, msg, lang=lang, phrase=PHRASE)


# ----- the button ------------------------------------------------------------------------------


async def test_the_card_has_open_in_store_between_approve_and_reject(w):
    mandate_id = await w.confirmed()
    [card] = w.to("kid_card")
    assert card["buttons"] == ["approve", "open_in_store", "reject"]
    for lang in LANGS:
        out = _render(card, lang)
        assert [a.value for a, _ in out.buttons] == card["buttons"]
        assert all(label in out.text for _, label in out.buttons)  # the text names each one
    w.now[0] += timedelta(minutes=w.gate.policy.approver_reminder_minutes + 1)
    assert w.actions.sweep_reminders() == [mandate_id]
    assert w.to("kid_card")[-1]["buttons"] == card["buttons"]


# ----- cart unchanged: handed off at once ------------------------------------------------------


async def test_an_unchanged_cart_is_handed_off_with_no_cart_write(w):
    mandate_id = await w.confirmed()
    writes, cart = w.writes(), dict(STORE.cart)
    assert await w.code("open_in_store", mandate_id) == "handed_off"
    assert w.state(mandate_id) is State.HANDED_OFF
    assert w.writes() == writes and STORE.cart == cart
    [ready] = w.to("handoff_ready")
    assert ready["to"] == "kid" and ready["url"] == URL and ready["mandate_id"] == mandate_id
    [told] = w.to("handed_off")
    assert told["to"] == "parent" and told["approver_label"] == "Approver"
    assert w.to("handoff_differs") == []
    event = w.handed_off_event()
    assert event.pop("by") == gdb.approver_of(w.db.conn(), w.hid)["member_id"]
    assert event == {
        "filled": False,
        "ready": True,
        "why": None,
        "from": "PARENT_CONFIRMED",
        "to": "HANDED_OFF",
    }
    assert w.paused()
    for lang in LANGS:
        text = _render(ready, lang).text
        assert f"\n\n{URL}\n\n" in text  # the link on its own, never inside other words
        assert PHRASE in text
    assert "Ordr will not place this order" in _render(ready).text
    assert "Approver will finish this order in the store app" in _render(told).text


async def test_the_handoff_is_logged_as_handed_off_not_a_purchase(w):
    mandate_id = await w.confirmed()
    await w.code("open_in_store", mandate_id)
    events = w.events()
    assert "handed_off" in events and "releases_paused" in events
    assert not {"approved", "committing", "placed", "paid"} & set(events)
    assert w.row(mandate_id)["reason"] == "handed off to the store app"


# ----- cart changed: warn, then Fill cart or Cancel --------------------------------------------


async def test_a_changed_cart_is_not_written_until_fill_cart(w):
    mandate_id = await w.confirmed()
    STORE.switch_add_expensive_item()  # someone adds to the cart in the store app
    writes = w.writes()
    assert await w.code("open_in_store", mandate_id) == "handoff_warned"
    assert w.state(mandate_id) is State.HANDOFF_WARNED
    assert w.writes() == writes  # rule 7: nothing written before the tap
    [warn] = w.to("handoff_warn")
    assert warn["to"] == "kid" and "buttons" not in warn
    out = _render(warn)
    assert [a.value for a, _ in out.buttons] == ["fill_cart", "cancel_fill"]
    assert "replaces the whole cart" in out.text
    assert w.to("handoff_ready") == [] and w.to("handed_off") == []

    assert await w.code("fill_cart", mandate_id) == "handed_off"
    assert w.writes() == writes + 1
    assert STORE.cart == {ATTA[1]: 1, MILK[1]: 1}
    assert w.state(mandate_id) is State.HANDED_OFF
    [ready] = w.to("handoff_ready")
    assert ready["url"] == URL
    assert w.handed_off_event()["filled"] is True and w.handed_off_event()["ready"] is True


async def test_cancel_leaves_the_cart_and_approve_then_refuses_the_changed_cart(w):
    mandate_id = await w.warned()
    writes, cart = w.writes(), dict(STORE.cart)
    assert await w.code("cancel_fill", mandate_id) == "handoff_cancelled"
    assert w.state(mandate_id) is State.PARENT_CONFIRMED
    assert w.writes() == writes and STORE.cart == cart
    assert [m["to"] for m in w.to("handoff_cancelled")] == ["kid"]
    assert await w.code("approve", mandate_id) == "blocked"
    w.blocked(mandate_id, "cart_changed")


async def test_cancel_then_open_again_can_still_fill(w):
    mandate_id = await w.warned()
    assert await w.code("cancel_fill", mandate_id) == "handoff_cancelled"
    assert await w.code("open_in_store", mandate_id) == "handoff_warned"
    assert await w.code("fill_cart", mandate_id) == "handed_off"


async def test_a_fill_that_does_not_match_is_handed_off_but_never_called_ready(w):
    mandate_id = await w.warned()
    STORE.switch_out_of_stock(MILK[0])  # the store drops the milk when the cart is filled
    assert await w.code("fill_cart", mandate_id) == "handed_off"
    assert w.state(mandate_id) is State.HANDED_OFF
    assert w.to("handoff_ready") == []
    [differs] = w.to("handoff_differs")
    assert differs["why"] == "item_dropped" and differs["url"] == URL
    event = w.handed_off_event()
    assert (event["ready"], event["why"]) == (False, "item_dropped")
    text = _render(differs).text
    assert "an item is missing" in text and "It is not ready" in text and URL in text
    assert "ready for you" not in text


async def test_an_unchanged_cart_with_an_item_out_of_stock_is_not_ready(w):
    mandate_id = await w.confirmed()
    STORE.switch_out_of_stock(ATTA[0])
    assert await w.code("open_in_store", mandate_id) == "handed_off"
    [differs] = w.to("handoff_differs")
    assert differs["why"] == "out_of_stock"


# ----- store errors -----------------------------------------------------------------------------


async def _down(real, args):
    raise StoreUnavailable("store down")


async def test_a_store_error_on_open_changes_nothing(w):
    mandate_id = await w.confirmed()
    w.on_call("get_cart", replace=_down)
    assert await w.code("open_in_store", mandate_id) == "store_error"
    assert w.state(mandate_id) is State.PARENT_CONFIRMED
    assert [m["to"] for m in w.to("handoff_failed")] == ["kid"]
    assert not w.paused()


async def test_a_store_error_during_fill_goes_back_to_the_card(w):
    mandate_id = await w.warned()
    w.on_call("update_cart", replace=_down)
    assert await w.code("fill_cart", mandate_id) == "store_error"
    assert w.state(mandate_id) is State.PARENT_CONFIRMED
    assert [m["to"] for m in w.to("handoff_failed")] == ["kid"]
    assert await w.code("approve", mandate_id) == "blocked"  # the cart is not the approved one
    w.blocked(mandate_id, "cart_changed")


# ----- who may press, and when ----------------------------------------------------------------


async def test_only_the_approver_can_open_fill_or_cancel(w):
    mandate_id = await w.confirmed()
    for number in (PARENT, STRANGER):
        assert await w.code("open_in_store", mandate_id, number) == "not_found"
    assert w.state(mandate_id) is State.PARENT_CONFIRMED
    STORE.switch_add_expensive_item()
    assert await w.code("open_in_store", mandate_id) == "handoff_warned"
    writes = w.writes()
    for number in (PARENT, STRANGER):
        for action in ("fill_cart", "cancel_fill"):
            assert await w.code(action, mandate_id, number) == "not_found"
    assert w.state(mandate_id) is State.HANDOFF_WARNED and w.writes() == writes


async def test_a_repeated_message_id_counts_once(w):
    mandate_id = await w.warned()
    first = await w.press("fill_cart", mandate_id, mid="same")
    again = await w.press("fill_cart", mandate_id, mid="same")
    assert first == again == {"ok": True, "code": "handed_off"}
    assert w.events().count("handed_off") == 1
    assert len(w.to("handoff_ready")) == 1


async def test_two_fill_taps_fill_once(w):
    mandate_id = await w.warned()
    writes = w.writes()
    results = await asyncio.gather(*(w.press("fill_cart", mandate_id) for _ in range(2)))
    assert sorted(r["code"] for r in results) == ["handed_off", "not_current"]
    assert w.writes() == writes + 1


async def test_presses_on_a_handed_off_order_are_not_current(w):
    mandate_id = await w.confirmed()
    assert await w.code("open_in_store", mandate_id) == "handed_off"
    for action in ("open_in_store", "fill_cart", "cancel_fill", "approve", "reject"):
        assert await w.code(action, mandate_id) == "not_current"
    assert await w.code("stop", mandate_id, PARENT) == "not_current"
    assert w.state(mandate_id) is State.HANDED_OFF


async def test_approve_and_reject_while_warned_are_refused(w):
    mandate_id = await w.warned()
    assert await w.code("approve", mandate_id) == "not_current"
    assert await w.code("reject", mandate_id) == "not_current"
    assert w.state(mandate_id) is State.HANDOFF_WARNED


async def test_stop_while_warned_ends_it_and_fill_then_writes_nothing(w):
    mandate_id = await w.warned()
    assert await w.code("stop", mandate_id, PARENT) == "stopped"
    assert w.state(mandate_id) is State.ABORTED
    assert {m["to"] for m in w.to("stopped")} == {"kid", "parent"}
    writes = w.writes()
    assert await w.code("fill_cart", mandate_id) == "not_current"
    assert w.writes() == writes
    with w.db.tx() as conn:  # the old Fill cart / Cancel message is not sent any more
        assert _stale(conn, "handoff_warn", {"mandate_id": mandate_id}) == "state_ABORTED"


async def test_a_warning_left_too_long_expires(w):
    mandate_id = await w.warned()
    w.now[0] += timedelta(minutes=w.gate.policy.mandate_ttl_minutes + 1)
    writes = w.writes()
    assert await w.code("fill_cart", mandate_id) == "expired"
    assert w.state(mandate_id) is State.EXPIRED
    assert {m["to"] for m in w.to("expired")} == {"kid", "parent"}
    assert w.writes() == writes


async def test_an_expired_card_cannot_be_opened(w):
    mandate_id = await w.confirmed()
    w.now[0] += timedelta(minutes=w.gate.policy.mandate_ttl_minutes + 1)
    assert await w.code("open_in_store", mandate_id) == "expired"
    assert w.state(mandate_id) is State.EXPIRED


# ----- the next order never takes the handed-off cart ------------------------------------------


async def _handed_off(w) -> str:
    mandate_id = await w.confirmed()
    assert await w.code("open_in_store", mandate_id) == "handed_off"
    return mandate_id


async def test_the_next_order_waits_while_the_approver_checks_out(w):
    await _handed_off(w)
    cart, writes = dict(STORE.cart), w.writes()
    await w.search("atta")
    held = await w.prepare(item(ATTA))
    assert held["status"] == "held"
    await w.gate.sweep_queue()
    assert w.state(held["mandate_id"]) is State.HELD
    assert STORE.cart == cart and w.writes() == writes
    STORE.clear_cart()  # the approver checked out in the store app
    await w.gate.sweep_queue()
    assert w.state(held["mandate_id"]) is State.PREPARED
    assert STORE.cart == {ATTA[1]: 1}


async def test_after_the_pause_the_handed_off_cart_still_needs_the_approvers_tap(w):
    await _handed_off(w)
    cart, writes = dict(STORE.cart), w.writes()
    await w.search("atta")
    held = (await w.prepare(item(ATTA)))["mandate_id"]
    w.now[0] += timedelta(minutes=31)  # pause over, cart still there
    await w.search("atta")  # keep the item fresh for the release search
    await w.gate.sweep_queue()
    assert w.state(held) is State.WAITING_FOR_CART
    assert STORE.cart == cart and w.writes() == writes  # rule 7
    [ask] = [m for m in w.to("replace_cart") if m["mandate_id"] == held]
    assert ask["to"] == "kid"


# ----- settings and wording -------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    [
        "store-app.example/cart",
        "ftp://store-app.example/cart",
        "https://store app.example/cart",
        " https://store-app.example/cart",
        "javascript:alert(1)",
        "https://" + "a" * 200,
    ],
)
def test_an_unusable_store_app_url_stops_the_start(bad):
    settings = Settings(
        server_key="s" * 40, internal_token="t" * 40, safe_phrase=PHRASE, store_app_url=bad
    )
    with pytest.raises(StartupError, match="STORE_APP_URL"):
        check_settings(settings)


def test_an_empty_store_app_url_is_allowed():
    for url in ("", URL, "http://127.0.0.1:8004/cart"):
        settings = Settings(
            server_key="s" * 40, internal_token="t" * 40, safe_phrase=PHRASE, store_app_url=url
        )
        check_settings(settings)


def test_env_example_leaves_store_app_url_empty():
    lines = (ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
    assert "STORE_APP_URL=" in lines


def test_every_cart_problem_has_handoff_wording_in_both_languages():
    tree = ast.parse((ROOT / "src" / "ordr" / "gate" / "service.py").read_text(encoding="utf-8"))
    [fn] = [
        n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "compare_cart"
    ]
    reasons = {
        node.value.value
        for node in ast.walk(fn)
        if isinstance(node, ast.Return)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    }
    assert reasons == set(HANDOFF_WHY)
    assert all(set(by_lang) == set(LANGS) for by_lang in HANDOFF_WHY.values())


def test_a_link_message_without_a_usable_url_is_refused():
    for url in (None, "", "not a link"):
        with pytest.raises(ValueError, match="url"):
            render(
                "handoff_ready",
                Role.KID,
                {"mandate_id": "m1", "url": url},
                lang="en",
                phrase=PHRASE,
            )
