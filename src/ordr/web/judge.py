"""The judge screen (PRD v1.5 section 9A): a read-only view of the demo, for the projector.

It shows the current order, its states, and after Approve each final check passing or failing,
read from the gate's database. It can never change anything:

- The database is opened with `mode=ro` (SQLite refuses every write) and `query_only`, fresh
  for each poll. A missing file is never created: the page says "Waiting for an order".
- No POST routes, no gate calls, no imports of the gate's actions or service.
- Binds to 127.0.0.1 only. Every request must come from loopback, to a loopback Host, with no
  proxy or tunnel header (the same check as the console channel). Anything else: 403.
  **Never tunnel this port.**
- The JSON is built field by field from an allowlist: labels, item names, money, states and
  event names. Never numbers, member or household ids, addresses, tokens or audit `data_json`.

The final checks. The gate runs them in a fixed order and logs no row per check: it logs
`committing` when all passed (the move just before the one checkout call), or `blocked` with the
reason of the first one that failed. So a block on check N means checks before N passed, N
failed and the rest did not run.
"""

import json
import sqlite3
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from ordr.bot.console import LOOPBACK_CLIENTS, TUNNEL_HEADERS
from ordr.contracts import State
from ordr.gate.messages import BLOCKED

HOST = "127.0.0.1"
STATIC = Path(__file__).parent / "static"
IST = timezone(timedelta(hours=5, minutes=30))
EVENT_ROWS = 10

# The final checks, in the gate's order (actions.py `_final_checks`, `_check_caps`):
# (name, short label, what it means, for a room that does not read code).
CHECKS: tuple[tuple[str, str, str], ...] = (
    ("state", "State", "Still approved, not stopped or expired"),
    ("signature", "Signature", "The approval was signed for this order"),
    ("cart_hash", "Cart hash", "Store cart is exactly the one approved"),
    ("total", "Total", "Total within the approved ceiling"),
    ("stock", "Stock", "Every item in stock and deliverable"),
    ("caps", "Caps", "Within the per-order and monthly caps"),
)
# Block reason -> the check that raised it.
REASON_CHECK: dict[str, str] = {
    "not_approved": "state",
    "bad_signature": "signature",
    "asker_removed": "signature",
    "cart_changed": "cart_hash",
    "over_ceiling": "total",
    "out_of_stock": "stock",
    "not_serviceable": "stock",
    "over_cap": "caps",
    "payment_not_allowed": "caps",
}
# Block reasons that are not a check: the store failed or the gate hit an error mid-way.
_OTHER_REASONS = frozenset({"store_error", "internal"})
# The happy path. Any other end is shown where the order left it.
TIMELINE: tuple[State, ...] = (
    State.WAITING_FOR_CART,
    State.PREPARED,
    State.PARENT_CONFIRMED,
    State.APPROVED,
    State.COMMITTING,
    State.PLACED_PENDING_PAYMENT,
    State.PAID,
)
OPEN_STATES = frozenset(s.value for s in (*TIMELINE[:-1], State.HANDOFF_WARNED))
# States from APPROVED on: the final checks have run or are running.
CHECKED_FROM = frozenset(
    s.value
    for s in (
        State.APPROVED,
        State.COMMITTING,
        State.PLACED_PENDING_PAYMENT,
        State.PAID,
        State.UNPAID,
        State.NEEDS_REVIEW,
        State.BLOCKED,
    )
)

HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; img-src 'self'; style-src 'self'; script-src 'self'; "
        "font-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; "
        "frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Cache-Control": "no-store",
}
ASSETS = {
    "/": ("judge.html", "text/html; charset=utf-8"),
    "/static/ordr.css": ("ordr.css", "text/css; charset=utf-8"),
    "/static/judge.css": ("judge.css", "text/css; charset=utf-8"),
    "/static/judge.js": ("judge.js", "text/javascript; charset=utf-8"),
    "/static/vendor/anime.umd.min.js": (
        "vendor/anime.umd.min.js",
        "text/javascript; charset=utf-8",
    ),
    "/static/motion.js": ("motion.js", "text/javascript; charset=utf-8"),
    "/static/ordr-mark.png": ("ordr-mark.png", "image/png"),
    **{
        f"/static/fonts/{name}": (f"fonts/{name}", "font/woff2")
        for name in (
            "baloo-tamma-2-latin-wght-normal.woff2",
            "baloo-tamma-2-kannada-wght-normal.woff2",
            "noto-sans-kannada-latin-wght-normal.woff2",
            "noto-sans-kannada-kannada-wght-normal.woff2",
        )
    },
}


class NotLoopback(ValueError):
    """The judge screen must listen on 127.0.0.1 only."""


def check_host(host: str) -> None:
    if host != HOST:
        raise NotLoopback("the judge screen binds to 127.0.0.1 only")


# ----- reading the database ------------------------------------------------------------------


def open_readonly(path: str | Path) -> sqlite3.Connection | None:
    """A connection that cannot write, or None if there is no database yet (never created)."""
    file = Path(path).resolve()
    if not file.is_file():
        return None
    conn = sqlite3.connect(f"{file.as_uri()}?mode=ro", uri=True, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn


def money(paise: Any) -> str | None:
    """Whole paise as rupees, by integer arithmetic. None stays None."""
    if not isinstance(paise, int) or isinstance(paise, bool):
        return None
    rupees, rest = divmod(paise, 100)
    return f"Rs {rupees:,}" + (f".{rest:02d}" if rest else "")


def _when(ts: str) -> str:
    try:
        return datetime.fromisoformat(ts).astimezone(IST).strftime("%H:%M:%S")
    except (TypeError, ValueError):
        return ""


def _data(raw: str | None) -> Mapping[str, Any]:
    try:
        data = json.loads(raw or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _str(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _pick_order(conn: sqlite3.Connection) -> sqlite3.Row | None:
    """The newest open order. If none, the newest finished one, so a result stays on screen."""
    query = (
        "SELECT m.*, a.label AS asker_label FROM mandates m "
        "LEFT JOIN members a ON a.member_id = m.asker_id "
        "WHERE m.state != ? {extra} ORDER BY m.created_at DESC, m.rowid DESC LIMIT 1"
    )
    marks = ", ".join("?" for _ in OPEN_STATES)
    row = conn.execute(
        query.format(extra=f"AND m.state IN ({marks})"),  # noqa: S608
        (State.HELD.value, *sorted(OPEN_STATES)),
    ).fetchone()
    if row is None:
        row = conn.execute(query.format(extra=""), (State.HELD.value,)).fetchone()
    return row


def _items(row: sqlite3.Row) -> list[dict[str, Any]]:
    quote = _data(row["quote_json"])
    lines = quote.get("lines")
    if not isinstance(lines, list):
        return []
    out = []
    for line in lines:
        if not isinstance(line, dict):
            continue
        qty = line.get("qty")
        out.append(
            {
                "name": _str(line.get("name")) or "",
                "pack": _str(line.get("pack")) or "",
                "qty": qty if isinstance(qty, int) and not isinstance(qty, bool) else None,
            }
        )
    return out


def _timeline(state: str, visited: set[str]) -> list[dict[str, str]]:
    steps = []
    for step in TIMELINE:
        if step.value == state:
            status = "done" if step is State.PAID else "current"
        elif step.value in visited:
            status = "done"
        else:
            status = "todo"
        steps.append({"state": step.value, "status": status})
    return steps


def _checks(state: str, blocked: str | None, committed: bool) -> list[dict[str, str]]:
    """pass, fail, skip (did not run), or wait (not run yet)."""
    if committed:
        statuses = ["pass"] * len(CHECKS)
    elif blocked is not None:
        failed = REASON_CHECK.get(blocked)
        statuses, seen = [], False
        for name, _, _ in CHECKS:
            if failed is None:
                statuses.append("skip")  # a store or internal error: blocked before the end
            elif seen:
                statuses.append("skip")
            elif name == failed:
                statuses.append("fail")
                seen = True
            else:
                statuses.append("pass")
    else:
        statuses = ["wait"] * len(CHECKS)
    return [
        {"check": name, "label": label, "means": means, "status": status}
        for (name, label, means), status in zip(CHECKS, statuses, strict=True)
    ]


def _order(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    events = conn.execute(
        "SELECT event, data_json FROM audit_log WHERE mandate_id = ? ORDER BY seq",
        (row["id"],),
    ).fetchall()
    visited: set[str] = set()
    left_from: str | None = None
    blocked: str | None = None
    checkout_calls = 0
    for event in events:
        data = _data(event["data_json"])
        start, end = _str(data.get("from")), _str(data.get("to"))
        if start:
            visited.add(start)
        if end:
            visited.add(end)
        if end == row["state"]:
            left_from = start
        if event["event"] == "committing":
            checkout_calls += 1  # the single move before the one checkout call, never retried
        elif event["event"] == "blocked":
            blocked = _str(data.get("reason")) or "unknown"
    state = row["state"]
    on_path = any(step.value == state for step in TIMELINE)
    return {
        "asker": row["asker_label"] or "",
        "state": state,
        "items": _items(row),
        "total": money(row["total_paise"]),
        "ceiling": money(row["max_total_paise"]),
        "timeline": _timeline(state, visited),
        "ended_off_path": None if on_path else {"state": state, "after": left_from},
        "checks_ran": state in CHECKED_FROM,
        "checks": _checks(state, blocked, checkout_calls > 0),
        "blocked_reason": blocked,
        # The sentence the bot sent both people, from messages.py. Fixed text, no data.
        "blocked_text": BLOCKED.get(blocked or "", {}).get("en"),
        "checkout_calls": checkout_calls,
    }


def _events(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT a.ts, a.event, a.data_json, m.state AS m_state, k.label AS asker_label "
        "FROM audit_log a LEFT JOIN mandates m ON m.id = a.mandate_id "
        "LEFT JOIN members k ON k.member_id = m.asker_id "
        "ORDER BY a.seq DESC LIMIT ?",
        (EVENT_ROWS,),
    ).fetchall()
    out = []
    for row in rows:
        data = _data(row["data_json"])
        reason = _str(data.get("reason"))
        out.append(
            {
                "time": _when(row["ts"]),
                "event": row["event"],
                "from": _str(data.get("from")),
                "to": _str(data.get("to")),
                "reason": reason if reason in REASON_CHECK or reason in _OTHER_REASONS else None,
                "asker": row["asker_label"],
            }
        )
    return out


def snapshot(conn: sqlite3.Connection | None) -> dict[str, Any]:
    """Everything the screen shows, as an allowlist. No order yet: `order` is None."""
    empty = {"order": None, "queued": 0, "events": []}
    if conn is None:
        return empty
    try:
        has_tables = conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' "
            "AND name IN ('mandates', 'members', 'audit_log')"
        ).fetchone()[0]
        if has_tables < 3:
            return empty
        row = _pick_order(conn)
        queued = conn.execute(
            "SELECT COUNT(*) FROM mandates WHERE state = ?", (State.HELD.value,)
        ).fetchone()[0]
        return {
            "order": _order(conn, row) if row is not None else None,
            "queued": queued,
            "events": _events(conn),
        }
    except sqlite3.Error:
        return empty | {"error": "database not readable yet"}


# ----- the server -----------------------------------------------------------------------------


def local_only(request: Request, port: int) -> bool:
    """Loopback client, loopback server, loopback Host, and no sign of a proxy or tunnel."""
    client = request.client.host if request.client else ""
    server = request.scope.get("server") or ("", 0)
    if client not in LOOPBACK_CLIENTS or server[0] != HOST:
        return False
    if request.headers.get("host", "") not in {f"{HOST}:{port}", f"localhost:{port}"}:
        return False
    return not any(name in request.headers for name in TUNNEL_HEADERS)


def _forbidden() -> Response:
    return JSONResponse({"detail": "forbidden"}, status_code=403, headers=HEADERS)


def create_judge_app(db_path: str | Path, *, port: int) -> Starlette:
    """GET only. Files are read once, here. The database is opened read-only on each poll."""
    files = {path: ((STATIC / name).read_bytes(), kind) for path, (name, kind) in ASSETS.items()}

    def asset(path: str):
        body, kind = files[path]

        async def serve(request: Request) -> Response:
            if not local_only(request, port):
                return _forbidden()
            return Response(body, media_type=kind, headers=HEADERS)

        return serve

    async def state(request: Request) -> Response:
        if not local_only(request, port):
            return _forbidden()
        try:
            conn = open_readonly(db_path)
        except sqlite3.Error:
            conn = None
        try:
            data = snapshot(conn)
        finally:
            if conn is not None:
                conn.close()
        return JSONResponse(data, headers=HEADERS)

    routes = [Route(path, asset(path), methods=["GET"]) for path in files]
    routes.append(Route("/state.json", state, methods=["GET"]))
    return Starlette(routes=routes)


def run_judge(db_path: str | Path, *, host: str = HOST, port: int) -> None:
    """Refuses any host but 127.0.0.1 before anything listens."""
    check_host(host)
    import uvicorn

    app = create_judge_app(db_path, port=port)
    uvicorn.run(app, host=host, port=port, access_log=False, workers=1)


def main() -> None:
    from ordr.config import Settings

    settings = Settings()
    run_judge(settings.db_path, port=settings.judge_port)


if __name__ == "__main__":
    main()
