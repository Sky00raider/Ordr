"""Phase 2 part 1 (PRD v1.5 s. 11): agent keys and the public agent endpoint.

Keys: made and ended only by the asker's own tap, shown once, only the hash stored. Endpoint:
Bearer key auth, the same five tools, no checkout, no press, the internal token never works.
"""

import re
import socket
import threading
import time
import uuid

import httpx
import pytest
import uvicorn
from bot_fakes import KID as BOT_KID
from bot_fakes import PARENT as BOT_PARENT
from bot_fakes import FakeChannel, FakeGate, ForbiddenReplier, press, text
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.exceptions import ToolError
from gate_fakes import make_household
from test_app import KID, PARENT, TOKEN, Live, make_app, settings_for
from test_service import ATTA, MILK, item

from ordr.bot import texts
from ordr.bot.pipeline import Pipeline
from ordr.bot.seen import SeenStore
from ordr.contracts import Action, PromptKind, Role
from ordr.gate import agent as agent_mod
from ordr.gate import db as gdb
from ordr.gate.agent import Limits, bearer, create_agent_app
from ordr.gate.app import StartupError, check_settings
from ordr.gate.messages import agent_key_text, render
from ordr.store.state import ADDRESSES

KEY_RE = re.compile(r"ordr_[A-Za-z0-9_-]{20,}")
FIVE = {"search_products", "prepare_order", "get_order_status", "abort_order", "get_audit_log"}
OTHER_PARENT, OTHER_KID = "919800000011", "919800000012"


# ----- helpers -----------------------------------------------------------------------------


def newest_prompt(db, number, kind=PromptKind.AGENT):
    member = gdb.member_for_number(db.conn(), number)
    return (
        db.conn()
        .execute(
            "SELECT * FROM prompts WHERE member_id = ? AND kind = ? ORDER BY rowid DESC LIMIT 1",
            (member["member_id"], kind.value),
        )
        .fetchone()
    )


async def connect(actions, number=PARENT, mid=None) -> tuple[str, dict]:
    """ "connect AI", then Get key. Returns the key and the press answer."""
    assert actions.ask(number, "agent_on") == {"ok": True, "code": "asked"}
    prompt = newest_prompt(actions.db, number)
    answer = await actions.act(
        number, mid or f"wamid.{uuid.uuid4().hex}", "new_key", prompt["prompt_id"]
    )
    assert answer["code"] == "key_made", answer
    found = KEY_RE.findall(answer["show_once"])
    assert len(set(found)) == 1
    return found[0], answer


async def disconnect(actions, number=PARENT) -> dict:
    assert actions.ask(number, "agent_off")["code"] == "asked"
    prompt = newest_prompt(actions.db, number)
    return await actions.act(number, f"wamid.{uuid.uuid4().hex}", "end_key", prompt["prompt_id"])


def outbox_kinds(db, number=None) -> list[str]:
    sql = "SELECT o.kind FROM outbox o JOIN members m ON m.member_id = o.member_id"
    args: tuple = ()
    if number is not None:
        sql += " WHERE m.number = ?"
        args = (number,)
    return [r[0] for r in db.conn().execute(sql + " ORDER BY o.id", args)]


def whole_db_text(db) -> str:
    """Every value in every table, as text. A plain key must never be in it."""
    conn = db.conn()
    out = []
    for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'"):
        for row in conn.execute(f"SELECT * FROM {name}"):  # noqa: S608
            out.extend(str(v) for v in row)
    return "\n".join(out)


@pytest.fixture
def app(tmp_path):
    a = make_app(tmp_path)
    yield a
    a.state.actions.db.close()


@pytest.fixture
def actions(app):
    return app.state.actions


# ----- keys: made only by the asker's tap, shown once, hash only ---------------------------


async def test_connect_only_asks_and_the_askers_tap_makes_one_key(actions):
    assert actions.ask(PARENT, "agent_on")["code"] == "asked"
    assert not gdb.has_agent_key(actions.db.conn(), newest_prompt(actions.db, PARENT)["member_id"])
    assert outbox_kinds(actions.db, PARENT)[-1] == "agent_ask"
    key, answer = await connect(actions)
    member = gdb.member_for_key(actions.db.conn(), key)
    assert member["number"] == PARENT
    assert answer["ok"] is True
    assert "disconnect AI" in answer["show_once"]


async def test_only_the_hash_is_stored_and_the_key_is_nowhere_in_the_database(actions):
    key, _ = await connect(actions)
    dump = whole_db_text(actions.db)
    assert key not in dump
    assert key[5:] not in dump  # not even without its prefix
    assert gdb.agent_key_hash(key) in dump


async def test_a_repeated_press_shows_no_key_and_makes_no_second_key(actions):
    assert actions.ask(PARENT, "agent_on")["code"] == "asked"
    prompt = newest_prompt(actions.db, PARENT)
    first = await actions.act(PARENT, "wamid.same", "new_key", prompt["prompt_id"])
    again = await actions.act(PARENT, "wamid.same", "new_key", prompt["prompt_id"])
    other = await actions.act(PARENT, "wamid.other", "new_key", prompt["prompt_id"])
    assert first["code"] == "key_made"
    assert "show_once" not in again and "show_once" not in other
    assert other["code"] == "not_current"  # the prompt is used
    n = actions.db.conn().execute("SELECT COUNT(*) FROM agent_keys").fetchone()[0]
    assert n == 1


async def test_the_approver_is_told_on_connect_and_on_disconnect(actions):
    await connect(actions)
    assert outbox_kinds(actions.db, KID)[-1] == "agent_connected"
    answer = await disconnect(actions)
    assert answer["code"] == "key_ended"
    assert outbox_kinds(actions.db, KID)[-1] == "agent_disconnected"
    assert outbox_kinds(actions.db, PARENT)[-1] == "agent_ended"


async def test_a_new_key_stops_the_old_one(actions):
    old, _ = await connect(actions)
    new, _ = await connect(actions)
    assert old != new
    assert gdb.member_for_key(actions.db.conn(), old) is None
    assert gdb.member_for_key(actions.db.conn(), new) is not None


async def test_disconnect_with_no_key_is_one_fixed_reply_and_no_prompt(actions):
    assert actions.ask(PARENT, "agent_off")["code"] == "asked"
    assert outbox_kinds(actions.db, PARENT)[-1] == "agent_none"
    assert newest_prompt(actions.db, PARENT) is None


async def test_not_now_and_a_wrong_button_change_nothing(actions):
    actions.ask(PARENT, "agent_on")
    prompt = newest_prompt(actions.db, PARENT)
    wrong = await actions.act(PARENT, "wamid.w", "end_key", prompt["prompt_id"])
    assert wrong["code"] == "not_found"  # Disconnect does not fit a connect prompt
    cancel = await actions.act(PARENT, "wamid.c", "agent_cancel", prompt["prompt_id"])
    assert cancel["code"] == "kept"
    assert actions.db.conn().execute("SELECT COUNT(*) FROM agent_keys").fetchone()[0] == 0


async def test_another_number_cannot_press_the_askers_agent_prompt(actions):
    actions.ask(PARENT, "agent_on")
    prompt = newest_prompt(actions.db, PARENT)
    for number in (KID, "919800000099"):
        answer = await actions.act(number, f"wamid.{number}", "new_key", prompt["prompt_id"])
        assert answer["code"] == "not_found" and "show_once" not in answer
    assert actions.db.conn().execute("SELECT COUNT(*) FROM agent_keys").fetchone()[0] == 0


async def test_the_approver_gets_an_agent_prompt_too(actions):
    """One tap (PRD v1.5 s. 11): the approver may connect their own AI. Same prompt."""
    assert actions.ask(KID, "agent_on")["code"] == "asked"
    assert newest_prompt(actions.db, KID)["kind"] == "agent"


async def test_removing_the_asker_ends_their_key(actions):
    key, _ = await connect(actions)
    member = gdb.member_for_key(actions.db.conn(), key)
    with actions.db.tx() as conn:
        assert gdb.remove_member(conn, member["member_id"])
    assert gdb.member_for_key(actions.db.conn(), key) is None


def test_a_revoked_key_cannot_come_back(actions):
    with actions.db.tx() as conn:
        member = gdb.member_for_number(conn, PARENT)
        key = gdb.create_agent_key(conn, member["member_id"])
        gdb.revoke_agent_key(conn, member["member_id"])
    with pytest.raises(Exception, match="agent_key_fixed"), actions.db.tx() as conn:
        conn.execute("UPDATE agent_keys SET revoked_at = NULL")
    assert gdb.member_for_key(actions.db.conn(), key) is None


def test_only_an_active_member_can_be_given_a_key(actions):
    with actions.db.tx() as conn:
        approver = gdb.member_for_number(conn, KID)
        assert gdb.create_agent_key(conn, approver["member_id"]).startswith("ordr_")
        with pytest.raises(ValueError):
            gdb.create_agent_key(conn, "nobody")


# ----- messages ----------------------------------------------------------------------------


@pytest.mark.parametrize("lang", ["en", "kn"])
@pytest.mark.parametrize("mode", ["connect", "disconnect"])
def test_the_agent_prompt_renders_with_buttons_that_fit(lang, mode):
    shown = render(
        "agent_ask", Role.PARENT, {"prompt_id": "p", "mode": mode, "has_key": True}, lang=lang
    )
    actions = [a for a, _ in shown.buttons]
    first = Action.NEW_KEY if mode == "connect" else Action.END_KEY
    assert actions == [first, Action.AGENT_CANCEL]
    assert "ordr_" not in shown.text


def test_the_key_message_holds_the_key_and_the_setup_line():
    key = "ordr_" + "a" * 43
    text = agent_key_text(key, "en", "https://x.trycloudflare.com/mcp")
    assert key in text and "claude mcp add --transport http ordr" in text
    assert f"Authorization: Bearer {key}" in text
    assert "https://x" not in agent_key_text(key, "kn", "")


@pytest.mark.parametrize("lang", ["en", "kn"])
def test_an_agent_list_tells_the_asker_who_made_it(lang):
    card = {
        "prompt_id": "x",
        "lines": [{"name": "Milk", "pack": "1 L", "qty": 1, "unit_price_paise": 3000}],
        "total_paise": 3000,
        "max_total_paise": 6000,
        "address_text": "home",
    }
    plain = render("readback", Role.PARENT, card, lang=lang).text
    marked = render("readback", Role.PARENT, {**card, "via_agent": True}, lang=lang).text
    line = {"en": "Your AI made this list.", "kn": "ನಿಮ್ಮ AI ಮಾಡಿದ ಪಟ್ಟಿ."}
    assert line[lang] not in plain and marked.startswith("🤖 " + line[lang])


# ----- bot ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "kind"),
    [
        ("connect AI", "agent_on"),
        ("Connect ai.", "agent_on"),
        ("ಎಐ ಸಂಪರ್ಕಿಸಿ", "agent_on"),
        ("disconnect AI", "agent_off"),
        ("ಎಐ ಸಂಪರ್ಕ ತೆಗೆಯಿರಿ", "agent_off"),
        ("please connect AI now", None),
    ],
)
def test_the_ask_words(body, kind):
    assert texts.ask_kind(body) == kind


async def test_the_bot_sends_connect_from_the_asker_and_the_approver(tmp_path):
    seen = SeenStore(tmp_path / "bot.db")
    gate, channel = FakeGate(), FakeChannel()
    pipeline = Pipeline(seen=seen, gate=gate, channel=channel, llm=ForbiddenReplier())
    await pipeline.handle(text("connect AI", BOT_PARENT, "a1"))
    await pipeline.handle(text("connect AI", BOT_KID, "a2"))
    await pipeline.handle(text("disconnect AI", BOT_KID, "a3"))
    assert gate.asks == [(BOT_PARENT, "agent_on"), (BOT_KID, "agent_on"), (BOT_KID, "agent_off")]
    assert texts.KID_TEXT["en"] not in channel.texts(BOT_KID)  # the gate answers, not a reply
    seen.close()


async def test_the_bot_sends_the_key_once_as_text(tmp_path):
    seen = SeenStore(tmp_path / "bot.db")
    gate, channel = FakeGate(), FakeChannel()
    gate.act_result = {"ok": True, "code": "key_made", "show_once": "KEY TEXT"}
    pipeline = Pipeline(seen=seen, gate=gate, channel=channel, llm=ForbiddenReplier())
    await pipeline.handle(press(Action.NEW_KEY, BOT_PARENT, "k1", "prompt1"))
    await pipeline.handle(press(Action.NEW_KEY, BOT_PARENT, "k1", "prompt1"))  # a repeat
    assert channel.texts(BOT_PARENT) == ["KEY TEXT"]
    assert all(item[3] is None for item in channel.sent)  # no buttons, plain text
    seen.close()


# ----- the public endpoint -----------------------------------------------------------------


class AgentLive:
    """The agent app on a free local port, beside the gate app (same Gate, same process)."""

    def __init__(self, gate, clock=time.monotonic) -> None:
        self.app = create_agent_app(gate, clock=clock)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        config = uvicorn.Config(
            self.app, host="127.0.0.1", port=self.port, log_level="warning", access_log=False
        )
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self) -> "AgentLive":
        self.thread.start()
        deadline = time.monotonic() + 20
        while not self.server.started:
            if not self.thread.is_alive() or time.monotonic() > deadline:
                raise RuntimeError("the agent endpoint did not start")
            time.sleep(0.02)
        return self

    def __exit__(self, *exc) -> None:
        self.server.should_exit = True
        self.thread.join(15)

    def client(self, key: str | None, **extra) -> Client:
        headers = dict(extra)
        if key is not None:
            headers["Authorization"] = f"Bearer {key}"
        return Client(StreamableHttpTransport(f"{self.url}/mcp", headers=headers))

    async def raw(self, method, path, headers=None, **kwargs) -> httpx.Response:
        async with httpx.AsyncClient(base_url=self.url, trust_env=False, timeout=20) as client:
            return await client.request(method, path, headers=headers or {}, **kwargs)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def both(tmp_path):
    with Live(make_app(tmp_path)) as gate_live:
        clock = Clock()
        with AgentLive(gate_live.actions.gate, clock) as agent_live:
            agent_live.clock = clock
            yield gate_live, agent_live


async def agent_prepare(agent_live, key) -> dict:
    async with agent_live.client(key) as client:
        await client.call_tool("search_products", {"query": "atta"})
        await client.call_tool("search_products", {"query": "milk"})
        result = await client.call_tool("prepare_order", {"items": [item(ATTA), item(MILK)]})
    return result.structured_content


async def test_exactly_the_five_tools_and_no_checkout(both):
    gate_live, agent_live = both
    key, _ = await connect(gate_live.actions)
    async with agent_live.client(key) as client:
        tools = await client.list_tools()
    instructions = agent_mod.agent_mcp.instructions
    assert {t.name for t in tools} == FIVE
    assert not any(word in t.name for t in tools for word in ("checkout", "confirm", "approve"))
    prepare = next(t for t in tools if t.name == "prepare_order")
    assert "does NOT buy" in prepare.description
    assert "address_id" not in str(prepare.input_schema) and "total" not in str(
        prepare.input_schema
    )
    assert "search_products" in instructions and "cannot buy" in instructions


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer ordr_wrong"},
        {"Authorization": "Bearer"},
        {"Authorization": "Basic abc"},
        {"Authorization": f"Bearer {TOKEN}"},  # the internal token is never a key
        {"x-ordr-internal": TOKEN, "x-ordr-number": PARENT},  # nor its headers
        {"Authorization": f"Bearer {TOKEN}", "x-ordr-internal": TOKEN, "x-ordr-number": PARENT},
    ],
)
async def test_no_key_a_wrong_key_and_the_internal_token_are_refused(both, headers):
    _, agent_live = both
    response = await agent_live.raw("POST", "/mcp", headers=headers, json={})
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


async def test_an_agent_list_still_needs_the_askers_confirm(both):
    gate_live, agent_live = both
    key, _ = await connect(gate_live.actions)
    await gate_live.drain()
    result = await agent_prepare(agent_live, key)
    assert result["status"] == "prepared" and result["bought"] is False
    assert "tap Confirm" in result["next"]
    mandate_id = result["mandate_id"]
    assert gate_live.state(mandate_id) == "PREPARED"
    readback = [r for r in await gate_live.drain() if r["kind"] == "readback"]
    assert readback and readback[0]["text"].startswith("🤖 Your AI made this list.")
    assert "ordr_" not in readback[0]["text"]
    # Only the asker's own tap, through the bot's internal API, moves it on.
    confirmed = await gate_live.press("confirm", mandate_id, number=PARENT)
    assert confirmed["code"] == "confirmed"
    assert gate_live.state(mandate_id) == "PARENT_CONFIRMED"


async def test_an_agent_cannot_press_anything(both):
    gate_live, agent_live = both
    key, _ = await connect(gate_live.actions)
    mandate_id = (await agent_prepare(agent_live, key))["mandate_id"]
    body = {"message_id": "wamid.agent", "action": "confirm", "ref": mandate_id}
    for headers in (
        {"Authorization": f"Bearer {key}"},
        {"Authorization": f"Bearer {key}", "x-ordr-internal": TOKEN, "x-ordr-number": PARENT},
    ):
        for path in ("/internal/action", "/internal/outbox", "/internal/member"):
            response = await agent_live.raw("POST", path, headers=headers, json=body)
            assert response.status_code in (404, 405)
    assert gate_live.state(mandate_id) == "PREPARED"


async def test_the_internal_headers_do_not_reach_the_tools(both):
    gate_live, agent_live = both
    key, _ = await connect(gate_live.actions)
    # A key with the internal token and another number still acts only as the key's asker.
    async with agent_live.client(key, **{"x-ordr-internal": TOKEN, "x-ordr-number": KID}) as c:
        log = await c.call_tool("get_audit_log", {})
    assert log.structured_content == {"entries": []}


async def test_a_disconnected_key_is_refused_at_once_even_mid_session(both):
    gate_live, agent_live = both
    key, _ = await connect(gate_live.actions)
    async with agent_live.client(key) as client:
        await client.call_tool("search_products", {"query": "milk"})
        assert (await disconnect(gate_live.actions))["code"] == "key_ended"
        with pytest.raises(Exception):  # noqa: B017 - 401 from the guard, any client error
            await client.call_tool("search_products", {"query": "milk"})
    response = await agent_live.raw("POST", "/mcp", headers={"Authorization": f"Bearer {key}"})
    assert response.status_code == 401


async def test_a_removed_askers_key_is_refused(both):
    gate_live, agent_live = both
    key, _ = await connect(gate_live.actions)
    member = gdb.member_for_key(gate_live.db.conn(), key)
    with gate_live.db.tx() as conn:
        # Keep the key row live, to prove caller_for refuses a removed member by itself.
        conn.execute("UPDATE members SET status = 'removed' WHERE member_id = ?", (member[0],))
    response = await agent_live.raw("POST", "/mcp", headers={"Authorization": f"Bearer {key}"})
    assert response.status_code == 401


async def test_another_households_key_cannot_see_this_households_order(both):
    gate_live, agent_live = both
    key, _ = await connect(gate_live.actions)
    mandate_id = (await agent_prepare(agent_live, key))["mandate_id"]
    with gate_live.db.tx() as conn:
        make_household(
            conn,
            asker=OTHER_PARENT,
            approver=OTHER_KID,
            account="acct2",
            address_id=ADDRESSES[0]["id"],
            asker_label="Ajji",
        )
    other, _ = await connect(gate_live.actions, OTHER_PARENT)
    async with agent_live.client(other) as client:
        for tool in ("get_order_status", "abort_order"):
            with pytest.raises(ToolError, match="not_found"):
                await client.call_tool(tool, {"mandate_id": mandate_id})
        log = await client.call_tool("get_audit_log", {})
    assert log.structured_content == {"entries": []}
    assert gate_live.state(mandate_id) == "PREPARED"


async def test_a_made_up_id_is_refused_with_a_clear_reason(both):
    gate_live, agent_live = both
    key, _ = await connect(gate_live.actions)
    async with agent_live.client(key) as client:
        with pytest.raises(ToolError, match="item_not_from_search: .*Search again"):
            await client.call_tool("prepare_order", {"items": [item(("sku_x", "spin_x"))]})


async def test_too_many_calls_for_one_key_get_429(both, monkeypatch):
    gate_live, agent_live = both
    monkeypatch.setattr(agent_mod, "KEY_CALLS_PER_MINUTE", 3)
    key, _ = await connect(gate_live.actions)
    auth = {"Authorization": f"Bearer {key}"}
    codes = [(await agent_live.raw("GET", "/nothing", headers=auth)).status_code for _ in range(4)]
    assert codes[:3] == [404, 404, 404] and codes[3] == 429
    agent_live.clock.now += 61
    assert (await agent_live.raw("GET", "/nothing", headers=auth)).status_code == 404


async def test_many_failed_keys_lock_everyone_out_for_30_seconds(both):
    gate_live, agent_live = both
    key, _ = await connect(gate_live.actions)
    bad = {"Authorization": "Bearer ordr_wrong"}
    for _ in range(agent_mod.FAILED_PER_MINUTE):
        assert (await agent_live.raw("GET", "/nothing", headers=bad)).status_code == 401
    good = {"Authorization": f"Bearer {key}"}
    locked = await agent_live.raw("GET", "/nothing", headers=good)
    assert locked.status_code == 429 and int(locked.headers["retry-after"]) <= 31
    agent_live.clock.now += 29
    assert (await agent_live.raw("GET", "/nothing", headers=good)).status_code == 429
    agent_live.clock.now += 2
    assert (await agent_live.raw("GET", "/nothing", headers=good)).status_code == 404


def test_49_failures_in_a_minute_do_not_lock_out():
    clock = Clock()
    limits = Limits(clock)
    for _ in range(agent_mod.FAILED_PER_MINUTE - 1):
        limits.failed()
        clock.now += 1
    assert limits.locked() == 0
    clock.now += 60  # the old failures have left the window
    limits.failed()
    assert limits.locked() == 0


@pytest.mark.parametrize(
    ("value", "key"),
    [
        ("Bearer ordr_abc", "ordr_abc"),
        ("bearer  ordr_abc ", "ordr_abc"),
        (b"Bearer ordr_abc", "ordr_abc"),
        ("Basic ordr_abc", None),
        ("Bearer", None),
        (None, None),
    ],
)
def test_bearer(value, key):
    assert bearer(value) == key


# ----- start-up ----------------------------------------------------------------------------


@pytest.mark.parametrize("port", [8001, 8002, 8003, 8004, 80, 70000])
def test_agent_port_must_not_be_a_taken_or_bad_port(tmp_path, port):
    with pytest.raises(StartupError, match="AGENT_PORT"):
        check_settings(settings_for(tmp_path, agent_port=port))


def test_agent_port_defaults_to_8005_and_0_turns_it_off(tmp_path):
    assert settings_for(tmp_path).agent_port == 8005
    check_settings(settings_for(tmp_path))
    check_settings(settings_for(tmp_path, agent_port=0))


def test_agent_public_url_is_checked(tmp_path):
    with pytest.raises(StartupError, match="AGENT_PUBLIC_URL"):
        check_settings(settings_for(tmp_path, agent_public_url="ftp://x"))
    check_settings(settings_for(tmp_path, agent_public_url="https://x.trycloudflare.com/mcp"))
