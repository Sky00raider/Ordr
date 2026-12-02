"""Ordr's home page (PRD v1.5 section 9A). It explains Ordr and links into the chat.

It is not a channel and never changes anything: no sign-in, no forms, no inputs, no database,
no household data, no phone numbers. Every press still happens in the chat (rule 2).

Design follows the team's onboarding research (cream editorial page, role tabs, real button
previews, navy safety band), adapted to the rules here:
- Built once at start, in English and Kannada together. Without JS both languages show and
  both role panels show; with JS a switch shows one language and a tab shows one role.
- Button pictures are the real labels from `contracts.LABELS` and `LABELS_KN`. The chat
  previews are the real templates (`gate/messages.py`, `bot/texts.py`) rendered from a made-up
  cart, so the page shows exactly what the bot sends. They are pictures, never controls.
- Kannada lines come from the templates where one fits. New ones are marked `TODO(Farzin)`.
- The QR code is made at start from BOT_LINK by segno, navy on white with the full quiet zone.
  BOT_LINK must be https://t.me/<bot> or https://wa.me/message/<code>: a wa.me/<number> link
  would put a phone number in the page and the QR code, so it is refused. Empty hides both.
- Caps are read from policy.json at start (demo placeholders). Missing: the caps line is left
  out. No database, no household, no members are ever read.
- Only files in this package are served (fonts, images and anime.js local). Strict CSP, GET only.
- Motion (motion.js, home.js) plays once per piece, never for prefers-reduced-motion, and hides
  nothing without JS.
- Binds to 127.0.0.1. This port may be tunnelled; it has nothing to protect.
"""

import html
import re
from pathlib import Path
from typing import Any

import segno
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from ordr.bot.texts import I_HEARD
from ordr.contracts import LABELS, LABELS_KN, Action, Role
from ordr.gate.messages import T as MESSAGE_TEXTS
from ordr.gate.messages import money
from ordr.gate.messages import render as render_message
from ordr.metrics import MetricsMiddleware

HOST = "127.0.0.1"
STATIC = Path(__file__).parent / "static"

DEMO_NOTICE = (
    "Demo store modelled on Swiggy Instamart's published MCP tools. "
    "Not affiliated with Swiggy. No real orders. Live access pending."
)
MAX_BOT_LINK = 200
# t.me usernames are 5 to 32 letters, digits or underscores. WhatsApp short links are opaque
# codes. No query strings: nothing extra reaches the bot as text.
_TELEGRAM = re.compile(r"https://t\.me/[A-Za-z][A-Za-z0-9_]{4,31}")
_WHATSAPP = re.compile(r"https://wa\.me/message/[A-Za-z0-9]{4,32}")

CSP = (
    "default-src 'none'; img-src 'self'; style-src 'self'; script-src 'self'; font-src 'self'; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Cache-Control": "no-cache",
}
JS = "text/javascript; charset=utf-8"
CSS = "text/css; charset=utf-8"
FONTS = (
    "baloo-tamma-2-latin-wght-normal.woff2",
    "baloo-tamma-2-kannada-wght-normal.woff2",
    "noto-sans-kannada-latin-wght-normal.woff2",
    "noto-sans-kannada-kannada-wght-normal.woff2",
)
# Served files: path -> (file in STATIC, media type). Nothing else is served.
ASSETS = {
    "/static/ordr.css": ("ordr.css", CSS),
    "/static/home.css": ("home.css", CSS),
    "/static/lang.js": ("lang.js", JS),
    "/static/vendor/anime.umd.min.js": ("vendor/anime.umd.min.js", JS),
    "/static/motion.js": ("motion.js", JS),
    "/static/home.js": ("home.js", JS),
    "/static/sim.js": ("sim.js", JS),
    "/static/ordr-mark.png": ("ordr-mark.png", "image/png"),
    **{f"/static/fonts/{name}": (f"fonts/{name}", "font/woff2") for name in FONTS},
}

# Solid green for the yes buttons, outlined red for the no buttons (colour is never the only
# cue: each also has its emoji and verb). The rest are plain.
GO = frozenset({Action.CONFIRM, Action.APPROVE, Action.JOIN, Action.PAY})
NO = frozenset({Action.STOP, Action.REJECT, Action.DECLINE_JOIN, Action.DONT_PAY})

# The made-up cart for the previews. Not from any store, household or person.
EXAMPLE_LINES = (
    {"sku_id": "x1", "spin_id": "x1", "qty": 2, "name": "Toned Milk", "pack": "500 ml",
     "unit_price_paise": 3000},
    {"sku_id": "x2", "spin_id": "x2", "qty": 1, "name": "Whole Wheat Atta", "pack": "5 kg",
     "unit_price_paise": 28500},
)  # fmt: skip
EXAMPLE_CARD = {
    "mandate_id": "0" * 32,
    "lines": [dict(line) for line in EXAMPLE_LINES],
    "fees_paise": {},
    "total_paise": 34500,
    "max_total_paise": 37500,
    "address_text": "Home",
    "asker_label": "Amma",
}
EXAMPLE_PHRASE = "mango"
EXAMPLE_HEARD = {"en": "2 packets of milk and 5 kg atta", "kn": "2 ಪ್ಯಾಕೆಟ್ ಹಾಲು, 5 ಕೆಜಿ ಗೋಧಿ ಹಿಟ್ಟು"}


class BadBotLink(ValueError):
    """BOT_LINK is not a plain t.me or wa.me/message link. Refused at start."""


def check_bot_link(link: str) -> str:
    """The link as given, if it is https://t.me/<bot> or https://wa.me/message/<code>."""
    link = link.strip()
    if not link:
        return ""
    if len(link) > MAX_BOT_LINK or not link.isascii():
        raise BadBotLink("BOT_LINK is too long or not plain ASCII")
    if _TELEGRAM.fullmatch(link) or _WHATSAPP.fullmatch(link):
        return link
    raise BadBotLink(
        "BOT_LINK must be https://t.me/<bot> or https://wa.me/message/<code>. "
        "A wa.me/<number> link would show a phone number."
    )


def qr_svg(link: str) -> str:
    """The QR code for `link` as inline SVG: navy on white, 4-module quiet zone. Local only."""
    qr = segno.make(link, error="m")
    return qr.svg_inline(scale=1, dark="#12294a", light="#ffffff", omitsize=True, border=4)


def load_caps(policy_path: str | Path | None) -> tuple[int, int] | None:
    """(per order, per month) in paise from policy.json, or None if it cannot be read."""
    if policy_path is None:
        return None
    from ordr.config import load_policy

    try:
        policy = load_policy(Path(policy_path))
    except (OSError, ValueError):
        return None
    return policy.per_order_cap_paise, policy.monthly_cap_paise


# ----- small builders ------------------------------------------------------------------------


def _e(text: str) -> str:
    return html.escape(text, quote=True)


def t(en: str, kn: str, *, todo: bool = False) -> str:
    """One line in both languages. `todo`: Kannada written for this page, not yet checked."""
    mark = "<!-- TODO(Farzin): check this Kannada -->" if todo else ""
    return (
        f'<span class="t-en" lang="en">{_e(en)}</span>'
        f'{mark}<span class="t-kn" lang="kn">{_e(kn)}</span>'
    )


def _kind(action: Action) -> str:
    return "go" if action in GO else "no" if action in NO else "plain"


def button(action: Action) -> str:
    """A picture of one chat button, in both languages. Not a control: it does nothing."""
    return (
        f'<span class="chat-btn chat-btn--{_kind(action)}" data-action="{action.value}">'
        f'<span class="t-en" lang="en">{_e(LABELS[action])}</span>'
        f'<span class="t-kn" lang="kn">{_e(LABELS_KN[action])}</span>'
        "</span>"
    )


def buttons(*actions: Action) -> str:
    inner = "".join(button(a) for a in actions)
    return f'<span class="chat-btns" aria-hidden="true">{inner}</span>'


def preview_badge() -> str:
    return (
        '<span class="badge">'
        + t("Preview: tap inside chat", "ಮುನ್ನೋಟ: ಚಾಟ್‌ನಲ್ಲಿ ಒತ್ತಿ", todo=True)
        + "</span>"
    )


def _chat_text(text: str) -> str:
    """Message text as HTML: escaped, blank lines as paragraph gaps, lines kept."""
    blocks = [b for b in text.split("\n\n") if b.strip()]
    return "".join(f"<p>{_e(b).replace(chr(10), '<br>')}</p>" for b in blocks)


def sim_button(action: Action) -> str:
    """A button inside the try-it simulation. It only moves the on-page script along: it sends
    nothing anywhere (home.js and sim.js make no network requests; a test checks)."""
    return (
        f'<button type="button" class="chat-btn chat-btn--{_kind(action)}" '
        f'data-sim="{action.value}">'
        f'<span class="t-en" lang="en">{_e(LABELS[action])}</span>'
        f'<span class="t-kn" lang="kn">{_e(LABELS_KN[action])}</span>'
        "</button>"
    )


def _bot(
    kind: str,
    role: Role,
    payload: dict[str, Any] | None = None,
    *,
    sim: bool = False,
    pictures: bool = True,
) -> str:
    """One bot message, rendered by the real template in both languages, with its buttons:
    real buttons for the simulation, pictures otherwise, or none."""
    parts = []
    actions: list[Action] = []
    phrase = EXAMPLE_PHRASE if role is Role.KID else ""
    for lang in ("en", "kn"):
        rendered = render_message(kind, role, payload or EXAMPLE_CARD, lang=lang, phrase=phrase)
        parts.append(f'<div class="t-{lang}" lang="{lang}">{_chat_text(rendered.text)}</div>')
        actions = [action for action, _ in rendered.buttons]
    if actions and sim:
        row = '<span class="chat-btns">' + "".join(sim_button(a) for a in actions) + "</span>"
        tail = f'<div class="msg-btns">{row}</div>'
    elif actions and pictures:
        tail = f'<div class="msg-btns">{buttons(*actions)}</div>'
    else:
        tail = ""
    return f'<li class="msg msg--in">{"".join(parts)}{tail}</li>'


def _bubble_both(role: Role, kind: str, phrase: str = "") -> str:
    """One bot message with pictures of its buttons (used in the step-by-step guide)."""
    return _bot(kind, role)


def voice_note(seconds: str = "0:06") -> str:
    bars = "".join('<span class="bar"></span>' for _ in range(18))
    return (
        '<li class="msg msg--out msg--voice">'
        '<span class="play" aria-hidden="true"></span>'
        f'<span class="wave" aria-hidden="true">{bars}</span>'
        f'<span class="dur">{seconds}</span>'
        '<span class="sr-only">' + t("Voice note", "ಧ್ವನಿ ಸಂದೇಶ", todo=True) + "</span></li>"
    )


def out_text(en: str, kn: str | None = None) -> str:
    body = t(en, kn) if kn is not None else _e(en)
    return f'<li class="msg msg--out">{body}</li>'


# ----- try-it simulation ---------------------------------------------------------------------
# A scripted walk through one order, on the page only. Every bot message is the real template
# rendered from the made-up cart; the script only picks which one comes next. Nothing is sent
# anywhere, nothing is stored, and it says so on screen.

SIM_ORDER_ID = "IM-100001"
# The tamper test: someone adds an item in the store app after Confirm, so the live cart no
# longer matches. The gate then blocks with this reason and the live total.
SIM_TAMPER_ITEM = ("1 x Salted Butter, 100 g", "1 x Salted Butter, 100 g")
SIM_TAMPERED_TOTAL = 40500
# The six final checks, in the gate's order (judge.py CHECKS has the same list).
SIM_CHECKS = (
    ("State", "ಸ್ಥಿತಿ"),
    ("Signature", "ಸಹಿ"),
    ("Cart hash", "ಕಾರ್ಟ್ ಹ್ಯಾಶ್"),
    ("Total", "ಒಟ್ಟು"),
    ("Stock", "ಸ್ಟಾಕ್"),
    ("Caps", "ಮಿತಿ"),
)


def _tap(action: Action) -> str:
    """The person's own tap, shown as their message, like a chat app shows a button reply."""
    return f'<li class="msg msg--out msg--tap">{t(LABELS[action], LABELS_KN[action])}</li>'


def _note(en: str, kn: str, cls: str = "") -> str:
    return f'<li class="sim-note {cls}">{t(en, kn, todo=True)}</li>'


def _divider(en: str, kn: str) -> str:
    return f'<li class="sim-divider"><span>{t(en, kn, todo=True)}</span></li>'


def _text_both(key: str) -> str:
    """A fixed line from messages.T, both languages, as a bot bubble."""
    return (
        '<li class="msg msg--in">'
        + "".join(
            f'<div class="t-{lang}" lang="{lang}"><p>{_e(MESSAGE_TEXTS[lang][key])}</p></div>'
            for lang in ("en", "kn")
        )
        + "</li>"
    )


def _checks_note() -> str:
    rows = "".join(
        f'<li data-check="{i}">{t(en, kn)}</li>' for i, (en, kn) in enumerate(SIM_CHECKS)
    )
    return (
        '<li class="sim-checks">'
        + "<p>"
        + t(
            "Ordr reads the live store cart again and runs the final checks:",
            "Ordr ಅಂಗಡಿಯ ಕಾರ್ಟ್ ಅನ್ನು ಮತ್ತೆ ಓದಿ ಕೊನೆಯ ಪರಿಶೀಲನೆ ಮಾಡುತ್ತದೆ:",
            todo=True,
        )
        + f"</p><ol>{rows}</ol></li>"
    )


def sim_templates() -> dict[str, str]:
    """Every message the simulation can add, by name. Rendered once, at start."""
    order = dict(EXAMPLE_CARD, order_id=SIM_ORDER_ID)
    tampered = dict(order, reason="cart_changed", total_paise=SIM_TAMPERED_TOTAL)
    return {
        "tap-confirm": _tap(Action.CONFIRM),
        "tap-stop": _tap(Action.STOP),
        "tap-add_more": _tap(Action.ADD_MORE),
        "add-ask": _bot("add_items", Role.PARENT),
        "tap-approve": _tap(Action.APPROVE),
        "tap-reject": _tap(Action.REJECT),
        "tap-pay": _tap(Action.PAY),
        "tap-dont_pay": _tap(Action.DONT_PAY),
        "sent": _bot("sent_to_kid", Role.PARENT, dict(order, buttons=["stop"]), sim=True),
        "stopped": _bot("stopped", Role.PARENT, order),
        "to-approver": _divider("On the approver's phone", "ಒಪ್ಪುವವರ ಫೋನ್‌ನಲ್ಲಿ"),
        "to-asker": _divider("Back on Amma's phone", "ಮತ್ತೆ Amma ಅವರ ಫೋನ್‌ನಲ್ಲಿ"),
        "card": _bot("kid_card", Role.KID, order, sim=True),
        "rejected-kid": _text_both("rejected_kid"),
        "rejected": _bot("rejected", Role.PARENT, order),
        "checks": _checks_note(),
        "blocked": _bot("blocked", Role.KID, tampered),
        "zero-calls": _note(
            "0 checkout calls. The store was never asked to place it.",
            "0 ಚೆಕ್‌ಔಟ್ ಕರೆಗಳು. ಅಂಗಡಿಗೆ ಆರ್ಡರ್ ಮಾಡಲು ಕೇಳಲೇ ಇಲ್ಲ.",
            "sim-note--bad",
        ),
        "payment": _bot("payment", Role.KID, order, sim=True),
        "upi": _note(
            "UPI PIN entered (simulated). No real money moves.",
            "UPI PIN ನಮೂದಿಸಲಾಗಿದೆ (ಅನುಕರಣೆ). ನಿಜವಾದ ಹಣ ಹೋಗುವುದಿಲ್ಲ.",
        ),
        "receipt-kid": _bot("receipt", Role.KID, order),
        "receipt": _bot("receipt", Role.PARENT, order),
        "unpaid": _bot("unpaid", Role.KID, order),
        "tampered": _note(
            f"Tamper test: someone added {SIM_TAMPER_ITEM[0]} to the store cart in the store "
            "app. The card still shows the old cart.",
            f"ತಿರುಚುವ ಪರೀಕ್ಷೆ: ಯಾರೋ ಅಂಗಡಿ ಆ್ಯಪ್‌ನಲ್ಲಿ ಕಾರ್ಟ್‌ಗೆ {SIM_TAMPER_ITEM[1]} ಸೇರಿಸಿದರು. "
            "ಕಾರ್ಡ್ ಹಳೆಯ ಕಾರ್ಟ್ ತೋರಿಸುತ್ತದೆ.",
            "sim-note--warn",
        ),
        "done": _note(
            "End of the demo. Nothing was ordered for real.", "ಡೆಮೊ ಮುಗಿಯಿತು. ನಿಜವಾಗಿ ಏನೂ ಆರ್ಡರ್ ಆಗಿಲ್ಲ."
        ),
    }


def asker_chat() -> str:
    """The try-it chat: voice note, the transcript frame, the real read-back with live buttons.
    sim.js plays the rest from the <template> blocks. Without JS it is a still preview."""
    heard = t(
        I_HEARD["en"].format(transcript=EXAMPLE_HEARD["en"]),
        I_HEARD["kn"].format(transcript=EXAMPLE_HEARD["kn"]),
    )
    templates = "".join(
        f'<template id="sim-{name}">{html_}</template>' for name, html_ in sim_templates().items()
    )
    badge = (
        '<span class="badge">'
        + t("Try it: tap the buttons", "ಪ್ರಯತ್ನಿಸಿ: ಬಟನ್ ಒತ್ತಿ", todo=True)
        + "</span>"
    )
    return (
        '<div class="phone phone--sim" role="group" aria-label="Try-it simulation of an Ordr chat">'
        '<div class="phone-bar"><span class="avatar" aria-hidden="true">O</span>'
        '<span class="phone-name">Ordr</span>' + badge + "</div>"
        '<ol class="chat" id="sim-chat" aria-live="polite">'
        + voice_note()
        + f'<li class="msg msg--in msg--heard">{heard}</li>'
        + _bot("readback", Role.PARENT, sim=True)
        + "</ol>"
        '<div class="sim-bar">'
        '<button type="button" class="sim-ctl" data-sim-ctl="tamper" hidden>'
        + t("🛒 Tamper test: change the store cart", "🛒 ತಿರುಚುವ ಪರೀಕ್ಷೆ: ಕಾರ್ಟ್ ಬದಲಿಸಿ", todo=True)
        + "</button>"
        '<button type="button" class="sim-ctl" data-sim-ctl="reset" hidden>'
        + t("↺ Start again", "↺ ಮತ್ತೆ ಆರಂಭಿಸಿ", todo=True)
        + "</button>"
        "</div>"
        f"{templates}</div>"
        '<p class="sim-legal">'
        + t(
            "Simulation on this page only. Nothing is sent or ordered. "
            "Real orders happen in the chat.",
            "ಇದು ಈ ಪುಟದಲ್ಲಿ ಮಾತ್ರ ಅನುಕರಣೆ. ಏನನ್ನೂ ಕಳುಹಿಸುವುದಿಲ್ಲ, ಆರ್ಡರ್ ಮಾಡುವುದಿಲ್ಲ. ನಿಜವಾದ ಆರ್ಡರ್ ಚಾಟ್‌ನಲ್ಲೇ.",
            todo=True,
        )
        + "</p>"
    )


def approver_chat() -> str:
    """The approver's card, as the real template writes it (with an example safe-phrase)."""
    return (
        '<div class="phone phone--small" role="group" aria-label="Example approval card">'
        '<div class="phone-bar"><span class="avatar" aria-hidden="true">O</span>'
        '<span class="phone-name">Ordr</span>' + preview_badge() + "</div>"
        '<ol class="chat">' + _bubble_both(Role.KID, "kid_card", EXAMPLE_PHRASE) + "</ol></div>"
    )


def _steps(items: list[str]) -> str:
    rows = "".join(f'<li class="step">{item}</li>' for item in items)
    return f'<ol class="steps">{rows}</ol>'


def _icon(name: str) -> str:
    """Small line icons, drawn here. Decorative: the text next to each says the same."""
    paths = {
        "mic": '<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0'
        'M12 18v3M8 21h8"/>',
        "list": '<path d="M9 6h11M9 12h11M9 18h11"/><path d="m3 6 1.5 1.5L7 5M3 12l1.5 1.5'
        'L7 11M3 18l1.5 1.5L7 17"/>',
        "shield": '<path d="M12 3 4 6v6c0 4.5 3.4 8.3 8 9 4.6-.7 8-4.5 8-9V6z"/>'
        '<path d="m8.5 12 2.5 2.5 4.5-5"/>',
        "cart": '<circle cx="9" cy="20" r="1.5"/><circle cx="18" cy="20" r="1.5"/>'
        '<path d="M2 3h3l2.7 12.3a2 2 0 0 0 2 1.7h7.6a2 2 0 0 0 2-1.6L21 8H6"/>',
        "refresh": '<path d="M20 11a8 8 0 1 0-2.3 5.7"/><path d="M20 4v7h-7"/>',
        "gauge": '<path d="M4 18a8 8 0 1 1 16 0"/><path d="m12 18 4-5"/>',
        "home": '<path d="M3 11 12 4l9 7"/><path d="M5 10v10h14V10"/><path d="M10 20v-6h4v6"/>',
        "hand": '<path d="M7 11V5a1.5 1.5 0 0 1 3 0v5M10 10V3.5a1.5 1.5 0 0 1 3 0V10M13 10V5a1.5'
        " 1.5 0 0 1 3 0v6M16 8.5a1.5 1.5 0 0 1 3 0V14a7 7 0 0 1-7 7h-1a6 6 0 0 1-5-2.7L3.5"
        ' 14a1.5 1.5 0 0 1 2.5-1.7L7 14"/>',
        "lock": '<rect x="5" y="11" width="14" height="10" rx="2"/>'
        '<path d="M8 11V7a4 4 0 0 1 8 0v4"/>',
    }
    return (
        '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
        f"{paths[name]}</svg>"
    )


def _channel(link: str) -> tuple[str, str]:
    """(English, Kannada) for the button that opens the chat."""
    if link.startswith("https://t.me/"):
        return "Open Ordr on Telegram", "Telegram ನಲ್ಲಿ Ordr ತೆರೆಯಿರಿ"
    return "Open Ordr on WhatsApp", "WhatsApp ನಲ್ಲಿ Ordr ತೆರೆಯಿರಿ"


def _cta(link: str, extra: str = "") -> str:
    if not link:
        return ""
    en, kn = _channel(link)
    return (
        f'<a class="cta {extra}" href="{_e(link)}" rel="noopener noreferrer">'
        + _icon("hand").replace('class="icon"', 'class="icon icon--cta"')
        + t(en, kn, todo=True)
        + "</a>"
    )


def _qr_card(link: str) -> str:
    if not link:
        return ""
    note = (
        '<p class="qr-note">'
        + t(
            "For now Ordr runs on Telegram for testing. WhatsApp comes next.",
            "ಸದ್ಯಕ್ಕೆ ಪರೀಕ್ಷೆಗಾಗಿ Ordr Telegram ನಲ್ಲಿ ಇದೆ. ನಂತರ WhatsApp ನಲ್ಲಿ ಬರುತ್ತದೆ.",
            todo=True,
        )
        + "</p>"
        if link.startswith("https://t.me/")
        else ""
    )
    return (
        f'<a class="qr-card" href="{_e(link)}" rel="noopener noreferrer">'
        '<span class="qr" role="img" aria-label="QR code that opens the Ordr chat">'
        f"{qr_svg(link)}</span>"
        '<span class="qr-text"><strong>'
        + t("Or scan from another phone", "ಅಥವಾ ಬೇರೆ ಫೋನ್‌ನಿಂದ ಸ್ಕ್ಯಾನ್ ಮಾಡಿ", todo=True)
        + "</strong>"
        + t(
            "Point the phone camera here. The Ordr chat opens.",
            "ಫೋನ್ ಕ್ಯಾಮೆರಾ ಇಲ್ಲಿ ಹಿಡಿಯಿರಿ. Ordr ಚಾಟ್ ತೆರೆಯುತ್ತದೆ.",
            todo=True,
        )
        + "</span></a>"
        + note
    )


def _caps_line(caps: tuple[int, int] | None) -> str:
    if caps is None:
        return ""
    per_order, per_month = caps
    en = (
        f"Caps set once at setup: at most {money(per_order)} per order "
        f"and {money(per_month)} a month."
    )
    kn = f"ಹೊಂದಿಸುವಾಗಲೇ ಮಿತಿ: ಪ್ರತಿ ಆರ್ಡರ್‌ಗೆ ಗರಿಷ್ಠ {money(per_order, 'kn')}, ತಿಂಗಳಿಗೆ {money(per_month, 'kn')}."
    return _promise("gauge", t("Spending caps", "ಖರ್ಚಿನ ಮಿತಿ", todo=True), t(en, kn, todo=True))


def _promise(icon: str, head: str, body: str) -> str:
    return f'<li class="promise">{_icon(icon)}<div><h3>{head}</h3><p>{body}</p></div></li>'


# ----- the page ------------------------------------------------------------------------------


def render(bot_link: str = "", *, caps: tuple[int, int] | None = None) -> str:
    """The whole page. Fixed text, real templates and a made-up cart: no household data."""
    link = check_bot_link(bot_link)

    how = "".join(
        f'<li class="how-card"><span class="how-num" aria-hidden="true">{n}</span>'
        f"{_icon(icon)}<h3>{head}</h3><p>{body}</p></li>"
        for n, icon, head, body in (
            (
                1,
                "mic",
                t("Say it", "ಹೇಳಿ", todo=True),
                t(
                    "The asker sends a voice note in Kannada or English. Ordr finds the items "
                    "in the store and reads the order back.",
                    "ಕೇಳುವವರು ಕನ್ನಡ ಅಥವಾ ಇಂಗ್ಲಿಷ್‌ನಲ್ಲಿ ಧ್ವನಿ ಸಂದೇಶ ಕಳುಹಿಸುತ್ತಾರೆ. Ordr ಅಂಗಡಿಯಲ್ಲಿ "
                    "ವಸ್ತುಗಳನ್ನು ಹುಡುಕಿ ಆರ್ಡರ್ ಅನ್ನು ಓದಿ ಹೇಳುತ್ತದೆ.",
                    todo=True,
                ),
            ),
            (
                2,
                "list",
                t("Check it", "ಪರಿಶೀಲಿಸಿ", todo=True),
                t(
                    "The asker hears the exact items and total, and taps Confirm.",
                    "ಕೇಳುವವರು ವಸ್ತುಗಳು ಮತ್ತು ಒಟ್ಟು ಮೊತ್ತ ಕೇಳಿ, ಸರಿ ಒತ್ತುತ್ತಾರೆ.",
                    todo=True,
                ),
            ),
            (
                3,
                "shield",
                t("Approve and pay", "ಒಪ್ಪಿ, ಪಾವತಿಸಿ", todo=True),
                t(
                    "The person who pays gets the same order as a card, taps Approve and pay, "
                    "then pays by UPI.",
                    "ಪಾವತಿಸುವವರಿಗೆ ಅದೇ ಆರ್ಡರ್ ಕಾರ್ಡ್ ಆಗಿ ಬರುತ್ತದೆ. ಅವರು ಒಪ್ಪಿ, ಪಾವತಿಸಿ ಒತ್ತಿ, "
                    "ನಂತರ UPI ಮೂಲಕ ಪಾವತಿಸುತ್ತಾರೆ.",
                    todo=True,
                ),
            ),
        )
    )

    asker_steps = _steps(
        [
            # Kannada from messages.py add_no_id
            t("Send hi to Ordr.", "Ordr ಗೆ hi ಕಳುಹಿಸಿ.")
            + '<ol class="chat chat--mini" aria-hidden="true">'
            + out_text("hi")
            + "</ol>",
            t(
                "Your family has invited you. Tap Join.",
                "ನಿಮ್ಮ ಮನೆಯವರು ನಿಮ್ಮನ್ನು ಆಹ್ವಾನಿಸಿದ್ದಾರೆ. ಸೇರಿ ಒತ್ತಿ.",
                todo=True,
            )
            + buttons(Action.JOIN, Action.DECLINE_JOIN),
            # Kannada from messages.py CHOOSE_LANG
            t("Choose your language.", "ನಿಮ್ಮ ಭಾಷೆ ಆಯ್ಕೆಮಾಡಿ.") + buttons(Action.LANG_EN, Action.LANG_KN),
            t(
                "Choose voice notes or text only.",
                "ಧ್ವನಿ ಸಂದೇಶ ಅಥವಾ ಬರಹ ಮಾತ್ರ ಆಯ್ಕೆಮಾಡಿ.",
                todo=True,
            )
            + buttons(Action.VOICE_ON, Action.VOICE_OFF),
            t(
                "Say what you need, as a voice note.",
                "ನಿಮಗೆ ಬೇಕಾದ್ದನ್ನು ಧ್ವನಿ ಸಂದೇಶದಲ್ಲಿ ಹೇಳಿ.",
                todo=True,
            )
            + '<ol class="chat chat--mini" aria-hidden="true">'
            + voice_note("0:04")
            + "</ol>",
            t(
                "Ordr reads it back. If it is right, tap Confirm. To add something, tap Add "
                "item. You can tap Stop until it is approved.",
                "Ordr ಅದನ್ನು ಓದಿ ಹೇಳುತ್ತದೆ. ಸರಿಯಾಗಿದ್ದರೆ ಸರಿ, ಮುಂದುವರಿಸಿ ಒತ್ತಿ. "
                "ಇನ್ನೂ ಬೇಕಿದ್ದರೆ ಇನ್ನೂ ಸೇರಿಸಿ ಒತ್ತಿ. ಒಪ್ಪುವವರೆಗೆ ನಿಲ್ಲಿಸಿ ಒತ್ತಬಹುದು.",
                todo=True,
            )
            + buttons(Action.CONFIRM, Action.ADD_MORE, Action.STOP),
        ]
    )
    approver_steps = _steps(
        [
            t(
                "Open the Ordr chat and send hi.",
                "Ordr ಚಾಟ್ ತೆರೆದು hi ಕಳುಹಿಸಿ.",
                todo=True,
            ),
            t('Send "add".', "add ಎಂದು ಕಳುಹಿಸಿ.", todo=True)
            + '<ol class="chat chat--mini" aria-hidden="true">'
            + out_text("add")
            + "</ol>",
            # Kannada from messages.py add_ask_contact
            t(
                "Share the person's contact card: tap + or the clip icon, then Contact.",
                "ಅವರ WhatsApp ಸಂಪರ್ಕವನ್ನು ಇಲ್ಲಿ ಹಂಚಿಕೊಳ್ಳಿ: + ಅಥವಾ ಕ್ಲಿಪ್ ಚಿಹ್ನೆ ಒತ್ತಿ, ನಂತರ Contact ಆಯ್ಕೆಮಾಡಿ.",
            ),
            # Kannada from messages.py add_ask_label
            t(
                "Send a short name for them, like Amma or Cook. Ask them to send hi.",
                "Amma ಅಥವಾ Cook ನಂತಹ ಚಿಕ್ಕ ಹೆಸರು ಕಳುಹಿಸಿ. ಅವರಿಗೆ hi ಕಳುಹಿಸಲು ಹೇಳಿ.",
                todo=True,
            ),
            t(
                "When they order, you get this card. Check the items and total.",
                "ಅವರು ಆರ್ಡರ್ ಮಾಡಿದಾಗ, ನಿಮಗೆ ಈ ಕಾರ್ಡ್ ಬರುತ್ತದೆ. ವಸ್ತುಗಳು ಮತ್ತು ಒಟ್ಟು ಮೊತ್ತ ನೋಡಿ.",
                todo=True,
            )
            + approver_chat(),
            t(
                "Tap Approve and pay, then pay by UPI (simulated in the demo).",
                "ಒಪ್ಪಿ, ಪಾವತಿಸಿ ಒತ್ತಿ, ನಂತರ UPI ಮೂಲಕ ಪಾವತಿಸಿ (ಡೆಮೊದಲ್ಲಿ ಅನುಕರಣೆ).",
                todo=True,
            )
            + buttons(Action.PAY, Action.DONT_PAY),
        ]
    )

    promises = "".join(
        [
            _promise(
                "cart",
                t("The AI cannot buy", "AI ಖರೀದಿಸಲಾಗದು", todo=True),
                t(
                    "It can search the store and fill a cart. It has no tool that places an "
                    "order or pays.",
                    "ಅದು ಅಂಗಡಿಯಲ್ಲಿ ಹುಡುಕಿ ಕಾರ್ಟ್ ತುಂಬಿಸಬಹುದು. ಆರ್ಡರ್ ಮಾಡುವ ಅಥವಾ ಪಾವತಿಸುವ ಸಾಧನ ಅದಕ್ಕೆ ಇಲ್ಲ.",
                    todo=True,
                ),
            ),
            _promise(
                "refresh",
                t("Checked again before ordering", "ಆರ್ಡರ್‌ಗೆ ಮೊದಲು ಮತ್ತೆ ಪರಿಶೀಲನೆ", todo=True),
                t(
                    "After Approve, Ordr reads the store cart again. If anything changed, "
                    "nothing is ordered.",
                    "ಒಪ್ಪಿದ ನಂತರ Ordr ಅಂಗಡಿಯ ಕಾರ್ಟ್ ಅನ್ನು ಮತ್ತೆ ಓದುತ್ತದೆ. ಏನಾದರೂ ಬದಲಾಗಿದ್ದರೆ, ಏನೂ ಆರ್ಡರ್ ಆಗುವುದಿಲ್ಲ.",
                    todo=True,
                ),
            ),
            _caps_line(caps),
            _promise(
                "home",
                t("One saved address", "ಒಂದೇ ಉಳಿಸಿದ ವಿಳಾಸ", todo=True),
                t(
                    "Orders go to the household's saved address, on the approver's store account.",
                    "ಆರ್ಡರ್‌ಗಳು ಒಪ್ಪುವವರ ಅಂಗಡಿ ಖಾತೆಯಲ್ಲಿ, ಮನೆಯ ಉಳಿಸಿದ ವಿಳಾಸಕ್ಕೆ ಹೋಗುತ್ತವೆ.",
                    todo=True,
                ),
            ),
            _promise(
                "lock",
                t("Nothing happens on this page", "ಈ ಪುಟದಲ್ಲಿ ಏನೂ ಆಗುವುದಿಲ್ಲ", todo=True),
                t(
                    "No sign-in, no orders, no payments. Every tap happens inside the chat.",
                    "ಲಾಗಿನ್ ಇಲ್ಲ, ಆರ್ಡರ್ ಇಲ್ಲ, ಪಾವತಿ ಇಲ್ಲ. ಎಲ್ಲಾ ಒತ್ತುವಿಕೆ ಚಾಟ್‌ನಲ್ಲೇ.",
                    todo=True,
                ),
            ),
        ]
    )

    asker_tab = t("I want to order", "ನಾನು ಆರ್ಡರ್ ಮಾಡಬೇಕು", todo=True)
    approver_tab = t("I approve and pay", "ನಾನು ಒಪ್ಪಿಗೆ ನೀಡುತ್ತೇನೆ", todo=True)
    tab_buttons = (
        '<button type="button" role="tab" id="tab-asker" aria-controls="panel-asker" '
        f'aria-selected="true" tabindex="0">{asker_tab}</button>\n'
        '<button type="button" role="tab" id="tab-approver" aria-controls="panel-approver" '
        f'aria-selected="false" tabindex="-1">{approver_tab}</button>'
    )

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Ordr: you say it, they approve it</title>
<meta name="description"
 content="Order groceries by voice note. Someone you trust approves and pays.">
<meta name="theme-color" content="#336699">
<link rel="preload" href="/static/fonts/baloo-tamma-2-latin-wght-normal.woff2" as="font"
 type="font/woff2" crossorigin>
<link rel="stylesheet" href="/static/ordr.css">
<link rel="stylesheet" href="/static/home.css">
<script src="/static/lang.js" defer></script>
<script src="/static/vendor/anime.umd.min.js" defer></script>
<script src="/static/motion.js" defer></script>
<script src="/static/home.js" defer></script>
<script src="/static/sim.js" defer></script>
</head>
<body>
<a class="skip" href="#how">{t("Skip to how it works", "ಇದು ಹೇಗೆ ಕೆಲಸ ಮಾಡುತ್ತದೆ", todo=True)}</a>
<header class="topbar">
<div class="shell topbar-inner">
<a class="brand" href="#top">
<img src="/static/ordr-mark.png" width="425" height="140" alt="Ordr"></a>
<div class="lang-switch" role="group" aria-label="Language" hidden>
<button type="button" data-lang="en" lang="en" aria-pressed="true">English</button>
<button type="button" data-lang="kn" lang="kn" aria-pressed="false">ಕನ್ನಡ</button>
</div>
</div>
</header>

<section class="hero" id="top">
<div class="shell hero-grid">
<div class="hero-copy">
<p class="eyebrow">{
        t("Groceries by voice, for the whole family", "ಇಡೀ ಕುಟುಂಬಕ್ಕೆ, ಧ್ವನಿಯಲ್ಲಿ ದಿನಸಿ", todo=True)
    }</p>
<h1 class="hero-title">{t("You say it. They approve it.", "ನೀವು ಹೇಳಿ. ಅವರು ಒಪ್ಪಲಿ.", todo=True)}</h1>
<p class="hero-sub">{
        t(
            "Send a voice note in Kannada or English. Ordr builds the order. It can shop, "
            "but it can't buy: every order waits for the person who pays.",
            "ಕನ್ನಡ ಅಥವಾ ಇಂಗ್ಲಿಷ್‌ನಲ್ಲಿ ಧ್ವನಿ ಸಂದೇಶ ಕಳುಹಿಸಿ. Ordr ಆರ್ಡರ್ ಸಿದ್ಧಮಾಡುತ್ತದೆ. ಇದು ಶಾಪಿಂಗ್ "
            "ಮಾಡಬಹುದು, ಆದರೆ ಕುಟುಂಬದ ಒಪ್ಪಿಗೆ ಇಲ್ಲದೆ ಖರೀದಿಸಲು ಸಾಧ್ಯವಿಲ್ಲ.",
            todo=True,
        )
    }</p>
<div class="hero-actions">
{_cta(link)}
<a class="jump" href="#roles">{
        t("See the buttons you will tap", "ನೀವು ಒತ್ತುವ ಬಟನ್‌ಗಳನ್ನು ನೋಡಿ", todo=True)
    } <span aria-hidden="true">&darr;</span></a>
</div>
{_qr_card(link)}
</div>
<div class="hero-demo">
{asker_chat()}
</div>
</div>
</section>

<main>
<section class="band" id="how" aria-labelledby="how-h">
<div class="shell">
<h2 id="how-h" class="section-title">{
        t("How it works, in 3 taps", "3 ಒತ್ತುವಿಕೆಯಲ್ಲಿ, ಇದು ಹೇಗೆ", todo=True)
    }</h2>
<ol class="how">{how}</ol>
</div>
</section>

<section class="band band--soft" id="roles" aria-labelledby="roles-h">
<div class="shell">
<h2 id="roles-h" class="section-title">{t("Which one are you?", "ನೀವು ಯಾರು?", todo=True)}</h2>
<div class="tabs" role="tablist" aria-label="Role" hidden>
{tab_buttons}
</div>
<div class="panels">
<section class="panel" id="panel-asker" role="tabpanel" aria-labelledby="tab-asker">
<h3 class="panel-title">{
        t(
            "For askers: parents, cooks, anyone who orders",
            "ಕೇಳುವವರಿಗೆ: ಪೋಷಕರು, ಅಡುಗೆಯವರು, ಆರ್ಡರ್ ಮಾಡುವವರು",
            todo=True,
        )
    }</h3>
<p class="panel-lead">{
        t(
            "You never pay and never type a code. Voice notes and taps are enough.",
            "ನೀವು ಪಾವತಿಸಬೇಕಿಲ್ಲ, ಕೋಡ್ ಟೈಪ್ ಮಾಡಬೇಕಿಲ್ಲ. ಧ್ವನಿ ಸಂದೇಶ ಮತ್ತು ಒತ್ತುವಿಕೆ ಸಾಕು.",
            todo=True,
        )
    }</p>
{asker_steps}
<a class="switch-role" href="#panel-approver" data-tab="approver">{
        t(
            "Setting this up for someone? See the approver steps",
            "ಬೇರೆಯವರಿಗಾಗಿ ಹೊಂದಿಸುತ್ತಿದ್ದೀರಾ? ಒಪ್ಪುವವರ ಹಂತಗಳನ್ನು ನೋಡಿ",
            todo=True,
        )
    } <span aria-hidden="true">&rarr;</span></a>
</section>
<section class="panel" id="panel-approver" role="tabpanel" aria-labelledby="tab-approver">
<h3 class="panel-title">{
        t("For approvers: the person who pays", "ಒಪ್ಪುವವರಿಗೆ: ಪಾವತಿಸುವವರು", todo=True)
    }</h3>
<p class="panel-lead">{
        t(
            "You invite up to 5 askers, see every order before it is placed, and pay by UPI.",
            "ನೀವು 5 ಜನರವರೆಗೆ ಆಹ್ವಾನಿಸಬಹುದು, ಪ್ರತಿ ಆರ್ಡರ್ ಅನ್ನು ಮೊದಲೇ ನೋಡಿ, UPI ಮೂಲಕ ಪಾವತಿಸುತ್ತೀರಿ.",
            todo=True,
        )
    }</p>
{approver_steps}
<a class="switch-role" href="#panel-asker" data-tab="asker">{
        t("See what the asker does", "ಕೇಳುವವರು ಏನು ಮಾಡುತ್ತಾರೆ ನೋಡಿ", todo=True)
    } <span aria-hidden="true">&rarr;</span></a>
</section>
</div>
</div>
</section>

<section class="band band--navy" id="safety" aria-labelledby="safety-h">
<div class="shell">
<h2 id="safety-h" class="section-title">{
        t("It can shop, but it can't buy.", "ಇದು ಶಾಪಿಂಗ್ ಮಾಡಬಹುದು, ಆದರೆ ಖರೀದಿಸಲಾಗದು.", todo=True)
    }</h2>
<ul class="promises">{promises}</ul>
</div>
</section>
</main>

<footer class="footer">
<div class="shell">
{_cta(link, "cta--footer")}
<p class="footer-meta">{
        t(
            "Read-only guide. No login. No personal data shown here.",
            "ಓದಲು ಮಾತ್ರ. ಲಾಗಿನ್ ಇಲ್ಲ. ಇಲ್ಲಿ ಯಾವುದೇ ವೈಯಕ್ತಿಕ ಮಾಹಿತಿ ಇಲ್ಲ.",
            todo=True,
        )
    }</p>
<p class="notice">{_e(DEMO_NOTICE)}</p>
<p class="footer-small">{
        t(
            "Groceries and essentials only. UPI is simulated in the demo. "
            "The approval step is inspired by AP2 Cart Mandates.",
            "ದಿನಸಿ ಮತ್ತು ಅಗತ್ಯ ವಸ್ತುಗಳು ಮಾತ್ರ. ಡೆಮೊದಲ್ಲಿ UPI ಅನುಕರಣೆ. ಒಪ್ಪಿಗೆ ಹಂತವು AP2 Cart Mandates ನಿಂದ ಪ್ರೇರಿತ.",
            todo=True,
        )
    }</p>
</div>
</footer>
</body>
</html>
"""


# ----- the server -----------------------------------------------------------------------------


def create_home_app(bot_link: str = "", *, caps: tuple[int, int] | None = None) -> Starlette:
    """GET only. The page and its files are read once, here, at start."""
    page = render(bot_link, caps=caps).encode("utf-8")
    files = {path: ((STATIC / name).read_bytes(), kind) for path, (name, kind) in ASSETS.items()}

    async def index(request: Request) -> Response:
        return Response(page, media_type="text/html; charset=utf-8", headers=HEADERS)

    def asset(path: str) -> Any:
        body, kind = files[path]

        async def serve(request: Request) -> Response:
            return Response(body, media_type=kind, headers=HEADERS)

        return serve

    routes = [Route("/", index, methods=["GET"])]
    routes += [Route(path, asset(path), methods=["GET"]) for path in files]
    return Starlette(routes=routes, middleware=[Middleware(MetricsMiddleware, service="home")])


def main() -> None:
    import uvicorn

    from ordr import metrics
    from ordr.config import Settings

    settings = Settings()
    metrics.enable(settings.metrics_db_path, "home")
    app = create_home_app(settings.bot_link, caps=load_caps(settings.policy_path))
    uvicorn.run(app, host=HOST, port=settings.home_port, access_log=False)
