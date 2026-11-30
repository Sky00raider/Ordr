"""Ordr MCP server. Exactly five tools. No checkout, ever.

Served by `app.py`, which also adds `/internal`. Run that, not this file. The public agent
endpoint (`agent.py`) adds the same five tools to its own server with `add_tools`.

The household comes from the webhook's headers (`x-ordr-internal`, `x-ordr-number`), never from
an argument. The work is in `service.py`.
"""

from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Annotated, Any

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_http_headers
from pydantic import BaseModel, ConfigDict, Field

from ordr.config import Settings, load_policy
from ordr.gate import db as gdb
from ordr.gate.actions import Actions
from ordr.gate.db import Database, recover_on_start
from ordr.gate.service import Caller, Gate, GateError
from ordr.gate.store_client import StoreClient
from ordr.gate.upi import SimulatedUpi

mcp = FastMCP("ordr")

_gate: Gate | None = None


class OrderItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sku_id: str
    spin_id: str
    qty: Annotated[int, Field(gt=0)]
    heard_as: str


def build_gate(
    settings: Settings | None = None,
    *,
    store: StoreClient | None = None,
    clock: Callable[[], datetime] = gdb.utc_now,
) -> Gate:
    """Gate from .env and policy.json. Raises if INTERNAL_TOKEN is empty or too short.

    `store` and `clock` are for tests. The app builds exactly one Gate (see `app.py`).
    """
    settings = settings or Settings()
    return Gate(
        Database(settings.db_path),
        store or StoreClient(settings.store_mcp_url),
        load_policy(settings.policy_path),
        settings.internal_token,
        clock,
    )


def build_actions(
    settings: Settings | None = None,
    *,
    store: StoreClient | None = None,
    upi: SimulatedUpi | None = None,
    clock: Callable[[], datetime] = gdb.utc_now,
) -> Actions:
    """Gate plus button presses. Call once per process: it also cleans up after a restart.

    Raises if INTERNAL_TOKEN or SERVER_KEY is empty or too short.
    """
    settings = settings or Settings()
    gate = build_gate(settings, store=store, clock=clock)
    actions = Actions(
        gate,
        upi or SimulatedUpi.for_store(settings.store_mcp_url),
        settings.server_key,
        settings.store_app_url,
        settings.agent_public_url,
    )
    recover_on_start(gate.db)
    return actions


def set_gate(gate: Gate | None) -> None:
    global _gate
    _gate = gate


def get_gate() -> Gate:
    """The one Gate of this process, set by `app.py` at start. Never built per request."""
    if _gate is None:
        raise RuntimeError("the gate has not started")
    return _gate


def _caller() -> tuple[Gate, Caller]:
    headers = get_http_headers()
    gate = get_gate()
    return gate, gate.authenticate(headers.get("x-ordr-internal"), headers.get("x-ordr-number"))


def _refuse(exc: GateError) -> ToolError:
    return ToolError(exc.code)


def _same(name: str, result: dict) -> dict:
    return result


# The bot's tool descriptions. The bot's prompt is tuned to these: change them with care.
BOT_DOCS: dict[str, str] = {
    "search_products": "Search the store. `usual: true` marks a product this asker confirmed "
    "before.",
    "prepare_order": "Build the cart. Ordr sends the read-back to the parent.",
    "get_order_status": "Status of this household's order.",
    "abort_order": "Stop this household's order. Always safe.",
    "get_audit_log": "Recent log entries for this household.",
}
TOOL_NAMES = frozenset(BOT_DOCS)


def add_tools(
    server: FastMCP,
    caller: Callable[[], tuple[Gate, Caller]],
    docs: Mapping[str, str],
    refuse: Callable[[GateError], ToolError] = _refuse,
    shape: Callable[[str, dict], dict] = _same,
) -> None:
    """The five tools, and nothing else (rule 4). No checkout, no confirm, no approve, and no
    address, total or approval as input. `caller` finds who is calling from the request, never
    from an argument. The bot's endpoint and the public agent endpoint both use this."""
    if set(docs) != TOOL_NAMES:
        raise ValueError("every tool needs a description, and only these five")
    read_only = {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False}

    async def search_products(query: str) -> dict:
        try:
            gate, who = caller()
            return shape("search_products", await gate.search_products(who, query))
        except GateError as exc:
            raise refuse(exc) from exc

    async def prepare_order(items: Annotated[list[OrderItemIn], Field(min_length=1)]) -> dict:
        try:
            gate, who = caller()
            result = await gate.prepare_order(who, [item.model_dump() for item in items])
            return shape("prepare_order", result)
        except GateError as exc:
            raise refuse(exc) from exc

    async def get_order_status(mandate_id: str) -> dict:
        try:
            gate, who = caller()
            return shape("get_order_status", await gate.get_order_status(who, mandate_id))
        except GateError as exc:
            raise refuse(exc) from exc

    async def abort_order(mandate_id: str) -> dict:
        try:
            gate, who = caller()
            return shape("abort_order", await gate.abort_order(who, mandate_id))
        except GateError as exc:
            raise refuse(exc) from exc

    async def get_audit_log(limit: Annotated[int, Field(gt=0, le=100)] = 20) -> dict[str, Any]:
        try:
            gate, who = caller()
            return shape("get_audit_log", await gate.get_audit_log(who, limit))
        except GateError as exc:
            raise refuse(exc) from exc

    hints = {
        "search_products": read_only,
        "prepare_order": {"readOnlyHint": False, "destructiveHint": False},
        "get_order_status": read_only,
        "abort_order": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
        "get_audit_log": read_only,
    }
    for fn in (search_products, prepare_order, get_order_status, abort_order, get_audit_log):
        server.tool(
            fn, name=fn.__name__, description=docs[fn.__name__], annotations=hints[fn.__name__]
        )


add_tools(mcp, _caller, BOT_DOCS)
