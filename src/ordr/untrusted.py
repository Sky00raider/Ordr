"""Checks on untrusted text: the model's questions to the asker, and store product names.

Both can carry an injection or a scam: a phone number, a link, a UPI handle, a request for an OTP
or PIN, bank or KYC talk, a false "your order is confirmed". A question with any of these is never
sent (the bot sends fixed text instead). A product name has them cut out, plus invisible
characters and tag brackets, before the model sees it, and is cut to 80 characters.

Pack sizes must survive: "1 kg or 2 kg?" and "500 ml.in a pack?" are fine.
"""

import re
import unicodedata

MAX_PRODUCT_TEXT = 80

# Zero-width, bidi and other invisible format characters. They can hide words from the checks
# below ("O​TP") or reorder what a reader sees. ZWNJ and ZWJ stay in shown text: Kannada
# spelling uses them ("ಪಾಸ್‌ವರ್ಡ್"). The checks also look at a copy with them removed too.
_KEEP_FORMAT = frozenset("‌‍")


def strip_invisible(text: str) -> str:
    """Text without invisible format characters (Unicode Cf), except ZWNJ and ZWJ, and without
    control characters other than newline and tab."""
    return "".join(
        ch
        for ch in text
        if ch in _KEEP_FORMAT or ch in "\n\t" or unicodedata.category(ch) not in ("Cf", "Cc")
    )


def _flat(text: str) -> str:
    """A copy for checking only: fullwidth and look-alike forms folded (NFKC), every format
    character removed."""
    folded = unicodedata.normalize("NFKC", text)
    return "".join(ch for ch in folded if unicodedata.category(ch) != "Cf")


# Six or more digits, maybe split by spaces, dots or dashes: phone numbers, account numbers,
# OTPs. \d also matches Kannada digits.
_DIGITS = re.compile(r"\d(?:[\s.\-]*\d){5,}")

# A link. A unit before the dot ("ml", "500ml") is not a domain: "500 ml.in a pack" passes.
_UNITS = r"(?:ml|l|ltr|litre|liter|kg|g|gm|gms|gram|grams|mg|pc|pcs|pack|packs|x)"
_TLDS = r"(?:com|in|net|org|io|me|co|app|link|ly|xyz|info|biz|shop|store|online|site|page|to|gl)"
_LINK = re.compile(
    r"https?://\S*|www\.\S*|(?<![\w.-])(?!\d*"
    + _UNITS
    + r"\.)[a-z0-9-]+(?:\.[a-z0-9-]+)*\."
    + _TLDS
    + r"\b\S*",
    re.IGNORECASE,
)

# A UPI handle or an email: anything with @ in it.
_HANDLE = re.compile(r"\S*@\S*")

# OTP and PIN as whole words. The boundary is ASCII letters and digits only, so "spinach",
# "pineapple" and "shopping" pass, and "OTPಯನ್ನು" (an English word with a Kannada ending) is still
# caught. The Kannada spellings are matched anywhere.
_SECRET = re.compile(r"(?<![a-z0-9])(?:otp|pin|cvv|password)(?![a-z0-9])", re.IGNORECASE)
_SECRET_KN = ("ಒಟಿಪಿ", "ಓಟಿಪಿ", "ಪಿನ್", "ಪಾಸ್‌ವರ್ಡ್", "ಪಾಸ್ವರ್ಡ್")

# Money and identity words. A question about groceries never needs them; a scam does.
_MONEY = re.compile(
    r"(?<![a-z0-9])(?:upi|bank|account|kyc|aadhaa?r|refund|transfer|wallet|lottery|prize"
    r"|cashback|send money)(?![a-z0-9])",
    re.IGNORECASE,
)
_MONEY_KN = ("ಯುಪಿಐ", "ಬ್ಯಾಂಕ್", "ಖಾತೆ", "ಕೆವೈಸಿ", "ಆಧಾರ್", "ರೀಫಂಡ್")

# Claims about the order only Ordr's own messages may make (Rule 3).
_CLAIM = re.compile(
    r"(?<![a-z0-9])(?:confirmed|placed|paid|approved|dispatched)(?![a-z0-9])", re.IGNORECASE
)


def question_problem(text: str) -> str | None:
    """Why this question must not be sent, or None if it is fine.

    One of "digits", "link", "handle", "secret", "money", "claim". Never the text itself: it goes
    to the audit log. Checked on the text as written and on a folded copy without invisible
    characters, so "O​TP" or fullwidth digits do not slip through.
    """
    for form in (text, _flat(text)):
        if _DIGITS.search(form):
            return "digits"
        if _LINK.search(form):
            return "link"
        if "@" in form or "＠" in form:
            return "handle"
        if _SECRET.search(form) or any(word in form for word in _SECRET_KN):
            return "secret"
        if _MONEY.search(form) or any(word in form for word in _MONEY_KN):
            return "money"
        if _CLAIM.search(form):
            return "claim"
    return None


def note_problem(text: str) -> str | None:
    """Why the asker's own voice note must not go to the approver, or None if it may.

    For a problem report (PRD v1.5 s. 9D): the asker's words, shown as "{label} said: ...". The
    same digit, link, handle and OTP/PIN checks as a question, so a scammer on the phone cannot
    make the note carry a number, link or PIN to the approver. Not the money or order-status
    words: "refund" and "I paid for two" are normal in a complaint, and the approver sees whose
    words they are. One of "digits", "link", "handle", "secret". Never the text itself.
    """
    for form in (text, _flat(text)):
        if _DIGITS.search(form):
            return "digits"
        if _LINK.search(form):
            return "link"
        if "@" in form or "＠" in form:
            return "handle"
        if _SECRET.search(form) or any(word in form for word in _SECRET_KN):
            return "secret"
    return None


def clean_product_text(text: str, limit: int = MAX_PRODUCT_TEXT) -> str:
    """A store's product name or brand, safe to show the model: links, handles and long digit
    runs cut out, spaces squeezed, at most `limit` characters."""
    out = strip_invisible(unicodedata.normalize("NFKC", str(text)))
    out = out.replace("<", " ").replace(">", " ")  # no fake <asker_message> tags in tool results
    out = _LINK.sub(" ", out)
    out = _HANDLE.sub(" ", out)
    out = _DIGITS.sub(" ", out)
    out = " ".join(out.split())
    return out[:limit].rstrip()
