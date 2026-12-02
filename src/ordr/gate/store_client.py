"""Async adapter over the store's MCP tools (TRD section 5: "Convert money once, here").

Money leaves this file as whole paise. Anything missing, mistyped or odd raises StoreUnavailable,
so the gate never works from a half-read store response. Only `actions.py` may call `checkout`.
Paying is not here. The simulated UPI PIN is in `upi.py`.
"""

import asyncio
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from fastmcp import Client

from ordr.contracts import Cart, CartLine
from ordr.gate.messages import MAX_ORDER_ID
from ordr.untrusted import clean_product_text, question_problem

STORE_ID = "demo-instamart"
DEFAULT_ACCOUNT = "demo-instamart-account"
ITEM_TOTAL_LABEL = "Item total"
UPI = "UPI"
CASH = "Cash"
PENDING_PAYMENT = "PENDING_PAYMENT"
ORDERS_READ = 50
PAYMENT_STATUSES = frozenset({"PENDING", "SUCCESS", "FAILED"})
# Delivery stages, in order (PRD v1.5 s. 9C). The demo store's values: Swiggy documents none.
DELIVERY_STAGES = ("PLACED", "PACKED", "OUT_FOR_DELIVERY", "DELIVERED")
MAX_ETA_MINUTES = 600


class StoreUnavailable(Exception):
    """The store failed, timed out, refused, or answered in a shape we do not trust."""

    duplicate = False  # the store refused a probable duplicate (DUPLICATE_ORDER)


@dataclass(frozen=True)
class StoreProduct:
    """One buyable variation from a search. This is what the gate remembers as "seen"."""

    sku_id: str
    spin_id: str
    name: str
    brand: str
    pack: str
    price_paise: int
    in_stock: bool
    max_qty: int
    sponsored: bool = False


@dataclass(frozen=True)
class Placed:
    """What checkout returned for a UPI order waiting for payment."""

    order_id: str
    paas_id: str
    total_paise: int


@dataclass(frozen=True)
class PlacedCod:
    """What checkout returned for a Cash on Delivery order (confirmed immediately)."""

    order_id: str
    total_paise: int


@dataclass(frozen=True)
class StoreOrder:
    """One order as get_orders shows it. It has no spinId (TRD section 5)."""

    order_id: str
    status: str
    payment_status: str
    payment_method: str
    items: tuple[tuple[str, int], ...]  # (sku_id, qty), merged and sorted
    address_id: str
    address_text: str
    total_paise: int
    current_status: str | None = None
    status_message: str | None = None


@dataclass(frozen=True)
class PaymentStatus:
    status: str
    order_status: str
    total_paise: int

    @property
    def success(self) -> bool:
        return self.status == "SUCCESS"

    @property
    def failed(self) -> bool:
        """The store says both the payment and the order are dead. Nothing less is UNPAID."""
        return self.status == "FAILED" and self.order_status in ("FAILED", "CANCELLED")


@dataclass(frozen=True)
class Delivery:
    """Where a confirmed order is. `minutes_left` only while OUT_FOR_DELIVERY."""

    stage: str
    minutes_left: int | None
    detail: str | None = None

    @property
    def rank(self) -> int:
        return DELIVERY_STAGES.index(self.stage)


# ----- parsing helpers ---------------------------------------------------------------------


def _fail(what: str) -> StoreUnavailable:
    return StoreUnavailable(f"odd store response: {what}")


def _dict(value: Any, what: str) -> dict:
    if not isinstance(value, dict):
        raise _fail(what)
    return value


def _list(value: Any, what: str) -> list:
    if not isinstance(value, list):
        raise _fail(what)
    return value


def _text(value: Any, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _fail(what)
    return value


def _whole(value: Any, what: str, *, minimum: int = 0) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        raise _fail(what)
    return value


def _flag(value: Any, what: str) -> bool:
    if not isinstance(value, bool):
        raise _fail(what)
    return value


def paise(value: Any, what: str = "money") -> int:
    """Rupees as the store shows them (number or text) to whole paise, exactly. Never a float."""
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        raise _fail(what)
    try:
        amount = Decimal(str(value).strip()) * 100
    except InvalidOperation:
        raise _fail(what) from None
    if not amount.is_finite() or amount != amount.to_integral_value() or amount < 0:
        raise _fail(what)
    return int(amount)


def parse_cart(data: dict) -> Cart:
    """Build a Cart from a get_cart or update_cart view."""
    details = _dict(data.get("selectedAddressDetails"), "address details")
    items = _list(data.get("items"), "items")
    lines: list[CartLine] = []
    in_stock = True
    for raw in items:
        item = _dict(raw, "cart item")
        stocked = _flag(item.get("isInStockAndAvailable"), "stock flag")
        lines.append(
            CartLine(
                sku_id=_text(item.get("skuId"), "skuId"),
                spin_id=_text(item.get("spinId"), "spinId"),
                qty=_whole(item.get("quantity"), "quantity", minimum=1),
                name=_text(item.get("itemName"), "itemName"),
                pack=_text(item.get("itemVariant"), "itemVariant"),
                unit_price_paise=paise(item.get("discountedFinalPrice"), "line price"),
                in_stock=stocked,
            )
        )
        in_stock = in_stock and stocked
    bill = _dict(data.get("billBreakdown"), "bill")
    fees: dict[str, int] = {}
    for raw in _list(bill.get("lineItems"), "bill lines"):
        row = _dict(raw, "bill line")
        label = _text(row.get("label"), "bill label")
        if label != ITEM_TOTAL_LABEL:
            fees[label] = paise(row.get("value"), "fee")
    return Cart(
        lines=tuple(lines),
        total_paise=paise(data.get("cartTotalAmount"), "cart total"),
        address_id=_text(data.get("selectedAddress"), "address id"),
        address_text=_text(details.get("address"), "address text"),
        fees_paise=fees,
        all_in_stock=in_stock,
        # No unserviceable items and no cart warning (such as the minimum order value).
        serviceable=not data.get("unserviceableItems") and not data.get("cartWarning"),
        below_minimum=_below_minimum(data.get("cartWarning")),
    )


MIN_ORDER_WARNING = 1001  # the store's cartWarning statusCode for "Minimum order value is Rs 99"


def _below_minimum(warning: Any) -> bool:
    """True only for the store's minimum-order warning. Any other warning stays unserviceable."""
    if not isinstance(warning, dict):
        return False
    message = warning.get("message")
    return warning.get("statusCode") == MIN_ORDER_WARNING or (
        isinstance(message, str) and "minimum order" in message.lower()
    )


def parse_addresses(data: dict) -> list[tuple[str, str]]:
    """(address id, address text) in the order the store gives them. Text is kept exactly."""
    out: list[tuple[str, str]] = []
    for raw in _list(data.get("addresses"), "addresses"):
        address = _dict(raw, "address")
        out.append(
            (
                _text(address.get("id"), "address id"),
                _text(address.get("addressLine"), "addressLine"),
            )
        )
    return out


def parse_products(data: dict) -> list[StoreProduct]:
    out: list[StoreProduct] = []
    for raw in _list(data.get("products"), "products"):
        product = _dict(raw, "product")
        brand = _text(product.get("brand"), "brand")
        raw_sponsored = product.get("sponsored")
        sponsored = False if raw_sponsored is None else _flag(raw_sponsored, "sponsored")
        for raw_variation in _list(product.get("variations"), "variations"):
            v = _dict(raw_variation, "variation")
            price = _dict(v.get("price"), "price")
            out.append(
                StoreProduct(
                    sku_id=_text(v.get("skuId"), "skuId"),
                    spin_id=_text(v.get("spinId"), "spinId"),
                    name=_text(v.get("displayName"), "displayName"),
                    brand=_text(v.get("brandName", brand), "brandName"),
                    pack=_text(v.get("quantityDescription"), "pack"),
                    price_paise=paise(price.get("offerPrice"), "offer price"),
                    in_stock=_flag(v.get("isInStockAndAvailable"), "stock flag"),
                    max_qty=_whole(v.get("maxQuantity"), "maxQuantity"),
                    sponsored=sponsored,
                )
            )
    return out


def _same(value: Any, expected: str, what: str) -> None:
    if value != expected:
        raise _fail(what)


def parse_checkout(data: dict) -> Placed:
    """Only a UPI order that is waiting for payment is accepted."""
    _same(data.get("paymentMethod"), UPI, "payment method")
    _same(data.get("status"), PENDING_PAYMENT, "checkout status")
    order_id = _text(data.get("orderId"), "orderId")
    if len(" ".join(order_id.split())) > MAX_ORDER_ID:
        raise _fail("orderId is too long")  # the payment message must fit
    return Placed(
        order_id=order_id,
        paas_id=_text(data.get("paasId"), "paasId"),
        total_paise=paise(data.get("cartTotal"), "checkout total"),
    )


def parse_checkout_cod(data: dict) -> PlacedCod:
    """Only a Cash on Delivery order that is confirmed is accepted."""
    _same(data.get("paymentMethod"), CASH, "payment method")
    _same(data.get("status"), "CONFIRMED", "checkout status")
    order_id = _text(data.get("orderId"), "orderId")
    if len(" ".join(order_id.split())) > MAX_ORDER_ID:
        raise _fail("orderId is too long")
    return PlacedCod(order_id=order_id, total_paise=paise(data.get("cartTotal"), "checkout total"))


def _acct_args(account: str | None) -> dict[str, Any]:
    if account and account != DEFAULT_ACCOUNT:
        return {"account": account}
    return {}


def parse_orders(data: dict) -> list[StoreOrder]:
    out: list[StoreOrder] = []
    for raw in _list(data.get("orders"), "orders"):
        order = _dict(raw, "order")
        address = _dict(order.get("deliveryAddress"), "delivery address")
        items: Counter[str] = Counter()
        for raw_item in _list(order.get("items"), "order items"):
            line = _dict(raw_item, "order item")
            items[_text(line.get("itemId"), "itemId")] += _whole(
                line.get("quantity"), "order quantity", minimum=1
            )
        if _whole(order.get("itemCount"), "itemCount") != items.total():
            raise _fail("itemCount")
        raw_cur = order.get("currentStatus")
        raw_msg = order.get("statusMessage")
        out.append(
            StoreOrder(
                order_id=_text(order.get("orderId"), "orderId"),
                status=_text(order.get("status"), "order status"),
                payment_status=_text(order.get("paymentStatus"), "payment status"),
                payment_method=_text(order.get("paymentMethod"), "payment method"),
                items=tuple(sorted(items.items())),
                address_id=_text(address.get("id"), "order address id"),
                address_text=_text(address.get("addressLine"), "order address"),
                total_paise=paise(order.get("totalAmount"), "order total"),
                current_status=raw_cur.strip()
                if isinstance(raw_cur, str) and raw_cur.strip()
                else None,
                status_message=raw_msg.strip()
                if isinstance(raw_msg, str) and raw_msg.strip()
                else None,
            )
        )
    if len({order.order_id for order in out}) != len(out):
        raise _fail("repeated order id")
    return out


def parse_payment_status(data: dict, order_id: str, paas_id: str) -> PaymentStatus:
    _same(data.get("orderId"), order_id, "orderId")
    _same(data.get("paasId"), paas_id, "paasId")
    status = _text(data.get("status"), "payment status")
    if status not in PAYMENT_STATUSES:
        raise _fail("payment status")
    for name, expected in (
        ("terminal", status != "PENDING"),
        ("isTerminalSuccess", status == "SUCCESS"),
        ("isTerminalFailure", status == "FAILED"),
    ):
        if _flag(data.get(name), name) is not expected:
            raise _fail(name)
    return PaymentStatus(
        status=status,
        order_status=_text(data.get("orderStatus"), "order status"),
        total_paise=paise(data.get("cartTotal"), "payment total"),
    )


_ETA_NUM = re.compile(r"\b(\d{1,3})\s*(?:min|mins|minute|minutes)\b", re.IGNORECASE)


def _infer_stage(text: str) -> str | None:
    """Map free-form Swiggy status text to one of DELIVERY_STAGES, or None."""
    low = " ".join(text.lower().split())
    if not low:
        return None
    if any(k in low for k in ("delivered", "completed", "complete")):
        return "DELIVERED"
    if any(
        k in low
        for k in (
            "out_for_delivery",
            "out for delivery",
            "picked",
            "arriving",
            "on the way",
            "assigned",
            "dispatched",
        )
    ):
        return "OUT_FOR_DELIVERY"
    if any(k in low for k in ("packed", "packing", "preparing", "ready")):
        return "PACKED"
    if any(k in low for k in ("placed", "confirmed", "accepted", "received")):
        return "PLACED"
    return None


def _safe_detail(value: Any) -> str | None:
    """Short, sanitized status note from a store response, or None if empty/unsafe."""
    if not isinstance(value, str) or not value.strip():
        return None
    if question_problem(value) is not None:
        return None
    cleaned = clean_product_text(value, 80)
    if not cleaned or question_problem(cleaned) is not None:
        return None
    return cleaned


def _extract_eta(data: dict) -> int | None:
    for key in ("etaMinutes", "sla", "eta"):
        raw = data.get(key)
        if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 1:
            return min(raw, MAX_ETA_MINUTES)
    for key in ("etaText", "eta", "statusText", "statusMessage"):
        raw = data.get(key)
        if isinstance(raw, str):
            m = _ETA_NUM.search(raw)
            if m:
                val = int(m.group(1))
                if val >= 1:
                    return min(val, MAX_ETA_MINUTES)
    return None


def parse_delivery(data: dict, order_id: str) -> Delivery:
    """Demo Mart strict stage parsing, with best-effort fallback for Swiggy-shaped responses."""
    if "orderId" in data:
        _same(data.get("orderId"), order_id, "orderId")
    stage = data.get("stage")
    if stage in DELIVERY_STAGES and isinstance(data.get("delivered"), bool):
        if _flag(data.get("delivered"), "delivered") is not (stage == "DELIVERED"):
            raise _fail("delivered flag")
        minutes = data.get("etaMinutes")
        if stage != "OUT_FOR_DELIVERY" or minutes is None:
            return Delivery(stage, None)
        minutes = _whole(minutes, "etaMinutes", minimum=1)
        return Delivery(stage, min(minutes, MAX_ETA_MINUTES))
    # Best-effort Swiggy-shaped fallback (no Demo Mart `stage` field).
    if data.get("delivered") is True:
        return Delivery(
            "DELIVERED", None, _safe_detail(data.get("statusText") or data.get("statusMessage"))
        )
    candidates = [
        data.get(k)
        for k in ("statusText", "statusMessage", "currentStatus", "orderStatus", "status")
        if isinstance(data.get(k), str) and data.get(k).strip()
    ]
    inferred = None
    for text in candidates:
        inferred = _infer_stage(text)
        if inferred is not None:
            break
    if inferred is None:
        raise _fail("delivery stage")
    eta = _extract_eta(data) if inferred == "OUT_FOR_DELIVERY" else None
    detail = _safe_detail(candidates[0]) if candidates else None
    return Delivery(inferred, eta, detail)


# ----- the client --------------------------------------------------------------------------


_ACCOUNT_TOOLS = frozenset({"get_cart", "update_cart", "clear_cart", "checkout", "get_orders"})


class StoreClient:
    """`target` is a store MCP URL, or a FastMCP server object for in-process tests."""

    store_id = STORE_ID

    def __init__(self, target: Any, timeout: float = 15.0, account: str | None = None) -> None:
        self._target = target
        self._timeout = timeout
        self._account = account if account and account != DEFAULT_ACCOUNT else None

    def for_account(self, account: str | None) -> "StoreClient":
        """Return a client scoped to `account` (or `self` for the default account)."""
        wanted = account if account and account != DEFAULT_ACCOUNT else None
        if wanted == self._account:
            return self
        return StoreClient(self._target, self._timeout, account=wanted)

    async def _call(self, tool: str, args: dict[str, Any]) -> dict:
        call_args = (
            {**args, "account": self._account}
            if self._account is not None and tool in _ACCOUNT_TOOLS
            else args
        )
        try:
            async with asyncio.timeout(self._timeout), Client(self._target) as client:
                result = await client.call_tool(tool, call_args)
        except Exception as exc:  # tool error, network, timeout, protocol: all the same to us
            error = StoreUnavailable(f"{tool} failed: {type(exc).__name__}")
            error.duplicate = "DUPLICATE_ORDER" in str(exc)
            raise error from exc
        body = result.structured_content
        if not isinstance(body, dict) or body.get("success") is not True:
            raise _fail(f"{tool} envelope")
        return _dict(body.get("data"), f"{tool} data")

    async def get_addresses(self) -> list[tuple[str, str]]:
        return parse_addresses(await self._call("get_addresses", {}))

    async def search_products(self, address_id: str, query: str) -> list[StoreProduct]:
        data = await self._call("search_products", {"addressId": address_id, "query": query})
        return parse_products(data)

    async def get_cart(self) -> Cart:
        return parse_cart(await self._call("get_cart", {}))

    async def update_cart(self, address_id: str, items: Sequence[tuple[str, str, int]]) -> None:
        """Replaces the whole store cart with (sku_id, spin_id, qty) lines. Read it back after."""
        body = [{"skuId": sku, "spinId": spin, "quantity": qty} for sku, spin, qty in items]
        data = await self._call("update_cart", {"selectedAddressId": address_id, "items": body})
        parse_cart(data)

    async def clear_cart(self) -> None:
        """Empties the whole store cart. Only for a cart that is exactly what Ordr wrote."""
        await self._call("clear_cart", {})

    async def checkout(self, address_id: str, *, approved_duplicate: bool = False) -> Placed:
        """Buys the server-side cart. UPI is always explicit.

        confirmDuplicate is sent only with `approved_duplicate`: the approver tapped Approve on
        a card that Ordr marked as a duplicate (sealed `is_duplicate`). Never on Ordr's own, and
        never as a retry. Never call this twice for one mandate. An error does not mean nothing
        was ordered.
        """
        args: dict[str, Any] = {"addressId": address_id, "paymentMethod": UPI}
        if approved_duplicate:
            args["confirmDuplicate"] = True
        return parse_checkout(await self._call("checkout", args))

    async def checkout_cod(self, address_id: str) -> PlacedCod:
        """Emergency Cash on Delivery checkout (opt-in, low-cap, button-gated)."""
        args = {"addressId": address_id, "paymentMethod": CASH}
        return parse_checkout_cod(await self._call("checkout", args))

    async def get_orders(self) -> list[StoreOrder]:
        args = {"count": ORDERS_READ, "orderType": "INSTAMART"}
        return parse_orders(await self._call("get_orders", args))

    async def delivery_status(self, order_id: str, address_id: str) -> Delivery:
        """Read only. Never changes the order (PRD v1.5 s. 9C).
        Tier 1: get_delivery_status. Tier 2: fall back to get_orders if shape is unparseable."""
        data = await self._call(
            "get_delivery_status", {"orderId": order_id, "addressId": address_id}
        )
        try:
            return parse_delivery(data, order_id)
        except StoreUnavailable:
            orders = await self.get_orders()
            for order in orders:
                if order.order_id == order_id:
                    for raw in (order.status_message, order.current_status, order.status):
                        if raw:
                            stage = _infer_stage(raw)
                            if stage is not None:
                                return Delivery(stage, None, _safe_detail(raw))
            raise

    async def check_payment_status(self, order_id: str, paas_id: str) -> PaymentStatus:
        data = await self._call("check_payment_status", {"paasId": paas_id, "orderId": order_id})
        return parse_payment_status(data, order_id, paas_id)

    async def confirm_order(self, order_id: str, paas_id: str) -> None:
        """Completes a paid order. Anything but a clear success raises."""
        data = await self._call("confirm_order", {"orderId": order_id, "paasId": paas_id})
        _same(data.get("orderId"), order_id, "orderId")
        _same(data.get("paasId"), paas_id, "paasId")
        _same(data.get("result"), "success", "confirm result")
        _same(data.get("orderStatus"), "CONFIRMED", "confirm status")
