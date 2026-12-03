"""Button presses: Confirm to PAID, and every way out (TRD section 5, N6; PRD section 6).

`Actions.act` is called by the webhook through the internal API, never by the model.

Rules kept here (CLAUDE.md 2, 6, 7, 8, 9, 10):
- A press counts only from an active member's number, looked up at the moment of the press, for
  its own household's mandate, in its own role. An asker's press counts only on a mandate they
  made. Anyone else, including a member removed after the card was sent, gets `not_found` and
  nothing is written.
- `checkout` is called in one place, after the move APPROVED to COMMITTING changed one row. No
  state leads back to APPROVED, so it runs at most once per mandate. It is never retried.
- Before COMMITTING every failure is BLOCKED with zero checkout calls. After it, NEEDS_REVIEW.
- No await inside a transaction. Approve, Replace, Pay, Don't pay and the sweep take the account
  lock. Stop and Reject do not wait for it: the atomic state moves decide who wins.
- The approver's and the asker's member ids are bound into the approval. No number is ever
  written to the log. A removed asker's approved order is blocked at the final check.
- Joining and removing (row 3): an invited asker becomes active only by their own Join tap.
  Removing is the approver's tap on a remove prompt; the removal and the stop of that asker's
  open order are one transaction (closing an unpaid store order follows, as for Stop). The
  approver's free text is never matched to a person: only "add", "remove", a contact card,
  and the label answering a pending add prompt are read.

- Tap choices (PRD v1.5 s. 5): `choice` makes a choice prompt from item IDs the model picked.
  Every option must be in this household's search cache (last 15 minutes) and in stock, or the
  whole request is refused: nothing is dropped or swapped (rule 5). The model's question passes
  the same filter as its text questions. The labels and the option list are written by code from
  the store's name and pack. A Pick press resolves the option from the stored prompt, so the
  model never supplies the chosen ID, and gets back one fixed sentence.

- Add item (PRD v1.5 s. 5): the asker's own "Add item" tap on a PREPARED read-back opens a 10
  minute add window for that mandate (an `add` prompt for the asker, `add_to` = the mandate_id)
  and sends one fixed sentence. The window changes nothing else: `Gate.prepare_order` merges the
  asker's next new items into the old lines itself and closes the window.

- Item memory (PRD v1.5 s. 7, 9D): saved after delivery, not on Confirm: on the asker's All OK,
  24 h after the check with no answer, or at delivery for a self-order, never for an item
  reported as a problem (`arrival.py`). "forget" only asks; the asker's own Forget tap deletes
  their rows. Removal deletes them too.

- After delivery (PRD v1.5 s. 9D): "Did everything arrive?", "problem" and problem reports are
  in `arrival.py`, as prompts registered here, so rule 6 is still checked in `_prompt_press`.

- The queue (PRD v1.5 s. 6): after every order press, and after a removal, the oldest held order
  is released if the account is free (`Gate.release_next`). "Not now" pauses releases for that
  account (`gdb.RELEASE_PAUSE`) in the same transaction, so the approver gets at most one
  Replace prompt per pause. The approver's card says how many orders are waiting.

- Agent keys (PRD v1.5 s. 11): "connect AI" / "disconnect AI" from an active asker only asks.
  The asker's own tap on the agent prompt makes or ends their key, and the approver is told.
  The key is made in that press's transaction, only its hash is stored, and the plain key
  goes back once in the press answer (`show_once`) for the bot to send as text. It is never in
  the outbox, the prompt, the audit log or the stored press code, so a repeat shows nothing.

- One tap (PRD v1.5 s. 11): the approver may connect their own AI too. Its order (a self-order,
  `gdb.is_self_order`) skips the read-back: the approver gets one card. Their Approve tap moves
  PREPARED to PARENT_CONFIRMED to APPROVED in one transaction, two audit rows, so the log reads
  as for two people; then the same final checks, checkout, re-read and payment. Reject ends it
  (ABORTED, event `rejected`); Open in store confirms first, then the usual handoff. Only the
  approver who is the mandate's asker can do this. A held self-order has a Stop button that
  counts from that same approver, for that mandate, only while it is held.

- Approver reminder (PRD v1.5 s. 8): `sweep_reminders` sends one reminder per card, at most,
  and changes no state. Reorder: `reorder` is the bot's entry for "same as last time".

- Open in store (N8, PRD v1.4.2 s. 5): only when STORE_APP_URL is set; else the card has no
  such button. Ordr never places this order, so there is no checkout call, no cap and no
  ceiling on this path. If the live cart is the confirmed list, the mandate is HANDED_OFF at
  once. Otherwise HANDOFF_WARNED: nothing is written to the cart until the approver taps Fill
  cart (rule 7); Cancel goes back to the card. After Fill, a cart that does not match is still
  handed off, but the approver is told what differs and it is never called ready. The link is
  STORE_APP_URL, written by code. HANDED_OFF pauses queue releases (as "Not now") until the
  store cart is seen empty or 30 minutes pass, and the handed-off cart counts as the
  approver's own, so the next order asks before replacing it.

- Delivery tracking (PRD v1.5 s. 9C): read only. `sweep_delivery` reads the store's stage for
  PAID orders paid in the last TRACK_WINDOW and sends each new stage once: the asker's update
  (voice note if voice is on) and a short line to the approver; a self-order gets one message,
  to the approver. The stage sent is an audit row in the same transaction, so a restart never
  repeats one. PLACED is recorded but not sent: the receipt already said "confirmed". Tracking
  ends at DELIVERED or after TRACK_WINDOW. `where_is` answers "where is my order" for the bot,
  never the model. Neither calls checkout or a cart tool, nor changes a mandate.

- Payment page (PRD v1.5 s. 9B): with an https STORE_APP_URL the payment message links to the
  store's own page (`_pay_url`, built here from settings and the stored paasId) and has only
  Don't pay as a press. The store takes the money. `sweep_payments` polls the store and moves to
  PAID only on its terminal success, through `_complete`; nothing the page or chat says counts.
  A Pay press then does nothing. Without https, the in-chat simulated PIN is unchanged.

Not checked: that the cart becomes one store order. The demo store's `get_cart` cannot say. The
read-back refuses anything but exactly one new order before payment.
"""

import json
import logging
import re
import sqlite3
from collections import Counter
from collections.abc import Callable, Mapping
from contextlib import AsyncExitStack
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import quote, urlsplit

from ordr.config import https_origin
from ordr.contracts import (
    ACTION_ROLES,
    MAX_OPTIONS,
    OPTION_ACTIONS,
    PROMPT_ACTIONS,
    TRANSITIONS,
    Action,
    Cart,
    CartLine,
    PromptKind,
    Role,
    State,
)
from ordr.gate import db as gdb
from ordr.gate.arrival import AfterDelivery
from ordr.gate.binding import (
    Approval,
    cart_hash,
    check_server_key,
    sign_approval,
    verify_approval,
)
from ordr.gate.db import OutboxMsg, append_audit, enqueue, transition
from ordr.gate.messages import (
    CHOICE_PAGE_SIZE,
    LANGS,
    MAX_CHOICE_OPTIONS,
    MAX_PAY_URL,
    MessageTooLong,
    agent_key_text,
    render,
    store_url_problem,
)
from ordr.gate.nudge import DailyNudge
from ordr.gate.routines import ApproverRoutines
from ordr.gate.service import (
    IST,
    Gate,
    GateError,
    approver_label,
    asker_label,
    caller_for,
    compare_cart,
    store_for,
)
from ordr.gate.store_client import (
    CASH,
    DELIVERY_STAGES,
    PENDING_PAYMENT,
    UPI,
    Delivery,
    PaymentStatus,
    Placed,
    StoreOrder,
    StoreUnavailable,
)
from ordr.gate.upi import SimulatedUpi, UpiUnclear
from ordr.untrusted import clean_product_text, question_problem

log = logging.getLogger(__name__)

# The store fails unpaid UPI orders after 5 minutes (our assumption, PRD section 7). The extra
# 30 s lets it do that before we ask.
PAYMENT_WINDOW = timedelta(minutes=5, seconds=30)
# A paasId that may go into the payment page link (PRD v1.5 s. 9B). Anything else: in-chat PIN.
PAY_LINK_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
# Delivery tracking stops this long after payment, even if the store never says DELIVERED.
TRACK_WINDOW = timedelta(hours=3)
TRACK_NAMES = 2  # item names in a tracking message; the rest are counted
# "Where is my order" before payment, or after an order ended without one (PRD v1.5 s. 9E).
# The state is the gate's own; the message key says it in words.
STATE_TRACK: dict[str, str] = {
    State.HELD.value: "held",
    State.WAITING_FOR_CART.value: "cart_wait",
    State.PREPARED.value: "confirm",
    State.PARENT_CONFIRMED.value: "approve_wait",
    State.HANDOFF_WARNED.value: "approve_wait",
    State.APPROVED.value: "pay_wait",
    State.COMMITTING.value: "pay_wait",
    State.PLACED_PENDING_PAYMENT.value: "pay_wait",
    State.REJECTED.value: "rejected",
    State.UNPAID.value: "unpaid",
    State.EXPIRED.value: "expired",
    State.ABORTED.value: "stopped",
    State.NEEDS_REVIEW.value: "review",
    State.BLOCKED.value: "review",
    State.HANDED_OFF.value: "handed",
}

# A tap-choice question, as for the model's text questions (bot `clip_question`).
MAX_QUESTION = 300
MAX_GONE_NAMES = 5  # out-of-stock names saved and shown on a block
PACK_TEXT = 20  # characters of a pack size, as in search results for the model

# The press did what its button says. Every other code is a refusal or a bad ending.
OK_CODES = frozenset(
    {
        "confirmed",
        "limits_saved",
        "add_open",
        "edit_how",
        "urgent",
        "switched",
        "approver_set",
        "paid_cod",
        "lang_set",
        "voice_set",
        "asked",
        "joined",
        "declined",
        "removed",
        "invited",
        "rejected",
        "not_now",
        "add_cancelled",
        "prepared",
        "placed",
        "stopped",
        "stop_requested",
        "paid",
        "unpaid",
        "reviewed",
        "forgotten",
        "kept",
        "key_made",
        "key_ended",
        "no_key",
        "picked",
        "more",
        "say_again",
        "handed_off",
        "handoff_warned",
        "handoff_cancelled",
        # after delivery (arrival.py)
        "all_ok",
        "problem_open",
        "problem_item",
        "problem_reason",
        "sent",
        "noted",
        # daily nudge and routine (nudge.py)
        "nudge_yes",
        "nudge_add",
        "nudge_declined",
        "daily_saved",
        "daily_updated",
        "daily_cleared",
        "daily_cancelled",
    }
)
# What a press that lost a race reports.
LOST = {
    State.EXPIRED: "expired",
    State.BLOCKED: "blocked",
    State.NEEDS_REVIEW: "needs_review",
}
BOTH = (Role.KID, Role.PARENT)


class _Blocked(Exception):
    """A final check failed."""

    def __init__(self, reason: str, data: Mapping[str, Any] | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.data = dict(data or {})


@dataclass(frozen=True)
class _Plan:
    """What the final checks approved. Read from the store and the sealed row only."""

    cart: Cart
    max_total_paise: int
    known_orders: frozenset[str]


# (conn, used prompt row, member_id, action, option) -> (code, extra fields for the reply).
# Runs inside the transaction that used the prompt. No store calls, no awaits. To refuse,
# raise PromptRefused: the transaction rolls back, so the prompt stays unused.
PromptHandler = Callable[
    [sqlite3.Connection, sqlite3.Row, str, Action, int | None], tuple[str, dict[str, Any]]
]


# The approver's own limits (PRD v1.5 s. 9E). Typed words only propose; Save applies.
LIMITS_WORDS = frozenset({"limits", "limit", "caps", "my limits", "ಮಿತಿ"})
BACKUP_WORDS = frozenset({"add backup", "backup", "add approver", "add backup approver"})
# Rupees, inclusive. Cash on delivery 0 is off.
# Rupees, except `reminder`, which is minutes. A daily cap of 0 ("day off") means none.
LIMIT_RANGE = {
    "per_order": (100, 10_000),
    "monthly": (100, 50_000),
    "cod": (0, 1_000),
    "daily": (0, 20_000),
    "reminder": (5, 30),
}
_LIMIT_RE = re.compile(
    r"^(order|per order|month|monthly|cash|cod|day|daily|per day|reminder|remind)"
    r"(?: cap| limit| after)?(?: to)?\s*(?:rs\.?|₹)?\s*(\d{1,6}|off)(?:\s*(?:min|mins|minutes))?$"
)
_LIMIT_WHICH = {
    "order": "per_order",
    "per order": "per_order",
    "month": "monthly",
    "monthly": "monthly",
    "cash": "cod",
    "cod": "cod",
    "day": "daily",
    "daily": "daily",
    "per day": "daily",
    "reminder": "reminder",
    "remind": "reminder",
}


def _parse_limit(word: str) -> tuple[str, int] | None:
    """("per_order" | "monthly" | "cod", rupees) from the approver's words, or None."""
    found = _LIMIT_RE.match(word.replace(",", ""))
    if found is None:
        return None
    which = _LIMIT_WHICH[found.group(1)]
    if found.group(2) == "off":
        return (which, 0) if which in ("cod", "daily") else None
    return which, int(found.group(2))


def _approver_seats(conn: sqlite3.Connection, hid: str) -> int:
    """Approvers active or invited in this household."""
    row = conn.execute(
        "SELECT COUNT(*) FROM members WHERE household_id = ? AND role = ? "
        "AND status IN ('invited', 'active')",
        (hid, Role.KID.value),
    ).fetchone()
    return int(row[0])


# Which outbox message asks each settings question.
ASK_KINDS: dict[PromptKind, str] = {
    PromptKind.LANG: "choose_lang",
    PromptKind.VOICE: "choose_voice",
    PromptKind.JOIN: "join_invite",
    PromptKind.FORGET: "forget_ask",
}
# The bot's ask words for agent keys, and the mode of the agent prompt each makes.
AGENT_ASKS = {"agent_on": "connect", "agent_off": "disconnect"}
PRESS_LANG = {Action.LANG_EN: "en", Action.LANG_KN: "kn"}
PRESS_VOICE = {Action.VOICE_ON: True, Action.VOICE_OFF: False}


def _set_lang(
    conn: sqlite3.Connection, prompt: sqlite3.Row, member_id: str, action: Action, option: Any
) -> tuple[str, dict[str, Any]]:
    """English or Kannada tapped. The reply comes in the new language. Right after joining,
    the voice question follows."""
    gdb.set_member_setting(conn, member_id, lang=PRESS_LANG[action])
    gdb.enqueue_to(conn, member_id, "lang_set", {})
    if json.loads(prompt["payload_json"]).get("then") == "voice":
        voice = gdb.create_prompt(conn, member_id, PromptKind.VOICE, {"onboarding": True})
        gdb.enqueue_to(conn, member_id, "choose_voice", {"prompt_id": voice})
    return "lang_set", {}


def _set_voice(
    conn: sqlite3.Connection, prompt: sqlite3.Row, member_id: str, action: Action, option: Any
) -> tuple[str, dict[str, Any]]:
    voice = PRESS_VOICE[action]
    gdb.set_member_setting(conn, member_id, voice=voice)
    payload: dict[str, Any] = {"voice": voice}
    if json.loads(prompt["payload_json"]).get("onboarding") is True:
        member = gdb.get_member(conn, member_id)
        approver = gdb.approver_of(conn, member["household_id"]) if member is not None else None
        if approver is not None:
            payload["onboarding"] = True
            payload["approver_label"] = approver["label"]
    gdb.enqueue_to(conn, member_id, "voice_set", payload)
    return "voice_set", {}


def _join(
    conn: sqlite3.Connection, prompt: sqlite3.Row, member_id: str, action: Action, option: Any
) -> tuple[str, dict[str, Any]]:
    """The invitee's own tap. Join: active, then the language and voice questions. No: removed.
    An invite older than INVITE_TTL no longer counts (the sweep marks it expired)."""
    member = gdb.get_member(conn, member_id)
    pressed = datetime.fromisoformat(prompt["used_at"])  # the press time, from the gate clock
    if datetime.fromisoformat(member["created_at"]) + gdb.INVITE_TTL <= pressed:
        raise PromptRefused("not_current")
    approver = gdb.approver_of(conn, member["household_id"])
    body = {"label": member["label"]}
    if action is Action.DECLINE_JOIN:
        if not gdb.decline_member(conn, member_id):
            raise PromptRefused("not_current")
        if approver is not None:
            gdb.enqueue_to(conn, approver["member_id"], "declined", body)
        return "declined", {}
    if not gdb.join_member(conn, member_id):
        raise PromptRefused("not_current")
    lang = gdb.create_prompt(conn, member_id, PromptKind.LANG, {"then": "voice"})
    gdb.enqueue_to(conn, member_id, "choose_lang", {"prompt_id": lang, "onboarding": True})
    if approver is not None:
        gdb.enqueue_to(conn, approver["member_id"], "joined", body)
    return "joined", {}


def _forget(
    conn: sqlite3.Connection, prompt: sqlite3.Row, member_id: str, action: Action, option: Any
) -> tuple[str, dict[str, Any]]:
    """The asker's own tap on the forget prompt. Forget: their item memory is deleted. Keep:
    nothing changes. Only this asker's rows, never another asker's."""
    member = gdb.get_member(conn, member_id)
    if member is None or member["role"] != Role.PARENT.value:
        raise PromptRefused("not_found")
    if action is Action.KEEP:
        gdb.enqueue_to(conn, member_id, "kept", {})
        return "kept", {}
    gdb.forget_items(conn, member_id)
    gdb.enqueue_to(conn, member_id, "forgotten", {})
    return "forgotten", {}


def choice_names(product: Mapping[str, Any]) -> tuple[str, str]:
    """Name and pack of a cached product, cleaned like search results for the model. A name
    that ends with its pack loses it, so the pack is not shown twice."""
    name = clean_product_text(str(product.get("name", "")))
    pack = clean_product_text(str(product.get("pack", "")), PACK_TEXT)
    if pack and name.lower().endswith(pack.lower()) and len(name) > len(pack):
        name = name[: -len(pack)].rstrip(" ,-")
    return name, pack


def pick_sentence(chosen: Mapping[str, str]) -> str:
    """The fixed sentence the bot gives the model after a Pick (PRD v1.5 s. 5, plus spin_id)."""
    what = f"{chosen['name']}, {chosen['pack']}" if chosen["pack"] else chosen["name"]
    return f"The asker chose: {what}, sku {chosen['sku_id']}, spin {chosen['spin_id']}."


def _choice_pairs(options: Any) -> list[tuple[str, str]] | None:
    """(sku_id, spin_id) for 1 to MAX_CHOICE_OPTIONS distinct options, or None."""
    if not isinstance(options, list) or not 1 <= len(options) <= MAX_CHOICE_OPTIONS:
        return None
    pairs: list[tuple[str, str]] = []
    for raw in options:
        if not isinstance(raw, Mapping) or set(raw) != {"sku_id", "spin_id"}:
            return None
        pair = (raw["sku_id"], raw["spin_id"])
        if not all(isinstance(v, str) and v.strip() for v in pair) or pair in pairs:
            return None
        pairs.append(pair)
    return pairs


def _open_mandates(conn: sqlite3.Connection, asker_id: str) -> list[sqlite3.Row]:
    """This asker's open orders, and their held one."""
    return conn.execute(
        f"SELECT * FROM mandates WHERE asker_id = ? "  # noqa: S608
        f"AND (state IN ({gdb._open_list()}) OR state = 'HELD')",
        (asker_id,),
    ).fetchall()


def _open_mandates_of_approver(conn: sqlite3.Connection, approver_id: str) -> list[sqlite3.Row]:
    """Open or held orders assigned to this approver (e.g. sent to the backup)."""
    return conn.execute(
        f"SELECT * FROM mandates WHERE approver_id = ? "  # noqa: S608
        f"AND (state IN ({gdb._open_list()}) OR state = 'HELD')",
        (approver_id,),
    ).fetchall()


def _backups_removable_by(conn: sqlite3.Connection, hid: str, me: str) -> list[sqlite3.Row]:
    """The other approvers (active or invited) `me` may remove: only when `me` is the primary
    approver (the oldest active one). A backup can never remove the primary."""
    primary = gdb.approver_of(conn, hid)
    if primary is None or primary["member_id"] != me:
        return []
    return conn.execute(
        "SELECT * FROM members WHERE household_id = ? AND role = ? AND member_id != ? "
        "AND status IN ('invited', 'active') ORDER BY created_at, rowid",
        (hid, Role.KID.value, me),
    ).fetchall()


class PromptRefused(Exception):
    """A prompt handler refuses the press. Nothing it or use_prompt wrote is kept."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _result(code: str) -> dict[str, Any]:
    return {"ok": code in OK_CODES, "code": code}


def _reorder_answer(code: str, **extra: Any) -> dict[str, Any]:
    """A reorder that worked: the gate speaks next, or the model gets the items. Not a press."""
    return {"ok": True, "code": code, **extra}


class Actions:
    def __init__(
        self,
        gate: Gate,
        upi: SimulatedUpi,
        server_key: str,
        store_app_url: str = "",
        agent_public_url: str = "",
    ) -> None:
        check_server_key(server_key)
        if (problem := store_url_problem(store_app_url)) is not None:
            raise ValueError(f"STORE_APP_URL: {problem}")
        self.gate = gate
        self.db = gate.db
        self.store = gate.store
        self.upi = upi
        self._key = server_key
        # The store app's cart page for Open in store. Empty: the card has no such button.
        self.store_app_url = store_app_url
        # Payment page (PRD v1.5 s. 9B): STORE_APP_URL's https origin. Empty (no https): the
        # old in-chat simulated PIN. The link is built here from settings and the stored
        # paasId, never taken from the store's answer or the model.
        self.pay_base = https_origin(store_app_url)
        # The public agent endpoint, as an outside agent reaches it. Shown with a new key.
        self.agent_public_url = agent_public_url
        gate.before_prepare = self.sweep_payments
        gate.card_buttons = self._card_buttons
        self._handlers = {
            Action.CONFIRM: self._confirm,
            Action.STOP: self._stop,
            Action.ADD_MORE: self._add_more,
            Action.CHANGE: self._change,
            Action.URGENT: self._urgent,
            Action.SWITCH_APPROVER: self._switch_approver,
            Action.EMERGENCY_COD: self._emergency_cod,
            Action.APPROVE: self._approve,
            Action.REJECT: self._reject,
            Action.PAY: self._pay,
            Action.DONT_PAY: self._dont_pay,
            Action.REPLACE_CART: self._replace,
            Action.NOT_NOW: self._not_now,
            Action.REVIEWED: self._reviewed,
            Action.OPEN_IN_STORE: self._open_in_store,
            Action.FILL_CART: self._fill_for_handoff,
            Action.CANCEL_FILL: self._cancel_fill,
        }
        assert set(self._handlers) == set(ACTION_ROLES)
        self._prompt_handlers: dict[PromptKind, PromptHandler] = {}
        self.register_prompt(PromptKind.LANG, _set_lang)
        self.register_prompt(PromptKind.VOICE, _set_voice)
        self.register_prompt(PromptKind.JOIN, _join)
        self.register_prompt(PromptKind.REMOVE, self._remove)
        self.register_prompt(PromptKind.FORGET, _forget)
        self.register_prompt(PromptKind.AGENT, self._agent_press)
        self.register_prompt(PromptKind.CHOICE, self._pick)
        self.register_prompt(PromptKind.APPROVER, self._pick_approver)
        self.register_prompt(PromptKind.LIMITS, self._limits_press)
        self.after = AfterDelivery(self)  # registers the after-delivery prompts
        self.nudge = DailyNudge(self)  # registers the daily nudge prompt
        self.routines = ApproverRoutines(self)  # the approver's view of the daily lists

    # ----- entry -----------------------------------------------------------------------

    async def act(
        self, number: str, message_id: str, action: str, ref: str, option: int | None = None
    ) -> dict[str, Any]:
        """One button press. Never raises for a bad press. A repeat does nothing.

        `ref` is a mandate_id for an order button and a prompt_id for any other button.
        `option` is for option buttons only (Pick, remove).
        """
        try:
            try:
                wanted = Action(action)
            except ValueError:
                return _result("not_found")
            if wanted in PROMPT_ACTIONS:
                return await self._prompt_press(number, message_id, wanted, ref, option)
            if option is not None:
                return _result("not_found")
            return await self._act(number, message_id, action, ref)
        except Exception as exc:  # no details: they could hold a number
            log.error("press failed: %s", type(exc).__name__)
            return _result("error")

    # ----- settings questions (language, voice) ---------------------------------------

    def ask(self, number: str, kind: str) -> dict[str, Any]:
        """Show this member the language or voice buttons, as a new prompt.

        The bot calls this when the member sends the word "language" (or "voice"). The word
        only asks the question: nothing changes until the member taps a button (rule 2). A new
        prompt makes any older one of the same kind not current.
        """
        if kind in AGENT_ASKS:
            return self._ask_agent(number, AGENT_ASKS[kind])
        if kind == "problem":
            return self._guard("problem word", lambda: self.after.ask_problem(number))
        if kind == "settings":
            return self._guard("settings word", lambda: self._settings(number))
        if kind == "urgent":
            return self._guard("urgent word", lambda: self.ask_urgent(number))
        if kind == "approver":
            return self._guard("approver word", lambda: self._ask_approver(number))
        if kind == "daily":
            return self._guard("daily word", lambda: self.nudge.ask_daily(number))
        try:
            wanted = PromptKind(kind)
        except ValueError:
            return _result("not_found")
        message = ASK_KINDS.get(wanted)
        member = gdb.member_for_number(self.db.conn(), number, invited=True)
        if message is None or member is None:
            return _result("not_found")
        if (member["status"] == "invited") != (wanted is PromptKind.JOIN):
            return _result("not_found")  # join is for invitees, settings for members
        if wanted is PromptKind.FORGET:
            return self._ask_forget(member)
        payload: dict[str, Any] = {}
        with self.db.tx() as conn:
            if wanted is PromptKind.JOIN:
                approver = gdb.approver_of(conn, member["household_id"])
                payload = {
                    "label": member["label"],
                    "approver_label": approver["label"] if approver is not None else "",
                }
            prompt_id = gdb.create_prompt(conn, member["member_id"], wanted, now=self._now())
            gdb.enqueue_to(conn, member["member_id"], message, {"prompt_id": prompt_id, **payload})
        return _result("asked")

    def _settings(self, number: str) -> dict[str, Any]:
        """ "my settings" from any active member (PRD v1.5 s. 9E). Read only. The address is the
        household's, saved from the store account at setup, never typed in chat."""
        member = gdb.member_for_number(self.db.conn(), number)
        if not gdb.is_active(member):
            return _result("not_found")
        with self.db.tx() as conn:
            household = gdb.get_household(conn, member["household_id"])
            approver = gdb.approver_of(conn, member["household_id"])
            if household is None or approver is None:
                return _result("not_found")
            spent = self.gate.spent_this_month(
                conn, {"store_account": household["store_account"], "id": ""}, self._now()
            )
            caps = self.gate.limits(conn, household["id"])
            gdb.enqueue_to(
                conn,
                member["member_id"],
                "settings_show",
                {
                    "label": member["label"],
                    "lang": member["lang"],
                    "voice": bool(member["voice"]),
                    "approver": approver["label"],
                    "address": household["address_text"],
                    "order_cap": caps.per_order,
                    "month_left": max(0, caps.monthly - spent),
                },
            )
        return _result("asked")

    def _guard(self, what: str, call: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        try:
            return call()
        except Exception as exc:  # no details: they could hold a label or a number
            log.error("%s failed: %s", what, type(exc).__name__)
            return _result("error")

    def problem_note(
        self, number: str, text: str | None = None, photo_token: str | None = None
    ) -> dict[str, Any]:
        """The asker's voice note (as text) or photo while a problem report waits to be sent.
        See `AfterDelivery.note`. Never raises."""
        return self._guard("problem note", lambda: self.after.note(number, text, photo_token))

    def _ask_forget(self, member: sqlite3.Row) -> dict[str, Any]:
        """ "forget" from an asker: how many items are remembered, and Forget / Keep buttons.
        The word only asks. Nothing is deleted until the asker taps Forget (rule 2)."""
        if member["role"] != Role.PARENT.value:
            return _result("not_found")
        me = member["member_id"]
        with self.db.tx() as conn:
            n = gdb.memory_count(conn, me)
            if n == 0:
                gdb.enqueue_to(conn, me, "forget_none", {})
                return _result("asked")
            prompt_id = gdb.create_prompt(conn, me, PromptKind.FORGET, now=self._now())
            gdb.enqueue_to(conn, me, "forget_ask", {"prompt_id": prompt_id, "n": n})
        return _result("asked")

    # ----- agent keys (PRD v1.5 s. 11) --------------------------------------------------

    def _ask_agent(self, number: str, mode: str) -> dict[str, Any]:
        """ "connect AI" or "disconnect AI" from an active member (an asker, or the approver for
        one tap): the buttons, as a new prompt. The words change nothing. Disconnect with no
        key: one fixed reply, no prompt."""
        member = gdb.member_for_number(self.db.conn(), number)
        if not gdb.is_active(member):
            return _result("not_found")
        me = member["member_id"]
        with self.db.tx() as conn:
            has_key = gdb.has_agent_key(conn, me)
            if mode == "disconnect" and not has_key:
                gdb.enqueue_to(conn, me, "agent_none", {})
                return _result("asked")
            payload = {"mode": mode, "has_key": has_key}
            prompt_id = gdb.create_prompt(conn, me, PromptKind.AGENT, payload, now=self._now())
            gdb.enqueue_to(conn, me, "agent_ask", {"prompt_id": prompt_id, **payload})
        return _result("asked")

    def _agent_press(
        self,
        conn: sqlite3.Connection,
        prompt: sqlite3.Row,
        member_id: str,
        action: Action,
        option: Any,
    ) -> tuple[str, dict[str, Any]]:
        """The member's own tap on their agent prompt. Get key on a connect prompt, Disconnect
        on a disconnect prompt, Not now on either. Anything else changes nothing. The approver
        is told about an asker's key, never about their own."""
        member = gdb.get_member(conn, member_id)
        if member is None:
            raise PromptRefused("not_found")
        mode = json.loads(prompt["payload_json"]).get("mode")
        if action is Action.AGENT_CANCEL:
            gdb.enqueue_to(conn, member_id, "kept", {})
            return "kept", {}
        approver = gdb.approver_of(conn, member["household_id"])
        if approver is not None and approver["member_id"] == member_id:
            approver = None
        told = {"label": member["label"]}
        if action is Action.NEW_KEY and mode == "connect":
            key = gdb.create_agent_key(conn, member_id, self._now())
            text = agent_key_text(key, member["lang"], self.agent_public_url)
            if approver is not None:
                gdb.enqueue_to(conn, approver["member_id"], "agent_connected", told)
            return "key_made", {"show_once": text}
        if action is Action.END_KEY and mode == "disconnect":
            if not gdb.revoke_agent_key(conn, member_id, self._now()):
                gdb.enqueue_to(conn, member_id, "agent_none", {})
                return "no_key", {}
            gdb.enqueue_to(conn, member_id, "agent_ended", {})
            if approver is not None:
                gdb.enqueue_to(conn, approver["member_id"], "agent_disconnected", told)
            return "key_ended", {}
        raise PromptRefused("not_found")

    def save_daily_list(self, number: str, items: Any) -> dict[str, Any]:
        """The bot's `save_daily_list` step. See `DailyNudge.propose_daily`. Never raises."""
        return self._guard("daily list", lambda: self.nudge.propose_daily(number, items))

    # ----- tap choices (PRD v1.5 s. 5) --------------------------------------------------

    def choice(self, number: str, question: Any, options: Any) -> dict[str, Any]:
        """The model's tap question to an asker, with the item IDs it picked. Never raises.

        The bot calls this for its `ask_choice` step (not an Ordr MCP tool). The gate checks
        every option against this household's search cache, writes the labels from store data,
        makes the choice prompt and queues the question with its buttons or list. Codes:
        `asked` (with `prompt_id`), `not_found` (not an active asker), `bad_question`,
        `question_blocked`, `bad_options`, `item_not_from_search`, `out_of_stock`, `too_long`.
        Refused: nothing is written, except the audit row for a blocked question.
        """
        try:
            return self._choice(number, question, options)
        except Exception as exc:  # no details: they could hold the asker's words
            log.error("choice failed: %s", type(exc).__name__)
            return _result("error")

    def _choice(self, number: str, question: Any, options: Any) -> dict[str, Any]:
        member = gdb.member_for_number(self.db.conn(), number)
        if member is None or member["role"] != Role.PARENT.value:
            return _result("not_found")
        me, hid = member["member_id"], member["household_id"]
        text = " ".join(question.split()) if isinstance(question, str) else ""
        if not text or len(text) > MAX_QUESTION:
            return _result("bad_question")
        now = self._now()
        why = question_problem(text)
        if why is not None:  # only the kind of problem: the text may hold the very number
            with self.db.tx() as conn:
                append_audit(conn, hid, None, "question_blocked", {"by": me, "why": why}, now)
            return _result("question_blocked")
        pairs = _choice_pairs(options)
        if pairs is None:
            return _result("bad_options")
        cutoff = gdb.iso(now - timedelta(minutes=self.gate.policy.search_result_ttl_minutes))
        with self.db.tx() as conn:
            chosen: list[dict[str, str]] = []
            for sku_id, spin_id in pairs:
                seen = conn.execute(
                    "SELECT payload_json FROM search_results WHERE household_id = ? "
                    "AND sku_id = ? AND spin_id = ? AND seen_at >= ?",
                    (hid, sku_id, spin_id, cutoff),
                ).fetchone()
                if seen is None:
                    return _result("item_not_from_search")
                product = json.loads(seen["payload_json"])
                if product.get("in_stock") is not True:
                    return _result("out_of_stock")
                name, pack = choice_names(product)
                if not name:
                    return _result("bad_options")
                entry: dict[str, Any] = {
                    "sku_id": sku_id,
                    "spin_id": spin_id,
                    "name": name,
                    "pack": pack,
                }
                if product.get("sponsored") is True:
                    entry["sponsored"] = True
                chosen.append(entry)
            shown_all = [
                {
                    "name": o["name"],
                    "pack": o["pack"],
                    **({"sponsored": True} if o.get("sponsored") is True else {}),
                }
                for o in chosen
            ]
            try:  # both languages, every page: the asker may change language before it is sent
                for offset in range(0, len(shown_all), CHOICE_PAGE_SIZE):
                    page_payload = {
                        "prompt_id": "0" * 32,
                        "question": text,
                        "options": shown_all[offset : offset + CHOICE_PAGE_SIZE],
                        "offset": offset,
                        "has_more": offset + CHOICE_PAGE_SIZE < len(shown_all),
                    }
                    for lang in LANGS:
                        render("choice_ask", Role.PARENT, page_payload, lang=lang)
            except MessageTooLong:
                return _result("too_long")
            prompt_id = gdb.create_prompt(
                conn,
                me,
                PromptKind.CHOICE,
                {"question": text, "options": chosen, "offset": 0},
                now,
            )
            gdb.enqueue_to(
                conn,
                me,
                "choice_ask",
                {
                    "prompt_id": prompt_id,
                    "question": text,
                    "options": shown_all[:CHOICE_PAGE_SIZE],
                    "offset": 0,
                    "has_more": len(shown_all) > CHOICE_PAGE_SIZE,
                },
            )
        return {**_result("asked"), "prompt_id": prompt_id}

    def _pick(
        self, conn: sqlite3.Connection, prompt: sqlite3.Row, me: str, action: Action, option: Any
    ) -> tuple[str, dict[str, Any]]:
        """The asker's tap on a choice prompt. Pick: option n from the stored prompt, and the
        fixed sentence for the model. Show more: next page of up to 4 options. Say again:
        nothing else; the bot starts over.

        A Pick whose item has left the search window would only be refused by prepare_order,
        so the prompt is used up here and the asker is asked to say it again.
        """
        if action is Action.SAY_AGAIN:
            return "say_again", {}
        stored = json.loads(prompt["payload_json"])
        options = stored.get("options") or []
        if action is Action.SHOW_MORE:
            offset = stored.get("offset") if isinstance(stored.get("offset"), int) else 0
            next_offset = offset + CHOICE_PAGE_SIZE
            if next_offset >= len(options):
                return "say_again", {}
            question = str(stored.get("question") or "")
            page = [
                {
                    "name": o["name"],
                    "pack": o["pack"],
                    **({"sponsored": True} if o.get("sponsored") is True else {}),
                }
                for o in options[next_offset : next_offset + CHOICE_PAGE_SIZE]
            ]
            next_pid = gdb.create_prompt(
                conn,
                me,
                PromptKind.CHOICE,
                {"question": question, "options": options, "offset": next_offset},
                self._now(),
            )
            gdb.enqueue_to(
                conn,
                me,
                "choice_ask",
                {
                    "prompt_id": next_pid,
                    "question": question,
                    "options": page,
                    "offset": next_offset,
                    "has_more": next_offset + CHOICE_PAGE_SIZE < len(options),
                },
            )
            return "more", {}
        if not isinstance(option, int) or not 0 <= option < len(options):
            raise PromptRefused("not_found")
        chosen = options[option]
        hid = gdb.get_member(conn, me)["household_id"]
        now = self._now()
        cutoff = gdb.iso(now - timedelta(minutes=self.gate.policy.search_result_ttl_minutes))
        fresh = conn.execute(
            "SELECT 1 FROM search_results WHERE household_id = ? AND sku_id = ? "
            "AND spin_id = ? AND seen_at >= ?",
            (hid, chosen["sku_id"], chosen["spin_id"], cutoff),
        ).fetchone()
        if fresh is None:
            gdb.enqueue_to(conn, me, "choice_expired", {})
            return "expired", {}
        append_audit(
            conn,
            hid,
            None,
            "choice_picked",
            {"prompt_id": prompt["prompt_id"], "option": option, "sku_id": chosen["sku_id"]},
            now,
        )
        return "picked", {
            "sku_id": chosen["sku_id"],
            "spin_id": chosen["spin_id"],
            "name": chosen["name"],
            "pack": chosen["pack"],
            "sentence": pick_sentence(chosen),
        }

    # ----- the approver's words: add, a contact card, a label, remove -------------------

    def command(
        self, number: str, text: str | None = None, contact: str | None = None
    ) -> dict[str, Any]:
        """`_command`, then (PRD v1.5 s. 9E, W2 part B): other text while an asker's order
        waits for this approver says how to change it. The approver's words never reach the
        model or the tools (`caller_for`): Open in store edits the cart in the store app, or
        Reject and the asker taps Change. Code-written, no model."""
        result = self._command(number, text, contact)
        if result.get("code") != "not_command" or contact is not None:
            return result
        with self.db.tx() as conn:
            member = gdb.member_for_number(conn, number)
            if member is None or member["role"] != Role.KID.value:
                return result
            row = conn.execute(
                "SELECT * FROM mandates WHERE household_id = ? AND state = ? "
                "ORDER BY created_at DESC LIMIT 1",
                (member["household_id"], State.PARENT_CONFIRMED.value),
            ).fetchone()
            if row is None or gdb.is_self_order(conn, row["id"]):
                return result
            gdb.enqueue_to(
                conn,
                member["member_id"],
                "edit_how",
                {
                    "mandate_id": row["id"],
                    "asker_label": asker_label(conn, row["asker_id"]),
                    "store": Action.OPEN_IN_STORE.value in self._card_buttons(),
                },
            )
        return _result("edit_how")

    def _command(
        self, number: str, text: str | None = None, contact: str | None = None
    ) -> dict[str, Any]:
        """The approver's text or shared contact. Code reads only fixed words, never names.

        - "add": how to share a contact.
        - A contact card: checks the number is free and there is room, then an add prompt
          (15 min) holding the number. "" (no usable id): how to fix that.
        - The next text while an add prompt is open: the label. The invite is made only if
          the label is good and free; otherwise the prompt stays open for another try.
        - "remove": a remove prompt listing the askers, one button each.
        Anything else is `not_command`, and the bot gives its fixed reply.
        """
        conn = self.db.conn()
        member = gdb.member_for_number(conn, number)
        if member is None or member["role"] != Role.KID.value:
            return _result("not_found")
        me, hid = member["member_id"], member["household_id"]
        if contact is not None:
            return self._contact(me, hid, contact)
        word = " ".join((text or "").split()).strip(".!?").lower()
        if word in LIMITS_WORDS:
            return self._show_limits(me, hid)
        if (proposed := _parse_limit(word)) is not None:
            return self._propose_limit(me, hid, *proposed)
        if word in BACKUP_WORDS:
            return self._ask_backup(me, hid)
        if word in ("add", "ಸೇರಿಸಿ"):
            full = len(gdb.askers_of(conn, hid)) >= gdb.MAX_ASKERS
            self._tell(me, "add_full" if full else "add_ask_contact")
            return _result("asked")
        if word in ("remove", "ತೆಗೆದುಹಾಕಿ"):
            return self._ask_remove(me, hid)
        if text is not None and text.strip():
            outcome = self._label(me, hid, text)
            if outcome["code"] == "not_command" and _looks_like_phone(text):
                self._tell(me, "add_send_contact")
                return _result("asked")
            return outcome
        return _result("not_command")

    def _tell(self, member_id: str, kind: str, payload: Mapping[str, Any] | None = None) -> None:
        with self.db.tx() as conn:
            gdb.enqueue_to(conn, member_id, kind, dict(payload or {}))

    def _contact(self, me: str, hid: str, contact: str) -> dict[str, Any]:
        try:
            number = gdb.clean_number(contact)
        except gdb.MemberError:
            self._tell(me, "add_no_id")
            return _result("add_no_id")
        with self.db.tx() as conn:
            backup = self._backup_pending(conn, me)
            if gdb.member_for_number(conn, number, invited=True) is not None:
                code = "add_number_taken"
            elif backup and _approver_seats(conn, hid) >= gdb.MAX_APPROVERS:
                code = "backup_full"
            elif not backup and len(gdb.askers_of(conn, hid)) >= gdb.MAX_ASKERS:
                code = "add_full"
            else:
                payload = {"number": number, "backup": True} if backup else {"number": number}
                gdb.create_prompt(conn, me, PromptKind.ADD, payload, self._now())
                code = "add_ask_label"
            gdb.enqueue_to(conn, me, code, {})
        return _result(code)

    def _label(self, me: str, hid: str, text: str) -> dict[str, Any]:
        now = self._now()
        conn = self.db.conn()
        pending = conn.execute(  # an add with its number: "add backup" alone waits for one
            "SELECT 1 FROM prompts WHERE member_id = ? AND kind = ? AND used_at IS NULL "
            "AND expires_at > ? AND json_extract(payload_json, '$.number') IS NOT NULL "
            "ORDER BY rowid DESC LIMIT 1",
            (me, PromptKind.ADD.value, gdb.iso(now)),
        ).fetchone()
        if pending is None:
            return _result("not_command")
        word = " ".join(text.split()).strip(".!?").lower()
        if word in _CANCEL_ADD_WORDS:
            with self.db.tx() as conn:
                if gdb.use_text_prompt(conn, me, PromptKind.ADD, now) is None:
                    return _result("not_command")
                gdb.enqueue_to(conn, me, "add_cancelled", {})
            return _result("add_cancelled")
        if _has_phone_digits(text):
            # A typed number is never a name: it would show on every card. The prompt stays open.
            self._tell(me, "add_bad_label")
            return _result("add_bad_label")
        try:
            label = gdb.clean_label(text)
        except gdb.MemberError:
            self._tell(me, "add_bad_label")
            return _result("add_bad_label")
        try:
            with self.db.tx() as conn:
                used = gdb.use_text_prompt(conn, me, PromptKind.ADD, now)
                if used is None:
                    return _result("not_command")
                stored = json.loads(used["payload_json"])
                number = stored["number"]
                backup = stored.get("backup") is True
                household = gdb.get_household(conn, hid)
                gdb.add_member(
                    conn,
                    household_id=hid,
                    role=Role.KID if backup else Role.PARENT,
                    store_account=f"{household['store_account']}-backup" if backup else None,
                    label=label,
                    number=number,
                    lang="en",  # they choose right after joining
                    voice=False,
                    now=now,
                    invited=True,
                )
                gdb.enqueue_to(
                    conn, me, "backup_invited" if backup else "invited", {"label": label}
                )
        except gdb.MemberError as exc:  # rolled back: the add prompt is still open
            code = {
                "label_taken": "add_label_taken",
                "number_taken": "add_number_taken",
                "too_many_askers": "add_full",
                "approver_exists": "backup_full",
            }.get(exc.code, "add_bad_label")
            self._tell(me, code)
            return _result(code)
        return _result("invited")

    # ----- the approver's own limits and backup (PRD v1.5 s. 9E) -------------------------

    def _show_limits(self, me: str, hid: str) -> dict[str, Any]:
        """ "limits": the household's caps now, and how to change them. Read only."""
        with self.db.tx() as conn:
            caps = self.gate.limits(conn, hid)
            backup = _approver_seats(conn, hid) >= 2
            gdb.enqueue_to(
                conn,
                me,
                "limits_show",
                {
                    "order_cap": caps.per_order,
                    "month_cap": caps.monthly,
                    "cod_cap": caps.cod,
                    "day_cap": caps.daily,
                    "reminder": caps.reminder,
                    "backup": backup,
                },
            )
        return _result("asked")

    def _propose_limit(self, me: str, hid: str, which: str, rupees: int) -> dict[str, Any]:
        """ "order cap 2000", "month cap 8000", "cash cap 300", "cash off", "day cap 1000",
        "day off", "reminder 15": code reads the words. Nothing changes until the approver taps
        Save (rule 2). `rupees` is minutes for the reminder."""
        with self.db.tx() as conn:
            caps = self.gate.limits(conn, hid)
            new = {
                "per_order": caps.per_order,
                "monthly": caps.monthly,
                "cod": caps.cod,
                "daily": caps.daily,
                "reminder": caps.reminder,
            }
            new[which] = rupees if which == "reminder" else rupees * 100
            low, high = LIMIT_RANGE[which]
            problem = None
            if which == "reminder" and not (
                low <= rupees <= high and rupees < self.gate.policy.mandate_ttl_minutes
            ):
                problem = "reminder_range"
            elif which != "reminder" and not low <= rupees <= high:
                problem = "range"
            elif new["monthly"] < new["per_order"]:
                problem = "month_below_order"
            elif new["cod"] > new["per_order"]:
                problem = "cod_above_order"
            if problem is not None:
                gdb.enqueue_to(
                    conn,
                    me,
                    "limits_bad",
                    {"problem": problem, "which": which, "low": low * 100, "high": high * 100},
                )
                return _result("asked")
            prompt_id = gdb.create_prompt(conn, me, PromptKind.LIMITS, new, self._now())
            gdb.enqueue_to(
                conn,
                me,
                "limits_confirm",
                {
                    "prompt_id": prompt_id,
                    "order_cap": new["per_order"],
                    "month_cap": new["monthly"],
                    "cod_cap": new["cod"],
                    "day_cap": new["daily"],
                    "reminder": new["reminder"],
                },
            )
        return _result("asked")

    def _limits_press(
        self, conn: sqlite3.Connection, prompt: sqlite3.Row, me: str, action: Action, option: Any
    ) -> tuple[str, dict[str, Any]]:
        """The approver's own Save or Cancel on proposed limits. One atomic write, audited."""
        member = gdb.get_member(conn, me)
        if member is None or member["role"] != Role.KID.value:
            raise PromptRefused("not_found")
        if action is Action.LIMITS_CANCEL:
            gdb.enqueue_to(conn, me, "limits_kept", {})
            return "kept", {}
        new = json.loads(prompt["payload_json"])
        try:
            gdb.set_limits(
                conn,
                member["household_id"],
                me,
                per_order=int(new["per_order"]),
                monthly=int(new["monthly"]),
                cod=int(new["cod"]),
                daily=int(new.get("daily", 0)),
                reminder=int(new["reminder"]) if new.get("reminder") else None,
                now=self._now(),
            )
        except sqlite3.IntegrityError:
            raise PromptRefused("not_current") from None
        caps = self.gate.limits(conn, member["household_id"])
        gdb.enqueue_to(
            conn,
            me,
            "limits_saved",
            {
                "order_cap": caps.per_order,
                "month_cap": caps.monthly,
                "cod_cap": caps.cod,
                "day_cap": caps.daily,
                "reminder": caps.reminder,
            },
        )
        return "limits_saved", {}

    def _backup_pending(self, conn: sqlite3.Connection, me: str) -> bool:
        """An open "add backup" from this approver, waiting for the contact."""
        row = conn.execute(
            "SELECT payload_json FROM prompts WHERE member_id = ? AND kind = ? AND used_at IS NULL "
            "AND expires_at > ? ORDER BY rowid DESC LIMIT 1",
            (me, PromptKind.ADD.value, gdb.iso(self._now())),
        ).fetchone()
        if row is None:
            return False
        stored = json.loads(row["payload_json"])
        return stored.get("backup") is True and "number" not in stored

    def _ask_backup(self, me: str, hid: str) -> dict[str, Any]:
        """ "add backup": the next shared contact becomes an invited backup approver, who joins
        only by tapping Join. Optional: households without one work as before."""
        with self.db.tx() as conn:
            if _approver_seats(conn, hid) >= gdb.MAX_APPROVERS:
                gdb.enqueue_to(conn, me, "backup_full", {})
                return _result("asked")
            gdb.create_prompt(conn, me, PromptKind.ADD, {"backup": True}, self._now())
            gdb.enqueue_to(conn, me, "backup_ask_contact", {})
        return _result("asked")

    def _ask_remove(self, me: str, hid: str) -> dict[str, Any]:
        """Askers, active or invited. The primary approver also sees the backup approver
        (active or invited), after the askers. A backup never sees the primary."""
        with self.db.tx() as conn:
            people = list(gdb.askers_of(conn, hid)) + _backups_removable_by(conn, hid, me)
            if not people:
                gdb.enqueue_to(conn, me, "remove_none", {})
                return _result("asked")
            options = [{"member_id": a["member_id"], "label": a["label"]} for a in people]
            prompt_id = gdb.create_prompt(
                conn, me, PromptKind.REMOVE, {"options": options}, self._now()
            )
            labels = [a["label"] for a in people]
            for first in range(0, len(labels), 3):  # 3 buttons a message
                gdb.enqueue_to(
                    conn,
                    me,
                    "remove_choose",
                    {"prompt_id": prompt_id, "labels": labels, "first": first},
                )
        return _result("asked")

    def _remove(
        self, conn: sqlite3.Connection, prompt: sqlite3.Row, me: str, action: Action, option: Any
    ) -> tuple[str, dict[str, Any]]:
        """The approver tapped a name. Removal and the stop of their open order: one transaction."""
        options = json.loads(prompt["payload_json"]).get("options") or []
        if not isinstance(option, int) or not 0 <= option < len(options):
            raise PromptRefused("not_found")
        target = gdb.get_member(conn, options[option]["member_id"])
        approver = gdb.get_member(conn, me)
        hid = approver["household_id"]
        backup = target is not None and target["role"] == Role.KID.value
        if (
            target is None
            or target["household_id"] != hid
            or (not backup and target["role"] != Role.PARENT.value)
            or (  # checked again at the tap: only the primary, only the other approver
                backup
                and target["member_id"]
                not in {b["member_id"] for b in _backups_removable_by(conn, hid, me)}
            )
            or not gdb.remove_member(conn, target["member_id"])
        ):
            raise PromptRefused("not_current")
        close: list[str] = []
        reason = "approver removed" if backup else "asker removed"
        rows = _open_mandates(conn, target["member_id"])
        if backup:  # orders waiting on the backup's card, or being paid on their account
            rows += _open_mandates_of_approver(conn, target["member_id"])
        seen: set[str] = set()
        for row in rows:
            if row["id"] in seen:
                continue
            seen.add(row["id"])
            if self._stop_in_tx(conn, row, me, self._now(), reason) == "close_unpaid":
                close.append(row["id"])
        gdb.enqueue_to(conn, me, "removed", {"label": target["label"]})
        return "removed", {"_close_unpaid": close}

    # ----- prompt presses (language, voice, join, item choice) ---------------------------

    def register_prompt(self, kind: PromptKind, handler: PromptHandler) -> None:
        """What a press on this kind of prompt does. Rows 2, 3 and tap choices add theirs."""
        self._prompt_handlers[kind] = handler

    async def _prompt_press(
        self, number: str, message_id: str, action: Action, prompt_id: str, option: int | None
    ) -> dict[str, Any]:
        """Rule 6 for every non-order button, in one place.

        The number must be a member (invited counts here; `use_prompt` then requires invited
        for a join prompt and active for the rest) and the prompt must be theirs, or it is
        `not_found` and nothing is written. Then, in one transaction: the prompt is used
        (`use_prompt` checks member, unused, unexpired, kind) and the handler makes its change.
        A used or expired prompt is `not_current`.
        """
        if not all(isinstance(v, str) and v.strip() for v in (number, message_id, prompt_id)):
            return _result("not_found")
        if (action in OPTION_ACTIONS) != (option is not None):
            return _result("not_found")
        if option is not None and not (
            isinstance(option, int) and not isinstance(option, bool) and 0 <= option < MAX_OPTIONS
        ):
            return _result("not_found")
        conn = self.db.conn()
        member = gdb.member_for_number(conn, number, invited=True)
        prompt = conn.execute("SELECT * FROM prompts WHERE prompt_id = ?", (prompt_id,)).fetchone()
        if member is None or prompt is None or prompt["member_id"] != member["member_id"]:
            return _result("not_found")
        kind = PROMPT_ACTIONS[action]
        if prompt["kind"] != kind.value:
            return _result("not_found")
        handler = self._prompt_handlers.get(kind)
        if handler is None:
            return _result("not_built")  # the prompt stays unused
        with self.db.tx() as conn:
            first = gdb.claim_action(conn, message_id)
            earlier = None if first else gdb.action_code(conn, message_id)
        if not first:
            return _result(earlier or "in_progress")
        extra: dict[str, Any] = {}
        code = "error"
        try:
            try:
                with self.db.tx() as conn:
                    used = gdb.use_prompt(conn, prompt_id, member["member_id"], action, self._now())
                    if used is None:
                        code = "not_current"
                    else:
                        code, extra = handler(conn, used, member["member_id"], action, option)
            except PromptRefused as refused:  # rolled back: the prompt is still unused
                code = refused.code
            for mandate_id in extra.pop("_close_unpaid", []):  # after the commit, as for Stop
                await self._close_unpaid(mandate_id, "stopped_before_payment")
            nudge_order = extra.pop("_nudge_order", None)
            if nudge_order is not None:
                nudge_mid, nudge_items, open_add = nudge_order
                extra.update(
                    await self.nudge.build_order(nudge_mid, nudge_items, open_add=open_add)
                )
            if kind is PromptKind.REMOVE and code == "removed":
                await self._release_for(member["household_id"])
        finally:
            try:
                with self.db.tx() as conn:
                    gdb.set_action_code(conn, message_id, code)
            except sqlite3.Error as exc:
                log.error("could not save a press code: %s", type(exc).__name__)
        return {**_result(code), **extra}

    # ----- order presses ---------------------------------------------------------------

    async def _act(
        self, number: str, message_id: str, action: str, mandate_id: str
    ) -> dict[str, Any]:
        checked = self._check_press(number, message_id, action, mandate_id)
        if checked is None:
            return _result("not_found")
        wanted, member_id = checked
        with self.db.tx() as conn:
            first = gdb.claim_action(conn, message_id)
            earlier = None if first else gdb.action_code(conn, message_id)
        if not first:
            return _result(earlier or "in_progress")
        code = "error"
        try:
            code = await self._handlers[wanted](mandate_id, member_id)
        except GateError as exc:
            code = "not_current" if exc.code == "not_found" else exc.code
        finally:
            try:
                with self.db.tx() as conn:
                    gdb.set_action_code(conn, message_id, code)
            except sqlite3.Error as exc:  # the press is done; a repeat will say in_progress
                log.error("could not save a press code: %s", type(exc).__name__)
        await self._release_for(self._row(mandate_id)["household_id"])
        return _result(code)

    async def _release_for(self, household_id: str) -> None:
        """If the press freed the account, the next held order gets its turn. Never raises."""
        household = gdb.get_household(self.db.conn(), household_id)
        if household is not None:
            await self.gate.release_safely(household["store_account"])

    def _check_press(
        self, number: str, message_id: str, action: str, mandate_id: str
    ) -> tuple[Action, str] | None:
        """Active member, own household's mandate, right role, own order for an asker.

        Returns the action and the member_id, or None. Writes nothing.
        """
        if not all(
            isinstance(v, str) and v.strip() for v in (number, message_id, action, mandate_id)
        ):
            return None
        conn = self.db.conn()
        member = gdb.member_for_number(conn, number)
        if not gdb.is_active(member):
            return None
        role = Role(member["role"])
        row = gdb.get_mandate(conn, mandate_id)
        if row is None or row["household_id"] != member["household_id"]:
            return None
        if role is Role.PARENT and row["asker_id"] != member["member_id"]:
            return None
        if role is Role.KID and row["approver_id"] and row["approver_id"] != member["member_id"]:
            return None
        try:
            wanted = Action(action)
        except ValueError:
            return None
        if wanted is Action.STOP and role is Role.KID and row["asker_id"] == member["member_id"]:
            return wanted, member["member_id"]  # a self-order: the approver is its asker
        return (wanted, member["member_id"]) if ACTION_ROLES[wanted] is role else None

    # ----- small helpers ---------------------------------------------------------------

    def _now(self) -> datetime:
        return self.gate.clock()

    def _store_for_row(self, row: sqlite3.Row) -> Any:
        hh = gdb.get_household(self.db.conn(), row["household_id"])
        primary = hh["store_account"] if hh is not None else None
        return store_for(self.store, row["store_account"], primary)

    def _row(self, mandate_id: str) -> sqlite3.Row:
        row = gdb.get_mandate(self.db.conn(), mandate_id)
        if row is None:
            raise GateError("not_found")
        return row

    def _lost(self, mandate_id: str) -> str:
        """Someone else moved the mandate first. Report where it is."""
        return LOST.get(State(self._row(mandate_id)["state"]), "not_current")

    def _move(
        self,
        mandate_id: str,
        old: State,
        new: State,
        event: str,
        code: str,
        *,
        data: Mapping[str, Any] | None = None,
        tell: Mapping[Role, tuple[str, Mapping[str, Any]]] | None = None,
        reason: str | None = None,
    ) -> str:
        """One atomic move. Returns `code` if this call made it, else where the mandate is."""
        outbox = [OutboxMsg(role, kind, body) for role, (kind, body) in (tell or {}).items()]
        with self.db.tx() as conn:
            moved = transition(
                conn,
                mandate_id,
                old,
                new,
                event=event,
                data=data,
                set_fields={"reason": reason} if reason else None,
                outbox=outbox,
                now=self._now(),
            )
        return code if moved else self._lost(mandate_id)

    # ----- before the kid approves -----------------------------------------------------

    def _card_buttons(self) -> list[str]:
        """Approve and pay / Open in store / Reject. Open in store only with a store app link."""
        middle = [Action.OPEN_IN_STORE.value] if self.store_app_url else []
        return [Action.APPROVE.value, *middle, Action.REJECT.value]

    async def _confirm(self, mandate_id: str, by: str) -> str:
        now = self._now()
        with self.db.tx() as conn:
            row = gdb.get_mandate(conn, mandate_id)
            if row["state"] != State.PREPARED.value:
                return "not_current"
            if gdb.expire_one(conn, row, now):
                return "expired"
            card = _card(row)
            kid_card = {
                **card,
                "asker_label": asker_label(conn, row["asker_id"]),
                "waiting": gdb.held_count(conn, row["store_account"]),
                "buttons": self._card_buttons(),
            }
            if not transition(
                conn,
                mandate_id,
                State.PREPARED,
                State.PARENT_CONFIRMED,
                event="parent_confirmed",
                data={"by": by},
                outbox=[
                    OutboxMsg(Role.KID, "kid_card", kid_card),
                    OutboxMsg(
                        Role.PARENT,
                        "sent_to_kid",
                        {
                            **card,
                            "approver_label": approver_label(conn, row["household_id"]),
                            "buttons": [
                                Action.CHANGE.value,
                                Action.URGENT.value,
                                Action.STOP.value,
                            ],
                        },
                    ),
                ],
                now=now,
            ):
                return "not_current"
            # Item memory is saved after delivery, not here (PRD v1.5 s. 9D, arrival.py).
        return "confirmed"

    async def _urgent(self, mandate_id: str, by: str) -> str:
        """Urgent (PRD v1.5 s. 9E, W4): the asker's own order waiting for the approver. The
        approver gets the same card again, marked URGENT, with the same buttons. Once per order
        (audit `marked_urgent`). Never approves or pays anything."""
        return self._mark_urgent(mandate_id, by, self._now())

    def _mark_urgent(self, mandate_id: str, by: str, now: datetime) -> str:
        with self.db.tx() as conn:
            row = gdb.get_mandate(conn, mandate_id)
            if row["asker_id"] != by or row["state"] != State.PARENT_CONFIRMED.value:
                return "not_current"
            if gdb.expire_one(conn, row, now):
                return "expired"
            approver = gdb.mandate_approver(conn, row)
            if approver is None:
                return "not_current"
            backup = gdb.backup_approver_of(conn, row["household_id"], approver["member_id"])
            extra = {"has_backup": True, "backup_label": backup["label"]} if backup else {}
            if gdb.has_event(conn, mandate_id, "marked_urgent"):
                gdb.enqueue_to(
                    conn,
                    by,
                    "urgent_sent",
                    {
                        "mandate_id": mandate_id,
                        "again": True,
                        "approver_label": approver["label"],
                        **extra,
                    },
                )
                return "urgent"
            card = {
                **_card(row),
                "mandate_id": mandate_id,
                "asker_label": asker_label(conn, row["asker_id"]),
                "buttons": self._card_buttons(),
                "urgent": True,
            }
            gdb.enqueue_to(conn, approver["member_id"], "kid_card", card)
            gdb.enqueue_to(
                conn,
                by,
                "urgent_sent",
                {"mandate_id": mandate_id, "approver_label": approver["label"], **extra},
            )
            append_audit(conn, row["household_id"], mandate_id, "marked_urgent", {"by": by}, now)
        return "urgent"

    def ask_urgent(self, number: str) -> dict[str, Any]:
        """The word "urgent" from an asker: their order waiting for the approver, as the button."""
        member = gdb.member_for_number(self.db.conn(), number)
        if not gdb.is_active(member) or member["role"] != Role.PARENT.value:
            return _result("not_found")
        row = (
            self.db.conn()
            .execute(
                "SELECT id FROM mandates WHERE asker_id = ? AND state = ? "
                "ORDER BY created_at DESC LIMIT 1",
                (member["member_id"], State.PARENT_CONFIRMED.value),
            )
            .fetchone()
        )
        if row is None:
            with self.db.tx() as conn:
                gdb.enqueue_to(conn, member["member_id"], "urgent_none", {})
            return _result("asked")
        code = self._mark_urgent(row["id"], member["member_id"], self._now())
        return _result("asked" if code == "urgent" else code)

    # ----- backup approver & preferred approver (Phase 3) --------------------------------

    def _ask_approver(self, number: str) -> dict[str, Any]:
        """Asker asks to choose their preferred approver."""
        member = gdb.member_for_number(self.db.conn(), number)
        if not gdb.is_active(member) or member["role"] != Role.PARENT.value:
            return _result("not_found")
        with self.db.tx() as conn:
            approvers = gdb.approvers_of(conn, member["household_id"])
            if len(approvers) <= 1:
                label = approvers[0]["label"] if approvers else ""
                gdb.enqueue_to(
                    conn, member["member_id"], "approver_only_one", {"approver_label": label}
                )
                return _result("asked")
            options = [{"member_id": a["member_id"], "label": a["label"]} for a in approvers]
            prompt_id = gdb.create_prompt(
                conn, member["member_id"], PromptKind.APPROVER, {"options": options}, self._now()
            )
            gdb.enqueue_to(
                conn,
                member["member_id"],
                "choose_approver",
                {"prompt_id": prompt_id, "labels": [o["label"] for o in options]},
            )
        return _result("asked")

    def _pick_approver(
        self, conn: sqlite3.Connection, prompt: sqlite3.Row, me: str, action: Action, option: Any
    ) -> tuple[str, dict[str, Any]]:
        options = json.loads(prompt["payload_json"]).get("options") or []
        if not isinstance(option, int) or not 0 <= option < len(options):
            raise PromptRefused("not_found")
        chosen = options[option]
        try:
            gdb.set_preferred_approver(conn, me, chosen["member_id"], self._now())
        except ValueError:
            raise PromptRefused("not_current") from None
        gdb.enqueue_to(conn, me, "approver_set", {"approver_label": chosen["label"]})
        return "approver_set", {}

    async def _switch_approver(self, mandate_id: str, by: str) -> str:
        """Shift a waiting PARENT_CONFIRMED order to the household's backup approver.
        Tidies Approver 1's cart (Rule 7), aborts Mandate 1, re-searches fresh (Rule 5),
        checks/fills Approver 2's cart (Rule 7 + caps), and sends a fresh card to Approver 2."""
        now = self._now()
        with self.db.tx() as conn:
            row = gdb.get_mandate(conn, mandate_id)
            if row is None or row["asker_id"] != by or row["state"] != State.PARENT_CONFIRMED.value:
                return "not_current"
            if gdb.expire_one(conn, row, now):
                return "expired"
            household = gdb.get_household(conn, row["household_id"])
            current = gdb.mandate_approver(conn, row)
            if household is None or current is None:
                return "not_current"
            backup = gdb.backup_approver_of(conn, row["household_id"], current["member_id"])
            if backup is None:
                return "not_current"
            old_acct = row["store_account"]
            new_acct = gdb.approver_store_account(household, backup)

        async with AsyncExitStack() as stack:
            for acct in sorted({old_acct, new_acct}):
                await stack.enter_async_context(self.gate.account_lock(acct))
            with self.db.tx() as conn:
                row = gdb.get_mandate(conn, mandate_id)
                if row is None or row["state"] != State.PARENT_CONFIRMED.value:
                    return "not_current"
                if gdb.expire_one(conn, row, self._now()):
                    return "expired"
                old_hash = row["cart_hash"]
                old_max = row["max_total_paise"]
                request_items = json.loads(row["request_json"])["items"]
            # 1. Tidy Approver 1's cart ONLY if it still matches what Ordr wrote (Rule 7).
            old_store = store_for(self.store, old_acct, household["store_account"])
            try:
                old_live = await old_store.get_cart()
                if old_live.lines and cart_hash(old_live, store=self.store.store_id) == old_hash:
                    await old_store.clear_cart()
            except StoreUnavailable:
                pass
            # 2. Abort Mandate 1 so Approver 1's old card stops working immediately.
            with self.db.tx() as conn:
                if not transition(
                    conn,
                    mandate_id,
                    State.PARENT_CONFIRMED,
                    State.ABORTED,
                    event="reassigned",
                    data={"by": by, "to_approver": backup["member_id"]},
                    set_fields={"reason": "switched to backup approver"},
                    now=self._now(),
                ):
                    return self._lost(mandate_id)
                gdb.enqueue_to(
                    conn,
                    current["member_id"],
                    "switched_away",
                    {"asker_label": asker_label(conn, by), "backup_label": backup["label"]},
                )
            # 3. Re-search every item fresh (Rule 5).
            for item in request_items:
                try:
                    found, _ = await self.gate._find_again(household, item)
                except StoreUnavailable:
                    found = None
                if found is None:
                    with self.db.tx() as conn:
                        gdb.enqueue_to(conn, by, "order_failed", {"code": "not_available"})
                    return "not_available"
            # 4. Create Mandate 2 on Approver 2's store account.
            now2 = self._now()
            try:
                with self.db.tx() as conn:
                    new_id = gdb.create_mandate(
                        conn,
                        household_id=household["id"],
                        asker_id=by,
                        request_json=row["request_json"],
                        ttl=timedelta(minutes=self.gate.policy.mandate_ttl_minutes),
                        now=now2,
                        approver_id=backup["member_id"],
                        store_account=new_acct,
                    )
            except gdb.OrderAlreadyOpen:
                with self.db.tx() as conn:
                    gdb.enqueue_to(conn, by, "order_failed", {"code": "not_available"})
                return "order_already_open"
            # 5. Check Approver 2's cart (Rule 7).
            new_store = store_for(self.store, new_acct, household["store_account"])
            try:
                live2 = await new_store.get_cart()
                if not self.gate._is_ours(new_acct, live2):
                    self.gate._ask_kid(household, by, new_id, live2)
                    return "waiting_for_kid"
                await new_store.update_cart(
                    household["address_id"],
                    [(i["sku_id"], i["spin_id"], i["qty"]) for i in request_items],
                )
                cart2 = await new_store.get_cart()
                problem = compare_cart(request_items, cart2, household)
                if problem:
                    raise GateError("not_available", problem)
                with self.db.tx() as conn:
                    new_row = gdb.get_mandate(conn, new_id)
                self.gate._prepare(new_row, household, request_items, cart2)
            except (GateError, StoreUnavailable) as exc:
                code = exc.code if isinstance(exc, GateError) else "store_error"
                self.gate._abort(new_id, code, str(exc), notify=(Role.PARENT,))
                return code
            # 6. If total is within the already-confirmed ceiling, auto-confirm onto Approver 2.
            if cart2.total_paise <= old_max:
                with self.db.tx() as conn:
                    m2 = gdb.get_mandate(conn, new_id)
                    card2 = _card(m2)
                    kid_card2 = {
                        **card2,
                        "asker_label": asker_label(conn, by),
                        "waiting": gdb.held_count(conn, new_acct),
                        "buttons": self._card_buttons(),
                    }
                    transition(
                        conn,
                        new_id,
                        State.PREPARED,
                        State.PARENT_CONFIRMED,
                        event="parent_confirmed",
                        data={"by": by, "switched_from": mandate_id},
                        outbox=[
                            OutboxMsg(Role.KID, "kid_card", kid_card2),
                            OutboxMsg(
                                Role.PARENT,
                                "switched_to_backup",
                                {
                                    "mandate_id": new_id,
                                    "backup_label": backup["label"],
                                    "buttons": [
                                        Action.CHANGE.value,
                                        Action.URGENT.value,
                                        Action.STOP.value,
                                    ],
                                },
                            ),
                        ],
                        now=self._now(),
                    )
            return "switched"

    # ----- opt-in Emergency COD (Phase 4) ------------------------------------------------

    def _confirmed_at(self, conn: sqlite3.Connection, mandate_id: str) -> datetime | None:
        ev = conn.execute(
            "SELECT ts FROM audit_log WHERE mandate_id = ? AND event = 'parent_confirmed' "
            "ORDER BY seq DESC LIMIT 1",
            (mandate_id,),
        ).fetchone()
        return datetime.fromisoformat(ev["ts"]) if ev else None

    def _cod_unlocked(self, conn: sqlite3.Connection, row: sqlite3.Row) -> bool:
        """Cash on delivery only when every approver had the chance (PRD v1.5 s. 9E): with a
        backup, this order must be the one the asker sent to the backup; with one approver,
        the asker must have tapped Urgent on it."""
        switched = (
            conn.execute(
                "SELECT 1 FROM audit_log WHERE mandate_id = ? AND event = 'parent_confirmed' "
                "AND json_extract(data_json, '$.switched_from') IS NOT NULL",
                (row["id"],),
            ).fetchone()
            is not None
        )
        if len(gdb.approvers_of(conn, row["household_id"])) >= 2:
            return switched
        return switched or gdb.has_event(conn, row["id"], "marked_urgent")

    def sweep_emergency_cod(self) -> list[str]:
        """Offer opt-in Emergency COD to askers whose small order waited past the timeout."""
        policy = self.gate.policy
        now = self._now()
        day = now.astimezone(IST).strftime("%Y-%m-%d")
        wait = timedelta(minutes=policy.emergency_cod_after_minutes)
        rows = (
            self.db.conn()
            .execute(
                "SELECT id FROM mandates WHERE state = ? AND expires_at > ? ORDER BY created_at",
                (State.PARENT_CONFIRMED.value, gdb.iso(now)),
            )
            .fetchall()
        )
        offered: list[str] = []
        for entry in rows:
            mid = entry["id"]
            try:
                with self.db.tx() as conn:
                    row = gdb.get_mandate(conn, mid)
                    if row is None:
                        continue
                    cod_cap = self.gate.limits(conn, row["household_id"]).cod
                    if (
                        cod_cap <= 0
                        or row["state"] != State.PARENT_CONFIRMED.value
                        or gdb.is_self_order(conn, mid)
                        or not self._cod_unlocked(conn, row)
                        or row["max_total_paise"] > cod_cap
                        or gdb.has_event(conn, mid, "emergency_cod_offered")
                        or gdb.cod_count_today(conn, row["household_id"], day)
                        >= policy.emergency_cod_daily_limit
                    ):
                        continue
                    confirmed = self._confirmed_at(conn, mid)
                    if confirmed is None or confirmed + wait > now:
                        continue
                    gdb.enqueue_to(
                        conn,
                        row["asker_id"],
                        "emergency_cod_offer",
                        {
                            "mandate_id": mid,
                            "total_paise": row["total_paise"],
                            "cap_paise": cod_cap,
                        },
                    )
                    append_audit(conn, row["household_id"], mid, "emergency_cod_offered", {}, now)
                    offered.append(mid)
            except Exception as exc:
                log.error("emergency COD sweep failed: %s", type(exc).__name__)
        return offered

    async def _emergency_cod(self, mandate_id: str, by: str) -> str:
        """Opt-in low-cap Cash on Delivery when all approvers time out. Full Rule 8 + Rule 9."""
        policy = self.gate.policy
        row0 = self._row(mandate_id)
        with self.db.tx() as conn:
            cod_cap = self.gate.limits(conn, row0["household_id"]).cod
        if cod_cap <= 0:
            return "not_current"
        async with self.gate.account_lock(row0["store_account"]):
            now = self._now()
            day = now.astimezone(IST).strftime("%Y-%m-%d")
            wait = timedelta(minutes=policy.emergency_cod_after_minutes)
            with self.db.tx() as conn:
                row = gdb.get_mandate(conn, mandate_id)
                if (
                    row is None
                    or row["asker_id"] != by
                    or row["state"] != State.PARENT_CONFIRMED.value
                ):
                    return "not_current"
                if gdb.expire_one(conn, row, now):
                    return "expired"
                if not self._cod_unlocked(conn, row):
                    return "not_current"
                if row["max_total_paise"] > cod_cap:
                    return "over_cap"
                if (
                    gdb.cod_count_today(conn, row["household_id"], day)
                    >= policy.emergency_cod_daily_limit
                ):
                    return "not_current"
                confirmed = self._confirmed_at(conn, mandate_id)
                if confirmed is None or confirmed + wait > now:
                    return "not_current"
                if not transition(
                    conn,
                    mandate_id,
                    State.PARENT_CONFIRMED,
                    State.APPROVED,
                    event="emergency_cod_approved",
                    data={"by": by, "max_total_paise": row["max_total_paise"]},
                    set_fields={"approval_sig": sign_approval(self._key, _approval(row, by))},
                    now=now,
                ):
                    return "not_current"
            # Full Rule 8 checks on live cart before checkout_cod.
            store = self._store_for_row(row0)
            try:
                approved = self._approved_cart(self._row(mandate_id))
                live = await store.get_cart()
                seen = {"total_paise": live.total_paise, "max_total_paise": row0["max_total_paise"]}
                if (
                    not live.lines
                    or cart_hash(live, store=self.store.store_id) != row0["cart_hash"]
                ):
                    raise _Blocked("cart_changed", seen)
                if not 0 < live.total_paise <= min(row0["max_total_paise"], cod_cap):
                    raise _Blocked("over_ceiling", seen)
                if not live.all_in_stock:
                    raise _Blocked("out_of_stock", seen)
                if not live.serviceable:
                    raise _Blocked("not_serviceable", seen)
                known = frozenset(o.order_id for o in await store.get_orders())
                with self.db.tx() as conn:
                    moved = transition(
                        conn,
                        mandate_id,
                        State.APPROVED,
                        State.COMMITTING,
                        event="committing",
                        data={"known_order_ids": sorted(known), "payment_method": CASH},
                        now=self._now(),
                    )
                if not moved:
                    return self._lost(mandate_id)
            except _Blocked as exc:
                return self._block(mandate_id, exc.reason, exc.data)
            except StoreUnavailable as exc:
                return self._block(mandate_id, "store_error", {"detail": str(exc)})
            # Single checkout_cod call + Rule 9 read-back.
            try:
                placed = await store.checkout_cod(approved.address_id)
                orders = await store.get_orders()
            except StoreUnavailable as exc:
                return self._review(
                    mandate_id, State.COMMITTING, "checkout_unclear", None, {"detail": str(exc)}
                )
            new = [o for o in orders if o.order_id not in known]
            if (
                len(new) != 1
                or new[0].order_id != placed.order_id
                or new[0].payment_method != CASH
                or new[0].status != "CONFIRMED"
                or new[0].total_paise > min(row0["max_total_paise"], cod_cap)
            ):
                return self._review(mandate_id, State.COMMITTING, "order_count", placed.order_id)
            with self.db.tx() as conn:
                row = gdb.get_mandate(conn, mandate_id)
                asker = gdb.get_member(conn, by)
                receipt = {
                    **_card(row),
                    "order_id": placed.order_id,
                    "total_paise": placed.total_paise,
                }
                del receipt["fees_paise"]
                moved = transition(
                    conn,
                    mandate_id,
                    State.COMMITTING,
                    State.PAID,
                    event="paid_cod",
                    data={
                        "order_id": placed.order_id,
                        "total_paise": placed.total_paise,
                        "day": day,
                    },
                    set_fields={"order_id": placed.order_id},
                    outbox=[OutboxMsg(Role.PARENT, "receipt_cod", receipt)],
                    now=self._now(),
                )
                if moved:
                    for app_row in gdb.approvers_of(conn, row["household_id"]):
                        gdb.enqueue_to(
                            conn,
                            app_row["member_id"],
                            "approver_cod_alert",
                            {
                                "mandate_id": mandate_id,
                                "asker_label": asker["label"] if asker else "Asker",
                                "order_id": placed.order_id,
                                "total_paise": placed.total_paise,
                            },
                        )
            return "paid_cod" if moved else self._lost(mandate_id)

    async def _change(self, mandate_id: str, by: str) -> str:
        """Change (PRD v1.5 s. 9E): the asker's own confirmed order goes back to PREPARED before
        the approver acts, in one transaction. The approver's card stops working (Approve needs
        PARENT_CONFIRMED) and they are told. The asker gets the read-back again: Confirm, Add
        item, Stop, and speech changes it as before Confirm. Nothing in the store changes."""
        now = self._now()
        with self.db.tx() as conn:
            row = gdb.get_mandate(conn, mandate_id)
            if row["asker_id"] != by or row["state"] != State.PARENT_CONFIRMED.value:
                return "not_current"
            if gdb.is_self_order(conn, mandate_id):
                return "not_current"
            if gdb.expire_one(conn, row, now):
                return "expired"
            # An Add item window left open from before Confirm would make the next message
            # "only what to add", so "remove the chips" could not work. Change closes it.
            for prompt in conn.execute(
                "SELECT prompt_id FROM prompts WHERE member_id = ? AND kind = ? "
                "AND used_at IS NULL",
                (by, PromptKind.ADD.value),
            ).fetchall():
                gdb.close_prompt(conn, prompt["prompt_id"], now)
            readback = {
                **_card(row),
                "changing": True,
                "asker_label": asker_label(conn, row["asker_id"]),
                "approver_label": approver_label(conn, row["household_id"]),
            }
            if not transition(
                conn,
                mandate_id,
                State.PARENT_CONFIRMED,
                State.PREPARED,
                event="asker_changing",
                data={"by": by},
                outbox=[
                    OutboxMsg(
                        Role.KID,
                        "asker_changing",
                        {"asker_label": asker_label(conn, row["asker_id"])},
                    ),
                    OutboxMsg(Role.PARENT, "readback", readback),
                ],
                now=now,
            ):
                return "not_current"
        return "changing"

    async def _add_more(self, mandate_id: str, by: str) -> str:
        """Add item: only on this asker's own PREPARED mandate, before Confirm. Opens the add
        window and says so, in one transaction. A second tap makes a newer window (the older
        one is then not current). The tap adds nothing: the items come in the next message."""
        now = self._now()
        with self.db.tx() as conn:
            row = gdb.get_mandate(conn, mandate_id)
            if row["asker_id"] != by or row["state"] != State.PREPARED.value:
                return "not_current"
            if gdb.expire_one(conn, row, now):
                return "expired"
            gdb.create_prompt(conn, by, PromptKind.ADD, {"add_to": mandate_id}, now)
            append_audit(
                conn, row["household_id"], mandate_id, "add_window_opened", {"by": by}, now
            )
            gdb.enqueue_to(conn, by, "add_items", {})
        return "add_open"

    def _one_tap(self, conn: sqlite3.Connection, row: sqlite3.Row, by: str) -> bool:
        """True if this PREPARED mandate is a self-order and `by` is its asker, the approver."""
        return (
            row["state"] == State.PREPARED.value
            and row["asker_id"] == by
            and gdb.is_self_order(conn, row["id"])
        )

    def _confirm_own(
        self, conn: sqlite3.Connection, row: sqlite3.Row, by: str, now: datetime
    ) -> sqlite3.Row | None:
        """One tap: PREPARED to PARENT_CONFIRMED for the approver's own order. Item memory is
        saved at delivery (arrival.py). Runs inside the caller's transaction. The new row, or None
        if it lost."""
        if not transition(
            conn,
            row["id"],
            State.PREPARED,
            State.PARENT_CONFIRMED,
            event="parent_confirmed",
            data={"by": by, "one_tap": True},
            now=now,
        ):
            return None
        return gdb.get_mandate(conn, row["id"])

    async def _reject(self, mandate_id: str, by: str) -> str:
        with self.db.tx() as conn:
            row = gdb.get_mandate(conn, mandate_id)
            who = {"approver_label": approver_label(conn, row["household_id"])}
            own = self._one_tap(conn, row, by)
        if own:  # the approver's own list: nothing was confirmed, so it ends ABORTED
            return self._move(
                mandate_id,
                State.PREPARED,
                State.ABORTED,
                "rejected",
                "rejected",
                data={"by": by, "one_tap": True},
                reason="rejected by approver",
            )
        return self._move(
            mandate_id,
            State.PARENT_CONFIRMED,
            State.REJECTED,
            "rejected",
            "rejected",
            data={"by": by},
            tell={Role.PARENT: ("rejected", who)},
            reason="rejected by approver",
        )

    async def _not_now(self, mandate_id: str, by: str) -> str:
        """The approver keeps their cart. Releases pause in the same step (one Replace prompt
        per pause). The held askers hear nothing new; their orders expire as usual."""
        now = self._now()
        with self.db.tx() as conn:
            moved = transition(
                conn,
                mandate_id,
                State.WAITING_FOR_CART,
                State.ABORTED,
                event="not_now",
                data={"by": by},
                set_fields={"reason": "approver kept their cart"},
                outbox=[OutboxMsg(Role.PARENT, "order_failed", {"code": "not_now"})],
                now=now,
            )
            if moved:
                row = gdb.get_mandate(conn, mandate_id)
                gdb.pause_releases(conn, row["household_id"], row["store_account"], now)
        return "not_now" if moved else self._lost(mandate_id)

    async def _replace(self, mandate_id: str, by: str) -> str:
        with self.db.tx() as conn:
            row = gdb.get_mandate(conn, mandate_id)
            if row["state"] != State.WAITING_FOR_CART.value:
                return "not_current"
            if gdb.expire_one(conn, row, self._now()):
                return "expired"
        return (await self.gate.fill_cart(mandate_id))["status"]

    async def _reviewed(self, mandate_id: str, by: str) -> str:
        with self.db.tx() as conn:
            done = gdb.mark_reviewed(conn, mandate_id, self._now())
            if done:  # say so: without a reply the approver taps again and sees "no longer active"
                gdb.enqueue_to(conn, by, "reviewed_ok", {"mandate_id": mandate_id})
        return "reviewed" if done else "not_current"

    # ----- Open in store (N8, PRD v1.4.2 s. 5) ------------------------------------------
    # Ordr never places this order: nothing here calls checkout, and caps and the ceiling do
    # not apply. Store calls run under the account lock, outside any transaction.

    async def _open_in_store(self, mandate_id: str, by: str) -> str:
        """The approver wants to finish in the store app. Live cart is the confirmed list:
        handed off now. Otherwise warn with Fill cart / Cancel and write nothing to the cart."""
        if not self.store_app_url:
            return "not_built"
        async with self.gate.account_lock(self._row(mandate_id)["store_account"]):
            with self.db.tx() as conn:
                row = gdb.get_mandate(conn, mandate_id)
                own = self._one_tap(conn, row, by)
                if row["state"] != State.PARENT_CONFIRMED.value and not own:
                    return "not_current"
                if gdb.expire_one(conn, row, self._now()):
                    return "expired"
                if own:  # one tap: confirmed by the approver's own press, then the handoff
                    row = self._confirm_own(conn, row, by, self._now())
                    if row is None:
                        return "not_current"
            try:
                live = await self.store.get_cart()
            except StoreUnavailable:
                with self.db.tx() as conn:
                    enqueue(
                        conn,
                        row["household_id"],
                        OutboxMsg(Role.KID, "handoff_failed", {"mandate_id": mandate_id}),
                    )
                return "store_error"
            if live.lines and cart_hash(live, store=self.store.store_id) == row["cart_hash"]:
                return self._hand_off(row, State.PARENT_CONFIRMED, live, by, filled=False)
            return self._move(
                mandate_id,
                State.PARENT_CONFIRMED,
                State.HANDOFF_WARNED,
                "handoff_warned",
                "handoff_warned",
                data={
                    "by": by,
                    "live_items": [[ln.sku_id, ln.spin_id, ln.qty] for ln in live.lines],
                },
                tell={Role.KID: ("handoff_warn", {})},
            )

    async def _fill_for_handoff(self, mandate_id: str, by: str) -> str:
        """The approver's Fill cart tap: the confirmed list replaces the whole store cart, then
        it is read back. Handed off either way; "ready" only if it is exactly that list."""
        if not self.store_app_url:
            return "not_built"
        async with self.gate.account_lock(self._row(mandate_id)["store_account"]):
            with self.db.tx() as conn:
                row = gdb.get_mandate(conn, mandate_id)
                if row["state"] != State.HANDOFF_WARNED.value:
                    return "not_current"
                if gdb.expire_one(conn, row, self._now()):
                    return "expired"
                household = gdb.get_household(conn, row["household_id"])
            items = [tuple(i) for i in json.loads(row["cart_json"])["items"]]
            try:
                await self.store.update_cart(household["address_id"], items)
                live = await self.store.get_cart()
            except StoreUnavailable as exc:
                # The cart may be half written. Back to the card: Approve re-reads it and
                # refuses anything but the approved cart, with zero checkout calls.
                return self._move(
                    mandate_id,
                    State.HANDOFF_WARNED,
                    State.PARENT_CONFIRMED,
                    "handoff_fill_failed",
                    "store_error",
                    data={"by": by, "detail": str(exc)},
                    tell={Role.KID: ("handoff_failed", {})},
                )
            return self._hand_off(row, State.HANDOFF_WARNED, live, by, filled=True)

    async def _cancel_fill(self, mandate_id: str, by: str) -> str:
        """Cancel on the warning: the cart is untouched and the card works again."""
        return self._move(
            mandate_id,
            State.HANDOFF_WARNED,
            State.PARENT_CONFIRMED,
            "handoff_cancelled",
            "handoff_cancelled",
            data={"by": by},
            tell={Role.KID: ("handoff_cancelled", {})},
        )

    def _hand_off(self, row: sqlite3.Row, old: State, live: Cart, by: str, filled: bool) -> str:
        """To HANDED_OFF, with the link. Releases pause in the same transaction, so the next
        order does not take the cart the approver is checking out."""
        now = self._now()
        with self.db.tx() as conn:
            household = gdb.get_household(conn, row["household_id"])
            approver = gdb.approver_of(conn, row["household_id"])
            confirmed = [
                {"sku_id": sku, "spin_id": spin, "qty": qty}
                for sku, spin, qty in json.loads(row["cart_json"])["items"]
            ]
            problem = compare_cart(confirmed, live, household)
            link = {"url": self.store_app_url}
            to_kid = (
                OutboxMsg(Role.KID, "handoff_ready", link)
                if problem is None
                else OutboxMsg(Role.KID, "handoff_differs", {**link, "why": problem})
            )
            told = [to_kid]
            if approver is not None:
                told.append(
                    OutboxMsg(Role.PARENT, "handed_off", {"approver_label": approver["label"]})
                )
            moved = transition(
                conn,
                row["id"],
                old,
                State.HANDED_OFF,
                event="handed_off",
                data={"by": by, "filled": filled, "ready": problem is None, "why": problem},
                set_fields={"reason": "handed off to the store app"},
                outbox=told,
                now=now,
            )
            if moved:
                gdb.pause_releases(conn, row["household_id"], row["store_account"], now)
        return "handed_off" if moved else self._lost(row["id"])

    # ----- Approve ---------------------------------------------------------------------

    async def _approve(self, mandate_id: str, by: str) -> str:
        async with self.gate.account_lock(self._row(mandate_id)["store_account"]):
            refused = self._sign(mandate_id, by)
            if refused:
                return refused
            try:
                plan = await self._final_checks(mandate_id)
                started = self._start_commit(mandate_id, plan)
            except _Blocked as exc:
                return self._block(mandate_id, exc.reason, exc.data)
            except StoreUnavailable as exc:
                return self._block(mandate_id, "store_error", {"detail": str(exc)})
            except BaseException as exc:
                code = self._block(mandate_id, "internal", {"error": type(exc).__name__})
                if not isinstance(exc, Exception):  # cancelled: zero checkout calls, pass it on
                    raise
                return code
            if not started:
                return self._lost(mandate_id)
            return await self._commit(mandate_id, plan)

    def _sign(self, mandate_id: str, by: str) -> str | None:
        """Not expired, sign, move to APPROVED. One transaction. A code if refused.

        `by` is the approver who pressed. It is bound into the signature with the asker.
        One tap: on the approver's own PREPARED order, the same transaction first moves it to
        PARENT_CONFIRMED, so both moves and both audit rows happen together or not at all.
        """
        now = self._now()
        with self.db.tx() as conn:
            row = gdb.get_mandate(conn, mandate_id)
            own = self._one_tap(conn, row, by)
            if row["state"] != State.PARENT_CONFIRMED.value and not own:
                return "not_current"
            if gdb.expire_one(conn, row, now):
                return "expired"
            if own:
                row = self._confirm_own(conn, row, by, now)
                if row is None:
                    return "not_current"
            transition(
                conn,
                mandate_id,
                State.PARENT_CONFIRMED,
                State.APPROVED,
                event="approved",
                data={
                    "by": by,
                    "cart_hash": row["cart_hash"],
                    "max_total_paise": row["max_total_paise"],
                    "quote": json.loads(row["quote_json"]),
                },
                set_fields={"approval_sig": sign_approval(self._key, _approval(row, by))},
                now=now,
            )
        return None

    def _check_approval(self, conn: sqlite3.Connection, mandate_id: str) -> sqlite3.Row:
        """Approved, and signed over this row's asker and the household's current approver."""
        row = gdb.get_mandate(conn, mandate_id)
        if row is None or row["state"] != State.APPROVED.value:
            raise _Blocked("not_approved")
        approver = gdb.mandate_approver(conn, row)
        if approver is None or not verify_approval(
            self._key, _approval(row, approver["member_id"]), row["approval_sig"]
        ):
            raise _Blocked("bad_signature")
        if not gdb.is_active(gdb.get_member(conn, row["asker_id"])):
            raise _Blocked("asker_removed")
        return row

    def _check_caps(self, conn: sqlite3.Connection, row: sqlite3.Row) -> None:
        policy, ceiling = self.gate.policy, row["max_total_paise"]
        caps = self.gate.limits(conn, row["household_id"])
        if ceiling > caps.per_order:
            raise _Blocked("over_cap", {"cap": "per_order"})
        spent = self.gate.spent_this_month(conn, row, self._now())
        if spent + ceiling > caps.monthly:
            raise _Blocked("over_cap", {"cap": "per_month"})
        if caps.daily and self.gate.spent_today(conn, row, self._now()) + ceiling > caps.daily:
            raise _Blocked("over_cap", {"cap": "per_day"})
        if UPI not in policy.allowed_payment:
            raise _Blocked("payment_not_allowed")

    async def _final_checks(self, mandate_id: str) -> _Plan:
        """PRD section 6, "Final checks". Reads only. Raises _Blocked or StoreUnavailable."""
        with self.db.tx() as conn:
            row = self._check_approval(conn, mandate_id)
        approved = self._approved_cart(row)
        store = self._store_for_row(row)
        live = await store.get_cart()
        seen = {
            "total_paise": live.total_paise,
            "max_total_paise": row["max_total_paise"],
            "live_items": [[ln.sku_id, ln.spin_id, ln.qty] for ln in live.lines],
            "live_fees_paise": live.fees_paise,
        }
        moved = (live.address_id, live.address_text) != (approved.address_id, approved.address_text)
        if live.lines and moved:  # its own words: "cart changed" hid the real reason
            raise _Blocked("address_changed", seen)
        if not live.lines or cart_hash(live, store=self.store.store_id) != row["cart_hash"]:
            raise _Blocked("cart_changed", seen)
        if not 0 < live.total_paise <= row["max_total_paise"]:
            raise _Blocked("over_ceiling", seen)
        if not live.all_in_stock:
            gone = [ln.name for ln in live.lines if not ln.in_stock][:MAX_GONE_NAMES]
            raise _Blocked("out_of_stock", {**seen, "items": gone})
        if not live.serviceable:
            raise _Blocked("not_serviceable", seen)
        with self.db.tx() as conn:
            self._check_caps(conn, row)
        known = frozenset(order.order_id for order in await store.get_orders())
        return _Plan(approved, row["max_total_paise"], known)

    def _approved_cart(self, row: sqlite3.Row) -> Cart:
        """Items and address the kid approved, checked against the signed hash."""
        saved = json.loads(row["cart_json"])
        cart = Cart(
            lines=tuple(CartLine(sku, spin, qty, "", "", 0) for sku, spin, qty in saved["items"]),
            total_paise=row["total_paise"],
            address_id=saved["address_id"],
            address_text=saved["address_text"],
        )
        if cart_hash(cart, store=self.store.store_id) != row["cart_hash"]:
            raise _Blocked("cart_changed", {"detail": "saved cart does not match its hash"})
        return cart

    def _start_commit(self, mandate_id: str, plan: _Plan) -> bool:
        """APPROVED to COMMITTING, the single use. False if anyone moved it first."""
        with self.db.tx() as conn:
            current = gdb.get_mandate(conn, mandate_id)
            if current is None or current["state"] != State.APPROVED.value:
                return False
            self._check_caps(conn, self._check_approval(conn, mandate_id))  # again, last moment
            return transition(
                conn,
                mandate_id,
                State.APPROVED,
                State.COMMITTING,
                event="committing",
                data={"known_order_ids": sorted(plan.known_orders)},
                now=self._now(),
            )

    def _block(self, mandate_id: str, reason: str, data: Mapping[str, Any]) -> str:
        told = {"reason": reason} | {
            k: data[k] for k in ("total_paise", "max_total_paise", "items") if k in data
        }
        return self._move(
            mandate_id,
            State.APPROVED,
            State.BLOCKED,
            "blocked",
            "blocked",
            data={**data, "reason": reason},
            tell={role: ("blocked", told) for role in BOTH},
            reason=reason,
        )

    # ----- checkout and read-back ------------------------------------------------------

    async def _commit(self, mandate_id: str, plan: _Plan) -> str:
        """COMMITTING only. The one and only checkout call. Every bad end is NEEDS_REVIEW."""
        placed: Placed | None = None
        store = self._store_for_row(self._row(mandate_id))
        try:
            try:
                # The card said "Approve duplicate" and the approver tapped it (rule 9).
                duplicate = bool(self._row(mandate_id)["is_duplicate"])
                if duplicate:
                    placed = await store.checkout(plan.cart.address_id, approved_duplicate=True)
                else:
                    placed = await store.checkout(plan.cart.address_id)
            except StoreUnavailable as exc:
                return await self._checkout_unclear(mandate_id, plan, exc)
            with self.db.tx() as conn:
                gdb.record_order(conn, mandate_id, placed.order_id, placed.paas_id, self._now())
            try:
                orders = await store.get_orders()
            except StoreUnavailable as exc:
                return self._review(
                    mandate_id,
                    State.COMMITTING,
                    "readback_failed",
                    placed.order_id,
                    {"detail": str(exc)},
                )
            new = [order for order in orders if order.order_id not in plan.known_orders]
            problem = _readback_problem(plan, placed, new)
            if problem:
                return self._review(
                    mandate_id,
                    State.COMMITTING,
                    problem,
                    placed.order_id,
                    {"new_orders": [_order_log(order) for order in new]},
                )
            return self._placed(mandate_id, placed)
        except BaseException as exc:
            code = self._review(
                mandate_id,
                State.COMMITTING,
                "internal",
                placed.order_id if placed else None,
                {"error": type(exc).__name__},
            )
            if not isinstance(exc, Exception):
                raise
            return code

    async def _checkout_unclear(self, mandate_id: str, plan: _Plan, exc: StoreUnavailable) -> str:
        """Checkout did not clearly place the order. Read what is known, never call again."""
        data: dict[str, Any] = {"detail": str(exc)}
        order_id = None
        try:
            orders = await self.store.get_orders()
        except StoreUnavailable as read_error:
            data["read_error"] = str(read_error)
        else:
            new = [order for order in orders if order.order_id not in plan.known_orders]
            data["new_orders"] = [_order_log(order) for order in new]
            if len(new) == 1:
                order_id = new[0].order_id
        reason = "duplicate_order" if exc.duplicate else "checkout_unclear"
        return self._review(mandate_id, State.COMMITTING, reason, order_id, data)

    def _placed(self, mandate_id: str, placed: Placed) -> str:
        """The order is exactly what was approved. Payment is asked for only if nobody stopped."""
        now = self._now()
        with self.db.tx() as conn:
            row = gdb.get_mandate(conn, mandate_id)
            stopped = row["stop_requested_at"] is not None
            if stopped:
                moved = transition(
                    conn,
                    mandate_id,
                    State.COMMITTING,
                    State.NEEDS_REVIEW,
                    event="needs_review",
                    data={"reason": "stopped_during_checkout", "order_id": placed.order_id},
                    set_fields={
                        "reason": "stopped_during_checkout",
                        "order_id": placed.order_id,
                        "paas_id": placed.paas_id,
                    },
                    now=now,
                    review_url=self._order_url(placed.order_id),
                )
            else:
                card = _card(row)
                payment = {
                    **card,
                    "approved_total_paise": card["total_paise"],  # the payment says if it moved
                    "order_id": placed.order_id,
                    "total_paise": placed.total_paise,
                    "buttons": [Action.PAY.value, Action.DONT_PAY.value],
                }
                if (pay_url := self._pay_url(placed.paas_id)) is not None:
                    # Pay is the store's page, a link: never a press. Don't pay stays a press.
                    payment["pay_url"] = pay_url
                    payment["buttons"] = [Action.DONT_PAY.value]
                del payment["fees_paise"]  # quoted fees; the order may have a small new one
                moved = transition(
                    conn,
                    mandate_id,
                    State.COMMITTING,
                    State.PLACED_PENDING_PAYMENT,
                    event="placed",
                    data={"order_id": placed.order_id, "total_paise": placed.total_paise},
                    set_fields={
                        "order_id": placed.order_id,
                        "paas_id": placed.paas_id,
                        "pay_by": gdb.iso(now + PAYMENT_WINDOW),
                    },
                    outbox=[OutboxMsg(Role.KID, "payment", payment)],
                    now=now,
                )
        if not moved:
            return self._lost(mandate_id)
        return "needs_review" if stopped else "placed"

    def _review(
        self,
        mandate_id: str,
        old: State,
        reason: str,
        order_id: str | None = None,
        data: Mapping[str, Any] | None = None,
    ) -> str:
        """To NEEDS_REVIEW. `transition` tells both people."""
        fields = {"reason": reason} | ({"order_id": order_id} if order_id else {})
        with self.db.tx() as conn:
            moved = transition(
                conn,
                mandate_id,
                old,
                State.NEEDS_REVIEW,
                event="needs_review",
                data={**(data or {}), **fields},
                set_fields=fields,
                now=self._now(),
                review_url=self._order_url(order_id or self._row(mandate_id)["order_id"]),
            )
        return "needs_review" if moved else self._lost(mandate_id)

    def _order_url(self, order_id: Any) -> str:
        """The store app's page for this order, from STORE_APP_URL's site, or "" (PRD v1.5
        s. 9E: the approver can cancel or check it there). Built by code, never the store's."""
        base = self.store_app_url
        if not base or not isinstance(order_id, str) or not order_id:
            return ""
        parts = urlsplit(base)
        url = f"{parts.scheme}://{parts.netloc}/orders/{quote(order_id, safe='')}"
        return url if store_url_problem(url) is None else ""

    # ----- Stop ------------------------------------------------------------------------

    async def _stop(self, mandate_id: str, by: str) -> str:
        """Never waits for the account lock. Reads and moves in one transaction. On a self-order
        Stop counts only while it is held: after that the approver's card has Reject."""
        with self.db.tx() as conn:
            row = gdb.get_mandate(conn, mandate_id)
            if gdb.is_self_order(conn, mandate_id) and row["state"] != State.HELD.value:
                return "not_current"
            code = self._stop_in_tx(conn, row, by, self._now(), "stopped by asker")
        if code != "close_unpaid":
            return code
        code = await self._close_unpaid(mandate_id, "stopped_before_payment")
        return "stopped" if code == "unpaid" else code

    def _stop_in_tx(
        self, conn: sqlite3.Connection, row: sqlite3.Row, by: str, now: datetime, reason: str
    ) -> str:
        """The part of Stop that is one transaction. "close_unpaid": the order is placed and
        unpaid, and the caller closes it at the store after the commit."""
        mandate_id = row["id"]
        state = State(row["state"])
        if state is State.COMMITTING:
            gdb.request_stop(conn, mandate_id, now)
            return "stop_requested"
        if state is not State.PLACED_PENDING_PAYMENT:
            if State.ABORTED not in TRANSITIONS.get(state, frozenset()):
                return "not_current"
            outbox = [OutboxMsg(Role.PARENT, "stopped", {})]
            if state not in (State.HELD, State.WAITING_FOR_CART, State.PREPARED):  # has a card
                who = {"asker_label": asker_label(conn, row["asker_id"])}
                outbox.append(OutboxMsg(Role.KID, "stopped", who))
            transition(
                conn,
                mandate_id,
                state,
                State.ABORTED,
                event="stopped",
                data={"by": by},
                set_fields={"reason": reason},
                outbox=outbox,
                now=now,
            )
            return "stopped"
        if gdb.request_stop(conn, mandate_id, now):
            body = {
                "mandate_id": mandate_id,
                "order_id": row["order_id"],
                "do_not_pay": True,
                "asker_label": asker_label(conn, row["asker_id"]),
            }
            enqueue(conn, row["household_id"], OutboxMsg(Role.KID, "stopped", body))
        return "close_unpaid"

    # ----- payment ---------------------------------------------------------------------

    def _pay_url(self, paas_id: str) -> str | None:
        """The store's payment page for this payment, or None for the in-chat PIN (no https
        STORE_APP_URL, or a link too long for the message). Same answer every time for a
        paasId, so the payment message, Pay and the receipt agree."""
        if not self.pay_base or not PAY_LINK_ID.fullmatch(paas_id or ""):
            return None
        url = f"{self.pay_base}/pay/{paas_id}"
        return url if len(url) <= MAX_PAY_URL else None

    async def _pay(self, mandate_id: str, by: str) -> str:
        """The in-chat simulated PIN. With the payment page there is no Pay press: the page pays
        at the store and the sweep reads the result, so a Pay press does nothing."""
        if self._pay_url(self._row(mandate_id)["paas_id"]) is not None:
            return "not_current"
        async with self.gate.account_lock(self._row(mandate_id)["store_account"]):
            with self.db.tx() as conn:
                row = gdb.get_mandate(conn, mandate_id)
                if row["state"] != State.PLACED_PENDING_PAYMENT.value or row["stop_requested_at"]:
                    return "not_current"
                append_audit(
                    conn, row["household_id"], mandate_id, "pay_tapped", {"by": by}, self._now()
                )
            try:
                try:
                    await self.upi.pay(row["paas_id"])
                except UpiUnclear as exc:
                    log.warning("simulated UPI unclear: %s", exc)  # the store decides
                status = await self._payment_status(row)
                if status.success:
                    return await self._complete(row, status)
                if status.failed:
                    return self._unpaid(mandate_id, "payment failed", "payment_failed")
                return self._review(mandate_id, State.PLACED_PENDING_PAYMENT, "payment_unclear")
            except BaseException as exc:
                return self._payment_error(mandate_id, exc)

    async def _dont_pay(self, mandate_id: str, by: str) -> str:
        async with self.gate.account_lock(self._row(mandate_id)["store_account"]):
            if self._row(mandate_id)["state"] != State.PLACED_PENDING_PAYMENT.value:
                return "not_current"
            return await self._close_unpaid(mandate_id, "kid_did_not_pay")

    async def _close_unpaid(self, mandate_id: str, reason: str) -> str:
        """UNPAID only if the store says the order failed, else NEEDS_REVIEW."""
        try:
            status = await self._payment_status(self._row(mandate_id))
            if status.failed:
                return self._unpaid(mandate_id, reason, "unpaid")
            return self._review(
                mandate_id,
                State.PLACED_PENDING_PAYMENT,
                reason,
                None,
                {"payment_status": status.status, "order_status": status.order_status},
            )
        except BaseException as exc:
            return self._payment_error(mandate_id, exc)

    def _payment_error(self, mandate_id: str, exc: BaseException) -> str:
        """Call from an except block. NEEDS_REVIEW, then a cancellation is passed on."""
        reason = "store_error" if isinstance(exc, StoreUnavailable) else "internal"
        data = {"error": type(exc).__name__}
        code = self._review(mandate_id, State.PLACED_PENDING_PAYMENT, reason, None, data)
        if not isinstance(exc, Exception):
            raise exc
        return code

    async def _payment_status(self, row: sqlite3.Row) -> PaymentStatus:
        return await self.store.check_payment_status(row["order_id"], row["paas_id"])

    def _unpaid(self, mandate_id: str, reason: str, code: str) -> str:
        order_id = self._row(mandate_id)["order_id"]
        return self._move(
            mandate_id,
            State.PLACED_PENDING_PAYMENT,
            State.UNPAID,
            "unpaid",
            code,
            data={"order_id": order_id, "reason": reason},
            tell={role: ("unpaid", {"order_id": order_id}) for role in BOTH},
            reason=reason,
        )

    async def _complete(self, row: sqlite3.Row, status: PaymentStatus) -> str:
        """The store says paid. Confirm, read the order once more, then PAID and receipts."""
        mandate_id = row["id"]
        if self._row(mandate_id)["state"] != State.PLACED_PENDING_PAYMENT.value:
            # A late Stop won while the PIN was being entered.
            with self.db.tx() as conn:
                append_audit(
                    conn,
                    row["household_id"],
                    mandate_id,
                    "paid_after_stop",
                    {"order_id": row["order_id"]},
                    self._now(),
                )
            return self._lost(mandate_id)
        await self.store.confirm_order(row["order_id"], row["paas_id"])
        store = self._store_for_row(row)
        found = [o for o in await store.get_orders() if o.order_id == row["order_id"]]
        problem = "order_count"
        if len(found) == 1:
            problem = _order_problem(
                self._approved_cart(row),
                row["max_total_paise"],
                found[0],
                status="CONFIRMED",
                payment_status="SUCCESS",
                total_paise=status.total_paise,
            )
        if problem:
            return self._review(
                mandate_id,
                State.PLACED_PENDING_PAYMENT,
                problem,
                None,
                {"orders": [_order_log(order) for order in found]},
            )
        receipt = {
            **_card(row),
            "order_id": row["order_id"],
            "total_paise": status.total_paise,
        }
        if self._pay_url(row["paas_id"]) is not None:
            receipt["page"] = True  # paid on the store's page, not the in-chat PIN
        del receipt["fees_paise"]
        return self._move(
            mandate_id,
            State.PLACED_PENDING_PAYMENT,
            State.PAID,
            "paid",
            "paid",
            data={"order_id": row["order_id"], "total_paise": status.total_paise},
            tell={role: ("receipt", receipt) for role in BOTH},
        )

    async def sweep_payments(self) -> list[str]:
        """Close payments past their window, and complete payments the store says succeeded
        (the payment page pays at the store, PRD v1.5 s. 9B). Run often, and before every
        prepare_order. Returns the mandates that were past their window."""
        now = gdb.iso(self._now())
        rows = (
            self.db.conn()
            .execute(
                "SELECT id, store_account, pay_by FROM mandates "
                "WHERE state = 'PLACED_PENDING_PAYMENT' ORDER BY created_at"
            )
            .fetchall()
        )
        due = [entry["id"] for entry in rows if entry["pay_by"] is None or entry["pay_by"] <= now]
        for entry in rows:
            async with self.gate.account_lock(entry["store_account"]):
                if entry["id"] in due:
                    await self._sweep_one(entry["id"])
                else:
                    await self._poll_one(entry["id"])
        return due

    async def _poll_one(self, mandate_id: str) -> None:
        """Before the window ends: PAID only on the store's terminal success. Pending, failed or
        a store that does not answer changes nothing here; the window's end decides those."""
        row = self._row(mandate_id)
        if row["state"] != State.PLACED_PENDING_PAYMENT.value or row["stop_requested_at"]:
            return
        try:
            status = await self._payment_status(row)
        except StoreUnavailable as exc:
            log.warning("payment poll: store did not answer: %s", type(exc).__name__)
            return
        if not status.success:
            return
        try:
            await self._complete(row, status)
        except BaseException as exc:
            self._payment_error(mandate_id, exc)

    # ----- approver reminder (PRD v1.5 s. 8) -------------------------------------------

    def sweep_reminders(self) -> list[str]:
        """One reminder per card the approver has left `approver_reminder_minutes`: the same
        card again, headed "Reminder", with the same Approve / Reject (same mandate_id, so only
        one press can count), and "Still waiting for {approver}" to the asker.

        Never a second reminder (`gdb.mark_reminded`), never a state change, never an approval.
        Each mandate in its own transaction, so one failure does not stop the rest."""
        now = self._now()
        # Every card past the shortest allowed delay, then each against its household's own.
        conn = self.db.conn()
        shortest = min(self.gate.policy.approver_reminder_minutes, LIMIT_RANGE["reminder"][0])
        due = gdb.reminders_due(conn, now, timedelta(minutes=shortest))
        sent: list[str] = []
        for entry in due:
            try:
                own = self.gate.limits(conn, entry["household_id"]).reminder
                if not gdb.reminder_due(conn, entry["id"], now, timedelta(minutes=own)):
                    continue
                if self._remind(entry["id"], now):
                    sent.append(entry["id"])
            except Exception as exc:  # no details: they could hold a label
                log.error("reminder failed: %s", type(exc).__name__)
        return sent

    def _remind(self, mandate_id: str, now: datetime) -> bool:
        with self.db.tx() as conn:
            row = gdb.get_mandate(conn, mandate_id)
            if (
                row["state"] != State.PARENT_CONFIRMED.value
                or row["stop_requested_at"] is not None
                or row["expires_at"] <= gdb.iso(now)
            ):
                return False
            approver = gdb.mandate_approver(conn, row)
            if approver is None or not gdb.mark_reminded(conn, mandate_id, now):
                return False
            backup = gdb.backup_approver_of(conn, row["household_id"], approver["member_id"])
            card = {
                **_card(row),
                "mandate_id": mandate_id,
                "asker_label": asker_label(conn, row["asker_id"]),
                "buttons": self._card_buttons(),
                "reminder": True,
            }
            gdb.enqueue_to(conn, approver["member_id"], "kid_card", card)
            still_body: dict[str, Any] = {
                "mandate_id": mandate_id,
                "approver_label": approver["label"],
            }
            if backup is not None:
                still_body["has_backup"] = True
                still_body["backup_label"] = backup["label"]
            enqueue(conn, row["household_id"], OutboxMsg(Role.PARENT, "still_waiting", still_body))
            append_audit(conn, row["household_id"], mandate_id, "approver_reminded", {}, now)
        return True

    # ----- delivery tracking (PRD v1.5 s. 9C) ------------------------------------------

    async def where_is(self, number: str) -> dict[str, Any]:
        """ "Where is my order" from an asker. The bot calls this for the fixed words, never
        the model. The answer goes to the outbox: the stage of this asker's latest order paid
        within TRACK_WINDOW, read from the store now, or "no order on the way". Read only."""
        try:
            member = gdb.member_for_number(self.db.conn(), number)
            if not gdb.is_active(member) or member["role"] != Role.PARENT.value:
                return _result("not_found")
            me = member["member_id"]
            now = self._now()
            paid_rows = gdb.recent_paid(self.db.conn(), me, now, TRACK_WINDOW)
            row = paid_rows[0] if paid_rows else None
            sends: list[tuple[str, dict[str, Any]]] = []
            code = "none"
            if len(paid_rows) == 1:
                try:
                    delivery = await self._delivery(paid_rows[0])
                    sends.append(("delivery_status", _track_body(paid_rows[0], delivery)))
                    code = "status"
                except StoreUnavailable as exc:
                    log.warning("delivery status unclear: %s", exc)
                    sends.append(("track_fallback", _track_fallback_body(row, now)))
                    code = "unknown"
            elif paid_rows:
                resolved: list[tuple[sqlite3.Row, Delivery]] = []
                for paid_row in paid_rows:
                    try:
                        resolved.append((paid_row, await self._delivery(paid_row)))
                    except StoreUnavailable as exc:
                        log.warning("delivery status unclear: %s", exc)
                if not resolved:
                    sends.append(("track_unknown", {}))
                    code = "unknown"
                else:
                    in_flight = [(r, d) for r, d in resolved if d.stage != "DELIVERED"]
                    to_show = in_flight if in_flight else [resolved[0]]
                    for r, d in to_show:
                        sends.append(("delivery_status", _track_body(r, d)))
                    code = "status"
            # A newer order that is not paid (or none paid at all): say where it stands, from
            # the gate's own state. Never the model.
            with self.db.tx() as conn:
                if not gdb.is_active(gdb.get_member(conn, me)):  # removed meanwhile
                    return _result("not_found")
                last = gdb.latest_order(conn, me, now - TRACK_WINDOW)
                if (
                    last is not None
                    and (row is None or last["id"] != row["id"])
                    and last["state"] in STATE_TRACK
                ):
                    approver = gdb.approver_of(conn, member["household_id"])
                    label = approver["label"] if approver is not None else ""
                    sends.append(
                        ("track_state", {"state": STATE_TRACK[last["state"]], "approver": label})
                    )
                    code = "state" if code == "none" else code
                if not sends:
                    sends.append(("track_none", {}))
                for kind, body in sends:
                    gdb.enqueue_to(conn, me, kind, body)
            return {"ok": True, "code": code}
        except Exception as exc:  # no details: they could hold a number
            log.error("where is my order failed: %s", type(exc).__name__)
            return _result("error")

    async def sweep_delivery(self) -> list[str]:
        """Send each new delivery stage once. Run every few seconds. One order's failure never
        stops the rest. Returns the mandates that moved on."""
        due = gdb.tracking_due(self.db.conn(), self._now(), TRACK_WINDOW)
        moved: list[str] = []
        for row in due:
            try:
                if self._new_stage(row["id"], await self._delivery(row)):
                    moved.append(row["id"])
            except StoreUnavailable as exc:
                log.warning("delivery status unclear: %s", exc)
            except Exception as exc:  # no details: they could hold a label
                log.error("delivery sweep failed: %s", type(exc).__name__)
        return moved

    async def _delivery(self, row: sqlite3.Row) -> Delivery:
        """The store's stage for this mandate's order, at the order's own address."""
        address_id = json.loads(row["cart_json"])["address_id"]
        return await self.store.delivery_status(row["order_id"], address_id)

    def _new_stage(self, mandate_id: str, delivery: Delivery) -> bool:
        """One transaction: the audit row for the stage and its messages, or nothing if this
        stage (or a later one) was already sent. A stage never goes back."""
        now = self._now()
        with self.db.tx() as conn:
            row = gdb.get_mandate(conn, mandate_id)
            if row is None or row["state"] != State.PAID.value:
                return False
            last = gdb.last_delivery_stage(conn, mandate_id)
            if last in DELIVERY_STAGES and DELIVERY_STAGES.index(last) >= delivery.rank:
                return False
            household_id = row["household_id"]
            append_audit(
                conn,
                household_id,
                mandate_id,
                gdb.DELIVERY_EVENT,
                {
                    "stage": delivery.stage,
                    "minutes_left": delivery.minutes_left,
                    "order_id": row["order_id"],
                },
                now,
            )
            if delivery.stage == DELIVERY_STAGES[0]:
                return True  # PLACED: the receipt already said the order is confirmed
            body = _track_body(row, delivery)
            approver = gdb.approver_of(conn, household_id)
            asker = gdb.get_member(conn, row["asker_id"])
            if gdb.is_self_order(conn, mandate_id):
                if gdb.is_active(approver):
                    gdb.enqueue_to(conn, approver["member_id"], "delivery_status", body)
                return True
            if gdb.is_active(asker):
                gdb.enqueue_to(conn, asker["member_id"], "delivery_status", body)
            if gdb.is_active(approver) and asker is not None:
                line = {
                    "mandate_id": mandate_id,
                    "stage": delivery.stage,
                    "minutes_left": delivery.minutes_left,
                    "asker_label": asker["label"],
                }
                gdb.enqueue_to(conn, approver["member_id"], "delivery_line", line)
        return True

    # ----- reorder (PRD v1.5 s. 7) -----------------------------------------------------

    async def reorder(self, number: str, *, prepare: bool) -> dict[str, Any]:
        """ "Same as last time" from an asker. The bot calls this for the reorder words, never
        the model. See `Gate.reorder`.

        Answers: {"ok": true, "code": prepared | held | waiting_for_kid, "mandate_id"}: the gate
        speaks next. {"ok": true, "code": "none"}: no paid order, the asker is told here.
        {"ok": true, "code": "ask", "items", "missing"}: for the model. {"ok": false, "code"}:
        a prepare_order error code, for the bot's fixed text."""
        try:
            caller = caller_for(gdb.member_for_number(self.db.conn(), number))
            out = await self.gate.reorder(caller, prepare=prepare)
        except GateError as exc:
            return {"ok": False, "code": exc.code}
        if out["status"] == "none":
            with self.db.tx() as conn:
                gdb.enqueue_to(conn, caller.member_id, "reorder_none", {})
            return _reorder_answer("none")
        if out["status"] == "ask":
            return _reorder_answer("ask", items=out["items"], missing=out["missing"])
        return _reorder_answer(out["status"], mandate_id=out["mandate_id"])

    async def _sweep_one(self, mandate_id: str) -> None:
        row = self._row(mandate_id)
        if row["state"] != State.PLACED_PENDING_PAYMENT.value:
            return
        try:
            status = await self._payment_status(row)
            if status.success and not row["stop_requested_at"]:
                await self._complete(row, status)
            elif status.failed:
                self._unpaid(mandate_id, "payment window passed", "unpaid")
            else:
                self._review(mandate_id, State.PLACED_PENDING_PAYMENT, "payment_unclear")
        except BaseException as exc:
            self._payment_error(mandate_id, exc)


# ----- pure helpers ------------------------------------------------------------------------


# Words that cancel a pending "add" label prompt so the approver is never stuck.
_CANCEL_ADD_WORDS = frozenset({"cancel", "stop", "no", "ನಿಲ್ಲಿಸಿ", "ಬೇಡ", "ರದ್ದು"})


def _has_phone_digits(text: str) -> bool:
    """True when text holds 7 or more digits: likely a phone number, never a name."""
    return sum(ch.isdigit() for ch in text) >= 7


def _looks_like_phone(text: str) -> bool:
    """True when text looks like a typed phone number (e.g. +91 98765 43210)."""
    stripped = text.strip()
    if not stripped or any(ch not in "0123456789+-() " for ch in stripped):
        return False
    digits = sum(ch.isdigit() for ch in stripped)
    return 7 <= digits <= 15


def _approval(row: sqlite3.Row, approver_id: str) -> Approval:
    return Approval(
        mandate_id=row["id"],
        cart_hash=row["cart_hash"],
        max_total_paise=row["max_total_paise"],
        approver_id=approver_id,
        asker_id=row["asker_id"],
        nonce=row["nonce"],
        expires_at=row["expires_at"],
    )


def _card(row: sqlite3.Row) -> dict[str, Any]:
    """What people are shown, from the saved quote. Never from the model."""
    quote = json.loads(row["quote_json"])
    return {
        "lines": [
            {k: line[k] for k in ("name", "pack", "qty", "unit_price_paise")}
            for line in quote["lines"]
        ],
        "fees_paise": quote["fees_paise"],
        "total_paise": quote["total_paise"],
        "max_total_paise": quote["max_total_paise"],
        "address_text": json.loads(row["cart_json"])["address_text"],
        "is_duplicate": bool(row["is_duplicate"]),
    }


def _track_body(row: sqlite3.Row, delivery: Delivery) -> dict[str, Any]:
    """A tracking message's payload: the store's stage and minutes, and item names from the
    saved quote (store data, checked against the store order before PAID). Never the model."""
    lines = json.loads(row["quote_json"])["lines"]
    out: dict[str, Any] = {
        "mandate_id": row["id"],
        "stage": delivery.stage,
        "minutes_left": delivery.minutes_left,
        "items": [str(line["name"]) for line in lines[:TRACK_NAMES]],
        "more": max(0, len(lines) - TRACK_NAMES),
    }
    if delivery.detail:
        out["detail"] = delivery.detail
    return out


def _track_fallback_body(row: sqlite3.Row, now: datetime) -> dict[str, Any]:
    """Tier 3 fallback when the store cannot be reached: tell the asker what the gate knows."""
    lines = json.loads(row["quote_json"])["lines"]
    created = datetime.fromisoformat(row["created_at"])
    minutes_ago = max(0, int((now - created).total_seconds() // 60))
    return {
        "order_id": str(row["order_id"] or ""),
        "minutes_ago": minutes_ago,
        "items": [str(line["name"]) for line in lines[:TRACK_NAMES]],
        "more": max(0, len(lines) - TRACK_NAMES),
    }


def _order_log(order: StoreOrder) -> dict[str, Any]:
    return {
        "order_id": order.order_id,
        "status": order.status,
        "payment_status": order.payment_status,
        "items": [list(item) for item in order.items],
        "address_id": order.address_id,
        "total_paise": order.total_paise,
    }


def _readback_problem(plan: _Plan, placed: Placed, new: list[StoreOrder]) -> str | None:
    if len(new) != 1:
        return "order_count"
    if new[0].order_id != placed.order_id:
        return "order_id_differs"
    return _order_problem(
        plan.cart,
        plan.max_total_paise,
        new[0],
        status=PENDING_PAYMENT,
        payment_status="PENDING",
        total_paise=placed.total_paise,
    )


def _order_problem(
    cart: Cart,
    max_total_paise: int,
    order: StoreOrder,
    *,
    status: str,
    payment_status: str,
    total_paise: int,
) -> str | None:
    """Why the store's order is not the approved one, or None if it is."""
    wanted: Counter[str] = Counter()
    for line in cart.lines:
        wanted[line.sku_id] += line.qty
    if order.status != status or order.payment_status != payment_status:
        return "order_status_differs"
    if order.payment_method != UPI:
        return "payment_method_differs"
    if dict(order.items) != dict(wanted):
        return "items_differ"
    if order.address_id != cart.address_id or order.address_text != cart.address_text:
        return "address_differs"
    if order.total_paise != total_paise:
        return "total_differs"
    if not 0 < order.total_paise <= max_total_paise:
        return "over_ceiling"
    return None
