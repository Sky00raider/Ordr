"""`python -m ordr.start`: .env checks, ports, the reset file and the child processes.

No real network and no real processes: ports and children are fakes.
"""

import json
import signal

import pytest

from ordr import start
from ordr.bot.runtime import make_stt, make_tts
from ordr.bot.settings import BotSettings
from ordr.config import Settings
from ordr.start import (
    CTRL_BREAK,
    Deps,
    Household,
    Service,
    StartError,
    StartSettings,
    Supervisor,
    check_env,
    load_household,
    ports_needed,
    run,
)

SERVER_KEY = "s" * 64
TOKEN = "t" * 64
GEMINI = "gemini-secret-value"
ELEVEN = "eleven-secret-value"
SARVAM = "sarvam-secret-value"
SECRETS = (SERVER_KEY, TOKEN, GEMINI, ELEVEN, SARVAM, "meta-secret", "tg-secret")


# ----- fakes -------------------------------------------------------------------------------


class Clock:
    """A fake clock. `sleep` moves it on. `interrupt_at`: raise Ctrl+C once, at that time."""

    def __init__(self) -> None:
        self.now = 0.0
        self.interrupt_at: float | None = None

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        if self.interrupt_at is not None and self.now >= self.interrupt_at:
            self.interrupt_at = None
            raise KeyboardInterrupt


class FakeProc:
    def __init__(self, name: str, log: list, *, obeys_signal=True, obeys_terminate=True) -> None:
        self.name = name
        self.log = log
        self.code: int | None = None
        self.obeys_signal = obeys_signal
        self.obeys_terminate = obeys_terminate
        self.signals: list[int] = []

    def poll(self) -> int | None:
        return self.code

    def send_signal(self, sig: int) -> None:
        self.signals.append(sig)
        self.log.append(("signal", self.name))
        if self.obeys_signal:
            self.code = 0

    def terminate(self) -> None:
        self.log.append(("terminate", self.name))
        if self.obeys_terminate:
            self.code = 1

    def kill(self) -> None:
        self.log.append(("kill", self.name))
        self.code = -9


class World:
    """Fake children and ports. A child's ports open `delay` seconds after it is spawned."""

    def __init__(self, clock: Clock, delay: float = 1.0, **proc_options) -> None:
        self.clock = clock
        self.delay = delay
        self.log: list = []
        self.procs: dict[str, FakeProc] = {}
        self.opened: dict[int, float] = {}
        self.busy: set[int] = set()
        self.never_ready: set[str] = set()
        self.proc_options = proc_options
        self.lines: list[str] = []

    def spawn(self, service: Service) -> FakeProc:
        self.log.append(("spawn", service.name))
        proc = FakeProc(service.name, self.log, **self.proc_options.get(service.name, {}))
        self.procs[service.name] = proc
        if service.name not in self.never_ready:
            for port in service.ports:
                self.opened[port] = self.clock() + self.delay
        return proc

    def is_open(self, port: int) -> bool:
        return port in self.opened and self.clock() >= self.opened[port]

    def is_busy(self, port: int) -> bool:
        return port in self.busy

    def text(self) -> str:
        return "\n".join(self.lines)


def gate_settings(tmp_path, **over) -> Settings:
    values = {
        "server_key": SERVER_KEY,
        "internal_token": TOKEN,
        "safe_phrase": "blue mango",
        "db_path": tmp_path / "ordr.db",
        "store_app_url": "http://127.0.0.1:8004/cart",
    }
    return Settings(_env_file=None, **(values | over))


def bot_settings(**over) -> BotSettings:
    values = {
        "channel": "console",
        "internal_token": TOKEN,
        "gemini_api_key": GEMINI,
        "elevenlabs_api_key": ELEVEN,
        "elevenlabs_voice_en": "voice-en",
    }
    return BotSettings(_env_file=None, **(values | over))


@pytest.fixture
def catalogue(tmp_path):
    path = tmp_path / "catalogue.json"
    path.write_text("[]", encoding="utf-8")
    return path


def extra_settings(catalogue) -> StartSettings:
    return StartSettings(_env_file=None, catalogue_path=str(catalogue))


def deps_for(tmp_path, catalogue, world: World, *, settings=None, bot=None, reset=None) -> Deps:
    return Deps(
        settings=settings or gate_settings(tmp_path),
        bot=bot or bot_settings(),
        extra=extra_settings(catalogue),
        spawn=world.spawn,
        is_busy=world.is_busy,
        is_open=world.is_open,
        reset=reset or (lambda s, h: len(h.askers)),
        household_file=tmp_path / "household.local.json",
        clock=world.clock,
        sleep=world.clock.sleep,
        windows=False,
        out=world.lines.append,
    )


def lines(checks) -> str:
    return "\n".join(c.line() for c in checks)


# ----- 1. .env checks ----------------------------------------------------------------------


def test_good_env_prints_ok_lines_and_never_a_value(tmp_path, catalogue):
    checks, plan = check_env(gate_settings(tmp_path), bot_settings(), extra_settings(catalogue))
    assert not [c for c in checks if c.blocks]
    text = lines(checks)
    for name in ("SERVER_KEY", "INTERNAL_TOKEN", "SAFE_PHRASE", "GEMINI_API_KEY"):
        assert f"OK      {name}" in text
    for secret in SECRETS:
        assert secret not in text
    assert (plan.stt, plan.tts) == ("elevenlabs", "elevenlabs")


@pytest.mark.parametrize(
    ("channel", "key", "field"),
    [
        ("meta", "META_TOKEN", "meta_token"),
        ("meta", "META_APP_SECRET", "meta_app_secret"),
        ("vonage", "VONAGE_FROM", "vonage_from"),
        ("telegram", "TELEGRAM_BOT_TOKEN", "telegram_bot_token"),
        ("console", "GEMINI_API_KEY", "gemini_api_key"),
        ("console", "INTERNAL_TOKEN", "internal_token"),
    ],
)
def test_missing_channel_key_blocks_and_starts_nothing(tmp_path, catalogue, channel, key, field):
    full = {
        "meta_token": "meta-secret",
        "meta_app_secret": "meta-secret",
        "meta_phone_id": "123",
        "meta_verify_token": "meta-secret",
        "vonage_api_key": "v",
        "vonage_api_secret": "v",
        "vonage_signature_secret": "v",
        "vonage_from": "910000000000",
        "telegram_bot_token": "tg-secret",
    }
    bot = bot_settings(channel=channel, **(full | {field: ""}))
    world = World(Clock())
    assert run(False, deps_for(tmp_path, catalogue, world, bot=bot)) == 1
    assert f"MISSING {key}" in world.text()
    assert "Not started" in world.text()
    assert world.log == []  # no process started
    for secret in SECRETS:
        assert secret not in world.text()


def test_missing_gate_key_blocks(tmp_path, catalogue):
    world = World(Clock())
    settings = gate_settings(tmp_path, safe_phrase="")
    assert run(False, deps_for(tmp_path, catalogue, world, settings=settings)) == 1
    assert "MISSING SAFE_PHRASE" in world.text()
    assert world.log == []


def test_unknown_channel_blocks(tmp_path, catalogue):
    checks, _ = check_env(
        gate_settings(tmp_path), bot_settings(channel="sms"), extra_settings(catalogue)
    )
    assert [c.name for c in checks if c.blocks] == ["CHANNEL"]


def test_the_model_line_names_provider_and_model_only(tmp_path, catalogue):
    checks, _ = check_env(gate_settings(tmp_path), bot_settings(), extra_settings(catalogue))
    assert "OK      LLM_PROVIDER  (gemini, gemini-4-hydrogen)" in lines(checks)
    assert "ANTHROPIC_API_KEY" not in lines(checks)


@pytest.mark.parametrize(
    ("over", "blocked"),
    [
        ({"llm_provider": "openai"}, ["LLM_PROVIDER"]),
        ({"llm_model": "claude-opus-5-5"}, ["LLM_PROVIDER"]),
        ({"llm_provider": "claude"}, ["ANTHROPIC_API_KEY"]),
    ],
    ids=["unknown_provider", "wrong_model", "claude_without_its_key"],
)
def test_a_bad_model_setting_blocks(tmp_path, catalogue, over, blocked):
    checks, _ = check_env(gate_settings(tmp_path), bot_settings(**over), extra_settings(catalogue))
    assert [c.name for c in checks if c.blocks] == blocked
    for secret in SECRETS:
        assert secret not in lines(checks)


def test_gate_value_checks_still_run_before_any_start(tmp_path, catalogue):
    world = World(Clock())
    settings = gate_settings(tmp_path, server_key=TOKEN)  # same as INTERNAL_TOKEN
    assert run(False, deps_for(tmp_path, catalogue, world, settings=settings)) == 1
    assert "must be different" in world.text()
    assert world.log == []


def test_speech_falls_back_to_the_other_provider(tmp_path, catalogue):
    bot = bot_settings(elevenlabs_api_key="", stt_api_key=SARVAM)
    checks, plan = check_env(gate_settings(tmp_path), bot, extra_settings(catalogue))
    assert (plan.stt, plan.tts) == ("sarvam", "sarvam")
    assert not [c for c in checks if c.blocks]
    assert "MISSING ELEVENLABS_API_KEY  (speech to text: using sarvam)" in lines(checks)


def test_no_speech_keys_is_voice_off_and_still_starts(tmp_path, catalogue):
    bot = bot_settings(elevenlabs_api_key="")
    checks, plan = check_env(gate_settings(tmp_path), bot, extra_settings(catalogue))
    assert (plan.stt, plan.tts) == (None, None)
    assert not [c for c in checks if c.blocks]
    assert "voice off" in lines(checks)
    world = World(Clock())
    world.clock.interrupt_at = 10.0
    assert run(False, deps_for(tmp_path, catalogue, world, bot=bot)) == 0
    assert "Speech to text:  off" in world.text()


def test_elevenlabs_tts_needs_a_voice_id(tmp_path, catalogue):
    bot = bot_settings(elevenlabs_voice_en="", tts_api_key=SARVAM)
    _, plan = check_env(gate_settings(tmp_path), bot, extra_settings(catalogue))
    assert (plan.stt, plan.tts) == ("elevenlabs", "sarvam")


@pytest.mark.parametrize(
    "over",
    [
        {},
        {"elevenlabs_api_key": ""},
        {"elevenlabs_api_key": "", "stt_api_key": SARVAM},
        {"elevenlabs_voice_en": "", "tts_api_key": SARVAM},
        {"stt_provider": "sarvam", "tts_provider": "sarvam"},
        {"stt_provider": "sarvam", "stt_api_key": SARVAM, "tts_provider": "sarvam"},
    ],
)
async def test_speech_plan_matches_the_bot(tmp_path, catalogue, over):
    bot = bot_settings(**over)
    _, plan = check_env(gate_settings(tmp_path), bot, extra_settings(catalogue))
    stt, tts = make_stt(bot), make_tts(bot)
    try:
        made = (
            None if stt is None else type(stt).__name__.removesuffix("Stt").lower(),
            None if tts is None else type(tts).__name__.removesuffix("Tts").lower(),
        )
        assert (plan.stt, plan.tts) == made
    finally:
        for client in (stt, tts):
            if client is not None:
                await client.close()


def test_catalogue_and_store_app_url_only_warn(tmp_path):
    settings = gate_settings(tmp_path, store_app_url="")
    checks, _ = check_env(settings, bot_settings(), StartSettings(_env_file=None))
    assert not [c for c in checks if c.blocks]
    text = lines(checks)
    assert "MISSING CATALOGUE_PATH  (store uses the small built-in list)" in text
    assert "MISSING STORE_APP_URL  (Open in store button off)" in text


def test_catalogue_path_to_a_missing_file_blocks(tmp_path):
    extra = StartSettings(_env_file=None, catalogue_path=str(tmp_path / "nope.json"))
    checks, _ = check_env(gate_settings(tmp_path), bot_settings(), extra)
    assert [c.name for c in checks if c.blocks] == ["CATALOGUE_PATH"]


def test_catalogue_path_is_passed_to_the_store(catalogue):
    env = start.child_env(extra_settings(catalogue))
    assert env["CATALOGUE_PATH"] == str(catalogue)
    assert env["PYTHONUNBUFFERED"] == "1"


# ----- 2. ports ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("channel", "ports"),
    [
        ("console", {8001, 8002, 8004, 8005, 8006}),
        ("meta", {8001, 8002, 8003, 8004, 8005}),
        ("vonage", {8001, 8002, 8003, 8004, 8005}),
        ("telegram", {8001, 8002, 8004, 8005}),
    ],
)
def test_ports_needed_per_channel(tmp_path, channel, ports):
    assert set(ports_needed(gate_settings(tmp_path), channel)) == ports


def test_ports_turned_off_are_not_needed(tmp_path):
    settings = gate_settings(tmp_path, store_app_port=0, agent_port=0)
    assert set(ports_needed(settings, "telegram")) == {8001, 8002}


def test_busy_port_is_named_and_nothing_starts(tmp_path, catalogue):
    world = World(Clock())
    world.busy = {8002}
    assert run(False, deps_for(tmp_path, catalogue, world)) == 1
    assert "port 8002 (the gate) busy" in world.text()
    assert world.log == []


def test_a_port_this_run_does_not_use_may_be_busy(tmp_path, catalogue):
    world = World(Clock())
    world.busy = {8003}  # console channel does not use the webhook port
    world.clock.interrupt_at = 10.0
    assert run(False, deps_for(tmp_path, catalogue, world)) == 0
    assert [e for e in world.log if e[0] == "spawn"] == [
        ("spawn", "store"),
        ("spawn", "gate"),
        ("spawn", "bot"),
    ]


# ----- 3. reset ----------------------------------------------------------------------------


GOOD = {
    "approver": {"label": "Approver", "number": "910000000000", "lang": "en"},
    "askers": [
        {"label": "Amma", "number": "910000000001", "lang": "kn", "voice": True},
        {"label": "Cook", "number": "910000000002", "lang": "kn"},
    ],
}


def write_household(tmp_path, data) -> None:
    text = data if isinstance(data, str) else json.dumps(data)
    (tmp_path / "household.local.json").write_text(text, encoding="utf-8")


def make_db_files(tmp_path) -> list:
    files = [tmp_path / name for name in ("ordr.db", "ordr.db-wal", "ordr.db-shm")]
    for path in files:
        path.write_text("x", encoding="utf-8")
    return files


def test_example_household_file_loads():
    household = load_household(start.Path("household.local.example.json"))
    assert household.approver.lang == "en"
    assert 1 <= len(household.askers) <= 5


def test_household_file_loads_with_defaults(tmp_path):
    write_household(tmp_path, GOOD)
    household = load_household(tmp_path / "household.local.json")
    assert household.approver.voice is False
    assert [a.voice for a in household.askers] == [True, True]  # askers: voice on by default
    assert household.askers[0].lang == "kn"


@pytest.mark.parametrize(
    ("data", "words"),
    [
        (None, "not found"),
        ("{not json", "not valid JSON"),
        ({"askers": []}, "needs an approver"),
        ({**GOOD, "askers": [{**GOOD["askers"][0], "lang": "hi"}]}, "lang must be"),
        ({**GOOD, "askers": [{**GOOD["askers"][0], "number": "+91 98"}]}, "bad number"),
        ({**GOOD, "askers": [{**GOOD["askers"][0], "label": ""}]}, "bad label"),
        ({**GOOD, "askers": [{**GOOD["askers"][0], "voice": "yes"}]}, "voice must be"),
        ({**GOOD, "askers": [GOOD["askers"][0]] * 2}, "once"),
        ({**GOOD, "askers": "Amma"}, "must be a list"),
        (
            {
                **GOOD,
                "askers": [
                    {"label": f"A{i}", "number": f"91000000001{i}", "lang": "kn"} for i in range(6)
                ],
            },
            "at most 5",
        ),
    ],
)
def test_bad_household_file_is_refused_without_its_values(tmp_path, data, words):
    if data is not None:
        write_household(tmp_path, data)
    with pytest.raises(StartError, match=words) as err:
        load_household(tmp_path / "household.local.json")
    for value in ("910000000001", "Amma", "+91 98"):
        assert value not in str(err.value)


def test_reset_with_bad_household_file_deletes_nothing(tmp_path, catalogue):
    files = make_db_files(tmp_path)
    write_household(tmp_path, {"approver": {"label": "A", "number": "x", "lang": "en"}})
    world = World(Clock())
    assert run(True, deps_for(tmp_path, catalogue, world)) == 1
    assert "Not reset" in world.text()
    assert all(path.exists() for path in files)
    assert world.log == []


@pytest.mark.parametrize("port", [8001, 8002, 8003, 8004, 8005, 8006])
def test_reset_refuses_while_any_ordr_port_is_busy(tmp_path, catalogue, port):
    files = make_db_files(tmp_path)
    write_household(tmp_path, GOOD)
    world = World(Clock())
    world.busy = {port}
    settings = gate_settings(tmp_path, agent_port=0)  # 8005 still counts: it may be a gate
    assert run(True, deps_for(tmp_path, catalogue, world, settings=settings)) == 1
    assert f"port {port}" in world.text()
    assert all(path.exists() for path in files)
    assert world.log == []


def test_reset_deletes_the_database_and_makes_the_household_before_the_gate(tmp_path, catalogue):
    files = make_db_files(tmp_path)
    (tmp_path / "bot.db").write_text("x", encoding="utf-8")
    write_household(tmp_path, GOOD)
    world = World(Clock())
    world.clock.interrupt_at = 20.0
    seen: list[Household] = []

    def reset(settings, household):
        assert not any(path.exists() for path in files)
        world.log.append(("reset", "store"))
        seen.append(household)
        return len(household.askers)

    assert run(True, deps_for(tmp_path, catalogue, world, reset=reset)) == 0
    assert world.log[:4] == [
        ("spawn", "store"),
        ("reset", "store"),
        ("spawn", "gate"),
        ("spawn", "bot"),
    ]
    assert (tmp_path / "bot.db").exists()  # kept: it stops old updates from being replayed
    assert seen[0].approver.number == "910000000000"
    assert "1 approver and 2 asker(s)" in world.text()
    assert "910000000000" not in world.text()


def test_reset_failure_stops_the_store(tmp_path, catalogue):
    write_household(tmp_path, GOOD)
    world = World(Clock())

    def reset(settings, household):
        raise StartError("the store reset failed: ConnectError")

    assert run(True, deps_for(tmp_path, catalogue, world, reset=reset)) == 1
    assert ("signal", "store") in world.log
    assert ("spawn", "gate") not in world.log


# ----- 4 to 6. start, summary, shutdown -----------------------------------------------------


def test_each_child_starts_only_after_the_one_before_answers(tmp_path, catalogue):
    clock = Clock()
    world = World(clock, delay=2.0)
    starts: dict[str, float] = {}
    spawn = world.spawn

    def timed(service):
        starts[service.name] = clock()
        return spawn(service)

    world.spawn = timed
    clock.interrupt_at = 30.0
    deps = deps_for(tmp_path, catalogue, world)
    assert run(False, deps) == 0
    assert starts["gate"] >= starts["store"] + 2.0
    assert starts["bot"] >= starts["gate"] + 2.0


def test_summary_shows_channel_voice_store_app_agent_and_ports(tmp_path, catalogue):
    world = World(Clock())
    world.clock.interrupt_at = 10.0
    run(False, deps_for(tmp_path, catalogue, world))
    text = world.text()
    assert "Channel:         console" in text
    assert "Speech to text:  elevenlabs" in text
    assert "Store app:       http://127.0.0.1:8004/" in text
    assert "Agent endpoint:  127.0.0.1:8005/mcp" in text
    assert "Never tunnel:    8001, 8002, 8006" in text


def test_summary_shows_agent_endpoint_off(tmp_path, catalogue):
    world = World(Clock())
    world.clock.interrupt_at = 10.0
    run(False, deps_for(tmp_path, catalogue, world, settings=gate_settings(tmp_path, agent_port=0)))
    assert "Agent endpoint:  off" in world.text()


def test_telegram_bot_has_no_port_and_is_ready_if_still_running(tmp_path, catalogue):
    world = World(Clock())
    world.clock.interrupt_at = 30.0
    bot = bot_settings(channel="telegram", telegram_bot_token="tg-secret")
    assert run(False, deps_for(tmp_path, catalogue, world, bot=bot)) == 0
    assert "Ordr is running" in world.text()


def test_child_that_never_answers_stops_the_ones_already_started(tmp_path, catalogue):
    world = World(Clock())
    world.never_ready = {"gate"}
    assert run(False, deps_for(tmp_path, catalogue, world)) == 1
    assert "gate did not answer on port 8002, 8005 within 30 s" in world.text()
    assert ("spawn", "bot") not in world.log
    assert ("signal", "gate") in world.log and ("signal", "store") in world.log


def test_child_dying_while_starting_is_named(tmp_path, catalogue):
    world = World(Clock())
    world.never_ready = {"store"}
    spawn = world.spawn

    def dies(service):
        proc = spawn(service)
        proc.code = 1
        return proc

    world.spawn = dies
    assert run(False, deps_for(tmp_path, catalogue, world)) == 1
    assert "store stopped before it was ready (exit code 1)" in world.text()


def test_child_dying_later_stops_the_others_and_says_which(tmp_path, catalogue):
    clock = Clock()
    world = World(clock)
    original = clock.sleep

    def sleep(seconds):
        original(seconds)
        if clock() >= 15.0 and "gate" in world.procs and world.procs["gate"].code is None:
            world.procs["gate"].code = 3

    clock.sleep = sleep
    deps = deps_for(tmp_path, catalogue, world)
    assert run(False, deps) == 1
    assert "[start] gate stopped (exit code 3). Stopping the others." in world.text()
    assert ("signal", "bot") in world.log and ("signal", "store") in world.log
    assert ("signal", "gate") not in world.log  # already gone


def test_ctrl_c_stops_newest_first(tmp_path, catalogue):
    world = World(Clock())
    world.clock.interrupt_at = 10.0
    assert run(False, deps_for(tmp_path, catalogue, world)) == 0
    signals = [name for kind, name in world.log if kind == "signal"]
    assert signals == ["bot", "gate", "store"]


@pytest.mark.parametrize(("windows", "sig"), [(True, CTRL_BREAK), (False, signal.SIGINT)])
def test_stop_sends_ctrl_break_on_windows_and_sigint_elsewhere(windows, sig):
    clock = Clock()
    world = World(clock)
    sup = Supervisor(spawn=world.spawn, is_open=world.is_open, clock=clock, sleep=clock.sleep)
    sup.windows = windows
    sup.start(Service("store", "ordr.store.server", [8001]))
    sup.stop()
    assert world.procs["store"].signals == [sig]


def test_stop_terminates_after_five_seconds_then_kills():
    clock = Clock()
    world = World(
        clock,
        gate={"obeys_signal": False},
        store={"obeys_signal": False, "obeys_terminate": False},
    )
    lines: list[str] = []
    sup = Supervisor(
        spawn=world.spawn,
        is_open=world.is_open,
        clock=clock,
        sleep=clock.sleep,
        windows=True,
        out=lines.append,
    )
    sup.start(Service("store", "ordr.store.server", [8001]))
    sup.start(Service("gate", "ordr.gate.app", [8002]))
    began = clock()
    sup.stop()
    assert clock() - began >= 5.0
    assert ("terminate", "gate") in world.log
    assert ("kill", "gate") not in world.log
    assert ("terminate", "store") in world.log and ("kill", "store") in world.log
    assert world.log.index(("terminate", "gate")) < world.log.index(("terminate", "store"))
    assert all(p.code is not None for p in world.procs.values())
    assert "[start] gate did not stop in 5 s, terminating it" in lines
    assert sup.running == []


def test_log_pump_keeps_draining_when_a_line_cannot_be_printed():
    printed: list[str] = []

    def out(line):
        if "bad" in line:
            raise UnicodeEncodeError("cp1252", "x", 0, 1, "no")
        printed.append(line)

    start._pump("store", iter(["one\n", "bad ಕನ್ನಡ\n", "three\n"]), out)
    assert printed == ["[store] one", "[store] three"]


def test_say_escapes_what_the_console_cannot_show(monkeypatch, capsys):
    import io
    import sys

    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252"))
    start.say("[store] ಕನ್ನಡ ok")
    sys.stdout.flush()
    assert raw.getvalue().decode("cp1252").startswith("[store] " + "\\" + "u0c95")
