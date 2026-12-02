"""The approver's own limits and timings (household settings).

`policy.json` gives the defaults. The approver changes them for their household with taps only
(rule 2): "settings" shows the list, a tap picks one setting, a second tap picks one of the
fixed values below. Never typed, never from the model. Each change is one audit row.

Every cap check (gate prepare, Add item, final checks after approval) reads `limits_for`, so a
lower cap set while a card is open still stops that order before `checkout` (rule 8).
"""

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ordr.config import Policy
from ordr.gate import db as gdb

# Setting key -> the values the approver may pick. Money is paise. 0 means off (no daily cap,
# no emergency cash). Order matters: it is the button order.
PRESETS: dict[str, tuple[int, ...]] = {
    "per_order_cap_paise": (50000, 100000, 150000, 200000, 300000, 500000),
    "daily_cap_paise": (0, 50000, 100000, 150000, 200000, 300000, 500000),
    "monthly_cap_paise": (300000, 600000, 1000000, 1500000, 2000000, 3000000),
    "approver_reminder_minutes": (5, 10, 15, 30),
    "emergency_cod_cap_paise": (0, 30000, 50000, 100000),
}
SETTING_KEYS = tuple(PRESETS)
MONEY_KEYS = frozenset(
    {"per_order_cap_paise", "daily_cap_paise", "monthly_cap_paise", "emergency_cod_cap_paise"}
)
EVENT = "setting_changed"


@dataclass(frozen=True)
class Limits:
    per_order_cap_paise: int
    daily_cap_paise: int  # 0: no daily cap
    monthly_cap_paise: int
    approver_reminder_minutes: int
    emergency_cod_cap_paise: int  # 0: emergency cash on delivery off

    def get(self, key: str) -> int:
        return int(getattr(self, key))


def defaults(policy: Policy) -> dict[str, int]:
    return {
        "per_order_cap_paise": policy.per_order_cap_paise,
        "daily_cap_paise": 0,
        "monthly_cap_paise": policy.monthly_cap_paise,
        "approver_reminder_minutes": policy.approver_reminder_minutes,
        "emergency_cod_cap_paise": policy.emergency_cod_cap_paise,
    }


def limits_for(conn: sqlite3.Connection, policy: Policy, household_id: str) -> Limits:
    values = defaults(policy)
    for row in conn.execute(
        "SELECT key, value FROM household_settings WHERE household_id = ?", (household_id,)
    ):
        if row["key"] in values:
            values[row["key"]] = int(row["value"])
    return Limits(**values)


def valid(policy: Policy, key: str, value: Any) -> bool:
    if key not in PRESETS or not isinstance(value, int) or isinstance(value, bool):
        return False
    if value not in PRESETS[key]:
        return False
    # A reminder at or after the card's expiry would never be sent (see Policy).
    return not (key == "approver_reminder_minutes" and value >= policy.mandate_ttl_minutes)


def options(policy: Policy, key: str) -> list[int]:
    return [v for v in PRESETS[key] if valid(policy, key, v)]


def set_value(
    conn: sqlite3.Connection,
    policy: Policy,
    *,
    household_id: str,
    member_id: str,
    key: str,
    value: int,
    now: datetime,
) -> None:
    """One setting, with its audit row. Call inside the transaction of the approver's tap."""
    assert conn.in_transaction
    if not valid(policy, key, value):
        raise ValueError("not an allowed value")
    old = limits_for(conn, policy, household_id).get(key)
    conn.execute(
        "INSERT INTO household_settings (household_id, key, value, updated_at) "
        "VALUES (?, ?, ?, ?) ON CONFLICT(household_id, key) DO UPDATE SET "
        "value = excluded.value, updated_at = excluded.updated_at",
        (household_id, key, value, gdb.iso(now)),
    )
    gdb.append_audit(
        conn,
        household_id,
        None,
        EVENT,
        {"member_id": member_id, "key": key, "old": old, "new": value},
        now,
    )
