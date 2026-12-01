"""Row 7: reorder, "same as last time" (PRD v1.5 s. 7).

The gate takes this asker's newest PAID order and searches each item again (rule 5, never a
swap). The whole message was the phrase and every item is back: the normal prepare_order, so
the queue, rule 7, caps, the read-back and Confirm are unchanged. Otherwise nothing is ordered
and the model gets the found and missing items as a note, with the asker's full text.
"""

import json
from datetime import timedelta

import pytest
from bot_fakes import (
    KID as BOT_KID,
)
from bot_fakes import (
    PARENT as BOT_PARENT,
)
from bot_fakes import (
    FakeAnthropic,
    FakeChannel,
    FakeGate,
    FakeReplier,
    FakeTools,
    FakeTranscriber,
    ForbiddenReplier,
    response,
    text_block,
    tool_use,
)
from test_arrival import all_ok
from test_queue import COOK, EGGS, QueueWorld
from test_service import ATTA, KID, MILK, PARENT, SUGAR, TEA

from ordr.bot import texts
from ordr.bot.llm import NOTE_HEAD, SYSTEM, Llm, reorder_note
from ordr.bot.mcp_tools import ToolResult
from ordr.bot.pipeline import Pipeline
from ordr.bot.seen import SeenStore
from ordr.contracts import Incoming, Role, State
from ordr.gate import messages
from ordr.gate.service import GateError
from ordr.store.server import STORE

DAY = timedelta(days=1)


def said(ids: tuple[str, str], heard: str, qty: int = 1) -> dict:
    return {"sku_id": ids[0], "spin_id": ids[1], "qty": qty, "heard_as": heard}


@pytest.fixture
def w(tmp_path, monkeypatch):
    world = QueueWorld(tmp_path, monkeypatch)
    yield world
    world.db.close()


@pytest.fixture
def seen(tmp_path):
    store = SeenStore(tmp_path / "bot.db")
    yield store
    store.close()


async def paid(w, caller, number, *items, queries=("atta", "milk")) -> str:
    """An order all the way to PAID. The account is free again afterwards."""
    out = await w.order(caller, *items, queries=queries)
    mandate_id = out["mandate_id"]
    assert await w.code("confirm", mandate_id, number) == "confirmed"
    assert await w.code("approve", mandate_id) == "placed"
    assert await w.code("pay", mandate_id) == "paid"
    return mandate_id


def request(w, mandate_id: str) -> list[tuple[str, str, int]]:
    items = json.loads(w.row(mandate_id)["request_json"])["items"]
    return sorted((i["sku_id"], i["spin_id"], i["qty"]) for i in items)


def mandate_count(w) -> int:
    return w.db.conn().execute("SELECT COUNT(*) FROM mandates").fetchone()[0]


# ----- the gate ------------------------------------------------------------------------------


async def test_exact_reorder_with_every_item_back_is_the_normal_read_back(w):
    first = await paid(w, w.amma, PARENT, said(ATTA, "atta"), said(MILK, "haalu", 2))
    await all_ok(w, first)  # item memory is saved on All OK (PRD v1.5 s. 9D)
    w.now[0] += DAY  # the old search results are long stale: only a fresh search can count
    out = await w.gate.reorder(w.amma, prepare=True)
    assert out["status"] == "prepared"
    new = out["mandate_id"]
    assert new != first and w.state(new) is State.PREPARED
    assert request(w, new) == request(w, first)  # same items, same quantities
    assert w.row(new)["asker_id"] == w.amma.member_id
    assert STORE.cart == {ATTA[1]: 1, MILK[1]: 2}
    # The normal read-back, by code, with the remembered items marked usual.
    [readback] = [m for m in w.outbox("readback") if m["mandate_id"] == new]
    assert all(line["usual"] for line in readback["lines"])
    assert "reorder_searched" in w.events()
    # Still only Confirm makes it go further: nothing was approved or placed.
    assert w.attempts == 1  # the first order's checkout only


async def test_a_reorder_soon_after_still_gets_the_duplicate_warning(w):
    await paid(w, w.amma, PARENT, said(ATTA, "atta"))
    w.now[0] += timedelta(minutes=30)
    out = await w.gate.reorder(w.amma, prepare=True)
    assert w.row(out["mandate_id"])["is_duplicate"] == 1


async def test_no_paid_order_means_nothing_happens_and_the_asker_is_told(w):
    first = (await w.order(w.amma, said(ATTA, "atta")))["mandate_id"]
    assert await w.code("confirm", first, PARENT) == "confirmed"
    assert await w.code("reject", first) == "rejected"  # rejected is not paid
    before, writes = mandate_count(w), w.store_writes()
    assert await w.gate.reorder(w.amma, prepare=True) == {"status": "none"}
    assert mandate_count(w) == before and w.store_writes() == writes
    assert await w.actions.reorder(PARENT, prepare=True) == {"ok": True, "code": "none"}
    rows = w.db.conn().execute("SELECT member_id FROM outbox WHERE kind = 'reorder_none'")
    assert [r["member_id"] for r in rows] == [w.amma.member_id]


async def test_the_newest_paid_order_is_used_and_nothing_else(w):
    await paid(w, w.amma, PARENT, said(ATTA, "atta"))
    w.now[0] += DAY
    second = await paid(w, w.amma, PARENT, said(ATTA, "atta", 2), said(MILK, "haalu", 3))
    w.now[0] += DAY
    rejected = (
        await w.order(w.amma, said(ATTA, "atta"), said(EGGS, "eggs"), queries=("atta", "eggs"))
    )["mandate_id"]
    assert await w.code("confirm", rejected, PARENT) == "confirmed"
    assert await w.code("reject", rejected) == "rejected"
    w.now[0] += DAY
    out = await w.gate.reorder(w.amma, prepare=True)
    assert request(w, out["mandate_id"]) == request(w, second)


async def test_another_askers_paid_order_is_never_used(w):
    cook = w.asker(COOK, "Cook")
    await paid(w, cook, COOK, said(ATTA, "atta"))
    w.now[0] += DAY
    assert await w.gate.reorder(w.amma, prepare=True) == {"status": "none"}
    assert (await w.gate.reorder(cook, prepare=True))["status"] == "prepared"


async def test_an_out_of_stock_item_means_no_order_and_it_is_listed_missing(w):
    await paid(w, w.amma, PARENT, said(ATTA, "atta"), said(MILK, "haalu", 2))
    w.now[0] += DAY
    STORE.switch_out_of_stock(MILK[0])
    before, writes = mandate_count(w), w.store_writes()
    out = await w.gate.reorder(w.amma, prepare=True)
    assert out["status"] == "ask"
    assert [(i["sku_id"], i["spin_id"], i["qty"]) for i in out["items"]] == [(*ATTA, 1)]
    assert out["items"][0]["name"] and out["items"][0]["heard_as"] == "atta"
    [gone] = out["missing"]
    assert gone["why"] == "out_of_stock" and gone["qty"] == 2 and gone["heard_as"] == "haalu"
    assert "Nandini" in gone["name"]
    assert "sku_id" not in gone and "spin_id" not in gone  # cannot be ordered as it is
    assert mandate_count(w) == before and w.store_writes() == writes


async def test_a_changed_variant_is_never_used_in_its_place(w):
    await paid(w, w.amma, PARENT, said(ATTA, "atta"), said(MILK, "haalu"))
    w.now[0] += DAY
    for product in STORE.products:  # the store gives the same product a new variant id
        for variation in product["variations"]:
            if variation["sku_id"] == MILK[0]:
                variation["spin_id"] = "spin_nandini_toned_1l_v2"
    out = await w.gate.reorder(w.amma, prepare=True)
    assert out["status"] == "ask"
    assert [m["why"] for m in out["missing"]] == ["changed"]
    assert all("v2" not in json.dumps(i) for i in out["items"])


async def test_with_other_words_nothing_is_ordered_even_if_all_is_back(w):
    await paid(w, w.amma, PARENT, said(ATTA, "atta"), said(MILK, "haalu"))
    w.now[0] += DAY
    before, writes = mandate_count(w), w.store_writes()
    out = await w.gate.reorder(w.amma, prepare=False)
    assert out["status"] == "ask" and out["missing"] == []
    assert sorted(i["sku_id"] for i in out["items"]) == sorted([ATTA[0], MILK[0]])
    assert mandate_count(w) == before and w.store_writes() == writes


async def test_the_found_items_pass_rule_5_when_the_model_orders_them(w):
    await paid(w, w.amma, PARENT, said(ATTA, "atta"), said(MILK, "haalu"))
    w.now[0] += DAY
    with pytest.raises(GateError) as err:  # a day later, the old search does not count
        await w.gate.prepare_order(w.amma, [said(ATTA, "atta")])
    assert err.value.code == "item_not_from_search"
    out = await w.gate.reorder(w.amma, prepare=False)
    keep = [i for i in out["items"] if i["sku_id"] == ATTA[0]]
    items = [{k: i[k] for k in ("sku_id", "spin_id", "qty", "heard_as")} for i in keep]
    assert (await w.gate.prepare_order(w.amma, items))["status"] == "prepared"


async def test_while_another_order_is_open_the_reorder_is_held(w):
    await paid(w, w.amma, PARENT, said(ATTA, "atta"))
    w.now[0] += DAY
    cook = w.asker(COOK, "Cook")
    assert (await w.order(cook, said(ATTA, "atta")))["status"] == "prepared"
    out = await w.gate.reorder(w.amma, prepare=True)
    assert out["status"] == "held"
    assert w.row(out["mandate_id"])["cart_json"] is None  # not in the store cart


async def test_the_askers_own_open_order_refuses_a_reorder(w):
    await paid(w, w.amma, PARENT, said(ATTA, "atta"))
    w.now[0] += DAY
    pending = await w.order(w.amma, said(ATTA, "atta"), said(MILK, "milk"))
    assert await w.code("confirm", pending["mandate_id"], PARENT) == "confirmed"
    answer = await w.actions.reorder(PARENT, prepare=True)
    assert answer == {"ok": False, "code": "order_already_open"}


async def test_only_an_active_asker_can_reorder(w):
    await paid(w, w.amma, PARENT, said(ATTA, "atta"))
    for number in (KID, "919800000099"):
        assert await w.actions.reorder(number, prepare=True) == {"ok": False, "code": "not_found"}


async def test_store_down_while_searching_orders_nothing(w):
    await paid(w, w.amma, PARENT, said(ATTA, "atta"))
    w.now[0] += DAY

    async def down(real, args):
        from ordr.gate.store_client import StoreUnavailable

        raise StoreUnavailable("down")

    w.on_call("search_products", replace=down)
    before = mandate_count(w)
    answer = await w.actions.reorder(PARENT, prepare=True)
    assert answer == {"ok": False, "code": "store_error"}
    assert mandate_count(w) == before


async def test_the_reorder_answer_says_prepared_with_the_mandate(w):
    await paid(w, w.amma, PARENT, said(ATTA, "atta"))
    w.now[0] += DAY
    answer = await w.actions.reorder(PARENT, prepare=True)
    assert answer["ok"] is True and answer["code"] == "prepared"
    assert w.state(answer["mandate_id"]) is State.PREPARED


def test_the_no_paid_order_message_exists_in_both_languages():
    for lang in ("en", "kn"):
        out = messages.render("reorder_none", Role.PARENT, {}, lang=lang)
        assert out.text and out.buttons == ()


# ----- the bot: which words, and where they go ----------------------------------------------


@pytest.mark.parametrize(
    ("body", "kind"),
    [
        ("same as last time", "exact"),
        ("Same as last time.", "exact"),
        ("same as last time please", "exact"),
        ("ಹಿಂದಿನ ಸಲದ ಹಾಗೆ", "exact"),
        ("ದಯವಿಟ್ಟು ಕಳೆದ ಸಲದಂತೆ", "exact"),
        ("same as last time but no sugar", "contains"),
        ("ಹಿಂದಿನ ಸಲದ ಹಾಗೆ, ಸಕ್ಕರೆ ಬೇಡ", "contains"),
        ("milk", None),
        ("same as last timer", None),
        ("please", None),
        ("", None),
    ],
)
def test_reorder_words(body, kind):
    assert texts.reorder_kind(body) == kind


def pipe(seen, gate=None, llm=None, stt=None):
    gate = gate or FakeGate()
    channel = FakeChannel()
    llm = llm or ForbiddenReplier()
    return Pipeline(seen=seen, gate=gate, channel=channel, llm=llm, stt=stt), gate, channel, llm


def say(body: str, who: str = BOT_PARENT) -> Incoming:
    return Incoming(message_id="r1", number=who, text=body)


async def test_the_whole_phrase_goes_to_the_gate_and_never_the_model(seen):
    pipeline, gate, channel, llm = pipe(seen)
    await pipeline.handle(say("Same as last time"))
    assert gate.reorders == [(BOT_PARENT, True)]
    assert llm.tracked == [(BOT_PARENT, gate.reorder_result["mandate_id"])]
    assert channel.sent == []  # the gate's outbox sends the read-back


async def test_a_held_reorder_is_followed_too_and_no_paid_order_is_not(seen):
    pipeline, gate, channel, llm = pipe(seen)
    gate.reorder_result = {"ok": True, "code": "held", "mandate_id": "m-held"}
    await pipeline.handle(say("same as last time"))
    gate.reorder_result = {"ok": True, "code": "none"}
    await pipeline.handle(Incoming(message_id="r2", number=BOT_PARENT, text="same as last time"))
    assert llm.tracked == [(BOT_PARENT, "m-held")]
    assert channel.sent == []


async def test_with_more_words_the_model_gets_the_note_and_the_full_text(seen):
    llm = FakeReplier(answer=None)
    pipeline, gate, _, _ = pipe(seen, llm=llm)
    gate.reorder_result = {
        "ok": True,
        "code": "ask",
        "items": [{"sku_id": "s", "spin_id": "p", "qty": 1, "heard_as": "sugar", "price": 9}],
        "missing": [],
    }
    await pipeline.handle(say("same as last time but no sugar"))
    assert gate.reorders == [(BOT_PARENT, False)]
    assert llm.calls == [(BOT_PARENT, "same as last time but no sugar")]
    note = llm.notes[0]
    assert note.startswith(NOTE_HEAD) and "same_as_last_time" in note
    assert "price" not in note  # only the known fields reach the model


async def test_the_whole_phrase_with_a_missing_item_goes_to_the_model_to_ask(seen):
    llm = FakeReplier(answer="Milk is not in the store now. Order the rest without it?")
    pipeline, gate, channel, _ = pipe(seen, llm=llm)
    gate.reorder_result = {
        "ok": True,
        "code": "ask",
        "items": [],
        "missing": [{"qty": 1, "heard_as": "haalu", "name": "Milk", "pack": "1 L", "why": "x"}],
    }
    await pipeline.handle(say("same as last time"))
    assert gate.reorders == [(BOT_PARENT, True)]
    assert '"why": "x"' in llm.notes[0]
    assert channel.texts(BOT_PARENT) == [llm.answer]


async def test_a_refused_reorder_gets_the_fixed_text_for_its_code(seen):
    pipeline, gate, channel, _ = pipe(seen)
    gate.reorder_result = {"ok": False, "code": "order_already_open"}
    await pipeline.handle(say("same as last time"))
    assert channel.texts(BOT_PARENT) == [texts.prepare_failed("order_already_open", "en")]


async def test_gate_down_on_a_reorder_says_nothing_was_ordered(seen):
    pipeline, gate, channel, _ = pipe(seen)
    gate.reorder_error = True
    await pipeline.handle(say("same as last time"))
    assert channel.texts(BOT_PARENT) == [texts.GATE_DOWN["en"]]


async def test_a_heard_reorder_phrase_works_like_a_typed_one(seen):
    stt = FakeTranscriber("ಹಿಂದಿನ ಸಲದ ಹಾಗೆ")
    pipeline, gate, channel, _ = pipe(seen, stt=stt)
    gate.members[BOT_PARENT]["lang"] = "kn"
    await pipeline.handle(
        Incoming(message_id="v1", number=BOT_PARENT, audio_id="media", audio_type="audio/ogg")
    )
    assert gate.reorders == [(BOT_PARENT, True)]
    assert channel.texts(BOT_PARENT) == [texts.I_HEARD["kn"].format(transcript="ಹಿಂದಿನ ಸಲದ ಹಾಗೆ")]


async def test_the_approver_saying_the_phrase_never_reorders(seen):
    pipeline, gate, channel, _ = pipe(seen)
    await pipeline.handle(say("same as last time", who=BOT_KID))
    assert gate.reorders == []
    assert channel.texts(BOT_KID) == [texts.KID_TEXT["en"]]


# ----- the model: the note ------------------------------------------------------------------


def test_the_note_keeps_only_known_fields_from_lists_of_objects():
    note = reorder_note(
        [{"sku_id": "a", "spin_id": "b", "qty": 1, "heard_as": "x", "address_id": "evil"}, "junk"],
        {"not": "a list"},
    )
    body = json.loads(note[len(NOTE_HEAD) :])["same_as_last_time"]
    assert body == {
        "found": [{"sku_id": "a", "spin_id": "b", "qty": 1, "heard_as": "x"}],
        "missing": [],
    }


def test_the_system_prompt_says_never_swap_a_missing_item():
    assert "same_as_last_time" in SYSTEM
    assert "Never pick another product for a missing item" in SYSTEM


async def test_a_tracked_order_is_given_to_the_model_on_the_next_message():
    tools = FakeTools(
        {
            "get_order_status": ToolResult(
                True, data={"mandate_id": "m1", "state": "PREPARED", "items": []}
            )
        }
    )
    client = FakeAnthropic([response([text_block("Which milk?")], "end_turn")])
    llm = Llm(client=client, model="m", tools_for=lambda n: tools, lang="en")
    llm.track(BOT_PARENT, "m1")
    assert await llm.reply(BOT_PARENT, "make the milk 500 ml") == "Which milk?"
    assert tools.calls[0] == ("get_order_status", {"mandate_id": "m1"})
    first_turn = client.requests[0]["messages"][0]["content"]
    assert (
        first_turn[0]["text"].startswith(NOTE_HEAD)
        and '"can_change": true' in first_turn[0]["text"]
    )


# ----- end to end: "same as last time but no sugar" -------------------------------------------


class GateTools(FakeTools):
    """The model's tools, run on the real gate as this asker."""

    def __init__(self, gate, caller) -> None:
        super().__init__()
        self.gate, self.caller = gate, caller

    async def call(self, name, arguments):
        self.calls.append((name, arguments))
        try:
            if name == "search_products":
                data = await self.gate.search_products(self.caller, arguments["query"])
            elif name == "prepare_order":
                data = await self.gate.prepare_order(self.caller, arguments["items"])
            elif name == "get_order_status":
                data = await self.gate.get_order_status(self.caller, arguments["mandate_id"])
            else:
                return ToolResult(False, code="not_found")
        except GateError as exc:
            return ToolResult(False, code=exc.code)
        return ToolResult(True, data=data)


class WorldGate(FakeGate):
    """The bot's gate API, with reorder answered by the real gate."""

    def __init__(self, w) -> None:
        super().__init__()
        self.w = w
        self.members[PARENT] = {**self.members[BOT_PARENT], "member_id": w.amma.member_id}

    async def reorder(self, number, *, prepare):
        self.reorders.append((number, prepare))
        return await self.w.actions.reorder(number, prepare=prepare)


async def test_same_as_last_time_but_no_sugar_end_to_end(w, seen):
    first = await paid(
        w,
        w.amma,
        PARENT,
        said(ATTA, "atta", 2),
        said(TEA, "tea"),
        said(SUGAR, "sakkare"),
        queries=("atta", "tea", "sugar"),
    )
    w.now[0] += DAY
    tools = GateTools(w.gate, w.amma)

    async def drop_sugar():
        # The fake model reads the note the gate wrote and orders the found items minus sugar.
        note = next(
            block["text"]
            for block in client.requests[-1]["messages"][-1]["content"]
            if block["text"].startswith(NOTE_HEAD)
        )
        found = json.loads(note[len(NOTE_HEAD) :])["same_as_last_time"]["found"]
        keep = [
            {k: i[k] for k in ("sku_id", "spin_id", "qty", "heard_as")}
            for i in found
            if i["sku_id"] != SUGAR[0]
        ]
        return response([tool_use("p", "prepare_order", {"items": keep})], "tool_use")

    client = FakeAnthropic([drop_sugar])
    llm = Llm(client=client, model="m", tools_for=lambda n: tools, lang="en")
    gate = WorldGate(w)
    pipeline = Pipeline(seen=seen, gate=gate, channel=FakeChannel(), llm=llm)

    await pipeline.handle(
        Incoming(message_id="e1", number=PARENT, text="same as last time but no sugar")
    )

    assert gate.reorders == [(PARENT, False)]
    asked = json.dumps(client.requests[0]["messages"], ensure_ascii=False)
    assert "same as last time but no sugar" in asked and "same_as_last_time" in asked
    assert [name for name, _ in tools.calls] == ["prepare_order"]  # no search by the model
    [new] = [
        r["id"] for r in w.db.conn().execute("SELECT id FROM mandates WHERE state = 'PREPARED'")
    ]
    assert new != first
    assert request(w, new) == sorted([(*ATTA, 2), (*TEA, 1)])  # sugar left out, rest the same
    assert [m["mandate_id"] for m in w.outbox("readback")][-1] == new
    assert llm._conversations[PARENT].mandate_id == new  # "make the tea 2" changes this order
