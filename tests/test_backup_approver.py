"""Tests for multiple/backup approvers and per-approver Demo Mart carts (Phase 3)."""

import json
from datetime import UTC, datetime

from ordr.config import Policy
from ordr.contracts import Action, State
from ordr.gate import db as gdb
from ordr.gate.actions import Actions
from ordr.gate.service import Gate
from ordr.gate.store_client import StoreClient
from ordr.gate.upi import SimulatedUpi
from ordr.setup import MemberSpec, create_household_with_members
from ordr.store.server import STORE, mcp

TOKEN = "t" * 32
SERVER_KEY = "k" * 32
ASKER_NUM = "910000000001"
APP1_NUM = "910000000010"
APP2_NUM = "910000000020"


def _policy() -> Policy:
    return Policy(
        auto_approve=False,
        per_order_cap_paise=150000,
        monthly_cap_paise=600000,
        surge_ceiling_paise=3000,
        duplicate_window_minutes=120,
        mandate_ttl_minutes=60,
        search_result_ttl_minutes=15,
        backup_approver_after_minutes=5,
        approver_reminder_minutes=10,
        allowed_payment=["UPI"],
    )


async def test_backup_approver_shifts_cart_between_demo_mart_accounts(tmp_path):
    STORE.reset()
    now = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
    db = gdb.Database(tmp_path / "ordr.db")
    try:
        create_household_with_members(
            db,
            address_id="addr_home",
            address_text="12, 3rd Cross, Jayanagar 4th Block, Bengaluru 560011",
            approver=MemberSpec("Primary", APP1_NUM, "en", False),
            backup_approver=MemberSpec("Backup", APP2_NUM, "en", False),
            backup_store_account="demo-instamart-backup",
            askers=[MemberSpec("Amma", ASKER_NUM, "en", False)],
            now=now,
        )
        store = StoreClient(mcp)
        gate = Gate(db, store, _policy(), TOKEN, clock=lambda: now)
        actions = Actions(gate, SimulatedUpi(STORE), SERVER_KEY)

        caller = gate.authenticate(TOKEN, ASKER_NUM)
        found = await gate.search_products(caller, "milk")
        item = found["products"][0]
        res = await gate.prepare_order(
            caller,
            [{"sku_id": item["sku_id"], "spin_id": item["spin_id"], "qty": 2, "heard_as": "milk"}],
        )
        m1 = res["mandate_id"]
        assert STORE.carts["demo-instamart-account"]
        assert not STORE.carts.get("demo-instamart-backup")

        # Asker confirms -> goes to Approver 1
        assert (await actions.act(ASKER_NUM, "c1", Action.CONFIRM.value, m1))["ok"]
        # Approver 2 cannot approve Approver 1's card
        assert not (await actions.act(APP2_NUM, "a2-wrong", Action.APPROVE.value, m1))["ok"]

        # Asker switches to backup approver -> Cart 1 clears, Cart 2 fills!
        switched = await actions.act(ASKER_NUM, "sw1", Action.SWITCH_APPROVER.value, m1)
        assert switched["ok"] and switched["code"] == "switched"
        assert STORE.carts["demo-instamart-account"] == {}
        assert len(STORE.carts["demo-instamart-backup"]) == 1

        # Approver 1's old card no longer works
        assert not (await actions.act(APP1_NUM, "a1-old", Action.APPROVE.value, m1))["ok"]

        # Find Mandate 2 and let Approver 2 approve it
        m2 = (
            db.conn()
            .execute("SELECT id, state, store_account FROM mandates WHERE id != ?", (m1,))
            .fetchone()
        )
        assert m2["state"] == State.PARENT_CONFIRMED.value
        assert m2["store_account"] == "demo-instamart-backup"
        approved = await actions.act(APP2_NUM, "a2-ok", Action.APPROVE.value, m2["id"])
        assert approved["ok"] and approved["code"] == "placed"
    finally:
        db.close()


async def test_preferred_approver_selection(tmp_path):
    STORE.reset()
    now = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
    db = gdb.Database(tmp_path / "ordr.db")
    try:
        create_household_with_members(
            db,
            address_id="addr_home",
            address_text="12, 3rd Cross, Jayanagar 4th Block, Bengaluru 560011",
            approver=MemberSpec("Primary", APP1_NUM, "en", False),
            backup_approver=MemberSpec("Backup", APP2_NUM, "en", False),
            backup_store_account="demo-instamart-backup",
            askers=[MemberSpec("Amma", ASKER_NUM, "en", False)],
            now=now,
        )
        gate = Gate(db, StoreClient(mcp), _policy(), TOKEN, clock=lambda: now)
        actions = Actions(gate, SimulatedUpi(STORE), SERVER_KEY)

        assert actions.ask(ASKER_NUM, "approver")["ok"]
        prompt = (
            db.conn()
            .execute(
                "SELECT prompt_id FROM prompts WHERE kind = 'approver' ORDER BY rowid DESC LIMIT 1"
            )
            .fetchone()
        )
        picked = await actions.act(
            ASKER_NUM, "pa1", Action.PICK_APPROVER.value, prompt["prompt_id"], option=1
        )
        assert picked["ok"] and picked["code"] == "approver_set"

        # New order now targets Backup's store account directly
        caller = gate.authenticate(TOKEN, ASKER_NUM)
        found = await gate.search_products(caller, "milk")
        item = found["products"][0]
        res = await gate.prepare_order(
            caller,
            [{"sku_id": item["sku_id"], "spin_id": item["spin_id"], "qty": 2, "heard_as": "milk"}],
        )
        row = gdb.get_mandate(db.conn(), res["mandate_id"])
        assert row["store_account"] == "demo-instamart-backup"
        assert STORE.carts["demo-instamart-backup"]
        assert STORE.carts["demo-instamart-account"] == {}
    finally:
        db.close()


# ----- the primary approver removes the backup (2 Dec) ----------------------------------------


def _world(tmp_path, now):
    STORE.reset()
    db = gdb.Database(tmp_path / "ordr.db")
    create_household_with_members(
        db,
        address_id="addr_home",
        address_text="12, 3rd Cross, Jayanagar 4th Block, Bengaluru 560011",
        approver=MemberSpec("Primary", APP1_NUM, "en", False),
        backup_approver=MemberSpec("Backup", APP2_NUM, "en", False),
        backup_store_account="demo-instamart-backup",
        askers=[MemberSpec("Amma", ASKER_NUM, "en", False)],
        now=now,
    )
    gate = Gate(db, StoreClient(mcp), _policy(), TOKEN, clock=lambda: now)
    return db, gate, Actions(gate, SimulatedUpi(STORE), SERVER_KEY)


def _remove_prompt(db, number):
    member = gdb.member_for_number(db.conn(), number)
    rows = (
        db.conn()
        .execute(
            "SELECT payload_json FROM outbox WHERE kind = 'remove_choose' AND member_id = ? "
            "ORDER BY id",
            (member["member_id"],),
        )
        .fetchall()
    )
    payloads = [json.loads(r["payload_json"]) for r in rows]
    return payloads[-1]["prompt_id"], payloads[-1]["labels"]


def _status(db, number):
    row = (
        db.conn()
        .execute("SELECT status FROM members WHERE number = ? ORDER BY rowid DESC", (number,))
        .fetchone()
    )
    return None if row is None else row["status"]


async def test_the_primary_can_remove_the_backup_and_add_one_again(tmp_path):
    now = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
    db, _, actions = _world(tmp_path, now)
    try:
        assert actions.command(APP1_NUM, text="remove")["code"] == "asked"
        prompt_id, labels = _remove_prompt(db, APP1_NUM)
        assert labels == ["Amma", "Backup"]  # askers first, never the primary themself
        out = await actions.act(APP1_NUM, "r1", Action.REMOVE_MEMBER.value, prompt_id, option=1)
        assert out["code"] == "removed"
        assert _status(db, APP2_NUM) == "removed"
        assert _status(db, ASKER_NUM) == "active"
        assert actions.command(APP2_NUM, text="remove")["code"] == "not_found"  # no longer counts
        # The seat is free again: "add backup" asks for a contact, not "backup_full".
        assert actions.command(APP1_NUM, text="add backup")["code"] == "asked"
        kinds = [r["kind"] for r in db.conn().execute("SELECT kind FROM outbox ORDER BY id")]
        assert kinds[-1] == "backup_ask_contact"
    finally:
        db.close()


async def test_the_backup_never_sees_or_removes_the_primary(tmp_path):
    now = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
    db, _, actions = _world(tmp_path, now)
    try:
        assert actions.command(APP2_NUM, text="remove")["code"] == "asked"
        prompt_id, labels = _remove_prompt(db, APP2_NUM)
        assert labels == ["Amma"]
        out = await actions.act(APP2_NUM, "r1", Action.REMOVE_MEMBER.value, prompt_id, option=1)
        assert out["code"] == "not_found"  # out of range
        assert _status(db, APP1_NUM) == "active"
    finally:
        db.close()


async def test_a_stale_remove_list_cannot_remove_an_approver_who_became_primary(tmp_path):
    """The list is checked again at the tap: the primary left, so the old list's backup
    entry no longer counts for anyone."""
    now = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
    db, _, actions = _world(tmp_path, now)
    try:
        actions.command(APP1_NUM, text="remove")
        prompt_id, _ = _remove_prompt(db, APP1_NUM)
        with db.tx() as conn:  # the backup is the only approver now
            gdb.remove_member(conn, gdb.member_for_number(conn, APP1_NUM)["member_id"])
        out = await actions.act(APP1_NUM, "r1", Action.REMOVE_MEMBER.value, prompt_id, option=1)
        assert out["code"] == "not_found"
        assert _status(db, APP2_NUM) == "active"
    finally:
        db.close()


async def test_removing_the_backup_stops_the_order_waiting_on_their_card(tmp_path):
    now = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
    db, gate, actions = _world(tmp_path, now)
    try:
        caller = gate.authenticate(TOKEN, ASKER_NUM)
        item = (await gate.search_products(caller, "milk"))["products"][0]
        line = {"sku_id": item["sku_id"], "spin_id": item["spin_id"], "qty": 2, "heard_as": "milk"}
        m1 = (await gate.prepare_order(caller, [line]))["mandate_id"]
        assert (await actions.act(ASKER_NUM, "c1", Action.CONFIRM.value, m1))["ok"]
        assert (await actions.act(ASKER_NUM, "sw1", Action.SWITCH_APPROVER.value, m1))["ok"]
        m2 = db.conn().execute("SELECT id FROM mandates WHERE id != ?", (m1,)).fetchone()["id"]
        assert gdb.get_mandate(db.conn(), m2)["state"] == State.PARENT_CONFIRMED.value

        actions.command(APP1_NUM, text="remove")
        prompt_id, labels = _remove_prompt(db, APP1_NUM)
        option = labels.index("Backup")
        out = await actions.act(APP1_NUM, "r1", Action.REMOVE_MEMBER.value, prompt_id, option)
        assert out["code"] == "removed"
        assert gdb.get_mandate(db.conn(), m2)["state"] == State.ABORTED.value
        # The removed backup's old card does nothing.
        assert not (await actions.act(APP2_NUM, "a2", Action.APPROVE.value, m2))["ok"]
        asker = gdb.member_for_number(db.conn(), ASKER_NUM)["member_id"]
        told = db.conn().execute(
            "SELECT 1 FROM outbox WHERE member_id = ? AND kind = 'stopped'", (asker,)
        )
        assert told.fetchone() is not None
    finally:
        db.close()
