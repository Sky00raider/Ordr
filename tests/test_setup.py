"""`python -m ordr.setup` and the bot's member lookup client (PRD v1.5 section 2)."""

import argparse
import json

import httpx
import pytest

from ordr import setup
from ordr.bot.gate_client import GateUnavailable, HttpGate
from ordr.gate import db as gdb
from ordr.gate.db import Database
from ordr.gate.store_client import StoreClient
from ordr.setup import MemberSpec, SetupError, create_household_with_members, setup_from_store
from ordr.store.server import STORE
from ordr.store.server import mcp as store_mcp
from ordr.store.state import ADDRESSES

APPROVER = MemberSpec("Niranjan", "919800000002", "en")
AMMA = MemberSpec("Amma", "919800000001", "kn", voice=True)
COOK = MemberSpec("Lakshmi cook", "919800000003", "kn")


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "gate.db")
    yield database
    database.close()


def members(db) -> list:
    return db.conn().execute("SELECT * FROM members ORDER BY joined_at, rowid").fetchall()


async def test_setup_makes_the_household_with_the_stores_own_address(db):
    STORE.reset()
    result = await setup_from_store(db, StoreClient(store_mcp), approver=APPROVER, askers=[AMMA])
    [home] = db.conn().execute("SELECT * FROM households").fetchall()
    assert home["id"] == result.household_id
    assert (home["address_id"], home["address_text"]) == (
        ADDRESSES[0]["id"],
        ADDRESSES[0]["addressLine"],
    )
    assert home["store_account"] == setup.DEMO_ACCOUNT
    approver, amma = members(db)
    assert (approver["member_id"], approver["role"]) == (result.approver_id, "kid")
    assert (amma["member_id"], amma["role"], amma["lang"], amma["voice"]) == (
        result.asker_ids[0],
        "parent",
        "kn",
        1,
    )


def test_setup_with_no_askers_makes_only_the_approver(db):
    result = create_household_with_members(db, address_id="a", address_text="t", approver=APPROVER)
    assert result.asker_ids == [] and [m["role"] for m in members(db)] == ["kid"]


def test_setup_refuses_to_run_twice(db):
    create_household_with_members(db, address_id="a", address_text="t", approver=APPROVER)
    with pytest.raises(SetupError, match="delete") as err:
        create_household_with_members(
            db, address_id="a", address_text="t", approver=COOK, askers=[AMMA]
        )
    assert "919800000003" not in str(err.value)
    assert len(members(db)) == 1


@pytest.mark.parametrize(
    ("askers", "word"),
    [
        ([MemberSpec("Amma", "+91 98", "kn")], "digits"),
        ([MemberSpec("x" * 41, "919800000001", "kn")], "label"),
        ([MemberSpec("Amma", "919800000001", "hi")], "language"),
        ([MemberSpec("Amma", APPROVER.number, "kn")], "once"),
        ([AMMA, MemberSpec("Again", AMMA.number, "en")], "once"),
        ([MemberSpec(f"A{n}", f"91980000001{n}", "en") for n in range(6)], "at most 5"),
    ],
)
def test_bad_setup_writes_nothing_and_echoes_no_number(db, askers, word):
    with pytest.raises(SetupError, match=word) as err:
        create_household_with_members(
            db, address_id="a", address_text="t", approver=APPROVER, askers=askers
        )
    for spec in askers:
        assert spec.number not in str(err.value) or len(spec.number) < 6
    assert db.conn().execute("SELECT COUNT(*) FROM households").fetchone()[0] == 0
    assert members(db) == []


def test_the_asker_argument_is_label_number_language_and_voice():
    assert setup.parse_asker("Amma, 919800000001, kn") == AMMA
    assert setup.parse_asker("Lakshmi cook,919800000003,kn,text") == COOK
    for bad in ("Amma,9198", "Amma,9198,kn,loud", "a,b,c,d,e"):
        with pytest.raises(argparse.ArgumentTypeError):
            setup.parse_asker(bad)


def test_the_command_line_needs_an_approver_and_reads_askers():
    parser = setup.build_parser()
    args = parser.parse_args(
        ["--approver", "919800000002", "--approver-label", "Niranjan", "--asker", "Amma,9198,kn"]
    )
    assert (args.approver, args.approver_lang, args.approver_voice) == ("919800000002", "en", False)
    assert [a.label for a in args.asker] == ["Amma"]
    with pytest.raises(SystemExit):
        parser.parse_args(["--approver-label", "Niranjan"])


def test_main_prints_counts_only(tmp_path, monkeypatch, capsys):
    STORE.reset()
    monkeypatch.setattr(setup, "StoreClient", lambda url: StoreClient(store_mcp))
    monkeypatch.setenv("DB_PATH", str(tmp_path / "cli.db"))
    setup.main(
        [
            "--approver",
            "919800000002",
            "--approver-label",
            "Niranjan",
            "--asker",
            "Amma,919800000001,kn",
        ]
    )
    out = capsys.readouterr()
    assert "1 approver, 1 asker" in out.out
    assert "919800000001" not in out.out + out.err and "Amma" not in out.out + out.err
    with pytest.raises(SystemExit):
        setup.main(["--approver", "919800000002", "--approver-label", "Niranjan"])
    assert "delete" in capsys.readouterr().err
    check = Database(tmp_path / "cli.db")
    try:
        assert gdb.member_for_number(check.conn(), "919800000001")["label"] == "Amma"
    finally:
        check.close()


# ----- the bot's client ----------------------------------------------------------------------


def client_for(handler) -> HttpGate:
    transport = httpx.MockTransport(handler)
    return HttpGate(
        "http://gate", "t" * 40, httpx.AsyncClient(base_url="http://gate", transport=transport)
    )


async def test_the_client_sends_the_number_in_the_header_only():
    seen = {}

    def handler(request):
        seen["number"] = request.headers.get("x-ordr-number")
        seen["token"] = request.headers.get("x-ordr-internal")
        seen["query"] = request.url.query.decode()
        return httpx.Response(
            200,
            json={"member_id": "m", "role": "parent", "lang": "kn", "voice": True, "label": "A"},
        )

    found = await client_for(handler).member("919800000001")
    assert found["role"] == "parent" and found["lang"] == "kn"
    assert seen == {"number": "919800000001", "token": "t" * 40, "query": ""}


async def test_the_client_says_none_for_unknown_and_raises_for_anything_odd():
    assert await client_for(lambda r: httpx.Response(404, json={})).member("1") is None
    for response in (
        httpx.Response(500),
        httpx.Response(403),
        httpx.Response(200, json={"role": "admin"}),
        httpx.Response(200, text="not json"),
    ):
        with pytest.raises(GateUnavailable):
            await client_for(lambda r, out=response: out).member("1")


async def test_the_client_reports_an_event_with_fixed_words_only():
    seen = {}

    def handler(request):
        seen["path"] = request.url.path
        seen["number"] = request.headers.get("x-ordr-number")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"ok": True})

    await client_for(handler).event("919800000001", "question_blocked", "digits")
    assert seen == {
        "path": "/internal/event",
        "number": "919800000001",
        "body": {"event": "question_blocked", "why": "digits"},
    }
