"""Step timings for latency work (PRD v1.5 section 11D).

One log line per incoming message and per outbox row, written when its last step (a voice note
in the background included) is done. A line holds fixed step names and milliseconds only: never
message text, numbers, transcripts, IDs or keys. Step names are checked against a pattern, so a
name built from anything else cannot reach the log.

The current trace lives in a context variable. Tasks started inside a message (tool calls, the
voice note) copy the context, so their steps land on the same line.

Also a summary per order: asker message in to read-back sent (text, then voice note).
"""

import contextlib
import contextvars
import logging
import re
import time
import weakref
from collections import OrderedDict
from collections.abc import Callable, Iterator
from typing import Any

from ordr import metrics

log = logging.getLogger("ordr.bot.timing")

_SAFE = re.compile(r"[a-z][a-z0-9_.]{0,40}")
_current: contextvars.ContextVar["Trace | None"] = contextvars.ContextVar(
    "ordr_trace", default=None
)


def safe_name(name: str) -> str:
    """A step or kind name for the log, or "other" if it is not a short fixed-looking word."""
    return name if _SAFE.fullmatch(name) else "other"


def _ms(seconds: float) -> int:
    return max(0, round(seconds * 1000))


class Trace:
    """The steps of one incoming message or one outbox row."""

    def __init__(self, what: str, kind: str, *, clock: Callable[[], float] = time.monotonic):
        self.label = f"{safe_name(what)}={safe_name(kind)}"
        self.clock = clock
        self.start = clock()
        self.steps: list[tuple[str, int]] = []
        self.marks: dict[str, float] = {}
        self.on_done: list[Callable[[Trace], None]] = []
        self._holds = 0
        self._closed = False
        self._logged = False

    def add(self, step: str, seconds: float) -> None:
        self.steps.append((safe_name(step), _ms(seconds)))

    def mark(self, name: str) -> None:
        """When something reached the person (say "send.text"). For the order summary."""
        self.marks[safe_name(name)] = self.clock()

    def hold(self) -> None:
        """Background work for this trace started. The line waits for `release`."""
        self._holds += 1

    def release(self) -> None:
        self._holds = max(0, self._holds - 1)
        self._maybe_log()

    def close(self) -> None:
        self._closed = True
        self._maybe_log()

    def line(self) -> str:
        parts = ["timing", self.label]
        rounds = sum(1 for name, _ in self.steps if name == "model.round")
        for name, ms in self.steps:
            parts.append(f"{name}={ms}ms")
            if name == "model":
                parts.append(f"rounds={rounds}")
        parts.append(f"total={_ms(self.clock() - self.start)}ms")
        return " ".join(parts)

    def _maybe_log(self) -> None:
        if not self._closed or self._holds or self._logged:
            return
        self._logged = True
        if self.steps:
            log.info(self.line())
            try:  # the same fixed step names and milliseconds, for the dashboard
                metrics.record_trace(self.label, self.steps, _ms(self.clock() - self.start))
            except Exception as exc:  # timing must never break sending
                log.warning("timing not recorded: %s", type(exc).__name__)
        for done in self.on_done:
            try:
                done(self)
            except Exception as exc:  # timing must never break sending
                log.warning("timing summary failed: %s", type(exc).__name__)


def current() -> Trace | None:
    return _current.get()


@contextlib.contextmanager
def tracing(trace: Trace) -> Iterator[Trace]:
    """Make `trace` current for this block, then close it."""
    token = _current.set(trace)
    try:
        yield trace
    finally:
        _current.reset(token)
        trace.close()


@contextlib.contextmanager
def timed(step: str, *, mark: bool = False) -> Iterator[None]:
    """Add the block's time to the current trace, if there is one. Errors count too.

    `mark`: also note when the block ended well (for the order summary).
    """
    trace = _current.get()
    if trace is None:
        yield
        return
    started = trace.clock()
    try:
        yield
    finally:
        trace.add(step, trace.clock() - started)
    if mark:
        trace.mark(step)


class OrderClock:
    """When an asker's order started, per number, until its read-back is sent.

    Numbers are keys in memory only, never logged. Old entries go after 15 minutes.
    """

    TTL = 15 * 60
    MAX = 1000

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self._starts: OrderedDict[str, tuple[float, str]] = OrderedDict()

    def start(self, number: str, source: str, at: float) -> None:
        self._starts.pop(number, None)
        self._starts[number] = (at, safe_name(source))
        while len(self._starts) > self.MAX:
            self._starts.popitem(last=False)

    def readback(self, number: str) -> Callable[[Trace], None]:
        """A trace `on_done` hook for a read-back row: logs the summary once, then forgets."""

        def done(trace: Trace) -> None:
            found = self._starts.pop(number, None)
            if found is None:
                return
            at, source = found
            if self.clock() - at > self.TTL:
                return
            parts = ["timing order", f"from={source}"]
            for mark, which in (("send.text", "readback_text"), ("send.voice", "readback_voice")):
                if mark in trace.marks:
                    ms = _ms(trace.marks[mark] - at)
                    parts.append(f"{which}={ms}ms")
                    metrics.record_readback(source, which, ms)
            log.info(" ".join(parts))

        return done


_clocks: "weakref.WeakKeyDictionary[Any, OrderClock]" = weakref.WeakKeyDictionary()


def clock_for(channel: Any) -> OrderClock:
    """One order clock per channel object, so the pipeline (start) and outbox (read-back) of
    one bot share it without wiring."""
    try:
        found = _clocks.get(channel)
        if found is None:
            found = _clocks[channel] = OrderClock()
        return found
    except TypeError:  # not weak-referenceable
        return OrderClock()


# ----- model rounds, counted without touching the model code ---------------------------------


class _TimedMessages:
    def __init__(self, inner: Any) -> None:
        self._inner = inner

    async def create(self, **request: Any) -> Any:
        with timed("model.round"):
            return await self._inner.create(**request)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class _TimedBeta:
    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.messages = _TimedMessages(inner.messages)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class TimedClient:
    """Wraps an Anthropic-shaped client: `beta.messages.create` is timed as one model round.

    Everything else passes through unchanged.
    """

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.beta = _TimedBeta(inner.beta)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def count_model_rounds(llm: Any) -> None:
    """Wrap `llm.client` once, if it has the Anthropic shape. Anything else is left alone."""
    client = getattr(llm, "client", None)
    if client is None or isinstance(client, TimedClient):
        return
    messages = getattr(getattr(client, "beta", None), "messages", None)
    if not callable(getattr(messages, "create", None)):
        return
    try:
        llm.client = TimedClient(client)
    except AttributeError:
        return
