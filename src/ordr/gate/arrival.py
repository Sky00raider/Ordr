"""After delivery: "Did everything arrive?" and problem reports (PRD v1.5 s. 9D).

Code only, never the model. Every press is a prompt press, checked in one place
(`Actions._prompt_press`, rule 6): the prompt's own member, unused, unexpired, newest, right kind.

- The check: `sweep` sends "Did everything arrive?" (All OK / Problem) to the asker once,
  `arrival_check_minutes` after the store said DELIVERED. Never for a self-order (the approver's
  own AI made it), never for an order that was not paid and delivered, never to a removed asker.
- "problem" / "ಸಮಸ್ಯೆ" from an asker (`ask_problem`) opens the same report for their latest order
  delivered in the last 48 h.
- All OK: the approver is told, and the asker's item memory is saved now.
- Problem: which item (one option per order line, from the saved quote), then what is wrong
  (PROBLEM_REASONS), then a 5 minute window: the first of Send, a voice note (`note`, text from
  the bot's speech-to-text) or a photo sends the report. If the 5 minutes pass, the sweep sends
  it as it is. The approver gets the report with a link to the store app's help page for that
  order (a link, never a press) and a Noted button.
- Item memory is saved once per order: on All OK, or 24 h after the check with no All OK, or at
  delivery for a self-order. Never for an item reported as a problem, and a problem reported
  later deletes that product from the asker's memory.
- The audit log has the check, All OK, each problem (item and reason only) and Noted. Never the
  voice note's text, never the photo. The photo is not even seen here: the bot keeps it in
  memory under a random token and forwards it next to the report.
- Ordr files no complaint, asks for no refund, cancels nothing and calls no store tool here.
"""

import json
import logging
import re
import sqlite3
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlsplit

from ordr.contracts import MAX_OPTIONS, PROBLEM_REASONS, Action, PromptKind, Role, State
from ordr.gate import db as gdb
from ordr.gate.db import append_audit
from ordr.gate.messages import ARRIVAL_NAMES, MAX_NOTE, store_url_problem
from ordr.untrusted import note_problem, strip_invisible

if TYPE_CHECKING:
    from ordr.gate.actions import Actions

log = logging.getLogger(__name__)

PROBLEM_WINDOW = timedelta(hours=48)  # "problem" finds an order delivered this recently
# A newer paid order not delivered yet: "problem" answers with its tracking instead.
ON_THE_WAY = timedelta(hours=3)
CHECK_WINDOW = timedelta(hours=48)  # an older delivery never gets a check (after a restart)
MEMORY_AFTER = timedelta(hours=24)  # no All OK this long after the check: memory is saved
SEND_LATE = timedelta(hours=24)  # an unsent report older than this is dropped, not sent
PHOTO_TOKEN = re.compile(r"[A-Za-z0-9_-]{16,64}")

# Codes a press or call here answers with. All are "did what its button says".
OK = frozenset({"all_ok", "problem_open", "problem_item", "problem_reason", "sent", "noted"})


def _refuse(code: str) -> Exception:
    from ordr.gate.actions import PromptRefused

    return PromptRefused(code)


def _lines(row: sqlite3.Row) -> list[dict[str, Any]]:
    return list(json.loads(row["quote_json"])["lines"])


def _item(line: dict[str, Any]) -> dict[str, str]:
    """An order line as the report carries it: IDs, and name and pack as the store wrote them."""
    from ordr.gate.actions import choice_names

    name, pack = choice_names(line)
    return {"sku_id": line["sku_id"], "spin_id": line["spin_id"], "name": name, "pack": pack}


class AfterDelivery:
    def __init__(self, actions: "Actions") -> None:
        self.actions = actions
        self.db = actions.db
        actions.register_prompt(PromptKind.ARRIVAL, self._arrival)
        actions.register_prompt(PromptKind.PROBLEM_ITEM, self._pick_item)
        actions.register_prompt(PromptKind.PROBLEM_REASON, self._pick_reason)
        actions.register_prompt(PromptKind.PROBLEM_SEND, self._send_press)
        actions.register_prompt(PromptKind.PROBLEM_NOTED, self._noted)

    def _now(self) -> datetime:
        return self.actions.gate.clock()

    # ----- the sweep ---------------------------------------------------------------------

    def sweep(self) -> dict[str, list[str]]:
        """Checks due, memory due, reports whose 5 minutes passed. Each order in its own
        transaction, so one failure never stops the rest. Returns what it did, for tests."""
        now = self._now()
        done: dict[str, list[str]] = {"asked": [], "remembered": [], "sent": []}
        delay = timedelta(minutes=self.actions.gate.policy.arrival_check_minutes)
        since = now - CHECK_WINDOW - MEMORY_AFTER
        for row in gdb.delivered_orders(self.db.conn(), since):
            try:
                delivered = datetime.fromisoformat(row["delivered_at"])
                if gdb.is_self_order(self.db.conn(), row["id"]):
                    if not row["remembered"] and self._remember(row["id"]):
                        done["remembered"].append(row["id"])
                elif row["asked_at"] is None:
                    if delivered + delay <= now and delivered > now - CHECK_WINDOW:
                        if self._ask(row["id"], now):
                            done["asked"].append(row["id"])
                elif not row["remembered"]:
                    asked = datetime.fromisoformat(row["asked_at"])
                    if asked + MEMORY_AFTER <= now and self._remember(row["id"]):
                        done["remembered"].append(row["id"])
            except Exception as exc:  # no details: they could hold a label
                log.error("after-delivery sweep failed: %s", type(exc).__name__)
        done["sent"] = self._send_overdue(now)
        return done

    def _ask(self, mandate_id: str, now: datetime) -> bool:
        """ "Did everything arrive?" to the asker, once per order."""
        with self.db.tx() as conn:
            row = gdb.get_mandate(conn, mandate_id)
            asker = gdb.get_member(conn, row["asker_id"])
            if (
                row["state"] != State.PAID.value
                or not gdb.is_active(asker)
                or asker["role"] != Role.PARENT.value
                or gdb.has_event(conn, mandate_id, "arrival_asked")
            ):
                return False
            prompt_id = gdb.create_prompt(
                conn, asker["member_id"], PromptKind.ARRIVAL, {"mandate_id": mandate_id}, now
            )
            lines = _lines(row)
            names = [_item(line)["name"] for line in lines[:ARRIVAL_NAMES]]
            gdb.enqueue_to(
                conn,
                asker["member_id"],
                "arrival_ask",
                {
                    "prompt_id": prompt_id,
                    "items": names,
                    "more": max(0, len(lines) - ARRIVAL_NAMES),
                },
            )
            append_audit(
                conn,
                row["household_id"],
                mandate_id,
                "arrival_asked",
                {"prompt_id": prompt_id},
                now,
            )
        return True

    def _remember(self, mandate_id: str) -> bool:
        with self.db.tx() as conn:
            return self._remember_in_tx(conn, gdb.get_mandate(conn, mandate_id), self._now())

    @staticmethod
    def _remember_in_tx(conn: sqlite3.Connection, row: sqlite3.Row, now: datetime) -> bool:
        """Save the asker's items from this delivered order, once, without problem items."""
        if gdb.has_event(conn, row["id"], "items_remembered"):
            return False
        if not gdb.is_active(gdb.get_member(conn, row["asker_id"])):
            return False  # a removed asker's memory was deleted; never write it again
        gdb.remember_items(conn, row, now, skip=gdb.problem_items(conn, row["id"]))
        return True

    def _send_overdue(self, now: datetime) -> list[str]:
        """Reports whose 5 minute window passed with no Send, voice note or photo: sent as
        they are, so the approver always hears."""
        due = (
            self.db.conn()
            .execute(
                "SELECT prompt_id FROM prompts WHERE kind = ? AND used_at IS NULL "
                "AND expires_at <= ? AND expires_at > ? ORDER BY rowid",
                (PromptKind.PROBLEM_SEND.value, gdb.iso(now), gdb.iso(now - SEND_LATE)),
            )
            .fetchall()
        )
        sent: list[str] = []
        for entry in due:
            try:
                with self.db.tx() as conn:
                    if not gdb.close_prompt(conn, entry["prompt_id"], now):
                        continue
                    prompt = conn.execute(
                        "SELECT * FROM prompts WHERE prompt_id = ?", (entry["prompt_id"],)
                    ).fetchone()
                    if not gdb.is_active(gdb.get_member(conn, prompt["member_id"])):
                        continue  # removed meanwhile: closed, nothing sent
                    self._report(conn, prompt, prompt["member_id"], now)
                sent.append(entry["prompt_id"])
            except Exception as exc:  # no details: they could hold a label
                log.error("problem report sweep failed: %s", type(exc).__name__)
        return sent

    # ----- "problem" / "ಸಮಸ್ಯೆ" ---------------------------------------------------------------

    def ask_problem(self, number: str) -> dict[str, Any]:
        """The asker's word. Their latest order delivered in the last 48 h: straight to the
        item step. None: one fixed reply. The word itself changes nothing else."""
        member = gdb.member_for_number(self.db.conn(), number)
        if not gdb.is_active(member) or member["role"] != Role.PARENT.value:
            return {"ok": False, "code": "not_found"}
        me = member["member_id"]
        now = self._now()
        with self.db.tx() as conn:
            row = gdb.latest_delivered(conn, me, now - PROBLEM_WINDOW)
            paid = gdb.latest_paid(conn, me, now, ON_THE_WAY)
            if paid is not None and (row is None or paid["id"] != row["id"]):
                # Paid but not delivered yet: the bot answers with "where is my order" instead
                # (PRD v1.5 s. 9E). Nothing is sent here.
                return {"ok": True, "code": "on_the_way"}
            if row is None:
                gdb.enqueue_to(conn, me, "problem_none", {})
            else:
                self._start_problem(conn, me, row, now)
        return {"ok": True, "code": "asked"}

    def _start_problem(
        self, conn: sqlite3.Connection, me: str, row: sqlite3.Row, now: datetime
    ) -> None:
        """Which item: one option per order line. A one-item order goes straight to the reason."""
        items = [_item(line) for line in _lines(row)]
        if len(items) == 1:
            self._ask_reason(conn, me, row["id"], items[0], now)
            return
        options = items[:MAX_OPTIONS]  # a WhatsApp list has 10 rows
        payload = {"mandate_id": row["id"], "options": options}
        prompt_id = gdb.create_prompt(conn, me, PromptKind.PROBLEM_ITEM, payload, now)
        shown = [{"name": o["name"], "pack": o["pack"]} for o in options]
        gdb.enqueue_to(conn, me, "problem_which", {"prompt_id": prompt_id, "options": shown})

    def _ask_reason(
        self, conn: sqlite3.Connection, me: str, mandate_id: str, item: dict, now: datetime
    ) -> None:
        payload = {"mandate_id": mandate_id, "item": item}
        prompt_id = gdb.create_prompt(conn, me, PromptKind.PROBLEM_REASON, payload, now)
        shown = {"name": item["name"], "pack": item["pack"]}
        gdb.enqueue_to(conn, me, "problem_why", {"prompt_id": prompt_id, "item": shown})

    # ----- presses (inside the transaction that used the prompt) --------------------------

    @staticmethod
    def _own_order(conn: sqlite3.Connection, prompt: sqlite3.Row, me: str) -> sqlite3.Row:
        """The prompt's order: still PAID and this asker's own, or the press is refused."""
        mandate_id = json.loads(prompt["payload_json"]).get("mandate_id")
        row = gdb.get_mandate(conn, mandate_id) if isinstance(mandate_id, str) else None
        if row is None or row["asker_id"] != me or row["state"] != State.PAID.value:
            raise _refuse("not_current")
        return row

    def _arrival(
        self, conn: sqlite3.Connection, prompt: sqlite3.Row, me: str, action: Action, option: Any
    ) -> tuple[str, dict[str, Any]]:
        row = self._own_order(conn, prompt, me)
        now = datetime.fromisoformat(prompt["used_at"])
        if action is Action.PROBLEM:
            self._start_problem(conn, me, row, now)
            return "problem_open", {}
        asker = gdb.get_member(conn, me)
        approver = gdb.approver_of(conn, row["household_id"])
        if approver is not None:
            gdb.enqueue_to(conn, approver["member_id"], "arrival_ok", {"label": asker["label"]})
            gdb.enqueue_to(conn, me, "arrival_thanks", {"approver_label": approver["label"]})
        append_audit(conn, row["household_id"], row["id"], "arrival_ok", {"by": me}, now)
        self._remember_in_tx(conn, row, now)
        return "all_ok", {}

    def _pick_item(
        self, conn: sqlite3.Connection, prompt: sqlite3.Row, me: str, action: Action, option: Any
    ) -> tuple[str, dict[str, Any]]:
        row = self._own_order(conn, prompt, me)
        options = json.loads(prompt["payload_json"]).get("options") or []
        if not isinstance(option, int) or not 0 <= option < len(options):
            raise _refuse("not_found")
        self._ask_reason(conn, me, row["id"], options[option], self._now())
        return "problem_item", {}

    def _pick_reason(
        self, conn: sqlite3.Connection, prompt: sqlite3.Row, me: str, action: Action, option: Any
    ) -> tuple[str, dict[str, Any]]:
        row = self._own_order(conn, prompt, me)
        if not isinstance(option, int) or not 0 <= option < len(PROBLEM_REASONS):
            raise _refuse("not_found")
        item = json.loads(prompt["payload_json"])["item"]
        payload = {"mandate_id": row["id"], "item": item, "reason": PROBLEM_REASONS[option]}
        prompt_id = gdb.create_prompt(conn, me, PromptKind.PROBLEM_SEND, payload, self._now())
        gdb.enqueue_to(conn, me, "problem_extra", {"prompt_id": prompt_id})
        return "problem_reason", {}

    def _send_press(
        self, conn: sqlite3.Connection, prompt: sqlite3.Row, me: str, action: Action, option: Any
    ) -> tuple[str, dict[str, Any]]:
        self._own_order(conn, prompt, me)
        self._report(conn, prompt, me, self._now())
        return "sent", {}

    def _noted(
        self, conn: sqlite3.Connection, prompt: sqlite3.Row, me: str, action: Action, option: Any
    ) -> tuple[str, dict[str, Any]]:
        """The approver's Noted: closes the report. The asker hears that it was seen."""
        payload = json.loads(prompt["payload_json"])
        row = gdb.get_mandate(conn, payload.get("mandate_id"))
        approver = gdb.get_member(conn, me)
        if row is None or approver is None or row["household_id"] != approver["household_id"]:
            raise _refuse("not_current")
        now = self._now()
        append_audit(conn, row["household_id"], row["id"], "problem_noted", {"by": me}, now)
        asker = gdb.get_member(conn, payload.get("asker_id", ""))
        if gdb.is_active(asker):
            gdb.enqueue_to(
                conn, asker["member_id"], "problem_noted", {"approver_label": approver["label"]}
            )
        return "noted", {}

    # ----- a voice note or photo in the 5 minute window ----------------------------------

    def note(
        self, number: str, text: str | None = None, photo_token: str | None = None
    ) -> dict[str, Any]:
        """The asker's voice note (as text) or photo while a report waits to be sent. Sends the
        report with it. `none` if no report is waiting: the bot handles the message as usual.

        The text passes `note_problem` (digits, link, handle, OTP/PIN). If it fails, the report
        still goes, without the text, and both people are told why. The audit row has only the
        kind of problem, never the words. The photo is a random token from the bot; the gate
        never sees the photo or its provider reference.
        """
        if (text is None) == (photo_token is None):
            return {"ok": False, "code": "bad_request"}
        if photo_token is not None and not PHOTO_TOKEN.fullmatch(photo_token):
            return {"ok": False, "code": "bad_request"}
        member = gdb.member_for_number(self.db.conn(), number)
        if not gdb.is_active(member) or member["role"] != Role.PARENT.value:
            return {"ok": False, "code": "not_found"}
        me = member["member_id"]
        said = None
        why = None
        if text is not None:
            said = " ".join(strip_invisible(text).split())[:MAX_NOTE].strip()
            if not said:
                return {"ok": False, "code": "bad_request"}
            why = note_problem(said)
        now = self._now()
        with self.db.tx() as conn:
            prompt = gdb.use_text_prompt(conn, me, PromptKind.PROBLEM_SEND, now)
            if prompt is None:
                return {"ok": True, "code": "none"}
            row = self._own_order_or_none(conn, prompt, me)
            if row is None:  # the order moved on: the window is used up, nothing is sent
                return {"ok": True, "code": "none"}
            if why is not None:
                append_audit(
                    conn, row["household_id"], row["id"], "problem_note_blocked", {"why": why}, now
                )
            report_id = self._report(
                conn,
                prompt,
                me,
                now,
                said=None if why else said,
                note_blocked=why is not None,
                photo_token=photo_token,
            )
        return {"ok": True, "code": "sent", "report_id": report_id}

    def _own_order_or_none(
        self, conn: sqlite3.Connection, prompt: sqlite3.Row, me: str
    ) -> sqlite3.Row | None:
        try:
            return self._own_order(conn, prompt, me)
        except Exception:
            return None

    # ----- the report --------------------------------------------------------------------

    def _report(
        self,
        conn: sqlite3.Connection,
        prompt: sqlite3.Row,
        me: str,
        now: datetime,
        *,
        said: str | None = None,
        note_blocked: bool = False,
        photo_token: str | None = None,
    ) -> int | None:
        """The approver's report and the asker's "sent", in the caller's transaction. Returns
        the report's outbox id (the bot pairs the photo with it), or None with no approver."""
        payload = json.loads(prompt["payload_json"])
        row = gdb.get_mandate(conn, payload["mandate_id"])
        item, reason = payload["item"], payload["reason"]
        asker = gdb.get_member(conn, me)
        append_audit(
            conn,
            row["household_id"],
            row["id"],
            "problem_reported",
            {
                "by": me,
                "sku_id": item["sku_id"],
                "spin_id": item["spin_id"],
                "item": item["name"],
                "reason": reason,
            },
            now,
        )
        gdb.forget_product(conn, me, item["sku_id"], item["spin_id"], now)
        approver = gdb.approver_of(conn, row["household_id"])
        if approver is None:
            return None
        shown = {"name": item["name"], "pack": item["pack"]}
        noted = gdb.create_prompt(
            conn,
            approver["member_id"],
            PromptKind.PROBLEM_NOTED,
            {"mandate_id": row["id"], "asker_id": me},
            now,
        )
        report: dict[str, Any] = {
            "prompt_id": noted,
            "label": asker["label"],
            "item": shown,
            "reason": reason,
            "photo": photo_token is not None,
        }
        if isinstance(row["order_id"], str) and row["order_id"]:
            report["order_id"] = row["order_id"]
        url = self.help_url(row["order_id"])
        if url:
            report["url"] = url
        if said is not None:
            report["said"] = said
        if note_blocked:
            report["note_blocked"] = True
        if photo_token is not None:
            report["photo_token"] = photo_token
        gdb.enqueue_to(conn, approver["member_id"], "problem_report", report)
        report_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        gdb.enqueue_to(
            conn,
            me,
            "problem_sent",
            {
                "approver_label": approver["label"],
                "item": shown,
                "reason": reason,
                "note_blocked": note_blocked,
            },
        )
        return int(report_id)

    def help_url(self, order_id: Any) -> str:
        """The store app's help page for this order, from STORE_APP_URL's site. "" if there is
        no store app link or the result would not be a usable link."""
        base = self.actions.store_app_url
        if not base or not isinstance(order_id, str) or not order_id:
            return ""
        parts = urlsplit(base)
        url = f"{parts.scheme}://{parts.netloc}/orders/{quote(order_id, safe='')}/help"
        return url if store_url_problem(url) is None else ""
