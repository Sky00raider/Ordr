"""The demo store's web app (PRD v1.5 section 9). This is the store's own screen, not Ordr's.

It shows the same cart and orders as the store's MCP tools, because it reads and changes the same
`DemoStore` object under the same lock. Anyone who opens it can add or remove items, which is the
live test of "the cart changed after the asker confirmed".

Pages: / (search), /cart, /orders, /orders/<id>. Each page polls its JSON about once a second.
No login, no build step, phone width first. Nothing here prints a phone number.
Only this app's port may be tunnelled. Never the store's MCP port, never the gate.
"""

import html
import threading
from pathlib import Path
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from ordr.store.state import DemoStore, StoreError

BANNER = (
    "Demo store modelled on Swiggy Instamart's published MCP tools. "
    "Not affiliated with Swiggy. No real orders."
)
MAX_DELTA = 20

HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
        "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
}

SHELL = (Path(__file__).parent / "page.html").read_text(encoding="utf-8")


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


def create_app(store: DemoStore, name: str = "Demo Mart") -> Starlette:
    """The pages and their JSON, over `store`. Pass the object the MCP tools use."""

    def search_page(_: Request) -> Response:
        return _page(name, "search")

    def cart_page(_: Request) -> Response:
        return _page(name, "cart")

    def orders_page(_: Request) -> Response:
        return _page(name, "orders")

    def order_page(request: Request) -> Response:
        return _page(name, "order", request.path_params["order_id"])

    def products(request: Request) -> Response:
        return _json(store.app_products(request.query_params.get("q", "")[:80]))

    def cart(_: Request) -> Response:
        return _json(store.app_cart())

    async def cart_add(request: Request) -> Response:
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
            return _json(store.app_adjust(spin_id, delta))
        except StoreError as exc:
            return _json({"error": str(exc)}, 400)

    def orders(_: Request) -> Response:
        return _json(store.app_orders())

    def cart_checkout(_: Request) -> Response:
        try:
            return _json(store.app_checkout())
        except StoreError as exc:
            return _json({"error": str(exc)}, 400)

    def order(request: Request) -> Response:
        try:
            return _json(store.app_order(request.path_params["order_id"]))
        except StoreError as exc:
            return _json({"error": str(exc)}, 404)

    return Starlette(
        routes=[
            Route("/", search_page),
            Route("/cart", cart_page),
            Route("/orders", orders_page),
            Route("/orders/{order_id}", order_page),
            Route("/api/products", products),
            Route("/api/cart", cart),
            Route("/api/cart/add", cart_add, methods=["POST"]),
            Route("/api/cart/checkout", cart_checkout, methods=["POST"]),
            Route("/api/orders", orders),
            Route("/api/orders/{order_id}", order),
        ]
    )


def serve_in_thread(
    store: DemoStore, *, host: str = "127.0.0.1", port: int, name: str
) -> threading.Thread:
    """Run the app next to the store's MCP server, in the same process (one cart, one lock)."""
    config = uvicorn.Config(create_app(store, name), host=host, port=port, log_level="warning")
    thread = threading.Thread(target=uvicorn.Server(config).run, name="store-app", daemon=True)
    thread.start()
    return thread
