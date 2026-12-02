"""Members table (PRD v1.5 section 2): one approver, up to 5 askers, one number in one household."""

import sqlite3
from datetime import timedelta

import pytest

from ordr.contracts import Role
from ordr.gate import db as gdb
from ordr.gate.db import Database, MemberError

REQUEST = '{"items":[{"heard_as":"milk","qty":1,"sku_id":"s","spin_id":"p"}]}'


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "gate.db")
    yield database
    database.close()


def home(conn, account: str = "acct") -> str:
    return gdb.create_household(conn, store_account=account, address_id="addr", address_text="home")


def add(conn, hid: str, role: Role, number: str, **more) -> str:
    fields = {"label": f"Member {number}", "lang": "kn", "voice": True} | more
    return gdb.add_member(conn, household_id=hid, role=role, number=number, **fields)


def test_a_member_gets_a_random_id_and_keeps_it(db):
    with db.tx() as conn:
        hid = home(conn)
        a = add(conn, hid, Role.PARENT, "1001")
        b = add(conn, hid, Role.PARENT, "1002")
    assert a != b and len(a) == 32 and int(a, 16) >= 0
    for column, value in (
        ("member_id", "x"),
        ("household_id", "x"),
        ("role", "kid"),
        ("number", "1009"),
    ):
        with pytest.raises(sqlite3.DatabaseError, match="member_fixed"), db.tx() as conn:
            conn.execute(f"UPDATE members SET {column} = ? WHERE member_id = ?", (value, a))  # noqa: S608
    with db.tx() as conn:  # label, language and voice may change
        conn.execute(
            "UPDATE members SET label = 'Ajji', lang = 'en', voice = 0 WHERE member_id = ?", (a,)
        )


def test_one_approver_per_household(db):
    with db.tx() as conn:
        hid = home(conn)
        add(conn, hid, Role.KID, "2001")
    with db.tx() as conn:
        add(conn, hid, Role.KID, "2002")
    with pytest.raises(MemberError) as exc, db.tx() as conn:
        add(conn, hid, Role.KID, "2003")
    assert exc.value.code == "approver_exists"


def test_at_most_five_askers(db):
    with db.tx() as conn:
        hid = home(conn)
        ids = [add(conn, hid, Role.PARENT, f"100{n}") for n in range(gdb.MAX_ASKERS)]
    with pytest.raises(MemberError) as exc, db.tx() as conn:
        add(conn, hid, Role.PARENT, "1099")
    assert exc.value.code == "too_many_askers"
    with db.tx() as conn:  # a removed asker frees a place
        assert gdb.remove_member(conn, ids[0])
        add(conn, hid, Role.PARENT, "1099")
    with pytest.raises(sqlite3.DatabaseError, match="member_status"), db.tx() as conn:
        conn.execute("UPDATE members SET status = 'active' WHERE member_id = ?", (ids[0],))


def test_one_number_in_one_household_only(db):
    with db.tx() as conn:
        first, second = home(conn, "a1"), home(conn, "a2")
        member = add(conn, first, Role.PARENT, "1001")
    for hid, role in ((first, Role.PARENT), (second, Role.PARENT), (second, Role.KID)):
        with pytest.raises(MemberError) as exc, db.tx() as conn:
            add(conn, hid, role, "1001")
        assert exc.value.code == "number_taken"
    with db.tx() as conn:  # once removed, the number may join somewhere else
        gdb.remove_member(conn, member)
        add(conn, second, Role.PARENT, "1001")
    assert gdb.member_for_number(db.conn(), "1001")["household_id"] == second


@pytest.mark.parametrize(
    ("more", "code"),
    [
        ({"number": "+911234"}, "bad_number"),
        ({"number": "12 34"}, "bad_number"),
        ({"number": "1" * 21}, "bad_number"),
        ({"number": ""}, "bad_number"),
        ({"label": "   "}, "bad_label"),
        ({"label": "x" * 41}, "bad_label"),
        ({"lang": "hi"}, "bad_lang"),
        ({"role": "parent"}, "bad_role"),
    ],
)
def test_bad_members_are_refused(db, more, code):
    with db.tx() as conn:
        hid = home(conn)
    fields = {
        "household_id": hid,
        "role": Role.PARENT,
        "label": "Amma",
        "number": "1001",
        "lang": "en",
        "voice": False,
    } | more
    with pytest.raises(MemberError) as exc, db.tx() as conn:
        gdb.add_member(conn, **fields)
    assert exc.value.code == code


def test_labels_are_one_line(db):
    with db.tx() as conn:
        mid = add(conn, home(conn), Role.PARENT, "1001", label="  Lakshmi\n  cook ")
    assert gdb.get_member(db.conn(), mid)["label"] == "Lakshmi cook"


def test_a_removed_member_is_not_found_by_number(db):
    with db.tx() as conn:
        mid = add(conn, home(conn), Role.PARENT, "1001")
        assert gdb.remove_member(conn, mid)
        assert not gdb.remove_member(conn, mid)
    assert gdb.member_for_number(db.conn(), "1001") is None
    assert gdb.member_for_number(db.conn(), " 1001 ") is None
    assert gdb.get_member(db.conn(), mid)["status"] == "removed"  # kept for the log


def test_adding_and_removing_is_logged_without_numbers_or_labels(db):
    with db.tx() as conn:
        mid = add(conn, home(conn), Role.PARENT, "98765", label="Secret Name")
        gdb.remove_member(conn, mid)
    rows = db.conn().execute("SELECT event, data_json FROM audit_log").fetchall()
    assert [r["event"] for r in rows] == ["member_added", "member_removed"]
    assert not any("98765" in r["data_json"] or "Secret" in r["data_json"] for r in rows)
    assert gdb.verify_chain(db.conn())


def test_a_mandate_needs_an_active_member_of_its_own_household(db):
    with db.tx() as conn:
        hid, other = home(conn, "a1"), home(conn, "a2")
        add(conn, hid, Role.KID, "2001")
        stranger = add(conn, other, Role.PARENT, "1002")
        stranger_approver = add(conn, other, Role.KID, "2002")
        removed = add(conn, hid, Role.PARENT, "1003")
        gdb.remove_member(conn, removed)
    for who in (stranger, stranger_approver, removed, "nobody"):
        with pytest.raises(ValueError, match="asker"), db.tx() as conn:
            gdb.create_mandate(
                conn, household_id=hid, asker_id=who, request_json=REQUEST, ttl=timedelta(1)
            )


def test_the_approver_may_be_the_asker_of_their_own_mandate(db):
    """One tap (PRD v1.5 s. 11): an order from the approver's own AI."""
    with db.tx() as conn:
        hid = home(conn)
        approver = add(conn, hid, Role.KID, "2001")
        mid = gdb.create_mandate(
            conn, household_id=hid, asker_id=approver, request_json=REQUEST, ttl=timedelta(1)
        )
        assert gdb.is_self_order(conn, mid)


def test_the_asker_of_a_mandate_is_fixed(db):
    with db.tx() as conn:
        hid = home(conn)
        a = add(conn, hid, Role.PARENT, "1001")
        b = add(conn, hid, Role.PARENT, "1002")
        mid = gdb.create_mandate(
            conn, household_id=hid, asker_id=a, request_json=REQUEST, ttl=timedelta(1)
        )
    with pytest.raises(sqlite3.DatabaseError, match="seal_asker"), db.tx() as conn:
        conn.execute("UPDATE mandates SET asker_id = ? WHERE id = ?", (b, mid))


def test_outbox_rows_go_to_the_asker_who_made_the_order(db):
    with db.tx() as conn:
        hid = home(conn)
        approver = add(conn, hid, Role.KID, "2001")
        a = add(conn, hid, Role.PARENT, "1001")
        b = add(conn, hid, Role.PARENT, "1002")
        mid = gdb.create_mandate(
            conn, household_id=hid, asker_id=b, request_json=REQUEST, ttl=timedelta(1)
        )
        gdb.enqueue(conn, hid, gdb.OutboxMsg(Role.PARENT, "stopped", {"mandate_id": mid}))
        gdb.enqueue(conn, hid, gdb.OutboxMsg(Role.KID, "stopped", {"mandate_id": mid}))
        with pytest.raises(RuntimeError):  # an asker message must name its mandate
            gdb.enqueue(conn, hid, gdb.OutboxMsg(Role.PARENT, "stopped", {}))
    to = [r["member_id"] for r in db.conn().execute("SELECT member_id FROM outbox ORDER BY id")]
    assert to == [b, approver]
    assert a not in to
