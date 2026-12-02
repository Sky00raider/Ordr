"""Start the demo with one command: `python -m ordr.start [--reset]`.

    python -m ordr.start            check .env and ports, then start store, gate and bot
    python -m ordr.start --reset    as above, but first a fresh database, store and household

1. Checks .env for what CHANNEL and the speech providers need. One line per key, OK or MISSING,
   never a value. A missing required key: nothing starts. A missing speech key: voice off.
2. Refuses to start if a port it will use is busy, naming the port.
3. --reset: refuses if any Ordr port (8001 to 8006) is busy, reads household.local.json, deletes
   the gate's database (and its -wal, -shm files), resets the store once it is up and makes the
   household from the file. bot.db is kept: it stops old updates from being replayed.
4. Starts store, gate and bot in that order, each after the one before answers on its port.
   Each log line is prefixed with [store], [gate] or [bot].
5. Ctrl+C stops all three. If one stops on its own, the others are stopped too.

The household file holds phone numbers, so it is gitignored and never printed. The household is
made in this process, so the numbers never appear on a command line.
"""

import argparse
import asyncio
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

import httpx
from pydantic_settings import BaseSettings, SettingsConfigDict

from ordr.bot import app as bot_app
from ordr.bot import console as bot_console
from ordr.bot.settings import CHANNELS, SPEECH_PROVIDERS, BotSettings, chosen_llm
from ordr.bot.settings import StartupError as BotStartupError
from ordr.bot.settings import check_settings as check_bot
from ordr.bot.settings import needed_keys as bot_keys
from ordr.config import Settings
from ordr.gate import app as gate_app
from ordr.gate import db as gdb
from ordr.gate.store_client import StoreClient
from ordr.setup import MemberSpec, SetupError, setup_from_store

HOST = "127.0.0.1"
STORE_PORT = 8001  # fixed in ordr.store.server
ORDR_PORTS = {
    STORE_PORT: "the store",
    gate_app.PORT: "the gate",
    bot_app.PORT: "the bot webhook",
    8004: "the store app",
    8005: "the agent endpoint",
    bot_console.PORT: "the console channel",
}
NEVER_TUNNEL = (STORE_PORT, gate_app.PORT, bot_console.PORT)
HOUSEHOLD_FILE = Path("household.local.json")
READY_TIMEOUT = 30.0  # seconds a child has to answer on its ports
NO_PORT_GRACE = 3.0  # Telegram polls and has no port: ready if still running after this long
STOP_GRACE = 5.0  # seconds after the interrupt before terminate
POLL = 0.5


class StartError(Exception):
    """Ordr must not start. The message names settings or ports, never values or numbers."""


class StartSettings(BaseSettings):
    """The .env names only this command reads. The store reads CATALOGUE_PATH from its
    environment, so it is passed on to the store process."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    catalogue_path: str = ""


# ----- 1. .env checks ----------------------------------------------------------------------


@dataclass(frozen=True)
class Check:
    ok: bool
    name: str
    note: str = ""
    required: bool = True

    def line(self) -> str:
        text = f"  {'OK' if self.ok else 'MISSING':<8}{self.name}"
        return f"{text}  ({self.note})" if self.note else text

    @property
    def blocks(self) -> bool:
        return self.required and not self.ok


@dataclass(frozen=True)
class SpeechPlan:
    stt: str | None  # the provider that will be used, or None: voice off
    tts: str | None


def _stt_keys(bot: BotSettings, provider: str) -> list[tuple[str, bool]]:
    if provider == "elevenlabs":
        return [("ELEVENLABS_API_KEY", bool(bot.elevenlabs_api_key.strip()))]
    return [("STT_API_KEY", bool(bot.stt_api_key.strip()))]


def _tts_keys(bot: BotSettings, provider: str) -> list[tuple[str, bool]]:
    if provider == "elevenlabs":
        voice = bool(bot.elevenlabs_voice_en.strip() or bot.elevenlabs_voice_kn.strip())
        return [
            ("ELEVENLABS_API_KEY", bool(bot.elevenlabs_api_key.strip())),
            ("ELEVENLABS_VOICE_EN or ELEVENLABS_VOICE_KN", voice),
        ]
    return [("TTS_API_KEY or STT_API_KEY", bool((bot.tts_api_key or bot.stt_api_key).strip()))]


def _speech_checks(
    what: str, chosen: str, keys: Callable[[str], list[tuple[str, bool]]]
) -> tuple[str | None, list[Check]]:
    """Same rule as `bot.runtime._pick`: the chosen provider, else the other, else voice off."""
    other = "sarvam" if chosen == "elevenlabs" else "elevenlabs"
    mine = keys(chosen)
    if all(ok for _, ok in mine):
        return chosen, [Check(True, name, f"{what}: {chosen}", False) for name, _ in mine]
    theirs = keys(other)
    used = other if all(ok for _, ok in theirs) else None
    result = f"{what}: using {other}" if used else f"{what}: voice off"
    checks = [Check(ok, name, result if not ok else "", False) for name, ok in mine]
    if used:
        checks += [Check(True, name, f"{what}: {other}", False) for name, _ in theirs]
    else:
        checks += [Check(ok, name, result if not ok else "", False) for name, ok in theirs]
    return used, checks


def check_env(
    settings: Settings, bot: BotSettings, extra: StartSettings
) -> tuple[list[Check], SpeechPlan]:
    """One check per key. Required ones block the start; speech and the rest only warn."""
    checks: list[Check] = []
    channel = bot.channel.strip().lower()
    if channel not in CHANNELS:
        checks.append(Check(False, "CHANNEL", "must be " + ", ".join(CHANNELS)))
    else:
        checks.append(Check(True, "CHANNEL", channel))
    try:
        provider, model = chosen_llm(bot)  # names and model IDs only, never a key
        checks.append(Check(True, "LLM_PROVIDER", f"{provider}, {model}"))
    except BotStartupError as exc:
        checks.append(Check(False, "LLM_PROVIDER", str(exc)))
    needed = gate_app.needed_keys(settings) | (bot_keys(bot) if channel in CHANNELS else {})
    checks += [Check(bool(value.strip()), name) for name, value in needed.items()]

    plan = SpeechPlan(None, None)
    providers = {}
    for name, value in (("STT_PROVIDER", bot.stt_provider), ("TTS_PROVIDER", bot.tts_provider)):
        clean = value.strip().lower()
        if clean not in SPEECH_PROVIDERS:
            checks.append(Check(False, name, "must be elevenlabs or sarvam"))
        providers[name] = clean
    if all(value in SPEECH_PROVIDERS for value in providers.values()):
        stt, stt_checks = _speech_checks(
            "speech to text", providers["STT_PROVIDER"], lambda p: _stt_keys(bot, p)
        )
        tts, tts_checks = _speech_checks(
            "text to speech", providers["TTS_PROVIDER"], lambda p: _tts_keys(bot, p)
        )
        checks += stt_checks + tts_checks
        plan = SpeechPlan(stt, tts)

    catalogue = extra.catalogue_path.strip()
    if not catalogue:
        checks.append(Check(False, "CATALOGUE_PATH", "store uses the small built-in list", False))
    elif not Path(catalogue).is_file():
        checks.append(Check(False, "CATALOGUE_PATH", "file not found"))
    else:
        checks.append(Check(True, "CATALOGUE_PATH"))
    url = settings.store_app_url.strip()
    note = "" if url else "Open in store button off"
    checks.append(Check(bool(url), "STORE_APP_URL", note, False))
    return checks, plan


# ----- 2. ports ----------------------------------------------------------------------------


def bot_ports(channel: str) -> list[int]:
    if channel in ("meta", "vonage"):
        return [bot_app.PORT]
    if channel == "console":
        return [bot_console.PORT]
    return []  # telegram polls


def service_ports(settings: Settings, channel: str) -> dict[str, list[int]]:
    store = [STORE_PORT] + ([settings.store_app_port] if settings.store_app_port else [])
    gate = [gate_app.PORT] + ([settings.agent_port] if settings.agent_port else [])
    return {"store": store, "gate": gate, "bot": bot_ports(channel)}


def ports_needed(settings: Settings, channel: str) -> dict[int, str]:
    """Port to what uses it, for this run only."""
    names = {
        settings.store_app_port: "the store app",
        settings.agent_port: "the agent endpoint",
    }
    ports = [p for group in service_ports(settings, channel).values() for p in group]
    return {p: names.get(p) or ORDR_PORTS.get(p, "Ordr") for p in ports}


def port_busy(port: int, host: str = HOST) -> bool:
    """Something answers on it, or it cannot be bound."""
    if port_open(port, host):
        return True
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((host, port))
        except OSError:
            return True
    return False


def port_open(port: int, host: str = HOST) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex((host, port)) == 0


def busy_ports(ports: dict[int, str], is_busy: Callable[[int], bool]) -> list[str]:
    return [f"port {port} ({what})" for port, what in sorted(ports.items()) if is_busy(port)]


# ----- 3. reset ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Household:
    approver: MemberSpec
    askers: list[MemberSpec] = field(default_factory=list)
    backup_approver: MemberSpec | None = None
    backup_store_account: str | None = None


def _member(raw: Any, where: str, voice_default: bool) -> MemberSpec:
    if not isinstance(raw, dict):
        raise StartError(f"{where} must be an object with label, number, lang")
    unknown = set(raw) - {"label", "number", "lang", "voice"}
    if unknown:
        raise StartError(f"{where} has unknown fields: {', '.join(sorted(unknown))}")
    try:
        label = gdb.clean_label(raw.get("label"))
        number = gdb.clean_number(raw.get("number"))
    except gdb.MemberError as exc:
        what = "label (1 to 40 characters)" if exc.code == "bad_label" else "number (digits only)"
        raise StartError(f"{where} has a bad {what}") from None
    lang = raw.get("lang")
    if lang not in gdb.MEMBER_LANGS:
        raise StartError(f"{where}: lang must be " + " or ".join(gdb.MEMBER_LANGS))
    voice = raw.get("voice", voice_default)
    if not isinstance(voice, bool):
        raise StartError(f"{where}: voice must be true or false")
    return MemberSpec(label=label, number=number, lang=lang, voice=voice)


def load_household(path: Path = HOUSEHOLD_FILE) -> Household:
    """Read and check the household file. The messages never hold a number or a label."""
    if not path.is_file():
        raise StartError(
            f"{path} not found. Copy household.local.example.json to {path} and fill it in"
        )
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        raise StartError(f"{path} is not valid JSON") from None
    if not isinstance(raw, dict) or "approver" not in raw:
        raise StartError(f"{path} needs an approver")
    askers_raw = raw.get("askers", [])
    if not isinstance(askers_raw, list):
        raise StartError(f"{path}: askers must be a list")
    if len(askers_raw) > gdb.MAX_ASKERS:
        raise StartError(f"{path}: at most {gdb.MAX_ASKERS} askers")
    approver = _member(raw["approver"], "the approver", voice_default=False)
    backup_raw = raw.get("backup_approver")
    backup: MemberSpec | None = None
    backup_acct: str | None = None
    if backup_raw is not None:
        if isinstance(backup_raw, dict) and "store_account" in backup_raw:
            backup_acct = str(backup_raw["store_account"]).strip() or None
            backup_raw = {k: v for k, v in backup_raw.items() if k != "store_account"}
        backup = _member(backup_raw, "the backup approver", voice_default=False)
    askers = [_member(a, f"asker {i}", voice_default=True) for i, a in enumerate(askers_raw, 1)]
    numbers = [approver.number] + ([backup.number] if backup else []) + [a.number for a in askers]
    if len(set(numbers)) != len(numbers):
        raise StartError(f"{path}: each number can be used once")
    return Household(approver, askers, backup, backup_acct)


def db_files(db_path: Path) -> list[Path]:
    return [db_path] + [db_path.with_name(db_path.name + end) for end in ("-wal", "-shm")]


def delete_db_files(db_path: Path) -> list[Path]:
    """Delete the gate's database and its -wal and -shm files. Returns the ones deleted."""
    gone = []
    for path in db_files(db_path):
        if path.exists():
            path.unlink()
            gone.append(path)
    return gone


def store_base_url(store_mcp_url: str) -> str:
    parts = urlsplit(store_mcp_url)
    return f"{parts.scheme}://{parts.netloc}"


async def reset_store_and_household(settings: Settings, household: Household) -> int:
    """Reset the running store, then make the household. Returns the number of askers."""
    url = f"{store_base_url(settings.store_mcp_url)}/demo/switch"
    try:
        async with httpx.AsyncClient(timeout=10.0) as http:
            response = await http.post(url, json={"switch": "reset"})
            response.raise_for_status()
    except httpx.HTTPError as exc:
        raise StartError(f"the store reset failed: {type(exc).__name__}") from None
    db = gdb.Database(settings.db_path)
    try:
        result = await setup_from_store(
            db,
            StoreClient(settings.store_mcp_url),
            approver=household.approver,
            askers=household.askers,
            backup_approver=household.backup_approver,
            backup_store_account=household.backup_store_account,
        )
    except SetupError as exc:
        raise StartError(f"setup refused: {exc}") from None
    finally:
        db.close()
    return len(result.asker_ids)


# ----- 4 to 6. child processes --------------------------------------------------------------


class Proc(Protocol):
    """The part of subprocess.Popen the supervisor uses."""

    def poll(self) -> int | None: ...
    def send_signal(self, sig: int) -> None: ...
    def terminate(self) -> None: ...
    def kill(self) -> None: ...


@dataclass(frozen=True)
class Service:
    name: str
    module: str
    ports: list[int]


class ChildDied(Exception):
    def __init__(self, name: str, code: int | None, ready: bool) -> None:
        when = "" if ready else " before it was ready"
        super().__init__(f"{name} stopped{when} (exit code {code})")
        self.name = name


class NotReady(Exception):
    def __init__(self, name: str, ports: list[int], timeout: float) -> None:
        listed = ", ".join(str(p) for p in ports)
        super().__init__(f"{name} did not answer on port {listed} within {timeout:.0f} s")
        self.name = name


# Windows: CTRL_BREAK_EVENT reaches a child started with CREATE_NEW_PROCESS_GROUP.
CTRL_BREAK = getattr(signal, "CTRL_BREAK_EVENT", 1)


@dataclass
class Supervisor:
    spawn: Callable[[Service], Proc]
    is_open: Callable[[int], bool] = port_open
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    windows: bool = os.name == "nt"
    out: Callable[[str], None] = print
    ready_timeout: float = READY_TIMEOUT
    running: list[tuple[Service, Proc]] = field(default_factory=list)

    def start(self, service: Service) -> None:
        """Start one child and wait until it answers on all its ports."""
        proc = self.spawn(service)
        self.running.append((service, proc))
        began = self.clock()
        while True:
            code = proc.poll()
            if code is not None:
                raise ChildDied(service.name, code, ready=False)
            waited = self.clock() - began
            if service.ports and all(self.is_open(p) for p in service.ports):
                return
            if not service.ports and waited >= NO_PORT_GRACE:
                return
            if waited >= self.ready_timeout:
                raise NotReady(service.name, service.ports, self.ready_timeout)
            self.sleep(POLL)

    def watch(self) -> tuple[str, int | None]:
        """Block until one child stops. Returns its name and exit code."""
        while True:
            for service, proc in self.running:
                code = proc.poll()
                if code is not None:
                    return service.name, code
            self.sleep(POLL)

    def _interrupt(self, proc: Proc) -> None:
        try:
            proc.send_signal(CTRL_BREAK if self.windows else signal.SIGINT)
        except (OSError, ValueError):
            pass  # already gone

    def stop(self, grace: float = STOP_GRACE) -> None:
        """Interrupt every child still running, newest first. After `grace` seconds,
        terminate; if that fails too, kill."""
        alive = [(s, p) for s, p in reversed(self.running) if p.poll() is None]
        for _, proc in alive:
            self._interrupt(proc)
        deadline = self.clock() + grace
        while any(p.poll() is None for _, p in alive) and self.clock() < deadline:
            self.sleep(0.1)
        for service, proc in alive:
            if proc.poll() is not None:
                continue
            self.out(f"[start] {service.name} did not stop in {grace:.0f} s, terminating it")
            proc.terminate()
            end = self.clock() + 3.0
            while proc.poll() is None and self.clock() < end:
                self.sleep(0.1)
            if proc.poll() is None:
                proc.kill()
        self.running.clear()


_print_lock = threading.Lock()


def say(line: str) -> None:
    """Print one line. A character the console cannot show is escaped, never an error."""
    with _print_lock:
        try:
            print(line, flush=True)
        except UnicodeEncodeError:
            encoding = getattr(sys.stdout, "encoding", None) or "ascii"
            print(line.encode(encoding, "backslashreplace").decode(encoding), flush=True)


def _pump(name: str, stream: Any, out: Callable[[str], None] = say) -> None:
    """Copy a child's output with its prefix. Never stops early: a full pipe would hang it."""
    for line in stream:
        try:
            out(f"[{name}] {line.rstrip()}")
        except Exception:  # noqa: BLE001 - keep draining whatever happens
            pass


def real_spawn(env: dict[str, str]) -> Callable[[Service], Proc]:
    def spawn(service: Service) -> Proc:
        kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "env": env,
        }
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True  # Ctrl+C reaches only us; we pass it on
        proc = subprocess.Popen([sys.executable, "-m", service.module], **kwargs)
        threading.Thread(target=_pump, args=(service.name, proc.stdout), daemon=True).start()
        return proc

    return spawn


def child_env(extra: StartSettings) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if extra.catalogue_path.strip():
        env["CATALOGUE_PATH"] = extra.catalogue_path.strip()
    return env


def summary(settings: Settings, channel: str, plan: SpeechPlan) -> list[str]:
    app = f"http://{HOST}:{settings.store_app_port}/  (cart: /cart)"
    agent = f"{HOST}:{settings.agent_port}/mcp"
    never = ", ".join(str(p) for p in NEVER_TUNNEL)
    return [
        "",
        "Ordr is running. Ctrl+C stops all three.",
        f"  Channel:         {channel}",
        f"  Speech to text:  {plan.stt or 'off'}",
        f"  Text to speech:  {plan.tts or 'off'}",
        f"  Store app:       {app if settings.store_app_port else 'off'}",
        f"  Agent endpoint:  {agent if settings.agent_port else 'off'}",
        f"  Never tunnel:    {never}",
        "",
    ]


# ----- main ---------------------------------------------------------------------------------


@dataclass
class Deps:
    """Everything that touches the outside world, so tests can replace it."""

    settings: Settings
    bot: BotSettings
    extra: StartSettings
    spawn: Callable[[Service], Proc]
    is_busy: Callable[[int], bool] = port_busy
    is_open: Callable[[int], bool] = port_open
    reset: Callable[[Settings, Household], int] = lambda s, h: asyncio.run(
        reset_store_and_household(s, h)
    )
    household_file: Path = HOUSEHOLD_FILE
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    windows: bool = os.name == "nt"
    out: Callable[[str], None] = say


def run(reset: bool, deps: Deps) -> int:
    out = deps.out
    settings, bot = deps.settings, deps.bot
    out("Checking .env")
    checks, plan = check_env(settings, bot, deps.extra)
    for check in checks:
        out(check.line())
    blocked = [c.name for c in checks if c.blocks]
    if blocked:
        out(f"Not started: fix {', '.join(blocked)} in .env")
        return 1
    try:
        gate_app.check_settings(settings)
        check_bot(bot)
    except (gate_app.StartupError, BotStartupError) as exc:
        out(f"Not started: {exc}")
        return 1
    channel = bot.channel.strip().lower()

    household = None
    if reset:
        all_ports = ORDR_PORTS | ports_needed(settings, channel)
        if busy := busy_ports(all_ports, deps.is_busy):
            out(f"Not reset: {', '.join(busy)} busy. Stop the running Ordr processes first")
            return 1
        try:
            household = load_household(deps.household_file)
        except StartError as exc:
            out(f"Not reset: {exc}")
            return 1
    elif busy := busy_ports(ports_needed(settings, channel), deps.is_busy):
        out(f"Not started: {', '.join(busy)} busy")
        return 1

    if household is not None:
        try:
            gone = delete_db_files(settings.db_path)
        except OSError as exc:
            out(f"Not reset: cannot delete the database ({type(exc).__name__})")
            return 1
        out(f"Reset: deleted {', '.join(p.name for p in gone) or 'nothing (no database yet)'}")

    ports = service_ports(settings, channel)
    services = [
        Service("store", "ordr.store.server", ports["store"]),
        Service("gate", "ordr.gate.app", ports["gate"]),
        Service("bot", "ordr.bot", ports["bot"]),
    ]
    sup = Supervisor(
        spawn=deps.spawn,
        is_open=deps.is_open,
        clock=deps.clock,
        sleep=deps.sleep,
        windows=deps.windows,
        out=out,
    )
    try:
        sup.start(services[0])
        if household is not None:
            askers = deps.reset(settings, household)
            out(f"Reset: store reset, household made with 1 approver and {askers} asker(s)")
        sup.start(services[1])
        sup.start(services[2])
        for line in summary(settings, channel, plan):
            out(line)
        name, code = sup.watch()
        out(f"[start] {name} stopped (exit code {code}). Stopping the others.")
        return 1
    except (ChildDied, NotReady, StartError) as exc:
        out(f"[start] {exc}. Stopping the others.")
        return 1
    except KeyboardInterrupt:
        out("[start] Ctrl+C: stopping bot, gate and store")
        return 0
    finally:
        sup.stop()


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="python -m ordr.start", description="Start the Ordr demo: store, gate and bot."
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="fresh database, store and household (from household.local.json) first",
    )
    args = parser.parse_args(argv)
    extra = StartSettings()
    deps = Deps(
        settings=Settings(),
        bot=BotSettings(),
        extra=extra,
        spawn=real_spawn(child_env(extra)),
    )
    raise SystemExit(run(args.reset, deps))


if __name__ == "__main__":
    main()
