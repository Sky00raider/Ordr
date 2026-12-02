"""The demo store's web app (PRD v1.5 section 9). This is the store's own screen, not Ordr's.

It shows the same cart and orders as the store's MCP tools, because it reads and changes the same
`DemoStore` object under the same lock. Anyone who opens it can add or remove items, which is the
live test of "the cart changed after the asker confirmed".

Pages: / (home), /c/<aisle>, /search, /categories, /cart, /orders, /orders/<id>,
/orders/<id>/help (demo "Request refund" per item, PRD v1.5 s. 9D). They are one
page shell that switches views in the browser; each view polls its JSON about once a second.
No login, no build step, phone width first. Nothing here prints a phone number.
Only this app's port may be tunnelled. Never the store's MCP port, never the gate.

Payment page (PRD v1.5 s. 9B): /pay/<paasId> is the store's bridgeUrl for one payment. Amount,
items and order id come from the store order, never from the page. With Razorpay test keys it
opens Razorpay Checkout and the server verifies the payment (see razorpay.py); without keys it is
a simulated UPI screen. Ordr learns the result only from the store's check_payment_status.
"""

import html
import json
import logging
import re
import threading
from pathlib import Path
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from ordr.metrics import MetricsMiddleware
from ordr.store.razorpay import Razorpay, RazorpayError, payment_problem
from ordr.store.state import DemoStore, StoreError

log = logging.getLogger("ordr.store.app")

BANNER = (
    "Demo store modelled on Swiggy Instamart's published MCP tools. "
    "Not affiliated with Swiggy. No real orders. Live access pending."
)
RAZORPAY_LABEL = "Razorpay test mode. No real money."
SIMULATED_LABEL = "Simulated payment. No real money."
PAAS_ID = re.compile(r"paas[0-9a-z]{1,32}")
RAZORPAY_ID = re.compile(r"(pay|order)_[A-Za-z0-9]{1,40}")
SIGNATURE = re.compile(r"[0-9a-f]{64}")
PIN = re.compile(r"[0-9]{4,6}")
PAY_METHODS = frozenset({"gpay", "phonepe", "paytm", "card"})
MAX_DELTA = 20
CATEGORY_KEY = re.compile(r"[a-z-]{1,24}")

# telegram.org only for telegram-web-app.js, which the page loads only inside Telegram.
# frame-ancestors stays 'none': Mini Apps open in a phone webview, not a frame.
CSP = (
    "default-src 'none'; script-src 'unsafe-inline' https://telegram.org; "
    "style-src 'unsafe-inline'; connect-src 'self'; img-src 'self'; manifest-src 'self'; "
    "worker-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": CSP,
}
# The payment page also loads Razorpay Checkout, which opens in its own frame.
PAY_CSP = (
    "default-src 'none'; "
    "script-src 'unsafe-inline' https://telegram.org https://checkout.razorpay.com; "
    "style-src 'unsafe-inline'; connect-src 'self' https://*.razorpay.com; "
    "frame-src https://api.razorpay.com https://checkout.razorpay.com; "
    "img-src 'self' https://*.razorpay.com data:; base-uri 'none'; form-action 'none'; "
    "frame-ancestors 'none'"
)
PAY_HEADERS = {**HEADERS, "Content-Security-Policy": PAY_CSP, "Referrer-Policy": "no-referrer"}
# Shell files. no-cache: the browser checks for a new one each time, so updates arrive.
STATIC_HEADERS = {**HEADERS, "Cache-Control": "no-cache"}

HERE = Path(__file__).parent
SHELL = (HERE / "page.html").read_text(encoding="utf-8")
PAY_SHELL = (HERE / "pay.html").read_text(encoding="utf-8")
WORKER = (HERE / "sw.js").read_text(encoding="utf-8")
ICON_SIZES = (192, 512)
ICONS = {size: (HERE / "icons" / f"icon-{size}.png").read_bytes() for size in ICON_SIZES}
# From page.html's CSS variables: --green and --cream.
THEME = "#1b7f5c"
BACKGROUND = "#f6f4ee"


def manifest(name: str) -> dict[str, Any]:
    """The web app manifest: installs the store app, opening full screen on the cart."""
    return {
        "name": name,
        "short_name": name if len(name) <= 12 else name[:12].rstrip(),
        "start_url": "/cart",
        "scope": "/",
        "display": "standalone",
        "orientation": "portrait",
        "theme_color": THEME,
        "background_color": BACKGROUND,
        "icons": [
            {
                "src": f"/icons/icon-{size}.png",
                "sizes": f"{size}x{size}",
                "type": "image/png",
                "purpose": "any",
            }
            for size in ICON_SIZES
        ],
    }


def _page(name: str, page: str, order_id: str = "") -> Response:
    body = (
        SHELL.replace("__BANNER__", html.escape(BANNER, quote=False))
        .replace("__NAME__", html.escape(name))
        .replace("__PAGE__", page)
        .replace("__ORDER__", html.escape(order_id, quote=True))
    )
    return HTMLResponse(body, headers=HEADERS)


def _json(data: Any, status: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status, headers=HEADERS)


def _pay_json(data: Any, status: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status, headers=PAY_HEADERS)


def _not_paid(why: str, status: int = 400) -> JSONResponse:
    return _pay_json({"ok": False, "error": why}, status)


def _js(value: str) -> str:
    """A string as a JavaScript literal that cannot close the script tag."""
    text = json.dumps(value)
    return text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def _pay_page(name: str, paas_id: str, mode_label: str) -> Response:
    body = (
        PAY_SHELL.replace("__BANNER__", html.escape(BANNER, quote=False))
        .replace("__MODE__", html.escape(mode_label, quote=False))
        .replace("__PAAS__", _js(paas_id))
        .replace("__NAME_JSON__", _js(name))
        .replace("__NAME__", html.escape(name))
    )
    return HTMLResponse(body, headers=PAY_HEADERS)


def create_app(
    store: DemoStore, name: str = "Demo Mart", razorpay: Razorpay | None = None
) -> Starlette:
    """The pages and their JSON, over `store`. Pass the object the MCP tools use.
    `razorpay`: Razorpay test mode for the payment page; None is simulated UPI. With it, the
    store's simulated PIN is turned off, so only a verified Razorpay payment counts."""
    store.razorpay_only = razorpay is not None
    mode_label = RAZORPAY_LABEL if razorpay is not None else SIMULATED_LABEL

    def home_page(_: Request) -> Response:
        return _page(name, "home")

    def search_page(_: Request) -> Response:
        return _page(name, "search")

    def categories_page(_: Request) -> Response:
        return _page(name, "categories")

    def category_page(_: Request) -> Response:
        return _page(name, "category")

    def cart_page(_: Request) -> Response:
        return _page(name, "cart")

    def orders_page(_: Request) -> Response:
        return _page(name, "orders")

    def order_page(request: Request) -> Response:
        return _page(name, "order", request.path_params["order_id"])

    def help_page(request: Request) -> Response:
        """Help with a delivered order: the problem report's "Report to store" link opens this.
        The store's page, not Ordr's."""
        return _page(name, "help", request.path_params["order_id"])

    def manifest_file(_: Request) -> Response:
        return JSONResponse(
            manifest(name), media_type="application/manifest+json", headers=STATIC_HEADERS
        )

    def worker(_: Request) -> Response:
        return Response(WORKER, media_type="text/javascript", headers=STATIC_HEADERS)

    def icon(request: Request) -> Response:
        size = {"icon-192.png": 192, "icon-512.png": 512}.get(request.path_params["file"])
        if size is None:
            return _json({"error": "Not found."}, 404)
        return Response(ICONS[size], media_type="image/png", headers=STATIC_HEADERS)

    def products(request: Request) -> Response:
        category = request.query_params.get("category") or None
        if category is not None and not CATEGORY_KEY.fullmatch(category):
            return _json({"error": "Unknown category."}, 400)
        return _json(store.app_products(request.query_params.get("q", "")[:80], category))

    def categories(_: Request) -> Response:
        return _json(store.app_categories())

    def accounts(_: Request) -> Response:
        return _json({"accounts": store.app_accounts()})

    def cart(request: Request) -> Response:
        account = request.query_params.get("account") or None
        try:
            return _json(store.app_cart(account=account))
        except StoreError as exc:
            return _json({"error": str(exc)}, 400)

    async def cart_add(request: Request) -> Response:
        account = request.query_params.get("account") or None
        try:
            body = await request.json()
            spin_id, delta = body["spin_id"], body["delta"]
        except (ValueError, KeyError, TypeError):
            return _json({"error": "Send spin_id and delta."}, 400)
        if (
            not isinstance(spin_id, str)
            or not isinstance(delta, int)
            or isinstance(delta, bool)
            or not 0 < abs(delta) <= MAX_DELTA
        ):
            return _json({"error": "Send spin_id and a whole-number delta."}, 400)
        try:
            return _json(store.app_adjust(spin_id, delta, account=account))
        except StoreError as exc:
            return _json({"error": str(exc)}, 400)

    def orders(request: Request) -> Response:
        account = request.query_params.get("account") or None
        try:
            return _json(store.app_orders(account=account))
        except StoreError as exc:
            return _json({"error": str(exc)}, 400)

    def cart_checkout(request: Request) -> Response:
        account = request.query_params.get("account") or None
        try:
            return _json(store.app_checkout(account=account))
        except StoreError as exc:
            return _json({"error": str(exc)}, 400)

    def order(request: Request) -> Response:
        try:
            return _json(store.app_order(request.path_params["order_id"]))
        except StoreError as exc:
            return _json({"error": str(exc)}, 404)

    # ----- payment page (PRD v1.5 s. 9B) ----------------------------------------------

    def pay_page(request: Request) -> Response:
        paas_id = request.path_params["paas_id"]
        if not PAAS_ID.fullmatch(paas_id):
            return _not_paid("Unknown payment.", 404)
        return _pay_page(name, paas_id, mode_label)

    async def pay_view(request: Request) -> Response:
        paas_id = request.path_params["paas_id"]
        if not PAAS_ID.fullmatch(paas_id):
            return _not_paid("Unknown payment.", 404)
        try:
            view = store.pay_view(paas_id)
        except StoreError:
            return _not_paid("Unknown payment.", 404)
        view["mode"] = "razorpay" if razorpay is not None else "simulated"
        view["label"] = mode_label
        if razorpay is None or view["payment_status"] != "PENDING":
            return _pay_json(view)
        view["razorpay"] = None
        try:
            order_id, amount, rzp_order = store.razorpay_target(paas_id)
            if rzp_order is None:  # the network call is outside the store lock
                made = await razorpay.create_order(amount, receipt=order_id)
                rzp_order = store.attach_razorpay_order(paas_id, amount, made)
        except (RazorpayError, StoreError) as exc:
            log.warning("razorpay order not made: %s", exc)
            view["error"] = "Razorpay is not answering. Try again."
            return _pay_json(view)
        view["razorpay"] = {
            "key_id": razorpay.key_id,
            "order_id": rzp_order,
            "amount": amount,
            "currency": "INR",
        }
        return _pay_json(view)

    async def _body(request: Request) -> dict:
        try:
            body = await request.json()
        except ValueError:
            return {}
        return body if isinstance(body, dict) else {}

    async def pay_simulated(request: Request) -> Response:
        """Simulated UPI: any method, any 4 to 6 digit PIN. Off in Razorpay mode. The PIN is
        checked for shape only, never kept or logged."""
        paas_id = request.path_params["paas_id"]
        if razorpay is not None:
            return _not_paid("This store takes Razorpay test payments only.", 403)
        if not PAAS_ID.fullmatch(paas_id):
            return _not_paid("Unknown payment.", 404)
        body = await _body(request)
        pin = body.get("pin")
        if (
            body.get("method") not in PAY_METHODS
            or not isinstance(pin, str)
            or not PIN.fullmatch(pin)
        ):
            return _not_paid("Choose a method and enter any 4 to 6 digits.")
        try:
            store.pay(paas_id)
        except StoreError:
            return _not_paid("This payment is not open (paid, expired or unknown).")
        return _pay_json({"ok": True, "status": "SUCCESS"})

    async def pay_razorpay(request: Request) -> Response:
        """Razorpay Checkout's answer. Paid only if the order id is the store's, the signature
        matches, and the payment fetched from Razorpay has the store's amount, INR, that order
        id and a paid status. Anything else: not paid."""
        paas_id = request.path_params["paas_id"]
        if razorpay is None:
            return _not_paid("Razorpay is not set up for this store.", 403)
        body = await _body(request)
        payment_id = body.get("razorpay_payment_id")
        order_id = body.get("razorpay_order_id")
        signature = body.get("razorpay_signature")
        if not (
            PAAS_ID.fullmatch(paas_id)
            and isinstance(payment_id, str)
            and RAZORPAY_ID.fullmatch(payment_id)
            and payment_id.startswith("pay_")
            and isinstance(order_id, str)
            and RAZORPAY_ID.fullmatch(order_id)
            and isinstance(signature, str)
            and SIGNATURE.fullmatch(signature)
        ):
            return _not_paid("Not paid: the payment answer is incomplete.")
        try:
            _, amount, stored = store.razorpay_target(paas_id)
        except StoreError:
            return _not_paid("This payment is not open (paid, expired or unknown).")
        if stored is None or stored != order_id:
            return _not_paid("Not paid: the payment is for a different order.")
        if not razorpay.signature_ok(stored, payment_id, signature):
            log.warning("razorpay signature did not match for %s", paas_id)
            return _not_paid("Not paid: the payment could not be verified.")
        try:
            payment = await razorpay.fetch_payment(payment_id)
        except RazorpayError as exc:
            log.warning("razorpay payment not fetched: %s", exc)
            return _not_paid("Not paid yet: Razorpay did not confirm it. Try again.", 502)
        if (problem := payment_problem(payment, order_id=stored, amount_paise=amount)) is not None:
            log.warning("razorpay payment refused for %s: %s", paas_id, problem)
            return _not_paid("Not paid: the payment does not match this order.")
        try:
            store.pay_razorpay(paas_id, stored, payment["amount"])
        except StoreError:
            return _not_paid("This payment is not open (paid, expired or unknown).")
        return _pay_json({"ok": True, "status": "SUCCESS"})

    async def refund(request: Request) -> Response:
        """Demo only: marks "Refund requested" on one item. No money, no Ordr call."""
        try:
            body = await request.json()
            line = body["line"]
        except (ValueError, KeyError, TypeError):
            return _json({"error": "Send line."}, 400)
        if not isinstance(line, int) or isinstance(line, bool):
            return _json({"error": "Send a whole-number line."}, 400)
        try:
            return _json(store.app_request_refund(request.path_params["order_id"], line))
        except StoreError as exc:
            return _json({"error": str(exc)}, 400)

    return Starlette(
        routes=[
            Route("/", home_page),
            Route("/search", search_page),
            Route("/categories", categories_page),
            Route("/c/{key}", category_page),
            Route("/cart", cart_page),
            Route("/orders", orders_page),
            Route("/orders/{order_id}", order_page),
            Route("/orders/{order_id}/help", help_page),
            Route("/manifest.webmanifest", manifest_file),
            Route("/sw.js", worker),
            Route("/icons/{file}", icon),
            Route("/api/products", products),
            Route("/api/categories", categories),
            Route("/api/accounts", accounts),
            Route("/api/cart", cart),
            Route("/api/cart/add", cart_add, methods=["POST"]),
            Route("/api/cart/checkout", cart_checkout, methods=["POST"]),
            Route("/api/orders", orders),
            Route("/api/orders/{order_id}", order),
            Route("/pay/{paas_id}", pay_page),
            Route("/api/pay/{paas_id}", pay_view),
            Route("/api/pay/{paas_id}/simulate", pay_simulated, methods=["POST"]),
            Route("/api/pay/{paas_id}/razorpay", pay_razorpay, methods=["POST"]),
            Route("/api/orders/{order_id}/refund", refund, methods=["POST"]),
        ],
        middleware=[Middleware(MetricsMiddleware, service="store-app")],
    )


def serve_in_thread(
    store: DemoStore,
    *,
    host: str = "127.0.0.1",
    port: int,
    name: str,
    razorpay: Razorpay | None = None,
) -> threading.Thread:
    """Run the app next to the store's MCP server, in the same process (one cart, one lock)."""
    app = create_app(store, name, razorpay)
    config = uvicorn.Config(app, host=host, port=port, log_level="warning")
    thread = threading.Thread(target=uvicorn.Server(config).run, name="store-app", daemon=True)
    thread.start()
    return thread
