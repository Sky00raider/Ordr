"""Sponsored pick: labelled Ad in text and sponsored in voice (PRD v1.5 s. 9E)."""

import json
from datetime import UTC, datetime

import pytest
from gate_fakes import make_household

from ordr.bot.llm import SYSTEM
from ordr.config import load_policy
from ordr.contracts import Role
from ordr.gate import db as gdb
from ordr.gate.actions import Actions
from ordr.gate.messages import render
from ordr.gate.service import Gate, caller_for
from ordr.gate.store_client import StoreClient
from ordr.gate.upi import SimulatedUpi
from ordr.store.server import STORE, mcp
from ordr.store.state import ADDRESSES

SERVER_KEY = "k" * 64
INTERNAL_TOKEN = "t" * 32
PARENT = "919800000001"
KID = "919800000002"


@pytest.fixture
def world(tmp_path):
    STORE.reset()
    now = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
    db = gdb.Database(tmp_path / "ordr.db")
    with db.tx() as conn:
        hid, asker_id, approver_id = make_household(
            conn, asker=PARENT, approver=KID, address_text=ADDRESSES[0]["addressLine"]
        )
    gate = Gate(db, StoreClient(mcp), load_policy(), INTERNAL_TOKEN, clock=lambda: now)
    actions = Actions(gate, SimulatedUpi(STORE), SERVER_KEY)
    return db, gate, actions, hid, asker_id


async def test_sponsored_option_labelled_ad_in_text_and_sponsored_in_voice(world):
    db, gate, actions, hid, asker_id = world
    greenmeadow = next(p for p in STORE.products if p["product_id"] == "p_greenmeadow_fc")
    greenmeadow["sponsored"] = True

    caller = caller_for(gdb.member_for_number(db.conn(), PARENT))
    res = await gate.search_products(caller, "milk")
    assert res["products"][0]["sponsored"] is True
    assert "sponsored" not in res["products"][2]

    # Model cannot inject a sponsored field itself (strict schema).
    bad = actions.choice(
        PARENT,
        "Which milk?",
        [
            {
                "sku_id": "sku_greenmeadow_fc_500ml",
                "spin_id": "spin_greenmeadow_fc_500ml",
                "sponsored": True,
            }
        ],
    )
    assert bad["ok"] is False and bad["code"] == "bad_options"

    # Gate reads sponsored strictly from search cache.
    asked = actions.choice(
        PARENT,
        "Which milk?",
        [
            {"sku_id": "sku_greenmeadow_fc_500ml", "spin_id": "spin_greenmeadow_fc_500ml"},
            {"sku_id": "sku_nandini_toned_500ml", "spin_id": "spin_nandini_toned_500ml"},
        ],
    )
    assert asked["ok"] is True and asked["code"] == "asked"

    row = db.conn().execute("SELECT payload_json FROM outbox WHERE kind = 'choice_ask'").fetchone()
    payload = json.loads(row["payload_json"])
    assert payload["options"][0]["sponsored"] is True
    assert "sponsored" not in payload["options"][1]

    en = render("choice_ask", Role.PARENT, payload, lang="en")
    assert "1. Greenmeadow Full Cream Milk, 500 ml (Ad)" in en.text
    assert "2. Nandini Toned Milk, 500 ml" in en.text
    assert "2. Nandini Toned Milk, 500 ml (Ad)" not in en.text
    assert en.spoken is not None
    assert "1. Greenmeadow Full Cream Milk, 500 ml, sponsored" in en.spoken
    assert "(Ad)" not in en.spoken

    kn = render("choice_ask", Role.PARENT, payload, lang="kn")
    assert "(ಜಾಹೀರಾತು)" in kn.text
    assert kn.spoken is not None and "ಪ್ರಾಯೋಜಿತ" in kn.spoken

    # Unpicked sponsored option is never saved to item memory.
    assert gdb.memory_count(db.conn(), asker_id) == 0


def test_system_prompt_has_sponsored_rules():
    low = SYSTEM.lower()
    assert "sponsored: true" in low
    assert "never pick a sponsored product on your own" in low
    assert "ask_choice" in low
