"""The gate with the store's payment page (PRD v1.5 s. 9B).

With an https STORE_APP_URL the approver's payment message has a Pay link to the store's page
and a Don't pay button. Ordr learns the result only from the store's check_payment_status: the
sweep moves PLACED_PENDING_PAYMENT to PAID on a terminal success and sends the receipt once.
Nothing the page or the chat says counts as paid. Without https, the in-chat PIN is unchanged.
"""

from datetime import timedelta

import httpx
import pytest
from bot_fakes import KID as BOT_KID
from bot_fakes import FakeChannel, FakeGate, row
from test_actions import KEY, ActWorld
from test_bot_telegram import tg_client
from test_service import PARENT, STRANGER

from ordr.bot.channel import ChannelError
from ordr.bot.outbox import Outbox
from ordr.contracts import Action, Button, Role, State
from ordr.gate import messages
from ordr.gate.actions import Actions
from ordr.gate.store_client import StoreUnavailable
from ordr.store.server import STORE

URL = "https://store-app.example/cart"
ORIGIN = "https://store-app.example"
PHRASE = "blue mango"


class PageWorld(ActWorld):
    """ActWorld with an https STORE_APP_URL: the payment page is on."""

    def __init__(self, tmp_path, monkeypatch) -> None:
        super().__init__(tmp_path, monkeypatch)
        self.actions = Actions(self.gate, self.upi, KEY, URL)

    def paas(self) -> str:
        return STORE.orders[-1]["paas_id"]


@pytest.fixture
def p(tmp_path, monkeypatch):
    return PageWorld(tmp_path, monkeypatch)


def pay_at_store(world: ActWorld) -> None:
    """What the page does: pays at the store. Ordr is not told."""
    STORE.pay(STORE.orders[-1]["paas_id"])


# ----- the payment message ------------------------------------------------------------------


async def test_the_payment_message_links_to_the_store_page(p):
    mandate_id = await p.waiting_for_payment()
    [payment] = p.outbox("payment")
    assert payment["pay_url"] == f"{ORIGIN}/pay/{p.paas()}"
    assert payment["buttons"] == ["dont_pay"]
    assert p.state(mandate_id) is State.PLACED_PENDING_PAYMENT
    assert p.pay_calls == 0
    for lang in messages.LANGS:
        shown = messages.render("payment", Role.KID, payment, lang=lang, phrase=PHRASE)
        assert payment["pay_url"] in shown.text  # in the text too, for WhatsApp
        assert [action for action, _ in shown.buttons] == [Action.DONT_PAY]
        label, url = shown.link
        assert url == payment["pay_url"] and "₹345" in label and label.startswith("💳")
        assert messages.label_units(label) <= messages.MAX_LABEL


async def test_the_receipt_says_store_page_not_simulated_upi(p):
    await p.waiting_for_payment()
    pay_at_store(p)
    await p.actions.sweep_payments()
    receipt = p.outbox("receipt")[0]
    text = messages.render("receipt", Role.PARENT, receipt, lang="en").text
    assert "store's payment page, no real money" in text and "simulated UPI" not in text


async def test_without_https_the_in_chat_pin_is_kept(tmp_path, monkeypatch):
    w = ActWorld(tmp_path, monkeypatch)  # no STORE_APP_URL
    mandate_id = await w.waiting_for_payment()
    [payment] = w.outbox("payment")
    assert "pay_url" not in payment and payment["buttons"] == ["pay", "dont_pay"]
    shown = messages.render("payment", Role.KID, payment, lang="en", phrase=PHRASE)
    assert shown.link is None and "UPI PIN" in shown.text
    assert await w.code("pay", mandate_id) == "paid"
    assert w.pay_calls == 1


async def test_http_store_url_keeps_the_in_chat_pin(tmp_path, monkeypatch):
    world = ActWorld(tmp_path, monkeypatch)
    world.actions = Actions(world.gate, world.upi, KEY, "http://store-app.example/cart")
    mandate_id = await world.waiting_for_payment()
    assert world.outbox("payment")[0]["buttons"] == ["pay", "dont_pay"]
    assert await world.code("pay", mandate_id) == "paid"


async def test_a_store_url_too_long_for_the_message_keeps_the_in_chat_pin(tmp_path, monkeypatch):
    world = ActWorld(tmp_path, monkeypatch)
    world.actions = Actions(world.gate, world.upi, KEY, "https://" + "s" * 60 + ".example/cart")
    mandate_id = await world.waiting_for_payment()
    assert "pay_url" not in world.outbox("payment")[0]
    assert await world.code("pay", mandate_id) == "paid"


async def test_a_pay_press_does_nothing_when_the_page_is_on(p):
    mandate_id = await p.waiting_for_payment()
    assert await p.code("pay", mandate_id) == "not_current"
    assert p.pay_calls == 0 and STORE.orders[-1]["payment_status"] == "PENDING"
    assert p.state(mandate_id) is State.PLACED_PENDING_PAYMENT


# ----- the sweep reads the store --------------------------------------------------------------


async def test_paid_only_from_the_stores_payment_status(p):
    mandate_id = await p.waiting_for_payment()
    assert await p.actions.sweep_payments() == []  # not due, and the store says pending
    assert p.state(mandate_id) is State.PLACED_PENDING_PAYMENT
    assert p.outbox("receipt") == []

    pay_at_store(p)
    assert await p.actions.sweep_payments() == []  # not due: polled, not swept
    assert p.state(mandate_id) is State.PAID
    assert p.told("receipt") == {"kid", "parent"}
    assert STORE.orders[-1]["status"] == "CONFIRMED" and p.attempts == 1


async def test_repeated_polls_send_one_receipt(p):
    mandate_id = await p.waiting_for_payment()
    pay_at_store(p)
    for _ in range(4):
        await p.actions.sweep_payments()
    assert p.state(mandate_id) is State.PAID
    assert sorted(m["to"] for m in p.outbox("receipt")) == ["kid", "parent"]
    assert p.events().count("paid") == 1


async def test_a_store_that_does_not_answer_changes_nothing_before_the_window_ends(p):
    mandate_id = await p.waiting_for_payment()

    async def down(real, args):
        raise StoreUnavailable("down")

    p.on_call("check_payment_status", replace=down)
    await p.actions.sweep_payments()
    assert p.state(mandate_id) is State.PLACED_PENDING_PAYMENT
    assert p.outbox("needs_review") == [] and p.outbox("receipt") == []


async def test_a_payment_never_made_is_unpaid_when_the_window_ends(p):
    mandate_id = await p.waiting_for_payment()
    p.now[0] += timedelta(minutes=6)
    await p.actions.sweep_payments()
    assert p.state(mandate_id) is State.UNPAID
    assert p.outbox("receipt") == []


async def test_a_page_payment_after_stop_is_never_paid(p):
    mandate_id = await p.waiting_for_payment()
    assert await p.code("stop", mandate_id, PARENT) in ("stopped", "needs_review")
    pay_at_store(p)  # the page still had the link
    await p.actions.sweep_payments()
    assert p.state(mandate_id) is not State.PAID
    assert p.outbox("receipt") == []


# ----- Don't pay stays a checked press ----------------------------------------------------------


async def test_dont_pay_from_the_wrong_number_is_ignored(p):
    mandate_id = await p.waiting_for_payment()
    for number in (STRANGER, PARENT):
        assert await p.code("dont_pay", mandate_id, number) == "not_found"
    assert p.state(mandate_id) is State.PLACED_PENDING_PAYMENT


async def test_dont_pay_on_an_old_mandate_is_ignored(p):
    old = await p.waiting_for_payment()
    pay_at_store(p)
    await p.actions.sweep_payments()
    assert p.state(old) is State.PAID
    assert await p.code("dont_pay", old) == "not_current"
    assert p.state(old) is State.PAID


async def test_dont_pay_from_the_approver_still_works(p):
    mandate_id = await p.waiting_for_payment()
    assert await p.code("dont_pay", mandate_id) == "needs_review"  # store still says pending
    assert p.state(mandate_id) is State.NEEDS_REVIEW


# ----- the bot sends the link -----------------------------------------------------------------

PAY_URL = "https://store.example.test/pay/paas0123456789abcdef"
DONT = [{"action": "dont_pay", "ref": "m1", "label": "❌ Don't pay"}]


def pay_row(**extra):
    return {
        **row(1, BOT_KID, f"Pay here: {PAY_URL}", buttons=DONT, kind="payment"),
        "link": {"label": "💳 Pay ₹345", "url": PAY_URL},
        **extra,
    }


class LinkChannel(FakeChannel):
    def __init__(self) -> None:
        super().__init__()
        self.refuse = False
        self.links: list[tuple[str, str]] = []

    async def send_buttons_with_link(self, number, text, buttons, label, url) -> None:
        if self.refuse:
            raise ChannelError("telegram sendMessage answered 400", permanent=True)
        self.sent.append(("link", number, text, list(buttons)))
        self.links.append((label, url))


async def test_telegram_gets_pay_as_a_mini_app_next_to_dont_pay():
    gate, channel = FakeGate(), LinkChannel()
    outbox = Outbox(gate, channel, interval=0.01)
    gate.rows = [pay_row()]
    assert await outbox.tick() is True
    [(how, _, text, buttons)] = channel.sent
    assert how == "link" and PAY_URL in text
    assert [b.action for b in buttons] == [Action.DONT_PAY]
    assert channel.links == [("💳 Pay ₹345", PAY_URL)]


async def test_other_channels_send_the_link_in_text_and_dont_pay_as_a_button():
    # Meta, Vonage and console have no send_buttons_with_link.
    channel = FakeChannel()
    channel.send_buttons_with_link = None  # type: ignore[assignment]
    gate = FakeGate()
    gate.rows = [pay_row()]
    assert await Outbox(gate, channel, interval=0.01).tick() is True
    [(how, _, text, buttons)] = channel.sent
    assert how == "buttons" and PAY_URL in text
    assert [b.action for b in buttons] == [Action.DONT_PAY]


@pytest.mark.parametrize(
    "extra",
    [
        {"link": {"label": "Pay", "url": "http://store.example.test/pay/x"}},
        {"link": {"label": "", "url": PAY_URL}},
        {"link": "nope"},
    ],
)
async def test_only_an_https_link_gets_the_mini_app(extra):
    gate, channel = FakeGate(), LinkChannel()
    gate.rows = [pay_row(**extra)]
    await Outbox(gate, channel, interval=0.01).tick()
    assert channel.sent[0][0] == "buttons" and channel.links == []


async def test_a_refused_mini_app_falls_back_to_plain_buttons():
    gate, channel = FakeGate(), LinkChannel()
    channel.refuse = True
    gate.rows = [pay_row()]
    assert await Outbox(gate, channel, interval=0.01).tick() is True
    assert channel.sent[0][0] == "buttons"


async def test_telegram_keyboard_has_a_web_app_pay_and_a_callback_dont_pay():
    import json

    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"ok": True, "result": {}})

    channel = tg_client(handler)
    button = Button(Action.DONT_PAY, "m" * 32, "❌ Don't pay")
    await channel.send_buttons_with_link(BOT_KID, "text", [button], "💳 Pay ₹345", PAY_URL)
    [[dont], [pay]] = seen["body"]["reply_markup"]["inline_keyboard"]  # Pay under Don't pay
    assert pay == {"text": "💳 Pay ₹345", "web_app": {"url": PAY_URL}}
    assert "callback_data" not in pay  # the Pay link can never come back as a press
    assert dont["text"] == "❌ Don't pay" and dont["callback_data"].startswith("dont_pay:")
    with pytest.raises(ChannelError):
        await channel.send_buttons_with_link(
            BOT_KID, "text", [button], "Pay", "http://x.test/pay/1"
        )
