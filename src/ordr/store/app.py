"""The demo store's web app (PRD v1.5 section 9). This is the store's own screen, not Ordr's.

It shows the same cart and orders as the store's MCP tools, because it reads and changes the same
`DemoStore` object under the same lock. Anyone who opens it can add or remove items, which is the
live test of "the cart changed after the asker confirmed".

Pages: / (home), /c/<aisle>, /search, /categories, /cart, /orders, /orders/<id>,
/orders/<id>/help (demo "Request refund" per item, PRD v1.5 s. 9D). They are one
page shell that switches views in the browser; each view polls its JSON about once a second.
No login, no build step, phone width first. Nothing here prints a phone number.
Only this app's port may be tunnelled. Never the store's MCP port, never the gate.
"""

import html
import re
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
# Shell files. no-cache: the browser checks for a new one each time, so updates arrive.
STATIC_HEADERS = {**HEADERS, "Cache-Control": "no-cache"}

HERE = Path(__file__).parent
SHELL = (HERE / "page.html").read_text(encoding="utf-8")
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


def create_app(store: DemoStore, name: str = "Demo Mart") -> Starlette:
    """The pages and their JSON, over `store`. Pass the object the MCP tools use."""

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
            Route("/api/cart", cart),
            Route("/api/cart/add", cart_add, methods=["POST"]),
            Route("/api/cart/checkout", cart_checkout, methods=["POST"]),
            Route("/api/orders", orders),
            Route("/api/orders/{order_id}", order),
            Route("/api/orders/{order_id}/refund", refund, methods=["POST"]),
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
