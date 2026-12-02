"""Tap choices, gate side (PRD v1.5 s. 5): the choice endpoint and the Pick press.

The model gives a question and item IDs. The gate takes every option from this household's
search cache (last 15 minutes, in stock) or refuses the whole request, writes the labels from
the store's name and pack, and queues the question. A Pick resolves the option from the stored
prompt, so the model never supplies the chosen ID.
"""

import json
from datetime import timedelta

import pytest
from test_actions import ActWorld
from test_app import Live, make_app
from test_service import KID, MILK, PARENT, STRANGER, T0

from ordr.contracts import Action, Role, label_units
from ordr.gate import db as gdb
from ordr.gate import messages
from ordr.gate.actions import choice_names, pick_sentence

MILK_500 = ("sku_nandini_toned_500ml", "spin_nandini_toned_500ml")
GREEN_500 = ("sku_greenmeadow_fc_500ml", "spin_greenmeadow_fc_500ml")
GREEN_1L = ("sku_greenmeadow_fc_1l", "spin_greenmeadow_fc_1l")
MILKS = [MILK_500, MILK, GREEN_500, GREEN_1L]


@pytest.fixture
def w(tmp_path, monkeypatch):
    world = ActWorld(tmp_path, monkeypatch)
    yield world
    world.db.close()


def opts(*ids: tuple[str, str]) -> list[dict]:
    return [{"sku_id": sku, "spin_id": spin} for sku, spin in ids]


def cache(w, sku: str, name: str, pack: str, *, in_stock=True, hid=None, at=None) -> tuple:
    """A search result written straight into the cache, as a store could send it."""
    product = {
        "sku_id": sku,
        "spin_id": f"spin_{sku}",
        "name": name,
        "brand": "",
        "pack": pack,
        "price_paise": 5000,
        "in_stock": in_stock,
        "max_qty": 5,
    }
    with w.db.tx() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO search_results (household_id, sku_id, spin_id, "
            "payload_json, seen_at) VALUES (?, ?, ?, ?, ?)",
            (hid or w.hid, sku, f"spin_{sku}", json.dumps(product), gdb.iso(at or w.now[0])),
        )
    return sku, f"spin_{sku}"


def rows(w, kind: str) -> list[dict]:
    found = w.db.conn().execute(
        "SELECT member_id, payload_json FROM outbox WHERE kind = ? ORDER BY id", (kind,)
    )
    return [{"to": r["member_id"], **json.loads(r["payload_json"])} for r in found]


def prompts(w) -> int:
    return w.db.conn().execute("SELECT COUNT(*) FROM prompts WHERE kind = 'choice'").fetchone()[0]


def audit(w, event: str) -> list[dict]:
    found = w.db.conn().execute(
        "SELECT data_json FROM audit_log WHERE event = ? ORDER BY seq", (event,)
    )
    return [json.loads(r[0]) for r in found]


def shown(w, lang="en") -> messages.Rendered:
    (row,) = rows(w, "choice_ask")
    return messages.render("choice_ask", Role.PARENT, row, lang=lang)


async def asked(w, *ids, question="Which milk?") -> str:
    await w.search("milk")
    out = w.actions.choice(PARENT, question, opts(*ids))
    assert out["code"] == "asked", out
    return out["prompt_id"]


async def pick(w, prompt_id: str, option: int | None, number=PARENT, mid=None) -> dict:
    action = "say_again" if option is None else "pick"
    w._n += 1
    return await w.actions.act(number, mid or f"c{w._n}", action, prompt_id, option)


# ----- making a choice ---------------------------------------------------------------------


async def test_two_options_are_buttons_plus_say_again_written_from_store_data(w):
    prompt_id = await asked(w, MILK_500, GREEN_500)
    (row,) = rows(w, "choice_ask")
    assert row["to"] == w.asker_id and row["prompt_id"] == prompt_id
    assert row["question"] == "Which milk?"
    assert row["options"] == [
        {"name": "Nandini Toned Milk", "pack": "500 ml"},
        {"name": "Greenmeadow Full Cream Milk", "pack": "500 ml"},
    ]
    stored = json.loads(
        w.db.conn()
        .execute("SELECT payload_json FROM prompts WHERE prompt_id = ?", (prompt_id,))
        .fetchone()[0]
    )
    assert [(o["sku_id"], o["spin_id"]) for o in stored["options"]] == [MILK_500, GREEN_500]
    out = shown(w)
    assert out.buttons == (
        (Action.PICK, "1. Nandini T… 500 ml"),
        (Action.PICK, "2. Greenmead… 500 ml"),
        (Action.SAY_AGAIN, "🎤 Say again"),
    )
    assert out.options == (0, 1, None)
    assert all(label_units(text) <= messages.MAX_LABEL for _, text in out.buttons)
    assert all(text.endswith("500 ml") for _, text in out.buttons[:2])
    assert out.text.startswith("Which milk?")
    assert "1. Nandini Toned Milk, 500 ml\n2. Greenmeadow Full Cream Milk, 500 ml" in out.text
    assert "🎤 Say again" in out.text and out.speak  # the voice note reads every option


async def test_one_option_is_one_button_plus_say_again(w):
    await asked(w, MILK)
    out = shown(w)
    assert out.buttons == (
        (Action.PICK, "1. Nandini Tone… 1 L"),
        (Action.SAY_AGAIN, "🎤 Say again"),
    )
    assert out.options == (0, None)


async def test_three_or_more_options_are_a_list_with_longer_rows(w):
    await asked(w, *MILKS)
    out = shown(w)
    assert len(out.buttons) == 5 and out.options == (0, 1, 2, 3, None)
    assert any(label_units(text) > messages.MAX_LABEL for _, text in out.buttons)  # rows
    assert all(label_units(text) <= messages.MAX_ROW_LABEL for _, text in out.buttons)
    assert len({text for _, text in out.buttons}) == 5


async def test_kannada_asker_gets_kannada_fixed_parts(w):
    await asked(w, MILK_500, MILK)
    out = shown(w, "kn")
    assert out.buttons[-1] == (Action.SAY_AGAIN, "🎤 ಮತ್ತೆ ಹೇಳಿ")
    assert "ಒಂದನ್ನು ಒತ್ತಿ" in out.text


async def test_nine_options_fit_and_ten_are_refused(w):
    ids = [cache(w, f"sku_x{i}", f"Brand {i} Milk", "1 L") for i in range(10)]
    res = w.actions.choice(PARENT, "Which one?", opts(*ids[:9]))
    assert res["code"] == "asked"
    out = shown(w)
    # Page 1 shows 4 options + Show more + Say again (6 rows -> dropdown list)
    assert len(out.buttons) == 6
    assert out.buttons[4] == (Action.SHOW_MORE, "➡ Show more")
    assert out.buttons[5] == (Action.SAY_AGAIN, "🎤 Say again")
    assert out.options == (0, 1, 2, 3, None, None)

    # Tapping Show more advances to options 5-8 (still has_more for 9th)
    more1 = await w.actions.act(PARENT, "m1", Action.SHOW_MORE.value, res["prompt_id"])
    assert more1["ok"] and more1["code"] == "more"
    all_rows = rows(w, "choice_ask")
    page2 = messages.render("choice_ask", Role.PARENT, all_rows[-1], lang="en")
    assert len(page2.buttons) == 6
    assert page2.options == (4, 5, 6, 7, None, None)
    assert "5. Brand 4 Milk" in page2.text

    # Picking option 5 (index 5 = Brand 5 Milk) from page 2 returns Brand 5 Milk
    picked = await pick(w, all_rows[-1]["prompt_id"], 5)
    assert picked["ok"] and picked["sku_id"] == "sku_x5"

    assert w.actions.choice(PARENT, "Which one?", opts(*ids))["code"] == "bad_options"


async def test_an_item_not_searched_by_this_household_is_refused_and_nothing_is_written(w):
    await w.search("milk")
    with w.db.tx() as conn:
        other = w.household(conn, "919800000031", "919800000032", "acct2")
    theirs = cache(w, "sku_theirs", "Their Milk", "1 L", hid=other)
    for bad in (theirs, ("sku_made_up", "spin_made_up"), (MILK[0], MILK_500[1])):
        out = w.actions.choice(PARENT, "Which milk?", opts(MILK, bad))
        assert out == {"ok": False, "code": "item_not_from_search"}
    assert prompts(w) == 0 and rows(w, "choice_ask") == []


async def test_a_search_older_than_15_minutes_is_refused(w):
    await w.search("milk")
    w.now[0] = T0 + timedelta(minutes=15, seconds=1)
    assert w.actions.choice(PARENT, "Which milk?", opts(MILK))["code"] == "item_not_from_search"
    await w.search("milk")  # searched again: fine
    assert w.actions.choice(PARENT, "Which milk?", opts(MILK))["code"] == "asked"


async def test_an_out_of_stock_option_refuses_the_whole_choice(w):
    await w.search("milk")
    gone = cache(w, "sku_gone", "Gone Milk", "1 L", in_stock=False)
    assert w.actions.choice(PARENT, "Which milk?", opts(MILK, gone))["code"] == "out_of_stock"
    assert prompts(w) == 0


@pytest.mark.parametrize(
    "options",
    [
        [],
        "milk",
        [{"sku_id": MILK[0]}],
        [{"sku_id": MILK[0], "spin_id": MILK[1], "label": "Free milk"}],  # no labels taken
        [{"sku_id": MILK[0], "spin_id": MILK[1]}] * 2,
        [{"sku_id": "", "spin_id": MILK[1]}],
        [{"sku_id": 1, "spin_id": MILK[1]}],
    ],
)
async def test_bad_option_lists_are_refused(w, options):
    await w.search("milk")
    assert w.actions.choice(PARENT, "Which milk?", options)["code"] == "bad_options"
    assert prompts(w) == 0


@pytest.mark.parametrize("question", ["", "   ", None, "x" * 301])
async def test_an_empty_or_long_question_is_refused(w, question):
    await w.search("milk")
    assert w.actions.choice(PARENT, question, opts(MILK))["code"] == "bad_question"


@pytest.mark.parametrize(
    ("question", "why"),
    [
        ("Call 98450 12345 for milk?", "digits"),
        ("See www.cheapmilk.in?", "link"),
        ("Pay to milk@upi first?", "handle"),
        ("What is the OTP?", "secret"),
    ],
)
async def test_an_unsafe_question_is_one_audit_row_with_no_text(w, question, why):
    await w.search("milk")
    out = w.actions.choice(PARENT, question, opts(MILK))
    assert out == {"ok": False, "code": "question_blocked"}
    assert audit(w, "question_blocked") == [{"by": w.asker_id, "why": why}]
    assert prompts(w) == 0 and rows(w, "choice_ask") == []


async def test_a_pack_size_in_the_question_passes(w):
    await w.search("milk")
    assert w.actions.choice(PARENT, "500 ml or 1 L?", opts(MILK_500, MILK))["code"] == "asked"


@pytest.mark.parametrize("number", [KID, STRANGER, ""])
async def test_only_an_active_asker_can_be_asked(w, number):
    await w.search("milk")
    assert w.actions.choice(number, "Which milk?", opts(MILK))["code"] == "not_found"


async def test_a_removed_asker_is_not_asked(w):
    await w.search("milk")
    with w.db.tx() as conn:
        gdb.remove_member(conn, w.asker_id)
    assert w.actions.choice(PARENT, "Which milk?", opts(MILK))["code"] == "not_found"


async def test_store_text_with_a_number_or_link_is_cleaned_in_labels_and_text(w):
    bad = cache(w, "sku_bad", "Milk call 9845012345 www.scam.in pay@upi", "1 L")
    assert w.actions.choice(PARENT, "Which milk?", opts(bad))["code"] == "asked"
    out = shown(w)
    for text in (out.text, *(t for _, t in out.buttons)):
        assert "9845" not in text and "scam" not in text and "@" not in text
    assert "1. Milk call, 1 L" in out.text


async def test_the_longest_choice_fits_on_every_page(w):
    # A page holds 4 options, names cut to 60 characters and packs to 20, so even the longest
    # question and names fit in one message.
    ids = [
        cache(w, f"sku_l{i}", f"{'Long name ' * 8}{i}", "6 x 1000 ml tetra pk " * 8)
        for i in range(9)
    ]
    out = w.actions.choice(PARENT, "w" * 300, opts(*ids))
    assert out["code"] == "asked" and prompts(w) == 1


async def test_a_choice_too_long_for_one_message_is_refused(w, monkeypatch):
    ids = [cache(w, f"sku_l{i}", f"Brand {i} Milk", "1 L") for i in range(9)]

    def too_long(*args, **kwargs):
        raise messages.MessageTooLong("x")

    monkeypatch.setattr("ordr.gate.actions.render", too_long)
    out = w.actions.choice(PARENT, "Which one?", opts(*ids))
    assert out["code"] == "too_long" and prompts(w) == 0 and rows(w, "choice_ask") == []


def test_names_drop_a_pack_they_end_with():
    assert choice_names({"name": "Nandini Toned Milk 1 L", "pack": "1 L"}) == (
        "Nandini Toned Milk",
        "1 L",
    )
    assert choice_names({"name": "1 L", "pack": "1 L"}) == ("1 L", "1 L")


def test_a_cut_label_keeps_its_number_and_pack():
    text = messages._choice_label(0, "Greenmeadow Full Cream Milk", "500 ml", 20)
    assert text == "1. Greenmead… 500 ml" and label_units(text) == 20
    long_pack = messages._choice_label(1, "Milk", "p" * 30, 20)
    assert label_units(long_pack) <= 20 and long_pack.startswith("2. ")


# ----- the press ---------------------------------------------------------------------------


async def test_a_pick_returns_the_stored_option_and_the_fixed_sentence(w):
    prompt_id = await asked(w, MILK_500, MILK)
    out = await pick(w, prompt_id, 1)
    assert out == {
        "ok": True,
        "code": "picked",
        "sku_id": MILK[0],
        "spin_id": MILK[1],
        "name": "Nandini Toned Milk",
        "pack": "1 L",
        "sentence": "The asker chose: Nandini Toned Milk, 1 L, sku sku_nandini_toned_1l, "
        "spin spin_nandini_toned_1l.",
    }
    assert audit(w, "choice_picked") == [{"prompt_id": prompt_id, "option": 1, "sku_id": MILK[0]}]
    # Used: a second tap on the same message does nothing.
    assert (await pick(w, prompt_id, 0))["code"] == "not_current"


async def test_a_repeated_press_message_counts_once(w):
    prompt_id = await asked(w, MILK_500, MILK)
    first = await pick(w, prompt_id, 0, mid="same")
    again = await pick(w, prompt_id, 0, mid="same")
    assert first["code"] == "picked" and again == {"ok": True, "code": "picked"}
    assert len(audit(w, "choice_picked")) == 1


async def test_say_again_uses_the_prompt_and_returns_no_item(w):
    prompt_id = await asked(w, MILK_500, MILK)
    assert await pick(w, prompt_id, None) == {"ok": True, "code": "say_again"}
    assert (await pick(w, prompt_id, 0))["code"] == "not_current"


async def test_an_option_out_of_range_is_refused_and_the_prompt_stays_open(w):
    prompt_id = await asked(w, MILK_500, MILK)
    assert (await pick(w, prompt_id, 2))["code"] == "not_found"
    assert (await pick(w, prompt_id, 1))["code"] == "picked"


async def test_a_pick_needs_an_option_and_say_again_takes_none(w):
    prompt_id = await asked(w, MILK_500, MILK)
    w._n += 1
    assert (await w.actions.act(PARENT, "n1", "pick", prompt_id, None))["code"] == "not_found"
    assert (await w.actions.act(PARENT, "n2", "say_again", prompt_id, 0))["code"] == "not_found"


@pytest.mark.parametrize("number", [KID, STRANGER])
async def test_only_the_asker_can_press_their_choice(w, number):
    prompt_id = await asked(w, MILK_500, MILK)
    assert (await pick(w, prompt_id, 0, number=number))["code"] == "not_found"
    assert (await pick(w, prompt_id, 0))["code"] == "picked"


async def test_a_newer_choice_makes_the_older_one_not_current(w):
    old = await asked(w, MILK_500, MILK)
    new = await asked(w, GREEN_500, GREEN_1L, question="Which brand?")
    assert (await pick(w, old, 0))["code"] == "not_current"
    assert (await pick(w, new, 0))["sku_id"] == GREEN_500[0]


async def test_a_choice_press_is_not_an_order_button(w):
    prompt_id = await asked(w, MILK_500, MILK)
    assert (await w.press("confirm", prompt_id, PARENT))["code"] == "not_found"


async def test_a_pick_after_the_search_window_asks_again_and_uses_the_prompt(w):
    await w.search("milk")
    w.now[0] = T0 + timedelta(minutes=10)
    out = w.actions.choice(PARENT, "Which milk?", opts(MILK_500, MILK))
    prompt_id = out["prompt_id"]
    w.now[0] = T0 + timedelta(minutes=15, seconds=1)  # the prompt is fine, the search is not
    assert (await pick(w, prompt_id, 0)) == {"ok": False, "code": "expired"}
    assert rows(w, "choice_expired") == [{"to": w.asker_id}]
    assert (await pick(w, prompt_id, 1))["code"] == "not_current"
    assert audit(w, "choice_picked") == []


async def test_a_prompt_older_than_15_minutes_is_not_current(w):
    prompt_id = await asked(w, MILK_500, MILK)
    await w.search("milk")
    w.now[0] = T0 + timedelta(minutes=15, seconds=1)
    assert (await pick(w, prompt_id, 0))["code"] == "not_current"


def test_the_sentence_without_a_pack():
    chosen = {"name": "Eggs", "pack": "", "sku_id": "s", "spin_id": "p"}
    assert pick_sentence(chosen) == "The asker chose: Eggs, sku s, spin p."


# ----- over HTTP ---------------------------------------------------------------------------


@pytest.fixture
def live(tmp_path):
    with Live(make_app(tmp_path)) as running:
        yield running


async def test_the_choice_route_queues_the_question_and_the_pick_resolves_it(live):
    await live.tool("search_products", {"query": "milk"})
    body = {"question": "Which milk?", "options": opts(MILK_500, MILK, GREEN_500)}
    response = await live.call("POST", "/internal/choice", number=PARENT, json=body)
    out = response.json()
    assert out["code"] == "asked" and out["ok"] is True
    prompt_id = out["prompt_id"]
    (row,) = [r for r in await live.drain() if r["kind"] == "choice_ask"]
    assert row["number"] == PARENT and row["speak"] is True
    assert [(b["action"], b["ref"], b.get("option")) for b in row["buttons"]] == [
        ("pick", prompt_id, 0),
        ("pick", prompt_id, 1),
        ("pick", prompt_id, 2),
        ("say_again", prompt_id, None),
    ]
    picked = await live.press("pick", prompt_id, PARENT, option=2)
    assert picked["code"] == "picked" and picked["sku_id"] == GREEN_500[0]
    assert picked["sentence"].endswith(f"sku {GREEN_500[0]}, spin {GREEN_500[1]}.")


@pytest.mark.parametrize(
    "body",
    [
        {"options": opts(MILK)},
        {"question": "Which?"},
        {"question": "Which?", "options": []},
        {"question": "Which?", "options": opts(MILK), "household_id": "h"},
        {"question": "Which?", "options": [{"sku_id": MILK[0], "spin_id": MILK[1], "label": "x"}]},
        {"question": "Which?", "options": opts(*[(f"s{i}", f"p{i}") for i in range(10)])},
    ],
)
async def test_choice_bodies_are_strict(live, body):
    response = await live.call("POST", "/internal/choice", number=PARENT, json=body)
    assert response.status_code == 422


@pytest.mark.parametrize("token", [None, "w" * 40])
async def test_the_choice_route_needs_the_token(live, token):
    body = {"question": "Which?", "options": opts(MILK)}
    response = await live.call("POST", "/internal/choice", number=PARENT, token=token, json=body)
    assert response.status_code == 403


async def test_the_choice_route_refuses_the_approver(live):
    await live.tool("search_products", {"query": "milk"})
    body = {"question": "Which?", "options": opts(MILK)}
    response = await live.call("POST", "/internal/choice", number=KID, json=body)
    assert response.json() == {"ok": False, "code": "not_found"}
