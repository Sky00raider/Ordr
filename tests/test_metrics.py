"""Observability: every metric comes from a request the app really handled."""

import time

import pytest
from bot_fakes import PARENT as BOT_PARENT
from bot_fakes import FakeChannel, FakeGate, ForbiddenReplier, text
from starlette.middleware import Middleware
from starlette.testclient import TestClient

from ordr import metrics
from ordr.bot.pipeline import Pipeline
from ordr.bot.seen import SeenStore
from ordr.store.app import create_app
from ordr.store.server import STORE, mcp
from ordr.web.metrics import create_metrics_app

MILK_SPIN = "spin_nandini_toned_1l"
BROWSER = {"user-agent": "Mozilla/5.0 (Linux; Android 14) Test"}


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "metrics.db"
    rec = metrics.enable(path)
    yield path, rec
    metrics.disable()


def rows(path, rec):
    rec.flush()
    con = metrics.connect(path)
    con.row_factory = __import__("sqlite3").Row
    try:
        return [dict(r) for r in con.execute("SELECT * FROM events ORDER BY id")]
    finally:
        con.close()


def summary(path, rec, **kw):
    rec.flush()
    con = metrics.connect(path)
    try:
        return metrics.summary(con, **kw)
    finally:
        con.close()


def test_nothing_is_recorded_until_enabled(tmp_path):
    metrics.disable()
    STORE.reset()
    TestClient(create_app(STORE, "Test Mart")).get("/api/cart")
    assert metrics.recorder() is None
    assert not (tmp_path / "metrics.db").exists()


def test_store_app_requests_are_recorded_with_route_templates(db):
    path, rec = db
    STORE.reset()
    client = TestClient(create_app(STORE, "Test Mart"))
    assert client.get("/api/products?q=milk", headers=BROWSER).status_code == 200
    service_call = {"user-agent": "python-httpx/0.28.1"}
    assert (
        client.post(
            "/api/cart/add", json={"spin_id": MILK_SPIN, "delta": 1}, headers=service_call
        ).status_code
        == 200
    )
    assert client.get("/api/orders/IM-999999", headers=BROWSER).status_code == 404
    assert client.post("/api/cart/add", json={}).status_code == 400
    client.get("/api/cart", headers={**BROWSER, "X-Ordr-Poll": "1"})

    got = rows(path, rec)
    assert [(r["method"], r["route"], r["status"], r["ok"]) for r in got] == [
        ("GET", "/api/products", 200, 1),  # query string dropped
        ("POST", "/api/cart/add", 200, 1),
        ("GET", "/api/orders/{order_id}", 404, 0),  # id replaced by its name
        ("POST", "/api/cart/add", 400, 0),
        ("GET", "/api/cart", 200, 1),
    ]
    assert {r["service"] for r in got} == {"store-app"}
    assert got[-1]["kind"] == "poll" and got[0]["kind"] == "api"
    assert all(r["ms"] >= 0 for r in got)
    assert got[0]["actor"] and got[0]["actor"] == got[2]["actor"]  # same browser, same key
    assert got[1]["actor"] is None  # Ordr's own httpx calls are not a device


def test_mcp_calls_record_the_tool_and_tool_errors(db):
    path, rec = db
    STORE.reset()
    app = mcp.http_app(
        path="/mcp",
        stateless_http=True,
        json_response=True,
        middleware=[Middleware(metrics.MetricsMiddleware, service="store-mcp")],
    )
    headers = {"accept": "application/json, text/event-stream", "content-type": "application/json"}

    def call(name, args):
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": args},
        }
        return client.post("/mcp", json=body, headers=headers)

    with TestClient(app) as client:
        assert call("get_cart", {}).status_code == 200
        assert (
            call("search_products", {"addressId": "addr_nowhere", "query": "milk"}).status_code
            == 200
        )

    got = [r for r in rows(path, rec) if r["route"] == "/mcp"]
    assert [(r["detail"], r["ok"], r["kind"]) for r in got] == [
        ("tools/call get_cart", 1, "mcp"),
        ("tools/call search_products", 0, "mcp"),  # unknown address: the tool failed
    ]


def test_device_key_is_stable_across_restarts(tmp_path):
    first = metrics.enable(tmp_path / "m.db")
    key = metrics.actor_key("1.2.3.4", "Mozilla")
    metrics.disable()
    second = metrics.enable(tmp_path / "m.db")  # a restart, or another Ordr process
    try:
        assert first is not second and metrics.actor_key("1.2.3.4", "Mozilla") == key
    finally:
        metrics.disable()


def test_device_keys():
    ua = {b"user-agent": b"Mozilla/5.0 Phone"}
    v4 = metrics.http_actor({"client": ("127.0.0.1", 1)}, ua)
    assert v4 == metrics.http_actor({"client": ("::1", 2)}, ua)  # localhost either way
    tunnel_a = metrics.http_actor(
        {"client": ("127.0.0.1", 1)}, {**ua, b"x-forwarded-for": b"1.2.3.4"}
    )
    tunnel_b = metrics.http_actor(
        {"client": ("127.0.0.1", 1)}, {**ua, b"x-forwarded-for": b"5.6.7.8"}
    )
    assert len({v4, tunnel_a, tunnel_b}) == 3
    assert (
        metrics.http_actor({"client": ("127.0.0.1", 1)}, {b"user-agent": b"python-httpx/0.28"})
        is None
    )


def test_mcp_parsing_never_keeps_arguments():
    raw = (
        b'{"jsonrpc":"2.0","id":1,"method":"tools/call",'
        b'"params":{"name":"x","arguments":{"q":"secret"}}}'
    )
    assert metrics.mcp_detail(raw) == "tools/call x"
    sse = b'event: message\ndata: {"jsonrpc":"2.0","id":1,"result":{"isError":true}}\n\n'
    assert metrics.mcp_failed(sse) is True
    assert metrics.mcp_failed(b'{"jsonrpc":"2.0","id":1,"result":{"content":[]}}') is False
    assert metrics.mcp_failed(b'{"jsonrpc":"2.0","id":1,"error":{"code":-1}}') is True


async def test_bot_messages_count_as_users_without_the_number(db, tmp_path):
    path, rec = db
    seen = SeenStore(tmp_path / "bot.db")
    try:
        pipeline = Pipeline(
            seen=seen, gate=FakeGate(), channel=FakeChannel(), llm=ForbiddenReplier()
        )
        await pipeline.handle(text("help", BOT_PARENT, "m1"))
        await pipeline.handle(text("help", BOT_PARENT, "m2"))
    finally:
        seen.close()
    got = rows(path, rec)
    assert [(r["service"], r["method"], r["route"], r["kind"]) for r in got] == [
        ("bot", "MSG", "text", "message"),
        ("bot", "MSG", "text", "message"),
    ]
    assert got[0]["actor"] == got[1]["actor"] and BOT_PARENT not in got[0]["actor"]
    assert summary(path, rec)["active"]["users"] == 1


def test_summary_counts_rates_latency_and_hides_polls(db):
    path, rec = db
    now = time.time()
    events = [
        # service, status, ms, actor, kind, seconds ago
        ("store-app", 200, 10.0, "dev1", "api", 5),
        ("store-app", 200, 20.0, "dev1", "api", 10),
        ("store-app", 500, 30.0, "dev2", "api", 20),
        ("gate", 200, 40.0, None, "mcp", 30),
        ("bot", 200, 1000.0, "user1", "message", 40),
        ("store-app", 200, 5.0, "dev3", "poll", 50),
        ("store-app", 200, 50.0, "dev1", "api", 200),  # earlier minute, outside last 60 s
    ]
    for service, status, ms, actor, kind, ago in events:
        rec.add(
            metrics.Event(
                now - ago, service, "GET", "/x", "", status, status < 400, ms, actor, kind
            )
        )
    s = summary(path, rec, now=now, window_min=15)
    assert s["last_minute"]["requests"] == 5  # the poll is not counted
    assert s["last_minute"]["errors"] == 1
    assert s["last_minute"]["error_rate"] == 20.0
    assert s["window"]["requests"] == 6
    assert s["window"]["avg_ms"] == pytest.approx((10 + 20 + 30 + 40 + 1000 + 50) / 6, abs=0.1)
    assert s["window"]["p95_ms"] == 1000.0
    assert s["polls_hidden"] == 1
    assert s["active"] == {"users": 1, "devices": 3, "seconds": 300}  # an open page is a device
    assert sum(b["requests"] for b in s["series"]) == 6
    assert len(s["series"]) >= 15
    assert summary(path, rec, now=now, include_polls=True)["last_minute"]["requests"] == 6


def test_dashboard_serves_page_json_and_prometheus(db):
    path, rec = db
    STORE.reset()
    TestClient(create_app(STORE, "Test Mart")).get("/api/cart", headers=BROWSER)
    rec.flush()
    dash = TestClient(create_metrics_app(path))
    assert "Ordr observability" in dash.get("/").text
    body = dash.get("/api/summary?window=5").json()
    assert body["window"]["requests"] == 1 and body["recent"][0]["route"] == "/api/cart"
    assert dash.get("/api/summary?window=bad").json()["window_min"] == 15
    prom = dash.get("/metrics").text
    assert 'ordr_requests_5m{service="store-app",status="2xx"} 1' in prom
    assert 'ordr_active{what="devices"} 1' in prom
    # The dashboard records nothing about itself.
    assert len(rows(path, rec)) == 1
