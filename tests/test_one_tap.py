"""One tap (PRD v1.5 s. 11): the approver's own AI orders.

The approver connects their own AI with the same agent key rules as an asker. Its order skips
the asker step: one card to the approver, and their Approve tap moves PREPARED to
PARENT_CONFIRMED to APPROVED in one transaction, with both audit rows. Everything after that,
and every two-person order, is unchanged.
"""

import json

import pytest
from fastmcp import Client
from test_actions import ActWorld
from test_service import ATTA, KID, MILK, PARENT, STRANGER, item

from ordr.contracts import Action, PromptKind, Role, State
from ordr.gate import actions as actions_module
from ordr.gate import agent as agent_mod
from ordr.gate import db as gdb
from ordr.gate.app import _stale
from ordr.gate.messages import LANGS, render
from ordr.gate.service import AccessDenied, caller_for
from ordr.store.server import STORE

PHRASE = "blue mango"
FIVE = {"search_products", "prepare_order", "get_order_status", "abort_order", "get_audit_log"}


class OneTapWorld(ActWorld):
    """ActWorld plus the approver's own agent key."""

    def __init__(self, tmp_path, monkeypatch) -> None:
        super().__init__(tmp_path, monkeypatch)
        with self.db.tx() as conn:
            self.approver_id = gdb.member_for_number(conn, KID)["member_id"]
            self.key = gdb.create_agent_key(conn, self.approver_id)
        self.own = self.gate.authenticate_key(self.key)

    async def own_prepared(self) -> str:
        await self.search("atta", "milk", caller=self.own)
        out = await self.gate.prepare_order(self.own, [item(ATTA), item(MILK)])
        assert out["status"] == "prepared" and out["one_tap"] is True
        return out["mandate_id"]

    def rows(self, mandate_id: str) -> list[tuple[str, str, dict]]:
        """(kind, to_role, payload) of every outbox row about this mandate, in order."""
        return [(m["kind"], m["to"], m) for m in self.outbox() if m.get("mandate_id") == mandate_id]

    def to_parent(self) -> list[dict]:
        return [m for m in self.outbox() if m["to"] == "parent"]

    def audit(self, mandate_id: str) -> list[tuple[str, dict]]:
        rows = self.db.conn().execute(
            "SELECT event, data_json FROM audit_log WHERE mandate_id = ? ORDER BY seq",
            (mandate_id,),
        )
        return [(r["event"], json.loads(r["data_json"])) for r in rows]


@pytest.fixture
def w(tmp_path, monkeypatch):
    world = OneTapWorld(tmp_path, monkeypatch)
    yield world
    committed = world.events().count("committing")
    assert world.attempts <= committed
    assert gdb.verify_chain(world.db.conn())
    world.db.close()


def newest_agent_prompt(db, number):
    member = gdb.member_for_number(db.conn(), number)
    return (
        db.conn()
        .execute(
            "SELECT * FROM prompts WHERE member_id = ? AND kind = ? ORDER BY rowid DESC LIMIT 1",
            (member["member_id"], PromptKind.AGENT.value),
        )
        .fetchone()
    )


# ----- keys ----------------------------------------------------------------------------------


async def test_the_approver_connects_and_disconnects_their_own_ai(w):
    with w.db.tx() as conn:  # start from no key
        gdb.revoke_agent_key(conn, w.approver_id)
    assert w.actions.ask(KID, "agent_on")["code"] == "asked"
    ask = [m for m in w.outbox("agent_ask") if m["to"] == "kid"][-1]
    shown = render("agent_ask", Role.KID, ask, lang="en", phrase=PHRASE)
    assert "only your own tap approves it" in shown.text and PHRASE in shown.text
    prompt = newest_agent_prompt(w.db, KID)
    answer = await w.actions.act(KID, "k1", Action.NEW_KEY.value, prompt["prompt_id"])
    assert answer["code"] == "key_made"
    key = next(word for word in answer["show_once"].split() if word.startswith("ordr_"))
    member = gdb.member_for_key(w.db.conn(), key)
    assert member["member_id"] == w.approver_id
    assert w.gate.authenticate_key(key).role is Role.KID
    assert w.outbox("agent_connected") == []  # never told about their own key
    # Only the hash is kept, and a second key ends the first.
    assert key not in str([list(r) for r in w.db.conn().execute("SELECT * FROM agent_keys")])
    assert w.actions.ask(KID, "agent_off")["code"] == "asked"
    prompt = newest_agent_prompt(w.db, KID)
    assert (await w.actions.act(KID, "k2", Action.END_KEY.value, prompt["prompt_id"]))[
        "code"
    ] == "key_ended"
    assert gdb.member_for_key(w.db.conn(), key) is None
    assert w.outbox("agent_disconnected") == []


def test_the_approvers_number_still_never_reaches_the_tools(w):
    """By number (the bot's path) the approver is refused: their words never go to the model."""
    with pytest.raises(Exception, match="not_found"):
        w.gate.authenticate("t" * 40, KID)
    member = gdb.member_for_number(w.db.conn(), KID)
    with pytest.raises(AccessDenied):
        caller_for(member)
    assert caller_for(member, via="agent").member_id == w.approver_id


# ----- one card ------------------------------------------------------------------------------


async def test_one_card_to_the_approver_and_nothing_to_the_asker(w):
    mandate_id = await w.own_prepared()
    assert w.state(mandate_id) is State.PREPARED
    [(kind, to, card)] = w.rows(mandate_id)
    assert (kind, to) == ("kid_card", "kid")
    assert card["self"] is True and card["buttons"] == ["approve", "reject"]
    assert (card["total_paise"], card["max_total_paise"]) == (34500, 37500)
    assert w.outbox("readback") == [] and w.to_parent() == []
    for lang in LANGS:
        shown = render("kid_card", Role.KID, card, lang=lang, phrase=PHRASE)
        assert [a for a, _ in shown.buttons] == [Action.APPROVE, Action.REJECT]
        assert PHRASE in shown.text and "Rs 375" in shown.text.replace("ರೂ", "Rs")
    assert render("kid_card", Role.KID, card, lang="en", phrase=PHRASE).text.startswith(
        "🤖 Your AI made this list. Please check it:"
    )
    # The outbox sends it now, while the order is PREPARED.
    assert _stale(w.db.conn(), "kid_card", card) is None


async def test_the_card_has_open_in_store_when_the_store_app_is_set(w):
    w.actions.store_app_url = "https://store.example/cart"
    mandate_id = await w.own_prepared()
    [(_, _, card)] = w.rows(mandate_id)
    assert card["buttons"] == ["approve", "open_in_store", "reject"]
    for lang in LANGS:
        render("kid_card", Role.KID, card, lang=lang, phrase="w" * 40)


async def test_open_in_store_confirms_first_then_hands_off(w):
    w.actions.store_app_url = "https://store.example/cart"
    mandate_id = await w.own_prepared()
    assert await w.code("open_in_store", mandate_id) == "handed_off"
    assert w.state(mandate_id) is State.HANDED_OFF
    events = [e for e, _ in w.audit(mandate_id)]
    assert events[-2:] == ["parent_confirmed", "handed_off"]
    assert "items_remembered" not in events  # memory is saved at delivery (PRD v1.5 s. 9D)
    assert w.to_parent() == [] and w.attempts == 0


# ----- Approve: both moves in one transaction ------------------------------------------------


async def test_approve_moves_through_both_states_in_one_step_then_pays(w):
    mandate_id = await w.own_prepared()
    assert await w.code("approve", mandate_id) == "placed"
    audit = w.audit(mandate_id)
    events = [e for e, _ in audit]
    assert events[: events.index("committing") + 1] == [
        "mandate_created",
        "store_cart_filled",
        "prepared",
        "parent_confirmed",
        "approved",
        "committing",
    ]
    confirmed = dict(audit)["parent_confirmed"]
    assert confirmed["from"] == "PREPARED" and confirmed["to"] == "PARENT_CONFIRMED"
    assert confirmed["by"] == w.approver_id and confirmed["one_tap"] is True
    approved = dict(audit)["approved"]
    assert (approved["from"], approved["to"]) == ("PARENT_CONFIRMED", "APPROVED")
    assert approved["by"] == w.approver_id
    assert w.attempts == len(w.placed) == 1
    assert await w.code("pay", mandate_id) == "paid"
    # Every message went to the approver once, in the approver role. None to an asker.
    kinds = [(k, to) for k, to, _ in w.rows(mandate_id)]
    assert kinds == [("kid_card", "kid"), ("payment", "kid"), ("receipt", "kid")]
    assert w.to_parent() == []


async def test_both_moves_roll_back_together(w, monkeypatch):
    mandate_id = await w.own_prepared()

    def broken(*args, **kwargs):
        raise RuntimeError("signing failed")

    monkeypatch.setattr(actions_module, "sign_approval", broken)
    assert await w.code("approve", mandate_id) == "error"
    assert w.state(mandate_id) is State.PREPARED
    assert "parent_confirmed" not in [e for e, _ in w.audit(mandate_id)]
    assert w.attempts == 0


async def test_the_final_check_still_blocks_a_changed_cart(w):
    mandate_id = await w.own_prepared()
    STORE.switch_add_expensive_item()
    assert await w.code("approve", mandate_id) == "blocked"
    assert w.state(mandate_id) is State.BLOCKED
    assert (w.attempts, w.placed, STORE.orders) == (0, [], [])
    assert w.outbox("payment") == []
    blocked = [(to, m["self"]) for k, to, m in w.rows(mandate_id) if k == "blocked"]
    assert blocked == [("kid", True)]  # once, not twice


# ----- rule 6: right number, current mandate ------------------------------------------------


async def test_a_press_from_another_number_or_an_old_mandate_is_refused(w):
    old = await w.own_prepared()
    assert await w.code("approve", old, PARENT) == "not_found"  # the asker
    assert await w.code("approve", old, STRANGER) == "not_found"
    assert await w.code("confirm", old, KID) == "not_found"  # Confirm is never the approver's
    assert await w.code("confirm", old, PARENT) == "not_found"  # not the asker's order
    new = await w.own_prepared()  # replaces the approver's own draft
    assert w.state(old) is State.ABORTED
    assert await w.code("approve", old) == "not_current"
    assert w.state(new) is State.PREPARED and w.attempts == 0
    assert await w.code("approve", new) == "placed"


async def test_reject_ends_it_without_a_confirm(w):
    mandate_id = await w.own_prepared()
    assert await w.code("reject", mandate_id) == "rejected"
    assert w.state(mandate_id) is State.ABORTED
    events = [e for e, _ in w.audit(mandate_id)]
    assert events[-2:] == ["rejected", "store_cart_cleared"] and "parent_confirmed" not in events
    assert w.to_parent() == [] and w.attempts == 0


async def test_an_askers_order_still_needs_confirm_then_approve(w):
    mandate_id = await w.prepared()  # the asker's order (by number)
    [readback] = w.outbox("readback")
    assert readback["to"] == "parent" and "self" not in readback
    assert await w.code("approve", mandate_id) == "not_current"  # no skipping the asker
    assert await w.code("reject", mandate_id) == "not_current"
    assert await w.code("stop", mandate_id) == "not_found"  # Stop is the asker's
    assert w.state(mandate_id) is State.PREPARED
    assert await w.code("confirm", mandate_id, PARENT) == "confirmed"
    assert await w.code("approve", mandate_id) == "placed"


async def test_a_normal_orders_messages_are_unchanged(w):
    """Two people: exactly the messages as before one tap, none marked self."""
    mandate_id = await w.confirmed()
    assert await w.code("approve", mandate_id) == "placed"
    assert await w.code("pay", mandate_id) == "paid"
    assert [(k, to) for k, to, _ in w.rows(mandate_id)] == [
        ("readback", "parent"),
        ("kid_card", "kid"),
        ("sent_to_kid", "parent"),
        ("payment", "kid"),
        ("receipt", "kid"),
        ("receipt", "parent"),
    ]
    assert all("self" not in m for _, _, m in w.rows(mandate_id))
    # Blocked and stopped still go to both people.
    blocked = await w.confirmed()
    STORE.switch_add_expensive_item()
    assert await w.code("approve", blocked) == "blocked"
    assert sorted(to for k, to, _ in w.rows(blocked) if k == "blocked") == ["kid", "parent"]


async def test_a_normal_stop_still_tells_both(w):
    mandate_id = await w.confirmed()
    assert await w.code("stop", mandate_id, PARENT) == "stopped"
    assert [to for k, to, _ in w.rows(mandate_id) if k == "stopped"] == ["parent", "kid"]


# ----- the queue ---------------------------------------------------------------------------


async def test_a_held_self_order_has_stop_for_the_approver_only(w):
    askers = await w.prepared()  # the asker's order has the account
    await w.search("atta", caller=w.own)
    out = await w.gate.prepare_order(w.own, [item(ATTA)])
    assert out["status"] == "held"
    own = out["mandate_id"]
    [(kind, to, held)] = w.rows(own)
    assert (kind, to, held["self"]) == ("held", "kid", True)
    for lang in LANGS:
        shown = render("held", Role.KID, held, lang=lang, phrase=PHRASE)
        assert [a for a, _ in shown.buttons] == [Action.STOP] and PHRASE not in shown.text
    assert await w.code("stop", own, PARENT) == "not_found"  # not the asker's order
    assert await w.code("stop", own, STRANGER) == "not_found"
    assert await w.code("stop", askers) == "not_found"  # the approver cannot Stop others
    assert await w.code("stop", own) == "stopped"
    assert w.state(own) is State.ABORTED
    stopped = [(k, to) for k, to, _ in w.rows(own) if k == "stopped"]
    assert stopped == [("stopped", "kid")]
    assert w.state(askers) is State.PREPARED


async def test_stop_does_not_count_on_a_self_order_once_it_has_its_card(w):
    mandate_id = await w.own_prepared()
    assert await w.code("stop", mandate_id) == "not_current"
    assert w.state(mandate_id) is State.PREPARED


async def test_the_approvers_own_order_holds_the_account_like_any_other(w):
    own = await w.own_prepared()
    await w.search("atta", "milk")
    out = await w.prepare(item(ATTA), item(MILK))
    assert out["status"] == "held"
    assert await w.code("approve", own) == "placed"


async def test_a_full_store_cart_asks_the_approver_once_in_their_own_words(w):
    STORE.switch_preload_cart()
    await w.search("atta", caller=w.own)
    out = await w.gate.prepare_order(w.own, [item(ATTA)])
    assert out["status"] == "waiting_for_kid"
    rows = w.rows(out["mandate_id"])
    assert [(k, to) for k, to, _ in rows] == [("replace_cart", "kid")]  # no "waiting" notice
    for lang in LANGS:
        text = render("replace_cart", Role.KID, rows[0][2], lang=lang, phrase=PHRASE).text
        assert "Approver" not in text
    assert render("replace_cart", Role.KID, rows[0][2], lang="en", phrase=PHRASE).text.startswith(
        "Your AI made a list"
    )


# ----- the agent endpoint has no way to approve ---------------------------------------------


async def test_the_agent_has_the_five_tools_and_no_way_to_approve(w):
    async with Client(agent_mod.agent_mcp) as client:
        tools = await client.list_tools()
    assert {t.name for t in tools} == FIVE
    for tool in tools:
        schema = getattr(tool, "input_schema", None) or tool.model_dump().get("inputSchema")
        names = set((schema or {}).get("properties", {}))
        assert not names & {"approve", "confirm", "pay", "approval", "address_id", "total"}
    mandate_id = await w.own_prepared()
    status = await w.gate.get_order_status(w.own, mandate_id)
    assert status["state"] == "PREPARED"
    shaped = agent_mod._shape(
        "prepare_order", {"mandate_id": mandate_id, "status": "prepared", "one_tap": True}
    )
    assert shaped["bought"] is False and "approver" in shaped["next"]
    assert w.attempts == 0 and w.state(mandate_id) is State.PREPARED
    assert (await w.gate.abort_order(w.own, mandate_id))["state"] == "ABORTED"
    assert [(k, to) for k, to, _ in w.rows(mandate_id)] == [
        ("kid_card", "kid"),
        ("stopped", "kid"),
    ]
