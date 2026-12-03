"""Every message people get from Ordr, written by code from the outbox payload (TRD section 6).

The model never writes any of this (CLAUDE.md rule 3). Text comes from the payload only: lines,
totals and address were read from the store, and the rest is a fixed template in English or
Kannada. Kannada wording needs a check by a Kannada speaker on the team.

Rules kept here:
- Money is whole paise, shown as rupees by integer arithmetic. A float is refused.
- Product names are shown as the store gives them, except that whitespace is collapsed (a name
  must not be able to start a new line). Only a receipt cuts a name over 100 characters.
- The safe-phrase is added here, at render time, to the approver messages in PHRASE_KINDS
  (approve, cart, pay). It is never in the payload.
- The body is at most 1024 characters. A read-back, sent-to-kid, kid card or payment message
  never hides or shortens an item line or the address: if it does not fit, MessageTooLong is
  raised, and `check_fits` makes the gate refuse such a cart before it is prepared. Only a
  receipt may drop item lines (with a "more items" line) to fit.
- At most 3 buttons, at most 20 characters each, in the reader's language. Duplicate carts get
  the duplicate labels. A choice with 3 or more options is a list instead: up to 10 rows (9
  options and Say again), at most 24 characters each.
- Every language, every role: the approver reads their own language too (PRD v1.5 s. 4).
- An unknown kind, reason or code raises MissingTemplate. There is no generic fallback.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from ordr.contracts import (
    ACTION_ROLES,
    MAX_LABEL_UNITS,
    MAX_OPTIONS,
    PROBLEM_REASONS,
    PROMPT_ACTIONS,
    Action,
    PromptKind,
    Role,
    button_label,
    label_units,
)

LANGS = ("kn", "en")
BODY_LIMIT = 1024
MAX_BUTTONS = 3
MAX_LABEL = MAX_LABEL_UNITS  # counted by label_units
MAX_ROW_LABEL = 24  # a WhatsApp list row title, counted by label_units
MAX_CHOICE_OPTIONS = MAX_OPTIONS - 1  # a list has 10 rows and Say again takes one
CHOICE_PAGE_SIZE = 4  # brand options shown per page; more use Show more
CHOICE_NAME = 60  # characters of a product name in the numbered list in the text
MAX_NAME = 100  # receipts only
MAX_SAFE_PHRASE = 40  # characters, checked at start
MAX_ASKER_LABEL = 40  # characters, the same limit as members.label
MAX_HELD = 3  # the most held orders a card can count, as gate.db.MAX_HELD
MAX_ORDER_ID = 40  # characters, checked when checkout answers
MAX_GONE = 5  # out-of-stock names on a blocked message
GONE_NAME = 60  # characters of each
MAX_STORE_URL = 200  # characters of STORE_APP_URL, checked at start


def store_url_problem(url: str) -> str | None:
    """Why STORE_APP_URL cannot be used as the Open in store link, or None. Empty is allowed:
    it means no Open in store button. The link is written by code from settings, never by the
    model, and is shown as it is."""
    if url == "":
        return None
    if url != url.strip() or any(c.isspace() for c in url):
        return "has spaces"
    if len(url) > MAX_STORE_URL:
        return f"longer than {MAX_STORE_URL} characters"
    if not url.lower().startswith(("http://", "https://")) or len(url.split("://", 1)[1]) < 1:
        return "not an http or https link"
    return None


class MissingTemplate(KeyError):
    """No template for this kind, role, reason, code or language."""


class MessageTooLong(ValueError):
    """The fixed parts alone do not fit in 1024 characters."""


@dataclass(frozen=True)
class Rendered:
    text: str
    buttons: tuple[tuple[Action, str], ...]  # (action, label)
    speak: bool
    options: tuple[int | None, ...] = ()  # per button: the option an option button carries
    # What the voice note says, when it is not the whole text (an "Added" read-back). Else None.
    spoken: str | None = None
    # A link button (label, url) next to the text, for channels that have one (Telegram's Mini
    # App). Never a press: it has no callback. The url is in the text too.
    link: tuple[str, str] | None = None


# ----- fixed wording -----------------------------------------------------------------------

T: dict[str, dict[str, str]] = {
    "en": {
        "deliver": "Deliver to: {address}",
        "more": "{n} more items not shown here.",
        "fees": "Includes delivery and other fees: {fees}.",
        "order_id": "🧾 Order ID: {order_id}",
        "phrase": "Safe phrase: {phrase}",
        "one_item": "{n} item",
        "many_items": "{n} items",
        "readback_head": "🛒 Please check your order:",
        "readback_head_change": "✏ Your order is back with you. Say what to add, remove or "
        "change, then tap Confirm again:",
        "asker_changing": "{label} is changing their order. The card above no longer works. "
        "A new one will come.",
        "usual": "(usual)",
        # Add item (PRD v1.5 s. 5). The head replaces readback_head when the gate's own diff
        # says what was added. The voice note speaks only this line, then the button hints.
        "added_head": "Added: {added}. Now {count}, total {total}.",
        "added_more": "and {n} more",
        "add_items": "Say or type what to add. The items above stay.",
        # An Add item that changed nothing: the order above is as it was, and its buttons work.
        "add_refused_already": "Those items are already on your order. Nothing changed.",
        "add_refused_cap_order": "Adding that goes over the limit of {cap}. Your order above is "
        "unchanged.",
        "add_refused_cap_month": "Adding that goes over this month's limit of {cap}. Your order "
        "above is unchanged.",
        "add_refused_cap_day": "Adding that goes over today's limit of {cap}. Your order above is "
        "unchanged.",
        "add_refused_other": "I could not add that. Your order above is unchanged.",
        "total_parent": "Total: {total}",
        # A duplicate's read-back ends with this line instead of readback_close (shorter).
        "dup_parent": "Warning: this same order was placed recently. Tap {confirm} only if you "
        "want it again. To cancel, tap {stop}.",
        "readback_close": "If it is right, tap {confirm}. {approver} will then be asked to "
        "approve.\nTo add more, tap {add}. To cancel, tap {stop}.",
        "sent_head": "📨 Sent to {approver} for approval:",
        "sent_close": "Nothing is ordered until they approve.\nTap {change} to edit, {urgent} if "
        "urgent, or {stop} to cancel.",
        # One tap (PRD v1.5 s. 11): the approver's own AI made the list.
        "held_self": "Your AI's list is in line behind another order. I will send it when it "
        "is its turn. To cancel, tap {stop}.",
        "replace_self": "Your AI made a list, but your store cart already has {items}. Replace "
        "it with the list? {replace} empties your cart first. {not_now} keeps it as it is.",
        "held_review": "I have kept your order. {approver} must first check the last order "
        "in the store app. Then I will send you this one to confirm. To cancel, tap {stop}.",
        "held": "Your order is in line. I will tell you when it is your turn. To cancel, tap "
        "{stop}.",
        "card_waiting_one": "1 more order waiting.",
        "card_waiting_many": "{n} more orders waiting.",
        "waiting": "{approver}'s store cart has other things in it. I asked them if I can replace "
        "it. Nothing is ordered yet. To cancel, tap {stop}.",
        "replace": "{label} wants to order, but your store cart already has {items}. Replace "
        "it with their order? {replace} empties your cart first. {not_now} keeps it as it is.",
        "card_head": "🛒 Order from {label}:",
        "card_head_reminder": "⏰ Reminder: order from {label}:",
        "card_head_urgent": "⚡ URGENT: {label} needs this order soon:",
        "urgent_sent": "I have told {approver} it is urgent. Nothing is bought until they "
        "approve. If it cannot wait, please call them.",
        "urgent_again": "{approver} already knows it is urgent. If it cannot wait, please "
        "call them.",
        "urgent_none": "You have no order waiting for approval. Tell me what you need "
        "first, then tap Confirm.",
        "still_waiting": "Still waiting for {approver}. To cancel, tap {stop}.",
        "total_kid": "Total: {total}\nIf you approve, up to {max} can be charged, in case fees "
        "change.",
        # A duplicate's card ends with this line instead of card_close (shorter).
        "dup_kid": "Warning: this matches an order placed recently. Tap {approve} only if you "
        "want two. {reject} cancels it.",
        "card_close": "{approve} places the order at the store. You then pay by UPI.\n{reject} "
        "cancels it.",
        # With the Open in store button (STORE_APP_URL set). Short, so 12 items still fit. A
        # duplicate's card keeps dup_kid: the button label says what it does.
        "card_close_store": "{approve}: order now, then pay by UPI.\n{open}: change it in the "
        "store app.\n{reject}: cancel.",
        # Open in store (PRD v1.4.2 s. 5). Ordr does not place the order on this path.
        "handoff_ready": "🛒 Your store cart has this order, ready for you. Open the store app to "
        "change it and pay there:",
        "handoff_differs": "⚠ Your store cart is not exactly the confirmed list: {why}. It is not "
        "ready. Check it in the store app before you pay:",
        "handoff_not_ordr": "Ordr will not place this order. You check out in the store app.",
        "handoff_warn": "Your store cart is not the list your family confirmed. {fill} replaces "
        "the whole cart with that list. {cancel} keeps your cart as it is.",
        "handoff_cancelled": "Cancelled. Your store cart was not changed. The order card above "
        "still works.",
        "handoff_failed": "The store did not answer properly. Nothing was ordered. Please try "
        "again in a minute.",
        "handed_off": "{approver} will finish this order in the store app. Ordr will not place it.",
        "rejected_parent": "{approver} rejected this order. Nothing was ordered.",
        "rejected_kid": "You rejected this order. Nothing was ordered.",
        "stopped_parent": "Stopped. Nothing was ordered.",
        "stopped_parent_dnp": "Stopped. Your family was told not to pay.",
        "stopped_kid": "{label} stopped this order. Nothing was ordered.",
        "stopped_kid_dnp": "{label} stopped this order after it was placed at the store. "
        "Do not pay.",
        "blocked_head": "⛔ Order blocked",
        "blocked_now": "Store total now: {total}.",
        "blocked_approved": "Approved up to: {max}.",
        "blocked_gone": "Out of stock: {items}.",
        "blocked_close": "Nothing was ordered. No money was taken.",
        "blocked_close_money": "No money was taken.",
        "expired_parent": "This order timed out, so nothing was ordered. Please ask again if you "
        "still need it.",
        "expired_kid": "This order timed out or was reset, so it can no longer be approved. "
        "Nothing was ordered.",
        "pay_head": "💳 Your order is placed at the store. Pay to complete it.",
        "pay_total": "To pay: {total}. You approved up to {max}.",
        "pay_changed": "To pay: {total}, was {was}. You approved up to {max}.",
        "pay_sim": "This is a simulated UPI payment. No real money moves.",
        "pay_close": "Tap {pay} and enter your UPI PIN.\nTap {dont} to leave it unpaid.",
        # Payment page (PRD v1.5 s. 9B). Short: the link must fit a full 12-item message.
        "pay_page": "Test payment, no real money. Pay here: {url}",
        "pay_button": "💳 Pay {amount}",
        "receipt_head": "✅ Paid. Your order is confirmed.",
        "receipt_total": "Paid: {total} (simulated UPI).",
        "receipt_total_page": "Paid: {total} (store's payment page, no real money).",
        "unpaid": "The order was not paid, and the store has closed it. No payment was made "
        "(simulated UPI).",
        "review_parent": "⚠ I am not sure what happened with this order. It may have been placed "
        "at the store. {approver} has been asked to check. You can still tell me what you "
        "need: I will keep it until they have checked.",
        "review_kid": "⚠ Ordr is not sure what happened with this order. It may have been placed "
        "at the store. Check it in the store app or ask customer care. New orders wait until "
        "you tap {reviewed}.",
        "review_no_id": "The order ID is not known.",
        "review_dnp_parent": "⚠ {approver} chose not to pay, so nothing was paid. The store may "
        "still show the order as waiting for payment. {approver} has been asked to check it. "
        "You can still tell me what you need: I will keep it until they have checked.",
        "review_dnp_kid": "⚠ You tapped {dont}, so Ordr did not pay. The store still shows the "
        "order as waiting for payment, and Ordr cannot cancel it. Check it in the store app or "
        "ask customer care. New orders wait until you tap {reviewed}.",
        "review_stop_parent": "⚠ You stopped the order, so nothing was paid. The store may still "
        "show it as waiting for payment. {approver} has been asked to check it. You can still "
        "tell me what you need: I will keep it until they have checked.",
        "review_stop_kid": "⚠ The order was stopped before payment, so Ordr did not pay. The store "
        "still shows it as waiting for payment, and Ordr cannot cancel it. Check it in the store "
        "app or ask customer care. New orders wait until you tap {reviewed}.",
        "lang_set": "Language set to English. (Send language anytime to change.)",
        "choose_voice": "Want Ordr to read messages out loud as voice notes too? "
        "Tap {on} or {off}.",
        "voice_on": "Voice notes are on. Each message also comes as a voice note.",
        "voice_off": "Text only. No voice notes.",
        "voice_on_ready": "Voice notes are on. Each message also comes as a voice note. You are "
        "all set.\n\nSend a voice note or message now with the groceries you "
        'need, like: "2 packets of milk and 5 kg atta". {approver} will approve and pay before '
        "anything is ordered.",
        "voice_off_ready": "Ordr will reply in text only. You are all set.\n\nSend a message or "
        'voice note now with the groceries you need, like: "2 packets of milk and 5 kg atta". '
        "{approver} will approve and pay before anything is ordered.",
        "add_ask_contact": "To add someone, share their WhatsApp contact card here: tap + or the "
        "clip icon, then Contact. You stay in charge of approving and paying for their orders.",
        "add_ask_label": "What should Ordr call them? Send a short name, like Amma or Cook, "
        "within 15 minutes (or send cancel to stop).",
        "add_cancelled": "Okay, cancelled. Send add anytime when you want to invite someone.",
        "add_send_contact": "To add someone, please share their WhatsApp contact card (+ or the "
        "clip icon, then Contact) instead of typing their phone number.",
        "add_bad_label": "Please send a name of 1 to 40 characters.",
        "add_label_taken": "Someone in your family already has that name. Please send another.",
        "add_number_taken": "This person is already in a family on Ordr, so I cannot add them.",
        "add_full": "Your family already has 5 askers. Send remove to remove someone first.",
        "add_no_id": "I could not read an account from this contact. Ask them to send hi to Ordr "
        "first, then share their contact again.",
        "invited": "Invited {label}. Share this Ordr chat with {label} and ask them to send hi "
        "within 24 hours. They will get a Join button right away. Nothing starts until they "
        "tap it.",
        "joined": "✅ {label} joined Ordr. When they ask for groceries, you will get an approval "
        "card here before anything is ordered or paid.",
        "declined": "{label} said no, so they were not added. Send add anytime if you want to "
        "invite them again.",
        "invite_expired": "The invite to {label} was not accepted in 24 hours, so it has ended. "
        "To try again, share their contact again.",
        "remove_choose": "Who should be removed? Tap their name. If they have an order open, it "
        "is stopped.",
        "remove_none": "There is no one to remove.",
        "forget_ask": "Ordr remembers {n} things you ordered before, so it can pick them again. "
        "Tap {forget} to clear them all, or {keep}.",
        "forget_none": "Ordr has nothing saved for you.",
        "choice_tap": "Tap one. If none is right, tap {again}.",
        "choice_tap_more": "Tap one, tap {more} for more options, or tap {again}.",
        "choice_expired": "These choices are too old now. Please say the item again.",
        "forgotten": "Done. Ordr has forgotten your usual items. It will ask again next time.",
        "kept": "Kept. Nothing changed.",
        "reorder_none": "I have no paid order from you yet, so there is nothing to repeat. "
        "Tell me what you need.",
        "removed": "Removed {label}. Their messages and taps no longer count.",
        "agent_connect": "You can connect an AI assistant, such as Claude, to Ordr. It can search "
        "the store and make a list. It cannot buy: the list comes here for you to tap Confirm, "
        "and your family approves and pays. Tap {new} to get a key, or {cancel}.",
        "agent_connect_self": "You can connect your own AI assistant, such as Claude, to Ordr. It "
        "can search the store and make a list. It cannot buy: the list comes here as a card, and "
        "only your own tap approves it. You then pay by UPI. Tap {new} to get a key, or {cancel}.",
        "agent_reconnect": "You already have an AI key. A new key stops the old one at once. Tap "
        "{new} for a new key, or {cancel}.",
        "agent_disconnect": "Your AI assistant is connected. Tap {end} to stop its key now, or "
        "{cancel}.",
        "agent_none": "No AI assistant is connected.",
        "agent_ended": "Disconnected. The old key no longer works.",
        "agent_connected": "{label} connected an AI assistant to Ordr. It can make lists for "
        "{label} to confirm. It cannot buy: you still approve and pay.",
        "agent_disconnected": "{label} disconnected their AI assistant.",
        # The read-back head for a list an outside agent made. It replaces readback_head, so
        # it costs almost no room: keep it about as long.
        "readback_head_agent": "🤖 Your AI made this list. Please check it:",
        "agent_key": "Your AI key. It is shown only this once. Do not share it with anyone. "
        "Ordr staff will never ask for it.",
        "agent_key_url": "Ordr's AI address: {url}",
        "agent_key_no_url": "Ask the person who set up Ordr for the AI address.",
        "agent_key_end": "To stop this key, send: disconnect AI",
        "join_invite": "{approver} wants to add you to Ordr as {label}. You can ask for groceries "
        "here by voice note or message. {approver} always approves and pays before anything is "
        "ordered. Tap Join to start, or No.",
        "join_invite_kid": "{approver} wants to add you to Ordr as a backup approver ({label}). "
        "When {approver} does not answer an order, family members can send it to you to approve "
        "and pay. Tap Join to start, or No.",
    },
    "kn": {
        "deliver": "ತಲುಪಿಸುವ ವಿಳಾಸ: {address}",
        "more": "ಇನ್ನೂ {n} ವಸ್ತುಗಳನ್ನು ಇಲ್ಲಿ ತೋರಿಸಿಲ್ಲ.",
        "fees": "ಇದರಲ್ಲಿ ಡೆಲಿವರಿ ಮತ್ತು ಇತರ ಶುಲ್ಕ {fees} ಸೇರಿದೆ.",
        "order_id": "🧾 ಆರ್ಡರ್ ಐಡಿ: {order_id}",
        "phrase": "ಸುರಕ್ಷಿತ ಪದ: {phrase}",
        "one_item": "{n} ವಸ್ತು",
        "many_items": "{n} ವಸ್ತುಗಳು",
        "readback_head": "🛒 ದಯವಿಟ್ಟು ನಿಮ್ಮ ಆರ್ಡರ್ ಪರಿಶೀಲಿಸಿ:",
        "readback_head_change": "✏ ಆರ್ಡರ್ ಮತ್ತೆ ನಿಮ್ಮ ಬಳಿ ಇದೆ. ಏನು ಸೇರಿಸಬೇಕು, ತೆಗೆಯಬೇಕು ಅಥವಾ "
        "ಬದಲಿಸಬೇಕು ಎಂದು ಹೇಳಿ, ನಂತರ ಮತ್ತೆ ಸರಿ, ಮುಂದುವರಿಸಿ ಒತ್ತಿ:",
        "asker_changing": "{label} ಅವರು ಆರ್ಡರ್ ಬದಲಿಸುತ್ತಿದ್ದಾರೆ. ಮೇಲಿನ ಕಾರ್ಡ್ ಈಗ ಕೆಲಸ ಮಾಡುವುದಿಲ್ಲ. ಹೊಸದು ಬರುತ್ತದೆ.",
        "usual": "(ಎಂದಿನದು)",
        "added_head": "ಸೇರಿಸಿದ್ದು: {added}. ಈಗ {count}, ಒಟ್ಟು {total}.",
        "added_more": "ಮತ್ತು ಇನ್ನೂ {n}",
        "add_items": "ಏನು ಸೇರಿಸಬೇಕು ಎಂದು ಹೇಳಿ ಅಥವಾ ಬರೆಯಿರಿ. ಮೇಲಿನ ವಸ್ತುಗಳು ಹಾಗೇ ಇರುತ್ತವೆ.",
        "add_refused_already": "ಆ ವಸ್ತುಗಳು ಈಗಾಗಲೇ ನಿಮ್ಮ ಆರ್ಡರ್‌ನಲ್ಲಿವೆ. ಏನೂ ಬದಲಾಗಿಲ್ಲ.",
        "add_refused_cap_order": "ಅದನ್ನು ಸೇರಿಸಿದರೆ {cap} ಮಿತಿ ಮೀರುತ್ತದೆ. ಮೇಲಿನ ನಿಮ್ಮ ಆರ್ಡರ್ ಹಾಗೇ ಇದೆ.",
        "add_refused_cap_month": "ಅದನ್ನು ಸೇರಿಸಿದರೆ ಈ ತಿಂಗಳ {cap} ಮಿತಿ ಮೀರುತ್ತದೆ. ಮೇಲಿನ ನಿಮ್ಮ ಆರ್ಡರ್ ಹಾಗೇ ಇದೆ.",
        "add_refused_cap_day": "ಅದನ್ನು ಸೇರಿಸಿದರೆ ಇಂದಿನ {cap} ಮಿತಿ ಮೀರುತ್ತದೆ. ಮೇಲಿನ ನಿಮ್ಮ ಆರ್ಡರ್ ಹಾಗೇ ಇದೆ.",
        "add_refused_other": "ಅದನ್ನು ಸೇರಿಸಲು ಆಗಲಿಲ್ಲ. ಮೇಲಿನ ನಿಮ್ಮ ಆರ್ಡರ್ ಹಾಗೇ ಇದೆ.",
        # TODO(Farzin): total_parent lost its ceiling sentence (UX-A, 2 Dec).
        "total_parent": "ಒಟ್ಟು: {total}",
        "dup_parent": "ಎಚ್ಚರಿಕೆ: ಇದೇ ಆರ್ಡರ್ ಇತ್ತೀಚೆಗೆ ಮಾಡಲಾಗಿದೆ. ಮತ್ತೆ ಬೇಕಿದ್ದರೆ ಮಾತ್ರ {confirm} ಒತ್ತಿ. "
        "ಬೇಡವಾದರೆ {stop} ಒತ್ತಿ.",
        # TODO(Farzin): UX-C put {approver} / {label} in readback_close, sent_head,
        # held_review, waiting, rejected_parent, stopped_kid(_dnp), review_parent,
        # review_dnp_parent, review_stop_parent, and the words approver_word, asker_word.
        "readback_close": "ಸರಿಯಿದ್ದರೆ {confirm} ಒತ್ತಿ. ನಂತರ {approver} ಅವರ ಒಪ್ಪಿಗೆ ಕೇಳಲಾಗುತ್ತದೆ.\n"
        "ಇನ್ನೂ ಸೇರಿಸಲು {add} ಒತ್ತಿ. ಬೇಡವಾದರೆ {stop} ಒತ್ತಿ.",
        "sent_head": "📨 ಒಪ್ಪಿಗೆಗಾಗಿ {approver} ಅವರಿಗೆ ಕಳುಹಿಸಲಾಗಿದೆ:",
        "sent_close": "ಅವರು ಒಪ್ಪುವವರೆಗೆ ಏನೂ ಆರ್ಡರ್ ಆಗುವುದಿಲ್ಲ.\nಬದಲಿಸಲು {change}, ತುರ್ತು ಇದ್ದರೆ "
        "{urgent}, ಅಥವಾ ರದ್ದುಮಾಡಲು {stop} ಒತ್ತಿ.",
        "held_review": "ನಿಮ್ಮ ಆರ್ಡರ್ ಇಟ್ಟುಕೊಂಡಿದ್ದೇನೆ. {approver} ಅವರು ಮೊದಲು ಹಿಂದಿನ ಆರ್ಡರ್ ಅನ್ನು ಅಂಗಡಿ "
        "ಆ್ಯಪ್‌ನಲ್ಲಿ ಪರಿಶೀಲಿಸಬೇಕು. ನಂತರ ಇದನ್ನು ದೃಢಪಡಿಸಲು ಕಳುಹಿಸುತ್ತೇನೆ. ರದ್ದುಮಾಡಲು {stop} ಒತ್ತಿ.",
        "held": "ನಿಮ್ಮ ಆರ್ಡರ್ ಸಾಲಿನಲ್ಲಿದೆ. ನಿಮ್ಮ ಸರದಿ ಬಂದಾಗ ತಿಳಿಸುತ್ತೇನೆ. ರದ್ದುಮಾಡಲು {stop} ಒತ್ತಿ.",
        # TODO(Farzin): check the three one-tap strings: held_self, replace_self,
        # agent_connect_self.
        "held_self": "ನಿಮ್ಮ AI ಮಾಡಿದ ಪಟ್ಟಿ ಸಾಲಿನಲ್ಲಿದೆ. ಅದರ ಸರದಿ ಬಂದಾಗ ಪಟ್ಟಿ ಕಳುಹಿಸುತ್ತೇನೆ. ರದ್ದುಮಾಡಲು {stop} ಒತ್ತಿ.",
        "replace_self": "ನಿಮ್ಮ AI ಒಂದು ಪಟ್ಟಿ ಮಾಡಿದೆ, ಆದರೆ ನಿಮ್ಮ ಅಂಗಡಿ ಕಾರ್ಟ್‌ನಲ್ಲಿ ಈಗಾಗಲೇ {items} "
        "ಇವೆ. ಅದನ್ನು ಈ ಪಟ್ಟಿಯಿಂದ ಬದಲಾಯಿಸಬೇಕೇ? {replace} ಒತ್ತಿದರೆ ನಿಮ್ಮ ಕಾರ್ಟ್ ಮೊದಲು "
        "ಖಾಲಿಯಾಗುತ್ತದೆ. ಹಾಗೆಯೇ ಇರಿಸಲು {not_now} ಒತ್ತಿ.",
        "card_waiting_one": "ಇನ್ನೂ 1 ಆರ್ಡರ್ ಕಾಯುತ್ತಿದೆ.",
        "card_waiting_many": "ಇನ್ನೂ {n} ಆರ್ಡರ್‌ಗಳು ಕಾಯುತ್ತಿವೆ.",
        "waiting": "{approver} ಅವರ ಅಂಗಡಿ ಕಾರ್ಟ್‌ನಲ್ಲಿ ಬೇರೆ ವಸ್ತುಗಳಿವೆ. ಅದನ್ನು ಬದಲಾಯಿಸಲು ಅವರ ಒಪ್ಪಿಗೆ "
        "ಕೇಳಿದ್ದೇನೆ. ಇನ್ನೂ ಏನೂ ಆರ್ಡರ್ ಆಗಿಲ್ಲ. ರದ್ದುಮಾಡಲು {stop} ಒತ್ತಿ.",
        "replace": "{label} ಅವರು ಆರ್ಡರ್ ಮಾಡಲು ಬಯಸಿದ್ದಾರೆ, ಆದರೆ ನಿಮ್ಮ ಅಂಗಡಿ ಕಾರ್ಟ್‌ನಲ್ಲಿ ಈಗಾಗಲೇ "
        "{items} ಇವೆ. ಅದನ್ನು ಅವರ ಆರ್ಡರ್‌ನಿಂದ ಬದಲಾಯಿಸಬೇಕೇ? {replace} ಒತ್ತಿದರೆ ನಿಮ್ಮ ಕಾರ್ಟ್ "
        "ಮೊದಲು ಖಾಲಿಯಾಗುತ್ತದೆ. ಹಾಗೆಯೇ ಇರಿಸಲು {not_now} ಒತ್ತಿ.",
        "card_head": "🛒 {label} ಅವರಿಂದ ಆರ್ಡರ್:",
        "card_head_reminder": "⏰ ನೆನಪಿಡಿ: {label} ಅವರಿಂದ ಆರ್ಡರ್:",
        "card_head_urgent": "⚡ ತುರ್ತು: {label} ಅವರಿಗೆ ಈ ಆರ್ಡರ್ ಬೇಗ ಬೇಕು:",
        "urgent_sent": "ಇದು ತುರ್ತು ಎಂದು {approver} ಅವರಿಗೆ ತಿಳಿಸಿದ್ದೇನೆ. ಅವರು ಒಪ್ಪುವವರೆಗೆ ಏನನ್ನೂ "
        "ಖರೀದಿಸುವುದಿಲ್ಲ. ಕಾಯಲು ಆಗದಿದ್ದರೆ ಅವರಿಗೆ ಕರೆ ಮಾಡಿ.",
        "urgent_again": "ಇದು ತುರ್ತು ಎಂದು {approver} ಅವರಿಗೆ ಈಗಾಗಲೇ ಗೊತ್ತಿದೆ. ಕಾಯಲು ಆಗದಿದ್ದರೆ ಅವರಿಗೆ ಕರೆ ಮಾಡಿ.",
        "urgent_none": "ಒಪ್ಪಿಗೆಗಾಗಿ ಕಾಯುತ್ತಿರುವ ಆರ್ಡರ್ ಇಲ್ಲ. ಮೊದಲು ಬೇಕಾದ್ದನ್ನು ಹೇಳಿ, ನಂತರ ✅ ಸರಿ, ಮುಂದುವರಿಸಿ ಒತ್ತಿ.",
        "still_waiting": "ಇನ್ನೂ {approver} ಅವರಿಗಾಗಿ ಕಾಯುತ್ತಿದೆ. ರದ್ದುಮಾಡಲು {stop} ಒತ್ತಿ.",
        "total_kid": "ಒಟ್ಟು: {total}\nಒಪ್ಪಿದರೆ, ಶುಲ್ಕ ಬದಲಾದರೆ {max} ವರೆಗೆ ಆಗಬಹುದು.",
        "dup_kid": "ಎಚ್ಚರಿಕೆ: ಇದು ಇತ್ತೀಚಿನ ಆರ್ಡರ್‌ನಂತೆಯೇ ಇದೆ. ಎರಡು ಬೇಕಿದ್ದರೆ ಮಾತ್ರ {approve} ಒತ್ತಿ. "
        "ರದ್ದುಮಾಡಲು {reject} ಒತ್ತಿ.",
        "card_close": "{approve} ಒತ್ತಿದರೆ ಅಂಗಡಿಯಲ್ಲಿ ಆರ್ಡರ್ ಆಗುತ್ತದೆ. ನಂತರ UPI ಮೂಲಕ ಪಾವತಿಸಿ.\n"
        "ರದ್ದುಮಾಡಲು {reject} ಒತ್ತಿ.",
        "card_close_store": "{approve}: ಈಗ ಆರ್ಡರ್, ನಂತರ UPI ಪಾವತಿ.\n{open}: ಆ್ಯಪ್‌ನಲ್ಲಿ ಬದಲಿಸಿ.\n"
        "{reject}: ರದ್ದು.",
        "handoff_ready": "🛒 ಈ ಆರ್ಡರ್ ನಿಮ್ಮ ಅಂಗಡಿ ಕಾರ್ಟ್‌ನಲ್ಲಿ ಸಿದ್ಧವಾಗಿದೆ. ಬದಲಾಯಿಸಲು ಮತ್ತು ಪಾವತಿಸಲು ಅಂಗಡಿ ಆ್ಯಪ್ ತೆರೆಯಿರಿ:",
        "handoff_differs": "⚠ ನಿಮ್ಮ ಅಂಗಡಿ ಕಾರ್ಟ್ ಒಪ್ಪಿದ ಪಟ್ಟಿಯಂತೆ ಸರಿಯಾಗಿ ಇಲ್ಲ: {why}. ಇದು ಇನ್ನೂ "
        "ಸಿದ್ಧವಾಗಿಲ್ಲ. ಪಾವತಿಸುವ ಮೊದಲು ಅಂಗಡಿ ಆ್ಯಪ್‌ನಲ್ಲಿ ನೋಡಿ:",
        "handoff_not_ordr": "ಈ ಆರ್ಡರ್ ಅನ್ನು Ordr ಮಾಡುವುದಿಲ್ಲ. ಅಂಗಡಿ ಆ್ಯಪ್‌ನಲ್ಲಿ ನೀವೇ ಪಾವತಿಸಿ.",
        "handoff_warn": "ನಿಮ್ಮ ಅಂಗಡಿ ಕಾರ್ಟ್ ನಿಮ್ಮ ಮನೆಯವರು ಒಪ್ಪಿದ ಪಟ್ಟಿಯಂತೆ ಇಲ್ಲ. {fill} ಒತ್ತಿದರೆ ಇಡೀ "
        "ಕಾರ್ಟ್ ಆ ಪಟ್ಟಿಯಿಂದ ಬದಲಾಗುತ್ತದೆ. ಕಾರ್ಟ್ ಹಾಗೆಯೇ ಇರಿಸಲು {cancel} ಒತ್ತಿ.",
        "handoff_cancelled": "ರದ್ದುಮಾಡಲಾಗಿದೆ. ನಿಮ್ಮ ಅಂಗಡಿ ಕಾರ್ಟ್ ಬದಲಾಗಿಲ್ಲ. ಮೇಲಿನ ಆರ್ಡರ್ ಕಾರ್ಡ್ ಇನ್ನೂ ಕೆಲಸ ಮಾಡುತ್ತದೆ.",
        "handoff_failed": "ಅಂಗಡಿಯಿಂದ ಸರಿಯಾದ ಉತ್ತರ ಬರಲಿಲ್ಲ. ಏನನ್ನೂ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ. ಸ್ವಲ್ಪ ಸಮಯದ ನಂತರ ಮತ್ತೆ ಪ್ರಯತ್ನಿಸಿ.",
        "handed_off": "{approver} ಅವರು ಈ ಆರ್ಡರ್ ಅನ್ನು ಅಂಗಡಿ ಆ್ಯಪ್‌ನಲ್ಲಿ ಪೂರ್ಣಗೊಳಿಸುತ್ತಾರೆ. Ordr "
        "ಇದನ್ನು ಆರ್ಡರ್ ಮಾಡುವುದಿಲ್ಲ.",
        "rejected_parent": "{approver} ಅವರು ಈ ಆರ್ಡರ್ ತಿರಸ್ಕರಿಸಿದ್ದಾರೆ. ಏನನ್ನೂ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ.",
        "rejected_kid": "ನೀವು ಈ ಆರ್ಡರ್ ತಿರಸ್ಕರಿಸಿದ್ದೀರಿ. ಏನನ್ನೂ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ.",
        "stopped_parent": "ನಿಲ್ಲಿಸಲಾಗಿದೆ. ಏನನ್ನೂ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ.",
        "stopped_parent_dnp": "ನಿಲ್ಲಿಸಲಾಗಿದೆ. ಪಾವತಿಸಬೇಡಿ ಎಂದು ನಿಮ್ಮ ಮನೆಯವರಿಗೆ ಹೇಳಲಾಗಿದೆ.",
        "stopped_kid": "{label} ಅವರು ಈ ಆರ್ಡರ್ ನಿಲ್ಲಿಸಿದ್ದಾರೆ. ಏನನ್ನೂ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ.",
        "stopped_kid_dnp": "ಅಂಗಡಿಯಲ್ಲಿ ಆರ್ಡರ್ ಆದ ನಂತರ {label} ಅವರು ಅದನ್ನು ನಿಲ್ಲಿಸಿದ್ದಾರೆ. ಪಾವತಿಸಬೇಡಿ.",
        "blocked_head": "⛔ ಆರ್ಡರ್ ತಡೆಹಿಡಿಯಲಾಗಿದೆ",
        "blocked_now": "ಅಂಗಡಿಯಲ್ಲಿ ಈಗಿನ ಒಟ್ಟು: {total}.",
        "blocked_approved": "ಒಪ್ಪಿದ ಗರಿಷ್ಠ ಮೊತ್ತ: {max}.",
        "blocked_gone": "ಸ್ಟಾಕ್‌ನಲ್ಲಿ ಇಲ್ಲ: {items}.",
        "blocked_close": "ಏನನ್ನೂ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ. ಹಣ ತೆಗೆದುಕೊಂಡಿಲ್ಲ.",
        "blocked_close_money": "ಹಣ ತೆಗೆದುಕೊಂಡಿಲ್ಲ.",
        "expired_parent": "ಈ ಆರ್ಡರ್‌ನ ಸಮಯ ಮುಗಿದಿದೆ, ಆದ್ದರಿಂದ ಏನನ್ನೂ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ. ಇನ್ನೂ ಬೇಕಿದ್ದರೆ ಮತ್ತೆ ಕೇಳಿ.",
        "expired_kid": "ಈ ಆರ್ಡರ್‌ನ ಸಮಯ ಮುಗಿದಿದೆ ಅಥವಾ ಮರುಹೊಂದಿಸಲಾಗಿದೆ, ಆದ್ದರಿಂದ ಇನ್ನು ಒಪ್ಪಲು ಸಾಧ್ಯವಿಲ್ಲ. "
        "ಏನನ್ನೂ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ.",
        "pay_head": "💳 ನಿಮ್ಮ ಆರ್ಡರ್ ಅಂಗಡಿಯಲ್ಲಿ ಆಗಿದೆ. ಪೂರ್ಣಗೊಳಿಸಲು ಪಾವತಿಸಿ.",
        "pay_total": "ಪಾವತಿಸಬೇಕಾದ ಮೊತ್ತ: {total}. ನೀವು ಒಪ್ಪಿದ ಗರಿಷ್ಠ: {max}.",
        "pay_changed": "ಪಾವತಿಸಬೇಕಾದ ಮೊತ್ತ: {total}, ಮೊದಲು {was}. ನೀವು ಒಪ್ಪಿದ ಗರಿಷ್ಠ: {max}.",
        "pay_sim": "ಇದು ಅನುಕರಣೆ (simulated) UPI ಪಾವತಿ. ನಿಜವಾದ ಹಣ ಹೋಗುವುದಿಲ್ಲ.",
        "pay_close": "{pay} ಒತ್ತಿ UPI ಪಿನ್ ಹಾಕಿ.\nಪಾವತಿಸಬಾರದೆಂದರೆ {dont} ಒತ್ತಿ.",
        # TODO(Farzin): check the payment page strings: pay_page, pay_button,
        # receipt_total_page.
        "pay_page": "ಪರೀಕ್ಷಾ ಪಾವತಿ, ನಿಜವಾದ ಹಣ ಇಲ್ಲ. ಇಲ್ಲಿ ಪಾವತಿಸಿ: {url}",
        "pay_button": "💳 {amount} ಪಾವತಿಸಿ",
        "receipt_head": "✅ ಪಾವತಿ ಆಗಿದೆ. ಆರ್ಡರ್ ದೃಢಪಟ್ಟಿದೆ.",
        "receipt_total": "ಪಾವತಿಸಿದ್ದು: {total} (ಅನುಕರಣೆ UPI).",
        "receipt_total_page": "ಪಾವತಿಸಿದ್ದು: {total} (ಅಂಗಡಿಯ ಪಾವತಿ ಪುಟ, ನಿಜವಾದ ಹಣ ಇಲ್ಲ).",
        "unpaid": "ಆರ್ಡರ್‌ಗೆ ಪಾವತಿ ಆಗಿಲ್ಲ, ಮತ್ತು ಅಂಗಡಿ ಅದನ್ನು ಮುಚ್ಚಿದೆ. ಯಾವುದೇ ಪಾವತಿ ಆಗಿಲ್ಲ (ಅನುಕರಣೆ UPI).",
        "review_parent": "⚠ ಈ ಆರ್ಡರ್‌ಗೆ ಏನಾಯಿತು ಎಂದು ನನಗೆ ಖಚಿತವಿಲ್ಲ. ಅದು ಅಂಗಡಿಯಲ್ಲಿ ಆಗಿರಬಹುದು. ಪರಿಶೀಲಿಸಲು "
        "{approver} ಅವರಿಗೆ ಹೇಳಿದ್ದೇನೆ. ಬೇಕಾದ್ದನ್ನು ಈಗಲೂ ಹೇಳಬಹುದು: ಅವರು ಪರಿಶೀಲಿಸುವವರೆಗೆ ಇಟ್ಟುಕೊಳ್ಳುತ್ತೇನೆ.",
        "review_kid": "⚠ ಈ ಆರ್ಡರ್‌ಗೆ ಏನಾಯಿತು ಎಂದು Ordr ಗೆ ಖಚಿತವಿಲ್ಲ. ಅದು ಅಂಗಡಿಯಲ್ಲಿ ಆಗಿರಬಹುದು. ಅಂಗಡಿ "
        "ಆ್ಯಪ್ ನೋಡಿ ಅಥವಾ ಗ್ರಾಹಕ ಸೇವೆಯನ್ನು ಕೇಳಿ. {reviewed} ಒತ್ತುವವರೆಗೆ ಹೊಸ ಆರ್ಡರ್‌ಗಳು ಕಾಯುತ್ತವೆ.",
        "review_no_id": "ಆರ್ಡರ್ ಐಡಿ ತಿಳಿದಿಲ್ಲ.",
        "review_dnp_parent": "⚠ {approver} ಅವರು ಪಾವತಿಸಬಾರದೆಂದು ಆರಿಸಿದರು, ಆದ್ದರಿಂದ ಯಾವುದೇ ಪಾವತಿ ಆಗಿಲ್ಲ. "
        "ಅಂಗಡಿಯಲ್ಲಿ ಆರ್ಡರ್ ಇನ್ನೂ ಪಾವತಿಗಾಗಿ ಕಾಯುತ್ತಿದೆ ಎಂದು ತೋರಿಸಬಹುದು. ಪರಿಶೀಲಿಸಲು {approver} ಅವರಿಗೆ "
        "ಹೇಳಿದ್ದೇನೆ. ಬೇಕಾದ್ದನ್ನು ಈಗಲೂ ಹೇಳಬಹುದು: ಅವರು ಪರಿಶೀಲಿಸುವವರೆಗೆ ಇಟ್ಟುಕೊಳ್ಳುತ್ತೇನೆ.",
        "review_dnp_kid": "⚠ ನೀವು {dont} ಒತ್ತಿದಿರಿ, ಆದ್ದರಿಂದ Ordr ಪಾವತಿಸಿಲ್ಲ. ಅಂಗಡಿಯಲ್ಲಿ ಆರ್ಡರ್ ಇನ್ನೂ "
        "ಪಾವತಿಗಾಗಿ ಕಾಯುತ್ತಿದೆ, ಮತ್ತು Ordr ಅದನ್ನು ರದ್ದು ಮಾಡಲು ಆಗುವುದಿಲ್ಲ. ಅಂಗಡಿ ಆ್ಯಪ್ ನೋಡಿ ಅಥವಾ "
        "ಗ್ರಾಹಕ ಸೇವೆಯನ್ನು ಕೇಳಿ. {reviewed} ಒತ್ತುವವರೆಗೆ ಹೊಸ ಆರ್ಡರ್‌ಗಳು ಕಾಯುತ್ತವೆ.",
        "review_stop_parent": "⚠ ನೀವು ಆರ್ಡರ್ ನಿಲ್ಲಿಸಿದಿರಿ, ಆದ್ದರಿಂದ ಯಾವುದೇ ಪಾವತಿ ಆಗಿಲ್ಲ. ಅಂಗಡಿಯಲ್ಲಿ "
        "ಅದು ಇನ್ನೂ ಪಾವತಿಗಾಗಿ ಕಾಯುತ್ತಿದೆ ಎಂದು ತೋರಿಸಬಹುದು. ಪರಿಶೀಲಿಸಲು {approver} ಅವರಿಗೆ ಹೇಳಿದ್ದೇನೆ. ಬೇಕಾದ್ದನ್ನು "
        "ಈಗಲೂ ಹೇಳಬಹುದು: ಅವರು ಪರಿಶೀಲಿಸುವವರೆಗೆ ಇಟ್ಟುಕೊಳ್ಳುತ್ತೇನೆ.",
        "review_stop_kid": "⚠ ಪಾವತಿಗೆ ಮೊದಲೇ ಆರ್ಡರ್ ನಿಲ್ಲಿಸಲಾಯಿತು, ಆದ್ದರಿಂದ Ordr ಪಾವತಿಸಿಲ್ಲ. ಅಂಗಡಿಯಲ್ಲಿ "
        "ಅದು ಇನ್ನೂ ಪಾವತಿಗಾಗಿ ಕಾಯುತ್ತಿದೆ, ಮತ್ತು Ordr ಅದನ್ನು ರದ್ದು ಮಾಡಲು ಆಗುವುದಿಲ್ಲ. ಅಂಗಡಿ ಆ್ಯಪ್ "
        "ನೋಡಿ ಅಥವಾ ಗ್ರಾಹಕ ಸೇವೆಯನ್ನು ಕೇಳಿ. {reviewed} ಒತ್ತುವವರೆಗೆ ಹೊಸ ಆರ್ಡರ್‌ಗಳು ಕಾಯುತ್ತವೆ.",
        "lang_set": "ಭಾಷೆ ಕನ್ನಡಕ್ಕೆ ಬದಲಾಗಿದೆ. (ಬದಲಾಯಿಸಲು ಭಾಷೆ ಎಂದು ಕಳುಹಿಸಿ.)",
        "choose_voice": "ಪ್ರತಿ ಸಂದೇಶವನ್ನು ಧ್ವನಿ ಸಂದೇಶವಾಗಿಯೂ ಕೇಳಿಸಿಕೊಳ್ಳಲು ಬಯಸುವಿರಾ? {on} ಅಥವಾ {off} ಒತ್ತಿ.",
        "voice_on": "ಧ್ವನಿ ಸಂದೇಶಗಳು ಆನ್ ಆಗಿವೆ. ಪ್ರತಿ ಸಂದೇಶ ಧ್ವನಿ ಸಂದೇಶವಾಗಿಯೂ ಬರುತ್ತದೆ.",
        "voice_off": "ಬರಹ ಮಾತ್ರ. ಧ್ವನಿ ಸಂದೇಶ ಇಲ್ಲ.",
        "voice_on_ready": "ಧ್ವನಿ ಸಂದೇಶಗಳು ಆನ್ ಆಗಿವೆ. ಪ್ರತಿ ಸಂದೇಶ ಧ್ವನಿ ಸಂದೇಶವಾಗಿಯೂ ಬರುತ್ತದೆ. "
        "ಎಲ್ಲವೂ ಸಿದ್ಧವಾಗಿದೆ.\n\nನಿಮಗೆ ಬೇಕಾದ ದಿನಸಿಯನ್ನು ಈಗಲೇ ಧ್ವನಿ ಸಂದೇಶ ಅಥವಾ ಬರಹದಲ್ಲಿ ಕಳುಹಿಸಿ, "
        'ಉದಾಹರಣೆಗೆ: "2 ಪ್ಯಾಕೆಟ್ ಹಾಲು, 5 ಕೆಜಿ ಗೋಧಿ ಹಿಟ್ಟು". ಆರ್ಡರ್ ಆಗುವ ಮೊದಲು {approver} ಅವರು '
        "ಒಪ್ಪಿ ಪಾವತಿಸುತ್ತಾರೆ.",
        "voice_off_ready": "Ordr ಬರಹದಲ್ಲಿ ಮಾತ್ರ ಉತ್ತರಿಸುತ್ತದೆ. ಎಲ್ಲವೂ ಸಿದ್ಧವಾಗಿದೆ.\n\nನಿಮಗೆ ಬೇಕಾದ "
        "ದಿನಸಿಯನ್ನು ಈಗಲೇ ಬರಹ ಅಥವಾ ಧ್ವನಿ ಸಂದೇಶದಲ್ಲಿ ಕಳುಹಿಸಿ, ಉದಾಹರಣೆಗೆ: "
        '"2 ಪ್ಯಾಕೆಟ್ ಹಾಲು, 5 ಕೆಜಿ ಗೋಧಿ ಹಿಟ್ಟು". ಆರ್ಡರ್ ಆಗುವ ಮೊದಲು {approver} ಅವರು ಒಪ್ಪಿ '
        "ಪಾವತಿಸುತ್ತಾರೆ.",
        "add_ask_contact": "ಯಾರನ್ನಾದರೂ ಸೇರಿಸಲು, ಅವರ WhatsApp ಸಂಪರ್ಕವನ್ನು ಇಲ್ಲಿ ಹಂಚಿಕೊಳ್ಳಿ: "
        "+ ಅಥವಾ ಕ್ಲಿಪ್ ಚಿಹ್ನೆ ಒತ್ತಿ, ನಂತರ Contact ಆಯ್ಕೆಮಾಡಿ. ಅವರ ಆರ್ಡರ್‌ಗಳನ್ನು ಒಪ್ಪಿ "
        "ಪಾವತಿಸುವುದು ನೀವೇ ಆಗಿರುತ್ತೀರಿ.",
        "add_ask_label": "Ordr ಅವರನ್ನು ಏನೆಂದು ಕರೆಯಬೇಕು? 15 ನಿಮಿಷದೊಳಗೆ Amma ಅಥವಾ Cook ನಂತಹ ಚಿಕ್ಕ "
        "ಹೆಸರು ಕಳುಹಿಸಿ (ರದ್ದುಮಾಡಲು cancel ಕಳುಹಿಸಿ).",
        "add_cancelled": "ಸರಿ, ರದ್ದುಮಾಡಲಾಗಿದೆ. ಯಾರನ್ನಾದರೂ ಆಹ್ವಾನಿಸಲು ಯಾವಾಗ ಬೇಕಾದರೂ add ಕಳುಹಿಸಿ.",
        "add_send_contact": "ಯಾರನ್ನಾದರೂ ಸೇರಿಸಲು, ಫೋನ್ ಸಂಖ್ಯೆ ಟೈಪ್ ಮಾಡುವ ಬದಲು ಅವರ WhatsApp "
        "ಸಂಪರ್ಕ ಕಾರ್ಡ್ (+ ಅಥವಾ ಕ್ಲಿಪ್ ಚಿಹ್ನೆ -> Contact) ಹಂಚಿಕೊಳ್ಳಿ.",
        "add_bad_label": "ದಯವಿಟ್ಟು 1 ರಿಂದ 40 ಅಕ್ಷರಗಳ ಹೆಸರು ಕಳುಹಿಸಿ.",
        "add_label_taken": "ನಿಮ್ಮ ಮನೆಯಲ್ಲಿ ಈಗಾಗಲೇ ಒಬ್ಬರಿಗೆ ಆ ಹೆಸರಿದೆ. ದಯವಿಟ್ಟು ಬೇರೆ ಹೆಸರು ಕಳುಹಿಸಿ.",
        "add_number_taken": "ಇವರು ಈಗಾಗಲೇ Ordr ನಲ್ಲಿ ಒಂದು ಮನೆಯಲ್ಲಿದ್ದಾರೆ, ಆದ್ದರಿಂದ ಸೇರಿಸಲು ಆಗುವುದಿಲ್ಲ.",
        "add_full": "ನಿಮ್ಮ ಮನೆಯಲ್ಲಿ ಈಗಾಗಲೇ 5 ಜನ ಕೇಳುವವರಿದ್ದಾರೆ. ಮೊದಲು ಯಾರನ್ನಾದರೂ ತೆಗೆಯಲು remove ಎಂದು ಕಳುಹಿಸಿ.",
        "add_no_id": "ಈ ಸಂಪರ್ಕದಿಂದ ಖಾತೆ ಓದಲು ಆಗಲಿಲ್ಲ. ಮೊದಲು Ordr ಗೆ hi ಕಳುಹಿಸಲು ಅವರಿಗೆ ಹೇಳಿ, ನಂತರ "
        "ಅವರ ಸಂಪರ್ಕವನ್ನು ಮತ್ತೆ ಹಂಚಿಕೊಳ್ಳಿ.",
        "invited": "{label} ಅವರನ್ನು ಆಹ್ವಾನಿಸಲಾಗಿದೆ. ಈ Ordr ಚಾಟ್ ಅನ್ನು {label} ಅವರಿಗೆ ಹಂಚಿಕೊಂಡು, "
        "24 ಗಂಟೆಯೊಳಗೆ hi ಕಳುಹಿಸಲು ಹೇಳಿ. ಆಗ ಅವರಿಗೆ Join ಬಟನ್ ಬರುತ್ತದೆ. ಅವರು ಒತ್ತುವವರೆಗೆ ಏನೂ ಬದಲಾಗುವುದಿಲ್ಲ.",
        "joined": "✅ {label} ಅವರು Ordr ಗೆ ಸೇರಿದ್ದಾರೆ. ಅವರು ದಿನಸಿ ಕೇಳಿದಾಗ, ಆರ್ಡರ್ ಅಥವಾ ಪಾವತಿ "
        "ಆಗುವ ಮೊದಲು ನಿಮಗೆ ಇಲ್ಲಿ ಒಪ್ಪಿಗೆ ಕಾರ್ಡ್ ಬರುತ್ತದೆ.",
        "declined": "{label} ಅವರು ಬೇಡ ಎಂದರು, ಆದ್ದರಿಂದ ಸೇರಿಸಿಲ್ಲ. ಮತ್ತೆ ಆಹ್ವಾನಿಸಲು ಯಾವಾಗ ಬೇಕಾದರೂ add ಕಳುಹಿಸಿ.",
        "invite_expired": "{label} ಅವರಿಗೆ ಕಳುಹಿಸಿದ ಆಹ್ವಾನವನ್ನು 24 ಗಂಟೆಯಲ್ಲಿ ಒಪ್ಪಲಿಲ್ಲ, ಆದ್ದರಿಂದ ಅದು "
        "ಮುಗಿದಿದೆ. ಮತ್ತೆ ಪ್ರಯತ್ನಿಸಲು ಅವರ ಸಂಪರ್ಕವನ್ನು ಮತ್ತೆ ಹಂಚಿಕೊಳ್ಳಿ.",
        "remove_choose": "ಯಾರನ್ನು ತೆಗೆಯಬೇಕು? ಅವರ ಹೆಸರು ಒತ್ತಿ. ಅವರ ಆರ್ಡರ್ ತೆರೆದಿದ್ದರೆ, ಅದನ್ನು ನಿಲ್ಲಿಸಲಾಗುತ್ತದೆ.",
        "remove_none": "ತೆಗೆಯಲು ಯಾರೂ ಇಲ್ಲ.",
        "forget_ask": "ನೀವು ಹಿಂದೆ ಆರ್ಡರ್ ಮಾಡಿದ {n} ವಸ್ತುಗಳನ್ನು Ordr ನೆನಪಿಟ್ಟುಕೊಂಡಿದೆ. ಎಲ್ಲವನ್ನೂ ಅಳಿಸಲು "
        "{forget} ಒತ್ತಿ, ಇಲ್ಲವಾದರೆ {keep} ಒತ್ತಿ.",
        "forget_none": "Ordr ನಿಮಗಾಗಿ ಏನನ್ನೂ ನೆನಪಿಟ್ಟುಕೊಂಡಿಲ್ಲ.",
        "choice_tap": "ಒಂದನ್ನು ಒತ್ತಿ. ಯಾವುದೂ ಸರಿ ಇಲ್ಲದಿದ್ದರೆ, {again} ಒತ್ತಿ.",
        "choice_tap_more": "ಒಂದನ್ನು ಒತ್ತಿ, ಇನ್ನಷ್ಟು ಆಯ್ಕೆಗಳಿಗೆ {more} ಒತ್ತಿ, ಅಥವಾ {again} ಒತ್ತಿ.",
        "choice_expired": "ಈ ಆಯ್ಕೆಗಳು ಹಳೆಯದಾಗಿವೆ. ದಯವಿಟ್ಟು ವಸ್ತುವನ್ನು ಮತ್ತೆ ಹೇಳಿ.",
        "forgotten": "ಆಯಿತು. ನಿಮ್ಮ ಎಂದಿನ ವಸ್ತುಗಳನ್ನು Ordr ಮರೆತಿದೆ. ಮುಂದಿನ ಸಲ ಮತ್ತೆ ಕೇಳುತ್ತದೆ.",
        "kept": "ಹಾಗೆಯೇ ಇದೆ. ಏನೂ ಬದಲಾಗಿಲ್ಲ.",
        "reorder_none": "ನಿಮ್ಮಿಂದ ಇನ್ನೂ ಯಾವುದೇ ಪಾವತಿಯಾದ ಆರ್ಡರ್ ಇಲ್ಲ, ಆದ್ದರಿಂದ ಮತ್ತೆ ಮಾಡಲು ಏನೂ ಇಲ್ಲ. "
        "ನಿಮಗೆ ಏನು ಬೇಕು ಎಂದು ಹೇಳಿ.",
        "removed": "{label} ಅವರನ್ನು ತೆಗೆಯಲಾಗಿದೆ. ಅವರ ಸಂದೇಶ ಮತ್ತು ಬಟನ್ ಒತ್ತುವಿಕೆ ಇನ್ನು ಲೆಕ್ಕಕ್ಕಿಲ್ಲ.",
        "agent_connect": "Claude ನಂತಹ AI ಸಹಾಯಕವನ್ನು Ordr ಗೆ ಸಂಪರ್ಕಿಸಬಹುದು. ಅದು ಅಂಗಡಿಯಲ್ಲಿ ಹುಡುಕಿ "
        "ಪಟ್ಟಿ ಮಾಡಬಹುದು. ಅದು ಖರೀದಿಸಲು ಆಗುವುದಿಲ್ಲ: ಪಟ್ಟಿ ಇಲ್ಲಿಗೆ ಬರುತ್ತದೆ, ನೀವು ಒಪ್ಪಬೇಕು, ನಂತರ "
        "ನಿಮ್ಮ ಮನೆಯವರು ಒಪ್ಪಿ ಪಾವತಿಸುತ್ತಾರೆ. ಕೀ ಪಡೆಯಲು {new} ಒತ್ತಿ, ಇಲ್ಲವಾದರೆ {cancel} ಒತ್ತಿ.",
        # TODO(Farzin): one-tap string, see held_self.
        "agent_connect_self": "Claude ನಂತಹ ನಿಮ್ಮದೇ AI ಸಹಾಯಕವನ್ನು Ordr ಗೆ ಸಂಪರ್ಕಿಸಬಹುದು. ಅದು "
        "ಅಂಗಡಿಯಲ್ಲಿ ಹುಡುಕಿ ಪಟ್ಟಿ ಮಾಡಬಹುದು. ಅದು ಖರೀದಿಸಲು ಆಗುವುದಿಲ್ಲ: ಪಟ್ಟಿ ಇಲ್ಲಿಗೆ ಕಾರ್ಡ್ ಆಗಿ "
        "ಬರುತ್ತದೆ, ನಿಮ್ಮ ಒಪ್ಪಿಗೆಯಿಂದ ಮಾತ್ರ ಆರ್ಡರ್ ಆಗುತ್ತದೆ. ನಂತರ ನೀವು UPI ಮೂಲಕ ಪಾವತಿಸುತ್ತೀರಿ. "
        "ಕೀ ಪಡೆಯಲು {new} ಒತ್ತಿ, ಇಲ್ಲವಾದರೆ {cancel} ಒತ್ತಿ.",
        "agent_reconnect": "ನಿಮಗೆ ಈಗಾಗಲೇ AI ಕೀ ಇದೆ. ಹೊಸ ಕೀ ಹಳೆಯದನ್ನು ತಕ್ಷಣ ನಿಲ್ಲಿಸುತ್ತದೆ. ಹೊಸ ಕೀಗೆ "
        "{new} ಒತ್ತಿ, ಇಲ್ಲವಾದರೆ {cancel} ಒತ್ತಿ.",
        "agent_disconnect": "ನಿಮ್ಮ AI ಸಹಾಯಕ ಸಂಪರ್ಕದಲ್ಲಿದೆ. ಅದರ ಕೀ ನಿಲ್ಲಿಸಲು {end} ಒತ್ತಿ, ಇಲ್ಲವಾದರೆ {cancel} ಒತ್ತಿ.",
        "agent_none": "ಯಾವುದೇ AI ಸಹಾಯಕ ಸಂಪರ್ಕದಲ್ಲಿಲ್ಲ.",
        "agent_ended": "ಸಂಪರ್ಕ ತೆಗೆಯಲಾಗಿದೆ. ಹಳೆಯ ಕೀ ಇನ್ನು ಕೆಲಸ ಮಾಡುವುದಿಲ್ಲ.",
        "agent_connected": "{label} ಅವರು Ordr ಗೆ AI ಸಹಾಯಕವನ್ನು ಸಂಪರ್ಕಿಸಿದ್ದಾರೆ. ಅದು {label} ಅವರು "
        "ಒಪ್ಪಲು ಪಟ್ಟಿ ಮಾಡಬಹುದು. ಅದು ಖರೀದಿಸಲು ಆಗುವುದಿಲ್ಲ: ನೀವೇ ಒಪ್ಪಿ ಪಾವತಿಸುತ್ತೀರಿ.",
        "agent_disconnected": "{label} ಅವರು ತಮ್ಮ AI ಸಹಾಯಕದ ಸಂಪರ್ಕ ತೆಗೆದಿದ್ದಾರೆ.",
        "readback_head_agent": "🤖 ನಿಮ್ಮ AI ಮಾಡಿದ ಪಟ್ಟಿ. ಪರಿಶೀಲಿಸಿ:",
        "agent_key": "ನಿಮ್ಮ AI ಕೀ. ಇದನ್ನು ಈ ಒಂದು ಸಲ ಮಾತ್ರ ತೋರಿಸಲಾಗುತ್ತದೆ. ಯಾರೊಂದಿಗೂ ಹಂಚಿಕೊಳ್ಳಬೇಡಿ. "
        "Ordr ಇದನ್ನು ಎಂದಿಗೂ ಕೇಳುವುದಿಲ್ಲ.",
        "agent_key_url": "Ordr ನ AI ವಿಳಾಸ: {url}",
        "agent_key_no_url": "AI ವಿಳಾಸಕ್ಕಾಗಿ Ordr ಹೊಂದಿಸಿದವರನ್ನು ಕೇಳಿ.",
        "agent_key_end": "ಈ ಕೀ ನಿಲ್ಲಿಸಲು ಕಳುಹಿಸಿ: disconnect AI",
        "join_invite": "{approver} ಅವರು ನಿಮ್ಮನ್ನು {label} ಎಂದು Ordr ಗೆ ಸೇರಿಸಿದ್ದಾರೆ. ನೀವು ಇಲ್ಲಿ "
        "ಧ್ವನಿ ಸಂದೇಶ ಅಥವಾ ಬರಹದಲ್ಲಿ ದಿನಸಿ ಕೇಳಬಹುದು. ಆರ್ಡರ್ ಆಗುವ ಮೊದಲು {approver} ಅವರೇ ಒಪ್ಪಿ "
        "ಪಾವತಿಸುತ್ತಾರೆ. ಸೇರಲು Join ಒತ್ತಿ, ಬೇಡವಾದರೆ No ಒತ್ತಿ.",
        "join_invite_kid": "{approver} ಅವರು ನಿಮ್ಮನ್ನು ಬ್ಯಾಕಪ್ ಒಪ್ಪಿಗೆದಾರರಾಗಿ ({label}) Ordr ಗೆ "
        "ಸೇರಿಸಲು ಬಯಸಿದ್ದಾರೆ. {approver} ಉತ್ತರಿಸದಿದ್ದಾಗ, ಮನೆಯವರು ಆರ್ಡರ್ ಅನ್ನು ಒಪ್ಪಿ ಪಾವತಿಸಲು "
        "ನಿಮಗೆ ಕಳುಹಿಸಬಹುದು. ಸೇರಲು Join ಒತ್ತಿ, ಬೇಡವಾದರೆ No ಒತ್ತಿ.",
    },
}

# Delivery tracking (PRD v1.5 s. 9C). The stage and minutes come from the store, the item names
# from the saved quote. `track_*` answers "where is my order".
T["en"].update(
    {
        "track_PLACED": "Your order is confirmed. The store is packing it.",
        "track_PACKED": "Your order is packed. It will leave the store soon.",
        "track_OUT_FOR_DELIVERY": "Your order is on the way.",
        "track_OUT_FOR_DELIVERY_eta": "Your order is on the way. About {n} minutes left.",
        "track_DELIVERED": "Your order has been delivered.",
        "track_items": "Items: {items}.",
        "track_more": "{items} and {n} more",
        "line_PLACED": "confirmed",
        "line_PACKED": "packed",
        "line_OUT_FOR_DELIVERY": "out for delivery",
        "line_OUT_FOR_DELIVERY_eta": "out for delivery, about {n} min left",
        "line_DELIVERED": "delivered",
        "track_line": "Order from {label}: {stage}.",
        "track_none": "You have no order on the way.",
        "track_unknown": "I could not check the store just now. Please ask again in a minute.",
        "track_fallback": (
            "Your order ({order_id}, confirmed {minutes} min ago) is at the store. "
            "Live tracking is not available right now. Check the store app or ask again soon."
        ),
        "track_detail": "Store update: {detail}",
        # Daily nudge (PRD v1.5 s. 9E / 11A).
        "nudge_ask": (
            "Need {items} today? Tap {yes} to build your order, {add} to add more, or {no}."
        ),
        "nudge_no": "Okay, nothing ordered today.",
        "nudge_unavailable": (
            "I could not build your usual order right now. Tell me what you need today."
        ),
        "nudge_and": "{a} and {b}",
        "ad_tag": "Ad",
        "ad_spoken": "sponsored",
        # Backup approver (Phase 3)
        "switched_away": "{label} sent this order to {backup}. The card above no longer works.",
        "switched_to_backup": (
            "Sent to {backup} for approval. Nothing is ordered until they approve."
        ),
        "choose_approver": "Who should approve your orders by default? Tap their name.",
        "approver_set": "Okay. Your orders will go to {approver} first.",
        "approver_only_one": "Your family has one approver right now: {approver}.",
        # Opt-in Emergency COD (Phase 4)
        "emergency_cod_offer": (
            "No approver has answered yet. Because your order ({total}) is under the "
            "emergency cash limit ({cap}), you can tap {cod} to pay cash at the door, or {stop}."
        ),
        "receipt_cod_head": "✅ Order confirmed (Cash on Delivery). Pay cash at the door.",
        "receipt_cod_total": "Cash to pay at delivery: {total}.",
        "approver_cod_alert": (
            "Alert: {label} placed an emergency Cash on Delivery order ({order_id}) for {total} "
            "because no approver responded in time. No online payment was taken."
        ),
        # Custom daily routine (Phase 5)
        "daily_empty": (
            "You have no daily list saved yet. Say something like 'set 2 milk and 1 bread as "
            "my daily order' to create one."
        ),
        "daily_menu": "Your daily list: {items}. Schedule: {cadence} at {hour}.",
        "daily_confirm": "Save {items} as your daily list? Tap {save} or {cancel}.",
        "daily_pick_cadence": "How often should I ask about your daily list?",
        "daily_pick_time": "What time should I ask about your daily list?",
        "daily_saved": "Saved your daily list ({cadence} at {hour}).",
        "daily_cleared": "Cleared your daily list.",
        "cadence_daily": "Every day",
        "cadence_weekdays": "Weekdays",
        "cadence_off": "Paused",
    }
)
# TODO(Farzin): check every Kannada tracking string below.
T["kn"].update(
    {
        "track_PLACED": "ನಿಮ್ಮ ಆರ್ಡರ್ ದೃಢಪಟ್ಟಿದೆ. ಅಂಗಡಿಯವರು ಪ್ಯಾಕ್ ಮಾಡುತ್ತಿದ್ದಾರೆ.",
        "track_PACKED": "ನಿಮ್ಮ ಆರ್ಡರ್ ಪ್ಯಾಕ್ ಆಗಿದೆ. ಸ್ವಲ್ಪ ಹೊತ್ತಿನಲ್ಲಿ ಅಂಗಡಿಯಿಂದ ಹೊರಡುತ್ತದೆ.",
        "track_OUT_FOR_DELIVERY": "ನಿಮ್ಮ ಆರ್ಡರ್ ದಾರಿಯಲ್ಲಿದೆ.",
        "track_OUT_FOR_DELIVERY_eta": "ನಿಮ್ಮ ಆರ್ಡರ್ ದಾರಿಯಲ್ಲಿದೆ. ಸುಮಾರು {n} ನಿಮಿಷ ಉಳಿದಿದೆ.",
        "track_DELIVERED": "ನಿಮ್ಮ ಆರ್ಡರ್ ತಲುಪಿದೆ.",
        "track_items": "ವಸ್ತುಗಳು: {items}.",
        "track_more": "{items} ಮತ್ತು ಇನ್ನೂ {n}",
        "line_PLACED": "ದೃಢಪಟ್ಟಿದೆ",
        "line_PACKED": "ಪ್ಯಾಕ್ ಆಗಿದೆ",
        "line_OUT_FOR_DELIVERY": "ದಾರಿಯಲ್ಲಿದೆ",
        "line_OUT_FOR_DELIVERY_eta": "ದಾರಿಯಲ್ಲಿದೆ, ಸುಮಾರು {n} ನಿಮಿಷ ಉಳಿದಿದೆ",
        "line_DELIVERED": "ತಲುಪಿದೆ",
        "track_line": "{label} ಅವರ ಆರ್ಡರ್: {stage}.",
        "track_none": "ನಿಮ್ಮ ಯಾವುದೇ ಆರ್ಡರ್ ದಾರಿಯಲ್ಲಿ ಇಲ್ಲ.",
        "track_unknown": "ಈಗ ಅಂಗಡಿಯಿಂದ ಮಾಹಿತಿ ಸಿಗಲಿಲ್ಲ. ಒಂದು ನಿಮಿಷದ ನಂತರ ಮತ್ತೆ ಕೇಳಿ.",
        "track_fallback": (
            "ನಿಮ್ಮ ಆರ್ಡರ್ ({order_id}, {minutes} ನಿಮಿಷದ ಹಿಂದೆ ದೃಢಪಟ್ಟಿದೆ) ಅಂಗಡಿಯಲ್ಲಿದೆ. "
            "ಲೈವ್ ಟ್ರ್ಯಾಕಿಂಗ್ ಈಗ ಲಭ್ಯವಿಲ್ಲ. ಅಂಗಡಿ ಆ್ಯಪ್ ನೋಡಿ ಅಥವಾ ಒಂದು ನಿಮಿಷದ ನಂತರ ಮತ್ತೆ ಕೇಳಿ."
        ),
        "track_detail": "ಅಂಗಡಿ ಮಾಹಿತಿ: {detail}",
        # TODO(Farzin): check daily nudge Kannada strings (PRD v1.5 s. 9E).
        "nudge_ask": "ಇಂದು {items} ಬೇಕೇ? ಆರ್ಡರ್ ಮಾಡಲು {yes}, ಇನ್ನಷ್ಟು ಸೇರಿಸಲು {add}, ಅಥವಾ {no} ಒತ್ತಿ.",
        "nudge_no": "ಸರಿ, ಇಂದು ಏನನ್ನೂ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ.",
        "nudge_unavailable": "ಈಗ ನಿಮ್ಮ ಎಂದಿನ ಆರ್ಡರ್ ಮಾಡಲು ಆಗಲಿಲ್ಲ. ಇಂದು ನಿಮಗೆ ಏನು ಬೇಕು ಎಂದು ಹೇಳಿ.",
        "nudge_and": "{a} ಮತ್ತು {b}",
        # TODO(Farzin): check Kannada sponsored pick labels (PRD v1.5 s. 9E).
        "ad_tag": "ಜಾಹೀರಾತು",
        "ad_spoken": "ಪ್ರಾಯೋಜಿತ",
        # Backup approver (Phase 3)
        "switched_away": "{label} ಈ ಆರ್ಡರ್ ಅನ್ನು {backup} ಅವರಿಗೆ ಕಳುಹಿಸಿದ್ದಾರೆ. ಮೇಲಿನ ಕಾರ್ಡ್ ಈಗ ಕೆಲಸ ಮಾಡುವುದಿಲ್ಲ.",
        "switched_to_backup": "ಒಪ್ಪಿಗೆಗಾಗಿ {backup} ಅವರಿಗೆ ಕಳುಹಿಸಲಾಗಿದೆ. ಅವರು ಒಪ್ಪುವವರೆಗೆ ಆರ್ಡರ್ ಆಗುವುದಿಲ್ಲ.",
        "choose_approver": "ನಿಮ್ಮ ಆರ್ಡರ್‌ಗಳಿಗೆ ಯಾರು ಮೊದಲು ಒಪ್ಪಿಗೆ ನೀಡಬೇಕು? ಅವರ ಹೆಸರು ಒತ್ತಿ.",
        "approver_set": "ಸರಿ. ನಿಮ್ಮ ಆರ್ಡರ್‌ಗಳು ಮೊದಲು {approver} ಅವರಿಗೆ ಹೋಗುತ್ತವೆ.",
        "approver_only_one": "ನಿಮ್ಮ ಮನೆಯಲ್ಲಿ ಈಗ ಒಬ್ಬರೇ ಒಪ್ಪಿಗೆದಾರರಿದ್ದಾರೆ: {approver}.",
        # Opt-in Emergency COD (Phase 4)
        "emergency_cod_offer": (
            "ಇನ್ನೂ ಯಾರೂ ಒಪ್ಪಿಗೆ ನೀಡಿಲ್ಲ. ನಿಮ್ಮ ಆರ್ಡರ್ ({total}) ತುರ್ತು ನಗದು ಮಿತಿ ({cap}) ಒಳಗಿದೆ. "
            "ಮನೆಬಾಗಿಲಲ್ಲಿ ನಗದು ನೀಡಲು {cod} ಒತ್ತಿ, ಅಥವಾ {stop} ಒತ್ತಿ."
        ),
        "receipt_cod_head": "✅ ಆರ್ಡರ್ ದೃಢಪಟ್ಟಿದೆ (ನಗದು ಪಾವತಿ). ಮನೆಬಾಗಿಲಲ್ಲಿ ನಗದು ನೀಡಿ.",
        "receipt_cod_total": "ಡೆಲಿವರಿಯಲ್ಲಿ ನೀಡಬೇಕಾದ ನಗದು: {total}.",
        "approver_cod_alert": (
            "ಎಚ್ಚರಿಕೆ: ಯಾರೂ ಉತ್ತರಿಸದ ಕಾರಣ {label} ತುರ್ತು ನಗದು ಆರ್ಡರ್ ({order_id}, {total}) ಮಾಡಿದ್ದಾರೆ. "
            "ಆನ್‌ಲೈನ್ ಪಾವತಿ ಆಗಿಲ್ಲ."
        ),
        # Custom daily routine (Phase 5)
        "daily_empty": "ನಿಮ್ಮ ದೈನಂದಿನ ಪಟ್ಟಿ ಇನ್ನೂ ಇಲ್ಲ. '2 ಹಾಲು ಮತ್ತು 1 ಬ್ರೆಡ್ ದೈನಂದಿನ ಪಟ್ಟಿಗೆ ಸೇರಿಸಿ' ಎಂದು ಹೇಳಿ.",
        "daily_menu": "ನಿಮ್ಮ ದೈನಂದಿನ ಪಟ್ಟಿ: {items}. ವೇಳಾಪಟ್ಟಿ: {cadence}, {hour}.",
        "daily_confirm": "{items} ಅನ್ನು ದೈನಂದಿನ ಪಟ್ಟಿಯಾಗಿ ಉಳಿಸಬೇಕೇ? {save} ಅಥವಾ {cancel} ಒತ್ತಿ.",
        "daily_pick_cadence": "ದೈನಂದಿನ ಪಟ್ಟಿ ಎಷ್ಟು ಸಲ ಕೇಳಬೇಕು?",
        "daily_pick_time": "ದೈನಂದಿನ ಪಟ್ಟಿ ಯಾವ ಸಮಯಕ್ಕೆ ಕೇಳಬೇಕು?",
        "daily_saved": "ದೈನಂದಿನ ಪಟ್ಟಿ ಉಳಿಸಲಾಗಿದೆ ({cadence}, {hour}).",
        "daily_cleared": "ದೈನಂದಿನ ಪಟ್ಟಿ ಅಳಿಸಲಾಗಿದೆ.",
        "cadence_daily": "ಪ್ರತಿದಿನ",
        "cadence_weekdays": "ವಾರದ ದಿನಗಳು",
        "cadence_off": "ನಿಲ್ಲಿಸಲಾಗಿದೆ",
    }
)


# The approver's view of the askers' daily lists (gate.routines). Taps only (rule 2).
# TODO(Farzin): check every Kannada string in this block.
T["en"].update(
    {
        "routines_head": "Daily lists:",
        "routine_line": "{label}: {items}. {cadence} at {hour}.",
        "routine_line_none": "{label}: no daily list.",
        "routines_pick": "Tap a name to change or pause their list.",
        "routines_none": "No askers yet. Add one first.",
        "routine_none_for": "{label} has no daily list yet. {label} can say daily to make one.",
        "daily_menu_for": "Daily list of {label}: {items}. Schedule: {cadence} at {hour}.",
        "daily_pick_cadence_for": "How often should I ask {label} about the daily list?",
        "daily_pick_time_for": "What time should I ask {label} about the daily list?",
        "daily_saved_for": "Saved the daily list of {label} ({cadence} at {hour}).",
        "daily_cleared_for": "Cleared the daily list of {label}.",
        "daily_changed_by": "{approver} changed your daily list: {cadence} at {hour}.",
        "daily_cleared_by": "{approver} cleared your daily list.",
    }
)
T["kn"].update(
    {
        "routines_head": "ದೈನಂದಿನ ಪಟ್ಟಿಗಳು:",
        "routine_line": "{label}: {items}. {cadence}, {hour}.",
        "routine_line_none": "{label}: ದೈನಂದಿನ ಪಟ್ಟಿ ಇಲ್ಲ.",
        "routines_pick": "ಪಟ್ಟಿ ಬದಲಾಯಿಸಲು ಅಥವಾ ನಿಲ್ಲಿಸಲು ಹೆಸರು ಒತ್ತಿ.",
        "routines_none": "ಇನ್ನೂ ಯಾರೂ ಕೇಳುವವರಿಲ್ಲ. ಮೊದಲು ಒಬ್ಬರನ್ನು ಸೇರಿಸಿ.",
        "routine_none_for": "{label} ಅವರಿಗೆ ಇನ್ನೂ ದೈನಂದಿನ ಪಟ್ಟಿ ಇಲ್ಲ. ಮಾಡಲು ಅವರು ದೈನಂದಿನ ಪಟ್ಟಿ ಎಂದು ಹೇಳಬಹುದು.",
        "daily_menu_for": "{label} ಅವರ ದೈನಂದಿನ ಪಟ್ಟಿ: {items}. ವೇಳಾಪಟ್ಟಿ: {cadence}, {hour}.",
        "daily_pick_cadence_for": "{label} ಅವರಿಗೆ ದೈನಂದಿನ ಪಟ್ಟಿ ಎಷ್ಟು ಸಲ ಕೇಳಬೇಕು?",
        "daily_pick_time_for": "{label} ಅವರಿಗೆ ದೈನಂದಿನ ಪಟ್ಟಿ ಯಾವ ಸಮಯಕ್ಕೆ ಕೇಳಬೇಕು?",
        "daily_saved_for": "{label} ಅವರ ದೈನಂದಿನ ಪಟ್ಟಿ ಉಳಿಸಲಾಗಿದೆ ({cadence}, {hour}).",
        "daily_cleared_for": "{label} ಅವರ ದೈನಂದಿನ ಪಟ್ಟಿ ಅಳಿಸಲಾಗಿದೆ.",
        "daily_changed_by": "{approver} ನಿಮ್ಮ ದೈನಂದಿನ ಪಟ್ಟಿ ಬದಲಾಯಿಸಿದ್ದಾರೆ: {cadence}, {hour}.",
        "daily_cleared_by": "{approver} ನಿಮ್ಮ ದೈನಂದಿನ ಪಟ್ಟಿ ಅಳಿಸಿದ್ದಾರೆ.",
    }
)

# "Where is my order" before payment, or after an order ended without one, and "my settings"
# (PRD v1.5 s. 9E). From the gate's own state and the household's saved data, never the model.
T["en"].update(
    {
        "state_held": "Your order is in line. It goes to {approver} after the order before it.",
        "state_cart_wait": "Your order is waiting for {approver} to make room in the store cart.",
        "state_confirm": "Your order is ready but not sent yet. Check it above and tap Confirm.",
        "state_approve_wait": "Your order is with {approver}. They have not approved it yet.",
        "state_pay_wait": "{approver} approved your order. Payment is the next step.",
        "state_rejected": "{approver} did not approve your last order. Nothing was ordered.",
        "state_unpaid": "{approver} did not pay for your last order. Nothing was charged.",
        "state_expired": "Your last order timed out before it was approved. Nothing was ordered.",
        "state_stopped": "You stopped your last order. Nothing was ordered.",
        "state_review": "{approver} is checking your last order in the store app.",
        "state_handed": "{approver} took over your last order in the store app.",
        "settings_head": "⚙️ Your settings",
        "settings_name": "• Name: {label} ({role})",
        "role_parent": "orders",
        "role_kid": "approves and pays",
        "settings_lang": "• Language: {language}",
        "settings_voice": "• Voice notes: {voice}",
        "voice_on_word": "on",
        "voice_off_word": "off",
        "settings_approver": "• Approver: {approver}",
        "settings_address": "• Address: {address}",
        "settings_caps": "• Limit per order: {order_cap}\n• Left this month: {month_left}",
        "settings_change": "Send language, voice or help to change settings. The delivery address "
        "is managed by {approver} in the store app.",
        "settings_change_kid": "Send language, voice, limits or help to change settings. Change "
        "the delivery address in the store app.",
    }
)
# TODO(Farzin): check every Kannada string below.
T["kn"].update(
    {
        "state_held": "ನಿಮ್ಮ ಆರ್ಡರ್ ಸಾಲಿನಲ್ಲಿದೆ. ಹಿಂದಿನ ಆರ್ಡರ್ ಮುಗಿದ ನಂತರ {approver} ಅವರಿಗೆ ಹೋಗುತ್ತದೆ.",
        "state_cart_wait": "ಅಂಗಡಿಯ ಕಾರ್ಟ್ ಖಾಲಿ ಮಾಡಲು ನಿಮ್ಮ ಆರ್ಡರ್ {approver} ಅವರಿಗಾಗಿ ಕಾಯುತ್ತಿದೆ.",
        "state_confirm": "ನಿಮ್ಮ ಆರ್ಡರ್ ಸಿದ್ಧವಾಗಿದೆ, ಆದರೆ ಇನ್ನೂ ಕಳುಹಿಸಿಲ್ಲ. ಮೇಲೆ ನೋಡಿ ಸರಿ, ಮುಂದುವರಿಸಿ ಒತ್ತಿ.",
        "state_approve_wait": "ನಿಮ್ಮ ಆರ್ಡರ್ {approver} ಅವರ ಬಳಿ ಇದೆ. ಅವರು ಇನ್ನೂ ಒಪ್ಪಿಲ್ಲ.",
        "state_pay_wait": "{approver} ನಿಮ್ಮ ಆರ್ಡರ್ ಒಪ್ಪಿದ್ದಾರೆ. ಮುಂದೆ ಪಾವತಿ.",
        "state_rejected": "{approver} ನಿಮ್ಮ ಹಿಂದಿನ ಆರ್ಡರ್ ಒಪ್ಪಲಿಲ್ಲ. ಏನನ್ನೂ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ.",
        "state_unpaid": "{approver} ನಿಮ್ಮ ಹಿಂದಿನ ಆರ್ಡರ್‌ಗೆ ಪಾವತಿಸಲಿಲ್ಲ. ಹಣ ಕಡಿತವಾಗಿಲ್ಲ.",
        "state_expired": "ಒಪ್ಪಿಗೆ ಸಿಗುವ ಮೊದಲೇ ನಿಮ್ಮ ಹಿಂದಿನ ಆರ್ಡರ್ ಸಮಯ ಮೀರಿತು. ಏನನ್ನೂ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ.",
        "state_stopped": "ನೀವು ಹಿಂದಿನ ಆರ್ಡರ್ ನಿಲ್ಲಿಸಿದ್ದೀರಿ. ಏನನ್ನೂ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ.",
        "state_review": "{approver} ನಿಮ್ಮ ಹಿಂದಿನ ಆರ್ಡರ್ ಅನ್ನು ಅಂಗಡಿ ಆ್ಯಪ್‌ನಲ್ಲಿ ಪರಿಶೀಲಿಸುತ್ತಿದ್ದಾರೆ.",
        "state_handed": "{approver} ನಿಮ್ಮ ಹಿಂದಿನ ಆರ್ಡರ್ ಅನ್ನು ಅಂಗಡಿ ಆ್ಯಪ್‌ನಲ್ಲಿ ತಾವೇ ನೋಡಿಕೊಳ್ಳುತ್ತಿದ್ದಾರೆ.",
        "settings_head": "⚙️ ನಿಮ್ಮ ಸೆಟ್ಟಿಂಗ್‌ಗಳು",
        "settings_name": "• ಹೆಸರು: {label} ({role})",
        "role_parent": "ಆರ್ಡರ್ ಮಾಡುತ್ತಾರೆ",
        "role_kid": "ಒಪ್ಪಿ ಪಾವತಿಸುತ್ತಾರೆ",
        "settings_lang": "• ಭಾಷೆ: {language}",
        "settings_voice": "• ಧ್ವನಿ ಸಂದೇಶ: {voice}",
        "voice_on_word": "ಆನ್",
        "voice_off_word": "ಆಫ್",
        "settings_approver": "• ಒಪ್ಪುವವರು: {approver}",
        "settings_address": "• ವಿಳಾಸ: {address}",
        "settings_caps": "• ಒಂದು ಆರ್ಡರ್ ಮಿತಿ: {order_cap}\n• ಈ ತಿಂಗಳು ಉಳಿದಿದೆ: {month_left}",
        "settings_change": "ಸೆಟ್ಟಿಂಗ್ ಬದಲಾಯಿಸಲು ಭಾಷೆ, ಧ್ವನಿ ಅಥವಾ ಸಹಾಯ ಕಳುಹಿಸಿ. ವಿತರಣಾ ವಿಳಾಸವನ್ನು "
        "{approver} ಅವರು ಅಂಗಡಿ ಆ್ಯಪ್‌ನಲ್ಲಿ ಬದಲಾಯಿಸುತ್ತಾರೆ.",
        "settings_change_kid": "ಸೆಟ್ಟಿಂಗ್ ಬದಲಾಯಿಸಲು ಭಾಷೆ, ಧ್ವನಿ, ಮಿತಿ ಅಥವಾ ಸಹಾಯ ಕಳುಹಿಸಿ. "
        "ವಿತರಣಾ ವಿಳಾಸವನ್ನು ಅಂಗಡಿ ಆ್ಯಪ್‌ನಲ್ಲಿ ಬದಲಾಯಿಸಿ.",
    }
)

# After delivery (PRD v1.5 s. 9D). Item names and packs come from the saved quote (store data),
# the reason is a fixed code, and "{label} said" is the asker's own voice note, filtered.
T["en"].update(
    {
        "arrival_ask": "📦 Your order has arrived. Items: {items}.\nDid everything arrive?",
        "arrival_ok": "✅ {label} says everything arrived.",
        "arrival_thanks": "Thank you. I told {approver}.",
        "problem_which": "Which item has a problem?",
        "problem_why": "What is wrong with {item}?",
        "problem_extra": "Send a voice note or photo if you want, or tap {send}.",
        "problem_sent": "I sent this to {approver}: {item}, {reason}. "
        "{approver} will take it up with the store.",
        "problem_note_blocked": "Your voice note was not passed on: it had a number, link or "
        "PIN word.",
        "problem_report": "⚠ Problem from {label}: {item}, {reason}.",
        "problem_said": '{label} said: "{said}"',
        "problem_said_blocked": "{label} sent a voice note. It is not shown: it had a number, "
        "link or PIN word.",
        "problem_photo": "📷 {label} sent the photo above.",
        "problem_link": "Report it to the store here:",
        "problem_no_link": "Please report it in the store app.",
        "problem_not_ordr": "Ordr does not contact the store or move money. You paid, so any "
        "refund comes back to you.",
        "problem_noted": "{approver} has seen your report.",
        "problem_none": "I could not find an order delivered in the last 2 days.",
        "report_store": "🛒 Report to store",
        "reviewed_ok": "Thank you for checking. Orders work again: any order that was "
        "waiting is being prepared now.",
        "limits_head": "💰 Your limits",
        "limits_new_head": "💰 New limits",
        "limits_order": "• Per order: up to {amount}",
        "limits_month": "• Per month: up to {amount}",
        "limits_day": "• Per day: up to {amount}",
        "limits_day_off": "• Per day: no limit",
        "limits_reminder": "• Reminder: after {n} min",
        "limits_bad_reminder_range": "The reminder can be 5 to 30 minutes. Nothing changed.",
        "limits_cod_on": "• Emergency cash: up to {amount} (once/day, after Urgent)",
        "limits_cod_off": "• Emergency cash: off",
        "limits_backup_yes": "• Backup approver: added",
        "limits_backup_no": '• Backup approver: none (send "add backup")',
        "limits_how": "To change a limit, send:\n"
        "• order cap 2000\n"
        "• day cap 1000 (or day off)\n"
        "• month cap 8000\n"
        "• cash cap 300 (or cash off)\n"
        "• reminder 15\n\n"
        "Nothing changes until you tap ✅ Save.",
        "limits_confirm": "Tap {save} to use these, or {cancel} to keep the old ones.",
        "limits_saved_head": "✅ Saved. Your limits now:",
        "limits_kept": "Nothing changed. Your limits are as before.",
        "limits_bad_range": "That amount is outside what Ordr allows: {low} to {high}. Nothing "
        "changed.",
        "limits_bad_month_below_order": "The monthly limit cannot be below the per-order limit. "
        "Nothing changed.",
        "limits_bad_cod_above_order": "Cash on delivery cannot be above the per-order limit. "
        "Nothing changed.",
        "backup_ask_contact": "Share the backup approver's contact here. They get a Join button. "
        "If you do not answer an order, the asker can send it to them.",
        "backup_full": 'This family already has two approvers. Send "remove" first to change one.',
        "backup_invited": "I have invited {label} as the backup approver. Share this Ordr chat "
        "with {label} and ask them to send hi within 24 hours to get the Join button. They "
        "approve and pay from their own store account.",
        "edit_how": "To change {label}'s order, tap {open} on the card above and edit "
        "the cart in the store app, then pay there. Or tap {reject} and ask {label} to tap "
        "{change}. Ordr never changes an order from typed words.",
        "edit_how_no_store": "To change {label}'s order, tap {reject} on the card above and "
        "ask {label} to tap {change}. Ordr never changes an order from typed words.",
        "open_store_link": "🛒 Open in store",
        "review_link": "Open the order in the store app:",
        "why_missing": "missing",
        "why_wrong_item": "wrong item",
        "why_damaged": "damaged or expired",
        "why_other": "other problem",
        "rbtn_missing": "❌ Missing",
        "rbtn_wrong_item": "🔄 Wrong item",
        "rbtn_damaged": "🥀 Damaged/expired",
        "rbtn_other": "💬 Other",
    }
)
# TODO(Farzin): check every Kannada after-delivery string below, and the four button labels.
T["kn"].update(
    {
        "arrival_ask": "📦 ನಿಮ್ಮ ಆರ್ಡರ್ ತಲುಪಿದೆ. ವಸ್ತುಗಳು: {items}.\nಎಲ್ಲವೂ ಸರಿಯಾಗಿ ಬಂತೇ?",
        "arrival_ok": "✅ ಎಲ್ಲವೂ ಸರಿಯಾಗಿ ಬಂತು ಎಂದು {label} ಹೇಳಿದ್ದಾರೆ.",
        "arrival_thanks": "ಧನ್ಯವಾದ. {approver} ಅವರಿಗೆ ತಿಳಿಸಿದ್ದೇನೆ.",
        "problem_which": "ಯಾವ ವಸ್ತುವಿನಲ್ಲಿ ಸಮಸ್ಯೆ ಇದೆ?",
        "problem_why": "{item}: ಏನು ಸಮಸ್ಯೆ?",
        "problem_extra": "ಬೇಕಿದ್ದರೆ ಧ್ವನಿ ಸಂದೇಶ ಅಥವಾ ಫೋಟೋ ಕಳುಹಿಸಿ, ಅಥವಾ {send} ಒತ್ತಿ.",
        "problem_sent": "ಇದನ್ನು {approver} ಅವರಿಗೆ ಕಳುಹಿಸಿದ್ದೇನೆ: {item}, {reason}. "
        "{approver} ಅಂಗಡಿಯೊಂದಿಗೆ ಮಾತನಾಡುತ್ತಾರೆ.",
        "problem_note_blocked": "ನಿಮ್ಮ ಧ್ವನಿ ಸಂದೇಶದಲ್ಲಿ ಸಂಖ್ಯೆ, ಲಿಂಕ್ ಅಥವಾ ಪಿನ್ ಪದ ಇದ್ದುದರಿಂದ ಅದನ್ನು ಕಳುಹಿಸಿಲ್ಲ.",
        "problem_report": "⚠ {label} ಅವರಿಂದ ಸಮಸ್ಯೆ: {item}, {reason}.",
        "problem_said": '{label} ಹೇಳಿದ್ದು: "{said}"',
        "problem_said_blocked": "{label} ಧ್ವನಿ ಸಂದೇಶ ಕಳುಹಿಸಿದ್ದರು. ಅದರಲ್ಲಿ ಸಂಖ್ಯೆ, ಲಿಂಕ್ ಅಥವಾ "
        "ಪಿನ್ ಪದ ಇದ್ದುದರಿಂದ ತೋರಿಸಿಲ್ಲ.",
        "problem_photo": "📷 {label} ಮೇಲಿನ ಫೋಟೋ ಕಳುಹಿಸಿದ್ದಾರೆ.",
        "problem_link": "ಅಂಗಡಿಗೆ ಇಲ್ಲಿ ತಿಳಿಸಿ:",
        "problem_no_link": "ದಯವಿಟ್ಟು ಅಂಗಡಿ ಆ್ಯಪ್‌ನಲ್ಲಿ ತಿಳಿಸಿ.",
        "problem_not_ordr": "Ordr ಅಂಗಡಿಯನ್ನು ಸಂಪರ್ಕಿಸುವುದಿಲ್ಲ, ಹಣವನ್ನೂ ಮುಟ್ಟುವುದಿಲ್ಲ. ನೀವು "
        "ಪಾವತಿಸಿದ್ದರಿಂದ ಹಣ ವಾಪಸ್ ಬಂದರೆ ನಿಮಗೇ ಬರುತ್ತದೆ.",
        "problem_noted": "{approver} ನಿಮ್ಮ ದೂರು ನೋಡಿದ್ದಾರೆ.",
        "problem_none": "ಕಳೆದ 2 ದಿನಗಳಲ್ಲಿ ತಲುಪಿದ ಯಾವುದೇ ಆರ್ಡರ್ ಸಿಗಲಿಲ್ಲ.",
        "report_store": "🛒 ಅಂಗಡಿಗೆ ತಿಳಿಸಿ",
        "reviewed_ok": "ಪರಿಶೀಲಿಸಿದ್ದಕ್ಕೆ ಧನ್ಯವಾದ. ಆರ್ಡರ್‌ಗಳು ಮತ್ತೆ ನಡೆಯುತ್ತವೆ: ಕಾಯುತ್ತಿದ್ದ ಆರ್ಡರ್ ಈಗ ಸಿದ್ಧವಾಗುತ್ತಿದೆ.",
        "limits_head": "💰 ನಿಮ್ಮ ಮಿತಿಗಳು",
        "limits_new_head": "💰 ಹೊಸ ಮಿತಿಗಳು",
        "limits_order": "• ಪ್ರತಿ ಆರ್ಡರ್: {amount} ವರೆಗೆ",
        "limits_month": "• ಪ್ರತಿ ತಿಂಗಳು: {amount} ವರೆಗೆ",
        # TODO(Farzin): check these four
        "limits_day": "• ಪ್ರತಿ ದಿನ: {amount} ವರೆಗೆ",
        "limits_day_off": "• ಪ್ರತಿ ದಿನ: ಮಿತಿ ಇಲ್ಲ",
        "limits_reminder": "• ನೆನಪು: {n} ನಿಮಿಷದ ನಂತರ",
        "limits_bad_reminder_range": "ನೆನಪು 5 ರಿಂದ 30 ನಿಮಿಷ ಇರಬಹುದು. ಏನೂ ಬದಲಾಗಿಲ್ಲ.",
        "limits_cod_on": "• ತುರ್ತು ನಗದು ಪಾವತಿ: {amount} ವರೆಗೆ (ದಿನಕ್ಕೆ ಒಮ್ಮೆ, ತುರ್ತು ನಂತರ)",
        "limits_cod_off": "• ತುರ್ತು ನಗದು ಪಾವತಿ: ಆಫ್",
        "limits_backup_yes": "• ಬ್ಯಾಕಪ್ ಒಪ್ಪಿಗೆದಾರರು: ಇದ್ದಾರೆ",
        "limits_backup_no": '• ಬ್ಯಾಕಪ್ ಒಪ್ಪಿಗೆದಾರರು: ಇಲ್ಲ ("add backup" ಕಳುಹಿಸಿ)',
        "limits_how": "ಮಿತಿ ಬದಲಿಸಲು ಕಳುಹಿಸಿ:\n"
        "• order cap 2000\n"
        "• day cap 1000 (ಅಥವಾ day off)\n"
        "• month cap 8000\n"
        "• cash cap 300 (ಅಥವಾ cash off)\n"
        "• reminder 15\n\n"
        "✅ ಉಳಿಸಿ ಒತ್ತುವವರೆಗೆ ಏನೂ ಬದಲಾಗುವುದಿಲ್ಲ.",
        "limits_confirm": "ಇವುಗಳನ್ನು ಬಳಸಲು {save} ಒತ್ತಿ, ಹಳೆಯವು ಇರಲು {cancel} ಒತ್ತಿ.",
        "limits_saved_head": "✅ ಉಳಿಸಲಾಗಿದೆ. ನಿಮ್ಮ ಮಿತಿಗಳು ಈಗ:",
        "limits_kept": "ಏನೂ ಬದಲಾಗಿಲ್ಲ. ನಿಮ್ಮ ಮಿತಿಗಳು ಹಿಂದಿನಂತೆಯೇ ಇವೆ.",
        "limits_bad_range": "ಈ ಮೊತ್ತಕ್ಕೆ Ordr ಅನುಮತಿಸುವುದಿಲ್ಲ: {low} ರಿಂದ {high}. ಏನೂ ಬದಲಾಗಿಲ್ಲ.",
        "limits_bad_month_below_order": "ತಿಂಗಳ ಮಿತಿ ಪ್ರತಿ ಆರ್ಡರ್ ಮಿತಿಗಿಂತ ಕಡಿಮೆ ಇರಬಾರದು. ಏನೂ ಬದಲಾಗಿಲ್ಲ.",
        "limits_bad_cod_above_order": "ಕ್ಯಾಶ್ ಆನ್ ಡೆಲಿವರಿ ಪ್ರತಿ ಆರ್ಡರ್ ಮಿತಿಗಿಂತ ಹೆಚ್ಚು ಇರಬಾರದು. ಏನೂ ಬದಲಾಗಿಲ್ಲ.",
        "backup_ask_contact": "ಬ್ಯಾಕಪ್ ಒಪ್ಪಿಗೆದಾರರ ಸಂಪರ್ಕವನ್ನು ಇಲ್ಲಿ ಹಂಚಿಕೊಳ್ಳಿ. ಅವರಿಗೆ Join ಬಟನ್ "
        "ಬರುತ್ತದೆ. ನೀವು ಉತ್ತರಿಸದಿದ್ದರೆ ಆರ್ಡರ್ ಅವರಿಗೆ ಕಳುಹಿಸಬಹುದು.",
        "backup_full": 'ಈ ಕುಟುಂಬಕ್ಕೆ ಈಗಾಗಲೇ ಇಬ್ಬರು ಒಪ್ಪಿಗೆದಾರರಿದ್ದಾರೆ. ಬದಲಿಸಲು ಮೊದಲು "remove" ಕಳುಹಿಸಿ.',
        "backup_invited": "{label} ಅವರನ್ನು ಬ್ಯಾಕಪ್ ಒಪ್ಪಿಗೆದಾರರಾಗಿ ಆಹ್ವಾನಿಸಿದ್ದೇನೆ. ಈ Ordr ಚಾಟ್ "
        "ಹಂಚಿಕೊಂಡು 24 ಗಂಟೆಯೊಳಗೆ hi ಕಳುಹಿಸಲು ಹೇಳಿ, ಆಗ ಅವರಿಗೆ Join ಬಟನ್ ಬರುತ್ತದೆ. ಅವರು ತಮ್ಮದೇ "
        "ಅಂಗಡಿ ಖಾತೆಯಿಂದ ಒಪ್ಪಿ ಪಾವತಿಸುತ್ತಾರೆ.",
        "edit_how": "{label} ಅವರ ಆರ್ಡರ್ ಬದಲಿಸಲು ಮೇಲಿನ ಕಾರ್ಡ್‌ನಲ್ಲಿ {open} ಒತ್ತಿ, ಅಂಗಡಿ ಆ್ಯಪ್‌ನಲ್ಲಿ "
        "ಕಾರ್ಟ್ ಬದಲಿಸಿ ಅಲ್ಲೇ ಪಾವತಿಸಿ. ಅಥವಾ {reject} ಒತ್ತಿ, {label} ಅವರಿಗೆ {change} ಒತ್ತಲು ಹೇಳಿ. "
        "ಬರೆದ ಮಾತುಗಳಿಂದ Ordr ಆರ್ಡರ್ ಬದಲಿಸುವುದಿಲ್ಲ.",
        "edit_how_no_store": "{label} ಅವರ ಆರ್ಡರ್ ಬದಲಿಸಲು ಮೇಲಿನ ಕಾರ್ಡ್‌ನಲ್ಲಿ {reject} ಒತ್ತಿ, "
        "{label} ಅವರಿಗೆ {change} ಒತ್ತಲು ಹೇಳಿ. ಬರೆದ ಮಾತುಗಳಿಂದ Ordr ಆರ್ಡರ್ ಬದಲಿಸುವುದಿಲ್ಲ.",
        "open_store_link": "🛒 ಅಂಗಡಿಯಲ್ಲಿ ನೋಡಿ",
        "review_link": "ಅಂಗಡಿ ಆ್ಯಪ್‌ನಲ್ಲಿ ಆರ್ಡರ್ ತೆರೆಯಿರಿ:",
        "why_missing": "ಬಂದಿಲ್ಲ",
        "why_wrong_item": "ಬೇರೆ ವಸ್ತು ಬಂದಿದೆ",
        "why_damaged": "ಹಾಳಾಗಿದೆ ಅಥವಾ ಅವಧಿ ಮೀರಿದೆ",
        "why_other": "ಬೇರೆ ಸಮಸ್ಯೆ",
        "rbtn_missing": "❌ ಬಂದಿಲ್ಲ",
        "rbtn_wrong_item": "🔄 ಬೇರೆ ವಸ್ತು",
        "rbtn_damaged": "🥀 ಹಾಳು/ಅವಧಿ ಮೀರಿದೆ",
        "rbtn_other": "💬 ಬೇರೆ",
    }
)
MAX_NOTE = 300  # characters of the asker's words in "{label} said", as for a model question
ARRIVAL_NAMES = 3  # item names in "Did everything arrive?"; the rest are counted

# order_failed: code -> {lang: (parent text, kid text)}
FAILED: dict[str, dict[str, tuple[str, str]]] = {
    "not_available": {
        "en": (
            "Some of these items are not available right now, so I did not order anything. "
            "Please ask again, or ask for something else.",
            "Your family's order could not be prepared because an item is not available. "
            "Nothing was ordered.",
        ),
        "kn": (
            "ಈ ಕೆಲವು ವಸ್ತುಗಳು ಈಗ ಲಭ್ಯವಿಲ್ಲ, ಆದ್ದರಿಂದ ಏನನ್ನೂ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ. ದಯವಿಟ್ಟು ಮತ್ತೆ ಕೇಳಿ, ಅಥವಾ ಬೇರೆ ವಸ್ತು ಕೇಳಿ.",
            "ನಿಮ್ಮ ಮನೆಯವರ ಆರ್ಡರ್ ಸಿದ್ಧಪಡಿಸಲು ಆಗಲಿಲ್ಲ, ಏಕೆಂದರೆ ಒಂದು ವಸ್ತು ಲಭ್ಯವಿಲ್ಲ. ಏನನ್ನೂ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ.",
        ),
    },
    "over_cap": {
        "en": (
            "This order is over the spending limit set for your family, so I did not order it.",
            "This order is over the spending limit set up for your family. Nothing was ordered.",
        ),
        "kn": (
            "ಈ ಆರ್ಡರ್ ನಿಮ್ಮ ಕುಟುಂಬಕ್ಕೆ ಹಾಕಿರುವ ಖರ್ಚಿನ ಮಿತಿಗಿಂತ ಹೆಚ್ಚಾಗಿದೆ, ಆದ್ದರಿಂದ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ.",
            "ನಿಮ್ಮ ಮನೆಯವರ ಆರ್ಡರ್ ಕುಟುಂಬಕ್ಕೆ ಹಾಕಿರುವ ಖರ್ಚಿನ ಮಿತಿಗಿಂತ ಹೆಚ್ಚಾಗಿದೆ. ಏನನ್ನೂ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ.",
        ),
    },
    "store_error": {
        "en": (
            "The store did not answer properly, so nothing was ordered. Please try again in a "
            "few minutes.",
            "The store did not answer properly while preparing your family's order. "
            "Nothing was ordered.",
        ),
        "kn": (
            "ಅಂಗಡಿಯಿಂದ ಸರಿಯಾದ ಉತ್ತರ ಬರಲಿಲ್ಲ, ಆದ್ದರಿಂದ ಏನನ್ನೂ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ. ಕೆಲವು ನಿಮಿಷಗಳ ನಂತರ ಮತ್ತೆ ಪ್ರಯತ್ನಿಸಿ.",
            "ನಿಮ್ಮ ಮನೆಯವರ ಆರ್ಡರ್ ಸಿದ್ಧಪಡಿಸುವಾಗ ಅಂಗಡಿಯಿಂದ ಸರಿಯಾದ ಉತ್ತರ ಬರಲಿಲ್ಲ. ಏನನ್ನೂ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ.",
        ),
    },
    "internal": {
        "en": (
            "Something went wrong on our side. Nothing was ordered. Please try again.",
            "Something went wrong on our side while preparing your family's order. "
            "Nothing was ordered.",
        ),
        "kn": (
            "ನಮ್ಮ ಕಡೆ ಏನೋ ತಪ್ಪಾಗಿದೆ. ಏನನ್ನೂ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ. ದಯವಿಟ್ಟು ಮತ್ತೆ ಪ್ರಯತ್ನಿಸಿ.",
            "ನಿಮ್ಮ ಮನೆಯವರ ಆರ್ಡರ್ ಸಿದ್ಧಪಡಿಸುವಾಗ ನಮ್ಮ ಕಡೆ ಏನೋ ತಪ್ಪಾಗಿದೆ. ಏನನ್ನೂ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ.",
        ),
    },
    "below_minimum": {
        "en": (
            "This order is below the store's minimum order value, so I did not order it. "
            "Please add a few more items.",
            "Your family's order was below the store's minimum order value. Nothing was ordered.",
        ),
        "kn": (
            "ಈ ಆರ್ಡರ್ ಅಂಗಡಿಯ ಕನಿಷ್ಠ ಆರ್ಡರ್ ಮೊತ್ತಕ್ಕಿಂತ ಕಡಿಮೆ ಇದೆ, ಆದ್ದರಿಂದ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ. "
            "ದಯವಿಟ್ಟು ಇನ್ನೂ ಕೆಲವು ವಸ್ತುಗಳನ್ನು ಸೇರಿಸಿ.",
            "ನಿಮ್ಮ ಮನೆಯವರ ಆರ್ಡರ್ ಅಂಗಡಿಯ ಕನಿಷ್ಠ ಆರ್ಡರ್ ಮೊತ್ತಕ್ಕಿಂತ ಕಡಿಮೆ ಇತ್ತು. ಏನನ್ನೂ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ.",
        ),
    },
    "order_too_large": {
        "en": (
            "This order has too many items to show in one message, so I did not order it. "
            "Please order fewer items at a time.",
            "Your family's order has too many items to show on one card, so nothing was ordered.",
        ),
        "kn": (
            "ಈ ಆರ್ಡರ್‌ನಲ್ಲಿ ತುಂಬಾ ವಸ್ತುಗಳಿವೆ, ಒಂದು ಸಂದೇಶದಲ್ಲಿ ತೋರಿಸಲು ಆಗುವುದಿಲ್ಲ, ಆದ್ದರಿಂದ ಆರ್ಡರ್ "
            "ಮಾಡಿಲ್ಲ. ದಯವಿಟ್ಟು ಒಮ್ಮೆಗೆ ಕಡಿಮೆ ವಸ್ತುಗಳನ್ನು ಕೇಳಿ.",
            "ನಿಮ್ಮ ಮನೆಯವರ ಆರ್ಡರ್‌ನಲ್ಲಿ ತುಂಬಾ ವಸ್ತುಗಳಿವೆ, ಒಂದು ಕಾರ್ಡ್‌ನಲ್ಲಿ ತೋರಿಸಲು ಆಗುವುದಿಲ್ಲ. ಏನನ್ನೂ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ.",
        ),
    },
    "not_found": {
        "en": (
            "This order was stopped or changed while I was preparing it. Nothing was ordered.",
            "This order was stopped or changed while it was being prepared. Nothing was ordered.",
        ),
        "kn": (
            "ನಾನು ಸಿದ್ಧಪಡಿಸುತ್ತಿದ್ದಾಗ ಈ ಆರ್ಡರ್ ನಿಲ್ಲಿಸಲಾಯಿತು ಅಥವಾ ಬದಲಾಯಿತು. ಏನನ್ನೂ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ.",
            "ಸಿದ್ಧಪಡಿಸುತ್ತಿದ್ದಾಗ ಈ ಆರ್ಡರ್ ನಿಲ್ಲಿಸಲಾಯಿತು ಅಥವಾ ಬದಲಾಯಿತು. ಏನನ್ನೂ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ.",
        ),
    },
    "not_now": {
        "en": (
            "Your family wants to keep their store cart as it is for now. Nothing was ordered.",
            "You kept your store cart as it is. Nothing was ordered.",
        ),
        "kn": (
            "ನಿಮ್ಮ ಮನೆಯವರು ತಮ್ಮ ಅಂಗಡಿ ಕಾರ್ಟ್ ಈಗ ಹಾಗೆಯೇ ಇರಲಿ ಎಂದಿದ್ದಾರೆ. ಏನನ್ನೂ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ.",
            "ನೀವು ನಿಮ್ಮ ಅಂಗಡಿ ಕಾರ್ಟ್ ಹಾಗೆಯೇ ಇರಿಸಿದ್ದೀರಿ. ಏನನ್ನೂ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ.",
        ),
    },
}

# blocked: reason -> {lang: text}. The reasons are the ones `actions.py` can give.
BLOCKED: dict[str, dict[str, str]] = {
    "not_approved": {
        "en": "The approval was no longer valid.",
        "kn": "ಒಪ್ಪಿಗೆ ಇನ್ನು ಮಾನ್ಯವಾಗಿರಲಿಲ್ಲ.",
    },
    "bad_signature": {
        "en": "The approval record did not check out.",
        "kn": "ಒಪ್ಪಿಗೆಯ ದಾಖಲೆ ಸರಿಯಾಗಿ ಹೊಂದಲಿಲ್ಲ.",
    },
    "asker_removed": {
        "en": "The person who asked for it was removed from your family.",
        "kn": "ಇದನ್ನು ಕೇಳಿದವರನ್ನು ನಿಮ್ಮ ಮನೆಯಿಂದ ತೆಗೆಯಲಾಗಿದೆ.",
    },
    "address_changed": {
        "en": "The delivery address in the store cart is not the one on the card, so nothing "
        "was ordered.",
        "kn": "ಅಂಗಡಿ ಕಾರ್ಟ್‌ನಲ್ಲಿರುವ ತಲುಪಿಸುವ ವಿಳಾಸ ಕಾರ್ಡ್‌ನಲ್ಲಿ ಇದ್ದದ್ದಲ್ಲ, ಆದ್ದರಿಂದ ಏನನ್ನೂ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ.",
    },
    "cart_changed": {
        "en": "The store cart is not the one on the card, so nothing was ordered.",
        "kn": "ಅಂಗಡಿ ಕಾರ್ಟ್ ಕಾರ್ಡ್‌ನಲ್ಲಿ ಇದ್ದದ್ದಲ್ಲ, ಆದ್ದರಿಂದ ಏನನ್ನೂ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ.",
    },
    "over_ceiling": {
        "en": "The price is now above the amount that was approved.",
        "kn": "ಬೆಲೆ ಈಗ ಒಪ್ಪಿದ ಮೊತ್ತಕ್ಕಿಂತ ಹೆಚ್ಚಾಗಿದೆ.",
    },
    "out_of_stock": {
        "en": "An item is out of stock.",
        "kn": "ಒಂದು ವಸ್ತು ಸ್ಟಾಕ್‌ನಲ್ಲಿ ಇಲ್ಲ.",
    },
    "not_serviceable": {
        "en": "The store cannot deliver this order now.",
        "kn": "ಅಂಗಡಿ ಈಗ ಈ ಆರ್ಡರ್ ತಲುಪಿಸಲು ಸಾಧ್ಯವಿಲ್ಲ.",
    },
    "over_cap": {
        "en": "This order is over the spending limit set for the family.",
        "kn": "ಈ ಆರ್ಡರ್ ಕುಟುಂಬಕ್ಕೆ ಹಾಕಿರುವ ಖರ್ಚಿನ ಮಿತಿಗಿಂತ ಹೆಚ್ಚಾಗಿದೆ.",
    },
    "payment_not_allowed": {
        "en": "This payment method is not allowed.",
        "kn": "ಈ ಪಾವತಿ ವಿಧಾನಕ್ಕೆ ಅನುಮತಿ ಇಲ್ಲ.",
    },
    "store_error": {
        "en": "The store did not answer properly.",
        "kn": "ಅಂಗಡಿಯಿಂದ ಸರಿಯಾದ ಉತ್ತರ ಬರಲಿಲ್ಲ.",
    },
    "internal": {
        "en": "Something went wrong on our side.",
        "kn": "ನಮ್ಮ ಕಡೆ ಏನೋ ತಪ್ಪಾಗಿದೆ.",
    },
}

# handoff_differs: why the store cart is not the confirmed list -> {lang: text}. The reasons
# are the ones `service.compare_cart` can give.
HANDOFF_WHY: dict[str, dict[str, str]] = {
    "item_dropped": {"en": "an item is missing", "kn": "ಒಂದು ವಸ್ತು ಇಲ್ಲ"},
    "quantity_reduced": {
        "en": "a quantity is lower",
        "kn": "ಒಂದು ವಸ್ತುವಿನ ಪ್ರಮಾಣ ಕಡಿಮೆ ಇದೆ",
    },
    "quantity_changed": {
        "en": "a quantity is different",
        "kn": "ಒಂದು ವಸ್ತುವಿನ ಪ್ರಮಾಣ ಬೇರೆ ಇದೆ",
    },
    "extra_item": {"en": "there is an extra item", "kn": "ಹೆಚ್ಚುವರಿ ವಸ್ತು ಇದೆ"},
    "wrong_address": {
        "en": "the delivery address is different",
        "kn": "ತಲುಪಿಸುವ ವಿಳಾಸ ಬೇರೆ ಇದೆ",
    },
    "wrong_address_text": {
        "en": "the delivery address is different",
        "kn": "ತಲುಪಿಸುವ ವಿಳಾಸ ಬೇರೆ ಇದೆ",
    },
    "out_of_stock": {"en": "an item is out of stock", "kn": "ಒಂದು ವಸ್ತು ಸ್ಟಾಕ್‌ನಲ್ಲಿ ಇಲ್ಲ"},
    "below_minimum": {
        "en": "it is below the store's minimum order value",
        "kn": "ಅದು ಅಂಗಡಿಯ ಕನಿಷ್ಠ ಆರ್ಡರ್ ಮೊತ್ತಕ್ಕಿಂತ ಕಡಿಮೆ ಇದೆ",
    },
    "not_serviceable": {
        "en": "the store cannot deliver now",
        "kn": "ಅಂಗಡಿ ಈಗ ತಲುಪಿಸಲು ಸಾಧ್ಯವಿಲ್ಲ",
    },
}

# The language question is shown in both languages, whatever the reader has now: they may be
# choosing because they cannot read the current one.
CHOOSE_LANG = "Choose your language.\nನಿಮ್ಮ ಭಾಷೆ ಆಯ್ಕೆಮಾಡಿ."
# Right after Join, when the voice question comes next. Only then is it "step 1 of 2".
# Spoken scripts for voice-on askers (PRD v1.5 s. 9E, UX-A). The voice note says these instead
# of the whole text: no address, no ceiling, no "x", no "Rs". The bot adds one hint per button
# after them (bot/tts.py), so they never name a button.
T["en"].update(
    {
        "say_list": "Your list: {items} Total {total}.",
        "say_list_agent": "Your AI made this list: {items} Total {total}.",
        "say_change": "Your order is back with you. Say what to change.",
        "say_dup": "Warning: this same order was placed recently.",
        "say_more": "And {n} more items.",
        "say_sent": "Sent for approval: {count}, {total}. Nothing is ordered until it is approved.",
        "say_held": "Your order is in line. I will tell you when it is your turn.",
        "say_held_review": "I have kept your order. The last order must be checked in the "
        "store app first. Then I will send you this one to confirm.",
        "say_rejected": "This order was not approved. Nothing was ordered.",
        "say_receipt": "Paid {total}. Your order is confirmed.",
        # UX-C: only for a payload with no label (a row queued before UX-C).
        "approver_word": "Your approver",
        "asker_word": "The person who asked",
    }
)
# TODO(Farzin): check every Kannada spoken script below, the units and the "packets" line form.
T["kn"].update(
    {
        "say_list": "ನಿಮ್ಮ ಪಟ್ಟಿ: {items} ಒಟ್ಟು {total}.",
        "say_list_agent": "ನಿಮ್ಮ AI ಮಾಡಿದ ಪಟ್ಟಿ: {items} ಒಟ್ಟು {total}.",
        "say_change": "ಆರ್ಡರ್ ಮತ್ತೆ ನಿಮ್ಮ ಬಳಿ ಇದೆ. ಏನು ಬದಲಿಸಬೇಕು ಎಂದು ಹೇಳಿ.",
        "say_dup": "ಎಚ್ಚರಿಕೆ: ಇದೇ ಆರ್ಡರ್ ಇತ್ತೀಚೆಗೆ ಮಾಡಲಾಗಿದೆ.",
        "say_more": "ಮತ್ತು ಇನ್ನೂ {n} ವಸ್ತುಗಳು.",
        "say_sent": "ಒಪ್ಪಿಗೆಗಾಗಿ ಕಳುಹಿಸಲಾಗಿದೆ: {count}, {total}. ಒಪ್ಪುವವರೆಗೆ ಏನೂ ಆರ್ಡರ್ ಆಗುವುದಿಲ್ಲ.",
        "say_held": "ನಿಮ್ಮ ಆರ್ಡರ್ ಸಾಲಿನಲ್ಲಿದೆ. ನಿಮ್ಮ ಸರದಿ ಬಂದಾಗ ತಿಳಿಸುತ್ತೇನೆ.",
        "say_held_review": "ನಿಮ್ಮ ಆರ್ಡರ್ ಇಟ್ಟುಕೊಂಡಿದ್ದೇನೆ. ಮೊದಲು ಹಿಂದಿನ ಆರ್ಡರ್ ಅನ್ನು ಅಂಗಡಿ "
        "ಆ್ಯಪ್‌ನಲ್ಲಿ ಪರಿಶೀಲಿಸಬೇಕು. ನಂತರ ಇದನ್ನು ದೃಢಪಡಿಸಲು ಕಳುಹಿಸುತ್ತೇನೆ.",
        "say_rejected": "ಈ ಆರ್ಡರ್‌ಗೆ ಒಪ್ಪಿಗೆ ಸಿಗಲಿಲ್ಲ. ಏನನ್ನೂ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ.",
        "say_receipt": "{total} ಪಾವತಿ ಆಗಿದೆ. ಆರ್ಡರ್ ದೃಢಪಟ್ಟಿದೆ.",
        "approver_word": "ಅನುಮೋದಕ",
        "asker_word": "ಆರ್ಡರ್ ಕೇಳಿದವರು",
    }
)
CHOOSE_LANG_FIRST = "Welcome. Step 1 of 2: choose your language.\nಸ್ವಾಗತ. ಹಂತ 1/2: ನಿಮ್ಮ ಭಾಷೆ ಆಯ್ಕೆಮಾಡಿ."

# Reason texts that already say "nothing was ordered", so the closing line must not repeat it.
SAYS_NOTHING_ORDERED = frozenset({"cart_changed", "address_changed"})

BOTH = frozenset({Role.PARENT, Role.KID})
# The kinds about an order. Each payload has the mandate_id, and order buttons carry it.
FRESH_ORDER_KINDS = (
    "held",
    "readback",
    "waiting_for_kid",
    "replace_cart",
    "order_failed",
    "kid_card",
    "sent_to_kid",
    "still_waiting",
    "rejected",
    "stopped",
    "blocked",
    "expired",
    "payment",
    "receipt",
    "unpaid",
    "needs_review",
    "handoff_ready",
    "handoff_differs",
    "handoff_warn",
    "handoff_cancelled",
    "handoff_failed",
    "handed_off",
    "emergency_cod_offer",
)
# Who each kind is written for. Rendering any other pair is refused.
KIND_ROLES: dict[str, frozenset[Role]] = {
    "held": BOTH,  # to the approver only for a self-order (one tap)
    "readback": frozenset({Role.PARENT}),
    "waiting_for_kid": frozenset({Role.PARENT}),
    "replace_cart": frozenset({Role.KID}),
    "order_failed": BOTH,
    "kid_card": frozenset({Role.KID}),
    "sent_to_kid": frozenset({Role.PARENT}),
    "asker_changing": frozenset({Role.KID}),
    "edit_how": frozenset({Role.KID}),
    "urgent_sent": frozenset({Role.PARENT}),
    "urgent_none": frozenset({Role.PARENT}),
    "still_waiting": frozenset({Role.PARENT}),
    "rejected": frozenset({Role.PARENT}),
    "stopped": BOTH,
    "blocked": BOTH,
    "expired": BOTH,
    "payment": frozenset({Role.KID}),
    "receipt": BOTH,
    "unpaid": BOTH,
    "needs_review": BOTH,
    "reviewed_ok": frozenset({Role.KID}),
    "handoff_ready": frozenset({Role.KID}),
    "handoff_differs": frozenset({Role.KID}),
    "handoff_warn": frozenset({Role.KID}),
    "handoff_cancelled": frozenset({Role.KID}),
    "handoff_failed": frozenset({Role.KID}),
    "handed_off": frozenset({Role.PARENT}),
    "choose_lang": BOTH,
    "lang_set": BOTH,
    "choose_voice": BOTH,
    "voice_set": BOTH,
    "join_invite": BOTH,
    "forget_ask": frozenset({Role.PARENT}),
    "add_items": frozenset({Role.PARENT}),
    "add_refused": frozenset({Role.PARENT}),
    "forget_none": frozenset({Role.PARENT}),
    "forgotten": frozenset({Role.PARENT}),
    "kept": BOTH,  # the approver's Not now on their own agent prompt
    "agent_ask": BOTH,  # the approver may connect their own AI (one tap)
    "agent_none": BOTH,
    "agent_ended": BOTH,
    "agent_connected": frozenset({Role.KID}),
    "agent_disconnected": frozenset({Role.KID}),
    "reorder_none": frozenset({Role.PARENT}),
    # Delivery tracking: the asker's update (the approver's own, for a self-order), the
    # approver's short line, and the answers to "where is my order".
    "delivery_status": BOTH,
    "delivery_line": frozenset({Role.KID}),
    "track_none": frozenset({Role.PARENT}),
    "track_unknown": frozenset({Role.PARENT}),
    "track_fallback": frozenset({Role.PARENT}),
    "track_state": frozenset({Role.PARENT}),
    "settings_show": BOTH,
    # The approver's own limits and backup (PRD v1.5 s. 9E)
    "limits_show": frozenset({Role.KID}),
    "limits_confirm": frozenset({Role.KID}),
    "limits_saved": frozenset({Role.KID}),
    "limits_kept": frozenset({Role.KID}),
    "limits_bad": frozenset({Role.KID}),
    "backup_ask_contact": frozenset({Role.KID}),
    "backup_full": frozenset({Role.KID}),
    "backup_invited": frozenset({Role.KID}),
    # After delivery (PRD v1.5 s. 9D): the asker's check and problem steps, the approver's
    # report and All OK line.
    "arrival_ask": frozenset({Role.PARENT}),
    "arrival_ok": frozenset({Role.KID}),
    "arrival_thanks": frozenset({Role.PARENT}),
    "problem_which": frozenset({Role.PARENT}),
    "problem_why": frozenset({Role.PARENT}),
    "problem_extra": frozenset({Role.PARENT}),
    "problem_sent": frozenset({Role.PARENT}),
    "problem_report": frozenset({Role.KID}),
    "problem_noted": frozenset({Role.PARENT}),
    "problem_none": frozenset({Role.PARENT}),
    "choice_ask": frozenset({Role.PARENT}),
    "choice_expired": frozenset({Role.PARENT}),
    "nudge_ask": frozenset({Role.PARENT}),
    "nudge_no": frozenset({Role.PARENT}),
    "nudge_unavailable": frozenset({Role.PARENT}),
    "switched_away": frozenset({Role.KID}),
    "switched_to_backup": frozenset({Role.PARENT}),
    "choose_approver": frozenset({Role.PARENT}),
    "approver_set": frozenset({Role.PARENT}),
    "approver_only_one": frozenset({Role.PARENT}),
    "emergency_cod_offer": frozenset({Role.PARENT}),
    "receipt_cod": frozenset({Role.PARENT}),
    "approver_cod_alert": frozenset({Role.KID}),
    "daily_empty": frozenset({Role.PARENT}),
    "daily_menu": BOTH,  # the approver sees an asker's list (with `label`)
    "daily_confirm": frozenset({Role.PARENT}),
    "daily_pick_cadence": BOTH,
    "daily_pick_time": BOTH,
    "daily_saved": BOTH,
    "daily_cleared": BOTH,
    "daily_changed_by": frozenset({Role.PARENT}),
    "daily_cleared_by": frozenset({Role.PARENT}),
    "routines_pick": frozenset({Role.KID}),
    "routines_none": frozenset({Role.KID}),
    "routine_none_for": frozenset({Role.KID}),
    **{
        kind: frozenset({Role.KID})
        for kind in (
            "add_ask_contact",
            "add_ask_label",
            "add_cancelled",
            "add_send_contact",
            "add_bad_label",
            "add_label_taken",
            "add_number_taken",
            "add_full",
            "add_no_id",
            "invited",
            "joined",
            "declined",
            "invite_expired",
            "remove_choose",
            "remove_none",
            "removed",
        )
    },
}
# Kinds about the member, not an order: no mandate_id in the payload.
MEMBER_KINDS = frozenset(set(KIND_ROLES) - set(FRESH_ORDER_KINDS))
# Kinds whose buttons carry a prompt_id (payload "prompt_id"), and the prompt kind they fit.
# Every other kind's buttons carry the mandate_id.
PROMPT_KINDS: dict[str, PromptKind] = {
    "choose_lang": PromptKind.LANG,
    "choose_voice": PromptKind.VOICE,
    "join_invite": PromptKind.JOIN,
    "remove_choose": PromptKind.REMOVE,
    "forget_ask": PromptKind.FORGET,
    "agent_ask": PromptKind.AGENT,
    "choice_ask": PromptKind.CHOICE,
    "arrival_ask": PromptKind.ARRIVAL,
    "problem_which": PromptKind.PROBLEM_ITEM,
    "problem_why": PromptKind.PROBLEM_REASON,
    "problem_extra": PromptKind.PROBLEM_SEND,
    "problem_report": PromptKind.PROBLEM_NOTED,
    "nudge_ask": PromptKind.NUDGE,
    "choose_approver": PromptKind.APPROVER,
    "limits_confirm": PromptKind.LIMITS,
    "daily_menu": PromptKind.DAILY_MENU,
    "daily_confirm": PromptKind.DAILY_SAVE,
    "daily_pick_cadence": PromptKind.DAILY_SCHEDULE,
    "daily_pick_time": PromptKind.DAILY_TIME,
    "routines_pick": PromptKind.ROUTINES,
}
# Kinds whose builder writes option buttons itself: (action, label, option), labels from data.
OPTION_KINDS = frozenset(
    {
        "remove_choose",
        "choice_ask",
        "problem_which",
        "problem_why",
        "choose_approver",
        "daily_pick_cadence",
        "daily_pick_time",
        "routines_pick",
    }
)
# Kinds that become a list message when they have more than 3 buttons.
LIST_KINDS = frozenset({"choice_ask", "problem_which", "problem_why", "routines_pick"})
# Kinds with a link button where the channel has one: kind -> its label's template key.
LINK_KINDS = {"problem_report": "report_store", "needs_review": "open_store_link"}


# ----- small helpers -----------------------------------------------------------------------


def _t(lang: str, key: str, **values: object) -> str:
    try:
        return T[lang][key].format(**values)
    except KeyError as exc:
        raise MissingTemplate(f"{lang}/{key}") from exc


def _whole(value: Any, what: str, *, minimum: int = 0) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        raise ValueError(f"{what} must be a whole number")
    return value


def money(paise: Any, lang: str = "en") -> str:
    """Whole paise as rupees, by integer arithmetic. 34500 is "Rs 345", 34550 is "Rs 345.50"."""
    value = _whole(paise, "money")
    rupees, rest = divmod(value, 100)
    prefix = "ರೂ " if lang == "kn" else "Rs "
    return f"{prefix}{rupees:,}" + (f".{rest:02d}" if rest else "")


def _text(value: Any, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{what} must be text")
    return value


def _clean(value: Any, what: str, limit: int | None = None) -> str:
    """One line, whitespace collapsed. Words and characters are kept as given."""
    text = " ".join(_text(value, what).split())
    if limit is not None and len(text) > limit:
        text = text[: limit - 3].rstrip() + "..."
    return text


def _line(raw: Mapping[str, Any], lang: str, shorten: bool) -> str:
    qty = _whole(raw["qty"], "qty", minimum=1)
    unit = _whole(raw["unit_price_paise"], "unit price")
    name = _clean(raw["name"], "name", MAX_NAME if shorten else None)
    pack = _clean(raw["pack"], "pack", MAX_NAME if shorten else None)
    return f"{qty} x {name}, {pack}: {money(qty * unit, lang)}"


def _lines(payload: Mapping[str, Any], lang: str, shorten: bool) -> list[str]:
    lines = payload["lines"]
    if not isinstance(lines, Sequence) or isinstance(lines, str) or not lines:
        raise ValueError("lines must be a list")
    return [_line(raw, lang, shorten) for raw in lines]


def _asker(payload: Mapping[str, Any]) -> str:
    """The asker's label, as the approver set it. One line, at most MAX_ASKER_LABEL characters."""
    text = _clean(payload["asker_label"], "asker label")
    if len(text) > MAX_ASKER_LABEL:
        raise ValueError("asker label is too long")
    return text


def label(action: Action, lang: str = "en", duplicate: bool = False) -> str:
    return button_label(action, lang, duplicate)


@dataclass
class _Draft:
    """A message in parts. Only a receipt (`droppable`) may lose item lines to fit."""

    head: str
    items: list[str]
    mid: list[str]
    address: str | None
    end: list[str]
    droppable: bool = False
    spoken: str | None = None  # the voice note's text, when it is not the whole message
    link: tuple[str, str] | None = None  # see Rendered.link


def _fees(payload: Mapping[str, Any], lang: str) -> list[str]:
    fees = payload.get("fees_paise")
    if not isinstance(fees, Mapping):
        return []
    total = sum(_whole(v, "fee") for v in fees.values())
    return [_t(lang, "fees", fees=money(total, lang))] if total else []


def _assemble(draft: _Draft, lang: str, footer: str | None) -> str:
    def build(shown: int, address: str | None) -> str:
        first = [draft.head, *draft.items[:shown]]
        if shown < len(draft.items):
            first.append(_t(lang, "more", n=len(draft.items) - shown))
        second = list(draft.mid)
        if address is not None:
            second.append(_t(lang, "deliver", address=address))
        sections = [first, second, draft.end, [footer] if footer else []]
        return "\n\n".join("\n".join(part) for part in sections if part)

    if not draft.droppable:  # never hide an item line or shorten the address: refuse instead
        text = build(len(draft.items), draft.address)
        if len(text) > BODY_LIMIT:
            raise MessageTooLong(draft.head[:30])
        return text
    for shown in range(len(draft.items), -1, -1):
        text = build(shown, draft.address)
        if len(text) <= BODY_LIMIT:
            return text
    if draft.address is not None:  # last resort: a very long address
        for width in (300, 150, 80, 40):
            text = build(0, _clean(draft.address, "address", width))
            if len(text) <= BODY_LIMIT:
                return text
    raise MessageTooLong(draft.head[:30])


def _card(
    payload: Mapping[str, Any], lang: str, head: str, total_line: str, droppable: bool = False
) -> _Draft:
    """Lines, total, fees, address: the part every order message shares."""
    return _Draft(
        head=head,
        items=_lines(payload, lang, droppable),
        mid=[total_line, *_fees(payload, lang)],
        address=_clean(payload["address_text"], "address"),
        end=[],
        droppable=droppable,
    )


def _own(payload: Mapping[str, Any]) -> bool:
    """A self-order (one tap): the approver's own AI made it. Set by the gate's outbox."""
    return payload.get("self") is True


def _own_stop(payload: Mapping[str, Any], role: Role, action: Action) -> bool:
    """Stop on the approver's own held order: they are its asker too."""
    return action is Action.STOP and role is Role.KID and _own(payload)


def _buttons(
    payload: Mapping[str, Any], role: Role, default: Sequence[Action], kind: str
) -> list[Action]:
    """Order kinds: buttons for this role. Prompt kinds: only buttons that fit the prompt."""
    raw = payload.get("buttons")
    actions = [Action(value) for value in raw] if raw is not None else list(default)
    prompt_kind = PROMPT_KINDS.get(kind)
    for action in actions:
        if prompt_kind is not None:
            if PROMPT_ACTIONS.get(action) is not prompt_kind:
                raise ValueError(f"{action} does not fit a {prompt_kind} prompt")
        elif ACTION_ROLES.get(action) is not role and not _own_stop(payload, role, action):
            raise ValueError(f"{action} is not a {role} button")
    return actions


# ----- spoken scripts (UX-A) ---------------------------------------------------------------
# Short code-written text for an asker's voice note. Store data only, units and money spelled.

SAY_ALL = 5  # up to this many lines are all said; more: the first SAY_FIRST and a count
SAY_FIRST = 3
SAY_NAME = 60  # characters of a product name in speech
SAY_UNITS = {
    "en": {
        "kg": "kilo",
        "g": "gram",
        "l": "litre",
        "ml": "millilitre",
        "pcs": "pieces",
        "pc": "piece",
        "m": "metre",
    },
    "kn": {"kg": "ಕಿಲೋ", "g": "ಗ್ರಾಂ", "l": "ಲೀಟರ್", "ml": "ಮಿಲಿಲೀಟರ್", "pcs": "ಪೀಸ್", "pc": "ಪೀಸ್", "m": "ಮೀಟರ್"},
}
_SAY_UNIT = re.compile(r"(?<=\d)\s*(kg|ml|pcs|pc|g|l|m)\b", re.IGNORECASE)
_SAY_PACKS = re.compile(r"^(\d+)\s*[xX×]\s*(.+)$")


def say_money(paise: Any, lang: str) -> str:
    """Money as it is said: 34500 is "345 rupees", 34550 is "345 rupees 50 paise"."""
    rupees, rest = divmod(_whole(paise, "money"), 100)
    if lang == "kn":
        return f"{rupees:,} ರೂಪಾಯಿ" + (f" {rest} ಪೈಸೆ" if rest else "")
    return f"{rupees:,} rupees" + (f" {rest} paise" if rest else "")


def say_pack(pack: Any, lang: str) -> str:
    """A pack size as it is said: "5 kg" is "5 kilo", "4 x 100 g" is "4 packs of 100 gram"."""
    text = _clean(pack, "pack", SAY_NAME)
    units = SAY_UNITS[lang]
    text = _SAY_UNIT.sub(lambda m: " " + units[m.group(1).lower()], text)
    packs = _SAY_PACKS.match(text)
    if packs:
        n, size = packs.groups()
        return f"{size}, {n} ಪ್ಯಾಕೆಟ್" if lang == "kn" else f"{n} packs of {size}"
    return text


def _say_line(raw: Mapping[str, Any], lang: str) -> str:
    qty = _whole(raw["qty"], "qty", minimum=1)
    name = _clean(raw["name"], "name", SAY_NAME)
    pack = say_pack(raw["pack"], lang)
    if qty == 1:
        return f"{name}, {pack}"
    return f"{name}, {pack}, {qty} ಪ್ಯಾಕೆಟ್" if lang == "kn" else f"{qty} of {name}, {pack}"


def _say_items(payload: Mapping[str, Any], lang: str) -> str:
    """Each line as a sentence. Over SAY_ALL lines: the first SAY_FIRST and how many more."""
    lines = payload["lines"]
    shown = lines if len(lines) <= SAY_ALL else lines[:SAY_FIRST]
    said = [f"{_say_line(raw, lang)}." for raw in shown]
    if len(shown) < len(lines):
        said.append(_t(lang, "say_more", n=len(lines) - len(shown)))
    return " ".join(said)


def _say_named(payload: Mapping[str, Any], lang: str, text: str) -> str:
    """The asker's label first, when the payload has it: "Amma, your list: ..."."""
    if not payload.get("asker_label"):
        return text
    name = _asker(payload)
    if lang == "en" and text[:1].isupper() and not text.startswith("AI"):
        text = text[0].lower() + text[1:]
    return f"{name}, {text}"


def _say_readback(p: Mapping[str, Any], lang: str, dup: bool) -> str:
    key = "say_list_agent" if p.get("via_agent") is True else "say_list"
    parts = [_t(lang, key, items=_say_items(p, lang), total=say_money(p["total_paise"], lang))]
    if p.get("changing") is True:
        parts.insert(0, _t(lang, "say_change"))
    if dup:
        parts.insert(0, _t(lang, "say_dup"))
    return _say_named(p, lang, " ".join(parts))


def _item_count(p: Mapping[str, Any], lang: str) -> str:
    n = sum(_whole(raw["qty"], "qty", minimum=1) for raw in p["lines"])
    return _t(lang, "one_item" if n == 1 else "many_items", n=n)


# ----- one builder per kind ----------------------------------------------------------------
# Each takes (payload, role, lang, duplicate) and returns (draft, default buttons). The default
# is used only when the payload has no "buttons" list.


MAX_ADDED_SHOWN = 3  # added items named in the "Added" line; the full list follows anyway
ADDED_NAME = 40  # characters of an added item's name in that line


def _added_text(p: Mapping[str, Any], lang: str) -> str | None:
    """The "Added: ..." line from the gate's own diff, or None if this read-back has no diff.
    Names are cut to ADDED_NAME and at most MAX_ADDED_SHOWN are named: the full list follows."""
    added = p.get("added")
    if added is None:
        return None
    if not isinstance(added, Sequence) or isinstance(added, str) or not added:
        raise ValueError("added must be a list")
    named = []
    for raw in added[:MAX_ADDED_SHOWN]:
        qty = _whole(raw["qty"], "qty", minimum=1)
        name = _clean(raw["name"], "name", ADDED_NAME)
        pack = _clean(raw["pack"], "pack", ADDED_NAME)
        named.append(f"{qty} x {name} ({pack})")
    if len(added) > MAX_ADDED_SHOWN:
        named.append(_t(lang, "added_more", n=len(added) - MAX_ADDED_SHOWN))
    n = sum(_whole(raw["qty"], "qty", minimum=1) for raw in p["lines"])
    count = _t(lang, "one_item" if n == 1 else "many_items", n=n)
    return _t(
        lang, "added_head", added=", ".join(named), count=count, total=money(p["total_paise"], lang)
    )


def _readback(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    total = money(p["total_paise"], lang)
    # A list an outside agent made says so first: the asker did not say it themselves.
    head = "readback_head_agent" if p.get("via_agent") is True else "readback_head"
    if p.get("changing") is True:
        head = "readback_head_change"
    added = _added_text(p, lang)
    draft = _card(p, lang, added or _t(lang, head), _t(lang, "total_parent", total=total))
    draft.spoken = _say_readback(p, lang, dup)  # the voice note: names, packs, total only
    # A product this asker confirmed before is always marked, so a remembered choice is seen.
    for i, raw in enumerate(p["lines"]):
        if raw.get("usual") is True:
            draft.items[i] = f"{draft.items[i]} {_t(lang, 'usual')}"
    labels = {
        "confirm": label(Action.CONFIRM, lang, dup),
        "add": label(Action.ADD_MORE, lang),
        "stop": label(Action.STOP, lang),
    }
    approver = _who(p, "approver_label", lang)
    draft.end.append(
        _t(lang, "dup_parent" if dup else "readback_close", approver=approver, **labels)
    )
    if added is not None:
        draft.spoken = added  # the voice note says what was added and the total, not the list
        try:
            _assemble(draft, lang, None)
        except MessageTooLong:  # no room for the extra line: the normal head, the full list
            draft.head, draft.spoken = _t(lang, head), _say_readback(p, lang, dup)
    return draft, [Action.CONFIRM, Action.ADD_MORE, Action.STOP]


def _sent_to_kid(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    total = money(p["total_paise"], lang)
    head = _t(lang, "sent_head", approver=_who(p, "approver_label", lang, start=False))
    draft = _card(p, lang, head, _t(lang, "total_parent", total=total))
    draft.spoken = _t(
        lang, "say_sent", count=_item_count(p, lang), total=say_money(p["total_paise"], lang)
    )
    draft.end.append(
        _t(
            lang,
            "sent_close",
            change=label(Action.CHANGE, lang),
            urgent=label(Action.URGENT, lang),
            stop=label(Action.STOP, lang),
        )
    )
    return draft, [Action.CHANGE, Action.URGENT, Action.STOP]


def _asker_changing(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    return _plain(_t(lang, "asker_changing", label=_name(p, "asker_label"))), []


def _edit_how(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    """The approver typed while an asker's card waits. How to change it, by taps only."""
    values = {
        "label": _name(p, "asker_label"),
        "reject": label(Action.REJECT, lang),
        "change": label(Action.CHANGE, lang),
    }
    if p.get("store") is False:
        return _plain(_t(lang, "edit_how_no_store", **values)), []
    return _plain(_t(lang, "edit_how", open=label(Action.OPEN_IN_STORE, lang), **values)), []


def _urgent_sent(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    key = "urgent_again" if p.get("again") is True else "urgent_sent"
    buttons = [Action.SWITCH_APPROVER] if p.get("has_backup") is True else []
    return _plain(_t(lang, key, approver=_name(p, "approver_label"))), buttons


def _kid_card(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    total = money(p["total_paise"], lang)
    ceiling = money(p["max_total_paise"], lang)
    # The one reminder (PRD v1.5 s. 8) is this same card, same buttons, with its own head. It
    # leaves out the queue line (already on the first card), so it is never longer than it.
    reminder = p.get("reminder") is True or p.get("urgent") is True
    if _own(p):  # one tap: the approver's own AI made it, and this is the only card
        head = _t(lang, "readback_head_agent")
    elif p.get("urgent") is True:  # the asker tapped Urgent (s. 9E): same card, own head
        head = _t(lang, "card_head_urgent", label=_asker(p))
    else:
        head = _t(lang, "card_head_reminder" if reminder else "card_head", label=_asker(p))
    draft = _card(p, lang, head, _t(lang, "total_kid", total=total, max=ceiling))
    labels = {"approve": label(Action.APPROVE, lang, dup), "reject": label(Action.REJECT, lang)}
    # Held orders in the queue (v1.5 s. 6).
    waiting = 0 if reminder else _whole(p.get("waiting", 0), "waiting")
    if waiting:
        key = "card_waiting_one" if waiting == 1 else "card_waiting_many"
        draft.mid.append(_t(lang, key, n=waiting))
    close = "dup_kid" if dup else "card_close"
    # With Open in store, the usual card's text names it too. A duplicate's card keeps its
    # warning, which leaves no room: the button label says what it does.
    if not dup and Action.OPEN_IN_STORE.value in (p.get("buttons") or ()):
        close = "card_close_store"
        labels["open"] = label(Action.OPEN_IN_STORE, lang)
    draft.end.append(_t(lang, close, **labels))
    return draft, [Action.APPROVE, Action.REJECT]


def _store_url(p: Mapping[str, Any]) -> str:
    """The Open in store link from the payload, written there by code from STORE_APP_URL."""
    url = p.get("url")
    if not isinstance(url, str) or not url or store_url_problem(url) is not None:
        raise ValueError("url must be a usable http or https link")
    return url


def _with_link(text: str, p: Mapping[str, Any], lang: str) -> _Draft:
    """The text, then the link as a paragraph of its own, then "Ordr will not place it"."""
    return _Draft(
        head=text, items=[], mid=[_store_url(p)], address=None, end=[_t(lang, "handoff_not_ordr")]
    )


def _handoff_ready(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    return _with_link(_t(lang, "handoff_ready"), p, lang), []


def _handoff_differs(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    try:
        why = HANDOFF_WHY[p["why"]][lang]
    except KeyError as exc:
        raise MissingTemplate(f"handoff_differs/{p.get('why')}/{lang}") from exc
    return _with_link(_t(lang, "handoff_differs", why=why), p, lang), []


def _handoff_warn(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    text = _t(
        lang,
        "handoff_warn",
        fill=label(Action.FILL_CART, lang),
        cancel=label(Action.CANCEL_FILL, lang),
    )
    return _plain(text), [Action.FILL_CART, Action.CANCEL_FILL]


def _handed_off(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    return _plain(_t(lang, "handed_off", approver=_name(p, "approver_label"))), []


def _payment(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    total = money(p["total_paise"], lang)
    ceiling = money(p["max_total_paise"], lang)
    was = p.get("approved_total_paise")
    if isinstance(was, int) and not isinstance(was, bool) and was != p["total_paise"]:
        # The store total moved after approval (a fee, within the ceiling): say so.
        line = _t(lang, "pay_changed", total=total, was=money(was, lang), max=ceiling)
    else:
        line = _t(lang, "pay_total", total=total, max=ceiling)
    draft = _card(p, lang, _t(lang, "pay_head"), line)
    order_id = _clean(p["order_id"], "order id")
    if len(order_id) > MAX_ORDER_ID:
        raise ValueError("order id is too long")
    draft.mid.insert(0, _t(lang, "order_id", order_id=order_id))
    if "pay_url" in p:
        # The store's payment page (PRD v1.5 s. 9B): Pay is a link, Don't pay a press.
        url = _pay_url(p["pay_url"])
        draft.end.append(_t(lang, "pay_page", url=url))
        amount = "₹" + money(p["total_paise"]).removeprefix("Rs ")
        draft.link = (_t(lang, "pay_button", amount=amount), url)
        return draft, [Action.DONT_PAY]
    draft.end.append(_t(lang, "pay_sim"))
    draft.end.append(
        _t(lang, "pay_close", pay=label(Action.PAY, lang), dont=label(Action.DONT_PAY, lang))
    )
    return draft, [Action.PAY, Action.DONT_PAY]


# Payment page link, in characters: <origin>/pay/paas + 16 hex, so an origin of up to 39
# characters (a cloudflared or ngrok address is about 36). A longer link is not used: the
# in-chat PIN is (actions.py). check_fits proves every payment message fits with one this long.
MAX_PAY_URL = 64


def _pay_url(url: Any) -> str:
    """The payment page link, written into the payload by the gate: https, no spaces, has
    /pay/ in it."""
    if (
        not isinstance(url, str)
        or not url.startswith("https://")
        or len(url) > MAX_PAY_URL
        or any(c.isspace() for c in url)
        or "/pay/" not in url
    ):
        raise ValueError("pay_url must be the store's https payment page")
    return url


def _receipt(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    key = "receipt_total_page" if p.get("page") is True else "receipt_total"
    total = _t(lang, key, total=money(p["total_paise"], lang))
    draft = _card(p, lang, _t(lang, "receipt_head"), total, droppable=True)
    draft.mid.insert(0, _t(lang, "order_id", order_id=_clean(p["order_id"], "order id")))
    if role is Role.PARENT:
        draft.spoken = _t(lang, "say_receipt", total=say_money(p["total_paise"], lang))
    return draft, []


MAX_TRACK_ITEMS = 2  # item names named in a tracking message; the rest are counted
TRACK_NAME = 40  # characters of each


def _stage_key(prefix: str, p: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    """The template key and values for the payload's stage. Unknown stage: MissingTemplate."""
    stage = _text(p["stage"], "stage")
    minutes = p.get("minutes_left")
    if stage == "OUT_FOR_DELIVERY" and minutes is not None:
        return f"{prefix}_{stage}_eta", {"n": _whole(minutes, "minutes", minimum=1)}
    return f"{prefix}_{stage}", {}


def _delivery_status(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    key, values = _stage_key("track", p)
    names = p["items"]
    if not isinstance(names, Sequence) or isinstance(names, str) or not names:
        raise ValueError("items must be a list")
    shown = [_clean(name, "item", TRACK_NAME) for name in names[:MAX_TRACK_ITEMS]]
    items = ", ".join(shown)
    more = _whole(p.get("more", 0), "more")
    if more:
        items = _t(lang, "track_more", items=items, n=more)
    draft = _plain(_t(lang, key, **values), _t(lang, "track_items", items=items))
    raw_detail = p.get("detail")
    if isinstance(raw_detail, str) and raw_detail.strip():
        draft.end.append(_t(lang, "track_detail", detail=_clean(raw_detail, "detail", 80)))
    if role is Role.PARENT:
        draft.spoken = draft.head  # the stage only: item names are in the text
    return draft, []


def _track_fallback(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    order_id = _clean(p.get("order_id") or "order", "order_id", MAX_ORDER_ID)
    minutes = _whole(p.get("minutes_ago", 0), "minutes_ago")
    names = p.get("items") or []
    head = _t(lang, "track_fallback", order_id=order_id, minutes=minutes)
    if isinstance(names, Sequence) and not isinstance(names, str) and names:
        shown = [_clean(name, "item", TRACK_NAME) for name in names[:MAX_TRACK_ITEMS]]
        items = ", ".join(shown)
        more = _whole(p.get("more", 0), "more")
        if more:
            items = _t(lang, "track_more", items=items, n=more)
        draft = _plain(head, _t(lang, "track_items", items=items))
    else:
        draft = _plain(head)
    if role is Role.PARENT:
        draft.spoken = head
    return draft, []


def _delivery_line(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    key, values = _stage_key("line", p)
    return _plain(_t(lang, "track_line", label=_asker(p), stage=_t(lang, key, **values))), []


TRACK_STATES = frozenset(
    {
        "held",
        "cart_wait",
        "confirm",
        "approve_wait",
        "pay_wait",
        "rejected",
        "unpaid",
        "expired",
        "stopped",
        "review",
        "handed",
    }
)
LANG_NAMES = {"en": "English", "kn": "ಕನ್ನಡ"}
MAX_ADDRESS_TEXT = 200


def _track_state(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    state = p["state"]
    if state not in TRACK_STATES:
        raise ValueError("unknown track state")
    return _plain(_t(lang, f"state_{state}", approver=_name(p, "approver"))), []


def _settings_show(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    if p["lang"] not in LANG_NAMES:
        raise ValueError("unknown language")
    approver = _name(p, "approver")
    voice = _t(lang, "voice_on_word" if p["voice"] is True else "voice_off_word")
    lines = [
        _t(lang, "settings_name", label=_name(p), role=_t(lang, f"role_{role.value}")),
        _t(lang, "settings_lang", language=LANG_NAMES[p["lang"]]),
        _t(lang, "settings_voice", voice=voice),
        _t(lang, "settings_approver", approver=approver),
        _t(lang, "settings_address", address=_clean(p["address"], "address", MAX_ADDRESS_TEXT)),
        _t(
            lang,
            "settings_caps",
            order_cap=money(p["order_cap"], lang),
            month_left=money(p["month_left"], lang),
        ),
    ]
    change_key = "settings_change_kid" if role is Role.KID else "settings_change"
    return (
        _Draft(
            head=_t(lang, "settings_head"),
            items=[],
            mid=lines,
            address=None,
            end=[_t(lang, change_key, approver=approver)],
        ),
        [],
    )


def _limits_lines(p: Mapping[str, Any], lang: str) -> list[str]:
    cod = _whole(p["cod_cap"], "cod_cap", minimum=0)
    day = _whole(p.get("day_cap", 0), "day_cap", minimum=0)
    lines = [
        _t(lang, "limits_order", amount=money(p["order_cap"], lang)),
        _t(lang, "limits_day", amount=money(day, lang)) if day else _t(lang, "limits_day_off"),
        _t(lang, "limits_month", amount=money(p["month_cap"], lang)),
        _t(lang, "limits_cod_on", amount=money(cod, lang)) if cod else _t(lang, "limits_cod_off"),
    ]
    if "reminder" in p:
        lines.append(_t(lang, "limits_reminder", n=_whole(p["reminder"], "reminder", minimum=1)))
    return lines


def _limits_show(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    lines = _limits_lines(p, lang)
    lines.append(_t(lang, "limits_backup_yes" if p.get("backup") is True else "limits_backup_no"))
    return (
        _Draft(
            head=_t(lang, "limits_head"),
            items=[],
            mid=lines,
            address=None,
            end=[_t(lang, "limits_how")],
        ),
        [],
    )


def _limits_confirm(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    ask = _t(
        lang,
        "limits_confirm",
        save=label(Action.LIMITS_SAVE, lang),
        cancel=label(Action.LIMITS_CANCEL, lang),
    )
    draft = _Draft(
        head=_t(lang, "limits_new_head"),
        items=[],
        mid=_limits_lines(p, lang),
        address=None,
        end=[ask],
    )
    return draft, [Action.LIMITS_SAVE, Action.LIMITS_CANCEL]


def _limits_saved(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    return _plain(_t(lang, "limits_saved_head"), *_limits_lines(p, lang)), []


def _limits_bad(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    problem = p["problem"]
    if problem == "range":
        text = _t(lang, "limits_bad_range", low=money(p["low"], lang), high=money(p["high"], lang))
    elif problem in ("month_below_order", "cod_above_order", "reminder_range"):
        text = _t(lang, f"limits_bad_{problem}")
    else:
        raise MissingTemplate(f"limits_bad/{problem}")
    return _plain(text), []


def _plain(text: str, *extra: str) -> _Draft:
    return _Draft(head=text, items=[], mid=[], address=None, end=list(extra))


def _replace_cart(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    n = _whole(p["item_count"], "item_count", minimum=1)
    items = _t(lang, "one_item" if n == 1 else "many_items", n=n)
    buttons = {"replace": label(Action.REPLACE_CART, lang), "not_now": label(Action.NOT_NOW, lang)}
    if _own(p):
        text = _t(lang, "replace_self", items=items, **buttons)
    else:
        text = _t(lang, "replace", label=_asker(p), items=items, **buttons)
    return _plain(text), [Action.REPLACE_CART, Action.NOT_NOW]


def _held(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    key = "held_self" if _own(p) else "held"
    if key == "held" and p.get("review") is True:
        key = "held_review"
    approver = _who(p, "approver_label", lang)
    draft = _plain(_t(lang, key, stop=label(Action.STOP, lang), approver=approver))
    if role is Role.PARENT and key != "held_self":
        draft.spoken = _t(lang, f"say_{key}")  # without the button sentence: the hint says it
    return draft, [Action.STOP]


def _still_waiting(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    """The asker's side of the one reminder (PRD v1.5 s. 8)."""
    text = _t(
        lang, "still_waiting", approver=_name(p, "approver_label"), stop=label(Action.STOP, lang)
    )
    return _plain(text), [Action.STOP]


def _waiting(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    approver = _who(p, "approver_label", lang)
    return _plain(_t(lang, "waiting", stop=label(Action.STOP, lang), approver=approver)), [
        Action.STOP
    ]


def _order_failed(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    try:
        parent, kid = FAILED[p["code"]][lang]
    except KeyError as exc:
        raise MissingTemplate(f"order_failed/{p.get('code')}/{lang}") from exc
    # A self-order's approver is the one who asked: the asker's words fit them.
    return _plain(parent if role is Role.PARENT or _own(p) else kid), []


def _rejected(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    draft = _plain(_t(lang, "rejected_parent", approver=_who(p, "approver_label", lang)))
    draft.spoken = _t(lang, "say_rejected")
    return draft, []


def _stopped(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    dnp = p.get("do_not_pay") is True
    who = Role.PARENT if _own(p) else role  # a self-order's Stop came from the approver
    key = f"stopped_{who.value}" + ("_dnp" if dnp else "")
    draft = _plain(_t(lang, key, label=_who(p, "asker_label", lang)))
    if role is Role.PARENT:
        draft.spoken = draft.head  # never the order ID
    order_id = p.get("order_id")
    if dnp and order_id:
        draft.end.append(_t(lang, "order_id", order_id=_clean(order_id, "order id")))
    return draft, []


def _blocked(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    try:
        reason = BLOCKED[p["reason"]][lang]
    except KeyError as exc:
        raise MissingTemplate(f"blocked/{p.get('reason')}/{lang}") from exc
    lines = [reason]
    gone = p.get("items")
    if isinstance(gone, list) and gone:  # store names, one line, each cut short
        names = ", ".join(_clean(name, "name", GONE_NAME) for name in gone[:MAX_GONE])
        lines.append(_t(lang, "blocked_gone", items=names))
    if "total_paise" in p:
        lines.append(_t(lang, "blocked_now", total=money(p["total_paise"], lang)))
    if "max_total_paise" in p:
        lines.append(_t(lang, "blocked_approved", max=money(p["max_total_paise"], lang)))
    close = "blocked_close_money" if p["reason"] in SAYS_NOTHING_ORDERED else "blocked_close"
    draft = _Draft(
        head=_t(lang, "blocked_head"),
        items=[],
        mid=lines,
        address=None,
        end=[_t(lang, close)],
    )
    return draft, []


def _expired(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    return _plain(_t(lang, f"expired_{role.value}")), []


def _unpaid(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    draft = _plain(_t(lang, "unpaid"))
    if p.get("order_id"):
        draft.end.append(_t(lang, "order_id", order_id=_clean(p["order_id"], "order id")))
    return draft, []


# NEEDS_REVIEW reasons where Ordr knows what happened: nobody paid, the store order may be open.
REVIEW_KNOWN = {"kid_did_not_pay": "dnp", "stopped_before_payment": "stop"}


def _needs_review(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    known_why = REVIEW_KNOWN.get(p.get("reason") or "")
    if role is Role.PARENT:
        key = f"review_{known_why}_parent" if known_why else "review_parent"
        return _plain(_t(lang, key, approver=_who(p, "approver_label", lang))), []
    reviewed = label(Action.REVIEWED, lang)
    if known_why == "dnp":
        text = _t(lang, "review_dnp_kid", dont=label(Action.DONT_PAY, lang), reviewed=reviewed)
    elif known_why == "stop":
        text = _t(lang, "review_stop_kid", reviewed=reviewed)
    else:
        text = _t(lang, "review_kid", reviewed=reviewed)
    known = p.get("order_id")
    id_line = (
        _t(lang, "order_id", order_id=_clean(known, "order id"))
        if known
        else _t(lang, "review_no_id")
    )
    end = [_t(lang, "review_link"), _store_url(p)] if p.get("url") else []
    return _Draft(head=text, items=[], mid=[id_line], address=None, end=end), [Action.REVIEWED]


def _choose_lang(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    head = CHOOSE_LANG_FIRST if p.get("onboarding") is True else CHOOSE_LANG
    return _plain(head), [Action.LANG_EN, Action.LANG_KN]


def _lang_set(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    return _plain(_t(lang, "lang_set")), []


def _choose_voice(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    text = _t(
        lang, "choose_voice", on=label(Action.VOICE_ON, lang), off=label(Action.VOICE_OFF, lang)
    )
    return _plain(text), [Action.VOICE_ON, Action.VOICE_OFF]


def _voice_set(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    voice = p.get("voice")
    if not isinstance(voice, bool):
        raise ValueError("voice must be true or false")
    if p.get("onboarding") is True and role is Role.PARENT and p.get("approver_label"):
        key = "voice_on_ready" if voice else "voice_off_ready"
        return _plain(_t(lang, key, approver=_name(p, "approver_label"))), []
    return _plain(_t(lang, "voice_on" if voice else "voice_off")), []


def _forget_ask(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    n = _whole(p["n"], "n", minimum=1)
    text = _t(
        lang, "forget_ask", n=n, forget=label(Action.FORGET, lang), keep=label(Action.KEEP, lang)
    )
    return _plain(text), [Action.FORGET, Action.KEEP]


ADD_REFUSED = {
    "already_on_order": "add_refused_already",
    "over_cap_order": "add_refused_cap_order",
    "over_cap_month": "add_refused_cap_month",
    "over_cap_day": "add_refused_cap_day",
    "other": "add_refused_other",
}


def _add_refused(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    """An Add item that was refused. The order above is unchanged. The cap is the gate's own
    policy value, never the model's."""
    key = ADD_REFUSED[p["why"]]
    values = {"cap": money(p["cap_paise"], lang)} if "{cap}" in T["en"][key] else {}
    return _plain(_t(lang, key, **values)), []


def _agent_ask(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    """ "connect AI" or "disconnect AI" from an asker. Only the asker's own tap makes or ends
    a key (rule 2). The key is never in this message: see `agent_key_text`."""
    mode = p["mode"]
    cancel = label(Action.AGENT_CANCEL, lang)
    if mode == "disconnect":
        text = _t(lang, "agent_disconnect", end=label(Action.END_KEY, lang), cancel=cancel)
        return _plain(text), [Action.END_KEY, Action.AGENT_CANCEL]
    if mode != "connect":
        raise ValueError("mode must be connect or disconnect")
    if p.get("has_key") is True:
        key = "agent_reconnect"
    else:  # the approver's own AI: one tap, no asker in between
        key = "agent_connect_self" if role is Role.KID else "agent_connect"
    text = _t(lang, key, new=label(Action.NEW_KEY, lang), cancel=cancel)
    return _plain(text), [Action.NEW_KEY, Action.AGENT_CANCEL]


def agent_key_text(key: str, lang: str, url: str = "") -> str:
    """The one message that holds an agent key. Sent once, as text, straight from the press
    answer: never written to the outbox, never spoken, never logged."""
    if lang not in LANGS:
        raise MissingTemplate(f"language {lang}")
    if not key.isascii() or not key.strip() or any(c.isspace() for c in key):
        raise ValueError("bad key")
    where = _t(lang, "agent_key_url", url=url) if url else _t(lang, "agent_key_no_url")
    parts = [_t(lang, "agent_key"), key, where]
    if url:
        parts.append(
            f'claude mcp add --transport http ordr {url} --header "Authorization: Bearer {key}"'
        )
    parts.append(_t(lang, "agent_key_end"))
    return "\n\n".join(parts)


def _name(payload: Mapping[str, Any], key: str = "label") -> str:
    """A member's label from the payload. One line, at most MAX_ASKER_LABEL characters."""
    text = _clean(payload[key], key)
    if not text or len(text) > MAX_ASKER_LABEL:
        raise ValueError(f"{key} is empty or too long")
    return text


def _who(payload: Mapping[str, Any], key: str, lang: str, start: bool = True) -> str:
    """The approver's or asker's label (UX-C). A row without one gets a plain role word."""
    if isinstance(payload.get(key), str) and payload[key].strip():
        return _name(payload, key)
    word = _t(lang, "approver_word" if key == "approver_label" else "asker_word")
    return word if start or lang != "en" else word[0].lower() + word[1:]


def _fixed(key: str):
    """A kind that is one fixed sentence, maybe with the member's label."""

    def build(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
        values = {"label": _name(p)} if "{label}" in T["en"][key] else {}
        return _plain(_t(lang, key, **values)), []

    return build


def _join_invite(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    """In both languages: the invitee's language is not known yet."""
    key = "join_invite_kid" if role is Role.KID else "join_invite"
    values = {"label": _name(p), "approver": _name(p, "approver_label")}
    text = "\n\n".join(_t(code, key, **values) for code in ("en", "kn"))
    return _plain(text), [Action.JOIN, Action.DECLINE_JOIN]


def _option_label(n: int, name: str) -> str:
    """ "❌ 2. Amma", cut to fit a button. The number keeps cut labels apart."""
    text = f"❌ {n + 1}. {name}"
    while label_units(text) > MAX_LABEL_UNITS:
        text = text[:-2] + "…"
    return text


def _remove_choose(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    """Up to 3 option buttons. The full list of names is in the text, numbered."""
    labels = p["labels"]
    first = p["first"]
    if not isinstance(labels, list) or not labels or len(labels) > MAX_OPTIONS:
        raise ValueError("labels must be a list of 1 to 10")
    if not isinstance(first, int) or isinstance(first, bool) or not 0 <= first < len(labels):
        raise ValueError("first is out of range")
    names = [_name({"label": raw}) for raw in labels]
    listed = "\n".join(f"{i + 1}. {name}" for i, name in enumerate(names))
    shown = range(first, min(first + MAX_BUTTONS, len(names)))
    buttons = [(Action.REMOVE_MEMBER, _option_label(i, names[i]), i) for i in shown]
    return _plain(_t(lang, "remove_choose"), listed), buttons


def _choice_label(n: int, name: str, pack: str, limit: int) -> str:
    """ "2. Nandini Toned… 1 L": the number, the name cut to fit, the pack kept whole. The
    number keeps cut labels apart."""
    head, tail = f"{n + 1}. ", f" {pack}" if pack else ""
    text = f"{head}{name}{tail}"
    cut = name
    while label_units(text) > limit and cut:
        cut = cut[:-1].rstrip()
        text = f"{head}{cut}…{tail}" if cut else f"{head}{pack}"
    while label_units(text) > limit:  # a pack too long on its own
        text = text[:-2] + "…"
    return text


def _choice_ask(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    """The model's question, every option numbered in full, and one button or list row per
    option plus optional Show more and Say again. Names and packs are store text (rule 3)."""
    options = p["options"]
    if not isinstance(options, list) or not 1 <= len(options) <= MAX_CHOICE_OPTIONS:
        raise ValueError("options must be a list of 1 to 9")
    offset = _whole(p.get("offset", 0), "offset", minimum=0)
    has_more = p.get("has_more") is True
    question = _clean(p["question"], "question")
    shown = []
    for raw in options:
        name = _clean(raw["name"], "name")
        pack = " ".join(str(raw.get("pack") or "").split())
        shown.append((name, pack, raw.get("sponsored") is True))
    ad_tag = _t(lang, "ad_tag")
    listed = "\n".join(
        f"{offset + i + 1}. {_clean(name, 'name', CHOICE_NAME)}"
        + (f", {pack}" if pack else "")
        + (f" ({ad_tag})" if sponsored else "")
        for i, (name, pack, sponsored) in enumerate(shown)
    )
    total_buttons = len(shown) + (1 if has_more else 0) + 1
    limit = MAX_ROW_LABEL if total_buttons > MAX_BUTTONS else MAX_LABEL
    buttons: list[tuple[Action, str, int | None]] = [
        (Action.PICK, _choice_label(offset + i, name, pack, limit), offset + i)
        for i, (name, pack, _) in enumerate(shown)
    ]
    again = label(Action.SAY_AGAIN, lang)
    if has_more:
        more_lbl = label(Action.SHOW_MORE, lang)
        buttons.append((Action.SHOW_MORE, more_lbl, None))
        tap = _t(lang, "choice_tap_more", more=more_lbl, again=again)
    else:
        tap = _t(lang, "choice_tap", again=again)
    buttons.append((Action.SAY_AGAIN, again, None))
    draft = _Draft(head=question, items=[], mid=[listed], address=None, end=[tap])
    if any(sponsored for _, _, sponsored in shown):
        ad_spoken = _t(lang, "ad_spoken")
        spoken_listed = "\n".join(
            f"{offset + i + 1}. {_clean(name, 'name', CHOICE_NAME)}"
            + (f", {pack}" if pack else "")
            + (f", {ad_spoken}" if sponsored else "")
            for i, (name, pack, sponsored) in enumerate(shown)
        )
        draft.spoken = "\n\n".join((question, spoken_listed, tap))
    return draft, buttons


# ----- after delivery (PRD v1.5 s. 9D) -----------------------------------------------------


def _item_text(raw: Any) -> str:
    """ "Nandini Toned Milk, 1 L" from a stored line (store data), one line."""
    if not isinstance(raw, Mapping):
        raise ValueError("item must be a mapping")
    name = _clean(raw["name"], "name", CHOICE_NAME)
    pack = " ".join(str(raw.get("pack") or "").split())
    return f"{name}, {pack}" if pack else name


def _reason(p: Mapping[str, Any], lang: str) -> str:
    reason = p["reason"]
    if reason not in PROBLEM_REASONS:
        raise MissingTemplate(f"reason {reason}")
    return _t(lang, f"why_{reason}")


def _arrival_ask(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    names = p["items"]
    if not isinstance(names, Sequence) or isinstance(names, str) or not names:
        raise ValueError("items must be a list")
    items = ", ".join(_clean(name, "item", CHOICE_NAME) for name in names[:ARRIVAL_NAMES])
    more = _whole(p.get("more", 0), "more")
    if more:
        items = _t(lang, "track_more", items=items, n=more)
    return _plain(_t(lang, "arrival_ask", items=items)), [Action.ALL_OK, Action.PROBLEM]


def _nudge_ask(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    raw = p["items"]
    if not isinstance(raw, Sequence) or isinstance(raw, str) or not raw:
        raise ValueError("items must be a list")
    cleaned = [_clean(name, "item", CHOICE_NAME) for name in raw[:3]]
    more = _whole(p.get("more", 0), "more")
    if more:
        items = _t(lang, "track_more", items=", ".join(cleaned), n=more)
    elif len(cleaned) == 1:
        items = cleaned[0]
    elif len(cleaned) == 2:
        items = _t(lang, "nudge_and", a=cleaned[0], b=cleaned[1])
    else:
        items = _t(lang, "nudge_and", a=", ".join(cleaned[:-1]), b=cleaned[-1])
    text = _t(
        lang,
        "nudge_ask",
        items=items,
        yes=label(Action.NUDGE_YES, lang),
        add=label(Action.NUDGE_ADD, lang),
        no=label(Action.NUDGE_NO, lang),
    )
    return _plain(text), [Action.NUDGE_YES, Action.NUDGE_ADD, Action.NUDGE_NO]


def _fmt_hour(hour: int) -> str:
    if hour == 0:
        return "12:00 AM"
    if hour < 12:
        return f"{hour}:00 AM"
    if hour == 12:
        return "12:00 PM"
    return f"{hour - 12}:00 PM"


def _nudge_items_text(p: Mapping[str, Any], lang: str) -> str:
    names = p["items"]
    shown = [_clean(name, "item", TRACK_NAME) for name in names[:MAX_TRACK_ITEMS]]
    more = _whole(p.get("more", 0), "more")
    if len(shown) == 1 and not more:
        return shown[0]
    if len(shown) == 2 and not more:
        return _t(lang, "nudge_and", a=shown[0], b=shown[1])
    items = ", ".join(shown)
    if more:
        items = _t(lang, "track_more", items=items, n=more)
    return items


def _switched_away(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    return (
        _plain(
            _t(
                lang,
                "switched_away",
                label=_name(p, "asker_label"),
                backup=_name(p, "backup_label"),
            )
        ),
        [],
    )


def _switched_to_backup(
    p: Mapping[str, Any], role: Role, lang: str, dup: bool
) -> tuple[_Draft, list]:
    return (
        _plain(_t(lang, "switched_to_backup", backup=_name(p, "backup_label"))),
        [Action.CHANGE, Action.URGENT, Action.STOP],
    )


def _choose_approver(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    labels = p.get("labels") or []
    names = [_name({"label": lbl}) for lbl in labels[:MAX_BUTTONS]]
    listed = "\n".join(f"{i + 1}. {name}" for i, name in enumerate(names))
    buttons: list[tuple[Action, str, int | None]] = [
        (Action.PICK_APPROVER, _choice_label(i, name, "", MAX_LABEL), i)
        for i, name in enumerate(names)
    ]
    return (
        _Draft(
            head=_t(lang, "choose_approver"),
            items=[],
            mid=[listed] if listed else [],
            address=None,
            end=[],
        ),
        buttons,
    )


def _emergency_cod_offer(
    p: Mapping[str, Any], role: Role, lang: str, dup: bool
) -> tuple[_Draft, list]:
    text = _t(
        lang,
        "emergency_cod_offer",
        total=money(p["total_paise"], lang),
        cap=money(p["cap_paise"], lang),
        cod=label(Action.EMERGENCY_COD, lang),
        stop=label(Action.STOP, lang),
    )
    return _plain(text), [Action.EMERGENCY_COD, Action.STOP]


def _receipt_cod(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    oid = _clean(p["order_id"], "order_id", MAX_ORDER_ID)
    total = money(p["total_paise"], lang)
    total_line = _t(lang, "receipt_cod_total", total=total)
    if "lines" in p and "address_text" in p:
        draft = _card(p, lang, _t(lang, "receipt_cod_head"), total_line, droppable=True)
        draft.mid.insert(0, _t(lang, "order_id", order_id=oid))
    else:
        draft = _plain(
            _t(lang, "receipt_cod_head"),
            _t(lang, "order_id", order_id=oid),
            total_line,
        )
    draft.spoken = f"{_t(lang, 'receipt_cod_head')} {total_line}"
    return draft, []


def _approver_cod_alert(
    p: Mapping[str, Any], role: Role, lang: str, dup: bool
) -> tuple[_Draft, list]:
    return (
        _plain(
            _t(
                lang,
                "approver_cod_alert",
                label=_name(p, "asker_label"),
                order_id=_clean(p["order_id"], "order_id", MAX_ORDER_ID),
                total=money(p["total_paise"], lang),
            )
        ),
        [],
    )


def _daily_menu(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    cadence = _t(lang, f"cadence_{p['cadence']}")
    hour = _fmt_hour(_whole(p["hour_ist"], "hour_ist"))
    values = {"items": _nudge_items_text(p, lang), "cadence": cadence, "hour": hour}
    if role is Role.KID:
        text = _t(lang, "daily_menu_for", label=_name(p), **values)
    else:
        text = _t(lang, "daily_menu", **values)
    return _plain(text), [Action.DAILY_SCHEDULE, Action.DAILY_TIME, Action.DAILY_CLEAR]


def _daily_confirm(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    text = _t(
        lang,
        "daily_confirm",
        items=_nudge_items_text(p, lang),
        save=label(Action.DAILY_SAVE, lang),
        cancel=label(Action.DAILY_CANCEL, lang),
    )
    return _plain(text), [Action.DAILY_SAVE, Action.DAILY_CANCEL]


def _daily_pick_cadence(
    p: Mapping[str, Any], role: Role, lang: str, dup: bool
) -> tuple[_Draft, list]:
    opts = [
        (Action.DAILY_SET_CADENCE, _t(lang, f"cadence_{c}"), i)
        for i, c in enumerate(("daily", "weekdays", "off"))
    ]
    if role is Role.KID:
        return _plain(_t(lang, "daily_pick_cadence_for", label=_name(p))), opts
    return _plain(_t(lang, "daily_pick_cadence")), opts


def _daily_pick_time(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    opts = [(Action.DAILY_SET_TIME, _fmt_hour(h), i) for i, h in enumerate((7, 8, 18))]
    if role is Role.KID:
        return _plain(_t(lang, "daily_pick_time_for", label=_name(p))), opts
    return _plain(_t(lang, "daily_pick_time")), opts


def _daily_saved(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    cadence = _t(lang, f"cadence_{p['cadence']}")
    hour = _fmt_hour(_whole(p["hour_ist"], "hour_ist"))
    if role is Role.KID:
        return _plain(_t(lang, "daily_saved_for", label=_name(p), cadence=cadence, hour=hour)), []
    return _plain(_t(lang, "daily_saved", cadence=cadence, hour=hour)), []


def _routines_pick(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    askers = p["askers"]
    if not isinstance(askers, list) or not 1 <= len(askers) <= MAX_OPTIONS:
        raise ValueError("askers must be a list of 1 to 10")
    lines = []
    for a in askers:
        if a.get("items"):
            lines.append(
                _t(
                    lang,
                    "routine_line",
                    label=_name(a),
                    items=_nudge_items_text(a, lang),
                    cadence=_t(lang, f"cadence_{a['cadence']}"),
                    hour=_fmt_hour(_whole(a["hour_ist"], "hour_ist")),
                )
            )
        else:
            lines.append(_t(lang, "routine_line_none", label=_name(a)))
    limit = MAX_ROW_LABEL if len(askers) > MAX_BUTTONS else MAX_LABEL
    opts = [
        (Action.ROUTINE_ASKER, _choice_label(i, _name(a), "", limit), i)
        for i, a in enumerate(askers)
    ]
    return (
        _Draft(
            head=_t(lang, "routines_head"),
            items=[],
            mid=lines,
            address=None,
            end=[_t(lang, "routines_pick")],
        ),
        opts,
    )


def _routines_none(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    return _plain(_t(lang, "routines_none")), []


def _routine_none_for(
    p: Mapping[str, Any], role: Role, lang: str, dup: bool
) -> tuple[_Draft, list]:
    return _plain(_t(lang, "routine_none_for", label=_name(p))), []


def _daily_cleared(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    if role is Role.KID:
        return _plain(_t(lang, "daily_cleared_for", label=_name(p))), []
    return _plain(_t(lang, "daily_cleared")), []


def _daily_changed_by(
    p: Mapping[str, Any], role: Role, lang: str, dup: bool
) -> tuple[_Draft, list]:
    text = _t(
        lang,
        "daily_changed_by",
        approver=_who(p, "approver_label", lang),
        cadence=_t(lang, f"cadence_{p['cadence']}"),
        hour=_fmt_hour(_whole(p["hour_ist"], "hour_ist")),
    )
    return _plain(text), []


def _daily_cleared_by(
    p: Mapping[str, Any], role: Role, lang: str, dup: bool
) -> tuple[_Draft, list]:
    return _plain(_t(lang, "daily_cleared_by", approver=_who(p, "approver_label", lang))), []


def _problem_which(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    """One button or list row per order line, written from the stored quote (rule 3)."""
    options = p["options"]
    if not isinstance(options, list) or not 2 <= len(options) <= MAX_OPTIONS:
        raise ValueError("options must be a list of 2 to 10")
    shown = []
    for raw in options:
        name = _clean(raw["name"], "name")
        shown.append((name, " ".join(str(raw.get("pack") or "").split())))
    listed = "\n".join(f"{i + 1}. {_item_text(raw)}" for i, raw in enumerate(options))
    buttons = [  # within 20 even as list rows (PRD v1.5 s. 9D: every new label)
        (Action.PROBLEM_ITEM, _choice_label(i, name, pack, MAX_LABEL), i)
        for i, (name, pack) in enumerate(shown)
    ]
    return _plain(_t(lang, "problem_which"), listed), buttons


def _problem_why(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    """The four fixed reasons, as a list (more than 3 buttons)."""
    buttons = [
        (Action.PROBLEM_REASON, _t(lang, f"rbtn_{reason}"), i)
        for i, reason in enumerate(PROBLEM_REASONS)
    ]
    return _plain(_t(lang, "problem_why", item=_item_text(p["item"]))), buttons


def _problem_extra(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    send = label(Action.PROBLEM_SEND, lang)
    return _plain(_t(lang, "problem_extra", send=send)), [Action.PROBLEM_SEND]


def _problem_sent(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    text = _t(
        lang,
        "problem_sent",
        approver=_name(p, "approver_label"),
        item=_item_text(p["item"]),
        reason=_reason(p, lang),
    )
    extra = [_t(lang, "problem_note_blocked")] if p.get("note_blocked") is True else []
    return _plain(text, *extra), []


def _problem_report(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
    """To the approver: what is wrong, the asker's own words if any, the photo line, and where
    to report it. Ordr carries the complaint only; it never files one (PRD v1.5 s. 9D)."""
    who = _name(p)
    item = _item_text(p["item"])
    head = _t(lang, "problem_report", label=who, item=item, reason=_reason(p, lang))
    lines: list[str] = []
    said = p.get("said")
    if said is not None:
        lines.append(_t(lang, "problem_said", label=who, said=_clean(said, "said", MAX_NOTE)))
    elif p.get("note_blocked") is True:
        lines.append(_t(lang, "problem_said_blocked", label=who))
    if p.get("photo") is True:
        lines.append(_t(lang, "problem_photo", label=who))
    mid: list[str] = []
    if p.get("order_id"):
        mid.append(_t(lang, "order_id", order_id=_clean(p["order_id"], "order id", MAX_ORDER_ID)))
    if p.get("url"):
        mid.extend([_t(lang, "problem_link"), _store_url(p)])
    else:
        mid.append(_t(lang, "problem_no_link"))
    draft = _Draft(
        head=head, items=lines, mid=mid, address=None, end=[_t(lang, "problem_not_ordr")]
    )
    return draft, [Action.NOTED]


def _approver_fixed(key: str):
    """A fixed sentence with the approver's label."""

    def build(p: Mapping[str, Any], role: Role, lang: str, dup: bool) -> tuple[_Draft, list]:
        return _plain(_t(lang, key, approver=_name(p, "approver_label"))), []

    return build


BUILDERS = {
    "held": _held,
    "readback": _readback,
    "waiting_for_kid": _waiting,
    "replace_cart": _replace_cart,
    "order_failed": _order_failed,
    "kid_card": _kid_card,
    "sent_to_kid": _sent_to_kid,
    "asker_changing": _asker_changing,
    "edit_how": _edit_how,
    "urgent_sent": _urgent_sent,
    "urgent_none": _fixed("urgent_none"),
    "still_waiting": _still_waiting,
    "rejected": _rejected,
    "stopped": _stopped,
    "blocked": _blocked,
    "expired": _expired,
    "payment": _payment,
    "receipt": _receipt,
    "unpaid": _unpaid,
    "needs_review": _needs_review,
    "reviewed_ok": _fixed("reviewed_ok"),
    "handoff_ready": _handoff_ready,
    "handoff_differs": _handoff_differs,
    "handoff_warn": _handoff_warn,
    "handoff_cancelled": _fixed("handoff_cancelled"),
    "handoff_failed": _fixed("handoff_failed"),
    "handed_off": _handed_off,
    "choose_lang": _choose_lang,
    "lang_set": _lang_set,
    "choose_voice": _choose_voice,
    "voice_set": _voice_set,
    "join_invite": _join_invite,
    "remove_choose": _remove_choose,
    "forget_ask": _forget_ask,
    "add_items": _fixed("add_items"),
    "add_refused": _add_refused,
    "forget_none": _fixed("forget_none"),
    "forgotten": _fixed("forgotten"),
    "kept": _fixed("kept"),
    "agent_ask": _agent_ask,
    "agent_none": _fixed("agent_none"),
    "agent_ended": _fixed("agent_ended"),
    "agent_connected": _fixed("agent_connected"),
    "agent_disconnected": _fixed("agent_disconnected"),
    "reorder_none": _fixed("reorder_none"),
    "delivery_status": _delivery_status,
    "delivery_line": _delivery_line,
    "track_none": _fixed("track_none"),
    "track_unknown": _fixed("track_unknown"),
    "track_fallback": _track_fallback,
    "track_state": _track_state,
    "settings_show": _settings_show,
    "limits_show": _limits_show,
    "limits_confirm": _limits_confirm,
    "limits_saved": _limits_saved,
    "limits_kept": _fixed("limits_kept"),
    "limits_bad": _limits_bad,
    "backup_ask_contact": _fixed("backup_ask_contact"),
    "backup_full": _fixed("backup_full"),
    "backup_invited": _fixed("backup_invited"),
    "choice_ask": _choice_ask,
    "choice_expired": _fixed("choice_expired"),
    "arrival_ask": _arrival_ask,
    "arrival_ok": _fixed("arrival_ok"),
    "arrival_thanks": _approver_fixed("arrival_thanks"),
    "problem_which": _problem_which,
    "problem_why": _problem_why,
    "problem_extra": _problem_extra,
    "problem_sent": _problem_sent,
    "problem_report": _problem_report,
    "problem_noted": _approver_fixed("problem_noted"),
    "problem_none": _fixed("problem_none"),
    "nudge_ask": _nudge_ask,
    "nudge_no": _fixed("nudge_no"),
    "nudge_unavailable": _fixed("nudge_unavailable"),
    "switched_away": _switched_away,
    "switched_to_backup": _switched_to_backup,
    "choose_approver": _choose_approver,
    "approver_set": _approver_fixed("approver_set"),
    "approver_only_one": _approver_fixed("approver_only_one"),
    "emergency_cod_offer": _emergency_cod_offer,
    "receipt_cod": _receipt_cod,
    "approver_cod_alert": _approver_cod_alert,
    "daily_empty": _fixed("daily_empty"),
    "daily_menu": _daily_menu,
    "daily_confirm": _daily_confirm,
    "daily_pick_cadence": _daily_pick_cadence,
    "daily_pick_time": _daily_pick_time,
    "daily_saved": _daily_saved,
    "daily_cleared": _daily_cleared,
    "daily_changed_by": _daily_changed_by,
    "daily_cleared_by": _daily_cleared_by,
    "routines_pick": _routines_pick,
    "routines_none": _routines_none,
    "routine_none_for": _routine_none_for,
    **{
        kind: _fixed(kind)
        for kind in (
            "add_ask_contact",
            "add_ask_label",
            "add_cancelled",
            "add_send_contact",
            "add_bad_label",
            "add_label_taken",
            "add_number_taken",
            "add_full",
            "add_no_id",
            "invited",
            "joined",
            "declined",
            "invite_expired",
            "remove_none",
            "removed",
        )
    },
}
assert set(BUILDERS) == set(KIND_ROLES)

# The approver messages that carry the safe phrase (PRD v1.4.2 s. 6, trimmed 2 Dec, s. 9E):
# the ones that ask them to approve, change their store cart, pay or take an agent key. A fake
# "pay here" link is
# the scam it guards against. Status, receipts, help and the rest go without it.
PHRASE_KINDS = frozenset(
    {
        "kid_card",
        "payment",
        "replace_cart",
        "handoff_ready",
        "handoff_differs",
        "handoff_warn",
        "agent_ask",
    }
)
assert PHRASE_KINDS <= {kind for kind, roles in KIND_ROLES.items() if Role.KID in roles}


# ----- entry -------------------------------------------------------------------------------


def render(
    kind: str,
    role: Role,
    payload: Mapping[str, Any],
    *,
    lang: str,
    phrase: str = "",
) -> Rendered:
    """Text, buttons and the speak flag for one outbox row. Raises on anything unexpected.

    `phrase` is required for kid messages and shown on PHRASE_KINDS only.
    """
    if lang not in LANGS:
        raise MissingTemplate(f"language {lang}")
    if kind not in BUILDERS or role not in KIND_ROLES[kind]:
        raise MissingTemplate(f"{kind}/{role}")
    footer = None
    if role is Role.KID:
        phrase = " ".join(phrase.split())
        if not phrase:
            raise ValueError("kid messages need the safe-phrase")
        if kind in PHRASE_KINDS:
            footer = _t(lang, "phrase", phrase=phrase)
    duplicate = payload.get("is_duplicate") is True
    draft, default = BUILDERS[kind](payload, role, lang, duplicate)
    if kind in OPTION_KINDS:
        buttons = tuple((action, text) for action, text, _ in default)
        options: tuple[int | None, ...] = tuple(option for _, _, option in default)
    else:
        actions = _buttons(payload, role, default, kind)
        buttons = tuple((action, label(action, lang, duplicate)) for action in actions)
        options = tuple(None for _ in buttons)
    as_list = kind in LIST_KINDS and len(buttons) > MAX_BUTTONS
    most, longest = (MAX_OPTIONS, MAX_ROW_LABEL) if as_list else (MAX_BUTTONS, MAX_LABEL_UNITS)
    if len(buttons) > most or any(label_units(text) > longest for _, text in buttons):
        raise ValueError("too many buttons or a label is too long")
    if len({text for _, text in buttons}) != len(buttons):
        raise ValueError("two buttons have the same label")
    for action, _ in buttons:
        if PROMPT_ACTIONS.get(action) is not PROMPT_KINDS.get(kind, PROMPT_ACTIONS.get(action)):
            raise ValueError(f"{action} does not fit {kind}")
    link = draft.link  # the payment page link (s. 9B), else the kind's own below
    if kind in LINK_KINDS and payload.get("url"):
        link = (_t(lang, LINK_KINDS[kind]), _store_url(payload))
    return Rendered(
        _assemble(draft, lang, footer),
        buttons,
        speak=role is Role.PARENT,
        options=options,
        spoken=draft.spoken,
        link=link,
    )


def check_fits(
    lines: Sequence[Mapping[str, Any]],
    fees_paise: Mapping[str, int],
    total_paise: int,
    max_total_paise: int,
    address_text: str,
) -> None:
    """Raise MessageTooLong unless every message that shows this cart fits, worst case.

    Worst case: every line marked usual, duplicate warning on (and off, for the card, whose
    usual close is longer), the Open in store button, longest safe-phrase, asker label
    and order ID allowed, and the paid total at the ceiling. Read-back, sent-to-kid, kid card
    (and its reminder) and payment, each in both languages. Call before the cart is accepted,
    so no card is ever shortened.
    """
    card = {
        "mandate_id": "0" * 32,
        "lines": [{**line, "usual": True} for line in lines],
        "via_agent": True,
        "fees_paise": dict(fees_paise),
        "total_paise": total_paise,
        "max_total_paise": max_total_paise,
        "address_text": address_text,
        "is_duplicate": True,
        "approver_label": "w" * MAX_ASKER_LABEL,  # UX-C: the read-back names the approver
    }
    phrase = "w" * MAX_SAFE_PHRASE
    for lang in LANGS:
        render("readback", Role.PARENT, card, lang=lang)
        render("sent_to_kid", Role.PARENT, {**card, "buttons": ["stop"]}, lang=lang)
    kid = {
        **card,
        "asker_label": "w" * MAX_ASKER_LABEL,
        "waiting": MAX_HELD,
        # With Open in store: its sentence makes the card longest, whether STORE_APP_URL is set
        # or not, so a cart accepted now still fits if the link is added later.
        "buttons": ["approve", "open_in_store", "reject"],
    }
    for lang in LANGS:
        for dup in (True, False):
            shown = {**kid, "is_duplicate": dup}
            render("kid_card", Role.KID, shown, lang=lang, phrase=phrase)
            render("kid_card", Role.KID, {**shown, "reminder": True}, lang=lang, phrase=phrase)
            render("kid_card", Role.KID, {**shown, "self": True}, lang=lang, phrase=phrase)
    placed = {k: v for k, v in card.items() if k != "fees_paise"} | {
        "total_paise": max_total_paise,
        "approved_total_paise": max(total_paise - 1, 0),  # worst case: the total changed
        "order_id": "9" * MAX_ORDER_ID,
        "buttons": ["pay", "dont_pay"],
    }
    paged = {
        **placed,
        "buttons": ["dont_pay"],
        "pay_url": "https://" + "w" * (MAX_PAY_URL - len("https://") - len("/pay/")) + "/pay/",
    }
    for lang in LANGS:
        render("payment", Role.KID, placed, lang=lang, phrase=phrase)
        render("payment", Role.KID, paged, lang=lang, phrase=phrase)
