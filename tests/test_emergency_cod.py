"""Tests for opt-in Emergency Cash on Delivery (Phase 4)."""

from datetime import UTC, datetime, timedelta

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
APP_NUM = "910000000010"


def _policy(cod_cap: int = 30000) -> Policy:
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


async def test_emergency_cod_disabled_by_default(tmp_path):
    STORE.reset()
    now = [datetime(2026, 12, 2, 10, 0, tzinfo=UTC)]
    db = gdb.Database(tmp_path / "ordr.db")
    try:
        create_household_with_members(
            db,
            address_id="addr_home",
            address_text="12, 3rd Cross, Jayanagar 4th Block, Bengaluru 560011",
            approver=MemberSpec("Joel", APP_NUM, "en", False),
            askers=[MemberSpec("Amma", ASKER_NUM, "en", False)],
            now=now[0],
        )
        gate = Gate(db, StoreClient(mcp), _policy(cod_cap=0), TOKEN, clock=lambda: now[0])
        actions = Actions(gate, SimulatedUpi(STORE), SERVER_KEY)
        caller = gate.authenticate(TOKEN, ASKER_NUM)
        item = (await gate.search_products(caller, "milk"))["products"][0]
        mid = (
            await gate.prepare_order(
                caller,
                [
                    {
                        "sku_id": item["sku_id"],
                        "spin_id": item["spin_id"],
                        "qty": 2,
                        "heard_as": "milk",
                    }
                ],
            )
        )["mandate_id"]
        assert (await actions.act(ASKER_NUM, "c1", Action.CONFIRM.value, mid))["ok"]
        now[0] += timedelta(minutes=20)
        assert actions.sweep_emergency_cod() == []
        res = await actions.act(ASKER_NUM, "cod1", Action.EMERGENCY_COD.value, mid)
        assert not res["ok"]
    finally:
        db.close()


async def test_emergency_cod_happy_path_and_approver_alert(tmp_path):
    STORE.reset()
    now = [datetime(2026, 12, 2, 10, 0, tzinfo=UTC)]
    db = gdb.Database(tmp_path / "ordr.db")
    try:
        create_household_with_members(
            db,
            address_id="addr_home",
            address_text="12, 3rd Cross, Jayanagar 4th Block, Bengaluru 560011",
            approver=MemberSpec("Joel", APP_NUM, "en", False),
            askers=[MemberSpec("Amma", ASKER_NUM, "en", False)],
            now=now[0],
        )
        gate = Gate(db, StoreClient(mcp), _policy(cod_cap=30000), TOKEN, clock=lambda: now[0])
        actions = Actions(gate, SimulatedUpi(STORE), SERVER_KEY)
        caller = gate.authenticate(TOKEN, ASKER_NUM)
        item = (await gate.search_products(caller, "milk"))["products"][0]
        mid = (
            await gate.prepare_order(
                caller,
                [
                    {
                        "sku_id": item["sku_id"],
                        "spin_id": item["spin_id"],
                        "qty": 2,
                        "heard_as": "milk",
                    }
                ],
            )
        )["mandate_id"]
        assert (await actions.act(ASKER_NUM, "c1", Action.CONFIRM.value, mid))["ok"]
        # Cash on delivery unlocks only after Urgent (PRD v1.5 s. 9E, 2 Dec)
        assert (await actions.act(ASKER_NUM, "u1", Action.URGENT.value, mid))["ok"]

        # Too early: refused
        assert actions.sweep_emergency_cod() == []
        assert not (await actions.act(ASKER_NUM, "cod-early", Action.EMERGENCY_COD.value, mid))[
            "ok"
        ]

        # After timeout: offered and succeeds
        now[0] += timedelta(minutes=16)
        assert actions.sweep_emergency_cod() == [mid]
        res = await actions.act(ASKER_NUM, "cod-ok", Action.EMERGENCY_COD.value, mid)
        assert res["ok"] and res["code"] == "paid_cod"
        row = gdb.get_mandate(db.conn(), mid)
        assert row["state"] == State.PAID.value

        # Approver was alerted
        alerts = (
            db.conn()
            .execute("SELECT kind FROM outbox WHERE kind = 'approver_cod_alert'")
            .fetchall()
        )
        assert len(alerts) == 1
    finally:
        db.close()
