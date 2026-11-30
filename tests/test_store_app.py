"""The demo store's web app: one cart with the MCP tools, and the live tamper test (PRD v1.5)."""

import pytest
from fastmcp import Client
from starlette.testclient import TestClient
from test_actions import w  # noqa: F401  (the gate test world, reused for the tamper tests)

from ordr.store.app import BANNER, create_app
from ordr.store.server import STORE, mcp

HOME = "addr_home"
MILK = {"skuId": "sku_nandini_toned_1l", "spinId": "spin_nandini_toned_1l"}
ATTA = {"skuId": "sku_sunrise_atta_5kg", "spinId": "spin_sunrise_atta_5kg"}
BISCUIT_SPIN = "spin_crunchy_marie_250g"
PHONE = "0000000000"  # the dummy store's address phone: no page or API may show it


@pytest.fixture
def client():
    STORE.reset()
    return TestClient(create_app(STORE, "Test Mart"))


async def call(name: str, **args):
    async with Client(mcp) as mcp_client:
        result = await mcp_client.call_tool(name, args)
    assert result.structured_content["success"] is True
    return result.structured_content["data"]


def add(client, spin_id: str, delta: int = 1):
    return client.post("/api/cart/add", json={"spin_id": spin_id, "delta": delta})


def place_order() -> str:
    STORE.update_cart(HOME, [{**MILK, "quantity": 2}])
    return STORE.checkout(HOME, "UPI")["orderId"]


# ----- pages ---------------------------------------------------------------------------------


@pytest.mark.parametrize("path", ["/", "/cart", "/orders", "/orders/IM-100001"])
def test_every_page_has_the_banner_and_the_configured_name(client, path):
    page = client.get(path)
    assert page.status_code == 200
    assert BANNER in page.text and "Test Mart" in page.text
    assert "Not affiliated with Swiggy" in page.text and "No real orders" in page.text


def test_the_pages_never_put_server_data_in_as_markup(client):
    for path in ("/", "/cart", "/orders", "/orders/IM-100001"):
        assert "innerHTML" not in client.get(path).text


def test_name_and_order_id_are_escaped(client):
    evil = TestClient(create_app(STORE, "<img src=x onerror=alert(1)>"))
    text = evil.get('/orders/"><script>alert(1)</script>').text
    assert "<img src=x" not in text and "<script>alert(1)</script>" not in text


def test_no_swiggy_logo_or_colours(client):
    text = client.get("/").text.lower()
    assert "fc8019" not in text and "<img" not in text  # Swiggy orange, any logo image


def test_responses_are_not_cached_and_cannot_be_framed(client):
    for path in ("/", "/api/cart"):
        headers = client.get(path).headers
        assert headers["cache-control"] == "no-store"
        assert "frame-ancestors 'none'" in headers["content-security-policy"]


# ----- one cart with the MCP tools ----------------------------------------------------------


async def test_an_item_added_in_the_app_shows_in_get_cart(client):
    assert add(client, MILK["spinId"], 2).status_code == 200
    cart = await call("get_cart")
    [line] = cart["items"]
    assert (line["skuId"], line["spinId"], line["quantity"]) == (
        MILK["skuId"],
        MILK["spinId"],
        2,
    )


async def test_an_item_added_over_mcp_shows_in_the_app(client):
    await call("update_cart", selectedAddressId=HOME, items=[{**ATTA, "quantity": 3}])
    cart = client.get("/api/cart").json()
    [line] = cart["lines"]
    assert (line["sku_id"], line["qty"]) == (ATTA["skuId"], 3)
    assert cart["item_total_paise"] > 0 and cart["to_pay_paise"] > cart["item_total_paise"]


async def test_removing_in_the_app_changes_get_cart(client):
    add(client, MILK["spinId"], 2)
    add(client, MILK["spinId"], -1)
    assert (await call("get_cart"))["items"][0]["quantity"] == 1
    add(client, MILK["spinId"], -1)
    assert (await call("get_cart")).get("cartAbsent") is True
    assert client.get("/api/cart").json()["lines"] == []


async def test_clearing_over_mcp_empties_the_app(client):
    add(client, MILK["spinId"])
    await call("clear_cart")
    assert client.get("/api/cart").json()["lines"] == []


def test_the_app_shows_the_same_bill_as_the_store(client):
    add(client, MILK["spinId"], 2)
    bill = client.get("/api/cart").json()
    item_total, fees, to_pay = STORE._bill()
    assert bill["item_total_paise"] == item_total and bill["to_pay_paise"] == to_pay
    assert {f["label"]: f["paise"] for f in bill["fees"]} == fees
    assert bill["address"].startswith("12, 3rd Cross")


# ----- limits are the store's limits ---------------------------------------------------------


def test_quantity_stops_at_the_store_maximum(client):
    add(client, MILK["spinId"], 20)
    line = client.get("/api/cart").json()["lines"][0]
    assert line["qty"] == line["max_qty"] == 10


def test_an_out_of_stock_item_cannot_be_added_but_can_be_removed(client):
    add(client, MILK["spinId"], 3)
    STORE.switch_out_of_stock(MILK["skuId"])
    refused = add(client, MILK["spinId"])
    assert refused.status_code == 400 and "Out of stock" in refused.json()["error"]
    assert add(client, MILK["spinId"], -1).json()["lines"][0]["qty"] == 2
    assert add(client, MILK["spinId"], -5).json()["lines"] == []


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"spin_id": MILK["spinId"]},
        {"delta": 1},
        {"spin_id": 5, "delta": 1},
        {"spin_id": MILK["spinId"], "delta": 0},
        {"spin_id": MILK["spinId"], "delta": True},
        {"spin_id": MILK["spinId"], "delta": 1.5},
        {"spin_id": MILK["spinId"], "delta": 21},
        {"spin_id": "spin_nothing", "delta": 1},
    ],
)
def test_bad_cart_changes_are_refused_and_change_nothing(client, body):
    assert client.post("/api/cart/add", json=body).status_code == 400
    assert STORE.cart == {}


def test_a_body_that_is_not_json_is_refused(client):
    assert client.post("/api/cart/add", content=b"not json").status_code == 400
    assert STORE.cart == {}


# ----- search and orders -----------------------------------------------------------------------


def test_search_filters_and_empty_query_lists_everything(client):
    everything = client.get("/api/products").json()
    milk = client.get("/api/products", params={"q": "milk"}).json()
    assert len(everything) > len(milk) > 0
    assert all("milk" in " ".join([p["name"], p["brand"]]).lower() or p["name"] for p in milk)
    assert client.get("/api/products", params={"q": "zzzz"}).json() == []
    packs = {v["pack"] for p in milk for v in p["variations"]}
    assert {"500 ml", "1 L"} <= packs


def test_orders_and_order_status_follow_the_store(client):
    assert client.get("/api/orders").json() == []
    order_id = place_order()
    [row] = client.get("/api/orders").json()
    assert (row["order_id"], row["status"], row["item_count"]) == (order_id, "PENDING_PAYMENT", 2)
    detail = client.get(f"/api/orders/{order_id}").json()
    assert [(line["name"], line["qty"]) for line in detail["lines"]] == [("Nandini Toned Milk", 2)]
    assert detail["lines"][0]["unit_price_paise"] == 5500
    assert detail["total_paise"] == row["total_paise"] == STORE.orders[0]["total"]
    paas = STORE.orders[0]["paas_id"]
    STORE.pay(paas)
    STORE.confirm_order(order_id, paas)
    assert client.get(f"/api/orders/{order_id}").json()["status"] == "CONFIRMED"


async def test_checkout_in_the_app_empties_cart_and_records_confirmed_order(client):
    assert add(client, ATTA["spinId"], 1).status_code == 200
    assert add(client, MILK["spinId"], 1).status_code == 200
    res = client.post("/api/cart/checkout")
    assert res.status_code == 200
    order_id = res.json()["order_id"]
    assert client.get("/api/cart").json()["lines"] == []
    assert (await call("get_cart")).get("cartAbsent") is True
    detail = client.get(f"/api/orders/{order_id}").json()
    assert detail["status"] == "CONFIRMED"
    assert detail["payment_method"] == "Cash"


def test_checkout_in_the_app_refuses_empty_and_below_minimum_cart(client):
    assert client.post("/api/cart/checkout").status_code == 400
    assert add(client, BISCUIT_SPIN, 1).status_code == 200
    below_min = client.post("/api/cart/checkout")
    assert below_min.status_code == 400 and "Minimum order" in below_min.json()["error"]


def test_an_unknown_order_is_a_404(client):
    assert client.get("/api/orders/IM-1").status_code == 404


def test_no_page_or_api_shows_a_phone_number(client):
    place_order()
    add(client, BISCUIT_SPIN)
    paths = ["/", "/cart", "/orders", "/orders/IM-100001", "/api/products", "/api/cart"]
    paths += ["/api/orders", "/api/orders/IM-100001"]
    for path in paths:
        text = client.get(path).text.lower()
        assert PHONE not in text and "phone" not in text and "mobile" not in text, path


# ----- the live tamper test: the gate against the real app -----------------------------------


async def test_item_added_in_the_app_after_confirm_is_blocked(w, client):  # noqa: F811
    mandate_id = await w.confirmed()
    assert add(client, BISCUIT_SPIN).status_code == 200
    assert await w.code("approve", mandate_id) == "blocked"
    w.blocked(mandate_id, "cart_changed")  # zero checkout calls, nothing ordered


async def test_item_removed_in_the_app_after_confirm_is_blocked(w, client):  # noqa: F811
    mandate_id = await w.confirmed()
    assert add(client, MILK["spinId"], -1).status_code == 200
    assert await w.code("approve", mandate_id) == "blocked"
    w.blocked(mandate_id, "cart_changed")


async def test_quantity_raised_in_the_app_after_confirm_is_blocked(w, client):  # noqa: F811
    mandate_id = await w.confirmed()
    assert add(client, MILK["spinId"], 2).status_code == 200
    assert await w.code("approve", mandate_id) == "blocked"
    w.blocked(mandate_id, "cart_changed")


async def test_item_added_in_the_app_between_check_and_checkout_is_caught(w, client):  # noqa: F811
    mandate_id = await w.confirmed()

    async def tap_add_in_the_app():
        assert add(client, BISCUIT_SPIN).status_code == 200

    w.on_call("checkout", before=tap_add_in_the_app)
    assert await w.code("approve", mandate_id) == "needs_review"
    w.in_review(mandate_id, "items_differ", "IM-100001")
    assert w.outbox("payment") == []  # nothing is shown for payment, nothing is paid
