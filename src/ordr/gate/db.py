"""Gate database: schema, atomic state moves, audit rows, outbox rows (TRD section 5, N3).

Rules kept here:
- Every state change is `UPDATE mandates SET state=:new WHERE id=:id AND state=:old`. Only a
  change of exactly one row counts. The audit row and outbox rows go in the same transaction.
- A partial unique index allows one open mandate per store account. Open means any state with
  a way out, plus NEEDS_REVIEW until the kid taps "I have checked it" (`reviewed_at`).
- A mandate starts in WAITING_FOR_CART with the items requested (`request_json`, fixed for life)
  and no cart. Cart, hash, quote, totals, duplicate flag and expiry are set once, on the move to
  PREPARED. `approval_sig` is set only on the move from
  PARENT_CONFIRMED to APPROVED. Triggers refuse any other change to them.
- `stop_requested_at` is a Stop that came too late to prevent the order. Once set it stays.
- Every move to NEEDS_REVIEW queues `needs_review` to both people, in the same transaction.
- The queue (PRD v1.5 s. 6): a mandate may start in HELD instead, when another order has the
  account. HELD is not open. At most one HELD per asker and MAX_HELD per store account (index
  and trigger). HELD moves only to WAITING_FOR_CART (release, which sets a new expiry),
  ABORTED or EXPIRED. `release_pauses` stops releases for an account after "Not now".
- Transactions start with BEGIN IMMEDIATE and never stay open across a store call.
- Money is whole paise. Times are UTC, fixed-width ISO text, so text order is time order.
- People are `members`, each with one `status`: invited, active, removed or expired. One active
  approver (`kid`) per household. At most MAX_ASKERS askers (`parent`) invited or active, and a
  number invited or active in one household only, so an invite holds its place. Labels are
  unique in a household (case blind). A member's id, household, role, number and created_at
  never change; joined_at is set once, on joining. Status moves only invited to active, removed
  or expired, and active to removed (trigger). Rows stay for the log.
- Each mandate belongs to the asker who made it (`asker_id`, fixed for life). Each outbox row
  names its recipient (`member_id`), worked out from the role when it is written.
- Phase 2 agent keys (PRD v1.5 s. 11) are one table, `agent_keys`, linked to
  `members(member_id)`. Only the SHA-256 of a key is stored; the key itself is never written
  anywhere. At most one live key per member. `revoked_at` is set once and never cleared. A new
  key revokes the old one, and removing a member revokes theirs, in the same transaction.
- Every button that is not about an order (language, voice, join, item choice) carries a
  `prompt_id`. `use_prompt` is the one place such a press is checked: the prompt's own member
  (invited for a join prompt, active for every other kind), not used, not expired, the newest
  of its kind for that member, an action that fits its kind. An add prompt is answered by the
  approver's next text instead (`use_text_prompt`, the same checks). Marking it used is the
  same atomic update, so a prompt counts once. Only `used_at` may ever change, and only once.
- A member's own settings (`lang`, `voice`) change only through their own prompt press, in
  the same transaction as `use_prompt`, with an audit row.
- Item memory (PRD v1.5 s. 7, v1.4.2 s. 6A) is per asker: `item_memory`, one row per
  (member_id, phrase). Written only in the transaction of the asker's Confirm, from the sealed
  request and quote, never from the model. Cleared by the asker's Forget tap or their removal.
  It never adds an item to an order: rule 5 still needs a fresh search.
- One tap (PRD v1.5 s. 11): the approver may hold an agent key too, and a mandate whose
  `asker_id` is the approver is a self-order (`is_self_order`, from the member's fixed role).
  Every message about a self-order goes to the approver once, in the approver role, so it
  carries the safe phrase (`enqueue`): asker-only messages that only repeat the approver's own
  are dropped, the rest are sent as approver messages marked `self: true`, and an unsent row of
  the same kind for the same self-order is not queued twice. Other orders are not touched.
- Approver reminder (PRD v1.5 s. 8): `reminders`, one row per mandate, written in the same
  transaction as the reminder messages. The primary key makes a second reminder impossible, and
  a row never changes or goes. A reminder changes no mandate state.
"""

import hashlib
import json
import secrets
import sqlite3
import threading
import uuid
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from ordr.contracts import (
    NOTE_KINDS,
    PROMPT_ACTIONS,
    TEXT_KINDS,
    TRANSITIONS,
    Action,
    PromptKind,
    Role,
    State,
)

# How long a prompt's buttons work. A choice lives as long as the search results it came from.
PROMPT_TTL: dict[PromptKind, timedelta] = {
    PromptKind.LANG: timedelta(hours=24),
    PromptKind.VOICE: timedelta(hours=24),
    PromptKind.JOIN: timedelta(hours=24),
    PromptKind.CHOICE: timedelta(minutes=15),
    PromptKind.ADD: timedelta(minutes=15),
    PromptKind.REMOVE: timedelta(minutes=15),
    PromptKind.FORGET: timedelta(minutes=15),
    PromptKind.AGENT: timedelta(minutes=15),
    # After delivery (PRD v1.5 s. 9D). The send prompt is the 5 minute window for a voice note
    # or photo; after it the sweep sends the report as it is.
    PromptKind.ARRIVAL: timedelta(hours=24),
    PromptKind.PROBLEM_ITEM: timedelta(hours=24),
    PromptKind.PROBLEM_REASON: timedelta(hours=24),
    PromptKind.PROBLEM_SEND: timedelta(minutes=5),
    PromptKind.PROBLEM_NOTED: timedelta(hours=48),
    PromptKind.NUDGE: timedelta(hours=12),
    PromptKind.APPROVER: timedelta(hours=24),
    PromptKind.DAILY_MENU: timedelta(hours=24),
    PromptKind.DAILY_SCHEDULE: timedelta(hours=24),
    PromptKind.DAILY_TIME: timedelta(hours=24),
    PromptKind.DAILY_SAVE: timedelta(minutes=15),
    PromptKind.LIMITS: timedelta(minutes=15),
    PromptKind.ROUTINES: timedelta(minutes=30),
}
MAX_ASKERS = 5
MAX_APPROVERS = 2
MAX_PHRASE = 100  # characters of a remembered phrase
MAX_LABEL = 40  # characters, after whitespace is collapsed
MAX_NUMBER_DIGITS = 20
MEMBER_LANGS = ("en", "kn")

# A state is open if the mandate can still move. NEEDS_REVIEW is an end, but blocks the account
# until reviewed_at is set, so the index below adds it separately. HELD can move but does not
# hold the account: it is in Ordr's queue, not in the store cart.
OPEN_STATES: frozenset[State] = frozenset(TRANSITIONS) - {State.HELD}
MAX_HELD = 3  # held orders per store account (approver)
# After "Not now", no held order is released for this long, unless the store cart is seen empty.
RELEASE_PAUSE = timedelta(minutes=30)

# Columns any transition may set along with the state. The rest are fixed at creation or may be
# set by one move only.
SETTABLE = frozenset({"order_id", "paas_id", "reason"})

# Needed on the move to PREPARED, and fixed from then on.
CART_FIELDS = ("cart_json", "cart_hash", "quote_json", "total_paise", "max_total_paise")
SEALED_FIELDS = (*CART_FIELDS, "is_duplicate", "expires_at")

PREPARE_MOVE = (State.WAITING_FOR_CART, State.PREPARED)
RELEASE_MOVE = (State.HELD, State.WAITING_FOR_CART)  # out of the queue, with a new expiry
APPROVE_MOVE = (State.PARENT_CONFIRMED, State.APPROVED)
PLACED_MOVE = (State.COMMITTING, State.PLACED_PENDING_PAYMENT)
SETTABLE_ON: dict[tuple[State, State], frozenset[str]] = {
    PREPARE_MOVE: frozenset(SEALED_FIELDS),
    RELEASE_MOVE: frozenset({"expires_at"}),
    APPROVE_MOVE: frozenset({"approval_sig"}),
    PLACED_MOVE: frozenset({"pay_by"}),
}

GENESIS = "0" * 64


def utc_now() -> datetime:
    return datetime.now(UTC)


def iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _open_list() -> str:
    return ", ".join(f"'{s.value}'" for s in sorted(OPEN_STATES))


def _kind_list() -> str:
    return ", ".join(f"'{k.value}'" for k in PromptKind)


def _guard_trigger(name: str, columns: Sequence[str], *moves: tuple[State, State]) -> str:
    """Refuse a change to these columns unless the same update makes one of these moves.

    Dropped and made again on every start, so an older database gets the current rule."""
    changed = " OR ".join(f"NEW.{c} IS NOT OLD.{c}" for c in columns)
    allowed = " OR ".join(
        f"(OLD.state = '{old.value}' AND NEW.state = '{new.value}')" for old, new in moves
    )
    return f"""
DROP TRIGGER IF EXISTS {name};
CREATE TRIGGER {name} BEFORE UPDATE ON mandates
WHEN ({changed}) AND NOT ({allowed})
BEGIN SELECT RAISE(ABORT, '{name}: column is fixed'); END;
"""


PROMPT_COLUMNS = "prompt_id, member_id, kind, payload_json, created_at, expires_at, used_at"


def _prompts_table(name: str) -> str:
    """The prompts table. Its CHECK lists every PromptKind, so a new kind needs
    `_rebuild_prompts` on an old database."""
    return f"""CREATE TABLE IF NOT EXISTS {name} (
    prompt_id TEXT PRIMARY KEY,
    member_id TEXT NOT NULL REFERENCES members(member_id),
    kind TEXT NOT NULL CHECK (kind IN ({_kind_list()})),
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used_at TEXT
)"""


SCHEMA = f"""
CREATE TABLE IF NOT EXISTS households (
    id TEXT PRIMARY KEY,
    store_account TEXT NOT NULL,
    address_id TEXT NOT NULL,
    address_text TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS members (
    member_id TEXT PRIMARY KEY,
    household_id TEXT NOT NULL REFERENCES households(id),
    role TEXT NOT NULL CHECK (role IN ('{Role.PARENT.value}', '{Role.KID.value}')),
    label TEXT NOT NULL CHECK (length(label) BETWEEN 1 AND {MAX_LABEL}),
    number TEXT NOT NULL CHECK (length(number) BETWEEN 1 AND {MAX_NUMBER_DIGITS}),
    lang TEXT NOT NULL CHECK (lang IN ('en', 'kn')),
    voice INTEGER NOT NULL CHECK (voice IN (0, 1)),
    status TEXT NOT NULL CHECK (status IN ('invited', 'active', 'removed', 'expired')),
    store_account TEXT,
    preferred_approver_id TEXT REFERENCES members(member_id),
    created_at TEXT NOT NULL,
    joined_at TEXT,
    CHECK ((status = 'invited') = (joined_at IS NULL) OR status IN ('removed', 'expired'))
);
DROP INDEX IF EXISTS one_approver;
CREATE TRIGGER IF NOT EXISTS max_approvers_insert BEFORE INSERT ON members
WHEN NEW.role = '{Role.KID.value}' AND NEW.status IN ('invited', 'active') AND (
    SELECT COUNT(*) FROM members WHERE household_id = NEW.household_id
    AND role = '{Role.KID.value}' AND status IN ('invited', 'active')) >= {MAX_APPROVERS}
BEGIN SELECT RAISE(ABORT, 'max_approvers: too many approvers'); END;
CREATE UNIQUE INDEX IF NOT EXISTS one_household_per_number ON members(number)
    WHERE status IN ('invited', 'active');
CREATE UNIQUE INDEX IF NOT EXISTS one_label ON members(household_id, lower(label))
    WHERE status IN ('invited', 'active');
CREATE TRIGGER IF NOT EXISTS member_fixed BEFORE UPDATE ON members
WHEN NEW.member_id IS NOT OLD.member_id OR NEW.household_id IS NOT OLD.household_id
  OR NEW.role IS NOT OLD.role OR NEW.number IS NOT OLD.number
  OR NEW.store_account IS NOT OLD.store_account
  OR NEW.created_at IS NOT OLD.created_at
  OR (OLD.joined_at IS NOT NULL AND NEW.joined_at IS NOT OLD.joined_at)
BEGIN SELECT RAISE(ABORT, 'member_fixed: column is fixed'); END;
CREATE TRIGGER IF NOT EXISTS member_status BEFORE UPDATE OF status ON members
WHEN NEW.status IS NOT OLD.status AND NOT (
    (OLD.status = 'invited' AND NEW.status IN ('active', 'removed', 'expired'))
    OR (OLD.status = 'active' AND NEW.status = 'removed'))
BEGIN SELECT RAISE(ABORT, 'member_status: not an allowed move'); END;
CREATE TRIGGER IF NOT EXISTS max_askers_insert BEFORE INSERT ON members
WHEN NEW.role = '{Role.PARENT.value}' AND NEW.status IN ('invited', 'active') AND (
    SELECT COUNT(*) FROM members WHERE household_id = NEW.household_id
    AND role = '{Role.PARENT.value}' AND status IN ('invited', 'active')) >= {MAX_ASKERS}
BEGIN SELECT RAISE(ABORT, 'max_askers: too many askers'); END;
{_prompts_table("prompts")};
CREATE TRIGGER IF NOT EXISTS prompt_fixed BEFORE UPDATE ON prompts
WHEN NEW.prompt_id IS NOT OLD.prompt_id OR NEW.member_id IS NOT OLD.member_id
  OR NEW.kind IS NOT OLD.kind OR NEW.payload_json IS NOT OLD.payload_json
  OR NEW.created_at IS NOT OLD.created_at OR NEW.expires_at IS NOT OLD.expires_at
  OR (OLD.used_at IS NOT NULL AND NEW.used_at IS NOT OLD.used_at)
BEGIN SELECT RAISE(ABORT, 'prompt_fixed: column is fixed'); END;
CREATE TABLE IF NOT EXISTS mandates (
    id TEXT PRIMARY KEY,
    household_id TEXT NOT NULL REFERENCES households(id),
    asker_id TEXT NOT NULL REFERENCES members(member_id),
    approver_id TEXT REFERENCES members(member_id),
    store_account TEXT NOT NULL,
    state TEXT NOT NULL,
    request_json TEXT NOT NULL,
    cart_json TEXT,
    cart_hash TEXT,
    quote_json TEXT,
    total_paise INTEGER,
    max_total_paise INTEGER,
    nonce TEXT NOT NULL UNIQUE,
    approval_sig TEXT,
    is_duplicate INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    order_id TEXT,
    paas_id TEXT,
    reason TEXT,
    stop_requested_at TEXT,
    pay_by TEXT,
    reviewed_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_mandate ON mandates(store_account)
    WHERE state IN ({_open_list()})
       OR (state = 'NEEDS_REVIEW' AND reviewed_at IS NULL);
CREATE UNIQUE INDEX IF NOT EXISTS one_held_per_asker ON mandates(asker_id)
    WHERE state = '{State.HELD.value}';
CREATE TRIGGER IF NOT EXISTS max_held BEFORE INSERT ON mandates
WHEN NEW.state = '{State.HELD.value}' AND (
    SELECT COUNT(*) FROM mandates WHERE store_account = NEW.store_account
    AND state = '{State.HELD.value}') >= {MAX_HELD}
BEGIN SELECT RAISE(ABORT, 'max_held: queue is full'); END;
{_guard_trigger("seal_cart", [f for f in SEALED_FIELDS if f != "expires_at"], PREPARE_MOVE)}
{_guard_trigger("seal_expiry", ("expires_at",), PREPARE_MOVE, RELEASE_MOVE)}
{_guard_trigger("seal_approval", ("approval_sig",), APPROVE_MOVE)}
CREATE TRIGGER IF NOT EXISTS seal_request BEFORE UPDATE ON mandates
WHEN NEW.request_json IS NOT OLD.request_json
BEGIN SELECT RAISE(ABORT, 'seal_request: column is fixed'); END;
CREATE TRIGGER IF NOT EXISTS seal_asker BEFORE UPDATE ON mandates
WHEN NEW.asker_id IS NOT OLD.asker_id OR NEW.household_id IS NOT OLD.household_id
  OR NEW.approver_id IS NOT OLD.approver_id
BEGIN SELECT RAISE(ABORT, 'seal_asker: column is fixed'); END;
CREATE TRIGGER IF NOT EXISTS seal_stop BEFORE UPDATE ON mandates
WHEN OLD.stop_requested_at IS NOT NULL AND NEW.stop_requested_at IS NOT OLD.stop_requested_at
BEGIN SELECT RAISE(ABORT, 'seal_stop: column is fixed'); END;
CREATE TABLE IF NOT EXISTS search_results (
    household_id TEXT NOT NULL REFERENCES households(id),
    sku_id TEXT NOT NULL,
    spin_id TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    seen_at TEXT NOT NULL,
    PRIMARY KEY (household_id, sku_id, spin_id)
);
DROP TABLE IF EXISTS defaults;
CREATE TABLE IF NOT EXISTS item_memory (
    member_id TEXT NOT NULL REFERENCES members(member_id),
    household_id TEXT NOT NULL REFERENCES households(id),
    phrase TEXT NOT NULL,
    sku_id TEXT NOT NULL,
    spin_id TEXT NOT NULL,
    name TEXT NOT NULL,
    pack TEXT NOT NULL,
    qty INTEGER NOT NULL CHECK (qty > 0),
    last_confirmed TEXT NOT NULL,
    PRIMARY KEY (member_id, phrase)
);
CREATE TABLE IF NOT EXISTS household_limits (
    household_id TEXT PRIMARY KEY REFERENCES households(id),
    per_order_cap_paise INTEGER NOT NULL CHECK (per_order_cap_paise > 0),
    monthly_cap_paise INTEGER NOT NULL CHECK (monthly_cap_paise >= per_order_cap_paise),
    cod_cap_paise INTEGER NOT NULL
        CHECK (cod_cap_paise >= 0 AND cod_cap_paise <= per_order_cap_paise),
    daily_cap_paise INTEGER NOT NULL DEFAULT 0 CHECK (daily_cap_paise >= 0),
    reminder_minutes INTEGER CHECK (reminder_minutes IS NULL OR reminder_minutes > 0),
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL REFERENCES members(member_id)
);
CREATE TABLE IF NOT EXISTS daily_routines (
    member_id TEXT PRIMARY KEY REFERENCES members(member_id),
    household_id TEXT NOT NULL REFERENCES households(id),
    items_json TEXT NOT NULL,
    cadence TEXT NOT NULL CHECK (cadence IN ('daily', 'weekdays', 'off')),
    hour_ist INTEGER NOT NULL CHECK (hour_ist BETWEEN 0 AND 23),
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reminders (
    mandate_id TEXT PRIMARY KEY REFERENCES mandates(id),
    sent_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS reminder_fixed BEFORE UPDATE ON reminders
BEGIN SELECT RAISE(ABORT, 'reminder_fixed: rows are fixed'); END;
CREATE TRIGGER IF NOT EXISTS reminder_kept BEFORE DELETE ON reminders
BEGIN SELECT RAISE(ABORT, 'reminder_kept: rows are kept'); END;
CREATE TABLE IF NOT EXISTS release_pauses (
    store_account TEXT PRIMARY KEY,
    until TEXT NOT NULL,
    set_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS actions_seen (
    message_id TEXT PRIMARY KEY,
    code TEXT
);
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    to_role TEXT NOT NULL,
    household_id TEXT NOT NULL REFERENCES households(id),
    member_id TEXT NOT NULL REFERENCES members(member_id),
    kind TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    sent_at TEXT
);
CREATE TABLE IF NOT EXISTS agent_keys (
    key_id TEXT PRIMARY KEY,
    member_id TEXT NOT NULL REFERENCES members(member_id),
    key_hash TEXT NOT NULL UNIQUE CHECK (length(key_hash) = 64),
    created_at TEXT NOT NULL,
    revoked_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS one_live_key ON agent_keys(member_id)
    WHERE revoked_at IS NULL;
CREATE TRIGGER IF NOT EXISTS agent_key_fixed BEFORE UPDATE ON agent_keys
WHEN NEW.key_id IS NOT OLD.key_id OR NEW.member_id IS NOT OLD.member_id
  OR NEW.key_hash IS NOT OLD.key_hash OR NEW.created_at IS NOT OLD.created_at
  OR (OLD.revoked_at IS NOT NULL AND NEW.revoked_at IS NOT OLD.revoked_at)
BEGIN SELECT RAISE(ABORT, 'agent_key_fixed: column is fixed'); END;
CREATE TABLE IF NOT EXISTS audit_log (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    household_id TEXT NOT NULL,
    mandate_id TEXT,
    event TEXT NOT NULL,
    data_json TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    row_hash TEXT NOT NULL
);
"""


class IllegalTransition(Exception):
    """The pair is not in TRANSITIONS. A bug in the caller, never a race."""


class OrderAlreadyOpen(Exception):
    """This store account already has an open mandate (error code `order_already_open`)."""


class AlreadyHeld(Exception):
    """This asker already has an order in the queue (error code `order_already_open`)."""


class QueueFull(Exception):
    """MAX_HELD orders are already held for this store account (error code `queue_full`)."""


class MemberError(ValueError):
    """A member could not be added. `code` is short and holds no number or label."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class OutboxMsg:
    """A message for the webhook to send. Text is written later by code from `kind`."""

    to_role: Role
    kind: str
    payload: Mapping[str, Any]


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


# Columns added on 2 Dec (backup approver). A database made before then gets them here, before
# the schema runs, and its two seal triggers are made again so they cover the new columns.
_NEW_COLUMNS = {
    "members": (
        ("store_account", "TEXT"),
        ("preferred_approver_id", "TEXT REFERENCES members(member_id)"),
    ),
    "mandates": (("approver_id", "TEXT REFERENCES members(member_id)"),),
    # 2 Dec, later: the approver's per-day cap (0 = none) and reminder delay (NULL = policy)
    "household_limits": (
        ("daily_cap_paise", "INTEGER NOT NULL DEFAULT 0 CHECK (daily_cap_paise >= 0)"),
        (
            "reminder_minutes",
            "INTEGER CHECK (reminder_minutes IS NULL OR reminder_minutes > 0)",
        ),
    ),
}


def _rebuild_prompts(conn: sqlite3.Connection) -> None:
    """An old `prompts` table whose CHECK lacks a PromptKind refuses every prompt of that kind
    (daily lists, approver choice, limits, ...), shown only as "error". Copy it into a table
    with the current CHECK, in one transaction. Rows are kept. `prompt_fixed` goes with the old
    table; the schema makes it again."""
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'prompts'")
    old = row.fetchone()
    if old is None or all(f"'{kind.value}'" in old[0] for kind in PromptKind):
        return
    conn.execute("PRAGMA foreign_keys=OFF")  # only works outside a transaction
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute("DROP TABLE IF EXISTS prompts_new")
            conn.execute(_prompts_table("prompts_new"))
            conn.execute(
                f"INSERT INTO prompts_new ({PROMPT_COLUMNS}) "  # noqa: S608
                f"SELECT {PROMPT_COLUMNS} FROM prompts"
            )
            conn.execute("DROP TABLE prompts")
            conn.execute("ALTER TABLE prompts_new RENAME TO prompts")
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
    finally:
        conn.execute("PRAGMA foreign_keys=ON")


def _add_new_columns(conn: sqlite3.Connection) -> None:
    added = False
    for table, columns in _NEW_COLUMNS.items():
        have = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if not have:
            continue  # a new database: the schema makes the table with every column
        for name, kind in columns:
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
                added = True
    if added:
        conn.execute("DROP TRIGGER IF EXISTS member_fixed")
        conn.execute("DROP TRIGGER IF EXISTS seal_asker")


class Database:
    """One SQLite file. Each thread gets its own connection."""

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        self._local = threading.local()
        self._all: list[sqlite3.Connection] = []
        self._guard = threading.Lock()
        _add_new_columns(self.conn())
        _rebuild_prompts(self.conn())
        self.conn().executescript(SCHEMA)

    def conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("PRAGMA foreign_keys=ON")
            self._local.conn = conn
            with self._guard:
                self._all.append(conn)
        return conn

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """One transaction. Commits on exit, rolls back on any error. Keep store calls out."""
        conn = self.conn()
        if conn.in_transaction:
            raise RuntimeError("nested transaction")
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.rollback()
            raise
        else:
            conn.commit()

    def close(self) -> None:
        with self._guard:
            for conn in self._all:
                conn.close()
            self._all.clear()
        self._local = threading.local()


# ----- audit log and outbox ----------------------------------------------------------------


def _row_hash(
    prev: str, ts: str, household_id: str, mandate_id: str | None, event: str, data: str
) -> str:
    material = _json([prev, ts, household_id, mandate_id, event, data])
    return hashlib.sha256(material.encode()).hexdigest()


def append_audit(
    conn: sqlite3.Connection,
    household_id: str,
    mandate_id: str | None,
    event: str,
    data: Mapping[str, Any] | None = None,
    now: datetime | None = None,
) -> None:
    """Add a hash-chained row. Call inside a transaction, so the chain has no gaps."""
    assert conn.in_transaction, "audit rows are written inside the same transaction as the change"
    last = conn.execute("SELECT row_hash FROM audit_log ORDER BY seq DESC LIMIT 1").fetchone()
    prev = last["row_hash"] if last else GENESIS
    ts = iso(now or utc_now())
    data_json = _json(data or {})
    conn.execute(
        "INSERT INTO audit_log (ts, household_id, mandate_id, event, data_json, prev_hash, "
        "row_hash) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            ts,
            household_id,
            mandate_id,
            event,
            data_json,
            prev,
            _row_hash(prev, ts, household_id, mandate_id, event, data_json),
        ),
    )


def verify_chain(conn: sqlite3.Connection) -> bool:
    """True if every row links to the one before and hashes to what it says."""
    prev = GENESIS
    for row in conn.execute("SELECT * FROM audit_log ORDER BY seq"):
        expected = _row_hash(
            prev, row["ts"], row["household_id"], row["mandate_id"], row["event"], row["data_json"]
        )
        if row["prev_hash"] != prev or row["row_hash"] != expected:
            return False
        prev = row["row_hash"]
    return True


def recipient(
    conn: sqlite3.Connection, household_id: str, role: Role, payload: Mapping[str, Any]
) -> str:
    """Who gets a message for this role: the mandate's approver, or the asker who made it."""
    mandate_id = payload.get("mandate_id")
    if role is Role.KID:
        if isinstance(mandate_id, str):
            mandate = get_mandate(conn, mandate_id)
            if mandate is not None and mandate["household_id"] == household_id:
                row = mandate_approver(conn, mandate)
                if row is not None:
                    return row["member_id"]
        row = approver_of(conn, household_id)
        if row is None:
            raise RuntimeError("household has no approver")
        return row["member_id"]
    row = get_mandate(conn, mandate_id) if isinstance(mandate_id, str) else None
    if row is None or row["household_id"] != household_id:
        raise RuntimeError("asker messages need this household's mandate")
    return row["asker_id"]


def enqueue_to(
    conn: sqlite3.Connection, member_id: str, kind: str, payload: Mapping[str, Any]
) -> None:
    """A message to one member, not about an order (language, voice, join, add, remove).

    Active members only, except `join_invite`, which goes to the invited member."""
    member = get_member(conn, member_id)
    wanted = "invited" if kind == "join_invite" else "active"
    if member is None or member["status"] != wanted:
        raise RuntimeError("this message cannot go to this member")
    conn.execute(
        "INSERT INTO outbox (to_role, household_id, member_id, kind, payload_json) "
        "VALUES (?, ?, ?, ?, ?)",
        (member["role"], member["household_id"], member_id, kind, _json(payload)),
    )


# Asker-side messages a self-order never sends: the approver's own message says the same.
SELF_DROPPED = frozenset(
    {"readback", "sent_to_kid", "waiting_for_kid", "still_waiting", "handed_off", "rejected"}
)


def is_self_order(conn: sqlite3.Connection, mandate_id: Any) -> bool:
    """True if this mandate's asker is the household's approver (their own AI made it)."""
    row = get_mandate(conn, mandate_id) if isinstance(mandate_id, str) else None
    if row is None:
        return False
    asker = get_member(conn, row["asker_id"])
    return asker is not None and asker["role"] == Role.KID.value


def enqueue(conn: sqlite3.Connection, household_id: str, msg: OutboxMsg) -> None:
    if is_self_order(conn, msg.payload.get("mandate_id")):
        if msg.kind in SELF_DROPPED:
            return
        msg = OutboxMsg(Role.KID, msg.kind, {**msg.payload, "self": True})
        member_id = recipient(conn, household_id, Role.KID, msg.payload)
        queued = conn.execute(
            "SELECT 1 FROM outbox WHERE member_id = ? AND kind = ? AND sent_at IS NULL "
            "AND json_extract(payload_json, '$.mandate_id') = ? "
            "AND json_extract(payload_json, '$.self') = 1 LIMIT 1",
            (member_id, msg.kind, msg.payload["mandate_id"]),
        ).fetchone()
        if queued is not None:
            return
    member_id = recipient(conn, household_id, msg.to_role, msg.payload)
    conn.execute(
        "INSERT INTO outbox (to_role, household_id, member_id, kind, payload_json) "
        "VALUES (?, ?, ?, ?, ?)",
        (msg.to_role.value, household_id, member_id, msg.kind, _json(msg.payload)),
    )


# ----- households --------------------------------------------------------------------------


def create_household(
    conn: sqlite3.Connection,
    *,
    store_account: str,
    address_id: str,
    address_text: str,
    now: datetime | None = None,
) -> str:
    """The household only. Add its approver with `add_member` in the same transaction."""
    for name, value in (
        ("store_account", store_account),
        ("address_id", address_id),
        ("address_text", address_text),
    ):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} must be text")
    household_id = uuid.uuid4().hex
    conn.execute(
        "INSERT INTO households (id, store_account, address_id, address_text, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (household_id, store_account, address_id, address_text, iso(now or utc_now())),
    )
    return household_id


def get_household(conn: sqlite3.Connection, household_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM households WHERE id = ?", (household_id,)).fetchone()


# ----- members -----------------------------------------------------------------------------


def clean_number(number: Any) -> str:
    """Digits only, at most MAX_NUMBER_DIGITS. Raises MemberError("bad_number")."""
    text = number.strip() if isinstance(number, str) else ""
    if not (text and text.isascii() and text.isdigit() and len(text) <= MAX_NUMBER_DIGITS):
        raise MemberError("bad_number")
    return text


def clean_label(label: Any) -> str:
    """One line, whitespace collapsed, 1 to MAX_LABEL characters. Raises MemberError."""
    text = " ".join(label.split()) if isinstance(label, str) else ""
    if not text or len(text) > MAX_LABEL:
        raise MemberError("bad_label")
    return text


def add_member(
    conn: sqlite3.Connection,
    *,
    household_id: str,
    role: Role,
    label: str,
    number: str,
    lang: str,
    voice: bool,
    now: datetime | None = None,
    invited: bool = False,
    store_account: str | None = None,
) -> str:
    """Add one member inside a transaction. Returns the new random `member_id`.

    Active at once (setup), or `invited`: becomes active only by tapping Join.
    Raises MemberError: bad_role, bad_lang, bad_number, bad_label, no_household,
    approver_exists, too_many_askers, number_taken, label_taken.
    """
    assert conn.in_transaction, "members are added inside a transaction"
    if not isinstance(role, Role):
        raise MemberError("bad_role")
    if lang not in MEMBER_LANGS:
        raise MemberError("bad_lang")
    number, label = clean_number(number), clean_label(label)
    if get_household(conn, household_id) is None:
        raise MemberError("no_household")
    if member_for_number(conn, number, invited=True) is not None:
        raise MemberError("number_taken")
    now = now or utc_now()
    member_id = secrets.token_hex(16)
    status = "invited" if invited else "active"
    acct = (
        store_account.strip() if isinstance(store_account, str) and store_account.strip() else None
    )
    try:
        conn.execute(
            "INSERT INTO members (member_id, household_id, role, label, number, lang, voice, "
            "status, store_account, created_at, joined_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                member_id,
                household_id,
                role.value,
                label,
                number,
                lang,
                int(bool(voice)),
                status,
                acct,
                iso(now),
                None if invited else iso(now),
            ),
        )
    except sqlite3.IntegrityError as exc:
        text = str(exc)
        if "one_label" in text:
            raise MemberError("label_taken") from exc
        if "max_askers" in text:
            raise MemberError("too_many_askers") from exc
        if "max_approvers" in text or "members.household_id" in text:
            raise MemberError("approver_exists") from exc
        if "members.number" in text:
            raise MemberError("number_taken") from exc
        raise
    append_audit(
        conn,
        household_id,
        None,
        "member_invited" if invited else "member_added",
        {"member_id": member_id, "role": role.value},
        now,
    )
    return member_id


def _move_member(
    conn: sqlite3.Connection,
    member_id: str,
    old: tuple[str, ...],
    new: str,
    event: str,
    now: datetime | None,
) -> bool:
    """One atomic status move with its audit row. True if this call made it."""
    now = now or utc_now()
    marks = ", ".join("?" for _ in old)
    joined = ", joined_at = ?" if new == "active" else ""
    args: list[Any] = [new, *([iso(now)] if joined else []), member_id, *old]
    cursor = conn.execute(
        f"UPDATE members SET status = ?{joined} WHERE member_id = ? AND status IN ({marks})",  # noqa: S608
        args,
    )
    if cursor.rowcount != 1:
        return False
    row = get_member(conn, member_id)
    append_audit(conn, row["household_id"], None, event, {"member_id": member_id}, now)
    return True


def remove_member(conn: sqlite3.Connection, member_id: str, now: datetime | None = None) -> bool:
    """Active or invited to removed. Their presses stop counting at once. The caller also
    aborts an asker's open mandate (`Actions.remove_member` does both in one transaction)."""
    if not _move_member(conn, member_id, ("active", "invited"), "removed", "member_removed", now):
        return False
    forget_items(conn, member_id, now)
    revoke_agent_key(conn, member_id, now)
    return True


def join_member(conn: sqlite3.Connection, member_id: str, now: datetime | None = None) -> bool:
    return _move_member(conn, member_id, ("invited",), "active", "member_joined", now)


def decline_member(conn: sqlite3.Connection, member_id: str, now: datetime | None = None) -> bool:
    return _move_member(conn, member_id, ("invited",), "removed", "member_declined", now)


INVITE_TTL = timedelta(hours=24)


def expire_invites(db: "Database", now: datetime | None = None) -> list[str]:
    """Invites not accepted in INVITE_TTL become expired. The approver is told. The number is
    free again. Returns the member ids expired by this call."""
    now = now or utc_now()
    done: list[str] = []
    with db.tx() as conn:
        rows = conn.execute(
            "SELECT member_id, household_id, label FROM members "
            "WHERE status = 'invited' AND created_at <= ?",
            (iso(now - INVITE_TTL),),
        ).fetchall()
        for row in rows:
            if _move_member(conn, row["member_id"], ("invited",), "expired", "invite_expired", now):
                approver = approver_of(conn, row["household_id"])
                if approver is not None:
                    enqueue_to(
                        conn, approver["member_id"], "invite_expired", {"label": row["label"]}
                    )
                done.append(row["member_id"])
    return done


def set_member_setting(
    conn: sqlite3.Connection,
    member_id: str,
    *,
    lang: str | None = None,
    voice: bool | None = None,
    now: datetime | None = None,
) -> None:
    """Change an active member's language or voice, with an audit row. One of the two.

    Called only from that member's own prompt press, inside the transaction of `use_prompt`.
    """
    assert conn.in_transaction, "a setting changes inside the transaction of its press"
    if (lang is None) == (voice is None):
        raise ValueError("set the language or the voice")
    if lang is not None:
        if lang not in MEMBER_LANGS:
            raise ValueError("unknown language")
        column, value, data = "lang", lang, {"lang": lang}
    else:
        if not isinstance(voice, bool):
            raise ValueError("voice must be true or false")
        column, value, data = "voice", int(voice), {"voice": voice}
    cursor = conn.execute(
        f"UPDATE members SET {column} = ? WHERE member_id = ? AND status = 'active'",  # noqa: S608
        (value, member_id),
    )
    if cursor.rowcount != 1:
        raise ValueError("not an active member")
    row = get_member(conn, member_id)
    append_audit(
        conn, row["household_id"], None, f"member_{column}", {"member_id": member_id, **data}, now
    )


def get_member(conn: sqlite3.Connection, member_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM members WHERE member_id = ?", (member_id,)).fetchone()


def member_for_number(
    conn: sqlite3.Connection, number: str | None, *, invited: bool = False
) -> sqlite3.Row | None:
    """The active member with this number, or None. Looked up on every call and press.

    `invited=True` also finds an invited one (only the join step and the lookup use it)."""
    if not isinstance(number, str) or not number.strip():
        return None
    statuses = "('active', 'invited')" if invited else "('active')"
    return conn.execute(
        f"SELECT * FROM members WHERE number = ? AND status IN {statuses}",  # noqa: S608
        (number.strip(),),
    ).fetchone()


def is_active(member: sqlite3.Row | None) -> bool:
    return member is not None and member["status"] == "active"


def askers_of(conn: sqlite3.Connection, household_id: str) -> list[sqlite3.Row]:
    """Invited and active askers, oldest first."""
    return conn.execute(
        "SELECT * FROM members WHERE household_id = ? AND role = ? "
        "AND status IN ('invited', 'active') ORDER BY created_at, rowid",
        (household_id, Role.PARENT.value),
    ).fetchall()


def approvers_of(conn: sqlite3.Connection, household_id: str) -> list[sqlite3.Row]:
    """All active approvers in this household, primary (oldest) first."""
    return conn.execute(
        "SELECT * FROM members WHERE household_id = ? AND role = ? AND status = 'active' "
        "ORDER BY created_at, rowid",
        (household_id, Role.KID.value),
    ).fetchall()


def approver_of(conn: sqlite3.Connection, household_id: str) -> sqlite3.Row | None:
    rows = approvers_of(conn, household_id)
    return rows[0] if rows else None


def backup_approver_of(
    conn: sqlite3.Connection, household_id: str, current_approver_id: str | None
) -> sqlite3.Row | None:
    """Another active approver in this household besides `current_approver_id`, or None."""
    for row in approvers_of(conn, household_id):
        if row["member_id"] != current_approver_id:
            return row
    return None


def approver_store_account(household: sqlite3.Row, approver: sqlite3.Row | None) -> str:
    if approver is not None and approver["store_account"]:
        return str(approver["store_account"])
    return str(household["store_account"])


def target_approver_for(
    conn: sqlite3.Connection, household_id: str, asker: sqlite3.Row
) -> sqlite3.Row | None:
    """Preferred active approver for this asker if set and active, else primary approver."""
    if asker["role"] == Role.KID.value:
        return asker
    pref = asker["preferred_approver_id"]
    if pref:
        chosen = get_member(conn, pref)
        if (
            chosen is not None
            and chosen["household_id"] == household_id
            and chosen["role"] == Role.KID.value
            and chosen["status"] == "active"
        ):
            return chosen
    return approver_of(conn, household_id)


def mandate_approver(conn: sqlite3.Connection, mandate: sqlite3.Row) -> sqlite3.Row | None:
    """The approver assigned to this mandate (or primary approver for legacy rows)."""
    assigned = mandate["approver_id"]
    if assigned:
        row = get_member(conn, assigned)
        if row is not None and row["status"] == "active":
            return row
    return approver_of(conn, mandate["household_id"])


def set_preferred_approver(
    conn: sqlite3.Connection, asker_id: str, approver_id: str, now: datetime | None = None
) -> None:
    assert conn.in_transaction, "preferred approver changes inside a transaction"
    asker = get_member(conn, asker_id)
    approver = get_member(conn, approver_id)
    if (
        asker is None
        or approver is None
        or asker["status"] != "active"
        or approver["status"] != "active"
        or approver["role"] != Role.KID.value
        or approver["household_id"] != asker["household_id"]
    ):
        raise ValueError("invalid approver choice")
    conn.execute(
        "UPDATE members SET preferred_approver_id = ? WHERE member_id = ?",
        (approver_id, asker_id),
    )
    append_audit(
        conn,
        asker["household_id"],
        None,
        "preferred_approver_set",
        {"member_id": asker_id, "approver_id": approver_id},
        now,
    )


def cod_count_today(conn: sqlite3.Connection, household_id: str, day_ist: str) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM audit_log WHERE household_id = ? AND event = 'paid_cod' "
        "AND json_extract(data_json, '$.day') = ?",
        (household_id, day_ist),
    ).fetchone()
    return int(row[0]) if row else 0


def get_limits(conn: sqlite3.Connection, household_id: str) -> sqlite3.Row | None:
    """The approver's own caps for this household, or None (policy.json defaults)."""
    return conn.execute(
        "SELECT * FROM household_limits WHERE household_id = ?", (household_id,)
    ).fetchone()


def set_limits(
    conn: sqlite3.Connection,
    household_id: str,
    by: str,
    *,
    per_order: int,
    monthly: int,
    cod: int,
    daily: int = 0,
    reminder: int | None = None,
    now: datetime | None = None,
) -> None:
    """Save the approver's caps (paise) in one statement, with an audit row. The table checks
    monthly >= per order and 0 <= cash on delivery <= per order. `daily` 0 is no daily cap;
    `reminder` None is policy.json's reminder delay."""
    assert conn.in_transaction, "limits change inside a transaction"
    stamp = iso(now or utc_now())
    conn.execute(
        "INSERT INTO household_limits (household_id, per_order_cap_paise, monthly_cap_paise, "
        "cod_cap_paise, daily_cap_paise, reminder_minutes, updated_at, updated_by) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(household_id) DO UPDATE SET "
        "per_order_cap_paise = excluded.per_order_cap_paise, "
        "monthly_cap_paise = excluded.monthly_cap_paise, cod_cap_paise = excluded.cod_cap_paise, "
        "daily_cap_paise = excluded.daily_cap_paise, "
        "reminder_minutes = excluded.reminder_minutes, "
        "updated_at = excluded.updated_at, updated_by = excluded.updated_by",
        (household_id, per_order, monthly, cod, daily, reminder, stamp, by),
    )
    append_audit(
        conn,
        household_id,
        None,
        "limits_changed",
        {
            "by": by,
            "per_order": per_order,
            "monthly": monthly,
            "cod": cod,
            "daily": daily,
            "reminder": reminder,
        },
        now,
    )


def get_daily_routine(conn: sqlite3.Connection, member_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM daily_routines WHERE member_id = ?", (member_id,)).fetchone()


def upsert_daily_routine(
    conn: sqlite3.Connection,
    *,
    member_id: str,
    household_id: str,
    items: list[dict[str, Any]],
    cadence: str = "daily",
    hour_ist: int = 8,
    now: datetime | None = None,
) -> None:
    assert conn.in_transaction
    stamp = iso(now or utc_now())
    conn.execute(
        "INSERT INTO daily_routines "
        "(member_id, household_id, items_json, cadence, hour_ist, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(member_id) DO UPDATE SET "
        "items_json = excluded.items_json, cadence = excluded.cadence, "
        "hour_ist = excluded.hour_ist, updated_at = excluded.updated_at",
        (member_id, household_id, _json(items), cadence, hour_ist, stamp),
    )
    append_audit(
        conn,
        household_id,
        None,
        "daily_routine_saved",
        {"member_id": member_id, "cadence": cadence, "hour_ist": hour_ist, "count": len(items)},
        now,
    )


def delete_daily_routine(
    conn: sqlite3.Connection, member_id: str, now: datetime | None = None
) -> bool:
    assert conn.in_transaction
    member = get_member(conn, member_id)
    gone = conn.execute("DELETE FROM daily_routines WHERE member_id = ?", (member_id,)).rowcount
    if gone and member is not None:
        append_audit(
            conn,
            member["household_id"],
            None,
            "daily_routine_cleared",
            {"member_id": member_id},
            now,
        )
    return bool(gone)


# ----- prompts -----------------------------------------------------------------------------


def create_prompt(
    conn: sqlite3.Connection,
    member_id: str,
    kind: PromptKind,
    payload: Mapping[str, Any] | None = None,
    now: datetime | None = None,
) -> str:
    """A prompt for one member. Returns its random prompt_id, the ref of its buttons.

    A join prompt is for an invited member, every other kind for an active one.

    `payload` is written by code only (for a choice: the options taken from this household's
    search cache). It is fixed once written.
    """
    assert conn.in_transaction, "prompts are written inside a transaction"
    if not isinstance(kind, PromptKind):
        raise ValueError("unknown prompt kind")
    member = get_member(conn, member_id) if isinstance(member_id, str) else None
    wanted = "invited" if kind is PromptKind.JOIN else "active"
    if member is None or member["status"] != wanted:
        raise ValueError("this prompt cannot be for this member")
    now = now or utc_now()
    prompt_id = secrets.token_hex(16)
    conn.execute(
        "INSERT INTO prompts (prompt_id, member_id, kind, payload_json, created_at, expires_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (
            prompt_id,
            member_id,
            kind.value,
            _json(payload or {}),
            iso(now),
            iso(now + PROMPT_TTL[kind]),
        ),
    )
    append_audit(
        conn,
        member["household_id"],
        None,
        "prompt_created",
        {"prompt_id": prompt_id, "kind": kind.value},
        now,
    )
    return prompt_id


def use_prompt(
    conn: sqlite3.Connection,
    prompt_id: str,
    member_id: str,
    action: Action,
    now: datetime | None = None,
) -> sqlite3.Row | None:
    """The one check for a prompt press (rule 6). Returns the prompt row, now used, or None.

    It counts only if the prompt belongs to this member, the member is invited (a join
    prompt) or active (every other kind), the prompt is
    not used and not expired, no newer prompt of the same kind was made for this member (an
    old button is not current), and the action fits its kind. Marking it used is this one
    update, so two presses cannot both count. Call inside the transaction that also makes
    the change the press asks for, so the change and the use stand or fall together.
    """
    assert conn.in_transaction, "a prompt is used inside the transaction of its change"
    kind = PROMPT_ACTIONS.get(action) if isinstance(action, Action) else None
    if kind is None or not isinstance(prompt_id, str) or not isinstance(member_id, str):
        return None
    return _use(conn, member_id, kind, action.value, now, prompt_id=prompt_id)


def use_text_prompt(
    conn: sqlite3.Connection, member_id: str, kind: PromptKind, now: datetime | None = None
) -> sqlite3.Row | None:
    """The same check for a prompt answered by text (an add prompt: the label), or by a voice
    note or photo (a problem report's send prompt). The member's newest prompt of this kind is
    used, if it is unused and unexpired. Returns it or None."""
    assert conn.in_transaction, "a prompt is used inside the transaction of its change"
    if kind not in TEXT_KINDS | NOTE_KINDS or not isinstance(member_id, str):
        return None
    return _use(conn, member_id, kind, "text", now)


def _use(
    conn: sqlite3.Connection,
    member_id: str,
    kind: PromptKind,
    how: str,
    now: datetime | None,
    *,
    prompt_id: str | None = None,
) -> sqlite3.Row | None:
    """Rule 6 for prompts, in one statement. `prompt_id` None: the newest of this kind."""
    now = now or utc_now()
    stamp = iso(now)
    status = "invited" if kind is PromptKind.JOIN else "active"
    which = "prompt_id = ?" if prompt_id is not None else "1 = 1"
    cursor = conn.execute(
        f"UPDATE prompts SET used_at = ? WHERE {which} AND member_id = ? AND kind = ? "  # noqa: S608
        "AND used_at IS NULL AND expires_at > ? AND EXISTS (SELECT 1 FROM members m "
        "WHERE m.member_id = prompts.member_id AND m.status = ?) AND NOT EXISTS (SELECT 1 "
        "FROM prompts newer WHERE newer.member_id = prompts.member_id "
        "AND newer.kind = prompts.kind AND newer.rowid > prompts.rowid) "
        "RETURNING prompt_id",
        (
            stamp,
            *([prompt_id] if prompt_id is not None else []),
            member_id,
            kind.value,
            stamp,
            status,
        ),
    )
    used = cursor.fetchall()
    if len(used) != 1:
        return None
    prompt_id = used[0]["prompt_id"]
    row = conn.execute("SELECT * FROM prompts WHERE prompt_id = ?", (prompt_id,)).fetchone()
    member = get_member(conn, member_id)
    append_audit(
        conn,
        member["household_id"],
        None,
        "prompt_used",
        {"prompt_id": prompt_id, "kind": kind.value, "action": how, "by": member_id},
        now,
    )
    return row


# ----- agent keys (Phase 2) ----------------------------------------------------------------

AGENT_KEY_PREFIX = "ordr_"


def agent_key_hash(key: str) -> str:
    """SHA-256 hex of the key as sent. The key is 256 random bits, so no salt or stretching."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def has_agent_key(conn: sqlite3.Connection, member_id: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM agent_keys WHERE member_id = ? AND revoked_at IS NULL", (member_id,)
    ).fetchone()
    return row is not None


def create_agent_key(conn: sqlite3.Connection, member_id: str, now: datetime | None = None) -> str:
    """A new key for this active member (an asker, or the approver for one tap). Any older key
    of theirs stops working in the same transaction. Returns the key: the caller shows it once
    and never stores it."""
    assert conn.in_transaction, "a key is made inside the transaction of its press"
    member = get_member(conn, member_id)
    if member is None or member["status"] != "active":
        raise ValueError("only an active member gets an agent key")
    now = now or utc_now()
    replaced = revoke_agent_key(conn, member_id, now, event=None)
    key = AGENT_KEY_PREFIX + secrets.token_urlsafe(32)
    key_id = secrets.token_hex(16)
    conn.execute(
        "INSERT INTO agent_keys (key_id, member_id, key_hash, created_at) VALUES (?, ?, ?, ?)",
        (key_id, member_id, agent_key_hash(key), iso(now)),
    )
    append_audit(
        conn,
        member["household_id"],
        None,
        "agent_key_made",
        {"member_id": member_id, "key_id": key_id, "replaced": replaced},
        now,
    )
    return key


def revoke_agent_key(
    conn: sqlite3.Connection,
    member_id: str,
    now: datetime | None = None,
    *,
    event: str | None = "agent_key_ended",
) -> bool:
    """End this member's live key, if any. True if one was ended."""
    assert conn.in_transaction, "a key is ended inside a transaction"
    now = now or utc_now()
    ended = conn.execute(
        "UPDATE agent_keys SET revoked_at = ? WHERE member_id = ? AND revoked_at IS NULL "
        "RETURNING key_id",
        (iso(now), member_id),
    ).fetchall()
    if ended and event is not None:
        member = get_member(conn, member_id)
        append_audit(
            conn,
            member["household_id"],
            None,
            event,
            {"member_id": member_id, "key_id": ended[0]["key_id"]},
            now,
        )
    return bool(ended)


def member_for_key(conn: sqlite3.Connection, key: str | None) -> sqlite3.Row | None:
    """The member whose live key this is, or None. Looked up on every agent call.

    The status and role are checked by `caller_for`, not here, so a removed asker is refused
    there as on the WhatsApp path."""
    if not isinstance(key, str) or not key.startswith(AGENT_KEY_PREFIX) or len(key) > 200:
        return None
    return conn.execute(
        "SELECT m.* FROM agent_keys k JOIN members m ON m.member_id = k.member_id "
        "WHERE k.key_hash = ? AND k.revoked_at IS NULL",
        (agent_key_hash(key),),
    ).fetchone()


# ----- item memory -------------------------------------------------------------------------


def memory_phrase(heard_as: Any) -> str:
    """The key for what the asker said: whitespace collapsed, lower case. "" if unusable."""
    if not isinstance(heard_as, str):
        return ""
    return " ".join(heard_as.split()).lower()[:MAX_PHRASE]


def remember_items(
    conn: sqlite3.Connection,
    mandate: sqlite3.Row,
    now: datetime | None = None,
    skip: frozenset[tuple[str, str]] = frozenset(),
) -> int:
    """Save the asker's items from a delivered order. Returns rows written.

    Called once per order (PRD v1.5 s. 9D): on the asker's All OK, or 24 h after the check with
    no answer, or at delivery for a self-order. Never for a (sku_id, spin_id) in `skip`: an item
    reported as a problem. Items and phrases come from `request_json` (fixed for life), name and
    pack from `quote_json` (read from the store at PREPARED). A line heard as "haalu; milk" is
    saved under both phrases. A newer order of the same phrase replaces the old choice. The
    `items_remembered` audit row is written even for 0 rows: it marks the order as done.
    """
    assert conn.in_transaction, "memory is written inside a transaction"
    now = now or utc_now()
    request = json.loads(mandate["request_json"])["items"]
    quoted = {
        (ln["sku_id"], ln["spin_id"]): ln for ln in json.loads(mandate["quote_json"])["lines"]
    }
    written = 0
    for item in request:
        line = quoted.get((item["sku_id"], item["spin_id"]))
        if line is None or (item["sku_id"], item["spin_id"]) in skip:
            continue
        for part in str(item.get("heard_as", "")).split(";"):
            phrase = memory_phrase(part)
            if not phrase:
                continue
            conn.execute(
                "INSERT INTO item_memory (member_id, household_id, phrase, sku_id, spin_id, "
                "name, pack, qty, last_confirmed) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (member_id, phrase) DO UPDATE SET sku_id = excluded.sku_id, "
                "spin_id = excluded.spin_id, name = excluded.name, pack = excluded.pack, "
                "qty = excluded.qty, last_confirmed = excluded.last_confirmed",
                (
                    mandate["asker_id"],
                    mandate["household_id"],
                    phrase,
                    item["sku_id"],
                    item["spin_id"],
                    line["name"],
                    line["pack"],
                    item["qty"],
                    iso(now),
                ),
            )
            written += 1
    append_audit(
        conn,
        mandate["household_id"],
        mandate["id"],
        "items_remembered",
        {"member_id": mandate["asker_id"], "rows": written},
        now,
    )
    return written


def forget_product(
    conn: sqlite3.Connection, member_id: str, sku_id: str, spin_id: str, now: datetime | None = None
) -> int:
    """Delete this asker's memory of one product: it was reported as a problem. Returns rows."""
    assert conn.in_transaction, "memory is cleared inside a transaction"
    gone = conn.execute(
        "DELETE FROM item_memory WHERE member_id = ? AND sku_id = ? AND spin_id = ?",
        (member_id, sku_id, spin_id),
    ).rowcount
    if gone:
        member = get_member(conn, member_id)
        append_audit(
            conn,
            member["household_id"],
            None,
            "items_forgotten",
            {"member_id": member_id, "sku_id": sku_id, "rows": gone},
            now,
        )
    return gone


def usuals_for(conn: sqlite3.Connection, member_id: str) -> dict[tuple[str, str], int]:
    """This asker's remembered products: (sku_id, spin_id) -> usual quantity (the newest)."""
    rows = conn.execute(
        "SELECT sku_id, spin_id, qty FROM item_memory WHERE member_id = ? "
        "ORDER BY last_confirmed, rowid",
        (member_id,),
    ).fetchall()
    return {(r["sku_id"], r["spin_id"]): r["qty"] for r in rows}


def memory_count(conn: sqlite3.Connection, member_id: str) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM item_memory WHERE member_id = ?", (member_id,)
    ).fetchone()[0]


def active_askers(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Every active asker across all households, oldest first."""
    return conn.execute(
        "SELECT * FROM members WHERE role = ? AND status = 'active' ORDER BY rowid",
        (Role.PARENT.value,),
    ).fetchall()


def memory_items_for(
    conn: sqlite3.Connection, member_id: str, limit: int = 4
) -> list[dict[str, Any]]:
    """This asker's newest remembered products, deduplicated by (sku_id, spin_id)."""
    rows = conn.execute(
        "SELECT phrase, sku_id, spin_id, name, pack, qty FROM item_memory "
        "WHERE member_id = ? ORDER BY last_confirmed DESC, rowid DESC",
        (member_id,),
    ).fetchall()
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for row in rows:
        key = (row["sku_id"], row["spin_id"])
        if key in seen:
            continue
        seen.add(key)
        out.append(
            {
                "sku_id": row["sku_id"],
                "spin_id": row["spin_id"],
                "name": row["name"],
                "pack": row["pack"],
                "qty": row["qty"],
                "heard_as": row["phrase"],
            }
        )
        if len(out) >= limit:
            break
    return out


def nudged_on(conn: sqlite3.Connection, member_id: str, day_ist: str) -> bool:
    """True if a daily nudge was already sent to this asker on `day_ist` (YYYY-MM-DD)."""
    row = conn.execute(
        "SELECT 1 FROM audit_log WHERE event = 'daily_nudge' "
        "AND json_extract(data_json, '$.member_id') = ? "
        "AND json_extract(data_json, '$.day') = ? LIMIT 1",
        (member_id, day_ist),
    ).fetchone()
    return row is not None


def forget_items(conn: sqlite3.Connection, member_id: str, now: datetime | None = None) -> int:
    """Delete everything remembered for this asker. Returns rows deleted."""
    assert conn.in_transaction, "memory is cleared inside a transaction"
    gone = conn.execute("DELETE FROM item_memory WHERE member_id = ?", (member_id,)).rowcount
    if gone:
        member = get_member(conn, member_id)
        append_audit(
            conn, member["household_id"], None, "items_forgotten", {"member_id": member_id}, now
        )
    return gone


# ----- mandates ----------------------------------------------------------------------------


def create_mandate(
    conn: sqlite3.Connection,
    *,
    household_id: str,
    asker_id: str,
    request_json: str,
    ttl: timedelta,
    now: datetime | None = None,
    held: bool = False,
    approver_id: str | None = None,
    store_account: str | None = None,
) -> str:
    """Reserve the mandate row in WAITING_FOR_CART, with no cart, hash, quote or totals.

    `asker_id` must be an active member of this household: an asker, or the approver for a
    self-order (one tap). It and `request_json` (the items they
    asked for) are saved here and never changed.
    `ttl` sets the first expiry. Release and the move to PREPARED may set a new one. Raises
    OrderAlreadyOpen if the account has an open mandate.

    `held`: start in HELD, in the queue, instead. Raises AlreadyHeld if this asker already has a
    held order, QueueFull if the account has MAX_HELD.
    """
    state = State.HELD if held else State.WAITING_FOR_CART
    if not isinstance(request_json, str) or not request_json:
        raise ValueError("request_json must be non-empty text")
    json.loads(request_json)
    household = conn.execute("SELECT * FROM households WHERE id = ?", (household_id,)).fetchone()
    if household is None:
        raise ValueError("unknown household")
    asker = get_member(conn, asker_id) if isinstance(asker_id, str) else None
    if asker is None or asker["status"] != "active" or asker["household_id"] != household_id:
        raise ValueError("asker must be an active member of this household")
    target = (
        get_member(conn, approver_id)
        if approver_id is not None
        else target_approver_for(conn, household_id, asker)
    )
    assigned_approver = target["member_id"] if target is not None else None
    account = store_account or approver_store_account(household, target)
    now = now or utc_now()
    mandate_id = uuid.uuid4().hex
    try:
        conn.execute(
            "INSERT INTO mandates (id, household_id, asker_id, approver_id, store_account, state, "
            "request_json, nonce, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                mandate_id,
                household_id,
                asker_id,
                assigned_approver,
                account,
                state.value,
                request_json,
                secrets.token_hex(16),
                iso(now),
                iso(now + ttl),
            ),
        )
    except sqlite3.IntegrityError as exc:
        if "max_held" in str(exc):
            raise QueueFull(account) from exc
        if "asker_id" in str(exc):
            raise AlreadyHeld(asker_id) from exc
        if "store_account" in str(exc):
            raise OrderAlreadyOpen(household["store_account"]) from exc
        raise
    append_audit(conn, household_id, mandate_id, "mandate_created", {"state": state.value}, now)
    return mandate_id


def get_mandate(conn: sqlite3.Connection, mandate_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM mandates WHERE id = ?", (mandate_id,)).fetchone()


def _is_whole(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _prepare_fields(fields: Mapping[str, Any]) -> dict[str, Any]:
    """Check and convert what the move to PREPARED saves. `expires_at` is an aware datetime."""
    out = dict(fields)
    if missing := [name for name in CART_FIELDS if out.get(name) in (None, "")]:
        raise ValueError(f"PREPARED needs {missing}")
    if not (_is_whole(out["total_paise"]) and _is_whole(out["max_total_paise"])):
        raise ValueError("totals must be whole paise")
    if not 0 < out["total_paise"] <= out["max_total_paise"]:
        raise ValueError("total must be above zero and at or below the ceiling")
    if "is_duplicate" in out:
        out["is_duplicate"] = int(bool(out["is_duplicate"]))
    if "expires_at" in out:
        out["expires_at"] = _expiry(out["expires_at"])
    return out


def _expiry(expires: Any) -> str:
    if not isinstance(expires, datetime) or expires.tzinfo is None:
        raise ValueError("expires_at must be a datetime with a timezone")
    return iso(expires)


def transition(
    conn: sqlite3.Connection,
    mandate_id: str,
    old: State,
    new: State,
    *,
    event: str,
    data: Mapping[str, Any] | None = None,
    outbox: Sequence[OutboxMsg] = (),
    set_fields: Mapping[str, Any] | None = None,
    now: datetime | None = None,
    review_url: str = "",
) -> bool:
    """Move `old` to `new` in one atomic update. True only if this call made the move.

    False means the mandate was no longer in `old` (someone else won). Nothing is written
    then: no audit row, no outbox rows. Call inside `Database.tx()`.

    The move to PREPARED must set every column in CART_FIELDS. Each outbox payload gets this
    `mandate_id`.
    """
    if new not in TRANSITIONS.get(old, frozenset()):
        raise IllegalTransition(f"{old} to {new}")
    assert conn.in_transaction, "state changes run inside a transaction"
    extra = dict(set_fields or {})
    if unknown := set(extra) - SETTABLE - SETTABLE_ON.get((old, new), frozenset()):
        raise ValueError(f"cannot set {sorted(unknown)} on {old} to {new}")
    if (old, new) == PREPARE_MOVE:
        extra = _prepare_fields(extra)
    elif (old, new) == RELEASE_MOVE:
        extra = {"expires_at": _expiry(extra.get("expires_at"))}
    assignments = ", ".join(["state = ?", *(f"{column} = ?" for column in extra)])
    cursor = conn.execute(
        f"UPDATE mandates SET {assignments} WHERE id = ? AND state = ?",  # noqa: S608
        (new.value, *extra.values(), mandate_id, old.value),
    )
    if cursor.rowcount != 1:
        return False
    row = get_mandate(conn, mandate_id)
    assert row is not None
    household_id = row["household_id"]
    append_audit(
        conn,
        household_id,
        mandate_id,
        event,
        {**(data or {}), "from": old.value, "to": new.value},
        now,
    )
    for msg in outbox:
        payload = {**msg.payload, "mandate_id": mandate_id}
        enqueue(conn, household_id, OutboxMsg(msg.to_role, msg.kind, payload))
    if new is State.NEEDS_REVIEW:
        payload = {"mandate_id": mandate_id, "order_id": row["order_id"], "reason": row["reason"]}
        for role in (Role.KID, Role.PARENT):
            # The approver's copy links to the order in the store app (PRD v1.5 s. 9E).
            body = {**payload, "url": review_url} if role is Role.KID and review_url else payload
            if role is Role.PARENT:  # the asker's copy names the approver (UX-C)
                approver = approver_of(conn, household_id)
                body = {**body, "approver_label": approver["label"] if approver else ""}
            enqueue(conn, household_id, OutboxMsg(role, "needs_review", body))
    return True


def request_stop(conn: sqlite3.Connection, mandate_id: str, now: datetime | None = None) -> bool:
    """A Stop after COMMITTING began. True if this call set it. Not a state change."""
    now = now or utc_now()
    cursor = conn.execute(
        "UPDATE mandates SET stop_requested_at = ? WHERE id = ? AND stop_requested_at IS NULL "
        "AND state IN ('COMMITTING', 'PLACED_PENDING_PAYMENT')",
        (iso(now), mandate_id),
    )
    if cursor.rowcount != 1:
        return False
    row = get_mandate(conn, mandate_id)
    assert row is not None
    append_audit(conn, row["household_id"], mandate_id, "stop_requested", {}, now)
    return True


def record_order(
    conn: sqlite3.Connection,
    mandate_id: str,
    order_id: str,
    paas_id: str,
    now: datetime | None = None,
) -> None:
    """Save what checkout returned while still COMMITTING, so a crash keeps the order ID."""
    cursor = conn.execute(
        "UPDATE mandates SET order_id = ?, paas_id = ? WHERE id = ? AND state = 'COMMITTING'",
        (order_id, paas_id, mandate_id),
    )
    if cursor.rowcount != 1:
        raise RuntimeError("order recorded outside COMMITTING")
    row = get_mandate(conn, mandate_id)
    assert row is not None
    append_audit(
        conn, row["household_id"], mandate_id, "checkout_returned", {"order_id": order_id}, now
    )


def mark_reviewed(conn: sqlite3.Connection, mandate_id: str, now: datetime | None = None) -> bool:
    """The kid tapped "I have checked it". Unblocks the account. True if this call did it."""
    now = now or utc_now()
    cursor = conn.execute(
        "UPDATE mandates SET reviewed_at = ? "
        "WHERE id = ? AND state = 'NEEDS_REVIEW' AND reviewed_at IS NULL",
        (iso(now), mandate_id),
    )
    if cursor.rowcount != 1:
        return False
    row = get_mandate(conn, mandate_id)
    assert row is not None
    append_audit(conn, row["household_id"], mandate_id, "reviewed", {}, now)
    return True


# ----- actions seen ------------------------------------------------------------------------


def claim_action(conn: sqlite3.Connection, message_id: str) -> bool:
    """True the first time a message ID is seen, False for every repeat."""
    cursor = conn.execute(
        "INSERT OR IGNORE INTO actions_seen (message_id) VALUES (?)", (message_id,)
    )
    return cursor.rowcount == 1


def set_action_code(conn: sqlite3.Connection, message_id: str, code: str) -> None:
    conn.execute("UPDATE actions_seen SET code = ? WHERE message_id = ?", (code, message_id))


def action_code(conn: sqlite3.Connection, message_id: str) -> str | None:
    row = conn.execute(
        "SELECT code FROM actions_seen WHERE message_id = ?", (message_id,)
    ).fetchone()
    return row["code"] if row else None


# ----- restart and expiry ------------------------------------------------------------------


def recover_on_start(db: Database, now: datetime | None = None) -> list[tuple[str, State]]:
    """Run once at start. APPROVED to EXPIRED. COMMITTING to NEEDS_REVIEW, never a retry."""
    plan = {State.APPROVED: State.EXPIRED, State.COMMITTING: State.NEEDS_REVIEW}
    done: list[tuple[str, State]] = []
    with db.tx() as conn:
        rows = conn.execute(
            "SELECT id, state FROM mandates WHERE state IN ('APPROVED', 'COMMITTING')"
        ).fetchall()
        for row in rows:
            old, new = State(row["state"]), plan[State(row["state"])]
            if new is State.EXPIRED:
                outbox = [OutboxMsg(Role.KID, "expired", {})]
            else:
                outbox = []  # transition() tells both people
            if transition(
                conn,
                row["id"],
                old,
                new,
                event="restart_recovery",
                set_fields={"reason": "restart"},
                outbox=outbox,
                now=now,
            ):
                done.append((row["id"], new))
    return done


def expire_one(conn: sqlite3.Connection, row: sqlite3.Row, now: datetime) -> bool:
    """Expire this mandate if it is past `expires_at`. True if it is past, whoever moved it."""
    if row["expires_at"] > iso(now):
        return False
    old = State(row["state"])
    outbox = [OutboxMsg(Role.PARENT, "expired", {})]
    if old not in (State.HELD, State.PREPARED, State.WAITING_FOR_CART):  # no card yet
        outbox.append(OutboxMsg(Role.KID, "expired", {}))
    transition(conn, row["id"], old, State.EXPIRED, event="expired", outbox=outbox, now=now)
    return True


def expire_due(db: Database, now: datetime | None = None) -> list[str]:
    """Expire mandates past `expires_at` that have not reached COMMITTING."""
    now = now or utc_now()
    expirable = [s for s in State if State.EXPIRED in TRANSITIONS.get(s, frozenset())]
    marks = ", ".join("?" for _ in expirable)
    with db.tx() as conn:
        rows = conn.execute(
            f"SELECT * FROM mandates WHERE state IN ({marks}) AND expires_at <= ?",  # noqa: S608
            (*[s.value for s in expirable], iso(now)),
        ).fetchall()
        return [row["id"] for row in rows if expire_one(conn, row, now)]


# ----- the queue (PRD v1.5 s. 6) -----------------------------------------------------------


def held_count(conn: sqlite3.Connection, store_account: str) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM mandates WHERE store_account = ? AND state = 'HELD'",
        (store_account,),
    ).fetchone()[0]


def next_held(conn: sqlite3.Connection, store_account: str) -> sqlite3.Row | None:
    """The oldest held order for this account: first in, first out."""
    return conn.execute(
        "SELECT * FROM mandates WHERE store_account = ? AND state = 'HELD' "
        "ORDER BY created_at, rowid LIMIT 1",
        (store_account,),
    ).fetchone()


def account_busy(conn: sqlite3.Connection, store_account: str) -> bool:
    """An open mandate, or a NEEDS_REVIEW not yet reviewed, has this account."""
    marks = ", ".join("?" for _ in OPEN_STATES)
    row = conn.execute(
        f"SELECT 1 FROM mandates WHERE store_account = ? AND (state IN ({marks}) "  # noqa: S608
        "OR (state = 'NEEDS_REVIEW' AND reviewed_at IS NULL)) LIMIT 1",
        (store_account, *[s.value for s in OPEN_STATES]),
    ).fetchone()
    return row is not None


def pause_releases(
    conn: sqlite3.Connection, household_id: str, store_account: str, now: datetime
) -> None:
    """After "Not now": no held order is released for RELEASE_PAUSE. A new tap starts it again."""
    until = now + RELEASE_PAUSE
    conn.execute(
        "INSERT INTO release_pauses (store_account, until, set_at) VALUES (?, ?, ?) "
        "ON CONFLICT (store_account) DO UPDATE SET until = excluded.until, "
        "set_at = excluded.set_at",
        (store_account, iso(until), iso(now)),
    )
    append_audit(conn, household_id, None, "releases_paused", {"until": iso(until)}, now)


def releases_paused(conn: sqlite3.Connection, store_account: str, now: datetime) -> bool:
    row = conn.execute(
        "SELECT until FROM release_pauses WHERE store_account = ?", (store_account,)
    ).fetchone()
    return row is not None and row["until"] > iso(now)


def end_pause(
    conn: sqlite3.Connection, household_id: str, store_account: str, now: datetime
) -> bool:
    """The store cart was seen empty. True if a pause was still on."""
    on = releases_paused(conn, store_account, now)
    conn.execute("DELETE FROM release_pauses WHERE store_account = ?", (store_account,))
    if on:
        append_audit(conn, household_id, None, "releases_resumed", {"why": "cart_empty"}, now)
    return on


# ----- approver reminder (PRD v1.5 s. 8) ---------------------------------------------------


def reminders_due(conn: sqlite3.Connection, now: datetime, after: timedelta) -> list[sqlite3.Row]:
    """Cards still waiting for the approver `after` since the asker's latest Confirm, with no
    Stop request and no reminder yet. Oldest first."""
    return conn.execute(
        "SELECT m.* FROM mandates m JOIN (SELECT mandate_id, MAX(ts) AS ts FROM audit_log "
        "WHERE event = 'parent_confirmed' GROUP BY mandate_id) c ON c.mandate_id = m.id "
        "WHERE m.state = ? AND m.stop_requested_at IS NULL AND c.ts <= ? "
        "AND NOT EXISTS (SELECT 1 FROM reminders r WHERE r.mandate_id = m.id) "
        "ORDER BY c.ts, m.rowid",
        (State.PARENT_CONFIRMED.value, iso(now - after)),
    ).fetchall()


def reminder_due(
    conn: sqlite3.Connection, mandate_id: str, now: datetime, after: timedelta
) -> bool:
    """True if `reminders_due` would list this card with this delay (a household's own)."""
    return any(r["id"] == mandate_id for r in reminders_due(conn, now, after))


def mark_reminded(conn: sqlite3.Connection, mandate_id: str, now: datetime) -> bool:
    """True only the first time for this mandate. Call in the transaction that queues the
    reminder, so the row and the messages go together or not at all."""
    assert conn.in_transaction, "a reminder is marked in the transaction that sends it"
    return (
        conn.execute(
            "INSERT OR IGNORE INTO reminders (mandate_id, sent_at) VALUES (?, ?)",
            (mandate_id, iso(now)),
        ).rowcount
        == 1
    )


# ----- delivery tracking (PRD v1.5 s. 9C) --------------------------------------------------
# No new table: the stage sent for each paid order is an audit row, so it survives a restart
# and the log shows it. Paid time is the "paid" audit row.

DELIVERY_EVENT = "delivery_stage"
_PAID_AT = (
    "SELECT mandate_id, MAX(ts) AS ts FROM audit_log WHERE event = 'paid' GROUP BY mandate_id"
)


def tracking_due(conn: sqlite3.Connection, now: datetime, window: timedelta) -> list[sqlite3.Row]:
    """PAID orders paid within `window` whose DELIVERED stage has not been sent. Oldest first.
    Anything not PAID (UNPAID, BLOCKED, NEEDS_REVIEW, ...) is never tracked."""
    return conn.execute(
        f"SELECT m.*, p.ts AS paid_at FROM mandates m JOIN ({_PAID_AT}) p "  # noqa: S608
        "ON p.mandate_id = m.id WHERE m.state = ? AND m.order_id IS NOT NULL AND p.ts > ? "
        "AND NOT EXISTS (SELECT 1 FROM audit_log a WHERE a.mandate_id = m.id "
        "AND a.event = ? AND json_extract(a.data_json, '$.stage') = 'DELIVERED') "
        "ORDER BY p.ts, m.rowid",
        (State.PAID.value, iso(now - window), DELIVERY_EVENT),
    ).fetchall()


def latest_paid(
    conn: sqlite3.Connection, asker_id: str, now: datetime, window: timedelta
) -> sqlite3.Row | None:
    """This asker's most recently paid order, if it was paid within `window`."""
    rows = recent_paid(conn, asker_id, now, window, limit=1)
    return rows[0] if rows else None


def recent_paid(
    conn: sqlite3.Connection, asker_id: str, now: datetime, window: timedelta, *, limit: int = 5
) -> list[sqlite3.Row]:
    """This asker's paid orders within `window`, newest first."""
    return conn.execute(
        f"SELECT m.*, p.ts AS paid_at FROM mandates m JOIN ({_PAID_AT}) p "  # noqa: S608
        "ON p.mandate_id = m.id WHERE m.asker_id = ? AND m.state = ? "
        "AND m.order_id IS NOT NULL AND p.ts > ? ORDER BY p.ts DESC, m.rowid DESC LIMIT ?",
        (asker_id, State.PAID.value, iso(now - window), limit),
    ).fetchall()


def prepared_open(conn: sqlite3.Connection, asker_id: str, now: datetime) -> bool:
    """True if this asker has an unexpired PREPARED order waiting for Confirm."""
    return (
        conn.execute(
            "SELECT 1 FROM mandates WHERE asker_id = ? AND state = ? AND expires_at > ? LIMIT 1",
            (asker_id, State.PREPARED.value, iso(now)),
        ).fetchone()
        is not None
    )


def latest_order(conn: sqlite3.Connection, asker_id: str, since: datetime) -> sqlite3.Row | None:
    """This asker's newest order of any state, made after `since` (PRD v1.5 s. 9E: "where is
    my order" before payment too). Read only."""
    return conn.execute(
        "SELECT * FROM mandates WHERE asker_id = ? AND created_at > ? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (asker_id, iso(since)),
    ).fetchone()


def last_delivery_stage(conn: sqlite3.Connection, mandate_id: str) -> str | None:
    """The last stage already sent for this order, or None."""
    row = conn.execute(
        "SELECT json_extract(data_json, '$.stage') AS stage FROM audit_log "
        "WHERE mandate_id = ? AND event = ? ORDER BY seq DESC LIMIT 1",
        (mandate_id, DELIVERY_EVENT),
    ).fetchone()
    return row["stage"] if row is not None else None


# ----- after delivery (PRD v1.5 s. 9D) -----------------------------------------------------
# No new table, as for tracking: what happened to a delivered order is in its audit rows.
# `arrival_asked` (the check was sent), `arrival_ok`, `problem_reported` (item and reason only),
# `items_remembered` (memory saved, once). Delivered time is the DELIVERED `delivery_stage` row.

_DELIVERED_AT = (
    "SELECT mandate_id, MIN(ts) AS ts FROM audit_log WHERE event = 'delivery_stage' "
    "AND json_extract(data_json, '$.stage') = 'DELIVERED' GROUP BY mandate_id"
)


def delivered_orders(conn: sqlite3.Connection, since: datetime) -> list[sqlite3.Row]:
    """PAID orders the store said were DELIVERED after `since`, oldest first, with
    `delivered_at`, `asked_at` (the check, or None) and `remembered` (0 or 1)."""
    return conn.execute(
        f"SELECT m.*, d.ts AS delivered_at, "  # noqa: S608
        "(SELECT MIN(a.ts) FROM audit_log a WHERE a.mandate_id = m.id "
        "AND a.event = 'arrival_asked') AS asked_at, "
        "EXISTS (SELECT 1 FROM audit_log a WHERE a.mandate_id = m.id "
        "AND a.event = 'items_remembered') AS remembered "
        f"FROM mandates m JOIN ({_DELIVERED_AT}) d ON d.mandate_id = m.id "
        "WHERE m.state = ? AND d.ts > ? ORDER BY d.ts, m.rowid",
        (State.PAID.value, iso(since)),
    ).fetchall()


def latest_delivered(
    conn: sqlite3.Connection, asker_id: str, since: datetime
) -> sqlite3.Row | None:
    """This asker's most recently delivered PAID order, if delivered after `since`."""
    return conn.execute(
        f"SELECT m.*, d.ts AS delivered_at FROM mandates m JOIN ({_DELIVERED_AT}) d "  # noqa: S608
        "ON d.mandate_id = m.id WHERE m.asker_id = ? AND m.state = ? AND d.ts > ? "
        "ORDER BY d.ts DESC, m.rowid DESC LIMIT 1",
        (asker_id, State.PAID.value, iso(since)),
    ).fetchone()


def has_event(conn: sqlite3.Connection, mandate_id: str, event: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM audit_log WHERE mandate_id = ? AND event = ? LIMIT 1",
            (mandate_id, event),
        ).fetchone()
        is not None
    )


def problem_items(conn: sqlite3.Connection, mandate_id: str) -> frozenset[tuple[str, str]]:
    """(sku_id, spin_id) of every item reported as a problem on this order."""
    rows = conn.execute(
        "SELECT json_extract(data_json, '$.sku_id') AS sku, "
        "json_extract(data_json, '$.spin_id') AS spin FROM audit_log "
        "WHERE mandate_id = ? AND event = 'problem_reported'",
        (mandate_id,),
    ).fetchall()
    return frozenset((r["sku"], r["spin"]) for r in rows)


def prompt_open(conn: sqlite3.Connection, member_id: str, kind: PromptKind, now: datetime) -> bool:
    """True if this member has an unused, unexpired prompt of this kind. A hint only: a press
    or text answer is still checked by `use_prompt` / `use_text_prompt`."""
    return (
        conn.execute(
            "SELECT 1 FROM prompts WHERE member_id = ? AND kind = ? AND used_at IS NULL "
            "AND expires_at > ? LIMIT 1",
            (member_id, kind.value, iso(now)),
        ).fetchone()
        is not None
    )


def close_prompt(conn: sqlite3.Connection, prompt_id: str, now: datetime) -> bool:
    """Mark an expired, unused prompt used, for a sweep that acts on it (a problem report whose
    5 minutes passed). False if it was used meanwhile."""
    assert conn.in_transaction, "a prompt is closed inside the transaction of its change"
    return (
        conn.execute(
            "UPDATE prompts SET used_at = ? WHERE prompt_id = ? AND used_at IS NULL",
            (iso(now), prompt_id),
        ).rowcount
        == 1
    )
