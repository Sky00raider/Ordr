"""Row 3: joining over WhatsApp, adding with a label, removing by tap (PRD v1.5 s. 3).

An invitee becomes active only by their own Join tap. The approver's free text is never matched
to a person: only "add", a contact card, the label for a pending add, and "remove".
"""

import json
from datetime import timedelta

import pytest
from fastmcp.exceptions import ToolError
from test_actions import ActWorld
from test_app import KID, PARENT, STRANGER, Live, make_app

from ordr.gate import db as gdb
from ordr.gate.db import INVITE_TTL

COOK = "919800000031"
DRIVER = "919800000032"


@pytest.fixture
def live(tmp_path):
    with Live(make_app(tmp_path)) as running:
        running.now = running.actions.gate.clock()
        running.actions.gate.clock = lambda: running.now
        yield running
        assert gdb.verify_chain(running.db.conn())


async def say(live, text=None, contact=None, number=KID) -> str:
    body = {"text": text} if contact is None else {"contact": contact}
    response = await live.call("POST", "/internal/command", number=number, json=body)
    assert response.status_code == 200, response.text
    return response.json()["code"]


async def ask_join(live, number=COOK) -> dict:
    response = await live.call("POST", "/internal/ask", number=number, json={"kind": "join"})
    return response.json()


def status(live, number) -> str | None:
    row = (
        live.db.conn()
        .execute(
            "SELECT status FROM members WHERE number = ? ORDER BY rowid DESC LIMIT 1", (number,)
        )
        .fetchone()
    )
    return row["status"] if row else None


def kinds(rows, number) -> list[str]:
    return [r["kind"] for r in rows if r["number"] == number]


def one(rows, kind) -> dict:
    [row] = [r for r in rows if r["kind"] == kind]
    return row


async def invite(live, number=COOK, label="Lakshmi") -> None:
    assert await say(live, contact=number) == "add_ask_label"
    assert await say(live, label) == "invited"
    await live.drain()


async def join(live, number=COOK) -> None:
    await ask_join(live, number)
    [prompt_id] = {b["ref"] for b in one(await live.drain(), "join_invite")["buttons"]}
    assert (await live.press("join", prompt_id, number))["code"] == "joined"


# ----- the whole way in ------------------------------------------------------------------------


async def test_add_label_hi_join_language_voice_then_the_new_asker_can_shop(live):
    assert await say(live, "add") == "asked"
    assert kinds(await live.drain(), KID) == ["add_ask_contact"]
    assert await say(live, contact=COOK) == "add_ask_label"
    assert kinds(await live.drain(), KID) == ["add_ask_label"]
    assert await say(live, "  Lakshmi   cook ") == "invited"
    rows = await live.drain()
    assert kinds(rows, KID) == ["invited"] and "Lakshmi cook" in rows[0]["text"]
    assert kinds(rows, COOK) == []  # not messaged until they write first (WhatsApp 24 h rule)
    assert status(live, COOK) == "invited"

    found = (await live.call("GET", "/internal/member", number=COOK)).json()
    assert (found["status"], found["role"], found["label"]) == ("invited", "parent", "Lakshmi cook")
    with pytest.raises(ToolError):
        await live.tool("search_products", {"query": "atta"}, number=COOK)

    assert await ask_join(live) == {"ok": True, "code": "asked"}
    question = one(await live.drain(), "join_invite")
    assert question["number"] == COOK
    assert [b["action"] for b in question["buttons"]] == ["join", "decline_join"]
    assert "Lakshmi cook" in question["text"] and "ಸೇರಿಸಿದ್ದಾರೆ" in question["text"]
    [join_ref] = {b["ref"] for b in question["buttons"]}

    assert (await live.press("join", join_ref, COOK))["code"] == "joined"
    assert status(live, COOK) == "active"
    rows = await live.drain()
    assert kinds(rows, KID) == ["joined"] and kinds(rows, COOK) == ["choose_lang"]
    assert "Step 1 of 2" in one(rows, "choose_lang")["text"]  # right after Join only
    [lang_ref] = {b["ref"] for b in one(rows, "choose_lang")["buttons"]}
    assert (await live.press("lang_kn", lang_ref, COOK))["code"] == "lang_set"
    rows = await live.drain()
    assert kinds(rows, COOK) == ["lang_set", "choose_voice"]
    [voice_ref] = {b["ref"] for b in one(rows, "choose_voice")["buttons"]}
    assert (await live.press("voice_on", voice_ref, COOK))["code"] == "voice_set"
    done = one(await live.drain(), "voice_set")
    assert "ಸಿದ್ಧವಾಗಿದೆ" in done["text"] and "Approver" in done["text"]
    assert "ಆನ್ ಆಗಿವೆ" in done["text"] and "ಸಿದ್ಧವಾದಾಗ" not in done["text"]  # voice is on now
    member = gdb.member_for_number(live.db.conn(), COOK)
    assert (member["lang"], member["voice"], member["joined_at"] is not None) == ("kn", 1, True)
    assert not (await live.tool("search_products", {"query": "atta"}, number=COOK)).is_error
    assert (await live.press("join", join_ref, COOK))["code"] == "not_current"  # once only


# ----- the label ---------------------------------------------------------------------------------


async def test_text_is_a_label_only_while_an_add_is_pending(live):
    assert await say(live, "Lakshmi") == "not_command"  # no pending add: never a name
    assert await say(live, contact=COOK) == "add_ask_label"
    assert await say(live, "x" * 41) == "add_bad_label"
    assert await say(live, "AMMA") == "add_label_taken"  # case blind, Amma is in the family
    assert await say(live, "+91 98000 00031") == "add_bad_label"  # a number is never a name
    assert await say(live, "Ravi 9800000") == "add_bad_label"
    assert status(live, COOK) is None  # the add prompt is still open after each refusal
    assert await say(live, "Lakshmi") == "invited"
    assert await say(live, "Ravi") == "not_command"  # used once


async def test_the_add_prompt_lasts_15_minutes_and_the_newest_counts(live):
    assert await say(live, contact=COOK) == "add_ask_label"
    live.now += timedelta(minutes=15)
    assert await say(live, "Lakshmi") == "not_command"
    assert status(live, COOK) is None
    assert await say(live, contact=COOK) == "add_ask_label"
    assert await say(live, contact=DRIVER) == "add_ask_label"
    assert await say(live, "Raju") == "invited"
    assert (status(live, COOK), status(live, DRIVER)) == (None, "invited")


async def test_only_the_approver_can_add_and_bad_cards_are_refused(live):
    for number in (PARENT, STRANGER, ""):
        response = await live.call(
            "POST", "/internal/command", number=number, json={"contact": COOK}
        )
        assert response.json()["code"] == "not_found"
    assert await say(live, contact="") == "add_no_id"
    assert await say(live, contact="+91 98000") == "add_no_id"
    assert await say(live, contact=PARENT) == "add_number_taken"
    assert await say(live, contact=KID) == "add_number_taken"
    for body in ({}, {"text": "add", "contact": COOK}, {"number": COOK}):
        response = await live.call("POST", "/internal/command", number=KID, json=body)
        assert response.status_code == 422


async def test_at_most_five_askers_counting_invites(live):
    for n in range(4):  # Amma is the first
        await invite(live, f"91980000004{n}", f"Asker {n}")
    assert await say(live, "add") == "asked"
    assert kinds(await live.drain(), KID) == ["add_full"]
    assert await say(live, contact=COOK) == "add_full"
    assert status(live, COOK) is None


async def test_one_number_is_invited_into_one_household_only(live, tmp_path):
    await invite(live)
    assert await say(live, contact=COOK) == "add_number_taken"


# ----- what never counts -----------------------------------------------------------------------


async def test_a_join_press_counts_only_from_the_invitee_on_the_newest_invite(live):
    await invite(live)
    await ask_join(live)
    [old] = {b["ref"] for b in one(await live.drain(), "join_invite")["buttons"]}
    await ask_join(live)  # they wrote "hi" again
    [new] = {b["ref"] for b in one(await live.drain(), "join_invite")["buttons"]}
    for number in (KID, PARENT, STRANGER):
        assert (await live.press("join", new, number))["code"] == "not_found"
    assert (await live.press("join", old, COOK))["code"] == "not_current"
    assert (await live.press("lang_kn", new, COOK))["code"] == "not_found"  # wrong kind
    assert status(live, COOK) == "invited"
    assert (await live.press("join", new, COOK))["code"] == "joined"


async def test_an_active_member_cannot_ask_for_join_and_an_invitee_cannot_ask_for_settings(live):
    await invite(live)
    assert (await ask_join(live, PARENT))["code"] == "not_found"
    response = await live.call("POST", "/internal/ask", number=COOK, json={"kind": "lang"})
    assert response.json()["code"] == "not_found"
    assert await live.outbox() == []


async def test_decline_frees_the_number(live):
    await invite(live)
    await ask_join(live)
    [ref] = {b["ref"] for b in one(await live.drain(), "join_invite")["buttons"]}
    assert (await live.press("decline_join", ref, COOK))["code"] == "declined"
    assert status(live, COOK) == "removed"
    assert kinds(await live.drain(), KID) == ["declined"]
    assert (await live.call("GET", "/internal/member", number=COOK)).status_code == 404
    await invite(live, label="Lakshmi")  # the number and the label are free again
    assert status(live, COOK) == "invited"


async def test_an_invite_expires_after_24_hours(live):
    await invite(live)
    await ask_join(live)
    [ref] = {b["ref"] for b in one(await live.drain(), "join_invite")["buttons"]}
    live.now += INVITE_TTL
    assert (await live.press("join", ref, COOK))["code"] == "not_current"  # before the sweep
    assert status(live, COOK) == "invited"
    assert gdb.expire_invites(live.db, live.now)
    assert status(live, COOK) == "expired"
    assert kinds(await live.drain(), KID) == ["invite_expired"]
    assert (await live.call("GET", "/internal/member", number=COOK)).status_code == 404
    assert await say(live, contact=COOK) == "add_ask_label"  # free again


async def test_a_join_invite_is_dropped_if_they_are_no_longer_invited(live):
    await invite(live)
    await ask_join(live)  # written, not yet sent
    with live.db.tx() as conn:
        gdb.remove_member(conn, gdb.member_for_number(conn, COOK, invited=True)["member_id"])
    assert await live.outbox() == []


# ----- remove ----------------------------------------------------------------------------------


async def remove_rows(live) -> list[dict]:
    assert await say(live, "remove") == "asked"
    return [r for r in await live.drain() if r["kind"] == "remove_choose"]


async def test_remove_lists_everyone_with_numbered_buttons_three_a_message(live):
    for n, number in enumerate(("919800000041", "919800000042", "919800000043")):
        await invite(live, number, f"Grandmother Shantha {n}")
    rows = await remove_rows(live)
    assert len(rows) == 2
    buttons = [b for r in rows for b in r["buttons"]]
    assert [b["option"] for b in buttons] == [0, 1, 2, 3]
    assert len({b["ref"] for b in buttons}) == 1
    assert len({b["label"] for b in buttons}) == 4  # cut labels stay apart by number
    assert all(b["action"] == "remove_member" for b in buttons)
    assert "4. Grandmother Shantha 2" in rows[0]["text"]


async def test_removing_an_asker_stops_their_open_order_in_the_same_step(live):
    mandate_id = await live.prepared()
    assert (await live.press("confirm", mandate_id, PARENT))["code"] == "confirmed"
    await live.drain()
    [row] = await remove_rows(live)
    [button] = row["buttons"]
    assert "Amma" in button["label"]
    out = await live.press("remove_member", button["ref"], KID, option=button["option"])
    assert out["code"] == "removed"
    assert status(live, PARENT) == "removed"
    assert live.state(mandate_id) == "ABORTED"
    rows = await live.drain()
    assert kinds(rows, KID) == ["stopped", "removed"]  # the normal Stop message, then removed
    assert kinds(rows, PARENT) == []  # a removed asker gets nothing more
    assert (await live.press("stop", mandate_id, PARENT))["code"] == "not_found"
    with pytest.raises(ToolError):
        await live.tool("search_products", {"query": "atta"}, number=PARENT)
    again = await live.press("remove_member", button["ref"], KID, option=0)
    assert again["code"] == "not_current"


async def test_only_the_approver_removes_and_only_from_the_list(live):
    await invite(live)
    [row] = await remove_rows(live)
    ref = row["buttons"][0]["ref"]
    assert (await live.press("remove_member", ref, PARENT, option=0))["code"] == "not_found"
    assert (await live.press("remove_member", ref, KID))["code"] == "not_found"  # no option
    assert (await live.press("remove_member", ref, KID, option=5))["code"] == "not_found"
    assert (await live.press("join", ref, KID))["code"] == "not_found"
    assert (status(live, PARENT), status(live, COOK)) == ("active", "invited")
    assert (await live.press("remove_member", ref, KID, option=1))["code"] == "removed"
    assert status(live, COOK) == "removed"  # an invite can be withdrawn too


async def test_remove_with_no_one_says_so(live):
    with live.db.tx() as conn:
        gdb.remove_member(conn, gdb.member_for_number(conn, PARENT)["member_id"])
    assert await say(live, "remove") == "asked"
    assert kinds(await live.drain(), KID) == ["remove_none"]


async def test_the_audit_log_names_no_number_and_no_label(live):
    await invite(live)
    await join(live)
    rows = live.db.conn().execute("SELECT event, data_json FROM audit_log").fetchall()
    text = json.dumps([tuple(r) for r in rows])
    assert {"member_invited", "member_joined"} <= {r["event"] for r in rows}
    assert COOK not in text and "Lakshmi" not in text


# ----- an asker removed after approval: blocked, zero checkout calls ---------------------------


async def test_typing_a_phone_number_guides_to_contact_and_cancel_aborts_pending_add(live):
    assert await say(live, "+91 98000 00031") == "asked"
    assert kinds(await live.drain(), KID) == ["add_send_contact"]
    assert await say(live, contact=COOK) == "add_ask_label"
    await live.drain()
    assert await say(live, "cancel") == "add_cancelled"
    assert kinds(await live.drain(), KID) == ["add_cancelled"]
    assert status(live, COOK) is None
    assert await say(live, "Lakshmi") == "not_command"  # prompt was closed by cancel
    await invite(live, COOK, "Lakshmi")
    assert status(live, COOK) == "invited"


async def test_later_language_question_has_no_onboarding_step(live):
    for number in (PARENT, KID):
        resp = await live.call("POST", "/internal/ask", number=number, json={"kind": "lang"})
        assert resp.json() == {"ok": True, "code": "asked"}
        question = one(await live.drain(), "choose_lang")
        assert "Step 1 of 2" not in question["text"] and "Welcome" not in question["text"]
        assert "Choose your language." in question["text"]


async def test_later_voice_toggle_stays_short_without_onboarding_welcome(live):
    resp = await live.call("POST", "/internal/ask", number=PARENT, json={"kind": "voice"})
    assert resp.json() == {"ok": True, "code": "asked"}
    [voice_ref] = {b["ref"] for b in one(await live.drain(), "choose_voice")["buttons"]}
    assert (await live.press("voice_on", voice_ref, PARENT))["code"] == "voice_set"
    done = one(await live.drain(), "voice_set")
    assert "all set" not in done["text"].lower()


async def test_an_asker_removed_after_approval_is_blocked_with_zero_checkout_calls(
    tmp_path, monkeypatch
):
    w = ActWorld(tmp_path, monkeypatch)
    try:
        mandate_id = await w.confirmed()

        async def remove_mid_approval():
            with w.db.tx() as conn:
                gdb.remove_member(conn, w.asker_id)

        w.on_call("get_cart", before=remove_mid_approval)
        assert await w.code("approve", mandate_id) == "blocked"
        w.blocked(mandate_id, "asker_removed")
        assert (w.attempts, w.placed) == (0, [])
    finally:
        w.db.close()
