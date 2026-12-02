"""The dashboard's order-flow panel reads the gate's real audit log, read-only, counts only."""

import json
import sqlite3
from datetime import timedelta

import pytest
from starlette.testclient import TestClient
from test_actions import w  # noqa: F401  (the gate test world: real Gate, store and audit log)
from test_service import KID, PARENT

from ordr.store.server import STORE
from ordr.web import flow
from ordr.web.metrics import create_metrics_app


def read(world, minutes=15):
    con = flow.open_readonly(world.db.path)
    try:
        return flow.order_flow(con, window_min=minutes, now=world.now[0] + timedelta(seconds=1))
    finally:
        con.close()


def counts(result):
    return {s["step"]: s["count"] for s in result["funnel"]}


async def test_happy_path_fills_the_funnel_and_times(w):  # noqa: F811
    mandate_id = await w.confirmed()
    w.now[0] += timedelta(seconds=90)  # the approver takes 90 s
    assert await w.code("approve", mandate_id) == "placed"
    w.now[0] += timedelta(seconds=20)
    assert await w.code("pay", mandate_id) == "paid"

    got = read(w)
    assert counts(got) == {
        "created": 1,
        "PREPARED": 1,
        "PARENT_CONFIRMED": 1,
        "APPROVED": 1,
        "PLACED_PENDING_PAYMENT": 1,
        "PAID": 1,
    }
    assert got["confirm_to_approve"] == {"count": 1, "median_s": 90.0, "max_s": 90.0}
    assert got["approve_to_paid"]["median_s"] == 20.0
    assert got["refusals"] == [] and got["ends"] == []
    assert got["now"]["needs_review"] == 0 and got["now"]["open_orders"] == 0


async def test_waiting_for_approver_and_a_block_show_up(w):  # noqa: F811
    mandate_id = await w.confirmed()
    w.now[0] += timedelta(minutes=3)
    waiting = read(w)["now"]
    assert waiting["waiting_for_approver"] == 1 and waiting["oldest_wait_s"] == pytest.approx(181)
    assert waiting["open_orders"] == 1

    STORE.switch_add_expensive_item()  # the cart changed after Confirm
    assert await w.code("approve", mandate_id) == "blocked"
    got = read(w)
    assert got["refusals"] == [{"code": "cart_changed", "count": 1}]
    assert {e["state"]: e["count"] for e in got["ends"]} == {"BLOCKED": 1}
    assert counts(got)["APPROVED"] == 1 and counts(got)["PLACED_PENDING_PAYMENT"] == 0
    assert got["now"]["waiting_for_approver"] == 0


async def test_window_and_no_personal_data(w):  # noqa: F811
    await w.waiting_for_payment()
    assert counts(read(w))["APPROVED"] == 1
    w.now[0] += timedelta(minutes=30)
    assert counts(read(w, minutes=15))["APPROVED"] == 0  # outside the window
    everything = json.dumps(read(w, minutes=60))
    assert KID not in everything and PARENT not in everything
    assert "Jayanagar" not in everything and "345" not in everything  # no address, no amount


async def test_the_dashboard_never_writes_the_gate_database(w):  # noqa: F811
    await w.prepared()
    con = flow.open_readonly(w.db.path)
    with pytest.raises(sqlite3.OperationalError):
        con.execute("DELETE FROM audit_log")
    con.close()


def test_dashboard_without_a_gate_database(tmp_path):
    app = create_metrics_app(tmp_path / "metrics.db", tmp_path / "missing.db")
    body = TestClient(app).get("/api/summary").json()
    assert body["flow"] == {"available": False}
    assert not (tmp_path / "missing.db").exists()  # read-only: never created


async def test_dashboard_serves_the_flow_and_prometheus(w, tmp_path):  # noqa: F811
    await w.waiting_for_payment()
    app = create_metrics_app(tmp_path / "metrics.db", w.db.path)
    client = TestClient(app)
    body = client.get("/api/summary?window=60").json()
    assert body["flow"]["available"] is True
    prom = client.get("/metrics").text
    assert 'ordr_now{what="needs_review"} 0' in prom
    assert "ordr_funnel{" in prom
