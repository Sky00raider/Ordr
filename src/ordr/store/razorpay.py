"""Razorpay test mode for the demo store's payment page (PRD v1.5 s. 9B). No real money.

The store, not Ordr, takes the payment. Only test keys (`rzp_test_`) are accepted: a live key
refuses to start. The secret is never logged, printed or put in an error message or a repr.

A payment counts only when all of these hold:
1. the checkout's order id is the one the store made for this payment,
2. the checkout signature (HMAC SHA256 of "order_id|payment_id" with the secret) matches,
   compared in constant time,
3. the payment, fetched from Razorpay by the server, has that order id, the store's amount in
   paise, currency INR, and status captured or authorized.
Anything else, including Razorpay being unreachable, means not paid.
"""

import hashlib
import hmac
from dataclasses import dataclass, field
from typing import Any

import httpx

API = "https://api.razorpay.com/v1"
TEST_PREFIX = "rzp_test_"
TIMEOUT = 10.0
PAID_STATUSES = frozenset({"captured", "authorized"})


class RazorpayConfigError(ValueError):
    """The keys cannot start Razorpay mode. The message never holds the secret."""


class RazorpayError(Exception):
    """Razorpay did not answer clearly. The payment is not counted."""


@dataclass(frozen=True)
class RazorpayKeys:
    key_id: str
    key_secret: str = field(repr=False)


def keys_from(key_id: str, key_secret: str) -> RazorpayKeys | None:
    """Both empty: None (simulated UPI). Both set, test key: the keys. Anything else raises."""
    key_id, key_secret = key_id.strip(), key_secret.strip()
    if not key_id and not key_secret:
        return None
    if not key_id or not key_secret:
        raise RazorpayConfigError("set both RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET, or neither")
    if not key_id.startswith(TEST_PREFIX):
        raise RazorpayConfigError(
            f"RAZORPAY_KEY_ID must be a test key ({TEST_PREFIX}...). Live keys are refused."
        )
    return RazorpayKeys(key_id, key_secret)


class Razorpay:
    def __init__(
        self,
        keys: RazorpayKeys,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = TIMEOUT,
    ) -> None:
        if not keys.key_id.startswith(TEST_PREFIX):
            raise RazorpayConfigError(f"only {TEST_PREFIX} keys are accepted")
        self.key_id = keys.key_id
        self._secret = keys.key_secret
        self._transport = transport
        self._timeout = timeout

    def __repr__(self) -> str:
        return f"Razorpay(key_id={self.key_id!r})"

    async def _request(self, method: str, path: str, body: dict | None = None) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout,
                transport=self._transport,
                auth=(self.key_id, self._secret),
            ) as client:
                response = await client.request(method, f"{API}{path}", json=body)
            data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise RazorpayError(f"razorpay {path.split('/')[1]}: {type(exc).__name__}") from None
        if response.status_code != 200 or not isinstance(data, dict):
            raise RazorpayError(f"razorpay {path.split('/')[1]} answered {response.status_code}")
        return data

    async def create_order(self, amount_paise: int, receipt: str) -> str:
        """A Razorpay order for exactly the store's amount. Returns its id."""
        data = await self._request(
            "POST",
            "/orders",
            {"amount": amount_paise, "currency": "INR", "receipt": receipt[:40]},
        )
        order_id = data.get("id")
        if (
            not isinstance(order_id, str)
            or not order_id.startswith("order_")
            or data.get("amount") != amount_paise
            or data.get("currency") != "INR"
        ):
            raise RazorpayError("razorpay order answer does not match")
        return order_id

    def signature_ok(self, order_id: str, payment_id: str, signature: str) -> bool:
        expected = hmac.new(
            self._secret.encode(), f"{order_id}|{payment_id}".encode(), hashlib.sha256
        ).hexdigest()
        return hmac.compare_digest(expected, signature)

    async def fetch_payment(self, payment_id: str) -> dict[str, Any]:
        return await self._request("GET", f"/payments/{payment_id}")


def payment_problem(payment: dict[str, Any], *, order_id: str, amount_paise: int) -> str | None:
    """Why this fetched payment does not pay this order, or None."""
    if payment.get("order_id") != order_id:
        return "order id"
    amount = payment.get("amount")
    if not isinstance(amount, int) or isinstance(amount, bool) or amount != amount_paise:
        return "amount"
    if payment.get("currency") != "INR":
        return "currency"
    if payment.get("status") not in PAID_STATUSES:
        return "status"
    return None
