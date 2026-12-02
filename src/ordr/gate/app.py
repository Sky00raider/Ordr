"""The gate process: MCP at /mcp and the webhook's /internal API, in one app on 127.0.0.1:8002,
plus the public agent endpoint (`agent.py`) on 127.0.0.1:AGENT_PORT (8005), in the same process.

Run it with `python -m ordr.gate.app`, one process only. MCP and /internal share ONE Gate and ONE
Actions, because the per-account locks live there. A second process or worker would have its own
locks and break the "one order at a time" rule.

Rules kept here (CLAUDE.md 2, 3, 6, 11):
- Every /internal call needs `x-ordr-internal`, checked in constant time before anything else is
  read. The number of a press comes from `x-ordr-number`, never from the body.
- Message text is written by `messages.py` from the outbox payload, at the moment it is fetched.
- A payment, kid card, read-back or replace-cart row whose mandate has moved on is never sent.
- Nothing logged holds a number, token, safe-phrase or message text.
"""

import asyncio
import hmac
import json
import logging
import sqlite3
import sys
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

import uvicorn
from fastapi import APIRouter, FastAPI, Header, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.types import ASGIApp, Receive, Scope, Send

from ordr import metrics
from ordr.config import Settings
from ordr.contracts import MAX_OPTIONS, PromptKind, Role, State
from ordr.gate import db as gdb
from ordr.gate.actions import Actions
from ordr.gate.agent import create_agent_app
from ordr.gate.binding import WeakServerKey
from ordr.gate.messages import (
    MAX_SAFE_PHRASE,
    MEMBER_KINDS,
    PROMPT_KINDS,
    MissingTemplate,
    render,
    store_url_problem,
)
from ordr.gate.server import build_actions, mcp, set_gate
from ordr.gate.service import IST, WeakInternalToken
from ordr.gate.store_client import StoreClient
from ordr.gate.upi import SimulatedUpi

log = logging.getLogger("ordr.gate")

HOST = "127.0.0.1"  # never anything else. Port 8002 must not be tunnelled
PORT = 8002
TAKEN_PORTS = {8001: "the store", 8002: "the gate", 8003: "the bot", 8004: "the store app"}
SWEEP_SECONDS = 5.0
OUTBOX_BATCH = 50
OUTBOX_SCAN = 200
LOG_ROWS = 200

# Kinds whose row is only true while the mandate is in this state. Anything else is dropped.
FRESH_STATE: dict[str, State] = {
    "held": State.HELD,
    "readback": State.PREPARED,
    "kid_card": State.PARENT_CONFIRMED,
    "still_waiting": State.PARENT_CONFIRMED,
    "replace_cart": State.WAITING_FOR_CART,
    "payment": State.PLACED_PENDING_PAYMENT,
    "emergency_cod_offer": State.PARENT_CONFIRMED,
    "handoff_warn": State.HANDOFF_WARNED,  # Fill cart / Cancel
}


class StartupError(Exception):
    """The gate must not start. The message names settings, never their values."""


# ----- start-up checks ---------------------------------------------------------------------


def needed_keys(settings: Settings) -> dict[str, str]:
    """The keys the gate needs, name to value. Shared with `ordr.start`."""
    return {
        "SERVER_KEY": settings.server_key,
        "INTERNAL_TOKEN": settings.internal_token,
        "SAFE_PHRASE": settings.safe_phrase,
    }


def check_settings(settings: Settings) -> None:
    """Refuse to start if a needed key is empty or a setting is unusable."""
    empty = [name for name, value in needed_keys(settings).items() if not value.strip()]
    if empty:
        raise StartupError(f"these settings are empty: {', '.join(empty)}")
    if len(" ".join(settings.safe_phrase.split())) > MAX_SAFE_PHRASE:
        raise StartupError(f"SAFE_PHRASE must be at most {MAX_SAFE_PHRASE} characters")
    if settings.server_key.strip() == settings.internal_token.strip():
        raise StartupError("SERVER_KEY and INTERNAL_TOKEN must be different values")
    if (problem := store_url_problem(settings.store_app_url)) is not None:
        raise StartupError(f"STORE_APP_URL is unusable: {problem}")
    port = settings.agent_port
    if port != 0 and (port in TAKEN_PORTS or not 1024 <= port <= 65535):
        why = TAKEN_PORTS.get(port, "out of range")
        raise StartupError(f"AGENT_PORT must be 0 or a free port from 1024 to 65535 ({why})")
    if (problem := store_url_problem(settings.agent_public_url)) is not None:
        raise StartupError(f"AGENT_PUBLIC_URL is unusable: {problem}")


def warn_if_no_household(db: gdb.Database) -> None:
    """People and the household come from `python -m ordr.setup`, never from .env."""
    if db.conn().execute("SELECT 1 FROM households LIMIT 1").fetchone() is None:
        log.warning("no household yet: run `python -m ordr.setup` (see CONTRIBUTING.md)")


# ----- background timer --------------------------------------------------------------------


async def sweep_forever(actions: Actions, seconds: float) -> None:
    """Close late payments, send new delivery stages, expire old mandates, remind the approver
    once, release the queue.
    One failure never stops the timer. The first run is at start, so held orders left from
    before a restart move on."""
    while True:
        try:
            await actions.sweep_payments()
        except Exception as exc:
            log.error("payment sweep failed: %s", type(exc).__name__)
        try:
            await actions.sweep_delivery()
        except Exception as exc:
            log.error("delivery sweep failed: %s", type(exc).__name__)
        try:
            gdb.expire_due(actions.db, actions.gate.clock())
            gdb.expire_invites(actions.db, actions.gate.clock())
        except Exception as exc:
            log.error("expiry sweep failed: %s", type(exc).__name__)
        try:
            actions.sweep_reminders()
        except Exception as exc:
            log.error("reminder sweep failed: %s", type(exc).__name__)
        try:
            actions.sweep_emergency_cod()
        except Exception as exc:
            log.error("emergency COD sweep failed: %s", type(exc).__name__)
        try:
            actions.after.sweep()
        except Exception as exc:
            log.error("after-delivery sweep failed: %s", type(exc).__name__)
        try:
            actions.nudge.sweep()
        except Exception as exc:
            log.error("daily nudge sweep failed: %s", type(exc).__name__)
        try:
            await actions.gate.sweep_queue()
        except Exception as exc:
            log.error("queue sweep failed: %s", type(exc).__name__)
        await asyncio.sleep(seconds)


# ----- /internal guard ---------------------------------------------------------------------


class InternalAuth:
    """Pure ASGI middleware. Runs before routing and before any body is read."""

    def __init__(self, app: ASGIApp, token: bytes) -> None:
        self.app = app
        self.token = token

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        if scope["type"] == "http" and (path == "/internal" or path.startswith("/internal/")):
            sent = b""
            for name, value in scope["headers"]:
                if name == b"x-ordr-internal":
                    sent = value.strip()
                    break
            if not hmac.compare_digest(sent, self.token):
                response = JSONResponse({"detail": "forbidden"}, status_code=403)
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


# ----- outbox ------------------------------------------------------------------------------


def _stale(conn: sqlite3.Connection, kind: str, payload: dict[str, Any]) -> str | None:
    """Why this row must not be sent any more, or None if it is still true."""
    if kind in PROMPT_KINDS:  # its buttons carry a prompt: drop it once the prompt is gone
        prompt_id = payload.get("prompt_id")
        prompt = (
            conn.execute("SELECT used_at FROM prompts WHERE prompt_id = ?", (prompt_id,)).fetchone()
            if isinstance(prompt_id, str)
            else None
        )
        if prompt is None:
            return "no_prompt"
        return "prompt_used" if prompt["used_at"] is not None else None
    if kind in MEMBER_KINDS:
        return None
    needed = FRESH_STATE.get(kind)
    if needed is None:
        return None
    mandate_id = payload.get("mandate_id")
    row = gdb.get_mandate(conn, mandate_id) if isinstance(mandate_id, str) else None
    if row is None:
        return "no_mandate"
    fresh = {needed.value}
    if kind == "kid_card" and payload.get("self") is True and gdb.is_self_order(conn, row["id"]):
        fresh.add(State.PREPARED.value)  # one tap: the approver's card comes before any confirm
    if row["state"] not in fresh:
        return f"state_{row['state']}"
    if row["stop_requested_at"] is not None:
        return "stop_requested"
    return None


def pull_outbox(actions: Actions, settings: Settings) -> list[dict[str, Any]]:
    """Unsent rows in id order, with final text. Stale and unrenderable rows are closed here."""
    db = actions.db
    if db.conn().execute("SELECT 1 FROM outbox WHERE sent_at IS NULL LIMIT 1").fetchone() is None:
        return []
    now = actions.gate.clock()
    out: list[dict[str, Any]] = []
    with db.tx() as conn:
        rows = conn.execute(
            "SELECT o.id, o.to_role, o.household_id, o.kind, o.payload_json, "
            "m.number, m.lang, m.voice, m.status, m.household_id AS member_household "
            "FROM outbox o JOIN members m ON m.member_id = o.member_id "
            "WHERE o.sent_at IS NULL ORDER BY o.id LIMIT ?",
            (OUTBOX_SCAN,),
        ).fetchall()
        for row in rows:
            if len(out) >= OUTBOX_BATCH:
                break
            payload = json.loads(row["payload_json"])
            role = Role(row["to_role"])
            lang = row["lang"]  # each member's own, read now: a change counts at once
            mandate_id = payload.get("mandate_id")
            # The ref the buttons carry: a prompt_id for a prompt message, else the mandate_id.
            ref = payload.get("prompt_id") if row["kind"] in PROMPT_KINDS else mandate_id
            why = _stale(conn, row["kind"], payload)
            if why is None and row["kind"] not in MEMBER_KINDS and not isinstance(ref, str):
                why = "no_mandate"  # buttons need it
            if why is None and (
                row["status"] != ("invited" if row["kind"] == "join_invite" else "active")
                or row["member_household"] != row["household_id"]
            ):
                why = "no_member"  # removed since the row was written
            message = None
            if why is None:
                try:
                    message = render(
                        row["kind"], role, payload, lang=lang, phrase=settings.safe_phrase
                    )
                except (MissingTemplate, KeyError, TypeError, ValueError) as exc:
                    log.error(
                        "outbox row %s (%s) not rendered: %s",
                        row["id"],
                        row["kind"],
                        type(exc).__name__,
                    )
                    why = "unrenderable"
            if message is None:
                conn.execute(
                    "UPDATE outbox SET sent_at = ? WHERE id = ? AND sent_at IS NULL",
                    (gdb.iso(now), row["id"]),
                )
                gdb.append_audit(
                    conn,
                    row["household_id"],
                    mandate_id if isinstance(mandate_id, str) else None,
                    "outbox_dropped",
                    {"outbox_id": row["id"], "kind": row["kind"], "why": why},
                    now,
                )
                continue
            out.append(
                {
                    "id": row["id"],
                    "number": row["number"],
                    "kind": row["kind"],
                    "text": message.text,
                    "speak": message.speak and bool(row["voice"]),
                    # An "Added" read-back speaks only that line (the text has the full list).
                    **({"spoken": message.spoken} if message.spoken else {}),
                    "lang": lang,
                    # A link button where the channel has one (problem report, payment page). Not
                    # a press.
                    **(
                        {"link": {"label": message.link[0], "url": message.link[1]}}
                        if message.link
                        else {}
                    ),
                    # A problem report's photo: the bot's own random token, never the photo.
                    **(
                        {"photo": payload["photo_token"]}
                        if row["kind"] == "problem_report"
                        and isinstance(payload.get("photo_token"), str)
                        else {}
                    ),
                    "buttons": [
                        {"action": action.value, "ref": ref, "label": text}
                        | ({} if option is None else {"option": option})
                        for (action, text), option in zip(
                            message.buttons,
                            message.options or [None] * len(message.buttons),
                            strict=True,
                        )
                    ],
                }
            )
    return out


# ----- log text ----------------------------------------------------------------------------


def _when(stamp: str) -> str:
    moment = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC)
    return moment.astimezone(IST).strftime("%Y-%m-%d %H:%M:%S")


def log_text(db: gdb.Database, member: sqlite3.Row) -> str:
    """Audit rows as plain text: the whole household for the approver, own orders for an asker.

    No numbers: every member's number is cut out as a last guard.
    """
    conn = db.conn()
    if member["role"] == Role.KID.value:
        rows = conn.execute(
            "SELECT ts, event, mandate_id, data_json FROM audit_log WHERE household_id = ? "
            "ORDER BY seq DESC LIMIT ?",
            (member["household_id"], LOG_ROWS),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT a.ts, a.event, a.mandate_id, a.data_json FROM audit_log a "
            "JOIN mandates m ON m.id = a.mandate_id "
            "WHERE a.household_id = ? AND m.asker_id = ? ORDER BY a.seq DESC LIMIT ?",
            (member["household_id"], member["member_id"], LOG_ROWS),
        ).fetchall()
    numbers = [
        r["number"]
        for r in conn.execute(
            "SELECT number FROM members WHERE household_id = ?", (member["household_id"],)
        )
    ]
    lines = ["Ordr log, newest last. Times are IST."]
    for row in reversed(rows):
        data = json.loads(row["data_json"])
        parts = [_when(row["ts"]), row["event"], (row["mandate_id"] or "-")[:8]]
        if data.get("from") and data.get("to"):
            parts.append(f"{data['from']} -> {data['to']}")
        for key in ("code", "reason", "why", "kind"):
            if isinstance(data.get(key), str):
                parts.append(f"{key}={data[key][:60]}")
        lines.append("  ".join(parts))
    if len(lines) == 1:
        lines.append("No entries yet.")
    text = "\n".join(lines) + "\n"
    for number in numbers:
        text = text.replace(number, "***")
    return text


# ----- routes ------------------------------------------------------------------------------


class ActionIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    message_id: Annotated[str, Field(min_length=1, max_length=200)]
    action: Annotated[str, Field(min_length=1, max_length=50)]
    # A mandate_id for an order button, a prompt_id for any other. Opaque to the bot.
    ref: Annotated[str, Field(min_length=1, max_length=100)]
    option: Annotated[int, Field(ge=0, lt=MAX_OPTIONS)] | None = None  # Pick only


class AckIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    ids: Annotated[list[Annotated[int, Field(ge=1)]], Field(max_length=500)]


router = APIRouter()


@router.post("/action")
async def internal_action(
    body: ActionIn,
    request: Request,
    x_ordr_number: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    actions: Actions = request.app.state.actions
    return await actions.act(
        x_ordr_number or "", body.message_id, body.action, body.ref, body.option
    )


@router.get("/outbox")
async def internal_outbox(request: Request) -> list[dict[str, Any]]:
    return pull_outbox(request.app.state.actions, request.app.state.settings)


@router.post("/outbox/ack")
async def internal_ack(body: AckIn, request: Request) -> dict[str, bool]:
    actions: Actions = request.app.state.actions
    stamp = gdb.iso(actions.gate.clock())
    with actions.db.tx() as conn:
        conn.executemany(
            "UPDATE outbox SET sent_at = ? WHERE id = ? AND sent_at IS NULL",
            [(stamp, outbox_id) for outbox_id in body.ids],
        )
    return {"ok": True}


@router.get("/log", response_class=PlainTextResponse)
async def internal_log(
    request: Request, x_ordr_number: Annotated[str | None, Header()] = None
) -> Any:
    actions: Actions = request.app.state.actions
    member = gdb.member_for_number(actions.db.conn(), x_ordr_number)
    if member is None:
        return JSONResponse({"detail": "forbidden"}, status_code=403)
    return PlainTextResponse(log_text(actions.db, member))


class AskIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    kind: Literal[
        "lang",
        "voice",
        "join",
        "forget",
        "agent_on",
        "agent_off",
        "problem",
        "settings",
        "urgent",
        "approver",
        "daily",
    ]


class ReorderIn(BaseModel):
    """`prepare`: the asker's whole message was a reorder phrase, so order at once if every
    item is back. False: the phrase came with other words, which the model applies."""

    model_config = ConfigDict(extra="forbid", strict=True)

    prepare: bool


class CommandIn(BaseModel):
    """The approver's text, or a shared contact's id ("" when the card had none). One of them."""

    model_config = ConfigDict(extra="forbid", strict=True)

    text: Annotated[str, Field(max_length=4096)] | None = None
    contact: Annotated[str, Field(max_length=64)] | None = None


class ChoiceOptionIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    sku_id: Annotated[str, Field(min_length=1, max_length=200)]
    spin_id: Annotated[str, Field(min_length=1, max_length=200)]


class ChoiceIn(BaseModel):
    """The model's tap question and the item IDs it picked. Labels are not taken: the gate
    writes them from the store's data."""

    model_config = ConfigDict(extra="forbid", strict=True)

    question: Annotated[str, Field(min_length=1, max_length=1000)]
    options: Annotated[list[ChoiceOptionIn], Field(min_length=1, max_length=MAX_OPTIONS - 1)]


@router.post("/choice")
async def internal_choice(
    body: ChoiceIn,
    request: Request,
    x_ordr_number: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    """A tap choice for this asker. See Actions.choice. The gate sends the question itself."""
    actions: Actions = request.app.state.actions
    options = [option.model_dump() for option in body.options]
    return actions.choice(x_ordr_number or "", body.question, options)


class DailyItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    sku_id: Annotated[str, Field(min_length=1, max_length=200)]
    spin_id: Annotated[str, Field(min_length=1, max_length=200)]
    qty: Annotated[int, Field(ge=1, le=10)] = 1


class DailyListIn(BaseModel):
    """Items an asker wants on their daily list. IDs only: names come from the search cache."""

    model_config = ConfigDict(extra="forbid", strict=True)

    items: Annotated[list[DailyItemIn], Field(min_length=1, max_length=6)]


@router.post("/daily_list")
async def internal_daily_list(
    body: DailyListIn,
    request: Request,
    x_ordr_number: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    """The asker's "make this my daily list". The gate checks every item against this
    household's recent searches (rule 5) and sends Save / Cancel. Nothing is saved until the
    asker taps Save (rule 2)."""
    actions: Actions = request.app.state.actions
    items = [item.model_dump() for item in body.items]
    return actions.save_daily_list(x_ordr_number or "", items)


@router.post("/ask")
async def internal_ask(
    body: AskIn,
    request: Request,
    x_ordr_number: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    """Show the language or voice buttons to this number's member, the Forget buttons to an
    asker, or the Join buttons to an invited one. Changes nothing itself."""
    actions: Actions = request.app.state.actions
    return actions.ask(x_ordr_number or "", body.kind)


@router.post("/reorder")
async def internal_reorder(
    body: ReorderIn,
    request: Request,
    x_ordr_number: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    """ "Same as last time" from an asker. See Actions.reorder."""
    actions: Actions = request.app.state.actions
    return await actions.reorder(x_ordr_number or "", prepare=body.prepare)


@router.post("/where")
async def internal_where(
    request: Request, x_ordr_number: Annotated[str | None, Header()] = None
) -> dict[str, Any]:
    """ "Where is my order" from an asker. See Actions.where_is. Read only."""
    actions: Actions = request.app.state.actions
    return await actions.where_is(x_ordr_number or "")


@router.post("/command")
async def internal_command(
    body: CommandIn,
    request: Request,
    x_ordr_number: Annotated[str | None, Header()] = None,
) -> Any:
    """The approver's words: add, a contact card, a label, remove. See Actions.command."""
    if (body.text is None) == (body.contact is None):
        return JSONResponse({"detail": "text or contact"}, status_code=422)
    actions: Actions = request.app.state.actions
    return actions.command(x_ordr_number or "", text=body.text, contact=body.contact)


class ProblemNoteIn(BaseModel):
    """The asker's voice note (as text) or photo (the bot's random token) while a problem
    report waits to be sent. One of them."""

    model_config = ConfigDict(extra="forbid", strict=True)

    text: Annotated[str, Field(min_length=1, max_length=4096)] | None = None
    photo: Annotated[str, Field(min_length=16, max_length=64)] | None = None


@router.post("/problem_note")
async def internal_problem_note(
    body: ProblemNoteIn,
    request: Request,
    x_ordr_number: Annotated[str | None, Header()] = None,
) -> Any:
    """See Actions.problem_note. `none`: no report is waiting, handle the message as usual."""
    if (body.text is None) == (body.photo is None):
        return JSONResponse({"detail": "text or photo"}, status_code=422)
    actions: Actions = request.app.state.actions
    return actions.problem_note(x_ordr_number or "", text=body.text, photo_token=body.photo)


class EventIn(BaseModel):
    """Something the bot saw and the log should show. A fixed list: never free text."""

    model_config = ConfigDict(extra="forbid", strict=True)

    event: Literal["question_blocked"]
    why: Literal["digits", "link", "handle", "secret"]


@router.post("/event")
async def internal_event(
    body: EventIn,
    request: Request,
    x_ordr_number: Annotated[str | None, Header()] = None,
) -> Any:
    """One audit row for an active asker's household. Only the kind of problem, never the
    question: it may hold the very number or link that was blocked."""
    actions: Actions = request.app.state.actions
    with actions.db.tx() as conn:
        member = gdb.member_for_number(conn, x_ordr_number)
        if member is None or member["role"] != Role.PARENT.value:
            return JSONResponse({"detail": "forbidden"}, status_code=403)
        gdb.append_audit(
            conn,
            member["household_id"],
            None,
            body.event,
            {"by": member["member_id"], "why": body.why},
            now=actions.gate.clock(),
        )
    return {"ok": True}


class NudgeIn(BaseModel):
    """Trigger the daily nudge now (console or demo, PRD v1.5 s. 9E)."""

    model_config = ConfigDict(extra="forbid", strict=True)

    number: Annotated[str, Field(min_length=1, max_length=20)] | None = None


@router.post("/nudge")
async def internal_nudge(request: Request, body: NudgeIn | None = None) -> Any:
    """Send the daily nudge now to one asker (if `number` is set) or all active askers."""
    actions: Actions = request.app.state.actions
    return actions.nudge.nudge_now(number=body.number if body is not None else None)


@router.get("/member")
async def internal_member(
    request: Request, x_ordr_number: Annotated[str | None, Header()] = None
) -> Any:
    """Who is this number, right now. Only from the header. Unknown, removed or expired: 404.

    An invited number is found with status "invited": its messages only bring the Join buttons.
    """
    actions: Actions = request.app.state.actions
    member = gdb.member_for_number(actions.db.conn(), x_ordr_number, invited=True)
    if member is None:
        return JSONResponse({"detail": "not_found"}, status_code=404)
    return {
        "member_id": member["member_id"],
        "role": member["role"],
        "lang": member["lang"],
        "voice": bool(member["voice"]),
        "label": member["label"],
        "status": member["status"],
        # A problem report waits for an optional voice note or photo (PRD v1.5 s. 9D). Only a
        # hint for the bot's routing: the gate checks the window again when the note comes.
        "problem_open": member["status"] == "active"
        and gdb.prompt_open(
            actions.db.conn(), member["member_id"], PromptKind.PROBLEM_SEND, actions.gate.clock()
        ),
    }


@router.get("/prepared")
async def internal_prepared(
    request: Request, x_ordr_number: Annotated[str | None, Header()] = None
) -> Any:
    """True when an active asker has an unexpired PREPARED order waiting for Confirm."""
    actions: Actions = request.app.state.actions
    member = gdb.member_for_number(actions.db.conn(), x_ordr_number)
    if not gdb.is_active(member) or member["role"] != Role.PARENT.value:
        return JSONResponse({"detail": "not_found"}, status_code=404)
    return {"open": gdb.prepared_open(actions.db.conn(), member["member_id"], actions.gate.clock())}


# ----- the app -----------------------------------------------------------------------------


def create_app(
    settings: Settings | None = None,
    *,
    store: StoreClient | None = None,
    upi: SimulatedUpi | None = None,
    clock: Any = gdb.utc_now,
    sweep_seconds: float = SWEEP_SECONDS,
) -> FastAPI:
    """Build the one Gate and one Actions, then the app. `store`, `upi`, `clock`: for tests."""
    settings = settings or Settings()
    check_settings(settings)
    try:
        actions = build_actions(settings, store=store, upi=upi, clock=clock)
    except (WeakInternalToken, WeakServerKey) as exc:
        raise StartupError(str(exc)) from exc
    warn_if_no_household(actions.db)
    gate = actions.gate
    set_gate(gate)
    mcp_app = mcp.http_app(path="/mcp")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with mcp_app.lifespan(app):
            timer = asyncio.create_task(sweep_forever(actions, sweep_seconds))
            try:
                yield
            finally:
                timer.cancel()
                with suppress(asyncio.CancelledError):
                    await timer
                set_gate(None)

    app = FastAPI(
        title="Ordr gate", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
    )
    app.state.actions = actions
    app.state.settings = settings
    app.add_middleware(InternalAuth, token=settings.internal_token.strip().encode("utf-8"))
    app.add_middleware(metrics.MetricsMiddleware, service="gate")  # outermost: counts refusals too
    app.include_router(router, prefix="/internal")
    app.mount("/", mcp_app)  # last, so /internal is matched first. MCP is at /mcp
    return app


async def serve(app: FastAPI, agent_port: int) -> None:
    """The gate app on PORT and, unless AGENT_PORT is 0, the agent app on its own port. One
    process, one event loop, one Gate. When either server stops, both stop."""
    configs = [uvicorn.Config(app, host=HOST, port=PORT, access_log=False, log_level="info")]
    if agent_port:
        agent_app = create_agent_app(app.state.actions.gate)
        configs.append(
            uvicorn.Config(
                agent_app, host=HOST, port=agent_port, access_log=False, log_level="info"
            )
        )
    servers = [uvicorn.Server(config) for config in configs]
    tasks = [asyncio.create_task(server.serve()) for server in servers]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for server in servers:
            server.should_exit = True
        await asyncio.gather(*tasks, return_exceptions=True)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        settings = Settings()
        app = create_app(settings)
        metrics.enable(settings.metrics_db_path, "gate")
    except StartupError as exc:
        print(f"The gate cannot start: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
    if settings.agent_port:
        log.info(
            "agent endpoint on %s:%s (tunnel this one, never %s)", HOST, settings.agent_port, PORT
        )
    asyncio.run(serve(app, settings.agent_port))


if __name__ == "__main__":
    main()
