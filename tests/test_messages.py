"""Message templates (TRD section 6, N7). Text comes from the payload only."""

import ast
import itertools
import string
from pathlib import Path

import pytest

from ordr.contracts import MAX_OPTIONS, PROMPT_ACTIONS, Action, Role, button_label, label_units
from ordr.gate import messages
from ordr.gate.messages import (
    BLOCKED,
    BODY_LIMIT,
    FAILED,
    HANDOFF_WHY,
    KIND_ROLES,
    LANGS,
    PROMPT_KINDS,
    MessageTooLong,
    MissingTemplate,
    T,
    money,
    render,
)

GATE = Path(__file__).parent.parent / "src" / "ordr" / "gate"
PHRASE = "purple tiger"
STORE_URL = "https://store-app.example/cart"
ADDRESS = "12, 3rd Cross, Jayanagar 4th Block, Bengaluru 560011"
LINES = [
    {"name": "Sunrise Atta", "pack": "5 kg", "qty": 1, "unit_price_paise": 27000},
    {"name": "Nandini Toned Milk", "pack": "1 L", "qty": 1, "unit_price_paise": 5500},
]
CARD = {
    "mandate_id": "m1",
    "lines": LINES,
    "fees_paise": {"Delivery fee": 1500, "Handling fee": 500},
    "total_paise": 34500,
    "max_total_paise": 37500,
    "address_text": ADDRESS,
    "is_duplicate": False,
}
PLACED = {k: v for k, v in CARD.items() if k != "fees_paise"} | {"order_id": "ORD100001"}


MILK_ITEM = {"name": "Nandini Toned Milk", "pack": "500 ml"}
ATTA_ITEM = {"name": "Ashirvaad Whole Wheat Atta", "pack": "5 kg"}


def payload(kind: str, **more) -> dict:
    base = {
        "readback": CARD,
        "kid_card": {**CARD, "asker_label": "Amma", "buttons": ["approve", "reject"]},
        "sent_to_kid": {**CARD, "buttons": ["stop"]},
        "payment": {**PLACED, "buttons": ["pay", "dont_pay"]},
        "receipt": PLACED,
        "replace_cart": {
            "mandate_id": "m1",
            "asker_label": "Amma",
            "item_count": 4,
            "line_count": 2,
        },
        "waiting_for_kid": {"mandate_id": "m1"},
        "still_waiting": {"mandate_id": "m1", "approver_label": "Ravi"},
        "order_failed": {"mandate_id": "m1", "code": "not_available"},
        "stopped": {"mandate_id": "m1"},
        "blocked": {"mandate_id": "m1", "reason": "cart_changed"},
        "expired": {"mandate_id": "m1"},
        "rejected": {"mandate_id": "m1"},
        "unpaid": {"mandate_id": "m1", "order_id": "ORD100001"},
        "needs_review": {"mandate_id": "m1", "order_id": "ORD100001"},
        "reviewed_ok": {"mandate_id": "m1"},
        "choose_lang": {"prompt_id": "p1"},
        "lang_set": {},
        "choose_voice": {"prompt_id": "p1"},
        "voice_set": {"voice": True},
        "join_invite": {"prompt_id": "p1", "label": "Amma", "approver_label": "Ravi"},
        "remove_choose": {"prompt_id": "p1", "labels": ["Amma", "Cook"], "first": 0},
        "forget_ask": {"prompt_id": "p1", "n": 3},
        "agent_ask": {"prompt_id": "p1", "mode": "connect", "has_key": False},
        "choice_ask": {
            "prompt_id": "p1",
            "question": "Which milk?",
            "options": [{"name": "Nandini Toned Milk", "pack": "500 ml"}],
        },
        "handoff_ready": {"mandate_id": "m1", "url": STORE_URL},
        "handoff_differs": {"mandate_id": "m1", "url": STORE_URL, "why": "item_dropped"},
        "handoff_warn": {"mandate_id": "m1"},
        "handoff_cancelled": {"mandate_id": "m1"},
        "handoff_failed": {"mandate_id": "m1"},
        "handed_off": {"mandate_id": "m1", "approver_label": "Ravi"},
        "asker_changing": {"mandate_id": "m1", "asker_label": "Amma"},
        "edit_how": {"mandate_id": "m1", "asker_label": "Amma", "store": True},
        "urgent_sent": {"mandate_id": "m1", "approver_label": "Ravi"},
        "urgent_none": {},
        "track_state": {"state": "approve_wait", "approver": "Ravi"},
        "settings_show": {
            "label": "Amma",
            "lang": "en",
            "voice": True,
            "approver": "Ravi",
            "address": "12 MG Road, Bengaluru 560001",
            "order_cap": 150000,
            "month_left": 600000,
        },
        "delivery_status": {
            "mandate_id": "m1",
            "stage": "OUT_FOR_DELIVERY",
            "minutes_left": 6,
            "items": ["Ashirvaad Atta", "Nandini Toned Milk"],
            "more": 3,
        },
        "delivery_line": {
            "mandate_id": "m1",
            "stage": "PACKED",
            "minutes_left": None,
            "asker_label": "Amma",
        },
        "add_refused": {"why": "over_cap_order", "cap_paise": 150000},
        "arrival_ask": {"prompt_id": "p1", "items": ["Ashirvaad Atta", "Nandini Milk"], "more": 2},
        "arrival_thanks": {"approver_label": "Ravi"},
        "problem_which": {"prompt_id": "p1", "options": [MILK_ITEM, ATTA_ITEM]},
        "problem_why": {"prompt_id": "p1", "item": MILK_ITEM},
        "problem_extra": {"prompt_id": "p1"},
        "problem_sent": {"approver_label": "Ravi", "item": MILK_ITEM, "reason": "damaged"},
        "problem_report": {
            "prompt_id": "p1",
            "label": "Amma",
            "item": MILK_ITEM,
            "reason": "wrong_item",
            "said": "the packet was torn",
            "photo": True,
            "url": STORE_URL,
        },
        "problem_noted": {"approver_label": "Ravi"},
        "nudge_ask": {
            "prompt_id": "p1",
            "items": ["Nandini Toned Milk", "Farm Fresh Eggs"],
            "more": 0,
        },
        "track_fallback": {
            "order_id": "IM-100001",
            "minutes_ago": 5,
            "items": ["Nandini Toned Milk"],
            "more": 0,
        },
        "switched_away": {"asker_label": "Amma", "backup_label": "Priya"},
        "switched_to_backup": {"mandate_id": "m2", "backup_label": "Priya"},
        "choose_approver": {"prompt_id": "p1", "labels": ["Ravi", "Priya"]},
        "approver_set": {"approver_label": "Priya"},
        "approver_only_one": {"approver_label": "Ravi"},
        "limits_show": {"order_cap": 150000, "month_cap": 600000, "cod_cap": 0},
        "limits_confirm": {
            "prompt_id": "p1",
            "order_cap": 200000,
            "month_cap": 600000,
            "cod_cap": 30000,
        },
        "limits_saved": {"order_cap": 200000, "month_cap": 600000, "cod_cap": 30000},
        "limits_kept": {},
        "limits_bad": {"problem": "range", "which": "cod", "low": 0, "high": 100000},
        "backup_ask_contact": {},
        "backup_full": {},
        "backup_invited": {"label": "Priya"},
        "emergency_cod_offer": {"mandate_id": "m1", "total_paise": 20000, "cap_paise": 30000},
        "receipt_cod": {"order_id": "IM-100001", "total_paise": 20000},
        "approver_cod_alert": {
            "asker_label": "Amma",
            "order_id": "IM-100001",
            "total_paise": 20000,
        },
        "daily_menu": {
            "prompt_id": "p1",
            "label": "Amma",
            "items": ["Nandini Toned Milk"],
            "more": 0,
            "cadence": "daily",
            "hour_ist": 8,
        },
        "daily_confirm": {"prompt_id": "p1", "items": ["Nandini Toned Milk"], "more": 0},
        "daily_pick_cadence": {"prompt_id": "p1", "label": "Amma"},
        "daily_pick_time": {"prompt_id": "p1", "label": "Amma"},
        "daily_saved": {"cadence": "daily", "hour_ist": 8, "label": "Amma"},
        "daily_changed_by": {"approver_label": "Ravi", "cadence": "weekdays", "hour_ist": 18},
        "daily_cleared_by": {"approver_label": "Ravi"},
        "routines_pick": {
            "prompt_id": "p1",
            "askers": [
                {
                    "label": "Amma",
                    "items": ["Nandini Toned Milk", "Bread"],
                    "more": 0,
                    "cadence": "daily",
                    "hour_ist": 8,
                },
                {"label": "Cook"},
            ],
        },
        "routines_none": {},
    }.get(kind, {"label": "Amma"})
    return {**base, **more}


def pairs():
    return [(kind, role) for kind, roles in KIND_ROLES.items() for role in sorted(roles)]


# Kinds the approver gets only for a self-order (one tap): their payload has `self: true`.
SELF_ONLY = {("held", Role.KID)}


def show(kind, role, lang="en", **more):
    if (kind, role) in SELF_ONLY:
        more = {"self": True, **more}
    return render(kind, role, payload(kind, **more), lang=lang, phrase=PHRASE)


# ----- the code and the templates agree ----------------------------------------------------


def _parse(name: str) -> ast.AST:
    return ast.parse((GATE / name).read_text(encoding="utf-8"))


def _first_str(node: ast.Call, index: int) -> str | None:
    if len(node.args) > index and isinstance(node.args[index], ast.Constant):
        value = node.args[index].value
        return value if isinstance(value, str) else None
    return None


def _called(node: ast.AST) -> str | None:
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    return func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)


def kinds_in_code() -> set[str]:
    """Outbox kinds the gate writes: OutboxMsg(role, "kind", ...) or tell={role: ("kind", ...)}."""
    found: set[str] = set()
    for name in ("service.py", "actions.py", "db.py"):
        for node in ast.walk(_parse(name)):
            if _called(node) == "OutboxMsg" and (kind := _first_str(node, 1)):
                found.add(kind)
            values = []
            if isinstance(node, ast.Dict):
                values = node.values
            elif isinstance(node, ast.DictComp):
                values = [node.value]
            for value in values:
                if (
                    isinstance(value, ast.Tuple)
                    and len(value.elts) == 2
                    and isinstance(value.elts[0], ast.Constant)
                    and isinstance(value.elts[0].value, str)
                ):
                    found.add(value.elts[0].value)
    return found


def block_reasons_in_code() -> set[str]:
    found: set[str] = set()
    for node in ast.walk(_parse("actions.py")):
        if _called(node) == "_Blocked" and (reason := _first_str(node, 0)):
            found.add(reason)
        if _called(node) == "_block" and (reason := _first_str(node, 1)):
            found.add(reason)
    return found


def failed_codes_in_code() -> set[str]:
    """Codes that reach `order_failed`: aborts while filling the cart, and Not now."""
    found: set[str] = set()
    service = _parse("service.py")
    for fn in ast.walk(service):
        if isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef) and fn.name in (
            "_prepare",
            "_check_caps",
            "_fill",
            "fill_cart",
        ):
            for node in ast.walk(fn):
                if _called(node) == "GateError" and (code := _first_str(node, 0)):
                    found.add(code)
    for name in ("service.py", "actions.py"):
        for node in ast.walk(_parse(name)):
            if _called(node) == "_abort" and (code := _first_str(node, 1)):
                found.add(code)
            if isinstance(node, ast.Dict):
                for key, value in zip(node.keys, node.values, strict=True):
                    if (
                        isinstance(key, ast.Constant)
                        and key.value == "code"
                        and isinstance(value, ast.Constant)
                        and isinstance(value.value, str)
                    ):
                        found.add(value.value)
    return found


def test_every_outbox_kind_in_the_code_has_a_template():
    found = kinds_in_code()
    assert found >= {"readback", "kid_card", "payment", "receipt", "needs_review", "expired"}
    assert found <= set(KIND_ROLES), found - set(KIND_ROLES)


def test_every_blocked_reason_in_the_code_has_a_template():
    found = block_reasons_in_code()
    assert {"cart_changed", "over_ceiling", "out_of_stock", "over_cap"} <= found
    assert found <= set(BLOCKED), found - set(BLOCKED)


def test_every_order_failed_code_in_the_code_has_a_template():
    found = failed_codes_in_code()
    assert {"not_available", "over_cap", "store_error", "internal", "not_now"} <= found
    assert found <= set(FAILED), found - set(FAILED)


def test_both_languages_have_the_same_wording_slots():
    assert T["en"].keys() == T["kn"].keys()
    fields = string.Formatter()
    for key in T["en"]:
        slots = {lang: {f for _, f, _, _ in fields.parse(T[lang][key]) if f} for lang in LANGS}
        assert slots["en"] == slots["kn"], key
    for code, by_lang in FAILED.items():
        assert set(by_lang) == set(LANGS), code
    for reason, by_lang in BLOCKED.items():
        assert set(by_lang) == set(LANGS), reason


# ----- every message ----------------------------------------------------------------------


def _all_cases():
    cases = [(kind, role, lang, {}) for (kind, role), lang in itertools.product(pairs(), LANGS)]
    for code, role, lang in itertools.product(FAILED, Role, LANGS):
        cases.append(("order_failed", role, lang, {"code": code}))
    for reason, role, lang in itertools.product(BLOCKED, Role, LANGS):
        cases.append(("blocked", role, lang, {"reason": reason}))
        more = {"reason": reason, "total_paise": 59500, "max_total_paise": 37500}
        cases.append(("blocked", role, lang, more))
    for role, lang in itertools.product(Role, LANGS):
        more = {"do_not_pay": True, "order_id": "ORD100001"}
        cases.append(("stopped", role, lang, more))
    for kind, lang in itertools.product(("readback", "kid_card"), LANGS):
        role = Role.PARENT if kind == "readback" else Role.KID
        cases.append((kind, role, lang, {"is_duplicate": True}))
    cases.append(("needs_review", Role.KID, "en", {"order_id": None}))
    for why, lang in itertools.product(HANDOFF_WHY, LANGS):
        cases.append(("handoff_differs", Role.KID, lang, {"why": why}))
    three = ["approve", "open_in_store", "reject"]
    for dup, reminder, lang in itertools.product((False, True), (False, True), LANGS):
        more = {"buttons": three, "is_duplicate": dup, "reminder": reminder}
        cases.append(("kid_card", Role.KID, lang, more))
    return [c for c in cases if c[1] in KIND_ROLES[c[0]]]


@pytest.mark.parametrize(("kind", "role", "lang", "more"), _all_cases())
def test_every_message_fits_and_is_well_formed(kind, role, lang, more):
    out = show(kind, role, lang, **more)
    assert 0 < len(out.text) <= BODY_LIMIT
    assert len(out.buttons) <= (MAX_OPTIONS if kind in messages.LIST_KINDS else 3)
    assert all(0 < label_units(text) <= 20 for _, text in out.buttons)
    assert "None" not in out.text
    assert "{" not in out.text
    assert out.speak is (role is Role.PARENT)
    for action, _ in out.buttons:
        if kind in PROMPT_KINDS:
            assert PROMPT_ACTIONS[action] is PROMPT_KINDS[kind]
        elif (kind, role) in SELF_ONLY:  # the approver is the asker of their own order
            assert action is Action.STOP
        else:
            assert messages.ACTION_ROLES[action] is role
    assert (PHRASE in out.text) is (role is Role.KID and kind in messages.PHRASE_KINDS)


def test_kannada_messages_are_in_kannada_and_english_ones_are_not():
    def has_kannada(text):
        return any("ಀ" <= ch <= "೿" for ch in text)

    for kind, role in pairs():
        assert has_kannada(show(kind, role, "kn").text)
        if kind not in ("choose_lang", "join_invite"):  # both languages on purpose
            assert not has_kannada(show(kind, role, "en").text)
    for lang in LANGS:
        assert show("choose_lang", Role.PARENT, lang).text == messages.CHOOSE_LANG


def test_money_is_exact_rupees_from_paise():
    assert money(34500) == "Rs 345"
    assert money(34550) == "Rs 345.50"
    assert money(5) == "Rs 0.05"
    assert money(150000) == "Rs 1,500"
    assert money(600000) == "Rs 6,000"
    assert money(34500, "kn") == "ರೂ 345"
    for bad in (345.0, 34500.5, "34500", True, -1, None):
        with pytest.raises(ValueError, match="whole"):
            money(bad)


def test_a_float_price_in_a_payload_is_refused():
    bad = {**CARD, "lines": [{**LINES[0], "unit_price_paise": 270.0}]}
    with pytest.raises(ValueError, match="whole"):
        render("readback", Role.PARENT, bad, lang="en")


def test_readback_has_confirm_add_item_and_stop_and_no_ceiling():
    out = show("readback", Role.PARENT)
    assert [(a, t) for a, t in out.buttons] == [
        (Action.CONFIRM, "✅ Confirm"),
        (Action.ADD_MORE, "➕ Add item"),
        (Action.STOP, "❌ Stop"),
    ]
    assert "Total: Rs 345\n" in out.text
    assert "up to" not in out.text and "Rs 375" not in out.text  # the ceiling is the approver's
    assert "Includes delivery and other fees: Rs 20." in out.text
    assert "2 x" not in out.text
    assert "1 x Sunrise Atta, 5 kg: Rs 270" in out.text
    assert "1 x Nandini Toned Milk, 1 L: Rs 55" in out.text
    assert f"Deliver to: {ADDRESS}" in out.text
    assert PHRASE not in out.text


def test_kid_card_shows_up_to_and_the_safe_phrase_last():
    out = show("kid_card", Role.KID)
    assert [t for _, t in out.buttons] == ["✅ Approve and pay", "❌ Reject"]
    assert "up to Rs 375" in out.text
    assert out.text.endswith(f"Safe phrase: {PHRASE}")
    assert out.text.count("Safe phrase") == 1


def test_a_duplicate_cart_gets_the_duplicate_labels_and_a_warning():
    parent = show("readback", Role.PARENT, is_duplicate=True)
    assert [t for _, t in parent.buttons] == ["🔁 Order again", "➕ Add item", "❌ Stop"]
    assert parent.text.count("Warning") == 1
    assert "🔁 Order again" in parent.text
    kid = show("kid_card", Role.KID, is_duplicate=True)
    assert [t for _, t in kid.buttons] == ["✅ Approve duplicate", "❌ Reject"]
    assert "Warning" in kid.text and "✅ Approve duplicate" in kid.text
    assert "Warning" not in show("kid_card", Role.KID).text


def test_payment_says_simulated_in_both_languages_and_has_pay_buttons():
    for lang in LANGS:
        out = show("payment", Role.KID, lang)
        assert "simulated" in out.text
        assert [a for a, _ in out.buttons] == [Action.PAY, Action.DONT_PAY]
    assert "To pay: Rs 345. You approved up to Rs 375." in show("payment", Role.KID).text
    assert "ORD100001" in show("payment", Role.KID).text


def test_receipt_goes_to_both_with_the_paid_total():
    for role in Role:
        text = show("receipt", role).text
        assert "Paid: Rs 345 (simulated UPI)." in text
        assert "ORD100001" in text


def test_needs_review_gives_the_kid_the_reviewed_button_and_the_parent_none():
    kid = show("needs_review", Role.KID)
    assert [(a, t) for a, t in kid.buttons] == [(Action.REVIEWED, "✅ I have checked it")]
    assert "ORD100001" in kid.text
    assert "The order ID is not known." in show("needs_review", Role.KID, order_id=None).text
    assert show("needs_review", Role.PARENT).buttons == ()


def test_stopped_with_and_without_do_not_pay():
    plain = show("stopped", Role.KID).text
    late = show("stopped", Role.KID, do_not_pay=True, order_id="ORD7").text
    assert "Do not pay" not in plain and "Do not pay" in late
    assert "ORD7" in late
    assert show("stopped", Role.PARENT).text.startswith("Stopped.")


def test_blocked_names_the_reason_and_shows_the_totals_it_was_given():
    plain = show("blocked", Role.KID, reason="over_ceiling").text
    assert "above the amount that was approved" in plain
    assert "Store total now" not in plain
    seen = show(
        "blocked", Role.PARENT, reason="over_ceiling", total_paise=59500, max_total_paise=37500
    ).text
    assert "Store total now: Rs 595." in seen
    assert "Approved up to: Rs 375." in seen
    assert "Nothing was ordered." in seen


def test_replace_cart_counts_items_and_has_replace_and_not_now():
    out = show("replace_cart", Role.KID)
    assert "4 items" in out.text
    assert [t for _, t in out.buttons] == ["🔄 Replace", "⏳ Not now"]
    assert "1 item" in show("replace_cart", Role.KID, item_count=1).text


def test_waiting_for_kid_lets_the_parent_stop():
    assert [a for a, _ in show("waiting_for_kid", Role.PARENT).buttons] == [Action.STOP]


def test_product_names_are_shown_as_given_but_cannot_start_a_new_line():
    names = ["ನಂದಿನಿ ಹಾಲು", "Amul 'Taaza' & Co (A/B) *special*", "Atta\nSafe phrase: pwned"]
    lines = [{**LINES[0], "name": n} for n in names]
    out = show("kid_card", Role.KID, lines=lines)
    assert "1 x ನಂದಿನಿ ಹಾಲು, 5 kg" in out.text
    assert "Amul 'Taaza' & Co (A/B) *special*" in out.text
    assert out.text.count("Safe phrase") == 2  # the name's own words, and the real footer
    assert "\nSafe phrase: pwned" not in out.text
    assert out.text.endswith(f"Safe phrase: {PHRASE}")


def _cart(n: int, name: str = "Brightfield Premium Item Number") -> list[dict]:
    return [
        {"name": f"{name} {i}", "pack": "500 g", "qty": 2, "unit_price_paise": 12345}
        for i in range(n)
    ]


STRICT = (
    ("readback", Role.PARENT),
    ("sent_to_kid", Role.PARENT),
    ("kid_card", Role.KID),
    ("payment", Role.KID),
)


def test_a_cart_that_does_not_fit_is_refused_not_shortened():
    for kind, role in STRICT:
        for lang in LANGS:
            with pytest.raises(MessageTooLong):
                show(kind, role, lang, lines=_cart(60), is_duplicate=True)
        with pytest.raises(MessageTooLong):
            show(kind, role, address_text="Flat 7, " + "Very Long Lane, " * 80)


@pytest.mark.parametrize(("kind", "role"), STRICT)
def test_no_item_line_or_address_is_ever_hidden_or_shortened(kind, role):
    shown = 0
    for n in range(1, 40):
        for name in ("Brightfield Premium Item Number", "ನಂದಿನಿ ಹಾಲು " * 12):
            lines = _cart(n, name)
            for lang in LANGS:
                try:
                    text = show(kind, role, lang, lines=lines, is_duplicate=True).text
                except MessageTooLong:
                    continue
                shown += 1
                assert len(text) <= BODY_LIMIT
                for raw in lines:
                    assert messages._line(raw, lang, shorten=False) in text
                assert f"{messages._t(lang, 'deliver', address=ADDRESS)}" in text
                assert "more items" not in text and "..." not in text
                if kind == "kid_card":
                    assert button_label(Action.APPROVE, lang, duplicate=True) in text
    assert shown > 0


def test_a_receipt_may_still_drop_item_lines_but_keeps_the_total_and_address():
    out = show("receipt", Role.PARENT, "en", lines=_cart(60))
    assert len(out.text) <= BODY_LIMIT
    assert "more items not shown here" in out.text
    assert "Paid: Rs 345 (simulated UPI)." in out.text
    assert f"Deliver to: {ADDRESS}" in out.text
    kn = show("receipt", Role.PARENT, "kn", lines=_cart(60))
    assert len(kn.text) <= BODY_LIMIT and "ರೂ 345" in kn.text


def test_a_very_long_name_is_never_cut_on_a_card():
    long_name = "Extra Special Premium Whole Wheat Flour " * 4  # over 100 characters
    out = show("kid_card", Role.KID, lines=[{**LINES[0], "name": long_name}])
    assert " ".join(long_name.split()) in out.text
    assert "..." not in out.text


def _fits(lines=None, fees=None, address=ADDRESS):
    messages.check_fits(lines or LINES, fees or {"Delivery fee": 2000}, 34500, 37500, address)


def test_check_fits_passes_a_normal_cart_and_refuses_one_line_too_many(monkeypatch):
    _fits()
    lines = _cart(1)
    # Find the smallest limit that still fits, then show one more line does not.
    limit = BODY_LIMIT
    while limit > 100:
        monkeypatch.setattr(messages, "BODY_LIMIT", limit - 1)
        try:
            _fits(lines)
        except MessageTooLong:
            break
        limit -= 1
    monkeypatch.setattr(messages, "BODY_LIMIT", limit)
    _fits(lines)
    with pytest.raises(MessageTooLong):
        _fits(_cart(2))


def test_check_fits_uses_the_worst_case_not_this_carts_own_flags(monkeypatch):
    lines = _cart(1)
    easy = show("kid_card", Role.KID, "en", lines=lines, is_duplicate=False).text
    monkeypatch.setattr(
        messages, "BODY_LIMIT", len(easy)
    )  # fits with no warning and a short phrase
    assert len(show("kid_card", Role.KID, "en", lines=lines).text) <= len(easy)
    with pytest.raises(MessageTooLong):
        _fits(lines)  # duplicate warning and the longest phrase do not fit


def test_check_fits_covers_both_languages_for_the_parent(monkeypatch):
    lines = _cart(6)
    kn = show("readback", Role.PARENT, "kn", lines=lines, is_duplicate=True).text
    en = show("readback", Role.PARENT, "en", lines=lines, is_duplicate=True).text
    assert len(kn) != len(en)
    monkeypatch.setattr(messages, "BODY_LIMIT", max(len(kn), len(en)) - 1)
    with pytest.raises(MessageTooLong):
        messages.check_fits(lines, {}, 34500, 37500, ADDRESS)


def test_payment_refuses_an_order_id_longer_than_the_cap():
    show("payment", Role.KID, order_id="9" * messages.MAX_ORDER_ID)
    with pytest.raises(ValueError, match="order id"):
        show("payment", Role.KID, order_id="9" * (messages.MAX_ORDER_ID + 1))


def test_cart_changed_says_nothing_was_ordered_once_in_both_languages():
    for role in Role:
        text = show("blocked", role, reason="cart_changed").text
        assert "The store cart is not the one on the card, so nothing was ordered." in text
        assert text.lower().count("nothing was ordered") == 1
        assert "No money was taken." in text
        kn = show("blocked", role, "kn", reason="cart_changed").text
        assert kn.count("ಏನನ್ನೂ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ") == 1 and "ಹಣ ತೆಗೆದುಕೊಂಡಿಲ್ಲ." in kn
    other = show("blocked", Role.KID, reason="out_of_stock").text
    assert "Nothing was ordered. No money was taken." in other


def test_kannada_parent_messages_say_manevaru_not_magu():
    for kind, role in pairs():
        if role is Role.PARENT:
            assert "ಮಗು" not in show(kind, role, "kn").text
    for code in FAILED:
        assert "ಮಗು" not in show("order_failed", Role.PARENT, "kn", code=code).text
    assert "Ravi ಅವರ" in show("readback", Role.PARENT, "kn", approver_label="Ravi").text


def test_text_that_can_never_fit_is_refused_not_cut():
    giant_phrase = "word " * 400
    with pytest.raises(MessageTooLong):
        render("payment", Role.KID, payload("payment"), lang="en", phrase=giant_phrase)


def test_unknown_things_have_no_generic_fallback():
    with pytest.raises(MissingTemplate):
        render("surprise", Role.PARENT, {"mandate_id": "m1"}, lang="en")
    with pytest.raises(MissingTemplate):
        show("readback", Role.KID)  # written for the parent only
    with pytest.raises(MissingTemplate):
        show("blocked", Role.KID, reason="made_up")
    with pytest.raises(MissingTemplate):
        show("order_failed", Role.KID, code="made_up")
    with pytest.raises(MissingTemplate):
        show("readback", Role.PARENT, "fr")


def test_kid_messages_cannot_be_made_without_the_safe_phrase():
    for phrase in ("", "   "):
        with pytest.raises(ValueError, match="safe-phrase"):
            render("kid_card", Role.KID, payload("kid_card"), lang="en", phrase=phrase)


def test_a_button_for_the_wrong_person_is_refused():
    with pytest.raises(ValueError, match="button"):
        show("sent_to_kid", Role.PARENT, buttons=["approve"])
    with pytest.raises(ValueError, match="button"):
        show("kid_card", Role.KID, buttons=["confirm"])


def test_more_than_three_buttons_is_refused():
    with pytest.raises(ValueError, match="buttons"):
        show("kid_card", Role.KID, buttons=["approve", "reject", "pay", "dont_pay"])


def test_the_card_and_the_replace_question_name_the_asker():
    for kind in ("kid_card", "replace_cart"):
        en = show(kind, Role.KID, "en", asker_label="Lakshmi,  cook").text
        kn = show(kind, Role.KID, "kn", asker_label="Lakshmi,  cook").text
        assert "Lakshmi, cook" in en and "Lakshmi, cook" in kn
        assert "parent" not in en.lower() and "ಪೋಷಕ" not in kn
    assert show("kid_card", Role.KID).text.startswith("🛒 Order from Amma:")


@pytest.mark.parametrize("bad", ["", "   ", None, "x" * 41])
def test_a_missing_or_overlong_asker_label_is_refused(bad):
    with pytest.raises((ValueError, KeyError)):
        show("kid_card", Role.KID, asker_label=bad)


def test_check_fits_allows_for_the_longest_asker_label(monkeypatch):
    seen = []
    real = messages.render

    def spy(kind, role, payload, **kw):
        seen.append((kind, payload.get("asker_label")))
        return real(kind, role, payload, **kw)

    monkeypatch.setattr(messages, "render", spy)
    messages.check_fits(LINES, CARD["fees_paise"], 34500, 37500, ADDRESS)
    assert ("kid_card", "w" * messages.MAX_ASKER_LABEL) in seen


# ----- 12 realistic items (hardening PR) -------------------------------------------------------

TWELVE = [
    ("Nandini Toned Milk", "1 L", 2, 5500),
    ("Greenmeadow Full Cream Milk", "500 ml", 2, 3400),
    ("Nandini Good Life Curd", "1 kg", 1, 7800),
    ("Sunrise Whole Wheat Atta", "5 kg", 1, 24500),
    ("Golden Fields Sona Masoori Rice", "1 kg", 1, 7900),
    ("Fresh Farm Toor Dal", "1 kg", 1, 16500),
    ("Brightfield Refined Sunflower Oil", "1 L", 1, 14900),
    ("Seaside Iodised Salt", "1 kg", 1, 2800),
    ("Hillside Red Leaf Tea", "250 g", 1, 14500),
    ("Coconut Grove Pure Coconut Oil", "500 ml", 1, 11900),
    ("Fresh Onion", "1 kg", 2, 4500),
    ("Fresh Tomato Hybrid", "500 g", 2, 2400),
]
REAL_ADDRESS = (
    "Flat 402, Sri Lakshmi Residency, 4th Cross, 8th Main Road, Malleshwaram, "
    "Bengaluru, Karnataka 560003"
)
MARGIN = 30  # one longer product name must not break a 12-item order


def test_twelve_realistic_items_fit_every_card_with_room_to_spare(monkeypatch):
    lines = [
        {"name": name, "pack": pack, "qty": qty, "unit_price_paise": price}
        for name, pack, qty, price in TWELVE
    ]
    fees = {"Delivery fee": 3000, "Handling fee": 1500, "Small cart fee": 0}
    total = sum(ln["qty"] * ln["unit_price_paise"] for ln in lines) + 4500
    assert total <= 150000  # under the demo per-order cap
    # Worst case on every card (every line usual, duplicate, longest label, phrase, order ID),
    # both languages, with MARGIN characters less than WhatsApp allows.
    monkeypatch.setattr(messages, "BODY_LIMIT", BODY_LIMIT - MARGIN)
    messages.check_fits(lines, fees, total, min(total + 3000, 150000), REAL_ADDRESS)


@pytest.mark.parametrize("lang", ["en", "kn"])
def test_a_duplicate_read_back_still_says_how_to_stop(lang):
    text = show("readback", Role.PARENT, lang, is_duplicate=True).text
    assert button_label(Action.CONFIRM, lang, duplicate=True) in text
    assert button_label(Action.STOP, lang) in text


@pytest.mark.parametrize("lang", ["en", "kn"])
def test_a_duplicate_card_still_says_how_to_reject(lang):
    text = show("kid_card", Role.KID, lang, is_duplicate=True).text
    assert button_label(Action.APPROVE, lang, duplicate=True) in text
    assert button_label(Action.REJECT, lang) in text


# ----- Add item on the read-back (PRD v1.5 s. 5) -----------------------------------------------

ADDED_LINES = [
    {"name": "Sunrise Atta", "pack": "5 kg", "qty": 1, "unit_price_paise": 27000},
    {"name": "Nandini Toned Milk", "pack": "1 L", "qty": 3, "unit_price_paise": 5500},
]
ADDED = [{"name": "Nandini Toned Milk", "pack": "1 L", "qty": 2}]


def added_card(**more) -> dict:
    return {**CARD, "lines": ADDED_LINES, "total_paise": 43500, "added": ADDED, **more}


def test_the_add_item_label_fits_in_both_languages_and_the_readback_has_three_buttons():
    for lang in LANGS:
        assert 0 < label_units(button_label(Action.ADD_MORE, lang)) <= 20
        out = render("readback", Role.PARENT, added_card(), lang=lang)
        assert [a for a, _ in out.buttons] == [Action.CONFIRM, Action.ADD_MORE, Action.STOP]
        assert len({text for _, text in out.buttons}) == 3
    assert button_label(Action.ADD_MORE, "en") == "➕ Add item"
    assert messages.ACTION_ROLES[Action.ADD_MORE] is Role.PARENT


def test_a_plain_readback_also_offers_add_item_and_says_how():
    out = render("readback", Role.PARENT, CARD, lang="en")
    assert [a for a, _ in out.buttons] == [Action.CONFIRM, Action.ADD_MORE, Action.STOP]
    assert "To add more, tap ➕ Add item." in out.text
    assert out.spoken.startswith("Your list: Sunrise Atta")  # no diff: the short list script


def test_an_added_readback_leads_with_the_diff_then_the_full_list_in_text():
    out = render("readback", Role.PARENT, added_card(), lang="en")
    head, *rest = out.text.split("\n")
    assert head == "Added: 2 x Nandini Toned Milk (1 L). Now 4 items, total Rs 435."
    assert "1 x Sunrise Atta, 5 kg: Rs 270" in out.text
    assert "3 x Nandini Toned Milk, 1 L: Rs 165" in out.text
    assert "Please check your order:" not in out.text


def test_an_added_readback_in_kannada_uses_the_kannada_template():
    out = render("readback", Role.PARENT, added_card(), lang="kn")
    line = out.text.split("\n")[0]
    assert line == T["kn"]["added_head"].format(
        added="2 x Nandini Toned Milk (1 L)", count=T["kn"]["many_items"].format(n=4), total="ರೂ 435"
    )


@pytest.mark.parametrize("lang", ["en", "kn"])
def test_the_voice_note_of_an_added_readback_speaks_only_the_added_line(lang):
    out = render("readback", Role.PARENT, added_card(), lang=lang)
    assert out.spoken == out.text.split("\n")[0]
    assert "Sunrise" not in out.spoken and ADDRESS not in out.spoken
    assert "Total:" not in out.spoken


def test_a_long_added_list_names_three_items_and_counts_the_rest():
    names = ["Tea", "Sugar", "Salt", "Rice", "Dal"]
    added = [{"name": n, "pack": "1 kg", "qty": 1} for n in names]
    out = render("readback", Role.PARENT, added_card(added=added), lang="en")
    assert out.text.split("\n")[0] == (
        "Added: 1 x Tea (1 kg), 1 x Sugar (1 kg), 1 x Salt (1 kg), and 2 more."
        " Now 4 items, total Rs 435."
    )


def test_an_added_name_is_cut_in_the_added_line_but_never_in_the_list():
    long = "W" * 90
    lines = [{**ADDED_LINES[0], "name": long}, ADDED_LINES[1]]
    added = [{"name": long, "pack": "5 kg", "qty": 1}]
    out = render("readback", Role.PARENT, added_card(lines=lines, added=added), lang="en")
    assert long not in out.text.split("\n")[0]
    assert f"1 x {long}, 5 kg" in out.text  # the full list is whole


def test_when_the_added_line_does_not_fit_the_normal_head_and_full_list_are_sent(monkeypatch):
    card = {k: v for k, v in added_card().items() if k != "added"}
    plain = render("readback", Role.PARENT, card, lang="en")
    monkeypatch.setattr(messages, "BODY_LIMIT", len(plain.text))  # room for the plain one only
    out = render("readback", Role.PARENT, added_card(), lang="en")
    assert out.text == plain.text
    assert out.text.startswith("🛒 Please check your order:")
    assert out.spoken.startswith("Your list: Sunrise Atta")  # the list script, not "Added"


@pytest.mark.parametrize("bad", [[], "milk", [{"name": "Milk", "pack": "1 L", "qty": 0}]])
def test_a_bad_added_list_is_refused(bad):
    with pytest.raises(ValueError):
        render("readback", Role.PARENT, added_card(added=bad), lang="en")


@pytest.mark.parametrize("lang", ["en", "kn"])
def test_every_add_refused_reason_has_fixed_text_that_fits_and_is_spoken(lang):
    for why in messages.ADD_REFUSED:
        out = render("add_refused", Role.PARENT, {"why": why, "cap_paise": 150000}, lang=lang)
        assert out.buttons == () and out.speak is True and 0 < len(out.text) <= BODY_LIMIT
        assert "{" not in out.text
        assert ("Rs 1,500" in out.text or "ರೂ 1,500" in out.text) is why.startswith("over_cap")


def test_add_refused_wording_in_english_and_a_bad_reason_is_refused():
    assert (
        render(
            "add_refused", Role.PARENT, {"why": "over_cap_order", "cap_paise": 150000}, lang="en"
        ).text
        == "Adding that goes over the limit of Rs 1,500. Your order above is unchanged."
    )
    with pytest.raises(KeyError):
        render("add_refused", Role.PARENT, {"why": "anything", "cap_paise": 1}, lang="en")


# ----- names, not "your family" (UX-C) ----------------------------------------------------------


@pytest.mark.parametrize("lang", ["en", "kn"])
def test_rejected_names_the_approver(lang):
    text = show("rejected", Role.PARENT, lang, approver_label="Ravi").text
    assert "Ravi" in text and "family" not in text and "ಮನೆಯವರ" not in text


@pytest.mark.parametrize("lang", ["en", "kn"])
@pytest.mark.parametrize("dnp", [False, True])
def test_stopped_tells_the_approver_which_asker_stopped(lang, dnp):
    more = {"asker_label": "Cook", "do_not_pay": dnp, "order_id": "ORD100001"}
    text = show("stopped", Role.KID, lang, **more).text
    assert "Cook" in text and "family" not in text and "ಮನೆಯವರ" not in text


@pytest.mark.parametrize("lang", ["en", "kn"])
def test_asker_order_messages_name_the_approver(lang):
    for kind, more in (
        ("readback", {}),
        ("sent_to_kid", {}),
        ("held", {"review": True}),
        ("waiting_for_kid", {}),
        ("needs_review", {}),
        ("needs_review", {"reason": "kid_did_not_pay"}),
        ("needs_review", {"reason": "stopped_before_payment"}),
    ):
        text = show(kind, Role.PARENT, lang, approver_label="Ravi", **more).text
        assert "Ravi" in text, kind
        assert "family" not in text and "ಮನೆಯವರ" not in text, kind


def test_a_row_without_a_label_still_renders_with_a_role_word():
    assert show("rejected", Role.PARENT).text.startswith("Your approver rejected")
    assert show("sent_to_kid", Role.PARENT).text.startswith("📨 Sent to your approver for")
    assert show("stopped", Role.KID).text.startswith("The person who asked stopped")


def test_safe_phrase_only_on_approve_cart_and_pay_messages():
    """PRD v1.5 s. 9E (2 Dec): the phrase guards the messages that ask the approver to
    approve, change their store cart or pay. Status and help go without it."""
    assert {"kid_card", "payment"} <= messages.PHRASE_KINDS
    assert PHRASE in show("kid_card", Role.KID, "en").text
    assert PHRASE not in show("edit_how", Role.KID, "en").text


def test_routines_pick_long_names_fit_reply_button_limit():
    askers = [
        {"label": "A" * 30, "items": ["Nandini Milk"], "cadence": "daily", "hour_ist": 8},
        {"label": "B" * 30, "items": []},
    ]
    out = show("routines_pick", Role.KID, "en", prompt_id="p1", askers=askers)
    assert len(out.buttons) == 2
    assert all(label_units(lbl) <= 20 for _, lbl in out.buttons)
    assert "\n\nTap a name" in out.text


def test_choose_approver_emoji_and_long_names_fit_button_limit():
    labels = ["🏠" * 10 + " Primary Approver", "Backup Approver With Long Name"]
    out = show("choose_approver", Role.PARENT, "en", prompt_id="p1", labels=labels)
    assert len(out.buttons) == 2
    assert all(label_units(lbl) <= 20 for _, lbl in out.buttons)
    assert "1. " in out.text and "Primary Approver" in out.text
    assert "2. Backup Approver With Long Name" in out.text


def test_receipt_cod_includes_items_and_address_when_present():
    out = show("receipt_cod", Role.PARENT, "en", **{**CARD, "order_id": "IM-999"})
    assert "Nandini Toned Milk" in out.text
    assert f"Deliver to: {CARD['address_text']}" in out.text
    assert "Order ID: IM-999" in out.text
    assert "Cash to pay at delivery:" in out.text


def test_problem_report_includes_order_id_when_present():
    out = show("problem_report", Role.KID, "en", order_id="IM-777")
    assert "Order ID: IM-777" in out.text


def test_nudge_ask_and_sent_to_kid_mention_all_buttons():
    nudge = show("nudge_ask", Role.PARENT, "en")
    assert "➕ Add more" in nudge.text
    sent = show("sent_to_kid", Role.PARENT, "en")
    assert "⚡ Urgent" in sent.text


def test_visual_blank_line_separation_on_structured_messages():
    assert "\n\nTap one." in show("choice_ask", Role.PARENT, "en").text
    assert "\n\nTo change a limit, send:" in show("limits_show", Role.KID, "en").text
    assert "\n\nTap ✅ Save" in show("limits_confirm", Role.KID, "en").text
    assert "\n\nSend language" in show("settings_show", Role.PARENT, "en").text
    assert "\n\nNo money was taken." in show("blocked", Role.KID, "en").text
    review = show("needs_review", Role.KID, "en", url="https://store.example/orders/1")
    assert "\n\nOpen the order in the store app:" in review.text


def test_ask_in_accepts_every_ask_word_kind():
    from ordr.bot.texts import ASK_WORDS
    from ordr.gate.app import AskIn

    for kind in set(ASK_WORDS.values()) | {"join"}:
        assert AskIn(kind=kind).kind == kind


def test_backup_approver_join_invite_renders_for_kid_role():
    out = show("join_invite", Role.KID, "en", prompt_id="p1", label="Priya", approver_label="Ravi")
    assert "backup approver (Priya)" in out.text
    assert "ಬ್ಯಾಕಪ್ ಒಪ್ಪಿಗೆದಾರರಾಗಿ (Priya)" in out.text
    assert [a for a, _ in out.buttons] == [Action.JOIN, Action.DECLINE_JOIN]


def test_seen_store_claim_pin_is_once_per_chat(tmp_path):
    from ordr.bot.seen import SeenStore

    store = SeenStore(tmp_path / "bot.db")
    try:
        assert store.claim_pin("chat1") is True
        assert store.claim_pin("chat1") is False
        assert store.claim_pin("chat2") is True
    finally:
        store.close()
