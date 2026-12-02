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
CADENCE_OPTIONS = ("daily", "weekdays", "off")
TIME_OPTIONS = (7, 8, 18)
# A routine's nudge may go from its hour until this many hours later, once a day. A gate that
# was down or busy at the exact hour still sends it (before 2 Dec it had to be that hour).
ROUTINE_WINDOW_HOURS = 3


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
        actions.register_prompt(PromptKind.DAILY_MENU, self._menu_press)
        actions.register_prompt(PromptKind.DAILY_SCHEDULE, self._schedule_press)
        actions.register_prompt(PromptKind.DAILY_TIME, self._time_press)
        actions.register_prompt(PromptKind.DAILY_SAVE, self._save_press)

    def _now(self) -> datetime:
        return self.actions.gate.clock()

    @staticmethod
    def _day_ist(now: datetime) -> str:
        return now.astimezone(IST).strftime("%Y-%m-%d")

    def _routine_or_memory_items(
        self, conn: sqlite3.Connection, member_id: str
    ) -> list[dict[str, Any]]:
        routine = gdb.get_daily_routine(conn, member_id)
        if routine is not None and routine["cadence"] != "off":
            saved = json.loads(routine["items_json"])
            if isinstance(saved, list) and saved:
                return saved[:NUDGE_MAX_ITEMS]
        return gdb.memory_items_for(conn, member_id, limit=NUDGE_MAX_ITEMS)

    def _send_one(
        self, conn: sqlite3.Connection, member: sqlite3.Row, now: datetime, *, manual: bool
    ) -> bool:
        if not gdb.is_active(member) or member["role"] != Role.PARENT.value:
            return False
        member_id = member["member_id"]
        items = self._routine_or_memory_items(conn, member_id)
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
        """Send at most one morning/scheduled nudge per active asker."""
        from ordr.gate.actions import _open_mandates

        now = self._now()
        ist_now = now.astimezone(IST)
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
                    routine = gdb.get_daily_routine(conn, member_id)
                    if routine is not None:
                        if routine["cadence"] == "off":
                            continue
                        if routine["cadence"] == "weekdays" and ist_now.weekday() >= 5:
                            continue
                        start = routine["hour_ist"]
                        if not start <= ist_now.hour < start + ROUTINE_WINDOW_HOURS:
                            continue
                    elif not (NUDGE_START_HOUR_IST <= ist_now.hour < NUDGE_END_HOUR_IST):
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
            return "nudge_yes", {"_nudge_order": (member_id, items, False)}
        if action is Action.NUDGE_ADD:
            items = json.loads(prompt["payload_json"]).get("items")
            if not isinstance(items, list) or not items:
                raise _refuse("not_found")
            return "nudge_add", {"_nudge_order": (member_id, items, True)}
        raise _refuse("not_found")

    def ask_daily(self, number: str) -> dict[str, Any]:
        """Show the asker's custom daily routine (or offer to save from item memory)."""
        member = gdb.member_for_number(self.db.conn(), number)
        if gdb.is_active(member) and member["role"] == Role.KID.value:
            return self.actions.approver_settings.ask_routines(number)
        if not gdb.is_active(member) or member["role"] != Role.PARENT.value:
            return {"ok": False, "code": "not_found"}
        me = member["member_id"]
        now = self._now()
        with self.db.tx() as conn:
            routine = gdb.get_daily_routine(conn, me)
            if routine is not None:
                items = json.loads(routine["items_json"])
                names = [_display_name(i) for i in items[:NUDGE_NAMES]]
                pid = gdb.create_prompt(conn, me, PromptKind.DAILY_MENU, {}, now)
                gdb.enqueue_to(
                    conn,
                    me,
                    "daily_menu",
                    {
                        "prompt_id": pid,
                        "items": names,
                        "more": max(0, len(items) - NUDGE_NAMES),
                        "cadence": routine["cadence"],
                        "hour_ist": routine["hour_ist"],
                    },
                )
                return {"ok": True, "code": "asked"}
            mem = gdb.memory_items_for(conn, me, limit=NUDGE_MAX_ITEMS)
            if mem:
                names = [_display_name(i) for i in mem[:NUDGE_NAMES]]
                pid = gdb.create_prompt(conn, me, PromptKind.DAILY_SAVE, {"items": mem}, now)
                gdb.enqueue_to(
                    conn,
                    me,
                    "daily_confirm",
                    {"prompt_id": pid, "items": names, "more": max(0, len(mem) - NUDGE_NAMES)},
                )
                return {"ok": True, "code": "asked"}
            gdb.enqueue_to(conn, me, "daily_empty", {})
        return {"ok": True, "code": "asked"}

    def propose_daily(self, number: str, raw_items: Any) -> dict[str, Any]:
        """Validate items against the 15-min search cache (Rule 5) and send a Save prompt."""
        member = gdb.member_for_number(self.db.conn(), number)
        if not gdb.is_active(member) or member["role"] != Role.PARENT.value:
            return {"ok": False, "code": "not_found"}
        if not isinstance(raw_items, list) or not 1 <= len(raw_items) <= 6:
            return {"ok": False, "code": "bad_options"}
        now = self._now()
        from datetime import timedelta

        cutoff = gdb.iso(
            now - timedelta(minutes=self.actions.gate.policy.search_result_ttl_minutes)
        )
        hid = member["household_id"]
        me = member["member_id"]
        with self.db.tx() as conn:
            validated: list[dict[str, Any]] = []
            for raw in raw_items:
                if not isinstance(raw, dict):
                    return {"ok": False, "code": "bad_options"}
                sku, spin = raw.get("sku_id"), raw.get("spin_id")
                qty = raw.get("qty", 1)
                if (
                    not isinstance(sku, str)
                    or not isinstance(spin, str)
                    or not isinstance(qty, int)
                    or isinstance(qty, bool)
                    or not 1 <= qty <= 10
                ):
                    return {"ok": False, "code": "bad_options"}
                seen = conn.execute(
                    "SELECT payload_json FROM search_results WHERE household_id = ? "
                    "AND sku_id = ? AND spin_id = ? AND seen_at >= ?",
                    (hid, sku, spin, cutoff),
                ).fetchone()
                if seen is None:
                    return {"ok": False, "code": "item_not_from_search"}
                prod = json.loads(seen["payload_json"])
                if prod.get("in_stock") is not True:
                    return {"ok": False, "code": "out_of_stock"}
                validated.append(
                    {
                        "sku_id": sku,
                        "spin_id": spin,
                        "name": str(prod.get("name", "")),
                        "pack": str(prod.get("pack", "")),
                        "qty": qty,
                        "heard_as": str(prod.get("name", "")),
                    }
                )
            pid = gdb.create_prompt(conn, me, PromptKind.DAILY_SAVE, {"items": validated}, now)
            names = [_display_name(i) for i in validated[:NUDGE_NAMES]]
            gdb.enqueue_to(
                conn,
                me,
                "daily_confirm",
                {"prompt_id": pid, "items": names, "more": max(0, len(validated) - NUDGE_NAMES)},
            )
        return {"ok": True, "code": "asked", "prompt_id": pid}

    def _owner(
        self, conn: sqlite3.Connection, prompt: sqlite3.Row, me: str
    ) -> tuple[str, dict[str, Any]]:
        """Whose list this prompt is about, and what the presser's messages need.

        The asker's own prompts carry nothing: the list is theirs. The approver's carry `for`,
        an asker of the same household (checked again at every tap)."""
        target = json.loads(prompt["payload_json"]).get("for")
        if target is None:
            return me, {}
        presser = gdb.get_member(conn, me)
        owner = gdb.get_member(conn, target)
        if (
            not gdb.is_active(presser)
            or presser["role"] != Role.KID.value
            or not gdb.is_active(owner)
            or owner["role"] != Role.PARENT.value
            or owner["household_id"] != presser["household_id"]
        ):
            raise _refuse("not_current")
        return target, {"label": owner["label"], "_approver_label": presser["label"]}

    def _tell_owner(
        self,
        conn: sqlite3.Connection,
        owner: str,
        me: str,
        extra: dict[str, Any],
        kind: str,
        payload: dict[str, Any],
    ) -> None:
        """When the approver changed an asker's list, the asker is told who and what."""
        if owner != me:
            gdb.enqueue_to(
                conn, owner, kind, {"approver_label": extra["_approver_label"], **payload}
            )

    @staticmethod
    def _shown(extra: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in extra.items() if not k.startswith("_")}

    def _menu_press(
        self, conn: sqlite3.Connection, prompt: sqlite3.Row, me: str, action: Action, option: Any
    ) -> tuple[str, dict[str, Any]]:
        now = self._now()
        owner, extra = self._owner(conn, prompt, me)
        follow = {"for": owner} if owner != me else {}
        if action is Action.DAILY_CLEAR:
            gdb.delete_daily_routine(conn, owner, now)
            gdb.enqueue_to(conn, me, "daily_cleared", self._shown(extra))
            self._tell_owner(conn, owner, me, extra, "daily_cleared_by", {})
            return "daily_cleared", {}
        if action is Action.DAILY_SCHEDULE:
            pid = gdb.create_prompt(conn, me, PromptKind.DAILY_SCHEDULE, follow, now)
            gdb.enqueue_to(conn, me, "daily_pick_cadence", {"prompt_id": pid, **self._shown(extra)})
            return "asked", {}
        if action is Action.DAILY_TIME:
            pid = gdb.create_prompt(conn, me, PromptKind.DAILY_TIME, follow, now)
            gdb.enqueue_to(conn, me, "daily_pick_time", {"prompt_id": pid, **self._shown(extra)})
            return "asked", {}
        raise _refuse("not_found")

    def _schedule_press(
        self, conn: sqlite3.Connection, prompt: sqlite3.Row, me: str, action: Action, option: Any
    ) -> tuple[str, dict[str, Any]]:
        if not isinstance(option, int) or not 0 <= option < len(CADENCE_OPTIONS):
            raise _refuse("not_found")
        owner, extra = self._owner(conn, prompt, me)
        routine = gdb.get_daily_routine(conn, owner)
        if routine is None:
            raise _refuse("not_current")
        cadence = CADENCE_OPTIONS[option]
        gdb.upsert_daily_routine(
            conn,
            member_id=owner,
            household_id=routine["household_id"],
            items=json.loads(routine["items_json"]),
            cadence=cadence,
            hour_ist=routine["hour_ist"],
            now=self._now(),
        )
        saved = {"cadence": cadence, "hour_ist": routine["hour_ist"]}
        gdb.enqueue_to(conn, me, "daily_saved", {**saved, **self._shown(extra)})
        self._tell_owner(conn, owner, me, extra, "daily_changed_by", saved)
        return "daily_updated", {}

    def _time_press(
        self, conn: sqlite3.Connection, prompt: sqlite3.Row, me: str, action: Action, option: Any
    ) -> tuple[str, dict[str, Any]]:
        if not isinstance(option, int) or not 0 <= option < len(TIME_OPTIONS):
            raise _refuse("not_found")
        owner, extra = self._owner(conn, prompt, me)
        routine = gdb.get_daily_routine(conn, owner)
        if routine is None:
            raise _refuse("not_current")
        hour = TIME_OPTIONS[option]
        gdb.upsert_daily_routine(
            conn,
            member_id=owner,
            household_id=routine["household_id"],
            items=json.loads(routine["items_json"]),
            cadence=routine["cadence"],
            hour_ist=hour,
            now=self._now(),
        )
        saved = {"cadence": routine["cadence"], "hour_ist": hour}
        gdb.enqueue_to(conn, me, "daily_saved", {**saved, **self._shown(extra)})
        self._tell_owner(conn, owner, me, extra, "daily_changed_by", saved)
        return "daily_updated", {}

    def _save_press(
        self, conn: sqlite3.Connection, prompt: sqlite3.Row, me: str, action: Action, option: Any
    ) -> tuple[str, dict[str, Any]]:
        if action is Action.DAILY_CANCEL:
            gdb.enqueue_to(conn, me, "kept", {})
            return "daily_cancelled", {}
        if action is Action.DAILY_SAVE:
            items = json.loads(prompt["payload_json"]).get("items") or []
            member = gdb.get_member(conn, me)
            if not items or member is None:
                raise _refuse("not_found")
            existing = gdb.get_daily_routine(conn, me)
            cadence = existing["cadence"] if existing and existing["cadence"] != "off" else "daily"
            hour = existing["hour_ist"] if existing else 8
            gdb.upsert_daily_routine(
                conn,
                member_id=me,
                household_id=member["household_id"],
                items=items,
                cadence=cadence,
                hour_ist=hour,
                now=self._now(),
            )
            gdb.enqueue_to(conn, me, "daily_saved", {"cadence": cadence, "hour_ist": hour})
            return "daily_saved", {}
        raise _refuse("not_found")

    async def build_order(
        self, member_id: str, items: list[dict[str, Any]], *, open_add: bool = False
    ) -> dict[str, Any]:
        """After Yes or Add more commits: re-search every item fresh (rule 5) and call normal
        prepare_order. If `open_add` is True, also open the 10-min Add item window immediately."""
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
        mandate_id = out.get("mandate_id")
        if isinstance(mandate_id, str) and mandate_id:
            if open_add:
                await self.actions._add_more(mandate_id, member_id)
                return {"mandate_id": mandate_id, "adding": True}
            return {"mandate_id": mandate_id}
        return {}

    def _tell_unavailable(self, member_id: str) -> None:
        with self.db.tx() as conn:
            gdb.enqueue_to(conn, member_id, "nudge_unavailable", {})
