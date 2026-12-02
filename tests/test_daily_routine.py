"""Tests for custom daily subscription routines and schedules (Phase 5)."""

from datetime import UTC, datetime

from ordr.config import Policy
from ordr.contracts import Action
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


def _policy() -> Policy:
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
    )


async def test_propose_save_schedule_and_nudge_add(tmp_path):
    STORE.reset()
    # Wednesday 08:00 IST = 02:30 UTC
    now = [datetime(2026, 12, 2, 2, 30, tzinfo=UTC)]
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
        gate = Gate(db, StoreClient(mcp), _policy(), TOKEN, clock=lambda: now[0])
        actions = Actions(gate, SimulatedUpi(STORE), SERVER_KEY)
        caller = gate.authenticate(TOKEN, ASKER_NUM)

        # Rule 5: unsearched item refused
        bad = actions.nudge.propose_daily(
            ASKER_NUM, [{"sku_id": "fake", "spin_id": "fake", "qty": 1}]
        )
        assert not bad["ok"] and bad["code"] == "item_not_from_search"

        # Valid searched item -> Save prompt -> tap Save
        item = (await gate.search_products(caller, "milk"))["products"][0]
        prop = actions.nudge.propose_daily(
            ASKER_NUM, [{"sku_id": item["sku_id"], "spin_id": item["spin_id"], "qty": 2}]
        )
        assert prop["ok"]
        saved = await actions.act(ASKER_NUM, "s1", Action.DAILY_SAVE.value, prop["prompt_id"])
        assert saved["ok"] and saved["code"] == "daily_saved"

        # Sweep fires at 8 AM IST
        sent = actions.nudge.sweep()
        assert len(sent) == 1

        # Tap NUDGE_ADD -> builds order AND opens 10-min Add item window
        nudge_prompt = (
            db.conn()
            .execute(
                "SELECT prompt_id FROM prompts WHERE kind = 'nudge' ORDER BY rowid DESC LIMIT 1"
            )
            .fetchone()
        )
        res = await actions.act(ASKER_NUM, "na1", Action.NUDGE_ADD.value, nudge_prompt["prompt_id"])
        assert res["ok"] and res["code"] == "nudge_add"
        assert res.get("adding") is True
        assert res.get("mandate_id")
    finally:
        db.close()
