"""No frozen asker (PRD v1.5 s. 9E, W2 part C).

After Reject, Don't pay or NEEDS_REVIEW the asker is told at once. During an unreviewed
NEEDS_REVIEW a new order is held, never refused, and released by "I have checked it". The
approver's review message links to the order in the store app.
"""

import pytest
from test_actions import ActWorld
from test_service import ATTA, item

from ordr.contracts import Role, State
from ordr.gate import db as gdb
from ordr.gate.messages import render

URL = "https://demo-store.example.org"


@pytest.fixture
def w(tmp_path, monkeypatch):
    world = ActWorld(tmp_path, monkeypatch)
    yield world
    assert gdb.verify_chain(world.db.conn())
    world.db.close()


async def dont_pay(w) -> str:
    mandate_id = await w.waiting_for_payment()
    await w.code("dont_pay", mandate_id)
    return mandate_id


async def test_reject_tells_the_asker_at_once(w):
    mandate_id = await w.confirmed()
    assert await w.code("reject", mandate_id) == "rejected"
    assert [m["to"] for m in w.outbox("rejected")] == ["parent"]


async def test_dont_pay_tells_the_asker_they_can_still_order(w):
    mandate_id = await dont_pay(w)
    told = [
        m for m in w.outbox() if m["to"] == "parent" and m["kind"] in ("unpaid", "needs_review")
    ]
    assert told, "the asker hears at once"
    if w.state(mandate_id) is State.NEEDS_REVIEW:
        text = render("needs_review", Role.PARENT, told[-1], lang="en").text
        assert "You can still tell me what you need" in text
        assert "do not order" not in text


async def test_a_new_order_during_review_is_held_then_released_by_the_review_tap(w):
    mandate_id = await dont_pay(w)
    if w.state(mandate_id) is not State.NEEDS_REVIEW:
        pytest.skip("the store closed the order: UNPAID, nothing to review")
    calls = len(w.calls)
    await w.search("atta")
    held = (await w.prepare(item(ATTA)))["mandate_id"]
    assert w.state(held) is State.HELD
    assert not {"update_cart", "checkout"} & set(w.calls[calls:])  # nothing in the store cart
    [said] = [m for m in w.outbox("held") if m["mandate_id"] == held]
    text = render("held", Role.PARENT, said, lang="en").text
    assert text.startswith("I have kept your order")
    assert "ನಿಮ್ಮ ಆರ್ಡರ್ ಇಟ್ಟುಕೊಂಡಿದ್ದೇನೆ" in render("held", Role.PARENT, said, lang="kn").text
    assert await w.code("reviewed", mandate_id) == "reviewed"
    assert w.state(held) is State.PREPARED


async def test_the_review_message_links_to_the_store_order(w):
    w.actions.store_app_url = URL
    mandate_id = await dont_pay(w)
    if w.state(mandate_id) is not State.NEEDS_REVIEW:
        pytest.skip("the store closed the order: UNPAID, nothing to review")
    [kid] = [m for m in w.outbox("needs_review") if m["to"] == "kid"]
    [parent] = [m for m in w.outbox("needs_review") if m["to"] == "parent"]
    assert kid["url"] == f"{URL}/orders/{kid['order_id']}"
    assert "url" not in parent  # the asker has no store account
    shown = render("needs_review", Role.KID, kid, lang="en", phrase="blue door")
    assert kid["url"] in shown.text
    assert shown.link == ("🛒 Open in store", kid["url"])


async def test_no_store_app_means_no_link(w):
    w.actions.store_app_url = ""
    mandate_id = await dont_pay(w)
    if w.state(mandate_id) is not State.NEEDS_REVIEW:
        pytest.skip("the store closed the order: UNPAID, nothing to review")
    [kid] = [m for m in w.outbox("needs_review") if m["to"] == "kid"]
    assert "url" not in kid
    assert render("needs_review", Role.KID, kid, lang="en", phrase="blue door").link is None
