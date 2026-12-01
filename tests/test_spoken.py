"""Spoken scripts for voice-on askers (PRD v1.5 s. 9E, UX-A). Code-written, short, no address."""

import re

import pytest

from ordr.bot.outbox import Button
from ordr.bot.tts import spoken_text
from ordr.contracts import Role
from ordr.gate.messages import render, say_money, say_pack

ADDRESS = "Flat 402, Sri Lakshmi Residency, 8th Main Road, Malleshwaram, Bengaluru 560003"
LINES = [
    {"name": "Annapurna Whole Wheat Atta", "pack": "5 kg", "qty": 1, "unit_price_paise": 28500},
    {"name": "Kaveri Toned Milk", "pack": "1 L", "qty": 1, "unit_price_paise": 6000},
]
CARD = {
    "mandate_id": "m1",
    "lines": LINES,
    "fees_paise": {},
    "total_paise": 34500,
    "max_total_paise": 37500,
    "address_text": ADDRESS,
    "is_duplicate": False,
}
TWELVE = [
    {
        "name": f"Brightfield Premium Item Number {i}",
        "pack": "500 g",
        "qty": 2,
        "unit_price_paise": 6100,
    }
    for i in range(12)
]
PAYLOADS = {
    "readback": CARD,
    "sent_to_kid": {**CARD, "buttons": ["change", "urgent", "stop"]},
    "held": {"mandate_id": "m1"},
    "rejected": {"mandate_id": "m1"},
    "stopped": {"mandate_id": "m1", "do_not_pay": True, "order_id": "ORD1234567"},
    "receipt": {**CARD, "order_id": "ORD1234567"},
    "delivery_status": {
        "mandate_id": "m1",
        "stage": "OUT_FOR_DELIVERY",
        "minutes_left": 6,
        "items": ["Annapurna Whole Wheat Atta"],
        "more": 0,
    },
}


def clean(script: str) -> None:
    assert "Rs" not in script and "ರೂ " not in script
    assert " x " not in script
    assert not re.search(r"\d{6,}", script)
    assert "Malleshwaram" not in script and "560003" not in script
    assert "375" not in script  # never the ceiling


@pytest.mark.parametrize("lang", ["en", "kn"])
@pytest.mark.parametrize("kind", sorted(PAYLOADS))
def test_every_asker_kind_has_a_short_clean_spoken_script(kind, lang):
    out = render(kind, Role.PARENT, PAYLOADS[kind], lang=lang)
    assert out.speak and out.spoken
    clean(out.spoken)
    assert len(out.spoken) < len(out.text) or kind in ("rejected", "stopped")


@pytest.mark.parametrize("lang", ["en", "kn"])
def test_held_for_review_has_its_own_script(lang):
    out = render("held", Role.PARENT, {"mandate_id": "m1", "review": True}, lang=lang)
    assert (
        out.spoken
        and out.spoken != render("held", Role.PARENT, {"mandate_id": "m1"}, lang=lang).spoken
    )


def test_readback_script_names_items_packs_and_total_only():
    out = render("readback", Role.PARENT, {**CARD, "asker_label": "Amma"}, lang="en")
    assert out.spoken == (
        "Amma, your list: Annapurna Whole Wheat Atta, 5 kilo. Kaveri Toned Milk, 1 litre. "
        "Total 345 rupees."
    )
    assert "Confirm" not in out.spoken  # the bot adds one hint per button


def test_readback_without_a_label_starts_with_your_list():
    out = render("readback", Role.PARENT, CARD, lang="en")
    assert out.spoken.startswith("Your list: Annapurna")


def test_quantity_units_paise_and_multipacks_are_spoken():
    lines = [
        {"name": "Kaveri Toned Milk", "pack": "500 ml", "qty": 3, "unit_price_paise": 3000},
        {"name": "Marie Biscuits", "pack": "4 x 100 g", "qty": 1, "unit_price_paise": 8050},
    ]
    out = render("readback", Role.PARENT, {**CARD, "lines": lines, "total_paise": 17050}, lang="en")
    assert "3 of Kaveri Toned Milk, 500 millilitre." in out.spoken
    assert "Marie Biscuits, 4 packs of 100 gram." in out.spoken
    assert out.spoken.endswith("Total 170 rupees 50 paise.")
    assert say_pack("6 pcs", "kn") == "6 ಪೀಸ್" and say_pack("1 L", "kn") == "1 ಲೀಟರ್"
    assert say_money(150000, "kn") == "1,500 ರೂಪಾಯಿ"


@pytest.mark.parametrize("lang", ["en", "kn"])
def test_twelve_items_say_three_and_a_count_under_400_chars(lang):
    total = sum(ln["qty"] * ln["unit_price_paise"] for ln in TWELVE)
    card = {**CARD, "lines": TWELVE, "total_paise": total, "asker_label": "Amma"}
    out = render("readback", Role.PARENT, card, lang=lang)
    clean(out.spoken)
    assert "Number 2" in out.spoken and "Number 3" not in out.spoken
    assert "9" in out.spoken  # and 9 more items
    buttons = [Button(action=a, ref="m1", label=t) for a, t in out.buttons]
    assert len(spoken_text(out.spoken, buttons, lang)) < 400


@pytest.mark.parametrize("lang", ["en", "kn"])
def test_a_duplicate_read_back_warns_in_one_sentence(lang):
    plain = render("readback", Role.PARENT, CARD, lang=lang).spoken
    dup = render("readback", Role.PARENT, {**CARD, "is_duplicate": True}, lang=lang).spoken
    assert dup.endswith(plain) and dup != plain
    assert dup[: len(dup) - len(plain)].count(".") == 1


def test_add_item_keeps_the_added_line_as_its_script():
    added = [{"name": "Kaveri Toned Milk", "pack": "1 L", "qty": 1}]
    out = render("readback", Role.PARENT, {**CARD, "added": added}, lang="en")
    assert out.spoken.startswith("Added: 1 x Kaveri Toned Milk (1 L).")


def test_the_approver_card_still_shows_the_ceiling():
    card = {**CARD, "asker_label": "Amma", "buttons": ["approve", "reject"]}
    out = render("kid_card", Role.KID, card, lang="en", phrase="purple tiger")
    assert "up to Rs 375" in out.text and not out.speak


@pytest.mark.parametrize("lang", ["en", "kn"])
def test_asker_text_has_no_ceiling(lang):
    for kind in ("readback", "sent_to_kid"):
        text = render(kind, Role.PARENT, PAYLOADS[kind], lang=lang).text
        assert "375" not in text
