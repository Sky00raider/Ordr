"""Ordr's order flow, for the observability dashboard. Read-only, counts only.

Everything comes from the gate's own database (DB_PATH), opened read-only: the `audit_log`
row every state change writes ({"from", "to", ...}) and the `mandates` table as it is now.
No names, numbers, items or amounts leave this module: only counts, durations and the fixed
reason codes the gate writes (cart_changed, over_cap, ...).
"""

from __future__ import annotations

import json
import sqlite3
import statistics
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from ordr.contracts import State
from ordr.gate.db import MAX_HELD, OPEN_STATES

# The happy path, in order. A mandate counts at a step once its audit log shows the move.
FUNNEL = (
    ("created", "Asked"),
    (State.PREPARED.value, "Read back"),
    (State.PARENT_CONFIRMED.value, "Asker confirmed"),
    (State.APPROVED.value, "Approved"),
    (State.PLACED_PENDING_PAYMENT.value, "Order placed"),
    (State.PAID.value, "Paid"),
)
# Ends that are not PAID, and what they mean on the dashboard.
OTHER_ENDS = {
    State.REJECTED.value: "Rejected by approver",
    State.ABORTED.value: "Stopped or refused before approval",
    State.EXPIRED.value: "Expired",
    State.BLOCKED.value: "Blocked by the gate after approval",
    State.UNPAID.value: "Not paid",
    State.NEEDS_REVIEW.value: "Needs review",
    State.HANDED_OFF.value: "Handed off to the store app",
}
REFUSAL_STATES = {State.BLOCKED.value, State.ABORTED.value}
CODE_MAX = 40


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _when(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC)


def open_readonly(path: str | Path) -> sqlite3.Connection | None:
    """The gate's database, read-only. None if it does not exist yet."""
    path = Path(path)
    if not path.exists():
        return None
    con = sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True, timeout=2.0)
    con.row_factory = sqlite3.Row
    return con


def _code(data: dict) -> str:
    """The fixed code of a refusal: `reason` for a block, `code` for an abort."""
    value = data.get("code") or data.get("reason") or "unknown"
    return str(value)[:CODE_MAX]


def _seconds(values: list[float]) -> dict:
    if not values:
        return {"count": 0, "median_s": None, "max_s": None}
    return {
        "count": len(values),
        "median_s": round(statistics.median(values), 1),
        "max_s": round(max(values), 1),
    }


def order_flow(con: sqlite3.Connection, *, window_min: int, now: datetime | None = None) -> dict:
    now = now or datetime.now(UTC)
    since = _iso(now - timedelta(minutes=window_min))
    rows = con.execute(
        "SELECT ts, mandate_id, event, data_json FROM audit_log WHERE ts >= ? ORDER BY seq",
        (since,),
    ).fetchall()

    reached: dict[str, set[str]] = {step: set() for step, _ in FUNNEL}
    first_at: dict[tuple[str, str], datetime] = {}
    ends: dict[str, set[str]] = {state: set() for state in OTHER_ENDS}
    refusals: dict[str, int] = {}
    arrivals = {"all_ok": 0, "problem": 0}
    for row in rows:
        mandate, event = row["mandate_id"], row["event"]
        try:
            data = json.loads(row["data_json"])
        except ValueError:
            data = {}
        if event == "arrival_ok":
            arrivals["all_ok"] += 1
        elif event == "problem_noted":
            arrivals["problem"] += 1
        if not mandate:
            continue
        to = data.get("to") if isinstance(data, dict) else None
        if event == "mandate_created":
            reached["created"].add(mandate)
            if isinstance(data, dict) and data.get("state") in reached:
                to = data["state"]
        if to is None:
            continue
        if to in reached:
            reached[to].add(mandate)
        if to in ends:
            ends[to].add(mandate)
        if to in REFUSAL_STATES and isinstance(data, dict):
            code = _code(data)
            refusals[code] = refusals.get(code, 0) + 1
        first_at.setdefault((mandate, to), _when(row["ts"]))

    # A mandate further down the path passed every step before it, even if an earlier move
    # happened before the window started.
    steps = [step for step, _ in FUNNEL]
    for i in range(len(steps) - 1, 0, -1):
        reached[steps[i - 1]] |= reached[steps[i]]
    funnel = []
    previous = None
    for step, label in FUNNEL:
        count = len(reached[step])
        funnel.append(
            {
                "step": step,
                "label": label,
                "count": count,
                "of_previous": round(100.0 * count / previous, 1) if previous else None,
            }
        )
        previous = count

    def gaps(a: str, b: str) -> list[float]:
        out = []
        for (mandate, to), at in first_at.items():
            if to == b and (mandate, a) in first_at:
                out.append((at - first_at[(mandate, a)]).total_seconds())
        return out

    open_marks = ", ".join("?" for _ in OPEN_STATES)
    open_now = con.execute(
        f"SELECT COUNT(*) FROM mandates WHERE state IN ({open_marks})",  # noqa: S608
        [s.value for s in OPEN_STATES],
    ).fetchone()[0]
    held = con.execute(
        "SELECT store_account, COUNT(*) AS n FROM mandates WHERE state = ? GROUP BY store_account",
        (State.HELD.value,),
    ).fetchall()
    review_open = con.execute(
        "SELECT COUNT(*) FROM mandates WHERE state = ? AND reviewed_at IS NULL",
        (State.NEEDS_REVIEW.value,),
    ).fetchone()[0]
    waiting = [
        r["id"]
        for r in con.execute(
            "SELECT id FROM mandates WHERE state = ?", (State.PARENT_CONFIRMED.value,)
        )
    ]
    waits = []
    for mandate in waiting:  # since its latest move to PARENT_CONFIRMED (a Change resets it)
        for r in con.execute(
            "SELECT ts, data_json FROM audit_log WHERE mandate_id = ? ORDER BY seq DESC",
            (mandate,),
        ):
            try:
                to = json.loads(r["data_json"]).get("to")
            except (ValueError, AttributeError):
                to = None
            if to == State.PARENT_CONFIRMED.value:
                waits.append((now - _when(r["ts"])).total_seconds())
                break
    oldest_wait = max(waits, default=None)
    unsent = con.execute("SELECT COUNT(*) FROM outbox WHERE sent_at IS NULL").fetchone()[0]

    return {
        "available": True,
        "funnel": funnel,
        "ends": [
            {"state": state, "label": label, "count": len(ends[state])}
            for state, label in OTHER_ENDS.items()
            if ends[state]
        ],
        "refusals": [
            {"code": code, "count": n} for code, n in sorted(refusals.items(), key=lambda x: -x[1])
        ],
        "confirm_to_approve": _seconds(gaps(State.PARENT_CONFIRMED.value, State.APPROVED.value)),
        "approve_to_paid": _seconds(gaps(State.APPROVED.value, State.PAID.value)),
        "now": {
            "open_orders": open_now,
            "waiting_for_approver": len(waiting),
            "oldest_wait_s": round(oldest_wait, 1) if oldest_wait is not None else None,
            "queue_max": max((r["n"] for r in held), default=0),
            "queue_total": sum(r["n"] for r in held),
            "queue_limit": MAX_HELD,
            "needs_review": review_open,
            "outbox_unsent": unsent,
        },
        "arrivals": arrivals,
    }


def read_flow(path: str | Path, *, window_min: int) -> dict:
    """order_flow on the gate's database, or {"available": False} if there is none yet."""
    try:
        con = open_readonly(path)
    except sqlite3.Error:
        con = None
    if con is None:
        return {"available": False}
    try:
        return order_flow(con, window_min=window_min)
    except sqlite3.Error as exc:  # tables not made yet, or a write in progress
        return {"available": False, "error": type(exc).__name__}
    finally:
        con.close()


def prometheus_lines(flow: dict) -> list[str]:
    if not flow.get("available"):
        return []
    lines = [
        "# HELP ordr_funnel Orders reaching each step, last 5 minutes.",
        "# TYPE ordr_funnel gauge",
    ]
    lines += [f'ordr_funnel{{step="{s["step"]}"}} {s["count"]}' for s in flow["funnel"]]
    lines += [
        "# HELP ordr_refusals Gate refusals by code, last 5 minutes.",
        "# TYPE ordr_refusals gauge",
    ]
    lines += [f'ordr_refusals{{code="{r["code"]}"}} {r["count"]}' for r in flow["refusals"]]
    now: dict[str, Any] = flow["now"]
    lines += ["# HELP ordr_now Order state right now.", "# TYPE ordr_now gauge"]
    for key in (
        "open_orders",
        "waiting_for_approver",
        "queue_total",
        "needs_review",
        "outbox_unsent",
    ):
        lines.append(f'ordr_now{{what="{key}"}} {now[key]}')
    return lines
