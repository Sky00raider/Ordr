"""Home page (PRD v1.5 s. 9A): explains and links only. No forms, no data, strict CSP."""

import hashlib
import re

import pytest
from fastapi.testclient import TestClient

from ordr.contracts import LABELS, LABELS_KN, Action
from ordr.web import home
from ordr.web.home import (
    DEMO_NOTICE,
    BadBotLink,
    check_bot_link,
    create_home_app,
    load_caps,
    render,
)

LINK = "https://t.me/ordr_demo_bot"
CAPS = (150000, 600000)
# Every button a person meets, shown as a picture somewhere on the page.
SHOWN = {
    Action.JOIN,
    Action.DECLINE_JOIN,
    Action.LANG_EN,
    Action.LANG_KN,
    Action.VOICE_ON,
    Action.VOICE_OFF,
    Action.CONFIRM,
    Action.ADD_MORE,
    Action.STOP,
    Action.APPROVE,
    Action.REJECT,
    Action.PAY,
    Action.DONT_PAY,
}


def client(link: str = LINK, caps=CAPS) -> TestClient:
    return TestClient(create_home_app(link, caps=caps), base_url="http://127.0.0.1:8008")


def page(link: str = LINK, caps=CAPS) -> str:
    response = client(link, caps).get("/")
    assert response.status_code == 200
    return response.text


def test_csp_and_security_headers_on_page_and_files():
    c = client()
    for path in home.ASSETS:
        response = c.get(path)
        assert response.status_code == 200, path
        csp = response.headers["content-security-policy"]
        assert "default-src 'none'" in csp
        assert "font-src 'self'" in csp
        assert "form-action 'none'" in csp
        assert "frame-ancestors 'none'" in csp
        assert "unsafe-inline" not in csp and "unsafe-eval" not in csp
        assert response.headers["x-content-type-options"] == "nosniff"
    assert c.get("/").headers["content-security-policy"] == home.CSP


def test_no_forms_or_inputs():
    html = page().lower()
    for tag in ("<form", "<input", "<textarea", "<select", "<iframe", "<object", "<embed"):
        assert tag not in html
    # Real buttons only switch the language or role tab, or move the on-page simulation along.
    # None submits anything.
    buttons = re.findall(r"<button[^>]*>", html)
    assert buttons
    for tag in buttons:
        assert 'type="button"' in tag
        assert any(k in tag for k in ("data-lang=", 'role="tab"', "data-sim=", "data-sim-ctl="))


def test_scripts_make_no_network_requests():
    """The simulation and every other script stay on the page: nothing is sent anywhere."""
    c = client()
    for path, (_, kind) in home.ASSETS.items():
        if not kind.startswith("text/javascript"):
            continue
        body = c.get(path).text
        for api in (
            "fetch(",
            "XMLHttpRequest",
            "sendBeacon",
            "WebSocket",
            "EventSource",
            ".submit(",
        ):
            assert api not in body, (path, api)


def test_simulation_uses_the_real_templates():
    html = page()
    assert "Simulation on this page only. Nothing is sent or ordered." in html
    # Every bot step is the real template output for the made-up cart.
    for text in (
        "Sent to your approver for approval:",
        "Stopped. Nothing was ordered.",
        "Order from Amma:",
        "You rejected this order. Nothing was ordered.",
        "Your approver rejected this order. Nothing was ordered.",
        "⛔ Order blocked",
        "Store total now: Rs 405.",
        "Your order is placed at the store. Pay to complete it.",
        "Paid. Your order is confirmed.",
        "The order was not paid, and the store has closed it.",
    ):
        assert text in html, text
    # Simulation buttons carry the contract labels too.
    for action, en, kn in re.findall(
        r'<button type="button" class="chat-btn chat-btn--\w+" data-sim="([a-z_]+)">'
        r'<span class="t-en" lang="en">(.*?)</span><span class="t-kn" lang="kn">(.*?)</span>',
        html,
    ):
        assert en == home._e(LABELS[Action(action)])
        assert kn == home._e(LABELS_KN[Action(action)])
    assert set(re.findall(r'data-sim="([a-z_]+)"', html)) == {
        "confirm",
        "add_more",
        "stop",
        "approve",
        "reject",
        "pay",
        "dont_pay",
    }


def test_no_external_urls_except_the_bot_link():
    html = page()
    assert set(re.findall(r"(?:https?:)?//[^\s\"'<>]+", html)) == {LINK}
    assert "<script>" not in html  # no inline script: CSP allows only /static files
    assert " style=" not in html  # no inline styles either


def test_no_external_urls_without_a_bot_link():
    html = page("")
    assert re.findall(r"(?:https?:)?//", html) == []
    assert 'class="qr' not in html
    assert 'class="cta' not in html


def test_bot_link_and_qr_shown_when_set():
    html = page()
    assert html.count(f'href="{LINK}"') == 3  # hero button, QR card, footer button
    assert 'class="qr"' in html and "<svg" in html
    assert "Open Ordr on Telegram" in html
    assert "Telegram for testing" in html


def test_whatsapp_short_link_accepted():
    link = "https://wa.me/message/ABCDEF123"
    html = page(link)
    assert "Open Ordr on WhatsApp" in html
    assert "Telegram for testing" not in html


@pytest.mark.parametrize(
    "bad",
    [
        "https://wa.me/919800000001",  # a phone number in the page and the QR code
        "https://wa.me/919800000001?text=hi",
        "https://t.me/ordr_demo_bot?start=home",  # would reach the bot as text
        "http://t.me/ordr_demo_bot",
        "https://evil.example/ordr",
        'https://t.me/ordr"><script>',
        "javascript:alert(1)",
        "https://t.me/",
        "https://t.me/abc",
        "https://t.me/" + "a" * 300,
    ],
)
def test_bad_bot_link_refused_at_start(bad):
    with pytest.raises(BadBotLink):
        check_bot_link(bad)
    with pytest.raises(BadBotLink):
        create_home_app(bad)


def test_good_links_accepted():
    assert check_bot_link(" https://t.me/ordr_demo_bot ") == LINK
    assert check_bot_link("https://wa.me/message/AB12CD") == "https://wa.me/message/AB12CD"
    assert check_bot_link("") == ""


def test_both_languages_render():
    html = page()
    assert html.count('class="t-en"') == html.count('class="t-kn"')
    assert html.count('class="t-en"') > 40
    assert home._e("It can shop, but it can't buy.") in html
    assert "ನಿಮ್ಮ ಭಾಷೆ ಆಯ್ಕೆಮಾಡಿ." in html  # from messages.py CHOOSE_LANG
    assert 'data-lang="kn"' in html and 'data-lang="en"' in html
    assert "TODO(Farzin)" in html  # new Kannada is marked for a native speaker's check


def test_button_pictures_match_contract_labels():
    html = page()
    found = re.findall(
        r'<span class="chat-btn chat-btn--(go|no|plain)" data-action="([a-z_]+)">'
        r'<span class="t-en" lang="en">(.*?)</span>'
        r'<span class="t-kn" lang="kn">(.*?)</span></span>',
        html,
    )
    assert {Action(action) for _, action, _, _ in found} == SHOWN
    for kind, action, en, kn in found:
        assert en == home._e(LABELS[Action(action)])
        assert kn == home._e(LABELS_KN[Action(action)])
        # Colour is never the only cue, but yes and no must still look different.
        if Action(action) in (Action.CONFIRM, Action.APPROVE, Action.JOIN, Action.PAY):
            assert kind == "go"
        if Action(action) in (Action.STOP, Action.REJECT, Action.DECLINE_JOIN, Action.DONT_PAY):
            assert kind == "no"


def test_chat_previews_are_the_real_templates():
    html = page()
    # Rendered by gate/messages.py from the made-up cart, not copied by hand.
    assert "Please check your order:" in html
    assert "2 x Toned Milk, 500 ml: Rs 60" in html
    assert "Order from Amma:" in html
    assert "Safe phrase: mango" in html
    assert "I heard: 2 packets of milk and 5 kg atta" in html
    assert "ದಯವಿಟ್ಟು ನಿಮ್ಮ ಆರ್ಡರ್ ಪರಿಶೀಲಿಸಿ:" in html
    assert "Preview: tap inside chat" in html


def test_caps_come_from_policy(tmp_path):
    assert "Rs 1,500 per order and Rs 6,000 a month" in page()
    assert "Spending caps" not in page(caps=None)
    assert load_caps(tmp_path / "missing.json") is None
    assert load_caps("policy.json") == CAPS


def test_demo_notice_exact():
    assert DEMO_NOTICE == (
        "Demo store modelled on Swiggy Instamart's published MCP tools. "
        "Not affiliated with Swiggy. No real orders. Live access pending."
    )
    assert home._e(DEMO_NOTICE) in page()


def test_no_banned_claims_or_numbers():
    html = page().replace(home._e(DEMO_NOTICE), "").lower()
    for phrase in (
        "first",
        "proves",
        "immutable",
        "live swiggy",
        "fully automatic",
        "scam",
        "real order",
        "accuracy",
    ):
        assert not re.search(rf"\b{re.escape(phrase)}\b", html), phrase
    assert not re.search(r"\d{7,}", render(""))  # no phone numbers or ids


def test_scripts_are_local_and_served():
    html = page()
    scripts = re.findall(r'<script src="([^"]+)" defer></script>', html)
    assert scripts == [
        "/static/lang.js",
        "/static/vendor/anime.umd.min.js",
        "/static/motion.js",
        "/static/home.js",
        "/static/sim.js",
    ]
    c = client()
    for src in scripts:
        response = c.get(src)
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/javascript")


def test_fonts_are_local_and_licensed():
    c = client()
    css = c.get("/static/ordr.css").text
    for url in re.findall(r"url\(([^)]+)\)", css):
        assert not url.startswith(("http", "//"))
        response = c.get("/static/" + url)
        assert response.status_code == 200
        assert response.headers["content-type"] == "font/woff2"
        assert response.content[:4] == b"wOF2"
    fonts = home.STATIC / "fonts"
    assert (fonts / "OFL-baloo-tamma-2.txt").is_file()
    assert (fonts / "OFL-noto-sans-kannada.txt").is_file()


def test_vendored_anime_is_the_pinned_file():
    vendor = home.STATIC / "vendor"
    body = (vendor / "anime.umd.min.js").read_bytes()
    assert b"@version v4.5.0" in body[:200]
    assert b"eval(" not in body and b"new Function" not in body  # CSP blocks both
    assert not re.search(rb"https?://", body)  # no outside requests
    assert hashlib.sha256(body).hexdigest() in (vendor / "README.md").read_text(encoding="utf-8")
    assert (vendor / "anime-LICENSE.md").is_file()


def test_get_only():
    c = client()
    assert c.post("/").status_code == 405
    assert c.get("/static/../home.py").status_code == 404
    assert c.get("/state.json").status_code == 404
