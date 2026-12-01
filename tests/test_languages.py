"""Row 2: each member's own language and voice, set only by their own button (PRD v1.5 s. 4)."""

import json

import pytest
from test_app import KID, PARENT, STRANGER, Live, make_app

from ordr.contracts import (
    LABELS_BY_LANG,
    MAX_LABEL_UNITS,
    OPTION_ACTIONS,
    Action,
    Role,
    button_label,
    label_units,
)
from ordr.gate import db as gdb
from ordr.gate import messages
from ordr.gate.messages import CHOOSE_LANG, LANGS, MessageTooLong, render


@pytest.fixture
def live(tmp_path):
    with Live(make_app(tmp_path)) as running:
        yield running


def member(live, number):
    return gdb.member_for_number(live.db.conn(), number)


async def ask(live, number, kind="lang") -> dict:
    response = await live.call("POST", "/internal/ask", number=number, json={"kind": kind})
    assert response.status_code == 200, response.text
    return response.json()


async def asked(live, number, kind="lang") -> dict:
    """Ask, then the one outbox row it wrote: the question with its buttons."""
    assert await ask(live, number, kind) == {"ok": True, "code": "asked"}
    [row] = await live.drain()
    assert row["number"] == number
    return row


def refs(row) -> set[str]:
    return {b["ref"] for b in row["buttons"]}


# ----- the labels ------------------------------------------------------------------------------


def test_every_label_fits_in_every_language_counted_the_strict_way():
    for labels, duplicates in LABELS_BY_LANG.values():
        assert set(labels) == set(Action) - OPTION_ACTIONS
        for text in [*labels.values(), *duplicates.values()]:
            assert 1 <= label_units(text) <= MAX_LABEL_UNITS, text
            assert "️" not in text  # no variation selector: it would count as well
    assert label_units("🔊") == 2 and label_units("✅") == 1 and label_units("ಕನ್ನಡ") == 5


def test_every_label_but_a_language_name_starts_with_an_emoji():
    for labels, _ in LABELS_BY_LANG.values():
        for action, text in labels.items():
            if action in (Action.LANG_EN, Action.LANG_KN):
                continue
            first = text[0]
            assert ord(first) > 0x2000 and not "ಀ" <= first <= "೿", text
            assert text[1] == " "


def test_labels_on_one_card_differ_in_both_languages():
    for lang in LANGS:
        for kind, role in [("kid_card", Role.KID), ("readback", Role.PARENT)]:
            for dup in (False, True):
                payload = {
                    "mandate_id": "m",
                    "lines": [{"name": "Atta", "pack": "5 kg", "qty": 1, "unit_price_paise": 1}],
                    "total_paise": 1,
                    "max_total_paise": 3001,
                    "address_text": "Home",
                    "asker_label": "Amma",
                    "is_duplicate": dup,
                }
                out = render(kind, role, payload, lang=lang, phrase="p")
                texts = [t for _, t in out.buttons]
                assert len(set(texts)) == len(texts)
                assert texts == [button_label(a, lang, dup) for a, _ in out.buttons]


def test_a_cart_that_fits_an_english_card_but_not_a_kannada_one_is_refused():
    def cart(n):
        return [
            {"name": f"Item {i}", "pack": "1 kg", "qty": 1, "unit_price_paise": 100}
            for i in range(n)
        ]

    def fits(lang, n):  # the read-back, worst case: every line usual, duplicate
        payload = {
            "mandate_id": "m",
            "lines": [{**line, "usual": True} for line in cart(n)],
            "total_paise": 100 * n,
            "max_total_paise": 100 * n + 3000,
            "address_text": "Home",
            "is_duplicate": True,
        }
        try:
            render("readback", Role.PARENT, payload, lang=lang)
        except MessageTooLong:
            return False
        return True

    n = next(n for n in range(1, 80) if fits("en", n) and not fits("kn", n))
    with pytest.raises(MessageTooLong):
        messages.check_fits(cart(n), {}, 100 * n, 100 * n + 3000, "Home")


# ----- asking ----------------------------------------------------------------------------------


async def test_the_word_only_asks_and_the_buttons_carry_a_fresh_prompt(live):
    row = await asked(live, PARENT)
    assert row["kind"] == "choose_lang" and row["text"] == CHOOSE_LANG
    assert [(b["action"], b["label"]) for b in row["buttons"]] == [
        ("lang_en", "English"),
        ("lang_kn", "ಕನ್ನಡ"),
    ]
    [prompt_id] = refs(row)
    stored = live.db.conn().execute("SELECT * FROM prompts WHERE prompt_id = ?", (prompt_id,))
    prompt = stored.fetchone()
    assert prompt["kind"] == "lang" and prompt["used_at"] is None
    assert prompt["member_id"] == member(live, PARENT)["member_id"]
    assert member(live, PARENT)["lang"] == "en"  # asking changed nothing


async def test_ask_refuses_strangers_and_other_kinds(live):
    for number in (STRANGER, None, ""):
        assert (await ask(live, number))["code"] == "not_found"
    assert (await ask(live, PARENT, "join"))["code"] == "not_found"  # join is for invitees
    for kind in ("choice", "add", "remove", "kn", ""):
        response = await live.call("POST", "/internal/ask", number=PARENT, json={"kind": kind})
        assert response.status_code == 422
    assert await live.outbox() == []


# ----- pressing --------------------------------------------------------------------------------


async def test_an_asker_switches_to_kannada_and_every_message_follows(live):
    [prompt_id] = refs(await asked(live, PARENT))
    assert await live.press("lang_kn", prompt_id, PARENT) == {"ok": True, "code": "lang_set"}
    assert member(live, PARENT)["lang"] == "kn"
    [done] = await live.drain()
    assert done["kind"] == "lang_set" and done["lang"] == "kn" and done["buttons"] == []
    assert done["text"] == messages.T["kn"]["lang_set"]
    events = live.db.conn().execute("SELECT data_json FROM audit_log WHERE event = 'member_lang'")
    assert [json.loads(r["data_json"])["lang"] for r in events] == ["kn"]
    await live.prepared()
    readback = next(r for r in await live.drain() if r["kind"] == "readback")
    assert readback["lang"] == "kn"
    assert [b["label"] for b in readback["buttons"]] == [
        "✅ ಸರಿ, ಮುಂದುವರಿಸಿ",
        "➕ ಇನ್ನೂ ಸೇರಿಸಿ",
        "❌ ನಿಲ್ಲಿಸಿ",
    ]


async def test_the_approver_chooses_kannada_and_gets_a_kannada_card(live):
    [prompt_id] = refs(await asked(live, KID))
    assert (await live.press("lang_kn", prompt_id, KID))["code"] == "lang_set"
    await live.drain()
    mandate_id = await live.prepared()
    [readback] = [r for r in await live.drain() if r["kind"] == "readback"]
    assert readback["lang"] == "en"  # the asker kept English
    assert (await live.press("confirm", mandate_id, PARENT))["code"] == "confirmed"
    card = next(r for r in await live.drain() if r["kind"] == "kid_card")
    assert card["number"] == KID and card["lang"] == "kn"
    assert "ಅವರಿಂದ ಆರ್ಡರ್" in card["text"] and "ಸುರಕ್ಷಿತ ಪದ" in card["text"]
    assert [b["label"] for b in card["buttons"]][0] == "✅ ಒಪ್ಪಿ, ಪಾವತಿಸಿ"
    assert all(b["ref"] == mandate_id for b in card["buttons"])


async def test_voice_off_stops_voice_notes(live):
    [prompt_id] = refs(await asked(live, PARENT, "voice"))
    assert (await live.press("voice_off", prompt_id, PARENT))["code"] == "voice_set"
    assert member(live, PARENT)["voice"] == 0
    [done] = await live.drain()
    assert done["kind"] == "voice_set" and done["speak"] is False
    await live.prepared()
    readback = next(r for r in await live.drain() if r["kind"] == "readback")
    assert readback["speak"] is False


# ----- what never counts -----------------------------------------------------------------------


async def test_a_wrong_number_changes_nothing(live):
    [prompt_id] = refs(await asked(live, PARENT))
    for number in (KID, STRANGER):
        out = await live.press("lang_kn", prompt_id, number)
        assert out == {"ok": False, "code": "not_found"}
    assert member(live, PARENT)["lang"] == "en"
    assert member(live, KID)["lang"] == "en"
    used = live.db.conn().execute("SELECT used_at FROM prompts").fetchone()["used_at"]
    assert used is None and await live.outbox() == []


async def test_an_old_button_changes_nothing(live):
    [old] = refs(await asked(live, PARENT))
    [new] = refs(await asked(live, PARENT))
    assert (await live.press("lang_kn", old, PARENT))["code"] == "not_current"
    assert member(live, PARENT)["lang"] == "en"
    assert (await live.press("lang_kn", new, PARENT))["code"] == "lang_set"
    await live.drain()
    assert (await live.press("lang_en", new, PARENT))["code"] == "not_current"  # used
    assert member(live, PARENT)["lang"] == "kn" and await live.outbox() == []


async def test_a_language_button_cannot_set_voice_or_touch_an_order(live):
    [prompt_id] = refs(await asked(live, PARENT))
    for action in ("voice_off", "confirm", "join"):
        assert (await live.press(action, prompt_id, PARENT))["code"] == "not_found"
    mandate_id = await live.prepared()
    await live.drain()
    assert (await live.press("lang_kn", mandate_id, PARENT))["code"] == "not_found"
    assert live.state(mandate_id) == "PREPARED"
    assert (member(live, PARENT)["lang"], member(live, PARENT)["voice"]) == ("en", 1)


async def test_a_question_whose_prompt_was_used_before_sending_is_dropped(live):
    assert (await ask(live, PARENT))["code"] == "asked"
    [question] = await live.outbox()  # fetched, not yet acknowledged
    [prompt_id] = refs(question)
    assert (await live.press("lang_kn", prompt_id, PARENT))["code"] == "lang_set"
    assert [r["kind"] for r in await live.outbox()] == ["lang_set"]


async def test_a_removed_member_cannot_ask_or_press(live):
    [prompt_id] = refs(await asked(live, PARENT))
    with live.db.tx() as conn:
        gdb.remove_member(conn, member(live, PARENT)["member_id"])
    assert (await ask(live, PARENT))["code"] == "not_found"
    assert (await live.press("lang_kn", prompt_id, PARENT))["code"] == "not_found"
