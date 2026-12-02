"""Shared types. Everyone codes against this file.

Changing it affects all four people, so agree first. Spec: PRD sections 5 and 6.
Money is always whole paise (int).
"""

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol


class State(StrEnum):
    # In Ordr's queue: another order has the store cart (PRD v1.5 s. 6). Only the asker's item
    # list is kept. Nothing is in the store cart and nothing is priced. Not an open state: it
    # does not hold the account. On release it moves to WAITING_FOR_CART and is searched again.
    HELD = "HELD"
    # prepare_order waits here while the kid decides whether to replace their cart.
    # Open state. Nothing is written to the kid's cart until they tap Replace.
    WAITING_FOR_CART = "WAITING_FOR_CART"
    PREPARED = "PREPARED"
    PARENT_CONFIRMED = "PARENT_CONFIRMED"
    HANDOFF_WARNED = "HANDOFF_WARNED"
    APPROVED = "APPROVED"
    COMMITTING = "COMMITTING"
    PLACED_PENDING_PAYMENT = "PLACED_PENDING_PAYMENT"
    # Ends
    PAID = "PAID"
    UNPAID = "UNPAID"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"
    ABORTED = "ABORTED"
    BLOCKED = "BLOCKED"
    HANDED_OFF = "HANDED_OFF"
    NEEDS_REVIEW = "NEEDS_REVIEW"


# Anything not listed is refused. Each move is one atomic database update.
TRANSITIONS: dict[State, frozenset[State]] = {
    State.HELD: frozenset({State.WAITING_FOR_CART, State.ABORTED, State.EXPIRED}),
    State.WAITING_FOR_CART: frozenset({State.PREPARED, State.ABORTED, State.EXPIRED}),
    State.PREPARED: frozenset({State.PARENT_CONFIRMED, State.ABORTED, State.EXPIRED}),
    State.PARENT_CONFIRMED: frozenset(
        {
            State.PREPARED,  # the asker tapped Change before approval (PRD v1.5 s. 9E)
            State.APPROVED,
            State.HANDOFF_WARNED,
            State.HANDED_OFF,
            State.REJECTED,
            State.ABORTED,
            State.EXPIRED,
        }
    ),
    State.HANDOFF_WARNED: frozenset(
        {State.HANDED_OFF, State.PARENT_CONFIRMED, State.ABORTED, State.EXPIRED}
    ),
    State.APPROVED: frozenset({State.COMMITTING, State.BLOCKED, State.ABORTED, State.EXPIRED}),
    State.COMMITTING: frozenset({State.PLACED_PENDING_PAYMENT, State.PAID, State.NEEDS_REVIEW}),
    State.PLACED_PENDING_PAYMENT: frozenset({State.PAID, State.UNPAID, State.NEEDS_REVIEW}),
}


class Role(StrEnum):
    PARENT = "parent"
    KID = "kid"


class Action(StrEnum):
    """Button presses. Handled by the webhook and the gate, never by the model.

    Every press carries an opaque `ref`. For an order button (ACTION_ROLES) it is the
    mandate_id. For every other button (PROMPT_ACTIONS) it is a prompt_id from the gate's
    `prompts` table, and the gate checks the press against that prompt.
    """

    # order buttons: ref is a mandate_id
    CONFIRM = "confirm"
    STOP = "stop"
    ADD_MORE = "add_more"  # the asker's "Add item" on the read-back (PRD v1.5 s. 5)
    CHANGE = "change"  # the asker's "Change" after Confirm, before approval (s. 9E)
    URGENT = "urgent"  # the asker marks a waiting order urgent: the card again, once
    SWITCH_APPROVER = "switch_approver"  # shift a waiting order to the backup approver
    EMERGENCY_COD = "emergency_cod"  # opt-in low-cap Cash on Delivery when all approvers time out
    APPROVE = "approve"
    OPEN_IN_STORE = "open_in_store"
    REJECT = "reject"
    PAY = "pay"
    DONT_PAY = "dont_pay"
    REPLACE_CART = "replace_cart"
    NOT_NOW = "not_now"
    FILL_CART = "fill_cart"
    CANCEL_FILL = "cancel_fill"
    REVIEWED = "reviewed"
    # prompt buttons: ref is a prompt_id
    LANG_EN = "lang_en"
    LANG_KN = "lang_kn"
    VOICE_ON = "voice_on"
    VOICE_OFF = "voice_off"
    JOIN = "join"
    DECLINE_JOIN = "decline_join"
    PICK = "pick"  # carries `option`, the index of the option in the choice prompt
    SHOW_MORE = "show_more"  # next page of options in a choice prompt
    SAY_AGAIN = "say_again"
    REMOVE_MEMBER = "remove_member"  # carries `option`, the index of the asker in the prompt
    FORGET = "forget"  # clear this asker's item memory
    KEEP = "keep"
    # Phase 2 agent keys (PRD v1.5 s. 11): an asker's own tap makes or ends their key
    NEW_KEY = "new_key"
    END_KEY = "end_key"
    AGENT_CANCEL = "agent_cancel"
    # After delivery (PRD v1.5 s. 9D): the asker's check and problem report, the approver's Noted
    ALL_OK = "all_ok"
    PROBLEM = "problem"
    PROBLEM_ITEM = "problem_item"  # carries `option`, the index of the order line
    PROBLEM_REASON = "problem_reason"  # carries `option`, the index in PROBLEM_REASONS
    PROBLEM_SEND = "problem_send"
    NOTED = "noted"
    # Daily nudge and custom routine (PRD v1.5 s. 9E / 11A)
    NUDGE_YES = "nudge_yes"
    NUDGE_ADD = "nudge_add"
    NUDGE_NO = "nudge_no"
    PICK_APPROVER = "pick_approver"  # carries `option`: preferred approver index
    DAILY_SCHEDULE = "daily_schedule"
    DAILY_TIME = "daily_time"
    DAILY_CLEAR = "daily_clear"
    DAILY_SET_CADENCE = "daily_set_cadence"  # carries `option`: 0=daily, 1=weekdays, 2=off
    DAILY_SET_TIME = "daily_set_time"  # carries `option`: 0=7am, 1=8am, 2=6pm
    DAILY_SAVE = "daily_save"
    DAILY_CANCEL = "daily_cancel"
    # The approver's own limits (PRD v1.5 s. 9E): typed words only propose, Save applies
    # The approver picks an asker to see and change their daily list
    ROUTINE_ASKER = "routine_asker"  # carries `option`: index of the asker in the prompt
    LIMITS_SAVE = "limits_save"
    LIMITS_CANCEL = "limits_cancel"


class PromptKind(StrEnum):
    """What a prompt asks. A press counts only if its action fits the prompt's kind."""

    LANG = "lang"
    VOICE = "voice"
    JOIN = "join"
    CHOICE = "choice"
    ADD = "add"  # answered by the approver's next text (the label), not a button
    REMOVE = "remove"
    FORGET = "forget"  # "forget": clear the asker's item memory (PRD v1.5 s. 7)
    AGENT = "agent"  # "connect AI" / "disconnect AI": make or end the asker's agent key
    # After delivery (PRD v1.5 s. 9D)
    ARRIVAL = "arrival"  # "Did everything arrive?": All OK / Problem
    PROBLEM_ITEM = "problem_item"  # which item: one option per order line
    PROBLEM_REASON = "problem_reason"  # what is wrong: one option per reason
    PROBLEM_SEND = "problem_send"  # Send, or answered by a voice note or photo
    PROBLEM_NOTED = "problem_noted"  # the approver's Noted on a problem report
    NUDGE = "nudge"  # daily nudge from item memory or custom routine (PRD v1.5 s. 9E)
    APPROVER = "approver"  # pick preferred approver
    DAILY_MENU = "daily_menu"  # view daily routine: Schedule / Time / Clear
    DAILY_SCHEDULE = "daily_schedule"  # pick cadence
    DAILY_TIME = "daily_time"  # pick hour
    DAILY_SAVE = "daily_save"  # confirm saving items to daily routine
    LIMITS = "limits"  # the approver's proposed caps: Save / Cancel
    ROUTINES = "routines"  # the approver picks whose daily list to see


_ORDER_ACTIONS = (
    Action.CONFIRM,
    Action.STOP,
    Action.ADD_MORE,
    Action.CHANGE,
    Action.URGENT,
    Action.SWITCH_APPROVER,
    Action.EMERGENCY_COD,
    Action.APPROVE,
    Action.OPEN_IN_STORE,
    Action.REJECT,
    Action.PAY,
    Action.DONT_PAY,
    Action.REPLACE_CART,
    Action.NOT_NOW,
    Action.FILL_CART,
    Action.CANCEL_FILL,
    Action.REVIEWED,
)

# Order buttons: who may press them. The mandate in `ref` must be this member's household's.
ACTION_ROLES: dict[Action, Role] = {
    action: Role.PARENT
    if action
    in (
        Action.CONFIRM,
        Action.STOP,
        Action.ADD_MORE,
        Action.CHANGE,
        Action.URGENT,
        Action.SWITCH_APPROVER,
        Action.EMERGENCY_COD,
    )
    else Role.KID
    for action in _ORDER_ACTIONS
}

# Prompt buttons: which kind of prompt each fits. Only the prompt's own member may press.
PROMPT_ACTIONS: dict[Action, PromptKind] = {
    Action.LANG_EN: PromptKind.LANG,
    Action.LANG_KN: PromptKind.LANG,
    Action.VOICE_ON: PromptKind.VOICE,
    Action.VOICE_OFF: PromptKind.VOICE,
    Action.JOIN: PromptKind.JOIN,
    Action.DECLINE_JOIN: PromptKind.JOIN,
    Action.PICK: PromptKind.CHOICE,
    Action.SHOW_MORE: PromptKind.CHOICE,
    Action.SAY_AGAIN: PromptKind.CHOICE,
    Action.REMOVE_MEMBER: PromptKind.REMOVE,
    Action.FORGET: PromptKind.FORGET,
    Action.KEEP: PromptKind.FORGET,
    Action.NEW_KEY: PromptKind.AGENT,
    Action.END_KEY: PromptKind.AGENT,
    Action.AGENT_CANCEL: PromptKind.AGENT,
    Action.ALL_OK: PromptKind.ARRIVAL,
    Action.PROBLEM: PromptKind.ARRIVAL,
    Action.PROBLEM_ITEM: PromptKind.PROBLEM_ITEM,
    Action.PROBLEM_REASON: PromptKind.PROBLEM_REASON,
    Action.PROBLEM_SEND: PromptKind.PROBLEM_SEND,
    Action.NOTED: PromptKind.PROBLEM_NOTED,
    Action.NUDGE_YES: PromptKind.NUDGE,
    Action.NUDGE_ADD: PromptKind.NUDGE,
    Action.NUDGE_NO: PromptKind.NUDGE,
    Action.PICK_APPROVER: PromptKind.APPROVER,
    Action.DAILY_SCHEDULE: PromptKind.DAILY_MENU,
    Action.DAILY_TIME: PromptKind.DAILY_MENU,
    Action.DAILY_CLEAR: PromptKind.DAILY_MENU,
    Action.DAILY_SET_CADENCE: PromptKind.DAILY_SCHEDULE,
    Action.DAILY_SET_TIME: PromptKind.DAILY_TIME,
    Action.DAILY_SAVE: PromptKind.DAILY_SAVE,
    Action.DAILY_CANCEL: PromptKind.DAILY_SAVE,
    Action.ROUTINE_ASKER: PromptKind.ROUTINES,
    Action.LIMITS_SAVE: PromptKind.LIMITS,
    Action.LIMITS_CANCEL: PromptKind.LIMITS,
}
# Prompt kinds answered by text instead of a button. Still one member, once, unexpired, newest.
TEXT_KINDS = frozenset({PromptKind.ADD})
# Button prompt kinds that a voice note or photo may answer instead (PRD v1.5 s. 9D): a problem
# report's Send. Same checks: one member, once, unexpired, newest.
NOTE_KINDS = frozenset({PromptKind.PROBLEM_SEND})
# Buttons that carry an `option`: the index into the prompt's stored options. Labels for these
# are written by code from stored data (a product, an asker's label), never fixed.
OPTION_ACTIONS = frozenset(
    {
        Action.PICK,
        Action.REMOVE_MEMBER,
        Action.PROBLEM_ITEM,
        Action.PROBLEM_REASON,
        Action.PICK_APPROVER,
        Action.DAILY_SET_CADENCE,
        Action.DAILY_SET_TIME,
        Action.ROUTINE_ASKER,
    }
)
# What can be wrong with a delivered item (PRD v1.5 s. 9D), in button order. The labels are in
# gate.messages. Only this code goes to the approver and the audit log.
PROBLEM_REASONS = ("missing", "wrong_item", "damaged", "other")

MAX_OPTIONS = 10  # a choice prompt holds at most this many options (a WhatsApp list)

# WhatsApp limits: 3 buttons, 20 characters each (verify on the chosen provider).
# Every label starts with an emoji so it can be used without reading (PRD v1.5 s. 5), except
# the two language names, which are shown in their own script. No variation selectors.
# Pick has no fixed label: code writes it from the store's product name and pack.
# Kannada wording needs a check by a Kannada speaker (P3).
MAX_LABEL_UNITS = 20


def label_units(text: str) -> int:
    """Length as the strictest count: UTF-16 code units. An emoji outside the BMP counts 2 and
    every Kannada vowel sign counts 1, so a label that fits here fits however WhatsApp counts."""
    return len(text.encode("utf-16-le")) // 2


LABELS: dict[Action, str] = {
    Action.CONFIRM: "✅ Confirm",
    Action.STOP: "❌ Stop",
    Action.ADD_MORE: "➕ Add item",
    Action.CHANGE: "✏ Change",
    Action.URGENT: "⚡ Urgent",
    Action.SWITCH_APPROVER: "📨 Send to backup",
    Action.EMERGENCY_COD: "💵 Cash on delivery",
    Action.APPROVE: "✅ Approve and pay",
    Action.OPEN_IN_STORE: "🛒 Open in store",
    Action.REJECT: "❌ Reject",
    Action.PAY: "💳 Pay",
    Action.DONT_PAY: "❌ Don't pay",
    Action.REPLACE_CART: "🔄 Replace",
    Action.NOT_NOW: "⏳ Not now",
    Action.FILL_CART: "🛒 Fill cart",
    Action.CANCEL_FILL: "❌ Cancel",
    Action.REVIEWED: "✅ I have checked it",
    Action.LANG_EN: "English",
    Action.LANG_KN: "ಕನ್ನಡ",
    Action.VOICE_ON: "🔊 Voice on",
    Action.VOICE_OFF: "📝 Text only",
    Action.JOIN: "✅ Join / ಸೇರಿ",  # an invitee's language is not known yet
    Action.DECLINE_JOIN: "❌ No / ಬೇಡ",
    Action.SAY_AGAIN: "🎤 Say again",
    Action.SHOW_MORE: "➡ Show more",
    Action.FORGET: "🗑 Forget",
    Action.LIMITS_SAVE: "✅ Save",
    Action.LIMITS_CANCEL: "↩ Cancel",
    Action.KEEP: "↩ Keep",
    Action.NEW_KEY: "🔑 Get key",
    Action.END_KEY: "🔌 Disconnect",
    Action.AGENT_CANCEL: "↩ Not now",
    Action.ALL_OK: "✅ All OK",
    Action.PROBLEM: "⚠ Problem",
    Action.PROBLEM_SEND: "✅ Send",
    Action.NOTED: "✅ Noted",
    Action.NUDGE_YES: "✅ Yes",
    Action.NUDGE_ADD: "➕ Add more",
    Action.NUDGE_NO: "❌ Not today",
    Action.DAILY_SCHEDULE: "📅 Schedule",
    Action.DAILY_TIME: "⏰ Time",
    Action.DAILY_CLEAR: "🗑 Clear",
    Action.DAILY_SAVE: "✅ Save daily",
    Action.DAILY_CANCEL: "❌ Cancel",
}
LABELS_KN: dict[Action, str] = {
    Action.CONFIRM: "✅ ಸರಿ, ಮುಂದುವರಿಸಿ",
    Action.STOP: "❌ ನಿಲ್ಲಿಸಿ",
    Action.ADD_MORE: "➕ ಇನ್ನೂ ಸೇರಿಸಿ",
    Action.CHANGE: "✏ ಬದಲಿಸಿ",
    Action.URGENT: "⚡ ತುರ್ತು",
    Action.SWITCH_APPROVER: "📨 ಬ್ಯಾಕಪ್ ಕಳುಹಿಸಿ",
    Action.EMERGENCY_COD: "💵 ನಗದು ಪಾವತಿ",
    Action.APPROVE: "✅ ಒಪ್ಪಿ, ಪಾವತಿಸಿ",
    Action.OPEN_IN_STORE: "🛒 ಅಂಗಡಿಯಲ್ಲಿ ನೋಡಿ",
    Action.REJECT: "❌ ತಿರಸ್ಕರಿಸಿ",
    Action.PAY: "💳 ಪಾವತಿಸಿ",
    Action.DONT_PAY: "❌ ಪಾವತಿಸಬೇಡಿ",
    Action.REPLACE_CART: "🔄 ಬದಲಾಯಿಸಿ",
    Action.NOT_NOW: "⏳ ಈಗ ಬೇಡ",
    Action.FILL_CART: "🛒 ಕಾರ್ಟ್ ತುಂಬಿಸಿ",
    Action.CANCEL_FILL: "❌ ರದ್ದುಮಾಡಿ",
    Action.REVIEWED: "✅ ಪರಿಶೀಲಿಸಿದ್ದೇನೆ",
    Action.LANG_EN: "English",
    Action.LANG_KN: "ಕನ್ನಡ",
    Action.VOICE_ON: "🔊 ಧ್ವನಿ ಬೇಕು",
    Action.VOICE_OFF: "📝 ಬರಹ ಮಾತ್ರ",
    Action.JOIN: "✅ Join / ಸೇರಿ",
    Action.DECLINE_JOIN: "❌ No / ಬೇಡ",
    Action.SAY_AGAIN: "🎤 ಮತ್ತೆ ಹೇಳಿ",
    Action.SHOW_MORE: "➡ ಇನ್ನಷ್ಟು ನೋಡಿ",
    Action.FORGET: "🗑 ಮರೆತುಬಿಡಿ",
    Action.LIMITS_SAVE: "✅ ಉಳಿಸಿ",
    Action.LIMITS_CANCEL: "↩ ಬೇಡ",
    Action.KEEP: "↩ ಇರಲಿ",
    Action.NEW_KEY: "🔑 ಕೀ ಪಡೆಯಿರಿ",
    Action.END_KEY: "🔌 ಸಂಪರ್ಕ ತೆಗೆಯಿರಿ",
    Action.AGENT_CANCEL: "↩ ಈಗ ಬೇಡ",
    # TODO(Farzin): check these four (PRD v1.5 s. 9D)
    Action.ALL_OK: "✅ ಎಲ್ಲಾ ಸರಿ",
    Action.PROBLEM: "⚠ ಸಮಸ್ಯೆ ಇದೆ",
    Action.PROBLEM_SEND: "✅ ಕಳುಹಿಸಿ",
    Action.NOTED: "✅ ನೋಡಿದೆ",
    # TODO(Farzin): check daily nudge button labels (PRD v1.5 s. 9E)
    Action.NUDGE_YES: "✅ ಹೌದು",
    Action.NUDGE_ADD: "➕ ಇನ್ನೂ ಸೇರಿಸಿ",
    Action.NUDGE_NO: "❌ ಇಂದು ಬೇಡ",
    Action.DAILY_SCHEDULE: "📅 ವೇಳಾಪಟ್ಟಿ",
    Action.DAILY_TIME: "⏰ ಸಮಯ",
    Action.DAILY_CLEAR: "🗑 ಅಳಿಸಿ",
    Action.DAILY_SAVE: "✅ ಉಳಿಸಿ",
    Action.DAILY_CANCEL: "❌ ರದ್ದು",
}
DUPLICATE_LABELS: dict[Action, str] = {
    Action.CONFIRM: "🔁 Order again",
    Action.APPROVE: "✅ Approve duplicate",
}
DUPLICATE_LABELS_KN: dict[Action, str] = {
    Action.CONFIRM: "🔁 ಮತ್ತೆ ಆರ್ಡರ್",
    Action.APPROVE: "✅ ಎರಡನೆಯದನ್ನೂ ಒಪ್ಪಿ",
}
# lang -> (labels, duplicate labels). Every language has every label.
LABELS_BY_LANG: dict[str, tuple[dict[Action, str], dict[Action, str]]] = {
    "en": (LABELS, DUPLICATE_LABELS),
    "kn": (LABELS_KN, DUPLICATE_LABELS_KN),
}


def button_label(action: Action, lang: str = "en", duplicate: bool = False) -> str:
    """The fixed label for this button in this language. KeyError for Pick or a bad language."""
    labels, duplicates = LABELS_BY_LANG[lang]
    return (duplicates.get(action) if duplicate else None) or labels[action]


@dataclass(frozen=True)
class OrderItem:
    """What the assistant may pass to prepare_order. No price, no total, no address."""

    sku_id: str
    spin_id: str
    qty: int
    heard_as: str


@dataclass(frozen=True)
class CartLine:
    sku_id: str
    spin_id: str
    qty: int
    name: str
    pack: str
    unit_price_paise: int
    in_stock: bool = True  # from the store's read-back; not in the cart hash


@dataclass(frozen=True)
class Cart:
    """Read back from the store, never from the assistant."""

    lines: tuple[CartLine, ...]
    total_paise: int
    address_id: str
    address_text: str
    fees_paise: dict[str, int] = field(default_factory=dict)
    all_in_stock: bool = False
    serviceable: bool = False
    # The store says the items are below its minimum order value. Not in the cart hash.
    below_minimum: bool = False


@dataclass(frozen=True)
class Button:
    """`ref` is a mandate_id or a prompt_id (see Action). `option` only for Pick, 0 to 9."""

    action: Action
    ref: str
    label: str
    option: int | None = None


@dataclass(frozen=True)
class Incoming:
    """One verified message from the channel. `number` comes from the provider.

    `contact` is a shared contact card: the person's WhatsApp id (Meta `wa_id`) or Telegram user
    id, as the provider gives it. "" means a card was shared but it has no usable id.
    """

    message_id: str
    number: str
    text: str | None = None
    audio: bytes | None = None
    audio_type: str | None = None
    audio_id: str | None = None
    audio_duration: int | None = None
    action: Action | None = None
    ref: str | None = None
    option: int | None = None
    contact: str | None = None
    # A photo: the provider's reference to it (Telegram file_id, Meta media id, Vonage URL).
    # Used only to forward a problem report's photo; never stored or logged (PRD v1.5 s. 9D).
    photo_id: str | None = None


class Channel(Protocol):
    """WhatsApp (Meta or Twilio) or Telegram. Keep provider code behind this."""

    async def send_text(self, number: str, text: str) -> None: ...

    async def send_voice(self, number: str, audio: bytes, audio_type: str) -> None: ...

    async def download_audio(
        self, media_id: str, *, max_bytes: int = 5 * 1024 * 1024
    ) -> tuple[bytes, str]: ...

    async def send_buttons(self, number: str, text: str, buttons: list[Button]) -> None: ...

    def verify(self, headers: dict[str, str], body: bytes) -> bool: ...

    async def parse(self, body: bytes) -> list[Incoming]: ...
