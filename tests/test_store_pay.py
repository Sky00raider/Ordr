"""The store's payment page (PRD v1.5 s. 9B): simulated UPI, and Razorpay test mode.

The store takes the money, not Ordr. Amount, items and order id come from the store order,
never from the page. A Razorpay payment counts only with the store's order id, a good signature,
and a fetched payment with the store's amount, INR and a paid status. Razorpay HTTP is mocked:
no network in these tests.
"""

import hashlib
import hmac
import json

import httpx
import pytest
from starlette.testclient import TestClient

from ordr.config import Settings, https_origin
from ordr.store.app import BANNER, RAZORPAY_LABEL, SIMULATED_LABEL, create_app
from ordr.store.razorpay import (
    Razorpay,
    RazorpayConfigError,
    RazorpayKeys,
    keys_from,
)
from ordr.store.server import STORE
from ordr.store.state import StoreError

HOME = "addr_home"
MILK = {"skuId": "sku_nandini_toned_1l", "spinId": "spin_nandini_toned_1l"}
KEY_ID = "rzp_test_ordrdemo123"
SECRET = "test-secret-that-must-never-leak"
RZP_ORDER = "order_TestOrder001"
PAYMENT = "pay_TestPayment001"


def place(qty: int = 2) -> tuple[str, int]:
    """A UPI order waiting for payment: (paasId, store total in paise)."""
    STORE.update_cart(HOME, [{**MILK, "quantity": qty}])
    placed = STORE.checkout(HOME, "UPI")
    return placed["paasId"], STORE.orders[-1]["total"]


def status(paas_id: str) -> str:
    return STORE.check_payment_status(paas_id)["status"]


def sign(order_id: str, payment_id: str, secret: str = SECRET) -> str:
    return hmac.new(
        secret.encode(), f"{order_id}|{payment_id}".encode(), hashlib.sha256
    ).hexdigest()


class FakeRazorpay:
    """Razorpay's API, in process. Records every request. `payment` is what a fetch returns."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str, dict | None]] = []
        self.payment: dict = {}
        self.down = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        self.requests.append((request.method, request.url.path, body))
        if self.down:
            return httpx.Response(503, json={"error": "down"})
        if request.method == "POST" and request.url.path == "/v1/orders":
            return httpx.Response(
                200, json={"id": RZP_ORDER, "amount": body["amount"], "currency": body["currency"]}
            )
        if request.method == "GET" and request.url.path == f"/v1/payments/{PAYMENT}":
            return httpx.Response(200, json=self.payment)
        return httpx.Response(404, json={})


@pytest.fixture
def sim():
    STORE.reset()
    yield TestClient(create_app(STORE, "Test Mart"))
    STORE.razorpay_only = False


@pytest.fixture
def rzp():
    STORE.reset()
    fake = FakeRazorpay()
    razorpay = Razorpay(RazorpayKeys(KEY_ID, SECRET), transport=httpx.MockTransport(fake.handler))
    client = TestClient(create_app(STORE, "Test Mart", razorpay))
    yield client, fake
    STORE.razorpay_only = False


def opened(client, fake, paas_id: str, total: int) -> dict:
    """Open the page: the store makes the Razorpay order. Then a good payment is ready."""
    view = client.get(f"/api/pay/{paas_id}").json()
    fake.payment = {
        "id": PAYMENT,
        "order_id": RZP_ORDER,
        "amount": total,
        "currency": "INR",
        "status": "captured",
    }
    return view


def answer(**changes) -> dict:
    body = {
        "razorpay_payment_id": PAYMENT,
        "razorpay_order_id": RZP_ORDER,
        "razorpay_signature": sign(RZP_ORDER, PAYMENT),
    }
    return {**body, **changes}


# ----- the page ---------------------------------------------------------------------------


def test_the_page_has_the_store_label_and_says_no_real_money(sim):
    paas_id, _ = place()
    page = sim.get(f"/pay/{paas_id}")
    assert page.status_code == 200
    assert BANNER in page.text and SIMULATED_LABEL in page.text
    assert "Not affiliated with Swiggy" in page.text and "Live access pending" in page.text
    assert "innerHTML" not in page.text
    assert "checkout.razorpay.com" in page.headers["content-security-policy"]


def test_razorpay_mode_says_test_mode(rzp):
    client, _ = rzp
    paas_id, _ = place()
    assert RAZORPAY_LABEL in client.get(f"/pay/{paas_id}").text


@pytest.mark.parametrize("paas_id", ["paas0000000000000000", "nope", "paas<script>"])
def test_an_unknown_payment_shows_nothing(sim, paas_id):
    assert sim.get(f"/api/pay/{paas_id}").status_code == 404


def test_the_bridge_url_is_the_payment_page(monkeypatch):
    STORE.reset()
    monkeypatch.setattr(STORE, "pay_base", "https://store.example.test")
    STORE.update_cart(HOME, [{**MILK, "quantity": 2}])
    placed = STORE.checkout(HOME, "UPI")
    assert placed["bridgeUrl"] == f"https://store.example.test/pay/{placed['paasId']}"


def test_payment_ids_are_random():
    STORE.reset()
    first, _ = place()
    STORE.update_cart(HOME, [{**MILK, "quantity": 3}])
    second = STORE.checkout(HOME, "UPI")["paasId"]
    assert first != second and len(first) == len("paas") + 16


# ----- amount from the store order --------------------------------------------------------


def test_the_amount_and_items_come_from_the_store_order(sim):
    paas_id, total = place()
    view = sim.get(f"/api/pay/{paas_id}?total_paise=100&amount=1").json()
    assert view["total_paise"] == total
    assert view["order_id"] == STORE.orders[-1]["order_id"]
    assert view["lines"] == [{"name": "Nandini Toned Milk", "pack": "1 L", "qty": 2}]


def test_razorpay_order_is_made_for_the_store_total_not_the_pages(rzp):
    client, fake = rzp
    paas_id, total = place()
    view = client.get(f"/api/pay/{paas_id}?amount=100").json()
    [(method, path, body)] = fake.requests
    assert (method, path) == ("POST", "/v1/orders") and body["amount"] == total
    assert body["currency"] == "INR"
    assert view["razorpay"] == {
        "key_id": KEY_ID,
        "order_id": RZP_ORDER,
        "amount": total,
        "currency": "INR",
    }
    client.get(f"/api/pay/{paas_id}")  # a second load reuses the order
    assert len(fake.requests) == 1


def test_a_razorpay_order_for_another_amount_is_refused():
    STORE.reset()
    paas_id, total = place()
    with pytest.raises(StoreError):
        STORE.attach_razorpay_order(paas_id, total - 100, RZP_ORDER)


# ----- simulated UPI ------------------------------------------------------------------------


@pytest.mark.parametrize("method", ["gpay", "phonepe", "paytm", "card"])
def test_simulated_upi_pays(sim, method):
    paas_id, _ = place()
    out = sim.post(f"/api/pay/{paas_id}/simulate", json={"method": method, "pin": "1234"})
    assert out.json() == {"ok": True, "status": "SUCCESS"}
    assert status(paas_id) == "SUCCESS"
    # Paid, not confirmed: the order is confirmed by the gate through confirm_order.
    assert STORE.orders[-1]["status"] == "PENDING_PAYMENT"


@pytest.mark.parametrize(
    "body",
    [
        {"method": "gpay", "pin": "12"},
        {"method": "gpay", "pin": "abcd"},
        {"method": "bitcoin", "pin": "1234"},
        {"method": "gpay"},
        {},
    ],
)
def test_simulated_upi_needs_a_method_and_a_pin(sim, body):
    paas_id, _ = place()
    assert sim.post(f"/api/pay/{paas_id}/simulate", json=body).status_code == 400
    assert status(paas_id) == "PENDING"


def test_a_payment_pays_once_and_not_after_it_expires(sim, monkeypatch):
    paas_id, _ = place()
    good = {"method": "gpay", "pin": "1234"}
    assert sim.post(f"/api/pay/{paas_id}/simulate", json=good).status_code == 200
    assert sim.post(f"/api/pay/{paas_id}/simulate", json=good).status_code == 400

    late, _ = place(3)
    now = STORE.clock()
    monkeypatch.setattr(STORE, "clock", lambda: now + 301)
    assert sim.post(f"/api/pay/{late}/simulate", json=good).status_code == 400
    assert status(late) == "FAILED"
    assert sim.get(f"/api/pay/{late}").json()["payment_status"] == "FAILED"


def test_razorpay_mode_turns_the_simulated_pin_off(rzp):
    client, _ = rzp
    paas_id, _ = place()
    out = client.post(f"/api/pay/{paas_id}/simulate", json={"method": "gpay", "pin": "1234"})
    assert out.status_code == 403
    with pytest.raises(StoreError):  # the chat's /demo/pay route too
        STORE.pay(paas_id)
    assert status(paas_id) == "PENDING"


# ----- Razorpay test mode ---------------------------------------------------------------------


def test_a_verified_razorpay_payment_pays(rzp):
    client, fake = rzp
    paas_id, total = place()
    opened(client, fake, paas_id, total)
    out = client.post(f"/api/pay/{paas_id}/razorpay", json=answer())
    assert out.json() == {"ok": True, "status": "SUCCESS"}
    assert status(paas_id) == "SUCCESS"
    assert ("GET", f"/v1/payments/{PAYMENT}", None) in fake.requests  # fetched, not trusted


@pytest.mark.parametrize(
    "payment",
    [
        {"amount": 100},  # wrong amount
        {"order_id": "order_SomeoneElse01"},  # wrong order id
        {"currency": "USD"},
        {"status": "failed"},
        {"status": "created"},
    ],
)
def test_a_fetched_payment_that_does_not_match_is_not_paid(rzp, payment):
    client, fake = rzp
    paas_id, total = place()
    opened(client, fake, paas_id, total)
    fake.payment.update(payment)
    out = client.post(f"/api/pay/{paas_id}/razorpay", json=answer())
    assert out.status_code == 400 and out.json()["ok"] is False
    assert status(paas_id) == "PENDING"


@pytest.mark.parametrize(
    "changes",
    [
        {"razorpay_signature": sign(RZP_ORDER, PAYMENT, "wrong-secret")},  # bad signature
        {"razorpay_signature": "0" * 64},
        {"razorpay_signature": "not hex"},
        # A real signature, for another order id than the store made for this payment.
        {
            "razorpay_order_id": "order_SomeoneElse01",
            "razorpay_signature": sign("order_SomeoneElse01", PAYMENT),
        },
        {"razorpay_payment_id": "pay_../../orders"},
        {"razorpay_payment_id": None},
    ],
)
def test_a_bad_checkout_answer_is_not_paid(rzp, changes):
    client, fake = rzp
    paas_id, total = place()
    opened(client, fake, paas_id, total)
    out = client.post(f"/api/pay/{paas_id}/razorpay", json=answer(**changes))
    assert out.status_code == 400 and out.json()["ok"] is False
    assert status(paas_id) == "PENDING"
    assert not any(path.startswith("/v1/payments") for _, path, _ in fake.requests)


def test_razorpay_down_means_not_paid(rzp):
    client, fake = rzp
    paas_id, total = place()
    opened(client, fake, paas_id, total)
    fake.down = True
    out = client.post(f"/api/pay/{paas_id}/razorpay", json=answer())
    assert out.status_code == 502 and out.json()["ok"] is False
    assert status(paas_id) == "PENDING"


def test_razorpay_down_when_the_page_opens_shows_an_error_not_a_payment(rzp):
    client, fake = rzp
    fake.down = True
    paas_id, _ = place()
    view = client.get(f"/api/pay/{paas_id}").json()
    assert view["razorpay"] is None and "error" in view
    assert status(paas_id) == "PENDING"


def test_a_payment_before_the_page_made_its_order_is_not_paid(rzp):
    client, fake = rzp
    paas_id, total = place()
    fake.payment = {"order_id": RZP_ORDER, "amount": total, "currency": "INR", "status": "captured"}
    out = client.post(f"/api/pay/{paas_id}/razorpay", json=answer())
    assert out.status_code == 400 and status(paas_id) == "PENDING"


def test_razorpay_is_refused_without_keys(sim):
    paas_id, _ = place()
    assert sim.post(f"/api/pay/{paas_id}/razorpay", json=answer()).status_code == 403


# ----- keys -------------------------------------------------------------------------------


def test_only_test_keys_start_razorpay_mode():
    assert keys_from("", "") is None
    assert keys_from(KEY_ID, SECRET) == RazorpayKeys(KEY_ID, SECRET)
    for key_id, secret in [("rzp_live_abc", SECRET), (KEY_ID, ""), ("", SECRET), ("abc", "x")]:
        with pytest.raises(RazorpayConfigError) as caught:
            keys_from(key_id, secret)
        assert SECRET not in str(caught.value)
    with pytest.raises(RazorpayConfigError):
        Razorpay(RazorpayKeys("rzp_live_abc", SECRET))


def test_the_secret_is_never_shown(monkeypatch):
    keys = RazorpayKeys(KEY_ID, SECRET)
    assert SECRET not in repr(keys) and SECRET not in repr(Razorpay(keys))
    monkeypatch.setenv("RAZORPAY_KEY_SECRET", SECRET)
    settings = Settings(_env_file=None)
    assert SECRET not in repr(settings) and SECRET not in str(settings)
    assert settings.razorpay_key_secret.get_secret_value() == SECRET


def test_the_signature_check_is_hmac_sha256_of_order_and_payment():
    razorpay = Razorpay(RazorpayKeys(KEY_ID, SECRET))
    assert razorpay.signature_ok(RZP_ORDER, PAYMENT, sign(RZP_ORDER, PAYMENT))
    assert not razorpay.signature_ok(PAYMENT, RZP_ORDER, sign(RZP_ORDER, PAYMENT))


@pytest.mark.parametrize(
    ("url", "origin"),
    [
        ("https://store.example.test/cart", "https://store.example.test"),
        ("https://store.example.test:8443/cart?x=1", "https://store.example.test:8443"),
        ("http://store.example.test/cart", ""),
        ("", ""),
        ("https://a b/cart", ""),
        ("https://user:pw@store.example.test/", ""),
    ],
)
def test_the_payment_page_needs_an_https_store_app_url(url, origin):
    assert https_origin(url) == origin
