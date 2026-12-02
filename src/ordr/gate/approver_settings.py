"""The approver's settings menu: caps, reminder, emergency cash, and the askers' daily lists.

"settings" (or "limits") from the approver shows every value and a list to tap. Taps only
(rule 2): a tap picks a setting, a second tap picks one of the fixed values in
`gate.limits.PRESETS`. Nothing is typed and nothing goes through the model.

- Only the household's primary approver (the store account holder, who pays) changes money
  settings. A backup approver can see them.
- Daily lists: the approver picks an asker, then gets the same Schedule / Time / Clear buttons
  the asker has (`DailyNudge`), on prompts that carry `for` = that asker. The asker is told
  what changed. The approver never adds items: those come from the asker's own words and a
  fresh store search (rule 5).
"""

import json
import sqlite3
from typing import TYPE_CHECKING, Any

from ordr.contracts import Action, PromptKind, Role
from ordr.gate import db as gdb
from ordr.gate import limits

if TYPE_CHECKING:
    from ordr.gate.actions import Actions

ROUTINES_KEY = "routines"
MENU_KEYS = (*limits.SETTING_KEYS, ROUTINES_KEY)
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


class ApproverSettings:
    def __init__(self, actions: "Actions") -> None:
        self.actions = actions
        self.db = actions.db
        actions.register_prompt(PromptKind.SETTINGS, self._pick_press)
        actions.register_prompt(PromptKind.SETTING_VALUE, self._value_press)
        actions.register_prompt(PromptKind.ROUTINES, self._asker_press)

    @property
    def policy(self):  # noqa: ANN201
        return self.actions.gate.policy

    def _now(self):  # noqa: ANN202
        return self.actions.gate.clock()

    def payload(self, conn: sqlite3.Connection, household_id: str) -> dict[str, Any]:
        """Extra "my settings" lines for an approver: every limit, as it is now."""
        caps = limits.limits_for(conn, self.policy, household_id)
        return {
            "order_cap": caps.per_order_cap_paise,
            "day_cap": caps.daily_cap_paise,
            "month_cap": caps.monthly_cap_paise,
            "reminder": caps.approver_reminder_minutes,
            "cod_cap": caps.emergency_cod_cap_paise,
        }

    def send_menu(self, conn: sqlite3.Connection, approver: sqlite3.Row) -> None:
        """The tap list after "my settings". Call inside the same transaction."""
        keys = list(MENU_KEYS)
        pid = gdb.create_prompt(
            conn, approver["member_id"], PromptKind.SETTINGS, {"keys": keys}, self._now()
        )
        gdb.enqueue_to(
            conn, approver["member_id"], "settings_menu", {"prompt_id": pid, "keys": keys}
        )

    def send_routines(self, conn: sqlite3.Connection, approver: sqlite3.Row) -> None:
        """Every asker's daily list, and a tap per asker. Call inside a transaction."""
        me = approver["member_id"]
        askers = [a for a in gdb.askers_of(conn, approver["household_id"]) if gdb.is_active(a)]
        if not askers:
            gdb.enqueue_to(conn, me, "routines_none", {})
            return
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

    def ask_routines(self, number: str) -> dict[str, Any]:
        """ "daily" or "daily lists" from an approver."""
        member = gdb.member_for_number(self.db.conn(), number)
        if not gdb.is_active(member) or member["role"] != Role.KID.value:
            return {"ok": False, "code": "not_found"}
        with self.db.tx() as conn:
            self.send_routines(conn, member)
        return {"ok": True, "code": "asked"}

    # ----- presses ----------------------------------------------------------------------

    def _approver(self, conn: sqlite3.Connection, me: str) -> sqlite3.Row:
        member = gdb.get_member(conn, me)
        if not gdb.is_active(member) or member["role"] != Role.KID.value:
            raise _refuse("not_found")
        return member

    def _pick_press(
        self, conn: sqlite3.Connection, prompt: sqlite3.Row, me: str, action: Action, option: Any
    ) -> tuple[str, dict[str, Any]]:
        member = self._approver(conn, me)
        keys = json.loads(prompt["payload_json"]).get("keys") or []
        if not isinstance(option, int) or not 0 <= option < len(keys):
            raise _refuse("not_found")
        key = keys[option]
        if key == ROUTINES_KEY:
            self.send_routines(conn, member)
            return "asked", {}
        if key not in limits.SETTING_KEYS:
            raise _refuse("not_found")
        primary = gdb.approver_of(conn, member["household_id"])
        if primary is None or primary["member_id"] != me:
            # The store account holder's money: their taps only. A backup approver is told.
            gdb.enqueue_to(
                conn,
                me,
                "setting_primary_only",
                {"approver_label": primary["label"] if primary else ""},
            )
            return "asked", {}
        values = limits.options(self.policy, key)
        current = limits.limits_for(conn, self.policy, member["household_id"]).get(key)
        pid = gdb.create_prompt(
            conn, me, PromptKind.SETTING_VALUE, {"key": key, "values": values}, self._now()
        )
        gdb.enqueue_to(
            conn,
            me,
            "setting_values",
            {"prompt_id": pid, "key": key, "values": values, "current": current},
        )
        return "asked", {}

    def _value_press(
        self, conn: sqlite3.Connection, prompt: sqlite3.Row, me: str, action: Action, option: Any
    ) -> tuple[str, dict[str, Any]]:
        member = self._approver(conn, me)
        primary = gdb.approver_of(conn, member["household_id"])
        if primary is None or primary["member_id"] != me:
            raise _refuse("not_allowed")  # the store account holder's money, their taps only
        data = json.loads(prompt["payload_json"])
        key, values = data.get("key"), data.get("values") or []
        if not isinstance(option, int) or not 0 <= option < len(values):
            raise _refuse("not_found")
        value = values[option]
        if not limits.valid(self.policy, key, value):
            raise _refuse("not_found")
        limits.set_value(
            conn,
            self.policy,
            household_id=member["household_id"],
            member_id=me,
            key=key,
            value=value,
            now=self._now(),
        )
        gdb.enqueue_to(conn, me, "setting_saved", {"key": key, "value": value})
        return "setting_saved", {}

    def _asker_press(
        self, conn: sqlite3.Connection, prompt: sqlite3.Row, me: str, action: Action, option: Any
    ) -> tuple[str, dict[str, Any]]:
        member = self._approver(conn, me)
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
