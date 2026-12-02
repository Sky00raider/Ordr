"""The public agent endpoint (Phase 2, PRD v1.5 s. 11): the same five tools for outside MCP
agents (Claude Code, Claude Desktop), with a per-member key. An asker's key sends the list to
that asker for Confirm; the approver's own key sends it straight to their one card (one tap).

It runs in the gate process, on its own port (AGENT_PORT, default 8005, always 127.0.0.1), so
it shares the one Gate and its locks. This is the port you tunnel. 8002 never is.

Rules kept here:
- Every request needs `Authorization: Bearer <agent key>`, checked before routing. Only the
  key's hash is looked up. The key finds an active asker through `caller_for`, exactly as a
  number does for the bot, and is checked again inside every tool call, so a key that is
  cancelled mid-session stops at once.
- The internal token is never a key. `x-ordr-internal` and `x-ordr-number` are removed from
  every request here, and there is no `/internal` route on this app: no press, no Confirm, no
  Approve, no payment can come in this way.
- Exactly the five tools. No checkout (rule 4). Replies say what happens next in fixed words.
- Rate limits, in memory: per key, and a short lockout for everyone after many failed keys
  (the tunnel makes every caller one IP).
- Nothing logged holds a key.
"""

import time
from collections import deque
from collections.abc import Callable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_http_headers
from starlette.types import ASGIApp, Receive, Scope, Send

from ordr.gate import db as gdb
from ordr.gate.server import add_tools, get_gate
from ordr.gate.service import VIA_AGENT, AccessDenied, Caller, Gate, GateError, caller_for
from ordr.metrics import MetricsMiddleware

KEY_CALLS_PER_MINUTE = 60  # HTTP requests per key: MCP sends a few per tool call
FAILED_PER_MINUTE = 50  # failed keys, all callers together, before the lockout
LOCKOUT_SECONDS = 30
WINDOW_SECONDS = 60.0
DROPPED_HEADERS = (b"x-ordr-internal", b"x-ordr-number")

INSTRUCTIONS = """\
Ordr lets you shop for one person in a family (the asker) at a demo grocery store. You can \
search and build a list. You cannot buy anything.

How it works:
1. Call search_products for every item. Use only the exact sku_id and spin_id from a search \
made in the last 15 minutes. Never guess or invent an ID.
2. If an item is unclear (brand, size, quantity), ask your user. Do not pick for them.
3. Call prepare_order with those IDs. Nothing is bought. The list goes to the asker on \
WhatsApp, and only their own Confirm tap sends it on. Then their family member (the approver) \
approves and pays by UPI. You cannot confirm, approve or pay, and there is no checkout tool.
4. Call get_order_status to follow it. abort_order stops it while that is still possible.

If your key belongs to the approver themself, step 3 is one card to them instead: they still \
approve and pay with their own taps, never you.

Groceries and household essentials only. Demo store modelled on Swiggy Instamart's published \
MCP tools. Not affiliated with Swiggy. No real orders."""

AGENT_DOCS: dict[str, str] = {
    "search_products": "Search the store for one item, such as 'toned milk 1 L'. Returns "
    "products with sku_id, spin_id, name, pack, price and stock. `usual: true` marks what this "
    "asker chose before. Use these exact IDs in prepare_order within 15 minutes. Read only.",
    "prepare_order": "Send a list of items (exact sku_id and spin_id from search_products, "
    "qty, and heard_as: the words your user used for it) to the asker for confirmation. This "
    "does NOT buy. The asker gets the list on WhatsApp and must tap Confirm; then the approver "
    "approves and pays. Replaces the asker's own unconfirmed list, never anyone else's. Returns "
    "mandate_id and status.",
    "get_order_status": "Where an order is now, by its mandate_id: for example PREPARED "
    "(waiting for the asker's Confirm), PARENT_CONFIRMED (waiting for the approver), PAID. Read "
    "only.",
    "abort_order": "Stop this asker's order by its mandate_id. Safe to call; once the order is "
    "placed it can no longer be stopped this way.",
    "get_audit_log": "Recent log entries for this asker's own orders. Read only.",
}

NEXT: dict[str, str] = {
    "prepared": "Nothing is bought. The list was sent to the asker on WhatsApp. They must tap "
    "Confirm, then the approver approves and pays. Follow it with get_order_status.",
    "one_tap": "Nothing is bought. Your key belongs to the approver, so the list was sent to "
    "them on WhatsApp as one card. Only their own Approve tap places the order; then they pay "
    "by UPI. Follow it with get_order_status.",
    "held": "Nothing is bought. Another order in this family is in progress, so this one waits "
    "in Ordr's queue. The asker is told on WhatsApp when it is their turn.",
    "waiting_for_kid": "Nothing is bought. The family's store cart has other items in it, so "
    "the approver is asked on WhatsApp before it is replaced.",
}

ERRORS: dict[str, str] = {
    "not_found": "Not found, or this key cannot see it. Nothing was bought.",
    "bad_query": "Send a short item name, 1 to 100 characters.",
    "item_not_from_search": "An item ID was not in a search from the last 15 minutes. Search "
    "again and use the exact sku_id and spin_id from the results. Nothing was bought.",
    "needs_review": "The family has an order that needs a person to check it. Nothing can be "
    "prepared until the approver does.",
    "order_already_open": "This asker already has an order past the list stage, or in the "
    "queue. Check get_order_status. Nothing new was prepared.",
    "queue_full": "Too many orders are waiting in this family. Try again later.",
    "store_error": "The store did not answer. Nothing was bought. Try again in a minute.",
    "not_available": "An item is out of stock or the cart did not match. Search again. Nothing "
    "was bought.",
    "over_cap": "The total is over the family's spending limit. Make the list smaller. Nothing "
    "was bought.",
    "order_too_large": "The list is too long to show on WhatsApp. Make it shorter.",
    "below_minimum": "The items are below the store's minimum order value. Add more items. "
    "Nothing was bought.",
}
OTHER_ERROR = "Refused. Nothing was bought."


def _refuse(exc: GateError) -> ToolError:
    return ToolError(f"{exc.code}: {ERRORS.get(exc.code, OTHER_ERROR)}")


def _shape(name: str, result: dict) -> dict:
    if name == "prepare_order" and isinstance(result, dict):
        status = "one_tap" if result.get("one_tap") is True else result.get("status")
        return {**result, "bought": False, "next": NEXT.get(str(status), NEXT["prepared"])}
    return result


def bearer(value: str | bytes | None) -> str | None:
    """The key from an Authorization header, or None. Only the Bearer scheme."""
    if isinstance(value, bytes):
        value = value.decode("latin-1")
    if not isinstance(value, str):
        return None
    scheme, _, key = value.strip().partition(" ")
    key = key.strip()
    return key if scheme.lower() == "bearer" and key else None


def _agent_caller() -> tuple[Gate, Caller]:
    headers = get_http_headers(include={"authorization"})
    gate = get_gate()
    return gate, gate.authenticate_key(bearer(headers.get("authorization")))


agent_mcp = FastMCP("ordr-agent", instructions=INSTRUCTIONS)
add_tools(agent_mcp, _agent_caller, AGENT_DOCS, _refuse, _shape)


# ----- limits ------------------------------------------------------------------------------


class Limits:
    """Sliding one-minute windows, in memory. One gate process, so one copy."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self._calls: dict[str, deque[float]] = {}
        self._failed: deque[float] = deque()
        self._locked_until = 0.0

    def _trim(self, window: deque[float], now: float) -> None:
        while window and window[0] <= now - WINDOW_SECONDS:
            window.popleft()

    def locked(self) -> float:
        """Seconds left in the lockout, or 0."""
        return max(0.0, self._locked_until - self.clock())

    def failed(self) -> None:
        now = self.clock()
        self._trim(self._failed, now)
        self._failed.append(now)
        if len(self._failed) >= FAILED_PER_MINUTE:
            self._locked_until = now + LOCKOUT_SECONDS
            self._failed.clear()

    def allow(self, key_hash: str) -> float:
        """0 if this key may make one more call now, else seconds to wait."""
        now = self.clock()
        window = self._calls.setdefault(key_hash, deque())
        self._trim(window, now)
        if len(window) >= KEY_CALLS_PER_MINUTE:
            return max(1.0, window[0] + WINDOW_SECONDS - now)
        window.append(now)
        return 0.0


# ----- guard -------------------------------------------------------------------------------


def _refusal(status: int, detail: str, wait: float = 0.0) -> JSONResponse:
    headers = {"WWW-Authenticate": "Bearer"} if status == 401 else {}
    if wait:
        headers["Retry-After"] = str(int(wait) + 1)
    return JSONResponse({"detail": detail}, status_code=status, headers=headers)


class BearerAuth:
    """Pure ASGI middleware. Runs before routing and before any body is read."""

    def __init__(self, app: ASGIApp, gate: Gate, limits: Limits) -> None:
        self.app = app
        self.gate = gate
        self.limits = limits

    def _member_ok(self, key: str | None) -> bool:
        try:
            caller_for(gdb.member_for_key(self.gate.db.conn(), key), via=VIA_AGENT)
        except AccessDenied:
            return False
        return True

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = [(n, v) for n, v in scope["headers"] if n not in DROPPED_HEADERS]
        scope = {**scope, "headers": headers}
        wait = self.limits.locked()
        if wait:
            await _refusal(429, "too many failed keys, try again soon", wait)(scope, receive, send)
            return
        key = bearer(next((v for n, v in headers if n == b"authorization"), None))
        if not self._member_ok(key):
            self.limits.failed()
            await _refusal(401, "a valid Ordr agent key is needed")(scope, receive, send)
            return
        wait = self.limits.allow(gdb.agent_key_hash(key or ""))
        if wait:
            await _refusal(429, "too many calls for this key", wait)(scope, receive, send)
            return
        await self.app(scope, receive, send)


def create_agent_app(gate: Gate, *, clock: Callable[[], float] = time.monotonic) -> FastAPI:
    """The public app: MCP at /mcp behind BearerAuth, and nothing else."""
    mcp_app = agent_mcp.http_app(path="/mcp")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> Any:
        async with mcp_app.lifespan(app):
            yield

    app = FastAPI(
        title="Ordr agent", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
    )
    app.state.limits = Limits(clock)
    app.add_middleware(BearerAuth, gate=gate, limits=app.state.limits)
    app.add_middleware(MetricsMiddleware, service="agent")  # outermost: counts refusals too
    app.mount("/", mcp_app)
    return app
