"""Daily nudge from item memory (PRD v1.5 s. 9E, 11A smaller version)."""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from bot_fakes import FakeGate
from fastapi.testclient import TestClient
from gate_fakes import make_household

from ordr.bot.console import SIGNATURE_HEADER, Console, create_console_app, new_key, sign
from ordr.bot.phone import Phone
from ordr.bot.settings import BotSettings
from ordr.config import Settings, load_policy
from ordr.contracts import Action, Role, State
from ordr.gate import db as gdb
from ordr.gate.actions import Actions
from ordr.gate.app import create_app
from ordr.gate.service import Gate
from ordr.gate.store_client import StoreClient
from ordr.gate.upi import SimulatedUpi
from ordr.store.server import STORE, mcp
from ordr.store.state import ADDRESSES

SERVER_KEY = "k" * 64
INTERNAL_TOKEN = "t" * 32
PARENT = "919800000001"
KID = "919800000002"
OTHER_PARENT = "919800000003"


def _seed_memory(
    db: gdb.Database,
    hid: str,
    member_id: str,
    items: list[tuple[str, str, str, str, str, int]],
    now: datetime,
) -> None:
    """Insert item_memory rows directly: (phrase, sku_id, spin_id, name, pack, qty)."""
    with db.tx() as conn:
        for i, (phrase, sku_id, spin_id, name, pack, qty) in enumerate(items):
            conn.execute(
                "INSERT INTO item_memory (member_id, household_id, phrase, sku_id, spin_id, "
                "name, pack, qty, last_confirmed) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    member_id,
                    hid,
                    phrase,
                    sku_id,
                    spin_id,
                    name,
                    pack,
                    qty,
                    gdb.iso(now + timedelta(seconds=i)),
                ),
            )


@pytest.fixture
def world(tmp_path):
    STORE.reset()
    # 08:30 IST = 03:00 UTC
    now = [datetime(2026, 12, 2, 3, 0, tzinfo=UTC)]
    db = gdb.Database(tmp_path / "ordr.db")
    with db.tx() as conn:
        hid, asker_id, approver_id = make_household(
            conn, asker=PARENT, approver=KID, address_text=ADDRESSES[0]["addressLine"]
        )
        other_id = gdb.add_member(
            conn,
            household_id=hid,
            role=Role.PARENT,
            label="Cook",
            number=OTHER_PARENT,
            lang="en",
            voice=False,
            now=now[0],
        )
    store = StoreClient(mcp)
    gate = Gate(db, store, load_policy(), INTERNAL_TOKEN, clock=lambda: now[0])
    actions = Actions(gate, SimulatedUpi(STORE), SERVER_KEY)
    return SimpleNamespace(
        db=db,
        gate=gate,
        actions=actions,
        hid=hid,
        asker_id=asker_id,
        approver_id=approver_id,
        other_id=other_id,
        now=now,
    )


def _outbox(db: gdb.Database, kind: str | None = None) -> list[dict]:
    rows = db.conn().execute("SELECT * FROM outbox ORDER BY id").fetchall()
    out = [
        {
            "id": r["id"],
            "member_id": r["member_id"],
            "kind": r["kind"],
            "payload": json.loads(r["payload_json"]),
        }
        for r in rows
    ]
    return [r for r in out if kind is None or r["kind"] == kind]


def test_morning_sweep_nudges_once_in_window_and_skips_empty_memory(world):
    _seed_memory(
        world.db,
        world.hid,
        world.asker_id,
        [
            (
                "milk",
                "sku_nandini_toned_1l",
                "spin_nandini_toned_1l",
                "Nandini Toned Milk",
                "1 L",
                1,
            ),
            ("eggs", "sku_ff_eggs_12", "spin_ff_eggs_12", "Farm Fresh Eggs", "12 pcs", 1),
        ],
        world.now[0] - timedelta(days=1),
    )

    # Outside morning window (07:30 IST = 02:00 UTC): nobody nudged.
    world.now[0] = datetime(2026, 12, 2, 2, 0, tzinfo=UTC)
    assert world.actions.nudge.sweep() == []

    # Inside morning window (08:30 IST = 03:00 UTC): Amma nudged, Cook (no memory) skipped.
    world.now[0] = datetime(2026, 12, 2, 3, 0, tzinfo=UTC)
    assert world.actions.nudge.sweep() == [world.asker_id]
    asks = _outbox(world.db, "nudge_ask")
    assert len(asks) == 1
    assert asks[0]["member_id"] == world.asker_id
    assert set(asks[0]["payload"]["items"]) == {"Nandini Toned Milk", "Farm Fresh Eggs"}

    # Second sweep same morning: never nudged twice.
    assert world.actions.nudge.sweep() == []

    # Next morning (08:30 IST next day): nudged again.
    world.now[0] = datetime(2026, 12, 3, 3, 0, tzinfo=UTC)
    assert world.actions.nudge.sweep() == [world.asker_id]


async def test_nudge_not_today_orders_nothing_and_uses_prompt(world):
    _seed_memory(
        world.db,
        world.hid,
        world.asker_id,
        [("milk", "sku_nandini_toned_1l", "spin_nandini_toned_1l", "Nandini Toned Milk", "1 L", 1)],
        world.now[0] - timedelta(days=1),
    )
    res = world.actions.nudge.nudge_now(PARENT)
    assert res == {"ok": True, "code": "nudged", "count": 1}
    prompt_id = _outbox(world.db, "nudge_ask")[0]["payload"]["prompt_id"]

    # Wrong person cannot press it (rule 6).
    wrong = await world.actions.act(OTHER_PARENT, "m_wrong", Action.NUDGE_NO.value, prompt_id)
    assert wrong["ok"] is False and wrong["code"] == "not_found"

    # Asker taps Not today.
    done = await world.actions.act(PARENT, "m_no", Action.NUDGE_NO.value, prompt_id)
    assert done["ok"] is True and done["code"] == "nudge_declined"
    assert len(_outbox(world.db, "nudge_no")) == 1
    assert world.db.conn().execute("SELECT COUNT(*) FROM mandates").fetchone()[0] == 0

    # Repeat tap on used prompt is not_current.
    again = await world.actions.act(PARENT, "m_no_2", Action.NUDGE_YES.value, prompt_id)
    assert again["ok"] is False and again["code"] == "not_current"


async def test_nudge_yes_builds_normal_order_and_approver_card(world):
    _seed_memory(
        world.db,
        world.hid,
        world.asker_id,
        [
            (
                "milk",
                "sku_nandini_toned_1l",
                "spin_nandini_toned_1l",
                "Nandini Toned Milk",
                "1 L",
                1,
            ),
            (
                "atta",
                "sku_sunrise_atta_5kg",
                "spin_sunrise_atta_5kg",
                "Sunrise Whole Wheat Atta",
                "5 kg",
                1,
            ),
        ],
        world.now[0] - timedelta(days=1),
    )
    # Manual trigger works even at night (22:00 IST = 16:30 UTC).
    world.now[0] = datetime(2026, 12, 2, 16, 30, tzinfo=UTC)
    assert world.actions.nudge.nudge_now()["count"] == 1
    prompt_id = _outbox(world.db, "nudge_ask")[0]["payload"]["prompt_id"]

    yes = await world.actions.act(PARENT, "m_yes", Action.NUDGE_YES.value, prompt_id)
    assert yes["ok"] is True and yes["code"] == "nudge_yes"
    mandate_id = yes["mandate_id"]

    # Normal PREPARED order, read-back queued, 0 checkout calls (never skips Confirm or Approve).
    row = gdb.get_mandate(world.db.conn(), mandate_id)
    assert row["state"] == State.PREPARED.value
    assert STORE.orders == []
    assert any(r["kind"] == "readback" for r in _outbox(world.db))

    # Asker taps Confirm -> normal approver card.
    conf = await world.actions.act(PARENT, "m_conf", Action.CONFIRM.value, mandate_id)
    assert conf["ok"] is True and conf["code"] == "confirmed"
    assert any(r["kind"] == "kid_card" for r in _outbox(world.db))


async def test_nudge_yes_when_item_out_of_stock_refuses_without_swap(world):
    _seed_memory(
        world.db,
        world.hid,
        world.asker_id,
        [("milk", "sku_nandini_toned_1l", "spin_nandini_toned_1l", "Nandini Toned Milk", "1 L", 1)],
        world.now[0] - timedelta(days=1),
    )
    STORE.switch_out_of_stock("sku_nandini_toned_1l", True)
    world.actions.nudge.nudge_now(PARENT)
    prompt_id = _outbox(world.db, "nudge_ask")[0]["payload"]["prompt_id"]

    yes = await world.actions.act(PARENT, "m_yes", Action.NUDGE_YES.value, prompt_id)
    assert yes["ok"] is True
    assert "mandate_id" not in yes
    assert len(_outbox(world.db, "nudge_unavailable")) == 1
    assert world.db.conn().execute("SELECT COUNT(*) FROM mandates").fetchone()[0] == 0


def test_internal_nudge_endpoint_requires_token(tmp_path):
    settings = Settings(
        server_key=SERVER_KEY,
        internal_token=INTERNAL_TOKEN,
        safe_phrase="blue sky",
        db_path=tmp_path / "gate.db",
    )
    app = create_app(settings, store=StoreClient(mcp), upi=SimulatedUpi(STORE))
    client = TestClient(app)
    assert client.post("/internal/nudge", json={}).status_code == 403
    ok = client.post(
        "/internal/nudge",
        headers={"x-ordr-internal": INTERNAL_TOKEN},
        json={},
    )
    assert ok.status_code == 200
    assert ok.json() == {"ok": False, "code": "no_memory", "count": 0}


def test_console_nudge_endpoint_and_phone_command(tmp_path):
    key = new_key()
    key_path = tmp_path / "console.key"
    key_path.write_text(key, encoding="ascii")
    console = Console(key)
    gate = FakeGate()
    pipeline = SimpleNamespace(gate=gate)
    app = create_console_app(BotSettings(channel="console"), console, pipeline=pipeline, port=8006)
    client = TestClient(app, base_url="http://127.0.0.1:8006", client=("127.0.0.1", 50000))

    # Unsigned request refused.
    assert client.post("/console/nudge", json={}).status_code == 403

    # Signed request triggers gate.nudge.
    body = json.dumps({"number": PARENT}).encode("utf-8")
    resp = client.post(
        "/console/nudge",
        content=body,
        headers={"content-type": "application/json", SIGNATURE_HEADER: sign(key, body)},
    )
    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "code": "nudged", "count": 1}
    assert gate.nudges == [PARENT]

    # Phone /nudge and "nudge now" both call /console/nudge.
    phone = Phone(PARENT, key_path, client=client)
    assert "nudge sent" in phone.handle_line("/nudge")
    assert "nudge sent" in phone.handle_line("nudge now")
    assert "nudge sent" in phone.handle_line("/nudge all")
    assert gate.nudges == [PARENT, PARENT, PARENT, None]
