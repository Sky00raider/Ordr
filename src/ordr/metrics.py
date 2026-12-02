"""Request metrics for the observability dashboard (python -m ordr.web.metrics).

Every Ordr process that serves people or tools records each request it handles into one
SQLite file (METRICS_DB_PATH, default metrics.db): which service, method, route template,
status, time taken, and an anonymous actor key. The dashboard reads that file. Nothing here
is typed in or simulated: a row exists only because a request was handled.

No personal data: routes are templates (/orders/{order_id}), query strings are dropped,
MCP calls keep only the JSON-RPC method and tool name (never arguments), and actors are
salted hashes of a chat number or of client address plus user agent.

Recording is off until `enable()` is called, which each process's main() does. Tests that
build apps never write a metrics file unless they enable it themselves.
"""

from __future__ import annotations

import hashlib
import json
import logging
import queue
import secrets
import sqlite3
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

log = logging.getLogger("ordr.metrics")

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id      INTEGER PRIMARY KEY,
    ts      REAL NOT NULL,      -- unix seconds when the request finished
    service TEXT NOT NULL,      -- store-mcp, store-app, gate, agent, webhook, home, bot
    method  TEXT NOT NULL,      -- GET, POST, ... or MSG for a chat message
    route   TEXT NOT NULL,      -- path template, or the message kind (text, voice, press)
    detail  TEXT NOT NULL,      -- MCP method and tool name, else ""
    status  INTEGER NOT NULL,   -- HTTP status (500 for an exception)
    ok      INTEGER NOT NULL,   -- 0 for status >= 400, an MCP error, or a failed message
    ms      REAL NOT NULL,      -- time to handle, milliseconds
    actor   TEXT,               -- anonymous user or device key, NULL for service calls
    kind    TEXT NOT NULL       -- page, api, mcp, poll, message
);
CREATE INDEX IF NOT EXISTS events_ts ON events (ts);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

KEEP_SECONDS = 24 * 3600
BODY_PEEK = 64 * 1024  # bytes of an MCP request or response read for the method and errors
POLL_HEADER = b"x-ordr-poll"
LOOPBACK = {"127.0.0.1", "::1", "localhost", "testclient"}
SERVICE_AGENTS = ("python-httpx", "httpx", "python-requests", "aiohttp", "mcp")


@dataclass(frozen=True)
class Event:
    ts: float
    service: str
    method: str
    route: str
    detail: str
    status: int
    ok: bool
    ms: float
    actor: str | None
    kind: str


def connect(path: str | Path) -> sqlite3.Connection:
    con = sqlite3.connect(str(path), timeout=5.0, check_same_thread=False)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.executescript(SCHEMA)
    return con


class Recorder:
    """Writes events on one background thread, so a request never waits on the disk."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._queue: queue.Queue[Event | None] = queue.Queue(maxsize=50_000)
        con = connect(self.path)
        con.execute("DELETE FROM events WHERE ts < ?", (time.time() - KEEP_SECONDS,))
        # One salt per metrics file, shared by every process: the same browser on the store
        # app and the home page, or across a restart, is one device. Never shown anywhere.
        con.execute(
            "INSERT OR IGNORE INTO meta (key, value) VALUES ('salt', ?)",
            (secrets.token_hex(16),),
        )
        con.commit()
        self.salt = bytes.fromhex(
            con.execute("SELECT value FROM meta WHERE key = 'salt'").fetchone()[0]
        )
        con.close()
        self._thread = threading.Thread(target=self._run, name="metrics-writer", daemon=True)
        self._thread.start()

    def add(self, event: Event) -> None:
        try:
            self._queue.put_nowait(event)
        except queue.Full:  # never slow the app down for metrics
            pass

    def flush(self, timeout: float = 5.0) -> None:
        """Wait until everything queued so far is written. For tests and shutdown."""
        done = threading.Event()
        self._queue.put(_Flush(done))  # type: ignore[arg-type]
        done.wait(timeout)

    def _run(self) -> None:
        con = connect(self.path)
        while True:
            first = self._queue.get()
            batch = [first]
            while len(batch) < 500:
                try:
                    batch.append(self._queue.get_nowait())
                except queue.Empty:
                    break
            rows = [_row(e) for e in batch if isinstance(e, Event)]
            if rows:
                try:
                    con.executemany(
                        "INSERT INTO events (ts, service, method, route, detail, status, ok,"
                        " ms, actor, kind) VALUES (?,?,?,?,?,?,?,?,?,?)",
                        rows,
                    )
                    con.commit()
                except sqlite3.Error as exc:
                    log.warning("metrics not written: %s", type(exc).__name__)
            for e in batch:
                if isinstance(e, _Flush):
                    e.done.set()


@dataclass
class _Flush:
    done: threading.Event


def _row(e: Event) -> tuple:
    return (
        e.ts,
        e.service,
        e.method,
        e.route,
        e.detail,
        e.status,
        int(e.ok),
        e.ms,
        e.actor,
        e.kind,
    )


_recorder: Recorder | None = None
_salt = secrets.token_bytes(16)


def enable(path: str | Path) -> Recorder | None:
    """Start recording to `path`. Empty path: stay off."""
    global _recorder
    if not str(path).strip():
        return None
    if _recorder is None or _recorder.path != Path(path):
        _recorder = Recorder(path)
    return _recorder


def disable() -> None:
    global _recorder
    _recorder = None


def recorder() -> Recorder | None:
    return _recorder


def actor_key(*parts: str) -> str:
    """A short salted hash. The salt lives only in the metrics file (per process if off)."""
    salt = _recorder.salt if _recorder is not None else _salt
    digest = hashlib.sha256(salt + "\x1f".join(parts).encode("utf-8")).hexdigest()
    return digest[:12]


def record(
    *,
    service: str,
    method: str,
    route: str,
    status: int,
    ms: float,
    ok: bool | None = None,
    detail: str = "",
    actor: str | None = None,
    kind: str = "api",
) -> None:
    rec = _recorder
    if rec is None:
        return
    rec.add(
        Event(
            ts=time.time(),
            service=service,
            method=method,
            route=route,
            detail=detail,
            status=status,
            ok=(status < 400) if ok is None else (ok and status < 400),
            ms=round(ms, 2),
            actor=actor,
            kind=kind,
        )
    )


# ----- ASGI middleware -------------------------------------------------------------------------


class MetricsMiddleware:
    """Times every HTTP request and records one event when the response ends.

    Put it outermost, so refusals by auth middleware are counted too. Long-lived event
    streams (GET with text/event-stream) are not timed: they are open connections, not
    requests a person waits on.
    """

    def __init__(self, app: Any, service: str) -> None:
        self.app = app
        self.service = service

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] != "http" or _recorder is None:
            await self.app(scope, receive, send)
            return
        start = time.perf_counter()
        path = scope.get("path", "")
        is_mcp = path.rstrip("/").endswith("/mcp")
        state = {"status": 500, "stream": False, "req": bytearray(), "res": bytearray()}

        async def wrapped_receive() -> dict:
            message = await receive()
            if is_mcp and message.get("type") == "http.request":
                if len(state["req"]) < BODY_PEEK:
                    state["req"] += message.get("body", b"")[: BODY_PEEK - len(state["req"])]
            return message

        async def wrapped_send(message: dict) -> None:
            if message["type"] == "http.response.start":
                state["status"] = message["status"]
                for name, value in message.get("headers", []):
                    if name.lower() == b"content-type" and b"text/event-stream" in value:
                        state["stream"] = True
            elif message["type"] == "http.response.body" and is_mcp:
                if len(state["res"]) < BODY_PEEK:
                    state["res"] += message.get("body", b"")[: BODY_PEEK - len(state["res"])]
            await send(message)

        try:
            await self.app(scope, wrapped_receive if is_mcp else receive, wrapped_send)
        except Exception:
            state["status"] = 500
            raise
        finally:
            method = scope.get("method", "GET")
            if not (state["stream"] and method == "GET"):
                self._record(scope, state, (time.perf_counter() - start) * 1000.0, is_mcp)

    def _record(self, scope: dict, state: dict, ms: float, is_mcp: bool) -> None:
        headers = {k.lower(): v for k, v in scope.get("headers", [])}
        detail, tool_error = ("", False)
        if is_mcp:
            detail = mcp_detail(bytes(state["req"]))
            tool_error = mcp_failed(bytes(state["res"]))
        if is_mcp:
            kind = "mcp"
        elif headers.get(POLL_HEADER) == b"1":
            kind = "poll"
        elif scope.get("path", "").startswith("/api/"):
            kind = "api"
        else:
            kind = "page"
        record(
            service=self.service,
            method=scope.get("method", "GET"),
            route=route_template(scope),
            status=int(state["status"]),
            ms=ms,
            ok=not tool_error,
            detail=detail,
            actor=http_actor(scope, headers),
            kind=kind,
        )


def route_template(scope: dict) -> str:
    """The path with each path parameter replaced by its name: /orders/{order_id}."""
    path = scope.get("path", "") or "/"
    params = scope.get("path_params") or {}
    if not params:
        return path
    parts = path.split("/")
    by_value = {str(v): k for k, v in params.items()}
    return "/".join("{" + by_value[p] + "}" if p in by_value and p else p for p in parts)


def http_actor(scope: dict, headers: dict[bytes, bytes]) -> str | None:
    """A device key from forwarded address (tunnels) or client address, plus user agent.
    None for Ordr's own service-to-service calls (httpx, MCP clients)."""
    agent = headers.get(b"user-agent", b"").decode("latin-1")
    if not agent or agent.lower().startswith(SERVICE_AGENTS):
        return None
    forwarded = (
        (headers.get(b"cf-connecting-ip") or headers.get(b"x-forwarded-for") or b"")
        .decode("latin-1")
        .split(",")[0]
        .strip()
    )
    client = str((scope.get("client") or ("", 0))[0])
    if client in LOOPBACK:  # localhost may arrive as ::1 or 127.0.0.1: one device
        client = "loopback"
    return actor_key(forwarded or client, agent)


def _json_messages(raw: bytes) -> Iterable[Any]:
    """JSON-RPC payloads from a plain JSON body or from SSE `data:` lines."""
    text = raw.decode("utf-8", "replace").strip()
    if not text:
        return []
    try:
        return [json.loads(text)]
    except ValueError:
        pass
    found = []
    for line in text.splitlines():
        if line.startswith("data:"):
            try:
                found.append(json.loads(line[5:].strip()))
            except ValueError:
                continue
    return found


def mcp_detail(raw: bytes) -> str:
    """ "tools/call search_products", "initialize", ... Never the arguments."""
    for msg in _json_messages(raw):
        items = msg if isinstance(msg, list) else [msg]
        names = []
        for item in items:
            if not isinstance(item, dict):
                continue
            method = str(item.get("method", ""))[:40]
            params = item.get("params")
            if method == "tools/call" and isinstance(params, dict):
                method = f"{method} {str(params.get('name', ''))[:40]}"
            if method:
                names.append(method)
        if names:
            return ", ".join(names)
    return ""


def mcp_failed(raw: bytes) -> bool:
    """True when the MCP answer is a JSON-RPC error or a tool result with isError."""
    for msg in _json_messages(raw):
        for item in msg if isinstance(msg, list) else [msg]:
            if not isinstance(item, dict):
                continue
            if item.get("error"):
                return True
            result = item.get("result")
            if isinstance(result, dict) and result.get("isError") is True:
                return True
    return False


# ----- reading, for the dashboard ---------------------------------------------------------------


ACTIVE_SECONDS = 300


def _pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    k = max(0, min(len(ordered) - 1, int(round(q * (len(ordered) - 1)))))
    return round(ordered[k], 1)


def _stats(rows: list[sqlite3.Row]) -> dict:
    n = len(rows)
    errors = sum(1 for r in rows if not r["ok"])
    ms = [r["ms"] for r in rows]
    return {
        "requests": n,
        "errors": errors,
        "error_rate": round(100.0 * errors / n, 1) if n else 0.0,
        "avg_ms": round(sum(ms) / n, 1) if n else 0.0,
        "p50_ms": _pct(ms, 0.50),
        "p95_ms": _pct(ms, 0.95),
        "p99_ms": _pct(ms, 0.99),
    }


def summary(
    con: sqlite3.Connection,
    *,
    window_min: int = 15,
    include_polls: bool = False,
    now: float | None = None,
) -> dict:
    """Everything the dashboard shows, computed from the recorded events."""
    now = time.time() if now is None else now
    window_min = max(1, min(window_min, 24 * 60))
    con.row_factory = sqlite3.Row
    since = now - window_min * 60
    rows = con.execute(
        "SELECT * FROM events WHERE ts >= ? ORDER BY ts", (min(since, now - ACTIVE_SECONDS),)
    ).fetchall()
    polls_hidden = 0
    if not include_polls:
        polls_hidden = sum(1 for r in rows if r["kind"] == "poll" and r["ts"] >= since)
        counted = [r for r in rows if r["kind"] != "poll"]
    else:
        counted = list(rows)
    in_window = [r for r in counted if r["ts"] >= since]
    last_minute = [r for r in counted if r["ts"] >= now - 60]

    # Active users and devices count everything, polls included: an open page is a device.
    recent = [r for r in rows if r["ts"] >= now - ACTIVE_SECONDS and r["actor"]]
    users = {r["actor"] for r in recent if r["service"] == "bot"}
    devices = {r["actor"] for r in recent if r["service"] != "bot"}

    first_minute = int(since // 60) * 60
    buckets: dict[int, list[sqlite3.Row]] = {
        first_minute + 60 * i: [] for i in range(int((now - first_minute) // 60) + 1)
    }
    for r in in_window:
        buckets.setdefault(int(r["ts"] // 60) * 60, []).append(r)
    series = [{"t": t, **_stats(b)} for t, b in sorted(buckets.items())]

    def grouped(key: Any) -> list[dict]:
        groups: dict[tuple, list[sqlite3.Row]] = {}
        for r in in_window:
            groups.setdefault(key(r), []).append(r)
        out = []
        for k, g in groups.items():
            out.append({"key": list(k), **_stats(g), "last_ts": g[-1]["ts"]})
        return sorted(out, key=lambda x: (-x["requests"], -x["last_ts"]))

    services = grouped(lambda r: (r["service"],))
    routes = grouped(lambda r: (r["service"], r["method"], r["route"], r["detail"]))[:12]
    recent_rows = con.execute(
        "SELECT ts, service, method, route, detail, status, ok, ms, kind FROM events"
        + ("" if include_polls else " WHERE kind != 'poll'")
        + " ORDER BY id DESC LIMIT 40"
    ).fetchall()
    totals = con.execute("SELECT COUNT(*), MIN(ts) FROM events").fetchone()
    return {
        "now": now,
        "window_min": window_min,
        "include_polls": include_polls,
        "polls_hidden": polls_hidden,
        "last_minute": _stats(last_minute),
        "window": {**_stats(in_window), "rpm": round(len(in_window) / window_min, 1)},
        "active": {
            "users": len(users),
            "devices": len(devices),
            "seconds": ACTIVE_SECONDS,
        },
        "series": series,
        "services": services,
        "routes": routes,
        "recent": [dict(r) for r in recent_rows],
        "recorded_total": totals[0],
        "recording_since": totals[1],
    }


def prometheus(con: sqlite3.Connection, *, now: float | None = None) -> str:
    """Prometheus text format, last 5 minutes: counts by service and status class, latency."""
    now = time.time() if now is None else now
    con.row_factory = sqlite3.Row
    rows = con.execute("SELECT * FROM events WHERE ts >= ?", (now - 300,)).fetchall()
    lines = [
        "# HELP ordr_requests_5m Requests handled in the last 5 minutes.",
        "# TYPE ordr_requests_5m gauge",
    ]
    groups: dict[tuple[str, str], list[sqlite3.Row]] = {}
    for r in rows:
        groups.setdefault((r["service"], f"{r['status'] // 100}xx"), []).append(r)
    for (service, cls), g in sorted(groups.items()):
        lines.append(f'ordr_requests_5m{{service="{service}",status="{cls}"}} {len(g)}')
    lines += [
        "# HELP ordr_errors_5m Failed requests in the last 5 minutes.",
        "# TYPE ordr_errors_5m gauge",
    ]
    by_service: dict[str, list[sqlite3.Row]] = {}
    for r in rows:
        by_service.setdefault(r["service"], []).append(r)
    for service, g in sorted(by_service.items()):
        lines.append(f'ordr_errors_5m{{service="{service}"}} {sum(1 for r in g if not r["ok"])}')
    lines += [
        "# HELP ordr_latency_ms Request latency, last 5 minutes.",
        "# TYPE ordr_latency_ms summary",
    ]
    for service, g in sorted(by_service.items()):
        ms = [r["ms"] for r in g]
        for q in (0.5, 0.95, 0.99):
            lines.append(f'ordr_latency_ms{{service="{service}",quantile="{q}"}} {_pct(ms, q)}')
        lines.append(f'ordr_latency_ms_sum{{service="{service}"}} {round(sum(ms), 1)}')
        lines.append(f'ordr_latency_ms_count{{service="{service}"}} {len(ms)}')
    recent = [r for r in rows if r["actor"]]
    users = len({r["actor"] for r in recent if r["service"] == "bot"})
    devices = len({r["actor"] for r in recent if r["service"] != "bot"})
    lines += [
        "# HELP ordr_active Distinct users (chat) and devices (web), last 5 minutes.",
        "# TYPE ordr_active gauge",
        f'ordr_active{{what="users"}} {users}',
        f'ordr_active{{what="devices"}} {devices}',
    ]
    return "\n".join(lines) + "\n"
