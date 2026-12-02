"""The five assistant tools, as plain async methods (TRD section 6, N5).

The household always comes from `authenticate`, which reads the webhook's two headers. No method
takes a household, address, total or approval from the model.

Rules kept here (CLAUDE.md 1, 4, 5, 6, 7, 8):
- Item IDs must come from a search by this household in the last `search_result_ttl_minutes`.
- The mandate row is reserved before the store cart is touched. Every failure after that moves it
  to ABORTED, so the account is never stuck.
- The kid's cart is never replaced without their tap. "Ours" means the live cart hash equals the
  hash of the latest mandate that has one, unless that mandate was handed off (Open in store).
  Anything else is treated as the kid's.
- Caps and the price ceiling are checked on `max_total`, which the gate computes from the cart
  it read back, never from the model: total + slack, lowered to the per-order cap and to what
  is left of the monthly cap. Only a total over a cap is refused.
- No store call runs inside a database transaction. One asyncio lock per store account covers
  prepare and fill.
- Nothing here calls `checkout`.
- The queue (PRD v1.5 s. 6): while another asker's order has the account, a new order is HELD
  in Ordr: only the item list, never the store cart, never priced. `release_next` takes the
  oldest held order once the account is free, searches each item again (rule 5, never a swap)
  and then runs the normal path, so rule 7 and every check are unchanged. An unreviewed
  NEEDS_REVIEW refuses new orders instead: the last order may have been placed. After "Not
  now", releases pause (`gdb.RELEASE_PAUSE`) unless the store cart is seen empty.
- Add item (PRD v1.5 s. 5): the asker's own tap on "Add item" opens a 10 minute add window for
  their PREPARED mandate (an unused `add` prompt for that asker, written by `Actions`). While it
  is open, `prepare_order` takes only the NEW items: an item already on the old list (same
  sku_id and spin_id) is ignored and keeps its old quantity, and the gate adds the rest to the
  old mandate's lines itself, so the model cannot drop or change an old line. A quantity is
  changed by plain speech (a normal replace), not by Add item. If nothing new is left, the
  gate says so (`add_refused`) and changes nothing. New items must come from a search in the
  last 15 minutes (rule 5). The old lines were checked when that mandate was made and are held
  by the gate (never typed by the model), so they are not searched again; the store's own cart
  read-back after the fill still checks stock and price for all of them (`compare_cart`).
  The old read-back stays valid until the new one exists: while the store cart is still exactly
  the old mandate's (its hash, so it is Ordr's own: rule 7), the merged list is tried in the
  store cart first (`_try_add`) and the caps, stock and size checks run on what the store reads
  back. If any fails, the old lines are written back, the cart is read again and must hash the
  same as the old mandate (rule 8 stays the final word at Approve), and the asker gets a fixed
  `add_refused` message. The old mandate stays PREPARED, its buttons work and the window stays
  open. If the old lines cannot be put back and verified, the old mandate is aborted and the
  asker told (never left half-valid). Only after the try works is the asker's draft replaced:
  new mandate_id, read-back. The window is used (closed) in the same transaction as the
  replace. Only for the asker's own bot, never an agent's key, and never for a reorder.
- Reorder (PRD v1.5 s. 7): "same as last time" takes this asker's newest PAID order and
  searches each item again, like a release (rule 5, never a swap). Only when every item is back,
  in stock, does it run the normal prepare_order. Otherwise nothing is ordered and the model
  gets the found and missing items, to ask about.
"""

import asyncio
import hmac
import json
import logging
import sqlite3
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

from ordr.config import Policy
from ordr.contracts import Cart, PromptKind, Role, State
from ordr.gate import db as gdb
from ordr.gate.binding import canonical_json, cart_hash
from ordr.gate.db import Database, OutboxMsg, append_audit, enqueue, transition
from ordr.gate.messages import MessageTooLong, check_fits
from ordr.gate.store_client import StoreClient, StoreProduct, StoreUnavailable
from ordr.untrusted import clean_product_text


@dataclass(frozen=True)
class Limits:
    """A household's caps in paise. `cod` 0 means cash on delivery is off, `daily` 0 means
    no daily cap. `reminder` is minutes before the approver is reminded of a card."""

    per_order: int
    monthly: int
    cod: int
    daily: int = 0
    reminder: int = 10


log = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
MIN_TOKEN_BYTES = 32
MAX_QUERY_CHARS = 100

# States where abort_order may stop the order. After Approve it is too late to stop.
ABORTABLE = frozenset(
    {
        State.HELD,
        State.WAITING_FOR_CART,
        State.PREPARED,
        State.PARENT_CONFIRMED,
        State.HANDOFF_WARNED,
    }
)
BOTH = (Role.PARENT, Role.KID)
# How long the asker's "Add item" tap keeps the add window open (PRD v1.5 s. 5).
ADD_WINDOW = timedelta(minutes=10)
# A kid card exists only once the parent has confirmed.
KID_HAS_CARD = frozenset({State.PARENT_CONFIRMED, State.HANDOFF_WARNED})
# Counted against the monthly cap (PRD section 6, "Caps").
MONTH_STATES = (
    State.PLACED_PENDING_PAYMENT,
    State.PAID,
    State.COMMITTING,
    State.APPROVED,
    State.PARENT_CONFIRMED,
    State.NEEDS_REVIEW,
)
# Possible earlier orders for the duplicate warning.
DUPLICATE_STATES = (
    State.PLACED_PENDING_PAYMENT,
    State.PAID,
    State.NEEDS_REVIEW,
    State.HANDED_OFF,
)
# Ends where Ordr wrote to the store cart and the order did not go ahead. A cart still exactly
# as Ordr wrote it is emptied (`_tidy_cart`). Not emptied: HANDED_OFF (the approver's now),
# BLOCKED (left for the approver to look at), and ends after checkout (the store emptied it).
NO_ORDER_ENDS = frozenset({State.ABORTED, State.REJECTED, State.EXPIRED})
# Audit events for the store cart: Ordr wrote it, then emptied it or left it to the approver.
CART_FILLED, CART_CLEARED, CART_KEPT = "store_cart_filled", "store_cart_cleared", "store_cart_kept"


class GateError(Exception):
    """A short error code for the assistant (TRD section 6). `reason` goes to the log only."""

    def __init__(self, code: str, reason: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.reason = reason or code


VIA_AGENT = "agent"


class AccessDenied(GateError):
    """Bad internal token, unknown or removed number, or not an asker. Looks like `not_found`."""

    def __init__(self) -> None:
        super().__init__("not_found", "access_denied")


class WeakInternalToken(Exception):
    """INTERNAL_TOKEN is empty or shorter than 32 bytes. The gate does not start."""


@dataclass(frozen=True)
class Caller:
    """Who is calling. Built by `caller_for` from a member row, never from a tool argument.

    The row is found by number for the bot (`Gate.authenticate`) and by key hash for an
    outside agent (`Gate.authenticate_key`). Both use `caller_for`. `via` is only recorded:
    it changes no check, and an agent's order still needs the asker's Confirm tap.
    """

    household_id: str
    member_id: str
    role: Role
    via: str = "whatsapp"


def caller_for(member: sqlite3.Row | None, via: str = "whatsapp") -> Caller:
    """An active asker, or the active approver through their own agent key (one tap, PRD v1.5
    s. 11). The approver's WhatsApp words never reach the tools: by number, askers only."""
    if member is None or member["status"] != "active":
        raise AccessDenied
    if member["role"] != Role.PARENT.value and not (
        member["role"] == Role.KID.value and via == VIA_AGENT
    ):
        raise AccessDenied
    return Caller(member["household_id"], member["member_id"], Role(member["role"]), via)


def _marks(states: Sequence[State]) -> str:
    return ", ".join("?" for _ in states)


def _values(states: Sequence[State]) -> list[str]:
    return [s.value for s in states]


def store_for(
    store: StoreClient, account: str | None, primary_account: str | None = None
) -> StoreClient:
    """Scope `store` to `account` only when it differs from the household's primary account."""
    if (
        not account
        or (primary_account is not None and account == primary_account)
        or not hasattr(store, "for_account")
    ):
        return store
    return store.for_account(account)


class Gate:
    def __init__(
        self,
        db: Database,
        store: StoreClient,
        policy: Policy,
        internal_token: str,
        clock: Callable[[], datetime] = gdb.utc_now,
    ) -> None:
        token = internal_token.strip().encode("utf-8")
        if len(token) < MIN_TOKEN_BYTES:
            raise WeakInternalToken(f"INTERNAL_TOKEN must be at least {MIN_TOKEN_BYTES} bytes")
        self.db = db
        self.store = store
        self.policy = policy
        self._token = token
        self.clock = clock
        self._locks: dict[str, asyncio.Lock] = {}
        # Set by Actions to sweep_payments, so an ignored payment does not block a new order.
        self.before_prepare: Callable[[], Awaitable[Any]] | None = None
        # Set by Actions: the approver card's buttons (Open in store only with STORE_APP_URL).
        # Used for the one card of a self-order (the approver's own AI made the list).
        self.card_buttons: Callable[[], list[str]] = lambda: ["approve", "reject"]

    # ----- caller ----------------------------------------------------------------------

    def authenticate(self, token: str | None, number: str | None) -> Caller:
        """Constant-time token check, then the active asker with this number, looked up now."""
        sent = (token or "").strip().encode("utf-8", errors="replace")
        if not hmac.compare_digest(sent, self._token):
            raise AccessDenied
        return caller_for(gdb.member_for_number(self.db.conn(), number))

    def authenticate_key(self, key: str | None) -> Caller:
        """An outside agent's key (Phase 2): the active asker whose live key it is, now.

        The internal token is never a key: it has no key prefix and no row."""
        return caller_for(gdb.member_for_key(self.db.conn(), key), via=VIA_AGENT)

    def account_lock(self, store_account: str) -> asyncio.Lock:
        return self._locks.setdefault(store_account, asyncio.Lock())

    def _household(self, conn: sqlite3.Connection, caller: Caller) -> sqlite3.Row:
        """The caller's household, after checking they are still an active asker in it."""
        member = gdb.get_member(conn, caller.member_id)
        if member is None or member["household_id"] != caller.household_id:
            raise AccessDenied
        caller_for(member, caller.via)
        row = gdb.get_household(conn, caller.household_id)
        if row is None:
            raise AccessDenied
        return row

    def _owned(self, conn: sqlite3.Connection, caller: Caller, mandate_id: str) -> sqlite3.Row:
        """The caller's own mandate. Another asker's, even in the same household, is not found."""
        row = gdb.get_mandate(conn, mandate_id) if isinstance(mandate_id, str) else None
        if (
            row is None
            or row["household_id"] != caller.household_id
            or row["asker_id"] != caller.member_id
        ):
            raise GateError("not_found")
        return row

    # ----- search_products -------------------------------------------------------------

    async def search_products(self, caller: Caller, query: str) -> dict[str, Any]:
        query = " ".join(query.split())
        if not query or len(query) > MAX_QUERY_CHARS:
            raise GateError("not_found", "bad_query")
        household = self._household(self.db.conn(), caller)
        try:
            products = await self.store.search_products(household["address_id"], query)
        except StoreUnavailable as exc:
            raise GateError("store_error", str(exc)) from exc
        out = []
        with self.db.tx() as conn:
            _record_search(conn, household["id"], products, self.clock())
            usuals = gdb.usuals_for(conn, caller.member_id)  # this asker's, not the household's
        for p in products:
            qty = usuals.get((p.sku_id, p.spin_id)) if p.in_stock else None
            marks = {"usual": True, "usual_qty": qty} if qty else {"usual": False}
            out.append({**_for_model(_product_dict(p)), **marks})
        return {"products": out}

    # ----- prepare_order ---------------------------------------------------------------

    async def prepare_order(
        self, caller: Caller, items: Sequence[Mapping[str, Any]], *, merge_add: bool = True
    ) -> dict:
        """Build the cart. With an open add window for the caller's PREPARED order, `items` are
        only the new ones and the gate adds them to the old lines. `merge_add=False`: never
        (a reorder replaces the draft as before)."""
        request = _merge_request(items)
        household = self._household(self.db.conn(), caller)
        if self.before_prepare is not None:
            await self.before_prepare()
        member = gdb.get_member(self.db.conn(), caller.member_id)
        target = (
            gdb.target_approver_for(self.db.conn(), household["id"], member)
            if member is not None
            else None
        )
        account = gdb.approver_store_account(household, target)
        approver_id = target["member_id"] if target is not None else None
        async with self.account_lock(account):
            gdb.expire_due(self.db, self.clock())
            await self._end_pause_if_empty(household, account)
            plan = None
            if merge_add and caller.via != VIA_AGENT:
                plan = add_plan(
                    self.db.conn(), household["id"], caller.member_id, request, self.clock()
                )
            wrote = False  # the store cart now holds the merged list, written by `_try_add`
            if plan is not None:
                if not plan.fresh:
                    self._refuse_add(household, caller, "already_on_order")
                self._check_search(household, plan.fresh)
                wrote = await self._try_add(household, caller, plan)
            try:
                mandate_id, held = self._reserve(
                    household,
                    caller,
                    request,
                    plan=plan,
                    approver_id=approver_id,
                    store_account=account,
                )
            except BaseException:
                if wrote:  # the old read-back must stay exactly as it was
                    await self._put_back(household, caller, plan)
                raise
            if not held:
                try:
                    live = (
                        None
                        if wrote
                        else await store_for(
                            self.store, account, household["store_account"]
                        ).get_cart()
                    )
                    if not wrote and not self._is_ours(account, live):
                        self._ask_kid(household, caller.member_id, mandate_id, live)
                        return {"mandate_id": mandate_id, "status": "waiting_for_kid"}
                except StoreUnavailable as exc:
                    self._abort(mandate_id, "store_error", str(exc))
                    raise GateError("store_error", str(exc)) from exc
                except BaseException:
                    self._abort(mandate_id, "internal", "error before fill")
                    raise
                return await self._fill(mandate_id)
        # Held. If the account is in fact free, release now rather than at the next sweep.
        await self.release_safely(account)
        return {"mandate_id": mandate_id, "status": "held"}

    def _reserve(
        self,
        household: sqlite3.Row,
        caller: Caller,
        request: list[dict],
        *,
        plan: "AddPlan | None" = None,
        approver_id: str | None = None,
        store_account: str | None = None,
    ) -> tuple[str, bool]:
        """Check item IDs, replace the caller's own open draft, reserve the row. One transaction.

        Returns (mandate_id, held). Another asker's order is never replaced: while it has the
        account, or orders are already held, or releases are paused, this one is HELD. Refused:
        an unreviewed NEEDS_REVIEW (`needs_review`), the caller's own order past PREPARED or
        already held (`order_already_open`), MAX_HELD held (`queue_full`).

        With an add `plan` (see the module note) the new items are checked against the search
        cache, the plan is checked again against the open window, the old mandate's lines are
        merged with them, and the window is used, all in this one transaction.
        """
        now = self.clock()
        added: list[dict] | None = None
        with self.db.tx() as conn:
            if plan is not None:
                again = add_plan(conn, household["id"], caller.member_id, request, now)
                if again is None or again.old["id"] != plan.old["id"] or again.fresh != plan.fresh:
                    raise GateError("not_found", "add window changed")
                # `use_text_prompt` is the one atomic use: only if it counts is the window open.
                if gdb.use_text_prompt(conn, caller.member_id, PromptKind.ADD, now) is None:
                    raise GateError("not_found", "add window closed")
                request, added = again.merged, again.added
            else:
                _search_check(conn, household["id"], request, now, self.policy)
            account = store_account or household["store_account"]
            blocking = conn.execute(
                f"SELECT id, household_id, asker_id, state, reviewed_at FROM mandates "  # noqa: S608
                f"WHERE store_account = ? AND (state IN ({_marks(list(gdb.OPEN_STATES))}) "
                "OR (state = 'NEEDS_REVIEW' AND reviewed_at IS NULL))",
                (account, *_values(sorted(gdb.OPEN_STATES))),
            ).fetchall()
            # An unreviewed NEEDS_REVIEW holds new orders, never refuses them (PRD v1.5 s. 9E,
            # 2 Dec): nothing goes in the store cart, and the queue releases nothing until the
            # approver taps "I have checked it" (`account_busy`).
            review = any(State(row["state"]) is State.NEEDS_REVIEW for row in blocking)
            blocking = [row for row in blocking if State(row["state"]) is not State.NEEDS_REVIEW]
            mine = conn.execute(
                "SELECT 1 FROM mandates WHERE asker_id = ? AND state = 'HELD'", (caller.member_id,)
            ).fetchone()
            if mine is not None:
                raise GateError("order_already_open", "already held")
            others = False
            for row in blocking:
                state = State(row["state"])
                if row["household_id"] != household["id"] or row["asker_id"] != caller.member_id:
                    others = True
                    continue
                if state not in (State.WAITING_FOR_CART, State.PREPARED):
                    raise GateError("order_already_open", state.value)
                if not transition(
                    conn,
                    row["id"],
                    state,
                    State.ABORTED,
                    event="replaced",
                    set_fields={"reason": "replaced by a new order"},
                    now=now,
                ):
                    raise GateError("order_already_open", "lost a race")
            # Replacing your own draft keeps your turn. Otherwise wait behind anyone held, and
            # while releases are paused after "Not now" (at most one Replace prompt per pause).
            replaced_own = bool(blocking) and not others
            held = (
                review
                or others
                or (
                    not replaced_own
                    and (
                        gdb.held_count(conn, account) > 0 or gdb.releases_paused(conn, account, now)
                    )
                )
            )
            try:
                mandate_id = gdb.create_mandate(
                    conn,
                    household_id=household["id"],
                    asker_id=caller.member_id,
                    request_json=canonical_json(
                        {
                            "items": request,
                            **({"added": added} if added else {}),
                            **({"via": VIA_AGENT} if caller.via == VIA_AGENT else {}),
                        }
                    ).decode("utf-8"),
                    ttl=timedelta(minutes=self.policy.mandate_ttl_minutes),
                    now=now,
                    held=held,
                    approver_id=approver_id,
                    store_account=account,
                )
            except gdb.OrderAlreadyOpen as exc:
                raise GateError("order_already_open", "unique index") from exc
            except gdb.AlreadyHeld as exc:
                raise GateError("order_already_open", "already held") from exc
            except gdb.QueueFull as exc:
                raise GateError("queue_full") from exc
            if held:
                enqueue(
                    conn,
                    household["id"],
                    OutboxMsg(
                        Role.PARENT,
                        "held",
                        {
                            "mandate_id": mandate_id,
                            "approver_label": approver_label(conn, household["id"]),
                            **({"review": True} if review else {}),
                        },
                    ),
                )
            return mandate_id, held

    def _check_search(self, household: sqlite3.Row, items: Sequence[Mapping[str, Any]]) -> None:
        """Rule 5: every item came from this household's search in the last 15 minutes."""
        _search_check(self.db.conn(), household["id"], items, self.clock(), self.policy)

    def _refuse_add(
        self, household: sqlite3.Row, caller: Caller, why: str, cap_paise: int | None = None
    ) -> None:
        """Tell the asker, in fixed words, that the add changed nothing, and refuse. The gate
        speaks, so the bot says nothing more (`add_refused`). Own transaction: kept even though
        the tool call fails."""
        with self.db.tx() as conn:
            gdb.enqueue_to(
                conn,
                caller.member_id,
                "add_refused",
                {"why": why, **({"cap_paise": cap_paise} if cap_paise is not None else {})},
            )
            append_audit(
                conn,
                household["id"],
                None,
                "add_refused",
                {"why": why, "by": caller.member_id},
                self.clock(),
            )
        raise GateError("add_refused", why)

    async def _try_add(self, household: sqlite3.Row, caller: Caller, plan: "AddPlan") -> bool:
        """Try the merged list in the store cart while the old read-back is still the order.

        True: the cart holds the merged list and it passed the caps, stock and size checks (the
        normal path then makes the new mandate). False: the live cart is not exactly the old
        mandate's (someone changed it: rule 7), so nothing is written and the normal path
        decides. Any failure: the old lines are put back and checked, and the asker is told
        (`add_refused`), or, if that cannot be done, the old order is ended and they are told.
        """
        old = plan.old
        try:
            live = await self.store.get_cart()
        except StoreUnavailable:
            self._refuse_add(household, caller, "other")
        if cart_hash(live, store=self.store.store_id) != old["cart_hash"]:
            return False
        why, cap = "other", None
        try:
            await self.store.update_cart(
                household["address_id"],
                [(i["sku_id"], i["spin_id"], i["qty"]) for i in plan.merged],
            )
            cart = await self.store.get_cart()
            problem = compare_cart(plan.merged, cart, household)
            if problem == "below_minimum":
                raise GateError("below_minimum", problem)
            if problem:
                raise GateError("not_available", problem)
            self._check_caps(old, cart, self.clock())
            return True
        except GateError as exc:
            if exc.code == "over_cap":
                caps = self.limits(self.db.conn(), household["id"])
                if exc.reason == "per_month":
                    why, cap = "over_cap_month", caps.monthly
                elif exc.reason == "per_day":
                    why, cap = "over_cap_day", caps.daily
                else:
                    why, cap = "over_cap_order", caps.per_order
        except StoreUnavailable:
            pass
        except BaseException:
            await self._put_back(household, caller, plan)
            raise
        if not await self._put_back(household, caller, plan):
            raise GateError("store_error", "could not put the old order back")
        self._refuse_add(household, caller, why, cap)
        return False  # unreachable: _refuse_add raises

    async def _put_back(self, household: sqlite3.Row, caller: Caller, plan: "AddPlan") -> bool:
        """Write the old mandate's lines back and check the cart hashes as the old mandate did.
        If that cannot be shown, the old order is ended (never left looking valid) and the asker
        told. Returns True if the old order is intact."""
        old = plan.old
        try:
            await self.store.update_cart(
                household["address_id"],
                [(i["sku_id"], i["spin_id"], i["qty"]) for i in plan.old_items],
            )
            live = await self.store.get_cart()
            if cart_hash(live, store=self.store.store_id) == old["cart_hash"]:
                with self.db.tx() as conn:
                    append_audit(conn, household["id"], old["id"], "add_undone", {}, self.clock())
                return True
        except Exception as exc:  # the store may be down: the same answer as a cart that differs
            log.error("old cart not put back: %s", type(exc).__name__)
        with self.db.tx() as conn:
            transition(
                conn,
                old["id"],
                State.PREPARED,
                State.ABORTED,
                event="add_undo_failed",
                set_fields={"reason": "old cart could not be restored"},
                outbox=[OutboxMsg(Role.PARENT, "order_failed", {"code": "store_error"})],
                now=self.clock(),
            )
        return False

    def _is_ours(self, store_account: str, live: Cart) -> bool:
        """An empty cart, or one whose hash is the latest Ordr cart for this account.

        A cart handed to the approver by Open in store is theirs from then on, even though Ordr
        filled it: they may be checking it out in the store app right now (rule 7)."""
        if not live.lines:
            return True
        row = (
            self.db.conn()
            .execute(
                "SELECT cart_hash, state FROM mandates WHERE store_account = ? "
                "AND cart_hash IS NOT NULL ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (store_account,),
            )
            .fetchone()
        )
        return (
            row is not None
            and row["state"] != State.HANDED_OFF.value
            and row["cart_hash"] == cart_hash(live, store=self.store.store_id)
        )

    def _ask_kid(self, household: sqlite3.Row, asker_id: str, mandate_id: str, live: Cart) -> None:
        """Queue Replace / Not now for the approver and a waiting notice for the asker."""
        now = self.clock()
        with self.db.tx() as conn:
            if gdb.get_mandate(conn, mandate_id)["state"] != State.WAITING_FOR_CART.value:
                return  # stopped or expired while we looked
            ask = {
                "mandate_id": mandate_id,
                "asker_label": asker_label(conn, asker_id),
                "item_count": sum(line.qty for line in live.lines),
                "line_count": len(live.lines),
            }
            enqueue(conn, household["id"], OutboxMsg(Role.KID, "replace_cart", ask))
            enqueue(
                conn,
                household["id"],
                OutboxMsg(
                    Role.PARENT,
                    "waiting_for_kid",
                    {
                        "mandate_id": mandate_id,
                        "approver_label": approver_label(conn, household["id"]),
                    },
                ),
            )
            append_audit(conn, household["id"], mandate_id, "waiting_for_kid", {}, now)

    # ----- fill ------------------------------------------------------------------------

    async def fill_cart(self, mandate_id: str) -> dict[str, str]:
        """For the Replace button. Fills the store cart for a WAITING_FOR_CART mandate.

        On failure the mandate is ABORTED, both people are told, and GateError is raised.
        """
        with self.db.tx() as conn:
            row = gdb.get_mandate(conn, mandate_id)
        if row is None:
            raise GateError("not_found")
        async with self.account_lock(row["store_account"]):
            return await self._fill(mandate_id, notify=BOTH)

    async def _fill(self, mandate_id: str, *, notify: Sequence[Role] = ()) -> dict[str, str]:
        """Caller holds the account lock."""
        with self.db.tx() as conn:
            row = gdb.get_mandate(conn, mandate_id)
            if row is None or row["state"] != State.WAITING_FOR_CART.value:
                raise GateError("not_found", "not waiting for a cart")
            household = gdb.get_household(conn, row["household_id"])
        request = json.loads(row["request_json"])["items"]
        with self.db.tx() as conn:  # from here the store cart may hold this order's items
            append_audit(conn, row["household_id"], mandate_id, CART_FILLED, {}, self.clock())
        account = row["store_account"]
        store = store_for(self.store, account, household["store_account"])
        try:
            await store.update_cart(
                household["address_id"], [(i["sku_id"], i["spin_id"], i["qty"]) for i in request]
            )
            cart = await store.get_cart()
            problem = compare_cart(request, cart, household)
            if problem == "below_minimum":  # its own words: adding items fixes it
                raise GateError("below_minimum", problem)
            if problem:
                raise GateError("not_available", problem)
            self._prepare(row, household, request, cart)
        except GateError as exc:
            self._abort(mandate_id, exc.code, exc.reason, notify)
            await self._tidy_safely(row["store_account"])
            raise
        except StoreUnavailable as exc:
            self._abort(mandate_id, "store_error", str(exc), notify)
            await self._tidy_safely(row["store_account"])
            raise GateError("store_error", str(exc)) from exc
        except BaseException:
            self._abort(mandate_id, "internal", "unexpected error")
            raise
        out = {"mandate_id": mandate_id, "status": "prepared"}
        if gdb.is_self_order(self.db.conn(), mandate_id):
            out["one_tap"] = True
        return out

    def limits(self, conn: sqlite3.Connection, household_id: str) -> Limits:
        """The household's caps: the approver's own (PRD v1.5 s. 9E), else policy.json."""
        row = gdb.get_limits(conn, household_id)
        reminder = self.policy.approver_reminder_minutes
        if row is None:
            return Limits(
                self.policy.per_order_cap_paise,
                self.policy.monthly_cap_paise,
                self.policy.emergency_cod_cap_paise,
                0,
                reminder,
            )
        return Limits(
            row["per_order_cap_paise"],
            row["monthly_cap_paise"],
            row["cod_cap_paise"],
            row["daily_cap_paise"] or 0,
            row["reminder_minutes"] or reminder,
        )

    def _check_caps(self, row: sqlite3.Row, cart: Cart, now: datetime) -> int:
        """The caps and the size check on a cart the store read back. Returns the price ceiling.
        Writes nothing. Raises over_cap (reason per_order, per_day or per_month) or
        order_too_large."""
        # Ceiling = total + slack, never above a cap. Only the total itself can be over a cap:
        # a Rs 1,480 cart under a Rs 1,500 cap gets a Rs 1,500 ceiling, not a refusal.
        caps = self.limits(self.db.conn(), row["household_id"])
        if cart.total_paise > caps.per_order:
            raise GateError("over_cap", "per_order")
        max_total = min(cart.total_paise + self.policy.surge_ceiling_paise, caps.per_order)
        try:  # every card must show every item line and the address, in full
            check_fits(
                [
                    {
                        "name": ln.name,
                        "pack": ln.pack,
                        "qty": ln.qty,
                        "unit_price_paise": ln.unit_price_paise,
                    }
                    for ln in cart.lines
                ],
                cart.fees_paise,
                cart.total_paise,
                max_total,
                cart.address_text,
            )
        except (MessageTooLong, ValueError) as exc:
            raise GateError("order_too_large", type(exc).__name__) from exc
        with self.db.tx() as conn:
            left = caps.monthly - self.spent_this_month(conn, row, now)
            day_left = caps.daily - self.spent_today(conn, row, now) if caps.daily else None
        if cart.total_paise > left:
            raise GateError("over_cap", "per_month")
        if day_left is not None:
            if cart.total_paise > day_left:
                raise GateError("over_cap", "per_day")
            left = min(left, day_left)
        # Only ever lowers the ceiling, so the cards checked above still fit.
        return min(max_total, left)

    def _prepare(
        self, row: sqlite3.Row, household: sqlite3.Row, request: list[dict], cart: Cart
    ) -> None:
        """Caps, duplicate check, then WAITING_FOR_CART to PREPARED with the read-back queued."""
        now = self.clock()
        max_total = self._check_caps(row, cart, now)
        digest = cart_hash(cart, store=self.store.store_id)
        with self.db.tx() as conn:
            duplicate = self._is_duplicate(conn, row["store_account"], digest, now)
            cart_json = canonical_json(
                {
                    "items": [[ln.sku_id, ln.spin_id, ln.qty] for ln in cart.lines],
                    "address_id": cart.address_id,
                    "address_text": cart.address_text,
                }
            ).decode("utf-8")
            quote_json = canonical_json(
                {
                    "lines": [
                        {
                            "sku_id": ln.sku_id,
                            "spin_id": ln.spin_id,
                            "qty": ln.qty,
                            "name": ln.name,
                            "pack": ln.pack,
                            "unit_price_paise": ln.unit_price_paise,
                        }
                        for ln in cart.lines
                    ],
                    "fees_paise": cart.fees_paise,
                    "total_paise": cart.total_paise,
                    "max_total_paise": max_total,
                }
            ).decode("utf-8")
            usuals = gdb.usuals_for(conn, row["asker_id"])
            readback = {
                "lines": [
                    {
                        "name": ln.name,
                        "pack": ln.pack,
                        "qty": ln.qty,
                        "unit_price_paise": ln.unit_price_paise,
                        "usual": (ln.sku_id, ln.spin_id) in usuals,
                    }
                    for ln in cart.lines
                ],
                "fees_paise": cart.fees_paise,
                "total_paise": cart.total_paise,
                "max_total_paise": max_total,
                "address_text": cart.address_text,
                "is_duplicate": duplicate,
            }
            asked = json.loads(row["request_json"])
            diff = _added_lines(asked.get("added"), cart)
            if diff:  # the gate's own diff of old and new lines, never the model's words
                readback["added"] = diff
            via = asked.get("via")
            if via == VIA_AGENT:  # the asker did not say this list: tell them who made it
                readback["via_agent"] = True
            if gdb.is_self_order(conn, row["id"]):
                # One tap (PRD v1.5 s. 11): the approver's own AI made it. No read-back and no
                # Confirm: the approver gets ONE card, and their Approve tap passes through
                # PARENT_CONFIRMED in the same transaction (Actions._sign).
                card = {k: v for k, v in readback.items() if k not in ("lines", "via_agent")}
                card["lines"] = [
                    {k: ln[k] for k in ("name", "pack", "qty", "unit_price_paise")}
                    for ln in readback["lines"]
                ]
                card["asker_label"] = asker_label(conn, row["asker_id"])
                card["waiting"] = gdb.held_count(conn, row["store_account"])
                card["buttons"] = self.card_buttons()
                first = OutboxMsg(Role.KID, "kid_card", card)
            else:
                # The asker's label opens their voice note ("Amma, your list: ...").
                readback["asker_label"] = asker_label(conn, row["asker_id"])
                readback["approver_label"] = approver_label(conn, row["household_id"])
                first = OutboxMsg(Role.PARENT, "readback", readback)
            moved = transition(
                conn,
                row["id"],
                State.WAITING_FOR_CART,
                State.PREPARED,
                event="prepared",
                data={
                    "total_paise": cart.total_paise,
                    "is_duplicate": duplicate,
                    **({"via": VIA_AGENT} if via == VIA_AGENT else {}),
                },
                set_fields={
                    "cart_json": cart_json,
                    "cart_hash": digest,
                    "quote_json": quote_json,
                    "total_paise": cart.total_paise,
                    "max_total_paise": max_total,
                    "is_duplicate": duplicate,
                    "expires_at": now + timedelta(minutes=self.policy.mandate_ttl_minutes),
                },
                outbox=[first],
                now=now,
            )
            if not moved:
                raise GateError("not_found", "stopped while filling")

    def spent_this_month(self, conn: sqlite3.Connection, row: sqlite3.Row, now: datetime) -> int:
        """Ceilings of this account's orders created in the current IST calendar month."""
        local = now.astimezone(IST)
        start = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        end = (start + timedelta(days=32)).replace(day=1)
        return self._spent_between(conn, row, start, end)

    def spent_today(self, conn: sqlite3.Connection, row: sqlite3.Row, now: datetime) -> int:
        """Ceilings of this account's orders created today (IST calendar day)."""
        start = now.astimezone(IST).replace(hour=0, minute=0, second=0, microsecond=0)
        return self._spent_between(conn, row, start, start + timedelta(days=1))

    def _spent_between(
        self, conn: sqlite3.Connection, row: sqlite3.Row, start: datetime, end: datetime
    ) -> int:
        total = conn.execute(
            "SELECT COALESCE(SUM(max_total_paise), 0) FROM mandates WHERE store_account = ? "
            f"AND id != ? AND state IN ({_marks(MONTH_STATES)}) "  # noqa: S608
            "AND created_at >= ? AND created_at < ?",
            (
                row["store_account"],
                row["id"],
                *_values(MONTH_STATES),
                gdb.iso(start.astimezone(UTC)),
                gdb.iso(end.astimezone(UTC)),
            ),
        ).fetchone()[0]
        return int(total)

    def _is_duplicate(
        self, conn: sqlite3.Connection, store_account: str, digest: str, now: datetime
    ) -> bool:
        """Same items and address as a recent possible order. Warns, never blocks."""
        window = self.policy.duplicate_window_minutes
        if window == 0:
            return False
        found = conn.execute(
            "SELECT 1 FROM mandates WHERE store_account = ? AND cart_hash = ? "  # noqa: S608
            f"AND state IN ({_marks(DUPLICATE_STATES)}) AND created_at >= ? LIMIT 1",
            (
                store_account,
                digest,
                *_values(DUPLICATE_STATES),
                gdb.iso(now - timedelta(minutes=window)),
            ),
        ).fetchone()
        return found is not None

    def _abort(self, mandate_id: str, code: str, reason: str, notify: Sequence[Role] = ()) -> None:
        """WAITING_FOR_CART to ABORTED, so the account is free. Does nothing if it moved on.

        `notify`: who gets `order_failed`. Nobody for prepare_order (the tool's error says it),
        both after the approver's Replace tap, the asker only for a released held order."""
        outbox = [OutboxMsg(role, "order_failed", {"code": code}) for role in notify]
        with self.db.tx() as conn:
            transition(
                conn,
                mandate_id,
                State.WAITING_FOR_CART,
                State.ABORTED,
                event="aborted",
                data={"code": code, "reason": reason},
                set_fields={"reason": reason[:200]},
                outbox=outbox,
                now=self.clock(),
            )

    # ----- the queue (PRD v1.5 s. 6) ---------------------------------------------------

    async def release_safely(self, store_account: str) -> None:
        """`release_next`, for callers whose own work is already done. Never raises, never
        waits: if the account lock is taken, its holder's press or the sweep releases later."""
        if self.account_lock(store_account).locked():
            return
        try:
            await self.release_next(store_account)
        except Exception as exc:  # the sweep tries again in a few seconds
            log.error("queue release failed: %s", type(exc).__name__)

    async def release_next(self, store_account: str) -> str | None:
        """Give the free account to the oldest held order. Returns its mandate_id, or None.

        Nothing happens while an order is open or unreviewed, or while releases are paused.
        A released order is searched again; an item that is gone or out of stock aborts it
        (the asker is told) and the next one is tried. Then the normal path: Replace / Not now
        if the cart is not ours (rule 7), else fill and the read-back.
        """
        async with self.account_lock(store_account):
            gdb.expire_due(self.db, self.clock())
            await self._tidy_safely(store_account)
            while True:
                gdb.expire_due(self.db, self.clock())
                taken = self._take_next(store_account)
                if taken is None:
                    return None
                mandate_id, household = taken
                try:
                    row = gdb.get_mandate(self.db.conn(), mandate_id)
                    items = json.loads(row["request_json"])["items"]
                    if not await self._search_again(household, items):
                        self._abort(mandate_id, "not_available", "gone at release", (Role.PARENT,))
                        continue
                    live = await self.store.get_cart()
                    if not self._is_ours(store_account, live):
                        self._ask_kid(household, row["asker_id"], mandate_id, live)
                        return mandate_id
                except StoreUnavailable as exc:  # stop here: the next would fail the same way
                    self._abort(mandate_id, "store_error", str(exc), (Role.PARENT,))
                    return None
                except BaseException:
                    self._abort(mandate_id, "internal", "error at release", (Role.PARENT,))
                    raise
                try:
                    await self._fill(mandate_id, notify=(Role.PARENT,))
                except GateError:
                    continue  # aborted and the asker told; try the next
                return mandate_id

    def _take_next(self, store_account: str) -> tuple[str, sqlite3.Row] | None:
        """HELD to WAITING_FOR_CART for the oldest held order, if the account is free. One
        transaction: the open-order index makes sure nothing else takes the account meanwhile.
        A held order whose asker is no longer active is aborted and the next one is looked at."""
        now = self.clock()
        with self.db.tx() as conn:
            if gdb.account_busy(conn, store_account) or gdb.releases_paused(
                conn, store_account, now
            ):
                return None
            while (row := gdb.next_held(conn, store_account)) is not None:
                asker = gdb.get_member(conn, row["asker_id"])
                household = gdb.get_household(conn, row["household_id"])
                if asker is None or asker["status"] != "active" or household is None:
                    transition(
                        conn,
                        row["id"],
                        State.HELD,
                        State.ABORTED,
                        event="aborted",
                        data={"why": "asker_gone"},
                        set_fields={"reason": "asker no longer active"},
                        now=now,
                    )
                    continue
                expires = now + timedelta(minutes=self.policy.mandate_ttl_minutes)
                transition(
                    conn,
                    row["id"],
                    State.HELD,
                    State.WAITING_FOR_CART,
                    event="released",
                    set_fields={"expires_at": expires},
                    now=now,
                )
                return row["id"], household
        return None

    async def _search_again(self, household: sqlite3.Row, items: list[dict]) -> bool:
        """Rule 5 at release: each held item must be in a fresh store search, in stock."""
        for item in items:
            product, _ = await self._find_again(household, item)
            if product is None:
                return False
        return True

    async def _find_again(
        self, household: sqlite3.Row, item: Mapping[str, Any]
    ) -> tuple[StoreProduct | None, str]:
        """One earlier item in a fresh store search: (the product, "found") if it is back and in
        stock, else (None, why): "out_of_stock", "changed" (same sku_id, other spin_id) or
        "not_found". Every search is recorded for this household (rule 5).

        Queries, in order: the product's name from this household's earlier search (without
        its pack size), then the asker's words. Never a swap: only the same sku_id and spin_id
        count, even if another product looks the same."""
        why = "not_found"
        for query in _queries_for(self.db.conn(), household["id"], item):
            products = await self.store.search_products(household["address_id"], query)
            with self.db.tx() as conn:
                _record_search(conn, household["id"], products, self.clock())
            for p in products:
                if p.sku_id == item["sku_id"] and p.spin_id == item["spin_id"]:
                    if p.in_stock:
                        return p, "found"
                    why = "out_of_stock"
                elif p.sku_id == item["sku_id"] and why == "not_found":
                    why = "changed"
        return None, why

    async def _end_pause_if_empty(self, household: sqlite3.Row, account: str | None = None) -> None:
        """If releases are paused and the store cart is now empty, end the pause. Caller holds
        the account lock."""
        acct = account or household["store_account"]
        if not gdb.releases_paused(self.db.conn(), acct, self.clock()):
            return
        try:
            live = await store_for(self.store, acct, household["store_account"]).get_cart()
        except StoreUnavailable:
            return
        if not live.lines:
            with self.db.tx() as conn:
                gdb.end_pause(conn, household["id"], acct, self.clock())

    # ----- leftover carts (test sheet 1 Dec, bug 1) ----------------------------------------

    def _untidy(self, store_account: str) -> sqlite3.Row | None:
        """The newest mandate whose items Ordr wrote to this account's store cart, if it ended
        without an order and its cart has not been looked at since. Else None."""
        conn = self.db.conn()
        if gdb.account_busy(conn, store_account):
            return None
        row = conn.execute(
            "SELECT m.* FROM mandates m JOIN audit_log a ON a.mandate_id = m.id "
            "WHERE m.store_account = ? AND a.event = ? ORDER BY a.seq DESC LIMIT 1",
            (store_account, CART_FILLED),
        ).fetchone()
        if row is None or State(row["state"]) not in NO_ORDER_ENDS:
            return None
        done = conn.execute(
            "SELECT 1 FROM audit_log WHERE mandate_id = ? AND event IN (?, ?) LIMIT 1",
            (row["id"], CART_CLEARED, CART_KEPT),
        ).fetchone()
        return None if done else row

    def _untidy_accounts(self) -> list[sqlite3.Row]:
        """Accounts whose newest Ordr cart belongs to an unlooked-at order that did not go
        through. Database only, no store call."""
        ends = _values(sorted(NO_ORDER_ENDS))
        return (
            self.db.conn()
            .execute(
                "SELECT m.store_account, m.household_id FROM mandates m "  # noqa: S608
                "JOIN audit_log a ON a.mandate_id = m.id WHERE a.event = ? "
                "AND a.seq = (SELECT MAX(b.seq) FROM audit_log b JOIN mandates n "
                "ON n.id = b.mandate_id WHERE b.event = ? AND n.store_account = m.store_account) "
                f"AND m.state IN ({_marks(sorted(NO_ORDER_ENDS))}) AND NOT EXISTS (SELECT 1 "
                "FROM audit_log c WHERE c.mandate_id = m.id AND c.event IN (?, ?))",
                (CART_FILLED, CART_FILLED, *ends, CART_CLEARED, CART_KEPT),
            )
            .fetchall()
        )

    async def _tidy_cart(self, store_account: str) -> None:
        """Empty the store cart Ordr filled for an order that did not go ahead (Stop, Reject,
        a cap, a failed read-back, expiry), so it does not sit in the
        approver's cart or trip the next order's Replace prompt. Only if the cart is still
        exactly the items Ordr wrote: anything the approver added or changed is theirs, and
        then nothing is touched (rule 7). Each ended order is looked at once. Caller holds the
        account lock."""
        row = self._untidy(store_account)
        if row is None:
            return
        hh = gdb.get_household(self.db.conn(), row["household_id"])
        primary = hh["store_account"] if hh is not None else None
        store = store_for(self.store, store_account, primary)
        live = await store.get_cart()
        wrote: Counter[tuple[str, str]] = Counter()
        for i in json.loads(row["request_json"])["items"]:
            wrote[(i["sku_id"], i["spin_id"])] += i["qty"]
        seen: Counter[tuple[str, str]] = Counter()
        for line in live.lines:
            seen[(line.sku_id, line.spin_id)] += line.qty
        ours = bool(seen) and seen == wrote
        if ours:
            await self.store.clear_cart()
        with self.db.tx() as conn:
            append_audit(
                conn,
                row["household_id"],
                row["id"],
                CART_CLEARED if ours else CART_KEPT,
                {"lines": len(live.lines)},
                self.clock(),
            )

    async def _tidy_safely(self, store_account: str) -> None:
        """`_tidy_cart` that never raises: a leftover cart is untidy, not unsafe."""
        try:
            await self._tidy_cart(store_account)
        except Exception as exc:
            log.warning("could not tidy the store cart: %s", type(exc).__name__)

    async def sweep_queue(self) -> None:
        """For the timer: expire held orders, end pauses on an empty cart, release. Each
        account on its own, so one failure does not stop the rest. An account whose last
        Ordr cart was left behind by an order that ended (say, by expiry) is tidied too."""
        gdb.expire_due(self.db, self.clock())
        rows = (
            self.db.conn()
            .execute(
                "SELECT DISTINCT m.store_account, m.household_id FROM mandates m "
                "WHERE m.state = 'HELD'"
            )
            .fetchall()
        )
        rows += self._untidy_accounts()
        done: set[str] = set()
        for entry in rows:
            account = entry["store_account"]
            if account in done:
                continue
            done.add(account)
            household = gdb.get_household(self.db.conn(), entry["household_id"])
            async with self.account_lock(account):
                await self._end_pause_if_empty(household)
            await self.release_safely(account)

    # ----- reorder (PRD v1.5 s. 7) -----------------------------------------------------

    async def reorder(self, caller: Caller, *, prepare: bool) -> dict[str, Any]:
        """ "Same as last time": this asker's newest PAID order, each item searched again.

        - No paid order: {"status": "none"}. Nothing else happens.
        - `prepare` and every item back (same sku_id and spin_id, in stock): the normal
          prepare_order with the same items and quantities. Queue, rule 7, caps, read-back and
          Confirm are all unchanged. Its own result is returned.
        - Otherwise nothing is ordered: {"status": "ask", "items": [...], "missing": [...]}.
          The model asks about what is missing (never a swap) or applies the asker's change,
          then calls prepare_order itself. The found items were just searched for this
          household, so rule 5 holds for them.

        Another asker's order, even in the same household, is never used. Raises GateError
        ("store_error") if the store does not answer."""
        conn = self.db.conn()
        household = self._household(conn, caller)
        last = conn.execute(
            "SELECT id, request_json FROM mandates WHERE household_id = ? AND asker_id = ? "
            "AND state = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (household["id"], caller.member_id, State.PAID.value),
        ).fetchone()
        if last is None:
            return {"status": "none"}
        items = json.loads(last["request_json"])["items"]
        found: list[dict[str, Any]] = []
        missing: list[dict[str, Any]] = []
        try:
            for item in items:
                product, why = await self._find_again(household, item)
                if product is None:
                    missing.append(_missing_item(self.db.conn(), household["id"], item, why))
                else:
                    found.append(
                        {
                            **_request_item(item),
                            "heard_as": clean_product_text(str(item.get("heard_as", ""))),
                            **_names(product.name, product.pack),
                        }
                    )
        except StoreUnavailable as exc:
            raise GateError("store_error", str(exc)) from exc
        with self.db.tx() as tx:
            append_audit(
                tx,
                household["id"],
                None,
                "reorder_searched",
                {
                    "by": caller.member_id,
                    "from": last["id"],
                    "found": len(found),
                    "missing": len(missing),
                },
                self.clock(),
            )
        if prepare and not missing:
            return await self.prepare_order(
                caller, [_request_item(item) for item in items], merge_add=False
            )
        return {"status": "ask", "items": found, "missing": missing}

    # ----- the other three tools -------------------------------------------------------

    async def get_order_status(self, caller: Caller, mandate_id: str) -> dict[str, Any]:
        """State and the item list of the caller's own order, so the model can change one item
        ("make the milk 500 ml") instead of starting again. Names and packs come from this
        household's search cache, cleaned like search results. No prices: the read-back has
        them."""
        with self.db.tx() as conn:
            self._household(conn, caller)
            row = self._owned(conn, caller, mandate_id)
            items = []
            for item in json.loads(row["request_json"])["items"]:
                seen = conn.execute(
                    "SELECT payload_json FROM search_results WHERE household_id = ? "
                    "AND sku_id = ? AND spin_id = ?",
                    (row["household_id"], item["sku_id"], item["spin_id"]),
                ).fetchone()
                product = json.loads(seen["payload_json"]) if seen else {}
                items.append(
                    {
                        "sku_id": item["sku_id"],
                        "spin_id": item["spin_id"],
                        "qty": item["qty"],
                        "heard_as": clean_product_text(item.get("heard_as", "")),
                        "name": clean_product_text(product.get("name", "")),
                        "pack": clean_product_text(product.get("pack", ""), 20),
                    }
                )
            window = (
                add_window_order(conn, row["household_id"], caller.member_id, self.clock())
                if caller.via != VIA_AGENT
                else None
            )
        return {
            "mandate_id": row["id"],
            "state": row["state"],
            "items": items,
            **({"adding": True} if window is not None and window["id"] == row["id"] else {}),
        }

    async def abort_order(self, caller: Caller, mandate_id: str) -> dict[str, str]:
        with self.db.tx() as conn:
            self._household(conn, caller)
            row = self._owned(conn, caller, mandate_id)
            state = State(row["state"])
            if state in ABORTABLE:
                outbox = [OutboxMsg(Role.PARENT, "stopped", {})]
                if state in KID_HAS_CARD:
                    who = {"asker_label": asker_label(conn, row["asker_id"])}
                    outbox.append(OutboxMsg(Role.KID, "stopped", who))
                if not transition(
                    conn,
                    mandate_id,
                    state,
                    State.ABORTED,
                    event="aborted",
                    data={"by": caller.member_id, "via": caller.via},
                    set_fields={"reason": "stopped by asker"},
                    outbox=outbox,
                    now=self.clock(),
                ):
                    raise GateError("order_already_open", "lost a race")
            elif state is State.NEEDS_REVIEW and row["reviewed_at"] is None:
                raise GateError("needs_review")
            elif state in gdb.OPEN_STATES:
                raise GateError("order_already_open", f"too late: {state.value}")
            else:
                return {"mandate_id": mandate_id, "state": state.value}
        await self.release_safely(row["store_account"])
        return {"mandate_id": mandate_id, "state": State.ABORTED.value}

    async def get_audit_log(self, caller: Caller, limit: int = 20) -> dict[str, list[dict]]:
        """The caller's own orders only. Another asker's orders are not theirs to read."""
        limit = max(1, min(int(limit), 100))
        conn = self.db.conn()
        self._household(conn, caller)
        rows = conn.execute(
            "SELECT a.ts, a.event, a.mandate_id FROM audit_log a "
            "JOIN mandates m ON m.id = a.mandate_id "
            "WHERE a.household_id = ? AND m.asker_id = ? ORDER BY a.seq DESC LIMIT ?",
            (caller.household_id, caller.member_id, limit),
        ).fetchall()
        return {"entries": [dict(r) for r in rows]}


# ----- helpers -----------------------------------------------------------------------------


def approver_label(conn: sqlite3.Connection, household_id: str) -> str:
    """The approver's label, so asker messages name them (UX-C). Empty if there is none."""
    approver = gdb.approver_of(conn, household_id)
    return approver["label"] if approver is not None else ""


def asker_label(conn: sqlite3.Connection, member_id: str) -> str:
    """The label the approver gave this asker, for "Order from {label}"."""
    member = gdb.get_member(conn, member_id)
    if member is None:
        raise GateError("not_found", "no asker")
    return member["label"]


def _record_search(
    conn: sqlite3.Connection, household_id: str, products: Sequence[StoreProduct], now: datetime
) -> None:
    """Remember what this household's search returned, and when (rule 5)."""
    for p in products:
        conn.execute(
            "INSERT INTO search_results (household_id, sku_id, spin_id, payload_json, "
            "seen_at) VALUES (?, ?, ?, ?, ?) ON CONFLICT (household_id, sku_id, spin_id) "
            "DO UPDATE SET payload_json = excluded.payload_json, "
            "seen_at = excluded.seen_at",
            (household_id, p.sku_id, p.spin_id, _dump(_product_dict(p)), gdb.iso(now)),
        )


def _queries_for(conn: sqlite3.Connection, household_id: str, item: Mapping[str, Any]) -> list[str]:
    """Search words that should find this held item again: the stored product name without its
    pack (the store matches names, not pack sizes), then each thing the asker said."""
    out: list[str] = []
    seen = conn.execute(
        "SELECT payload_json FROM search_results WHERE household_id = ? AND sku_id = ? "
        "AND spin_id = ?",
        (household_id, item["sku_id"], item["spin_id"]),
    ).fetchone()
    if seen is not None:
        product = json.loads(seen["payload_json"])
        name, pack = str(product.get("name", "")), str(product.get("pack", ""))
        if pack and name.lower().endswith(pack.lower()):
            name = name[: -len(pack)]
        out.append(name)
    out.extend(str(item.get("heard_as", "")).split(";"))
    queries = []
    for raw in out:
        query = " ".join(raw.split())[:MAX_QUERY_CHARS]
        if query and query not in queries:
            queries.append(query)
    return queries[:3]


def _request_item(item: Mapping[str, Any]) -> dict[str, Any]:
    """An earlier order's line as prepare_order takes it: IDs, quantity and the asker's words."""
    return {
        "sku_id": item["sku_id"],
        "spin_id": item["spin_id"],
        "qty": item["qty"],
        "heard_as": item.get("heard_as", ""),
    }


def _names(name: Any, pack: Any) -> dict[str, str]:
    """Store text for the model, cleaned like search results."""
    return {"name": clean_product_text(str(name)), "pack": clean_product_text(str(pack), 20)}


def _missing_item(
    conn: sqlite3.Connection, household_id: str, item: Mapping[str, Any], why: str
) -> dict[str, Any]:
    """A line that is not back, for the model to ask about. No IDs: it cannot be ordered as it
    is. Name and pack from this household's search cache, if it still has them."""
    seen = conn.execute(
        "SELECT payload_json FROM search_results WHERE household_id = ? AND sku_id = ? "
        "AND spin_id = ?",
        (household_id, item["sku_id"], item["spin_id"]),
    ).fetchone()
    product = json.loads(seen["payload_json"]) if seen else {}
    return {
        "qty": item["qty"],
        "heard_as": clean_product_text(str(item.get("heard_as", ""))),
        **_names(product.get("name", ""), product.get("pack", "")),
        "why": why,
    }


def _dump(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def _product_dict(p: StoreProduct) -> dict[str, Any]:
    return {
        "sku_id": p.sku_id,
        "spin_id": p.spin_id,
        "name": p.name,
        "brand": p.brand,
        "pack": p.pack,
        "price_paise": p.price_paise,
        "in_stock": p.in_stock,
        "max_qty": p.max_qty,
        **({"sponsored": True} if p.sponsored else {}),
    }


def _for_model(product: dict[str, Any]) -> dict[str, Any]:
    """A product as the model sees it: name, brand and pack without links, handles or long digit
    runs, 80 characters at most. The search cache keeps the store's own text (re-search, choice
    labels and cards use it)."""
    cleaned = {
        **product,
        "name": clean_product_text(product["name"]),
        "brand": clean_product_text(product["brand"]),
    }
    if "pack" in product:
        cleaned["pack"] = clean_product_text(product["pack"])
    return cleaned


def add_window_order(
    conn: sqlite3.Connection, household_id: str, member_id: str, now: datetime
) -> sqlite3.Row | None:
    """The asker's PREPARED mandate that their open add window is for, or None.

    Open means: their newest `add` prompt is unused, made in the last ADD_WINDOW, and names a
    mandate that is theirs, in this household and still PREPARED (so not confirmed, replaced,
    stopped or expired). Reads only."""
    prompt = conn.execute(
        "SELECT payload_json, created_at, expires_at, used_at FROM prompts "
        "WHERE member_id = ? AND kind = ? ORDER BY rowid DESC LIMIT 1",
        (member_id, PromptKind.ADD.value),
    ).fetchone()
    stamp = gdb.iso(now)
    if (
        prompt is None
        or prompt["used_at"] is not None
        or prompt["expires_at"] <= stamp
        or prompt["created_at"] < gdb.iso(now - ADD_WINDOW)
    ):
        return None
    mandate_id = json.loads(prompt["payload_json"]).get("add_to")
    row = gdb.get_mandate(conn, mandate_id) if isinstance(mandate_id, str) else None
    if (
        row is None
        or row["household_id"] != household_id
        or row["asker_id"] != member_id
        or row["state"] != State.PREPARED.value
        or row["expires_at"] <= stamp
    ):
        return None
    return row


@dataclass(frozen=True)
class AddPlan:
    """What an Add item call would do: the old PREPARED mandate, its lines, the NEW items only
    (`fresh`: not already on the old list), the merged list and the gate's own diff."""

    old: sqlite3.Row
    old_items: list[dict]
    fresh: list[dict]
    merged: list[dict]
    added: list[dict]


def add_plan(
    conn: sqlite3.Connection,
    household_id: str,
    member_id: str,
    request: Sequence[Mapping[str, Any]],
    now: datetime,
) -> AddPlan | None:
    """The plan for this asker's open add window, or None if there is none. Reads only.

    An item already on the old list (same sku_id and spin_id) is ignored and keeps its old
    quantity: a quantity is changed by plain speech, not by Add item. `fresh` is empty if
    nothing new is left."""
    old = add_window_order(conn, household_id, member_id, now)
    if old is None:
        return None
    old_items = json.loads(old["request_json"])["items"]
    have = {(i["sku_id"], i["spin_id"]) for i in old_items}
    fresh = [dict(i) for i in request if (i["sku_id"], i["spin_id"]) not in have]
    if not fresh:
        return AddPlan(old, old_items, [], old_items, [])
    merged = _merge_request([*old_items, *fresh])
    added = [{"sku_id": i["sku_id"], "spin_id": i["spin_id"], "qty": i["qty"]} for i in fresh]
    return AddPlan(old, old_items, fresh, merged, added)


def _search_check(
    conn: sqlite3.Connection,
    household_id: str,
    items: Sequence[Mapping[str, Any]],
    now: datetime,
    policy: Policy,
) -> None:
    """Rule 5: each item was in a search by this household in the last few minutes."""
    cutoff = gdb.iso(now - timedelta(minutes=policy.search_result_ttl_minutes))
    for item in items:
        seen = conn.execute(
            "SELECT 1 FROM search_results WHERE household_id = ? AND sku_id = ? "
            "AND spin_id = ? AND seen_at >= ?",
            (household_id, item["sku_id"], item["spin_id"], cutoff),
        ).fetchone()
        if seen is None:
            raise GateError("item_not_from_search", f"{item['sku_id']}/{item['spin_id']}")


def _added_lines(added: Any, cart: Cart) -> list[dict]:
    """The read-back's "added" part: name, pack and added quantity, from the store's read-back
    of the cart (the names are the store's, as in every other line)."""
    if not isinstance(added, list):
        return []
    wanted = {(a["sku_id"], a["spin_id"]): a["qty"] for a in added}
    return [
        {"name": ln.name, "pack": ln.pack, "qty": wanted[(ln.sku_id, ln.spin_id)]}
        for ln in cart.lines
        if (ln.sku_id, ln.spin_id) in wanted
    ]


def _merge_request(items: Sequence[Mapping[str, Any]]) -> list[dict]:
    """One line per (sku_id, spin_id), quantities added. Rejects empty or non-whole quantities."""
    if not items:
        raise GateError("not_found", "no items")
    merged: dict[tuple[str, str], dict] = {}
    for item in items:
        sku, spin, qty = item["sku_id"], item["spin_id"], item["qty"]
        if not isinstance(qty, int) or isinstance(qty, bool) or qty <= 0:
            raise GateError("not_available", "bad quantity")
        line = merged.setdefault(
            (sku, spin), {"sku_id": sku, "spin_id": spin, "qty": 0, "heard_as": []}
        )
        line["qty"] += qty
        if item["heard_as"] not in line["heard_as"]:
            line["heard_as"].append(item["heard_as"])
    return [{**line, "heard_as": "; ".join(line["heard_as"])} for _, line in sorted(merged.items())]


def compare_cart(request: list[dict], cart: Cart, household: sqlite3.Row) -> str | None:
    """Why the read-back differs from the request, or None if it is exactly the request."""
    if cart.address_id != household["address_id"]:
        return "wrong_address"
    if cart.address_text != household["address_text"]:
        return "wrong_address_text"
    live: Counter[tuple[str, str]] = Counter()
    for line in cart.lines:
        live[(line.sku_id, line.spin_id)] += line.qty
    wanted = {(i["sku_id"], i["spin_id"]): i["qty"] for i in request}
    for key, qty in wanted.items():
        if live.get(key, 0) == 0:
            return "item_dropped"
        if live[key] < qty:
            return "quantity_reduced"
        if live[key] > qty:
            return "quantity_changed"
    if set(live) - set(wanted):
        return "extra_item"
    if not cart.all_in_stock:
        return "out_of_stock"
    if cart.below_minimum:
        return "below_minimum"
    if not cart.serviceable:
        return "not_serviceable"
    return None
