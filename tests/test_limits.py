"""The approver's own limits, a backup approver added from chat, and when emergency cash on
delivery unlocks (PRD v1.5 s. 9E, 2 Dec)."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from ordr.config import Policy
from ordr.contracts import Action, Role, State
from ordr.gate import db as gdb
from ordr.gate.actions import Actions, _parse_limit
from ordr.gate.service import Gate, GateError
from ordr.gate.store_client import StoreClient
from ordr.gate.upi import SimulatedUpi
from ordr.setup import MemberSpec, create_household_with_members
from ordr.store.server import STORE, mcp

TOKEN = "t" * 32
SERVER_KEY = "k" * 32
ASKER = "910000000001"
APPROVER = "910000000010"
BACKUP = "910000000011"
THIRD = "910000000012"


def _policy(cod_cap: int = 0) -> Policy:
    return Policy(
        auto_approve=False,
        per_order_cap_paise=150000,
        monthly_cap_paise=600000,
        surge_ceiling_paise=3000,
        duplicate_window_minutes=120,
        mandate_ttl_minutes=60,
        search_result_ttl_minutes=15,
        backup_approver_after_minutes=None,
        approver_reminder_minutes=10,
        allowed_payment=["UPI"],
        emergency_cod_cap_paise=cod_cap,
        emergency_cod_after_minutes=15,
        emergency_cod_daily_limit=1,
    )


@pytest.fixture
def world(tmp_path):
    STORE.reset()
    now = [datetime(2026, 12, 2, 10, 0, tzinfo=UTC)]
    db = gdb.Database(tmp_path / "ordr.db")
    create_household_with_members(
        db,
        address_id="addr_home",
        address_text="12, 3rd Cross, Jayanagar 4th Block, Bengaluru 560011",
        approver=MemberSpec("Joel", APPROVER, "en", False),
        askers=[MemberSpec("Amma", ASKER, "en", False)],
        now=now[0],
    )
    gate = Gate(db, StoreClient(mcp), _policy(), TOKEN, clock=lambda: now[0])
    actions = Actions(gate, SimulatedUpi(STORE), SERVER_KEY)
    yield db, gate, actions, now
    db.close()


def _last(db, kind):
    row = (
        db.conn()
        .execute("SELECT payload_json FROM outbox WHERE kind = ? ORDER BY id DESC LIMIT 1", (kind,))
        .fetchone()
    )
    return None if row is None else json.loads(row["payload_json"])


def _hid(db):
    return db.conn().execute("SELECT id FROM households").fetchone()["id"]


async def _confirmed_order(gate, actions):
    caller = gate.authenticate(TOKEN, ASKER)
    item = (await gate.search_products(caller, "milk"))["products"][0]
    line = {"sku_id": item["sku_id"], "spin_id": item["spin_id"], "qty": 2, "heard_as": "milk"}
    mid = (await gate.prepare_order(caller, [line]))["mandate_id"]
    assert (await actions.act(ASKER, "c-" + mid, Action.CONFIRM.value, mid))["ok"]
    return mid


async def _set(db, actions, text, msg):
    actions.command(APPROVER, text=text)
    prompt = _last(db, "limits_confirm")
    return await actions.act(APPROVER, msg, Action.LIMITS_SAVE.value, prompt["prompt_id"])


# ----- parsing ---------------------------------------------------------------------------------


def test_limit_words_are_read_by_code():
    assert _parse_limit("order cap 2000") == ("per_order", 2000)
    assert _parse_limit("month cap rs 8,000") == ("monthly", 8000)
    assert _parse_limit("cash cap ₹300") == ("cod", 300)
    assert _parse_limit("cash off") == ("cod", 0)
    assert _parse_limit("order off") is None
    assert _parse_limit("approve the order") is None


# ----- limits ----------------------------------------------------------------------------------


def test_limits_shows_policy_defaults(world):
    db, _, actions, _ = world
    assert actions.command(APPROVER, text="limits")["code"] == "asked"
    shown = _last(db, "limits_show")
    assert (shown["order_cap"], shown["month_cap"], shown["cod_cap"]) == (150000, 600000, 0)


async def test_typed_limit_changes_nothing_until_save(world):
    db, gate, actions, _ = world
    actions.command(APPROVER, text="order cap 2000")
    assert gdb.get_limits(db.conn(), _hid(db)) is None  # words only propose
    prompt = _last(db, "limits_confirm")
    assert prompt["order_cap"] == 200000
    res = await actions.act(APPROVER, "s1", Action.LIMITS_SAVE.value, prompt["prompt_id"])
    assert res["ok"]
    assert gate.limits(db.conn(), _hid(db)).per_order == 200000
    audit = "SELECT 1 FROM audit_log WHERE event = 'limits_changed'"
    assert db.conn().execute(audit).fetchone() is not None


async def test_cancel_keeps_old_limits(world):
    db, gate, actions, _ = world
    actions.command(APPROVER, text="cash cap 300")
    prompt = _last(db, "limits_confirm")
    await actions.act(APPROVER, "x1", Action.LIMITS_CANCEL.value, prompt["prompt_id"])
    assert gate.limits(db.conn(), _hid(db)).cod == 0


async def test_only_the_approver_can_save(world):
    db, _, actions, _ = world
    actions.command(APPROVER, text="order cap 2000")
    prompt = _last(db, "limits_confirm")
    res = await actions.act(ASKER, "s2", Action.LIMITS_SAVE.value, prompt["prompt_id"])
    assert not res["ok"]
    assert gdb.get_limits(db.conn(), _hid(db)) is None


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("order cap 50", "range"),
        ("cash cap 5000", "range"),
        ("month cap 1000", "month_below_order"),
        ("cash cap 1000", None),  # within range, below the order cap: fine
    ],
)
def test_bad_limits_are_refused(world, text, problem):
    db, _, actions, _ = world
    actions.command(APPROVER, text=text)
    bad = _last(db, "limits_bad")
    if problem is None:
        assert bad is None and _last(db, "limits_confirm") is not None
    else:
        assert bad["problem"] == problem and _last(db, "limits_confirm") is None


async def test_new_order_cap_is_used_for_new_orders(world):
    db, gate, actions, _ = world
    assert (await _set(db, actions, "order cap 100", "s3"))["ok"]
    caller = gate.authenticate(TOKEN, ASKER)
    item = (await gate.search_products(caller, "milk"))["products"][0]
    line = {"sku_id": item["sku_id"], "spin_id": item["spin_id"], "qty": 5, "heard_as": "milk"}
    with pytest.raises(GateError, match="over_cap"):
        await gate.prepare_order(caller, [line])


# ----- backup approver from chat ------------------------------------------------------------


def test_add_backup_from_chat(world):
    db, _, actions, _ = world
    assert actions.command(APPROVER, text="add backup")["code"] == "asked"
    assert _last(db, "backup_ask_contact") is not None
    assert actions.command(APPROVER, contact=BACKUP)["code"] == "add_ask_label"
    assert actions.command(APPROVER, text="Priya")["code"] == "invited"
    member = gdb.member_for_number(db.conn(), BACKUP, invited=True)
    assert member["role"] == Role.KID.value and member["status"] == "invited"
    assert member["store_account"].endswith("-backup")
    assert _last(db, "backup_invited")["label"] == "Priya"


def test_a_third_approver_is_refused(world):
    db, _, actions, _ = world
    actions.command(APPROVER, text="add backup")
    actions.command(APPROVER, contact=BACKUP)
    actions.command(APPROVER, text="Priya")
    actions.command(APPROVER, text="add backup")
    assert _last(db, "backup_full") is not None


def test_plain_add_still_invites_an_asker(world):
    db, _, actions, _ = world
    actions.command(APPROVER, text="add")
    actions.command(APPROVER, contact=THIRD)
    actions.command(APPROVER, text="Appa")
    member = gdb.member_for_number(db.conn(), THIRD, invited=True)
    assert member["role"] == Role.PARENT.value


def test_text_after_add_backup_without_contact_is_not_a_label(world):
    db, _, actions, _ = world
    actions.command(APPROVER, text="add backup")
    assert actions.command(APPROVER, text="Priya")["code"] != "invited"


# ----- when cash on delivery unlocks ---------------------------------------------------------


async def test_cod_needs_urgent_with_one_approver(world):
    db, _, actions, now = world
    assert (await _set(db, actions, "cash cap 300", "s4"))["ok"]
    mid = await _confirmed_order(actions.gate, actions)
    now[0] += timedelta(minutes=20)
    assert actions.sweep_emergency_cod() == []  # no Urgent: never offered
    assert not (await actions.act(ASKER, "cod1", Action.EMERGENCY_COD.value, mid))["ok"]
    assert (await actions.act(ASKER, "u1", Action.URGENT.value, mid))["ok"]
    assert actions.sweep_emergency_cod() == [mid]
    res = await actions.act(ASKER, "cod2", Action.EMERGENCY_COD.value, mid)
    assert res["ok"] and gdb.get_mandate(db.conn(), mid)["state"] == State.PAID.value


async def test_cod_off_when_approver_cap_is_zero(world):
    db, _, actions, now = world
    mid = await _confirmed_order(actions.gate, actions)
    await actions.act(ASKER, "u2", Action.URGENT.value, mid)
    now[0] += timedelta(minutes=20)
    assert actions.sweep_emergency_cod() == []


async def test_with_a_backup_urgent_alone_does_not_unlock_cod(world):
    db, _, actions, now = world
    with db.tx() as conn:
        gdb.add_member(
            conn,
            household_id=_hid(db),
            role=Role.KID,
            label="Priya",
            number=BACKUP,
            lang="en",
            voice=False,
            store_account="demo-backup",
        )
    assert (await _set(db, actions, "cash cap 300", "s5"))["ok"]
    mid = await _confirmed_order(actions.gate, actions)
    await actions.act(ASKER, "u3", Action.URGENT.value, mid)
    now[0] += timedelta(minutes=20)
    assert actions.sweep_emergency_cod() == []  # the backup has not had it yet
    assert not (await actions.act(ASKER, "cod3", Action.EMERGENCY_COD.value, mid))["ok"]


def test_a_database_from_before_gets_the_new_columns(tmp_path):
    import sqlite3

    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript(
        "CREATE TABLE members (member_id TEXT PRIMARY KEY, household_id TEXT, role TEXT);"
        "CREATE TABLE mandates (id TEXT PRIMARY KEY, household_id TEXT);"
    )
    old.close()
    conn = sqlite3.connect(path)
    from ordr.gate.db import _add_new_columns

    _add_new_columns(conn)
    members = {row[1] for row in conn.execute("PRAGMA table_info(members)")}
    mandates = {row[1] for row in conn.execute("PRAGMA table_info(mandates)")}
    assert {"store_account", "preferred_approver_id"} <= members
    assert "approver_id" in mandates
    conn.close()


async def test_an_invited_backup_can_be_withdrawn_from_remove(world):
    db, _, actions, _ = world
    actions.command(APPROVER, text="add backup")
    actions.command(APPROVER, contact=BACKUP)
    actions.command(APPROVER, text="Priya")
    assert actions.command(APPROVER, text="remove")["code"] == "asked"
    prompt = _last(db, "remove_choose")
    assert prompt["labels"] == ["Amma", "Priya"]
    out = await actions.act(APPROVER, "r1", Action.REMOVE_MEMBER.value, prompt["prompt_id"], 1)
    assert out["code"] == "removed"
    assert gdb.member_for_number(db.conn(), BACKUP, invited=True) is None
    actions.command(APPROVER, text="add backup")
    assert _last(db, "backup_full") is None  # the seat is free again
