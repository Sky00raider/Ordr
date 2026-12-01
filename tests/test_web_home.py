"""Home page (PRD v1.5 s. 9A): explains and links only. No forms, no data, strict CSP."""

import re

import pytest
from fastapi.testclient import TestClient

from ordr.contracts import LABELS, LABELS_KN
from ordr.web import home
from ordr.web.home import (
    DEMO_NOTICE,
    SHOWN_ACTIONS,
    BadBotLink,
    check_bot_link,
    create_home_app,
    render,
)

LINK = "https://t.me/ordr_demo_bot"


def client(link: str = LINK) -> TestClient:
    return TestClient(create_home_app(link), base_url="http://127.0.0.1:8008")


def page(link: str = LINK) -> str:
    response = client(link).get("/")
    assert response.status_code == 200
    return response.text


def test_csp_and_security_headers_on_page_and_files():
    c = client()
    for path in ("/", "/static/ordr.css", "/static/home.css", "/static/lang.js"):
        response = c.get(path)
        assert response.status_code == 200
        csp = response.headers["content-security-policy"]
        assert "default-src 'none'" in csp
        assert "form-action 'none'" in csp
        assert "frame-ancestors 'none'" in csp
        assert "unsafe-inline" not in csp
        assert response.headers["x-content-type-options"] == "nosniff"


def test_no_forms_or_inputs():
    html = page().lower()
    for tag in ("<form", "<input", "<textarea", "<select", "<iframe", "<object", "<embed"):
        assert tag not in html
    # The only buttons are the language toggle, which sends nothing.
    assert html.count("<button") == 2


def test_no_external_urls_except_the_bot_link():
    html = page()
    assert re.findall(r"(?:https?:)?//[^\s\"'<>]+", html) == [LINK]
    assert "<script>" not in html  # no inline script: CSP allows only /static files
    assert " style=" not in html


def test_no_external_urls_without_a_bot_link():
    html = page("")
    assert re.findall(r"(?:https?:)?//", html) == []
    assert 'class="qr"' not in html
    assert 'id="chat"' not in html


def test_bot_link_and_qr_shown_when_set():
    html = page()
    assert f'href="{LINK}"' in html
    assert 'class="qr"' in html and "<svg" in html
    assert "Telegram for testing" in html


@pytest.mark.parametrize(
    "bad",
    [
        "http://t.me/ordr_demo_bot",
        "https://evil.example/ordr",
        'https://t.me/ordr"><script>',
        "javascript:alert(1)",
        "https://t.me/",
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
    assert (
        check_bot_link("https://wa.me/15551234567?text=hi") == "https://wa.me/15551234567?text=hi"
    )
    assert check_bot_link("") == ""


def test_both_languages_render():
    html = page()
    assert html.count('class="t-en"') == html.count('class="t-kn"')
    assert html.count('class="t-en"') > 20
    assert home._e("It can shop, but it can't buy.") in html
    assert "ನಿಮ್ಮ ಭಾಷೆ ಆಯ್ಕೆಮಾಡಿ." in html  # from messages.py CHOOSE_LANG
    assert 'data-lang="kn"' in html and 'data-lang="en"' in html
    assert "TODO(Farzin)" in html  # new Kannada is marked for a native speaker's check


def test_button_pictures_match_contract_labels():
    html = page()
    found = re.findall(
        r'<span class="chat-btn" data-action="([a-z_]+)">'
        r'<span class="t-en" lang="en">(.*?)</span>'
        r'<span class="t-kn" lang="kn">(.*?)</span></span>',
        html,
    )
    assert sorted(a for a, _, _ in found) == sorted(a.value for a in SHOWN_ACTIONS)
    by_value = {a.value: a for a in SHOWN_ACTIONS}
    for action, en, kn in found:
        assert en == home._e(LABELS[by_value[action]])
        assert kn == home._e(LABELS_KN[by_value[action]])


def test_demo_notice_exact():
    assert DEMO_NOTICE == (
        "Demo store modelled on Swiggy Instamart's published MCP tools. "
        "Not affiliated with Swiggy. No real orders. Live access pending."
    )
    assert home._e(DEMO_NOTICE) in page()


def test_no_banned_claims_or_numbers():
    html = page().replace(home._e(DEMO_NOTICE), "").lower()
    for phrase in (
        " first ",
        "proves",
        "immutable",
        "live swiggy",
        "fully automatic",
        "scam",
        "real order",
        "accuracy",
    ):
        assert not re.search(rf"{re.escape(phrase.strip())}", html), phrase
    assert not re.search(r"\d{7,}", render(""))  # no phone numbers or ids


def test_get_only():
    c = client()
    assert c.post("/").status_code == 405
    assert c.get("/static/../home.py").status_code == 404
    assert c.get("/state.json").status_code == 404
