"""Checks on untrusted text: the model's questions to the asker, and store product names.

Both can carry an injection or a scam: a phone number, a link, a UPI handle, a request for an OTP
or PIN. A question with any of these is never sent (the bot sends fixed text instead). A product
name has them cut out before the model sees it, and is cut to 80 characters.

Pack sizes must survive: "1 kg or 2 kg?" and "500 ml.in a pack?" are fine.
"""

import re

MAX_PRODUCT_TEXT = 80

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


def question_problem(text: str) -> str | None:
    """Why this question must not be sent, or None if it is fine.

    One of "digits", "link", "handle", "secret". Never the text itself: it goes to the audit log.
    """
    if _DIGITS.search(text):
        return "digits"
    if _LINK.search(text):
        return "link"
    if "@" in text:
        return "handle"
    if _SECRET.search(text) or any(word in text for word in _SECRET_KN):
        return "secret"
    return None


def clean_product_text(text: str, limit: int = MAX_PRODUCT_TEXT) -> str:
    """A store's product name or brand, safe to show the model: links, handles and long digit
    runs cut out, spaces squeezed, at most `limit` characters."""
    out = _LINK.sub(" ", str(text))
    out = _HANDLE.sub(" ", out)
    out = _DIGITS.sub(" ", out)
    out = " ".join(out.split())
    return out[:limit].rstrip()
