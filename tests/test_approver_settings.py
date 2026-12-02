"""The approver's settings (caps per order, day and month, reminder, emergency cash), the
askers' daily lists seen by the approver, and the migration of databases made before 2 Dec."""

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from gate_fakes import make_household

from ordr.config import load_policy
from ordr.contracts import Action, PromptKind, Role, State
from ordr.gate import db as gdb
from ordr.gate import limits
from ordr.gate.actions import Actions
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
BACKUP = "919800000004"
ATTA = ("sku_sunrise_atta_5kg", "spin_sunrise_atta_5kg")
MILK = ("sku_nandini_toned_1l", "spin_nandini_toned_1l")
# Wednesday 2 Dec 2026, 09:30 IST
T0 = datetime(2026, 12, 2, 4, 0, tzinfo=UTC)


def item(ids: tuple[str, str], qty: int = 1) -> dict:
    return {"sku_id": ids[0], "spin_id": ids[1], "qty": qty, "heard_as": "test"}


def _world(path) -> SimpleNamespace:
    STORE.reset()
    now = [T0]
    db = gdb.Database(path)
    with db.tx() as conn:
        hid, asker_id, approver_id = make_household(
            conn, asker=PARENT, approver=KID, address_text=ADDRESSES[0]["addressLine"]
        )
    gate = Gate(db, StoreClient(mcp), load_policy(), TOKEN, clock=lambda: now[0])
    actions = Actions(gate, SimulatedUpi(STORE), SERVER_KEY)
    return SimpleNamespace(
        db=db,
        gate=gate,
        actions=actions,
        hid=hid,
        asker_id=asker_id,
        approver_id=approver_id,
        now=now,
        parent=gate.authenticate(TOKEN, PARENT),
    )


@pytest.fixture
def w(tmp_path):
    world = _world(tmp_path / "ordr.db")
    yield world
    world.db.close()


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
    """Every queued message renders in both languages (as the outbox would send it)."""
    for row in _outbox(db):
        member = gdb.get_member(db.conn(), row["member_id"])
        role = Role(member["role"])
        for lang in ("en", "kn"):
            render(row["kind"], role, row["payload"], lang=lang, phrase="blue kettle")


async def _tap(w, number: str, action: Action, prompt_id: str, option: int | None = None):
    return await w.actions.act(number, f"m{_tap.n}", action.value, prompt_id, option)


_tap.n = 0


async def tap(w, number, action, prompt_id, option=None):
    _tap.n += 1
    return await _tap(w, number, action, prompt_id, option)


async def _set(w, key: str, value: int) -> dict:
    """The approver's two taps: the setting, then the value."""
    w.actions.ask(KID, "settings")
    menu = _last(w.db, "settings_menu")["payload"]
    res = await tap(w, KID, Action.SETTING_PICK, menu["prompt_id"], menu["keys"].index(key))
    assert res["ok"], res
    values = _last(w.db, "setting_values")["payload"]
    return await tap(
        w, KID, Action.SETTING_VALUE, values["prompt_id"], values["values"].index(value)
    )


# ----- settings menu ---------------------------------------------------------------------


async def test_approver_settings_show_every_limit_and_a_tap_list(w):
    assert w.actions.ask(KID, "settings")["code"] == "asked"
    shown = _last(w.db, "settings_show")["payload"]
    assert shown["order_cap"] == 150000 and shown["month_cap"] == 600000
    assert shown["day_cap"] == 0 and shown["reminder"] == 10 and shown["cod_cap"] == 0
    menu = _last(w.db, "settings_menu")
    assert menu["member_id"] == w.approver_id
    assert menu["payload"]["keys"] == [*limits.SETTING_KEYS, "routines"]
    _render_all(w.db)
    text = render("settings_show", Role.KID, shown, lang="en", phrase="blue kettle").text
    assert "Rs 1,500 per order" in text and "off per day" in text


async def test_asker_settings_have_no_menu(w):
    w.actions.ask(PARENT, "settings")
    assert _outbox(w.db, "settings_menu") == []
    assert "month_cap" not in _last(w.db, "settings_show")["payload"]


async def test_approver_taps_change_the_per_order_cap_with_an_audit_row(w):
    res = await _set(w, "per_order_cap_paise", 100000)
    assert res["ok"] and res["code"] == "setting_saved"
    assert _last(w.db, "setting_saved")["payload"] == {
        "key": "per_order_cap_paise",
        "value": 100000,
    }
    assert w.gate.limits(w.db.conn(), w.hid).per_order_cap_paise == 100000
    audit = (
        w.db.conn()
        .execute("SELECT data_json FROM audit_log WHERE event = 'setting_changed'")
        .fetchone()
    )
    assert json.loads(audit["data_json"])["new"] == 100000
    assert gdb.verify_chain(w.db.conn())
    _render_all(w.db)


async def test_a_value_tap_counts_once(w):
    w.actions.ask(KID, "settings")
    menu = _last(w.db, "settings_menu")["payload"]
    await tap(w, KID, Action.SETTING_PICK, menu["prompt_id"], 0)
    values = _last(w.db, "setting_values")["payload"]
    assert (await tap(w, KID, Action.SETTING_VALUE, values["prompt_id"], 0))["ok"]
    again = await tap(w, KID, Action.SETTING_VALUE, values["prompt_id"], 1)
    assert again["code"] == "not_current"
    assert w.gate.limits(w.db.conn(), w.hid).per_order_cap_paise == values["values"][0]


async def test_the_asker_cannot_press_the_approvers_settings(w):
    w.actions.ask(KID, "settings")
    menu = _last(w.db, "settings_menu")["payload"]
    res = await tap(w, PARENT, Action.SETTING_PICK, menu["prompt_id"], 0)
    assert res["code"] == "not_found"
    assert _outbox(w.db, "setting_values") == []


async def test_a_backup_approver_sees_but_cannot_change_money_settings(w):
    with w.db.tx() as conn:
        gdb.add_member(
            conn,
            household_id=w.hid,
            role=Role.KID,
            label="Backup",
            number=BACKUP,
            lang="en",
            voice=False,
        )
    w.actions.ask(BACKUP, "settings")
    menu = _last(w.db, "settings_menu")["payload"]
    res = await tap(w, BACKUP, Action.SETTING_PICK, menu["prompt_id"], 0)
    assert res["ok"]
    assert _outbox(w.db, "setting_values") == []
    assert _last(w.db, "setting_primary_only")["payload"]["approver_label"] == "Approver"
    _render_all(w.db)


def test_only_preset_values_are_valid():
    policy = load_policy()
    assert limits.valid(policy, "per_order_cap_paise", 100000)
    assert not limits.valid(policy, "per_order_cap_paise", 123)
    assert not limits.valid(policy, "per_order_cap_paise", True)
    assert not limits.valid(policy, "unknown", 100000)
    # A reminder at or after the card's expiry would never be sent.
    short = policy.model_copy(update={"mandate_ttl_minutes": 15})
    assert 15 not in limits.options(short, "approver_reminder_minutes")


# ----- the gate uses the household's own caps -------------------------------------------


def _force(w, key: str, value: int) -> None:
    """A value below the presets, written straight in, so a small test order crosses it."""
    with w.db.tx() as conn:
        conn.execute(
            "INSERT INTO household_settings (household_id, key, value, updated_at) "
            "VALUES (?, ?, ?, ?)",
            (w.hid, key, value, gdb.iso(T0)),
        )


async def test_per_order_cap_from_the_approver_refuses_a_bigger_order(w):
    _force(w, "per_order_cap_paise", 30000)  # Rs 300; atta + milk is Rs 345
    await w.gate.search_products(w.parent, "atta")
    await w.gate.search_products(w.parent, "milk")
    with pytest.raises(GateError) as err:
        await w.gate.prepare_order(w.parent, [item(ATTA), item(MILK)])
    assert (err.value.code, err.value.reason) == ("over_cap", "per_order")


async def test_per_day_cap_counts_todays_orders_and_lowers_the_ceiling(w):
    _force(w, "daily_cap_paise", 40000)  # Rs 400 a day
    await w.gate.search_products(w.parent, "atta")
    await w.gate.search_products(w.parent, "milk")
    out = await w.gate.prepare_order(w.parent, [item(ATTA), item(MILK)])  # Rs 345
    row = gdb.get_mandate(w.db.conn(), out["mandate_id"])
    assert (row["total_paise"], row["max_total_paise"]) == (34500, 37500)
    with w.db.tx() as conn:  # pretend it was paid today
        conn.execute("UPDATE mandates SET state = ? WHERE id = ?", ("PAID", out["mandate_id"]))
    with pytest.raises(GateError) as err:
        await w.gate.prepare_order(w.parent, [item(ATTA), item(MILK)])
    assert (err.value.code, err.value.reason) == ("over_cap", "per_day")
    # Tomorrow the day starts again.
    w.now[0] = T0 + timedelta(days=1)
    await w.gate.search_products(w.parent, "atta")
    await w.gate.search_products(w.parent, "milk")
    assert (await w.gate.prepare_order(w.parent, [item(ATTA), item(MILK)]))["mandate_id"]


async def test_a_cap_lowered_after_the_card_stops_the_order_at_approval(w):
    await w.gate.search_products(w.parent, "atta")
    await w.gate.search_products(w.parent, "milk")
    out = await w.gate.prepare_order(w.parent, [item(ATTA), item(MILK)])
    mid = out["mandate_id"]
    assert (await w.actions.act(PARENT, "c1", Action.CONFIRM.value, mid))["ok"]
    _force(w, "per_order_cap_paise", 30000)
    res = await w.actions.act(KID, "a1", Action.APPROVE.value, mid)
    assert not res["ok"]
    assert gdb.get_mandate(w.db.conn(), mid)["state"] == State.BLOCKED.value


async def test_reminder_uses_the_households_own_delay(w):
    await w.gate.search_products(w.parent, "atta")
    await w.gate.search_products(w.parent, "milk")
    out = await w.gate.prepare_order(w.parent, [item(ATTA), item(MILK)])
    await w.actions.act(PARENT, "c1", Action.CONFIRM.value, out["mandate_id"])
    assert (await _set(w, "approver_reminder_minutes", 30))["ok"]
    w.now[0] = T0 + timedelta(minutes=11)  # past the policy's 10, before the household's 30
    assert w.actions.sweep_reminders() == []
    w.now[0] = T0 + timedelta(minutes=31)
    assert w.actions.sweep_reminders() == [out["mandate_id"]]


# ----- daily lists ----------------------------------------------------------------------


async def _asker_routine(w, hour: int = 8) -> None:
    caller = w.parent
    product = (await w.gate.search_products(caller, "milk"))["products"][0]
    prop = w.actions.save_daily_list(
        PARENT, [{"sku_id": product["sku_id"], "spin_id": product["spin_id"], "qty": 2}]
    )
    assert prop["ok"], prop
    assert (await tap(w, PARENT, Action.DAILY_SAVE, prop["prompt_id"]))["code"] == "daily_saved"
    if hour != 8:
        with w.db.tx() as conn:
            conn.execute("UPDATE daily_routines SET hour_ist = ?", (hour,))


async def test_save_daily_list_refuses_ids_not_from_a_search(w):
    res = w.actions.save_daily_list(PARENT, [{"sku_id": "x", "spin_id": "y", "qty": 1}])
    assert res == {"ok": False, "code": "item_not_from_search"}
    assert w.actions.save_daily_list(KID, [{"sku_id": "x", "spin_id": "y"}])["ok"] is False


async def test_sweep_sends_a_routine_later_in_its_window_once(w):
    await _asker_routine(w, hour=8)
    w.now[0] = T0  # 09:30 IST: the gate missed 08:xx, still inside the 3 h window
    assert w.actions.nudge.sweep() == [w.asker_id]
    assert w.actions.nudge.sweep() == []  # once a day
    w.now[0] = T0 + timedelta(days=1, hours=3)  # 12:30 IST next day: past the window
    assert w.actions.nudge.sweep() == []


async def test_approver_sees_every_askers_list_and_pauses_one(w):
    await _asker_routine(w)
    assert w.actions.ask(KID, "daily")["code"] == "asked"
    pick = _last(w.db, "routines_pick")
    assert pick["member_id"] == w.approver_id
    assert pick["payload"]["askers"][0]["label"] == "Amma"
    assert pick["payload"]["askers"][0]["cadence"] == "daily"
    res = await tap(w, KID, Action.ROUTINE_ASKER, pick["payload"]["prompt_id"], 0)
    assert res["ok"]
    menu = _last(w.db, "daily_menu")
    assert menu["member_id"] == w.approver_id and menu["payload"]["label"] == "Amma"
    await tap(w, KID, Action.DAILY_SCHEDULE, menu["payload"]["prompt_id"])
    cadence = _last(w.db, "daily_pick_cadence")
    assert cadence["member_id"] == w.approver_id
    res = await tap(w, KID, Action.DAILY_SET_CADENCE, cadence["payload"]["prompt_id"], 2)
    assert res["code"] == "daily_updated"
    routine = gdb.get_daily_routine(w.db.conn(), w.asker_id)
    assert routine["cadence"] == "off"
    told = _last(w.db, "daily_changed_by")
    assert told["member_id"] == w.asker_id and told["payload"]["approver_label"] == "Approver"
    _render_all(w.db)


async def test_approver_changes_an_askers_time_and_clears_it(w):
    await _asker_routine(w)
    w.actions.ask(KID, "daily")
    pick = _last(w.db, "routines_pick")["payload"]
    await tap(w, KID, Action.ROUTINE_ASKER, pick["prompt_id"], 0)
    menu = _last(w.db, "daily_menu")["payload"]
    await tap(w, KID, Action.DAILY_TIME, menu["prompt_id"])
    when = _last(w.db, "daily_pick_time")["payload"]
    assert (await tap(w, KID, Action.DAILY_SET_TIME, when["prompt_id"], 2))["ok"]
    assert gdb.get_daily_routine(w.db.conn(), w.asker_id)["hour_ist"] == 18
    w.actions.ask(KID, "daily")
    pick = _last(w.db, "routines_pick")["payload"]
    await tap(w, KID, Action.ROUTINE_ASKER, pick["prompt_id"], 0)
    menu = _last(w.db, "daily_menu")["payload"]
    assert (await tap(w, KID, Action.DAILY_CLEAR, menu["prompt_id"]))["code"] == "daily_cleared"
    assert gdb.get_daily_routine(w.db.conn(), w.asker_id) is None
    assert _last(w.db, "daily_cleared_by")["member_id"] == w.asker_id
    _render_all(w.db)


async def test_approver_menu_with_no_list_says_so(w):
    w.actions.ask(KID, "settings")
    menu = _last(w.db, "settings_menu")["payload"]
    await tap(w, KID, Action.SETTING_PICK, menu["prompt_id"], menu["keys"].index("routines"))
    pick = _last(w.db, "routines_pick")["payload"]
    await tap(w, KID, Action.ROUTINE_ASKER, pick["prompt_id"], 0)
    assert _last(w.db, "routine_none_for")["payload"] == {"label": "Amma"}
    _render_all(w.db)


async def test_a_prompt_for_an_asker_of_another_household_is_refused(w, tmp_path):
    await _asker_routine(w)
    with w.db.tx() as conn:
        other_hid, other_asker, _ = make_household(
            conn, asker="919800000011", approver="919800000012", account="acct2"
        )
        pid = gdb.create_prompt(conn, w.approver_id, PromptKind.DAILY_MENU, {"for": other_asker})
    res = await tap(w, KID, Action.DAILY_CLEAR, pid)
    assert res["code"] == "not_current"


# ----- databases made before 2 Dec --------------------------------------------------------

OLD_KINDS = (
    "lang voice join choice add remove forget agent arrival problem_item problem_reason "
    "problem_send problem_noted nudge"
).split()


def _old_schema() -> str:
    """SCHEMA as it was before the 2 Dec commit: no new columns, old prompt kinds."""
    old = gdb.SCHEMA
    for gone in (
        "    store_account TEXT,\n    preferred_approver_id TEXT REFERENCES members(member_id),\n",
        "    approver_id TEXT REFERENCES members(member_id),\n",
        "  OR NEW.store_account IS NOT OLD.store_account\n",
        "  OR NEW.approver_id IS NOT OLD.approver_id\n",
    ):
        assert gone in old
        old = old.replace(gone, "")
    old = old.replace(gdb._kind_list(), ", ".join(f"'{k}'" for k in OLD_KINDS))
    return old


async def test_an_old_database_is_migrated_and_daily_lists_work(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(_old_schema())
    conn.execute(
        "INSERT INTO households (id, store_account, address_id, address_text, created_at) "
        "VALUES ('h1', 'acct1', 'addr_home', 'home', '2026-11-30T00:00:00.000000Z')"
    )
    for mid, role, label, number in (("a1", "parent", "Amma", PARENT), ("k1", "kid", "K", KID)):
        conn.execute(
            "INSERT INTO members (member_id, household_id, role, label, number, lang, voice, "
            "status, created_at, joined_at) VALUES (?, 'h1', ?, ?, ?, 'en', 0, 'active', "
            "'2026-11-30T00:00:00.000000Z', '2026-11-30T00:00:00.000000Z')",
            (mid, role, label, number),
        )
    conn.execute(
        "INSERT INTO prompts VALUES ('p1', 'a1', 'lang', '{}', '2026-11-30T00:00:00.000000Z', "
        "'2026-12-30T00:00:00.000000Z', NULL)"
    )
    conn.commit()
    with pytest.raises(sqlite3.IntegrityError):  # what broke daily lists on old databases
        conn.execute("INSERT INTO prompts VALUES ('p2', 'a1', 'daily_menu', '{}', 'x', 'y', NULL)")
    conn.close()

    db = gdb.Database(path)
    try:
        c = db.conn()
        assert c.execute("SELECT COUNT(*) FROM prompts").fetchone()[0] == 1  # rows kept
        have = {r[1] for r in c.execute("PRAGMA table_info(members)")}
        assert {"store_account", "preferred_approver_id"} <= have
        assert "approver_id" in {r[1] for r in c.execute("PRAGMA table_info(mandates)")}
        trigger = c.execute("SELECT sql FROM sqlite_master WHERE name = 'member_fixed'")
        assert "store_account" in trigger.fetchone()[0]
        assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
        with db.tx() as tx:  # every current kind is allowed now
            for n, kind in enumerate(PromptKind):
                tx.execute(
                    "INSERT INTO prompts VALUES (?, 'a1', ?, '{}', 'x', 'y', NULL)",
                    (f"new{n}", kind.value),
                )
        with pytest.raises(sqlite3.IntegrityError):  # and the fixed columns stay fixed
            with db.tx() as tx:
                tx.execute("UPDATE members SET store_account = 'x' WHERE member_id = 'a1'")
    finally:
        db.close()
    gdb.Database(path).close()  # a second start changes nothing and does not fail


def test_a_new_database_needs_no_migration(tmp_path):
    db = gdb.Database(tmp_path / "new.db")
    fresh = {
        r[0]: r[1]
        for r in db.conn().execute("SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL")
    }
    db.close()
    db = gdb.Database(tmp_path / "new.db")
    again = {
        r[0]: r[1]
        for r in db.conn().execute("SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL")
    }
    db.close()
    assert fresh == again
