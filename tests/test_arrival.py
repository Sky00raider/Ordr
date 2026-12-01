"""After delivery: "Did everything arrive?" and problem reports (PRD v1.5 s. 9D).

The asker gets the check once, `arrival_check_minutes` after the store says DELIVERED. All OK
tells the approver and saves item memory (not Confirm any more). Problem is two taps (item,
reason), then an optional voice note or photo, then the report to the approver with a link to
the store app's help page (never a press) and Noted. Every press is a prompt press (rule 6).
Ordr files nothing, moves no money and adds no tool.
"""

import json
from datetime import timedelta

import httpx
import pytest
from bot_fakes import KID as BOT_KID
from bot_fakes import PARENT as BOT_PARENT
from bot_fakes import FakeChannel, FakeGate, FakeReplier, FakeTranscriber, ForbiddenReplier
from starlette.testclient import TestClient
from test_one_tap import OneTapWorld
from test_queue import COOK, QueueWorld
from test_service import ATTA, KID, MILK, PARENT, STRANGER, item

from ordr.bot import texts
from ordr.bot.outbox import Outbox
from ordr.bot.photos import PhotoShelf
from ordr.bot.pipeline import Pipeline
from ordr.bot.seen import SeenStore
from ordr.bot.telegram import Telegram
from ordr.config import Settings, load_policy
from ordr.contracts import (
    LABELS_BY_LANG,
    PROBLEM_REASONS,
    Action,
    Incoming,
    Role,
    State,
    label_units,
)
from ordr.gate import db as gdb
from ordr.gate.app import pull_outbox
from ordr.gate.messages import LANGS, T, render
from ordr.store.app import create_app
from ordr.store.server import STORE
from ordr.store.state import StoreError

STEP = 20  # seconds per delivery stage in these tests
STORE_URL = "https://store.example/cart"
SETTINGS = Settings(_env_file=None, safe_phrase="blue mango")
# Store tools that change an order, a cart or money. After delivery never calls one.
WRITES = {"checkout", "update_cart", "clear_cart", "confirm_order", "pay"}


@pytest.fixture
def w(tmp_path, monkeypatch):
    world = QueueWorld(tmp_path, monkeypatch)
    monkeypatch.setattr(STORE, "stage_seconds", STEP)
    yield world
    assert gdb.verify_chain(world.db.conn())
    world.db.close()


@pytest.fixture
def seen(tmp_path):
    store = SeenStore(tmp_path / "bot.db")
    yield store
    store.close()


# ----- helpers (also used by test_memory and test_reorder) ------------------------------------


def later(w, **delta) -> None:
    w.now[0] = w.now[0] + timedelta(**delta)


async def paid(w, caller=None, number: str = PARENT, *items: dict) -> str:
    """An asker's order all the way to PAID. The account is free again afterwards."""
    caller = caller or w.parent
    await w.gate.search_products(caller, "atta")
    await w.gate.search_products(caller, "milk")
    prepared = await w.gate.prepare_order(caller, list(items or (item(ATTA), item(MILK))))
    mandate_id = prepared["mandate_id"]
    assert await w.code("confirm", mandate_id, number) == "confirmed"
    assert await w.code("approve", mandate_id) == "placed"
    assert await w.code("pay", mandate_id) == "paid"
    return mandate_id


async def delivered(w, mandate_id: str) -> None:
    """The store's clock past DELIVERED, and the delivery sweep that records it."""
    later(w, seconds=3 * STORE.stage_seconds + 1)
    await w.actions.sweep_delivery()
    assert gdb.last_delivery_stage(w.db.conn(), mandate_id) == "DELIVERED"


async def checked(w, mandate_id: str) -> str:
    """Delivered, then the check after `arrival_check_minutes`. Returns its prompt_id."""
    await delivered(w, mandate_id)
    later(w, minutes=w.gate.policy.arrival_check_minutes)
    assert mandate_id in w.actions.after.sweep()["asked"]
    return prompt_for(w, "arrival", mandate_id)


def prompt_for(w, kind: str, mandate_id: str | None = None) -> str:
    """The newest prompt of this kind, for this order if given."""
    rows = w.db.conn().execute(
        "SELECT prompt_id, payload_json FROM prompts WHERE kind = ? ORDER BY rowid DESC", (kind,)
    )
    for row in rows:
        if mandate_id is None or json.loads(row["payload_json"]).get("mandate_id") == mandate_id:
            return row["prompt_id"]
    raise AssertionError(f"no {kind} prompt")


async def tap(w, action: str, prompt_id: str, number: str = PARENT, option=None) -> str:
    w._n += 1
    out = await w.actions.act(number, f"tap{w._n}", action, prompt_id, option)
    return out["code"]


async def all_ok(w, mandate_id: str, number: str = PARENT) -> None:
    """Delivered, checked, and the asker's All OK."""
    assert await tap(w, "all_ok", await checked(w, mandate_id), number) == "all_ok"


async def reported(w, mandate_id: str, line: int = 1, reason: int = 2) -> None:
    """Delivered, checked, Problem, item `line`, reason `reason`: the send prompt is open."""
    assert await tap(w, "problem", await checked(w, mandate_id)) == "problem_open"
    assert await tap(w, "problem_item", prompt_for(w, "problem_item"), option=line) == (
        "problem_item"
    )
    assert await tap(w, "problem_reason", prompt_for(w, "problem_reason"), option=reason) == (
        "problem_reason"
    )


def line_of(w, mandate_id: str, ids: tuple[str, str]) -> int:
    """The index of this product in the order's saved quote (the store's line order)."""
    lines = json.loads(w.row(mandate_id)["quote_json"])["lines"]
    return next(i for i, line in enumerate(lines) if line["sku_id"] == ids[0])


def memory(w, member_id: str) -> dict[str, str]:
    rows = w.db.conn().execute(
        "SELECT phrase, sku_id FROM item_memory WHERE member_id = ?", (member_id,)
    )
    return {r["phrase"]: r["sku_id"] for r in rows}


def audit(w, mandate_id: str, event: str) -> list[dict]:
    rows = w.db.conn().execute(
        "SELECT data_json FROM audit_log WHERE mandate_id = ? AND event = ? ORDER BY seq",
        (mandate_id, event),
    )
    return [json.loads(r["data_json"]) for r in rows]


def all_audit_text(w) -> str:
    return " ".join(r[0] for r in w.db.conn().execute("SELECT data_json FROM audit_log"))


def said(ids: tuple[str, str], heard: str) -> dict:
    return {"sku_id": ids[0], "spin_id": ids[1], "qty": 1, "heard_as": heard}


# ----- the check ---------------------------------------------------------------------------


async def test_the_check_goes_once_to_the_asker_after_delivered_and_the_delay(w):
    mandate_id = await paid(w)
    calls = len(w.calls)
    assert w.actions.after.sweep()["asked"] == []  # paid, not delivered: nothing
    await delivered(w, mandate_id)
    assert w.actions.after.sweep()["asked"] == []  # delivered just now: too soon
    later(w, minutes=w.gate.policy.arrival_check_minutes - 1)
    assert w.actions.after.sweep()["asked"] == []
    later(w, minutes=1)
    assert w.actions.after.sweep()["asked"] == [mandate_id]
    assert w.actions.after.sweep()["asked"] == []  # once
    later(w, hours=2)
    assert w.actions.after.sweep()["asked"] == []
    [ask] = w.outbox("arrival_ask")
    assert ask["to"] == "parent"
    names = [line["name"] for line in json.loads(w.row(mandate_id)["quote_json"])["lines"]]
    assert ask["items"] == names[:3]  # store data from the saved quote, never the model
    assert len(audit(w, mandate_id, "arrival_asked")) == 1
    for lang in LANGS:
        out = render("arrival_ask", Role.PARENT, ask, lang=lang)
        assert [a for a, _ in out.buttons] == [Action.ALL_OK, Action.PROBLEM]
        assert out.speak is True  # a voice note if the asker has voice on
    # Read only: no order, cart or payment tool.
    assert not WRITES & set(w.calls[calls:])
    assert w.state(mandate_id) is State.PAID


def test_the_delay_is_a_policy_setting():

    assert load_policy().arrival_check_minutes == 10


async def test_no_check_for_unpaid_or_blocked_orders(w):
    unpaid = await w.order(w.amma, item(ATTA), item(MILK))
    mandate_id = unpaid["mandate_id"]
    assert await w.code("confirm", mandate_id, PARENT) == "confirmed"
    assert await w.code("approve", mandate_id) == "placed"
    later(w, minutes=5)  # the store failed the unpaid order
    assert await w.code("dont_pay", mandate_id) == "unpaid"
    blocked = (await w.order(w.amma, item(ATTA)))["mandate_id"]
    assert await w.code("confirm", blocked, PARENT) == "confirmed"
    STORE.switch_add_expensive_item()
    assert await w.code("approve", blocked) == "blocked"
    later(w, hours=1)
    await w.actions.sweep_delivery()
    assert w.actions.after.sweep() == {"asked": [], "remembered": [], "sent": []}
    assert w.outbox("arrival_ask") == []
    assert memory(w, w.amma.member_id) == {}


async def test_no_check_for_a_self_order_and_its_memory_is_saved_at_delivery(tmp_path, monkeypatch):
    w = OneTapWorld(tmp_path, monkeypatch)
    monkeypatch.setattr(STORE, "stage_seconds", STEP)
    try:
        mandate_id = await w.own_prepared()
        assert await w.code("approve", mandate_id) == "placed"
        assert await w.code("pay", mandate_id) == "paid"
        assert memory(w, w.approver_id) == {}  # not on the one-tap Confirm
        await delivered(w, mandate_id)
        later(w, hours=1)
        done = w.actions.after.sweep()
        assert done["asked"] == [] and done["remembered"] == [mandate_id]
        assert w.outbox("arrival_ask") == [] and w.outbox("problem_which") == []
        assert memory(w, w.approver_id)  # saved, with nobody asked
        assert len(audit(w, mandate_id, "items_remembered")) == 1
        assert w.actions.ask(KID, "problem") == {"ok": False, "code": "not_found"}
    finally:
        w.db.close()


async def test_no_check_for_a_removed_asker(w):
    mandate_id = await paid(w)
    await delivered(w, mandate_id)
    with w.db.tx() as conn:
        assert gdb.remove_member(conn, w.amma.member_id)
    later(w, minutes=30)
    assert w.actions.after.sweep()["asked"] == []
    later(w, hours=25)
    assert w.actions.after.sweep()["remembered"] == []
    assert memory(w, w.amma.member_id) == {}


# ----- All OK and item memory --------------------------------------------------------------


async def test_all_ok_tells_the_approver_and_saves_memory_then_not_on_confirm(w):
    mandate_id = (await w.order(w.amma, said(ATTA, "atta"), said(MILK, "haalu")))["mandate_id"]
    assert await w.code("confirm", mandate_id, PARENT) == "confirmed"
    assert memory(w, w.amma.member_id) == {}  # Confirm saves nothing now
    assert await w.code("approve", mandate_id) == "placed"
    assert await w.code("pay", mandate_id) == "paid"
    prompt = await checked(w, mandate_id)
    assert memory(w, w.amma.member_id) == {}  # nor delivery, nor the check
    assert await tap(w, "all_ok", prompt) == "all_ok"
    assert memory(w, w.amma.member_id) == {"atta": ATTA[0], "haalu": MILK[0]}
    [line] = w.outbox("arrival_ok")
    assert line["to"] == "kid" and line["label"] == "Amma"
    text = render("arrival_ok", Role.KID, line, lang="en", phrase="blue mango").text
    assert text.startswith("✅ Amma says everything arrived.")
    assert w.outbox("arrival_thanks")[0]["to"] == "parent"
    assert audit(w, mandate_id, "arrival_ok") == [{"by": w.amma.member_id}]
    assert len(audit(w, mandate_id, "items_remembered")) == 1
    assert await tap(w, "all_ok", prompt) == "not_current"  # once
    later(w, hours=30)
    assert w.actions.after.sweep()["remembered"] == []  # saved once per order


async def test_no_answer_saves_memory_24_hours_after_the_check(w):
    mandate_id = await paid(w, w.amma, PARENT, said(ATTA, "atta"))
    await checked(w, mandate_id)
    later(w, hours=23)
    assert w.actions.after.sweep()["remembered"] == []
    assert memory(w, w.amma.member_id) == {}
    later(w, hours=1)
    assert w.actions.after.sweep()["remembered"] == [mandate_id]
    assert memory(w, w.amma.member_id) == {"atta": ATTA[0]}


async def test_an_item_reported_as_a_problem_is_never_saved(w):
    mandate_id = await paid(w, w.amma, PARENT, said(ATTA, "atta"), said(MILK, "haalu"))
    await reported(w, mandate_id, line=line_of(w, mandate_id, MILK))
    assert await tap(w, "problem_send", prompt_for(w, "problem_send")) == "sent"
    later(w, hours=25)
    assert w.actions.after.sweep()["remembered"] == [mandate_id]
    assert memory(w, w.amma.member_id) == {"atta": ATTA[0]}


async def test_a_problem_after_all_ok_forgets_that_product(w):
    mandate_id = await paid(w, w.amma, PARENT, said(ATTA, "atta"), said(MILK, "haalu"))
    await all_ok(w, mandate_id)
    assert len(memory(w, w.amma.member_id)) == 2
    assert w.actions.ask(PARENT, "problem") == {"ok": True, "code": "asked"}
    atta = line_of(w, mandate_id, ATTA)
    assert await tap(w, "problem_item", prompt_for(w, "problem_item"), option=atta) == (
        "problem_item"
    )
    reason = prompt_for(w, "problem_reason")
    assert await tap(w, "problem_reason", reason, option=0) == "problem_reason"
    assert await tap(w, "problem_send", prompt_for(w, "problem_send")) == "sent"
    assert memory(w, w.amma.member_id) == {"haalu": MILK[0]}


# ----- the problem report ------------------------------------------------------------------


async def test_problem_is_item_then_reason_then_send(w):
    mandate_id = await paid(w)
    assert await tap(w, "problem", await checked(w, mandate_id)) == "problem_open"
    [which] = w.outbox("problem_which")
    lines = json.loads(w.row(mandate_id)["quote_json"])["lines"]
    assert [o["name"] for o in which["options"]] == [line["name"] for line in lines]
    for lang in LANGS:
        out = render("problem_which", Role.PARENT, which, lang=lang)
        assert [(a, o) for (a, _), o in zip(out.buttons, out.options, strict=True)] == [
            (Action.PROBLEM_ITEM, 0),
            (Action.PROBLEM_ITEM, 1),
        ]
    assert await tap(w, "problem_item", prompt_for(w, "problem_item"), option=1) == "problem_item"
    [why] = w.outbox("problem_why")
    assert why["item"]["name"] == lines[1]["name"]
    for lang in LANGS:  # four reasons: a list
        out = render("problem_why", Role.PARENT, why, lang=lang)
        assert out.options == (0, 1, 2, 3) and len(out.buttons) == len(PROBLEM_REASONS)
    reason = prompt_for(w, "problem_reason")
    assert await tap(w, "problem_reason", reason, option=2) == "problem_reason"
    [extra] = w.outbox("problem_extra")
    send = render("problem_extra", Role.PARENT, extra, lang="en")
    assert send.text == "Send a voice note or photo if you want, or tap ✅ Send."
    assert [a for a, _ in send.buttons] == [Action.PROBLEM_SEND]
    assert w.outbox("problem_report") == []  # nothing to the approver yet
    assert await tap(w, "problem_send", prompt_for(w, "problem_send")) == "sent"
    [report] = w.outbox("problem_report")
    assert report["to"] == "kid" and report["label"] == "Amma"
    assert (report["item"]["name"], report["reason"]) == (lines[1]["name"], "damaged")
    assert report["photo"] is False and "said" not in report and "url" not in report
    out = render("problem_report", Role.KID, report, lang="en", phrase="blue mango")
    assert out.text.startswith(f"⚠ Problem from Amma: {lines[1]['name']}")
    assert "damaged or expired" in out.text and "Please report it in the store app." in out.text
    assert [a for a, _ in out.buttons] == [Action.NOTED] and out.link is None
    [sent] = w.outbox("problem_sent")
    assert sent["to"] == "parent" and sent["note_blocked"] is False
    # The audit row: who, the item and the reason. Nothing else.
    [row] = audit(w, mandate_id, "problem_reported")
    assert row == {
        "by": w.amma.member_id,
        "sku_id": lines[1]["sku_id"],
        "spin_id": lines[1]["spin_id"],
        "item": report["item"]["name"],
        "reason": "damaged",
    }
    # Noted closes it, once, from the approver only.
    noted = prompt_for(w, "problem_noted")
    assert await tap(w, "noted", noted, PARENT) == "not_found"
    assert await tap(w, "noted", noted, KID) == "noted"
    assert await tap(w, "noted", noted, KID) == "not_current"
    assert w.outbox("problem_noted")[0]["to"] == "parent"
    assert len(audit(w, mandate_id, "problem_noted")) == 1
    assert w.state(mandate_id) is State.PAID  # Ordr changed nothing about the order


async def test_a_one_item_order_goes_straight_to_the_reason(w):
    mandate_id = await paid(w, w.amma, PARENT, item(ATTA))
    assert await tap(w, "problem", await checked(w, mandate_id)) == "problem_open"
    assert w.outbox("problem_which") == []
    [why] = w.outbox("problem_why")
    reason = (
        w.db.conn()
        .execute("SELECT payload_json FROM prompts WHERE prompt_id = ?", (why["prompt_id"],))
        .fetchone()
    )
    assert json.loads(reason["payload_json"])["item"]["sku_id"] == ATTA[0]
    assert why["item"] == {"name": "Sunrise Whole Wheat Atta", "pack": "5 kg"}


async def test_the_report_links_to_the_store_help_page_and_the_link_is_not_a_press(w):
    w.actions.store_app_url = STORE_URL
    mandate_id = await paid(w)
    await reported(w, mandate_id)
    assert await tap(w, "problem_send", prompt_for(w, "problem_send")) == "sent"
    order_id = w.row(mandate_id)["order_id"]
    [report] = w.outbox("problem_report")
    assert report["url"] == f"https://store.example/orders/{order_id}/help"
    [row] = [r for r in pull_outbox(w.actions, SETTINGS) if r["kind"] == "problem_report"]
    assert row["link"] == {"label": "🛒 Report to store", "url": report["url"]}
    assert [b["action"] for b in row["buttons"]] == ["noted"]  # the link is no button of ours
    assert report["url"] in row["text"]  # and the link is in the text for every channel


async def test_report_to_store_is_a_telegram_web_app_button_without_callback():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"ok": True, "result": {}})

    channel = Telegram("123:abc", httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    from ordr.contracts import Button

    noted = Button(Action.NOTED, "p" * 32, "✅ Noted")
    await channel.send_buttons_with_link("42", "Problem", [noted], "🛒 Report to store", STORE_URL)
    keyboard = seen[0]["reply_markup"]["inline_keyboard"]
    assert keyboard[0] == [{"text": "✅ Noted", "callback_data": "noted:" + "p" * 32}]
    assert keyboard[1] == [{"text": "🛒 Report to store", "web_app": {"url": STORE_URL}}]
    await channel.forward_photo("42", "file-abc")
    assert seen[1] == {"chat_id": 42, "photo": "file-abc"}


async def test_the_voice_note_is_attached_and_filtered(w):
    mandate_id = await paid(w)
    await reported(w, mandate_id)
    out = w.actions.problem_note(PARENT, text="  The packet  was torn, I want a refund ")
    assert out["code"] == "sent" and isinstance(out["report_id"], int)
    [report] = w.outbox("problem_report")
    assert report["said"] == "The packet was torn, I want a refund"
    text = render("problem_report", Role.KID, report, lang="en", phrase="blue mango").text
    assert 'Amma said: "The packet was torn, I want a refund"' in text
    assert "torn" not in all_audit_text(w)  # never the words
    assert w.actions.problem_note(PARENT, text="again")["code"] == "none"  # window used

    later(w, minutes=1)  # a second problem, and a note carrying a number
    assert w.actions.ask(PARENT, "problem")["code"] == "asked"
    assert await tap(w, "problem_item", prompt_for(w, "problem_item"), option=0) == "problem_item"
    reason = prompt_for(w, "problem_reason")
    assert await tap(w, "problem_reason", reason, option=0) == "problem_reason"
    out = w.actions.problem_note(PARENT, text="call the store on 98450 12345, OTP 4321")
    assert out["code"] == "sent"
    blocked = w.outbox("problem_report")[-1]
    assert "said" not in blocked and blocked["note_blocked"] is True
    text = render("problem_report", Role.KID, blocked, lang="en", phrase="blue mango").text
    assert "98450" not in text and "not shown" in text
    assert w.outbox("problem_sent")[-1]["note_blocked"] is True
    assert audit(w, mandate_id, "problem_note_blocked") == [{"why": "digits"}]
    assert "98450" not in all_audit_text(w)


async def test_a_photo_is_only_a_token_at_the_gate_and_never_logged(w):
    mandate_id = await paid(w)
    await reported(w, mandate_id)
    token = PhotoShelf().put("telegram-file-id")
    out = w.actions.problem_note(PARENT, photo_token=token)
    assert out["code"] == "sent"
    [report] = w.outbox("problem_report")
    assert report["photo"] is True and report["photo_token"] == token
    [row] = [r for r in pull_outbox(w.actions, SETTINGS) if r["kind"] == "problem_report"]
    assert row["photo"] == token and "📷 Amma sent the photo above." in row["text"]
    assert token not in all_audit_text(w)
    for bad in ("short", "has spaces in it ok", "x" * 65):
        assert w.actions.problem_note(PARENT, photo_token=bad)["code"] == "bad_request"


async def test_no_send_in_5_minutes_sends_the_report_as_it_is(w):
    mandate_id = await paid(w)
    await reported(w, mandate_id)
    later(w, minutes=4)
    assert w.actions.after.sweep()["sent"] == []
    later(w, minutes=2)
    assert len(w.actions.after.sweep()["sent"]) == 1
    assert w.actions.after.sweep()["sent"] == []  # once
    [report] = w.outbox("problem_report")
    assert report["photo"] is False and "said" not in report
    assert w.actions.problem_note(PARENT, text="late note")["code"] == "none"
    assert await tap(w, "problem_send", prompt_for(w, "problem_send")) == "not_current"


async def test_presses_from_another_number_or_on_old_prompts_count_for_nothing(w):
    w.asker(COOK, "Cook")
    mandate_id = await paid(w)
    prompt = await checked(w, mandate_id)
    for number in (KID, COOK, STRANGER):
        assert await tap(w, "all_ok", prompt, number) == "not_found"
    assert await tap(w, "noted", prompt) == "not_found"  # wrong kind
    assert await tap(w, "problem", prompt) == "problem_open"
    assert await tap(w, "all_ok", prompt) == "not_current"  # used
    old = prompt_for(w, "problem_item")
    assert w.actions.ask(PARENT, "problem")["code"] == "asked"  # a newer item prompt
    assert await tap(w, "problem_item", old, option=0) == "not_current"
    new = prompt_for(w, "problem_item")
    assert await tap(w, "problem_item", new, option=5) == "not_found"  # no such line
    assert await tap(w, "problem_item", new, COOK, option=0) == "not_found"
    later(w, hours=25)
    assert await tap(w, "problem_item", new, option=0) == "not_current"  # expired
    assert w.outbox("problem_report") == []
    assert w.actions.problem_note(KID, text="hello")["code"] == "not_found"


async def test_the_problem_word_finds_the_latest_delivery_in_48_hours(w):
    assert w.actions.ask(PARENT, "problem") == {"ok": True, "code": "asked"}
    assert w.outbox()[-1]["kind"] == "problem_none"  # nothing delivered yet
    mandate_id = await paid(w)
    # Paid, not delivered: the bot answers with tracking instead (PRD v1.5 s. 9E).
    n = len(w.outbox())
    assert w.actions.ask(PARENT, "problem")["code"] == "on_the_way"
    assert len(w.outbox()) == n
    await delivered(w, mandate_id)
    assert w.actions.ask(PARENT, "problem")["code"] == "asked"
    assert w.outbox()[-1]["kind"] == "problem_which"
    assert w.actions.ask(KID, "problem") == {"ok": False, "code": "not_found"}
    later(w, hours=49)
    assert w.actions.ask(PARENT, "problem")["code"] == "asked"
    assert w.outbox()[-1]["kind"] == "problem_none"


def test_every_new_label_fits_20_and_reads_in_both_languages():
    reasons = [f"rbtn_{r}" for r in PROBLEM_REASONS]
    for lang in LANGS:
        labels, _ = LABELS_BY_LANG[lang]
        for action in (Action.ALL_OK, Action.PROBLEM, Action.PROBLEM_SEND, Action.NOTED):
            assert 0 < label_units(labels[action]) <= 20, labels[action]
        for key in [*reasons, "report_store"]:
            assert 0 < label_units(T[lang][key]) <= 20, T[lang][key]
    long = {"name": "Brightfield Cold Pressed Groundnut Oil Family Pack", "pack": "5 L"}
    which = {"prompt_id": "p", "options": [long, long | {"pack": "1 L"}, long | {"pack": "2 L"}]}
    which["options"].append({"name": "Atta", "pack": "10 kg"})
    for lang in LANGS:
        out = render("problem_which", Role.PARENT, which, lang=lang)
        assert all(label_units(text) <= 20 for _, text in out.buttons)


# ----- the bot -----------------------------------------------------------------------------


def pipe(seen, stt=None, llm=None):
    gate, channel = FakeGate(), FakeChannel()
    photos = PhotoShelf()
    pipeline = Pipeline(
        seen=seen,
        gate=gate,
        channel=channel,
        llm=llm or ForbiddenReplier(),
        stt=stt,
        photos=photos,
    )
    return pipeline, gate, channel, photos


@pytest.mark.parametrize("word", ["problem", "Problem.", "ಸಮಸ್ಯೆ", "report a problem"])
async def test_the_problem_word_goes_to_code_never_the_model(seen, word):
    pipeline, gate, channel, _ = pipe(seen)
    await pipeline.handle(Incoming(message_id="t1", number=BOT_PARENT, text=word))
    assert gate.asks == [(BOT_PARENT, "problem")]
    assert channel.sent == []  # the gate's outbox answers


async def test_a_heard_problem_word_goes_to_code_and_the_approver_gets_the_fixed_reply(seen):
    pipeline, gate, channel, _ = pipe(seen, stt=FakeTranscriber("ಸಮಸ್ಯೆ"))
    await pipeline.handle(
        Incoming(message_id="v1", number=BOT_PARENT, audio_id="media", audio_type="audio/ogg")
    )
    assert gate.asks == [(BOT_PARENT, "problem")]
    await pipeline.handle(Incoming(message_id="t2", number=BOT_KID, text="problem"))
    assert gate.asks == [(BOT_PARENT, "problem")]
    assert channel.texts(BOT_KID) == [texts.KID_TEXT["en"]]


async def test_a_voice_note_in_the_window_goes_to_the_report_not_the_model(seen):
    pipeline, gate, channel, _ = pipe(seen, stt=FakeTranscriber("the packet was torn"))
    gate.members[BOT_PARENT]["problem_open"] = True
    await pipeline.handle(
        Incoming(message_id="v1", number=BOT_PARENT, audio_id="media", audio_type="audio/ogg")
    )
    assert gate.notes == [(BOT_PARENT, "the packet was torn", None)]
    assert channel.texts(BOT_PARENT) == [
        texts.I_HEARD["en"].format(transcript="the packet was torn")
    ]


async def test_a_voice_note_after_the_window_closed_goes_on_as_usual(seen):
    llm = FakeReplier("Which milk?")
    pipeline, gate, channel, _ = pipe(seen, stt=FakeTranscriber("two milk"), llm=llm)
    gate.members[BOT_PARENT]["problem_open"] = True
    gate.note_result = {"ok": True, "code": "none"}
    await pipeline.handle(
        Incoming(message_id="v1", number=BOT_PARENT, audio_id="media", audio_type="audio/ogg")
    )
    assert gate.notes == [(BOT_PARENT, "two milk", None)]
    assert [number for number, _ in llm.calls] == [BOT_PARENT]
    # Without an open report the gate is not even asked.
    gate.members[BOT_PARENT]["problem_open"] = False
    await pipeline.handle(
        Incoming(message_id="v2", number=BOT_PARENT, audio_id="media", audio_type="audio/ogg")
    )
    assert len(gate.notes) == 1


async def test_a_photo_reaches_the_gate_as_a_token_and_is_forwarded_once(seen):
    pipeline, gate, channel, photos = pipe(seen)
    await pipeline.handle(Incoming(message_id="p1", number=BOT_PARENT, photo_id="file-abc"))
    [(number, text, token)] = gate.notes
    assert (number, text) == (BOT_PARENT, None)
    assert token != "file-abc" and "file-abc" not in token
    assert len(photos) == 1 and channel.sent == []
    # The outbox forwards it just before the report's text, then forgets it.
    gate.rows = [
        {
            "id": 7,
            "number": BOT_KID,
            "kind": "problem_report",
            "text": "⚠ Problem from Amma",
            "lang": "en",
            "photo": token,
            "link": {"label": "🛒 Report to store", "url": STORE_URL},
            "buttons": [{"action": "noted", "ref": "p" * 32, "label": "✅ Noted"}],
        }
    ]
    outbox = Outbox(gate, channel, photos=photos)
    assert await outbox.tick()
    assert [kind for kind, *_ in channel.sent] == ["photo", "buttons_link"]
    assert channel.sent[0][1:3] == (BOT_KID, "file-abc")
    assert channel.sent[1][3][-1] == ("🛒 Report to store", STORE_URL)
    assert len(photos) == 0


async def test_a_photo_outside_a_report_gets_a_fixed_reply_and_is_dropped(seen):
    pipeline, gate, channel, photos = pipe(seen)
    gate.note_result = {"ok": True, "code": "none"}
    await pipeline.handle(Incoming(message_id="p1", number=BOT_PARENT, photo_id="file-abc"))
    assert channel.texts(BOT_PARENT) == [texts.PHOTO_NOT_NOW["en"]]
    assert len(photos) == 0


async def test_a_lost_photo_still_sends_the_report_text(seen):
    gate, channel = FakeGate(), FakeChannel()
    gate.rows = [
        {
            "id": 8,
            "number": BOT_KID,
            "kind": "problem_report",
            "text": "⚠ Problem from Amma",
            "lang": "en",
            "photo": "z" * 32,  # the bot restarted: nothing under this token
            "buttons": [{"action": "noted", "ref": "p" * 32, "label": "✅ Noted"}],
        }
    ]
    assert await Outbox(gate, channel).tick()
    assert [kind for kind, *_ in channel.sent] == ["buttons"]


def test_the_photo_shelf_forgets_after_its_time():
    now = [0.0]
    shelf = PhotoShelf(clock=lambda: now[0])
    token = shelf.put("ref")
    now[0] = 31 * 60
    assert shelf.take(token) is None and len(shelf) == 0


# ----- the store help page -----------------------------------------------------------------


@pytest.fixture
def store_client():
    STORE.reset()
    return TestClient(create_app(STORE, "Test Mart"))


def cash_order() -> str:
    STORE.cart = {"spin_sunrise_atta_5kg": 1, "spin_nandini_toned_1l": 2}
    return STORE.app_checkout()["order_id"]


def test_the_help_page_lists_the_items_and_marks_a_refund_request(store_client):
    order_id = cash_order()
    page = store_client.get(f"/orders/{order_id}/help")
    assert page.status_code == 200 and 'data-page="help"' in page.text
    assert "Demo store. No real refunds." in page.text
    lines = store_client.get(f"/api/orders/{order_id}").json()["lines"]
    assert [line["refund_requested"] for line in lines] == [False, False]
    out = store_client.post(f"/api/orders/{order_id}/refund", json={"line": 1})
    assert out.status_code == 200
    assert [line["refund_requested"] for line in out.json()["lines"]] == [False, True]
    again = store_client.post(f"/api/orders/{order_id}/refund", json={"line": 1})
    assert [line["refund_requested"] for line in again.json()["lines"]] == [False, True]
    # Demo only: no money moved, the order is as it was.
    assert STORE.orders[0]["status"] == "CONFIRMED"
    assert (
        STORE.orders[0]["total"]
        == store_client.get(f"/api/orders/{order_id}").json()["total_paise"]
    )


def test_a_refund_request_needs_a_paid_order_and_a_real_line(store_client):
    order_id = cash_order()
    for bad in ({"line": 9}, {"line": -1}, {"line": "1"}, {"line": True}, {}):
        assert store_client.post(f"/api/orders/{order_id}/refund", json=bad).status_code == 400
    assert store_client.post("/api/orders/IM-1/refund", json={"line": 0}).status_code == 400
    STORE.cart = {"spin_sunrise_atta_5kg": 1}
    unpaid = STORE.checkout("addr_home", "UPI")["orderId"]
    with pytest.raises(StoreError):
        STORE.app_request_refund(unpaid, 0)
