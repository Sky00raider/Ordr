"""Ordr's home page (PRD v1.5 section 9A). It explains Ordr and links into the chat.

It is not a channel and never changes anything: no sign-in, no forms, no inputs, no database,
no household data, no numbers. Every press still happens in the chat (rule 2).

- The page is built once at start, in English and Kannada together. Without JS both languages
  show; with JS a toggle shows one and remembers it in localStorage.
- Button pictures are the real labels from `contracts.LABELS` and `LABELS_KN`.
- Kannada lines come from `gate/messages.py` where one fits. New ones are marked
  `TODO(Farzin)` for a native speaker's check.
- The QR code is made at start from BOT_LINK, by segno, with no outside service. Empty hides it.
- Only files in this package are served (fonts and images local). Strict CSP, GET only.
- Binds to 127.0.0.1. This port may be tunnelled; it has nothing to protect.
"""

import html
import re
from pathlib import Path

import segno
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from ordr.contracts import LABELS, LABELS_KN, Action

HOST = "127.0.0.1"
STATIC = Path(__file__).parent / "static"

DEMO_NOTICE = (
    "Demo store modelled on Swiggy Instamart's published MCP tools. "
    "Not affiliated with Swiggy. No real orders. Live access pending."
)
MAX_BOT_LINK = 200
BOT_LINK_PREFIXES = ("https://t.me/", "https://wa.me/")
_BOT_LINK_TAIL = re.compile(r"[A-Za-z0-9_]{1,64}(\?[A-Za-z0-9_=&%.+-]{0,100})?")

CSP = (
    "default-src 'none'; img-src 'self'; style-src 'self'; script-src 'self'; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Cache-Control": "no-cache",
}
# Served files: path -> (file in STATIC, media type). Nothing else is served.
ASSETS = {
    "/static/ordr.css": ("ordr.css", "text/css; charset=utf-8"),
    "/static/home.css": ("home.css", "text/css; charset=utf-8"),
    "/static/lang.js": ("lang.js", "text/javascript; charset=utf-8"),
    "/static/ordr-banner.png": ("ordr-banner.png", "image/png"),
}

# Buttons shown as pictures, in the order a person meets them.
ASKER_BUTTONS = (
    (Action.JOIN, Action.DECLINE_JOIN),
    (Action.LANG_EN, Action.LANG_KN),
    (Action.VOICE_ON, Action.VOICE_OFF),
    (Action.CONFIRM, Action.STOP),
)
APPROVER_BUTTONS = (
    (Action.APPROVE, Action.OPEN_IN_STORE, Action.REJECT),
    (Action.PAY, Action.DONT_PAY),
)
SHOWN_ACTIONS = tuple(a for row in ASKER_BUTTONS + APPROVER_BUTTONS for a in row)


class BadBotLink(ValueError):
    """BOT_LINK is not a plain t.me or wa.me link. Refused at start."""


def check_bot_link(link: str) -> str:
    """The link as given, if it is a plain https t.me or wa.me link. "" stays "" (hidden)."""
    link = link.strip()
    if not link:
        return ""
    if len(link) > MAX_BOT_LINK or not link.isascii():
        raise BadBotLink("BOT_LINK is too long or not plain ASCII")
    for prefix in BOT_LINK_PREFIXES:
        if link.startswith(prefix) and _BOT_LINK_TAIL.fullmatch(link[len(prefix) :]):
            return link
    raise BadBotLink("BOT_LINK must be https://t.me/<bot> or https://wa.me/<number>")


def qr_svg(link: str) -> str:
    """The QR code for `link` as inline SVG, in Ordr's navy on cream. No outside service."""
    qr = segno.make(link, error="m")
    return qr.svg_inline(scale=1, dark="#12294a", light="#fff6ca", omitsize=True, border=2)


# ----- building the page ---------------------------------------------------------------------


def _e(text: str) -> str:
    return html.escape(text, quote=True)


def t(en: str, kn: str, *, todo: bool = False) -> str:
    """One line in both languages. `todo`: Kannada written for this page, not yet checked."""
    mark = "<!-- TODO(Farzin): check this Kannada -->" if todo else ""
    return (
        f'<span class="t-en" lang="en">{_e(en)}</span>'
        f'{mark}<span class="t-kn" lang="kn">{_e(kn)}</span>'
    )


def button(action: Action) -> str:
    """A picture of one chat button, in both languages. Not a control: it does nothing."""
    return (
        f'<span class="chat-btn" data-action="{action.value}">'
        f'<span class="t-en" lang="en">{_e(LABELS[action])}</span>'
        f'<span class="t-kn" lang="kn">{_e(LABELS_KN[action])}</span>'
        "</span>"
    )


def buttons(*actions: Action) -> str:
    inner = "".join(button(a) for a in actions)
    return f'<span class="chat-btns" role="img" aria-label="Chat buttons">{inner}</span>'


def _steps(items: list[str]) -> str:
    return '<ol class="steps">' + "".join(f"<li>{item}</li>" for item in items) + "</ol>"


def _chat_section(link: str) -> str:
    if not link:
        return ""
    telegram = link.startswith("https://t.me/")
    note = (
        '<p class="note">'
        + t(
            "For now Ordr runs on Telegram for testing. WhatsApp comes next.",
            "ಸದ್ಯಕ್ಕೆ ಪರೀಕ್ಷೆಗಾಗಿ Ordr Telegram ನಲ್ಲಿ ಇದೆ. ನಂತರ WhatsApp ನಲ್ಲಿ ಬರುತ್ತದೆ.",
            todo=True,
        )
        + "</p>"
        if telegram
        else ""
    )
    return (
        '<section id="chat" class="card chat">'
        "<h2>" + t("Open Ordr", "Ordr ತೆರೆಯಿರಿ", todo=True) + "</h2>"
        f'<a class="open-chat" href="{_e(link)}" rel="noopener noreferrer">'
        + t("Open the Ordr chat", "Ordr ಚಾಟ್ ತೆರೆಯಿರಿ", todo=True)
        + "</a>"
        "<p>"
        + t(
            "Or scan this code with your phone camera.",
            "ಅಥವಾ ಫೋನ್ ಕ್ಯಾಮೆರಾದಿಂದ ಈ ಕೋಡ್ ಸ್ಕ್ಯಾನ್ ಮಾಡಿ.",
            todo=True,
        )
        + "</p>"
        f'<div class="qr" role="img" aria-label="QR code for the Ordr chat">{qr_svg(link)}</div>'
        f"{note}</section>"
    )


def render(bot_link: str = "") -> str:
    """The whole page. Fixed text and labels only: no data from any household."""
    link = check_bot_link(bot_link)
    how = _steps(
        [
            "<h3>"
            + t("The asker speaks", "ಕೇಳುವವರು ಮಾತನಾಡುತ್ತಾರೆ", todo=True)
            + "</h3><p>"
            + t(
                'Send a voice note in Kannada or English, like "2 packets of milk and 5 kg atta". '
                "Ordr finds the items in the store and reads the order back.",
                'ಕನ್ನಡ ಅಥವಾ ಇಂಗ್ಲಿಷ್‌ನಲ್ಲಿ ಧ್ವನಿ ಸಂದೇಶ ಕಳುಹಿಸಿ, ಉದಾಹರಣೆಗೆ: "2 ಪ್ಯಾಕೆಟ್ ಹಾಲು, 5 ಕೆಜಿ '
                'ಗೋಧಿ ಹಿಟ್ಟು". Ordr ಅಂಗಡಿಯಲ್ಲಿ ವಸ್ತುಗಳನ್ನು ಹುಡುಕಿ ಆರ್ಡರ್ ಅನ್ನು ಓದಿ ಹೇಳುತ್ತದೆ.',
                todo=True,
            )
            + "</p>",
            "<h3>"
            + t("The approver approves", "ಒಪ್ಪುವವರು ಒಪ್ಪುತ್ತಾರೆ", todo=True)
            + "</h3><p>"
            + t(
                "The asker taps Confirm. The person who pays gets a card with the exact items "
                "and total, and taps Approve and pay.",
                "ಕೇಳುವವರು ಸರಿ ಒತ್ತುತ್ತಾರೆ. ಪಾವತಿಸುವವರಿಗೆ ವಸ್ತುಗಳು ಮತ್ತು ಒಟ್ಟು ಮೊತ್ತದ ಕಾರ್ಡ್ "
                "ಬರುತ್ತದೆ, ಅವರು ಒಪ್ಪಿ ಪಾವತಿಸಿ ಒತ್ತುತ್ತಾರೆ.",
                todo=True,
            )
            + "</p>",
            "<h3>"
            + t("The order arrives", "ಆರ್ಡರ್ ಬರುತ್ತದೆ", todo=True)
            + "</h3><p>"
            + t(
                "Ordr checks the store cart again. If it is exactly the one approved, the order "
                "is placed. If anything changed, nothing is ordered.",
                "Ordr ಅಂಗಡಿಯ ಕಾರ್ಟ್ ಅನ್ನು ಮತ್ತೆ ಪರಿಶೀಲಿಸುತ್ತದೆ. ಒಪ್ಪಿದ್ದೇ ಆಗಿದ್ದರೆ ಆರ್ಡರ್ "
                "ಆಗುತ್ತದೆ. ಏನಾದರೂ ಬದಲಾಗಿದ್ದರೆ, ಏನೂ ಆರ್ಡರ್ ಆಗುವುದಿಲ್ಲ.",
                todo=True,
            )
            + "</p>",
        ]
    )
    approvers = _steps(
        [
            t(
                "Open the Ordr chat from the link or QR code on this page, and send hi.",
                "ಈ ಪುಟದ ಲಿಂಕ್ ಅಥವಾ QR ಕೋಡ್‌ನಿಂದ Ordr ಚಾಟ್ ತೆರೆದು hi ಕಳುಹಿಸಿ.",
                todo=True,
            ),
            t('Send "add".', "add ಎಂದು ಕಳುಹಿಸಿ.", todo=True),
            # Kannada from messages.py add_ask_contact
            t(
                "Share the person's contact card: tap + or the clip icon, then Contact.",
                "ಅವರ WhatsApp ಸಂಪರ್ಕವನ್ನು ಇಲ್ಲಿ ಹಂಚಿಕೊಳ್ಳಿ: + ಅಥವಾ ಕ್ಲಿಪ್ ಚಿಹ್ನೆ ಒತ್ತಿ, ನಂತರ Contact ಆಯ್ಕೆಮಾಡಿ.",
            ),
            # Kannada from messages.py add_ask_label
            t(
                "Send a short name for them, like Amma or Cook.",
                "Amma ಅಥವಾ Cook ನಂತಹ ಚಿಕ್ಕ ಹೆಸರು ಕಳುಹಿಸಿ.",
            ),
            t(
                "When they order, you get a card with the items and total:",
                "ಅವರು ಆರ್ಡರ್ ಮಾಡಿದಾಗ, ವಸ್ತುಗಳು ಮತ್ತು ಒಟ್ಟು ಮೊತ್ತದ ಕಾರ್ಡ್ ನಿಮಗೆ ಬರುತ್ತದೆ:",
                todo=True,
            )
            + buttons(*APPROVER_BUTTONS[0]),
            t(
                "Then pay by UPI (simulated in the demo):",
                "ನಂತರ UPI ಮೂಲಕ ಪಾವತಿಸಿ (ಡೆಮೊದಲ್ಲಿ ಅನುಕರಣೆ):",
                todo=True,
            )
            + buttons(*APPROVER_BUTTONS[1]),
        ]
    )
    askers = _steps(
        [
            # Kannada from messages.py add_no_id
            t("Send hi to Ordr.", "Ordr ಗೆ hi ಕಳುಹಿಸಿ."),
            t("Tap Join.", "ಸೇರಿ ಒತ್ತಿ.", todo=True) + buttons(*ASKER_BUTTONS[0]),
            # Kannada from messages.py CHOOSE_LANG
            t("Choose your language.", "ನಿಮ್ಮ ಭಾಷೆ ಆಯ್ಕೆಮಾಡಿ.") + buttons(*ASKER_BUTTONS[1]),
            t(
                "Choose voice notes or text only.",
                "ಧ್ವನಿ ಸಂದೇಶ ಅಥವಾ ಬರಹ ಮಾತ್ರ ಆಯ್ಕೆಮಾಡಿ.",
                todo=True,
            )
            + buttons(*ASKER_BUTTONS[2]),
            t(
                "Speak your order as a voice note.",
                "ನಿಮ್ಮ ಆರ್ಡರ್ ಅನ್ನು ಧ್ವನಿ ಸಂದೇಶವಾಗಿ ಹೇಳಿ.",
                todo=True,
            ),
            t(
                "Ordr reads it back. Tap Confirm if it is right. You can tap Stop until it is "
                "approved.",
                "Ordr ಅದನ್ನು ಓದಿ ಹೇಳುತ್ತದೆ. ಸರಿಯಾಗಿದ್ದರೆ ಸರಿ, ಮುಂದುವರಿಸಿ ಒತ್ತಿ. ಒಪ್ಪುವವರೆಗೆ ನಿಲ್ಲಿಸಿ ಒತ್ತಬಹುದು.",
                todo=True,
            )
            + buttons(*ASKER_BUTTONS[3]),
        ]
    )
    lead = t(
        "Order groceries by voice note, in Kannada or English. "
        "Someone you trust approves and pays.",
        "ಕನ್ನಡ ಅಥವಾ ಇಂಗ್ಲಿಷ್‌ನಲ್ಲಿ ಧ್ವನಿ ಸಂದೇಶದಿಂದ ದಿನಸಿ ಆರ್ಡರ್ ಮಾಡಿ. ನೀವು ನಂಬುವವರು ಒಪ್ಪಿ ಪಾವತಿಸುತ್ತಾರೆ.",
        todo=True,
    )
    how_h = t("How it works", "ಇದು ಹೇಗೆ ಕೆಲಸ ಮಾಡುತ್ತದೆ", todo=True)
    cant_buy_h = t(
        "It can shop, but it can't buy.",
        "ಇದು ಶಾಪಿಂಗ್ ಮಾಡಬಹುದು, ಆದರೆ ಖರೀದಿಸಲಾಗದು.",
        todo=True,
    )
    cant_buy = t(
        "The AI can search the store and fill a cart. It has no tool that buys. "
        "An order is placed after the approver taps Approve and pay, "
        "and after Ordr's code checks the cart again.",
        "AI ಅಂಗಡಿಯಲ್ಲಿ ಹುಡುಕಿ ಕಾರ್ಟ್ ತುಂಬಿಸಬಹುದು. ಖರೀದಿಸುವ ಸಾಧನ ಅದಕ್ಕೆ ಇಲ್ಲ. "
        "ಒಪ್ಪುವವರು ಒಪ್ಪಿ ಪಾವತಿಸಿ ಒತ್ತಿದ ನಂತರ, "
        "ಮತ್ತು Ordr ನ ಕೋಡ್ ಕಾರ್ಟ್ ಅನ್ನು ಮತ್ತೆ ಪರಿಶೀಲಿಸಿದ ನಂತರ ಆರ್ಡರ್ ಆಗುತ್ತದೆ.",
        todo=True,
    )
    approvers_h = t("For approvers: the person who pays", "ಒಪ್ಪುವವರಿಗೆ: ಪಾವತಿಸುವವರು", todo=True)
    askers_h = t("For askers: the person who orders", "ಕೇಳುವವರಿಗೆ: ಆರ್ಡರ್ ಮಾಡುವವರು", todo=True)
    small_print = t(
        "Groceries and essentials only. UPI is simulated in the demo. "
        "The approval step is inspired by AP2 Cart Mandates.",
        "ದಿನಸಿ ಮತ್ತು ಅಗತ್ಯ ವಸ್ತುಗಳು ಮಾತ್ರ. ಡೆಮೊದಲ್ಲಿ UPI ಅನುಕರಣೆ. ಒಪ್ಪಿಗೆ ಹಂತವು AP2 Cart Mandates ನಿಂದ ಪ್ರೇರಿತ.",
        todo=True,
    )
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Ordr</title>
<meta name="description"
 content="Order groceries by voice note. Someone you trust approves and pays.">
<link rel="stylesheet" href="/static/ordr.css">
<link rel="stylesheet" href="/static/home.css">
<script src="/static/lang.js" defer></script>
</head>
<body>
<header class="top">
<div class="lang-toggle" hidden>
<button type="button" data-lang="en" lang="en">English</button>
<button type="button" data-lang="kn" lang="kn">ಕನ್ನಡ</button>
</div>
<img class="banner" src="/static/ordr-banner.png" width="1500" height="500"
 alt="Ordr. You say it. They approve it.">
</header>
<main>
<p class="lead">{lead}</p>
{_chat_section(link)}
<section id="how" class="card">
<h2>{how_h}</h2>
{how}
</section>
<section id="cant-buy" class="card accent">
<h2>{cant_buy_h}</h2>
<p>{cant_buy}</p>
</section>
<section id="approvers" class="card">
<h2>{approvers_h}</h2>
{approvers}
</section>
<section id="askers" class="card">
<h2>{askers_h}</h2>
{askers}
</section>
</main>
<footer>
<p class="notice">{_e(DEMO_NOTICE)}</p>
<p>{small_print}</p>
</footer>
</body>
</html>
"""


# ----- the server -----------------------------------------------------------------------------


def create_home_app(bot_link: str = "") -> Starlette:
    """GET only. The page and its files are read once, here, at start."""
    page = render(bot_link).encode("utf-8")
    files = {path: ((STATIC / name).read_bytes(), kind) for path, (name, kind) in ASSETS.items()}

    async def index(request: Request) -> Response:
        return Response(page, media_type="text/html; charset=utf-8", headers=HEADERS)

    def asset(path: str):
        body, kind = files[path]

        async def serve(request: Request) -> Response:
            return Response(body, media_type=kind, headers=HEADERS)

        return serve

    routes = [Route("/", index, methods=["GET"])]
    routes += [Route(path, asset(path), methods=["GET"]) for path in files]
    return Starlette(routes=routes)


def main() -> None:
    import uvicorn

    from ordr.config import Settings

    settings = Settings()
    app = create_home_app(settings.bot_link)
    uvicorn.run(app, host=HOST, port=settings.home_port, access_log=False)
