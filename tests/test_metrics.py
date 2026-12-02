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
    got = [r for r in rows(path, rec) if r["kind"] == "message"]  # step rows: own test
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


# ----- bot timings, refusal codes, service status ------------------------------------------


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def test_bot_steps_and_readback_are_recorded_but_not_counted_as_requests(db):
    from ordr.bot.timing import OrderClock, Trace, timed, tracing

    path, rec = db
    clock = Clock()
    orders = OrderClock(clock)
    orders.start("chat-1", "voice", clock())
    with tracing(Trace("in", "voice", clock=clock)):
        with timed("stt"):
            clock.t += 1.2
        with timed("model"):
            for _ in range(2):  # two rounds, summed into one row
                with timed("model.round"):
                    clock.t += 0.5
    out = Trace("out", "readback", clock=clock)
    out.on_done.append(orders.readback("chat-1"))
    with tracing(out):
        with timed("send.text", mark=True):
            clock.t += 0.3

    rec.flush()
    t = metrics.timings(metrics.connect(path), since=0, now=time.time())
    voice = next(x for x in t["traces"] if x["label"] == "in=voice")
    steps = {s["step"]: s for s in voice["steps"]}
    assert voice["messages"] == 1 and voice["p50_ms"] == 2200.0
    assert steps["stt"]["per_message_ms"] == 1200.0
    assert steps["model.round"]["per_message_ms"] == 1000.0 and steps["model.round"]["runs"] == 1
    assert t["readback"] == [
        {
            "which": "readback_text",
            "source": "voice",
            "count": 1,
            "p50_ms": 2500.0,
            "p95_ms": 2500.0,
            "max_ms": 2500.0,
        }
    ]
    s = summary(path, rec)
    assert s["window"]["requests"] == 0 and s["recent"] == [] and s["recorded_total"] == 0


def test_refused_tool_calls_keep_the_gate_code_and_never_free_text():
    def result(text):
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {"isError": True, "content": [{"type": "text", "text": text}]},
        }
        return __import__("json").dumps(body).encode()

    assert metrics.mcp_error(result("item_not_from_search")) == (True, "item_not_from_search")
    assert metrics.mcp_error(result("Unknown address addr_x for Ravi")) == (True, "")
    assert metrics.mcp_error(b'{"jsonrpc":"2.0","id":1,"result":{"content":[]}}') == (False, "")


def test_summary_groups_refusals_by_tool_and_code(db):
    path, rec = db
    now = time.time()
    for detail in (
        "tools/call prepare_order => over_cap",
        "tools/call prepare_order => over_cap",
        "tools/call search_products",
    ):
        rec.add(
            metrics.Event(now - 5, "gate", "POST", "/mcp", detail, 200, False, 4.0, None, "mcp")
        )
    rec.add(
        metrics.Event(
            now - 5,
            "gate",
            "POST",
            "/mcp",
            "tools/call get_order_status",
            200,
            True,
            4.0,
            None,
            "mcp",
        )
    )
    got = summary(path, rec, now=now)["tool_errors"]
    assert got == [
        {"service": "gate", "tool": "prepare_order", "code": "over_cap", "count": 2},
        {"service": "gate", "tool": "search_products", "code": "error, no code", "count": 1},
    ]


def test_heartbeats_say_which_service_is_up(tmp_path):
    rec = metrics.enable(tmp_path / "m.db", "gate")
    try:
        rec.flush()
        deadline = time.time() + 5
        con = metrics.connect(tmp_path / "m.db")
        while not con.execute("SELECT 1 FROM heartbeats WHERE service='gate'").fetchone():
            assert time.time() < deadline, "no heartbeat written"
            time.sleep(0.05)
        expected = [("gate", [8002, 8005]), ("store", [8001]), ("home", [8008])]
        open_ports = {8002, 8005, 8008}
        got = {
            s["service"]: s
            for s in metrics.service_status(con, expected, is_open=lambda p: p in open_ports)
        }
        assert got["gate"]["state"] == "up" and got["gate"]["uptime_s"] is not None
        assert got["store"]["state"] == "down"
        assert got["home"]["state"] == "up, not recording"  # port answers, no heartbeat
        later = metrics.service_status(con, expected, now=time.time() + 60, is_open=lambda p: False)
        assert {s["service"]: s["state"] for s in later}["gate"] == "down"  # stale beat
    finally:
        metrics.disable()
