"""Daily nudge from item memory (PRD v1.5 s. 9E, 11A smaller version).

Each morning (08:00 to 11:00 IST), or on a manual "nudge now" trigger, an active asker with
remembered items gets "Need milk and eggs today?" with Yes / Not today buttons.
- Not today: marks the prompt used and sends a short confirmation. Nothing is ordered.
- Yes: searches every remembered item fresh against the store (rule 5) and calls the normal
  `Gate.prepare_order` (normal read-back, Confirm, approver card, Approve and pay). Never a
  standing order that skips the asker or approver.
- No new tables: daily sends are recorded in `audit_log` (`daily_nudge`), so a restart never
  nudges the same asker twice in one morning.
"""

import json
import logging
import sqlite3
from datetime import datetime
from typing import TYPE_CHECKING, Any

from ordr.contracts import Action, PromptKind, Role
from ordr.gate import db as gdb
from ordr.gate.db import append_audit
from ordr.gate.service import IST, GateError, caller_for
from ordr.gate.store_client import StoreUnavailable

if TYPE_CHECKING:
    from ordr.gate.actions import Actions

log = logging.getLogger(__name__)

NUDGE_START_HOUR_IST = 8
NUDGE_END_HOUR_IST = 11
NUDGE_MAX_ITEMS = 4
NUDGE_NAMES = 3
NUDGE_EVENT = "daily_nudge"


def _refuse(code: str) -> Exception:
    from ordr.gate.actions import PromptRefused

    return PromptRefused(code)


def _display_name(item: dict[str, Any]) -> str:
    from ordr.gate.actions import choice_names

    name, _ = choice_names(item)
    return name or str(item.get("heard_as") or "").strip()


class DailyNudge:
    def __init__(self, actions: "Actions") -> None:
        self.actions = actions
        self.db = actions.db
        actions.register_prompt(PromptKind.NUDGE, self._press)

    def _now(self) -> datetime:
        return self.actions.gate.clock()

    @staticmethod
    def _day_ist(now: datetime) -> str:
        return now.astimezone(IST).strftime("%Y-%m-%d")

    def _send_one(
        self, conn: sqlite3.Connection, member: sqlite3.Row, now: datetime, *, manual: bool
    ) -> bool:
        if not gdb.is_active(member) or member["role"] != Role.PARENT.value:
            return False
        member_id = member["member_id"]
        items = gdb.memory_items_for(conn, member_id, limit=NUDGE_MAX_ITEMS)
        if not items:
            return False
        prompt_id = gdb.create_prompt(conn, member_id, PromptKind.NUDGE, {"items": items}, now)
        names = [_display_name(item) for item in items[:NUDGE_NAMES]]
        more = max(0, len(items) - NUDGE_NAMES)
        gdb.enqueue_to(
            conn, member_id, "nudge_ask", {"prompt_id": prompt_id, "items": names, "more": more}
        )
        append_audit(
            conn,
            member["household_id"],
            None,
            NUDGE_EVENT,
            {
                "member_id": member_id,
                "day": self._day_ist(now),
                "prompt_id": prompt_id,
                "manual": manual,
            },
            now,
        )
        return True

    def sweep(self) -> list[str]:
        """Send at most one morning nudge per active asker with item memory."""
        from ordr.gate.actions import _open_mandates

        now = self._now()
        ist_now = now.astimezone(IST)
        if not (NUDGE_START_HOUR_IST <= ist_now.hour < NUDGE_END_HOUR_IST):
            return []
        day = self._day_ist(now)
        sent: list[str] = []
        for asker in gdb.active_askers(self.db.conn()):
            member_id = asker["member_id"]
            try:
                with self.db.tx() as conn:
                    fresh = gdb.get_member(conn, member_id)
                    if fresh is None or gdb.nudged_on(conn, member_id, day):
                        continue
                    if _open_mandates(conn, member_id):
                        continue
                    if self._send_one(conn, fresh, now, manual=False):
                        sent.append(member_id)
            except Exception as exc:  # no details: could hold a label
                log.error("daily nudge sweep failed: %s", type(exc).__name__)
        return sent

    def nudge_now(self, number: str | None = None) -> dict[str, Any]:
        """Manual trigger for console or demo. Works at any hour."""
        now = self._now()
        if number is not None:
            member = gdb.member_for_number(self.db.conn(), number)
            if not gdb.is_active(member) or member["role"] != Role.PARENT.value:
                return {"ok": False, "code": "not_found", "count": 0}
            with self.db.tx() as conn:
                sent = self._send_one(conn, member, now, manual=True)
            if not sent:
                return {"ok": False, "code": "no_memory", "count": 0}
            return {"ok": True, "code": "nudged", "count": 1}
        count = 0
        for asker in gdb.active_askers(self.db.conn()):
            with self.db.tx() as conn:
                fresh = gdb.get_member(conn, asker["member_id"])
                if fresh is not None and self._send_one(conn, fresh, now, manual=True):
                    count += 1
        return {"ok": count > 0, "code": "nudged" if count else "no_memory", "count": count}

    def _press(
        self,
        conn: sqlite3.Connection,
        prompt: sqlite3.Row,
        member_id: str,
        action: Action,
        option: Any,
    ) -> tuple[str, dict[str, Any]]:
        member = gdb.get_member(conn, member_id)
        if member is None or member["role"] != Role.PARENT.value:
            raise _refuse("not_found")
        if action is Action.NUDGE_NO:
            gdb.enqueue_to(conn, member_id, "nudge_no", {})
            return "nudge_declined", {}
        if action is Action.NUDGE_YES:
            items = json.loads(prompt["payload_json"]).get("items")
            if not isinstance(items, list) or not items:
                raise _refuse("not_found")
            return "nudge_yes", {"_nudge_order": (member_id, items)}
        raise _refuse("not_found")

    async def build_order(self, member_id: str, items: list[dict[str, Any]]) -> dict[str, Any]:
        """After Yes commits: re-search every item fresh (rule 5) and call normal prepare_order."""
        member = gdb.get_member(self.db.conn(), member_id)
        if not gdb.is_active(member) or member["role"] != Role.PARENT.value:
            return {}
        caller = caller_for(member)
        household = self.actions.gate._household(self.db.conn(), caller)
        try:
            for item in items:
                product, _ = await self.actions.gate._find_again(household, item)
                if product is None:
                    self._tell_unavailable(member_id)
                    return {}
            request_items = [
                {
                    "sku_id": item["sku_id"],
                    "spin_id": item["spin_id"],
                    "qty": int(item["qty"]),
                    "heard_as": str(item.get("heard_as", "")),
                }
                for item in items
            ]
            out = await self.actions.gate.prepare_order(caller, request_items, merge_add=False)
        except (StoreUnavailable, GateError):
            self._tell_unavailable(member_id)
            return {}
        return {"mandate_id": out["mandate_id"]} if isinstance(out.get("mandate_id"), str) else {}

    def _tell_unavailable(self, member_id: str) -> None:
        with self.db.tx() as conn:
            gdb.enqueue_to(conn, member_id, "nudge_unavailable", {})
