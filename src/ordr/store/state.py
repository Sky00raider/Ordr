"""In-memory demo store. One account (the kid's), one server-side cart.

Behaviour copied from Swiggy Instamart's published MCP tools: `update_cart` replaces the whole
cart, `checkout` takes no items and buys whatever is in the cart, UPI orders start in
PENDING_PAYMENT and `confirm_order` completes them, there is no cancel tool.
Our assumptions, not from the docs: unpaid UPI orders fail after 5 minutes, delivery, handling
and small cart fees, the Rs 49 minimum, the duplicate window, and that checkout delivers to the
cart's address.
Delivery stages (PRD v1.5 s. 9C): see `delivery_status`. Swiggy documents `get_delivery_status`
and `track_order` but no stage values, so the stages, their timing and `stage` are ours.
Money is whole paise inside. Rupee values appear only in responses, as the docs show them.
"""

import itertools
import math
import re
import secrets
import threading
import time
from collections.abc import Callable
from decimal import Decimal
from typing import Any

from ordr.store.catalogue import (
    CATEGORIES,
    CATEGORY_LABELS,
    HAMPER_SKU,
    HAMPER_SPIN,
    aisle,
    load_catalogue,
)

MIN_ORDER_PAISE = 4900
DEFAULT_ACCOUNT = "demo-instamart-account"
_ACCOUNT_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
SMALL_CART_FEE_PAISE = 2000
SMALL_CART_UNDER_PAISE = 9900
HANDLING_FEE_PAISE = 500
DELIVERY_FEE_PAISE = 2500
FREE_DELIVERY_FROM_PAISE = 19900
UNPAID_EXPIRY_S = 300
DUPLICATE_WINDOW_S = 600
PAGE_SIZE = 10

# Delivery stages after an order is confirmed (PRD v1.5 s. 9C). Our assumption: Swiggy's docs give
# no stage values. Each stage lasts `stage_seconds` (DELIVERY_STAGE_SECONDS, demo speed).
STAGES = ("PLACED", "PACKED", "OUT_FOR_DELIVERY", "DELIVERED")
STAGE_TEXT = {
    "PLACED": "Order placed",
    "PACKED": "Packed",
    "OUT_FOR_DELIVERY": "Out for delivery",
    "DELIVERED": "Delivered",
}
DELIVERY_STAGE_SECONDS = 20.0
# Minutes the rider is modelled to take. The demo squeezes them into one stage, so "minutes
# left" counts down from this during OUT_FOR_DELIVERY. Our assumption.
OUT_FOR_DELIVERY_MINUTES = 8
DELIVERY_POLL_S = 5

ADDRESSES = [
    {
        "id": "addr_home",
        "addressLine": "12, 3rd Cross, Jayanagar 4th Block, Bengaluru 560011",
        "phoneNumber": "0000000000",
        "addressCategory": "Home",
        "addressTag": "Home",
    },
    {
        "id": "addr_other",
        "addressLine": "Flat 7, Lake View Apartments, HSR Layout, Bengaluru 560102",
        "phoneNumber": "0000000000",
        "addressCategory": "Other",
        "addressTag": "Friend",
    },
]


class StoreError(Exception):
    """Becomes a tool error with this message."""


def rupees(paise: int) -> float:
    return float(Decimal(paise) / 100)


def money(paise: int) -> str:
    return f"{Decimal(paise) / 100:.2f}"


class DemoStore:
    def __init__(
        self,
        clock: Callable[[], float] = time.time,
        stage_seconds: float = DELIVERY_STAGE_SECONDS,
    ) -> None:
        self.clock = clock
        self.stage_seconds = stage_seconds
        # The payment page's https origin (from STORE_APP_URL), for bridgeUrl. Empty: a
        # placeholder bridgeUrl and the payment is made in the chat (simulated UPI PIN).
        self.pay_base = ""
        # True in Razorpay test mode: only a verified Razorpay payment marks an order paid, so
        # the simulated PIN (`pay`) is refused (PRD v1.5 s. 9B).
        self.razorpay_only = False
        self._lock = threading.RLock()
        self.reset()

    # ----- setup and demo switches -------------------------------------------------------

    def reset(self) -> None:
        with self._lock:
            self.products = load_catalogue()
            self.carts: dict[str, dict[str, int]] = {DEFAULT_ACCOUNT: {}}
            self.cart_addresses: dict[str, str] = {DEFAULT_ACCOUNT: "addr_home"}
            self.extra_fee_paise = 0
            self.orders: list[dict[str, Any]] = []
            # The help page's "Request refund" (PRD v1.5 s. 9D): order_id -> line indexes.
            # Demo only: a mark in the store, no money moves, Ordr is never told.
            self.refunds: dict[str, set[int]] = {}
            self._ids = itertools.count(100001)

    def _acct(self, account: str | None = None) -> str:
        name = (account or "").strip() or DEFAULT_ACCOUNT
        if not _ACCOUNT_RE.fullmatch(name):
            raise StoreError(f"Unknown account {account!r}")
        if name not in self.carts:
            self.carts[name] = {}
        if name not in self.cart_addresses:
            self.cart_addresses[name] = "addr_home"
        return name

    @property
    def cart(self) -> dict[str, int]:
        return self.carts[DEFAULT_ACCOUNT]

    @cart.setter
    def cart(self, value: dict[str, int]) -> None:
        self.carts[DEFAULT_ACCOUNT] = value

    @property
    def cart_address_id(self) -> str:
        return self.cart_addresses[DEFAULT_ACCOUNT]

    @cart_address_id.setter
    def cart_address_id(self, value: str) -> None:
        self.cart_addresses[DEFAULT_ACCOUNT] = value

    def app_accounts(self) -> list[str]:
        with self._lock:
            return list(self.carts.keys())

    def switch_add_expensive_item(self) -> None:
        """As if another AI assistant on the same account added a Rs 1,999 item."""
        with self._lock:
            self.cart[HAMPER_SPIN] = self.cart.get(HAMPER_SPIN, 0) + 1

    def switch_change_address(self, address_id: str = "addr_other") -> None:
        with self._lock:
            self._address(address_id)
            self.cart_address_id = address_id

    def switch_extra_fee(self, rupees_: int) -> None:
        """Surge fee on top of the bill. Demo uses 18 and 250. 0 clears it."""
        with self._lock:
            self.extra_fee_paise = int(rupees_) * 100

    def switch_out_of_stock(self, sku_id: str, out: bool = True) -> None:
        with self._lock:
            variation = self._variation_by_sku(sku_id)
            variation["in_stock"] = not out

    def switch_preload_cart(self) -> None:
        """Start with items already in the kid's cart."""
        with self._lock:
            self.cart = {"spin_crunchy_marie_250g": 2, "spin_ff_eggs_12": 1}

    # ----- lookups -----------------------------------------------------------------------

    def _address(self, address_id: str | None) -> dict:
        for address in ADDRESSES:
            if address["id"] == address_id:
                return address
        raise StoreError(f"Unknown addressId {address_id!r}. Use an id from get_addresses.")

    def _find(self, sku_id: str | None, spin_id: str | None) -> tuple[dict, dict] | None:
        for product in self.products:
            for variation in product["variations"]:
                if variation["spin_id"] == spin_id and (
                    sku_id is None or variation["sku_id"] == sku_id
                ):
                    return product, variation
        return None

    def _variation_by_sku(self, sku_id: str) -> dict:
        for product in self.products:
            for variation in product["variations"]:
                if variation["sku_id"] == sku_id:
                    return variation
        raise StoreError(f"Unknown skuId {sku_id!r}")

    def _expire(self) -> None:
        now = self.clock()
        for order in self.orders:
            if (
                order["status"] == "PENDING_PAYMENT"
                and order["payment_status"] == "PENDING"
                and now - order["created_at"] >= UNPAID_EXPIRY_S
            ):
                order["status"] = "FAILED"
                order["payment_status"] = "FAILED"
                order["updated_at"] = now

    # ----- addresses and search ----------------------------------------------------------

    def get_addresses(self) -> dict:
        with self._lock:
            return {
                "addresses": [dict(a) for a in ADDRESSES],
                "pagination": {
                    "page": 1,
                    "pageSize": PAGE_SIZE,
                    "total": len(ADDRESSES),
                    "totalPages": 1,
                    "hasMore": False,
                },
                "resolution": {
                    "defaultAddressId": ADDRESSES[0]["id"],
                    "resolutionSource": "ranked_saved_address",
                    "needsUserClarification": len(ADDRESSES) > 1,
                    "candidateAddressIds": [a["id"] for a in ADDRESSES],
                },
            }

    def _matches(self, tokens: list[str], category: str | None = None) -> list[dict]:
        """Products for a search, best first. Ties keep catalogue order.

        Each word must start a word of the product (name, keyword, brand, category), so "oil"
        finds oils but not "boiled". Only if nothing matches that way does a word count
        anywhere inside the text, as the store did before.
        """
        pool = [p for p in self.products if category is None or aisle(p) == category]
        if not tokens:
            return pool
        hits = [(score, i, p) for i, p in enumerate(pool) if (score := _score(p, tokens))]
        if not hits:
            hits = [(1, i, p) for i, p in enumerate(pool) if all(t in _haystack(p) for t in tokens)]
        hits.sort(key=lambda hit: (not _is_sponsored_in_stock(hit[2]), -hit[0], hit[1]))
        return [p for _, _, p in hits]

    @staticmethod
    def _search_product(product: dict) -> dict:
        variations = [
            {
                "spinId": v["spin_id"],
                "skuId": v["sku_id"],
                "quantityDescription": v["pack"],
                "displayName": f"{product['name']} {v['pack']}",
                "brandName": product["brand"],
                "price": {"mrp": rupees(v["mrp_paise"]), "offerPrice": rupees(v["price_paise"])},
                "isInStockAndAvailable": v["in_stock"],
                "vegClassifier": "VEG" if v.get("veg", True) else "NON_VEG",
                "maxQuantity": v["max_qty"],
            }
            for v in product["variations"]
        ]
        any_stock = any(v["isInStockAndAvailable"] for v in variations)
        return {
            "displayName": product["name"],
            "brand": product["brand"],
            "inStock": any_stock,
            "isAvail": any_stock,
            "sponsored": bool(product.get("sponsored", False)),
            "productId": product["product_id"],
            "parentProductId": product["product_id"],
            "variations": variations,
        }

    def search_products(self, address_id: str | None, query: str, offset: int = 0) -> dict:
        with self._lock:
            if not address_id:
                raise StoreError("addressId is required. Use an id from get_addresses.")
            self._address(address_id)
            tokens = query.lower().split()
            if not tokens:
                raise StoreError("query cannot be empty")
            hits = self._matches(tokens)
            page = hits[offset : offset + PAGE_SIZE]
            categories = {aisle(p) for p in hits}
            similar = [p for p in self.products if aisle(p) in categories and p not in hits]
            if not hits:
                # Nothing matched every word: offer real items that match at least one, so
                # "not in this store" still has close tap choices, never a silent swap.
                similar = _loose_matches(self.products, tokens)
            data: dict[str, Any] = {
                "nextOffset": str(offset + len(page)),
                "products": [self._search_product(p) for p in page],
            }
            if similar:
                data["similarProducts"] = [self._search_product(p) for p in similar[:3]]
            return data

    # ----- cart --------------------------------------------------------------------------

    def _cart_item(self, spin_id: str, qty: int) -> dict:
        found = self._find(None, spin_id)
        assert found, spin_id
        product, v = found
        return {
            "spinId": v["spin_id"],
            "skuId": v["sku_id"],
            "productId": product["product_id"],
            "itemName": product["name"],
            "itemVariant": v["pack"],
            "quantity": qty,
            "isInStockAndAvailable": v["in_stock"],
            "mrp": rupees(v["mrp_paise"]),
            "discountedFinalPrice": rupees(v["price_paise"]),
            "maxQuantity": v["max_qty"],
        }

    def _bill(self, account: str | None = None) -> tuple[int, dict[str, int], int]:
        """Item total of in-stock lines, fee lines, to-pay. All in paise."""
        acct = self._acct(account)
        item_total = 0
        for spin_id, qty in self.carts[acct].items():
            _, v = self._find(None, spin_id)  # type: ignore[misc]
            if v["in_stock"]:
                item_total += v["price_paise"] * qty
        fees: dict[str, int] = {}
        if item_total:
            fees["Delivery fee"] = (
                0 if item_total >= FREE_DELIVERY_FROM_PAISE else DELIVERY_FEE_PAISE
            )
            fees["Handling fee"] = HANDLING_FEE_PAISE
            if item_total < SMALL_CART_UNDER_PAISE:
                fees["Small cart fee"] = SMALL_CART_FEE_PAISE
            if self.extra_fee_paise:
                fees["Surge fee"] = self.extra_fee_paise
        return item_total, fees, item_total + sum(fees.values())

    def _cart_view(self, account: str | None = None) -> dict:
        acct = self._acct(account)
        item_total, fees, to_pay = self._bill(acct)
        items = [self._cart_item(s, q) for s, q in self.carts[acct].items()]
        address = self._address(self.cart_addresses[acct])
        view: dict[str, Any] = {
            "selectedAddress": address["id"],
            "selectedAddressDetails": {
                "id": address["id"],
                "address": address["addressLine"],
                "area": address["addressLine"].split(",")[-2].strip(),
                "name": "Demo account",
                "mobile": address["phoneNumber"],
                "category": address["addressCategory"],
                "city": "Bengaluru",
            },
            "cartTotalAmount": money(to_pay),
            "items": items,
            "billBreakdown": {
                "lineItems": [
                    {"label": "Item total", "value": money(item_total)},
                    *({"label": k, "value": money(v)} for k, v in fees.items()),
                ],
                "toPay": {"label": "To pay", "value": money(to_pay)},
            },
        }
        if not items:
            view["cartAbsent"] = True
            view["cartAbsentReason"] = "Cart is empty"
        else:
            view["cartId"] = "cart_demo_1"
            unserviceable = [i for i in items if not i["isInStockAndAvailable"]]
            if unserviceable:
                view["unserviceableItems"] = unserviceable
            if 0 < item_total < MIN_ORDER_PAISE:
                view["cartWarning"] = {
                    "statusCode": 1001,
                    "message": f"Minimum order value is Rs {MIN_ORDER_PAISE // 100}",
                }
        return view

    def get_cart(self, account: str | None = None) -> dict:
        with self._lock:
            view = self._cart_view(account)
            view["availablePaymentMethods"] = ["UPI"]
            return view

    def update_cart(
        self, address_id: str | None, items: list[dict], account: str | None = None
    ) -> dict:
        """Replaces the whole cart. Whatever was there is gone."""
        with self._lock:
            acct = self._acct(account)
            if address_id is not None:
                self._address(address_id)
            new_cart: dict[str, int] = {}
            removed: list[dict] = []
            reduced: list[dict] = []
            for raw in items:
                spin_id, sku_id, qty = raw.get("spinId"), raw.get("skuId"), raw.get("quantity")
                if not spin_id or not sku_id or not isinstance(qty, int) or isinstance(qty, bool):
                    raise StoreError("Each item needs spinId, skuId and an integer quantity")
                found = self._find(sku_id, spin_id)
                if not found:
                    raise StoreError(
                        f"Unknown item {sku_id}/{spin_id}. Pass ids from search_products."
                    )
                if qty <= 0:
                    continue
                if not found[1]["in_stock"]:
                    removed.append(self._cart_item(spin_id, qty))
                    continue
                total_qty = new_cart.get(spin_id, 0) + qty
                cap = found[1]["max_qty"]
                if total_qty > cap:
                    reduced.append(
                        {
                            "spinId": spin_id,
                            "itemName": found[0]["name"],
                            "requestedQuantity": total_qty,
                            "cappedQuantity": cap,
                            "reason": f"Maximum {cap} per order",
                        }
                    )
                    total_qty = cap
                new_cart[spin_id] = total_qty
            self.carts[acct] = new_cart
            if address_id is not None:
                self.cart_addresses[acct] = address_id
            view = self._cart_view(acct)
            if removed:
                view["removedOutOfStockItems"] = removed
            if reduced:
                view["reducedQuantityItems"] = reduced
            return view

    def clear_cart(self, account: str | None = None) -> dict:
        with self._lock:
            acct = self._acct(account)
            self.carts[acct] = {}
            return {"verified": True}

    # ----- payment and orders ------------------------------------------------------------

    def get_payment_options(self) -> dict:
        with self._lock:
            upi = [
                {
                    "id": "demo_upi://pay/",
                    "displayName": "Demo UPI app",
                    "kind": "intent",
                    "groupName": "UPI",
                    "enabled": True,
                }
            ]
            _, _, to_pay = self._bill()
            return {
                "platforms": {"mobile": {"groupName": "UPI", "methods": upi}},
                "agenticPaymentEligible": True,
                "allMethods": upi,
                "paymentAmount": money(to_pay) if to_pay else None,
                "placeOrderToolName": "checkout",
            }

    def _lines_key(self, order: dict) -> dict[str, int]:
        return {line["skuId"]: line["quantity"] for line in order["lines"]}

    def checkout(
        self,
        address_id: str,
        payment_method: str | None = None,
        intent_app: str | None = None,
        generate_upi_qr: bool | None = None,
        confirm_duplicate: bool | None = None,
        account: str | None = None,
    ) -> dict:
        """Buys whatever is in the server-side cart. Takes no items."""
        with self._lock:
            acct = self._acct(account)
            self._expire()
            self._address(address_id)
            method = (payment_method or "UPI").strip()
            if method.upper() == "UPI":
                method = "UPI"
            elif method.upper() in ("CASH", "COD"):
                method = "Cash"
            else:
                raise StoreError(f"Unsupported paymentMethod {payment_method!r}")
            cart = self.carts[acct]
            if not cart:
                raise StoreError("Cart is empty")
            lines = [self._cart_item(s, q) for s, q in cart.items()]
            if any(not line["isInStockAndAvailable"] for line in lines):
                raise StoreError("Some items are out of stock. Refresh the cart.")
            item_total, fees, to_pay = self._bill(acct)
            if item_total < MIN_ORDER_PAISE:
                raise StoreError(f"Minimum order value is Rs {MIN_ORDER_PAISE // 100}")
            now = self.clock()
            wanted = {line["skuId"]: line["quantity"] for line in lines}
            for old in self.orders:
                recent = now - old["created_at"] < DUPLICATE_WINDOW_S
                if (
                    recent
                    and old.get("account", DEFAULT_ACCOUNT) == acct
                    and old["status"] != "FAILED"
                    and self._lines_key(old) == wanted
                ):
                    if not confirm_duplicate:
                        raise StoreError(
                            "DUPLICATE_ORDER: probable duplicate of a recent order. Re-checkout "
                            "with confirmDuplicate=true only if the user confirms."
                        )
                    break
            address = self._address(
                self.cart_addresses[acct]
            )  # the cart's address, not the argument
            n = next(self._ids)
            order = {
                "order_id": f"IM-{n}",
                "account": acct,
                # Random: the payment page is /pay/<paasId>, so it must not be guessable.
                "paas_id": f"paas{secrets.token_hex(8)}",
                "transaction_id": f"txn{n}",
                "status": "PENDING_PAYMENT" if method == "UPI" else "CONFIRMED",
                "payment_status": "PENDING" if method == "UPI" else "COD",
                "payment_method": method,
                "razorpay_order_id": None,  # made by the payment page in Razorpay mode
                "created_at": now,
                "updated_at": now,
                # Delivery stages count from here. A Cash order is confirmed when placed.
                "confirmed_at": None if method == "UPI" else now,
                "lines": lines,
                "item_total": item_total,
                "fees": fees,
                "total": to_pay,
                "address": address,
            }
            self.orders.append(order)
            self.carts[acct] = {}
            common = {
                "orderId": order["order_id"],
                "addressId": address["id"],
                "cartTotal": rupees(to_pay),
                "deliveryAddress": address["addressLine"],
                "deliveryLabel": address["addressTag"],
            }
            if method != "UPI":
                return {**common, "status": "CONFIRMED", "paymentMethod": "Cash"}
            return {
                **common,
                "transactionId": order["transaction_id"],
                "paasId": order["paas_id"],
                "upiIntentUrl": (
                    f"upi://pay?pa=demo@upi&pn=Demo%20Store&am={money(to_pay)}"
                    f"&tr={order['transaction_id']}&cu=INR"
                ),
                "bridgeUrl": f"{self.pay_base or 'https://demo-store.invalid'}"
                f"/pay/{order['paas_id']}",
                "isQrFlow": bool(generate_upi_qr),
                "pollingIntervalInMs": 3000,
                "maxTimeToPollForInMs": UNPAID_EXPIRY_S * 1000,
                "paymentMethod": "UPI",
                "status": "PENDING_PAYMENT",
            }

    def _order_by_paas(self, paas_id: str) -> dict:
        for order in self.orders:
            if order["paas_id"] == paas_id:
                return order
        raise StoreError(f"Unknown paasId {paas_id!r}")

    def check_payment_status(self, paas_id: str, order_id: str | None = None) -> dict:
        with self._lock:
            self._expire()
            order = self._order_by_paas(paas_id)
            if order_id and order_id != order["order_id"]:
                raise StoreError("orderId does not match paasId")
            status = {"PENDING": "PENDING", "SUCCESS": "SUCCESS", "FAILED": "FAILED"}[
                order["payment_status"]
            ]
            data: dict[str, Any] = {
                "paasId": paas_id,
                "status": status,
                "terminal": status != "PENDING",
                "isTerminalSuccess": status == "SUCCESS",
                "isTerminalFailure": status == "FAILED",
                "orderId": order["order_id"],
                "orderStatus": order["status"],
                "cartTotal": rupees(order["total"]),
                "addressId": order["address"]["id"],
            }
            if order["status"] == "CONFIRMED" and status == "SUCCESS":
                data["confirmed"] = True
            return data

    def _pending(self, paas_id: str) -> dict:
        order = self._order_by_paas(paas_id)
        if order["status"] != "PENDING_PAYMENT" or order["payment_status"] != "PENDING":
            raise StoreError("Payment is not pending (already paid, expired or not UPI)")
        return order

    def _mark_paid(self, order: dict) -> dict:
        order["payment_status"] = "SUCCESS"
        order["updated_at"] = self.clock()
        return {"paasId": order["paas_id"], "orderId": order["order_id"], "status": "SUCCESS"}

    def pay(self, paas_id: str) -> dict:
        """Simulated UPI PIN (the chat's demo route and the payment page without keys). Marks
        the payment SUCCESS. The order stays PENDING_PAYMENT until confirm_order. Not an MCP
        tool. Refused in Razorpay mode."""
        with self._lock:
            self._expire()
            if self.razorpay_only:
                raise StoreError("Pay on the store's payment page (Razorpay test mode)")
            return self._mark_paid(self._pending(paas_id))

    # ----- payment page (PRD v1.5 s. 9B) ------------------------------------------------
    # Amount, items and order id always come from the store order, never from the page.

    def pay_view(self, paas_id: str) -> dict:
        """What the payment page shows. Raises StoreError for an unknown paasId."""
        with self._lock:
            self._expire()
            order = self._order_by_paas(paas_id)
            if order["payment_method"] != "UPI":
                raise StoreError(f"Unknown paasId {paas_id!r}")
            left = UNPAID_EXPIRY_S - (self.clock() - order["created_at"])
            return {
                "paas_id": paas_id,
                "order_id": order["order_id"],
                "payment_status": order["payment_status"],
                "order_status": order["status"],
                "total_paise": order["total"],
                "item_total_paise": order["item_total"],
                "fees": [{"label": k, "paise": v} for k, v in order["fees"].items()],
                "lines": [
                    {"name": ln["itemName"], "pack": ln["itemVariant"], "qty": ln["quantity"]}
                    for ln in order["lines"]
                ],
                "seconds_left": max(0, math.floor(left))
                if order["payment_status"] == "PENDING"
                else 0,
            }

    def razorpay_target(self, paas_id: str) -> tuple[str, int, str | None]:
        """(store order id, amount in paise, Razorpay order id or None) for a pending payment."""
        with self._lock:
            self._expire()
            order = self._pending(paas_id)
            return order["order_id"], order["total"], order["razorpay_order_id"]

    def attach_razorpay_order(self, paas_id: str, amount_paise: int, rzp_order_id: str) -> str:
        """Keep the Razorpay order made for this payment. The first one wins: a second page
        load that raced this one gets the same id. Refused if the amount is not the store's."""
        with self._lock:
            self._expire()
            order = self._pending(paas_id)
            if amount_paise != order["total"]:
                raise StoreError("Razorpay order amount is not the store's total")
            if order["razorpay_order_id"] is None:
                order["razorpay_order_id"] = rzp_order_id
            return order["razorpay_order_id"]

    def pay_razorpay(self, paas_id: str, rzp_order_id: str, amount_paise: int) -> dict:
        """Mark paid after the page verified a Razorpay payment for `rzp_order_id` and
        `amount_paise`. Checked again here, under the lock, against the store order."""
        with self._lock:
            self._expire()
            order = self._pending(paas_id)
            if order["razorpay_order_id"] is None or order["razorpay_order_id"] != rzp_order_id:
                raise StoreError("Razorpay order does not match this payment")
            if amount_paise != order["total"]:
                raise StoreError("Paid amount is not the store's total")
            return self._mark_paid(order)

    def confirm_order(self, order_id: str, paas_id: str, transaction_id: str | None = None) -> dict:
        """Completes an order, but only if its payment is SUCCESS. Otherwise result "failed"
        and the order is left as it was."""
        with self._lock:
            self._expire()
            order = self._order_by_paas(paas_id)
            if order_id != order["order_id"]:
                raise StoreError("orderId does not match paasId")
            if order["payment_status"] == "SUCCESS" and order["status"] == "PENDING_PAYMENT":
                order["status"] = "CONFIRMED"
                order["updated_at"] = self.clock()
                order["confirmed_at"] = order["updated_at"]
            paid = order["payment_status"] == "SUCCESS"
            result = "success" if paid else "failed"
            return {
                "orderId": order["order_id"],
                "paasId": paas_id,
                "orderStatus": order["status"],
                "result": result,
            }

    # ----- delivery stages (PRD v1.5 s. 9C) ----------------------------------------------

    def _stage(self, order: dict) -> tuple[str, int | None, float] | None:
        """(stage, minutes left, delivered at) for a confirmed order, else None. Worked out from
        the clock, so there is no timer thread. Minutes left only while OUT_FOR_DELIVERY."""
        if order["status"] != "CONFIRMED" or order.get("confirmed_at") is None:
            return None
        step = self.stage_seconds
        start = order["confirmed_at"]
        elapsed = max(0.0, self.clock() - start)
        index = min(int(elapsed // step), len(STAGES) - 1)
        stage = STAGES[index]
        delivered_at = start + step * (len(STAGES) - 1)
        minutes = None
        if stage == "OUT_FOR_DELIVERY":
            share = (delivered_at - self.clock()) / step
            minutes = max(1, math.ceil(OUT_FOR_DELIVERY_MINUTES * share))
        return stage, minutes, delivered_at

    def get_delivery_status(self, order_id: str, address_id: str) -> dict:
        """Shaped like Swiggy's documented `get_delivery_status` (orderId, addressId; deliveryBy,
        serverNow, etaText, cancelled, delivered, disabled, statusText, pollIntervalSec).
        Our additions, not in the docs: `stage` (one of STAGES, or null before confirmation)
        and `etaMinutes` (as in `track_order`'s status.etaMinutes; only out for delivery)."""
        with self._lock:
            self._expire()
            order = self._order_by_id(order_id)
            if order["address"]["id"] != address_id:
                raise StoreError("addressId does not match the order")
            now = self.clock()
            found = self._stage(order)
            stage, minutes, delivered_at = found if found else (None, None, None)
            if stage is not None:
                text = STAGE_TEXT[stage]
            elif order["status"] == "FAILED":
                text = "Cancelled"
            else:
                text = "Waiting for payment"
            eta = None
            if minutes is not None:
                eta = f"{minutes} min"
            return {
                "orderId": order["order_id"],
                "deliveryBy": None if delivered_at is None else int(delivered_at * 1000),
                "serverNow": int(now * 1000),
                "etaText": eta,
                "cancelled": order["status"] == "FAILED",
                "delivered": stage == "DELIVERED",
                "disabled": False,
                "statusText": text,
                "pollIntervalSec": DELIVERY_POLL_S,
                "stage": stage,
                "etaMinutes": minutes,
            }

    def _order_by_id(self, order_id: str) -> dict:
        for order in self.orders:
            if order["order_id"] == order_id:
                return order
        raise StoreError(f"Unknown orderId {order_id!r}")

    def get_orders(
        self,
        count: int = 10,
        order_type: str | None = None,
        active_only: bool = False,
        account: str | None = None,
    ) -> dict:
        with self._lock:
            self._expire()
            if order_type not in (None, "INSTAMART"):
                return {"orders": [], "hasMore": False}
            filter_acct = self._acct(account) if account is not None else None
            rows = []
            for order in reversed(self.orders):
                if filter_acct is not None and order.get("account", DEFAULT_ACCOUNT) != filter_acct:
                    continue
                found = self._stage(order)
                stage = found[0] if found else None
                active = order["status"] in ("PENDING_PAYMENT", "CONFIRMED") and (
                    stage != "DELIVERED"
                )
                if active_only and not active:
                    continue
                fees = order["fees"]
                # `status` stays the order's state (the gate checks CONFIRMED). The docs give
                # no values for currentStatus or statusMessage: the delivery stage there is ours.
                delivery: dict[str, Any] = {}
                if found:
                    delivery = {
                        "currentStatus": stage,
                        "statusMessage": STAGE_TEXT[stage],
                    }
                    if stage != "DELIVERED":
                        delivery["estimatedDeliveryTime"] = _iso(found[2])
                rows.append(
                    {
                        "orderId": order["order_id"],
                        "status": order["status"],
                        "createdAt": _iso(order["created_at"]),
                        "updatedAt": _iso(order["updated_at"]),
                        "itemCount": sum(line["quantity"] for line in order["lines"]),
                        "totalAmount": rupees(order["total"]),
                        "deliveryAddress": {
                            "id": order["address"]["id"],
                            "addressLine": order["address"]["addressLine"],
                            "phoneNumber": order["address"]["phoneNumber"],
                        },
                        "paymentMethod": order["payment_method"],
                        "orderType": "INSTAMART",
                        "isActive": active,
                        "currentStatus": order["status"],
                        "historyStatus": order["status"],
                        "storeName": "Demo store",
                        "items": [
                            {
                                "name": f"{line['itemName']} {line['itemVariant']}",
                                "quantity": line["quantity"],
                                "itemId": line["skuId"],
                            }
                            for line in order["lines"]
                        ],
                        "billDetails": {
                            "itemTotal": rupees(order["item_total"]),
                            "deliveryFee": rupees(
                                fees.get("Delivery fee", 0) + fees.get("Surge fee", 0)
                            ),
                            "packagingFee": rupees(fees.get("Handling fee", 0)),
                            "grandTotal": rupees(order["total"]),
                        },
                        "paymentStatus": order["payment_status"],
                        **delivery,
                    }
                )
            return {"orders": rows[:count], "hasMore": len(rows) > count}

    # ----- store app: what the web pages read and change ---------------------------------
    # The same cart, orders and lock as the MCP tools. Money stays in paise; the pages format it.

    def app_products(self, query: str = "", category: str | None = None) -> list[dict]:
        """Catalogue for the store app, best match first. An empty query lists everything."""
        with self._lock:
            return [_app_product(p) for p in self._matches(query.lower().split(), category)]

    def app_categories(self) -> list[dict]:
        """Aisles with how many products each has, in display order."""
        with self._lock:
            counts: dict[str, int] = {}
            for p in self.products:
                counts[aisle(p)] = counts.get(aisle(p), 0) + 1
            return [
                {"key": key, "label": label, "icon": icon, "count": counts[key]}
                for key, label, icon in CATEGORIES
                if counts.get(key)
            ]

    def app_cart(self, account: str | None = None) -> dict:
        with self._lock:
            acct = self._acct(account)
            item_total, fees, to_pay = self._bill(acct)
            lines = []
            for spin_id, qty in self.carts[acct].items():
                product, v = self._find(None, spin_id)  # type: ignore[misc]
                lines.append(
                    {
                        "spin_id": spin_id,
                        "sku_id": v["sku_id"],
                        "name": product["name"],
                        "pack": v["pack"],
                        "qty": qty,
                        "unit_price_paise": v["price_paise"],
                        "in_stock": v["in_stock"],
                        "max_qty": v["max_qty"],
                        "mrp_paise": v["mrp_paise"],
                        "category": aisle(product),
                    }
                )
            mrp_total = sum(line["mrp_paise"] * line["qty"] for line in lines if line["in_stock"])
            return {
                "account": acct,
                "lines": lines,
                "item_total_paise": item_total,
                "mrp_total_paise": mrp_total,
                "fees": [{"label": k, "paise": v} for k, v in fees.items()],
                "to_pay_paise": to_pay,
                "address": self._address(self.cart_addresses[acct])["addressLine"],
                "min_order_paise": MIN_ORDER_PAISE,
                "free_delivery_from_paise": FREE_DELIVERY_FROM_PAISE,
                "small_cart_under_paise": SMALL_CART_UNDER_PAISE,
            }

    def app_adjust(self, spin_id: str, delta: int, account: str | None = None) -> dict:
        """Add or remove units, as the cart page's buttons do. Same limits as update_cart."""
        with self._lock:
            acct = self._acct(account)
            found = self._find(None, spin_id)
            if not found:
                raise StoreError(f"Unknown item {spin_id!r}")
            _, v = found
            if delta > 0 and not v["in_stock"]:
                raise StoreError("Out of stock")
            cart = self.carts[acct]
            qty = min(cart.get(spin_id, 0) + delta, v["max_qty"])
            if qty <= 0:
                cart.pop(spin_id, None)
            else:
                cart[spin_id] = qty
            return self.app_cart(acct)

    def app_checkout(self, account: str | None = None) -> dict:
        """Checkout from the store web app. Places a demo Cash order and empties the cart."""
        with self._lock:
            acct = self._acct(account)
            placed = self.checkout(
                self.cart_addresses[acct],
                payment_method="Cash",
                confirm_duplicate=True,
                account=acct,
            )
            return {"order_id": placed["orderId"]}

    def _app_order(self, order: dict, *, full: bool) -> dict:
        view: dict[str, Any] = {
            "order_id": order["order_id"],
            "status": order["status"],
            "payment_status": order["payment_status"],
            "payment_method": order["payment_method"],
            "created_at": order["created_at"],
            "updated_at": order["updated_at"],
            "item_count": sum(line["quantity"] for line in order["lines"]),
            "total_paise": order["total"],
        }
        found = self._stage(order)
        view["stage"] = found[0] if found else None
        view["minutes_left"] = found[1] if found else None
        if full:
            asked = self.refunds.get(order["order_id"], set())
            view["lines"] = [
                {
                    "name": line["itemName"],
                    "pack": line["itemVariant"],
                    "qty": line["quantity"],
                    "unit_price_paise": round(line["discountedFinalPrice"] * 100),
                    "refund_requested": i in asked,
                }
                for i, line in enumerate(order["lines"])
            ]
            view["item_total_paise"] = order["item_total"]
            view["fees"] = [{"label": k, "paise": v} for k, v in order["fees"].items()]
            view["address"] = order["address"]["addressLine"]
        return view

    def app_orders(self, account: str | None = None) -> list[dict]:
        with self._lock:
            self._expire()
            filter_acct = self._acct(account) if account is not None else None
            return [
                self._app_order(o, full=False)
                for o in reversed(self.orders)
                if filter_acct is None or o.get("account", DEFAULT_ACCOUNT) == filter_acct
            ]

    def app_order(self, order_id: str) -> dict:
        with self._lock:
            self._expire()
            for order in self.orders:
                if order["order_id"] == order_id:
                    return self._app_order(order, full=True)
            raise StoreError(f"Unknown order {order_id!r}")

    def app_request_refund(self, order_id: str, line: int) -> dict:
        """The help page's "Request refund" for one line of a paid order (PRD v1.5 s. 9D).
        Demo only: marks "Refund requested" in the store. No money moves and no Ordr call.
        Asking twice changes nothing."""
        with self._lock:
            self._expire()
            for order in self.orders:
                if order["order_id"] != order_id:
                    continue
                if order["status"] != "CONFIRMED":
                    raise StoreError("Only a paid order can have a refund request.")
                if not 0 <= line < len(order["lines"]):
                    raise StoreError("No such item in this order.")
                self.refunds.setdefault(order_id, set()).add(line)
                return self._app_order(order, full=True)
            raise StoreError(f"Unknown order {order_id!r}")


# Words split on spaces and punctuation only, so Kannada vowel signs stay inside their word.
_SPLIT = re.compile(r"[\s,.()'&%/+-]+")


def _words(text: str) -> list[str]:
    return [w for w in _SPLIT.split(text.lower()) if w]


def _haystack(product: dict) -> str:
    label = CATEGORY_LABELS.get(aisle(product), "")
    parts = [product["name"], product["brand"], product["category"], label, *product["keywords"]]
    return " ".join(parts).lower()


def _destem(token: str) -> str:
    """A rough singular for a simple English plural ("onions", "tomatoes", "eggs"), so a
    plural query still finds a singular catalogue word. Matching only: never shown or stored.
    Short words are left alone so real words ending in s ("gas", "rice") are not cut."""
    if len(token) > 4 and token.endswith("ies"):
        return token[:-3] + "y"
    if len(token) > 4 and token.endswith("es"):
        return token[:-2]
    if len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
        return token[:-1]
    return token


def _score(product: dict, tokens: list[str]) -> int:
    """0 unless every word starts a word of the product. Name beats keyword beats the rest."""
    name = _words(product["name"])
    keywords = [_words(k) for k in product["keywords"]]
    keyword_words = [w for k in keywords for w in k]
    # Not the aisle label: "atta" must not find all of "Atta, Rice and Dal". The label only
    # counts in the fallback, so "spices" still finds the masala aisle.
    other = _words(f"{product['brand']} {product['category']}")
    total = 0
    for token in tokens:
        forms = {token, _destem(token)}
        if any(w.startswith(t) for w in name for t in forms):
            total += 3
        elif any(w.startswith(t) for w in keyword_words for t in forms):
            total += 2
        elif any(w.startswith(t) for w in other for t in forms):
            total += 1
        else:
            return 0
    if tokens in keywords:  # the whole query is one of its keywords, e.g. "toor dal"
        total += 2
    return total


def _loose_matches(products: list[dict], tokens: list[str]) -> list[dict]:
    """Products matching at least one word, best first. Used only when nothing matches every
    word, to offer a judge-proof "not in this store" a few close real items to tap: never
    added to the cart on its own (PRD v1.5 s. 9E)."""
    scored = [
        (best, i, p)
        for i, p in enumerate(products)
        if (best := max((_score(p, [token]) for token in tokens), default=0))
    ]
    scored.sort(key=lambda hit: (-hit[0], hit[1]))
    return [p for _, _, p in scored]


def _is_sponsored_in_stock(product: dict) -> bool:
    return bool(product.get("sponsored")) and any(
        v.get("in_stock", True) for v in product["variations"]
    )


def _app_product(p: dict) -> dict:
    keys = ("sku_id", "spin_id", "pack", "mrp_paise", "price_paise", "max_qty", "in_stock")
    variations = []
    for v in p["variations"]:
        off = 0
        if v["mrp_paise"] > v["price_paise"]:
            off = (v["mrp_paise"] - v["price_paise"]) * 100 // v["mrp_paise"]
        variations.append({**{k: v[k] for k in keys}, "discount_pct": off})
    return {
        "product_id": p["product_id"],
        "name": p["name"],
        "brand": p["brand"],
        "category": aisle(p),
        "veg": all(v.get("veg", True) for v in p["variations"]),
        "sponsored": bool(p.get("sponsored", False)),
        "variations": variations,
    }


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


__all__ = ["HAMPER_SKU", "DemoStore", "StoreError", "money", "rupees"]
