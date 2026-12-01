"""Small pieces shared by the channel adapters (Telegram and Meta)."""

from typing import NamedTuple

from ordr.contracts import MAX_LABEL_UNITS, MAX_OPTIONS, OPTION_ACTIONS, Action, Button, label_units

MAX_BUTTONS = 3  # WhatsApp reply buttons. Telegram would allow more; we keep one rule
MAX_LABEL = MAX_LABEL_UNITS  # counted by label_units: an emoji can count 2
MAX_BUTTON_BODY = 1024  # WhatsApp button message body
MAX_LIST_ROWS = 10  # WhatsApp interactive list rows
MAX_LIST_TITLE = 24  # WhatsApp interactive list row title
MAX_LIST_BUTTON = 20  # WhatsApp interactive list trigger button
TELEGRAM_DATA_BYTES = 64  # callback_data limit


class ChannelError(Exception):
    """A send failed. `permanent` means retrying the same message cannot help.

    The message never holds a URL (Telegram's holds the bot token), a number or message text.
    """

    def __init__(self, message: str, *, permanent: bool = False) -> None:
        super().__init__(message)
        self.permanent = permanent


class BadMessage(ChannelError):
    """This message itself can never be sent as it is (too long, a bad button, a bad id).

    Different from a person who cannot be reached right now (a closed 24 h window, a phone
    not yet joined, a blocked bot): those are held and sent once the person writes again.
    A bad message is skipped, so it does not hold up everything after it for that person."""

    def __init__(self, message: str) -> None:
        super().__init__(message, permanent=True)


class AudioTooLarge(ChannelError):
    """Voice note exceeds the size cap."""

    def __init__(self, message: str = "audio is too large") -> None:
        super().__init__(message, permanent=True)


class Pressed(NamedTuple):
    action: Action
    ref: str  # a mandate_id or a prompt_id. Opaque here: the gate decides what it is
    option: int | None = None  # Pick only


def encode_button(button: Button) -> str:
    """The id a button carries back to us: `action:ref`, or `pick:ref:n` for a Pick."""
    text = f"{button.action.value}:{button.ref}"
    return text if button.option is None else f"{text}:{button.option}"


def decode_button(data: str) -> Pressed | None:
    """Action, ref and option from a button id, or None if it is not one of ours.

    An option is allowed on an option button only (Pick, remove), and those need one: a single
    digit below MAX_OPTIONS.
    """
    parts = data.split(":")
    if len(parts) not in (2, 3):
        return None
    action_text, ref = parts[0], parts[1]
    if not ref or len(ref) > 100:
        return None
    try:
        action = Action(action_text)
    except ValueError:
        return None
    if (action in OPTION_ACTIONS) != (len(parts) == 3):
        return None
    if len(parts) == 2:
        return Pressed(action, ref)
    digit = parts[2]
    if len(digit) != 1 or not digit.isascii() or not digit.isdigit():
        return None
    option = int(digit)
    return Pressed(action, ref, option) if option < MAX_OPTIONS else None


def check_buttons(buttons: list[Button], *, id_bytes: int) -> None:
    """Refuse buttons the channel cannot show as given. Nothing is cut short."""
    if not 1 <= len(buttons) <= MAX_BUTTONS:
        raise BadMessage("a message needs 1 to 3 buttons")
    labels = [button.label for button in buttons]
    if len(set(labels)) != len(labels):
        raise BadMessage("button labels must differ")
    for button in buttons:
        if not 1 <= label_units(button.label) <= MAX_LABEL:
            raise BadMessage("a button label is empty or over 20 characters")
        if len(encode_button(button).encode("utf-8")) > id_bytes:
            raise BadMessage("a button id is too long")


def check_list_buttons(
    buttons: list[Button], *, id_bytes: int, list_button: str = "Choose"
) -> None:
    """Refuse list rows the channel cannot show as given."""
    if not 1 <= len(buttons) <= MAX_LIST_ROWS:
        raise BadMessage("a list needs 1 to 10 rows")
    if not 1 <= label_units(list_button) <= MAX_LIST_BUTTON:
        raise BadMessage("list button label is empty or over 20 characters")
    labels = [button.label for button in buttons]
    if len(set(labels)) != len(labels):
        raise BadMessage("list row labels must differ")
    for button in buttons:
        if not 1 <= label_units(button.label) <= MAX_LIST_TITLE:
            raise BadMessage("a list row title is empty or over 24 characters")
        if len(encode_button(button).encode("utf-8")) > id_bytes:
            raise BadMessage("a list row id is too long")


def needs_list(buttons: list[Button]) -> bool:
    """True when buttons exceed reply-button count (3) or reply-button label limit (20)."""
    return len(buttons) > MAX_BUTTONS or any(label_units(b.label) > MAX_LABEL for b in buttons)
