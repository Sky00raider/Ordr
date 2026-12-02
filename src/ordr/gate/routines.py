"""The approver's view of the askers' daily lists (PRD v1.5 s. 9E).

"daily" (or "daily lists") from the approver lists every asker's daily list with one tap per
asker. The tap shows that asker's Schedule / Time / Clear buttons (`DailyNudge`), on prompts
that carry `for` = that asker, checked again at every tap. The asker is told what changed.
The approver never adds items: those come from the asker's own words and a fresh store search
(rule 5). Taps only (rule 2).
"""

import json
import sqlite3
from typing import TYPE_CHECKING, Any

from ordr.contracts import Action, PromptKind, Role
from ordr.gate import db as gdb

if TYPE_CHECKING:
    from ordr.gate.actions import Actions

NAMES_SHOWN = 3


def _refuse(code: str) -> Exception:
    from ordr.gate.actions import PromptRefused

    return PromptRefused(code)


def routine_view(routine: sqlite3.Row) -> dict[str, Any]:
    """The asker's saved list as names for a message (never IDs)."""
    from ordr.gate.nudge import _display_name

    items = json.loads(routine["items_json"])
    return {
        "items": [_display_name(i) for i in items[:NAMES_SHOWN]],
        "more": max(0, len(items) - NAMES_SHOWN),
        "cadence": routine["cadence"],
        "hour_ist": routine["hour_ist"],
    }


class ApproverRoutines:
    def __init__(self, actions: "Actions") -> None:
        self.actions = actions
        self.db = actions.db
        actions.register_prompt(PromptKind.ROUTINES, self._asker_press)

    def _now(self):  # noqa: ANN202
        return self.actions.gate.clock()

    def ask_routines(self, number: str) -> dict[str, Any]:
        """ "daily" or "daily lists" from an approver."""
        member = gdb.member_for_number(self.db.conn(), number)
        if not gdb.is_active(member) or member["role"] != Role.KID.value:
            return {"ok": False, "code": "not_found"}
        me = member["member_id"]
        with self.db.tx() as conn:
            askers = [a for a in gdb.askers_of(conn, member["household_id"]) if gdb.is_active(a)]
            if not askers:
                gdb.enqueue_to(conn, me, "routines_none", {})
                return {"ok": True, "code": "asked"}
            shown = []
            for asker in askers:
                routine = gdb.get_daily_routine(conn, asker["member_id"])
                row: dict[str, Any] = {"label": asker["label"]}
                if routine is not None:
                    row.update(routine_view(routine))
                shown.append(row)
            pid = gdb.create_prompt(
                conn,
                me,
                PromptKind.ROUTINES,
                {"askers": [a["member_id"] for a in askers]},
                self._now(),
            )
            gdb.enqueue_to(conn, me, "routines_pick", {"prompt_id": pid, "askers": shown})
        return {"ok": True, "code": "asked"}

    def _asker_press(
        self, conn: sqlite3.Connection, prompt: sqlite3.Row, me: str, action: Action, option: Any
    ) -> tuple[str, dict[str, Any]]:
        member = gdb.get_member(conn, me)
        if not gdb.is_active(member) or member["role"] != Role.KID.value:
            raise _refuse("not_found")
        ids = json.loads(prompt["payload_json"]).get("askers") or []
        if not isinstance(option, int) or not 0 <= option < len(ids):
            raise _refuse("not_found")
        asker = gdb.get_member(conn, ids[option])
        if (
            not gdb.is_active(asker)
            or asker["role"] != Role.PARENT.value
            or asker["household_id"] != member["household_id"]
        ):
            raise _refuse("not_current")
        routine = gdb.get_daily_routine(conn, asker["member_id"])
        if routine is None:
            gdb.enqueue_to(conn, me, "routine_none_for", {"label": asker["label"]})
            return "asked", {}
        pid = gdb.create_prompt(
            conn, me, PromptKind.DAILY_MENU, {"for": asker["member_id"]}, self._now()
        )
        gdb.enqueue_to(
            conn,
            me,
            "daily_menu",
            {"prompt_id": pid, "label": asker["label"], **routine_view(routine)},
        )
        return "asked", {}
