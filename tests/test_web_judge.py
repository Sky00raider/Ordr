"""Judge screen (PRD v1.5 s. 9A): local only, read only, labels only. Numbers here are not real."""

import hashlib
import json
import sqlite3
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from gate_fakes import make_household

from ordr.bot.console import TUNNEL_HEADERS
from ordr.gate import db as gdb
from ordr.web.judge import (
    CHECKS,
    NotLoopback,
    create_judge_app,
    open_readonly,
    run_judge,
)

PORT = 8007
BASE = f"http://127.0.0.1:{PORT}"
ASKER_NO = "919800000001"
APPROVER_NO = "919800000002"
ADDRESS = "12 Secret Lane"


def make_client(db_path, *, client=("127.0.0.1", 50000), base_url=BASE) -> TestClient:
    return TestClient(create_judge_app(db_path, port=PORT), base_url=base_url, client=client)


def _ts(minutes: int) -> str:
    return gdb.iso(datetime(2026, 12, 1, 6, 0, tzinfo=UTC) + timedelta(minutes=minutes))


def _mandate(conn, hid, asker_id, state: str, minute: int, *, total=34500) -> str:
    mid = str(uuid.uuid4())
    quote = {
        "lines": [
            {
                "sku_id": "s1",
                "spin_id": "p1",
                "qty": 2,
                "name": "Toned Milk",
                "pack": "500 ml",
                "unit_price_paise": 3000,
            },
            {
                "sku_id": "s2",
                "spin_id": "p2",
                "qty": 1,
                "name": "Atta",
                "pack": "5 kg",
                "unit_price_paise": 28500,
            },
        ]
    }
    conn.execute(
        "INSERT INTO mandates (id, household_id, asker_id, store_account, state, request_json, "
        "cart_json, cart_hash, quote_json, total_paise, max_total_paise, nonce, created_at, "
        "expires_at) VALUES (?, ?, ?, 'acct1', ?, '[]', ?, 'h', ?, ?, ?, ?, ?, ?)",
        (
            mid,
            hid,
            asker_id,
            state,
            json.dumps({"items": [], "address_id": "addr_home", "address_text": ADDRESS}),
            json.dumps(quote),
            total,
            total + 3000,
            uuid.uuid4().hex,
            _ts(minute),
            _ts(minute + 30),
        ),
    )
    return mid


def _walk(conn, hid, mid, states, approver_id, minute):
    for i, (old, new) in enumerate(zip(states, states[1:], strict=False)):
        gdb.append_audit(
            conn,
            hid,
            mid,
            new.lower(),
            {"from": old, "to": new, "by": approver_id},
            datetime(2026, 12, 1, 6, minute + i, tzinfo=UTC),
        )


PATH = ["WAITING_FOR_CART", "PREPARED", "PARENT_CONFIRMED", "APPROVED"]


@pytest.fixture
def seeded(tmp_path):
    """A household with one blocked order (cart changed) and one queued order."""
    path = tmp_path / "ordr.db"
    db = gdb.Database(path)
    with db.tx() as conn:
        hid, asker_id, approver_id = make_household(
            conn, asker=ASKER_NO, approver=APPROVER_NO, address_text=ADDRESS
        )
        mid = _mandate(conn, hid, asker_id, "BLOCKED", 0)
        _walk(conn, hid, mid, PATH, approver_id, 0)
        gdb.append_audit(
            conn,
            hid,
            mid,
            "blocked",
            {
                "from": "APPROVED",
                "to": "BLOCKED",
                "reason": "cart_changed",
                "live_items": [["s9", "p9", 1]],
                "by": approver_id,
            },
        )
        _mandate(conn, hid, asker_id, "HELD", -5)
    db.close()
    return path, {"hid": hid, "asker": asker_id, "approver": approver_id, "mandate": mid}


def state(path, **kw) -> dict:
    response = make_client(path, **kw).get("/state.json")
    assert response.status_code == 200
    return response.json()


# ----- local only ------------------------------------------------------------------------


def test_page_and_state_served_on_loopback(seeded):
    path, _ = seeded
    c = make_client(path)
    for url in (
        "/",
        "/static/judge.js",
        "/static/judge.css",
        "/static/ordr.css",
        "/static/motion.js",
        "/static/vendor/anime.umd.min.js",
        "/static/ordr-mark.png",
        "/static/fonts/baloo-tamma-2-latin-wght-normal.woff2",
        "/state.json",
    ):
        response = c.get(url)
        assert response.status_code == 200, url
        assert "default-src 'none'" in response.headers["content-security-policy"]
    assert "Waiting for an order" in c.get("/").text


def test_non_loopback_client_refused(seeded):
    path, _ = seeded
    c = make_client(path, client=("192.168.1.5", 50000))
    assert c.get("/").status_code == 403
    assert c.get("/state.json").status_code == 403


def test_wrong_host_refused(seeded):
    path, _ = seeded
    assert (
        make_client(path, base_url=f"http://0.0.0.0:{PORT}").get("/state.json").status_code == 403
    )
    c = make_client(path)
    assert c.get("/state.json", headers={"host": "ordr.example.com"}).status_code == 403


@pytest.mark.parametrize("header", TUNNEL_HEADERS)
def test_tunnel_headers_refused(seeded, header):
    path, _ = seeded
    c = make_client(path)
    assert c.get("/state.json", headers={header: "1.2.3.4"}).status_code == 403
    assert c.get("/", headers={header: "1.2.3.4"}).status_code == 403


def test_refuses_to_bind_anywhere_but_loopback(tmp_path):
    for host in ("0.0.0.0", "::", "192.168.1.5", "localhost"):
        with pytest.raises(NotLoopback):
            run_judge(tmp_path / "ordr.db", host=host, port=PORT)


def test_get_only(seeded):
    path, _ = seeded
    c = make_client(path)
    assert c.post("/state.json").status_code == 405
    assert c.post("/").status_code == 405


# ----- read only -------------------------------------------------------------------------


def test_connection_cannot_write(seeded):
    path, ids = seeded
    conn = open_readonly(path)
    assert conn is not None
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("UPDATE mandates SET state = 'PAID' WHERE id = ?", (ids["mandate"],))
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("CREATE TABLE x (a)")
    conn.close()


def test_polling_never_changes_the_database(seeded):
    path, _ = seeded
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    c = make_client(path)
    for _ in range(3):
        assert c.get("/state.json").status_code == 200
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


def test_missing_db_waits_and_is_never_created(tmp_path):
    path = tmp_path / "ordr.db"
    data = state(path)
    assert data["order"] is None and data["queued"] == 0 and data["events"] == []
    assert not path.exists()


def test_empty_db_waits(tmp_path):
    path = tmp_path / "ordr.db"
    gdb.Database(path).close()
    data = state(path)
    assert data["order"] is None and data["events"] == []


# ----- what it shows ---------------------------------------------------------------------


def test_blocked_order_shows_checks_and_zero_calls(seeded):
    path, _ = seeded
    order = state(path)["order"]
    assert order["asker"] == "Amma"
    assert order["state"] == "BLOCKED"
    assert order["total"] == "Rs 345" and order["ceiling"] == "Rs 375"
    assert [i["name"] for i in order["items"]] == ["Toned Milk", "Atta"]
    assert [c["check"] for c in order["checks"]] == [c[0] for c in CHECKS]
    assert [c["status"] for c in order["checks"]] == [
        "pass",
        "pass",
        "fail",
        "skip",
        "skip",
        "skip",
    ]
    assert order["blocked_reason"] == "cart_changed"
    # The sentence the bot sent, from messages.py, so the screen and the chat agree.
    assert order["blocked_text"] == (
        "The store cart is not the one on the card, so nothing was ordered."
    )
    assert all(c["means"] for c in order["checks"])
    assert order["checkout_calls"] == 0
    assert order["ended_off_path"] == {"state": "BLOCKED", "after": "APPROVED"}
    statuses = {s["state"]: s["status"] for s in order["timeline"]}
    assert statuses["APPROVED"] == "done" and statuses["COMMITTING"] == "todo"


def test_queue_and_events(seeded):
    path, _ = seeded
    data = state(path)
    assert data["queued"] == 1
    assert len(data["events"]) <= 10
    assert data["events"][0]["event"] == "blocked"
    assert data["events"][0]["reason"] == "cart_changed"
    assert data["events"][0]["asker"] == "Amma"


def test_committed_order_shows_all_pass_and_one_call(tmp_path):
    path = tmp_path / "ordr.db"
    db = gdb.Database(path)
    with db.tx() as conn:
        hid, asker_id, approver_id = make_household(conn, asker=ASKER_NO, approver=APPROVER_NO)
        mid = _mandate(conn, hid, asker_id, "PLACED_PENDING_PAYMENT", 0)
        _walk(conn, hid, mid, [*PATH, "COMMITTING", "PLACED_PENDING_PAYMENT"], approver_id, 0)
    db.close()
    order = state(path)["order"]
    assert [c["status"] for c in order["checks"]] == ["pass"] * 6
    assert order["checkout_calls"] == 1
    assert order["ended_off_path"] is None
    statuses = {s["state"]: s["status"] for s in order["timeline"]}
    assert statuses["PLACED_PENDING_PAYMENT"] == "current" and statuses["PAID"] == "todo"


def test_open_order_wins_over_newer_finished_one(seeded):
    path, ids = seeded
    db = gdb.Database(path)
    with db.tx() as conn:
        conn.execute("DELETE FROM mandates WHERE state = 'HELD'")
        _mandate(conn, ids["hid"], ids["asker"], "PARENT_CONFIRMED", -30)
    db.close()
    order = state(path)["order"]
    assert order["state"] == "PARENT_CONFIRMED"
    assert all(c["status"] == "wait" for c in order["checks"])


def test_json_has_no_numbers_ids_or_address(seeded):
    path, ids = seeded
    text = make_client(path).get("/state.json").text
    for secret in (ASKER_NO, APPROVER_NO, ADDRESS, "addr_home", "acct1", *ids.values()):
        assert secret not in text, secret
    assert "live_items" not in text and "s9" not in text  # audit data is never passed through
