"""Tests for multiple/backup approvers and per-approver Demo Mart carts (Phase 3)."""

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
