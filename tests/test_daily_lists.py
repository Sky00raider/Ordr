"""Daily lists on top of #113: old databases accept the new prompt kinds, "set X as my daily
list" reaches the gate, the routine nudge has a window, the approver sees and changes each
asker's list, and the approver's per-day cap and reminder delay (household_limits)."""

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from gate_fakes import make_household

from ordr.config import load_policy
from ordr.contracts import Action, PromptKind, Role, State
from ordr.gate import db as gdb
from ordr.gate.actions import Actions, _parse_limit
from ordr.gate.messages import render
from ordr.gate.service import Gate, GateError
from ordr.gate.store_client import StoreClient
from ordr.gate.upi import SimulatedUpi
from ordr.store.server import STORE, mcp
from ordr.store.state import ADDRESSES

SERVER_KEY = "k" * 64
TOKEN = "t" * 32
PARENT = "919800000001"
KID = "919800000002"
ATTA = ("sku_sunrise_atta_5kg", "spin_sunrise_atta_5kg")
MILK = ("sku_nandini_toned_1l", "spin_nandini_toned_1l")
T0 = datetime(2026, 12, 2, 4, 0, tzinfo=UTC)  # Wednesday 09:30 IST


def item(ids: tuple[str, str], qty: int = 1) -> dict:
    return {"sku_id": ids[0], "spin_id": ids[1], "qty": qty, "heard_as": "test"}


@pytest.fixture
def w(tmp_path):
    STORE.reset()
    now = [T0]
    db = gdb.Database(tmp_path / "ordr.db")
    with db.tx() as conn:
        hid, asker_id, approver_id = make_household(
            conn, asker=PARENT, approver=KID, address_text=ADDRESSES[0]["addressLine"]
        )
    gate = Gate(db, StoreClient(mcp), load_policy(), TOKEN, clock=lambda: now[0])
    world = SimpleNamespace(
        db=db,
        gate=gate,
        actions=Actions(gate, SimulatedUpi(STORE), SERVER_KEY),
        hid=hid,
        asker_id=asker_id,
        approver_id=approver_id,
        now=now,
        parent=gate.authenticate(TOKEN, PARENT),
        n=[0],
    )
    yield world
    db.close()


def _outbox(db: gdb.Database, kind: str | None = None) -> list[dict]:
    rows = db.conn().execute("SELECT * FROM outbox ORDER BY id").fetchall()
    out = [
        {"member_id": r["member_id"], "kind": r["kind"], "payload": json.loads(r["payload_json"])}
        for r in rows
    ]
    return [r for r in out if kind is None or r["kind"] == kind]


def _last(db: gdb.Database, kind: str) -> dict:
    return _outbox(db, kind)[-1]


def _render_all(db: gdb.Database) -> None:
    for row in _outbox(db):
        role = Role(gdb.get_member(db.conn(), row["member_id"])["role"])
        for lang in ("en", "kn"):
            render(row["kind"], role, row["payload"], lang=lang, phrase="blue kettle")


async def tap(w, number, action, ref, option=None):
    w.n[0] += 1
    return await w.actions.act(number, f"m{w.n[0]}", action.value, ref, option)


async def _limit(w, text: str) -> dict:
    """The approver's words, then Save."""
    w.actions.command(KID, text=text)
    prompt = _last(w.db, "limits_confirm")["payload"]
    return await tap(w, KID, Action.LIMITS_SAVE, prompt["prompt_id"])


async def _order(w):
    await w.gate.search_products(w.parent, "atta")
    await w.gate.search_products(w.parent, "milk")
    return await w.gate.prepare_order(w.parent, [item(ATTA), item(MILK)])  # Rs 345


# ----- per-day cap and reminder in household_limits --------------------------------------


def test_day_and_reminder_words_are_read_by_code():
    assert _parse_limit("day cap 1000") == ("daily", 1000)
    assert _parse_limit("daily limit rs 500") == ("daily", 500)
    assert _parse_limit("day off") == ("daily", 0)
    assert _parse_limit("reminder 15") == ("reminder", 15)
    assert _parse_limit("reminder 15 min") == ("reminder", 15)
    assert _parse_limit("reminder off") is None
    assert _parse_limit("order cap 2000") == ("per_order", 2000)  # unchanged


async def test_limits_show_the_day_cap_and_reminder(w):
    w.actions.command(KID, text="limits")
    shown = _last(w.db, "limits_show")["payload"]
    assert shown["day_cap"] == 0 and shown["reminder"] == 10
    text = render("limits_show", Role.KID, shown, lang="en", phrase="blue kettle").text
    assert "Per day: no limit" in text and "after 10 min" in text
    _render_all(w.db)


async def test_day_cap_counts_todays_orders(w):
    assert (await _limit(w, "day cap 400"))["code"] == "limits_saved"
    assert w.gate.limits(w.db.conn(), w.hid).daily == 40000
    out = await _order(w)
    row = gdb.get_mandate(w.db.conn(), out["mandate_id"])
    assert (row["total_paise"], row["max_total_paise"]) == (34500, 37500)
    with w.db.tx() as conn:
        conn.execute("UPDATE mandates SET state = 'PAID' WHERE id = ?", (out["mandate_id"],))
    with pytest.raises(GateError) as err:
        await _order(w)
    assert (err.value.code, err.value.reason) == ("over_cap", "per_day")
    w.now[0] = T0 + timedelta(days=1)  # a new day
    assert (await _order(w))["mandate_id"]
    _render_all(w.db)


async def test_day_cap_saved_while_a_card_waits_blocks_at_approval(w):
    out = await _order(w)
    mid = out["mandate_id"]
    assert (await tap(w, PARENT, Action.CONFIRM, mid))["ok"]
    assert (await _limit(w, "day cap 300"))["code"] == "limits_saved"
    assert not (await tap(w, KID, Action.APPROVE, mid))["ok"]
    assert gdb.get_mandate(w.db.conn(), mid)["state"] == State.BLOCKED.value


async def test_other_limits_keep_the_day_cap(w):
    await _limit(w, "day cap 800")
    await _limit(w, "order cap 2000")
    caps = w.gate.limits(w.db.conn(), w.hid)
    assert (caps.per_order, caps.daily) == (200000, 80000)
    await _limit(w, "day off")
    assert w.gate.limits(w.db.conn(), w.hid).daily == 0


async def test_reminder_out_of_range_is_refused(w):
    w.actions.command(KID, text="reminder 90")
    assert _last(w.db, "limits_bad")["payload"]["problem"] == "reminder_range"
    assert _outbox(w.db, "limits_confirm") == []
    _render_all(w.db)


async def test_reminder_uses_the_households_own_delay(w):
    out = await _order(w)
    await tap(w, PARENT, Action.CONFIRM, out["mandate_id"])
    assert (await _limit(w, "reminder 30"))["code"] == "limits_saved"
    w.now[0] = T0 + timedelta(minutes=11)  # past policy's 10, before the household's 30
    assert w.actions.sweep_reminders() == []
    w.now[0] = T0 + timedelta(minutes=31)
    assert w.actions.sweep_reminders() == [out["mandate_id"]]


# ----- daily lists ----------------------------------------------------------------------


async def _routine(w) -> None:
    product = (await w.gate.search_products(w.parent, "milk"))["products"][0]
    prop = w.actions.save_daily_list(
        PARENT, [{"sku_id": product["sku_id"], "spin_id": product["spin_id"], "qty": 2}]
    )
    assert prop["ok"], prop
    assert (await tap(w, PARENT, Action.DAILY_SAVE, prop["prompt_id"]))["code"] == "daily_saved"


async def test_save_daily_list_refuses_ids_not_from_a_search(w):
    res = w.actions.save_daily_list(PARENT, [{"sku_id": "x", "spin_id": "y", "qty": 1}])
    assert res == {"ok": False, "code": "item_not_from_search"}
    assert w.actions.save_daily_list(KID, [{"sku_id": "x", "spin_id": "y"}])["ok"] is False


async def test_routine_nudge_goes_later_in_its_window_once(w):
    await _routine(w)  # 08:00 IST by default; now is 09:30
    assert w.actions.nudge.sweep() == [w.asker_id]
    assert w.actions.nudge.sweep() == []
    w.now[0] = T0 + timedelta(days=1, hours=3)  # 12:30 IST: past the 3 h window
    assert w.actions.nudge.sweep() == []


async def test_approver_sees_every_list_and_pauses_one(w):
    await _routine(w)
    assert w.actions.ask(KID, "daily")["code"] == "asked"
    pick = _last(w.db, "routines_pick")
    assert pick["member_id"] == w.approver_id
    assert pick["payload"]["askers"][0]["cadence"] == "daily"
    await tap(w, KID, Action.ROUTINE_ASKER, pick["payload"]["prompt_id"], 0)
    menu = _last(w.db, "daily_menu")
    assert menu["member_id"] == w.approver_id and menu["payload"]["label"] == "Amma"
    await tap(w, KID, Action.DAILY_SCHEDULE, menu["payload"]["prompt_id"])
    cadence = _last(w.db, "daily_pick_cadence")["payload"]
    res = await tap(w, KID, Action.DAILY_SET_CADENCE, cadence["prompt_id"], 2)
    assert res["code"] == "daily_updated"
    assert gdb.get_daily_routine(w.db.conn(), w.asker_id)["cadence"] == "off"
    told = _last(w.db, "daily_changed_by")
    assert told["member_id"] == w.asker_id
    _render_all(w.db)


async def test_approver_retimes_and_clears_a_list(w):
    await _routine(w)
    for step in ("time", "clear"):
        w.actions.ask(KID, "daily")
        pick = _last(w.db, "routines_pick")["payload"]
        await tap(w, KID, Action.ROUTINE_ASKER, pick["prompt_id"], 0)
        menu = _last(w.db, "daily_menu")["payload"]
        if step == "time":
            await tap(w, KID, Action.DAILY_TIME, menu["prompt_id"])
            when = _last(w.db, "daily_pick_time")["payload"]
            assert (await tap(w, KID, Action.DAILY_SET_TIME, when["prompt_id"], 2))["ok"]
            assert gdb.get_daily_routine(w.db.conn(), w.asker_id)["hour_ist"] == 18
        else:
            res = await tap(w, KID, Action.DAILY_CLEAR, menu["prompt_id"])
            assert res["code"] == "daily_cleared"
    assert gdb.get_daily_routine(w.db.conn(), w.asker_id) is None
    assert _last(w.db, "daily_cleared_by")["member_id"] == w.asker_id
    _render_all(w.db)


async def test_no_list_yet_is_said_plainly(w):
    w.actions.ask(KID, "daily")
    pick = _last(w.db, "routines_pick")["payload"]
    await tap(w, KID, Action.ROUTINE_ASKER, pick["prompt_id"], 0)
    assert _last(w.db, "routine_none_for")["payload"] == {"label": "Amma"}
    _render_all(w.db)


async def test_the_asker_cannot_press_the_approvers_list_prompt(w):
    await _routine(w)
    w.actions.ask(KID, "daily")
    pick = _last(w.db, "routines_pick")["payload"]
    assert (await tap(w, PARENT, Action.ROUTINE_ASKER, pick["prompt_id"], 0))["code"] == (
        "not_found"
    )


async def test_a_prompt_for_another_households_asker_is_refused(w):
    await _routine(w)
    with w.db.tx() as conn:
        _, other_asker, _ = make_household(
            conn, asker="919800000011", approver="919800000012", account="acct2"
        )
        pid = gdb.create_prompt(conn, w.approver_id, PromptKind.DAILY_MENU, {"for": other_asker})
    assert (await tap(w, KID, Action.DAILY_CLEAR, pid))["code"] == "not_current"


# ----- old databases ----------------------------------------------------------------------

OLD_KINDS = (
    "lang voice join choice add remove forget agent arrival problem_item problem_reason "
    "problem_send problem_noted nudge"
).split()


def test_an_old_prompts_table_is_rebuilt_and_keeps_its_rows(tmp_path):
    path = tmp_path / "old.db"
    db = gdb.Database(path)
    with db.tx() as conn:
        _, asker_id, _ = make_household(conn, asker=PARENT, approver=KID)
        gdb.create_prompt(conn, asker_id, PromptKind.LANG, {})
    db.close()
    # Make the prompts table as it was before 2 Dec: only the old kinds allowed.
    conn = sqlite3.connect(path)
    old_check = ", ".join(f"'{k}'" for k in OLD_KINDS)
    conn.executescript(
        "PRAGMA foreign_keys=OFF; BEGIN;"
        + gdb._prompts_table("prompts_old").replace(gdb._kind_list(), old_check)
        + f"; INSERT INTO prompts_old SELECT {gdb.PROMPT_COLUMNS} FROM prompts;"
        "DROP TABLE prompts; ALTER TABLE prompts_old RENAME TO prompts; COMMIT;"
    )
    with pytest.raises(sqlite3.IntegrityError):  # what broke daily lists on old databases
        conn.execute(
            "INSERT INTO prompts VALUES ('p2', ?, 'daily_menu', '{}', 'x', 'y', NULL)", (asker_id,)
        )
    conn.close()

    db = gdb.Database(path)
    try:
        c = db.conn()
        assert c.execute("SELECT COUNT(*) FROM prompts").fetchone()[0] == 1
        assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
        trigger = c.execute("SELECT 1 FROM sqlite_master WHERE name = 'prompt_fixed'")
        assert trigger.fetchone() is not None
        with db.tx() as tx:
            for n, kind in enumerate(PromptKind):
                tx.execute(
                    "INSERT INTO prompts VALUES (?, ?, ?, '{}', 'x', 'y', NULL)",
                    (f"new{n}", asker_id, kind.value),
                )
    finally:
        db.close()
    gdb.Database(path).close()  # a second start changes nothing


def test_an_old_limits_table_gets_the_day_and_reminder_columns(tmp_path):
    path = tmp_path / "old.db"
    gdb.Database(path).close()
    conn = sqlite3.connect(path)
    conn.executescript(
        "ALTER TABLE household_limits DROP COLUMN daily_cap_paise;"
        "ALTER TABLE household_limits DROP COLUMN reminder_minutes;"
    )
    conn.close()
    db = gdb.Database(path)
    have = {r[1] for r in db.conn().execute("PRAGMA table_info(household_limits)")}
    db.close()
    assert {"daily_cap_paise", "reminder_minutes"} <= have
