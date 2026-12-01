"""Row 5: item memory per asker (PRD v1.5 s. 7, v1.4.2 s. 6A).

Saved after delivery, on the asker's All OK (PRD v1.5 s. 9D; not on Confirm), kept per asker,
marked in a fresh search only when in stock, always shown in the read-back, cleared by the
asker's Forget tap or their removal. Memory never adds an item ID to an order: rule 5 still
needs a search in the last 15 minutes.
"""

import json
from datetime import timedelta

import pytest
from bot_fakes import FakeAnthropic, FakeTools, response, text_block, tool_use
from test_arrival import all_ok
from test_queue import COOK, QueueWorld
from test_service import ATTA, KID, MILK, PARENT

from ordr.bot.llm import SYSTEM, Llm
from ordr.bot.mcp_tools import ToolResult
from ordr.contracts import Role, State
from ordr.gate import db as gdb
from ordr.gate import messages
from ordr.gate.service import GateError
from ordr.store.server import STORE

GREEN = ("sku_greenmeadow_fc_1l", "spin_greenmeadow_fc_1l")


def said(ids: tuple[str, str], heard: str, qty: int = 1) -> dict:
    return {"sku_id": ids[0], "spin_id": ids[1], "qty": qty, "heard_as": heard}


@pytest.fixture
def w(tmp_path, monkeypatch):
    world = QueueWorld(tmp_path, monkeypatch)
    yield world
    world.db.close()


def memory(w, member_id: str) -> dict[str, tuple]:
    rows = w.db.conn().execute(
        "SELECT phrase, sku_id, name, pack, qty FROM item_memory WHERE member_id = ?",
        (member_id,),
    )
    return {r["phrase"]: (r["sku_id"], r["name"], r["pack"], r["qty"]) for r in rows}


async def order(w, caller, *items: dict) -> str:
    out = await w.order(caller, *items)
    assert out["status"] == "prepared"
    return out["mandate_id"]


async def arrived(w, caller, number: str, *items: dict) -> str:
    """An order confirmed, approved, paid, delivered, and the asker's All OK: memory is saved
    then (PRD v1.5 s. 9D). The account is free again afterwards."""
    mandate_id = await order(w, caller, *items)
    assert await w.code("confirm", mandate_id, number) == "confirmed"
    assert await w.code("approve", mandate_id) == "placed"
    assert await w.code("pay", mandate_id) == "paid"
    await all_ok(w, mandate_id, number)
    return mandate_id


async def remembered_milk(w) -> None:
    """Amma's 2 Nandini milk as "Haalu" and atta arrive, and she taps All OK."""
    await arrived(w, w.amma, PARENT, said(MILK, "  Haalu ", 2), said(ATTA, "atta"))


def usual_flags(out: dict) -> dict[str, bool]:
    return {p["sku_id"]: p["usual"] for p in out["products"]}


def last_readback(w) -> dict:
    return w.outbox("readback")[-1]


# ----- saving ------------------------------------------------------------------------------


async def test_all_ok_saves_the_askers_items_from_the_sealed_quote(w):
    assert memory(w, w.amma.member_id) == {}
    await arrived(w, w.amma, PARENT, said(MILK, " Haalu  beku ", 2), said(ATTA, "atta; hittu"))
    saved = memory(w, w.amma.member_id)
    assert set(saved) == {"haalu beku", "atta", "hittu"}  # one row per phrase, cleaned
    assert saved["haalu beku"] == (MILK[0], "Nandini Toned Milk", "1 L", 2)
    assert saved["atta"] == saved["hittu"]
    assert saved["atta"][0] == ATTA[0] and saved["atta"][3] == 1
    assert "items_remembered" in w.events()


async def test_nothing_is_saved_before_confirm_or_on_stop_or_expiry(w):
    mandate_id = await order(w, w.amma, said(MILK, "haalu"), said(ATTA, "atta"))
    assert memory(w, w.amma.member_id) == {}
    assert await w.code("stop", mandate_id, PARENT) == "stopped"
    assert memory(w, w.amma.member_id) == {}
    mandate_id = await order(w, w.amma, said(MILK, "haalu"), said(ATTA, "atta"))
    w.now[0] += timedelta(hours=2)
    assert await w.code("confirm", mandate_id, PARENT) == "expired"
    assert memory(w, w.amma.member_id) == {}
    assert "items_remembered" not in w.events()


async def test_a_newer_order_of_the_same_words_replaces_the_old_choice(w):
    await remembered_milk(w)
    await arrived(w, w.amma, PARENT, said(GREEN, "haalu"), said(ATTA, "atta"))
    assert memory(w, w.amma.member_id)["haalu"][0] == GREEN[0]


# ----- the search mark -------------------------------------------------------------------------


async def test_the_mark_is_per_asker_never_the_household(w):
    await remembered_milk(w)
    cook = w.asker(COOK, "Cook")
    mine = await w.gate.search_products(w.amma, "milk")
    theirs = await w.gate.search_products(cook, "milk")
    assert usual_flags(mine)[MILK[0]] is True and sum(usual_flags(mine).values()) == 1
    assert next(p for p in mine["products"] if p["sku_id"] == MILK[0])["usual_qty"] == 2
    assert not any(usual_flags(theirs).values())
    assert all("usual_qty" not in p for p in theirs["products"])


async def test_no_mark_when_the_usual_item_is_out_of_stock(w):
    await remembered_milk(w)
    STORE.switch_out_of_stock(MILK[0])
    out = await w.gate.search_products(w.amma, "milk")
    assert not any(usual_flags(out).values())


async def test_two_remembered_products_for_one_item_are_both_marked(w):
    """The gate marks both. Choosing between them is the asker's question, not the model's."""
    await remembered_milk(w)
    await arrived(w, w.amma, PARENT, said(GREEN, "full cream"), said(ATTA, "atta"))
    out = await w.gate.search_products(w.amma, "milk")
    assert usual_flags(out)[MILK[0]] is True and usual_flags(out)[GREEN[0]] is True


async def test_memory_alone_never_lets_an_item_into_an_order(w):
    """Rule 5: a remembered ID still needs a search for this household in the last 15 min."""
    await remembered_milk(w)
    w.now[0] += timedelta(minutes=16)
    with pytest.raises(GateError) as err:
        await w.gate.prepare_order(w.amma, [said(MILK, "haalu", 2)])
    assert err.value.code == "item_not_from_search"


# ----- the read-back ---------------------------------------------------------------------------


async def test_the_read_back_marks_remembered_lines_and_only_those(w):
    first = await order(w, w.amma, said(MILK, "haalu"), said(ATTA, "atta"))
    assert not any(line["usual"] for line in last_readback(w)["lines"])
    assert await w.code("stop", first, PARENT) == "stopped"
    await remembered_milk(w)  # Nandini milk and atta
    await order(w, w.amma, said(MILK, "haalu", 2), said(GREEN, "full cream"), said(ATTA, "atta"))
    lines = {line["name"]: line["usual"] for line in last_readback(w)["lines"]}
    assert lines["Nandini Toned Milk"] is True
    assert lines["Greenmeadow Full Cream Milk"] is False
    assert sum(lines.values()) == 2
    payload = last_readback(w)
    english = messages.render("readback", Role.PARENT, payload, lang="en").text
    kannada = messages.render("readback", Role.PARENT, payload, lang="kn").text
    assert english.count("(usual)") == 2 and kannada.count("(ಎಂದಿನದು)") == 2
    assert "Greenmeadow" in english
    nandini = next(line for line in english.splitlines() if "Nandini" in line)
    assert nandini.endswith("(usual)")


async def test_a_released_held_order_also_shows_the_mark(w):
    await remembered_milk(w)
    cook = w.asker(COOK, "Cook")
    cooks = await order(w, cook, said(ATTA, "atta"))
    held = await w.order(w.amma, said(MILK, "haalu", 2), said(ATTA, "atta"))
    assert held["status"] == "held"
    assert await w.code("stop", cooks, COOK) == "stopped"
    assert w.state(held["mandate_id"]) is State.PREPARED
    [readback] = [m for m in w.outbox("readback") if m["mandate_id"] == held["mandate_id"]]
    assert all(line["usual"] for line in readback["lines"])


def test_every_card_still_fits_with_every_line_marked():
    lines = [
        {"name": "w" * 60, "pack": "1 kg", "qty": 1, "unit_price_paise": 100, "usual": True}
        for _ in range(6)
    ]
    messages.check_fits(lines, {}, 600, 3600, "Flat 1, Road 2, Bengaluru 560054")


# ----- forget ----------------------------------------------------------------------------------


def asked_forget(w, number: str = PARENT) -> dict:
    assert w.actions.ask(number, "forget") == {"ok": True, "code": "asked"}
    return w.outbox()[-1]


async def test_forget_only_asks_and_the_askers_tap_clears_their_memory_only(w):
    await remembered_milk(w)
    cook = w.asker(COOK, "Cook")
    await arrived(w, cook, COOK, said(ATTA, "atta"))
    ask = asked_forget(w)
    assert ask["kind"] == "forget_ask" and ask["n"] == 2 and ask["to"] == "parent"
    assert len(memory(w, w.amma.member_id)) == 2  # the word changed nothing
    assert (await w.press("forget", ask["prompt_id"], PARENT))["code"] == "forgotten"
    assert memory(w, w.amma.member_id) == {}
    assert len(memory(w, cook.member_id)) == 1  # the cook's memory is untouched
    assert w.outbox()[-1]["kind"] == "forgotten"
    assert "items_forgotten" in w.events()
    out = await w.gate.search_products(w.amma, "milk")
    assert not any(usual_flags(out).values())


async def test_keep_changes_nothing(w):
    await remembered_milk(w)
    ask = asked_forget(w)
    assert (await w.press("keep", ask["prompt_id"], PARENT))["code"] == "kept"
    assert len(memory(w, w.amma.member_id)) == 2


async def test_a_forget_tap_counts_once_from_its_own_asker_on_the_newest_prompt(w):
    await remembered_milk(w)
    w.asker(COOK, "Cook")
    old = asked_forget(w)["prompt_id"]
    new = asked_forget(w)["prompt_id"]
    assert (await w.press("forget", old, PARENT))["code"] == "not_current"
    assert (await w.press("forget", new, COOK))["code"] == "not_found"
    assert (await w.press("forget", new, KID))["code"] == "not_found"
    assert len(memory(w, w.amma.member_id)) == 2
    assert (await w.press("forget", new, PARENT))["code"] == "forgotten"
    assert (await w.press("forget", new, PARENT))["code"] == "not_current"


async def test_forget_with_nothing_saved_and_from_the_approver(w):
    assert w.actions.ask(PARENT, "forget") == {"ok": True, "code": "asked"}
    assert w.outbox()[-1]["kind"] == "forget_none"
    assert w.actions.ask(KID, "forget") == {"ok": False, "code": "not_found"}
    assert w.outbox("forget_ask") == []
    with w.db.tx() as conn:  # no prompt can be made for the approver either
        rows = conn.execute("SELECT COUNT(*) FROM prompts WHERE kind = 'forget'").fetchone()[0]
    assert rows == 0


def test_forget_messages_render_in_both_languages_with_fitting_buttons():
    for lang in messages.LANGS:
        out = messages.render("forget_ask", Role.PARENT, {"prompt_id": "p1", "n": 3}, lang=lang)
        assert "3" in out.text and len(out.buttons) == 2
        for kind in ("forget_none", "forgotten", "kept"):
            assert messages.render(kind, Role.PARENT, {}, lang=lang).text
    with pytest.raises(messages.MissingTemplate):
        messages.render("forget_ask", Role.KID, {"prompt_id": "p1", "n": 3}, lang="en", phrase="x")


async def test_removing_an_asker_deletes_their_memory(w):
    await remembered_milk(w)
    with w.db.tx() as conn:
        assert gdb.remove_member(conn, w.amma.member_id)
    assert memory(w, w.amma.member_id) == {}


# ----- the model: two usual products means a question ----------------------------------------


def test_the_prompt_says_two_usual_products_mean_ask():
    assert "usual: true" in SYSTEM
    assert "If two or more results that fit the same item are marked usual, do not pick one" in (
        SYSTEM
    )
    assert "household_default" not in SYSTEM


async def test_two_usual_milks_reach_the_model_and_its_question_reaches_the_asker():
    """A fake model cannot prove a real one obeys. This checks the plumbing: both marks reach
    the model as the gate wrote them, and a question ends the turn with no prepare_order."""
    both = ToolResult(
        True,
        data={
            "products": [
                {"sku_id": MILK[0], "spin_id": MILK[1], "name": "Nandini", "usual": True},
                {"sku_id": GREEN[0], "spin_id": GREEN[1], "name": "Greenmeadow", "usual": True},
            ]
        },
    )
    tools = FakeTools({"search_products": both})
    client = FakeAnthropic(
        [
            response([tool_use("a", "search_products", {"query": "milk"})], "tool_use"),
            response([text_block("Nandini or Greenmeadow milk?")], "end_turn"),
        ]
    )
    llm = Llm(client=client, model="claude-opus-5-5", tools_for=lambda n: tools, lang="en")
    assert await llm.reply(PARENT, "haalu") == "Nandini or Greenmeadow milk?"
    assert [name for name, _ in tools.calls] == ["search_products"]
    sent = json.dumps(client.requests[1]["messages"], default=str)
    assert sent.count('\\"usual\\": true') == 2


# ----- the bot: the word "forget" ------------------------------------------------------------


def test_forget_words_are_ask_words():
    from ordr.bot import texts

    assert texts.ask_kind(" Forget. ") == "forget"
    assert texts.ask_kind("ಮರೆತುಬಿಡಿ") == "forget"
    assert texts.ask_kind("forget my milk") is None
